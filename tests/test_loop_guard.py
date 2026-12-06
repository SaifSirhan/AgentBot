"""LoopGuard unit tests and AutonomousLoop integration tests.

Run: python -m unittest tests.test_loop_guard -v
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import tool_registry
from autonomous_loop import AutonomousLoop, ToolResult, Verification
from loop_guard import GuardVerdict, LoopGuard
from tool_registry import ToolRegistry, ToolSpec


def action(tool, **args):
    return json.dumps({"tool": tool, "args": args})


def polling_registry(*names):
    registry = ToolRegistry()
    for name in names:
        registry.register(ToolSpec(
            name=name,
            description=f"{name} polling tool.",
            input_schema={"type": "object"},
            effect_class="read_only",
            timeout=5,
            func=lambda value: "ok",
            is_polling=True,
        ))
    return registry


class LoopGuardTests(unittest.TestCase):
    def test_three_identical_outcomes_block_the_next_attempt(self):
        guard = LoopGuard()
        for _ in range(3):
            self.assertEqual(guard.check("flaky", "same input"), "PASS")
            guard.record("flaky", "same input", "same error")
        self.assertEqual(guard.check("flaky", "same input"), "BLOCK")

    def test_three_identical_inputs_block_even_when_outputs_differ(self):
        guard = LoopGuard()
        for index in range(3):
            self.assertEqual(guard.check("flaky", "same input"), "PASS")
            guard.record("flaky", "same input", f"error {index}")
        self.assertEqual(guard.check("flaky", "same input"), "BLOCK")

    def test_different_inputs_do_not_count_together(self):
        guard = LoopGuard()
        for value in ("a", "b", "c"):
            guard.check("flaky", value)
            guard.record("flaky", value, "same error")
        self.assertEqual(guard.check("flaky", "d"), "PASS")

    def test_alternating_pairs_block_the_proposed_sixth_action(self):
        guard = LoopGuard()
        for tool, value in (
                ("alpha", "1"), ("beta", "2"),
                ("alpha", "1"), ("beta", "2"),
                ("alpha", "1")):
            self.assertEqual(guard.check(tool, value), "PASS")
            guard.record(tool, value, "ok")

        self.assertEqual(guard.check("beta", "2"), "BLOCK")
        self.assertEqual(guard.check("gamma", "3"), "PASS")

    def test_five_consecutive_polling_calls_pass_and_the_sixth_blocks(self):
        registry = polling_registry("poll_tool")
        guard = LoopGuard(registry=registry)
        for _ in range(5):
            self.assertEqual(guard.check("poll_tool", "now"), "PASS")
            guard.record("poll_tool", "now", "same state")
        self.assertEqual(guard.check("poll_tool", "now"), "BLOCK")

    def test_other_work_resets_the_polling_streak(self):
        registry = polling_registry("poll_tool")
        guard = LoopGuard(registry=registry)
        for _ in range(5):
            guard.record("poll_tool", "now", "same state")
        guard.record("work", "1", "done")
        self.assertEqual(guard.check("poll_tool", "now"), "PASS")

    def test_identical_actions_leave_the_window_after_enough_other_work(self):
        guard = LoopGuard()
        for _ in range(3):
            guard.record("flaky", "same", "same error")
        self.assertEqual(guard.check("flaky", "same"), "BLOCK")
        for index in range(10):
            guard.check("work", index)
            guard.record("work", index, f"result {index}")
        self.assertEqual(guard.check("flaky", "same"), "PASS")

    def test_fourth_near_stationary_click_blocks(self):
        guard = LoopGuard()
        for x, y in ((920, 75), (920, 71), (914, 72)):
            self.assertEqual(
                guard.check("click_coordinates", f"{x},{y}"), "PASS")
            guard.record("click_coordinates", f"{x},{y}", "clicked")
        self.assertEqual(
            guard.check("click_coordinates", "915,70"), "BLOCK")

    def test_three_near_stationary_clicks_are_allowed(self):
        guard = LoopGuard()
        for x, y in ((920, 75), (920, 71)):
            guard.record("click_coordinates", f"{x},{y}", "clicked")
        self.assertEqual(
            guard.check("click_coordinates", "914,72"), "PASS")

    def test_clicks_moving_across_the_screen_do_not_block(self):
        guard = LoopGuard()
        for x in (100, 200, 300):
            self.assertEqual(
                guard.check("click_coordinates", f"{x},100"), "PASS")
            guard.record("click_coordinates", f"{x},100", "clicked")
        self.assertEqual(
            guard.check("click_coordinates", "400,100"), "PASS")

    def test_other_work_resets_the_click_streak(self):
        guard = LoopGuard()
        for x, y in ((920, 75), (920, 71), (914, 72)):
            guard.record("click_coordinates", f"{x},{y}", "clicked")
        guard.record("read_file", "notes.txt", "file contents")
        self.assertEqual(
            guard.check("click_coordinates", "915,70"), "PASS")

    def test_click_window_suffix_still_counts_as_the_same_spot(self):
        guard = LoopGuard()
        for value in ("920,75 | Stremio", "920,71 | Stremio",
                      "914,72 | Stremio"):
            guard.record("click_coordinates", value, "clicked")
        self.assertEqual(
            guard.check("click_coordinates", "915,70 | Stremio"), "BLOCK")

    def test_unparseable_click_input_does_not_crash(self):
        guard = LoopGuard()
        guard.record("click_coordinates", "center", "clicked")
        guard.record("click_coordinates", "left", "clicked")
        guard.record("click_coordinates", "top", "clicked")
        self.assertEqual(
            guard.check("click_coordinates", "anywhere"), "PASS")


def domain_schema(actions):
    return {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(actions)},
            "input": {"type": "string"},
        },
        "required": ["action", "input"],
        "additionalProperties": False,
    }


def domain_registry():
    """A collapsed read/write cluster plus a click/type cluster."""
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name="files",
        description="File domain.",
        input_schema=domain_schema(["read", "find", "write"]),
        effect_class="write",
        timeout=5,
        func=lambda value: "ok",
        action_effects={"read": "read_only", "find": "read_only",
                        "write": "write"},
        polling_actions=frozenset({"read", "find"}),
    ))
    registry.register(ToolSpec(
        name="input_control",
        description="Input domain.",
        input_schema=domain_schema(["click", "type"]),
        effect_class="system_control",
        timeout=5,
        func=lambda value: "ok",
        action_effects={"click": "system_control", "type": "system_control"},
    ))
    return registry


def domain_guard(**kwargs):
    return LoopGuard(registry=domain_registry(),
                     click_targets=(("input_control", "click"),), **kwargs)


def call(tool, action, value):
    return {"action": action, "input": value}


class ResolvedActionGuardTests(unittest.TestCase):
    """Phase 1 plumbing: the guard must see the action, not just the domain."""

    def test_three_identical_writes_block_the_next_attempt(self):
        guard = domain_guard()
        for _ in range(3):
            self.assertEqual(
                guard.check("files", call("files", "write", "a.txt")), "PASS")
            guard.record("files", call("files", "write", "a.txt"), "ok")
        self.assertEqual(
            guard.check("files", call("files", "write", "a.txt")), "BLOCK")

    def test_a_polling_action_keeps_its_five_call_allowance(self):
        guard = domain_guard()
        for _ in range(5):
            self.assertEqual(
                guard.check("files", call("files", "read", "a.txt")), "PASS")
            guard.record("files", call("files", "read", "a.txt"), "same")
        self.assertEqual(
            guard.check("files", call("files", "read", "a.txt")), "BLOCK")

    def test_the_same_input_under_different_actions_is_not_a_repeat(self):
        guard = domain_guard()
        for action in ("read", "write"):
            self.assertEqual(
                guard.check("files", call("files", action, "a.txt")), "PASS")
            guard.record("files", call("files", action, "a.txt"), "ok")
        for _ in range(2):
            self.assertEqual(
                guard.check("files", call("files", "write", "a.txt")), "PASS")
            guard.record("files", call("files", "write", "a.txt"), "ok")
        self.assertEqual(
            guard.check("files", call("files", "write", "a.txt")), "BLOCK")

    def test_two_polling_actions_do_not_share_one_streak(self):
        guard = domain_guard()
        for _ in range(5):
            for action in ("read", "find"):
                payload = call("files", action, "a.txt")
                self.assertEqual(guard.check("files", payload), "PASS")
                guard.record("files", payload, "same")

    def test_a_polling_action_does_not_exempt_its_siblings(self):
        guard = domain_guard()
        for _ in range(4):
            guard.record("files", call("files", "read", "a.txt"), "same")
        for _ in range(3):
            self.assertEqual(
                guard.check("files", call("files", "write", "a.txt")), "PASS")
            guard.record("files", call("files", "write", "a.txt"), "ok")
        self.assertEqual(
            guard.check("files", call("files", "write", "a.txt")), "BLOCK")

    def test_stationary_clicks_block_through_a_domain_tool(self):
        guard = domain_guard()
        for x, y in ((920, 75), (920, 71), (914, 72)):
            self.assertEqual(
                guard.check("input_control",
                            call("input_control", "click", f"{x},{y}")),
                "PASS")
            guard.record("input_control",
                         call("input_control", "click", f"{x},{y}"), "ok")
        self.assertEqual(
            guard.check("input_control",
                        call("input_control", "click", "915,70")), "BLOCK")

    def test_a_domain_tool_without_the_click_action_is_not_positional(self):
        guard = domain_guard()
        for index in range(4):
            payload = call("input_control", "type", f"{920 + index},75")
            self.assertEqual(
                guard.check("input_control", payload), "PASS")
            guard.record("input_control", payload, "ok")

    def test_the_legacy_click_tool_name_still_works_without_configuration(self):
        guard = domain_guard()
        for x, y in ((920, 75), (920, 71), (914, 72)):
            guard.record("click_coordinates", f"{x},{y}", "clicked")
        self.assertEqual(
            guard.check("click_coordinates", "915,70"), "BLOCK")

    def test_an_alias_and_a_direct_call_still_count_as_the_same_repeat(self):
        with mock.patch.dict(tool_registry.ALIASES,
                             {"write_note": ("files", "write")}):
            guard = domain_guard()
            legacy = {"tool": "write_note", "input": "a.txt"}
            direct = {"tool": "files", "action": "write", "input": "a.txt"}
            for call_action in (legacy, direct, legacy):
                name, payload = agent._guard_identity(call_action)
                self.assertEqual(guard.check(name, payload), "PASS")
                guard.record(name, payload, "ok")
            name, payload = agent._guard_identity(direct)
            self.assertEqual(guard.check(name, payload), "BLOCK")

    def test_batch_identity_includes_each_item_action(self):
        guard = domain_guard()
        reads = [{"tool": "files", "args": {"action": "read", "input": "a"}}]
        for _ in range(3):
            guard.record_batch(reads, [ToolResult(True, "ok")])
        writes = [{"tool": "files", "args": {"action": "write", "input": "a"}}]
        self.assertEqual(guard.check_batch(writes), GuardVerdict.PASS)

    def test_an_identical_batch_still_blocks(self):
        guard = domain_guard()
        writes = [{"tool": "files", "args": {"action": "write", "input": "a"}}]
        for _ in range(3):
            self.assertEqual(guard.check_batch(writes), GuardVerdict.PASS)
            guard.record_batch(writes, [ToolResult(True, "ok")])
        self.assertEqual(guard.check_batch(writes), GuardVerdict.BLOCK)


class GuardIdentityTests(unittest.TestCase):
    """The key the loop guard stores must be the call it will execute."""

    def test_a_collapsed_alias_and_a_direct_domain_call_agree(self):
        legacy = agent._guard_identity(
            {"tool": "read_file", "input": "a.txt"})
        direct = agent._guard_identity(
            {"tool": "files", "action": "read", "input": "a.txt"})
        self.assertEqual(legacy, direct)
        self.assertEqual(legacy[0], "files")

    def test_a_name_alias_canonicalizes_the_key(self):
        # `list_files` used to be this test's case and `get_status` was the last
        # name-to-name alias; both are cluster aliases now, so `remember_fact`
        # carries the shape: the key is the tool the name resolves to, and the
        # retired spelling shares it with the cluster spelling it aims at.
        retired = agent._guard_identity({"tool": "remember_fact", "input": "x"})
        self.assertEqual(retired, ("memory", {"action": "remember", "input": "x"}))
        self.assertEqual(retired, agent._guard_identity(
            {"tool": "memory", "action": "remember", "input": "x"}))

    def test_an_object_envelope_payload_carries_its_own_action(self):
        self.assertEqual(
            agent._guard_identity({
                "tool": "files",
                "input": {"action": "read", "input": "a.txt"}}),
            ("files", {"action": "read", "input": "a.txt"}))

    def test_a_plain_tool_call_keeps_its_string_input(self):
        # Carrier moved off `weather`, which is an object-envelope act now, and
        # onto `capability_health`, which roadmap §8 keeps standalone.
        self.assertEqual(
            agent._guard_identity({"tool": "capability_health", "input": "list"}),
            ("capability_health", "list"))

    def test_two_retired_names_of_one_cluster_stay_distinct(self):
        # The guard-level hazard the `info` collapse could have introduced for
        # free: `weather` and `air_quality` canonicalize to the same tool, so if
        # the key carried only the name, two different reads would read as a
        # repeated call and the loop would stop on the second one.
        weather = agent._guard_identity({"tool": "weather", "input": "KL"})
        air = agent._guard_identity({"tool": "air_quality", "input": "KL"})
        self.assertEqual(weather[0], air[0])
        self.assertNotEqual(weather, air)

    def test_two_actions_of_one_tool_with_one_input_stay_distinct(self):
        read = agent._guard_identity(
            {"tool": "files", "action": "read", "input": "a.txt"})
        write = agent._guard_identity(
            {"tool": "files", "action": "write", "input": "a.txt"})
        self.assertNotEqual(read, write)
        self.assertEqual(read[0], write[0])

    def test_batch_key_distinguishes_actions_with_identical_input(self):
        reads = agent._batch_guard_key(
            [{"tool": "files", "action": "read", "input": "a"}])
        writes = agent._batch_guard_key(
            [{"tool": "files", "action": "write", "input": "a"}])
        self.assertNotEqual(reads, writes)

    def test_batch_key_is_stable_for_the_same_call(self):
        action = [{"tool": "weather", "input": "a"},
                  {"tool": "news", "input": ""}]
        self.assertEqual(agent._batch_guard_key(action),
                         agent._batch_guard_key(list(action)))

    def test_batch_key_is_json_so_the_step_log_stays_readable(self):
        key = agent._batch_guard_key([{"tool": "weather", "input": "a"}])
        # `weather` is a retired spelling now, so the readable name in the key is
        # the cluster and the act rides in the payload — both still inside JSON,
        # which is what this leg is for.
        self.assertEqual(json.loads(key)[0][0], "info")
        self.assertEqual(json.loads(key)[0][1]["action"], "weather")


class LoopGuardLoopTests(unittest.TestCase):
    def make_loop(self, replies, execute, *, registry=None, max_steps=10,
                  wall_clock_timeout=300.0):
        prompts = []
        replies = iter(replies)

        def llm(messages):
            prompts.append(messages)
            return next(replies, "DONE")

        verify = mock.Mock(return_value=Verification(True, "Verified"))
        loop = AutonomousLoop(
            llm,
            execute,
            verify,
            lambda tool, args: True,
            {"flaky": "Flaky tool", "poll": "Polling tool", "work": "Work"},
            max_steps=max_steps,
            tool_registry=registry,
            wall_clock_timeout=wall_clock_timeout,
        )
        return loop, prompts, verify

    def test_repeated_identical_errors_block_the_fourth_call_and_fail(self):
        execute = mock.Mock(return_value=ToolResult(False, "same failure"))
        loop, prompts, verify = self.make_loop([action("flaky")] * 10, execute)

        result = loop.run("finish the task")

        self.assertEqual(execute.call_count, 3)
        self.assertEqual(result.status, "failed")
        self.assertIn("stuck in a loop", result.message)
        self.assertIn("flaky", result.message)
        self.assertEqual(verify.call_count, 0)
        self.assertTrue(any(
            "[GUARD]" in json.dumps(messages) for messages in prompts))

    def test_polling_tool_may_run_five_times_and_then_finish(self):
        registry = polling_registry("poll")
        execute = mock.Mock(return_value=ToolResult(True, "still waiting"))
        loop, prompts, verify = self.make_loop(
            [action("poll")] * 5 + ["DONE"], execute, registry=registry)

        result = loop.run("wait for the server")

        self.assertEqual(result.status, "success", result.message)
        self.assertEqual(execute.call_count, 5)
        self.assertEqual(verify.call_count, 1)
        self.assertFalse(any(
            "[GUARD]" in json.dumps(messages) for messages in prompts))

    def test_wall_clock_timeout_fails_the_loop(self):
        clock = {"now": 0.0}

        def llm(messages):
            clock["now"] = 301.0
            return action("work")

        execute = mock.Mock(return_value=ToolResult(True, "working"))
        loop = AutonomousLoop(
            llm,
            execute,
            mock.Mock(return_value=Verification(True, "Verified")),
            lambda tool, args: True,
            {"work": "Work"},
            max_steps=10,
            wall_clock_timeout=300.0,
        )
        with mock.patch(
                "autonomous_loop.time.monotonic",
                side_effect=lambda: clock["now"]):
            result = loop.run("do work")

        self.assertEqual(result.status, "failed")
        self.assertIn("timeout", result.message.lower())
        self.assertEqual(execute.call_count, 1)


class FastPathLoopGuardTests(unittest.TestCase):
    def setUp(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        for patcher in (
                mock.patch.object(agent, "_generate_skill_from_turn",
                                  return_value=""),
                mock.patch("rag_tool.search_documents", return_value=""),
                mock.patch.object(agent.verification_adapter, "build_engine",
                                  return_value=object()),
                mock.patch.object(agent.verification_adapter,
                                  "reply_is_supported", return_value=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_turn(self, actions, *, execute=None, fallback="Fallback reply"):
        actions = iter(actions)
        contexts = []

        def plan(_input, context):
            contexts.append(context)
            return next(actions)

        def execute_action(action):
            if execute is not None:
                return execute(action)
            return (f"AI: {action['input']}" if action["tool"] == "chat"
                    else f"result:{action['tool']}")

        with mock.patch.object(agent, "get_valid_action", side_effect=plan), \
                mock.patch.object(agent, "execute_tool",
                                  side_effect=execute_action) as executed, \
                mock.patch.object(agent, "ask_llm_direct",
                                  return_value=fallback):
            log = agent._run_agent_turn_impl("go", [])
        return log, executed, contexts

    def test_three_identical_calls_execute_and_the_fourth_is_blocked(self):
        repeated = ({"tool": "weather", "input": "same"}, None)
        log, executed, contexts = self.run_turn(
            [repeated] * 4 + [({"tool": "chat", "input": "done"}, None)])

        self.assertEqual(executed.call_count, 4)
        self.assertEqual(sum(
            call.args[0]["tool"] == "weather"
            for call in executed.call_args_list), 3)
        self.assertIn("[GUARD]", contexts[-1])
        self.assertIn("weather", contexts[-1])
        self.assertTrue(any("[GUARD]" in line for line in log))

    def test_three_guard_blocks_stop_the_turn(self):
        repeated = ({"tool": "weather", "input": "same"}, None)
        log, executed, contexts = self.run_turn([repeated] * 6)

        self.assertEqual(executed.call_count, 3)
        self.assertEqual(len(contexts), 6)
        self.assertIn("three times without a strategy change", "\n".join(log))
        self.assertIn("Fallback reply", "\n".join(log))

    def test_alternating_pair_blocks_the_sixth_action(self):
        steps = [
            ({"tool": "weather", "input": "a"}, None),
            ({"tool": "news", "input": "b"}, None),
        ] * 3 + [({"tool": "chat", "input": "done"}, None)]
        log, executed, contexts = self.run_turn(steps)

        self.assertEqual(executed.call_count, 6)
        self.assertEqual(sum(
            call.args[0]["tool"] in {"weather", "news"}
            for call in executed.call_args_list), 5)
        self.assertIn("[GUARD]", contexts[-1])
        self.assertTrue(any("[GUARD]" in line for line in log))

    def test_polling_tool_runs_five_times_and_the_sixth_is_blocked(self):
        repeated = ({"tool": "read_file", "input": "same.txt"}, None)
        log, executed, contexts = self.run_turn(
            [repeated] * 6 + [({"tool": "chat", "input": "done"}, None)])

        self.assertEqual(executed.call_count, 6)
        self.assertEqual(sum(
            call.args[0]["tool"] == "read_file"
            for call in executed.call_args_list), 5)
        self.assertIn("[GUARD]", contexts[-1])
        self.assertTrue(any("[GUARD]" in line for line in log))

    def test_stationary_click_cluster_blocks_the_fourth_click(self):
        steps = [
            ({"tool": "click_coordinates", "input": point}, None)
            for point in ("920,75", "920,71", "914,72", "915,70")
        ] + [({"tool": "chat", "input": "done"}, None)]
        log, executed, contexts = self.run_turn(steps)

        self.assertEqual(executed.call_count, 4)
        self.assertEqual(sum(
            call.args[0]["tool"] == "click_coordinates"
            for call in executed.call_args_list), 3)
        self.assertIn("[GUARD]", contexts[-1])
        self.assertTrue(any("[GUARD]" in line for line in log))

    def test_repeated_batches_execute_three_times_and_the_fourth_blocks(self):
        batch = [
            {"tool": "weather", "input": "a"},
            {"tool": "news", "input": "b"},
        ]
        steps = [(batch, None)] * 4 + [
            ({"tool": "chat", "input": "done"}, None)]

        with mock.patch.object(agent, "run_read_only_batch",
                               return_value=(["a", "b"], None)) as run_batch:
            log, executed, contexts = self.run_turn(steps)

        self.assertEqual(run_batch.call_count, 3)
        self.assertEqual(executed.call_count, 1)
        self.assertIn("[GUARD]", contexts[-1])
        self.assertTrue(any("[GUARD]" in line for line in log))

    def test_queued_actions_use_the_same_guard(self):
        steps = []
        for index in range(4):
            steps.append(({
                "tool": "weather",
                "input": f"main-{index}",
                "_queued_actions": [{"tool": "news", "input": "same"}],
            }, None))
        steps.append(({"tool": "chat", "input": "done"}, None))

        log, executed, contexts = self.run_turn(steps)
        news_calls = [
            call for call in executed.call_args_list
            if call.args[0]["tool"] == "news"
        ]

        self.assertEqual(len(news_calls), 3)
        self.assertEqual(executed.call_count, 8)
        self.assertIn("[GUARD]", contexts[-1])
        self.assertTrue(any("[GUARD]" in line for line in log))

    def test_screenshot_tools_remain_repeatable(self):
        for tool in ("screenshot_background", "analyze_screenshot"):
            with self.subTest(tool=tool):
                repeated = ({"tool": tool, "input": "same"}, None)
                log, executed, _contexts = self.run_turn(
                    [repeated] * 6 + [
                        ({"tool": "chat", "input": "done"}, None)])

                self.assertEqual(executed.call_count, 7)
                self.assertFalse(any("[GUARD]" in line for line in log))

    def test_request_tool_remains_exempt_from_the_guard(self):
        grant = ({"tool": "request_tool", "input": "type_text"}, None)
        log, executed, _contexts = self.run_turn(
            [grant] * 4 + [({"tool": "chat", "input": "done"}, None)])

        self.assertEqual(executed.call_count, 1)
        self.assertFalse(any("[GUARD]" in line for line in log))


if __name__ == "__main__":
    unittest.main()
