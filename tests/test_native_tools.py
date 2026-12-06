"""Native function-calling adapter: schemas, tool_calls parsing, transcript.

The agent loop keeps its text contracts (step_log lines, list[str] history);
this module is the translation layer between those and the OpenAI-compatible
shape deepseek-flash expects.
"""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import native_tools  # noqa: E402


class _FakeSpec:
    def __init__(self, name, description, schema):
        self.name = name
        self.description = description
        self.input_schema = schema


class _FakeRegistry:
    def __init__(self, specs=()):
        self._by_name = {s.name: s for s in specs}

    def get(self, name):
        return self._by_name.get(name)


def describe(name):
    return f"{name} does the thing"


class SchemaTests(unittest.TestCase):
    def test_legacy_tools_get_a_single_string_input_property(self):
        specs = native_tools.build_specs(["search_web"], registry=None,
                                         describe=describe)
        self.assertEqual(len(specs), 1)
        fn = specs[0]["function"]
        self.assertEqual(specs[0]["type"], "function")
        self.assertEqual(fn["name"], "search_web")
        params = fn["parameters"]
        self.assertEqual(params["type"], "object")
        self.assertEqual(list(params["properties"]), ["input"])
        self.assertEqual(params["properties"]["input"]["type"], "string")
        self.assertEqual(params["required"], ["input"])
        # Strict: the model may not invent extra arguments.
        self.assertIs(params["additionalProperties"], False)

    def test_registry_schema_is_used_when_one_exists(self):
        registry = _FakeRegistry([_FakeSpec(
            "scratchpad_write", "write a note",
            {"type": "object",
             "properties": {"key": {"type": "string"},
                            "text": {"type": "string"}},
             "required": ["key", "text"]})])
        specs = native_tools.build_specs(["scratchpad_write"], registry, describe)
        params = specs[0]["function"]["parameters"]
        self.assertEqual(sorted(params["properties"]), ["key", "text"])
        self.assertEqual(sorted(params["required"]), ["key", "text"])

    def test_primitive_registry_schemas_are_wrapped_as_input(self):
        """Most registry tools declare a bare string schema. A function's
        parameters must be an object, so the primitive becomes the `input`
        property — otherwise the model gets an unusable shape and sends no
        query at all, which is how search_web failed live."""
        registry = _FakeRegistry([_FakeSpec(
            "search_web", "Search the web",
            {"type": "string", "minLength": 1})])
        params = native_tools.build_specs(["search_web"], registry,
                                          describe)[0]["function"]["parameters"]
        self.assertEqual(params["type"], "object")
        self.assertEqual(params["required"], ["input"])
        self.assertEqual(params["properties"]["input"]["type"], "string")
        self.assertEqual(params["properties"]["input"]["minLength"], 1)
        self.assertIs(params["additionalProperties"], False)

    def test_names_are_sorted_for_a_stable_prefix_cache(self):
        specs = native_tools.build_specs(["web_fetch", "search_web"], None,
                                         describe)
        self.assertEqual([s["function"]["name"] for s in specs],
                         ["search_web", "web_fetch"])

    def test_descriptions_are_never_empty(self):
        specs = native_tools.build_specs(["mystery_tool"], None,
                                         lambda n: "")
        self.assertTrue(specs[0]["function"]["description"].strip())


class ToolCallParsingTests(unittest.TestCase):
    @staticmethod
    def _message(calls):
        return {"role": "assistant", "content": "", "tool_calls": calls}

    @staticmethod
    def _call(call_id, name, arguments):
        return {"id": call_id, "type": "function",
                "function": {"name": name,
                             "arguments": json.dumps(arguments)
                             if isinstance(arguments, dict) else arguments}}

    def test_single_call_becomes_one_action(self):
        message = self._message([self._call("c0", "search_web",
                                            {"input": "deepseek news"})])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"search_web"}, allowed={"search_web"})
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": "search_web",
                                    "input": "deepseek news"}])

    def test_parallel_calls_become_a_batch_list(self):
        message = self._message([
            self._call("c0", "search_web", {"input": "a"}),
            self._call("c1", "web_fetch", {"input": "https://x"}),
        ])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"search_web", "web_fetch"},
            allowed={"search_web", "web_fetch"})
        self.assertEqual(errors, [])
        self.assertEqual([a["tool"] for a in actions],
                         ["search_web", "web_fetch"])

    def test_hallucinated_tool_name_is_rejected_not_executed(self):
        """deepseek-flash accepts any name in a tools array we hand it, and
        can invent one that was never registered."""
        message = self._message([self._call("c0", "delete_everything",
                                            {"input": "x"})])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"search_web"}, allowed={"search_web"})
        self.assertEqual(actions, [])
        self.assertIn("delete_everything", errors[0])

    def test_tool_outside_this_turn_allowlist_is_rejected(self):
        message = self._message([self._call("c0", "run_command",
                                            {"input": "x"})])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"run_command"}, allowed=set())
        self.assertEqual(actions, [])
        self.assertTrue(errors)

    def test_malformed_arguments_json_is_reported_not_raised(self):
        message = self._message([self._call("c0", "search_web", "{not json")])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"search_web"}, allowed={"search_web"})
        self.assertEqual(actions, [])
        self.assertTrue(errors)

    def test_missing_input_key_becomes_an_empty_string(self):
        message = self._message([self._call("c0", "system_status", {})])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"system_status"}, allowed={"system_status"})
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": "system_status", "input": ""}])

    def test_object_input_is_preserved_for_envelope_tools(self):
        message = self._message([self._call("c0", "edit_docx_safe",
                                            {"path": "a.docx", "ops": []})])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"edit_docx_safe"},
            allowed={"edit_docx_safe"},
            object_input_tools={"edit_docx_safe"})
        self.assertEqual(errors, [])
        self.assertEqual(actions[0]["input"], {"path": "a.docx", "ops": []})

    def test_screen_copilot_structured_input_is_preserved(self):
        import agent

        payload = {"target": "Notepad", "goal": "Open the file menu"}
        message = self._message([self._call("c0", "screen_copilot", payload)])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"screen_copilot"},
            allowed={"screen_copilot"},
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": "screen_copilot", "input": payload}])

    def test_delegate_task_structured_input_is_preserved(self):
        """Replaces the retired tool's prompt/goal mapping case.

        `delegate_task` is an object-input tool, so the native path must hand the
        dispatcher the whole dict: dropping a key here would silently discard the
        verification command the model just supplied.
        """
        import agent

        payload = {"task_title": "Ship the widget", "goal": "tests pass",
                   "verify_cmd": "python -m unittest tests.test_widget"}
        message = self._message([self._call("c0", "delegate_task", payload)])
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"delegate_task"}, allowed={"delegate_task"},
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": "delegate_task", "input": payload}])

    def test_no_tool_calls_is_a_plain_reply(self):
        actions, errors = native_tools.actions_from_tool_calls(
            {"role": "assistant", "content": "hello"}, valid_names={"x"},
            allowed={"x"})
        self.assertIsNone(actions)
        self.assertEqual(errors, [])


class TranscriptTests(unittest.TestCase):
    def test_step_log_becomes_assistant_and_tool_messages(self):
        step_log = ["Action: search_web(deepseek) -> Result: 3 results"]
        messages = native_tools.messages_from_transcript(step_log)
        self.assertEqual([m["role"] for m in messages],
                         ["assistant", "tool"])
        assistant = messages[0]
        call = assistant["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "search_web")
        self.assertEqual(json.loads(call["function"]["arguments"]),
                         {"input": "deepseek"})
        tool = messages[1]
        # The API matches a tool message to its call by id.
        self.assertEqual(tool["tool_call_id"], call["id"])
        self.assertEqual(tool["content"], "3 results")

    def test_chat_and_done_lines_become_assistant_text(self):
        step_log = ["Action: chat(hi) -> Result: AI: hello", "Done: bye"]
        messages = native_tools.messages_from_transcript(step_log)
        self.assertEqual([m["role"] for m in messages], ["assistant", "assistant"])
        self.assertEqual(messages[0]["content"], "AI: hello")
        self.assertEqual(messages[1]["content"], "bye")

    def test_system_lines_are_carried_as_user_notes(self):
        step_log = ["System: Tool 'type_text' is now available for this turn."]
        messages = native_tools.messages_from_transcript(step_log)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["role"], "user")
        self.assertIn("type_text", messages[0]["content"])

    def test_ids_are_stable_across_rebuilds(self):
        step_log = ["Action: search_web(a) -> Result: one",
                    "Action: web_fetch(b) -> Result: two"]
        first = native_tools.messages_from_transcript(step_log)
        second = native_tools.messages_from_transcript(step_log)
        self.assertEqual([c["id"] for m in first for c in m.get("tool_calls", [])],
                         [c["id"] for m in second for c in m.get("tool_calls", [])])

    def test_empty_transcript_yields_no_messages(self):
        self.assertEqual(native_tools.messages_from_transcript([]), [])

    def test_result_text_is_truncated_to_the_same_budget_as_the_prompt(self):
        long_output = "x" * (native_tools.MAX_TOOL_MESSAGE_CHARS + 5000)
        step_log = [f"Action: read_file(a) -> Result: {long_output}"]
        messages = native_tools.messages_from_transcript(step_log)
        self.assertLessEqual(len(messages[1]["content"]),
                             native_tools.MAX_TOOL_MESSAGE_CHARS + 64)


class RealRegistrySchemaTests(unittest.TestCase):
    """Every advertisable tool must present a schema the API can enforce."""

    def test_task_cluster_advertises_an_enforceable_action_enum(self):
        import agent

        specs = native_tools.build_specs(
            ["tasks"], agent.TOOL_REGISTRY, agent._router_tool_description)
        params = specs[0]["function"]["parameters"]
        self.assertEqual(params["required"], ["action"])
        self.assertIs(params["additionalProperties"], False)
        self.assertEqual(sorted(params["properties"]["action"]["enum"]),
                         sorted(agent.TASKS_ACTIONS))
        # The five string schemas each pinned one title rule (minLength 1,
        # maxLength 200, or maxLength 0 for the listing). One shared `input`
        # cannot carry ten different rules, so the enforceable part of the
        # contract is now the action enum, and the title rules are checked in
        # code: by tasks_tool for the blank case and by
        # task_ledger.MAX_TITLE_LENGTH for the oversized one.
        self.assertEqual(params["properties"]["input"]["type"], "string")
        for bad in ({"action": "nope"}, {"action": "add", "input": 1},
                    {"action": "add", "input": "x", "title": "y"}):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception):
                    agent.TOOL_REGISTRY.get("tasks").validate(bad)

    def test_every_tool_advertises_a_valid_object_schema(self):
        import agent
        specs = native_tools.build_specs(
            sorted(agent.VALID_TOOLS), agent.TOOL_REGISTRY,
            agent._router_tool_description)
        self.assertGreater(len(specs), 100)
        for spec in specs:
            with self.subTest(tool=spec["function"]["name"]):
                params = spec["function"]["parameters"]
                self.assertEqual(params["type"], "object")
                self.assertIs(params["additionalProperties"], False)
                self.assertTrue(params["properties"],
                                "a tool with no properties cannot be called")
                self.assertTrue(set(params["required"]) <= set(params["properties"]))
                self.assertTrue(spec["function"]["description"].strip())


    def test_every_cluster_that_takes_an_action_takes_an_envelope(self):
        # The invariant `images` violated in step 6: a spec that classifies per act
        # is called as `{"action": ..., "input": ...}`, and
        # `actions_from_tool_calls` only keeps that object for a name listed in
        # `OBJECT_INPUT_TOOLS`. Unlisted, the act is dropped and the dispatcher
        # refuses the call on `required: ["action"]` --- for every native turn, with
        # the text protocol unaffected, so no other leg notices.
        import agent
        missing = [spec.name for spec in agent.TOOL_REGISTRY.specs
                   if getattr(spec, "action_effects", None)
                   and spec.name not in agent.OBJECT_INPUT_TOOLS]
        self.assertEqual(missing, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
