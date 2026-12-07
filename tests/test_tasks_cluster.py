"""The `tasks` domain tool (roadmap Phase 1 step 6, spec §4 / §8 step 6).

Ten names that all spell "work the user has to remember doing" — `add_task`,
`complete_task`, `focus_task`, `activate_task`, `list_tasks`, `todo`,
`set_reminder`, `set_reminder_at`, `schedule_task`, `list_reminders` — become one
declaration whose `action` decides what happens. Four properties get the most
attention here, and each is a place this cluster differs from the three that
landed before it:

* Five of the ten were registered `ToolSpec`s and five were bare `elif` branches,
  so the cluster is the first to be built out of both halves of the dispatcher.
  The legs below pin that the five branches leave `execute_tool` with their names
  and that each one's parsing moved verbatim.
* `focus_task` and `activate_task` are ledger tools, not window tools. The
  roadmap left that open (§4.1 / §14 item 2) because the names read like window
  management; `task_ledger.focus_task` only commits a focused id and
  `activate_task` only moves a status, so neither belongs in `desktop`, and the
  leg below pins that reading.
* `list_reminders` is group-chat safe while `list_tasks` is not, even though both
  only observe. `reminders` was already in the allowlist and `list_tasks` never
  was, so the cluster is admitted with a per-action restriction that keeps the
  asymmetry exactly as the user configured it.
* `list_reminders` had no registry entry and is not in the legacy read-only list,
  so it was never classed as an observation at all. Declaring `reminders` by what
  it does makes it evidence a read, which is the one place this collapse is not
  behaviour-preserving; it is pinned as deliberate.

Run: python -m unittest tests.test_tasks_cluster -v
"""
import json
import inspect
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import audit_tools
import native_tools
import prompt_catalog as pc
import prompt_router as pr
import task_ledger
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, batch_execution_mode,
    effective_effect_class, effective_is_polling,
)

# The two actions that only report what is stored.
READ_ACTIONS = ("list", "reminders")
# The eight that change the ledger, the todo file, or the scheduler store.
WRITE_ACTIONS = ("add", "activate", "complete", "focus", "remind", "remind_at",
                 "schedule", "todo")
# The one member the group allowlist carried before the collapse. It takes no
# argument, which is why the action table needs the `system` shape.
GROUP_ACTIONS = ("reminders",)
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS

# Every retired name, and the action it must resolve to.
RETIRED = {
    "add_task": "add",
    "complete_task": "complete",
    "focus_task": "focus",
    "activate_task": "activate",
    "list_tasks": "list",
    "todo": "todo",
    "set_reminder": "remind",
    "set_reminder_at": "remind_at",
    "schedule_task": "schedule",
    "list_reminders": "reminders",
}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "add": "add_task",
    "complete": "complete_task",
    "focus": "focus_task",
    "activate": "activate_task",
    "list": "list_tasks",
    "remind": "set_reminder",
    "remind_at": "set_reminder_at",
    "reminders": "list_reminders",
    "schedule": "schedule_task",
    "todo": "todo",
}

# The five members that were `elif` branches rather than registered specs.
WAS_BRANCH = ("todo", "set_reminder", "set_reminder_at", "schedule_task",
              "list_reminders")
# The five that were registered specs.
WAS_REGISTERED = ("add_task", "complete_task", "focus_task", "activate_task",
                  "list_tasks")

# The members whose own validation lives in the handler, so the cluster guard
# only has to stop an empty call from reaching it.
EMPTY_OK_ACTIONS = ("list", "reminders")

# One representative input per action, in the format its handler parses.
SAMPLE = {
    "add": "buy milk",
    "complete": "buy milk",
    "focus": "buy milk",
    "activate": "buy milk",
    "list": "",
    "remind": "30m|buy milk",
    "remind_at": "18:00|buy milk",
    "reminders": "",
    "schedule": "every day at 8am|check disk",
    "todo": "add: buy milk",
}


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "tasks", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("tasks")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _words(text):
    return max(1, len(str(text).split()))


def _control_arms(source, pattern):
    """Every dispatcher arm a positive control may name (§14 item 78, ruled 2026-12-07).

    A collapse reaches a tool name by giving it an `ALIASES` row and deleting its
    arm, so a name with no alias row is one no planned collapse can retire. The
    result is sorted for determinism; an empty result means either the needle's
    idiom left the dispatcher or every remaining arm is collapsible, and a
    hardcoded name would have hidden both by going quietly stale.
    """
    return sorted(name for name in set(re.findall(pattern, source))
                  if name in agent.VALID_TOOLS and name not in tool_registry.ALIASES)


class TasksRegistrationTests(unittest.TestCase):
    def test_tasks_is_one_declaration_with_ten_actions(self):
        spec = _spec()
        self.assertIsNotNone(spec, "the tasks cluster is not registered")
        enum = spec.input_schema["properties"]["action"]["enum"]
        self.assertEqual(sorted(enum), sorted(ALL_ACTIONS))

    def test_declared_class_is_the_worst_action_it_can_perform(self):
        spec = _spec()
        # Nothing in this cluster seizes the machine: a task is a row in a JSON
        # file and a reminder is a row in the scheduler store. The worst act an
        # action can perform is a write, so the cluster declares a write.
        self.assertEqual(spec.effect_class, "write")
        self.assertEqual(
            spec.effect_class,
            max(spec.action_effects.values(),
                key=lambda effect: tool_registry.SEVERITY[effect]))

    def test_effect_is_resolved_per_action(self):
        spec = _spec()
        for action in READ_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, _call(action)), "read_only")
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, _call(action)), "write")

    def test_the_timeout_is_the_slowest_member_it_replaces(self):
        # `add_task`, `complete_task`, `focus_task` and `activate_task` were
        # registered at 10 seconds and `list_tasks` at 5. Every member is a local
        # file read or write, so the cluster declares its slowest predecessor.
        self.assertEqual(_spec().timeout, 10)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: a payload whose action the map does not know cannot be
        # treated as the listing read.
        self.assertEqual(
            effective_effect_class(_spec(), _call("delete_all", "")), "write")

    def test_no_task_action_polls(self):
        # Polling short-circuits the loop guard, and no task action is a sensor
        # read: a repeated listing is the model stalling, not waiting.
        spec = _spec()
        self.assertFalse(spec.is_polling)
        self.assertEqual(spec.polling_actions, frozenset())
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(spec, _call(action)))

    def test_the_cluster_is_an_object_input_tool(self):
        # Without this the object envelope is flattened to a string by
        # `native_tools.actions_from_tool_calls` and the action is lost.
        self.assertIn("tasks", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("tasks", agent.VALID_TOOLS)

    def test_no_task_member_is_advertised_alongside_the_cluster(self):
        available = set(agent._available_tool_names())
        self.assertIn("tasks", available)
        for old in RETIRED:
            self.assertNotIn(old, available, old)
            self.assertIn(old, agent.VALID_TOOLS, old)

    def test_the_collapse_leaves_one_registry_entry_for_ten_names(self):
        # The registry trades five declarations for one; the other five never had
        # a declaration to lose.
        declared = set(agent.TOOL_REGISTRY.names)
        self.assertIn("tasks", declared)
        for old in RETIRED:
            self.assertNotIn(old, declared, old)

    def test_a_retired_name_is_not_still_advertised_by_the_native_catalog(self):
        heads = [spec["function"]["name"] for spec in native_tools.build_specs(
            agent._available_tool_names(), registry=agent.TOOL_REGISTRY)]
        self.assertIn("tasks", heads)
        for old in RETIRED:
            self.assertNotIn(old, heads, old)

    def test_the_ledger_title_limit_survives_as_a_rejection(self):
        # `add_task` advertised maxLength 200 from `task_ledger.MAX_TITLE_LENGTH`.
        # An object schema cannot bound one action's string, so the guarantee
        # moves to the ledger the handler calls, which must still refuse.
        with mock.patch.object(agent, "_current_task_ledger") as ledger:
            ledger.return_value.add_task.side_effect = ValueError(
                f"Task title must be between 1 and "
                f"{task_ledger.MAX_TITLE_LENGTH} characters")
            result = agent._execute_tool_impl(_call("add", "x" * 201))
        self.assertEqual(task_ledger.MAX_TITLE_LENGTH, 200)
        self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_focus_and_activate_are_ledger_tools_not_window_tools(self):
        # spec §3's grouping question, settled by reading the handlers:
        # `focus_task` commits a focused id and `activate_task` moves a status, and
        # neither reaches a window. That is why they collapse into `tasks`, not
        # `desktop`.
        source = inspect.getsource(task_ledger.TaskLedger.focus_task)
        self.assertIn("_commit", source)
        self.assertNotIn("SetForeground", source)
        self.assertNotIn("win32", source)
        activate = inspect.getsource(task_ledger.TaskLedger.activate_task)
        self.assertIn("planned", activate)
        self.assertNotIn("SetForeground", activate)
        # Neither reaches the window-manager module the `desktop` cluster uses.
        for func in (agent.focus_task, agent.activate_task):
            with self.subTest(func=func.__name__):
                self.assertNotIn("os_control", inspect.getsource(func))


class TasksAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "tasks", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_the_alias_table_gains_only_domain_rows(self):
        # The `memory` collapse retired `remember_fact`, the last row that named
        # a tool instead of a cluster.
        bare = {name for name, target in tool_registry.ALIASES.items()
                if isinstance(target, str)}
        self.assertEqual(bare, set())
        # 42 through the `web` cluster, plus the ten `tasks` names, the five
        # new `memory` names, the three `gmail` names, the seven `telegram`
        # names, the seven `media` names, the five `documents` names, the three
        # `desktop` names, the seven `input_control` names, the four `images`
        # names and the four `security_lab` names.
        # The list above stops at `security_lab`; the `info` collapse then
        # added five rows (spec §9.21) and the `skills` collapse ten more
        # (spec §9.22), which is what the live total reads.
        self.assertEqual(len(tool_registry.ALIASES), 112)

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "add_task",
                               side_effect=lambda t: seen.append(t) or "ADDED"):
            cluster = agent._execute_tool_impl(_call("add", "buy milk"))
            legacy = agent._execute_tool_impl(
                {"tool": "add_task", "input": "buy milk"})
        self.assertEqual(cluster, "ADDED")
        self.assertEqual(legacy, "ADDED")
        self.assertEqual(seen, ["buy milk", "buy milk"])

    def test_each_retired_name_reaches_its_own_handler(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *_a, **_k: f"ran:{action}"):
                    result = agent._execute_tool_impl(
                        {"tool": old, "input": SAMPLE[action]})
                self.assertEqual(result, f"ran:{action}")

    def test_the_input_text_reaches_the_handler_unchanged(self):
        for action in ALL_ACTIONS:
            if action == "reminders":
                continue
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg: f"got:{arg}") as run:
                    result = agent._execute_tool_impl(_call(action, "a|b c"))
                run.assert_called_once_with("a|b c")
                self.assertEqual(result, "got:a|b c")

    def test_the_no_argument_member_is_called_with_nothing(self):
        # `list_reminders()` takes no parameter. Passing it the envelope text
        # would raise TypeError inside the turn, which is why the action table
        # carries the `system` shape's `takes_text` field.
        with mock.patch.object(agent, "list_reminders",
                              side_effect=lambda: "REMINDERS") as run:
            result = agent._execute_tool_impl(_call("reminders"))
        run.assert_called_once_with()
        self.assertEqual(result, "REMINDERS")

    def test_the_no_argument_member_ignores_text_it_is_given(self):
        with mock.patch.object(agent, "list_reminders",
                              side_effect=lambda: "REMINDERS") as run:
            result = agent._execute_tool_impl(_call("reminders", "extra"))
        run.assert_called_once_with()
        self.assertEqual(result, "REMINDERS")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(agent, "add_task",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("delete_all", "all"))
        # The registry's enum is the first gate, so the cluster's own guard is
        # not what answers here. Both refuse without dispatching a handler.
        self.assertIn("ERROR", result)
        self.assertIn("tasks", result)

    def test_the_cluster_keeps_its_own_unknown_action_guard(self):
        # A caller that bypasses schema validation (a macro, a direct import)
        # still must not reach a handler.
        result = agent.tasks_tool({"action": "delete_all", "input": "all"})
        self.assertIn("unknown tasks action", result)

    def test_an_empty_input_is_refused_for_every_mutating_action(self):
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action, "   "))
                self.assertIn("ERROR", result)
                self.assertIn(action, result)

    def test_an_empty_input_is_accepted_for_the_listing_actions(self):
        for action in EMPTY_OK_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *_a, **_k: "LISTED"):
                    result = agent._execute_tool_impl(_call(action, ""))
                self.assertEqual(result, "LISTED")

    def test_a_legacy_name_cannot_borrow_a_worse_action(self):
        # The alias supplies the action, so a payload that also carries an action
        # key must not turn a read into a write.
        with mock.patch.object(agent, "add_task",
                               side_effect=AssertionError("must not run")):
            with mock.patch.object(agent, "list_tasks",
                                   side_effect=lambda *_a, **_k: "LISTED"):
                result = agent._execute_tool_impl(
                    {"tool": "list_tasks", "input": "", "action": "add"})
        # The alias supplies `list`, so the write handler must never be reached.
        self.assertEqual(result, "LISTED")

    def test_the_todo_sub_language_reaches_the_handler_whole(self):
        # `todo` carries its verbs inside one string. The cluster must not try to
        # read them, or a `done:` call loses its index.
        for text in ("add: buy milk", "list", "done: 0", "remove: 0", "clear"):
            with self.subTest(text=text):
                with mock.patch.object(agent, "todo",
                                       side_effect=lambda arg: f"got:{arg}"):
                    result = agent._execute_tool_impl(_call("todo", text))
                self.assertEqual(result, f"got:{text}")

    def test_the_schedule_sub_language_reaches_the_handler_whole(self):
        for text in ("every day at 8am|check disk", "list", "remove|0",
                     "*/15 * * * *|check disk"):
            with self.subTest(text=text):
                with mock.patch.object(agent, "schedule_task",
                                       side_effect=lambda arg: f"got:{arg}"):
                    result = agent._execute_tool_impl(_call("schedule", text))
                self.assertEqual(result, f"got:{text}")

    def test_the_reminder_separator_reaches_both_handlers(self):
        for action, text in (("remind", "30m|buy milk"),
                             ("remind_at", "18:00|buy milk")):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg: f"got:{arg}"):
                    result = agent._execute_tool_impl(_call(action, text))
                self.assertEqual(result, f"got:{text}")

    def test_the_five_branches_are_no_longer_in_the_dispatcher(self):
        # These legs read `agent.execute_tool`, a ten-line wrapper with no
        # branches at all, so they passed whatever the dispatcher did. The
        # dispatcher is `_execute_tool_impl`. The positive control is derived by
        # the carrier rule of §14 item 78 rather than hardcoded, so the same
        # needle matches a branch the dispatcher really still owns.
        source = inspect.getsource(agent._execute_tool_impl)
        arms = _control_arms(source, r"tool == '(\w+)'")
        self.assertTrue(arms, "no non-collapsible `tool == '…'` arm left to "
                              "control against, so the needles prove nothing")
        self.assertIn("tool == '%s'" % arms[0], source)
        for old in WAS_BRANCH:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)

    def test_every_replaced_branch_is_gone_from_the_dispatcher(self):
        # A branch left behind is a second path around the cluster's guard, and
        # it keeps the retired name in the prompt census by accident. The call
        # form is the leftover shape here, so the control needle has to name an
        # arm the dispatcher really still owns. It was hardcoded and repointed
        # three times: `edit_docx_safe(inp)` until the `documents` collapse took
        # that arm out, then `click_coordinates(inp)` until the `input_control`
        # collapse did the same, then `watch_folder(inp)` until the `skills`
        # collapse retired it with its other nine members. §14 item 78 was ruled
        # on 2026-12-07 to forbid exactly that: no suite may name a collapsible
        # arm as its control, so the arm is derived from `ALIASES` on every run.
        source = inspect.getsource(agent._execute_tool_impl)
        arms = _control_arms(source, r"\b(\w+)\(inp\)")
        self.assertTrue(arms, "no non-collapsible `name(inp)` call site left to "
                              "control against, so the needles prove nothing")
        self.assertIn("%s(inp)" % arms[0], source)
        self.assertNotIn("list_reminders()", source)
        self.assertNotIn("set_reminder_at(inp)", source)
        self.assertNotIn("todo(inp)", source)


class TasksBatchTests(unittest.TestCase):
    """spec §5.4: a retired name batches by its action, not by the cluster."""

    def setUp(self):
        self.spec = _spec()

    def test_two_read_actions_in_one_cluster_batch_in_parallel(self):
        mode, rejection = batch_execution_mode(
            [_call("list"), _call("reminders")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)

    def test_each_write_action_refuses_parallel_batching(self):
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                mode, _rejection = batch_execution_mode(
                    [_call("list"), _call(action)], agent.TOOL_REGISTRY)
                self.assertNotEqual(mode, BATCH_PARALLEL)

    def test_a_retired_name_keeps_its_action_over_a_sibling_key(self):
        # A stored prompt spelled `list_tasks` and the loop added an action key.
        # The alias wins, so the call stays the listing read it actually is.
        mode, rejection = batch_execution_mode(
            [{"tool": "list_tasks", "input": "", "action": "add"},
             _call("reminders")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)

    def test_a_retired_write_name_ignores_a_read_sibling(self):
        # The mirror, and the unsafe direction: were the sibling key trusted, a
        # real ledger write would ride along in a parallel batch.
        mode, _rejection = batch_execution_mode(
            [_call("list"),
             {"tool": "add_task", "input": "buy milk", "action": "list"}],
            agent.TOOL_REGISTRY)
        self.assertNotEqual(mode, BATCH_PARALLEL)

    def test_a_retired_write_name_never_batches_as_a_read(self):
        for old in ("add_task", "complete_task", "focus_task",
                    "activate_task", "todo", "set_reminder",
                    "set_reminder_at", "schedule_task"):
            with self.subTest(name=old):
                mode, _rejection = batch_execution_mode(
                    [_call("list"), {"tool": old,
                                     "input": SAMPLE[RETIRED[old]]}],
                    agent.TOOL_REGISTRY)
                self.assertNotEqual(mode, BATCH_PARALLEL)

    def test_the_five_branch_names_can_now_be_batched(self):
        # A branch name had no spec, so `batch_execution_mode` failed it closed as
        # unknown. The collapse is where the five gain a schema and a verdict.
        for old in WAS_BRANCH:
            with self.subTest(name=old):
                mode, rejection = batch_execution_mode(
                    [{"tool": old, "input": SAMPLE[RETIRED[old]]}],
                    agent.TOOL_REGISTRY)
                self.assertIsNotNone(mode, rejection)

    def test_a_batch_of_the_two_reads_still_needs_no_rejection(self):
        mode, rejection = batch_execution_mode(
            ["list_tasks", "list_reminders"], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)

    def test_the_two_registered_reads_that_batched_before_still_batch(self):
        mode, rejection = batch_execution_mode(
            [{"tool": "list_tasks", "input": ""},
             {"tool": "list_tasks", "input": ""}], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)


class TasksGroupModeTests(unittest.TestCase):
    """A cluster is one allowlist entry, so the action has to be gated too.

    `list_reminders` was group safe and `list_tasks` was not, though both only
    observe: that asymmetry is what the user's allowlist says, so the cluster is
    admitted with a restriction naming exactly one action. Adding `tasks` to the
    set without a restriction would hand a group turn `todo(clear)` and
    `schedule_task(remove)`; leaving it out would take the reminder listing away
    from every group turn.
    """

    def test_the_cluster_is_in_the_group_allowlist_and_the_retired_names_are_not(self):
        self.assertIn("tasks", agent.SAFE_GROUP_TOOLS)
        for old in RETIRED:
            self.assertNotIn(old, agent.SAFE_GROUP_TOOLS, old)

    def test_the_group_permission_is_declared_per_action(self):
        # `images` joined when its own collapse narrowed the set to `generate`,
        # and `info` joined when its collapse kept only the three reads.
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS),
                         {"web", "tasks", "memory", "images", "info"})
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS["tasks"]),
                         set(GROUP_ACTIONS))

    def test_reminders_still_runs_in_a_group_turn(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "list_reminders",
                                  return_value="REMINDERS"):
            result = agent._execute_tool_impl(_call("reminders"))
        self.assertEqual(result, "REMINDERS")

    def test_a_retired_group_safe_name_still_runs_in_a_group(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "list_reminders",
                                  return_value="REMINDERS"):
            result = agent._execute_tool_impl(
                {"tool": "list_reminders", "input": ""})
        self.assertEqual(result, "REMINDERS")

    def test_each_write_action_is_refused_in_a_group(self):
        for action in set(ALL_ACTIONS) - set(GROUP_ACTIONS):
            with self.subTest(action=action):
                with mock.patch.object(agent, "GROUP_MODE", True), \
                        mock.patch.object(
                            agent, HANDLERS[action],
                            side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action))
                self.assertIn("disabled in group chats", result)

    def test_the_listing_read_is_refused_in_a_group_as_it_was_before(self):
        # `list_tasks` was never allowlisted, so the cluster inherits that. It is
        # a read, and the restriction is still correct: the user's list of tasks
        # is not something a group turn gets to read out.
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "list_tasks",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("list"))
        self.assertIn("disabled in group chats", result)

    def test_a_retired_write_name_is_refused_with_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "todo",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl({"tool": "todo", "input": "clear"})
        self.assertIn("disabled in group chats", result)
        self.assertIn("tasks", result)

    def test_an_unlisted_action_is_refused_in_a_group(self):
        # Fail closed: an action the restriction does not name is not a
        # permission it forgot to mention.
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "list_tasks",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("list"))
        self.assertIn("disabled in group chats", result)

    def test_the_refusal_spells_the_allowed_actions(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = agent._execute_tool_impl(_call("add"))
        self.assertIn("tasks[add]", result)
        self.assertIn("tasks[reminders]", result)
        self.assertNotIn(", tasks,", result)

    def test_the_group_prompt_lists_the_allowed_spellings(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn("tasks[reminders]", prompt)
        for old in RETIRED:
            self.assertNotIn(old, prompt, old)

    def test_both_group_gates_share_one_rule(self):
        execute = inspect.getsource(agent._execute_tool_impl)
        authorize = inspect.getsource(agent._run_autonomous_goal)
        self.assertIn("_group_call_allowed(raw_tool, action)", execute)
        self.assertIn("_group_call_allowed(tool, args)", authorize)

    def test_the_shared_rule_refuses_every_action_the_group_does_not_name(self):
        self.assertTrue(agent._group_call_allowed(
            "tasks", {"action": "reminders", "input": ""}))
        for action in set(ALL_ACTIONS) - set(GROUP_ACTIONS):
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed("tasks", {"action": action,
                                                        "input": "x"}))

    def test_the_shared_rule_reads_a_retired_spelling_by_its_action(self):
        # The rule takes the name the model wrote, not the canonical one, so the
        # action carried in ALIASES is what decides.
        self.assertTrue(agent._group_call_allowed(
            "list_reminders", {"input": ""}))
        self.assertFalse(agent._group_call_allowed(
            "list_tasks", {"input": ""}))
        self.assertFalse(agent._group_call_allowed(
            "todo", {"input": "clear"}))
        self.assertIn("tasks[add]", agent._group_refusal(
            "add_task", {"input": "buy milk"}))

    def _grant(self, raw):
        """One `request_tool` grant in a group turn, with the route isolated."""
        agent._clear_turn_route()
        agent._ROUTED.allowed = set()
        agent._ROUTED.prompt = ""
        try:
            with mock.patch.object(agent, "GROUP_MODE", True):
                ok, detail = agent._grant_requested_tool(raw)
            return ok, detail, set(agent._ROUTED.allowed), agent._ROUTED.prompt
        finally:
            agent._clear_turn_route()

    def test_a_group_grant_refuses_a_retired_write_name(self):
        for raw in ("add_task", "complete_task", "todo", "set_reminder",
                    "set_reminder_at", "schedule_task", "list_tasks"):
            with self.subTest(raw=raw):
                ok, detail, allowed, prompt = self._grant(raw)
                self.assertFalse(ok, detail)
                self.assertEqual(allowed, set(), raw)
                self.assertNotIn("- tasks:", prompt)
                self.assertIn("tasks[reminders]", detail)

    def test_a_group_grant_keeps_what_the_retired_name_could_get(self):
        ok, detail, allowed, prompt = self._grant("list_reminders")
        self.assertTrue(ok, detail)
        self.assertEqual(allowed, {"tasks"})
        self.assertIn("- tasks:", prompt)

    def test_a_bare_cluster_grant_in_a_group_is_refused(self):
        # The name carries no action, and the restricted cluster's permissions are
        # per action. Granting the whole cluster would advertise ten acts in the
        # autonomous catalog and let nine of them fail at execution.
        ok, detail, allowed, prompt = self._grant("tasks")
        self.assertFalse(ok, detail)
        self.assertEqual(allowed, set())
        self.assertNotIn("- tasks:", prompt)
        self.assertNotIn("tasks[None]", detail)


class TasksGuardTests(unittest.TestCase):
    """spec §5.5: guard identity carries the resolved action."""

    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_a_write_action_repeated_three_times_blocks_the_fourth(self):
        guard = self._guard()
        for _ in range(3):
            self.assertEqual(
                guard.check("tasks", _call("todo", "list")).value, "PASS")
            guard.record("tasks", _call("todo", "list"), "1. buy milk")
        self.assertEqual(
            guard.check("tasks", _call("todo", "list")).value, "BLOCK")

    def test_no_task_action_gets_a_polling_allowance(self):
        # `system[status]` passes five times because it waits for a state change.
        # A listing returns the same rows, so a streak of it is the loop itself.
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                guard = self._guard()
                for _ in range(3):
                    guard.record("tasks", _call(action), "LISTED")
                self.assertEqual(
                    guard.check("tasks", _call(action)).value, "BLOCK")

    def test_an_add_streak_does_not_shelter_a_todo_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("tasks", _call("add", "same"), "Added task: same")
        for _ in range(3):
            guard.record("tasks", _call("todo", "same"), "Todo list: same")
        self.assertEqual(
            guard.check("tasks", _call("todo", "same")).value, "BLOCK")

    def test_distinct_actions_with_one_title_are_not_each_other_s_repeat(self):
        # Ten actions share one tool name, so the resolved action has to stay
        # inside the guard's key. Three different acts on one title are three
        # different calls, not a loop.
        guard = self._guard()
        for action in ("add", "complete", "focus"):
            guard.record("tasks", {"tool": "tasks", "action": action,
                                   "input": "buy milk"}, "done")
        self.assertEqual(
            guard.check("tasks", {"tool": "tasks", "action": "add",
                                  "input": "buy milk"}).value, "PASS")

    def test_every_action_has_its_own_guard_identity(self):
        identities = {_identity("tasks", "same", action)
                      for action in ALL_ACTIONS}
        self.assertEqual(len(identities), len(ALL_ACTIONS))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        self.assertEqual(_identity("add_task", "buy milk"),
                         _identity("tasks", "buy milk", "add"))
        self.assertEqual(_identity("todo", "add: x"),
                         _identity("tasks", "add: x", "todo"))

    def test_two_retired_reads_do_not_share_one_guard_identity(self):
        # Both are listings under one cluster name, and a repeated `list` is not a
        # repeated `reminders`.
        self.assertNotEqual(_identity("list_tasks", ""),
                            _identity("list_reminders", ""))

    def test_the_step_head_carries_the_resolved_action(self):
        # A line that printed only `tasks` cannot be read back, and a retired
        # spelling keeps the name the model wrote while gaining its action.
        self.assertEqual(
            native_tools.step_head("tasks", {"action": "add", "input": "x"}),
            "tasks[add]")
        self.assertEqual(
            native_tools.step_head("tasks",
                                   {"action": "reminders", "input": ""}),
            "tasks[reminders]")
        self.assertEqual(native_tools.step_head("list_reminders", ""),
                         "list_reminders[reminders]")

    def test_the_batch_key_distinguishes_two_actions_of_one_cluster(self):
        first = agent._batch_guard_key([_call("add"), _call("complete")])
        second = agent._batch_guard_key([_call("add"), _call("add")])
        self.assertNotEqual(first, second)
        self.assertEqual(
            first, agent._batch_guard_key([_call("add"), _call("complete")]))


class TasksVerificationTests(unittest.TestCase):
    """A collapse may not lose a verb the standalone name already carried."""

    def evidence(self, action, text="x"):
        return verification_adapter._actions_for(
            "tasks", {"action": action, "input": text})

    def test_the_remind_actions_keep_the_schedule_verb_their_names_had(self):
        for action, old in (("remind", "set_reminder"),
                           ("remind_at", "set_reminder_at")):
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"schedule"}))
                self.assertEqual(
                    verification_adapter._actions_for(old, "30m|buy milk"),
                    frozenset({"schedule"}))

    def test_the_schedule_action_still_reads_its_own_sub_verb(self):
        # `schedule_task` was a callable row: only a create proves a schedule,
        # `list` and `remove` prove nothing. The callable has to receive the
        # action's text, not the whole envelope.
        self.assertEqual(self.evidence("schedule", "every day|disk"),
                         frozenset({"schedule"}))
        self.assertEqual(self.evidence("schedule", "list"), frozenset())
        self.assertEqual(self.evidence("schedule", "remove|0"), frozenset())
        self.assertEqual(
            verification_adapter._actions_for(
                "schedule_task", "every day|disk"), frozenset({"schedule"}))

    def test_the_todo_action_still_reads_its_own_sub_verb(self):
        self.assertEqual(self.evidence("todo", "remove: 0"),
                         frozenset({"delete"}))
        self.assertEqual(self.evidence("todo", "clear"), frozenset({"delete"}))
        self.assertEqual(self.evidence("todo", "add: milk"), frozenset())
        self.assertEqual(self.evidence("todo", "list"), frozenset())
        self.assertEqual(
            verification_adapter._actions_for("todo", "remove: 0"),
            frozenset({"delete"}))

    def test_each_read_action_evidences_reading_only(self):
        for action in READ_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action),
                                 frozenset({verification_adapter.READ_ACTION}))

    def test_a_write_ledger_action_evidences_nothing(self):
        # add/complete/focus/activate wrote a row before the collapse and
        # carried no verb then either. The cluster does not invent one.
        for action in ("add", "complete", "focus", "activate"):
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset())

    def test_the_flat_rows_still_answer_the_retired_spelling(self):
        # `_actions_for` tries the flat map first, so the four rows stay the
        # authority for a name the turn log still records verbatim.
        for old in ("set_reminder", "set_reminder_at", "schedule_task", "todo"):
            with self.subTest(name=old):
                self.assertIn(old, verification_adapter.TOOL_EVIDENCE)

    def test_tool_is_read_only_resolves_the_alias_for_the_listing_actions(self):
        unlisted = frozenset(
            name for name in verification_adapter.LEGACY_READ_ONLY_TOOLS
            if name != "list_tasks")
        with mock.patch.object(verification_adapter,
                               "LEGACY_READ_ONLY_TOOLS", unlisted):
            for action in READ_ACTIONS:
                with self.subTest(action=action):
                    self.assertTrue(verification_adapter.tool_is_read_only(
                        "tasks", {"action": action, "input": ""}))
            for old in ("list_tasks", "list_reminders"):
                with self.subTest(name=old):
                    self.assertTrue(
                        verification_adapter.tool_is_read_only(old, ""))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "tasks", {"action": "add", "input": "buy milk"}))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "add_task", "buy milk"))
            self.assertFalse(verification_adapter.tool_is_read_only("todo", "clear"))

    def test_the_cluster_is_not_a_read_under_its_declared_class(self):
        self.assertFalse(verification_adapter.tool_is_read_only(
            "tasks", {"action": "todo", "input": "add: x"}))
        self.assertFalse(verification_adapter.tool_is_read_only("tasks", ""))

    def test_reminders_now_evidences_a_read_it_proved_nothing_of(self):
        # Deliberate, and the one place the collapse is not behaviour-preserving:
        # `list_reminders` had no registry entry and is not in the legacy
        # read-only list, so `_actions_for` returned the empty set and an honest
        # "I checked your reminders" could never be excused. Declaring the action
        # by what it does makes the call evidence the read it performs.
        for tool, tool_input in (("list_reminders", ""),
                                 ("tasks", {"action": "reminders", "input": ""})):
            with self.subTest(tool=tool):
                self.assertEqual(
                    verification_adapter._actions_for(tool, tool_input),
                    frozenset({"read"}))

    def test_a_requirement_is_met_by_either_spelling(self):
        import goal_verification as gv
        self.assertTrue(gv._requirement_met(
            gv.call_action("add_task"), {("tasks", "add")}))
        self.assertTrue(gv._requirement_met(
            gv.call_action("tasks", {"action": "add"}),
            {gv.call_action("add_task", {"input": "buy milk"})}))
        # A sibling action must not satisfy a requirement naming one action.
        self.assertFalse(gv._requirement_met(
            gv.call_action("add_task"), {("tasks", "complete")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("tasks", {"action": "reminders"}),
            {("tasks", "add")}))

    def test_no_task_action_is_a_path_call(self):
        # None of the ten reports a file the user keeps, so the collapse must not
        # make the verifier look for a path in a ledger row.
        import goal_verification as gv
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(gv._is_path_call(
                    "tasks", {"action": action, "input": SAMPLE[action]}))


class TasksCatalogTests(unittest.TestCase):
    def test_the_autonomous_catalog_advertises_the_action_field(self):
        spec = agent._autonomous_tool_spec("tasks")
        self.assertIn('args: {"action"', spec)
        for action in ALL_ACTIONS:
            self.assertIn(action, spec)

    def test_the_cluster_replaces_the_members_in_every_catalog_group(self):
        # The ten names never belonged to a rule group, and the cluster must not
        # join one either: `tasks[add]` is neither a file act nor an OS act.
        for name in set(RETIRED) | {"tasks"}:
            with self.subTest(name=name):
                self.assertNotIn(name, pc.FILE_TOOLS)
                self.assertNotIn(name, pc.OS_TOOLS)
                self.assertNotIn(name, pc.MUSIC_TOOLS)

    def test_one_description_covers_the_cluster_and_none_a_member(self):
        self.assertIn("tasks", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)
        text = pc.DESCRIPTIONS["tasks"]
        for action in ALL_ACTIONS:
            self.assertIn(action, text)

    def test_the_keywords_route_the_words_the_members_used(self):
        self.assertIn("tasks", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)
        tokens = set(pc.EXTRA_KEYWORDS["tasks"])
        # Every retired name contributed its own parts, because routing matched
        # the name a user typed, not a tool the catalog declared. Dropping one
        # would silently un-route a request that reaches the tool today.
        for word in ("task", "tasks", "todo", "reminder", "reminders",
                     "schedule", "add", "create", "complete", "done", "finish",
                     "focus", "activate", "start", "list", "show", "ledger",
                     "remind", "timer", "alarm", "time", "recurring", "daily",
                     "weekly", "cron"):
            self.assertIn(word, tokens, word)
        # And nothing beyond the members' vocabulary: a word no retired name
        # carried would be a routing claim this cluster never earned.
        for word in ("calendar", "deadline", "gmail", "plan", "pomodoro",
                     "project", "snooze", "urgency"):
            self.assertNotIn(word, tokens, word)

    def test_a_task_request_routes_to_the_cluster_not_a_retired_name(self):
        tools = pc.build_tools(frozenset(agent._available_tool_names()))
        for request in ("add a task to buy milk", "what are my reminders",
                        "set a reminder in 30 minutes", "list my todos",
                        "schedule a daily check"):
            with self.subTest(request=request):
                result = pr.build_dynamic_prompt(
                    request, tools, count_tokens=_words, max_tokens=5000)
                names = {tool.name for tool in result.tools}
                self.assertIn("tasks", names)
                for old in RETIRED:
                    self.assertNotIn(old, names, old)

    def test_the_core_rules_do_not_teach_a_retired_spelling(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.CORE_RULES)

    def test_the_router_has_no_rule_naming_a_retired_task_tool(self):
        joined = " ".join(pr.RULES.values())
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, joined)

    def test_a_goal_naming_a_retired_task_name_is_still_detected(self):
        for goal, spelling in (
                ("Use add_task to record buying milk", "add_task"),
                ("please set a reminder with set_reminder", "set_reminder"),
                ("Use list_reminders to check the queue", "list_reminders")):
            with self.subTest(goal=goal):
                self.assertIn(spelling, agent._explicit_autonomous_tools(goal))

    def test_an_ordinary_goal_adds_no_task_requirement(self):
        for goal in ("what is the weather like", "tell me a joke"):
            with self.subTest(goal=goal):
                self.assertNotIn("tasks", agent._explicit_autonomous_tools(goal))

    def test_the_cluster_audits_through_its_registered_function(self):
        self.assertEqual(audit_tools.audit_tool("tasks", agent), ("OK", ""))
        self.assertEqual(audit_tools.audit_wiring("tasks", agent), ("OK", ""))

    def test_each_retired_name_audits_the_cluster_that_answers_it(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertEqual(audit_tools.audit_wiring(old, agent),
                                 ("OK", ""))
                self.assertEqual(audit_tools.audit_tool(old, agent), ("OK", ""))

    def test_the_full_wiring_audit_reports_no_missing_tool(self):
        rows = audit_tools.audit_wiring_all(agent)
        self.assertEqual(len(rows), len(agent.VALID_TOOLS))
        bad = [row for row in rows if row[1] not in ("OK", "UNVERIFIED")]
        self.assertEqual(bad, [])
        unverified = {row[0] for row in rows if row[1] == "UNVERIFIED"}
        for name in set(RETIRED) | {"tasks"}:
            self.assertNotIn(name, unverified, name)


class TasksManualContractTests(unittest.TestCase):
    def setUp(self):
        self.flat = " ".join(agent.load_skill_tool("core_tools").split())

    def test_the_manual_never_advertises_a_retired_task_name(self):
        # A tool-shape check, not a bare substring check. `todo` is a retired
        # name and the cluster's own action word, so the manual must teach
        # `tasks(action="todo"` while never teaching `todo(input)` as a tool.
        # A plain `"todo"` assertion would contradict the spelling the collapse
        # requires; the three patterns below are how a name is advertised.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"{old}(", self.flat)
                self.assertNotIn(f'"tool":"{old}"', self.flat)
                self.assertNotIn(f'"tool": "{old}"', self.flat)
                self.assertNotIn(f"'{old}'", self.flat)

    def test_the_manual_teaches_the_cluster_spelling_for_each_action(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'tasks(action="{action}"', self.flat)

    def test_the_manual_keeps_the_input_formats_the_handlers_require(self):
        # Losing a format note is how a collapse turns into silent failures: the
        # separator each handler parses is a contract with its own code.
        for hint in ("duration|text", "HH:MM|text", "when|what",
                     "add: x", "done: 0", "remove|<n>"):
            with self.subTest(hint=hint):
                self.assertIn(hint, self.flat)

    def test_the_manual_keeps_the_recurring_versus_one_shot_rule(self):
        # The note that decides between `remind` and `schedule` is a routing
        # contract, not decoration.
        self.assertIn("RECURRING", self.flat)
        self.assertIn("one-shot", self.flat)

    def test_the_group_note_names_the_cluster(self):
        self.assertIn("tasks[reminders]", self.flat)

    def test_the_reminder_example_names_the_cluster(self):
        self.assertNotIn('"tool":"list_reminders"', self.flat)
        self.assertNotIn('"tool": "list_reminders"', self.flat)

    def test_the_dispatch_checklist_item_names_the_cluster(self):
        # Item 15 and item 19 of the routing checklist each taught two retired
        # spellings; they must teach the cluster instead.
        self.assertIn("Reminder", self.flat)
        self.assertIn("tasks[add]", self.flat)


class TasksCensusTests(unittest.TestCase):
    """The budgets every gate suite protects move when ten names become one."""

    def test_the_prompt_census_loses_ten_names_and_gains_one(self):
        available = set(agent._available_tool_names())
        for old in RETIRED:
            self.assertNotIn(old, available, old)
        self.assertIn("tasks", available)

    def test_the_retired_names_are_still_dispatchable(self):
        # Census removal is not removal: a transcript, a saved macro, or a model
        # that remembers the old name must still reach the handler.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, agent.VALID_TOOLS)
                self.assertIn(old, tool_registry.ALIASES)

    def test_the_cluster_declares_nothing_the_schema_does_not(self):
        spec = _spec()
        declared = set(spec.input_schema["properties"]["action"]["enum"])
        self.assertEqual(set(spec.action_effects), declared)

    def test_the_action_table_covers_every_handler_in_the_module(self):
        # A table entry naming a missing function is an AttributeError inside a
        # turn, which is what the `system` cluster's `takes_text` field guards.
        for action, (handler_name, _takes_text, _min_len, _hint) in (
                agent.TASKS_ACTIONS.items()):
            with self.subTest(action=action):
                self.assertTrue(callable(getattr(agent, handler_name)),
                                handler_name)
                self.assertIn(handler_name, HANDLERS.values(), handler_name)
            self.assertEqual(HANDLERS[action], handler_name)

    def test_the_effect_table_matches_the_action_table(self):
        self.assertEqual(set(agent.TASKS_ACTION_EFFECTS),
                         set(agent.TASKS_ACTIONS))


if __name__ == "__main__":
    unittest.main()
