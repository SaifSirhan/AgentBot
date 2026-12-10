"""Roadmap Phase 3: brief/tier declarations and the tool payload budget.

Run: python -m unittest tests.test_tool_budget -v
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import native_tools
import prompt_catalog
from tool_registry import (
    BRIEF_MAX_CHARS,
    Budget,
    PricedDecl,
    ToolSpec,
    budget,
)


def _spec(name="demo", **overrides):
    fields = dict(
        name=name,
        description="A demo tool that exists so the budget has something to "
                    "price. It performs no work and belongs to no capability "
                    "the agent actually has.",
        input_schema={"type": "string", "minLength": 1},
        effect_class="read_only",
        timeout=10,
        func=lambda *a, **k: "",
    )
    fields.update(overrides)
    return ToolSpec(**fields)


def _decl(name, chars, tier=None, brief_chars=None):
    return PricedDecl(name=name, chars=chars, tier=tier,
                      brief_chars=brief_chars)


class ToolSpecMetaFields(unittest.TestCase):
    """brief/tier are declaration metadata; they never reach a prompt line."""

    def test_brief_and_tier_default_to_none(self):
        spec = _spec()
        self.assertIsNone(spec.brief)
        self.assertIsNone(spec.tier)

    def test_brief_and_tier_are_accepted(self):
        spec = _spec(brief="Say what one tool does.", tier="core")
        self.assertEqual(spec.brief, "Say what one tool does.")
        self.assertEqual(spec.tier, "core")

    def test_unknown_tier_is_rejected(self):
        with self.assertRaises(ValueError):
            _spec(tier="essential")

    def test_blank_brief_is_rejected(self):
        with self.assertRaises(ValueError):
            _spec(brief="   ")

    def test_brief_longer_than_the_cap_is_rejected(self):
        with self.assertRaises(ValueError):
            _spec(brief="x" * (BRIEF_MAX_CHARS + 1))

    def test_a_brief_at_the_cap_is_accepted(self):
        spec = _spec(brief="x" * BRIEF_MAX_CHARS)
        self.assertEqual(len(spec.brief), BRIEF_MAX_CHARS)

    def test_catalog_description_carries_neither_field(self):
        fat = _spec().catalog_description()
        briefed = _spec(brief="Say what one tool does.",
                        tier="core").catalog_description()
        self.assertEqual(fat, briefed)


class BudgetWithNoLimits(unittest.TestCase):

    def test_unset_budget_keeps_every_declaration_fat_in_order(self):
        decls = [_decl("a", 100, "core"), _decl("b", 200), _decl("c", 50)]
        plan = budget(decls)
        self.assertEqual(plan.names, ("a", "b", "c"))
        self.assertEqual(plan.briefs, frozenset())
        self.assertEqual(plan.dropped, ())
        self.assertEqual(plan.chars, 350)
        self.assertTrue(plan.fits)

    def test_empty_budget_object_is_the_same_as_no_budget(self):
        decls = [_decl("a", 100, "core"), _decl("b", 200)]
        self.assertEqual(budget(decls, Budget()), budget(decls))


class BudgetToolLimit(unittest.TestCase):

    def test_tool_limit_drops_extras_and_keeps_every_core_row(self):
        decls = [
            _decl("files", 700, "core"),
            _decl("media", 900),
            _decl("gmail", 500),
            _decl("web", 700, "core"),
            _decl("info", 600),
        ]
        plan = budget(decls, Budget(max_tools=3))
        self.assertIn("files", plan.names)
        self.assertIn("web", plan.names)
        self.assertEqual(len(plan.names), 3)
        self.assertEqual(sorted(plan.dropped), ["info", "media"])

    def test_declarations_are_dropped_most_expensive_first(self):
        decls = [_decl("cheap", 100), _decl("dear", 900), _decl("mid", 400)]
        plan = budget(decls, Budget(max_tools=2))
        self.assertEqual(plan.dropped, ("dear",))

    def test_survivors_keep_the_input_order(self):
        decls = [_decl("zeta", 100), _decl("alpha", 900), _decl("mid", 400)]
        plan = budget(decls, Budget(max_tools=2))
        self.assertEqual(plan.names, ("zeta", "mid"))


class BudgetCompactsBeforeItDrops(unittest.TestCase):

    def test_briefs_are_used_before_any_tool_is_lost(self):
        decls = [
            _decl("a", 700, "core", 150),
            _decl("b", 600, None, 140),
            _decl("c", 500, None, 130),
        ]
        plan = budget(decls, Budget(max_chars=1000))
        self.assertEqual(plan.names, ("a", "b", "c"))
        self.assertEqual(plan.dropped, ())
        self.assertEqual(plan.briefs, frozenset({"a", "b", "c"}))
        self.assertEqual(plan.chars, 420)

    def test_a_row_without_a_brief_stays_fat(self):
        decls = [_decl("a", 700, "core", 150), _decl("b", 600)]
        plan = budget(decls, Budget(max_chars=900))
        self.assertEqual(plan.briefs, frozenset({"a"}))
        self.assertEqual(plan.names, ("a", "b"))
        self.assertEqual(plan.chars, 750)

    def test_fat_survives_when_it_already_fits(self):
        decls = [_decl("a", 100, "core", 90), _decl("b", 100, None, 80)]
        plan = budget(decls, Budget(max_chars=4000))
        self.assertEqual(plan.briefs, frozenset())


class BudgetCharLimitAfterCompaction(unittest.TestCase):

    def test_extras_are_dropped_until_the_budget_fits(self):
        # Compacting alone is not enough (580 > 500), so extras go. Losing the
        # dearest extra buys room for the cheap one, which is the point of
        # pricing before pruning.
        decls = [
            _decl("core_a", 700, "core", 150),
            _decl("core_b", 700, "core", 150),
            _decl("extra_c", 900, None, 160),
            _decl("extra_d", 300, None, 120),
        ]
        plan = budget(decls, Budget(max_chars=500))
        self.assertEqual(plan.names, ("core_a", "core_b", "extra_d"))
        self.assertEqual(plan.dropped, ("extra_c",))
        self.assertEqual(plan.chars, 420)
        self.assertTrue(plan.fits)

    def test_a_core_floor_that_cannot_fit_is_reported_not_hidden(self):
        decls = [_decl("core_a", 700, "core", 150), _decl("extra", 900)]
        plan = budget(decls, Budget(max_chars=100))
        self.assertFalse(plan.fits)
        self.assertEqual(plan.names, ("core_a",))
        self.assertEqual(plan.chars, 150)

    def test_undeclared_tier_is_treated_as_extra(self):
        decls = [_decl("untracked", 700), _decl("declared", 700, "core")]
        plan = budget(decls, Budget(max_tools=1))
        self.assertEqual(plan.names, ("declared",))


class BudgetRanksByTheProseItShips(unittest.TestCase):
    """A row is judged by the description the plan will actually send for it."""

    def test_a_fat_plan_drops_the_dearest_fat_row(self):
        # `brief_dear` costs most once briefed, `fat_dear` costs most at length.
        # This plan ships fat, so the row it must lose is `fat_dear`.
        decls = [
            _decl("core", 100, "core"),
            _decl("fat_dear", 900, None, 10),
            _decl("brief_dear", 500, None, 400),
        ]
        plan = budget(decls, Budget(max_tools=2, max_chars=5000))
        self.assertEqual(plan.names, ("core", "brief_dear"))
        self.assertEqual(plan.briefs, frozenset())
        self.assertEqual(plan.chars, 600)

    def test_a_briefed_plan_still_drops_by_brief_cost(self):
        # Same rows, but only briefed prose fits, so the ranking that decides
        # the survivor is the briefed one.
        decls = [
            _decl("core", 100, "core"),
            _decl("fat_dear", 900, None, 10),
            _decl("brief_dear", 500, None, 400),
        ]
        plan = budget(decls, Budget(max_tools=2, max_chars=120))
        self.assertEqual(plan.names, ("core", "fat_dear"))
        self.assertEqual(plan.briefs, frozenset({"fat_dear"}))
        self.assertEqual(plan.chars, 110)

    def test_briefs_still_buy_a_row_the_fat_plan_cannot_afford(self):
        # The ranking fix must not cost the compaction-first property: briefed
        # prose keeps three rows where fat prose keeps one.
        decls = [
            _decl("core", 100, "core"),
            _decl("a", 400, None, 50),
            _decl("b", 400, None, 50),
        ]
        plan = budget(decls, Budget(max_chars=250))
        self.assertEqual(plan.names, ("core", "a", "b"))
        self.assertEqual(plan.chars, 200)


class PayloadConstruction(unittest.TestCase):
    """How a budget changes the array handed to the provider."""

    def setUp(self):
        from tool_registry import ToolRegistry

        self.registry = ToolRegistry()
        self.registry.register(_spec(
            name="files",
            description="Find, read and write files on this machine, which "
                        "the agent needs for almost every task it is given.",
            brief="Read and write files.",
            tier="core"))
        self.registry.register(_spec(
            name="media",
            description="Play, queue and search video and audio across the "
                        "browser tabs and the desktop players this machine "
                        "already has open.",
            brief="Play and queue media."))
        self.registry.register(_spec(
            name="gmail",
            description="Read the mailbox.",
            brief="Read the mailbox."))
        self.names = ["files", "gmail", "media"]

    def _build(self, names=None, registry=None, **kwargs):
        return native_tools.build_specs(
            names or self.names,
            registry or self.registry,
            lambda name: "",
            **kwargs)

    def test_no_budget_keyword_reproduces_the_unbudgeted_array(self):
        self.assertEqual(self._build(), self._build(budget=None))

    def test_a_budget_everything_fits_inside_changes_no_bytes(self):
        self.assertEqual(
            self._build(),
            self._build(budget=Budget(max_tools=9, max_chars=99_999)))

    def test_survivors_keep_the_sorted_array_order(self):
        # `files` is core and always stays; between the two optional rows the
        # dearest one goes, because one lost slot buys back the most prose.
        built = self._build(budget=Budget(max_tools=2))
        self.assertEqual([s["function"]["name"] for s in built],
                         ["files", "gmail"])

    def test_a_dropped_row_leaves_a_surviving_row_byte_identical(self):
        plain = {s["function"]["name"]: s for s in self._build()}
        tight = {s["function"]["name"]: s
                 for s in self._build(budget=Budget(max_tools=2))}
        self.assertEqual(set(tight), {"files", "gmail"})
        for name in tight:
            self.assertEqual(plain[name], tight[name])

    def test_compaction_shortens_the_description_and_keeps_the_schema(self):
        spec = _spec(
            name="sprite_control",
            description="A very long description of what the desktop "
                        "companion does, written across enough words that a "
                        "tight turn cannot afford to read it.",
            brief="Move the desktop companion.",
            tier="core",
            input_schema={"type": "object",
                          "properties": {"mode": {"type": "string"}}},
            effect_class="write")
        registry = mock.Mock()
        registry.get = lambda name: spec if name == "sprite_control" else None
        fat = self._build(["sprite_control"], registry=registry)[0]
        # One character under what the full row costs: the only way to keep the
        # tool at all is to render its brief.
        tight = Budget(max_chars=native_tools.payload_size([fat]) - 1)
        brief = self._build(["sprite_control"], registry=registry,
                            budget=tight)[0]
        self.assertEqual(brief["function"]["description"], spec.brief)
        self.assertEqual(brief["function"]["parameters"],
                         fat["function"]["parameters"])
        self.assertLess(native_tools.payload_size([brief]),
                        native_tools.payload_size([fat]))

    def test_rows_without_a_brief_stay_fat_and_are_never_hidden(self):
        spec = _spec(name="gmail", description="Read the mailbox.",
                     tier="core")
        registry = mock.Mock()
        registry.get = lambda name: spec if name == "gmail" else None
        fat = self._build(["gmail"], registry=registry)[0]
        built = self._build(["gmail"], registry=registry,
                            budget=Budget(
                                max_chars=native_tools.payload_size([fat]) - 1))
        self.assertEqual(built[0]["function"]["description"],
                         "Read the mailbox.")


class LiveRegistryGates(unittest.TestCase):
    """Roadmap §6.3 gates, asserted against the registry the agent runs."""

    @classmethod
    def setUpClass(cls):
        import agent
        cls.agent = agent
        cls.names = sorted(set(agent._available_tool_names())
                           - {"chat", "done"})

    def _build(self, **kwargs):
        return native_tools.build_specs(
            self.names, self.agent.TOOL_REGISTRY,
            self.agent._router_tool_description, **kwargs)

    def test_unbudgeted_payload_is_byte_for_byte_the_current_array(self):
        baseline = self._build()
        self.assertEqual(baseline, self._build(budget=None))
        roomy = self._build(budget=Budget(
            max_tools=len(self.names), max_chars=10_000_000))
        self.assertEqual(baseline, roomy)

    def test_brief_and_tier_never_appear_in_an_outgoing_request(self):
        for built in (self._build(), self._build(budget=Budget(max_tools=6))):
            wire = json.dumps(built, ensure_ascii=False)
            self.assertNotIn('"brief"', wire)
            self.assertNotIn('"tier"', wire)
            for spec in built:
                self.assertEqual(sorted(spec), ["function", "type"])
                self.assertEqual(sorted(spec["function"]),
                                 ["description", "name", "parameters"])

    def test_core_floor_survives_every_budget_tested(self):
        registry = self.agent.TOOL_REGISTRY
        core = {name for name in self.names
                if registry.get(name) is not None
                and registry.get(name).tier == "core"}
        self.assertTrue(core, "the live registry declares no core tier")
        for limit in (1, 2, 3, 5, 8, 12, 25):
            with self.subTest(max_tools=limit):
                built = {s["function"]["name"]
                         for s in self._build(budget=Budget(max_tools=limit))}
                self.assertTrue(core <= built,
                                f"{sorted(core - built)} dropped at K={limit}")


class ConfiguredBudgetSeam(unittest.TestCase):
    """One decision, read from config, feeding both surfaces the model sees."""

    @classmethod
    def setUpClass(cls):
        import agent
        cls.agent = agent

    def _budget_from(self, values):
        def fake_get(key, default=""):
            return values.get(key, default)

        with mock.patch.object(self.agent._cfg, "get", side_effect=fake_get):
            return self.agent._tool_budget()

    def test_absent_config_values_read_as_no_budget(self):
        self.assertIsNone(self._budget_from({}))

    def test_zero_and_unparsable_budget_values_read_as_no_budget(self):
        for value in ("0", "", "abc", -5, "None"):
            with self.subTest(value=value):
                self.assertIsNone(self._budget_from(
                    {"TOOL_BUDGET_MAX_TOOLS": value,
                     "TOOL_BUDGET_MAX_CHARS": value}))

    def test_one_configured_limit_leaves_the_other_unset(self):
        limits = self._budget_from({"TOOL_BUDGET_MAX_TOOLS": "8"})
        self.assertEqual(limits, Budget(max_tools=8, max_chars=None))

    def test_both_limits_are_read_together(self):
        limits = self._budget_from({"TOOL_BUDGET_MAX_TOOLS": "8",
                                    "TOOL_BUDGET_MAX_CHARS": "4000"})
        self.assertEqual(limits, Budget(max_tools=8, max_chars=4000))

    def _routed_names(self, request="open the browser and check the weather"):
        with mock.patch.object(self.agent, "_clear_turn_route"):
            _prompt, selected = self.agent._route_prompt(request)
        return {tool.name for tool in selected}

    def test_no_budget_leaves_the_routed_catalog_exactly_as_today(self):
        # Routing is pinned to `all` so this measures the budget alone: the
        # shipped `retrieval` mode prunes the same catalog on its own.
        with mock.patch.object(self.agent, "_tool_budget",
                               return_value=None), \
             mock.patch.object(self.agent, "_tool_routing_mode",
                               return_value="all"):
            routed = self._routed_names()
        # The catalog the router starts from, minus the security pair it drops
        # for a turn that does not read as a security request.
        expected = {tool.name for tool in prompt_catalog.build_tools(
            frozenset(self.agent._available_tool_names()))}
        expected -= prompt_catalog.SECURITY_TOOLS
        self.assertEqual(routed, expected)

    def test_a_budget_bounds_the_prompt_and_the_payload_to_the_same_names(self):
        limits = Budget(max_tools=6)
        with mock.patch.object(self.agent, "_tool_budget",
                               return_value=limits):
            routed = self._routed_names()
            allowed = (routed | {"chat", "done"}) - {"chat", "done"}
            payload = native_tools.build_specs(
                sorted(allowed), self.agent.TOOL_REGISTRY,
                self.agent._router_tool_description, budget=limits)
        self.assertEqual({s["function"]["name"] for s in payload}, routed)
        self.assertLessEqual(len(routed), 6)

    def test_a_configured_budget_never_hides_the_core_floor(self):
        registry = self.agent.TOOL_REGISTRY
        core = {name for name in registry.names if registry.get(name).tier == "core"}
        with mock.patch.object(self.agent, "_tool_budget",
                               return_value=Budget(max_tools=4)):
            routed = self._routed_names()
        self.assertTrue(core <= routed, f"missing {sorted(core - routed)}")

    def test_a_budget_dropped_tool_is_still_grantable(self):
        limits = Budget(max_tools=4)
        with mock.patch.object(self.agent, "_tool_budget",
                               return_value=limits):
            routed = self._routed_names()
        withheld = {name for name in self.agent.TOOL_REGISTRY.names
                    if name not in routed}
        self.assertTrue(withheld, "the budget hid nothing, so grant is untested")
        name = sorted(withheld)[0]
        self.agent._clear_turn_route()
        try:
            self.agent._ROUTED.allowed = set(routed) | {"chat", "done"}
            self.agent._ROUTED.prompt = "- kept: description"
            ok, _message = self.agent._grant_requested_tool(name)
            self.assertTrue(ok)
            self.assertIn(name, self.agent._ROUTED.allowed)
            self.assertIn(f"- {name}:", self.agent._ROUTED.prompt)
        finally:
            self.agent._clear_turn_route()


    def test_control_signals_survive_a_budget_that_cannot_afford_anything_else(
            self):
        # finish and request_tool are how a turn ends and how it recovers a
        # withheld tool. Losing either is worse than losing any capability, and
        # neither has a ToolSpec to carry a tier, so the protection is by name.
        names = ["finish", "request_tool", "media", "gmail"]
        registry = mock.Mock()
        registry.get = lambda name: None
        built = native_tools.build_specs(
            names, registry, lambda name: "",
            budget=Budget(max_tools=2, max_chars=1))
        self.assertTrue({"finish", "request_tool"} <=
                        {s["function"]["name"] for s in built})


class ConfiguredBudgetKeys(unittest.TestCase):
    """The config surface: two opt-in keys, both shipped unset."""

    @classmethod
    def setUpClass(cls):
        import agent
        import config
        cls.agent = agent
        cls.config = config

    def test_both_budget_keys_ship_blank(self):
        for key in ("TOOL_BUDGET_MAX_TOOLS", "TOOL_BUDGET_MAX_CHARS"):
            with self.subTest(key=key):
                self.assertIn(key, self.config.DEFAULTS)
                self.assertEqual(self.config.DEFAULTS[key], "")

    def test_the_landed_config_reads_as_no_budget(self):
        # The dark-landing guarantee: on the real config file, with the real
        # defaults and no environment override, nothing is filtered. Retarget
        # this test deliberately if a budget is ever switched on.
        self.assertIsNone(self.agent._tool_budget())


class SelfCheckEntryPoint(unittest.TestCase):
    """`python tools_payload.py --self-check` prints live numbers, writes nothing."""

    @classmethod
    def setUpClass(cls):
        import agent
        import tools_payload
        cls.agent = agent
        cls.module = tools_payload
        cls.report = tools_payload.self_check()

    def test_self_check_measures_the_array_the_turn_loop_actually_builds(self):
        # The hatch is protocol rather than a catalog row, and the production
        # builder adds it to every array (Ruling A), so it belongs here too.
        live = native_tools.build_specs(
            sorted((set(self.agent._available_tool_names()) - {"chat", "done"})
                   | {self.agent.REQUEST_TOOL}),
            self.agent.TOOL_REGISTRY, self.agent._router_tool_description)
        self.assertEqual(self.report["rows"], len(live))
        self.assertEqual(self.report["chars"], native_tools.payload_size(live))

    def test_self_check_reports_the_live_metadata_leak_count_as_zero(self):
        self.assertEqual(self.report["rows_with_meta"], 0)

    def test_self_check_prices_the_brief_projection_from_the_live_registry(self):
        # A projection, so it can only ever be cheaper than what ships today,
        # and only for the rows that actually declare a brief.
        self.assertLessEqual(self.report["brief_projection_chars"],
                             self.report["chars"])
        # Counted over the advertised names, the same basis as every other
        # figure: chat and done are prose, and an unadvertised tool is not in
        # the array the projection prices.
        registry = self.agent.TOOL_REGISTRY
        advertised = set(self.agent._available_tool_names()) - {"chat", "done"}
        self.assertEqual(
            self.report["briefable_rows"],
            sum(1 for name in advertised
                if registry.get(name) is not None
                and registry.get(name).brief))

    def test_self_check_reports_a_hard_budget_measured_on_the_live_registry(self):
        check = self.report["budget_check"]
        self.assertEqual(check["max_tools"], self.module.SELF_CHECK_MAX_TOOLS)
        self.assertEqual(check["core_survivors"], check["core_rows"])
        self.assertEqual(check["chars"],
                         native_tools.payload_size(check["specs"]))
        self.assertGreaterEqual(len(check["specs"]), check["core_rows"])

    def test_self_check_prints_the_payload_size(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.module.print_self_check(self.report)
        text = out.getvalue()
        self.assertIn("chars", text)
        self.assertIn(str(self.report["chars"]), text)

    def test_self_check_writes_no_report_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(self.module, "REPORT_DIR", Path(tmp)):
                self.module.main(["--self-check"])
            self.assertEqual(list(Path(tmp).iterdir()), [])


class SettingsPayloadLine(unittest.TestCase):
    """Roadmap §6.3: the payload size is shown in the settings UI."""

    @classmethod
    def setUpClass(cls):
        import agent_gui_qt
        import tools_payload
        cls.gui = agent_gui_qt
        cls.tools_payload = tools_payload

    def test_the_note_reports_the_measured_payload_size(self):
        note = self.gui.tool_payload_note()
        report = self.tools_payload.self_check()
        self.assertIn(f"{report['rows']} tools", note)
        self.assertIn(f"{report['chars']:,} chars", note)

    def test_a_measurement_failure_names_itself_instead_of_blanking_the_line(self):
        # The panel builds on the GUI thread; a broken measurement must say so
        # rather than render an empty label a user reads as "no tools".
        with mock.patch.object(self.tools_payload, "self_check",
                               side_effect=RuntimeError("boom")):
            note = self.gui.tool_payload_note()
        self.assertIn("not measured", note)
        self.assertIn("boom", note)


class ProductionArrayHonoursTheBudget(unittest.TestCase):
    """The array a turn sends, not only the catalog the router starts from."""

    @classmethod
    def setUpClass(cls):
        import agent
        cls.agent = agent

    def _array(self, limits):
        with mock.patch.object(self.agent, "_tool_budget", return_value=limits):
            return self.agent._native_tool_array(
                set(self.agent._available_tool_names()))

    def test_a_configured_budget_bounds_the_array_a_turn_sends(self):
        unbudgeted = self._array(None)
        budgeted = self._array(Budget(max_tools=8))
        self.assertLess(len(budgeted), len(unbudgeted))
        self.assertLessEqual(len(budgeted), 8)
        self.assertIn(self.agent.REQUEST_TOOL,
                      {spec["function"]["name"] for spec in budgeted})

    def test_no_budget_sends_the_array_production_built_before(self):
        allowed = set(self.agent._available_tool_names())
        expected = native_tools.build_specs(
            sorted((allowed - {"chat", "done"}) | {self.agent.REQUEST_TOOL}),
            self.agent.TOOL_REGISTRY, self.agent._router_tool_description)
        self.assertEqual(self._array(None), expected)


if __name__ == "__main__":
    unittest.main()
