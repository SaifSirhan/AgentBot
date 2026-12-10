"""Phase 4 section 7.2: a write-class call is undoable whatever spelling it used.

Run: python -m unittest tests.test_undo_dispatch -v

The roadmap's warning is that the six original write-class tool names are now
cluster ACTIONS, so a capture hook keyed on the bare tool name silently misses
every retired alias. These cases drive the real dispatcher with both spellings.

Nothing here reaches the user's files, audio device, or network: every file
target is an absolute path inside a TemporaryDirectory, the volume cases patch
`VOLUME_UNDO` and `PYCAW_AVAILABLE`, and `move` answers its approval prompt with
a registered `kali_bus` listener, so section 7.3's gate is exercised rather than
stepped around.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import kali_bus
import undo_stack
from tool_outcome import ToolOutcome

WRITE = ("files", "write")
PATCH = ("files", "patch")
MOVE = ("files", "move")
MKDIR = ("files", "mkdir")
VOLUME = ("system", "volume")


def _alias(name, text):
    """A call spelled with a retired tool name that ALIASES into a cluster."""
    return {"tool": name, "input": text}


def _cluster(tool, action, text=None):
    """A call spelled as the cluster itself, with the action beside it."""
    call = {"tool": tool, "action": action}
    if text is not None:
        call["input"] = text
    return call


class _UndoCase(unittest.TestCase):
    def setUp(self):
        undo_stack.UNDO.clear()
        self.addCleanup(undo_stack.UNDO.clear)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def path(self, name):
        return os.path.join(self.root, name)

    def seed(self, name, content):
        target = self.path(name)
        with open(target, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
        return target

    def read(self, target):
        with open(target, "r", encoding="utf-8", newline="") as handle:
            return handle.read()

    def dispatch(self, call):
        return agent._execute_tool_impl(call)

    def undo(self):
        return self.dispatch(_cluster("system", "undo"))

    def verdict(self, result):
        """An undo reports the roadmap 7.1 typed verdict, never a bare guess."""
        self.assertIsInstance(result, ToolOutcome, f"undo returned {result!r}")
        return result.state, str(result)


class AliasCaptureTests(_UndoCase):
    """The defect class: an alias must reach the same hook as the cluster."""

    def test_write_via_retired_alias_is_reverted(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_alias("write_file", f"{target}|rewritten"))
        self.assertEqual(self.read(target), "rewritten")
        self.undo()
        self.assertEqual(self.read(target), "original")

    def test_patch_via_retired_alias_is_reverted(self):
        target = self.seed("cfg.txt", "alpha beta gamma")
        self.dispatch(_alias("patch_file", f"{target}|||beta|||BETA"))
        self.assertEqual(self.read(target), "alpha BETA gamma")
        self.undo()
        self.assertEqual(self.read(target), "alpha beta gamma")

    def test_move_via_retired_alias_is_reverted(self):
        src = self.path("src")
        dest = self.path("dest")
        os.makedirs(src)
        os.makedirs(dest)
        moved = os.path.join(src, "spm report.txt")
        with open(moved, "w", encoding="utf-8") as handle:
            handle.write("body")
        with mock.patch.object(kali_bus, "request_action_approval",
                               return_value=True):
            self.dispatch(_alias("move_files", f"{src}|spm|{dest}|execute"))
        self.assertFalse(os.path.exists(moved))
        self.assertTrue(os.path.exists(os.path.join(dest, "spm report.txt")))
        self.undo()
        self.assertTrue(os.path.exists(moved))
        self.assertFalse(os.path.exists(os.path.join(dest, "spm report.txt")))

    def test_mkdir_via_retired_alias_is_reverted(self):
        made = self.path("newfolder")
        self.dispatch(_alias("make_folder", made))
        self.assertTrue(os.path.isdir(made))
        self.undo()
        self.assertFalse(os.path.exists(made))

    def test_volume_via_retired_alias_delegates_to_the_volume_slot(self):
        restorations = []
        stub = mock.Mock()
        stub.change.side_effect = lambda *a, **k: "Volume set to 40%."
        stub.restore.side_effect = lambda *a, **k: (
            restorations.append("restored") or "Restored.")
        with mock.patch.object(agent, "PYCAW_AVAILABLE", True), \
                mock.patch.object(agent, "VOLUME_UNDO", stub):
            self.dispatch(_alias("set_volume", "40"))
            self.assertEqual(self.undo(), "Restored.")
        self.assertEqual(restorations, ["restored"])
        stub.restore.assert_called_once()


class ClusterSpellingTests(_UndoCase):
    def test_write_via_cluster_spelling_is_reverted(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_cluster("files", "write", f"{target}|rewritten"))
        self.assertEqual(self.read(target), "rewritten")
        self.undo()
        self.assertEqual(self.read(target), "original")

    def test_read_only_cluster_action_captures_nothing(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_cluster("files", "read", target))
        self.assertEqual(undo_stack.UNDO.entries(), [])


class ReversalRulesTests(_UndoCase):
    def test_a_file_the_write_created_is_removed_again(self):
        target = self.path("brand-new.txt")
        self.dispatch(_alias("write_file", f"{target}|first"))
        self.assertTrue(os.path.exists(target))
        self.undo()
        self.assertFalse(os.path.exists(target))

    def test_the_removal_only_touches_a_file_still_holding_our_bytes(self):
        target = self.path("brand-new.txt")
        self.dispatch(_alias("write_file", f"{target}|first"))
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("someone else entirely")
        state, text = self.verdict(self.undo())
        self.assertEqual(state, "failed")
        self.assertEqual(self.read(target), "someone else entirely")

    def test_undo_walks_the_captures_backwards(self):
        target = self.seed("note.txt", "one")
        self.dispatch(_alias("write_file", f"{target}|two"))
        self.dispatch(_alias("write_file", f"{target}|three"))
        self.undo()
        self.assertEqual(self.read(target), "two")
        self.undo()
        self.assertEqual(self.read(target), "one")

    def test_an_undo_is_consumed_by_the_attempt(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_alias("write_file", f"{target}|rewritten"))
        state, _ = self.verdict(self.undo())
        self.assertEqual(state, "done")
        self.assertEqual(self.read(target), "original")
        state, text = self.verdict(self.undo())
        self.assertEqual(state, "failed")
        self.assertEqual(self.read(target), "original")

    def test_a_refused_undo_still_drops_the_stale_capture(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_alias("write_file", f"{target}|rewritten"))
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("edited by hand after Kestrel")
        state, _ = self.verdict(self.undo())
        self.assertEqual(state, "failed")
        self.assertEqual(undo_stack.UNDO.entries(), [])

    def test_a_drifted_target_is_refused_and_left_alone(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_alias("write_file", f"{target}|rewritten"))
        with open(target, "w", encoding="utf-8") as handle:
            handle.write("edited by hand after Kestrel")
        state, _ = self.verdict(self.undo())
        self.assertEqual(state, "failed")
        self.assertEqual(self.read(target), "edited by hand after Kestrel")

    def test_a_folder_holding_something_is_never_removed(self):
        made = self.path("newfolder")
        self.dispatch(_alias("make_folder", made))
        with open(os.path.join(made, "occupant.txt"), "w") as handle:
            handle.write("x")
        state, _ = self.verdict(self.undo())
        self.assertEqual(state, "failed")
        self.assertTrue(os.path.isdir(made))


class CaptureMustNotObstructTheActionTests(_UndoCase):
    def test_a_capture_too_big_to_hold_still_writes_and_simply_is_not_undoable(self):
        body = "x" * (undo_stack.MAX_ENTRY_BYTES + 1)
        target = self.seed("big.txt", body)
        result = self.dispatch(_alias("write_file", f"{target}|replaced"))
        self.assertNotIn("ERROR", result)
        self.assertEqual(self.read(target), "replaced")
        self.assertEqual(undo_stack.UNDO.entries(), [])

    def test_a_failed_write_is_not_recorded(self):
        missing_parent = os.path.join(self.path("no-such-dir"), "f.txt")
        with mock.patch.object(agent, "write_file",
                               return_value="ERROR: disk on fire"):
            self.dispatch(_alias("write_file", f"{missing_parent}|x"))
        self.assertEqual(undo_stack.UNDO.entries(), [])


class UndoListTests(_UndoCase):
    def test_undo_list_names_what_would_be_undone_next(self):
        target = self.seed("note.txt", "original")
        self.dispatch(_alias("write_file", f"{target}|rewritten"))
        listing = self.dispatch(_cluster("system", "undo_list"))
        self.assertIn("files[write]", listing)
        self.assertIn("note.txt", listing)

    def test_undo_list_with_nothing_captured_is_not_an_error(self):
        listing = self.dispatch(_cluster("system", "undo_list"))
        self.assertNotIn("ERROR", listing)


if __name__ == "__main__":
    unittest.main()
