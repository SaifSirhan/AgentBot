"""Regression tests for non-JSON tool-call output after the prompt slim-down.

DeepSeek started emitting raw function calls (load_skill("local:stremio")) and
hallucinated tool-result XML (<tool_result name="open_app">) instead of JSON.
parse_action must recover the former and reject the latter.

Run: python -m unittest tests.test_parse_formats -v
"""
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent  # noqa: E402


class ParseFormatTests(unittest.TestCase):
    def test_raw_load_skill_double_quotes(self):
        action, error = agent.parse_action('load_skill("local:stremio")')
        self.assertIsNone(error)
        self.assertEqual({"tool": "load_skill", "input": "local:stremio"}, action)

    def test_raw_load_skill_single_quotes(self):
        action, error = agent.parse_action("load_skill('local:stremio')")
        self.assertIsNone(error)
        self.assertEqual({"tool": "load_skill", "input": "local:stremio"}, action)

    def test_raw_load_skill_with_whitespace_and_escaped_quotes(self):
        action, error = agent.parse_action(
            'I will run load_skill( \\"local:stremio\\" ) now.')
        self.assertIsNone(error)
        self.assertEqual({"tool": "load_skill", "input": "local:stremio"}, action)

    def test_hallucinated_tool_result_is_a_parse_failure(self):
        raw = ('<tool_result name="open_app">\n{"ok": true}\n</tool_result>')
        action, error = agent.parse_action(raw)
        self.assertIsNone(action)
        self.assertTrue(error and "tool_result" in error)

    def test_hallucinated_tool_result_wins_over_valid_json(self):
        raw = ('{"tool": "open_app", "input": "notepad"}\n'
               '<tool_result name="open_app">{"ok": true}</tool_result>')
        action, error = agent.parse_action(raw)
        self.assertIsNone(action)
        self.assertTrue(error)

    def test_valid_json_still_parses(self):
        action, error = agent.parse_action(
            '{"tool": "load_skill", "input": "local:stremio"}')
        self.assertIsNone(error)
        self.assertEqual({"tool": "load_skill", "input": "local:stremio"}, action)

    def test_tool_tag_reply_becomes_a_call(self):
        action, error = agent.parse_action("<tool>system_status</tool>")
        self.assertIsNone(error)
        self.assertEqual({"tool": "system_status", "input": ""}, action)

    def test_tool_tag_with_input_becomes_a_call(self):
        action, error = agent.parse_action(
            "<tool>\nweather\n</tool>\n<input>Kuala Lumpur</input>")
        self.assertIsNone(error)
        self.assertEqual({"tool": "weather", "input": "Kuala Lumpur"}, action)

    def test_tool_tag_surrounded_by_prose_is_chat(self):
        raw = "I could run <tool>weather</tool> now."
        action, error = agent.parse_action(raw)
        self.assertIsNone(error)
        self.assertEqual({"tool": "chat", "input": raw}, action)

    def test_tool_tag_with_unknown_tool_is_a_parse_failure(self):
        action, error = agent.parse_action("<tool>definitely_not_a_tool</tool>")
        self.assertIsNone(action)
        self.assertTrue(error and "valid tool" in error)

    def test_prompt_index_states_the_json_contract(self):
        self.assertIn('To call a tool, you MUST output a valid JSON block: '
                      '{"tool": "tool_name", "input": "tool_input"}.',
                      agent.TOOL_DESCRIPTIONS)
        self.assertIn('Output ONLY valid JSON. NEVER write tool("arg") or XML.',
                      agent.TOOL_DESCRIPTIONS)


if __name__ == "__main__":
    unittest.main()
