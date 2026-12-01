"""Old tool names keep working through the alias layer.

docs/AGENTBOT_CAPABILITY_ROADMAP.md section 3.3: aliases resolve at the
dispatch boundary, when a tool is granted, and when a native call names one,
so stored prompts and macros written against older names still reach the
canonical tool with its own validation.

Run: python -m unittest tests.test_tool_aliases -v
"""
import io
import json
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import native_tools
import tool_registry


class AliasTests(unittest.TestCase):
    def tearDown(self):
        agent._clear_turn_route()

    def test_known_aliases_resolve(self):
        self.assertEqual(tool_registry.resolve_alias("list_files"), "find_files")
        self.assertEqual(tool_registry.resolve_alias("get_status"), "system_status")
        self.assertEqual(tool_registry.resolve_alias("remember_fact"), "remember")

    def test_unknown_names_are_unchanged(self):
        self.assertEqual(tool_registry.resolve_alias("weather"), "weather")

    def test_alias_dispatch_uses_the_canonical_schema(self):
        alias = agent._execute_tool_impl({"tool": "list_files", "input": 123})
        canonical = agent._execute_tool_impl({"tool": "find_files", "input": 123})
        self.assertIn("Invalid input for find_files", alias)
        self.assertEqual(alias, canonical)

    def test_dispatch_logs_alias_use_to_stderr(self):
        err = io.StringIO()
        with redirect_stderr(err):
            agent._execute_tool_impl({"tool": "list_files", "input": 123})
        self.assertIn("list_files", err.getvalue())
        self.assertIn("find_files", err.getvalue())

    def test_granting_an_alias_grants_the_canonical_name(self):
        agent._clear_turn_route()
        agent._ROUTED.allowed = set()
        ok, detail = agent._grant_requested_tool("list_files")
        self.assertTrue(ok, detail)
        self.assertIn("find_files", agent._ROUTED.allowed)
        self.assertNotIn("list_files", agent._ROUTED.allowed)

    def test_native_calls_accept_an_alias(self):
        message = {"tool_calls": [{"id": "c1", "function": {
            "name": "list_files", "arguments": json.dumps({"input": "x"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=agent.VALID_TOOLS,
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        self.assertEqual(actions[0]["tool"], "find_files")


if __name__ == "__main__":
    unittest.main()
