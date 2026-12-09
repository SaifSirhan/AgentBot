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
import tool_registry  # noqa: E402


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


class ToolCallEnvelopeTests(unittest.TestCase):
    """The K=8 sweep's 23 `unformatted` replies were fabricated <tool call> envelopes.

    Every one of the 23 in `2026-12-09T12-03-05_d8304079` (retrieval K=8, the
    arm `main` ships — spec item 110) begins with `<tool`, and none is the
    `name(arg)` shape item 101 blamed. Their payloads are correct; only the
    envelope is invented. `_extract_json_actions` already recovers an object that
    sits alone on its own line — which is why 27 wrapped replies in that same run
    passed — and drops every one that does not: a `</tool call>` glued to the
    closing brace, a whole call on one line, or a name carried in the tag. The
    newline is what decides pass or miss, and that is a parser hole, not a model
    failure.

    Replies below are verbatim from the store (none truncated at
    `evals.RAW_DETAIL_CHARS`) and are the 20 distinct shapes among the 23: three
    replies repeat another verbatim. The expected pairs are what each reply
    *says*, not what its eval case wanted: five of these chose the wrong action
    and stay misses after this fix. `("web", None)` and `("desktop", None)` carry
    the action only inside a free-text input, which is item 84's separate gap.
    """

    ENVELOPES = (
        ('<tool call: info {"action": "weather", "input": "Kuala Lumpur"}</tool call>',
         "info", "weather"),
        ('<tool call: info {"action": "news", "input": "technology|5"}>',
         "info", "news"),
        ('<tool call: desktop[list]', "desktop", "list"),
        ('<tool call: gmail {"action": "search", "input": "Q4 invoice"}',
         "gmail", "search"),
        ('<tool call: desktop {"action":"list","input":""}', "desktop", "list"),
        ('<tool call: screen {"action":"save","input":"C:\\\\Users\\\\USER\\\\Pictures\\\\shot.png"}</tool call>',
         "screen", "save"),
        ('<tool>{"tool": "files", "input": {"action": "mkdir", "input": "C:\\\\Users\\\\USER\\\\Downloads\\\\Archive"}}</tool>',
         "files", "mkdir"),
        ('<tool call: web[google_open] "best laptops 2026"', "web", "google_open"),
        ('<tool call: web[search] "F1 race winner latest Grand Prix 2026"',
         "web", "search"),
        ('<tool call: screen {"action":"read","input":""}', "screen", "read"),
        ('<tool call: screen {"action": "describe"}</tool call>', "screen", "describe"),
        ('<tool call: system[status]', "system", "status"),
        ('<tool call: desktop {"action": "list"}</tool call>', "desktop", "list"),
        ('<tool call: input_control {"action": "click", "input": "450,300"}</tool call>',
         "input_control", "click"),
        ('<tool call: memory[forget]', "memory", "forget"),
        ('<tool call: web[search]>\n{"tool": "web", "input": "search: who won the F1 race"}</tool call>',
         "web", None),
        ('<tool call>\n{"tool": "desktop", "input": "list"}</tool call>',
         "desktop", None),
        ('<tool call: system[open_app] Spotify', "system", "open_app"),
        ('<tool call: memory {"action": "search", "input": "wifi password router"}',
         "memory", "search"),
        ('<tool call: tasks {"action": "todo", "input": "list"}</tool call>',
         "tasks", "todo"),
    )

    def test_stored_envelope_replies_yield_the_call_they_contain(self):
        for raw, tool, action in self.ENVELOPES:
            with self.subTest(reply=raw):
                parsed, error = agent.parse_action(raw)
                self.assertIsNotNone(parsed, f"reply fell through to chat: {error}")
                self.assertNotEqual("chat", (parsed or {}).get("tool"))
                self.assertEqual((tool, action),
                                 tool_registry.call_action(parsed["tool"], parsed),
                                 f"wrong canonical pair for {raw!r}")

    def test_envelope_names_the_tool_a_scanned_line_omits(self):
        # `<tool call: gmail[search]>` above a bare `{"action": ...}` line, read
        # verbatim from run `68ae6e30`. The scan recovers the payload and the tag
        # is the only source of the tool, so a rule that only unwrapped when the
        # scan came up empty would leave this unreadable.
        parsed, error = agent.parse_action(
            '<tool call: gmail[search]>\n'
            '{"action": "search", "input": "Q4 invoice"}')
        self.assertIsNotNone(parsed, f"reply fell through to chat: {error}")
        self.assertEqual(("gmail", "search"),
                         tool_registry.call_action(parsed["tool"], parsed))

    def test_scanned_object_keeping_its_own_tool_beats_the_tag(self):
        # The other half of that rule, and the one reply in the store where an
        # unwrap that ran first changed a working parse to a broken one: the tag
        # says `files read` in prose, the line carries the real nested action.
        parsed, error = agent.parse_action(
            '<tool call: files read>\n'
            '{"tool": "files", "input": '
            '"{\\"action\\": \\"read\\", \\"input\\": \\"notes.txt\\"}"}')
        self.assertIsNotNone(parsed, f"reply fell through to chat: {error}")
        self.assertEqual(("files", "read"),
                         tool_registry.call_action(parsed["tool"], parsed))

    def test_envelope_is_accepted_only_when_it_is_the_whole_reply(self):
        # `_TOOL_TAG_RE`'s rule, kept: a sentence that quotes a call is a
        # sentence. Silently running a tool the model merely mentioned is the
        # failure mode the prompt's "output ONLY" wording exists to prevent.
        for raw in ('I will run <tool call: info {"action": "weather"}> now.',
                    '<tool call: info {"action": "weather"} and then some prose',
                    'Sure. <tool call: memory[forget]>'):
            with self.subTest(reply=raw):
                parsed, _error = agent.parse_action(raw)
                self.assertEqual("chat", (parsed or {}).get("tool"),
                                 f"prose became a call: {raw!r}")

    def test_envelope_naming_an_unknown_tool_is_a_parse_failure(self):
        # Recovering the envelope must not turn a hallucinated name into chat or,
        # worse, into an unvalidated call. Same outcome as `<tool>` today.
        parsed, error = agent.parse_action(
            '<tool call: definitely_not_a_tool {"action": "x"}></tool call>')
        self.assertIsNone(parsed)
        self.assertTrue(error and "valid tool" in error)

    def test_tool_result_blocks_still_reject_before_the_envelope(self):
        # The unwrap runs inside `_extract_json_actions`, which is reached only
        # after `_HALLUCINATED_RESULT_RE`. A claimed result must stay a refusal.
        raw = ('<tool call: info {"action": "weather"}>\n'
               '<tool_result name="info">{"ok": true}</tool_result>')
        parsed, error = agent.parse_action(raw)
        self.assertIsNone(parsed)
        self.assertTrue(error and "tool_result" in error)


if __name__ == "__main__":
    unittest.main()
