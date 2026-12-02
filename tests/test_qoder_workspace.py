"""Fixed Qoder workspace and submission-guard tests."""
import contextlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_delegate as qd


class FakeKeyboard:
    def __init__(self):
        self.events = []

    def hotkey(self, *keys):
        self.events.append(("hotkey", keys))

    def press(self, key):
        self.events.append(("press", key))


class FakeClipboard:
    def __init__(self):
        self.value = "previous"
        self.copies = []

    def paste(self):
        return self.value

    def copy(self, text):
        self.copies.append(text)
        self.value = text


class FakeOS:
    def __init__(self, hwnd, kill=False):
        self.hwnd = hwnd
        self.kill = kill

    def ensure_kill_switch(self):
        pass

    def kill_switch_active(self):
        return self.kill

    def foreground_window(self):
        return self.hwnd

    def activate_window(self, hwnd, maximize=False):
        self.hwnd = hwnd
        return True


class QoderWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "AgentBot"
        self.repo.mkdir()
        self.git(self.repo, "init")
        self.git(self.repo, "config", "user.email", "tests@example.invalid")
        self.git(self.repo, "config", "user.name", "Tests")
        (self.repo / "README.md").write_text("test\n", encoding="utf-8")
        self.git(self.repo, "add", "README.md")
        self.git(self.repo, "commit", "-m", "initial")
        self.git(self.repo, "branch", "-M", "main")
        self.workspace = qd.default_workspace(self.repo)
        self.window = qd.QoderWindow(
            hwnd=42, title="AgentBot-qoder-workspace - Qoder IDE",
            process="Qoder IDE.exe", left=0, top=0, width=1200, height=800)

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=cwd, text=True, capture_output=True,
            check=True).stdout.strip()

    def worktree_count(self):
        return len(self.git(self.repo, "worktree", "list", "--porcelain")
                   .split("worktree ")) - 1

    def test_workspace_is_created_once_on_the_fixed_branch(self):
        self.assertEqual(qd.preflight_workspace(self.repo, create=True), self.workspace)
        self.assertEqual(qd.preflight_workspace(self.repo, create=True), self.workspace)
        self.assertEqual(self.git(self.workspace, "branch", "--show-current"),
                         "kestrel-qoder")
        self.assertEqual(len(self.git(self.repo, "worktree", "list", "--porcelain")
                             .split("worktree ")) - 1, 2)

    def test_dirty_workspace_is_refused_without_cleaning(self):
        qd.preflight_workspace(self.repo, create=True)
        (self.workspace / "untracked.txt").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(qd.DelegateError, "dirty"):
            qd.preflight_workspace(self.repo)
        self.assertTrue((self.workspace / "untracked.txt").exists())

    def test_workspace_behind_main_is_refused_without_fast_forward(self):
        qd.preflight_workspace(self.repo, create=True)
        (self.repo / "README.md").write_text("main advanced\n", encoding="utf-8")
        self.git(self.repo, "add", "README.md")
        self.git(self.repo, "commit", "-m", "advance main")
        with self.assertRaisesRegex(qd.DelegateError, "behind main"):
            qd.preflight_workspace(self.repo)
        self.assertNotEqual(self.git(self.workspace, "rev-parse", "HEAD"),
                            self.git(self.repo, "rev-parse", "main"))

    def test_wrong_branch_is_refused_without_repair(self):
        qd.preflight_workspace(self.repo, create=True)
        self.git(self.workspace, "checkout", "-b", "wrong-branch")
        with self.assertRaisesRegex(qd.DelegateError, "branch"):
            qd.preflight_workspace(self.repo)
        self.assertEqual(self.git(self.workspace, "branch", "--show-current"),
                         "wrong-branch")

    def test_existing_workspace_window_is_preferred(self):
        with mock.patch.object(qd, "find_qoder_windows", return_value=[self.window]), \
                mock.patch.object(qd, "resolve_qoder_executable") as resolve:
            self.assertEqual(qd.open_workspace_window(self.workspace), self.window)
        resolve.assert_not_called()

    def test_missing_executable_is_refused_before_input(self):
        with mock.patch.object(qd, "find_qoder_windows", return_value=[]), \
                mock.patch.object(qd, "resolve_qoder_executable",
                                  side_effect=qd.DelegateError("Qoder IDE not found")):
            with self.assertRaisesRegex(qd.DelegateError, "not found"):
                qd.open_workspace_window(self.workspace)

    # ------------------------------------------------------------------
    # F1 — post-approval setup must be cancellable
    # ------------------------------------------------------------------
    def test_stop_event_prevents_the_worktree_mutation(self):
        import threading
        stop_event = threading.Event()
        stop_event.set()
        with self.assertRaises(qd._Cancelled):
            qd.preflight_workspace(
                self.repo, self.workspace, create=True, stop_event=stop_event)
        self.assertFalse(self.workspace.exists())
        self.assertEqual(self.worktree_count(), 1)

    def test_latched_kill_switch_prevents_the_worktree_mutation(self):
        with self.assertRaises(qd._Aborted):
            qd.preflight_workspace(
                self.repo, self.workspace, create=True,
                os_module=FakeOS(self.window.hwnd, kill=True))
        self.assertFalse(self.workspace.exists())
        self.assertEqual(self.worktree_count(), 1)

    def test_stop_event_aborts_an_existing_workspace_preflight(self):
        import threading
        qd.preflight_workspace(self.repo, create=True)
        self.assertTrue(self.workspace.is_dir())
        stop_event = threading.Event()
        stop_event.set()
        with mock.patch.object(qd.subprocess, "run") as run:
            with self.assertRaises(qd._Cancelled):
                qd.preflight_workspace(
                    self.repo, self.workspace, stop_event=stop_event)
        run.assert_not_called()

    def test_latched_kill_switch_aborts_an_existing_workspace_preflight(self):
        qd.preflight_workspace(self.repo, create=True)
        self.assertTrue(self.workspace.is_dir())
        with mock.patch.object(qd.subprocess, "run") as run:
            with self.assertRaises(qd._Aborted):
                qd.preflight_workspace(
                    self.repo, self.workspace,
                    os_module=FakeOS(self.window.hwnd, kill=True))
        run.assert_not_called()

    def test_kill_switch_latched_midway_stops_the_remaining_checks(self):
        # The steady-state path verifies the worktree with six git calls. A
        # latch that lands partway through must abort before the next call
        # rather than finish the whole verification block.
        qd.preflight_workspace(self.repo, create=True)
        calls = []
        real = qd._git_result

        def counting(repo_root, *args):
            calls.append(args[0] if args else "")
            return real(repo_root, *args)

        class LateLatch:
            def kill_switch_active(self):
                return len(calls) >= 2

        with mock.patch.object(qd, "_git_result", counting):
            with self.assertRaises(qd._Aborted):
                qd.preflight_workspace(
                    self.repo, self.workspace, os_module=LateLatch())
        self.assertEqual(len(calls), 2)

    def test_stop_event_prevents_the_ide_launch(self):
        import threading
        launched = []
        stop_event = threading.Event()
        stop_event.set()
        with mock.patch.object(qd, "resolve_qoder_executable",
                                  return_value="qoder-ide.exe"):
            with self.assertRaises(qd._Cancelled):
                qd.open_workspace_window(
                    self.workspace, find_windows=lambda: [],
                    launch=launched.append, sleep=lambda _: None,
                    stop_event=stop_event)
        self.assertEqual(launched, [])

    def test_latched_kill_switch_prevents_the_ide_launch(self):
        launched = []
        with mock.patch.object(qd, "resolve_qoder_executable",
                                  return_value="qoder-ide.exe"):
            with self.assertRaises(qd._Aborted):
                qd.open_workspace_window(
                    self.workspace, find_windows=lambda: [],
                    launch=launched.append, sleep=lambda _: None,
                    os_module=FakeOS(self.window.hwnd, kill=True))
        self.assertEqual(launched, [])

    def test_kill_switch_latched_after_the_executable_probe_still_refuses_to_launch(self):
        # The executable probe is the long uninterruptible step (up to 10 s per
        # candidate), so the abort must be re-checked after it and before Popen.
        launched = []
        os_module = FakeOS(self.window.hwnd)

        def resolve(**kwargs):
            os_module.kill = True
            return "qoder-ide.exe"

        with mock.patch.object(qd, "resolve_qoder_executable", side_effect=resolve):
            with self.assertRaises(qd._Aborted):
                qd.open_workspace_window(
                    self.workspace, find_windows=lambda: [],
                    launch=launched.append, sleep=lambda _: None,
                    os_module=os_module)
        self.assertEqual(launched, [])

    def test_stop_during_the_window_poll_reports_a_may_be_open_window(self):
        import threading
        launched = []
        stop_event = threading.Event()

        class Clock:
            value = 0.0

            def monotonic(self):
                return self.value

            def sleep(self, seconds):
                self.value += seconds

        clock = Clock()

        def record_launch(path):
            launched.append(path)
            stop_event.set()

        with mock.patch.object(qd, "resolve_qoder_executable",
                               return_value="qoder-ide.exe"):
            try:
                qd.open_workspace_window(
                    self.workspace, find_windows=lambda: [],
                    launch=record_launch, sleep=clock.sleep,
                    monotonic=clock.monotonic, stop_event=stop_event)
            except qd._Cancelled as exc:
                outcome = exc
            else:
                self.fail("the poll loop ignored the stop request")
        self.assertEqual(launched, [self.workspace])
        self.assertIs(getattr(outcome, "window_may_exist", False), True)

    def test_setup_without_os_module_or_stop_event_is_unchanged(self):
        launched = []
        with mock.patch.object(qd, "resolve_qoder_executable",
                               return_value="qoder-ide.exe"):
            window = qd.open_workspace_window(
                self.workspace, find_windows=lambda: [self.window],
                launch=launched.append, sleep=lambda _: None)
        self.assertEqual(window, self.window)
        self.assertEqual(launched, [])

    # ------------------------------------------------------------------
    # Submission guards
    # ------------------------------------------------------------------
    def test_raw_submission_is_blocked_while_task_guard_is_active(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        clipboard = FakeClipboard()
        keyboard = FakeKeyboard()
        result = qd.delegate_to_qoder(
            "build", os_module=FakeOS(self.window.hwnd),
            find_windows=lambda: [self.window], clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None)
        self.assertIn("Task Master", result)
        self.assertEqual(clipboard.copies, [])
        self.assertEqual(keyboard.events, [])

    def test_second_task_guard_is_refused(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        with self.assertRaisesRegex(qd.DelegateError, "already active"):
            qd.begin_task_delegation()

    def test_task_submission_preserves_prompt_and_success_message(self):
        keyboard = FakeKeyboard()
        clipboard = FakeClipboard()
        result = qd.submit_task_prompt(
            "line one\nline two", "tests passed", self.window,
            os_module=FakeOS(self.window.hwnd), clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None)
        self.assertEqual(result, qd.SUCCESS_MESSAGE)
        self.assertEqual(clipboard.copies, ["line one\nline two", "previous"])
        self.assertEqual(keyboard.events, [
            ("hotkey", ("ctrl", "l")),
            ("hotkey", ("ctrl", "v")),
            ("press", "enter"),
        ])

    def test_task_submission_honors_a_stop_before_any_input(self):
        import threading
        keyboard = FakeKeyboard()
        clipboard = FakeClipboard()
        stop_event = threading.Event()
        stop_event.set()
        result = qd.submit_task_prompt(
            "build", "tests passed", self.window,
            os_module=FakeOS(self.window.hwnd), clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None, stop_event=stop_event)
        self.assertTrue(result.startswith("ABORTED:"), result)
        self.assertEqual(clipboard.copies, [])
        self.assertEqual(keyboard.events, [])


class TaskDelegationGuardTests(unittest.TestCase):
    """Release-path coverage for the process-local Task Master guard."""

    def setUp(self):
        # Registered first so it runs last (addCleanup is LIFO) and the guard
        # is cleared even when an assertion fails before release is reached.
        self.addCleanup(self._force_clear_guard)

    @staticmethod
    def _force_clear_guard():
        with qd._task_guard_lock:
            qd._task_delegation_active = False

    @staticmethod
    def window(hwnd=42):
        return qd.QoderWindow(
            hwnd=hwnd, title="AgentBot-qoder-workspace - Qoder IDE",
            process="Qoder IDE.exe", left=0, top=0, width=1200, height=800)

    def test_release_deactivates_the_task_guard(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)

        self.assertIs(qd._task_delegation_is_active(), True)
        release()
        self.assertIs(qd._task_delegation_is_active(), False)
        # Release is idempotent; a second call must not raise or re-arm.
        release()
        self.assertIs(qd._task_delegation_is_active(), False)

    def test_stale_release_cannot_clear_a_newer_delegation(self):
        release_a = qd.begin_task_delegation()
        self.addCleanup(release_a)
        release_a()
        self.assertIs(qd._task_delegation_is_active(), False)

        release_b = qd.begin_task_delegation()
        self.addCleanup(release_b)

        self.assertIs(qd._task_delegation_is_active(), True)
        release_a()  # Stale release from the finished delegation.
        self.assertIs(qd._task_delegation_is_active(), True)
        release_b()
        self.assertIs(qd._task_delegation_is_active(), False)

    def test_raw_submission_works_again_after_release(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        release()

        window = self.window(hwnd=7)
        clipboard = FakeClipboard()
        keyboard = FakeKeyboard()
        result = qd.delegate_to_qoder(
            "build", os_module=FakeOS(window.hwnd),
            find_windows=lambda: [window], clipboard=clipboard,
            keyboard=keyboard, sleep=lambda _: None)

        self.assertEqual(result, qd.SUCCESS_MESSAGE)
        self.assertEqual(clipboard.copies, ["build", "previous"])
        self.assertEqual(keyboard.events, [
            ("hotkey", ("ctrl", "l")),
            ("hotkey", ("ctrl", "v")),
            ("press", "enter"),
        ])


class CaptureGuardTests(unittest.TestCase):
    """F3 — the crop is bounded to the verified window rect, with Kestrel hidden."""

    WINDOW = qd.QoderWindow(
        hwnd=42, title="AgentBot-qoder-workspace - Qoder IDE",
        process="Qoder IDE.exe", left=0, top=0, width=100, height=50)

    class FakeShot:
        rgb = b"rgb"
        size = (100, 50)

    class FakeSession:
        def __init__(self, recorder):
            self.recorder = recorder

        def __enter__(self):
            return self

        def __exit__(self, *exc_info):
            return False

        def grab(self, region):
            self.recorder.append(("grab", region))
            return CaptureGuardTests.FakeShot()

    class ProbeOS:
        """Only the primitives os_control really exports."""

        def __init__(self, hwnd, handlers=None):
            self.hwnd = hwnd
            self.calls = []
            self._handlers = handlers

        def foreground_window(self):
            self.calls.append(("foreground",))
            return self.hwnd

        def _visibility_handlers(self):
            self.calls.append(("handlers",))
            if self._handlers is None:
                return (None, None)
            return self._handlers

    def setUp(self):
        import mss
        self.grabs = []
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(mock.patch.object(
            mss, "mss", lambda *_a, **_k: self.FakeSession(self.grabs)))
        self.stack.enter_context(mock.patch.object(
            mss.tools, "to_png", lambda *_a, **_k: b"png"))
        self.temp_dir = Path(tempfile.gettempdir())
        self.before = sorted(self.temp_dir.glob("kestrel-qoder-*.png"))
        self.addCleanup(self._remove_written_captures)

    def _remove_written_captures(self):
        for path in sorted(self.temp_dir.glob("kestrel-qoder-*.png")):
            if path not in self.before:
                path.unlink(missing_ok=True)

    def capture(self, os_module):
        return qd.capture_workspace_window(
            "AgentBot-qoder-workspace",
            find_windows=lambda: [self.WINDOW], os_module=os_module)

    def test_foreign_foreground_window_does_not_block_the_crop(self):
        # Monitoring runs while the user chats in Kestrel, so a foreign
        # foreground window is the normal case: the crop is bounded by the
        # verified window rect and by hiding Kestrel, not by focus. The focus
        # gate belongs to keystroke injection (``_check``), not to a grab.
        events = []
        os_module = self.ProbeOS(
            999, handlers=(lambda: events.append("hide"),
                           lambda: events.append("show")))
        path = self.capture(os_module)
        try:
            self.assertEqual(events, ["hide", "show"])
            self.assertEqual(len(self.grabs), 1)
            self.assertEqual(self.grabs[0][1], {
                "left": 0, "top": 0, "width": 100, "height": 50})
            self.assertEqual(Path(path).read_bytes(), b"png")
        finally:
            Path(path).unlink(missing_ok=True)

    def test_unreadable_foreground_probe_does_not_block_the_crop(self):
        class Unreadable:
            def foreground_window(self):
                raise RuntimeError("query failed")

            def _visibility_handlers(self):
                return (lambda: None, lambda: None)

        path = self.capture(Unreadable())
        try:
            self.assertEqual(len(self.grabs), 1)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_hide_and_restore_run_once_each(self):
        events = []
        os_module = self.ProbeOS(
            self.WINDOW.hwnd,
            handlers=(lambda: events.append("hide"),
                      lambda: events.append("show")))
        path = self.capture(os_module)
        try:
            self.assertEqual(events, ["hide", "show"])
            self.assertEqual(len(self.grabs), 1)
            self.assertEqual(Path(path).read_bytes(), b"png")
        finally:
            Path(path).unlink(missing_ok=True)

    def test_hide_failure_skips_the_observation(self):
        # A hide that raises means Qt never took Kestrel off screen, so the
        # crop could still contain the user's own chat. Skipping the
        # observation (instead of capturing anyway) costs one monitor miss and
        # prevents the paid ``analyze`` call from receiving that PNG.
        events = []

        def hide():
            events.append("hide")
            raise RuntimeError("GUI hide timed out")

        os_module = self.ProbeOS(
            self.WINDOW.hwnd, handlers=(hide, lambda: events.append("show")))
        with self.assertRaisesRegex(qd.DelegateError, "hid"):
            self.capture(os_module)
        self.assertEqual(events, ["hide", "show"])
        self.assertEqual(self.grabs, [])
        self.assertEqual(
            sorted(self.temp_dir.glob("kestrel-qoder-*.png")), self.before)

    def test_missing_visibility_handlers_are_a_no_op(self):
        path = self.capture(self.ProbeOS(self.WINDOW.hwnd))
        try:
            self.assertEqual(len(self.grabs), 1)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_probe_without_foreground_window_still_captures(self):
        class HandlersOnly:
            def _visibility_handlers(self):
                return (lambda: None, lambda: None)

        path = self.capture(HandlersOnly())
        try:
            self.assertEqual(len(self.grabs), 1)
        finally:
            Path(path).unlink(missing_ok=True)

    def test_calling_without_os_module_is_unchanged(self):
        path = qd.capture_workspace_window(
            "AgentBot-qoder-workspace",
            find_windows=lambda: [self.WINDOW])
        try:
            self.assertEqual(len(self.grabs), 1)
        finally:
            Path(path).unlink(missing_ok=True)


class ExecutableResolutionTests(unittest.TestCase):
    """resolve_qoder_executable probes install-path candidates for --new-window."""

    CLI_TEXT = "Qoder CLI is not installed. Install: https://qoder.com"
    IDE_TEXT = "-n --new-window   Force to open a new window."

    class Installer:
        """A fake LOCALAPPDATA tree plus a --help recorder for the candidates."""

        def __init__(self, root, known):
            self.bin = Path(root) / "Programs" / "Qoder IDE" / "bin"
            self.bin.mkdir(parents=True)
            self.known = known
            self.probed = []

        def add(self, name):
            (self.bin / name).write_text("", encoding="utf-8")
            return self

        def path(self, name):
            return str(self.bin / name)

        def run(self, argv, **kwargs):
            self.probed.append(argv[0])
            returncode, text = self.known[Path(argv[0]).name]
            return qd.subprocess.CompletedProcess(
                argv, returncode, text, "")

    def resolve(self, installer, extra_env=None):
        env = {"LOCALAPPDATA": str(installer.bin.parents[2]),
               "QODER_IDE_PATH": ""}
        env.update(extra_env or {})
        with mock.patch.object(qd.subprocess, "run", installer.run):
            return qd.resolve_qoder_executable(env=env, which=lambda name: None)

    def test_code_cmd_is_used_when_the_qoder_shim_cannot_open_windows(self):
        # This install ships no qoder.exe and its qoder.cmd is the Qoder CLI
        # shim (rc=127), so only bin/code.cmd advertises --new-window.
        with tempfile.TemporaryDirectory() as root:
            installer = ExecutableResolutionTests.Installer(root, {
                "qoder.exe": (127, ExecutableResolutionTests.CLI_TEXT),
                "qoder.cmd": (127, ExecutableResolutionTests.CLI_TEXT),
                "code.cmd": (0, ExecutableResolutionTests.IDE_TEXT),
            })
            for name in ("qoder.exe", "qoder.cmd", "code.cmd"):
                installer.add(name)
            self.assertEqual(self.resolve(installer), installer.path("code.cmd"))
            self.assertEqual(installer.probed, [
                installer.path("qoder.exe"), installer.path("qoder.cmd"),
                installer.path("code.cmd")])

    def test_configured_path_still_wins_over_the_install_candidates(self):
        with tempfile.TemporaryDirectory() as root:
            installer = ExecutableResolutionTests.Installer(root, {
                "chosen.exe": (0, ExecutableResolutionTests.IDE_TEXT),
                "qoder.cmd": (127, ExecutableResolutionTests.CLI_TEXT),
            })
            installer.add("qoder.cmd")
            chosen = Path(root) / "chosen.exe"
            chosen.write_text("", encoding="utf-8")
            resolved = self.resolve(
                installer, {"QODER_IDE_PATH": str(chosen)})
            self.assertEqual(resolved, str(chosen))
            self.assertEqual(installer.probed, [str(chosen)])

    def test_no_candidate_offering_new_window_still_raises(self):
        # Fail-closed: a PATH shim and an Electron build that both answer
        # --help without --new-window must not be launched as the IDE.
        with tempfile.TemporaryDirectory() as root:
            installer = ExecutableResolutionTests.Installer(root, {
                "qoder.cmd": (127, ExecutableResolutionTests.CLI_TEXT),
                "code.cmd": (0, "Electron main-process log lines"),
            })
            for name in ("qoder.cmd", "code.cmd"):
                installer.add(name)
            with self.assertRaises(qd.DelegateError):
                self.resolve(installer)
            self.assertEqual(installer.probed, [
                installer.path("qoder.cmd"), installer.path("code.cmd")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
