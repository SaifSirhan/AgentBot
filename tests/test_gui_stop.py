"""GUI Stop mechanism tests (offscreen Qt).

Run: python -m unittest tests.test_gui_stop -v
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import agent_gui_qt as g  # noqa: E402


class _FakeSignal:
    def connect(self, slot):
        pass

    def emit(self, *args):
        pass


class _FakeWorker:
    last = None

    def __init__(self, user_input, history, attached_paths=None,
                 stop_event=None, persist_history=True,
                 copilot_approval_handler=None, task_ledger=None):
        self.user_input = user_input
        self.history = history
        self.attached_paths = list(attached_paths or [])
        self._stop_event = stop_event
        self.persist_history = persist_history
        self.copilot_approval_handler = copilot_approval_handler
        self.task_ledger = task_ledger
        self.started = False
        self.completed = _FakeSignal()
        self.failed = _FakeSignal()
        self.step = _FakeSignal()
        self.ledger_updated = _FakeSignal()
        _FakeWorker.last = self

    def start(self):
        self.started = True


class _FakeAgent:
    def __init__(self):
        self.received = None
        self.saved = None

    def run_agent_turn(self, text, history, on_step=None, stop_event=None,
                       copilot_approval_handler=None,
                       task_ledger_instance=None, task_update_handler=None):
        self.received = {
            "text": text, "history": history, "stop_event": stop_event,
            "approval_handler": copilot_approval_handler,
            "task_ledger": task_ledger_instance,
            "task_update_handler": task_update_handler}
        return ["Done: ok"]

    def save_conversation_history(self, history):
        self.saved = history


class GuiStopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = g.AgentWindow()
        self.window.show()
        for _ in range(20):
            self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def _start_processing(self, cancellable=True):
        self.window._processing = True
        self.window._turn_cancellable = cancellable

    def _ctrl_c(self):
        return self.window.eventFilter(
            self.window.input_field,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C,
                      Qt.KeyboardModifier.ControlModifier))

    def test_ctrl_c_in_the_input_interrupts_and_echoes(self):
        """The stop button is gone; Ctrl+C is the keyboard equivalent and the
        shell echoes it the way a terminal does."""
        self._start_processing()
        with mock.patch.object(self.window.chat, "add_message") as posted:
            consumed = self._ctrl_c()
        self.assertTrue(consumed)
        self.assertTrue(self.window._stop_requested)
        self.assertTrue(self.window._stop_event.is_set())
        echoed = any(
            "^C" in (msg.findChild(QLabel).text()
                     if msg.findChild(QLabel) else "")
            for call in posted.call_args_list for msg in [call.args[0]])
        self.assertTrue(echoed, "Ctrl+C must print ^C to the terminal")

    def test_ctrl_c_copies_when_text_is_selected(self):
        self._start_processing()
        self.window.input_field.setPlainText("copy me")
        self.window.input_field.selectAll()
        with mock.patch.object(self.window.chat, "add_message"):
            consumed = self._ctrl_c()
        self.assertFalse(consumed, "selection must still copy")
        self.assertFalse(self.window._stop_event.is_set())

    def test_ctrl_c_at_an_idle_prompt_clears_the_line(self):
        self.window.input_field.setPlainText("half-typed")
        with mock.patch.object(self.window.chat, "add_message") as posted:
            consumed = self._ctrl_c()
        self.assertTrue(consumed)
        self.assertEqual(self.window.input_field.toPlainText(), "")
        self.assertFalse(self.window._stop_requested)
        self.assertTrue(posted.called)

    def test_second_ctrl_c_is_a_no_op(self):
        called = []
        self._start_processing()
        self.window._stop_requested = True
        self.window._stop_event.set()
        with mock.patch.object(self.window, "set_status",
                               side_effect=lambda *a, **k: called.append(a)):
            self._ctrl_c()
        self.assertEqual(called, [])

    def test_escape_on_the_window_requests_stop(self):
        self._start_processing()
        QTest.keyPress(self.window, Qt.Key.Key_Escape)
        self.assertTrue(self.window._stop_requested)
        self.assertTrue(self.window._stop_event.is_set())

    def test_escape_in_the_input_field_requests_stop(self):
        self._start_processing()
        event = QKeyEvent(
            QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape,
            Qt.KeyboardModifier.NoModifier)
        consumed = self.window.eventFilter(self.window.input_field, event)
        self.assertTrue(consumed)
        self.assertTrue(self.window._stop_event.is_set())

    def test_non_cancellable_work_ignores_ctrl_c(self):
        self._start_processing(cancellable=False)
        self._ctrl_c()
        self.assertFalse(self.window._stop_requested)
        self.assertFalse(self.window._stop_event.is_set())

    def test_new_turn_resets_stop_and_installs_a_fresh_event(self):
        old_event = self.window._stop_event
        self.window._stop_requested = True
        old_event.set()
        with mock.patch.object(g, "AgentWorker", _FakeWorker), \
                mock.patch.object(self.window, "_reset_task_context_if_new"):
            self.window._start_agent_turn("hello")
        worker = _FakeWorker.last
        self.assertIs(worker._stop_event, self.window._stop_event)
        self.assertIsNot(worker._stop_event, old_event)
        self.assertFalse(worker._stop_event.is_set())
        self.assertFalse(self.window._stop_requested)
        self.assertTrue(self.window._turn_cancellable)
        self.assertIs(
            worker.copilot_approval_handler, self.window._copilot_bridge)
        self.assertIsNotNone(worker.copilot_approval_handler)
        self.assertIs(worker.task_ledger, self.window.task_ledger)
        self.assertTrue(worker.started)

        self.window._end_turn()
        self.assertFalse(self.window._processing)
        self.assertFalse(self.window._turn_cancellable)

    def test_worker_forwards_the_stop_event_to_the_agent(self):
        event = g.threading.Event()
        fake_agent = _FakeAgent()
        worker = g.AgentWorker("hi", [], stop_event=event)
        with mock.patch.object(g, "get_agent", return_value=fake_agent):
            worker._run()
        self.assertEqual(fake_agent.received["text"], "hi")
        self.assertIs(fake_agent.received["stop_event"], event)

    def test_ephemeral_worker_copies_history_and_skips_persistence(self):
        history = ["System: existing context"]
        fake_agent = _FakeAgent()
        worker = g.AgentWorker(
            "private voice words", history, persist_history=False)
        with mock.patch.object(g, "get_agent", return_value=fake_agent):
            worker._run()
        self.assertEqual(history, ["System: existing context"])
        self.assertIsNot(fake_agent.received["history"], history)
        self.assertIn(
            "User: private voice words", fake_agent.received["history"])
        self.assertIsNone(fake_agent.saved)

    def test_text_worker_still_mutates_and_persists_history(self):
        history = ["System: existing context"]
        fake_agent = _FakeAgent()
        worker = g.AgentWorker("remember this", history)
        with mock.patch.object(g, "get_agent", return_value=fake_agent):
            worker._run()
        self.assertIn("User: remember this", history)
        self.assertIs(fake_agent.received["history"], history)
        self.assertIs(fake_agent.saved, history)


if __name__ == "__main__":
    unittest.main()
