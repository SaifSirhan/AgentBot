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
