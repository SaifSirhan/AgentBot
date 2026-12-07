"""Agent-level integration tests for the Section 4 browser tool.

Run: python -m pytest tests/test_browser_integration.py -v
Or:  python tests/test_browser_integration.py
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
import browser_agent as b

MAX_PROMPT_TOKENS = 7800


class BrowserToolIntegrationTests(unittest.TestCase):
    def test_browse_is_advertised_once_through_the_web_cluster(self):
        # The collapse leaves `browse_web` dispatchable but unadvertised, so the
        # cluster is the only name the prompt and the manual can offer. Counting
        # the cluster's browse line, not the old name, is what proves the manual
        # did not keep both spellings.
        self.assertIn("browse_web", agent.VALID_TOOLS)
        # Membership in the advertised list, not the substring ", web,": the `skills`
        # collapse removed ten names and added one, which made `web` the last token in
        # the comma-joined row, so it now reads "telegram, web." with no trailing comma.
        # A pin that depended on `web` not being alphabetically last was a positional
        # accident; the list below is the carrier the leg means to test.
        advertised = agent.TOOL_DESCRIPTIONS.split("AVAILABLE TOOLS: ")[1].split(".\n")[0]
        self.assertIn("web", advertised.split(", "))
        self.assertNotIn("browse_web", agent.TOOL_DESCRIPTIONS)
        manual = agent.load_skill_tool("core_tools")
        self.assertNotIn("browse_web", manual)
        self.assertEqual(manual.count('web(action="browse"'), 1)

        i_load = manual.index("load_skill(input)")
        i_browse = manual.index('web(action="browse"')
        i_examples = manual.index("10. EXAMPLES")
        self.assertLess(i_load, i_browse)
        self.assertLess(i_browse, i_examples)

    def test_prompt_budget_after_tool_addition(self):
        prompt = agent._build_plan_prompt("hello", "")
        estimated = len(prompt) / 4
        self.assertLess(
            estimated, MAX_PROMPT_TOKENS,
            f"prompt is {len(prompt)} chars (~{estimated:.0f} tokens)",
        )

    def test_group_mode_blocks_browse_web(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
            self.assertIn(
                "web[browse] and every other web action but search/summarize "
                "(browser control is disabled in groups)", prompt)
            refusal = "'web[browse]' is disabled in group chats"
            retired = agent.execute_tool(
                {"tool": "browse_web", "input": "https://example.com | do it"})
            self.assertIn(refusal, retired)
            cluster = agent.execute_tool(
                {"tool": "web",
                 "input": {"action": "browse",
                           "input": "https://example.com | do it"}})
            self.assertIn(refusal, cluster)

    def test_usage_errors(self):
        self.assertIn("format", agent.browse_web("https://example.com"))
        self.assertIn("both", agent.browse_web(" | do it"))
        self.assertIn("both", agent.browse_web("https://example.com | "))

    def test_disabled_config_reports_clearly(self):
        with mock.patch.object(
            b, "load_settings", return_value=b.BrowserSettings(enabled=False)
        ):
            result = agent.browse_web("https://example.com | do it")
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("disabled", result)

    def test_delegates_to_browser_agent(self):
        settings = b.BrowserSettings(
            enabled=True,
            allowed_origins=frozenset({("https", "example.com", 443)}),
        )
        report = {
            "status": "completed",
            "summary": "Signed in",
            "final_url": "https://example.com/home",
            "steps": 3,
            "evidence": "The page shows the account menu.",
            "actions": ["Step 1: click -> executed"],
            "error": "",
        }
        with mock.patch.object(b, "load_settings", return_value=settings), \
             mock.patch.object(b, "run_task_sync", return_value=report) as run:
            result = agent.browse_web("https://example.com | sign in")

        self.assertIn("BROWSER: completed", result)
        self.assertIn("Signed in", result)
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args, ("https://example.com", "sign in"))
        self.assertIs(kwargs["settings"], settings)
        self.assertTrue(callable(kwargs["planner"]))

    def test_errors_are_surfaced_not_raised(self):
        with mock.patch.object(
            b, "load_settings",
            side_effect=b.BrowserConfigError("bad allowlist"),
        ):
            result = agent.browse_web("https://example.com | do it")
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("bad allowlist", result)

    def test_vision_defaults_off_in_config(self):
        import config
        self.assertIs(config.DEFAULTS["BROWSER_ENABLED"], True)
        self.assertIs(config.DEFAULTS["BROWSER_VISION_ENABLED"], False)
        self.assertEqual(
            config.DEFAULTS["BROWSER_ALLOWED_ORIGINS"],
            "https://example.com,https://quotes.toscrape.com")
        self.assertEqual(config.DEFAULTS["BROWSER_MAX_STEPS"], 15)


if __name__ == "__main__":
    unittest.main(verbosity=2)
