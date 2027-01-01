"""Tests for os_control.py using fake MSS/PyAutoGUI surfaces.

No real screen capture, mouse movement, or typing occurs.

Run: python -m pytest tests/test_os_control.py -v
Or:  python tests/test_os_control.py
"""
import ctypes
import re
import shutil
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import os_control as oc


class FakeShot:
    def __init__(self, size=(100, 50), pixel=(1, 2, 3)):
        self.size = size
        self._pixel = pixel
        self.rgb = b"\x00\x00\x00\x00" * (size[0] * size[1])

    def pixel(self, x, y):
        return self._pixel


class FakeSCT:
    def __init__(self, shot):
        self.shot = shot
        self.monitors = [
            {},
            {"left": 0, "top": 0, "width": 100, "height": 50},
        ]
        self.grabs = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def grab(self, monitor):
        self.grabs.append(dict(monitor))
        return self.shot


class FakeMSSModule:
    def __init__(self):
        self.sct = FakeSCT(FakeShot())
        self.tools = types.SimpleNamespace(
            to_png=lambda rgb, size: b"PNG:" + str(size).encode())

    def mss(self):
        return self.sct


class OSControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="os_control_"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake_mss = FakeMSSModule()

        self.patches = [
            mock.patch.object(oc, "_load_mss", return_value=self.fake_mss),
            mock.patch.object(oc, "SCREENSHOT_DIR", self.tmp),
        ]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

        self.focus_calls = []
        self.real_activate_target = oc._activate_target_for_click

        def fake_focus(title, x, y):
            self.focus_calls.append((title, x, y))
            return 0, ""

        patcher = mock.patch.object(
            oc, "_activate_target_for_click", side_effect=fake_focus)
        patcher.start()
        self.addCleanup(patcher.stop)

        oc.set_gui_visibility_handlers(None, None)
        oc.reset_kill_switch()
        with oc._kill_lock:
            oc._kill_callbacks.clear()

    def tearDown(self):
        oc.reset_kill_switch()
        oc.set_gui_visibility_handlers(None, None)
        oc.set_gui_capture_handler(None)
        oc.stop_kill_switch()
        with oc._kill_lock:
            oc._kill_callbacks.clear()

    def mock_gui(self):
        calls = []
        oc.set_gui_visibility_handlers(
            lambda: calls.append("hide"),
            lambda: calls.append("show"),
        )
        return calls

    # ------------------------------------------------------------------
    # DPI / coordinates
    # ------------------------------------------------------------------
    def test_dpi_info(self):
        info = oc.dpi_info()
        self.assertGreaterEqual(info["scale"], 1.0)
        self.assertIn(info["awareness"], (-1, 0, 1, 2))

    def test_click_uses_monitor_offset(self):
        calls = self.mock_gui()
        self.fake_mss.sct.monitors[1] = {
            "left": 100, "top": 50, "width": 100, "height": 50}
        with mock.patch.object(oc.time, "sleep") as sleep, \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click") as click:
            order = mock.Mock()
            order.attach_mock(click, "click")
            order.attach_mock(sleep, "sleep")
            out = oc.click_coordinates("10, 20")

        move.assert_called_once_with(110, 70, duration=0.1)
        click.assert_called_once()
        # One click, then a settle sleep so the UI reacts before the
        # next screenshot. The hide settle happens before the click.
        self.assertEqual(
            [name for name, _, _ in order.mock_calls],
            ["sleep", "click", "sleep"])
        for _, args, kwargs in order.mock_calls:
            if args or kwargs:
                self.assertEqual(
                    (args, kwargs),
                    ((oc.CLICK_SETTLE_SECONDS,), {}))
        self.assertEqual(calls, ["hide", "show"])
        self.assertEqual(self.focus_calls, [("", 110, 70)])
        self.assertIn("Clicked (10, 20)", out)
        self.assertIn("(110, 70)", out)

    def test_click_focuses_named_window_and_restores_it(self):
        calls = self.mock_gui()
        with mock.patch.object(
                oc, "_activate_target_for_click",
                return_value=(123, "YouTube Music")) as focus, \
             mock.patch.object(oc, "_activate_hwnd") as activate, \
             mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo"), \
             mock.patch.object(oc.pyautogui, "click"):
            out = oc.click_coordinates("10,20 | YouTube Music")

        focus.assert_called_once_with("YouTube Music", 10, 20)
        self.assertEqual(calls, ["hide", "show"])
        activate.assert_called_once_with(123)
        self.assertIn("Target: YouTube Music", out)

    def test_click_restores_gui_when_click_fails(self):
        calls = self.mock_gui()
        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo"), \
             mock.patch.object(oc.pyautogui, "click",
                               side_effect=RuntimeError("boom")):
            out = oc.click_coordinates("1,1")

        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertEqual(calls, ["hide", "show"])

    def test_target_focus_prefers_named_window(self):
        class FakeWindow:
            _hWnd = 55
            isMinimized = False
            title = "YouTube Music - Mozilla Firefox"
            activated = False

            def activate(self):
                self.activated = True

        win = FakeWindow()

        class FakeGW:
            @staticmethod
            def getWindowsWithTitle(_title):
                return [win]

        with mock.patch.object(oc, "_load_pygetwindow", return_value=FakeGW), \
             mock.patch.object(oc, "_window_process_id", return_value=999), \
             mock.patch.object(oc, "_activate_hwnd") as activate, \
             mock.patch.object(oc.time, "sleep"):
            hwnd, label = self.real_activate_target("YouTube Music", 0, 0)

        self.assertTrue(win.activated)
        self.assertEqual(hwnd, 55)
        self.assertIn("YouTube Music", label)
        activate.assert_called_once_with(55, maximize=False)

    def test_target_focus_falls_back_to_window_under_point(self):
        with mock.patch.object(
                oc, "_window_at_point", return_value=(321, "External App")) as at, \
             mock.patch.object(oc, "_activate_hwnd", return_value=True) as activate:
            hwnd, label = self.real_activate_target("", 10, 20)

        at.assert_called_once_with(10, 20)
        activate.assert_called_once_with(321)
        self.assertEqual((hwnd, label), (321, "External App"))

    def test_click_rejects_bad_coordinates(self):
        with mock.patch.object(oc.pyautogui, "moveTo") as move:
            for value in ("abc", "10", "1,2,3", "-1,0", "100,0", "0,50"):
                out = oc.click_coordinates(value)
                self.assertTrue(out.startswith("ERROR:"), (value, out))
        move.assert_not_called()

    def test_hotkey_presses_combo_and_settles(self):
        with mock.patch.object(oc.pyautogui, "hotkey") as hotkey, \
             mock.patch.object(oc.time, "sleep") as sleep:
            out = oc.hotkey(["CTRL", " f "])

        hotkey.assert_called_once_with("ctrl", "f")
        sleep.assert_called_once_with(oc.CLICK_SETTLE_SECONDS)
        self.assertIn("ctrl+f", out)

    def test_hotkey_rejects_bad_keys(self):
        with mock.patch.object(oc.pyautogui, "hotkey") as hotkey:
            for keys in ("ctrl+f", [], [1], [""], [None], None):
                out = oc.hotkey(keys)
                self.assertTrue(out.startswith("ERROR:"), (keys, out))
        hotkey.assert_not_called()

    def test_hotkey_respects_kill_switch(self):
        oc.trigger_kill_switch()
        with mock.patch.object(oc.pyautogui, "hotkey") as hotkey:
            out = oc.hotkey(["ctrl", "f"])

        self.assertTrue(out.startswith("ABORTED:"), out)
        hotkey.assert_not_called()

    def test_failsafe_reports_aborted(self):
        with mock.patch.object(oc.pyautogui, "moveTo",
                               side_effect=oc.pyautogui.FailSafeException):
            out = oc.click_coordinates("1,1")
        self.assertTrue(out.startswith("ABORTED:"), out)
        self.assertIn("failsafe", out.lower())

    # ------------------------------------------------------------------
    # Screenshot
    # ------------------------------------------------------------------
    def test_screenshot_hides_restores_and_saves_png(self):
        calls = self.mock_gui()
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background()

        self.assertEqual(calls, ["hide", "show"])
        self.assertIn("GUI: hidden", out)
        self.assertIn("Image: 100x50", out)
        self.assertIn("DPI:", out)
        match = re.search(r"Screenshot saved: (.+)", out)
        self.assertIsNotNone(match, out)
        path = Path(match.group(1))
        self.assertTrue(path.exists())
        self.assertEqual(path.read_bytes(), b"PNG:(100, 50)")
        self.assertEqual(self.fake_mss.sct.grabs[0]["width"], 100)

    def test_no_title_captures_the_agentbot_window_not_the_desktop(self):
        """Self-inspection used to hide the GUI and grab the monitor, so the
        agent saw its own desktop instead of its own window."""
        calls = self.mock_gui()
        captured = []

        def capture():
            captured.append("capture")
            return b"PNG:WINDOW", 640, 480

        oc.set_gui_capture_handler(capture)
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background()

        self.assertEqual(captured, ["capture"])
        self.assertEqual(calls, [], "the GUI was hidden for a self-capture")
        self.assertEqual(self.fake_mss.sct.grabs, [], "the monitor was grabbed")
        self.assertIn("Image: 640x480", out)
        self.assertIn("AgentBot window", out)
        match = re.search(r"Screenshot saved: (.+)", out)
        self.assertEqual(Path(match.group(1)).read_bytes(), b"PNG:WINDOW")

    def test_named_window_still_uses_the_monitor_capture(self):
        calls = self.mock_gui()
        oc.set_gui_capture_handler(
            lambda: self.fail("a named target must not take the window path"))
        with mock.patch.object(oc, "_focus_window_by_title",
                               return_value=(1234, "Stremio")):
            with mock.patch.object(oc.time, "sleep"):
                out = oc.screenshot_background("Stremio")

        self.assertEqual(calls, ["hide", "show"])
        self.assertIn("focused Stremio", out)

    def test_screenshot_focuses_named_window_before_capture(self):
        calls = self.mock_gui()
        with mock.patch.object(
                oc, "_focus_window_by_title",
                return_value=(77, "Stremio")) as focus, \
             mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background("Stremio")

        focus.assert_called_once_with("Stremio", maximize=True)
        self.assertIn("Focus: focused Stremio", out)
        self.assertEqual(calls, ["hide", "show"])

    def test_focus_maximizes_before_activating(self):
        class FakeWindow:
            _hWnd = 88
            isMinimized = False
            title = "Qoder IDE"
            events = []

            def activate(self):
                self.events.append("activate")

            def maximize(self):
                self.events.append("maximize")

        win = FakeWindow()

        class FakeGW:
            @staticmethod
            def getWindowsWithTitle(_title):
                return [win]

        with mock.patch.object(oc, "_load_pygetwindow", return_value=FakeGW), \
             mock.patch.object(oc, "_window_process_id", return_value=999), \
             mock.patch.object(oc, "_activate_hwnd") as activate, \
             mock.patch.object(oc.time, "sleep"):
            hwnd, _ = oc._focus_window_by_title("Qoder IDE", maximize=True)

        self.assertEqual(hwnd, 88)
        self.assertEqual(win.events, ["maximize", "activate"])
        activate.assert_called_once_with(88, maximize=True)

    def test_focus_does_not_maximize_by_default(self):
        class FakeWindow:
            _hWnd = 99
            isMinimized = False
            title = "Stremio"

            def activate(self):
                pass

            def maximize(self):
                raise AssertionError("must not maximize without the flag")

        class FakeGW:
            @staticmethod
            def getWindowsWithTitle(_title):
                return [FakeWindow()]

        with mock.patch.object(oc, "_load_pygetwindow", return_value=FakeGW), \
             mock.patch.object(oc, "_window_process_id", return_value=999), \
             mock.patch.object(oc, "_activate_hwnd") as activate, \
             mock.patch.object(oc.time, "sleep"):
            hwnd, _ = oc._focus_window_by_title("Stremio")

        self.assertEqual(hwnd, 99)
        activate.assert_called_once_with(99, maximize=False)

    def test_screenshot_reports_missing_window(self):
        with mock.patch.object(
                oc, "_focus_window_by_title", return_value=(0, "")), \
             mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background("Nope")

        self.assertIn("Focus: not found (Nope)", out)

    def test_focus_window_restores_minimized_window(self):
        class FakeWindow:
            _hWnd = 55
            isMinimized = True
            title = "Stremio"
            restored = False
            activated = False

            def restore(self):
                self.restored = True

            def activate(self):
                self.activated = True

        win = FakeWindow()

        class FakeGW:
            @staticmethod
            def getWindowsWithTitle(_title):
                return [win]

        with mock.patch.object(oc, "_load_pygetwindow", return_value=FakeGW), \
             mock.patch.object(oc, "_window_process_id", return_value=999), \
             mock.patch.object(oc, "_activate_hwnd") as activate, \
             mock.patch.object(oc.time, "sleep"):
            hwnd, label = oc._focus_window_by_title("Stremio")

        self.assertTrue(win.restored)
        self.assertTrue(win.activated)
        self.assertEqual((hwnd, label), (55, "Stremio"))
        activate.assert_called_once_with(55, maximize=False)

    def test_screenshot_abort_still_restores_gui(self):
        calls = []

        def hide():
            calls.append("hide")
            oc.trigger_kill_switch()

        oc.set_gui_visibility_handlers(hide, lambda: calls.append("show"))
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background()

        self.assertTrue(out.startswith("ABORTED:"), out)
        self.assertEqual(calls, ["hide", "show"])

    def test_screenshot_without_mss_does_not_touch_gui(self):
        calls = self.mock_gui()
        with mock.patch.object(
            oc, "_load_mss",
            side_effect=oc.OSControlUnavailable("mss missing"),
        ):
            out = oc.screenshot_background()

        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("mss missing", out)
        self.assertEqual(calls, [])

    def test_hide_failure_is_reported_but_capture_continues(self):
        calls = []

        def hide():
            calls.append("hide")
            raise RuntimeError("timeout")

        oc.set_gui_visibility_handlers(hide, lambda: calls.append("show"))
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background()

        self.assertIn("GUI: hide failed", out)
        self.assertEqual(calls, ["hide", "show"])

    def test_foreground_window_returns_hwnd(self):
        fake_user32 = mock.Mock()
        fake_user32.GetForegroundWindow.return_value = 321
        with mock.patch.object(oc, "_user32", return_value=fake_user32):
            self.assertEqual(oc.foreground_window(), 321)

    def test_activate_window_uses_activate_hwnd(self):
        with mock.patch.object(oc, "_activate_hwnd", return_value=True) as activate:
            self.assertTrue(oc.activate_window(55, maximize=True))
        activate.assert_called_once_with(55, maximize=True)

    def test_activate_window_respects_kill_switch(self):
        oc.trigger_kill_switch()
        with self.assertRaises(oc.AutomationAborted):
            oc.activate_window(55)

    # ------------------------------------------------------------------
    # Pixel colour
    # ------------------------------------------------------------------
    def test_pixel_color_hex(self):
        self.fake_mss.sct.shot._pixel = (0x12, 0x34, 0xAB)
        with mock.patch.object(oc.pyautogui, "moveTo") as move:
            out = oc.get_pixel_color("5,6")
        self.assertEqual(out, "#1234AB at (5, 6)")
        self.assertEqual(self.fake_mss.sct.grabs[-1],
                         {"left": 5, "top": 6, "width": 1, "height": 1})
        move.assert_not_called()

    def test_pixel_color_bounds(self):
        out = oc.get_pixel_color("100,10")
        self.assertTrue(out.startswith("ERROR:"), out)

    # ------------------------------------------------------------------
    # Typing
    # ------------------------------------------------------------------
    def test_type_ascii_uses_write(self):
        with mock.patch.object(oc.pyautogui, "write") as write:
            out = oc.type_text("hello")
        write.assert_called_once_with("hello", interval=0.01)
        self.assertIn("Typed 5", out)

    def test_type_long_ascii_is_chunked(self):
        with mock.patch.object(oc.pyautogui, "write") as write:
            out = oc.type_text("a" * 100)
        self.assertEqual([c.args[0] for c in write.call_args_list],
                         ["a" * 40, "a" * 40, "a" * 20])
        self.assertIn("Typed 100", out)

    def test_type_unicode_uses_clipboard_and_restores(self):
        copied = []
        with mock.patch.object(oc.pyperclip, "paste", return_value="previous"), \
             mock.patch.object(oc.pyperclip, "copy", side_effect=copied.append), \
             mock.patch.object(oc.pyautogui, "hotkey") as hotkey, \
             mock.patch.object(oc.time, "sleep"):
            out = oc.type_text("h\u00e9llo\nworld")

        self.assertEqual(copied, ["h\u00e9llo\nworld", "previous"])
        hotkey.assert_called_once_with("ctrl", "v")
        self.assertIn("Pasted", out)

    def test_type_rejects_empty_and_oversized(self):
        self.assertTrue(oc.type_text("").startswith("ERROR:"))
        self.assertTrue(oc.type_text("x" * (oc.MAX_TYPE_CHARS + 1)).startswith("ERROR:"))

    def test_type_enter_suffix_presses_enter(self):
        with mock.patch.object(oc.pyautogui, "write") as write, \
             mock.patch.object(oc.pyautogui, "press") as press:
            out = oc.type_text("hello{enter}")
        write.assert_called_once_with("hello", interval=0.01)
        press.assert_called_once_with("enter")
        self.assertIn("pressed Enter", out)

    def test_type_enter_only(self):
        with mock.patch.object(oc.pyautogui, "press") as press:
            out = oc.type_text("{enter}")
        press.assert_called_once_with("enter")
        self.assertEqual(out, "Pressed Enter.")

    # ------------------------------------------------------------------
    # Multi-monitor displays
    # ------------------------------------------------------------------
    def _two_display_setup(self):
        primary = {
            "left": 0, "top": 0, "width": 1920, "height": 1080, "scale": 1.0}
        secondary = {
            "left": -1600, "top": -300, "width": 1600, "height": 900,
            "scale": 1.5}
        union = {
            "left": -1600, "top": -300, "width": 3520, "height": 1380}
        self.fake_mss.sct.monitors = [union, primary, secondary]
        return primary, secondary, union

    def test_list_displays_reports_index_position_size_and_scale(self):
        self._two_display_setup()
        with mock.patch.object(oc, "get_dpi_scale", return_value=1.0):
            displays = oc.list_displays()
        self.assertEqual(displays, [
            {"index": 1, "left": 0, "top": 0, "width": 1920,
             "height": 1080, "scale": 1.0},
            {"index": 2, "left": -1600, "top": -300, "width": 1600,
             "height": 900, "scale": 1.5},
        ])
        self.assertEqual(oc.list_monitors(), displays)
        report = oc.format_displays(displays)
        self.assertIn("[2] 1600x900 at (-1600,-300), 150% scale", report)

    def test_the_secondary_monitor_reports_its_own_dpi_scale(self):
        # The bug this pins: the EnumDisplayMonitors callback was constructed with no
        # function behind it, so the enumeration recorded nothing, the lookup returned
        # 0.0 for every display, and each one fell back to the primary's scale — a
        # 96-DPI second screen reached the model as 125%.
        handles = {(0, 0, 1920, 1080): 0x11, (-1440, 123, 0, 1023): 0x22}
        dpis = {0x11: 120, 0x22: 96}

        def enumerate_monitors(_hmon, _hdc, callback, _data):
            for rect, handle in handles.items():
                found = oc._RECT()
                found.left, found.top, found.right, found.bottom = rect
                callback(handle, 0, ctypes.byref(found), 0)
            return 1

        def get_dpi(handle, _flags, dpi_x, dpi_y):
            dpi_x._obj.value = dpis[handle]
            return 0

        windll = mock.Mock()
        windll.user32.EnumDisplayMonitors.side_effect = enumerate_monitors
        windll.shcore.GetDpiForMonitor.side_effect = get_dpi
        with mock.patch.object(oc.ctypes, "windll", windll):
            self.assertEqual(
                oc._dpi_scale_for_monitor_rect(-1440, 123, 1440, 900), 1.0)
            self.assertEqual(
                oc._dpi_scale_for_monitor_rect(0, 0, 1920, 1080), 1.25)
            # A rect that is no monitor stays unknown; the caller's fallback is
            # correct only when the machine genuinely has nothing to say.
            self.assertEqual(oc._dpi_scale_for_monitor_rect(9999, 9999, 10, 10), 0.0)

    def test_a_monitor_with_no_reported_scale_uses_its_own_win32_scale(self):
        # The mss fixtures above carry a `scale`, so they never reach this path. It is
        # the one a real machine takes, and it must not borrow the primary's number.
        raw = {"left": -1440, "top": 123, "width": 1440, "height": 900}
        with mock.patch.object(oc, "_dpi_scale_for_monitor_rect",
                               return_value=1.0), \
                mock.patch.object(oc, "get_dpi_scale", return_value=1.25):
            self.assertEqual(oc._monitor_scale(raw, 2), 1.0)

    def test_capture_chosen_display_grabs_that_displays_rect(self):
        self._two_display_setup()
        self.fake_mss.sct.shot = FakeShot(size=(1600, 900))
        oc.set_gui_capture_handler(
            lambda: self.fail("a chosen display must not self-capture"))
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background(display=2)

        self.assertEqual(self.fake_mss.sct.grabs[-1], {
            "left": -1600, "top": -300, "width": 1600, "height": 900})
        self.assertIn("Image: 1600x900 pixels (display 2 at -1600,-300)", out)
        self.assertIn("DPI: 150% scale", out)

        with mock.patch.object(oc.time, "sleep"):
            inline = oc.screenshot_background("@2 Stremio")
        self.assertEqual(self.fake_mss.sct.grabs[-1], {
            "left": -1600, "top": -300, "width": 1600, "height": 900})
        self.assertIn("Focus: not found (Stremio)", inline)

    def test_chosen_display_capture_is_the_crop_that_display_holds(self):
        primary, secondary, union = self._two_display_setup()
        shots = {
            (primary["width"], primary["height"]): FakeShot(size=(1920, 1080)),
            (secondary["width"], secondary["height"]): FakeShot(size=(1600, 900)),
            (union["width"], union["height"]): FakeShot(size=(3520, 1380)),
        }
        base = self.fake_mss.sct

        class PerMonitorSCT(FakeSCT):
            def grab(self, monitor):
                self.grabs.append(dict(monitor))
                return shots[(monitor["width"], monitor["height"])]

        per_monitor = PerMonitorSCT(FakeShot())
        per_monitor.monitors = base.monitors
        self.fake_mss.sct = per_monitor

        def saved_bytes(report):
            path = report.splitlines()[0].split("Screenshot saved: ", 1)[1]
            return Path(path).read_bytes()

        with mock.patch.object(oc.time, "sleep"):
            second = oc.screenshot_background("@2")
            second_png = saved_bytes(second)
            first = oc.screenshot_background("@1")
            first_png = saved_bytes(first)
            every = oc.screenshot_background("@all")
            every_png = saved_bytes(every)

        self.assertEqual(second_png, b"PNG:(1600, 900)")
        self.assertEqual(first_png, b"PNG:(1920, 1080)")
        self.assertEqual(every_png, b"PNG:(3520, 1380)")
        self.assertIn("Image: 1600x900 pixels (display 2 at -1600,-300)", second)
        self.assertEqual(per_monitor.grabs, [
            {"left": -1600, "top": -300, "width": 1600, "height": 900},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": -1600, "top": -300, "width": 3520, "height": 1380},
        ])

    def test_capture_all_displays_uses_virtual_desktop_rect(self):
        _, _, union = self._two_display_setup()
        self.fake_mss.sct.shot = FakeShot(size=(3520, 1380))
        with mock.patch.object(oc.time, "sleep"):
            out = oc.capture_all_displays()
        self.assertEqual(self.fake_mss.sct.grabs[-1], union)
        self.assertIn("Image: 3520x1380 pixels (all displays at -1600,-300)",
                      out)

        # Without a supplied monitor[0], the union is computed from displays.
        self.fake_mss.sct.monitors[0] = {}
        with mock.patch.object(oc.time, "sleep"):
            oc.screenshot_background("all")
        self.assertEqual(self.fake_mss.sct.grabs[-1], union)

    def test_click_on_second_display_maps_local_coordinate_onto_it(self):
        self._two_display_setup()
        self.focus_calls.clear()
        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click") as click:
            out = oc.click_coordinates("@2 100,50")

        move.assert_called_once_with(-1500, -250, duration=0.1)
        click.assert_called_once()
        self.assertEqual(self.focus_calls, [("", -1500, -250)])
        self.assertIn("Clicked (100, 50)", out)
        self.assertIn("(-1500, -250)", out)

        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click"):
            oc.click_coordinates("100,50", display=2)
            move.assert_called_once_with(-1500, -250, duration=0.1)

        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click"):
            oc.click_coordinates("100,50 @2")
            move.assert_called_once_with(-1500, -250, duration=0.1)

    def test_another_point_on_the_second_display_maps_to_its_virtual_spot(self):
        self._two_display_setup()
        self.focus_calls.clear()
        with mock.patch.object(oc.time, "sleep"),              mock.patch.object(oc.pyautogui, "moveTo") as move,              mock.patch.object(oc.pyautogui, "click") as click:
            out = oc.click_coordinates("@2 1200,700")

        move.assert_called_once_with(-400, 400, duration=0.1)
        click.assert_called_once()
        self.assertEqual(self.focus_calls, [("", -400, 400)])
        self.assertIn("(-400, 400)", out)

    def test_click_accepts_negative_absolute_second_display_coordinates(self):
        self._two_display_setup()
        self.focus_calls.clear()
        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click"):
            out = oc.click_coordinates("-1500,-250")
        move.assert_called_once_with(-1500, -250, duration=0.1)
        self.assertIn("Clicked (-1500, -250)", out)

    def test_click_rejects_point_outside_the_selected_display(self):
        self._two_display_setup()
        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move:
            out = oc.click_coordinates("@2 2000,10")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("display 2", out)
        move.assert_not_called()

    def test_a_point_on_no_display_is_refused_even_inside_the_all_box(self):
        # "all displays" is a bounding box, and a box is bigger than the screens
        # inside it: absolute (-100, 900) here sits in the step between the two
        # monitors, so a click aimed at it lands on nothing at all.
        self._two_display_setup()
        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click") as click:
            out = oc.click_coordinates("@all 1500,1200")

        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("(-100, 900)", out)
        move.assert_not_called()
        click.assert_not_called()

        # The same point read as a pixel would sample whatever mss returns for
        # blank desktop, which the model then reports as a colour.
        self.fake_mss.sct.grabs.clear()
        out = oc.get_pixel_color("@all 1500,1200")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertEqual(self.fake_mss.sct.grabs, [],
                         "a point on no display must not be sampled")

    def test_a_point_inside_a_real_display_still_passes_in_the_all_box(self):
        # The guard rejects blank desktop, not the "all displays" address form:
        # absolute (-1500, -250) is inside the secondary display.
        self._two_display_setup()
        with mock.patch.object(oc.time, "sleep"), \
             mock.patch.object(oc.pyautogui, "moveTo") as move, \
             mock.patch.object(oc.pyautogui, "click"):
            out = oc.click_coordinates("@all 100,50")
        self.assertIn("Clicked (100, 50)", out)
        move.assert_called_once_with(-1500, -250, duration=0.1)

    def test_a_window_name_cannot_widen_the_capture_to_every_display(self):
        primary, _, union = self._two_display_setup()
        self.fake_mss.sct.shot = FakeShot(size=(1920, 1080))
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background("Stremio | all")

        self.assertEqual(self.fake_mss.sct.grabs[-1], {
            "left": 0, "top": 0, "width": 1920, "height": 1080})
        self.assertIn("(primary monitor at 0,0)", out)

        # Asking with a real argument is still an unmistakable request.
        self.fake_mss.sct.shot = FakeShot(size=(3520, 1380))
        with mock.patch.object(oc.time, "sleep"):
            out = oc.screenshot_background("Stremio", display=0)
        self.assertEqual(self.fake_mss.sct.grabs[-1], union)
        self.assertIn("(all displays at -1600,-300)", out)

    def test_pixel_color_on_selected_and_absolute_second_display(self):
        self._two_display_setup()
        self.fake_mss.sct.shot._pixel = (0x12, 0x34, 0xAB)
        out = oc.get_pixel_color("@2 5,6")
        self.assertEqual(out, "#1234AB at (5, 6)")
        self.assertEqual(self.fake_mss.sct.grabs[-1], {
            "left": -1595, "top": -294, "width": 1, "height": 1})

        out = oc.get_pixel_color("-1595,-294")
        self.assertEqual(out, "#1234AB at (-1595, -294)")
        self.assertEqual(self.fake_mss.sct.grabs[-1], {
            "left": -1595, "top": -294, "width": 1, "height": 1})

        out = oc.get_pixel_color("5,6", display=2)
        self.assertEqual(out, "#1234AB at (5, 6)")
        self.assertEqual(self.fake_mss.sct.grabs[-1], {
            "left": -1595, "top": -294, "width": 1, "height": 1})

    def test_keyboard_input_focuses_a_window_on_the_selected_display(self):
        self._two_display_setup()
        with mock.patch.object(oc, "_window_at_point",
                               return_value=(321, "Second App")) as at, \
             mock.patch.object(oc, "_activate_hwnd",
                               return_value=True) as activate, \
             mock.patch.object(oc.pyautogui, "write") as write, \
             mock.patch.object(oc.time, "sleep"):
            out = oc.type_text("hi", display=2)

        at.assert_called_once_with(-800, 150)
        activate.assert_called_once_with(321)
        write.assert_called_once_with("hi", interval=0.01)
        self.assertIn("Typed 2", out)

        with mock.patch.object(oc, "_window_at_point",
                               return_value=(321, "Second App")) as at, \
             mock.patch.object(oc, "_activate_hwnd",
                               return_value=True) as activate, \
             mock.patch.object(oc.pyautogui, "hotkey") as hotkey, \
             mock.patch.object(oc.time, "sleep"):
            out = oc.hotkey(["ctrl", "f"], display=2)
        at.assert_called_once_with(-800, 150)
        activate.assert_called_once_with(321)
        hotkey.assert_called_once_with("ctrl", "f")
        self.assertIn("ctrl+f", out)

    # ------------------------------------------------------------------
    # Kill switch
    # ------------------------------------------------------------------
    def test_kill_switch_blocks_every_tool(self):
        oc.trigger_kill_switch()
        self.assertTrue(oc.screenshot_background().startswith("ABORTED:"))
        self.assertTrue(oc.click_coordinates("1,1").startswith("ABORTED:"))
        self.assertTrue(oc.type_text("hello").startswith("ABORTED:"))
        self.assertTrue(oc.get_pixel_color("1,1").startswith("ABORTED:"))

        oc.reset_kill_switch()
        with mock.patch.object(oc.pyautogui, "moveTo"), \
             mock.patch.object(oc.pyautogui, "click"):
            self.assertIn("Clicked", oc.click_coordinates("1,1"))

    def test_kill_callbacks_fire(self):
        called = []
        callback = lambda: called.append("stop")
        oc.add_kill_callback(callback)
        oc.add_kill_callback(callback)  # deduplicated by identity
        oc.trigger_kill_switch()
        self.assertEqual(called, ["stop"])

    def test_watcher_starts_and_stops(self):
        self.assertTrue(oc.ensure_kill_switch())
        self.assertTrue(oc.ensure_kill_switch())  # idempotent
        oc.stop_kill_switch()
        self.assertIsNone(oc._kill_thread)


if __name__ == "__main__":
    unittest.main(verbosity=2)
