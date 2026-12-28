"""Headless Qoder CLI delegation: a pure stream parser and a run supervisor.

Two separated halves on purpose. interpret_stream() is pure: JSONL in,
facts out, no process, no clock, no filesystem. run_task() owns the
subprocess, the scrubbed environment, the kill-on-close Job Object, the
deadline and the raw capture, then hands the lines to the parser. Nothing
here derives a completion verdict from a payload: run_task() measures the
effects on disk with measure_effects(), runs the human-approved verify
command with run_verify(), and decides the status with decide_status() --
R1's matrix, where the payload's subtype and the process exit code are
metadata that never select a status. A status of "completed" is a claim about
the diff and the verify, and about nothing else.
interpret_stream() does name one reason -- not authenticated -- because an
exit-0 stream of one human line is otherwise indistinguishable from an
empty stream, which would read as quiet success.
"""
from __future__ import annotations

import ctypes
import dataclasses
import json
import os
import subprocess
import threading
import time
from typing import Iterable, Optional, Tuple

# Measured: an unauthenticated `qodercli -p` prints this human line on stdout
# and exits 0 (§15.2 Trap 2). It is a reason, never a status.
NOT_AUTHENTICATED = "not authenticated"
_NOT_LOGGED_IN_MARKER = "not logged in"

# The other reason run_task can supply from its own observation: the parse
# input was capped. A reason, never a status (R1), and never silent -- the
# raw capture still holds every line this run printed.
STREAM_TRUNCATED = "stream truncated"

# task_ledger.finish_delegation raises instead of truncating, so a field over
# MAX_OBSERVATION_CHARS loses the whole run record. Bound it at the boundary
# where the CLI's text becomes ours, and leave the cut visible.
MAX_STREAM_TEXT_CHARS = 500       # ledger observation ceiling
MAX_EVENT_FIELD_CHARS = 200       # one string inside a retained event
MAX_EVENT_KEYS = 24               # measured result records are ~15 keys
MAX_EVENT_ITEMS = 8
MAX_EVENT_DEPTH = 2
# Widths alone do not bound a stream: measured here, 50k stdout lines retained
# 22.4 MB of text plus a 12 MB events tuple. Nothing observed on this machine
# is remotely that long -- the spike's session store ran 49 lines and its CLI
# log segment 72,595 bytes, and the recorded fixture is 9 -- so a few thousand
# lines is already two orders of magnitude of headroom over a real run.
MAX_STREAM_LINES = 4000
_ELLIPSIS = "..."


@dataclasses.dataclass(frozen=True)
class RunOutcome:
    # stream facts, from interpret_stream()
    subtype: Optional[str] = None
    is_error: Optional[bool] = None
    num_turns: Optional[int] = None
    duration_ms: Optional[int] = None
    session_id: Optional[str] = None
    result_text: str = ""
    permission_denials: Tuple[object, ...] = ()
    tool_uses: Tuple[str, ...] = ()
    events: Tuple[dict, ...] = ()
    # effect facts: Task 4's, unset here. None means not measured yet, which
    # is a different fact from a measured-empty diff (R1 turns an empty diff
    # into "no effect"), so no falsy default may stand in for either.
    changed_files: Optional[Tuple[str, ...]] = None
    diff_stat: Optional[str] = None
    verify_exit: Optional[int] = None
    exit_code: Optional[int] = None
    status: Optional[str] = None
    # stream fact appended last so every field above keeps its position; a
    # reason only, never a member of the status vocabulary (R1).
    failure_reason: Optional[str] = None


def _as_text(raw: object) -> str:
    """A stdout line as text, whatever mode the pipe was opened in.

    str(raw) on bytes yields b'{"type"...}', which parses as nothing and looks
    like a clean run with no events -- the state this parser exists to tell
    apart from a real one.
    """
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw).decode("utf-8", "replace")
    if isinstance(raw, str):
        return raw
    return str(raw)


def _as_bytes(raw: object) -> bytes:
    """The same line as it arrived, for the byte-faithful raw capture."""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw)
    return _as_text(raw).encode("utf-8", "replace")


def _clip(text: str, limit: int) -> str:
    """Cut to limit characters with a visible marker, never silently."""
    if len(text) <= limit:
        return text
    if limit <= len(_ELLIPSIS):
        return text[:limit]
    return text[:limit - len(_ELLIPSIS)] + _ELLIPSIS


def _bounded(value: object, depth: int = 0) -> object:
    """Keep an event payload small: paths and tool inputs arrive unbounded."""
    if isinstance(value, str):
        return _clip(value, MAX_EVENT_FIELD_CHARS)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= MAX_EVENT_DEPTH:
        return f"<{type(value).__name__}>"
    if isinstance(value, dict):
        return {_clip(str(key), MAX_EVENT_FIELD_CHARS):
                _bounded(value[key], depth + 1)
                for key in list(value)[:MAX_EVENT_KEYS]}
    if isinstance(value, (list, tuple)):
        return [_bounded(item, depth + 1)
                for item in list(value)[:MAX_EVENT_ITEMS]]
    return f"<{type(value).__name__}>"


def _clean_id(value: object) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        return _clip(value.strip(), MAX_EVENT_FIELD_CHARS)
    return None


def _assistant_tool_names(payload: dict) -> Tuple[str, ...]:
    message = payload.get("message")
    if not isinstance(message, dict):
        return ()
    content = message.get("content")
    if not isinstance(content, list):
        return ()
    names = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_use":
            name = block.get("name")
            if isinstance(name, str) and name:
                names.append(name)
    return tuple(names)


def interpret_stream(lines: Iterable[object]) -> RunOutcome:
    """Extract the CLI's own facts from JSONL stdout. Never judges anything.

    Lines arrive as str or bytes; both are decoded the same way the raw
    capture writes them. The event dicts are retained bounded, and note that
    frozen=True on RunOutcome does not freeze the dicts held inside tuples.
    """
    events = []
    tool_uses = []
    result: Optional[dict] = None
    session_id: Optional[str] = None
    unauthenticated = False
    for raw in lines or ():
        text = _as_text(raw).strip()
        if not text:
            continue
        payload: object
        try:
            payload = json.loads(text)
        except ValueError:          # JSONDecodeError subclasses ValueError
            payload = None
        if not isinstance(payload, dict):
            if _NOT_LOGGED_IN_MARKER in text.lower():
                unauthenticated = True
            events.append({})
            continue
        events.append(_bounded(payload))
        if payload.get("type") == "assistant":
            tool_uses.extend(_assistant_tool_names(payload))
        if payload.get("type") == "result":
            result = payload
            # sticky: a later blank must not discard an id we already read
            session_id = _clean_id(payload.get("session_id")) or session_id
    if result is None:
        return RunOutcome(events=tuple(events),
                          tool_uses=tuple(tool_uses),
                          failure_reason=(NOT_AUTHENTICATED
                                          if unauthenticated else None))
    denials = result.get("permission_denials")
    subtype = result.get("subtype")
    result_text = result.get("result")
    return RunOutcome(
        subtype=_clip(subtype, MAX_EVENT_FIELD_CHARS)
        if isinstance(subtype, str) else None,
        is_error=result.get("is_error")
        if isinstance(result.get("is_error"), bool) else None,
        num_turns=result.get("num_turns")
        if type(result.get("num_turns")) is int else None,
        duration_ms=result.get("duration_ms")
        if type(result.get("duration_ms")) is int else None,
        session_id=session_id,
        result_text=_clip(result_text, MAX_STREAM_TEXT_CHARS)
        if isinstance(result_text, str) else "",
        permission_denials=tuple(_bounded(denial) for denial in denials)
        if isinstance(denials, list) else (),
        tool_uses=tuple(tool_uses),
        events=tuple(events),
    )


# --------------------------------------------------------------------------
# The process boundary: nothing above this line touches the machine.
# --------------------------------------------------------------------------

RUN_TIMEOUT_SECONDS = 1800          # R1/R7: the 30-minute ceiling
KILL_POLL_SECONDS = 1.0             # R7: was bounded by the 30s screenshot
REAP_GRACE_SECONDS = 30             # a child that printed its last line
VERIFY_TIMEOUT_SECONDS = 600        # spec OQ4: provisional, the plan's value
CLI_VERSION = "1.1.103"             # measured on this box
SPAWN_FAILED = "QODER_SPAWN_FAILED"
DIFF_FAILED = "QODER_DIFF_FAILED"   # the effect probe could not answer
QODER_CONFIG_DIR_ENV = "QODER_CONFIG_DIR"
CLI_RELATIVE_PATH = os.path.join(".qoder", "bin", "qodercli", "qodercli.exe")

# Measured: a child inheriting QODER_AGENT_SDK_*, QODER_SDK_AUTH_PAYLOAD_FILE
# or QODER_SESSION_TYPE dies with sdk_worker_removed at exit 42. These are the
# 19 names that preserved a browser login, as a mapping so callers can copy it
# with dict(), test it with `in`, and read it with set().
# The VALUES here are empty placeholders that only carry the key set: a child
# given dict(ENV_ALLOWLIST) would get PATH="" and SYSTEMROOT="". Pass the real
# parent environment to scrub_env(); run_task() defaults to os.environ.
ENV_ALLOWLIST_KEYS = (
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "PATH", "TEMP", "TMP",
    "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "ProgramData",
    "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "SYSTEMDRIVE",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
)
ENV_ALLOWLIST = dict.fromkeys(ENV_ALLOWLIST_KEYS, "")

JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


class RunnerError(Exception):
    """The CLI could not be launched, verified, or its output stored."""


class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32)]


class _ExtendedLimits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION as measured here: 144 bytes with
    LimitFlags at offset 16. The naive 48-byte basic struct was rejected by
    SetInformationJobObject with error 87."""
    _fields_ = [("BasicLimitInformation", _BasicLimits),
                ("IoInfo", ctypes.c_byte * 48),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _kernel32():
    """A prototyped kernel32, or None where Job Objects do not exist."""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_errno=True,
                                 use_last_error=True)
    except Exception:
        return None
    try:                        # HANDLE is 64-bit wide, so declare everything
        handle = wintypes.HANDLE
        kernel32.CreateJobObjectW.restype = handle
        kernel32.CreateJobObjectW.argtypes = [
            wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.SetInformationJobObject.argtypes = [
            handle, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [handle, handle]
        kernel32.OpenProcess.restype = handle
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.GetExitCodeProcess.argtypes = [
            handle, ctypes.POINTER(wintypes.DWORD)]
        kernel32.CloseHandle.argtypes = [handle]
    except Exception:
        pass
    return kernel32


def create_kill_job(kernel32=None):
    """(handle, usable). Closing the handle kills every process in the job,
    including grandchildren started after assignment."""
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if not kernel32:
        return None, False
    handle = kernel32.CreateJobObjectW(None, None)
    if not handle:
        return None, False
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = (
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
    if not kernel32.SetInformationJobObject(
            handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits), ctypes.sizeof(limits)):
        kernel32.CloseHandle(handle)
        return None, False
    return handle, True


def assign_process_to_job(job, process_handle, kernel32=None):
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if not job or not process_handle or kernel32 is None:
        return False
    try:
        return bool(kernel32.AssignProcessToJobObject(job, process_handle))
    except Exception:
        return False


def close_job(job, kernel32=None):
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if not job or kernel32 is None:
        return
    try:
        kernel32.CloseHandle(job)
    except Exception:
        pass


def process_is_alive(pid, kernel32=None):
    """Whether the pid names a live process; unknown counts as dead."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    kernel32 = _kernel32() if kernel32 is None else kernel32
    if kernel32 is None:
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,
                                      False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
    except Exception:
        return False
    return bool(ok) and code.value == STILL_ACTIVE


def taskkill_tree(pid, *, run=None):
    """Fallback, used only when the job could not be built or assigned."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if run is None:
        def run(argv, **kwargs):
            return subprocess.run(argv, capture_output=True, timeout=30,
                                  check=False)
    try:
        return run(["taskkill", "/PID", str(pid), "/T", "/F"]).returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        return False


def scrub_env(env, *, home=None):
    """Keep only the allowlist that measuredly preserves the login.

    Values are copied and never logged. QODER_CONFIG_DIR is derived from home,
    so a poisoned parent value for it cannot survive the scrub.
    """
    source = dict(env or {})
    out = {key: source[key] for key in ENV_ALLOWLIST_KEYS if key in source}
    root = home if home is not None else (
        source.get("USERPROFILE") or source.get("HOME") or "")
    if root:
        out[QODER_CONFIG_DIR_ENV] = os.path.join(str(root), ".qoder")
    return out


def resolve_cli(env, *, is_file=None, run=None):
    """Return the verified CLI path; never trust `qoder` on PATH."""
    source = dict(env or {})
    root = source.get("USERPROFILE") or source.get("HOME") or ""
    if not root:
        raise RunnerError(f"{SPAWN_FAILED}: USERPROFILE is unset")
    path = os.path.join(str(root), CLI_RELATIVE_PATH)
    is_file = os.path.isfile if is_file is None else is_file
    if not is_file(path):
        raise RunnerError(f"{SPAWN_FAILED}: Qoder CLI not found at {path}")
    if run is None:
        def run(argv, **kwargs):
            return subprocess.run(argv, text=True, capture_output=True,
                                  timeout=30, check=False)
    try:
        probe = run([path, "--version"])
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerError(
            f"{SPAWN_FAILED}: could not probe the CLI: "
            f"{type(exc).__name__}") from exc
    text = (f"{getattr(probe, 'stdout', '') or ''}"
            f"{getattr(probe, 'stderr', '') or ''}")
    if getattr(probe, "returncode", 1) != 0 or CLI_VERSION not in text:
        raise RunnerError(
            f"{SPAWN_FAILED}: expected qodercli {CLI_VERSION}, got "
            f"{_clip(text.strip(), 80)!r}")
    return path


def build_argv(task, workspace, cli, model=""):
    """R-I, measured here: snake_case mode literal, -w is --cwd, and this CLI
    version has no --max-turns, so the wall-clock deadline is the only bound.

    --strict-mcp-config keeps the delegated run off this machine's MCP
    servers. --dangerously-skip-permissions and --disallowed-tools are
    deliberately absent (R2, R-I).

    A blank model passes no -m at all, which leaves the tier with the CLI. That
    default measured `model auto` in the stream of a run that spent credits, so
    a delegation aimed at a cheaper tier has to say so on the command line.
    """
    argv = [str(cli), "-p", str(task), "-w", str(workspace),
            "-o", "stream-json", "--permission-mode", "bypass_permissions",
            "--strict-mcp-config"]
    chosen = str(model or "").strip()
    if chosen:
        argv += ["-m", chosen]
    return argv


def _kill_switch_is_active(kill_active):
    """An unreadable probe counts as latched: the switch is the user's stop."""
    if kill_active is None:
        return False
    try:
        return bool(kill_active())
    except Exception:
        return True


_POLL_UNKNOWN = object()


def _poll(process):
    try:
        return process.poll()
    except Exception:
        return getattr(process, "returncode", _POLL_UNKNOWN)


def _close_capture(capture):
    if capture is None:
        return
    try:
        capture.close()
    except OSError:
        pass


def _force_kill_tree(process):
    """The fallback teardown for a child that is not inside a job.

    The whole-tree taskkill first, then the direct kill. The order is the
    property: process.kill() takes the cmd.exe wrapper down on the spot, and a
    taskkill /T of a pid that is already gone enumerates no children (measured:
    it returns non-zero), so the wrapper's own child -- the approved command,
    qodercli -- survives the Stop and keeps writing to the workspace. Tree-
    killing while the wrapper is alive is the only way that child can be
    resolved at all; the direct kill then stays as the backstop for a host
    where taskkill is missing or refused.

    Call it only while the child is still alive -- that caveat is what makes
    the tree kill safe and not merely tolerable: a live wrapper cannot have
    its pid recycled, so /T resolves the tree that is really ours, whereas a
    taskkill of a recycled number kills an unrelated tree. Neither call may
    raise, because this runs in a finally that has to survive whatever left
    the loop.
    """
    try:
        taskkill_tree(getattr(process, "pid", None))
    except Exception:
        pass
    try:
        process.kill()
    except Exception:
        pass


def _reap(process, grace=REAP_GRACE_SECONDS):
    code = _poll(process)
    if code is None or code is _POLL_UNKNOWN:
        try:
            process.wait(timeout=grace)
        except Exception:
            pass
        code = _poll(process)
    return None if code is _POLL_UNKNOWN else code


def _truncation_note(reason):
    """Say out loud that the parse input was capped.

    Keeps whatever reason the stream already gave, so a truncated run of an
    unauthenticated CLI still reads as not authenticated. The wording is short
    by construction and clipped to the observation ceiling, so a caller may
    route it to a ledger field without losing the record.
    """
    note = f"{STREAM_TRUNCATED} after {MAX_STREAM_LINES} lines"
    return _clip(f"{reason}; {note}" if reason else note,
                 MAX_STREAM_TEXT_CHARS)


def _drain(process, collected, capture, on_event, done, dropped):
    """Copy stdout to the raw file and to the parser as each line arrives.

    Every byte reaches the raw file, always: it is the recovery artifact (R-A)
    and a capped parse input must not cost anyone the actual stream. Only the
    in-memory copy is bounded, at MAX_STREAM_LINES, and each line it refuses
    is counted in dropped[0] so the truncation is a recorded fact.
    """
    stream = getattr(process, "stdout", None)
    if stream is None:
        stream = process
    try:
        for raw in stream:
            if not raw:
                continue
            data = _as_bytes(raw)
            text = _as_text(raw)
            if len(collected) >= MAX_STREAM_LINES:
                dropped[0] += 1
            else:
                collected.append(text)
            if capture is not None:
                try:
                    capture.write(data)
                    capture.flush()
                except (OSError, ValueError):
                    pass    # a dead log must not stop the parser seeing lines
            if on_event is not None:
                try:
                    on_event(text.rstrip("\r\n"))
                except Exception:
                    pass
    except Exception:
        pass        # a broken pipe or listener must not lose the run
    finally:
        done.set()


def _git_read(run, workspace, *args):
    """One read-only git call, or a RunnerError naming what could not run.

    `run` is the seam: no unit test touches a real repository. The default is
    read-only by construction -- diff and ls-files never mutate the tree --
    and a probe that cannot start is an error, never a silent "unchanged".
    """
    def default(argv, **kwargs):
        return subprocess.run(argv, cwd=str(workspace), text=True,
                              capture_output=True, timeout=60, check=False)
    try:
        return (run or default)(["git", *args], cwd=str(workspace))
    except (OSError, subprocess.SubprocessError) as exc:
        raise RunnerError(
            f"{DIFF_FAILED}: git {args[0] if args else ''} could not run: "
            f"{type(exc).__name__}") from exc


def _stdout_lines(result):
    text = _as_text(getattr(result, "stdout", ""))
    return [line.strip() for line in text.splitlines() if line.strip()]


def measure_effects(workspace, base_commit, *, run=None):
    """(changed_files, diff_stat) measured on disk against base_commit.

    This is R1's only evidence: what the delegate actually changed, not what
    its result event claimed. An empty tuple is a measured fact (no effect);
    raising here is the not-measured fact, kept distinct because R1 maps an
    empty diff to failed. New untracked files count as an effect, the
    provisional answer to spec OQ6, and the stat text is clipped to the
    ledger ceiling because task_ledger.finish_delegation raises rather than
    truncates: an over-long field would lose the whole run record.
    """
    ref = str(base_commit or "HEAD")
    names = _git_read(run, workspace, "diff", "--name-only", ref)
    if getattr(names, "returncode", 1) != 0:
        raise RunnerError(f"{DIFF_FAILED}: could not diff against {ref}")
    tracked = _stdout_lines(names)
    others = _git_read(run, workspace, "ls-files", "--others",
                       "--exclude-standard")
    untracked = (_stdout_lines(others)
                 if getattr(others, "returncode", 1) == 0 else [])
    stat = _git_read(run, workspace, "diff", "--stat", ref)
    if getattr(stat, "returncode", 1) != 0:
        raise RunnerError(f"{DIFF_FAILED}: could not stat the diff vs {ref}")
    return (tuple(dict.fromkeys(tracked + untracked)),
            _clip(" ".join(_as_text(getattr(stat, "stdout", "")).split()),
                  MAX_STREAM_TEXT_CHARS))


def run_verify(command, workspace, *, env=None, timeout=VERIFY_TIMEOUT_SECONDS,
               popen=None):
    """The human-approved command's exit code, or None when it never answered.

    None is a fact of its own, not a zero: a verify that could not start or
    that outlived its ceiling leaves the run unobserved instead of passing or
    failing it. VERIFY_TIMEOUT_SECONDS is the plan's provisional value -- the
    spec (OQ4) says the verify command has no timeout -- so it is one knob,
    named, and not to be multiplied.
    """
    if not command or not str(command).strip():
        return None
    popen = popen or subprocess.Popen
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        process = popen(["cmd.exe", "/c", str(command)], cwd=str(workspace),
                        text=True, stdout=subprocess.DEVNULL,
                        stderr=subprocess.STDOUT, env=env,
                        creationflags=no_window)
    except Exception:
        return None
    try:
        return int(process.wait(timeout=timeout))
    except Exception:
        # cmd.exe /c puts the approved command one level down, so a
        # wrapper-only kill orphans it in the workspace, and no job holds it:
        # same net as the run_task finally -- the whole tree, then the wrapper.
        _force_kill_tree(process)
        return None


def decide_status(*, cancelled, changed_files, verify_cmd, verify_exit):
    """R1's matrix, from effects only.

    There is no exit_code parameter and there must never be one (R1a): the
    return value, subtype and is_error are metadata, so a non-zero exit with a
    real diff and a passing verify still reads completed. changed_files is
    None when the probe never answered, which is a different fact from the
    empty tuple that R1 turns into failed.
    """
    if cancelled:
        return "cancelled"
    if changed_files is None:
        return "unobserved"
    if not changed_files:
        return "failed"
    if not verify_cmd or verify_exit is None:
        return "unobserved"
    return "completed" if verify_exit == 0 else "failed"


def run_task(*, task, workspace, base_commit=None, verify_cmd=None, cli=None,
             model="", env=None, stop_event=None, kill_active=None,
             on_event=None, timeout=RUN_TIMEOUT_SECONDS,
             poll=KILL_POLL_SECONDS, popen=None,
             sleep=time.sleep, monotonic=time.monotonic, measure=None,
             verify=None, raw_path=None):
    """Launch one headless run and return its facts.

    The child gets the scrubbed environment and a kill-on-close Job Object.
    Its raw stdout is written to raw_path byte for byte as it arrives, so a
    run is never unrecoverable the way the spike's printed-only capture was
    (R-A); a path that cannot be opened fails before the child starts rather
    than producing an unparseable run. Stop, the kill switch and the deadline
    are polled every `poll` seconds and kill the whole tree. A child the job
    never took is tree-killed only while it is still alive: on the cancel path
    that happens before the reap, and on any other path the finally covers a
    child that is running and whose pid is therefore still ours.

    Status comes from R1's matrix, not from the payload: cancelled when Kestrel
    ended the run, otherwise measure_effects() plus the verify command decide
    through decide_status(). A cancelled run skips both probes and leaves the
    effect fields None. base_commit, verify_cmd, measure and verify are the
    seams: pass measure/verify to substitute the git probe and the verify
    spend, exactly as the live caller will for tests. `model` is the billed
    tier, and a blank leaves that choice with the CLI.
    """
    environment = scrub_env(os.environ if env is None else env)
    cli_path = cli or resolve_cli(environment)
    argv = build_argv(task, workspace, cli_path, model)
    popen = popen or subprocess.Popen
    capture = None
    if raw_path is not None:
        try:
            capture = open(raw_path, "wb")
        except OSError as exc:
            raise RunnerError(
                f"{SPAWN_FAILED}: the raw capture could not be opened: "
                f"{type(exc).__name__}") from exc
    job = None
    process = None
    assigned = False
    tree_killed = False
    collected = []
    dropped = [0]
    try:
        try:
            process = popen(
                argv, cwd=str(workspace), env=environment,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception as exc:
            raise RunnerError(
                f"{SPAWN_FAILED}: {type(exc).__name__}: "
                f"{_clip(str(exc), 200)}") from exc
        job, job_ready = create_kill_job()
        # A grandchild started before assignment would escape the job; the CLI
        # needs ~15s to boot, and taskkill_tree covers the gap.
        assigned = bool(job_ready) and assign_process_to_job(
            job, getattr(process, "_handle", None))
        done = threading.Event()
        reader = threading.Thread(
            target=_drain,
            args=(process, collected, capture, on_event, done, dropped),
            name="qoder-stream-reader", daemon=True)
        reader.start()
        cancelled = False
        deadline = monotonic() + timeout
        while True:
            if ((stop_event is not None and stop_event.is_set())
                    or _kill_switch_is_active(kill_active)):
                cancelled = True
                break
            if monotonic() >= deadline:
                cancelled = True
                break
            if done.wait(poll) and _poll(process) is not None:
                break           # the stream ended by itself: nothing to kill
            if done.is_set():
                sleep(poll)     # stream over, child still closing
        if cancelled:
            # Kill while the pid is certainly ours. An assigned job is the
            # sole tree kill; without one, the whole tree has to go before the
            # reap turns the number into somebody else's process.
            if assigned:
                try:
                    process.kill()  # before the reap, so the exit code is real
                except Exception:
                    pass
            else:
                _force_kill_tree(process)
                tree_killed = True
        reader.join(max(float(poll), 1.0))
        _close_capture(capture)
        capture = None
        outcome = interpret_stream(collected)
        if dropped[0]:
            outcome = dataclasses.replace(
                outcome,
                failure_reason=_truncation_note(outcome.failure_reason))
        exit_code = _reap(process)
        if cancelled:
            # The user stopped it; the work is whatever it was at that instant.
            # No diff probe and no verify spend (R1's cancelled row), so the
            # effect fields stay None: not measured, never an empty diff.
            return dataclasses.replace(outcome, exit_code=exit_code,
                                       status="cancelled")
        probe_failure = None
        changed = stat = None
        try:
            changed, stat = (measure if measure is not None
                             else measure_effects)(workspace, base_commit)
            changed = tuple(changed)
        except Exception as exc:
            changed = stat = None
            probe_failure = _clip(str(exc), MAX_STREAM_TEXT_CHARS)
        verify_exit = None
        if verify_cmd and probe_failure is None:
            # A verdict that cannot be completed must not be paid for twice.
            try:
                verify_exit = (verify if verify is not None else run_verify)(
                    verify_cmd, workspace, env=environment)
            except Exception as exc:
                # a broken seam must not cost a measured diff: unobserved it.
                probe_failure = _clip(str(exc), MAX_STREAM_TEXT_CHARS)
        status = decide_status(cancelled=False, changed_files=changed,
                               verify_cmd=verify_cmd, verify_exit=verify_exit)
        if probe_failure is not None:
            # Never silent about the missing evidence, and never a status.
            outcome = dataclasses.replace(
                outcome, failure_reason=_clip(
                    f"{outcome.failure_reason}; {probe_failure}"
                    if outcome.failure_reason else probe_failure,
                    MAX_STREAM_TEXT_CHARS))
        return dataclasses.replace(
            outcome, exit_code=exit_code, changed_files=changed,
            diff_stat=stat, verify_exit=verify_exit, status=status)
    finally:
        if capture is not None:
            _close_capture(capture)
        # A child the job never took has no handle that would kill it, so this
        # fallback is the only teardown it gets on a path that did not already
        # kill. Two gates: an assigned job must remain the sole tree kill, and
        # a child that already exited must not be tree-killed at all -- its pid
        # is recyclable, and taskkill /T of a recycled number kills a stranger.
        if (process is not None and not assigned and not tree_killed
                and _poll(process) is None):
            _force_kill_tree(process)
        if job is not None:
            close_job(job)


