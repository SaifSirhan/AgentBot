"""A call whose action is nested inside a stringified `input` (spec §14 item 84).

Step 9's selection eval found the largest single loss was a reply that picked
the right cluster but spelled the call as
`{"tool": "files", "input": "{\\"action\\": \\"read\\", \\"input\\": \\"notes.txt\\"}"}`.
`action_of` only descended into `input` when that value was already a dict, so
the pair the scorer recorded was `(files, None)` and the pair the dispatcher
built carried no `action` at all: the same choice, written in the second
spelling, scored as a miss and then failed validation.

These tests pin both halves of the ruling. Reading the nested spelling is only
half of it: the object may replace `input` at dispatch **only when the action
it names is one the target cluster declares**, so a nested `{"action":
"teleport"}` still refuses exactly as it did before.

Run: python -m unittest tests.test_nested_envelope -v
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import tool_registry


def _nested(action=None, **fields):
    """A call object flattened into the `input` string the model produces."""
    body = dict(fields)
    if action is not None:
        body["action"] = action
    return json.dumps(body)


class NestedActionIsVisibleTest(unittest.TestCase):
    """`call_action` must report the pair the reply actually asks for."""

    def test_action_nested_in_a_stringified_input_is_reported(self):
        name, action = tool_registry.call_action(
            "files", {"tool": "files", "input": _nested("read", input="notes.txt")})
        self.assertEqual(name, "files")
        self.assertEqual(action, "read")

    def test_action_nested_in_a_stringified_args_is_reported(self):
        name, action = tool_registry.call_action(
            "screen", {"tool": "screen", "args": _nested("read", region="1,2,3,4")})
        self.assertEqual(name, "screen")
        self.assertEqual(action, "read")

    def test_a_nested_object_without_an_action_stays_actionless(self):
        _, action = tool_registry.call_action(
            "files", {"tool": "files", "input": _nested(None, path="x")})
        self.assertIsNone(action)

    def test_prose_input_is_not_mistaken_for_a_nested_call(self):
        # A reply that quotes JSON inside a sentence, or half-quotes it, must
        # not gain an action it never chose.
        for text in ("read notes.txt", "{'action': 'read'}", "{action: read}",
                     "", None, 7, "[]", "{}"):
            with self.subTest(input=text):
                _, action = tool_registry.call_action(
                    "files", {"tool": "files", "input": text})
                self.assertIsNone(action)

    def test_a_sibling_action_still_beats_a_nested_one(self):
        # The text protocol puts `action` beside `tool`. A nested string must
        # not be able to overrule it, the same way it cannot overrule an alias.
        _, action = tool_registry.call_action(
            "files", {"tool": "files", "action": "find",
                      "input": _nested("write", input="x")})
        self.assertEqual(action, "find")


class DeclaredNestedInputTest(unittest.TestCase):
    """The object may only be read when the cluster declares its action."""

    def setUp(self):
        self.spec = agent.TOOL_REGISTRY.get("files")

    def test_a_declared_nested_action_returns_the_call_object(self):
        nested = self.spec.promote_nested_input(
            _nested("read", input="notes.txt"))
        self.assertEqual(nested, {"action": "read", "input": "notes.txt"})

    def test_an_undeclared_nested_action_returns_none(self):
        self.assertIsNone(
            self.spec.promote_nested_input(_nested("teleport", input="x")))

    def test_a_cluster_that_declares_no_action_returns_none(self):
        spec = agent.TOOL_REGISTRY.get("delegate_task")
        self.assertEqual(list(spec._declared_actions()), [])
        self.assertIsNone(spec.promote_nested_input(_nested("read", input="x")))

    def test_a_plain_string_input_returns_none(self):
        self.assertIsNone(self.spec.promote_nested_input("notes.txt"))


class NestedDispatchTest(unittest.TestCase):
    """The handler must receive the nested call's own fields, not the blob."""

    def _run(self, input_text):
        seen = []

        def _read(text):
            seen.append(text)
            return "TEXT"

        with mock.patch.object(agent, "read_file", side_effect=_read):
            result = agent._execute_tool_impl(
                {"tool": "files", "input": input_text})
        return result, seen

    def test_a_declared_nested_action_runs_the_cluster_handler(self):
        result, seen = self._run(_nested("read", input="notes.txt"))
        self.assertEqual(result, "TEXT")
        self.assertEqual(seen, ["notes.txt"])

    def test_an_undeclared_nested_action_is_refused_before_any_handler_runs(self):
        result, seen = self._run(_nested("teleport", input="x"))
        self.assertTrue(str(result).startswith("ERROR:"), result)
        self.assertEqual(seen, [])

    def test_a_nested_call_asking_for_a_write_keeps_the_worse_effect_class(self):
        # Visibility is not permission: if the nested action is read out of a
        # string, the guard has to see the write it asks for.
        payload = {"tool": "files", "input": _nested("write", input="x")}
        _, action = tool_registry.call_action("files", payload)
        self.assertEqual(action, "write")
        spec = agent.TOOL_REGISTRY.get("files")
        self.assertEqual(
            tool_registry.effective_effect_class(spec, payload),
            spec.action_effects["write"])


class GroupModeTest(unittest.TestCase):
    """Group turns are gated on the resolved pair, so the spelling now matters.

    `_group_call_allowed` refuses a call whose action it cannot see, which means
    reading a nested verb also lets a group-safe verb through a door that was
    closed to the same reply written as a flat sibling. These two cases pin that
    the grant follows the action and nothing else.
    """

    def test_a_group_safe_nested_verb_is_allowed_as_its_flat_spelling_is(self):
        flat = {"tool": "web", "action": "search", "input": "kolam"}
        nested = {"tool": "web", "input": _nested("search", input="kolam")}
        self.assertTrue(agent._group_call_allowed("web", flat))
        self.assertEqual(agent._group_call_allowed("web", nested),
                         agent._group_call_allowed("web", flat))

    def test_a_nested_verb_outside_the_group_allowlist_is_still_refused(self):
        self.assertNotIn("open", agent.GROUP_SAFE_ACTIONS["web"])
        self.assertFalse(agent._group_call_allowed(
            "web", {"tool": "web", "input": _nested("open", url="http://x")}))


if __name__ == "__main__":
    unittest.main()
