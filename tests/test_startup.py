"""The logon entry that keeps the standing-goal clock alive across a reboot.

Three things this suite has to hold apart, because the bug it came from was a startup file
that launched a deleted script and nobody noticed for weeks:

* an entry this app wrote, which it may install and remove;
* an entry somebody else wrote, which it may only report;
* the operator's real Startup folder, which no leg here may write.

The second line is the one that matters. A dead entry is a five-second read away from being
noticed, and the fix is to say so -- not to have a tool start deleting unfamiliar files in a
directory that belongs to the user.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
import startup  # noqa: E402


class StartupEntryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.target = self.folder / startup.ENTRY_NAME

    def names(self):
        return sorted(p.name for p in self.folder.iterdir())

    def test_nothing_is_installed_until_the_operator_asks(self):
        self.assertEqual(self.names(), [])
        self.assertEqual(startup.state(folder=self.folder), "off")
        self.assertEqual(startup.read(folder=self.folder), "")

    def test_enabling_writes_one_file_named_for_the_app(self):
        ok, note = startup.enable(folder=self.folder)
        self.assertTrue(ok, note)
        self.assertEqual(self.names(), ["Kestrel.bat"])
        self.assertEqual(startup.state(folder=self.folder), "ours")

    def test_the_entry_launches_the_qt_gui_with_an_absolute_target(self):
        startup.enable(folder=self.folder)
        text = startup.read(folder=self.folder)
        self.assertIn("agent_gui_qt.py", text)
        self.assertNotIn("agent_gui.py\r\n", text, "the legacy Tkinter GUI is gone")
        self.assertNotIn("%~dp0", text,
                         "at logon the cwd is the Startup folder, so a relative target dies")
        self.assertIn(str(ROOT / "agent_gui_qt.py").lower(), text.lower())
        self.assertIn("pythonw.exe", text.lower())

    def test_the_interpreter_named_is_the_one_currently_running(self):
        # Agent.bat went stale because it hard-coded a versioned pyenv path. Naming
        # sys.executable's sibling means the entry follows the interpreter instead of
        # outliving it.
        startup.enable(folder=self.folder)
        expected = Path(sys.executable).with_name("pythonw.exe")
        self.assertIn(str(expected).lower(), startup.read(folder=self.folder).lower())

    def test_enabling_twice_is_not_two_entries(self):
        first = startup.enable(folder=self.folder)
        second = startup.enable(folder=self.folder)
        self.assertTrue(first[0] and second[0], (first, second))
        self.assertEqual(len(list(self.folder.iterdir())), 1)

    def test_disabling_removes_only_our_file(self):
        (self.folder / "someone-elses-shortcut.bat").write_text("rem mine\r\n", encoding="utf-8")
        startup.enable(folder=self.folder)
        ok, note = startup.disable(folder=self.folder)
        self.assertTrue(ok, note)
        self.assertEqual(self.names(), ["someone-elses-shortcut.bat"])

    def test_disabling_an_absent_entry_says_so_and_installs_nothing(self):
        ok, note = startup.disable(folder=self.folder)
        self.assertTrue(ok, note)
        self.assertEqual(self.names(), [])

    def test_a_foreign_file_holding_the_name_is_never_overwritten(self):
        # Same ruling as the dead entry, one step earlier: the name Kestrel.bat is not a
        # licence to replace whatever sits under it.
        self.target.write_text("@echo off\r\nrem somebody else's installer\r\n", encoding="utf-8")
        self.assertEqual(startup.state(folder=self.folder), "other")
        ok, note = startup.enable(folder=self.folder)
        self.assertFalse(ok)
        self.assertIn("did not write", note)
        self.assertIn("somebody else's installer", startup.read(folder=self.folder))
        ok, note = startup.disable(folder=self.folder)
        self.assertFalse(ok)
        self.assertTrue(self.target.exists(), note)

    def test_a_dead_entry_is_reported_and_left_alone(self):
        # The bug found today, in miniature: a startup file naming a script that no longer
        # exists. The fix tells the operator; it does not delete a file it did not create.
        dead = self.folder / "Agent.bat"
        dead.write_text('start "" pythonw.exe "gone.py"\r\n', encoding="utf-8")
        stale = startup.stale_entries(folder=self.folder)
        self.assertEqual([p.name for p in stale], ["Agent.bat"])
        self.assertTrue(dead.exists())
        ok, note = startup.enable(folder=self.folder)
        self.assertTrue(ok, note)
        self.assertIn("Agent.bat", note)
        self.assertTrue(dead.exists(), "installing our entry must not remove theirs")

    def test_a_live_entry_is_not_reported_as_stale(self):
        live = self.folder / "Ollama.bat"
        live.write_text(f'start "" "{sys.executable}"\r\n', encoding="utf-8")
        self.assertEqual(startup.stale_entries(folder=self.folder), [])

    def test_a_binary_shortcut_is_skipped_not_misparsed(self):
        # A real .lnk embeds its target path in binary metadata. A scanner that reads every
        # startup file as text finds that path, cannot resolve it, and reports confident
        # nonsense about a shortcut that works perfectly.
        (self.folder / "Ollama.lnk").write_bytes(
            b"\x4c\x00\x00\x00" + b'start "" "D:\\no-such\\Ollama.py"')
        self.assertEqual(startup.stale_entries(folder=self.folder), [])

    def test_a_relative_target_next_to_the_launcher_is_checked(self):
        # %~dp0 is the Startup folder itself, so a launcher that names a file beside it has to
        # be resolved against that directory -- not skipped, and not treated as a PATH lookup.
        (self.folder / "live.py").write_text("print(1)", encoding="utf-8")
        (self.folder / "KeepsRunning.bat").write_text(
            'cd /d "%~dp0"\r\nstart "" pythonw.exe "%~dp0live.py"\r\n', encoding="utf-8")
        (self.folder / "Broken.bat").write_text(
            'cd /d "%~dp0"\r\nstart "" pythonw.exe "%~dp0gone.py"\r\n', encoding="utf-8")
        self.assertEqual([p.name for p in startup.stale_entries(folder=self.folder)],
                         ["Broken.bat"])

    def test_our_own_entry_does_not_read_as_stale(self):
        startup.enable(folder=self.folder)
        self.assertEqual(startup.stale_entries(folder=self.folder), [])

    def test_a_missing_startup_folder_is_refused_before_any_write(self):
        # The note has to say the folder is absent, not merely that something failed: a
        # write error deeper in the same path would mention the path too, and an operator
        # reading "could not write" would hunt for a permissions problem that isn't there.
        shadow = self.folder / "missing" / "deeper"
        with mock.patch.object(startup, "default_folder", return_value=str(shadow)):
            ok, note = startup.enable()
        self.assertFalse(ok)
        self.assertIn("not found", note)
        self.assertIn("missing", note)
        self.assertFalse(shadow.exists())
        self.assertEqual(startup.state(), "off")

    def test_default_folder_follows_appdata(self):
        with mock.patch.dict(os.environ, {"APPDATA": str(self.folder)}):
            got = Path(startup.default_folder())
        self.assertEqual(got, self.folder / "Microsoft" / "Windows" / "Start Menu"
                         / "Programs" / "Startup")


class ImportIsInertTests(unittest.TestCase):
    def test_importing_the_module_installs_nothing(self):
        # A module that writes a startup entry at import time is a persistence mechanism
        # with no user action behind it. Import in a child process whose APPDATA points at
        # an empty directory; the directory must stay empty.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = dict(os.environ, APPDATA=tmp.name)
        proc = subprocess.run(
            [sys.executable, "-c", "import startup; print(startup.state())"],
            cwd=str(ROOT), env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "off")
        self.assertEqual(os.listdir(tmp.name), [])


class ClockOptInDefaultTests(unittest.TestCase):
    def test_the_logon_clock_is_off_until_switched_on(self):
        self.assertIn("GOAL_CLOCK_START_AT_LOGON", config.DEFAULTS)
        self.assertIs(config.DEFAULTS["GOAL_CLOCK_START_AT_LOGON"], False)


class RealStartupFolderTests(unittest.TestCase):
    """The one directory this suite must never modify, checked by observation.

    Every other leg injects a folder, which proves intent but not fact: a code path that
    fell back to the real default when handed something it disliked would stay green here.
    This class reads the live folder once, runs the same calls the GUI makes with the
    default argument, and requires the listing to come back identical.
    """

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(startup.default_folder())
        cls.before = cls._snapshot()

    @classmethod
    def _snapshot(cls):
        if not cls.folder.is_dir():
            return None
        return sorted((p.name, p.stat().st_size, int(p.stat().st_mtime_ns))
                      for p in cls.folder.iterdir())

    def test_the_default_folder_is_a_real_startup_path(self):
        self.assertTrue(self.folder.is_dir(), str(self.folder))
        self.assertTrue(str(self.folder).lower().endswith(os.sep + "startup")
                        or self.folder.name.lower() == "startup", str(self.folder))

    def test_read_and_state_never_write(self):
        startup.read()
        startup.state()
        startup.stale_entries()

    def tearDown(self):
        after = self._snapshot()
        if after != RealStartupFolderTests.before:
            self.fail(f"the real Startup folder changed during this suite: "
                      f"{RealStartupFolderTests.before} -> {after}")


if __name__ == "__main__":
    unittest.main()
