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
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import native_tools
import tool_registry


class AliasTests(unittest.TestCase):
    def tearDown(self):
        agent._clear_turn_route()

    def test_known_aliases_resolve(self):
        self.assertEqual(tool_registry.resolve_alias("list_files"), "files")
        # `get_status` was the last name-to-name alias and `remember_fact`
        # followed it in the memory collapse; aimed at a retired name either
        # would now stop short of the cluster, so both point at it.
        self.assertEqual(tool_registry.resolve_alias("get_status"), "system")
        self.assertEqual(tool_registry.resolve_alias("remember_fact"), "memory")

    def test_unknown_names_are_unchanged(self):
        # The control was `weather` until the `info` collapse made it an alias, so
        # it now belongs to the leg below instead. `capability_health` is the new
        # control because roadmap §8 keeps that name standalone through step 8, and
        # a real unlisted name is a stronger control than an invented one: it shows
        # the resolver passes through names it knows, not everything it is handed.
        self.assertEqual(tool_registry.resolve_alias("capability_health"),
                         "capability_health")
        self.assertEqual(tool_registry.resolve_alias("definitely_not_a_tool"),
                         "definitely_not_a_tool")

    def test_a_collapsed_read_name_is_now_an_alias(self):
        # Recorded here, not only in the cluster's own suite: this file is where the
        # alias idiom is documented, and `weather` used to be its pass-through
        # control. The act rides in the value, which no pre-collapse row needed.
        self.assertEqual(tool_registry.resolve_alias("weather"), "info")
        self.assertEqual(tool_registry.ALIASES["weather"], ("info", "weather"))

    def test_alias_dispatch_uses_the_canonical_schema(self):
        alias = agent._execute_tool_impl({"tool": "list_files", "input": 123})
        cluster = agent._execute_tool_impl({"tool": "files", "input": 123})
        self.assertIn("Invalid input for files", alias)
        self.assertEqual(alias, cluster)

    def test_dispatch_logs_alias_use_to_stderr(self):
        err = io.StringIO()
        with redirect_stderr(err):
            agent._execute_tool_impl({"tool": "list_files", "input": 123})
        self.assertIn("list_files", err.getvalue())
        self.assertIn("files", err.getvalue())

    def test_granting_an_alias_grants_the_canonical_name(self):
        agent._clear_turn_route()
        agent._ROUTED.allowed = set()
        ok, detail = agent._grant_requested_tool("list_files")
        self.assertTrue(ok, detail)
        self.assertIn("files", agent._ROUTED.allowed)
        self.assertNotIn("list_files", agent._ROUTED.allowed)

    def test_native_calls_accept_an_alias(self):
        message = {"tool_calls": [{"id": "c1", "function": {
            "name": "list_files", "arguments": json.dumps({"input": "x"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=agent.VALID_TOOLS,
            object_input_tools=agent.OBJECT_INPUT_TOOLS,
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        self.assertEqual(actions[0]["tool"], "files")
        # A cluster alias has to travel with its action: the retired name is the
        # only thing that knows which of the ten actions was meant, and the
        # cluster schema requires an action.
        self.assertEqual(actions[0]["input"].get("action"), "find")

    def test_a_native_alias_call_reaches_the_cluster_handler(self):
        message = {"tool_calls": [{"id": "c1", "function": {
            "name": "read_file", "arguments": json.dumps({"input": "notes.txt"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=agent.VALID_TOOLS,
            object_input_tools=agent.OBJECT_INPUT_TOOLS,
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        with mock.patch.object(agent, "read_file",
                               side_effect=lambda path: f"read:{path}"):
            result = agent._execute_tool_impl(actions[0])
        self.assertEqual(result, "read:notes.txt")



if __name__ == "__main__":
    unittest.main()
