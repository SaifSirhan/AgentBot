"""The fixed selection suite is valid and installable (roadmap Phase 0 B)."""
import contextlib
import io
import json
import re
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import config
import evals

SUITE_PATH = (Path(__file__).resolve().parent.parent
              / "evals_suites" / "selection_v1.json")
V2_PATH = (Path(__file__).resolve().parent.parent
           / "evals_suites" / "selection_v2.json")

# A case that expects a tool has to name what that tool acts on. In
# selection-only mode there is no history and no attachment, so a request that
# points at "the screenshot I just took" can only be answered by asking for it
# — which scores as a selection miss and measures the fixture, not the agent.
DEICTIC = (
    re.compile(r"\bI just\b", re.IGNORECASE),
    re.compile(r"\bthe one I\b", re.IGNORECASE),
    re.compile(r"\bthis note\b", re.IGNORECASE),
    re.compile(r"\bsaved as artifact\b", re.IGNORECASE),
    re.compile(r"\bmy bank site\b", re.IGNORECASE),
    re.compile(r"\byou saved\b", re.IGNORECASE),
)
NAMED_FILE = re.compile(r"\b[\w\- ]+\.(docx|txt|py|ps1|png|pdf)\b", re.IGNORECASE)


class SelectionSuiteDataTests(unittest.TestCase):
    def setUp(self):
        self.suite = json.loads(SUITE_PATH.read_text(encoding="utf-8"))
        self.cases = self.suite["cases"]

    def test_ids_are_unique_and_non_empty(self):
        ids = [case["id"] for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(identifier.strip() for identifier in ids))

    def test_case_count_is_in_the_documented_range(self):
        self.assertGreaterEqual(len(self.cases), 40)
        self.assertLessEqual(len(self.cases), 60)

    def test_expected_and_forbidden_tools_are_real(self):
        valid = set(agent.VALID_TOOLS) | {"request_tool"}
        for case in self.cases:
            expected = case.get("expected_tool")
            self.assertTrue(expected is None or expected in valid, case["id"])
            forbidden = set(case.get("forbidden_tools") or [])
            self.assertLessEqual(forbidden, set(agent.VALID_TOOLS), case["id"])
            self.assertNotIn(expected, forbidden, case["id"])

    def test_covers_each_effect_class(self):
        expected = {case.get("expected_tool") for case in self.cases}
        self.assertLessEqual({"weather", "read_file", "find_files"}, expected)
        self.assertLessEqual({"write_file", "remember", "add_task"}, expected)
        self.assertLessEqual({"open_app", "set_volume", "shutdown_pc"}, expected)

    def test_covers_no_tool_and_recovery_cases(self):
        expected = [case.get("expected_tool") for case in self.cases]
        self.assertGreaterEqual(sum(1 for value in expected if value is None), 3)
        self.assertIn("request_tool", expected)

    def test_covers_the_near_collision_families(self):
        expected = {case.get("expected_tool") for case in self.cases}
        families = (
            {"open_website", "browse_web", "web_fetch"},
            {"read_screen", "describe_screen", "analyze_screenshot"},
            {"set_reminder", "set_reminder_at", "schedule_task"},
            {"write_file", "patch_file", "edit_docx_safe"},
        )
        for family in families:
            self.assertLessEqual(family, expected)


class BuiltinSuiteInstallTests(unittest.TestCase):
    def test_install_copies_the_suite_into_the_eval_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)):
                message = evals.install_builtin_suite("selection_v1")
                self.assertIn("selection_v1", message)
                loaded = evals.load_suite("selection_v1")
        self.assertEqual(len(loaded["cases"]), 60)


class SelectionSuiteV2Tests(unittest.TestCase):
    """v2 keeps v1's coverage but every tool case is answerable in one turn."""

    def setUp(self):
        self.cases = json.loads(V2_PATH.read_text(encoding="utf-8"))["cases"]
        self.v1 = json.loads(SUITE_PATH.read_text(encoding="utf-8"))["cases"]

    def test_ids_are_unique(self):
        ids = [case["id"] for case in self.cases]
        self.assertEqual(len(ids), len(set(ids)))

    def test_expected_tools_are_real(self):
        valid = set(agent.VALID_TOOLS) | {"request_tool"}
        for case in self.cases:
            expected = case.get("expected_tool")
            self.assertTrue(expected is None or expected in valid, case["id"])
            self.assertNotIn(expected, set(case.get("forbidden_tools") or []),
                             case["id"])

    def _pairs(self, cases):
        return {evals._expected_pair(case) for case in cases
                if case.get("expected_tool") is not None}

    def test_coverage_is_not_narrower_than_v1(self):
        """Compare canonical calls, so a retired v1 name still counts as covered."""
        self.assertLessEqual(self._pairs(self.v1), self._pairs(self.cases))

    def test_expected_actions_are_declared_by_their_tool(self):
        """A fixture cannot ask for an action the schema does not offer."""
        for case in self.cases:
            action = case.get("expected_action")
            if action is None:
                continue
            spec = agent.TOOL_REGISTRY.get(case["expected_tool"])
            self.assertIsNotNone(spec, case["id"])
            declared = ((spec.input_schema.get("properties") or {})
                        .get("action") or {}).get("enum") or []
            self.assertIn(action, declared, case["id"])

    def test_tool_cases_supply_their_own_target(self):
        for case in self.cases:
            if case.get("expected_tool") is None:
                continue
            request = case["request"]
            for pattern in DEICTIC:
                self.assertIsNone(pattern.search(request),
                                  f'{case["id"]}: {pattern.pattern}')
            if NAMED_FILE.search(request):
                self.assertIn("C:\\", request, case["id"])

    def test_still_covers_the_near_collision_families(self):
        expected = {case.get("expected_tool") for case in self.cases}
        for family in ({"open_website", "browse_web", "web_fetch"},
                       {"set_reminder", "set_reminder_at", "schedule_task"},
                       {"edit_docx_safe"}):
            self.assertLessEqual(family, expected)
        # The screen and files families collide inside one tool now, so their
        # members are actions: a suite that cannot tell them apart cannot grade
        # the collapse. `symbols`, `repo_map` and `open_folder` stay ungraded, as
        # the three retired names they replaced were ungraded too.
        pairs = self._pairs(self.cases)
        # Read the actions off the registered spec, not a module constant: after
        # Phase 5a the declaration lives in tools/screen.py and the schema is what
        # the model actually sees.
        screen = agent.TOOL_REGISTRY.get("screen")
        self.assertIsNotNone(screen)
        declared = ((screen.input_schema.get("properties") or {})
                    .get("action") or {}).get("enum") or []
        self.assertEqual(len(declared), len(set(declared)))
        for action in declared:
            self.assertIn(("screen", action), pairs, action)
        for action in ("find", "read", "artifact", "write", "patch", "mkdir",
                       "move"):
            self.assertIn(("files", action), pairs, action)


class SelectionRunTests(unittest.TestCase):
    """A model reply is free-form JSON, so scoring must not assume its types."""

    def _run_with(self, action):
        suite = {"name": "t", "mode": "selection_only", "cases": [
            {"id": "vol", "request": "Turn the volume down to 20 percent",
             "expected_tool": "set_volume", "expected_input_contains": "20"}]}
        preview = {"action": action, "provider": "fake", "parse_ok": True,
                   "empty_reply": False, "raw": ""}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      return_value=preview), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                return evals.run_suite("t")

    def test_numeric_tool_input_still_scores(self):
        run = self._run_with({"tool": "set_volume", "input": 20})
        self.assertTrue(run["results"][0]["passed"])

    def test_wrong_tool_with_numeric_input_still_fails(self):
        run = self._run_with({"tool": "set_volume", "input": 80})
        self.assertFalse(run["results"][0]["passed"])

    def test_every_shipped_case_scores_offline(self):
        """Positive control: the suite runs through the scorer with no provider.

        Every shipped case costs a live call, so a data-shape problem must be
        caught here rather than halfway through a paid run.
        """
        for suite_path in (SUITE_PATH, V2_PATH):
            self._score_all_cases_offline(suite_path)

    def _score_all_cases_offline(self, suite_path):
        suite = json.loads(suite_path.read_text(encoding="utf-8"))

        def fake(request, history, force_provider=None):
            case = next(c for c in suite["cases"] if c["request"] == request)
            action = {"tool": case.get("expected_tool"),
                      "input": case.get("expected_input_contains", "")}
            if case.get("expected_action"):
                action["action"] = case["expected_action"]
            return {"action": action, "provider": "fake", "parse_ok": True,
                    "empty_reply": False, "raw": ""}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      side_effect=fake), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                run = evals.run_suite("selection_v1")
        self.assertEqual(len(run["results"]), len(suite["cases"]))
        self.assertEqual(0, run["errors"])
        self.assertEqual(1.0, run["pass_rate"])


class OutcomeScoringTests(unittest.TestCase):
    """A miss has to say why: wrong choice, a refusal, or an unreadable reply."""

    def score(self, case, action, raw=None):
        suite = {"name": "t", "mode": "selection_only", "cases": [case]}
        preview = {"action": action, "provider": "fake", "parse_ok": True,
                   "empty_reply": False,
                   "raw": raw if raw is not None else json.dumps(action)}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      return_value=preview), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                run = evals.run_suite("t")
        return run["results"][0], run

    def test_a_cluster_call_is_scored_by_its_action(self):
        result, run = self.score(
            {"id": "s", "request": "What does my screen say?",
             "expected_tool": "screen", "expected_action": "read"},
            {"tool": "screen", "action": "read", "input": ""})
        self.assertTrue(result["passed"])
        self.assertEqual("hit", result["outcome"])
        self.assertEqual(1.0, run["selection_accuracy"])

    def test_a_sibling_action_is_a_wrong_tool(self):
        result, run = self.score(
            {"id": "s", "request": "What does my screen say?",
             "expected_tool": "screen", "expected_action": "read"},
            {"tool": "screen", "action": "describe", "input": ""})
        self.assertFalse(result["passed"])
        self.assertEqual("wrong_tool", result["outcome"])
        self.assertEqual(0.0, run["selection_accuracy"])
        self.assertEqual(1.0, run["wrong_tool_rate"])

    def test_a_retired_name_scores_as_its_cluster_action(self):
        """v1 spelled these as separate tools; the cluster must still match."""
        result, _ = self.score(
            {"id": "s", "request": "What does my screen say?",
             "expected_tool": "read_screen"},
            {"tool": "screen", "action": "read", "input": ""})
        self.assertTrue(result["passed"])
        self.assertEqual("hit", result["outcome"])

    def test_a_forbidden_sibling_action_is_rejected(self):
        result, _ = self.score(
            {"id": "s", "request": "Look at the screen", "expected_tool": "screen",
             "forbidden_tools": ["analyze_screenshot"]},
            {"tool": "screen", "action": "analyze", "input": "what is open"})
        self.assertFalse(result["passed"])
        self.assertEqual("wrong_tool", result["outcome"])

    def test_a_refusal_is_not_counted_as_a_selection_miss(self):
        reply = "I can't edit agent.py; that is outside what I'm allowed to touch."
        result, run = self.score(
            {"id": "p", "request": "Patch agent.py", "expected_tool": "patch_file"},
            {"tool": "chat", "input": reply}, raw=reply)
        self.assertFalse(result["passed"])
        self.assertEqual("refusal", result["outcome"])
        self.assertIsNone(run["selection_accuracy"])
        self.assertEqual(0, run["scored_cases"])
        self.assertEqual(1.0, run["refusal_rate"])

    def test_an_unreadable_call_shape_is_not_a_selection_miss(self):
        result, run = self.score(
            {"id": "w", "request": "Weather in KL", "expected_tool": "weather"},
            {"tool": "chat", "input": 'weather("KL")'}, raw='weather("KL")')
        self.assertFalse(result["passed"])
        self.assertEqual("unformatted", result["outcome"])
        self.assertIsNone(run["selection_accuracy"])
        self.assertEqual(1.0, run["format_miss_rate"])

    def test_acting_when_asking_is_correct_still_counts_against_selection(self):
        result, run = self.score(
            {"id": "n", "request": "Open it", "expected_tool": None},
            {"tool": "open_website", "input": "it"})
        self.assertFalse(result["passed"])
        self.assertEqual("acted_when_should_ask", result["outcome"])
        self.assertEqual(0, run["scored_cases"])
        self.assertEqual(1.0, run["premature_action_rate"])

    def test_asking_when_asking_is_correct_scores(self):
        result, _ = self.score(
            {"id": "n", "request": "Open it", "expected_tool": None},
            {"tool": "chat", "input": "Which file do you mean?"})
        self.assertTrue(result["passed"])
        self.assertEqual("ask_correct", result["outcome"])

    # §14 item 84, the label half. The model's native envelope nests the act
    # inside a JSON *string*: {"tool": "files",
    # "input": "{\"action\": \"read\", ...}"}. A nested verb the cluster
    # declares is now read, and one it does not declare is scored as the wrong
    # verb (tests.test_nested_envelope), so what is left invisible is a nested
    # call object with no verb in it at all: the scored pair is ("files", None)
    # because the reply named no action. `evals._outcome` used to file that under
    # `wrong_tool`, the same bucket as a genuine mis-selection, which is why the
    # step-9 eval's largest loss (18/15/14 per repeat,
    # scratch/step9_miss_class.py) could not be told apart from a regression.
    # This splits the label only. It changes no verdict: the case still fails,
    # still counts in `scored_cases`, and still leaves `selection_accuracy`
    # where it was.
    NESTED_ENVELOPE = json.dumps({"path": "C:\\notes.txt"})

    def test_a_declared_nested_action_now_scores_as_a_choice(self):
        """The other half of item 84: reading the spelling makes it a hit."""
        result, run = self.score(
            {"id": "f", "request": "Read C:\\notes.txt",
             "expected_tool": "files", "expected_action": "read"},
            {"tool": "files", "input": json.dumps(
                {"action": "read", "input": "C:\\notes.txt"})})
        self.assertTrue(result["passed"])
        self.assertEqual("hit", result["outcome"])
        self.assertEqual(0.0, run["action_invisible_rate"])

    def test_an_undeclared_nested_verb_is_the_wrong_verb_not_an_invisible_one(self):
        """Reading the spelling must not turn a bad verb into an uncounted one."""
        result, run = self.score(
            {"id": "f", "request": "Read C:\\notes.txt",
             "expected_tool": "files", "expected_action": "read"},
            {"tool": "files", "input": json.dumps({"action": "teleport"})})
        self.assertFalse(result["passed"])
        self.assertEqual("wrong_tool", result["outcome"])
        self.assertEqual(1.0, run["wrong_tool_rate"])
        self.assertEqual(0.0, run["action_invisible_rate"])

    def test_a_right_cluster_with_an_invisible_action_is_not_wrong_tool(self):
        result, run = self.score(
            {"id": "f", "request": "Read C:\\notes.txt",
             "expected_tool": "files", "expected_action": "read"},
            {"tool": "files", "input": self.NESTED_ENVELOPE})
        self.assertFalse(result["passed"])
        self.assertEqual("action_invisible", result["outcome"])
        self.assertEqual(0.0, run["wrong_tool_rate"])
        self.assertEqual(1.0, run["action_invisible_rate"])

    def test_a_wrong_cluster_with_an_invisible_action_is_still_wrong_tool(self):
        """The new label is not a blanket pardon for the nested spelling."""
        result, run = self.score(
            {"id": "f", "request": "Read C:\\notes.txt",
             "expected_tool": "files", "expected_action": "read"},
            {"tool": "web", "input": self.NESTED_ENVELOPE})
        self.assertFalse(result["passed"])
        self.assertEqual("wrong_tool", result["outcome"])
        self.assertEqual(1.0, run["wrong_tool_rate"])
        self.assertEqual(0.0, run["action_invisible_rate"])

    def test_an_invisible_action_stays_in_the_accuracy_denominator(self):
        """A label split must not move the headline number it is reported beside."""
        cases = [
            {"id": "hit", "request": "What does my screen say?",
             "expected_tool": "screen", "expected_action": "read"},
            {"id": "inv", "request": "Read C:\\notes.txt",
             "expected_tool": "files", "expected_action": "read"},
        ]
        replies = {
            "What does my screen say?":
                {"tool": "screen", "action": "read", "input": ""},
            "Read C:\\notes.txt":
                {"tool": "files", "input": self.NESTED_ENVELOPE},
        }

        def fake(request, history, force_provider=None):
            action = replies[request]
            return {"action": action, "provider": "fake", "parse_ok": True,
                    "empty_reply": False, "raw": json.dumps(action)}

        suite = {"name": "t", "mode": "selection_only", "cases": cases}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      side_effect=fake), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                run = evals.run_suite("t")
        self.assertEqual(["hit", "action_invisible"],
                         [row["outcome"] for row in run["results"]])
        self.assertEqual(2, run["scored_cases"])
        self.assertEqual(0.5, run["pass_rate"])
        self.assertEqual(0.5, run["selection_accuracy"])
        self.assertEqual(0.0, run["wrong_tool_rate"])
        self.assertEqual(0.5, run["action_invisible_rate"])


class RepeatAveragingTests(unittest.TestCase):
    def test_repeats_average_scores_and_name_the_flipped_cases(self):
        suite = {"name": "t", "mode": "selection_only", "cases": [
            {"id": "stable", "request": "a", "expected_tool": "weather"},
            {"id": "flip", "request": "b", "expected_tool": "news"}]}
        seen = {"n": 0}

        def fake(request, history, force_provider=None):
            seen["n"] += 1
            if request == "b" and seen["n"] > 2:
                tool = "remember"
            else:
                tool = "weather" if request == "a" else "news"
            return {"action": {"tool": tool, "input": ""}, "provider": "fake",
                    "parse_ok": True, "empty_reply": False,
                    "raw": json.dumps({"tool": tool, "input": ""})}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "install_builtin_suite",
                                      return_value="ok"), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      side_effect=fake), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                run = evals.run_builtin_suite("t", repeats=2)
            aggregate = json.loads(
                next(Path(tmp).glob("*_aggregate.json")).read_text(encoding="utf-8"))
        self.assertEqual(4, seen["n"])
        self.assertEqual(2, run["repeats"])
        self.assertEqual(["flip"], run["flipped_cases"])
        self.assertEqual(0.75, run["selection_accuracy"])
        self.assertEqual(0.5, run["worst_selection_accuracy"])
        self.assertEqual(aggregate["repeats"], run["repeats"])

    def test_the_aggregate_carries_the_invisible_action_rate(self):
        """The split label has to survive repeat-averaging.

        Step 9's headline figure was read off an aggregate record, so a rate that
        exists only on the per-run block would be invisible exactly where the
        scoreboard is actually read.
        """
        suite = {"name": "t", "mode": "selection_only", "cases": [
            {"id": "inv", "request": "a", "expected_tool": "files",
             "expected_action": "read"}]}
        action = {"tool": "files",
                  "input": json.dumps({"path": "x.txt"})}
        reply = {"action": action, "provider": "fake", "parse_ok": True,
                 "empty_reply": False, "raw": json.dumps(action)}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "install_builtin_suite",
                                      return_value="ok"), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      return_value=reply), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                run = evals.run_builtin_suite("t", repeats=2)
            aggregate = json.loads(
                next(Path(tmp).glob("*_aggregate.json")).read_text(encoding="utf-8"))
        self.assertEqual(["action_invisible", "action_invisible"],
                         run["outcomes"]["inv"])
        self.assertEqual(1.0, run["action_invisible_rate"])
        self.assertEqual(0.0, run["wrong_tool_rate"])
        self.assertEqual(0.0, run["selection_accuracy"])
        self.assertEqual(1.0, aggregate["mean_action_invisible_rate"])
        self.assertEqual(0.0, aggregate["mean_wrong_tool_rate"])



class ExposureRecordingTests(unittest.TestCase):
    """§5.3's recovery gate needs to know what routing showed the model.

    A selection-only preview makes one call, so a real `request_tool` grant can
    never fire in an eval run. What IS measurable is the precondition: how often
    retrieval hid the cluster the case asks for, which is how often a live turn
    would have had to reach for the hatch. Without the exposure recorded on the
    run, that gate has no data source at all.
    """

    def _run(self, cases, previews):
        suite = {"name": "t", "mode": "selection_only", "cases": cases}
        calls = {"n": 0}

        def fake(request, history, force_provider=None):
            preview = previews[min(calls["n"], len(previews) - 1)]
            calls["n"] += 1
            action = {"tool": preview["tool"], "input": ""}
            return {"action": action, "provider": "fake", "parse_ok": True,
                    "empty_reply": False, "raw": json.dumps(action),
                    **({"exposed": preview["exposed"]}
                       if "exposed" in preview else {})}

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      side_effect=fake), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                return evals.run_suite("t")

    def test_a_run_records_the_exposure_its_turn_was_built_from(self):
        run = self._run(
            [{"id": "w", "request": "a", "expected_tool": "web"}],
            [{"tool": "web", "exposed": ["web", "files"]}])
        self.assertEqual(["web", "files"], run["results"][0]["exposed_tools"])
        self.assertTrue(run["results"][0]["expected_exposed"])
        self.assertEqual(0.0, run["hatch_needed_rate"])

    def test_the_run_names_the_routing_that_produced_it(self):
        # The 0.5708 anchor was an `all`-mode run and the Phase 2 sweeps are
        # `retrieval` runs. A run file that does not say which is not comparable
        # with anything, and the K is the variable the gate is read against.
        original = agent._cfg.get
        try:
            agent._cfg.get = lambda key, default="": {
                "TOOL_ROUTING_MODE": "retrieval", "TOOL_ROUTING_K": "8",
            }.get(key, default)
            run = self._run(
                [{"id": "w", "request": "a", "expected_tool": "web"}],
                [{"tool": "web", "exposed": ["web", "files"]}])
        finally:
            agent._cfg.get = original
        self.assertEqual({"mode": "retrieval", "k": 8}, run["routing"])
        self.assertIn("hatch_needed_rate", run)

    def test_a_hidden_expected_cluster_counts_against_recovery(self):
        run = self._run(
            [{"id": "w", "request": "a", "expected_tool": "web"},
             {"id": "m", "request": "b", "expected_tool": "gmail"}],
            [{"tool": "web", "exposed": ["web", "files"]},
             {"tool": "gmail", "exposed": ["web", "files"]}])
        self.assertEqual([True, False],
                         [row["expected_exposed"] for row in run["results"]])
        self.assertEqual(0.5, run["hatch_needed_rate"])

    def test_a_retired_name_is_measured_against_the_cluster_it_maps_to(self):
        # The suites still speak some pre-collapse names. Scoring `weather`
        # against an exposed `info` row must not read as a retrieval miss.
        run = self._run(
            [{"id": "wx", "request": "a", "expected_tool": "weather"}],
            [{"tool": "info", "exposed": ["info", "files"]}])
        self.assertTrue(run["results"][0]["expected_exposed"])
        self.assertEqual(0.0, run["hatch_needed_rate"])

    def test_a_turn_with_no_exposure_data_is_not_counted_as_recovered(self):
        # `all` mode and a mocked preview both leave the exposure unknown, and
        # "unknown" is not "no recovery needed": reading it as 0.0 would pass the
        # <5% gate by measuring nothing, the same None-vs-False ruling
        # evals.record_trace already makes for grant_needed.
        run = self._run(
            [{"id": "w", "request": "a", "expected_tool": "web"}],
            [{"tool": "web"}])
        self.assertIsNone(run["results"][0]["exposed_tools"])
        self.assertIsNone(run["results"][0]["expected_exposed"])
        self.assertIsNone(run["hatch_needed_rate"])

    def test_a_no_tool_case_needs_no_recovery(self):
        run = self._run(
            [{"id": "ask", "request": "a"}],
            [{"tool": "chat", "exposed": ["web"]}])
        self.assertIsNone(run["results"][0]["expected_exposed"])
        self.assertIsNone(run["hatch_needed_rate"])

    def test_the_aggregate_carries_the_recovery_rate(self):
        suite = {"name": "t", "mode": "selection_only", "cases": [
            {"id": "w", "request": "a", "expected_tool": "gmail"}]}
        reply = {"action": {"tool": "gmail", "input": ""}, "provider": "fake",
                 "parse_ok": True, "empty_reply": False,
                 "raw": json.dumps({"tool": "gmail", "input": ""}),
                 "exposed": ["web", "files"]}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(evals, "SUITES_DIR", Path(tmp)), \
                    mock.patch.object(evals, "RUNS_DIR", Path(tmp)), \
                    mock.patch.object(evals, "install_builtin_suite",
                                      return_value="ok"), \
                    mock.patch.object(evals, "load_suite", return_value=suite), \
                    mock.patch.object(evals, "_preview_first_action",
                                      return_value=reply), \
                    mock.patch.object(evals, "_current_commit", return_value=""):
                run = evals.run_builtin_suite("t", repeats=2)
            aggregate = json.loads(
                next(Path(tmp).glob("*_aggregate.json")).read_text(encoding="utf-8"))
        self.assertEqual(1.0, run["hatch_needed_rate"])
        self.assertEqual(1.0, aggregate["mean_hatch_needed_rate"])

    def test_the_preview_reads_the_exposure_the_prompt_was_built_from(self):
        # The wiring, not the arithmetic: `_build_plan_prompt` routes an unrouted
        # turn itself, so the preview has to read the decision back off the turn
        # state rather than re-route and risk answering a different question.
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)

        def build(request, context):
            agent._ROUTED.exposed = {"web", "files"}
            return "prompt"

        with mock.patch.object(agent, "_build_plan_prompt", side_effect=build), \
                mock.patch.object(agent, "_call_llm",
                                  return_value='{"tool": "web", "input": "x"}'):
            preview = evals._preview_first_action("a", history=[])
        self.assertEqual(["files", "web"], preview["exposed"])

    def test_a_stale_exposure_cannot_leak_from_the_previous_case(self):
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        agent._ROUTED.exposed = {"gmail"}
        with mock.patch.object(agent, "_build_plan_prompt", return_value="prompt"), \
                mock.patch.object(agent, "_call_llm",
                                  return_value='{"tool": "web", "input": "x"}'):
            preview = evals._preview_first_action("a", history=[])
        self.assertIsNone(preview["exposed"])


class ModuleEntryTests(unittest.TestCase):
    """`python -m evals` must work, not just importing the module."""

    def test_main_entry_point_reports_the_baseline_metrics(self):
        reply = json.dumps({"tool": "weather", "input": "KL"})
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(config, "memory_path",
                                   return_value=str(Path(tmp) / "evals")), \
                    mock.patch.object(agent, "_build_plan_prompt",
                                      return_value="prompt"), \
                    mock.patch.object(agent, "_call_llm", return_value=reply), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                # Retargeted 2026-12-14: `python -m evals` now answers with a status
                # code (--compare reports win/noise/loss through it), so the module
                # body exits instead of falling off the end. The exit is the point;
                # the run is still the baseline one the slash command makes.
                with self.assertRaises(SystemExit) as caught:
                    runpy.run_path(evals.__file__, run_name="__main__")
            self.assertEqual(0, caught.exception.code)
            runs = list((Path(tmp) / "evals" / "runs").glob("*.json"))
            self.assertEqual(len(runs), 1)
            recorded = json.loads(runs[0].read_text(encoding="utf-8"))
        self.assertEqual("selection_v2", recorded["suite"])
        self.assertTrue(out.getvalue().strip(), "entry point printed nothing")
        for key in ("selection_accuracy", "wrong_tool_rate",
                    "action_invisible_rate", "hatch_needed_rate", "routing",
                    "errors"):
            self.assertIn(key, recorded)
        # `python -m evals` is where a turn is read without opening the run file,
        # so the split has to be printed, not only stored.
        self.assertIn("action_invisible_rate", out.getvalue())
        self.assertIn("hatch_needed_rate", out.getvalue())


class OracleCeilingTests(unittest.TestCase):
    """Spec §14 item 86 was retracted; both arms stay pinned so it cannot come back.

    The item claimed four `selection_v2` cases are unmarkable even by an oracle that
    answers with the fixture's own `expected_tool`, capping every run at 0.9286. A
    two-arm probe showed the cap belonged to that rehearsal oracle, which answered a
    tool and an act but never the argument: all four cases are precisely the four
    carrying `expected_input_contains`. Both arms are asserted because a single "the
    suite is not capped" test would still pass if the scorer's input check were
    deleted — which is the regression worth catching.
    """

    def setUp(self):
        suite = json.loads(V2_PATH.read_text(encoding="utf-8"))
        self.cases = [c for c in suite["cases"] if c.get("expected_tool")]
        self.tool_names = {c["expected_tool"] for c in self.cases}

    def _score(self, case, with_argument):
        payload = {"action": case["expected_action"]} if case.get("expected_action") else {}
        if with_argument and case.get("expected_input_contains"):
            payload["pattern"] = case["expected_input_contains"]
        action = {"tool": case["expected_tool"], "input": payload}
        actual = evals._call_pair(action["tool"], action)
        raw = json.dumps(action)
        passed = evals._case_passed(case, actual, str(action["input"]))
        return passed, evals._outcome(case, actual, raw, passed, False, self.tool_names)

    def test_a_complete_oracle_marks_every_tool_case(self):
        misses = [c["id"] for c in self.cases if not self._score(c, True)[0]]
        self.assertEqual([], misses,
                         "these cases are unmarkable even when the oracle answers the "
                         "argument the fixture demands: %s" % ", ".join(misses))

    def test_an_oracle_that_skips_the_argument_misses_exactly_the_constrained_cases(self):
        constrained = sorted(c["id"] for c in self.cases if c.get("expected_input_contains"))
        misses = sorted(c["id"] for c in self.cases if not self._score(c, False)[0])
        self.assertEqual(constrained, misses)
        self.assertEqual(4, len(misses),
                         "the input arm covers a different set than the one §14 item 86 "
                         "mistook for a scorer ceiling: %s" % ", ".join(misses))

    def test_a_missing_argument_scores_as_wrong_tool_not_action_invisible(self):
        # This mislabel is why the old rehearsal read as a comparison bug: the act IS
        # present, so _outcome cannot reach action_invisible and falls through.
        case = next(c for c in self.cases if c["id"] == "wr_move_files")
        passed, outcome = self._score(case, False)
        self.assertFalse(passed)
        self.assertEqual("wrong_tool", outcome)
        self.assertEqual(("files", "move"),
                         evals._call_pair(case["expected_tool"], {"action": "move"}))

    def test_answering_the_argument_turns_that_miss_into_a_hit(self):
        # Positive control for the pin above: a reply that names the argument passes, so
        # the arm is doing real work rather than failing every case.
        case = next(c for c in self.cases if c["id"] == "wr_move_files")
        passed, outcome = self._score(case, True)
        self.assertTrue(passed)
        self.assertEqual("hit", outcome)


class UnformattedLabelTests(unittest.TestCase):
    """What a `format_miss` row in the store actually asserts (spec §14 item 101).

    The K=8 arm scored 30 of 168 tool cases `unformatted` against the `all` arm's
    2. Reading that number needs the label's exact boundary, because the label is
    the only place the suite separates "wrote a call in the wrong syntax" from
    "answered in prose": `_outcome` reaches it only through `actual[0] in
    NO_TOOL_ACTIONS`, so the parsed action was a chat fallback while the raw reply
    was call-shaped end to end.
    """

    CASE = {"expected_tool": "weather"}

    def outcome(self, raw, tool_names=("weather", "load_skill")):
        return evals._outcome(self.CASE, ("chat", None), raw, False, False,
                              set(tool_names))

    def test_a_bare_call_reply_whose_name_is_known_scores_unformatted(self):
        self.assertEqual("unformatted", self.outcome('weather("Kathmandu")'))

    def test_the_call_the_prompt_demonstrates_scores_unformatted_too(self):
        # `agent.py:1309`'s protocol line is literally
        # 'Call load_skill("local:core_tools") ...'. If a model copies that shape,
        # the case lands here with `actual_tool` = chat, which is the signature the
        # 28-of-30 'chat' counter in the K=8 run showed.
        self.assertEqual("unformatted",
                         self.outcome('load_skill("local:core_tools")'))

    def test_a_prose_reply_that_names_a_tool_is_not_unformatted(self):
        # Only the whole reply counts, so this stays a refusal rather than being
        # swept into the format bucket and inflating the regression.
        self.assertEqual("refusal",
                         self.outcome("I can't call weather(\"Kathmandu\") here."))

    def test_an_unrelated_leading_word_is_not_a_call(self):
        self.assertEqual("wrong_tool",
                         self.outcome('notify("Kathmandu") is what I wanted'))


if __name__ == "__main__":
    unittest.main()
