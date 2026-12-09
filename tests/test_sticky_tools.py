"""Regression tests for the full toolset across turns.

Routing no longer carries a keyword-selected subset between turns, so every
turn exposes the same catalog. The old carryover tests are replaced by this
invariant.
Run: python -m unittest tests.test_sticky_tools -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent  # noqa: E402
import tool_registry  # noqa: E402


class FullToolsetTurnTests(unittest.TestCase):
    def setUp(self):
        agent._clear_turn_route()
        agent._set_copilot_runtime(approval_handler=mock.Mock())
        self.addCleanup(agent._clear_turn_route)
        self.addCleanup(agent._clear_copilot_runtime)
        patchers = [
            mock.patch.object(agent, "GROUP_MODE", False),
            mock.patch.object(
                agent, "_generate_skill_from_turn", return_value=""),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_turn(self, request, actions, history, allowed):
        sequence = iter(actions)

        def planner(_input, _context):
            allowed.append(set(getattr(agent._ROUTED, "allowed", None) or ()))
            return next(sequence), None

        def execute(action):
            return f"AI: {action.get('input', '')}"

        with mock.patch.object(
                agent, "get_valid_action", side_effect=planner), \
                mock.patch.object(
                    agent, "execute_tool", side_effect=execute), \
                mock.patch("rag_tool.search_documents", return_value=""):
            return agent._run_agent_turn_impl(request, history)

    def test_follow_up_turn_exposes_the_same_full_catalog(self):
        # The full-catalog invariant is the `all` arm's contract, so the arm is
        # named rather than inherited: since §5.2 step 6 the shipped default
        # prunes each turn, which is what the leg below pins.
        with mock.patch.object(agent, "_tool_routing_mode", return_value="all"):
            history = []
            first_allowed = []
            self.run_turn(
                "use rag_search to find the telegram messages",
                [
                    {"tool": "rag_search", "input": "love you"},
                    {"tool": "chat", "input": "found it"},
                ],
                history,
                first_allowed,
            )
            self.assertEqual(
                first_allowed[0],
                set(agent.VALID_TOOLS) - agent.prompt_catalog.SECURITY_TOOLS
                - set(tool_registry.ALIASES))

            second_allowed = []
            self.run_turn(
                "yeah",
                [{"tool": "chat", "input": "ok"}],
                history,
                second_allowed,
            )
            self.assertEqual(
                second_allowed[0],
                set(agent.VALID_TOOLS) - agent.prompt_catalog.SECURITY_TOOLS
                - set(tool_registry.ALIASES))

    def test_a_tool_used_before_an_aborted_turn_is_still_available(self):
        # Also the `all` arm's contract: which rows a pruned follow-up keeps is
        # the embedder's business, so this leg pins the no-revoke-on-abort
        # property against an unpruned catalog.
        with mock.patch.object(agent, "_tool_routing_mode", return_value="all"):
            history = []
            sequence = iter([
                {"tool": "screenshot_background", "input": ""},
                RuntimeError("provider died"),
            ])

            def planner(_input, _context):
                item = next(sequence)
                if isinstance(item, Exception):
                    raise item
                return item, None

            with mock.patch.object(
                    agent, "get_valid_action", side_effect=planner), \
                    mock.patch.object(
                        agent, "execute_tool",
                        side_effect=lambda action: "Saved: shot.png"), \
                    mock.patch("rag_tool.search_documents", return_value=""):
                with self.assertRaises(RuntimeError):
                    agent._run_agent_turn_impl(
                        "take a screenshot of the screen", history)

            followup_allowed = []
            self.run_turn(
                "yeah",
                [{"tool": "chat", "input": "ok"}],
                history,
                followup_allowed,
            )
            # The step was spelled with a retired name, so stickiness must carry the
            # cluster it resolves to rather than pin a name the catalog no longer
            # advertises.
            self.assertIn("screen", followup_allowed[0])
            self.assertNotIn("screenshot_background", followup_allowed[0])

    def test_the_shipped_default_prunes_a_bare_follow_up_and_keeps_the_hatch(self):
        """Retrieval's half of this module's story (§5.2 step 6).

        Cross-turn stickiness was removed on purpose, and retrieval then makes a
        one-word follow-up carry strictly fewer rows than the catalog it used to
        advertise. Which rows go is the embedder's business, so this names the
        two things that must hold anyway: the turn is pruned, and the way back
        into the prompt (`request_tool`) survives the prune.
        """
        with mock.patch.object(agent, "_tool_routing_mode",
                               return_value="retrieval"):
            agent._clear_turn_route()
            self.addCleanup(agent._clear_turn_route)
            allowed = []
            self.run_turn("yeah", [{"tool": "chat", "input": "ok"}], [], allowed)
            prompt = agent._build_plan_prompt("yeah", "")
        full = (set(agent.VALID_TOOLS) - agent.prompt_catalog.SECURITY_TOOLS
                - set(tool_registry.ALIASES))
        self.assertLess(len(allowed[0]), len(full),
                        f"follow-up exposed {len(allowed[0])} of {len(full)} rows")
        self.assertIn(agent.TOOL_PROTOCOL, prompt)

    def test_group_turns_do_not_publish_a_turn_allowlist(self):
        with mock.patch.object(agent, "GROUP_MODE", True):
            agent._set_turn_route("hello")
            self.assertIsNone(getattr(agent._ROUTED, "allowed", None))


if __name__ == "__main__":
    unittest.main()
