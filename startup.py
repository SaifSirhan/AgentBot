"""The per-user logon entry that keeps the standing-goal clock alive across a reboot.

The clock lives inside the GUI process, so a reboot silently stops it: nothing in the repo
re-armed it, and the Startup folder held an `Agent.bat` that launched `agent_gui.py`, a
Tkinter file deleted back in commit `1ffee78`. The entry had been failing at every logon for
months and saying nothing about it.

So this module does two things and refuses a third. It installs an entry that names the Qt
GUI with absolute paths, resolved from the interpreter actually running rather than a
hard-coded versioned path that can outlive itself. And it reports startup files whose targets
no longer exist, including that one.

It never deletes a file it did not write. A dead entry is worth a message, not a quiet rm in
a directory the operator owns; `disable()` only removes `Kestrel.bat` when the marker line
proves this module put it there. Nothing runs at import, no registry key is touched, and no
call happens unless the operator ticks the checkbox.
"""
import os
import re
import sys
from pathlib import Path

ENTRY_NAME = "Kestrel.bat"
MARKER = "rem Installed by Kestrel"
SCRIPT_DIR = Path(__file__).resolve().parent
GUI_SCRIPT = SCRIPT_DIR / "agent_gui_qt.py"
LAUNCH_LINES = (
    "@echo off",
    f"{MARKER} so the standing-goal clock survives a reboot.",
    f"{MARKER} settings > Goals; deleting these lines makes the app treat",
    "rem this file as somebody else's and it will not overwrite or remove it.",
    'start "" "{pythonw}" "{script}"',
)
LAUNCH = "\r\n".join(LAUNCH_LINES) + "\r\n"

BAT_SUFFIXES = (".bat", ".cmd")
# Only these are worth resolving: a startup line can name directories, flags and empty
# quoting arguments, and a scanner that guesses at those reports noise as decay.
TARGET_SUFFIXES = (".py", ".bat", ".cmd", ".vbs", ".ps1", ".exe", ".lnk")
# A bare name with one of these suffixes sits next to the launcher: scripts are not found
# through PATH, so `start "" pythonw.exe "gone.py"` means Startup\gone.py. A bare .exe does
# resolve through PATH, which this module cannot verify, so it is left alone.
SCRIPT_SUFFIXES = (".py", ".bat", ".cmd", ".vbs", ".ps1")
_QUOTES = re.compile(r'"([^"]*)"')
_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]")


def default_folder():
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows",
                        "Start Menu", "Programs", "Startup")


def _folder(folder=None):
    return Path(default_folder() if folder is None else folder)


def _entry(folder=None):
    return _folder(folder) / ENTRY_NAME


def _launcher():
    """The pythonw beside the running interpreter, or the interpreter if there is none.

    Naming `sys.executable`'s sibling is the whole point: `Agent.bat` pinned
    `.pyenv\\pyenv-win\\versions\\3.11.9\\pythonw.exe` and the entry kept pointing there after
    the interpreter moved.
    """
    here = Path(sys.executable)
    candidate = here.with_name("pythonw.exe")
    return candidate if candidate.exists() else here


def render():
    return LAUNCH.format(pythonw=str(_launcher()), script=str(GUI_SCRIPT))


def read(folder=None):
    path = _entry(folder)
    if not path.is_file():
        return ""
    return _text(path)


def state(folder=None):
    """`"off"` | `"ours"` | `"other"` -- whether an entry exists, and whose it is."""
    path = _entry(folder)
    if not path.is_file():
        return "off"
    return "ours" if MARKER in _text(path) else "other"


def enable(folder=None):
    folder = _folder(folder)
    if not folder.is_dir():
        return (False, f"Startup folder not found: {folder}")
    entry = folder / ENTRY_NAME
    current = state(folder)
    if current == "other":
        return (False, f"{entry} already exists and this app did not write it, so it will not "
                       "be overwritten. Remove that file by hand and tick the box again.")
    try:
        with open(entry, "w", encoding="utf-8", newline="") as handle:
            handle.write(render())
    except OSError as exc:
        return (False, f"could not write {entry}: {exc}")
    note = f"logon entry installed: {entry}"
    dead = stale_entries(folder)
    if dead:
        note += ". Left in place but not installed by Kestrel: " + ", ".join(
            f"{p.name} (names a file that is gone)" for p in dead)
    return (True, note)


def disable(folder=None):
    entry = _entry(folder)
    current = state(folder)
    if current == "off":
        return (True, "no logon entry installed.")
    if current == "other":
        return (False, f"{entry} is not an entry this app wrote, so it is not being removed.")
    try:
        entry.unlink()
    except OSError as exc:
        return (False, f"could not remove {entry}: {exc}")
    return (True, f"logon entry removed: {entry}")


def _text(path):
    with open(path, encoding="utf-8", errors="replace", newline="") as handle:
        return handle.read()


def _target(path, token):
    """Return the file a startup line points at, or None when the token proves nothing."""
    text = token.replace("%~dp0", str(path.parent) + os.sep).strip()
    if "%" in text or not text.lower().endswith(TARGET_SUFFIXES):
        return None  # unexpandable, or not something a launcher hands to an interpreter
    if _ABSOLUTE.match(text) or text.startswith(("\\", "/")):
        return Path(text)
    if os.sep in text or text.lower().endswith(SCRIPT_SUFFIXES):
        return path.parent / text
    return None  # a bare .exe resolves through PATH, which cannot be verified here


def _stale(path):
    for token in _QUOTES.findall(_text(path)):
        target = _target(path, token)
        if target is not None and not target.exists():
            return True
    return False


def stale_entries(folder=None):
    """Startup `.bat`/`.cmd` files naming a target that no longer exists.

    Reported, never removed. Binary shortcuts are skipped by extension: reading them as text
    produces confident nonsense. Our own entry is scanned too, because an entry that outlives
    the repo checkout is exactly the failure this function exists to catch.
    """
    folder = _folder(folder)
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() not in BAT_SUFFIXES or not path.is_file():
            continue
        if _stale(path):
            out.append(path)
    return out
