"""Supervisor-thread tests: one headless run driven to its verdict.

No capture, no vision call, no real qodercli. The runner boundary is the
``run`` callable handed to ``QoderMonitor``, and every case below substitutes it.
"""
import inspect
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_monitor as qm
import qoder_runner as qr
import task_ledger


def outcome(**overrides):
    base = dict(subtype="success", is_error=False, num_turns=6,
                duration_ms=20500, session_id="8f2c", result_text="Done.",
                permission_denials=(), tool_uses=("Edit",), events=(),
                changed_files=("parser.py",), diff_stat=" 1 file changed",
                verify_exit=0, exit_code=0, status="completed")
    base.update(overrides)
    return qr.RunOutcome(**base)


class RecordingRun:
    """Stands in for ``qoder_runner.run_task`` and records its context."""

    def __init__(self, result=None, raises=None):
        self.result = result or outcome()
        self.raises = raises
        self.contexts = []

    def __call__(self, context):
        self.contexts.append(context)
        if self.raises is not None:
            raise self.raises
        return self.result


class BlockedRun:
    """A run that only ends when the stop event it was handed is set."""

    def __init__(self, result=None):
        self.result = result or outcome(status="cancelled")
        self.contexts = []
        self.entered = threading.Event()

    def __call__(self, context):
        self.contexts.append(context)
        self.entered.set()
        context.stop_event.wait(5)
        return self.result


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
    self.addCleanup(shutil.rmtree, temporary, True)
    path = Path(temporary) / "task_ledger.json"
    ledger = task_ledger.TaskLedger(path)
    task = ledger.add_task("Sub task")
    ledger.activate_task(task["id"])
    ledger.start_delegation(task["id"], "C:/ws", "a" * 64, 10, "340ff99")
    return ledger, task["id"]


class _replace_method:
    """Patch one ledger instance's bound method, not the class."""

    def __init__(self, ledger, name, replacement):
        self.ledger = ledger
        self.name = name
        self.replacement = replacement
        self._previous = None

    def __enter__(self):
        self._previous = getattr(self.ledger, self.name)
        setattr(self.ledger, self.name, self.replacement)
        return self

    def __exit__(self, *_exc):
        setattr(self.ledger, self.name, self._previous)
        return False


def qd_cli_unauthenticated():
    import qoder_delegate as qd
    return qd.CLI_UNAUTHENTICATED


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        task = self.ledger.add_task("Monitor task")
        self.task_id = task["id"]
        self.ledger.activate_task(task["id"])
        self.ledger.start_delegation(
            task["id"], "C:/workspace", "a" * 64, 10, "340ff99")
        self.stop = threading.Event()
        self.monitor_thread = None
        _supervisor_case(self)
        self.addCleanup(self._retire_monitor)

    def _retire_monitor(self):
        # A leaked daemon thread would read this ledger after the temp dir is
        # gone and report against a progress list nobody owns.
        monitor = self.monitor_thread
        if monitor is None or not monitor._thread.is_alive():
            return
        self.stop.set()
        monitor.join(timeout=5)
        self.assertFalse(monitor.is_alive(),
                         "monitor thread outlived the test that started it")

    def monitor(self, run, **overrides):
        # `release_guard` must be a no-argument callable: the monitor calls it
        # bare, so binding self.released.append directly would append None and
        # turn every guard assertion into a silent pass.
        kwargs = dict(ledger=self.ledger, task_id=self.task_id,
                      goal="make the parser pass", stop_event=self.stop,
                      run=run, progress=self.progress.append,
                      release_guard=self.release_guard,
                      kill_active=lambda: False)
        kwargs.update(overrides)
        self.monitor_thread = qm.QoderMonitor(**kwargs)
        return self.monitor_thread

    # -- the verdict the runner measured is the verdict recorded ------------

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
        self.assertEqual(record["session_id"], "8f2c")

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

    def test_the_auth_marker_becomes_the_existing_reason_code(self):
        run = RecordingRun(result=outcome(
            status="failed", changed_files=(),
            failure_reason=qr.NOT_AUTHENTICATED))
        self.monitor(run).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error"], qd_cli_unauthenticated())
        self.assertNotEqual(record["error"], "NOTHING_CHANGED")

    def test_a_verify_failure_is_named_apart_from_an_empty_diff(self):
        run = RecordingRun(result=outcome(
            status="failed", verify_exit=1, diff_stat=" 2 files changed"))
        self.monitor(run).start()
        self.wait_for_done()
        self.assertEqual(
            self.ledger.get_delegation(self.task_id)["error"], "VERIFY_FAILED")

    # -- error paths --------------------------------------------------------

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

    def test_a_rejected_terminal_write_still_reaches_a_terminal_status(self):
        # Ruling X: the runner bounds session_id to MAX_EVENT_FIELD_CHARS (200)
        # while task_ledger.MAX_RUN_ID_CHARS refuses more than 64. A rejected
        # write must not leave the record `running` while callers are told it
        # ended, and the id must be shortened at the boundary, not dropped.
        oversized = "s" * (task_ledger.MAX_RUN_ID_CHARS + 137)
        run = RecordingRun(result=outcome(session_id=oversized))
        self.monitor(run).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertIsNotNone(record["finished_at"])
        self.assertLessEqual(len(record["session_id"]),
                             task_ledger.MAX_RUN_ID_CHARS)
        self.assertTrue(record["session_id"].startswith("sss"),
                        record["session_id"])
        self.assertEqual(self.released, ["released"])

    def test_a_refused_terminal_write_is_reported_not_swallowed(self):
        # Both the fact-carrying write and the bare fallback are refused: the
        # only channel left is the progress line, and it has to say so.
        attempts = []

        def refuse(task_id, *args, **kwargs):
            attempts.append(kwargs)
            raise ValueError("ledger is refusing")

        run = RecordingRun()
        monitor = self.monitor(run)
        with _replace_method(self.ledger, "finish_delegation", refuse):
            monitor.start()
            self.wait_for_done()
        self.assertEqual(len(attempts), 2, attempts)
        self.assertEqual(self.released, ["released"])
        self.assertTrue(any("Ledger" in line for line in self.progress),
                        self.progress)
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "running")

    # -- the contract handed to the run ------------------------------------

    def test_context_carries_the_bound(self):
        run = RecordingRun()
        self.monitor(run).start()
        self.wait_for_done()
        context = run.contexts[0]
        self.assertIs(context.stop_event, self.stop)
        self.assertEqual(context.timeout, qm.MAX_DURATION_SECONDS)
        self.assertTrue(callable(context.report))

    def test_the_runner_is_handed_the_stop_event_it_polls(self):
        run = BlockedRun()
        monitor = self.monitor(run)
        monitor.start()
        self.assertTrue(run.entered.wait(5), "the run never started")
        self.assertTrue(monitor.is_alive())
        monitor.stop()
        self.wait_for_done()
        self.assertIs(run.contexts[0].stop_event, self.stop)
        self.assertTrue(self.stop.is_set())
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], qm.STOP_CANCELLED)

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
        self.assertNotIn(goal, raw)

    def test_the_report_channel_scrubs_the_goal(self):
        goal = "rebuild the widget factory"

        def run(context):
            context.report(f"working on {goal} now")
            return outcome(diff_stat=f"edited {goal}", result_text=goal)

        self.monitor(run, goal=goal).start()
        self.wait_for_done()
        self.assertTrue(self.progress)
        self.assertNotIn("widget", "".join(self.progress))
        self.assertNotIn(
            "widget",
            self.ledger.get_delegation(self.task_id)["last_observation"])
        self.assertNotIn("widget", self.path.read_text(encoding="utf-8"))

    # -- cancellation, re-targeted at the new reason codes ------------------

    def test_a_switch_latched_while_the_run_is_in_flight_is_named(self):
        latched = {"active": False}

        def run(context):
            # The pre-check passed, so the switch lands mid-run; the runner is
            # what observes it and comes back cancelled.
            latched["active"] = True
            return outcome(status="cancelled")

        self.monitor(run, kill_active=lambda: latched["active"]).start()
        self.wait_for_done()
        self.assertTrue(latched["active"])
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], qm.KILL_SWITCH_CANCELLED)
        self.assertIn("Kill switch", record["last_observation"])
        self.assertEqual(self.released, ["released"])

    def test_a_switch_latched_before_start_prevents_the_run_entirely(self):
        def never(*_context):
            raise AssertionError("a latched kill switch must not spawn a run")

        self.monitor(never, kill_active=lambda: True).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], qm.KILL_SWITCH_CANCELLED)
        self.assertEqual(self.released, ["released"])

    def test_stop_wins_over_the_kill_switch_for_the_reason_code(self):
        self.stop.set()

        def never(*_context):
            raise AssertionError("a set stop_event must not spawn a run")

        self.monitor(never, kill_active=lambda: True).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], qm.STOP_CANCELLED)

    def test_stop_set_during_the_run_keeps_its_own_reason_code(self):
        run = BlockedRun()
        monitor = self.monitor(run, kill_active=lambda: False)
        monitor.start()
        self.assertTrue(run.entered.wait(5))
        monitor.stop()
        self.wait_for_done()
        self.assertEqual(
            self.ledger.get_delegation(self.task_id)["error"],
            qm.STOP_CANCELLED)

    def test_an_unreadable_kill_probe_stops_spending(self):
        def kill_active():
            raise RuntimeError("probe unavailable")

        def never(*_context):
            raise AssertionError("an unreadable probe counts as latched")

        self.monitor(never, kill_active=kill_active).start()
        self.wait_for_done()
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], qm.KILL_SWITCH_CANCELLED)

    def test_absent_kill_probe_is_a_no_op(self):
        run = RecordingRun()
        self.monitor(run, kill_active=None).start()
        self.wait_for_done()
        self.assertEqual(
            self.ledger.get_delegation(self.task_id)["status"], "completed")

    def test_the_run_receives_the_monitors_wrapped_probe(self):
        # The runner polls the monitor's wrapper, so an unreadable probe reads as
        # latched inside the run too. The pre-check would end the run first, so
        # the wrapper is exercised directly here.
        monitor = self.monitor(RecordingRun(), kill_active=lambda: False)
        self.assertFalse(monitor._kill_switch_is_active())

        def boom():
            raise RuntimeError("probe unavailable")

        monitor.kill_active = boom
        self.assertTrue(monitor._kill_switch_is_active())

    # -- redaction and progress robustness ---------------------------------

    def test_progress_and_ledger_observation_are_redacted_and_bounded(self):
        secret = "sk-" + "a" * 24
        run = RecordingRun(result=outcome(
            diff_stat=secret + " " + "x" * 700, status="completed"))
        self.monitor(run).start()
        self.wait_for_done()
        stored = self.ledger.get_delegation(self.task_id)["last_observation"]
        self.assertLessEqual(len(stored), qm.MAX_OBSERVATION_CHARS)
        self.assertNotIn(secret, stored)
        self.assertTrue(all(secret not in line for line in self.progress))
        self.assertTrue(all(len(line) <= qm.MAX_OBSERVATION_CHARS + len("Qoder: ")
                            for line in self.progress))

    def test_progress_callback_failure_does_not_strand_the_guard(self):
        def progress(line):
            raise RuntimeError("ui gone")

        run = RecordingRun()
        self.monitor(run, progress=progress).start()
        self.wait_for_done()
        self.assertEqual(self.released, ["released"])
        self.assertEqual(
            self.ledger.get_delegation(self.task_id)["status"], "completed")

    def test_a_running_beat_the_ledger_refuses_does_not_stop_the_verdict(self):
        calls = []
        original = self.ledger.update_delegation

        def refuse(task_id, status, observation, error=None):
            calls.append(status)
            raise ValueError("refused")

        self.addCleanup(setattr, self.ledger, "update_delegation", original)
        with _replace_method(self.ledger, "update_delegation", refuse):
            run = RecordingRun()
            self.monitor(run).start()
            self.wait_for_done()
        self.assertEqual(calls, ["running"])
        self.assertEqual(
            self.ledger.get_delegation(self.task_id)["status"], "completed")

    def test_join_and_is_alive_report_the_thread(self):
        run = BlockedRun()
        monitor = self.monitor(run)
        monitor.start()
        self.assertTrue(run.entered.wait(5))
        self.assertTrue(monitor.is_alive())
        monitor.join(timeout=0.05)
        self.assertTrue(monitor.is_alive())
        monitor.stop()
        monitor.join(timeout=5)
        self.assertFalse(monitor.is_alive())


class SupervisorHelperTests(unittest.TestCase):
    def test_the_context_is_a_frozen_value_object(self):
        import dataclasses
        context = qm.SupervisorContext(
            stop_event=threading.Event(), kill_active=lambda: False,
            report=lambda text: None, timeout=qm.MAX_DURATION_SECONDS)
        self.assertTrue(dataclasses.is_dataclass(context))
        self.assertEqual(
            [field.name for field in dataclasses.fields(context)],
            ["stop_event", "kill_active", "report", "timeout"])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            context.timeout = 1

    def test_failure_code_precedence(self):
        auth = qr.RunOutcome(status="failed", changed_files=(),
                             failure_reason=qr.NOT_AUTHENTICATED)
        empty = qr.RunOutcome(status="failed", changed_files=())
        broken = qr.RunOutcome(status="failed", changed_files=("a.py",),
                               verify_exit=3)
        quiet = qr.RunOutcome(status="failed", changed_files=("a.py",),
                              verify_exit=0)
        self.assertEqual(qm._failure_code(auth), qd_cli_unauthenticated())
        self.assertEqual(qm._failure_code(empty), "NOTHING_CHANGED")
        self.assertEqual(qm._failure_code(broken), "VERIFY_FAILED")
        self.assertIsNone(qm._failure_code(quiet))

    def test_the_kept_constants_survive(self):
        self.assertEqual(qm.MAX_DURATION_SECONDS, 1800)
        self.assertEqual(qm.MAX_OBSERVATION_CHARS, 500)
        self.assertEqual(qm.KILL_POLL_SECONDS, 1.0)
        self.assertEqual(qm.MONITOR_ERROR, "MONITOR_UNAVAILABLE")
        self.assertEqual(qm.SPAWN_ERROR_CODE, qr.SPAWN_FAILED)
        self.assertEqual(qm.STOP_CANCELLED,
                         "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
        self.assertEqual(qm.KILL_SWITCH_CANCELLED,
                         "MONITORING_CANCELLED_BY_KILL_SWITCH")

    def test_the_capture_and_vision_surface_is_gone(self):
        for name in ("POLL_INTERVAL_SECONDS", "MAX_OBSERVATIONS",
                     "MAX_CONSECUTIVE_FAILURES", "parse_observation",
                     "_goal_terms", "_done_evidence_is_valid",
                     "_failed_evidence_is_valid", "_is_negated",
                     "_SUCCESS_MARKERS", "_FAILURE_SIGNAL_RE",
                     "_NEGATION_WORDS", "_STOP_WORDS", "_CLAUSE_BREAK_RE"):
            self.assertFalse(hasattr(qm, name), name)
        parameters = list(
            inspect.signature(qm.QoderMonitor.__init__).parameters)
        for name in ("capture", "analyze", "wait"):
            self.assertNotIn(name, parameters)
        self.assertEqual(parameters, [
            "self", "ledger", "task_id", "goal", "stop_event", "run",
            "progress", "release_guard", "kill_active", "monotonic"])

    def test_redact_text_masks_common_secret_shapes(self):
        for secret in ("sk-" + "b" * 24, "ghp_" + "c" * 30,
                       "AIza" + "d" * 34, "e" * 40):
            self.assertNotIn(secret, qm.redact_text("value " + secret))

    def test_bounded_observation_truncates_and_compacts(self):
        self.assertEqual(qm.bounded_observation(" a\n b\tc "), "a b c")
        long_text = "y " * 400
        self.assertEqual(len(qm.bounded_observation(long_text)),
                         qm.MAX_OBSERVATION_CHARS)


INIT_LINE = json.dumps({
    "type": "system", "subtype": "init", "model": "Auto",
    "cwd": "C:\\ws", "permissionMode": "bypassPermissions",
    "tools": ["Bash", "Edit", "Read"]})

COMPACT_LINE = json.dumps({
    "type": "system", "subtype": "compact_boundary",
    "compact_metadata": {"trigger": "auto", "pre_tokens": 171925,
                         "post_tokens": 23305, "messages_summarized": 120},
    "usage": {"context_usage_ratio": 0.77401, "credits": 0.8245131801142858}})


def assistant_line(credits=0.5, ratio=0.2, tools=(("Edit", r"C:\ws\os_control.py"),)):
    return json.dumps({
        "type": "assistant",
        "message": {
            "model": "auto",
            "usage": {"input_tokens": 0, "output_tokens": 0,
                      "cache_read_input_tokens": 0,
                      "credits": credits, "context_usage_ratio": ratio},
            "content": [{"type": "tool_use", "name": name,
                         "input": {"file_path": path}}
                        for name, path in tools]}})


class StreamProgressTests(unittest.TestCase):
    """What the live stream already says about itself, read back out.

    The stream is the only witness while a run is in flight: `qodercli` reports
    the model it was handed, per-reply credits, the context ratio, and every
    file it writes. The record used to stay frozen on "Run started headless"
    until the run ended, so a paid run looked exactly like a hung one.
    """

    def fold(self, *lines):
        progress = qm.StreamProgress()
        for line in lines:
            progress.fold(line)
        return progress.line()

    def test_the_opening_line_names_the_model_running(self):
        self.assertIn("Auto", self.fold(INIT_LINE))

    def test_credits_accumulate_across_replies(self):
        line = self.fold(assistant_line(credits=1.25), assistant_line(credits=0.75))
        self.assertIn("2.0", line)

    def test_a_written_file_is_named_in_the_beat(self):
        self.assertIn("os_control.py", self.fold(assistant_line()))

    def test_only_files_the_run_writes_are_listed(self):
        line = self.fold(assistant_line(
            tools=(("Read", r"C:\ws\agent.py"), ("Bash", r"C:\ws\x.py"))))
        self.assertNotIn("agent.py", line)
        self.assertNotIn("x.py", line)

    def test_a_compaction_reports_the_context_it_removed(self):
        line = self.fold(COMPACT_LINE)
        self.assertIn("171925", line)
        self.assertIn("23305", line)

    def test_the_context_fill_is_reported_as_a_percentage(self):
        self.assertIn("20%", self.fold(assistant_line(ratio=0.2)))

    def test_a_line_that_is_not_stream_json_changes_nothing(self):
        progress = qm.StreamProgress()
        for junk in ("", "not json", "[1,2]", '{"type":"nope"}',
                     '{"type":"assistant","message":null}'):
            self.assertFalse(progress.fold(junk), junk)
        self.assertEqual(progress.line(), "")

    def test_a_spoofed_credit_count_cannot_become_a_string(self):
        # A number-shaped field is the only thing allowed into an arithmetic
        # tally: a list would raise inside the reader thread and lose the beat.
        progress = qm.StreamProgress()
        progress.fold('{"type":"assistant","message":{"usage":{"credits":[1],'
                      '"context_usage_ratio":"wide"},"content":[]}}')
        self.assertNotIn("[1]", progress.line())
        self.assertNotIn("wide", progress.line())

    def test_the_beat_stays_inside_the_ledger_observation_ceiling(self):
        progress = qm.StreamProgress()
        for index in range(300):
            progress.fold(assistant_line(
                tools=(("Edit", rf"C:\ws\module_number_{index}.py"),)))
        self.assertLessEqual(len(progress.line()), qm.MAX_OBSERVATION_CHARS)


class LiveBeatTests(unittest.TestCase):
    """The running record moves while the run works, and stops when it ends."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ledger = task_ledger.TaskLedger(Path(temporary.name) / "ledger.json")
        task = self.ledger.add_task("Live beat task")
        self.task_id = task["id"]
        self.ledger.activate_task(task["id"])
        self.ledger.start_delegation(
            task["id"], "C:/workspace", "a" * 64, 10, "340ff99")
        self.beats = []
        real_update = self.ledger.update_delegation

        def spy(task_id, status, last_observation, error=None):
            self.beats.append((status, last_observation))
            return real_update(task_id, status, last_observation, error)

        self.patch = _replace_method(self.ledger, "update_delegation", spy)
        self.patch.__enter__()
        self.addCleanup(self.patch.__exit__)
        self.now = 100.0
        self.progress_lines = []

    def monitor(self, run):
        return qm.QoderMonitor(
            self.ledger, self.task_id, "make it work", threading.Event(), run,
            self.progress_lines.append, kill_active=lambda: False,
            monotonic=lambda: self.now)

    def test_a_stream_line_writes_a_running_beat_to_the_record(self):
        def run(context):
            context.report(INIT_LINE)
            self.now += qm.PROGRESS_BEAT_SECONDS + 1
            context.report(assistant_line(credits=3.5))
            return outcome()

        monitor = self.monitor(run)
        monitor.start()
        monitor.join(5)
        self.assertTrue(any(status == "running" and "3.5" in observation
                            and "Auto" in observation
                            for status, observation in self.beats))
        self.assertIn("os_control.py", self.beats[1][1])
        self.assertEqual(self.ledger.get_delegation(self.task_id)["status"],
                         "completed")

    def test_the_verdict_still_wins_over_a_beat_that_arrives_late(self):
        # The reader thread is only joined for one poll interval, so a line can
        # surface after the verdict is written. The ledger would refuse such a
        # write, but relying on that refusal means a record whose terminal write
        # failed stays open to being overwritten by cheerful progress.
        def run(context):
            context.report(INIT_LINE)
            return outcome()

        monitor = self.monitor(run)
        monitor.start()
        monitor.join(5)
        attempted = len(self.beats)
        self.assertGreater(attempted, 0)
        # Past the beat window, so only the closed-run guard can stop this one.
        self.now += qm.PROGRESS_BEAT_SECONDS + 1
        monitor._on_stream_line(assistant_line(credits=9.5))
        self.assertEqual(len(self.beats), attempted,
                         "a beat was still attempted after the run finished")
        record = self.ledger.get_delegation(self.task_id)
        self.assertEqual(record["status"], "completed")
        self.assertIn("1 file changed", record["last_observation"])

    def test_beats_are_spaced_rather_than_one_per_stream_line(self):
        def run(context):
            for index in range(40):
                context.report(assistant_line(credits=0.1))
            self.now += qm.PROGRESS_BEAT_SECONDS + 1
            for index in range(40):
                context.report(assistant_line(credits=0.1))
            return outcome()

        monitor = self.monitor(run)
        monitor.start()
        monitor.join(5)
        # 80 stream lines, two beat windows. The verdict's own running beat is
        # not a progress beat and is excluded on purpose.
        self.assertEqual(len([beat for beat in self.beats
                              if "credits" in beat[1]]), 2)

    def test_a_run_that_reports_nothing_still_ends_quietly(self):
        monitor = self.monitor(RecordingRun())
        monitor.start()
        monitor.join(5)
        self.assertEqual([beat for beat in self.beats if "credits" in beat[1]], [])


for _name in ("fresh_ledger", "wait_for_done", "wait_for"):
    setattr(SupervisorTests, _name, globals()[_name])


if __name__ == "__main__":
    unittest.main(verbosity=2)
