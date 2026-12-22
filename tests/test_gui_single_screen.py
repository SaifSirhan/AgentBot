"""Single-screen Kestrel workspace contract (offscreen Qt).

Run: python -m unittest tests.test_gui_single_screen -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QFrame,
    QMainWindow,
    QSplitter,
    QToolButton,
)

import agent_gui_qt as g  # noqa: E402
import config  # noqa: E402


class SingleScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Isolation: this suite reaches the real conversation store through
        # get_agent(); redirect it into this temp dir via the only available
        # lever (config.load_config feeds the unmemoized memory_dir()).
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = g.AgentWindow(
            task_ledger_path=Path(temporary.name) / "task_ledger.json")
        self.window.resize(1480, 820)
        self.window.show()
        for _ in range(10):
            self.app.processEvents()
        self.addCleanup(self.window.deleteLater)
        self.assertTrue(Path(config.memory_dir()).samefile(
            Path(temporary.name)))
        self.assertTrue(Path(config.memory_path("conversation.json")
                             ).is_relative_to(Path(temporary.name)))

    def tearDown(self):
        self.window.close()
        self.app.processEvents()

    def test_one_window_has_no_utility_panel_and_only_approved_splitters(self):
        # Two seams are allowed, no more: chat/workspace and the two workspace
        # columns. Anything else is a panel the single-screen shell rejected.
        self.assertEqual(
            sorted(splitter.objectName()
                   for splitter in self.window.findChildren(QSplitter)),
            ["chatSplit", "taskColumns"],
        )
        self.assertFalse(self.window.findChildren(g.RightPanel))
        self.assertIsInstance(self.window, QMainWindow)
        self.assertEqual(len(self.window.findChildren(QMainWindow)), 0)
        for name in ("nav_rail", "workspace", "owl_stage", "task_workspace",
                     "composer", "state_bar"):
            with self.subTest(widget=name):
                self.assertIsNotNone(getattr(self.window, name, None))
                self.assertTrue(getattr(self.window, name).isVisible())

    def test_chat_and_workspace_share_a_vertical_splitter(self):
        splitter = getattr(self.window, "chat_splitter", None)
        self.assertIsNotNone(splitter)
        self.assertEqual(splitter.orientation(), g.Qt.Orientation.Vertical)
        panes = [splitter.widget(index) for index in range(splitter.count())]
        self.assertEqual(panes, [self.window.page_stack,
                                 self.window.task_workspace])
        page_bottom = self.window.page_stack.geometry().bottom()
        workspace_top = self.window.task_workspace.geometry().top()
        self.assertGreaterEqual(workspace_top, page_bottom)

    def test_task_workspace_columns_share_a_horizontal_splitter(self):
        columns = self.window.task_workspace.columns
        self.assertEqual(columns.orientation(), g.Qt.Orientation.Horizontal)
        self.assertEqual(columns.count(), 2)
        self.assertIs(columns.widget(0),
                      self.window.task_workspace.task_label.parentWidget())
        self.assertIs(columns.widget(1),
                      self.window.task_workspace.ledger_summary.parentWidget())

        total = sum(columns.sizes())
        live_width = columns.widget(0).width()
        columns.setSizes([total - live_width, live_width])
        self.app.processEvents()
        self.assertLess(columns.widget(0).width(), live_width)
        self.assertGreater(columns.widget(1).width(), columns.widget(0).width())

        # A swap alone never squeezes a column past its floor at this width, so
        # drive each side shut to prove the minimums are real. Measured: with the
        # minimums a crushed column stops at exactly TASK_COLUMN_MIN_W; without
        # them it goes to 108px and the task title becomes unreadable.
        for sizes in ((0, 4000), (4000, 0)):
            with self.subTest(sizes=sizes):
                columns.setSizes(list(sizes))
                self.app.processEvents()
                for index in (0, 1):
                    self.assertGreaterEqual(
                        columns.widget(index).width(), g.TASK_COLUMN_MIN_W)

    def test_dragging_the_seam_changes_the_workspace_height(self):
        splitter = self.window.chat_splitter
        workspace = self.window.task_workspace
        start = workspace.height()
        self.assertEqual(start, g.TASK_WORKSPACE_H)

        handle = splitter.handle(1)
        self.assertIsNotNone(handle)
        # A vertical splitter lays its handle out as a full-width band that is
        # SPLITTER_HANDLE_W tall; the width is the splitter's own.
        self.assertEqual(handle.height(), g.SPLITTER_HANDLE_W)
        self.assertEqual(handle.width(), splitter.width())
        QTest.mousePress(handle, g.Qt.MouseButton.LeftButton,
                         pos=QPoint(handle.width() // 2, handle.height() // 2))
        QTest.mouseMove(handle, pos=QPoint(handle.width() // 2, -140))
        QTest.mouseRelease(handle, g.Qt.MouseButton.LeftButton,
                           pos=QPoint(handle.width() // 2, -140))
        self.app.processEvents()
        self.assertGreater(workspace.height(), start)

        # Drive the seam to each end and confirm neither pane can be crushed.
        # The chat pane's own content already demands more height than
        # CHAT_PANE_MIN_H, so the floor is a declared safety net rather than the
        # binding constraint today; it is pinned directly because a leaner page
        # in the stack is exactly when the splitter has to stop the transcript
        # disappearing.
        self.assertEqual(
            self.window.page_stack.minimumHeight(), g.CHAT_PANE_MIN_H)
        for sizes in ((0, 4000), (4000, 0)):
            with self.subTest(sizes=sizes):
                splitter.setSizes(list(sizes))
                self.app.processEvents()
                self.assertGreaterEqual(
                    self.window.page_stack.height(), g.CHAT_PANE_MIN_H)
                self.assertGreaterEqual(
                    workspace.height(), g.TASK_WORKSPACE_MIN_H)

    def test_workspace_height_survives_a_chat_turn(self):
        splitter = self.window.chat_splitter
        splitter.setSizes([300, 320])
        self.app.processEvents()
        wanted = self.window.task_workspace.height()
        self.assertNotEqual(wanted, g.TASK_WORKSPACE_H)

        worker = mock.Mock()
        with mock.patch.object(g, "AgentWorker", return_value=worker), \
                mock.patch.object(self.window, "_reset_task_context_if_new"), \
                mock.patch.object(g, "_tts_is_speaking", return_value=False):
            self.window._start_agent_turn("Organize Downloads")
            self.app.processEvents()
            self.window._on_worker_step(
                "Action: read_file(Downloads) -> Result: 12 files found")
            self.window.chat.add_message(
                g.AssistantMessage("Organised 12 files.",
                                   ["read_file(Downloads)"]), fade=False)
            self.window._end_turn()
            self.app.processEvents()

        self.assertEqual(splitter.sizes()[1], wanted)
        self.assertEqual(self.window.task_workspace.height(), wanted)
        self.assertTrue(self.window.task_workspace.isVisible())

    def test_composer_stays_pinned_and_bounded_below_the_workspace(self):
        splitter = self.window.chat_splitter
        composer = self.window.composer
        composer_height = composer.height()
        self.assertNotIn(composer,
                         [splitter.widget(index)
                          for index in range(splitter.count())])

        splitter.setSizes([280, 420])
        self.app.processEvents()

        self.assertEqual(composer.height(), composer_height)
        self.assertLessEqual(self.window.input_field.height(), g.INPUT_LINE_H)
        composer_top = composer.mapTo(self.window, QPoint(0, 0)).y()
        workspace_bottom = self.window.task_workspace.mapTo(
            self.window,
            QPoint(0, self.window.task_workspace.height())).y()
        self.assertGreaterEqual(composer_top, workspace_bottom)
        state_bar_top = self.window.state_bar.mapTo(self.window, QPoint(0, 0)).y()
        self.assertGreaterEqual(state_bar_top, composer_top)

    def test_navigation_has_the_six_approved_destinations(self):
        rail = getattr(self.window, "nav_rail", None)
        self.assertIsNotNone(rail)
        self.assertEqual(
            list(rail.buttons),
            ["Kestrel", "Tasks", "Files", "Voice", "Memory", "Settings"],
        )
        for label, button in rail.buttons.items():
            with self.subTest(label=label):
                self.assertIsInstance(button, QToolButton)
                self.assertEqual(button.text(), label)
                self.assertTrue(button.isVisible())

    def test_primary_text_column_is_exactly_twenty_pixels_wider(self):
        column = getattr(self.window, "conversation_column", None)
        self.assertIsNotNone(column)
        self.assertEqual(g.TEXT_COLUMN_BASELINE_W, 900)
        self.assertEqual(g.TEXT_COLUMN_W, 920)
        self.assertEqual(column.width(), g.TEXT_COLUMN_W)
        self.assertGreaterEqual(
            self.window.chat.viewport().width(), g.TEXT_COLUMN_BASELINE_W)

    def test_large_owl_stage_is_beside_not_over_the_chat(self):
        stage = getattr(self.window, "owl_stage", None)
        self.assertIsNotNone(stage)
        self.assertGreaterEqual(stage.width(), 300)
        self.assertGreaterEqual(stage.height(), 400)
        chat_right = self.window.chat.mapTo(
            self.window, QPoint(self.window.chat.width(), 0)).x()
        stage_left = stage.mapTo(self.window, QPoint(0, 0)).x()
        self.assertLessEqual(chat_right, stage_left)
        self.assertIsNotNone(stage.pet.sprite)
        self.assertTrue(stage.pet.testAttribute(
            g.Qt.WidgetAttribute.WA_TransparentForMouseEvents))

    def test_live_task_steps_reach_the_integrated_workspace(self):
        task = getattr(self.window, "task_workspace", None)
        self.assertIsNotNone(task)
        task.set_task_title("Organize Downloads")
        self.window._on_worker_step(
            "Action: read_file(Downloads) -> Result: 12 files found")
        self.app.processEvents()
        self.assertEqual(task.task_label.text(), "Organize Downloads")
        self.assertIn("12 files found", task.steps_text())

    def test_state_bar_and_owl_share_the_real_agent_state(self):
        bar = getattr(self.window, "state_bar", None)
        stage = getattr(self.window, "owl_stage", None)
        self.assertIsNotNone(bar)
        self.assertIsNotNone(stage)
        self.window._recording = False
        self.window._continuous_listening = False
        with mock.patch.object(g, "_tts_is_speaking", return_value=False):
            self.window.set_status("Ready", busy=False)
            self.assertEqual(bar.state, "IDLE")

            self.window._processing = True
            self.window.set_status("Thinking…", busy=True)
            self.assertEqual(bar.state, "THINKING")

            self.window._recording = True
            self.window.set_status("Listening…", busy=True)
            self.assertEqual(bar.state, "LISTENING")

        self.window._recording = False
        self.window._processing = False
        with mock.patch.object(g, "_tts_is_speaking", return_value=True):
            self.window.set_status("Speaking…", busy=False)
            self.assertEqual(bar.state, "SPEAKING")
        self.assertEqual(stage.hud.state, bar.state)

    def test_composer_spans_the_workspace_and_exposes_send_and_voice(self):
        composer = getattr(self.window, "composer", None)
        self.assertIsNotNone(composer)
        self.assertIsNotNone(getattr(self.window, "send_button", None))
        self.assertIsNotNone(getattr(self.window, "voice_button", None))
        self.assertTrue(self.window.send_button.isVisible())
        self.assertTrue(self.window.voice_button.isVisible())
        self.assertEqual(self.window.voice_button.text(), "F9 push-to-talk")
        workspace_left = self.window.workspace.mapTo(
            self.window, QPoint(0, 0)).x()
        composer_left = composer.mapTo(self.window, QPoint(0, 0)).x()
        composer_right = composer.mapTo(
            self.window, QPoint(composer.width(), 0)).x()
        workspace_right = self.window.workspace.mapTo(
            self.window, QPoint(self.window.workspace.width(), 0)).x()
        self.assertEqual(composer_left, workspace_left)
        self.assertEqual(composer_right, workspace_right)

    def test_composer_buttons_use_the_existing_send_and_voice_paths(self):
        self.assertIsNotNone(getattr(self.window, "send_button", None))
        self.assertIsNotNone(getattr(self.window, "voice_button", None))
        with mock.patch.object(self.window, "send") as send:
            self.window.send_button.click()
            send.assert_called_once_with()

        self.window._voice_ready = True

        def start():
            self.window._recording = True

        def stop():
            self.window._recording = False

        with mock.patch.object(self.window, "_start_recording",
                               side_effect=start) as start_mock, \
                mock.patch.object(self.window, "_stop_recording",
                                  side_effect=stop) as stop_mock:
            self.window.voice_button.click()
            start_mock.assert_called_once_with()
            self.window.voice_button.click()
            stop_mock.assert_called_once_with()

    def test_telegram_clear_removes_widgets_and_transcript_entries(self):
        self.window.chat.add_message(g.UserMessage("keep this line"), fade=False)
        self.window._render_telegram_result((
            "summary", 10, 20, "private summary",
            {"sender": "Alice", "file_name": "report.pdf"},
        ))
        self.window._clear_telegram_messages()
        self.app.processEvents()
        self.assertEqual(self.window._telegram_messages, [])
        self.assertEqual(
            self.window.chat.chat_log, [("user", "keep this line")])
        self.assertFalse(self.window.chat._body.findChildren(
            g.UntrustedTextMessage))

    def test_new_chat_discards_telegram_widget_references(self):
        self.window._render_telegram_result((
            "summary", 10, 20, "private summary",
            {"sender": "Alice", "file_name": "report.pdf"},
        ))
        agent = mock.Mock()
        with mock.patch.object(g, "get_agent", return_value=agent):
            self.window.new_chat()
        self.app.processEvents()
        self.assertEqual(self.window._telegram_messages, [])
        self.assertEqual(self.window.chat.chat_log, [])
        agent.save_conversation_history.assert_called_once_with([])

    def test_settings_navigation_opens_the_existing_settings_overlay(self):
        rail = getattr(self.window, "nav_rail", None)
        self.assertIsNotNone(rail)
        rail.buttons["Settings"].click()
        self.app.processEvents()
        panel = self.window.findChild(QFrame, "settingsPanel")
        self.assertIsNotNone(panel)
        self.assertTrue(panel.isVisible())


if __name__ == "__main__":
    unittest.main(verbosity=2)
