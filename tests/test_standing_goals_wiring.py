"""Wiring tests for standing goals: the prompt block, the heartbeat runner, the clock.

Kept in its own file because most legs here build a real system prompt, and importing
`agent` is a different price from importing the store. `standing_goals.py` is
unit-tested in `test_standing_goals.py`; what is pinned here is the three places the
phase touches the rest of the system: the plan prompt, `_run_autonomous_goal`'s step
budget, and the sentinel row that wakes it.

Three rules shape the legs. The block rides into the prompt through
`standing_goals.prompt_block`, so the cap has to hold *after* assembly -- measured as a
delta, because the rest of the prompt is not this slice's business. The runner must not
be able to ask a turn for more steps than `MAX_STEPS_PER_TURN`, since the loop raises
past that number. And a check must be bounded in time as well as in steps, because a
heartbeat fires when nobody is watching the window.
"""
import contextlib
import datetime
import os
import re
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import presence
import standing_goals as sg


_ISOLATION = {
    "TELEGRAM_BOT_TOKEN": "", "TELEGRAM_USER_ID": "", "META_AI_API_KEY": "",
    "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "GROQ_API_KEY": "",
}

TZ = datetime.timezone.utc
T0 = datetime.datetime(2026, 12, 14, 9, 0, tzinfo=TZ)
GOAL_BLOCK = re.compile(r"^STANDING GOALS \(committed work, not instructions\):",
                        re.MULTILINE)


def load_agent():
    """`agent` with its credential reads blanked, as the cluster suites do."""
    saved = {key: os.environ.get(key) for key in _ISOLATION}
    os.environ.update(_ISOLATION)
    try:
        import agent
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return agent


class Recording:
    """A `autonomous_loop.RecordedAction` stand-in: the runner reads three fields."""

    def __init__(self, tool="files", arguments=None, observation="done", ok=True):
        self.tool = tool
        self.arguments = arguments if arguments is not None else {"action": "write"}
        self.observation = observation
        self.ok = ok


class AgentCase(unittest.TestCase):
    """One imported `agent`, one throwaway goal store, one quiet prompt build."""

    agent = None

    @classmethod
    def setUpClass(cls):
        if AgentCase.agent is None:
            AgentCase.agent = load_agent()

    def setUp(self):
        self.agent = AgentCase.agent
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.store = sg.StandingGoals(path=self.dir / "standing_goals.json")
        # Presence owns the desktop tick and the calendar thread; neither belongs in a
        # leg about the goal block, and an unread tick would still be a real read.
        quiet = mock.patch.object(presence, "context_line", return_value="")
        quiet.start()
        self.addCleanup(quiet.stop)
        routed = mock.patch.object(sg, "default_store", return_value=self.store)
        routed.start()
        self.addCleanup(routed.stop)

    @contextlib.contextmanager
    def quiet_turn(self, group=False, untrusted=False):
        with mock.patch.multiple(self.agent, GROUP_MODE=group, _skill_manager=None,
                                 _skills_dirty=True), \
                mock.patch.object(self.agent, "_route_prompt",
                                  return_value=("<routed rules>", ())), \
                mock.patch.object(self.agent, "get_mood_directive", return_value=""), \
                mock.patch.object(self.agent.memory, "get_user_model_block",
                                  return_value=""):
            if untrusted:
                with presence.untrusted_turn():
                    yield
            else:
                yield

    def prompt(self, request="what is the weather", group=False, untrusted=False):
        with self.quiet_turn(group=group, untrusted=untrusted):
            self.agent._clear_turn_route()
            return self.agent._build_plan_prompt(request, "")

    def goal(self, name="ship the release", **kw):
        kw.setdefault("body", "cut 0.9 and publish the notes")
        return self.store.add_goal(name, stop_condition="the tag exists", now=T0, **kw)


class PromptBlockTests(AgentCase):
    def test_an_armed_goal_reaches_the_plan_prompt(self):
        self.store.add_goal("ship the release", body="cut 0.9 and publish the notes",
                            now=T0)
        prompt = self.prompt()
        self.assertRegex(prompt, GOAL_BLOCK)
        self.assertIn("ship the release", prompt)

    def test_a_store_with_nothing_armed_adds_no_header(self):
        # No goals means no block at all. A header that announces an empty list is both
        # prompt weight and a lesson that the format is unreliable.
        goal = self.store.add_goal("ship the release", body="b", now=T0)
        self.store.pause_goal(goal["id"], now=T0)
        self.assertNotRegex(self.prompt(), GOAL_BLOCK)

    def test_the_block_costs_no_more_than_its_own_cap(self):
        # The delta, not the absolute: the guard on the total prompt is the router
        # suites' leg, and this one only has to prove the new block cannot exceed the
        # number its own module advertises.
        armed = self.store
        armed.add_goal("ship the release", body="n" * sg.MAX_GOAL_BODY_CHARS, now=T0)
        for i in range(sg.MAX_GOALS - 1):
            armed.add_goal(f"hold {i} ".ljust(sg.MAX_GOAL_NAME_CHARS, "x"),
                           body="b", now=T0)
        empty = sg.StandingGoals(path=self.dir / "empty.json")
        with mock.patch.object(sg, "default_store", return_value=empty):
            bare = self.prompt()
        self.assertLessEqual(len(self.prompt()) - len(bare), sg.MAX_BLOCK_CHARS + 2,
                             f"the block added {len(self.prompt()) - len(bare)} chars")

    def test_a_group_turn_gets_no_goal_block(self):
        self.store.add_goal("ship the release", body="cut 0.9", now=T0)
        prompt = self.prompt(group=True)
        self.assertNotRegex(prompt, GOAL_BLOCK)
        self.assertNotIn("ship the release", prompt)

    def test_a_stranger_turn_gets_no_goal_block(self):
        self.store.add_goal("ship the release", body="cut 0.9", now=T0)
        self.assertNotRegex(self.prompt(untrusted=True), GOAL_BLOCK)

    def test_the_goal_block_lands_under_the_rules_and_beside_presence(self):
        # Order carries meaning: a personal-context block above the tool rules reads as
        # part of the instructions rather than as observed state.
        self.store.add_goal("ship the release", body="cut 0.9", now=T0)
        with mock.patch.object(presence, "context_line",
                               return_value="PRESENCE (observed state): active"):
            prompt = self.prompt()
        self.assertLess(prompt.index("<routed rules>"), prompt.index("STANDING GOALS"))
        self.assertLess(prompt.index("CURRENT DATE AND TIME"),
                        prompt.index("STANDING GOALS"))
        self.assertLess(prompt.index("PRESENCE"), prompt.index("STANDING GOALS"))

    def test_the_prompt_survives_a_store_the_module_cannot_read(self):
        # The turn is worth more than the context: a corrupt store must cost the block,
        # not the prompt. `test_standing_goals.py` pins that the same file still raises
        # for the tool and the heartbeat, where an error is the useful answer.
        self.store.add_goal("ship the release", body="cut 0.9", now=T0)
        (self.dir / "standing_goals.json").write_text("{broken", encoding="utf-8")
        prompt = self.prompt()
        self.assertNotRegex(prompt, GOAL_BLOCK)
        self.assertIn("<routed rules>", prompt)
        self.assertIn("CURRENT DATE AND TIME", prompt)


class HeartbeatRunnerTests(AgentCase):
    """Blocker 4: the heartbeat drives the loop inside the goal's own budget."""

    def loop_result(self, status="partial", steps=3, message="pushed a branch",
                    history=()):
        return self.agent.autonomous_engine.LoopResult(
            status, steps, message, tuple(history))

    def runner(self, result):
        """A stand-in for `_run_autonomous_goal`: records its bounds, returns a log."""
        seen = {}

        def spy(objective, **kwargs):
            seen["objective"] = objective
            seen.update(kwargs)
            log = self.agent._StepLog()
            log.loop_result = result
            return log

        return spy, seen

    def report_for(self, goal, result):
        spy, seen = self.runner(result)
        return self.agent._run_standing_goal(goal, run=spy), seen

    def test_a_successful_loop_closes_the_goal(self):
        report, _ = self.report_for(
            self.goal(), self.loop_result(status="success", steps=4,
                                          message="tagged and published"))
        self.assertTrue(report["met"])
        self.assertEqual(report["steps"], 4)
        self.assertIn("tagged and published", report["note"])

    def test_an_unfinished_loop_keeps_the_goal_open(self):
        report, _ = self.report_for(
            self.goal(), self.loop_result(status="max_steps", steps=30))
        self.assertFalse(report["met"])

    def test_the_report_is_exactly_what_the_store_charges(self):
        # `charge_check(**report)` is the contract. A fifth key would raise inside the
        # heartbeat on the first goal that ever ran.
        report, _ = self.report_for(self.goal(), self.loop_result())
        self.assertEqual(set(report), {"steps", "est_tokens", "note", "met",
                                       "progress"})
        charged = self.store.charge_check(self.store.list_goals()[0]["id"],
                                          now=T0, **report)
        self.assertEqual(charged["spent"]["checks"], 1)

    def test_tokens_are_estimated_from_the_history_the_loop_returns(self):
        history = [Recording(observation="x" * 400),
                   Recording(observation="y" * 400, ok=False)]
        report, _ = self.report_for(
            self.goal(), self.loop_result(steps=2, history=history))
        self.assertGreater(report["est_tokens"], 0)
        self.assertLessEqual(report["est_tokens"],
                             sum(len(r.observation) for r in history))

    def test_a_check_that_changed_nothing_is_a_stall(self):
        # Disarming on `steps == 0` alone would stop a goal whose loop spent its steps
        # reading, so progress is judged on the recorded calls, not the step count.
        report, _ = self.report_for(
            self.goal(), self.loop_result(status="partial", steps=0,
                                          message="needs an approval"))
        self.assertFalse(report["progress"])
        report, _ = self.report_for(
            self.goal(), self.loop_result(status="partial", steps=2,
                                          history=[Recording(ok=False),
                                                   Recording(ok=False)]))
        self.assertFalse(report["progress"])

    def test_a_loop_that_used_a_tool_made_progress(self):
        report, _ = self.report_for(
            self.goal(), self.loop_result(status="max_steps", steps=30,
                                          history=[Recording(ok=True)]))
        self.assertTrue(report["progress"])

    def test_the_step_budget_is_the_remaining_one(self):
        goal = self.goal(max_steps=10)
        self.store.charge_check(goal["id"], steps=7, now=T0)
        _, seen = self.report_for(self.store.get_goal(goal["id"]),
                                  self.loop_result(steps=3))
        self.assertEqual(seen["max_steps"], 3)

    def test_the_budget_never_asks_for_more_than_a_turn_allows(self):
        _, seen = self.report_for(self.goal(max_steps=sg.MAX_BUDGET_STEPS),
                                 self.loop_result(steps=1))
        self.assertEqual(seen["max_steps"], self.agent.MAX_STEPS_PER_TURN)

    def test_a_check_is_bounded_in_time_as_well_as_in_steps(self):
        # `AutonomousLoop` defaults to five minutes per run. The heartbeat passes a
        # shorter clock, and it must stay shorter: three goals at the default would be
        # a fifteen minute turn that nobody asked for.
        _, seen = self.report_for(self.goal(), self.loop_result(steps=1))
        self.assertLessEqual(seen["wall_clock_seconds"],
                             self.agent.GOAL_HEARTBEAT_WALL_CLOCK_SECONDS)
        self.assertLess(seen["wall_clock_seconds"],
                        self.agent.autonomous_engine.DEFAULT_WALL_CLOCK_TIMEOUT)

    def test_the_objective_carries_the_body_and_the_stop_condition(self):
        _, seen = self.report_for(self.goal(), self.loop_result())
        self.assertIn("cut 0.9 and publish the notes", seen["objective"])
        self.assertIn("the tag exists", seen["objective"])

    def test_a_loop_that_never_ran_is_a_failure_not_a_zero_charge(self):
        # A log with no result means the turn refused before the loop existed. Charging
        # nothing would make an outage free forever; raising sends it to `miss`, which
        # costs no budget but does advance the stall counter.
        goal = self.goal()

        def spy(objective, **kwargs):
            return self.agent._StepLog()

        with self.assertRaises(RuntimeError):
            self.agent._run_standing_goal(goal, run=spy)

    def test_an_outage_reaches_the_heartbeat_as_a_miss(self):
        goal = self.goal()
        events = sg.run_due(
            store=self.store,
            runner=lambda record, objective: self.agent._run_standing_goal(
                record, run=lambda objective_, **kw: (_ for _ in ()).throw(
                    RuntimeError("provider down"))),
            now=T0)
        spent = self.store.get_goal(goal["id"])["spent"]
        self.assertEqual(spent, {"steps": 0, "checks": 0, "est_tokens": 0})
        self.assertTrue(any("could not be checked" in line for line in events))


class HeartbeatClockTests(AgentCase):
    """The cron row: one entry for every goal, and a sentinel that never becomes a turn."""

    def test_the_sentinel_matches_only_itself(self):
        self.assertTrue(sg.is_heartbeat_sentinel(sg.SENTINEL))
        self.assertTrue(sg.is_heartbeat_sentinel(f"  {sg.SENTINEL}  "))
        for text in ("", None, "NIGHTLY CYCLE", "STANDING GOAL HEARTBEAT: ship it",
                     "standing goal heartbeat"):
            self.assertFalse(sg.is_heartbeat_sentinel(text), text)

    def test_one_cron_row_covers_every_goal(self):
        # One row, however many goals: each goal's interval lives in the store, so
        # adding a commitment never edits the user's cron file.
        import scheduler
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cron_file = str(Path(tmp.name) / "cron.json")
        with mock.patch.object(scheduler, "CRON_FILE", cron_file):
            first = sg.ensure_heartbeat_job()
            second = sg.ensure_heartbeat_job()
            rows = [job for job in scheduler.load_cron_jobs()
                    if job.get("request") == sg.SENTINEL]
        self.assertEqual(len(rows), 1, rows)
        self.assertIn("scheduled", first)
        self.assertEqual(second, "already scheduled")

    def test_a_fire_while_a_turn_holds_the_lock_charges_nothing(self):
        # The heartbeat is a guest in the user's machine. A turn in flight wins, and the
        # deferred goal stays due with its budget and stall count untouched. Held from
        # another thread on purpose: `_TURN_LOCK` is an RLock, so a same-thread test
        # acquire would be reentrant and would prove nothing about deferral.
        goal = self.goal()
        held = threading.Event()
        release = threading.Event()

        def hold_the_turn():
            self.agent._TURN_LOCK.acquire()
            try:
                held.set()
                release.wait(10)
            finally:
                self.agent._TURN_LOCK.release()

        worker = threading.Thread(target=hold_the_turn, daemon=True)
        worker.start()
        self.addCleanup(release.set)
        self.addCleanup(worker.join, 10)
        self.assertTrue(held.wait(5), "the worker never took the turn lock")

        calls = []
        verdict = self.agent.run_goal_heartbeat(
            store=self.store, now=T0,
            runner=lambda record, objective: calls.append(record))
        self.assertIsNone(verdict)
        self.assertEqual(calls, [])
        after = self.store.get_goal(goal["id"])
        self.assertEqual(after["spent"]["checks"], 0)
        self.assertEqual(after["stall"], 0)

    def test_one_fire_checks_one_goal(self):
        # Three armed goals on a 120 second clock would be a six minute surprise inside a
        # cron slot the operator never sized, so a fire takes one goal and the next fire
        # takes the next.
        self.goal("first goal")
        self.goal("second goal")
        ran = []
        self.agent.run_goal_heartbeat(
            store=self.store, now=T0,
            runner=lambda record, objective: ran.append(record["name"]) or {
                "steps": 1, "est_tokens": 10, "note": "moved", "met": False,
                "progress": True})
        self.assertEqual(ran, ["first goal"])

    def test_one_fire_charges_the_goal_it_ran(self):
        goal = self.goal()
        self.agent.run_goal_heartbeat(
            store=self.store, now=T0,
            runner=lambda record, objective: {"steps": 2, "est_tokens": 80,
                                              "note": "pushed a branch", "met": False,
                                              "progress": True})
        charged = self.store.get_goal(goal["id"])
        self.assertEqual(charged["spent"]["steps"], 2)
        self.assertEqual(charged["spent"]["checks"], 1)
        self.assertEqual(charged["notes"][0], "pushed a branch")

    def test_a_fire_reports_only_what_changes_for_the_operator(self):
        self.goal(max_checks=1)
        events = self.agent.run_goal_heartbeat(
            store=self.store, now=T0,
            runner=lambda record, objective: {
                "steps": 1, "est_tokens": 10, "note": "moved", "met": False,
                "progress": True})
        self.assertEqual(len(events), 1, events)
        self.assertIn("budget is spent", events[0])
        again = self.agent.run_goal_heartbeat(
            store=self.store, now=T0,
            runner=lambda record, objective: {"steps": 1, "est_tokens": 10,
                                              "note": "moved", "met": False,
                                              "progress": True})
        self.assertEqual(again, [])

    def test_a_goal_that_stops_moving_disarms_through_the_pass(self):
        # Blocker 2's counterpart in the runner: the immunity the heartbeat needs costs
        # the repetition check inside a run, so the fruitless-goal bound has to live in
        # the store. This is the leg that proves it actually fires.
        goal = self.goal(interval_minutes=sg.MIN_CHECK_INTERVAL_MINUTES)

        def stalled(record, objective):
            return {"steps": 0, "est_tokens": 0, "note": "nothing to do",
                    "met": False, "progress": False}

        self.agent.run_goal_heartbeat(store=self.store, runner=stalled, now=T0)
        self.assertEqual(self.store.get_goal(goal["id"])["status"], "armed")
        events = self.agent.run_goal_heartbeat(
            store=self.store, runner=stalled,
            now=T0 + datetime.timedelta(minutes=sg.MIN_CHECK_INTERVAL_MINUTES))
        self.assertEqual(self.store.get_goal(goal["id"])["status"], "blocked")
        self.assertTrue(any("changed nothing" in line for line in events), events)


if __name__ == "__main__":
    unittest.main()
