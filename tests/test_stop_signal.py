"""Cancellation signal tests for turns, the autonomous loop, and Python.

Run: python -m unittest tests.test_stop_signal -v
"""
import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import python_sandbox

CANCELLED = "ERROR: Task cancelled by user."


def final_message(step_log):
    for line in reversed(step_log or []):
        if line.startswith("Action: chat(") and "-> Result: " in line:
            text = line.split("-> Result: ", 1)[-1]
            return text[4:] if text.startswith("AI: ") else text
        if line.startswith("Done:"):
            return line[5:].strip()
    return None


class StopSignalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original_local = os.environ["LOCALAPPDATA"]
        suite = "stop_signal"
        repository = os.path.normcase(str(Path(__file__).resolve().parents[1]))
        repository_hash = hashlib.sha256(repository.encode("utf-8")).hexdigest()
        cls.state_path = (Path(original_local) / "KestrelTestFixtures"
                          / repository_hash / suite / "sandbox-state.json")
        identity = os.path.normcase(str(cls.state_path.resolve())) + "|" + suite
        cls.profile_name = ("Kestrel.PythonSandbox.Tests."
                            + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32])
        cls.sandbox_temp = None
        cls.sandbox_stack = ExitStack()
        # Class cleanup also runs after partial setup failure.
        cls.addClassCleanup(cls._cleanup_sandbox)
        cls.sandbox_temp = tempfile.TemporaryDirectory()
        cls.sandbox_stack.callback(cls.sandbox_temp.cleanup)
        roots = Path(cls.sandbox_temp.name) / "roots"
        roots.mkdir()
        cls.sandbox_env = mock.patch.dict(os.environ, {
            "LOCALAPPDATA": str(Path(cls.sandbox_temp.name) / "local"),
            "PYTHON_SANDBOX_ROOTS": str(roots),
        })
        cls.sandbox_stack.enter_context(cls.sandbox_env)
        cls.identity_patch = mock.patch.object(
            python_sandbox, "_profile_identity",
            return_value=(cls.profile_name, "S-1-test", str(cls.state_path)))
        cls.sandbox_stack.enter_context(cls.identity_patch)
        import config
        cls.config_patch = mock.patch.object(
            config, "CONFIG_PATH", str(Path(cls.sandbox_temp.name) / "config.json"))
        cls.memory_patch = mock.patch.object(
            config, "memory_dir", return_value=str(Path(cls.sandbox_temp.name) / "memory"))
        cls.sandbox_stack.enter_context(cls.config_patch)
        cls.sandbox_stack.enter_context(cls.memory_patch)

    @classmethod
    def _cleanup_sandbox(cls):
        try:
            if (os.name == "nt" and cls.sandbox_temp is not None
                    and cls.state_path.exists()):
                sid = python_sandbox._ensure_profile(cls.profile_name, str(cls.state_path))
                python_sandbox._configure_access(
                    sid, [], [], str(cls.state_path), cls.sandbox_temp.name)
            # Keep the ledger, even when empty; never fabricate missing state.
        finally:
            cls.sandbox_stack.close()

    def setUp(self):
        agent._clear_turn_route()
        agent._clear_stop_event()
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_stop_event)
        p = mock.patch.object(agent, "GROUP_MODE", False)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("rag_tool.search_documents", return_value="")
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(agent, "_generate_skill_from_turn", return_value="")
        p.start()
        self.addCleanup(p.stop)

    def test_preset_stop_skips_the_llm_and_returns_the_error(self):
        event = threading.Event()
        event.set()
        with mock.patch.object(agent, "get_valid_action") as planner, \
                mock.patch("rag_tool.search_documents", return_value=""):
            step_log = agent.run_agent_turn("hello", [], stop_event=event)
        planner.assert_not_called()
        self.assertEqual(final_message(step_log), CANCELLED)

    def test_stop_after_the_llm_prevents_tool_execution(self):
        event = threading.Event()

        def planner(_input, _context):
            event.set()
            return {"tool": "read_file", "input": "notes.txt"}, None

        with mock.patch.object(agent, "get_valid_action", side_effect=planner), \
                mock.patch("rag_tool.search_documents", return_value=""), \
                mock.patch.object(agent, "execute_tool") as execute:
            step_log = agent.run_agent_turn("hello", [], stop_event=event)
        execute.assert_not_called()
        self.assertEqual(final_message(step_log), CANCELLED)

    def test_run_agent_turn_forwards_the_event_to_the_normal_loop(self):
        event = threading.Event()
        with mock.patch.object(agent, "_run_agent_turn_impl",
                               return_value=["ok"]) as impl:
            self.assertEqual(agent.run_agent_turn("hello", [], stop_event=event),
                             ["ok"])
        impl.assert_called_once_with("hello", [], on_step=None, stop_event=event)

    def test_run_agent_turn_forwards_the_event_to_the_autonomous_loop(self):
        event = threading.Event()
        with mock.patch.object(agent, "_run_autonomous_goal",
                               return_value=["ok"]) as run:
            self.assertEqual(agent.run_agent_turn("/task do it", [], stop_event=event),
                             ["ok"])
        run.assert_called_once_with("do it", on_step=None, stop_event=event,
                                    conversation_history=[], explicit_resume=True)

    def test_autonomous_preset_stop_returns_the_error(self):
        event = threading.Event()
        event.set()
        step_log = agent._run_autonomous_goal("goal", stop_event=event)
        self.assertIn(CANCELLED, "\n".join(step_log))

    def test_stop_terminates_a_running_python_process(self):
        import python_sandbox

        event = threading.Event()
        agent._set_stop_event(event)
        original_start = python_sandbox._start_process
        started_at = []

        def start_and_schedule_cancel(*args, **kwargs):
            handles = original_start(*args, **kwargs)
            started_at.append(time.monotonic())
            threading.Timer(0.3, event.set).start()
            return handles

        with mock.patch.object(python_sandbox, "_start_process",
                               side_effect=start_and_schedule_cancel):
            out = agent.execute_python("import time; time.sleep(30)")
        self.assertEqual(out, CANCELLED)
        self.assertTrue(started_at)
        self.assertLess(time.monotonic() - started_at[0], 5)

    def test_cancelled_python_does_not_count_as_a_failed_run(self):
        agent.reset_python_failures()
        event = threading.Event()
        agent._set_stop_event(event)
        threading.Timer(0.3, event.set).start()
        agent.execute_python("import time; time.sleep(30)")
        self.assertEqual(agent.python_failure_count(), 0)


if __name__ == "__main__":
    unittest.main()
