"""Step 6, cluster 4: the `telegram` namespace collapse (spec §4, §9.13).

Run: python -m unittest tests.test_telegram_cluster -v

Nothing in this file may reach the network. Every outward act is proved by
patching the handler the cluster resolves to, and the one leg that lets the real
wrapper run patches `telegram_user.send_message`, the function that opens the
connection, so a malformed input is shown to stop before it.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import native_tools
import prompt_catalog as pc
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, batch_execution_mode,
    effective_effect_class, effective_is_polling,
)

MANUAL = Path(__file__).resolve().parents[1] / "skills" / "core_tools" / "SKILL.md"

# The five acts that speak to someone outside this machine, and the two that
# only read a local export.
OUTWARD = ("notify", "send", "delete", "edit", "image")
READS = ("search", "grep")
ALL_ACTIONS = OUTWARD + READS

# Every retired name, and the action it must resolve to.
RETIRED = {
    "send_telegram_message": "notify",
    "telegram_user_send": "send",
    "telegram_user_delete": "delete",
    "telegram_user_edit": "edit",
    "send_image_telegram": "image",
    "search_group_chat": "search",
    "grep_group_chat": "grep",
}
RETIRED_INV = {action: name for name, action in RETIRED.items()}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "notify": "send_telegram_message",
    "send": "telegram_user_send",
    "delete": "telegram_user_delete",
    "edit": "telegram_user_edit",
    "image": "send_image_telegram",
    "search": "search_group_chat",
    "grep": "grep_group_chat",
}

# The member that was a declared ToolSpec. The other six were `elif` branches.
WAS_REGISTERED = ("telegram_user_send",)
WAS_BRANCH = tuple(name for name in RETIRED if name not in WAS_REGISTERED)

# One representative input per action, in the format its handler parses.
SAMPLE = {
    "notify": "The build finished.",
    "send": "JEE|bringing an umbrella",
    "delete": "JEE|the old meeting note",
    "edit": "JEE|old text|new text",
    "image": "JEE|C:\\Users\\USER\\Downloads\\chart.png",
    "search": "biology",
    "grep": "biology",
}


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "telegram", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("telegram")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it.

    Serialised because the payload is a dict, and these values go in a set.
    """
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


class TelegramRegistryTests(unittest.TestCase):
    """spec §5.1: one row, and the retired names leave the advertised set."""

    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())
        self.assertIn("telegram", agent.TOOL_REGISTRY.names)

    def test_the_collapse_is_declaration_neutral(self):
        # One member carried a ToolSpec, so trading it for the cluster left the
        # registry at 21 (§9.12). The count moved to 22 later, in the gmail
        # cluster, whose members had never been declared at all, to 23 in the
        # `documents` cluster and to 24 in the `desktop` cluster. It fell back to
        # 21 in the `input_control` cluster, which took out the four member specs
        # `click_coordinates`, `type_text`, `uia_click` and `uia_type` and added
        # one cluster row, rose to 22 when `images` added a cluster row of its own
        # and to 23 when `security_lab` added one. Every rise after telegram is
        # proven in its own suite.
        # What stays true here is that telegram contributes exactly one
        # declaration and no member rows. The live census is 24: the
        # `info` collapse merged the two specs `weather` and `news` carried, the
        # `skills` collapse added a cluster row of its own (spec §9.22) and the
        # Phase 6b `calendar` cluster added one more.
        self.assertEqual(len(agent.TOOL_REGISTRY), 24)
        self.assertEqual([name for name in agent.TOOL_REGISTRY.names
                          if "telegram" in name], ["telegram"])

    def test_no_telegram_member_is_still_registered(self):
        declared = set(agent.TOOL_REGISTRY.names)
        for old in RETIRED:
            self.assertNotIn(old, declared, old)

    def test_the_cluster_declares_the_worst_member_class(self):
        spec = _spec()
        self.assertEqual(spec.effect_class, "system_control")
        self.assertEqual(
            spec.effect_class,
            max(spec.action_effects.values(),
                key=lambda effect: tool_registry.SEVERITY[effect]))

    def test_the_outward_actions_are_system_control_and_the_reads_are_not(self):
        spec = _spec()
        for action in OUTWARD:
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, _call(action)),
                    "system_control", action)
        for action in READS:
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, _call(action)),
                    "read_only", action)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: an action the map does not know cannot borrow the read.
        self.assertEqual(
            effective_effect_class(_spec(), _call("broadcast", "x")),
            "system_control")

    def test_the_timeout_covers_a_cold_group_search_not_just_a_send(self):
        # `telegram_user_send` was registered at 20 s. The first
        # `search_group_chat` in a fresh process measures 18.14 s (18.66-19.89 s
        # for the same cold `get_rag()` load through `rag_search`, four runs) and
        # 0.02-0.11 s warm, so 20 s would leave the ordinary cold case under a
        # fifth of a second of margin. The cluster carries 45 s, the figure the
        # `memory` and `system` clusters use.
        self.assertEqual(_spec().timeout, 45)

    def test_the_schema_names_every_action_and_nothing_else(self):
        schema = _spec().input_schema
        self.assertEqual(sorted(schema["properties"]["action"]["enum"]),
                         sorted(ALL_ACTIONS))
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["input"]["type"], "string")

    def test_the_cluster_is_an_object_input_tool(self):
        # The native bridge stringifies an envelope it does not recognise, which
        # would drop the action before the dispatcher ever sees it.
        self.assertIn("telegram", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("telegram", agent.VALID_TOOLS)

    def test_no_telegram_member_takes_an_object_input(self):
        # Unlike `memory(remember)`, every telegram handler parses a string. A
        # member in the re-nesting table would be dead code with a test proving it.
        self.assertEqual(
            {pair for pair in agent.OBJECT_INPUT_MEMBERS
             if pair[0] == "telegram"}, set())

    def test_the_cluster_is_not_advertised_by_the_native_catalog_twice(self):
        heads = [spec["function"]["name"] for spec in native_tools.build_specs(
            agent._available_tool_names(), registry=agent.TOOL_REGISTRY)]
        self.assertIn("telegram", heads)
        for old in RETIRED:
            self.assertNotIn(old, heads, old)

    def test_the_handler_names_all_resolve(self):
        for action, (handler_name, _takes, _min, _hint) in (
                agent.TELEGRAM_ACTIONS.items()):
            with self.subTest(action=action):
                self.assertTrue(callable(getattr(agent, handler_name)),
                                handler_name)

    def test_every_action_takes_the_envelope_text(self):
        # No telegram member is argument-less, unlike `memory(brains)`. If one
        # became `takes_text=False`, its handler would raise TypeError mid-turn.
        for action, row in agent.TELEGRAM_ACTIONS.items():
            with self.subTest(action=action):
                self.assertTrue(row[1], action)

    def test_the_telegram_action_table_has_seven_members(self):
        self.assertEqual(sorted(agent.TELEGRAM_ACTIONS), sorted(ALL_ACTIONS))
        self.assertEqual(sorted(agent.TELEGRAM_ACTION_EFFECTS), sorted(ALL_ACTIONS))


class TelegramAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "telegram", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_the_alias_table_grew_by_exactly_the_collapsed_names(self):
        # 57 after the memory cluster, plus these seven, plus the three `gmail`
        # names, the seven `media` names, the five `documents` names, the three
        # `desktop` names, the seven `input_control` names, the four `images`
        # names and the four `security_lab` names retired later. A silent extra
        # row would mean a name was aliased
        # that the roadmap never listed.
        # The list above stops at `security_lab`; the `info` collapse then
        # added five rows (spec §9.21) and the `skills` collapse ten more
        # (spec §9.22), which is what the live total reads.
        self.assertEqual(len(tool_registry.ALIASES), 112)
        self.assertEqual(
            {n for n, t in tool_registry.ALIASES.items() if t[0] == "telegram"},
            set(RETIRED))

    def test_a_retired_read_name_keeps_its_action_against_a_write_sibling(self):
        # Batching depends on this: `call_action` lets the ALIASES tuple win over
        # a sibling `action` key, so `search_group_chat` stays a read even when a
        # caller writes action="delete".
        name, action = tool_registry.call_action(
            "search_group_chat", {"action": "delete", "input": "x"})
        self.assertEqual(name, "telegram")
        self.assertEqual(action, "search")

    def test_a_retired_write_name_is_not_downgraded_by_a_read_sibling(self):
        _name, action = tool_registry.call_action(
            "telegram_user_delete", {"action": "grep", "input": "x"})
        self.assertEqual(action, "delete")

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "telegram_user_send",
                               side_effect=lambda t: seen.append(t) or "SENT"):
            cluster = agent._execute_tool_impl(_call("send", "JEE|hi"))
            legacy = agent._execute_tool_impl(
                {"tool": "telegram_user_send", "input": "JEE|hi"})
        self.assertEqual([cluster, legacy], ["SENT", "SENT"])
        self.assertEqual(seen, ["JEE|hi", "JEE|hi"])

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
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg: f"got:{arg}") as run:
                    result = agent._execute_tool_impl(
                        _call(action, "JEE | keep|this "))
                run.assert_called_once_with("JEE | keep|this ")
                self.assertEqual(result, "got:JEE | keep|this ")


class TelegramDispatchTests(unittest.TestCase):
    def test_each_action_dispatches_to_its_handler(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg, _a=action: f"ran:{_a}:{arg}"):
                    result = agent._execute_tool_impl(_call(action))
                self.assertEqual(result, f"ran:{action}:{SAMPLE[action]}")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        # Two guards stand in front of a bad action, and the schema is the outer
        # one: `_execute_tool_impl` validates against the enum before the
        # dispatcher is called, so this is the refusal the model actually sees.
        with mock.patch.object(agent, "telegram_user_send") as send, \
                mock.patch.object(agent, "search_group_chat") as search:
            result = agent._execute_tool_impl(_call("broadcast", "x"))
        send.assert_not_called()
        search.assert_not_called()
        self.assertTrue(result.startswith("ERROR:"), result)
        self.assertIn("Invalid input for telegram", result)
        # The refusal is only useful if it shows the enum it wanted.
        for action in ALL_ACTIONS:
            self.assertIn(f'"{action}"', result)

    def test_the_cluster_keeps_its_own_unknown_action_guard(self):
        result = agent.telegram_tool({"action": "launch_missiles", "input": "x"})
        self.assertTrue(result.startswith("ERROR: unknown telegram action"), result)

    def test_an_empty_input_is_refused_for_every_action(self):
        # No telegram act is meaningful without an argument: five speak to
        # someone, and the two reads already refused an empty query themselves.
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action]) as run:
                    result = agent._execute_tool_impl(_call(action, ""))
                run.assert_not_called()
                self.assertTrue(result.startswith("ERROR:"), action)
                self.assertIn(f"telegram '{action}'", result)

    def test_a_short_send_is_refused_before_the_handler(self):
        # The retired spec carried minLength 3; the dispatcher carries it as the
        # table's own floor so the verdict survives the schema change.
        with mock.patch.object(agent, "telegram_user_send") as run:
            result = agent._execute_tool_impl(_call("send", "a"))
        run.assert_not_called()
        self.assertTrue(result.startswith("ERROR:"), result)

    def test_a_pipe_less_send_reaches_the_format_refusal_not_the_network(self):
        # The retired schema also carried `^[^|]+\\|[\\s\\S]+$`. The cluster
        # drops that pattern (it would reject `notify`, which takes plain text)
        # and relies on the format check the handler hits first:
        # telegram_user.py refuses before `send_message` opens a connection.
        import telegram_user
        with mock.patch.object(telegram_user, "send_message") as net:
            result = agent._execute_tool_impl(_call("send", "nopipe"))
        net.assert_not_called()
        self.assertTrue(result.startswith("ERROR: format is"), result)

    def test_the_dispatcher_resolves_its_handler_live(self):
        # The spec binds the dispatcher and the dispatcher looks the handler up by
        # name at call time, so a wrapper stays patchable and no body is copied
        # into the cluster. That is what every stub in this file relies on.
        self.assertIs(_spec().func, agent.telegram_tool)
        with mock.patch.object(agent, "telegram_user_edit",
                               side_effect=lambda t: f"live:{t}") as run:
            out = agent.telegram_tool({"action": "edit", "input": "JEE|a|b"})
        run.assert_called_once_with("JEE|a|b")
        self.assertEqual(out, "live:JEE|a|b")

    def test_the_cluster_reaches_the_delete_wrapper_not_the_raw_module_call(self):
        # Roadmap §7.3: the model-facing confirmation contract lives in
        # `agent.telegram_user_delete`. Reaching `telegram_user.delete_tool`
        # directly would delete without the approval dialog.
        import telegram_user
        with mock.patch.object(agent, "telegram_user_delete",
                               side_effect=lambda t: f"wrapper:{t}") as wrap:
            with mock.patch.object(telegram_user, "delete_tool") as raw:
                result = agent._execute_tool_impl(_call("delete"))
        wrap.assert_called_once_with(SAMPLE["delete"])
        raw.assert_not_called()
        self.assertEqual(result, f"wrapper:{SAMPLE['delete']}")

    def test_a_handler_floor_error_names_the_cluster_not_its_own_function(self):
        # An empty query before the date filter reaches the handler's own guard,
        # which returns before the RAG index loads. Its text is model-facing.
        import rag_tool
        with mock.patch.object(rag_tool, "get_rag",
                               side_effect=AssertionError("index must not load")):
            result = agent._execute_tool_impl(_call("search", "|2023"))
        self.assertIn("needs a search query", result)
        self.assertNotIn("search_group_chat", result)


class TelegramDeleteContractTests(unittest.TestCase):
    """Roadmap §7.3, preserved through the cluster spelling."""

    def setUp(self):
        import telegram_user
        self.telegram_user = telegram_user

    def test_confirm_from_the_model_is_still_not_user_approval(self):
        with mock.patch.object(self.telegram_user, "delete_tool") as raw:
            result = agent._execute_tool_impl(_call("delete", "JEE|note|confirm"))
        raw.assert_not_called()
        self.assertIn("'confirm' from a tool call is not user approval", result)
        # The refusal is the only place the model learns how to ask for the
        # delete, so it must carry the cluster spelling, not a retired name.
        self.assertIn('telegram(action="delete"', result)
        self.assertNotIn("telegram_user_delete(", result)

    def test_the_thin_delete_input_error_names_the_cluster(self):
        # No Contact and no text: the wrapper's own guard answers, and its
        # wording is model-facing, so it must not resurrect a retired name.
        with mock.patch.object(self.telegram_user, "delete_tool") as raw:
            result = agent._execute_tool_impl(_call("delete", "|execute"))
        raw.assert_not_called()
        self.assertIn('telegram(action="delete"', result)
        self.assertNotIn("telegram_user_delete", result)

    def test_a_bare_delete_call_only_previews(self):
        with mock.patch.object(
                self.telegram_user, "delete_tool",
                side_effect=lambda t: f"PREVIEW: would delete ({t})") as raw:
            result = agent._execute_tool_impl(_call("delete", "JEE|note"))
        raw.assert_called_once_with("JEE|note")
        self.assertIn("PREVIEW", result)

    def test_execute_still_routes_through_the_approval_dialog(self):
        with mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=False) as ask:
            with mock.patch.object(self.telegram_user, "delete_tool") as raw:
                result = agent._execute_tool_impl(_call("delete", "JEE|note|execute"))
        ask.assert_called_once()
        self.assertEqual(ask.call_args.kwargs.get("kind"), "telegram")
        raw.assert_not_called()
        self.assertIn("not approved", result)

    def test_an_approved_execute_passes_confirm_to_the_module(self):
        with mock.patch.object(agent.kali_bus, "request_action_approval",
                               return_value=True):
            with mock.patch.object(
                    self.telegram_user, "delete_tool",
                    side_effect=lambda t: f"DELETED({t})") as raw:
                result = agent._execute_tool_impl(_call("delete", "JEE|note|execute"))
        raw.assert_called_once_with("JEE|note|confirm")
        self.assertIn("DELETED", result)


class TelegramBatchTests(unittest.TestCase):
    def test_two_reads_batch_in_parallel(self):
        mode, rejection = batch_execution_mode(
            [_call("search"), _call("grep")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL)
        self.assertIsNone(rejection)

    def test_a_read_and_an_outward_act_do_not(self):
        mode, _ = batch_execution_mode(
            [_call("grep"), _call("send")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_two_outward_acts_do_not_batch_in_parallel(self):
        mode, _ = batch_execution_mode(
            [_call("notify"), _call("edit")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_SEQUENTIAL)

    def test_the_cluster_reports_no_polling_action(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(_spec(), _call(action)))


class TelegramGroupTests(unittest.TestCase):
    """HEAD allowed no telegram act in a group turn, and so does the cluster."""

    def test_telegram_is_not_a_group_safe_tool(self):
        self.assertNotIn("telegram", agent.SAFE_GROUP_TOOLS)
        self.assertNotIn("telegram", agent.GROUP_SAFE_ACTIONS)
        for old in RETIRED:
            self.assertNotIn(old, agent.SAFE_GROUP_TOOLS)

    def test_every_action_is_refused_in_a_group_turn(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed("telegram", _call(action)))

    def test_the_shared_rule_resolves_a_retired_spelling_to_the_cluster(self):
        # `telegram` gets no GROUP_SAFE_ACTIONS row, so `_group_refusal` keeps the
        # unbracketed tool name (:284 needs both a row and an action). What the
        # retired spellings must still prove is that the gate sees them as the
        # cluster, not as themselves: the refusal names `telegram`, never
        # `search_group_chat`.
        for old, _action in RETIRED.items():
            with self.subTest(name=old):
                self.assertFalse(agent._group_call_allowed(old, {"input": "x"}))
                refusal = agent._group_refusal(old, {"input": "x"})
                self.assertIn("'telegram'", refusal)
                self.assertNotIn(old, refusal)

    def test_a_group_execution_refusal_names_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "telegram_user_send",
                                  side_effect=AssertionError("must not run")):
            out = agent._execute_tool_impl(_call("send"))
        self.assertIn("disabled in group chats", out)
        self.assertIn("'telegram'", out)

    def test_a_retired_write_name_is_refused_with_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "telegram_user_delete",
                                  side_effect=AssertionError("must not run")):
            out = agent._execute_tool_impl(
                {"tool": "telegram_user_delete", "input": "JEE|x"})
        self.assertIn("disabled in group chats", out)
        self.assertIn("'telegram'", out)
        self.assertNotIn("telegram_user_delete", out)

    def _grant(self, raw):
        """One `request_tool` grant in a group turn, with the route isolated.

        The route state is read inside the `try` because `_clear_turn_route`
        deletes the thread-local attributes; reading them afterwards raises.
        """
        agent._clear_turn_route()
        agent._ROUTED.allowed = set()
        agent._ROUTED.prompt = ""
        try:
            with mock.patch.object(agent, "GROUP_MODE", True):
                ok, detail = agent._grant_requested_tool(raw)
            return ok, detail, set(agent._ROUTED.allowed), agent._ROUTED.prompt
        finally:
            agent._clear_turn_route()

    def test_the_group_block_list_names_the_cluster(self):
        # The BLOCKED list in the group prompt is model-facing prose, so it has to
        # carry the one spelling the model can actually be refused for.
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn("- telegram (any action)", prompt)
        for old in ("telegram_user_send", "telegram_user_delete",
                    "telegram_user_edit", "send_image_telegram"):
            self.assertNotIn(old, prompt, old)

    def test_a_bare_cluster_grant_in_a_group_is_refused(self):
        ok, detail, allowed, prompt = self._grant("telegram")
        self.assertFalse(ok, detail)
        self.assertEqual(allowed, set())
        self.assertNotIn("- telegram:", prompt)
        self.assertNotIn("telegram[None]", detail)

    def test_a_retired_name_grants_nothing_in_a_group(self):
        for old in RETIRED:
            with self.subTest(raw=old):
                ok, _detail, allowed, prompt = self._grant(old)
                self.assertFalse(ok, old)
                self.assertEqual(allowed, set(), old)
                self.assertNotIn("- telegram:", prompt)


class TelegramGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_no_telegram_action_gets_a_polling_allowance(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                guard = self._guard()
                for _ in range(3):
                    guard.record("telegram", _call(action), "RESULT")
                self.assertEqual(
                    guard.check("telegram", _call(action)).value, "BLOCK")

    def test_every_action_has_its_own_guard_identity(self):
        identities = {_identity("telegram", "x", action)
                      for action in ALL_ACTIONS}
        self.assertEqual(len(identities), len(ALL_ACTIONS))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(_identity(old, "same"),
                                 _identity("telegram", "same", action))

    def test_one_send_under_two_spellings_counts_once(self):
        # The point of the shared identity: a model that alternates between the
        # retired name and the cluster must not reset the streak. Two spellings
        # exist because `send_telegram_message` is the bot's notify, not a third
        # spelling of the same act.
        guard = self._guard()
        cycle = ({"tool": "telegram_user_send", "input": "JEE|hi"},
                 _call("send", "JEE|hi"))
        seen = []
        for _ in range(2):
            for call in cycle:
                name, payload = agent._guard_identity(call)
                seen.append(guard.check(name, payload).value)
                guard.record(name, payload, "SENT")
        self.assertEqual(seen, ["PASS", "PASS", "PASS", "BLOCK"])

    def test_a_send_streak_does_not_shelter_a_delete_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("telegram", _call("send", "JEE|same"), "SENT")
        for _ in range(3):
            guard.record("telegram", _call("delete", "JEE|same"), "PREVIEW")
        self.assertEqual(
            guard.check("telegram", _call("delete", "JEE|same")).value, "BLOCK")


class TelegramVerificationTests(unittest.TestCase):
    """A collapse may not lose a verb, and may not invent one."""

    def evidence(self, action, text="x"):
        return verification_adapter._actions_for(
            "telegram", {"action": action, "input": text})

    def test_the_outward_actions_keep_the_verbs_their_names_had(self):
        for action, verbs in (
                ("notify", frozenset({"send"})),
                ("send", frozenset({"send"})),
                ("edit", frozenset({"edit"})),
                ("image", frozenset({"send"}))):
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), verbs)
                self.assertEqual(
                    verification_adapter._actions_for(
                        RETIRED_INV[action], SAMPLE[action]),
                    verbs)

    def test_the_delete_row_is_the_same_callable_not_a_copy(self):
        # `_telegram_delete` reads the trailing token, and a second definition
        # would drift from the first the moment the word for "do it" changes.
        row = verification_adapter.DOMAIN_ACTION_EVIDENCE[("telegram", "delete")]
        self.assertIs(row, verification_adapter.TOOL_EVIDENCE["telegram_user_delete"])
        self.assertEqual(self.evidence("delete", "JEE|note|all"),
                         frozenset({"delete"}))
        self.assertEqual(self.evidence("delete", "JEE|note"), frozenset())

    def test_the_delete_evidence_verdict_matches_the_retired_name(self):
        for text in ("JEE|note", "JEE|note|execute", "JEE|note|all",
                     "JEE|note|confirm"):
            with self.subTest(text=text):
                self.assertEqual(
                    self.evidence("delete", text),
                    verification_adapter._actions_for(
                        "telegram_user_delete", text), text)

    def test_a_flat_row_still_answers_the_retired_spelling(self):
        for old in WAS_REGISTERED + ("telegram_user_delete", "telegram_user_edit",
                                     "send_telegram_message",
                                     "send_image_telegram"):
            with self.subTest(name=old):
                self.assertIn(old, verification_adapter.TOOL_EVIDENCE)

    def test_the_group_reads_now_evidence_a_read_they_proved_nothing_of(self):
        # Deliberate, and the place this collapse is not behaviour-preserving:
        # neither group-chat name had a spec, a TOOL_EVIDENCE row, or a legacy
        # read-only row, so "I searched the export" evidenced nothing at all.
        for old in ("search_group_chat", "grep_group_chat"):
            with self.subTest(name=old):
                self.assertNotIn(old, verification_adapter.TOOL_EVIDENCE)
                self.assertNotIn(old, verification_adapter.LEGACY_READ_ONLY_TOOLS)
                self.assertEqual(
                    verification_adapter._actions_for(old, "biology"),
                    frozenset({"read"}))
        for action in READS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset({"read"}))

    def test_the_outward_actions_are_not_reads(self):
        for action in OUTWARD:
            with self.subTest(action=action):
                self.assertFalse(verification_adapter.tool_is_read_only(
                    "telegram", {"action": action, "input": SAMPLE[action]}))

    def test_the_cluster_is_not_a_read_under_its_declared_class(self):
        self.assertFalse(verification_adapter.tool_is_read_only("telegram", ""))
        self.assertFalse(verification_adapter.tool_is_read_only(
            "telegram", {"action": "broadcast", "input": "x"}))

    def test_a_requirement_is_met_by_either_spelling(self):
        import goal_verification as gv
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertTrue(gv._requirement_met(
                    gv.call_action(RETIRED_INV[action]),
                    {("telegram", action)}))
                self.assertTrue(gv._requirement_met(
                    gv.call_action("telegram", {"action": action}),
                    {gv.call_action(RETIRED_INV[action],
                                    {"input": SAMPLE[action]})}))

    def test_a_sibling_action_does_not_meet_a_narrower_requirement(self):
        import goal_verification as gv
        self.assertFalse(gv._requirement_met(
            gv.call_action("telegram", {"action": "grep"}),
            {("telegram", "search")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("telegram", {"action": "send"}),
            {("telegram", "notify")}))

    def test_no_telegram_action_is_a_path_call(self):
        import goal_verification as gv
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(gv._is_path_call(
                    "telegram", {"action": action, "input": SAMPLE[action]}))


class TelegramPromptTests(unittest.TestCase):
    def test_the_catalog_describes_one_tool_not_seven(self):
        self.assertIn("telegram", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)

    def test_the_keyword_table_has_one_telegram_row(self):
        self.assertIn("telegram", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)

    def test_the_group_chat_names_are_described_for_the_first_time(self):
        # Both were routed with a fallback built from the name itself
        # (`prompt_catalog.py:242`), so the cluster row is the first real
        # description either ever had.
        text = pc.DESCRIPTIONS["telegram"]
        self.assertIn("search", text.lower())
        self.assertIn("group", text.lower())

    def test_the_routed_catalog_carries_the_cluster_not_the_members(self):
        # The router is built from the advertised set, not from VALID_TOOLS: a
        # retired name is dispatchable but has no catalog row to be routed on.
        names = {t.name for t in
                 pc.build_tools(frozenset(agent._available_tool_names()))}
        self.assertIn("telegram", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_static_prompt_lists_fifty_names(self):
        # The name is the count `documents` left behind; the chain below is the
        # current one. 62 after this cluster (68 after memory, minus seven members
        # plus one cluster), 60 after gmail, 54 after the media collapse took six
        # advertised members out and added one cluster name, 50 after `documents`
        # took four net names out the same way, 48 after `desktop` took three out
        # and put one back, 42 after `input_control` took its seven member
        # names out and put one cluster name back (48 - 7 + 1, measured), 39
        # after `images` took four out and put one back (42 - 4 + 1), and 36 after
        # `security_lab` took its four out and put one back (39 - 4 + 1),
        # 32 after `info` took its five out and put one back (36 - 5 + 1) and 23
        # after `skills` took its ten out and put one back (32 - 10 + 1) and 24
        # after `calendar` added a row that retires nothing.
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        self.assertEqual(len(names), 24)
        self.assertIn("telegram", names)
        for old in RETIRED:
            self.assertNotIn(old, names, old)

    def test_the_plan_prompt_carries_the_cluster_on_its_tool_line(self):
        # The assembled prompt, not just the constant: prose already mentions
        # Telegram, so the claim has to be about the advertised tool lines. One
        # line per tool, in the form `- name: [class, N actions, T s] text`.
        # Row shape is arm-independent, so the arm is named rather than inherited:
        # an unmatched "hello" prunes `telegram` for real now that retrieval
        # ships (§5.2 step 6).
        with mock.patch.object(
                agent.memory, "get_user_model_block", return_value=""), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="all"):
            prompt = agent._build_plan_prompt("hello", "")
        lines = [l for l in prompt.splitlines() if l.startswith("- ")]
        named = {l[2:].split(":", 1)[0] for l in lines}
        self.assertIn("telegram", named)
        row = [l for l in lines if l.startswith("- telegram:")]
        self.assertEqual(len(row), 1, row)
        self.assertIn("[system_control, 7 actions, 45s]", row[0])
        for old in RETIRED:
            self.assertNotIn(old, named, old)

    def test_the_step_line_names_the_cluster_and_its_action(self):
        head = native_tools.step_head("telegram", {"action": "send",
                                                   "input": "JEE|hi"})
        self.assertIn("telegram[send]", head)

    def test_a_retired_step_line_gains_the_resolved_action(self):
        # The documented contract (native_tools.step_head): a retired spelling
        # keeps the name the model wrote and gains the action the alias resolves
        # to. The reader sees which act ran; rewriting the headline to the
        # cluster would hide which spelling the model used.
        self.assertEqual(
            native_tools.step_head("telegram_user_send", {"input": "JEE|hi"}),
            "telegram_user_send[send]")
        self.assertEqual(
            native_tools.step_head("search_group_chat", {"input": "biology"}),
            "search_group_chat[search]")


class TelegramManualTests(unittest.TestCase):
    def setUp(self):
        self.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_no_longer_names_a_retired_spelling(self):
        import re
        for old in ("send_telegram_message", "telegram_user_send",
                    "telegram_user_delete", "telegram_user_edit",
                    "send_image_telegram", "search_group_chat",
                    "grep_group_chat"):
            with self.subTest(name=old):
                self.assertNotIn(old, self.text)

    def test_the_manual_names_the_cluster_for_every_act(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'telegram(action="{action}"', self.text)

    def test_the_manual_stays_under_its_ratchet(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)

    def test_the_delete_confirmation_word_in_the_manual_is_still_execute(self):
        # The manual teaches the word the wrapper accepts. If the wrapper's
        # contract moves, this line moves with it; the collapse may not silently
        # teach a word the cluster refuses.
        self.assertIn("|execute", self.text)


if __name__ == "__main__":
    unittest.main()
