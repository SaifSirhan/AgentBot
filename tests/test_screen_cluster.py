"""The `screen` domain tool (roadmap Phase 1 step 2).

`screen` is the first mixed-effect cluster: three read-only actions, one write
and two system_control actions share a single declaration. Everything in this
file exists because a cluster that collapses six names into one can silently
lose a property each name used to carry — batch parallelism, the polling grace,
the fast-path exemption, the read-screen reply rule, and the evidence a "saved a
screenshot" claim needs. Each test pins one of those properties on the
*resolved action*, not the tool name.

Run: python -m unittest tests.test_screen_cluster -v
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import tool_registry
from loop_guard import LoopGuard
from tool_registry import (
    BATCH_PARALLEL, BATCH_SEQUENTIAL, batch_execution_mode,
    effective_effect_class, effective_is_polling,
)

READ_ONLY_ACTIONS = ("read", "describe", "dump_tree", "displays")
# Both capture the screen: they hide the Kestrel GUI, write a PNG and read it
# back through a vision model, so neither is a plain observation.
CAPTURE_ACTIONS = ("analyze", "screenshot")
ALL_ACTIONS = READ_ONLY_ACTIONS + CAPTURE_ACTIONS + ("save",)


def _call(action, text=""):
    """A domain call in the shape the text protocol produces."""
    return {"tool": "screen", "action": action, "input": text}


def _spec():
    return agent.TOOL_REGISTRY.get("screen")


class ScreenRegistrationTests(unittest.TestCase):
    def test_screen_is_one_declaration_with_six_actions(self):
        spec = _spec()
        self.assertIsNotNone(spec, "the screen cluster is not registered")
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
        for action in READ_ONLY_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)), "read_only", action)
        self.assertEqual(
            effective_effect_class(spec, _call("save")), "write")
        for action in CAPTURE_ACTIONS:
            self.assertEqual(
                effective_effect_class(spec, _call(action)),
                "system_control", action)

    def test_an_unlisted_action_falls_back_to_the_worst_class(self):
        # Fail closed: a payload whose action the map does not know cannot be
        # treated as a read.
        spec = _spec()
        self.assertEqual(
            effective_effect_class(spec, _call("teleport")), "system_control")

    def test_only_two_actions_poll(self):
        spec = _spec()
        for action in ("screenshot", "dump_tree"):
            self.assertTrue(effective_is_polling(spec, _call(action)), action)
        for action in ("read", "describe", "analyze", "save"):
            self.assertFalse(effective_is_polling(spec, _call(action)), action)


class ScreenBatchTests(unittest.TestCase):
    """The reason the per-action map exists at all (spec §3's last row)."""

    def mode(self, *calls):
        return batch_execution_mode(list(calls), agent.TOOL_REGISTRY)[0]

    def test_two_read_actions_in_one_cluster_batch_in_parallel(self):
        self.assertEqual(self.mode(_call("read"), _call("describe")),
                         BATCH_PARALLEL)

    def test_the_display_list_batches_beside_another_read(self):
        self.assertEqual(self.mode(_call("displays"), _call("read")),
                         BATCH_PARALLEL)

    def test_a_write_action_in_the_same_cluster_forces_sequential(self):
        self.assertEqual(self.mode(_call("read"), _call("save")),
                         BATCH_SEQUENTIAL)

    def test_the_hidden_gui_action_is_not_treated_as_a_read(self):
        self.assertEqual(self.mode(_call("read"), _call("screenshot")),
                         BATCH_SEQUENTIAL)

    def test_two_captures_never_run_at_once(self):
        # Both capture actions hide the GUI, write a PNG and restore it. Run
        # concurrently they race on window visibility and one reads a screenshot
        # taken while the other still has the window hidden.
        self.assertEqual(self.mode(_call("analyze"), _call("screenshot")),
                         BATCH_SEQUENTIAL)

    def test_a_capture_never_batches_as_a_read(self):
        for action in CAPTURE_ACTIONS:
            with self.subTest(action=action):
                self.assertEqual(self.mode(_call("read"), _call(action)),
                                 BATCH_SEQUENTIAL)

    def test_a_retired_capture_name_is_not_a_read_either(self):
        # A macro recorded before the collapse still spells the capture by its old
        # name, and its action comes from ALIASES rather than the payload, so the
        # class has to resolve after the alias. At HEAD this batch was parallel.
        self.assertEqual(self.mode({"tool": "read_screen", "args": {}},
                                   {"tool": "analyze_screenshot", "args": {}}),
                         BATCH_SEQUENTIAL)

    def test_two_retired_read_names_still_batch_in_parallel(self):
        # A macro recorded before the collapse must not lose its concurrency:
        # the two retired names resolve to two read actions.
        self.assertEqual(self.mode({"tool": "read_screen", "args": {}},
                                   {"tool": "describe_screen", "args": {}}),
                         BATCH_PARALLEL)

    def test_a_retired_write_name_never_batches_as_a_read(self):
        self.assertEqual(self.mode({"tool": "read_screen", "args": {}},
                                   {"tool": "save_screenshot", "args": {}}),
                         BATCH_SEQUENTIAL)

    def test_a_retired_name_keeps_its_action_over_a_sibling_key(self):
        # Same precedence the dispatcher uses: `read_screen` is definitionally a
        # read, so a stray sibling "action" cannot smuggle a write into a batch.
        self.assertEqual(
            self.mode({"tool": "read_screen", "action": "save", "args": {}},
                      {"tool": "describe_screen", "args": {}}),
            BATCH_PARALLEL)


class ScreenAliasTests(unittest.TestCase):
    def test_old_names_carry_their_action_to_the_cluster(self):
        expected = {
            "read_screen": "read", "describe_screen": "describe",
            "analyze_screenshot": "analyze", "save_screenshot": "save",
            "screenshot_background": "screenshot", "uia_dump_tree": "dump_tree",
        }
        for old, action in expected.items():
            name, payload = tool_registry.resolve_alias_target(old, "x")
            self.assertEqual(name, "screen", old)
            self.assertEqual(payload.get("action"), action, old)
            self.assertEqual(payload.get("input"), "x", old)

    def test_old_names_are_still_dispatchable_but_not_advertised(self):
        available = set(agent._available_tool_names())
        self.assertIn("screen", available)
        for old in ("read_screen", "describe_screen", "analyze_screenshot",
                    "save_screenshot", "screenshot_background", "uia_dump_tree"):
            self.assertNotIn(old, available, old)
            self.assertIn(old, agent.VALID_TOOLS, old)

    def test_a_legacy_name_cannot_borrow_a_worse_action(self):
        # `read_screen` is definitionally a read. A stray sibling `action` from
        # a model must not turn a stored prompt or macro into a write.
        with mock.patch.object(agent, "read_screen", side_effect=lambda: "OCR"):
            with mock.patch.object(agent, "save_screenshot",
                                   side_effect=AssertionError("must not run")):
                result = agent._execute_tool_impl(
                    {"tool": "read_screen", "action": "save", "input": ""})
        self.assertEqual(result, "OCR")

    def test_an_old_name_runs_the_same_handler_as_the_cluster(self):
        seen = []
        with mock.patch.object(agent, "read_screen",
                               side_effect=lambda: seen.append("read") or "OCR"):
            cluster = agent._execute_tool_impl(_call("read"))
            legacy = agent._execute_tool_impl(
                {"tool": "read_screen", "input": ""})
        self.assertEqual(cluster, "OCR")
        self.assertEqual(legacy, "OCR")
        self.assertEqual(len(seen), 2, "the legacy name did not reach the handler")

    def test_dump_tree_still_requires_a_window(self):
        with mock.patch.object(agent, "uia_dump_tree",
                               side_effect=AssertionError("must not run")):
            result = agent._execute_tool_impl(_call("dump_tree", "   "))
        self.assertTrue(str(result).startswith("ERROR:"), result)

    def test_the_cluster_reaches_the_ui_a_action_handler_with_its_text(self):
        with mock.patch.object(agent, "uia_dump_tree",
                               side_effect=lambda text: f"tree:{text}"):
            self.assertEqual(
                agent._execute_tool_impl(_call("dump_tree", "Notepad")),
                "tree:Notepad")

    def test_the_cluster_reaches_the_display_list_handler(self):
        with mock.patch.object(agent, "list_displays",
                               side_effect=lambda: "Displays (2):"):
            self.assertEqual(
                agent._execute_tool_impl(_call("displays")),
                "Displays (2):")

    def test_an_unknown_action_is_refused_before_any_handler_runs(self):
        result = agent._execute_tool_impl(_call("teleport"))
        self.assertTrue(str(result).startswith("ERROR:"), result)


class ScreenGuardTests(unittest.TestCase):
    def _guard(self):
        return LoopGuard(registry=agent.TOOL_REGISTRY)

    def test_a_polling_action_keeps_its_five_call_allowance(self):
        guard = self._guard()
        for _ in range(5):
            self.assertEqual(
                guard.check("screen", _call("screenshot", "Stremio")).value,
                "PASS")
            guard.record("screen", _call("screenshot", "Stremio"), "SHOT")
        self.assertEqual(
            guard.check("screen", _call("screenshot", "Stremio")).value, "BLOCK")

    def test_a_screenshot_streak_does_not_shelter_a_save_loop(self):
        guard = self._guard()
        for _ in range(3):
            guard.record("screen", _call("save"), "Saved")
        self.assertEqual(guard.check("screen", _call("save")).value, "BLOCK")
        for _ in range(3):
            guard.record("screen", _call("screenshot", "Stremio"), "SHOT")
        self.assertEqual(guard.check("screen", _call("save")).value, "BLOCK")

    def test_the_fast_path_exemption_covers_cluster_actions_by_pair(self):
        guard = LoopGuard(registry=agent.TOOL_REGISTRY,
                          exempt_tools=(("screen", "screenshot"),))
        for _ in range(6):
            self.assertEqual(
                guard.check("screen", _call("screenshot", "Stremio")).value,
                "PASS")
            guard.record("screen", _call("screenshot", "Stremio"), "SHOT")
        self.assertEqual(guard.check("screen", _call("save")).value, "PASS")

    def test_the_production_exemption_list_names_the_cluster_actions(self):
        exempt = set(agent.FAST_PATH_GUARD_EXEMPT_TOOLS)
        self.assertIn(("screen", "screenshot"), exempt)
        self.assertIn(("screen", "analyze"), exempt)
        self.assertNotIn(("screen", "save"), exempt)
        self.assertNotIn(("screen", "read"), exempt)


class ScreenVerificationTests(unittest.TestCase):
    def test_the_save_action_evidences_a_saved_claim(self):
        self.assertIn("save", agent_verification_actions("save"))

    def test_a_read_action_evidences_reading_only(self):
        self.assertEqual(agent_verification_actions("read"), frozenset({"read"}))
        self.assertEqual(
            agent_verification_actions("describe"), frozenset({"read"}))

    def test_the_vision_capture_still_evidences_only_a_read(self):
        """`analyze` is not a read: it hides the GUI and writes a PNG.

        Its effect class must therefore refuse batch parallelism, while the claim
        it can substantiate stays "I looked" — it reports text, not a file it
        promised to save. Once the class is no longer read_only the evidence can
        only come from the action table, not from `_actions_for`'s read_only
        fallback, so this pins both halves together.
        """
        spec = _spec()
        self.assertNotEqual(
            effective_effect_class(spec, _call("analyze")), "read_only")
        self.assertEqual(
            agent_verification_actions("analyze"), frozenset({"read"}))

    def test_the_hidden_gui_action_evidences_its_file(self):
        """Retargeted: the earlier assertion was `frozenset()`, and that was wrong.

        Hiding the GUI proves nothing, but the handler also writes a PNG and
        reports its path, so a truthful "I saved a screenshot" had no evidence and
        the turn ended by accusing the agent of fabricating it. `take` is not an
        enforced verb, so the capture itself needs no grant; the file does.
        """
        self.assertEqual(agent_verification_actions("screenshot"),
                         frozenset({"save", "create"}))
        self.assertNotIn("read", agent_verification_actions("screenshot"))

    def test_the_display_list_evidences_reading_only(self):
        self.assertEqual(
            agent_verification_actions("displays"), frozenset({"read"}))

    def test_an_unrecognised_action_evidences_nothing(self):
        self.assertEqual(agent_verification_actions("teleport"), frozenset())

    def test_a_retired_name_classifies_through_its_cluster(self):
        # A retired name must be a read because its alias resolves to the
        # cluster spec, not because a legacy list still happens to name it.
        import verification_adapter
        unlisted = frozenset(
            name for name in verification_adapter.LEGACY_READ_ONLY_TOOLS
            if name not in ("read_screen", "describe_screen", "analyze_screenshot",
                            "uia_dump_tree", "save_screenshot",
                            "screenshot_background"))
        with mock.patch.object(verification_adapter,
                               "LEGACY_READ_ONLY_TOOLS", unlisted):
            self.assertTrue(verification_adapter.tool_is_read_only(
                "read_screen", {}))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "save_screenshot", {}))
            self.assertFalse(verification_adapter.tool_is_read_only(
                "screenshot_background", {}))


def agent_verification_actions(action):
    from verification_adapter import _actions_for
    return _actions_for("screen", {"action": action, "input": "x"})


class ScreenTurnBehaviourTests(unittest.TestCase):
    """`read_screen` on step 0 forces a plain-text answer next (agent.py:7829).

    Nothing tested that branch, so collapsing the name would have dropped it
    without a single failure.
    """

    def test_the_rule_fires_for_the_cluster_spelling(self):
        self.assertTrue(agent._is_screen_read_call(_call("read")))

    def test_the_rule_still_fires_for_the_legacy_name(self):
        self.assertTrue(
            agent._is_screen_read_call({"tool": "read_screen", "input": ""}))

    def test_the_rule_does_not_fire_for_other_screen_actions(self):
        for action in ("describe", "analyze", "save", "screenshot", "dump_tree",
                       "displays"):
            self.assertFalse(agent._is_screen_read_call(_call(action)), action)


class DomainPayloadParseTests(unittest.TestCase):
    """spec §6 / §14 item 2: the `action` key is overloaded (spec §14)."""

    def test_a_domain_payload_without_a_tool_name_is_not_echoed_as_chat(self):
        action, error = agent.parse_action(
            '{"action": "read", "input": "x"}')
        self.assertIsNone(action, f"echoed as {action!r}")
        self.assertIn("not a valid tool name", error)

    def test_a_legacy_action_field_naming_a_real_tool_still_parses(self):
        # Positive control: narrowing must not break {"action": "weather"}.
        action, error = agent.parse_action(
            '{"action": "weather", "input": "Kuala Lumpur"}')
        self.assertIsNone(error, error)
        self.assertEqual(action["tool"], "weather")

    def test_the_sibling_form_survives_parsing(self):
        action, error = agent.parse_action(
            '{"tool": "screen", "action": "read", "input": "x"}')
        self.assertIsNone(error, error)
        self.assertEqual(action["tool"], "screen")
        self.assertEqual(action["action"], "read")


class ScreenAvailabilityTests(unittest.TestCase):
    """The autonomous loop's grant gate, asserted on both spellings.

    End-to-end coverage for the retired-name direction lives in
    `tests/test_autonomous_integration.py`; the asymmetric direction — a grant
    of one read action must not open the cluster's write actions — is pinned
    here because nothing else would notice it silently widening.
    """

    def _loop(self, catalog):
        return agent.autonomous_engine.AutonomousLoop(
            llm=lambda _: "DONE",
            execute_tool=lambda *_: agent.autonomous_engine.ToolResult(True, ""),
            verify_goal=lambda *_: agent.autonomous_engine.Verification(True, ""),
            authorize=lambda *_: True,
            tool_descriptions=catalog,
            max_steps=3,
        )

    def test_a_cluster_grant_covers_a_retired_spelling(self):
        loop = self._loop({"screen": "args: {...}"})
        self.assertTrue(loop._declares_tool("screenshot_background"))
        self.assertTrue(loop._declares_tool("read_screen"))

    def test_a_retired_action_grant_does_not_cover_the_cluster(self):
        loop = self._loop({"analyze_screenshot": "args: {...}"})
        self.assertFalse(loop._declares_tool("screen"))
        self.assertTrue(loop._declares_tool("analyze_screenshot"))


class ScreenAutonomousCatalogTests(unittest.TestCase):
    """The autonomous text catalog is the cluster's only chance to teach actions.

    `_autonomous_tool_spec` hardcodes a string-arg shape for every tool, so a
    collapsed cluster would be advertised as `{"input": string}` — and every
    call the model then makes fails the `required: ["action"]` schema.
    """

    def test_the_autonomous_catalog_advertises_the_action_field(self):
        spec = agent._autonomous_tool_spec("screen")
        self.assertIn('args: {"action"', spec)
        for action in ALL_ACTIONS:
            self.assertIn(action, spec)
        self.assertNotIn('args: {"input": string}', spec)

    def test_a_string_only_tool_keeps_the_string_shape(self):
        # Positive control: the cluster branch must not leak into plain tools.
        self.assertIn('args: {"input": string}',
                      agent._autonomous_tool_spec("news"))

    def test_an_advertised_action_is_the_shape_the_handler_accepts(self):
        seen = []
        with mock.patch.object(agent, "read_screen",
                               side_effect=lambda: seen.append(1) or "OCR"):
            result = agent._execute_tool_impl(
                {"tool": "screen", "args": {"action": "read"}})
        self.assertEqual(result, "OCR")
        self.assertEqual(seen, [1])


class ScreenDisplayListingTests(unittest.TestCase):
    """`screen(displays)` exposes the multi-monitor inventory to the model."""

    TWO_DISPLAYS = [
        {"index": 1, "left": 0, "top": 0, "width": 1920, "height": 1080,
         "scale": 1.0},
        {"index": 2, "left": -1600, "top": -300, "width": 1600, "height": 900,
         "scale": 1.5},
    ]

    def test_the_handler_lists_both_displays_with_position_and_scale(self):
        fake = mock.Mock()
        fake.list_displays.return_value = self.TWO_DISPLAYS
        del fake.format_displays
        with mock.patch.object(agent, "_os_control_module", return_value=fake):
            report = agent.list_displays()
        self.assertIn("Displays (2):", report)
        self.assertIn("[1] 1920x1080 at (0,0), 100% scale", report)
        self.assertIn("[2] 1600x900 at (-1600,-300), 150% scale", report)

    def test_the_handler_prefers_the_os_control_formatter(self):
        fake = mock.Mock()
        fake.list_displays.return_value = self.TWO_DISPLAYS
        fake.format_displays.return_value = "formatted displays"
        with mock.patch.object(agent, "_os_control_module", return_value=fake):
            self.assertEqual(agent.list_displays(), "formatted displays")
        fake.format_displays.assert_called_once_with(self.TWO_DISPLAYS)

    def test_an_empty_display_list_is_reported_not_hidden(self):
        fake = mock.Mock()
        fake.list_displays.return_value = []
        del fake.format_displays
        with mock.patch.object(agent, "_os_control_module", return_value=fake):
            self.assertEqual(agent.list_displays(), "No displays found.")

    def test_os_control_failure_is_returned_as_an_error(self):
        with mock.patch.object(agent, "_os_control_module",
                               side_effect=RuntimeError("no mss")):
            report = agent.list_displays()
        self.assertTrue(report.startswith("ERROR:"), report)
        self.assertIn("no mss", report)


if __name__ == "__main__":
    unittest.main()
