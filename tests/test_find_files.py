"""find_files pattern matching.

Run: python -m unittest tests.test_find_files -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import agent


class FindFilesPatternTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="find_files_")
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        (self.folder / "Log Intern.docx").write_text("log", encoding="utf-8")
        (self.folder / "notes.txt").write_text("notes", encoding="utf-8")
        nested = self.folder / "logs"
        nested.mkdir()
        (nested / "debug.log").write_text("debug", encoding="utf-8")

    def test_glob_wildcards_match_the_way_the_model_writes_them(self):
        output = agent.find_files(f"{self.folder}|*log*.docx")
        self.assertIn("Log Intern.docx", output)

    def test_plain_substrings_still_match(self):
        output = agent.find_files(f"{self.folder}|intern")
        self.assertIn("Log Intern.docx", output)

    def test_glob_extension_matches_nested_files(self):
        output = agent.find_files(f"{self.folder}|*.log")
        self.assertIn("debug.log", output)


class FindFilesDefaultFolderTests(unittest.TestCase):
    """A bare name must fall through the default folders instead of stopping at
    the first one that exists."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="find_default_")
        self.addCleanup(directory.cleanup)
        self.profile = Path(directory.name)
        telegram = self.profile / "Downloads" / "Telegram Desktop"
        telegram.mkdir(parents=True)
        (telegram / "unrelated.txt").write_text("other", encoding="utf-8")
        nested = self.profile / "Downloads" / "LI Documents"
        nested.mkdir(parents=True)
        (nested / "Log Intern.docx").write_text("log", encoding="utf-8")

    def test_bare_pattern_finds_file_in_downloads_subfolder(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": str(self.profile)}):
            output = agent.find_files("log intern")
        self.assertIn("Log Intern.docx", output)
        self.assertIn("LI Documents", output)

    def test_pattern_in_telegram_still_wins_first(self):
        telegram = self.profile / "Downloads" / "Telegram Desktop"
        (telegram / "telegram log.txt").write_text("t", encoding="utf-8")
        with mock.patch.dict(os.environ, {"USERPROFILE": str(self.profile)}):
            output = agent.find_files("log")
        self.assertIn("telegram log.txt", output)

    def test_missing_everywhere_reports_every_searched_folder(self):
        with mock.patch.dict(os.environ, {"USERPROFILE": str(self.profile)}):
            output = agent.find_files("nothing-here-xyz")
        self.assertIn("No files matching", output)
        self.assertIn("Telegram Desktop", output)
        self.assertIn("Downloads", output)


if __name__ == "__main__":
    unittest.main()
