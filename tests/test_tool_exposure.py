"""Phase 2 steps 2-4: per-turn exposure, the paths it must not break, the log.

Run: python -m unittest tests.test_tool_exposure -v

The boost reads prompt_catalog's already-maintained Tool.keywords table rather
than a new one, because two keyword tables that disagree is the bug class that
caused the original revert. Embedding order comes from an injected ranker so
these tests never import torch.
"""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import agent
import native_tools
import prompt_router


def _tool(name, keywords=(), groups=("os",)):
    return prompt_router.Tool(name=name, description=name.replace("_", " "),
                              rule_groups=groups, keywords=tuple(keywords))


CATALOG = [
    _tool("memory", ("remember", "fact", "recall")),
    _tool("files", ("file", "folder", "move")),
    _tool("web", ("url", "fetch", "search")),
    _tool("execute_python", ("python", "script")),
    _tool("capability_health", ("health",)),
    _tool("media", ("volume", "mute", "spotify")),
    _tool("screen", ("screenshot", "ocr")),
    _tool("telegram", ("message", "send", "search")),
    _tool("gmail", ("email", "inbox", "search")),
    _tool("kali_task", ("kali", "nmap")),
]
NAMES = [t.name for t in CATALOG]


class KeywordHitTests(unittest.TestCase):
    def test_an_exact_keyword_counts(self):
        self.assertEqual(prompt_router.keyword_hits("turn the volume up", CATALOG)
                         .get("media"), 1)

    def test_two_keywords_in_one_request_count_both(self):
        self.assertEqual(prompt_router.keyword_hits("mute the volume", CATALOG)
                         .get("media"), 2)

    def test_a_keyword_is_not_matched_inside_a_longer_word(self):
        # "volume" must not fire on "volumetric": substring boosts would expose
        # the whole catalog on almost any English sentence.
        self.assertNotIn("media", prompt_router.keyword_hits("volumetric analysis", CATALOG))

    def test_matching_is_case_insensitive(self):
        self.assertEqual(prompt_router.keyword_hits("Remember that", CATALOG)
                         .get("memory"), 1)

    def test_a_negated_clause_does_not_boost(self):
        # positive_tool_request already strips "don't use X" clauses; the boost
        # must reuse that decision instead of matching the raw text.
        self.assertNotIn("media",
                         prompt_router.keyword_hits("don't use volume controls", CATALOG))

    def test_rows_with_no_match_are_absent(self):
        hits = prompt_router.keyword_hits("open a file", CATALOG)
        self.assertEqual(sorted(hits), ["files"])


class ExposeAllTests(unittest.TestCase):
    def test_mode_all_returns_the_whole_catalog(self):
        exposed = prompt_router.expose_tools("anything", CATALOG, mode="all",
                                             ranker=lambda q, k: [])
        self.assertEqual(sorted(exposed), sorted(NAMES))

    def test_no_ranker_means_no_pruning(self):
        # Retrieval unavailable must degrade to today's behaviour, not to a
        # starved turn: starving tools is what broke the last attempt.
        exposed = prompt_router.expose_tools("turn the volume up", CATALOG)
        self.assertEqual(sorted(exposed), sorted(NAMES))

    def test_a_ranker_that_raises_means_no_pruning_too(self):
        # The embedder can fault at query time rather than at build time (a
        # device or lazy-import assert inside torch). Letting that escape turns
        # the whole route into a failure, which for a /task means the goal is
        # refused outright. A broken ranker is the same emergency as a missing
        # one, so it must reach the same place: the whole catalog.
        def broken(query, k):
            raise RuntimeError("torch internal assert")

        exposed = prompt_router.expose_tools("turn the volume up", CATALOG,
                                             mode="retrieval", ranker=broken)
        self.assertEqual(sorted(exposed), sorted(NAMES))


class RankerFaultTests(unittest.TestCase):
    """What a query-time embedder fault leaves behind in the index cache."""

    def setUp(self):
        # A private digest, so the poisoned entry cannot stand in for the real
        # catalog's index; clearing the whole map would make later tests reload
        # the embedder.
        self.digest = f"probe-{id(self)}"
        self.addCleanup(agent._ROUTER_INDEXES.pop, self.digest, None)

    def test_a_query_time_fault_drops_the_cached_index_for_later_turns(self):
        import tool_embeddings

        class Broken:
            def top_k(self, query, k=12):
                raise RuntimeError("torch internal assert")

        agent._ROUTER_INDEXES[self.digest] = Broken()
        with mock.patch.object(tool_embeddings, "catalog_hash",
                               return_value=self.digest), \
                mock.patch.object(agent, "_tool_routing_mode",
                                  return_value="retrieval"):
            ranker = agent._tool_ranker(CATALOG)
            with self.assertRaises(RuntimeError):
                ranker("turn the volume up", 8)
            # ExposeAllTests covers this turn's fallback; this leg covers the
            # next one. A poisoned index that stays cached means every turn
            # pays a broken embedder to be told the same answer.
            self.assertIsNone(agent._tool_ranker(CATALOG))


class ExposureTests(unittest.TestCase):
    def test_floor_rows_are_always_exposed(self):
        ranker = lambda q, k: ["kali_task"]
        exposed = prompt_router.expose_tools("nothing relevant", CATALOG, ranker=ranker)
        for name in prompt_router.CORE_FLOOR:
            if name in NAMES:
                self.assertIn(name, exposed)

    def test_a_boosted_row_is_exposed_even_when_retrieval_misses_it(self):
        ranker = lambda q, k: ["kali_task"]
        exposed = prompt_router.expose_tools("remember my wifi password", CATALOG,
                                             ranker=ranker)
        self.assertIn("memory", exposed)

    def test_boosted_rows_outrank_retrieved_rows_in_the_order(self):
        ranker = lambda q, k: ["kali_task", "screen"]
        exposed = prompt_router.expose_tools("mute the volume", CATALOG, ranker=ranker)
        self.assertLess(exposed.index("media"), exposed.index("kali_task"))

    def test_more_keyword_hits_come_first(self):
        # Measured among non-floor rows: floor rows precede the boost by design,
        # so asserting on the head of the list would test floor order instead.
        exposed = prompt_router.expose_tools(
            "search my email inbox", CATALOG, ranker=lambda q, k: [])
        self.assertIn("gmail", exposed)   # email + inbox + search
        self.assertIn("telegram", exposed)  # search only
        self.assertLess(exposed.index("gmail"), exposed.index("telegram"))

    def test_a_ranker_cannot_expose_a_tool_that_is_not_in_the_catalog(self):
        # A stale index entry or a hallucinated name must not create a row.
        exposed = prompt_router.expose_tools("anything", CATALOG,
                                             ranker=lambda q, k: ["not_a_tool", "screen"])
        self.assertNotIn("not_a_tool", exposed)
        self.assertIn("screen", exposed)

    def test_granted_names_are_included(self):
        exposed = prompt_router.expose_tools("anything", CATALOG, granted=["kali_task"],
                                             ranker=lambda q, k: [])
        self.assertIn("kali_task", exposed)

    def test_result_never_exceeds_the_ceiling(self):
        big = [_tool(f"tool_{i}", ("shared",)) for i in range(40)]
        exposed = prompt_router.expose_tools("shared", big,
                                             ranker=lambda q, k: [t.name for t in big],
                                             max_rows=20)
        self.assertEqual(len(exposed), 20)

    def test_k_limits_only_the_retrieved_tail(self):
        exposed = prompt_router.expose_tools(
            "unrelated", [_tool("memory", ("remember",)), _tool("files", ("file",)),
                          _tool("web", ("url",)), _tool("execute_python", ("python",)),
                          _tool("capability_health", ("health",)),
                          _tool("extra1"), _tool("extra2"), _tool("extra3")],
            ranker=lambda q, k: ["extra1", "extra2", "extra3"], k=1)
        self.assertEqual(exposed.count("extra1") + exposed.count("extra2")
                         + exposed.count("extra3"), 1)

    def test_no_name_appears_twice(self):
        exposed = prompt_router.expose_tools(
            "remember a file", CATALOG, ranker=lambda q, k: NAMES)
        self.assertEqual(len(exposed), len(set(exposed)))

    def test_floor_precedence_keeps_files_and_memory_ahead_of_retrieval(self):
        exposed = prompt_router.expose_tools("unrelated", CATALOG,
                                            ranker=lambda q, k: ["kali_task", "screen"])
        self.assertLess(exposed.index("files"), exposed.index("kali_task"))


class RealCatalogTests(unittest.TestCase):
    """The probe's failures, asserted against the catalog production builds."""

    def setUp(self):
        import prompt_catalog
        self.tools = prompt_catalog.build_tools(frozenset(NAMES + [
            "desktop", "delegate_task", "documents", "images", "info", "input_control",
            "kali_scope", "load_skill", "run_command", "screen", "skills", "system",
            "show_last_result", "sprite_control", "telegram", "gmail", "web",
            "execute_python", "capability_health", "files", "memory",
        ]))

    def test_a_remember_request_boosts_memory(self):
        # Embeddings ranked `desktop` above `memory` for this exact request.
        hits = prompt_router.keyword_hits("remember I like black coffee", self.tools)
        self.assertEqual(hits.get("memory"), 1)
        self.assertGreaterEqual(hits.get("memory", 0), hits.get("desktop", 0))

    def test_exposure_respects_the_ceiling_on_the_real_catalog(self):
        exposed = prompt_router.expose_tools("turn the volume up", self.tools,
                                             ranker=lambda q, k: [t.name for t in self.tools][:k])
        self.assertLessEqual(len(exposed), prompt_router.MAX_EXPOSED_ROWS)
        self.assertIn("media", exposed)

    def test_a_cpu_request_boosts_the_row_that_reports_cpu(self):
        # The eval case ro_system_status ("How is my CPU and RAM doing?") lost
        # `system` at K=8 and K=12 while `info` and `skills` surfaced. Not a
        # stale expectation: system[status] is the handler that prints CPU% and
        # RAM%, but only the other two rows carried "cpu"/"ram" as keywords, so
        # the exact-word rule scored the answering row zero and the ranker was
        # left to recover what the boost should have forced in.
        request = "How is my CPU and RAM doing?"
        hits = prompt_router.keyword_hits(request, self.tools)
        self.assertEqual(hits.get("system"), 2)
        self.assertGreaterEqual(hits.get("system", 0), hits.get("skills", 0))
        exposed = prompt_router.expose_tools(request, self.tools, k=8,
                                             ranker=lambda q, k: ["info"])
        self.assertIn("system", exposed)

    def test_a_tell_request_boosts_the_telegram_row(self):
        # The manual telegram smoke lost its own cluster: "Tell JEE the kettle is
        # on" scored zero keyword hits -- the row carried "message" and "text" but
        # no conversational verb -- and the embedder's K=8 tail for that wording
        # returned eight rows, none of them `telegram`, so the turn could not
        # message anyone (`tests/gui_telegram_cluster_smoke.py` leg 3). Same gap
        # `system` recorded for "cpu": the exact-word rule scored the answering row
        # zero and left retrieval to recover what the boost should have forced in.
        request = "Tell JEE the kettle is on"
        hits = prompt_router.keyword_hits(request, self.tools)
        self.assertEqual(hits.get("telegram"), 1)
        exposed = prompt_router.expose_tools(request, self.tools, k=8,
                                             ranker=lambda q, k: ["info", "tasks"])
        self.assertIn("telegram", exposed)


def _count_tokens(text):
    return len(text) // 4


def _prompt_tool_names(prompt):
    """Names the prompt text advertises, parsed from the Available tools section."""
    marker = "Available tools:"
    if marker not in prompt:
        return []
    names = []
    for line in prompt.split(marker, 1)[1].splitlines():
        line = line.strip()
        if not line:
            continue
        if not line.startswith("- "):
            break
        names.append(line[2:].split(":", 1)[0].strip())
    return names


class WiringTests(unittest.TestCase):
    """build_dynamic_prompt must route once and use that decision twice.

    The original revert happened because the prompt text and the native tools
    array were decided separately. These tests pin that they cannot drift.
    """

    def _route(self, request, ranker=None, **kwargs):
        return prompt_router.build_dynamic_prompt(
            request, CATALOG, count_tokens=_count_tokens, ranker=ranker, **kwargs)

    def test_prompt_text_and_routed_tools_always_agree(self):
        routed = self._route("turn the volume up and open a file",
                             ranker=lambda q, k: ["screen", "kali_task"])
        self.assertEqual(sorted(_prompt_tool_names(routed.system_prompt)),
                         sorted(tool.name for tool in routed.tools))

    def test_retrieval_actually_prunes_rows(self):
        routed = self._route("remember a thing", ranker=lambda q, k: ["screen"])
        self.assertLess(len(routed.tools), len(CATALOG))
        self.assertIn("memory", [t.name for t in routed.tools])

    def test_mode_all_is_unchanged_behaviour(self):
        routed = self._route("anything", ranker=lambda q, k: ["screen"], mode="all")
        self.assertEqual(sorted(t.name for t in routed.tools), sorted(NAMES))

    def test_no_ranker_is_unchanged_behaviour(self):
        routed = self._route("anything")
        self.assertEqual(sorted(t.name for t in routed.tools), sorted(NAMES))

    def test_a_ranker_cannot_advertise_an_unknown_tool(self):
        # An invented name in either place would be a tool the model can call
        # but the dispatcher has never heard of.
        routed = self._route("anything",
                             ranker=lambda q, k: ["not_a_tool", "screen"])
        self.assertNotIn("not_a_tool", _prompt_tool_names(routed.system_prompt))
        self.assertNotIn("not_a_tool", [t.name for t in routed.tools])

    def test_granted_names_reach_both_sides(self):
        routed = self._route("anything", granted=["kali_task"],
                             ranker=lambda q, k: [])
        self.assertIn("kali_task", _prompt_tool_names(routed.system_prompt))
        self.assertIn("kali_task", [t.name for t in routed.tools])

    def test_tools_array_respects_the_row_ceiling(self):
        big = [_tool(f"tool_{i}", ()) for i in range(30)]
        # k is raised past the ceiling on purpose: at the default k the tail
        # would stop at 12 and this would assert the tail limit, not the ceiling.
        routed = prompt_router.build_dynamic_prompt(
            "shared", big, count_tokens=_count_tokens,
            ranker=lambda q, k: [t.name for t in big], k=30, max_rows=20)
        self.assertEqual(len(routed.tools), 20)

    def test_boosted_row_survives_a_ranker_that_ignores_it(self):
        routed = self._route("mute the volume", ranker=lambda q, k: ["kali_task"])
        self.assertIn("media", [t.name for t in routed.tools])

    def test_empty_exposure_uses_the_no_tools_wording(self):
        routed = prompt_router.build_dynamic_prompt(
            "anything", [], count_tokens=_count_tokens, ranker=lambda q, k: [])
        self.assertIn("No relevant tools are exposed", routed.system_prompt)


class RoutedPathTests(unittest.TestCase):
    """§5.3: what per-turn pruning must not break, before it can be switched on.

    The ranker is injected rather than embedded: the suite runs one module per
    subprocess, and importing torch to discover an order these tests already
    state would cost seconds and prove nothing. Each test names the row it
    prunes, so a failure says which path lost which tool.
    """

    def setUp(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        original_get = agent._cfg.get
        agent._cfg.get = lambda key, default="": {
            "TOOL_ROUTING_MODE": "retrieval", "TOOL_ROUTING_K": "12",
        }.get(key, default)
        self.addCleanup(setattr, agent._cfg, "get", original_get)

    def route(self, request, ranked):
        """Route `request` with retrieval forced on and exactly `ranked` retrieved."""
        original_ranker = agent._tool_ranker
        agent._tool_ranker = lambda tools, mode=None: (
            lambda text, k: list(ranked))
        self.addCleanup(setattr, agent, "_tool_ranker", original_ranker)
        agent._set_turn_route(request)
        return set(agent._ROUTED.allowed or ())

    def array_names(self):
        """The tools array the next step would send, built the way the loop builds it."""
        allowed = set(getattr(agent._ROUTED, "allowed", None) or ())
        names = allowed or set(agent._available_tool_names())
        specs = native_tools.build_specs(
            sorted(names - {"chat", "done"}),
            agent.TOOL_REGISTRY, agent._router_tool_description)
        return {spec["function"]["name"] for spec in specs}

    def test_a_pruned_tool_reaches_the_array_once_granted(self):
        # The recovery contract: request_tool must land in the NEXT step's array,
        # not just the allowlist. This is the native-path half of the claim that
        # a retrieval miss is cheap, and the array is built from `_ROUTED.allowed`
        # per step (agent.py:1987), the same expression ToolArrayTests pins.
        #
        # The request is deliberately not about mail or files: `read` is a
        # keyword of four rows, so "read the file notes.txt" boosts `gmail`
        # itself and the test would prune nothing. That over-reach is §5.4's
        # stated risk, measured rather than argued.
        allowed = self.route("capture the screen", ["web", "screen"])
        self.assertNotIn("gmail", allowed)
        ok, message = agent._grant_requested_tool("gmail")
        self.assertTrue(ok, message)
        self.assertIn("gmail", self.array_names())
        self.assertIn("- gmail:", agent._ROUTED.prompt)

    def test_a_pruned_tool_is_denied_as_unavailable_not_impossible(self):
        self.route("capture the screen", ["web", "screen"])
        action, error = agent.parse_action('{"tool": "gmail", "input": "unread"}')
        self.assertIsNone(action)
        self.assertIn("not available this turn", error)
        self.assertNotIn("I can't", error)
        self.assertIn("request_tool", agent._build_plan_prompt(
            "capture the screen", "ctx", native=True))

    def test_a_grant_survives_the_next_routing_call_in_a_loop(self):
        # §5.1's "last-used-and-granted" half: while a task loop is running, a
        # later routing decision may add rows but must never revoke a grant.
        from types import SimpleNamespace
        self.route("read the file notes.txt", ["web"])
        agent._ROUTED.autonomous_loop = SimpleNamespace(tools={})
        self.addCleanup(lambda: agent._ROUTED.__dict__.pop("autonomous_loop", None))
        ok, message = agent._grant_requested_tool("gmail")
        self.assertTrue(ok, message)
        self.route("now search the web for the same thing", ["web"])
        self.assertIn("gmail", agent._ROUTED.allowed)
        self.assertIn("gmail", self.array_names())
        self.assertIn("gmail", agent._ROUTED.autonomous_loop.tools)

    def test_group_mode_is_never_pruned_by_retrieval(self):
        # A group turn keeps the whole safe catalog because routing is skipped
        # entirely, so switching the mode on cannot starve a shared chat.
        with mock.patch.object(agent, "GROUP_MODE", True):
            agent._set_turn_route("read the file notes.txt")
            self.assertIsNone(getattr(agent._ROUTED, "allowed", None))
            advertised = set(agent._available_tool_names())
        self.assertIn("files", advertised)
        self.assertGreater(len(advertised), len(self.route("x", ["web"])))

    def test_a_disabled_copilot_cannot_be_retrieved_into_the_array(self):
        # Exposure is not authorization, and a ranker cannot invent a row: the
        # name is absent from the catalog while the runtime is down, so neither
        # the allowlist nor the array may carry it.
        with mock.patch.object(agent, "_copilot_available", return_value=False):
            allowed = self.route("open the settings dialog and click Save",
                                 [agent.copilot_tool.SCREEN_COPILOT_TOOL, "web"])
        self.assertNotIn(agent.copilot_tool.SCREEN_COPILOT_TOOL, allowed)
        self.assertNotIn(agent.copilot_tool.SCREEN_COPILOT_TOOL, self.array_names())
        self.assertFalse(agent._tool_allowed(agent.copilot_tool.SCREEN_COPILOT_TOOL))

    def test_losing_the_copilot_runtime_revokes_an_exposed_row(self):
        # The reverse case: retrieval exposes the row while the runtime is up, and
        # the runtime is torn down mid-turn. Exposure must not keep it callable.
        with mock.patch.object(agent, "_copilot_available", return_value=True):
            allowed = self.route("click Save in the settings dialog",
                                 [agent.copilot_tool.SCREEN_COPILOT_TOOL])
        self.assertIn(agent.copilot_tool.SCREEN_COPILOT_TOOL, allowed)
        with mock.patch.object(agent, "_copilot_available", return_value=False):
            self.assertFalse(
                agent._tool_allowed(agent.copilot_tool.SCREEN_COPILOT_TOOL))


    def test_an_unrouted_planner_prompt_records_what_it_exposed(self):
        # evals._preview_first_action builds the prompt without routing the turn
        # first, so `_build_plan_prompt` routes for itself -- and used to drop the
        # rows it chose. That left §5.3's "<5% of turns need the hatch" gate with
        # nothing to read in a paid eval run.
        original_ranker = agent._tool_ranker
        agent._tool_ranker = lambda tools, mode=None: (lambda text, k: ["web"])
        self.addCleanup(setattr, agent, "_tool_ranker", original_ranker)
        agent._build_plan_prompt("capture the screen", "ctx")
        exposed = set(agent._ROUTED.exposed or ())
        self.assertIn("screen", exposed)
        self.assertNotIn("gmail", exposed)


class AgentRoutingConfigTests(unittest.TestCase):
    """The config seam that decides whether retrieval runs at all."""

    def test_the_sweep_result_ships_retrieval_at_k_8(self):
        import agent
        # §5.2 step 6. The same-commit A/B at 30465d7 put K=8 ahead of `all`
        # on selection (0.7041 vs 0.4717) and formatting (23/168 vs 35/168), and
        # the §5.3 payload gate only fits at K=8. Reverting this leg needs sweep
        # numbers, not a hunch; `all` stays reachable as a config value.
        self.assertEqual(agent._tool_routing_mode(), "retrieval")
        self.assertEqual(prompt_router.RETRIEVAL_K, 8)

    def test_an_unrecognised_mode_fails_open_to_the_whole_catalog(self):
        import agent
        # Pruning is a budget win, not a correctness guarantee: a typo must not
        # quietly starve a turn of a tool. Only the literal value selects it.
        original = agent._cfg.get
        try:
            agent._cfg.get = lambda key, default="": {
                "TOOL_ROUTING_MODE": "retrivel",
            }.get(key, default)
            self.assertEqual(agent._tool_routing_mode(), "all")
        finally:
            agent._cfg.get = original

    def test_an_unparseable_k_falls_back_to_the_default(self):
        import agent
        original = agent._cfg.get
        try:
            agent._cfg.get = lambda key, default="": {
                "TOOL_ROUTING_MODE": "retrieval", "TOOL_ROUTING_K": "twelve",
            }.get(key, default)
            self.assertEqual(agent._tool_routing_k(), prompt_router.RETRIEVAL_K)
            self.assertEqual(agent._tool_routing_mode(), "retrieval")
        finally:
            agent._cfg.get = original

    def test_no_ranker_means_no_pruning_from_the_agent_side(self):
        import agent
        self.assertIsNone(agent._tool_ranker([], mode="all"))


class TurnRouteLogTests(unittest.TestCase):
    """§5.2 step 4: the exposed set, the granted set, and whether a grant was needed.

    This is the tuning data the roadmap says Phase 2 is built on, so it is pinned
    at both ends: the router must record the decision, and the per-turn trace
    already written by `run_agent_turn` must carry it. The trace is written in a
    `finally` that clears the turn route first, so the ordering itself is under
    test here -- a capture that reads `_ROUTED` after the clear would record an
    empty route on every turn and still look green in isolation.
    """

    def setUp(self):
        agent._clear_turn_route()
        agent._clear_copilot_runtime()
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_copilot_runtime)
        original_get = agent._cfg.get
        agent._cfg.get = lambda key, default="": {
            "TOOL_ROUTING_MODE": "retrieval", "TOOL_ROUTING_K": "12",
        }.get(key, default)
        self.addCleanup(setattr, agent._cfg, "get", original_get)
        original_ranker = agent._tool_ranker
        agent._tool_ranker = lambda tools, mode=None: (lambda text, k: ["web"])
        self.addCleanup(setattr, agent, "_tool_ranker", original_ranker)

    def _trace(self, **kwargs):
        """Write one trace into a temp dir and read it back."""
        import evals
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "TRACES_DIR", Path(tmp)):
                evals.record_trace(user_request="q", tool_calls=[],
                                   final_reply="a", duration_ms=1,
                                   prompt_text="p", **kwargs)
                files = list(Path(tmp).glob("*.json"))
                self.assertEqual(len(files), 1, "expected exactly one trace file")
                return json.loads(files[0].read_text(encoding="utf-8"))

    def test_routing_records_the_exposed_set(self):
        agent._set_turn_route("capture the screen")
        self.assertEqual(set(agent._ROUTED.exposed),
                         set(agent._ROUTED.allowed) - {"chat", "done"})

    def test_a_grant_is_recorded_on_the_turn(self):
        agent._set_turn_route("capture the screen")
        ok, message = agent._grant_requested_tool("gmail")
        self.assertTrue(ok, message)
        self.assertEqual(list(agent._ROUTED.granted), ["gmail"])

    def test_a_denied_grant_is_not_recorded(self):
        # Recording a refusal as a grant would make the recovery rate read as
        # success, which is the metric the <5% gate is measured on.
        import copilot_tool
        agent._set_turn_route("capture the screen")
        ok, message = agent._grant_requested_tool(copilot_tool.SCREEN_COPILOT_TOOL)
        self.assertFalse(ok, message)
        self.assertEqual(list(agent._ROUTED.granted), [])

    def test_the_trace_carries_the_route_decision(self):
        trace = self._trace(exposed_tools=["files", "web"], granted_tools=["gmail"])
        self.assertEqual(trace["exposed_tools"], ["files", "web"])
        self.assertEqual(trace["granted_tools"], ["gmail"])
        self.assertIs(trace["grant_needed"], True)

    def test_a_turn_that_needed_no_grant_records_false(self):
        trace = self._trace(exposed_tools=["files", "web"], granted_tools=["web"])
        self.assertIs(trace["grant_needed"], False)

    def test_an_unrouted_turn_records_unknown_not_false(self):
        # Group turns skip routing. Recording that as "no grant needed" would
        # silently fill the recovery metric with turns that never pruned anything.
        trace = self._trace()
        self.assertIsNone(trace["exposed_tools"])
        self.assertIsNone(trace["grant_needed"])

    def test_a_turn_reports_the_route_it_actually_used(self):
        def turn(user_input, conversation_history, on_step=None, stop_event=None):
            agent._set_turn_route(user_input)
            agent._grant_requested_tool("gmail")
            return ["Action: chat() -> Result: AI: done"]

        import evals
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(agent, "_build_plan_prompt", return_value="p"), \
                    mock.patch.object(agent, "_auto_route_complex_request",
                                      return_value=None), \
                    mock.patch.object(evals, "TRACES_DIR", Path(tmp)), \
                    mock.patch.object(agent, "_run_agent_turn_impl",
                                      side_effect=turn):
                agent.run_agent_turn("capture the screen", [])
            files = list(Path(tmp).glob("*.json"))
            self.assertEqual(len(files), 1, "expected exactly one trace file")
            trace = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertIn("files", trace["exposed_tools"])
        self.assertIn("gmail", trace["granted_tools"])
        self.assertNotIn("gmail", trace["exposed_tools"])
        self.assertIs(trace["grant_needed"], True)


class FormattingCueTests(unittest.TestCase):
    """Spec §14 item 101: the one regression the K=8 sweep showed.

    `format_miss_rate` went 0.0119 -> 0.1786 between the `all` arm and the K=8
    arm (2 of 168 tool cases -> 30 of 168), and no headline metric of the suite
    prints that. `evals._looks_like_a_call` is what assigns the label, and it
    fires on `^name(arg)$` *or* on a reply that starts with `<tool` -- so the
    label does not by itself say which shape the model wrote. Reading the stored
    replies of the shipped K=8 arm (item 109) settles it: 23 of 23 begin with
    `<tool`, 0 match `^name(arg)$`, and the same is true of the 35 in the `all`
    arm. These tests score prompt
    *shape*, not model behaviour, because the shape costs nothing to check --
    though the first thing checking it showed (item 109) is that the instruction
    block is byte-identical between the two arms and only the catalog length
    differs, so shape cannot carry the 35 -> 23 either. Item 110 fixed the 23 in
    the parser instead, which is why this stays an expected failure rather than a
    prompt-budget decision.
    """

    def _mode(self, mode, k="8", ranked=None):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        original_get = agent._cfg.get
        agent._cfg.get = lambda key, default="": {
            "TOOL_ROUTING_MODE": mode, "TOOL_ROUTING_K": k,
        }.get(key, default)
        self.addCleanup(setattr, agent._cfg, "get", original_get)
        if ranked is not None:
            original_ranker = agent._tool_ranker
            agent._tool_ranker = lambda tools, mode=None: (
                lambda text, k: list(ranked))
            self.addCleanup(setattr, agent, "_tool_ranker", original_ranker)

    @staticmethod
    def _row_gaps(prompt):
        """Blank lines sitting between two `- name:` rows of the catalog."""
        lines = prompt.split("\n")
        rows = [i for i, line in enumerate(lines) if line.startswith("- ")]
        if len(rows) < 2:
            return []
        return [i for i in range(rows[0], rows[-1] + 1)
                if not lines[i].startswith("- ")]

    def test_a_forced_row_joins_the_catalog_rather_than_starting_a_second_one(self):
        # The splice is retrieval-only: under `all`, `load_skill` is already in
        # the sorted catalog, so the branch in `_route_prompt` never runs. When
        # it does run it appends "\\n\\n- load_skill: ...", which leaves the row
        # outside the list it belongs to — a one-row block, blank-lined, sitting
        # directly above the protocol text. The row must join the list.
        self._mode("retrieval", ranked=["media", "system", "info"])
        prompt, selected = agent._route_prompt("play some music")
        self.assertIn("load_skill", [tool.name for tool in selected])
        self.assertEqual([], self._row_gaps(prompt),
                         "the routed catalog is split by a blank line: "
                         + repr(prompt[prompt.rindex("- ") - 40:]))

    def test_the_all_catalog_is_one_contiguous_block(self):
        # Control leg. If this one were red too, the split would be a pre-existing
        # prompt bug rather than something the retrieval arm introduced, and the
        # K=8 format-miss story would lose its only structural asymmetry.
        self._mode("all")
        prompt, _selected = agent._route_prompt("play some music")
        self.assertEqual([], self._row_gaps(prompt))

    @unittest.expectedFailure
    def test_a_prompt_that_forbids_call_syntax_does_not_demonstrate_it(self):
        # The shared hazard from spec item 101. `JSON_TOOL_CALL_INSTRUCTION`
        # forbids `tool("arg")`, so any cue written in that shape elsewhere in
        # the same prompt teaches the syntax the prompt bans -- and this leg
        # sits at the end of the instruction block, nearest the response point.
        # `60f883e` reworded `TOOL_PROTOCOL` into the JSON form and this leg
        # passed; the combined arm then measured 34/168 unformatted against the
        # reword's own 23/168 control, so the reword bought nothing once the
        # catalog is pruned (item 107) and the cue is back. Expected-failure is
        # the honest label: the hazard is open on the shipped tree. self._mode
        # chooses the catalog, not this block -- agent.py:1736 splices
        # TOOL_PROTOCOL the same way at either mode -- so a future pass can only
        # come from rewording the cue, which is what cleared it last time.
        self._mode("all")
        with mock.patch.object(agent.memory, "get_user_model_block",
                               return_value=""):
            prompt = agent._build_plan_prompt("play some music", "")
        self.assertIn(agent.JSON_TOOL_CALL_INSTRUCTION, prompt)
        bare = re.findall(r'(?<![\w"\'-])\b(load_skill|request_tool|chat|done)'
                          r'\s*\(\s*["\']', prompt)
        self.assertEqual([], bare,
                         f"prompt demonstrates the syntax it forbids: {bare}")

    @unittest.expectedFailure
    def test_every_exposed_row_has_a_demonstrated_call_in_the_prompt(self):
        # Spec §14 item 109 -- the offline half of the formatting hunt, and the
        # leg that came back red. Reading the stored replies is what pointed
        # here: all 23 unformatted replies of the shipped K=8 arm are fabricated
        # `<tool ...>` envelopes carrying a *correct* cluster payload
        # (`<tool call: info {"action": "weather", "input": "Kuala Lumpur"}`),
        # and none is the bare `name(arg)` shape item 101 blamed. The model is
        # inventing an envelope, and nothing in the prompt ever shows it the one
        # the protocol asks for: across the 61 selection_v2 cases at the shipped
        # default, 771 of 771 exposed rows have no literal
        # {"tool": "<row>", "input": ...} example anywhere in the rendered text.
        # Recording this as a hazard rather than fixing it blind, because the
        # exemplar count is mode-invariant -- exactly two generic exemplars, the
        # JSON_TOOL_CALL_INSTRUCTION placeholder and request_tool, appear at
        # either mode -- so this hole cannot explain the 35 -> 23 that pruning
        # produced, and no measured number says per-row examples would close it.
        self._mode("retrieval", ranked=["web", "info", "screen"])
        prompt, selected = agent._route_prompt(
            "search the web for the race winner and describe the screen")
        names = [tool.name for tool in selected]
        self.assertGreater(len(names), 7,
                           "the leg must exercise exposure, not just the floor")
        undemonstrated = [name for name in names
                          if f'"tool": "{name}"' not in prompt]
        self.assertEqual([], undemonstrated,
                         "rows the prompt advertises but never demonstrates: "
                         f"{undemonstrated}")


if __name__ == "__main__":
    unittest.main()
