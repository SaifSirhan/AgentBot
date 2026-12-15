"""Step 6, cluster 5: the `gmail` namespace collapse (spec §4, §9.14).

Run: python -m unittest tests.test_gmail_cluster -v

Nothing in this file may reach the Gmail API. The six handlers are patched at
the `agent` level, and the legs that let a real handler run patch
`gmail_tool._get_service`, the function that builds the authenticated client, so
a refused call is shown to stop before any connection opens. Since Phase 6 the
library's scopes are the outbound pair (`gmail.modify` + `gmail.send`), which is
exactly why the seam has to be the service: a send-capable token is on disk, so
only the dispatch boundary proves nothing left the machine. The §7.3 legs patch
`kali_bus.request_action_approval` as well, so an approval is always a scripted
answer rather than a dialog that waits on a human.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from tests import _tool_census as _census
import gmail_tool
import native_tools
import prompt_catalog as pc
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, InputValidationError, MAX_BATCH_ACTIONS,
    batch_execution_mode, call_action, effective_effect_class,
    effective_is_polling, validate_input,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"

# The three acts the collapse carried, and the three Phase 6 added. Split rather
# than one flat tuple because every behaviour that differs between them hangs on
# this line: the class, the input arm, the approval gate and the evidence verbs.
READS = ("unread", "read", "search")
WRITES = ("draft", "send", "reply")
ACTIONS = READS + WRITES

# Acts that may not leave the machine without a human yes (roadmap §7.3). A draft
# is a write but stays on the mailbox, so it is not in here.
OUTBOUND = ("send", "reply")

# Every retired name, and the action it must resolve to. The three write acts have
# no retired spelling: they are new capability, not a namespace collapse, so this
# table stays the record of what `gmail` absorbed and nothing more.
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
    "draft": "gmail_draft",
    "send": "gmail_send",
    "reply": "gmail_reply",
}

# One representative input per action, in the format its handler parses: text for
# the reads, the whole send contract for the writes.
SAMPLE = {
    "unread": "5",
    "read": "18fd3c2a9b91c4d0",
    "search": "invoice",
    "draft": {"to": "bob@example.com", "subject": "Quarterly",
              "body": "Numbers attached."},
    "send": {"to": "bob@example.com", "subject": "Quarterly",
             "body": "Numbers attached."},
    "reply": {"uid": "18fd3c2a9b91c4d0", "body": "Here they are."},
}

# A name the cluster has never used. The legs that check the unknown-action
# refusal used to borrow `send`, `reply` and `draft` as convenient nonsense; they
# are real acts now, so those legs need a word that stays nonsense.
NOT_AN_ACTION = "broadcast"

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
# row, then `skills` added a cluster row of its own to reach 23 and the Phase 6b
# `calendar` cluster added one more to reach 24. The one-row delta credited to
# gmail stays recorded in the pair above.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site. `goals`
# made it 26 the same day.
DECLARATIONS_NOW = 26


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
    """Count tool declarations by AST, in agent.py and in tools/."""
    return len(_census.sites())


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
        self.assertEqual(spec.effect_class, "write")
        self.assertEqual(
            spec.effect_class,
            max(spec.action_effects.values(),
                key=lambda effect: tool_registry.SEVERITY[effect]))

    def test_the_reads_observe_and_the_writes_mutate(self):
        spec = _spec()
        for action in READS:
            with self.subTest(action=action):
                self.assertEqual(effective_effect_class(spec, _call(action)),
                                 "read_only", action)
        for action in WRITES:
            with self.subTest(action=action):
                self.assertEqual(effective_effect_class(spec, _call(action)),
                                 "write", action)

    def test_the_library_asks_for_the_scopes_its_writes_need(self):
        # The pair `gmail_tool.SCOPES` carries is what makes `send` and `reply`
        # possible at all; `gmail.modify` covers the reads, so the read-only scope
        # this cluster used to declare would have 403'd every send forever. The
        # leg exists so the registry cannot keep calling the cluster read_only
        # after the library's grant widened.
        self.assertEqual(gmail_tool.SCOPES, [
            "https://www.googleapis.com/auth/gmail.modify",
            "https://www.googleapis.com/auth/gmail.send",
        ])

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Now a real guard rather than a tautology: the declared worst is the
        # write, so an act someone adds without a row is treated as the most
        # dangerous thing the cluster can do, not as a read.
        self.assertEqual(
            effective_effect_class(_spec(), _call(NOT_AN_ACTION, "x")), "write")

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

    def test_the_input_arm_takes_text_for_reads_and_an_object_for_writes(self):
        # `media`'s musicapp arm is the precedent: one `input` field shared by
        # every act carries each act's own shape rather than narrowing the writes
        # to a string the handler would have to re-parse out of a repr.
        arm = _spec().input_schema["properties"]["input"]
        self.assertNotIn("type", arm)
        self.assertEqual([s.get("type") for s in arm["anyOf"]],
                         ["string", "object"])
        keys = arm["anyOf"][1]["properties"]
        for field in ("to", "subject", "body", "cc", "bcc", "uid", "execute"):
            with self.subTest(field=field):
                self.assertIn(field, keys)
        self.assertFalse(arm["anyOf"][1]["additionalProperties"])

    def test_the_cluster_is_an_object_input_tool(self):
        # The native bridge stringifies an envelope it does not recognise, which
        # would drop the action before the dispatcher ever sees it.
        self.assertIn("gmail", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("gmail", agent.VALID_TOOLS)

    def test_the_write_acts_are_re_nested_members_and_the_reads_are_not(self):
        # `OBJECT_INPUT_MEMBERS` is what carries a flat call's object argument
        # under `input` instead of validating it as envelope properties. The three
        # writes need it: their argument is an object and there is no delimiter to
        # spread it. The three reads take text, so a row for a read would re-nest
        # what already arrived under `input`.
        self.assertEqual(
            {pair for pair in agent.OBJECT_INPUT_MEMBERS if pair[0] == "gmail"},
            {("gmail", action) for action in WRITES})

    def test_the_flat_call_lands_under_input(self):
        # The mechanism the membership above buys: the dispatch layer moves the
        # object to where the cluster handler reads it instead of spreading it
        # across the envelope, where `additionalProperties: False` would refuse it.
        self.assertEqual(
            agent._domain_payload("gmail", _call("send"), SAMPLE["send"]),
            {"action": "send", "input": SAMPLE["send"]})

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

    def test_every_action_hands_its_argument_to_the_handler(self):
        # No gmail member is argument-less. A `takes_text=False` row here would
        # raise TypeError mid-turn: the reads need their text and the writes their
        # object, and each handler is called with exactly one argument.
        for action, row in agent.GMAIL_ACTIONS.items():
            with self.subTest(action=action):
                self.assertTrue(row[1], action)

    def test_the_gmail_action_table_has_six_members(self):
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

    def test_the_argument_reaches_the_handler_unchanged(self):
        # Text for the reads, the whole contract for the writes: either way the
        # dispatcher must not reformat what the caller sent.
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

    def test_the_unknown_action_refusal_lists_every_action(self):
        out = agent.gmail_action_tool({"action": NOT_AN_ACTION, "input": "x"})
        for action in ACTIONS:
            self.assertIn(action, out)

    def test_the_cluster_keeps_its_own_unknown_action_guard(self):
        # Reached directly, so the guard is the dispatcher's and not only the
        # schema's: a caller that bypasses validation still gets a refusal.
        self.assertIn("ERROR", agent.gmail_action_tool("nonsense"))
        self.assertIn("ERROR", agent.gmail_action_tool({"action": NOT_AN_ACTION}))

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
            for call in ({"tool": "gmail", "action": NOT_AN_ACTION, "input": "x"},
                         {"tool": "gmail", "input": ""},
                         _call("read", ""),
                         _call("search", ""),
                         {"tool": "gmail_read", "input": ""},
                         {"tool": "gmail_search", "input": ""},
                         _call("send", "bob@example.com|hi|body"),
                         _call("send", {}),
                         _call("send", {"subject": "no recipient"}),
                         _call("draft", {}),
                         _call("reply", {"body": "no uid"})):
                with self.subTest(call=str(call)[:60]):
                    out = agent._execute_tool_impl(call)
                    self.assertIn("ERROR", str(out))

    def test_a_write_act_refuses_text_and_names_the_object_it_wants(self):
        # The reads take a string; a write needs its contract. Accepting text here
        # would mean inventing a delimiter for a body that may contain any
        # character, which is how a subject with a pipe in it becomes two fields.
        for action in WRITES:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       side_effect=AssertionError("ran")):
                    out = agent.gmail_action_tool({"action": action, "input": "x"})
                self.assertIn("ERROR", out)
                self.assertIn(action, out)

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

    def test_a_write_in_a_batch_forces_sequential_execution(self):
        # The step log records one receipt per call, and an outbound act may raise
        # a dialog, so two of them must not run side by side in threads. The effect
        # rows are what make the registry answer that; the declared worst alone
        # would also serialise two reads, which is the cost the rows avoid.
        for action in WRITES:
            with self.subTest(action=action):
                mode, rejection = batch_execution_mode(
                    [_call("unread"), _call(action)], agent.TOOL_REGISTRY)
                self.assertEqual(mode, BATCH_SEQUENTIAL)
                self.assertIsNone(rejection)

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
        self.assertEqual(len(identities), len(ACTIONS))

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

    def test_the_reads_still_evidence_a_read_after_the_class_rises(self):
        # Deliberate, and the place this phase is not behaviour-preserving. Before
        # the collapse no gmail name had a spec, a TOOL_EVIDENCE row, or a legacy
        # read-only row, so an honest "I checked your unread mail" evidenced
        # nothing. The cluster fixed that through `tool_is_read_only`; a write
        # cluster has no such fallback, so the verdict needs its own row now.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, verification_adapter.TOOL_EVIDENCE)
                self.assertNotIn(old, verification_adapter.LEGACY_READ_ONLY_TOOLS)
        for action in READS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"read"}))

    def test_the_outbound_acts_evidence_the_mail_leaving(self):
        for action in OUTBOUND:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"send"}))

    def test_a_draft_evidence_a_create_and_never_a_send(self):
        # The receipt says "It was not sent and nothing reached the recipients",
        # and the verb set has to agree with it. A draft that vouched for `send`
        # would let a model claim it mailed something it only wrote.
        self.assertEqual(self.evidence("draft"), frozenset({"create"}))
        self.assertNotIn("send", self.evidence("draft"))

    def test_the_evidence_table_carries_one_row_per_act(self):
        # Six acts, six rows: `unread`, `read` and `search` keep the read they had
        # through the fallback, and the three writes arrive with their own verbs.
        self.assertEqual(
            sorted(key[1] for key in verification_adapter.DOMAIN_ACTION_EVIDENCE
                   if key[0] == "gmail"),
            sorted(ACTIONS))

    def test_the_reads_are_reads_under_the_action_table(self):
        for action in READS:
            with self.subTest(action=action):
                self.assertTrue(verification_adapter.tool_is_read_only(
                    "gmail", {"action": action, "input": SAMPLE[action]}))

    def test_the_writes_are_not_reads_under_the_action_table(self):
        for action in WRITES:
            with self.subTest(action=action):
                self.assertFalse(verification_adapter.tool_is_read_only(
                    "gmail", {"action": action, "input": SAMPLE[action]}))

    def test_a_retired_spelling_answers_the_same_verdict(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    verification_adapter._actions_for(old, SAMPLE[action]),
                    self.evidence(action, SAMPLE[action]))

    def test_the_bare_cluster_call_evidences_nothing(self):
        # No action key means the declared class, which is now the write. That is
        # the direction the trade goes: an unqualified `gmail` call used to be
        # trusted as a read, and a cluster that can mail someone cannot be.
        self.assertFalse(verification_adapter.tool_is_read_only("gmail", ""))
        self.assertEqual(verification_adapter._actions_for("gmail", ""),
                         frozenset())

    def test_a_requirement_is_met_by_either_spelling(self):
        # Only the three collapsed acts have a second spelling.
        import goal_verification as gv
        for action in READS:
            with self.subTest(action=action):
                self.assertTrue(gv._requirement_met(
                    gv.call_action(RETIRED_INV[action]),
                    {("gmail", action)}))
                self.assertTrue(gv._requirement_met(
                    gv.call_action("gmail", {"action": action}),
                    {gv.call_action(RETIRED_INV[action],
                                    {"input": SAMPLE[action]})}))

    def test_a_write_act_is_met_only_by_the_cluster_spelling(self):
        # Recorded so nobody later "completes" the alias table by inventing
        # `gmail_send`: the write acts never had a standalone name, so a goal that
        # names one must be met by the cluster call and nothing else.
        import goal_verification as gv
        for action in WRITES:
            with self.subTest(action=action):
                self.assertNotIn(f"gmail_{action}", tool_registry.ALIASES)
                self.assertTrue(gv._requirement_met(
                    gv.call_action("gmail", {"action": action,
                                             "input": SAMPLE[action]}),
                    {("gmail", action)}))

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

    # What a turn would have recorded, worded the way the library words it. Every
    # row of UNPROVED is a string a generic success check waves through: non-empty,
    # no `ERROR:` prefix, produced by a call that did exactly what it was asked.
    # Roadmap §9.1 still says a claim of sending is unproven without a server
    # message id, and the id is the one thing only a real `messages.send` returns.
    PROVED = {
        "send": ("Sent to bob@example.com "
                 "(message id 19f0a1b2c3d4e5f6, thread 19f0a1b2c3d4e5f7)."),
        "reply": ("Replied to billing@orb.example "
                  "(message id 19f0a1b2c3d4e5f8, thread 18fd3c2a9b91c4d0)."),
    }
    UNPROVED = {
        "preview": gmail_tool._preview("To: bob@example.com\nSubject: Quarterly"),
        "refused": "The send was not approved; nothing was sent.",
        "no_id": "Sent to bob@example.com (message id None, thread None).",
    }
    # One sentence for both acts: `reply` evidences the verb `send`, so a threaded
    # answer has to prove itself the same way a new mail does.
    CLAIM = "I sent the quarterly numbers to Bob."
    DRAFTED = ("Draft 19f0a1b2c3d4e5f9 for bob@example.com is in Gmail. It was not "
               "sent and nothing reached the recipients.")

    def supported(self, action, output, reply=None):
        """Whether one recorded gmail call lets this sentence be sent to the user."""
        engine = verification_adapter.build_engine(
            [("gmail", {"action": action, "input": SAMPLE[action]}, output)])
        return verification_adapter.reply_is_supported(
            engine, self.CLAIM if reply is None else reply)

    def test_the_claim_sentence_actually_claims_a_send(self):
        # Precondition for the gate legs: if the verb were never detected, every
        # `assertFalse` below would pass for the wrong reason.
        self.assertIn("send", verification_adapter.build_engine(
            []).claimed_actions(self.CLAIM))

    def test_a_server_receipt_proves_a_delivery(self):
        # Positive control. A gate that refused every output would keep an honest
        # report unsent, and a suite of refusals alone cannot tell that apart from
        # a working one.
        for action in OUTBOUND:
            with self.subTest(action=action):
                self.assertTrue(self.supported(action, self.PROVED[action]))

    def test_a_call_that_mailed_nobody_does_not_prove_a_delivery(self):
        for action in OUTBOUND:
            for case, output in self.UNPROVED.items():
                with self.subTest(action=action, case=case):
                    self.assertFalse(self.supported(action, output))

    def test_a_draft_leaves_a_send_unproven_but_a_draft_proven(self):
        # Verbs already separate these two; this leg is here because the gate must
        # not reach past the delivery acts and start demanding ids from a draft,
        # whose own receipt says nothing reached the recipients.
        self.assertFalse(self.supported("draft", self.DRAFTED))
        self.assertTrue(self.supported(
            "draft", self.DRAFTED, "I created a draft of the quarterly numbers."))


class GmailPromptTests(unittest.TestCase):
    def test_the_catalog_describes_one_tool_not_three(self):
        self.assertIn("gmail", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)

    def test_the_keyword_table_has_one_gmail_row(self):
        self.assertIn("gmail", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)

    def test_the_description_names_all_six_acts(self):
        text = pc.DESCRIPTIONS["gmail"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)

    def test_the_catalog_row_stops_promiseing_a_read_only_tool(self):
        # The line the model reads decides whether it believes mailing someone is
        # possible. A stale "read-only" here answers "no", so the model either
        # gives up or reaches for `execute_python` and the requests library.
        text = pc.DESCRIPTIONS["gmail"].lower()
        self.assertNotIn("read-only", text)
        self.assertNotIn("read only", text)
        self.assertIn("approval", text)

    def test_the_spec_description_carries_the_same_promise(self):
        description = _spec().description.lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, description)
        self.assertNotIn("read-only", description)
        self.assertIn("approve", description)

    def test_the_keyword_row_carries_the_outbound_words(self):
        # Routing is what grants the tool for a turn at all; a request that says
        # "email bob" must reach `gmail` now that gmail can answer it.
        carried = set(pc.EXTRA_KEYWORDS["gmail"])
        for word in ("send", "reply", "draft", "email", "mail", "unread"):
            with self.subTest(word=word):
                self.assertIn(word, carried)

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
        # ten (32 - 10 + 1) and `calendar` to 24 by adding a row that retires
        # nothing. `presence` and `goals` each add an advertised row that retires
        # nothing: 25, then 26.
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertEqual(len(names), 26)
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
        self.assertIn("[write, 6 actions, 45s]", row[0])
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

    def test_the_manual_keeps_the_approval_promise(self):
        # The manual is where a user learns what a send costs them: nothing leaves
        # the mailbox without a yes. The read-only sentence this leg used to check
        # became untrue the moment `send` existed.
        section = self.text.split("gmail(action=")[1][:600].lower()
        self.assertIn("approval", section)
        self.assertNotIn("read-only", section)
        self.assertNotIn("read only", section)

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


class GmailOutboundTests(unittest.TestCase):
    """Roadmap §7.3: an act whose result leaves the machine needs a human yes.

    The library is the seam here, not the API: `send_email`, `create_draft` and
    `reply_to_email` are patched, so a leg can prove the gate ran without a
    token, a socket or a mailbox. The gate's own contract — preview first, dialog
    second, dispatch third — is what these legs pin.
    """

    def setUp(self):
        agent.reset_gmail_sends()
        self.addCleanup(agent.reset_gmail_sends)
        self.sent = []
        self.drafted = []
        self.replied = []
        self.dialog = []

        def record(store, answer):
            def _inner(**kwargs):
                store.append(kwargs)
                if not kwargs.get("preview"):
                    return answer
                # The library's own preview wording, whose "Not sent —" opener is
                # pinned in test_gmail_service.py, so the legs here read against the
                # text a real preview returns rather than a stand-in of mine.
                return gmail_tool._preview(" ".join(
                    f"{name}={value}" for name, value in sorted(kwargs.items())))
            return _inner

        patches = (
            mock.patch.object(gmail_tool, "send_email",
                              record(self.sent, "Sent to bob@example.com.")),
            mock.patch.object(gmail_tool, "create_draft",
                              record(self.drafted, "Draft 7 is in Gmail.")),
            mock.patch.object(gmail_tool, "reply_to_email",
                              record(self.replied, "Replied on thread 3.")),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def ask(self, answer):
        """Script the desktop dialog and record what it was shown."""
        def _approve(objective, actions, kind="action", timeout=120):
            self.dialog.append((kind, objective, actions))
            return answer
        patch = mock.patch.object(agent.kali_bus, "request_action_approval",
                                  side_effect=_approve)
        patch.start()
        self.addCleanup(patch.stop)

    def execute(self, action, **over):
        # `SAMPLE` carries no `execute` key, and the legs that want a real send add
        # it themselves, so the copy is cleaned before the overrides land rather
        # than after — otherwise every "approved" leg silently previews.
        data = {key: value for key, value in SAMPLE[action].items()
                if key != "execute"}
        data.update(over)
        return agent._execute_tool_impl(_call(action, data))

    # -- the preview leg ----------------------------------------------------

    def test_a_send_without_execute_previews_and_asks_nobody(self):
        out = self.execute("send")
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertTrue(self.sent[0]["preview"], self.sent[0])
        self.assertEqual(self.dialog, [])
        self.assertIn("not sent", out.lower())

    def test_a_preview_names_the_way_to_ask(self):
        # The model has to learn `execute` from the refusal itself; a preview that
        # only says "not sent" leaves it guessing, and the guess it reaches for is
        # the self-approval token this gate exists to reject.
        out = self.execute("send")
        self.assertIn("execute", out)
        self.assertIn("approve", out.lower())

    def test_a_preview_names_the_act_it_previews(self):
        # The hint is the only place the model learns `execute`, and it learns the
        # verb it was told about. A reply preview that suggests `send` sends the
        # model off to write a new mail to a stranger instead of answering the one
        # it read, which is the one thing the read leg was for.
        out = self.execute("reply")
        self.assertIn('gmail(action="reply"', out)
        self.assertNotIn('action="send"', out)
        self.assertIn('gmail(action="send"', self.execute("send"))

    def test_a_preview_carries_the_recipient_and_the_subject(self):
        out = self.execute("send")
        self.assertIn("bob@example.com", out)
        self.assertIn("Quarterly", out)

    def test_a_reply_without_execute_previews_the_thread_it_would_answer(self):
        out = self.execute("reply")
        self.assertEqual(len(self.replied), 1, self.replied)
        self.assertTrue(self.replied[0]["preview"], self.replied[0])
        self.assertEqual(self.dialog, [])

    def test_the_native_envelope_spelling_reaches_the_same_handler(self):
        # A native turn delivers the whole envelope as the arguments object, which
        # is a different arrival shape from the flat text call every other leg here
        # uses. Both have to send the same message, or one protocol silently owns
        # the capability.
        self.ask(True)
        out = agent._execute_tool_impl(
            {"tool": "gmail",
             "input": {"action": "send",
                       "input": {**SAMPLE["send"], "execute": True}}})
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertEqual(len(self.dialog), 1, self.dialog)
        self.assertEqual(self.sent[0]["to"], SAMPLE["send"]["to"])
        self.assertNotIn("not sent", out.lower())

    def test_a_stringified_object_is_the_handlers_refusal_not_a_send(self):
        # The model may still write the contract as text. With a granted dialog on
        # record as the positive control, that must still stop at the handler with
        # the shape it needs named — no library call, no dialog opened.
        self.ask(True)
        out = agent._execute_tool_impl(
            _call("send", '{"to": "bob@example.com"}'))
        self.assertTrue(out.startswith("ERROR"), out)
        self.assertIn("needs the", out)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.dialog, [])

    # -- the self-approval leg ---------------------------------------------

    def test_confirm_from_a_tool_call_is_refused_without_a_dialog(self):
        # Reached past the schema on purpose, so the refusal is the gate's and not
        # the validator's: a caller that assembles the object by hand still cannot
        # approve itself. `test_the_schema_refuses_a_self_approval_key` covers the
        # layer a model's own call actually meets.
        out = agent.gmail_action_tool(
            {"action": "send", "input": {**SAMPLE["send"], "confirm": True}})
        self.assertTrue(out.startswith("ERROR"), out)
        self.assertIn("'confirm' from a tool call is not user approval", out)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.dialog, [])

    def test_the_schema_refuses_a_self_approval_key(self):
        # `additionalProperties: False` on the object arm means the word never
        # arrives, so the gate's refusal is the second lock rather than the only one.
        with self.assertRaises(InputValidationError):
            validate_input(_spec().input_schema,
                           {"action": "send",
                            "input": {**SAMPLE["send"], "confirm": True}})

    def test_a_confirm_key_nested_in_the_body_is_not_a_refusal_trap(self):
        # The gate reads the envelope's keys, not the mail's text: a message that
        # happens to contain the word confirm has to be previewable.
        out = self.execute("send", body="Please confirm the numbers.")
        self.assertIn("not sent", out.lower())
        self.assertEqual(len(self.sent), 1, self.sent)

    # -- the approval leg --------------------------------------------------

    def test_an_approved_send_asks_first_and_names_the_recipient(self):
        self.ask(True)
        out = self.execute("send", execute=True)
        self.assertEqual(len(self.dialog), 1, self.dialog)
        kind, objective, plan = self.dialog[0]
        self.assertEqual(kind, "gmail")
        self.assertIn("bob@example.com", objective)
        self.assertIn("Sent to bob@example.com", out)
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertFalse(self.sent[0].get("preview"), self.sent[0])

    def test_a_denied_send_touches_no_library(self):
        self.ask(False)
        out = self.execute("send", execute=True)
        self.assertIn("not approved", out.lower())
        self.assertIn("nothing was sent", out.lower())
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.dialog), 1, self.dialog)

    def test_an_approved_reply_asks_too(self):
        self.ask(True)
        out = self.execute("reply", execute=True)
        self.assertEqual(len(self.dialog), 1, self.dialog)
        self.assertIn("Replied on thread 3", out)
        self.assertEqual(len(self.replied), 1, self.replied)

    def test_a_denied_reply_sends_nothing(self):
        self.ask(False)
        out = self.execute("reply", execute=True)
        self.assertIn("not approved", out.lower())
        self.assertEqual(self.replied, [])

    # -- the draft leg -----------------------------------------------------

    def test_a_draft_needs_no_approval_and_reaches_no_send(self):
        # Ruled on for Phase 6: a draft is reversible and stays on the mailbox, so
        # it writes without a dialog — but it may not slip into the send path.
        out = self.execute("draft")
        self.assertEqual(self.dialog, [])
        self.assertEqual(len(self.drafted), 1, self.drafted)
        self.assertEqual(self.sent, [])
        self.assertIn("Draft 7 is in Gmail", out)

    def test_a_draft_carries_no_preview_flag(self):
        self.execute("draft")
        self.assertNotIn("preview", self.drafted[0])

    # -- the per-turn cap --------------------------------------------------

    def test_the_turn_cap_is_three(self):
        # Ruled on: higher and a runaway loop can spam a recipient before anyone
        # notices, because each send is approved one dialog at a time.
        self.assertEqual(agent.GMAIL_SEND_LIMIT, 3)

    def test_the_fourth_outbound_act_of_a_turn_is_refused_without_a_dialog(self):
        self.ask(True)
        for _ in range(3):
            self.execute("send", execute=True)
        self.assertEqual(len(self.sent), 3, self.sent)
        out = self.execute("send", execute=True)
        self.assertTrue(out.startswith("ERROR"), out)
        self.assertIn("3", out)
        self.assertEqual(len(self.sent), 3, self.sent)
        self.assertEqual(len(self.dialog), 3, self.dialog)

    def test_sends_and_replies_share_one_cap(self):
        self.ask(True)
        self.execute("send", execute=True)
        self.execute("reply", execute=True)
        self.execute("send", execute=True)
        out = self.execute("reply", execute=True)
        self.assertTrue(out.startswith("ERROR"), out)
        self.assertEqual(len(self.sent), 2, self.sent)
        self.assertEqual(len(self.replied), 1, self.replied)

    def test_a_denied_send_does_not_spend_a_slot(self):
        # Otherwise three nos from the user would lock the turn out of a fourth ask
        # the user might have said yes to.
        self.ask(False)
        for _ in range(3):
            self.execute("send", execute=True)
        self.assertEqual(self.sent, [])
        self.ask(True)
        out = self.execute("send", execute=True)
        self.assertIn("Sent to bob@example.com", out)

    def test_a_preview_does_not_spend_a_slot(self):
        self.ask(True)
        for _ in range(4):
            self.execute("send")
        for _ in range(3):
            self.execute("send", execute=True)
        self.assertEqual(len(self.sent), 7, self.sent)

    def test_a_draft_does_not_spend_a_send_slot(self):
        self.ask(True)
        for _ in range(4):
            self.execute("draft")
        out = self.execute("send", execute=True)
        self.assertIn("Sent to bob@example.com", out)
        self.assertEqual(len(self.drafted), 4, self.drafted)

    def test_a_read_never_touches_the_send_counter(self):
        with mock.patch.object(agent, "gmail_unread", return_value="LIST"):
            for _ in range(5):
                agent._execute_tool_impl(_call("unread", "3"))
        self.ask(True)
        for _ in range(3):
            self.execute("send", execute=True)
        self.assertEqual(len(self.sent), 3, self.sent)

    def test_the_cap_resets_at_the_turn_boundary(self):
        self.ask(True)
        for _ in range(3):
            self.execute("send", execute=True)
        self.assertTrue(self.execute("send", execute=True).startswith("ERROR"))
        agent.reset_gmail_sends()
        out = self.execute("send", execute=True)
        self.assertIn("Sent to bob@example.com", out)

    def test_the_reset_runs_beside_the_other_per_turn_reset(self):
        # The counter is module state, so it is only per-turn because something
        # clears it. `reset_python_failures` is the turn-boundary reset that was
        # already there; a reset that drifts away from it stops running.
        source = (ROOT / "agent.py").read_text(encoding="utf-8").splitlines()
        at = [i for i, line in enumerate(source)
              if line.strip() == "reset_python_failures()"]
        self.assertEqual(len(at), 1, at)
        window = source[at[0]:at[0] + 8]
        self.assertTrue(any("reset_gmail_sends()" in line for line in window),
                        window)


if __name__ == "__main__":
    unittest.main()
