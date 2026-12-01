"""Fake-window end-to-end Task Master Qoder delegation tests."""
import contextlib
import hashlib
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
import task_ledger

# ---------------------------------------------------------------------------
# Test-safety floor (review Finding 2)
# ---------------------------------------------------------------------------
# The monitor is a daemon thread. If one ever outlives the test that started
# it, that test's patches unwind and the thread is free to call the REAL
# qd.capture_workspace_window (a live mss screen grab written into %TEMP% via
# tempfile.mkstemp, qoder_delegate.py:600-667) and the REAL agent.describe_image
# (a paid vision API call, agent.py:5413). A test must not be able to spend the
# user's money or grab their screen on its own failure path.
#
# These module-scoped stubs sit UNDER every per-test patch, so no single test
# can unwind them: an escaped thread hits a raising stub instead. _live_monitors
# lets tearDownModule stop and join a leaked monitor while the floor is still
# installed, so the floor is not released onto a running thread.
FLOOR_TRIP = "TEST SAFETY FLOOR: unpatched production side effect reached"
_floor_trips = []
_live_monitors = []
_safety_stack = None


def _trip(name, args, kwargs):
    _floor_trips.append((name, args, kwargs))
    # Loud on purpose: the monitor loop swallows capture/analysis exceptions,
    # so a leaked thread's trip would otherwise leave no trace in the run log.
    print(f"{FLOOR_TRIP}: {name}{args!r}", file=sys.stderr, flush=True)
    raise AssertionError(FLOOR_TRIP)


def _floor_capture(*args, **kwargs):
    _trip("qd.capture_workspace_window", args, kwargs)


def _floor_describe_image(*args, **kwargs):
    _trip("agent.describe_image", args, kwargs)


def setUpModule():
    global _safety_stack
    _floor_trips.clear()
    _live_monitors.clear()
    _safety_stack = contextlib.ExitStack()
    _safety_stack.enter_context(mock.patch.object(
        qd, "capture_workspace_window", side_effect=_floor_capture))
    _safety_stack.enter_context(mock.patch.object(
        agent, "describe_image", side_effect=_floor_describe_image))


def tearDownModule():
    global _safety_stack
    leaked = []
    trips = []
    try:
        for monitor in list(_live_monitors):
            if monitor.is_alive():
                # stop() sets the monitor's own stop_event, which is exactly
                # what its _wait(POLL_INTERVAL_SECONDS) blocks on.
                monitor.stop()
                monitor.join(timeout=5)
            if monitor.is_alive():
                leaked.append(monitor._thread.name)
        trips = list(_floor_trips)
    finally:
        if _safety_stack is not None:
            _safety_stack.close()
            _safety_stack = None
    if leaked:
        raise AssertionError(f"{FLOOR_TRIP}: live monitor thread(s) {leaked}")
    if trips:
        raise AssertionError(
            f"{FLOOR_TRIP}: {len(trips)} unpatched call(s) reached, "
            f"first was {trips[0][0]}")


def _live_monitor_threads():
    return [t.name for t in threading.enumerate()
            if t.name.startswith("qoder-monitor-")]


class QoderDelegationIntegrationTests(unittest.TestCase):
    def setUp(self):
        # The delegation guard is process-global; make this file hermetic
        # against leakage from other suites and restore it afterwards.
        previous = qd._task_delegation_active
        qd._task_delegation_active = False
        self.addCleanup(setattr, qd, "_task_delegation_active", previous)
        # Attribution: _floor_trips is module-scoped, so a side effect that
        # escapes an earlier test would otherwise be blamed on the next test
        # that asserts it is empty. Each test owns its own trips.
        _floor_trips.clear()

    def test_delegate_through_monitor_to_completed_without_task_completion(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        captures = Path(temporary.name) / "captures"
        captures.mkdir()
        path = Path(temporary.name) / "task_ledger.json"
        ledger = task_ledger.TaskLedger(path)
        task = ledger.add_task("Fix parser")
        ledger.activate_task(task["id"])
        stop_event = threading.Event()
        approvals = []
        approval_kwargs = []
        progress = []
        monitors = []
        capture_calls = []
        secret = "sk-" + "b" * 24
        temp_dir = Path(tempfile.gettempdir())
        temp_before = len(list(temp_dir.glob("kestrel-qoder-*.png")))

        class Runtime:
            def request_approval(self, payload, **kwargs):
                approvals.append(payload)
                approval_kwargs.append(kwargs)
                return True

            def report_progress(self, text):
                progress.append(text)

            def register_monitor(self, monitor):
                monitors.append(monitor)
                _live_monitors.append(monitor)

        agent._clear_turn_route()
        agent._set_task_runtime(ledger, lambda: None)
        agent._set_qoder_runtime(Runtime())
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        window = qd.QoderWindow(
            7, "AgentBot-qoder-workspace - Qoder IDE", "Qoder IDE.exe",
            0, 0, 100, 100)

        def fake_capture(workspace, **kwargs):
            capture = captures / "screen.png"
            capture.write_bytes(b"not a real png")
            capture_calls.append((str(workspace), str(capture), kwargs))
            return str(capture)

        workspace = Path(temporary.name) / "AgentBot-qoder-workspace"
        with mock.patch.object(agent, "_current_stop_event",
                               return_value=stop_event), \
                mock.patch.object(agent, "note_tool_result"), \
                mock.patch.object(qd, "default_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "preflight_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "open_workspace_window",
                                  return_value=window), \
                mock.patch.object(qd, "submit_task_prompt",
                                  return_value=qd.SUCCESS_MESSAGE), \
                mock.patch.object(qd, "capture_workspace_window",
                                  side_effect=fake_capture), \
                mock.patch.object(agent, "describe_image", return_value=json.dumps({
                    "status": "DONE",
                    "evidence": secret + " parser tests passed"})), \
                mock.patch.object(qm, "POLL_INTERVAL_SECONDS", 0):
            result = agent.execute_tool({
                "tool": "delegate_task",
                "input": {"task_title": "Fix parser",
                          "goal": "Run parser tests"},
            })
            # The monitor thread reads qm.POLL_INTERVAL_SECONDS and the patched
            # capture/analyze helpers at run time, so it must be joined while
            # these patches are still installed. Joining after the with-block
            # leaves it waiting on the real 30s poll and, worse, free to call
            # the real screen capture and the real vision call.
            monitors[0].join(timeout=5)
            if monitors[0].is_alive():
                # A bounded join is not a deterministic one. If the monitor has
                # not reached a terminal state, stop it and join again *inside*
                # the patch scope, so no path out of this block — including the
                # failure path — can hand a live thread back to the real
                # capture and the real vision call.
                stop_event.set()
                monitors[0].join(timeout=5)

        self.assertIn("Monitoring started", result)
        self.assertEqual(len(approvals), 1)
        self.assertEqual(approval_kwargs, [{"timeout": 60}])
        self.assertEqual(approvals[0]["task_title"], "Fix parser")
        self.assertEqual(approvals[0]["branch"], "kestrel-qoder")
        self.assertEqual(len(monitors), 1)
        self.assertFalse(monitors[0].is_alive())
        self.assertEqual(len(capture_calls), 1)
        # The production capture closure (agent.py:5968-5970) must hand the
        # resolved workspace to the window-scoped capture. This is the argument
        # the chain actually depends on; the previous line here compared
        # fake_capture's own return value against a path fake_capture built
        # itself, which no production change could ever falsify.
        self.assertEqual(capture_calls[0][0], str(workspace))
        # F3: the crop must reach the content guard, not just the geometry.
        self.assertIn("os_module", capture_calls[0][2])
        record = ledger.get_delegation(task["id"])
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["workspace"], str(workspace))
        self.assertEqual(ledger.list_tasks()[0]["status"], "active")
        self.assertNotIn(secret, record["last_observation"])
        self.assertEqual(record["last_observation"],
                         "[REDACTED] parser tests passed")
        self.assertTrue(any(line.startswith("Qoder:") for line in progress))
        raw = path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)
        self.assertNotIn(secret, raw)
        self.assertIn(hashlib.sha256(b"Run parser tests").hexdigest(), raw)
        # Ruling 1: monitor completion must free the process-local guard.
        self.assertFalse(qd._task_delegation_is_active())
        release = qd.begin_task_delegation()
        release()
        # Ruling 2, as the code implements it: the capture is written inside
        # this test's own temp dir (see capture_calls above) and the monitor
        # unlinks it in its per-observation finally
        # (qoder_monitor.py:254-259), so nothing is left behind. The plan's
        # literal "== 1" is unachievable.
        self.assertEqual(len(list(captures.iterdir())), 0)
        # Honest scope of the %TEMP% count: with qd.capture_workspace_window
        # patched, no production change can move it. It guards the FIXTURE —
        # it would catch fake_capture (or anything else this test calls)
        # writing captures into %TEMP% instead of this test's own temp dir.
        self.assertEqual(
            len(list(temp_dir.glob("kestrel-qoder-*.png"))), temp_before)
        # Review Finding 2, positive control: this run reached no real side
        # effect, and it left no monitor thread behind.
        self.assertEqual(_floor_trips, [])
        self.assertEqual(_live_monitor_threads(), [])

    def test_guard_is_held_while_a_delegation_is_running(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "task_ledger.json"
        ledger = task_ledger.TaskLedger(path)
        task = ledger.add_task("Fix parser")
        ledger.activate_task(task["id"])
        stop_event = threading.Event()
        monitors = []
        unblock = threading.Event()

        def cleanup_threads():
            unblock.set()
            for monitor in monitors:
                monitor.join(timeout=2)

        self.addCleanup(cleanup_threads)

        class Runtime:
            def request_approval(self, payload, **kwargs):
                return True

            def report_progress(self, text):
                pass

            def register_monitor(self, monitor):
                monitors.append(monitor)
                _live_monitors.append(monitor)

        agent._clear_turn_route()
        agent._set_task_runtime(ledger, lambda: None)
        agent._set_qoder_runtime(Runtime())
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        window = qd.QoderWindow(
            7, "AgentBot-qoder-workspace - Qoder IDE", "Qoder IDE.exe",
            0, 0, 100, 100)

        def blocked_run(self):
            unblock.wait(5)

        workspace = Path(temporary.name) / "AgentBot-qoder-workspace"
        with mock.patch.object(agent, "_current_stop_event",
                               return_value=stop_event), \
                mock.patch.object(agent, "note_tool_result"), \
                mock.patch.object(qd, "default_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "preflight_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "open_workspace_window",
                                  return_value=window), \
                mock.patch.object(qd, "submit_task_prompt",
                                  return_value=qd.SUCCESS_MESSAGE), \
                mock.patch.object(qm.QoderMonitor, "_run", blocked_run):
            result = agent.execute_tool({
                "tool": "delegate_task",
                "input": {"task_title": "Fix parser",
                          "goal": "Run parser tests"},
            })

            self.assertIn("Monitoring started", result)
            self.assertEqual(len(monitors), 1)
            self.assertTrue(monitors[0].is_alive())
            self.assertTrue(qd._task_delegation_is_active())
            with self.assertRaises(qd.DelegateError):
                qd.begin_task_delegation()
            self.assertEqual(len(ledger.list_delegations()), 1)
            self.assertEqual(ledger.get_delegation(task["id"])["status"],
                             "running")
            self.assertEqual(ledger.list_tasks()[0]["status"], "active")
            monitors[0].release_guard()
            self.assertFalse(qd._task_delegation_is_active())
            # The stubbed _run must not touch capture or the vision call, so the
            # module floor stays untripped even though this monitor is alive
            # while the assertions run.
            self.assertEqual(_floor_trips, [])


class SetupCancellationTests(unittest.TestCase):
    """F1 — a Stop or a latched kill switch must bind post-approval setup."""

    def setUp(self):
        previous = qd._task_delegation_active
        qd._task_delegation_active = False
        self.addCleanup(setattr, qd, "_task_delegation_active", previous)
        _floor_trips.clear()

    def _delegate_with_setup_abort(self, *, preflight=None, opener=None,
                                   stop_event=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "task_ledger.json"
        ledger = task_ledger.TaskLedger(path)
        task = ledger.add_task("Fix parser")
        ledger.activate_task(task["id"])
        if stop_event is None:
            stop_event = threading.Event()
        self.stop_event = stop_event
        os_calls = []

        class Runtime:
            def request_approval(self, payload, **kwargs):
                return True

            def report_progress(self, text):
                pass

            def register_monitor(self, monitor):
                _live_monitors.append(monitor)

        agent._clear_turn_route()
        agent._set_task_runtime(ledger, lambda: None)
        agent._set_qoder_runtime(Runtime())
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)

        class SetupOS:
            def kill_switch_active(self):
                return False

        sentinel = SetupOS()

        def record_os():
            os_calls.append(sentinel)
            return sentinel

        workspace = Path(temporary.name) / "AgentBot-qoder-workspace"
        with mock.patch.object(agent, "_current_stop_event",
                               return_value=stop_event), \
                mock.patch.object(agent, "note_tool_result"), \
                mock.patch.object(agent, "_os_control_module", record_os), \
                mock.patch.object(qd, "default_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "preflight_workspace",
                                  side_effect=preflight,
                                  return_value=workspace) as pre, \
                mock.patch.object(qd, "open_workspace_window",
                                  side_effect=opener) as open_window, \
                mock.patch.object(qd, "submit_task_prompt") as submit, \
                mock.patch.object(agent, "describe_image") as describe:
            result = agent.execute_tool({
                "tool": "delegate_task",
                "input": {"task_title": "Fix parser",
                          "goal": "Run parser tests"},
            })
        self.submitted = submit.called
        self.described = describe.called
        self.pre = pre
        self.open_window = open_window
        self.os_calls = os_calls
        self.sentinel = sentinel
        record = ledger.list_delegations().get(task["id"])
        return result, record, ledger, task["id"]

    def test_stop_during_preflight_finishes_cancelled_not_submit_failed(self):
        def preflight(*args, **kwargs):
            raise qd._Cancelled()

        result, record, ledger, _task_id = self._delegate_with_setup_abort(
            preflight=preflight)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "SETUP_CANCELLED")
        self.assertNotEqual(record["error"], "SUBMIT_FAILED")
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertIn("Qoder IDE was not launched", result)
        self.assertFalse(self.submitted)
        self.assertFalse(self.described)
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(_floor_trips, [])

    def test_kill_switch_during_preflight_is_cancelled_and_reaches_os_module(self):
        def preflight(*args, **kwargs):
            raise qd._Aborted()

        result, record, _ledger, _task_id = self._delegate_with_setup_abort(
            preflight=preflight)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "SETUP_CANCELLED")
        self.assertIn("kill switch", result.casefold())
        # The preflight call must be handed the OS module and the stop event,
        # and the abort must stop the chain before any IDE launch is attempted.
        self.assertIn("os_module", self.pre.call_args.kwargs)
        self.assertIn("stop_event", self.pre.call_args.kwargs)
        self.assertIs(self.pre.call_args.kwargs["os_module"], self.sentinel)
        # Presence is not enough: passing stop_event=None would satisfy it and
        # leave a real Stop unable to cancel a real setup.
        self.assertIs(
            self.pre.call_args.kwargs["stop_event"], self.stop_event)
        self.open_window.assert_not_called()
        self.assertTrue(self.os_calls)

    def test_stop_after_the_launch_reports_a_may_be_open_window(self):
        aborted = qd._Cancelled()
        aborted.window_may_exist = True

        def opener(*args, **kwargs):
            raise aborted

        result, record, _ledger, _task_id = self._delegate_with_setup_abort(
            opener=opener)
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], "SETUP_CANCELLED_QODER_MAY_CONTINUE")
        self.assertIn("may already be open", result)
        self.assertNotEqual(record["error"], "SUBMIT_FAILED")
        self.assertIn("os_module", self.open_window.call_args.kwargs)
        self.assertIn("stop_event", self.open_window.call_args.kwargs)
        self.assertIs(
            self.open_window.call_args.kwargs["os_module"], self.sentinel)
        self.assertIs(
            self.open_window.call_args.kwargs["stop_event"], self.stop_event)

    def test_a_pre_existing_stop_still_short_circuits_before_setup(self):
        stop_event = threading.Event()
        stop_event.set()
        result, _record, ledger, task_id = self._delegate_with_setup_abort(
            preflight=lambda *a, **k: self.fail("setup must not run after a stop"),
            stop_event=stop_event)
        self.assertIn("before Qoder delegation started", result)
        self.assertNotIn(task_id, ledger.list_delegations())


class MonitorKillSwitchWiringTests(unittest.TestCase):
    """F2 — delegate_task must hand the monitor a non-GUI kill-switch probe."""

    def setUp(self):
        previous = qd._task_delegation_active
        qd._task_delegation_active = False
        self.addCleanup(setattr, qd, "_task_delegation_active", previous)
        _floor_trips.clear()

    def _start_monitor(self, os_module):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        ledger = task_ledger.TaskLedger(Path(temporary.name) / "task_ledger.json")
        task = ledger.add_task("Fix parser")
        ledger.activate_task(task["id"])
        monitors = []

        class Runtime:
            def request_approval(self, payload, **kwargs):
                return True

            def report_progress(self, text):
                pass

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
        workspace = Path(temporary.name) / "AgentBot-qoder-workspace"
        with mock.patch.object(agent, "_current_stop_event",
                               return_value=threading.Event()), \
                mock.patch.object(agent, "note_tool_result"), \
                mock.patch.object(agent, "_os_control_module",
                                  return_value=os_module), \
                mock.patch.object(qd, "default_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "preflight_workspace",
                                  return_value=workspace), \
                mock.patch.object(qd, "open_workspace_window",
                                  return_value=window), \
                mock.patch.object(qd, "submit_task_prompt",
                                  return_value=qd.SUCCESS_MESSAGE), \
                mock.patch.object(qm.QoderMonitor, "start", lambda self: None):
            result = agent.execute_tool({
                "tool": "delegate_task",
                "input": {"task_title": "Fix parser",
                          "goal": "Run parser tests"},
            })
        self.assertEqual(len(monitors), 1)
        return result, monitors[0]

    def test_monitor_receives_the_os_module_kill_switch_probe(self):
        class Probed:
            @staticmethod
            def kill_switch_active():
                return True

        _result, monitor = self._start_monitor(Probed())
        self.assertIsNotNone(monitor.kill_active)
        self.assertIs(monitor.kill_active, Probed.kill_switch_active)
        self.assertTrue(monitor.kill_active())

    def test_monitor_survives_a_module_without_the_probe(self):
        class Unprobed:
            pass

        _result, monitor = self._start_monitor(Unprobed())
        self.assertIsNone(monitor.kill_active)

    def test_capture_closure_passes_the_os_module(self):
        # F3: the production capture closure must hand the guard its os_module.
        class Probed:
            @staticmethod
            def kill_switch_active():
                return False

        seen = []

        def recorder(workspace, **kwargs):
            seen.append(kwargs)
            return "C:/fake/kestrel-qoder-shot.png"

        with mock.patch.object(qd, "capture_workspace_window",
                               side_effect=recorder):
            probe = Probed()
            _result, monitor = self._start_monitor(probe)
            path = monitor.capture()
        self.assertEqual(path, "C:/fake/kestrel-qoder-shot.png")
        self.assertEqual(len(seen), 1)
        self.assertIs(seen[0]["os_module"], probe)

    def test_latched_switch_stops_a_monitor_no_qt_object_ever_saw(self):
        # The real defect: the GUI never got monitor_started, so stop_event was
        # never set. The probe alone must end the run before the next paid call.
        class Probed:
            @staticmethod
            def kill_switch_active():
                return True

        _result, monitor = self._start_monitor(Probed())
        self.assertFalse(monitor.stop_event.is_set())
        self.assertTrue(monitor._check_cancelled())
        self.assertIs(monitor.kill_active, Probed.kill_switch_active)


if __name__ == "__main__":
    unittest.main()
