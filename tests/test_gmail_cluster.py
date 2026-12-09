"""Step 6, cluster 5: the `gmail` namespace collapse (spec §4, §9.14).

Run: python -m unittest tests.test_gmail_cluster -v

Nothing in this file may reach the Gmail API. The three handlers are patched at
the `agent` level, and the one class that lets a real handler run patches
`gmail_tool._get_service`, the function that builds the authenticated client, so
a refused call is shown to stop before any connection opens. The library's own
scopes are read-only (`gmail_tool.py:34`), so nothing here could mutate a
mailbox even if a call escaped.
"""
import ast
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import gmail_tool
import native_tools
import prompt_catalog as pc
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, MAX_BATCH_ACTIONS,
    batch_execution_mode, call_action, effective_effect_class,
    effective_is_polling,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"
AGENT_PY = ROOT / "agent.py"

ACTIONS = ("unread", "read", "search")

# Every retired name, and the action it must resolve to.
RETIRED = {
    "gmail_unread": "unread",
    "gmail_read": "read",
    "gmail_search": "search",
}
RETIRED_INV = {action: name for name, action in RETIRED.items()}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "unread": "gmail_unread",
    "read": "gmail_read",
    "search": "gmail_search",
}

# One representative input per action, in the format its handler parses.
SAMPLE = {
    "unread": "5",
    "read": "18fd3c2a9b91c4d0",
    "search": "invoice",
}

# The registry count before this cluster (spec §9.13) and after it. `gmail` is
# the first step-6 cluster whose members were all `elif` branches, so the cluster
# row is a new declaration rather than a trade.
DECLARATIONS_BEFORE = 21
DECLARATIONS_AFTER = 22
# The live census. `documents` raised it by one after gmail landed and the
# `desktop` cluster raised it again to 24; the `input_control` cluster brought it
# back down to 21 by trading four member specs for one cluster row, `images` took
# it back to 22 by adding a cluster row of its own, `security_lab` added one more
# and `info` merged the two specs `weather` and `news` carried into one cluster
# row, then `skills` added a cluster row of its own to reach 23. The one-row delta
# credited to gmail stays recorded in the pair above.
DECLARATIONS_NOW = 23


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "gmail", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("gmail")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _toolspec_sites():
    """Count `ToolSpec(` call sites by AST, not by recall or by registry len."""
    tree = ast.parse(AGENT_PY.read_text(encoding="utf-8"))
    count = 0
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "ToolSpec"):
            count += 1
    return count


class GmailRegistryTests(unittest.TestCase):
    """spec §5.1: one row, and the retired names leave the advertised set."""

    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())
        self.assertIn("gmail", agent.TOOL_REGISTRY.names)

    def test_the_collapse_adds_one_declaration(self):
        # The honest difference from `memory` and `telegram`: none of the three
        # gmail names ever held a ToolSpec, so nothing is traded for the cluster
        # row. This is the first step-6 cluster that raises the count, 21 to 22.
        # The live census is the constant above: `documents` and `desktop` each
        # raised it the same way, and `input_control` traded four member specs for
        # one cluster row to bring it back to 21.
        self.assertEqual(len(agent.TOOL_REGISTRY), DECLARATIONS_NOW)
        self.assertEqual(_toolspec_sites(), DECLARATIONS_NOW)
        self.assertEqual(DECLARATIONS_AFTER, DECLARATIONS_BEFORE + 1)

    def test_no_gmail_member_is_registered(self):
        declared = set(agent.TOOL_REGISTRY.names)
        for old in RETIRED:
            self.assertNotIn(old, declared, old)

    def test_the_cluster_declares_the_worst_member_class(self):
        spec = _spec()
        self.assertEqual(spec.effect_class, "read_only")
        self.assertEqual(
            spec.effect_class,
            max(spec.action_effects.values(),
                key=lambda effect: tool_registry.SEVERITY[effect]))

    def test_every_action_is_a_read(self):
        spec = _spec()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(effective_effect_class(spec, _call(action)),
                                 "read_only", action)

    def test_the_library_itself_is_limited_to_reads(self):
        # The cluster declares three reads because the OAuth scope allows nothing
        # else. If the scope ever widens to gmail.modify, this leg goes red before
        # the registry quietly keeps saying read_only.
        self.assertEqual(gmail_tool.SCOPES,
                         ["https://www.googleapis.com/auth/gmail.readonly"])

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Coarse but harmless here: the declared worst *is* the read, so a
        # hypothetical fourth act could not be downgraded by a missing row.
        self.assertEqual(
            effective_effect_class(_spec(), _call("send", "x")), "read_only")

    def test_the_timeout_covers_an_unread_sweep_not_just_one_request(self):
        # `check_unread` is one list plus one get per message, up to twenty
        # (gmail_tool.py:113-131), so the cluster is not sized by a single round
        # trip like `weather`'s 20 s. It carries the 45 s `memory`, `system` and
        # `telegram` already use; no live Gmail call was made to measure it.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_names_every_action_and_nothing_else(self):
        schema = _spec().input_schema
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(ACTIONS))
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["input"]["type"], "string")

    def test_the_cluster_is_an_object_input_tool(self):
        # The native bridge stringifies an envelope it does not recognise, which
        # would drop the action before the dispatcher ever sees it.
        self.assertIn("gmail", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("gmail", agent.VALID_TOOLS)

    def test_no_gmail_member_takes_an_object_input(self):
        # All three handlers parse a string; `unread` parses an int *out of* it.
        self.assertEqual(
            {pair for pair in agent.OBJECT_INPUT_MEMBERS if pair[0] == "gmail"},
            set())

    def test_the_cluster_is_not_advertised_by_the_native_catalog_twice(self):
        heads = [spec["function"]["name"] for spec in native_tools.build_specs(
            agent._available_tool_names(), registry=agent.TOOL_REGISTRY)]
        self.assertIn("gmail", heads)
        for old in RETIRED:
            self.assertNotIn(old, heads, old)

    def test_the_handler_names_all_resolve(self):
        for action, (handler_name, _takes, _min, _hint) in (
                agent.GMAIL_ACTIONS.items()):
            with self.subTest(action=action):
                self.assertTrue(callable(getattr(agent, handler_name)),
                                handler_name)

    def test_every_action_takes_the_envelope_text(self):
        # No gmail member is argument-less. A `takes_text=False` row here would
        # raise TypeError mid-turn, because all three handlers need their input.
        for action, row in agent.GMAIL_ACTIONS.items():
            with self.subTest(action=action):
                self.assertTrue(row[1], action)

    def test_the_gmail_action_table_has_three_members(self):
        self.assertEqual(sorted(agent.GMAIL_ACTIONS), sorted(ACTIONS))
        self.assertEqual(sorted(agent.GMAIL_ACTION_EFFECTS), sorted(ACTIONS))

    def test_the_action_table_and_the_registry_enum_agree(self):
        self.assertEqual(sorted(agent.GMAIL_ACTIONS),
                         sorted(_spec().input_schema["properties"]["action"]["enum"]))


class GmailAliasTests(unittest.TestCase):
    """spec §4: the table grows by the collapsed names and nothing else."""

    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(tool_registry.ALIASES[old], ("gmail", action))

    def test_the_alias_table_grew_by_exactly_the_collapsed_names(self):
        # 64 after the telegram cluster, plus three, plus the seven `media`
        # names, the five `documents` names, the three `desktop` names, the seven
        # `input_control` names, the four `images` names, the four
        # `security_lab` names, the five `info` names and the ten `skills` names
        # retired by the next collapses.
        self.assertEqual(len(tool_registry.ALIASES), 112)

    def test_no_name_to_name_row_exists(self):
        for name, value in tool_registry.ALIASES.items():
            with self.subTest(name=name):
                self.assertIsInstance(value, tuple, name)

    def test_call_action_resolves_each_retired_spelling_first(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, {"input": SAMPLE[action]}),
                                 ("gmail", action))

    def test_call_action_prefers_the_alias_over_a_sibling_action_key(self):
        # A retired spelling whose name already fixes the act must not be talked
        # into another one by a stray key in the payload.
        self.assertEqual(call_action("gmail_read", {"action": "search",
                                                    "input": "x"}),
                         ("gmail", "read"))

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                seen = []
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=lambda t: seen.append(t)):
                    agent._execute_tool_impl({"tool": old, "input": SAMPLE[action]})
                    agent._execute_tool_impl(_call(action))
                self.assertEqual(len(seen), 2, seen)
                self.assertEqual(seen[0], seen[1])

    def test_the_input_text_reaches_the_handler_unchanged(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                seen = []
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=lambda t: seen.append(t)):
                    agent._execute_tool_impl(_call(action))
                self.assertEqual(seen, [SAMPLE[action]])


class GmailDispatchTests(unittest.TestCase):
    """The dispatcher, not the schema, is what a raw call meets."""

    def test_each_action_dispatches_to_its_handler(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="ok") as hit:
                    out = agent.execute_tool(_call(action))
                hit.assert_called_once()
                self.assertEqual(out, "ok")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        for action in ACTIONS:
            with self.subTest(blocked=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=AssertionError("ran")):
                    out = agent.gmail_action_tool(
                        {"action": "broadcast", "input": "x"})
                self.assertIn("ERROR", out)
                self.assertIn("broadcast", out)

    def test_the_unknown_action_refusal_lists_the_three_actions(self):
        out = agent.gmail_action_tool({"action": "reply", "input": "x"})
        for action in ACTIONS:
            self.assertIn(action, out)

    def test_the_cluster_keeps_its_own_unknown_action_guard(self):
        # Reached directly, so the guard is the dispatcher's and not only the
        # schema's: a caller that bypasses validation still gets a refusal.
        self.assertIn("ERROR", agent.gmail_action_tool("nonsense"))
        self.assertIn("ERROR", agent.gmail_action_tool({"action": "draft"}))

    def test_the_dispatcher_resolves_its_handler_live(self):
        # `_live_tool_func` re-reads globals by name, so a monkeypatched handler
        # still answers. A captured reference would make the cluster untestable
        # in exactly the way the retired `elif` branches never were.
        with mock.patch.object(agent, "gmail_search", return_value="patched"):
            self.assertEqual(agent.gmail_action_tool(
                {"action": "search", "input": "invoice"}), "patched")
        with mock.patch.object(agent, "gmail_search", return_value="patched"):
            self.assertEqual(agent._execute_tool_impl(
                {"tool": "gmail_search", "input": "invoice"}), "patched")

    def test_read_and_search_still_refuse_an_empty_argument(self):
        for action in ("read", "search"):
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=AssertionError("ran")):
                    out = agent._execute_tool_impl(_call(action, "   "))
                self.assertIn("ERROR", out)
                self.assertIn("gmail", out)
                self.assertIn(action, out)

    def test_a_handler_floor_error_names_the_cluster_not_its_own_function(self):
        # Through the cluster the message must teach the word the model is
        # actually allowed to use, not the retired function's name.
        out = agent._execute_tool_impl(_call("search", ""))
        self.assertNotIn("gmail_search", out)

    def test_no_refused_call_opens_the_gmail_service(self):
        barrier = AssertionError("a gmail call reached the network")
        with mock.patch.object(gmail_tool, "_get_service", side_effect=barrier):
            for call in ({"tool": "gmail", "action": "reply", "input": "x"},
                         {"tool": "gmail", "input": ""},
                         _call("read", ""),
                         _call("search", ""),
                         {"tool": "gmail_read", "input": ""},
                         {"tool": "gmail_search", "input": ""}):
                with self.subTest(call=call["tool"]):
                    out = agent._execute_tool_impl(call)
                    self.assertIn("ERROR", str(out))

    def test_a_retired_read_still_reaches_its_own_error(self):
        # Pre-collapse these refused an empty argument inside themselves; the
        # cluster moves the floor up, so the verdict must survive intact.
        with mock.patch.object(gmail_tool, "_get_service",
                               side_effect=AssertionError("reached network")):
            self.assertIn("ERROR", agent.gmail_read(""))
            self.assertIn("ERROR", agent.gmail_search(""))
        self.assertIn("needs a UID", agent.gmail_read(""))
        self.assertIn("needs a keyword", agent.gmail_search(""))


class GmailUnreadTests(unittest.TestCase):
    """`unread` is the one gmail act whose argument is optional."""

    def test_an_empty_unread_input_is_accepted(self):
        seen = []
        with mock.patch.object(agent, "gmail_unread",
                               side_effect=lambda t: seen.append(t) or "ok"):
            out = agent._execute_tool_impl(_call("unread", ""))
        self.assertNotIn("ERROR", out)
        self.assertEqual(seen, [""])

    def test_unread_passes_its_count_through_as_text(self):
        seen = []
        with mock.patch.object(agent, "gmail_unread",
                               side_effect=lambda t: seen.append(t) or "ok"):
            agent._execute_tool_impl(_call("unread", "12"))
        self.assertEqual(seen, ["12"])

    def test_the_cluster_does_not_second_guess_a_bad_count(self):
        # The handler has always fallen back to 5 on anything unparsable. A
        # schema pattern here would turn a tolerance into a refusal, which is a
        # behaviour change a namespace collapse does not get to make.
        seen = []
        with mock.patch.object(agent, "gmail_unread",
                               side_effect=lambda t: seen.append(t) or "ok"):
            out = agent._execute_tool_impl(_call("unread", "several"))
        self.assertEqual(seen, ["several"])
        self.assertNotIn("ERROR", out)

    def test_the_count_ceiling_lives_in_the_handler(self):
        got = []
        with mock.patch.object(gmail_tool, "check_unread",
                               side_effect=lambda n: got.append(n) or "ok"):
            agent.gmail_unread("99")
            agent.gmail_unread("0")
            agent.gmail_unread("")
        self.assertEqual(got, [20, 1, 5])

    def test_the_unread_row_carries_no_minimum(self):
        # min_length 0 is the deliberate exception: every other gmail act needs
        # an argument, and `unread` has a documented default.
        self.assertEqual(agent.GMAIL_ACTIONS["unread"][2], 0)
        for action in ("read", "search"):
            self.assertGreaterEqual(agent.GMAIL_ACTIONS[action][2], 1, action)


class GmailBatchTests(unittest.TestCase):
    def test_two_reads_batch_in_parallel(self):
        mode, rejection = batch_execution_mode(
            [_call("unread"), _call("search")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL)
        self.assertIsNone(rejection)

    def test_three_reads_batch_in_parallel(self):
        mode, _ = batch_execution_mode(
            [_call("unread"), _call("read"), _call("search")],
            agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_a_retired_spelling_batches_with_the_cluster(self):
        mode, _ = batch_execution_mode(
            [{"tool": "gmail_search", "input": "invoice"}, _call("unread")],
            agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_the_cluster_reports_no_polling_action(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(_spec(), _call(action)))

    def test_a_gmail_batch_still_respects_the_cap(self):
        calls = [_call("unread") for _ in range(MAX_BATCH_ACTIONS + 1)]
        mode, rejection = batch_execution_mode(calls, agent.TOOL_REGISTRY)
        self.assertIsNone(mode)
        self.assertIsNotNone(rejection)


class GmailGroupTests(unittest.TestCase):
    """HEAD allowed no gmail act in a group turn, and so does the cluster."""

    def test_gmail_is_not_a_group_safe_tool(self):
        self.assertNotIn("gmail", agent.SAFE_GROUP_TOOLS)
        self.assertNotIn("gmail", agent.GROUP_SAFE_ACTIONS)
        for old in RETIRED:
            self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)
            self.assertNotIn(old, agent.GROUP_SAFE_ACTIONS)

    def test_every_action_is_refused_in_a_group_turn(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(agent._group_call_allowed("gmail", _call(action)))

    def test_the_shared_rule_resolves_a_retired_spelling_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertFalse(
                    agent._group_call_allowed(old, {"input": SAMPLE[action]}))
                refusal = agent._group_refusal(old, {"input": SAMPLE[action]})
                self.assertIn("'gmail'", refusal)
                self.assertNotIn(old, refusal)

    def test_a_group_execution_refusal_names_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "gmail_search",
                                  side_effect=AssertionError("must not run")):
            out = agent._execute_tool_impl(_call("search"))
        self.assertIn("disabled in group chats", out)
        self.assertIn("'gmail'", out)

    def test_a_retired_read_is_refused_with_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "gmail_read",
                                  side_effect=AssertionError("must not run")):
            out = agent._execute_tool_impl(
                {"tool": "gmail_read", "input": "18fd3c2a9b91c4d0"})
        self.assertIn("disabled in group chats", out)
        self.assertIn("'gmail'", out)
        self.assertNotIn("gmail_read", out)

    def test_the_group_block_list_does_not_name_gmail(self):
        # Recorded, not fixed: gmail is refused by code but was never listed in
        # the BLOCKED prose, and the collapse does not change that either way.
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertNotIn("- gmail", prompt)
        for old in RETIRED:
            self.assertNotIn(old, prompt, old)

    def _grant(self, raw):
        agent._clear_turn_route()
        agent._ROUTED.allowed = set()
        agent._ROUTED.prompt = ""
        try:
            with mock.patch.object(agent, "GROUP_MODE", True):
                ok, detail = agent._grant_requested_tool(raw)
            return ok, detail, set(agent._ROUTED.allowed), agent._ROUTED.prompt
        finally:
            agent._clear_turn_route()

    def test_a_bare_cluster_grant_in_a_group_is_refused(self):
        ok, _detail, allowed, prompt = self._grant("gmail")
        self.assertFalse(ok)
        self.assertEqual(allowed, set())
        self.assertNotIn("- gmail:", prompt)

    def test_a_retired_name_grants_nothing_in_a_group(self):
        for old in RETIRED:
            with self.subTest(raw=old):
                ok, _detail, allowed, _prompt = self._grant(old)
                self.assertFalse(ok)
                self.assertEqual(allowed, set())


class GmailGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_no_gmail_action_gets_a_polling_allowance(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(_spec(), _call(action)))

    def test_every_action_has_its_own_guard_identity(self):
        identities = {_identity("gmail", SAMPLE[a], a) for a in ACTIONS}
        self.assertEqual(len(identities), 3)

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(_identity(old, SAMPLE[action]),
                                 _identity("gmail", SAMPLE[action], action))

    def test_one_search_under_two_spellings_counts_once(self):
        # The point of the shared identity: alternating between the retired
        # spelling and the cluster must not reset the streak.
        guard = self._guard()
        cycle = ({"tool": "gmail_search", "input": "invoice"}, _call("search"))
        seen = []
        for _ in range(2):
            for call in cycle:
                name, payload = agent._guard_identity(call)
                seen.append(guard.check(name, payload).value)
                guard.record(name, payload, "MAILED")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])

    def test_an_unread_streak_does_not_shelter_a_read_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("gmail", _call("unread"), "LIST")
        for _ in range(3):
            guard.record("gmail", _call("read"), "BODY")
        self.assertEqual(
            guard.check("gmail", _call("read")).value, "BLOCK")


class GmailVerificationTests(unittest.TestCase):
    """A collapse may not lose a verb, and may not invent one."""

    def evidence(self, action, text="x"):
        return verification_adapter._actions_for(
            "gmail", {"action": action, "input": text})

    def test_the_three_reads_now_evidence_a_read_they_proved_nothing_of(self):
        # Deliberate, and the place this collapse is not behaviour-preserving. No
        # gmail name had a spec, a TOOL_EVIDENCE row, or a legacy read-only row,
        # so an honest "I checked your unread mail" evidenced nothing at all.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, verification_adapter.TOOL_EVIDENCE)
                self.assertNotIn(old, verification_adapter.LEGACY_READ_ONLY_TOOLS)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"read"}))

    def test_no_gmail_row_was_added_to_the_evidence_tables(self):
        # The read is answered by `tool_is_read_only`, so a row here would be a
        # second source of truth for the same verdict.
        self.assertEqual(
            {key for key in verification_adapter.DOMAIN_ACTION_EVIDENCE
             if key[0] == "gmail"}, set())

    def test_the_cluster_is_a_read_under_its_declared_class(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(verification_adapter.tool_is_read_only(
                    "gmail", {"action": action, "input": SAMPLE[action]}))

    def test_a_retired_spelling_answers_the_same_verdict(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    verification_adapter._actions_for(old, SAMPLE[action]),
                    self.evidence(action, SAMPLE[action]))

    def test_the_bare_cluster_call_is_still_a_read(self):
        # No action key means the declared worst, which for gmail is the read.
        self.assertTrue(verification_adapter.tool_is_read_only("gmail", ""))

    def test_a_requirement_is_met_by_either_spelling(self):
        import goal_verification as gv
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(gv._requirement_met(
                    gv.call_action(RETIRED_INV[action]),
                    {("gmail", action)}))
                self.assertTrue(gv._requirement_met(
                    gv.call_action("gmail", {"action": action}),
                    {gv.call_action(RETIRED_INV[action],
                                    {"input": SAMPLE[action]})}))

    def test_a_sibling_action_does_not_meet_a_narrower_requirement(self):
        import goal_verification as gv
        self.assertFalse(gv._requirement_met(
            gv.call_action("gmail", {"action": "search"}),
            {("gmail", "read")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("gmail", {"action": "unread"}),
            {("gmail", "search")}))

    def test_no_gmail_action_is_a_path_call(self):
        import goal_verification as gv
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(gv._is_path_call(
                    "gmail", {"action": action, "input": SAMPLE[action]}))


class GmailPromptTests(unittest.TestCase):
    def test_the_catalog_describes_one_tool_not_three(self):
        self.assertIn("gmail", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)

    def test_the_keyword_table_has_one_gmail_row(self):
        self.assertIn("gmail", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)

    def test_the_description_names_all_three_acts(self):
        text = pc.DESCRIPTIONS["gmail"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)

    def test_the_routed_catalog_carries_the_cluster_not_the_members(self):
        names = {t.name for t in
                 pc.build_tools(frozenset(agent._available_tool_names()))}
        self.assertIn("gmail", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_static_prompt_advertises_fifty_names(self):
        # The name is the count `documents` last left behind; the chain below is
        # the current one. 62 measured in the pre-collapse tree at c8ceabc
        # (verified by running this leg there), minus three members plus one
        # cluster: 60. gmail is the first step-6 cluster whose members were
        # *advertised* without ever being registered, so it removes two names net
        # instead of one. The media collapse then took the count to 54,
        # `documents` to 50, `desktop` to 48, `input_control` to 42 by taking
        # its seven member names out and putting one cluster name back, `images`
        # to 39 the same way with its four members (42 - 4 + 1), and `security_lab`
        # to 36 the same way with its four (39 - 4 + 1), `info` to 32 the same
        # way with its five (36 - 5 + 1) and `skills` to 23 the same way with its
        # ten (32 - 10 + 1).
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertEqual(len(names), 23)
        self.assertIn("gmail", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_plan_prompt_carries_the_cluster_on_its_tool_line(self):
        # Row shape is arm-independent, so the arm is named rather than inherited:
        # an unmatched "hello" prunes `gmail` for real now that retrieval ships
        # (§5.2 step 6).
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        lines = [l for l in prompt.splitlines() if l.startswith("- ")]
        named = {l[2:].split(":", 1)[0] for l in lines}
        self.assertIn("gmail", named)
        row = [l for l in lines if l.startswith("- gmail:")]
        self.assertEqual(len(row), 1, row)
        self.assertIn("[read_only, 3 actions, 45s]", row[0])
        for old in RETIRED:
            self.assertNotIn(old, named, old)

    def test_the_step_line_names_the_cluster_and_its_action(self):
        head = native_tools.step_head("gmail", {"action": "search",
                                                "input": "invoice"})
        self.assertIn("gmail[search]", head)

    def test_a_retired_step_line_gains_the_resolved_action(self):
        self.assertEqual(
            native_tools.step_head("gmail_search", {"input": "invoice"}),
            "gmail_search[search]")
        self.assertEqual(
            native_tools.step_head("gmail_unread", {"input": "5"}),
            "gmail_unread[unread]")


class GmailManualTests(unittest.TestCase):
    def setUp(self):
        self.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, self.text)

    def test_the_manual_names_the_cluster_for_every_act(self):
        # Unlike telegram, gmail cannot afford one `gmail(action="…")` example
        # per act: the retired block was 133 characters and the manual ratchet
        # leaves 7, so the row names the three action tokens inline. This is the
        # weakest phrasing that still proves a reader learns all three acts.
        lines = self.text.splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("  gmail("))
        row = lines[at]
        for line in lines[at + 1:]:
            if not line.startswith("    "):
                break
            row += "\n" + line
        self.assertIn("gmail(action=", row)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', row)

    def test_the_manual_keeps_the_read_only_promise(self):
        # The manual is where a user learns no gmail act sends anything.
        section = self.text.split("gmail(action=")[1][:400].lower()
        self.assertTrue("read-only" in section or "read only" in section
                        or "never send" in section, section)

    def test_the_manual_stays_under_its_ratchet(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)


class GmailStaticSurfaceTests(unittest.TestCase):
    """The repo's prose surfaces, measured rather than assumed."""

    def test_readme_and_architecture_do_not_name_a_retired_spelling(self):
        for doc in (ROOT / "README.md", ROOT / "docs" / "ARCHITECTURE.md"):
            text = doc.read_text(encoding="utf-8", errors="replace")
            for old in RETIRED:
                with self.subTest(doc=doc.name, name=old):
                    self.assertNotIn(old, text)


if __name__ == "__main__":
    unittest.main()
