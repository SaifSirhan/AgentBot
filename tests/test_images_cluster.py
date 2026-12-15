"""Step 6, cluster 10: the `images` namespace collapse (spec §4, §9.19).

Run: python -m unittest tests.test_images_cluster -v

None of these four members was ever a `ToolSpec`: all four lived on the legacy
dispatcher chain with no schema, no effect class, no timeout and no batch verdict.
So this collapse is four renames and four first registrations, and every contract a
call now gets is new except the handler it reaches.

The reason this file exists before any production edit is the group gate.
`SAFE_GROUP_TOOLS` names `generate_image`, and `_group_call_allowed` resolves the
alias *before* it consults that set (agent.py:263-267). Once `generate_image` is an
alias, the resolved name is `images`, so leaving the set untouched would quietly
block a capability groups have always had. Over-correcting by adding bare `images`
would, in the same breath, hand a group three acts it was explicitly refused:
`describe_image` is on the BLOCKED list the group prompt prints, and both GIF acts
put an animation in front of other people. `GroupGateTests` pins all four verdicts
for both spellings.

`telegram_bridge._extract_generated_images` is the second silent break: it matches
the literal prefix `Action: generate_image(`, and a collapsed head renders
`generate_image[generate](` or `images[generate](`. Nothing raises when that stops
matching — the images simply stop attaching. `StepLineTests` is the regression seat.

Nothing here touches the network, Downloads, or a real Telegram send. Every dispatch
leg patches the handler at the `agent` level and asserts what the wrapper asked for.
"""
import ast
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from tests import _tool_census as _census
import native_tools
import prompt_catalog as pc
import telegram_bridge
import tool_registry
import verification_adapter as va
from tool_registry import (
    call_action, effective_effect_class,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"
AGENT_PY = ROOT / "agent.py"

CLUSTER = "images"

ACTIONS = ("generate", "describe", "reply_gif", "send_gif")

# Every retired name, and the action it must resolve to.
RETIRED = {
    "generate_image": "generate",
    "describe_image": "describe",
    "reply_with_gif": "reply_gif",
    "send_gif": "send_gif",
}

# action -> the module-level handler the cluster must reach. Each handler keeps the
# retired tool's own name, because `describe_image` in particular is also an
# internal callable: file_tools.py:244, screen_copilot.py:536 and
# telegram_bridge.py:469 call it directly, and four pre-existing test modules patch
# it at eleven sites. Retiring the *namespace* must not rename the function.
HANDLERS = {
    "generate": "generate_image",
    "describe": "describe_image",
    "reply_gif": "reply_with_gif",
    "send_gif": "send_gif",
}

# action -> the class that act keeps. `describe` was already listed read-only in
# `verification_adapter.LEGACY_READ_ONLY_TOOLS`. `generate` downloads a file into
# Downloads and reports its path, which is `screen[save]`'s class. The GIF pair put
# an animation in front of other people, which is `telegram[send]`'s class exactly.
EFFECTS = {
    "generate": "write",
    "describe": "read_only",
    "reply_gif": "system_control",
    "send_gif": "system_control",
}

# The shortest input each act can take. All four are 1 because each handler already
# refuses its own malformed argument: `generate_image` and `describe_image` split on
# "|", `reply_with_gif` strips quotes, `send_gif` demands both halves with
# "ERROR: format is 'contact|search_term'" (agent.py:5363). A wider floor here would
# replace the handler's own sentence with a dispatcher string, which is the ruling
# every cluster since `telegram` has kept.
MIN_LENGTHS = {action: 1 for action in ACTIONS}

SAMPLE = {
    "generate": "a red fox|fox.png",
    "describe": "shot.png|What is in this frame?",
    "reply_gif": "celebration",
    "send_gif": "me|celebration",
}

# Measured against HEAD by `scratch/img_census.py`, which parses the literals rather
# than trusting a carried figure. `agent.py` carries 21 ToolSpec call sites and none
# of the four members is one of them, so the collapse removes zero and adds one.
# The `BEFORE`/`AFTER` pair is the tree as it stood for this cluster: 133 distinct
# names from 134 literal elements, because `agent.py` spelled `"whitelist"` twice
# (spec §14 item 39). That duplicate is now removed, so the live set has 135 distinct
# names from 135 literal elements and `VALID_TOOLS_NOW` below is both figures at once.
VALID_TOOLS_BEFORE = 133
VALID_TOOLS_AFTER = 134
ALIASES_BEFORE = 89
ALIASES_AFTER = 93
DECLARATIONS_BEFORE = 21
DECLARATIONS_AFTER = 22
# Four members leave the advertised line and one cluster enters it.
ADVERTISED_BEFORE = 42
ADVERTISED_AFTER = 39
# `images` was the last cluster to land when this suite was written, so the four
# figures above served as both this cluster's chain endpoint and the live census.
# The `security_lab` collapse broke that duality: it adds a cluster row, four alias
# rows and one valid name, and takes four advertised members out and puts one back.
# The `info` collapse moved the same four figures again: five alias rows and one
# valid name added, five advertised members out and one cluster back, and one
# declaration fewer, because only `weather` and `news` ever carried a spec. The
# `skills` collapse moved them once more: ten alias rows and one valid name added,
# ten advertised members out and one cluster back, and one declaration more,
# because none of its ten members ever carried a spec. The Phase 6b `calendar`
# cluster added a declaration, a valid name and an advertised row of its own,
# because it retires no spelling at all.
# The pair above stays as the history the chain-arithmetic leg checks; the totals
# below are what the legs that read the tree now assert.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site.
DECLARATIONS_NOW = 26
ALIASES_NOW = 112
VALID_TOOLS_NOW = 140
ADVERTISED_NOW = 26


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": CLUSTER, "action": action,
            "input": SAMPLE[action] if text is None else text}


def _flat(name, text=None):
    """A retired spelling, in the flat shape that name always took."""
    return {"tool": name, "input": text if text is not None else SAMPLE[RETIRED[name]]}


def _spec():
    return agent.TOOL_REGISTRY.get(CLUSTER)


def _toolspec_sites():
    """Tool declarations by AST, in agent.py and in tools/."""
    return _census.sites()


class ImagesRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(agent.TOOL_REGISTRY.get(CLUSTER))

    def test_the_collapse_adds_exactly_one_declaration(self):
        self.assertEqual(len(_toolspec_sites()), DECLARATIONS_NOW)

    def test_no_member_is_registered_anymore(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old),
                                  f"{old} must reach the cluster, not a spec")

    def test_the_collapse_adds_exactly_one_valid_name(self):
        self.assertEqual(len(agent.VALID_TOOLS), VALID_TOOLS_NOW)
        self.assertIn(CLUSTER, agent.VALID_TOOLS)

    def test_the_members_stay_valid_names(self):
        # Recorded prompts, stored lessons and the eval fixtures all still spell the
        # old names, and each is resolved by `call_action` before it is checked.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, agent.VALID_TOOLS)

    def test_the_members_leave_the_advertised_line(self):
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertEqual(len(names), ADVERTISED_NOW)
        self.assertIn(CLUSTER, names)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, names)

    def test_the_spec_describes_every_action_in_words(self):
        # The handlers take pipe-delimited text, so a model that never loads the
        # skill still has to be able to form a legal call from the advertised line.
        description = _spec().description
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, description)

    def test_the_spec_declares_the_worst_act_as_its_class(self):
        self.assertEqual(_spec().effect_class, "system_control")
        worst = max(EFFECTS.values(), key=lambda c: tool_registry.SEVERITY[c])
        self.assertEqual(_spec().effect_class, worst)

    def test_the_timeout_names_the_request_it_covers(self):
        # `generate_image` issues `requests.get(url, timeout=60)` at agent.py:5641,
        # so the label has to be at least that. The other clusters carry 45; this one
        # cannot, and the number is a documented figure rather than an enforced one.
        spec = _spec()
        self.assertGreaterEqual(spec.timeout, 60)

    def test_the_spec_is_batchable_under_the_same_rules_as_its_siblings(self):
        mode, refusal = tool_registry.batch_execution_mode(
            [_call("describe")], agent.TOOL_REGISTRY)
        self.assertIsNone(refusal)
        self.assertIn(mode, (tool_registry.BATCH_PARALLEL,
                             tool_registry.BATCH_SEQUENTIAL))

    def test_the_cluster_takes_an_envelope_not_a_bare_string(self):
        # Regression seat. Step 6 shipped `images` without an `OBJECT_INPUT_TOOLS`
        # row and no leg checked, so `actions_from_tool_calls` kept only
        # `args["input"]` as a string and dropped `action`; the dispatcher then
        # refused every native call on the schema's `required: ["action"]`. The
        # text protocol still reached the cluster, which is why the suite passed.
        self.assertIn(CLUSTER, agent.OBJECT_INPUT_TOOLS)

    def test_a_native_call_reaches_the_handler_with_its_action(self):
        # Membership is the fix; this leg is the proof. The action has to survive
        # the whole native path and pick the right handler, or the row alone is a
        # claim about a behavior nothing measured.
        envelope = {"action": "describe", "input": "a.png|what is here"}
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER, "arguments": json.dumps(envelope)}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": envelope}])
        with mock.patch.object(agent, "describe_image",
                               return_value="PATCHED") as handler:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        handler.assert_called_once_with("a.png|what is here")

    def test_a_native_call_without_the_envelope_row_is_refused(self):
        # The other direction: remove the row and the native path must lose the
        # act. Proven by passing an empty allowlist of envelope tools rather than
        # editing production state, so no other leg can see the change.
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER,
                         "arguments": json.dumps({"action": "describe",
                                                  "input": "a.png|x"})}}]}
        actions, _errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=())
        self.assertEqual(actions, [{"tool": CLUSTER, "input": "a.png|x"}])
        self.assertNotIn("action", actions[0]["input"])


class ImagesAliasTests(unittest.TestCase):
    def test_the_collapse_adds_exactly_four_alias_rows(self):
        # The live table, so it also carries the `security_lab` rows added after
        # this cluster; `images`' own four are proven by the per-name legs below.
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_NOW)

    def test_each_retired_name_resolves_to_its_action(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, "x"), (CLUSTER, action))

    def test_a_retired_name_still_dispatches_to_its_handler(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_flat(old, "argument"))
                self.assertEqual(out, "OK")
                handler.assert_called_once_with("argument")

    def test_the_handler_names_are_not_aliases(self):
        # `describe_image` is both a retired tool name and a live Python function.
        # The alias table maps called names, so the function must survive at
        # module level for the four direct callers outside agent.py.
        for handler in HANDLERS.values():
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(agent, handler, None)))

    def test_the_plural_vision_helper_is_untouched(self):
        # `describe_images` (plural) is a different function used by gif_library and
        # telegram_media. A prefix match would have swept it up.
        self.assertTrue(callable(agent.describe_images))
        self.assertIn("describe_images", va.LEGACY_READ_ONLY_TOOLS)

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        # The schema's enum is what answers, so the refusal is the wrapper's typed
        # message naming the cluster and listing the four legal acts. Asserting the
        # bad word appeared would test the validator's prose, not the gate.
        with mock.patch.object(agent, "generate_image") as handler:
            out = agent.execute_tool(
                {"tool": CLUSTER, "action": "upscale", "input": "x"})
        self.assertIn("ERROR", out)
        self.assertIn(CLUSTER, out)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)
        handler.assert_not_called()


class ImagesDispatchTests(unittest.TestCase):
    def test_each_action_reaches_its_handler_with_the_input(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_call(action))
                self.assertEqual(out, "OK")
                handler.assert_called_once_with(SAMPLE[action])

    def test_an_empty_input_is_refused_before_the_handler_runs(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action]) as handler:
                    out = agent._execute_tool_impl(_call(action, ""))
                self.assertIn("ERROR", out)
                self.assertIn(action, out)
                handler.assert_not_called()

    def test_a_short_input_is_refused_before_the_handler_runs(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                short = "x" * (MIN_LENGTHS[action] - 1)
                with mock.patch.object(agent, HANDLERS[action]) as handler:
                    out = agent._execute_tool_impl(_call(action, short))
                self.assertIn("ERROR", out)
                handler.assert_not_called()

    def test_a_bare_string_is_not_guessed_into_an_act(self):
        # The retired name took a bare string, so `"generate_image": "a fox"` was a
        # whole call. The cluster cannot infer `generate` from the absence of an
        # action: it refuses, and the only spelling that still sends a bare string is
        # the retired name, whose action comes from ALIASES rather than from a guess.
        with mock.patch.object(agent, HANDLERS["generate"]) as handler:
            out = agent.images_tool("a red fox")
        self.assertIn("ERROR", out)
        handler.assert_not_called()
        with mock.patch.object(agent, HANDLERS["generate"],
                               return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl({"tool": "generate_image",
                                          "input": "a red fox"}), "OK")
        handler.assert_called_once_with("a red fox")

    def test_the_pipe_form_survives_byte_for_byte(self):
        # Every member except `reply_gif` is pipe-delimited. The cluster must pass the
        # whole string, not split it, or the handlers' own parsing changes meaning.
        for action in ("generate", "describe", "send_gif"):
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    agent._execute_tool_impl(_call(action))
                handler.assert_called_once_with(SAMPLE[action])

    def test_no_leg_reaches_the_network(self):
        # `generate_image` is a live HTTP call and both GIF acts reach Giphy and
        # Telethon. A unit run must prove the wrapper never got that far.
        with mock.patch.object(agent.requests, "get",
                               side_effect=AssertionError("network")):
            with mock.patch.object(agent, "describe_image",
                                   return_value="OK"):
                self.assertEqual(
                    agent._execute_tool_impl(_call("describe")), "OK")


class ImagesBatchTests(unittest.TestCase):
    """The per-action class has to reach the batch scheduler, not just the catalog."""

    def _mode(self, items):
        return tool_registry.batch_execution_mode(items, agent.TOOL_REGISTRY)

    def test_two_describes_batch_in_parallel(self):
        mode, refusal = self._mode([
            _call("describe", "a.png|what"),
            _call("describe", "b.png|what"),
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_a_retired_read_batches_like_the_cluster(self):
        mode, refusal = self._mode([
            {"tool": "describe_image", "input": "a.png|what"},
            {"tool": "describe_image", "input": "b.png|what"},
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_two_mutations_never_batch_in_parallel(self):
        for pair in (("generate", "send_gif"), ("reply_gif", "send_gif"),
                     ("generate", "generate")):
            with self.subTest(pair=pair):
                mode, refusal = self._mode([_call(pair[0]), _call(pair[1])])
                self.assertEqual((mode, refusal),
                                 (tool_registry.BATCH_SEQUENTIAL, None))

    def test_a_read_alongside_a_send_is_sequential(self):
        # A describe riding with a GIF send must not pull the send into the parallel
        # path: the read is safe to repeat, the outbound animation is not.
        mode, refusal = self._mode([_call("describe"), _call("send_gif")])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_SEQUENTIAL, None))

    def test_the_batch_cap_applies_to_the_cluster(self):
        items = [_call("describe")] * (tool_registry.MAX_BATCH_ACTIONS + 1)
        mode, refusal = self._mode(items)
        self.assertIsNone(mode)
        self.assertEqual(refusal, tool_registry.BATCH_SIZE_ERROR)


class ImagesEffectClassTests(unittest.TestCase):
    def test_each_action_carries_its_own_class(self):
        spec = _spec()
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}), effect)

    def test_an_unknown_action_keeps_the_declared_worst(self):
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "nope"}),
            "system_control")

    def test_the_read_only_act_is_the_only_observation(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(
                    va.tool_is_read_only(CLUSTER, {"action": action}),
                    action == "describe")

    def test_a_retired_spelling_reports_the_same_class_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    va.tool_is_read_only(old, SAMPLE[action]),
                    EFFECTS[action] == "read_only")

    def test_describe_image_left_the_legacy_read_only_list(self):
        # The spec answers it now. Keeping the name in both places is what the
        # `read_pixel` row of this table did in the previous cluster, and the
        # comment there is the ruling this one follows.
        self.assertNotIn("describe_image", va.LEGACY_READ_ONLY_TOOLS)


class ImagesEvidenceTests(unittest.TestCase):
    def test_the_flat_rows_are_kept_for_recorded_names(self):
        # `_actions_for` consults TOOL_EVIDENCE by the raw name first
        # (verification_adapter.py:370), so a recorded `send_gif` call keeps its verb.
        for old in ("generate_image", "reply_with_gif", "send_gif"):
            with self.subTest(name=old):
                self.assertIn(old, va.TOOL_EVIDENCE)

    def test_each_cluster_action_inherits_its_member_verb(self):
        want = {
            "generate": va.TOOL_EVIDENCE["generate_image"],
            "reply_gif": va.TOOL_EVIDENCE["reply_with_gif"],
            "send_gif": va.TOOL_EVIDENCE["send_gif"],
        }
        for action, verbs in want.items():
            with self.subTest(action=action):
                self.assertEqual(va.DOMAIN_ACTION_EVIDENCE[(CLUSTER, action)], verbs)

    def test_a_cluster_call_claims_what_the_flat_call_claimed(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    va._actions_for(old, SAMPLE[action]),
                    va._actions_for(CLUSTER, {"action": action,
                                              "input": SAMPLE[action]}))

    def test_the_read_act_evidences_only_reading(self):
        # A describe call cannot support "I created" any more than `files[read]`
        # can. The read action is the fall-through, not a row.
        self.assertNotIn((CLUSTER, "describe"), va.DOMAIN_ACTION_EVIDENCE)
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "describe", "input": "a.png|x"}),
            frozenset({va.READ_ACTION}))

    def test_a_write_act_does_not_inherit_the_read_fallthrough(self):
        verbs = va._actions_for(CLUSTER, {"action": "generate", "input": "p|f.png"})
        self.assertNotIn(va.READ_ACTION, verbs)
        self.assertIn("create", verbs)


class GroupGateTests(unittest.TestCase):
    """The security seat. Four verdicts, two spellings each."""

    def test_generate_is_allowed_to_a_group(self):
        # It is in SAFE_GROUP_TOOLS today as `generate_image`, and the gate resolves
        # the alias before consulting the set. Without the row moving, this is a
        # silent capability loss the moment the alias lands.
        self.assertTrue(agent._group_call_allowed(CLUSTER, {"action": "generate"}))
        self.assertTrue(agent._group_call_allowed("generate_image", "a fox"))

    def test_the_other_three_acts_stay_refused_to_a_group(self):
        for action in ("describe", "reply_gif", "send_gif"):
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed(CLUSTER, {"action": action}))

    def test_a_retired_spelling_gets_the_same_verdict(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    agent._group_call_allowed(old, SAMPLE[action]),
                    action == "generate",
                    f"{old} changed its group verdict when it became an alias")

    def test_the_bare_cluster_name_is_not_group_safe(self):
        # `GROUP_SAFE_ACTIONS` has no entry means "allowed whole"
        # (agent.py:267-268). Adding the name without a row would open three acts that
        # the group prompt spells out as blocked.
        self.assertIn(CLUSTER, agent.SAFE_GROUP_TOOLS)
        self.assertIn(CLUSTER, agent.GROUP_SAFE_ACTIONS)
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS[CLUSTER]), {"generate"})

    def test_the_generate_row_survived_as_an_allowlist_entry_not_a_name(self):
        # The old flat name must not linger: after the alias lands it can never be
        # the resolved name, so leaving it reads as an unresplemented permission.
        self.assertNotIn("generate_image", agent.SAFE_GROUP_TOOLS)

    def test_the_group_prompt_advertises_the_permitted_act_not_the_cluster(self):
        # `_group_safe_names` says a restricted cluster by its allowed actions,
        # because the bare name would advertise a call the next gate refuses.
        spelled = agent._group_safe_names()
        self.assertIn(f"{CLUSTER}[generate]", spelled)
        self.assertNotIn(f"{CLUSTER},", spelled)
        self.assertNotIn("generate_image", spelled)

    def test_the_blocked_list_names_the_action_that_is_blocked(self):
        text = agent._group_mode_block_text() if hasattr(
            agent, "_group_mode_block_text") else None
        if text is None:
            # The block list is inlined in the group prompt builder; read the
            # source instead of demanding a helper this cluster did not add.
            source = AGENT_PY.read_text(encoding="utf-8")
            self.assertIn(f"- {CLUSTER}[describe]", source)
            self.assertNotIn("- describe_image\n", source)
        else:
            self.assertIn(f"- {CLUSTER}[describe]", text)


class StepLineTests(unittest.TestCase):
    """`Action:` heads are a parsed interface, not prose."""

    def test_the_head_carries_the_action_for_both_spellings(self):
        self.assertEqual(
            native_tools.step_head(CLUSTER, {"action": "generate"}),
            "images[generate]")
        self.assertEqual(
            native_tools.step_head("generate_image", "a fox"),
            "generate_image[generate]")

    def test_generated_images_are_found_from_the_cluster_spelling(self):
        # The regression: telegram_bridge matched the literal
        # "Action: generate_image(" and a cluster head inserts [generate] before the
        # parenthesis. Nothing raises when that stops matching.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fox.png")
            with open(path, "wb") as handle:
                handle.write(b"not a real png")
            line = (f"Action: {native_tools.step_head(CLUSTER, {'action': 'generate'})}"
                    f"({'a fox|fox.png'}) -> Result: Image saved: {path}")
            self.assertEqual(telegram_bridge._extract_generated_images([line]),
                             [path])

    def test_generated_images_are_still_found_from_a_retired_spelling(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "fox.png")
            with open(path, "wb") as handle:
                handle.write(b"not a real png")
            line = (f"Action: {native_tools.step_head('generate_image', 'a fox|f.png')}"
                    f"(a fox|f.png) -> Result: Image saved: {path}")
            self.assertEqual(telegram_bridge._extract_generated_images([line]),
                             [path])

    def test_an_old_log_line_still_parses(self):
        # Recorded transcripts written before any collapse carry a bare head, and the
        # extractor is pointed at stored turns as well as live ones.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "old.png")
            with open(path, "wb") as handle:
                handle.write(b"x")
            line = f"Action: generate_image(a fox) -> Result: Image saved: {path}"
            self.assertEqual(telegram_bridge._extract_generated_images([line]),
                             [path])

    def test_a_non_generate_act_is_not_mistaken_for_an_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "shot.png")
            with open(path, "wb") as handle:
                handle.write(b"x")
            line = (f"Action: images[describe](shot.png|what) -> "
                    f"Result: Image saved: {path}")
            self.assertEqual(telegram_bridge._extract_generated_images([line]), [])

    def test_a_failed_call_yields_no_paths(self):
        line = ("Action: images[generate](a fox) -> "
                "Result: ERROR: Pollinations free tier is rate-limited.")
        self.assertEqual(telegram_bridge._extract_generated_images([line]), [])


class ImagesCatalogTests(unittest.TestCase):
    def test_the_cluster_has_a_description_row(self):
        self.assertIn(CLUSTER, pc.DESCRIPTIONS)

    def test_the_member_description_rows_are_gone(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.DESCRIPTIONS)

    def test_the_cluster_has_keyword_reach(self):
        # `reply_with_gif` never had a DESCRIPTIONS or EXTRA_KEYWORDS row at all, so
        # the router could only reach it through the manual. The cluster row is the
        # first time any keyword set covers the GIF acts.
        self.assertIn(CLUSTER, pc.EXTRA_KEYWORDS)

    def test_the_member_keyword_rows_are_gone(self):
        for old in ("generate_image", "describe_image"):
            with self.subTest(name=old):
                self.assertNotIn(old, pc.EXTRA_KEYWORDS)

    def test_the_cluster_is_not_secretly_in_a_special_list(self):
        self.assertNotIn(CLUSTER, pc.OS_TOOLS)
        self.assertNotIn(CLUSTER, pc.STREMIO_TOOLS)
        self.assertNotIn(CLUSTER, pc.SECURITY_TOOLS)

    def test_the_description_names_the_act_it_documents(self):
        text = pc.DESCRIPTIONS[CLUSTER]
        self.assertIn("image", text.lower())


class ImagesManualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_teaches_the_cluster_spelling(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f"images[{action}]", self.text)

    def test_the_manual_drops_the_retired_call_forms(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertNotIn(f"{old}(input)", self.text)

    def test_the_manual_ratchet_holds(self):
        # Imported from the suite that owns the constant so one raise moves every
        # copy (spec §14 item 44).
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)

    def test_the_roadmap_still_carries_the_member_inventory(self):
        text = (ROOT / "docs" / "AGENTBOT_CAPABILITY_ROADMAP.md").read_text(
            encoding="utf-8")
        row = [l for l in text.splitlines() if l.startswith("| `images`")]
        self.assertEqual(len(row), 1, row)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, row[0])


def _live_counts():
    """The figures this collapse moves, read from the live tree.

    The catalog totals join the original four because the scanner now reads a leg
    that pins one of them; keeping the two scanner copies in this tree identical is
    what makes the census claim mean the same thing in every suite.
    """
    return {
        "aliases": len(tool_registry.ALIASES),
        "valid_tools": len(agent.VALID_TOOLS),
        "registry": len(agent.TOOL_REGISTRY),
        "advertised": len([n.strip()
                           for n in agent._PROMPT_TOOL_NAMES.split(",")]),
        "descriptions": len(pc.DESCRIPTIONS),
        "keywords": len(pc.EXTRA_KEYWORDS),
        "file_tools": len(pc.FILE_TOOLS),
        "os_tools": len(pc.OS_TOOLS),
    }


def _metric_of(node, derived):
    """Which pinned figure a compared expression measures, or None."""
    if not isinstance(node, ast.Call):
        return None
    f = node.func
    if isinstance(f, ast.Name) and f.id == "_toolspec_sites" and not node.args:
        return "registry"
    if not (isinstance(f, ast.Name) and f.id == "len" and len(node.args) == 1):
        return None
    a = node.args[0]
    if isinstance(a, ast.Call) and isinstance(a.func, ast.Name) \
            and a.func.id == "_toolspec_sites":
        return "registry"
    if isinstance(a, ast.Name):
        return derived.get(a.id)
    if isinstance(a, ast.Attribute):
        base = a.value.id if isinstance(a.value, ast.Name) else None
        return {
            "tool_registry.ALIASES": "aliases",
            "tr.ALIASES": "aliases",
            "agent.VALID_TOOLS": "valid_tools",
            "agent.TOOL_REGISTRY": "registry",
            "agent._PROMPT_TOOL_NAMES": "advertised",
            "pc.DESCRIPTIONS": "descriptions",
            "prompt_catalog.DESCRIPTIONS": "descriptions",
            "pc.EXTRA_KEYWORDS": "keywords",
            "prompt_catalog.EXTRA_KEYWORDS": "keywords",
            "pc.FILE_TOOLS": "file_tools",
            "prompt_catalog.FILE_TOOLS": "file_tools",
            "pc.OS_TOOLS": "os_tools",
            "prompt_catalog.OS_TOOLS": "os_tools",
        }.get(f"{base}.{a.attr}")
    if isinstance(a, ast.ListComp) and any(
            isinstance(s, ast.Attribute) and s.attr == "_PROMPT_TOOL_NAMES"
            for s in ast.walk(a)):
        return "advertised"
    return None


def _pin_sites(source, rel):
    """Every `assertEqual` in `source` that pins one figure to a literal or to a
    module-level int constant. Returns (rel, lineno, metric, value, how)."""
    tree = ast.parse(source)
    consts = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, int):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    consts[t.id] = node.value.value
        elif (isinstance(node.value, ast.Tuple) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Tuple)
                and len(node.targets[0].elts) == len(node.value.elts)):
            # The `security_lab` copy of this scanner learned the hard way: without
            # this branch `KEYWORDS_BEFORE, KEYWORDS_AFTER = 26, 24` is invisible, so
            # the two copies disagreed about whether any keyword site exists at all.
            for t, v in zip(node.targets[0].elts, node.value.elts):
                if isinstance(t, ast.Name) and isinstance(v, ast.Constant) \
                        and isinstance(v.value, int):
                    consts[t.id] = v.value
    derived = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not isinstance(node.value, (ast.ListComp, ast.Call)):
            continue
        if not any(isinstance(s, ast.Attribute) and s.attr == "_PROMPT_TOOL_NAMES"
                   for s in ast.walk(node.value)):
            continue
        for t in node.targets:
            if isinstance(t, ast.Name):
                derived[t.id] = "advertised"
    sites = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr != "assertEqual" or len(node.args) != 2:
            continue
        for expr, other in ((node.args[0], node.args[1]),
                            (node.args[1], node.args[0])):
            metric = _metric_of(expr, derived)
            if metric is None:
                continue
            if isinstance(other, ast.Constant) and isinstance(other.value, int):
                sites.append((rel, node.lineno, metric, other.value, "literal"))
            elif isinstance(other, ast.Name) and other.id in consts:
                sites.append((rel, node.lineno, metric, consts[other.id], other.id))
            break
    return sites


def _all_pin_sites():
    sites = []
    for path in sorted((ROOT / "tests").glob("*.py")):
        sites.extend(_pin_sites(path.read_text(encoding="utf-8"), path.name))
    return sites


class ImagesPinTests(unittest.TestCase):
    """Every pre-existing site that counts a number this collapse moves.

    The population is derived by scanning `tests/*.py`, not from a list written
    here: the first version of these legs named the four suites that kept a named
    constant, and missed the inline literals in `test_gmail_cluster`,
    `test_memory_cluster`, `test_system_cluster`, `test_tasks_cluster`,
    `test_telegram_cluster` and `test_web_cluster`.
    """

    def test_the_census_scanner_sees_a_wrong_number(self):
        # Probe integrity first: a scanner that finds nothing also proves nothing.
        # The tuple assignment and the `pc.` attribute are in the probe because a
        # copy of this scanner once read neither, so a whole figure went unseen.
        source = (
            "import unittest\n"
            "import agent, tool_registry, prompt_catalog as pc\n"
            "ALIASES_AFTER = 12\n"
            "DESCRIPTIONS_BEFORE, KEYWORDS_AFTER = 26, 24\n"
            "class T(unittest.TestCase):\n"
            "    def test_via_constant(self):\n"
            "        self.assertEqual(len(tool_registry.ALIASES), ALIASES_AFTER)\n"
            "        self.assertEqual(len(pc.EXTRA_KEYWORDS), KEYWORDS_AFTER)\n"
            "    def test_via_literal(self):\n"
            "        self.assertEqual(len(agent.VALID_TOOLS), 13)\n"
            "        self.assertEqual(len(tool_registry.ALIASES), 900)\n")
        self.assertEqual(
            [(rel, line, metric, value) for rel, line, metric, value, _how in
             _pin_sites(source, "probe.py")],
            [("probe.py", 7, "aliases", 12),
             ("probe.py", 8, "keywords", 24),
             ("probe.py", 10, "valid_tools", 13),
             ("probe.py", 11, "aliases", 900)])

    def test_the_census_covers_every_moved_figure(self):
        found = {metric for _rel, _line, metric, _value, _how in _all_pin_sites()}
        self.assertEqual(found, set(_live_counts()))

    def test_no_suite_anywhere_pins_a_pre_images_count(self):
        live = _live_counts()
        stale = [(rel, line, metric, value) for rel, line, metric, value, _how
                 in _all_pin_sites() if value != live[metric]]
        self.assertEqual(stale, [], f"stale pins: {stale}")

    def test_the_live_declaration_census_agrees(self):
        self.assertEqual(len(agent.TOOL_REGISTRY), DECLARATIONS_NOW)

    def test_the_before_figures_match_the_previous_cluster(self):
        # A chain is only honest if each link's `before` is the last link's `after`.
        self.assertEqual(ALIASES_BEFORE, 89)
        self.assertEqual(ADVERTISED_BEFORE, 42)
        self.assertEqual(DECLARATIONS_BEFORE, 21)

    def test_the_chain_arithmetic_closes(self):
        self.assertEqual(ALIASES_BEFORE + len(RETIRED), ALIASES_AFTER)
        self.assertEqual(VALID_TOOLS_BEFORE + 1, VALID_TOOLS_AFTER)
        self.assertEqual(DECLARATIONS_BEFORE + 1, DECLARATIONS_AFTER)
        self.assertEqual(ADVERTISED_BEFORE - len(RETIRED) + 1, ADVERTISED_AFTER)


class ImagesWiringTests(unittest.TestCase):
    def test_the_full_wiring_audit_reports_no_missing_tool(self):
        import audit_tools
        rows = audit_tools.audit_wiring_all(agent)
        self.assertEqual(len(rows), len(agent.VALID_TOOLS))
        bad = [row for row in rows if row[1] not in ("OK", "UNVERIFIED")]
        self.assertEqual(bad, [])

    def test_each_member_and_the_cluster_audit_clean(self):
        import audit_tools
        for name in list(RETIRED) + [CLUSTER]:
            with self.subTest(name=name):
                self.assertEqual(audit_tools.audit_wiring(name, agent), ("OK", ""))
                self.assertEqual(audit_tools.audit_tool(name, agent), ("OK", ""))

    def test_the_dispatcher_no_longer_branches_on_a_member_name(self):
        # The legacy chain must not keep a branch that can never be reached now that
        # the name resolves to the cluster: a dead branch is how a future edit ends up
        # calling the wrong handler.
        source = AGENT_PY.read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)
                self.assertNotIn(f'tool == "{old}"', source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
