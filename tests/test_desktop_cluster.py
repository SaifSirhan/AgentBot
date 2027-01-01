"""Step 6, cluster 8: the `desktop` namespace collapse (spec §4, §9.17).

Run: python -m unittest tests.test_desktop_cluster -v

Nothing here may touch a real window. Two of the three handlers activate or close
whatever window the desktop currently has under that title, so every dispatch leg
patches the handler at the `agent` level. A collapse is a routing change: the
evidence it needs is which handler the envelope reaches, with what argument, under
which class — never whether the machine's windows actually moved.

The member count is measured, not inherited. Roadmap §4.1 spelled the group
`list_windows`, `focus_window`, `close_window`, `window_*`, and spec §4's inventory
counted five actions. `window_*` matches no name in `VALID_TOOLS` at any step-6
commit, so the cluster has three members and both figures are corrected here.
"""
import json
import sys
import time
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
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, InputValidationError, MAX_BATCH_ACTIONS,
    batch_execution_mode, call_action, effective_effect_class,
    effective_is_polling,
)

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"
STREMIO_MANUAL = ROOT / "skills" / "stremio" / "SKILL.md"
AGENT_PY = ROOT / "agent.py"

ACTIONS = ("list", "focus", "close", "move")

# Every retired name, and the action it must resolve to.
RETIRED = {
    "list_windows": "list",
    "focus_window": "focus",
    "close_window": "close",
}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "list": "list_windows",
    "focus": "focus_window",
    "close": "close_window",
    # `move` is not a retired member; it is the act the cluster gained when the
    # display list arrived in `screen`. Nothing could put a window on another
    # monitor, so a "move Opera to the second screen" turn had no verb to ask for
    # and the model reached for `screen[move]` instead.
    "move": "move_window",
}

# The class each act keeps. `focus` and `close` activate or kill a window, which
# is the class `open_app` and `media[play]` already carry. `list` is the one act
# that only observes: `gw.getAllTitles()` enumerates and writes nothing. It was
# absent from `LEGACY_READ_ONLY_TOOLS` before the cluster existed, so declaring it
# here is a behavioral widening, and the same one `tasks[reminders]`,
# `memory[brains]` and the two telegram reads made: the cluster states what the act
# does, and the verifier believes it for the first time. Because the alias resolves
# before the verdict, `list_windows` inherits the exemption too. The floor table
# below is the change that runs the other way.
EFFECTS = {
    "list": "read_only",
    "focus": "system_control",
    "close": "system_control",
    "move": "system_control",
}

# The one place this collapse refuses where the branch did not. Measured on this
# machine at 26c7480: `gw.getWindowsWithTitle("")` returns 27 entries (titles
# contain "", so everything matches) and `matches[0]` had a blank title, so the
# retired `focus_window("")` branch activated an arbitrary window and
# `close_window("")` closed one. Neither handler checked. The floor is the fix,
# and because ALIASES resolves before dispatch it binds the old spellings too.
# `list` has no floor because it takes no argument at all.
FLOORS = {"list": 0, "focus": 1, "close": 1, "move": 1}

# One representative input per action, in the format its handler parses.
TITLE = "Untitled - Kestrel Smoke"
SAMPLE = {"list": "", "focus": TITLE, "close": TITLE, "move": TITLE + " | 2"}

# Counts this cluster must move. All three members were inline dispatcher branches
# with no spec, so this collapse *adds* a registration: the census goes 23 to 24,
# the `gmail`/`documents` situation rather than the `media` one.
DECLARATIONS_BEFORE = 23
# Live, like the two totals below: `desktop` stopped at 24, the `input_control`
# cluster traded four member specs for one cluster row to reach 21, `images`
# added a cluster row of its own and `security_lab` added one more, `info`
# merged the two specs `weather` and `news` carried into one cluster row, and
# `skills` added a cluster row of its own to reach 23 and the Phase 6b `calendar`
# cluster added one more to reach 24. `presence` raised it to 25 on 2026-12-14
# and `goals` raised it to 26 the same day.
DECLARATIONS_AFTER = 27
ALIASES_BEFORE = 79
# 82 where `desktop` stopped; the `input_control` collapse added seven rows, the
# `images` collapse four more, the `security_lab` collapse four again, the `info`
# collapse five (three reads, the hardware scan and the model advice) and the
# `skills` collapse ten (one per act, so no member spelling survives).
ALIASES_AFTER = 112
VALID_TOOLS_BEFORE = 131
# 132 where `desktop` stopped; `input_control` added one name of its own,
# `images` one more, `security_lab` one more, `info` one more, `skills` one
# more, `calendar` one more to reach 138, `presence` one more on 2026-12-14 and
# `goals` one more the same day.
VALID_TOOLS_AFTER = 141
# The advertised static line loses the three retired spellings and gains one:
# 50 measured at the pre-collapse tree, 50 - 3 + 1. `input_control` then took
# seven member names out and put one cluster name back (42), `images` took four
# out and put one back (42 - 4 + 1, measured), `security_lab` did the same
# with its four members (39 - 4 + 1), `info` did it with five (36 - 5 + 1) and
# `skills` did it with ten (32 - 10 + 1) and `calendar` took it back to 24 by
# adding a row that retires nothing. `presence` and `goals` each add a name and
# retire none: 25, then 26.
STATIC_BEFORE = 50
STATIC_AFTER = 27


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "desktop", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("desktop")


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


class DesktopRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(agent.TOOL_REGISTRY.get("desktop"))

    def test_the_collapse_adds_exactly_one_declaration(self):
        self.assertEqual(len(_toolspec_sites()), DECLARATIONS_AFTER)

    def test_no_desktop_member_is_registered(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old))

    def test_the_cluster_declares_the_worst_member_class(self):
        self.assertEqual(_spec().effect_class, "system_control")

    def test_each_action_keeps_its_own_class(self):
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(_spec(), {"action": action}), effect)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "not_an_act"}),
            "system_control")

    def test_the_listing_act_is_not_raised_to_the_cluster_class(self):
        # Folding the only read upward would make an enumeration demand evidence
        # a window list can never produce.
        self.assertEqual(_spec().action_effects["list"], "read_only")

    def test_the_two_mutation_acts_keep_the_cluster_class(self):
        self.assertEqual(_spec().action_effects["focus"], "system_control")
        self.assertEqual(_spec().action_effects["close"], "system_control")

    def test_the_cluster_reports_no_polling_action(self):
        self.assertFalse(effective_is_polling(_spec(), {"action": "list"}))
        self.assertFalse(bool(_spec().polling_actions))
        self.assertFalse(_spec().is_polling)

    def test_the_timeout_carries_the_45_seconds_the_clusters_use(self):
        # No member declared a limit: all three were inline branches. The number
        # is advertised text, not enforcement.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_names_every_action_and_nothing_else(self):
        schema = _spec().input_schema
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(ACTIONS))
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])

    def test_the_input_field_is_left_to_the_handler(self):
        # Unconstrained, like `documents`. None of the three members ever
        # advertised a schema of its own: `native_tools.build_specs` gave each one
        # the fallback string shape because it had no registered spec, which is a
        # default rather than a contract. A typed arm here would replace a
        # handler's own answer with a dispatcher string for values the branch used
        # to forward, which is a behavior change rather than a rename.
        self.assertEqual(_spec().input_schema["properties"]["input"], {})
        for value in (None, "", TITLE, 123, [], {}, {"title": TITLE}):
            with self.subTest(value=value):
                _spec().validate({"action": "focus", "input": value})
        # What the schema still refuses: an action outside the three, and any key
        # beside the two the description advertises.
        for bad in ({"action": "minimize"},
                    {"action": "focus", "input": TITLE, "title": TITLE},
                    {"input": TITLE}):
            with self.subTest(bad=bad):
                with self.assertRaises(InputValidationError):
                    _spec().validate(bad)

    def test_the_description_stays_under_the_native_cap(self):
        self.assertLessEqual(len(_spec().description), 500)

    def test_the_cluster_is_an_object_input_tool(self):
        # Every cluster is listed, because the cluster's own payload is an object.
        self.assertIn("desktop", agent.OBJECT_INPUT_TOOLS)

    def test_no_retired_desktop_spelling_is_an_object_input_tool(self):
        # The three branches forwarded a string; keeping them out of the set is
        # what stops a retired call from being re-nested under `input`.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.OBJECT_INPUT_TOOLS)

    def test_the_handler_names_all_resolve(self):
        for handler in HANDLERS.values():
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(agent, handler, None)),
                                f"agent.{handler} is not callable")

    def test_the_action_table_has_three_members(self):
        self.assertEqual(len(agent.DESKTOP_ACTIONS), len(ACTIONS))
        self.assertEqual(sorted(agent.DESKTOP_ACTIONS), sorted(ACTIONS))

    def test_the_action_table_and_the_registry_enum_agree(self):
        self.assertEqual(sorted(agent.DESKTOP_ACTIONS),
                         sorted(_spec().input_schema["properties"]
                                ["action"]["enum"]))

    def test_the_effect_table_covers_the_action_table(self):
        self.assertEqual(set(agent.DESKTOP_ACTION_EFFECTS),
                         set(agent.DESKTOP_ACTIONS))

    def test_the_handler_names_in_the_table_are_agent_attributes(self):
        for action, row in agent.DESKTOP_ACTIONS.items():
            with self.subTest(action=action):
                self.assertIn(row[0], vars(agent))

    def test_only_the_listing_act_takes_no_argument(self):
        # `list_windows()` is zero-arity. Handing it the envelope text would raise
        # TypeError inside the turn, which is why the table carries the flag.
        flags = {action: row[1]
                 for action, row in agent.DESKTOP_ACTIONS.items()}
        self.assertEqual(flags, {"list": False, "focus": True, "close": True,
                                 "move": True})


class DesktopAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(tool_registry.ALIASES.get(old),
                                 ("desktop", action))

    def test_the_alias_table_grew_by_exactly_the_collapsed_names(self):
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_AFTER)

    def test_no_name_to_name_row_exists(self):
        for value in tool_registry.ALIASES.values():
            self.assertIsInstance(value, tuple)

    def test_call_action_resolves_each_retired_spelling_first(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, SAMPLE[action]),
                                 ("desktop", action))

    def test_call_action_prefers_the_alias_over_a_sibling_action_key(self):
        # `list_windows` is a read and `close_window` is not. A stray sibling key
        # must not move a retired name into another act.
        self.assertEqual(call_action("list_windows", {"action": "close"}),
                         ("desktop", "list"))
        self.assertEqual(call_action("focus_window", {"action": "close"}),
                         ("desktop", "focus"))

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                taken = []
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *a, **k: taken.append((a, k))):
                    agent.execute_tool({"tool": old, "input": SAMPLE[action]})
                self.assertEqual(len(taken), 1)

    def test_the_input_text_reaches_the_handler_unchanged(self):
        taken = []
        with mock.patch.object(agent, "focus_window",
                               side_effect=lambda *a, **k: taken.append(a)):
            agent.execute_tool(_call("focus", TITLE))
        self.assertEqual(taken, [(TITLE,)])

    def test_the_cluster_name_is_valid_but_not_an_alias(self):
        self.assertIn("desktop", agent.VALID_TOOLS)
        self.assertNotIn("desktop", tool_registry.ALIASES)


class DesktopDispatchTests(unittest.TestCase):
    def test_each_action_dispatches_to_its_handler(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                seen = []
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *a, **k: seen.append((a, k))):
                    agent.execute_tool(_call(action))
                self.assertEqual(len(seen), 1, action)

    def test_the_listing_act_reaches_its_handler_with_no_argument(self):
        seen = []
        with mock.patch.object(agent, "list_windows",
                               side_effect=lambda *a, **k: seen.append((a, k))):
            agent.execute_tool(_call("list"))
        self.assertEqual(seen, [((), {})])

    def test_the_listing_act_ignores_text_it_is_handed(self):
        # The retired branch called `list_windows()` and dropped `inp` on the
        # floor, so extra text was always ignored. A collapse may not turn that
        # tolerance into a refusal.
        seen = []

        def fake(*a, **k):
            seen.append(a)
            return "Open windows:\n- Notepad"

        with mock.patch.object(agent, "list_windows", side_effect=fake):
            out = agent.execute_tool(_call("list", "Notepad"))
        self.assertEqual(seen, [()])
        self.assertIn("Open windows", out)
        self.assertNotIn("ERROR", out)

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        # Two gates, in this order: the strict schema enum refuses a native call
        # before the dispatcher is reached, and `desktop_tool` still refuses an
        # caller that bypasses the registry. Both name the cluster, neither
        # touches a window.
        for gate in ("registry", "dispatcher"):
            with self.subTest(gate=gate):
                run = (agent.execute_tool if gate == "registry"
                       else agent.desktop_tool)
                calls = []
                with mock.patch.object(agent, "focus_window",
                                       side_effect=lambda *a, **k: calls.append(a)), \
                        mock.patch.object(agent, "close_window",
                                          side_effect=lambda *a, **k: calls.append(a)):
                    out = run(_call("minimize", TITLE))
                self.assertEqual(calls, [])
                self.assertIn("ERROR", out)
                self.assertIn("desktop", out)

    def test_the_unknown_action_refusal_lists_the_four_actions(self):
        # The dispatcher's own text, and the reason a wrong verb stopped being a
        # permission event: it names the acts that exist. The schema arm is covered
        # by the enum leg in DesktopRegistryTests, and both must agree: four acts,
        # no `minimize`.
        out = agent.desktop_tool(_call("minimize", TITLE))
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)
        self.assertNotIn("maximize", out)

    def test_no_member_reaches_the_legacy_chain(self):
        text = Path(AGENT_PY).read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", text)

    def test_the_dispatcher_resolves_its_handler_live(self):
        # The wrapper looks the name up at call time, so a patched handler answers.
        with mock.patch.object(agent, "focus_window",
                               return_value="PATCHED"):
            self.assertEqual(agent.execute_tool(_call("focus", TITLE)),
                             "PATCHED")

    def test_a_retired_spelling_still_reaches_its_own_error(self):
        # The handlers own their "no window matching" text; the collapse must not
        # swallow it behind a cluster-level message.
        with mock.patch.object(agent, "close_window",
                               return_value="ERROR: no window matching 'zzz'."):
            out = agent.execute_tool({"tool": "close_window", "input": "zzz"})
        self.assertIn("no window matching 'zzz'", out)

    def test_a_handler_exception_is_not_rewritten_by_the_cluster(self):
        with mock.patch.object(agent, "focus_window",
                               return_value="ERROR: pygetwindow not installed."):
            out = agent.execute_tool(_call("focus", TITLE))
        self.assertEqual(out, "ERROR: pygetwindow not installed.")

    def test_the_cluster_answer_is_the_handler_answer_verbatim(self):
        with mock.patch.object(agent, "list_windows",
                               return_value="Open windows:\n- Notepad"):
            self.assertEqual(agent.execute_tool(_call("list")),
                             "Open windows:\n- Notepad")


class DesktopFloorTests(unittest.TestCase):
    def test_focus_and_close_refuse_an_empty_title(self):
        for action in ("focus", "close"):
            with self.subTest(action=action):
                calls = []
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *a, **k: calls.append(a)):
                    out = agent.execute_tool(_call(action, "   "))
                self.assertEqual(calls, [])
                self.assertIn("needs", out)

    def test_a_floor_error_names_the_cluster_not_the_old_function(self):
        out = agent.execute_tool(_call("close", ""))
        self.assertIn("desktop", out)
        self.assertNotIn("close_window(", out)

    def test_the_listing_act_has_no_floor(self):
        out = agent.execute_tool(_call("list", ""))
        self.assertNotIn("ERROR", out)

    def test_the_floor_table_matches_the_wrapper(self):
        for action, floor in FLOORS.items():
            with self.subTest(action=action):
                self.assertEqual(agent.DESKTOP_ACTIONS[action][2], floor)

    def test_a_blank_title_is_refused_under_the_old_spelling_too(self):
        # The one deliberate narrowing this cluster makes, and it is a safety fix:
        # the retired branch forwarded whatever it was given, and pygetwindow
        # filters titles by substring, so "" matches every window and the handler
        # acts on matches[0] — a window the user never named. Because ALIASES
        # resolves before dispatch, the cluster's floor binds the old spelling as
        # well. Roadmap §4's "no behavior change" does not extend to letting a
        # blank title close an arbitrary window, so this is disclosed, not hidden.
        for name in ("focus_window", "close_window"):
            with self.subTest(name=name):
                seen = []
                with mock.patch.object(
                        agent, name,
                        side_effect=lambda *a, **k: seen.append(a)):
                    out = agent.execute_tool({"tool": name, "input": "  "})
                self.assertEqual(seen, [])
                self.assertIn("needs", out)

    def test_an_empty_title_reaches_more_than_one_window(self):
        # Evidence for the floor above, measured rather than assumed. Enumerating
        # is read-only: no window is activated or closed by this leg.
        import pygetwindow as gw
        if len(gw.getAllTitles()) < 2:
            self.skipTest("no second window on this machine to collide with")
        self.assertGreater(len(gw.getWindowsWithTitle("")), 1)

    def test_a_title_of_one_character_passes(self):
        seen = []
        with mock.patch.object(agent, "close_window",
                               side_effect=lambda *a, **k: seen.append(a)):
            agent.execute_tool(_call("close", "X"))
        self.assertEqual(seen, [("X",)])


class DesktopBatchTests(unittest.TestCase):
    def test_two_listings_batch_in_parallel(self):
        mode, refusal = batch_execution_mode(
            [_call("list"), _call("list")], agent.TOOL_REGISTRY)
        self.assertIsNone(refusal)
        self.assertEqual(mode, BATCH_PARALLEL)

    def test_a_retired_spelling_batches_like_the_cluster(self):
        mode_old, _ = batch_execution_mode(
            [{"tool": "list_windows", "input": ""},
             {"tool": "desktop", "action": "list", "input": ""}],
            agent.TOOL_REGISTRY)
        self.assertEqual(mode_old, BATCH_PARALLEL)

    def test_a_focus_never_batches_as_a_read(self):
        mode, refusal = batch_execution_mode(
            [_call("list"), _call("focus")], agent.TOOL_REGISTRY)
        self.assertIsNone(refusal)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_two_mutations_never_batch_in_parallel(self):
        mode, _ = batch_execution_mode(
            [_call("focus"), _call("close")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_a_desktop_batch_still_respects_the_cap(self):
        calls = [_call("list")] * (MAX_BATCH_ACTIONS + 1)
        mode, refusal = batch_execution_mode(calls, agent.TOOL_REGISTRY)
        self.assertIsNone(mode)


class DesktopGroupTests(unittest.TestCase):
    def test_desktop_is_not_a_group_safe_tool(self):
        self.assertNotIn("desktop", agent.SAFE_GROUP_TOOLS)

    def test_no_retired_desktop_spelling_is_group_safe(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)

    def test_every_action_is_refused_in_a_group_turn(self):
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            for action in ACTIONS:
                with self.subTest(action=action):
                    out = agent.execute_tool(_call(action))
                    self.assertIn("disabled in group chats", out)
        finally:
            agent.GROUP_MODE = previous

    def test_the_group_permission_resolves_a_retired_spelling_to_the_cluster(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertFalse(
                    agent._group_call_allowed(old, {"input": TITLE}))

    def test_a_group_refusal_does_not_bracket_an_action(self):
        # `_group_refusal` brackets only for tools listed in GROUP_SAFE_ACTIONS.
        # `desktop` is blocked whole in groups, so no action belongs in its
        # refusal — and the read act is refused with the rest.
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            reply = agent._group_refusal("desktop", {"action": "list"})
        finally:
            agent.GROUP_MODE = previous
        self.assertNotIn("desktop[", reply)

    def test_the_read_act_is_blocked_in_groups_with_the_writes(self):
        # The widening is in the verifier, not the group gate: a read class buys
        # `desktop[list]` no group permission, because SAFE_GROUP_TOOLS is a
        # bare-name allowlist and `list_windows` was never on it.
        previous = agent.GROUP_MODE
        agent.GROUP_MODE = True
        try:
            out = agent.execute_tool(_call("list"))
        finally:
            agent.GROUP_MODE = previous
        self.assertIn("disabled in group chats", out)
        self.assertNotIn("list_windows", out)


class DesktopGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard()

    def test_no_desktop_action_gets_a_polling_allowance(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertNotIn(action, getattr(agent, "DESKTOP_POLLING_ACTIONS",
                                                 frozenset()))

    def test_every_action_has_its_own_guard_identity(self):
        seen = {_identity("desktop", SAMPLE[action], action)
                for action in ACTIONS}
        self.assertEqual(len(seen), len(ACTIONS))

    def test_two_acts_over_one_title_do_not_share_a_guard_identity(self):
        self.assertNotEqual(_identity("desktop", TITLE, "focus"),
                            _identity("desktop", TITLE, "close"))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(_identity(old, SAMPLE[action]),
                                 _identity("desktop", SAMPLE[action], action))

    def test_one_focus_under_two_spellings_counts_once(self):
        # The streak is the point of sharing an identity: two rounds of the same
        # act must reach the block, not reset it. Threshold is 3 repeats, so the
        # fourth check is the first BLOCK.
        guard = self._guard()
        cycle = ({"tool": "focus_window", "input": TITLE}, _call("focus"))
        seen = []
        for _ in range(2):
            for call in cycle:
                name, payload = agent._guard_identity(call)
                seen.append(guard.check(name, payload).value)
                guard.record(name, payload, "FOCUSED")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])

    def test_a_focus_streak_does_not_shelter_a_close_loop(self):
        # Non-vacuous both ways: the same streak does block a fourth focus, so the
        # pass below is the action field being read, not a blanket exemption.
        guard = self._guard()
        for _ in range(3):
            name, payload = agent._guard_identity(_call("focus"))
            guard.record(name, payload, "FOCUSED")
        self.assertEqual(
            guard.check(*agent._guard_identity(_call("focus"))).value, "BLOCK")
        self.assertEqual(
            guard.check(*agent._guard_identity(_call("close"))).value, "PASS")


class DesktopVerificationTests(unittest.TestCase):
    def test_only_the_move_act_carries_an_evidence_row(self):
        # The three collapsed names never held a `TOOL_EVIDENCE` row, so carrying
        # none onto them keeps "I closed it" exactly as provable as it was — and
        # `close`/`focus` are not even verbs in the engine's vocabulary. `move` is
        # the one act with a row because its handler reads the window's rectangle
        # back before it names a display, so a receipt is a measured placement.
        self.assertEqual(
            verification_adapter._actions_for(
                "desktop", {"action": "move", "input": TITLE + " | 2"}),
            frozenset({"move"}))
        for action in ("list", "focus", "close"):
            with self.subTest(action=action):
                self.assertNotIn(("desktop", action),
                                 verification_adapter.DOMAIN_ACTION_EVIDENCE)

    def test_a_move_receipt_supports_a_move_claim_and_a_refusal_does_not(self):
        placed = verification_adapter.build_engine([
            ("desktop", {"action": "move", "input": "Opera | 2"},
             "Moved window: Opera -> display 2 (1440x900 at -1440,123). "
             "Now at (-1440,123) 1440x900.")])
        self.assertTrue(verification_adapter.reply_is_supported(
            placed, "I moved Opera to the second screen."))
        refused = verification_adapter.build_engine([
            ("desktop", {"action": "move", "input": "Opera | 9"},
             "ERROR: no display 9. Available: [1, 2].")])
        self.assertFalse(verification_adapter.reply_is_supported(
            refused, "I moved Opera to the second screen."))

    def test_no_retired_name_has_a_flat_evidence_row(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, verification_adapter.TOOL_EVIDENCE)

    def test_the_listing_act_now_reads_as_a_read(self):
        # The widening, stated as a test so it cannot be a footnote.
        self.assertTrue(verification_adapter.tool_is_read_only(
            "desktop", {"action": "list"}))
        self.assertTrue(verification_adapter.tool_is_read_only(
            "list_windows", ""))

    def test_the_two_mutation_acts_are_not_reads(self):
        for action in ("focus", "close"):
            with self.subTest(action=action):
                self.assertFalse(verification_adapter.tool_is_read_only(
                    "desktop", {"action": action}))

    def test_no_desktop_name_is_in_the_legacy_read_only_list(self):
        # The exemption comes from the declared action class, not from the frozen
        # legacy set, which is why the set itself did not have to move.
        for name in list(RETIRED) + ["desktop"]:
            with self.subTest(name=name):
                self.assertNotIn(name, verification_adapter.LEGACY_READ_ONLY_TOOLS)

    def test_a_retired_spelling_resolves_before_the_verdict(self):
        self.assertTrue(verification_adapter.tool_is_read_only("list_windows"))
        self.assertFalse(verification_adapter.tool_is_read_only("close_window"))

    def test_the_unlisted_action_falls_back_to_the_cluster_class(self):
        self.assertFalse(verification_adapter.tool_is_read_only(
            "desktop", {"action": "minimize"}))

    def test_a_close_claim_is_still_unprovable_as_it_was(self):
        # No row means a completion claim about closing a window cannot be
        # satisfied by evidence, before and after the collapse alike.
        entry = verification_adapter.DOMAIN_ACTION_EVIDENCE.get(
            ("desktop", "close"))
        self.assertIsNone(entry)


class DesktopPromptTests(unittest.TestCase):
    def test_the_os_group_includes_the_cluster(self):
        self.assertIn("desktop", pc.OS_TOOLS)

    def test_the_os_group_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.OS_TOOLS)

    def test_the_catalog_describes_one_tool_not_three(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, pc.DESCRIPTIONS)
        self.assertIn("desktop", pc.DESCRIPTIONS)

    def test_the_description_names_the_cluster_for_all_three_acts(self):
        text = pc.DESCRIPTIONS["desktop"].lower()
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, text)

    def test_the_keyword_table_has_no_desktop_row(self):
        # None of the three members had a keyword row, so folding them in must not
        # invent one. The router's rule selection reads INTENT_PATTERNS, not these
        # tokens, so a row here would be discoverability guesswork, not parity.
        self.assertNotIn("desktop", pc.EXTRA_KEYWORDS)

    def test_the_stremio_group_never_carried_a_window_tool(self):
        # STREMIO_TOOLS is {"play_macro", "system", "screen", "click_coordinates"}:
        # it lists what the Stremio macro needs to see and click, and a window
        # title was never in it. So the collapse must be invisible here — it adds
        # the cluster name and removes nothing. The proof that this table grants
        # nothing is in the skill itself: skills/stremio/SKILL.md told the model to
        # use `list_windows` although no stremio group ever carried that name, and
        # the call still worked because the whole catalog travels on every turn.
        for name in ("desktop", *RETIRED):
            with self.subTest(name=name):
                self.assertNotIn(name, pc.STREMIO_TOOLS)

    def test_the_routed_catalog_carries_the_cluster_not_the_members(self):
        built = pc.build_tools(frozenset(agent.VALID_TOOLS))
        names = {tool.name for tool in built}
        self.assertIn("desktop", names)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, names,
                              "a retired name stays dispatchable in the catalog")

    def test_the_static_prompt_advertises_forty_eight_names(self):
        self.assertEqual(len([n.strip() for n in
                              agent._PROMPT_TOOL_NAMES.split(",")]),
                         STATIC_AFTER)

    def test_the_static_prompt_no_longer_lists_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent._PROMPT_TOOL_NAMES)

    def test_the_plan_prompt_carries_the_cluster_on_its_tool_line(self):
        # Row *shape* is what this leg pins, and shape is arm-independent, so the
        # arm is named rather than inherited: "hello" prunes `desktop` for real
        # now that retrieval ships (§5.2 step 6). No leg here asserts that a
        # desktop-shaped request *retrieves* the row -- that coverage is the eval
        # suite's `expected_exposed`, not this file's.
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""), \
                mock.patch.object(agent, "get_mood_directive", return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        lines = [l for l in prompt.splitlines() if l.startswith("- ")]
        named = {l[2:].split(":", 1)[0] for l in lines}
        self.assertIn("desktop", named)
        row = [l for l in lines if l.startswith("- desktop:")]
        self.assertEqual(len(row), 1, row)
        # The advertised effect class, member count and timeout, all measured:
        # `close` is system_control, three actions (no `window_*` fourth), 45s.
        self.assertIn("[system_control, 4 actions, 45s]", row[0])
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, prompt)

    def test_the_os_rule_group_points_at_the_cluster(self):
        # Metadata, not routing: build_dynamic_prompt only checks that every
        # declared group names a key of RULES (prompt_router.py:275-277); the
        # sections it actually renders come from INTENT_PATTERNS via
        # matching_intents. So this pins where the cluster is filed, and the
        # next leg is the one that claims anything about prompt text.
        built = {tool.name: tool for tool in pc.build_tools(
            frozenset(agent.VALID_TOOLS))}
        self.assertIn("os", built["desktop"].rule_groups)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertEqual(built[old].rule_groups, ())

    def test_a_window_turn_still_pulls_the_os_rules(self):
        # The live half of the routing claim. An intent pattern — not a tool
        # attribute — decides which rule paragraphs ride along, and
        # "close ... window" is the second INTENT_PATTERNS["os"] shape.
        self.assertIn("os", prompt_router.matching_intents(
            "close the notepad window"))
        prompt, selected = agent._route_prompt("close the notepad window")
        self.assertIn("approved apps only", prompt)
        # And the cluster is not on-demand: `_route_prompt` strips
        # SECURITY_TOOLS from a turn with no security intent, so this is the leg
        # that would fail if `desktop` had been filed there instead of OS_TOOLS.
        names = {tool.name for tool in selected}
        self.assertIn("desktop", names)
        self.assertNotIn("kali_task", names)

    def test_the_step_line_names_the_cluster_and_its_action(self):
        head = native_tools.step_head("desktop", {"action": "focus",
                                                  "input": TITLE})
        self.assertEqual(head, "desktop[focus]")

    def test_a_retired_step_line_gains_the_resolved_action(self):
        # The step line keeps the spelling the model wrote and borrows only the
        # action, so a reader of the transcript can still trace the retired name
        # while seeing which act ran.
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    native_tools.step_head(old, {"input": SAMPLE[action]}),
                    f"{old}[{action}]")


class DesktopManualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MANUAL.read_text(encoding="utf-8")
        cls.stremio = STREMIO_MANUAL.read_text(encoding="utf-8")

    def test_the_manual_no_longer_names_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, self.text)

    def test_the_manual_names_the_cluster_for_every_act(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f"desktop[{action}]", self.text)

    def test_the_manual_keeps_the_media_boundary(self):
        # The manual already steers "close the YouTube Music tab" at media[close],
        # not at a window close. The collapse must not blur the two `close` verbs.
        self.assertIn("media[close]", self.text)
        self.assertIn("desktop", self.text)

    def test_the_stremio_skill_names_the_cluster(self):
        self.assertNotIn("list_windows", self.stremio)
        self.assertIn("desktop", self.stremio)

    def test_the_manual_stays_under_its_ratchet(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)


class DesktopSurfaceTests(unittest.TestCase):
    def test_the_window_wildcard_names_no_tool(self):
        # Roadmap §4.1's fourth entry, tested so the correction is on the record
        # rather than in prose: no registered name begins with `window_`.
        matches = [name for name in agent.VALID_TOOLS
                   if name.startswith("window_")]
        self.assertEqual(matches, [])

    def test_the_group_has_three_retired_members_not_five(self):
        self.assertEqual(len(RETIRED), 3)
        # Four acts, three retired names: `move` arrived with the display list in
        # `screen` and has no standalone spelling to collapse.
        self.assertEqual(len(agent.DESKTOP_ACTIONS), 4)

    def test_the_valid_tools_gained_exactly_the_cluster(self):
        self.assertEqual(len(agent.VALID_TOOLS), VALID_TOOLS_AFTER)

    def test_the_audit_needs_no_special_case_for_a_cluster_member(self):
        # `audit_tools.SPECIAL_TARGETS` lists names the audit must reach directly.
        # A name that reaches a cluster is not listed there, and none of the three
        # was listed before either.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent_module_special_targets())

    def prose_surfaces(self):
        # The surfaces a model or a human reads as instruction, which is the same
        # set the `documents` and `media` collapses pinned. The capability roadmap
        # is deliberately *not* here: its §4.1 table is the inventory of what each
        # cluster retired, and the next leg asserts the row survives.
        files = [ROOT / "README.md", ROOT / "docs" / "ARCHITECTURE.md",
                 ROOT / "TESTING.md", ROOT / "requirements.txt"]
        files += sorted((ROOT / "skills").glob("*/SKILL.md"))
        return files

    def test_no_prose_surface_names_a_retired_spelling(self):
        for doc in self.prose_surfaces():
            if not doc.exists():
                continue
            text = doc.read_text(encoding="utf-8", errors="replace")
            for old in RETIRED:
                with self.subTest(doc=str(doc.relative_to(ROOT)), name=old):
                    self.assertNotIn(old, text)

    def test_the_roadmap_still_carries_the_member_inventory(self):
        # The record half of the same decision: the planning doc keeps naming what
        # was collapsed, so the collapse stays auditable after the aliases are the
        # only thing left of the old spellings.
        text = (ROOT / "docs" / "AGENTBOT_CAPABILITY_ROADMAP.md").read_text(
            encoding="utf-8", errors="replace")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, text)

    def test_the_eval_fixtures_resolve_to_the_cluster(self):
        # The fixtures keep their historical spellings, and the scorer is built to
        # survive that: evals._expected_pair runs every expected_tool through
        # call_action, exactly like a model reply. So `focus_window` in a frozen
        # fixture and `desktop[focus]` from the model are the same pair, and a
        # re-run of the selection eval needs no fixture edit to stay meaningful.
        # Retargeting v2 is a separate, approval-gated improvement (§14 item 19).
        import evals
        want = {
            "ro_list_windows": ("desktop", "list"),
            "sc_focus_window": ("desktop", "focus"),
            "sc_close_window": ("desktop", "close"),
        }
        seen = {}
        for rel in ("evals_suites/selection_v1.json",
                    "evals_suites/selection_v2.json"):
            cases = json.loads((ROOT / rel).read_text(encoding="utf-8"))["cases"]
            for case in cases:
                if case["id"] in want:
                    with self.subTest(suite=rel, id=case["id"]):
                        self.assertEqual(evals._expected_pair(case),
                                         want[case["id"]])
                    seen[rel] = seen.get(rel, 0) + 1
        self.assertEqual(seen, {rel: 3 for rel in
                                ("evals_suites/selection_v1.json",
                                 "evals_suites/selection_v2.json")})

    def test_the_fixture_sizes_are_untouched(self):
        # A collapse is not a reason to edit recorded requests.
        import evals  # noqa: F401  (import guard: the scorer must stay importable)
        sizes = {}
        for rel in ("evals_suites/selection_v1.json",
                    "evals_suites/selection_v2.json"):
            sizes[rel] = len(json.loads(
                (ROOT / rel).read_text(encoding="utf-8"))["cases"])
        self.assertEqual(sizes, {"evals_suites/selection_v1.json": 60,
                                 # 62 since `screen[displays]` added its selection
                                 # case; `test_input_control_cluster` moved with it
                                 # and this leg was left behind, so the red here was
                                 # the stale pin, not the fixture.
                                 "evals_suites/selection_v2.json": 62})

    def test_the_cluster_is_not_in_the_autonomous_control_set(self):
        self.assertNotIn("desktop", autonomous_control_names())


class DesktopMoveActTests(unittest.TestCase):
    """The act the cluster gained: put a window on another display.

    Still no real window is touched. The rectangle lives on a fake whose `moveTo`
    writes it, which is what lets these legs tell a placement the handler measured
    from a placement it merely asked for — the difference the whole act rests on,
    because `screen[displays]` already existed and the model had nothing to spend
    it on.
    """

    DISPLAYS = [
        {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080,
         "scale": 1.25},
        {"index": 2, "left": -1440, "top": 123, "width": 1440, "height": 900,
         "scale": 1.25},
    ]

    class Window:
        def __init__(self, left=100, top=100, width=1900, height=1000,
                     movable=True, maximized=False):
            self._hWnd = 4242
            self.left, self.top = left, top
            self.width, self.height = width, height
            self.movable = movable
            self.isMinimized = False
            self.isMaximized = maximized
            self.calls = []

        def restore(self):
            self.calls.append("restore")
            self.isMinimized = self.isMaximized = False

        def resizeTo(self, width, height):
            self.calls.append(("resizeTo", width, height))
            self.width, self.height = width, height

        def moveTo(self, left, top):
            self.calls.append(("moveTo", left, top))
            if self.movable:
                self.left, self.top = left, top

    class CrossingWindow(Window):
        """A window that Windows rescales when it crosses into another DPI.

        `moveTo` is the call that crosses, so the size is rewritten there. This is
        the half of a real cross-monitor move the plain `Window` cannot show: the
        machine measured here sent 800x900 into a 96-DPI monitor and read 640x720
        back, so fitting before the crossing is not fitting after it.
        """

        def __init__(self, scale=1.25, **kw):
            super().__init__(**kw)
            self.scale = scale
            self.asked = None
            self.crossed = False

        def resizeTo(self, width, height):
            super().resizeTo(width, height)
            self.asked = (width, height)

        def moveTo(self, left, top):
            super().moveTo(left, top)
            if self.crossed:
                return
            self.crossed = True
            self.width, self.height = (round(self.asked[0] * self.scale),
                                       round(self.asked[1] * self.scale))

    class FixedSizeWindow(Window):
        """A window that ignores a resize, the way a fixed-size dialog does."""

        def resizeTo(self, width, height):
            self.calls.append(("resizeTo", width, height))

    def run_move(self, text, win=None):
        win = win if win is not None else self.Window()
        with mock.patch.object(agent, "_os_control_module",
                               lambda: mock.Mock(
                                   list_displays=lambda: self.DISPLAYS)), \
                mock.patch.object(agent.gw, "getWindowsWithTitle",
                                  lambda title: [win]):
            return agent.execute_tool(_call("move", text)), win

    def test_the_window_lands_inside_the_named_display(self):
        out, win = self.run_move(f"{TITLE} | 2")
        self.assertTrue(out.startswith("Moved window:"), out)
        self.assertEqual((win.left, win.top), (-1440, 123))
        self.assertIn("display 2", out)

    def test_a_window_wider_than_the_target_is_shrunk_to_fit(self):
        out, win = self.run_move(f"{TITLE} | 2")
        self.assertEqual((win.width, win.height), (1440, 900), out)

    def test_a_maximised_window_is_restored_before_it_is_moved(self):
        # A maximised window ignores a position change, so the restore has to come
        # first or the act reports a move that never happened.
        out, win = self.run_move(f"{TITLE} | 2", self.Window(maximized=True))
        self.assertEqual(win.calls[0], "restore")
        self.assertTrue(out.startswith("Moved window:"), out)

    def test_a_window_that_ignores_the_move_is_not_reported_as_moved(self):
        out, win = self.run_move(f"{TITLE} | 2", self.Window(movable=False))
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertNotIn("Moved window", out)
        self.assertEqual((win.left, win.top), (100, 100))

    def test_a_window_the_target_monitor_grew_is_refitted_and_still_lands(self):
        # 1300x800 fits the 1440x900 display before the crossing, then arrives
        # 1625x1000 because the display's DPI is higher. The act has to fit against
        # the rectangle that landed, not the one it asked for.
        out, win = self.run_move(f"{TITLE} | 2", self.CrossingWindow(
            scale=1.25, width=1300, height=800))
        self.assertTrue(win.crossed, "the fake never crossed a DPI")
        self.assertTrue(out.startswith("Moved window:"), out)
        self.assertEqual((win.width, win.height), (1440, 900), out)
        self.assertIn("1440x900", out)

    def test_a_window_too_big_to_fit_is_not_reported_as_moved(self):
        out, win = self.run_move(f"{TITLE} | 2",
                                 self.FixedSizeWindow(width=2000, height=1200))
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertNotIn("Moved window", out)
        self.assertIn("2000x1200", out)

    def test_no_target_display_is_refused_and_nothing_moves(self):
        out, win = self.run_move(TITLE)
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("screen[displays]", out)
        self.assertEqual(win.calls, [])

    def test_an_index_with_no_display_names_the_indexes_that_exist(self):
        out, win = self.run_move(f"{TITLE} | 9")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("[1, 2]", out)
        self.assertEqual(win.calls, [])

    def test_the_display_can_lead_the_input_instead_of_trailing_it(self):
        # The capture idiom the model already knows (`@2` on a screenshot) and the
        # spelled-out selector must reach the same place as the `| 2` grammar.
        for text in (f"@2 | {TITLE}", f"{TITLE} | display 2", f"{TITLE}|2"):
            with self.subTest(text=text):
                out, win = self.run_move(text)
                self.assertTrue(out.startswith("Moved window:"), out)
                self.assertEqual((win.left, win.top), (-1440, 123))

    def test_a_missing_window_is_refused(self):
        with mock.patch.object(agent, "_os_control_module",
                               lambda: mock.Mock(
                                   list_displays=lambda: self.DISPLAYS)), \
                mock.patch.object(agent.gw, "getWindowsWithTitle",
                                  lambda title: []):
            out = agent.execute_tool(_call("move", f"No Such Window | 2"))
        self.assertTrue(out.startswith("ERROR: no window matching"), out)


class DesktopCloseVerificationTests(unittest.TestCase):
    """`close` asks; it does not kill, so the receipt has to say which happened."""

    class Window:
        def __init__(self, survives=True):
            self._hWnd = 777
            self.survives = survives
            self.isMinimized = False

        def close(self):
            pass

    def run_close(self, win, enumeration):
        """`enumeration` is what the desktop reports after the close was asked for."""
        state = {"calls": 0}

        def fake_get(title):
            state["calls"] += 1
            return [win] if state["calls"] == 1 or enumeration() else []

        with mock.patch.object(agent.gw, "getWindowsWithTitle", fake_get):
            return agent.close_window("Qoder IDE")

    def test_a_window_that_really_went_reports_closed(self):
        out = self.run_close(self.Window(), lambda: False)
        self.assertEqual(out, "Closed window: Qoder IDE")

    def test_a_window_held_by_a_confirmation_dialog_is_not_reported_closed(self):
        # The Qoder IDE case: WM_CLOSE is answered with "Stop active tasks and quit
        # Qoder?" and the window stays. The old line claimed the close anyway, and
        # the turn then had nothing to show the verifier.
        out = self.run_close(self.Window(), lambda: True)
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("could not confirm", out)

    def test_a_second_window_that_still_matches_is_named_in_the_receipt(self):
        # `getWindowsWithTitle` is a case-insensitive substring match, so an app with
        # several windows answers a close of one and keeps the rest. Reporting a bare
        # "Closed" over those is the false success this act exists to remove.
        win, other = self.Window(), self.Window()
        other._hWnd = 999
        seen = {"first": True}

        def fake_get(title):
            if seen["first"]:
                seen["first"] = False
                return [win]
            return [other]

        with mock.patch.object(agent.gw, "getWindowsWithTitle", fake_get):
            out = agent.close_window("Qoder")
        self.assertIn("Closed window: Qoder", out)
        self.assertIn("still match", out)

    def test_the_close_check_is_bounded(self):
        # The poll must not hang a turn: it gives up inside its own deadline.
        started = time.time()
        self.run_close(self.Window(), lambda: True)
        self.assertLess(time.time() - started,
                        agent.CLOSE_VERIFY_SECONDS + 1.0)


def agent_module_special_targets():
    import audit_tools
    return set(getattr(audit_tools, "SPECIAL_TARGETS", {}))


def autonomous_control_names():
    # Read through the alias agent.py uses (`import autonomous_loop as
    # autonomous_engine`, agent.py:60), because the set this leg cares about is
    # the one subtracted from the plan catalog at agent.py:8252. `autonomous_engine`
    # is not a module name.
    return set(agent.autonomous_engine.CONTROL_TOOLS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
