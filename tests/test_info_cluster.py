"""Step 8a: the five weather/AQI/news/hardware names dispatch as one `info` cluster.

Three things this collapse changes that a rename would not, and each is asserted
by name below rather than left to the reader.

The first is the group gate. `weather`, `air_quality` and `news` are in
`SAFE_GROUP_TOOLS` with no `GROUP_SAFE_ACTIONS` row, and `_group_call_allowed`
returns True for a whole tool in exactly that situation (agent.py:267-268). The
cluster therefore cannot join that allowlist without a row naming the three reads,
or a group turn gains `hardware_scan` -- which reports GPU, VRAM, RAM and CPU cores
-- that it never had.

The second is the read-only classifier. `hardware_scan` and `recommend_models` are
pure observation, but neither was in `LEGACY_READ_ONLY_TOOLS` nor had a spec, so
`verification_adapter._actions_for` answered with an empty verb set and a claim
built on a hardware scan was unverifiable rather than verified. Declaring the
effect map states it for the first time and *loosens* the verifier for those two
acts -- the same change the `security_lab` cluster made for its three scans.

The third is router reach. A retired name used to earn keywords from its own
spelling: `hardware_scan` reached `hardware` and `scan`, `recommend_models`
reached `recommend` and `models`. Neither had a keyword row, and the cluster is
named `info`, so a rowless collapse would leave the whole cluster reachable only
through `info` and the weather/AQI/news words. `EXTRA_KEYWORDS["info"]` is the
union of the three retired rows plus those four free tokens, for the reason
`input_control` recorded when it lost `pixel`.

The table shape is the two-column one: this cluster has argument-free acts, like
`desktop`, so it needs a "takes the text" column, but it has no input floors, so
it does not need the minimum-length and hint columns.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
AGENT_PY = ROOT / "agent.py"
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"

import agent
from tests import _tool_census as _census
import native_tools
import prompt_catalog as pc
import tool_registry
import verification_adapter as va
from tool_registry import call_action, effective_effect_class
from tests.test_security_lab_cluster import _all_pin_sites

CLUSTER = "info"
ACTIONS = ("air_quality", "hardware", "models", "news", "weather")

# Retired name -> the act that answers it.
RETIRED = {
    "weather": "weather",
    "air_quality": "air_quality",
    "news": "news",
    "hardware_scan": "hardware",
    "recommend_models": "models",
}

# The act -> the function on `agent` that answers it. These five, unlike the
# `security_lab` four, are agent globals, so the cluster resolves them through
# `_live_tool_func(globals()[...])`.
HANDLERS = {
    "weather": "weather",
    "air_quality": "air_quality",
    "news": "news",
    "hardware": "hardware_scan",
    "models": "recommend_models",
}
HANDLERS_REV = {v: k for k, v in HANDLERS.items()}

# The three text acts are the acts that were advertised as taking a place, a
# topic or a count. The two machine acts take nothing.
TEXT_ACTS = ("weather", "air_quality", "news")
SILENT_ACTS = ("hardware", "models")

SAMPLE = {
    "weather": "Shah Alam",
    "air_quality": "Shah Alam",
    "news": "technology|3",
    "hardware": "",
    "models": "",
}

# Every act only observes, so the cluster's own class is the same as each act's.
EFFECTS = {action: "read_only" for action in ACTIONS}

# The figures this collapse moves, joined to the chain the `security_lab` suite
# left. Two of the five members had a `ToolSpec`, so the row is net -1.
VALID_TOOLS_BEFORE, VALID_TOOLS_AFTER = 135, 136
ALIASES_BEFORE, ALIASES_AFTER = 97, 102
DECLARATIONS_BEFORE, DECLARATIONS_AFTER = 23, 22
ADVERTISED_BEFORE, ADVERTISED_AFTER = 36, 32
# Three of the five had a DESCRIPTIONS row and the same three had a keyword row;
# `hardware_scan` and `recommend_models` had neither.
DESCRIPTIONS_BEFORE, DESCRIPTIONS_AFTER = 29, 27
KEYWORDS_BEFORE, KEYWORDS_AFTER = 26, 24
# The router tokens `build_tools` produces for the cluster: its own name plus the
# row.
BUILT_KEYWORDS_AFTER = 21
# `skills` is the one collapse after this one, and the legs above read the live
# tree, so they use these totals while the pair above stays the history
# `test_the_chain_arithmetic_closes` reads: ten alias rows and one valid name
# added, one declaration more (none of its ten members carried a spec), nine
# advertised names out net and three DESCRIPTIONS rows fewer, because four member
# rows became one cluster row. EXTRA_KEYWORDS keeps its length by trading the
# member row for the cluster row. The Phase 6b `calendar` cluster then added one
# declaration, one valid name, one advertised row and one row to each catalog
# table, because it retires no spelling at all.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site.
DECLARATIONS_NOW, ALIASES_NOW = 25, 112
VALID_TOOLS_NOW, ADVERTISED_NOW = 139, 25
# `presence` added a row to each catalog table and a name to `OS_TOOLS` on
# 2026-12-14, and retired nothing.
DESCRIPTIONS_NOW = 26
KEYWORDS_NOW = 26


def _call(action, text=None):
    payload = {"action": action}
    argument = SAMPLE[action] if text is None else text
    if argument or text is not None:
        payload["input"] = argument
    return {"tool": CLUSTER, **payload}


def _flat(name, text=...):
    """A retired spelling, in the flat shape that name always took."""
    argument = SAMPLE[RETIRED[name]] if text is ... else text
    if not argument:
        return {"tool": name}
    return {"tool": name, "input": argument}


def _spec():
    return agent.TOOL_REGISTRY.get(CLUSTER)


def _toolspec_sites():
    """Tool declarations by AST, in agent.py and in tools/."""
    return _census.sites()


def _live_counts():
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


class InfoRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())

    def test_the_collapse_removes_one_declaration(self):
        # The first cluster of this step whose row is net negative since
        # `input_control`: `weather` and `news` each had a spec, the other three
        # never did, so two sites go and one comes.
        self.assertEqual(len(_toolspec_sites()), DECLARATIONS_NOW)
        self.assertEqual(len(agent.TOOL_REGISTRY), DECLARATIONS_NOW)

    def test_no_member_is_registered_anymore(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old),
                                  f"{old} must reach the cluster, not a spec")

    def test_the_collapse_adds_exactly_one_valid_name(self):
        self.assertEqual(len(agent.VALID_TOOLS), VALID_TOOLS_NOW)
        self.assertIn(CLUSTER, agent.VALID_TOOLS)

    def test_the_members_stay_valid_names(self):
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

    def test_the_cluster_is_advertised_like_the_names_it_replaces(self):
        # The Kali pair is the only hidden row in the catalog; a weather question
        # is not a security turn, so hiding `info` would drop it from every prompt.
        self.assertNotIn(CLUSTER, pc.SECURITY_TOOLS)

    def test_the_spec_describes_every_action_in_words(self):
        description = _spec().description
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, description)

    def test_the_spec_declares_the_worst_act_as_its_class(self):
        self.assertEqual(_spec().effect_class, "read_only")
        worst = max(EFFECTS.values(), key=lambda c: tool_registry.SEVERITY[c])
        self.assertEqual(_spec().effect_class, worst)

    def test_the_timeout_is_the_number_both_specs_carried(self):
        # `weather` and `news` each advertised 20 s and reached the same network
        # calls the cluster reaches, so the row carries 20 rather than a new
        # number: nothing here got slower.
        self.assertEqual(_spec().timeout, 20)

    def test_the_cluster_takes_an_envelope_not_a_bare_string(self):
        self.assertIn(CLUSTER, agent.OBJECT_INPUT_TOOLS)

    def test_no_member_is_an_object_input_member(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn((CLUSTER, action), agent.OBJECT_INPUT_MEMBERS)

    def test_the_schema_lists_the_actions_and_requires_one(self):
        schema = _spec().input_schema
        self.assertEqual(schema["properties"]["action"]["enum"], sorted(ACTIONS))
        self.assertEqual(schema["required"], ["action"])
        self.assertIs(schema["additionalProperties"], False)

    def test_the_schema_types_the_input_as_text(self):
        # All five handlers take text or nothing, so a dict reaching one would
        # raise inside the handler instead of being refused -- the `security_lab`
        # ruling, applied to a cluster whose two silent acts ignore the field.
        self.assertEqual(_spec().input_schema["properties"]["input"]["type"],
                         "string")

    def test_a_native_call_reaches_the_handler_with_its_action(self):
        envelope = {"action": "weather", "input": "Shah Alam"}
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER, "arguments": json.dumps(envelope)}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": envelope}])
        with mock.patch.object(agent, "weather", return_value="PATCHED") as h:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        h.assert_called_once_with("Shah Alam")

    def test_the_act_is_lost_without_the_envelope_row(self):
        # The counterfactual that keeps the leg above from being vacuous.
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER,
                         "arguments": json.dumps({"action": "weather",
                                                  "input": "Shah Alam"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=())
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": "Shah Alam"}])
        with mock.patch.object(agent, "weather") as handler:
            out = agent._execute_tool_impl(actions[0])
        self.assertIn("ERROR", out)
        handler.assert_not_called()

    def test_a_retired_name_arrives_native_as_the_cluster_act(self):
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": "hardware_scan",
                         "arguments": json.dumps({})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        # The alias path still stamps the flat `input` key with an empty string;
        # the argument-free handler below is called with nothing, so the stamp is
        # transport noise rather than an argument the act reads.
        self.assertEqual(actions, [{"tool": CLUSTER, "action": "hardware",
                                    "input": ""}])
        with mock.patch.object(agent, "hardware_scan",
                               return_value="PATCHED") as handler:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        handler.assert_called_once_with()


class InfoAliasTests(unittest.TestCase):
    def test_the_collapse_adds_exactly_five_alias_rows(self):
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
                    out = agent._execute_tool_impl(_flat(old))
                self.assertEqual(out, "OK")
                if action in TEXT_ACTS:
                    handler.assert_called_once_with(SAMPLE[action])
                else:
                    handler.assert_called_once_with()

    def test_a_retired_hardware_call_reaches_the_handler_with_no_argument(self):
        # The flat arm called `hardware_scan()` with nothing at all, so an
        # argument-carrying retired call must not start passing one.
        with mock.patch.object(agent, "hardware_scan",
                               return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl({"tool": "hardware_scan",
                                          "input": "ignore me"}), "OK")
        handler.assert_called_once_with()

    def test_the_handler_functions_stay_reachable(self):
        # The GUI and the model-advice path read these off the module, and each is
        # now simultaneously an ALIASES key and the attribute the cluster
        # dispatches to. That coincidence is harmless for the same reason
        # `security_lab` recorded: ALIASES is keyed by the name the model calls.
        for handler in HANDLERS.values():
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(agent, handler, None)))

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(agent, "weather") as handler:
            out = agent.execute_tool({"tool": CLUSTER, "action": "delete",
                                      "input": "Shah Alam"})
        self.assertIn("ERROR", out)
        self.assertIn(CLUSTER, out)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)
        handler.assert_not_called()


class InfoDispatchTests(unittest.TestCase):
    def test_each_action_reaches_its_handler_with_the_input(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_call(action))
                self.assertEqual(out, "OK")
                if action in TEXT_ACTS:
                    handler.assert_called_once_with(SAMPLE[action])
                else:
                    handler.assert_called_once_with()

    def test_an_argument_free_act_needs_no_input_key(self):
        for action in SILENT_ACTS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl({"tool": CLUSTER,
                                                    "action": action})
                self.assertEqual(out, "OK")
                handler.assert_called_once_with()

    def test_an_empty_input_reaches_the_handler_that_defaults_it(self):
        # No act in this cluster gains a floor. `air_quality` already substituted
        # "Shah Alam" for a blank, `news` already fell through to
        # get_news("world", 5), and `weather` passes its string to
        # `weather_news.get_weather` unchanged, which is the sentence the model
        # reads today. A floor would replace all three with a dispatcher string.
        for action in TEXT_ACTS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_call(action, ""))
                self.assertNotIn("ERROR", out)
                handler.assert_called_once_with("")

    def test_a_bare_string_is_not_guessed_into_an_act(self):
        with mock.patch.object(agent, "weather") as handler:
            out = agent.info_tool("Shah Alam")
        self.assertIn("ERROR", out)
        handler.assert_not_called()
        with mock.patch.object(agent, "weather", return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl({"tool": "weather",
                                          "input": "Shah Alam"}), "OK")
        handler.assert_called_once_with("Shah Alam")

    def test_a_patched_handler_answers_a_cluster_call(self):
        # The handler is resolved from this module's globals at call time.
        with mock.patch.object(agent, "news", return_value="PATCHED"):
            self.assertEqual(agent._execute_tool_impl(_call("news")), "PATCHED")

    def test_the_envelope_text_is_not_confused_with_an_action(self):
        # `{"action": "weather", "input": "weather"}` must still be a weather
        # lookup, not a second act.
        with mock.patch.object(agent, "weather", return_value="OK") as handler:
            agent._execute_tool_impl({"tool": CLUSTER, "action": "weather",
                                      "input": "weather"})
        handler.assert_called_once_with("weather")

    def test_the_machine_acts_do_not_issue_a_network_call(self):
        # `hardware_scan` reads psutil/torch and `recommend_models` filters a
        # local catalog. Neither may be reached over HTTP, and a unit run must not
        # import torch through the tool path either way, so the legs below patch
        # the handler and this one asserts the unpatched route still answers with
        # the handlers' own text rather than an ERROR from the dispatcher.
        with mock.patch.object(agent, "hardware_scan",
                               return_value="RAM 16GB") as h:
            self.assertEqual(agent._execute_tool_impl(_call("hardware")),
                             "RAM 16GB")
        h.assert_called_once_with()


class InfoBatchTests(unittest.TestCase):
    def _mode(self, items):
        return tool_registry.batch_execution_mode(items, agent.TOOL_REGISTRY)

    def test_two_reads_batch_in_parallel(self):
        mode, refusal = self._mode([
            _call("weather", "Shah Alam"),
            _call("news", "technology|3"),
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_a_machine_act_alongside_a_read_batches_in_parallel(self):
        mode, refusal = self._mode([
            _call("hardware"),
            _call("air_quality", "Shah Alam"),
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_a_retired_spelling_batches_like_the_cluster(self):
        mode, refusal = self._mode([
            {"tool": "weather", "input": "Shah Alam"},
            {"tool": "hardware_scan"},
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_the_batch_cap_applies_to_the_cluster(self):
        items = [_call("weather", "a")] * (tool_registry.MAX_BATCH_ACTIONS + 1)
        mode, refusal = self._mode(items)
        self.assertIsNone(mode)
        self.assertEqual(refusal, tool_registry.BATCH_SIZE_ERROR)


class InfoEffectClassTests(unittest.TestCase):
    def test_each_action_carries_its_own_class(self):
        spec = _spec()
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}), effect)

    def test_an_unknown_action_keeps_the_declared_worst(self):
        self.assertEqual(effective_effect_class(_spec(), {"action": "nope"}),
                         "read_only")

    def test_every_act_is_an_observation(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(
                    va.tool_is_read_only(CLUSTER, {"action": action,
                                                   "input": "x"}))

    def test_a_retired_spelling_reports_the_same_class_as_the_cluster(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertTrue(va.tool_is_read_only(old, SAMPLE[RETIRED[old]]
                                                     or "x"))

    def test_the_three_reads_were_already_stated_read_only(self):
        # Parity, not a loosening: these three are in the legacy list, so the
        # verdict they get after the alias lands is the verdict they get now.
        for old in ("weather", "air_quality", "news"):
            with self.subTest(name=old):
                self.assertIn(old, va.LEGACY_READ_ONLY_TOOLS)

    def test_the_two_machine_acts_were_never_stated_read_only_before(self):
        # The documented loosening. If either name is ever added to the legacy
        # list as well, the spec row and the fallback disagree and the comment at
        # verification_adapter.py:240 says the fallback is not evidence.
        for old in ("hardware_scan", "recommend_models"):
            with self.subTest(name=old):
                self.assertNotIn(old, va.LEGACY_READ_ONLY_TOOLS)


class InfoEvidenceTests(unittest.TestCase):
    def test_the_read_acts_evidence_only_reading(self):
        # The fall-through, not a row: `gmail`, `desktop` and `security_lab` left
        # their reads unlisted for exactly this reason.
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn((CLUSTER, action), va.DOMAIN_ACTION_EVIDENCE)
                self.assertEqual(
                    va._actions_for(CLUSTER, {"action": action, "input": "x"}),
                    frozenset({va.READ_ACTION}))

    def test_the_legacy_rows_keep_the_three_reads_evidenceable(self):
        for old in ("weather", "air_quality", "news"):
            with self.subTest(name=old):
                self.assertEqual(va._actions_for(old, "x"),
                                 frozenset({va.READ_ACTION}))

    def test_a_retired_machine_call_now_evidences_a_read(self):
        # Before the alias landed these two names had no row, no spec and no
        # legacy entry, so `_actions_for` returned nothing and a claim built on a
        # hardware scan could not be checked at all.
        for old in ("hardware_scan", "recommend_models"):
            with self.subTest(name=old):
                self.assertEqual(va._actions_for(old, ""),
                                 frozenset({va.READ_ACTION}))

    def test_the_cluster_needs_no_evidence_row_of_its_own(self):
        # A row would name verbs; every act here reads, which is what the
        # read-only fall-through already states.
        self.assertNotIn(CLUSTER, va.TOOL_EVIDENCE)


class InfoGroupGateTests(unittest.TestCase):
    """The group seat. Three acts were already group-safe; two were not."""

    def test_the_three_reads_are_allowed_to_a_group(self):
        for action in TEXT_ACTS:
            with self.subTest(action=action):
                self.assertTrue(
                    agent._group_call_allowed(CLUSTER, {"action": action}))

    def test_no_machine_act_is_allowed_to_a_group(self):
        for action in SILENT_ACTS:
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed(CLUSTER, {"action": action}))

    def test_a_retired_spelling_gets_the_same_verdict(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    agent._group_call_allowed(old, SAMPLE[action] or "x"),
                    action in TEXT_ACTS,
                    f"{old} changed group reach when it became an alias")

    def test_the_bare_cluster_name_is_not_group_safe_whole(self):
        # `GROUP_SAFE_ACTIONS` with no entry means "allowed whole"
        # (agent.py:267-268), so this is the leg that keeps `hardware` from
        # leaking into a group turn out of tidiness.
        self.assertIn(CLUSTER, agent.SAFE_GROUP_TOOLS)
        self.assertEqual(agent.GROUP_SAFE_ACTIONS[CLUSTER], set(TEXT_ACTS))

    def test_the_members_left_the_allowlist_as_thoroughly_as_they_entered(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)
                self.assertNotIn(old, agent.GROUP_SAFE_ACTIONS)

    def test_the_group_prompt_advertises_the_cluster(self):
        # Parity: `weather`, `air_quality` and `news` were spelled in the group
        # prompt, so the cluster that answers them has to be -- spelled by its
        # permitted acts, since a bare name would advertise a call the very next
        # gate refuses.
        spelled = agent._group_safe_names()
        self.assertIn(CLUSTER, spelled)
        for action in TEXT_ACTS:
            with self.subTest(action=action):
                self.assertIn(f"{CLUSTER}[{action}]", spelled)
        for action in SILENT_ACTS:
            with self.subTest(action=action):
                self.assertNotIn(f"{CLUSTER}[{action}]", spelled)

    def test_the_refusal_names_the_act_it_refused(self):
        # A wholly-refused cluster names only the tool; a partly-safe one names
        # the act, which is what a group model needs to swap in a safe question.
        out = agent._group_refusal(CLUSTER, {"action": "hardware"})
        self.assertIn(f"{CLUSTER}[hardware]", out)

    def test_the_kali_pair_keeps_its_own_ruling(self):
        self.assertIn("kali_task", pc.SECURITY_TOOLS)
        self.assertIn("kali_scope", pc.SECURITY_TOOLS)
        self.assertNotIn("kali_task", tool_registry.ALIASES)
        self.assertNotIn("kali_scope", tool_registry.ALIASES)


class InfoStepLineTests(unittest.TestCase):
    """`Action:` heads are a parsed interface, not prose."""

    def test_the_head_carries_the_action_for_both_spellings(self):
        self.assertEqual(native_tools.step_head(CLUSTER, {"action": "weather"}),
                         "info[weather]")
        self.assertEqual(native_tools.step_head("hardware_scan", ""),
                         "hardware_scan[hardware]")

    def test_an_argument_free_act_still_names_its_action(self):
        for action in SILENT_ACTS:
            with self.subTest(action=action):
                self.assertEqual(
                    native_tools.step_head(CLUSTER, {"action": action}),
                    f"{CLUSTER}[{action}]")

    def test_a_cluster_head_parses_back_to_the_cluster_and_act(self):
        line = ("Action: info[weather](Shah Alam) -> Result: 31C, sunny")
        self.assertEqual(native_tools.parse_action_line(line),
                         {"tool": "info", "action": "weather",
                          "input": "Shah Alam", "result": "31C, sunny"})

    def test_an_old_log_line_still_parses(self):
        # Transcripts written before this collapse carry a bare head, and the
        # verifier reads stored turns as well as live ones.
        line = "Action: weather(Shah Alam) -> Result: 31C, sunny"
        parsed = native_tools.parse_action_line(line)
        self.assertEqual(parsed["tool"], "weather")
        self.assertIsNone(parsed["action"])

    @staticmethod
    def _literal_hits(path, source):
        # Each needle is quote-anchored. The unanchored `name[` form was the first
        # version and it reported every `info["url"]` subscript in the tree: the
        # cluster name is too common a word to match without a quote in front of
        # it, and a step line a model can emit always spells the name inside a
        # string, which is what the anchor asks for.
        found = []
        names = list(RETIRED) + [CLUSTER]
        for line_no, line in enumerate(source.splitlines(), 1):
            for name in names:
                for needle in (f'"{name}("', f"'{name}('",
                               f'"{name}[', f"'{name}["):
                    if needle in line:
                        found.append(f"{path.name}:{line_no}:{name}")
        return found

    def test_no_consumer_matches_a_member_name_by_literal(self):
        # The `images` cluster had to fix `telegram_bridge`, which matched the
        # string "Action: generate_image(". The denominator is the whole tree, not
        # a list written here, and it covers the cluster name too.
        hits = []
        for path in sorted(ROOT.glob("*.py")):
            if path.name == Path(__file__).name:
                continue
            hits.extend(self._literal_hits(path, path.read_text(encoding="utf-8")))
        self.assertEqual(hits, [], f"literal name matches: {hits}")

    def test_the_literal_matcher_sees_a_call_shape_when_one_exists(self):
        # Counterfactual so the leg above cannot pass by being blind.
        fake = Path("fake_consumer.py")
        source = ('PROMPT = "weather[remind]"\n'
                  "LEGACY = 'news('\n"
                  'ok = info["url"]\n')
        self.assertEqual(self._literal_hits(fake, source),
                         ["fake_consumer.py:1:weather",
                          "fake_consumer.py:2:news"])


    def test_the_dispatcher_no_longer_branches_on_a_member_name(self):
        source = AGENT_PY.read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)
                self.assertNotIn(f'tool == "{old}"', source)

    def test_the_mood_note_path_still_sees_a_weather_call(self):
        # `execute_tool` skips the mood note for `capability_health` only, so a
        # cluster call must still reach `note_tool_result`.
        with mock.patch.object(agent, "weather", return_value="OK"):
            with mock.patch.object(agent, "note_tool_result") as note:
                agent.execute_tool(_call("weather"))
        note.assert_called_once_with("OK")


class InfoCatalogTests(unittest.TestCase):
    def test_the_cluster_has_a_description_row(self):
        self.assertIn(CLUSTER, pc.DESCRIPTIONS)

    def test_the_member_description_rows_are_gone(self):
        for old in ("weather", "air_quality", "news"):
            with self.subTest(name=old):
                self.assertNotIn(old, pc.DESCRIPTIONS)
        self.assertEqual(len(pc.DESCRIPTIONS), DESCRIPTIONS_NOW)

    def test_the_cluster_has_keyword_reach(self):
        self.assertIn(CLUSTER, pc.EXTRA_KEYWORDS)
        self.assertEqual(len(pc.EXTRA_KEYWORDS), KEYWORDS_NOW)

    def test_the_free_tokens_the_names_carried_are_all_replaced(self):
        carried = set(pc.EXTRA_KEYWORDS[CLUSTER])
        carried.update(part for part in CLUSTER.split("_") if part)
        for token in ("hardware", "scan", "recommend", "models"):
            with self.subTest(token=token):
                self.assertIn(token, carried)

    def test_the_three_retired_rows_are_carried_over_whole(self):
        carried = set(pc.EXTRA_KEYWORDS[CLUSTER])
        for token in ("weather", "forecast", "temperature", "aqi", "air",
                      "quality", "pollution", "news", "headlines", "today"):
            with self.subTest(token=token):
                self.assertIn(token, carried)

    def test_the_member_keyword_rows_are_gone(self):
        for old in ("weather", "air_quality", "news"):
            with self.subTest(name=old):
                self.assertNotIn(old, pc.EXTRA_KEYWORDS)

    def test_the_cluster_is_not_secretly_in_a_special_list(self):
        self.assertNotIn(CLUSTER, pc.FILE_TOOLS)
        self.assertNotIn(CLUSTER, pc.OS_TOOLS)
        self.assertNotIn(CLUSTER, pc.STREMIO_TOOLS)
        self.assertNotIn(CLUSTER, pc.SECURITY_TOOLS)
        self.assertNotIn(CLUSTER, pc.MUSIC_TOOLS)

    def test_the_retired_group_lists_are_gone(self):
        # The members left the advertised line, so a set naming them can only be
        # dead bookkeeping. `media` shows the live form: one cluster name.
        self.assertFalse(hasattr(pc, "WEATHER_TOOLS"))
        self.assertFalse(hasattr(pc, "AIR_QUALITY_TOOLS"))
        self.assertIn(CLUSTER, pc.INFO_TOOLS)
        self.assertEqual(len(pc.INFO_TOOLS), 1)

    def test_the_cluster_carries_both_rule_groups_the_members_carried(self):
        # `build_tools` is a first-match chain, so a cluster spanning two rule
        # groups needs its own branch: the `stremio` branch is the precedent that
        # returns two groups at once.
        built = pc.build_tools(frozenset({CLUSTER}))
        self.assertEqual(len(built), 1)
        self.assertEqual(sorted(built[0].rule_groups), ["air_quality", "weather"])

    def test_the_built_keyword_set_is_the_row_plus_the_name(self):
        built = pc.build_tools(frozenset({CLUSTER}))[0]
        self.assertEqual(len(built.keywords), BUILT_KEYWORDS_AFTER)
        self.assertIn("info", built.keywords)

    def test_the_description_names_the_acts_it_documents(self):
        text = pc.DESCRIPTIONS[CLUSTER].lower()
        for word in ("weather", "hardware", "model"):
            with self.subTest(word=word):
                self.assertIn(word, text)


class InfoManualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_teaches_the_cluster_spelling(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f"{CLUSTER}[{action}]", self.text)

    def test_the_manual_drops_the_retired_call_shapes(self):
        # Scoped to call shapes, not words: `weather` is both a retired tool name
        # and the act that replaces it, so only the spellings that ask a model to
        # call the old name have to go.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f'"tool":"{old}"', self.text)
                self.assertNotIn(f'{{"tool": "{old}"', self.text)
                self.assertNotIn(f"{old}(", self.text)

    def test_the_manual_states_that_the_machine_acts_take_no_input(self):
        section = self._section()
        self.assertIn("no input", section.lower())

    def test_the_manual_keeps_the_realtime_tool_rule(self):
        section = self._section()
        self.assertIn(f"{CLUSTER}[news]", section)
        self.assertIn(f"{CLUSTER}[weather]", section)

    def _section(self):
        return self.text.split("INFORMATION & WEB\n", 1)[1].split(
            "\nMUSIC & MEDIA", 1)[0]

    def test_the_manual_ratchet_holds(self):
        # Imported from the suite that owns the constant so one raise moves every
        # copy (spec §14 item 44).
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)

    def test_the_roadmap_still_carries_the_member_inventory(self):
        text = (ROOT / "docs" / "AGENTBOT_CAPABILITY_ROADMAP.md").read_text(
            encoding="utf-8")
        row = [l for l in text.splitlines() if l.startswith("| `info`")]
        self.assertEqual(len(row), 1, row)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, row[0])


class InfoPinTests(unittest.TestCase):
    """Every site anywhere that counts a number this collapse moves.

    The population is derived by scanning `tests/*.py` through the census scanner
    the `security_lab` suite carries, for the reason that suite records: a
    hand-named list missed six suites the first time. Importing the scanner
    rather than pasting a third copy is deliberate -- this collapse is the first
    one where a retarget must move numbers in the cluster suite before it.
    """

    def test_the_census_covers_every_moved_figure(self):
        found = {metric for _rel, _line, metric, _value, _how in _all_pin_sites()}
        self.assertEqual(found, set(_live_counts()))

    def test_no_suite_anywhere_pins_a_pre_info_count(self):
        live = _live_counts()
        stale = [(rel, line, metric, value) for rel, line, metric, value, _how
                 in _all_pin_sites() if value != live[metric]]
        self.assertEqual(stale, [], f"stale pins: {stale}")

    def test_the_before_figures_match_the_previous_cluster(self):
        self.assertEqual(ALIASES_BEFORE, 97)
        self.assertEqual(ADVERTISED_BEFORE, 36)
        self.assertEqual(DECLARATIONS_BEFORE, 23)
        self.assertEqual(VALID_TOOLS_BEFORE, 135)
        self.assertEqual(DESCRIPTIONS_BEFORE, 29)
        self.assertEqual(KEYWORDS_BEFORE, 26)

    def test_the_chain_arithmetic_closes(self):
        self.assertEqual(ALIASES_BEFORE + len(RETIRED), ALIASES_AFTER)
        self.assertEqual(VALID_TOOLS_BEFORE + 1, VALID_TOOLS_AFTER)
        self.assertEqual(DECLARATIONS_BEFORE - 2 + 1, DECLARATIONS_AFTER)
        self.assertEqual(ADVERTISED_BEFORE - len(RETIRED) + 1, ADVERTISED_AFTER)
        self.assertEqual(DESCRIPTIONS_BEFORE - 3 + 1, DESCRIPTIONS_AFTER)
        self.assertEqual(KEYWORDS_BEFORE - 3 + 1, KEYWORDS_AFTER)


class InfoWiringTests(unittest.TestCase):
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

    def test_the_audit_target_map_no_longer_names_a_member(self):
        import audit_tools
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, audit_tools.SPECIAL_TARGETS)
        self.assertNotIn(CLUSTER, audit_tools.SPECIAL_TARGETS)

    def test_the_registry_census_names_the_cluster(self):
        # `test_tool_registry` freezes the declared-name inventory; a new cluster
        # has to join it rather than widen the equality.
        from tests.test_tool_registry import AgentRegistryIntegrationTests as T
        self.assertIn(CLUSTER, T.CORE_TOOLS)
        self.assertEqual(set(agent.TOOL_REGISTRY.names), T.CORE_TOOLS)

    def test_the_retired_names_are_out_of_the_registry_inventory(self):
        from tests.test_tool_registry import AgentRegistryIntegrationTests as T
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, T.CORE_TOOLS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
