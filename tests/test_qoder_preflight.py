"""R5 preflight refusals. Nothing here touches the live qoder workspace, the
real ~/.qoder config, or qodercli itself: every git and CLI call is injected.

The four refusals this module exists to gate, each one *before* a privileged
child exists:
  1. dirty workspace   -> WORKSPACE_DIRTY, naming the changed paths
  2. workspace behind main -> the pre-existing refusal (regression guard)
  3. absent / unpinned CLI -> CLI_MISSING
  4. a concurrent delegation -> begin_task_delegation (R5b, spec OQ9)
"""
import dataclasses
import inspect
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import qoder_delegate as qd
import qoder_runner as qr


class FakeGit:
    """Answer exactly the calls ``preflight_workspace`` makes, and nothing else."""

    def __init__(self, workspace, repo, *, status="", head="340ff99abc",
                 branch=None, common=None):
        self.workspace = Path(workspace)
        self.repo = Path(repo)
        self.status = status
        self.head = head
        self.branch = qd.WORKSPACE_BRANCH if branch is None else branch
        self.common = str(self.repo / ".git" if common is None else common)
        self.calls = []

    def __call__(self, cwd, *args):
        self.calls.append((str(Path(cwd)), tuple(args)))
        if args[:2] == ("status", "--porcelain"):
            return self.status
        if args == ("rev-parse", "--show-toplevel"):
            return str(Path(cwd))
        if args == ("rev-parse", "--git-common-dir"):
            return self.common
        if args == ("branch", "--show-current"):
            return self.branch
        if args == ("rev-parse", "HEAD"):
            return self.head
        raise AssertionError(f"unexpected git call: {args}")


class WorkspaceFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / "AgentBot"
        self.repo.mkdir()
        self.workspace = self.root / "AgentBot-qoder-workspace"
        self.workspace.mkdir()

    def git(self, **overrides):
        return FakeGit(self.workspace, self.repo, **overrides)

    def run_preflight(self, git, behind="0", **kwargs):
        result = mock.Mock(returncode=0, stdout=f"{behind}\n", stderr="")
        with mock.patch.object(qd, "_git", git), \
                mock.patch.object(qd, "_git_result",
                                  mock.Mock(return_value=result)):
            return qd.preflight_workspace(self.repo, self.workspace, **kwargs)


class PreflightTests(WorkspaceFixture):

# ----------------------------------------------------------------------
# Item 1: dirty_paths / workspace_base_commit, and the refusal that names them
# ----------------------------------------------------------------------
    def test_dirty_paths_lists_modified_and_untracked(self):
        fake = mock.Mock(return_value=" M parser.py\n?? scratch.py\n")
        with mock.patch.object(qd, "_git", fake):
            self.assertEqual(
                qd.dirty_paths("C:/ws", git=None), ["parser.py", "scratch.py"])
        fake.assert_called_once_with("C:/ws", "status", "--porcelain", "-uall")

    def test_dirty_paths_keeps_the_new_end_of_a_rename(self):
        fake = mock.Mock(return_value="R  old/name.py -> new/name.py\n")
        self.assertEqual(qd.dirty_paths("C:/ws", git=fake), ["new/name.py"])

    def test_dirty_paths_is_empty_on_a_clean_workspace(self):
        self.assertEqual(qd.dirty_paths("C:/ws", git=lambda *a: ""), [])

    def test_dirty_paths_defaults_to_the_module_git(self):
        fake = mock.Mock(return_value=" M a.py\n")
        with mock.patch.object(qd, "_git", fake):
            self.assertEqual(qd.dirty_paths("C:/ws"), ["a.py"])

    def test_workspace_base_commit_is_the_worktree_head(self):
        fake = mock.Mock(return_value="340ff99abc\n")
        with mock.patch.object(qd, "_git", fake):
            self.assertEqual(qd.workspace_base_commit("C:/ws"), "340ff99abc")
        fake.assert_called_once_with("C:/ws", "rev-parse", "HEAD")

    def test_clean_workspace_passes_preflight(self):
        """Control: the dirty refusals below must not be passing by accident."""
        self.assertEqual(self.run_preflight(self.git()), self.workspace)

    def test_preflight_dirty_refusal_names_the_changed_paths(self):
        git = self.git(status=" M parser.py\n?? scratch.py\n")
        with self.assertRaises(qd.DelegateError) as caught:
            self.run_preflight(git)
        message = str(caught.exception)
        self.assertIn(qd.WORKSPACE_DIRTY, message)
        self.assertIn("parser.py", message)
        self.assertIn("scratch.py", message)
        self.assertIn("dirty", message.lower())

    def test_preflight_dirty_refusal_lists_at_most_eight_paths(self):
        porcelain = "".join(f"?? file{i}.py\n" for i in range(12))
        git = self.git(status=porcelain)
        with self.assertRaises(qd.DelegateError) as caught:
            self.run_preflight(git)
        listed = str(caught.exception).split(":", 1)[1].split(";")[0]
        self.assertEqual(len([p for p in listed.split(",") if p.strip()]), 8)

    def test_preflight_status_leg_also_asks_for_every_untracked_file(self):
        """I-3, second call site: the refusal leg at the status check must pass
        ``-uall`` too, or the nested paths the message promises are never
        enumerated. ``NestedUntrackedTests`` covers the behaviour itself."""
        git = self.git(status="?? junk_dir/\n")
        with self.assertRaises(qd.DelegateError):
            self.run_preflight(git)
        self.assertIn(("status", "--porcelain", "-uall"),
                      [args for _, args in git.calls])

    def test_preflight_still_refuses_a_workspace_behind_main(self):
        """Regression guard: the check at qoder_delegate.py:408-413 survives."""
        git = self.git(status="")
        with self.assertRaises(qd.DelegateError) as caught:
            self.run_preflight(git, behind="3")
        self.assertIn("behind main", str(caught.exception))

    def test_dirty_is_refused_before_the_behind_main_probe(self):
        git = self.git(status="?? scratch.py\n")
        result = mock.Mock(returncode=0, stdout="0\n", stderr="")
        with mock.patch.object(qd, "_git", git), \
                mock.patch.object(qd, "_git_result", result) as behind:
            with self.assertRaises(qd.DelegateError):
                qd.preflight_workspace(self.repo, self.workspace)
        self.assertEqual(behind.call_args_list, [])


# ----------------------------------------------------------------------
# Item 1b: the untracked-directory collapse, measured against real git
# ----------------------------------------------------------------------
class NestedUntrackedTests(unittest.TestCase):
    """I-3: no injected fake can observe this.

    ``git status --porcelain`` defaults to ``-unormal``, which collapses a
    wholly-untracked directory to its own name (measured: ``?? junk_dir/``), so
    R5(a) cannot name ``junk_dir/sub/nested.txt`` without ``-uall``. A fake git
    returns whatever the test hands it, so these tests drive a real repository
    and a real worktree.
    """

    @staticmethod
    def git(cwd, *args):
        return subprocess.run(
            ["git", *args], cwd=str(cwd), text=True, capture_output=True,
            check=True).stdout.strip()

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
        self.git(self.repo, "worktree", "add", "-b", qd.WORKSPACE_BRANCH,
                 str(self.workspace), "HEAD")
        (self.workspace / "junk_dir" / "sub").mkdir(parents=True)
        (self.workspace / "junk_dir" / "top.txt").write_text(
            "junk\n", encoding="utf-8")
        (self.workspace / "junk_dir" / "sub" / "nested.txt").write_text(
            "junk\n", encoding="utf-8")

    def test_dirty_paths_lists_files_inside_an_untracked_directory(self):
        paths = qd.dirty_paths(self.workspace)
        self.assertIn("junk_dir/top.txt", paths)
        self.assertIn("junk_dir/sub/nested.txt", paths)

    def test_dirty_refusal_names_the_nested_path_not_just_the_directory(self):
        with self.assertRaises(qd.DelegateError) as caught:
            qd.preflight_workspace(self.repo, self.workspace)
        message = str(caught.exception)
        self.assertIn(qd.WORKSPACE_DIRTY, message)
        self.assertIn("junk_dir/sub/nested.txt", message)


# ----------------------------------------------------------------------
# Item 2: DelegationTarget and the aggregate entry point
# ----------------------------------------------------------------------
class DelegationTargetTests(unittest.TestCase):
    def test_target_carries_the_three_proven_facts(self):
        target = qd.DelegationTarget(
            workspace=Path("C:/ws"), base_commit="340ff99", cli_path="C:/c")
        self.assertEqual(target.workspace, Path("C:/ws"))
        self.assertEqual(target.base_commit, "340ff99")
        self.assertEqual(target.cli_path, "C:/c")

    def test_target_is_frozen(self):
        target = qd.DelegationTarget(
            workspace=Path("C:/ws"), base_commit="340ff99", cli_path="C:/c")
        with self.assertRaises(dataclasses.FrozenInstanceError):
            target.workspace = Path("C:/elsewhere")

    def test_target_needs_every_fact(self):
        """A target without a base commit could not be measured after the run."""
        with self.assertRaises(TypeError):
            qd.DelegationTarget(workspace=Path("C:/ws"), cli_path="C:/c")


class PreflightDelegationTests(WorkspaceFixture):
    def test_preflight_workspace_signature_is_unchanged(self):
        params = inspect.signature(qd.preflight_workspace).parameters
        self.assertEqual(list(params), ["repo_root", "workspace", "create",
                                       "os_module", "stop_event"])
        self.assertEqual(
            [(n, p.kind) for n, p in params.items()
             if p.kind is inspect.Parameter.KEYWORD_ONLY],
            [("os_module", inspect.Parameter.KEYWORD_ONLY),
             ("stop_event", inspect.Parameter.KEYWORD_ONLY)])

    def test_preflight_delegation_signature(self):
        params = inspect.signature(qd.preflight_delegation).parameters
        self.assertEqual(list(params), ["repo_root", "workspace", "create",
                                       "env", "os_module", "stop_event"])
        self.assertIs(params["create"].default, False)
        self.assertIsNone(params["env"].default)

    def test_preflight_delegation_returns_the_target_facts(self):
        git = self.git(head="340ff99abc")
        clean = mock.Mock(returncode=0, stdout="0\n", stderr="")
        with mock.patch.object(qd, "_git", git), \
                mock.patch.object(qd, "_git_result",
                                  mock.Mock(return_value=clean)), \
                mock.patch.object(qr, "resolve_cli",
                                  return_value="C:/cli.exe") as resolve:
            target = qd.preflight_delegation(self.repo, self.workspace)
        self.assertEqual(target.workspace, self.workspace)
        self.assertEqual(target.base_commit, "340ff99abc")
        self.assertEqual(target.cli_path, "C:/cli.exe")
        resolve.assert_called_once()

    def test_dirty_workspace_never_reaches_the_cli(self):
        """R5: the refusal happens while no privileged child could exist."""
        git = self.git(status="?? scratch.py\n")
        clean = mock.Mock(returncode=0, stdout="0\n", stderr="")
        with mock.patch.object(qd, "_git", git), \
                mock.patch.object(qd, "_git_result",
                                  mock.Mock(return_value=clean)), \
                mock.patch.object(qr, "resolve_cli") as resolve:
            with self.assertRaises(qd.DelegateError) as caught:
                qd.preflight_delegation(self.repo, self.workspace)
        self.assertIn(qd.WORKSPACE_DIRTY, str(caught.exception))
        resolve.assert_not_called()

    def test_missing_workspace_without_create_refuses_and_makes_nothing(self):
        gone = self.root / "not-created"
        with mock.patch.object(qr, "resolve_cli") as resolve:
            with self.assertRaises(qd.DelegateError):
                qd.preflight_delegation(self.repo, gone)
        self.assertFalse(gone.exists())
        resolve.assert_not_called()

    def test_stop_event_cancels_before_the_cli_is_resolved(self):
        stop_event = threading.Event()
        stop_event.set()
        git = self.git()
        with mock.patch.object(qd, "_git", git), \
                mock.patch.object(qr, "resolve_cli") as resolve:
            with self.assertRaises(qd._Cancelled):
                qd.preflight_delegation(self.repo, self.workspace,
                                        stop_event=stop_event)
        self.assertEqual(git.calls, [])
        resolve.assert_not_called()

    def test_latched_kill_switch_cancels_before_the_cli_is_resolved(self):
        class Killed:
            def kill_switch_active(self):
                return True

        with mock.patch.object(qr, "resolve_cli") as resolve:
            with self.assertRaises(qd._Aborted):
                qd.preflight_delegation(self.repo, self.workspace,
                                        os_module=Killed())
        resolve.assert_not_called()

    def test_stop_during_the_base_commit_lookup_never_reaches_the_cli_probe(self):
        """I-2: the gap between the base-commit lookup and the CLI probe.

        ``workspace_base_commit`` shells out to git (``_git`` allows 20 s), so a
        Stop pressed while it runs has to be observed before the spawn-capable
        ``assert_cli_ready`` leg. The stop is armed on the ``rev-parse HEAD``
        call itself, which also pins the leg order that :509-514 rules: the
        workspace and base-commit legs run first. ``assert_cli_ready`` is a
        *recording* fake, so "not reached" is something the test can observe;
        a raising fake would report the same failure either way.
        """
        stop_event = threading.Event()
        git = self.git()

        def git_that_stops(cwd, *args):
            out = git(cwd, *args)
            if args == ("rev-parse", "HEAD"):
                stop_event.set()  # a Stop pressed while git is still running
            return out

        clean = mock.Mock(returncode=0, stdout="0\n", stderr="")
        cli_probe = mock.Mock(return_value="C:/cli.exe")
        with mock.patch.object(qd, "_git", git_that_stops), \
                mock.patch.object(qd, "_git_result",
                                  mock.Mock(return_value=clean)), \
                mock.patch.object(qd, "assert_cli_ready", cli_probe):
            with self.assertRaises(qd._Cancelled):
                qd.preflight_delegation(self.repo, self.workspace,
                                        stop_event=stop_event)
        self.assertIn(("rev-parse", "HEAD"), [args for _, args in git.calls],
                      "the base-commit leg never ran, so this proves nothing "
                      "about the window after it")
        cli_probe.assert_not_called()


# ----------------------------------------------------------------------
# Item 3: the CLI leg, reduced to what is deterministic (Ruling W)
# ----------------------------------------------------------------------
class CliReadyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.cli = self.home / qr.CLI_RELATIVE_PATH
        self.cli.parent.mkdir(parents=True, exist_ok=True)
        self.cli.write_text("placeholder", encoding="utf-8")
        self.env = {"USERPROFILE": str(self.home)}

    def probe(self, text):
        return mock.Mock(returncode=0, stdout=text, stderr="")

    def test_absent_cli_refuses_with_the_missing_code(self):
        def missing(env, *, run=None):
            raise qr.RunnerError(f"{qr.SPAWN_FAILED}: Qoder CLI not found")

        with self.assertRaises(qd.DelegateError) as caught:
            qd.assert_cli_ready(self.env, resolve=missing)
        self.assertIn(qd.CLI_MISSING, str(caught.exception))

    def test_wrong_pinned_version_refuses_with_the_missing_code(self):
        def wrong(env, *, run=None):
            raise qr.RunnerError(
                f"{qr.SPAWN_FAILED}: expected qodercli {qr.CLI_VERSION}, "
                "got '1.0.0'")

        with self.assertRaises(qd.DelegateError) as caught:
            qd.assert_cli_ready(self.env, resolve=wrong)
        self.assertIn(qd.CLI_MISSING, str(caught.exception))

    def test_a_missing_cli_never_surfaces_as_an_auth_refusal(self):
        def missing(env, *, run=None):
            raise qr.RunnerError(f"{qr.SPAWN_FAILED}: Qoder CLI not found")

        with self.assertRaises(qd.DelegateError) as caught:
            qd.assert_cli_ready(self.env, resolve=missing)
        self.assertNotIn(qd.CLI_UNAUTHENTICATED, str(caught.exception))

    def test_cli_refusal_text_offers_no_login_remedy(self):
        """Minor: preflight cannot prove authentication (Ruling W), so the
        refusal must describe a CLI that is not found or not resolvable and
        must not tell the user to sign in. Telling them to log in re-imports
        the auth framing the ruling removed, and it sends users to fix a
        thing this code never measured."""
        def missing(env, *, run=None):
            raise qr.RunnerError(f"{qr.SPAWN_FAILED}: Qoder CLI not found")

        with self.assertRaises(qd.DelegateError) as caught:
            qd.assert_cli_ready(self.env, resolve=missing)
        message = str(caught.exception).lower()
        self.assertIn(qd.CLI_MISSING.lower(), message)
        for claim in ("sign in", "signin", "log in", "login", "logged in",
                      "authenticate"):
            self.assertNotIn(claim, message)

    def test_only_the_version_probe_is_spawned(self):
        """No ``status`` child: the probe that carries the account email is
        never run here, so nothing from it can reach a message or a log."""
        run = mock.Mock(return_value=self.probe(f"{qr.CLI_VERSION}\n"))
        self.assertEqual(Path(qd.assert_cli_ready(self.env, run=run)), self.cli)
        self.assertEqual(len(run.call_args_list), 1)
        self.assertEqual(run.call_args[0][0][1:], ["--version"])

    def test_a_logged_out_status_shape_does_not_refuse_before_the_run(self):
        """Ruling W. Measured: ``status`` returns rc 0 and prints no login
        marker, so no pre-run probe can prove auth. Refusing on a guess would
        block every delegation, which is worse than a fast failed first run."""
        run = mock.Mock(return_value=self.probe(
            f"{qr.CLI_VERSION}\nNot logged in · Please run /login\n"))
        self.assertEqual(
            Path(qd.assert_cli_ready(self.env, run=run)), self.cli)

    def test_a_probe_that_cannot_run_refuses_as_missing(self):
        def exploding(env, *, run=None):
            raise qr.RunnerError(f"{qr.SPAWN_FAILED}: could not probe the CLI: "
                                 "OSError")

        with self.assertRaises(qd.DelegateError) as caught:
            qd.assert_cli_ready(self.env, resolve=exploding)
        self.assertIn(qd.CLI_MISSING, str(caught.exception))

    def test_refusal_never_carries_the_account_email(self):
        secret = "owner@example.invalid"

        def leaking(env, *, run=None):
            run(self.probe(f"email: {secret}\n"))
            raise qr.RunnerError(f"{qr.SPAWN_FAILED}: Qoder CLI not found")

        run = mock.Mock(side_effect=lambda *a, **k: self.probe(
            f"email: {secret}\n"))
        with self.assertRaises(qd.DelegateError) as caught:
            qd.assert_cli_ready(self.env, resolve=leaking, run=run)
        message = str(caught.exception)
        self.assertIn(qd.CLI_MISSING, message)
        self.assertNotIn(secret, message)
        self.assertNotIn("@", message)

    def test_env_defaults_to_the_parent_environment(self):
        seen = {}

        def capture(env, *, run=None):
            seen.update(env)
            return "C:/cli.exe"

        with mock.patch.dict(os.environ, {"USERPROFILE": str(self.home)}):
            self.assertEqual(qd.assert_cli_ready(resolve=capture), "C:/cli.exe")
        self.assertEqual(seen.get("USERPROFILE"), str(self.home))

    def test_the_empty_allowlist_is_not_a_usable_env_source(self):
        """The documented trap: ENV_ALLOWLIST holds empty values, so
        resolve_cli(ENV_ALLOWLIST) refuses on USERPROFILE. The delegate must
        hand the real (or scrubbed) parent environment instead."""
        with self.assertRaises(qr.RunnerError) as caught:
            qr.resolve_cli(dict(qr.ENV_ALLOWLIST))
        self.assertIn("USERPROFILE", str(caught.exception))

    def test_unauthenticated_constant_is_reserved_for_the_run_path(self):
        self.assertEqual(qd.CLI_UNAUTHENTICATED, "QODER_NOT_LOGGED_IN")
        self.assertEqual(qd.CLI_MISSING, "QODER_CLI_MISSING")
        self.assertEqual(qd.WORKSPACE_DIRTY, "QODER_WORKSPACE_DIRTY")


# ----------------------------------------------------------------------
# Refusal 4: the R5b concurrency slot (regression locks -- item 2 must not
# replace begin_task_delegation, and item 2's aggregate must not claim it)
# ----------------------------------------------------------------------
class ConcurrencyTests(WorkspaceFixture):
    def setUp(self):
        super().setUp()
        # Registered first so it runs last (addCleanup is LIFO): a failed
        # assertion mid-guard cannot leak an active claim into the next test.
        self.addCleanup(self._force_clear_guard)

    @staticmethod
    def _force_clear_guard():
        with qd._task_guard_lock:
            qd._task_delegation_active = False

    def test_second_concurrent_delegation_is_refused(self):
        release = qd.begin_task_delegation()
        self.addCleanup(release)
        with self.assertRaises(qd.DelegateError) as caught:
            qd.begin_task_delegation()
        self.assertIn("already active", str(caught.exception))

    def test_release_frees_the_slot_for_the_next_delegation(self):
        release = qd.begin_task_delegation()
        release()
        release()  # idempotent: releasing an already-free slot is a no-op
        second = qd.begin_task_delegation()
        self.addCleanup(second)
        self.assertTrue(qd._task_delegation_is_active())

    def test_stale_release_from_an_older_claim_cannot_free_a_newer_one(self):
        """I-1: the token guard at qoder_delegate.py:307-311.

        The trace has to be ``begin A -> release A -> begin B -> release A``, so
        the second ``release A`` runs while a *newer* token owns the slot. The
        old shape here released twice before any newer claim existed, which
        leaves the guard on its True branch and proves nothing about staleness.
        A stale release that cleared B would let two ``bypass_permissions``
        delegations overlap, which is the hazard R5b exists to prevent.
        """
        first = qd.begin_task_delegation()
        self.addCleanup(first)
        first()
        self.assertFalse(qd._task_delegation_is_active())

        second = qd.begin_task_delegation()
        self.addCleanup(second)
        self.assertTrue(qd._task_delegation_is_active())

        first()  # stale: its token predates the claim now holding the slot
        self.assertTrue(
            qd._task_delegation_is_active(),
            "a stale release cleared a delegation it does not own")

        second()
        self.assertFalse(qd._task_delegation_is_active())

    def test_preflight_delegation_does_not_claim_the_slot(self):
        """agent.py owns the claim. A claim here would make the caller's own
        begin_task_delegation() refuse its own delegation."""
        git = self.git()
        clean = mock.Mock(returncode=0, stdout="0\n", stderr="")
        with mock.patch.object(qd, "_git", git), \
                mock.patch.object(qd, "_git_result",
                                  mock.Mock(return_value=clean)), \
                mock.patch.object(qr, "resolve_cli", return_value="C:/cli.exe"):
            target = qd.preflight_delegation(self.repo, self.workspace)
        self.assertEqual(target.cli_path, "C:/cli.exe")
        self.assertFalse(qd._task_delegation_is_active())


class GitRefusalAttributionTests(WorkspaceFixture):
    """A failed git leg has to say which leg failed.

    Measured on the live workspace: a preflight leg returned non-zero with both
    streams empty, and the only text the model received was "git command failed".
    Six legs share that path, so the refusal could not be acted on. These cases
    pin the command name, the tree and the exit status into the message, which is
    the part that survives a silent git.
    """

    def test_a_silent_git_exit_still_names_the_leg(self):
        quiet = mock.Mock(returncode=128, stdout="", stderr="")
        with mock.patch.object(qd, "_git_result", mock.Mock(return_value=quiet)):
            with self.assertRaises(qd.DelegateError) as caught:
                qd._git(self.workspace, "rev-parse", "HEAD")
        message = str(caught.exception)
        self.assertIn("rev-parse HEAD", message)
        self.assertIn("AgentBot-qoder-workspace", message)
        self.assertIn("128", message)
        self.assertIn("no reason", message)

    def test_git_keeps_its_own_words_when_it_has_any(self):
        loud = mock.Mock(returncode=128, stdout="",
                         stderr="fatal: not a git repository\n")
        with mock.patch.object(qd, "_git_result", mock.Mock(return_value=loud)):
            with self.assertRaises(qd.DelegateError) as caught:
                qd._git(self.workspace, "branch", "--show-current")
        message = str(caught.exception)
        self.assertIn("branch --show-current", message)
        self.assertIn("not a git repository", message)

    def test_a_preflight_leg_carries_the_attribution_to_the_caller(self):
        """The refusal the model reads is the one built here, not a bare status."""
        quiet = mock.Mock(returncode=1, stdout="", stderr="")
        with mock.patch.object(qd, "_git_result", mock.Mock(return_value=quiet)):
            with self.assertRaises(qd.DelegateError) as caught:
                qd.preflight_workspace(self.repo, self.workspace)
        self.assertIn("rev-parse --show-toplevel", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
