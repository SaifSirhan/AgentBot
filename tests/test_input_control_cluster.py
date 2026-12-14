"""Step 6, cluster 9: the `input_control` namespace collapse (spec §4, §9.18).

Run: python -m unittest tests.test_input_control_cluster -v

Every one of these seven handlers moves the user's real mouse, types into whatever
window has focus, or replays a stored recording of both. So nothing here may call
through to `os_control`, `uia_control`, or `macro_engine`: each dispatch leg patches
the handler at the `agent` level and asserts what the wrapper *asked for*. A collapse
is a routing change; the evidence it needs is which handler the envelope reached with
which argument under which class, never whether the cursor moved.

Two things make this cluster different from the eight before it, and each is tested
rather than assumed:

* Four members had a `ToolSpec` and three had none. The three spec-less legs
  (`get_pixel_color`, `save_macro`, `play_macro`) were reachable only through the
  legacy dispatcher chain, so they arrive with their first schema, effect class,
  timeout and batch verdict here. The collapse is therefore seven renames and three
  first registrations, not seven renames.
* `loop_guard.py` gates its stationary-click rule on the literal name
  `click_coordinates`. Once that name is an alias, a guard built from the literal
  would stop recognizing a click at all, and the rule would go quietly blind instead
  of failing. `GuardTests` is the regression seat for that, and it is the reason this
  file exists before any production edit.
"""
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from tests import _tool_census as _census
import native_tools
import prompt_catalog as pc
import prompt_router
import tool_registry
import verification_adapter as va
from loop_guard import GuardVerdict, LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, BATCH_SIZE_ERROR, InputValidationError,
    MAX_BATCH_ACTIONS, batch_execution_mode, call_action,
    effective_effect_class, effective_is_polling,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"
STREMIO_MANUAL = ROOT / "skills" / "stremio" / "SKILL.md"
OFFICE_MANUAL = ROOT / "skills" / "windows-office" / "SKILL.md"
AGENT_PY = ROOT / "agent.py"

ACTIONS = ("click", "type", "read_pixel", "uia_click", "uia_type",
           "save_macro", "play_macro")

# Every retired name, and the action it must resolve to.
RETIRED = {
    "click_coordinates": "click",
    "type_text": "type",
    "get_pixel_color": "read_pixel",
    "uia_click": "uia_click",
    "uia_type": "uia_type",
    "save_macro": "save_macro",
    "play_macro": "play_macro",
}

# action -> the module-level handler the cluster must reach. For all seven the
# handler keeps the retired tool's own name, which is why the alias table and this
# table can never be confused for each other: one maps a *called* name, the other
# names a *Python* function.
HANDLERS = {
    "click": "click_coordinates",
    "type": "type_text",
    "read_pixel": "get_pixel_color",
    "uia_click": "uia_click",
    "uia_type": "uia_type",
    "save_macro": "save_macro",
    "play_macro": "play_macro",
}

# action -> the class that act keeps. `click` and `type` post real input events and
# `play_macro` replays a recording of them, so all three carry `system[open_app]`'s
# class. The UIA pair only writes into one field of one window, which is what
# `write` already means here. `read_pixel` is the one pure observation, and it was
# already listed as one in `verification_adapter.LEGACY_READ_ONLY_TOOLS`.
EFFECTS = {
    "click": "system_control",
    "type": "system_control",
    "read_pixel": "read_only",
    "uia_click": "write",
    "uia_type": "write",
    "save_macro": "write",
    "play_macro": "system_control",
}

# The shortest input each act can meaningfully take. The four figures are the
# members' own `min_length`s, carried over unchanged: `uia_click` needs `a|b` (3)
# and `uia_type` needs `a|b|` (5); the other five took 1.
MIN_LENGTHS = {
    "click": 1,
    "type": 1,
    "read_pixel": 1,
    "uia_click": 3,
    "uia_type": 5,
    "save_macro": 1,
    "play_macro": 1,
}

SAMPLE = {
    "click": "640,360 | Notepad",
    "type": "hello world",
    "read_pixel": "10,20",
    "uia_click": "Notepad|Edit field",
    "uia_type": "Notepad|Edit field|hello",
    "save_macro": "demo|[{\"action\": \"click\", \"x\": 1, \"y\": 2}]",
    "play_macro": "demo",
}

# Measured against `HEAD` by `scratch/ic_valid_tools_ab.py`, which parses the
# `VALID_TOOLS` literal rather than trusting a carried figure. The `desktop`
# collapse left 132 valid names, 82 alias rows and 48 advertised names. An earlier
# note said 133 for the set: that was the literal's *occurrence* count, and at the
# time `agent.py` spelled `"whitelist"` twice on one line, so the set was one
# smaller than the text. `37c0316` removed that duplicate, so occurrence and
# distinct counts are now the same number (spec §14 item 63, closed).
# Seven members leave the advertised line and one cluster enters it. The three
# totals below are read live, so they also carry the later `images`,
# `security_lab`, `info`, `skills` and `calendar` collapses: 138 valid names,
# 112 alias rows, 24 advertised names.
VALID_TOOLS_BEFORE = 132
VALID_TOOLS_AFTER = 139
ALIASES_BEFORE = 82
ALIASES_AFTER = 112
STATIC_AFTER = 25
# `agent.py` carried 24 ToolSpec declarations; four members had one and three did
# not, so the collapse removes four and adds one. `images` and `security_lab` then
# each added a cluster row of their own, `info` merged the two specs `weather`
# and `news` carried into one, `skills` added a cluster row of its own and the
# Phase 6b `calendar` cluster added one more, so the live AST count is 24.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site.
DECLARATIONS_AFTER = 25


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "input_control", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _flat(name, text=None):
    """A retired spelling, in the flat shape that name always took."""
    return {"tool": name, "input": text if text is not None
            else {"click_coordinates": "640,360", "type_text": "hi",
                  "get_pixel_color": "10,20", "uia_click": "W|E",
                  "uia_type": "W|E|hi", "save_macro": "demo|[]",
                  "play_macro": "demo"}[name]}


def _spec():
    return agent.TOOL_REGISTRY.get("input_control")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _toolspec_sites():
    """Tool declarations by AST, in agent.py and in tools/."""
    return _census.sites()


def _plan_lines(prompt):
    return [l for l in prompt.splitlines() if l.startswith("- ")]


def _stale_tool_mentions(text):
    """Doc text with every *legitimate* retired-name occurrence removed.

    This is the first cluster whose members keep their name verbatim as an
    action: `input_control[uia_click]` and `input_control[save_macro]` are the
    correct spellings, and a plain substring scan cannot tell them from a stale
    `use uia_click` sentence. The three shapes removed are the action forms —
    the bracket, the `"action"` value, and the `test_` identifier the GUI smoke
    carries. Everything left that still spells a retired tool is a real stale
    reference.
    """
    text = re.sub(r"input_control\[[a-z_]+\]", "", text)
    text = re.sub(r'"action":\s*"[a-z_]+"', "", text)
    return re.sub(r"test_[a-z_]+", "", text)


class InputControlRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(agent.TOOL_REGISTRY.get("input_control"))

    def test_the_collapse_adds_exactly_one_declaration(self):
        self.assertEqual(len(_toolspec_sites()), DECLARATIONS_AFTER)

    def test_no_member_is_registered_anymore(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old),
                                  f"{old} must reach the cluster, not a spec")

    def test_the_collapse_adds_exactly_one_valid_name(self):
        self.assertEqual(len(agent.VALID_TOOLS), VALID_TOOLS_AFTER)
        self.assertIn("input_control", agent.VALID_TOOLS)

    def test_the_members_stay_valid_names(self):
        # They stay in VALID_TOOLS on purpose: a recorded prompt, a stored lesson
        # and the eval fixtures all still spell the old names, and every one of
        # them is resolved by `call_action` before it is checked.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, agent.VALID_TOOLS)

    def test_the_cluster_declares_the_worst_member_class(self):
        self.assertEqual(_spec().effect_class, "system_control")

    def test_each_action_keeps_its_own_class(self):
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(_spec(), {"action": action}),
                    effect)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "drag"}),
            "system_control")

    def test_the_pixel_act_is_not_raised_to_the_cluster_class(self):
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "read_pixel"}),
            "read_only")

    def test_the_two_uia_acts_keep_the_write_class(self):
        for action in ("uia_click", "uia_type"):
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(_spec(), {"action": action}),
                    "write")

    def test_the_cluster_reports_no_polling_action(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(
                    effective_is_polling(_spec(), {"action": action}),
                    "a click that repeats is a loop, not a wait")

    def test_the_timeout_is_never_shorter_than_a_member_advertised(self):
        # The four members said 20, 30, 20, 20 and the three spec-less legs said
        # nothing. 45 is the figure `desktop` established for a cluster whose
        # members were dispatcher branches, and `play_macro` is the slowest act in
        # the group: a stored Stremio recording waits between its clicks.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_names_every_action_and_nothing_else(self):
        schema = _spec().input_schema
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(ACTIONS))
        self.assertEqual(sorted(schema["required"]), ["action"])
        # Only the three fields this file pins. A fourth would be a new contract.
        self.assertEqual(sorted(schema["properties"]),
                         ["action", "input", "variables"])
        self.assertFalse(schema["additionalProperties"])

    def test_the_input_field_stays_a_string(self):
        # Four members arrived with `_input_string`, so `input` keeps its type.
        # Leaving it open the way `desktop` did would be a widening: a dict would
        # pass the schema and reach a handler that expects text.
        self.assertEqual(_spec().input_schema["properties"]["input"],
                         {"type": "string"})

    def test_the_variables_field_is_declared(self):
        # `play_macro` fills `{{VAR}}` placeholders, and the manual tells the model
        # to pass that dictionary. An undeclared property would be rejected, which
        # is how a documented capability disappears in a rename.
        self.assertEqual(_spec().input_schema["properties"]["variables"],
                         {"type": "object"})

    def test_a_variables_object_passes_validation(self):
        _spec().validate({"action": "play_macro", "input": "demo",
                          "variables": {"TITLE": "Naruto"}})

    def test_an_unknown_property_is_rejected(self):
        with self.assertRaises(InputValidationError):
            _spec().validate({"action": "click", "input": "1,2",
                              "button": "right"})

    def test_a_non_string_input_is_rejected(self):
        with self.assertRaises(InputValidationError):
            _spec().validate({"action": "click", "input": ["1", "2"]})

    def test_the_description_stays_under_the_native_cap(self):
        self.assertLessEqual(len(_spec().description), 500)

    def test_the_cluster_is_an_object_input_tool(self):
        self.assertIn("input_control", agent.OBJECT_INPUT_TOOLS)

    def test_no_retired_member_is_an_object_input_tool(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.OBJECT_INPUT_TOOLS)

    def test_the_cluster_is_in_the_plan_catalog(self):
        self.assertIn("input_control", agent.TOOL_DESCRIPTIONS)


class InputControlTableTests(unittest.TestCase):
    def test_the_handler_names_all_resolve(self):
        for action, handler in HANDLERS.items():
            with self.subTest(action=action):
                self.assertTrue(callable(getattr(agent, handler)))

    def test_the_action_table_has_seven_members(self):
        self.assertEqual(len(agent.INPUT_CONTROL_ACTIONS), 7)
        self.assertEqual(len(RETIRED), 7)

    def test_the_action_table_and_the_registry_enum_agree(self):
        self.assertEqual(sorted(agent.INPUT_CONTROL_ACTIONS),
                         sorted(_spec().input_schema["properties"]
                                ["action"]["enum"]))

    def test_the_effect_table_covers_the_action_table(self):
        self.assertEqual(sorted(agent.INPUT_CONTROL_ACTION_EFFECTS),
                         sorted(agent.INPUT_CONTROL_ACTIONS))

    def test_the_handler_names_in_the_table_are_agent_attributes(self):
        for action, entry in agent.INPUT_CONTROL_ACTIONS.items():
            with self.subTest(action=action):
                self.assertIn(entry[0], dir(agent))
                self.assertEqual(entry[0], HANDLERS[action])

    def test_the_table_is_the_three_field_shape(self):
        # `desktop` and `media` need a fourth field because one of their acts takes
        # no argument. No act here is argument-free — a handler that received
        # nothing could not click anywhere — so the extra column would be a branch
        # that can never be taken. This cluster is filed with `files` and
        # `documents`: (handler, minimum length, what the input must hold).
        for action, entry in agent.INPUT_CONTROL_ACTIONS.items():
            with self.subTest(action=action):
                self.assertEqual(len(entry), 3)
                self.assertIsInstance(entry[1], int)
                self.assertIsInstance(entry[2], str)

    def test_the_floors_match_the_members(self):
        for action, minimum in MIN_LENGTHS.items():
            with self.subTest(action=action):
                self.assertEqual(agent.INPUT_CONTROL_ACTIONS[action][1],
                                 minimum)

    def test_the_hints_are_not_empty(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(agent.INPUT_CONTROL_ACTIONS[action][2].strip())


class InputControlAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(tool_registry.ALIASES.get(old),
                                 ("input_control", action))

    def test_the_alias_table_grew_by_exactly_the_collapsed_names(self):
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_AFTER)

    def test_no_name_to_name_row_exists(self):
        for value in tool_registry.ALIASES.values():
            self.assertIsInstance(value, tuple)

    def test_call_action_resolves_each_retired_spelling(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old), ("input_control", action))

    def test_call_action_keeps_the_cluster_name_untouched(self):
        self.assertEqual(call_action("input_control"),
                         ("input_control", None))

    def test_call_action_prefers_the_alias_over_a_sibling_action_key(self):
        # `uia_click` is both a retired name and an action of the cluster, so a
        # stray sibling could otherwise pick a second act for one call.
        self.assertEqual(call_action("save_macro",
                                     {"action": "play_macro"}),
                         ("input_control", "save_macro"))

    def test_a_retired_read_name_cannot_be_talked_into_a_write(self):
        self.assertEqual(call_action("get_pixel_color",
                                     {"action": "click"}),
                         ("input_control", "read_pixel"))

    def test_the_cluster_name_is_valid_but_not_an_alias(self):
        self.assertIn("input_control", agent.VALID_TOOLS)
        self.assertNotIn("input_control", tool_registry.ALIASES)


class InputControlDispatchTests(unittest.TestCase):
    def test_each_action_dispatches_to_its_handler(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        return_value=f"reached {action}") as hit:
                    out = agent.execute_tool(_call(action))
                self.assertEqual(out, f"reached {action}")
                self.assertEqual(hit.call_args[0][0], SAMPLE[action])

    def test_a_retired_spelling_runs_the_same_handler(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        return_value=f"reached {action}") as hit:
                    out = agent.execute_tool(_flat(old))
                self.assertEqual(out, f"reached {action}")
                self.assertEqual(hit.call_args[0][0], _flat(old)["input"])

    def test_the_cluster_answer_is_the_handler_answer_verbatim(self):
        with mock.patch.object(agent, "type_text",
                               return_value="Typed 11 chars."):
            self.assertEqual(agent.execute_tool(_call("type")),
                             "Typed 11 chars.")

    def test_the_text_reaches_the_handler_unchanged(self):
        # `{enter}` is a directive the handler owns, and `|` splits a click's
        # window title. A cluster that stripped or re-joined either one would
        # change what the machine does.
        raw = "hello{enter}"
        with mock.patch.object(agent, "type_text",
                               return_value="ok") as hit:
            agent.execute_tool(_call("type", raw))
        self.assertEqual(hit.call_args[0][0], raw)

    def test_the_coordinates_reach_the_handler_as_written(self):
        with mock.patch.object(agent, "click_coordinates",
                               return_value="ok") as hit:
            agent.execute_tool(_call("click", "450,300"))
        self.assertEqual(hit.call_args[0][0], "450,300")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        # Every handler is patched, not one: a retired spelling always resolves to
        # its own known action (the alias outranks a sibling `action` key), so the
        # only way an unknown action can reach the machine is through the cluster.
        # Patching one handler and leaving `type_text` live would really type.
        targets = {name: mock.Mock(return_value="SHOULD NOT RUN")
                   for name in HANDLERS.values()}
        with mock.patch.multiple(agent, **targets):
            out = agent.execute_tool(
                {"tool": "input_control", "action": "drag", "input": "1,2|3,4"})
        self.assertTrue(out.startswith("ERROR:"), out)
        for name, hit in targets.items():
            with self.subTest(handler=name):
                self.assertFalse(hit.called)

    def test_the_unknown_action_refusal_lists_the_seven_actions(self):
        out = agent.execute_tool(_call("hover", "1,2"))
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)
        self.assertNotIn("hover", out.split("ERROR:")[0])

    def test_no_member_reaches_the_legacy_chain(self):
        # Three legs were the only route for `get_pixel_color`, `save_macro` and
        # `play_macro`, and two more duplicated a spec. All five are dead once the
        # name resolves to the cluster, and dead dispatcher branches are the ones
        # that later get "fixed" instead of deleted.
        text = Path(AGENT_PY).read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", text)
                self.assertNotIn(f'tool == "{old}"', text)

    def test_the_handlers_themselves_still_exist(self):
        # The collapse renames the *namespace*, not the functions. Two of the
        # seven handlers are imports (`uia_click`/`uia_type` come from
        # `uia_control.py:52`), so the requirement is the attribute the wrapper
        # looks up in `globals()`, not a `def` in this file.
        for handler in HANDLERS.values():
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(agent, handler)),
                                f"agent.{handler} is not callable")

    def test_the_dispatcher_resolves_its_handler_live(self):
        with mock.patch.object(agent, "click_coordinates",
                               return_value="PATCHED"):
            self.assertEqual(agent.execute_tool(_call("click", "1,2")),
                             "PATCHED")

    def test_a_retired_spelling_still_reaches_its_own_error(self):
        with mock.patch.object(
                agent, "uia_click",
                return_value="ERROR: uia_click needs 'window|element'"):
            out = agent.execute_tool({"tool": "uia_click", "input": "OK"})
        self.assertIn("needs 'window|element'", out)

    def test_a_handler_exception_is_not_rewritten_by_the_cluster(self):
        with mock.patch.object(agent, "type_text",
                               side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                agent.execute_tool(_call("type", "hi"))

    def test_the_pixel_act_reaches_the_pixel_handler(self):
        with mock.patch.object(agent, "get_pixel_color",
                               return_value="#FF0000 at (10, 20)") as hit:
            out = agent.execute_tool(_call("read_pixel", "10,20"))
        self.assertIn("#FF0000", out)
        hit.assert_called_once_with("10,20")


class InputControlVariablesTests(unittest.TestCase):
    """`play_macro` is the one handler that took a second argument."""

    def test_the_cluster_passes_a_variables_object_to_the_handler(self):
        with mock.patch.object(agent, "play_macro",
                               return_value="PLAYED") as hit:
            out = agent.execute_tool({"tool": "input_control", "input": {
                "action": "play_macro", "input": "stremio_search",
                "variables": {"TITLE": "Naruto"}}})
        self.assertEqual(out, "PLAYED")
        hit.assert_called_once_with(
            "stremio_search", {"TITLE": "Naruto"})

    def test_a_retired_flat_call_keeps_its_sibling_variables(self):
        # Manual §"Stremio" told the model to write exactly this shape. If the
        # cluster swallowed it, the macro would type the literal `{{TITLE}}`.
        with mock.patch.object(agent, "play_macro",
                               return_value="PLAYED") as hit:
            out = agent.execute_tool({
                "tool": "play_macro", "input": "stremio_search",
                "variables": {"TITLE": "Naruto"}})
        self.assertEqual(out, "PLAYED")
        hit.assert_called_once_with(
            "stremio_search", {"TITLE": "Naruto"})

    def test_no_variables_passes_none_as_the_handler_already_did(self):
        with mock.patch.object(agent, "play_macro",
                               return_value="PLAYED") as hit:
            agent.execute_tool(_call("play_macro", "demo"))
        hit.assert_called_once_with("demo", None)

    def test_an_inline_variables_string_still_reaches_the_handler(self):
        # The other documented shape: the handler parses `name|{json}` itself.
        with mock.patch.object(agent, "play_macro",
                               return_value="PLAYED") as hit:
            agent.execute_tool(
                _call("play_macro", 'stremio_search|{"TITLE": "Naruto"}'))
        hit.assert_called_once_with(
            'stremio_search|{"TITLE": "Naruto"}', None)

    def test_a_variables_object_is_not_forwarded_to_other_acts(self):
        for action in ("click", "type", "read_pixel", "uia_click",
                       "uia_type", "save_macro"):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        return_value="ok") as hit:
                    agent.execute_tool({"tool": "input_control", "input": {
                        "action": action, "input": SAMPLE[action],
                        "variables": {"TITLE": "Naruto"}}})
                self.assertEqual(len(hit.call_args[0]), 1)


    def test_a_sibling_the_schema_does_not_declare_stays_out_of_the_payload(self):
        # The carry that moves `variables` is gated on the spec's own properties.
        # Ungated it copied *every* sibling into the validated payload, which
        # turned `screen`'s `{"tool": ..., "args": ...}` envelope and
        # `write_file`'s long-ignored `folder` key into `additionalProperties`
        # refusals. A key the cluster never advertised must stay invisible.
        with mock.patch.object(agent, "click_coordinates",
                               return_value="CLICKED") as hit:
            out = agent.execute_tool({"tool": "input_control", "action": "click",
                                      "input": "450,300", "folder": "reports"})
        self.assertEqual(out, "CLICKED")
        hit.assert_called_once_with("450,300")


class InputControlFloorTests(unittest.TestCase):
    def test_each_act_refuses_input_below_its_own_floor(self):
        for action, minimum in MIN_LENGTHS.items():
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        return_value="SHOULD NOT RUN") as hit:
                    out = agent.execute_tool(_call(action, " " * (minimum - 1)
                                                   + "x" * 0))
                    self.assertTrue(out.startswith("ERROR:"), out)
                self.assertFalse(hit.called)

    def test_a_click_at_the_origin_still_passes(self):
        with mock.patch.object(agent, "click_coordinates",
                               return_value="ok") as hit:
            agent.execute_tool(_call("click", "0,0"))
        hit.assert_called_once_with("0,0")

    def test_the_two_uia_acts_keep_their_separator_shape_in_the_hint(self):
        # The members' regexes are gone; the handler is what refuses a missing
        # pipe (`uia_control.py:172`), and the hint is what tells the model the
        # shape before it calls.
        for action in ("uia_click", "uia_type"):
            with self.subTest(action=action):
                self.assertIn("|", agent.INPUT_CONTROL_ACTIONS[action][2])

    def test_a_blank_title_is_refused_under_the_old_spelling_too(self):
        for old in ("click_coordinates", "uia_click", "type_text"):
            with self.subTest(name=old):
                with mock.patch.object(agent, HANDLERS[RETIRED[old]],
                                       return_value="SHOULD NOT RUN") as hit:
                    out = agent.execute_tool({"tool": old, "input": "   "})
                    self.assertTrue(out.startswith("ERROR:"), out)
                self.assertFalse(hit.called)

    def test_the_floor_error_names_the_cluster_not_the_old_function(self):
        out = agent.execute_tool(_call("uia_click", "x"))
        self.assertIn("input_control", out)

    def test_the_pixel_act_needs_coordinates(self):
        out = agent.execute_tool(_call("read_pixel", ""))
        self.assertIn("ERROR:", out)


class InputControlBatchTests(unittest.TestCase):
    def test_two_pixels_batch_in_parallel(self):
        mode, refusal = batch_execution_mode([
            {"tool": "input_control", "action": "read_pixel", "input": "1,1"},
            {"tool": "input_control", "action": "read_pixel", "input": "2,2"},
        ], agent.TOOL_REGISTRY)
        self.assertEqual((mode, refusal), (BATCH_PARALLEL, None))

    def test_a_retired_read_batches_like_the_cluster(self):
        mode, refusal = batch_execution_mode([
            {"tool": "get_pixel_color", "input": "1,1"},
            {"tool": "get_pixel_color", "input": "2,2"},
        ], agent.TOOL_REGISTRY)
        self.assertEqual((mode, refusal), (BATCH_PARALLEL, None))

    def test_a_click_never_batches_as_a_read(self):
        mode, refusal = batch_execution_mode([
            {"tool": "input_control", "action": "read_pixel", "input": "1,1"},
            {"tool": "input_control", "action": "click", "input": "2,2"},
        ], agent.TOOL_REGISTRY)
        self.assertEqual((mode, refusal), (BATCH_SEQUENTIAL, None))

    def test_two_mutations_never_batch_in_parallel(self):
        for pair in (("click", "type"), ("uia_click", "uia_type"),
                     ("play_macro", "click")):
            with self.subTest(pair=pair):
                mode, refusal = batch_execution_mode([
                    {"tool": "input_control", "action": pair[0],
                     "input": SAMPLE[pair[0]]},
                    {"tool": "input_control", "action": pair[1],
                     "input": SAMPLE[pair[1]]},
                ], agent.TOOL_REGISTRY)
                self.assertEqual((mode, refusal), (BATCH_SEQUENTIAL, None))

    def test_two_clicks_are_sequential_even_over_the_old_spellings(self):
        mode, refusal = batch_execution_mode([
            {"tool": "click_coordinates", "input": "1,1"},
            {"tool": "click_coordinates", "input": "1,1"},
        ], agent.TOOL_REGISTRY)
        self.assertEqual((mode, refusal), (BATCH_SEQUENTIAL, None))

    def test_an_input_control_batch_still_respects_the_cap(self):
        actions = [{"tool": "input_control", "action": "read_pixel",
                    "input": "1,1"}] * (MAX_BATCH_ACTIONS + 1)
        mode, refusal = batch_execution_mode(actions, agent.TOOL_REGISTRY)
        self.assertIsNone(mode)
        self.assertEqual(refusal, BATCH_SIZE_ERROR)


class InputControlGroupTests(unittest.TestCase):
    def setUp(self):
        self.previous = agent.GROUP_MODE

    def tearDown(self):
        agent.GROUP_MODE = self.previous

    def test_input_control_is_not_a_group_safe_tool(self):
        self.assertNotIn("input_control", agent.SAFE_GROUP_TOOLS)

    def test_no_retired_spelling_is_group_safe(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)

    def test_every_action_is_refused_in_a_group_turn(self):
        agent.GROUP_MODE = True
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="SHOULD NOT RUN") as hit:
                    out = agent.execute_tool(_call(action))
                    self.assertIn("disabled in group chats", out)
                self.assertFalse(hit.called)

    def test_the_group_permission_resolves_a_retired_spelling(self):
        agent.GROUP_MODE = True
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertFalse(
                    agent._group_call_allowed(old, {"input": SAMPLE[
                        RETIRED[old]]}))

    def test_the_read_act_is_blocked_in_groups_with_the_writes(self):
        # The class move buys `read_pixel` no permission: SAFE_GROUP_TOOLS is a
        # bare-name allowlist and `get_pixel_color` was never on it.
        agent.GROUP_MODE = True
        out = agent.execute_tool(_call("read_pixel", "1,1"))
        self.assertIn("disabled in group chats", out)

    def test_the_group_prompt_names_the_cluster_not_five_old_names(self):
        # The BLOCKED list is a prompt paragraph, not a permission check: it is how
        # the model learns not to try. Five retired names there would teach a
        # spelling that no longer answers, and leave the live one unlisted.
        agent.GROUP_MODE = True
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""),                 mock.patch.object(agent, "get_mood_directive", return_value=""):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn("input_control", prompt)
        self.assertIn("BLOCKED in groups", prompt)
        for old in ("click_coordinates", "type_text", "get_pixel_color",
                    "save_macro", "play_macro"):
            with self.subTest(name=old):
                self.assertNotIn(old, prompt)


class InputControlGuardTests(unittest.TestCase):
    """The regression seat: the stationary-click rule must survive the rename."""

    def _guard(self, **kwargs):
        return LoopGuard(**kwargs)

    def test_the_default_click_target_resolves_to_the_cluster(self):
        # `LoopGuard.CLICK_TOOL` may keep the historical name, but the guard has to
        # file it under the identity the turn actually produces. This is the line
        # that would let the stationary-click rule go blind in silence.
        self.assertEqual(call_action(LoopGuard.CLICK_TOOL),
                         ("input_control", "click"))

    def test_a_stationary_click_cluster_call_blocks(self):
        # This is the whole point of the section. Before the collapse the guard saw
        # the name `click_coordinates`; after it, an unresolved literal would see
        # `input_control` and treat a fourth blind click as a new action.
        #
        # The fourth point is deliberately *near but not equal*: an identical input
        # would be caught by the plain repeat rule, and the test would pass while
        # the radius rule stayed blind. Only a different hash can prove the click
        # was recognized as a click.
        guard = self._guard()
        for _ in range(3):
            guard.record("input_control",
                         {"action": "click", "input": "915,70"}, "clicked")
        self.assertEqual(
            guard.check("input_control",
                        {"action": "click", "input": "915,62"}),
            GuardVerdict.BLOCK)

    def test_a_stationary_click_old_spelling_still_blocks(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("click_coordinates", "915,70", "clicked")
        self.assertEqual(guard.check("click_coordinates", "915,70"),
                         GuardVerdict.BLOCK)

    def test_the_radius_rule_never_fires_on_the_pixel_act(self):
        # The discriminating pair for the leg above: same coordinates, wrong act.
        # If the guard keyed only on the input text, this would block too.
        guard = self._guard()
        for _ in range(3):
            guard.record("input_control",
                         {"action": "read_pixel", "input": "915,70"}, "#FFF")
        self.assertEqual(
            guard.check("input_control",
                        {"action": "read_pixel", "input": "915,62"}),
            GuardVerdict.PASS)

    def test_the_two_spellings_share_one_click_cluster_state(self):
        # A model that alternates between the old name and the new one is still
        # hammering the same pixel, so the streak has to carry across the rename.
        guard = self._guard()
        guard.record("click_coordinates", "915,70", "clicked")
        guard.record("input_control",
                     {"action": "click", "input": "915,71"}, "clicked")
        guard.record("click_coordinates", "915,72", "clicked")
        self.assertEqual(guard.check("input_control",
                                     {"action": "click",
                                      "input": "915,70"}),
                         GuardVerdict.BLOCK)

    def test_a_click_that_moves_across_the_screen_keeps_passing(self):
        guard = self._guard()
        for point in ("100,100", "400,400", "700,700", "900,200"):
            with self.subTest(point=point):
                guard.record("input_control",
                             {"action": "click", "input": point}, "clicked")
                self.assertEqual(
                    guard.check("input_control",
                                {"action": "click", "input": point}),
                    GuardVerdict.PASS)

    def test_a_typed_input_is_not_a_click(self):
        # Only the click act is radius-checked. `type` has no coordinates, so
        # reading its text as a point would invent a streak out of prose.
        guard = self._guard()
        for _ in range(6):
            guard.record("input_control", {"action": "type",
                                           "input": "10,10"}, "typed")
        self.assertEqual(
            guard.check("input_control",
                        {"action": "click", "input": "10,10"}),
            GuardVerdict.PASS)

    def test_a_configured_target_may_name_the_cluster_directly(self):
        guard = self._guard(click_targets=(("input_control", "click"),))
        for _ in range(3):
            guard.record("input_control",
                         {"action": "click", "input": "5,5"}, "clicked")
        self.assertEqual(guard.check("input_control",
                                     {"action": "click", "input": "5,12"}),
                         GuardVerdict.BLOCK)

    def test_a_configured_target_may_name_the_retired_tool(self):
        # A caller that configures the old name still means the same click, so the
        # configured targets are canonicalized the same way the default is.
        guard = self._guard(click_targets=(("click_coordinates",),))
        for _ in range(3):
            guard.record("input_control",
                         {"action": "click", "input": "5,5"}, "clicked")
        self.assertEqual(guard.check("input_control",
                                     {"action": "click", "input": "5,12"}),
                         GuardVerdict.BLOCK)

    def test_the_pixel_act_never_gets_the_click_rule(self):
        guard = self._guard()
        for _ in range(6):
            guard.record("input_control",
                         {"action": "read_pixel", "input": "5,5"}, "#FFF")
        self.assertEqual(guard.check("input_control",
                                     {"action": "read_pixel",
                                      "input": "5,5"}),
                         GuardVerdict.BLOCK,
                         "the repeat rule still applies, the radius rule does not")

    def test_each_action_has_its_own_guard_identity(self):
        ids = {_identity("input_control", "1,1", action)
               for action in ACTIONS}
        self.assertEqual(len(ids), len(ACTIONS))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        self.assertEqual(_identity("click_coordinates", "915,70"),
                         _identity("input_control", "915,70", "click"))

    def test_the_two_spellings_share_a_click_rule_but_not_a_repeat_row(self):
        # The honest asymmetry. The repeat window keys on the payload hash, and a
        # flat "915,70" is not the same object as {"action": "click", ...}, so one
        # click under two spellings is two rows there. The rule that does carry
        # across the rename is the stationary-click rule, because `_point_text`
        # reads the coordinates out of either envelope. The second half proves the
        # window itself is working, so the PASS in the first half is about shape
        # and not a blind guard.
        guard = self._guard(threshold=2)
        guard.record("click_coordinates", "915,70", "clicked")
        self.assertEqual(
            guard.check("input_control",
                        {"action": "click", "input": "915,70"}),
            GuardVerdict.PASS)
        guard.record("click_coordinates", "915,70", "clicked")
        self.assertEqual(guard.check("click_coordinates", "915,70"),
                         GuardVerdict.BLOCK)

    def test_a_click_streak_does_not_shelter_a_type_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("input_control",
                         {"action": "click", "input": "9,9"}, "clicked")
        self.assertEqual(
            guard.check("input_control", {"action": "type", "input": "x"}),
            GuardVerdict.PASS)
        for _ in range(3):
            guard.record("input_control", {"action": "type", "input": "x"},
                         "typed")
        self.assertEqual(
            guard.check("input_control", {"action": "type", "input": "x"}),
            GuardVerdict.BLOCK)

    def test_ping_pong_across_the_collapse_is_still_a_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("click_coordinates", "915,70", "clicked")
            guard.record("input_control", {"action": "read_pixel",
                                           "input": "915,70"}, "#FFF")
        self.assertEqual(
            guard.check("click_coordinates", "915,70"),
            GuardVerdict.BLOCK)


class InputControlVerifierTests(unittest.TestCase):
    def test_the_pixel_act_reads_as_a_read_under_both_spellings(self):
        self.assertTrue(va.tool_is_read_only(
            "input_control", {"action": "read_pixel", "input": "1,1"}))
        self.assertTrue(va.tool_is_read_only("get_pixel_color", "1,1"))

    def test_no_mutation_act_reads_as_a_read(self):
        for action in ("click", "type", "uia_click", "uia_type",
                       "save_macro", "play_macro"):
            with self.subTest(action=action):
                self.assertFalse(va.tool_is_read_only(
                    "input_control", {"action": action,
                                      "input": SAMPLE[action]}))

    def test_the_retired_names_resolve_before_the_verdict(self):
        self.assertFalse(va.tool_is_read_only("save_macro", "demo|[]"))
        self.assertFalse(va.tool_is_read_only("click_coordinates", "1,1"))

    def test_the_pixel_name_is_not_in_the_legacy_read_only_list(self):
        # The list is for "names the registry has not migrated yet". Once
        # `get_pixel_color` is an alias, the registry answers for it, and a row
        # that can never be reached is how a stale claim survives a collapse.
        self.assertNotIn("get_pixel_color", va.LEGACY_READ_ONLY_TOOLS)

    def test_the_other_six_never_were_in_the_legacy_read_only_list(self):
        for old in set(RETIRED) - {"get_pixel_color"}:
            with self.subTest(name=old):
                self.assertNotIn(old, va.LEGACY_READ_ONLY_TOOLS)

    def test_the_macro_acts_keep_their_evidence_rows(self):
        self.assertEqual(
            va.DOMAIN_ACTION_EVIDENCE[("input_control", "save_macro")],
            va.TOOL_EVIDENCE["save_macro"])
        self.assertEqual(
            va.DOMAIN_ACTION_EVIDENCE[("input_control", "play_macro")],
            va.TOOL_EVIDENCE["play_macro"])

    def test_the_evidence_rows_are_carried_by_identity_not_restated(self):
        self.assertIs(
            va.DOMAIN_ACTION_EVIDENCE[("input_control", "save_macro")],
            va.TOOL_EVIDENCE["save_macro"])

    def test_a_retired_spelling_still_evidences_its_own_verb(self):
        self.assertEqual(va._actions_for("save_macro", "demo|[]"),
                         frozenset({"save"}))
        self.assertEqual(va._actions_for("play_macro", "demo"),
                         frozenset({"run"}))

    def test_the_cluster_spelling_evidences_the_same_verb(self):
        self.assertEqual(va._actions_for(
            "input_control", {"action": "save_macro", "input": "demo|[]"}),
            frozenset({"save"}))
        self.assertEqual(va._actions_for(
            "input_control", {"action": "play_macro", "input": "demo"}),
            frozenset({"run"}))

    def test_the_five_other_actions_get_no_invented_evidence(self):
        for action in ("click", "type", "read_pixel", "uia_click",
                       "uia_type"):
            with self.subTest(action=action):
                self.assertNotIn(("input_control", action),
                                 va.DOMAIN_ACTION_EVIDENCE)

    def test_the_pixel_act_falls_through_to_the_read_action(self):
        self.assertEqual(va._actions_for(
            "input_control", {"action": "read_pixel", "input": "1,1"}),
            frozenset({va.READ_ACTION}))

    def test_a_saved_macro_claim_is_still_provable(self):
        # The pairing rule, not only the table: the honest sentence about the act
        # has to be backed by the recorded call, and a claim about an act that
        # never ran must not ride along on the row this collapse added.
        engine = va.build_engine([
            ("input_control",
             {"action": "save_macro", "input": "demo|[]"},
             "Saved macro 'demo'.")])
        self.assertTrue(va.reply_is_supported(
            engine, "I saved the macro for later."))
        self.assertFalse(va.reply_is_supported(
            engine, "I deleted the old recording."))

    def test_the_retired_spelling_proves_the_same_claim(self):
        flat = va.build_engine([("save_macro", "demo|[]", "Saved macro 'demo'.")])
        domain = va.build_engine([
            ("input_control", {"action": "save_macro", "input": "demo|[]"},
             "Saved macro 'demo'.")])
        self.assertEqual(
            va.reply_is_supported(flat, "I saved the macro"),
            va.reply_is_supported(domain, "I saved the macro"))


class InputControlCatalogTests(unittest.TestCase):
    def test_the_os_group_includes_the_cluster(self):
        self.assertIn("input_control", pc.OS_TOOLS)

    def test_the_os_group_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.OS_TOOLS)

    def test_the_os_group_now_carries_seven_names(self):
        # Seven members out, one cluster in, against the 16 entries `desktop`
        # left behind: 10 where `input_control` stopped. The `skills` collapse
        # then took the four of its members still listed (`clipboard_read`,
        # `clipboard_write`, `watch_folder`, `stop_watching`) out and added no
        # cluster row, because `skills` has a `SKILLS_TOOLS` branch of its own
        # ahead of this one in `build_tools`. The `presence` row joined this list on
        # 2026-12-14 -- it is an OS-state tool -- so seven names now.
        self.assertEqual(len(pc.OS_TOOLS), 7)

    def test_the_catalog_describes_one_tool_not_seven(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.DESCRIPTIONS)
        self.assertIn("input_control", pc.DESCRIPTIONS)

    def test_the_description_names_the_cluster_for_every_act(self):
        text = pc.DESCRIPTIONS["input_control"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)

    def test_the_description_says_a_click_needs_coordinates(self):
        # The six retired rows carried the shapes ("Click x,y...", "'window|
        # element'"). Folding them into one row must keep each one readable or the
        # model has to load the skill to learn a format it used to be shown.
        text = pc.DESCRIPTIONS["input_control"]
        self.assertIn("x,y", text)
        self.assertIn("window|element", text)

    def test_the_keyword_table_has_no_retired_row(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.EXTRA_KEYWORDS)

    def test_the_keyword_table_carries_the_cluster(self):
        self.assertIn("input_control", pc.EXTRA_KEYWORDS)

    def test_the_keyword_union_keeps_every_token_the_members_had(self):
        # Six members had rows; folding them must lose no token, or a turn that
        # used to surface this capability stops surfacing it.
        merged = set(pc.EXTRA_KEYWORDS["input_control"])
        for token in ("click", "type", "keyboard", "macro", "save", "record",
                      "play", "stremio", "uia", "automation", "window",
                      "element", "field", "pixel", "color"):
            with self.subTest(token=token):
                self.assertIn(token, merged)

    def test_the_stremio_group_names_the_cluster(self):
        # Two of STREMIO_TOOLS' four entries were members: the skill needs to see
        # the screen and click, then replay the recording.
        self.assertIn("input_control", pc.STREMIO_TOOLS)

    def test_the_stremio_group_no_longer_names_a_retired_spelling(self):
        for old in ("click_coordinates", "play_macro"):
            with self.subTest(name=old):
                self.assertNotIn(old, pc.STREMIO_TOOLS)

    def test_the_stremio_group_still_carries_screen_and_system(self):
        self.assertIn("screen", pc.STREMIO_TOOLS)
        self.assertIn("system", pc.STREMIO_TOOLS)
        self.assertEqual(len(pc.STREMIO_TOOLS), 3)

    def test_the_routed_catalog_carries_the_cluster_and_the_members(self):
        built = pc.build_tools(frozenset(agent.VALID_TOOLS))
        names = {tool.name for tool in built}
        self.assertIn("input_control", names)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, names,
                              "a retired name stays dispatchable in the catalog")

    def test_the_catalog_grants_the_cluster_the_os_and_stremio_groups(self):
        built = {tool.name: tool for tool in pc.build_tools(
            frozenset(agent.VALID_TOOLS))}
        self.assertEqual(built["input_control"].rule_groups,
                         ("stremio", "os"))

    def test_the_catalog_keys_the_cluster_once(self):
        built = pc.build_tools(frozenset(agent.VALID_TOOLS))
        self.assertEqual(
            [t.name for t in built].count("input_control"), 1)


class InputControlRoutingTests(unittest.TestCase):
    def test_the_static_prompt_advertises_forty_two_names(self):
        self.assertEqual(len([n.strip() for n in
                              agent._PROMPT_TOOL_NAMES.split(",")]),
                         STATIC_AFTER)

    def test_the_static_prompt_lists_the_cluster(self):
        self.assertIn("input_control", agent._PROMPT_TOOL_NAMES)

    def test_the_static_prompt_no_longer_lists_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent._PROMPT_TOOL_NAMES)

    def test_the_plan_prompt_carries_the_cluster_on_its_tool_line(self):
        # Row shape is arm-independent, so the arm is named rather than inherited:
        # an unmatched "hello" prunes `input_control` for real now that retrieval
        # ships (§5.2 step 6).
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""), \
                mock.patch.object(agent, "get_mood_directive", return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        named = {l[2:].split(":", 1)[0] for l in _plan_lines(prompt)}
        # The first word of each plan line, so `- click_coordinates (any action)`
        # is caught as surely as `- click_coordinates: ...`.
        heads = [head for head in
                 (n.split(" ")[0].split(",")[0] for n in named)]
        self.assertIn("input_control", named)
        row = [l for l in _plan_lines(prompt)
               if l.startswith("- input_control:")]
        self.assertEqual(len(row), 1, row)
        self.assertIn("[system_control, 7 actions, 45s]", row[0])
        # The tool-line inventory is the prompt's answer to "which tools exist",
        # and no member may appear in it. A whole-prompt substring scan cannot be
        # that test: four members keep their exact name as an action, so the
        # cluster's own description legitimately says `save_macro to record ...`.
        # The callable-name surfaces are the plan lines and the advertised line.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, heads)

    def test_the_os_rule_group_points_at_the_cluster(self):
        built = {tool.name: tool for tool in pc.build_tools(
            frozenset(agent.VALID_TOOLS))}
        self.assertIn("os", built["input_control"].rule_groups)
        # The retired names lost their group membership with the OS_TOOLS row, and
        # that is harmless rather than a loss: a group only labels a catalog entry,
        # and a retired name is still reachable through the cluster's own label.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertEqual(built[old].rule_groups, ())

    def test_a_click_turn_still_pulls_the_os_rules(self):
        # The live half of the routing claim. An intent pattern — not a tool
        # attribute — decides which rule paragraphs ride along, and a request to
        # click at a coordinate is an `os` intent before and after the rename.
        self.assertIn("os", prompt_router.matching_intents(
            "click at 450, 300 on the screen"))
        prompt, selected = agent._route_prompt(
            "click at 450, 300 on the screen")
        names = {tool.name for tool in selected}
        self.assertIn("input_control", names)
        self.assertNotIn("kali_task", names,
                         "an OS turn must not gain the security legs")

    def test_the_step_line_names_the_cluster_and_its_action(self):
        head = native_tools.step_head(
            "input_control", {"action": "click", "input": "450,300"})
        self.assertEqual(head, "input_control[click]")

    def test_a_retired_step_line_gains_the_resolved_action(self):
        # The step line keeps the spelling the model wrote and borrows only the
        # action, so a transcript still traces the retired name while showing
        # which act ran.
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    native_tools.step_head(old, {"input": SAMPLE[action]}),
                    f"{old}[{action}]")

    def test_the_native_surface_describes_the_cluster_once(self):
        specs = native_tools.build_specs(
            ["input_control"], registry=agent.TOOL_REGISTRY,
            describe=lambda name: pc.DESCRIPTIONS.get(name, name))
        self.assertEqual(len(specs), 1)
        props = specs[0]["function"]["parameters"]["properties"]
        self.assertIn("action", props)
        self.assertEqual(sorted(props["action"]["enum"]), sorted(ACTIONS))

    def test_a_retired_native_call_still_resolves(self):
        message = {"tool_calls": [{"function": {
            "name": "click_coordinates",
            "arguments": json.dumps({"input": "450,300"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS,
            allowed=agent.VALID_TOOLS,
            object_input_tools=agent.OBJECT_INPUT_TOOLS,
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        self.assertEqual(actions[0]["tool"], "input_control")
        # `actions_from_tool_calls` folds the alias *into* the object payload, so
        # the action rides inside `input` rather than as a sibling key.
        self.assertEqual(actions[0]["input"]["action"], "click")


class InputControlManualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MANUAL.read_text(encoding="utf-8")
        cls.stremio = STREMIO_MANUAL.read_text(encoding="utf-8")
        cls.office = OFFICE_MANUAL.read_text(encoding="utf-8")

    def test_the_manual_no_longer_names_a_retired_spelling(self):
        stale = _stale_tool_mentions(self.text)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, stale)

    def test_the_manual_names_the_cluster_for_every_act(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f"input_control[{action}]", self.text)

    def test_the_manual_keeps_the_variables_recipe(self):
        # Two documented routes, both still true after the collapse: the sibling
        # dictionary inside the object call, and the inline `name|{json}` string.
        self.assertIn("variables", self.text)
        self.assertIn("{{TITLE}}", self.text)

    def test_the_manual_keeps_the_screen_boundary(self):
        # The old rows separated "look" from "touch". The collapse must not blur
        # screen[describe] into a click.
        self.assertIn("screen", self.text)
        self.assertIn("input_control", self.text)

    def test_the_stremio_skill_names_the_cluster(self):
        self.assertNotIn("click_coordinates", self.stremio)
        self.assertIn("input_control[click]", self.stremio)

    def test_the_windows_office_skill_names_the_cluster(self):
        self.assertNotIn("click_coordinates", self.office)
        self.assertNotIn("type_text", self.office)
        self.assertIn("input_control", self.office)

    def test_the_manual_stays_under_its_ratchet(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)


class InputControlSurfaceTests(unittest.TestCase):
    def prose_surfaces(self):
        files = [ROOT / "README.md", ROOT / "docs" / "ARCHITECTURE.md",
                 ROOT / "TESTING.md", ROOT / "requirements.txt"]
        files += sorted((ROOT / "skills").glob("*/SKILL.md"))
        return files

    def test_no_prose_surface_names_a_retired_spelling(self):
        for doc in self.prose_surfaces():
            if not doc.exists():
                continue
            stale = _stale_tool_mentions(
                doc.read_text(encoding="utf-8"))
            for old in RETIRED:
                with self.subTest(doc=doc.name, name=old):
                    self.assertNotIn(old, stale)

    def test_the_autonomous_floor_names_the_cluster(self):
        # `autonomous_loop.py` teaches the goal loop two things about macros: that
        # playback rechecks permissions, and that a learned macro is replayed
        # instantly. Both sentences named a retired tool.
        text = (ROOT / "autonomous_loop.py").read_text(encoding="utf-8")
        self.assertNotIn("play_macro must recheck", text)
        self.assertNotIn("use play_macro instantly", text)
        self.assertIn("input_control[play_macro] must recheck", text)
        self.assertIn("input_control[play_macro] instantly", text)

    def test_the_group_mode_block_names_the_cluster(self):
        text = Path(AGENT_PY).read_text(encoding="utf-8")
        self.assertIn("input_control (any action)", text)

    def test_the_roadmap_still_carries_the_member_inventory(self):
        # §4.1 is the record of what the cluster retired, so the members belong
        # there even though nothing dispatches on those names anymore.
        text = (ROOT / "docs" / "AGENTBOT_CAPABILITY_ROADMAP.md").read_text(
            encoding="utf-8")
        row = [l for l in text.splitlines()
               if l.startswith("| `input_control`")]
        self.assertEqual(len(row), 1, row)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, row[0])

    def test_the_os_control_prose_names_the_tools_it_documents(self):
        # `os_control.py` documents its own function names, which are the handlers,
        # not the tool namespace. Repointing those would break the module.
        text = (ROOT / "os_control.py").read_text(encoding="utf-8")
        self.assertIn("click_coordinates", text)


class InputControlEvalTests(unittest.TestCase):
    def test_the_eval_fixtures_resolve_to_the_cluster(self):
        # The fixtures keep their historical spellings and the scorer survives
        # that: `evals._expected_pair` runs every expected_tool through
        # `call_action`, exactly like a model reply. Retargeting the suites is the
        # separate, approval-gated change (§14 item 19).
        import evals
        want = {old: ("input_control", action)
                for old, action in RETIRED.items()}
        seen = set()
        for rel in ("evals_suites/selection_v1.json",
                    "evals_suites/selection_v2.json"):
            cases = json.loads((ROOT / rel).read_text(encoding="utf-8"))["cases"]
            for case in cases:
                old = case.get("expected_tool")
                if old not in want:
                    continue
                with self.subTest(suite=rel, id=case["id"]):
                    self.assertEqual(evals._expected_pair(case), want[old])
                seen.add(old)
        # Two of the seven have a selection fixture today; the other five never
        # did, so the collapse cannot be accused of dropping coverage it had. The
        # census is pinned so a new fixture has to be looked at here.
        self.assertEqual(seen, {"click_coordinates", "type_text"})

    def test_the_fixture_sizes_are_untouched(self):
        import evals  # noqa: F401  (import guard: the scorer must stay importable)
        sizes = {}
        for rel in ("evals_suites/selection_v1.json",
                    "evals_suites/selection_v2.json"):
            sizes[rel] = len(json.loads(
                (ROOT / rel).read_text(encoding="utf-8"))["cases"])
        self.assertEqual(sizes, {"evals_suites/selection_v1.json": 60,
                                 "evals_suites/selection_v2.json": 61})


class InputControlAuditTests(unittest.TestCase):
    def test_the_cluster_audits_through_its_registered_function(self):
        import audit_tools
        self.assertEqual(audit_tools.audit_tool("input_control", agent),
                         ("OK", ""))
        self.assertEqual(audit_tools.audit_wiring("input_control", agent),
                         ("OK", ""))

    def test_each_retired_name_audits_the_cluster_that_answers_it(self):
        import audit_tools
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertEqual(audit_tools.audit_wiring(old, agent),
                                 ("OK", ""))
                self.assertEqual(audit_tools.audit_tool(old, agent),
                                 ("OK", ""))

    def test_the_full_wiring_audit_reports_no_missing_tool(self):
        import audit_tools
        rows = audit_tools.audit_wiring_all(agent)
        self.assertEqual(len(rows), len(agent.VALID_TOOLS))
        bad = [row for row in rows if row[1] not in ("OK", "UNVERIFIED")]
        self.assertEqual(bad, [])
        unverified = {row[0] for row in rows if row[1] == "UNVERIFIED"}
        for name in set(RETIRED) | {"input_control"}:
            self.assertNotIn(name, unverified, name)

    def test_the_audit_needs_no_special_case_for_a_cluster_member(self):
        import audit_tools
        special = set(getattr(audit_tools, "SPECIAL_TARGETS", {}))
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, special)

    def test_the_cluster_is_not_in_the_autonomous_control_set(self):
        names = set(agent.autonomous_engine.CONTROL_TOOLS)
        self.assertNotIn("input_control", names)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, names,
                                 "a click is not a control action")


if __name__ == "__main__":
    unittest.main(verbosity=2)
