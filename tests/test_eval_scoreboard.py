"""Phase 11 scoreboard: the run index, the arms, and the variance guard.

Nothing in here contacts a provider. Every leg that could reach one runs inside an
arm whose `call` is a local stub, which is the property the roadmap gate asks for --
a rehearsal has to cost zero tokens, not merely intend to.
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent
import config
import evals
import experiential_memory as em


# Captured before any test patches them, so the one leg that has to exercise the real
# prompt assembly can put the genuine functions back.
_REAL_BUILDER = agent._build_plan_prompt
_REAL_CLEAR = agent._clear_turn_route


MINI = {
    "name": "mini",
    "mode": "selection_only",
    "version": 1,
    "cases": [
        {"id": "m_weather", "request": "will it rain in KL tomorrow",
         "expected_tool": "weather"},
        {"id": "m_screen", "request": "what is on my screen right now",
         "expected_tool": "screen", "expected_action": "read"},
        {"id": "m_fetch", "request": "open example.com and read it",
         "expected_tool": "web", "expected_action": "fetch",
         "expected_input_contains": "example.com"},
        {"id": "m_ask", "request": "how is your day going", "expected_tool": None},
    ],
}


def call_reply(tool, action=None, inp="example.com"):
    payload = {"tool": tool, "input": inp}
    if action:
        payload["action"] = action
    return json.dumps(payload)


def perfect_stub(prompt=None, **kwargs):
    """Answers each mini case with the pair its fixture marks correct."""
    text = str(prompt or "")
    if "rain in KL" in text:
        return call_reply("weather", inp="KL")
    if "on my screen" in text:
        return call_reply("screen", "read")
    if "example.com" in text:
        return call_reply("web", "fetch")
    return '{"tool": "chat", "input": "hello"}'


def numeric_input_stub(prompt=None, **kwargs):
    """Right cluster on the fetch case, argument typed as a number instead of a str."""
    if "example.com" in str(prompt or ""):
        return json.dumps({"tool": "web", "action": "fetch", "input": 42})
    return perfect_stub(prompt)


class ScoreboardTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name in ("runs", "suites", "traces", "builtin"):
            (root / name).mkdir()
        self.root = root
        self.runs = root / "runs"
        self.enterContext(mock.patch.object(evals, "RUNS_DIR", self.runs))
        self.enterContext(mock.patch.object(evals, "SUITES_DIR", root / "suites"))
        self.enterContext(mock.patch.object(evals, "TRACES_DIR", root / "traces"))
        self.enterContext(mock.patch.object(evals, "BUILTIN_SUITES_DIR",
                                           root / "builtin"))
        (root / "builtin" / "mini.json").write_text(json.dumps(MINI),
                                                    encoding="utf-8")
        # Nothing in this file may reach a model, so the real transport is wired
        # shut rather than merely unused.
        self.enterContext(mock.patch.object(
            agent, "_call_llm",
            side_effect=AssertionError("a scoreboard test contacted a provider")))
        self.enterContext(mock.patch.object(
            agent, "_build_plan_prompt",
            side_effect=lambda request, context, *a, **k: f"prompt::{request}"))
        self.enterContext(mock.patch.object(agent, "_clear_turn_route",
                                           lambda: None))

    def run_mini(self, stub=perfect_stub, label="mini-arm", **spec_kw):
        spec = evals.arm_spec(label, call=stub, **spec_kw)
        return evals.run_arm(spec, suite_name="mini")


class IndexTests(ScoreboardTestBase):
    """The ledger beside the run files, so history can be queried not rebuilt."""

    def test_writing_a_run_appends_one_index_row(self):
        run = self.run_mini()
        rows = evals.read_index()
        self.assertEqual(1, len(rows))
        row = rows[0]
        self.assertEqual(run["run_id"], row["run_id"])
        self.assertEqual("mini", row["suite"])
        self.assertEqual("mini-arm", row["arm"])
        self.assertEqual(run["scored_cases"], row["scored_cases"])
        self.assertTrue(row["stubbed"], "a rehearsed run must read as free")

    def test_the_index_row_is_a_ledger_not_a_second_copy_of_the_run(self):
        self.run_mini()
        row = evals.read_index()[0]
        self.assertNotIn("results", row)
        self.assertEqual(sorted(evals.INDEX_FIELDS), sorted(row))

    def test_a_torn_last_line_does_not_blank_the_history(self):
        self.run_mini()
        good = evals.read_index()[0]["run_id"]
        with evals.index_path().open("a", encoding="utf-8") as handle:
            handle.write('{"run_id": "trunc')
        rows = evals.read_index()
        self.assertEqual([good], [row["run_id"] for row in rows])

    def test_reindex_finds_runs_made_before_the_index_existed(self):
        made = []
        for _ in range(2):
            run = self.run_mini()
            made.append(run["run_id"])
        evals.index_path().unlink()
        report = evals.reindex()
        self.assertEqual(2, report["rows"])
        self.assertEqual(sorted(made), sorted(row["run_id"]
                                              for row in evals.read_index()))
        # Re-running it must not double-book: the ledger is keyed by run_id.
        self.assertEqual(2, evals.reindex()["rows"])

    def test_a_run_that_cannot_be_indexed_is_still_a_run(self):
        with mock.patch.object(evals, "_append_index",
                               side_effect=OSError("disk full")):
            run = self.run_mini()
        self.assertTrue(run["index_error"])
        self.assertTrue(list(self.runs.glob("*.json")))

    def test_reindex_collapses_two_files_that_share_one_run_id(self):
        # Defensive on purpose: a run re-stamped after a clock adjustment lands in a
        # second file under the same id, and a ledger that counted it twice would
        # double-weight it in every "how many runs agree" reading.
        run = self.run_mini()
        clone = json.loads(json.dumps(run))
        clone["timestamp"] = "2099-01-01T00:00:00"
        (self.runs / "restamped.json").write_text(json.dumps(clone),
                                                  encoding="utf-8")
        evals.index_path().unlink()
        report = evals.reindex()
        self.assertEqual(1, report["rows"])
        self.assertEqual(1, report["skipped"])

    def test_history_can_be_filtered_to_one_arm(self):
        self.run_mini(label="lessons-on")
        self.run_mini(label="lessons-off")
        rows = evals.find_runs(arm="lessons-off")
        self.assertEqual(["lessons-off"], [row["arm"] for row in rows])


class ArmTests(ScoreboardTestBase):
    """An arm is a set of conditions that is verified, not a word in a filename."""

    def test_a_nonsense_arm_is_refused_when_it_is_named(self):
        for kwargs in ({"label": " "}, {"label": "x", "routing_mode": "retrival"},
                       {"label": "x", "k": 0}, {"label": "x", "k": "many"},
                       {"label": "x", "lessons": "yes"},
                       {"label": "x", "call": "not-a-function"}):
            with self.assertRaises(ValueError, msg=str(kwargs)):
                evals.arm_spec(**kwargs)

    def test_a_stubbed_arm_spends_no_provider_calls(self):
        run = self.run_mini()
        self.assertEqual(0, run["errors"])
        self.assertEqual(3, run["scored_cases"])
        self.assertEqual(1.0, run["selection_accuracy"])
        self.assertTrue(all(row["provider"] == evals.STUB_PROVIDER
                            for row in run["results"]))
        self.assertTrue(run["applied"]["stubbed"])

    def test_the_arm_label_lands_on_the_run_and_the_ledger(self):
        run = self.run_mini(label="retrieval-k3")
        self.assertEqual("retrieval-k3", run["arm"])
        self.assertEqual("retrieval-k3", evals.find_runs()[0]["arm"])

    def test_an_arm_overrides_whatever_the_config_ships(self):
        # Asserted against the ambient value, not a literal: this machine's config
        # already ships `retrieval`, so a leg that pinned "all" as the before-state
        # would pass by coincidence and prove nothing about the override.
        ambient = agent._tool_routing_mode()
        wanted = "all" if ambient == "retrieval" else "retrieval"
        run = self.run_mini(label="flipped", routing_mode=wanted, k=3)
        self.assertEqual(wanted, run["routing"]["mode"])
        self.assertEqual(3, run["routing"]["k"])
        # Outside the arm the process is exactly as it was found.
        self.assertEqual(ambient, agent._tool_routing_mode())

    def test_an_arm_whose_mode_did_not_take_effect_raises_instead_of_scoring(self):
        # The accessor answers truthfully but ignores the arm -- what happens if the
        # override is wired to the wrong key. Scoring this run would publish a
        # retrieval number under an `all` label, which is the failure §Phase 11 names.
        ambient = agent._tool_routing_mode()
        wanted = "all" if ambient == "retrieval" else "retrieval"
        with mock.patch.object(agent, "_tool_routing_mode",
                               return_value=ambient):
            with self.assertRaises(RuntimeError) as caught:
                self.run_mini(label="pruned", routing_mode=wanted)
        self.assertIn(wanted, str(caught.exception))
        self.assertIn(ambient, str(caught.exception))
        self.assertFalse(list(self.runs.glob("*.json")),
                         "a failed arm must not leave a score behind")

    def test_an_arm_whose_depth_the_router_refuses_raises_too(self):
        # k=99 is above MAX_EXPOSED_ROWS, so the process resolves a different depth
        # than the arm asked for; the run has to be refused, not quietly relabelled.
        with self.assertRaises(RuntimeError) as caught:
            self.run_mini(label="deep", routing_mode="all", k=99)
        self.assertIn("k=99", str(caught.exception))
        self.assertFalse(list(self.runs.glob("*.json")))

    def test_the_process_is_restored_when_an_arm_bails_out(self):
        load_before = config.load_config
        call_before = agent._call_llm
        with mock.patch.object(evals, "run_builtin_suite",
                               side_effect=RuntimeError("provider died")):
            with self.assertRaises(RuntimeError):
                self.run_mini(label="pruned", routing_mode="retrieval")
        self.assertIs(load_before, config.load_config)
        self.assertIs(call_before, agent._call_llm)

    def test_the_lessons_off_arm_blanks_the_block_at_the_seam(self):
        marker = "always retry the fetch once before reporting"
        block = f"=== LESSONS ===\n- {marker}\n"
        with mock.patch.object(em, "learned_lessons_block",
                               return_value=block):
            spec = evals.arm_spec("lessons-off", lessons=False,
                                  call=lambda p=None, **k: "{}")
            before = em.learned_lessons_block()
            with evals.use_arm(spec):
                during = em.learned_lessons_block()
            after = em.learned_lessons_block()
        self.assertEqual(block, before)
        self.assertEqual("", during)
        self.assertEqual(block, after)

    def test_lessons_reach_the_real_prompt_and_the_arm_removes_them(self):
        # Both directions, or the "removed" half passes when injection is broken.
        # Pinned here because no other suite asserts that the block reaches the
        # assembled prompt. `routing_mode="all"` is not decoration: the shipped
        # retrieval mode pulls in the embedder, which costs 50 seconds of torch.
        marker = "always retry the fetch once before reporting"
        block = f"=== LESSONS ===\n- {marker}\n"
        with mock.patch.object(em, "learned_lessons_block",
                               side_effect=lambda *a, **k: block), \
                mock.patch.object(agent, "_build_plan_prompt", _REAL_BUILDER), \
                mock.patch.object(agent, "_clear_turn_route", _REAL_CLEAR):
            with evals.use_arm(evals.arm_spec("lessons-on", routing_mode="all")):
                agent._clear_turn_route()
                injected = agent._build_plan_prompt("hello", "")
            self.assertIn(marker, injected)
            with evals.use_arm(evals.arm_spec("lessons-off", routing_mode="all",
                                              lessons=False)):
                check = evals._lessons_really_off(agent, block)
        self.assertTrue(check["probed"])
        self.assertFalse(check["leaked"], "the arm left a lesson in the prompt")

    def test_the_probe_reports_a_leak_when_the_block_survives(self):
        marker = "always retry the fetch once before reporting"
        block = f"=== LESSONS ===\n- {marker}\n"
        # Rebuilt from the block's own line, because the probe matches the longest
        # line including its "- " prefix, and a prompt that only echoed the sentence
        # without it would read as clean.
        leaky = f"header\n{block.splitlines()[1]}\nfooter"
        with mock.patch.object(agent, "_build_plan_prompt",
                               side_effect=lambda *a, **k: leaky), \
                mock.patch.object(agent, "_clear_turn_route", lambda: None):
            check = evals._lessons_really_off(agent, block)
        self.assertTrue(check["leaked"])
        self.assertEqual(len(block.splitlines()[1]), check["marker_chars"])
        # A block with no sentence in it cannot be proved absent.
        self.assertFalse(evals._lessons_really_off(agent, "=== LESSONS ===")["probed"])

    def test_a_lessons_arm_that_leaks_is_fatal(self):
        # The seam is exercised by the probe above; this pins that the probe's
        # verdict is acted on. A soft warning would let a leak score anyway.
        with mock.patch.object(evals, "_lessons_really_off",
                               return_value={"probed": True, "leaked": True}):
            with self.assertRaises(RuntimeError):
                self.run_mini(label="lessons-off", lessons=False)

    def test_a_rehearsal_survives_a_non_string_tool_input(self):
        # A paid run once aborted mid-suite because the model returned the argument
        # as a number and the scorer asked whether a substring was in it. This is the
        # free version of that crash: the right cluster, an integer argument.
        run = self.run_mini(stub=numeric_input_stub)
        self.assertEqual(4, len(run["results"]))
        self.assertEqual(0, run["errors"])
        fetch = next(row for row in run["results"] if row["case_id"] == "m_fetch")
        self.assertFalse(fetch["passed"])
        self.assertEqual("hit",
                         next(row for row in run["results"]
                              if row["case_id"] == "m_weather")["outcome"])
        self.assertIsInstance(fetch["raw"], str)
        self.assertIn("42", fetch["raw"])

    def test_the_arm_stamp_carries_what_the_probe_saw(self):
        run = self.run_mini(label="pruned", routing_mode="retrieval", k=2)
        self.assertEqual({"routing_mode": "retrieval", "k": 2, "lessons": None,
                          "stubbed": True},
                         {key: run["applied"][key] for key in
                          ("routing_mode", "k", "lessons", "stubbed")})

    def test_the_recorded_lesson_size_names_the_injection(self):
        with mock.patch.object(em, "learned_lessons_block",
                               return_value="x" * 137):
            run = self.run_mini(label="lessons-on")
        self.assertEqual(137, run["context"]["lesson_chars"])
        self.assertEqual(137, evals.read_index()[0]["lesson_chars"])


class VarianceGuardTests(ScoreboardTestBase):
    """The floor, not the score: a delta inside the noise is never a win."""

    def _run(self, accuracy, **over):
        run = {"run_id": over.pop("run_id", "abc12345"), "suite": "selection_v2",
               "commit": "deadbe1", "force_provider": None, "arm": "a",
               "scored_cases": 56, "pass_rate": accuracy,
               "selection_accuracy": accuracy, "format_miss_rate": 0.0,
               "flip_rate": None, "flipped_cases": []}
        run.update(over)
        return run

    def test_a_one_hundredth_improvement_is_reported_as_noise(self):
        before = self._run(0.8571, run_id="a1")
        after = self._run(0.8671, run_id="a2")
        out = evals.compare_runs(before, after)
        self.assertEqual("noise", out["verdict"])
        self.assertEqual(0.01, out["delta"])
        self.assertGreaterEqual(out["band"], evals.NOISE_BAND)

    def test_a_worse_score_inside_the_band_is_not_called_a_regression(self):
        out = evals.compare_runs(self._run(0.9), self._run(0.87))
        self.assertEqual("noise", out["verdict"])

    def test_a_real_gain_beyond_the_band_is_a_win(self):
        out = evals.compare_runs(self._run(0.8571), self._run(0.9464))
        self.assertEqual("win", out["verdict"])
        self.assertGreater(out["delta"], out["band"])

    def test_runs_from_different_commits_cannot_be_subtracted(self):
        out = evals.compare_runs(self._run(0.86, run_id="a1"),
                                 self._run(0.95, run_id="a2", commit="f00d999"))
        self.assertEqual("incomparable", out["verdict"])
        self.assertIsNone(out["delta"])
        self.assertTrue(any("commit" in reason for reason in out["reasons"]))

    def test_a_moving_denominator_blocks_the_comparison(self):
        out = evals.compare_runs(self._run(0.9286, scored_cases=56),
                                 self._run(1.0, scored_cases=49))
        self.assertEqual("incomparable", out["verdict"])
        self.assertTrue(any("scored cases" in reason for reason in out["reasons"]))

    def test_an_arm_that_measured_its_own_noise_raises_the_floor(self):
        before = self._run(0.80, flip_rate=0.20)
        after = self._run(0.90)
        out = evals.compare_runs(before, after)
        self.assertEqual("noise", out["verdict"])
        self.assertEqual(0.20, out["band"])

    def test_the_band_never_shrinks_below_the_measured_floor(self):
        self.assertGreaterEqual(evals.variance_band(), evals.NOISE_BAND)
        self.assertGreaterEqual(evals.variance_band({"flip_rate": 0.001}),
                                evals.NOISE_BAND)

    def test_a_verdict_quotes_the_denominator_not_just_the_number(self):
        out = evals.compare_runs(self._run(0.8571), self._run(0.9464))
        for side in ("before", "after"):
            for key in ("pass_rate", "scored_cases", "format_miss_rate",
                        "flip_rate", "flipped_cases", "commit", "arm",
                        "worst_selection_accuracy"):
                self.assertIn(key, out[side])

    def test_falls_back_to_pass_rate_when_no_tool_case_was_scored(self):
        before = self._run(None, pass_rate=0.50)
        after = self._run(None, pass_rate=0.70)
        out = evals.compare_runs(before, after)
        self.assertEqual("pass_rate", out["metric"])
        self.assertEqual("win", out["verdict"])


class SameTreeTwiceTests(ScoreboardTestBase):
    """The roadmap's first gate, run for real rather than argued about."""

    def test_the_same_tree_measured_twice_reproduces_the_conclusion(self):
        first = self.run_mini(label="same", stub=perfect_stub)
        second = self.run_mini(label="same", stub=perfect_stub)
        forwards = evals.compare_runs(first, second)
        backwards = evals.compare_runs(second, first)
        self.assertEqual("noise", forwards["verdict"])
        self.assertEqual("noise", backwards["verdict"])
        self.assertEqual(0.0, forwards["delta"])
        self.assertEqual(forwards["band"], backwards["band"])
        self.assertEqual(first["commit"], second["commit"])

    def test_a_stubbed_pair_of_arms_is_comparable_and_free(self):
        on = self.run_mini(label="lessons-on")
        with mock.patch.object(em, "learned_lessons_block", return_value=""):
            off = self.run_mini(label="lessons-off")
        out = evals.compare_runs(off, on)
        self.assertEqual([], evals.comparability(off, on))
        self.assertIn(out["verdict"], ("noise", "win", "loss"))
        self.assertTrue(all(row["stubbed"] for row in evals.read_index()))


class OracleProbeTests(ScoreboardTestBase):
    """The item-86 report shape, generated in the repo instead of by hand."""

    def setUp(self):
        super().setUp()
        self.suite = {"name": "mini", "cases": [
            {"id": "o_one", "request": "a", "expected_tool": "weather"},
            {"id": "o_two", "request": "b", "expected_tool": "web",
             "expected_action": "fetch", "expected_input_contains": "example.com"},
            {"id": "o_three", "request": "c", "expected_tool": "screen",
             "expected_action": "read"},
            {"id": "o_ask", "request": "d", "expected_tool": None},
        ]}
        (self.root / "builtin" / "mini.json").write_text(json.dumps(self.suite),
                                                         encoding="utf-8")

    def test_the_probe_needs_no_provider(self):
        probe = evals.oracle_probe("mini")
        self.assertEqual(2, len(probe["arms"]))
        self.assertEqual(3, probe["summary"]["tool_cases"])
        self.assertEqual(1, probe["summary"]["ask_cases"])

    def test_the_constrained_set_is_derived_from_the_suite(self):
        self.assertEqual(["o_two"],
                         evals.input_constrained_cases(self.suite))
        probe = evals.oracle_probe("mini")
        self.assertEqual(["o_two"], probe["summary"]["input_constrained"])

    def test_a_perfect_answer_is_markable_so_the_ceiling_is_an_artifact(self):
        probe = evals.oracle_probe("mini")
        claim = probe["summary"]["item86_claim"]
        self.assertEqual(1.0, probe["arms"]["complete"]["selection_accuracy"])
        self.assertEqual(3, probe["arms"]["complete"]["hits"])
        self.assertEqual(3, probe["arms"]["complete"]["scored"])
        # The rehearsal that never typed an argument misses exactly one case, and
        # that case is the one the fixture pins an argument on.
        self.assertEqual(["o_two"], sorted(probe["arms"]["weak"]["missing"]))
        self.assertTrue(claim["complete_arm_reaches_1.0"])
        self.assertTrue(claim["weak_arm_misses_are_exactly_the_input_constrained_set"])
        self.assertIn("oracle artifact", claim["verdict"])

    def test_the_probe_flips_its_verdict_when_the_scorer_breaks(self):
        # Without this leg, "the suite is not capped" passes even when
        # `_case_passed` stops checking the tool at all.
        with mock.patch.object(evals, "_case_passed", return_value=False):
            probe = evals.oracle_probe("mini")
        self.assertEqual(0.0, probe["arms"]["complete"]["selection_accuracy"])
        self.assertFalse(probe["summary"]["item86_claim"]["complete_arm_reaches_1.0"])
        self.assertIn("fixture broken", probe["summary"]["item86_claim"]["verdict"])

    def test_a_claim_is_tested_rather_than_agreed_with(self):
        honest = evals.oracle_probe("mini", claim=0.6667)
        self.assertTrue(honest["summary"]["item86_claim"]["weak_arm_reproduces_it"])
        false = evals.oracle_probe("mini", claim=0.9286)
        self.assertFalse(false["summary"]["item86_claim"]["weak_arm_reproduces_it"])
        untested = evals.oracle_probe("mini")
        self.assertIsNone(untested["summary"]["item86_claim"]["weak_arm_reproduces_it"])

    def test_a_recorded_run_rides_along_as_the_live_arm(self):
        run = self.run_mini(stub=lambda prompt=None, **k: call_reply("weather"))
        probe = evals.oracle_probe("mini", run_id=run["run_id"])
        self.assertIn("live", probe["arms"])
        self.assertEqual(run["run_id"], probe["summary"]["live_run"]["run_id"])
        self.assertEqual("mini-arm", probe["summary"]["live_run"]["arm"])


class CommandTests(ScoreboardTestBase):
    """The commands a promotion rule actually runs."""

    def _main(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = evals.main(list(argv))
        return code, out.getvalue()

    def test_history_reads_the_ledger(self):
        run = self.run_mini()
        code, text = self._main("--history", "--suite=mini")
        self.assertEqual(0, code)
        self.assertIn(run["run_id"], text)

    def test_reindex_reports_the_rows_it_recovered(self):
        self.run_mini()
        evals.index_path().unlink()
        code, text = self._main("--reindex")
        self.assertEqual(0, code)
        self.assertEqual(1, json.loads(text)["rows"])

    def test_compare_exits_noise_for_a_delta_inside_the_band(self):
        first = self._synthetic("c1", 0.8571)
        second = self._synthetic("c2", 0.8671)
        code, text = self._main("--compare", first["run_id"], second["run_id"])
        self.assertEqual(1, code)
        self.assertIn("noise", text)

    def test_compare_exits_incomparable_across_commits(self):
        first = self._synthetic("c3", 0.86)
        second = self._synthetic("c4", 0.95, commit="beef001")
        code, _ = self._main("--compare", first["run_id"], second["run_id"])
        self.assertEqual(3, code)

    def test_an_unknown_arm_value_is_reported_not_raised(self):
        code, text = self._main("--arm=typo", "--routing-mode=retreival")
        self.assertEqual(3, code)
        self.assertIn("ERROR", text)

    def test_the_oracle_command_writes_the_report_shape(self):
        target = self.root / "oracle.json"
        code, _ = self._main("--oracle", "--suite=mini", f"--out={target}")
        self.assertEqual(0, code)
        report = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual({"summary", "arms"}, set(report))
        self.assertTrue(report["summary"]["item86_claim"]["complete_arm_reaches_1.0"])

    def test_a_rehearsal_command_costs_nothing(self):
        code, text = self._main("--arm=rehearse", "--suite=mini", "--rehearse")
        self.assertEqual(0, code)
        printed = json.loads(text)
        self.assertTrue(printed["applied"]["stubbed"])
        row = evals.find_runs(arm="rehearse")[0]
        self.assertTrue(row["stubbed"])

    def _synthetic(self, run_id, accuracy, commit="deadbe1"):
        run = {"run_id": run_id, "timestamp": "2026-12-14T03:00:00",
               "suite": "selection_v2", "arm": run_id, "commit": commit,
               "force_provider": None, "repeats": 1, "scored_cases": 56,
               "pass_rate": accuracy, "selection_accuracy": accuracy,
               "format_miss_rate": 0.0, "flip_rate": None, "results": [],
               "errors": 0, "note": "synthetic"}
        return evals._write_run(run)


if __name__ == "__main__":
    unittest.main()
