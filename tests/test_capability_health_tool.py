"""Native capability-health tool contracts.

Run: python -m unittest tests.test_capability_health_tool -v
"""
import builtins
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import agent  # noqa: E402
import capability_health  # noqa: E402
import native_tools  # noqa: E402
import prompt_catalog  # noqa: E402


class ProviderHealthSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.state = {}
        self.key = "sentinel-provider-secret"
        patches = [
            mock.patch.object(agent, "_brain_state", self.state),
            mock.patch.object(agent, "DEEPSEEK_API_KEY", self.key),
            mock.patch.object(agent, "BRAIN_PRIORITY", ["deepseek"]),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_ready_snapshot_does_not_insert_state_or_expose_secret(self):
        snapshot = agent.provider_health_snapshot()

        self.assertEqual(self.state, {})
        self.assertEqual(snapshot, ({
            "name": "deepseek",
            "state": "healthy",
            "reason_code": "ready",
            "cooldown_seconds": 0,
            "credential_present": True,
        },))
        self.assertNotIn(self.key, json.dumps(snapshot))

    def test_missing_credential_is_unavailable(self):
        with mock.patch.object(agent, "DEEPSEEK_API_KEY", ""):
            snapshot = agent.provider_health_snapshot()[0]

        self.assertEqual(snapshot["state"], "unavailable")
        self.assertEqual(snapshot["reason_code"], "missing_credential")
        self.assertFalse(snapshot["credential_present"])

    def test_auth_failure_is_unavailable_with_sanitized_reason(self):
        agent._mark_dead("deepseek", "401 unauthorized sentinel-provider-secret")

        snapshot = agent.provider_health_snapshot()[0]

        self.assertEqual(snapshot["state"], "unavailable")
        self.assertEqual(snapshot["reason_code"], "auth")
        self.assertNotIn("sentinel", json.dumps(snapshot))

    def test_connection_failure_is_degraded_with_cooldown(self):
        agent._mark_cooled("deepseek", 30, "connection refused")

        snapshot = agent.provider_health_snapshot()[0]

        self.assertEqual(snapshot["state"], "degraded")
        self.assertEqual(snapshot["reason_code"], "connection")
        self.assertGreaterEqual(snapshot["cooldown_seconds"], 29)
        self.assertLessEqual(snapshot["cooldown_seconds"], 30)

    def test_success_clears_recorded_cooldown_reason(self):
        agent._mark_cooled("deepseek", 30, "timeout")
        self.state["deepseek"]["cooldown_until"] = 0

        with mock.patch.object(agent, "_dispatch_provider", return_value="ok"):
            self.assertEqual(agent._call_llm("hello"), "ok")

        snapshot = agent.provider_health_snapshot()[0]
        self.assertEqual(snapshot["state"], "healthy")
        self.assertEqual(snapshot["reason_code"], "ready")


class NativeCapabilityHealthToolTests(unittest.TestCase):
    def test_real_registry_wrapped_tools_are_not_reported_missing(self):
        import audit_tools

        for name in ("capability_health", "read_artifact", "screen_copilot"):
            self.assertEqual(audit_tools.audit_wiring(name, agent), ("OK", ""))

    def test_tool_is_registered_as_read_only_with_empty_input(self):
        spec = agent.TOOL_REGISTRY.get("capability_health")

        self.assertIsNotNone(spec)
        self.assertEqual(spec.effect_class, "read_only")
        self.assertEqual(spec.timeout, 5)
        self.assertEqual(spec.input_schema["maxLength"], 0)
        self.assertIn("capability_health", agent.VALID_TOOLS)

    def test_native_schema_requires_only_an_empty_input_string(self):
        specs = native_tools.build_specs(
            ["capability_health"], agent.TOOL_REGISTRY,
            agent._router_tool_description)
        parameters = specs[0]["function"]["parameters"]

        self.assertEqual(parameters["required"], ["input"])
        self.assertEqual(parameters["properties"]["input"]["maxLength"], 0)
        self.assertFalse(parameters["additionalProperties"])

    def test_real_dispatch_returns_sanitized_health_report(self):
        report = capability_health.build_report([
            capability_health.HealthCheck(
                id="provider", label="Provider", group="Provider",
                state=capability_health.HealthState.DEGRADED,
                reason="Provider is cooling down.",
                safe_action="Wait, then refresh.", critical=True),
        ], checked_at="2026-11-30T00:00:00+00:00")

        with mock.patch.object(
                capability_health, "collect_health", return_value=report) as collect:
            result = agent.execute_tool({"tool": "capability_health", "input": ""})

        self.assertIn("Capability health: DEGRADED", result)
        self.assertIn("Provider is cooling down.", result)
        self.assertIn("Wait, then refresh.", result)
        # An app with no `mcp_servers` row contributes no service checks, so the
        # seam is still visible in the call the tool makes.
        collect.assert_called_once_with(agent_module=agent, service_checks=[])

    def test_real_dispatch_does_not_mutate_mood_or_write_files(self):
        report = capability_health.build_report([], checked_at="fixed")
        with tempfile.TemporaryDirectory() as temporary:
            mood_file = Path(temporary) / "state" / "mood.json"
            with mock.patch.object(
                    capability_health, "collect_health", return_value=report), \
                    mock.patch.object(agent, "MOOD_FILE", str(mood_file)), \
                    mock.patch.object(
                        agent, "note_tool_result",
                        wraps=agent.note_tool_result) as note_result:
                result = agent.execute_tool(
                    {"tool": "capability_health", "input": ""})

            self.assertIn("Capability health: HEALTHY", result)
            note_result.assert_not_called()
            self.assertFalse(mood_file.exists())

    def test_real_dispatch_has_no_lazy_imports_or_side_effects(self):
        real_import = builtins.__import__

        def guarded_import(name, *args, **kwargs):
            if name in {"audit_tools", "capability_health", "config", "rag_tool"}:
                raise AssertionError(f"Unexpected lazy import: {name}")
            return real_import(name, *args, **kwargs)

        with tempfile.TemporaryDirectory() as temporary:
            mood_file = Path(temporary) / "state" / "mood.json"
            with mock.patch("builtins.__import__", side_effect=guarded_import), \
                    mock.patch.object(agent, "MOOD_FILE", str(mood_file)), \
                    mock.patch("os.makedirs") as makedirs, \
                    mock.patch("socket.create_connection") as connection:
                result = agent.execute_tool(
                    {"tool": "capability_health", "input": ""})

            self.assertIn("Capability health:", result)
            self.assertFalse(mood_file.exists())
            makedirs.assert_not_called()
            connection.assert_not_called()

    def test_legacy_rag_dispatch_still_imports_and_calls_rag_tool(self):
        rag_tool = types.SimpleNamespace(
            search_documents=mock.Mock(return_value="found"),
            index_documents=mock.Mock(return_value="indexed"),
        )
        with mock.patch.dict(sys.modules, {"rag_tool": rag_tool}), \
                mock.patch.object(agent, "note_tool_result"):
            result = agent.execute_tool({"tool": "rag_search", "input": "query"})

        self.assertEqual(result, "found")
        rag_tool.search_documents.assert_called_once_with("query")
        rag_tool.index_documents.assert_not_called()

    def test_group_chat_cannot_read_personal_capability_diagnostics(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(capability_health, "collect_health") as collect:
            result = agent.execute_tool({"tool": "capability_health", "input": ""})

        self.assertIn("disabled in group chats", result)
        collect.assert_not_called()

    def test_tool_performs_no_writes_network_calls_or_service_actions(self):
        report = capability_health.build_report([], checked_at="fixed")
        with mock.patch.object(
                capability_health, "collect_health", return_value=report), \
                mock.patch("config.save_config") as save_config, \
                mock.patch("os.makedirs") as makedirs, \
                mock.patch("socket.create_connection") as connection:
            result = agent.capability_health_tool("")

        self.assertIn("Capability health: HEALTHY", result)
        save_config.assert_not_called()
        makedirs.assert_not_called()
        connection.assert_not_called()

    def test_collection_failure_does_not_expose_exception_text(self):
        with mock.patch.object(
                capability_health, "collect_health",
                side_effect=RuntimeError("sentinel-provider-secret")):
            result = agent.capability_health_tool("")

        self.assertIn("Capability health: UNAVAILABLE", result)
        self.assertIn("Safe action:", result)
        self.assertNotIn("sentinel-provider-secret", result)

    def test_prompt_catalog_advertises_health_and_preflight_intent(self):
        self.assertIn("capability_health", prompt_catalog.DESCRIPTIONS)
        keywords = prompt_catalog.EXTRA_KEYWORDS["capability_health"]
        self.assertTrue({"health", "status", "capabilities", "preflight"}
                        .issubset(set(keywords)))


if __name__ == "__main__":
    unittest.main()
