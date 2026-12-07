"""The `web` domain tool (roadmap Phase 1 step 6, spec §4 / §8 step 6).

Eleven names that all spell the internet — `search_web`, `read_and_summarize`,
`web_fetch`, `map_site`, `crawl_site`, `crawl_managed`, `deep_research`,
`open_website`, `google_search_and_open`, `browse_web`, `run_recipe` — become one
declaration whose `action` decides what happens. Three properties get the most
attention here, and each is a place this cluster differs from the three that
landed before it:

* `search_web` and `read_and_summarize` are group-chat safe while the other nine
  are not, so the group allowlist has to learn that a cluster is one name for
  several acts. Refusing the whole cluster would take web search away from every
  group turn; allowing the whole cluster would hand a group browser control.
* `crawl_managed` and `run_recipe` were never functions in `agent.py`: they are
  inline dispatcher branches. The collapse is where they gain a name, and the
  legs below pin that the branch logic moved verbatim.
* nine of the eleven were advertised with no schema, so they could not batch at
  all. They gain a per-action batch verdict, which is a deliberate widening and
  is pinned as one.

Run: python -m unittest tests.test_web_cluster -v
"""
import importlib
import inspect
import json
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
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, batch_execution_mode,
    effective_effect_class, effective_is_polling,
)

# The six actions that only come back with text.
READ_ACTIONS = ("search", "summarize", "fetch", "map", "crawl", "managed_crawl")
# The one action that writes a file the user keeps.
WRITE_ACTIONS = ("research",)
# Each one drives a browser or the desktop, so none may batch beside a read.
CONTROL_ACTIONS = ("open", "google_open", "browse", "recipe")
# The two members the group allowlist carried before the collapse.
GROUP_ACTIONS = ("search", "summarize")
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS + CONTROL_ACTIONS

# Every retired name, and the action it must resolve to.
RETIRED = {
    "search_web": "search",
    "read_and_summarize": "summarize",
    "web_fetch": "fetch",
    "map_site": "map",
    "crawl_site": "crawl",
    "crawl_managed": "managed_crawl",
    "deep_research": "research",
    "open_website": "open",
    "google_search_and_open": "google_open",
    "browse_web": "browse",
    "run_recipe": "recipe",
}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "search": "search_web",
    "summarize": "read_and_summarize",
    "fetch": "web_fetch",
    "map": "map_site",
    "crawl": "crawl_site",
    "managed_crawl": "crawl_managed_tool",
    "research": "deep_research",
    "open": "open_website",
    "google_open": "google_search_and_open",
    "browse": "browse_web",
    "recipe": "run_recipe_tool",
}

# The nine names that were advertised with no schema at all.
UNREGISTERED = tuple(name for name in RETIRED if name != "search_web")


def _call(action, text="example.com"):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "web", "action": action, "input": text}


def _spec():
    return agent.TOOL_REGISTRY.get("web")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it.

    JSON, because the payload of a cluster call is a dict and the legs below
    compare several identities as a set.
    """
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _words(text):
    return max(1, len(str(text).split()))


class WebRegistrationTests(unittest.TestCase):
    def test_web_is_one_declaration_with_eleven_actions(self):
        spec = _spec()
        self.assertIsNotNone(spec, "the web cluster is not registered")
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
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, _call(action)), "read_only")
        for action in CONTROL_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, _call(action)),
                    "system_control")

    def test_the_research_action_is_a_write_because_it_saves_a_report(self):
        # `deep_research` writes a .md file to Downloads, which is a mutation the
        # verifier can replay. It is not the browser control the rest of the
        # non-read actions are, so it cannot inherit the declared worst class.
        self.assertEqual(
            effective_effect_class(_spec(), _call("research", "gold")), "write")

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: a payload whose action the map does not know cannot be
        # treated as the search read.
        self.assertEqual(
            effective_effect_class(_spec(), _call("buy_domain")),
            "system_control")

    def test_no_web_action_polls(self):
        # Polling short-circuits the loop guard, and no web action is a sensor
        # read: a repeated search is the model stalling, not waiting.
        spec = _spec()
        self.assertFalse(spec.is_polling)
        self.assertEqual(spec.polling_actions, frozenset())
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(spec, _call(action)))

    def test_the_cluster_is_an_object_input_tool(self):
        # Without this the object envelope is flattened to a string by
        # `native_tools.actions_from_tool_calls` and the action is lost.
        self.assertIn("web", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("web", agent.VALID_TOOLS)

    def test_no_web_member_is_advertised_alongside_the_cluster(self):
        available = set(agent._available_tool_names())
        self.assertIn("web", available)
        for old in RETIRED:
            self.assertNotIn(old, available, old)
            self.assertIn(old, agent.VALID_TOOLS, old)

    def test_the_collapse_leaves_one_registry_entry_for_eleven_names(self):
        # Only `search_web` was registered, so the registry trades one
        # declaration for one, and the other ten gain their first schema.
        declared = set(agent.TOOL_REGISTRY.names)
        self.assertIn("web", declared)
        for old in RETIRED:
            self.assertNotIn(old, declared, old)

    def test_a_retired_name_is_not_still_advertised_by_the_native_catalog(self):
        heads = [spec["function"]["name"] for spec in native_tools.build_specs(
            agent._available_tool_names(), registry=agent.TOOL_REGISTRY)]
        self.assertIn("web", heads)
        for old in RETIRED:
            self.assertNotIn(old, heads, old)


class WebAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "web", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_the_alias_table_gains_only_domain_rows(self):
        # The `memory` collapse retired `remember_fact`, the last row that named
        # a tool instead of a cluster, so every alias carries an action.
        bare = {name for name, target in tool_registry.ALIASES.items()
                if isinstance(target, str)}
        self.assertEqual(bare, set())
        # 42 through the `web` cluster, plus the ten `tasks` names, the five
        # new `memory` names (`remember_fact` was already counted), the three
        # `gmail` names, the seven `telegram` names, the seven `media` names, the
        # five `documents` names, the three `desktop` names, the seven
        # `input_control` names, the four `images` names and the four
        # `security_lab` names.
        # The list above stops at `security_lab`; the `info` collapse then
        # added five rows (spec §9.21) and the `skills` collapse ten more
        # (spec §9.22), which is what the live total reads.
        self.assertEqual(len(tool_registry.ALIASES), 112)

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "search_web",
                               side_effect=lambda q: seen.append(q) or "RESULTS"):
            cluster = agent._execute_tool_impl(_call("search", "gold"))
            legacy = agent._execute_tool_impl(
                {"tool": "search_web", "input": "gold"})
        self.assertEqual(cluster, "RESULTS")
        self.assertEqual(legacy, "RESULTS")
        self.assertEqual(seen, ["gold", "gold"])

    def test_each_retired_name_reaches_its_own_handler(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda *_a, **_k: f"ran:{action}"):
                    result = agent._execute_tool_impl(
                        {"tool": old, "input": "example.com"})
                self.assertEqual(result, f"ran:{action}")

    def test_the_input_text_reaches_the_handler_unchanged(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg: f"got:{arg}") as run:
                    result = agent._execute_tool_impl(
                        _call(action, "a|b c"))
                run.assert_called_once_with("a|b c")
                self.assertEqual(result, "got:a|b c")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        with mock.patch.object(agent, "search_web",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("buy_domain"))
        self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_an_empty_input_is_refused_for_every_action(self):
        # Eleven members, eleven minimums of one character: an empty query, URL,
        # topic or recipe name reaches a handler that can only fail, and a blank
        # `browse` would drive the browser agent with no task.
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action, "   "))
                self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_a_legacy_name_cannot_borrow_a_worse_action(self):
        # A stored prompt written against `search_web` must not gain a browser
        # call through a sibling key.
        with mock.patch.object(agent, "search_web", return_value="RESULTS"):
            with mock.patch.object(agent, "open_website",
                                   side_effect=AssertionError("must not run")):
                result = agent._execute_tool_impl(
                    {"tool": "search_web", "action": "open", "input": "x"})
        self.assertEqual(result, "RESULTS")

    def test_managed_crawl_still_splits_the_url_from_the_mode(self):
        # The branch this action replaces parsed "url|mode" with maxsplit=1, so a
        # second pipe stays inside the mode. Moving it into a named function may
        # not change what the crawler receives.
        import crawl_managed as cm
        with mock.patch.object(cm, "crawl_managed",
                               return_value="CRAWLED") as crawl:
            result = agent._execute_tool_impl(
                _call("managed_crawl", "https://e.example|x|keep"))
        crawl.assert_called_once_with("https://e.example", "x|keep")
        self.assertEqual(result, "CRAWLED")

    def test_managed_crawl_without_a_mode_defaults_to_markdown(self):
        import crawl_managed as cm
        with mock.patch.object(cm, "crawl_managed",
                               return_value="CRAWLED") as crawl:
            agent._execute_tool_impl(_call("managed_crawl", " https://e.example "))
        crawl.assert_called_once_with("https://e.example", "markdown")

    def test_managed_crawl_with_an_empty_url_is_refused(self):
        import crawl_managed as cm
        with mock.patch.object(cm, "crawl_managed",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("managed_crawl", " |html"))
        self.assertIn("needs a URL", str(result))

    def test_a_recipe_name_is_stripped_before_the_recipe_lookup(self):
        import recipes
        with mock.patch.object(recipes, "run_recipe",
                               side_effect=lambda name: f"ran:{name}") as run:
            result = agent._execute_tool_impl(_call("recipe", "  news  "))
        run.assert_called_once_with("news")
        self.assertEqual(result, "ran:news")

    def test_the_two_inline_branches_are_no_longer_in_the_dispatcher(self):
        # Both were `elif tool == ...` blocks with an import inside them. A
        # cluster cannot reach them, so leaving them behind means dead code that
        # still looks like the live path.
        source = inspect.getsource(agent._execute_tool_impl)
        self.assertNotIn("elif tool == 'crawl_managed'", source)
        self.assertNotIn("elif tool == 'run_recipe'", source)

    def test_every_replaced_branch_is_gone_from_the_dispatcher(self):
        source = inspect.getsource(agent._execute_tool_impl)
        for old in RETIRED:
            self.assertNotIn(f"tool == '{old}'", source, old)
            self.assertNotIn(f'tool == "{old}"', source, old)


class WebBatchTests(unittest.TestCase):
    """The nine unregistered names gain a per-action batch verdict."""

    def mode(self, *calls):
        return batch_execution_mode(list(calls), agent.TOOL_REGISTRY)[0]

    def test_two_read_actions_in_one_cluster_batch_in_parallel(self):
        self.assertEqual(self.mode(_call("search"), _call("fetch")),
                         BATCH_PARALLEL)

    def test_the_map_and_crawl_reads_batch_together(self):
        self.assertEqual(self.mode(_call("map"), _call("crawl")),
                         BATCH_PARALLEL)

    def test_each_control_action_refuses_parallel_batching(self):
        for action in CONTROL_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.mode(_call("search"), _call(action)),
                                 BATCH_SEQUENTIAL)

    def test_the_research_write_refuses_parallel_batching(self):
        self.assertEqual(self.mode(_call("search"), _call("research")),
                         BATCH_SEQUENTIAL)

    def test_a_retired_name_keeps_its_action_over_a_sibling_key(self):
        # `web_fetch` is definitionally a read, so a stray sibling "action"
        # cannot smuggle a browser call into a parallel batch.
        self.assertEqual(
            self.mode({"tool": "web_fetch", "action": "open", "args": {}},
                      {"tool": "search_web", "args": {}}),
            BATCH_PARALLEL)

    def test_a_retired_control_name_never_batches_as_a_read(self):
        self.assertEqual(
            self.mode({"tool": "search_web", "args": {}},
                      {"tool": "open_website", "args": {}}),
            BATCH_SEQUENTIAL)

    def test_the_nine_unregistered_names_can_now_be_batched(self):
        # Direction change, pinned on purpose: before the cluster a batch
        # holding `browse_web` was rejected outright because no spec could vouch
        # for its effect class. That rejection is what this step trades for a
        # per-action verdict, so the new permission is asserted, not assumed.
        for old in UNREGISTERED:
            with self.subTest(name=old):
                mode, rejection = batch_execution_mode(
                    [{"tool": "search_web", "args": {}},
                     {"tool": old, "args": {}}], agent.TOOL_REGISTRY)
                self.assertIsNone(rejection, old)
                # The verdict follows the effect class of the action the name
                # resolves to, which is the point of registering it. The expected
                # class comes from the tuples at the top of this module, not from
                # agent.WEB_ACTION_EFFECTS: reading the batch answer out of the
                # same map the batch code consults proves nothing.
                action = RETIRED[old]
                self.assertEqual(
                    mode,
                    BATCH_PARALLEL if action in READ_ACTIONS
                    else BATCH_SEQUENTIAL, old)

    def test_the_six_unregistered_reads_now_batch_in_parallel(self):
        # The other half of the same widening: `web_fetch` beside `map_site` was
        # a rejected batch and is now the parallel case it always described.
        for old in ("web_fetch", "map_site", "crawl_site", "crawl_managed",
                    "read_and_summarize"):
            with self.subTest(name=old):
                self.assertEqual(
                    self.mode({"tool": "search_web", "args": {}},
                              {"tool": old, "args": {}}),
                    BATCH_PARALLEL)

    def test_a_batch_of_two_reads_still_needs_no_rejection(self):
        mode, rejection = batch_execution_mode(
            [{"tool": "search_web", "args": {}},
             {"tool": "web", "action": "fetch", "args": {}}],
            agent.TOOL_REGISTRY)
        self.assertIsNone(rejection)
        self.assertEqual(mode, BATCH_PARALLEL)


class WebGroupModeTests(unittest.TestCase):
    """A cluster is one allowlist entry, so the action has to be gated too.

    `search_web` and `read_and_summarize` were group safe; the other nine were
    not. Adding `web` to the set would carry `browse_web` and `run_recipe` into a
    turn where no user approved browser control, and leaving it out would take
    web search away from every group turn. The gate therefore resolves the action.
    """

    def test_the_cluster_is_in_the_group_allowlist_and_the_retired_names_are_not(self):
        self.assertIn("web", agent.SAFE_GROUP_TOOLS)
        for old in RETIRED:
            self.assertNotIn(old, agent.SAFE_GROUP_TOOLS, old)

    def test_the_group_permission_is_declared_per_action(self):
        # `tasks` joined the narrowed set in its own collapse, then `memory` for
        # its read-only `brains`, then `images` for `generate` only, then `info`
        # for its three reads only; the web half of the rule is unchanged.
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS),
                         {"web", "tasks", "memory", "images", "info"})
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS["web"]), set(GROUP_ACTIONS))

    def test_search_still_runs_in_a_group_turn(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "search_web", return_value="RESULTS"):
            result = agent._execute_tool_impl(_call("search", "gold"))
        self.assertEqual(result, "RESULTS")

    def test_summarize_still_runs_in_a_group_turn(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "read_and_summarize",
                                  return_value="SUMMARY"):
            result = agent._execute_tool_impl(_call("summarize"))
        self.assertEqual(result, "SUMMARY")

    def test_a_retired_group_safe_name_still_runs_in_a_group(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "search_web", return_value="RESULTS"):
            result = agent._execute_tool_impl(
                {"tool": "search_web", "input": "gold"})
        self.assertEqual(result, "RESULTS")

    def test_each_control_and_write_action_is_refused_in_a_group(self):
        for action in set(ALL_ACTIONS) - set(GROUP_ACTIONS):
            with self.subTest(action=action):
                with mock.patch.object(agent, "GROUP_MODE", True), \
                        mock.patch.object(
                            agent, HANDLERS[action],
                            side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action))
                self.assertIn("disabled in group chats", result)

    def test_a_retired_control_name_is_refused_with_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "browse_web",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(
                {"tool": "browse_web", "input": "https://e.example | click"})
        self.assertIn("disabled in group chats", result)
        self.assertIn("web", result)

    def test_an_unlisted_action_is_refused_in_a_group(self):
        # Fail closed: an action the restriction does not name is not a
        # permission it forgot to mention.
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "search_web",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("buy_domain"))
        self.assertIn("disabled in group chats", result)

    def test_the_refusal_spells_the_allowed_actions(self):
        # The old message listed `web`, which is true of the name and false of
        # the call the model just tried.
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = agent._execute_tool_impl(_call("browse"))
        self.assertIn("web[browse]", result)
        self.assertIn("web[search]", result)
        self.assertIn("web[summarize]", result)
        self.assertNotIn(", web,", result)

    def test_an_unrestricted_cluster_still_spells_its_bare_name(self):
        # `system` is refused whole, so its message must not invent an action.
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = agent._execute_tool_impl(
                {"tool": "system", "action": "lock", "input": ""})
        self.assertIn("disabled in group chats", result)
        self.assertIn("system", result)

    def test_the_group_prompt_lists_the_allowed_spellings(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn("web[search]", prompt)
        for old in RETIRED:
            self.assertNotIn(old, prompt, old)

    def test_the_group_browser_note_names_the_cluster(self):
        # The manual and the group block both still have to say browser control
        # is off in groups, in a spelling the model can actually copy.
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn("web[browse]", prompt)

    def test_both_group_gates_share_one_rule(self):
        # The turn loop and the autonomous authorizer each gate a group call. If
        # only one of them learned about actions, a granted cluster name would be
        # a bypass for the other. The authorizer's copy is only reachable behind
        # the whole-task block below, so it is pinned as a shared call rather than
        # exercised through a group turn.
        execute = inspect.getsource(agent._execute_tool_impl)
        authorize = inspect.getsource(agent._run_autonomous_goal)
        self.assertIn("_group_call_allowed(raw_tool, action)", execute)
        self.assertIn("_group_call_allowed(tool, args)", authorize)

    def test_autonomous_tasks_are_blocked_whole_in_a_group(self):
        # What makes the authorizer's per-action gate unreachable in a group:
        # the goal runner returns before a model is asked. The gate stays as
        # defense in depth, and this leg is the reason that claim stays true.
        with mock.patch.object(agent, "GROUP_MODE", True):
            log = agent._run_autonomous_goal("browse the timesheet site")
        self.assertIn("Autonomous tasks are blocked in group chats", str(log))

    def test_the_shared_rule_refuses_every_action_the_group_does_not_name(self):
        self.assertTrue(agent._group_call_allowed(
            "web", {"action": "search", "input": "gold"}))
        self.assertTrue(agent._group_call_allowed(
            "web", {"action": "summarize", "input": "x"}))
        for action in set(ALL_ACTIONS) - set(GROUP_ACTIONS):
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed("web", {"action": action,
                                                      "input": "x"}))

    def test_the_shared_rule_still_refuses_a_tool_that_is_not_group_safe(self):
        self.assertFalse(agent._group_call_allowed(
            "system", {"action": "time"}))
        self.assertTrue(agent._group_call_allowed("weather", "kl"))

    def _grant(self, raw):
        """One `request_tool` grant in a group turn, with the route isolated.

        The grant is the third place a group call is judged, and it is the one
        that runs before any payload exists, so it is reached with the spelling
        the model wrote rather than a call dict.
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

    def test_a_group_grant_refuses_a_retired_control_name(self):
        # A group turn used to be refused `browse_web`, `open_website`,
        # `google_search_and_open`, `deep_research` and `run_recipe` outright.
        # Canonicalising the request before the name check resolves all five to
        # `web`, which is allowlisted, so the grant has to ask the same question
        # the execution and authorize gates ask.
        for raw in ("browse_web", "open_website", "google_search_and_open",
                    "deep_research", "run_recipe"):
            with self.subTest(raw=raw):
                ok, detail, allowed, prompt = self._grant(raw)
                self.assertFalse(ok, detail)
                self.assertEqual(allowed, set(), raw)
                self.assertNotIn("- web:", prompt)
                self.assertIn("web[search]", detail)

    def test_a_group_grant_keeps_what_the_retired_name_could_get(self):
        # The two names a group could always request must not lose the
        # capability because their bare spelling left the allowlist.
        for raw in ("search_web", "read_and_summarize"):
            with self.subTest(raw=raw):
                ok, detail, allowed, prompt = self._grant(raw)
                self.assertTrue(ok, detail)
                self.assertEqual(allowed, {"web"}, raw)
                self.assertIn("- web:", prompt)

    def test_a_bare_cluster_grant_in_a_group_is_refused(self):
        # The name carries no action, and the restricted cluster's permissions
        # are per action. Granting the whole cluster would advertise eleven acts
        # in the autonomous catalog and let ten of them fail at execution.
        ok, detail, allowed, prompt = self._grant("web")
        self.assertFalse(ok, detail)
        self.assertEqual(allowed, set())
        self.assertNotIn("- web:", prompt)
        self.assertNotIn("web[None]", detail)

    def test_a_group_grant_of_an_unrestricted_tool_is_unchanged(self):
        # The action-aware gate must not narrow the tools groups already had. The
        # example was `weather` until the `info` collapse gave that name an act and
        # a row, which makes it the restricted case; `show_last_result` still has no
        # row, so a grant of it crosses whole, exactly as it did before.
        ok, detail, allowed, prompt = self._grant("show_last_result")
        self.assertTrue(ok, detail)
        self.assertEqual(allowed, {"show_last_result"})

    def test_the_shared_rule_reads_a_retired_spelling_by_its_action(self):
        # The rule takes the name the model wrote, not the canonical one, so the
        # action carried in ALIASES is what decides. A canonical-only lookup
        # would see `web` with no action and refuse a permitted call.
        self.assertTrue(agent._group_call_allowed(
            "search_web", {"input": "gold"}))
        self.assertTrue(agent._group_call_allowed(
            "read_and_summarize", {"input": "https://e.example"}))
        self.assertFalse(agent._group_call_allowed(
            "browse_web", {"input": "https://e.example | click"}))
        self.assertIn("web[browse]", agent._group_refusal(
            "browse_web", {"input": "https://e.example | click"}))


class WebGuardTests(unittest.TestCase):
    """spec §5.5: guard identity carries the resolved action."""

    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_a_control_action_repeated_three_times_blocks_the_fourth(self):
        guard = self._guard()
        for _ in range(3):
            self.assertEqual(
                guard.check("web", _call("browse", "a|b")).value, "PASS")
            guard.record("web", _call("browse", "a|b"), "Clicked")
        self.assertEqual(
            guard.check("web", _call("browse", "a|b")).value, "BLOCK")

    def test_no_web_action_gets_a_polling_allowance(self):
        # The status read passes five times because it waits for a state change.
        # A search returns the same page, so a streak of it is the loop itself.
        guard = self._guard()
        for _ in range(3):
            guard.record("web", _call("search", "gold"), "RESULTS")
        self.assertEqual(
            guard.check("web", _call("search", "gold")).value, "BLOCK")

    def test_a_search_streak_does_not_shelter_a_browse_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("web", _call("search", "same"), "RESULTS")
        for _ in range(3):
            guard.record("web", _call("browse", "same"), "Clicked")
        self.assertEqual(
            guard.check("web", _call("browse", "same")).value, "BLOCK")

    def test_distinct_actions_with_one_input_are_not_each_other_s_repeat(self):
        # Eleven actions share one tool name, so the resolved action has to stay
        # inside the guard's key. Three different actions of the same input text
        # are three different observations, not a loop.
        guard = self._guard()
        for action in ("search", "fetch", "open"):
            guard.record("web", {"tool": "web", "action": action,
                                 "input": "same"}, "done")
        self.assertEqual(
            guard.check("web", {"tool": "web", "action": "search",
                                "input": "same"}).value, "PASS")

    def test_every_action_has_its_own_guard_identity(self):
        identities = {_identity("web", "same", action)
                      for action in ALL_ACTIONS}
        self.assertEqual(len(identities), len(ALL_ACTIONS))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        self.assertEqual(_identity("search_web", "gold"),
                         _identity("web", "gold", "search"))
        self.assertEqual(_identity("open_website", "e.com"),
                         _identity("web", "e.com", "open"))

    def test_two_retired_reads_do_not_share_one_guard_identity(self):
        self.assertNotEqual(_identity("search_web", "x"),
                            _identity("web_fetch", "x"))

    def test_the_step_head_carries_the_resolved_action(self):
        # A line that printed only `web` cannot be read back, and a retired
        # spelling keeps the name the model wrote while gaining its action.
        self.assertEqual(
            native_tools.step_head("web", {"action": "search", "input": "g"}),
            "web[search]")
        self.assertEqual(
            native_tools.step_head("web", {"action": "recipe", "input": "news"}),
            "web[recipe]")
        self.assertEqual(native_tools.step_head("run_recipe", "news"),
                         "run_recipe[recipe]")

    def test_the_batch_key_distinguishes_two_actions_of_one_cluster(self):
        first = agent._batch_guard_key([_call("search"), _call("fetch")])
        second = agent._batch_guard_key([_call("search"), _call("search")])
        self.assertNotEqual(first, second)


class WebVerificationTests(unittest.TestCase):
    """A collapse may not lose a verb the standalone name already carried."""

    def evidence(self, action, text="x"):
        return verification_adapter._actions_for(
            "web", {"action": action, "input": text})

    def test_the_recipe_action_keeps_the_run_verb_its_name_had(self):
        self.assertEqual(self.evidence("recipe", "news"), frozenset({"run"}))
        self.assertEqual(verification_adapter._actions_for("run_recipe", "news"),
                         frozenset({"run"}))

    def test_the_research_action_keeps_its_save_and_create_verbs(self):
        self.assertEqual(self.evidence("research", "gold"),
                         frozenset({"save", "create"}))
        self.assertEqual(verification_adapter._actions_for("deep_research", "g"),
                         frozenset({"save", "create"}))

    def test_each_read_action_evidences_reading_only(self):
        for action in READ_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action),
                                 frozenset({verification_adapter.READ_ACTION}))

    def test_a_control_action_evidences_nothing(self):
        # Opening a tab or running a recipe proves no enforced verb, exactly as
        # the standalone names proved none.
        for action in CONTROL_ACTIONS:
            if action == "recipe":
                continue
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), frozenset())

    def test_tool_is_read_only_resolves_the_alias_before_the_legacy_list(self):
        # A retired name must be a read because its alias lands on the cluster
        # spec, not because a legacy list still happens to name it.
        unlisted = frozenset(
            name for name in verification_adapter.LEGACY_READ_ONLY_TOOLS
            if name not in ("web_fetch", "map_site", "crawl_site",
                            "crawl_managed", "search_web"))
        with mock.patch.object(verification_adapter,
                               "LEGACY_READ_ONLY_TOOLS", unlisted):
            for action in READ_ACTIONS:
                with self.subTest(action=action):
                    self.assertTrue(verification_adapter.tool_is_read_only(
                                        "web", {"action": action, "input": "x"}))
            for old in ("web_fetch", "map_site", "crawl_site", "search_web"):
                with self.subTest(name=old):
                    self.assertTrue(
                        verification_adapter.tool_is_read_only(old, "x"))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "web", {"action": "browse", "input": "x|y"}))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "open_website", "example.com"))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "deep_research", "gold"))

    def test_the_research_write_is_not_a_read_under_the_worst_class(self):
        self.assertFalse(verification_adapter.tool_is_read_only(
            "web", {"action": "research", "input": "gold"}))

    def test_a_requirement_is_met_by_either_spelling(self):
        # A goal naming `deep_research` used to be enforceable because the model
        # had to call that name. The collapsed catalog teaches `web[research]`
        # instead, so the requirement gate has to resolve both sides — while a
        # requirement naming one action must not be satisfied by a sibling.
        import goal_verification as gv
        cluster_call = {("web", "research"), ("web", "search")}
        self.assertTrue(gv._requirement_met(
            gv.call_action("deep_research"), {("web", "research")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("deep_research"), cluster_call - {("web", "research")}))
        # The cluster spelling, and the retired one, both count as the call.
        self.assertTrue(gv._requirement_met(
            gv.call_action("web", {"action": "research"}),
            {gv.call_action("deep_research", {"input": "gold"})}))
        # A requirement naming only a tool is met by any of its actions, which is
        # what the name-only comparison did before clusters existed.
        self.assertTrue(gv._requirement_met(
            gv.call_action("execute_python"), {("execute_python", None)}))
        self.assertTrue(gv._requirement_met(
            gv.call_action("web"), {("web", "browse")}))

    def test_summarize_now_evidences_a_read_it_proved_nothing_of(self):
        # Deliberate, and the one place the collapse is not behaviour-preserving:
        # `read_and_summarize` had no registry entry, so it contributed no
        # evidence and a goal that asked for a read stayed unverifiable no matter
        # what the agent did. Declaring the action by what it does makes the call
        # evidence the read it performs.
        for tool, tool_input in (("read_and_summarize", "https://e.example"),
                                 ("web", {"action": "summarize",
                                          "input": "https://e.example"})):
            with self.subTest(tool=tool):
                self.assertEqual(
                    verification_adapter._actions_for(tool, tool_input),
                    frozenset({"read"}))

    def test_the_report_path_evidence_survives_the_collapse(self):
        # `deep_research` was a path tool, so the verifier could match the report
        # it wrote against the goal. `web[research]` must keep that, or a goal met
        # by research reads as having written no document at all.
        import goal_verification as gv
        self.assertTrue(gv._is_path_call("web", {"action": "research",
                                                 "input": "gold"}))
        self.assertTrue(gv._is_path_call("deep_research", {"input": "gold"}))
        self.assertFalse(gv._is_path_call("web", {"action": "search",
                                                  "input": "gold"}))
        self.assertFalse(gv._is_path_call("search_web", {"input": "gold"}))


def _load_lazy_members():
    """Import the two modules the `web` dispatcher pulls in inside a call.

    `audit_wiring` reports UNVERIFIED for a target module it cannot find in
    `sys.modules`, so a leg that claims an OK verdict for `crawl_managed` or
    `run_recipe` has to load them itself. Relying on an earlier class to have
    imported them makes the result depend on the order the classes run in.
    """
    importlib.import_module("crawl_managed")
    importlib.import_module("recipes")


class WebCatalogTests(unittest.TestCase):
    def test_the_autonomous_catalog_advertises_the_action_field(self):
        spec = agent._autonomous_tool_spec("web")
        self.assertIn('args: {"action"', spec)
        for action in ALL_ACTIONS:
            self.assertIn(action, spec)

    def test_the_cluster_replaces_the_members_in_every_catalog_group(self):
        self.assertNotIn("web", pc.FILE_TOOLS)
        self.assertNotIn("web", pc.OS_TOOLS)
        self.assertNotIn("web", pc.MUSIC_TOOLS)
        for old in ("open_website", "deep_research", "search_web",
                    "read_and_summarize", "browse_web", "google_search_and_open",
                    "web_fetch", "map_site", "crawl_site", "crawl_managed",
                    "run_recipe"):
            self.assertNotIn(old, pc.OS_TOOLS, old)
            self.assertNotIn(old, pc.FILE_TOOLS, old)

    def test_one_description_covers_the_cluster_and_none_a_member(self):
        self.assertIn("web", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)
        text = pc.DESCRIPTIONS["web"]
        for action in ALL_ACTIONS:
            self.assertIn(action, text)

    def test_the_keywords_route_the_words_the_members_used(self):
        self.assertIn("web", pc.EXTRA_KEYWORDS)
        for old in ("open_website", "search_web"):
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)
        tokens = set(pc.EXTRA_KEYWORDS["web"])
        for word in ("search", "web", "google", "url", "browser", "site",
                     "fetch", "crawl", "open", "research", "recipe"):
            self.assertIn(word, tokens, word)
        # The four members that carried no keyword row were reachable through
        # their own name parts, so the merged row has to keep those too.
        for word in ("deep", "managed", "map", "run", "summarize"):
            self.assertIn(word, tokens, word)
        # And nothing beyond the members' vocabulary: a word no retired name
        # carried would be a routing claim this cluster never earned.
        for word in ("campaign", "copy", "e-commerce", "landing", "launch",
                     "online", "product", "promo", "sum", "summary", "watch"):
            self.assertNotIn(word, tokens, word)

    def test_a_search_request_routes_to_the_cluster_not_the_retired_name(self):
        tools = pc.build_tools(frozenset(agent._available_tool_names()))
        result = pr.build_dynamic_prompt(
            "search the web for gold price", tools,
            count_tokens=_words, max_tokens=5000)
        names = {tool.name for tool in result.tools}
        self.assertIn("web", names)
        self.assertNotIn("search_web", names)

    def test_an_open_a_site_request_routes_to_the_cluster(self):
        tools = pc.build_tools(frozenset(agent._available_tool_names()))
        for request in ("open example.com", "google search and open nvidia",
                        "crawl this site", "run the news recipe"):
            with self.subTest(request=request):
                result = pr.build_dynamic_prompt(
                    request, tools, count_tokens=_words, max_tokens=5000)
                self.assertIn("web", {tool.name for tool in result.tools})

    def test_the_router_web_rule_names_the_cluster(self):
        joined = " ".join(pr.RULES.values())
        self.assertNotIn("use search_web", joined)
        self.assertIn("web[search]", joined)

    def test_the_core_rules_do_not_teach_a_retired_spelling(self):
        # The anti-meta rule gives an example sentence; naming a name the catalog
        # no longer declares teaches a call that must be requested first.
        self.assertNotIn("search_web", agent.CORE_RULES)
        self.assertIn("web[search]", agent.CORE_RULES)

    def test_a_goal_naming_a_retired_web_name_is_still_detected(self):
        # The matcher runs over the names a turn advertises, and the retired
        # spellings no longer appear there. A goal that names one names a real
        # requirement, so the pool keeps the old spellings and the verifier
        # resolves them (see test_a_requirement_is_met_by_either_spelling).
        for goal, spelling in (
                ("Use deep_research to look up UM events", "deep_research"),
                ("please use search_web for the gold price", "search_web"),
                ("Use browse_web on the timesheet site", "browse_web")):
            with self.subTest(goal=goal):
                self.assertIn(spelling, agent._explicit_autonomous_tools(goal))

    def test_an_ordinary_goal_adds_no_web_requirement(self):
        # Widening the match pool must not turn a plain question into a
        # requirement the verifier then fails the task over.
        for goal in ("what is the weather like", "tell me a joke"):
            with self.subTest(goal=goal):
                self.assertNotIn("web", agent._explicit_autonomous_tools(goal))

    def test_the_pushback_correction_prose_names_the_cluster(self):
        # The turn loop tells the model which tool to call when a user pushes
        # back on a factual answer. A name the catalog no longer declares makes
        # the instructed call a request_tool round trip.
        source = inspect.getsource(agent._run_agent_turn_impl)
        self.assertNotIn("(search_web)", source)
        self.assertIn("web[search]", source)

    def test_the_cluster_audits_through_its_registered_function(self):
        self.assertEqual(audit_tools.audit_tool("web", agent), ("OK", ""))
        self.assertEqual(audit_tools.audit_wiring("web", agent), ("OK", ""))

    def test_each_retired_name_audits_the_cluster_that_answers_it(self):
        _load_lazy_members()
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertEqual(audit_tools.audit_wiring(old, agent),
                                 ("OK", ""))

    def test_the_crawler_and_recipe_dependency_targets_survive(self):
        # Both auditors reach a module attribute, not an `agent` symbol, so the
        # collapse may not read as an uninstalled dependency.
        self.assertIn("crawl_managed", audit_tools.SPECIAL_TARGETS)
        self.assertIn("run_recipe", audit_tools.SPECIAL_TARGETS)
        self.assertEqual(audit_tools.audit_tool("crawl_managed", agent),
                         ("OK", ""))
        self.assertEqual(audit_tools.audit_tool("run_recipe", agent), ("OK", ""))

    def test_the_full_wiring_audit_reports_no_missing_tool(self):
        # `UNVERIFIED` is what a lazily imported module reads as, so the legs
        # below import the two modules the crawler and recipe handlers reach
        # inside the call before asserting. Without that the assertion is
        # satisfied by whatever an earlier test in this process happened to
        # import, and the ceiling it claims to prove is never tested.
        _load_lazy_members()
        rows = audit_tools.audit_wiring_all(agent)
        self.assertEqual(len(rows), len(agent.VALID_TOOLS))
        bad = [row for row in rows if row[1] not in ("OK", "UNVERIFIED")]
        self.assertEqual(bad, [])
        unverified = {row[0] for row in rows if row[1] == "UNVERIFIED"}
        for name in set(RETIRED) | {"web"}:
            self.assertNotIn(name, unverified, name)


class WebManualContractTests(unittest.TestCase):
    def manual(self):
        return " ".join(agent.load_skill_tool("core_tools").split())

    def test_the_manual_never_advertises_a_retired_web_name(self):
        flat = self.manual()
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, flat)

    def test_the_manual_teaches_the_cluster_spelling_for_each_action(self):
        flat = self.manual()
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'web(action="{action}"', flat)

    def test_the_manual_keeps_the_input_formats_the_handlers_require(self):
        # Losing a format note is how a collapse turns into silent failures: the
        # separator each handler parses is a contract with its own code.
        flat = self.manual()
        for hint in ("url|max_pages", "url|mode", "https://site | task"):
            with self.subTest(hint=hint):
                self.assertIn(hint, flat)

    def test_the_group_note_names_the_cluster(self):
        # The manual still has to say browser control is off in groups.
        flat = self.manual()
        self.assertIn("web[browse]", flat)
        self.assertNotIn("browse_web", flat)

    def test_the_batch_example_names_the_cluster(self):
        flat = self.manual()
        self.assertNotIn('"tool": "search_web"', flat)


if __name__ == "__main__":
    unittest.main()
