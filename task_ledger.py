"""Persistent manual task ledger for Kestrel."""
import copy
import datetime
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid

import config as _cfg


SCHEMA_VERSION = 3
SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2, 3})
STATUSES = frozenset({"planned", "active", "done"})
TASK_KEYS = frozenset({
    "id", "title", "status", "created_at", "updated_at", "completed_at",
})
DELEGATION_STATUSES = frozenset({
    "starting", "running", "completed", "failed", "cancelled", "unobserved",
})
ACTIVE_DELEGATION_STATUSES = frozenset({"starting", "running"})
TERMINAL_DELEGATION_STATUSES = DELEGATION_STATUSES - ACTIVE_DELEGATION_STATUSES
DELEGATION_V2_KEYS = frozenset({
    "status", "workspace", "started_at", "updated_at", "finished_at",
    "last_observation", "error", "goal_sha256", "goal_chars",
})
NEW_DELEGATION_KEYS = frozenset({
    "session_id", "exit_code", "num_turns", "verify_exit", "base_commit",
    "verify_cmd",
})
DELEGATION_KEYS = DELEGATION_V2_KEYS | NEW_DELEGATION_KEYS
# Ruling AJ tolerance: v3 records started before verify_cmd joined the schema
# carry the original five new keys and nothing else. The reader must keep
# accepting that 14-key shape or the store's own history fails closed.
DELEGATION_KEYS_NO_VERIFY_CMD = DELEGATION_KEYS - {"verify_cmd"}
MAX_TITLE_LENGTH = 200
MAX_OBSERVATION_CHARS = 500
MAX_DELEGATION_ERROR_CHARS = 500
MAX_GOAL_CHARS = 4_000
MAX_VERIFY_CMD_CHARS = 500
MAX_RUN_ID_CHARS = 64
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PATH_LOCKS = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _lock_for_path(path):
    key = os.path.normcase(str(path.resolve()))
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.RLock())


class TaskLedgerError(Exception):
    """The saved ledger could not be read or validated safely."""


def _utc_now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _valid_timestamp(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _normalize_title(title):
    if not isinstance(title, str):
        raise ValueError("Task title must be text")
    normalized = " ".join(title.split())
    if not normalized or len(normalized) > MAX_TITLE_LENGTH:
        raise ValueError(
            f"Task title must be between 1 and {MAX_TITLE_LENGTH} characters"
        )
    return normalized


def _run_fact_problems(record):
    """Shared accept/reject rules for the six persisted run facts.

    Returns human-readable problem strings; callers raise them in their
    own exception type. The stored values are write-once because
    ``finish_delegation`` refuses to touch a record that is already
    terminal, not because this helper tracks the stored record: it sees
    only the caller's values. ``0`` is storable for the three counters,
    whose merge keys on ``is not None``; ``True`` and ``False`` are
    refused there, and empty or whitespace-only text is refused for the
    two identifier fields (``base_commit`` must additionally be one
    token). ``verify_cmd`` carries exactly the rules the ``delegate_task``
    input guard applies: text of at most ``MAX_VERIFY_CMD_CHARS`` stripped
    characters with no NUL byte, or null.
    """
    problems = []
    for key in ("session_id", "base_commit"):
        value = record.get(key)
        if value is None:
            continue
        if key == "base_commit":
            usable = isinstance(value, str) and len(value.split()) == 1
            rule = "must be a single non-empty token or null"
        else:
            usable = isinstance(value, str) and bool(value.strip())
            rule = "must be non-empty text or null"
        if not usable:
            problems.append(f"Delegation {key} {rule}")
        elif len(value) > MAX_RUN_ID_CHARS:
            problems.append(
                f"Delegation {key} must be at most {MAX_RUN_ID_CHARS}"
                " characters")
    for key in ("exit_code", "num_turns", "verify_exit"):
        value = record.get(key)
        if value is not None and (
                type(value) is not int or isinstance(value, bool)):
            problems.append(f"Delegation {key} must be an integer or null")
    value = record.get("verify_cmd")
    if value is not None and (
            not isinstance(value, str)
            or "\x00" in value
            or len(value.strip()) > MAX_VERIFY_CMD_CHARS):
        problems.append(
            "Delegation verify_cmd must be text of at most "
            f"{MAX_VERIFY_CMD_CHARS} characters with no NUL")
    return problems


class TaskLedger:
    def __init__(self, path=None):
        self.path = Path(
            path if path is not None else _cfg.memory_path("task_ledger.json")
        )
        self._lock = _lock_for_path(self.path)
        self._tasks = []
        self._focused_task_id = None
        self._delegations = {}
        self._loaded_version = None
        with self._lock:
            self._load()

    @property
    def focused_task_id(self):
        with self._lock:
            self._load()
            return self._focused_task_id

    def list_tasks(self):
        with self._lock:
            self._load()
            return copy.deepcopy(self._tasks)

    def add_task(self, title):
        title = _normalize_title(title)
        now = _utc_now()
        task = {
            "id": uuid.uuid4().hex,
            "title": title,
            "status": "planned",
            "created_at": now,
            "updated_at": now,
            "completed_at": None,
        }
        with self._lock:
            self._load()
            self._commit(self._tasks + [task], self._focused_task_id)
        return copy.deepcopy(task)

    def focus_task(self, task_id):
        with self._lock:
            self._load()
            self._find(task_id)
            self._commit(self._tasks, task_id)
            return copy.deepcopy(self._find(task_id))

    def activate_task(self, task_id):
        now = _utc_now()
        with self._lock:
            self._load()
            task = self._find(task_id)
            if task["status"] != "planned":
                raise ValueError("Only planned tasks can be activated")
            tasks = []
            for current in self._tasks:
                updated = dict(current)
                if current["status"] == "active":
                    updated["status"] = "planned"
                    updated["updated_at"] = now
                elif current["id"] == task_id:
                    updated["status"] = "active"
                    updated["updated_at"] = now
                tasks.append(updated)
            self._commit(tasks, self._focused_task_id)
            return copy.deepcopy(self._find(task_id))

    def complete_task(self, task_id):
        now = _utc_now()
        with self._lock:
            self._load()
            task = self._find(task_id)
            if task["status"] == "done":
                raise ValueError("Task is already complete")
            tasks = []
            for current in self._tasks:
                updated = dict(current)
                if current["id"] == task_id:
                    updated["status"] = "done"
                    updated["updated_at"] = now
                    updated["completed_at"] = now
                tasks.append(updated)
            self._commit(tasks, self._focused_task_id)
            return copy.deepcopy(self._find(task_id))

    def complete_task_by_title(self, task_title):
        title = _normalize_title(task_title)
        with self._lock:
            self._load()
            matches = [task for task in self._tasks if task["title"] == title]
            if not matches:
                raise ValueError(f"No task matches title: {title}")
            if len(matches) > 1:
                raise ValueError(f"Multiple tasks match title: {title}")
            return self.complete_task(matches[0]["id"])

    def reopen_task(self, task_id):
        now = _utc_now()
        with self._lock:
            self._load()
            task = self._find(task_id)
            if task["status"] != "done":
                raise ValueError("Only completed tasks can be reopened")
            tasks = []
            for current in self._tasks:
                updated = dict(current)
                if current["id"] == task_id:
                    updated["status"] = "planned"
                    updated["updated_at"] = now
                    updated["completed_at"] = None
                tasks.append(updated)
            self._commit(tasks, self._focused_task_id)
            return copy.deepcopy(self._find(task_id))

    def delete_task(self, task_id):
        with self._lock:
            self._load()
            self._find(task_id)
            tasks = [task for task in self._tasks if task["id"] != task_id]
            focused = self._focused_task_id
            if focused == task_id:
                focused = None
            delegations = dict(self._delegations)
            delegations.pop(task_id, None)
            self._commit(tasks, focused, delegations)

    def start_delegation(self, task_id, workspace, goal_sha256, goal_chars,
                         base_commit=None, verify_cmd=None):
        if not isinstance(workspace, str) or not workspace.strip():
            raise ValueError("Delegation workspace must be non-empty text")
        if not isinstance(goal_sha256, str) or not _SHA256_RE.fullmatch(goal_sha256):
            raise ValueError(
                "Delegation goal hash must be 64 lowercase hex characters")
        if type(goal_chars) is not int or not 1 <= goal_chars <= MAX_GOAL_CHARS:
            raise ValueError("Delegation goal length must be between 1 and 4000")
        problems = _run_fact_problems({"base_commit": base_commit,
                                       "verify_cmd": verify_cmd})
        if problems:
            raise ValueError("; ".join(problems))
        with self._lock:
            self._load()
            task = self._find(task_id)
            if task["status"] != "active":
                raise ValueError("Only the active task can be delegated")
            if any(record["status"] in ACTIVE_DELEGATION_STATUSES
                   for record in self._delegations.values()):
                raise ValueError("Another active delegation already exists")
            now = _utc_now()
            record = {
                "status": "starting",
                "workspace": workspace,
                "started_at": now,
                "updated_at": now,
                "finished_at": None,
                "last_observation": "Approved; delegation submitted.",
                "error": None,
                "goal_sha256": goal_sha256,
                "goal_chars": goal_chars,
                "session_id": None,
                "exit_code": None,
                "num_turns": None,
                "verify_exit": None,
                "base_commit": base_commit,
                "verify_cmd": verify_cmd,
            }
            delegations = dict(self._delegations)
            delegations[task_id] = record
            self._commit(self._tasks, self._focused_task_id, delegations)
            return copy.deepcopy(record)

    def update_delegation(self, task_id, status, last_observation, error=None):
        if status not in ACTIVE_DELEGATION_STATUSES:
            raise ValueError("Delegation updates require an active status")
        if (not isinstance(last_observation, str)
                or len(last_observation) > MAX_OBSERVATION_CHARS):
            raise ValueError(
                "Delegation observation must be text of at most 500 characters")
        if error is not None and (
                not isinstance(error, str)
                or len(error) > MAX_DELEGATION_ERROR_CHARS):
            raise ValueError(
                "Delegation error must be text of at most 500 characters")
        with self._lock:
            self._load()
            self._find(task_id)
            current = self._delegations.get(task_id)
            if current is None or current["status"] not in ACTIVE_DELEGATION_STATUSES:
                raise ValueError("Task has no active delegation")
            updated = dict(current)
            updated.update({
                "status": status,
                "updated_at": _utc_now(),
                "last_observation": last_observation,
                "error": error,
            })
            delegations = dict(self._delegations)
            delegations[task_id] = updated
            self._commit(self._tasks, self._focused_task_id, delegations)
            return copy.deepcopy(updated)

    def finish_delegation(self, task_id, status, last_observation, error=None,
                          *, session_id=None, exit_code=None, num_turns=None,
                          verify_exit=None, verify_cmd=None):
        if status not in TERMINAL_DELEGATION_STATUSES:
            raise ValueError("Delegation finish requires a terminal status")
        if (not isinstance(last_observation, str)
                or len(last_observation) > MAX_OBSERVATION_CHARS):
            raise ValueError(
                "Delegation observation must be text of at most 500 characters")
        if error is not None and (
                not isinstance(error, str)
                or len(error) > MAX_DELEGATION_ERROR_CHARS):
            raise ValueError(
                "Delegation error must be text of at most 500 characters")
        problems = _run_fact_problems({
            "session_id": session_id,
            "exit_code": exit_code,
            "num_turns": num_turns,
            "verify_exit": verify_exit,
            "verify_cmd": verify_cmd,
        })
        if problems:
            raise ValueError("; ".join(problems))
        with self._lock:
            self._load()
            self._find(task_id)
            current = self._delegations.get(task_id)
            if current is None or current["status"] not in ACTIVE_DELEGATION_STATUSES:
                raise ValueError("Task has no active delegation")
            now = _utc_now()
            updated = dict(current)
            updated.update({
                "status": status,
                "updated_at": now,
                "finished_at": now,
                "last_observation": last_observation,
                "error": error,
            })
            if session_id is not None:
                updated["session_id"] = session_id
            if exit_code is not None:
                updated["exit_code"] = exit_code
            if num_turns is not None:
                updated["num_turns"] = num_turns
            if verify_exit is not None:
                updated["verify_exit"] = verify_exit
            if verify_cmd is not None:
                updated["verify_cmd"] = verify_cmd
            delegations = dict(self._delegations)
            delegations[task_id] = updated
            self._commit(self._tasks, self._focused_task_id, delegations)
            return copy.deepcopy(updated)

    def get_delegation(self, task_id):
        with self._lock:
            self._load()
            return copy.deepcopy(self._delegations[task_id])

    def list_delegations(self):
        with self._lock:
            self._load()
            return copy.deepcopy(self._delegations)

    def recover_delegations(self):
        with self._lock:
            self._load()
            recoveries = 0
            now = _utc_now()
            delegations = copy.deepcopy(self._delegations)
            for record in delegations.values():
                if record["status"] in ACTIVE_DELEGATION_STATUSES:
                    record.update({
                        "status": "unobserved",
                        "updated_at": now,
                        "finished_at": now,
                        "last_observation": "Monitoring lost on restart.",
                        "error": "MONITORING_LOST_ON_RESTART",
                    })
                    recoveries += 1
            if recoveries:
                self._commit(self._tasks, self._focused_task_id, delegations)
            return recoveries

    def _find(self, task_id):
        for task in self._tasks:
            if task["id"] == task_id:
                return task
        raise KeyError(task_id)

    def _commit(self, tasks, focused_task_id, delegations=None):
        if delegations is None:
            delegations = self._delegations
        self._write(tasks, focused_task_id, delegations)
        self._tasks = tasks
        self._focused_task_id = focused_task_id
        self._delegations = delegations
        self._loaded_version = SCHEMA_VERSION

    def _load(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._tasks = []
            self._focused_task_id = None
            self._delegations = {}
            return
        except (OSError, UnicodeError) as exc:
            raise TaskLedgerError(f"Could not read task ledger: {exc}") from exc

        try:
            payload = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            raise TaskLedgerError("Task ledger contains invalid JSON") from exc

        self._tasks, self._focused_task_id, self._delegations, self._loaded_version = (
            self._validate(payload)
        )

    @staticmethod
    def _validate(payload):
        if not isinstance(payload, dict):
            raise TaskLedgerError("Task ledger must be a JSON object")
        version = payload.get("version")
        if type(version) is not int or version not in SUPPORTED_SCHEMA_VERSIONS:
            raise TaskLedgerError("Task ledger has an unsupported schema version")
        tasks = payload.get("tasks")
        focused = payload.get("focused_task_id")
        if not isinstance(tasks, list):
            raise TaskLedgerError("Task ledger tasks must be a list")
        if focused is not None and not isinstance(focused, str):
            raise TaskLedgerError("Focused task ID must be text or null")

        validated = []
        seen_ids = set()
        active_count = 0
        for task in tasks:
            if not isinstance(task, dict) or set(task) != TASK_KEYS:
                raise TaskLedgerError("Task ledger contains an invalid task record")
            task_id = task["id"]
            title = task["title"]
            status = task["status"]
            completed_at = task["completed_at"]
            if not isinstance(task_id, str) or not task_id or task_id in seen_ids:
                raise TaskLedgerError("Task IDs must be unique non-empty text")
            if not isinstance(title, str) or not title or title != title.strip():
                raise TaskLedgerError("Task ledger contains an invalid task title")
            if len(title) > MAX_TITLE_LENGTH:
                raise TaskLedgerError("Task ledger contains an overlong task title")
            if not isinstance(status, str) or status not in STATUSES:
                raise TaskLedgerError("Task ledger contains an invalid task status")
            if not _valid_timestamp(task["created_at"]):
                raise TaskLedgerError("Task ledger contains an invalid creation time")
            if not _valid_timestamp(task["updated_at"]):
                raise TaskLedgerError("Task ledger contains an invalid update time")
            if status == "done":
                if not _valid_timestamp(completed_at):
                    raise TaskLedgerError("Completed tasks need a completion time")
            elif completed_at is not None:
                raise TaskLedgerError("Open tasks cannot have a completion time")
            if status == "active":
                active_count += 1
            seen_ids.add(task_id)
            validated.append(dict(task))

        if active_count > 1:
            raise TaskLedgerError("Task ledger cannot contain multiple active tasks")
        if focused is not None and focused not in seen_ids:
            raise TaskLedgerError("Task ledger focus refers to a missing task")
        if version == 1:
            delegations = {}
        else:
            delegations = TaskLedger._validate_delegations(
                payload.get("delegations"), seen_ids)
        return validated, focused, delegations, version

    @staticmethod
    def _validate_delegations(delegations, seen_ids):
        if not isinstance(delegations, dict):
            raise TaskLedgerError("Task ledger delegations must be an object")
        validated = {}
        active_count = 0
        for task_id, record in delegations.items():
            if task_id not in seen_ids:
                raise TaskLedgerError("Delegation refers to a missing task")
            if not isinstance(record, dict) or set(record) not in (
                    DELEGATION_KEYS, DELEGATION_KEYS_NO_VERIFY_CMD,
                    DELEGATION_V2_KEYS):
                raise TaskLedgerError(
                    "Task ledger contains an invalid delegation record")
            record = dict(record)
            for key in NEW_DELEGATION_KEYS:
                record.setdefault(key, None)
            status = record["status"]
            if not isinstance(status, str) or status not in DELEGATION_STATUSES:
                raise TaskLedgerError(
                    "Task ledger contains an invalid delegation status")
            workspace = record["workspace"]
            if not isinstance(workspace, str) or not workspace.strip():
                raise TaskLedgerError("Delegation workspace must be non-empty text")
            if not _valid_timestamp(record["started_at"]):
                raise TaskLedgerError("Delegation contains an invalid start time")
            if not _valid_timestamp(record["updated_at"]):
                raise TaskLedgerError("Delegation contains an invalid update time")
            if status in ACTIVE_DELEGATION_STATUSES:
                if record["finished_at"] is not None:
                    raise TaskLedgerError(
                        "Active delegations cannot have a finish time")
                active_count += 1
            elif not _valid_timestamp(record["finished_at"]):
                raise TaskLedgerError("Terminal delegations need a finish time")
            observation = record["last_observation"]
            if (not isinstance(observation, str)
                    or len(observation) > MAX_OBSERVATION_CHARS):
                raise TaskLedgerError(
                    "Delegation observation is invalid or too long")
            error = record["error"]
            if error is not None and (
                    not isinstance(error, str)
                    or len(error) > MAX_DELEGATION_ERROR_CHARS):
                raise TaskLedgerError("Delegation error is invalid or too long")
            digest = record["goal_sha256"]
            if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
                raise TaskLedgerError("Delegation goal hash is invalid")
            goal_chars = record["goal_chars"]
            if type(goal_chars) is not int or not 1 <= goal_chars <= MAX_GOAL_CHARS:
                raise TaskLedgerError("Delegation goal length is invalid")
            problems = _run_fact_problems(record)
            if problems:
                raise TaskLedgerError("; ".join(problems))
            validated[task_id] = dict(record)
        if active_count > 1:
            raise TaskLedgerError(
                "Task ledger cannot contain multiple active delegations")
        return validated

    def _write(self, tasks, focused_task_id, delegations):
        payload = {
            "version": SCHEMA_VERSION,
            "focused_task_id": focused_task_id,
            "tasks": tasks,
            "delegations": delegations,
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, indent=2
        ) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent
        )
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
