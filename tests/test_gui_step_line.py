"""GUI consumers of the step line must survive the annotated form (offscreen Qt).

Two surfaces read `Action: <tool>(<input>)`: the collapsed activity chip and the
pet's reading pose. Both keyed on the tool name, which is exactly what a cluster
collapses.

Run: python -m unittest tests.test_gui_step_line -v
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

import agent_gui_qt as g  # noqa: E402
import config  # noqa: E402

READ = r"Action: files[read](C:\notes\memo.txt) -> Result: 3 lines"
WRITE = r"Action: files[write](C:\notes\memo.txt|hi) -> Result: wrote"
OLD = "Action: read_file(memo.txt) -> Result: 3 lines"
PLAIN = "Action: weather(KL) -> Result: 31C"


class ActivitySummaryTests(unittest.TestCase):
    def test_the_chip_names_the_action_not_just_the_cluster(self):
        self.assertEqual(g.activity_summary([READ]),
                         "used files[read]  ·  1 step")

    def test_two_actions_of_one_cluster_are_two_names(self):
        summary = g.activity_summary([READ, WRITE])
        self.assertEqual(summary, "used files[read], files[write]  ·  2 steps")

    def test_a_line_written_before_the_action_was_recorded_is_unchanged(self):
        self.assertEqual(g.activity_summary([OLD]),
                         "used read_file  ·  1 step")

    def test_a_plain_tool_is_unchanged(self):
        self.assertEqual(g.activity_summary([PLAIN]),
                         "used weather  ·  1 step")


class PetPoseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = g.QApplication.instance() or g.QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = g.AgentWindow(
            task_ledger_path=Path(temporary.name) / "task_ledger.json")
        self.addCleanup(self.window.deleteLater)
        for _ in range(5):
            self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.app.processEvents()

    def pose_after(self, *lines):
        self.window._live_steps = []
        for line in lines:
            self.window._on_worker_step(line)
        self.app.processEvents()
        return self.window._pet_state_for("THINKING")

    def test_a_cluster_read_still_buys_the_reading_pose(self):
        self.assertEqual(self.pose_after(READ), "reading")

    def test_a_cluster_write_does_not(self):
        self.assertEqual(self.pose_after(WRITE), "thinking")

    def test_a_retired_spelling_still_buys_the_reading_pose(self):
        self.assertEqual(self.pose_after(OLD), "reading")

    def test_an_unrelated_tool_does_not(self):
        self.assertEqual(self.pose_after(PLAIN), "thinking")


if __name__ == "__main__":
    unittest.main()
