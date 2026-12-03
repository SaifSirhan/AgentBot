"""Execution-only AutonomousLoop integration tests.

Run: python -m unittest tests.test_autonomous_integration -v
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
from autonomous_loop import RecordedAction


class AutonomousIntegrationTests(unittest.TestCase):
    def setUp(self):
        agent._clear_turn_route()
        agent._clear_copilot_runtime()
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_copilot_runtime)
        p = mock.patch.object(agent, "GROUP_MODE", False)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch("rag_tool.search_documents", return_value="")
        p.start()
        self.addCleanup(p.stop)
        # These tests drive the loop through the text protocol on purpose: they
        # assert engine semantics (grants, DONE checks, batching), not transport.
        p = mock.patch.object(agent, "_autonomous_native_reply",
                              return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def test_task_prefix_routes_to_the_autonomous_engine(self):
        with mock.patch.object(agent, "_run_autonomous_goal",
                               return_value=["ok"]) as run:
            self.assertEqual(agent.run_agent_turn("/task save hello", []), ["ok"])
        run.assert_called_once_with("save hello", on_step=None, stop_event=None,
                                    conversation_history=[], explicit_resume=True)

    def test_task_prefix_forwards_the_stop_event(self):
        import threading
        event = threading.Event()
        with mock.patch.object(agent, "_run_autonomous_goal",
                               return_value=["ok"]) as run:
            agent.run_agent_turn("/task save hello", [], stop_event=event)
        run.assert_called_once_with("save hello", on_step=None, stop_event=event,
                                    conversation_history=[], explicit_resume=True)

    def test_empty_task_goal_is_rejected(self):
        result = agent.run_agent_turn("/task", [])
        self.assertEqual(result, ["System: /task needs a goal."])

    def test_llm_adapter_coerces_input_to_args(self):
        with mock.patch.object(agent, "ask_llm_direct",
                               return_value='{"tool": "type_text", "input": "hi"}'):
            reply = agent._autonomous_llm([{"role": "user", "content": "next"}])
        self.assertEqual(json.loads(reply),
                         {"tool": "type_text", "args": {"input": "hi"}})

    def test_judge_fails_closed_without_history_or_json(self):
        self.assertFalse(agent._autonomous_judge("goal", ()).achieved)
        history = (RecordedAction(1, "type_text", True, "typed hello"),)
        with mock.patch.object(agent, "ask_llm_direct", return_value="not json"):
            self.assertFalse(agent._autonomous_judge("goal", history).achieved)
        with mock.patch.object(
                agent, "ask_llm_direct",
                return_value='{"goal_met": true, "reason": "typed hello"}'):
            verdict = agent._autonomous_judge("goal", history)
        self.assertTrue(verdict.achieved)
        self.assertEqual(verdict.evidence, "typed hello")

    def test_request_tool_is_granted_then_done_is_verified(self):
        replies = iter([
            '{"tool": "request_tool", "input": "type_text"}',
            '{"tool": "type_text", "args": {"input": "hello"}}',
            "DONE",
            '{"goal_met": true, "reason": "typed hello"}',
        ])
        calls = []

        def fake_execute(action):
            calls.append((action["tool"], action["input"]))
            return "typed hello"

        with mock.patch.object(agent, "ask_llm_direct",
                               side_effect=lambda _prompt: next(replies)), \
                mock.patch.object(agent, "execute_tool", side_effect=fake_execute):
            step_log = agent._run_autonomous_goal("watch a movie")

        self.assertIn(("type_text", "hello"), calls)
        joined = "\n".join(step_log)
        self.assertIn("Execution and goal checks passed", joined)
        self.assertIn("typed hello", joined)

    def test_group_mode_blocks_an_unsafe_requested_tool(self):
        replies = iter([
            '{"tool": "request_tool", "args": {"input": "read_file"}}',
            "DONE",
        ])
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "MAX_STEPS_PER_TURN", 2), \
                mock.patch.object(agent, "ask_llm_direct",
                                  side_effect=lambda _prompt: next(replies)):
            step_log = agent._run_autonomous_goal("read a file")
        joined = "\n".join(step_log)
        self.assertIn("blocked in group chats", joined)
        # Neither spelling may execute: the name the model wrote, that name with
        # the alias's action, and the cluster the dispatcher resolves it to.
        for head in ("read_file(autonomous)", "read_file[read](autonomous)",
                     "files[read](autonomous)"):
            self.assertNotIn(head, joined)

    def test_grant_refreshes_prompt_and_continues(self):
        replies = iter([
            '{"tool":"request_tool","input":" screenshot_background "}',
            '{"tool":"screenshot_background","input":""}',
            "DONE",
            '{"goal_met":true,"reason":"captured screen"}',
        ])
        prompts = []

        def llm(prompt):
            prompts.append(prompt)
            return next(replies)

        with mock.patch.object(agent, "ask_llm_direct", side_effect=llm), \
                mock.patch.object(agent, "execute_tool", return_value="captured screen") as execute:
            step_log = agent._run_autonomous_goal("check my battery health")
        for prompt in prompts[:2]:
            system = prompt.split("\n\nUSER:", 1)[0]
            catalog = json.loads(system.split("Allowed tools: ", 1)[1])
            # Granting a retired name refreshes the prompt with the cluster that
            # owns it, never with the retired name itself.
            self.assertIn("screen", catalog)
            self.assertNotIn("screenshot_background", catalog)
        execute.assert_called_once_with({"tool": "screenshot_background", "input": ""})
        self.assertIn("Execution and goal checks passed", "\n".join(step_log))

    def test_done_after_grant_does_not_verify_or_finish_the_goal(self):
        replies = iter([
            '{"tool":"request_tool","input":"screenshot_background"}',
            "DONE",
            '{"tool":"screenshot_background","input":""}',
            "DONE",
        ])
        with mock.patch.object(agent, "ask_llm_direct", side_effect=lambda _: next(replies)), \
                mock.patch.object(agent, "execute_tool", return_value="captured screen") as execute, \
                mock.patch.object(agent, "_autonomous_judge", return_value=
                                  agent.autonomous_engine.Verification(True, "captured screen")) as judge:
            step_log = agent._run_autonomous_goal("check my battery health")
        execute.assert_called_once()
        judge.assert_called_once()
        self.assertIn("Execution and goal checks passed", "\n".join(step_log))

    def test_delegation_requires_a_terminal_observation_before_done(self):
        """Retargeted onto the engine: the agent wiring no longer carries it.

        Ruling OQ16 made ``delegation_tool`` opt-in and
        ``agent._run_autonomous_goal`` does not pass it, so the NEXT-REQUIRED-STEP
        nudge is unreachable through the agent wiring (recorded as a finding).
        The property this case exists for -- a delegation is not done until a
        probe carries a success marker -- is engine semantics, so it is pinned at
        the engine, which is where the surviving surface expresses it. The
        ``prompt``/``goal`` aliasing assertion that used to sit here was dropped
        per the brief: ``delegate_task`` takes one object, and object-input
        preservation is owned by ``tests/test_task_tools.py``.
        """
        replies = iter([
            '{"tool":"delegate_task","args":'
            '{"task_title":"Build a todo app","goal":"Server running"}}',
            "DONE",
            '{"tool":"screen","args":'
            '{"action":"analyze","input":"Does the terminal say '
            'Server running?"}}',
            "DONE",
        ])
        prompts = []
        calls = []

        def llm(prompt):
            # The engine hands llm a messages array, not the flattened string
            # ask_llm_direct used to receive; join so the nudge is searchable.
            prompts.append("\n".join(message["content"] for message in prompt))
            return next(replies)

        def execute(tool, args, stop_event):
            calls.append((tool, args))
            if tool == "delegate_task":
                return agent.autonomous_engine.ToolResult(
                    True, "Delegated task to a headless Qoder run. "
                    "The run is under way on its own thread.")
            return agent.autonomous_engine.ToolResult(
                True, "Server running on http://127.0.0.1:5000")

        loop = agent.autonomous_engine.AutonomousLoop(
            llm=llm,
            execute_tool=execute,
            verify_goal=lambda goal, history: agent.autonomous_engine.Verification(
                True, "Server running"),
            authorize=lambda *_: True,
            tool_descriptions={
                "delegate_task": 'args: {"task_title": string, "goal": string}',
                "screen": 'args: {"action": string, "input": string}',
            },
            delegation_tool="delegate_task",
            max_steps=5,
        )
        result = loop.run("build a localhost server for a todo app")

        self.assertEqual(
            [tool for tool, _args in calls], ["delegate_task", "screen"])
        self.assertIn("NEXT REQUIRED STEP", prompts[1])
        # The nudge must name a tool the catalog actually advertises: a retired
        # spelling here would send the loop after a name it no longer declares.
        self.assertIn('"action": "analyze"', prompts[1])
        self.assertNotIn("analyze_screenshot", prompts[1])
        self.assertEqual(result.status, "success")

    def test_failed_delegation_cannot_reach_verification(self):
        # Same retarget as the case above: through the agent wiring this now
        # passes only because the tool is denied, which would make it assert
        # nothing about a *failed delegation*. On the engine the failure is
        # real: the run reports ok=False and the judge is never consulted.
        replies = iter([
            '{"tool":"delegate_task","args":'
            '{"task_title":"Build a todo app","goal":"Server running"}}',
            "DONE",
        ])
        judge = mock.Mock(return_value=agent.autonomous_engine.Verification(
            True, "Server running"))

        def execute(tool, args, stop_event):
            return agent.autonomous_engine.ToolResult(
                False, "ABORTED: kill switch is latched")

        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: next(replies),
            execute_tool=execute,
            verify_goal=judge,
            authorize=lambda *_: True,
            tool_descriptions={
                "delegate_task": 'args: {"task_title": string, "goal": string}',
            },
            delegation_tool="delegate_task",
            max_steps=2,
        )
        result = loop.run("build a localhost server for a todo app")

        judge.assert_not_called()
        self.assertNotEqual(result.status, "success")

    def test_probe_text_without_success_marker_keeps_delegation_pending(self):
        replies = iter([
            '{"tool":"delegate_task","args":'
            '{"task_title":"Build a todo app","goal":"Server running"}}',
            '{"tool":"analyze_screenshot","args":{"input":"Qoder IDE|status"}}',
            "DONE",
            '{"tool":"analyze_screenshot","args":{"input":"Qoder IDE|status"}}',
            "DONE",
        ])
        outcomes = iter([
            agent.autonomous_engine.ToolResult(
                True, "Delegated task to a headless Qoder run. "
                "The run is under way on its own thread."),
            agent.autonomous_engine.ToolResult(
                True, "Error: port 5000 is already in use"),
            agent.autonomous_engine.ToolResult(
                True, "Server running on http://127.0.0.1:5000"),
        ])

        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: next(replies),
            execute_tool=lambda tool, args, stop: next(outcomes),
            verify_goal=lambda goal, history: agent.autonomous_engine.Verification(
                True, "Server running"),
            authorize=lambda *_: True,
            tool_descriptions={
                "delegate_task": 'args: {"task_title": string, "goal": string}',
                "analyze_screenshot": 'args: {"input": string}',
            },
            # Ruling OQ16 made the gate opt-in, so a loop that wants the
            # pending-until-proven behaviour has to name the tool.
            delegation_tool="delegate_task",
            max_steps=5,
        )
        result = loop.run("build a todo app")

        self.assertEqual(result.status, "success")
        self.assertEqual(
            [item.tool for item in result.history],
            ["delegate_task", "analyze_screenshot", "analyze_screenshot"])
        self.assertEqual(result.steps, 5)

    def test_failed_probe_keeps_delegation_pending(self):
        replies = iter([
            '{"tool":"delegate_task","args":'
            '{"task_title":"Build a todo app","goal":"Server running"}}',
            '{"tool":"analyze_screenshot","args":{"input":"Qoder IDE|status"}}',
            "DONE",
            '{"tool":"analyze_screenshot","args":{"input":"Qoder IDE|status"}}',
            "DONE",
        ])
        outcomes = iter([
            agent.autonomous_engine.ToolResult(
                True, "Delegated task to a headless Qoder run. "
                "The run is under way on its own thread."),
            agent.autonomous_engine.ToolResult(
                False, "ERROR: vision failed"),
            agent.autonomous_engine.ToolResult(
                True, "Server running on http://127.0.0.1:5000"),
        ])

        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: next(replies),
            execute_tool=lambda tool, args, stop: next(outcomes),
            verify_goal=lambda goal, history: agent.autonomous_engine.Verification(
                True, "Server running"),
            authorize=lambda *_: True,
            tool_descriptions={
                "delegate_task": 'args: {"task_title": string, "goal": string}',
                "analyze_screenshot": 'args: {"input": string}',
            },
            delegation_tool="delegate_task",
            max_steps=5,
        )
        result = loop.run("build a todo app")

        self.assertEqual(result.status, "success")
        self.assertEqual(
            [item.tool for item in result.history],
            ["delegate_task", "analyze_screenshot", "analyze_screenshot"])
        self.assertEqual(result.steps, 5)

    def test_grant_followed_by_failed_action_cannot_reach_verification(self):
        replies = iter([
            '{"tool":"request_tool","input":"check_battery_health"}',
            '{"tool":"check_battery_health","input":""}',
            "DONE",
        ])
        with mock.patch.object(agent, "MAX_STEPS_PER_TURN", 3), \
                mock.patch.object(agent, "ask_llm_direct", side_effect=lambda _: next(replies)), \
                mock.patch.object(agent, "execute_tool", return_value="ERROR: powercfg failed"), \
                mock.patch.object(agent, "_autonomous_judge", return_value=
                                  agent.autonomous_engine.Verification(True, "incorrect")) as judge:
            step_log = agent._run_autonomous_goal("check battery health")
        judge.assert_not_called()
        self.assertNotIn("Execution and goal checks passed", "\n".join(step_log))

    def test_judge_does_not_count_grants_as_successful_work(self):
        history = (
            RecordedAction(1, "request_tool", True, "Tool enabled"),
            RecordedAction(2, "check_battery_health", False, "ERROR: powercfg failed"),
        )
        with mock.patch.object(agent, "ask_llm_direct", return_value=
                               '{"goal_met":true,"reason":"incorrect"}') as llm:
            verdict = agent._autonomous_judge("check battery health", history)
        self.assertFalse(verdict.achieved)
        llm.assert_not_called()

    def test_judge_requires_terminal_evidence_after_delegation(self):
        history = (
            RecordedAction(1, "delegate_task", True,
                           "Delegated to a headless Qoder run."),
            RecordedAction(2, "screen", True,
                           "Qoder is still building.",
                           arguments={"action": "analyze"}),
        )
        with mock.patch.object(
                agent, "ask_llm_direct",
                return_value='{"goal_met":false,"reason":"still building"}') as llm:
            verdict = agent._autonomous_judge("build a server", history)

        llm.assert_not_called()
        self.assertIn("Server running", verdict.evidence)
        self.assertIn("Build successful", verdict.evidence)
        self.assertFalse(verdict.achieved)

    def test_unrequestable_tool_reports_exact_error_without_json(self):
        with mock.patch.object(agent, "ask_llm_direct", return_value=
                               '{"tool":"request_tool","input":"no_such_tool"}') as llm, \
                mock.patch.object(agent, "execute_tool") as execute:
            step_log = agent._run_autonomous_goal("check battery health")
        self.assertEqual(llm.call_count, 1)
        execute.assert_not_called()
        self.assertIn("Cannot add unknown tool 'no_such_tool'.", step_log[-1])
        self.assertNotIn('{"tool":', step_log[-1])

    def test_llm_failure_is_reported_not_retried_forever(self):
        with mock.patch.object(agent, "ask_llm_direct",
                               return_value="Error: provider down"):
            step_log = agent._run_autonomous_goal("do the task")
        self.assertIn("LLM failed", "\n".join(step_log))

    def test_autonomous_spec_advertises_string_input_only(self):
        """Advertising "string or object" is what made the model send a dict to
        a tool that parses "title|question"."""
        spec = agent._autonomous_tool_spec("focus_window")
        self.assertIn('args: {"input": string}', spec)
        self.assertNotIn("or object", spec)

    def test_screen_copilot_spec_advertises_target_and_goal(self):
        spec = agent._autonomous_tool_spec("screen_copilot")
        self.assertIn('args: {"target": string, "goal": string}', spec)
        self.assertNotIn('args: {"input": string}', spec)

    def test_autonomous_screen_copilot_preserves_structured_args(self):
        payload = {"target": "Notepad", "goal": "Open the file menu"}
        replies = iter([
            json.dumps({"tool": "screen_copilot", "args": payload}),
            "DONE",
        ])
        calls = []

        def fake_execute(action):
            calls.append(action)
            return ("Screen Copilot status: completed\n"
                    "Summary: The approved plan finished.\n"
                    "Actions completed: 1\n"
                    "Observed UI change: unknown")

        agent._set_copilot_runtime(approval_handler=mock.Mock())
        with mock.patch.object(agent, "ask_llm_direct",
                               side_effect=lambda _prompt: next(replies)), \
                mock.patch.object(agent, "execute_tool", side_effect=fake_execute):
            step_log = agent._run_autonomous_goal(
                "control the open Notepad window")

        self.assertEqual(calls, [{"tool": "screen_copilot", "input": payload}])
        self.assertIn("Screen Copilot status: completed", "\n".join(step_log))

    def test_autonomous_screen_copilot_terminal_error_cannot_reach_judge(self):
        payload = {"target": "Notepad", "goal": "Open the file menu"}
        replies = iter([
            json.dumps({"tool": "screen_copilot", "args": payload}),
            "DONE",
        ])
        agent._set_copilot_runtime(approval_handler=mock.Mock())
        with mock.patch.object(agent, "ask_llm_direct",
                               side_effect=lambda _prompt: next(replies)), \
                mock.patch.object(agent, "execute_tool", return_value=
                                  "ERROR: Screen Copilot ended with status 'failed'."), \
                mock.patch.object(agent, "_autonomous_judge") as judge:
            step_log = agent._run_autonomous_goal(
                "control the open Notepad window")

        judge.assert_not_called()
        self.assertNotIn("Execution and goal checks passed", "\n".join(step_log))

    def test_screen_copilot_is_not_explicitly_required_without_a_bridge(self):
        self.assertNotIn(
            "screen_copilot",
            agent._explicit_autonomous_tools("use screen_copilot in Notepad"))
        agent._set_copilot_runtime(approval_handler=mock.Mock())
        self.assertIn(
            "screen_copilot",
            agent._explicit_autonomous_tools("use screen_copilot in Notepad"))


class AutonomousPermissionTests(unittest.TestCase):
    def run_loop(self, reply, *, tools=None, authorize=None, execute=None):
        self.execute = execute or mock.Mock()
        self.judge = mock.Mock()
        loop = agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: reply,
            execute_tool=self.execute,
            verify_goal=self.judge,
            authorize=authorize or (lambda *_: True),
            tool_descriptions=tools or {"read_file": "Read a file"},
            max_steps=2,
        )
        return loop.run("read a file")

    def test_missing_tool_without_request_mechanism_reports_its_name(self):
        result = self.run_loop('{"tool":"no_such_tool","args":{}}')
        self.assertEqual(result.status, "error")
        self.assertIn("no_such_tool", result.message)
        self.assertIn("request_tool", result.message)
        self.execute.assert_not_called()

    def test_actual_authorization_denial_still_stops_without_retry(self):
        result = self.run_loop('{"tool":"read_file","args":{}}',
                               authorize=lambda *_: False)
        self.assertEqual(result.status, "denied")
        self.assertEqual(result.steps, 1)
        self.execute.assert_not_called()
        self.judge.assert_not_called()

    def test_dispatcher_denial_reports_exact_reason_without_retry(self):
        result = self.run_loop('{"tool":"read_file","args":{}}',
                               execute=mock.Mock(side_effect=PermissionError("Policy blocked private folder")))
        self.assertEqual(result.status, "denied")
        self.assertEqual(result.steps, 1)
        self.assertIn("Policy blocked private folder", result.message)
        self.execute.assert_called_once()

    def test_failed_request_reports_dispatcher_exception(self):
        result = self.run_loop('{"tool":"request_tool","args":{"input":"read_file"}}',
                               tools={"request_tool": "Request a tool"},
                               execute=mock.Mock(side_effect=RuntimeError("Tool registry unavailable")))
        self.assertEqual(result.status, "error")
        self.assertEqual(result.steps, 1)
        self.assertIn("Tool registry unavailable", result.message)


class AutoRoutingTests(unittest.TestCase):
    def setUp(self):
        agent._clear_turn_route()
        agent._clear_copilot_runtime()
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_copilot_runtime)
        p = mock.patch.object(agent, "GROUP_MODE", False)
        p.start()
        self.addCleanup(p.stop)

        # These tests drive the loop through the text protocol on purpose: they
        # assert engine semantics (grants, DONE checks, batching), not transport.
        p = mock.patch.object(agent, "_autonomous_native_reply",
                              return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def test_complex_request_auto_routes(self):
        with mock.patch.object(
                agent, "_run_autonomous_goal",
                return_value=["AUTO"]) as auto:
            result = agent._auto_route_complex_request(
                "install the adb driver")
        self.assertEqual(result, ["AUTO"])
        auto.assert_called_once_with(
            "install the adb driver", on_step=None, stop_event=None,
            conversation_history=None)

    def test_simple_and_conversational_requests_do_not_auto_route(self):
        for request in ("hello", "open notepad", "what's the weather"):
            with mock.patch.object(agent, "_run_autonomous_goal") as auto:
                self.assertIsNone(
                    agent._auto_route_complex_request(request), request)
            auto.assert_not_called()

    def test_slash_commands_and_group_mode_do_not_auto_route(self):
        with mock.patch.object(agent, "_run_autonomous_goal") as auto:
            self.assertIsNone(
                agent._auto_route_complex_request("/task install X"))
            with mock.patch.object(agent, "GROUP_MODE", True):
                self.assertIsNone(
                    agent._auto_route_complex_request("install X"))
        auto.assert_not_called()

    def test_run_agent_turn_auto_routes_complex_requests(self):
        with mock.patch.object(
                agent, "_run_autonomous_goal",
                return_value=["AUTO"]) as auto, \
                mock.patch.object(
                    agent, "_run_agent_turn_impl",
                    return_value=["FAST"]) as fast:
            result = agent.run_agent_turn("install the adb driver")
        self.assertEqual(result, ["AUTO"])
        # Auto-routing keeps its legacy strict resume rule; only /task is explicit.
        auto.assert_called_once_with(
            "install the adb driver", on_step=None, stop_event=None,
            conversation_history=[])
        fast.assert_not_called()

    def test_run_agent_turn_keeps_simple_requests_fast(self):
        with mock.patch.dict(sys.modules, {"evals": mock.Mock()}), \
                mock.patch.object(agent, "_run_autonomous_goal") as auto, \
                mock.patch.object(
                    agent, "_run_agent_turn_impl",
                    return_value=["FAST"]) as fast:
            result = agent.run_agent_turn("hello")
        self.assertEqual(result, ["FAST"])
        auto.assert_not_called()
        fast.assert_called_once()

    def test_task_prefix_wins_over_auto_routing(self):
        with mock.patch.object(
                agent, "_run_autonomous_goal",
                return_value=["AUTO"]) as auto:
            result = agent.run_agent_turn("/task install the adb driver")
        self.assertEqual(result, ["AUTO"])
        auto.assert_called_once_with(
            "install the adb driver", on_step=None, stop_event=None,
            conversation_history=[], explicit_resume=True)

    def test_group_mode_kwarg_skips_auto_routing(self):
        with mock.patch.dict(sys.modules, {"evals": mock.Mock()}), \
                mock.patch.object(agent, "_run_autonomous_goal") as auto, \
                mock.patch.object(
                    agent, "_run_agent_turn_impl",
                    return_value=["FAST"]) as fast:
            result = agent.run_agent_turn(
                "install the adb driver", group_mode=True)
        self.assertEqual(result, ["FAST"])
        auto.assert_not_called()
        fast.assert_called_once()

    def test_auto_routed_turn_skips_eval_trace(self):
        fake_evals = mock.Mock()
        with mock.patch.dict(sys.modules, {"evals": fake_evals}), \
                mock.patch.object(
                    agent, "_run_autonomous_goal",
                    return_value=["AUTO"]):
            agent.run_agent_turn("install the adb driver")
        fake_evals.record_trace.assert_not_called()

    def test_read_only_events_do_not_auto_route(self):
        with mock.patch.object(
                agent, "_run_read_only_event",
                return_value=["EVENT"]) as event, \
                mock.patch.object(agent, "_run_autonomous_goal") as auto:
            result = agent.run_agent_turn(
                "install the adb driver", read_only=True, group_mode=False)
        self.assertEqual(result, ["EVENT"])
        event.assert_called_once_with(
            "install the adb driver", None, None)
        auto.assert_not_called()


if __name__ == "__main__":
    unittest.main()
