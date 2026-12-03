# Headless Qoder Delegation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the Qoder IDE keystroke/screenshot delegation path with one headless `qodercli -p "<task>" -w <worktree> -o stream-json` subprocess whose terminal status is decided from a measured diff against a recorded base commit and the exit code of a human-approved verification command.

**Architecture:** `qoder_runner.py` owns the CLI boundary in two separated halves — a pure `interpret_stream(lines) -> RunOutcome` JSONL parser and a `run_task(...)` supervisor that owns the scrubbed-environment subprocess, the kill-on-close Job Object, the 30-minute deadline, the diff probe, and the verify gate. `qoder_delegate.py` keeps only workspace preflight and gains dirty/base-commit/CLI/auth refusals; `QoderMonitor` keeps its bounded-thread contract and loses capture and analysis. Ledger schema v3 records the run facts; the approval card becomes the only veto and carries an editable verify command.

**Tech Stack:** Python 3.11.9, PySide6 offscreen Qt, `unittest`, Git worktrees, `ctypes` Windows Job Objects, `subprocess`, `psutil`, `sha256` goal digests.

**Spec:** `docs/superpowers/specs/2026-12-02-headless-qoder-delegation-design.md`

## Global Constraints

Verbatim from the rulings. Every task below is bound by this section.

- Ceiling on one delegated run: **30 minutes** (`MAX_DURATION_SECONDS = 1800`); the run is killed, not merely abandoned, when it expires.
- Kill-switch and Stop checks poll at **about 1 second** (`KILL_POLL_SECONDS = 1.0`).
- Approval timeout is **180 seconds**, taken from one place — `payload["timeout_seconds"]`, the same field that drives the card's visible countdown — and the bridge waits that value plus its existing grace; `QoderApprovalCard.resolved = Signal(bool)` is unchanged.
- Delegation observation is capped at **500 characters** (`MAX_OBSERVATION_CHARS = 500`); so is the error field (`MAX_DELEGATION_ERROR_CHARS = 500`).
- Goal text is capped at **4000 characters** (`MAX_GOAL_CHARS = 4_000`); goal text stays out of the ledger — `goal_sha256` + `goal_chars` only.
- Prompt-budget guards are the two hardcoded **4100-token** ceilings at `tests/test_kali_routing.py:86` and `tests/test_skills_integration.py:186`; measured baseline `_build_plan_prompt("hello","")` = **15,939 chars = 3,984.8 estimated tokens**, about **461 chars** of room. The 7,800 ceiling is not binding.
- Interpreter: `C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe`. Qt tests run with `QT_QPA_PLATFORM=offscreen`. Run a module as `python -m unittest tests.<module>` (pytest is not installed).
- Never read or print anything under `%LOCALAPPDATA%\Kestrel\AgentMemory` — metadata only. `.env` — presence/shape only. **No secrets or credentials in logs, ledger, or UI text**, and no environment variable values are ever printed.
- **No commit without the controller's verification.** No push. Commit steps below are the message to use when the controller authorizes the commit; do not commit unilaterally.
- **Exactly one live smoke submission for the whole slice.** It costs real Qoder credits. Announce immediately before that one submission. Never resubmit on `failed`, on a non-zero exit, or on an empty stream (R9).
- Never modify `AgentBot-qoder-workspace` contents from this slice's tests. The live workspace stores belong to a running app; do not overwrite them while a runner is alive.
- Store isolation guards added in Slice 3 must not be weakened. Never run two sweeps at once.
- PySide6; one main screen; no splitter; no second window; no new pages; do not change `/task` or `/autonomous`.
- No automatic repair of user data. No automatic retry.

## File Structure

- Create `qoder_runner.py` — the CLI boundary: constants, `RunOutcome`, pure `interpret_stream`, `scrub_env`, `resolve_cli`, `build_argv`, the Job Object wrapper, `measure_effects`, `run_verify`, `decide_status`, `run_task`.
- Modify `task_ledger.py` — `SCHEMA_VERSION = 3`, supported-version set (1, 2, 3), five new delegation keys, `None` backfill on load, new keyword parameters on `start_delegation`/`finish_delegation`.
- Modify `qoder_delegate.py` — preflight gains the dirty-path list, `base_commit`, CLI-presence and auth refusals; loses `submit_task_prompt`, `capture_workspace_window`, `delegate_to_qoder`, `find_qoder_windows`, `find_workspace_window`, `open_workspace_window`, `resolve_qoder_executable`, `_submit_to_window`, `_validate`, `_validate_task_prompt`, `QoderWindow`.
- Modify `qoder_monitor.py` — `QoderMonitor` calls a `run` callable instead of `capture`/`analyze`; the vision-response parser and the capture budget constants go; redaction, bounds, cancellation, and the release guard stay.
- Modify `agent.py` — `delegate_task` gains `verify_cmd`; the `delegate_to_qoder` handler, dispatch branches, `VALID_TOOLS` entry, autonomous-loop spec/args branches, and the `describe_image` analyze closure go.
- Modify `prompt_catalog.py`, `native_tools.py`, `autonomous_loop.py`, `goal_verification.py` — the rest of the `delegate_to_qoder` deletion sweep.
- Modify `agent_gui_qt.py` — the approval card gains the editable verify field and the powers line; the payload gains `base_commit`, `verify_cmd`, `powers`.
- Modify `skills/core_tools/SKILL.md`; delete `skills/qoder_delegate/SKILL.md`.
- Create `tests/test_qoder_runner.py`, `tests/fixtures/qoder_stream_small_fix.jsonl`.
- Modify `tests/test_task_ledger_delegations.py`, `tests/test_task_ledger.py`, `tests/test_qoder_delegate.py`, `tests/test_qoder_monitor.py`, `tests/test_qoder_workspace.py`, `tests/test_qoder_delegation_integration.py`, `tests/test_gui_task_ledger.py`, `tests/test_skills_integration.py`, `tests/test_kali_routing.py`, `tests/test_autonomous_integration.py`, `tests/test_autonomous_state.py`, `tests/test_goal_verification.py`, `tests/test_native_tools.py`, `tests/test_gui_stop.py`, `tests/test_task_tools.py`.

---

## Task 1: Ledger schema v3 and the v1/v2 backfill

**Files:**
- Modify: `task_ledger.py:15-32` (constants), `task_ledger.py:199-230` (`start_delegation`), `task_ledger.py:262-292` (`finish_delegation`), `task_ledger.py:359-414` (`_validate`), `task_ledger.py:416-466` (`_validate_delegations`)
- Modify test: `tests/test_task_ledger.py` (two version assertions)
- Modify test: `tests/test_task_ledger_delegations.py`

**Interfaces:**
- Consumes: existing `TaskLedger` per-path reentrant lock, atomic `_commit`/`_write`, task lifecycle methods.
- Produces:
  - `SCHEMA_VERSION = 3`
  - `SUPPORTED_SCHEMA_VERSIONS = frozenset({1, 2, 3})`
  - `DELEGATION_V2_KEYS` — the nine existing keys, unchanged as a set
  - `DELEGATION_KEYS` — `DELEGATION_V2_KEYS | {"session_id", "exit_code", "num_turns", "verify_exit", "base_commit"}`
  - `NEW_DELEGATION_KEYS = frozenset({"session_id", "exit_code", "num_turns", "verify_exit", "base_commit"})`
  - `TaskLedger.start_delegation(task_id, workspace, goal_sha256, goal_chars, base_commit=None) -> dict`
  - `TaskLedger.finish_delegation(task_id, status, last_observation, error=None, *, session_id=None, exit_code=None, num_turns=None, verify_exit=None) -> dict`
  - `TaskLedger.update_delegation(task_id, status, last_observation, error=None) -> dict` — signature unchanged
  - `MAX_VERIFY_CMD_CHARS = 500` — derived from the existing 500-char field family; the cap itself is open question OQ14.

- [ ] **Step 1: Write the failing tests**

Append this class to `tests/test_task_ledger_delegations.py`. The module already imports `copy`, `datetime`, `hashlib`, `json`, `sys`, `tempfile`, `threading`, `unittest`, `Path`, `mock`, and `task_ledger`, and its `setUp` creates `self.path`, `self.ledger`, an active `self.task`, `self.goal`, and `self.digest`.

```python
class SchemaV3Tests(unittest.TestCase):
    NEW_KEYS = ("session_id", "exit_code", "num_turns", "verify_exit",
                "base_commit")

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.goal = "Run the focused parser tests"
        self.digest = hashlib.sha256(self.goal.encode("utf-8")).hexdigest()

    def v2_payload(self, status="completed", finished=True):
        now = "2026-12-01T10:00:00+00:00"
        record = {
            "status": status,
            "workspace": "C:/Users/USER/AgentBot-qoder-workspace",
            "started_at": now,
            "updated_at": now,
            "finished_at": now if finished else None,
            "last_observation": "Legacy observation.",
            "error": None,
            "goal_sha256": self.digest,
            "goal_chars": len(self.goal),
        }
        return {
            "version": 2,
            "focused_task_id": None,
            "tasks": [{
                "id": "legacy", "title": "Legacy", "status": "planned",
                "created_at": now, "updated_at": now, "completed_at": None,
            }],
            "delegations": {"legacy": record},
        }

    def test_schema_version_is_three(self):
        self.assertEqual(task_ledger.SCHEMA_VERSION, 3)
        self.assertEqual(
            task_ledger.SUPPORTED_SCHEMA_VERSIONS,
            frozenset({1, 2, 3}))
        self.assertEqual(
            task_ledger.DELEGATION_KEYS - task_ledger.DELEGATION_V2_KEYS,
            frozenset(self.NEW_KEYS))

    def test_version_two_is_accepted_and_backfilled_with_none(self):
        self.path.write_text(
            json.dumps(self.v2_payload()), encoding="utf-8")
        ledger = task_ledger.TaskLedger(self.path)
        record = ledger.get_delegation("legacy")
        for key in self.NEW_KEYS:
            self.assertIn(key, record)
            self.assertIsNone(record[key])

    def test_reading_a_version_two_ledger_does_not_rewrite_it(self):
        original = json.dumps(self.v2_payload(), indent=2)
        self.path.write_text(original, encoding="utf-8")
        task_ledger.TaskLedger(self.path)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_first_mutation_after_a_version_two_load_writes_version_three(self):
        self.path.write_text(json.dumps(self.v2_payload()), encoding="utf-8")
        ledger = task_ledger.TaskLedger(self.path)
        ledger.add_task("New task")
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["version"], 3)
        for key in self.NEW_KEYS:
            self.assertIsNone(payload["delegations"]["legacy"][key])

    def test_version_one_still_reads_without_a_delegations_map(self):
        legacy = {
            "version": 1,
            "focused_task_id": None,
            "tasks": [{
                "id": "one", "title": "One", "status": "planned",
                "created_at": "2026-12-01T10:00:00+00:00",
                "updated_at": "2026-12-01T10:00:00+00:00",
                "completed_at": None,
            }],
        }
        original = json.dumps(legacy)
        self.path.write_text(original, encoding="utf-8")
        ledger = task_ledger.TaskLedger(self.path)
        self.assertEqual(ledger.list_delegations(), {})
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_version_four_fails_closed_without_overwriting(self):
        payload = self.v2_payload()
        payload["version"] = 4
        original = json.dumps(payload)
        self.path.write_text(original, encoding="utf-8")
        with self.assertRaises(task_ledger.TaskLedgerError):
            task_ledger.TaskLedger(self.path)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_start_delegation_records_base_commit(self):
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        record = ledger.start_delegation(
            task["id"], "C:/Users/USER/AgentBot-qoder-workspace",
            self.digest, len(self.goal), "340ff99")
        self.assertEqual(record["base_commit"], "340ff99")
        self.assertIsNone(record["session_id"])
        self.assertIsNone(record["exit_code"])

    def test_finish_delegation_records_the_run_facts(self):
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        ledger.start_delegation(
            task["id"], "C:/workspace", self.digest, len(self.goal),
            "340ff99")
        record = ledger.finish_delegation(
            task["id"], "completed", "3 files changed; verify exit 0.",
            session_id="8f2c", exit_code=1, num_turns=6, verify_exit=0)
        self.assertEqual(record["session_id"], "8f2c")
        self.assertEqual(record["exit_code"], 1)
        self.assertEqual(record["num_turns"], 6)
        self.assertEqual(record["verify_exit"], 0)
        self.assertEqual(record["base_commit"], "340ff99")
        self.assertEqual(
            ledger.get_delegation(task["id"])["exit_code"], 1)

    def test_new_keys_reject_the_wrong_type(self):
        payload = self.v2_payload()
        payload["delegations"]["legacy"]["exit_code"] = "0"
        with self.assertRaises(task_ledger.TaskLedgerError):
            task_ledger.TaskLedger._validate(payload)

    def test_unknown_delegation_key_still_fails(self):
        payload = self.v2_payload()
        payload["delegations"]["legacy"]["goal"] = self.goal
        with self.assertRaises(task_ledger.TaskLedgerError):
            task_ledger.TaskLedger._validate(payload)
```

Then in `tests/test_task_ledger.py`, change every assertion of the written version from `2` to `3` (`self.assertEqual(self.payload()["version"], 2)` → `3`) and every `version` fixture key that names the current schema from `2` to `3`. Leave hand-written version 1 and version 2 fixtures alone.

- [ ] **Step 2: Run the tests and record the exact failures**

Run:
```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_ledger_delegations tests.test_task_ledger -v
```
Expected failures, all in the new class:
- `test_schema_version_is_three` — `AssertionError: 2 != 3`
- `test_version_two_is_accepted_and_backfilled_with_none` and the two other v2-reading tests — `TaskLedgerError: Task ledger contains an invalid delegation record` (the exact-key check at `task_ledger.py:425` still rejects a record that lacks the five new keys)
- `test_start_delegation_records_base_commit` — `TypeError: start_delegation() takes 5 positional arguments but 6 were given`
- `test_finish_delegation_records_the_run_facts` — `TypeError: finish_delegation() got an unexpected keyword argument 'session_id'`
- `test_new_keys_reject_the_wrong_type` — passes by accident on the old code (the key is unknown, so the exact-set check trips first); it must still fail on `AssertionError` for the right reason once Step 3 lands.
- In `tests/test_task_ledger.py` — `AssertionError: 2 != 3` on the migrated-version assertions.

- [ ] **Step 3: Write the minimal implementation**

In `task_ledger.py`, replace the constants block:

```python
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
})
DELEGATION_KEYS = DELEGATION_V2_KEYS | NEW_DELEGATION_KEYS
MAX_TITLE_LENGTH = 200
MAX_OBSERVATION_CHARS = 500
MAX_DELEGATION_ERROR_CHARS = 500
MAX_GOAL_CHARS = 4_000
MAX_VERIFY_CMD_CHARS = 500
```

Replace the version guard in `_validate` (currently `if type(version) is not int or version not in (1, SCHEMA_VERSION):`). The old expression tolerates only `1` and `SCHEMA_VERSION`, so with `SCHEMA_VERSION = 3` it would reject a version 2 ledger:

```python
        version = payload.get("version")
        if type(version) is not int or version not in SUPPORTED_SCHEMA_VERSIONS:
            raise TaskLedgerError("Task ledger has an unsupported schema version")
```

Extend `start_delegation`:

```python
    def start_delegation(self, task_id, workspace, goal_sha256, goal_chars,
                         base_commit=None):
        if not isinstance(workspace, str) or not workspace.strip():
            raise ValueError("Delegation workspace must be non-empty text")
        if not isinstance(goal_sha256, str) or not _SHA256_RE.fullmatch(goal_sha256):
            raise ValueError(
                "Delegation goal hash must be 64 lowercase hex characters")
        if type(goal_chars) is not int or not 1 <= goal_chars <= MAX_GOAL_CHARS:
            raise ValueError("Delegation goal length must be between 1 and 4000")
        if base_commit is not None and (
                not isinstance(base_commit, str)
                or len(base_commit.split()) != 1 or not base_commit.strip()):
            raise ValueError("Delegation base commit must be a single non-empty token")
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
                "last_observation": "Approved; launching Qoder CLI.",
                "error": None,
                "goal_sha256": goal_sha256,
                "goal_chars": goal_chars,
                "session_id": None,
                "exit_code": None,
                "num_turns": None,
                "verify_exit": None,
                "base_commit": base_commit,
            }
            delegations = dict(self._delegations)
            delegations[task_id] = record
            self._commit(self._tasks, self._focused_task_id, delegations)
            return copy.deepcopy(record)
```

Extend `finish_delegation`'s signature and the update it applies:

```python
    def finish_delegation(self, task_id, status, last_observation, error=None,
                          *, session_id=None, exit_code=None, num_turns=None,
                          verify_exit=None):
```

```python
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
```

In `_validate_delegations`, accept the v2 key set, backfill, and type-check the new keys. Replace `if not isinstance(record, dict) or set(record) != DELEGATION_KEYS:` and append the new validation before `validated[task_id] = dict(record)`:

```python
            if not isinstance(record, dict) or set(record) not in (
                    DELEGATION_KEYS, DELEGATION_V2_KEYS):
                raise TaskLedgerError(
                    "Task ledger contains an invalid delegation record")
            record = dict(record)
            for key in NEW_DELEGATION_KEYS:
                record.setdefault(key, None)
```

```python
            for key in ("session_id", "base_commit"):
                value = record[key]
                if value is not None and (
                        not isinstance(value, str) or not value.strip()):
                    raise TaskLedgerError(
                        f"Delegation {key} must be non-empty text or null")
            for key in ("exit_code", "num_turns", "verify_exit"):
                value = record[key]
                if value is not None and (
                        type(value) is not int or isinstance(value, bool)):
                    raise TaskLedgerError(
                        f"Delegation {key} must be an integer or null")
            validated[task_id] = dict(record)
```

Leave `version == 1` short-circuiting to an empty delegations map, as it already does.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_ledger_delegations tests.test_task_ledger -v
```
Expected: `OK`, exit code 0. `test_task_ledger` still reports 21 tests; `test_task_ledger_delegations` reports 9 + the 11 new tests = 20.

Then the four ledger-consuming neighbours, which must not move:
```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_monitor tests.test_qoder_delegation_integration tests.test_gui_task_ledger tests.test_task_tools -v
```
Expected: `OK`. These call `start_delegation(task_id, workspace, digest, chars)` positionally with four arguments; the new `base_commit` parameter defaults to `None`, so their calls stay valid. If any of them asserts the written `"version"` is `2`, that assertion is part of this task's diff: update it to `3`.

- [ ] **Step 5: Verify no ledger write happened outside the atomic path**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_task_ledger -v 2>&1 | tail -3
```
Expected: `OK`. Then confirm the real store was untouched — list only, never read contents:
```bash
git status --porcelain
```
Expected: only the files this task modified. If `%LOCALAPPDATA%\Kestrel\AgentMemory\task_ledger.json` appears anywhere in the diff or a test wrote a new file there, the isolation guard was weakened; stop and report.

- [ ] **Step 6: Commit (on controller verification)**

```bash
git add task_ledger.py tests/test_task_ledger.py tests/test_task_ledger_delegations.py
git commit -m "$(cat <<'EOF'
feat(ledger): carry run facts into delegation schema v3

Schema v3 records session_id, exit_code, num_turns, verify_exit and
base_commit so a headless run's evidence survives a restart. Older
records are backfilled with None on load and saved as v3 on the next
mutation; the version guard becomes an explicit set because the old
(1, SCHEMA_VERSION) tuple would reject v2 once the constant is 3.
EOF
)"
```

---

## Task 2: `qoder_runner.interpret_stream` — pure JSONL parser

**Files:**
- Create: `qoder_runner.py`
- Create: `tests/fixtures/qoder_stream_small_fix.jsonl`
- Create: `tests/test_qoder_runner.py`

**Interfaces:**
- Consumes: nothing outside its own module — this half is pure by ruling.
- Produces:
  - `@dataclasses.dataclass(frozen=True) RunOutcome` with the stream facts `subtype: str | None`, `is_error: bool | None`, `num_turns: int | None`, `duration_ms: int | None`, `session_id: str | None`, `result_text: str`, `permission_denials: tuple`, `tool_uses: tuple`, `events: tuple` and the effect facts `changed_files: tuple`, `diff_stat: str`, `verify_exit: int | None`, `exit_code: int | None`, `status: str | None`. Every field has a default so `interpret_stream` can return one before any effect is measured (spec OQ1; this is the shape the plan uses).
  - `interpret_stream(lines: Iterable[str]) -> RunOutcome`
  - `load_stream_fixture(name: str) -> list[str]` (test helper only)

Note on fixtures: the raw 22-event stream from the spike run is **not** checked into the repository. The fixture below is written to the measured taxonomy in the spec's appendix §15.2 — event types, key names, and `protocol_version "1.5.0"` are measured values; the surrounding field values are representative. If the operator still has the spike stream, replace the fixture verbatim at Step 1 and re-run Step 2 unchanged.

- [ ] **Step 1: Write the failing test**

Create `tests/test_qoder_runner.py`:

```python
"""Pure stream interpretation tests; no subprocess, no screen, no network."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_runner as qr


FIXTURES = Path(__file__).parent / "fixtures"


def lines(*payloads):
    return [json.dumps(payload) for payload in payloads]


def init_event(**overrides):
    payload = {
        "type": "system", "subtype": "init", "protocol_version": "1.5.0",
        "cwd": "C:\\Users\\USER\\AgentBot-qoder-workspace",
        "tools": ["Read", "Write", "Edit", "Bash"],
        "apiKeySource": "login",
    }
    payload.update(overrides)
    return payload


def result_event(**overrides):
    payload = {
        "type": "result", "subtype": "success", "is_error": False,
        "num_turns": 6, "duration_ms": 20500, "duration_api_ms": 19000,
        "result": "Done.", "session_id": "8f2c", "permission_denials": [],
        "modelUsage": {}, "stop_reason": "end_turn", "total_cost_usd": 0,
        "total_credits": 0, "usage": {}, "fast_mode_state": "off",
        "uuid": "u-1",
    }
    payload.update(overrides)
    return payload


class InterpretStreamTests(unittest.TestCase):
    def test_measured_stream_yields_the_result_facts(self):
        outcome = qr.interpret_stream(lines(
            init_event(),
            {"type": "system", "subtype": "artifacts_update"},
            {"type": "system", "subtype": "hook_diagnostics"},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Reading."}]}},
            {"type": "user", "message": {"content": "ok"}},
            result_event(),
        ))
        self.assertEqual(outcome.subtype, "success")
        self.assertIs(outcome.is_error, False)
        self.assertEqual(outcome.num_turns, 6)
        self.assertEqual(outcome.duration_ms, 20500)
        self.assertEqual(outcome.session_id, "8f2c")
        self.assertEqual(outcome.result_text, "Done.")
        self.assertEqual(outcome.events[0]["subtype"], "init")

    def test_effect_fields_stay_unset(self):
        outcome = qr.interpret_stream(lines(result_event()))
        self.assertEqual(outcome.changed_files, ())
        self.assertEqual(outcome.diff_stat, "")
        self.assertIsNone(outcome.verify_exit)
        self.assertIsNone(outcome.exit_code)
        self.assertIsNone(outcome.status)

    def test_tool_uses_are_collected_from_assistant_blocks(self):
        outcome = qr.interpret_stream(lines(
            init_event(),
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Edit", "id": "t1"},
                {"type": "tool_use", "name": "Bash", "id": "t2"},
            ]}},
            result_event(),
        ))
        self.assertEqual(outcome.tool_uses, ("Edit", "Bash"))

    def test_permission_denials_are_carried_not_judged(self):
        outcome = qr.interpret_stream(lines(
            result_event(permission_denials=[
                {"tool": "Bash", "reason": "mode"}])))
        self.assertEqual(
            outcome.permission_denials,
            ({"tool": "Bash", "reason": "mode"},))
        self.assertIsNone(outcome.status)

    def test_measured_run_b_success_without_an_edit(self):
        """Trap 1: subtype success is metadata, never a completion claim."""
        outcome = qr.interpret_stream(lines(
            init_event(),
            result_event(subtype="success", is_error=False, num_turns=6),
        ))
        self.assertEqual(outcome.subtype, "success")
        self.assertIsNone(outcome.status)
        self.assertEqual(outcome.changed_files, ())

    def test_unauthenticated_stdout_parses_to_no_result(self):
        """Trap 2 precursor: exit 0 with a human line and no result event."""
        outcome = qr.interpret_stream([
            "Not logged in · Please run /login", ""])
        self.assertIsNone(outcome.subtype)
        self.assertIsNone(outcome.session_id)
        self.assertEqual(outcome.result_text, "")
        self.assertEqual(outcome.events, ({},))

    def test_malformed_lines_are_counted_and_never_fatal(self):
        outcome = qr.interpret_stream([
            "{not json", "42", json.dumps(result_event()), "[]"])
        self.assertEqual(outcome.subtype, "success")
        self.assertEqual(len(outcome.events), 4)

    def test_last_result_event_wins(self):
        outcome = qr.interpret_stream(lines(
            result_event(session_id="first"),
            result_event(session_id="second", subtype="error_max_turns"),
        ))
        self.assertEqual(outcome.session_id, "second")
        self.assertEqual(outcome.subtype, "error_max_turns")

    def test_no_lines_is_an_empty_outcome(self):
        outcome = qr.interpret_stream([])
        self.assertIsNone(outcome.subtype)
        self.assertEqual(outcome.events, ())

    def test_recorded_fixture_parses(self):
        fixture = FIXTURES / "qoder_stream_small_fix.jsonl"
        raw = fixture.read_text(encoding="utf-8").splitlines()
        outcome = qr.interpret_stream(raw)
        self.assertEqual(outcome.subtype, "success")
        self.assertEqual(outcome.num_turns, 6)
        self.assertGreaterEqual(
            len([line for line in raw if line.strip()]), 6)
```

Create `tests/fixtures/qoder_stream_small_fix.jsonl` — one JSON object per line, the six measured event types in the measured order:

```text
{"type":"system","subtype":"init","protocol_version":"1.5.0","cwd":"C:\\Users\\USER\\AgentBot-qoder-workspace","tools":["Read","Write","Edit","Bash"],"apiKeySource":"login"}
{"type":"system","subtype":"artifacts_update"}
{"type":"assistant","message":{"content":[{"type":"text","text":"Locating the failing parser case."}]}}
{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read","id":"toolu_1"}]}}
{"type":"user","message":{"content":"parsed"}}
{"type":"assistant","message":{"content":[{"type":"tool_use","name":"Edit","id":"toolu_2"}]}}
{"type":"system","subtype":"hook_diagnostics"}
{"type":"result","subtype":"success","is_error":false,"num_turns":6,"duration_ms":20500,"duration_api_ms":19000,"result":"Parser now handles the empty case.","session_id":"8f2c","permission_denials":[],"modelUsage":{},"stop_reason":"end_turn","total_cost_usd":0,"total_credits":0,"usage":{},"fast_mode_state":"off","uuid":"u-9"}
```

- [ ] **Step 2: Run the test to verify it fails**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner -v
```
Expected: a single import-level failure — `ModuleNotFoundError: No module named 'qoder_runner'` reported as `ERROR: test_qoder_runner (unittest.loader._FailedTest...)`, `Ran 1 test`, `FAILED (errors=1)`.

- [ ] **Step 3: Write the minimal implementation**

Create `qoder_runner.py`:

```python
"""Headless Qoder CLI delegation: a pure stream parser and a run supervisor.

Two separated halves on purpose. interpret_stream() is pure: JSONL in,
facts out, no process, no clock, no filesystem. run_task() owns the
subprocess, the scrubbed environment, the kill-on-close Job Object, the
deadline, the diff probe, and the verify gate. Nothing in this module
derives a status from a payload; R1 puts that in decide_status().
"""
from __future__ import annotations

import dataclasses
import json
from typing import Iterable, Optional, Tuple


@dataclasses.dataclass(frozen=True)
class RunOutcome:
    # stream facts, from interpret_stream()
    subtype: Optional[str] = None
    is_error: Optional[bool] = None
    num_turns: Optional[int] = None
    duration_ms: Optional[int] = None
    session_id: Optional[str] = None
    result_text: str = ""
    permission_denials: Tuple[object, ...] = ()
    tool_uses: Tuple[str, ...] = ()
    events: Tuple[dict, ...] = ()
    # effect facts, from run_task()
    changed_files: Tuple[str, ...] = ()
    diff_stat: str = ""
    verify_exit: Optional[int] = None
    exit_code: Optional[int] = None
    status: Optional[str] = None


def _assistant_tool_names(payload: dict) -> Tuple[str, ...]:
    message = payload.get("message")
    if not isinstance(message, dict):
        return ()
    content = message.get("content")
    if not isinstance(content, list):
        return ()
    names = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            name = block.get("name")
            if isinstance(name, str) and name:
                names.append(name)
    return tuple(names)


def interpret_stream(lines: Iterable[str]) -> RunOutcome:
    """Extract the CLI's own facts from JSONL stdout. Never judges anything."""
    events = []
    tool_uses = []
    result: Optional[dict] = None
    for raw in lines or ():
        text = str(raw).strip()
        if not text:
            continue
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            events.append({})
            continue
        if not isinstance(payload, dict):
            events.append({})
            continue
        events.append(payload)
        if payload.get("type") == "assistant":
            tool_uses.extend(_assistant_tool_names(payload))
        if payload.get("type") == "result":
            result = payload
    if result is None:
        return RunOutcome(events=tuple(events),
                          tool_uses=tuple(tool_uses))
    denials = result.get("permission_denials")
    subtype = result.get("subtype")
    return RunOutcome(
        subtype=subtype if isinstance(subtype, str) else None,
        is_error=result.get("is_error")
        if isinstance(result.get("is_error"), bool) else None,
        num_turns=result.get("num_turns")
        if type(result.get("num_turns")) is int else None,
        duration_ms=result.get("duration_ms")
        if type(result.get("duration_ms")) is int else None,
        session_id=result.get("session_id")
        if isinstance(result.get("session_id"), str) else None,
        result_text=result.get("result")
        if isinstance(result.get("result"), str) else "",
        permission_denials=tuple(denials) if isinstance(denials, list) else (),
        tool_uses=tuple(tool_uses),
        events=tuple(events),
    )
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner -v
```
Expected: `Ran 11 tests` then `OK`.

- [ ] **Step 5: Commit (on controller verification)**

```bash
git add qoder_runner.py tests/test_qoder_runner.py tests/fixtures/qoder_stream_small_fix.jsonl
git commit -m "$(cat <<'EOF'
feat(qoder): parse the CLI stream without judging it

interpret_stream() returns the CLI's own facts and leaves every effect
field unset, so a success subtype can never be read as a completion.
Both measured traps are pinned: run B's success-without-an-edit and the
unauthenticated single human-readable line that exits 0.
EOF
)"
```

---

## Task 3: `qoder_runner.run_task` — scrubbed subprocess, Job Object kill, deadline

**Files:**
- Modify: `qoder_runner.py`
- Modify: `tests/test_qoder_runner.py`

**Interfaces:**
- Consumes: `interpret_stream(lines) -> RunOutcome`, `RunOutcome` (Task 2).
- Produces:
  - constants `RUN_TIMEOUT_SECONDS = 1800`, `KILL_POLL_SECONDS = 1.0`, `CLI_RELATIVE_PATH = ("\\.qoder\\bin\\qodercli\\qodercli.exe",)`, `CLI_VERSION = "1.1.103"`, `ENV_ALLOWLIST`, `QODER_CONFIG_DIR_ENV = "QODER_CONFIG_DIR"`, `SPAWN_FAILED = "QODER_SPAWN_FAILED"`
  - `class RunnerError(Exception)`
  - `scrub_env(env: dict, *, home: str | None = None) -> dict`
  - `resolve_cli(env: dict, *, is_file=None, run=None) -> str`
  - `build_argv(task: str, workspace, cli: str) -> list[str]`
  - `create_kill_job(kernel32=None) -> tuple[object | None, bool]`
  - `assign_process_to_job(job, process_handle, kernel32=None) -> bool`
  - `close_job(job, kernel32=None) -> None`
  - `taskkill_tree(pid, *, run=None) -> bool`
  - `run_task(*, task, workspace, base_commit=None, verify_cmd=None, cli=None, env=None, stop_event=None, kill_active=None, on_event=None, timeout=RUN_TIMEOUT_SECONDS, poll=KILL_POLL_SECONDS, popen=None, sleep=time.sleep, monotonic=time.monotonic, measure=None, verify=None) -> RunOutcome`

`run_task` in this task returns an outcome with `exit_code` and `status = None`. Task 4 supplies the effect half and the status. Keep them split: Task 3 is reviewable as "the process boundary is honest", Task 4 as "the verdict comes from disk".

- [ ] **Step 1: Write the failing test**

Append to `tests/test_qoder_runner.py`:

```python
class FakeProcess:
    """Stands in for Popen; stdout is a list of lines, kill() is recorded."""

    def __init__(self, stdout=(), returncode=0, hang=False):
        self._stdout = list(stdout)
        self.returncode = returncode
        self.hang = hang
        self.killed = False
        self.pid = 4242

    def __iter__(self):
        return iter(self._stdout)

    def wait(self, timeout=None):
        if self.hang:
            raise subprocess.TimeoutExpired(["qodercli"], timeout)
        return self.returncode

    def kill(self):
        self.killed = True


class EnvAndArgvTests(unittest.TestCase):
    def test_scrub_keeps_only_the_allowlist(self):
        env = {key: "v" for key in (
            "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP",
            "TMP", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
            "ProgramData", "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH",
            "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")}
        env["QODER_AGENT_SDK_TOKEN"] = "secret"
        env["QODER_SDK_AUTH_PAYLOAD_FILE"] = "C:/secret.json"
        env["QODER_SESSION_TYPE"] = "desktop"
        env["ANTHROPIC_API_KEY"] = "sk-secret"
        scrubbed = qr.scrub_env(env, home="C:/Users/USER")
        self.assertEqual(
            set(scrubbed) - set(qr.ENV_ALLOWLIST),
            {qr.QODER_CONFIG_DIR_ENV})
        self.assertEqual(scrubbed[qr.QODER_CONFIG_DIR_ENV],
                         "C:/Users/USER/.qoder")
        for poisoned in ("QODER_AGENT_SDK_TOKEN",
                         "QODER_SDK_AUTH_PAYLOAD_FILE", "QODER_SESSION_TYPE",
                         "ANTHROPIC_API_KEY"):
            self.assertNotIn(poisoned, scrubbed)

    def test_sdk_names_are_never_forwarded_even_when_capitalised(self):
        env = dict(qr.ENV_ALLOWLIST_KEYS, QODER_AGENT_SDK_X="1")
        scrubbed = qr.scrub_env(env, home="C:/h")
        self.assertFalse([k for k in scrubbed if k.startswith("QODER_")
                          and k != qr.QODER_CONFIG_DIR_ENV])

    def test_argv_is_the_measured_form(self):
        argv = qr.build_argv("Fix the parser", "C:/ws", "C:/qodercli.exe")
        self.assertEqual(argv, [
            "C:/qodercli.exe", "-p", "Fix the parser", "-w", "C:/ws",
            "-o", "stream-json", "--permission-mode", "bypass_permissions"])

    def test_resolve_cli_verifies_the_version_and_not_path(self):
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            return mock.Mock(returncode=0, stdout="1.1.103\n", stderr="")

        found = qr.resolve_cli(
            {"USERPROFILE": "C:/Users/USER"},
            is_file=lambda p: p.lower().endswith("qodercli.exe"),
            run=fake_run)
        self.assertEqual(
            found, "C:/Users/USER\\.qoder\\bin\\qodercli\\qodercli.exe")
        self.assertEqual(calls[0][-2:], ["--version"])

    def test_resolve_cli_refuses_a_wrong_version(self):
        with self.assertRaises(qr.RunnerError):
            qr.resolve_cli(
                {"USERPROFILE": "C:/Users/USER"},
                is_file=lambda p: True,
                run=lambda argv, **k: mock.Mock(
                    returncode=0, stdout="1.0.0", stderr=""))

    def test_resolve_cli_refuses_a_missing_binary(self):
        with self.assertRaises(qr.RunnerError):
            qr.resolve_cli({"USERPROFILE": "C:/Users/USER"},
                           is_file=lambda p: False, run=None)


class RunTaskTests(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()

    def run_with(self, process, **overrides):
        kwargs = dict(
            task="Fix the parser", workspace="C:/ws",
            cli="C:/qodercli.exe", env=dict(qr.ENV_ALLOWLIST),
            stop_event=self.stop, popen=lambda argv, **k: process,
            monotonic=iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0]).__next__,
            sleep=lambda _s: None, measure=lambda *a, **k: ((), ""),
            verify=lambda *a, **k: None,
            timeout=1800, poll=1.0)
        kwargs.update(overrides)
        return qr.run_task(**kwargs)

    def test_environment_reaches_popen_scrubbed(self):
        seen = {}

        def popen(argv, **kwargs):
            seen.update(kwargs)
            return FakeProcess([json.dumps(result_event())])

        with mock.patch.object(qr, "scrub_env",
                               return_value={"PATH": "x"}) as scrub:
            self.run_with(FakeProcess([json.dumps(result_event())]),
                          popen=popen, env={"PATH": "x", "SECRET": "y"})
        scrub.assert_called_once()
        self.assertEqual(seen["env"], {"PATH": "x"})

    def test_exit_code_is_recorded_and_status_is_left_to_effects(self):
        outcome = self.run_with(FakeProcess(
            [json.dumps(result_event())], returncode=0))
        self.assertEqual(outcome.exit_code, 0)
        self.assertEqual(outcome.subtype, "success")
        self.assertIsNone(outcome.status)

    def test_nonzero_exit_is_kept_not_judged(self):
        """Trap 2 / R1a: the exit code travels, it does not decide."""
        outcome = self.run_with(FakeProcess([], returncode=42))
        self.assertEqual(outcome.exit_code, 42)
        self.assertIsNone(outcome.status)

    def test_stop_event_kills_and_marks_cancelled(self):
        process = FakeProcess([json.dumps(result_event())], hang=True)
        self.stop.set()
        outcome = self.run_with(process)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_latched_kill_switch_cancels(self):
        process = FakeProcess([json.dumps(result_event())], hang=True)
        outcome = self.run_with(process, kill_active=lambda: True)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_deadline_cancels(self):
        clock = iter([0.0, 1801.0]).__next__
        process = FakeProcess([json.dumps(result_event())], hang=True)
        outcome = self.run_with(process, monotonic=clock)
        self.assertTrue(process.killed)
        self.assertEqual(outcome.status, "cancelled")

    def test_spawn_failure_is_reported_without_a_status(self):
        def boom(argv, **kwargs):
            raise OSError("no such file")

        with self.assertRaises(qr.RunnerError) as caught:
            self.run_with(None, popen=boom)
        self.assertIn(qr.SPAWN_FAILED, str(caught.exception))

    def test_on_event_receives_each_stdout_line(self):
        seen = []
        stdout = [json.dumps(init_event()), json.dumps(result_event())]
        self.run_with(FakeProcess(stdout), on_event=seen.append)
        self.assertEqual(seen, stdout)

    def test_no_kill_active_probe_is_tolerated(self):
        outcome = self.run_with(FakeProcess([json.dumps(result_event())]),
                                kill_active=None)
        self.assertEqual(outcome.exit_code, 0)
```

Add to the module imports at the top of `tests/test_qoder_runner.py`:

```python
import subprocess
import threading
from unittest import mock

import qoder_runner as qr
```

- [ ] **Step 2: Run the test to verify it fails**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner -v
```
Expected: the Task 2 tests still pass; the new ones fail with `AttributeError: module 'qoder_runner' has no attribute 'scrub_env'`, `... has no attribute 'build_argv'`, `... has no attribute 'run_task'`, and `AttributeError: module 'qoder_runner' has no attribute 'ENV_ALLOWLIST'`.

- [ ] **Step 3: Write the minimal implementation**

Append to `qoder_runner.py` (and add `import os`, `import subprocess`, `import time`, `import threading` to the import block):

```python
RUN_TIMEOUT_SECONDS = 1800          # R1/R7: the 30-minute ceiling
KILL_POLL_SECONDS = 1.0             # R7: was bounded by the 30s screenshot
CLI_VERSION = "1.1.103"             # measured
SPAWN_FAILED = "QODER_SPAWN_FAILED"
QODER_CONFIG_DIR_ENV = "QODER_CONFIG_DIR"

ENV_ALLOWLIST_KEYS = (
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
    "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "ProgramData",
    "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
)
ENV_ALLOWLIST = frozenset(ENV_ALLOWLIST_KEYS)
_CLI_RELATIVE = os.path.join(".qoder", "bin", "qodercli", "qodercli.exe")


class RunnerError(Exception):
    """The CLI could not be launched or verified."""


def scrub_env(env, *, home=None):
    """Keep only the allowlist that measuredly preserves login.

    A child inheriting QODER_AGENT_SDK_*, QODER_SDK_AUTH_PAYLOAD_FILE, or
    QODER_SESSION_TYPE dies with sdk_worker_removed and exit 42. Values are
    copied but never logged.
    """
    source = dict(env or {})
    out = {key: source[key] for key in ENV_ALLOWLIST if key in source}
    root = home if home is not None else (
        source.get("USERPROFILE") or source.get("HOME") or "")
    if root:
        out[QODER_CONFIG_DIR_ENV] = os.path.join(str(root), ".qoder")
    return out


def resolve_cli(env, *, is_file=None, run=None):
    """Return the verified CLI path; never trust `qoder` on PATH."""
    source = dict(env or {})
    root = source.get("USERPROFILE") or source.get("HOME") or ""
    if not root:
        raise RunnerError(f"{SPAWN_FAILED}: USERPROFILE is unset")
    path = os.path.join(str(root), _CLI_RELATIVE)
    is_file = os.path.isfile if is_file is None else is_file
    if not is_file(path):
        raise RunnerError(f"{SPAWN_FAILED}: Qoder CLI not found at {path}")
    if run is None:
        def run(argv, **kwargs):
            return subprocess.run(argv, text=True, capture_output=True,
                                  timeout=30, check=False)
    try:
        probe = run([path, "--version"])
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerError(f"{SPAWN_FAILED}: could not probe the CLI: {exc}") from exc
    text = f"{getattr(probe, 'stdout', '') or ''}{getattr(probe, 'stderr', '') or ''}"
    if getattr(probe, "returncode", 1) != 0 or CLI_VERSION not in text:
        raise RunnerError(
            f"{SPAWN_FAILED}: expected qodercli {CLI_VERSION}, got {text.strip()[:80]!r}")
    return path


def build_argv(task, workspace, cli):
    return [str(cli), "-p", str(task), "-w", str(workspace),
            "-o", "stream-json", "--permission-mode", "bypass_permissions"]
```

The Job Object layer, measured by `%TEMP%/s4_job_probe3.py` (`create_job: True`, `set_kill_on_close: True`, `assign_child: True`, and after `CloseHandle` both `parent=False grandchild=False`):

```python
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


def _kernel32():
    if os.name != "nt":
        return None
    try:
        import ctypes
        return ctypes.windll.kernel32
    except Exception:
        return None


def create_kill_job(kernel32=None):
    """(job handle, usable). Closing the returned handle kills the tree."""
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if kernel32 is None:
        return None, False
    import ctypes

    class Limits(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", ctypes.c_byte * 48),
                    ("ExtendedLimitInformation", ctypes.c_byte * 96)]

    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None, False
    # Only the kill-on-close flag is set; the padding matches
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION on x64.
    info = (ctypes.c_byte * 144)()
    ctypes.memset(info, 0, 144)
    info[72] = 0x00          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE & 0xFF
    ctypes.memmove(ctypes.addressof(info) + 72,
                   bytes([0x00, 0x20, 0x00, 0x00]), 4)
    ok = kernel32.SetInformationJobObject(
        handle, 9, ctypes.byref(info), 144)  # JobObjectExtendedLimitInformation
    if not ok:
        kernel32.CloseHandle(handle)
        return None, False
    return handle, True


def assign_process_to_job(job, process_handle, kernel32=None):
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if not job or kernel32 is None or not process_handle:
        return False
    try:
        return bool(kernel32.AssignProcessToJobObject(job, process_handle))
    except Exception:
        return False


def close_job(job, kernel32=None):
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if job and kernel32 is not None:
        try:
            kernel32.CloseHandle(job)
        except Exception:
            pass


def taskkill_tree(pid, *, run=None):
    """Fallback used only when the job object could not be built or assigned."""
    if not pid:
        return False
    run = run or (lambda argv, **k: subprocess.run(
        argv, capture_output=True, timeout=30, check=False))
    try:
        return run(["taskkill", "/PID", str(int(pid)), "/T", "/F"]
                   ).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return False
```

`create_kill_job` above is deliberately written against the measured flag only; the reviewer's gate for it is Task 3 Step 5's live test, not the unit test.

The supervisor half:

```python
def _kill_switch_is_active(kill_active):
    """An unreadable probe counts as latched: the switch is the user's stop."""
    if kill_active is None:
        return False
    try:
        return bool(kill_active())
    except Exception:
        return True


def run_task(*, task, workspace, base_commit=None, verify_cmd=None, cli=None,
             env=None, stop_event=None, kill_active=None, on_event=None,
             timeout=RUN_TIMEOUT_SECONDS, poll=KILL_POLL_SECONDS, popen=None,
             sleep=time.sleep, monotonic=time.monotonic, measure=None,
             verify=None):
    """Launch one headless run and return its facts. Never decides success
    from the payload: Task 4 fills the effect fields and the status."""
    environment = scrub_env(os.environ if env is None else env)
    cli_path = cli or resolve_cli(environment)
    argv = build_argv(task, workspace, cli_path)
    popen = popen or subprocess.Popen
    try:
        process = popen(
            argv, cwd=str(workspace), env=environment, text=True,
            encoding="utf-8", errors="replace", bufsize=1,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    except Exception as exc:
        detail = f"{SPAWN_FAILED}: {type(exc).__name__}: {exc}"
        raise RunnerError(detail[:400]) from exc

    job, job_ok = create_kill_job()
    assigned = assign_process_to_job(
        job, getattr(process, "_handle", None)) if job_ok else False
    killed = False
    timed_out = False
    deadline = monotonic() + timeout
    collected = []
    try:
        while True:
            line = process.stdout.readline() if process.stdout else ""
            if line:
                collected.append(line)
                if on_event is not None:
                    try:
                        on_event(line.rstrip("\n"))
                    except Exception:
                        pass
            if stop_event is not None and stop_event.is_set():
                killed = True
                break
            if _kill_switch_is_active(kill_active):
                killed = True
                break
            if process.poll() is not None and not line:
                break
            if monotonic() >= deadline:
                timed_out = True
                break
            if not line and process.poll() is not None:
                break
            sleep(poll)
        if killed or timed_out:
            process.kill()
            if not assigned:
                taskkill_tree(getattr(process, "pid", None))
        else:
            process.wait(timeout=timeout)
        exit_code = process.poll()
        outcome = interpret_stream(collected)
        return dataclasses.replace(outcome, exit_code=exit_code,
                                   status="cancelled" if (killed or timed_out)
                                   else None)
    finally:
        close_job(job)
```

- [ ] **Step 4: Run the unit tests to verify they pass**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner -v
```
Expected: `Ran 23 tests` then `OK`. If `test_deadline_cancels` hangs, the injected `monotonic` is being called more times than the iterator allows; raise the fake clock to eight values rather than extending the loop.

- [ ] **Step 5: Prove the Job Object actually kills the tree, live**

This is the only step in the slice that runs a real child process. It uses `sys.executable`, a temporary directory, and no user store, and it spends no Qoder credits.

Append to `tests/test_qoder_runner.py`:

```python
@unittest.skipIf(os.name != "nt", "Job Objects are a Windows mechanism")
class JobObjectLiveTests(unittest.TestCase):
    def test_closing_the_job_kills_the_grandchild(self):
        """Probe result was JOB_OBJECT_KILLS_TREE; this re-proves it in prod."""
        marker = Path(tempfile.mkdtemp()) / "alive.txt"
        child = (
            "import subprocess,sys,os;"
            f"g = subprocess.Popen([sys.executable,'-c',"
            f"'import time,io;io.open(r\"{marker}\",\"w\").write(\"1\");"
            "time.sleep(60)']);"
            "print(g.pid, flush=True);"
            "time.__class__;"
            "import time;time.sleep(60)"
        )
        with mock.patch.object(qr, "scrub_env", return_value=dict(os.environ)):
            stop = threading.Event()
            thread = threading.Thread(
                target=lambda: qr.run_task(
                    task="unused", workspace=tempfile.gettempdir(),
                    cli=sys.executable, env=dict(os.environ),
                    stop_event=stop, popen=None, on_event=None, poll=0.2),
                daemon=True)
            # run_task builds argv as [cli, "-p", ...]; drive the job layer
            # directly instead so the stub's argv shape does not matter.
        job, ok = qr.create_kill_job()
        self.assertTrue(ok, "CreateJobObjectW + kill-on-close must work here")
        process = subprocess.Popen(
            [sys.executable, "-c", child], cwd=tempfile.gettempdir(),
            stdout=subprocess.PIPE, text=True)
        self.assertTrue(qr.assign_process_to_job(job, process._handle))
        grandchild_pid = int(process.stdout.readline().strip())
        close = qr.close_job
        close(job)
        process.wait(timeout=30)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if not psutil.pid_exists(grandchild_pid):
                break
            time.sleep(0.2)
        self.assertFalse(psutil.pid_exists(grandchild_pid),
                         "closing the job must kill the whole tree")
```

Add `import os`, `import subprocess`, `import tempfile`, `import time`, `import psutil` to the test module's imports.

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner.JobObjectLiveTests -v
```
Expected: `Ran 1 test` then `OK`. If `create_kill_job` returns `(None, False)` the probe's premise has changed on this machine; record the measured return and stop the slice — R7's cancellation guarantee is the reason the IDE route was replaceable.

- [ ] **Step 6: Commit (on controller verification)**

```bash
git add qoder_runner.py tests/test_qoder_runner.py
git commit -m "$(cat <<'EOF'
feat(qoder): run the CLI headless under a kill-on-close job

The child gets only the measured 19-variable allowlist plus
QODER_CONFIG_DIR, because inheriting QODER_AGENT_SDK_* or
QODER_SESSION_TYPE kills it with sdk_worker_removed at exit 42.
Stop, the kill switch and the 30-minute ceiling now poll at one
second and close a Job Object; taskkill is the fallback if
assignment ever fails. The exit code travels, it never decides.
EOF
)"
```

---

## Task 4: Effect probe, verify gate, and the R1 status matrix

**Files:**
- Modify: `qoder_runner.py`
- Modify: `tests/test_qoder_runner.py`

**Interfaces:**
- Consumes: `run_task(...)` and `RunOutcome` (Task 3), `interpret_stream` (Task 2).
- Produces:
  - `measure_effects(workspace, base_commit, *, run=None) -> tuple[tuple[str, ...], str]` — returns `(changed_files, diff_stat)`
  - `run_verify(command: str, workspace, *, env=None, timeout=VERIFY_TIMEOUT_SECONDS, popen=None) -> int | None`
  - `decide_status(*, cancelled: bool, changed_files, verify_cmd, verify_exit) -> str` — returns one of `failed`, `unobserved`, `completed`
  - `VERIFY_TIMEOUT_SECONDS = 600` — the verify command's own ceiling; the rulings specify no timeout for it (spec OQ4), so this is the plan's provisional value and the reviewer may reject it on its own.
  - `run_task` now fills `changed_files`, `diff_stat`, `verify_exit`, `status`.

R1a is expressed structurally: `decide_status` takes **no** `exit_code` parameter. Effect beats exit code, so the process return value cannot reach the decision.

- [ ] **Step 1: Write the failing test**

```python
class GitFactTests(unittest.TestCase):
    def fake_run(responses):
        def run(argv, **kwargs):
            key = argv[2] if len(argv) > 2 else argv[0]
            for fragment, payload in responses.items():
                if fragment in " ".join(argv):
                    return mock.Mock(returncode=payload[0],
                                     stdout=payload[1], stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")
        return run

    def test_changed_files_are_the_name_only_list(self):
        run = self.fake_run({
            "--name-only": (0, "parser.py\ntests/test_parser.py\n"),
            "--stat": (0, " parser.py | 4 +++\n 1 file changed, 4 insertions(+)"),
        })
        changed, stat = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(changed, ("parser.py", "tests/test_parser.py"))
        self.assertIn("1 file changed", stat)

    def test_empty_diff_is_an_empty_tuple_not_none(self):
        run = self.fake_run({"--name-only": (0, "\n"), "--stat": (0, "")})
        changed, stat = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(changed, ())
        self.assertEqual(stat, "")

    def test_a_git_failure_raises_rather_than_claiming_unchanged(self):
        run = self.fake_run({"--name-only": (128, ""), "--stat": (128, "")})
        with self.assertRaises(qr.RunnerError):
            qr.measure_effects("C:/ws", "340ff99", run=run)

    def test_untracked_new_files_count_as_changes(self):
        """Provisional answer to spec OQ6: a new file is an effect."""
        def run(argv, **kwargs):
            joined = " ".join(argv)
            if "--name-only" in joined:
                return mock.Mock(returncode=0, stdout="", stderr="")
            if "--others" in joined:
                return mock.Mock(returncode=0, stdout="new_module.py\n",
                                 stderr="")
            return mock.Mock(returncode=0, stdout="", stderr="")

        changed, _ = qr.measure_effects("C:/ws", "340ff99", run=run)
        self.assertEqual(changed, ("new_module.py",))


class VerifyGateTests(unittest.TestCase):
    def test_verify_exit_code_is_returned(self):
        seen = {}

        def popen(argv, **kwargs):
            seen["argv"] = argv
            seen["cwd"] = kwargs["cwd"]
            return mock.Mock(wait=lambda timeout=None: 3, pid=1)

        self.assertEqual(
            qr.run_verify("python -m unittest", "C:/ws", popen=popen), 3)
        self.assertEqual(seen["argv"][0], "cmd.exe")
        self.assertEqual(seen["cwd"], "C:/ws")

    def test_a_command_that_cannot_start_is_none(self):
        def popen(argv, **kwargs):
            raise OSError("blocked")

        self.assertIsNone(qr.run_verify("nope", "C:/ws", popen=popen))


class StatusMatrixTests(unittest.TestCase):
    def test_cancelled_wins_over_everything(self):
        self.assertEqual(qr.decide_status(
            cancelled=True, changed_files=("a.py",), verify_cmd="t",
            verify_exit=0), "cancelled")

    def test_empty_diff_is_failed_even_on_success(self):
        """Measured run B: subtype success, num_turns 6, nothing changed."""
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=(), verify_cmd="t",
            verify_exit=0), "failed")

    def test_changes_without_a_verify_command_are_unobserved(self):
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=("a.py",), verify_cmd=None,
            verify_exit=None), "unobserved")

    def test_changes_with_a_passing_verify_are_completed(self):
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=("a.py",), verify_cmd="t",
            verify_exit=0), "completed")

    def test_changes_with_a_failing_verify_are_failed(self):
        self.assertEqual(qr.decide_status(
            cancelled=False, changed_files=("a.py",), verify_cmd="t",
            verify_exit=1), "failed")

    def test_r1a_effect_beats_exit_code(self):
        """A non-zero CLI exit with a diff and a passing verify is completed."""
        process = FakeProcess([json.dumps(result_event())], returncode=7)
        outcome = qr.run_task(
            task="Fix the parser", workspace="C:/ws", cli="C:/c",
            env=dict(qr.ENV_ALLOWLIST), verify_cmd="python -m unittest",
            stop_event=threading.Event(), popen=lambda argv, **k: process,
            monotonic=iter([0.0, 1.0]).__next__, sleep=lambda _s: None,
            measure=lambda ws, bc: (("parser.py",), " parser.py | 4 +++"),
            verify=lambda *a, **k: 0, timeout=1800, poll=1.0)
        self.assertEqual(outcome.exit_code, 7)
        self.assertEqual(outcome.status, "completed")

    def test_a_verify_command_that_cannot_start_is_unobserved(self):
        process = FakeProcess([json.dumps(result_event())])
        outcome = qr.run_task(
            task="Fix", workspace="C:/ws", cli="C:/c",
            env=dict(qr.ENV_ALLOWLIST), verify_cmd="python -m unittest",
            stop_event=threading.Event(), popen=lambda argv, **k: process,
            monotonic=iter([0.0, 1.0]).__next__, sleep=lambda _s: None,
            measure=lambda ws, bc: (("parser.py",), " 1 file changed"),
            verify=lambda *a, **k: None, timeout=1800, poll=1.0)
        self.assertEqual(outcome.status, "unobserved")

    def test_cancelled_run_skips_the_probes(self):
        called = []
        process = FakeProcess([json.dumps(result_event())], hang=True)
        stop = threading.Event()
        stop.set()
        outcome = qr.run_task(
            task="Fix", workspace="C:/ws", cli="C:/c",
            env=dict(qr.ENV_ALLOWLIST), verify_cmd="python -m unittest",
            stop_event=stop, popen=lambda argv, **k: process,
            monotonic=iter([0.0, 1.0]).__next__, sleep=lambda _s: None,
            measure=lambda ws, bc: called.append("measure") or ((), ""),
            verify=lambda *a, **k: called.append("verify") or 0,
            timeout=1800, poll=1.0)
        self.assertEqual(outcome.status, "cancelled")
        self.assertEqual(called, [])
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner -v
```
Expected new failures: `AttributeError: module 'qoder_runner' has no attribute 'measure_effects'`, `... 'run_verify'`, `... 'decide_status'`, and `TypeError: run_task() got an unexpected keyword argument 'verify_cmd'` for the two `run_task` cases.

- [ ] **Step 3: Write the minimal implementation**

```python
VERIFY_TIMEOUT_SECONDS = 600        # spec OQ4, provisional


def _git_lines(run, workspace, *args):
    run = run or (lambda argv, **k: subprocess.run(
        argv, cwd=str(k.pop("cwd", ".")), text=True, capture_output=True,
        timeout=60, check=False))
    try:
        result = run(["git", *args], cwd=str(workspace))
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerError(f"QODER_DIFF_FAILED: {exc}") from exc
    return result


def measure_effects(workspace, base_commit, *, run=None):
    """(changed_files, diff_stat) measured against the recorded base commit."""
    names = _git_lines(run, workspace, "diff", "--name-only",
                       str(base_commit or "HEAD"))
    if getattr(names, "returncode", 1) != 0:
        raise RunnerError(
            "QODER_DIFF_FAILED: could not diff against "
            f"{base_commit or 'HEAD'}")
    tracked = [line.strip() for line in (names.stdout or "").splitlines()
               if line.strip()]
    others = _git_lines(run, workspace, "ls-files", "--others",
                        "--exclude-standard")
    untracked = ([line.strip() for line in (others.stdout or "").splitlines()
                  if line.strip()]
                 if getattr(others, "returncode", 1) == 0 else [])
    stat = _git_lines(run, workspace, "diff", "--stat",
                      str(base_commit or "HEAD"))
    return (tuple(dict.fromkeys(tracked + untracked)),
            " ".join((stat.stdout or "").split())[:500])


def run_verify(command, workspace, *, env=None, timeout=VERIFY_TIMEOUT_SECONDS,
               popen=None):
    """Exit code of the human-approved command, or None when it never started."""
    if not command or not str(command).strip():
        return None
    popen = popen or subprocess.Popen
    try:
        process = popen(["cmd.exe", "/c", str(command)],
                        cwd=str(workspace), text=True,
                        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                        env=env)
    except Exception:
        return None
    try:
        return int(process.wait(timeout=timeout))
    except Exception:
        try:
            process.kill()
        except Exception:
            pass
        return None


def decide_status(*, cancelled, changed_files, verify_cmd, verify_exit):
    """R1's matrix. exit_code is deliberately not a parameter (R1a)."""
    if cancelled:
        return "cancelled"
    if not changed_files:
        return "failed"
    if not verify_cmd:
        return "unobserved"
    if verify_exit is None:
        return "unobserved"
    return "completed" if verify_exit == 0 else "failed"
```

Wire them into `run_task`'s tail. Replace the `return dataclasses.replace(...)` block from Task 3 with:

```python
        exit_code = process.poll()
        outcome = interpret_stream(collected)
        cancelled = killed or timed_out
        if cancelled:
            # The user stopped it; the tree is dead and the work is whatever
            # it was at that instant. No diff probe, no verify spend.
            return dataclasses.replace(outcome, exit_code=exit_code,
                                       status="cancelled")
        changed, stat = (measure if measure is not None else measure_effects)(
            workspace, base_commit)
        verify_exit = None
        if verify_cmd:
            verify_exit = (verify if verify is not None else run_verify)(
                verify_cmd, workspace, env=environment)
        return dataclasses.replace(
            outcome, exit_code=exit_code, changed_files=tuple(changed),
            diff_stat=stat, verify_exit=verify_exit,
            status=decide_status(cancelled=False, changed_files=tuple(changed),
                                 verify_cmd=verify_cmd,
                                 verify_exit=verify_exit))
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_runner -v
```
Expected: `Ran 41 tests` then `OK`. The live `JobObjectLiveTests` case runs last and must still pass.

- [ ] **Step 5: Confirm the runner never touches a user store**

```bash
git status --porcelain
```
Expected: only `qoder_runner.py`, `tests/test_qoder_runner.py`, `tests/fixtures/qoder_stream_small_fix.jsonl`. No `skills/**/SKILL.md`, no `.env`, nothing under a Kestrel memory path.

- [ ] **Step 6: Commit (on controller verification)**

```bash
git add qoder_runner.py tests/test_qoder_runner.py
git commit -m "$(cat <<'EOF'
feat(qoder): decide the run from disk, not from the payload

measure_effects() diffs against the recorded base commit and counts
untracked files; run_verify() returns the approved command's exit code
or None. decide_status() implements R1 with no exit_code parameter, so
a non-zero exit with a diff and a passing verify reads completed.
A cancelled run skips both probes.
EOF
)"
```

---

## Task 5: Preflight refusals — dirty paths, base commit, CLI, auth, concurrency

**Files:**
- Modify: `qoder_delegate.py:355-414` (`preflight_workspace`) and the deleted-API region
- Modify: `tests/test_qoder_workspace.py`
- Modify: `tests/test_qoder_delegate.py`

**Interfaces:**
- Consumes: `qoder_delegate._git`, `_git_result`, `WORKSPACE_NAME`, `WORKSPACE_BRANCH`, `default_workspace`, `begin_task_delegation`; `qoder_runner.resolve_cli`, `ENV_ALLOWLIST`, `RunnerError` (Tasks 3–4).
- Produces:
  - `@dataclasses.dataclass(frozen=True) DelegationTarget` with fields `workspace: Path`, `base_commit: str`, `cli_path: str`
  - `preflight_workspace(repo_root, workspace=None, create=False, *, os_module=None, stop_event=None) -> Path` — unchanged signature, new dirty message
  - `workspace_base_commit(workspace, *, git=None) -> str`
  - `dirty_paths(workspace, *, git=None) -> list[str]`
  - `assert_cli_ready(env=None, *, resolve=None, run=None) -> str` — presence plus authentication in one call
  - `preflight_delegation(repo_root, workspace=None, *, create=False, env=None, os_module=None, stop_event=None) -> DelegationTarget`
  - `CLI_MISSING = "QODER_CLI_MISSING"`, `CLI_UNAUTHENTICATED = "QODER_NOT_LOGGED_IN"`, `WORKSPACE_DIRTY = "QODER_WORKSPACE_DIRTY"`
  - `begin_task_delegation()` stays as the R5b mechanism (spec OQ9).

- [ ] **Step 1: Write the failing tests**

Create `tests/test_qoder_preflight.py`. The existing `tests/test_qoder_workspace.py` keeps its `FakeGit` harness; this new module isolates the four R5 refusals so a reviewer can gate them alone.

```python
"""R5 preflight refusals. Nothing here touches the live qoder workspace."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_delegate as qd
import qoder_runner as qr


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.git = mock.MagicMock()

    def test_dirty_workspace_lists_the_paths(self):
        self.git.return_value = mock.Mock(
            returncode=0, stdout=" M parser.py\n?? scratch.py\n", stderr="")
        with mock.patch.object(qd, "_git", self.git):
            self.assertEqual(
                qd.dirty_paths("C:/ws"), ["parser.py", "scratch.py"])

    def test_base_commit_is_the_worktree_head(self):
        self.git.return_value = mock.Mock(
            returncode=0, stdout="340ff99abc\n", stderr="")
        with mock.patch.object(qd, "_git", self.git):
            self.assertEqual(qd.workspace_base_commit("C:/ws"), "340ff99abc")
        self.git.assert_called_once_with(
            "C:/ws", "rev-parse", "HEAD")

    def test_missing_cli_refuses_with_the_resolved_path(self):
        with mock.patch.object(
                qr, "resolve_cli",
                side_effect=qr.RunnerError("QODER_SPAWN_FAILED: no binary")):
            with self.assertRaises(qd.DelegateError) as caught:
                qd.assert_cli_ready({"USERPROFILE": "C:/Users/USER"})
        self.assertIn(qd.CLI_MISSING, str(caught.exception))

    def test_unauthenticated_cli_refuses(self):
        """Measured: -p prints the notice and exits 0, so stdout decides."""
        run = mock.Mock(return_value=mock.Mock(
            returncode=0, stdout="Not logged in · Please run /login\n",
            stderr=""))
        with mock.patch.object(qr, "resolve_cli", return_value="C:/cli.exe"), \
                mock.patch.object(qd.subprocess, "run", run):
            with self.assertRaises(qd.DelegateError) as caught:
                qd.assert_cli_ready({}, run=run)
        self.assertIn(qd.CLI_UNAUTHENTICATED, str(caught.exception))

    def test_authenticated_cli_returns_the_path(self):
        run = mock.Mock(return_value=mock.Mock(
            returncode=0, stdout="Status: Logged in\n", stderr=""))
        with mock.patch.object(qr, "resolve_cli", return_value="C:/cli.exe"):
            self.assertEqual(qd.assert_cli_ready({}, run=run), "C:/cli.exe")

    def test_second_concurrent_delegation_is_refused(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        with self.assertRaises(qd.DelegateError):
            qd.begin_task_delegation()

    def test_preflight_delegation_returns_target_facts(self):
        target = qd.DelegationTarget(
            workspace=Path("C:/ws"), base_commit="340ff99", cli_path="C:/c")
        self.assertEqual(target.base_commit, "340ff99")
        self.assertEqual(target.workspace, Path("C:/ws"))
```

Then retarget `tests/test_qoder_workspace.py`: replace the assertion that the dirty refusal says only `"Qoder workspace is dirty"` with one that the raised `DelegateError` text contains the changed path. Do not delete any other case in that module in this task — the IDE-launcher cases are retired in Task 7, where the deletion is reviewed next to the sweep.

- [ ] **Step 2: Run the tests to verify they fail**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_preflight -v
```
Expected: `AttributeError: module 'qoder_delegate' has no attribute 'dirty_paths'`, `... 'workspace_base_commit'`, `... 'assert_cli_ready'`, `... 'DelegationTarget'`.

- [ ] **Step 3: Write the minimal implementation**

Add to `qoder_delegate.py`, above `preflight_workspace`:

```python
CLI_MISSING = "QODER_CLI_MISSING"
CLI_UNAUTHENTICATED = "QODER_NOT_LOGGED_IN"
WORKSPACE_DIRTY = "QODER_WORKSPACE_DIRTY"
_NOT_LOGGED_IN = "not logged in"


@dataclasses.dataclass(frozen=True)
class DelegationTarget:
    workspace: Path
    base_commit: str
    cli_path: str


def dirty_paths(workspace, *, git=None) -> list[str]:
    """The changed paths, so R5(a) can name them instead of only refusing."""
    git = _git if git is None else git
    raw = git(workspace, "status", "--porcelain")
    paths = []
    for line in raw.splitlines():
        entry = line[2:].strip() if len(line) > 2 else ""
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        if entry:
            paths.append(entry)
    return paths


def workspace_base_commit(workspace, *, git=None) -> str:
    git = _git if git is None else git
    return git(workspace, "rev-parse", "HEAD")


def assert_cli_ready(env=None, *, resolve=None, run=None) -> str:
    """R5(c) and R5(d). Exit code cannot be trusted: the unauthenticated
    -p form prints the notice and exits 0, so the payload decides."""
    import qoder_runner as qr

    resolve = qr.resolve_cli if resolve is None else resolve
    source = dict(os.environ if env is None else env)
    try:
        cli_path = resolve(source)
    except qr.RunnerError as exc:
        raise DelegateError(f"{CLI_MISSING}: {exc}") from exc
    run = run or (lambda argv, **k: subprocess.run(
        argv, text=True, capture_output=True, timeout=30, check=False,
        env=qr.scrub_env(source)))
    try:
        probe = run([cli_path, "status"])
    except (OSError, subprocess.SubprocessError) as exc:
        raise DelegateError(f"{CLI_MISSING}: could not probe login: {exc}") from exc
    text = f"{getattr(probe, 'stdout', '') or ''} {getattr(probe, 'stderr', '') or ''}".casefold()
    if _NOT_LOGGED_IN in text:
        raise DelegateError(
            f"{CLI_UNAUTHENTICATED}: run `qodercli login` and delegate again")
    return cli_path
```

Change the dirty refusal inside `preflight_workspace` (currently `Qoder workspace is dirty; clean or preserve its changes manually before delegating`) to name the paths:

```python
    status = _git(workspace, "status", "--porcelain")
    if status:
        listed = ", ".join(dirty_paths(workspace, git=lambda *a, **k: status)
                           [:8]) or "unlisted changes"
        raise DelegateError(
            f"{WORKSPACE_DIRTY}: {listed}; clean or preserve them manually "
            "before delegating")
```

Add the aggregate entry point below `preflight_workspace`:

```python
def preflight_delegation(repo_root, workspace=None, *, create=False, env=None,
                         os_module=None, stop_event=None) -> DelegationTarget:
    """One call for everything R5 refuses: workspace, base commit, CLI, auth."""
    target_workspace = preflight_workspace(
        repo_root, workspace, create=create, os_module=os_module,
        stop_event=stop_event)
    _check_abort(os_module, stop_event)
    base_commit = workspace_base_commit(target_workspace)
    cli_path = assert_cli_ready(env, run=None)
    return DelegationTarget(workspace=target_workspace,
                            base_commit=base_commit, cli_path=cli_path)
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_preflight tests.test_qoder_workspace tests.test_task_ledger_delegations -v
```
Expected: `OK`. `test_qoder_workspace` still reports 33 tests, plus the new dirty-path assertion, and `test_qoder_preflight` adds 7.

- [ ] **Step 5: Prove the live workspace was not touched**

```bash
git -C "C:/Users/USER/AgentBot" worktree list
```
Expected: `AgentBot-qoder-workspace` still on `kestrel-qoder`. Run no test that writes inside it; R5 forbids modifying its contents from this slice, and it belongs to a running app.

- [ ] **Step 6: Commit (on controller verification)**

```bash
git add qoder_delegate.py tests/test_qoder_preflight.py tests/test_qoder_workspace.py
git commit -m "$(cat <<'EOF'
feat(qoder): refuse a delegation before approval, and name the reason

Preflight now lists the dirty paths, records the worktree HEAD as
base_commit, and refuses when the CLI is absent or logged out. The
auth probe reads stdout because the unauthenticated -p form prints
"Not logged in" and exits 0.
EOF
)"
```

---

## Task 6: Supervisor thread rework — `QoderMonitor` runs instead of watches

**Files:**
- Modify: `qoder_monitor.py:10-14` (constants), `:63-113` (vision parser), `:116-305` (`QoderMonitor`)
- Modify: `tests/test_qoder_monitor.py`

**Interfaces:**
- Consumes: `qoder_runner.run_task(...) -> RunOutcome` (Tasks 3–4), `TaskLedger.update_delegation` / `finish_delegation` (Task 1).
- Produces:
  - kept: `MAX_DURATION_SECONDS = 1800`, `MAX_OBSERVATION_CHARS = 500`, `STOP_CANCELLED`, `KILL_SWITCH_CANCELLED`, `redact_text(text) -> str`, `bounded_observation(text) -> str`
  - new: `KILL_POLL_SECONDS = 1.0`, `MONITOR_ERROR = "MONITOR_UNAVAILABLE"`, `SPAWN_ERROR_CODE = "QODER_SPAWN_FAILED"`
  - new: `@dataclasses.dataclass SupervisorContext(stop_event, kill_active, report, timeout)`
  - changed: `QoderMonitor(ledger, task_id, goal, stop_event, run, progress, release_guard=None, *, kill_active=None, monotonic=None)` — `capture` and `analyze` become one `run` callable
  - unchanged: `start()`, `stop()`, `join(timeout=None)`, `is_alive()`
  - deleted: `POLL_INTERVAL_SECONDS`, `MAX_OBSERVATIONS`, `MAX_CONSECUTIVE_FAILURES`, `parse_observation`, `_goal_terms`, `_done_evidence_is_valid`, `_failed_evidence_is_valid`, `_is_negated`, `_SUCCESS_MARKERS`, `_FAILURE_SIGNAL_RE`, `_NEGATION_WORDS`, `_STOP_WORDS`, `_CLAUSE_BREAK_RE`, the `wait` parameter
- `agent.py:1162` imports `qoder_monitor.redact_text` for `list_tasks`; that name must survive.

The monitor no longer polls. `run_task` polls the stop event and the kill switch at ~1 second from inside the same thread, so the thread's only bound is the ceiling the runner enforces. The contract the GUI depends on — `stop_event`, `release_guard`, `kill_active`, bounded lifetime, `report_progress` — is preserved deliberately: its bounds are the safety story.

- [ ] **Step 1: Write the failing test**

Replace the capture/analysis fixtures at the top of `tests/test_qoder_monitor.py` with a run stub, and rewrite the loop cases. Keep every cancellation, release-guard, and redaction test; retarget its fixtures.

```python
def outcome(**overrides):
    base = dict(subtype="success", is_error=False, num_turns=6,
                duration_ms=20500, session_id="8f2c", result_text="Done.",
                permission_denials=(), tool_uses=("Edit",), events=(),
                changed_files=("parser.py",), diff_stat=" 1 file changed",
                verify_exit=0, exit_code=0, status="completed")
    base.update(overrides)
    return qr.RunOutcome(**base)
```


Add to `tests/test_qoder_monitor.py`'s import block: `import qoder_runner as qr`, `import dataclasses` if not already present, and these helpers, which the new cases use. `FakeClock`, `temp_capture`, and `_CAPTURE_PATHS` are deleted with the capture path.

```python
class SupervisorHelperTests(unittest.TestCase):
    pass


def _supervisor_case(self):
    """Shared fixtures the new cases above assume."""
    self.progress = []
    self.released = []
    self.release_guard = lambda: self.released.append("released")


def wait_for_done(self, limit=5.0):
    deadline = time.monotonic() + limit
    while self.monitor_thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)
    self.assertFalse(self.monitor_thread.is_alive(), "monitor did not finish")


def wait_for(self, ledger, task_id, limit=5.0):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if ledger.get_delegation(task_id)["status"] not in (
                "starting", "running"):
            return
        time.sleep(0.01)
    self.fail("delegation never reached a terminal status")


def fresh_ledger(self):
    temporary = tempfile.mkdtemp()
    path = Path(temporary) / "task_ledger.json"
    ledger = task_ledger.TaskLedger(path)
    task = ledger.add_task("Sub task")
    ledger.activate_task(task["id"])
    ledger.start_delegation(task["id"], "C:/ws", "a" * 64, 10, "340ff99")
    return ledger, task["id"]
```

Bind them onto the test class the way the existing module binds its own helpers, and have `self.monitor(...)` store its return value on `self.monitor_thread` after calling `start()`. `self.path`, `self.ledger`, `self.task_id`, and `self.stop` already exist in that module's `setUp`; extend `setUp` to call `_supervisor_case(self)` and to give the delegation a `base_commit` of `"340ff99"`.

```python
class RecordingRun:
    def __init__(self, result=None, raises=None):
        self.result = result or outcome()
        self.raises = raises
        self.contexts = []

    def __call__(self, context):
        self.contexts.append(context)
        if self.raises is not None:
            raise self.raises
        return self.result


class SupervisorTests(unittest.TestCase):
    def monitor(self, run, **overrides):
        kwargs = dict(ledger=self.ledger, task_id=self.task_id,
                      goal="make the parser pass", stop_event=self.stop,
                      run=run, progress=self.progress.append,
                      release_guard=self.released.append,
                      kill_active=lambda: False)
        kwargs.update(overrides)
        return qm.QoderMonitor(**kwargs)

    def test_completed_verdict_is_recorded_with_the_diff(self):
        run = RecordingRun()
        self.monitor(run).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertIn("1 file changed", record["last_observation"])
        self.assertEqual(self.released, ["released"])

    def test_run_facts_reach_the_ledger(self):
        run = RecordingRun(result=outcome(exit_code=7, verify_exit=0,
                                         session_id="8f2c", num_turns=6))
        self.monitor(run).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["exit_code"], 7)
        self.assertEqual(record["verify_exit"], 0)
        self.assertEqual(record["num_turns"], 6)

    def test_each_status_is_written_through(self):
        for status in ("completed", "failed", "unobserved", "cancelled"):
            with self.subTest(status=status):
                ledger, task_id = self.fresh_ledger()
                run = RecordingRun(result=outcome(status=status))
                qm.QoderMonitor(ledger, task_id, "goal", threading.Event(),
                                run, self.progress.append,
                                kill_active=lambda: False).start()
                self.wait_for(ledger, task_id)
                self.assertEqual(ledger.get_delegation(task_id)["status"],
                                 status)

    def test_spawn_error_is_failed_not_cancelled(self):
        run = RecordingRun(raises=qr.RunnerError("QODER_SPAWN_FAILED: gone"))
        self.monitor(run).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "failed")
        self.assertIn("QODER_SPAWN_FAILED", record["error"])

    def test_unexpected_error_is_unobserved(self):
        run = RecordingRun(raises=RuntimeError("boom"))
        self.monitor(run).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], qm.MONITOR_ERROR)

    def test_context_carries_the_bound(self):
        run = RecordingRun()
        self.monitor(run).start()
        self.wait_for_done()
        context = run.contexts[0]
        self.assertIs(context.stop_event, self.stop)
        self.assertEqual(context.timeout, qm.MAX_DURATION_SECONDS)
        self.assertTrue(callable(context.report))

    def test_guard_is_released_exactly_once_on_every_path(self):
        for raises in (None, qr.RunnerError("x"), RuntimeError("y")):
            with self.subTest(raises=raises):
                self.released.clear()
                self.monitor(RecordingRun(raises=raises)).start()
                self.wait_for_done()
                self.assertEqual(self.released, ["released"])

    def test_progress_is_prefixed_and_bounded(self):
        run = RecordingRun(result=outcome(
            diff_stat="x" * 900, status="failed", changed_files=()))
        self.monitor(run).start()
        self.wait_for_done()
        self.assertTrue(all(line.startswith("Qoder: ") for line in self.progress))
        self.assertTrue(all(len(line) <= len("Qoder: ") + 500
                            for line in self.progress))

    def test_goal_text_never_reaches_the_ledger(self):
        goal = "rename every module to zebra-cases"
        run = RecordingRun(result=outcome(diff_stat=goal, changed_files=()))
        self.monitor(run, goal=goal).start()
        self.wait_for_done()
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("zebra-cases", raw)
```

Delete the tests that exercise `parse_observation`, the `DONE`/`FAILED` evidence validators, `MAX_OBSERVATIONS`, and the three-consecutive-capture-failure path. They have no production counterpart after this task. Keep and re-fixture the cancellation tests so they assert the new reason codes and the fact that the runner was handed the stop event.

- [ ] **Step 2: Run the test to verify it fails**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_monitor -v
```
Expected: `TypeError: QoderMonitor.__init__() got an unexpected keyword argument 'run'` for the new cases, and `AttributeError: module 'qoder_monitor' has no attribute 'SupervisorContext'` / `'MONITOR_ERROR'`.

- [ ] **Step 3: Write the minimal implementation**

Rewrite the tail of `qoder_monitor.py`. Remove the capture budget constants and every vision-response helper; keep `redact_text` and `bounded_observation` byte-for-byte, because `agent.list_tasks` imports them.

```python
KILL_POLL_SECONDS = 1.0
MONITOR_ERROR = "MONITOR_UNAVAILABLE"


@dataclasses.dataclass(frozen=True)
class SupervisorContext:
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
        self.goal = goal
        self.stop_event = stop_event
        self.run = run
        self.progress = progress
        self.release_guard = release_guard
        self.kill_active = kill_active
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
        """An unreadable probe counts as latched; stopping costs only a run."""
        if self.kill_active is None:
            return False
        try:
            return bool(self.kill_active())
        except Exception:
            return True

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

    def _finish_outcome(self, outcome):
        detail = outcome.diff_stat or outcome.result_text or "No change measured."
        if outcome.status == "cancelled":
            if self.stop_event.is_set():
                self._finish("cancelled",
                             "Stopped; the Qoder process tree was killed.",
                             STOP_CANCELLED)
            else:
                self._finish("cancelled",
                             "Kill switch latched; the Qoder process tree "
                             "was killed.", KILL_SWITCH_CANCELLED)
            return
        self.ledger.update_delegation(
            self.task_id, "running", bounded_observation(
                f"exit {outcome.exit_code}; {detail}"))
        self._finish_outcome_record(outcome, detail)

    def _finish_outcome_record(self, outcome, detail):
        self.ledger.finish_delegation(
            self.task_id, outcome.status or "unobserved",
            bounded_observation(detail),
            None if outcome.status != "failed" else _failure_code(outcome),
            session_id=outcome.session_id, exit_code=outcome.exit_code,
            num_turns=outcome.num_turns, verify_exit=outcome.verify_exit)

    def _run(self):
        context = SupervisorContext(
            stop_event=self.stop_event,
            kill_active=self._kill_switch_is_active,
            report=self._report, timeout=MAX_DURATION_SECONDS)
        try:
            outcome = self.run(context)
        except RunnerUnavailable as exc:
            self._finish("failed", str(exc), SPAWN_ERROR_CODE)
            return
        except Exception as exc:
            self._finish("unobserved",
                         f"Run stopped after an internal error: "
                         f"{type(exc).__name__}.", MONITOR_ERROR)
            return
        try:
            self._finish_outcome(outcome)
        except Exception as exc:
            self._finish("unobserved",
                         f"Verdict could not be recorded: "
                         f"{type(exc).__name__}.", MONITOR_ERROR)
```

Add above the class:

```python
import dataclasses

try:
    import qoder_runner as _qr
    RunnerUnavailable = _qr.RunnerError
    SPAWN_ERROR_CODE = _qr.SPAWN_FAILED
except Exception:      # the monitor must import without the runner present
    class RunnerUnavailable(Exception):
        pass
    SPAWN_ERROR_CODE = "QODER_SPAWN_FAILED"


def _failure_code(outcome):
    if not outcome.changed_files:
        return "NOTHING_CHANGED"
    if outcome.verify_exit:
        return "VERIFY_FAILED"
    return None
```

Import `dataclasses` at the top with the other stdlib imports rather than mid-file; the block above shows it inline only to mark where the new names go.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_monitor -v
```
Expected: `OK`. The count drops below 33 because the capture and vision-parser cases lose their subjects; record the exact number in the commit body so the 245-test baseline in the Verification section can be reconciled against an intentional delta rather than a silent one (spec OQ8).

- [ ] **Step 5: Verify the GUI's monitor contract still holds**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_stop tests.test_task_tools -v
```
Expected: both `OK` only after `tests/test_gui_stop.py`'s fake monitor is given a `run` callable instead of `capture`/`analyze`. That fixture edit belongs to this task: in `tests/test_gui_stop.py`, wherever a `QoderMonitor` is constructed, replace the `capture=`/`analyze=` arguments with `run=lambda context: qr.RunOutcome(status="cancelled")` and add `import qoder_runner as qr`.

- [ ] **Step 6: Commit (on controller verification)**

```bash
git add qoder_monitor.py tests/test_qoder_monitor.py tests/test_gui_stop.py
git commit -m "$(cat <<'EOF'
refactor(qoder): the monitor runs the delegation instead of watching it

Capture and analysis are gone, so Z-order can no longer decide what
Kestrel believes. The thread keeps stop_event, release_guard,
kill_active, the 1800-second bound and the redaction helpers that
list_tasks imports; it hands the run a SupervisorContext and writes
the runner's verdict, including the diff stat and the run facts.
EOF
)"
```

---

## Task 7: `delegate_task` gains `verify_cmd`; `delegate_to_qoder` is deleted

**Files:**
- Modify: `agent.py` — `delegate_task` (5971–6203 region: `delegate_to_qoder`, `_build_qoder_task_prompt`, `_qoder_approval_payload`, `delegate_task`), `ToolSpec("delegate_task", ...)` at 6859–6882, `VALID_TOOLS` at 5383, `_normalize_action`/`_parse_action`/queue branches at 1640, 1728, 1749, `_execute_tool_impl` at 7052, dispatch at 7121, `_autonomous_tool_spec` at 7299, autonomous arg validation at 7682, `_execute` at 7724 and 7744
- Modify: `prompt_catalog.py:24`, `:101`, `:170`
- Modify: `native_tools.py:22`
- Modify: `autonomous_loop.py:171`
- Modify: `goal_verification.py:535`
- Modify: `qoder_delegate.py` — delete `QoderWindow`, `_validate`, `find_qoder_windows`, `_activate_native`, `_focus_window`, `_check`, `_resolve_clipboard`, `_resolve_keyboard`, `_submit_to_window`, `_validate_task_prompt`, `submit_task_prompt`, `capture_workspace_window`, `delegate_to_qoder`, `resolve_qoder_executable`, `find_workspace_window`, `open_workspace_window`, `QODER_WINDOW_WAIT_SECONDS`, `TASK_MAX_PROMPT_CHARS`, `TASK_MAX_GOAL_CHARS`, `DEFAULT_GOAL`, `CHAT_SHORTCUT`, the settle/attempt constants, `_FocusLost`, `_Cancelled`
- Modify tests: `tests/test_qoder_delegate.py`, `tests/test_qoder_workspace.py`, `tests/test_autonomous_integration.py`, `tests/test_autonomous_state.py`, `tests/test_goal_verification.py`, `tests/test_native_tools.py`, `tests/test_task_tools.py`

**Interfaces:**
- Consumes: `qoder_runner.run_task`, `SupervisorContext` and the new `QoderMonitor` signature (Task 6), `preflight_delegation`/`DelegationTarget` (Task 5), `start_delegation(..., base_commit)` and `finish_delegation(..., session_id=, exit_code=, num_turns=, verify_exit=)` (Task 1).
- Produces:
  - `delegate_task(input_value) -> str` accepting `{"task_title", "goal", "verify_cmd"?}`
  - `_build_qoder_task_prompt(task_title, goal, workspace, verify_cmd) -> str`
  - `_qoder_approval_payload(task, goal, workspace, previous_unobserved, base_commit, verify_cmd) -> dict`
  - `ToolSpec("delegate_task")` schema properties `task_title`, `goal`, `verify_cmd`; `required` unchanged; `additionalProperties: False`; `effect_class="system_control"`; `timeout=90`

Line numbers below are the ones recorded in the rulings. Measured in this tree the same eight sites sit twenty lines earlier — `agent.py:1640, 1728, 1749, 5383, 7052, 7121, 7299, 7682` — and there are three more the rulings did not count (`5971`/`5975` handler, `7724`, `7744`). Grep for the name and delete every hit rather than working from either list; the discrepancy is recorded as contradiction C1 in the docs report.

- [ ] **Step 1: Write the failing test for the `verify_cmd` field**

```python
class DelegateTaskToolSpecTests(unittest.TestCase):
    def test_verify_cmd_is_optional(self):
        spec = agent.TOOL_REGISTRY.get("delegate_task")
        props = spec.input_schema["properties"]
        self.assertEqual(
            set(props), {"task_title", "goal", "verify_cmd"})
        self.assertEqual(spec.input_schema["required"], ["task_title", "goal"])
        self.assertFalse(spec.input_schema["additionalProperties"])
        self.assertEqual(props["goal"]["maxLength"], task_ledger.MAX_GOAL_CHARS)
        self.assertEqual(props["verify_cmd"]["maxLength"],
                         task_ledger.MAX_VERIFY_CMD_CHARS)
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(spec.timeout, 90)

    def test_rejects_an_unknown_key(self):
        spec = agent.TOOL_REGISTRY.get("delegate_task")
        with self.assertRaises(InputValidationError):
            spec.validate({"task_title": "x", "goal": "y", "mode": "fast"})

    def test_rejects_an_overlong_verify_cmd(self):
        spec = agent.TOOL_REGISTRY.get("delegate_task")
        with self.assertRaises(InputValidationError):
            spec.validate({"task_title": "x", "goal": "y",
                           "verify_cmd": "z" * 501})


class DelegateTaskDispatchTests(unittest.TestCase):
    def test_handler_input_accepts_three_keys(self):
        with mock.patch.object(agent, "_current_task_ledger") as ledger, \
                mock.patch.object(agent, "_current_qoder_runtime",
                                  return_value=None):
            ledger.return_value = None
            result = agent.delegate_task(
                {"task_title": "Fix", "goal": "tests pass",
                 "verify_cmd": "python -m unittest"})
        self.assertEqual(result, "ERROR: Task ledger is unavailable.")

    def test_handler_rejects_a_fourth_key(self):
        self.assertEqual(
            agent.delegate_task({"task_title": "a", "goal": "b",
                                 "extra": "c"}),
            "ERROR: delegate_task input must contain task_title, goal and an "
            "optional verify_cmd.")

    def test_handler_rejects_an_overlong_verify_cmd(self):
        self.assertIn("verify_cmd", agent.delegate_task(
            {"task_title": "a", "goal": "b", "verify_cmd": "z" * 600}))
```

- [ ] **Step 2: Write the deletion assertions that must fail first**

```python
class DeletionSweepTests(unittest.TestCase):
    def test_tool_is_gone_everywhere(self):
        for module in ("agent", "prompt_catalog", "native_tools",
                       "autonomous_loop", "goal_verification",
                       "qoder_delegate"):
            source = Path(root, f"{module}.py").read_text(encoding="utf-8")
            self.assertNotIn("delegate_to_qoder", source, module)

    def test_registry_has_no_delegate(self):
        self.assertIsNone(agent.TOOL_REGISTRY.get("delegate_to_qoder"))
        self.assertNotIn("delegate_to_qoder", agent.VALID_TOOLS)

    def test_submission_and_capture_apis_are_gone(self):
        for name in ("submit_task_prompt", "capture_workspace_window",
                     "delegate_to_qoder", "resolve_qoder_executable",
                     "find_qoder_windows", "find_workspace_window",
                     "open_workspace_window"):
            self.assertFalse(hasattr(qd, name), name)

    def test_no_module_imports_mss_for_delegation(self):
        source = Path(root, "qoder_delegate.py").read_text(encoding="utf-8")
        self.assertNotIn("mss", source)

    def test_autonomous_loop_no_longer_defaults_to_the_deleted_tool(self):
        defaults = inspect.signature(
            autonomous_engine.AutonomousLoop.__init__).parameters
        self.assertIsNone(defaults["delegation_tool"].default)
```

`root` is `Path(__file__).parent.parent`; add `import inspect` and `import qoder_delegate as qd` to the test module's imports.

- [ ] **Step 3: Run the tests to verify they fail**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_delegate tests.test_task_tools -v
```
Expected: the three `DeletionSweepTests` cases fail with the name `delegate_to_qoder` present in each source; `test_verify_cmd_is_optional` fails with `AssertionError: Items in the first set but the second: 'verify_cmd'` reversed — the schema currently has two properties; `test_handler_input_accepts_three_keys` fails with the exact-string mismatch `ERROR: delegate_task input must contain exactly task_title and goal.`

- [ ] **Step 4: Change the tool**

Replace the input guard in `agent.delegate_task`:

```python
    if not isinstance(input_value, dict) or set(input_value) - {
            "task_title", "goal", "verify_cmd"} or "task_title" not in \
            input_value or "goal" not in input_value:
        return ("ERROR: delegate_task input must contain task_title, goal "
                "and an optional verify_cmd.")
    verify_cmd = input_value.get("verify_cmd")
    if verify_cmd is not None and (
            not isinstance(verify_cmd, str)
            or len(verify_cmd.strip()) > task_ledger.MAX_VERIFY_CMD_CHARS
            or "\x00" in verify_cmd):
        return ("ERROR: delegate_task verify_cmd must be text of at most "
                f"{task_ledger.MAX_VERIFY_CMD_CHARS} characters with no NUL.")
    verify_cmd = (verify_cmd or "").strip() or None
```

Add to the `ToolSpec`:

```python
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
                    "verify_cmd": {
                        "type": "string", "minLength": 1,
                        "maxLength": task_ledger.MAX_VERIFY_CMD_CHARS,
                    },
                },
                "required": ["task_title", "goal"],
                "additionalProperties": False,
            },
```

and change its description to `"Delegate the active task to the Qoder CLI with one approval and evidence-based completion; never completes the task."`

- [ ] **Step 5: Rewrite the run path inside `delegate_task`**

Replace the preflight/approval/submit/monitor block. The imports at the top of `delegate_task` become `import hashlib`, `import threading`, `import qoder_delegate as qd`, `import qoder_monitor as qm`, `import qoder_runner as qr`. The prompt no longer asks Qoder to use its own permission prompts, because the run uses `bypass_permissions`:

```python
    repo_root = Path(__file__).resolve().parent
    try:
        target = qd.preflight_delegation(repo_root, qd.default_workspace(repo_root))
    except (qd.DelegateError, OSError, ValueError) as exc:
        return f"ERROR: {exc}"

    payload = _qoder_approval_payload(
        task, goal, target.workspace, previous_unobserved,
        target.base_commit, verify_cmd)
    try:
        approved = runtime.request_approval(payload, timeout=60)
    except Exception as exc:
        return f"ERROR: Qoder approval failed: {type(exc).__name__}."
    if not approved:
        return "Qoder delegation was not approved; nothing was submitted."
    approved_cmd = payload["verify_cmd_ref"]["verify_cmd"] or None

    stop_event = _current_stop_event() or threading.Event()
    if stop_event.is_set():
        return "ABORTED: stop was requested before Qoder delegation started."
    release = None
    try:
        release = qd.begin_task_delegation()
        digest = hashlib.sha256(goal.encode("utf-8")).hexdigest()
        ledger.start_delegation(task_id, str(target.workspace), digest,
                                len(goal), target.base_commit)
        _notify_task_ledger_updated()
        os_module = _os_control_module()
        task_text = _build_qoder_task_prompt(
            task["title"], goal, target.workspace, approved_cmd)
        kill_active = getattr(os_module, "kill_switch_active", None)

        def run(context):
            return qr.run_task(
                task=task_text, workspace=str(target.workspace),
                base_commit=target.base_commit, verify_cmd=approved_cmd,
                cli=target.cli_path, stop_event=context.stop_event,
                kill_active=context.kill_active, on_event=context.report,
                timeout=context.timeout)

        monitor = qm.QoderMonitor(
            ledger, task_id, goal, stop_event, run,
            runtime.report_progress, release_guard=release,
            kill_active=kill_active)
        runtime.register_monitor(monitor)
        monitor.start()
    except Exception as exc:
        if release is not None:
            release()
        try:
            ledger.finish_delegation(
                task_id, "failed",
                "Qoder could not be launched; nothing was submitted.",
                "QODER_SPAWN_FAILED")
        except Exception:
            pass
        _notify_task_ledger_updated()
        detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
        if goal in detail:
            detail = detail.replace(goal, "[goal]")
        return f"ERROR: Qoder delegation failed before launch: {detail[:200]}"
    return (
        f"Delegated task '{task['title']}' to the Qoder CLI in "
        f"{target.workspace}. Monitoring started; the Task Master task "
        "remains active.")
```

`_build_qoder_task_prompt` and `_qoder_approval_payload` become:

```python
def _build_qoder_task_prompt(task_title, goal, workspace, verify_cmd):
    lines = [f"Task: {task_title}", f"Goal: {goal}",
             f"Workspace: {Path(workspace).resolve()}", ""]
    if verify_cmd:
        lines.append(f"Run this to prove the work and report its output: "
                     f"{verify_cmd}")
    lines.append(
        "Work only inside this workspace. Do not commit, push, merge, rebase, "
        "reset, clean, or delete it, and do not read credential files. Run the "
        "relevant tests and report the exact commands and results. Do not "
        "claim completion without evidence. If blocked, stop and report the "
        "blocker.")
    return "\n".join(lines)


def _qoder_approval_payload(task, goal, workspace, previous_unobserved,
                            base_commit, verify_cmd):
    warning = (
        "A previous Qoder session may still be running. Approve only after you "
        "have checked and stopped it."
        if previous_unobserved else
        "Denial or timeout creates no delegation and does not create a workspace.")
    return {
        "request_id": uuid.uuid4().hex,
        "task_title": task["title"],
        "goal": goal,
        "workspace": str(Path(workspace).resolve()),
        "branch": "kestrel-qoder",
        "base_commit": base_commit,
        "verify_cmd": verify_cmd or "",
        "verify_cmd_ref": {"verify_cmd": verify_cmd or ""},
        "policy": (
            "Granted now, for this run only: Qoder runs with your own file "
            "access and will edit files and run commands in this worktree "
            "copy without asking again until it finishes, you press Stop, or "
            "30 minutes pass. There is no interactive permission prompt in "
            "headless mode."),
        "powers": (
            "The delegate may edit files and run commands in "
            f"{Path(workspace).name} without asking again until it finishes, "
            "Stop is pressed, or 30 minutes pass."),
        "monitor_limit": "30 minutes",
        "cancellation": (
            "Stop kills the Qoder process tree through a Windows job object; "
            "if that mechanism is unavailable it falls back to taskkill."),
        "previous_unobserved": previous_unobserved,
        "warning": warning,
        "timeout_seconds": 60,
    }
```

`verify_cmd_ref` is the plan's provisional answer to spec OQ5: `QoderRuntimeBridge.request_approval` shallow-copies the payload, so one mutable inner dict is the only way an edited command can travel back while `resolved = Signal(bool)` stays frozen. Task 8 fills it.

- [ ] **Step 6: Perform the deletion sweep**

Delete, in `agent.py`: the `delegate_to_qoder` function at 5971–5977, both its `qoder_delegate` import lines, and each `delegate_to_qoder` branch listed in Step 4's grep. Keep the `goal` variable at `_execute_tool_impl` if another tool still reads it; otherwise delete it too.

In `prompt_catalog.py` remove the name from the set at line 24, the description entry at line 101, and the keyword tuple at line 170. In `native_tools.py` delete `DELEGATE_TO_QODER` and every use of it. In `autonomous_loop.py:171` change the default to `delegation_tool: str | None = None`. That choice is provisional (spec OQ16): the rulings do not say whether the autonomous loop should now default to `delegate_task`. `None` is used because switching the loop's default tool would change `/autonomous` behaviour, which is out of scope for a deletion sweep. In `goal_verification.py:535` retarget the post-evidence requirement to the surviving delegation tool rather than deleting it, so the safety property is preserved:

```python
            delegated = [index for index, record in enumerate(history)
                         if record.tool == "delegate_task"]
```

This retarget is provisional (spec OQ15): the rulings mandate deleting the tool but say nothing about the verifier branch that keys on its name. Flag it for the controller instead of silently dropping the check.

In `qoder_delegate.py` delete the whole submission, capture, window, and launcher region. The module's docstring becomes:

```python
"""The fixed Qoder worktree and the refusals that guard a headless delegation.

Slice 4 removed every keystroke and pixel from this path: the workspace is
verified, its base commit recorded, and the CLI proven present and logged in.
Completion is decided from a measured diff by qoder_runner, not from a screen.
"""
```

Then grep to prove the sweep is complete:

```bash
grep -rn "delegate_to_qoder" --include=*.py . | grep -v "^./docs/" ; echo "exit=$?"
```
Expected: no output before the `exit=` line.

- [ ] **Step 7: Retarget the tests that exercised deleted APIs**

In `tests/test_qoder_delegate.py`, delete the window/focus/clipboard/keyboard cases and rewrite the remainder around `preflight_workspace`, `default_workspace`, `begin_task_delegation`, and the new `delegate_task` input contract. It shrinks from 28 tests; state the new count in the commit body. In `tests/test_qoder_workspace.py`, delete the IDE-launcher and workspace-window cases. In `tests/test_autonomous_integration.py`, replace `delegate_to_qoder` with `delegate_task` and drop the `prompt`/`goal` aliasing cases. In `tests/test_native_tools.py` delete `test_delegate_to_qoder_advertises_prompt_and_goal`. In `tests/test_goal_verification.py` and `tests/test_autonomous_state.py` retarget the recorded tool name to `delegate_task`.

- [ ] **Step 8: Run the affected suites**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_delegate tests.test_qoder_workspace tests.test_autonomous_integration tests.test_autonomous_state tests.test_goal_verification tests.test_native_tools tests.test_task_tools tests.test_kali_routing tests.test_skills_integration tests.test_prompt_router -v
```
Expected: `OK`. Both 4,100-token guards must be green at this point; if they fail, the manual has already grown and Task 9 is the fix — do not raise the cap.

- [ ] **Step 9: Compile check and whitespace check**

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m py_compile agent.py qoder_delegate.py qoder_monitor.py qoder_runner.py prompt_catalog.py native_tools.py autonomous_loop.py goal_verification.py task_ledger.py && git diff --check
```
Expected: no output from either command.

- [ ] **Step 10: Commit (on controller verification)**

```bash
git add agent.py prompt_catalog.py native_tools.py autonomous_loop.py goal_verification.py qoder_delegate.py tests/test_qoder_delegate.py tests/test_qoder_workspace.py tests/test_autonomous_integration.py tests/test_autonomous_state.py tests/test_goal_verification.py tests/test_native_tools.py tests/test_task_tools.py
git commit -m "$(cat <<'EOF'
feat(qoder): delegate through the CLI and delete the IDE route

delegate_task takes an optional verify_cmd and starts a headless run.
delegate_to_qoder, the clipboard path and the mss rect capture are
removed outright: the capture grabbed a screen region, so Z-order
decided the pixels and once quoted unrelated chat into the ledger.
The verifier's post-evidence branch is retargeted to delegate_task.
EOF
)"
```

---

## Task 8: Approval card — powers line and an editable verify command

**Files:**
- Modify: `agent_gui_qt.py:2407-2504` (`QoderApprovalCard`)
- Modify: `tests/test_gui_task_ledger.py`

**Interfaces:**
- Consumes: the payload from `_qoder_approval_payload` (Task 7), including `base_commit`, `verify_cmd`, `verify_cmd_ref`, `powers`, and the concrete `policy`.
- Produces:
  - `QoderApprovalCard.resolved = Signal(bool)` — **unchanged**
  - `QoderApprovalCard.verify_edit` — a `QLineEdit`
  - `QoderApprovalCard.verify_command() -> str` — the current field text, stripped, truncated to `task_ledger.MAX_VERIFY_CMD_CHARS`
  - `QoderApprovalCard.text()` — unchanged contract (all label text joined), so existing assertions keep working
  - the card writes the edited command into `payload["verify_cmd_ref"]["verify_cmd"]` on every edit and on `resolve`

No new window, page, splitter, or layout change: two rows are added inside the existing column, and the existing `zero_layout(QVBoxLayout(self))` stays.

- [ ] **Step 1: Write the failing test**

```python
class QoderApprovalCardHeadlessTests(unittest.TestCase):
    payload = {
        "request_id": "one", "task_title": "Fix parser", "goal": "tests pass",
        "workspace": "C:/Users/USER/AgentBot-qoder-workspace",
        "branch": "kestrel-qoder", "base_commit": "340ff99",
        "verify_cmd": "python -m unittest tests.test_parser",
        "verify_cmd_ref": {"verify_cmd": "python -m unittest tests.test_parser"},
        "policy": "Granted now, for this run only.",
        "powers": "The delegate may edit files and run commands in "
                  "AgentBot-qoder-workspace without asking again until it "
                  "finishes, Stop is pressed, or 30 minutes pass.",
        "monitor_limit": "30 minutes",
        "cancellation": "Stop kills the Qoder process tree.",
        "warning": "Denial executes nothing.", "timeout_seconds": 60,
    }

    def card(self, **overrides):
        return g.QoderApprovalCard(dict(self.payload, **overrides))

    def test_shows_the_exact_task_and_base_commit(self):
        card = self.card()
        self.assertIn("Fix parser", card.text())
        self.assertIn("340ff99", card.text())
        self.assertIn("kestrel-qoder", card.text())

    def test_powers_line_is blunt_and_unchanged_by_a_denial(self):
        card = self.card()
        self.assertIn("without asking again", card.text())
        self.assertIn("30 minutes", card.text())

    def test_no_ide_or_screenshot_language_survives(self):
        text = self.card().text().casefold()
        for banned in ("ctrl+l", "ctrl+v", "screenshot", "permission prompt",
                       "own permission"):
            self.assertNotIn(banned, text)

    def test_verify_command_is_editable_and_travels_back(self):
        card = self.card()
        self.assertIsInstance(card.verify_edit, g.QLineEdit)
        self.assertEqual(card.verify_command(),
                         "python -m unittest tests.test_parser")
        card.verify_edit.setText("python -m compileall .")
        self.app.processEvents()
        self.assertEqual(card.verify_cmd_ref["verify_cmd"],
                         "python -m compileall .")

    def test_an_emptied_verify_command_travels_as_empty(self):
        card = self.card()
        card.verify_edit.setText("   ")
        self.assertEqual(card.verify_command(), "")
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], "")

    def test_the_edit_is_bounded(self):
        card = self.card()
        card.verify_edit.setMaxLength(task_ledger.MAX_VERIFY_CMD_CHARS)
        card.verify_edit.setText("z" * 900)
        self.assertLessEqual(len(card.verify_command()),
                             task_ledger.MAX_VERIFY_CMD_CHARS)

    def test_resolved_signal_stays_boolean_only(self):
        card = self.card(request_id="two")
        seen = []
        card.resolved.connect(seen.append)
        card.approve_btn.click()
        self.assertEqual(seen, [True])

    def test_resolve_still_writes_the_current_command(self):
        card = self.card(request_id="three")
        card.verify_edit.setText("make check")
        resolved = []
        card.resolved.connect(resolved.append)
        card.resolve(True)
        self.assertEqual(resolved, [True])
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], "make check")

    def test_timeout_still_denies(self):
        card = self.card(request_id="four", timeout_seconds=0.01)
        seen = []
        card.resolved.connect(seen.append)
        deadline = time.monotonic() + 1
        while not seen and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertEqual(seen, [False])
```

Retarget the existing `test_qoder_approval_card_approve_deny_and_timeout` to use this payload, and keep its assertion that the window removes the card and resolves the bridge.

- [ ] **Step 2: Run the test to verify it fails**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_task_ledger -v
```
Expected: `AttributeError: 'QoderApprovalCard' object has no attribute 'verify_edit'` for the edit cases, and for the base-commit case `AssertionError: '340ff99' not found in ...`.

- [ ] **Step 3: Write the minimal implementation**

Inside `QoderApprovalCard.__init__`, store the payload reference first, before the labels are built:

```python
        self.payload = payload
        self.verify_cmd_ref = payload.get("verify_cmd_ref")
        if not isinstance(self.verify_cmd_ref, dict):
            self.verify_cmd_ref = {"verify_cmd": ""}
```

Extend the label tuple so the base commit and the powers line appear, and drop the rows that described the IDE route:

```python
        for text in (
            f"Task: {payload.get('task_title', '')}",
            f"Goal: {payload.get('goal', '')}",
            f"Workspace: {payload.get('workspace', '')} "
            f"(branch {payload.get('branch', '')}) "
            f"base {payload.get('base_commit', 'unknown')}",
            str(payload.get("policy", "")),
            str(payload.get("powers", "")),
            f"Monitoring limit: {payload.get('monitor_limit', '30 minutes')}",
            str(payload.get("cancellation", "")),
            str(payload.get("warning", "")),
        ):
```

Add the editable row immediately after that loop, using the same label styling the card already defines:

```python
        verify_label = QLabel("Verify command (editable — Kestrel only proposes it):")
        verify_label.setWordWrap(True)
        verify_label.setStyleSheet(
            f"color: {COLOR_TEXT_MID}; font-family: '{FONT_MONO}'; font-size: 10px;")
        col.addWidget(verify_label)
        self.verify_edit = QLineEdit(str(payload.get("verify_cmd", "")))
        self.verify_edit.setMaxLength(task_ledger.MAX_VERIFY_CMD_CHARS)
        self.verify_edit.setStyleSheet(
            f"background: {COLOR_INPUT_BG}; color: {COLOR_TEXT_USER};"
            f" border: 1px solid {COLOR_ACCENT}; border-radius: 4px;"
            f" font-family: '{FONT_MONO}'; font-size: 10px;")
        self.verify_edit.textChanged.connect(self._sync_verify_cmd)
        col.addWidget(self.verify_edit)
```

Add the two methods, and the write-on-resolve step:

```python
    def verify_command(self):
        return self.verify_edit.text().strip()[:task_ledger.MAX_VERIFY_CMD_CHARS]

    def _sync_verify_cmd(self, _text=None):
        self.verify_cmd_ref["verify_cmd"] = self.verify_command()
```

In `resolve`, before `self.resolved.emit(bool(approved))`:

```python
        self._sync_verify_cmd()
```

Confirm `QLineEdit` and `task_ledger` are importable in this module; both are already imported at module scope — verify with `grep -n "QLineEdit\|^import task_ledger" agent_gui_qt.py` and add whichever import the grep does not find.

- [ ] **Step 4: Run the tests to verify they pass**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_gui_task_ledger tests.test_gui_stop tests.test_gui_single_screen -v
```
Expected: `OK`. `test_gui_single_screen` proves the "one main screen, no new window" constraint still holds after two rows were added.

- [ ] **Step 5: Commit (on controller verification)**

```bash
git add agent_gui_qt.py tests/test_gui_task_ledger.py
git commit -m "$(cat <<'EOF'
feat(gui): the approval card states the granted powers

Headless -p has no interactive approval channel, so this card is the
only veto: it names the powers instead of asking a question, shows the
base commit the diff will be measured against, and lets the human
rewrite the verify command Kestrel proposed.
EOF
)"
```

---

## Task 9: Manual rewrite with a measured no-growth assertion

**Files:**
- Modify: `skills/core_tools/SKILL.md:707-728`
- Delete: `skills/qoder_delegate/SKILL.md`
- Modify: `tests/test_skills_integration.py`

**Interfaces:**
- Consumes: `agent.load_skill_tool("core_tools")`, `skill_manager` discovery.
- Produces: no new Python API. The deliverable is text plus one guard.

The rulings counted only the `skills/core_tools/SKILL.md` block. A second manual, `skills/qoder_delegate/SKILL.md` (2,990 bytes), also instructs the model to call `delegate_to_qoder` with `Ctrl+L`/`Ctrl+V` and to screenshot the result. Leaving it would recreate the exact class of defect R4 exists to remove — a manual that points at a tool that no longer exists — so it is deleted here. Flagged as finding F2 in the docs report; a reviewer may reject this single step without rejecting the rest of the task.

- [ ] **Step 1: Write the failing guard**

```python
MANUAL_BASELINE_CHARS = 40_865   # measured 2026-12-02, skills/core_tools/SKILL.md


class ManualNoGrowthTests(unittest.TestCase):
    def test_core_tools_manual_does_not_grow(self):
        text = (Path(root) / "skills" / "core_tools" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertLessEqual(
            len(text), MANUAL_BASELINE_CHARS,
            f"manual is {len(text)} chars; baseline {MANUAL_BASELINE_CHARS}")

    def test_deleted_tool_is_not_advertised(self):
        manual = agent.load_skill_tool("core_tools")
        self.assertNotIn("delegate_to_qoder", manual)
        self.assertNotIn("Ctrl+L", manual)
        self.assertNotIn("take a screenshot of Qoder", manual)

    def test_headless_contract_is_documented(self):
        manual = agent.load_skill_tool("core_tools")
        self.assertIn("delegate_task", manual)
        self.assertIn("verify_cmd", manual)
        self.assertIn("bypass_permissions", manual)

    def test_the_second_qoder_manual_is_gone(self):
        self.assertFalse((Path(root) / "skills" / "qoder_delegate").exists())
```

`root` is `Path(__file__).parent.parent`. Import `InputValidationError` from `tool_registry` in the Task 7 test module (`from tool_registry import InputValidationError`, `tool_registry.py:126`); it is not currently imported there.

- [ ] **Step 2: Run the test to verify it fails**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_skills_integration -v
```
Expected: `test_deleted_tool_is_not_advertised` and `test_the_second_qoder_manual_is_gone` fail (the old text and the `skills/qoder_delegate/` directory are still present), and `test_headless_contract_is_documented` fails on `verify_cmd`. `test_core_tools_manual_does_not_grow` passes now and must still pass after Step 3 — that is the point of measuring it.

- [ ] **Step 3: Rewrite the block**

Replace lines 707–728 (`QODER DELEGATION` through the end of `TASK MASTER QODER DELEGATION`) with one block that is shorter than what it replaces:

```text
  QODER DELEGATION
  delegate_task(task_title, goal, verify_cmd?) — run the active persistent
    task headless in the AgentBot-qoder-workspace worktree via qodercli after
    one inline approval. JSON:
    {"tool":"delegate_task","input":{"task_title":"Fix parser",
    "goal":"parser tests pass","verify_cmd":"python -m unittest tests.test_parser"}}.
    The run gets --permission-mode bypass_permissions: there is no interactive
    prompt headless, so the approval card is your only veto and you can rewrite
    the verify command there. Completion is measured, not claimed: a diff
    against the recorded base commit plus that command's exit code. A run that
    reports success and changes nothing is failed. Stop kills the process tree.
    One submission per approval, never retried. A successful return means the
    run started, not that the Task Master task is done; list_tasks shows the
    bounded status. Do not try to write the code yourself for a build request.
```

Delete `skills/qoder_delegate/SKILL.md` and, if `skill_manager` caches it, nothing else needs changing: discovery is filesystem-driven.

Measure the result:

```bash
"C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -c "import io,sys;print(len(io.open('skills/core_tools/SKILL.md',encoding='utf-8').read()))"
```
Expected: a number strictly below `40865`. The old block is 22 lines of prose replaced by 15, and R8 states the deletion costs more than the addition.

- [ ] **Step 4: Run the guards to verify they pass**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_skills_integration tests.test_kali_routing tests.test_prompt_router -v
```
Expected: `OK`, including both `assertLess(len(prompt) / 4, 4100)` guards. If either trips, the manual grew: shrink the new wording rather than editing the ceiling or trimming an unrelated rule.

- [ ] **Step 5: Commit (on controller verification)**

```bash
git add skills/core_tools/SKILL.md tests/test_skills_integration.py
git rm skills/qoder_delegate/SKILL.md
git commit -m "$(cat <<'EOF'
docs(skill): rewrite the Qoder manual for the headless run

The delegation block now documents verify_cmd, bypass_permissions and
measured completion, and the separate qoder_delegate manual that
described Ctrl+L and screenshotting the result is deleted. A guard
pins the manual at 40,865 chars so the loaded text cannot grow.
EOF
)"
```

---

## Task 10: End-to-end integration and the one live smoke

**Files:**
- Modify: `tests/test_qoder_delegation_integration.py`
- Create: `tests/fixtures/qoder_stream_run_b.jsonl`

**Interfaces:**
- Consumes: every prior task — `agent.delegate_task`, `preflight_delegation`/`DelegationTarget`, the new `QoderMonitor(ledger, task_id, goal, stop_event, run, progress, release_guard, kill_active=)`, `TaskLedger` v3, `QoderApprovalCard.verify_cmd_ref`.
- Produces: no new production API. The deliverable is proof that the chain records an evidence-based verdict and a checklist the controller runs once.

- [ ] **Step 1: Retarget the integration fixtures**

`tests/test_qoder_delegation_integration.py` has 10 tests, all built on a fake window, a fake clipboard, a fake keyboard, and a capture closure. Replace those fixtures with a single injected `run_task`. Keep every case's intent — the guard, the cancellation reason codes, the post-approval aborts — and drop the three that only asserted capture/analyze plumbing (`test_monitor_receives_the_os_module_kill_switch_probe` keeps its intent but asserts the probe is handed to the runner, not to a capture closure; `test_capture_closure_passes_the_os_module` is deleted with the closure).

```python
"""Headless delegation, end to end, with no window and no subprocess."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import qoder_delegate as qd
import qoder_monitor as qm
import qoder_runner as qr
import task_ledger


FIXTURES = Path(__file__).parent / "fixtures"


class FakeOS:
    def ensure_kill_switch(self):
        return None

    def kill_switch_active(self):
        return False


@contextlib.contextmanager
def multiple(contexts):
    with contextlib.ExitStack() as stack:
        for context in contexts:
            stack.enter_context(context)
        yield


def target(workspace="C:/Users/USER/AgentBot-qoder-workspace"):
    return qd.DelegationTarget(workspace=Path(workspace),
                               base_commit="340ff99", cli_path="C:/cli.exe")


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        task = self.ledger.add_task("Fix parser")
        self.task_id = task["id"]
        self.ledger.activate_task(task["id"])
        self.progress = []
        self.monitor = None

    def wait_for_monitor(self, registered_only=False, limit=5.0):
        """The registered monitor is a real daemon thread; join it bounded."""
        deadline = time.monotonic() + limit
        while self.monitor is None and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIsNotNone(self.monitor, "no monitor was registered")
        if registered_only:
            return
        while self.monitor.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)

    def patch(self, *, approved=True, outcome=None):
        """Patch the four outside boundaries; the control flow stays real."""
        ledger = task_ledger.TaskLedger(self.path)
        runtime = mock.Mock()
        runtime.report_progress.side_effect = self.progress.append
        runtime.register_monitor.side_effect = lambda monitor: setattr(
            self, "monitor", monitor)
        runtime.request_approval.side_effect = (
            lambda payload, timeout: payload["verify_cmd_ref"].update(
                {"verify_cmd": payload["verify_cmd"]}) or approved)
        self.outcome = outcome or qr.RunOutcome(
            subtype="success", is_error=False, num_turns=6,
            session_id="8f2c", changed_files=("parser.py",),
            diff_stat=" parser.py | 4 ++++", verify_exit=0, exit_code=0,
            status="completed")
        self.run_task = mock.Mock(return_value=self.outcome)
        return (
            mock.patch.object(agent, "_current_task_ledger", return_value=ledger),
            mock.patch.object(agent, "_current_qoder_runtime", return_value=runtime),
            mock.patch.object(agent, "_current_stop_event",
                              return_value=threading.Event()),
            mock.patch.object(agent, "_os_control_module",
                              return_value=FakeOS()),
            mock.patch.object(qd, "preflight_delegation", return_value=target()),
            mock.patch.object(qr, "run_task", self.run_task),
            mock.patch.object(agent, "_notify_task_ledger_updated"),
        )
```

`mock.patch.object(agent, "_current_task_ledger")` in Step 1's dispatch test returns a `MagicMock` whose `return_value` is set to `None`, which is what that handler checks first.

- [ ] **Step 2: Write the failing integration cases**

```python
    def test_delegate_through_run_to_completed_without_task_completion(self):
        with multiple(self.patch()):
            result = agent.delegate_task(
                {"task_title": "Fix parser", "goal": "parser tests pass",
                 "verify_cmd": "python -m unittest tests.test_parser"})
        self.assertIn("Delegated task", result)
        monitor = self.wait_for_monitor()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["verify_exit"], 0)
        self.assertEqual(record["base_commit"], "340ff99")
        self.assertEqual(record["session_id"], "8f2c")
        task = self.ledger.list_tasks()[0]
        self.assertEqual(task["status"], "active")   # never auto-completed

    def test_run_b_shape_fails_even_though_the_payload_succeeded(self):
        self.outcome = qr.RunOutcome(
            subtype="success", is_error=False, num_turns=6, exit_code=0,
            changed_files=(), status="failed")
        with multiple(self.patch()):
            agent.delegate_task({"task_title": "Fix parser", "goal": "g"})
        self.wait_for_monitor()
        self.assertEqual(self.ledger.get_delegation(
            self.task_id)["status"], "failed")
        self.assertEqual(self.ledger.get_delegation(
            self.task_id)["error"], "NOTHING_CHANGED")

    def test_denial_creates_no_record_and_no_workspace(self):
        with multiple(self.patch(approved=False)):
            result = agent.delegate_task(
                {"task_title": "Fix parser", "goal": "g"})
        self.assertEqual(
            result, "Qoder delegation was not approved; nothing was submitted.")
        self.assertEqual(self.ledger.list_delegations(), {})

    def test_an_edited_verify_command_is_the_one_that_runs(self):
        patches = self.patch()
        with multiple(patches):
            agent.delegate_task({"task_title": "Fix parser", "goal": "g",
                                 "verify_cmd": "python -m unittest"})
        self.wait_for_monitor()
        called = self.run_task.call_args.kwargs
        self.assertEqual(called["verify_cmd"], "python -m unittest")

    def test_spawn_failure_is_failed_and_releases_the_guard(self):
        with multiple(self.patch()), mock.patch.object(
                qr, "run_task",
                side_effect=qr.RunnerError(qr.SPAWN_FAILED + ": gone")):
            agent.delegate_task({"task_title": "Fix parser", "goal": "g"})
        self.wait_for_monitor()
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "failed")
        self.assertFalse(qd._task_delegation_is_active())

    def test_stop_kills_and_records_cancelled(self):
        stop = threading.Event()
        def fake_run(**kwargs):
            kwargs["stop_event"].set()
            return qr.RunOutcome(exit_code=None, status="cancelled")
        with multiple(self.patch()), mock.patch.object(
                qr, "run_task", side_effect=fake_run):
            agent.delegate_task({"task_title": "Fix parser", "goal": "g"})
        self.wait_for_monitor()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")

    def test_a_second_delegation_is_refused_while_one_is_active(self):
        with multiple(self.patch()):
            agent.delegate_task({"task_title": "Fix parser", "goal": "g"})
            self.wait_for_monitor(registered_only=True)
            second = agent.delegate_task({"task_title": "Fix parser",
                                          "goal": "g"})
        self.assertIn("already active", second)

    def test_the_runner_receives_the_base_commit_and_the_scrubbed_boundary(self):
        with multiple(self.patch()):
            agent.delegate_task({"task_title": "Fix parser", "goal": "g"})
        self.wait_for_monitor()
        kwargs = self.run_task.call_args.kwargs
        self.assertEqual(kwargs["base_commit"], "340ff99")
        self.assertEqual(kwargs["timeout"], qm.MAX_DURATION_SECONDS)
        for forbidden in ("capture", "analyze", "window", "clipboard"):
            self.assertNotIn(forbidden, kwargs)

    def test_goal_text_never_reaches_the_ledger_or_the_progress(self):
        goal = "rename the module to zebra-cases"
        with multiple(self.patch()):
            agent.delegate_task({"task_title": "Fix parser", "goal": goal})
        self.wait_for_monitor()
        self.assertNotIn("zebra-cases", self.path.read_text(encoding="utf-8"))
        self.assertNotIn("zebra-cases", "\n".join(self.progress))
```

`FakeOS`, `multiple`, and `target` are defined in Step 1's module block; add `import contextlib` and `import time` to the imports. `self.monitor` is captured by `runtime.register_monitor`'s side effect, so the monitor is a real daemon thread and `wait_for_monitor` joins it with a bounded poll rather than a fixed sleep.

- [ ] **Step 3: Run the test to verify it fails**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_delegation_integration -v
```
Expected: failures of the form `AttributeError: <module 'qoder_delegate'> does not have the attribute 'preflight_delegation'` before Task 5 lands in the same branch, and `TypeError: QoderMonitor.__init__() got an unexpected keyword argument 'run'` before Task 6 lands. After Tasks 1–9, expect only the assertion bodies to fail.

- [ ] **Step 4: Run the whole integration suite to verify it passes**

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.test_qoder_delegation_integration tests.test_qoder_runner tests.test_task_ledger_delegations tests.test_qoder_monitor tests.test_qoder_preflight tests.test_qoder_delegate tests.test_qoder_workspace tests.test_gui_task_ledger tests.test_gui_stop tests.test_task_ledger tests.test_gui_task -v
```
Expected: `OK`. Then the full sweep, one at a time (never two sweeps at once):

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest discover -s tests -t tests -p "test_*.py"
```
Expected: `OK` with the recorded intentional delta from 1753 explained by the deleted capture/vision/window cases.

- [ ] **Step 5: Record the run-b fixture**

Create `tests/fixtures/qoder_stream_run_b.jsonl` — the measured shape of the run that reported success and changed nothing, and the input to `test_run_b_shape_fails_even_though_the_payload_succeeded`:

```text
{"type":"system","subtype":"init","protocol_version":"1.5.0","cwd":"C:\\Users\\USER\\AgentBot-qoder-workspace","tools":["Read","Write","Edit","Bash"],"apiKeySource":"login"}
{"type":"assistant","message":{"content":[{"type":"text","text":"Working around the shell."}]}}
{"type":"result","subtype":"success","is_error":false,"num_turns":6,"duration_ms":87000,"duration_api_ms":86000,"result":"Done.","session_id":"run-b","permission_denials":[],"modelUsage":{},"stop_reason":"end_turn","total_cost_usd":0,"total_credits":0,"usage":{},"fast_mode_state":"off","uuid":"u-b"}
```

Assert against it rather than restating the values in the test:

```python
    def test_run_b_fixture_records_the_measured_facts(self):
        raw = (FIXTURES / "qoder_stream_run_b.jsonl").read_text(
            encoding="utf-8").splitlines()
        outcome = qr.interpret_stream(raw)
        self.assertEqual((outcome.subtype, outcome.is_error,
                          outcome.num_turns), ("success", False, 6))
        self.assertEqual(outcome.changed_files, ())
        self.assertIsNone(outcome.status)
```

- [ ] **Step 6: Live smoke — one submission, announced first, controller-gated**

Do not run this step until every automated step above is green and the controller has verified the diff. It spends real Qoder credits. **Exactly one submission for the whole slice.** R10's authorisation is to prove the slice can launch Qoder, monitor a run, and parse a real diff.

Checklist, in order, with the observation written down before the next line:

- [ ] Announce immediately before submitting: one live run, real credits, no retry.
- [ ] Preflight, read-only. Confirm the CLI resolves and reports the measured version:
  ```bash
  "$USERPROFILE/.qoder/bin/qodercli/qodercli.exe" --version
  ```
  Expected: `1.1.103`. Never print the scrubbed environment or any credential file.
- [ ] Confirm the live workspace is clean and on branch `kestrel-qoder`, and record its HEAD:
  ```bash
  git -C "C:/Users/USER/AgentBot-qoder-workspace" status --porcelain
  git -C "C:/Users/USER/AgentBot-qoder-workspace" rev-parse --short HEAD
  ```
  Expected: empty status, and the sha that will become `base_commit`. If the worktree is dirty, stop: R5(a) must refuse, and this slice never cleans a user workspace.
- [ ] Start Kestrel with the store isolation guards in place, add and activate one small real task in the Task Master, and call `delegate_task` with a **trivial, self-verifying** goal and a verify command that only reads — for example `python -m compileall <one file>`. Approve the card, and confirm the card's three R6 facts on screen before clicking: the exact task text, the base commit, and the blunt powers line naming 30 minutes.
- [ ] Type a different verify command into the card's field before approving, and confirm the runner was called with the typed string, not the proposed one.
- [ ] Watch the activity lines: they must be prefixed `Qoder: ` and arrive within about a second of the runner noticing a stop, not on a 30-second cadence.
- [ ] Press Stop mid-run on the **second** phase only if the first phase has already produced a verdict; otherwise let the run finish. If you stop it, confirm the ledger says `cancelled` and the observation says the tree was killed — and then verify with Task Manager or
  ```bash
  tasklist | grep -i qodercli
  ```
  that no `qodercli.exe` survives. This is the one claim R7 makes that no unit test can fully prove.
- [ ] On completion, assert on **real diff output**, never on `subtype`:
  ```bash
  git -C "C:/Users/USER/AgentBot-qoder-workspace" diff --stat 340ff99
  git -C "C:/Users/USER/AgentBot-qoder-workspace" status --porcelain
  ```
  Expected: the `changed_files` and `diff_stat` in `task_ledger.json` match this output line for line. A `completed` status with empty Git output is a slice defect, not a pass.
- [ ] Read back the ledger record's keys only (metadata, not contents):
  ```bash
  "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -c "import json,os;d=json.load(open(os.path.expandvars(r'%LOCALAPPDATA%/Kestrel/AgentMemory/task_ledger.json'),encoding='utf-8'));print(d['version'],[sorted(k) for k in d['delegations'].values()])"
  ```
  Expected: `3` and a key list containing `session_id`, `exit_code`, `num_turns`, `verify_exit`, `base_commit`. This prints key names only — never goal text, never a value from another store.
- [ ] Confirm the ledger contains no secret-shaped string and no goal text.
- [ ] Leave the worktree dirty on purpose, ask for a second delegation, and confirm the refusal lists the paths.
- [ ] Do not merge, commit, push, reset, or clean the worktree as part of the smoke. Report the diff to the user for review.

If the live run fails to launch, that is a finding, not a licence to resubmit (R9). Report the measured error text and stop.

- [ ] **Step 7: Commit (on controller verification of the live evidence)**

```bash
git add tests/test_qoder_delegation_integration.py tests/fixtures/
git commit -m "$(cat <<'EOF'
test(qoder): prove the headless chain end to end with one live run

Integration now injects run_task instead of a window, and the recorded
run-b fixture pins the payload-succeeded-work-absent case. The live
smoke asserts the ledger verdict against real git diff output and that
no qodercli.exe survives a Stop.
EOF
)"
```

---

## Verification

Run from the repository root with the pyenv interpreter and offscreen Qt. Never two sweeps at once.

```bash
QT_QPA_PLATFORM=offscreen "C:/Users/USER/.pyenv/pyenv-win/versions/3.11.9/python.exe" -m unittest tests.<module>
```

Baseline before any change (rulings.md): **11 suites / 245 tests OK**.

| Suite | Baseline |
|---|---|
| `tests/test_task_ledger.py` | 21 |
| `tests/test_task_ledger_delegations.py` | 9 |
| `tests/test_qoder_delegate.py` | 28 |
| `tests/test_qoder_monitor.py` | 33 |
| `tests/test_qoder_workspace.py` | 33 |
| `tests/test_qoder_delegation_integration.py` | 10 |
| `tests/test_gui_task_ledger.py` | 22 |
| `tests/test_browser_integration.py` | 8 |
| `tests/test_skills_integration.py` | 27 |
| `tests/test_kali_routing.py` | 18 |
| `tests/test_prompt_router.py` | 36 |
| **Total** | **245** |

Gates the controller applies before authorizing a commit:

1. The eleven suites above sum to **at least 245** and every one reports `OK`. Net-negative counts are only acceptable when the commit body names the deleted cases and the reason (spec OQ8 is unresolved: the rulings do not say whether R4's deletions are netted against the total or per-suite).
2. New suites report their own counts: `tests/test_qoder_runner.py` (Tasks 2–4), `tests/test_qoder_preflight.py` (Task 5), plus the added classes in `test_task_ledger_delegations` and `test_skills_integration`.
3. The four suites outside the baseline that reference `delegate_to_qoder` — `test_autonomous_integration`, `test_autonomous_state`, `test_goal_verification`, `test_native_tools` — pass after Task 7's sweep, and so do `test_gui_stop` and `test_task_tools`, which construct a `QoderMonitor`.
4. Both hardcoded budget guards stay green: `assertLess(len(prompt) / 4, 4100)` at `tests/test_kali_routing.py:86` and `tests/test_skills_integration.py:186`. The manual-length guard reports a number strictly under `40_865`.
5. Full sweep: `python -m unittest discover -s tests -t tests -p "test_*.py"` reports `OK`.
6. `py_compile` and `git diff --check` are clean across `agent.py`, `agent_gui_qt.py`, `qoder_runner.py`, `qoder_delegate.py`, `qoder_monitor.py`, `task_ledger.py`, `prompt_catalog.py`, `native_tools.py`, `autonomous_loop.py`, `goal_verification.py`.
7. `git status --porcelain` shows no file under `%LOCALAPPDATA%\Kestrel\AgentMemory`, no `.env`, and no change inside `AgentBot-qoder-workspace` from a test.
8. Nothing is committed without the controller's verification, and nothing is pushed.

Live smoke gate (Task 10 Step 6): **one** submission, announced immediately before it, proving three things in this order — the CLI launches in a scrubbed environment, the monitor publishes progress on the ~1-second cadence and kills the tree on Stop, and a real `git diff` output matches the ledger's `changed_files` and `diff_stat`. Success is asserted against that diff and the verify command's exit code, never against `subtype == "success"`.

**No commit is authorized until the live smoke test proves it can launch Qoder, monitor a run, and parse a real diff.**

