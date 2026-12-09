"""Phase 2 step 2: per-turn exposure -- keyword boost, retrieval, floor, ceiling.

Run: python -m unittest tests.test_tool_exposure -v

The boost reads prompt_catalog's already-maintained Tool.keywords table rather
than a new one, because two keyword tables that disagree is the bug class that
caused the original revert. Embedding order comes from an injected ranker so
these tests never import torch.
"""
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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


class AgentRoutingConfigTests(unittest.TestCase):
    """The config seam that decides whether retrieval runs at all."""

    def test_retrieval_is_off_until_the_sweep_sets_it(self):
        import agent
        # §5.1: "The sweep result, not a guess, still sets the default." Wiring
        # the mechanism must not silently change a live turn.
        self.assertEqual(agent._tool_routing_mode(), "all")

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


if __name__ == "__main__":
    unittest.main()
