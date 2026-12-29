"""Ctrl+wheel zoom and the prompt's visible-line ceiling (offscreen Qt).

The zoom engine has one structural promise: every sheet and fixed size is
rebuilt from the *authored* number, never from whatever Qt is currently
holding. If that breaks, scaling compounds — a little further each scroll
until the UI is unusable. These tests lean on that promise hardest, so a round
trip back to 1.0 has to be byte-identical to what the code wrote.

Run: python -m unittest tests.test_gui_zoom -v
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import agent_gui_qt as g  # noqa: E402
import config  # noqa: E402

WHEEL_UP = QPoint(0, 120)
WHEEL_DOWN = QPoint(0, -120)
CTRL = Qt.KeyboardModifier.ControlModifier
NONE = Qt.KeyboardModifier.NoModifier
NO_BUTTONS = Qt.MouseButton.NoButton


def wheel(delta, at=QPoint(500, 400), modifiers=CTRL):
    return QWheelEvent(at, at, QPoint(0, 0), delta, NO_BUTTONS,
                       modifiers, Qt.ScrollPhase.NoScrollPhase, False)


class ScaleTests(unittest.TestCase):
    """Pure arithmetic — no widgets, so no Qt state to trip over."""

    def test_the_sheet_at_one_is_the_sheet_that_was_written(self):
        sheet = "QLabel { font-size: 13px; padding: 4px 8px; }"
        self.assertEqual(g.scale_qss(sheet, 1.0), sheet)

    def test_every_length_in_the_sheet_moves_together(self):
        scaled = g.scale_qss("font-size: 10px; padding: 4px 8px;", 1.5)
        self.assertEqual(scaled, "font-size: 15px; padding: 6px 12px;")

    def test_zero_stays_zero_and_a_colour_is_not_a_length(self):
        scaled = g.scale_qss("margin: 0px; color: #102030; border: 1px solid;",
                             0.6)
        self.assertIn("margin: 0px", scaled)
        self.assertIn("color: #102030", scaled)
        self.assertIn("border: 1px solid", scaled)

    def test_a_hairline_survives_the_smallest_zoom(self):
        # Rounding 1px down to 0 would drop a border outright.
        self.assertEqual(g.scale_qss("border: 1px", 0.6), "border: 1px")
        g.apply_zoom(g.ZOOM_MIN, persist=False)
        try:
            self.assertEqual(g.zoom_px(1), 1)
            self.assertEqual(g.zoom_px(0), 0)
        finally:
            g.apply_zoom(1.0, persist=False)

    def test_a_stored_value_lands_on_the_nearest_detent(self):
        self.assertEqual(g.clamp_zoom(1.03), 1.05)
        self.assertEqual(g.clamp_zoom(0.1), g.ZOOM_MIN)
        self.assertEqual(g.clamp_zoom(9), g.ZOOM_MAX)
        self.assertEqual(g.clamp_zoom("nonsense"), g.ZOOM_DEFAULT)


class StyleWrapperTests(unittest.TestCase):
    """The wrappers rebuild from the authored values, not the live ones."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(g.apply_zoom, 1.0, False)

    def test_qt_holds_the_sheet_at_the_live_zoom(self):
        g.apply_zoom(0.8, persist=False)
        label = QLabel("scaled on the way in")
        label.setStyleSheet("font-size: 20px; padding: 10px;")
        self.assertEqual(label.styleSheet(), "font-size: 16px; padding: 8px;")

    def test_a_round_trip_through_zoom_restores_the_authored_sheet(self):
        label = QLabel("round trip")
        authored = "font-size: 15px; padding: 6px 3px;"
        label.setStyleSheet(authored)
        for factor in (1.2, 0.8, 1.15, g.ZOOM_MAX, g.ZOOM_MIN):
            g.apply_zoom(factor, persist=False)
        g.apply_zoom(1.0, persist=False)
        self.assertEqual(label.styleSheet(), authored)

    def test_a_recorded_fixed_size_round_trips(self):
        box = QLabel("sized")
        g.zoom_fixed(box, 80, 40)
        g.apply_zoom(1.4, persist=False)
        self.assertEqual((box.width(), box.height()), (112, 56))
        g.apply_zoom(1.0, persist=False)
        self.assertEqual((box.width(), box.height()), (80, 40))

    def test_a_recorded_margin_and_gap_round_trip(self):
        host = QLabel("margins")
        row = g.QHBoxLayout(host)
        g.zoom_margins(row, 20, 10, 20, 10)
        g.zoom_spacing(row, 8)
        g.apply_zoom(0.8, persist=False)
        self.assertEqual(self.as_list(row.contentsMargins()), [16, 8, 16, 8])
        self.assertEqual(row.spacing(), 6)
        g.apply_zoom(1.0, persist=False)
        self.assertEqual(self.as_list(row.contentsMargins()), [20, 10, 20, 10])
        self.assertEqual(row.spacing(), 8)

    @staticmethod
    def as_list(margins):
        return [margins.left(), margins.top(),
                margins.right(), margins.bottom()]

    def test_the_app_sheet_scales_as_well_as_a_widget_does(self):
        previous = self.app.property(g._SHEET_ATTR) or ""
        self.addCleanup(self.app.setStyleSheet, previous)
        g.apply_zoom(0.6, persist=False)
        self.app.setStyleSheet("QPushButton { font-size: 10px; }")
        self.assertEqual(self.app.styleSheet(),
                         "QPushButton { font-size: 6px; }")

    def test_a_zoom_step_moves_the_app_sheet_too(self):
        """The theme lives on the application, so the walk has to visit it."""
        previous = self.app.property(g._SHEET_ATTR) or ""
        self.addCleanup(self.app.setStyleSheet, previous)
        authored = "QLabel { font-size: 12px; padding: 6px; }"
        self.app.setStyleSheet(authored)
        g.apply_zoom(1.5, persist=False)
        self.assertEqual(self.app.styleSheet(),
                         "QLabel { font-size: 18px; padding: 9px; }")
        g.apply_zoom(1.0, persist=False)
        self.assertEqual(self.app.styleSheet(), authored)

    def test_a_widget_built_after_a_step_is_already_at_that_step(self):
        g.apply_zoom(1.25, persist=False)
        panel = QLabel("latecomer")
        g.zoom_fixed(panel, 40, 20)
        panel.setStyleSheet("font-size: 12px;")
        self.assertEqual((panel.width(), panel.height()), (50, 25))
        self.assertEqual(panel.styleSheet(), "font-size: 15px;")


class ZoomGestureTests(unittest.TestCase):
    """The gesture the reader asked for, through the real event path."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        # read_config_file_raw and write_config_keys go to the raw file, which
        # is the human's real config unless this moves.
        self.store = root / "config.json"
        self.store.write_text("{}", encoding="utf-8")
        for patcher in (
            mock.patch.object(config, "CONFIG_PATH", str(self.store)),
            mock.patch.object(config, "APP_DIR", str(root)),
            mock.patch.object(config, "load_config", return_value={
                **config.DEFAULTS, "AGENT_MEMORY_DIR": str(root)}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(g.apply_zoom, 1.0, False)
        self.window = g.AgentWindow(
            task_ledger_path=root / "task_ledger.json")
        self.window.resize(1480, 820)
        self.window.show()
        self.settle()
        self.addCleanup(self.window.close)

    def settle(self, rounds=6):
        for _ in range(rounds):
            self.app.processEvents()

    def scrollable_chat(self):
        """A reply long enough that the pane has somewhere to scroll to.

        The swallow promise is only worth checking when there is a position to
        lose, so this waits for the layout to settle rather than assuming it.
        """
        bar = self.window.chat.verticalScrollBar()
        # One reply stays short because a label folds the newlines, so the
        # pane is filled the way a real session fills it: many of them.
        for turn in range(40):
            if bar.maximum() > 200:
                return bar
            self.window.chat.add_message(
                g.AssistantMessage(f"reply {turn} " + "word " * 60, []),
                fade=False)
            self.settle(4)
        self.fail(f"the chat barely scrolls: max={bar.maximum()}")

    def scroll(self, target, delta, modifiers=CTRL):
        return QApplication.sendEvent(target, wheel(delta,
                                            modifiers=modifiers))

    def test_ctrl_wheel_over_the_chat_scales_the_window(self):
        before = g.current_zoom()
        self.assertTrue(self.scroll(self.window.chat.viewport(), WHEEL_UP))
        self.settle()
        self.assertEqual(g.current_zoom(),
                         g.clamp_zoom(before + g.ZOOM_STEP))

    def test_scaling_moves_the_reading_column_and_puts_it_back(self):
        design = g.TEXT_COLUMN_W
        self.assertEqual(self.window.conversation_column.width(), design)
        self.window.step_zoom(1)
        self.settle()
        self.assertEqual(self.window.conversation_column.width(),
                         g.zoom_px(design))
        self.window.set_zoom(1.0)
        self.settle()
        self.assertEqual(self.window.conversation_column.width(), design)

    def test_a_wheel_taken_for_zoom_never_reaches_the_chat(self):
        """Parked at the ceiling, so the only way the bar can move is a scroll.

        A live zoom step relayouts the pane and the position shifts with it,
        which says nothing about who got the wheel. With nowhere left to go the
        step is inert and the bar is a clean witness.
        """
        bar = self.scrollable_chat()
        self.window.set_zoom(g.ZOOM_MAX)
        self.settle(10)
        bar.setValue(bar.maximum() // 2)
        self.settle(4)
        held = bar.value()
        self.assertGreater(held, 0)
        self.assertTrue(self.scroll(self.window.chat.viewport(), WHEEL_UP))
        self.settle(4)
        self.assertEqual(bar.value(), held)

    def test_a_wheel_without_ctrl_still_belongs_to_the_chat(self):
        bar = self.scrollable_chat()
        bar.setValue(bar.maximum())
        self.settle()
        self.scroll(self.window.chat.viewport(), WHEEL_UP, modifiers=NONE)
        self.settle()
        self.assertLess(bar.value(), bar.maximum())
        self.assertEqual(g.current_zoom(), g.ZOOM_DEFAULT)

    def verdict(self, event, target):
        probe = g._ZoomFilter(self.app)
        self.addCleanup(probe.deleteLater)
        return probe.eventFilter(target, event)

    def test_the_filter_passes_on_a_wheel_with_no_turn(self):
        self.assertFalse(self.verdict(wheel(QPoint(0, 0)),
                                      self.window.chat.viewport()))

    def test_the_filter_passes_on_a_wheel_with_no_ctrl(self):
        self.assertFalse(self.verdict(wheel(WHEEL_DOWN, modifiers=NONE),
                                      self.window.chat.viewport()))

    def test_the_filter_ignores_a_window_that_is_not_the_agent(self):
        stranger = g.QWidget()
        self.addCleanup(stranger.deleteLater)
        self.assertFalse(self.verdict(wheel(WHEEL_UP), stranger))

    def test_ctrl_wheel_over_the_prompt_sets_lines_not_zoom(self):
        zoomed = g.current_zoom()
        lines = self.window._input_lines
        self.assertTrue(self.scroll(self.window.input_field.viewport(),
                                    WHEEL_UP))
        self.assertEqual(self.window._input_lines, lines + 1)
        self.assertEqual(g.current_zoom(), zoomed)

    def test_the_prompt_ceiling_is_clamped_at_both_ends(self):
        self.window._input_lines = g.INPUT_LINES_MAX
        self.assertEqual(self.window.step_input_lines(1), g.INPUT_LINES_MAX)
        self.window._input_lines = g.INPUT_LINES_MIN
        self.assertEqual(self.window.step_input_lines(-1), g.INPUT_LINES_MIN)

    def test_a_long_draft_stays_visible_up_to_the_ceiling(self):
        draft = "\n".join(f"line {index}" for index in range(12))
        self.window._input_lines = 3
        self.window.input_field.setPlainText(draft)
        self.settle()
        short = self.window.input_field.height()
        self.window.step_input_lines(9)
        self.settle()
        self.assertGreater(self.window.input_field.height(), short * 2)
        self.window.set_zoom(g.ZOOM_MAX)
        self.settle()
        self.assertGreater(self.window.input_field.height(), short)

    def test_an_empty_prompt_does_not_borrow_the_ceiling_it_was_given(self):
        self.window._input_lines = 16
        self.window.input_field.clear()
        self.window._autogrow_input()
        row = g.zoom_px(g.INPUT_LINE_H)
        self.assertLess(self.window.input_field.height(), 4 * row)
        self.assertGreaterEqual(self.window.input_field.height(), row)

    def test_both_settings_are_written_once_and_survive_a_restart(self):
        written, calls = {}, []

        def capture(updates):
            calls.append(dict(updates))
            written.update(updates)
            self.store.write_text(json.dumps(written), encoding="utf-8")

        with mock.patch.object(g, "write_config_keys", side_effect=capture):
            self.window.step_zoom(1)
            self.window.step_input_lines(2)
            self.window.step_zoom(1)
            self.window._config_save_timer.stop()
            self.window._flush_config_save()
        self.assertEqual(len(calls), 1, "a wheel burst must not thrash config")
        self.assertEqual(written, {
            g.ZOOM_KEY: g.clamp_zoom(1.0 + 2 * g.ZOOM_STEP),
            g.INPUT_LINES_KEY: g.INPUT_LINES_DEFAULT + 2})
        self.assertEqual(g.read_zoom(), g.clamp_zoom(1.0 + 2 * g.ZOOM_STEP))
        self.assertEqual(
            g.read_int_config_key(g.INPUT_LINES_KEY, g.INPUT_LINES_DEFAULT,
                                  g.INPUT_LINES_MIN, g.INPUT_LINES_MAX),
            g.INPUT_LINES_DEFAULT + 2)

    def test_the_keyboard_routes_cover_zoom_out_and_reset(self):
        sequences = {shot.key().toString().lower()
                     for shot in self.window._zoom_shortcuts}
        for wanted in ("ctrl+-", "ctrl+0"):
            with self.subTest(keys=wanted):
                self.assertIn(wanted, sequences)


class StartupTests(unittest.TestCase):
    """main() installs the scale before the window authors anything."""

    def test_the_scale_is_installed_before_the_first_window(self):
        body = __import__("inspect").getsource(g.main)
        built = body.index("AgentWindow()")
        self.assertLess(body.index("apply_zoom(read_zoom()"), built)
        self.assertLess(body.index("set_app_font"), built)

    def test_the_scale_is_read_from_the_store_not_assumed(self):
        with mock.patch.object(g, "read_config_file_raw",
                               return_value={g.ZOOM_KEY: 0.8}):
            self.assertEqual(g.read_zoom(), 0.8)

    def test_a_broken_store_leaves_the_default_alone(self):
        with mock.patch.object(g, "read_config_file_raw",
                               side_effect=OSError("unreadable")):
            self.assertEqual(g.read_zoom(), g.ZOOM_DEFAULT)
            self.assertEqual(
                g.read_int_config_key(g.INPUT_LINES_KEY,
                                      g.INPUT_LINES_DEFAULT,
                                      g.INPUT_LINES_MIN, g.INPUT_LINES_MAX),
                g.INPUT_LINES_DEFAULT)

    def test_garbage_in_the_store_falls_back_instead_of_raising(self):
        with mock.patch.object(g, "read_config_file_raw",
                               return_value={g.INPUT_LINES_KEY: "many"}):
            self.assertEqual(
                g.read_int_config_key(g.INPUT_LINES_KEY,
                                      g.INPUT_LINES_DEFAULT,
                                      g.INPUT_LINES_MIN, g.INPUT_LINES_MAX),
                g.INPUT_LINES_DEFAULT)


class TrayColumnTests(unittest.TestCase):
    """The tray's status lines wrap, so the popup stays a column.

    These lines are sentences, and a menu item sizes the whole popup to its
    longest line: unwrapped, the tray readout was wider than the screen. The
    column has to follow the zoom like everything else does.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        import startup
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.store = root / "config.json"
        self.store.write_text("{}", encoding="utf-8")
        # A dead Startup entry is the longest sentence the menu carries, so the
        # test has the real code write it rather than inventing a string.
        for patcher in (
            mock.patch.object(config, "CONFIG_PATH", str(self.store)),
            mock.patch.object(config, "APP_DIR", str(root)),
            mock.patch.object(config, "load_config", return_value={
                **config.DEFAULTS, "AGENT_MEMORY_DIR": str(root)}),
            mock.patch.object(startup, "stale_entries",
                              return_value=[Path("Agent.bat")]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(g.apply_zoom, 1.0, False)
        self.window = g.AgentWindow(
            task_ledger_path=root / "task_ledger.json")
        self.menu = g.QMenu(self.window)
        self.addCleanup(self.menu.deleteLater)
        self.window._add_clock_menu_lines(self.menu)
        self.lines = self.window._clock_status_lines()
        self.longest = max(self.lines, key=len)

    def test_a_sentence_does_not_widen_the_popup(self):
        unwrapped = self.window.fontMetrics().horizontalAdvance(self.longest)
        self.assertGreater(len(self.longest), 100, self.longest)
        self.assertLess(self.menu.sizeHint().width(), unwrapped,
                        f"the popup is still a line wide: "
                        f"{self.menu.sizeHint().width()} vs {unwrapped}")
        self.assertLessEqual(self.menu.sizeHint().width(),
                             g.zoom_px(g.TRAY_STATUS_W) + 60)

    def measure(self, factor):
        """The width the popup opens with, through the repaint it runs on show."""
        self.window._tray_menu = self.menu
        self.window._tray_quit_action = None
        g.apply_zoom(factor, persist=False)
        self.window._repaint_clock_menu()
        return self.menu.sizeHint().width()

    def test_the_popup_width_follows_the_zoom(self):
        design = self.measure(1.0)
        small = self.measure(g.ZOOM_MIN)
        big = self.measure(g.ZOOM_MAX)
        self.measure(1.0)
        self.assertLess(small, design)
        self.assertGreater(big, design)
        self.assertEqual(self.menu.sizeHint().width(), design)

    def test_the_line_still_says_what_it_said(self):
        """The wrapped widget is how it reads, not where the sentence lives."""
        clock = [a for a in self.menu.actions()
                 if a.objectName() == "tray-clock"]
        self.assertEqual([a.text() for a in clock], self.lines)
        self.assertTrue(all(a.isEnabled() is False for a in clock),
                        "a status line must not look like a command")
        for action in clock:
            label = action.defaultWidget()
            self.assertTrue(label.wordWrap(), action.text())
            self.assertEqual(label.width(), g.zoom_px(g.TRAY_STATUS_W))


if __name__ == "__main__":
    unittest.main()
