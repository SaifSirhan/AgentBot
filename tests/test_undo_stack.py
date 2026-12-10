"""Phase 4 section 7.2: the undo stack's own bounds, ordering, and race safety.

Run: python -m unittest tests.test_undo_stack -v

`tests/test_undo_dispatch.py` proves a call reaches the stack through the real
dispatcher. These cases test the mechanism directly so a cap regression names
itself instead of showing up as an unexplained missing revert. Only temporary
directories and threads are touched -- no agent import, no audio, no network.
"""
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import undo_stack
from tool_outcome import ToolOutcome


class _StackCase(unittest.TestCase):
    """A private stack, so a case cannot disturb the process-wide singleton."""

    def setUp(self):
        self.stack = undo_stack.UndoStack(max_entries=3, max_entry_bytes=100,
                                          max_total_bytes=250)
        self.calls = []

    def push(self, name, size=1, fail=False):
        def restore():
            self.calls.append(name)
            if fail:
                return ToolOutcome("failed", f"{name} refused")
            return ToolOutcome("done", f"{name} reverted", ("checked by the test",))

        return self.stack.push(name, size, restore)


class DepthTests(_StackCase):
    def test_entries_are_listed_oldest_first(self):
        for name in ("one", "two", "three"):
            self.push(name)
        self.assertEqual(self.stack.entries(), ["one", "two", "three"])

    def test_the_oldest_capture_dies_when_the_depth_limit_is_full(self):
        for name in ("one", "two", "three", "four"):
            self.push(name)
        self.assertEqual(self.stack.entries(), ["two", "three", "four"])

    def test_evicting_for_depth_still_returns_the_newest(self):
        for name in ("one", "two", "three", "four"):
            self.push(name)
        self.stack.apply_last()
        self.assertEqual(self.calls, ["four"])
        self.assertEqual(self.stack.entries(), ["two", "three"])

    def test_clear_releases_the_bytes_the_stack_was_counting(self):
        self.push("one", size=40)
        self.assertIn("40 bytes of stashed content", self.stack.describe())
        self.stack.clear()
        self.assertEqual(self.stack.entries(), [])
        self.assertEqual(self.stack.describe(), "Nothing to undo in this session.")

    def test_the_empty_stack_reports_itself_as_a_failure_not_an_exception(self):
        outcome = self.stack.apply_last()
        self.assertEqual(outcome.state, "failed")
        self.assertEqual(self.calls, [])


class CapTests(_StackCase):
    def test_a_single_capture_bigger_than_the_entry_cap_is_declined(self):
        self.assertFalse(self.push("huge", size=101))
        self.assertEqual(self.stack.entries(), [])
        self.assertEqual(self.calls, [])

    def test_an_entry_exactly_at_the_cap_is_kept(self):
        self.assertTrue(self.push("edge", size=100))
        self.assertEqual(self.stack.entries(), ["edge"])

    def test_the_total_budget_evicts_oldest_until_the_new_capture_fits(self):
        for name in ("a", "b"):
            self.assertTrue(self.push(name, size=100))
        self.assertTrue(self.push("c", size=100))
        self.assertEqual(self.stack.entries(), ["b", "c"])
        self.assertIn("200 bytes of stashed content", self.stack.describe())

    def test_a_declined_capture_leaves_the_stored_total_untouched(self):
        self.push("a", size=100)
        self.push("rejected", size=101)
        self.assertIn("100 bytes of stashed content", self.stack.describe())

    def test_the_built_in_caps_are_the_documented_ones(self):
        self.assertEqual(undo_stack.MAX_ENTRIES, 10)
        self.assertEqual(undo_stack.MAX_ENTRY_BYTES, 2 * 1024 * 1024)
        self.assertEqual(undo_stack.MAX_TOTAL_BYTES, 8 * 1024 * 1024)
        live = undo_stack.UNDO
        self.assertEqual((live.max_entries, live.max_entry_bytes,
                          live.max_total_bytes),
                         (undo_stack.MAX_ENTRIES, undo_stack.MAX_ENTRY_BYTES,
                          undo_stack.MAX_TOTAL_BYTES))


class ConsumptionTests(_StackCase):
    def test_an_attempt_consumes_the_capture_even_when_it_refuses(self):
        self.push("refuser", fail=True)
        outcome = self.stack.apply_last()
        self.assertEqual(outcome.state, "failed")
        self.assertEqual(self.stack.entries(), [])

    def test_a_consumed_capture_never_runs_twice(self):
        self.push("only")
        self.stack.apply_last()
        self.stack.apply_last()
        self.assertEqual(self.calls, ["only"])

    def test_the_label_of_the_undone_action_is_reported_back(self):
        self.push("files[write] note.txt")
        outcome = self.stack.apply_last()
        self.assertEqual(outcome.state, "done")
        self.assertIn("Undid files[write] note.txt", outcome.message)
        self.assertEqual(outcome.evidence, ("checked by the test",))

    def test_a_capture_that_raises_is_reported_as_unverified(self):
        def explode():
            raise RuntimeError("half-applied")

        self.stack.push("broken", 1, explode)
        outcome = self.stack.apply_last()
        self.assertEqual(outcome.state, "unverified")
        self.assertIn("half-applied", outcome.message)

    def test_an_inverse_owned_elsewhere_is_returned_verbatim(self):
        self.stack.push(*undo_stack.delegated("system[volume]", "volume/mute",
                                              lambda: "Restored."))
        self.assertEqual(self.stack.apply_last(), "Restored.")

    def test_ten_threads_cannot_undo_the_same_capture_twice(self):
        stack = undo_stack.UndoStack(max_entries=10, max_entry_bytes=100,
                                     max_total_bytes=1000)
        for index in range(10):
            stack.push(f"capture-{index}", 1,
                       lambda index=index: self.calls.append(index)
                       or ToolOutcome("done", "ok", ("checked",)))
        started = threading.Barrier(10)

        def race():
            started.wait()
            stack.apply_last()

        threads = [threading.Thread(target=race) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(self.calls), list(range(10)))
        self.assertEqual(stack.entries(), [])


class FileInverseTests(_StackCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def seed(self, name, data):
        target = os.path.join(self.root, name)
        with open(target, "wb") as handle:
            handle.write(data)
        return target

    def bytes_in(self, path):
        with open(path, "rb") as handle:
            return handle.read()

    def test_a_replaced_file_goes_back_to_the_exact_original_bytes(self):
        original = b"first\r\nsecond\r\n"
        target = self.seed("note.txt", original)
        with open(target, "wb") as handle:
            handle.write(b"translated\nnewline\n")
        stack = undo_stack.UndoStack()
        # `after` is read back from disk, the way the dispatcher's commit does
        # it, because a text-mode write does not store the bytes it was handed.
        stack.record(undo_stack.written("files[write]", target, original,
                                        self.bytes_in(target)))
        self.assertEqual(stack.apply_last().state, "done")
        self.assertEqual(self.bytes_in(target), original)

    def test_a_file_kestrel_created_is_removed(self):
        target = self.seed("new.txt", b"kestrel wrote me")
        stack = undo_stack.UndoStack()
        stack.record(undo_stack.written("files[write]", target, None,
                                        b"kestrel wrote me"))
        self.assertEqual(stack.apply_last().state, "done")
        self.assertFalse(os.path.exists(target))

    def test_someone_elses_bytes_are_never_overwritten(self):
        target = self.seed("note.txt", b"original")
        stack = undo_stack.UndoStack()
        with open(target, "wb") as handle:
            handle.write(b"kestrel version")
        stack.record(undo_stack.written("files[write]", target, b"original",
                                        self.bytes_in(target)))
        with open(target, "wb") as handle:
            handle.write(b"edited elsewhere")
        outcome = stack.apply_last()
        self.assertEqual(outcome.state, "failed")
        self.assertEqual(self.bytes_in(target), b"edited elsewhere")

    def test_a_folder_that_gained_an_occupant_survives_its_own_undo(self):
        made = os.path.join(self.root, "folder")
        os.makedirs(made)
        with open(os.path.join(made, "occupant.txt"), "wb") as handle:
            handle.write(b"x")
        stack = undo_stack.UndoStack()
        stack.record(undo_stack.folder_created("files[mkdir]", made))
        self.assertEqual(stack.apply_last().state, "failed")
        self.assertTrue(os.path.isdir(made))

    def test_an_empty_folder_the_call_created_is_removed(self):
        made = os.path.join(self.root, "folder")
        os.makedirs(made)
        stack = undo_stack.UndoStack()
        stack.record(undo_stack.folder_created("files[mkdir]", made))
        self.assertEqual(stack.apply_last().state, "done")
        self.assertFalse(os.path.exists(made))

    def test_every_file_in_one_move_call_comes_back(self):
        src = os.path.join(self.root, "src")
        dest = os.path.join(self.root, "dest")
        os.makedirs(src)
        os.makedirs(dest)
        names = ("a.txt", "b.txt", "c.txt")
        pairs = []
        for name in names:
            source = os.path.join(src, name)
            with open(source, "wb") as handle:
                handle.write(name.encode())
            arrived = os.path.join(dest, name)
            os.replace(source, arrived)
            pairs.append((source, arrived))
        stack = undo_stack.UndoStack()
        stack.record(undo_stack.files_moved("files[move]", pairs))
        self.assertEqual(stack.apply_last().state, "done")
        for name in names:
            self.assertTrue(os.path.exists(os.path.join(src, name)))
            self.assertFalse(os.path.exists(os.path.join(dest, name)))

    def test_a_moved_file_is_left_where_it_is_when_the_origin_is_taken(self):
        src = os.path.join(self.root, "src")
        dest = os.path.join(self.root, "dest")
        os.makedirs(src)
        os.makedirs(dest)
        source = os.path.join(src, "one.txt")
        with open(source, "wb") as handle:
            handle.write(b"moved")
        arrived = os.path.join(dest, "one.txt")
        os.replace(source, arrived)
        with open(source, "wb") as handle:
            handle.write(b"somebody else")
        stack = undo_stack.UndoStack()
        stack.record(undo_stack.files_moved("files[move]", [(source, arrived)]))
        outcome = stack.apply_last()
        self.assertEqual(outcome.state, "failed")
        self.assertTrue(os.path.exists(arrived))
        with open(source, "rb") as handle:
            self.assertEqual(handle.read(), b"somebody else")

    def test_a_partial_move_back_is_admitted_as_unverified(self):
        src = os.path.join(self.root, "src")
        dest = os.path.join(self.root, "dest")
        os.makedirs(src)
        os.makedirs(dest)
        pairs = []
        for name in ("one.txt", "two.txt"):
            source = os.path.join(src, name)
            with open(source, "wb") as handle:
                handle.write(b"body")
            arrived = os.path.join(dest, name)
            os.replace(source, arrived)
            pairs.append((source, arrived))
        with open(os.path.join(src, "one.txt"), "wb") as handle:
            handle.write(b"in the way")
        stack = undo_stack.UndoStack()
        stack.record(undo_stack.files_moved("files[move]", pairs))
        outcome = stack.apply_last()
        self.assertEqual(outcome.state, "unverified")
        self.assertTrue(os.path.exists(os.path.join(src, "two.txt")))
        self.assertTrue(os.path.exists(os.path.join(dest, "one.txt")))


if __name__ == "__main__":
    unittest.main()
