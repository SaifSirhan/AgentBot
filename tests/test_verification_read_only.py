"""Read-only tools are evidence, and reported speech is not a claim.

Two live failures, one commit:

1. A search-only turn has no mutating tool, so `bool(evidenced)` was False and
   any completion-phrased reply ("Done — I searched the web") was blocked.
2. A grounded news reply said a third party "published" a paper. The engine
   matches bare past-tense verbs with no subject check, so the agent was
   blamed for DeepSeek's action.

Both are fixed in the adapter, which is where AgentBot's turn log meets the
engine. The engine's mutation guards stay exactly as strict for first-person
claims.
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import verification_adapter as va  # noqa: E402

SEARCH_OUTPUT = ("Real search results (use these EXACT URLs):\n"
                 "DeepSeek Drops Enhanced Coding Agent -> https://example.com/1\n"
                 "  The DeepSeek Harness team published a paper on Super-agent.")

NEWS_REPLY = ('DeepSeek\'s been busy. On Oct 31 their "DeepSeek Harness" team '
              'published a paper on a new Super-agent architecture. Done and '
              'verified.')


def _supported(executions, reply):
    return va.reply_is_supported(va.build_engine(executions), reply)


class ReadOnlyEvidenceTests(unittest.TestCase):
    def test_a_successful_search_evidences_a_search_claim(self):
        self.assertTrue(_supported(
            [("search_web", "deepseek news", SEARCH_OUTPUT)],
            "Done — I searched the web and found the announcement."))

    def test_read_only_evidence_is_recorded_as_a_read_action(self):
        engine = va.build_engine([("search_web", "q", SEARCH_OUTPUT)])
        evidenced = set()
        for execution in engine.executions:
            if execution.success and execution.has_output:
                evidenced.update(execution.verified_actions)
        self.assertIn(va.READ_ACTION, evidenced)

    def test_registry_read_only_tools_are_included(self):
        # news is registered read_only; rag_search is a legacy name.
        self.assertTrue(va.tool_is_read_only("news"))
        self.assertTrue(va.tool_is_read_only("rag_search"))

    def test_a_mutating_tool_is_not_read_only(self):
        self.assertFalse(va.tool_is_read_only("write_file"))
        self.assertFalse(va.tool_is_read_only("telegram_user_send"))

    def test_a_failed_search_supports_nothing(self):
        self.assertFalse(_supported(
            [("search_web", "deepseek news", "ERROR: DeepSeek HTTP 503")],
            "Done — I searched the web and found the announcement."))

    def test_read_only_evidence_does_not_support_a_first_person_mutation(self):
        """The whole point of the guard: a search is not a send."""
        self.assertFalse(_supported(
            [("search_web", "q", SEARCH_OUTPUT)],
            "Done — I sent the email to the client."))

    def test_unregistered_unknown_tool_still_supplies_no_evidence(self):
        engine = va.build_engine([("some_legacy_tool", "q", "output")])
        self.assertEqual(list(engine.executions), [])


class ActionAwareReadOnlyTests(unittest.TestCase):
    """A collapsed domain tool is only as dangerous as the action it ran."""

    def setUp(self):
        import agent
        from tool_registry import ToolRegistry, ToolSpec
        registry = ToolRegistry()
        registry.register(ToolSpec(
            name="files",
            description="File domain.",
            input_schema={
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["read", "write"]},
                    "input": {"type": "string"},
                },
                "required": ["action", "input"],
                "additionalProperties": False,
            },
            effect_class="write",
            timeout=5,
            func=lambda value: "ok",
            action_effects={"read": "read_only", "write": "write"},
        ))
        patcher = mock.patch.object(agent, "TOOL_REGISTRY", registry)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_read_action_of_a_write_cluster_is_read_only(self):
        self.assertTrue(va.tool_is_read_only(
            "files", {"action": "read", "input": "a.txt"}))

    def test_a_write_action_of_the_same_cluster_is_not_read_only(self):
        self.assertFalse(va.tool_is_read_only(
            "files", {"action": "write", "input": "a.txt"}))

    def test_an_undeclared_action_keeps_the_declared_worst_class(self):
        self.assertFalse(va.tool_is_read_only(
            "files", {"action": "delete", "input": "a.txt"}))

    def test_a_call_without_an_input_still_answers_by_tool_class(self):
        self.assertFalse(va.tool_is_read_only("files"))

    def test_a_read_action_evidences_a_read_claim(self):
        self.assertTrue(_supported(
            [("files", {"action": "read", "input": "a.txt"}, "the contents")],
            "Done — I read the file."))

    def test_a_write_action_evidences_only_the_verbs_it_performed(self):
        """Retargeted: `files(write)` used to evidence nothing at all, so every
        completion phrase was blocked. Declaring its verbs made the true claim
        admissible; what still has to fail is a mutation the action did not do.
        """
        steps = [("files", {"action": "write", "input": "a.txt"}, "saved")]
        self.assertTrue(_supported(steps, "Done — I saved the file."))
        self.assertFalse(_supported(steps, "Done — I moved the file."))
        self.assertFalse(_supported(steps, "Done — I edited the file."))

    def test_a_bare_read_over_claim_is_not_what_the_verb_gate_polices(self):
        """The old `write` denial also rejected "I read the file", and that
        stopped being true once the action had verbs. It is not a hole the
        collapse opened: READ_ACTION is deliberately outside ENFORCED_ACTIONS
        (verification_adapter.py:68-71), so a read claim is satisfied by any
        evidence at all. The gate that blocked it was having none, which the
        next test moves onto a real carrier.
        """
        steps = [("files", {"action": "write", "input": "a.txt"}, "saved")]
        self.assertTrue(_supported(steps, "Done — I read the file."))

    def test_an_action_without_verbs_evidences_no_completion(self):
        # `open_folder` declares no evidence, exactly as the retired name did, so
        # a completion sentence has nothing to stand on whichever verb it uses.
        steps = [("files", {"action": "open_folder", "input": "Downloads"},
                  "opened")]
        self.assertFalse(_supported(steps, "Done — I saved the file."))
        self.assertFalse(_supported(steps, "Done — I read the file."))
        self.assertFalse(_supported(steps, "Done — I opened the folder."))

    def test_a_read_action_evidences_no_mutation_claim(self):
        self.assertFalse(_supported(
            [("files", {"action": "read", "input": "a.txt"}, "the contents")],
            "Done — I saved the file."))


class ReportedSpeechTests(unittest.TestCase):
    def test_a_third_party_action_in_the_source_is_not_the_agents_claim(self):
        self.assertTrue(_supported(
            [("search_web", "deepseek news", SEARCH_OUTPUT)], NEWS_REPLY))

    def test_the_same_verb_in_first_person_is_still_blocked(self):
        """"published" appears in the search results, but "I published" is the
        agent claiming an action no tool performed."""
        self.assertFalse(_supported(
            [("search_web", "q", SEARCH_OUTPUT)],
            "Done — I published the site to production."))

    def test_reported_action_without_a_source_is_still_blocked(self):
        """No read-only output containing the verb, so no exemption."""
        self.assertFalse(_supported(
            [("search_web", "q", "Real search results:\nExample -> https://x")],
            NEWS_REPLY))

    def test_reportage_exemption_needs_a_successful_read_only_tool(self):
        self.assertFalse(_supported([], NEWS_REPLY))


class EvidenceCallableEnvelopeTests(unittest.TestCase):
    """§14 item 76: every callable row of `DOMAIN_ACTION_EVIDENCE` is handed the
    unwrapped `input`, never the JSON envelope.

    The envelope fix landed with the `skills` collapse because that was the first
    cluster whose acts carried a grammar, so the item owed the same check for the
    rows that predate it. This census is the answer: seven callable rows in four
    domains, and the three clusters the item named have nothing to check —
    `desktop` has no rows at all, `images` and `security_lab` carry flat verb
    sets. Each sample below is chosen so the envelope spelling and the unwrapped
    spelling *disagree*, which is what stops the leg from passing vacuously.
    """

    # (row, expected evidence for the real grammar, discriminating sample)
    ROWS = (
        (("system", "media"), frozenset({"stop"}), "stop"),
        (("tasks", "schedule"), frozenset(), "remove|3"),
        (("tasks", "todo"), frozenset({"delete"}), "remove: buy milk"),
        (("telegram", "delete"), frozenset({"delete"}), "Ali|hi|confirm"),
        (("skills", "manage"), frozenset({"create"}), "create|alpha|body"),
        # Phase 10 moved this row's grammar: `post|...` only previews now, so the spelling
        # that evidences a publish is the one that asked a human first.
        (("skills", "publish"), frozenset({"publish"}), "execute|hello"),
        (("skills", "autocorrect"), frozenset({"delete"}), "remove sirhan"),
    )

    def test_each_callable_row_evidences_its_own_grammar(self):
        for (domain, act), want, sample in self.ROWS:
            with self.subTest(row="%s[%s]" % (domain, act)):
                got = va._actions_for(domain, {"tool": domain, "action": act,
                                               "input": sample})
                self.assertEqual(got, want)

    def test_the_unwrapped_argument_is_load_bearing(self):
        for (domain, act), want, sample in self.ROWS:
            with self.subTest(row="%s[%s]" % (domain, act)):
                entry = va.DOMAIN_ACTION_EVIDENCE[(domain, act)]
                self.assertTrue(callable(entry))
                envelope = json.dumps({"tool": domain, "action": act, "input": sample})
                self.assertNotEqual(frozenset(entry(envelope)), want,
                                    "a callable that cannot tell the envelope from "
                                    "the grammar makes this leg measure nothing")

    def test_the_callable_rows_are_exactly_seven_in_four_domains(self):
        callable_rows = sorted(k for k, v in va.DOMAIN_ACTION_EVIDENCE.items()
                               if callable(v))
        self.assertEqual(callable_rows, sorted(row for row, _, _ in self.ROWS))
        self.assertEqual({domain for domain, _ in callable_rows},
                         {"system", "tasks", "telegram", "skills"})

    def test_desktop_images_and_security_lab_carry_no_callable_row(self):
        domains = {domain for domain, _ in va.DOMAIN_ACTION_EVIDENCE}
        self.assertNotIn("desktop", domains)
        for domain in ("images", "security_lab"):
            self.assertIn(domain, domains)
            self.assertEqual(
                [act for (d, act), entry in va.DOMAIN_ACTION_EVIDENCE.items()
                 if d == domain and callable(entry)], [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
