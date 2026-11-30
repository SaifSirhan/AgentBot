"""Native Task Master tools and real chat-loop integration tests.

Run: python -m unittest tests.test_task_tools -v
"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from autonomous_loop import AutonomousLoop, ToolResult, Verification
import task_ledger


class TaskToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        self.updates = []
        agent._clear_turn_route()
        agent._set_task_runtime(
            ledger=self.ledger, update_handler=self.record_update)
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        for name, value in (("GROUP_MODE", False),
                            ("note_tool_result", mock.Mock())):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def record_update(self):
        self.updates.append(None)

    def test_add_task_uses_real_dispatch_and_persists_before_notifying(self):
        observed = []

        def record_update():
            observed.append(self.ledger.list_tasks())

        agent._set_task_runtime(self.ledger, record_update)
        result = agent.execute_tool({
            "tool": "add_task", "input": "  Ship chat integration  "})

        self.assertEqual(result, "Added task: Ship chat integration [planned]")
        self.assertEqual(len(observed), 1)
        self.assertEqual(observed[0][0]["title"], "Ship chat integration")
        self.assertEqual(task_ledger.TaskLedger(self.path).list_tasks(), observed[0])

    def test_complete_task_resolves_the_exact_normalized_title(self):
        self.ledger.add_task("Ship chat integration")
        self.ledger.add_task("Keep planned")

        result = agent.execute_tool({
            "tool": "complete_task", "input": " Ship   chat integration "})

        self.assertEqual(result, "Completed task: Ship chat integration [done]")
        self.assertEqual(self.updates, [None])
        tasks = {task["title"]: task for task in self.ledger.list_tasks()}
        self.assertEqual(tasks["Ship chat integration"]["status"], "done")
        self.assertEqual(tasks["Keep planned"]["status"], "planned")
        self.assertEqual(task_ledger.TaskLedger(self.path).list_tasks(),
                         self.ledger.list_tasks())

    def test_list_tasks_reports_statuses_without_notifying(self):
        planned = self.ledger.add_task("Planned")
        active = self.ledger.add_task("Active")
        done = self.ledger.add_task("Done")
        self.ledger.activate_task(active["id"])
        self.ledger.complete_task(done["id"])

        result = agent.execute_tool({"tool": "list_tasks", "input": ""})

        self.assertIn("Tasks:\n", result)
        self.assertIn(f"[planned] {planned['title']}", result)
        self.assertIn(f"[active] {active['title']}", result)
        self.assertIn(f"[done] {done['title']}", result)
        self.assertEqual(self.updates, [])

    def test_empty_task_list_is_reported_without_creating_storage(self):
        result = agent.execute_tool({"tool": "list_tasks", "input": ""})

        self.assertEqual(result, "Task list is empty.")
        self.assertFalse(self.path.exists())
        self.assertEqual(self.updates, [])

    def test_missing_title_returns_an_error_without_writing_or_notifying(self):
        self.ledger.add_task("Existing")
        original = self.path.read_bytes()

        result = agent.execute_tool({
            "tool": "complete_task", "input": "Missing"})

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("No task matches title", result)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.updates, [])

    def test_duplicate_title_returns_an_error_without_choosing_a_task(self):
        self.ledger.add_task("Duplicate")
        self.ledger.add_task("Duplicate")
        original = self.path.read_bytes()

        result = agent.execute_tool({
            "tool": "complete_task", "input": "Duplicate"})

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("Multiple tasks match title", result)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertTrue(all(task["status"] == "planned"
                            for task in self.ledger.list_tasks()))
        self.assertEqual(self.updates, [])

    def test_completed_title_returns_an_error_without_writing(self):
        task = self.ledger.add_task("Already done")
        self.ledger.complete_task(task["id"])
        original = self.path.read_bytes()

        result = agent.execute_tool({
            "tool": "complete_task", "input": "Already done"})

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("already complete", result)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.updates, [])

    def test_invalid_inputs_are_rejected_before_the_ledger_is_touched(self):
        with mock.patch.object(agent, "add_task") as add, \
                mock.patch.object(agent, "complete_task") as complete, \
                mock.patch.object(agent, "list_tasks") as listed:
            for tool, value in (
                    ("add_task", ""), ("add_task", "x" * 201),
                    ("complete_task", None), ("list_tasks", "ignored")):
                with self.subTest(tool=tool, value=value):
                    result = agent.execute_tool({"tool": tool, "input": value})
                    self.assertTrue(result.startswith("ERROR: Invalid input"), result)

        add.assert_not_called()
        complete.assert_not_called()
        listed.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_storage_failure_returns_an_error_and_rolls_back(self):
        with mock.patch.object(task_ledger.os, "replace",
                               side_effect=OSError("replace failed")):
            result = agent.execute_tool({
                "tool": "add_task", "input": "Not saved"})

        self.assertEqual(result, "ERROR: replace failed")
        self.assertEqual(self.ledger.list_tasks(), [])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.updates, [])
        self.assertEqual(list(self.path.parent.glob("task_ledger.json.*.tmp")), [])

    def test_update_callback_failure_does_not_undo_a_persisted_mutation(self):
        def broken_update():
            raise RuntimeError("GUI update failed")

        agent._set_task_runtime(self.ledger, broken_update)
        result = agent.execute_tool({
            "tool": "add_task", "input": "Persisted anyway"})

        self.assertEqual(result, "Added task: Persisted anyway [planned]")
        self.assertEqual(self.ledger.list_tasks()[0]["title"], "Persisted anyway")
        self.assertEqual(task_ledger.TaskLedger(self.path).list_tasks(),
                         self.ledger.list_tasks())

    def test_explicit_unavailable_ledger_does_not_use_default_storage(self):
        custom_path = self.path.parent / "corrupt-custom-ledger.json"
        custom_path.write_bytes(b'{"version": 1, "tasks": [')
        default_path = self.path.parent / "default-ledger.json"
        agent._set_task_runtime(None, self.record_update)

        with mock.patch.object(task_ledger._cfg, "memory_path",
                               return_value=str(default_path)):
            result = agent.execute_tool({
                "tool": "add_task", "input": "Must not be misplaced"})

        self.assertEqual(result, "ERROR: Task ledger is unavailable.")
        self.assertFalse(default_path.exists())
        self.assertEqual(custom_path.read_bytes(), b'{"version": 1, "tasks": [')
        self.assertEqual(self.updates, [])

    def test_non_gui_turn_uses_the_configured_persistent_ledger(self):
        agent._set_task_runtime(update_handler=self.record_update)
        with mock.patch.object(task_ledger._cfg, "memory_path",
                               return_value=str(self.path)):
            added = agent.execute_tool({
                "tool": "add_task", "input": "CLI task"})
            completed = agent.execute_tool({
                "tool": "complete_task", "input": "CLI task"})

        self.assertTrue(added.startswith("Added task:"), added)
        self.assertTrue(completed.startswith("Completed task:"), completed)
        self.assertEqual(task_ledger.TaskLedger(self.path).list_tasks()[0]["status"],
                         "done")
        self.assertEqual(self.updates, [None, None])

    def test_read_only_batch_keeps_the_turn_ledger_in_worker_threads(self):
        self.ledger.add_task("Shared ledger task")

        outputs, rejection = agent.run_read_only_batch([
            {"tool": "list_tasks", "input": ""},
            {"tool": "current_time", "input": ""},
        ])

        self.assertIsNone(rejection)
        self.assertIn("Shared ledger task", outputs[0])
        self.assertEqual(self.updates, [])

    def test_autonomous_parallel_batch_keeps_the_turn_ledger_in_worker_threads(self):
        self.ledger.add_task("Autonomous ledger task")
        replies = iter([
            json.dumps([{"tool": "list_tasks", "args": {"input": ""}}]),
            "DONE",
        ])

        def execute(tool, args, _stop):
            observation = agent.execute_tool({
                "tool": tool, "input": args.get("input", "")})
            return ToolResult(not observation.startswith("ERROR:"), observation)

        loop = AutonomousLoop(
            lambda _messages: next(replies),
            execute,
            lambda _goal, _history: Verification(True, "Verified"),
            lambda *_args: True,
            {"list_tasks": "List persistent tasks."},
            max_steps=2,
            tool_registry=agent.TOOL_REGISTRY,
        )
        default_path = self.path.parent / "default-ledger.json"
        with mock.patch.object(task_ledger._cfg, "memory_path",
                               return_value=str(default_path)):
            result = loop.run("List my tasks")

        self.assertEqual(result.status, "success")
        self.assertIn("Autonomous ledger task", result.history[0].observation)
        self.assertFalse(default_path.exists())

    def test_group_chat_cannot_mutate_the_personal_ledger(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = agent.execute_tool({
                "tool": "add_task", "input": "Group task"})

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("disabled in group chats", result)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.updates, [])

    def test_chat_loop_can_add_list_and_complete_through_real_dispatch(self):
        steps = iter([
            ({"tool": "add_task", "input": "Ship chat integration"}, None),
            ({"tool": "list_tasks", "input": ""}, None),
            ({"tool": "complete_task", "input": "Ship chat integration"}, None),
            ({"tool": "chat", "input": "The ledger is updated."}, None),
        ])
        calls = []

        def fake_planner(_input, _context):
            action, error = next(steps)
            calls.append(action)
            return action, error

        with mock.patch.object(agent, "get_valid_action", side_effect=fake_planner), \
                mock.patch.object(agent, "_auto_route_complex_request",
                                  return_value=None), \
                mock.patch("rag_tool.search_documents", return_value=""), \
                mock.patch.object(agent, "_generate_skill_from_turn",
                                  return_value=""), \
                mock.patch.object(agent.verification_adapter, "reply_is_supported",
                                  return_value=True), \
                mock.patch("evals.record_trace"):
            step_log = agent.run_agent_turn(
                "add, list, and complete a task called Ship chat integration",
                [], task_ledger_instance=self.ledger,
                task_update_handler=self.record_update)

        self.assertEqual([call["tool"] for call in calls], [
            "add_task", "list_tasks", "complete_task", "chat"])
        text = "\n".join(step_log)
        self.assertIn("Added task: Ship chat integration [planned]", text)
        self.assertIn("[planned] Ship chat integration", text)
        self.assertIn("Completed task: Ship chat integration [done]", text)
        self.assertEqual(self.ledger.list_tasks()[0]["status"], "done")
        self.assertEqual(task_ledger.TaskLedger(self.path).list_tasks(),
                         self.ledger.list_tasks())
        self.assertEqual(self.updates, [None, None])
        self.assertEqual(agent._current_task_runtime(), (None, None))

    def test_a_turn_exception_clears_the_task_runtime(self):
        with mock.patch.object(agent, "_run_agent_turn_with_trace",
                               side_effect=RuntimeError("boom")):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                agent.run_agent_turn(
                    "hello", [], task_ledger_instance=self.ledger,
                    task_update_handler=self.record_update)

        self.assertEqual(agent._current_task_runtime(), (None, None))

    def test_a_pre_cancelled_turn_does_not_install_task_runtime(self):
        stop_event = threading.Event()
        stop_event.set()

        step_log = agent.run_agent_turn(
            "hello", [], stop_event=stop_event,
            task_ledger_instance=self.ledger,
            task_update_handler=self.record_update)

        self.assertIn(agent.CANCELLED_MESSAGE, "\n".join(step_log))
        self.assertEqual(agent._current_task_runtime(), (None, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)
