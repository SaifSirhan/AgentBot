"""Gate tests for the live-desktop quarantine (roadmap Phase 1, spec §14 item 16).

The legs below are headless: they assert the *state* of the three live classes, never
run one. Two directions have to hold or the ruling is only half-implemented - the
classes skip when `RUN_LIVE_GUI_TESTS` is unset, and they do not skip when it is set to
`1`. The first direction is proven here; the second needs a real run of the gated
modules with the variable present, so it is proven by hand and logged (spec §15) rather
than asserted in a suite that must stay headless.

The third leg guards against the lazy version of the gate, which is to skip the whole
file: the other classes in the two modules are offline - they patch pywinauto out - and
quarantining them would shrink coverage while the suite still reported green.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(r"C:\Users\USER\AgentBot")
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests import live_gui_gate  # noqa: E402
import tests.test_screen_copilot as copilot_tests  # noqa: E402
import tests.test_uia_control as uia_tests  # noqa: E402

LIVE_CLASSES = [
    (copilot_tests, "LiveAdapterTests"),
    (copilot_tests, "LiveServiceTests"),
    (uia_tests, "LiveWindowTests"),
]
OFFLINE_CLASSES = [
    (copilot_tests, "TargetPolicyTests"),
    (copilot_tests, "IdentityAndPlannerTests"),
    (copilot_tests, "VisionSchemaTests"),
    (copilot_tests, "VisionAdapterTests"),
    (copilot_tests, "VisionLocatorTests"),
    (copilot_tests, "ServiceTests"),
    (copilot_tests, "AuditTests"),
    (copilot_tests, "AdapterContractTests"),
    (uia_tests, "MissingWindowTests"),
]


class LiveGuiGateTests(unittest.TestCase):
    def test_the_live_classes_are_gated_by_the_env_var(self):
        for module, name in LIVE_CLASSES:
            cls = getattr(module, name)
            with self.subTest(cls=cls.__name__):
                self.assertEqual(
                    getattr(cls, "__unittest_skip__", False),
                    not live_gui_gate.RUN_LIVE_GUI_TESTS,
                    f"{cls.__name__} does not follow RUN_LIVE_GUI_TESTS")

    def test_the_gate_says_how_to_open_it(self):
        if live_gui_gate.RUN_LIVE_GUI_TESTS:
            self.skipTest("the gate is open, so no skip reason is set for it")
        for module, name in LIVE_CLASSES:
            cls = getattr(module, name)
            with self.subTest(cls=cls.__name__):
                reason = getattr(cls, "__unittest_skip_why__", "") or ""
                self.assertIn("RUN_LIVE_GUI_TESTS", reason)

    def test_the_gate_keys_on_the_value_not_the_name(self):
        self.assertTrue(live_gui_gate.live_gui_enabled({"RUN_LIVE_GUI_TESTS": "1"}))
        self.assertFalse(live_gui_gate.live_gui_enabled({}))
        self.assertFalse(live_gui_gate.live_gui_enabled({"RUN_LIVE_GUI_TESTS": ""}))
        self.assertFalse(live_gui_gate.live_gui_enabled({"RUN_LIVE_GUI_TESTS": "0"}))
        self.assertFalse(live_gui_gate.live_gui_enabled({"RUN_LIVE_GUI_TESTS": "true"}))

    def test_only_the_live_classes_are_gated(self):
        for module, name in OFFLINE_CLASSES:
            cls = getattr(module, name)
            with self.subTest(cls=cls.__name__):
                reason = getattr(cls, "__unittest_skip_why__", "") or ""
                self.assertNotIn("RUN_LIVE_GUI_TESTS", reason)


if __name__ == "__main__":
    unittest.main()
