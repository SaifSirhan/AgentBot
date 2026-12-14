"""Step 7: the four scan and quarantine names dispatch as one `security_lab` cluster.

Two silent breaks this suite exists for.

The first is the group gate. `agent._group_call_allowed` returns True whenever a
resolved name is in `SAFE_GROUP_TOOLS` and has **no** `GROUP_SAFE_ACTIONS` row
(agent.py:267-268). None of the four names is in that allowlist today, so adding
`security_lab` there without a row would hand a group turn a file-moving act it
never had. The suite pins the absence instead of pinning a row.

The second is the read-only classifier. `scan_file`, `scan_process` and
`list_quarantine` are pure observation, but nothing in the repo has ever stated
that: they are in neither `LEGACY_READ_ONLY_TOOLS` nor a spec, so
`verification_adapter._actions_for` returned an empty verb set for them and any
claim built on one was unverifiable rather than verified. The `action_effects`
map states it for the first time, which *loosens* the verifier for three acts.
That is a behaviour change, not a rename, so it is asserted here by name.

The fourth act takes no argument at all (`list_quarantine()`), which is why this
cluster uses the `desktop` handler-table shape with its `takes_text` column and
not the `images`/`input_control` three-tuple.
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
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
import security_tools as st
import tool_registry
import verification_adapter as va
from tool_registry import call_action, effective_effect_class

CLUSTER = "security_lab"
ACTIONS = ("process", "quarantine", "quarantine_list", "scan")

# Retired name -> the act that answers it.
RETIRED = {
    "scan_file": "scan",
    "scan_process": "process",
    "quarantine_file": "quarantine",
    "list_quarantine": "quarantine_list",
}

# The act -> the function on `security_tools` that answers it. Not an `agent`
# attribute: these four were the first cluster whose handlers never lived in
# agent.py, which is why the legacy arms reached into the module directly.
HANDLERS = {
    "scan": "scan_file",
    "process": "scan_process",
    "quarantine": "quarantine_file",
    "quarantine_list": "list_quarantine",
}
# The handler functions are named after the tools they served, so each one is
# now simultaneously an ALIASES key and the attribute the cluster dispatches to.
HANDLERS_REV = {v: k for k, v in HANDLERS.items()}

# Only the quarantine act mutates, and it only moves a file inside Downloads.
EFFECTS = {
    "scan": "read_only",
    "process": "read_only",
    "quarantine": "write",
    "quarantine_list": "read_only",
}

# `quarantine_list` is the one act with no argument, so its floor is 0. The other
# three are 1 for the reason `images` recorded: each handler already refuses an
# empty argument in its own words ("ERROR: no path given", "ERROR: give a process
# name or PID"), and a floor that tried to describe a full path would replace
# that sentence with a dispatcher string.
MIN_LENGTHS = {"scan": 1, "process": 1, "quarantine": 1, "quarantine_list": 0}

SAMPLE = {
    "scan": "C:\\Users\\USER\\Downloads\\suspect.exe",
    "process": "svchost",
    "quarantine": "C:\\Users\\USER\\Downloads\\suspect.exe",
    "quarantine_list": "",
}

# The four figures this collapse moves, and the chain it joins.
VALID_TOOLS_BEFORE, VALID_TOOLS_AFTER = 134, 135
ALIASES_BEFORE, ALIASES_AFTER = 93, 97
DECLARATIONS_BEFORE, DECLARATIONS_AFTER = 22, 23
ADVERTISED_BEFORE, ADVERTISED_AFTER = 39, 36
# Catalog figures: three of the four names had a DESCRIPTIONS row
# (`list_quarantine` had none) and none had an EXTRA_KEYWORDS row.
DESCRIPTIONS_BEFORE, DESCRIPTIONS_AFTER = 31, 29
# Three of the four sat in FILE_TOOLS; `scan_process` was never listed there.
FILE_TOOLS_BEFORE, FILE_TOOLS_AFTER = 8, 5
KEYWORDS_BEFORE, KEYWORDS_AFTER = 25, 26
# The live census, which the `info` collapse moved: five alias rows and one valid
# name added, one declaration removed (`weather` and `news` carried specs and the
# cluster carries one), four advertised names out net (five members leave, one
# cluster row enters) and two catalog rows fewer, because three DESCRIPTIONS rows
# and three EXTRA_KEYWORDS rows became one each. The `skills` collapse moved them
# again: ten alias rows and one valid name added, one declaration more, nine
# advertised names out net (ten members leave, one cluster row enters) and three
# DESCRIPTIONS rows fewer, because four member rows became one cluster row while
# EXTRA_KEYWORDS kept its length by trading the member row for the cluster row. The
# Phase 6b `calendar` cluster moved them once more: one declaration, one valid name,
# one advertised row and one row in each catalog table added, and no alias row,
# because it retires no spelling at all.
# The *_AFTER pair above stays the history `test_the_chain_arithmetic_closes` reads.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site.
DECLARATIONS_NOW, ALIASES_NOW = 25, 112
VALID_TOOLS_NOW, ADVERTISED_NOW = 139, 25
# `presence` added a row to each catalog table and a name to `OS_TOOLS` on
# 2026-12-14, and retired nothing.
DESCRIPTIONS_NOW, KEYWORDS_NOW = 26, 26
# Also live: the `skills` collapse took the two spellings still listed there,
# `watch_folder` and `stop_watching`, out with its other members, so the set now
# holds the three members `test_the_chain_arithmetic_closes` never reads.
FILE_TOOLS_NOW = 3


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    payload = {"action": action}
    argument = SAMPLE[action] if text is None else text
    if argument or text is not None:
        payload["input"] = argument
    return {"tool": CLUSTER, **payload}


def _flat(name, text=...):
    """A retired spelling, in the flat shape that name always took."""
    argument = SAMPLE[RETIRED[name]] if text is ... else text
    if not argument and RETIRED[name] == "quarantine_list":
        return {"tool": name}
    return {"tool": name, "input": argument}


def _spec():
    return agent.TOOL_REGISTRY.get(CLUSTER)


def _toolspec_sites():
    """Tool declarations by AST, in agent.py and in tools/."""
    return _census.sites()


class SecurityLabRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())

    def test_the_collapse_adds_exactly_one_declaration(self):
        # The live census, so the figure carries the `info` collapse too; the
        # one-declaration delta this cluster landed is kept by the chain leg.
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
        # Recorded prompts and stored lessons still spell the old names, and each
        # is resolved by `call_action` before it is checked.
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

    def test_the_cluster_stays_visible_like_the_names_it_replaces(self):
        # The Kali pair is hidden until a security turn says so; these four names
        # were never hidden, and the ruling for this step leaves that asymmetry
        # alone. Putting the cluster in `SECURITY_TOOLS` would silently drop a
        # malware scan from every ordinary prompt.
        self.assertNotIn(CLUSTER, pc.SECURITY_TOOLS)
        self.assertIn(CLUSTER, [n.strip() for n in
                                agent._PROMPT_TOOL_NAMES.split(",")])

    def test_the_spec_describes_every_action_in_words(self):
        description = _spec().description
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, description)

    def test_the_spec_declares_the_worst_act_as_its_class(self):
        self.assertEqual(_spec().effect_class, "write")
        worst = max(EFFECTS.values(), key=lambda c: tool_registry.SEVERITY[c])
        self.assertEqual(_spec().effect_class, worst)

    def test_the_timeout_is_the_house_label_and_names_no_network(self):
        # `scan_process` sweeps `net_connections(kind="inet")` for up to five
        # matches, which is the slowest leg here; nothing in the cluster issues an
        # HTTP call, so unlike `images` the number is not pinned to a request
        # timeout. It is printed in the advertised line and enforces nothing.
        self.assertEqual(_spec().timeout, 45)

    def test_the_cluster_takes_an_envelope_not_a_bare_string(self):
        self.assertIn(CLUSTER, agent.OBJECT_INPUT_TOOLS)

    def test_no_member_is_an_object_input_member(self):
        # None of the four ever took a structured object, so a flat call must keep
        # its text rather than be re-nested under `input`.
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn((CLUSTER, action), agent.OBJECT_INPUT_MEMBERS)

    def test_the_spec_is_batchable_under_the_same_rules_as_its_siblings(self):
        mode, refusal = tool_registry.batch_execution_mode(
            [_call("scan")], agent.TOOL_REGISTRY)
        self.assertIsNone(refusal)
        self.assertIn(mode, (tool_registry.BATCH_PARALLEL,
                             tool_registry.BATCH_SEQUENTIAL))

    def test_a_native_call_reaches_the_handler_with_its_action(self):
        # The `images` cluster shipped in step 6 with an `OBJECT_INPUT_TOOLS` row
        # missing, which made every native call to it die on `required:
        # ["action"]` while the text protocol worked (spec §9.20). Membership is
        # proven above; this leg proves what the row is for.
        envelope = {"action": "scan", "input": "C:\\x\\a.exe"}
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER, "arguments": json.dumps(envelope)}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": envelope}])
        with mock.patch.object(st, "scan_file", return_value="PATCHED") as h:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        h.assert_called_once_with("C:\\x\\a.exe")

    def test_the_act_is_lost_without_the_envelope_row(self):
        # The counterfactual, so the leg above is not vacuous: hand the same call
        # to a translate layer that does not know the cluster is object-input and
        # only the string survives. Nothing raises here, which is exactly how step
        # 6 got away with it.
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER,
                         "arguments": json.dumps({"action": "scan",
                                                  "input": "C:\\x\\a.exe"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=())
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": "C:\\x\\a.exe"}])
        with mock.patch.object(st, "scan_file") as handler:
            out = agent._execute_tool_impl(actions[0])
        self.assertIn("ERROR", out)
        handler.assert_not_called()

    def test_a_retired_name_arrives_native_as_the_cluster_act(self):
        # The provider advertises the cluster, but a model that echoes an old flat
        # name still has to reach the right act. There the action comes from the
        # alias rather than the envelope, so it survives even though `scan_file` is
        # not itself an object-input tool.
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": "scan_process",
                         "arguments": json.dumps({"input": "svchost"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": "svchost",
                                    "action": "process"}])
        with mock.patch.object(st, "scan_process",
                               return_value="PATCHED") as handler:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        handler.assert_called_once_with("svchost")


class SecurityLabAliasTests(unittest.TestCase):
    def test_the_alias_table_holds_the_live_total(self):
        # Was `adds_exactly_four_alias_rows`; the four rows this cluster added are
        # the chain leg's job, and the live total moved again when `info` landed.
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_NOW)

    def test_each_retired_name_resolves_to_its_action(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, "x"), (CLUSTER, action))

    def test_a_retired_name_still_dispatches_to_its_handler(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                with mock.patch.object(st, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_flat(old))
                self.assertEqual(out, "OK")
                if MIN_LENGTHS[action]:
                    handler.assert_called_once_with(SAMPLE[action])
                else:
                    handler.assert_called_once_with()

    def test_the_handler_functions_stay_reachable_for_the_gui(self):
        # The GUI's `/scan`, `/quarantine` and `/quarantine-list` slash commands
        # call these functions directly (agent_gui_qt.py:6356-6369) without going
        # through the tool layer, so the functions must stay module attributes.
        # Unlike the other clusters, each handler's name is now also an ALIASES
        # key, because `security_tools` names its functions after the tools they
        # served. That coincidence is harmless: ALIASES is keyed by the name the
        # model calls, while the cluster reaches the handler by attribute on
        # `security_tools`, so the two namespaces never meet.
        for handler in HANDLERS.values():
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(st, handler, None)))
                self.assertEqual(tool_registry.ALIASES.get(handler),
                                 (CLUSTER, HANDLERS_REV[handler]))

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(st, "scan_file") as handler:
            out = agent.execute_tool(
                {"tool": CLUSTER, "action": "delete", "input": "C:\\x"})
        self.assertIn("ERROR", out)
        self.assertIn(CLUSTER, out)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)
        handler.assert_not_called()


class SecurityLabDispatchTests(unittest.TestCase):
    def test_each_action_reaches_its_handler_with_the_input(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(st, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_call(action))
                self.assertEqual(out, "OK")
                if MIN_LENGTHS[action]:
                    handler.assert_called_once_with(SAMPLE[action])
                else:
                    handler.assert_called_once_with()

    def test_the_argument_free_act_needs_no_input_key(self):
        # The manual teaches `security_lab[quarantine_list]` with no argument, so a
        # payload that omits `input` outright has to reach the handler too.
        with mock.patch.object(st, "list_quarantine",
                               return_value="OK") as handler:
            out = agent._execute_tool_impl({"tool": CLUSTER,
                                            "action": "quarantine_list"})
        self.assertEqual(out, "OK")
        handler.assert_called_once_with()

    def test_an_empty_input_is_refused_only_where_it_is_useless(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(st, HANDLERS[action]) as handler:
                    out = agent._execute_tool_impl(_call(action, ""))
                if MIN_LENGTHS[action]:
                    self.assertIn("ERROR", out)
                    self.assertIn(action, out)
                    handler.assert_not_called()
                else:
                    self.assertNotIn("ERROR", out)
                    handler.assert_called_once_with()

    def test_whitespace_alone_does_not_satisfy_a_floor(self):
        # The floor is measured after stripping. `scan_file` already stripped its
        # argument and answered "ERROR: no path given" for whitespace, so the act
        # still refuses; what changes is which sentence the model reads. Same ruling
        # `images` and `desktop` kept for an empty argument.
        for action in ("scan", "process", "quarantine"):
            with self.subTest(action=action):
                with mock.patch.object(st, HANDLERS[action]) as handler:
                    out = agent._execute_tool_impl(_call(action, "   "))
                self.assertIn("ERROR", out)
                handler.assert_not_called()

    def test_a_bare_string_is_not_guessed_into_an_act(self):
        # The retired name took a bare string, so
        # `{"tool": "scan_file", "input": "C:\\x"}` was a whole call. The cluster
        # cannot infer `scan` from the absence of an action.
        with mock.patch.object(st, "scan_file") as handler:
            out = agent.security_lab_tool("C:\\Users\\x\\a.exe")
        self.assertIn("ERROR", out)
        handler.assert_not_called()
        with mock.patch.object(st, "scan_file", return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl({"tool": "scan_file",
                                          "input": "C:\\x\\a.exe"}), "OK")
        handler.assert_called_once_with("C:\\x\\a.exe")

    def test_a_patched_handler_answers_a_cluster_call(self):
        # The handler is resolved from `security_tools` at call time, so the
        # suite's patches work and a monkeypatched production module still answers.
        with mock.patch.object(st, "scan_process", return_value="PATCHED"):
            self.assertEqual(
                agent._execute_tool_impl(_call("process")), "PATCHED")

    def test_a_cluster_quarantine_never_moves_a_file_in_a_unit_run(self):
        # Every leg above patches the handler, so nothing here should reach
        # `shutil.move`. This leg deliberately does not patch it and gives the act a
        # path that does not exist: the real handler must refuse on its own check
        # rather than quarantine anything on this machine.
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "definitely-not-here.exe")
            out = agent._execute_tool_impl(_call("quarantine", missing))
            self.assertIn("ERROR", out)
            self.assertEqual(os.listdir(tmp), [])


class SecurityLabBatchTests(unittest.TestCase):
    """The per-action class has to reach the batch scheduler, not just the catalog."""

    def _mode(self, items):
        return tool_registry.batch_execution_mode(items, agent.TOOL_REGISTRY)

    def test_two_scans_batch_in_parallel(self):
        mode, refusal = self._mode([
            _call("scan", "a.exe"),
            _call("scan", "b.exe"),
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_a_retired_read_batches_like_the_cluster(self):
        mode, refusal = self._mode([
            {"tool": "scan_file", "input": "a.exe"},
            {"tool": "list_quarantine"},
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_the_three_reads_batch_together(self):
        mode, refusal = self._mode([
            _call("scan", "a.exe"), _call("process", "svchost"),
            _call("quarantine_list"),
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_two_mutations_never_batch_in_parallel(self):
        mode, refusal = self._mode([_call("quarantine", "a.exe"),
                                     _call("quarantine", "b.exe")])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_SEQUENTIAL, None))

    def test_a_read_alongside_a_quarantine_is_sequential(self):
        # The read is safe to repeat; the move is not, and it is the move the user
        # has to be shown a scan for before agreeing to.
        mode, refusal = self._mode([_call("scan", "a.exe"),
                                    _call("quarantine", "a.exe")])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_SEQUENTIAL, None))

    def test_the_batch_cap_applies_to_the_cluster(self):
        items = [_call("scan", "a.exe")] * (tool_registry.MAX_BATCH_ACTIONS + 1)
        mode, refusal = self._mode(items)
        self.assertIsNone(mode)
        self.assertEqual(refusal, tool_registry.BATCH_SIZE_ERROR)


class SecurityLabEffectClassTests(unittest.TestCase):
    def test_each_action_carries_its_own_class(self):
        spec = _spec()
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}), effect)

    def test_an_unknown_action_keeps_the_declared_worst(self):
        self.assertEqual(effective_effect_class(_spec(), {"action": "nope"}),
                         "write")

    def test_only_the_quarantine_act_is_not_an_observation(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(
                    va.tool_is_read_only(CLUSTER, {"action": action,
                                                   "input": "x"}),
                    action != "quarantine")

    def test_a_retired_spelling_reports_the_same_class_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    va.tool_is_read_only(old, SAMPLE[action] or "x"),
                    EFFECTS[action] == "read_only")

    def test_the_three_reads_were_never_stated_read_only_before(self):
        # If one of these names is ever added to the legacy list as well, the spec
        # row and the fallback disagree and the comment at
        # verification_adapter.py:240 says the fallback is not evidence.
        for old in ("scan_file", "scan_process", "list_quarantine"):
            with self.subTest(name=old):
                self.assertNotIn(old, va.LEGACY_READ_ONLY_TOOLS)

    def test_the_move_act_was_already_known_not_read_only(self):
        self.assertNotIn("quarantine_file", va.LEGACY_READ_ONLY_TOOLS)


class SecurityLabEvidenceTests(unittest.TestCase):
    def test_the_flat_move_row_is_kept_for_recorded_names(self):
        # `_actions_for` consults TOOL_EVIDENCE by the raw name first
        # (verification_adapter.py:370), so a recorded `quarantine_file` call
        # keeps its verb whatever this file does.
        self.assertIn("quarantine_file", va.TOOL_EVIDENCE)
        self.assertEqual(va.TOOL_EVIDENCE["quarantine_file"], frozenset({"move"}))

    def test_the_cluster_move_act_inherits_the_member_verb(self):
        self.assertEqual(
            va.DOMAIN_ACTION_EVIDENCE[(CLUSTER, "quarantine")],
            va.TOOL_EVIDENCE["quarantine_file"])

    def test_a_cluster_move_claims_what_the_flat_move_claimed(self):
        self.assertEqual(
            va._actions_for("quarantine_file", "C:\\x\\a.exe"),
            va._actions_for(CLUSTER, {"action": "quarantine",
                                      "input": "C:\\x\\a.exe"}))

    def test_the_read_acts_evidence_only_reading(self):
        # The fall-through, not a row: `gmail` and `desktop` left their reads
        # unlisted for exactly this reason.
        for action in ("scan", "process", "quarantine_list"):
            with self.subTest(action=action):
                self.assertNotIn((CLUSTER, action), va.DOMAIN_ACTION_EVIDENCE)
                self.assertEqual(
                    va._actions_for(CLUSTER, {"action": action, "input": "x"}),
                    frozenset({va.READ_ACTION}))

    def test_the_move_act_does_not_inherit_the_read_fallthrough(self):
        verbs = va._actions_for(CLUSTER, {"action": "quarantine",
                                          "input": "C:\\x\\a.exe"})
        self.assertNotIn(va.READ_ACTION, verbs)
        self.assertIn("move", verbs)

    def test_a_retired_read_now_evidences_a_read(self):
        # The documented loosening. Before the alias landed these three names had
        # no row, no spec and no legacy entry, so `_actions_for` returned nothing.
        for old in ("scan_file", "scan_process", "list_quarantine"):
            with self.subTest(name=old):
                self.assertEqual(va._actions_for(old, "x"),
                                 frozenset({va.READ_ACTION}))

    def test_a_retired_move_still_evidences_a_move_not_a_read(self):
        self.assertEqual(va._actions_for("quarantine_file", "C:\\x"),
                         frozenset({"move"}))


class SecurityLabGroupGateTests(unittest.TestCase):
    """The security seat. Nothing here may open to a group turn."""

    def test_no_act_is_allowed_to_a_group(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed(CLUSTER, {"action": action}))

    def test_a_retired_spelling_gets_the_same_verdict(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertFalse(
                    agent._group_call_allowed(old, SAMPLE[RETIRED[old]] or "x"),
                    f"{old} opened up when it became an alias")

    def test_the_bare_cluster_name_is_not_group_safe_whole(self):
        # `GROUP_SAFE_ACTIONS` with no entry means "allowed whole"
        # (agent.py:267-268), so this assertion is the one that keeps the
        # allowlist from being extended out of tidiness.
        self.assertNotIn(CLUSTER, agent.SAFE_GROUP_TOOLS)
        self.assertNotIn(CLUSTER, agent.GROUP_SAFE_ACTIONS)

    def test_the_members_left_the_allowlist_as_thoroughly_as_they_entered(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)
                self.assertNotIn(old, agent.GROUP_SAFE_ACTIONS)

    def test_the_group_prompt_does_not_advertise_the_cluster(self):
        spelled = agent._group_safe_names()
        self.assertNotIn(CLUSTER, spelled)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, spelled)

    def test_the_kali_pair_keeps_its_own_ruling(self):
        # This step was scoped to leave Kali alone: the pair stays hidden from
        # ordinary prompts and keeps its own names.
        self.assertIn("kali_task", pc.SECURITY_TOOLS)
        self.assertIn("kali_scope", pc.SECURITY_TOOLS)
        self.assertNotIn("kali_task", tool_registry.ALIASES)
        self.assertNotIn("kali_scope", tool_registry.ALIASES)


class SecurityLabStepLineTests(unittest.TestCase):
    """`Action:` heads are a parsed interface, not prose."""

    def test_the_head_carries_the_action_for_both_spellings(self):
        self.assertEqual(native_tools.step_head(CLUSTER, {"action": "scan"}),
                         "security_lab[scan]")
        self.assertEqual(native_tools.step_head("scan_file", "C:\\x"),
                         "scan_file[scan]")

    def test_the_argument_free_act_still_names_its_action(self):
        self.assertEqual(
            native_tools.step_head(CLUSTER, {"action": "quarantine_list"}),
            "security_lab[quarantine_list]")

    def test_a_cluster_head_parses_back_to_the_cluster_and_act(self):
        line = ("Action: security_lab[scan](C:\\x\\a.exe) -> "
                "Result: === Scan report: a.exe ===")
        self.assertEqual(native_tools.parse_action_line(line),
                         {"tool": "security_lab", "action": "scan",
                          "input": "C:\\x\\a.exe",
                          "result": "=== Scan report: a.exe ==="})

    def test_an_old_log_line_still_parses(self):
        # Transcripts written before any collapse carry a bare head, and the
        # verifier reads stored turns as well as live ones.
        line = "Action: scan_file(C:\\x\\a.exe) -> Result: LIKELY CLEAN"
        parsed = native_tools.parse_action_line(line)
        self.assertEqual(parsed["tool"], "scan_file")
        self.assertIsNone(parsed["action"])

    def test_no_consumer_matches_a_member_name_by_literal(self):
        # The `images` cluster had to fix `telegram_bridge`, which matched the
        # string "Action: generate_image(". The denominator here is the whole tree:
        # no non-test file may keep a literal that a cluster head would stop
        # matching. Proven against the tree, not against a list written in this
        # file, and it covers the cluster name too so a future edit cannot add one.
        names = list(RETIRED) + [CLUSTER]
        hits = []
        for path in sorted(ROOT.glob("*.py")):
            if path.name == Path(__file__).name:
                continue
            source = path.read_text(encoding="utf-8")
            for line_no, line in enumerate(source.splitlines(), 1):
                for name in names:
                    if (f'"{name}("' in line or f"'{name}('" in line
                            or f"{name}[" in line):
                        hits.append(f"{path.name}:{line_no}:{name}")
        self.assertEqual(hits, [], f"literal name matches: {hits}")


class SecurityLabCatalogTests(unittest.TestCase):
    def test_the_cluster_has_a_description_row(self):
        self.assertIn(CLUSTER, pc.DESCRIPTIONS)

    def test_the_member_description_rows_are_gone(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.DESCRIPTIONS)
        self.assertEqual(len(pc.DESCRIPTIONS), DESCRIPTIONS_NOW)

    def test_the_cluster_has_keyword_reach(self):
        # Each retired name got tokens free from its own spelling
        # (prompt_catalog.py:241): `scan`, `file`, `process`, `quarantine`,
        # `list`. A rowless cluster would keep only `security` and `lab`, so
        # "quarantine that file" would lose the reach it has today.
        self.assertIn(CLUSTER, pc.EXTRA_KEYWORDS)
        self.assertEqual(len(pc.EXTRA_KEYWORDS), KEYWORDS_NOW)

    def test_the_free_tokens_the_names_carried_are_all_replaced(self):
        carried = set(pc.EXTRA_KEYWORDS[CLUSTER])
        carried.update(part for part in CLUSTER.split("_") if part)
        for token in ("scan", "file", "process", "quarantine", "list"):
            with self.subTest(token=token):
                self.assertIn(token, carried)

    def test_the_member_keyword_rows_are_gone(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.EXTRA_KEYWORDS)

    def test_the_cluster_is_not_secretly_in_a_special_list(self):
        self.assertNotIn(CLUSTER, pc.FILE_TOOLS)
        self.assertNotIn(CLUSTER, pc.OS_TOOLS)
        self.assertNotIn(CLUSTER, pc.STREMIO_TOOLS)
        self.assertNotIn(CLUSTER, pc.SECURITY_TOOLS)

    def test_the_members_leave_the_file_group(self):
        # `rule_groups` is validated but never rendered, so this is bookkeeping
        # rather than behaviour. Three of the four were listed; `scan_process` never
        # was, so the set loses three and gains none, leaving `watch_folder` and
        # `stop_watching` beside the four ordinary file names. The `skills`
        # collapse then took those two members out too, so the live set is the
        # `*_AFTER` figure minus two; the arithmetic leg still reads the pair.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.FILE_TOOLS)
        self.assertEqual(len(pc.FILE_TOOLS), FILE_TOOLS_NOW)

    def test_the_description_names_the_act_it_documents(self):
        text = pc.DESCRIPTIONS[CLUSTER].lower()
        self.assertIn("quarantine", text)
        self.assertIn("scan", text)


class SecurityLabManualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_teaches_the_cluster_spelling(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f"{CLUSTER}[{action}]", self.text)

    def test_the_manual_drops_the_retired_names(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, self.text)

    def test_the_manual_keeps_the_confirm_before_quarantine_rule(self):
        # The one safety sentence in the section: scan first, ask, then move. It
        # named `scan_file` and must survive the rename pointing at the act.
        section = self.text.split("SECURITY\n", 1)[1].split("\nDOCUMENTS", 1)[0]
        self.assertIn("confirm", section.lower())
        self.assertIn(f"{CLUSTER}[scan]", section)

    def test_the_manual_states_that_quarantine_list_takes_no_input(self):
        section = self.text.split("SECURITY\n", 1)[1].split("\nDOCUMENTS", 1)[0]
        self.assertIn("no input", section.lower())

    def test_the_manual_ratchet_holds(self):
        # Imported from the suite that owns the constant so one raise moves every
        # copy (spec §14 item 44).
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)

    def test_the_roadmap_still_carries_the_member_inventory(self):
        text = (ROOT / "docs" / "AGENTBOT_CAPABILITY_ROADMAP.md").read_text(
            encoding="utf-8")
        row = [l for l in text.splitlines() if l.startswith("| `security_lab`")]
        self.assertEqual(len(row), 1, row)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, row[0])


def _live_counts():
    """The figures this collapse moves, read from the live tree.

    The four catalog totals are here because the `skills` collapse moved three of
    them and the scanner can now see a leg that pins any of them; a suite that
    leaves one out would be told its census is incomplete.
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
            # `ALIASES_BEFORE, ALIASES_AFTER = 93, 97` pins the same figure the
            # single-target form does. The first version of this scanner read only
            # single assignments, so the suite that owns it was the one suite whose
            # stale legs it could not see.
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


class SecurityLabPinTests(unittest.TestCase):
    """Every site anywhere that counts a number this collapse moves.

    The population is derived by scanning `tests/*.py`, not from a list written
    here, for the reason the `images` suite recorded: a hand-named list missed six
    suites the first time.
    """

    def test_the_census_scanner_sees_a_wrong_number(self):
        # Probe integrity first: a scanner that finds nothing also proves nothing.
        # The tuple assignment and the `pc.` attribute are in the probe so a future
        # copy of this scanner cannot quietly lose either.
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

    def test_no_suite_anywhere_pins_a_pre_security_lab_count(self):
        live = _live_counts()
        stale = [(rel, line, metric, value) for rel, line, metric, value, _how
                 in _all_pin_sites() if value != live[metric]]
        self.assertEqual(stale, [], f"stale pins: {stale}")

    def test_the_live_declaration_census_agrees(self):
        self.assertEqual(len(agent.TOOL_REGISTRY), DECLARATIONS_NOW)

    def test_the_before_figures_match_the_previous_cluster(self):
        # A chain is only honest if each link's `before` is the last link's `after`.
        self.assertEqual(ALIASES_BEFORE, 93)
        self.assertEqual(ADVERTISED_BEFORE, 39)
        self.assertEqual(DECLARATIONS_BEFORE, 22)
        self.assertEqual(VALID_TOOLS_BEFORE, 134)
        self.assertEqual(DESCRIPTIONS_BEFORE, 31)
        self.assertEqual(FILE_TOOLS_BEFORE, 8)
        self.assertEqual(KEYWORDS_BEFORE, 25)

    def test_the_chain_arithmetic_closes(self):
        self.assertEqual(ALIASES_BEFORE + len(RETIRED), ALIASES_AFTER)
        self.assertEqual(VALID_TOOLS_BEFORE + 1, VALID_TOOLS_AFTER)
        self.assertEqual(DECLARATIONS_BEFORE + 1, DECLARATIONS_AFTER)
        self.assertEqual(ADVERTISED_BEFORE - len(RETIRED) + 1, ADVERTISED_AFTER)
        self.assertEqual(DESCRIPTIONS_BEFORE - 3 + 1, DESCRIPTIONS_AFTER)
        self.assertEqual(FILE_TOOLS_BEFORE - 3, FILE_TOOLS_AFTER)
        self.assertEqual(KEYWORDS_BEFORE + 1, KEYWORDS_AFTER)


class SecurityLabWiringTests(unittest.TestCase):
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
        # `SPECIAL_TARGETS` exists for names agent.py does not carry as a global.
        # Once the cluster answers them, a row would hide the fact that the name is
        # reachable only through ALIASES -- the reason the memory members were
        # dropped from it.
        import audit_tools
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, audit_tools.SPECIAL_TARGETS)
        self.assertNotIn(CLUSTER, audit_tools.SPECIAL_TARGETS)

    def test_the_dispatcher_no_longer_branches_on_a_member_name(self):
        source = AGENT_PY.read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)
                self.assertNotIn(f'tool == "{old}"', source)

    def test_the_registry_census_names_the_cluster(self):
        # `test_tool_registry` freezes the declared-name inventory; a new cluster
        # has to join it rather than widen the equality.
        from tests.test_tool_registry import AgentRegistryIntegrationTests as T
        self.assertIn(CLUSTER, T.CORE_TOOLS)
        self.assertEqual(set(agent.TOOL_REGISTRY.names), T.CORE_TOOLS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
