"""Send a build request to the Qoder IDE through clipboard and keyboard.

Qoder's documented Windows shortcut for Open/Close Chat is Ctrl+L. The tool
uses pyperclip for the prompt, pygetwindow to find a verified Qoder window,
and pyautogui to open chat, paste, and submit. It returns immediately after
submission; waiting and verification belong to the ReAct loop.

The module also owns the single fixed Task Master workspace
(``AgentBot-qoder-workspace`` on branch ``kestrel-qoder``), the process-local
delegation guard that keeps one Task Master delegation active at a time, and
the guarded submission path that refuses to type into any unverified window.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Sequence

# Qoder docs: Open/Close Chat is Ctrl+L on Windows. The Qoder window is
# verified as foreground before each key, but the chat input's own focus
# cannot be confirmed without vision; the loop's screenshot step catches it.
CHAT_SHORTCUT = ("ctrl", "l")
DEFAULT_GOAL = "Server running or Build successful"
MAX_PROMPT_CHARS = 4_000
MAX_GOAL_CHARS = 500
FOCUS_ATTEMPTS = 3
FOCUS_SETTLE_SECONDS = 0.3
SHORTCUT_SETTLE_SECONDS = 0.4
PASTE_SETTLE_SECONDS = 0.3
SUBMIT_SETTLE_SECONDS = 0.4
SUCCESS_MESSAGE = "Prompt sent to Qoder IDE. Waiting for completion."

WORKSPACE_NAME = "AgentBot-qoder-workspace"
WORKSPACE_BRANCH = "kestrel-qoder"
QODER_WINDOW_WAIT_SECONDS = 10
TASK_MAX_PROMPT_CHARS = 6_000
TASK_MAX_GOAL_CHARS = 4_000

_delegate_lock = threading.Lock()
_task_guard_lock = threading.Lock()
_task_delegation_active = False
_task_guard_generation = 0


class DelegateError(Exception):
    """The request could not be sent safely."""


class _Aborted(Exception):
    pass


class _FocusLost(Exception):
    pass


class _Cancelled(Exception):
    pass


@dataclasses.dataclass(frozen=True)
class QoderWindow:
    hwnd: int
    title: str
    process: str
    left: int
    top: int
    width: int
    height: int
    native: object = None


def _validate(prompt, goal) -> tuple[str, str]:
    if not isinstance(prompt, str):
        raise DelegateError("prompt must be a string.")
    text = prompt.strip()
    if not text:
        raise DelegateError("delegate_to_qoder needs a prompt.")
    if len(text) > MAX_PROMPT_CHARS:
        raise DelegateError(
            f"prompt is too long ({len(text)} chars; max {MAX_PROMPT_CHARS}).")
    if "\x00" in text:
        raise DelegateError("prompt contains a NUL character.")
    if goal is None:
        goal = DEFAULT_GOAL
    if not isinstance(goal, str):
        raise DelegateError("goal must be a string.")
    goal = goal.strip() or DEFAULT_GOAL
    if len(goal) > MAX_GOAL_CHARS:
        raise DelegateError(
            f"goal is too long ({len(goal)} chars; max {MAX_GOAL_CHARS}).")
    return text, goal


# ----------------------------------------------------------------------
# Window discovery
# ----------------------------------------------------------------------
def _load_pygetwindow():
    try:
        import pygetwindow as gw
        return gw
    except Exception:
        return None


def _window_pid(hwnd: int) -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes

        user32 = ctypes.windll.user32
        try:
            user32.GetWindowThreadProcessId.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        except Exception:
            pass
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(
            ctypes.c_void_p(int(hwnd)), ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _process_name(pid: int) -> str:
    try:
        import psutil
        return str(psutil.Process(int(pid)).name() or "")
    except Exception:
        return ""


def find_qoder_windows() -> list[QoderWindow]:
    """Return verified Qoder windows, preferring an explicit Qoder IDE install.

    A title alone is not enough: the owning process must also be Qoder. This
    prevents pasting a prompt into a browser tab or document named "Qoder".
    """
    gw = _load_pygetwindow()
    if gw is None:
        return []
    try:
        candidates = gw.getAllWindows()
    except Exception:
        return []

    verified: list[QoderWindow] = []
    for native in candidates:
        try:
            title = str(getattr(native, "title", "") or "").strip()
            hwnd = int(getattr(native, "_hWnd", 0) or 0)
        except Exception:
            continue
        if not hwnd or "qoder" not in title.lower():
            continue
        pid = _window_pid(hwnd)
        if not pid or pid == os.getpid():
            continue
        process = _process_name(pid)
        if "qoder" not in process.lower():
            continue
        try:
            left = int(getattr(native, "left", 0) or 0)
            top = int(getattr(native, "top", 0) or 0)
            width = int(getattr(native, "width", 0) or 0)
            height = int(getattr(native, "height", 0) or 0)
        except Exception:
            continue
        if width <= 0 or height <= 0:
            continue
        verified.append(QoderWindow(
            hwnd=hwnd,
            title=title,
            process=process,
            left=left,
            top=top,
            width=width,
            height=height,
            native=native,
        ))

    def rank(window: QoderWindow) -> tuple:
        explicit_ide = (
            "qoder ide" in window.process.lower()
            or "qoder ide" in window.title.lower()
        )
        return (
            explicit_ide,
            window.width * window.height,
            window.title.lower() == "qoder",
        )

    verified.sort(key=rank, reverse=True)
    return verified


# ----------------------------------------------------------------------
# Focus and input
# ----------------------------------------------------------------------
def _activate_native(window: QoderWindow) -> None:
    native = window.native
    if native is None:
        return
    try:
        if getattr(native, "isMinimized", False):
            native.restore()
    except Exception:
        pass
    try:
        native.activate()
    except Exception:
        pass


def _focus_window(
    window: QoderWindow,
    os_module,
    sleep: Callable[[float], None],
    attempts: int = FOCUS_ATTEMPTS,
) -> bool:
    for _ in range(attempts):
        _activate_native(window)
        try:
            os_module.activate_window(window.hwnd)
        except Exception:
            pass
        sleep(FOCUS_SETTLE_SECONDS)
        try:
            if os_module.foreground_window() == window.hwnd:
                return True
        except Exception:
            continue
    return False


def _check_abort(os_module, stop_event=None) -> None:
    """Refuse to proceed once the turn was stopped or the kill switch latched.

    Unlike :func:`_check` this needs no window, so it guards the steps that run
    before any window exists: workspace creation and the Qoder IDE launch.
    ``os_module`` may be ``None`` (no kill switch is then consulted), which is
    what every pre-existing caller passes.
    """
    if stop_event is not None and stop_event.is_set():
        raise _Cancelled()
    if os_module is not None and getattr(
            os_module, "kill_switch_active", lambda: False)():
        raise _Aborted()


def _check_abort_after_launch(os_module, stop_event=None) -> None:
    """Abort check for a point where Qoder IDE may already have been spawned.

    The raised exception is tagged so the caller can tell the user that a Qoder
    window may exist even though Kestrel stopped.
    """
    try:
        _check_abort(os_module, stop_event)
    except (_Cancelled, _Aborted) as exc:
        exc.window_may_exist = True
        raise


def _check(os_module, window: QoderWindow, stop_event=None) -> None:
    _check_abort(os_module, stop_event)
    if os_module.foreground_window() != window.hwnd:
        raise _FocusLost()


def _resolve_clipboard(clipboard):
    if clipboard is None:
        import pyperclip as clipboard
    return clipboard


def _resolve_keyboard(keyboard):
    if keyboard is None:
        import pyautogui as keyboard
    return keyboard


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
        detail = (result.stderr or result.stdout or "git command failed").strip()
        raise DelegateError(detail)
    return result.stdout.strip()


def _same_path(left, right) -> bool:
    return os.path.normcase(str(Path(left).resolve())) == os.path.normcase(
        str(Path(right).resolve()))


def _git_path(base, value) -> Path:
    path = Path(value)
    return path if path.is_absolute() else Path(base) / path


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
    status = _git(workspace, "status", "--porcelain")
    if status:
        raise DelegateError(
            "Qoder workspace is dirty; clean or preserve its changes manually "
            "before delegating")
    _check_abort(os_module, stop_event)
    behind = _git_result(workspace, "rev-list", "--count", "HEAD..main")
    if behind.returncode != 0:
        raise DelegateError((behind.stderr or "Could not compare main").strip())
    if int(behind.stdout.strip() or "0") > 0:
        raise DelegateError(
            "Qoder workspace is behind main; update it manually before delegating")
    return workspace


# ----------------------------------------------------------------------
# Qoder IDE executable and workspace window
# ----------------------------------------------------------------------
def resolve_qoder_executable(env=None, which=None) -> str:
    """Return a Qoder IDE executable that supports ``--new-window <path>``.

    The help check keeps an unrelated ``qoder`` product from being launched
    as if it were the IDE.
    """
    env = os.environ if env is None else env
    which = shutil.which if which is None else which
    candidates = []
    configured = str(env.get("QODER_IDE_PATH") or "").strip()
    if configured:
        candidates.append(configured)
    local_app = env.get("LOCALAPPDATA")
    if local_app:
        base = Path(local_app) / "Programs" / "Qoder IDE" / "bin"
        # Some installs ship only the VS Code launcher as the --new-window
        # capable binary; the qoder-named shim there belongs to Qoder CLI.
        candidates.extend(str(base / name) for name in
                          ("qoder.exe", "qoder.cmd", "code.cmd", "qoder"))
    found = which("qoder")
    if found:
        candidates.append(found)
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            result = subprocess.run(
                [candidate, "--help"], text=True, capture_output=True,
                timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            continue
        help_text = (result.stdout or "") + (result.stderr or "")
        if result.returncode == 0 and "--new-window" in help_text:
            return str(candidate)
    raise DelegateError(
        "Qoder IDE not found; set QODER_IDE_PATH to a verified qoder executable")


def find_workspace_window(workspace, find_windows=None) -> QoderWindow:
    find_windows = find_windows or find_qoder_windows
    folder = Path(workspace).name.casefold()
    for window in find_windows():
        if folder in window.title.casefold():
            return window
    raise DelegateError("No verified Qoder IDE workspace window was found")


def open_workspace_window(workspace, *, env=None, find_windows=None,
                          launch=None, sleep=time.sleep,
                          monotonic=time.monotonic, os_module=None,
                          stop_event=None) -> QoderWindow:
    """Focus the verified workspace window, launching Qoder IDE if needed.

    With ``os_module``/``stop_event`` the launch is cancellable: the abort is
    re-checked before the executable probe (which can spend ten seconds per
    candidate), again immediately before the IDE process is spawned, and on
    every poll iteration. An abort raised after the spawn carries
    ``window_may_exist`` so the caller can warn about a window that is already
    open.
    """
    workspace = Path(workspace).resolve()
    find_windows = find_windows or find_qoder_windows
    _check_abort(os_module, stop_event)
    try:
        return find_workspace_window(workspace, find_windows)
    except DelegateError:
        pass
    _check_abort(os_module, stop_event)
    executable = resolve_qoder_executable(env=env)
    if launch is None:
        def launch(path):
            return subprocess.Popen(
                [executable, "--new-window", str(path)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    _check_abort(os_module, stop_event)
    try:
        launch(workspace)
    except Exception as exc:
        raise DelegateError(f"Could not launch Qoder IDE: {exc}") from exc
    deadline = monotonic() + QODER_WINDOW_WAIT_SECONDS
    while monotonic() < deadline:
        _check_abort_after_launch(os_module, stop_event)
        try:
            return find_workspace_window(workspace, find_windows)
        except DelegateError:
            sleep(0.25)
    raise DelegateError(
        "Qoder IDE did not open a verified workspace window within 10 seconds")


# ----------------------------------------------------------------------
# Submission
# ----------------------------------------------------------------------
def _submit_to_window(prompt, goal, window, *, os_module, clipboard,
                      keyboard, sleep, stop_event=None) -> str:
    previous = None
    copied = False
    try:
        if stop_event is not None and stop_event.is_set():
            return "ABORTED: stop was requested before Qoder prompt submission."
        if not _focus_window(window, os_module, sleep):
            return ("ERROR: could not bring Qoder IDE to the foreground; "
                    "refusing to type into another window.")
        try:
            previous = clipboard.paste()
        except Exception:
            previous = None
        try:
            clipboard.copy(prompt)
            copied = True
        except Exception as exc:
            return f"ERROR: could not copy the prompt to the clipboard: {exc}"

        try:
            _check(os_module, window, stop_event)
            keyboard.hotkey(*CHAT_SHORTCUT)
            sleep(SHORTCUT_SETTLE_SECONDS)

            _check(os_module, window, stop_event)
            keyboard.hotkey("ctrl", "v")
            sleep(PASTE_SETTLE_SECONDS)

            _check(os_module, window, stop_event)
            keyboard.press("enter")
            sleep(SUBMIT_SETTLE_SECONDS)
        except _Cancelled:
            return "ABORTED: stop was requested before Qoder prompt submission."
        except _Aborted:
            return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."
        except _FocusLost:
            return ("ERROR: Qoder IDE lost the foreground before the prompt "
                    "was submitted; the prompt may be in the chat but was not "
                    "sent.")
        except Exception as exc:
            if type(exc).__name__ == "FailSafeException":
                return ("ABORTED: mouse moved to a screen corner "
                        "(PyAutoGUI failsafe).")
            return f"ERROR: keyboard input failed: {exc}"
        return SUCCESS_MESSAGE
    finally:
        if copied and previous is not None:
            try:
                clipboard.copy(previous)
            except Exception:
                pass


def _validate_task_prompt(prompt, goal) -> tuple[str, str]:
    if not isinstance(prompt, str) or not prompt.strip():
        raise DelegateError("delegate_task prompt must be non-empty text")
    if len(prompt) > TASK_MAX_PROMPT_CHARS or "\x00" in prompt:
        raise DelegateError("delegate_task prompt is too long or contains NUL")
    if not isinstance(goal, str) or not goal.strip():
        raise DelegateError("delegate_task goal must be non-empty text")
    if len(goal) > TASK_MAX_GOAL_CHARS or "\x00" in goal:
        raise DelegateError("delegate_task goal is too long or contains NUL")
    return prompt.strip(), goal.strip()


def submit_task_prompt(prompt, goal, window, *, os_module=None,
                       clipboard=None, keyboard=None, sleep=time.sleep,
                       stop_event=None) -> str:
    """Submit one Task Master prompt using the larger task prompt limits."""
    try:
        prompt, goal = _validate_task_prompt(prompt, goal)
    except DelegateError as exc:
        return f"ERROR: {exc}"
    if not _delegate_lock.acquire(blocking=False):
        return "ERROR: another Qoder delegation is already running."
    try:
        try:
            os_module = os_module or __import__("os_control")
            clipboard = _resolve_clipboard(clipboard)
            keyboard = _resolve_keyboard(keyboard)
            os_module.ensure_kill_switch()
        except Exception as exc:
            return f"ERROR: Qoder delegation dependencies unavailable: {exc}"
        if getattr(os_module, "kill_switch_active", lambda: False)():
            return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."
        return _submit_to_window(
            prompt, goal, window, os_module=os_module, clipboard=clipboard,
            keyboard=keyboard, sleep=sleep, stop_event=stop_event)
    finally:
        _delegate_lock.release()


# ----------------------------------------------------------------------
# Temporary workspace-window capture
# ----------------------------------------------------------------------
def capture_workspace_window(workspace, *, find_windows=None,
                             os_module=None) -> str:
    """Capture only the verified Qoder window and return a temporary PNG.

    ``os_module`` bounds what the crop can contain, using the primitives
    ``os_control`` already provides: Kestrel is hidden for the duration of the
    grab the same way ``os_control.screenshot_background`` hides it, and a hide
    that *fails* skips the observation instead of shipping a crop that may still
    show Kestrel's own chat to a paid vision endpoint.

    Focus is deliberately not required. The normal operating case is Qoder
    working in the background while the user talks to Kestrel, so a foreground
    gate here would refuse every poll; the foreground check that protects
    keystroke injection lives in :func:`_check`, not on a screen crop. The
    hide/restore step is skipped only when the module supplies no visibility
    handlers, which is what ``os_module=None`` and every pre-existing caller do.
    """
    window = find_workspace_window(workspace, find_windows)
    try:
        import mss
        import mss.tools  # noqa: F401  (the submodule is not always preloaded)
    except Exception as exc:
        raise DelegateError(f"Screen capture unavailable: {exc}") from exc
    hide = show = None
    handlers = getattr(os_module, "_visibility_handlers", None)
    if callable(handlers):
        try:
            hide, show = handlers()
        except Exception:
            hide = show = None
    fd, path = tempfile.mkstemp(prefix="kestrel-qoder-", suffix=".png")
    os.close(fd)
    hide_attempted = False
    try:
        if hide is not None:
            hide_attempted = True
            try:
                hide()
            except Exception as exc:
                raise DelegateError(
                    "Kestrel could not be hidden for the Qoder capture; "
                    "skipping this observation") from exc
        with mss.mss() as capture:
            shot = capture.grab({
                "left": int(window.left), "top": int(window.top),
                "width": int(window.width), "height": int(window.height),
            })
            Path(path).write_bytes(mss.tools.to_png(shot.rgb, shot.size))
    except Exception:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        raise
    finally:
        if hide_attempted and show is not None:
            try:
                show()
            except Exception:
                pass
    return path


# ----------------------------------------------------------------------
# Public tool
# ----------------------------------------------------------------------
def delegate_to_qoder(
    prompt: str,
    goal: str = DEFAULT_GOAL,
    *,
    os_module=None,
    find_windows: Optional[Callable[[], Sequence[QoderWindow]]] = None,
    clipboard=None,
    keyboard=None,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Copy a prompt into Qoder's chat and submit it; return immediately."""
    try:
        prompt, goal = _validate(prompt, goal)
    except DelegateError as exc:
        return f"ERROR: {exc}"

    if _task_delegation_is_active():
        return "ERROR: a Task Master Qoder delegation is active; wait for it to finish."

    if not _delegate_lock.acquire(blocking=False):
        return "ERROR: another Qoder delegation is already running."
    try:
        try:
            if os_module is None:
                import os_control as os_module
            if find_windows is None:
                find_windows = find_qoder_windows
            clipboard = _resolve_clipboard(clipboard)
            keyboard = _resolve_keyboard(keyboard)
        except Exception as exc:
            return f"ERROR: Qoder delegation dependencies unavailable: {exc}"

        try:
            os_module.ensure_kill_switch()
        except Exception:
            pass
        if getattr(os_module, "kill_switch_active", lambda: False)():
            return "ABORTED: kill switch is latched (Ctrl+Alt+Shift+Esc)."

        try:
            windows = list(find_windows())
        except Exception as exc:
            return f"ERROR: could not inspect windows: {exc}"
        if not windows:
            return ("ERROR: no verified Qoder IDE window found. Open Qoder IDE "
                    "and try again; its title and process must contain "
                    "'Qoder'.")

        return _submit_to_window(
            prompt, goal, windows[0], os_module=os_module, clipboard=clipboard,
            keyboard=keyboard, sleep=sleep)
    finally:
        _delegate_lock.release()
