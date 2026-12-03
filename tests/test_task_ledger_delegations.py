"""Schema v3 delegation persistence and recovery tests."""
import copy
import datetime
import hashlib
import json
import sys
import tempfile
import threading
import unittest
import uuid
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
        self.assertEqual(self.payload()["version"], 3)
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


class SchemaV3Tests(unittest.TestCase):
    NEW_KEYS = ("session_id", "exit_code", "num_turns", "verify_exit",
                "base_commit", "verify_cmd")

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

    def v3_payload(self):
        payload = self.v2_payload()
        payload["version"] = 3
        payload["delegations"]["legacy"].update({
            "session_id": "8f2c1d4e",
            "exit_code": 0,
            "num_turns": 6,
            "verify_exit": 0,
            "base_commit": "340ff99",
            "verify_cmd": "python -m unittest tests.test_widget",
        })
        return payload

    def test_schema_version_is_three(self):
        self.assertEqual(task_ledger.SCHEMA_VERSION, 3)
        self.assertEqual(
            task_ledger.SUPPORTED_SCHEMA_VERSIONS,
            frozenset({1, 2, 3}))
        self.assertIn(task_ledger.SCHEMA_VERSION,
                      task_ledger.SUPPORTED_SCHEMA_VERSIONS)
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

    def test_start_delegation_records_the_approved_verify_cmd(self):
        # Ruling AM: the command is fixed at approval time and cannot change
        # mid-run, so it belongs on the start leg. A record that reads
        # verify_exit 0 with a null command is not evidence a human approved
        # a check.
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        cmd = "python -m unittest x"
        record = ledger.start_delegation(
            task["id"], "C:/Users/USER/AgentBot-qoder-workspace",
            self.digest, len(self.goal), "340ff99", cmd)
        self.assertEqual(record["verify_cmd"], cmd)
        self.assertEqual(record["base_commit"], "340ff99")
        self.assertEqual(set(record), set(task_ledger.DELEGATION_KEYS))
        reloaded = task_ledger.TaskLedger(self.path)
        self.assertEqual(reloaded.get_delegation(task["id"])["verify_cmd"], cmd)
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["delegations"][task["id"]]["verify_cmd"], cmd)

    def test_start_delegation_without_a_verify_cmd_still_lands_null(self):
        # The new parameter is optional: omitting it must not become a required
        # argument and must not degrade to the empty string, which the reader
        # would refuse as "non-empty text or null" on the finish side.
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        record = ledger.start_delegation(
            task["id"], "C:/workspace", self.digest, len(self.goal), "340ff99")
        self.assertIsNone(record["verify_cmd"])
        self.assertEqual(task_ledger.TaskLedger(
            self.path).get_delegation(task["id"])["verify_cmd"], None)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        other = task_ledger.TaskLedger(Path(temporary.name) / "task_ledger.json")
        explicit = other.add_task("Explicit null")
        other.activate_task(explicit["id"])
        self.assertIsNone(other.start_delegation(
            explicit["id"], "C:/workspace", self.digest, len(self.goal),
            None, None)["verify_cmd"])

    def test_start_delegation_validates_verify_cmd_with_the_existing_rule(self):
        # No new rule: start reuses _run_fact_problems, which already caps the
        # command at MAX_VERIFY_CMD_CHARS stripped characters and rejects NUL.
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        original = self.path.read_bytes()
        for bad in ("p" * (task_ledger.MAX_VERIFY_CMD_CHARS + 1),
                    "python -m unittest\x00 tests.test_widget"):
            with self.subTest(verify_cmd=repr(bad[:24])):
                with self.assertRaisesRegex(ValueError, "with no NUL"):
                    ledger.start_delegation(
                        task["id"], "C:/workspace", self.digest,
                        len(self.goal), "340ff99", bad)
                self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(ledger.list_delegations(), {})
        record = ledger.start_delegation(
            task["id"], "C:/workspace", self.digest, len(self.goal), "340ff99",
            "p" * task_ledger.MAX_VERIFY_CMD_CHARS)
        self.assertEqual(
            len(record["verify_cmd"]), task_ledger.MAX_VERIFY_CMD_CHARS)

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
        corruptions = [
            ("exit_code", "0", "must be an integer or null"),
            ("num_turns", "6", "must be an integer or null"),
            ("verify_exit", 1.5, "must be an integer or null"),
            ("exit_code", True, "must be an integer or null"),
            ("verify_exit", False, "must be an integer or null"),
            ("session_id", "", "must be non-empty text or null"),
            ("session_id", "   ", "must be non-empty text or null"),
            ("session_id", 123, "must be non-empty text or null"),
            ("base_commit", "", "must be a single non-empty token or null"),
            ("base_commit", "   ", "must be a single non-empty token or null"),
        ]
        for key, value, reason in corruptions:
            with self.subTest(key=key, value=value):
                payload = self.v3_payload()
                self.assertEqual(
                    set(payload["delegations"]["legacy"]),
                    set(task_ledger.DELEGATION_KEYS))
                payload["delegations"]["legacy"][key] = value
                with self.assertRaisesRegex(task_ledger.TaskLedgerError,
                                            reason):
                    task_ledger.TaskLedger._validate(payload)

    def delegated(self, path=None):
        ledger = task_ledger.TaskLedger(path or self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        ledger.start_delegation(
            task["id"], "C:/workspace", self.digest, len(self.goal),
            "340ff99")
        return ledger, task["id"]

    def test_finish_delegation_rejects_bad_run_facts_before_writing(self):
        rejections = [
            ("session_id", ""),
            ("session_id", "   "),
            ("session_id", 123),
            ("exit_code", "0"),
            ("exit_code", True),
            ("num_turns", "6"),
            ("num_turns", True),
            ("verify_exit", 1.5),
            ("verify_exit", False),
        ]
        for key, value in rejections:
            with self.subTest(key=key, value=value):
                temporary = tempfile.TemporaryDirectory()
                self.addCleanup(temporary.cleanup)
                path = Path(temporary.name) / "task_ledger.json"
                ledger, task_id = self.delegated(path)
                original = path.read_bytes()
                with self.assertRaises(ValueError):
                    ledger.finish_delegation(
                        task_id, "completed", "3 files changed.",
                        **{key: value})
                self.assertEqual(path.read_bytes(), original)
                record = ledger.get_delegation(task_id)
                self.assertEqual(record["status"], "starting")
                self.assertIsNone(record[key])
                self.assertEqual(task_ledger.TaskLedger(
                    path).get_delegation(task_id)["status"], "starting")

    def test_finish_delegation_accepts_null_and_valid_run_facts(self):
        ledger, task_id = self.delegated()
        record = ledger.finish_delegation(task_id, "completed", "Done.")
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["base_commit"], "340ff99")
        for key in ("session_id", "exit_code", "num_turns", "verify_exit"):
            self.assertIsNone(record[key])
        ledger, task_id = self.delegated()
        record = ledger.finish_delegation(
            task_id, "failed", "Parser crashed.", error="EXIT_NONZERO",
            session_id="8f2c", exit_code=2, num_turns=0, verify_exit=None)
        self.assertEqual(record["session_id"], "8f2c")
        self.assertEqual(record["exit_code"], 2)
        self.assertEqual(record["num_turns"], 0)
        self.assertIsNone(record["verify_exit"])
        self.assertEqual(task_ledger.TaskLedger(
            self.path).get_delegation(task_id)["exit_code"], 2)

    def test_a_second_finish_cannot_rewrite_the_run_facts(self):
        ledger, task_id = self.delegated()
        ledger.finish_delegation(
            task_id, "completed", "Done.", session_id="8f2c",
            exit_code=1, num_turns=6, verify_exit=0)
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "no active delegation"):
            ledger.finish_delegation(
                task_id, "failed", "Replayed.", session_id="ffff",
                exit_code=9, num_turns=9, verify_exit=9)
        self.assertEqual(self.path.read_bytes(), original)
        record = task_ledger.TaskLedger(self.path).get_delegation(task_id)
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["session_id"], "8f2c")
        self.assertEqual(record["exit_code"], 1)
        self.assertEqual(record["num_turns"], 6)
        self.assertEqual(record["verify_exit"], 0)

    def test_full_record_with_valid_new_keys_reads_back(self):
        self.path.write_text(
            json.dumps(self.v3_payload(), indent=2), encoding="utf-8")
        original = self.path.read_bytes()
        ledger = task_ledger.TaskLedger(self.path)
        record = ledger.get_delegation("legacy")
        self.assertEqual(set(record), set(task_ledger.DELEGATION_KEYS))
        self.assertEqual(record["session_id"], "8f2c1d4e")
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["num_turns"], 6)
        self.assertEqual(record["verify_exit"], 0)
        self.assertEqual(record["base_commit"], "340ff99")
        self.assertEqual(self.path.read_bytes(), original)

    def test_a_v3_record_without_verify_cmd_still_loads(self):
        # Ruling AJ tolerance: records started before verify_cmd joined the
        # schema persisted the 14-key shape. The reader accepts it and
        # backfills the key instead of failing the user's own history, and
        # the read is still non-destructive.
        payload = self.v3_payload()
        del payload["delegations"]["legacy"]["verify_cmd"]
        self.assertEqual(
            set(payload["delegations"]["legacy"]),
            set(task_ledger.DELEGATION_KEYS) - {"verify_cmd"})
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        original = self.path.read_bytes()
        ledger = task_ledger.TaskLedger(self.path)
        record = ledger.get_delegation("legacy")
        self.assertEqual(set(record), set(task_ledger.DELEGATION_KEYS))
        self.assertIsNone(record["verify_cmd"])
        self.assertEqual(record["verify_exit"], 0)
        self.assertEqual(self.path.read_bytes(), original)

    def test_overlong_and_nul_verify_cmd_are_rejected_by_both_sides(self):
        # Same rules the delegate_task input guard applies at its own door:
        # at most MAX_VERIFY_CMD_CHARS stripped characters and no NUL byte.
        bad_cmds = [
            "p" * (task_ledger.MAX_VERIFY_CMD_CHARS + 1),
            "python -m unittest\x00 tests.test_widget",
        ]
        for bad in bad_cmds:
            with self.subTest(verify_cmd=repr(bad[:24])):
                payload = self.v3_payload()
                payload["delegations"]["legacy"]["verify_cmd"] = bad
                with self.assertRaises(task_ledger.TaskLedgerError) as reader:
                    task_ledger.TaskLedger._validate(payload)
                self.assertIn("with no NUL", str(reader.exception))
                temporary = tempfile.TemporaryDirectory()
                self.addCleanup(temporary.cleanup)
                path = Path(temporary.name) / "task_ledger.json"
                ledger, task_id = self.delegated(path)
                original = path.read_bytes()
                with self.assertRaises(ValueError) as writer:
                    ledger.finish_delegation(
                        task_id, "completed", "Done.", verify_cmd=bad)
                self.assertEqual(path.read_bytes(), original)
                self.assertEqual(str(reader.exception), str(writer.exception))

    def test_finish_delegation_round_trips_the_verify_cmd(self):
        # Ruling AJ: a completed record must carry which command a human
        # approved, not only that it exited 0.
        ledger, task_id = self.delegated()
        cmd = "python -m unittest tests.test_widget"
        record = ledger.finish_delegation(
            task_id, "completed", "3 files changed; verify exit 0.",
            session_id="8f2c", exit_code=0, num_turns=6, verify_exit=0,
            verify_cmd=cmd)
        self.assertEqual(record["verify_cmd"], cmd)
        self.assertEqual(set(record), set(task_ledger.DELEGATION_KEYS))
        reloaded = task_ledger.TaskLedger(self.path)
        self.assertEqual(reloaded.get_delegation(task_id)["verify_cmd"], cmd)
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(payload["delegations"][task_id]["verify_cmd"], cmd)

    def test_unknown_delegation_key_still_fails(self):
        payload = self.v2_payload()
        payload["delegations"]["legacy"]["goal"] = self.goal
        with self.assertRaises(task_ledger.TaskLedgerError):
            task_ledger.TaskLedger._validate(payload)

    def test_both_sides_reject_the_same_bad_run_facts(self):
        long_session = "s" * 1200
        ledger, task_id = self.delegated()
        original = self.path.read_bytes()
        with self.assertRaises(ValueError) as writer:
            ledger.finish_delegation(
                task_id, "completed", "3 files changed.",
                session_id=long_session)
        self.assertEqual(self.path.read_bytes(), original)
        payload = self.v3_payload()
        payload["delegations"]["legacy"]["session_id"] = long_session
        with self.assertRaises(task_ledger.TaskLedgerError) as reader:
            task_ledger.TaskLedger._validate(payload)
        self.assertEqual(str(writer.exception), str(reader.exception))

    def test_start_side_and_reader_share_the_base_commit_message(self):
        for base_commit in ("", "   ", 123, "a b"):
            with self.subTest(base_commit=base_commit):
                temporary = tempfile.TemporaryDirectory()
                self.addCleanup(temporary.cleanup)
                path = Path(temporary.name) / "task_ledger.json"
                ledger, task_id = self.delegated(path)
                original = path.read_bytes()
                with self.assertRaises(ValueError) as writer:
                    ledger.start_delegation(
                        task_id, "C:/workspace", self.digest,
                        len(self.goal), base_commit)
                self.assertEqual(path.read_bytes(), original)
                payload = self.v3_payload()
                payload["delegations"]["legacy"]["base_commit"] = base_commit
                with self.assertRaises(task_ledger.TaskLedgerError) as reader:
                    task_ledger.TaskLedger._validate(payload)
                self.assertEqual(str(writer.exception), str(reader.exception))
        with self.subTest("session_id keeps the plain non-empty-text rule"):
            ledger, task_id = self.delegated()
            record = ledger.finish_delegation(
                task_id, "completed", "Done.", session_id="multi token id")
            self.assertEqual(record["session_id"], "multi token id")
            payload = self.v3_payload()
            payload["delegations"]["legacy"]["session_id"] = "multi token id"
            task_ledger.TaskLedger._validate(payload)

    def test_a_long_session_id_is_rejected(self):
        ledger, task_id = self.delegated()
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "at most 64"):
            ledger.finish_delegation(
                task_id, "completed", "Done.", session_id="s" * 65)
        self.assertEqual(self.path.read_bytes(), original)
        record = ledger.finish_delegation(
            task_id, "completed", "Done.", session_id="s" * 64)
        self.assertEqual(record["session_id"], "s" * 64)
        payload = self.v3_payload()
        payload["delegations"]["legacy"]["session_id"] = "s" * 65
        with self.assertRaisesRegex(task_ledger.TaskLedgerError, "at most 64"):
            task_ledger.TaskLedger._validate(payload)
        payload["delegations"]["legacy"]["session_id"] = "s" * 64
        task_ledger.TaskLedger._validate(payload)

    def test_a_long_base_commit_is_rejected(self):
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "at most 64"):
            ledger.start_delegation(
                task["id"], "C:/workspace", self.digest, len(self.goal),
                "c" * 65)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(ledger.list_delegations(), {})
        record = ledger.start_delegation(
            task["id"], "C:/workspace", self.digest, len(self.goal),
            "c" * 64)
        self.assertEqual(record["base_commit"], "c" * 64)
        payload = self.v3_payload()
        payload["delegations"]["legacy"]["base_commit"] = "c" * 65
        with self.assertRaisesRegex(task_ledger.TaskLedgerError, "at most 64"):
            task_ledger.TaskLedger._validate(payload)
        payload["delegations"]["legacy"]["base_commit"] = "c" * 64
        task_ledger.TaskLedger._validate(payload)

    def test_an_over_long_run_fact_fails_closed_on_disk(self):
        over_long = (("session_id", "s" * 65), ("base_commit", "c" * 65))
        for key, value in over_long:
            with self.subTest(key=key):
                payload = self.v3_payload()
                payload["delegations"]["legacy"][key] = value
                original = json.dumps(payload, indent=2).encode("utf-8")
                self.path.write_bytes(original)
                with self.assertRaisesRegex(task_ledger.TaskLedgerError,
                                            "at most 64"):
                    task_ledger.TaskLedger(self.path)
                self.assertEqual(self.path.read_bytes(), original)

    def test_a_real_uuid_and_a_full_sha_pass(self):
        session_id = str(uuid.uuid4())
        base_commit = hashlib.sha1(b"headless run").hexdigest()
        self.assertEqual(len(session_id), 36)
        self.assertEqual(len(base_commit), 40)
        ledger = task_ledger.TaskLedger(self.path)
        task = ledger.add_task("Delegated")
        ledger.activate_task(task["id"])
        record = ledger.start_delegation(
            task["id"], "C:/workspace", self.digest, len(self.goal),
            base_commit)
        self.assertEqual(record["base_commit"], base_commit)
        record = ledger.finish_delegation(
            task["id"], "completed", "Done.", session_id=session_id,
            exit_code=0, num_turns=6, verify_exit=0)
        self.assertEqual(record["session_id"], session_id)
        reloaded = task_ledger.TaskLedger(self.path)
        self.assertEqual(
            reloaded.get_delegation(task["id"])["session_id"], session_id)
        payload = self.v3_payload()
        payload["delegations"]["legacy"].update(
            {"session_id": session_id, "base_commit": base_commit})
        task_ledger.TaskLedger._validate(payload)

    def test_the_reason_wording_is_shared(self):
        long_session = "s" * (task_ledger.MAX_RUN_ID_CHARS + 1)
        ledger, task_id = self.delegated()
        with self.assertRaises(ValueError) as writer:
            ledger.finish_delegation(
                task_id, "completed", "Done.", session_id=long_session)
        payload = self.v3_payload()
        payload["delegations"]["legacy"]["session_id"] = long_session
        with self.assertRaises(task_ledger.TaskLedgerError) as reader:
            task_ledger.TaskLedger._validate(payload)
        writer_msg = str(writer.exception)
        reader_msg = str(reader.exception)
        self.assertEqual(writer_msg, reader_msg)
        self.assertIn("session_id", writer_msg)
        self.assertIn(str(task_ledger.MAX_RUN_ID_CHARS), writer_msg)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "task_ledger.json"
        ledger, task_id = self.delegated(path)
        long_commit = "c" * (task_ledger.MAX_RUN_ID_CHARS + 1)
        with self.assertRaises(ValueError) as writer:
            ledger.start_delegation(
                task_id, "C:/workspace", self.digest, len(self.goal),
                long_commit)
        payload = self.v3_payload()
        payload["delegations"]["legacy"]["base_commit"] = long_commit
        with self.assertRaises(task_ledger.TaskLedgerError) as reader:
            task_ledger.TaskLedger._validate(payload)
        writer_msg = str(writer.exception)
        reader_msg = str(reader.exception)
        self.assertEqual(writer_msg, reader_msg)
        self.assertIn("base_commit", writer_msg)
        self.assertIn(str(task_ledger.MAX_RUN_ID_CHARS), writer_msg)

    def test_the_text_caps_are_boundary_tested(self):
        cap = task_ledger.MAX_OBSERVATION_CHARS
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "task_ledger.json"
        ledger, task_id = self.delegated(path)
        original = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "at most 500"):
            ledger.update_delegation(task_id, "running", "x" * (cap + 1))
        with self.assertRaisesRegex(ValueError, "at most 500"):
            ledger.finish_delegation(task_id, "completed", "x" * (cap + 1))
        with self.assertRaisesRegex(ValueError, "at most 500"):
            ledger.finish_delegation(
                task_id, "completed", "Done.", error="e" * (cap + 1))
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(ledger.get_delegation(task_id)["status"], "starting")
        record = ledger.finish_delegation(
            task_id, "completed", "x" * cap, error="e" * cap)
        self.assertEqual(len(record["last_observation"]), cap)
        self.assertEqual(len(record["error"]), cap)
        for key in ("last_observation", "error"):
            with self.subTest(key=key):
                payload = self.v3_payload()
                payload["delegations"]["legacy"][key] = "z" * (cap + 1)
                written = json.dumps(payload, indent=2).encode("utf-8")
                self.path.write_bytes(written)
                with self.assertRaises(task_ledger.TaskLedgerError):
                    task_ledger.TaskLedger(self.path)
                self.assertEqual(self.path.read_bytes(), written)


if __name__ == "__main__":
    unittest.main(verbosity=2)
