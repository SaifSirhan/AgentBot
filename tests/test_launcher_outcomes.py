"""Launcher contracts without importing agent or touching host launch/mood state."""
import ast
import importlib
import ntpath
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
TREE = ast.parse((ROOT / "agent.py").read_text(encoding="utf-8"))


def extract(name, namespace):
    node = next(n for n in ast.walk(TREE)
                if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]),
                 str(ROOT / "agent.py"), "exec"), namespace)
    return namespace[name]


def outcome_api():
    return importlib.import_module("tool_outcome")


def outcome_globals():
    api = outcome_api()
    return {"ToolOutcome": api.ToolOutcome,
            "render_tool_output": api.render_tool_output}


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "_clean_app_query": lambda name: name.strip().lower(),
            "KNOWN_WEB_APPS": {"gmail": "https://mail.google.com"},
            "open_website": Mock(return_value="Opened in default browser: Gmail"),
            "_shell_open": Mock(return_value=False),
            "_launch_app_path": Mock(return_value=False),
            "_roblox_launch_candidates": Mock(return_value=[]),
            "_start_menu_candidates": Mock(return_value=[]),
            "_registry_app_path_candidates": Mock(return_value=[]),
            "shutil": SimpleNamespace(which=Mock(return_value=None)),
            "os": SimpleNamespace(
                environ={}, path=SimpleNamespace(join=ntpath.join,
                                                 exists=Mock(return_value=False))),
            "print": Mock(),
            **outcome_globals(),
        }
        self.launch = extract("open_app", self.env)

    def assert_outcome(self, result, state):
        self.assertEqual(getattr(result, "state", None), state, repr(result))
        self.assertEqual(result.completed, state == "done")
        self.assertIn(f"[Tool outcome: {state}]", str(result))
        if state == "unverified":
            self.assertIn("opening has not been verified", result.message)
            self.assertNotIn("Opened", result.message)

    def test_native_acceptance_is_not_completion(self):
        self.env["_shell_open"].return_value = True
        self.assert_outcome(self.launch("Paint"), "unverified")
        self.env["_shell_open"].assert_called_once_with("Paint")

    def test_settings_acceptance_is_not_completion(self):
        for name, uri in (("bluetooth", "ms-settings:bluetooth"),
                          ("wifi", "ms-settings:network-wifi"),
                          ("wi-fi", "ms-settings:network-wifi"),
                          ("settings", "ms-settings:")):
            with self.subTest(name=name):
                self.env["_shell_open"].reset_mock()
                self.env["_shell_open"].return_value = True
                self.assert_outcome(self.launch(name), "unverified")
                self.env["_shell_open"].assert_called_once_with(uri)

    def test_app_path_acceptance_is_not_completion(self):
        cases = (
            ("roblox", "_roblox_launch_candidates", "C:/fake/RobloxPlayer.exe"),
            ("widget", "_start_menu_candidates", "C:/fake/Widget.lnk"),
            ("widget", "_registry_app_path_candidates", "C:/fake/Widget.exe"),
        )
        for name, source, path in cases:
            with self.subTest(source=source):
                self.setUp()
                self.env[source].return_value = [path]
                self.env["_launch_app_path"].return_value = True
                self.assert_outcome(self.launch(name), "unverified")
                self.env["_launch_app_path"].assert_called_once_with(path)

    def test_explicit_builtin_and_path_acceptance_is_not_completion(self):
        for name, command in (("telegram", None), ("chrome", "chrome"),
                              ("notepad", "notepad.exe"),
                              ("widget", "widget"), ("widget", "widget.exe")):
            with self.subTest(name=name, command=command):
                self.setUp()
                self.env["shutil"].which.side_effect = (
                    lambda value: "C:/fake/app.exe" if value == command else None)
                self.env["os"].path.exists.return_value = True
                self.env["_launch_app_path"].return_value = True
                self.assert_outcome(self.launch(name), "unverified")
                expected = ("Telegram Desktop\\Telegram.exe" if name == "telegram"
                            else "C:/fake/app.exe")
                self.env["_launch_app_path"].assert_called_once_with(expected)

    def test_website_opened_string_is_not_evidence(self):
        self.assert_outcome(self.launch("gmail"), "unverified")
        self.env["open_website"].assert_called_once_with("https://mail.google.com")
        self.env["_shell_open"].assert_not_called()

    def test_explicit_website_request_failure_is_failed(self):
        self.env["open_website"].return_value = "ERROR: could not open Gmail: rejected"
        self.assert_outcome(self.launch("gmail"), "failed")

    def test_ambiguous_website_error_is_unverified(self):
        self.env["open_website"].return_value = "ERROR: timeout while checking browser"
        self.assert_outcome(self.launch("gmail"), "unverified")

    def test_website_exception_is_unverified(self):
        self.env["open_website"].side_effect = RuntimeError("response lost")
        self.assert_outcome(self.launch("gmail"), "unverified")

    def test_missing_app_is_failed_without_path_execution(self):
        self.assert_outcome(self.launch("missing-app"), "failed")
        self.env["_launch_app_path"].assert_not_called()

    def test_exception_after_attempt_is_not_proof_of_failure(self):
        self.env["_shell_open"].side_effect = RuntimeError("response lost")
        self.assert_outcome(self.launch("Paint"), "unverified")
        self.env["_shell_open"].assert_called_once_with("Paint")


class MoodTests(unittest.TestCase):
    def setUp(self):
        self.mood = {"frustration": 2, "success_streak": 3}
        self.env = {"MOOD_LOCK": threading.Lock(), "MOOD_MAX": 10,
                    "load_mood": Mock(side_effect=lambda: dict(self.mood)),
                    "save_mood": Mock(), **outcome_globals()}
        self.note = extract("note_tool_result", self.env)

    def test_legacy_success_keeps_counter_behavior(self):
        self.assertEqual(self.note("Opened Paint."),
                         {"frustration": 0, "success_streak": 4})
        self.env["save_mood"].assert_called_once()

    def test_legacy_error_keeps_counter_behavior(self):
        self.assertEqual(self.note("  ERROR: rejected"),
                         {"frustration": 3, "success_streak": 3})
        self.env["save_mood"].assert_called_once()

    def test_unverified_neither_changes_counters_nor_writes_mood(self):
        api = outcome_api()
        self.assertEqual(self.note(api.ToolOutcome("unverified", "Launch requested")),
                         self.mood)
        self.env["save_mood"].assert_not_called()

    def test_done_uses_success_behavior_even_with_error_text(self):
        api = outcome_api()
        self.assertEqual(self.note(api.ToolOutcome("done", "ERROR: irrelevant text", ("Checked test fixture",))),
                         {"frustration": 0, "success_streak": 4})
        self.env["save_mood"].assert_called_once()

    def test_failed_uses_failure_behavior_without_error_prefix(self):
        api = outcome_api()
        self.assertEqual(self.note(api.ToolOutcome("failed", "Request rejected")),
                         {"frustration": 3, "success_streak": 3})
        self.env["save_mood"].assert_called_once()


class AutonomousTests(unittest.TestCase):
    def setUp(self):
        self.env = {
            "_tool_allowed": lambda tool: True,
            "_grant_requested_tool": lambda name: (True, "Granted"),
            "TOOL_REGISTRY": {},
            "copilot_tool": SimpleNamespace(SCREEN_COPILOT_TOOL="screen_copilot"),
            "verifier": SimpleNamespace(before_tool=Mock()),
            "execute_tool": Mock(),
            # Nothing is granted from the catalog here; the three-call budget is
            # pinned by tests/test_mcp_cluster.py.
            "_mcp_granted": lambda: set(),
            "macro_engine": importlib.import_module("macro_engine"),
            "autonomous_engine": SimpleNamespace(
                ToolResult=lambda ok, observation, replay_args=None: SimpleNamespace(
                    ok=ok, observation=observation, replay_args=replay_args)),
            **outcome_globals(),
        }
        self.execute = extract("_execute", self.env)
        extract("_macro_replay_args", self.env)

    def run_output(self, output, tool="apps"):
        self.env["execute_tool"].return_value = output
        return self.execute(tool, {"input": "Paint"}, threading.Event())

    def test_typed_status_controls_success_before_rendering(self):
        api = outcome_api()
        for state, message, expected in (("done", "ERROR: text is not status", True),
                                         ("unverified", "Launch requested", False),
                                         ("failed", "Request rejected", False)):
            with self.subTest(state=state):
                output = api.ToolOutcome(state, message, ("Checked test fixture",) if state == "done" else ())
                result = self.run_output(output)
                self.assertIs(result.ok, expected)
                self.assertEqual(result.observation, f"[Tool outcome: {state}] {message}")

    def test_legacy_and_copilot_behavior_unchanged(self):
        for text, tool, expected in (("Opened Paint", "apps", True),
                                      (" ERROR: rejected", "apps", False),
                                      ("Aborted: stop", "apps", False),
                                      ("Cancelled: stop", "apps", False),
                                      ("Canceled: stop", "apps", False),
                                      ("", "apps", False),
                                      ("working", "screen_copilot", False),
                                      ("Screen Copilot status: completed", "screen_copilot", True)):
            with self.subTest(text=text, tool=tool):
                result = self.run_output(text, tool)
                self.assertIs(result.ok, expected)
                self.assertEqual(result.observation, text)

    def test_grant_path_unchanged(self):
        result = self.execute("request_tool", {"input": "apps"}, threading.Event())
        self.assertTrue(result.ok)
        self.assertEqual(result.observation, "Granted")
        self.env["execute_tool"].assert_not_called()


class DispatcherOutcomeTests(unittest.TestCase):
    def setUp(self):
        import tool_registry

        launcher = LauncherTests()
        launcher.setUp()
        self.env = launcher.env
        self.env.update({
            "sys": sys, "json": importlib.import_module("json"),
            "ast": ast,
            "resolve_alias": tool_registry.resolve_alias,
            "resolve_alias_target": tool_registry.resolve_alias_target,
            "call_action": tool_registry.call_action,
            "ToolSpec": tool_registry.ToolSpec,
            "TOOL_REGISTRY": tool_registry.ToolRegistry(),
            "InputValidationError": tool_registry.InputValidationError,
            "_tool_allowed": lambda name: True, "GROUP_MODE": False,
            "MOOD_LOCK": threading.Lock(), "MOOD_MAX": 10,
            "load_mood": Mock(return_value={"frustration": 2, "success_streak": 3}),
            "save_mood": Mock(),
            "batch_execution_mode": tool_registry.batch_execution_mode,
            "BATCH_PARALLEL": tool_registry.BATCH_PARALLEL,
            # This harness measures typed status through dispatch, and it never
            # imports agent, so the roadmap 7.2 capture seam is stubbed rather
            # than rebuilt here. The capture itself is pinned by pair and by
            # alias in tests/test_undo_dispatch.py.
            "_stage_undo": lambda pair, inp: None,
            "_commit_undo": lambda commit, result: None,
            # Same reason: dispatch under a spent MCP budget is tests/test_mcp_cluster.py.
            "_mcp_granted": lambda: set(),
            "_mcp_reserve": lambda name: (False, None),
            "_mcp_settle": lambda result: None,
        })
        constants = {"SYSTEM_ACTIONS", "SYSTEM_ACTION_EFFECTS",
                     "SYSTEM_POLLING_ACTIONS", "OBJECT_INPUT_MEMBERS",
                     "_DOUBLE_WRAP_KEYS"}
        for node in TREE.body:
            if isinstance(node, ast.Assign) and any(
                    isinstance(target, ast.Name) and target.id in constants
                    for target in node.targets):
                exec(compile(ast.Module(body=[node], type_ignores=[]), "<constants>", "exec"), self.env)
        for name in ("_canonical_tool", "_cluster_input_text", "_live_tool_func",
                     "_domain_payload", "_nested_argument",
                     "_strip_serialized_quotes", "_guard_identity",
                     "system_tool",
                     "note_tool_result", "_execute_tool_impl", "execute_tool",
                     "run_read_only_batch"):
            extract(name, self.env)
        spec_node = next(node for node in ast.walk(TREE)
                         if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                         and node.func.id == "ToolSpec" and any(
                             item.arg == "name" and isinstance(item.value, ast.Constant)
                             and item.value.value == "system" for item in node.keywords))
        spec = eval(compile(ast.Expression(body=spec_node), "<system-spec>", "eval"), self.env)
        self.env["TOOL_REGISTRY"].register(spec)
        self.env["_shell_open"].return_value = True

    def test_all_call_shapes_preserve_typed_status_through_real_dispatch(self):
        import native_tools
        import verification_adapter

        calls = (
            {"tool": "system", "action": "open_app", "input": "Paint"},
            {"tool": "system", "input": {"action": "open_app", "input": "Paint"}},
            {"tool": "system", "input": '{"action":"open_app","input":"Paint"}'},
            {"tool": "open_app", "input": "Paint"},
        )
        for action in calls:
            with self.subTest(action=action):
                output = self.env["execute_tool"](action)
                self.assertIsInstance(output, outcome_api().ToolOutcome)
                self.assertEqual(output.state, "unverified")
                name, payload = self.env["_guard_identity"](action)
                engine = verification_adapter.build_engine([(name, payload, output)])
                self.assertFalse(verification_adapter.reply_is_supported(engine, "I opened Paint."))
                self.assertTrue(verification_adapter.reply_is_supported(engine, output.message))
                self.assertEqual(native_tools.tool_message("call", name, output)["content"], str(output))
        self.env["save_mood"].assert_not_called()

    def test_native_parser_keeps_launcher_action_through_dispatch(self):
        import native_tools

        message = {"tool_calls": [{"id": "call", "type": "function", "function": {
            "name": "system", "arguments": '{"action":"open_app","input":"Paint"}'}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names={"system"}, allowed={"system"}, object_input_tools={"system"})
        self.assertEqual(errors, [])
        self.assertEqual(self.env["execute_tool"](actions[0]).state, "unverified")

    def test_invalid_native_input_does_not_attempt_launch(self):
        output = self.env["execute_tool"]({"tool": "system", "input": {
            "action": "open_app", "input": "Paint", "state": "done"}})
        self.assertTrue(output.startswith("ERROR: Invalid input"))
        self.env["_shell_open"].assert_not_called()

    def test_sequential_batch_preserves_each_typed_outcome(self):
        outputs, rejection = self.env["run_read_only_batch"]([
            {"tool": "system", "input": {"action": "open_app", "input": name}}
            for name in ("Paint", "Notepad")])
        self.assertIsNone(rejection)
        self.assertEqual([result.state for result in outputs], ["unverified", "unverified"])
        self.assertEqual([call.args[0] for call in self.env["_shell_open"].call_args_list],
                         ["Paint", "Notepad"])
        self.env["save_mood"].assert_not_called()


class TurnReplyCarrierTests(unittest.TestCase):
    def run_turn(self, actions):
        import native_tools
        import tool_registry
        import verification_adapter

        dispatcher = DispatcherOutcomeTests()
        dispatcher.setUp()
        env = dispatcher.env
        honest = "Launch requested for Paint; opening has not been verified."
        responses = iter([(action, None) for action in actions] + [(None, "planner failed")])
        env.update({
            "_threading": threading, "time": importlib.import_module("time"),
            "native_tools": native_tools, "verification_adapter": verification_adapter,
            "traceback": SimpleNamespace(print_exc=Mock()),
            "_current_stop_event": lambda: None,
            "_raise_if_stopped": lambda event: None,
            "_set_stop_event": Mock(), "_clear_stop_event": Mock(),
            "reset_python_failures": Mock(), "reset_gmail_sends": Mock(),
            "reset_calendar_writes": Mock(), "reset_typefully_publishes": Mock(),
            "reset_mcp_calls": Mock(),
            "_set_turn_route": Mock(),
            "_clear_turn_route": Mock(), "_latest_task_checkpoint": lambda history: None,
            "_history_window": lambda history, **kwargs: list(history or []),
            "_ROUTED": SimpleNamespace(), "MAX_STEPS_PER_TURN": 5,
            "LoopGuard": lambda **kwargs: SimpleNamespace(
                check=Mock(return_value="allow"), record=Mock()),
            "GuardVerdict": SimpleNamespace(BLOCK="block"),
            "FAST_PATH_GUARD_EXEMPT_TOOLS": frozenset(),
            "get_valid_action": lambda *_: next(responses),
            "_is_screen_read_call": lambda action: False,
            "_step_log_tool_calls": lambda log: [],
            "ask_llm_direct": Mock(return_value=honest),
            "current_time": lambda: "08:30",
        })
        node = next(node for node in TREE.body if isinstance(node, ast.ClassDef)
                    and node.name == "_StepLog")
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<step-log>", "exec"), env)
        run = extract("_run_agent_turn_impl", env)
        streamed = []
        modules = {
            "context_compactor": SimpleNamespace(compact_history=lambda history, **kwargs: history),
            "rag_tool": SimpleNamespace(search_documents=lambda text: "", index_documents=Mock()),
        }
        with patch.dict(sys.modules, modules), patch.object(
                verification_adapter, "tool_is_read_only",
                side_effect=lambda name, payload=None: tool_registry.effective_effect_class(
                    env["TOOL_REGISTRY"].get(tool_registry.resolve_alias(name)), payload) == "read_only"):
            log = run("launch Paint", [], on_step=streamed.append)
        return log, streamed

    def test_done_prefix_is_verified_as_part_of_the_emitted_reply(self):
        log, streamed = self.run_turn([
            {"tool": "system", "action": "open_app", "input": "Paint"},
            {"tool": "done", "input": "Paint"},
        ])
        self.assertNotIn("Done: Paint", log)
        self.assertNotIn("Done: Paint", streamed)

    def test_queued_claim_waits_for_later_launch_evidence(self):
        claim = {"tool": "chat", "input": "I opened Paint."}
        launch = {"tool": "system", "action": "open_app", "input": "Paint"}
        for same_queue in (False, True):
            with self.subTest(same_queue=same_queue):
                queued = [claim, launch] if same_queue else [claim]
                actions = [{"tool": "system", "action": "time", "input": "",
                            "_queued_actions": queued}]
                if not same_queue:
                    actions.append(launch)
                log, streamed = self.run_turn(actions)
                for lines in (log, streamed):
                    self.assertFalse(any("-> Result: AI: I opened Paint." in line for line in lines), lines)
                    self.assertTrue(any("opening has not been verified" in line for line in lines))

    def test_honest_queued_reply_is_delivered_after_all_tools(self):
        honest = "Launch requested for Paint; opening has not been verified."
        log, streamed = self.run_turn([
            {"tool": "system", "action": "time", "input": "", "_queued_actions": [
                {"tool": "chat", "input": honest},
                {"tool": "system", "action": "open_app", "input": "Paint"},
            ]},
        ])
        for lines in (log, streamed):
            launch_index = next(i for i, line in enumerate(lines) if line.startswith("Action: system[open_app]"))
            reply_index = next(i for i, line in enumerate(lines) if "-> Result: AI: " + honest in line)
            self.assertGreater(reply_index, launch_index)

    def test_explicit_final_reply_supersedes_an_older_queued_reply(self):
        log, streamed = self.run_turn([
            {"tool": "system", "action": "time", "input": "", "_queued_actions": [
                {"tool": "chat", "input": "I opened Paint."},
                {"tool": "system", "action": "open_app", "input": "Paint"},
            ]},
            {"tool": "chat", "input": "Opening Paint is unverified."},
        ])
        for lines in (log, streamed):
            self.assertFalse(any("-> Result: AI: I opened Paint." in line for line in lines))
            self.assertIn("Action: chat(Opening Paint is unverified.) -> Result: AI: Opening Paint is unverified.", lines)

    def test_verified_read_only_done_carrier_is_unchanged(self):
        log, streamed = self.run_turn([
            {"tool": "system", "action": "time", "input": ""},
            {"tool": "done", "input": "The time is 08:30."},
        ])
        self.assertIn("Done: The time is 08:30.", log)
        self.assertIn("Done: The time is 08:30.", streamed)


class ReplyBoundaryTests(unittest.TestCase):
    def test_app_reminder_renders_the_outcome_for_string_consumers(self):
        api = outcome_api()
        output = api.ToolOutcome("unverified", "Launch requested")
        reminder = extract("execute_reminder", {
            "open_app": Mock(return_value=output), **outcome_globals(),
        })
        self.assertEqual(reminder("open Paint"), str(output))

    def run_queued_reply(self, reply):
        import native_tools
        import verification_adapter

        api = outcome_api()
        env = {
            "stop_event": threading.Event(),
            "_raise_if_stopped": lambda event: None,
            "_guard_identity": lambda action: (action["tool"], action["input"]),
            "GuardVerdict": SimpleNamespace(BLOCK="block"),
            "loop_guard": SimpleNamespace(check=Mock(return_value="allow"), record=Mock()),
            "execute_tool": Mock(side_effect=lambda action: "AI: " + action["input"]),
            "tool_executions_this_turn": [
                ("system", {"action": "open_app", "input": "Paint"},
                 api.ToolOutcome("unverified", "Launch requested")),
            ],
            "verification_adapter": verification_adapter,
            "traceback": SimpleNamespace(print_exc=Mock()),
            "_retry_after_rejection": Mock(return_value=True),
            "native_tools": native_tools,
            "print": Mock(), "step_log": [],
        }
        env["_reply_allowed"] = extract("_reply_allowed", env)
        run = extract("_run_queued", env)
        run({"_queued_actions": [{"tool": "chat", "input": reply}]}, defer_chat=False)
        return env

    def test_queued_unsupported_reply_never_executes_or_reaches_transcript(self):
        env = self.run_queued_reply("I opened Paint.")
        env["execute_tool"].assert_not_called()
        self.assertEqual(env["step_log"], [])
        env["_retry_after_rejection"].assert_called_once()

    def test_queued_honest_reply_keeps_normal_delivery(self):
        reply = "Launch requested for Paint; opening has not been verified."
        env = self.run_queued_reply(reply)
        env["execute_tool"].assert_called_once()
        self.assertIn(reply, env["step_log"][0])
        env["_retry_after_rejection"].assert_not_called()


class OutcomeIntegrationTests(unittest.TestCase):
    def test_launcher_result_reaches_native_message_and_final_claim_gate(self):
        import native_tools
        import verification_adapter

        env = LauncherTests()
        env.setUp()
        env.env["_shell_open"].return_value = True
        result = env.launch("Paint")
        message = native_tools.tool_message("call_1", "system", result)
        self.assertIn("[Tool outcome: unverified]", message["content"])
        engine = verification_adapter.build_engine([
            ("system", {"action": "open_app", "input": "Paint"}, result),
        ])
        self.assertFalse(engine.executions[0].success)
        self.assertFalse(verification_adapter.reply_is_supported(engine, "I opened Paint."))
        self.assertTrue(verification_adapter.reply_is_supported(engine, result.message))

    def test_agent_imports_shared_api(self):
        outcome_api()
        imports = [n for n in TREE.body if isinstance(n, ast.ImportFrom)
                   and n.module == "tool_outcome"]
        self.assertTrue(imports, "agent must import the shared outcome API")
        namespace = {}
        sys.path.insert(0, str(ROOT))
        try:
            exec(compile(ast.Module(body=imports, type_ignores=[]), "<imports>", "exec"),
                 namespace)
        finally:
            sys.path.pop(0)
        self.assertIs(namespace["ToolOutcome"], outcome_api().ToolOutcome)
        self.assertIs(namespace["render_tool_output"], outcome_api().render_tool_output)

    def test_rendered_launcher_keeps_unverified_marker_and_legacy_text(self):
        api = outcome_api()
        env = LauncherTests()
        env.setUp()
        env.env["_shell_open"].return_value = True
        result = env.launch("Paint")
        self.assertEqual(api.render_tool_output(result),
                         "[Tool outcome: unverified] Launch requested for Paint; "
                         "opening has not been verified.")
        self.assertEqual(api.render_tool_output("legacy output"), "legacy output")

    def test_loop_guard_hash_accepts_raw_outcomes_and_batches(self):
        api = outcome_api()
        guard_tree = ast.parse((ROOT / "loop_guard.py").read_text(encoding="utf-8"))
        node = next(n for n in ast.walk(guard_tree)
                    if isinstance(n, ast.FunctionDef) and n.name == "_hash")
        node.decorator_list = []
        namespace = {"Any": object, "json": importlib.import_module("json"),
                     "hashlib": importlib.import_module("hashlib")}
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<guard>", "exec"), namespace)
        digest = namespace["_hash"]
        result = api.ToolOutcome("unverified", "Launch requested")
        self.assertEqual(digest(result), digest(api.ToolOutcome("unverified", "Launch requested")))
        self.assertEqual(digest([result]), digest([result]))
        self.assertNotEqual(digest(result), digest(api.ToolOutcome("failed", "Launch requested")))


if __name__ == "__main__":
    unittest.main()
