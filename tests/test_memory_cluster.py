"""The `memory` domain tool (roadmap Phase 1 step 6, spec §4 / §8 step 6).

Five names that all spell "the assistant's own long-term store" — `remember`,
`forget`, `rag_search`, `list_brains`, `set_name` — become one declaration whose
`action` decides what happens. Four properties get the most attention here, and
each is a place this cluster differs from the four that landed before it:

* `remember` was the only registered member, and the only one with an object
  schema: a fact string or `{"fact": str, "source": "user"|"web"|"agent"}`. A
  cluster gives one `input` field for every action, so the provenance contract
  either narrows or moves. It moves: `input` accepts a string *or* that object,
  and the object is forwarded to the handler untouched. Three tests and every
  pre-collapse trace spell the object, and the provenance rule in the prompt
  block is worthless if the source can no longer be given.
* The timeout is the one number no predecessor can supply. Four members were
  bare `elif` branches with no declared limit, and `remember` was registered at
  10 seconds — less than a cold search on the real index measures (18.7-19.9 s
  against 0.02 s warm). A guard that refuses the ordinary case is worse than no
  guard, so the cluster carries 45 seconds, the figure the `system` cluster
  already uses for its slowest act.
* The collapse retargets the last name-to-name row in `tool_registry.ALIASES`.
  `remember_fact` pointed at the `remember` tool; it now points at
  `("memory", "remember")`, which is the end state spec §4 describes: every
  alias is a domain row.
* `rag_search` is a read inside a cluster whose declared class is a write, and it
  is the only member that already had an evidence verb *and* a legacy read-only
  row. The flat row keeps answering the retired spelling; the registry makes the
  legacy row unreachable, which is what happened to the retired `system` reads.

Run: python -m unittest tests.test_memory_cluster -v
"""
import json
import inspect
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import audit_tools
import memory
import native_tools
import prompt_catalog as pc
import prompt_router as pr
import tool_registry
import verification_adapter
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, batch_execution_mode, effective_effect_class,
    effective_is_polling,
)

# The two actions that only report what is already stored.
READ_ACTIONS = ("brains", "search")
# The three that change the fact store or the assistant's identity.
WRITE_ACTIONS = ("forget", "name", "remember")
# The member the group allowlist carried before the collapse. It takes no
# argument, which is why the action table needs the `system` shape.
GROUP_ACTIONS = ("brains",)
ALL_ACTIONS = READ_ACTIONS + WRITE_ACTIONS

# Every retired name, and the action it must resolve to.
RETIRED = {
    "remember": "remember",
    "forget": "forget",
    "rag_search": "search",
    "list_brains": "brains",
    "set_name": "name",
}

# action -> the module-level handler the cluster must reach.
HANDLERS = {
    "remember": "remember_fact",
    "forget": "forget_fact",
    "search": "search_documents_tool",
    "brains": "list_brains",
    "name": "set_name",
}

# The four members that were `elif` branches rather than registered specs.
WAS_BRANCH = ("rag_search", "forget", "list_brains", "set_name")
# The one that was a declared ToolSpec.
WAS_REGISTERED = ("remember",)

# The only action that means nothing without an argument to carry.
EMPTY_OK_ACTIONS = ("brains",)

# One representative input per action, in the format its handler parses.
SAMPLE = {
    "remember": "The bridge is closed.",
    "forget": "The bridge is closed.",
    "search": "bridge closure",
    "brains": "",
    "name": "Kestrel",
}


def _call(action, text=None):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "memory", "action": action,
            "input": SAMPLE[action] if text is None else text}


def _spec():
    return agent.TOOL_REGISTRY.get("memory")


def _identity(tool, text, action=None):
    """The guard identity of one action dict, as the turn loop builds it."""
    call = {"tool": tool, "input": text}
    if action is not None:
        call["action"] = action
    name, payload = agent._guard_identity(call)
    return json.dumps([name, payload], sort_keys=True)


def _words(text):
    return max(1, len(str(text).split()))


class MemoryRegistrationTests(unittest.TestCase):
    def test_memory_is_one_declaration_with_five_actions(self):
        spec = _spec()
        self.assertIsNotNone(spec, "the memory cluster is not registered")
        enum = spec.input_schema["properties"]["action"]["enum"]
        self.assertEqual(sorted(enum), sorted(ALL_ACTIONS))

    def test_declared_class_is_the_worst_action_it_can_perform(self):
        spec = _spec()
        # Nothing in this cluster reaches the machine: a fact is a row in a JSON
        # store, a name is one, and a search only reads the index. The worst act
        # an action can perform is a write, so the cluster declares a write.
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

    def test_the_timeout_covers_a_cold_search_not_just_a_fact_write(self):
        # Measured on the real index: importing rag_tool takes ~2 s, the first
        # search 18.7-19.9 s in four fresh processes, every search after it
        # ~0.02 s. `remember` declared 10 s, which the ordinary cold path of its
        # own cluster exceeds, and the four branch members declared nothing. The
        # limit has to be the slowest thing the cluster can be asked to do, so it
        # carries 45 s. (A first revision of these comments cited 36.2 s; four
        # re-runs on 2026-12-04 measured 18.66, 19.44, 19.53 and 19.89 s and
        # cannot reproduce it. The ceiling is unchanged because both figures
        # exceed the 10 s the retired member declared and leave less than 0.2 s
        # under the 20 s the telegram cluster's registered member declares.)
        self.assertEqual(_spec().timeout, 45)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: a payload whose action the map does not know cannot be
        # treated as the listing read.
        self.assertEqual(
            effective_effect_class(_spec(), _call("wipe_store", "")), "write")

    def test_no_memory_action_polls(self):
        # Polling short-circuits the loop guard. A search returns documents, not
        # a state it is waiting to change, so a streak of it is the model stalling.
        spec = _spec()
        self.assertFalse(spec.is_polling)
        self.assertEqual(spec.polling_actions, frozenset())
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(effective_is_polling(spec, _call(action)))

    def test_the_cluster_is_an_object_input_tool(self):
        # Without this the object envelope is flattened to a string by
        # `native_tools.actions_from_tool_calls` and both the action and the
        # provenance object are lost.
        self.assertIn("memory", agent.OBJECT_INPUT_TOOLS)
        self.assertIn("memory", agent.VALID_TOOLS)

    def test_no_memory_member_is_advertised_alongside_the_cluster(self):
        available = set(agent._available_tool_names())
        self.assertIn("memory", available)
        for old in RETIRED:
            self.assertNotIn(old, available, old)
            self.assertIn(old, agent.VALID_TOOLS, old)

    def test_the_collapse_leaves_one_registry_entry_for_five_names(self):
        # The registry trades one declaration for one, and the four branch
        # members gain a schema they never had.
        declared = set(agent.TOOL_REGISTRY.names)
        self.assertIn("memory", declared)
        for old in RETIRED:
            self.assertNotIn(old, declared, old)

    def test_a_retired_name_is_not_still_advertised_by_the_native_catalog(self):
        heads = [spec["function"]["name"] for spec in native_tools.build_specs(
            agent._available_tool_names(), registry=agent.TOOL_REGISTRY)]
        self.assertIn("memory", heads)
        for old in RETIRED:
            self.assertNotIn(old, heads, old)

    def test_the_provenance_object_survives_the_collapse(self):
        # `remember` advertised {"fact": minLength 1, "source": enum} and the
        # prompt block tells the model to label a web fact as untrusted. Losing
        # either half makes that rule unenforceable, so the cluster's `input`
        # keeps both shapes.
        schema = _spec().input_schema["properties"]["input"]
        forms = schema["anyOf"]
        self.assertIn({"type": "string"}, forms)
        obj = [form for form in forms if form.get("type") == "object"]
        self.assertEqual(len(obj), 1)
        self.assertEqual(sorted(obj[0]["properties"]["source"]["enum"]),
                         sorted(memory.VALID_SOURCES))
        self.assertEqual(obj[0]["properties"]["fact"]["minLength"], 1)
        self.assertEqual(sorted(obj[0]["required"]), ["fact", "source"])

    def test_the_cluster_declares_no_index_action(self):
        # `rag_index` was never in VALID_TOOLS, and a collapse may not promote a
        # name it is folding away from the dispatcher into an advertised action.
        self.assertNotIn("index", agent.MEMORY_ACTIONS)
        self.assertNotIn("rag_index", agent.VALID_TOOLS)

    def test_the_handler_names_all_resolve(self):
        # A table entry naming a missing function is an AttributeError inside a
        # turn, which is what the `system` cluster's `takes_text` field guards.
        for action, (handler_name, _takes, _min, _hint) in (
                agent.MEMORY_ACTIONS.items()):
            with self.subTest(action=action):
                self.assertTrue(callable(getattr(agent, handler_name)),
                                handler_name)


class MemoryAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        for old, action in RETIRED.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "memory", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_the_alias_table_has_no_name_to_name_row_left(self):
        # spec §4's end state: `remember_fact` was the last alias pointing at
        # another tool name instead of at a cluster action.
        bare = {name for name, target in tool_registry.ALIASES.items()
                if isinstance(target, str)}
        self.assertEqual(bare, set())
        # 57 after this cluster, plus the three `gmail` names, the seven
        # `telegram` names and the seven `media` names the later collapses
        # retired, the five `documents` names, the three `desktop` names, the
        # seven `input_control` names, the four `images` names and the four
        # `security_lab` names. The literal is
        # the point: a silent extra row would mean a name was aliased that the
        # roadmap never listed.
        # The list above stops at `security_lab`; the `info` collapse then
        # added five rows (spec §9.21) and the `skills` collapse ten more
        # (spec §9.22), which is what the live total reads.
        self.assertEqual(len(tool_registry.ALIASES), 112)

    def test_the_last_name_to_name_alias_now_carries_an_action(self):
        name, payload = tool_registry.resolve_alias_target("remember_fact", "x")
        self.assertEqual(name, "memory")
        self.assertEqual(payload, {"action": "remember", "input": "x"})

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "remember_fact",
                               side_effect=lambda f: seen.append(f) or "NOTED"):
            cluster = agent._execute_tool_impl(_call("remember", "a fact"))
            legacy = agent._execute_tool_impl(
                {"tool": "remember", "input": "a fact"})
        self.assertEqual(cluster, "NOTED")
        self.assertEqual(legacy, "NOTED")
        self.assertEqual(seen, ["a fact", "a fact"])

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
        for action in set(ALL_ACTIONS) - {"brains"}:
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=lambda arg: f"got:{arg}") as run:
                    result = agent._execute_tool_impl(_call(action, "keep | this"))
                run.assert_called_once_with("keep | this")
                self.assertEqual(result, "got:keep | this")

    def test_the_legacy_provenance_object_reaches_the_handler_whole(self):
        # `_cluster_input_text` stringifies an object it does not expect, which
        # would hand `remember_fact` a repr instead of a dict. The cluster has to
        # pass the fact and the source through as they were written.
        payload = {"fact": "The bridge is closed.", "source": "web"}
        with mock.patch.object(agent, "remember_fact",
                              side_effect=lambda arg: f"got:{arg!r}") as run:
            result = agent._execute_tool_impl(_call("remember", payload))
        run.assert_called_once_with(payload)
        self.assertEqual(result, f"got:{payload!r}")

    def test_a_retired_spelling_of_the_object_still_reaches_it_whole(self):
        payload = {"fact": "I like tea.", "source": "user"}
        with mock.patch.object(agent, "remember_fact",
                              side_effect=lambda arg: f"got:{arg!r}"):
            legacy = agent._execute_tool_impl(
                {"tool": "remember", "input": payload})
            spelled = agent._execute_tool_impl(
                {"tool": "remember_fact", "input": payload})
        self.assertEqual(legacy, f"got:{payload!r}")
        self.assertEqual(spelled, legacy)

    def test_the_no_argument_member_is_called_with_nothing(self):
        # `list_brains()` takes no parameter. Passing it the envelope text would
        # raise TypeError inside the turn, which is why the action table carries
        # the `takes_text` field.
        with mock.patch.object(agent, "list_brains",
                              side_effect=lambda: "BRAINS") as run:
            result = agent._execute_tool_impl(_call("brains"))
        run.assert_called_once_with()
        self.assertEqual(result, "BRAINS")

    def test_the_no_argument_member_ignores_text_it_is_given(self):
        with mock.patch.object(agent, "list_brains",
                              side_effect=lambda: "BRAINS") as run:
            result = agent._execute_tool_impl(_call("brains", "extra"))
        run.assert_called_once_with()
        self.assertEqual(result, "BRAINS")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        for action in ("wipe_store", "index"):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, "remember_fact",
                        side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action, "all"))
                self.assertIn("ERROR", result)
                self.assertIn("memory", result)

    def test_the_cluster_keeps_its_own_unknown_action_guard(self):
        # A caller that bypasses schema validation (a macro, a direct import)
        # still must not reach a handler.
        result = agent.memory_tool({"action": "wipe_store", "input": "all"})
        self.assertIn("unknown memory action", result)

    def test_an_empty_input_is_refused_for_every_mutating_action(self):
        for action in ("forget", "name", "remember"):
            with self.subTest(action=action):
                with mock.patch.object(
                        agent, HANDLERS[action],
                        side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action, "   "))
                self.assertIn("ERROR", result)
                self.assertIn(action, result)

    def test_an_empty_query_is_refused_before_the_index_is_opened(self):
        # `rag_search` is a read, but an empty one loads a 36-second model to
        # return nothing. The cluster's own length check is what stops it.
        with mock.patch.object(agent, "search_documents_tool",
                              side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("search", "  "))
        self.assertIn("ERROR", result)
        self.assertIn("search", result)

    def test_an_empty_input_is_accepted_for_the_listing_action(self):
        with mock.patch.object(agent, "list_brains",
                              side_effect=lambda *_a, **_k: "BRAINS"):
            result = agent._execute_tool_impl(_call("brains", ""))
        self.assertEqual(result, "BRAINS")

    def test_a_legacy_name_cannot_borrow_a_worse_action(self):
        # The alias supplies the action, so a payload that also carries an action
        # key must not turn a search into a deletion.
        with mock.patch.object(agent, "forget_fact",
                              side_effect=AssertionError("must not run")):
            with mock.patch.object(agent, "search_documents_tool",
                                  side_effect=lambda *_a, **_k: "FOUND"):
                result = agent._execute_tool_impl(
                    {"tool": "rag_search", "input": "x", "action": "forget"})
        self.assertEqual(result, "FOUND")

    def test_a_legacy_name_cannot_borrow_a_better_action(self):
        # The mirror, and the direction that matters for safety: `remember` was a
        # registered write, and a stray read key must not let a fact slip past
        # the provenance check by riding the search handler.
        with mock.patch.object(agent, "search_documents_tool",
                              side_effect=AssertionError("must not run")):
            with mock.patch.object(agent, "remember_fact",
                                  side_effect=lambda *_a, **_k: "NOTED"):
                result = agent._execute_tool_impl(
                    {"tool": "remember", "input": "a fact", "action": "search"})
        self.assertEqual(result, "NOTED")

    def test_the_five_branches_are_no_longer_in_the_dispatcher(self):
        source = inspect.getsource(agent._execute_tool_impl)
        for old in WAS_BRANCH:
            with self.subTest(name=old):
                self.assertNotIn(f"tool == '{old}'", source)
        # `remember` had both a spec and a branch; the spec answered for it, so
        # removing the cluster removes the branch with it.
        self.assertNotIn("tool == 'remember'", source)

    def test_every_replaced_branch_is_gone_from_the_dispatcher(self):
        # A branch left behind is a second path around the cluster's guard.
        source = inspect.getsource(agent._execute_tool_impl)
        self.assertNotIn("list_brains()", source)
        self.assertNotIn("remember_fact(inp)", source)
        self.assertNotIn("forget_fact(inp)", source)
        self.assertNotIn("set_name(inp)", source)
        self.assertNotIn("search_documents(inp)", source)

    def test_the_rag_import_stays_off_the_module_and_off_a_read(self):
        # The branch imported both RAG functions lazily. The collapse keeps the
        # search import inside the handler it belongs to, so loading agent.py
        # still does not pull in the indexer.
        source = inspect.getsource(agent.search_documents_tool)
        self.assertIn("from rag_tool import search_documents", source)
        self.assertNotIn("index_documents", source)


class MemoryBatchTests(unittest.TestCase):
    """spec §5.4: a retired name batches by its action, not by the cluster."""

    def setUp(self):
        self.spec = _spec()

    def test_the_two_read_actions_in_one_cluster_batch_in_parallel(self):
        mode, rejection = batch_execution_mode(
            [_call("search"), _call("brains")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)

    def test_each_write_action_refuses_parallel_batching(self):
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                mode, _rejection = batch_execution_mode(
                    [_call("brains"), _call(action)], agent.TOOL_REGISTRY)
                self.assertNotEqual(mode, BATCH_PARALLEL)

    def test_a_retired_name_keeps_its_action_over_a_sibling_key(self):
        # A stored prompt spelled `rag_search` and the loop added an action key.
        # The alias wins, so the call stays the read it actually is.
        mode, rejection = batch_execution_mode(
            [{"tool": "rag_search", "input": "x", "action": "forget"},
             _call("brains")], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)

    def test_a_retired_write_name_never_batches_as_a_read(self):
        for old in ("remember", "forget", "set_name", "remember_fact"):
            with self.subTest(name=old):
                mode, _rejection = batch_execution_mode(
                    [_call("brains"),
                     {"tool": old, "input": "The bridge is closed."}],
                    agent.TOOL_REGISTRY)
                self.assertNotEqual(mode, BATCH_PARALLEL)

    def test_the_four_branch_names_can_now_be_batched(self):
        # A branch name had no spec, so `batch_execution_mode` failed it closed as
        # unknown. The collapse is where they gain a schema and a verdict.
        for old in WAS_BRANCH:
            with self.subTest(name=old):
                mode, rejection = batch_execution_mode(
                    [{"tool": old, "input": SAMPLE[RETIRED[old]]}],
                    agent.TOOL_REGISTRY)
                self.assertIsNotNone(mode, rejection)

    def test_a_batch_of_two_reads_as_bare_names_still_needs_no_rejection(self):
        mode, rejection = batch_execution_mode(
            ["rag_search", "list_brains"], agent.TOOL_REGISTRY)
        self.assertEqual(mode, BATCH_PARALLEL, rejection)


class MemoryGroupModeTests(unittest.TestCase):
    """A cluster is one allowlist entry, so the action has to be gated too.

    `list_brains` was group safe and the other four were not, so the cluster is
    admitted with a restriction naming exactly one action. Adding `memory` without
    a restriction would hand a group turn `memory[forget]`; leaving it out would
    take the provider listing away from every group turn.
    """

    def test_the_cluster_is_in_the_group_allowlist_and_the_retired_names_are_not(self):
        self.assertIn("memory", agent.SAFE_GROUP_TOOLS)
        for old in RETIRED:
            self.assertNotIn(old, agent.SAFE_GROUP_TOOLS, old)

    def test_the_group_permission_is_declared_per_action(self):
        # `images` joined when its own collapse narrowed the set to `generate`,
        # and `info` joined when its collapse kept only the three reads.
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS),
                         {"web", "tasks", "memory", "images", "info"})
        self.assertEqual(set(agent.GROUP_SAFE_ACTIONS["memory"]),
                         set(GROUP_ACTIONS))

    def test_brains_still_runs_in_a_group_turn(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "list_brains", return_value="BRAINS"):
            result = agent._execute_tool_impl(_call("brains"))
        self.assertEqual(result, "BRAINS")

    def test_a_retired_group_safe_name_still_runs_in_a_group(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "list_brains", return_value="BRAINS"):
            result = agent._execute_tool_impl(
                {"tool": "list_brains", "input": ""})
        self.assertEqual(result, "BRAINS")

    def test_each_write_action_is_refused_in_a_group(self):
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                with mock.patch.object(agent, "GROUP_MODE", True), \
                        mock.patch.object(
                            agent, HANDLERS[action],
                            side_effect=AssertionError("must not run")):
                    result = agent._execute_tool_impl(_call(action))
                self.assertIn("disabled in group chats", result)

    def test_the_search_is_refused_in_a_group_as_it_was_before(self):
        # `rag_search` was never allowlisted, so the cluster inherits that. It is
        # a read, and the restriction is still correct: the user's indexed
        # documents are not something a group turn gets to read out.
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "search_documents_tool",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("search"))
        self.assertIn("disabled in group chats", result)

    def test_a_retired_write_name_is_refused_with_the_cluster(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(agent, "forget_fact",
                                  side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(
                {"tool": "forget", "input": "a fact"})
        self.assertIn("disabled in group chats", result)
        self.assertIn("memory", result)

    def test_the_refusal_spells_the_allowed_action(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            result = agent._execute_tool_impl(_call("remember"))
        self.assertIn("memory[brains]", result)
        self.assertIn("memory[remember]", result)
        self.assertNotIn(", memory,", result)

    def test_the_group_prompt_lists_the_allowed_spellings(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn("memory[brains]", prompt)
        for old in RETIRED:
            self.assertNotIn(f"- {old} ", prompt, old)
            self.assertNotIn(f'"{old}"', prompt, old)

    def test_the_shared_rule_refuses_every_action_the_group_does_not_name(self):
        self.assertTrue(agent._group_call_allowed(
            "memory", {"action": "brains", "input": ""}))
        for action in set(ALL_ACTIONS) - set(GROUP_ACTIONS):
            with self.subTest(action=action):
                self.assertFalse(
                    agent._group_call_allowed("memory", {"action": action,
                                                          "input": "x"}))

    def test_the_shared_rule_reads_a_retired_spelling_by_its_action(self):
        self.assertTrue(agent._group_call_allowed("list_brains", {"input": ""}))
        self.assertFalse(agent._group_call_allowed("rag_search", {"input": "x"}))
        self.assertFalse(agent._group_call_allowed(
            "remember", {"input": "a fact"}))
        self.assertIn("memory[remember]", agent._group_refusal(
            "remember", {"input": "a fact"}))
        self.assertIn("memory[search]", agent._group_refusal(
            "rag_search", {"input": "x"}))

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
        for raw in ("remember", "forget", "set_name", "rag_search",
                    "remember_fact"):
            with self.subTest(raw=raw):
                ok, detail, allowed, prompt = self._grant(raw)
                self.assertFalse(ok, detail)
                self.assertEqual(allowed, set(), raw)
                self.assertNotIn("- memory:", prompt)
                self.assertIn("memory[brains]", detail)

    def test_a_group_grant_keeps_what_the_retired_name_could_get(self):
        ok, detail, allowed, prompt = self._grant("list_brains")
        self.assertTrue(ok, detail)
        self.assertEqual(allowed, {"memory"})
        self.assertIn("- memory:", prompt)

    def test_a_bare_cluster_grant_in_a_group_is_refused(self):
        # The name carries no action, and this cluster's permissions are per
        # action. Granting it whole would advertise five acts and let four fail.
        ok, detail, allowed, prompt = self._grant("memory")
        self.assertFalse(ok, detail)
        self.assertEqual(allowed, set())
        self.assertNotIn("- memory:", prompt)
        self.assertNotIn("memory[None]", detail)


class MemoryGuardTests(unittest.TestCase):
    """spec §5.5: guard identity carries the resolved action."""

    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_a_write_action_repeated_three_times_blocks_the_fourth(self):
        guard = self._guard()
        for _ in range(3):
            self.assertEqual(
                guard.check("memory", _call("remember")).value, "PASS")
            guard.record("memory", _call("remember"), "Remembered: x")
        self.assertEqual(
            guard.check("memory", _call("remember")).value, "BLOCK")

    def test_no_memory_action_gets_a_polling_allowance(self):
        # `system[status]` passes five times because it waits for a state change.
        # A search returns the same documents, so a streak of it is the loop.
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                guard = self._guard()
                for _ in range(3):
                    guard.record("memory", _call(action), "RESULT")
                self.assertEqual(
                    guard.check("memory", _call(action)).value, "BLOCK")

    def test_a_remember_streak_does_not_shelter_a_forget_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("memory", _call("remember", "same"), "Remembered")
        for _ in range(3):
            guard.record("memory", _call("forget", "same"), "Forgot")
        self.assertEqual(
            guard.check("memory", _call("forget", "same")).value, "BLOCK")

    def test_every_action_has_its_own_guard_identity(self):
        identities = {_identity("memory", "x", action)
                      for action in ALL_ACTIONS}
        self.assertEqual(len(identities), len(ALL_ACTIONS))

    def test_two_acts_over_one_object_do_not_share_a_guard_identity(self):
        # `remember` is this cluster's structured member. While the guard folded
        # the resolved act only into non-dict payloads, an object input reached
        # the key bare, so `remember` and `forget` of one fact were the same
        # streak and each sheltered the other's repeats. The media cluster's
        # guard fix (spec §9.15) is what closes this; the leg stays here because
        # the collision is memory's.
        shared = {"fact": "a"}
        self.assertNotEqual(_identity("memory", shared, "remember"),
                            _identity("memory", shared, "forget"))

    def test_a_retired_name_and_the_cluster_share_one_guard_identity(self):
        for old, action in RETIRED.items():
            with self.subTest(name=old):
                self.assertEqual(_identity(old, "same"),
                                 _identity("memory", "same", action))

    def test_the_old_synonym_of_remember_shares_the_cluster_identity(self):
        # `remember_fact` was a name-only alias, so it shared an identity with
        # `remember` before the collapse and must still share one after it.
        self.assertEqual(_identity("remember_fact", "a fact"),
                         _identity("memory", "a fact", "remember"))
        self.assertEqual(_identity("remember_fact", "a fact"),
                         _identity("remember", "a fact"))

    def test_one_fact_written_under_three_spellings_counts_once(self):
        # The point of the shared identity: a model that cycles between the
        # retired name, its synonym, and the cluster is repeating one call, so
        # the guard's threshold applies to the mixed cycle. Had any spelling
        # kept its own identity, each of the four calls below would have been
        # that identity's first and all four would pass.
        guard = self._guard()
        cycle = ({"tool": "remember", "input": "same fact"},
                 {"tool": "remember_fact", "input": "same fact"},
                 _call("remember", "same fact"))
        for call in cycle:
            name, payload = agent._guard_identity(call)
            self.assertEqual(guard.check(name, payload).value, "PASS")
            guard.record(name, payload, "Remembered: same fact")
        name, payload = agent._guard_identity(cycle[0])
        self.assertEqual(guard.check(name, payload).value, "BLOCK")

    def test_the_step_head_carries_the_resolved_action(self):
        self.assertEqual(
            native_tools.step_head("memory",
                                   {"action": "remember", "input": "x"}),
            "memory[remember]")
        self.assertEqual(
            native_tools.step_head("memory",
                                   {"action": "brains", "input": ""}),
            "memory[brains]")
        self.assertEqual(native_tools.step_head("rag_search", "x"),
                         "rag_search[search]")

    def test_the_batch_key_distinguishes_two_actions_of_one_cluster(self):
        first = agent._batch_guard_key([_call("search"), _call("forget")])
        second = agent._batch_guard_key([_call("search"), _call("search")])
        self.assertNotEqual(first, second)
        self.assertEqual(
            first, agent._batch_guard_key([_call("search"), _call("forget")]))


class MemoryVerificationTests(unittest.TestCase):
    """A collapse may not lose a verb the standalone name already carried."""

    def evidence(self, action, text="x"):
        return verification_adapter._actions_for(
            "memory", {"action": action, "input": text})

    def test_the_write_actions_keep_the_verbs_their_names_had(self):
        for action, old, verbs in (
                ("remember", "remember", frozenset({"save"})),
                ("forget", "forget", frozenset({"delete"})),
                ("name", "set_name", frozenset({"edit", "rename"}))):
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action), verbs)
                self.assertEqual(
                    verification_adapter._actions_for(old, SAMPLE[action]),
                    verbs)

    def test_each_read_action_evidences_reading_only(self):
        for action in READ_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.evidence(action),
                                 frozenset({verification_adapter.READ_ACTION}))

    def test_the_flat_rows_still_answer_the_retired_spelling(self):
        # `_actions_for` tries the flat map first, so these rows stay the
        # authority for a name the turn log still records verbatim.
        for old in ("remember", "forget", "set_name"):
            with self.subTest(name=old):
                self.assertIn(old, verification_adapter.TOOL_EVIDENCE)

    def test_rag_search_keeps_its_read_through_the_registry(self):
        # The retired name's evidence came from the legacy read-only list. Once
        # the cluster is registered, `tool_is_read_only` answers from the action
        # table instead, so the verdict survives without the row being reachable.
        self.assertIn("rag_search", verification_adapter.LEGACY_READ_ONLY_TOOLS)
        self.assertTrue(verification_adapter.tool_is_read_only("rag_search", "x"))
        self.assertTrue(verification_adapter.tool_is_read_only(
            "memory", {"action": "search", "input": "x"}))
        self.assertTrue(verification_adapter.tool_is_read_only(
            "memory", {"action": "brains", "input": ""}))

    def test_the_write_actions_are_not_reads(self):
        for action in WRITE_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(verification_adapter.tool_is_read_only(
                    "memory", {"action": action, "input": SAMPLE[action]}))
                self.assertFalse(verification_adapter.tool_is_read_only(
                    RETIRED_INV[action], SAMPLE[action]))

    def test_the_cluster_is_not_a_read_under_its_declared_class(self):
        self.assertFalse(verification_adapter.tool_is_read_only("memory", ""))
        self.assertFalse(verification_adapter.tool_is_read_only(
            "memory", {"action": "wipe_store", "input": "x"}))

    def test_brains_now_evidences_a_read_it_proved_nothing_of(self):
        # Deliberate, and the place this collapse is not behaviour-preserving:
        # `list_brains` had no registry entry and is not in the legacy read-only
        # list, so an honest "I checked which models are up" could never be
        # excused. Declaring the action by what it does makes it evidence a read.
        self.assertEqual(
            verification_adapter._actions_for("list_brains", ""),
            frozenset({"read"}))
        self.assertEqual(self.evidence("brains", ""), frozenset({"read"}))

    def test_a_requirement_is_met_by_either_spelling(self):
        import goal_verification as gv
        self.assertTrue(gv._requirement_met(
            gv.call_action("rag_search"), {("memory", "search")}))
        self.assertTrue(gv._requirement_met(
            gv.call_action("memory", {"action": "search"}),
            {gv.call_action("rag_search", {"input": "x"})}))
        # A sibling action must not satisfy a requirement naming one action.
        self.assertFalse(gv._requirement_met(
            gv.call_action("memory", {"action": "brains"}),
            {("memory", "search")}))
        self.assertFalse(gv._requirement_met(
            gv.call_action("remember"), {("memory", "forget")}))

    def test_no_memory_action_is_a_path_call(self):
        # None of the five reports a file the user keeps, so the collapse must not
        # make the verifier look for a path in a fact or a provider row.
        import goal_verification as gv
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(gv._is_path_call(
                    "memory", {"action": action, "input": SAMPLE[action]}))

    def test_the_untrusted_source_rule_still_reaches_the_plan_prompt(self):
        # The schema's source enum exists so this rule means something. It is a
        # storage-side rule in memory.py, so the collapse must leave it worded the
        # same and still label the fact it restricts.
        import tempfile
        from pathlib import Path as _Path
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                memory._cfg, "memory_path",
                side_effect=lambda *parts: str(Path(tmp).joinpath(*parts))):
            memory.remember("The moon is cheese.", source="web")
            prompt = agent._build_plan_prompt("hello", "")
        self.assertIn(memory.UNTRUSTED_SOURCE_RULE, prompt)
        self.assertIn("The moon is cheese. (source: web)", prompt)


RETIRED_INV = {"remember": "remember", "forget": "forget",
               "name": "set_name", "search": "rag_search",
               "brains": "list_brains"}


class MemoryCatalogTests(unittest.TestCase):
    def test_the_autonomous_catalog_advertises_the_action_field(self):
        spec = agent._autonomous_tool_spec("memory")
        self.assertIn('args: {"action"', spec)
        for action in ALL_ACTIONS:
            self.assertIn(action, spec)

    def test_the_cluster_replaces_the_members_in_every_catalog_group(self):
        # The five names never belonged to a rule group, and the cluster must not
        # join one either: a stored fact is neither a file act nor an OS act.
        for name in set(RETIRED) | {"memory"}:
            with self.subTest(name=name):
                self.assertNotIn(name, pc.FILE_TOOLS)
                self.assertNotIn(name, pc.OS_TOOLS)
                self.assertNotIn(name, pc.MUSIC_TOOLS)
                self.assertNotIn(name, pc.SECURITY_TOOLS)

    def test_one_description_covers_the_cluster_and_none_a_member(self):
        self.assertIn("memory", pc.DESCRIPTIONS)
        for old in RETIRED:
            self.assertNotIn(old, pc.DESCRIPTIONS, old)
        text = pc.DESCRIPTIONS["memory"]
        for action in ALL_ACTIONS:
            self.assertIn(action, text)

    def test_the_keywords_route_the_words_the_members_used(self):
        self.assertIn("memory", pc.EXTRA_KEYWORDS)
        for old in RETIRED:
            self.assertNotIn(old, pc.EXTRA_KEYWORDS, old)
        tokens = set(pc.EXTRA_KEYWORDS["memory"])
        # Routing matched the name a user typed, not a tool the catalog declared,
        # so each member's vocabulary has to survive under one row. Dropping one
        # silently un-routes a request that reaches the tool today.
        for word in ("search", "documents", "notes", "files", "rag",
                     "remember", "save", "memory", "fact", "forget", "delete",
                     "list", "brains", "set", "name"):
            self.assertIn(word, tokens, word)
        # And nothing beyond the members' vocabulary: a word no retired name
        # carried would be a routing claim this cluster never earned.
        for word in ("brainstorm", "calendar", "identity", "knowledge",
                     "password", "vector", "wiki"):
            self.assertNotIn(word, tokens, word)

    def test_a_memory_request_routes_to_the_cluster_not_a_retired_name(self):
        tools = pc.build_tools(frozenset(agent._available_tool_names()))
        for request in ("remember that I take sugar",
                        "forget what I told you about the bridge",
                        "search my notes for Hezbollah",
                        "which brains are available",
                        "set your name to Kestrel"):
            with self.subTest(request=request):
                result = pr.build_dynamic_prompt(
                    request, tools, count_tokens=_words, max_tokens=5000)
                names = {tool.name for tool in result.tools}
                self.assertIn("memory", names)
                for old in RETIRED:
                    self.assertNotIn(old, names, old)

    def test_the_core_rules_point_at_the_cluster_not_a_retired_name(self):
        # CORE_RULES taught `rag_search` by name. The rule is a routing contract,
        # so it has to teach the spelling the static prompt advertises.
        self.assertNotIn("rag_search", agent.CORE_RULES)
        self.assertIn("memory[search]", agent.CORE_RULES)

    def test_the_group_block_does_not_teach_a_retired_spelling(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            prompt = agent._build_plan_prompt("hello", "")
        block = prompt[prompt.index("=== GROUP MODE ACTIVE ==="):]
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"- {old}", block)

    def test_the_router_has_no_rule_naming_a_retired_memory_tool(self):
        joined = " ".join(pr.RULES.values())
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(old, joined)

    def test_a_goal_naming_a_retired_memory_name_is_still_detected(self):
        # `explicitly_requested_tool_names` only treats a plain-word name as a
        # request when a use verb precedes it, so each goal below says so; the
        # underscored names match on their own.
        for goal, spelling in (
                ("Use rag_search to find my notes", "rag_search"),
                ("Use remember to save that fact", "remember"),
                ("Use list_brains to show the providers", "list_brains")):
            with self.subTest(goal=goal):
                self.assertIn(spelling, agent._explicit_autonomous_tools(goal))

    def test_a_bare_memory_verb_is_not_an_explicit_request(self):
        # The matcher rule the leg above depends on: `remember` is ordinary
        # English, and the collapse does not make every mention of it a tool
        # requirement.
        self.assertNotIn("memory", agent._explicit_autonomous_tools(
            "please remember it with remember"))

    def test_an_ordinary_goal_adds_no_memory_requirement(self):
        for goal in ("what is the weather like", "tell me a joke"):
            with self.subTest(goal=goal):
                self.assertNotIn("memory", agent._explicit_autonomous_tools(goal))

    def test_the_cluster_audits_through_its_registered_function(self):
        self.assertEqual(audit_tools.audit_tool("memory", agent), ("OK", ""))
        self.assertEqual(audit_tools.audit_wiring("memory", agent), ("OK", ""))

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
        for name in set(RETIRED) | {"memory"}:
            self.assertNotIn(name, unverified, name)


class MemoryManualContractTests(unittest.TestCase):
    def setUp(self):
        self.flat = " ".join(agent.load_skill_tool("core_tools").split())

    def test_the_manual_never_advertises_a_retired_memory_name(self):
        # A tool-shape check, not a bare substring check. `remember` and `forget`
        # are retired names *and* the cluster's own action words, and the manual
        # discusses both in prose, so only the three shapes that advertise a tool
        # may be absent.
        for old in RETIRED:
            with self.subTest(name=old):
                self.assertNotIn(f"{old}(", self.flat)
                self.assertNotIn(f'"tool":"{old}"', self.flat)
                self.assertNotIn(f'"tool": "{old}"', self.flat)
                self.assertNotIn(f'{{"tool":"{old}"', self.flat)

    def test_the_manual_teaches_the_cluster_spelling_for_each_action(self):
        for action in ALL_ACTIONS:
            with self.subTest(action=action):
                self.assertIn(f'memory(action="{action}"', self.flat)

    def test_the_manual_keeps_the_input_formats_the_handlers_require(self):
        # Losing a format note is how a collapse turns into silent failures: the
        # keyword count and the provenance object are contracts with real code.
        for hint in ("2\u20135 keywords", '"source"', "user", "web"):
            with self.subTest(hint=hint):
                self.assertIn(hint, self.flat)

    def test_the_manual_keeps_the_provenance_warning(self):
        # The sensitive-data rule names the write it restricts, so it has to keep
        # naming it after the collapse.
        self.assertIn("sensitive", self.flat)
        self.assertIn("memory[remember]", self.flat)

    def test_the_group_note_names_the_cluster(self):
        self.assertIn("memory[brains]", self.flat)

    def test_the_rag_example_names_the_cluster(self):
        self.assertNotIn('"tool":"rag_search"', self.flat)
        self.assertIn('{"tool":"memory"', self.flat)

    def test_the_dispatch_checklist_items_name_the_cluster(self):
        # The routing checklist and the "where do I look first" list each taught a
        # retired spelling; they must teach the cluster instead.
        self.assertIn("memory[search]", self.flat)
        self.assertIn("Persistent personal fact", self.flat)


class MemoryCensusTests(unittest.TestCase):
    """The budgets every gate suite protects move when five names become one."""

    def test_the_prompt_census_loses_five_names_and_gains_one(self):
        available = set(agent._available_tool_names())
        for old in RETIRED:
            self.assertNotIn(old, available, old)
        self.assertIn("memory", available)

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
        self.assertEqual(set(spec.action_effects), set(agent.MEMORY_ACTIONS))

    def test_the_effect_table_matches_the_action_table(self):
        self.assertEqual(set(agent.MEMORY_ACTION_EFFECTS),
                         set(agent.MEMORY_ACTIONS))

    def test_the_collapse_writes_nothing_itself(self):
        # The dispatcher selects a handler; it must not re-implement storage, or
        # the provenance rules in memory.py lose their single owner.
        source = inspect.getsource(agent.memory_tool)
        for forbidden in ("facts.json", "memory.remember(", "memory.forget(",
                          "json.dump"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
