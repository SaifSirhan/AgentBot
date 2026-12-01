"""Model-facing destructive tools cannot approve themselves.

docs/AGENTBOT_CAPABILITY_ROADMAP.md section 7.3: a tool call carrying a
model-written 'confirm' is rejected, and the action runs only after a real
human answer through kali_bus. A run with no listener (CLI, headless) denies.

Run: python -m unittest tests.test_approval_gate -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import kali_bus
import telegram_user


class _ApprovalCase(unittest.TestCase):
    def tearDown(self):
        kali_bus.unregister()

    def _answer(self, answer):
        plans = []
        kali_bus.register(lambda plan, timeout: plans.append(plan) or answer)
        return plans


class MoveFilesGateTests(_ApprovalCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.src = os.path.join(self._tmp.name, "src")
        self.dest = os.path.join(self._tmp.name, "dest")
        os.makedirs(self.src)
        with open(os.path.join(self.src, "spm report.txt"), "w") as handle:
            handle.write("x")

    def tearDown(self):
        super().tearDown()
        self._tmp.cleanup()

    def _call(self, token):
        return agent.move_files_tool(f"{self.src}|spm|{self.dest}|{token}")

    def _moved(self):
        return os.path.exists(os.path.join(self.dest, "spm report.txt"))

    def test_model_written_confirm_is_rejected_and_nothing_moves(self):
        result = self._call("confirm")
        self.assertTrue(result.startswith("ERROR"))
        self.assertIn("execute", result)
        self.assertFalse(self._moved())

    def test_execute_without_a_listener_is_denied(self):
        kali_bus.unregister()
        result = self._call("execute")
        self.assertIn("not approved", result.lower())
        self.assertFalse(self._moved())

    def test_execute_runs_only_after_approval(self):
        plans = self._answer(True)
        result = self._call("execute")
        self.assertTrue(self._moved())
        self.assertIn("Moved", result)
        self.assertEqual(plans[0]["kind"], "files")
        self.assertIn("spm", plans[0]["objective"])

    def test_denied_execute_moves_nothing(self):
        self._answer(False)
        result = self._call("execute")
        self.assertIn("not approved", result.lower())
        self.assertFalse(self._moved())

    def test_preview_teaches_execute_not_self_confirm(self):
        result = agent.move_files_tool(f"{self.src}|spm|{self.dest}")
        self.assertIn("PREVIEW", result)
        self.assertIn("|execute", result)
        self.assertIn("asked to approve", result)
        self.assertNotIn("|confirm", result)
        self.assertFalse(self._moved())


class TelegramDeleteGateTests(_ApprovalCase):
    def test_confirm_token_is_rejected_without_calling_delete(self):
        with mock.patch.object(telegram_user, "delete_tool") as delete:
            result = agent.telegram_user_delete("JEE|hello|confirm")
        delete.assert_not_called()
        self.assertTrue(result.startswith("ERROR"))
        self.assertIn("execute", result)

    def test_execute_without_a_listener_is_denied(self):
        kali_bus.unregister()
        with mock.patch.object(telegram_user, "delete_tool") as delete:
            result = agent.telegram_user_delete("JEE|hello|execute")
        delete.assert_not_called()
        self.assertIn("not approved", result.lower())

    def test_execute_deletes_only_after_approval(self):
        plans = self._answer(True)
        with mock.patch.object(telegram_user, "delete_tool",
                               return_value="Deleted 1 message.") as delete:
            result = agent.telegram_user_delete("JEE|hello|execute")
        delete.assert_called_once_with("JEE|hello|confirm")
        self.assertEqual(result, "Deleted 1 message.")
        self.assertEqual(plans[0]["kind"], "telegram")

    def test_preview_never_teaches_confirm(self):
        preview = ("PREVIEW: will delete\n"
                   "To confirm: telegram_user_delete('JEE|hello|confirm')")
        with mock.patch.object(telegram_user, "delete_tool",
                               return_value=preview):
            result = agent.telegram_user_delete("JEE|hello")
        self.assertIn("|execute", result)
        self.assertNotIn("|confirm", result)


class PowerGateTests(_ApprovalCase):
    def test_confirm_token_never_reaches_the_os(self):
        with mock.patch.object(agent.subprocess, "Popen") as popen:
            down = agent.shutdown_pc("confirm")
            again = agent.restart_pc("confirm")
        popen.assert_not_called()
        self.assertTrue(down.startswith("ERROR"))
        self.assertTrue(again.startswith("ERROR"))

    def test_shutdown_without_a_listener_is_denied(self):
        kali_bus.unregister()
        with mock.patch.object(agent.subprocess, "Popen") as popen:
            result = agent.shutdown_pc("")
        popen.assert_not_called()
        self.assertIn("not approved", result.lower())

    def test_shutdown_runs_after_approval(self):
        plans = self._answer(True)
        with mock.patch.object(agent.subprocess, "Popen") as popen:
            result = agent.shutdown_pc("")
        popen.assert_called_once()
        self.assertIn("Shutting down", result)
        self.assertEqual(plans[0]["kind"], "system")

    def test_restart_denied_leaves_the_pc_alone(self):
        self._answer(False)
        with mock.patch.object(agent.subprocess, "Popen") as popen:
            result = agent.restart_pc("")
        popen.assert_not_called()
        self.assertIn("not approved", result.lower())


class ActionApprovalRenderingTests(unittest.TestCase):
    def tearDown(self):
        kali_bus.unregister()

    def test_action_plans_render_their_actions(self):
        text = kali_bus.format_approval({
            "kind": "files",
            "objective": "Move matching files",
            "steps": [{"argv": ["move", "src", "spm", "dest"]}],
        })
        self.assertIn("Kestrel action approval", text)
        self.assertIn("Actions:", text)
        self.assertIn("move src spm dest", text)

    def test_a_plan_without_kind_still_renders_as_kali(self):
        self.assertIn("Kali lab task", kali_bus.format_approval(
            {"objective": "scan"}))

    def test_request_action_approval_is_deny_by_default(self):
        kali_bus.unregister()
        self.assertFalse(kali_bus.request_action_approval(
            "Move it", [["move", "a"]], kind="files"))

    def test_request_action_approval_carries_the_plan(self):
        seen = []
        kali_bus.register(lambda plan, timeout: seen.append(plan) or True)
        self.assertTrue(kali_bus.request_action_approval(
            "Move it", [["move", "a"]], kind="files"))
        self.assertEqual(seen[0]["kind"], "files")
        self.assertEqual(seen[0]["steps"][0]["argv"], ["move", "a"])


if __name__ == "__main__":
    unittest.main()
