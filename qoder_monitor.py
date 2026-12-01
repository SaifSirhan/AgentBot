"""Bounded, read-only observation of one Qoder IDE workspace session."""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

POLL_INTERVAL_SECONDS = 30
MAX_DURATION_SECONDS = 1800
MAX_OBSERVATIONS = 60
MAX_CONSECUTIVE_FAILURES = 3
MAX_OBSERVATION_CHARS = 500
STOP_CANCELLED = "MONITORING_CANCELLED_QODER_MAY_CONTINUE"
KILL_SWITCH_CANCELLED = "MONITORING_CANCELLED_BY_KILL_SWITCH"

_SECRET_PATTERNS = (
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{30,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9_\-]{30,}\b"),
)
_STOP_WORDS = frozenset({
    "about", "after", "again", "against", "and", "are", "because", "been",
    "before", "being", "between", "both", "but", "can", "could", "did", "does",
    "doing", "down", "during", "each", "few", "for", "from", "further", "had",
    "has", "have", "having", "her", "here", "hers", "him", "his", "how", "into",
    "its", "itself", "just", "more", "most", "not", "now", "off", "once", "only",
    "other", "our", "out", "over", "own", "same", "she", "should", "so", "some",
    "such", "than", "that", "the", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "to", "too", "under", "until", "very",
    "was", "were", "what", "when", "where", "which", "while", "who", "why",
    "will", "with", "you", "your",
})
_SUCCESS_MARKERS = (
    "tests passed", "test passed", "build successful", "server running",
    "all tests pass", "completed successfully",
)
_FAILURE_SIGNAL_RE = re.compile(
    r"\b(?:failed|failures?|traceback|assertionerror)\b"
    r"|\b\w*(?:errors?|exceptions?)\s*:",
    re.IGNORECASE,
)
_NEGATION_WORDS = frozenset({
    "0", "never", "no", "none", "not", "without", "zero",
})
_CLAUSE_BREAK_RE = re.compile(r"[.;:,!?]|\bbut\b|\bhowever\b", re.IGNORECASE)


def redact_text(text):
    out = str(text or "")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    return out


def bounded_observation(text):
    compact = " ".join(redact_text(text).split())
    return compact[:MAX_OBSERVATION_CHARS]


def parse_observation(raw):
    if not isinstance(raw, str) or raw.strip().startswith("ERROR:"):
        raise ValueError("vision analysis failed")
    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("vision analysis was not JSON") from exc
    if not isinstance(payload, dict) or set(payload) != {"status", "evidence"}:
        raise ValueError("vision analysis had an invalid shape")
    status = payload.get("status")
    evidence = payload.get("evidence")
    if status not in {"RUNNING", "WAITING", "DONE", "FAILED"}:
        raise ValueError("vision analysis had an unsupported status")
    if not isinstance(evidence, str):
        raise ValueError("vision evidence must be text")
    return {"status": status, "evidence": bounded_observation(evidence)}


def _goal_terms(goal):
    return {
        term for term in re.findall(r"[a-z0-9]+", str(goal).casefold())
        if len(term) >= 3 and term not in _STOP_WORDS
    }


def _done_evidence_is_valid(goal, evidence):
    lowered = evidence.casefold()
    if any(marker in lowered for marker in _SUCCESS_MARKERS):
        return True
    terms = _goal_terms(goal)
    return bool(terms) and all(term in lowered for term in terms)


def _is_negated(text, start):
    prefix = text[max(0, start - 40):start]
    breaks = list(_CLAUSE_BREAK_RE.finditer(prefix))
    if breaks:
        prefix = prefix[breaks[-1].end():]
    return any(
        word in _NEGATION_WORDS
        for word in re.findall(r"[a-z0-9]+", prefix.casefold()))


def _failed_evidence_is_valid(evidence):
    text = " ".join(str(evidence or "").split())
    if not text:
        return False
    for match in _FAILURE_SIGNAL_RE.finditer(text):
        if not _is_negated(text, match.start()):
            return True
    return False


class QoderMonitor:
    def __init__(self, ledger, task_id, goal, stop_event, capture, analyze,
                 progress, release_guard=None, *, wait=None, monotonic=None,
                 kill_active=None):
        self.ledger = ledger
        self.task_id = task_id
        self.goal = goal
        self.stop_event = stop_event
        self.capture = capture
        self.analyze = analyze
        self.progress = progress
        self.release_guard = release_guard
        self.kill_active = kill_active
        self._wait = wait or stop_event.wait
        self._monotonic = monotonic or time.monotonic
        self._guard_released = False
        self._thread = threading.Thread(
            target=self._run, name=f"qoder-monitor-{task_id}", daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self.stop_event.set()

    def join(self, timeout=None):
        self._thread.join(timeout=timeout)

    def is_alive(self):
        return self._thread.is_alive()

    def _kill_switch_is_active(self):
        """True when the OS kill switch is latched, without any Qt involvement.

        An unreadable probe is treated as latched: the switch is the user's
        stop-everything control, and stopping costs only monitoring, while
        continuing costs the user paid vision calls they asked to abort.
        """
        if self.kill_active is None:
            return False
        try:
            return bool(self.kill_active())
        except Exception:
            return True

    def _check_cancelled(self):
        """Finish the run as cancelled when the user aborted; True = stop now.

        The turn's ``stop_event`` keeps its existing reason code so nothing that
        cancelled before changes; the kill switch gets its own code because it
        can fire when no Qt object ever reached this monitor.
        """
        if self.stop_event.is_set():
            self._finish(
                "cancelled", "Monitoring stopped; Qoder may still be running.",
                STOP_CANCELLED)
            return True
        if self._kill_switch_is_active():
            self._finish(
                "cancelled",
                "Kill switch latched; monitoring stopped; Qoder may still be running.",
                KILL_SWITCH_CANCELLED)
            return True
        return False

    def _report(self, text):
        line = "Qoder: " + bounded_observation(text)
        try:
            self.progress(line)
        except Exception:
            pass

    def _release_guard(self):
        if self._guard_released or self.release_guard is None:
            return
        self._guard_released = True
        try:
            self.release_guard()
        except Exception:
            pass

    def _finish(self, status, observation, error=None):
        try:
            self.ledger.finish_delegation(
                self.task_id, status, bounded_observation(observation), error)
        except Exception as exc:
            self._report(f"Ledger update failed: {type(exc).__name__}.")
        finally:
            self._report(observation)
            self._release_guard()

    def _run(self):
        started = self._monotonic()
        failures = 0
        try:
            for _ in range(MAX_OBSERVATIONS):
                # Checked before the wait so a latched switch is honoured without
                # sleeping out the poll interval, and again after it.
                if self._check_cancelled():
                    return
                if self._wait(POLL_INTERVAL_SECONDS):
                    # _wait returns True only when stop_event is set, so this
                    # always finishes the run.
                    self._check_cancelled()
                    return
                if self._check_cancelled():
                    return
                if self._monotonic() - started >= MAX_DURATION_SECONDS:
                    self._finish(
                        "unobserved", "Monitoring limit reached; Qoder may still be running.",
                        "MONITOR_LIMIT_REACHED")
                    return
                path = None
                try:
                    path = self.capture()
                    question = (
                        "Inspect only this Qoder IDE workspace screenshot. "
                        "Return ONLY JSON with exactly two keys: status and evidence. "
                        "status must be RUNNING, WAITING, DONE, or FAILED. "
                        "Use DONE only for explicit goal evidence such as tests passed, "
                        "build successful, or server running. Use FAILED only with quoted "
                        "failure evidence. Keep evidence under 500 characters. "
                        f"The goal is: {self.goal}")
                    parsed = parse_observation(self.analyze(path, question))
                except Exception:
                    failures += 1
                    if self._check_cancelled():
                        return
                    if failures >= MAX_CONSECUTIVE_FAILURES:
                        self._finish(
                            "unobserved",
                            "Monitoring unavailable after repeated capture or analysis failures; "
                            "Qoder may still be running.",
                            "MONITOR_UNAVAILABLE")
                        return
                    self._report(
                        f"Observation unavailable ({failures}/{MAX_CONSECUTIVE_FAILURES}).")
                    continue
                finally:
                    if path:
                        try:
                            Path(path).unlink(missing_ok=True)
                        except OSError:
                            pass
                if self._check_cancelled():
                    return
                if self._monotonic() - started >= MAX_DURATION_SECONDS:
                    self._finish(
                        "unobserved", "Monitoring limit reached; Qoder may still be running.",
                        "MONITOR_LIMIT_REACHED")
                    return
                failures = 0
                # `failures` counts consecutive capture/analysis misses only. The
                # two weak-evidence branches below deliberately keep observing,
                # so they must not spend that budget: a parsed observation is a
                # successful observation, and the reset above already happened.
                status = parsed["status"]
                evidence = parsed["evidence"]
                if status == "DONE":
                    if not _done_evidence_is_valid(self.goal, evidence):
                        self._report(
                            "Completion evidence was insufficient; continuing to observe.")
                        continue
                    self._finish("completed", evidence or "Explicit goal evidence observed.")
                    return
                if status == "FAILED":
                    if not _failed_evidence_is_valid(evidence):
                        self._report(
                            "Failure evidence was insufficient; continuing to observe.")
                        continue
                    self._finish("failed", evidence)
                    return
                if status == "WAITING":
                    observation = "Qoder needs user input or approval."
                    if evidence:
                        observation += " " + evidence
                else:
                    observation = evidence or "Qoder is still running."
                self.ledger.update_delegation(
                    self.task_id, "running", bounded_observation(observation))
                self._report(observation)
            self._finish(
                "unobserved", "Monitoring limit reached; Qoder may still be running.",
                "MONITOR_LIMIT_REACHED")
        except Exception as exc:
            self._finish(
                "unobserved",
                f"Monitoring stopped after an internal error: {type(exc).__name__}.",
                "MONITOR_UNAVAILABLE")
