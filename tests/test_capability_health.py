"""Capability-health core contracts.

Run: python -m unittest tests.test_capability_health -v
"""
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import capability_health as health  # noqa: E402
import config  # noqa: E402


def check(state, *, critical=False, check_id="sample", group="Tools"):
    return health.HealthCheck(
        id=check_id,
        label="Sample",
        group=group,
        state=state,
        reason="Sample reason.",
        safe_action="Sample action.",
        critical=critical,
    )


class HealthAggregationTests(unittest.TestCase):
    def test_all_healthy_checks_produce_a_healthy_report(self):
        report = health.build_report([
            check(health.HealthState.HEALTHY),
            check(health.HealthState.HEALTHY, check_id="provider", group="Provider"),
        ], checked_at="2026-11-30T00:00:00+00:00")

        self.assertEqual(report.overall, health.HealthState.HEALTHY)
        self.assertEqual(report.counts, {
            health.HealthState.HEALTHY: 2,
            health.HealthState.DEGRADED: 0,
            health.HealthState.UNAVAILABLE: 0,
        })

    def test_optional_unavailable_check_degrades_the_overall_report(self):
        report = health.build_report([
            check(health.HealthState.HEALTHY),
            check(health.HealthState.UNAVAILABLE, critical=False,
                  check_id="optional", group="Integrations"),
        ], checked_at="2026-11-30T00:00:00+00:00")

        self.assertEqual(report.overall, health.HealthState.DEGRADED)

    def test_critical_unavailable_check_makes_the_overall_report_unavailable(self):
        report = health.build_report([
            check(health.HealthState.DEGRADED),
            check(health.HealthState.UNAVAILABLE, critical=True,
                  check_id="provider", group="Provider"),
        ], checked_at="2026-11-30T00:00:00+00:00")

        self.assertEqual(report.overall, health.HealthState.UNAVAILABLE)

    def test_report_text_includes_non_healthy_reasons_and_safe_actions(self):
        report = health.build_report([
            check(health.HealthState.DEGRADED, check_id="provider",
                  group="Provider"),
        ], checked_at="2026-11-30T00:00:00+00:00")

        text = health.format_report(report)

        self.assertIn("DEGRADED", text)
        self.assertIn("Provider", text)
        self.assertIn("Sample reason.", text)
        self.assertIn("Sample action.", text)


class ConfigDiagnosticTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config_path = self.root / "config.json"
        self.memory_dir = self.root / "memory"

    def test_missing_config_is_healthy_and_does_not_create_directories(self):
        with mock.patch.object(config.os, "makedirs") as makedirs:
            diagnostic = config.inspect_config(self.config_path)
            storage = config.inspect_storage(
                memory_dir=self.memory_dir, config_path=self.config_path)

        self.assertEqual(diagnostic["status"], "healthy")
        self.assertEqual(diagnostic["category"], "missing")
        self.assertEqual(storage["status"], "degraded")
        self.assertEqual(storage["category"], "missing")
        makedirs.assert_not_called()
        self.assertFalse(self.config_path.exists())
        self.assertFalse(self.memory_dir.exists())

    def test_malformed_config_reports_location_without_exposing_contents(self):
        secret = "sentinel-config-secret"
        self.config_path.write_text(
            '{ "DEEPSEEK_API_KEY": "' + secret + '", broken }',
            encoding="utf-8")

        diagnostic = config.inspect_config(self.config_path)
        report = health.collect_health(
            config_path=self.config_path, memory_dir=self.memory_dir)
        text = health.format_report(report)

        self.assertEqual(diagnostic["status"], "degraded")
        self.assertEqual(diagnostic["category"], "json_syntax")
        self.assertGreaterEqual(diagnostic["line"], 1)
        self.assertGreaterEqual(diagnostic["column"], 1)
        self.assertNotIn(secret, json.dumps(diagnostic))
        self.assertNotIn(secret, text)
        self.assertNotIn("DEEPSEEK_API_KEY", text)

    def test_wrong_root_config_is_degraded(self):
        self.config_path.write_text("[]", encoding="utf-8")

        diagnostic = config.inspect_config(self.config_path)

        self.assertEqual(diagnostic["status"], "degraded")
        self.assertEqual(diagnostic["category"], "wrong_root")

    def test_unreadable_config_is_degraded(self):
        self.config_path.write_text("{}", encoding="utf-8")
        with mock.patch("builtins.open", side_effect=PermissionError("denied")):
            diagnostic = config.inspect_config(self.config_path)

        self.assertEqual(diagnostic["status"], "degraded")
        self.assertEqual(diagnostic["category"], "permission")

    def test_existing_writable_storage_is_healthy(self):
        self.memory_dir.mkdir()

        storage = config.inspect_storage(
            memory_dir=self.memory_dir, config_path=self.config_path)

        self.assertEqual(storage["status"], "healthy")
        self.assertEqual(storage["category"], "ok")

    def test_storage_file_instead_of_directory_is_unavailable(self):
        self.memory_dir.write_text("not a directory", encoding="utf-8")

        storage = config.inspect_storage(
            memory_dir=self.memory_dir, config_path=self.config_path)

        self.assertEqual(storage["status"], "unavailable")
        self.assertEqual(storage["category"], "not_directory")


class ProbeSafetyTests(unittest.TestCase):
    def test_missing_optional_dependency_degrades_without_raw_error_text(self):
        item = health.dependency_check(
            "optional_dependency", available=False, critical=False)
        report = health.build_report([item], checked_at="2026-11-30T00:00:00+00:00")

        self.assertEqual(item.state, health.HealthState.UNAVAILABLE)
        self.assertEqual(report.overall, health.HealthState.DEGRADED)
        self.assertIn("optional_dependency", item.reason)
        self.assertNotIn("Traceback", health.format_report(report))

    def test_missing_critical_dependency_is_unavailable(self):
        item = health.dependency_check(
            "critical_dependency", available=False, critical=True)
        report = health.build_report([item], checked_at="2026-11-30T00:00:00+00:00")

        self.assertEqual(report.overall, health.HealthState.UNAVAILABLE)

    def test_recorded_connection_failure_degrades_provider_without_network_call(self):
        provider_state = {
            "name": "deepseek",
            "state": "degraded",
            "reason_code": "connection",
            "cooldown_seconds": 30,
            "credential_present": True,
        }
        with mock.patch("socket.create_connection") as connection:
            item = health.provider_check(provider_state)
            report = health.build_report(
                [item], checked_at="2026-11-30T00:00:00+00:00")

        self.assertEqual(report.overall, health.HealthState.DEGRADED)
        self.assertIn("connection", item.reason.lower())
        connection.assert_not_called()

    def test_collect_health_does_not_write_or_mutate_the_filesystem(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = root / "config.json"
            memory_dir = root / "memory"
            config_path.write_text("{}", encoding="utf-8")
            memory_dir.mkdir()
            marker = memory_dir / "marker.txt"
            marker.write_text("unchanged", encoding="utf-8")
            before = {
                str(path.relative_to(root)): path.read_bytes()
                for path in root.rglob("*") if path.is_file()
            }

            with mock.patch.object(config.os, "makedirs") as makedirs, \
                    mock.patch.object(config, "save_config") as save_config, \
                    mock.patch("socket.create_connection") as connection:
                report = health.collect_health(
                    config_path=config_path, memory_dir=memory_dir)

            after = {
                str(path.relative_to(root)): path.read_bytes()
                for path in root.rglob("*") if path.is_file()
            }
            self.assertEqual(after, before)
            self.assertEqual(report.overall, health.HealthState.HEALTHY)
            makedirs.assert_not_called()
            save_config.assert_not_called()
            connection.assert_not_called()

    def test_missing_special_dependency_degrades_real_collection(self):
        import audit_tools

        module = types.ModuleType("fake_agent")
        module.VALID_TOOLS = {"wrapped"}
        module.provider_health_snapshot = lambda: ()
        target_module = "_kestrel_missing_health_dependency_"

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            memory_dir = root / "memory"
            memory_dir.mkdir()
            with mock.patch.dict(audit_tools.SPECIAL_TARGETS, {
                    "wrapped": (f"{target_module}.func",)}), \
                    mock.patch.object(
                        audit_tools.importlib.util, "find_spec",
                        return_value=None):
                report = health.collect_health(
                    agent_module=module,
                    config_path=root / "config.json",
                    memory_dir=memory_dir)

        tool_check = next(
            check for check in report.checks if check.id == "tool:wrapped")
        self.assertEqual(tool_check.state, health.HealthState.UNAVAILABLE)
        self.assertIn("missing", tool_check.reason.lower())
        self.assertEqual(report.overall, health.HealthState.DEGRADED)

    def test_unloaded_special_target_degrades_tool_health(self):
        import audit_tools

        module = types.ModuleType("fake_agent")
        module.VALID_TOOLS = {"wrapped"}
        module.provider_health_snapshot = lambda: ()
        target_module = "_kestrel_unloaded_health_target_"
        self.assertNotIn(target_module, sys.modules)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            memory_dir = root / "memory"
            memory_dir.mkdir()
            with mock.patch.dict(audit_tools.SPECIAL_TARGETS, {
                    "wrapped": (f"{target_module}.func",)}), \
                    mock.patch.object(
                        audit_tools.importlib.util, "find_spec",
                        return_value=object()):
                report = health.collect_health(
                    agent_module=module,
                    config_path=root / "config.json",
                    memory_dir=memory_dir)

        tool_check = next(
            check for check in report.checks if check.id == "tools")
        self.assertEqual(tool_check.state, health.HealthState.DEGRADED)
        self.assertIn("1 tools need attention", tool_check.reason)

    def test_tool_wiring_audit_uses_loaded_modules_without_importing(self):
        import audit_tools

        module = types.ModuleType("fake_agent")
        module.VALID_TOOLS = {"alpha"}
        module.alpha = lambda: None

        with mock.patch("importlib.import_module") as import_module:
            results = audit_tools.audit_wiring_all(module)

        self.assertEqual(results, [("alpha", "OK", "")])
        import_module.assert_not_called()


if __name__ == "__main__":
    unittest.main()
