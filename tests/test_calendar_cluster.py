"""Phase 6b: the `calendar` cluster (roadmap §9.1, the calendar leg).

Run: python -m unittest tests.test_calendar_cluster -v

Nothing in this file may reach Google Calendar. The four handlers are patched at
the `agent` level, and the legs that let a real handler run patch `agent._heavy`,
the seam that imports `calendar_tool` — which is also the seam that would build an
authenticated client. Since Phase 6b the cluster's write acts can move an event
other people are invited to, so only the dispatch boundary proves the gate ran.
The §7.3 legs patch `kali_bus.request_action_approval` as well, so an approval is
always a scripted answer rather than a dialog waiting on a human.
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
import prompt_router
import prompt_catalog as pc
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, InputValidationError,
    batch_execution_mode, call_action, effective_effect_class,
    effective_is_polling, validate_input,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"

READS = ("list", "search")
WRITES = ("create", "update")
ACTIONS = READS + WRITES

# `delete` is not here by accident. Phase 6b ships read/create/update; cancelling
# an event emails every attendee a cancellation and has no undo the assistant can
# offer, so it stays out of the advertised set until it is ruled on. The leg that
# pins this uses it as the nonsense word.
NOT_AN_ACTION = "delete"

# One representative input per action, in the format its handler parses: text for
# the reads, the whole write contract for the writes.
SAMPLE = {
    "list": "",
    "search": "dentist",
    "create": {"summary": "Standup", "start": "2026-12-20 09:00"},
    "update": {"uid": "evt9", "start": "2026-12-21 10:00"},
}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "list": "calendar_list",
    "search": "calendar_search",
    "create": "calendar_create",
    "update": "calendar_update",
}

# The live census. `calendar` is the second step-6-style cluster that raises it
# rather than trading: no flat `calendar_*` name ever existed, so the cluster row
# is a new declaration, 23 to 24. The `gmail` pair at
# tests/test_gmail_cluster.py:93 records the earlier one. `presence` took it to 25
# on 2026-12-14: the first row a `tools/` file declared rather than an inline one,
# so the census now counts two kinds of site. `goals` made it 26 the same day.
DECLARATIONS_BEFORE = 23
DECLARATIONS_AFTER = 24
DECLARATIONS_NOW = 26

# What the library answers, so a leg can name the difference between a write that
# happened and one that was only shown.
PROVED = {
    "create": 'Created "Standup" on 2026-12-20 09:00-10:00 Asia/Singapore '
              '(event id evt9, calendar primary).',
    "update": 'Updated "Standup" on 2026-12-21 10:00-10:15 Asia/Singapore '
              '(event id evt9, calendar primary).',
}
UNPROVED = {
    "preview": 'Not created -- this is exactly what would be booked:\n\ntitle: "Standup"',
    "not-changed": 'Not changed -- this is exactly what would be sent:\n\nevent: evt9',
    "denied": "The create was not approved; the calendar was not changed.",
    "refused": "ERROR: calendar create needs a start.",
    # A response that came back without the id is a call the engine must not trust,
    # the same way a gmail send whose `messages.send` returned no id is unproven.
    "no_id": 'Created "Standup" on 2026-12-20 (event id None, calendar None).',
}
CLAIM = {
    "create": "I created the standup event on your calendar.",
    "update": "I edited the standup event to move it to Monday.",
}


def _call(action, argument=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "calendar", "action": action,
            "input": SAMPLE[action] if argument is None else argument}


def _spec():
    return agent.TOOL_REGISTRY.get("calendar")


def _identity(tool, text, action=None):
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


class CalendarRegistryTests(unittest.TestCase):
    """One row, the worst member's class, and the per-action rows under it."""

    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())
        self.assertIn("calendar", agent.TOOL_REGISTRY.names)

    def test_the_cluster_adds_one_declaration(self):
        self.assertEqual(len(agent.TOOL_REGISTRY), DECLARATIONS_NOW)
        self.assertEqual(len(_census.sites()), DECLARATIONS_NOW)
        self.assertEqual(DECLARATIONS_AFTER, DECLARATIONS_BEFORE + 1)

    def test_no_flat_member_is_registered(self):
        declared = set(agent.TOOL_REGISTRY.names) | set(agent.ALIASES)
        for action in ACTIONS:
            self.assertNotIn(f"calendar_{action}", declared, action)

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
                                 "read_only")
        for action in WRITES:
            with self.subTest(action=action):
                self.assertEqual(effective_effect_class(spec, _call(action)), "write")

    def test_an_unnamed_action_keeps_the_declared_worst(self):
        # Fail closed: a call the table does not know is treated as the write, so a
        # typo cannot buy a read-only batching or verification allowance.
        self.assertEqual(effective_effect_class(_spec(), {"action": "browse"}), "write")

    def test_the_cluster_carries_the_oauth_clusters_timeout(self):
        # The first call on a narrow token opens a browser and waits for a human to
        # finish consenting; 20 s would cut that off mid-login.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_offers_exactly_the_four_actions(self):
        self.assertEqual(_spec().input_schema["properties"]["action"]["enum"],
                         sorted(ACTIONS))

    def test_the_schema_takes_text_for_reads_and_an_object_for_writes(self):
        for action in READS:
            with self.subTest(action=action):
                validate_input(_spec().input_schema,
                               {"action": action, "input": "8|30"})
        for action in WRITES:
            with self.subTest(action=action):
                validate_input(_spec().input_schema,
                               {"action": action, "input": SAMPLE[action]})

    def test_the_schema_refuses_a_field_the_handler_does_not_read(self):
        # `additionalProperties: False` is what makes `confirm` unreachable from a
        # native call rather than merely disowned by the dispatcher.
        for payload in ({"action": "create", "input": {"confirm": True}},
                        {"action": "create", "input": {"colour": "blue"}},
                        {"action": "create", "input": ["not", "an", "object"]}):
            with self.subTest(payload=payload):
                with self.assertRaises(InputValidationError):
                    validate_input(_spec().input_schema, payload)

    def test_the_execute_flag_is_the_only_approval_shaped_key_it_accepts(self):
        validate_input(_spec().input_schema,
                       {"action": "create",
                        "input": {"summary": "X", "start": "2026-12-20 09:00",
                                  "execute": True, "notify": False}})

    def test_the_cluster_is_listed_where_object_inputs_are_declared(self):
        # Missing row here is how `images` made its acts unreachable from a native
        # turn while every text call kept working.
        self.assertIn("calendar", agent.OBJECT_INPUT_TOOLS)
        for action in WRITES:
            self.assertIn(("calendar", action), agent.OBJECT_INPUT_MEMBERS)


class CalendarDispatchTests(unittest.TestCase):
    """The action picks the handler, and the handler is the module-level name."""

    def setUp(self):
        self.lib = mock.Mock()
        self.lib.list_events.return_value = "Nothing scheduled in the next 14 day(s)."
        self.lib.search_events.return_value = "No upcoming events matching 'dentist'."
        patch = mock.patch.object(agent, "_heavy", return_value=self.lib)
        patch.start()
        self.addCleanup(patch.stop)

    def test_every_action_reaches_its_handler(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                handler = getattr(agent, HANDLERS[action])
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value=action) as probe:
                    agent.calendar_action_tool(_call(action))
                probe.assert_called_once()
                self.assertTrue(callable(handler))

    def test_an_unknown_action_is_refused_with_the_real_list(self):
        out = agent.calendar_action_tool({"action": NOT_AN_ACTION, "input": ""})
        self.assertIn("ERROR", out)
        self.assertIn(NOT_AN_ACTION, out)
        for action in ACTIONS:
            self.assertIn(action, out)
        self.lib.list_events.assert_not_called()

    def test_a_write_with_text_instead_of_an_object_is_refused(self):
        for action in WRITES:
            with self.subTest(action=action):
                out = agent.calendar_action_tool(
                    {"action": action, "input": "Standup tomorrow 9"})
                self.assertIn("ERROR", out)
                self.assertIn("input", out)
        self.lib.create_event.assert_not_called()

    def test_a_read_with_an_empty_argument_uses_the_default_window(self):
        agent.calendar_action_tool({"action": "list", "input": ""})
        self.lib.list_events.assert_called_once_with()

    def test_the_list_argument_forwards_count_and_window(self):
        agent.calendar_action_tool({"action": "list", "input": "8|30"})
        self.lib.list_events.assert_called_once_with(8, 30)

    def test_a_non_numeric_window_is_refused_rather_than_defaulted(self):
        out = agent.calendar_action_tool({"action": "list", "input": "next week"})
        self.assertIn("ERROR", out)
        self.lib.list_events.assert_not_called()

    def test_the_search_forwards_the_query_whole(self):
        agent.calendar_action_tool({"action": "search", "input": "  dentist "})
        self.lib.search_events.assert_called_once_with("dentist")

    def test_an_empty_search_never_reaches_the_library(self):
        out = agent.calendar_action_tool({"action": "search", "input": "   "})
        self.assertIn("ERROR", out)
        self.lib.search_events.assert_not_called()


class CalendarTimezoneTests(unittest.TestCase):
    """§9.1's actual requirement: the cluster must not touch a time.

    Every zone rule lives in `calendar_tool` (tests/test_calendar_service.py owns
    those legs). What this class pins is that the cluster neither re-formats a time
    nor invents a default one, because an agent-side `datetime.now()` fallback is
    exactly how a booking drifts to the machine's assumption instead of the user's.
    """

    def setUp(self):
        self.lib = mock.Mock()
        self.lib.create_event.return_value = PROVED["create"]
        self.lib.update_event.return_value = PROVED["update"]
        patch = mock.patch.object(agent, "_heavy", return_value=self.lib)
        patch.start()
        self.addCleanup(patch.stop)
        approval = mock.patch.object(agent.kali_bus, "request_action_approval",
                                     return_value=True)
        approval.start()
        self.addCleanup(approval.stop)
        agent.reset_calendar_writes()
        self.addCleanup(agent.reset_calendar_writes)

    def book(self, **fields):
        agent.calendar_action_tool({"action": "create",
                                    "input": dict(fields, execute=True)})
        return self.lib.create_event.call_args

    def test_a_bare_wall_time_reaches_the_library_untouched(self):
        kwargs = self.book(summary="Standup", start="2026-12-20 09:00").kwargs
        self.assertEqual(kwargs["start_text"], "2026-12-20 09:00")

    def test_an_offset_the_user_typed_survives_the_trip(self):
        kwargs = self.book(summary="Sync", start="2026-12-20T09:00:00-05:00").kwargs
        self.assertEqual(kwargs["start_text"], "2026-12-20T09:00:00-05:00")

    def test_a_bare_date_reaches_the_library_as_a_date(self):
        kwargs = self.book(summary="Leave", start="2026-12-23").kwargs
        self.assertEqual(kwargs["start_text"], "2026-12-23")
        self.assertNotIn("all_day", kwargs)

    def test_the_cluster_supplies_no_start_of_its_own(self):
        # No `now`, no default: a create with no time must be refused by the
        # library's own rule about a missing start, not silently booked at midnight.
        kwargs = self.book(summary="Mystery").kwargs
        self.assertEqual(kwargs["start_text"], "")
        self.assertEqual(kwargs["end_text"], "")

    def test_an_update_names_only_the_fields_it_carries(self):
        agent.calendar_action_tool({"action": "update",
                                    "input": {"uid": "evt9", "location": "Room 3",
                                              "execute": True}})
        kwargs = self.lib.update_event.call_args.kwargs
        self.assertEqual(sorted(kwargs), ["location", "notify", "preview", "uid"])


class CalendarGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_no_calendar_action_gets_a_polling_allowance(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(_spec(), _call(action)))

    def test_every_action_has_its_own_guard_identity(self):
        self.assertEqual(len({_identity("calendar", SAMPLE[a], a) for a in ACTIONS}),
                         len(ACTIONS))

    def test_a_repeated_identical_read_is_blocked(self):
        # The cluster has no retired spelling to alternate with, so the streak here
        # is the honest one: the same call four times in a row.
        guard = self._guard()
        seen = []
        for _ in range(4):
            name, payload = agent._guard_identity(
                {"tool": "calendar", "action": "list", "input": ""})
            seen.append(guard.check(name, payload).value)
            guard.record(name, payload, "NOTHING SCHEDULED")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])


class CalendarOutboundTests(unittest.TestCase):
    """Roadmap §7.3: an act that moves a shared calendar needs a human yes.

    The library is the seam: `create_event` and `update_event` are reached through
    the patched `_heavy`, so a leg can prove the gate ran without a token, a socket
    or a calendar.
    """

    def setUp(self):
        self.lib = mock.Mock()
        self.lib.create_event.side_effect = lambda **kw: (
            'Not created -- preview\n\ntitle: "Standup"' if kw.get("preview")
            else PROVED["create"])
        self.lib.update_event.side_effect = lambda **kw: (
            "Not changed -- preview\n\nevent: evt9" if kw.get("preview")
            else PROVED["update"])
        for target, attr, value in (
                (agent, "_heavy", self.lib),
                (agent.kali_bus, "request_action_approval", mock.Mock(return_value=True)),
        ):
            patch = mock.patch.object(target, attr, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        self.approval = agent.kali_bus.request_action_approval
        agent.reset_calendar_writes()
        self.addCleanup(agent.reset_calendar_writes)

    def ask(self, action, **extra):
        return agent.calendar_action_tool(
            {"action": action, "input": dict(SAMPLE[action], **extra)})

    def test_a_write_without_execute_only_shows_the_change(self):
        for action in WRITES:
            with self.subTest(action=action):
                out = self.ask(action)
                self.assertIn("Not ", out)
                self.assertIn("execute", out)
                perform = getattr(self.lib, f"{action}_event")
                self.assertEqual(perform.call_args.kwargs["preview"], True)
        self.approval.assert_not_called()

    def test_the_hint_names_the_act_that_was_called(self):
        # A preview that suggests the wrong verb teaches the model to write a new
        # event when it meant to move one.
        for action in WRITES:
            with self.subTest(action=action):
                self.assertIn(f'calendar(action="{action}"', self.ask(action))

    def test_a_preview_costs_no_approval_and_no_budget(self):
        for _ in range(4):
            self.ask("create")
        self.approval.assert_not_called()
        self.assertEqual(agent._CALENDAR_WRITES["count"], 0)

    def test_confirm_in_the_payload_is_refused_before_anything_runs(self):
        for action in WRITES:
            with self.subTest(action=action):
                out = self.ask(action, confirm=True)
                self.assertIn("not user approval", out)
        self.approval.assert_not_called()
        self.lib.create_event.assert_not_called()

    def test_an_approved_write_runs_once_with_preview_off(self):
        for action in WRITES:
            with self.subTest(action=action):
                agent.reset_calendar_writes()
                self.lib.reset_mock()
                self.approval.reset_mock()
                out = self.ask(action, execute=True)
                self.assertIn("event id evt9", out)
                perform = getattr(self.lib, f"{action}_event")
                self.assertEqual(perform.call_args.kwargs["preview"], False)
                self.approval.assert_called_once()
                self.assertEqual(agent._CALENDAR_WRITES["count"], 1)

    def test_the_approval_dialog_is_asked_as_a_calendar_action(self):
        # Without the kind the dialog falls back to the generic title, and a user
        # approving "Action approval" cannot tell a booking from a file move.
        self.ask("create", execute=True)
        self.assertEqual(self.approval.call_args.kwargs["kind"], "calendar")

    def test_the_dialog_objective_names_the_event_and_when(self):
        self.ask("create", execute=True)
        objective = self.approval.call_args.args[0]
        self.assertIn("Standup", objective)
        self.assertIn("2026-12-20 09:00", objective)

    def test_the_dialog_plan_carries_the_act_and_the_id(self):
        self.ask("update", execute=True)
        plan = self.approval.call_args.args[1]
        self.assertEqual(plan[0][0], "update")
        self.assertEqual(plan[0][1], "evt9")

    def test_a_denial_writes_nothing_and_spends_nothing(self):
        self.approval.return_value = False
        out = self.ask("create", execute=True)
        self.assertIn("not approved", out)
        self.lib.create_event.assert_not_called()
        self.assertEqual(agent._CALENDAR_WRITES["count"], 0)

    def test_three_denials_still_leave_a_fourth_askable(self):
        self.approval.return_value = False
        for _ in range(3):
            self.ask("create", execute=True)
        self.assertEqual(self.approval.call_count, 3)
        self.approval.return_value = True
        self.assertIn("event id evt9", self.ask("create", execute=True))

    def test_the_cap_refuses_before_opening_a_dialog(self):
        for _ in range(agent.CALENDAR_WRITE_LIMIT):
            self.ask("create", execute=True)
        self.assertEqual(self.approval.call_count, agent.CALENDAR_WRITE_LIMIT)
        out = self.ask("create", execute=True)
        self.assertIn("ERROR", out)
        self.assertIn(str(agent.CALENDAR_WRITE_LIMIT), out)
        self.assertEqual(self.approval.call_count, agent.CALENDAR_WRITE_LIMIT)
        self.assertEqual(self.lib.create_event.call_count, agent.CALENDAR_WRITE_LIMIT)

    def test_the_cap_counts_writes_across_both_acts(self):
        self.ask("create", execute=True)
        self.ask("update", execute=True)
        self.ask("create", execute=True)
        self.assertEqual(agent._CALENDAR_WRITES["count"], agent.CALENDAR_WRITE_LIMIT)
        self.assertIn("ERROR", self.ask("update", execute=True))

    def test_the_cap_resets_at_the_turn_boundary(self):
        for _ in range(agent.CALENDAR_WRITE_LIMIT):
            self.ask("create", execute=True)
        agent.reset_calendar_writes()
        self.assertEqual(agent._CALENDAR_WRITES["count"], 0)
        self.assertIn("event id evt9", self.ask("create", execute=True))

    def test_the_reset_runs_beside_the_other_per_turn_resets(self):
        source = (ROOT / "agent.py").read_text(encoding="utf-8")
        at = source.index("    reset_gmail_sends()\n")
        self.assertIn("    reset_calendar_writes()\n", source[at:at + 200])

    def test_a_read_never_asks(self):
        for action in READS:
            with self.subTest(action=action):
                agent.calendar_action_tool(
                    {"action": action, "input": SAMPLE[action]})
                self.approval.assert_not_called()

    def test_the_library_is_reached_through_the_deferred_import(self):
        # `_heavy` is the seam that would open the google-api chain: importing
        # `calendar_tool` at module level would pay that cost at every boot.
        self.assertIn("calendar_tool", agent._HEAVY)
        head = (ROOT / "agent.py").read_text(encoding="utf-8").split("def chat(")[0]
        self.assertNotIn("import calendar_tool", head)


class CalendarVerificationTests(unittest.TestCase):
    """A claimed booking must be backed by the id Google assigned."""

    def evidence(self, action, argument=None):
        return verification_adapter._actions_for(
            "calendar", {"action": action,
                         "input": SAMPLE[action] if argument is None else argument})

    def test_the_evidence_table_carries_one_row_per_act(self):
        self.assertEqual(
            sorted(key[1] for key in verification_adapter.DOMAIN_ACTION_EVIDENCE
                   if key[0] == "calendar"),
            sorted(ACTIONS))

    def test_the_reads_evidence_a_read(self):
        for action in READS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"read"}))
                self.assertTrue(verification_adapter.tool_is_read_only(
                    "calendar", _call(action)))

    def test_the_writes_are_not_reads(self):
        for action in WRITES:
            with self.subTest(action=action):
                self.assertFalse(verification_adapter.tool_is_read_only(
                    "calendar", _call(action)))

    def test_an_update_evidences_an_edit_not_a_create(self):
        self.assertEqual(self.evidence("update"), frozenset({"edit"}))
        self.assertNotIn("create", self.evidence("update"))

    def test_the_bare_cluster_call_is_not_a_read(self):
        self.assertFalse(verification_adapter.tool_is_read_only("calendar", ""))

    def supported(self, action, output):
        engine = verification_adapter.build_engine(
            [("calendar", {"action": action, "input": SAMPLE[action]}, output)])
        return verification_adapter.reply_is_supported(engine, CLAIM[action])

    def test_the_claim_sentences_actually_claim_the_verbs(self):
        # Precondition for the gate legs: if the verb were never detected, every
        # assertFalse below would pass for the wrong reason.
        self.assertIn("create", verification_adapter.build_engine([])
                      .claimed_actions(CLAIM["create"]))
        self.assertIn("edit", verification_adapter.build_engine([])
                      .claimed_actions(CLAIM["update"]))

    def test_a_server_receipt_proves_a_booking(self):
        # Positive control: a gate that refused every output would keep an honest
        # "booked it" unsent, and refusals alone cannot tell that apart.
        for action in WRITES:
            with self.subTest(action=action):
                self.assertTrue(self.supported(action, PROVED[action]))

    def test_a_call_that_changed_nothing_does_not_prove_a_booking(self):
        for action in WRITES:
            for case, output in UNPROVED.items():
                with self.subTest(action=action, case=case):
                    self.assertFalse(self.supported(action, output))

    def test_a_read_line_proves_a_read_and_not_a_booking(self):
        listed = "3 event(s) in the next 14 day(s), times in Asia/Singapore:\n[evt9] ..."
        engine = verification_adapter.build_engine(
            [("calendar", {"action": "list", "input": ""}, listed)])
        self.assertTrue(verification_adapter.reply_is_supported(
            engine, "I read your calendar for the next two weeks."))
        self.assertFalse(verification_adapter.reply_is_supported(
            engine, CLAIM["create"]))


class CalendarPromptTests(unittest.TestCase):
    def test_the_catalog_describes_one_tool(self):
        self.assertIn("calendar", pc.DESCRIPTIONS)
        self.assertIn("calendar", pc.EXTRA_KEYWORDS)

    def test_the_description_names_all_four_acts_and_the_gate(self):
        text = pc.DESCRIPTIONS["calendar"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)
        self.assertIn("approval", text)

    def test_the_description_says_a_time_belongs_to_the_user(self):
        # The model has to know it may send "tomorrow 9" and must not normalise it
        # to UTC itself, which is the one instruction that keeps the zone honest.
        text = pc.DESCRIPTIONS["calendar"].lower()
        self.assertIn("your own zone", text)
        self.assertIn("not utc", text)

    def test_the_spec_description_carries_the_same_promise(self):
        description = _spec().description.lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, description)
        self.assertIn("approve", description)
        self.assertIn("zone", description)

    def test_the_keyword_row_carries_the_day_words(self):
        carried = set(pc.EXTRA_KEYWORDS["calendar"])
        for word in ("calendar", "event", "schedule", "tomorrow", "meeting"):
            with self.subTest(word=word):
                self.assertIn(word, carried)

    def test_a_schedule_request_boosts_the_cluster(self):
        # Routing is what grants the tool at all. Before this cluster nothing did,
        # and a request that names a day rather than an app boosted no row.
        for request in ("What have I got tomorrow?",
                        "Anything on the agenda for Friday?",
                        "Book a slot with the dentist"):
            with self.subTest(request=request):
                self.assertEqual(prompt_router.keyword_hits(request, _tools())
                                 .get("calendar"), 1)
                self.assertIn("calendar",
                              prompt_router.expose_tools(request, _tools(), k=8,
                                                         ranker=lambda q, n: []))

    def test_the_routed_catalog_carries_the_cluster(self):
        names = {t.name for t in
                 pc.build_tools(frozenset(agent._available_tool_names()))}
        self.assertIn("calendar", names)

    def test_the_static_prompt_advertises_the_cluster(self):
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertIn("calendar", names)
        self.assertEqual(len(names), DECLARATIONS_NOW)

    def test_the_plan_prompt_row_carries_the_action_count(self):
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode", return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        row = [l for l in prompt.splitlines() if l.startswith("- calendar:")]
        self.assertEqual(len(row), 1, row)
        self.assertIn("[write, 4 actions, 45s]", row[0])

    def test_the_step_line_names_the_cluster_and_its_action(self):
        head = native_tools.step_head("calendar", {"action": "list", "input": ""})
        self.assertIn("calendar[list]", head)


class CalendarManualTests(unittest.TestCase):
    def setUp(self):
        self.text = MANUAL.read_text(encoding="utf-8")

    def row(self):
        lines = self.text.splitlines()
        at = next(i for i, line in enumerate(lines) if line.startswith("  calendar("))
        row = lines[at]
        for line in lines[at + 1:]:
            if not line.startswith("    "):
                break
            row += "\n" + line
        return row

    def test_the_manual_names_the_cluster_for_every_act(self):
        row = self.row()
        self.assertIn("calendar(action=", row)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'"{action}"', row)

    def test_the_manual_keeps_the_approval_promise(self):
        self.assertIn("approval", self.row().lower())

    def test_the_manual_states_the_zone_rule(self):
        # The line a human reads to learn that "9" means their 9. Without it a user
        # has no way to know which zone an overseas booking will be shown in.
        self.assertIn("never UTC", self.row())

    def test_the_manual_does_not_advertise_a_delete(self):
        self.assertNotIn('calendar(action="delete"', self.row())


def _tools():
    return pc.build_tools(frozenset(agent._available_tool_names()))



if __name__ == "__main__":
    unittest.main(verbosity=2)
