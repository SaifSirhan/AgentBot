"""The step line must name a cluster call's action (spec §14 item 14).

`Action: <tool>(<input>) -> Result: <output>` is a trace contract with four
consumers: the eval recorder, the skill generator, the native replay back into
`message.tool_calls`, and the GUI. While ten names existed, the tool *was* the
action; after a collapse the line said `files` for a read and for a write.

Run: python -m unittest tests.test_step_line -v
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

import agent  # noqa: E402
import native_tools  # noqa: E402

READ_LINE = r"Action: files[read](C:\notes\memo.txt) -> Result: 3 lines"
OLD_LINE = "Action: read_file(memo.txt) -> Result: 3 lines"
PLAIN_LINE = "Action: weather(Kuala Lumpur) -> Result: 31C"


class StepHeadFormatTests(unittest.TestCase):
    def test_a_cluster_head_carries_the_action(self):
        self.assertEqual(
            native_tools.step_head("files", {"action": "read", "input": "x"}),
            "files[read]")

    def test_a_retired_name_head_carries_the_resolved_action(self):
        self.assertEqual(
            native_tools.step_head("read_file", {"input": "x"}),
            "read_file[read]")

    def test_a_nested_cluster_payload_carries_the_action(self):
        self.assertEqual(
            native_tools.step_head("files", {"input": {"action": "write"}}),
            "files[write]")

    def test_a_tool_that_is_not_a_cluster_stays_bare(self):
        # `capability_health` is the exemplar because roadmap §8 keeps it standalone
        # through step 8: the previous carrier was `weather`, which the `info`
        # collapse turned into a retired spelling, and a retired spelling renders
        # `weather[weather]` (the leg above) rather than staying bare.
        self.assertEqual(
            native_tools.step_head("capability_health", {"input": "list"}),
            "capability_health")

    def test_a_cluster_call_with_no_action_stays_bare(self):
        self.assertEqual(native_tools.step_head("files", {"input": "x"}),
                         "files")

    def test_the_reply_line_is_never_annotated(self):
        # The GUI and the bridges locate the reply by `Action: chat(`.
        self.assertEqual(
            native_tools.step_head("chat", {"action": "say", "input": "hi"}),
            "chat")


class ParseActionLineTests(unittest.TestCase):
    def test_parses_the_annotated_form(self):
        parsed = native_tools.parse_action_line(READ_LINE)
        self.assertEqual(parsed["tool"], "files")
        self.assertEqual(parsed["action"], "read")
        self.assertEqual(parsed["input"], r"C:\notes\memo.txt")
        self.assertEqual(parsed["result"], "3 lines")

    def test_parses_a_line_written_before_the_action_was_recorded(self):
        parsed = native_tools.parse_action_line(OLD_LINE)
        self.assertEqual(parsed["tool"], "read_file")
        self.assertIsNone(parsed["action"])
        self.assertEqual(parsed["input"], "memo.txt")

    def test_input_may_hold_parentheses_and_brackets(self):
        line = r"Action: files[find](C:\a(b)[c].txt,p1) -> Result: 2 hits"
        parsed = native_tools.parse_action_line(line)
        self.assertEqual(parsed["action"], "find")
        self.assertEqual(parsed["input"], r"C:\a(b)[c].txt,p1")

    def test_an_empty_input_still_parses(self):
        parsed = native_tools.parse_action_line("Action: beep() -> Result: ok")
        self.assertEqual(parsed["tool"], "beep")
        self.assertEqual(parsed["input"], "")

    def test_chat_and_done_are_not_action_lines_for_the_tool_path(self):
        self.assertIsNone(native_tools.parse_action_line(
            "Action: chat(hi) -> Result: AI: hi"))
        self.assertIsNone(native_tools.parse_action_line("Done: finished"))
        self.assertIsNone(native_tools.parse_action_line("nonsense"))


class NativeReplayTests(unittest.TestCase):
    def test_replay_asks_for_the_cluster_with_its_action(self):
        messages = native_tools.messages_from_transcript([READ_LINE])
        call = messages[0]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "files")
        self.assertEqual(json_loads(call["function"]["arguments"]),
                         {"action": "read", "input": r"C:\notes\memo.txt"})

    def test_replay_of_a_pre_action_line_is_unchanged(self):
        messages = native_tools.messages_from_transcript([OLD_LINE])
        call = messages[0]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "read_file")
        self.assertEqual(json_loads(call["function"]["arguments"]),
                         {"input": "memo.txt"})

    def test_replay_of_a_plain_tool_is_unchanged(self):
        messages = native_tools.messages_from_transcript([PLAIN_LINE])
        call = messages[0]["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "weather")
        self.assertEqual(json_loads(call["function"]["arguments"]),
                         {"input": "Kuala Lumpur"})


class TurnLoopRenderTests(unittest.TestCase):
    def setUp(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        for patcher in (
                mock.patch.object(agent, "_generate_skill_from_turn",
                                  return_value=""),
                mock.patch("rag_tool.search_documents", return_value=""),
                mock.patch.object(agent.verification_adapter, "build_engine",
                                  return_value=object()),
                mock.patch.object(agent.verification_adapter,
                                  "reply_is_supported", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_turn(self, actions):
        planned = iter(actions)

        def plan(_input, _context):
            return next(planned)

        def execute(action):
            return (f"AI: {action['input']}" if action["tool"] == "chat"
                    else f"result:{action['tool']}")

        with mock.patch.object(agent, "get_valid_action", side_effect=plan), \
                mock.patch.object(agent, "execute_tool", side_effect=execute), \
                mock.patch.object(agent, "ask_llm_direct",
                                  return_value="Fallback reply"):
            return agent._run_agent_turn_impl("go", [])

    def test_a_cluster_call_is_logged_with_its_action(self):
        log = self.run_turn([({"tool": "files", "action": "read",
                               "input": r"C:\notes\memo.txt"}, None),
                             ({"tool": "chat", "input": "done"}, None)])
        self.assertIn(
            f"Action: files[read](C:\\notes\\memo.txt) -> Result: result:files",
            log)

    def test_a_retired_name_is_logged_with_the_resolved_action(self):
        log = self.run_turn([({"tool": "read_file", "input": "memo.txt"}, None),
                             ({"tool": "chat", "input": "done"}, None)])
        self.assertIn("Action: read_file[read](memo.txt) -> Result: "
                      "result:read_file", log)

    def test_a_plain_tool_is_logged_exactly_as_before(self):
        # Carrier moved from `weather` to `capability_health` with the `info`
        # collapse: `weather` is a retired spelling now, so it logs
        # `weather[weather](KL)` (which the smoke for that cluster asserts), and
        # this leg needs a name that was never an alias to be a control at all.
        log = self.run_turn([({"tool": "capability_health", "input": "KL"}, None),
                             ({"tool": "chat", "input": "done"}, None)])
        self.assertIn("Action: capability_health(KL) -> Result: "
                      "result:capability_health", log)

    def test_a_queued_item_is_logged_with_its_action(self):
        log = self.run_turn([({"tool": "files", "input": "x",
                               "_queued_actions": [{"tool": "files",
                                                    "action": "find",
                                                    "input": "p"}]}, None),
                             ({"tool": "chat", "input": "done"}, None)])
        self.assertIn("Action: files[find](p) -> Result: result:files", log)

    def test_the_screen_read_fast_path_is_logged_with_its_action(self):
        log = self.run_turn([({"tool": "screen", "action": "read",
                               "input": ""}, None),
                             ({"tool": "chat", "input": "a window"}, None)])
        self.assertIn("Action: screen[read]() -> Result: result:screen", log)

    def test_a_parallel_batch_item_is_logged_with_its_action(self):
        # Second item moved off `weather` for the same reason as the leg above: a
        # retired spelling is no longer a bare-name control.
        log = self.run_turn([([{"tool": "files", "action": "read",
                               "input": "memo.txt"},
                              {"tool": "capability_health", "input": "KL"}], None),
                            ({"tool": "chat", "input": "done"}, None)])
        self.assertIn("Action: files[read](memo.txt) -> Result: result:files",
                      log)
        self.assertIn("Action: capability_health(KL) -> Result: "
                      "result:capability_health", log)


class SkillSummaryTests(unittest.TestCase):
    """The skill generator rebuilds procedure names from the same head."""

    def prompt_for(self, *calls):
        captured = {}

        def fake_llm(prompt, **_kwargs):
            captured["prompt"] = prompt
            return ""

        with mock.patch.object(agent, "_call_llm", side_effect=fake_llm):
            agent._generate_skill_from_turn("read my memo", list(calls))
        return captured["prompt"]

    def test_the_two_acts_of_one_cluster_are_two_steps(self):
        prompt = self.prompt_for(
            {"tool": "files", "action": "read", "input": "memo.txt"},
            {"tool": "files", "action": "write", "input": "memo.txt|hi"})
        self.assertIn("- files[read]: memo.txt\n- files[write]: memo.txt|hi",
                      prompt)

    def test_a_retired_name_regains_its_action_from_the_alias(self):
        # Not a guess: `read_file` can only ever be a read.
        prompt = self.prompt_for(
            {"tool": "read_file", "action": None, "input": "memo.txt"})
        self.assertIn("- read_file[read]: memo.txt", prompt)

    def test_a_bare_cluster_name_is_still_bare(self):
        prompt = self.prompt_for(
            {"tool": "files", "action": None, "input": "memo.txt"})
        self.assertIn("- files: memo.txt", prompt)


class AutonomousRenderTests(unittest.TestCase):
    """The autonomous replay line, with both transports pinned.

    A retired spelling arrives differently per transport: the text protocol
    reports the name the model wrote (`read_file[read]`), while
    `_autonomous_native_reply` returns what `actions_from_tool_calls` already
    resolved, i.e. the cluster name (`files[read]`). Both must carry an action.
    Neither leg may reach a provider: `_autonomous_native_reply` is stubbed and
    `_call_deepseek_native` raises.
    """

    JUDGE = '{"goal_met": true, "reason": "read memo.txt"}'

    def no_transport(self, *_args, **_kwargs):
        raise AssertionError("the autonomous loop reached the provider")

    def run_goal(self, replies, native):
        planned = iter(list(replies) + [self.JUDGE])

        def text_planner(_prompt):
            return next(planned, self.JUDGE)

        with mock.patch.object(agent, "_autonomous_native_reply",
                               side_effect=native), \
                mock.patch.object(agent, "_call_deepseek_native",
                                  side_effect=self.no_transport), \
                mock.patch.object(agent, "ask_llm_direct",
                                  side_effect=text_planner), \
                mock.patch.object(agent, "execute_tool",
                                  return_value="memo contents"):
            return "\n".join(agent._run_autonomous_goal("read my memo"))

    def test_the_text_protocol_keeps_the_written_name(self):
        log = self.run_goal(
            ['{"tool": "read_file", "args": {"input": "memo.txt"}}', "DONE"],
            lambda *_a: None)
        self.assertIn("Action: read_file[read](autonomous) -> Result: "
                      "memo contents", log)

    def test_the_native_path_reports_the_resolved_cluster(self):
        asked = iter(['{"tool": "files", "args": {"action": "read", '
                      '"input": "memo.txt"}}', "DONE"])
        log = self.run_goal([], lambda *_a: next(asked, "DONE"))
        self.assertIn("Action: files[read](autonomous) -> Result: "
                      "memo contents", log)


class TraceConsumerTests(unittest.TestCase):
    def test_the_trace_parser_reports_tool_action_and_input(self):
        calls = agent._step_log_tool_calls([READ_LINE, "Action: chat(x) -> Result: AI: y"])
        self.assertEqual(calls, [{"tool": "files", "action": "read",
                                  "input": r"C:\notes\memo.txt"}])

    def test_an_old_line_reports_no_action_rather_than_a_wrong_one(self):
        calls = agent._step_log_tool_calls([OLD_LINE])
        self.assertEqual(calls, [{"tool": "read_file", "action": None,
                                  "input": "memo.txt"}])

    def test_a_batch_rejection_is_not_a_tool_call(self):
        self.assertEqual(agent._step_log_tool_calls(
            ["Action: batch([[\"a\", {}]]) -> Result: refused"]), [])


def json_loads(text):
    import json
    return json.loads(text)


if __name__ == "__main__":
    unittest.main()
