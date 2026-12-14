"""Step 8b: ten skill-shaped names dispatch as one `skills` cluster.

Four things this collapse changes that a rename would not, and each is asserted
by name below rather than left to the reader.

The first is the carve-out. Roadmap §8 names eleven candidates for `skills`, and
all eleven are advertised, but `load_skill` is the seventh §F standalone:
`_route_prompt` does `next(tool for tool in tools if tool.name == "load_skill")`
(agent.py:1360) on every routed turn, so the name leaving the catalog raises
`StopIteration` inside prompt building; a raw `load_skill("x")` has its own parser
escape hatch (agent.py:1698-1701, 1895-1900); it holds a whole-tool seat in
`SAFE_GROUP_TOOLS`; and `TOOL_DESCRIPTIONS` teaches its exact call shape. Ten
names collapse, `load_skill` stays.

The second is the group gate. `load_skill` is group-safe *whole* (no
`GROUP_SAFE_ACTIONS` row means every act of the named tool crosses), and none of
the other ten ever held a group seat. Naming `skills` in `SAFE_GROUP_TOOLS`
would therefore hand a group turn clipboard writes, folder watchers, an autocorrect
dictionary, skill deletion and a public Typefully post. The cluster is kept out.

The third is the input grammar. Every earlier cluster collapsed members that each
took one string; here three members were parsed by the dispatcher itself --
`skill_manage` splits three fields and pads, `post_to_social` splits three and
hides a `queue` sub-mode behind the leading token, `watch_system_condition`
refuses anything but exactly three. The grammar moves into named adapters rather
than into a column of the table, because the grammar is three different programs,
not one shape with three settings. The retired spellings keep working because the
adapters receive the same text the arm received.

The fourth is the verifier. Seven of the ten had a flat `TOOL_EVIDENCE` row; those
rows stay and each act gains a `DOMAIN_ACTION_EVIDENCE` row *by identity*, so a
collapse can neither widen nor lose a claim. `clipboard_read` leaves
`LEGACY_READ_ONLY_TOOLS` because the spec's own `action_effects` states it, which
is the double-listing the `read_pixel` and `describe_image` rulings rejected.
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
AGENT_PY = ROOT / "agent.py"
CATALOG_PY = ROOT / "prompt_catalog.py"
MANUAL = ROOT / "skills" / "core_tools" / "SKILL.md"

import agent
from tests import _tool_census as _census
import native_tools
import prompt_catalog as pc
import tool_registry
import typefully_tool
import verification_adapter as va
from tool_registry import call_action, effective_effect_class
from tests.test_security_lab_cluster import _all_pin_sites

CLUSTER = "skills"
ACTIONS = ("autocorrect", "clipboard_read", "clipboard_write", "manage",
           "maps_link", "maps_links", "publish", "unwatch", "watch",
           "watch_condition")

# Retired name -> the act that answers it. `load_skill` is deliberately absent;
# the module docstring records why it is the seventh §F standalone.
RETIRED = {
    "skill_manage": "manage",
    "clipboard_read": "clipboard_read",
    "clipboard_write": "clipboard_write",
    "watch_folder": "watch",
    "stop_watching": "unwatch",
    "watch_system_condition": "watch_condition",
    "post_to_social": "publish",
    "send_maps_url": "maps_link",
    "send_maps_list": "maps_links",
    "whitelist": "autocorrect",
}
RETIRED_REV = {v: k for k, v in RETIRED.items()}

# The act -> the function whose work it answers. `publish` reaches the Typefully
# module the retired arm imported, so it is patched through `typefully_tool` and is
# absent here.
HANDLERS = {
    "manage": "skill_manage",
    "clipboard_read": "clipboard_read",
    "clipboard_write": "clipboard_write",
    "watch": "watch_folder",
    "unwatch": "stop_watching",
    "watch_condition": "watch_system_condition",
    "maps_link": "send_maps_url",
    "maps_links": "send_maps_list",
    "autocorrect": "whitelist",
}

# The two acts whose retired arm called the handler with no argument at all.
SILENT_ACTS = ("clipboard_read", "unwatch")
TEXT_ACTS = tuple(a for a in ACTIONS if a not in SILENT_ACTS)

# The act -> the agent global that receives the whole argument string. For six acts
# that is the handler itself; for `manage` and `watch_condition` it is the named
# adapter, because the text is not yet in the shape the handler wants. The separate
# map keeps `HANDLERS` a census of the real functions -- the GUI reads those off the
# module -- while the dispatch legs below patch what actually receives the text.
TEXT_RECEIVERS = {**HANDLERS, "manage": "_skills_manage",
                  "watch_condition": "_skills_watch_condition"}

# Each act's argument in the grammar its retired spelling used, because the
# grammar is what the adapters preserve.
SAMPLE = {
    "manage": "list",
    "clipboard_read": "",
    "clipboard_write": "hello there",
    "watch": "C:/Temp/step8b",
    "unwatch": "",
    "watch_condition": "battery|100|Charged",
    "publish": "post|hello world",
    "maps_link": "Kuala Lumpur",
    "maps_links": "Ali|KLCC|Central Market",
    "autocorrect": "add sirhan",
}

EFFECTS = {
    "clipboard_read": "read_only",
    # One observation, and it is the only act a group could not be harmed by.
    "clipboard_write": "write",
    "manage": "write",
    "watch": "write",
    "unwatch": "write",
    "watch_condition": "write",
    "autocorrect": "write",
    # The three that put something outside the machine: a public post and two
    # Telegram sends. Neither can be undone from here, which is the same reason
    # `telegram` is classed `system_control`.
    "publish": "system_control",
    "maps_link": "system_control",
    "maps_links": "system_control",
}

# The figures this collapse moves, joined to the chain the `info` suite left.
# None of the ten had a `ToolSpec`, so unlike every earlier cluster the
# declaration count goes UP by one.
VALID_TOOLS_BEFORE, VALID_TOOLS_AFTER = 136, 137
ALIASES_BEFORE, ALIASES_AFTER = 102, 112
DECLARATIONS_BEFORE, DECLARATIONS_AFTER = 22, 23
ADVERTISED_BEFORE, ADVERTISED_AFTER = 32, 23
# Four of the ten had a DESCRIPTIONS row (`load_skill`'s stays with the name);
# the cluster adds one.
DESCRIPTIONS_BEFORE, DESCRIPTIONS_AFTER = 27, 24
# One of the ten had a keyword row (`watch_system_condition`), and `load_skill`
# keeps its own.
KEYWORDS_BEFORE, KEYWORDS_AFTER = 24, 24
# The router tokens `build_tools` produces for the cluster: the row plus
# the cluster's own name, which is the only part `build_tools` splits out.
# Measured on this tree at 26; two act spellings (`autocorrect`, `publish`) were
# then added to the row, because every other act name was already a token and a
# model that copies the act out of the cluster line should be able to find it.
# The row is a value, so `KEYWORDS_AFTER` (row count) is unmoved by it.
BUILT_KEYWORDS_AFTER = 28
# The legs that read the tree, rather than this cluster's own delta, use the live
# census below. The Phase 6b `calendar` cluster added one declaration, one valid
# name, one advertised row and one row to each catalog table, and no alias row,
# because it retires no spelling at all. The pair above stays the history
# `test_the_chain_arithmetic_closes` reads.
# `presence` raised the live census to 25 on 2026-12-14: it is the first row a
# `tools/` file declares, so the census now counts two kinds of site.
DECLARATIONS_NOW, VALID_TOOLS_NOW = 25, 139
ADVERTISED_NOW, DESCRIPTIONS_NOW, KEYWORDS_NOW = 25, 26, 26

# The pre-collapse read-only statement, recorded here because the live set no
# longer holds it once the spec states the act.
READ_ONLY_MEMBER_BEFORE = frozenset({"clipboard_read"})


def _call(action, text=None):
    payload = {"action": action}
    argument = SAMPLE[action] if text is None else text
    if argument or text is not None:
        payload["input"] = argument
    return {"tool": CLUSTER, **payload}


def _flat(name, text=...):
    """A retired spelling, in the flat shape that name always took."""
    argument = SAMPLE[RETIRED[name]] if text is ... else text
    if not argument:
        return {"tool": name}
    return {"tool": name, "input": argument}


def _spec():
    return agent.TOOL_REGISTRY.get(CLUSTER)


def _toolspec_sites():
    """Tool declarations by AST, in agent.py and in tools/."""
    return _census.sites()


def _live_counts():
    return {
        "aliases": len(tool_registry.ALIASES),
        "valid_tools": len(agent.VALID_TOOLS),
        "registry": len(agent.TOOL_REGISTRY),
        "advertised": len([n.strip()
                           for n in agent._PROMPT_TOOL_NAMES.split(",")]),
        "descriptions": len(pc.DESCRIPTIONS),
        "keywords": len(pc.EXTRA_KEYWORDS),
        "file_tools": len(pc.FILE_TOOLS),
        "os_tools": len(pc.OS_TOOLS),
    }


class SkillsRegistryTests(unittest.TestCase):
    def test_the_cluster_is_registered(self):
        self.assertIsNotNone(_spec())

    def test_the_collapse_adds_one_declaration(self):
        # The first cluster that is pure addition here: no member of `skills` ever
        # carried a `ToolSpec`, so nothing retires and one arrives.
        self.assertEqual(len(_toolspec_sites()), DECLARATIONS_NOW)
        self.assertEqual(len(agent.TOOL_REGISTRY), DECLARATIONS_NOW)

    def test_no_member_is_registered_anymore(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIsNone(agent.TOOL_REGISTRY.get(old))

    def test_the_collapse_adds_exactly_one_valid_name(self):
        self.assertEqual(len(agent.VALID_TOOLS), VALID_TOOLS_NOW)
        self.assertIn(CLUSTER, agent.VALID_TOOLS)

    def test_the_members_stay_valid_names(self):
        # A retired spelling has to stay valid for `actions_from_tool_calls` and
        # for the recorded prompts that still spell it.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, agent.VALID_TOOLS)

    def test_the_members_leave_the_advertised_line(self):
        names = [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")]
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, names)
        self.assertEqual(len(names), ADVERTISED_NOW)

    def test_the_cluster_is_advertised(self):
        self.assertIn(CLUSTER,
                      [n.strip() for n in agent._PROMPT_TOOL_NAMES.split(",")])

    def test_the_spec_describes_every_action_in_words(self):
        description = _spec().description
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, description)

    def test_the_spec_declares_the_worst_act_as_its_class(self):
        # `ToolSpec.__post_init__` refuses anything else, so this is a statement
        # about which acts are in the map, not about the number typed in the file.
        self.assertEqual(_spec().effect_class, "system_control")
        self.assertEqual(
            va.tool_is_read_only(CLUSTER, {"action": "clipboard_read"}), True)
        self.assertEqual(
            va.tool_is_read_only(CLUSTER, {"action": "publish"}), False)

    def test_the_timeout_is_the_slowest_inherited_bound(self):
        # The two maps acts send through `telegram_user.send_telegram_tool`, the
        # same transport the `telegram` cluster budgets at 45; Typefully posts at
        # 15 (typefully_tool.py:30,44,64) and the eight local acts need no network
        # budget at all. So 45 is inherited, not invented.
        self.assertEqual(_spec().timeout, 45)
        self.assertEqual(agent.TOOL_REGISTRY.get("telegram").timeout, 45)

    def test_the_cluster_takes_an_envelope_not_a_bare_string(self):
        self.assertIn(CLUSTER, agent.OBJECT_INPUT_TOOLS)

    def test_no_member_is_an_object_input_member(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, agent.OBJECT_INPUT_TOOLS)

    def test_the_schema_lists_the_actions_and_requires_one(self):
        schema = _spec().input_schema
        self.assertEqual(schema["properties"]["action"]["enum"], sorted(ACTIONS))
        self.assertEqual(schema["required"], ["action"])

    def test_the_schema_types_the_input_as_text(self):
        # Eight of the ten acts hand their argument to a parser or a network
        # helper (the two that take nothing are `clipboard_read` and `unwatch`), so
        # a dict reaching one would raise instead of being refused.
        self.assertEqual(_spec().input_schema["properties"]["input"],
                         {"type": "string"})

    def test_a_native_call_reaches_the_handler_with_its_action(self):
        envelope = {"action": "maps_link", "input": "Kuala Lumpur"}
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER, "arguments": json.dumps(envelope)}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=agent.OBJECT_INPUT_TOOLS)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": envelope}])
        with mock.patch.object(agent, "send_maps_url",
                               return_value="PATCHED") as handler:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        handler.assert_called_once_with("Kuala Lumpur")

    def test_the_act_is_lost_without_the_envelope_row(self):
        # The counterfactual that keeps the leg above from being vacuous.
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": CLUSTER,
                         "arguments": json.dumps({"action": "maps_link",
                                                 "input": "Kuala Lumpur"})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            object_input_tools=())
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "input": "Kuala Lumpur"}])
        with mock.patch.object(agent, "send_maps_url") as handler:
            out = agent._execute_tool_impl(actions[0])
        self.assertIn("ERROR", out)
        handler.assert_not_called()

    def test_a_retired_name_arrives_native_as_the_cluster_act(self):
        message = {"tool_calls": [{
            "id": "call_0", "type": "function",
            "function": {"name": "stop_watching",
                         "arguments": json.dumps({})}}]}
        actions, errors = native_tools.actions_from_tool_calls(
            message, valid_names=agent.VALID_TOOLS, allowed=[CLUSTER],
            aliases=tool_registry.ALIASES)
        self.assertEqual(errors, [])
        self.assertEqual(actions, [{"tool": CLUSTER, "action": "unwatch",
                                   "input": ""}])
        with mock.patch.object(agent, "stop_watching",
                               return_value="PATCHED") as handler:
            self.assertEqual(agent._execute_tool_impl(actions[0]), "PATCHED")
        handler.assert_called_once_with()


class SkillsAliasTests(unittest.TestCase):
    def test_the_collapse_adds_exactly_ten_alias_rows(self):
        self.assertEqual(len(tool_registry.ALIASES), ALIASES_AFTER)

    def test_each_retired_name_resolves_to_its_action(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(call_action(old, "x"), (CLUSTER, action))

    def test_a_retired_name_still_dispatches_to_its_handler(self):
        for old, action in RETIRED.items():
            if action == "publish":
                continue
            with self.subTest(name=old):
                with mock.patch.object(agent, TEXT_RECEIVERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(_flat(old))
                self.assertEqual(out, "OK")
                if action in TEXT_ACTS:
                    handler.assert_called_once_with(SAMPLE[action])
                else:
                    handler.assert_called_once_with()

    def test_a_retired_clipboard_read_still_takes_no_argument(self):
        # The flat arm called `clipboard_read()` with nothing at all, so an
        # argument-carrying retired call must not start passing one.
        with mock.patch.object(agent, "clipboard_read",
                               return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl({"tool": "clipboard_read",
                                          "input": "ignore me"}), "OK")
        handler.assert_called_once_with()

    def test_the_handler_functions_stay_reachable(self):
        # The GUI and the model-advice path read these off the module, and each is
        # now simultaneously an ALIASES key and what the cluster dispatches to.
        for handler in list(HANDLERS.values()) + ["load_skill_tool"]:
            with self.subTest(handler=handler):
                self.assertTrue(callable(getattr(agent, handler, None)))

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(agent, "clipboard_write") as handler:
            out = agent.execute_tool({"tool": CLUSTER, "action": "delete",
                                      "input": "x"})
        self.assertIn("ERROR", out)
        self.assertIn(CLUSTER, out)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)
        handler.assert_not_called()


class SkillsDispatchTests(unittest.TestCase):
    def test_each_action_reaches_its_handler_with_the_input(self):
        for action in TEXT_ACTS:
            if action == "publish":
                continue
            with self.subTest(action=action):
                with mock.patch.object(agent, TEXT_RECEIVERS[action],
                                       return_value="OK") as handler:
                    self.assertEqual(agent._execute_tool_impl(_call(action)),
                                     "OK")
                handler.assert_called_once_with(SAMPLE[action])

    def test_an_argument_free_act_needs_no_input_key(self):
        for action in SILENT_ACTS:
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK") as handler:
                    out = agent._execute_tool_impl(
                        {"tool": CLUSTER, "action": action})
                self.assertEqual(out, "OK")
                handler.assert_called_once_with()

    def test_the_manage_act_still_pads_three_fields(self):
        # The retired arm padded `parts` to three before calling, so a one-field
        # argument must reach the handler with the two defaults, not as an error.
        with mock.patch.object(agent, "skill_manage",
                               return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl(_call("manage", "list")), "OK")
        handler.assert_called_once_with("list", "", "")

    def test_the_manage_act_splits_name_and_content(self):
        with mock.patch.object(agent, "skill_manage",
                               return_value="OK") as handler:
            agent._execute_tool_impl(_call("manage", "create|demo|BODY"))
        handler.assert_called_once_with("create", "demo", "BODY")

    def test_the_publish_act_keeps_the_hidden_queue_submode(self):
        # The leading token decides the branch inside the retired arm, so `queue`
        # is not a new act: splitting it out would strand every recorded prompt
        # that spells `post_to_social("queue")`.
        with mock.patch.object(typefully_tool, "list_queue",
                               return_value="QUEUE") as queue:
            self.assertEqual(
                agent._execute_tool_impl(_call("publish", "queue")), "QUEUE")
        queue.assert_called_once_with()

    def test_the_publish_act_still_needs_content(self):
        with mock.patch.object(typefully_tool, "post_to_social") as post:
            out = agent._execute_tool_impl(_call("publish", "post|"))
        self.assertIn("ERROR", out)
        post.assert_not_called()

    def test_the_publish_act_defers_the_schedule_to_the_gate(self):
        # The act parses the same three fields the retired arm parsed, but the
        # library call is the gate's, not the parser's: a `post` spelling now stops
        # at the preview, so this leg pins that the split is unchanged and that the
        # preview repeats the time the caller asked for.
        with mock.patch.object(typefully_tool, "post_to_social") as post:
            out = agent._execute_tool_impl(
                _call("publish", "post|hello|2026-12-09T09:00"))
        post.assert_not_called()
        self.assertIn("hello", out)
        self.assertIn("2026-12-09T09:00", out)

    def test_a_watch_condition_without_three_fields_is_refused(self):
        # The retired arm required exactly three fields; a cluster floor would
        # have let two through to a handler that unpacks three.
        with mock.patch.object(agent, "watch_system_condition") as handler:
            out = agent._execute_tool_impl(_call("watch_condition", "cpu|90"))
        self.assertIn("ERROR", out)
        handler.assert_not_called()

    def test_a_watch_condition_reaches_the_handler_as_three_arguments(self):
        with mock.patch.object(agent, "watch_system_condition",
                               return_value="OK") as handler:
            self.assertEqual(
                agent._execute_tool_impl(
                    _call("watch_condition", "cpu|90|High CPU")), "OK")
        handler.assert_called_once_with("cpu", "90", "High CPU")

    def test_a_bare_string_is_not_guessed_into_an_act(self):
        # The envelope carries the choice, so a model that forgets it has to see a
        # refusal naming the actions rather than a silent best guess.
        out = agent._execute_tool_impl({"tool": CLUSTER, "input": "list"})
        self.assertIn("ERROR", out)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, out)

    def test_a_patched_handler_answers_a_cluster_call(self):
        # Live lookup, not import-time binding: patching the module attribute is
        # what every other cluster suite relies on, and what the GUI's own test
        # seams depend on.
        with mock.patch.object(agent, "clipboard_write",
                               return_value="PATCHED") as handler:
            self.assertEqual(
                agent._execute_tool_impl(_call("clipboard_write", "x")),
                "PATCHED")
        handler.assert_called_once_with("x")

    def test_the_envelope_text_is_not_confused_with_an_action(self):
        # `manage` and `autocorrect` both take text that reads like a verb, so the
        # act must come from the `action` key only.
        with mock.patch.object(agent, "whitelist",
                               return_value="OK") as handler:
            agent._execute_tool_impl(_call("autocorrect", "list"))
        handler.assert_called_once_with("list")

    def test_no_act_issues_a_network_call_in_a_unit_run(self):
        for action in ACTIONS:
            if action in ("publish", "maps_link", "maps_links"):
                continue
            with self.subTest(action=action):
                with mock.patch.object(agent, HANDLERS[action],
                                       return_value="OK"):
                    self.assertEqual(
                        agent._execute_tool_impl(_call(action)), "OK")


class SkillsPublishGateTests(unittest.TestCase):
    """Roadmap Phase 10: the third outbound channel gets the shape Gmail proved.

    The grammar decides the spelling. `publish` receives the pipe-delimited text the
    retired `post_to_social` arm received, and its leading token already picks the
    branch, so the ask is a token -- the way the `telegram` delete spells it -- and
    not a dict key the way a gmail send does. It cannot ride at the end: the split is
    `maxsplit=2` so a schedule keeps everything after the second bar, and a trailing
    token would be swallowed into that field.

    The library is the seam, not the API. `post_to_social` is patched, so every leg
    here proves the gate ran with no key, no socket and no draft, and the dialog is a
    recorder rather than a window.
    """

    def setUp(self):
        agent.reset_typefully_publishes()
        self.addCleanup(agent.reset_typefully_publishes)
        self.posted = []
        self.dialog = []
        patch = mock.patch.object(typefully_tool, "post_to_social",
                                  side_effect=self._fake_post)
        patch.start()
        self.addCleanup(patch.stop)

    def _fake_post(self, content, schedule=None):
        """The library's own two success sentences, chosen by the same argument."""
        self.posted.append((content, schedule))
        if schedule:
            return f"Draft d{len(self.posted)} scheduled for {schedule}."
        return f"Draft d{len(self.posted)} created (not yet scheduled)."

    def approve(self, answer=True):
        def _ask(objective, actions, kind="action", timeout=120):
            self.dialog.append((kind, objective, actions))
            return answer

        patch = mock.patch.object(agent.kali_bus, "request_action_approval",
                                  side_effect=_ask)
        patch.start()
        self.addCleanup(patch.stop)

    def ask(self, text):
        return agent._execute_tool_impl(_call("publish", text))

    def test_a_post_spelling_previews_and_never_asks(self):
        # No dialog and no budget spent: the preview is the call the model is
        # supposed to make first, so it has to stay cheap to repeat.
        self.approve()
        out = self.ask("post|hello world")
        self.assertIn("Not posted", out)
        self.assertIn("hello world", out)
        self.assertEqual(self.posted, [])
        self.assertEqual(self.dialog, [])

    def test_the_preview_tells_the_model_how_to_ask(self):
        # Without the way through, the next word a model reaches for is the
        # self-approval token this gate refuses.
        out = self.ask("post|hello world|now")
        self.assertIn("execute|", out)
        self.assertIn("skills", out)

    def test_an_execute_with_nothing_listening_sends_nothing(self):
        # The fail-closed half of §7.3: a headless run has no listener, so
        # `request_action_approval` answers no and no draft is made. This leg
        # patches the recorder out and drives the real relay.
        self.approve(False)
        self.dialog.clear()
        with mock.patch.object(agent.kali_bus, "_listener", None):
            out = self.ask("execute|hello world")
        self.assertIn("not approved", out)
        self.assertEqual(self.posted, [])

    def test_a_denial_posts_nothing_and_spends_no_budget(self):
        # Three nos must not lock out a fourth ask the user might have approved.
        self.approve(False)
        out = self.ask("execute|hello world")
        self.assertIn("not approved", out)
        self.assertEqual(self.posted, [])
        self.assertEqual(agent._TYPEFULLY_PUBLISHES["count"], 0)

    def test_an_approval_posts_once_and_counts(self):
        self.approve(True)
        out = self.ask("execute|hello world|2026-12-20T09:00")
        self.assertIn("Draft d1 scheduled", out)
        self.assertEqual(self.posted, [("hello world", "2026-12-20T09:00")])
        self.assertEqual(agent._TYPEFULLY_PUBLISHES["count"], 1)

    def test_the_dialog_names_the_channel_and_shows_the_text(self):
        self.approve(True)
        self.ask("execute|hello world|now")
        kind, objective, actions = self.dialog[0]
        self.assertEqual(kind, "typefully")
        self.assertIn("Typefully", objective)
        self.assertIn("hello world", repr(actions))

    def test_the_cap_blocks_the_fourth_ask_before_the_dialog(self):
        # Checked before the dialog, so a turn that has spent its budget cannot open
        # a window it will not act on.
        self.approve(True)
        for _ in range(agent.TYPEFULLY_PUBLISH_LIMIT):
            self.ask("execute|hello world")
        self.assertEqual(len(self.dialog), agent.TYPEFULLY_PUBLISH_LIMIT)
        out = self.ask("execute|hello world")
        self.assertIn("ERROR", out)
        self.assertEqual(len(self.dialog), agent.TYPEFULLY_PUBLISH_LIMIT)
        self.assertEqual(len(self.posted), agent.TYPEFULLY_PUBLISH_LIMIT)

    def test_the_cap_resets_at_the_turn_boundary(self):
        self.approve(True)
        for _ in range(agent.TYPEFULLY_PUBLISH_LIMIT):
            self.ask("execute|hello world")
        agent.reset_typefully_publishes()
        self.assertEqual(agent._TYPEFULLY_PUBLISHES["count"], 0)
        self.assertIn("Draft d4", self.ask("execute|hello world"))

    def test_the_reset_runs_beside_the_other_per_turn_resets(self):
        source = AGENT_PY.read_text(encoding="utf-8")
        at = source.index("    reset_gmail_sends()\n")
        self.assertIn("    reset_typefully_publishes()\n", source[at:at + 200])

    def test_a_model_written_confirm_is_never_approval(self):
        # The token the retired grammar used to mean "do it" is exactly what a
        # model can write for itself, in the mode slot or the trailing one.
        self.approve(True)
        for text in ("confirm|hello world", "post|hello world|confirm",
                     "execute|hello world|confirm"):
            with self.subTest(text=text):
                out = self.ask(text)
                self.assertIn("ERROR", out)
                self.assertIn("not user approval", out)
        self.assertEqual(self.posted, [])
        self.assertEqual(self.dialog, [])

    def test_the_queue_read_still_never_asks(self):
        with mock.patch.object(typefully_tool, "list_queue",
                               return_value="QUEUE") as queue:
            self.assertEqual(self.ask("queue"), "QUEUE")
        queue.assert_called_once_with()
        self.assertEqual(self.dialog, [])
        self.assertEqual(self.posted, [])

    def test_a_blank_or_contentless_ask_is_refused_not_dialoged(self):
        self.approve(True)
        for text in ("execute|", "post|", "execute"):
            with self.subTest(text=text):
                self.assertIn("ERROR", self.ask(text))
        self.assertEqual(self.posted, [])
        self.assertEqual(self.dialog, [])


class SkillsBatchTests(unittest.TestCase):
    def _mode(self, items):
        return tool_registry.batch_execution_mode(items, agent.TOOL_REGISTRY)

    def test_the_read_act_batches_in_parallel(self):
        # `clipboard_read` is the cluster's only read_only act, so the only parallel
        # batch `skills` can form is that act twice. Pairing it with any sibling
        # refuses, which is the leg below.
        mode, refusal = self._mode([
            _call("clipboard_read"),
            _call("clipboard_read"),
        ])
        self.assertEqual((mode, refusal), (tool_registry.BATCH_PARALLEL, None))

    def test_a_send_act_never_batches_with_the_read(self):
        mode, refusal = self._mode([
            _call("clipboard_read"),
            _call("maps_link", "Kuala Lumpur"),
        ])
        self.assertNotEqual(mode, tool_registry.BATCH_PARALLEL)

    def test_a_write_act_alongside_the_read_does_not_batch(self):
        mode, refusal = self._mode([
            _call("clipboard_read"),
            _call("clipboard_write", "x"),
        ])
        self.assertNotEqual(mode, tool_registry.BATCH_PARALLEL)

    def test_a_retired_spelling_batches_like_the_cluster(self):
        mode, refusal = self._mode([
            {"tool": "clipboard_read"},
            {"tool": "clipboard_write", "input": "x"},
        ])
        self.assertNotEqual(mode, tool_registry.BATCH_PARALLEL)

    def test_the_batch_cap_applies_to_the_cluster(self):
        items = [_call("clipboard_read")] * (tool_registry.MAX_BATCH_ACTIONS + 1)
        mode, refusal = self._mode(items)
        self.assertIsNone(mode)
        self.assertEqual(refusal, tool_registry.BATCH_SIZE_ERROR)


class SkillsEffectClassTests(unittest.TestCase):
    def test_each_act_carries_its_own_class(self):
        spec = _spec()
        for action, effect in EFFECTS.items():
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}), effect)

    def test_an_unknown_action_keeps_the_declared_worst(self):
        self.assertEqual(effective_effect_class(_spec(), {"action": "nope"}),
                         "system_control")

    def test_the_action_effects_map_is_the_whole_act_list(self):
        # `action_effects` keys must be declared actions, and an act left out of
        # the map silently inherits `system_control`.
        self.assertEqual(set(_spec().action_effects), set(ACTIONS))

    def test_a_retired_spelling_reports_the_same_class_as_the_cluster(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(
                    effective_effect_class(_spec(), {"action": action}),
                    EFFECTS[action])

    def test_only_clipboard_read_was_stated_read_only_before(self):
        # Parity for one name: the legacy list already answered it, and the spec
        # row says the same thing, so the verdict does not move. The other nine
        # arrive at a stated class for the first time.
        self.assertEqual(set(RETIRED) & READ_ONLY_MEMBER_BEFORE,
                         {"clipboard_read"})
        self.assertEqual(
            effective_effect_class(_spec(), {"action": "clipboard_read"}),
            "read_only")

    def test_the_other_nine_were_never_stated_before(self):
        for old in RETIRED:
            if old == "clipboard_read":
                continue
            with self.subTest(name=old):
                self.assertNotIn(old, va.LEGACY_READ_ONLY_TOOLS)

    def test_clipboard_read_leaves_the_legacy_list(self):
        # The double-listing ruling: a name whose cluster states its effect has no
        # business also sitting in the fallback list.
        self.assertNotIn("clipboard_read", va.LEGACY_READ_ONLY_TOOLS)
        self.assertTrue(va.tool_is_read_only(CLUSTER,
                                             {"action": "clipboard_read"}))

    def test_the_cluster_is_not_a_polling_tool(self):
        # None of the ten had a spec, so the loop guard saw every one of them as a
        # plain call. Declaring polling would change repeat detection.
        spec = _spec()
        self.assertFalse(spec.is_polling)
        self.assertEqual(spec.polling_actions, frozenset())


class SkillsEvidenceTests(unittest.TestCase):
    def test_each_act_evidences_what_the_retired_name_did(self):
        for old, action in RETIRED.items():
            if old not in va.TOOL_EVIDENCE:
                continue
            with self.subTest(name=old):
                for probe in (SAMPLE[action], "", "list", "remove|word"):
                    self.assertEqual(
                        va._actions_for(CLUSTER, {"action": action,
                                                  "input": probe}),
                        va._actions_for(old, probe))

    def test_the_read_act_evidences_only_reading(self):
        self.assertNotIn((CLUSTER, "clipboard_read"),
                         va.DOMAIN_ACTION_EVIDENCE)
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "clipboard_read",
                                      "input": ""}),
            frozenset({va.READ_ACTION}))

    def test_the_unlisted_acts_evidence_nothing(self):
        # clipboard_write, manage's own listing and the two watcher acts have no
        # verb their retired name carried, exactly as before the collapse.
        for action in ("clipboard_write", "watch_condition"):
            with self.subTest(action=action):
                self.assertNotIn((CLUSTER, action), va.DOMAIN_ACTION_EVIDENCE)
                self.assertEqual(
                    va._actions_for(CLUSTER, {"action": action, "input": "x"}),
                    frozenset())

    def test_the_domain_rows_are_carried_by_identity(self):
        for old, action in RETIRED.items():
            if old not in va.TOOL_EVIDENCE:
                continue
            with self.subTest(name=old):
                self.assertIs(va.DOMAIN_ACTION_EVIDENCE[(CLUSTER, action)],
                              va.TOOL_EVIDENCE[old])

    def test_the_autocorrect_act_evidences_a_removal_in_the_real_grammar(self):
        # §14 item 77, ruled 2026-12-07: the matcher is fixed rather than carried.
        # `whitelist`'s grammar is `add <word>` / `remove <word>` / `list`, all
        # space-separated (agent.py:5405), so a removal is the only direction that
        # evidences anything and it must be distinguishable from an add. The pipe
        # spelling used to be the only input that returned `delete`, and it is one
        # the handler refuses outright, so it now evidences nothing.
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "autocorrect",
                                      "input": "remove sirhan"}),
            frozenset({"delete"}))
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "autocorrect",
                                      "input": "add sirhan"}),
            frozenset())
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "autocorrect",
                                      "input": "list"}),
            frozenset())
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "autocorrect",
                                      "input": "remove|sirhan"}),
            frozenset())
        # The retired flat spelling takes the same callable, so both routes agree.
        self.assertEqual(va._actions_for("whitelist", "remove sirhan"),
                         frozenset({"delete"}))

    def test_the_publish_act_evidences_an_approved_post_only(self):
        # Phase 10 retargets this leg on purpose. Before the gate the leading token
        # `post` meant the draft was already created, so it evidenced a publish.
        # Now `post` stops at a preview and only `execute` can reach the service, so
        # the token that proves something is the one that asked a human.
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "publish",
                                      "input": "post|hello"}),
            frozenset())
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "publish",
                                      "input": "execute|hello"}),
            frozenset({"publish"}))
        self.assertEqual(
            va._actions_for(CLUSTER, {"action": "publish", "input": "queue"}),
            frozenset())

    def supported(self, text, output):
        engine = va.build_engine(
            [(CLUSTER, {"action": "publish", "input": text}, output)])
        return va.reply_is_supported(engine, "I published the post.")

    def test_a_typefully_receipt_proves_a_post(self):
        # Positive control: a receipt gate that matched nothing would keep an honest
        # "posted it" unsent, and refusals alone cannot tell that apart.
        for output in ("Draft d1 scheduled for 2026-12-20T09:00.",
                       "Draft d1 created (not yet scheduled)."):
            with self.subTest(output=output):
                self.assertTrue(self.supported("execute|hello", output))

    def test_a_preview_or_a_denial_proves_no_post(self):
        for output in ("Not posted -- this is what would go out:\nhello",
                       "Publish was not approved; nothing was posted.",
                       "ERROR: TYPEFULLY_KEY not set.",
                       "Draft created (d1) but scheduling failed: 500"):
            with self.subTest(output=output.splitlines()[0]):
                self.assertFalse(self.supported("execute|hello", output))

    def test_the_receipt_must_be_a_draft_the_service_named(self):
        # The verb token alone is not a receipt: a line that only talks about a draft
        # id, or carries `None` where the id belongs, proves nothing.
        for output in ("Draft None created (not yet scheduled).",
                       "Draft  scheduled for now.",
                       "I made a draft, id d1"):
            with self.subTest(output=output):
                self.assertFalse(self.supported("execute|hello", output))

    def test_the_flat_rows_are_kept(self):
        # The rows stay so a recorded transcript that spells the old name still
        # resolves; deleting them is the loss the `security_lab` suite recorded.
        # Three of the ten never had a row at all -- `clipboard_read`,
        # `clipboard_write` and `watch_system_condition` were visible to the verifier
        # only through `LEGACY_READ_ONLY_TOOLS`, which is why the collapse adds a
        # domain row for neither of them.
        for old in RETIRED:
            if old in ("clipboard_read", "clipboard_write",
                       "watch_system_condition"):
                continue
            with self.subTest(name=old):
                self.assertIn(old, va.TOOL_EVIDENCE)

    def test_a_retired_name_still_evidences_inside_an_object_envelope(self):
        # `call_action` now answers a cluster pair for these names, so
        # `goal_verification` hands the recorded arguments through as the object
        # they were stored in instead of unwrapping `input`. The flat verb
        # matchers still expect the text the standalone tool received, so the
        # unwrap has to happen in the adapter, not in the caller.
        for old, action in RETIRED.items():
            if old not in va.TOOL_EVIDENCE:
                continue
            text = SAMPLE[action]
            with self.subTest(name=old):
                self.assertEqual(
                    va._actions_for(old, {"input": text}),
                    va._actions_for(old, text))


class SkillsGroupGateTests(unittest.TestCase):
    """The group seat. One of the eleven had it, and that one stayed standalone."""

    def test_no_member_is_group_safe(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertFalse(agent._group_call_allowed(old, "x"))

    def test_the_cluster_is_not_group_safe(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed(CLUSTER, {"action": action}))
        self.assertNotIn(CLUSTER, agent.SAFE_GROUP_TOOLS)
        self.assertNotIn(CLUSTER, agent.GROUP_SAFE_ACTIONS)

    def test_load_skill_keeps_its_whole_tool_group_seat(self):
        # The carve-out is only real if the seat survives: `load_skill` has no
        # `GROUP_SAFE_ACTIONS` row, so the whole tool is group-safe.
        self.assertIn("load_skill", agent.SAFE_GROUP_TOOLS)
        self.assertNotIn("load_skill", agent.GROUP_SAFE_ACTIONS)
        self.assertTrue(agent._group_call_allowed("load_skill", "core_tools"))

    def test_the_group_allowlist_is_unchanged(self):
        self.assertEqual(agent.SAFE_GROUP_TOOLS, {
            "chat", "web", "info", "show_last_result", "images", "tasks",
            "memory", "load_skill",
        })

    def test_the_group_prompt_does_not_advertise_the_cluster(self):
        self.assertNotIn(CLUSTER, agent._group_safe_names())

    def test_a_refusal_still_lists_the_safe_names(self):
        out = agent._group_refusal(CLUSTER, {"action": "publish"})
        self.assertIn(CLUSTER, out)
        for name in ("chat", "load_skill"):
            with self.subTest(name=name):
                self.assertIn(name, out)

    def test_the_block_list_uses_the_whole_cluster_idiom(self):
        # The gate refuses this cluster by its bare name: line 296 only quotes an
        # act back when the cluster has a `GROUP_SAFE_ACTIONS` row, and it has
        # none. An act-quoted line in the prompt would teach a spelling the model
        # never sees echoed, and would read as if the other nine acts were allowed.
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        block = prompt[prompt.index("BLOCKED in groups"):]
        self.assertIn(", skills (any action, including the clipboard)", block)
        self.assertNotIn("skills[", block)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, block)
        # The emphasis that put the clipboard on this line survives as prose.
        self.assertIn("clipboard", block)


class SkillsRouterTests(unittest.TestCase):
    """`load_skill` is load-bearing in the router, which is the carve-out."""

    def test_the_router_still_injects_load_skill(self):
        prompt, tools = agent._route_prompt("paste that for me")
        names = [tool.name for tool in tools]
        self.assertIn("load_skill", names)
        self.assertIn("- load_skill:", prompt)

    def test_the_router_advertises_the_cluster_once(self):
        prompt, tools = agent._route_prompt("copy this to the clipboard")
        names = [tool.name for tool in tools]
        self.assertEqual(names.count(CLUSTER), 1)
        self.assertIn(f"- {CLUSTER}:", prompt)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, names)

    def test_a_raw_load_skill_call_still_parses(self):
        # The escape hatch at agent.py:1895-1900 authorizes `load_skill` by name,
        # so the name has to stay a valid tool.
        self.assertIn("load_skill", agent.VALID_TOOLS)
        self.assertNotIn("load_skill", tool_registry.ALIASES)

    def test_the_manual_teaching_line_names_load_skill(self):
        self.assertIn('load_skill("local:core_tools")', agent.TOOL_DESCRIPTIONS)


class SkillsStepLineTests(unittest.TestCase):
    """`Action:` heads are a parsed interface, not prose."""

    def test_the_head_carries_the_action_for_both_spellings(self):
        self.assertEqual(
            native_tools.step_head(CLUSTER, {"action": "manage"}),
            "skills[manage]")
        self.assertEqual(native_tools.step_head("skill_manage", "list"),
                         "skill_manage[manage]")

    def test_an_argument_free_act_still_names_its_action(self):
        for action in SILENT_ACTS:
            with self.subTest(action=action):
                self.assertEqual(
                    native_tools.step_head(CLUSTER, {"action": action}),
                    f"{CLUSTER}[{action}]")

    def test_a_cluster_head_parses_back_to_the_cluster_and_act(self):
        line = "Action: skills[watch](C:/Temp/x) -> Result: watching"
        self.assertEqual(native_tools.parse_action_line(line),
                         {"tool": "skills", "action": "watch",
                          "input": "C:/Temp/x", "result": "watching"})

    def test_an_old_log_line_still_parses(self):
        line = "Action: watch_folder(C:/Temp/x) -> Result: watching"
        parsed = native_tools.parse_action_line(line)
        self.assertEqual(parsed["tool"], "watch_folder")
        self.assertIsNone(parsed["action"])

    @staticmethod
    def _literal_hits(path, source):
        found = []
        names = list(RETIRED) + [CLUSTER]
        for line_no, line in enumerate(source.splitlines(), 1):
            for name in names:
                for needle in (f'"{name}("', f"'{name}('",
                               f'"{name}[', f"'{name}["):
                    if needle in line:
                        found.append(f"{path.name}:{line_no}:{name}")
        return found

    def test_no_consumer_matches_a_member_name_by_literal(self):
        hits = []
        for path in sorted(ROOT.glob("*.py")):
            if path.name == Path(__file__).name:
                continue
            hits.extend(self._literal_hits(path, path.read_text(encoding="utf-8")))
        self.assertEqual(hits, [], f"literal name matches: {hits}")

    def test_the_literal_matcher_sees_a_call_shape_when_one_exists(self):
        fake = Path("fake_consumer.py")
        source = ('PROMPT = "whitelist[autocorrect]"\n'
                  "LEGACY = 'stop_watching('\n"
                  'ok = skills["action"]\n')
        self.assertEqual(self._literal_hits(fake, source),
                         ["fake_consumer.py:1:whitelist",
                          "fake_consumer.py:2:stop_watching"])

    def test_the_dispatcher_no_longer_branches_on_a_member_name(self):
        source = AGENT_PY.read_text(encoding="utf-8")
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)
                self.assertNotIn(f'tool == "{old}"', source)

    def test_the_dispatcher_still_branches_on_load_skill(self):
        # The carve-out is only real if the legacy arm survives with it.
        self.assertIn("tool == 'load_skill'", AGENT_PY.read_text(encoding="utf-8"))

    def test_the_mood_note_path_still_sees_a_cluster_call(self):
        with mock.patch.object(agent, "clipboard_read", return_value="OK"):
            with mock.patch.object(agent, "note_tool_result") as note:
                agent.execute_tool(_call("clipboard_read"))
        note.assert_called_once_with("OK")


class SkillsCatalogTests(unittest.TestCase):
    def test_the_cluster_has_a_description_row(self):
        self.assertIn(CLUSTER, pc.DESCRIPTIONS)

    def test_the_member_description_rows_are_gone(self):
        for old in RETIRED:
            if old == "load_skill":
                continue
            with self.subTest(name=old):
                self.assertNotIn(old, pc.DESCRIPTIONS)
        self.assertEqual(len(pc.DESCRIPTIONS), DESCRIPTIONS_NOW)

    def test_load_skill_keeps_its_description_row(self):
        self.assertIn("load_skill", pc.DESCRIPTIONS)

    def test_the_cluster_has_keyword_reach(self):
        self.assertIn(CLUSTER, pc.EXTRA_KEYWORDS)
        self.assertEqual(len(pc.EXTRA_KEYWORDS), KEYWORDS_NOW)

    def test_the_free_tokens_the_names_carried_are_all_replaced(self):
        # Each retired name got these from its own spelling; `build_tools` splits
        # the cluster name instead, so the row has to carry them.
        carried = set(pc.EXTRA_KEYWORDS[CLUSTER])
        carried.update(part for part in CLUSTER.split("_") if part)
        for token in ("clipboard", "folder", "watching", "condition", "post",
                      "social", "maps", "url", "list", "manage", "skill",
                      "whitelist", "system", "send", "stop", "read", "write"):
            with self.subTest(token=token):
                self.assertIn(token, carried)

    def test_the_retired_keyword_row_is_carried_over_whole(self):
        carried = set(pc.EXTRA_KEYWORDS[CLUSTER])
        for token in ("battery", "cpu", "ram", "notify", "notified", "alert",
                      "monitor", "watch"):
            with self.subTest(token=token):
                self.assertIn(token, carried)

    def test_the_member_keyword_rows_are_gone(self):
        for old in RETIRED:
            if old == "watch_system_condition":
                continue
            with self.subTest(name=old):
                self.assertNotIn(old, pc.EXTRA_KEYWORDS)

    def test_the_cluster_is_not_secretly_in_a_special_list(self):
        self.assertNotIn(CLUSTER, pc.FILE_TOOLS)
        self.assertNotIn(CLUSTER, pc.OS_TOOLS)
        self.assertNotIn(CLUSTER, pc.STREMIO_TOOLS)
        self.assertNotIn(CLUSTER, pc.SECURITY_TOOLS)
        self.assertNotIn(CLUSTER, pc.MUSIC_TOOLS)
        self.assertNotIn(CLUSTER, pc.INFO_TOOLS)

    def test_the_members_left_the_file_and_os_lists(self):
        self.assertFalse(set(pc.FILE_TOOLS) & set(RETIRED))
        self.assertFalse(set(pc.OS_TOOLS) & set(RETIRED))
        self.assertEqual(len(pc.FILE_TOOLS), 3)
        self.assertEqual(len(pc.OS_TOOLS), 7)

    def test_the_cluster_has_its_own_group_list(self):
        self.assertIn(CLUSTER, pc.SKILLS_TOOLS)
        self.assertEqual(len(pc.SKILLS_TOOLS), 1)

    def test_the_cluster_carries_both_rule_groups_the_members_carried(self):
        # `build_tools` is a first-match chain: `watch_folder` and `stop_watching`
        # reached `python` through `FILE_TOOLS`, and four names reached `os`
        # through `OS_TOOLS`. A branch that returned one would drop the other.
        built = pc.build_tools(frozenset({CLUSTER}))
        self.assertEqual(len(built), 1)
        self.assertEqual(sorted(built[0].rule_groups), ["os", "python"])

    def test_the_built_keyword_set_is_the_row_plus_the_name(self):
        built = pc.build_tools(frozenset({CLUSTER}))[0]
        self.assertEqual(len(built.keywords), BUILT_KEYWORDS_AFTER)
        self.assertIn("skills", built.keywords)

    def test_the_description_names_the_acts_it_documents(self):
        text = AGENT_PY.read_text(encoding="utf-8")
        start = text.index('name="skills"')
        block = text[start:start + 3000]
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(action, block)


class SkillsManualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = MANUAL.read_text(encoding="utf-8")

    def test_the_manual_teaches_the_cluster_spelling(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f"{CLUSTER}[{action}]", self.text)

    def test_the_manual_drops_the_retired_call_shapes(self):
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f'"tool":"{old}"', self.text)
                self.assertNotIn(f'{{"tool": "{old}"', self.text)
                self.assertNotIn(f"{old}(", self.text)

    def test_the_manual_keeps_the_word_whitelist_as_prose(self):
        # Line 115 uses "whitelist" about group permissions. The act is named
        # `autocorrect` so the tool spelling never collides with that sentence.
        self.assertIn("small whitelist of information tools", self.text)

    def test_the_manual_keeps_load_skill(self):
        self.assertIn("load_skill(input)", self.text)

    def test_the_manual_states_the_hidden_queue_submode(self):
        # The act argument still begins with its own verb, so the manual has to
        # teach `queue` or the model loses the only way to list the schedule.
        section = self.text.split("SOCIAL MEDIA POSTING\n", 1)[1].split(
            "\nSKILL MANAGEMENT", 1)[0]
        self.assertIn(f"{CLUSTER}[publish]", section)
        self.assertIn("queue", section)

    def test_the_manual_ratchet_holds(self):
        from tests.test_skills_integration import MANUAL_BASELINE_CHARS
        self.assertLessEqual(len(self.text), MANUAL_BASELINE_CHARS)

    def test_the_roadmap_still_carries_the_member_inventory(self):
        text = (ROOT / "docs" / "AGENTBOT_CAPABILITY_ROADMAP.md").read_text(
            encoding="utf-8")
        row = [l for l in text.splitlines() if l.startswith("| `skills`")]
        self.assertEqual(len(row), 1, row)
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertIn(old, row[0])


class SkillsPinTests(unittest.TestCase):
    """Every site anywhere that counts a number this collapse moves."""

    def test_the_census_covers_every_moved_figure(self):
        found = {metric for _rel, _line, metric, _value, _how in _all_pin_sites()}
        self.assertEqual(found, set(_live_counts()))

    def test_no_suite_anywhere_pins_a_pre_skills_count(self):
        live = _live_counts()
        stale = [(rel, line, metric, value) for rel, line, metric, value, _how
                 in _all_pin_sites() if value != live[metric]]
        self.assertEqual(stale, [], f"stale pins: {stale}")

    def test_the_before_figures_match_the_previous_cluster(self):
        self.assertEqual(ALIASES_BEFORE, 102)
        self.assertEqual(ADVERTISED_BEFORE, 32)
        self.assertEqual(DECLARATIONS_BEFORE, 22)
        self.assertEqual(VALID_TOOLS_BEFORE, 136)
        self.assertEqual(DESCRIPTIONS_BEFORE, 27)
        self.assertEqual(KEYWORDS_BEFORE, 24)

    def test_the_chain_arithmetic_closes(self):
        self.assertEqual(ALIASES_BEFORE + len(RETIRED), ALIASES_AFTER)
        self.assertEqual(VALID_TOOLS_BEFORE + 1, VALID_TOOLS_AFTER)
        self.assertEqual(DECLARATIONS_BEFORE + 1, DECLARATIONS_AFTER)
        self.assertEqual(ADVERTISED_BEFORE - len(RETIRED) + 1, ADVERTISED_AFTER)
        self.assertEqual(DESCRIPTIONS_BEFORE - 4 + 1, DESCRIPTIONS_AFTER)
        self.assertEqual(KEYWORDS_BEFORE - 1 + 1, KEYWORDS_AFTER)


class SkillsWiringTests(unittest.TestCase):
    def test_the_full_wiring_audit_reports_no_missing_tool(self):
        import audit_tools
        rows = audit_tools.audit_wiring_all(agent)
        self.assertEqual(len(rows), len(agent.VALID_TOOLS))
        bad = [row for row in rows if row[1] not in ("OK", "UNVERIFIED")]
        self.assertEqual(bad, [])

    def test_each_member_and_the_cluster_audit_clean(self):
        import audit_tools
        for name in list(RETIRED) + [CLUSTER]:
            with self.subTest(name=name):
                self.assertEqual(audit_tools.audit_wiring(name, agent), ("OK", ""))
                self.assertEqual(audit_tools.audit_tool(name, agent), ("OK", ""))

    def test_the_audit_target_map_no_longer_names_a_member(self):
        import audit_tools
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, audit_tools.SPECIAL_TARGETS)
        self.assertNotIn(CLUSTER, audit_tools.SPECIAL_TARGETS)

    def test_load_skill_keeps_its_audit_row(self):
        # The carved-out name still reaches a differently-spelled function.
        import audit_tools
        self.assertIn("load_skill", audit_tools.SPECIAL_TARGETS)

    def test_the_registry_census_names_the_cluster(self):
        from tests.test_tool_registry import AgentRegistryIntegrationTests as T
        self.assertIn(CLUSTER, T.CORE_TOOLS)
        self.assertEqual(set(agent.TOOL_REGISTRY.names), T.CORE_TOOLS)

    def test_the_retired_names_are_out_of_the_registry_inventory(self):
        from tests.test_tool_registry import AgentRegistryIntegrationTests as T
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, T.CORE_TOOLS)


if __name__ == "__main__":
    unittest.main()
