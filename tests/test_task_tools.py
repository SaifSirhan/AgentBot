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


class _ObservedLock:
    def __init__(self):
        self._lock = threading.RLock()
        self.owner = None
        self.depth = 0

    def __enter__(self):
        self._lock.acquire()
        if self.depth == 0:
            self.owner = threading.get_ident()
        self.depth += 1
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.depth -= 1
        if self.depth == 0:
            self.owner = None
        self._lock.release()

    def held_by_current_thread(self):
        return self.owner == threading.get_ident()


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

    def test_focus_task_resolves_exact_normalized_title_and_persists_before_notifying(self):
        focused = self.ledger.add_task("Ship chat integration")
        other = self.ledger.add_task("Keep planned")
        observed = []

        def record_update():
            persisted = task_ledger.TaskLedger(self.path)
            observed.append((
                persisted.focused_task_id,
                [(task["id"], task["status"])
                 for task in persisted.list_tasks()],
            ))

        agent._set_task_runtime(self.ledger, record_update)
        result = agent.execute_tool({
            "tool": "focus_task", "input": "  Ship   chat integration  "})

        self.assertEqual(
            result, "Focused task: Ship chat integration [planned]")
        self.assertEqual(observed, [(
            focused["id"],
            [(focused["id"], "planned"), (other["id"], "planned")],
        )])

    def test_activate_task_demotes_the_previous_active_task_before_notifying(self):
        first = self.ledger.add_task("First")
        second = self.ledger.add_task("Second")
        self.ledger.activate_task(first["id"])
        observed = []

        def record_update():
            persisted = task_ledger.TaskLedger(self.path)
            observed.append([
                (task["id"], task["status"])
                for task in persisted.list_tasks()
            ])

        agent._set_task_runtime(self.ledger, record_update)
        result = agent.execute_tool({
            "tool": "activate_task", "input": " Second "})

        self.assertEqual(result, "Activated task: Second [active]")
        self.assertEqual(observed, [[
            (first["id"], "planned"), (second["id"], "active"),
        ]])
        tasks = self.ledger.list_tasks()
        self.assertEqual(sum(task["status"] == "active" for task in tasks), 1)
        self.assertIsNone(self.ledger.focused_task_id)
        self.assertEqual(task_ledger.TaskLedger(self.path).list_tasks(), tasks)

    def test_activate_task_rejects_non_planned_tasks_without_writing(self):
        active = self.ledger.add_task("Already active")
        self.ledger.activate_task(active["id"])
        done = self.ledger.add_task("Already done")
        self.ledger.complete_task(done["id"])

        for title in (active["title"], done["title"]):
            with self.subTest(title=title):
                original = self.path.read_bytes()
                result = agent.execute_tool({
                    "tool": "activate_task", "input": title})

                self.assertTrue(result.startswith("ERROR:"), result)
                self.assertIn("Only planned tasks can be activated", result)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(self.updates, [])

    def test_lifecycle_tools_reject_missing_and_duplicate_titles_without_writing(self):
        self.ledger.add_task("Existing")
        for tool in ("focus_task", "activate_task"):
            with self.subTest(tool=tool, match="missing"):
                original = self.path.read_bytes()
                result = agent.execute_tool({
                    "tool": tool, "input": "Missing"})

                self.assertTrue(result.startswith("ERROR:"), result)
                self.assertIn("No task matches title: Missing", result)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertEqual(self.updates, [])

        self.ledger.add_task("Duplicate")
        self.ledger.add_task("Duplicate")
        for tool in ("focus_task", "activate_task"):
            with self.subTest(tool=tool, match="duplicate"):
                original = self.path.read_bytes()
                result = agent.execute_tool({
                    "tool": tool, "input": "Duplicate"})

                self.assertTrue(result.startswith("ERROR:"), result)
                self.assertIn("Multiple tasks match title: Duplicate", result)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertTrue(all(task["status"] == "planned"
                                    for task in self.ledger.list_tasks()))
                self.assertEqual(self.updates, [])

    def assert_title_lookup_and_mutation_are_atomic(self, tool_name):
        self.ledger.add_task("Target")
        observed_lock = _ObservedLock()
        self.ledger._lock = observed_lock
        duplicate_attempted = threading.Event()
        duplicate_done = threading.Event()
        duplicate_won = []
        duplicate_threads = []
        errors = []
        original = agent._task_id_by_title

        def resolve(ledger, task_title):
            task_id = original(ledger, task_title)

            def insert_duplicate():
                duplicate_attempted.set()
                try:
                    ledger.add_task("Target")
                except Exception as exc:
                    errors.append(exc)
                finally:
                    duplicate_done.set()

            duplicate_thread = threading.Thread(target=insert_duplicate)
            duplicate_threads.append(duplicate_thread)
            duplicate_thread.start()
            self.assertTrue(duplicate_attempted.wait(timeout=2))
            if not observed_lock.held_by_current_thread():
                self.assertTrue(duplicate_done.wait(timeout=2))
            duplicate_won.append(duplicate_done.is_set())
            return task_id

        try:
            with mock.patch.object(agent, "_task_id_by_title",
                                   side_effect=resolve):
                result = agent.execute_tool({
                    "tool": tool_name, "input": "Target"})
        finally:
            for thread in duplicate_threads:
                thread.join(timeout=2)

        self.assertTrue(all(not thread.is_alive()
                            for thread in duplicate_threads))
        self.assertFalse(duplicate_won[0])
        self.assertEqual(errors, [])
        self.assertTrue(result.startswith(
            "Focused task:" if tool_name == "focus_task"
            else "Activated task:"), result)
        self.assertEqual(self.updates, [None])

    def test_focus_title_lookup_and_mutation_are_atomic(self):
        self.assert_title_lookup_and_mutation_are_atomic("focus_task")

    def test_activate_title_lookup_and_mutation_are_atomic(self):
        self.assert_title_lookup_and_mutation_are_atomic("activate_task")

    def test_lifecycle_storage_failures_roll_back_without_notifying(self):
        self.ledger.add_task("Persisted task")
        original = self.path.read_bytes()

        for tool in ("focus_task", "activate_task"):
            with self.subTest(tool=tool), \
                    mock.patch.object(task_ledger.os, "replace",
                                      side_effect=OSError("replace failed")):
                result = agent.execute_tool({
                    "tool": tool, "input": "Persisted task"})

            self.assertEqual(result, "ERROR: replace failed")
            self.assertEqual(self.path.read_bytes(), original)
            self.assertIsNone(self.ledger.focused_task_id)
            self.assertEqual(self.ledger.list_tasks()[0]["status"], "planned")
            self.assertEqual(self.updates, [])
            self.assertEqual(
                list(self.path.parent.glob("task_ledger.json.*.tmp")), [])

    def test_lifecycle_batch_mutations_execute_sequentially(self):
        first = self.ledger.add_task("First")
        second = self.ledger.add_task("Second")

        outputs, rejection = agent.run_read_only_batch([
            {"tool": "activate_task", "input": "Second"},
            {"tool": "focus_task", "input": "First"},
        ])

        self.assertIsNone(rejection)
        self.assertEqual(outputs, [
            "Activated task: Second [active]",
            "Focused task: First [planned]",
        ])
        tasks = {task["id"]: task for task in self.ledger.list_tasks()}
        self.assertEqual(tasks[first["id"]]["status"], "planned")
        self.assertEqual(tasks[second["id"]]["status"], "active")
        self.assertEqual(self.ledger.focused_task_id, first["id"])
        self.assertEqual(self.updates, [None, None])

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

    def test_a_non_string_input_is_refused_by_the_schema(self):
        for tool, value in (("complete_task", None), ("activate_task", None),
                            ("activate_task", 1)):
            with self.subTest(tool=tool, value=value):
                result = agent.execute_tool({"tool": tool, "input": value})
                self.assertTrue(result.startswith("ERROR: Invalid input"), result)
        self.assertFalse(self.path.exists())

    def test_blank_input_is_refused_before_the_handler_runs(self):
        with mock.patch.object(agent, "add_task") as add, \
                mock.patch.object(agent, "focus_task", create=True) as focus:
            for tool, value in (("add_task", ""), ("focus_task", "")):
                with self.subTest(tool=tool, value=value):
                    result = agent.execute_tool({"tool": tool, "input": value})
                    self.assertTrue(result.startswith("ERROR:"), result)
        add.assert_not_called()
        focus.assert_not_called()
        self.assertFalse(self.path.exists())

    def test_an_over_long_title_is_refused_without_touching_the_ledger(self):
        # The 200-character ceiling used to be a schema cap on each tool. One
        # string field now serves ten actions, so the ceiling is enforced by
        # task_ledger.MAX_TITLE_LENGTH inside the handler: the guard moved, and
        # the ledger still never sees an oversized title.
        for tool in ("add_task", "focus_task"):
            with self.subTest(tool=tool):
                result = agent.execute_tool({"tool": tool, "input": "x" * 201})
                self.assertTrue(result.startswith("ERROR:"), result)
                self.assertIn("200", result)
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
        self.ledger.add_task("Personal task")
        original = self.path.read_bytes()

        with mock.patch.object(agent, "GROUP_MODE", True):
            for tool, value in (
                    ("add_task", "Group task"),
                    ("activate_task", "Personal task"),
                    ("focus_task", "Personal task")):
                with self.subTest(tool=tool):
                    result = agent.execute_tool({
                        "tool": tool, "input": value})

                    self.assertTrue(result.startswith("ERROR:"), result)
                    self.assertIn("disabled in group chats", result)

        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.updates, [])

    def test_chat_loop_runs_the_full_lifecycle_through_real_dispatch(self):
        steps = iter([
            ({"tool": "add_task", "input": "Ship chat integration"}, None),
            ({"tool": "list_tasks", "input": ""}, None),
            ({"tool": "activate_task", "input": "Ship chat integration"}, None),
            ({"tool": "focus_task", "input": "Ship chat integration"}, None),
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
                "add, list, activate, focus, and complete a task called "
                "Ship chat integration",
                [], task_ledger_instance=self.ledger,
                task_update_handler=self.record_update)

        self.assertEqual([call["tool"] for call in calls], [
            "add_task", "list_tasks", "activate_task", "focus_task",
            "complete_task", "chat"])
        text = "\n".join(step_log)
        self.assertIn("Added task: Ship chat integration [planned]", text)
        self.assertIn("[planned] Ship chat integration", text)
        self.assertIn("Activated task: Ship chat integration [active]", text)
        self.assertIn("Focused task: Ship chat integration [active]", text)
        self.assertIn("Completed task: Ship chat integration [done]", text)
        task = self.ledger.list_tasks()[0]
        self.assertEqual(task["status"], "done")
        self.assertEqual(self.ledger.focused_task_id, task["id"])
        persisted = task_ledger.TaskLedger(self.path)
        self.assertEqual(persisted.list_tasks(), self.ledger.list_tasks())
        self.assertEqual(persisted.focused_task_id, task["id"])
        self.assertEqual(self.updates, [None, None, None, None])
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


class QoderDelegationToolTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.ledger = task_ledger.TaskLedger(self.path)
        self.task = self.ledger.add_task("Fix parser")
        self.ledger.activate_task(self.task["id"])
        self.updates = []
        self.approvals = []
        self.progress = []
        self.monitors = []
        agent._clear_turn_route()
        agent._set_task_runtime(self.ledger, lambda: self.updates.append(None))
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_task_runtime)
        self.addCleanup(agent._clear_qoder_runtime)
        for name, value in (("GROUP_MODE", False),
                            ("note_tool_result", mock.Mock())):
            patcher = mock.patch.object(agent, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

        class Runtime:
            def request_approval(runtime, payload, timeout=60):
                self.approvals.append((payload, timeout))
                return True

            def report_progress(runtime, text):
                self.progress.append(text)

            def register_monitor(runtime, monitor):
                self.monitors.append(monitor)

        self.runtime = Runtime()
        agent._set_qoder_runtime(self.runtime)

    def call(self, title="Fix parser", goal="Run parser tests"):
        return agent.execute_tool({
            "tool": "delegate_task",
            "input": {"task_title": title, "goal": goal},
        })

    # Task 6's pin shape: a single-token commit the preflight wrapper establishes.
    PIN = "340ff99d1c7b4e0a9f6e2d5c8b1a0f3e6d9c2b5a"

    def _target(self, qd):
        return qd.DelegationTarget(
            workspace=Path("C:/workspace"), base_commit=self.PIN,
            cli_path="C:/test/qodercli.exe")

    def test_success_starts_one_record_and_monitor_without_completing_task(self):
        import qoder_delegate as qd
        import qoder_monitor as qm

        class FakeMonitor:
            """Stands in for qoder_monitor.QoderMonitor with its exact shape.

            The keyword-only tail is load-bearing: agent.py passes
            `release_guard` and `kill_active` by keyword. A parameter missing
            here used to raise TypeError inside agent.py's broad handler, which
            degraded the delegation to `unobserved` and left this test failing
            on a bare IndexError instead of the real defect. Position 5 is the
            `run` callable the supervisor thread drives; the old
            `capture`/`analyze` pair retired with the screenshot watcher.
            """

            def __init__(self, ledger, task_id, goal, stop_event, run,
                         progress, release_guard=None, *,
                         kill_active=None, monotonic=None):
                self.ledger = ledger
                self.task_id = task_id
                self.goal = goal
                self.stop_event = stop_event
                self.run = run
                self.progress = progress
                self.release_guard = release_guard
                self.kill_active = kill_active
                self.started = False

            def start(self):
                self.started = True

        # Retargeted fixture: delegate_task now drives
        # qd.preflight_delegation (workspace + pin + CLI in one call), not the
        # IDE-window seams. The create=False probe at agent.py:6074 still calls
        # preflight_workspace, so its stub stays. workspace_base_commit is the
        # pre-approval read at agent.py:6097: left real it resolves the
        # containing repository's HEAD, so it disagrees with the pinned
        # preflight and the void-the-approval guard at agent.py:6144 fires
        # inside the fixture. Both reads must return the same pin.
        with mock.patch.object(qd, "preflight_workspace",
                               return_value=Path("C:/workspace")), \
                mock.patch.object(qd, "preflight_delegation",
                                  return_value=self._target(qd)), \
                mock.patch.object(qd, "workspace_base_commit",
                                  return_value=self.PIN), \
                mock.patch("qoder_monitor.QoderMonitor", FakeMonitor):
            result = self.call()

        import inspect
        import os_control

        # The mandated headless wording: the old text promised "Monitoring
        # started" over a keystroke submission; the run is now a subprocess
        # under a supervisor thread (dispatch notes, agent.py table row
        # :6200-6202).
        self.assertIn("headless Qoder run", result)
        # Fail loudly on the real cause: an unregistered monitor means agent.py
        # swallowed a construction error, not that an assertion downstream is
        # wrong.
        self.assertEqual(
            len(self.monitors), 1,
            "QoderMonitor was never registered: agent.py swallowed its "
            "construction error and marked the delegation unobserved")
        monitor = self.monitors[0]
        self.addCleanup(monitor.release_guard)
        # Signature parity: if agent.py or QoderMonitor grows a parameter the
        # fake does not accept, this names it instead of degrading silently.
        self.assertEqual(
            list(inspect.signature(FakeMonitor.__init__).parameters),
            list(inspect.signature(qm.QoderMonitor.__init__).parameters))
        self.assertEqual(len(self.approvals), 1)
        self.assertEqual(
            self.approvals[0][1], self.approvals[0][0]["timeout_seconds"])
        self.assertEqual(self.approvals[0][1], 180)
        # Spec 7.2: a successful return means the prompt was submitted and
        # monitoring is active, so the record is `running` (not `starting`).
        self.assertEqual(self.ledger.get_delegation(self.task["id"])["status"],
                         "running")
        self.assertTrue(monitor.started)
        # The kill probe must be the real host callable: agent.py reads it with
        # getattr(_os_control_module(), "kill_switch_active", None), so identity
        # proves a non-GUI abort path actually reaches the monitor.
        self.assertIsNotNone(monitor.kill_active)
        self.assertIs(monitor.kill_active, os_control.kill_switch_active)
        self.assertIs(monitor.kill_active,
                      agent._os_control_module().kill_switch_active)
        self.assertTrue(qd._task_delegation_is_active())
        self.assertEqual(self.ledger.list_tasks()[0]["status"], "active")
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)

    def _clear_delegation_guard(self):
        """Force the process-local delegation guard free.

        Registered as a cleanup so a regression in a failure path cannot leak
        the guard into later tests even when an assertion fails first.
        """
        import qoder_delegate as qd
        with qd._task_guard_lock:
            qd._task_delegation_active = False
            qd._task_guard_generation += 1

    def _headless_patches(self, qd):
        """The Task 6 seam set: the probe leg, the pinning wrapper, and the
        pre-approval base-commit read.

        open_workspace_window/submit_task_prompt are no longer called by
        delegate_task, so they are gone from the fixtures; preflight_workspace
        stays because the create=False probe before approval still runs it.
        workspace_base_commit is the read at agent.py:6097 that the card names
        its base commit from; unpinned it runs real git against the containing
        repository, disagrees with the preflight pin, and trips the
        void-the-approval guard at agent.py:6144. It returns the same PIN the
        fake preflight pins, so the fixture controls both sides.
        """
        return (
            mock.patch.object(qd, "preflight_workspace",
                              return_value=Path("C:/workspace")),
            mock.patch.object(qd, "preflight_delegation",
                              return_value=self._target(qd)),
            mock.patch.object(qd, "workspace_base_commit",
                              return_value=self.PIN),
        )

    def test_submission_error_records_failure_and_releases_guard(self):
        import qoder_delegate as qd
        import qoder_monitor as qm
        self.addCleanup(self._clear_delegation_guard)

        # Retargeted to the headless seam. The old IDE route recorded
        # failed/SUBMIT_FAILED when submit_task_prompt returned an error after
        # the record had opened; headless "submission" is the spawn, and every
        # pre-spawn refusal lands before the record. What still has this test's
        # shape is the post-record setup failure between start_delegation and
        # the thread hand-off (agent.py:6149-6201), so this drives that: the
        # running-beat write raises.
        preflight, pinning, base = self._headless_patches(qd)
        with preflight, pinning, base, mock.patch.object(
                self.ledger, "update_delegation",
                side_effect=RuntimeError("the running beat was refused")):
            result = self.call()

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("could not be started", result)
        self.assertIn("the running beat was refused", result)
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["status"], "failed")
        # One name per refusal: SPAWN_ERROR_CODE is qoder_runner.SPAWN_FAILED,
        # the headless successor of SUBMIT_FAILED (agent.py:6192).
        self.assertEqual(record["error"], qm.SPAWN_ERROR_CODE)
        self.assertEqual(record["error"], "QODER_SPAWN_FAILED")
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(self.monitors, [])
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)
        self.assertNotIn("Work only inside this workspace", raw)

    def test_submission_aborted_records_cancellation_and_releases_guard(self):
        import qoder_delegate as qd
        self.addCleanup(self._clear_delegation_guard)

        # Retargeted: post-approval Stop now lands inside preflight_delegation,
        # which raises _Cancelled before the record opens (the anchor-first
        # ordering at agent.py:6105-6110). The old
        # MONITORING_CANCELLED_QODER_MAY_CONTINUE record belongs to a mid-run
        # stop the monitor observed; a setup cancellation that launched nothing
        # must not claim a run may continue. The properties this test exists
        # for — ABORTED prefix and guard release on the cancel path — are
        # asserted unchanged, plus the absence of a record.
        preflight, _pinning, base = self._headless_patches(qd)
        with preflight, base, mock.patch.object(
                qd, "preflight_delegation",
                side_effect=qd._Cancelled()):
            result = self.call()

        self.assertTrue(result.startswith("ABORTED"), result)
        self.assertIn("was not launched", result)
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(self.monitors, [])

    def test_monitor_start_failure_records_failed_and_releases_guard(self):
        # Renamed from records_unobserved: the headless route cannot leave a
        # child running when the thread never started, so the honest record is
        # failed with the spawn reason, not unobserved/MONITOR_UNAVAILABLE.
        import qoder_delegate as qd
        import qoder_monitor as qm
        self.addCleanup(self._clear_delegation_guard)

        class FailingMonitor:
            def __init__(self, *args, **kwargs):
                self.started = False

            def start(self):
                self.started = True
                raise RuntimeError("monitor thread refused to start")

        preflight, pinning, base = self._headless_patches(qd)
        with preflight, pinning, base, \
                mock.patch("qoder_monitor.QoderMonitor", FailingMonitor):
            result = self.call()

        self.assertTrue(result.startswith("ERROR:"), result)
        # The headless refusal says what the IDE route could not know: no
        # child exists to still be running, because the CLI is only spawned
        # from inside the thread that failed to start (agent.py:6179-6201).
        self.assertIn("could not be started", result)
        self.assertIn("no Qoder process was created", result)
        self.assertNotIn("Qoder may still be running", result)
        self.assertIn("monitor thread refused to start", result)
        self.assertEqual(len(self.monitors), 1)
        self.assertTrue(self.monitors[0].started)
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error"], qm.SPAWN_ERROR_CODE)
        self.assertNotIn("Qoder may still be running",
                         record["last_observation"])
        self.assertIn("headless Qoder run", record["last_observation"])
        self.assertIsNotNone(record["finished_at"])
        self.assertFalse(qd._task_delegation_is_active())

    def test_missing_duplicate_and_inactive_tasks_fail_before_approval(self):
        self.ledger.add_task("Fix parser")
        for title in ("Missing", "Fix parser"):
            original = self.path.read_bytes()
            result = self.call(title=title)
            self.assertTrue(result.startswith("ERROR:"), result)
            self.assertEqual(self.path.read_bytes(), original)
        done = self.ledger.add_task("Done")
        self.ledger.complete_task(done["id"])
        original = self.path.read_bytes()
        result = self.call(title="Done")
        self.assertIn("active", result)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.approvals, [])

    def test_denied_approval_creates_no_record_or_workspace(self):
        import qoder_delegate as qd
        self.runtime.request_approval = lambda payload, timeout=60: False
        missing = self.path.parent / "missing-agentbot-qoder-workspace"
        # The pre-approval read is pinned here too: unpinned it fails on the
        # deliberately-missing workspace and agent.py refuses at agent.py:6098
        # before the card is ever built, so the denial this test exists for is
        # never reached.
        with mock.patch.object(qd, "default_workspace", return_value=missing), \
                mock.patch.object(qd, "workspace_base_commit",
                                  return_value=self.PIN), \
                mock.patch.object(qd, "preflight_workspace") as preflight:
            result = self.call()
        self.assertIn("not approved", result)
        preflight.assert_not_called()
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.updates, [])

    def test_active_delegation_guard_blocks_a_second_delegation(self):
        """Retargeted, not deleted, from ``..._blocks_raw_submission``.

        The old body called ``qd.delegate_to_qoder`` while the Task Master
        guard was held and asserted the "Task Master" refusal string. That
        ad-hoc route is gone, so the literal call cannot survive. Its
        *property* — while a delegation is in flight a second route is refused —
        is live and load-bearing under Ruling AC (two ``bypass_permissions``
        runs must never overlap), so it moves onto the surviving route: the
        process-local guard that ``delegate_task`` claims at
        ``agent.begin_task_delegation()`` inside the post-approval block.
        """
        import qoder_delegate as qd
        import qoder_monitor as qm
        self.addCleanup(self._clear_delegation_guard)

        class NoThreadMonitor:
            """Recorder whose start() would raise, so no supervisor thread runs.

            If the guard ever stops firing, this turns a would-be real
            ``QoderMonitor`` thread into a loud failure instead of a leak.
            """

            def __init__(self, *args, **kwargs):
                self.started = False

            def start(self):
                raise AssertionError("a second Qoder run was started")

        release = qd.begin_task_delegation()
        preflight, pinning, base = self._headless_patches(qd)
        with preflight, pinning, base, \
                mock.patch.object(qm, "QoderMonitor", NoThreadMonitor):
            result = self.call()

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("already active", result)
        # Refused by the guard, so nothing was rolled back: the ledger holds no
        # delegation record, no monitor reached the runtime, and the holder's
        # own release is still the only one that can clear the slot.
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.monitors, [])
        # The card still went out: Ruling AG keeps the guard *after* approval,
        # so a refusal here is a refused second run, not a refused request.
        self.assertEqual(len(self.approvals), 1)
        self.assertTrue(qd._task_delegation_is_active())
        release()
        self.assertFalse(qd._task_delegation_is_active())

    def test_group_chat_cannot_delegate(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = self.call()
        self.assertIn("disabled in group chats", result)
        self.assertEqual(self.approvals, [])
        self.assertEqual(self.ledger.list_delegations(), {})

    def test_list_tasks_includes_bounded_redacted_delegation_suffix(self):
        import hashlib
        goal = "tests"
        self.ledger.start_delegation(
            self.task["id"], "C:/workspace", hashlib.sha256(goal.encode()).hexdigest(),
            len(goal))
        secret = "sk-" + "a" * 24
        self.ledger.update_delegation(
            self.task["id"], "running", secret + " " + "x" * 300)
        result = agent.execute_tool({"tool": "list_tasks", "input": ""})
        self.assertIn("Qoder: running;", result)
        self.assertNotIn(secret, result)
        self.assertLessEqual(len(result), 700)
        self.assertEqual(self.updates, [])

        # Redaction swallows long tokens wholesale, so a secret alone never
        # exercises the 120-char observation cap. Short words survive
        # redaction and force the truncation branch (117 chars + "...").
        words = "ab " * 120
        self.ledger.update_delegation(self.task["id"], "running", words)
        bounded = agent.execute_tool({"tool": "list_tasks", "input": ""})
        self.assertIn("ab ab", bounded)
        observation = bounded.split("Qoder: running; ", 1)[1].strip()
        self.assertTrue(observation.endswith("..."), observation)
        self.assertEqual(len(observation), 120)
        self.assertLessEqual(len(bounded), 700)
        self.assertEqual(self.updates, [])

    def test_registry_schema_and_native_object_input_are_preserved(self):
        spec = agent.TOOL_REGISTRY.get("delegate_task")
        self.assertIsNotNone(spec)
        self.assertEqual(spec.effect_class, "system_control")
        # Task 7 grows the contract to three properties: verify_cmd is declared
        # (optional) alongside task_title and goal. The test name's "preserved"
        # refers to the native object-input path below, which is unchanged.
        self.assertEqual(
            set(spec.input_schema["properties"]),
            {"task_title", "goal", "verify_cmd"})
        self.assertEqual(spec.input_schema["required"], ["task_title", "goal"])
        self.assertFalse(spec.input_schema["additionalProperties"])

        self.assertIn("delegate_task", agent.OBJECT_INPUT_TOOLS)
        import native_tools
        message = {"role": "assistant", "content": "", "tool_calls": [{
            "id": "c0", "type": "function",
            "function": {"name": "delegate_task", "arguments": json.dumps({
                "task_title": "Fix parser", "goal": "tests pass"})},
        }]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"delegate_task"}, allowed={"delegate_task"},
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions[0]["input"], {
            "task_title": "Fix parser", "goal": "tests pass"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
