"""Fixed Qoder workspace and submission-guard tests."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_delegate as qd


class FakeOS:
    """Only the two kill-switch probes the surviving preflight legs read.

    ``foreground_window``/``activate_window`` went with the IDE launcher:
    ``preflight_workspace``/``preflight_delegation`` consult
    ``kill_switch_active`` (and, for the record, ``ensure_kill_switch`` is no
    longer called on this path) and never touch a window.
    """

    def __init__(self, kill=False):
        self.kill = kill

    def ensure_kill_switch(self):
        pass

    def kill_switch_active(self):
        return self.kill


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
        with self.assertRaisesRegex(qd.DelegateError, r"untracked\.txt") as caught:
            qd.preflight_workspace(self.repo)
        self.assertIn(qd.WORKSPACE_DIRTY, str(caught.exception))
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
                os_module=FakeOS(kill=True))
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
                    os_module=FakeOS(kill=True))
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

    def test_kill_switch_latched_after_the_pinning_leg_still_refuses_the_cli_probe(self):
        # Retargeted from
        # ``test_kill_switch_latched_after_the_executable_probe_still_refuses_to_launch``.
        # The long uninterruptible step changed owner: workspace_base_commit
        # shells out to git for up to 20 s, and the step it now guards is
        # assert_cli_ready (spawn-capable) instead of Popen. Same property: a
        # latch that lands during the pin must be re-checked before that step
        # runs, so no CLI probe happens after the user already said stop.
        pinned = []

        def fake_base_commit(workspace, *, git=None):
            pinned.append(workspace)
            return "0123456789abcdef0123456789abcdef0123456789ab"

        class LateLatch:
            def kill_switch_active(self):
                return bool(pinned)

        with mock.patch.object(qd, "workspace_base_commit",
                               side_effect=fake_base_commit), \
                mock.patch.object(qd, "assert_cli_ready") as ready:
            with self.assertRaises(qd._Aborted):
                qd.preflight_delegation(self.repo, create=True,
                                        os_module=LateLatch())
        self.assertEqual(len(pinned), 1)
        ready.assert_not_called()

    def test_setup_without_os_module_or_stop_event_is_unchanged(self):
        # Retargeted from open_workspace_window to preflight_delegation: the
        # same "defaults stay working when neither stop flag is threaded"
        # promise, on the surviving call. assert_cli_ready is stubbed rather
        # than run, because the real leg resolves the pinned CLI out of the
        # host environment and a test must never approach launching qodercli.
        with mock.patch.object(qd, "assert_cli_ready",
                               return_value="C:/test/qodercli.exe"):
            target = qd.preflight_delegation(self.repo, create=True)
        self.assertEqual(target.workspace, self.workspace)
        self.assertEqual(
            target.base_commit, self.git(self.workspace, "rev-parse", "HEAD"))
        self.assertEqual(target.cli_path, "C:/test/qodercli.exe")

    # ------------------------------------------------------------------
    # Submission guards
    # ------------------------------------------------------------------
    def test_second_task_guard_is_refused(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        with self.assertRaisesRegex(qd.DelegateError, "already active"):
            qd.begin_task_delegation()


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

    def test_delegation_can_be_claimed_again_after_release(self):
        # Retargeted from ``test_raw_submission_works_again_after_release``.
        # The old body proved the guard let ``delegate_to_qoder`` through again,
        # down to the exact clipboard/keyboard sequence. That route is deleted,
        # so the surviving half of the property is the re-arm itself: after a
        # release the slot accepts a fresh claim rather than staying wedged.
        release = qd.begin_task_delegation()
        release()
        self.assertIs(qd._task_delegation_is_active(), False)

        again = qd.begin_task_delegation()
        self.addCleanup(again)
        self.assertIs(qd._task_delegation_is_active(), True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
