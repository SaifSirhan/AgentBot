"""End-to-end Task Master delegation tests over the headless runner.

These cases drive the real ``agent.delegate_task`` body: the real
``qoder_delegate.preflight_delegation`` wrapper, the real
``qoder_monitor.QoderMonitor``, and the real supervisor thread. Only the
boundaries that cost money or touch the machine are substituted --
``qoder_runner.run_task`` (which spawns ``qodercli``) and the two shell probes
inside preflight.
"""
import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import config
import qoder_delegate as qd
import qoder_monitor as qm
import qoder_runner as qr
import task_ledger

# A 40-character pin, the shape task_ledger expects of base_commit.
BASE_COMMIT = "340ff99d1c7b4e0a9f6e2d5c8b1a0f3e6d9c2b5a"
CLI_PATH = "C:/Users/tester/.qoder/bin/qodercli/qodercli.exe"
# The unpatched function, kept so one test can run its real body against an
# injected `git` and prove the card shows a rev-parse output, not a literal.
REAL_BASE_COMMIT = qd.workspace_base_commit

# The real AgentMemory root, read before setUpModule redirects it, so the
# isolation test can assert nothing new was created under it. Reading it here
# cannot itself damage the store: config.memory_dir() only creates the root,
# which importing agent already does through its module-level SKILLS_DIR.
REAL_MEMORY_DIR = config.memory_dir()

# ---------------------------------------------------------------------------
# Test-safety floor (review Finding 2)
# ---------------------------------------------------------------------------
# The monitor is a daemon thread. If one ever outlives the test that started
# it, that test's patches unwind and the thread is free to reach the REAL
# qoder_runner.run_task (which spawns qodercli with bypass_permissions and
# spends the user's model credits) and the REAL agent.describe_image (a paid
# vision call). A test must not be able to spend money or launch a child on its
# own failure path.
#
# These module-scoped stubs sit UNDER every per-test patch, so no single test
# can unwind them: an escaped thread hits a raising stub instead. _live_monitors
# lets tearDownModule stop and join a leaked monitor while the floor is still
# installed, so the floor is not released onto a running thread.
FLOOR_TRIP = "TEST SAFETY FLOOR: unpatched production side effect reached"
_floor_trips = []
_live_monitors = []
_safety_stack = None
_module_memory_dir = None


def _trip(name, args, kwargs):
    _floor_trips.append((name, args, kwargs))
    # Loud on purpose: the monitor swallows ledger and runner exceptions, so a
    # leaked thread's trip would otherwise leave no trace in the run log.
    print(f"{FLOOR_TRIP}: {name}{args!r}", file=sys.stderr, flush=True)
    raise AssertionError(FLOOR_TRIP)


def _floor_run_task(*args, **kwargs):
    _trip("qr.run_task", args, kwargs)


def _floor_describe_image(*args, **kwargs):
    _trip("agent.describe_image", args, kwargs)


def _floor_native_reply(*args, **kwargs):
    _trip("paid model call", args, kwargs)


def setUpModule():
    global _safety_stack, _module_memory_dir
    _floor_trips.clear()
    _live_monitors.clear()
    _safety_stack = contextlib.ExitStack()
    # Every case in this suite runs with the memory dir pointed at a temp, and
    # the redirect sits on the module floor for the same reason the stubs do:
    # a monitor thread that outlives its test must not reach the user's real
    # %LOCALAPPDATA%\Kestrel\AgentMemory.
    _module_memory_dir = tempfile.mkdtemp(prefix="kestrel_test_memory_")
    _safety_stack.enter_context(mock.patch.object(
        config, "memory_dir", return_value=_module_memory_dir))
    _safety_stack.enter_context(mock.patch.object(
        qr, "run_task", side_effect=_floor_run_task))
    _safety_stack.enter_context(mock.patch.object(
        agent, "describe_image", side_effect=_floor_describe_image))
    _safety_stack.enter_context(mock.patch.object(
        agent, "_call_deepseek_native", side_effect=_floor_native_reply))
    _safety_stack.enter_context(mock.patch.object(
        agent, "_autonomous_native_reply", side_effect=_floor_native_reply))


def tearDownModule():
    global _safety_stack, _module_memory_dir
    leaked = []
    trips = []
    try:
        for monitor in list(_live_monitors):
            if monitor.is_alive():
                # stop() sets the monitor's own stop_event, which is what both
                # the GUI Stop path and the runner's poll loop watch.
                monitor.stop()
                monitor.join(timeout=5)
            if monitor.is_alive():
                leaked.append(monitor._thread.name)
        trips = list(_floor_trips)
    finally:
        if _safety_stack is not None:
            _safety_stack.close()
            _safety_stack = None
        if _module_memory_dir is not None:
            shutil.rmtree(_module_memory_dir, ignore_errors=True)
            _module_memory_dir = None
    if leaked:
        raise AssertionError(f"{FLOOR_TRIP}: live monitor thread(s) {leaked}")
    if trips:
        raise AssertionError(
            f"{FLOOR_TRIP}: {len(trips)} unpatched call(s) reached, "
            f"first was {trips[0][0]}")


def _live_monitor_threads():
    return [t.name for t in threading.enumerate()
            if t.name.startswith("qoder-monitor-")]


def run_outcome(**overrides):
    base = dict(status="completed", exit_code=0, num_turns=6,
                session_id="8f2c1d", changed_files=("parser.py",),
                diff_stat=" 1 file changed, 2 insertions(+)",
                verify_exit=None, result_text="Done.", failure_reason=None)
    base.update(overrides)
    return qr.RunOutcome(**base)


class StubRun:
    """The substituted qoder_runner.run_task; records what it was handed."""

    def __init__(self, outcome=None, raises=None, block=None):
        self.outcome = outcome if outcome is not None else run_outcome()
        self.raises = raises
        self.block = block
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append(kwargs)
        stop = kwargs.get("stop_event")
        if self.block is not None:
            # Mimic run_task's poll loop: come back when either the test lets go
            # or the caller's stop event is set. A stub that ignored the stop
            # event would make every cancellation case a timeout race.
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if self.block.is_set():
                    break
                if stop is not None and stop.is_set():
                    break
                time.sleep(0.01)
            else:
                raise AssertionError("the stubbed run never saw stop or release")
        if self.raises is not None:
            raise self.raises
        return self.outcome


class DelegationFixture(unittest.TestCase):
    """Shared scaffolding: real preflight wrapper, real monitor, stubbed run."""

    class SentinelOS:
        latched = False

        @staticmethod
        def kill_switch_active():
            return DelegationFixture.SentinelOS.latched

    def setUp(self):
        previous = qd._task_delegation_active
        qd._task_delegation_active = False
        self.addCleanup(setattr, qd, "_task_delegation_active", previous)
        self.addCleanup(setattr, self.SentinelOS, "latched", False)
        _floor_trips.clear()
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        self.task = self.ledger.add_task("Fix parser")
        self.ledger.activate_task(self.task["id"])
        self.workspace = Path(temporary.name) / "AgentBot-qoder-workspace"
        self.stop_event = threading.Event()
        self.approvals = []
        self.progress = []
        self.monitors = []
        self.os_calls = []
        self.pre_calls = []
        self.pin_calls = []
        self.git_calls = []
        self.cli_calls = []
        self.sentinel = self.SentinelOS()
        self.run = StubRun()

        class Runtime:
            def request_approval(runtime, payload, **kwargs):
                self.approvals.append((payload, kwargs))
                return True

            def report_progress(runtime, text):
                self.progress.append(text)

            def register_monitor(runtime, monitor):
                self.monitors.append(monitor)
                _live_monitors.append(monitor)

        self.runtime = Runtime()
        agent._clear_turn_route()
        agent._set_task_runtime(self.ledger, lambda: None)
        agent._set_qoder_runtime(self.runtime)
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        for name, value in (("GROUP_MODE", False),
                            ("note_tool_result", mock.Mock())):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    # -- the seams around preflight ----------------------------------------

    def _preflight_workspace(self, *args, **kwargs):
        self.pre_calls.append((args, kwargs))
        if self._preflight is not None:
            return self._preflight(*args, **kwargs)
        return self.workspace

    def _base_commit(self, workspace, **kwargs):
        self.pin_calls.append(workspace)
        if self._pin is not None:
            return self._pin(workspace, **kwargs)
        return BASE_COMMIT

    def _assert_cli(self, env=None, **kwargs):
        self.cli_calls.append(env)
        if self._cli is not None:
            return self._cli(env, **kwargs)
        return CLI_PATH

    def patches(self, *, run=None, preflight=None, base_commit=None,
                cli=None, monitor_start=None):
        """Patch only the machine boundaries; leave preflight_delegation real."""
        self._preflight = preflight
        self._pin = base_commit
        self._cli = cli
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            agent, "_current_stop_event", return_value=self.stop_event))
        stack.enter_context(mock.patch.object(
            agent, "_os_control_module",
            side_effect=lambda: self.os_calls.append(self.sentinel)
            or self.sentinel))
        stack.enter_context(mock.patch.object(
            qd, "default_workspace", return_value=self.workspace))
        stack.enter_context(mock.patch.object(
            qd, "preflight_workspace", side_effect=self._preflight_workspace,
            return_value=self.workspace))
        stack.enter_context(mock.patch.object(
            qd, "workspace_base_commit", side_effect=self._base_commit,
            return_value=BASE_COMMIT))
        stack.enter_context(mock.patch.object(
            qd, "assert_cli_ready", side_effect=self._assert_cli,
            return_value=CLI_PATH))
        stack.enter_context(mock.patch.object(
            qr, "run_task",
            side_effect=run if run is not None else self.run))
        if monitor_start is not None:
            stack.enter_context(mock.patch.object(
                qm.QoderMonitor, "start", monitor_start))
        return stack

    def delegate(self, goal="Run parser tests", title="Fix parser",
                 verify_cmd=None):
        payload = {"task_title": title, "goal": goal}
        if verify_cmd is not None:
            payload["verify_cmd"] = verify_cmd
        return agent.execute_tool({"tool": "delegate_task", "input": payload})

    # -- bounded waiting, per the isolated-worker playbook ------------------

    def wait_for_thread(self, monitor, limit=5.0):
        deadline = time.monotonic() + limit
        while monitor.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(monitor.is_alive(), "the supervisor never finished")

    def wait_for_terminal(self, limit=5.0):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            status = self.ledger.get_delegation(self.task["id"])["status"]
            if status not in ("starting", "running"):
                return status
            time.sleep(0.01)
        self.fail("the delegation never reached a terminal status")


class HeadlessPathTests(DelegationFixture):
    """The real construction path: no fake monitor stands in the middle."""

    def test_delegate_task_builds_a_working_monitor_and_runs_it(self):
        # This is the stranded-caller guard. agent.py used to hand the monitor
        # seven positional arguments; the reordered signature bound
        # runtime.report_progress into release_guard and raised TypeError, which
        # delegate_task's broad handler swallowed into a terminal record with no
        # run ever started. Only driving the REAL QoderMonitor can see that,
        # because a fake monitor accepts whatever it is given.
        with self.patches() as stack:
            result = self.delegate()
            self.assertEqual(len(self.monitors), 1,
                             "QoderMonitor was never registered: agent.py "
                             "swallowed its construction error")
            monitor = self.monitors[0]
            self.assertEqual(self.wait_for_terminal(), "completed")
            self.wait_for_thread(monitor)

        self.assertIn("headless Qoder run", result)
        # The call really did bind by name.
        self.assertIsInstance(monitor, qm.QoderMonitor)
        self.assertEqual(monitor.progress, self.runtime.report_progress)
        self.assertNotEqual(monitor.release_guard,
                            self.runtime.report_progress)
        self.assertTrue(callable(monitor.release_guard))
        # R3's anchor: the pin preflight established, not a null.
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["base_commit"], BASE_COMMIT)
        self.assertEqual(record["session_id"], "8f2c1d")
        self.assertEqual(record["num_turns"], 6)
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["status"], "completed")
        self.assertIn("1 file changed", record["last_observation"])
        self.assertIsNotNone(record["finished_at"])
        self.assertTrue(any(line.startswith("Qoder: ")
                            for line in self.progress), self.progress)
        self.assertEqual(self.ledger.list_tasks()[0]["status"], "active")
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(_floor_trips, [])
        self.assertEqual(_live_monitor_threads(), [])

    def test_the_goal_text_stays_out_of_the_record(self):
        with self.patches() as stack:
            self.delegate(goal="Run parser tests")
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)
        self.assertIn(hashlib.sha256(b"Run parser tests").hexdigest(), raw)

    def test_the_pinned_facts_reach_the_runner(self):
        with self.patches() as stack:
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        self.assertEqual(len(self.run.calls), 1)
        kwargs = self.run.calls[0]
        self.assertEqual(kwargs["workspace"], self.workspace)
        self.assertEqual(kwargs["base_commit"], BASE_COMMIT)
        self.assertEqual(kwargs["cli"], CLI_PATH)
        self.assertIs(kwargs["stop_event"], self.stop_event)
        self.assertTrue(callable(kwargs["kill_active"]))
        self.assertEqual(kwargs["poll"], qm.KILL_POLL_SECONDS)
        self.assertEqual(kwargs["timeout"], qm.MAX_DURATION_SECONDS)
        self.assertIn("Run parser tests", kwargs["task"])
        # env is deliberately absent: run_task defaults to the real parent
        # environment, and the runner's own allowlist holds empty values, which
        # would make resolve_cli refuse with "USERPROFILE is unset".
        self.assertNotIn("env", kwargs)
        # Task 7 reverses the deferral this line used to pin: ``verify_cmd`` is
        # now a declared ``run_task`` argument that ``delegate_task`` always
        # passes. Asserted positively and by value. This fixture's ``delegate()``
        # supplies no command, so the specific expected value is ``None`` --
        # ``agent.py`` maps an absent command to ``None`` rather than omitting the
        # key, which is what keeps ``decide_status`` able to tell "no command"
        # apart from "command not threaded". The content-carrying leg is owned by
        # ``tests/test_qoder_delegate.VerifyCmdPlumbingTests``.
        self.assertIn("verify_cmd", kwargs)
        self.assertIsNone(kwargs["verify_cmd"])
        # The prompt and the kwargs must agree: with no command there must be no
        # "run this to prove it" line asking for output nobody will check.
        self.assertNotIn("Run this to prove the work", kwargs["task"])

    def test_the_billed_tier_is_read_from_config_on_every_run(self):
        # A delegation spends Qoder credits, so the tier it runs on has to be a
        # value the human can change without editing the code that spawns it.
        def peek(key, default=""):
            return "Efficient" if key == "QODER_MODEL" else default

        with self.patches():
            with mock.patch.object(config, "get", side_effect=peek):
                self.delegate()
                self.wait_for_terminal()
                self.wait_for_thread(self.monitors[0])
        self.assertEqual(self.run.calls[0]["model"], "Efficient")

    def test_an_unconfigured_tier_reaches_the_runner_as_blank(self):
        # Blank is the answer, not a missing key: the runner turns a blank into
        # no -m flag, which is how the CLI's own default keeps working.
        with self.patches():
            with mock.patch.object(config, "get", return_value=""):
                self.delegate()
                self.wait_for_terminal()
                self.wait_for_thread(self.monitors[0])
        self.assertEqual(self.run.calls[0]["model"], "")

    def test_a_refusal_names_the_gate_that_denied_it(self):
        # The live failure was unattributable because every denial — a gate that
        # never drew a card, an expired countdown, a pressed Deny — returned the
        # same sentence. The window writes the cause on the nested decision
        # channel and the tool result has to carry it out.
        def refuse(payload, **kwargs):
            payload["decision"]["reason"] = (
                "no agent turn was running, so no card was shown")
            return False

        self.runtime.request_approval = refuse
        with self.patches():
            result = self.delegate()
        self.assertIn("no agent turn was running", result)
        self.assertIn("nothing was submitted", result)
        self.assertEqual(self.ledger.list_delegations(), {})

    def test_a_bridge_that_never_answered_says_so(self):
        def refuse(payload, **kwargs):
            return False

        self.runtime.request_approval = refuse
        with self.patches():
            result = self.delegate()
        self.assertIn("no approval card answered", result)
        self.assertEqual(self.ledger.list_delegations(), {})

    def test_the_approved_verify_cmd_is_stored_on_the_start_leg(self):
        # Ruling AM: delegate_task already reads the human-approved command off
        # the nested ref and hands it to the runner, but the ledger start leg
        # hardcoded null, so a finished record could claim verify_exit 0 with no
        # evidence a human approved any check. The edited value is what must
        # land, because the ref is the one shape surviving the bridge's shallow
        # copy.
        proposed = "python -m unittest tests.test_widget"
        edited = "python -m compileall ."

        def approve(payload, **kwargs):
            self.approvals.append((payload, kwargs))
            payload["verify_cmd_ref"]["verify_cmd"] = edited
            return True

        self.runtime.request_approval = approve
        with self.patches() as stack:
            result = self.delegate(verify_cmd=proposed)
            self.assertEqual(self.wait_for_terminal(), "completed")
            self.wait_for_thread(self.monitors[0])
        self.assertIn("headless Qoder run", result)
        self.assertEqual(len(self.approvals), 1)
        payload, _kwargs = self.approvals[0]
        self.assertEqual(payload["verify_cmd"], proposed)
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["verify_cmd"], edited)
        self.assertNotEqual(record["verify_cmd"], proposed)
        self.assertEqual(set(record), set(task_ledger.DELEGATION_KEYS))
        on_disk = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(
            on_disk["delegations"][self.task["id"]]["verify_cmd"], edited)
        # The same value reaches the runner, so the record describes the check
        # that actually ran.
        self.assertEqual(len(self.run.calls), 1)
        self.assertEqual(self.run.calls[0]["verify_cmd"], edited)

    def test_an_unedited_verify_cmd_still_reaches_the_record(self):
        with self.patches() as stack:
            self.delegate(verify_cmd="python -m unittest tests.test_parser")
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(
            record["verify_cmd"], "python -m unittest tests.test_parser")

    def test_the_kill_probe_reaches_the_monitor_and_the_run(self):
        with self.patches() as stack:
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        monitor = self.monitors[0]
        self.assertIs(monitor.kill_active, self.SentinelOS.kill_switch_active)
        self.assertEqual(len(self.os_calls), 1)
        self.assertEqual(len(self.cli_calls), 1)
        # preflight_delegation is handed os_module and stop_event, and forwards
        # both to the workspace leg.
        self.assertEqual(self.pre_calls[0][1]["os_module"], self.sentinel)
        self.assertIs(self.pre_calls[0][1]["stop_event"], self.stop_event)
        self.assertTrue(callable(self.run.calls[0]["kill_active"]))

    def test_delegate_task_returns_while_the_run_is_still_going(self):
        unblock = threading.Event()
        self.addCleanup(unblock.set)
        self.run = StubRun(block=unblock)
        with self.patches(run=self.run) as stack:
            started = time.monotonic()
            result = self.delegate()
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 2.0,
                            "delegate_task blocked on the supervised run")
            self.assertIn("headless Qoder run", result)
            self.assertEqual(len(self.monitors), 1)
            self.assertTrue(self.monitors[0].is_alive())
            self.assertTrue(qd._task_delegation_is_active())
            self.assertEqual(
                self.ledger.get_delegation(self.task["id"])["status"],
                "running")
            unblock.set()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        self.assertFalse(qd._task_delegation_is_active())

    def test_a_thread_killed_mid_run_still_frees_the_guard_for_the_next_one(self):
        # Ruling X's blocking failure mode: if the thread died without releasing,
        # begin_task_delegation would refuse every future delegation.
        unblock = threading.Event()
        self.addCleanup(unblock.set)
        self.run = StubRun(block=unblock, outcome=run_outcome(status="cancelled"))
        with self.patches(run=self.run) as stack:
            self.delegate()
            monitor = self.monitors[0]
            while not self.run.calls:
                time.sleep(0.01)
            self.assertTrue(monitor.is_alive())
            self.assertTrue(qd._task_delegation_is_active())
            monitor.stop()
            self.assertEqual(self.wait_for_terminal(), "cancelled")
            self.wait_for_thread(monitor)
            self.assertEqual(self.monitors[0]._thread.name,
                             f"qoder-monitor-{self.task['id']}")
        self.assertFalse(qd._task_delegation_is_active())
        # The proof: a second delegation starts, runs and finishes. It must
        # arrive with a FRESH stop event: the kill in the first leg was
        # monitor.stop(), which sets the very event the patched
        # _current_stop_event hands back, and delegate_task refuses a turn whose
        # stop is already set ("ABORTED: stop was requested before Qoder
        # delegation started.", agent.py:6087) — a refusal that lands before
        # begin_task_delegation, before the record, and before any run exists,
        # so it is honest. In production the next turn gets a new event
        # (_STOP = threading.local(), agent.py:1278); the simulated next turn
        # must model that, or the test proves stop leaks refuse everything
        # rather than proving the guard was freed.
        self.stop_event = threading.Event()
        with self.patches(run=StubRun(outcome=run_outcome(status="failed"))) \
                as stack:
            result = self.delegate()
            self.assertIn("headless Qoder run", result)
            self.assertEqual(self.wait_for_terminal(), "failed")
            self.wait_for_thread(self.monitors[1])
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(_floor_trips, [])

    def test_a_spawn_failure_is_recorded_as_failed(self):
        self.run = StubRun(raises=qr.RunnerError(
            f"{qr.SPAWN_FAILED}: Qoder CLI not found"))
        with self.patches(run=self.run) as stack:
            self.delegate()
            self.assertEqual(self.wait_for_terminal(), "failed")
            self.wait_for_thread(self.monitors[0])
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["error"], qr.SPAWN_FAILED)
        self.assertIn(qr.SPAWN_FAILED, record["last_observation"])
        self.assertFalse(qd._task_delegation_is_active())

    def test_a_refused_ledger_write_is_visible_in_progress(self):
        def refuse(*_args, **_kwargs):
            raise ValueError("the ledger is refusing")

        with self.patches() as stack, mock.patch.object(
                self.ledger, "finish_delegation", refuse):
            self.delegate()
            self.wait_for_thread(self.monitors[0])
        self.assertTrue(any("Ledger" in line for line in self.progress),
                        self.progress)
        self.assertEqual(
            self.ledger.get_delegation(self.task["id"])["status"], "running")
        self.assertFalse(qd._task_delegation_is_active())

    def test_no_process_is_created_before_the_run_boundary(self):
        # Preflight is where R5 refuses, and every refusal has to land before a
        # child exists. Nothing here may spawn: run_task is substituted and the
        # real subprocess entry points are trapped for the whole call.
        spawned = []

        def spy_popen(*args, **kwargs):
            spawned.append(("Popen",) + tuple(str(a) for a in args))
            raise AssertionError("a process was created")

        def spy_run(*args, **kwargs):
            spawned.append(("run",) + tuple(str(a) for a in args))
            raise AssertionError("a subprocess ran")

        with self.patches() as stack, \
                mock.patch.object(subprocess, "Popen", spy_popen), \
                mock.patch.object(subprocess, "run", spy_run):
            self.delegate()
            self.assertEqual(self.wait_for_terminal(), "completed")
            self.wait_for_thread(self.monitors[0])
        self.assertEqual(spawned, [])
        self.assertEqual(len(self.run.calls), 1)

    def test_the_cli_refusal_lands_before_any_run(self):
        # R5(c) was dead code while delegate_task called the narrower
        # preflight_workspace; this proves the switch is live.
        def refuse_cli(*_args, **_kwargs):
            raise qd.DelegateError(
                f"{qd.CLI_MISSING}: the pinned Qoder CLI is not resolvable here")

        with self.patches(cli=refuse_cli) as stack:
            result = self.delegate()
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn(qd.CLI_MISSING, result)
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.monitors, [])
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(_floor_trips, [])

    def test_a_missing_base_commit_refuses_before_the_record_opens(self):
        def no_pin(*_args, **_kwargs):
            raise qd.DelegateError("not a git worktree")

        with self.patches(base_commit=no_pin) as stack:
            result = self.delegate()
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.run.calls, [])
        self.assertFalse(qd._task_delegation_is_active())

    def test_previous_unobserved_still_reaches_the_approval_card(self):
        # R1's reason the status exists: a user approving a run after an
        # unobserved one has to be told.
        first = self.ledger.start_delegation(
            self.task["id"], str(self.workspace), "a" * 64, 10, BASE_COMMIT)
        self.ledger.finish_delegation(
            self.task["id"], "unobserved", "Monitoring limit reached.",
            qm.MONITOR_ERROR)
        self.assertEqual(first["base_commit"], BASE_COMMIT)
        with self.patches() as stack:
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        self.assertEqual(len(self.approvals), 1)
        payload, kwargs = self.approvals[0]
        self.assertTrue(payload["previous_unobserved"])
        self.assertIn("may still be running", payload["warning"])
        self.assertEqual(kwargs, {"timeout": 180})
        # Same reversal as test_the_pinned_facts_reach_the_runner, on the card
        # side: ``verify_cmd`` is now a declared approval-payload field. The
        # unobserved warning must not swallow it. Asserted by value: an absent
        # command reaches the card as empty text, never as a missing key and
        # never as ``None`` (the card renders a text field). The nested
        # ``verify_cmd_ref`` is the mutable dict that survives the bridge's
        # shallow copy, so it is pinned alongside the flat field it mirrors.
        self.assertIn("verify_cmd", payload)
        self.assertEqual(payload["verify_cmd"], "")
        self.assertEqual(payload["verify_cmd_ref"], {"verify_cmd": ""})

    def test_a_denied_approval_creates_no_record_and_no_run(self):
        self.runtime.request_approval = lambda payload, **kw: False
        missing = self.workspace.parent / "nowhere"
        with self.patches() as stack, mock.patch.object(
                qd, "default_workspace", return_value=missing):
            result = self.delegate()
        self.assertIn("refused", result)
        self.assertIn("nothing was submitted", result)
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.pre_calls, [])
        self.assertFalse(qd._task_delegation_is_active())


    def test_the_payload_shows_the_real_workspace_head(self):
        # The card is the human's only veto in headless mode, so the base commit
        # it prints must be the workspace's own `git rev-parse HEAD`, not the
        # "unknown" a None degrades to. The real workspace_base_commit body runs
        # here; only its injectable `git` seam is substituted, so the value is
        # literally that command's stripped output.
        head = "d1a2f3c4b5e60718293a4b5c6d7e8f90a1b2c3d4"

        def fake_git(workspace, *args):
            self.git_calls.append((workspace, args))
            return f"  {head}\n"

        def read_head(workspace, **kwargs):
            return REAL_BASE_COMMIT(workspace, git=fake_git)

        with self.patches() as stack, mock.patch.object(
                qd, "workspace_base_commit", side_effect=read_head):
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        payload, _kwargs = self.approvals[0]
        self.assertRegex(payload["base_commit"], r"^[0-9a-f]{40}$")
        self.assertEqual(payload["base_commit"], head)
        self.assertNotIn("unknown", payload["base_commit"])
        self.assertIn((self.workspace, ("rev-parse", "HEAD")), self.git_calls)
        self.assertEqual(
            self.ledger.get_delegation(self.task["id"])["base_commit"], head)

    def test_the_card_base_and_the_runner_pin_are_separate_reads(self):
        # Two reads, on purpose: the card must state what the human approved
        # BEFORE preflight runs, and the runner must use what preflight pinned
        # AFTER. If they disagree, HEAD moved while the card was open, and the
        # approval no longer describes the run about to happen.
        def divergent(workspace, **kwargs):
            return "a" * 40 if len(self.pin_calls) == 1 else BASE_COMMIT

        with self.patches(base_commit=divergent) as stack:
            result = self.delegate()
        self.assertEqual(len(self.pin_calls), 2,
                         "the displayed base and the pinned base must come "
                         "from separate reads")
        self.assertTrue(result.startswith("ERROR: Qoder delegation failed:"),
                        result)
        self.assertIn("moved while awaiting approval", result)
        self.assertIn("a" * 40, result)
        self.assertIn(BASE_COMMIT, result)
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.monitors, [])
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(_floor_trips, [])

    def test_the_record_base_matches_the_displayed_base_when_head_is_still(self):
        with self.patches() as stack:
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        payload, _kwargs = self.approvals[0]
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(payload["base_commit"], BASE_COMMIT)
        self.assertEqual(record["base_commit"], payload["base_commit"])
        self.assertEqual(self.pin_calls, [self.workspace, self.workspace])

    def test_a_base_commit_read_failure_never_reaches_the_card(self):
        # Item B refuses instead of degrading: a card that says "unknown" is not
        # a bargain the human can vet, so the refusal lands before the popup.
        def refuse(workspace, **kwargs):
            raise qd.DelegateError("not a git worktree")

        with self.patches(base_commit=refuse) as stack:
            result = self.delegate()
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("Could not read the Qoder workspace base commit", result)
        self.assertIn("nothing was submitted", result)
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertFalse(qd._task_delegation_is_active())


    def test_the_real_payload_carries_no_ide_route_language(self):
        # The card sweeps its rendered text for retired IDE-route wording, but the
        # text it renders comes from here. Sweeping the builder's own strings is
        # what stops the card test from passing against a hand-written payload
        # while production still advertises a keystroke route.
        with self.patches() as stack:
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        payload, _kwargs = self.approvals[0]
        rendered = "\n".join(
            str(value) for key, value in payload.items()
            if isinstance(value, str) and key != "goal")
        stale = rendered.casefold()
        for phrase in ("ctrl+l", "ctrl+v", "screenshot", "permission prompt",
                       "own permission"):
            self.assertNotIn(phrase, stale)
        # The bargain the card shows is real, not a placeholder: a 40-hex base and
        # a powers line that states the grant.
        self.assertRegex(payload["base_commit"], r"^[0-9a-f]{40}$")
        self.assertIn("without asking again", payload["powers"])

    def test_the_veto_window_has_one_source_and_is_long_enough(self):
        # Item C: the card's visible countdown and the bridge's wait are the same
        # bargain, so they must be one number. They used to agree at 60 by
        # coincidence, and 60 seconds is too short to read a powers line, weigh a
        # command and decide.
        with self.patches() as stack:
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        self.assertEqual(len(self.approvals), 1)
        payload, kwargs = self.approvals[0]
        self.assertEqual(payload["timeout_seconds"], 180)
        self.assertEqual(kwargs["timeout"], payload["timeout_seconds"])
        self.assertNotEqual(kwargs["timeout"], 60)

    def test_the_bridge_timeout_is_read_from_the_payload_not_a_literal(self):
        # The desync this item exists to kill: editing one number must not be able
        # to silently leave the other behind. A non-numeric marker can only reach
        # the bridge by being read back out of the same dict, so a surviving
        # literal fails here even if its value still matches.
        marker = object()
        build_payload = agent._qoder_approval_payload

        def with_marker(*args, **kwargs):
            payload = build_payload(*args, **kwargs)
            payload["timeout_seconds"] = marker
            return payload

        with self.patches() as stack, mock.patch.object(
                agent, "_qoder_approval_payload", side_effect=with_marker):
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        self.assertEqual(len(self.approvals), 1)
        payload, kwargs = self.approvals[0]
        self.assertIs(payload["timeout_seconds"], marker)
        self.assertIs(kwargs["timeout"], marker)


    def test_the_card_names_the_tier_the_run_bills(self):
        # Approval is the only veto on a spend, so the line the human reads has
        # to carry the tier the config asked for, not a silent default.
        def peek(key, default=""):
            return "Efficient" if key == "QODER_MODEL" else default

        with self.patches(), mock.patch.object(config, "get", side_effect=peek):
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        line = self.approvals[0][0]["model"]
        self.assertIn("Efficient", line)
        self.assertIn("credits", line)

    def test_an_unset_tier_is_named_as_the_cli_default_on_the_card(self):
        with self.patches(), mock.patch.object(config, "get", return_value=""):
            self.delegate()
            self.wait_for_terminal()
            self.wait_for_thread(self.monitors[0])
        self.assertIn("default", self.approvals[0][0]["model"])


class SetupCancellationTests(DelegationFixture):
    """F1 — a Stop or a latched kill switch must bind post-approval setup."""

    @staticmethod
    def cancelled(may_exist=False):
        exc = qd._Cancelled()
        if may_exist:
            exc.window_may_exist = True
        return exc

    def test_stop_during_preflight_finishes_cancelled_not_submit_failed(self):
        with self.patches(preflight=lambda *a, **k: (_ for _ in ()).throw(
                self.cancelled())) as stack:
            result = self.delegate()
        self.assertIsNone(self.ledger.list_delegations().get(self.task["id"]))
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertIn("was not launched", result)
        self.assertNotIn("SUBMIT_FAILED", result)
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.monitors, [])
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(_floor_trips, [])

    def test_kill_switch_during_preflight_is_cancelled_and_reaches_os_module(self):
        with self.patches(preflight=lambda *a, **k: (_ for _ in ()).throw(
                qd._Aborted())) as stack:
            result = self.delegate()
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertIn("kill switch", result.casefold())
        # The abort must reach the leg that can still prevent the spawn, and it
        # must be handed the real module and the real stop event: passing
        # stop_event=None would satisfy presence but not cancel anything.
        self.assertEqual(len(self.pre_calls), 1)
        self.assertIs(self.pre_calls[0][1]["os_module"], self.sentinel)
        self.assertIs(self.pre_calls[0][1]["stop_event"], self.stop_event)
        # Item B's card-side read is the one pin that runs; preflight_delegation
        # aborts in its workspace leg, before its own pin, so exactly one read is
        # the proof that leg was never reached.
        self.assertEqual(self.pin_calls, [self.workspace])
        self.assertEqual(self.cli_calls, [])
        self.assertEqual(self.run.calls, [])

    def test_a_stop_during_the_cli_probe_cancels_before_any_child(self):
        with self.patches(cli=lambda *a, **k: (_ for _ in ()).throw(
                self.cancelled())) as stack:
            result = self.delegate()
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertEqual(self.run.calls, [])
        self.assertEqual(self.monitors, [])
        self.assertFalse(qd._task_delegation_is_active())

    def test_a_stop_after_the_pin_cancels_before_the_record_opens(self):
        # The cancellation belongs on preflight's own pin (the second read), which
        # is the leg inside the post-approval guard. Item B's card-side read is
        # the first one and must succeed, or the test would be exercising the
        # pre-card refusal instead.
        def stop_at_preflight_pin(workspace, **kwargs):
            if len(self.pin_calls) > 1:
                raise self.cancelled()
            return BASE_COMMIT

        with self.patches(base_commit=stop_at_preflight_pin) as stack:
            result = self.delegate()
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(len(self.pin_calls), 2)
        self.assertEqual(len(self.pre_calls), 1)
        self.assertEqual(self.cli_calls, [])

    def test_a_pre_existing_stop_still_short_circuits_before_setup(self):
        self.stop_event.set()
        with self.patches(preflight=lambda *a, **k: self.fail(
                "setup must not run after a stop")) as stack:
            result = self.delegate()
        self.assertIn("before Qoder delegation started", result)
        self.assertNotIn(self.task["id"], self.ledger.list_delegations())
        self.assertEqual(self.pre_calls, [])


class MonitorWiringTests(DelegationFixture):
    """F2 — delegate_task must hand the monitor a non-GUI kill-switch probe."""

    def constructed(self, os_module=None, outcome=None):
        """Build the real monitor through the real call site, without running."""
        self.run = StubRun(outcome=outcome)
        sentinel = os_module or self.sentinel
        with self.patches(run=self.run, monitor_start=lambda self: None) as stack, \
                mock.patch.object(agent, "_os_control_module",
                                  return_value=sentinel):
            result = self.delegate()
        self.assertEqual(len(self.monitors), 1)
        return result, self.monitors[0]

    def test_monitor_receives_the_os_module_kill_switch_probe(self):
        # F2's property: the probe the monitor holds is the host module's own
        # callable, so the non-GUI route reaches the run. The switch must not be
        # latched while delegate_task sets up: preflight_delegation now aborts
        # on a latched switch by design (see the SetupCancellationTests), so the
        # probe starts open and the test latches it after construction — which
        # is also the real race: the switch fires on a monitor already running.
        class Probed:
            latched = False

            @staticmethod
            def kill_switch_active():
                return Probed.latched

        _result, monitor = self.constructed(Probed())
        Probed.latched = True
        self.assertIsNotNone(monitor.kill_active)
        self.assertIs(monitor.kill_active, Probed.kill_switch_active)
        self.assertTrue(monitor.kill_active())

    def test_monitor_survives_a_module_without_the_probe(self):
        class Unprobed:
            pass

        _result, monitor = self.constructed(Unprobed())
        self.assertIsNone(monitor.kill_active)
        self.assertEqual(self.monitors[0].goal, "Run parser tests")

    def test_the_monitor_has_no_capture_or_analysis_surface_left(self):
        _result, monitor = self.constructed()
        for name in ("capture", "analyze", "_check_capture"):
            self.assertFalse(hasattr(monitor, name), name)
        self.assertTrue(callable(monitor.run))
        self.assertEqual(list(inspect_signature_names(qm.QoderMonitor)), [
            "self", "ledger", "task_id", "goal", "stop_event", "run",
            "progress", "release_guard", "kill_active", "monotonic"])

    def test_a_latched_switch_stops_a_monitor_no_qt_object_ever_saw(self):
        # The real defect the non-GUI route exists for: the GUI never got
        # monitor_started, so stop_event was never set. The probe alone must end
        # the run, and the run closure must not be reached. Latched only after
        # construction for the same reason as the probe-identity test: a switch
        # already latched during setup is refused by preflight itself.
        class Probed:
            latched = False

            @staticmethod
            def kill_switch_active():
                return Probed.latched

        _result, monitor = self.constructed(Probed())
        Probed.latched = True
        self.assertFalse(monitor.stop_event.is_set())
        self.assertTrue(monitor._check_cancelled())
        self.assertIs(monitor.kill_active, Probed.kill_switch_active)
        # The gate ran before any run: the record took the kill-switch
        # cancellation with the "no process was created" observation, and the
        # thread's guard came back.
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"], qm.KILL_SWITCH_CANCELLED)
        self.assertIn("no process was created", record["last_observation"])
        self.assertEqual(self.run.calls, [])
        self.assertFalse(qd._task_delegation_is_active())

    def test_the_run_closure_hands_the_runner_the_pinned_target(self):
        _result, monitor = self.constructed()
        context = qm.SupervisorContext(
            stop_event=self.stop_event, kill_active=lambda: False,
            report=lambda text: None, timeout=qm.MAX_DURATION_SECONDS)
        # constructed()'s ExitStack has already unwound by now, so the only
        # qr.run_task in force is the module floor. Install the recording stub
        # for this test's own call instead of loosening the floor: the floor
        # must keep catching any thread that outlives its patches.
        with mock.patch.object(qr, "run_task", side_effect=self.run):
            returned = monitor.run(context)
        self.assertEqual(returned.status, "completed")
        kwargs = self.run.calls[-1]
        self.assertEqual(kwargs["base_commit"], BASE_COMMIT)
        self.assertEqual(kwargs["cli"], CLI_PATH)
        self.assertIs(kwargs["stop_event"], self.stop_event)
        # release_guard is begin_task_delegation's closure, not the
        # progress callback the old positional binding landed there.
        self.assertNotEqual(self.monitors[0].release_guard,
                            self.runtime.report_progress)
        self.assertTrue(callable(self.monitors[0].release_guard))


class StreamCaptureTests(DelegationFixture):
    """R-A: a delegated run must actually ask for its raw-stream recording.

    qoder_runner.run_task can write the child's stdout byte for byte to a
    raw_path, but only a caller that passes one gets the artifact; without it
    a failed run leaves nothing but the ledger's bounded observations. These
    cases assert on the recorded kwargs of the production call site -- the
    run() closure inside delegate_task -- with run_task still stubbed.
    """

    def completed_kwargs(self):
        """One full real delegation to completion; the stub's recorded kwargs."""
        with self.patches():
            self.delegate()
            self.assertEqual(self.wait_for_terminal(), "completed")
            self.wait_for_thread(self.monitors[0])
        self.assertEqual(len(self.run.calls), 1)
        kwargs = self.run.calls[0]
        self.assertIn("raw_path", kwargs,
                      "delegate_task hands run_task no raw_path at all: the "
                      "capture capability exists but nothing calls it")
        return kwargs

    def test_the_production_call_passes_a_capture_path(self):
        capture = Path(self.completed_kwargs()["raw_path"])
        self.assertEqual(capture.name, "latest.stream.jsonl")
        # Ruling 1: under config.memory_dir(), in a delegations subdirectory,
        # resolved at call time (the fixture's temp redirect is what this
        # assertion reads back).
        self.assertEqual(capture.parent,
                         Path(_module_memory_dir) / "delegations")

    def test_the_capture_is_never_inside_the_delegate_workspace(self):
        # Ruling 3: a recording under the delegate workspace would dirty that
        # checkout, and preflight_workspace refuses to delegate from a dirty
        # one -- so the capture would break the very next delegation.
        capture = Path(self.completed_kwargs()["raw_path"])
        self.assertFalse(capture.is_relative_to(Path(self.workspace)),
                         f"capture {capture} sits inside workspace "
                         f"{self.workspace}")

    def test_an_unpreparable_capture_directory_degrades_to_no_recording(self):
        # Ruling 4: run_task deliberately raises RunnerError on a raw_path it
        # cannot open, so the caller must prepare first and pass None when
        # preparation fails -- the run the user approved and paid for goes
        # through uncaptured rather than not at all.
        blocker = self.path.parent / "memory_not_a_directory"
        blocker.write_text("", encoding="utf-8")
        with mock.patch.object(config, "memory_dir",
                               return_value=str(blocker / "delegations")):
            kwargs = self.completed_kwargs()
        self.assertIsNone(kwargs["raw_path"])

    def test_the_real_memory_store_stays_untouched(self):
        # Non-negotiable isolation: a test that leaves a file in the user's
        # AgentMemory store is a defect even when it reports OK. Compared as a
        # before/after delta so a delegations dir left by a real production
        # run cannot make this lie in either direction.
        before = (set(os.listdir(REAL_MEMORY_DIR))
                  if os.path.isdir(REAL_MEMORY_DIR) else set())
        kwargs = self.completed_kwargs()
        self.assertIsNotNone(kwargs["raw_path"],
                             "the run asked for no capture, so this case "
                             "would pass vacuously")
        created = set(os.listdir(REAL_MEMORY_DIR)) - before
        self.assertNotIn("delegations", created)
        self.assertNotIn("latest.stream.jsonl", created)


def inspect_signature_names(cls):
    import inspect
    return list(inspect.signature(cls.__init__).parameters)


if __name__ == "__main__":
    unittest.main()
