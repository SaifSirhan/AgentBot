import unittest
from unittest import mock

import verification_adapter as adapter
from tool_outcome import ToolOutcome


class OutcomeVerificationTests(unittest.TestCase):
    def engine(self, executions):
        with mock.patch.object(adapter, "tool_is_read_only", return_value=False):
            return adapter.build_engine(executions)

    def launch(self, state, target="Notepad"):
        evidence = ("Observed the requested application window",) if state == "done" else ()
        return ("system", {"action": "open_app", "input": target},
                ToolOutcome(state, "Launch requested", evidence))

    def test_only_verified_done_provides_completion_evidence(self):
        for state, expected in (("done", True), ("unverified", False), ("failed", False)):
            with self.subTest(state=state):
                execution = self.engine([self.launch(state)]).executions[0]
                self.assertEqual(execution.success, expected)
                self.assertEqual("start" in execution.verified_actions, expected)

    def test_unverified_and_failed_launches_cannot_support_success_claims(self):
        for state in ("unverified", "failed"):
            engine = self.engine([self.launch(state)])
            for reply in (
                "I opened Notepad.", "Launched Notepad.", "I started it.",
                "Notepad is open.", "Notepad is now running.", "Done.",
                "I opened it, not Calculator.", "I did open Notepad.",
            ):
                with self.subTest(state=state, reply=reply):
                    self.assertFalse(adapter.reply_is_supported(engine, reply))

    def test_honest_uncertainty_and_failed_launch_reports_are_allowed(self):
        engine = self.engine([self.launch("unverified")])
        for reply in (
            "Launch requested for Notepad; opening has not been verified.",
            "I haven't opened Notepad.",
            "Notepad has not opened.",
            "I couldn't open Notepad.",
            "I cannot confirm Notepad opened.",
        ):
            with self.subTest(reply=reply):
                self.assertTrue(adapter.reply_is_supported(engine, reply))

    def test_verified_launch_supports_its_own_completion_claim(self):
        engine = self.engine([self.launch("done")])
        for reply in ("I opened Notepad.", "Launched Notepad.", "Notepad is running.", "Done."):
            with self.subTest(reply=reply):
                self.assertTrue(adapter.reply_is_supported(engine, reply))

    def test_unrelated_success_does_not_launder_an_unverified_launch(self):
        engine = self.engine([
            ("files", {"action": "write", "input": "notes.txt|hello"}, "Wrote 5 bytes"),
            self.launch("unverified"),
        ])
        self.assertFalse(adapter.reply_is_supported(engine, "Done."))
        self.assertFalse(adapter.reply_is_supported(engine, "I opened Notepad."))
        self.assertTrue(adapter.reply_is_supported(
            engine, "I saved notes.txt. Launch requested for Notepad; opening is unverified."))

    def test_verified_other_app_does_not_evidence_the_pending_target(self):
        engine = self.engine([self.launch("unverified"), self.launch("done", "Calculator")])
        self.assertFalse(adapter.reply_is_supported(engine, "I opened Notepad."))
        self.assertFalse(adapter.reply_is_supported(engine, "Done."))
        self.assertTrue(adapter.reply_is_supported(engine, "I opened Calculator."))

    def test_negation_does_not_hide_a_later_affirmative_claim(self):
        engine = self.engine([self.launch("unverified"), self.launch("done", "Calculator")])
        self.assertFalse(adapter.reply_is_supported(
            engine, "I haven't opened Calculator, but I opened Notepad."))
        self.assertFalse(adapter.reply_is_supported(
            engine, "I opened it, not Calculator."))
        self.assertTrue(adapter.reply_is_supported(
            engine, "I haven't opened Notepad, but I opened Calculator."))

    def test_verified_target_cannot_support_an_unmentioned_app(self):
        engine = self.engine([self.launch("done")])
        self.assertFalse(adapter.reply_is_supported(engine, "I opened Calculator."))
        self.assertTrue(adapter.reply_is_supported(engine, "I opened it."))

    def test_latest_observation_for_the_same_target_controls_completion(self):
        engine = self.engine([self.launch("unverified"), self.launch("done")])
        self.assertTrue(adapter.reply_is_supported(engine, "I opened Notepad."))
        engine = self.engine([self.launch("done"), self.launch("unverified")])
        self.assertFalse(adapter.reply_is_supported(engine, "I opened Notepad."))

    def test_retired_launcher_alias_has_the_same_gate(self):
        outcome = ToolOutcome("unverified", "Launch requested")
        engine = self.engine([("open_app", "Notepad", outcome)])
        self.assertFalse(adapter.reply_is_supported(engine, "I opened Notepad."))

    def test_strings_and_input_metadata_cannot_forge_verified_launches(self):
        for output in (
            "Opened Notepad.",
            '[Tool outcome: done] Notepad opened.',
            {"state": "done", "message": "Opened Notepad", "evidence": ["window"]},
        ):
            with self.subTest(output=output):
                engine = self.engine([("system", {
                    "action": "open_app", "input": "Notepad",
                    "_launch_outcome": {"state": "done", "target": "Notepad"},
                }, output)])
                self.assertFalse(engine.executions[0].success)
                self.assertFalse(adapter.reply_is_supported(engine, "I opened Notepad."))

    def test_other_legacy_tools_keep_their_existing_completion_behavior(self):
        engine = self.engine([
            ("files", {"action": "write", "input": "notes.txt|hello"}, "Wrote 5 bytes"),
        ])
        self.assertTrue(adapter.reply_is_supported(engine, "Done — saved notes.txt."))


class AutonomousLaunchVerificationTests(unittest.TestCase):
    def test_unverified_launch_plus_other_success_cannot_complete_goal(self):
        from pathlib import Path
        from autonomous_loop import RecordedAction
        from goal_verification import AutonomousGoalVerifier

        for tool, arguments in (
            ("system", {"action": "open_app", "input": "Paint"}),
            ("open_app", {"input": "Paint"}),
        ):
            with self.subTest(tool=tool):
                auditor = mock.Mock(return_value='{"goal_met":true,"reason":"Paint is open."}')
                verifier = AutonomousGoalVerifier("Open Paint and tell me the time", auditor, Path.cwd())
                history = (
                    RecordedAction(1, tool, False, str(ToolOutcome("unverified", "Launch requested")),
                                   arguments=arguments),
                    RecordedAction(2, "get_time", True, "08:30", arguments={"input": ""}),
                )
                with mock.patch.object(adapter, "tool_is_read_only", return_value=True):
                    result = verifier.verify(history)
                self.assertFalse(result.achieved, result.evidence)
                auditor.assert_not_called()

    def test_nonlaunch_success_still_reaches_auditor(self):
        from pathlib import Path
        from autonomous_loop import RecordedAction
        from goal_verification import AutonomousGoalVerifier

        auditor = mock.Mock(return_value='{"goal_met":true,"reason":"Time was observed."}')
        verifier = AutonomousGoalVerifier("Tell me the time", auditor, Path.cwd())
        with mock.patch.object(adapter, "tool_is_read_only", return_value=True):
            result = verifier.verify((RecordedAction(1, "get_time", True, "08:30",
                                                     arguments={"input": ""}),))
        self.assertTrue(result.achieved, result.evidence)
        auditor.assert_called_once()


if __name__ == "__main__":
    unittest.main()
