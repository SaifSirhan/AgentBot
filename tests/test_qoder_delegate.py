"""Unit tests for the headless Qoder delegation contract.

Slice 4 retired the IDE route, so there is no screen capture, mouse movement,
keyboard input or clipboard access left in this path to fake. What is tested
here is the tool surface: the ``delegate_task`` input contract, the delegation
guard, the registration/routing facts, and the plumbing that carries
``verify_cmd`` to ``qoder_runner``. ``qr.run_task`` is patched wherever the run
closure is driven, so ``qodercli`` is never spawned.
Run: python -m unittest tests.test_qoder_delegate -v
Or:  python tests/test_qoder_delegate.py
"""
import inspect
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

os.environ.setdefault(
    "AGENTBOT_MOOD_FILE",
    os.path.join(tempfile.gettempdir(), "agentbot_test_mood.json"))

import agent
import autonomous_loop as autonomous_engine
import qoder_delegate as qd
import qoder_monitor as qm
import qoder_runner as qr
import task_ledger
from tool_registry import InputValidationError

root = Path(__file__).resolve().parent.parent
PIN = "340ff99d1c7b4e0a9f6e2d5c8b1a0f3e6d9c2b5a"
CLI_PATH = "C:/test/qodercli.exe"


class TaskDelegationGuardTests(unittest.TestCase):
    """The surviving half of the old ``QoderDelegateTests`` safety coverage.

    Step 6 deleted the IDE route, so every case that drove
    ``qd.delegate_to_qoder`` — window discovery, focus retries, clipboard
    save/restore, keyboard hotkeys, the ``mss`` crop — deleted with it: there is
    no keystroke or pixel left to mis-order. What that class existed to prove and
    what still exists is the *single-active-delegation* refusal, so it is
    retargeted here onto the surviving guard instead of being dropped.
    """

    def setUp(self):
        self.addCleanup(self._clear_guard)
        self._clear_guard()

    @staticmethod
    def _clear_guard():
        with qd._task_guard_lock:
            qd._task_delegation_active = False
            qd._task_guard_generation += 1

    def test_second_delegation_is_refused_while_one_is_running(self):
        # Was: while the guard was held, ``delegate_to_qoder`` returned an
        # "already running" string before touching the clipboard or keyboard.
        # Headless, the guard is claimed by ``begin_task_delegation``, which
        # raises rather than returning, and there is no clipboard/keyboard to
        # stay clean. The refusal itself is the surviving property.
        release = qd.begin_task_delegation()
        with self.assertRaisesRegex(qd.DelegateError, "already active"):
            qd.begin_task_delegation()
        self.assertTrue(qd._task_delegation_is_active())
        release()

    def test_delegation_can_be_claimed_again_after_release(self):
        release = qd.begin_task_delegation()
        release()
        self.assertFalse(qd._task_delegation_is_active())
        again = qd.begin_task_delegation()
        self.addCleanup(again)
        self.assertTrue(qd._task_delegation_is_active())


class DelegateTaskRegistrationTests(unittest.TestCase):
    """Registration, routing and manual-surface facts for ``delegate_task``.

    Retargeted from ``QoderToolRegistrationTests``, which asserted the same
    properties for ``delegate_to_qoder``. The ``prompt``/``goal`` aliasing cases
    retired with the raw two-argument signature: ``delegate_task`` takes one
    object, and object-input preservation is owned by
    ``tests/test_task_tools.QoderDelegationToolTests``.
    """

    def setUp(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        patcher = mock.patch.object(agent, "note_tool_result")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tool_is_registered_and_not_group_safe(self):
        self.assertIn("delegate_task", agent.VALID_TOOLS)
        self.assertNotIn("delegate_task", agent.SAFE_GROUP_TOOLS)
        self.assertIn("delegate_task", agent.TOOL_DESCRIPTIONS)
        self.assertIn("delegate_task", agent.OBJECT_INPUT_TOOLS)

    def test_router_selects_the_delegate_for_a_server_request(self):
        _, selected = agent._route_prompt(
            "build a complex website with a localhost server")
        self.assertIn("delegate_task", {tool.name for tool in selected})

    def test_autonomous_spec_advertises_the_object_contract(self):
        # The old case asserted '"prompt"' and '"goal"' in the spec text. The
        # surviving contract names task_title/goal/verify_cmd, and the spec is
        # rendered from the ToolSchema, so an assertion on "prompt" could only
        # ever be an assertion on the deleted signature.
        spec = agent._autonomous_tool_spec("delegate_task")
        self.assertIn("delegate", spec.lower())
        self.assertNotIn("delegate_to_qoder", spec)

    def test_the_standalone_delegate_skill_is_not_discovered(self):
        skill_ids = {
            skill.skill_id
            for skill in agent.get_skill_manager().list_skills()
        }
        self.assertNotIn("local:qoder_delegate", skill_ids)
        # skills/qoder_delegate/SKILL.md is deleted by Task 9: it was a second
        # manual documenting the removed Ctrl+L/Ctrl+V keystroke route, so
        # leaving it would advertise a tool that no longer exists. Discovery is
        # filesystem-driven, so its absence from the catalog is the proof.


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


class VerifyCmdPlumbingTests(unittest.TestCase):
    """The command must reach the runner, not just the approval card.

    ``qoder_runner.decide_status`` answers ``unobserved`` for every non-empty
    diff while ``verify_cmd`` is absent, so R1's ``completed`` row is
    unreachable until ``delegate_task`` actually hands the command to
    ``qr.run_task``. That makes this the one assertion the plumbing cannot be
    trusted without. ``qr.run_task`` is patched, so no ``qodercli`` process is
    ever spawned, and the monitor is a recorder that starts no thread.
    """

    class Recorder:
        """Stands in for QoderMonitor with its exact signature."""

        def __init__(self, ledger, task_id, goal, stop_event, run, progress,
                     release_guard=None, *, kill_active=None, monotonic=None):
            self.run = run
            self.goal = goal
            self.stop_event = stop_event
            self.kill_active = kill_active
            self.release_guard = release_guard
            self.started = False

        def start(self):
            self.started = True

    class Context:
        """The SupervisorContext shape the monitor hands the run closure."""

        def __init__(self, timeout):
            self.stop_event = threading.Event()
            self.kill_active = lambda: False
            self.timeout = timeout
            self.reports = []

        def report(self, text):
            self.reports.append(text)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.ledger = task_ledger.TaskLedger(
            Path(temporary.name) / "task_ledger.json")
        self.task = self.ledger.add_task("Fix parser")
        self.ledger.activate_task(self.task["id"])
        self.approvals = []
        self.monitors = []
        agent._clear_turn_route()
        agent._set_task_runtime(self.ledger, lambda: None)
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        self.addCleanup(self._clear_guard)
        self._clear_guard()

        class Runtime:
            def request_approval(runtime, payload, timeout=60):
                self.approvals.append((payload, timeout))
                return True

            def report_progress(runtime, text):
                pass

            def register_monitor(runtime, monitor):
                self.monitors.append(monitor)

        # `self` inside these methods is the outer test instance: the methods
        # bind their first parameter as `runtime`, so the closure wins.
        agent._set_qoder_runtime(Runtime())
        for name, value in (("GROUP_MODE", False),
                            ("note_tool_result", mock.Mock())):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _clear_guard():
        with qd._task_guard_lock:
            qd._task_delegation_active = False
            qd._task_guard_generation += 1

    def _delegate(self, input_value):
        target = qd.DelegationTarget(
            workspace=Path("C:/workspace"), base_commit=PIN, cli_path=CLI_PATH)
        context = self.Context(qm.MAX_DURATION_SECONDS)
        with mock.patch.object(qd, "preflight_workspace",
                               return_value=Path("C:/workspace")), \
                mock.patch.object(qd, "preflight_delegation",
                                  return_value=target), \
                mock.patch.object(qd, "workspace_base_commit",
                                  return_value=PIN), \
                mock.patch.object(qm, "QoderMonitor", self.Recorder), \
                mock.patch.object(qr, "run_task",
                                  return_value="stubbed run") as run_task:
            result = agent.delegate_task(input_value)
            self.assertEqual(len(self.monitors), 1, result)
            recorder = self.monitors[0]
            # The recorder never starts the thread that would own the guard, so
            # the test releases it.
            self.addCleanup(recorder.release_guard)
            recorder.run(context)
        return result, dict(run_task.call_args.kwargs), context

    def test_verify_cmd_reaches_the_runner_kwargs(self):
        _result, kwargs, _context = self._delegate(
            {"task_title": "Fix parser", "goal": "Run parser tests",
             "verify_cmd": "python -m unittest"})
        self.assertIn("verify_cmd", kwargs)
        self.assertEqual(kwargs["verify_cmd"], "python -m unittest")

    def test_the_prompt_asks_for_the_verification_it_will_run(self):
        _result, kwargs, _context = self._delegate(
            {"task_title": "Fix parser", "goal": "Run parser tests",
             "verify_cmd": "python -m unittest"})
        self.assertIn(
            "Run this to prove the work and report its output: "
            "python -m unittest", kwargs["task"])

    def test_the_stream_reports_progress_to_the_monitor(self):
        # Behavior, not identity: `context.report` is a bound method, so each
        # attribute access makes a new object and `is` could never hold. What
        # matters is that the sink handed to the runner is the monitor's own
        # report, i.e. a stream line lands in the monitor's beat list.
        _result, kwargs, context = self._delegate(
            {"task_title": "Fix parser", "goal": "Run parser tests",
             "verify_cmd": "python -m unittest"})
        sink = kwargs["on_event"]
        self.assertTrue(callable(sink))
        sink("assistant turn")
        self.assertEqual(context.reports, ["assistant turn"])

    def test_an_omitted_verify_cmd_still_reaches_the_runner_as_none(self):
        _result, kwargs, _context = self._delegate(
            {"task_title": "Fix parser", "goal": "Run parser tests"})
        self.assertIsNone(kwargs["verify_cmd"])
        self.assertNotIn("Run this to prove", kwargs["task"])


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

    # Sized narrow, not general, on measurement. The general form (every
    # backticked name in the roadmap's section 4.1 table must be a declared
    # tool, an alias or a cluster action) was probed against the tree: 16 rows,
    # 151 distinct names, 126 resolve, 25 do not. Those 25 are the table's own
    # vocabulary rather than dead tools -- proposed cluster names (`desktop`,
    # `web`, `gmail`, `tasks`), effect classes (`read_only`, `system_control`),
    # notational shorthands (`window_*`, `gif_*`, `clipboard_read/write`), and
    # two commit SHAs quoted in prose. A general guard would therefore be red on
    # things this slice does not own; weakening one to dodge them is the same
    # move the sweep forbids, so this asserts only the claim Slice 4 made false.
    def test_roadmap_does_not_advertise_the_deleted_tool(self):
        roadmap = Path(root, "docs/AGENTBOT_CAPABILITY_ROADMAP.md")
        self.assertTrue(roadmap.is_file(), f"no roadmap to guard: {roadmap}")
        self.assertNotIn("delegate_to_qoder", roadmap.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
