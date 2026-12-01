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

    def test_coverage_is_not_narrower_than_v1(self):
        v2 = {case.get("expected_tool") for case in self.cases}
        self.assertLessEqual({case.get("expected_tool") for case in self.v1}, v2)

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
                       {"read_screen", "describe_screen", "analyze_screenshot"},
                       {"set_reminder", "set_reminder_at", "schedule_task"},
                       {"write_file", "patch_file", "edit_docx_safe"}):
            self.assertLessEqual(family, expected)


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
            return {"action": {"tool": case.get("expected_tool"),
                               "input": case.get("expected_input_contains", "")},
                    "provider": "fake", "parse_ok": True, "empty_reply": False,
                    "raw": ""}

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
                runpy.run_path(evals.__file__, run_name="__main__")
            runs = list((Path(tmp) / "evals" / "runs").glob("*.json"))
            self.assertEqual(len(runs), 1)
            recorded = json.loads(runs[0].read_text(encoding="utf-8"))
        self.assertEqual("selection_v2", recorded["suite"])
        self.assertTrue(out.getvalue().strip(), "entry point printed nothing")
        for key in ("selection_accuracy", "wrong_tool_rate", "errors"):
            self.assertIn(key, recorded)


if __name__ == "__main__":
    unittest.main()
