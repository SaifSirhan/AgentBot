"""Agent registry tests for the OS control tools.

Run: python -m pytest tests/test_os_tools_integration.py -v
Or:  python tests/test_os_tools_integration.py
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

# Keep tool-result mood writes out of the user's real AgentMemory.
os.environ.setdefault(
    "AGENTBOT_MOOD_FILE",
    os.path.join(tempfile.gettempdir(), "agentbot_test_mood.json"))
try:
    os.remove(os.environ["AGENTBOT_MOOD_FILE"])
except OSError:
    pass

import agent

OS_TOOLS = (
    "screen",
    "click_coordinates",
    "type_text",
    "get_pixel_color",
)


class OSToolRegistryTests(unittest.TestCase):
    # Three of these names are aliases since the `input_control` cluster, so the
    # advertised row and the manual line belong to the cluster. Each maps to the
    # act that carries its teaching now.
    COLLAPSED = {
        "click_coordinates": "input_control[click] —",
        "type_text": "input_control[type] —",
        "get_pixel_color": "input_control[read_pixel] —",
    }

    def test_tools_registered_once(self):
        import tool_registry
        manual = agent.load_skill_tool("core_tools")
        self.assertIn("input_control", agent.TOOL_DESCRIPTIONS)
        for name in OS_TOOLS:
            self.assertIn(name, agent.VALID_TOOLS, name)
            self.assertNotIn(name, agent.SAFE_GROUP_TOOLS, name)
            carrier = self.COLLAPSED.get(name)
            if carrier is None:
                self.assertIn(name, agent.TOOL_DESCRIPTIONS, name)
                self.assertEqual(manual.count(f"{name}(input)"), 1, name)
            else:
                # "Once" still binds on an alias: exactly one alias row and one
                # manual line for the act, and no advertised row of its own.
                self.assertIn(name, tool_registry.ALIASES, name)
                self.assertNotIn(name, agent.TOOL_DESCRIPTIONS, name)
                self.assertEqual(manual.count(carrier), 1, carrier)

    def test_execute_tool_dispatches(self):
        with mock.patch.object(agent, "screenshot_background",
                               return_value="SHOT") as shot, \
             mock.patch.object(agent, "analyze_screenshot",
                               return_value="VISION") as analyze, \
             mock.patch.object(agent, "click_coordinates",
                               return_value="CLICK") as click, \
             mock.patch.object(agent, "type_text",
                               return_value="TYPE") as typed, \
             mock.patch.object(agent, "get_pixel_color",
                               return_value="COLOR") as color:
            self.assertEqual(agent.execute_tool(
                {"tool": "screenshot_background", "input": "Stremio"}), "SHOT")
            self.assertEqual(agent.execute_tool(
                {"tool": "analyze_screenshot", "input": "Where is Search?"}),
                "VISION")
            self.assertEqual(agent.execute_tool(
                {"tool": "click_coordinates", "input": "10,20"}), "CLICK")
            self.assertEqual(agent.execute_tool(
                {"tool": "type_text", "input": "hello"}), "TYPE")
            self.assertEqual(agent.execute_tool(
                {"tool": "get_pixel_color", "input": "10,20"}), "COLOR")

        shot.assert_called_once_with("Stremio")
        analyze.assert_called_once_with("Where is Search?")
        click.assert_called_once_with("10,20")
        typed.assert_called_once_with("hello")
        color.assert_called_once_with("10,20")

    def test_group_mode_blocks_all_os_tools(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
            # The collapsed cluster is what the blocked list now names.
            self.assertIn("screen", prompt)
            for name in OS_TOOLS:
                out = agent.execute_tool(
                    {"tool": name,
                     "input": "1,1" if name != "screen" else ""})
                self.assertIn("disabled in group chats", out, name)

    def test_prompt_requires_one_approval_for_adaptive_control(self):
        text = agent.load_skill_tool("core_tools")
        flat = " ".join(text.split())
        self.assertIn(
            "When the user asks to operate or complete a multi-step task in "
            "one desktop application, use screen_copilot when available "
            "instead of assembling a raw screenshot/click/type sequence. "
            "It accepts only {\"target\": string, \"goal\": string}. It "
            "displays one plan-level approval in the main chat. Denial or "
            "timeout executes nothing. After approval, the bounded adaptive "
            "sequence may continue without asking again, within five actions.",
            flat,
        )
        self.assertIn(
            "Completed means the planner marked the goal done, not independent "
            "proof that an external effect occurred.", flat)
        self.assertIn("Stop, take a fresh screenshot, and look again.", flat)
        self.assertIn('"x,y | App title"', text)
        self.assertIn('"{enter}" to submit', text)
        self.assertIn(
            "You have a vision model. Use screen to read the screen.", flat)
        self.assertIn("Never ask the user for coordinates.", flat)

    def test_prompt_forbids_raw_control_approval_bypass(self):
        flat = " ".join(agent.load_skill_tool("core_tools").split())
        self.assertIn(
            "Raw tools are for inspection or simple deterministic actions "
            "where approval requirements permit. Never use raw UIA/vision "
            "actions to bypass screen_copilot approval.", flat)
        self.assertIn(
            "Without an interactive approval bridge (headless, Telegram, or "
            "group context), do not attempt multi-step desktop control with "
            "raw tools.", flat)
        self.assertIn(
            'screen_copilot({"target": "Notepad", '
            '"goal": "Open the file menu"})', flat)

    def test_pre_action_rubric_precedes_adaptive_control_rules(self):
        flat = " ".join(agent.load_skill_tool("core_tools").split())
        rubric = (
            "Before executing a click or file modification, ask yourself: "
            "1. Is this the exact app window I want? 2. Is the target "
            "clearly visible? 3. Did the previous click actually do "
            "something? If the answer to any is NO, take a fresh screenshot "
            "before acting.")
        self.assertIn(rubric, flat)
        self.assertLess(flat.index("PRE-ACTION RUBRIC"), flat.index(rubric))
        self.assertLess(
            flat.index(rubric), flat.index("ADAPTIVE DESKTOP CONTROL"))

    def test_fast_path_guard_exempts_screenshots_but_not_clicks(self):
        # The exemption is per action: the cluster's two capture actions are
        # exempt, its write action is not.
        self.assertIn(
            ("screen", "screenshot"), agent.FAST_PATH_GUARD_EXEMPT_TOOLS)
        self.assertIn(
            ("screen", "analyze"), agent.FAST_PATH_GUARD_EXEMPT_TOOLS)
        self.assertNotIn(
            ("screen", "save"), agent.FAST_PATH_GUARD_EXEMPT_TOOLS)
        self.assertNotIn("click_coordinates", agent.FAST_PATH_GUARD_EXEMPT_TOOLS)

    def test_media_stream_is_constrained_to_urls_and_music(self):
        text = " ".join(agent.load_skill_tool("core_tools").split())
        self.assertIn(
            "ONLY use media[stream] for YouTube videos, music, or direct video "
            "URLs. NEVER use it to search for full movies or TV shows.",
            text,
        )

    def test_prompt_budget(self):
        prompt = agent._build_plan_prompt("hello", "")
        self.assertLess(
            len(prompt) / 4, 7800,
            f"prompt is {len(prompt)} chars (~{len(prompt) / 4:.0f} tokens)",
        )

    def test_os_control_import_is_lazy(self):
        # The tool wrappers import os_control on use; agent itself must not
        # require PyAutoGUI/MSS just to build the prompt.
        self.assertFalse(hasattr(agent, "os_control"))


class FakeOSControl:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def screenshot_background(self, title=""):
        self.calls.append(title)
        return self.result


SHOT_OK = (
    "Screenshot saved: C:\\tmp\\screen.png\n"
    "Image: 800x600 pixels (primary monitor at 0,0)\n"
    "DPI: 100% scale, per-monitor-aware\n"
    "GUI: hidden\n"
    "Focus: focused Stremio\n"
    "Coordinates for click_coordinates/get_pixel_color are pixels "
    "from this image's top-left."
)


class ScreenshotVisionTests(unittest.TestCase):
    def test_screenshot_focuses_app_and_auto_describes(self):
        fake = FakeOSControl(SHOT_OK)
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision:
            out = agent.screenshot_background("Stremio")

        self.assertEqual(fake.calls, ["Stremio"])
        self.assertIn("Search - 400,40", out)
        prompt = vision.call_args.args[0]
        self.assertTrue(prompt.startswith("C:\\tmp\\screen.png|"), prompt)
        self.assertIn("800x600", prompt)

    def test_screenshot_accepts_title_before_pipe(self):
        fake = FakeOSControl(SHOT_OK)
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40"):
            agent.screenshot_background("Stremio|where is Search?")

        self.assertEqual(fake.calls, ["Stremio"])

    def test_analyze_screenshot_parses_title_and_question(self):
        fake = FakeOSControl(SHOT_OK)
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision:
            agent.analyze_screenshot("Stremio|Where is the search bar?")

        self.assertEqual(fake.calls, ["Stremio"])
        prompt = vision.call_args.args[0]
        self.assertIn("Where is the search bar?", prompt)
        self.assertIn(agent.VISION_COORDINATE_RULE, prompt)
        self.assertIn("800x600", prompt)

    def test_vision_failure_is_reported_without_coordinates(self):
        fake = FakeOSControl(SHOT_OK)
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="ERROR: no vision key"):
            out = agent.screenshot_background()

        self.assertIn("VISION ERROR: no vision key", out)
        self.assertIn("do not invent coordinates", out)
        self.assertIn("C:\\tmp\\screen.png", out)

    def test_a_dict_input_is_rejected_not_crashed(self):
        """The autonomous spec used to advertise args as "string or object", so
        a dict reached tools that parse "title|question" and raised
        AttributeError: 'dict' object has no attribute 'strip'."""
        for tool in ("analyze_screenshot", "describe_image"):
            with self.subTest(tool=tool):
                out = agent.execute_tool(
                    {"tool": tool, "input": {"path": "shot.png"}})
                self.assertIsInstance(out, str)
                self.assertTrue(out.startswith("ERROR:"), out)

    def test_failed_capture_skips_vision(self):
        fake = FakeOSControl("ABORTED: kill switch is latched")
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image") as vision:
            out = agent.screenshot_background("Stremio")

        self.assertEqual(out, "ABORTED: kill switch is latched")
        vision.assert_not_called()


class DescribeImageBudgetTests(unittest.TestCase):
    def test_vision_request_uses_8192_tokens(self):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as fh:
            fh.write(b"fake-png")
            path = fh.name
        self.addCleanup(os.remove, path)

        response = mock.Mock()
        response.status_code = 200
        response.json.return_value = {
            "choices": [{"message": {"content": "found it"}}]}
        with mock.patch.object(agent, "DEEPSEEK_API_KEY", "test"), \
             mock.patch.object(agent.requests, "post",
                               return_value=response) as post:
            out = agent.describe_image(f"{path}|Where is the button?")

        self.assertEqual(out, "found it")
        self.assertEqual(
            post.call_args.kwargs["json"]["max_tokens"], 8192)


class MultiMonitorAgentRoutingTests(unittest.TestCase):
    def _fake_os_control(self):
        fake = mock.Mock()
        fake.screenshot_background.return_value = SHOT_OK
        fake.type_text.return_value = "Typed 2 characters."
        return fake

    def test_screenshot_selector_splits_display_from_title(self):
        fake = self._fake_os_control()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40"), \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=True):
            # The user said yes on the card, which is what lets display 2 out.
            out = agent.screenshot_background("@2|Stremio")
        fake.screenshot_background.assert_called_once_with("Stremio", display=2)
        self.assertIn("VISION:", out)

    def test_analyze_selector_splits_display_title_and_question(self):
        fake = self._fake_os_control()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=True):
            agent.analyze_screenshot("display:2|Stremio|Where is Search?")
        fake.screenshot_background.assert_called_once_with("Stremio", display=2)
        prompt = vision.call_args.args[0]
        self.assertIn("Where is Search?", prompt)
        self.assertIn(agent.VISION_COORDINATE_RULE, prompt)

    def test_type_selector_splits_display_from_text(self):
        fake = self._fake_os_control()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake):
            out = agent.type_text("@2|hi")
        fake.type_text.assert_called_once_with("hi", display=2)
        self.assertEqual(out, "Typed 2 characters.")

    def test_a_denied_secondary_display_never_reaches_vision(self):
        fake = self._fake_os_control()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False) as ask:
            out = agent.screenshot_background("display:2|Stremio")

        self.assertIn("display 2", ask.call_args.args[0])
        vision.assert_not_called()
        self.assertIn("not approved", out.lower())
        # The capture is still on disk and still named, so the model can say
        # where it is instead of inventing what it shows.
        self.assertIn("C:\\tmp\\screen.png", out)
        self.assertNotIn("VISION:", out)

    def test_an_all_display_capture_is_the_widest_ask_of_all(self):
        fake = self._fake_os_control()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False) as ask:
            out = agent.analyze_screenshot("@all|Stremio|Where is Search?")

        self.assertTrue(ask.called)
        self.assertIn("every display", ask.call_args.args[0])
        vision.assert_not_called()
        self.assertIn("not approved", out.lower())

    def test_the_primary_screen_is_sent_without_asking(self):
        # The gate exists for screens the user never offered. Firing it on the
        # one they always see trains them to approve without reading.
        fake = self._fake_os_control()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval") as ask:
            out = agent.screenshot_background("Stremio")

        ask.assert_not_called()
        vision.assert_called_once()
        self.assertIn("VISION:", out)

        # Naming display 1 out loud is the same screen, not a second one. Without
        # this half the gate asks the user to approve their own desktop.
        fake.reset_mock()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval") as ask:
            agent.screenshot_background("@1|Stremio")
        ask.assert_not_called()
        fake.screenshot_background.assert_called_once_with("Stremio", display=1)
        vision.assert_called_once()

    def test_a_display_named_only_in_the_window_text_still_asks(self):
        # The capture layer reads a display out of the window text as well, so the
        # arguments can name nothing while the shot holds the second screen. Only
        # the report line says what was really grabbed, and the gate has to agree
        # with the image rather than with the request.
        second = SHOT_OK.replace("(primary monitor at 0,0)",
                                 "(display 2 at -1440,123)")
        fake = mock.Mock()
        fake.screenshot_background.return_value = second
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False) as ask:
            out = agent.screenshot_background("Stremio on display 2")

        self.assertTrue(ask.called,
                        "the second screen left without being asked about")
        self.assertIn("display 2", ask.call_args.args[0])
        vision.assert_not_called()
        self.assertIn("not approved", out.lower())

    def test_an_all_display_report_asks_about_every_screen(self):
        # The widest shot is also the one no argument named: a title that reads as
        # every screen reaches this branch, and the card has to say so in the same
        # words the user would use for their whole desktop.
        wide = SHOT_OK.replace("(primary monitor at 0,0)",
                              "(all displays at -1440,0)")
        fake = mock.Mock()
        fake.screenshot_background.return_value = wide
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40") as vision, \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False) as ask:
            out = agent.screenshot_background("Stremio")

        self.assertIn("every display", ask.call_args.args[0])
        vision.assert_not_called()
        self.assertIn("not approved", out.lower())

    def test_a_report_that_names_no_surface_falls_back_to_the_arguments(self):
        # An unreadable report is neither proof of a second screen nor proof of
        # its absence, so the ask follows the request instead of guessing open
        # or shut. Every real capture names its surface; this pins the fallback.
        bare = "Screenshot saved: C:\\tmp\\screen.png\nImage: 800x600 pixels\n"
        fake = mock.Mock()
        fake.screenshot_background.return_value = bare
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40"), \
             mock.patch.object(agent.kali_bus, "request_action_approval") as ask:
            agent.screenshot_background("Stremio")
        ask.assert_not_called()

        fake.reset_mock()
        with mock.patch.object(agent, "_os_control_module",
                               return_value=fake), \
             mock.patch.object(agent, "describe_image",
                               return_value="Search - 400,40"), \
             mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False) as ask:
            agent.screenshot_background("@2|Stremio")
        self.assertIn("display 2", ask.call_args.args[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
