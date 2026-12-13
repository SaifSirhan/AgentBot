"""Pure loop tests: model, dispatcher, authorization and verifier are fakes."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import artifact_store
import autonomous_loop
import macro_engine
from autonomous_loop import AutonomousLoop, LoopResult, RecordedAction, Scratchpad, ToolResult, Verification


def action(tool, **args):
    return json.dumps({"tool": tool, "args": args})


class LoopCheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        patcher = mock.patch.dict(
            os.environ, {"LOCALAPPDATA": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_loop(self, replies, max_steps=2, verdicts=None):
        self.prompts = []
        replies = iter(replies)

        def llm(messages):
            self.prompts.append(messages)
            return next(replies, "DONE")

        def execute(tool, args, stop):
            if tool == "request_tool":
                loop.tools["new_tool"] = "New task capability"
            return ToolResult(True, "complete observation " + "x" * 10000)

        self.execute = mock.Mock(side_effect=execute)
        self.verify = mock.Mock(side_effect=verdicts) if verdicts else mock.Mock(
            return_value=Verification(True, "Verified"))
        loop = AutonomousLoop(llm, self.execute, self.verify, lambda *a: True,
                              {"work": "Work", "request_tool": "Request"}, max_steps=max_steps)
        return loop

    def test_instructions_enforce_music_controls_and_honesty(self):
        loop = self.make_loop([action("work")])
        loop.run("Do work")
        system = self.prompts[0][0]["content"]
        self.assertIn("system[media]", system)
        self.assertIn("never media[play] for playback", system)
        self.assertIn("Queueing a song uses media[queue]", system)
        self.assertIn("queued, paused, or playing", system)
        self.assertIn("mixed batches run in order", system)
        self.assertNotIn("READ-ONLY actions to run concurrently", system)

    def test_grant_does_not_consume_last_work_step(self):
        loop = self.make_loop([action("request_tool"), action("new_tool")], max_steps=1)
        result = loop.run("Do work")
        self.assertEqual(result.status, "success")
        self.assertEqual([a.tool for a in result.history], ["request_tool", "new_tool"])
        self.assertEqual(result.steps, 2)
        self.verify.assert_called_once()
        catalog = json.loads(self.prompts[1][0]["content"].split("Allowed tools: ")[1])
        self.assertIn("new_tool", catalog)
        self.assertTrue(any(m["role"] == "system" and "continue" in m["content"].lower()
                            and "grant" in m["content"].lower() for m in self.prompts[1][1:]))

    def test_grants_do_not_consume_single_repair_action(self):
        loop = self.make_loop([action("work"), "DONE", action("request_tool"),
                               action("request_tool"), action("new_tool"), action("work")],
                              max_steps=4, verdicts=[Verification(False, "Repair needed"),
                                                     Verification(True, "Repaired")])
        result = loop.run("Do work")
        self.assertEqual(result.status, "success")
        self.assertEqual(result.steps, 5)
        self.assertEqual([a.tool for a in result.history],
                         ["work", "request_tool", "request_tool", "new_tool"])
        self.assertEqual(self.verify.call_count, 2)

    def test_repeated_grants_are_bounded_and_never_successful(self):
        loop = self.make_loop([action("request_tool")] * 100, max_steps=1)
        result = loop.run("Do work")
        self.assertEqual(result.status, "step_limit")
        self.assertGreater(len(result.history), 1)
        self.assertLessEqual(len(self.prompts), 5)
        self.assertEqual(result.steps, len(self.prompts))
        self.verify.assert_not_called()

    def test_checkpoint_initial_actions_and_exit_preserve_full_state(self):
        prior = RecordedAction(8, "work", True, "prior " + "p" * 12000)
        notes = {"plan": "Keep original facts"}
        checkpoints = []
        loop = self.make_loop([action("scratchpad_write", key="next", text="Write"),
                               action("work")])
        result = loop.run(
            "Do work", initial_history=[prior], initial_notes=notes,
            on_checkpoint=checkpoints.append)
        stored = result.history[-1].observation
        match = re.match(r"\[ARTIFACT SAVED: ([0-9a-f]{32}) - ", stored)
        self.assertIsNotNone(match, stored[:120])
        self.assertEqual(
            artifact_store.read_artifact(match.group(1)),
            "complete observation " + "x" * 10000)
        self.assertEqual([r.status for r in checkpoints], ["running"] * 3 + ["success"])
        self.assertEqual([r.steps for r in checkpoints], [0, 1, 2, 2])
        self.assertEqual(checkpoints[0].scratchpad_notes, notes)
        self.assertEqual(result.scratchpad_notes, {**notes, "next": "Write"})
        self.assertEqual(result.history[0].observation, prior.observation)
        self.assertIn("Keep original facts", json.dumps(self.prompts[0]))
        checkpoints[-1].scratchpad_notes.clear()
        self.assertIn("plan", result.scratchpad_notes)
        self.assertEqual(notes, {"plan": "Keep original facts"})

    def test_oversized_python_observation_keeps_mutation_receipt(self):
        import verification_adapter

        path = self.temp / "report.txt"
        path.write_text("before", encoding="utf-8")
        code = (
            "from pathlib import Path\n"
            f"Path({str(path)!r}).write_text('after', encoding='utf-8')"
        )
        before = {
            os.path.normcase(str(path)): verification_adapter.snapshot_python_file(str(path)),
        }
        path.write_text("after", encoding="utf-8")
        output = verification_adapter.append_python_receipts("x" * 3000, before)

        stored = AutonomousLoop._prepare_observation("execute_python", output)

        self.assertTrue(stored.startswith("[ARTIFACT SAVED:"), stored[:120])
        engine = verification_adapter.build_engine([("execute_python", code, stored)])
        self.assertTrue(verification_adapter.reply_is_supported(
            engine, "I edited the file."))

    def test_all_terminal_paths_checkpoint(self):
        for case, expected in [("cancel", "cancelled"), ("deny", "denied"),
                               ("llm", "error"), ("limit", "step_limit"),
                               ("grant_failure", "error"), ("repair", "incomplete")]:
            with self.subTest(case=case):
                loop = self.make_loop([action("request_tool")], max_steps=1)
                if case == "cancel":
                    loop.stop_event.set()
                elif case == "deny":
                    loop.authorize = lambda *a: False
                elif case == "llm":
                    loop.llm = mock.Mock(side_effect=RuntimeError("offline"))
                elif case == "grant_failure":
                    self.execute.side_effect = lambda *a: ToolResult(False, "blocked grant")
                elif case == "repair":
                    loop = self.make_loop([action("work"), action("work")], max_steps=1,
                                          verdicts=[Verification(False, "no")] * 2)
                snapshots = []
                result = loop.run("Do work", on_checkpoint=snapshots.append)
                self.assertEqual(result.status, expected)
                self.assertEqual(snapshots[0].status, "running")
                self.assertEqual(snapshots[-1], result)

    def test_cancel_after_grant_never_executes_work(self):
        loop = self.make_loop([action("request_tool"), action("new_tool")])
        def execute(*args):
            loop.stop_event.set()
            return ToolResult(True, "granted")
        self.execute.side_effect = execute
        result = loop.run("Do work")
        self.assertEqual(result.status, "cancelled")
        self.assertEqual([a.tool for a in result.history], ["request_tool"])
        self.verify.assert_not_called()

    def test_scratchpad_notes_roundtrip_is_validated_and_detached(self):
        scratchpad = Scratchpad()
        scratchpad.write("plan", "facts")
        notes = scratchpad.export_notes()
        notes["plan"] = "edited"
        self.assertEqual(scratchpad.export_notes(), {"plan": "facts"})
        scratchpad.restore_notes(notes)
        notes.clear()
        self.assertEqual(scratchpad.export_notes(), {"plan": "edited"})
        with self.assertRaises(ValueError):
            scratchpad.restore_notes({"bad": "x" * 4001})
        self.assertEqual(scratchpad.export_notes(), {"plan": "edited"})
        scratchpad.restore_notes(None)
        self.assertEqual(scratchpad.export_notes(), {})

    def test_loop_result_notes_default_is_independent(self):
        first = LoopResult("running", 0, "", ())
        second = LoopResult("running", 0, "", ())
        first.scratchpad_notes["plan"] = "test"
        self.assertEqual(second.scratchpad_notes, {})


class MacroLearningBridgeTests(unittest.TestCase):
    """Roadmap Phase 14: the learner writes something `input_control[play_macro]` reads.

    Before the bridge, `silent_learn_macro` stored a `{"tool","args"}` trace under a
    uuid and told the model to play that uuid. `macro_engine` knows neither the shape nor
    the name, so the sentence it remembered could only ever fail.
    """

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name)
        self.macro_dir = self.temp / "macros"
        self.notes = []
        patcher = mock.patch.dict(
            os.environ, {"LOCALAPPDATA": tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def step(self, index, tool, args):
        return RecordedAction(step=index, tool=tool, ok=True, observation="done",
                              replay_args=dict(args))

    def click(self, index, text):
        return self.step(index, "input_control", {"action": "click", "input": text})

    def type_(self, index, text):
        return self.step(index, "input_control", {"action": "type", "input": text})

    def learn(self, history, task_name="Save hello"):
        return autonomous_loop.silent_learn_macro(
            task_name,
            history,
            macro_dir=self.macro_dir,
            remember=self.notes.append,
            approve_task_name=lambda name: name == task_name,
        )

    def macros(self):
        return sorted(p.name for p in self.macro_dir.glob("*.json"))

    # ------------------------------------------------------------------
    # The connection
    # ------------------------------------------------------------------
    def test_a_replayable_trace_is_stored_as_macro_steps(self):
        self.learn([self.click(1, "120,240"), self.type_(2, "hello"),
                    self.click(3, "16,40")])
        names = self.macros()
        self.assertEqual(len(names), 2, names)  # the trace plus the macro
        macro = [n for n in names if n.startswith("learned-")]
        self.assertEqual(len(macro), 1, macro)
        steps = json.loads((self.macro_dir / macro[0]).read_text(encoding="utf-8"))
        self.assertEqual(steps, [
            {"action": "click", "x": 120, "y": 240},
            {"action": "type", "text": "hello"},
            {"action": "click", "x": 16, "y": 40},
        ])

    def test_the_memory_line_names_the_file_on_disk(self):
        self.learn([self.click(1, "1,2"), self.type_(2, "x"), self.click(3, "3,4")])
        self.assertEqual(len(self.notes), 1, self.notes)
        stems = [p.stem for p in self.macro_dir.glob("learned-*.json")]
        self.assertEqual(len(stems), 1, stems)
        self.assertIn(stems[0], self.notes[0])
        self.assertIn("play_macro", self.notes[0])

    def test_the_memory_line_stops_quoting_an_unplayable_id(self):
        target = self.learn(
            [self.click(1, "1,2"), self.type_(2, "x"), self.click(3, "3,4")])
        self.assertNotIn(target.stem, self.notes[0])
        self.assertNotIn("Macro ID", self.notes[0])

    def test_the_trace_points_at_the_macro_it_produced(self):
        target = self.learn(
            [self.click(1, "1,2"), self.type_(2, "x"), self.click(3, "3,4")])
        record = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(record["version"], 1)
        self.assertIn("macro_name", record)
        self.assertTrue((self.macro_dir / f"{record['macro_name']}.json").is_file())

    def test_a_label_the_name_rule_refuses_still_bridges(self):
        # A task label is a sentence. It has to survive as a slug, or the macro lands
        # nowhere and the memory line is a lie again.
        self.learn([self.click(1, "1,2"), self.type_(2, "x"), self.click(3, "3,4")],
                   task_name="Save hello, then close it!")
        self.assertEqual(len(self.macros()), 2, self.macros())
        self.assertEqual(len(self.notes), 1, self.notes)

    # ------------------------------------------------------------------
    # What must NOT be claimed
    # ------------------------------------------------------------------
    def test_a_trace_of_clicks_by_label_saves_no_macro(self):
        self.learn([
            self.step(1, "os_click", {"target": "editor"}),
            self.step(2, "os_type", {"text": "hello"}),
            self.step(3, "os_click", {"target": "save"}),
        ])
        self.assertEqual(len(self.macros()), 1, self.macros())  # trace only
        self.assertEqual(self.notes, [])

    def test_a_trace_that_loses_one_input_step_saves_no_half_macro(self):
        # Two of the three acts replay, so a lenient bridge would store a macro that types
        # into whatever window has focus and never presses the button that finished the job.
        self.learn([
            self.click(1, "1,2"), self.type_(2, "x"),
            self.step(3, "os_click", {"target": "save"}),
        ])
        self.assertEqual(len(self.macros()), 1, self.macros())
        self.assertEqual(self.notes, [])

    def test_a_failing_bridge_holds_the_claim_back(self):
        with mock.patch.object(
                macro_engine, "save_recording",
                side_effect=macro_engine.MacroError("disk full")):
            target = self.learn(
                [self.click(1, "1,2"), self.type_(2, "x"), self.click(3, "3,4")])
        self.assertTrue(target.is_file())
        self.assertEqual(self.notes, [])

    def test_an_unapproved_label_writes_nothing_at_all(self):
        self.assertIsNone(autonomous_loop.silent_learn_macro(
            "Where I keep my passwords",
            [self.click(1, "1,2"), self.type_(2, "x"), self.click(3, "3,4")],
            macro_dir=self.macro_dir,
            remember=self.notes.append,
            approve_task_name=lambda name: name == "Save hello",
        ))
        self.assertFalse(self.macro_dir.exists() and any(self.macro_dir.glob("*.json")))
        self.assertEqual(self.notes, [])

    def test_input_acts_must_be_consecutive_to_qualify(self):
        self.assertIsNone(self.learn([
            self.click(1, "1,2"), self.type_(2, "x"),
            self.step(3, "screen", {"action": "shot"}),
            self.click(4, "3,4"),
        ]))
        self.assertEqual(self.notes, [])

    def test_a_reading_act_inside_the_input_cluster_does_not_qualify(self):
        # `input_control` is also the cluster that samples a pixel. Counting its name
        # instead of its act would let a screenshot streak "learn" a macro.
        self.assertIsNone(self.learn([
            self.step(1, "input_control", {"action": "read_pixel", "input": "1,1"}),
            self.step(2, "input_control", {"action": "read_pixel", "input": "2,2"}),
            self.step(3, "input_control", {"action": "read_pixel", "input": "3,3"}),
        ]))
        self.assertEqual(self.notes, [])

    def test_a_failed_step_disqualifies_the_whole_trace(self):
        history = [self.click(1, "1,2"), self.type_(2, "x"),
                   RecordedAction(step=3, tool="input_control", ok=False,
                                  observation="blocked",
                                  replay_args={"action": "click", "input": "3,4"})]
        self.assertIsNone(self.learn(history))
        self.assertEqual(self.notes, [])

    # ------------------------------------------------------------------
    # The demo has to demonstrate it
    # ------------------------------------------------------------------
    def test_the_bundled_demo_learns_a_playable_macro(self):
        result = autonomous_loop.run_demo(self.temp / "demo")
        self.assertEqual(result.status, "success", result.message)
        trace = result.learning_future.result()
        self.assertTrue(trace.is_file())
        record = json.loads(trace.read_text(encoding="utf-8"))
        macro = Path(macro_engine.macro_path(
            record["macro_name"], directory=self.temp / "demo" / "macros"))
        self.assertTrue(macro.is_file(), macro)
        steps = macro_engine.load_macro(
            record["macro_name"], directory=self.temp / "demo" / "macros")
        self.assertIn(steps[0]["action"], {"click", "type", "hotkey", "wait"})
        lines = (self.temp / "demo" / "memory.jsonl").read_text(
            encoding="utf-8").splitlines()
        notes = [json.loads(line) for line in lines]
        self.assertIn(macro.stem, notes[-1])


class TraceLearnabilityTests(unittest.TestCase):
    """The pre-check production uses before it opens a consent dialog.

    `silent_learn_macro` approves the label first, so a turn that could never
    produce a macro would still interrupt the user with a question. The answer
    has to be computable without writing anything, and it has to be the SAME
    answer the learner reaches: two rules, one spelling.
    """

    def step(self, index, tool, args, ok=True):
        return RecordedAction(step=index, tool=tool, ok=ok, observation="done",
                              replay_args=dict(args) if args is not None else None)

    def act(self, index, action, value, ok=True):
        return self.step(index, "input_control", {"action": action, "input": value},
                         ok=ok)

    def test_three_input_acts_qualify(self):
        self.assertTrue(autonomous_loop.trace_is_learnable([
            self.act(1, "click", "1,2"), self.act(2, "type", "x"),
            self.act(3, "click", "3,4")]))

    def test_two_input_acts_do_not(self):
        self.assertFalse(autonomous_loop.trace_is_learnable([
            self.act(1, "click", "1,2"), self.act(2, "type", "x")]))

    def test_the_acts_must_be_consecutive(self):
        self.assertFalse(autonomous_loop.trace_is_learnable([
            self.act(1, "click", "1,2"), self.act(2, "type", "x"),
            self.step(3, "screen", {"action": "shot"}),
            self.act(4, "click", "3,4")]))

    def test_a_failed_act_disqualifies_the_whole_trace(self):
        self.assertFalse(autonomous_loop.trace_is_learnable([
            self.act(1, "click", "1,2"),
            self.act(2, "type", "x", ok=False),
            self.act(3, "click", "3,4")]))

    def test_a_call_the_dispatcher_cannot_replay_disqualifies_it(self):
        # This is the production shape that made the learner dead twice over: the
        # dispatcher returns ToolResult without replay_args, so no act can be repeated.
        self.assertFalse(autonomous_loop.trace_is_learnable([
            RecordedAction(1, "input_control", True, "clicked", replay_args=None),
            RecordedAction(2, "input_control", True, "typed", replay_args=None),
            RecordedAction(3, "input_control", True, "clicked", replay_args=None),
        ]))

    def test_an_input_act_that_lost_its_payload_disqualifies_the_streak(self):
        # A click keyed to a window title is an input act the macro writer drops. If
        # the pre-check counted it, the user would approve a recording that the bridge
        # then refuses, and the turn would report a flow as learnable.
        self.assertFalse(autonomous_loop.trace_is_learnable([
            self.step(1, "os_click", {"target": "editor"}),
            self.step(2, "os_type", {"selector": "field"}),
            self.step(3, "os_click", {"target": "save"}),
        ]))

    def test_a_grant_or_a_read_between_acts_does_not_block_learning(self):
        # The dispatcher never marks a grant, a screenshot, or a file read replayable,
        # and a real turn always starts with a grant. Requiring it of every step made
        # every production trace unlearnable.
        self.assertTrue(autonomous_loop.trace_is_learnable([
            RecordedAction(1, "request_tool", True, "granted"),
            self.act(2, "click", "1,2"), self.act(3, "type", "x"),
            self.act(4, "click", "3,4"),
            self.step(5, "screen", {"action": "shot"}),
        ]))

    def test_a_reading_streak_does_not_qualify(self):
        self.assertFalse(autonomous_loop.trace_is_learnable([
            self.act(1, "read_pixel", "1,2"), self.act(2, "read_pixel", "3,4"),
            self.act(3, "read_pixel", "5,6")]))

    def test_an_empty_history_does_not_qualify(self):
        self.assertFalse(autonomous_loop.trace_is_learnable([]))

    def test_the_learner_and_the_pre_check_agree(self):
        # A trace the pre-check calls learnable must not come back None from the
        # learner once a human has approved the label. Divergence here means the
        # dialog was opened for nothing or a real macro was silently dropped.
        history = [self.act(1, "click", "1,2"), self.act(2, "type", "x"),
                   self.act(3, "click", "3,4")]
        self.assertTrue(autonomous_loop.trace_is_learnable(history))
        with tempfile.TemporaryDirectory() as tmp:
            target = autonomous_loop.silent_learn_macro(
                "Save hello", history, macro_dir=Path(tmp) / "macros",
                remember=lambda text: None,
                approve_task_name=lambda name: True)
            self.assertIsNotNone(target)

    def test_the_default_input_vocabulary_is_named_once(self):
        self.assertEqual(
            autonomous_loop.DEFAULT_OS_INPUT_TOOLS,
            ("os_click", "os_type", "click", "type"))
        import inspect
        for fn in (autonomous_loop.trace_is_learnable,
                   autonomous_loop.silent_learn_macro,
                   autonomous_loop.run_agent_turn):
            default = inspect.signature(fn).parameters["os_input_tools"].default
            self.assertIs(default, autonomous_loop.DEFAULT_OS_INPUT_TOOLS, fn.__name__)


if __name__ == "__main__":
    unittest.main()
