"""Regression tests for leaked DeepSeek DSML tool-call markup.

When the prompt is near capacity, DeepSeek sometimes emits its raw DSML tags
instead of the JSON tool call the prompt asks for. parse_action must recover
the call instead of echoing the markup back to the user as chat.

Run: python -m unittest tests.test_dsml_parse -v
"""
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import agent


# Exact leaked reply captured from the 2026-10-27T14-50-52 eval trace
# (provider: deepseek, load_skill for local:stremio).
RAW_DSML_LEAK = (
    '<｜｜DSML｜｜ calls>\n'
    '<｜｜DSML｜｜ invoke name="load_skill">\n'
    '<｜｜DSML｜｜ parameter name="input" string="true">local:stremio</｜｜DSML｜｜ parameter>\n'
    '</｜｜DSML｜｜ invoke>\n'
    '</｜｜DSML｜｜ calls>'
)

# Canonical single-bar spelling, multi-line input (as used by execute_python).
RAW_DSML_MULTILINE = (
    '<｜DSML｜tool_calls>\n'
    '<｜DSML｜invoke name="execute_python">\n'
    '<｜DSML｜parameter name="input" string="true">print("a")\nprint("b")</｜DSML｜parameter>\n'
    '</｜DSML｜invoke>\n'
    '</｜DSML｜tool_calls>'
)


class DsmlParseTests(unittest.TestCase):
    def test_dsml_leak_parses_exact_string(self):
        """The exact leaked string must parse as a load_skill call."""
        action, error = agent.parse_action(RAW_DSML_LEAK)
        self.assertIsNone(error)
        self.assertEqual({"tool": "load_skill", "input": "local:stremio"}, action)

    def test_dsml_leak_multiline_input(self):
        """Single-bar DSML tokens must parse, and multi-line input must survive."""
        action, error = agent.parse_action(RAW_DSML_MULTILINE)
        self.assertIsNone(error)
        self.assertEqual({"tool": "execute_python",
                          "input": 'print("a")\nprint("b")'}, action)

    def test_dsml_unknown_tool_rejected(self):
        """A DSML call naming an unknown tool must not bypass VALID_TOOLS."""
        action, error = agent.parse_action(
            RAW_DSML_LEAK.replace("load_skill", "definitely_not_a_tool"))
        self.assertIsNone(action)
        self.assertTrue(error)


if __name__ == "__main__":
    unittest.main()
