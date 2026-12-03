"""Task Master ledger UI contract (offscreen Qt).

Run: python -m unittest tests.test_gui_task_ledger -v
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import QEvent, QPoint, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtTest import QSignalSpy  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QLineEdit, QPushButton)

import agent  # noqa: E402
import agent_gui_qt as g  # noqa: E402
import config  # noqa: E402
import task_ledger  # noqa: E402


BASE_COMMIT = "340ff99d1c7b4e0a9f6e2d5c8b1a0f3e6d9c2b5a"
PROPOSED_CMD = "python -m unittest tests.test_parser"
# The strings agent._qoder_approval_payload emits today, copied so the card's
# contract is tested against the real bargain text rather than a stub.
POLICY = (
    "Granted now, for this run only: Qoder runs with your own file access and "
    "will edit files and run commands in this worktree copy without asking "
    "again until it finishes, you press Stop, or 30 minutes pass. Headless "
    "mode has no interactive approval step, so this card is the only veto.")
POWERS = (
    "The delegate may edit files and run commands in "
    "AgentBot-qoder-workspace without asking again until it finishes, Stop is "
    "pressed, or 30 minutes pass.")


def qoder_payload(**overrides):
    """One card payload, shaped exactly like the builder's output.

    A fresh nested ``verify_cmd_ref`` per call: the ref is the card's write-back
    channel, so two cards must never share one.
    """
    payload = {
        "request_id": "one",
        "task_title": "Fix the parser crash on empty input",
        "goal": "make tests/test_parser.py pass",
        "workspace": "C:/Users/USER/AgentBot-qoder-workspace",
        "branch": "kestrel-qoder",
        "base_commit": BASE_COMMIT,
        "verify_cmd": PROPOSED_CMD,
        "verify_cmd_ref": {"verify_cmd": PROPOSED_CMD},
        "policy": POLICY,
        "powers": POWERS,
        "monitor_limit": "30 minutes",
        "cancellation": (
            "Stop kills the Qoder process tree through a Windows job object; "
            "if that mechanism is unavailable it falls back to taskkill."),
        "previous_unobserved": False,
        "warning": ("Denial or timeout creates no delegation and does not "
                    "create a workspace."),
        "timeout_seconds": 180,
    }
    payload.update(overrides)
    return payload


class TaskLedgerGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Isolation: the conversation store has no AgentWindow kwarg, so the
        # only lever is config.load_config — memory_dir() calls it on every
        # access and is not memoized. Started here, before open_window() ever
        # constructs a window, which is 14 lines after this temp dir exists.
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self._memory_dir = temporary.name
        # Residual writer the load_config lever cannot reach: agent.MOOD_FILE
        # is resolved once at import time (agent.py:879), so save_mood keeps
        # hitting the human's real mood.json unless the constant itself is
        # redirected. conversation.json is safe because _conversation_file()
        # (agent.py:78) re-resolves through memory_path() on every call.
        mood_patcher = mock.patch.object(
            agent, "MOOD_FILE", os.path.join(temporary.name, "mood.json"))
        mood_patcher.start()
        self.addCleanup(mood_patcher.stop)
        self.path = Path(temporary.name) / "task_ledger.json"
        self.window = None
        self.assertTrue(Path(config.memory_dir()).samefile(
            Path(temporary.name)))
        self.assertTrue(Path(config.memory_path("conversation.json")
                             ).is_relative_to(Path(temporary.name)))

    def tearDown(self):
        if self.window is not None:
            self.window.close()
            self.window.deleteLater()
            self.app.processEvents()
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

    def open_window(self):
        self.window = g.AgentWindow(task_ledger_path=self.path)
        self.window.resize(1480, 820)
        self.window.show()
        self.window.show_greeting()
        for _ in range(10):
            self.app.processEvents()
        return self.window

    def add_task(self, title):
        task = self.window.task_ledger.add_task(title)
        self.window._refresh_task_ledger()
        self.app.processEvents()
        return task

    def card(self):
        cards = self.window.chat._body.findChildren(g.TaskLedgerCard)
        self.assertEqual(len(cards), 1)
        return cards[0]

    @staticmethod
    def button_with(buttons, *, action=None, task_id=None):
        return next(
            button for button in buttons
            if (action is None or button.property("action") == action)
            and (task_id is None or button.property("taskId") == task_id)
        )

    def test_chat_card_is_visible_and_excluded_from_copy_all(self):
        window = self.open_window()
        card = self.card()
        window.chat.add_message(g.UserMessage("hello"), fade=False)
        self.add_task("Private ledger title")

        self.assertTrue(card.isVisible())
        self.assertFalse(hasattr(card, "raw_text"))
        self.assertEqual(window._chat_as_text(), "You: hello")
        self.assertIn("1 open", card.summary_label.text())

    def test_add_from_chat_updates_storage_card_and_workspace_immediately(self):
        window = self.open_window()
        card = self.card()

        with mock.patch.object(g.QInputDialog, "getText",
                               return_value=("Ship the ledger", True)):
            card.add_button.click()
        self.app.processEvents()

        self.assertEqual(window.task_ledger.list_tasks()[0]["title"],
                         "Ship the ledger")
        self.assertIn("1 open", card.summary_label.text())
        self.assertIn("1 open", window.task_workspace.ledger_summary.text())
        self.assertTrue(any(
            "Ship the ledger" in button.text()
            for button in window.task_workspace.ledger_buttons))

    def test_main_turn_worker_receives_the_shared_ledger(self):
        window = self.open_window()
        worker = mock.Mock()

        with mock.patch.object(g, "AgentWorker", return_value=worker) as factory, \
                mock.patch.object(window, "_reset_task_context_if_new"):
            window._start_agent_turn("Add a task", persist_history=False)

        self.assertIs(factory.call_args.kwargs["task_ledger"], window.task_ledger)
        worker.ledger_updated.connect.assert_called_once_with(
            window._on_worker_ledger_updated)
        window._end_turn()

    def test_worker_thread_update_refreshes_card_and_workspace_on_gui_thread(self):
        window = self.open_window()
        card = self.card()
        callback_threads = []

        class FakeAgent:
            def run_agent_turn(self, text, history, on_step=None,
                               stop_event=None, copilot_approval_handler=None,
                               task_ledger_instance=None,
                               task_update_handler=None, qoder_runtime=None):
                task_ledger_instance.add_task("Added by agent")
                callback_threads.append(threading.get_ident())
                task_update_handler()
                return ["Done"]

            def save_conversation_history(self, history):
                pass

        fake_agent = FakeAgent()
        refresh_threads = []
        original_refresh = window._refresh_task_ledger

        def refresh_on_qt_thread():
            refresh_threads.append(threading.get_ident())
            original_refresh()

        worker = g.AgentWorker(
            "Add a task", [], stop_event=threading.Event(),
            persist_history=False, task_ledger=window.task_ledger)
        worker.ledger_updated.connect(refresh_on_qt_thread)
        spy = QSignalSpy(window.ledger_updated)
        with mock.patch.object(g, "get_agent", return_value=fake_agent):
            worker.start()
            worker._thread.join(timeout=5)
        self.assertFalse(worker._thread.is_alive())
        self.app.processEvents()

        self.assertEqual(callback_threads, [worker._thread.ident])
        self.assertNotEqual(callback_threads[0], threading.get_ident())
        self.assertEqual(refresh_threads, [threading.get_ident()])
        self.assertGreaterEqual(spy.count(), 1)
        self.assertIn("1 open", card.summary_label.text())
        self.assertIn("1 open", window.task_workspace.ledger_summary.text())
        self.assertTrue(any(
            "Added by agent" in button.text()
            for button in window.task_workspace.ledger_buttons))
        self.assertEqual(window.task_ledger.list_tasks()[0]["title"],
                         "Added by agent")

    def test_chat_lifecycle_tools_refresh_the_card_and_workspace(self):
        window = self.open_window()
        first = self.add_task("First")
        second = self.add_task("Second")
        agent._set_task_runtime(
            window.task_ledger, window._on_worker_ledger_updated)
        self.addCleanup(agent._clear_task_runtime)

        activated = agent.execute_tool({
            "tool": "activate_task", "input": "Second"})
        focused = agent.execute_tool({
            "tool": "focus_task", "input": "First"})
        self.app.processEvents()

        self.assertEqual(activated, "Activated task: Second [active]")
        self.assertEqual(focused, "Focused task: First [planned]")
        tasks = {task["id"]: task for task in window.task_ledger.list_tasks()}
        self.assertEqual(tasks[first["id"]]["status"], "planned")
        self.assertEqual(tasks[second["id"]]["status"], "active")
        self.assertEqual(window.task_ledger.focused_task_id, first["id"])
        self.assertEqual(self.card().focused_task_id, first["id"])
        self.assertEqual(window.task_workspace.focused_task_id, first["id"])
        self.assertIn("1 active", self.card().summary_label.text())
        self.assertEqual(
            window.task_workspace.ledger_buttons[0].property("taskId"),
            first["id"])
        self.assertTrue(
            window.task_workspace.ledger_buttons[0].property("focused"))

    def test_cancelled_worker_mutation_still_refreshes_the_current_chat(self):
        window = self.open_window()
        mutation_started = threading.Event()
        allow_mutation = threading.Event()
        mutation_finished = threading.Event()

        class FakeAgent:
            def run_agent_turn(self, text, history, on_step=None,
                               stop_event=None, copilot_approval_handler=None,
                               task_ledger_instance=None,
                               task_update_handler=None, qoder_runtime=None):
                mutation_started.set()
                if not allow_mutation.wait(timeout=5):
                    raise TimeoutError("GUI test did not release the mutation")
                task_ledger_instance.add_task("Persisted during cancellation")
                task_update_handler()
                mutation_finished.set()
                return ["Done"]

            def save_conversation_history(self, history):
                pass

        with mock.patch.object(g, "get_agent", return_value=FakeAgent()):
            window._start_agent_turn("Add a task", persist_history=False)
            worker = window._worker
            try:
                self.assertTrue(mutation_started.wait(timeout=5))
                window.new_chat()
                allow_mutation.set()
                self.assertTrue(mutation_finished.wait(timeout=5))
                worker._thread.join(timeout=5)
            finally:
                allow_mutation.set()
                if worker._thread.is_alive():
                    worker._thread.join(timeout=5)
        self.app.processEvents()

        self.assertFalse(worker._thread.is_alive())
        self.assertEqual(window.task_ledger.list_tasks()[0]["title"],
                         "Persisted during cancellation")
        self.assertIn("1 open", self.card().summary_label.text())
        self.assertIn("1 open", window.task_workspace.ledger_summary.text())

    def test_workspace_click_emits_qt_signal_and_updates_chat_focus(self):
        window = self.open_window()
        first = self.add_task("First")
        second = self.add_task("Second")
        spy = QSignalSpy(window.ledger_updated)
        button = self.button_with(
            window.task_workspace.ledger_buttons, task_id=second["id"])

        button.click()
        self.app.processEvents()

        self.assertGreaterEqual(spy.count(), 1)
        self.assertEqual(window.task_ledger.focused_task_id, second["id"])
        self.assertEqual(self.card().focused_task_id, second["id"])
        self.assertNotEqual(first["id"], second["id"])

    def test_chat_click_updates_workspace_and_keeps_focused_task_visible(self):
        window = self.open_window()
        self.add_task("First")
        self.add_task("Second")
        third = self.add_task("Third")
        button = self.button_with(
            self.card().task_buttons, task_id=third["id"])

        button.click()
        self.app.processEvents()

        self.assertEqual(window.task_ledger.focused_task_id, third["id"])
        self.assertEqual(window.task_workspace.focused_task_id, third["id"])
        self.assertEqual(len(window.task_workspace.ledger_buttons), 2)
        self.assertEqual(
            window.task_workspace.ledger_buttons[0].property("taskId"),
            third["id"])

    def test_card_lifecycle_controls_persist_each_transition(self):
        window = self.open_window()
        task = self.add_task("Lifecycle task")
        card = self.card()

        self.button_with(card.findChildren(QPushButton),
                         action="start", task_id=task["id"]).click()
        self.assertEqual(window.task_ledger.list_tasks()[0]["status"], "active")

        self.button_with(card.findChildren(QPushButton),
                         action="done", task_id=task["id"]).click()
        completed = window.task_ledger.list_tasks()[0]
        self.assertEqual(completed["status"], "done")
        self.assertIsNotNone(completed["completed_at"])

        self.button_with(card.findChildren(QPushButton),
                         action="reopen", task_id=task["id"]).click()
        reopened = window.task_ledger.list_tasks()[0]
        self.assertEqual(reopened["status"], "planned")
        self.assertIsNone(reopened["completed_at"])

        with mock.patch.object(
                g.QMessageBox, "question",
                return_value=g.QMessageBox.StandardButton.Yes):
            self.button_with(card.findChildren(QPushButton),
                             action="delete", task_id=task["id"]).click()
        self.assertEqual(window.task_ledger.list_tasks(), [])

    def test_task_titles_render_as_literal_plain_text(self):
        self.open_window()
        title = '<b>literal</b> & "quoted"'
        task = self.add_task(title)
        button = self.button_with(
            self.card().task_buttons, task_id=task["id"])

        self.assertIn(title, button.text())
        self.assertNotIn("<b>literal</b>", self.card().summary_label.text())

    def test_workspace_keeps_live_activity_visible_beside_two_tasks(self):
        window = self.open_window()
        self.add_task("First ledger task")
        self.add_task("Second ledger task")
        workspace = window.task_workspace
        workspace.set_task_title("Organize Downloads")
        workspace.set_activity([
            "Action: read_file(Downloads) -> Result: 12 files found",
            "Action: inspect_files -> Result: three archives detected",
            "Action: verify_output -> Result: destination is writable",
            "Waiting for the next approved step",
        ])
        self.app.processEvents()

        self.assertEqual(workspace.height(), g.TASK_WORKSPACE_H)
        self.assertEqual(len(workspace.ledger_buttons), 2)
        self.assertTrue(workspace.task_label.isVisible())
        self.assertTrue(workspace.steps_label.isVisible())
        self.assertGreaterEqual(workspace.steps_label.height(), 44)
        bottom = workspace.steps_label.mapTo(
            workspace, QPoint(0, workspace.steps_label.height())).y()
        self.assertLessEqual(bottom, workspace.height() - 10)
        self.assertIn("12 files found", workspace.steps_text())

    def test_new_chat_recreates_the_card_without_losing_ledger_state(self):
        window = self.open_window()
        self.add_task("Persistent across chats")
        agent = mock.Mock()

        with mock.patch.object(g, "get_agent", return_value=agent):
            window.new_chat()
        self.app.processEvents()

        self.assertEqual(len(window.chat._body.findChildren(g.TaskLedgerCard)), 1)
        self.assertEqual(window.task_ledger.list_tasks()[0]["title"],
                         "Persistent across chats")
        self.assertIn("1 open", window.task_workspace.ledger_summary.text())
        agent.save_conversation_history.assert_called_once_with([])

    def test_replacing_card_does_not_accumulate_signal_receivers(self):
        window = self.open_window()

        def receiver_count():
            return window.receivers("2ledger_updated(PyObject)")

        initial = receiver_count()
        for _ in range(3):
            with mock.patch.object(g, "get_agent", return_value=mock.Mock()):
                window.new_chat()
            self.app.processEvents()
            self.assertEqual(receiver_count(), initial)
        self.assertEqual(len(window.chat._body.findChildren(g.TaskLedgerCard)), 1)
        self.add_task("Still synchronized after resets")
        self.assertIn("1 open", self.card().summary_label.text())
        self.assertIn("1 open", window.task_workspace.ledger_summary.text())

    def test_workspace_shows_at_most_two_open_tasks(self):
        window = self.open_window()
        self.add_task("One")
        self.add_task("Two")
        self.add_task("Three")

        self.assertEqual(len(window.task_workspace.ledger_buttons), 2)
        self.assertIn("3 open", window.task_workspace.ledger_summary.text())

    def test_corruption_after_startup_is_rendered_without_escaping_refresh(self):
        window = self.open_window()
        self.add_task("Before corruption")
        original = b'{"version": 1, "tasks": ['
        self.path.write_bytes(original)
        spy = QSignalSpy(window.ledger_updated)

        try:
            window._refresh_task_ledger()
            window._on_task_action_requested("focus", "missing")
        except g.task_ledger.TaskLedgerError as exc:
            self.fail(f"Ledger refresh escaped the Qt slot: {exc}")

        state = spy.at(spy.count() - 1)[0]
        self.assertEqual(state["tasks"], [])
        self.assertIsNone(state["focused_task_id"])
        self.assertIn("invalid JSON", state["error"])
        self.assertTrue(self.card().error_label.isVisible())
        self.assertFalse(self.card().add_button.isEnabled())
        self.assertIn("unavailable", window.task_workspace.ledger_summary.text())
        self.assertEqual(self.path.read_bytes(), original)

    def test_successful_refresh_recovers_after_storage_error(self):
        window = self.open_window()
        self.add_task("Recover me")
        valid = self.path.read_bytes()
        self.path.write_bytes(b'{"version": 1, "tasks": [')
        window._refresh_task_ledger()
        self.assertTrue(self.card().error_label.isVisible())
        self.assertFalse(self.card().add_button.isEnabled())

        self.path.write_bytes(valid)
        window.task_ledger.add_task("Added after recovery")
        window._on_worker_ledger_updated()

        self.assertFalse(self.card().error_label.isVisible())
        self.assertTrue(self.card().add_button.isEnabled())
        self.assertIn("2 open", self.card().summary_label.text())
        self.assertIn("2 open", window.task_workspace.ledger_summary.text())

    def test_worker_refresh_preserves_manual_validation_error(self):
        window = self.open_window()
        task = self.add_task("Manual lifecycle")
        window._on_task_action_requested("start", task["id"])
        window._on_task_action_requested("start", task["id"])
        self.assertIn("Only planned tasks", self.card().error_label.text())

        window.task_ledger.add_task("Added by agent")
        window._on_worker_ledger_updated()

        self.assertIn("Only planned tasks", self.card().error_label.text())
        self.assertTrue(self.card().error_label.isVisible())
        self.assertFalse(self.card().add_button.isEnabled())

    def test_qoder_approval_card_approve_deny_and_timeout(self):
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        self.assertIn("Fix the parser crash on empty input", card.text())
        seen = []
        card.resolved.connect(seen.append)
        card.approve_btn.click()
        self.assertEqual(seen, [True])
        denied = g.QoderApprovalCard(
            qoder_payload(request_id="two", timeout_seconds=0.01))
        denied_seen = []
        denied.resolved.connect(denied_seen.append)
        deadline = time.monotonic() + 1
        while not denied_seen and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)
        self.assertEqual(denied_seen, [False])

    def test_qoder_approval_card_states_the_bargain(self):
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        text = card.text()
        self.assertIn("Fix the parser crash on empty input", text)
        # Item B's promise to the human: the commit the diff is measured against.
        self.assertIn(BASE_COMMIT, text)
        self.assertIn("kestrel-qoder", text)
        # Item D: the powers line appears verbatim, because headless -p has no
        # interactive approval channel and this card is the only veto.
        self.assertIn(POWERS, text)
        self.assertIn("without asking again", text)
        self.assertIn(POLICY, text)
        self.assertIn("AgentBot-qoder-workspace", text)

    def test_qoder_approval_card_has_no_ide_route_language_left(self):
        # The retired IDE route drove Qoder with keystrokes and read a screenshot
        # back. Any of that surviving here would describe a mechanism that no
        # longer exists, on the one surface the human relies on.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        text = card.text().casefold()
        for stale in ("ctrl+l", "ctrl+v", "screenshot", "permission prompt",
                      "own permission"):
            self.assertNotIn(stale, text)

    def test_qoder_approval_card_exposes_an_editable_verify_command(self):
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        self.assertIsInstance(card.verify_edit, QLineEdit)
        self.assertEqual(card.verify_command(), PROPOSED_CMD)
        self.assertEqual(card.verify_edit.text(), PROPOSED_CMD)
        # The bridge copies the payload shallowly, so mutating a top-level string
        # is invisible to agent.py. The nested ref is the only channel, and the
        # write must be synchronous: no event loop involved.
        edited = "python -m compileall ."
        card.verify_edit.setText(edited)
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], edited)
        self.assertEqual(card.verify_command(), edited)

    def test_qoder_approval_card_sends_an_emptied_field_as_empty_text(self):
        # An emptied command must travel as "", never whitespace, because
        # agent.py maps falsy to None and whitespace would reach the ledger as a
        # command that cannot run.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        card.verify_edit.setText("")
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], "")
        self.assertEqual(card.verify_command(), "")
        card.verify_edit.setText("   ")
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], "")
        self.assertEqual(card.verify_command(), "")

    def test_qoder_approval_card_bounds_the_command_at_the_ledger_cap(self):
        # Non-vacuous: the card itself calls no setMaxLength beyond the ledger's
        # own constant, so this fails if the row is a plain QLineEdit.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        self.assertEqual(card.verify_edit.maxLength(),
                         task_ledger.MAX_VERIFY_CMD_CHARS)
        card.verify_edit.setText("z" * 900)
        self.assertLessEqual(len(card.verify_cmd_ref["verify_cmd"]),
                             task_ledger.MAX_VERIFY_CMD_CHARS)
        self.assertLessEqual(len(card.verify_command()),
                             task_ledger.MAX_VERIFY_CMD_CHARS)

    def test_qoder_approval_card_writes_the_field_on_resolve(self):
        # Approving must not silently approve the string that was proposed: the
        # text in the box at the moment of the click is what travels.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        edited = "python -m unittest discover -s tests"
        card.verify_edit.setText(edited)
        card.verify_edit.setText("python -m compileall .")
        seen = []
        card.resolved.connect(
            lambda approved: seen.append((approved, dict(card.verify_cmd_ref))))
        card.approve_btn.click()
        self.assertEqual(seen, [(True, {"verify_cmd": "python -m compileall ."})])

    def test_qoder_approval_card_resolve_writes_even_without_textchanged(self):
        # Isolates the write inside resolve() itself: with textChanged suppressed
        # the ref is provably stale, so only the resolve-time write can repair it.
        # Without this leg the keystroke signal covers for the missing call and a
        # dropped self._sync_verify_cmd() in resolve() would go unnoticed.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        card.verify_edit.blockSignals(True)
        try:
            card.verify_edit.setText("python -m compileall .")
        finally:
            card.verify_edit.blockSignals(False)
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], PROPOSED_CMD)
        seen = []
        card.resolved.connect(
            lambda approved: seen.append((approved, dict(card.verify_cmd_ref))))
        card.approve_btn.click()
        self.assertEqual(seen, [(True, {"verify_cmd": "python -m compileall ."})])

    def test_qoder_approval_card_enter_in_the_command_field_does_not_resolve(self):
        # The card is the veto: Enter in a text field must never approve a
        # delegation, and it must not submit the line edit either.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload())
        spy = QSignalSpy(card.resolved)
        card.verify_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.app.processEvents()
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return,
                          Qt.KeyboardModifier.NoModifier)
        self.assertTrue(g.QApplication.sendEvent(card.verify_edit, event))
        self.assertEqual(spy.count(), 0)
        self.assertEqual(card.verify_cmd_ref["verify_cmd"], PROPOSED_CMD)
        card.verify_edit.setText("python -m compileall .")
        self.assertEqual(spy.count(), 0)
        card.deny_btn.click()
        self.assertEqual(spy.count(), 1)
        self.assertEqual(list(spy.at(0)), [False])

    def test_qoder_approval_card_tolerates_a_payload_without_a_ref(self):
        # The read-only guard suites build cards straight from agent.py, whose
        # post-approval path can survive without the nested dict. The card must
        # not raise, and its own ref must stay a dict it can write.
        window = self.open_window()
        card = g.QoderApprovalCard(qoder_payload(verify_cmd=None))
        del card.payload["verify_cmd_ref"]
        bare = g.QoderApprovalCard({
            "request_id": "bare", "task_title": "Fix parser", "goal": "tests",
            "workspace": "C:/workspace", "branch": "kestrel-qoder",
            "timeout_seconds": 180,
        })
        self.assertEqual(bare.verify_cmd_ref, {"verify_cmd": ""})
        self.assertEqual(bare.verify_command(), "")
        bare.verify_edit.setText("python -m compileall .")
        self.assertEqual(
            bare.verify_cmd_ref["verify_cmd"], "python -m compileall .")
        self.assertEqual(card.verify_command(), "")

    def test_qoder_progress_updates_existing_workspace_activity(self):
        window = self.open_window()
        window._on_qoder_progress("Qoder: Tests are still running.")
        self.assertIn("Qoder: Tests are still running.",
                      window.task_workspace.steps_text())

    def test_ledger_signal_includes_delegations_and_summary_suffix(self):
        window = self.open_window()
        task = self.add_task("Fix parser")
        window.task_ledger.activate_task(task["id"])
        window.task_ledger.focus_task(task["id"])
        window.task_ledger.start_delegation(
            task["id"], "C:/workspace", "a" * 64, 5)
        states = []
        window.ledger_updated.connect(states.append)
        window._refresh_task_ledger()
        self.assertIn(task["id"], states[-1]["delegations"])
        self.assertIn("Qoder: starting", window.task_workspace.ledger_summary.text())

    def test_startup_recovery_marks_active_delegation_unobserved(self):
        ledger = __import__("task_ledger").TaskLedger(self.path)
        task = ledger.add_task("Recover me")
        ledger.activate_task(task["id"])
        ledger.start_delegation(task["id"], "C:/workspace", "a" * 64, 5)
        window = self.open_window()
        record = window.task_ledger.get_delegation(task["id"])
        self.assertEqual(record["status"], "unobserved")
        self.assertEqual(record["error"], "MONITORING_LOST_ON_RESTART")

    def test_corrupt_ledger_is_visible_and_never_overwritten(self):
        original = b'{"version": 1, "tasks": ['
        self.path.write_bytes(original)
        window = self.open_window()
        card = self.card()

        self.assertIsNone(window.task_ledger)
        self.assertTrue(card.error_label.isVisible())
        self.assertTrue(card.error_label.text())
        self.assertIn("unavailable", window.task_workspace.ledger_summary.text())
        self.assertEqual(self.path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main(verbosity=2)
