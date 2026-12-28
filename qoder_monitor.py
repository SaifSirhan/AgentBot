"""Drive one headless Qoder run to its verdict on a bounded daemon thread.

The monitor no longer judges what a run did. It *runs*: it hands a
``SupervisorContext`` to a callable that owns the ``qodercli`` subprocess
(``qoder_runner.run_task`` in production), and it records whatever verdict that
run measured. Capture, vision prompts and the Z-order of an IDE window can no
longer decide what Kestrel believes, because none of them are consulted.

The one thing it does read while a run is in flight is the run's own stdout, and
only to copy out the numbers ``qodercli`` printed for itself — credits, replies,
files written — into a throttled beat on the delegation record. That is a
transcript, not an opinion: it never decides the status.

The contract the GUI depends on is preserved on purpose: ``stop_event``,
``release_guard``, ``kill_active``, a bounded lifetime and ``report_progress``
are the safety story, and the thread's only bound is the ceiling the runner
enforces. ``redact_text`` and ``bounded_observation`` stay here because
``agent.list_tasks`` imports them.
"""
from __future__ import annotations

import dataclasses
import json
import re
import threading
import time

MAX_DURATION_SECONDS = 1800
MAX_OBSERVATION_CHARS = 500
KILL_POLL_SECONDS = 1.0

# One line per stdout event is far more than a reader can use, and the record is
# shared with the verdict: 40 tool calls a minute would bury it. A beat is held
# until this much time has passed since the last one.
PROGRESS_BEAT_SECONDS = 5.0
MAX_BEAT_FILES = 4
MAX_BEAT_NAME_CHARS = 40
WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
STOP_CANCELLED = "MONITORING_CANCELLED_QODER_MAY_CONTINUE"
KILL_SWITCH_CANCELLED = "MONITORING_CANCELLED_BY_KILL_SWITCH"
MONITOR_ERROR = "MONITOR_UNAVAILABLE"

# The monitor must stay importable when the runner or the delegate is absent, so
# the reason codes fall back to their literal values. SPAWN_ERROR_CODE is kept
# identical to qoder_runner.SPAWN_FAILED and CLI_UNAUTHENTICATED is reused
# rather than respelled: there is exactly one name for each refusal.
try:
    import qoder_runner as _qr
    import qoder_delegate as _qd
    import task_ledger as _tl
    RunnerUnavailable = _qr.RunnerError
    SPAWN_ERROR_CODE = _qr.SPAWN_FAILED
    NOT_AUTHENTICATED_REASON = _qr.NOT_AUTHENTICATED
    NOT_AUTHENTICATED_CODE = _qd.CLI_UNAUTHENTICATED
    MAX_RUN_ID_CHARS = _tl.MAX_RUN_ID_CHARS
except Exception:
    class RunnerUnavailable(Exception):
        pass
    SPAWN_ERROR_CODE = "QODER_SPAWN_FAILED"
    NOT_AUTHENTICATED_REASON = "not authenticated"
    NOT_AUTHENTICATED_CODE = "QODER_NOT_LOGGED_IN"
    MAX_RUN_ID_CHARS = 64

_SECRET_PATTERNS = (
    re.compile(r"\b[A-Za-z0-9_\-]{32,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{30,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9_\-]{30,}\b"),
)


def redact_text(text):
    out = str(text or "")
    for pattern in _SECRET_PATTERNS:
        out = pattern.sub("[REDACTED]", out)
    return out


def bounded_observation(text):
    compact = " ".join(redact_text(text).split())
    return compact[:MAX_OBSERVATION_CHARS]


def _number(value):
    """A real number out of a stream field, or None.

    The tally below is arithmetic and the stream is a third party's payload, so a
    list or a word in a numeric slot has to be dropped rather than summed: the
    fold runs on the reader thread, and an exception there would cost every
    remaining beat of a run the user already paid for.
    """
    if type(value) not in (int, float):
        return None
    return value


def _basename(path):
    text = str(path or "").replace("\\", "/")
    return text.rsplit("/", 1)[-1].strip()[:MAX_BEAT_NAME_CHARS]


@dataclasses.dataclass
class StreamProgress:
    """What the live stdout has said about the run so far.

    ``qodercli`` reports all of this itself, on its own terms: the model it was
    handed on the opening line, the credits each reply billed, how full its
    context was, the compactions it ran, and every file it wrote. Nothing here
    judges the run; the numbers are copied out of the stream and rendered.
    """

    model: str = ""
    replies: int = 0
    tool_calls: int = 0
    credits: float = 0.0
    context_ratio: float = 0.0
    pre_tokens: int = 0
    post_tokens: int = 0
    files: tuple = ()

    def fold(self, text):
        """Absorb one stdout line. True when the tally moved.

        A line that is not stream JSON is not an error: the CLI has always
        printed the odd human sentence, and the raw capture keeps those.
        """
        try:
            payload = json.loads(text)
        except (TypeError, ValueError):
            return False
        if not isinstance(payload, dict):
            return False
        kind = payload.get("type")
        if kind == "system":
            return self._fold_system(payload)
        if kind != "assistant":
            return False
        message = payload.get("message")
        if not isinstance(message, dict):
            return False
        self.replies += 1
        usage = message.get("usage")
        if isinstance(usage, dict):
            credits = _number(usage.get("credits"))
            if credits:
                self.credits += credits
            ratio = _number(usage.get("context_usage_ratio"))
            if ratio is not None:
                self.context_ratio = ratio
        content = message.get("content")
        if isinstance(content, list):
            for block in content:
                self._fold_tool(block)
        return True

    def _fold_system(self, payload):
        subtype = payload.get("subtype")
        if subtype == "init":
            model = payload.get("model")
            if isinstance(model, str) and model and model != self.model:
                self.model = model[:MAX_BEAT_NAME_CHARS]
                return True
            return False
        if subtype != "compact_boundary":
            return False
        meta = payload.get("compact_metadata")
        if not isinstance(meta, dict):
            return False
        changed = False
        for field in ("pre_tokens", "post_tokens"):
            value = _number(meta.get(field))
            if value is not None and int(value) != getattr(self, field):
                setattr(self, field, int(value))
                changed = True
        return changed

    def _fold_tool(self, block):
        if not isinstance(block, dict) or block.get("type") != "tool_use":
            return
        self.tool_calls += 1
        name = block.get("name")
        args = block.get("input")
        if name not in WRITE_TOOLS or not isinstance(args, dict):
            return
        path = _basename(args.get("file_path") or args.get("notebook_path")
                        or args.get("path"))
        if path and path not in self.files:
            self.files = self.files + (path,)

    def line(self):
        """Render the tally, or nothing at all before the first real line."""
        if not (self.model or self.replies or self.tool_calls or self.files
                or self.credits or self.pre_tokens):
            return ""
        parts = [f"{self.credits:.1f} credits",
                 f"{self.replies} replies",
                 f"{self.tool_calls} tool calls"]
        if self.context_ratio:
            parts.append(f"context {round(self.context_ratio * 100)}%")
        if self.files:
            named = ", ".join(self.files[:MAX_BEAT_FILES])
            extra = len(self.files) - MAX_BEAT_FILES
            if extra > 0:
                named = f"{named} (+{extra} more)"
            parts.append(f"writing {named}")
        if self.pre_tokens:
            parts.append(f"compacted {self.pre_tokens} to "
                         f"{self.post_tokens} tokens")
        if self.model:
            parts.append(f"model {self.model}")
        return " | ".join(parts)


def _failure_code(outcome):
    """Name why a failed run failed, in the vocabulary the ledger stores.

    The auth marker is checked first: ``qodercli`` cannot be pre-checked for a
    login (``qodercli status`` returns rc 0 and prints no marker at all), so the
    stream is the only witness and it has to outrank the empty diff it produces.
    """
    if getattr(outcome, "failure_reason", None) == NOT_AUTHENTICATED_REASON:
        return NOT_AUTHENTICATED_CODE
    if not getattr(outcome, "changed_files", None):
        return "NOTHING_CHANGED"
    if getattr(outcome, "verify_exit", None):
        return "VERIFY_FAILED"
    return None


@dataclasses.dataclass(frozen=True)
class SupervisorContext:
    """What the run is allowed to read from the monitor.

    ``stop_event`` and ``kill_active`` are the two abort routes, and
    ``timeout`` is the ceiling the run must respect: the thread has no other
    bound. ``report`` is the one channel that reaches the user while the run is
    in flight, so anything the monitor wants surfaced has to go through it.
    """
    stop_event: object
    kill_active: object
    report: object
    timeout: float


class QoderMonitor:
    """Run one headless delegation to its verdict on a daemon thread."""

    def __init__(self, ledger, task_id, goal, stop_event, run, progress,
                 release_guard=None, *, kill_active=None, monotonic=None):
        self.ledger = ledger
        self.task_id = task_id
        # `goal` is carried for the caller's benefit and never written out: the
        # ledger stores a digest and a length, so every observation is scrubbed
        # of the goal text before it can reach a record or a chat line.
        self.goal = goal
        self.stop_event = stop_event
        self.run = run
        self.progress = progress
        self.release_guard = release_guard
        self.kill_active = kill_active
        # The deadline now belongs to the runner; this seam is retained so a
        # caller can still inject a clock into whatever the run chooses to do.
        self._monotonic = monotonic or time.monotonic
        self._guard_released = False
        self._stream_state = StreamProgress()
        self._next_beat_at = 0.0
        self._beat_closed = False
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
        stop-everything control, and stopping costs only a run, while continuing
        costs the user a subprocess they asked to abort.
        """
        if self.kill_active is None:
            return False
        try:
            return bool(self.kill_active())
        except Exception:
            return True

    def _check_cancelled(self):
        """Finish as cancelled when the user aborted; True = do not run at all.

        This gate exists because the child is spawned with
        ``bypass_permissions``: once it exists, nothing can take that back. The
        turn's ``stop_event`` keeps its existing reason code so nothing that
        cancelled before changes, and the kill switch gets its own because it can
        fire when no Qt object ever reached this monitor.
        """
        if self.stop_event.is_set():
            self._finish("cancelled",
                         "Stopped before the Qoder run started; no process was "
                         "created.", STOP_CANCELLED)
            return True
        if self._kill_switch_is_active():
            self._finish("cancelled",
                         "Kill switch latched before the Qoder run started; no "
                         "process was created.", KILL_SWITCH_CANCELLED)
            return True
        return False

    def _without_goal(self, text):
        goal = str(self.goal or "")
        text = str(text or "")
        if goal and goal in text:
            text = text.replace(goal, "[goal]")
        return text

    def _report(self, text):
        line = "Qoder: " + bounded_observation(self._without_goal(text))
        try:
            self.progress(line)
        except Exception:
            pass

    def _on_stream_line(self, text):
        """Take one stdout line from the runner and let the record show it.

        The runner calls this from its reader thread for every line, so it is the
        only place a run in flight can speak. The raw line still goes to the
        turn's progress exactly as it always did; the new part is that the
        delegation record gains a throttled beat the tasks panel can read.
        """
        try:
            changed = self._stream_state.fold(text)
        except Exception:
            changed = False
        self._report(text)
        if changed:
            self._beat()

    def _beat(self):
        """Write the running tally, at most once per beat interval.

        The arm is moved before the write, so a ledger that refuses a beat still
        cannot turn the stream into a write per line.
        """
        if self._beat_closed:
            return
        now = self._monotonic()
        if now < self._next_beat_at:
            return
        self._next_beat_at = now + PROGRESS_BEAT_SECONDS
        line = bounded_observation(self._stream_state.line())
        if not line:
            return
        try:
            self.ledger.update_delegation(self.task_id, "running", line)
        except Exception:
            # A beat is decoration. The terminal verdict is the record, and
            # nothing on this path may spend it.
            pass

    def _release_guard(self):
        if self._guard_released or self.release_guard is None:
            return
        self._guard_released = True
        try:
            self.release_guard()
        except Exception:
            pass

    def _write(self, status, observation, error, facts):
        """One terminal write, shortened if the ledger would refuse it.

        ``finish_delegation`` raises rather than truncating, so an oversized run
        id loses the whole record and leaves it ``running`` forever while every
        caller is told the delegation ended. Clip the identifier at this
        boundary and say so, then fall back to a facts-free write so the status
        change survives even when the run facts do not.
        """
        clipped = self._clip_facts(facts)
        # From here on the run has an answer, and the reader thread can still be
        # pumping for one poll interval. A beat that landed now would overwrite
        # the verdict the user came back to read.
        self._beat_closed = True
        if clipped and clipped != facts:
            self._report("Run facts were shortened to fit the delegation record.")
        write = dict(clipped or facts or {})
        try:
            self.ledger.finish_delegation(
                self.task_id, status,
                bounded_observation(self._without_goal(observation)), error,
                **write)
            return True
        except Exception as exc:
            self._report(f"Ledger update failed: {type(exc).__name__}.")
        if not write:
            return False
        try:
            self.ledger.finish_delegation(
                self.task_id, status,
                bounded_observation(self._without_goal(observation)), error)
            return True
        except Exception as exc:
            self._report(f"Ledger update failed without run facts too: "
                         f"{type(exc).__name__}.")
            return False

    def _clip_facts(self, facts):
        if not facts:
            return None
        session_id = facts.get("session_id")
        if isinstance(session_id, str) and len(session_id) > MAX_RUN_ID_CHARS:
            shortened = dict(facts)
            shortened["session_id"] = session_id[:MAX_RUN_ID_CHARS].strip()
            return shortened
        return facts

    def _finish(self, status, observation, error=None, **facts):
        self._write(status, observation, error, facts or None)
        self._report(observation)
        self._release_guard()

    def _finish_outcome(self, outcome):
        detail = (outcome.diff_stat or outcome.result_text
                  or "No change measured.")
        if outcome.failure_reason:
            detail = f"{detail} [{outcome.failure_reason}]"
        if outcome.status == "cancelled":
            # The runner killed the tree, so the wording is about the process,
            # not about monitoring. stop_event wins the reason code.
            if self.stop_event.is_set():
                self._finish("cancelled",
                             "Stopped; the Qoder process tree was killed.",
                             STOP_CANCELLED)
            else:
                self._finish("cancelled",
                             "Kill switch latched; the Qoder process tree was "
                             "killed.", KILL_SWITCH_CANCELLED)
            return
        try:
            self.ledger.update_delegation(
                self.task_id, "running",
                bounded_observation(self._without_goal(
                    f"exit {outcome.exit_code}; {detail}")))
        except Exception:
            # A running beat is best-effort; the terminal write is what matters.
            pass
        self._finish(
            outcome.status or "unobserved", detail,
            None if outcome.status != "failed" else _failure_code(outcome),
            session_id=outcome.session_id, exit_code=outcome.exit_code,
            num_turns=outcome.num_turns, verify_exit=outcome.verify_exit)

    def _run(self):
        try:
            if self._check_cancelled():
                return
            context = SupervisorContext(
                stop_event=self.stop_event,
                kill_active=self._kill_switch_is_active,
                report=self._on_stream_line, timeout=MAX_DURATION_SECONDS)
            try:
                outcome = self.run(context)
            except RunnerUnavailable as exc:
                self._finish("failed", str(exc), SPAWN_ERROR_CODE)
                return
            except Exception as exc:
                self._finish(
                    "unobserved",
                    f"Run stopped after an internal error: "
                    f"{type(exc).__name__}.", MONITOR_ERROR)
                return
            try:
                self._finish_outcome(outcome)
            except Exception as exc:
                self._finish(
                    "unobserved",
                    f"Verdict could not be recorded: {type(exc).__name__}.",
                    MONITOR_ERROR)
        finally:
            # Nothing above may exit without freeing the process-local
            # delegation guard, or every future delegation is refused by a slot
            # this thread forgot to hand back. _release_guard is idempotent, so
            # the paths that already released through _finish are unaffected.
            self._release_guard()
