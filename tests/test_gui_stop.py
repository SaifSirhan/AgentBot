"""GUI Stop mechanism tests (offscreen Qt).

Run: python -m unittest tests.test_gui_stop -v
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

from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QLabel,
    QMainWindow,
)

import agent_gui_qt as g  # noqa: E402
import config  # noqa: E402


class _FakeSignal:
    def connect(self, slot):
        pass

    def emit(self, *args):
        pass


class _FakeWorker:
    last = None

    def __init__(self, user_input, history, attached_paths=None,
                 stop_event=None, persist_history=True,
                 copilot_approval_handler=None, task_ledger=None,
                 qoder_runtime=None):
        self.user_input = user_input
        self.history = history
        self.attached_paths = list(attached_paths or [])
        self._stop_event = stop_event
        self.persist_history = persist_history
        self.copilot_approval_handler = copilot_approval_handler
        self.task_ledger = task_ledger
        self.qoder_runtime = qoder_runtime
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
                       task_ledger_instance=None, task_update_handler=None,
                       qoder_runtime=None):
        self.received = {
            "text": text, "history": history, "stop_event": stop_event,
            "approval_handler": copilot_approval_handler,
            "task_ledger": task_ledger_instance,
            "task_update_handler": task_update_handler,
            "qoder_runtime": qoder_runtime}
        return ["Done: ok"]

    def save_conversation_history(self, history):
        self.saved = history


class GuiStopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Isolation: redirect the conversation store (and every other
        # AgentMemory path resolved through config.memory_path) into this
        # suite's temp dir. config.memory_dir() re-reads load_config() on
        # every call and is not memoized, so this is the only lever the
        # conversation store has — AgentWindow takes no conversation kwarg.
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self._task_ledger_path = Path(temporary.name) / "task_ledger.json"
        self.window = g.AgentWindow(task_ledger_path=self._task_ledger_path)
        self.window.show()
        for _ in range(20):
            self.app.processEvents()
        # Isolation guard: the store is provably elsewhere, not just "we hope
        # the patch took". Samefile (not string equality) so a symlink or
        # 8.3-short name redirect cannot pass this check while writing home.
        self.assertTrue(Path(config.memory_dir()).samefile(
            Path(temporary.name)))
        self.assertTrue(Path(config.memory_path("conversation.json")).is_relative_to(
            Path(temporary.name)))

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        # Same flush tests/test_gui_copilot.py:69-75 does: without it this
        # suite's finished AgentWindow objects stay alive in
        # QApplication.topLevelWidgets(), which makes any whole-application
        # window count (see the Qoder card test) measure earlier tests'
        # leftovers instead of this test's windows.
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _start_processing(self, cancellable=True):
        self.window._processing = True
        self.window._turn_cancellable = cancellable

    def _ctrl_c(self):
        return self.window.eventFilter(
            self.window.input_field,
            QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C,
                      Qt.KeyboardModifier.ControlModifier))

    def _qoder_payload(self, request_id):
        return {
            "request_id": request_id, "task_title": "Fix parser",
            "goal": "tests pass", "workspace": "C:/workspace",
            "branch": "kestrel-qoder", "policy": "No secrets.",
            "monitor_limit": "30 minutes",
            "cancellation": "Qoder may still run.",
            "warning": "Denial executes nothing.", "timeout_seconds": 60,
        }

    def _pump_until(self, predicate, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return True
            time.sleep(0.005)
        return False

    def _approval_on_a_background_thread(self, request_id):
        """Block a worker-like thread inside QoderRuntimeBridge so the card is
        presented by the event loop, exactly as delegate_task would."""
        results = []
        thread = threading.Thread(
            target=lambda: results.append(
                self.window._qoder_bridge.request_approval(
                    self._qoder_payload(request_id), timeout=10)),
            daemon=True)
        thread.start()
        presented = self._pump_until(
            lambda: self.window.chat._body.findChildren(g.QoderApprovalCard))
        self.assertTrue(presented, "the approval card was never presented")
        return thread, results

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
        self.assertIs(worker.qoder_runtime, self.window._qoder_bridge)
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

    def test_worker_forwards_the_qoder_runtime_to_the_agent(self):
        runtime = mock.Mock()
        fake_agent = _FakeAgent()
        worker = g.AgentWorker("hi", [], qoder_runtime=runtime)
        with mock.patch.object(g, "get_agent", return_value=fake_agent):
            worker._run()
        self.assertIs(fake_agent.received["qoder_runtime"], runtime)

    def test_stop_cancels_active_qoder_monitor_and_warns(self):
        monitor = mock.Mock()
        monitor.is_alive.return_value = True
        self.window._qoder_monitor = monitor
        self._start_processing()
        with mock.patch.object(self.window, "show_notice") as notice:
            self._ctrl_c()
        monitor.stop.assert_called_once_with()
        notice.assert_called_once_with(
            "Monitoring stopped; Qoder may still be running.")

    def test_stop_denies_a_pending_qoder_approval(self):
        card = g.QoderApprovalCard({
            "request_id": "pending", "task_title": "Fix parser", "goal": "tests",
            "workspace": "C:/workspace", "branch": "kestrel-qoder",
            "timeout_seconds": 60,
        })
        seen = []
        card.resolved.connect(seen.append)
        self.window.chat.add_message(card, fade=False)
        self._start_processing()
        self._ctrl_c()
        self.assertEqual(seen, [False])
        self.assertTrue(card._resolved)

    def test_window_uses_an_isolated_task_ledger(self):
        """No test may touch the real AgentMemory ledger: startup recovery
        rewrites active delegations, so the window must open the temp file."""
        self.assertEqual(self.window.task_ledger.path, self._task_ledger_path)
        task = self.window.task_ledger.add_task("Isolated")
        self.window.task_ledger.activate_task(task["id"])
        self.window.task_ledger.start_delegation(
            task["id"], "C:/workspace", "a" * 64, 5)
        self.assertEqual(
            self.window.task_ledger.get_delegation(task["id"])["status"],
            "starting")
        self.assertTrue(self._task_ledger_path.exists())

    def test_bridge_approval_is_denied_by_stop(self):
        self._start_processing()
        thread, results = self._approval_on_a_background_thread("bridge-stop")
        self.window._request_stop()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [False])
        self.assertEqual(
            self.window.chat._body.findChildren(g.QoderApprovalCard), [])

    def test_bridge_approval_is_denied_by_the_kill_switch(self):
        self._start_processing()
        thread, results = self._approval_on_a_background_thread("kill-switch")
        self.window._qoder_cancel_requested.emit()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [False])
        self.assertEqual(
            self.window.chat._body.findChildren(g.QoderApprovalCard), [])

    def test_approval_clicked_during_shutdown_is_denied(self):
        self._start_processing()
        thread, results = self._approval_on_a_background_thread("mid-shutdown")
        card = self.window.chat._body.findChildren(g.QoderApprovalCard)[0]
        self.window._shutting_down = True
        card.approve_btn.click()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [False])
        self.assertEqual(
            self.window.chat._body.findChildren(g.QoderApprovalCard), [])

    def test_quit_app_denies_a_pending_qoder_approval(self):
        import contextlib
        self._start_processing()
        thread, results = self._approval_on_a_background_thread("quit")
        window = self.window
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                g, "get_agent", return_value=mock.Mock()))
            stack.enter_context(mock.patch.object(window, "_stop_event_bus"))
            stack.enter_context(mock.patch.object(
                window, "_stop_telegram_doc_service"))
            stack.enter_context(mock.patch.object(
                window, "_telegram_service", None))
            stack.enter_context(mock.patch.object(
                window, "_wake_word_service", None))
            stack.enter_context(mock.patch.object(
                window, "_spontaneous_timer", None))
            stack.enter_context(mock.patch.object(window, "_media_poller", None))
            stack.enter_context(mock.patch.object(window, "_media_timer", None))
            stack.enter_context(mock.patch("os_control.stop_kill_switch"))
            stack.enter_context(mock.patch(
                "os_control.set_gui_visibility_handlers"))
            stack.enter_context(mock.patch(
                "os_control.set_gui_capture_handler"))
            stack.enter_context(mock.patch("browser_agent.shutdown"))
            stack.enter_context(mock.patch("browser_agent.set_approval_handler"))
            stack.enter_context(mock.patch.object(self.app, "quit"))
            window.quit_app()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [False])
        self.assertEqual(
            window.chat._body.findChildren(g.QoderApprovalCard), [])
        self.assertTrue(window._stop_event.is_set())

    def test_plain_function_slot_presents_the_qoder_card(self):
        """A direct call (or a plain-function connection) has sender() None;
        it must present the card, not silently deny the delegation."""
        self._start_processing()
        payload = self._qoder_payload("no-sender")
        payload["future"] = None
        self.window._show_qoder_approval(payload)
        cards = self.window.chat._body.findChildren(g.QoderApprovalCard)
        self.assertEqual(len(cards), 1)
        self.assertFalse(cards[0]._resolved)
        # Review Finding 3: the single-window constraint has to hold *while the
        # Qoder card is on screen*. These are the counts ported literally from
        # tests/test_gui_copilot.py:137 (QMainWindow) and :139 (QDialog); they
        # only measure this test because the tearDown above now flushes
        # DeferredDelete the way copilot's does. The card must stay an inline
        # child of chat._body, as copilot asserts at :119-120 and :179.
        self.app.processEvents()
        self.assertTrue(cards[0].isVisibleTo(self.window))
        self.assertEqual(
            len(self.window.chat._body.findChildren(g.QoderApprovalCard)), 1)
        top_level = self.app.topLevelWidgets()
        self.assertEqual(sum(isinstance(x, QMainWindow) for x in top_level), 1)
        self.assertFalse(any(isinstance(x, QDialog) for x in top_level))

    def test_qoder_approval_card_tolerates_a_malformed_timeout(self):
        card = g.QoderApprovalCard({
            "request_id": "bad-timeout", "task_title": "Fix parser",
            "timeout_seconds": "soon",
        })
        self.assertEqual(card._remaining_ms, 60000)

    def test_shutdown_cancels_qoder_without_a_long_join(self):
        monitor = mock.Mock()
        monitor.is_alive.return_value = True
        self.window._qoder_monitor = monitor
        started = time.monotonic()
        self.window._on_about_to_quit()
        self.assertLess(time.monotonic() - started, 0.5)
        monitor.stop.assert_called_once_with()
        self.assertLessEqual(monitor.join.call_args.kwargs["timeout"], 0.25)

    def test_new_chat_cancels_monitor_and_keeps_the_warning_visible(self):
        monitor = mock.Mock()
        monitor.is_alive.return_value = True
        self.window._qoder_monitor = monitor
        with mock.patch.object(self.window, "show_notice") as notice:
            self.window.new_chat()
        monitor.stop.assert_called_once_with()
        notice.assert_called_once_with(
            "Monitoring stopped; Qoder may still be running.")
        self.assertIn("Monitoring stopped; Qoder may still be running.",
                      self.window.task_workspace.steps_text())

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
