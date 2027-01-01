"""Execution-only AutonomousLoop integration tests.

Run: python -m unittest tests.test_autonomous_integration -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import tool_registry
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


class AutonomousClusterActionTests(unittest.TestCase):
    """How the engine answers a cluster call whose verb does not exist.

    The permission gate fails closed on an undeclared action, so the verb has to be
    settled before it gets there: a gate denial ends the task with
    "Permission denied for <tool>; no retry". That is what a guessed `screen[move]`
    did — it killed the turn and read to the operator as someone refusing a
    permission, when the only fault was an invented verb.
    """

    ACTIONS = ("list", "focus", "close", "move")

    def setUp(self):
        self.execute = mock.Mock(return_value="Moved window: Opera -> display 2")
        self.judge = mock.Mock()
        self.prompts = []

    def _desktop_spec(self):
        # A real spec, not a Mock: the check reads the schema's action enum and the
        # loop guard reads the effect map, and a Mock answers both as something
        # truthy — which would test the fake rather than the cluster.
        return tool_registry.ToolSpec(
            name="desktop",
            description="Windows on the desktop.",
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": list(self.ACTIONS)},
                    "input": {"type": "string"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
            effect_class="system_control",
            timeout=45,
            func=lambda *_: "ok",
            action_effects={name: "system_control" for name in self.ACTIONS},
        )

    def run_desktop_loop(self, reply, authorize=None):
        spec = self._desktop_spec()
        registry = mock.Mock()
        registry.get = lambda name: spec if name == "desktop" else None

        def llm(messages):
            self.prompts.append(list(messages))
            return reply

        loop = agent.autonomous_engine.AutonomousLoop(
            llm=llm,
            execute_tool=self.execute,
            verify_goal=self.judge,
            authorize=authorize or (lambda *_: True),
            tool_descriptions={"desktop": "Windows on the desktop."},
            tool_registry=registry,
            max_steps=2,
        )
        return loop.run("move opera to the second screen")

    def test_an_undeclared_verb_is_answered_with_the_verbs_that_exist(self):
        result = self.run_desktop_loop(
            '{"tool":"desktop","args":{"action":"teleport","input":"Opera | 2"}}')
        self.assertNotEqual(result.status, "denied")
        self.execute.assert_not_called()
        # The model was asked again, and the answer named every verb the cluster has.
        self.assertGreaterEqual(len(self.prompts), 2)
        seen = json.dumps(self.prompts[-1])
        self.assertIn("has no action 'teleport'", seen)
        for verb in self.ACTIONS:
            self.assertIn(verb, seen)

    def test_a_cluster_call_with_no_action_asks_for_one(self):
        # The envelope can arrive without a verb at all. That is a sentence to fix,
        # not a permission to refuse, and the wording must not read "no action None".
        result = self.run_desktop_loop(
            '{"tool":"desktop","args":{"input":"Opera"}}')
        self.assertNotEqual(result.status, "denied")
        self.execute.assert_not_called()
        seen = json.dumps(self.prompts[-1])
        self.assertIn("needs one of its actions", seen)
        self.assertNotIn("has no action None", seen)

    def test_a_declared_verb_reaches_the_gate_with_its_action(self):
        asked = []

        def authorize(tool, args):
            asked.append((tool, dict(args)))
            return True

        result = self.run_desktop_loop(
            '{"tool":"desktop","args":{"action":"move","input":"Opera | 2"}}',
            authorize=authorize)
        self.assertNotEqual(result.status, "denied")
        self.assertEqual(asked[0],
                         ("desktop", {"action": "move", "input": "Opera | 2"}))
        self.execute.assert_called()


class ChatPathClusterActionTests(unittest.TestCase):
    """The chat turn answers a guessed verb at the tool boundary, not a gate.

    `_run_agent_turn_impl` hands a tool call straight to `execute_tool`, so this
    path has no authorization step to deny it. The reply has to come from the
    cluster's own schema and read as a call the model can correct — the same verb
    must not produce "Permission denied ... no retry" here either.
    """

    def declared(self):
        return tuple(agent.TOOL_REGISTRY.get("desktop")._declared_actions())

    def refusal_for(self, verb):
        # The allowlist check runs first inside `execute_tool`; pinning it open
        # keeps this about the verb rather than about this process's turn context.
        with mock.patch.object(agent, "_tool_allowed", return_value=True):
            return agent.execute_tool(
                {"tool": "desktop", "input": {"action": verb, "title": "Opera"}})

    def test_an_undeclared_verb_returns_the_verbs_that_exist(self):
        declared = self.declared()
        guess = next(name for name in ("teleport", "resize", "shuffle")
                     if name not in declared)
        reply = self.refusal_for(guess)
        self.assertTrue(reply.startswith("ERROR: Invalid input for desktop"), reply)
        for verb in declared:
            self.assertIn(verb, reply)

    def test_a_wrong_verb_does_not_read_as_a_permission_denial(self):
        reply = self.refusal_for("teleport").lower()
        self.assertNotIn("permission denied", reply)
        self.assertNotIn("no retry", reply)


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


class MacroWiringTests(unittest.TestCase):
    """Roadmap Phase 14: a real `/task` success can become a replayable macro.

    The learner and the macro store were both correct and connected to each other,
    but no production turn called them, and the production dispatcher left
    `replay_args` empty, so a trace was unlearnable twice over. These legs drive
    the live `_run_autonomous_goal` path: the grant, the three input acts, DONE,
    the goal verdict, and then the consent ask.
    """

    CLICKS = [
        '{"tool":"request_tool","input":"input_control"}',
        '{"tool":"input_control","args":{"action":"click","input":"120,240"}}',
        '{"tool":"input_control","args":{"action":"type","input":"hello"}}',
        '{"tool":"input_control","args":{"action":"click","input":"16,40"}}',
    ]

    def setUp(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        for patcher in (
                mock.patch.object(agent, "GROUP_MODE", False),
                mock.patch("rag_tool.search_documents", return_value=""),
                mock.patch.object(agent, "_autonomous_native_reply",
                                  return_value=None),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / "macros"
        self.notes = []
        self.asked = []
        for patcher in (
                mock.patch.object(agent.macro_engine, "macros_dir",
                                  return_value=self.store),
                mock.patch.object(agent, "remember_fact",
                                  side_effect=self.notes.append),
                mock.patch.object(agent.kali_bus, "request_action_approval",
                                  side_effect=self.approve),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def approve(self, objective, actions, kind="action", timeout=120):
        self.asked.append({"objective": objective, "actions": actions,
                           "kind": kind, "timeout": timeout})
        return self.decision

    decision = True

    def turn(self, replies, goal="get the editor ready in the open window"):
        replies = iter(list(replies) + [
            "DONE", '{"goal_met":true,"reason":"the flow ran"}'])
        with mock.patch.object(agent, "ask_llm_direct",
                               side_effect=lambda _p: next(replies)),                 mock.patch.object(agent, "execute_tool", return_value="ok"):
            return agent._run_autonomous_goal(goal)

    def learnable(self):
        return self.turn(self.CLICKS)

    def recorded(self, step_log):
        return [line for line in step_log if "macro" in line.lower()]

    # ------------------------------------------------------------------
    # The dispatcher has to hand over what it can replay
    # ------------------------------------------------------------------
    def test_an_input_act_is_recorded_with_its_replay_arguments(self):
        seen = []

        def capture(goal, history):
            seen.append(list(history))
            return ""

        with mock.patch.object(agent, "_macro_learn_lines", side_effect=capture):
            self.learnable()
        self.assertEqual(len(seen), 1, seen)
        acts = [item for item in seen[0] if item.tool == "input_control"]
        self.assertEqual(len(acts), 3, [i.tool for i in seen[0]])
        self.assertEqual(acts[0].replay_args,
                         {"action": "click", "input": "120,240"})
        self.assertEqual(acts[1].replay_args,
                         {"action": "type", "input": "hello"})

    def test_a_non_input_act_still_records_no_replay_arguments(self):
        seen = []

        def capture(goal, history):
            seen.append(list(history))
            return ""

        replies = [
            '{"tool":"request_tool","input":"web"}',
            '{"tool":"web","args":{"action":"search","input":"deepseek"}}',
        ]
        with mock.patch.object(agent, "_macro_learn_lines", side_effect=capture):
            self.turn(replies)
        read = [i for i in seen[0] if i.tool == "web"]
        self.assertEqual(len(read), 1)
        self.assertIsNone(read[0].replay_args)

    # ------------------------------------------------------------------
    # The consent ask
    # ------------------------------------------------------------------
    def test_a_verified_flow_with_input_acts_asks_the_human(self):
        self.decision = False
        self.learnable()
        self.assertEqual(len(self.asked), 1, self.asked)
        self.assertEqual(self.asked[0]["kind"], "macro")

    def test_the_ask_names_the_label_and_shows_the_keystrokes(self):
        self.decision = False
        self.learnable()
        body = "\n".join(" ".join(row) for row in self.asked[0]["actions"])
        self.assertIn("hello", body)      # a stored type step is shown, not hidden
        self.assertIn("120,240", body)    # and so is where the click lands
        self.assertIn("get the editor ready", self.asked[0]["objective"])

    def test_a_research_only_success_never_opens_a_dialog(self):
        self.decision = False
        replies = [
            '{"tool":"request_tool","input":"web"}',
            '{"tool":"web","args":{"action":"search","input":"deepseek"}}',
            '{"tool":"web","args":{"action":"search","input":"kestrel"}}',
            '{"tool":"web","args":{"action":"search","input":"router"}}',
        ]
        step_log = self.turn(replies)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.notes, [])
        self.assertEqual(self.recorded(step_log), [])

    def test_a_flow_that_never_verified_never_opens_a_dialog(self):
        # Three replayable acts, so the only thing standing between this turn and a
        # consent dialog is the verdict: an unverified turn keeps no muscle memory.
        self.decision = False
        replies = iter(self.CLICKS + ['{"tool":"request_tool","input":"no_such_tool"}'])
        with mock.patch.object(agent, "ask_llm_direct",
                               side_effect=lambda _p: next(replies)), \
                mock.patch.object(agent, "execute_tool", return_value="ok"):
            step_log = agent._run_autonomous_goal("get the editor ready")
        joined = "\n".join(step_log)
        self.assertNotIn("Execution and goal checks passed", joined)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.notes, [])

    def test_recording_a_macro_never_replays_it(self):
        # Consent here is to *store* a flow. A recorder that also played it back
        # would move the user's mouse on the strength of a yes about a file.
        self.decision = True
        with mock.patch("os_control.click_coordinates") as click, \
                mock.patch("os_control.type_text") as typed, \
                mock.patch.object(agent.macro_engine, "run_macro") as play:
            self.learnable()
        click.assert_not_called()
        typed.assert_not_called()
        play.assert_not_called()

    # ------------------------------------------------------------------
    # What an approval buys
    # ------------------------------------------------------------------
    def test_an_approved_flow_lands_in_the_store_that_play_macro_reads(self):
        self.decision = True
        step_log = self.learnable()
        names = sorted(p.stem for p in self.store.glob("learned-*.json"))
        self.assertEqual(len(names), 1, sorted(p.name for p in self.store.glob("*.json")))
        steps = agent.macro_engine.load_macro(names[0], directory=self.store)
        self.assertEqual(steps, [
            {"action": "click", "x": 120, "y": 240},
            {"action": "type", "text": "hello"},
            {"action": "click", "x": 16, "y": 40},
        ])
        self.assertIn(names[0], "\n".join(step_log))

    def test_an_approved_flow_writes_one_durable_note(self):
        self.decision = True
        self.learnable()
        self.assertEqual(len(self.notes), 1, self.notes)
        self.assertIn("play_macro", self.notes[0])
        stems = [p.stem for p in self.store.glob("learned-*.json")]
        self.assertIn(stems[0], self.notes[0])

    def test_a_denied_ask_writes_no_file_and_keeps_no_note(self):
        self.decision = False
        step_log = self.learnable()
        self.assertFalse(self.store.exists() and any(self.store.glob("*.json")))
        self.assertEqual(self.notes, [])
        joined = "\n".join(step_log)
        self.assertNotIn("learned macro", joined.lower())

    def test_a_long_goal_becomes_a_bounded_legal_label(self):
        self.decision = True
        goal = "open the editor and " + "type the quarterly report " * 30
        self.turn(self.CLICKS, goal=goal)
        stems = [p.stem for p in self.store.glob("learned-*.json")]
        self.assertEqual(len(stems), 1, stems)
        self.assertIsNotNone(agent.macro_engine.MACRO_NAME_RE.fullmatch(stems[0]))
        self.assertLessEqual(len(stems[0]), 64)

    def test_a_recorder_crash_does_not_break_the_turn(self):
        self.decision = True
        with mock.patch.object(agent.autonomous_engine, "silent_learn_macro",
                               side_effect=OSError("disk gone")):
            step_log = self.learnable()
        joined = "\n".join(step_log)
        self.assertIn("the flow ran", joined)          # the real answer still lands
        self.assertIn("Could not record a macro", joined)
        self.assertEqual(self.notes, [])

    def test_a_successful_turn_offers_at_most_one_ask(self):
        self.decision = True
        self.learnable()
        self.assertEqual(len(self.asked), 1)


if __name__ == "__main__":
    unittest.main()
