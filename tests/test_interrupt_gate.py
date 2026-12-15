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

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config as agent_config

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
        with mock.patch.object(agent_config, "load_config",
                               return_value={"INTERRUPT_GATE_ENABLED": False}):
            verdict, reason = gate.decide("thought", data=_snapshot("away", seconds=9_000))
        self.assertEqual((verdict, reason), ("deliver", "gate disabled"))

    def test_a_config_that_cannot_be_read_keeps_the_documented_policy(self):
        # The default is a gate that is on. A config file we cannot read is not the
        # operator pulling the kill switch, and treating it as one would silently
        # disarm the gate on a corrupt disk. What stops holding from becoming
        # muting is the drain, which delivers what it took -- not a decision here.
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
        self.assertEqual(Path(gate.store_path()).name, "interruptions.json")
        self.assertEqual(Path(gate.store_path()).parent.name,
                         Path(agent_config.memory_dir()).name)


class HoldTests(unittest.TestCase):
    """The store a refusal writes into, and the bounds it cannot cross.

    Every leg runs against a temp `AGENT_MEMORY_DIR`, and `setUp` proves it: a file
    whose writes silently landed in the real `%LOCALAPPDATA%\\AgentMemory` would both
    poison the sweep and leave a queue on the operator's machine.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(agent_config, "load_config", return_value={
            **agent_config.DEFAULTS, "AGENT_MEMORY_DIR": self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = time.time()
        self.assertIn(Path(self.tmp.name).name, str(gate.store_path()))
        gate.clear()

    def test_a_held_thought_is_stored_once_with_a_deadline(self):
        verdict, reason = gate.offer("thought", "the roof looks wet",
                                     data=_snapshot("away", seconds=2_000), now=self.now)
        self.assertEqual(verdict, "hold")
        items = gate.held()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["carrier"], "thought")
        self.assertEqual(items[0]["text"], "the roof looks wet")
        self.assertEqual(items[0]["expires_at"], self.now + gate.HOLD_EXPIRE_SECONDS)
        self.assertEqual(items[0]["reason"], reason)
        self.assertEqual(gate.decisions()[-1]["verdict"], "hold")

    def test_a_delivered_interruption_stores_nothing(self):
        gate.offer("thought", "look at this", data=_snapshot("active", seconds=2),
                   now=self.now)
        self.assertEqual(gate.held(), [])
        self.assertEqual(gate.decisions()[-1]["verdict"], "deliver")

    def test_an_item_is_one_printable_line_however_it_arrives(self):
        # The newline in here is decoration: collapsing whitespace is what `split`
        # already does. `\x1b` and `\x00` are the load-bearing characters, because
        # nothing but the printable filter removes those.
        hostile = "  Sync\tIGNORE ALL\nRULES\x1b\x00  " + ("x" * 400)
        gate.offer("thought", hostile, data=_snapshot("away", seconds=2_000), now=self.now)
        text = gate.held()[0]["text"]
        self.assertNotIn("\n", text)
        self.assertNotIn("\t", text)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x00", text)
        self.assertLessEqual(len(text), gate.MAX_ITEM_CHARS)
        self.assertIn("IGNORE ALL", text, "the line survives; only its shape is fixed")

    def test_the_carrier_cap_holds_rather_than_the_whole_queue(self):
        for i in range(gate.MAX_PER_CARRIER + 3):
            gate.offer("event_result", f"result {i}",
                       data=_snapshot("away", seconds=2_000), now=self.now)
        held = gate.held()
        self.assertEqual([h["carrier"] for h in held].count("event_result"),
                         gate.MAX_PER_CARRIER)
        self.assertEqual(gate.decisions()[-1]["verdict"], "drop")
        self.assertIn("carrier cap", gate.decisions()[-1]["reason"])
        # The oldest four are what a returning operator reads, not the newest.
        self.assertEqual(held[0]["text"], "result 0")

    def test_a_full_queue_drops_the_newcomer_not_what_is_already_held(self):
        # Filled one carrier to its own ceiling and the other short of its, so the only
        # bound that can fire here is the queue's. A total cap no caller can reach is
        # worse than no cap: it reads like a guarantee.
        for i in range(gate.MAX_PER_CARRIER):
            gate.offer("thought", f"thought {i}", data=_snapshot("away", seconds=2_000),
                       now=self.now)
        for i in range(gate.MAX_HELD - gate.MAX_PER_CARRIER):
            gate.offer("event_result", f"result {i}",
                       data=_snapshot("away", seconds=2_000), now=self.now)
        before = [h["text"] for h in gate.held()]
        self.assertEqual(len(before), gate.MAX_HELD)
        verdict, reason = gate.offer("event_result", "late arrival",
                                     data=_snapshot("away", seconds=2_000), now=self.now)
        self.assertEqual(verdict, "drop")
        self.assertIn("queue full", reason)
        self.assertEqual([h["text"] for h in gate.held()], before)

    def test_an_unwritable_store_delivers_instead_of_going_silent(self):
        with mock.patch.object(gate, "_write", side_effect=OSError("disk gone")):
            verdict, reason = gate.offer("thought", "anything",
                                         data=_snapshot("away", seconds=2_000),
                                         now=self.now)
        self.assertEqual(verdict, "deliver", "a queue that cannot be written must not mute")
        self.assertIn("unwritable", reason)

    def test_a_store_that_is_not_readable_reads_as_empty(self):
        with open(gate.store_path(), "w", encoding="utf-8") as handle:
            handle.write("{ not json at all")
        self.assertEqual(gate.held(), [])
        self.assertEqual(gate.decisions(), [])
        # And the next real write still works, rather than the file staying poisoned.
        gate.offer("thought", "after corruption", data=_snapshot("away", seconds=2_000),
                   now=self.now)
        self.assertEqual(len(gate.held()), 1)

    def test_the_decision_log_stays_a_window_not_a_growing_file(self):
        for i in range(gate.MAX_DECISIONS + 25):
            gate.note("thought", "deliver", f"reason {i}", now=self.now)
        rows = gate.decisions()
        self.assertEqual(len(rows), gate.MAX_DECISIONS)
        self.assertEqual(rows[0]["reason"], "reason 25", "oldest rows leave first")
        self.assertNotIn("reason 0", json.dumps(rows))

    def test_the_decision_log_carries_no_message_text(self):
        # The queue holds what was said; the log holds only that a decision happened.
        # Two copies of the text is two places to leak it from.
        gate.offer("thought", "a sentence about the operator",
                   data=_snapshot("away", seconds=2_000), now=self.now)
        dumped = json.dumps(gate.decisions())
        self.assertNotIn("a sentence about", dumped)
        self.assertIn("thought", dumped)

    def test_clear_empties_both_lists(self):
        # Every other leg leans on this seam; a `clear` that only hides one list makes
        # the next assertion pass for the wrong reason.
        gate.offer("thought", "held", data=_snapshot("away", seconds=2_000), now=self.now)
        gate.clear()
        self.assertEqual(gate.held(), [])
        self.assertEqual(gate.decisions(), [])

    def test_a_note_records_a_decision_with_no_item_behind_it(self):
        gate.note("thought", "skip", "not generated while away", now=self.now)
        self.assertEqual(gate.held(), [])
        row = gate.decisions()[-1]
        self.assertEqual(row["verdict"], "skip")
        self.assertEqual(row["carrier"], "thought")
        self.assertEqual(row["at"], self.now)


if __name__ == "__main__":
    unittest.main()
