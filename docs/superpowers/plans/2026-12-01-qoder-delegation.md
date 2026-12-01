# Qoder Delegation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let Kestrel delegate one active Task Master task to Qoder IDE in one reusable workspace, monitor it with bounded screenshot analysis, and persist honest delegation state in the existing task ledger.

**Architecture:** Extend `task_ledger.json` to migration-safe schema v2, keep the existing verified Qoder clipboard/keyboard submission path, and add one fixed worktree plus one bounded monitor thread. The native `delegate_task` tool coordinates approval, submission, and monitoring; the existing Qt approval/activity surfaces show progress and Stop/shutdown always state that Qoder may still be running.

**Tech Stack:** Python 3.11.9, PySide6 offscreen Qt, `unittest`, Git worktrees, `mss`, pygetwindow, pyperclip, pyautogui, and the existing DeepSeek vision path.

**Spec:** `docs/superpowers/specs/2026-11-30-qoder-delegation-design.md`

## Global Constraints

- No automatic repair, retry, re-delegation, reset, clean, commit, push, merge, rebase, or Task Master completion.
- Never expose secrets, raw credentials, or sensitive config values; reading `.env` secrets is forbidden, and only presence/shape may be checked.
- High-risk actions remain default-deny with allowlists, task-level approval, and a kill switch.
- Do not commit or push without explicit authorization. Commit steps in this plan are deferred until the user authorizes them.
- `task_ledger.py` schema v2 is authorized for this slice only; version 1 task records remain unchanged.
- Use one workspace at `<repository-parent>/AgentBot-qoder-workspace` and one branch, `kestrel-qoder`.
- Preserve the public `delegate_to_qoder(prompt, goal)` signature and exact success message.
- Do not change `/task` or `/autonomous` behavior.
- No new pages, windows, splitters, Focus Mode, or TaskWorkspace layout changes.
- Phone integration remains deferred.
- The full native tool catalog remains visible; the static plan prompt must stay at or below 4,100 estimated tokens using `len(text) // 4`.
- Write failing tests first, run focused regressions, and run offscreen Qt verification.
- A real Qoder IDE smoke requires separate approval because it uses the external Qoder service and may consume quota.
- The known pre-existing sandbox ACL failure is handled according to the user's standing instruction; do not hide new failures.

## File Structure

- Modify `task_ledger.py`: schema v2 validation, migration, delegation lifecycle, atomic deletion/recovery.
- Modify `qoder_delegate.py`: fixed-workspace preflight/creation, Qoder IDE launch/window selection, longer-lived busy guard, internal task-submission limits, temporary workspace-window capture.
- Create `qoder_monitor.py`: bounded observation loop, strict vision-response parsing, redaction, terminal status handling, cancellation.
- Modify `agent.py`: Qoder runtime context, `delegate_task`, `list_tasks` enrichment, registry/native schema, prompt/routing metadata.
- Modify `native_tools.py`: only if the existing object-input adapter does not already preserve `delegate_task`; add explicit coverage.
- Modify `prompt_catalog.py`: compact `delegate_task` metadata and routing keywords.
- Modify `skills/core_tools/SKILL.md`: exact `delegate_task` input contract and safety semantics.
- Modify `agent_gui_qt.py`: Qoder approval card/bridge, worker runtime hand-off, progress signals, startup recovery, Stop/new-chat/shutdown/kill-switch cancellation, ledger payload enrichment.
- Create `tests/test_task_ledger_delegations.py`, `tests/test_qoder_workspace.py`, `tests/test_qoder_monitor.py`, and `tests/test_qoder_delegation_integration.py`.
- Modify `tests/test_task_ledger.py`, `tests/test_qoder_delegate.py`, `tests/test_task_tools.py`, `tests/test_native_tools.py`, `tests/test_tool_registry.py`, `tests/test_gui_task_ledger.py`, and `tests/test_gui_stop.py`.

---

### Task 1: Migrate the Task Ledger to Schema v2

**Files:**
- Modify: `task_ledger.py`
- Test: `tests/test_task_ledger.py`
- Create: `tests/test_task_ledger_delegations.py`

**Interfaces:**
- Consumes: existing `TaskLedger` locking, atomic `_commit`, and task lifecycle methods.
- Produces:
  - `SCHEMA_VERSION = 2`
  - `DELEGATION_STATUSES`
  - `ACTIVE_DELEGATION_STATUSES`
  - `DELEGATION_KEYS`
  - `TaskLedger.start_delegation(task_id, workspace, goal_sha256, goal_chars) -> dict`
  - `TaskLedger.update_delegation(task_id, status, last_observation, error=None) -> dict`
  - `TaskLedger.finish_delegation(task_id, status, last_observation, error=None) -> dict`
  - `TaskLedger.get_delegation(task_id) -> dict`
  - `TaskLedger.list_delegations() -> dict`
  - `TaskLedger.recover_delegations() -> int`

- [ ] **Step 1: Update existing schema assertions and add failing delegation tests**

Change the two existing version assertions in `tests/test_task_ledger.py` from `1` to `2`, and assert `payload["delegations"] == {}` after the first task mutation. Keep the hand-written version 1 fixtures valid.

Create `tests/test_task_ledger_delegations.py` with the following tests.

```python
"""Schema v2 delegation persistence and recovery tests."""
import copy
import datetime
import hashlib
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import task_ledger


class TaskLedgerDelegationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        self.task = self.ledger.add_task("Active delegation")
        self.ledger.activate_task(self.task["id"])
        self.other = self.ledger.add_task("Other task")
        self.goal = "Run the focused parser tests"
        self.digest = hashlib.sha256(self.goal.encode("utf-8")).hexdigest()

    def start(self, ledger=None):
        return (ledger or self.ledger).start_delegation(
            self.task["id"], "C:/Users/USER/AgentBot-qoder-workspace",
            self.digest, len(self.goal))

    def payload(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_version_one_read_does_not_rewrite_and_first_mutation_migrates(self):
        legacy = {
            "version": 1,
            "focused_task_id": None,
            "tasks": [{
                "id": "legacy", "title": "Legacy", "status": "planned",
                "created_at": "2026-11-30T12:00:00+00:00",
                "updated_at": "2026-11-30T12:00:00+00:00",
                "completed_at": None,
            }],
        }
        original = json.dumps(legacy).encode("utf-8")
        self.path.write_bytes(original)
        loaded = task_ledger.TaskLedger(self.path)
        self.assertEqual(loaded.list_tasks()[0]["id"], "legacy")
        self.assertEqual(self.path.read_bytes(), original)
        loaded.add_task("Migrates on write")
        self.assertEqual(self.payload()["version"], 2)
        self.assertEqual(self.payload()["delegations"], {})

    def test_delegation_round_trip_does_not_store_raw_goal_or_prompt(self):
        record = self.start()
        self.assertEqual(record["status"], "starting")
        self.assertIsNone(record["finished_at"])
        self.assertEqual(record["goal_sha256"], self.digest)
        self.assertEqual(record["goal_chars"], len(self.goal))
        self.assertEqual(self.ledger.get_delegation(self.task["id"]), record)
        self.assertEqual(self.ledger.list_delegations(), {self.task["id"]: record})
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn(self.goal, raw)
        self.assertNotIn("raw prompt", raw)
        self.assertEqual(task_ledger.TaskLedger(self.path).get_delegation(
            self.task["id"]), record)

    def test_only_one_active_delegation_can_exist_across_instances(self):
        self.start()
        other = self.ledger.add_task("Other")
        self.ledger.activate_task(other["id"])
        second = task_ledger.TaskLedger(self.path)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "active delegation"):
            second.start_delegation(
                other["id"], "C:/workspace", self.digest, len(self.goal))
        self.assertEqual(self.path.read_bytes(), original)

    def test_concurrent_starts_have_one_winner(self):
        first = task_ledger.TaskLedger(self.path)
        second = task_ledger.TaskLedger(self.path)
        barrier = threading.Barrier(2)
        outcomes = []

        def start(ledger):
            barrier.wait(timeout=2)
            try:
                ledger.start_delegation(
                    self.task["id"], "C:/workspace", self.digest, len(self.goal))
            except Exception as exc:
                outcomes.append(exc)
            else:
                outcomes.append("started")

        threads = [
            threading.Thread(target=start, args=(first,)),
            threading.Thread(target=start, args=(second,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=2)
        self.assertEqual(outcomes.count("started"), 1)
        self.assertEqual(len([exc for exc in outcomes if isinstance(exc, Exception)]), 1)
        self.assertEqual(len(self.ledger.list_delegations()), 1)

    def test_update_and_finish_preserve_task_status(self):
        self.start()
        running = self.ledger.update_delegation(
            self.task["id"], "running", "Tests are still running.")
        self.assertEqual(running["status"], "running")
        completed = self.ledger.finish_delegation(
            self.task["id"], "completed", "tests passed")
        self.assertEqual(completed["status"], "completed")
        self.assertIsNotNone(completed["finished_at"])
        self.assertEqual(self.ledger.list_tasks()[0]["status"], "active")

    def test_delete_removes_delegation_in_the_same_commit(self):
        self.start()
        self.ledger.delete_task(self.task["id"])
        self.assertEqual([task["id"] for task in self.ledger.list_tasks()],
                         [self.other["id"]])
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.payload()["delegations"], {})

    def test_recovery_marks_starting_and_running_unobserved(self):
        self.start()
        self.ledger.update_delegation(self.task["id"], "running", "Working")
        count = self.ledger.recover_delegations()
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(count, 1)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITORING_LOST_ON_RESTART")
        self.assertIsNotNone(record["finished_at"])
        self.assertEqual(self.ledger.recover_delegations(), 0)

    def test_invalid_delegation_records_fail_without_rewriting(self):
        self.start()
        valid = self.payload()
        mutations = []
        bad_status = copy.deepcopy(valid)
        bad_status["delegations"][self.task["id"]]["status"] = "unknown"
        mutations.append(bad_status)
        bad_hash = copy.deepcopy(valid)
        bad_hash["delegations"][self.task["id"]]["goal_sha256"] = "ABC"
        mutations.append(bad_hash)
        bad_time = copy.deepcopy(valid)
        bad_time["delegations"][self.task["id"]]["started_at"] = "2026-11-30T12:00:00"
        mutations.append(bad_time)
        bad_reference = copy.deepcopy(valid)
        bad_reference["delegations"]["missing"] = copy.deepcopy(
            bad_reference["delegations"][self.task["id"]])
        mutations.append(bad_reference)
        bad_finished = copy.deepcopy(valid)
        bad_finished["delegations"][self.task["id"]]["finished_at"] = (
            "2026-11-30T12:01:00+00:00")
        mutations.append(bad_finished)
        two_active = copy.deepcopy(valid)
        two_active["delegations"][self.other["id"]] = copy.deepcopy(
            two_active["delegations"][self.task["id"]])
        mutations.append(two_active)
        for payload in mutations:
            with self.subTest(payload=payload):
                original = json.dumps(payload).encode("utf-8")
                self.path.write_bytes(original)
                with self.assertRaises(task_ledger.TaskLedgerError):
                    task_ledger.TaskLedger(self.path)
                self.assertEqual(self.path.read_bytes(), original)

    def test_failed_atomic_write_rolls_back_delegation_memory(self):
        original = self.path.read_bytes()
        with mock.patch.object(task_ledger.os, "replace",
                               side_effect=OSError("replace failed")):
            with self.assertRaises(OSError):
                self.start()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(list(self.path.parent.glob("task_ledger.json.*.tmp")), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
```

- [ ] **Step 2: Run the ledger tests and verify they fail for the missing v2 API**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_ledger tests.test_task_ledger_delegations -v
```

Expected: failures report schema version `1` instead of `2` and missing delegation methods.

- [ ] **Step 3: Implement schema v2 validation and migration**

Add these constants and helpers near the existing schema constants.

```python
import hashlib
import re

SCHEMA_VERSION = 2
DELEGATION_STATUSES = frozenset({
    "starting", "running", "completed", "failed", "cancelled", "unobserved",
})
ACTIVE_DELEGATION_STATUSES = frozenset({"starting", "running"})
TERMINAL_DELEGATION_STATUSES = DELEGATION_STATUSES - ACTIVE_DELEGATION_STATUSES
DELEGATION_KEYS = frozenset({
    "status", "workspace", "started_at", "updated_at", "finished_at",
    "last_observation", "error", "goal_sha256", "goal_chars",
})
MAX_OBSERVATION_CHARS = 500
MAX_DELEGATION_ERROR_CHARS = 500
MAX_GOAL_CHARS = 4_000
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
```

Add `self._delegations = {}` and `self._loaded_version = None` in `TaskLedger.__init__`. Replace `_load` so missing files reset all three fields and valid files assign the four values returned by `_validate`.

Replace `_validate` with a version-aware implementation: keep the existing task validation unchanged, accept version `1` or `2`, require a `delegations` object for version `2`, and validate every delegation with this helper.

```python
@staticmethod
def _validate_delegations(delegations, seen_ids):
    if not isinstance(delegations, dict):
        raise TaskLedgerError("Task ledger delegations must be an object")
    validated = {}
    active_count = 0
    for task_id, record in delegations.items():
        if task_id not in seen_ids:
            raise TaskLedgerError("Delegation refers to a missing task")
        if not isinstance(record, dict) or set(record) != DELEGATION_KEYS:
            raise TaskLedgerError("Task ledger contains an invalid delegation record")
        status = record["status"]
        if not isinstance(status, str) or status not in DELEGATION_STATUSES:
            raise TaskLedgerError("Task ledger contains an invalid delegation status")
        workspace = record["workspace"]
        if not isinstance(workspace, str) or not workspace.strip():
            raise TaskLedgerError("Delegation workspace must be non-empty text")
        if not _valid_timestamp(record["started_at"]):
            raise TaskLedgerError("Delegation contains an invalid start time")
        if not _valid_timestamp(record["updated_at"]):
            raise TaskLedgerError("Delegation contains an invalid update time")
        if status in ACTIVE_DELEGATION_STATUSES:
            if record["finished_at"] is not None:
                raise TaskLedgerError("Active delegations cannot have a finish time")
            active_count += 1
        elif not _valid_timestamp(record["finished_at"]):
            raise TaskLedgerError("Terminal delegations need a finish time")
        observation = record["last_observation"]
        if not isinstance(observation, str) or len(observation) > MAX_OBSERVATION_CHARS:
            raise TaskLedgerError("Delegation observation is invalid or too long")
        error = record["error"]
        if error is not None and (
                not isinstance(error, str) or len(error) > MAX_DELEGATION_ERROR_CHARS):
            raise TaskLedgerError("Delegation error is invalid or too long")
        digest = record["goal_sha256"]
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise TaskLedgerError("Delegation goal hash is invalid")
        goal_chars = record["goal_chars"]
        if type(goal_chars) is not int or not 1 <= goal_chars <= MAX_GOAL_CHARS:
            raise TaskLedgerError("Delegation goal length is invalid")
        validated[task_id] = dict(record)
    if active_count > 1:
        raise TaskLedgerError("Task ledger cannot contain multiple active delegations")
    return validated
```

Have `_validate` return `(validated, focused, delegations, version)`. Version `1` returns an empty delegation map. Version `2` validates `payload.get("delegations")`.

- [ ] **Step 4: Implement delegation lifecycle methods and preserve records across task mutations**

Change `_commit` and `_write` to carry delegation state on every write.

```python
def _commit(self, tasks, focused_task_id, delegations=None):
    if delegations is None:
        delegations = self._delegations
    self._write(tasks, focused_task_id, delegations)
    self._tasks = tasks
    self._focused_task_id = focused_task_id
    self._delegations = delegations
    self._loaded_version = SCHEMA_VERSION


def _write(self, tasks, focused_task_id, delegations):
    payload = {
        "version": SCHEMA_VERSION,
        "focused_task_id": focused_task_id,
        "tasks": tasks,
        "delegations": delegations,
    }
    # Keep the existing mkstemp/flush/fsync/os.replace implementation unchanged.
```

Update `delete_task` to remove the matching delegation before committing.

```python
delegations = dict(self._delegations)
delegations.pop(task_id, None)
self._commit(tasks, focused, delegations)
```

Add the public delegation methods.

```python
def start_delegation(self, task_id, workspace, goal_sha256, goal_chars):
    if not isinstance(workspace, str) or not workspace.strip():
        raise ValueError("Delegation workspace must be non-empty text")
    if not isinstance(goal_sha256, str) or not _SHA256_RE.fullmatch(goal_sha256):
        raise ValueError("Delegation goal hash must be 64 lowercase hex characters")
    if type(goal_chars) is not int or not 1 <= goal_chars <= MAX_GOAL_CHARS:
        raise ValueError("Delegation goal length must be between 1 and 4000")
    with self._lock:
        self._load()
        task = self._find(task_id)
        if task["status"] != "active":
            raise ValueError("Only the active task can be delegated")
        if any(record["status"] in ACTIVE_DELEGATION_STATUSES
               for record in self._delegations.values()):
            raise ValueError("Another Qoder delegation is already active")
        now = _utc_now()
        record = {
            "status": "starting",
            "workspace": workspace,
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
            "last_observation": "Approved; preparing Qoder IDE.",
            "error": None,
            "goal_sha256": goal_sha256,
            "goal_chars": goal_chars,
        }
        delegations = dict(self._delegations)
        delegations[task_id] = record
        self._commit(self._tasks, self._focused_task_id, delegations)
        return copy.deepcopy(record)


def update_delegation(self, task_id, status, last_observation, error=None):
    if status not in ACTIVE_DELEGATION_STATUSES:
        raise ValueError("Delegation updates require an active status")
    if not isinstance(last_observation, str) or len(last_observation) > MAX_OBSERVATION_CHARS:
        raise ValueError("Delegation observation must be text of at most 500 characters")
    if error is not None and (
            not isinstance(error, str) or len(error) > MAX_DELEGATION_ERROR_CHARS):
        raise ValueError("Delegation error must be text of at most 500 characters")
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


def finish_delegation(self, task_id, status, last_observation, error=None):
    if status not in TERMINAL_DELEGATION_STATUSES:
        raise ValueError("Delegation finish requires a terminal status")
    if not isinstance(last_observation, str) or len(last_observation) > MAX_OBSERVATION_CHARS:
        raise ValueError("Delegation observation must be text of at most 500 characters")
    if error is not None and (
            not isinstance(error, str) or len(error) > MAX_DELEGATION_ERROR_CHARS):
        raise ValueError("Delegation error must be text of at most 500 characters")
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
```

- [ ] **Step 5: Run the ledger tests and verify they pass**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_ledger tests.test_task_ledger_delegations -v
```

Expected: all ledger tests pass, including version 1 migration, concurrent starts, invalid records, deletion, and restart recovery.

- [ ] **Step 6: Commit only if authorized**

```bash
git add task_ledger.py tests/test_task_ledger.py tests/test_task_ledger_delegations.py
git commit -m "feat(tasks): persist Qoder delegation state"
```

Do not run this step without explicit user authorization.

---

### Task 2: Add the Fixed Workspace and Guarded Qoder Submission

**Files:**
- Modify: `qoder_delegate.py`
- Test: `tests/test_qoder_delegate.py`
- Create: `tests/test_qoder_workspace.py`

**Interfaces:**
- Consumes: existing `QoderWindow`, `find_qoder_windows`, focus checks, clipboard/keyboard sequence, and `_delegate_lock`.
- Produces:
  - `WORKSPACE_NAME = "AgentBot-qoder-workspace"`
  - `WORKSPACE_BRANCH = "kestrel-qoder"`
  - `TASK_MAX_PROMPT_CHARS = 6_000`
  - `TASK_MAX_GOAL_CHARS = 4_000`
  - `default_workspace(repo_root) -> Path`
  - `preflight_workspace(repo_root, workspace=None, create=False) -> Path`
  - `resolve_qoder_executable(env=None, which=None) -> str`
  - `open_workspace_window(workspace, *, env=None, find_windows=None, launch=None, sleep=time.sleep, monotonic=time.monotonic) -> QoderWindow`
  - `find_workspace_window(workspace, find_windows=None) -> QoderWindow`
  - `begin_task_delegation() -> Callable[[], None]`
  - `submit_task_prompt(prompt, goal, window, *, os_module=None, clipboard=None, keyboard=None, sleep=time.sleep, stop_event=None) -> str`
  - `capture_workspace_window(workspace, *, find_windows=None) -> str`

- [ ] **Step 1: Write failing workspace and busy-guard tests**

Create `tests/test_qoder_workspace.py`. Use real temporary Git repositories and fake process/window boundaries; do not capture screenshots or send input.

```python
"""Fixed Qoder workspace and submission-guard tests."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_delegate as qd


class FakeKeyboard:
    def __init__(self):
        self.events = []

    def hotkey(self, *keys):
        self.events.append(("hotkey", keys))

    def press(self, key):
        self.events.append(("press", key))


class FakeClipboard:
    def __init__(self):
        self.value = "previous"
        self.copies = []

    def paste(self):
        return self.value

    def copy(self, text):
        self.copies.append(text)
        self.value = text


class FakeOS:
    def __init__(self, hwnd):
        self.hwnd = hwnd
        self.kill = False

    def ensure_kill_switch(self):
        pass

    def kill_switch_active(self):
        return self.kill

    def foreground_window(self):
        return self.hwnd

    def activate_window(self, hwnd, maximize=False):
        self.hwnd = hwnd
        return True


class QoderWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "AgentBot"
        self.repo.mkdir()
        self.git(self.repo, "init")
        self.git(self.repo, "config", "user.email", "tests@example.invalid")
        self.git(self.repo, "config", "user.name", "Tests")
        (self.repo / "README.md").write_text("test\n", encoding="utf-8")
        self.git(self.repo, "add", "README.md")
        self.git(self.repo, "commit", "-m", "initial")
        self.git(self.repo, "branch", "-M", "main")
        self.workspace = qd.default_workspace(self.repo)
        self.window = qd.QoderWindow(
            hwnd=42, title="AgentBot-qoder-workspace - Qoder IDE",
            process="Qoder IDE.exe", left=0, top=0, width=1200, height=800)

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, text=True, capture_output=True,
            check=True).stdout.strip()

    def test_workspace_is_created_once_on_the_fixed_branch(self):
        self.assertEqual(qd.preflight_workspace(self.repo, create=True), self.workspace)
        self.assertEqual(qd.preflight_workspace(self.repo, create=True), self.workspace)
        self.assertEqual(self.git(self.workspace, "branch", "--show-current"),
                         "kestrel-qoder")
        self.assertEqual(len(self.git(self.repo, "worktree", "list", "--porcelain")
                             .split("worktree ")) - 1, 2)

    def test_dirty_workspace_is_refused_without_cleaning(self):
        qd.preflight_workspace(self.repo, create=True)
        (self.workspace / "untracked.txt").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(qd.DelegateError, "dirty"):
            qd.preflight_workspace(self.repo)
        self.assertTrue((self.workspace / "untracked.txt").exists())

    def test_workspace_behind_main_is_refused_without_fast_forward(self):
        qd.preflight_workspace(self.repo, create=True)
        (self.repo / "README.md").write_text("main advanced\n", encoding="utf-8")
        self.git(self.repo, "add", "README.md")
        self.git(self.repo, "commit", "-m", "advance main")
        with self.assertRaisesRegex(qd.DelegateError, "behind main"):
            qd.preflight_workspace(self.repo)
        self.assertNotEqual(self.git(self.workspace, "rev-parse", "HEAD"),
                            self.git(self.repo, "rev-parse", "main"))

    def test_wrong_branch_is_refused_without_repair(self):
        qd.preflight_workspace(self.repo, create=True)
        self.git(self.workspace, "checkout", "-b", "wrong-branch")
        with self.assertRaisesRegex(qd.DelegateError, "branch"):
            qd.preflight_workspace(self.repo)
        self.assertEqual(self.git(self.workspace, "branch", "--show-current"),
                         "wrong-branch")

    def test_existing_workspace_window_is_preferred(self):
        with mock.patch.object(qd, "find_qoder_windows", return_value=[self.window]), \
                mock.patch.object(qd, "resolve_qoder_executable") as resolve:
            self.assertEqual(qd.open_workspace_window(self.workspace), self.window)
        resolve.assert_not_called()

    def test_missing_executable_is_refused_before_input(self):
        with mock.patch.object(qd, "find_qoder_windows", return_value=[]), \
                mock.patch.object(qd, "resolve_qoder_executable",
                                  side_effect=qd.DelegateError("Qoder IDE not found")):
            with self.assertRaisesRegex(qd.DelegateError, "not found"):
                qd.open_workspace_window(self.workspace)

    def test_raw_submission_is_blocked_while_task_guard_is_active(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        clipboard = FakeClipboard()
        keyboard = FakeKeyboard()
        result = qd.delegate_to_qoder(
            "build", os_module=FakeOS(self.window.hwnd),
            find_windows=lambda: [self.window], clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None)
        self.assertIn("Task Master", result)
        self.assertEqual(clipboard.copies, [])
        self.assertEqual(keyboard.events, [])

    def test_second_task_guard_is_refused(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        with self.assertRaisesRegex(qd.DelegateError, "already active"):
            qd.begin_task_delegation()

    def test_task_submission_preserves_prompt_and_success_message(self):
        keyboard = FakeKeyboard()
        clipboard = FakeClipboard()
        result = qd.submit_task_prompt(
            "line one\nline two", "tests passed", self.window,
            os_module=FakeOS(self.window.hwnd), clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None)
        self.assertEqual(result, qd.SUCCESS_MESSAGE)
        self.assertEqual(clipboard.copies, ["line one\nline two", "previous"])
        self.assertEqual(keyboard.events, [
            ("hotkey", ("ctrl", "l")),
            ("hotkey", ("ctrl", "v")),
            ("press", "enter"),
        ])

    def test_task_submission_honors_a_stop_before_any_input(self):
        import threading
        keyboard = FakeKeyboard()
        clipboard = FakeClipboard()
        stop_event = threading.Event()
        stop_event.set()
        result = qd.submit_task_prompt(
            "build", "tests passed", self.window,
            os_module=FakeOS(self.window.hwnd), clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None, stop_event=stop_event)
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertEqual(clipboard.copies, [])
        self.assertEqual(keyboard.events, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
```

Add backward-compatibility assertions to `tests/test_qoder_delegate.py` that the raw tool still rejects prompts over 4,000 characters and goals over 500 characters.

- [ ] **Step 2: Run the new tests and verify they fail on missing workspace APIs**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_workspace tests.test_qoder_delegate -v
```

Expected: failures report missing `default_workspace`, `preflight_workspace`, `begin_task_delegation`, and `submit_task_prompt`.

- [ ] **Step 3: Implement fixed-workspace preflight and creation**

Add imports for `pathlib`, `shutil`, `subprocess`, and `tempfile`. Add the constants and process-local guard.

```python
WORKSPACE_NAME = "AgentBot-qoder-workspace"
WORKSPACE_BRANCH = "kestrel-qoder"
QODER_WINDOW_WAIT_SECONDS = 10
TASK_MAX_PROMPT_CHARS = 6_000
TASK_MAX_GOAL_CHARS = 4_000
_task_guard_lock = threading.Lock()
_task_delegation_active = False
_task_guard_generation = 0


def default_workspace(repo_root):
    return Path(repo_root).resolve().parent / WORKSPACE_NAME


def begin_task_delegation():
    global _task_delegation_active, _task_guard_generation
    with _task_guard_lock:
        if _task_delegation_active:
            raise DelegateError("A Task Master Qoder delegation is already active")
        _task_delegation_active = True
        _task_guard_generation += 1
        token = _task_guard_generation

    def release():
        global _task_delegation_active
        with _task_guard_lock:
            if _task_guard_generation == token:
                _task_delegation_active = False

    return release


def _task_delegation_is_active():
    with _task_guard_lock:
        return _task_delegation_active


def _git_result(repo_root, *args):
    try:
        return subprocess.run(
            ["git", *args], cwd=str(repo_root), text=True, capture_output=True,
            timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DelegateError(f"Git command failed: {exc}") from exc


def _git(repo_root, *args):
    result = _git_result(repo_root, *args)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "git command failed").strip()
        raise DelegateError(detail)
    return result.stdout.strip()


def _same_path(left, right):
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(
        str(Path(right).resolve()))


def _git_path(base, value):
    path = Path(value)
    return path if path.is_absolute() else Path(base) / path


def preflight_workspace(repo_root, workspace=None, create=False):
    repo_root = Path(repo_root).resolve()
    workspace = Path(workspace or default_workspace(repo_root)).resolve()
    if not workspace.exists():
        if not create:
            raise DelegateError(f"Qoder workspace does not exist: {workspace}")
        branch = _git_result(
            repo_root, "show-ref", "--verify", "--quiet",
            f"refs/heads/{WORKSPACE_BRANCH}")
        if branch.returncode == 0:
            _git(repo_root, "worktree", "add", str(workspace), WORKSPACE_BRANCH)
        elif branch.returncode == 1:
            _git(repo_root, "worktree", "add", "-b", WORKSPACE_BRANCH,
                 str(workspace), "HEAD")
        else:
            raise DelegateError((branch.stderr or "Could not inspect branch").strip())
    if not workspace.is_dir():
        raise DelegateError(f"Qoder workspace is not a directory: {workspace}")
    root = _git(workspace, "rev-parse", "--show-toplevel")
    if not _same_path(root, workspace):
        raise DelegateError("Qoder workspace path is not the Git worktree root")
    repo_common = _git_path(
        repo_root, _git(repo_root, "rev-parse", "--git-common-dir"))
    workspace_common = _git_path(
        workspace, _git(workspace, "rev-parse", "--git-common-dir"))
    if not _same_path(repo_common, workspace_common):
        raise DelegateError("Qoder workspace belongs to another Git repository")
    branch = _git(workspace, "branch", "--show-current")
    if branch != WORKSPACE_BRANCH:
        raise DelegateError(
            f"Qoder workspace branch must be {WORKSPACE_BRANCH}; found {branch or 'detached HEAD'}")
    status = _git(workspace, "status", "--porcelain")
    if status:
        raise DelegateError(
            "Qoder workspace is dirty; clean or preserve its changes manually before delegating")
    behind = _git_result(workspace, "rev-list", "--count", "HEAD..main")
    if behind.returncode != 0:
        raise DelegateError((behind.stderr or "Could not compare main").strip())
    if int(behind.stdout.strip() or "0") > 0:
        raise DelegateError(
            "Qoder workspace is behind main; update it manually before delegating")
    return workspace
```

- [ ] **Step 4: Implement executable resolution and workspace-window selection**

Add these functions. The help check prevents a different `qoder` product from being launched as if it were the IDE.

```python
def resolve_qoder_executable(env=None, which=None):
    env = os.environ if env is None else env
    which = shutil.which if which is None else which
    candidates = []
    configured = str(env.get("QODER_IDE_PATH") or "").strip()
    if configured:
        candidates.append(configured)
    local_app = env.get("LOCALAPPDATA")
    if local_app:
        base = Path(local_app) / "Programs" / "Qoder IDE" / "bin"
        candidates.extend(str(base / name) for name in ("qoder.exe", "qoder.cmd", "qoder"))
    found = which("qoder")
    if found:
        candidates.append(found)
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            result = subprocess.run(
                [candidate, "--help"], text=True, capture_output=True,
                timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        help_text = (result.stdout or "") + (result.stderr or "")
        if result.returncode == 0 and "--new-window" in help_text:
            return str(candidate)
    raise DelegateError(
        "Qoder IDE not found; set QODER_IDE_PATH to a verified qoder executable")


def find_workspace_window(workspace, find_windows=None):
    find_windows = find_windows or find_qoder_windows
    folder = Path(workspace).name.casefold()
    for window in find_windows():
        if folder in window.title.casefold():
            return window
    raise DelegateError("No verified Qoder IDE workspace window was found")


def open_workspace_window(workspace, *, env=None, find_windows=None,
                          launch=None, sleep=time.sleep,
                          monotonic=time.monotonic):
    workspace = Path(workspace).resolve()
    find_windows = find_windows or find_qoder_windows
    try:
        return find_workspace_window(workspace, find_windows)
    except DelegateError:
        pass
    executable = resolve_qoder_executable(env=env)
    if launch is None:
        launch = lambda path: subprocess.Popen(
            [executable, "--new-window", str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        launch(workspace)
    except Exception as exc:
        raise DelegateError(f"Could not launch Qoder IDE: {exc}") from exc
    deadline = monotonic() + QODER_WINDOW_WAIT_SECONDS
    while monotonic() < deadline:
        try:
            return find_workspace_window(workspace, find_windows)
        except DelegateError:
            sleep(0.25)
    raise DelegateError(
        "Qoder IDE did not open a verified workspace window within 10 seconds")
```

- [ ] **Step 5: Extract the existing submission body without changing raw behavior**

Rename the existing body of `delegate_to_qoder` after prompt validation into `_submit_to_window`. The public function keeps discovery and its exact 4,000/500 limits; the internal task function uses the larger limits required by the approved tool contract. Add `class _Cancelled(Exception): pass` beside `_Aborted`, and extend `_check` with an optional stop event.

```python
def _check(os_module, window, stop_event=None):
    if stop_event is not None and stop_event.is_set():
        raise _Cancelled()
    if getattr(os_module, "kill_switch_active", lambda: False)():
        raise _Aborted()
    if os_module.foreground_window() != window.hwnd:
        raise _FocusLost()


def _submit_to_window(prompt, goal, window, *, os_module, clipboard,
                      keyboard, sleep, stop_event=None):
    previous = None
    copied = False
    try:
        if stop_event is not None and stop_event.is_set():
            return "ABORTED: stop was requested before Qoder prompt submission."
        if not _focus_window(window, os_module, sleep):
            return ("ERROR: could not bring Qoder IDE to the foreground; "
                    "refusing to type into another window.")
        try:
            previous = clipboard.paste()
        except Exception:
            previous = None
        try:
            clipboard.copy(prompt)
            copied = True
        except Exception as exc:
            return f"ERROR: could not copy the prompt to the clipboard: {exc}"
        try:
            _check(os_module, window, stop_event)
            keyboard.hotkey(*CHAT_SHORTCUT)
            sleep(SHORTCUT_SETTLE_SECONDS)
            _check(os_module, window, stop_event)
            keyboard.hotkey("ctrl", "v")
            sleep(PASTE_SETTLE_SECONDS)
            _check(os_module, window, stop_event)
            keyboard.press("enter")
            sleep(SUBMIT_SETTLE_SECONDS)
        except _Cancelled:
            return "ABORTED: stop was requested before Qoder prompt submission."
        except _Aborted:
            return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."
        except _FocusLost:
            return ("ERROR: Qoder IDE lost the foreground before the prompt "
                    "was submitted; the prompt may be in the chat but was not "
                    "sent.")
        except Exception as exc:
            if type(exc).__name__ == "FailSafeException":
                return "ABORTED: mouse moved to a screen corner (PyAutoGUI failsafe)."
            return f"ERROR: keyboard input failed: {exc}"
        return SUCCESS_MESSAGE
    finally:
        if copied and previous is not None:
            try:
                clipboard.copy(previous)
            except Exception:
                pass


def _validate_task_prompt(prompt, goal):
    if not isinstance(prompt, str) or not prompt.strip():
        raise DelegateError("delegate_task prompt must be non-empty text")
    if len(prompt) > TASK_MAX_PROMPT_CHARS or "\x00" in prompt:
        raise DelegateError("delegate_task prompt is too long or contains NUL")
    if not isinstance(goal, str) or not goal.strip():
        raise DelegateError("delegate_task goal must be non-empty text")
    if len(goal) > TASK_MAX_GOAL_CHARS or "\x00" in goal:
        raise DelegateError("delegate_task goal is too long or contains NUL")
    return prompt.strip(), goal.strip()


def submit_task_prompt(prompt, goal, window, *, os_module=None,
                       clipboard=None, keyboard=None, sleep=time.sleep,
                       stop_event=None):
    try:
        prompt, goal = _validate_task_prompt(prompt, goal)
    except DelegateError as exc:
        return f"ERROR: {exc}"
    if not _delegate_lock.acquire(blocking=False):
        return "ERROR: another Qoder delegation is already running."
    try:
        try:
            os_module = os_module or __import__("os_control")
            clipboard = _resolve_clipboard(clipboard)
            keyboard = _resolve_keyboard(keyboard)
            os_module.ensure_kill_switch()
        except Exception as exc:
            return f"ERROR: Qoder delegation dependencies unavailable: {exc}"
        if getattr(os_module, "kill_switch_active", lambda: False)():
            return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."
        return _submit_to_window(
            prompt, goal, window, os_module=os_module, clipboard=clipboard,
            keyboard=keyboard, sleep=sleep, stop_event=stop_event)
    finally:
        _delegate_lock.release()
```

Keep the existing public `delegate_to_qoder` discovery code, but add this check inside it before acquiring `_delegate_lock`:

```text
if _task_delegation_is_active():
    return "ERROR: a Task Master Qoder delegation is active; wait for it to finish."
```

Have the public function call `_submit_to_window` after it selects `windows[0]`. Do not change its signature, validation limits, or `SUCCESS_MESSAGE`.

- [ ] **Step 6: Implement temporary workspace-window capture**

This captures only the verified window rectangle and returns a temporary PNG path. `qoder_monitor.py` deletes the file after vision analysis.

```python
def capture_workspace_window(workspace, *, find_windows=None):
    window = find_workspace_window(workspace, find_windows)
    try:
        import mss
    except Exception as exc:
        raise DelegateError(f"Screen capture unavailable: {exc}") from exc
    fd, path = tempfile.mkstemp(prefix="kestrel-qoder-", suffix=".png")
    os.close(fd)
    try:
        with mss.mss() as capture:
            shot = capture.grab({
                "left": int(window.left), "top": int(window.top),
                "width": int(window.width), "height": int(window.height),
            })
            Path(path).write_bytes(mss.tools.to_png(
                shot.rgb, shot.size))
    except Exception:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        raise
    return path
```

- [ ] **Step 7: Run workspace and existing delegation regressions**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_workspace tests.test_qoder_delegate tests.test_autonomous_integration -v
```

Expected: all tests pass, including the existing 63 Qoder/autonomous contracts.

- [ ] **Step 8: Commit only if authorized**

```bash
git add qoder_delegate.py tests/test_qoder_delegate.py tests/test_qoder_workspace.py
git commit -m "feat(qoder): add fixed workspace submission guard"
```

Do not run this step without explicit user authorization.

---

### Task 3: Add the Bounded Qoder Monitor

**Files:**
- Create: `qoder_monitor.py`
- Test: `tests/test_qoder_monitor.py`

**Interfaces:**
- Consumes: schema v2 `update_delegation` and `finish_delegation`.
- Produces:
  - `POLL_INTERVAL_SECONDS = 30`
  - `MAX_DURATION_SECONDS = 1800`
  - `MAX_OBSERVATIONS = 60`
  - `MAX_CONSECUTIVE_FAILURES = 3`
  - `MAX_OBSERVATION_CHARS = 500`
  - `redact_text(text) -> str`
  - `bounded_observation(text) -> str`
  - `parse_observation(raw) -> dict`
  - `QoderMonitor(ledger, task_id, goal, stop_event, capture, analyze, progress, release_guard=None)`
  - `QoderMonitor.start()`, `.stop()`, `.join(timeout=None)`, `.is_alive()`

- [ ] **Step 1: Write failing monitor tests**

Create `tests/test_qoder_monitor.py` with a real temporary ledger and fake timing/capture/analysis boundaries.

```python
"""Bounded Qoder monitor tests; no real screen or network calls."""
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_monitor as qm
import task_ledger


class FakeClock:
    def __init__(self):
        self.value = 0.0
        self.waits = []

    def monotonic(self):
        return self.value

    def wait(self, seconds):
        self.waits.append(seconds)
        self.value += seconds
        return False


class QoderMonitorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        task = self.ledger.add_task("Monitor task")
        self.ledger.activate_task(task["id"])
        self.ledger.start_delegation(
            task["id"], "C:/workspace", "a" * 64, 10)
        self.task_id = task["id"]
        self.clock = FakeClock()
        self.stop = threading.Event()
        self.progress = []
        self.paths = []

    def run_monitor(self, analyses, *, capture_error=None, stop_after=None):
        def capture():
            if capture_error is not None:
                raise capture_error
            path = Path(tempfile.mkstemp(suffix=".png")[1])
            self.paths.append(path)
            return str(path)

        responses = iter(analyses)

        def analyze(path, question):
            self.assertIn("RUNNING", question)
            value = next(responses)
            if isinstance(value, Exception):
                raise value
            return value

        monitor = qm.QoderMonitor(
            self.ledger, self.task_id, "Run parser tests", self.stop,
            capture, analyze, self.progress.append,
            wait=self.clock.wait, monotonic=self.clock.monotonic)
        if stop_after is not None:
            def stopper():
                while monitor.is_alive():
                    if len(self.progress) >= stop_after:
                        monitor.stop()
                        return
                    time.sleep(0.001)
            thread = threading.Thread(target=stopper, daemon=True)
            thread.start()
        monitor.start()
        monitor.join(timeout=2)
        self.assertFalse(monitor.is_alive())
        return monitor

    def test_running_then_done_finishes_completed_without_completing_task(self):
        self.run_monitor([
            json.dumps({"status": "RUNNING", "evidence": "parser tests executing"}),
            json.dumps({"status": "DONE", "evidence": "parser tests passed"}),
        ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(self.ledger.list_tasks()[0]["status"], "active")
        self.assertTrue(any(line.startswith("Qoder:") for line in self.progress))
        self.assertTrue(all(not path.exists() for path in self.paths))

    def test_done_requires_goal_terms_or_success_marker(self):
        self.run_monitor([
            json.dumps({"status": "DONE", "evidence": "still editing files"}),
            json.dumps({"status": "RUNNING", "evidence": "tests passed"}),
        ])
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

    def test_failed_requires_quoted_failure_evidence(self):
        self.run_monitor([
            json.dumps({"status": "FAILED", "evidence": '"AssertionError: parser broke"'}),
        ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "failed")
        self.assertIn("AssertionError", record["last_observation"])

    def test_waiting_stays_running(self):
        self.run_monitor([
            json.dumps({"status": "WAITING", "evidence": "Approve Bash command"}),
            json.dumps({"status": "DONE", "evidence": "build successful"}),
        ])
        self.assertTrue(any("user input" in line.lower() for line in self.progress))
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

    def test_malformed_output_counts_as_failure_and_finishes_unobserved(self):
        self.run_monitor(["not json", "not json", "not json"])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITOR_UNAVAILABLE")

    def test_capture_failures_finish_unobserved(self):
        self.run_monitor([], capture_error=RuntimeError("capture failed"))
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITOR_UNAVAILABLE")

    def test_cancellation_marks_cancelled_and_releases_guard(self):
        released = []
        self.stop.set()
        monitor = qm.QoderMonitor(
            self.ledger, self.task_id, "tests", self.stop,
            lambda: (_ for _ in ()).throw(AssertionError("must not capture")),
            lambda *_: (_ for _ in ()).throw(AssertionError("must not analyze")),
            self.progress.append, release_guard=lambda: released.append(True),
            wait=self.clock.wait, monotonic=self.clock.monotonic)
        monitor.start()
        monitor.join(timeout=2)
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
        self.assertEqual(released, [True])

    def test_duration_limit_marks_unobserved(self):
        with mock.patch.object(qm, "MAX_DURATION_SECONDS", 1), \
                mock.patch.object(qm, "POLL_INTERVAL_SECONDS", 2):
            monitor = qm.QoderMonitor(
                self.ledger, self.task_id, "tests", self.stop,
                lambda: (_ for _ in ()).throw(AssertionError("limit first")),
                lambda *_: "", self.progress.append,
                wait=self.clock.wait, monotonic=self.clock.monotonic)
            monitor.start()
            monitor.join(timeout=2)
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITOR_LIMIT_REACHED")

    def test_observation_limit_marks_unobserved(self):
        with mock.patch.object(qm, "MAX_OBSERVATIONS", 1):
            self.run_monitor([
                json.dumps({"status": "RUNNING", "evidence": "working"}),
            ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITOR_LIMIT_REACHED")

    def test_progress_and_ledger_observation_are_redacted_and_bounded(self):
        secret = "sk-" + "a" * 24
        self.run_monitor([
            json.dumps({"status": "RUNNING", "evidence": secret + " " + "x" * 700}),
            json.dumps({"status": "DONE", "evidence": "tests passed"}),
        ])
        stored = self.ledger.get_delegation(self.task_id)["last_observation"]
        self.assertLessEqual(len(stored), qm.MAX_OBSERVATION_CHARS)
        self.assertNotIn(secret, stored)
        self.assertTrue(all(secret not in line for line in self.progress))
        self.assertTrue(all(len(line) <= qm.MAX_OBSERVATION_CHARS + 8
                            for line in self.progress))


if __name__ == "__main__":
    unittest.main(verbosity=2)
```

- [ ] **Step 2: Run the monitor tests and verify they fail because the module is missing**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_monitor -v
```

Expected: import failure for `qoder_monitor`.

- [ ] **Step 3: Implement strict parsing, redaction, and status evidence rules**

Create `qoder_monitor.py` with these definitions.

```python
"""Bounded, read-only observation of one Qoder IDE workspace session."""
from __future__ import annotations

import json
import re
import threading
import time

POLL_INTERVAL_SECONDS = 30
MAX_DURATION_SECONDS = 1800
MAX_OBSERVATIONS = 60
MAX_CONSECUTIVE_FAILURES = 3
MAX_OBSERVATION_CHARS = 500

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
        term for term in re.findall(r"[a-z0-9]+", goal.casefold())
        if len(term) >= 3 and term not in _STOP_WORDS
    }


def _done_evidence_is_valid(goal, evidence):
    lowered = evidence.casefold()
    if any(marker in lowered for marker in _SUCCESS_MARKERS):
        return True
    terms = _goal_terms(goal)
    return bool(terms) and all(term in lowered for term in terms)


def _failed_evidence_is_valid(evidence):
    lowered = evidence.casefold()
    return bool(evidence.strip()) and (
        '"' in evidence or any(
            word in lowered for word in ("error", "failed", "failure", "exception")))
```

- [ ] **Step 4: Implement the monitor thread and terminal transitions**

Append the worker class. It always deletes temporary screenshots and always releases the process-local busy guard.

```python
class QoderMonitor:
    def __init__(self, ledger, task_id, goal, stop_event, capture, analyze,
                 progress, release_guard=None, *, wait=None, monotonic=None):
        self.ledger = ledger
        self.task_id = task_id
        self.goal = goal
        self.stop_event = stop_event
        self.capture = capture
        self.analyze = analyze
        self.progress = progress
        self.release_guard = release_guard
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
                if self.stop_event.is_set() or self._wait(POLL_INTERVAL_SECONDS):
                    self._finish(
                        "cancelled", "Monitoring stopped; Qoder may still be running.",
                        "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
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
                    if failures >= MAX_CONSECUTIVE_FAILURES:
                        self._finish(
                            "unobserved",
                            "Monitoring unavailable after repeated capture or analysis failures; "
                            "Qoder may still be running.",
                            "MONITOR_UNAVAILABLE")
                        return
                    self._report(f"Observation unavailable ({failures}/3).")
                    continue
                finally:
                    if path:
                        try:
                            from pathlib import Path
                            Path(path).unlink(missing_ok=True)
                        except OSError:
                            pass
                if self.stop_event.is_set():
                    self._finish(
                        "cancelled", "Monitoring stopped; Qoder may still be running.",
                        "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
                    return
                if self._monotonic() - started >= MAX_DURATION_SECONDS:
                    self._finish(
                        "unobserved", "Monitoring limit reached; Qoder may still be running.",
                        "MONITOR_LIMIT_REACHED")
                    return
                failures = 0
                status = parsed["status"]
                evidence = parsed["evidence"]
                if status == "DONE":
                    if not _done_evidence_is_valid(self.goal, evidence):
                        failures += 1
                        self._report("Completion evidence was insufficient; continuing to observe.")
                        continue
                    self._finish("completed", evidence or "Explicit goal evidence observed.")
                    return
                if status == "FAILED":
                    if not _failed_evidence_is_valid(evidence):
                        failures += 1
                        self._report("Failure evidence was insufficient; continuing to observe.")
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
```

- [ ] **Step 5: Run monitor tests and verify they pass**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_monitor tests.test_task_ledger_delegations -v
```

Expected: all status, evidence, failure, limit, cancellation, redaction, and guard-release tests pass.

- [ ] **Step 6: Commit only if authorized**

```bash
git add qoder_monitor.py tests/test_qoder_monitor.py
git commit -m "feat(qoder): add bounded delegation monitor"
```

Do not run this step without explicit user authorization.

---

### Task 4: Add the `delegate_task` Agent Tool and Runtime

**Files:**
- Modify: `agent.py`
- Test: `tests/test_task_tools.py`
- Create: `tests/test_qoder_delegation_integration.py`

**Interfaces:**
- Consumes: schema v2 ledger methods, `qoder_delegate` workspace/submission helpers, `qoder_monitor.QoderMonitor`, and a runtime object with:
  - `request_approval(payload: dict, timeout: float = 60) -> bool`
  - `report_progress(text: str) -> None`
  - `register_monitor(monitor: object) -> None`
- Produces:
  - `agent.delegate_task(input_value) -> str`
  - `agent._set_qoder_runtime(runtime)`, `agent._current_qoder_runtime()`, `agent._clear_qoder_runtime()`
  - `run_agent_turn(user_input, conversation_history=None, on_step=None, stop_event=None, *, read_only=False, group_mode=None, copilot_approval_handler=None, task_ledger_instance=_TASK_LEDGER_UNSET, task_update_handler=None, qoder_runtime=None) -> list[str]`
  - `delegate_task` registry schema with `task_title` and `goal`

- [ ] **Step 1: Write failing agent-tool tests**

Add a `QoderDelegationToolTests` class to `tests/test_task_tools.py`. It uses the existing temporary ledger and real `agent.execute_tool` dispatch.

```python
class QoderDelegationToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        self.task = self.ledger.add_task("Fix parser")
        self.ledger.activate_task(self.task["id"])
        self.updates = []
        self.approvals = []
        self.progress = []
        self.monitors = []
        agent._clear_turn_route()
        agent._set_task_runtime(self.ledger, lambda: self.updates.append(None))
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        for name, value in (("GROUP_MODE", False),
                            ("note_tool_result", mock.Mock())):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        class Runtime:
            def request_approval(runtime, payload, timeout=60):
                self.approvals.append((payload, timeout))
                return True

            def report_progress(runtime, text):
                self.progress.append(text)

            def register_monitor(runtime, monitor):
                self.monitors.append(monitor)

        self.runtime = Runtime()
        agent._set_qoder_runtime(self.runtime)

    def call(self, title="Fix parser", goal="Run parser tests"):
        return agent.execute_tool({
            "tool": "delegate_task",
            "input": {"task_title": title, "goal": goal},
        })

    def test_success_starts_one_record_and_monitor_without_completing_task(self):
        import qoder_delegate as qd

        class FakeMonitor:
            def __init__(self, ledger, task_id, goal, stop_event, capture,
                         analyze, progress, release_guard=None):
                self.release_guard = release_guard
                self.started = False

            def start(self):
                self.started = True

        with mock.patch.object(qd, "preflight_workspace",
                               return_value=Path("C:/workspace")), \
                mock.patch.object(qd, "open_workspace_window",
                                  return_value=qd.QoderWindow(
                                      1, "workspace - Qoder IDE", "Qoder IDE.exe",
                                      0, 0, 100, 100)), \
                mock.patch.object(qd, "submit_task_prompt",
                                  return_value=qd.SUCCESS_MESSAGE), \
                mock.patch("qoder_monitor.QoderMonitor", FakeMonitor):
            result = self.call()
        self.addCleanup(self.monitors[0].release_guard)
        self.assertIn("Monitoring started", result)
        self.assertEqual(len(self.approvals), 1)
        self.assertEqual(self.approvals[0][1], 60)
        self.assertEqual(self.ledger.get_delegation(self.task["id"])["status"],
                         "starting")
        self.assertTrue(self.monitors[0].started)
        self.assertTrue(qd._task_delegation_is_active())
        self.assertEqual(self.ledger.list_tasks()[0]["status"], "active")
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)

    def test_missing_duplicate_and_inactive_tasks_fail_before_approval(self):
        self.ledger.add_task("Fix parser")
        for title in ("Missing", "Fix parser"):
            original = self.path.read_bytes()
            result = self.call(title=title)
            self.assertTrue(result.startswith("ERROR:"), result)
            self.assertEqual(self.path.read_bytes(), original)
        done = self.ledger.add_task("Done")
        self.ledger.complete_task(done["id"])
        original = self.path.read_bytes()
        result = self.call(title="Done")
        self.assertIn("active", result)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.approvals, [])

    def test_denied_approval_creates_no_record_or_workspace(self):
        import qoder_delegate as qd
        self.runtime.request_approval = lambda payload, timeout=60: False
        missing = self.path.parent / "missing-agentbot-qoder-workspace"
        with mock.patch.object(qd, "default_workspace", return_value=missing), \
                mock.patch.object(qd, "preflight_workspace") as preflight:
            result = self.call()
        self.assertIn("not approved", result)
        preflight.assert_not_called()
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.updates, [])

    def test_active_delegation_guard_blocks_raw_submission(self):
        import qoder_delegate as qd
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        result = qd.delegate_to_qoder(
            "ad hoc", os_module=mock.Mock(), find_windows=lambda: [],
            clipboard=mock.Mock(), keyboard=mock.Mock(), sleep=lambda _: None)
        self.assertIn("Task Master", result)

    def test_group_chat_cannot_delegate(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = self.call()
        self.assertIn("disabled in group chats", result)
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.ledger.list_delegations(), {})

    def test_registry_schema_and_native_object_input_are_preserved(self):
        spec = agent.TOOL_REGISTRY.get("delegate_task")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(set(spec.input_schema["properties"]), {"task_title", "goal"})
        self.assertIn("delegate_task", agent.OBJECT_INPUT_TOOLS)
        import native_tools
        message = {"role": "assistant", "content": "", "tool_calls": [{
            "id": "c0", "type": "function",
            "function": {"name": "delegate_task", "arguments": json.dumps({
                "task_title": "Fix parser", "goal": "tests pass"})},
        }]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"delegate_task"}, allowed={"delegate_task"},
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions[0]["input"], {
            "task_title": "Fix parser", "goal": "tests pass"})
```

- [ ] **Step 2: Run the agent tests and verify they fail on the missing tool/runtime**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_tools -v
```

Expected: failures report unknown `delegate_task`, missing `_set_qoder_runtime`, and missing registry schema.

- [ ] **Step 3: Add the scoped Qoder runtime and native tool implementation**

Add a separate context variable so existing task runtime tuples and tests remain unchanged. Add `import uuid` to the standard-library imports at the top of `agent.py`; `uuid` currently is not imported there.

```python
_QODER_RUNTIME = ContextVar("agent_qoder_runtime", default=None)


def _set_qoder_runtime(runtime):
    _QODER_RUNTIME.set(runtime)


def _current_qoder_runtime():
    return _QODER_RUNTIME.get()


def _clear_qoder_runtime():
    _QODER_RUNTIME.set(None)
```

Add the prompt builder and tool near the existing `delegate_to_qoder` wrapper.

```python
def _build_qoder_task_prompt(task_title, goal, workspace):
    return (
        f"Task: {task_title}\n"
        f"Goal: {goal}\n"
        f"Workspace: {Path(workspace).resolve()}\n\n"
        "Work only inside this workspace. You may edit files and use Bash under "
        "Qoder IDE's own permission prompts. Use a workspace-local .venv for "
        "dependency changes. Do not commit, push, merge, rebase, reset, clean, "
        "run destructive commands, access secrets, read credential files, or "
        "change anything outside the workspace. Run the relevant tests and report "
        "the exact commands and results. Do not claim completion without evidence. "
        "If blocked, stop and report the blocker instead of taking an unsafe action."
    )


def _qoder_approval_payload(task, goal, workspace, previous_unobserved):
    warning = (
        "A previous Qoder session may still be running. Approve only after you "
        "have checked and stopped it."
        if previous_unobserved else
        "Denial or timeout creates no delegation and does not create a workspace."
    )
    return {
        "request_id": uuid.uuid4().hex,
        "task_title": task["title"],
        "goal": goal,
        "workspace": str(Path(workspace).resolve()),
        "branch": "kestrel-qoder",
        "policy": (
            "Qoder IDE may edit workspace files and use Bash under its own permission "
            "prompts. Use a workspace-local .venv for dependency changes. No commits, "
            "pushes, merges, rebases, destructive commands, secret access, or changes "
            "outside the workspace."
        ),
        "monitor_limit": "30 minutes",
        "cancellation": (
            "Stop ends Kestrel monitoring and further Kestrel input; it does not "
            "guarantee that Qoder IDE or its child processes stop."
        ),
        "previous_unobserved": previous_unobserved,
        "warning": warning,
        "timeout_seconds": 60,
    }


def delegate_task(input_value):
    import hashlib
    import threading
    import qoder_delegate as qd
    import qoder_monitor as qm

    if not isinstance(input_value, dict) or set(input_value) != {"task_title", "goal"}:
        return "ERROR: delegate_task input must contain exactly task_title and goal."
    task_title = input_value.get("task_title")
    goal = input_value.get("goal")
    try:
        title = task_ledger._normalize_title(task_title)
    except ValueError as exc:
        return f"ERROR: {exc}"
    if not isinstance(goal, str) or not goal.strip():
        return "ERROR: delegate_task goal must be non-empty text."
    goal = goal.strip()
    if len(goal) > task_ledger.MAX_GOAL_CHARS or "\x00" in goal:
        return "ERROR: delegate_task goal must be at most 4000 characters and contain no NUL."
    ledger = _current_task_ledger()
    runtime = _current_qoder_runtime()
    if ledger is None:
        return "ERROR: Task ledger is unavailable."
    if runtime is None:
        return "ERROR: Qoder delegation requires the interactive Kestrel runtime."
    try:
        with ledger._lock:
            ledger._load()
            task_id = _task_id_by_title(ledger, title)
            task = ledger._find(task_id)
            if task["status"] != "active":
                raise ValueError("Only the active task can be delegated")
            if any(record["status"] in task_ledger.ACTIVE_DELEGATION_STATUSES
                   for record in ledger.list_delegations().values()):
                raise ValueError("Another Qoder delegation is already active")
            previous_unobserved = any(
                record["status"] == "unobserved"
                for record in ledger.list_delegations().values())
    except (task_ledger.TaskLedgerError, OSError, ValueError, KeyError) as exc:
        return f"ERROR: {exc}"

    repo_root = Path(__file__).resolve().parent
    workspace = qd.default_workspace(repo_root)
    try:
        if workspace.exists():
            qd.preflight_workspace(repo_root, workspace, create=False)
    except (qd.DelegateError, OSError, ValueError) as exc:
        return f"ERROR: {exc}"

    payload = _qoder_approval_payload(task, goal, workspace, previous_unobserved)
    try:
        approved = runtime.request_approval(payload, timeout=60)
    except Exception as exc:
        return f"ERROR: Qoder approval failed: {type(exc).__name__}."
    if not approved:
        return "Qoder delegation was not approved; nothing was submitted."

    stop_event = _current_stop_event() or threading.Event()
    if stop_event.is_set():
        return "ABORTED: stop was requested before Qoder delegation started."
    release = None
    record_started = False
    try:
        release = qd.begin_task_delegation()
        digest = hashlib.sha256(goal.encode("utf-8")).hexdigest()
        ledger.start_delegation(task_id, str(workspace), digest, len(goal))
        record_started = True
        _notify_task_ledger_updated()
        workspace = qd.preflight_workspace(repo_root, workspace, create=True)
        window = qd.open_workspace_window(workspace)
        prompt = _build_qoder_task_prompt(task["title"], goal, workspace)
        result = qd.submit_task_prompt(
            prompt, goal, window,
            os_module=_os_control_module(),
            stop_event=stop_event,
            sleep=__import__("time").sleep)
    except Exception as exc:
        if record_started:
            try:
                ledger.finish_delegation(
                    task_id, "failed", "Qoder workspace preparation or submission failed.",
                    "SUBMIT_FAILED")
            except Exception:
                pass
        if release is not None:
            release()
        _notify_task_ledger_updated()
        return f"ERROR: Qoder delegation failed: {exc}"

    if result.startswith("ERROR:") or result.startswith("ABORTED:"):
        cancelled = result.startswith("ABORTED:") or stop_event.is_set()
        try:
            ledger.finish_delegation(
                task_id,
                "cancelled" if cancelled else "failed",
                "Monitoring stopped; Qoder may still be running."
                if cancelled else "Qoder prompt submission failed.",
                "MONITORING_CANCELLED_QODER_MAY_CONTINUE" if cancelled else "SUBMIT_FAILED")
        except Exception:
            pass
        if release is not None:
            release()
        _notify_task_ledger_updated()
        return result

    try:
        ledger.update_delegation(
            task_id, "running", "Prompt submitted; monitoring active.")
        _notify_task_ledger_updated()

        def capture():
            return qd.capture_workspace_window(workspace)

        def analyze(path, question):
            return describe_image(f"{path}|{question}")

        monitor = qm.QoderMonitor(
            ledger, task_id, goal, stop_event, capture, analyze,
            runtime.report_progress, release_guard=release)
        runtime.register_monitor(monitor)
        monitor.start()
    except Exception as exc:
        if release is not None:
            release()
        try:
            ledger.finish_delegation(
                task_id, "failed", "Qoder monitor could not start.", "SUBMIT_FAILED")
        except Exception:
            pass
        _notify_task_ledger_updated()
        return f"ERROR: Qoder monitor could not start: {exc}"
    return (
        f"Delegated task '{task['title']}' to Qoder IDE. "
        "Monitoring started; the Task Master task remains active.")
```

- [ ] **Step 4: Register the tool and pass the runtime through full turns**

Add `delegate_task` to `VALID_TOOLS` and `OBJECT_INPUT_TOOLS`. Add this `ToolSpec` next to the task tools in `_build_tool_registry`.

```python
ToolSpec(
    name="delegate_task",
    description=(
        "Delegate the active Task Master task to Qoder IDE after one inline "
        "approval; monitor visible progress without completing the task."),
    input_schema={
        "type": "object",
        "properties": {
            "task_title": {
                "type": "string", "minLength": 1,
                "maxLength": task_ledger.MAX_TITLE_LENGTH,
            },
            "goal": {
                "type": "string", "minLength": 1,
                "maxLength": task_ledger.MAX_GOAL_CHARS,
            },
        },
        "required": ["task_title", "goal"],
        "additionalProperties": False,
    },
    effect_class="system_control",
    timeout=90,
    func=delegate_task,
),
```

Add `qoder_runtime=None` to `run_agent_turn`, call `_clear_qoder_runtime()` at startup, call `_set_qoder_runtime(qoder_runtime)` beside `_set_task_runtime`, and clear it in `finally`.

- [ ] **Step 5: Run agent and native-tool tests**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_tools tests.test_native_tools -v
```

Expected: tool validation, approval, guard, group, registry, and native object-input tests pass.

- [ ] **Step 6: Commit only if authorized**

```bash
git add agent.py tests/test_task_tools.py tests/test_qoder_delegation_integration.py
git commit -m "feat(tasks): add guarded Qoder delegation tool"
```

Do not run this step without explicit user authorization.

---

### Task 5: Enrich Task Output and Preserve the Prompt Budget

**Files:**
- Modify: `agent.py`
- Modify: `prompt_catalog.py`
- Modify: `skills/core_tools/SKILL.md`
- Test: `tests/test_task_tools.py`
- Test: `tests/test_tool_registry.py`

**Interfaces:**
- Consumes: `TaskLedger.list_delegations()` and `qoder_monitor.redact_text`.
- Produces: bounded `list_tasks` suffixes, compact routing metadata, exact manual documentation, and a measured static-prompt ceiling.

- [ ] **Step 1: Write failing output, routing, manual, and budget tests**

Add this test to the `QoderDelegationToolTests` class in `tests/test_task_tools.py`.

```python
def test_list_tasks_includes_bounded_redacted_delegation_suffix(self):
    import hashlib
    import qoder_monitor
    goal = "tests"
    self.ledger.start_delegation(
        self.task["id"], "C:/workspace", hashlib.sha256(goal.encode()).hexdigest(),
        len(goal))
    secret = "sk-" + "a" * 24
    self.ledger.update_delegation(
        self.task["id"], "running", secret + " " + "x" * 300)
    result = agent.execute_tool({"tool": "list_tasks", "input": ""})
    self.assertIn("Qoder: running;", result)
    self.assertNotIn(secret, result)
    self.assertLessEqual(len(result), 700)
    self.assertEqual(self.updates, [])
```

Add these tests to `tests/test_tool_registry.py`.

```python
def test_delegate_task_routes_with_compact_object_schema(self):
    result = self.route("delegate the active task to Qoder")
    self.assertIn("- delegate_task:", result.system_prompt)
    schema = self.schema_for(result.system_prompt, "delegate_task")
    self.assertEqual(schema["type"], "object")
    self.assertEqual(set(schema["properties"]), {"task_title", "goal"})

def test_rag_citation_directive_remains_in_static_prompt(self):
    prompt, _selected = self.agent._route_prompt("hello")
    self.assertIn("use rag_search and cite the retrieved source", prompt)
```

- [ ] **Step 2: Run the tests and verify the new assertions fail**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_tools tests.test_tool_registry -v
```

Expected: `list_tasks` lacks the suffix, routing lacks `delegate_task`, and the budget test exposes any overrun.

- [ ] **Step 3: Enrich `list_tasks` without another tool**

Replace the body of `list_tasks` with this implementation.

```python
def list_tasks(_input=""):
    try:
        ledger = _current_task_ledger()
        tasks = ledger.list_tasks()
        delegations = ledger.list_delegations()
    except (task_ledger.TaskLedgerError, OSError, ValueError) as exc:
        return f"ERROR: {exc}"
    if not tasks:
        return "Task list is empty."
    import qoder_monitor
    lines = []
    for task in tasks:
        suffix = ""
        record = delegations.get(task["id"])
        if record is not None:
            status = record["status"]
            observation = " ".join(qoder_monitor.redact_text(
                record.get("last_observation") or "").split())
            if len(observation) > 120:
                observation = observation[:117] + "..."
            suffix = f" — Qoder: {status}"
            if observation:
                suffix += f"; {observation}"
        lines.append(f"  * [{task['status']}] {task['title']}{suffix}")
    return "Tasks:\n" + "\n".join(lines)
```

- [ ] **Step 4: Add compact routing metadata and exact manual documentation**

In `prompt_catalog.py`, add `delegate_task` to `OS_TOOLS`, update the descriptions, and add routing keywords.

```python
DESCRIPTIONS.update({
    "delegate_task": (
        "Delegate the active persistent task to Qoder IDE with one approval and "
        "bounded monitoring; does not complete the task."),
    "list_tasks": (
        "List persistent tasks, statuses, and bounded Qoder delegation state."),
})

EXTRA_KEYWORDS.update({
    "delegate_task": (
        "task", "tasks", "delegate", "qoder", "active", "monitor", "coding",
        "build", "workspace",
    ),
})
```

In `skills/core_tools/SKILL.md`, add this block after the existing ad hoc Qoder delegation section.

```markdown
  TASK MASTER QODER DELEGATION
  delegate_task(task_title, goal) — delegate the active persistent task to the
    single AgentBot-qoder-workspace worktree after one inline approval. The task
    title must match exactly after whitespace normalization. JSON:
    {"tool":"delegate_task","input":{"task_title":"Fix parser","goal":"Run parser tests"}}.
    A successful return means the prompt was submitted and monitoring started;
    it does not mean the Task Master task is complete. list_tasks shows the
    bounded delegation status. Stop ends monitoring, not Qoder IDE itself.
```

- [ ] **Step 5: Compact static descriptions if the measured budget requires it**

Apply these exact semantic-preserving replacements in `prompt_catalog.py` if the 4,100-token test is over budget. They shorten repeated prose without hiding tools or changing behavior.

```python
DESCRIPTIONS.update({
    "screen_copilot": (
        "Operate one eligible desktop window from a goal with one inline approval, "
        "revalidation, audit, and a five-action cap."),
    "delegate_to_qoder": (
        "Send an ad hoc website/app/localhost build to Qoder IDE via clipboard; "
        "inspect terminal evidence before claiming success."),
    "capability_health": (
        "Read-only capability health and safe next actions."),
    "list_tasks": (
        "List persistent tasks, statuses, and bounded Qoder delegation state."),
})
```

Re-run the budget test. If the prompt still exceeds 4,100 estimated tokens, stop and report the measured delta; do not hide tools or raise the cap.

- [ ] **Step 6: Run output, routing, manual, and budget regressions**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_tools tests.test_tool_registry tests.test_native_tools -v
```

Expected: all tests pass and the static prompt remains at or below 4,100 estimated tokens with the RAG citation directive present.

- [ ] **Step 7: Commit only if authorized**

```bash
git add agent.py prompt_catalog.py skills/core_tools/SKILL.md tests/test_task_tools.py tests/test_tool_registry.py
git commit -m "feat(tasks): expose Qoder delegation status"
```

Do not run this step without explicit user authorization.

---

### Task 6: Wire Qt Approval, Progress, Recovery, and Cancellation

**Files:**
- Modify: `agent_gui_qt.py`
- Test: `tests/test_gui_task_ledger.py`
- Test: `tests/test_gui_stop.py`

**Interfaces:**
- Consumes: the `qoder_runtime` protocol from Task 4, schema v2 recovery, and the existing worker-step/activity path.
- Produces:
  - `QoderApprovalCard`
  - `QoderRuntimeBridge`
  - `AgentWorker(user_input, conversation_history, attached_paths=None, stop_event=None, persist_history=True, copilot_approval_handler=None, task_ledger=None, qoder_runtime=None)`
  - `AgentWindow._qoder_monitor`
  - `AgentWindow._cancel_qoder_monitor()`
  - exact warning `Monitoring stopped; Qoder may still be running.`
  - `ledger_updated` payloads containing `delegations`

- [ ] **Step 1: Write failing offscreen Qt tests**

Add tests to `tests/test_gui_task_ledger.py` for the approval card, progress, ledger payload, startup recovery, and summary suffix. Add `import time` to that file and to `tests/test_gui_stop.py`.

```python
def test_qoder_approval_card_approve_deny_and_timeout(self):
    window = self.open_window()
    payload = {
        "request_id": "one", "task_title": "Fix parser", "goal": "tests pass",
        "workspace": "C:/workspace", "branch": "kestrel-qoder",
        "policy": "No secrets or outside changes.",
        "monitor_limit": "30 minutes",
        "cancellation": "Qoder may still run.",
        "warning": "Denial executes nothing.", "timeout_seconds": 60,
    }
    card = g.QoderApprovalCard(payload)
    self.assertIn("Fix parser", card.text())
    seen = []
    card.resolved.connect(seen.append)
    card.approve_btn.click()
    self.assertEqual(seen, [True])
    denied = g.QoderApprovalCard(dict(payload, request_id="two", timeout_seconds=0.01))
    denied_seen = []
    denied.resolved.connect(denied_seen.append)
    deadline = time.monotonic() + 1
    while not denied_seen and time.monotonic() < deadline:
        self.app.processEvents()
        time.sleep(0.005)
    self.assertEqual(denied_seen, [False])


def test_qoder_progress_updates_existing_workspace_activity(self):
    window = self.open_window()
    window._on_qoder_progress("Qoder: Tests are still running.")
    self.assertIn("Qoder: Tests are still running.",
                  window.task_workspace.steps_text())


def test_ledger_signal_includes_delegations_and_summary_suffix(self):
    window = self.open_window()
    task = self.add_task("Fix parser")
    window.task_ledger.activate_task(task["id"])
    window.task_ledger.focus_task(task["id"])
    window.task_ledger.start_delegation(
        task["id"], "C:/workspace", "a" * 64, 5)
    states = []
    window.ledger_updated.connect(states.append)
    window._refresh_task_ledger()
    self.assertIn(task["id"], states[-1]["delegations"])
    self.assertIn("Qoder: starting", window.task_workspace.ledger_summary.text())


def test_startup_recovery_marks_active_delegation_unobserved(self):
    ledger = __import__("task_ledger").TaskLedger(self.path)
    task = ledger.add_task("Recover me")
    ledger.activate_task(task["id"])
    ledger.start_delegation(task["id"], "C:/workspace", "a" * 64, 5)
    window = self.open_window()
    record = window.task_ledger.get_delegation(task["id"])
    self.assertEqual(record["status"], "unobserved")
    self.assertEqual(record["error"], "MONITORING_LOST_ON_RESTART")
```

Add cancellation tests to `tests/test_gui_stop.py`.

```python
def test_stop_cancels_active_qoder_monitor_and_warns(self):
    monitor = mock.Mock()
    monitor.is_alive.return_value = True
    self.window._qoder_monitor = monitor
    self._start_processing()
    with mock.patch.object(self.window, "show_notice") as notice:
        self._ctrl_c()
    monitor.stop.assert_called_once_with()
    notice.assert_called_once_with("Monitoring stopped; Qoder may still be running.")


def test_stop_denies_a_pending_qoder_approval(self):
    card = g.QoderApprovalCard({
        "request_id": "pending", "task_title": "Fix parser", "goal": "tests",
        "workspace": "C:/workspace", "branch": "kestrel-qoder",
        "timeout_seconds": 60,
    })
    seen = []
    card.resolved.connect(seen.append)
    self.window.chat.add_message(card, fade=False)
    self._start_processing()
    self._ctrl_c()
    self.assertEqual(seen, [False])
    self.assertTrue(card._resolved)


def test_shutdown_cancels_qoder_without_a_long_join(self):
    monitor = mock.Mock()
    monitor.is_alive.return_value = True
    self.window._qoder_monitor = monitor
    started = time.monotonic()
    self.window._on_about_to_quit()
    self.assertLess(time.monotonic() - started, 0.5)
    monitor.stop.assert_called_once_with()
    self.assertLessEqual(monitor.join.call_args.kwargs["timeout"], 0.25)


def test_new_chat_cancels_monitor_and_keeps_the_warning_visible(self):
    monitor = mock.Mock()
    monitor.is_alive.return_value = True
    self.window._qoder_monitor = monitor
    with mock.patch.object(self.window, "show_notice") as notice:
        self.window.new_chat()
    monitor.stop.assert_called_once_with()
    notice.assert_called_once_with("Monitoring stopped; Qoder may still be running.")
    self.assertIn("Monitoring stopped; Qoder may still be running.",
                  self.window.task_workspace.steps_text())
```

Update `_FakeWorker` and `_FakeAgent` in `tests/test_gui_stop.py` to accept and forward `qoder_runtime`.

- [ ] **Step 2: Run the Qt tests and verify they fail on missing Qoder UI/runtime**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_task_ledger tests.test_gui_stop -v
```

Expected: failures report missing `QoderApprovalCard`, `_on_qoder_progress`, delegation payload keys, and cancellation wiring.

- [ ] **Step 3: Implement the approval card and runtime bridge**

Add `QoderApprovalCard` after `CopilotApprovalCard`. It uses the same visual pattern, plain-text labels, 60-second countdown, and Enter-does-not-approve rule.

```python
class QoderApprovalCard(QFrame):
    resolved = Signal(bool)

    def __init__(self, payload: dict):
        super().__init__()
        self.setObjectName("qoderApproval")
        self._resolved = False
        self.setStyleSheet(
            f"QFrame#qoderApproval {{ background: {COLOR_CODE_BG};"
            f" border: 1px solid {COLOR_ACCENT}; border-radius: 8px; }}"
            "QLabel { background: transparent; }")
        col = zero_layout(QVBoxLayout(self))
        col.setContentsMargins(12, 10, 12, 10)
        col.setSpacing(5)
        header = QLabel("APPROVE QODER DELEGATION // ONE TASK, ONE WORKSPACE")
        header.setWordWrap(True)
        header.setStyleSheet(
            f"color: {COLOR_ACCENT}; font-family: '{FONT_MONO}';"
            "font-size: 10px; font-weight: bold;")
        col.addWidget(header)
        for text in (
            f"Task: {payload.get('task_title', '')}",
            f"Goal: {payload.get('goal', '')}",
            f"Workspace: {payload.get('workspace', '')} "
            f"(branch {payload.get('branch', '')})",
            str(payload.get("policy", "")),
            f"Monitoring limit: {payload.get('monitor_limit', '30 minutes')}",
            str(payload.get("cancellation", "")),
            str(payload.get("warning", "")),
        ):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setStyleSheet(
                f"color: {COLOR_TEXT_USER}; font-family: '{FONT_UI}'; font-size: 10px;")
            col.addWidget(label)
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet(
            f"color: {COLOR_TEXT_MID}; font-family: '{FONT_MONO}'; font-size: 10px;")
        col.addWidget(self.status_label)
        row = QHBoxLayout()
        self.approve_btn = QPushButton("Approve Delegation")
        self.deny_btn = QPushButton("Deny")
        for button in (self.approve_btn, self.deny_btn):
            button.setFixedHeight(28)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.installEventFilter(self)
            row.addWidget(button)
        row.addStretch(1)
        col.addLayout(row)
        self.approve_btn.clicked.connect(lambda: self.resolve(True))
        self.deny_btn.clicked.connect(lambda: self.resolve(False))
        timeout_ms = max(1, int(float(payload.get("timeout_seconds", 60)) * 1000))
        self._remaining_ms = timeout_ms
        self._timer = QTimer(self)
        self._timer.setInterval(min(1000, timeout_ms))
        self._timer.timeout.connect(self._tick)
        self._timer.start()
        self._update_countdown()

    def text(self):
        return "\n".join(label.text() for label in self.findChildren(QLabel))

    def _update_countdown(self):
        seconds = max(1, (self._remaining_ms + 999) // 1000)
        self.status_label.setText(
            f"Waiting for your decision… {seconds}s. Enter does not approve.")

    def _tick(self):
        if self._resolved:
            return
        self._remaining_ms -= self._timer.interval()
        if self._remaining_ms <= 0:
            self.resolve(False)
        else:
            self._update_countdown()

    def resolve(self, approved: bool):
        if self._resolved:
            return
        self._resolved = True
        self._timer.stop()
        self.approve_btn.setEnabled(False)
        self.deny_btn.setEnabled(False)
        self.status_label.setText(
            "Approved." if approved else "Denied — no delegation will start.")
        self.resolved.emit(bool(approved))

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
            return True
        return super().eventFilter(watched, event)
```

Add the thread-safe bridge. It lives for the window lifetime so monitor progress remains connected after the agent turn ends.

```python
class QoderRuntimeBridge(QObject):
    requested = Signal(object)
    progress = Signal(str)
    ledger_updated = Signal()
    monitor_started = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.Lock()
        self._pending = {}

    def request_approval(self, payload, timeout=60):
        request_id = str(payload.get("request_id") or "")
        future = concurrent.futures.Future()
        with self._lock:
            self._pending[request_id] = future

        def cleanup(_):
            with self._lock:
                self._pending.pop(request_id, None)

        future.add_done_callback(cleanup)
        request = dict(payload)
        request["future"] = future
        self.requested.emit(request)
        try:
            # The card owns the 60-second decision window and resolves the
            # future itself. The extra grace prevents the worker from timing
            # out at the same instant and leaving the card orphaned.
            return bool(future.result(timeout=timeout + 5))
        except concurrent.futures.TimeoutError:
            self.resolve(request, False)
            return False

    def resolve(self, payload, approved):
        request_id = str(payload.get("request_id") or "")
        with self._lock:
            future = self._pending.get(request_id)
        if future is not None and not future.done():
            with contextlib.suppress(Exception):
                future.set_result(bool(approved))

    def resolve_all(self, approved=False):
        with self._lock:
            futures = list(self._pending.values())
        for future in futures:
            if not future.done():
                with contextlib.suppress(Exception):
                    future.set_result(bool(approved))

    def report_progress(self, text):
        self.progress.emit(str(text))
        self.ledger_updated.emit()

    def register_monitor(self, monitor):
        self.monitor_started.emit(monitor)
```

- [ ] **Step 4: Pass the bridge through the worker and recover delegations at startup**

Add `qoder_runtime=None` to `AgentWorker.__init__`, store it, and pass `qoder_runtime=self._qoder_runtime` to `agent.run_agent_turn`.

In `AgentWindow.__init__`, initialize `_qoder_monitor = None` and `_qoder_cancel_warned = False`. Add a `_qoder_cancel_requested = Signal()` class signal.

After `_setup_browser_bridge()`, call `_setup_qoder_bridge()`.

```python
def _setup_qoder_bridge(self):
    self._qoder_bridge = QoderRuntimeBridge(self)
    self._qoder_bridge.requested.connect(self._show_qoder_approval)
    self._qoder_bridge.progress.connect(self._on_qoder_progress)
    self._qoder_bridge.ledger_updated.connect(self._on_worker_ledger_updated)
    self._qoder_bridge.monitor_started.connect(self._on_qoder_monitor_started)
    self._qoder_cancel_requested.connect(self._cancel_qoder_monitor)
```

Update `_load_task_ledger` to run recovery once after a successful load.

```python
def _load_task_ledger(self):
    try:
        self.task_ledger = task_ledger.TaskLedger(self._task_ledger_path)
        self.task_ledger.recover_delegations()
        self._task_ledger_error = ""
        self._task_ledger_action_error = ""
    except (task_ledger.TaskLedgerError, OSError, ValueError) as exc:
        self.task_ledger = None
        self._task_ledger_error = str(exc)
    self._refresh_task_ledger()
```

Update `_refresh_task_ledger` to read `delegations` and include it in the emitted state. When the ledger is unavailable or corrupt, emit `{}`.

```python
def _refresh_task_ledger(self, *, clear_storage_error=False):
    if self.task_ledger is None:
        tasks = []
        focused_task_id = None
        delegations = {}
    else:
        try:
            tasks = self.task_ledger.list_tasks()
            focused_task_id = self.task_ledger.focused_task_id
            delegations = self.task_ledger.list_delegations()
        except task_ledger.TaskLedgerError as exc:
            tasks = []
            focused_task_id = None
            delegations = {}
            self._task_ledger_error = str(exc) or "Task ledger is unavailable."
        else:
            if clear_storage_error:
                self._task_ledger_error = ""
    self.ledger_updated.emit({
        "tasks": tasks,
        "focused_task_id": focused_task_id,
        "delegations": delegations,
        "error": self._task_ledger_error or self._task_ledger_action_error,
    })
```

- [ ] **Step 5: Implement approval presentation and progress slots**

Add these methods beside the existing Screen Copilot approval methods.

```python
def _show_qoder_approval(self, payload):
    bridge = self.sender()
    if bridge is not self._qoder_bridge:
        future = payload.get("future")
        if future is not None and not future.done():
            with contextlib.suppress(Exception):
                future.set_result(False)
        return
    if (self._shutting_down or not self._processing
            or self._stop_event.is_set()):
        bridge.resolve(payload, False)
        return
    if self.chat._body.findChildren(QoderApprovalCard):
        bridge.resolve(payload, False)
        return
    self._show_chat_page()
    card = QoderApprovalCard(payload)
    self.chat.add_message(card, fade=False)

    def resolved(approved, request=payload, card=card):
        bridge.resolve(request, approved)
        self.chat.remove_message(card)
        if self._processing:
            self.set_status(
                "Starting Qoder delegation…" if approved else "Delegation denied…",
                busy=True)

    card.resolved.connect(resolved)
    activity = list(self._live_steps[-4:])
    activity.append("Waiting for Qoder delegation approval…")
    self.task_workspace.set_activity(activity)
    self.set_status("Waiting for Qoder delegation approval…", busy=True)


def _on_qoder_progress(self, line):
    text = " ".join(str(line).split())
    if not text:
        return
    self._live_steps.append(text)
    self._live_steps = self._live_steps[-50:]
    self.task_workspace.set_activity(self._live_steps)
    self._note_pet_activity()
    self._sync_hud_state()


def _on_qoder_monitor_started(self, monitor):
    self._qoder_monitor = monitor
    self._qoder_cancel_warned = False
```

Pass `qoder_runtime=self._qoder_bridge` when constructing `AgentWorker` in `_start_agent_turn`.

- [ ] **Step 6: Implement Stop, new-chat, kill-switch, and shutdown cancellation**

Add the cancellation and pending-approval methods.

```python
def _clear_qoder_approval(self):
    for card in list(self.chat._body.findChildren(QoderApprovalCard)):
        if card._resolved:
            self.chat.remove_message(card)
        else:
            card.resolve(False)


def _cancel_qoder_monitor(self, *, join=True, warn=True):
    self._qoder_bridge.resolve_all(False)
    self._clear_qoder_approval()
    monitor = self._qoder_monitor
    self._qoder_monitor = None
    if monitor is None or not monitor.is_alive():
        return False
    monitor.stop()
    if join:
        monitor.join(timeout=0.2)
    if warn and not self._qoder_cancel_warned:
        self._qoder_cancel_warned = True
        warning = "Monitoring stopped; Qoder may still be running."
        self.show_notice(warning)
        self._live_steps.append(warning)
        self.task_workspace.set_activity(self._live_steps)
    return True
```

Update `_request_stop` to deny a pending approval even before a monitor exists, and to cancel an active monitor even when the agent turn has already ended.

```python
def _request_stop(self):
    self._qoder_bridge.resolve_all(False)
    self._clear_qoder_approval()
    if self._voice_active():
        self._cancel_voice()
        return
    if self._qoder_monitor is not None and self._qoder_monitor.is_alive():
        self._cancel_qoder_monitor()
        if not (self._processing and self._turn_cancellable):
            return
    if not (self._processing and self._turn_cancellable):
        return
    # Keep the existing stop-event, Screen Copilot, speech, and status logic.
```

Update `new_chat` so the warning survives the transcript clear. Capture the cancellation before clearing, then show the warning after the fresh chat surface exists.

```python
def new_chat(self):
    qoder_cancelled = self._cancel_qoder_monitor(warn=False)
    # Keep the existing active-turn cancellation and history persistence.
    self._show_chat_page()
    self.conversation_history.clear()
    # Keep the existing save, card replacement, and chat.clear() logic.
    self.task_workspace.set_activity_idle()
    if qoder_cancelled:
        warning = "Monitoring stopped; Qoder may still be running."
        self.show_notice(warning)
        self._live_steps = [warning]
        self.task_workspace.set_activity(self._live_steps)
    self.input_field.setFocus()
```

In `_on_about_to_quit`, call `self._qoder_bridge.resolve_all(False)` and `_cancel_qoder_monitor(join=True, warn=True)` after setting the stop event. The warning is still emitted through the normal notice/activity path before the window tears down. In `_setup_os_control`, register `self._qoder_cancel_requested.emit` with `os_control.add_kill_callback`.

Do not cancel Qoder monitoring in `_end_turn`; monitoring intentionally outlives the chat turn that started it.

- [ ] **Step 7: Show focused delegation state in the existing summary**

In `TaskWorkspace.set_ledger_state`, compute the normal summary, then append the focused task's delegation status without adding widgets.

```python
summary = f"{len(open_tasks)} open · {done_count} done"
delegations = state.get("delegations") or {}
focused_record = delegations.get(self.focused_task_id)
if focused_record:
    summary += f" · Qoder: {focused_record['status']}"
self.ledger_summary.setText(summary)
```

Keep the existing error branch unchanged.

- [ ] **Step 8: Run Qt and adjacent GUI regressions**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_task_ledger tests.test_gui_stop -v
```

Expected: offscreen approval, timeout, progress, recovery, summary, Stop, and bounded-shutdown tests pass.

- [ ] **Step 9: Commit only if authorized**

```bash
git add agent_gui_qt.py tests/test_gui_task_ledger.py tests/test_gui_stop.py
git commit -m "feat(gui): surface guarded Qoder delegation"
```

Do not run this step without explicit user authorization.

---

### Task 7: Verify the Full Fake-Window Path and Adjacent Regressions

**Files:**
- Create: `tests/test_qoder_delegation_integration.py`
- Test: all focused and adjacent suites listed below

**Interfaces:**
- Consumes: every production interface from Tasks 1–6.
- Produces: one end-to-end test proving approval → ledger start → fixed-workspace submission → monitor completion while the Task Master task remains active.

- [ ] **Step 1: Write the failing end-to-end integration test**

Create `tests/test_qoder_delegation_integration.py`.

```python
"""Fake-window end-to-end Task Master Qoder delegation test."""
import hashlib
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import qoder_delegate as qd
import qoder_monitor as qm
import task_ledger


class QoderDelegationIntegrationTests(unittest.TestCase):
    def test_delegate_through_monitor_to_completed_without_task_completion(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "task_ledger.json"
        ledger = task_ledger.TaskLedger(path)
        task = ledger.add_task("Fix parser")
        ledger.activate_task(task["id"])
        stop_event = threading.Event()
        approvals = []
        progress = []
        monitors = []
        secret = "sk-" + "b" * 24

        class Runtime:
            def request_approval(self, payload, timeout=60):
                approvals.append(payload)
                return True

            def report_progress(self, text):
                progress.append(text)

            def register_monitor(self, monitor):
                monitors.append(monitor)

        agent._clear_turn_route()
        agent._set_task_runtime(ledger, lambda: None)
        agent._set_qoder_runtime(Runtime())
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        window = qd.QoderWindow(
            7, "AgentBot-qoder-workspace - Qoder IDE", "Qoder IDE.exe",
            0, 0, 100, 100)

        def fake_capture(workspace):
            fd, capture_path = tempfile.mkstemp(suffix=".png")
            import os
            os.close(fd)
            return capture_path

        with mock.patch.object(agent, "_current_stop_event", return_value=stop_event), \
                mock.patch.object(agent, "note_tool_result"), \
                mock.patch.object(qd, "default_workspace",
                                  return_value=Path(tempfile.gettempdir()) / "AgentBot-qoder-workspace"), \
                mock.patch.object(qd, "preflight_workspace",
                                  return_value=Path(tempfile.gettempdir()) / "AgentBot-qoder-workspace"), \
                mock.patch.object(qd, "open_workspace_window", return_value=window), \
                mock.patch.object(qd, "submit_task_prompt", return_value=qd.SUCCESS_MESSAGE), \
                mock.patch.object(qd, "capture_workspace_window", side_effect=fake_capture), \
                mock.patch.object(agent, "describe_image", return_value=json.dumps({
                    "status": "DONE", "evidence": secret + " parser tests passed"})), \
                mock.patch.object(qm, "POLL_INTERVAL_SECONDS", 0):
            result = agent.execute_tool({
                "tool": "delegate_task",
                "input": {"task_title": "Fix parser", "goal": "Run parser tests"},
            })

        self.assertIn("Monitoring started", result)
        self.assertEqual(len(approvals), 1)
        self.assertEqual(len(monitors), 1)
        monitors[0].join(timeout=2)
        self.assertFalse(monitors[0].is_alive())
        record = ledger.get_delegation(task["id"])
        self.assertEqual(record["status"], "completed")
        self.assertEqual(ledger.list_tasks()[0]["status"], "active")
        self.assertNotIn(secret, record["last_observation"])
        self.assertTrue(any(line.startswith("Qoder:") for line in progress))
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)
        self.assertNotIn(secret, raw)
        with self.assertRaises(qd.DelegateError):
            qd.begin_task_delegation()


if __name__ == "__main__":
    unittest.main(verbosity=2)
```

- [ ] **Step 2: Run the integration test and verify it fails before the final wiring is complete**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_delegation_integration -v
```

Expected: before Task 7, the test fails at the first missing integration boundary; after Tasks 1–6 it must pass without changing its assertions.

- [ ] **Step 3: Run all focused regressions**

Run each command and inspect every suite's own pass/fail count; do not rely on the final chained exit code.

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_ledger tests.test_task_ledger_delegations tests.test_task_tools -v
```

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_delegate tests.test_qoder_workspace tests.test_qoder_monitor tests.test_autonomous_integration -v
```

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_native_tools tests.test_tool_registry -v
```

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_task_ledger tests.test_gui_stop tests.test_qoder_delegation_integration -v
```

Expected: all focused tests pass. The existing 63 Qoder/autonomous contracts remain green. Any sandbox ACL failure must match the known pre-existing baseline and be reported separately.

- [ ] **Step 4: Run syntax and whitespace verification**

Run:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m py_compile task_ledger.py qoder_delegate.py qoder_monitor.py agent.py native_tools.py prompt_catalog.py agent_gui_qt.py tests/test_task_ledger_delegations.py tests/test_qoder_workspace.py tests/test_qoder_monitor.py tests/test_qoder_delegation_integration.py
```

```bash
git diff --check
```

Expected: both commands exit successfully.

- [ ] **Step 5: Run a real offscreen Qt smoke**

Run:

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_task_ledger tests.test_gui_stop -v
```

Verify manually from the test evidence that the single window opens, the Qoder approval card appears inline, progress lands in the existing TaskWorkspace activity label, Stop shows the exact warning, and shutdown returns promptly.

- [ ] **Step 6: Review the complete diff against the spec**

Check each acceptance criterion: one tool, exact-title active-task resolution, inline approval, one worktree/branch, schema v2 migration, bounded monitoring, `list_tasks` suffix, Stop/shutdown honesty, restart recovery, no SDK/sidecar/per-task worktree/automatic repair/automatic completion, and prompt budget. Run `git status --short` and ensure no screenshots, temporary PNGs, credentials, or sidecar delegation files are present.

- [ ] **Step 7: Commit only if authorized**

```bash
git add task_ledger.py qoder_delegate.py qoder_monitor.py agent.py native_tools.py prompt_catalog.py agent_gui_qt.py skills/core_tools/SKILL.md tests/test_task_ledger.py tests/test_task_ledger_delegations.py tests/test_qoder_delegate.py tests/test_qoder_workspace.py tests/test_qoder_monitor.py tests/test_task_tools.py tests/test_native_tools.py tests/test_tool_registry.py tests/test_gui_task_ledger.py tests/test_gui_stop.py tests/test_qoder_delegation_integration.py
git commit -m "feat(tasks): add monitored Qoder delegation"
```

Do not run this step without explicit user authorization.

---

### Task 8: Separately Approved Real Qoder IDE Smoke

**Files:**
- No production changes.
- Optional evidence only: user-approved screenshots or notes outside the repository.

**Interfaces:**
- Consumes: the completed and verified implementation.
- Produces: live evidence for workspace opening, prompt submission, Bash/test visibility, monitoring, and the Stop warning.

- [ ] **Step 1: Obtain explicit approval for external Qoder use**

Tell the user that this smoke opens Qoder IDE, submits a real prompt, may consume account quota, and may allow Qoder to edit the fixed workspace under its own permission prompts. Wait for explicit approval.

- [ ] **Step 2: Prepare one harmless active task**

Create and activate a Task Master task with a small goal such as `Run the workspace's focused Python tests and report the exact command and result`. Confirm the fixed workspace is clean and not behind `main`.

- [ ] **Step 3: Approve the inline delegation and verify workspace opening**

Confirm Qoder IDE opens `AgentBot-qoder-workspace` on branch `kestrel-qoder`, the approval card shows the full policy, and the submitted prompt contains the task title, goal, absolute workspace path, test instructions, and safety policy.

- [ ] **Step 4: Verify Qoder can use Bash under its own permissions**

Observe Qoder request its own permission for a Bash/test command. Approve only that command if it is consistent with the task. Record the exact command and visible result; do not grant broader permissions.

- [ ] **Step 5: Verify monitoring and ledger state**

Confirm TaskWorkspace receives bounded `Qoder:` progress, `list_tasks` shows delegation state, and `task_ledger.json` contains no raw prompt, raw goal, screenshot, credential, or config value.

- [ ] **Step 6: Verify Stop honesty**

Press Stop/Escape during monitoring. Confirm Kestrel stops further observations and displays exactly `Monitoring stopped; Qoder may still be running.` Do not claim Qoder IDE or its child processes were terminated.

- [ ] **Step 7: Report live evidence and any delta**

Report only observed results. If the IDE version, launch behavior, window title, vision output, or permission flow differs from the approved design, stop and bring the delta back for review rather than silently changing the implementation.

---

## Plan Self-Review

- **Spec coverage:** Tasks 1–7 implement every in-scope section of the approved spec. Task 8 is the separately approved live smoke.
- **Persistence:** Task 1 covers v1 reads, v2 writes, validation, deletion, and restart recovery. The ledger stores only the normalized goal hash/length, never the raw prompt or goal.
- **Workspace:** Task 2 covers one lazy worktree, one branch, dirty/behind/wrong-root refusal, executable verification, workspace-window verification, and no automatic repair.
- **Submission compatibility:** Task 2 preserves the public raw delegation signature, 4,000/500 validation limits, key sequence, clipboard restoration, focus checks, kill switch, and exact success message. The internal task path alone uses the larger limits needed for a 4,000-character goal plus policy text.
- **Monitoring:** Task 3 covers all statuses, strict evidence, malformed output, three failures, duration/observation limits, cancellation, redaction, temporary screenshot cleanup, and busy-guard release.
- **Agent/runtime:** Task 4 covers exact-title resolution, active-task requirement, one approval, one active delegation, group denial, native object schema, and no automatic task completion.
- **Prompt/output:** Task 5 covers `list_tasks`, routing, manual documentation, the 4,100-token ceiling, and the always-on RAG citation directive.
- **GUI:** Task 6 covers inline approval, 60-second timeout, progress, startup recovery, ledger payloads, focused summary state, Stop/new-chat/kill/shutdown cancellation, and the exact cancellation warning.
- **Verification:** Task 7 covers the fake-window end-to-end path, all focused and adjacent regressions, syntax checks, whitespace checks, and offscreen Qt evidence.
- **Placeholder scan:** The plan contains no TBD/TODO placeholders, ellipsis implementations, or undefined cross-task interfaces.
- **Type consistency:** `delegate_task` consumes an object with exactly `task_title` and `goal`; the ledger uses `goal_sha256`/`goal_chars`; the monitor uses `capture(path)` plus `analyze(path, question)`; the Qt bridge implements the same runtime protocol used by the agent tests.
