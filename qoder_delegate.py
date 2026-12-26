"""The fixed Qoder worktree and the refusals that guard a headless delegation.

Slice 4 removed every keystroke and pixel from this path: the workspace is
verified, its base commit recorded, and the CLI proven present and logged in.
Completion is decided from a measured diff by qoder_runner, not from a screen.
"""

from __future__ import annotations

import dataclasses
import os
import subprocess
import threading
from pathlib import Path
from typing import Callable

WORKSPACE_NAME = "AgentBot-qoder-workspace"
WORKSPACE_BRANCH = "kestrel-qoder"

_task_guard_lock = threading.Lock()
_task_delegation_active = False
_task_guard_generation = 0


class DelegateError(Exception):
    """The request could not be sent safely."""


class _Aborted(Exception):
    pass


class _Cancelled(Exception):
    pass


def _check_abort(os_module, stop_event=None) -> None:
    """Refuse to proceed once the turn was stopped or the kill switch latched.

    Only the two stop flags are read here, so the check costs nothing and can
    sit between steps that have already begun: the workspace probe, the
    base-commit lookup, and the CLI readiness check that precedes the spawn.
    ``os_module`` may be ``None`` (no kill switch is then consulted), which is
    what every pre-existing caller passes.
    """
    if stop_event is not None and stop_event.is_set():
        raise _Cancelled()
    if os_module is not None and getattr(
            os_module, "kill_switch_active", lambda: False)():
        raise _Aborted()


# ----------------------------------------------------------------------
# Task Master delegation guard
# ----------------------------------------------------------------------
def begin_task_delegation() -> Callable[[], None]:
    """Claim the process-local Task Master delegation slot.

    Returns an idempotent release callable. The guard is token-based so a
    stale release from an older delegation cannot clear a newer one.
    """
    global _task_delegation_active, _task_guard_generation
    with _task_guard_lock:
        if _task_delegation_active:
            raise DelegateError("A Task Master Qoder delegation is already active")
        _task_delegation_active = True
        _task_guard_generation += 1
        token = _task_guard_generation

    def release():
        global _task_delegation_active
        with _task_guard_lock:
            if _task_guard_generation == token:
                _task_delegation_active = False

    return release


def _task_delegation_is_active() -> bool:
    with _task_guard_lock:
        return _task_delegation_active


# ----------------------------------------------------------------------
# Fixed workspace
# ----------------------------------------------------------------------
def default_workspace(repo_root) -> Path:
    return Path(repo_root).resolve().parent / WORKSPACE_NAME


def _git_result(repo_root, *args):
    try:
        return subprocess.run(
            ["git", *args], cwd=str(repo_root), text=True, capture_output=True,
            timeout=20, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DelegateError(f"Git command failed: {exc}") from exc


def _git(repo_root, *args) -> str:
    result = _git_result(repo_root, *args)
    if result.returncode != 0:
        # Measured: a preflight leg can come back non-zero with both streams
        # empty, and this refusal is the only thing the caller ever sees, so the
        # command, the tree and the status are the only facts that survive it.
        # Without them six different legs collapse into one unlocatable line.
        detail = (result.stderr or result.stdout or "git gave no reason").strip()
        raise DelegateError(
            f"git {' '.join(args)} in {Path(repo_root).name} "
            f"exited {result.returncode}: {detail}")
    return result.stdout.strip()


def _same_path(left, right) -> bool:
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(
        str(Path(right).resolve()))


def _git_path(base, value) -> Path:
    path = Path(value)
    return path if path.is_absolute() else Path(base) / path


# ----------------------------------------------------------------------
# R5 preflight refusals
# ----------------------------------------------------------------------
CLI_MISSING = "QODER_CLI_MISSING"
WORKSPACE_DIRTY = "QODER_WORKSPACE_DIRTY"
# Kept as a real constant, but Ruling W: nothing raises it before the spawn.
# ``qodercli status`` cannot prove authentication here (measured: rc 0 and no
# login marker in its six lines), so Task 6 maps the stream marker to it.
CLI_UNAUTHENTICATED = "QODER_NOT_LOGGED_IN"


@dataclasses.dataclass(frozen=True)
class DelegationTarget:
    """The three facts a delegation may act on, each proven before the spawn.

    ``base_commit`` is what ``qoder_runner.measure_effects`` diffs against and
    what the ledger records, so it must be captured *before* the child runs.
    """
    workspace: Path
    base_commit: str
    cli_path: str


def dirty_paths(workspace, *, git=None) -> list[str]:
    """The changed paths, so R5(a) can name them instead of only refusing.

    ``-uall`` is not optional here. ``git status --porcelain`` defaults to
    ``-unormal``, which collapses a wholly-untracked directory to its own name:
    measured in a fresh repo holding ``junk_dir/top.txt`` and
    ``junk_dir/sub/nested.txt``, the default lists ``?? junk_dir/``, while
    ``-uall`` lists ``?? junk_dir/sub/nested.txt`` and ``?? junk_dir/top.txt``.
    The refusal fires either way, so the gate never depended on this; the flag
    is what lets the message name the nested paths R5(a) asks it to name. The
    ``[:8]`` cap at the call site is what bounds the message, since ``-uall``
    can enumerate more lines. R-H is retired, so there is no ``pre`` snapshot
    and no extra parameter.
    """
    git = _git if git is None else git
    paths = []
    for line in git(workspace, "status", "--porcelain", "-uall").splitlines():
        entry = line[2:].strip() if len(line) > 2 else ""
        if " -> " in entry:
            entry = entry.split(" -> ", 1)[1]
        if entry:
            paths.append(entry)
    return paths


def workspace_base_commit(workspace, *, git=None) -> str:
    """The worktree HEAD a delegated run is pinned to and measured against.

    ``_git`` already strips, and ``task_ledger`` validates ``base_commit`` as an
    identifier, so the strip is repeated here to keep an injected ``git`` from
    carrying a newline into the ledger record.
    """
    git = _git if git is None else git
    return str(git(workspace, "rev-parse", "HEAD")).strip()


def assert_cli_ready(env=None, *, resolve=None, run=None) -> str:
    """R5(c): refuse when the pinned CLI is not there, before any child exists.

    Presence and version are the only deterministic facts. Ruling W keeps
    authentication out of this call: ``qodercli status`` measured here returns
    rc 0 and prints no login marker at all, so it cannot prove a login, and its
    output carries the account email, so nothing here reads or forwards it. The
    stream is the auth witness (``qoder_runner.interpret_stream`` matches the
    not-logged-in marker and reports ``NOT_AUTHENTICATED``); Task 6 maps that to
    ``CLI_UNAUTHENTICATED``. A false pre-run gate would block every delegation.

    ``env`` defaults to the real parent environment, never to
    ``qoder_runner.ENV_ALLOWLIST``: that mapping holds empty values, and
    ``resolve_cli`` then refuses with ``USERPROFILE is unset``. A supplied
    ``resolve`` should accept the ``run`` keyword so the version probe stays
    injectable; nothing in this function spawns a process of its own.
    """
    import qoder_runner as qr

    resolve = qr.resolve_cli if resolve is None else resolve
    source = dict(os.environ if env is None else env)
    try:
        return resolve(source) if run is None else resolve(source, run=run)
    except qr.RunnerError as exc:
        raise DelegateError(
            f"{CLI_MISSING}: {exc}; the pinned Qoder CLI is not resolvable "
            "here, so this refusal lands before anything is spawned. Install "
            "or update the CLI, then delegate again") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise DelegateError(
            f"{CLI_MISSING}: could not probe the CLI "
            f"({type(exc).__name__})") from exc


def preflight_workspace(repo_root, workspace=None, create=False, *,
                        os_module=None, stop_event=None) -> Path:
    """Verify the one fixed Qoder worktree, optionally creating it once.

    ``os_module`` and ``stop_event`` are optional; when supplied, every step is
    cancellable, so a Stop press or a latched kill switch after approval can
    prevent both ``git worktree add`` and the steady-state verification calls.
    """
    repo_root = Path(repo_root).resolve()
    workspace = Path(workspace or default_workspace(repo_root)).resolve()
    _check_abort(os_module, stop_event)
    if not workspace.exists():
        if not create:
            raise DelegateError(f"Qoder workspace does not exist: {workspace}")
        branch = _git_result(
            repo_root, "show-ref", "--verify", "--quiet",
            f"refs/heads/{WORKSPACE_BRANCH}")
        if branch.returncode == 0:
            _check_abort(os_module, stop_event)
            _git(repo_root, "worktree", "add", str(workspace), WORKSPACE_BRANCH)
        elif branch.returncode == 1:
            _check_abort(os_module, stop_event)
            _git(repo_root, "worktree", "add", "-b", WORKSPACE_BRANCH,
                 str(workspace), "HEAD")
        else:
            raise DelegateError((branch.stderr or "Could not inspect branch").strip())
    if not workspace.is_dir():
        raise DelegateError(f"Qoder workspace is not a directory: {workspace}")
    _check_abort(os_module, stop_event)
    root = _git(workspace, "rev-parse", "--show-toplevel")
    if not _same_path(root, workspace):
        raise DelegateError("Qoder workspace path is not the Git worktree root")
    _check_abort(os_module, stop_event)
    repo_common = _git_path(
        repo_root, _git(repo_root, "rev-parse", "--git-common-dir"))
    _check_abort(os_module, stop_event)
    workspace_common = _git_path(
        workspace, _git(workspace, "rev-parse", "--git-common-dir"))
    if not _same_path(repo_common, workspace_common):
        raise DelegateError("Qoder workspace belongs to another Git repository")
    _check_abort(os_module, stop_event)
    branch = _git(workspace, "branch", "--show-current")
    if branch != WORKSPACE_BRANCH:
        raise DelegateError(
            f"Qoder workspace branch must be {WORKSPACE_BRANCH}; "
            f"found {branch or 'detached HEAD'}")
    _check_abort(os_module, stop_event)
    status = _git(workspace, "status", "--porcelain", "-uall")
    if status:
        listed = ", ".join(dirty_paths(workspace, git=lambda *a, **k: status)
                           [:8]) or "unlisted changes"
        raise DelegateError(
            f"{WORKSPACE_DIRTY}: {listed}; clean or preserve them manually "
            "before delegating")
    _check_abort(os_module, stop_event)
    behind = _git_result(workspace, "rev-list", "--count", "HEAD..main")
    if behind.returncode != 0:
        raise DelegateError((behind.stderr or "Could not compare main").strip())
    if int(behind.stdout.strip() or "0") > 0:
        raise DelegateError(
            "Qoder workspace is behind main; update it manually before delegating")
    return workspace


def preflight_delegation(repo_root, workspace=None, *, create=False, env=None,
                         os_module=None, stop_event=None) -> DelegationTarget:
    """One call for everything R5 refuses: workspace, base commit, CLI.

    Every refusal here lands before a child process exists, which is the only
    point at which a veto still means anything: the delegated run is spawned
    with ``bypass_permissions``, so the approval popup cannot take anything back
    afterwards. The workspace legs are checked first for the same reason — a
    dirty or stale worktree must not be probed past, and an absent CLI must not
    be reported as if the workspace were the problem.
    """
    target_workspace = preflight_workspace(
        repo_root, workspace, create=create, os_module=os_module,
        stop_event=stop_event)
    _check_abort(os_module, stop_event)
    base_commit = workspace_base_commit(target_workspace)
    # The lookup above shells out to git for up to 20 s, so a Stop pressed while
    # it runs is only visible once it returns. Without this check the press would
    # walk straight into the spawn-capable CLI leg.
    _check_abort(os_module, stop_event)
    cli_path = assert_cli_ready(env)
    return DelegationTarget(workspace=target_workspace,
                            base_commit=base_commit, cli_path=cli_path)
