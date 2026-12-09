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


if __name__ == "__main__":
    unittest.main()
