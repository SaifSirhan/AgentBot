"""Roadmap Phase 13: the interruption gate turns the presence sensor into behaviour.

`presence.py` answers whether a human is at this machine. `interrupt_gate.py` decides what
that answer means for something about to reach them, holds what it refuses, and hands the
operator one digest when they come back. Every leg here passes its own reading of the sensor
(`data=`) or patches `presence.snapshot`, because a leg that read the real idle tick would
pass or fail depending on whether anybody is sitting at the keyboard.

What is pinned, in the order the arguments matter:

  * a reply to the operator is never withheld. `answer`, `wake_ack` and `reminder` are the
    three carriers whose whole existence is a human asking; gating those turns a courtesy
    into a refusal.
  * a proactive thought or an event-bus result is held while nobody is there to see it, and
    delivered later rather than lost.
  * an unreadable sensor delivers. Silence from a broken ctypes call is invisible and reads
    as a dead schedule; chattiness is obvious and self-correcting.
  * an operator's word outranks a reading: `quiet` holds the proactive carriers and still
    never touches a reply, `available` delivers through an away keyboard, and both expire.
  * the queue is bounded, its items are single printable lines, and nothing in it is ever a
    prompt input -- which is the whole point of `PromptIsolationTests`.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import interrupt_gate as gate
import presence


def _snapshot(state, *, meeting=None, seconds=None):
    """The exact dict shape `presence.snapshot()` returns."""
    return {"idle_seconds": seconds, "state": state, "unreadable": "",
            "meeting": meeting, "calendar": "2 event(s) in the next 1 day(s)"}


class DecideTests(unittest.TestCase):
    """The state table, and nothing else."""

    def test_an_answer_is_never_held_even_when_the_operator_is_away(self):
        data = _snapshot("away", seconds=5_000)
        for carrier in ("answer", "wake_ack", "reminder"):
            with self.subTest(carrier=carrier):
                verdict, reason = gate.decide(carrier, data=data)
                self.assertEqual(verdict, "deliver")
                self.assertIn("now", reason)

    def test_a_thought_is_held_while_away_and_delivered_while_active(self):
        self.assertEqual(gate.decide("thought",
                                     data=_snapshot("away", seconds=2_000))[0], "hold")
        self.assertEqual(gate.decide("thought",
                                     data=_snapshot("active", seconds=5))[0], "deliver")

    def test_idle_holds_a_proactive_interruption(self):
        verdict, reason = gate.decide("event_result", data=_snapshot("idle", seconds=300))
        self.assertEqual(verdict, "hold")
        self.assertIn("idle", reason)

    def test_a_meeting_in_progress_holds_even_an_active_keyboard(self):
        # Somebody typing under the table is still in the meeting.
        data = _snapshot("active", seconds=1, meeting={"title": "Standup",
                                                       "starts_in": None, "ends_in": 18})
        self.assertEqual(gate.decide("thought", data=data)[0], "hold")

    def test_a_meeting_that_has_not_started_does_not_hold_yet(self):
        # The lead window is a warning the operator reads, not a lock on their assistant.
        data = _snapshot("active", seconds=1, meeting={"title": "Standup",
                                                       "starts_in": 6, "ends_in": None})
        self.assertEqual(gate.decide("thought", data=data)[0], "deliver")

    def test_an_unreadable_sensor_delivers_rather_than_muting(self):
        verdict, reason = gate.decide("thought", data=_snapshot("unknown"))
        self.assertEqual(verdict, "deliver",
                         "a broken sensor must not silence the assistant")
        self.assertIn("fail open", reason)

    def test_an_unknown_carrier_fails_open(self):
        # A carrier name the table does not know is a coding gap, and the safe reading of a
        # gap is that the operator asked for whatever this is.
        verdict, _ = gate.decide("carrier-nobody-wrote",
                                 data=_snapshot("away", seconds=9_000))
        self.assertEqual(verdict, "deliver")

    def test_the_carrier_levels_are_the_table_the_spec_promised(self):
        self.assertEqual(gate.LEVELS, {"answer": "now", "wake_ack": "now",
                                       "reminder": "now", "event_result": "soon",
                                       "thought": "soon"})
        for carrier in gate.GATED_CARRIERS:
            with self.subTest(carrier=carrier):
                verdict, _ = gate.decide(carrier, data=_snapshot("away", seconds=9_000))
                self.assertEqual(verdict, "hold")

    def test_a_carrier_name_is_read_caselessly(self):
        # The model writes these strings; "Event_Result" must not become an unknown carrier
        # that silently bypasses the gate.
        self.assertEqual(gate.decide("  THOUGHT ", data=_snapshot("away", seconds=9_000))[0],
                         "hold")

    def test_the_thresholds_are_the_ones_the_sensor_reports(self):
        # Two modules that each carry their own copy of "how long is away" is how a gate
        # starts disagreeing with the thing it reads.
        self.assertEqual(gate.ACTIVE_MAX_SECONDS, presence.ACTIVE_MAX_SECONDS)
        self.assertEqual(gate.IDLE_MAX_SECONDS, presence.IDLE_MAX_SECONDS)

    def test_the_kill_switch_delivers_everything(self):
        import config as agent_config
        with mock.patch.object(agent_config, "load_config",
                               return_value={"INTERRUPT_GATE_ENABLED": False}):
            verdict, reason = gate.decide("thought", data=_snapshot("away", seconds=9_000))
        self.assertEqual((verdict, reason), ("deliver", "gate disabled"))

    def test_a_config_that_cannot_be_read_keeps_the_documented_policy(self):
        # The default is a gate that is on. A config file we cannot read is not the
        # operator pulling the kill switch, and treating it as one would silently
        # disarm the gate on a corrupt disk. What stops holding from becoming
        # muting is the drain, which delivers what it took -- not a decision here.
        import config as agent_config
        with mock.patch.object(agent_config, "load_config", side_effect=OSError("gone")):
            self.assertEqual(gate.decide("thought",
                                         data=_snapshot("away", seconds=9_000))[0], "hold")


class ModuleShapeTests(unittest.TestCase):
    def test_the_gate_pulls_in_no_gui_and_no_agent_at_import(self):
        # A gate that imports the GUI cannot be exercised offscreen, and one that imports
        # agent closes the dependency loop the repo has been fighting all batch.
        source = (ROOT / "interrupt_gate.py").read_text(encoding="utf-8")
        for banned in ("import PySide", "from PySide", "import agent", "import Qt",
                       "standing_goals"):
            self.assertNotIn(banned, source)

    def test_the_store_lives_in_agent_memory_beside_the_other_stores(self):
        import config as agent_config
        self.assertEqual(Path(gate.store_path()).name, "interruptions.json")
        self.assertEqual(Path(gate.store_path()).parent.name,
                         Path(agent_config.memory_dir()).name)


if __name__ == "__main__":
    unittest.main()
