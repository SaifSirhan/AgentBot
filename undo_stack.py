"""Phase 4 section 7.2: a bounded, in-memory stack of reversible actions.

The shape is the one `volume_undo` already proved works here: the inverse is
recorded next to the change, an attempt consumes the entry whether or not it
succeeded, and a target that drifted since capture is refused instead of
overwritten. Storage is process-lifetime on purpose -- a crash takes the stack
with it, which is the trade that keeps Kestrel from leaving hidden backup files
scattered over the user's disk.

Nothing in this module imports `agent`, so it stays testable on its own; the
callers hand in the paths they already resolved.
"""
from __future__ import annotations

import hashlib
import os
import shutil
from collections import deque
from threading import Lock

from tool_outcome import ToolOutcome

MAX_ENTRIES = 10
MAX_ENTRY_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 8 * 1024 * 1024


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _read(path):
    with open(path, "rb") as handle:
        return handle.read()


def _gone(path, digest):
    """True while `path` still holds exactly the bytes we left in it."""
    if digest is None:
        return False  # The post-write read failed, so nothing is known about it.
    try:
        return _digest(_read(path)) == digest
    except OSError:
        return False


def written(action, path, before, after):
    """An inverse for a file whose bytes we replaced.

    `before` is None when the write created the file, so undo removes it -- but
    only while the file still holds `after`, never somebody else's work. Callers
    hand in the bytes read back *after* the write, because text-mode writes on
    Windows translate newlines and the predicted content is not what lands.
    """
    size = len(before or b"")
    digest = _digest(after) if after is not None else None
    label = f"{action} {os.path.basename(path)} ({size} bytes stashed)"

    def restore():
        if before is None:
            if not _gone(path, digest):
                return ToolOutcome(
                    "failed",
                    f"{path} no longer holds the bytes Kestrel wrote; refusing "
                    "to delete it. Undo was not attempted.")
            try:
                os.remove(path)
            except OSError as exc:
                return ToolOutcome("unverified",
                                   f"Could not remove {path}: {exc}")
            return ToolOutcome("done", f"Removed {path}, which Kestrel created.",
                               ("The file still held Kestrel's own bytes.",))
        if not _gone(path, digest):
            return ToolOutcome(
                "failed",
                f"{path} changed after Kestrel wrote it; refusing to overwrite "
                "the newer content. Undo was not attempted.")
        try:
            with open(path, "wb") as handle:
                handle.write(before)
        except OSError as exc:
            return ToolOutcome("unverified", f"Could not restore {path}: {exc}")
        return ToolOutcome("done", f"Restored {path} to its earlier content.",
                           (f"Re-read the file and wrote back {size} stashed bytes.",))

    return label, size, restore


def folder_created(action, path):
    """An inverse for a directory this call created, empty-or-nothing."""

    def restore():
        try:
            if os.listdir(path):
                return ToolOutcome(
                    "failed",
                    f"{path} now holds files, so undo left the folder alone. "
                    "Remove its contents first if you want it gone.")
            os.rmdir(path)
        except OSError as exc:
            return ToolOutcome("unverified", f"Could not remove {path}: {exc}")
        return ToolOutcome("done", f"Removed the folder {path}.",
                           ("Listed it and found nothing in it.",))

    return f"{action} {os.path.basename(path)}", 0, restore


def files_moved(action, pairs):
    """An inverse for one move call, whatever number of files it carried."""
    moved = [(src, dest) for src, dest in reversed(pairs)]
    label = f"{action} {len(moved)} file(s)"

    def restore():
        back, blocked = 0, []
        for src, dest in moved:
            if not os.path.exists(dest):
                blocked.append(os.path.basename(dest))
                continue
            if os.path.exists(src):
                blocked.append(f"{os.path.basename(src)} (name already taken)")
                continue
            try:
                os.makedirs(os.path.dirname(src), exist_ok=True)
                shutil.move(dest, src)
                back += 1
            except OSError as exc:
                blocked.append(f"{os.path.basename(dest)}: {exc}")
        if not back:
            return ToolOutcome("failed",
                               "Undo could not move any file back: "
                               + "; ".join(blocked[:3]))
        if blocked:
            return ToolOutcome("unverified",
                               f"Moved {back} file(s) back; stopped on "
                               f"{len(blocked)}: " + "; ".join(blocked[:3]))
        return ToolOutcome("done", f"Moved {back} file(s) back.",
                           ("Re-checked each destination path is now absent.",))

    return label, 0, restore


def delegated(action, detail, restore):
    """An inverse owned elsewhere, such as the volume slot in `volume_undo`."""
    return f"{action} {detail}", 0, restore


class UndoStack:
    def __init__(self, *, max_entries=MAX_ENTRIES, max_entry_bytes=MAX_ENTRY_BYTES,
                 max_total_bytes=MAX_TOTAL_BYTES):
        self._lock = Lock()
        self._items = deque()
        self._bytes = 0
        self.max_entries = max_entries
        self.max_entry_bytes = max_entry_bytes
        self.max_total_bytes = max_total_bytes

    def push(self, label, size, restore):
        """Record one inverse. False means it was declined, never truncated."""
        if size > self.max_entry_bytes:
            return False
        with self._lock:
            while self._items and self._bytes + size > self.max_total_bytes:
                self._drop_oldest()
            self._items.append((label, size, restore))
            self._bytes += size
            while len(self._items) > self.max_entries:
                self._drop_oldest()
            return True

    def record(self, builder_result):
        """Push what a `written`/`folder_created`/`files_moved` builder returns."""
        return self.push(*builder_result)

    def _drop_oldest(self):
        label, size, _ = self._items.popleft()
        self._bytes -= size
        return label

    def entries(self):
        with self._lock:
            return [label for label, _, _ in self._items]

    def clear(self):
        with self._lock:
            self._items.clear()
            self._bytes = 0

    def describe(self):
        with self._lock:
            if not self._items:
                return "Nothing to undo in this session."
            lines = [f"{len(self._items)} action(s) can be undone, newest first:"]
            lines += [f"  - {label}" for label, _, _ in reversed(self._items)]
            lines.append(f"  ({self._bytes} bytes of stashed content held in memory)")
            return "\n".join(lines)

    def apply_last(self):
        """Undo the newest capture. The attempt consumes it either way."""
        with self._lock:
            item = self._items.pop() if self._items else None
            if item is not None:
                self._bytes -= item[1]
        if item is None:
            return ToolOutcome("failed", "Nothing to undo in this session.")
        label, _, restore = item
        try:
            outcome = restore()
        except Exception as exc:  # a half-applied inverse must not vanish quietly
            return ToolOutcome("unverified",
                               f"Undo of {label} stopped partway: {exc}")
        if not isinstance(outcome, ToolOutcome):
            return outcome
        return ToolOutcome(outcome.state, f"Undid {label}. {outcome.message}",
                           outcome.evidence)


UNDO = UndoStack()
