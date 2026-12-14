"""Phase 12 -- the unattended nightly cycle ("go to sleep, wake up better").

Ruled 2026-12-13: a cycle "is strictly forbidden from sending outbound messages
(email, WhatsApp, etc.) or modifying files. It may only read, analyze, and write
to its own internal memory/quarantine."

Two structural facts make that sentence true rather than aspirational. The cycle
never enters ``agent.run_agent_turn``, so there is no dispatcher in the process and
therefore no tool surface to misuse; and ``kali_bus.request_approval`` refuses while
a cycle is live, so a leg that somehow reached a gated action could not *receive*
consent from a hand at 03:30 either. ``allowed_roots`` is the write half.

The core takes its clock, its LLM proxy, its budget and its leg list, so every leg
is testable without a provider -- the shape ``self_curriculum.run_curriculum``
already uses.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import config

MODULE_ROOT = Path(__file__).resolve().parent
SENTINEL = "NIGHTLY CYCLE"              # the cron request that must never become a turn
REPORT_DIRNAME = "nightly"
MAX_REPORTS = 14                      # cycles kept, not nights: one boot can produce
SUMMARY_CHARS = 400                   # a catch-up and a cron fire on the same date
LEDGER_TITLE_CHARS = 200                # task_ledger.MAX_TITLE_LENGTH, restated so this
                                        # module stays importable without a ledger write
CATCHUP_WINDOW_SECONDS = 48 * 60 * 60   # ruled 2026-12-13: a week of downtime must not
CATCHUP_MAX_TRACES = 50                 # become 500 calls against stale traces
CURRICULUM_DEFERRED = ("deferred: the curriculum sandbox writes to SANDBOX_ROOT, "
                       "outside the jail")
LEG_ORDER = ("inventory", "payload", "lessons", "curriculum")


class NightlyError(Exception):
    """Base for the cycle's own refusals. A refusal is never retried."""


class NightlyBusy(NightlyError):
    """A cycle is already running in this process."""


class NightlyWriteRefused(NightlyError):
    """A write landed outside ``allowed_roots``."""


class NightlyCeiling(NightlyError):
    """A per-night budget ran out before the legs did."""


# --------------------------------------------------------------------------- guard

_LOCK = threading.Lock()
_ACTIVE = False
_REFUSED: list[dict] = []
_SLOT = threading.BoundedSemaphore(1)


def active() -> bool:
    """Whether a cycle is running right now, from any thread."""
    with _LOCK:
        return _ACTIVE


def refusals() -> list[dict]:
    with _LOCK:
        return list(_REFUSED)


def note_refusal(kind: str, detail: str = "") -> None:
    """Record something the cycle was not allowed to do. Always safe to call."""
    with _LOCK:
        if not _ACTIVE:
            return
        _REFUSED.append({"kind": str(kind)[:40], "detail": str(detail)[:200]})


@contextlib.contextmanager
def cycle_slot():
    """Single-flight claim: one cycle per process, and no queue behind it."""
    if not _SLOT.acquire(blocking=False):
        raise NightlyBusy("a nightly cycle is already running")
    try:
        yield
    finally:
        _SLOT.release()


@contextlib.contextmanager
def cycle_guard():
    global _ACTIVE, _REFUSED
    with _LOCK:
        _ACTIVE = True
        _REFUSED = []
    try:
        yield
    finally:
        with _LOCK:
            _ACTIVE = False
            _REFUSED = []


# -------------------------------------------------------------------------- config

def _flag(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() not in ("", "0", "false", "no", "off")


def _number(value, default: float) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return float(default)


def read_values() -> dict:
    """The ``SLEEP_`` block, coerced. A blank or malformed ceiling falls back."""
    raw = config.load_config()
    values = {key: raw.get(key, default)
              for key, default in config.DEFAULTS.items() if key.startswith("SLEEP_")}
    values["SLEEP_ENABLED"] = _flag(values.get("SLEEP_ENABLED", False))
    values["SLEEP_CATCHUP"] = _flag(values.get("SLEEP_CATCHUP", True))
    values["SLEEP_LESSONS"] = _flag(values.get("SLEEP_LESSONS", True))
    values["SLEEP_CURRICULUM"] = _flag(values.get("SLEEP_CURRICULUM", False))
    for key, default in (("SLEEP_MAX_LLM_CALLS", 2), ("SLEEP_MAX_TOKENS", 4000),
                         ("SLEEP_MAX_SECONDS", 600), ("SLEEP_MAX_ARTIFACTS", 4)):
        values[key] = _number(values.get(key, default), default)
    # Ruled 2026-12-13: the outbound policy is not a knob. Any other value is written
    # back to "deny" and the attempt is reported, so a typo cannot open a channel.
    wanted = str(values.get("SLEEP_OUTBOUND", "deny")).strip().lower()
    values["SLEEP_OUTBOUND"] = "deny"
    values["SLEEP_OUTBOUND_OVERRIDE"] = wanted if wanted and wanted != "deny" else ""
    cron = str(values.get("SLEEP_CRON", "30 3 * * *")).strip()
    values["SLEEP_CRON"] = cron if _well_formed(cron) else "30 3 * * *"
    return values


def _well_formed(cron: str) -> bool:
    parts = str(cron).split()
    return len(parts) == 5 and parts[1].isdigit()


# ---------------------------------------------------------------------------- jail

def report_dir() -> Path:
    return Path(config.memory_path(REPORT_DIRNAME))


def quarantine_root() -> Path:
    try:
        import self_curriculum
        return Path(self_curriculum.QUARANTINE_ROOT)
    except Exception:
        return MODULE_ROOT / "skill_quarantine"


def allowed_roots() -> tuple[Path, ...]:
    """The only places a cycle may write.

    ``facts.json`` and ``task_ledger.json`` belong here because a learned lesson and
    the morning task are both records inside Kestrel's own store, not user files.
    Nothing else is, which is what makes "no modifying files" checkable rather than
    a hope: not ``skills/``, not ``macros``, not config, not a document directory.
    """
    return (
        report_dir(),
        Path(config.memory_path("facts.json")),
        Path(config.memory_path("learned_rules.json")),
        Path(config.memory_path("task_ledger.json")),
        quarantine_root(),
    )


def inside_jail(path) -> bool:
    try:
        target = Path(path).resolve()
    except OSError:
        return False
    for root in allowed_roots():
        try:
            resolved = Path(root).resolve()
        except OSError:
            continue
        if target == resolved or target.is_relative_to(resolved):
            return True
    return False


def jail_write(path, text: str) -> Path:
    """Write one file inside the jail, atomically. Refuse everything else.

    Atomic means temp-then-replace: a cycle killed by the switch mid-write must not
    leave a half-written report, because the morning line is read back out of it.
    """
    target = Path(path)
    if not inside_jail(target):
        note_refusal("write", str(target))
        raise NightlyWriteRefused(f"refused write outside the nightly jail: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.parent / f".{target.name}.tmp"
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, target)
    return target


# -------------------------------------------------------------------------- budget

class Budget:
    """Per-night ceilings, counted from what the legs actually did.

    ``artifacts`` bounds what a night *produces* — lesson rows today, challenge
    sandboxes if the curriculum leg is ever switched on. It never bounds the audit
    trail: the report file and the workspace task are one fixed write per cycle and
    they are how the cycle is inspected, so charging them let a productive night
    refuse its own record. That is why the lessons leg consults this ceiling before
    it distils, and the report does not consult it at all.
    """

    def __init__(self, calls: float = 2, tokens: float = 4000,
                 seconds: float = 600, artifacts: float = 4,
                 clock=time.monotonic) -> None:
        self.max_calls = calls
        self.max_tokens = tokens
        self.max_seconds = seconds
        self.max_artifacts = artifacts
        self._clock = clock
        self.started = clock()
        self.calls = 0
        self.tokens = 0
        self.artifact_writes = 0

    def elapsed(self) -> float:
        return self._clock() - self.started

    def spenders(self) -> list[str]:
        spent = []
        if self.elapsed() >= self.max_seconds:
            spent.append("wall-clock")
        if self.calls >= self.max_calls:
            spent.append("llm-calls")
        if self.tokens >= self.max_tokens:
            spent.append("tokens")
        return spent

    def llm_available(self) -> bool:
        return not self.spenders()

    def spend_llm(self, tokens: int = 0) -> None:
        self.calls += 1
        self.tokens += max(0, int(tokens))

    def spend_artifact(self, count: int = 1) -> None:
        self.artifact_writes += count

    def artifacts_available(self) -> bool:
        return self.artifact_writes < self.max_artifacts

    def as_dict(self) -> dict:
        return {
            "ceilings": {"llm_calls": self.max_calls, "tokens": self.max_tokens,
                         "seconds": self.max_seconds, "artifacts": self.max_artifacts},
            "actuals": {"llm_calls": self.calls, "tokens": self.tokens,
                        "seconds": round(self.elapsed(), 3),
                        "artifacts": self.artifact_writes},
        }


class CountingLLM:
    """The cycle's only route to a model: every call is metered, and capped."""

    def __init__(self, budget: Budget, backend=None) -> None:
        self.budget = budget
        self.backend = backend

    def __call__(self, prompt, **kwargs) -> str:
        if not self.budget.llm_available():
            raise NightlyCeiling("LLM budget spent")
        if self.backend is None:
            from agent import _call_llm
            self.backend = _call_llm
        reply = self.backend(prompt, **kwargs)
        self.budget.spend_llm(len(str(reply)) // 4)
        return reply


# --------------------------------------------------------------------------- state

def _abort_requested() -> bool:
    try:
        import os_control
        return bool(os_control.kill_switch_active())
    except Exception:
        return False


def _listing(directory: Path) -> list[Path]:
    try:
        return sorted(path for path in directory.iterdir() if path.is_file())
    except OSError:
        return []


def traces_within(window_seconds: float, now: float, cap: int | None = None):
    """Eval traces newer than the window, newest first, optionally capped."""
    files = []
    for path in _listing(Path(config.memory_path("evals", "traces"))):
        try:
            stamp = path.stat().st_mtime
        except OSError:
            continue
        if now - stamp <= window_seconds:
            files.append((stamp, path))
    files.sort(reverse=True)
    paths = [path for _, path in files]
    return paths[:cap] if cap else paths


def report_paths() -> list[Path]:
    return sorted(report_dir().glob("*.json"), reverse=True)


def latest_report():
    """``(path, report)`` for the newest readable report, else ``(None, None)``."""
    for path in report_paths():
        try:
            return path, json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
    return None, None


def due_catchup(values: dict | None = None, now: float | None = None) -> bool:
    """Whether tonight was missed and a short cycle is worth running at boot.

    Cron never back-fills a minute it slept through (scheduler.py:334 only dedupes the
    minute it fired in), so a machine that was closed at 03:30 has no report for today.
    That is the whole reason a boot seam exists.
    """
    values = values or read_values()
    if not values["SLEEP_ENABLED"] or not values["SLEEP_CATCHUP"]:
        return False
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
    path, report = latest_report()
    if report is not None:
        if report.get("date") == today:
            return False
        age = now - path.stat().st_mtime
        return age >= _min_since_cycle(now, int(values["SLEEP_CRON"].split()[1]))
    return now - _midnight(now) >= (int(values["SLEEP_CRON"].split()[1]) + 1) * 3600


def _midnight(now: float) -> float:
    return datetime.fromtimestamp(now).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp()


def _min_since_cycle(now: float, hour: int) -> float:
    """Six hours at least, and never earlier than the configured hour tonight."""
    return max(6 * 3600.0, _midnight(now) + (hour + 1) * 3600.0 - now)


def ensure_job(values: dict | None = None) -> str:
    """Create the trigger row once. Setup-time only -- a cycle never touches cron.

    The row lives in the user's own cron store so the ``cron`` tool can list and delete
    it. That is the feature's off switch, and it needs no settings panel (§2.5).
    """
    values = values or read_values()
    import scheduler
    if any(job.get("request") == SENTINEL for job in scheduler.load_cron_jobs()):
        return "already scheduled"
    if not values["SLEEP_ENABLED"]:
        return "not enabled"
    ok, info = scheduler.add_cron_job(values["SLEEP_CRON"], SENTINEL,
                                      label="nightly cycle")
    return f"scheduled[{info}]" if ok else f"ERROR: {info}"


# ---------------------------------------------------------------------------- legs

def leg_inventory(ctx):
    cap = CATCHUP_MAX_TRACES if ctx.trigger == "catchup" else None
    paths = traces_within(CATCHUP_WINDOW_SECONDS, ctx.now, cap)
    crash = Path(config.memory_path("crash.log"))
    try:
        import task_ledger
        tasks = task_ledger.TaskLedger().list_tasks()
    except Exception:
        tasks = []
    root = quarantine_root()
    ctx.report["inventory"] = {
        "traces_total": len(_listing(Path(config.memory_path("evals", "traces")))),
        "traces_in_window": len(paths),
        "window_basis": "mtime",       # cheap over ~1400 files; see report_name's note
        "window_hours": CATCHUP_WINDOW_SECONDS // 3600,
        "traces_cap": cap,
        "newest_trace": paths[0].name if paths else None,
        "open_tasks": sum(1 for task in tasks if task.get("status") != "done"),
        "quarantine_drafts": len([p for p in root.iterdir() if p.is_dir()])
                             if root.is_dir() else 0,
        "crash_log_bytes": crash.stat().st_size if crash.exists() else 0,
    }


def leg_payload(ctx):
    """The free half of Phase 11: measure the prompt, spend no tokens.

    An accuracy number needs a paid run, which is ruled out until a change has to be
    measured. So this reports shape only and names what it cannot answer.
    """
    try:
        import tools_payload
        built = tools_payload.build_report()
    except Exception as exc:
        ctx.report["payload"] = {"error": f"{type(exc).__name__}"}
        return ("degraded", type(exc).__name__)
    ctx.report["payload"] = {
        "commit": built.get("commit", ""),
        "scenarios": {name: {"tool_count": row.get("tool_count"),
                             "catalog_rows": row.get("catalog_rows"),
                             "total_chars": row.get("total_chars"),
                             "est_tokens": row.get("est_tokens_chars_div_4")}
                      for name, row in built.get("scenarios", {}).items()},
        "scored_run": "none since the last paid baseline; Phase 11 is deferred",
    }


def leg_lessons(ctx):
    import experiential_memory as em
    import memory
    if not ctx.values["SLEEP_LESSONS"]:
        return ("skipped", "SLEEP_LESSONS is off")
    if not em.should_extract():
        return ("skipped", "24h cooldown")
    if not ctx.budget.artifacts_available():
        # The ceiling stops the work, here, before another row is written. It used to
        # stop the record instead, further down, after the lessons had landed.
        return ("skipped", "artifact ceiling spent")
    traces = None
    if ctx.trigger == "catchup":
        # Ruled 2026-12-13: a borrowed brain gets the last 48 hours and 50 traces, so a
        # week of downtime costs one metered call over fresh work, not 500 over old.
        traces = em.read_successful_traces(
            limit=CATCHUP_MAX_TRACES, max_age_seconds=CATCHUP_WINDOW_SECONDS,
            now=ctx.now)
        if not traces:
            return ("skipped", "no traces in the 48h window")
    before = {row["id"] for row in memory.list_memories(include_all=True, kind="lesson")}
    try:
        outcome = em.extract_lessons(call_llm=ctx.llm, traces=traces)
    except NightlyCeiling:
        raise                            # the runner owns the ceiling status
    except Exception as exc:
        ctx.report["lessons"] = {"error": f"{type(exc).__name__}"}
        return ("failed", type(exc).__name__)
    added = [row for row in memory.list_memories(include_all=True, kind="lesson")
             if row["id"] not in before]
    ctx.budget.spend_artifact(len(added))
    injected = em.learned_lessons_block()
    ctx.report["lessons"] = {
        "outcome": str(outcome)[:200],
        "traces_used": (len(traces) if traces is not None else "default window"),
        "added": [{"id": row["id"], "chars": len(row["content"]),
                   "text": row["content"][:240]} for row in added],
        # The cap is measured, not assumed. Lessons auto-inject the moment they are
        # written, so an uncapped block is how a prompt quietly stops fitting.
        "injected_chars": len(injected),
        "inject_cap": em.MAX_INJECT_CHARS,
    }
    return ("ran", None)


def leg_curriculum(ctx):
    if not ctx.values["SLEEP_CURRICULUM"]:
        return ("skipped", "SLEEP_CURRICULUM is off")
    if not shutil.which("docker"):
        return ("skipped", "docker binary absent")
    return ("refused", CURRICULUM_DEFERRED)


LEGS = {"inventory": leg_inventory, "payload": leg_payload,
        "lessons": leg_lessons, "curriculum": leg_curriculum}


# --------------------------------------------------------------------------- report

def _actual_calls(report: dict) -> int:
    return report.get("budget", {}).get("actuals", {}).get("llm_calls", 0)


def _summary(report: dict) -> str:
    inventory = report.get("inventory", {})
    lessons = report.get("lessons", {})
    used = lessons.get("traces_used")
    # The inventory leg counts traces by filesystem mtime because that is cheap across
    # a thousand files; distillation counts them by the timestamp inside the trace. The
    # two disagree whenever a trace is re-labelled, and only the second number is what
    # the night actually read. A morning line that claims the larger one is a morning
    # line that cannot be reconciled with the report beside it.
    fresh = (f"{used} traces distilled" if isinstance(used, int) else
             f"{inventory.get('traces_in_window', 0)} fresh traces")
    parts = [
        f"Nightly {report.get('trigger', '?')}: {report.get('status')}",
        fresh,
        f"+{len(lessons.get('added', []))} lessons",
        f"{len(report.get('refused', []))} refused",
        f"{_actual_calls(report)} llm calls",
    ]
    for row in report.get("legs", []):
        if row["state"] != "ran":
            parts.append(f"{row['name']} {row['state']}"
                         + (f" ({row['reason']})" if row.get("reason") else ""))
    return " | ".join(part for part in parts if part)[:SUMMARY_CHARS]


def report_name(report: dict) -> str:
    """One file per cycle, not one per night.

    A boot catch-up at 08:00 and the 03:30 row land on the same date, and a cycle that
    quietly replaces the record of the earlier one destroys the only evidence of what
    that night did. The stamp is the run's own start time, colons dropped because
    Windows refuses them in a filename.
    """
    stamp = str(report.get("started_at") or report.get("date") or "unknown")
    return f"{stamp.replace(':', '')}.json"


def _prune() -> int:
    removed = 0
    for path in report_paths()[MAX_REPORTS:]:
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _ledger_title(report: dict) -> str:
    lessons = report.get("lessons", {})
    # Counted from the live ledger of refusals, not from report["refused"]: the runner
    # folds that key in after the task is written, so reading it here would stamp every
    # nightly task with "0 refused" no matter how many writes the cycle turned away.
    return (f"Nightly distillation {report.get('date')} - {report.get('status')}, "
            f"{len(lessons.get('added', []))} lessons, "
            f"{len(refusals())} refused, "
            f"{_actual_calls(report)} calls")[:LEDGER_TITLE_CHARS]


def _write_ledger_task(report: dict) -> str:
    """Ruled 2026-12-13: results also land in the TaskWorkspace as a done task.

    The ledger schema is closed (``id, title, status, *_at``), so the title carries the
    verdict and the detail stays in the report file. Its own path is jail-checked: the
    store moves when ``AGENT_MEMORY_DIR`` moves, and a redirect out of memory is a
    write this cycle is not allowed to make.
    """
    try:
        import task_ledger
        ledger = task_ledger.TaskLedger()
        if not inside_jail(getattr(ledger, "path", "")):
            note_refusal("ledger-path", str(getattr(ledger, "path", "")))
            return ""
        task = ledger.add_task(_ledger_title(report))
        ledger.complete_task(task["id"])
        return task["id"]
    except Exception as exc:
        report["errors"].append(f"ledger: {type(exc).__name__}")
        return ""


# ---------------------------------------------------------------------------- core

class _Run:
    """What one cycle accumulates. Legs touch this and the report, nothing global."""

    def __init__(self, trigger: str, values: dict, budget: Budget, now: float,
                 llm) -> None:
        self.trigger = trigger
        self.values = values
        self.budget = budget
        self.now = now
        self.llm = llm
        self.started = time.monotonic()
        self.report = {
            "version": 1,
            "date": datetime.fromtimestamp(now).strftime("%Y-%m-%d"),
            "started_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "trigger": trigger,
            "status": "running",
            "legs": [],
            "refused": [],
            "errors": [],
            "budget": budget.as_dict(),
        }

    def leg(self, name: str, state: str, reason: str | None) -> None:
        self.report["legs"].append({"name": name, "state": state, "reason": reason})


def run_nightly_cycle(*, trigger: str = "manual", values: dict | None = None,
                      now: float | None = None, budget: Budget | None = None,
                      llm=None, only: tuple[str, ...] | None = None,
                      write: bool = True) -> dict:
    """Run the legs in order and return the report. Never raises for an ordinary no.

    Every leg appears in ``legs``, including the ones a switch or a ceiling stopped: an
    absent row is how an audit loses track of what a night actually did.
    """
    values = values or read_values()
    now = time.time() if now is None else now
    budget = budget or Budget(calls=values["SLEEP_MAX_LLM_CALLS"],
                              tokens=values["SLEEP_MAX_TOKENS"],
                              seconds=values["SLEEP_MAX_SECONDS"],
                              artifacts=values["SLEEP_MAX_ARTIFACTS"])
    ctx = _Run(trigger, values, budget, now,
               llm if llm is not None else CountingLLM(budget))
    wanted = set(only or LEG_ORDER)
    halted = False
    with cycle_guard():
        for name in LEG_ORDER:
            if halted:
                ctx.leg(name, "skipped", "cycle stopped on its ceiling")
                continue
            if name not in wanted:
                ctx.leg(name, "skipped", "outside the requested legs")
                continue
            if _abort_requested():
                ctx.report["status"] = "aborted"
                ctx.leg(name, "skipped", "kill switch")
                continue
            spent = budget.spenders()
            if spent and name != "inventory":
                ctx.report["status"] = "ceiling"
                ctx.leg(name, "skipped", "budget spent: " + ",".join(spent))
                continue
            try:
                state, reason = LEGS[name](ctx) or ("ran", None)
            except NightlyCeiling as exc:
                ctx.report["status"] = "ceiling"
                ctx.leg(name, "ceiling", str(exc)[:120])
                halted = True
            except Exception as exc:
                ctx.report["errors"].append(f"{name}: {type(exc).__name__}")
                ctx.leg(name, "failed", type(exc).__name__)
            else:
                ctx.leg(name, state, reason)
        if ctx.report["status"] == "running":
            ctx.report["status"] = "ok"
        # Metering is settled before the workspace task is written, because the task
        # title quotes the call count. Measuring afterwards left every nightly task
        # claiming a silent night, however much it had actually spent.
        ctx.report["budget"] = budget.as_dict()
        ctx.report["seconds"] = round(time.monotonic() - ctx.started, 3)
        if write:
            # The workspace task goes in before the report is written, so the file on
            # disk is the whole record: it carries its own path, the task id, and any
            # refusal the task itself raised. A report that cannot say what the night
            # did to the ledger is a report that has to be read next to another file.
            #
            # Nothing here asks the artifact ceiling first. The task row is the audit
            # trail, not a product of the work, and it is one write per cycle. Gating it
            # meant the night that learned the most was the night that left no record:
            # `experiential_memory.MAX_NEW_RULES` is 3, so the default ceiling of 4 left
            # exactly one slot, and a lowered ceiling lost it on any night.
            ctx.report["ledger_task"] = _write_ledger_task(ctx.report)
        ctx.report["refused"] = refusals()
        ctx.report["summary"] = _summary(ctx.report)
        if write:
            try:
                target = report_dir() / report_name(ctx.report)
                ctx.report["path"] = str(target)
                jail_write(target,
                           json.dumps(ctx.report, indent=2, ensure_ascii=False))
                ctx.report["pruned"] = _prune()
            except NightlyWriteRefused as exc:
                ctx.report["errors"].append(f"report: {exc}")
                ctx.report["status"] = "refused-write"
                ctx.report.pop("path", None)
    return ctx.report


def start_cycle(trigger: str = "catchup",
                only: tuple[str, ...] | None = None, callback=None) -> str:
    """Claim the slot here, then run the cycle on a daemon thread. Returns the verdict.

    Claiming on the caller's thread is the point: when the boot seam and the cron row
    fire close together, exactly one gets ``"busy"`` to show the user instead of two
    threads queueing and one night being distilled twice. ``callback`` runs on the
    worker thread with the report, so a GUI caller hands the text to a Qt signal rather
    than touching a widget.
    """
    if not _SLOT.acquire(blocking=False):
        return "busy"

    def work():
        try:
            report = run_nightly_cycle(trigger=trigger, only=only)
        except Exception as exc:      # a cycle must never take its host down with it
            report = {"status": "failed",
                      "summary": f"Nightly cycle failed: {type(exc).__name__}"}
        finally:
            _SLOT.release()
        if callback is not None:
            try:
                callback(report)
            except Exception:
                pass

    threading.Thread(target=work, daemon=True, name="nightly-cycle").start()
    return "started"


def report_line(report: dict) -> str:
    """The chat-safe one-liner for a report: the summary, plus where the record lives."""
    line = str(report.get("summary") or _summary(report))
    path = report.get("path")
    return f"{line} | {path}" if path else line


def morning_line() -> str:
    """The line the chat shows at boot, or "" when there is nothing to say.

    The path travels with it because ``conversation.json`` keeps only the last 40
    entries: the report file is the record, this line is the pointer to it.
    """
    _path, report = latest_report()
    return report_line(report) if report else ""


def _cli(argv=None) -> int:
    """``python -m nightly [catchup]`` -- run tonight's cycle now, from a terminal."""
    argv = list(sys.argv[1:] if argv is None else argv)
    trigger = "catchup" if "catchup" in argv else "manual"
    try:
        with cycle_slot():
            report = run_nightly_cycle(trigger=trigger, values=read_values())
    except NightlyBusy as exc:
        print(f"[nightly] {exc}")
        return 1
    print(report.get("summary", ""))
    print(f"[nightly] {report.get('status')} -> {report.get('path', 'not written')}")
    return 0 if report.get("status") in ("ok", "ceiling") else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
