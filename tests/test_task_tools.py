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

    def test_invalid_inputs_are_rejected_before_the_ledger_is_touched(self):
        with mock.patch.object(agent, "add_task") as add, \
                mock.patch.object(agent, "complete_task") as complete, \
                mock.patch.object(agent, "focus_task", create=True) as focus, \
                mock.patch.object(agent, "activate_task", create=True) as activate, \
                mock.patch.object(agent, "list_tasks") as listed:
            for tool, value in (
                    ("add_task", ""), ("add_task", "x" * 201),
                    ("complete_task", None), ("list_tasks", "ignored"),
                    ("focus_task", ""), ("focus_task", "x" * 201),
                    ("activate_task", None), ("activate_task", 1)):
                with self.subTest(tool=tool, value=value):
                    result = agent.execute_tool({"tool": tool, "input": value})
                    self.assertTrue(result.startswith("ERROR: Invalid input"), result)

        add.assert_not_called()
        complete.assert_not_called()
        focus.assert_not_called()
        activate.assert_not_called()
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

    def test_success_starts_one_record_and_monitor_without_completing_task(self):
        import qoder_delegate as qd

        class FakeMonitor:
            """Stands in for qoder_monitor.QoderMonitor with its exact shape.

            The keyword-only tail is load-bearing: agent.py passes
            `release_guard` and `kill_active` by keyword. A parameter missing
            here used to raise TypeError inside agent.py's broad handler, which
            degraded the delegation to `unobserved` and left this test failing
            on a bare IndexError instead of the real defect.
            """

            def __init__(self, ledger, task_id, goal, stop_event, capture,
                         analyze, progress, release_guard=None, *,
                         wait=None, monotonic=None, kill_active=None):
                self.ledger = ledger
                self.task_id = task_id
                self.goal = goal
                self.stop_event = stop_event
                self.release_guard = release_guard
                self.kill_active = kill_active
                self.started = False

            def start(self):
                self.started = True

        with mock.patch.object(qd, "preflight_workspace",
                               return_value=Path("C:/workspace")), \
                mock.patch.object(qd, "open_workspace_window",
                                  return_value=qd.QoderWindow(
                                      1, "workspace - Qoder IDE", "Qoder IDE.exe",
                                      0, 0, 100, 100)), \
                mock.patch.object(qd, "submit_task_prompt",
                                  return_value=qd.SUCCESS_MESSAGE), \
                mock.patch("qoder_monitor.QoderMonitor", FakeMonitor):
            result = self.call()

        import inspect
        import os_control
        import qoder_monitor as qm

        self.assertIn("Monitoring started", result)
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
        self.assertEqual(self.approvals[0][1], 60)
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

    def _submission_patches(self, qd, submitted):
        return (
            mock.patch.object(qd, "preflight_workspace",
                              return_value=Path("C:/workspace")),
            mock.patch.object(qd, "open_workspace_window",
                              return_value=qd.QoderWindow(
                                  1, "workspace - Qoder IDE", "Qoder IDE.exe",
                                  0, 0, 100, 100)),
            mock.patch.object(qd, "submit_task_prompt", return_value=submitted),
        )

    def _run_with_submission(self, submitted):
        import qoder_delegate as qd
        preflight, open_window, submit = self._submission_patches(qd, submitted)
        with preflight, open_window, submit:
            return self.call()

    def test_submission_error_records_failure_and_releases_guard(self):
        import qoder_delegate as qd
        self.addCleanup(self._clear_delegation_guard)

        result = self._run_with_submission("ERROR: clipboard unavailable")

        self.assertTrue(result.startswith("ERROR:"), result)
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["error"], "SUBMIT_FAILED")
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(self.monitors, [])
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("Run parser tests", raw)
        self.assertNotIn("Work only inside this workspace", raw)

    def test_submission_aborted_records_cancellation_and_releases_guard(self):
        import qoder_delegate as qd
        self.addCleanup(self._clear_delegation_guard)
        aborted = "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."

        result = self._run_with_submission(aborted)

        self.assertTrue(result.startswith("ABORTED"), result)
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["status"], "cancelled")
        self.assertEqual(record["error"],
                         "MONITORING_CANCELLED_QODER_MAY_CONTINUE")
        self.assertFalse(qd._task_delegation_is_active())
        self.assertEqual(self.monitors, [])

    def test_monitor_start_failure_records_unobserved_and_releases_guard(self):
        import qoder_delegate as qd
        self.addCleanup(self._clear_delegation_guard)

        class FailingMonitor:
            def __init__(self, *args, **kwargs):
                self.started = False

            def start(self):
                self.started = True
                raise RuntimeError("monitor thread refused to start")

        preflight, open_window, submit = self._submission_patches(
            qd, qd.SUCCESS_MESSAGE)
        with preflight, open_window, submit, \
                mock.patch("qoder_monitor.QoderMonitor", FailingMonitor):
            result = self.call()

        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("prompt was submitted", result)
        self.assertIn("monitoring could not start", result)
        self.assertIn("Qoder may still be running", result)
        self.assertIn("monitor thread refused to start", result)
        self.assertEqual(len(self.monitors), 1)
        self.assertTrue(self.monitors[0].started)
        record = self.ledger.get_delegation(self.task["id"])
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITOR_UNAVAILABLE")
        self.assertIn("Qoder may still be running", record["last_observation"])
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
        with mock.patch.object(qd, "default_workspace", return_value=missing), \
                mock.patch.object(qd, "preflight_workspace") as preflight:
            result = self.call()
        self.assertIn("not approved", result)
        preflight.assert_not_called()
        self.assertEqual(self.ledger.list_delegations(), {})
        self.assertEqual(self.updates, [])

    def test_active_delegation_guard_blocks_raw_submission(self):
        import qoder_delegate as qd
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        result = qd.delegate_to_qoder(
            "ad hoc", os_module=mock.Mock(), find_windows=lambda: [],
            clipboard=mock.Mock(), keyboard=mock.Mock(), sleep=lambda _: None)
        self.assertIn("Task Master", result)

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
        self.assertEqual(set(spec.input_schema["properties"]), {"task_title", "goal"})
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
