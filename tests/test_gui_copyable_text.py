"""Display labels are copyable and the selection band is themed (offscreen Qt).

Two halves: the widgets must take the selection flags in code, and each theme
must actually resolve those flags to a visible band. A QLabel that is selectable
but paints the system-blue default is no better than one that is not selectable,
and a theme rule that Qt silently drops looks identical until you check.

Run: python -m unittest tests.test_gui_copyable_text -v
"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import QEvent, QPoint  # noqa: E402
from PySide6.QtGui import QKeyEvent  # noqa: E402
from PySide6.QtGui import QPalette  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel  # noqa: E402

import agent_gui_qt as g  # noqa: E402
import config  # noqa: E402

Qt = g.Qt
MOUSE = Qt.TextInteractionFlag.TextSelectableByMouse
KEYBOARD = Qt.TextInteractionFlag.TextSelectableByKeyboard
LINKS = Qt.TextInteractionFlag.LinksAccessibleByMouse

STEP_LOG = ["Action: read_file(Downloads) -> Result: 12 files found"]
SENTINEL = "SENTINEL_NOT_FROM_A_HIGHLIGHT"


def has(flag, value):
    return (flag & value) == value


def selectable(label):
    """True when both selection routes are open on this label."""
    flags = label.textInteractionFlags()
    return has(flags, MOUSE) and has(flags, KEYBOARD)


def copyable_labels(widget, *excluded):
    """Every label inside `widget`, minus the affordances named in `excluded`.

    A chevron glyph is a click target, not content, so it stays unselected;
    everything a reader might want to copy has to be here.
    """
    skip = {id(item) for item in excluded}
    return [label for label in widget.findChildren(QLabel)
            if id(label) not in skip]


class MessageLabelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def assert_all_selectable(self, widget, *excluded):
        labels = copyable_labels(widget, *excluded)
        self.assertTrue(labels, f"nothing to check under {type(widget).__name__}")
        for label in labels:
            with self.subTest(widget=type(widget).__name__,
                              text=label.text()[:28]):
                self.assertTrue(selectable(label))

    def test_messagebase_prose_is_selectable_and_keeps_its_links(self):
        base = g.MessageBase()
        prose = base._prose("read [the docs](https://example.com) first", None)
        self.assertTrue(selectable(prose))
        self.assertTrue(has(prose.textInteractionFlags(), LINKS))

    def test_user_message_labels_are_selectable(self):
        self.assert_all_selectable(g.UserMessage("summarise the pdf"))

    def test_assistant_message_labels_are_selectable(self):
        message = g.AssistantMessage(
            "Found **12 files**.\n\n```py\nimport os\n```", STEP_LOG)
        chip = message.findChildren(g.ActivityChip)[0]
        self.assert_all_selectable(message, chip.chevron)

    def test_system_message_label_is_selectable(self):
        self.assert_all_selectable(g.SystemMessage("index rebuilt"))

    def test_ready_help_and_untrusted_messages_are_selectable(self):
        self.assert_all_selectable(g.ReadyMessage("Ready"))
        self.assert_all_selectable(g.HelpMessage("commands:\n  /theme"))
        self.assert_all_selectable(
            g.UntrustedTextMessage("a summary", source="SRC"))

    def test_code_block_text_is_selectable(self):
        block = g.CodeBlock("x = 1")
        self.assertTrue(selectable(block.code_label))

    def test_activity_chip_summary_is_selectable_and_still_toggles(self):
        chip = g.ActivityChip("used read_file", "\n".join(STEP_LOG))
        self.assertTrue(selectable(chip.label))
        chip.resize(260, 26)
        chip.show()
        self.app.processEvents()
        self.addCleanup(chip.close)
        self.assertFalse(chip._open)
        # A selectable label eats the mouse press the header used to receive, so
        # a bare click on the summary text must still reach the toggle.
        QTest.mouseClick(chip.label, Qt.MouseButton.LeftButton)
        self.assertTrue(chip._open)

    def test_drag_selecting_chip_text_does_not_toggle_the_log(self):
        chip = g.ActivityChip("used read_file", "\n".join(STEP_LOG))
        chip.resize(260, 26)
        chip.show()
        self.app.processEvents()
        self.addCleanup(chip.close)
        QTest.mousePress(chip.label, Qt.MouseButton.LeftButton,
                         pos=QPoint(2, 8))
        QTest.mouseMove(chip.label, pos=QPoint(120, 8))
        QTest.mouseRelease(chip.label, Qt.MouseButton.LeftButton,
                           pos=QPoint(120, 8))
        self.assertTrue(chip.label.selectedText())
        self.assertFalse(chip._open)

    def test_approval_card_labels_are_selectable(self):
        cards = [
            g.BrowserApprovalCard({"summary": "click", "url": "https://x"}),
            g.CopilotApprovalCard({"goal": "drive Notepad"}),
            g.QoderApprovalCard({"task_title": "polish GUI",
                                 "goal": "ship it"}),
        ]
        for card in cards:
            with self.subTest(card=type(card).__name__):
                self.assert_all_selectable(card)
            card.deleteLater()
        self.app.processEvents()


class WorkspaceAndChromeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_task_workspace_text_labels_are_selectable(self):
        workspace = g.TaskWorkspace()
        self.assertTrue(selectable(workspace.task_label))
        self.assertTrue(selectable(workspace.steps_label))

    def test_state_bar_labels_are_selectable(self):
        bar = g.StateBar()
        for state, label in bar.labels.items():
            with self.subTest(state=state):
                self.assertTrue(selectable(label))


class SelectionThemeTests(unittest.TestCase):
    """The QSS selection pair must reach the label palette, per theme."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.previous = self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet, self.previous)

    def test_every_theme_declares_and_resolves_a_label_selection_band(self):
        rule = re.compile(r"QLabel\s*\{([^}]*)\}", re.DOTALL)
        for name in g.THEME_NAMES:
            with self.subTest(theme=name):
                qss = g.theme_stylesheet(name)
                body = next((m.group(1) for m in rule.finditer(qss)
                             if "selection-background-color" in m.group(1)),
                            None)
                self.assertIsNotNone(
                    body, f"{name}.qss has no QLabel selection rule")
                band = re.search(r"selection-background-color:\s*(#\S+);",
                                 body).group(1)
                ink = re.search(r"selection-color:\s*(#\S+);", body).group(1)

                self.app.setStyleSheet(qss)
                label = QLabel("copy this line")
                label.setStyleSheet("color: #E8F1F7; font-size: 14px;")
                g.make_selectable(label)
                label.show()
                self.app.processEvents()
                palette = label.palette()
                self.assertEqual(
                    palette.color(QPalette.ColorRole.Highlight).name(),
                    band.lower())
                self.assertEqual(
                    palette.color(QPalette.ColorRole.HighlightedText).name(),
                    ink.lower())
                label.deleteLater()


class ComposerYieldTests(unittest.TestCase):
    """A highlight the reader made must survive the app re-prompting itself.

    The reported failure was: the band is visible, Ctrl+C puts nothing on the
    clipboard, and a "^C" line appears in the chat. Qt clears a QLabel's selection
    the moment focus moves, so every path that hands focus back to the prompt turns
    the copy into the composer's shell interrupt.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Isolation: an AgentWindow writes conversation state through config, and
        # the suite must not touch the human's real store.
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = g.AgentWindow(
            task_ledger_path=Path(temporary.name) / "task_ledger.json")
        self.window.resize(1480, 820)
        self.window.show()
        self.settle()
        self.addCleanup(self.window.close)
        message = g.AssistantMessage(
            "Organised 12 files into Downloads/archive today.", STEP_LOG)
        self.window.chat.add_message(message, fade=False)
        self.settle()
        self.body = next(label for label in message.findChildren(QLabel)
                         if "Organised" in label.text())

    def settle(self):
        for _ in range(8):
            self.app.processEvents()

    def highlight(self):
        """Drag-select inside the reply, the way a reader does."""
        end = QPoint(min(160, self.body.width() - 2), 6)
        QTest.mousePress(self.body, Qt.MouseButton.LeftButton, pos=QPoint(2, 6))
        QTest.mouseMove(self.body, pos=end)
        QTest.mouseRelease(self.body, Qt.MouseButton.LeftButton, pos=end)
        self.settle()
        return self.body.selectedText()

    def press_ctrl_c(self, target=None):
        self.app.clipboard().setText(SENTINEL)
        self.settle()
        QTest.keyClick(target or self.window.input_field, Qt.Key.Key_C,
                       Qt.KeyboardModifier.ControlModifier)
        self.settle()
        return self.app.clipboard().text()

    def test_ctrl_c_copies_while_the_reply_still_holds_focus(self):
        text = self.highlight()
        # The guard leaves focus on the label, so the composer's Ctrl+C filter never
        # runs. A QLabel has a context-menu Copy but no Ctrl+C binding of its own, so
        # without a label-level handler the keystroke goes nowhere: no copy, no ^C.
        self.assertIs(self.app.focusWidget(), self.body)

        self.assertEqual(self.press_ctrl_c(self.body), text)
        # The copy hands the prompt back, so typing works straight after it.
        self.assertIs(self.app.focusWidget(), self.window.input_field)

    def test_a_plain_keystroke_goes_to_the_prompt_instead_of_nowhere(self):
        self.highlight()
        self.assertIs(self.app.focusWidget(), self.body)
        # A label swallows Enter, so holding focus would leave the reader typing
        # into nothing. The stroke belongs to the prompt, character and all.
        QTest.keyClick(self.body, Qt.Key.Key_A)
        self.settle()
        self.assertIs(self.app.focusWidget(), self.window.input_field)
        self.assertEqual(self.window.input_field.toPlainText(), "a")

    def test_a_live_highlight_survives_the_apps_own_refocus(self):
        self.assertTrue(self.highlight())
        self.assertIs(self.app.focusWidget(), self.body)

        self.assertFalse(self.window._focus_composer())
        self.assertIs(self.app.focusWidget(), self.body)
        self.assertTrue(self.body.selectedText())

    def test_the_prompt_still_takes_focus_when_nothing_is_highlighted(self):
        self.window.nav_rail.buttons["Kestrel"].setFocus()
        self.settle()
        self.assertIs(self.app.focusWidget(),
                      self.window.nav_rail.buttons["Kestrel"])

        self.assertTrue(self.window._focus_composer())
        self.assertIs(self.app.focusWidget(), self.window.input_field)

    def test_ctrl_c_on_a_label_with_no_selection_is_left_alone(self):
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_C,
                          Qt.KeyboardModifier.ControlModifier)

        self.assertFalse(g._selection_keeper._on_key(self.body, event))

    def test_ctrl_c_copies_a_highlight_after_focus_already_moved(self):
        text = self.highlight()
        # Bypass the guard: an unowned path may still yank focus, and Qt drops the
        # selection with it, so this is the exact state the reader is left in.
        self.window.input_field.setFocus()
        self.settle()
        self.assertFalse(self.body.selectedText())
        before = len(self.window.chat.findChildren(g.SystemMessage))

        self.assertEqual(self.press_ctrl_c(), text)
        self.assertEqual(
            len(self.window.chat.findChildren(g.SystemMessage)), before,
            "the highlight was answered as a shell interrupt instead of a copy")

    def test_the_stash_follows_the_highlight_actually_on_screen(self):
        self.highlight()
        # Shift+Left shrinks the band by a character. Selections made from the
        # keyboard never produce a mouse release, so the release-time stash alone
        # would hand back text the reader is no longer looking at.
        QTest.keyClick(self.body, Qt.Key.Key_Left,
                       Qt.KeyboardModifier.ShiftModifier)
        self.settle()
        shown = self.body.selectedText()
        self.assertTrue(shown)
        self.window.input_field.setFocus()
        self.settle()

        self.assertEqual(self.press_ctrl_c(), shown)

    def test_an_interrupt_still_wins_while_a_turn_is_running(self):
        self.highlight()
        self.window.input_field.setFocus()
        self.window._processing = True
        self.window._turn_cancellable = True
        self.addCleanup(setattr, self.window, "_processing", False)

        self.assertEqual(self.press_ctrl_c(), SENTINEL)
        self.assertTrue(self.window._stop_requested)

    def test_a_typed_prompt_keeps_the_clear_line_meaning(self):
        self.highlight()
        self.window.input_field.setFocus()
        self.window.input_field.setPlainText("summarise the pdf")

        self.assertEqual(self.press_ctrl_c(), SENTINEL)
        self.assertEqual(self.window.input_field.toPlainText(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
