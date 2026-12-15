"""Phase 15 GUI half: a heartbeat fire runs a pass off the paint thread, one at a time.

The nightly seam has a twin here because the goal clock has the same shape: a cron row
whose payload is a sentinel, not a prompt. What it protects:

* a heartbeat fire never becomes an agent turn -- a clock must not spend metered
  context, and `run_goal_heartbeat` is stubbed in every leg that starts a pass;
* the pass leaves the GUI thread -- the widget's own `threading` binding is replaced
  with a synchronous stand-in, so a leg proves the hand-off without a live worker
  holding the turn lock behind the assertion;
* only one pass is in flight at a fire, and a deferred or failed pass says so rather
  than going quiet;
* boot only edits the schedule when the operator actually has an armed goal, and the
  cron file it would edit is never this test's to touch.

No provider, no desktop input, no real store, no real cron jobs: the goal store is a
temp file and `ensure_heartbeat_job` is stubbed.
"""

from contextlib import ExitStack
import os
import sys
import tempfile
import threading as real_threading
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config


class SyncThread:
    """A `threading.Thread` stand-in that runs its target on the calling thread."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None, name=None):
        self.target = target
        self.args = args
        self.kwargs = kwargs or {}
        self.daemon = daemon
        self.name = name
        self.starts = 0

    def start(self):
        self.starts += 1
        if self.target is not None:
            self.target(*self.args, **self.kwargs)


class GoalHeartbeatSeamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        import agent_gui_qt as g
        cls.g = g
        import agent
        cls.agent = agent
        import standing_goals
        cls.sg = standing_goals

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # A real AgentWindow must not reach the live AgentMemory directory.
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = self.g.AgentWindow(
            task_ledger_path=Path(temporary.name) / "task_ledger.json")
        self.addCleanup(self.window.deleteLater)

        # Only the GUI module's own binding is replaced; the rest of the process
        # keeps the real Thread, and `Lock` stays available for the guard.
        self.spawned = []

        def make_thread(**kwargs):
            thread = SyncThread(**kwargs)
            self.spawned.append(thread)
            return thread

        patcher = mock.patch.object(self.g, "threading", types.SimpleNamespace(
            Thread=make_thread, Lock=real_threading.Lock))
        patcher.start()
        self.addCleanup(patcher.stop)

        self.store = self.sg.StandingGoals(
            path=Path(temporary.name) / "standing_goals.json")
        patcher = mock.patch.object(self.sg, "default_store",
                                    return_value=self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.job = mock.Mock(return_value="scheduled[job-7]")
        patcher = mock.patch.object(self.sg, "ensure_heartbeat_job", self.job)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.shown = []
        # The notice is read as its text rather than as a widget: `SystemMessage` builds
        # a QLabel, and this seam's contract is the line it puts inside it.
        patcher = mock.patch.object(self.g, "SystemMessage",
                                    side_effect=lambda text: text)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(self.window.chat, "add_message",
                                    side_effect=self._record_message)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.beat = mock.Mock(return_value=[])
        patcher = mock.patch.object(self.agent, "run_goal_heartbeat", self.beat)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _record_message(self, message):
        self.shown.append(str(message))

    def add_goal(self, name="ship the release"):
        return self.store.add_goal(name, "cut the tag", stop_condition="tag pushed")

    # ------------------------------------------------------------------ boot

    def test_boot_claims_the_row_only_for_an_armed_goal(self):
        self.window.start_goal_heartbeat_boot()
        self.job.assert_not_called()
        self.assertEqual(self.shown, [], "an unused feature must not surface a line")

        self.add_goal()
        self.window.start_goal_heartbeat_boot()
        self.job.assert_called_once()
        self.beat.assert_not_called()

    def test_boot_reports_the_row_it_claimed(self):
        self.add_goal()
        with mock.patch("builtins.print") as out:
            self.window.start_goal_heartbeat_boot()

        lines = [call.args[0] for call in out.call_args_list]
        self.assertTrue(any(line.startswith("[goals] heartbeat: scheduled[job-7]")
                            for line in lines), lines)

    def test_boot_never_works_a_goal(self):
        self.add_goal()
        self.window.start_goal_heartbeat_boot()
        self.beat.assert_not_called()
        self.assertEqual(self.store.list_goals()[0]["spent"]["checks"], 0)

    def test_a_broken_goals_module_cannot_stop_the_boot(self):
        self.window.start_goal_heartbeat_boot()   # must not raise
        with mock.patch.dict(sys.modules, {"standing_goals": None}):
            self.window.start_goal_heartbeat_boot()
        self.job.assert_not_called()

    def test_startup_knocks_once_and_a_failure_cannot_stop_the_app(self):
        # The call site is the other half of the seam: an unguarded raise from the goal
        # boot would take the scheduler, the tray and the event bus down with it.
        starters = ("_start_event_bus", "_setup_global_hotkey", "start_nightly_boot",
                    "start_motion", "_start_tray", "_start_background_preload",
                    "_start_telegram_doc_service", "_start_continuous_if_configured",
                    "_start_spontaneous_thoughts", "_start_wake_word_service")
        with ExitStack() as stack:
            for name in starters:
                stack.enter_context(mock.patch.object(self.window, name))
            stack.enter_context(mock.patch.object(self.g.scheduler, "start_scheduler"))
            stack.enter_context(mock.patch.object(
                self.window._capability_health_refresh, "request"))
            with mock.patch.object(self.window, "start_goal_heartbeat_boot") as boot:
                self.window.start_services()
                boot.assert_called_once_with()
            with mock.patch.object(self.window, "start_goal_heartbeat_boot",
                                   side_effect=RuntimeError("no store")):
                self.window.start_services()   # must not raise

    # -------------------------------------------------------------- sentinel

    def test_the_sentinel_is_a_clock_not_a_prompt(self):
        sentinel = self.sg.SENTINEL
        self.assertTrue(self.window._is_goal_heartbeat_sentinel(sentinel))
        self.assertTrue(self.window._is_goal_heartbeat_sentinel(f"  {sentinel}  "))
        self.assertFalse(self.window._is_goal_heartbeat_sentinel("REMINDER: pay rent"))
        self.assertFalse(self.window._is_goal_heartbeat_sentinel(""))
        self.assertFalse(self.window._is_goal_heartbeat_sentinel(None))
        with mock.patch.dict(sys.modules, {"standing_goals": None}):
            self.assertTrue(self.window._is_goal_heartbeat_sentinel(sentinel),
                            "an unreadable module must refuse, not spend a turn")

    def test_a_heartbeat_fire_never_reaches_an_agent_turn(self):
        with mock.patch.object(self.window, "_start_goal_heartbeat") as beat, \
             mock.patch.object(self.window, "_start_agent_turn") as turn, \
             mock.patch.object(self.window, "_queue_scheduled") as queue:
            self.window._on_scheduled_trigger(self.sg.SENTINEL)

        beat.assert_called_once_with()
        turn.assert_not_called()
        queue.assert_not_called()

    def test_an_ordinary_cron_row_still_runs_its_turn(self):
        self.window._processing = True
        with mock.patch.object(self.window, "_start_goal_heartbeat") as beat, \
             mock.patch.object(self.window, "_queue_scheduled") as queue, \
             mock.patch.object(self.window.chat, "add_message"):
            self.window._on_scheduled_trigger("check the download folder")

        beat.assert_not_called()
        queue.assert_called_once_with("check the download folder")

    # ------------------------------------------------------------ one pass

    def test_a_fire_runs_the_pass_off_the_calling_slot(self):
        self.window._start_goal_heartbeat()

        self.assertEqual(len(self.spawned), 1)
        self.assertEqual(self.spawned[0].name, "goal-heartbeat")
        self.assertTrue(self.spawned[0].daemon)
        self.beat.assert_called_once()
        self.assertFalse(self.window._goal_beat_running,
                         "the guard must be released when the pass ends")
        self.assertEqual(self.shown, [])

    def test_the_pass_reports_through_the_signal(self):
        self.window._start_goal_heartbeat()

        on_event = self.beat.call_args.kwargs["on_event"]
        on_event("goal 'ship the release' stepped: ran the tests")
        on_event("goal 'ship the release' is complete")
        self.assertEqual(len(self.shown), 2)
        self.assertTrue(all(line.startswith("[goals] ") for line in self.shown),
                        self.shown)
        self.assertIn("is complete", self.shown[1])

    def test_two_fires_one_after_the_other_both_run(self):
        self.window._start_goal_heartbeat()
        self.window._start_goal_heartbeat()
        self.assertEqual(self.beat.call_count, 2)

    def test_a_fire_while_a_pass_is_in_flight_is_skipped(self):
        # A worker holds the flag for the length of its pass; a second cron fire has to
        # walk away rather than queue a second pass behind it.
        self.window._goal_beat_running = True
        with mock.patch("builtins.print") as out:
            self.window._start_goal_heartbeat()

        self.beat.assert_not_called()
        self.assertEqual(self.spawned, [])
        self.assertTrue(self.window._goal_beat_running,
                        "a skipped fire must not release a slot it never took")
        self.assertTrue(any("skipped" in call.args[0] for call in out.call_args_list))

    def test_a_deferred_pass_stays_quiet(self):
        self.beat.return_value = None
        self.window._start_goal_heartbeat()
        self.assertEqual(self.shown, [], "a busy machine has nothing to say")
        self.assertFalse(self.window._goal_beat_running)

    def test_a_failed_pass_says_so_instead_of_staying_silent(self):
        self.beat.side_effect = RuntimeError("no provider configured")
        self.window._start_goal_heartbeat()

        self.assertEqual(len(self.shown), 1)
        self.assertIn("[goals] the check did not run: no provider configured",
                      self.shown[0])
        self.assertFalse(self.window._goal_beat_running,
                         "a failed pass must free the slot for the next fire")

    def test_a_deferred_fire_does_not_wedge_the_slot(self):
        # `run_goal_heartbeat` is allowed to answer None while an ordinary turn holds the
        # lock. The GUI must not retry in a loop or stay busy: it waits for the next fire.
        answers = iter([None, []])
        self.beat.side_effect = lambda **kwargs: next(answers)
        self.window._start_goal_heartbeat()
        self.window._start_goal_heartbeat()

        self.assertEqual(self.beat.call_count, 2)
        self.assertFalse(self.window._goal_beat_running)
        self.assertEqual(self.shown, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
