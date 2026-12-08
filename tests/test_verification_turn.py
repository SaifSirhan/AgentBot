"""Turn-loop tests for verification-engine enforcement.

Run: python -m unittest tests.test_verification_turn -v
"""
import hashlib
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent
import python_sandbox


def final_message(step_log):
    for line in reversed(step_log or []):
        if line.startswith("Action: chat(") and "-> Result: " in line:
            text = line.split("-> Result: ", 1)[-1]
            return text[4:] if text.startswith("AI: ") else text
        if line.startswith("Done:"):
            return line[5:].strip()
    return None


class VerificationTurnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original_local = os.environ["LOCALAPPDATA"]
        suite = "verification_turn"
        repository = os.path.normcase(str(Path(__file__).resolve().parents[1]))
        repository_hash = hashlib.sha256(repository.encode("utf-8")).hexdigest()
        cls.state_path = (Path(original_local) / "KestrelTestFixtures"
                          / repository_hash / suite / "sandbox-state.json")
        identity = os.path.normcase(str(cls.state_path.resolve())) + "|" + suite
        cls.profile_name = ("Kestrel.PythonSandbox.Tests."
                            + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32])
        cls.sandbox_temp = None
        cls.sandbox_stack = ExitStack()
        # Class cleanup also runs after partial setup failure.
        cls.addClassCleanup(cls._cleanup_sandbox)
        cls.sandbox_temp = tempfile.TemporaryDirectory()
        cls.sandbox_stack.callback(cls.sandbox_temp.cleanup)
        roots = Path(cls.sandbox_temp.name) / "roots"
        roots.mkdir()
        cls.sandbox_env = mock.patch.dict(os.environ, {
            "LOCALAPPDATA": str(Path(cls.sandbox_temp.name) / "local"),
            "PYTHON_SANDBOX_ROOTS": str(roots),
        })
        cls.sandbox_stack.enter_context(cls.sandbox_env)
        cls.identity_patch = mock.patch.object(
            python_sandbox, "_profile_identity",
            return_value=(cls.profile_name, "S-1-test", str(cls.state_path)))
        cls.sandbox_stack.enter_context(cls.identity_patch)
        import config
        cls.config_patch = mock.patch.object(
            config, "CONFIG_PATH", str(Path(cls.sandbox_temp.name) / "config.json"))
        cls.memory_patch = mock.patch.object(
            config, "memory_dir", return_value=str(Path(cls.sandbox_temp.name) / "memory"))
        cls.sandbox_stack.enter_context(cls.config_patch)
        cls.sandbox_stack.enter_context(cls.memory_patch)

    @classmethod
    def _cleanup_sandbox(cls):
        try:
            if (os.name == "nt" and cls.sandbox_temp is not None
                    and cls.state_path.exists()):
                sid = python_sandbox._ensure_profile(cls.profile_name, str(cls.state_path))
                python_sandbox._configure_access(
                    sid, [], [], str(cls.state_path), cls.sandbox_temp.name)
            # Keep the ledger, even when empty; never fabricate missing state.
        finally:
            cls.sandbox_stack.close()

    def setUp(self):
        agent.reset_python_failures()
        patches = [
            mock.patch("rag_tool.search_documents", return_value=""),
            mock.patch.object(agent, "_generate_skill_from_turn", return_value=""),
            mock.patch.object(agent, "ask_llm_direct",
                              return_value="I couldn't verify that."),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_turn(self, steps, execute=None):
        sequence = iter(steps)
        calls = []

        def fake_planner(_input, _context):
            action, error = next(sequence)
            calls.append(action)
            return action, error

        execute = execute or (lambda action: f"AI: {action.get('input', '')}")
        with mock.patch.object(agent, "get_valid_action", side_effect=fake_planner), \
                mock.patch.object(agent, "execute_tool", side_effect=execute):
            step_log = agent._run_agent_turn_impl("do the thing", [])
        return step_log, calls

    def test_unverified_launch_blocks_normal_and_queued_completion(self):
        from tool_outcome import ToolOutcome

        honest = "Launch requested for Paint; opening has not been verified."
        for queued in (False, True):
            with self.subTest(queued=queued):
                delivered = []

                def execute(action):
                    if action["tool"] == "system":
                        return ToolOutcome("unverified", honest)
                    delivered.append(action["input"])
                    return "AI: " + action["input"]

                launch = {"tool": "system", "action": "open_app", "input": "Paint"}
                claim = {"tool": "chat", "input": "I opened Paint."}
                if queued:
                    launch["_queued_actions"] = [claim]
                steps = [(launch, None)]
                if not queued:
                    steps.append((claim, None))
                steps.append(({"tool": "chat", "input": honest}, None))
                log, _ = self.run_turn(steps, execute)
                self.assertEqual(final_message(log), honest)
                self.assertFalse(any("-> Result: AI: I opened Paint." in line for line in log))
                if queued:
                    self.assertNotIn("I opened Paint.", delivered)
                    self.assertNotIn("System: " + agent.verification_adapter.RETRY_MESSAGE, log)
                else:
                    self.assertIn("System: " + agent.verification_adapter.RETRY_MESSAGE, log)

    def test_chat_without_tools_is_not_sent_to_the_verifier(self):
        """A turn that ran no tool is conversation, not a task claim."""
        step_log, calls = self.run_turn([
            ({"tool": "chat", "input": "I translated the logs."}, None),
        ])
        self.assertEqual(len(calls), 1)
        self.assertNotIn(
            "System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(final_message(step_log), "I translated the logs.")

    def test_verified_claim_is_sent_without_retry(self):
        def execute(action):
            if action["tool"] == "write_file":
                return "Wrote 12 bytes"
            return f"AI: {action['input']}"

        step_log, calls = self.run_turn([
            ({"tool": "write_file", "input": "notes.txt|hello"}, None),
            ({"tool": "chat", "input": "Done — saved notes.txt."}, None),
        ], execute=execute)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(final_message(step_log), "Done — saved notes.txt.")

    def test_cluster_action_reaches_the_verifier_from_the_turn_loop(self):
        """`screen(save)` keeps its verb beside `input`; the ledger must see it.

        The loop records the display input, and for a cluster call that is the
        query text, not the action. Dropping the verb makes every write claim
        from a collapsed tool unverifiable.
        """
        def execute(action):
            if action["tool"] == "screen":
                return (r"Screenshot saved: C:\Users\USER\Downloads"
                        r"\screenshot_20261201_201655.png")
            return f"AI: {action['input']}"

        step_log, calls = self.run_turn([
            ({"tool": "screen", "action": "save", "input": ""}, None),
            ({"tool": "chat",
              "input": "I saved the screenshot to your Downloads folder."}, None),
            ({"tool": "chat", "input": "never reached"}, None),
        ], execute=execute)
        self.assertEqual(len(calls), 2)
        self.assertNotIn(
            "System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(
            final_message(step_log),
            "I saved the screenshot to your Downloads folder.")

    def test_cluster_capture_action_evidences_its_file(self):
        """`screen(screenshot)` writes a PNG and reports its path.

        The flat name `screenshot_background` had no evidence entry either, so
        this gap predates the collapse: a truthful "I saved a screenshot" turn
        was answered with "you did not actually run the tool".
        """
        def execute(action):
            if action["tool"] == "screen":
                return ("Screenshot saved: C:\\Users\\USER\\AppData\\Local"
                        "\\Kestrel\\AgentMemory\\screenshots\\screen_x.png\n"
                        "Image: 1920x1080 pixels\nVISION:\na desktop")
            return f"AI: {action['input']}"

        step_log, calls = self.run_turn([
            ({"tool": "screen", "action": "screenshot", "input": "Notepad"}, None),
            ({"tool": "chat", "input": "I saved a screenshot of Notepad."}, None),
            ({"tool": "chat", "input": "never reached"}, None),
        ], execute=execute)
        self.assertEqual(len(calls), 2)
        self.assertNotIn(
            "System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(final_message(step_log),
                         "I saved a screenshot of Notepad.")

    def test_cluster_read_action_cannot_support_a_sibling_write_claim(self):
        """Guard: the fix must stay per-action, not per-tool.

        A blanket `screen` evidence entry would let screen(read) prove a save.
        Passes before and after the caller fix; it kills the wrong fix.
        """
        def execute(action):
            if action["tool"] == "screen":
                return "Text visible on screen:\nNotepad"
            return f"AI: {action['input']}"

        step_log, _ = self.run_turn([
            ({"tool": "screen", "action": "read", "input": ""}, None),
            ({"tool": "chat", "input": "I saved the screenshot."}, None),
            ({"tool": "chat", "input": "I only read the screen."}, None),
        ], execute=execute)
        self.assertIn(
            "System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(final_message(step_log), "I only read the screen.")

    def test_python_file_edit_claim_is_accepted_with_receipt(self):
        with tempfile.TemporaryDirectory(prefix="python_turn_") as directory, \
                mock.patch.dict(os.environ, {"PYTHON_SANDBOX_ROOTS": directory}):
            path = Path(directory) / "report.txt"
            path.write_text("before", encoding="utf-8")
            code = (
                "from pathlib import Path\n"
                f"Path({str(path)!r}).write_text('after', encoding='utf-8')"
            )
            output = agent.execute_python(code)

            def execute(action):
                if action["tool"] == "execute_python":
                    return output
                return f"AI: {action['input']}"

            step_log, calls = self.run_turn([
                ({"tool": "execute_python", "input": code}, None),
                ({"tool": "chat", "input": "I edited the file."}, None),
            ], execute=execute)

            self.assertEqual(len(calls), 2)
            self.assertNotIn(
                "System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
            self.assertEqual(final_message(step_log), "I edited the file.")
            self.assertEqual(path.read_text(encoding="utf-8"), "after")

    def test_python_docx_edit_claim_is_accepted_with_receipt(self):
        from docx import Document

        with tempfile.TemporaryDirectory(prefix="python_docx_turn_") as directory, \
                mock.patch.dict(os.environ, {"PYTHON_SANDBOX_ROOTS": directory}):
            path = Path(directory) / "report.docx"
            document = Document()
            document.add_paragraph("before")
            document.save(path)
            code = (
                "from docx import Document\n"
                f"document = Document({str(path)!r})\n"
                "for paragraph in document.paragraphs:\n"
                "    if paragraph.text == 'before':\n"
                "        paragraph.text = 'after'\n"
                f"document.save({str(path)!r})"
            )
            output = agent.execute_python(code)

            def execute(action):
                if action["tool"] == "execute_python":
                    return output
                return f"AI: {action['input']}"

            step_log, calls = self.run_turn([
                ({"tool": "execute_python", "input": code}, None),
                ({"tool": "chat", "input": "I edited the document."}, None),
            ], execute=execute)

            self.assertEqual(len(calls), 2)
            self.assertNotIn(
                "System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
            self.assertEqual(final_message(step_log), "I edited the document.")
            self.assertEqual(Document(path).paragraphs[0].text, "after")

    def test_second_rejection_after_a_failed_tool_is_blocked(self):
        def execute(action):
            if action["tool"] == "write_file":
                return "ERROR: access denied"
            return f"AI: {action['input']}"

        step_log, calls = self.run_turn([
            ({"tool": "write_file", "input": "notes.txt|hello"}, None),
            ({"tool": "chat", "input": "I saved the file."}, None),
            ({"tool": "chat", "input": "I saved the document."}, None),
            ({"tool": "chat", "input": "never reached"}, None),
        ], execute=execute)
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            final_message(step_log), agent.verification_adapter.ERROR_REPLY)
        self.assertNotIn("I saved the file.", "\n".join(step_log))

    def test_failed_tool_cannot_support_the_claim(self):
        def execute(action):
            if action["tool"] == "write_file":
                return "ERROR: access denied"
            return f"AI: {action['input']}"

        step_log, _ = self.run_turn([
            ({"tool": "write_file", "input": "notes.txt|hello"}, None),
            ({"tool": "chat", "input": "Done — saved notes.txt."}, None),
            ({"tool": "chat", "input": "The save failed."}, None),
        ], execute=execute)
        self.assertIn("System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(final_message(step_log), "The save failed.")

    def test_adapter_fault_fails_closed_after_a_tool_ran(self):
        def execute(action):
            if action["tool"] == "write_file":
                return "Wrote 12 bytes"
            return f"AI: {action['input']}"

        with mock.patch.object(agent.verification_adapter, "build_engine",
                               side_effect=RuntimeError("boom")), \
                mock.patch.object(agent.traceback, "print_exc"):
            step_log, calls = self.run_turn([
                ({"tool": "write_file", "input": "notes.txt|hello"}, None),
                ({"tool": "chat", "input": "I saved the file."}, None),
                ({"tool": "chat", "input": "I couldn't verify the save."}, None),
            ], execute=execute)
        self.assertEqual(len(calls), 3)
        self.assertNotIn("I saved the file.", "\n".join(step_log))
        self.assertEqual(
            final_message(step_log), agent.verification_adapter.ERROR_REPLY)

    def test_done_tool_claim_is_also_verified(self):
        step_log, calls = self.run_turn([
            ({"tool": "write_file", "input": "a.txt|hi"}, None),
            ({"tool": "done", "input": "Done — wrote a.txt."}, None),
        ])
        self.assertEqual(len(calls), 2)
        self.assertEqual(final_message(step_log), "Done — wrote a.txt.")

        step_log, calls = self.run_turn([
            ({"tool": "write_file", "input": "a.txt|hi"}, None),
            ({"tool": "done", "input": "Done — translated the file."}, None),
            ({"tool": "chat", "input": "I only wrote the file."}, None),
        ])
        self.assertIn("System: " + agent.verification_adapter.RETRY_MESSAGE, step_log)
        self.assertEqual(final_message(step_log), "I only wrote the file.")


if __name__ == "__main__":
    unittest.main()
