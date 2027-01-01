"""OS-level automation tools with explicit safety guards.

Capabilities: focus a window and capture the primary display, a chosen
display, or all displays; click display-relative screenshot pixels, type
text, and read a pixel colour.

Guards:
* Ctrl+Alt+Shift+Esc latches a kill switch. Every tool refuses to act while
  it is latched, and long typing is split into chunks that re-check it.
* PyAutoGUI's corner failsafe stays enabled.
* Coordinates are validated against the selected display before any action.

Coordinates are pixels in the screenshot returned by ``screenshot_background``
(origin at the selected display's top-left, primary by default). Windows DPI
awareness is set before PyAutoGUI/MSS use the screen so 125%/150% scaling does
not skew coordinates. MSS is imported lazily: the rest of the app (and the kill
switch) still works when it is not installed.
"""

from __future__ import annotations

import ctypes
import datetime
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

import config as _cfg

# ----------------------------------------------------------------------
# DPI awareness (must happen before PyAutoGUI touches the screen)
# ----------------------------------------------------------------------
def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
            if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
                return
    except Exception:
        pass
    try:
        # 2 = PROCESS_PER_MONITOR_DPI_AWARE
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


_enable_dpi_awareness()

import pyautogui  # noqa: E402 - after DPI setup on purpose
import pyperclip  # noqa: E402

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.03


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


# EnumDisplayMonitors(HMONITOR, HDC, MONITORENUMPROC, LPARAM).
_MONITORENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p,
                                      ctypes.c_void_p,
                                      ctypes.POINTER(_RECT), ctypes.c_void_p)


def _dpi_scale_for_monitor_rect(left: int, top: int,
                                width: int, height: int) -> float:
    """Per-monitor scale for an exact real monitor rect, or 0.0 if unknown."""
    if os.name != "nt":
        return 0.0
    target = (int(left), int(top),
              int(left) + int(width), int(top) + int(height))
    try:
        user32 = ctypes.windll.user32
        found = []

        def on_monitor(hmon, hdc, rect_ptr, data):
            if not rect_ptr:
                return 1
            rect = ctypes.cast(rect_ptr, ctypes.POINTER(_RECT)).contents
            found.append((
                (int(rect.left), int(rect.top),
                 int(rect.right), int(rect.bottom)),
                int(hmon or 0),
            ))
            return 1

        # The callback has to be *bound to the function*. Subclassing WINFUNCTYPE and
        # defining `__call__` compiles a trampoline with nothing behind it: the OS
        # calls the pointer, the subclass is never entered, `found` stays empty, and
        # every caller silently fell back to the primary monitor's scale — so a 96-DPI
        # second display was reported to the model at the primary's 125%. The instance
        # also has to stay referenced for the whole call or ctypes frees the trampoline.
        monitor_enum = _MONITORENUMPROC(on_monitor)
        user32.EnumDisplayMonitors(0, 0, monitor_enum, 0)
        for rect, hmon in found:
            if rect != target or not hmon:
                continue
            dpi_x = ctypes.c_uint()
            dpi_y = ctypes.c_uint()
            get_dpi = ctypes.windll.shcore.GetDpiForMonitor
            get_dpi.argtypes = [
                ctypes.c_void_p, ctypes.c_int,
                ctypes.POINTER(ctypes.c_uint),
                ctypes.POINTER(ctypes.c_uint)]
            get_dpi.restype = ctypes.c_long
            if get_dpi(hmon, 0, ctypes.byref(dpi_x),
                       ctypes.byref(dpi_y)) == 0 and dpi_x.value:
                return dpi_x.value / 96.0
    except Exception:
        pass
    return 0.0


def get_dpi_scale() -> float:
    """Effective DPI scale of the primary monitor (1.0, 1.25, 1.5, ...)."""
    if os.name != "nt":
        return 1.0
    try:
        user32 = ctypes.windll.user32
        monitor = user32.MonitorFromPoint(_POINT(0, 0), 1)  # primary
        dpi_x = ctypes.c_uint()
        dpi_y = ctypes.c_uint()
        ctypes.windll.shcore.GetDpiForMonitor(
            monitor, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
        if dpi_x.value:
            return dpi_x.value / 96.0
    except Exception:
        pass
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
        if dpi:
            return dpi / 96.0
    except Exception:
        pass
    try:
        dc = ctypes.windll.user32.GetDC(0)
        if dc:
            dpi = ctypes.windll.gdi32.GetDeviceCaps(dc, 88)  # LOGPIXELSX
            ctypes.windll.user32.ReleaseDC(0, dc)
            if dpi:
                return dpi / 96.0
    except Exception:
        pass
    return 1.0


def _monitor_scale(monitor: dict, index: int) -> float:
    """DPI scale reported by mss (if supplied), else Win32 for that display."""
    for key in ("scale", "dpi_scale"):
        value = monitor.get(key) if isinstance(monitor, dict) else None
        if value is not None:
            try:
                scale = float(value)
                if scale > 0:
                    return scale
            except (TypeError, ValueError):
                pass
    if index == 1:
        try:
            return float(get_dpi_scale())
        except Exception:
            return 1.0
    if isinstance(monitor, dict):
        try:
            scale = _dpi_scale_for_monitor_rect(
                int(monitor.get("left", 0)), int(monitor.get("top", 0)),
                int(monitor.get("width", 0)), int(monitor.get("height", 0)))
            if scale > 0:
                return scale
        except Exception:
            pass
    try:
        return float(get_dpi_scale())
    except Exception:
        return 1.0


def _dpi_awareness() -> int:
    """0 = unaware, 1 = system aware, 2 = per-monitor aware, -1 = unknown."""
    if os.name != "nt":
        return -1
    try:
        value = ctypes.c_int()
        ctypes.windll.shcore.GetProcessDpiAwareness(None, ctypes.byref(value))
        return int(value.value)
    except Exception:
        return -1


def dpi_info() -> dict:
    return {
        "scale": round(get_dpi_scale(), 3),
        "awareness": _dpi_awareness(),
    }


# ----------------------------------------------------------------------
# Errors
# ----------------------------------------------------------------------
class AutomationAborted(Exception):
    """The kill switch or PyAutoGUI failsafe stopped the action."""


class OSControlUnavailable(Exception):
    """A required OS-control dependency is missing or unusable."""


# ----------------------------------------------------------------------
# Kill switch: Ctrl+Alt+Shift+Esc
# ----------------------------------------------------------------------
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_SHIFT = 0x10
VK_ESCAPE = 0x1B

_kill_lock = threading.RLock()
_kill_event = threading.Event()
_kill_thread: Optional[threading.Thread] = None
_kill_stop: Optional[threading.Event] = None
_kill_callbacks: list = []


def _watch_kill_switch(stop: threading.Event) -> None:
    triggered = False
    while not stop.wait(0.05):
        try:
            pressed = all(
                ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000
                for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_ESCAPE)
            )
        except Exception:
            return
        if pressed and not triggered:
            trigger_kill_switch()
        triggered = bool(pressed)


def ensure_kill_switch() -> bool:
    """Start the global hotkey watcher once. Returns True if it is running."""
    global _kill_thread, _kill_stop
    if os.name != "nt":
        return False
    with _kill_lock:
        if _kill_thread is not None and _kill_thread.is_alive():
            return True
        _kill_stop = threading.Event()
        _kill_thread = threading.Thread(
            target=_watch_kill_switch,
            args=(_kill_stop,),
            name="os-kill-switch",
            daemon=True,
        )
        _kill_thread.start()
        return True


def stop_kill_switch() -> None:
    global _kill_thread, _kill_stop
    with _kill_lock:
        stop = _kill_stop
        thread = _kill_thread
        _kill_stop = None
        _kill_thread = None
    if stop is not None:
        stop.set()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=1.0)


def trigger_kill_switch() -> None:
    """Latch the kill switch and notify registered abort callbacks."""
    _kill_event.set()
    with _kill_lock:
        callbacks = list(_kill_callbacks)
    for callback in callbacks:
        try:
            callback()
        except Exception:
            pass


def reset_kill_switch() -> None:
    """Clear the latch (tests / explicit recovery; not exposed as a tool)."""
    _kill_event.clear()


def kill_switch_active() -> bool:
    return _kill_event.is_set()


def add_kill_callback(callback: Callable[[], None]) -> None:
    with _kill_lock:
        if callback not in _kill_callbacks:
            _kill_callbacks.append(callback)


def _guard() -> None:
    ensure_kill_switch()
    if _kill_event.is_set():
        raise AutomationAborted(
            "kill switch is latched (Ctrl+Alt+Shift+Esc); restart or reset it")


# ----------------------------------------------------------------------
# GUI hide/show (installed by the Qt app)
# ----------------------------------------------------------------------
_gui_lock = threading.RLock()
_gui_hide: Optional[Callable[[], None]] = None
_gui_show: Optional[Callable[[], None]] = None


def set_gui_visibility_handlers(
    hide: Optional[Callable[[], None]],
    show: Optional[Callable[[], None]],
) -> None:
    global _gui_hide, _gui_show
    with _gui_lock:
        _gui_hide = hide
        _gui_show = show


def _visibility_handlers() -> Tuple[Optional[Callable], Optional[Callable]]:
    with _gui_lock:
        return _gui_hide, _gui_show


# ----------------------------------------------------------------------
# GUI self-capture (installed by the Qt app)
# ----------------------------------------------------------------------
_gui_capture: Optional[Callable[[], Optional[Tuple[bytes, int, int]]]] = None


def set_gui_capture_handler(
    handler: Optional[Callable[[], Optional[Tuple[bytes, int, int]]]],
) -> None:
    """Install a callable returning (png_bytes, width, height) for the window.

    Hiding the GUI and grabbing the monitor cannot show AgentBot itself, so the
    Qt side captures its own HWND instead and the monitor path stays reserved
    for looking at other applications.
    """
    global _gui_capture
    with _gui_lock:
        _gui_capture = handler


def _capture_handler() -> Optional[Callable]:
    with _gui_lock:
        return _gui_capture


# ----------------------------------------------------------------------
# Screen helpers
# ----------------------------------------------------------------------
SCREENSHOT_DIR = (Path(_cfg.memory_path("screenshots")))
SCREENSHOT_SETTLE_SECONDS = 0.35
CLICK_SETTLE_SECONDS = 0.5
FOCUS_SETTLE_SECONDS = 0.2
MAX_TYPE_CHARS = 5_000
TYPE_CHUNK = 40


def _load_mss():
    try:
        import mss as mss_module
        if not hasattr(mss_module, "tools"):
            import mss.tools  # noqa: F401
        return mss_module
    except Exception as exc:
        raise OSControlUnavailable(
            "mss is not installed (pip install mss)") from exc


def _normalize_monitor(monitor: dict) -> dict:
    return {
        "left": int(monitor["left"]),
        "top": int(monitor["top"]),
        "width": int(monitor["width"]),
        "height": int(monitor["height"]),
    }


def _valid_monitor(monitor) -> bool:
    if not isinstance(monitor, dict):
        return False
    try:
        return (int(monitor["width"]) > 0 and int(monitor["height"]) > 0
                and "left" in monitor and "top" in monitor)
    except (KeyError, TypeError, ValueError):
        return False


def _raw_monitors() -> list:
    mss_module = _load_mss()
    with mss_module.mss() as sct:
        return [dict(m) if isinstance(m, dict) else {} for m in sct.monitors]


def _primary_monitor() -> dict:
    mss_module = _load_mss()
    with mss_module.mss() as sct:
        monitor = sct.monitors[1]
    return _normalize_monitor(monitor)


def _union_monitor(raw_monitors: list) -> dict:
    valid = [_normalize_monitor(m) for m in raw_monitors[1:]
             if _valid_monitor(m)]
    if not valid:
        raise ValueError("no displays were found")
    left = min(m["left"] for m in valid)
    top = min(m["top"] for m in valid)
    right = max(m["left"] + m["width"] for m in valid)
    bottom = max(m["top"] + m["height"] for m in valid)
    return {"left": left, "top": top,
            "width": right - left, "height": bottom - top}


def _display_index(value) -> int:
    """Normalize a display selector: 1..N, 0 = all displays."""
    if value is None:
        return 1
    if isinstance(value, bool):
        raise ValueError(f"invalid display selector {value!r}")
    if isinstance(value, int):
        index = value
    else:
        text = str(value).strip().lower()
        if text in ("", "primary", "main", "default"):
            return 1
        if text in ("all", "*", "virtual", "everything"):
            return 0
        text = text.lstrip("@#")
        match = re.fullmatch(
            r"(?:(?:display|monitor|screen)\s*[:#=]?\s*)?"
            r"(\d+|all|primary|main)", text)
        if not match:
            raise ValueError(
                f"invalid display selector {value!r} "
                "(use 1, 2, ... or 'all')")
        token = match.group(1)
        if token == "all":
            return 0
        if token in ("primary", "main"):
            return 1
        index = int(token)
    if index < 0:
        raise ValueError(
            f"invalid display selector {value!r} "
            "(use 1, 2, ... or 'all')")
    return index


_DISPLAY_TOKEN = (
    r"(?:[#@](?:\d+|all|primary)|"
    r"(?:display|monitor|screen)\s*[:#=]?\s*(?:\d+|all|primary))")
_DISPLAY_PREFIX_RE = re.compile(
    rf"^\s*({_DISPLAY_TOKEN})(?=$|[\s,;:|])", re.IGNORECASE)
_DISPLAY_SUFFIX_RE = re.compile(
    rf"(?:^|[\s,;])({_DISPLAY_TOKEN})\s*$", re.IGNORECASE)


def _is_pure_display_selector(text: str) -> bool:
    token = (text or "").strip()
    return bool(re.fullmatch(
        rf"(?:{_DISPLAY_TOKEN}|all|primary)", token, re.IGNORECASE))


def _pop_display_prefix(text: str) -> Tuple[str, Optional[int]]:
    match = _DISPLAY_PREFIX_RE.match(text or "")
    if not match:
        return text, None
    selector = _display_index(match.group(1))
    rest = (text or "")[match.end():]
    rest = re.sub(r"^[\s:;,|]+", "", rest)
    return rest, selector


def _pop_display_suffix(text: str) -> Tuple[str, Optional[int]]:
    match = _DISPLAY_SUFFIX_RE.search(text or "")
    if not match:
        return text, None
    selector = _display_index(match.group(1))
    return (text or "")[:match.start()].strip(), selector


def _resolve_monitor_from(raw_monitors: list,
                          selector: int) -> Tuple[dict, int]:
    if selector == 0:
        raw_all = raw_monitors[0] if raw_monitors else {}
        if _valid_monitor(raw_all):
            return _normalize_monitor(raw_all), 0
        return _union_monitor(raw_monitors), 0
    count = max(len(raw_monitors) - 1, 0)
    available = f"{1 if count else 0}..{count}"
    if selector < 1 or selector >= len(raw_monitors):
        raise ValueError(
            f"display {selector} not found (available: {available})")
    raw = raw_monitors[selector]
    if not _valid_monitor(raw):
        raise ValueError(
            f"display {selector} not found (available: {available})")
    return _normalize_monitor(raw), selector


def _on_any_display(raw_monitors: list, x: int, y: int) -> bool:
    """Whether an absolute point lies on a screen that exists.

    The virtual-desktop entry is the bounding box of every display, and a box has
    room in it that belongs to no monitor. A pointer moved there lands on blank
    desktop, and whichever window Windows last parked under it receives the click.
    """
    for raw in raw_monitors[1:]:
        if not _valid_monitor(raw):
            continue
        monitor = _normalize_monitor(raw)
        if (monitor["left"] <= x < monitor["left"] + monitor["width"]
                and monitor["top"] <= y < monitor["top"] + monitor["height"]):
            return True
    return False


def _locate_point(raw_monitors: list, x: int, y: int,
                  selector: Optional[int]) -> Tuple[dict, int, int, int]:
    """Map local pixel (x, y) to an absolute virtual-desktop point.

    One exit for every address form, and a closed one: a point on no display is
    refused here rather than by whichever branch happened to produce it, so an
    address form added later cannot skip the test.
    """
    monitor, index, absolute_x, absolute_y = _resolve_point(
        raw_monitors, x, y, selector)
    if not _on_any_display(raw_monitors, absolute_x, absolute_y):
        raise ValueError(f"({absolute_x}, {absolute_y}) is not on any display")
    return monitor, index, absolute_x, absolute_y


def _resolve_point(raw_monitors: list, x: int, y: int,
                   selector: Optional[int]) -> Tuple[dict, int, int, int]:
    """Resolve one address form into an absolute point, bounds unchecked."""
    if selector is not None:
        monitor, index = _resolve_monitor_from(raw_monitors, selector)
        if not (0 <= x < monitor["width"]) or not (0 <= y < monitor["height"]):
            label = "all displays" if index == 0 else f"display {index}"
            raise ValueError(
                f"({x}, {y}) is outside {label} "
                f"({monitor['width']}x{monitor['height']})")
        return (monitor, index,
                monitor["left"] + x, monitor["top"] + y)

    primary, index = _resolve_monitor_from(raw_monitors, 1)
    try:
        _validate_xy(x, y, primary)
        return primary, index, primary["left"] + x, primary["top"] + y
    except ValueError as primary_error:
        # Absolute virtual-desktop coordinates address other monitors /
        # negative-coordinate layouts without adding a separate syntax.
        for candidate_index in range(1, len(raw_monitors)):
            raw = raw_monitors[candidate_index]
            if not _valid_monitor(raw):
                continue
            monitor = _normalize_monitor(raw)
            if (monitor["left"] <= x < monitor["left"] + monitor["width"]
                    and monitor["top"] <= y
                    < monitor["top"] + monitor["height"]):
                return monitor, candidate_index, x, y
        raise primary_error


def list_displays() -> list:
    """Every physical display with index, position, size and DPI scale."""
    raw_monitors = _raw_monitors()
    displays = []
    for index in range(1, len(raw_monitors)):
        raw = raw_monitors[index]
        if not _valid_monitor(raw):
            continue
        rect = _normalize_monitor(raw)
        displays.append({
            "index": index,
            "left": rect["left"],
            "top": rect["top"],
            "width": rect["width"],
            "height": rect["height"],
            "scale": round(float(_monitor_scale(raw, index)), 3),
        })
    return displays


def list_monitors() -> list:
    """Alias for list_displays()."""
    return list_displays()


get_displays = list_displays
get_monitors = list_displays


def format_displays(displays: Optional[list] = None) -> str:
    """Human-readable display list for prompts and diagnostics."""
    rows = list_displays() if displays is None else displays
    if not rows:
        return "No displays found."
    lines = [f"Displays ({len(rows)}):"]
    for row in rows:
        lines.append(
            f"  [{row['index']}] {row['width']}x{row['height']} at "
            f"({row['left']},{row['top']}), {row['scale']:.0%} scale")
    return "\n".join(lines)


def _parse_xy(input_str: str) -> Tuple[int, int]:
    parts = re.split(r"[,\s]+", (input_str or "").strip())
    parts = [p for p in parts if p]
    if len(parts) != 2:
        raise ValueError('format is "x,y"')
    try:
        return int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise ValueError('x and y must be integers (format "x,y")') from exc


def _parse_click_input(input_str: str) -> Tuple[int, int, str]:
    """Parse "x,y" or "x,y | Window title" into coordinates + target title."""
    parts = (input_str or "").split("|", 1)
    x, y = _parse_xy(parts[0])
    title = parts[1].strip() if len(parts) > 1 else ""
    return x, y, title


def _parse_click_input_ex(
    input_str: str,
) -> Tuple[int, int, str, Optional[int]]:
    """Parse click input with an optional inline display selector."""
    raw = (input_str or "").strip()
    raw, selector = _pop_display_prefix(raw)
    parts = raw.split("|")
    coord_text, tail_selector = _pop_display_suffix(parts[0].strip())
    if selector is None and tail_selector is not None:
        selector = tail_selector
    if len(parts) == 1:
        title = ""
    else:
        kept = []
        found_selector = False
        for part in parts[1:]:
            candidate = part.strip()
            if _is_pure_display_selector(candidate):
                found_selector = True
                if selector is None:
                    selector = _display_index(candidate)
            else:
                kept.append(candidate)
        title = "|".join(kept).strip() if found_selector else parts[1].strip()
    x, y = _parse_xy(coord_text)
    return x, y, title, selector


def _parse_pixel_input(
    input_str: str, explicit_selector=None,
) -> Tuple[int, int, Optional[int]]:
    raw = (input_str or "").strip()
    raw, selector = _pop_display_prefix(raw)
    parts = raw.split("|")
    coord_text, tail_selector = _pop_display_suffix(parts[0].strip())
    if selector is None and tail_selector is not None:
        selector = tail_selector
    for part in parts[1:]:
        candidate = part.strip()
        if _is_pure_display_selector(candidate):
            if selector is None:
                selector = _display_index(candidate)
        elif candidate:
            raise ValueError('format is "x,y"')
    if explicit_selector is not None:
        selector = explicit_selector
    x, y = _parse_xy(coord_text)
    return x, y, selector


def _extract_capture_selector(title) -> Tuple[str, Optional[int]]:
    if isinstance(title, int) and not isinstance(title, bool):
        return "", _display_index(title)
    text = "" if title is None else str(title).strip()
    if not text:
        return "", None
    rest, selector = _pop_display_prefix(text)
    if selector is not None:
        return rest.strip(), selector
    if re.fullmatch(r"\d+|all|primary", text, re.IGNORECASE):
        return "", _display_index(text)
    parts = text.split("|")
    kept = []
    found_selector = False
    for part in parts:
        candidate = part.strip()
        if _is_pure_display_selector(candidate):
            found_selector = True
            if selector is None:
                selector = _display_index(candidate)
        else:
            kept.append(part)
    if found_selector:
        return "|".join(kept).strip(), selector
    text, tail_selector = _pop_display_suffix(text)
    if tail_selector is not None:
        return text.strip(), tail_selector
    return text, None


# ----------------------------------------------------------------------
# Target-window focus (pygetwindow first, Win32 fallback)
# ----------------------------------------------------------------------
_user32_ready = False


def _user32():
    global _user32_ready
    user32 = ctypes.windll.user32
    if not _user32_ready:
        user32.WindowFromPoint.restype = ctypes.c_void_p
        user32.WindowFromPoint.argtypes = [_POINT]
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.GetWindowThreadProcessId.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        _user32_ready = True
    return user32


def _window_process_id(hwnd: int) -> int:
    try:
        pid = ctypes.c_ulong()
        _user32().GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _load_pygetwindow():
    try:
        import pygetwindow as gw
        return gw
    except Exception:
        return None


def _window_at_point(x: int, y: int) -> Tuple[int, str]:
    """Top-level window under a screen point, excluding this process."""
    if os.name != "nt":
        return 0, ""
    try:
        user32 = _user32()
        hwnd = user32.WindowFromPoint(_POINT(int(x), int(y)))
        if not hwnd:
            return 0, ""
        root = user32.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT
        if _window_process_id(root) == os.getpid():
            return 0, ""
        length = int(user32.GetWindowTextLengthW(root))
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(root, buf, length + 1)
        return int(root), buf.value
    except Exception:
        return 0, ""


def _activate_hwnd(hwnd: int, maximize: bool = False) -> bool:
    if not hwnd or os.name != "nt":
        return False
    try:
        user32 = _user32()
        if maximize:
            user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE
        elif user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
        time.sleep(FOCUS_SETTLE_SECONDS)
        return True
    except Exception:
        return False


def foreground_window() -> int:
    """HWND of the current foreground window, or 0 when unavailable."""
    if os.name != "nt":
        return 0
    try:
        return int(_user32().GetForegroundWindow() or 0)
    except Exception:
        return 0


def activate_window(hwnd: int, maximize: bool = False) -> bool:
    """Bring an existing window to the foreground. Callers must verify it."""
    _guard()
    return _activate_hwnd(int(hwnd), maximize=maximize)


def _focus_window_by_title(title: str, maximize: bool = False) -> Tuple[int, str]:
    """Restore and activate the first matching non-AgentBot window.

    With ``maximize`` the window is also maximized so screenshot coordinates
    stay stable between runs. Returns (hwnd, human-readable label), or
    (0, "") when nothing matches.
    """
    gw = _load_pygetwindow()
    if gw is None:
        return 0, ""
    try:
        matches = gw.getWindowsWithTitle(title)
    except Exception:
        matches = []
    for win in matches:
        hwnd = int(getattr(win, "_hWnd", 0) or 0)
        if hwnd and _window_process_id(hwnd) == os.getpid():
            continue
        try:
            if win.isMinimized:
                win.restore()
            if maximize:
                win.maximize()
            win.activate()
            time.sleep(FOCUS_SETTLE_SECONDS)
        except Exception:
            pass
        if hwnd:
            _activate_hwnd(hwnd, maximize=maximize)
        return hwnd, str(getattr(win, "title", "") or title)
    return 0, ""


def _activate_target_for_click(
    title: str, x: int, y: int
) -> Tuple[int, str]:
    """Bring the app that should receive the click to the foreground.

    A title from the tool call wins (e.g. "YouTube Music"); otherwise the
    window under the screenshot point is used after AgentBot has hidden.
    Returns (hwnd, human-readable label).
    """
    if title:
        hwnd, label = _focus_window_by_title(title)
        if hwnd or label:
            return hwnd, label

    hwnd, label = _window_at_point(x, y)
    if hwnd:
        _activate_hwnd(hwnd)
        return hwnd, label
    return 0, ""


def _validate_xy(x: int, y: int, monitor: dict) -> None:
    if not (0 <= x < monitor["width"]) or not (0 <= y < monitor["height"]):
        raise ValueError(
            f"({x}, {y}) is outside the primary monitor "
            f"({monitor['width']}x{monitor['height']})")


def _dpi_label(scale: Optional[float] = None) -> str:
    if scale is None:
        scale = get_dpi_scale()
    awareness = {0: "unaware", 1: "system-aware", 2: "per-monitor-aware"}.get(
        _dpi_awareness(), "unknown")
    return f"{scale:.0%} scale, {awareness}"


# ----------------------------------------------------------------------
# Tools
# ----------------------------------------------------------------------
def _capture_own_window() -> Optional[str]:
    """Capture only the AgentBot window. None when no handler is installed."""
    capture = _capture_handler()
    if capture is None:
        return None
    try:
        result = capture()
    except Exception as exc:
        return f"ERROR: window capture failed: {exc}"
    if result is None:
        return None
    png, width, height = result
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = SCREENSHOT_DIR / f"window_{stamp}.png"
    path.write_bytes(png)
    return (
        f"Screenshot saved: {path}\n"
        f"Image: {width}x{height} pixels (AgentBot window only)\n"
        f"DPI: {_dpi_label()}\n"
        "Coordinates for click_coordinates/get_pixel_color are pixels "
        "from this image's top-left."
    )


def screenshot_background(title: str = "", display=None, monitor=None,
                          display_index=None, monitor_index=None,
                          all_displays: bool = False,
                          all_monitors: bool = False) -> str:
    """Capture the AgentBot window, primary display, a chosen one, or all.

    ``display`` / ``monitor`` select 1..N (0 or "all" = every display). An
    inline selector in ``title`` ("@2", "display:2", "@all") also works.
    """
    hide_attempted = False
    try:
        _guard()
        explicit = display
        if explicit is None:
            explicit = monitor
        if explicit is None:
            explicit = display_index
        if explicit is None:
            explicit = monitor_index
        selector = _display_index(explicit) if explicit is not None else None
        if all_displays or all_monitors:
            selector = 0 if selector is None else selector
        title, inline_selector = _extract_capture_selector(title)
        if inline_selector == 0 and title:
            # A string that names a window and every screen at once is a
            # contradiction, and the wide reading is the one that sweeps a second
            # monitor's contents into the shot. The window is what was named, so
            # the capture stays on the display it was asked for; `display=0` says
            # so with an argument instead.
            inline_selector = None
        if selector is None:
            selector = inline_selector

        if not title and selector is None:
            own_window = _capture_own_window()
            if own_window is not None:
                return own_window
        mss_module = _load_mss()  # fail before hiding the window
        hide, _ = _visibility_handlers()
        hide_note = "no GUI handler"
        if hide is not None:
            hide_attempted = True
            try:
                hide()
                hide_note = "hidden"
                time.sleep(SCREENSHOT_SETTLE_SECONDS)
            except Exception as exc:
                hide_note = f"hide failed ({exc})"

        focus_note = "none"
        if title:
            hwnd, label = _focus_window_by_title(title, maximize=True)
            if hwnd or label:
                focus_note = f"focused {label}"
                time.sleep(FOCUS_SETTLE_SECONDS)
            else:
                focus_note = f"not found ({title})"

        _guard()
        SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        path = SCREENSHOT_DIR / f"screen_{stamp}.png"

        with mss_module.mss() as sct:
            raw_monitors = [dict(m) if isinstance(m, dict) else {}
                            for m in sct.monitors]
            chosen, chosen_index = _resolve_monitor_from(
                raw_monitors, 1 if selector is None else selector)
            monitor = chosen
            shot = sct.grab(monitor)
            png = mss_module.tools.to_png(shot.rgb, shot.size)
        path.write_bytes(png)

        if selector is None or chosen_index == 1:
            label = "primary monitor"
            scale = None
        elif chosen_index == 0:
            label = "all displays"
            scale = None
        else:
            label = f"display {chosen_index}"
            scale = _monitor_scale(
                raw_monitors[chosen_index], chosen_index)

        return (
            f"Screenshot saved: {path}\n"
            f"Image: {shot.size[0]}x{shot.size[1]} pixels "
            f"({label} at {monitor['left']},{monitor['top']})\n"
            f"DPI: {_dpi_label(scale)}\n"
            f"GUI: {hide_note}\n"
            f"Focus: {focus_note}\n"
            "Coordinates for click_coordinates/get_pixel_color are pixels "
            "from this image's top-left."
        )
    except AutomationAborted as exc:
        return f"ABORTED: {exc}"
    except OSControlUnavailable as exc:
        return f"ERROR: {exc}"
    except Exception as exc:
        return f"ERROR: screenshot failed: {exc}"
    finally:
        if hide_attempted:
            _, show = _visibility_handlers()
            if show is not None:
                try:
                    show()
                except Exception:
                    pass


def capture_display(index, title: str = "") -> str:
    """Capture one chosen display by index."""
    return screenshot_background(title, display=index)


def capture_all_displays(title: str = "") -> str:
    """Capture the virtual desktop spanning every display."""
    return screenshot_background(title, display=0)


capture_monitor = capture_display
capture_all = capture_all_displays


def click_coordinates(input_str: str, display=None, monitor=None,
                      display_index=None, monitor_index=None) -> str:
    """Hide AgentBot, focus the target app, click, then restore AgentBot.

    Format: "x,y", "x,y | Window title", or a display-prefixed/suffixed
    variant such as "@2 10,20 | Window title". Local coordinates are pixels
    in that display's capture; absolute virtual-desktop coordinates on a
    secondary display also work without a selector.
    """
    hide_attempted = False
    target_hwnd = 0
    target_label = ""
    try:
        _guard()
        x, y, target_title, inline_selector = _parse_click_input_ex(input_str)
        explicit = display
        if explicit is None:
            explicit = monitor
        if explicit is None:
            explicit = display_index
        if explicit is None:
            explicit = monitor_index
        selector = (_display_index(explicit) if explicit is not None
                    else inline_selector)
        raw_monitors = _raw_monitors()
        _, _, absolute_x, absolute_y = _locate_point(
            raw_monitors, x, y, selector)

        hide, _ = _visibility_handlers()
        if hide is not None:
            hide_attempted = True
            try:
                hide()
            except Exception:
                pass
            time.sleep(CLICK_SETTLE_SECONDS)

        _guard()
        target_hwnd, target_label = _activate_target_for_click(
            target_title, absolute_x, absolute_y)

        _guard()
        pyautogui.moveTo(absolute_x, absolute_y, duration=0.1)
        _guard()
        pyautogui.click()
        time.sleep(CLICK_SETTLE_SECONDS)
        target_note = f" Target: {target_label}." if target_label else ""
        return (f"Clicked ({x}, {y}) — absolute screen "
                f"({absolute_x}, {absolute_y}).{target_note}")
    except AutomationAborted as exc:
        return f"ABORTED: {exc}"
    except pyautogui.FailSafeException:
        return "ABORTED: mouse moved to a screen corner (PyAutoGUI failsafe)."
    except OSControlUnavailable as exc:
        return f"ERROR: {exc}"
    except ValueError as exc:
        return f"ERROR: {exc}"
    except Exception as exc:
        return f"ERROR: click failed: {exc}"
    finally:
        if hide_attempted:
            _, show = _visibility_handlers()
            if show is not None:
                try:
                    show()
                except Exception:
                    pass
            # Showing AgentBot can activate it even behind the target; put the
            # clicked app back in front so the next type_text lands there.
            if target_hwnd:
                _activate_hwnd(target_hwnd)


def _focus_window_on_display(display) -> Tuple[int, str]:
    """Best-effort focus of a window on the chosen display for keyboard input."""
    selector = _display_index(display)
    raw_monitors = _raw_monitors()
    monitor, _ = _resolve_monitor_from(raw_monitors, selector)
    center_x = monitor["left"] + monitor["width"] // 2
    center_y = monitor["top"] + monitor["height"] // 2
    try:
        hwnd, label = _window_at_point(center_x, center_y)
    except Exception:
        return 0, ""
    if hwnd:
        try:
            _activate_hwnd(hwnd)
            time.sleep(FOCUS_SETTLE_SECONDS)
        except Exception:
            pass
    return hwnd, label


def hotkey(keys, display=None, monitor=None, display_index=None) -> str:
    """Press a key combination in the focused window, e.g. ["ctrl", "f"]."""
    try:
        _guard()
        if not isinstance(keys, (list, tuple)) or not keys:
            return "ERROR: hotkey needs a non-empty list of keys."
        combo = []
        for key in keys:
            if not isinstance(key, str) or not key.strip():
                return "ERROR: hotkey keys must be non-empty strings."
            combo.append(key.strip().lower())
        target_display = display
        if target_display is None:
            target_display = monitor
        if target_display is None:
            target_display = display_index
        if target_display is not None:
            _focus_window_on_display(target_display)
            _guard()
        pyautogui.hotkey(*combo)
        time.sleep(CLICK_SETTLE_SECONDS)
        return f"Pressed {'+'.join(combo)}."
    except AutomationAborted as exc:
        return f"ABORTED: {exc}"
    except Exception as exc:
        return f"ERROR: hotkey failed: {exc}"


def type_text(text: str, display=None, monitor=None, display_index=None) -> str:
    """Type text into the focused window (ASCII fast path, clipboard Unicode).

    A trailing ``{enter}`` is removed and Enter is pressed after typing. When
    ``display`` is given, a window on that display is focused first.
    """
    try:
        _guard()
        target_display = display
        if target_display is None:
            target_display = monitor
        if target_display is None:
            target_display = display_index
        if target_display is not None:
            _focus_window_on_display(target_display)
            _guard()
        text = "" if text is None else str(text)
        press_enter = text.lower().endswith("{enter}")
        if press_enter:
            text = text[:-len("{enter}")]
        if not text:
            if press_enter:
                _guard()
                pyautogui.press("enter")
                return "Pressed Enter."
            return "ERROR: type_text needs text."
        if len(text) > MAX_TYPE_CHARS:
            return (f"ERROR: text is too long ({len(text)} chars; "
                    f"max {MAX_TYPE_CHARS}).")

        if text.isascii() and not any(c in text for c in "\n\r\t"):
            for start in range(0, len(text), TYPE_CHUNK):
                _guard()
                pyautogui.write(text[start:start + TYPE_CHUNK], interval=0.01)
            if press_enter:
                _guard()
                pyautogui.press("enter")
            suffix = " and pressed Enter" if press_enter else ""
            return f"Typed {len(text)} characters{suffix}."

        # Clipboard paste handles Unicode and newlines; restore the clipboard.
        previous = None
        try:
            previous = pyperclip.paste()
        except Exception:
            pass
        try:
            pyperclip.copy(text)
            _guard()
            pyautogui.hotkey("ctrl", "v")
            time.sleep(0.15)
            if press_enter:
                _guard()
                pyautogui.press("enter")
        finally:
            if previous is not None:
                try:
                    pyperclip.copy(previous)
                except Exception:
                    pass
        suffix = " and pressed Enter" if press_enter else ""
        return f"Pasted {len(text)} characters{suffix} into the focused window."

    except AutomationAborted as exc:
        return f"ABORTED: {exc}"
    except pyautogui.FailSafeException:
        return "ABORTED: mouse moved to a screen corner (PyAutoGUI failsafe)."
    except Exception as exc:
        return f"ERROR: type_text failed: {exc}"


def get_pixel_color(input_str: str, display=None, monitor=None,
                    display_index=None, monitor_index=None) -> str:
    """Return the hex colour at screenshot pixel coordinates. Format: "x,y".

    Optional display selectors (@2 5,6, 5,6 @2, display=2) address another
    display; without one, absolute points on secondary displays fall back.
    """
    try:
        _guard()
        explicit = display
        if explicit is None:
            explicit = monitor
        if explicit is None:
            explicit = display_index
        if explicit is None:
            explicit = monitor_index
        explicit_selector = (_display_index(explicit)
                             if explicit is not None else None)
        x, y, selector = _parse_pixel_input(input_str, explicit_selector)
        raw_monitors = _raw_monitors()
        _, _, absolute_x, absolute_y = _locate_point(
            raw_monitors, x, y, selector)
        mss_module = _load_mss()

        with mss_module.mss() as sct:
            shot = sct.grab({
                "left": absolute_x,
                "top": absolute_y,
                "width": 1,
                "height": 1,
            })
            try:
                red, green, blue = shot.pixel(0, 0)
            except Exception:
                red, green, blue = shot.rgb[0], shot.rgb[1], shot.rgb[2]

        return f"#{red:02X}{green:02X}{blue:02X} at ({x}, {y})"
    except AutomationAborted as exc:
        return f"ABORTED: {exc}"
    except OSControlUnavailable as exc:
        return f"ERROR: {exc}"
    except ValueError as exc:
        return f"ERROR: {exc}"
    except Exception as exc:
        return f"ERROR: pixel read failed: {exc}"
