"""Phase 15: the `goals` row -- what the operator may say about a commitment.

Three things this suite exists to keep from ever becoming true quietly.

The first is the boundary between saying and doing. `tools/goals.py` has no `run` or
`check` act, because a goal check is a bounded autonomous loop -- up to 30 steps and
two minutes -- and a tool call that blocked that long is taken *inside* the turn that
already holds `_TURN_LOCK`. So the row is creation and inspection only. Every leg here
patches `standing_goals.run_due` and `agent.run_goal_heartbeat` to raise on contact, and
a leg pins that the eight acts never reach either one.

The second is that this row writes the operator's real cron file. `add` is the only
path in the suite that reaches `scheduler.add_cron_job`, so the scheduler is patched
everywhere and one leg pins the exact row it is asked to create. A test that let it
through would leave a heartbeat running on the machine after the suite finished.

The third is the group gate. Whether a commitment is overdue is personal context, so
absence from `SAFE_GROUP_TOOLS` is the whole defence; the suite pins the absence rather
than a row, and proves the dispatcher is never reached.

Nothing here reads the desktop or sends a message. The row's only import outside the
stdlib is `standing_goals`, which one leg asserts by AST, and the store lives in a
temporary directory.
"""
from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for _key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_USER_ID", "META_AI_API_KEY",
             "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.setdefault(_key, "")

import agent
import plugin_loader
import prompt_catalog as pc
import standing_goals as sg
import tool_briefs
from tool_registry import ToolRegistry, effective_effect_class

CLUSTER = "goals"
ROW_FILE = ROOT / "tools" / "goals.py"
# The row's own ceiling, read off the module the loader exec'd rather than repeated
# here as a number that can go stale.
MAX_TOOL_CHARS = sys.modules["kestrel_tool_goals"].MAX_TOOL_CHARS
ACTIONS = ("add", "consent", "done", "drop", "list", "pause", "resume", "show")
WRITES = ("add", "consent", "done", "drop", "pause", "resume")
T0 = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def _spec():
    return agent.TOOL_REGISTRY.get(CLUSTER)


class GoalsRowTests(unittest.TestCase):
    """The declaration itself: shape, effects, and what it deliberately lacks."""

    def test_the_row_is_registered_from_the_file(self):
        # Third file-declared row after `screen` and `presence`: the spec is written
        # in `tools/goals.py`, and agent.py never declares it inline. The loader
        # execs a tool file under a prefixed module name, so the handler's own
        # `__module__` is the proof of which file owns the row.
        self.assertIsNotNone(_spec())
        self.assertEqual(_spec().func.__module__, "kestrel_tool_goals")

    def test_the_loader_registers_it_on_a_fresh_registry(self):
        registry = ToolRegistry()
        skipped = plugin_loader.discover(registry, directory=ROOT / "tools",
                                         host=dict(agent.__dict__), log=lambda m: None)
        self.assertIn(CLUSTER, registry.names)
        self.assertNotIn("goals", [stem for stem, _reason in skipped])

    def test_the_row_declares_an_effect_for_every_act(self):
        spec = _spec()
        self.assertEqual(sorted(spec.action_effects), list(ACTIONS))
        # The row is addressed by its most effectful member, the way `tasks` is.
        self.assertEqual(spec.effect_class, "write")
        for action in ("list", "show"):
            self.assertEqual(
                effective_effect_class(spec, {"action": action}), "read_only")
        for action in WRITES:
            with self.subTest(action=action):
                self.assertEqual(
                    effective_effect_class(spec, {"action": action}), "write")

    def test_the_schema_is_the_cluster_envelope(self):
        schema = _spec().input_schema
        self.assertEqual(schema["properties"]["action"]["enum"], list(ACTIONS))
        self.assertEqual(schema["properties"]["input"]["type"], "string")
        self.assertEqual(schema["required"], ["action"])
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(_spec().timeout, 10)

    def test_the_row_cannot_run_a_goal(self):
        # The ruling, not an omission: `run`/`check` would block a turn against its
        # own lock, and the cron row already owns when a goal is worked on.
        for action in ("run", "check", "work", "tick", "status"):
            with self.subTest(action=action):
                self.assertNotIn(action, _spec().action_effects)

    def test_the_name_is_advertised_where_a_tool_name_has_to_be(self):
        self.assertIn(CLUSTER, agent.VALID_TOOLS)
        # A cluster with `action_effects` has to be in this set or a native call
        # arrives with no action at all -- the `images` lesson at agent.py:9956.
        self.assertIn(CLUSTER, agent.OBJECT_INPUT_TOOLS)
        self.assertIn(CLUSTER, [n.strip()
                                for n in agent._PROMPT_TOOL_NAMES.split(",")])
        self.assertIn(CLUSTER, pc.DESCRIPTIONS)
        self.assertIn(CLUSTER, pc.EXTRA_KEYWORDS)
        self.assertIn(CLUSTER, tool_briefs.BRIEFS)

    def test_the_row_is_not_group_safe(self):
        self.assertNotIn(CLUSTER, agent.SAFE_GROUP_TOOLS)
        self.assertNotIn(CLUSTER, agent.GROUP_SAFE_ACTIONS)
        for action in ACTIONS:
            with self.subTest(action=action):
                self.assertFalse(agent._group_call_allowed(CLUSTER,
                                                           {"action": action}))

    def test_the_file_imports_nothing_but_the_store(self):
        # A row that could import `telegram_tools` or `input_control` is a row that
        # could send a message from a bookkeeping call. The AST is the cheapest
        # proof that it cannot, and it does not depend on what is patched.
        # `kali_bus` is the one addition, and it is the approval relay: the row is
        # allowed to ask a person, which is the whole point of `consent`, and is not
        # allowed to reach the VM -- `request_action_approval` only opens a dialog.
        tree = ast.parse(ROW_FILE.read_text(encoding="utf-8"))
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module.split(".")[0])
        self.assertEqual(names, {"standing_goals", "datetime", "kali_bus"}, names)


class GroupGateTests(unittest.TestCase):
    def test_a_group_turn_never_reaches_the_dispatcher(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(sg, "default_store",
                                  side_effect=AssertionError("reached the store")):
            out = agent._execute_tool_impl({"tool": CLUSTER, "action": "list",
                                            "input": ""})
        self.assertIn(CLUSTER, out.lower())
        self.assertNotIn("standing goal", out.lower())


class GoalsDispatchTests(unittest.TestCase):
    """One temp store, a patched scheduler, and no path to the machine."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.store = sg.StandingGoals(path=self.dir / "standing_goals.json")
        self.jobs = []
        with ExitStack() as stack:
            for patcher in (
                mock.patch.object(sg, "default_store", return_value=self.store),
                # `add` is the only act that schedules, and it must find neither the
                # operator's cron rows nor write a new one during a test run.
                mock.patch("scheduler.load_cron_jobs", return_value=[]),
                mock.patch("scheduler.add_cron_job",
                           side_effect=self._fake_add_job),
                # Creation is not execution. Both seams raise if a dispatch touches
                # them, which is what `test_no_act_works_a_goal` reads.
                mock.patch.object(sg, "run_due",
                                  side_effect=AssertionError("a goal was worked on")),
                mock.patch.object(agent, "run_goal_heartbeat",
                                  side_effect=AssertionError("a goal was worked on")),
            ):
                stack.enter_context(patcher)
            stack.pop_all()

    def _fake_add_job(self, cron_expr, request, label=None):
        self.jobs.append((cron_expr, request, label))
        return True, "job-7"

    def call(self, action, argument=""):
        return agent._execute_tool_impl({"tool": CLUSTER, "action": action,
                                         "input": argument})

    def seed(self, *names, **kwargs):
        for name in names:
            self.store.add_goal(name, **kwargs)
        return self

    # -- add ---------------------------------------------------------------

    def test_add_creates_the_goal_and_answers_with_its_budget(self):
        out = self.call("add", "ship the release | get 3.1 out the door | "
                               "the tag is pushed")
        goal = self.store.list_goals()[0]
        self.assertEqual(goal["name"], "ship the release")
        self.assertEqual(goal["status"], "armed")
        self.assertEqual(goal["body"], "get 3.1 out the door")
        self.assertEqual(goal["stop_condition"], "the tag is pushed")
        self.assertIn("added goal 'ship the release' [armed]", out)
        self.assertIn(f"{goal['budget']['max_steps']} steps", out)
        self.assertIn("every 60 min", out)
        self.assertIn("the tag is pushed", out)

    def test_add_takes_a_bare_name(self):
        out = self.call("add", "clear the backlog")
        goal = self.store.list_goals()[0]
        self.assertEqual(goal["body"], "")
        self.assertEqual(goal["stop_condition"], "")
        self.assertIn("(none: it stops on budget)", out)

    def test_add_needs_a_name(self):
        for argument in ("", "   ", "| a body with no name"):
            with self.subTest(argument=argument):
                out = self.call("add", argument)
                self.assertTrue(out.startswith("ERROR: add needs"), out)
        self.assertEqual(self.store.list_goals(), [])
        self.assertEqual(self.jobs, [], "a refused add scheduled a heartbeat")

    def test_add_refuses_a_name_the_store_will_not_keep(self):
        out = self.call("add", "x" * (sg.MAX_GOAL_NAME_CHARS + 1))
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn(str(sg.MAX_GOAL_NAME_CHARS), out)
        self.assertEqual(self.store.list_goals(), [])

    def test_add_reports_the_heartbeat_row_it_asked_for(self):
        self.call("add", "first")
        self.call("add", "second")
        self.assertEqual(len(self.jobs), 2,
                         "every add reports the heartbeat state, even a no-op")
        for expr, request, label in self.jobs:
            self.assertEqual(request, sg.SENTINEL)
            self.assertTrue(sg.is_heartbeat_sentinel(request))
            self.assertEqual(expr, "*/30 * * * *")
            self.assertEqual(label, "standing goals")

    def test_add_reports_an_already_scheduled_heartbeat(self):
        with mock.patch("scheduler.load_cron_jobs",
                        return_value=[{"request": sg.SENTINEL}]):
            out = self.call("add", "first")
        self.assertIn("already scheduled", out)
        self.assertEqual(self.jobs, [])

    def test_add_reports_a_scheduling_refusal_without_losing_the_goal(self):
        with mock.patch("scheduler.add_cron_job",
                        side_effect=lambda *a, **k: (False, "cron file is locked")):
            out = self.call("add", "first")
        self.assertEqual(len(self.store.list_goals()), 1)
        self.assertIn("ERROR: cron file is locked", out)

    def test_adding_a_due_goal_does_not_work_on_it(self):
        # A fresh goal is due at once, so this is the seam that says the row creates
        # the work and leaves it to the cron fire. `run_due` would have raised.
        self.call("add", "first")
        self.assertTrue(self.store.due_goals())

    def test_no_act_works_a_goal(self):
        for action in ACTIONS:
            with self.subTest(action=action):
                self.call(action, "whatever it is called")

    # -- list / show -------------------------------------------------------

    def test_list_on_an_empty_store_teaches_the_syntax(self):
        out = self.call("list")
        self.assertIn("no standing goals", out)
        self.assertIn("how to tell", out)

    def test_list_shows_every_goal_with_status_and_spending(self):
        self.seed("ship the release", "clear the backlog")
        first = self.store.list_goals()[0]
        self.store.charge_check(first["id"], steps=4, est_tokens=900,
                                note="two files left", now=T0)
        out = self.call("list")
        self.assertIn("2 standing goal(s):", out)
        self.assertIn(f"- ship the release [armed] 4/{first['budget']['max_steps']}",
                      out)
        self.assertIn(f"~900/{first['budget']['max_tokens']}", out)
        self.assertIn("- clear the backlog [armed]", out)

    def test_a_paused_goal_lists_its_status_and_says_it_is_not_scheduled(self):
        self.seed("ship the release")
        self.call("pause", "release")
        out = self.call("list")
        self.assertIn("[paused]", out)
        self.assertIn("next: not scheduled", out)

    def test_the_largest_legal_answer_is_cut_at_the_rows_own_ceiling(self):
        # A name, body and stop condition at their ceilings plus five full notes is
        # more text than this row is allowed to return. The cut has to announce
        # itself: a listing that stops mid-note reads as a complete one otherwise.
        name = "n" * sg.MAX_GOAL_NAME_CHARS
        self.seed(name, body="b" * sg.MAX_GOAL_BODY_CHARS,
                  stop_condition="s" * sg.MAX_STOP_CONDITION_CHARS)
        goal = self.store.list_goals()[0]
        for _ in range(sg.MAX_NOTES_KEPT):
            self.store.set_goal(goal["id"], note="z" * sg.MAX_NOTE_CHARS)
        out = self.call("show", name)
        self.assertLessEqual(len(out), MAX_TOOL_CHARS + 20)
        self.assertTrue(out.endswith("(truncated)"), out[-40:])

    def test_show_answers_from_the_body_and_the_notes(self):
        self.seed("ship the release", body="get 3.1 out", stop_condition="tagged")
        goal = self.store.list_goals()[0]
        self.store.charge_check(goal["id"], steps=2, note="changelog written",
                                now=T0)
        out = self.call("show", "ship the release")
        self.assertIn("'ship the release' [armed]", out)
        self.assertIn("body: get 3.1 out", out)
        self.assertIn("stop condition: tagged", out)
        self.assertIn(f"id: {goal['id']}", out)
        self.assertIn("stalled checks: 0", out)
        self.assertIn("changelog written", out)

    def test_show_marks_a_goal_with_no_history_as_empty(self):
        self.seed("ship the release")
        out = self.call("show", "release")
        self.assertIn("body: (none)", out)
        self.assertIn("(no notes yet)", out)

    def test_a_name_resolves_by_unique_substring(self):
        self.seed("ship the release", "clear the backlog")
        self.assertIn("'ship the release'", self.call("show", "release"))
        self.assertIn("paused 'clear the backlog'", self.call("pause", "backlog"))

    def test_an_ambiguous_substring_names_the_candidates(self):
        self.seed("ship the release", "review the release notes")
        out = self.call("show", "release")
        self.assertTrue(out.startswith("ERROR:"), out)
        self.assertIn("matches 2 goals", out)
        self.assertIn("ship the release", out)
        self.assertIn("review the release notes", out)

    def test_an_unknown_name_is_not_created_by_accident(self):
        self.seed("ship the release")
        out = self.call("pause", "ship the feature")
        self.assertTrue(out.startswith("ERROR: no standing goal matches"), out)
        self.assertEqual(self.store.list_goals()[0]["status"], "armed")

    def test_show_needs_a_name(self):
        self.seed("ship the release")
        self.assertTrue(self.call("show").startswith("ERROR: name the goal"))

    # -- pause / resume / done / drop --------------------------------------

    def test_pause_takes_the_goal_out_of_the_rotation(self):
        self.seed("ship the release")
        goal = self.store.list_goals()[0]
        out = self.call("pause", "ship the release")
        after = self.store.get_goal(goal["id"])
        self.assertEqual(after["status"], "paused")
        self.assertIsNone(after["next_check_at"])
        self.assertIn("paused 'ship the release'", out)
        self.assertEqual(self.store.due_goals(now=T0 + timedelta(days=1)), [])

    def test_resume_rearms_and_clears_the_stall_count(self):
        self.seed("ship the release", stop_condition="tagged")
        goal = self.store.list_goals()[0]
        for _ in range(sg.MAX_STALL_CHECKS):
            self.store.charge_check(goal["id"], steps=1, progress=False, now=T0)
        self.assertEqual(self.store.get_goal(goal["id"])["status"], "blocked")
        out = self.call("resume", "ship the release")
        after = self.store.get_goal(goal["id"])
        self.assertEqual(after["status"], "armed")
        self.assertEqual(after["stall"], 0)
        self.assertIsNotNone(after["next_check_at"])
        self.assertIn("stall count starts over", out)

    def test_done_closes_the_goal_by_hand(self):
        self.seed("ship the release")
        goal = self.store.list_goals()[0]
        out = self.call("done", "ship the release")
        closed = self.store.get_goal(goal["id"])
        self.assertEqual(closed["status"], "done")
        self.assertIsNotNone(closed["completed_at"])
        self.assertIn("closed by hand", closed["notes"][0])
        self.assertIn("closed 'ship the release'", out)

    def test_drop_deletes_the_record_and_says_it_is_final(self):
        self.seed("ship the release", body="get 3.1 out")
        out = self.call("drop", "release")
        self.assertEqual(self.store.list_goals(), [])
        self.assertIn("not recoverable", out)

    def test_a_closed_goal_can_be_reopened(self):
        # The store does not police transitions -- an operator may un-close a
        # commitment -- and reopening has to clear the completion stamp, because the
        # record invariant is that only a `done` goal carries one.
        self.seed("ship the release")
        goal = self.store.list_goals()[0]
        self.call("done", "release")
        self.assertIsNotNone(self.store.get_goal(goal["id"])["completed_at"])
        out = self.call("resume", "release")
        after = self.store.get_goal(goal["id"])
        self.assertEqual(after["status"], "armed")
        self.assertIsNone(after["completed_at"])
        self.assertIn("resumed 'ship the release'", out)

    # -- the envelope ------------------------------------------------------

    def test_an_unknown_action_is_refused_with_the_vocabulary(self):
        # Reached through the row, not the registry: `spec.validate` refuses an
        # action outside the enum first, so this message is the text-protocol's
        # answer rather than the native one.
        out = _spec().func({"action": "work", "input": "the backlog"})
        self.assertTrue(out.startswith("ERROR: unknown goals action"), out)
        for action in ACTIONS:
            self.assertIn(action, out)

    def test_the_registry_refuses_an_action_the_schema_does_not_list(self):
        # The envelope is checked before the dispatcher runs, so a made-up act gets
        # the schema back rather than a handler's prose. Both answers are errors.
        out = self.call("work", "the backlog")
        self.assertTrue(out.startswith("ERROR: Invalid input for goals"), out)
        for action in ACTIONS:
            self.assertIn(action, out)

    def test_the_row_accepts_an_action_in_any_case(self):
        self.seed("ship the release")
        self.assertIn("1 standing goal(s):",
                      _spec().func({"action": "LIST", "input": ""}))

    def test_a_missing_action_is_refused_by_the_envelope(self):
        # `required: ["action"]` is what catches a native call whose arguments were
        # dropped on the way here, which is the failure the `images` cluster shipped
        # with. The row refuses it too, for the text protocol's sake.
        out = agent._execute_tool_impl({"tool": CLUSTER, "input": "list"})
        self.assertTrue(out.startswith("ERROR: Invalid input for goals"), out)
        self.assertTrue(
            _spec().func({"input": "list"}).startswith("ERROR: unknown goals action"))

    def test_a_non_string_input_answers_with_text(self):
        # The schema says string. Whether the envelope is refused by validation or
        # by the resolver, a tool result is still a string, never a traceback.
        for value in ({"name": "ship"}, ["a", "b"], 7):
            with self.subTest(value=value):
                out = agent._execute_tool_impl({"tool": CLUSTER, "action": "show",
                                                "input": value})
                self.assertIsInstance(out, str)
                self.assertTrue(out.startswith("ERROR:"), out)

    def test_a_corrupt_store_answers_with_an_error(self):
        raw = {"version": sg.SCHEMA_VERSION, "goals": [{"name": "no id"}]}
        (self.dir / "standing_goals.json").write_text(json.dumps(raw),
                                                      encoding="utf-8")
        for action in ("list", "show", "add", "done"):
            with self.subTest(action=action):
                out = self.call(action, "whatever it is called")
                self.assertIsInstance(out, str)
                self.assertTrue(out.startswith("ERROR:"), out)

    def test_a_store_error_never_escapes_as_an_exception(self):
        for error in (sg.StandingGoalsError("unreadable record"),
                      ValueError("bad argument")):
            with self.subTest(error=type(error).__name__):
                with mock.patch.object(self.store, "list_goals",
                                       side_effect=error):
                    out = self.call("list")
                self.assertEqual(out, f"ERROR: {error}")


if __name__ == "__main__":
    unittest.main()
