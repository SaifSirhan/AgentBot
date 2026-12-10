"""The `system` domain tool (roadmap Phase 1 step 5, spec §4 / §8 step 5).

Twelve names that all spell the machine — `system_status`, `get_status`,
`check_battery_health`, `current_time`, `set_volume`, `media_control`, `notify`,
`beep`, `open_app`, `lock_pc`, `sleep_pc`, `shutdown_pc`, `restart_pc` — become
one declaration whose `action` decides what happens. This cluster is the first
whose members are mostly *unregistered*: nine of the twelve were advertised with
no schema at all, so the collapse is also the moment they gain validation, an
effect class, and a batch verdict. Three properties get the most attention here:

* the approval gate inside `shutdown_pc`/`restart_pc` reads its own input, so a
  dispatcher that dropped an argument it considered empty would open the gate
  (roadmap §7.3);
* `system_status` was the caller-supplied polling name in `agent.py`, and a
  polling allowance written as an unresolved string dies silently the moment its
  name becomes an alias;
* nine names that could not batch because they were unregistered can now batch
  per action, which is a deliberate widening and is pinned as one.

Run: python -m unittest tests.test_system_cluster -v
"""
import inspect
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import audit_tools
import autonomous_loop
import native_tools
import prompt_catalog as pc
import prompt_router as pr
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, batch_execution_mode,
    effective_effect_class, effective_is_polling,
)

# The three members the verifier already treated as pure observations, plus the
# stack listing, which reads process memory and touches nothing on the machine.
READ_ACTIONS = ("status", "battery", "time", "undo_list")
# Each one changes the machine or the user's senses, so none may batch beside a
# read: a toast, a keypress, a lock, a shutdown.
CONTROL_ACTIONS = ("volume", "undo_volume", "media", "notify", "beep", "open_app", "lock",
                   "sleep", "shutdown", "restart")
# `undo` writes file bytes back, which is a mutation that must not ride along in a
# parallel read batch, but it cannot power down the machine or reach the user's
# senses, so it is classed below the members above.
WRITE_ACTIONS = ("undo",)
# The one member the turn loop passed as a polling name before the collapse.
POLLING_ACTIONS = ("status",)
# Handlers that receive the input text at all.
TEXT_ACTIONS = ("volume", "media", "notify", "open_app", "shutdown", "restart")
# Members whose input must not be empty, and the argument they need.
REQUIRED_INPUT = ("volume", "media", "notify", "open_app")
ALL_ACTIONS = READ_ACTIONS + CONTROL_ACTIONS + WRITE_ACTIONS

# Every retired name, and the action it must resolve to.
RETIRED = {
    "system_status": "status",
    "check_battery_health": "battery",
    "current_time": "time",
    "set_volume": "volume",
    "media_control": "media",
    "notify": "notify",
    "beep": "beep",
    "open_app": "open_app",
    "lock_pc": "lock",
    "sleep_pc": "sleep",
    "shutdown_pc": "shutdown",
    "restart_pc": "restart",
}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "status": "system_status",
    "battery": "check_battery_health",
    "time": "current_time",
    "volume": "set_volume",
    "undo_volume": "undo_volume",
    "undo": "undo_last",
    "undo_list": "undo_list_tool",
    "media": "media_control",
    "notify": "notify",
    "beep": "beep",
    "open_app": "open_app",
    "lock": "lock_pc",
    "sleep": "sleep_pc",
    "shutdown": "shutdown_pc",
    "restart": "restart_pc",
}


def _call(action, text=""):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "system", "action": action, "input": text}


def _spec():
    return agent.TOOL_REGISTRY.get("system")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    return agent._guard_identity(call)


def _words(text):
    return max(1, len(str(text).split()))


class SystemRegistrationTests(unittest.TestCase):
    def test_system_is_one_declaration_with_fifteen_actions(self):
        spec = _spec()
        self.assertIsNotNone(spec, "the system cluster is not registered")
        enum = spec.input_schema["properties"]["action"]["enum"]
        self.assertEqual(sorted(enum), sorted(ALL_ACTIONS))

    def test_declared_class_is_the_worst_action_it_can_perform(self):
        spec = _spec()
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(
            spec.effect_class,
            max(spec.action_effects.values(),
                key=lambda effect: tool_registry.SEVERITY[effect]))

    def test_effect_is_resolved_per_action(self):
        spec = _spec()
        for action in READ_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)), "read_only", action)
        for action in WRITE_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)), "write", action)
        for action in CONTROL_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)),
                "system_control", action)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: a payload whose action the map does not know cannot be
        # treated as the status read.
        self.assertEqual(
            effective_effect_class(_spec(), _call("format_c")), "system_control")

    def test_only_the_status_read_polls(self):
        spec = _spec()
        for action in POLLING_ACTIONS:
            self.assertTrue(effective_is_polling(spec, _call(action)), action)
        for action in set(ALL_ACTIONS) - set(POLLING_ACTIONS):
            self.assertFalse(effective_is_polling(spec, _call(action)), action)

    def test_the_cluster_is_an_object_input_tool(self):
        # Without this the object envelope is flattened to a string by
        # `native_tools.actions_from_tool_calls` and the action is lost.
        self.assertIn("system", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("system", agent.VALID_TOOLS)

    def test_no_system_member_is_advertised_alongside_the_cluster(self):
        available = set(agent._available_tool_names())
        self.assertIn("system", available)
        for old in RETIRED:
            self.assertNotIn(old, available, old)
            self.assertIn(old, agent.VALID_TOOLS, old)

    def test_the_collapse_leaves_one_registry_entry_for_twelve_names(self):
        # Nine of the twelve were never registered and three were, so the
        # registry trades three declarations for one.
        declared = set(agent.TOOL_REGISTRY.names)
        self.assertIn("system", declared)
        for old in RETIRED:
            self.assertNotIn(old, declared, old)

    def test_a_retired_name_is_not_still_advertised_by_the_native_catalog(self):
        # The payload declares the cluster once and lets ALIASES carry the
        # retired spellings, which is how the collapse pays for itself.
        heads = [spec["function"]["name"] for spec in native_tools.build_specs(
            agent._available_tool_names(), registry=agent.TOOL_REGISTRY)]
        self.assertIn("system", heads)
        for old in RETIRED:
            self.assertNotIn(old, heads, old)


class SystemBatchTests(unittest.TestCase):
    """The nine names that could not batch at all now batch per action."""

    def mode(self, *calls):
        return batch_execution_mode(list(calls), agent.TOOL_REGISTRY)[0]

    def test_two_read_actions_in_one_cluster_batch_in_parallel(self):
        self.assertEqual(self.mode(_call("status"), _call("time")),
                         BATCH_PARALLEL)

    def test_the_battery_read_batches_with_the_status_read(self):
        self.assertEqual(self.mode(_call("battery"), _call("status")),
                         BATCH_PARALLEL)

    def test_each_mutating_action_refuses_parallel_batching(self):
        for action in CONTROL_ACTIONS + WRITE_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.mode(_call("status"), _call(action)),
                                 BATCH_SEQUENTIAL)

    def test_a_retired_name_keeps_its_action_over_a_sibling_key(self):
        # `system_status` is definitionally a read, so a stray sibling "action"
        # cannot smuggle a shutdown into a parallel batch.
        self.assertEqual(
            self.mode({"tool": "system_status", "action": "shutdown", "args": {}},
                      {"tool": "current_time", "args": {}}),
            BATCH_PARALLEL)

    def test_the_pre_existing_get_status_alias_reaches_the_cluster_read(self):
        # `get_status` was the one name-to-name alias aimed at a system member.
        # A single hop to `system_status` would now land on an unregistered
        # legacy name, so the alias has to name the cluster action instead.
        self.assertEqual(
            self.mode({"tool": "get_status", "args": {}},
                      {"tool": "system_status", "args": {}}),
            BATCH_PARALLEL)

    def test_a_retired_control_name_never_batches_as_a_read(self):
        self.assertEqual(
            self.mode({"tool": "system_status", "args": {}},
                      {"tool": "lock_pc", "args": {}}),
            BATCH_SEQUENTIAL)

    def test_the_nine_unregistered_names_can_now_be_batched(self):
        # Direction change, pinned on purpose: before the cluster, a batch
        # holding `lock_pc` was rejected outright because no spec could vouch for
        # its effect class. That rejection is what this step trades for a
        # per-action verdict, so the new permission is asserted, not assumed.
        for old in ("lock_pc", "sleep_pc", "notify", "beep", "open_app"):
            with self.subTest(name=old):
                mode, rejection = batch_execution_mode(
                    [{"tool": "system_status", "args": {}},
                     {"tool": old, "args": {}}], agent.TOOL_REGISTRY)
                self.assertIsNone(rejection, old)
                self.assertEqual(mode, BATCH_SEQUENTIAL, old)

    def test_a_batch_of_two_reads_still_needs_no_rejection(self):
        mode, rejection = batch_execution_mode(
            [{"tool": "system_status", "args": {}},
             {"tool": "get_status", "args": {}}], agent.TOOL_REGISTRY)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_PARALLEL)


class SystemAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "system", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_get_status_is_now_a_domain_action_alias(self):
        # It was `"get_status": "system_status"`, a name to name. After the
        # collapse a bare name would stop on a retired spelling.
        self.assertEqual(tool_registry.ALIASES["get_status"], ("system", "status"))

    def test_no_name_to_name_alias_survives(self):
        # `remember_fact` was the last one. The memory collapse aimed it at the
        # cluster, so a bare name no longer stops on a retired spelling.
        bare = {name for name, target in tool_registry.ALIASES.items()
                if isinstance(target, str)}
        self.assertEqual(bare, set())
        # Every cluster collapse adds its retired spellings here: 31 through the
        # `system` cluster, plus the eleven web names, the ten tasks names, the
        # five new memory names (`remember_fact` was already counted), the three
        # gmail names, the seven telegram names, the seven media names, the five
        # documents names, the three desktop names, the seven input_control names,
        # the four images names and the four security_lab names.
        # The list above stops at `security_lab`; the `info` collapse then
        # added five rows (spec §9.21) and the `skills` collapse ten more
        # (spec §9.22), which is what the live total reads.
        self.assertEqual(len(tool_registry.ALIASES), 112)

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "system_status",
                               side_effect=lambda: seen.append("ran") or "CPU: 1%"):
            cluster = agent._execute_tool_impl(_call("status"))
            legacy = agent._execute_tool_impl({"tool": "system_status"})
        self.assertEqual(cluster, "CPU: 1%")
        self.assertEqual(legacy, "CPU: 1%")
        self.assertEqual(seen, ["ran", "ran"])

    def test_each_retired_name_reaches_its_own_handler(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                handler = HANDLERS[action]
                text = ("45" if action in REQUIRED_INPUT
                        else "notepad" if action == "open_app" else "")
                with mock.patch.object(
                        agent, handler,
                        side_effect=lambda *_a, **_k: f"ran:{action}"):
                    result = agent._execute_tool_impl(
                        {"tool": old, "input": text})
                self.assertEqual(result, f"ran:{action}")

    def test_a_handler_that_takes_no_argument_is_called_with_none(self):
        # Six system handlers take no parameter. A dispatcher that always passed
        # the text would raise TypeError inside the turn, and the model would see
        # a failed step for a call that was correct.
        for action in set(ALL_ACTIONS) - set(TEXT_ACTIONS):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action], return_value=f"ran:{action}") as run:
                    result = agent._execute_tool_impl(_call(action, "ignored"))
                run.assert_called_once_with()
                self.assertEqual(result, f"ran:{action}")

    def test_a_text_action_receives_the_input_unchanged(self):
        for action, text in (("volume", "mute"), ("media", "next"),
                             ("notify", "Build|finished"),
                             ("open_app", "Notepad")):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg: f"got:{arg}") as run:
                    result = agent._execute_tool_impl(_call(action, text))
                run.assert_called_once_with(text)
                self.assertEqual(result, f"got:{text}")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(agent, "system_status",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("format_c"))
        self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_an_empty_input_is_refused_for_the_four_actions_that_need_one(self):
        # Each member carried its own minimum; the cluster must keep it on the
        # resolved action instead of the whole tool.
        for action in REQUIRED_INPUT:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action, "   "))
                self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_an_empty_input_is_the_normal_case_for_the_rest(self):
        for action in ("status", "battery", "time", "beep", "lock", "sleep"):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action], return_value=f"ran:{action}"):
                    result = agent._execute_tool_impl(_call(action))
                self.assertEqual(result, f"ran:{action}")

    def test_the_volume_action_accepts_the_words_the_handler_always_knew(self):
        # Widening, pinned: the old spec declared an integer from 0 through 100,
        # so `set_volume("mute")` could not be sent at all even though the
        # handler implements it. The cluster validates the envelope, not a range.
        with mock.patch.object(agent, "set_volume",
                               side_effect=lambda arg: f"got:{arg}"):
            self.assertEqual(agent._execute_tool_impl(_call("volume", "mute")),
                             "got:mute")

    def test_the_range_now_lives_in_the_handler_which_clamps_and_strips(self):
        # Narrowing, pinned with the real handler and a stubbed mixer. The
        # retired spec refused 101 and -1 outright; the cluster hands the text
        # to `set_volume`, which clamps to the ends and drops a sign, so
        # "-5" means 5% rather than an error. Recorded from the measured calls,
        # not from what seems tidy: a later edit that changes either number
        # fails here instead of silently trading a refusal for a surprise.
        seen = []
        vol = mock.Mock()
        vol.SetMasterVolumeLevelScalar.side_effect = lambda v, o: seen.append(v)
        vol.SetMute.side_effect = lambda v, o: seen.append(("mute", v))
        vol.GetMasterVolumeLevelScalar.side_effect = (0.5, 1.0, 1.0, 0.05, 0.05, 0.05)
        vol.GetMute.side_effect = (0, 0, 0, 0, 0, 1)
        with mock.patch.object(agent, "_get_volume_device", return_value=("test-speakers", vol)), \
                mock.patch.object(agent, "VOLUME_UNDO", agent.VolumeUndo()):
            self.assertEqual(agent._execute_tool_impl(_call("volume", "101")),
                             "Volume set to 100%.")
            self.assertEqual(agent._execute_tool_impl(_call("volume", "-5")),
                             "Volume set to 5%.")
            self.assertEqual(agent._execute_tool_impl(_call("volume", "mute")),
                             "Muted.")
        self.assertEqual(seen, [("mute", 0), 1.0, ("mute", 0), 0.05, ("mute", 1)])

    def test_a_legacy_name_cannot_borrow_a_worse_action(self):
        # A stored prompt written against `system_status` must not gain a
        # shutdown through a sibling key.
        with mock.patch.object(agent, "system_status", return_value="CPU: 1%"):
            with mock.patch.object(agent, "shutdown_pc",
                                   side_effect=AssertionError("must not run")):
                result = agent._execute_tool_impl(
                    {"tool": "system_status", "action": "shutdown", "input": "x"})
        self.assertEqual(result, "CPU: 1%")


class SystemApprovalGateTests(unittest.TestCase):
    """spec §8 step 5: the cluster must not become a way around §7.3."""

    def test_a_model_written_confirm_token_is_still_rejected(self):
        for action in ("shutdown", "restart"):
            with self.subTest(action=action):
                result = agent._execute_tool_impl(_call(action, "confirm"))
                self.assertTrue(str(result).startswith("ERROR:"), result)
                self.assertIn("not user approval", result)

    def test_the_confirm_token_still_reaches_the_handler_from_a_long_input(self):
        # The refusal lives inside the handler and keys on the word appearing in
        # its argument, so the cluster has to pass even an optional-looking
        # argument instead of treating an empty minimum as "no input".
        for action in ("shutdown", "restart"):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent.subprocess, "Popen",
                        side_effect=AssertionError("the PC was signalled")):
                    result = agent._execute_tool_impl(
                        _call(action, "please confirm now"))
                self.assertIn("not user approval", str(result))

    def test_the_refusal_teaches_the_spelling_the_model_was_advertised(self):
        for action in ("shutdown", "restart"):
            with self.subTest(action=action):
                result = agent._execute_tool_impl(_call(action, "confirm"))
                self.assertIn("system", str(result))
                self.assertNotIn(f"{action}_pc again", str(result))

    def test_a_retired_spelling_still_hits_the_gate(self):
        for old in ("shutdown_pc", "restart_pc"):
            with self.subTest(name=old):
                with mock.patch.object(
                        agent.subprocess, "Popen",
                        side_effect=AssertionError("the PC was signalled")):
                    result = agent._execute_tool_impl(
                        {"tool": old, "input": "confirm"})
                self.assertIn("not user approval", str(result))

    def test_without_an_approval_nothing_is_signalled(self):
        for action in ("shutdown", "restart"):
            with self.subTest(action=action):
                with mock.patch.object(agent.kali_bus,
                                       "request_action_approval",
                                       return_value=False):
                    with mock.patch.object(
                            agent.subprocess, "Popen",
                            side_effect=AssertionError("the PC was signalled")):
                        result = agent._execute_tool_impl(_call(action))
                self.assertIn("not approved", str(result))

    def test_an_approved_action_asks_once_and_signals_once(self):
        for action, flag in (("shutdown", "/s"), ("restart", "/r")):
            with self.subTest(action=action):
                with mock.patch.object(agent.kali_bus,
                                       "request_action_approval",
                                       return_value=True) as ask:
                    with mock.patch.object(agent.subprocess, "Popen",
                                           return_value=None) as popen:
                        result = agent._execute_tool_impl(_call(action))
                ask.assert_called_once()
                self.assertIn(flag, popen.call_args[0][0])
                self.assertIn("10 seconds", result)


class SystemManualApprovalContractTests(unittest.TestCase):
    """spec §8 step 5: the manual may not teach a call the gate exists to refuse.

    The `requires "confirm"` sentence predates this step (`01e7705` closed the
    forged-confirmation bug without editing the skill), and renaming
    `shutdown_pc`/`restart_pc` into the cluster copied it forward. A model that
    follows it gets the ERROR at `agent.py:3031` on its first try.
    """

    def manual(self):
        return " ".join(agent.load_skill_tool("core_tools").split())

    def test_the_power_actions_are_not_advertised_with_a_self_issued_token(self):
        flat = self.manual()
        for action in ("shutdown", "restart"):
            with self.subTest(action=action):
                self.assertNotIn(
                    f'system(action="{action}", input="confirm")', flat)
                self.assertNotIn(f"{action}; requires", flat)
        self.assertIn('system(action="shutdown") — shut down. The desktop asks',
                      flat)
        self.assertIn('system(action="restart") — restart, with the same', flat)

    def test_the_confirmation_sentence_names_the_approval_not_a_token(self):
        flat = self.manual()
        self.assertIn(
            'system(action="shutdown"), system(action="restart"), and '
            "telegram(action=\"delete\") are executed only by a desktop "
            "approval, never by a word in the tool input.", flat)

    def test_the_delete_spelling_matches_the_refusal(self):
        flat = self.manual()
        self.assertNotIn("|confirm deletes", flat)
        self.assertIn("|execute deletes", flat)


class SystemPollingCarrierTests(unittest.TestCase):
    """The hazard this step exists to close: a polling name that becomes an alias.

    `agent.py` handed the loop `polling_tools=("system_status",)` and the loop
    unioned it into the guard unresolved, so the moment the name collapsed the
    allowance would have moved to nothing while the registry fallback kept
    silently covering it. Both spellings must buy the allowance, and a bare
    cluster name must not buy it for the whole cluster.
    """

    def _loop(self, polling_tools):
        return autonomous_loop.AutonomousLoop(
            llm=lambda _: "DONE",
            execute_tool=lambda *_: agent.autonomous_engine.ToolResult(True, ""),
            verify_goal=lambda *_: agent.autonomous_engine.Verification(True, ""),
            authorize=lambda *_: True,
            tool_descriptions={"system": "args: {...}"},
            tool_registry=agent.TOOL_REGISTRY,
            max_steps=3,
            polling_tools=polling_tools,
        )

    def test_the_turn_loop_still_names_the_status_poll(self):
        self.assertIn(
            ("system", "status"),
            self._loop(("system_status",)).loop_guard._polling_tools)

    def test_the_cluster_pair_spelling_is_accepted_directly(self):
        self.assertIn(
            ("system", "status"),
            self._loop((("system", "status"),)).loop_guard._polling_tools)

    def test_a_bare_cluster_name_is_not_accepted_as_a_polling_name(self):
        # "system" as a polling name would shelter shutdown, restart and sleep
        # behind a status read's allowance.
        with self.assertRaises(ValueError):
            self._loop(("system",))

    def test_the_shipped_call_site_carries_the_resolved_pair(self):
        source = Path(agent.__file__).read_text(encoding="utf-8")
        self.assertIn('polling_tools=(("system", "status"),)', source)


class SystemGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_a_control_action_repeated_three_times_blocks_the_fourth(self):
        guard = self._guard()
        for _ in range(3):
            self.assertEqual(
                guard.check("system", _call("notify", "a|b")).value, "PASS")
            guard.record("system", _call("notify", "a|b"), "Notification sent")
        self.assertEqual(
            guard.check("system", _call("notify", "a|b")).value, "BLOCK")

    def test_the_polling_action_keeps_its_five_call_allowance(self):
        guard = self._guard()
        for _ in range(5):
            self.assertEqual(
                guard.check("system", _call("status")).value, "PASS")
            guard.record("system", _call("status"), "CPU: 1%")
        self.assertEqual(
            guard.check("system", _call("status")).value, "BLOCK")

    def test_a_status_streak_does_not_shelter_a_beep_loop(self):
        guard = self._guard()
        for _ in range(5):
            guard.record("system", _call("status"), "CPU: 1%")
        for _ in range(3):
            guard.record("system", _call("beep"), "Beep.")
        self.assertEqual(
            guard.check("system", _call("beep")).value, "BLOCK")

    def test_distinct_actions_with_one_input_are_not_each_other_s_repeat(self):
        # Twelve actions share one tool name, so the resolved action has to stay
        # inside the guard's key. Three different actions of the same input text
        # are three different observations, not a loop.
        guard = self._guard()
        for action in ("volume", "media", "notify"):
            guard.record("system", {"tool": "system", "action": action,
                                    "input": "same"}, "done")
        self.assertEqual(
            guard.check("system", {"tool": "system", "action": "volume",
                                   "input": "same"}).value, "PASS")

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        self.assertEqual(_identity("system_status", ""),
                         _identity("system", "", "status"))
        self.assertEqual(_identity("shutdown_pc", "confirm"),
                         _identity("system", "confirm", "shutdown"))

    def test_two_retired_reads_do_not_share_one_guard_identity(self):
        self.assertNotEqual(_identity("system_status", "x"),
                            _identity("current_time", "x"))

    def test_the_step_line_carries_the_resolved_action(self):
        # Item 14's contract, on the cluster: fifteen actions share one tool
        # name, so a line that printed only `system` cannot be read back. The
        # input is appended by the caller, after this head.
        self.assertEqual(
            native_tools.step_head("system", {"action": "volume", "input": "45"}),
            "system[volume]")
        self.assertEqual(
            native_tools.step_head("system", {"action": "beep"}), "system[beep]")
        self.assertEqual(
            native_tools.step_head("set_volume", "45"), "set_volume[volume]")


class SystemVerificationTests(unittest.TestCase):
    def evidence(self, action, text=""):
        return verification_adapter._actions_for(
            "system", {"action": action, "input": text})

    def supported(self, action, output, reply):
        engine = verification_adapter.build_engine(
            [("system", {"action": action, "input": "40"}, output)])
        return verification_adapter.reply_is_supported(engine, reply)

    def test_the_power_actions_keep_the_verbs_their_names_had(self):
        self.assertEqual(self.evidence("restart"), frozenset({"restart"}))
        for action in ("shutdown", "sleep", "lock"):
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"stop"}))

    def test_undo_evidences_restoring_and_never_the_users_own_delete(self):
        # Rolling a creation back is not proof the agent deleted what the goal
        # asked for, and rolling a move back is not proof it moved anything, so
        # `undo` borrows the volume slot's verbs rather than widening them.
        self.assertEqual(self.evidence("undo"), frozenset({"restore", "edit"}))
        # The listing changes nothing, so it may only evidence having looked.
        self.assertEqual(self.evidence("undo_list"), frozenset({"read"}))

    def test_the_media_action_keeps_its_input_dependent_verdict(self):
        # `media_control` was a callable evidence entry: only `stop` proves a
        # stop. A pair map that stored frozensets only would have turned every
        # media keypress into proof of stopping playback.
        self.assertEqual(self.evidence("media", "stop"), frozenset({"stop"}))
        self.assertEqual(self.evidence("media", "play"), frozenset())

    def test_the_transient_actions_evidence_their_own_return_string(self):
        # §14 item 15, ruled 2026-12-02: a mixer level, a toast, a tone and a
        # launched window leave nothing a verifier can replay, so "the tool's own
        # return string is accepted as evidence". The verbs are the ones an honest
        # sentence was measured to claim, not a guess: "I changed/updated the
        # volume" is `edit`, "I sent you a notification" and "I posted a toast" are
        # `send`/`publish`, and `start` is outside ENFORCED_ACTIONS so for the tone
        # and the launcher it proves only that something ran.
        self.assertEqual(self.evidence("volume"), frozenset({"edit"}))
        self.assertEqual(self.evidence("notify"), frozenset({"send", "publish"}))
        for action in ("beep", "open_app"):
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"start"}))

    def test_a_retired_name_carries_the_transient_verdict_too(self):
        # The grant belongs to the action, so the old spelling must gain it through
        # its alias rather than stay in the unprovable set it was measured in.
        _for = verification_adapter._actions_for
        for name, action in (("set_volume", "volume"), ("notify", "notify"),
                             ("beep", "beep"), ("open_app", "open_app")):
            with self.subTest(name=name):
                self.assertEqual(_for(name, "40"), _for(
                    "system", {"action": action, "input": "40"}))

    def test_an_honest_volume_report_is_accepted(self):
        self.assertTrue(self.supported("volume", "Volume set to 40%.",
                                       "I changed your volume to 40%."))
        self.assertTrue(self.supported("volume", "Volume set to 40%.",
                                       "Done - volume set to 40%."))

    def test_an_honest_notification_report_is_accepted(self):
        self.assertTrue(self.supported("notify", "Notification sent: Build",
                                       "I sent you a notification."))
        self.assertTrue(self.supported("notify", "Notification sent: Build",
                                       "I posted a toast."))

    def test_a_completion_about_a_beep_is_accepted_but_a_launch_needs_evidence(self):
        self.assertTrue(self.supported("beep", "Beep.", "Done - I beeped."))
        self.assertFalse(self.supported("open_app", "Opened notepad.",
                                        "Done - Notepad is open."))
        self.assertTrue(self.supported(
            "open_app", "Opened notepad.",
            "Launch requested for Notepad; opening has not been verified."))

    def test_a_transient_call_never_evidences_an_unrelated_verb(self):
        # The grant is each action's own vocabulary. A volume call cannot vouch for
        # a file it never touched and a beep cannot vouch for a script.
        self.assertFalse(self.supported("volume", "Volume set to 40%.",
                                        "I saved the file to disk."))
        self.assertFalse(self.supported("notify", "Notification sent: Build",
                                        "I deleted the folder."))
        self.assertFalse(self.supported("beep", "Beep.", "I ran the script."))

    def test_the_grant_covers_the_verb_not_the_object(self):
        # The disclosed cost of item 15, pinned so a later change cannot widen it by
        # accident: evidence is a turn's verb set, not a verb-object match, so a
        # successful toast now vouches for any `send`/`publish` sentence in that
        # turn. This is the semantics the engine already had — six rows granted
        # `edit` and seven granted `send` before these four landed, none of them
        # object-aware, and a reply-vs-output topic matcher would invent a rule no
        # existing row carries. Measured 2026-12-02, not inferred.
        self.assertTrue(self.supported("notify", "Notification sent: Build",
                                       "I published the post."))
        self.assertTrue(self.supported("volume", "Volume set to 40%.",
                                       "I edited your report."))

    def test_a_claim_with_no_call_behind_it_is_still_refused(self):
        engine = verification_adapter.build_engine([])
        is_supported = verification_adapter.reply_is_supported
        self.assertFalse(is_supported(engine, "I changed your volume to 40%."))
        self.assertFalse(is_supported(engine, "I sent you a notification."))
        self.assertFalse(is_supported(engine, "Done - Notepad is open."))

    def test_a_refusal_in_the_return_string_is_not_evidence(self):
        # "The return string is accepted as evidence" cannot mean "any string": the
        # handler said no, so the honest-looking claim stays unproven.
        self.assertFalse(self.supported("volume", "ERROR: pycaw is unavailable",
                                        "I changed your volume to 40%."))
        self.assertFalse(self.supported("notify", "ERROR: winotify not installed.",
                                        "I sent you a notification."))

    def test_each_read_action_evidences_reading_only(self):
        for action in READ_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action),
                                 frozenset({"read"}))

    def test_a_retired_name_classifies_through_its_cluster(self):
        # A retired name must be a read because its alias resolves to the
        # cluster spec, not because a legacy list still happens to name it.
        unlisted = frozenset(
            name for name in verification_adapter.LEGACY_READ_ONLY_TOOLS
            if name not in ("system_status", "check_battery_health",
                            "current_time"))
        with mock.patch.object(verification_adapter,
                               "LEGACY_READ_ONLY_TOOLS", unlisted):
            self.assertTrue(verification_adapter.tool_is_read_only(
                "system_status"))
            self.assertTrue(verification_adapter.tool_is_read_only(
                "current_time"))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "shutdown_pc", "confirm"))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "set_volume", "45"))

    def test_a_retired_name_keeps_the_evidence_it_had(self):
        _for = verification_adapter._actions_for
        self.assertEqual(_for("restart_pc", ""), frozenset({"restart"}))
        self.assertEqual(_for("lock_pc", ""), frozenset({"stop"}))
        self.assertEqual(_for("media_control", "stop"), frozenset({"stop"}))


class SystemTurnBehaviourTests(unittest.TestCase):
    def test_the_sibling_form_survives_parsing(self):
        action, error = agent.parse_action(
            '{"tool": "system", "action": "volume", "input": "45"}')
        self.assertIsNone(error, error)
        self.assertEqual(action["tool"], "system")
        self.assertEqual(action["action"], "volume")

    def test_a_retired_name_in_the_action_field_still_parses(self):
        action, error = agent.parse_action(
            '{"action": "system_status", "input": ""}')
        self.assertIsNone(error, error)
        self.assertEqual(action["tool"], "system_status")

    def test_a_system_action_that_names_no_tool_is_not_echoed_as_chat(self):
        action, error = agent.parse_action('{"action": "status"}')
        self.assertIsNone(action, f"echoed as {action!r}")
        self.assertIn("not a valid tool name", error)

    def test_the_cluster_is_blocked_in_a_group_chat(self):
        # Deliberate: `system` is not added to the group allowlist, because that
        # one name would carry `shutdown`, `restart` and `sleep` into a turn
        # where no user approved them.
        self.assertNotIn("system", agent.SAFE_GROUP_TOOLS)
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = agent._execute_tool_impl(_call("shutdown", "confirm"))
        self.assertIn("disabled in group chats", result)

    def test_a_retired_name_is_blocked_with_the_cluster(self):
        # The gate tests the canonical name, so collapsing `current_time` into
        # `system` takes the retired spelling with it. The retired name leaves
        # the allowlist too, because that same set is what a group turn is told
        # it may use (`You can only use: ...`), and listing a name the gate then
        # refuses would advertise a call that cannot run. Nothing is lost: every
        # turn already carries CURRENT DATE AND TIME in its context.
        self.assertNotIn("current_time", agent.SAFE_GROUP_TOOLS)
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "current_time", return_value="TIME"):
            result = agent._execute_tool_impl({"tool": "current_time"})
        self.assertIn("disabled in group chats", result)
        self.assertIn("system", result)

    def test_the_music_prose_names_the_cluster_it_grants(self):
        # The static rules and the router's music rule both tell the model which
        # tool answers "pause the music". A retired spelling teaches a call the
        # catalog no longer declares, so the model has to request a tool it
        # already has.
        joined = agent.CORE_RULES + " " + pr.RULES["music"]
        self.assertNotIn("media_control", joined)
        self.assertIn("system[media]", joined)

    def test_the_autonomous_playback_prose_names_the_cluster(self):
        # The third place the rule is written, inside the loop's own instruction.
        source = inspect.getsource(autonomous_loop.AutonomousLoop.run)
        self.assertNotIn("media_control", source)
        self.assertIn("system[media]", source)


class SystemCatalogTests(unittest.TestCase):
    def test_the_autonomous_catalog_advertises_the_action_field(self):
        spec = agent._autonomous_tool_spec("system")
        self.assertIn('args: {"action"', spec)
        for action in ALL_ACTIONS:
            self.assertIn(action, spec)

    def test_a_retired_name_is_granted_by_a_cluster_grant(self):
        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: "DONE",
            execute_tool=lambda *_: agent.autonomous_engine.ToolResult(True, ""),
            verify_goal=lambda *_: agent.autonomous_engine.Verification(True, ""),
            authorize=lambda *_: True,
            tool_descriptions={"system": "args: {...}"},
            max_steps=3,
        )
        self.assertTrue(loop._declares_tool("system_status"))
        self.assertTrue(loop._declares_tool("shutdown_pc"))
        self.assertTrue(loop._declares_tool("system"))

    def test_a_retired_read_grant_does_not_open_the_power_actions(self):
        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: "DONE",
            execute_tool=lambda *_: agent.autonomous_engine.ToolResult(True, ""),
            verify_goal=lambda *_: agent.autonomous_engine.Verification(True, ""),
            authorize=lambda *_: True,
            tool_descriptions={"system_status": "args: {...}"},
            max_steps=3,
        )
        self.assertTrue(loop._declares_tool("system_status"))
        self.assertFalse(loop._declares_tool("system"))


class SystemPromptCatalogTests(unittest.TestCase):
    def test_the_cluster_replaces_the_members_in_every_catalog_group(self):
        self.assertIn("system", pc.OS_TOOLS)
        self.assertIn("system", pc.STREMIO_TOOLS)
        for old in ("open_app", "set_volume", "media_control", "system_status",
                    "lock_pc", "sleep_pc", "shutdown_pc", "restart_pc"):
            self.assertNotIn(old, pc.OS_TOOLS, old)
        self.assertNotIn("open_app", pc.STREMIO_TOOLS)

    def test_one_description_covers_the_cluster_and_none_a_member(self):
        self.assertIn("system", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)
        text = pc.DESCRIPTIONS["system"]
        for action in ALL_ACTIONS:
            self.assertIn(action, text)

    def test_the_keywords_route_the_words_the_members_used(self):
        self.assertIn("system", pc.EXTRA_KEYWORDS)
        for old in ("open_app", "current_time", "media_control"):
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)
        tokens = set(pc.EXTRA_KEYWORDS["system"])
        for word in ("play", "pause", "volume", "mute", "battery", "time",
                     "shutdown", "restart", "lock", "sleep", "notify", "beep",
                     "launch", "status"):
            self.assertIn(word, tokens, word)

    def test_a_media_request_routes_to_the_cluster_not_the_retired_name(self):
        tools = pc.build_tools(frozenset(agent._available_tool_names()))
        result = pr.build_dynamic_prompt(
            "pause the music", tools, count_tokens=_words, max_tokens=5000)
        names = {tool.name for tool in result.tools}
        self.assertIn("system", names)
        self.assertNotIn("media_control", names)

    def test_a_power_request_routes_to_the_cluster(self):
        tools = pc.build_tools(frozenset(agent._available_tool_names()))
        for request in ("lock my pc", "shut the computer down",
                        "set volume to 20", "what time is it"):
            with self.subTest(request=request):
                result = pr.build_dynamic_prompt(
                    request, tools, count_tokens=_words, max_tokens=5000)
                self.assertIn("system", {tool.name for tool in result.tools})


class SystemAuditTests(unittest.TestCase):
    def test_the_cluster_audits_through_its_registered_function(self):
        # `agent.system` is not a symbol, and the auditor used to resolve a name
        # only to a same-named attribute, which is how the screen and files
        # collapses left two false MISSING rows in `python audit_tools.py`.
        self.assertEqual(audit_tools.audit_tool("system", agent), ("OK", ""))
        self.assertEqual(audit_tools.audit_wiring("system", agent), ("OK", ""))

    def test_the_two_earlier_clusters_no_longer_read_as_missing(self):
        self.assertEqual(audit_tools.audit_tool("files", agent), ("OK", ""))
        self.assertEqual(audit_tools.audit_tool("screen", agent), ("OK", ""))

    def test_a_retired_name_audits_the_cluster_that_answers_it(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertEqual(audit_tools.audit_wiring(old, agent), ("OK", ""))

    def test_the_volume_and_media_dependency_probes_survive(self):
        # Both probes catch a pycaw or pyautogui API break that an attribute
        # check cannot see, so losing them would quietly weaken health.
        self.assertIn("set_volume", audit_tools.PROBES)
        self.assertIn("media_control", audit_tools.PROBES)


if __name__ == "__main__":
    unittest.main()
