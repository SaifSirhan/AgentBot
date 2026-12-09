"""Tests for dynamic tool requests when the router allowlist is too small.

Run: python -m unittest tests.test_request_tool -v
"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent


class RequestToolTests(unittest.TestCase):
    def setUp(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        patcher = mock.patch.object(agent, "GROUP_MODE", False)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("_generate_skill_from_turn",):
            p = mock.patch.object(agent, name, return_value="")
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("rag_tool.search_documents", return_value="")
        p.start()
        self.addCleanup(p.stop)

    def run_turn(self, steps, execute=None):
        sequence = iter(steps)
        observed = {}

        def planner(_input, _context):
            action, error = next(sequence)
            return action, error

        def default_execute(action):
            observed["allowed"] = set(
                getattr(agent._ROUTED, "allowed", None) or ())
            observed["prompt"] = getattr(agent._ROUTED, "prompt", None) or ""
            return f"AI: {action.get('input', '')}"

        with mock.patch.object(agent, "get_valid_action", side_effect=planner), \
                mock.patch.object(agent, "execute_tool",
                                  side_effect=execute or default_execute):
            step_log = agent._run_agent_turn_impl("watch a movie", [])
        return step_log, observed

    def test_parse_action_accepts_request_tool_outside_the_allowlist(self):
        agent._ROUTED.allowed = {"chat", "done", "open_app"}
        action, error = agent.parse_action(
            '{"tool": "request_tool", "input": "type_text"}')
        self.assertIsNone(error)
        self.assertEqual(action, {"tool": "request_tool", "input": "type_text"})
        blocked, error = agent.parse_action(
            '{"tool": "read_file", "input": "notes.txt"}')
        self.assertIsNone(blocked)
        self.assertIn("not available this turn", error)

    def test_request_adds_the_tool_for_the_rest_of_the_turn(self):
        step_log, observed = self.run_turn([
            ({"tool": "request_tool", "input": "type_text"}, None),
            ({"tool": "chat", "input": "ok"}, None),
        ])
        # A retired spelling resolves to its cluster before the grant, so the turn
        # is handed the row the model can actually call rather than an unadvertised
        # name the validator would reject on the next step.
        self.assertIn("System: Tool 'input_control' is now available", "\n".join(step_log))
        self.assertIn("input_control", observed["allowed"])
        self.assertNotIn("type_text", observed["allowed"])
        self.assertIn("- input_control:", observed["prompt"])

    def test_request_tool_does_not_execute_a_tool(self):
        calls = []

        def execute(action):
            calls.append(action["tool"])
            return f"AI: {action.get('input', '')}"

        self.run_turn([
            ({"tool": "request_tool", "input": "type_text"}, None),
            ({"tool": "chat", "input": "ok"}, None),
        ], execute=execute)
        self.assertEqual(calls, ["chat"])

    def test_unknown_or_blocked_tool_is_not_added(self):
        step_log, observed = self.run_turn([
            ({"tool": "request_tool", "input": "no_such_tool"}, None),
            ({"tool": "chat", "input": "ok"}, None),
        ])
        self.assertIn("Cannot add unknown tool 'no_such_tool'", "\n".join(step_log))
        self.assertNotIn("no_such_tool", observed["allowed"])

    def test_group_mode_cannot_request_an_unsafe_tool(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            step_log, _ = self.run_turn([
                ({"tool": "request_tool", "input": "read_file"}, None),
                ({"tool": "chat", "input": "ok"}, None),
            ])
        # The grant gate shares the dispatch refusal, so the retired spelling is
        # gone from the message and the surviving cluster name is what the model
        # can act on. `web` is spelled by action because the name alone would
        # advertise a call the next gate refuses.
        log = "\n".join(step_log)
        self.assertIn("Tool 'files' is disabled in group chats", log)
        self.assertNotIn("'read_file'", log)
        self.assertIn("web[search], web[summarize]", log)

    def test_misspelled_tool_is_granted_with_the_canonical_name(self):
        agent._ROUTED.allowed = {"chat", "done"}
        ok, message = agent._grant_requested_tool("web_search")
        self.assertTrue(ok, message)
        self.assertEqual(
            message,
            "ERROR: Tool 'web_search' not found. "
            "Did you mean 'web'? I have granted it.")
        self.assertTrue(agent._tool_allowed("web"))
        # The retired spelling is reachable through the cluster, the typo is not.
        self.assertTrue(agent._tool_allowed("search_web"))
        self.assertFalse(agent._tool_allowed("web_search"))

    def test_typo_and_module_names_map_to_real_catalog_names(self):
        # `weather_news` is the Python module behind two acts, so the suggestion
        # used to land on the `weather` tool. It lands on `info` now: the corrector
        # proposes names the model can actually be granted, and `weather` left that
        # set with the collapse. The retired spelling is still reachable, which is
        # the third assertion and the reason the mapping is not a regression.
        for requested, canonical in (("type_txt", "input_control"),
                                     ("serach_web", "web"),
                                     ("weather_news", "info")):
            with self.subTest(requested=requested):
                agent._clear_turn_route()
                agent._ROUTED.allowed = {"chat", "done"}
                ok, message = agent._grant_requested_tool(requested)
                self.assertTrue(ok, message)
                self.assertIn(f"Did you mean '{canonical}'?", message)
                self.assertTrue(agent._tool_allowed(canonical))
        self.assertTrue(agent._tool_allowed("weather"))

    def test_blocked_suggestion_does_not_claim_a_grant(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            agent._ROUTED.allowed = {"chat", "done"}
            ok, message = agent._grant_requested_tool("execute_pythn")
        self.assertFalse(ok, message)
        # The nested grant carries the canonical name into the shared refusal, so
        # the typo is only named by the did-you-mean clause.
        self.assertIn("Did you mean 'execute_python'?", message)
        self.assertIn("Tool 'execute_python' is disabled in group chats", message)
        self.assertNotIn("I have granted it", message)
        self.assertFalse(agent._tool_allowed("execute_python"))

    def test_misspelled_request_continues_the_turn_with_the_real_tool(self):
        step_log, observed = self.run_turn([
            ({"tool": "request_tool", "input": "web_search"}, None),
            ({"tool": "chat", "input": "ok"}, None),
        ])
        log = "\n".join(step_log)
        self.assertIn("Did you mean 'web'? I have granted it.", log)
        self.assertIn("web", observed["allowed"])
        self.assertNotIn("web_search", observed["allowed"])
        self.assertIn("- web:", observed["prompt"])

    def test_misspelled_grant_updates_the_autonomous_catalog(self):
        agent._ROUTED.allowed = {"chat", "done"}
        agent._ROUTED.autonomous_loop = SimpleNamespace(tools={})
        ok, message = agent._grant_requested_tool("web_search")
        self.assertTrue(ok, message)
        self.assertIn("web", agent._ROUTED.autonomous_loop.tools)
        self.assertNotIn("web_search", agent._ROUTED.autonomous_loop.tools)

    def test_granted_tool_is_then_parseable(self):
        agent._set_turn_route("watch a movie")
        ok, message = agent._grant_requested_tool("type_text")
        self.assertTrue(ok, message)
        self.assertTrue(agent._tool_allowed("type_text"))
        action, error = agent.parse_action(
            '{"tool": "type_text", "input": "hello"}')
        self.assertIsNone(error)
        self.assertEqual(action["tool"], "type_text")


def _native_call(name, arguments, call_id="c0", content=""):
    return ({"role": "assistant", "content": content, "tool_calls": [{
        "id": call_id, "type": "function",
        "function": {"name": name, "arguments": arguments}}]}, None)


def _native_text(content):
    """A reply that answers instead of calling: an empty `tool_calls`, not a
    nameless call, which the guard rejects as its own error."""
    return ({"role": "assistant", "content": content, "tool_calls": []}, None)


class NativeRecoveryTests(unittest.TestCase):
    """Recovery on the native path, which every test above this one bypasses.

    `parse_action` special-cases request_tool, so the JSON fallback recovers even
    when nothing else can. The live turn sends a real `tools` array and reads
    `tool_calls` back, and that path checks a name twice -- against VALID_TOOLS
    and against this turn's allowlist -- neither of which has ever contained
    request_tool, because Ruling A makes it prompt protocol rather than a catalog
    row. So the system prompt can advertise a hatch the guard rejects, and the
    turn ends in "Model produced no usable tool call" instead of recovering.

    §5.1's grant-path bullet asks for exactly this to be confirmed on the native
    path, and §5.3 makes the adversarial version a gate. The assertions are on the
    captured outgoing array, because an allowlist entry or a prompt line is not
    availability -- only the request the provider sees is.
    """

    REQUEST = "capture the screen"

    def setUp(self):
        agent._clear_turn_route()
        agent._clear_copilot_runtime()
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_copilot_runtime)
        self.replies = []
        self.arrays = []
        original_get = agent._cfg.get
        agent._cfg.get = lambda key, default="": {
            "TOOL_ROUTING_MODE": "retrieval", "TOOL_ROUTING_K": "12",
        }.get(key, default)
        self.addCleanup(setattr, agent._cfg, "get", original_get)
        # A ranker that confidently misses: gmail is the tool this turn needs and
        # retrieval does not surface it -- §5.4's first risk, made concrete.
        original_ranker = agent._tool_ranker
        agent._tool_ranker = lambda tools, mode=None: (lambda text, k: ["web"])
        self.addCleanup(setattr, agent, "_tool_ranker", original_ranker)
        for name in ("_generate_skill_from_turn",):
            p = mock.patch.object(agent, name, return_value="")
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("rag_tool.search_documents", return_value="")
        p.start()
        self.addCleanup(p.stop)
        real_native = agent._call_deepseek_native
        agent._call_deepseek_native = self._native
        self.addCleanup(setattr, agent, "_call_deepseek_native", real_native)
        agent._set_turn_route(self.REQUEST)
        agent._ROUTED.native_context = "context"
        agent._ROUTED.transcript = []

    def _native(self, messages, tools, *args, **kwargs):
        self.arrays.append({spec["function"]["name"] for spec in tools})
        if not self.replies:
            raise AssertionError("the model was asked more times than scripted")
        return self.replies.pop(0)

    def test_the_native_array_carries_the_recovery_hatch(self):
        self.replies = [_native_call("web", '{"input": "x"}')]
        action, error = agent.get_valid_action(self.REQUEST, "context")
        self.assertIsNone(error, error)
        self.assertIn("request_tool", self.arrays[-1])
        self.assertNotIn("gmail", self.arrays[-1])

    def test_a_native_request_tool_call_is_not_rejected_as_invalid(self):
        self.replies = [_native_call("request_tool", '{"input": "gmail"}')]
        action, error = agent.get_valid_action(self.REQUEST, "context")
        self.assertEqual(action, {"tool": "request_tool", "input": "gmail"})
        self.assertIsNone(error)
        self.assertEqual(len(self.arrays), 1,
                         "a call the guard accepts must not be retried")

    def test_a_granted_tool_reaches_the_next_native_array(self):
        self.replies = [_native_call("gmail", '{"input": "hi"}')]
        ok, message = agent._grant_requested_tool("gmail")
        self.assertTrue(ok, message)
        action, error = agent.get_valid_action(self.REQUEST, "context")
        self.assertIsNone(error, error)
        # gmail is a cluster, so the arguments travel as an object; what matters
        # here is that the granted row is callable and was advertised.
        self.assertEqual(action["tool"], "gmail")
        self.assertIn("gmail", self.arrays[-1])

    def test_a_pruned_tool_recovers_without_claiming_it_cannot(self):
        # The final reply says "Noted." rather than "Sent." on purpose: a
        # past-tense claim goes to the verification engine, which needs its own
        # execution receipts. This test is about the routing refusal.
        self.replies = [
            _native_call("request_tool", '{"input": "gmail"}'),
            _native_call("gmail", '{"input": "send it"}'),
            _native_text("Noted."),
        ]
        executed = []

        def execute(action):
            executed.append(action["tool"])
            return f"ok: {action['tool']}"

        with mock.patch.object(agent, "execute_tool", side_effect=execute):
            step_log = agent._run_agent_turn_impl(self.REQUEST, [])
        log = "\n".join(step_log)
        self.assertIn("System: Tool 'gmail' is now available", log)
        self.assertIn("gmail", executed)
        for refusal in ("not available this turn", "I can't", "cannot do that",
                        "no usable tool call"):
            self.assertNotIn(refusal, log)

    def test_advertising_the_hatch_does_not_advertise_the_tool(self):
        # A pruned row still must not execute just because request_tool is now in
        # the array. The rejected call costs nothing, the grant is what opens it.
        self.replies = [
            _native_call("gmail", '{"input": "send it"}'),
            _native_call("request_tool", '{"input": "gmail"}'),
            _native_call("gmail", '{"input": "send it"}'),
            _native_text("Noted."),
        ]
        executed = []

        def execute(action):
            executed.append(action["tool"])
            return f"ok: {action['tool']}"

        with mock.patch.object(agent, "execute_tool", side_effect=execute):
            step_log = agent._run_agent_turn_impl(self.REQUEST, [])
        log = "\n".join(step_log)
        self.assertNotIn("gmail", self.arrays[0])
        self.assertIn("gmail", self.arrays[-1])
        self.assertEqual(executed, ["gmail", "chat"], log)
        self.assertNotIn("Action: request_tool(", log)


if __name__ == "__main__":
    unittest.main()
