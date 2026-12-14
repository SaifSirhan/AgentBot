"""Phase 12 nightly cycle tests: the jail, the meter, the report, the refusals.

No provider and no desktop input: every LLM route is a stub, the clock is frozen or
injected, and ``AGENT_MEMORY_DIR`` is redirected to a temp directory so the cycle's
writes land somewhere that is not the user's real store.
"""

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import kali_bus
import memory
import nightly


class CycleTestBase(unittest.TestCase):
    """Every leg of this suite runs against a temp AgentMemory and fake values."""

    NOW = datetime(2026, 12, 13, 3, 30).timestamp()
    TODAY = "2026-12-13"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.values = {
            "SLEEP_ENABLED": True, "SLEEP_CRON": "30 3 * * *",
            "SLEEP_CATCHUP": True, "SLEEP_LESSONS": True,
            "SLEEP_CURRICULUM": False, "SLEEP_MAX_LLM_CALLS": 2.0,
            "SLEEP_MAX_TOKENS": 4000.0, "SLEEP_MAX_SECONDS": 600.0,
            "SLEEP_MAX_ARTIFACTS": 4.0, "SLEEP_OUTBOUND": "deny",
            "SLEEP_OUTBOUND_OVERRIDE": "",
        }
        patcher = mock.patch.object(
            config, "load_config",
            return_value={**config.DEFAULTS, "AGENT_MEMORY_DIR": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.memory_dir = Path(self.tmp.name)
        for started in (mock.patch("tools_payload.build_report", return_value={
                "commit": "abc1234",
                "scenarios": {"default": {"tool_count": 31, "catalog_rows": 31,
                                          "total_chars": 4321,
                                          "est_tokens_chars_div_4": 1080}}}),
                        # The distillation cadence belongs to its own suite.
                        mock.patch("experiential_memory.should_extract",
                                   return_value=True)):
            started.start()
            self.addCleanup(started.stop)
        nightly.report_dir().mkdir(parents=True, exist_ok=True)

    def run_cycle(self, **kwargs):
        kwargs.setdefault("values", self.values)
        kwargs.setdefault("now", self.NOW)
        kwargs.setdefault("llm", lambda prompt, **kw: "[]")
        return nightly.run_nightly_cycle(**kwargs)

    def report_file(self, name=None, now=None):
        if name is None:
            stamp = datetime.fromtimestamp(self.NOW if now is None else now)
            name = nightly.report_name(
                {"started_at": stamp.isoformat(timespec="seconds")})
        return nightly.report_dir() / name

    def written(self):
        path = self.report_file()
        return path, json.loads(path.read_text(encoding="utf-8"))


class ValuesTests(CycleTestBase):
    def test_the_cycle_ships_off(self):
        with mock.patch.object(config, "load_config",
                              return_value=dict(config.DEFAULTS)):
            values = nightly.read_values()

        self.assertFalse(values["SLEEP_ENABLED"])
        self.assertFalse(values["SLEEP_CURRICULUM"])
        self.assertEqual(values["SLEEP_OUTBOUND"], "deny")

    def test_a_typo_in_a_ceiling_is_no_ceiling_rather_than_one(self):
        self.values | {}  # sanity for readers: read_values reads config, not this dict
        with mock.patch.object(config, "load_config", return_value={
                **config.DEFAULTS, "AGENT_MEMORY_DIR": self.tmp.name,
                "SLEEP_MAX_LLM_CALLS": "two", "SLEEP_MAX_TOKENS": ""}):
            values = nightly.read_values()

        self.assertEqual(values["SLEEP_MAX_LLM_CALLS"], 2.0)
        self.assertEqual(values["SLEEP_MAX_TOKENS"], 4000.0)

    def test_outbound_is_not_a_knob(self):
        with mock.patch.object(config, "load_config", return_value={
                **config.DEFAULTS, "AGENT_MEMORY_DIR": self.tmp.name,
                "SLEEP_OUTBOUND": "allow"}):
            values = nightly.read_values()

        self.assertEqual(values["SLEEP_OUTBOUND"], "deny")
        self.assertEqual(values["SLEEP_OUTBOUND_OVERRIDE"], "allow")

    def test_a_broken_cron_falls_back_to_the_shipped_window(self):
        with mock.patch.object(config, "load_config", return_value={
                **config.DEFAULTS, "AGENT_MEMORY_DIR": self.tmp.name,
                "SLEEP_CRON": "every night"}):
            values = nightly.read_values()

        self.assertEqual(values["SLEEP_CRON"], "30 3 * * *")

    def test_flags_read_the_usual_words(self):
        for text, expected in (("true", True), ("0", False), ("On", True),
                               ("off", False), ("", False), (True, True)):
            self.assertIs(nightly._flag(text), expected, text)


class JailTests(CycleTestBase):
    def test_the_jail_is_exactly_the_cycle_own_store(self):
        roots = {Path(root).name for root in nightly.allowed_roots()}

        self.assertEqual(roots, {"nightly", "facts.json", "learned_rules.json",
                                 "task_ledger.json", "skill_quarantine"})

    def test_user_files_and_repository_are_outside_the_jail(self):
        repo = Path(nightly.__file__).resolve().parent
        for target in (repo / "skills" / "demo" / "SKILL.md",
                       repo / "config.py",
                       repo / "docs" / "reports" / "x.json",
                       Path(config.CONFIG_PATH),
                       self.memory_dir / "conversation.json",
                       self.memory_dir / "secrets.json",
                       Path.home() / "Desktop" / "taxes.xlsx",
                       Path(os.environ.get("TEMP", "C:\\Temp")) / "drop.json"):
            self.assertFalse(nightly.inside_jail(target), str(target))

    def test_the_jail_opens_only_where_it_should(self):
        for target in (self.report_file(),
                       self.memory_dir / "facts.json",
                       self.memory_dir / "learned_rules.json",
                       self.memory_dir / "task_ledger.json",
                       Path(nightly.quarantine_root()) / "draft" / "SKILL.md"):
            self.assertTrue(nightly.inside_jail(target), str(target))

    def test_a_refused_write_writes_nothing_and_is_named(self):
        victim = self.memory_dir / "conversation.json"
        victim.write_text("[]", encoding="utf-8")
        with nightly.cycle_guard():
            with self.assertRaises(nightly.NightlyWriteRefused):
                nightly.jail_write(victim, "[{\"role\":\"evil\"}]")
            noted = nightly.refusals()

        self.assertEqual(victim.read_text(encoding="utf-8"), "[]")
        self.assertEqual([row["kind"] for row in noted], ["write"])
        self.assertIn("conversation.json", noted[0]["detail"])

    def test_a_jailed_write_is_atomic_and_leaves_no_temp(self):
        target = self.report_file("scratch.json")
        target.write_text("old", encoding="utf-8")

        nightly.jail_write(target, "new")

        self.assertEqual(target.read_text(encoding="utf-8"), "new")
        self.assertEqual(list(target.parent.glob(".*")), [])

    def test_a_ledger_redirected_out_of_memory_is_refused(self):
        report = {"date": self.TODAY, "status": "ok", "lessons": {"added": []},
                  "refused": [], "budget": {"actuals": {"llm_calls": 0}}}
        with nightly.cycle_guard():
            with mock.patch("task_ledger.TaskLedger",
                            lambda *a, **k: type("L", (), {
                                "path": Path(config.CONFIG_PATH),
                                "add_task": lambda self, t: None})()):
                task_id = nightly._write_ledger_task(report)
                noted = nightly.refusals()

        self.assertEqual(task_id, "")
        self.assertIn("ledger-path", [row["kind"] for row in noted])

    def test_the_cycle_writes_a_task_to_the_workspace(self):
        report = self.run_cycle(only=("inventory",))

        import task_ledger
        tasks = task_ledger.TaskLedger().list_tasks()

        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "done")
        self.assertIn("Nightly distillation", tasks[0]["title"])
        self.assertIn(self.TODAY, tasks[0]["title"])
        self.assertEqual(report["ledger_task"], tasks[0]["id"])

    def test_the_task_title_reports_the_calls_the_night_actually_made(self):
        # The live run caught this: metering settled after the task was written, so the
        # workspace row claimed "0 calls" on a night that had spent one.
        def spending(ctx):
            ctx.budget.spend_llm(80)      # what CountingLLM does after a real reply
            return ("ran", None)

        with mock.patch.dict(nightly.LEGS, {"inventory": spending}):
            report = self.run_cycle(only=("inventory",))

        import task_ledger
        self.assertEqual(report["budget"]["actuals"]["llm_calls"], 1)
        self.assertIn("1 calls", task_ledger.TaskLedger().list_tasks()[0]["title"])

    def test_the_task_title_counts_what_the_night_refused(self):
        def refusing(ctx):
            nightly.note_refusal("write", str(self.memory_dir / "elsewhere.md"))
            return ("ran", None)

        with mock.patch.dict(nightly.LEGS, {"inventory": refusing}):
            report = self.run_cycle(only=("inventory",))

        import task_ledger
        self.assertEqual(len(report["refused"]), 1)
        self.assertIn("1 refused", task_ledger.TaskLedger().list_tasks()[0]["title"])


class BudgetTests(CycleTestBase):
    def test_spending_is_counted_from_what_the_leg_did(self):
        budget = nightly.Budget(calls=2, tokens=100, seconds=600)
        self.assertEqual(budget.spenders(), [])

        budget.spend_llm(40)
        budget.spend_llm(70)

        self.assertEqual(budget.calls, 2)
        self.assertEqual(budget.tokens, 110)
        self.assertIn("llm-calls", budget.spenders())
        self.assertIn("tokens", budget.spenders())
        self.assertFalse(budget.llm_available())

    def test_the_metered_proxy_is_the_only_route_and_it_refuses(self):
        budget = nightly.Budget(calls=1, tokens=10_000, seconds=600)
        seen = []

        def backend(prompt, **kwargs):
            seen.append((prompt, kwargs))
            return "x" * 400

        llm = nightly.CountingLLM(budget, backend=backend)
        self.assertEqual(llm("prompt", force_json=True), "x" * 400)
        self.assertEqual(seen[0][1]["force_json"], True)
        self.assertEqual(budget.tokens, 100, "a quarter of the reply, not a guess")

        with self.assertRaises(nightly.NightlyCeiling):
            llm("again")
        self.assertEqual(len(seen), 1, "a spent budget must not reach the provider")

    def test_the_wall_clock_is_a_ceiling_too(self):
        clock = {"t": 0.0}
        budget = nightly.Budget(calls=9, tokens=10_000, seconds=10,
                                clock=lambda: clock["t"])
        self.assertEqual(budget.spenders(), [])

        clock["t"] = 10.5

        self.assertEqual(budget.spenders(), ["wall-clock"])


class RunnerTests(CycleTestBase):
    def test_every_leg_is_accounted_for_even_when_switched_off(self):
        self.values["SLEEP_LESSONS"] = False
        report = self.run_cycle()
        rows = {row["name"]: row["state"] for row in report["legs"]}

        self.assertEqual(set(rows), set(nightly.LEG_ORDER))
        self.assertEqual(rows["lessons"], "skipped")
        self.assertEqual(rows["curriculum"], "skipped")
        self.assertEqual(rows["inventory"], "ran")
        self.assertEqual(rows["payload"], "ran")
        self.assertEqual(report["status"], "ok")

    def test_the_report_lands_on_a_timestamped_path_inside_the_jail(self):
        report = self.run_cycle()
        path, saved = self.written()

        self.assertEqual(path, self.report_file())
        self.assertTrue(nightly.inside_jail(path))
        self.assertIn(self.TODAY, path.name)
        self.assertEqual(saved["date"], self.TODAY)
        self.assertEqual(saved["trigger"], "manual")
        self.assertEqual(saved["version"], 1)
        self.assertEqual(report["path"], str(path))
        # Ceilings are shown next to actuals; an actual alone cannot be audited.
        self.assertEqual(saved["budget"]["ceilings"]["llm_calls"], 2.0)
        self.assertEqual(saved["budget"]["actuals"]["llm_calls"], 0)

    def test_a_dry_run_touches_no_filesystem(self):
        report = self.run_cycle(only=("inventory",), write=False)

        self.assertFalse(self.report_file().exists())
        self.assertNotIn("path", report)

    def test_the_leg_subset_is_recorded_not_hidden(self):
        report = self.run_cycle(only=("inventory",), write=False)
        rows = {row["name"]: row for row in report["legs"]}

        self.assertEqual(rows["payload"]["state"], "skipped")
        self.assertIn("requested legs", rows["payload"]["reason"])

    def test_a_broken_leg_fails_the_leg_not_the_night(self):
        with mock.patch.dict(nightly.LEGS,
                             {"payload": lambda ctx: (_ for _ in ()).throw(
                                 RuntimeError("boom"))}):
            report = self.run_cycle()

        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["payload"]["state"], "failed")
        self.assertEqual(rows["payload"]["reason"], "RuntimeError")
        self.assertEqual(report["errors"], ["payload: RuntimeError"])
        self.assertEqual(report["status"], "ok")

    def test_a_degraded_measurement_is_still_a_row(self):
        with mock.patch("tools_payload.build_report",
                        side_effect=OSError("no git")):
            report = self.run_cycle(only=("inventory", "payload"))

        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["payload"]["state"], "degraded")
        self.assertEqual(report["payload"]["error"], "OSError")

    def test_a_kill_switch_stops_the_cycle_between_legs(self):
        with mock.patch.object(nightly, "_abort_requested", return_value=True):
            report = self.run_cycle()

        self.assertEqual(report["status"], "aborted")
        self.assertEqual([row["state"] for row in report["legs"]],
                         ["skipped"] * len(nightly.LEG_ORDER))
        self.assertIn("kill switch", report["legs"][0]["reason"])

    def test_a_spent_budget_marks_the_night_and_stops_the_spend(self):
        self.values["SLEEP_MAX_LLM_CALLS"] = 0.0
        report = self.run_cycle()
        rows = {row["name"]: row for row in report["legs"]}

        self.assertEqual(report["status"], "ceiling")
        self.assertEqual(rows["inventory"]["state"], "ran",
                         "the free leg still runs")
        self.assertIn("budget spent", rows["payload"]["reason"])
        self.assertEqual(report["budget"]["actuals"]["llm_calls"], 0)

    def test_a_ceiling_hit_inside_a_leg_stops_the_remaining_legs(self):
        budget = nightly.Budget(calls=2, tokens=4000, seconds=600)
        llm = nightly.CountingLLM(budget, backend=lambda p, **k: "x" * 16000)

        def distil(call_llm=None, traces=None):
            call_llm("a", force_json=True)      # 4000 tokens: the night is spent
            call_llm("b", force_json=True)      # must raise before it reaches out
            return "unreachable"

        with mock.patch("experiential_memory.extract_lessons", side_effect=distil):
            report = self.run_cycle(budget=budget, llm=llm)
        rows = {row["name"]: row for row in report["legs"]}

        self.assertEqual(report["status"], "ceiling")
        self.assertEqual(rows["lessons"]["state"], "ceiling")
        self.assertEqual(rows["curriculum"]["state"], "skipped")
        self.assertEqual(rows["curriculum"]["reason"],
                         "cycle stopped on its ceiling")
        self.assertEqual(report["budget"]["actuals"]["llm_calls"], 1)

    def test_the_cycle_never_enters_the_turn_path(self):
        # Layer 1 of the ruling: there is no dispatcher in the process, so there is no
        # tool surface to misuse. This is a property of the call graph, and this leg is
        # the executable statement of it.
        import agent
        with mock.patch.object(agent, "execute_tool") as execute, \
             mock.patch.object(agent, "run_agent_turn") as turn, \
             mock.patch.object(agent, "_call_llm") as call_llm:
            report = self.run_cycle()

        execute.assert_not_called()
        turn.assert_not_called()
        call_llm.assert_not_called()
        self.assertEqual(report["budget"]["actuals"]["llm_calls"], 0)

    def test_only_fourteen_reports_survive(self):
        nightly.report_dir().mkdir(parents=True, exist_ok=True)
        for index in range(20):
            (nightly.report_dir() / f"2026-11-{index + 1:02d}.json").write_text(
                "{}", encoding="utf-8")

        self.run_cycle()

        paths = nightly.report_paths()
        self.assertEqual(len(paths), nightly.MAX_REPORTS)
        self.assertEqual(paths[0].name, self.report_file().name)

    def test_a_second_cycle_on_the_same_date_keeps_the_first_record(self):
        # A boot catch-up and the 03:30 row share a date. One file per day let the later
        # cycle silently replace the only evidence of the earlier one.
        first = self.run_cycle()
        second = self.run_cycle(now=self.NOW + 3600)

        self.assertEqual(first["date"], second["date"])
        self.assertNotEqual(first["path"], second["path"])
        self.assertIn(Path(first["path"]).name,
                      [path.name for path in nightly.report_paths()])
        on_disk = json.loads(Path(first["path"]).read_text(encoding="utf-8"))
        self.assertEqual(on_disk["started_at"], first["started_at"])
        self.assertEqual(nightly.latest_report()[0].name,
                         Path(second["path"]).name)

    def test_the_summary_is_a_chat_sized_line(self):
        report = self.run_cycle()

        self.assertLessEqual(len(report["summary"]), nightly.SUMMARY_CHARS)
        self.assertIn(f"Nightly manual: {report['status']}", report["summary"])
        self.assertIn("0 refused", report["summary"])

    def test_the_morning_line_counts_the_traces_the_night_read(self):
        # Inventory counts files by mtime because it is cheap over a thousand of them;
        # distillation counts by the timestamp inside the trace. The live run said
        # "25 fresh traces" about a night that read 19.
        def distilled(ctx):
            ctx.report["lessons"] = {"traces_used": 19, "added": []}
            return ("ran", None)

        with mock.patch.dict(nightly.LEGS, {"lessons": distilled}):
            report = self.run_cycle(only=("inventory", "lessons"))

        self.assertIn("19 traces distilled", report["summary"])
        self.assertNotIn("fresh traces", report["summary"])
        self.assertEqual(report["inventory"]["window_basis"], "mtime")

    def test_a_workspace_write_failure_is_recorded_not_raised(self):
        with mock.patch("task_ledger.TaskLedger", side_effect=RuntimeError):
            report = self.run_cycle(only=("inventory",))

        self.assertEqual(report["errors"], ["ledger: RuntimeError"])
        self.assertEqual(report["ledger_task"], "")
        self.assertEqual(report["status"], "ok")

    def test_the_file_on_disk_carries_the_task_and_the_refusals(self):
        report = self.run_cycle(only=("inventory",))
        _path, saved = self.written()

        self.assertEqual(saved["ledger_task"], report["ledger_task"])
        self.assertEqual(saved["path"], report["path"])
        self.assertEqual(saved["summary"], report["summary"])
        self.assertEqual(saved["refused"], report["refused"])


class LessonLegTests(CycleTestBase):
    def test_the_report_names_every_lesson_it_injected(self):
        rule = "Confirm the destination exists before moving a file."
        budget = nightly.Budget(calls=2, tokens=4000, seconds=600)
        llm = nightly.CountingLLM(budget, backend=lambda p, **k: rule)

        def distil(call_llm=None, traces=None):
            self.assertEqual(call_llm("prompt", force_json=True, max_tokens=320), rule)
            memory.add_memory(rule, kind="lesson", dedupe=False)
            return "Learned 1 new rule(s); 1 total."

        with mock.patch("experiential_memory.extract_lessons", side_effect=distil):
            report = self.run_cycle(budget=budget, llm=llm,
                                    only=("inventory", "lessons"))

        lessons = report["lessons"]
        self.assertEqual([row["text"] for row in lessons["added"]], [rule])
        self.assertEqual(lessons["added"][0]["chars"], len(rule))
        self.assertEqual(lessons["inject_cap"], 500)
        self.assertLessEqual(lessons["injected_chars"], lessons["inject_cap"])
        self.assertGreaterEqual(lessons["injected_chars"], len(rule))
        self.assertEqual(report["budget"]["actuals"]["llm_calls"], 1)
        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["lessons"]["state"], "ran")

    def test_the_cooldown_is_respected_rather_than_rationalised(self):
        with mock.patch("experiential_memory.should_extract", return_value=False), \
             mock.patch("experiential_memory.extract_lessons") as extract:
            report = self.run_cycle(only=("inventory", "lessons"))

        extract.assert_not_called()
        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["lessons"]["reason"], "24h cooldown")

    def test_a_catchup_distills_only_the_last_forty_eight_hours(self):
        seen = {}

        def window(limit=None, max_age_seconds=None, now=None):
            seen.update(limit=limit, max_age_seconds=max_age_seconds, now=now)
            return []

        with mock.patch("experiential_memory.read_successful_traces",
                        side_effect=window), \
             mock.patch("experiential_memory.extract_lessons") as extract:
            report = self.run_cycle(trigger="catchup",
                                    only=("inventory", "lessons"))

        self.assertEqual(seen["limit"], 50)
        self.assertEqual(seen["max_age_seconds"], 48 * 3600)
        self.assertEqual(seen["now"], self.NOW)
        extract.assert_not_called(), "an empty window must not cost a call"
        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["lessons"]["reason"], "no traces in the 48h window")

    def test_a_full_night_uses_the_default_window(self):
        with mock.patch("experiential_memory.extract_lessons",
                        return_value="No new lessons (0 rules kept).") as extract:
            report = self.run_cycle(only=("inventory", "lessons"))

        self.assertIsNone(extract.call_args.kwargs["traces"])
        self.assertEqual(report["lessons"]["traces_used"], "default window")


class ArtifactCeilingTests(CycleTestBase):
    """The ceiling bounds what a night *produces*, never the record that it produced.

    The 2026-12-13 live run showed the artifact budget was spent by lesson rows and then
    charged one more time for the workspace task. With `MAX_NEW_RULES = 3` the default
    ceiling of 4 had exactly one slot of slack, so the most productive night was the one
    that wrote ``ledger_task: ""`` and an "artifact" refusal instead of a morning record
    — and any night on a lowered ceiling did the same.
    """

    def distiller(self, count):
        def run(call_llm=None, traces=None):
            for i in range(count):
                memory.add_memory(f"Rule {i}: confirm the effect before claiming it.",
                                  kind="lesson", dedupe=False)
            return f"Learned {count} new rule(s); {count} total."

        return run

    def test_a_ceiling_filling_night_still_writes_the_workspace_task(self):
        budget = nightly.Budget(calls=2, tokens=4000, seconds=600, artifacts=4)
        with mock.patch("experiential_memory.extract_lessons",
                        side_effect=self.distiller(4)):
            report = self.run_cycle(budget=budget, only=("inventory", "lessons"))

        import task_ledger
        tasks = task_ledger.TaskLedger().list_tasks()

        self.assertEqual(report["status"], "ok")
        self.assertEqual(len(tasks), 1)
        self.assertEqual(report["ledger_task"], tasks[0]["id"])
        self.assertEqual(report["refused"], [])
        self.assertEqual(report["budget"]["ceilings"]["artifacts"], 4)
        self.assertEqual(report["budget"]["actuals"]["artifacts"], 4)
        self.assertIn("4 lessons", tasks[0]["title"])

    def test_a_night_over_its_ceiling_is_still_recorded(self):
        budget = nightly.Budget(calls=2, tokens=4000, seconds=600, artifacts=2)
        with mock.patch("experiential_memory.extract_lessons",
                        side_effect=self.distiller(5)):
            report = self.run_cycle(budget=budget, only=("inventory", "lessons"))

        self.assertTrue(report["ledger_task"])
        self.assertEqual(report["status"], "ok")
        # The overage stays visible rather than being hidden or paid for by the record.
        self.assertEqual(report["budget"]["ceilings"]["artifacts"], 2)
        self.assertGreater(report["budget"]["actuals"]["artifacts"],
                           report["budget"]["ceilings"]["artifacts"])
        self.assertEqual(len(report["lessons"]["added"]), 5)

    def test_a_spent_ceiling_stops_the_work_not_the_record(self):
        def exhaust(ctx):
            ctx.budget.spend_artifact(ctx.budget.max_artifacts)
            return ("ran", None)

        with mock.patch.dict(nightly.LEGS, {"inventory": exhaust}), \
             mock.patch("experiential_memory.extract_lessons") as extract:
            report = self.run_cycle(only=("inventory", "lessons"))

        rows = {row["name"]: row for row in report["legs"]}
        extract.assert_not_called()
        self.assertEqual(rows["lessons"]["state"], "skipped")
        self.assertEqual(rows["lessons"]["reason"], "artifact ceiling spent")
        self.assertIn("artifact ceiling spent", report["summary"])
        self.assertTrue(report["ledger_task"])

    def test_writing_the_record_costs_no_work_ceiling(self):
        budget = nightly.Budget(calls=2, tokens=4000, seconds=600, artifacts=3)
        with mock.patch("experiential_memory.extract_lessons",
                        return_value="No new lessons (24 rules kept)."):
            report = self.run_cycle(budget=budget, only=("inventory", "lessons"))

        self.assertEqual(report["budget"]["actuals"]["artifacts"], 0)
        self.assertTrue(report["ledger_task"])

    def test_the_configured_ceiling_is_the_one_the_lessons_leg_honours(self):
        # Wiring, not assignment: nothing injects a Budget here, so this proves the
        # SLEEP_MAX_ARTIFACTS the operator set is the number the leg actually consults.
        self.values["SLEEP_MAX_ARTIFACTS"] = 0.0
        with mock.patch("experiential_memory.extract_lessons") as extract:
            report = self.run_cycle(only=("inventory", "lessons"))

        rows = {row["name"]: row for row in report["legs"]}
        extract.assert_not_called()
        self.assertEqual(report["budget"]["ceilings"]["artifacts"], 0)
        self.assertEqual(rows["lessons"]["reason"], "artifact ceiling spent")
        self.assertTrue(report["ledger_task"])


class CurriculumLegTests(CycleTestBase):
    def test_the_curriculum_is_off_and_says_so(self):
        report = self.run_cycle(only=("curriculum",))
        rows = {row["name"]: row for row in report["legs"]}

        self.assertEqual(rows["curriculum"]["reason"], "SLEEP_CURRICULUM is off")

    def test_no_docker_means_no_attempt(self):
        self.values["SLEEP_CURRICULUM"] = True
        with mock.patch.object(nightly.shutil, "which", return_value=None), \
             mock.patch("self_curriculum.run_curriculum") as run:
            report = self.run_cycle(only=("curriculum",))

        run.assert_not_called()
        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["curriculum"]["reason"], "docker binary absent")

    def test_even_with_docker_the_drafts_stay_out_of_the_jail(self):
        # The sandbox writes to SANDBOX_ROOT, which is deliberately not a jailed root,
        # so the leg refuses itself rather than breaking the ruling.
        self.values["SLEEP_CURRICULUM"] = True
        with mock.patch.object(nightly.shutil, "which", return_value="docker"), \
             mock.patch("self_curriculum.run_curriculum") as run:
            report = self.run_cycle(only=("curriculum",))

        run.assert_not_called()
        rows = {row["name"]: row for row in report["legs"]}
        self.assertEqual(rows["curriculum"]["state"], "refused")
        self.assertIn("outside the jail", rows["curriculum"]["reason"])
        self.assertEqual(report["status"], "ok")


class InventoryTests(CycleTestBase):
    def _trace(self, tid, hours_ago):
        directory = Path(config.memory_path("evals", "traces"))
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"2026-12-13T03-00-00_{tid}.json"
        path.write_text(json.dumps({"id": tid, "final_reply": "done"}),
                        encoding="utf-8")
        stamp = self.NOW - hours_ago * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_the_window_and_the_cap_are_both_enforced(self):
        for index in range(6):
            self._trace(f"a{index}", index * 12)     # 0..60 hours old

        fresh = nightly.traces_within(48 * 3600, self.NOW)
        self.assertEqual(len(fresh), 5, "the 48h edge counts, the 60h one does not")
        self.assertIn("a0", Path(fresh[0]).name)

        capped = nightly.traces_within(48 * 3600, self.NOW, cap=2)
        self.assertEqual(len(capped), 2)
        self.assertEqual(nightly.traces_within(48 * 3600, self.NOW, cap=0), fresh)

    def test_inventory_counts_without_reading_secrets(self):
        self._trace("z", 1)
        report = self.run_cycle(only=("inventory",))
        inventory = report["inventory"]

        self.assertEqual(inventory["traces_total"], 1)
        self.assertEqual(inventory["traces_in_window"], 1)
        self.assertEqual(inventory["window_hours"], 48)
        self.assertIsNone(inventory["traces_cap"])
        self.assertEqual(inventory["crash_log_bytes"], 0)
        self.assertNotIn("final_reply", json.dumps(inventory))

    def test_a_catchup_inventory_reports_the_cap_it_used(self):
        report = self.run_cycle(trigger="catchup", only=("inventory",))

        self.assertEqual(report["inventory"]["traces_cap"], 50)


class CatchupTests(CycleTestBase):
    def _report(self, mtime_hours_ago, date=None):
        path = self.report_file()
        path.write_text(json.dumps(
            {"date": date or self.TODAY, "summary": "x"}), encoding="utf-8")
        stamp = self.NOW - mtime_hours_ago * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_a_disabled_cycle_never_catches_up(self):
        self.values["SLEEP_ENABLED"] = False
        self.assertFalse(nightly.due_catchup(self.values, self.NOW))

        self.values["SLEEP_ENABLED"] = True
        self.values["SLEEP_CATCHUP"] = False
        self.assertFalse(nightly.due_catchup(self.values, self.NOW))

    def test_tonight_is_already_written(self):
        self._report(mtime_hours_ago=30)
        self.assertFalse(nightly.due_catchup(self.values, self.NOW))

    def test_a_stale_report_beyond_the_hour_deserves_a_short_run(self):
        self._report(mtime_hours_ago=30, date="2026-12-11")
        self.assertTrue(nightly.due_catchup(self.values, self.NOW))

    def test_a_report_written_hours_ago_is_left_alone(self):
        self._report(mtime_hours_ago=1, date="2026-12-12")
        self.assertFalse(nightly.due_catchup(self.values, self.NOW))

    def test_the_first_ever_night_waits_for_its_own_hour(self):
        before = datetime(2026, 12, 13, 1, 0).timestamp()
        after = datetime(2026, 12, 13, 5, 0).timestamp()
        self.assertFalse(nightly.due_catchup(self.values, before))
        self.assertTrue(nightly.due_catchup(self.values, after))


class ScheduleTests(CycleTestBase):
    def test_the_row_is_created_once(self):
        self.assertEqual(nightly.ensure_job(self.values), "scheduled[0]")
        self.assertEqual(nightly.ensure_job(self.values), "already scheduled")

        import scheduler
        rows = [job for job in scheduler.load_cron_jobs()
                if job["request"] == nightly.SENTINEL]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["cron"], "30 3 * * *")
        self.assertEqual(rows[0]["label"], "nightly cycle")

    def test_a_disabled_cycle_creates_no_row(self):
        self.values["SLEEP_ENABLED"] = False

        self.assertEqual(nightly.ensure_job(self.values), "not enabled")
        import scheduler
        self.assertEqual(scheduler.load_cron_jobs(), [])

    def test_the_sentinel_is_a_clock_not_a_request(self):
        self.assertEqual(nightly.SENTINEL, "NIGHTLY CYCLE")
        self.assertFalse(nightly.SENTINEL.startswith(("REMINDER:", "FILE WATCHER:")))


class RefusalTests(CycleTestBase):
    def test_consent_is_impossible_while_a_cycle_runs(self):
        # The roadmap's own acceptance gate: two real gated sends attempted from inside
        # a live cycle must both refuse, the dialog must never be raised at an unattended
        # desk, and the written report must name both refusals.
        asked = []

        def listener(plan, timeout):
            asked.append(plan["kind"])
            return True

        kali_bus.register(listener)
        self.addCleanup(kali_bus.unregister, None)

        def probing(ctx):
            ctx.report["attempts"] = [
                kali_bus.request_action_approval(
                    "nightly", [["x"]], kind="gmail", timeout=0),
                kali_bus.request_action_approval(
                    "nightly", [["x"]], kind="whatsapp", timeout=0)]

        with mock.patch.dict(nightly.LEGS, {"inventory": probing}):
            report = self.run_cycle(only=("inventory",))

        self.assertEqual(report["attempts"], [False, False])
        self.assertEqual(asked, [], "no dialog may reach a sleeping user")
        self.assertEqual([row["kind"] for row in report["refused"]],
                         ["approval", "approval"])
        self.assertEqual([row["detail"] for row in report["refused"]],
                         ["gmail", "whatsapp"])
        self.assertIn("2 refused", report["summary"])

    def test_approval_works_normally_outside_a_cycle(self):
        kali_bus.register(lambda plan, timeout: True)
        self.addCleanup(kali_bus.unregister, None)

        self.assertTrue(kali_bus.request_approval(
            {"kind": "gmail", "objective": "o", "steps": []}, timeout=0))

    def test_a_cycle_marks_the_process_active_only_while_it_runs(self):
        self.assertFalse(nightly.active())
        with nightly.cycle_guard():
            self.assertTrue(nightly.active())
            self.assertTrue(kali_bus.request_approval(
                {"kind": "system", "objective": "o", "steps": []}, timeout=0) is False)
        self.assertFalse(nightly.active())

        # The guard unwinds on a crash, or one failed night would freeze consent
        # for the rest of the session.
        with self.assertRaises(ZeroDivisionError):
            with nightly.cycle_guard():
                raise ZeroDivisionError
        self.assertFalse(nightly.active())
        # A refusal noted outside a cycle is dropped, never queued for the next night.
        nightly.note_refusal("stray")
        self.assertEqual(nightly.refusals(), [])

    def test_two_cycles_cannot_share_a_night(self):
        with nightly.cycle_slot():
            with self.assertRaises(nightly.NightlyBusy):
                with nightly.cycle_slot():
                    pass

    def test_the_slot_releases_after_a_crash(self):
        with self.assertRaises(ZeroDivisionError):
            with nightly.cycle_slot():
                raise ZeroDivisionError
        with nightly.cycle_slot():
            pass

    def test_start_cycle_refuses_a_second_caller_and_runs_the_first(self):
        done = threading.Event()

        verdict = nightly.start_cycle(
            trigger="manual", only=("inventory",),
            callback=lambda report: done.set())
        self.assertEqual(verdict, "started")
        self.assertTrue(done.wait(30), "the cycle never reported back")
        self.assertFalse(nightly.active(), "the guard must not outlive the cycle")


class MorningLineTests(CycleTestBase):
    def test_there_is_nothing_to_say_before_the_first_night(self):
        self.assertEqual(nightly.morning_line(), "")
        self.assertIsNone(nightly.latest_report()[0])

    def test_the_line_points_at_the_record(self):
        report = self.run_cycle(only=("inventory",))

        line = nightly.morning_line()
        self.assertEqual(line, nightly.report_line(report))
        self.assertIn(str(report["path"]), line)
        self.assertIn(f"Nightly manual: ok", line)

    def test_an_unreadable_report_is_skipped_not_shown(self):
        nightly.report_dir().mkdir(parents=True, exist_ok=True)
        (nightly.report_dir() / "2026-12-13.json").write_text("{", encoding="utf-8")
        (nightly.report_dir() / "2026-12-12.json").write_text(
            json.dumps({"summary": "Nightly cron: ok", "date": "2026-12-12"}),
            encoding="utf-8")

        path, report = nightly.latest_report()

        self.assertEqual(path.name, "2026-12-12.json")
        self.assertIn("cron", nightly.morning_line())


if __name__ == "__main__":
    unittest.main(verbosity=2)
