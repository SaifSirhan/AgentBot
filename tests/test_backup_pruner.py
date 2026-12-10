"""Phase 4 section 7.2 slice: document backups stop piling up forever.

Run: python -m unittest tests.test_backup_pruner -v

`document_tools._backup` copies a file aside before every edit and nothing in the
repository ever removed those copies, so a long editing session leaves one
full-size duplicate per instruction. These cases pin that the pruner keeps the
recent few, keeps them per source file, and never touches a name it did not
write. Everything happens inside a TemporaryDirectory.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import document_tools


class _BackupCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = self._tmp.name

    def seed(self, name, body=b"body"):
        target = os.path.join(self.root, name)
        with open(target, "wb") as handle:
            handle.write(body)
        return target

    def plant(self, name):
        """A backup copy that an earlier edit would have left behind."""
        return self.seed(name)

    def backups_of(self, stem, suffix):
        prefix = f"{stem}.bak_"
        return sorted(n for n in os.listdir(self.root)
                      if n.startswith(prefix) and n.endswith(suffix))


class PruneTests(_BackupCase):
    def test_an_edit_still_leaves_a_readable_backup(self):
        target = self.seed("notes.docx")
        made = document_tools._backup(target)
        self.assertTrue(os.path.exists(made))
        self.assertEqual(self.backups_of("notes", ".docx"),
                         [os.path.basename(made)])

    def test_only_the_recent_few_copies_survive(self):
        for stamp in ("20200101_010101", "20200202_020202", "20200303_030303",
                      "20200404_040404"):
            self.plant(f"notes.bak_{stamp}.docx")
        target = self.seed("notes.docx")
        fresh = document_tools._backup(target)
        kept = self.backups_of("notes", ".docx")
        self.assertEqual(len(kept), document_tools.KEEP_BACKUPS)
        self.assertIn(os.path.basename(fresh), kept)
        self.assertNotIn("notes.bak_20200101_010101.docx", kept)

    def test_recency_comes_from_the_name_not_from_the_clock(self):
        planted = ["20200505_050505", "20200101_010101", "20200404_040404",
                   "20200202_020202"]
        for stamp in planted:
            self.plant(f"notes.bak_{stamp}.docx")
        target = self.seed("notes.docx")
        fresh = os.path.basename(document_tools._backup(target))
        by_age = sorted([f"notes.bak_{stamp}.docx" for stamp in planted] + [fresh])
        self.assertEqual(set(self.backups_of("notes", ".docx")),
                         set(by_age[-document_tools.KEEP_BACKUPS:]))

    def test_one_files_copies_are_nobody_elses_business(self):
        self.plant("notes.bak_20200101_010101.docx")
        self.plant("other.bak_20200101_010101.docx")
        self.plant("notes.docx")
        target = os.path.join(self.root, "notes.docx")
        document_tools._backup(target)
        self.assertTrue(os.path.exists(os.path.join(self.root,
                                                    "other.bak_20200101_010101.docx")))

    def test_a_hand_named_lookalike_is_left_alone(self):
        stranger = self.plant("notes.bak_old.docx")
        target = self.seed("notes.docx")
        for stamp in ("20200101_010101", "20200202_020202", "20200303_030303",
                      "20200404_040404"):
            self.plant(f"notes.bak_{stamp}.docx")
        document_tools._backup(target)
        self.assertTrue(os.path.exists(stranger))

    def test_a_backup_of_a_backup_is_not_swept_into_its_parents_census(self):
        nested = self.plant("notes.bak_20200101_010101.bak_20210101_010101.docx")
        target = self.seed("notes.docx")
        for stamp in ("20200202_020202", "20200303_030303", "20200404_040404"):
            self.plant(f"notes.bak_{stamp}.docx")
        document_tools._backup(target)
        self.assertTrue(os.path.exists(nested))

    def test_a_locked_copy_does_not_abort_the_edit(self):
        target = self.seed("notes.docx")
        for stamp in ("20200101_010101", "20200202_020202", "20200303_030303",
                      "20200404_040404"):
            self.plant(f"notes.bak_{stamp}.docx")
        with mock.patch.object(document_tools.os, "remove",
                              side_effect=PermissionError("locked by Word")):
            made = document_tools._backup(target)
        self.assertTrue(os.path.exists(made))


if __name__ == "__main__":
    unittest.main()
