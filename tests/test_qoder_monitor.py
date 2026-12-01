"""Bounded Qoder monitor tests; no real screen or network calls."""
import json
import os
import sys
import tempfile
import threading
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

    def run_monitor(self, analyses, *, capture_error=None, progress=None):
        def capture():
            if capture_error is not None:
                raise capture_error
            handle, name = tempfile.mkstemp(suffix=".png")
            os.close(handle)
            path = Path(name)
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
            capture, analyze, progress or self.progress.append,
            wait=self.clock.wait, monotonic=self.clock.monotonic)
        monitor.start()
        monitor.join(timeout=2)
        self.assertFalse(monitor.is_alive())
        return monitor

    # -- status transitions -------------------------------------------------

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
        with mock.patch.object(qm, "MAX_OBSERVATIONS", 2):
            self.run_monitor([
                json.dumps({"status": "DONE", "evidence": "still editing files"}),
                json.dumps({"status": "DONE", "evidence": "still editing files"}),
            ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITOR_LIMIT_REACHED")
        self.assertNotIn("still editing files", record["last_observation"])
        self.assertTrue(any("insufficient" in line.casefold()
                            for line in self.progress))

    def test_done_with_all_goal_terms_completes_without_success_marker(self):
        self.run_monitor([
            json.dumps({"status": "DONE",
                        "evidence": "Parser run finished and tests are green"}),
        ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertIn("Parser", record["last_observation"])

    def test_failed_requires_explicit_failure_evidence(self):
        self.run_monitor([
            json.dumps({"status": "FAILED", "evidence": '"AssertionError: parser broke"'}),
        ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "failed")
        self.assertIn("AssertionError", record["last_observation"])

    def test_passing_evidence_marked_failed_is_not_terminal(self):
        self.run_monitor([
            json.dumps({"status": "FAILED",
                        "evidence": "all tests passed, no exception raised"}),
            json.dumps({"status": "FAILED", "evidence": 'Qoder said "done"'}),
            json.dumps({"status": "DONE", "evidence": "tests passed"}),
        ])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertIsNone(record["error"])
        self.assertTrue(any("failure evidence was insufficient" in line.casefold()
                            for line in self.progress))

    def test_unquoted_failure_is_not_terminal(self):
        self.run_monitor([
            json.dumps({"status": "FAILED", "evidence": "maybe broken"}),
            json.dumps({"status": "RUNNING", "evidence": "retrying edit"}),
            json.dumps({"status": "DONE", "evidence": "build successful"}),
        ])
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

    def test_waiting_stays_running(self):
        self.run_monitor([
            json.dumps({"status": "WAITING", "evidence": "Approve Bash command"}),
            json.dumps({"status": "DONE", "evidence": "build successful"}),
        ])
        self.assertTrue(any("user input" in line.lower() for line in self.progress))
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

    # -- failure and limit paths -------------------------------------------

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

    def test_analysis_failure_followed_by_success_finishes_completed(self):
        self.run_monitor([
            RuntimeError("vision unavailable"),
            json.dumps({"status": "DONE", "evidence": "tests passed"}),
        ])
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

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

    def test_cancellation_after_an_observation_marks_cancelled(self):
        def capture():
            handle, name = tempfile.mkstemp(suffix=".png")
            os.close(handle)
            path = Path(name)
            self.paths.append(path)
            return str(path)

        def analyze(path, question):
            self.stop.set()
            return json.dumps({"status": "RUNNING", "evidence": "still going"})

        monitor = qm.QoderMonitor(
            self.ledger, self.task_id, "Run parser tests", self.stop,
            capture, analyze, self.progress.append,
            wait=self.clock.wait, monotonic=self.clock.monotonic)
        monitor.start()
        monitor.join(timeout=2)
        self.assertFalse(monitor.is_alive())
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
        self.assertTrue(all(not path.exists() for path in self.paths))

    def test_cancellation_wins_over_failure_threshold(self):
        calls = []

        def capture():
            handle, name = tempfile.mkstemp(suffix=".png")
            os.close(handle)
            path = Path(name)
            self.paths.append(path)
            return str(path)

        def analyze(path, question):
            calls.append(None)
            if len(calls) == qm.MAX_CONSECUTIVE_FAILURES:
                self.stop.set()
            raise RuntimeError("vision unavailable")

        monitor = qm.QoderMonitor(
            self.ledger, self.task_id, "Run parser tests", self.stop,
            capture, analyze, self.progress.append,
            wait=self.clock.wait, monotonic=self.clock.monotonic)
        monitor.start()
        monitor.join(timeout=2)
        self.assertFalse(monitor.is_alive())
        self.assertEqual(len(calls), qm.MAX_CONSECUTIVE_FAILURES)
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
        self.assertTrue(all(not path.exists() for path in self.paths))

    def test_cancellation_during_first_failure_marks_cancelled(self):
        def capture():
            handle, name = tempfile.mkstemp(suffix=".png")
            os.close(handle)
            path = Path(name)
            self.paths.append(path)
            return str(path)

        with mock.patch.object(qm, "MAX_CONSECUTIVE_FAILURES", 1):
            def analyze(path, question):
                self.stop.set()
                raise RuntimeError("vision unavailable")

            monitor = qm.QoderMonitor(
                self.ledger, self.task_id, "Run parser tests", self.stop,
                capture, analyze, self.progress.append,
                wait=self.clock.wait, monotonic=self.clock.monotonic)
            monitor.start()
            monitor.join(timeout=2)
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "MONITORING_CANCELLED_QODER_MAY_CONTINUE")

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

    # -- guard, callbacks, redaction, bounds -------------------------------

    def test_guard_released_once_on_terminal_completion(self):
        released = []
        def capture():
            handle, name = tempfile.mkstemp(suffix=".png")
            os.close(handle)
            path = Path(name)
            self.paths.append(path)
            return str(path)

        def analyze(path, question):
            return json.dumps({"status": "DONE", "evidence": "tests passed"})

        monitor = qm.QoderMonitor(
            self.ledger, self.task_id, "Run parser tests", self.stop,
            capture, analyze, self.progress.append,
            release_guard=lambda: released.append(True),
            wait=self.clock.wait, monotonic=self.clock.monotonic)
        monitor.start()
        monitor.join(timeout=2)
        self.assertEqual(released, [True])
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

    def test_progress_callback_failure_does_not_kill_the_loop(self):
        def progress(line):
            raise RuntimeError("ui gone")
        self.run_monitor([
            json.dumps({"status": "RUNNING", "evidence": "still going"}),
            json.dumps({"status": "DONE", "evidence": "tests passed"}),
        ], progress=progress)
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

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


class QoderMonitorHelperTests(unittest.TestCase):
    def test_redact_text_masks_common_secret_shapes(self):
        for secret in ("sk-" + "b" * 24, "ghp_" + "c" * 30,
                       "AIza" + "d" * 34, "e" * 40):
            self.assertNotIn(secret, qm.redact_text("value " + secret))

    def test_bounded_observation_truncates_and_compacts(self):
        self.assertEqual(qm.bounded_observation(" a\n b\tc "), "a b c")
        long_text = "y " * 400
        self.assertEqual(len(qm.bounded_observation(long_text)),
                         qm.MAX_OBSERVATION_CHARS)

    def test_parse_observation_accepts_documented_shape_only(self):
        parsed = qm.parse_observation(
            '{"status": "RUNNING", "evidence": "still working"}')
        self.assertEqual(parsed, {"status": "RUNNING", "evidence": "still working"})
        for raw in (
                "not json",
                "ERROR: vision failed",
                '{"status": "DONE"}',
                '{"status": "MAYBE", "evidence": "x"}',
                '{"status": "DONE", "evidence": 1}',
                '{"status": "DONE", "evidence": "x", "extra": "y"}',
                '["DONE", "x"]'):
            with self.assertRaises(ValueError):
                qm.parse_observation(raw)

    def test_done_evidence_requires_marker_or_every_goal_term(self):
        goal = "Run parser tests"
        self.assertFalse(qm._done_evidence_is_valid(goal, "still editing files"))
        self.assertFalse(qm._done_evidence_is_valid(goal, ""))
        self.assertTrue(qm._done_evidence_is_valid(goal, "all tests passed"))
        self.assertTrue(qm._done_evidence_is_valid(goal, "build successful"))
        self.assertTrue(qm._done_evidence_is_valid(
            goal, "parser tests run finished and green"))

    def test_failed_evidence_requires_explicit_failure_signal(self):
        for evidence in (
                '"AssertionError: parser broke"',
                "AssertionError: parser broke",
                "tests failed",
                "build failure",
                "error: ENOENT no such file",
                "exception: bad config",
                "Traceback (most recent call last): ...",
                "3 failures in parser tests"):
            self.assertTrue(qm._failed_evidence_is_valid(evidence), evidence)

    def test_failed_evidence_rejects_negated_success_and_mere_quotes(self):
        for evidence in (
                "",
                "   ",
                "all tests passed, no exception raised",
                "no errors reported",
                "no error",
                "without error",
                "0 failures",
                "zero failures",
                "no failures observed",
                'Qoder said "done"',
                "maybe broken"):
            self.assertFalse(qm._failed_evidence_is_valid(evidence), evidence)
        self.assertTrue(qm._failed_evidence_is_valid(
            "no error in setup but tests failed"))
        self.assertTrue(qm._failed_evidence_is_valid(
            "no exception was expected; failure occurred"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
