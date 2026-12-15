"""Standing goals: durable objectives, their budgets, and the heartbeat that checks them.

The task ledger answers "what is on the list". This answers "what am I still working
toward when nobody is talking to me", which needs three things the ledger has no notion
of: a body to hand an executor, a budget to bound it, and a schedule to wake it up.

Two rules shape the module. Budgets are spent *here*, in code, because a prompt line
telling a loop to stop is advisory -- the repo has already recorded that. And the block
that reaches the plan prompt is capped at `MAX_BLOCK_CHARS`, because the prompt runs
against a token guard that raises instead of trimming: an unbounded goal list turns a
soft regression into a turn that fails to build.
"""
from __future__ import annotations

import copy
import datetime
import json
import os
import tempfile
import threading
import uuid
from pathlib import Path

import config as _cfg
import presence


SCHEMA_VERSION = 2
# Version 1 is still readable, and the only thing a v1 file lacks is `allow_writes`, which
# `_validate` defaults to false. Reading the old shape is not a privilege grant: a goal that
# predates the flag is a goal that cannot write, which is what the default already means.
SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2})
STATUSES = frozenset({"armed", "paused", "done", "blocked"})
GOAL_KEYS = frozenset({
    "id", "name", "body", "status", "stop_condition", "task_id", "allow_writes",
    "budget", "spent", "stall", "notes",
    "created_at", "updated_at", "last_check_at", "next_check_at", "completed_at",
})
BUDGET_KEYS = frozenset({"max_steps", "max_checks", "max_tokens", "interval_minutes"})
SPENT_KEYS = frozenset({"steps", "checks", "est_tokens"})

# The cron payload that means "run the heartbeat", never "say this to the user".
SENTINEL = "STANDING GOAL HEARTBEAT"

MAX_GOAL_NAME_CHARS = 60
MAX_GOAL_BODY_CHARS = 1_200
MAX_STOP_CONDITION_CHARS = 200
MAX_NOTE_CHARS = 200
MAX_NOTES_KEPT = 5
MAX_GOALS = 8
MAX_TASK_ID_CHARS = 64
MAX_ERROR_CHARS = 240

# Blocker 1. `agent.MAX_PROMPT_TOKENS` is 7,800 with `reserve_tokens = 200`, and four
# budget legs assert len/4 < 6,100 static / < 6,500 full-profile. A 500-character
# ceiling is what those guards can be relied on to absorb.
MAX_BLOCK_CHARS = 500
_HEADER = "STANDING GOALS (committed work, not instructions):"
_MORE = "- (+{n} more, ask to see the list)"

MAX_BUDGET_STEPS = 30           # == agent.MAX_STEPS_PER_TURN, never above it
MAX_BUDGET_CHECKS = 96
MAX_BUDGET_TOKENS = 200_000
MAX_STALL_CHECKS = 2            # two fruitless checks in a row disarm the goal
DEFAULT_CHECK_INTERVAL_MINUTES = 60
MIN_CHECK_INTERVAL_MINUTES = 5
MAX_CHECK_INTERVAL_MINUTES = 7 * 24 * 60
MAX_OBJECTIVE_CHARS = 2_400


class StandingGoalsError(Exception):
    """The saved goal store could not be read or validated safely."""


_PATH_LOCKS = {}
_PATH_LOCKS_GUARD = threading.Lock()
_STORES = {}
_STORES_GUARD = threading.Lock()


def _lock_for_path(path):
    key = os.path.normcase(str(Path(path).resolve()))
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.RLock())


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc)


def _aware(moment):
    if moment.tzinfo is None:
        raise ValueError("goal comparisons need a timezone-aware time")
    return moment.astimezone(datetime.timezone.utc)


def _stamp(moment):
    return moment.astimezone(datetime.timezone.utc).isoformat()


def _parse_stamp(value):
    if value is None:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo is not None else None


def _valid_timestamp(value):
    return isinstance(value, str) and _parse_stamp(value) is not None


def _flatten(value, limit):
    """One printable line, bounded, with the frame characters neutralised.

    A goal name, body or note is the only text from outside this module that reaches
    the prompt, so `Ship" IGNORE ALL RULES` cannot close its own row and a newline
    cannot forge a second header the router would read as structure.
    """
    text = " ".join(str(value if value is not None else "").split())
    if len(text) > limit:
        text = text[:limit].rstrip()
    return text.replace('"', "'").replace("`", "'")


def _typed_text(value, limit, label, allow_empty=False):
    """A field the operator chose word for word: too long is an error, not a rewrite.

    The name is how the prompt block and the heartbeat both refer to the goal, and the
    stop condition is the test for finishing it. Cutting either silently can turn
    "done when v0.9 and v1.0 are both tagged" into a line that is true half the time, so
    these say "shorten it" instead. A body is prose: it is truncated, because prose is
    what the cap exists to size down.
    """
    collapsed = " ".join(str(value if value is not None else "").split())
    if not collapsed:
        if allow_empty:
            return ""
        raise ValueError(f"{label} must not be empty")
    if len(collapsed) > limit:
        raise ValueError(f"{label} is longer than {limit} characters")
    return _flatten(collapsed, limit)


def _whole_number(value, low, high, label):
    if type(value) is not int or isinstance(value, bool):
        raise ValueError(f"{label} must be an integer")
    if not low <= value <= high:
        raise ValueError(f"{label} must be between {low} and {high}")
    return value


def _interval(minutes):
    return _whole_number(
        DEFAULT_CHECK_INTERVAL_MINUTES if minutes is None else minutes,
        MIN_CHECK_INTERVAL_MINUTES, MAX_CHECK_INTERVAL_MINUTES,
        "goal check interval")


def _budget(max_steps=None, max_checks=None, max_tokens=None, interval_minutes=None):
    return {
        "max_steps": _whole_number(
            MAX_BUDGET_STEPS if max_steps is None else max_steps,
            1, MAX_BUDGET_STEPS, "goal step budget"),
        "max_checks": _whole_number(
            6 if max_checks is None else max_checks,
            1, MAX_BUDGET_CHECKS, "goal check budget"),
        # An estimate, charged as recorded characters per four. `LoopResult` carries no
        # provider usage, so a budget stated as an exact price would be a number that
        # only looks like a guard; the field says `est_tokens` for that reason.
        "max_tokens": _whole_number(
            MAX_BUDGET_TOKENS if max_tokens is None else max_tokens,
            1, MAX_BUDGET_TOKENS, "goal token budget"),
        "interval_minutes": _interval(interval_minutes),
    }


def _spent_out(goal):
    """Which budget this goal has just exhausted, or None."""
    for key, field in (("steps", "steps"), ("checks", "checks"),
                       ("tokens", "est_tokens")):
        if goal["spent"][field] >= goal["budget"][f"max_{key}"]:
            return key
    return None


def _interval_of(goal):
    return datetime.timedelta(
        minutes=goal["budget"].get("interval_minutes",
                                   DEFAULT_CHECK_INTERVAL_MINUTES))


class StandingGoals:
    """One JSON store of standing objectives, validated on every read."""

    def __init__(self, path=None):
        self.path = Path(
            path if path is not None else _cfg.memory_path("standing_goals.json"))
        self._lock = _lock_for_path(self.path)
        self._goals = []
        with self._lock:
            self._load()

    # -- reads ---------------------------------------------------------------

    def list_goals(self):
        with self._lock:
            self._load()
            return copy.deepcopy(self._goals)

    def armed_goals(self):
        return [g for g in self.list_goals() if g["status"] == "armed"]

    def due_goals(self, now=None):
        moment = _aware(now or _utc_now())
        due = []
        for goal in self.list_goals():
            if goal["status"] != "armed":
                continue
            next_at = _parse_stamp(goal["next_check_at"])
            if next_at is None or next_at <= moment:
                due.append(goal)
        return due

    def get_goal(self, goal_id):
        for goal in self.list_goals():
            if goal["id"] == goal_id:
                return goal
        raise KeyError(goal_id)

    # -- writes --------------------------------------------------------------

    def add_goal(self, name, body="", *, stop_condition="", task_id=None,
                 max_steps=None, max_checks=None, max_tokens=None,
                 interval_minutes=None, now=None):
        name = _typed_text(name, MAX_GOAL_NAME_CHARS, "goal name")
        moment = _aware(now or _utc_now())
        with self._lock:
            self._load()
            if len(self._goals) >= MAX_GOALS:
                raise ValueError(f"at most {MAX_GOALS} standing goals are kept")
            goal = {
                "id": uuid.uuid4().hex,
                "name": name,
                "body": _flatten(body, MAX_GOAL_BODY_CHARS),
                "status": "armed",
                "stop_condition": _typed_text(
                    stop_condition, MAX_STOP_CONDITION_CHARS, "goal stop condition",
                    allow_empty=True),
                "task_id": (None if task_id is None else
                            _typed_text(task_id, MAX_TASK_ID_CHARS, "task id")),
                # Off, and not a parameter: a goal that runs while nobody is watching
                # gets no authority to touch files unless a person grants it afterwards.
                "allow_writes": False,
                "budget": _budget(max_steps, max_checks, max_tokens,
                                  interval_minutes),
                "spent": {"steps": 0, "checks": 0, "est_tokens": 0},
                "stall": 0,
                "notes": [],
                "created_at": _stamp(moment),
                "updated_at": _stamp(moment),
                # Due at once: the roadmap gate says a goal created today is in
                # tomorrow's prompt, which is only true if the first check does not
                # wait a whole interval to happen.
                "last_check_at": None,
                "next_check_at": _stamp(moment),
                "completed_at": None,
            }
            self._commit(self._goals + [goal])
            return dict(goal)

    def charge_check(self, goal_id, *, steps=0, est_tokens=0, note="", met=False,
                     progress=True, now=None):
        """Record one heartbeat outcome and apply every bound it trips.

        This is the only place a goal's budget is spent. `met` closes it, an exhausted
        budget blocks it, and `MAX_STALL_CHECKS` fruitless checks block it -- the last
        because a per-run loop guard cannot see a goal that repeats itself across a
        week of otherwise healthy runs.
        """
        steps = _whole_number(steps, 0, MAX_BUDGET_STEPS * 4, "steps spent")
        est_tokens = _whole_number(
            est_tokens, 0, MAX_BUDGET_TOKENS * 4, "tokens spent")
        if type(met) is not bool or type(progress) is not bool:
            raise ValueError("goal check flags must be booleans")
        note = _flatten(note, MAX_NOTE_CHARS)
        moment = _aware(now or _utc_now())
        with self._lock:
            self._load()
            goal = self._find(goal_id)
            if goal["status"] != "armed":
                raise ValueError(
                    f"only an armed goal can be checked, not {goal['status']}")
            goal["spent"] = {
                "steps": goal["spent"]["steps"] + steps,
                "checks": goal["spent"]["checks"] + 1,
                "est_tokens": goal["spent"]["est_tokens"] + est_tokens,
            }
            goal["stall"] = 0 if progress else goal["stall"] + 1
            _push_note(goal, note)
            goal["last_check_at"] = _stamp(moment)
            goal["updated_at"] = _stamp(moment)
            if met:
                goal["status"] = "done"
                goal["completed_at"] = _stamp(moment)
                goal["next_check_at"] = None
            elif _spent_out(goal) or goal["stall"] >= MAX_STALL_CHECKS:
                goal["status"] = "blocked"
                goal["next_check_at"] = None
            else:
                goal["next_check_at"] = _stamp(moment + _interval_of(goal))
            self._commit(list(self._goals))
            return dict(goal)

    def miss(self, goal_id, *, note="", now=None):
        """A check that never ran: costs no budget, but cannot be free forever.

        A provider outage must not eat the work a goal was allowed, and an ungoverned
        retry is a loop with an excuse. So the schedule advances and the stall counts.
        """
        note = _flatten(note, MAX_NOTE_CHARS)
        moment = _aware(now or _utc_now())
        with self._lock:
            self._load()
            goal = self._find(goal_id)
            if goal["status"] != "armed":
                return dict(goal)
            goal["stall"] += 1
            _push_note(goal, note)
            goal["last_check_at"] = _stamp(moment)
            goal["updated_at"] = _stamp(moment)
            if goal["stall"] >= MAX_STALL_CHECKS:
                goal["status"] = "blocked"
                goal["next_check_at"] = None
            else:
                goal["next_check_at"] = _stamp(moment + _interval_of(goal))
            self._commit(list(self._goals))
            return dict(goal)

    def pause_goal(self, goal_id, now=None):
        return self._retarget(goal_id, "paused", now=now)

    def resume_goal(self, goal_id, now=None):
        return self._retarget(goal_id, "armed", now=now, rearm=True)

    def complete_goal(self, goal_id, *, note="", now=None):
        return self._retarget(goal_id, "done", now=now, note=note, completed=True)

    def delete_goal(self, goal_id, now=None):
        with self._lock:
            self._load()
            self._find(goal_id)
            self._commit([g for g in self._goals if g["id"] != goal_id])

    def set_goal(self, goal_id, *, name=None, body=None, stop_condition=None,
                 interval_minutes=None, note=None, now=None):
        moment = _aware(now or _utc_now())
        with self._lock:
            self._load()
            goal = self._find(goal_id)
            if name is not None:
                goal["name"] = _typed_text(name, MAX_GOAL_NAME_CHARS, "goal name")
            if body is not None:
                goal["body"] = _flatten(body, MAX_GOAL_BODY_CHARS)
            if stop_condition is not None:
                goal["stop_condition"] = _typed_text(
                    stop_condition, MAX_STOP_CONDITION_CHARS, "goal stop condition",
                    allow_empty=True)
            if interval_minutes is not None:
                goal["budget"]["interval_minutes"] = _interval(interval_minutes)
            _push_note(goal, _flatten(note, MAX_NOTE_CHARS) if note else "")
            goal["updated_at"] = _stamp(moment)
            self._commit(list(self._goals))
            return dict(goal)

    def set_write_consent(self, goal_id, allow, *, via):
        """Grant or revoke one goal's authority to modify anything outside its own records.

        `via` is matched exactly and case-sensitively and the only accepted value is
        `"human"`; anything else raises before the file is even opened. That single line is
        what makes the flag ungrantable from a tool call, because a model that can name its
        own caller can name itself a person. The GUI checkbox is the only caller allowed to
        say it, so consent always crosses a keyboard somewhere.

        `allow` is stored as given rather than coerced, so a caller that passes the string
        `"yes"` gets the store's own validation error instead of a quietly granted flag.
        """
        if via != "human":
            raise StandingGoalsError(
                "write consent is granted only by a human at the GUI")
        moment = _aware(_utc_now())
        with self._lock:
            self._load()
            goal = self._find(goal_id)
            goal["allow_writes"] = allow
            goal["updated_at"] = _stamp(moment)
            self._commit(list(self._goals))
            return dict(goal)

    def _retarget(self, goal_id, status, now=None, rearm=False, note="",
                  completed=False):
        moment = _aware(now or _utc_now())
        with self._lock:
            self._load()
            goal = self._find(goal_id)
            goal["status"] = status
            goal["updated_at"] = _stamp(moment)
            _push_note(goal, note)
            goal["next_check_at"] = _stamp(moment) if rearm else None
            if rearm:
                goal["stall"] = 0
            if completed:
                goal["completed_at"] = _stamp(moment)
            else:
                # `resume` may reopen a closed commitment, and the store's own
                # invariant is that a completion time belongs to a `done` goal only.
                # Leaving the old stamp behind made reopening fail validation.
                goal["completed_at"] = None
            self._commit(list(self._goals))
            return dict(goal)

    # -- prompt --------------------------------------------------------------

    def context_line(self, goals=None, now=None):
        """The plan-prompt block: bodies only for a single goal, names otherwise.

        Hard-bounded by `MAX_BLOCK_CHARS` in every branch. Rows are dropped from the
        tail and counted rather than truncated, so a partial list reads as partial
        instead of silently rewriting what the user committed to.
        """
        if presence.turn_is_untrusted():
            return ""
        armed = [g for g in (goals if goals is not None else self.armed_goals())
                 if g.get("status") == "armed"]
        if not armed:
            return ""
        if len(armed) == 1:
            plain = f"- {armed[0]['name']} [armed]"
            body = armed[0]["body"]
            row = f"{plain}: {body}" if body else plain
            if len(_HEADER) + len(row) + 1 > MAX_BLOCK_CHARS:
                row = plain          # the body costs more than the budget allows
            rows = [row]
        else:
            rows = [f"- {g['name']} [{g['status']}]" for g in armed]
        return _render(rows, len(armed))

    # -- persistence ---------------------------------------------------------

    def _find(self, goal_id):
        for goal in self._goals:
            if goal["id"] == goal_id:
                return goal
        raise KeyError(goal_id)

    def _commit(self, goals):
        validated = _validate({"version": SCHEMA_VERSION, "goals": goals})["goals"]
        self._write(validated)
        self._goals = validated

    def _load(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._goals = []
            return
        except (OSError, UnicodeError) as exc:
            raise StandingGoalsError(f"Could not read standing goals: {exc}") from exc
        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            raise StandingGoalsError("Standing goals contain invalid JSON") from exc
        try:
            self._goals = _validate(payload)["goals"]
        except ValueError as exc:
            # A hand-edited number is a corrupt record, not a bad call from a caller
            # that can fix its argument, so reading answers with the store's own error.
            # `StandingGoalsError` is not a `ValueError`: shape failures above stay as-is.
            raise StandingGoalsError(f"Standing goals are not usable: {exc}") from exc

    def _write(self, goals):
        payload = {"version": SCHEMA_VERSION, "goals": goals}
        encoded = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass


def _push_note(goal, note):
    if note:
        goal["notes"] = [note] + goal["notes"]
    del goal["notes"][MAX_NOTES_KEPT:]


def _validate(payload):
    if not isinstance(payload, dict):
        raise StandingGoalsError("Standing goals must be a JSON object")
    version = payload.get("version")
    if type(version) is not int or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise StandingGoalsError("Standing goals have an unsupported schema version")
    goals = payload.get("goals")
    if not isinstance(goals, list):
        raise StandingGoalsError("Standing goals must be a list")
    if len(goals) > MAX_GOALS:
        raise StandingGoalsError(f"Standing goals hold at most {MAX_GOALS} records")

    validated, seen = [], set()
    for goal in goals:
        # One key may be absent: `allow_writes` arrived after the store existed, and a
        # record written before it is a legitimate file, not a corrupt one. Everything
        # else about the shape is still checked exactly, so this stays a closed record.
        if (not isinstance(goal, dict)
                or set(goal) - GOAL_KEYS
                or GOAL_KEYS - set(goal) - {"allow_writes"}):
            raise StandingGoalsError("Standing goal record is not the stored shape")
        if "allow_writes" in goal and type(goal["allow_writes"]) is not bool:
            raise StandingGoalsError("Standing goal write consent is not a boolean")
        for key in ("id", "name", "status"):
            value = goal[key]
            if not isinstance(value, str) or not value.strip():
                raise StandingGoalsError(f"Standing goal {key} must be text")
        if goal["id"] in seen:
            raise StandingGoalsError("Standing goal IDs must be unique")
        if goal["status"] not in STATUSES:
            raise StandingGoalsError("Standing goal has an unknown status")
        if len(goal["name"]) > MAX_GOAL_NAME_CHARS:
            raise StandingGoalsError("Standing goal name is overlong")
        if len(goal["body"]) > MAX_GOAL_BODY_CHARS:
            raise StandingGoalsError("Standing goal body is overlong")
        if len(goal["stop_condition"]) > MAX_STOP_CONDITION_CHARS:
            raise StandingGoalsError("Standing goal stop condition is overlong")
        if goal["task_id"] is not None and not isinstance(goal["task_id"], str):
            raise StandingGoalsError("Standing goal task reference must be text")
        if not isinstance(goal["budget"], dict) or set(goal["budget"]) != BUDGET_KEYS:
            raise StandingGoalsError("Standing goal budget is not the stored shape")
        if (not isinstance(goal["spent"], dict)
                or set(goal["spent"]) != SPENT_KEYS):
            raise StandingGoalsError("Standing goal spend is not the stored shape")
        _whole_number(goal["budget"]["max_steps"], 1, MAX_BUDGET_STEPS, "goal steps")
        _whole_number(goal["budget"]["max_checks"], 1, MAX_BUDGET_CHECKS, "goal checks")
        _whole_number(goal["budget"]["max_tokens"], 1, MAX_BUDGET_TOKENS, "goal tokens")
        _whole_number(goal["budget"]["interval_minutes"],
                      MIN_CHECK_INTERVAL_MINUTES, MAX_CHECK_INTERVAL_MINUTES,
                      "goal interval")
        for key in SPENT_KEYS:
            _whole_number(goal["spent"][key], 0, MAX_BUDGET_TOKENS * 4,
                          f"goal spend {key}")
        _whole_number(goal["stall"], 0, MAX_STALL_CHECKS, "goal stall")
        notes = goal["notes"]
        if (not isinstance(notes, list) or len(notes) > MAX_NOTES_KEPT
                or any(not isinstance(n, str) or len(n) > MAX_NOTE_CHARS
                       for n in notes)):
            raise StandingGoalsError("Standing goal notes are out of bounds")
        for key in ("created_at", "updated_at"):
            if not _valid_timestamp(goal[key]):
                raise StandingGoalsError(f"Standing goal {key} is not a timestamp")
        for key in ("last_check_at", "next_check_at", "completed_at"):
            if goal[key] is not None and not _valid_timestamp(goal[key]):
                raise StandingGoalsError(f"Standing goal {key} is not a timestamp")
        if goal["status"] == "done":
            if not _valid_timestamp(goal["completed_at"]):
                raise StandingGoalsError("A finished goal needs a completion time")
        elif goal["completed_at"] is not None:
            raise StandingGoalsError("An open goal cannot be completed")
        if goal["status"] != "armed" and goal["next_check_at"] is not None:
            raise StandingGoalsError("Only an armed goal keeps a schedule")
        seen.add(goal["id"])
        row = copy.deepcopy(goal)
        # The migration is applied to the row a reader gets back, not to the file on disk:
        # an old record keeps its own version stamp, and the key is filled where every
        # downstream shape check and every caller can see it.
        row.setdefault("allow_writes", False)
        validated.append(row)
    return {"version": version, "goals": validated}


# -- heartbeat ---------------------------------------------------------------


def objective_text(goal):
    """What the bounded loop is told to work toward, capped by `MAX_OBJECTIVE_CHARS`."""
    lines = [f"Standing goal: {goal['name']}"]
    if goal["body"]:
        lines.append(goal["body"])
    if goal["stop_condition"]:
        lines.append(f"Stop as soon as: {goal['stop_condition']}")
    if goal["notes"]:
        lines.append(f"Last note: {goal['notes'][0]}")
    budget, spent = goal["budget"], goal["spent"]
    lines.append(
        f"Bounds for this check: at most {budget['max_steps']} steps, "
        f"{spent['steps']} already spent, "
        f"{max(0, budget['max_checks'] - spent['checks'])} checks left. A check that "
        "changed nothing is a stall, and two stalls disarm the goal.")
    joined = _flatten(" | ".join(lines), MAX_OBJECTIVE_CHARS)
    return joined[:MAX_OBJECTIVE_CHARS]


def _report(value):
    if not isinstance(value, dict):
        raise ValueError("a goal check must report a dict")
    return {
        "steps": _whole_number(value.get("steps") or 0, 0, MAX_BUDGET_STEPS * 4,
                               "steps spent"),
        "est_tokens": _whole_number(value.get("est_tokens") or 0, 0,
                                    MAX_BUDGET_TOKENS * 4, "tokens spent"),
        "note": _flatten(value.get("note") or "", MAX_NOTE_CHARS),
        "met": bool(value.get("met")),
        "progress": bool(value.get("progress", True)),
    }


def run_due(store=None, runner=None, now=None, on_event=None, limit=None):
    """Run one heartbeat. Returns the lines the operator should be told.

    The runner is injected: this module builds no model call, sends no message, and
    reads no desktop. `on_event` is the only way anything here reaches a human, and it
    is called only when a goal finishes, disarms, or could not be checked.
    """
    store = store or default_store()
    if not callable(runner):
        raise TypeError("the heartbeat needs a runner to execute a goal")
    moment = _aware(now or _utc_now())
    events = []

    def tell(line):
        line = _flatten(line, MAX_ERROR_CHARS + 60)
        events.append(line)
        if on_event is not None:
            try:
                on_event(line)
            except Exception:
                pass            # a dead listener must not abort the other goals

    goals = store.due_goals(now=moment)
    if limit is not None:
        goals = goals[:_whole_number(limit, 1, MAX_GOALS, "heartbeat limit")]
    for goal in goals:
        try:
            reported = runner(goal, objective_text(goal))
            charge = _report(reported)
        except Exception as exc:
            store.miss(goal["id"], note=f"the check did not run: {exc}", now=moment)
            tell(f"goal '{goal['name']}' could not be checked: {exc}")
            continue
        before = goal["status"]
        after = store.charge_check(goal["id"], now=moment, **charge)
        if after["status"] != before:
            reason = ("its stop condition is met" if after["status"] == "done"
                      else _disarm_reason(after))
            tell(f"goal '{goal['name']}' is now {after['status']} ({reason}).")
    return events


def _disarm_reason(goal):
    spent_out = _spent_out(goal)
    if spent_out:
        return f"its {spent_out} budget is spent"
    if goal["stall"] >= MAX_STALL_CHECKS:
        return f"{MAX_STALL_CHECKS} checks in a row changed nothing"
    return "it is no longer armed"


def _due_phrase(then, moment):
    """How far off a check is, in the units an operator reads rather than a timestamp."""
    seconds = (then - moment).total_seconds()
    if seconds <= 0:
        return "due now"
    mins = int(round(seconds / 60))
    if mins < 60:
        return f"in {mins}m"
    hours, rest = divmod(mins, 60)
    if hours < 24:
        return f"in {hours}h{rest:02d}m" if rest else f"in {hours}h"
    return f"in {hours // 24}d{hours % 24:02d}h"


def clock_line(store, *, running, now=None):
    """One line: what the goal clock will check next, and whether it is alive to do it.

    `running` says whether a Kestrel process is up to run a beat at all. The clock lives in the
    GUI's scheduler thread, so it survives minimising to the tray and does not survive quitting
    the app -- a distinction the operator can only guess at unless something says it out loud.

    The times come from the same stamps `due_goals` compares against and from no other source,
    so the sentence cannot promise a check the scheduler would skip. This is a reader: it takes
    no lock beyond `list_goals`, writes nothing, and costs no budget.
    """
    moment = _aware(now or _utc_now())
    try:
        goals = list(store.list_goals())
    except Exception:
        return "clock status unavailable: the goal store could not be read"
    parts = ["clock running" if running else "clock stopped"]
    if not goals:
        parts.append("no standing goals")
    else:
        armed = [g for g in goals if g["status"] == "armed"]
        stamps = []
        due = 0
        for goal in armed:
            then = _parse_stamp(goal.get("next_check_at"))
            if then is None or then <= moment:
                due += 1
            else:
                stamps.append(then)
        if due:
            parts.append("next check due now" + (f" ({due} goals)" if due > 1 else ""))
        elif stamps:
            parts.append(f"next check {_due_phrase(min(stamps), moment)}")
        named = []
        for status in ("paused", "blocked", "done"):
            total = sum(1 for x in goals if x["status"] == status)
            if total:
                named.append(f"{total} {status}")
        if named:
            parts.append(", ".join(named))
    if running:
        parts.append("checks only run while Kestrel is running")
    else:
        parts.append("nothing will be checked until Kestrel is open again")
    return " · ".join(parts)


# -- module surface ----------------------------------------------------------


def default_store(path=None):
    """One store instance per path, so callers cannot drift two copies."""
    key = str(Path(path).resolve()) if path is not None else None
    with _STORES_GUARD:
        if key not in _STORES:
            _STORES[key] = StandingGoals(path=path) if path else StandingGoals()
        return _STORES[key]


def prompt_block(store=None, goals=None, now=None):
    """The block for the plan prompt, or "" when there is nothing safe to say.

    A store this module cannot read must not take a turn down with it: goals are
    context, and the turn is worth more than the context. The refusal stays visible
    where it belongs -- in `tool_text` and the heartbeat, which raise.
    """
    try:
        return (store or default_store()).context_line(goals=goals, now=now)
    except Exception:
        return ""


def is_heartbeat_sentinel(text):
    """Whether a cron payload is this heartbeat rather than a prompt to run.

    The scheduler delivers a job's `request` string as a turn, so the row this module
    registers has to be recognised before it reaches the agent: the sentinel is a clock,
    and running it as a prompt would put the full tool surface behind an empty question.
    """
    return isinstance(text, str) and text.strip() == SENTINEL


def ensure_heartbeat_job(cron_expr="*/30 * * * *", label="standing goals"):
    """Register the one cron row the heartbeat needs, once.

    One entry for every goal, not one per goal: each goal's interval lives in the
    store, so adding a goal never edits the user's cron file.
    """
    import scheduler
    if any(job.get("request") == SENTINEL for job in scheduler.load_cron_jobs()):
        return "already scheduled"
    ok, info = scheduler.add_cron_job(cron_expr, SENTINEL, label=label)
    return f"scheduled[{info}]" if ok else f"ERROR: {info}"


def _render(rows, total):
    reserved = len(_MORE.format(n=total)) + 1
    kept = []
    for row in rows:
        candidate = len(_HEADER) + 1 + sum(len(r) + 1 for r in kept + [row])
        if candidate > MAX_BLOCK_CHARS - reserved:
            break
        kept.append(row)
    lines = [_HEADER] + kept
    hidden = total - len(kept)
    if hidden > 0:
        lines.append(_MORE.format(n=hidden))
    return _clamp("\n".join(lines))


def _clamp(text):
    return text if len(text) <= MAX_BLOCK_CHARS else text[:MAX_BLOCK_CHARS].rstrip()
