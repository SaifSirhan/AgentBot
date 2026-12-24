"""Capability-health Qt surface and passive service snapshots (offscreen).

Run: python -m unittest tests.test_gui_capability_health -v
"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).parent.parent))

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QMainWindow, QSplitter,
)

import agent_gui_qt as g  # noqa: E402
import capability_health  # noqa: E402
import config  # noqa: E402


def make_report(state=capability_health.HealthState.HEALTHY, *, critical=False):
    return capability_health.build_report([
        capability_health.HealthCheck(
            id="provider:test", label="Test provider", group="Provider",
            state=state, reason="Recorded test reason.",
            safe_action="Take the safe test action.", critical=critical),
    ], checked_at="2026-11-30T00:00:00+00:00")


class CapabilityHealthIndicatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from capability_health_qt import CapabilityHealthIndicator
        self.indicator = CapabilityHealthIndicator()
        self.addCleanup(self.indicator.deleteLater)

    def test_indicator_labels_cover_healthy_degraded_and_unavailable(self):
        self.assertEqual(self.indicator.text(), "CAPABILITIES // CHECKING")

        self.indicator.set_report(make_report())
        self.assertEqual(self.indicator.text(), "CAPABILITIES // HEALTHY")

        self.indicator.set_report(make_report(capability_health.HealthState.DEGRADED))
        self.assertEqual(self.indicator.text(), "CAPABILITIES // DEGRADED (1)")

        self.indicator.set_report(make_report(
            capability_health.HealthState.UNAVAILABLE, critical=True))
        self.assertEqual(self.indicator.text(), "CAPABILITIES // UNAVAILABLE")

    def test_tooltip_contains_group_reason_and_safe_action_as_plain_text(self):
        report = capability_health.build_report([
            capability_health.HealthCheck(
                id="provider:test", label="Test provider", group="Provider",
                state=capability_health.HealthState.DEGRADED,
                reason="<b>literal reason</b>", safe_action="Wait & refresh.",
                critical=True),
        ], checked_at="fixed")
        self.indicator.set_report(report)
        tooltip = self.indicator.toolTip()

        self.assertIn("Provider", tooltip)
        self.assertIn("literal reason", tooltip)
        self.assertIn("Wait &amp; refresh.", tooltip)
        self.assertNotIn("<b>literal reason</b>", tooltip)


class CapabilityHealthRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from capability_health_qt import (
            CapabilityHealthIndicator, CapabilityHealthRefresh,
        )
        self.indicator = CapabilityHealthIndicator()
        self.controllers = []
        self.refresh = None

    def make_refresh(self, collector):
        from capability_health_qt import CapabilityHealthRefresh
        refresh = CapabilityHealthRefresh(self.indicator, collector)
        self.controllers.append(refresh)
        self.refresh = refresh
        return refresh

    def tearDown(self):
        for controller in self.controllers:
            controller.close()
        self.app.processEvents()
        self.indicator.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_collection_runs_off_gui_thread_and_update_runs_on_gui_thread(self):
        from capability_health_qt import CapabilityHealthRefresh
        gui_thread = threading.get_ident()
        collector_threads = []
        update_threads = []
        release = threading.Event()
        started = threading.Event()
        finished = threading.Event()
        original = self.indicator.set_report

        def set_report(report):
            update_threads.append(threading.get_ident())
            original(report)

        def collect():
            collector_threads.append(threading.get_ident())
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release collection")
            finished.set()
            return make_report()

        self.indicator.set_report = set_report
        refresh = self.make_refresh(collect)
        refresh.request()
        self.assertTrue(started.wait(timeout=5))
        self.assertNotEqual(collector_threads, [gui_thread])
        release.set()
        self.assertTrue(finished.wait(timeout=5))
        for _ in range(100):
            self.app.processEvents()
            if update_threads:
                break
            time.sleep(0.01)

        self.assertEqual(update_threads, [gui_thread])
        self.assertEqual(self.indicator.text(), "CAPABILITIES // HEALTHY")
        self.assertIsNone(refresh._worker)

    def test_requests_during_collection_coalesce_into_one_follow_up(self):
        started = threading.Event()
        release = threading.Event()
        second_done = threading.Event()
        calls = []

        def collect():
            calls.append(threading.get_ident())
            if len(calls) == 1:
                started.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("test did not release collection")
            else:
                second_done.set()
            return make_report()

        refresh = self.make_refresh(collect)
        refresh.request()
        self.assertTrue(started.wait(timeout=5))
        refresh.request()
        refresh.request()
        refresh.request()
        release.set()
        for _ in range(200):
            self.app.processEvents()
            if second_done.is_set() and refresh._worker is None:
                break
            time.sleep(0.01)

        self.assertTrue(second_done.is_set())
        self.assertEqual(len(calls), 2)
        self.assertIsNone(refresh._worker)

    def test_shutdown_suppresses_a_late_result(self):
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        calls = []

        def collect():
            calls.append(True)
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release collection")
            finished.set()
            return make_report()

        refresh = self.make_refresh(collect)
        refresh.request()
        self.assertTrue(started.wait(timeout=5))
        refresh.close()
        release.set()
        self.assertTrue(finished.wait(timeout=5))
        for _ in range(20):
            self.app.processEvents()
            time.sleep(0.01)

        self.assertEqual(self.indicator.text(), "CAPABILITIES // CHECKING")
        refresh.request()
        self.assertEqual(calls, [True])

    def test_collection_exception_becomes_sanitized_unavailable_report(self):
        def collect():
            raise RuntimeError("sentinel-provider-secret")

        refresh = self.make_refresh(collect)
        refresh.request()
        for _ in range(100):
            self.app.processEvents()
            if self.indicator.text() == "CAPABILITIES // UNAVAILABLE":
                break
            time.sleep(0.01)

        self.assertEqual(self.indicator.text(), "CAPABILITIES // UNAVAILABLE")
        self.assertIn("Safe action:", self.indicator.toolTip())
        self.assertNotIn("sentinel-provider-secret", self.indicator.toolTip())


class CapabilityHealthWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        # Guards this real AgentWindow against reaching the live AgentMemory
        # directory, which holds the user's real conversation store. The ledger
        # is already redirected by kwarg; this covers the rest, including the
        # window-construction history read.
        patcher = mock.patch.object(config, "load_config", return_value={
            **config.DEFAULTS, "AGENT_MEMORY_DIR": temporary.name})
        self._memory_mock = patcher.start()
        self.addCleanup(patcher.stop)
        self._memory_patcher = patcher
        self._memory_tmp = temporary
        self.window = g.AgentWindow(
            task_ledger_path=Path(temporary.name) / "task_ledger.json")
        self.assertTrue(
            Path(config.memory_dir()).samefile(Path(temporary.name)),
            "memory dir must stay inside this test's temp dir")
        self.assertTrue(Path(config.memory_path("conversation.json")
                          ).is_relative_to(Path(temporary.name)))
        self.window.resize(1480, 820)
        self.window.show()
        for _ in range(10):
            self.app.processEvents()

    def tearDown(self):
        # test_start_services_requests_initial_health ends with
        # mock.patch.stopall(), which is process-global: it stops every patcher
        # that is currently started, including the memory guard above. Without
        # re-arming here, the window close below runs unpatched and
        # AgentWindow.closeEvent -> hide_to_tray -> agent.save_conversation_history
        # writes straight into the user's live conversation store.
        #
        # The identity check matters: starting a patcher that is already applied
        # would record the mock as the "original" and leave config.load_config
        # patched forever once it is stopped, so only a killed guard is re-armed.
        if config.load_config is not self._memory_mock:
            self._memory_patcher.start()
        self.assertTrue(
            Path(config.memory_dir()).samefile(Path(self._memory_tmp.name)),
            "memory guard must be live before the window closes")
        self.window._capability_health_refresh.close()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def test_health_button_lives_in_state_bar_without_changing_the_shell(self):
        button = self.window.state_bar.health_button
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), "CAPABILITIES // CHECKING")
        self.assertEqual(
            sorted(splitter.objectName()
                   for splitter in self.window.findChildren(QSplitter)),
            ["chatSplit", "taskColumns"],
        )
        self.assertFalse(self.window.findChildren(g.RightPanel))
        self.assertEqual(len(self.window.findChildren(QMainWindow)), 0)
        # The workspace still opens at the approved height; it is only no
        # longer pinned there.
        self.assertEqual(self.window.task_workspace.height(), g.TASK_WORKSPACE_H)
        self.assertEqual(self.window.task_workspace.minimumHeight(),
                         g.TASK_WORKSPACE_MIN_H)

    def test_health_update_leaves_header_state_and_task_workspace_untouched(self):
        header = self.window.header_status.text()
        state = self.window.state_bar.state
        title = self.window.task_workspace.task_label.text()
        height = self.window.task_workspace.height()

        self.window.state_bar.health_button.set_report(make_report(
            capability_health.HealthState.UNAVAILABLE, critical=True))

        self.assertEqual(self.window.header_status.text(), header)
        self.assertEqual(self.window.state_bar.state, state)
        self.assertEqual(self.window.task_workspace.task_label.text(), title)
        self.assertEqual(self.window.task_workspace.height(), height)

    def test_manual_click_collects_on_a_worker_without_network_or_writes(self):
        gui_thread = threading.get_ident()
        threads = []
        started = threading.Event()
        release = threading.Event()

        def collect():
            threads.append(threading.get_ident())
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release collection")
            return make_report()

        with mock.patch.object(
                self.window._capability_health_refresh, "_collector",
                side_effect=collect), \
                mock.patch("config.save_config") as save_config, \
                mock.patch("os.makedirs") as makedirs, \
                mock.patch("socket.create_connection") as connection:
            self.window.state_bar.health_button.click()
            self.assertTrue(started.wait(timeout=5))
            release.set()
            for _ in range(100):
                self.app.processEvents()
                if self.window.state_bar.health_button.text().endswith("HEALTHY"):
                    break
                time.sleep(0.01)

        self.assertEqual(len(threads), 1)
        self.assertNotEqual(threads[0], gui_thread)
        save_config.assert_not_called()
        makedirs.assert_not_called()
        connection.assert_not_called()

    def test_real_collector_is_passive_when_agent_is_not_ready(self):
        self.window._agent_ready = False
        with mock.patch("config.save_config") as save_config, \
                mock.patch("os.makedirs") as makedirs, \
                mock.patch("socket.create_connection") as connection:
            report = self.window._collect_capability_health()

        self.assertIsInstance(report, capability_health.HealthReport)
        self.assertTrue(report.checks)
        save_config.assert_not_called()
        makedirs.assert_not_called()
        connection.assert_not_called()

    def test_os_control_probe_failure_is_sanitized_and_not_called_a_latch(self):
        self.window._os_control = SimpleNamespace(
            kill_switch_active=mock.Mock(side_effect=RuntimeError("sentinel-os-secret")))
        checks = self.window._capability_service_checks()
        check = next(item for item in checks if item.id == "service:os_control")

        self.assertEqual(check.state, capability_health.HealthState.UNAVAILABLE)
        self.assertIn("could not be inspected", check.reason)
        self.assertNotIn("latched", check.reason)
        self.assertNotIn("sentinel-os-secret", check.reason)

    def test_preload_failure_reason_does_not_expose_exception_text(self):
        self.window._preload_errors["agent"] = "sentinel-agent-secret"
        checks = self.window._capability_service_checks()
        check = next(item for item in checks if item.id == "service:agent")

        self.assertEqual(check.state, capability_health.HealthState.UNAVAILABLE)
        self.assertTrue(check.critical)
        self.assertNotIn("sentinel-agent-secret", check.reason)

    def test_preload_completion_and_turn_end_request_refresh(self):
        agent = mock.Mock()
        agent.load_conversation_history.return_value = []
        with mock.patch.object(self.window._capability_health_refresh, "request") as request, \
                mock.patch.object(g, "get_agent", return_value=agent):
            self.window._on_preload_ready("agent")
            self.window._end_turn()

        self.assertGreaterEqual(request.call_count, 2)

    def test_start_services_requests_initial_health(self):
        starters = (
            "_start_event_bus", "_setup_global_hotkey", "start_nightly_boot",
            "start_goal_heartbeat_boot",
            "start_motion", "_start_tray", "_start_background_preload",
            "_start_telegram_doc_service", "_start_continuous_if_configured",
            "_start_spontaneous_thoughts",
        )
        with mock.patch.object(g.scheduler, "start_scheduler"), \
                mock.patch.object(self.window._capability_health_refresh, "request") as request:
            for name in starters:
                mock.patch.object(self.window, name).start()
            try:
                self.window.start_services()
            finally:
                for name in starters:
                    mock.patch.stopall()

        request.assert_called_once_with()


class PassiveServiceSnapshotTests(unittest.TestCase):
    def test_event_bus_snapshot_is_read_only_and_reports_disabled_or_stopped(self):
        from event_bus import EventBus

        disabled = EventBus(settings={"TRIGGERS": []})
        self.assertEqual(disabled.health_snapshot()["state"], "healthy")
        self.assertEqual(disabled._jobs.qsize(), 0)

        stopped = EventBus(settings={"TRIGGERS": [{
            "id": "battery", "type": "battery_watch", "prompt": "check",
            "target": 50,
        }]})
        snapshot = stopped.health_snapshot()
        self.assertEqual(snapshot["state"], "unavailable")
        self.assertIn("not running", snapshot["reason"])
        self.assertEqual(stopped._jobs.qsize(), 0)
        self.assertFalse(stopped._started)

    def test_telegram_snapshot_does_not_drain_or_start_the_listener(self):
        from telegram_service import TelegramDocService

        settings = SimpleNamespace(
            enabled=True, api_id=1, api_hash="secret", session_path="test.session",
            allowed_chats=frozenset({1}), allowed_senders=frozenset({2}),
            llm_priority=("deepseek",), local_only=False,
        )
        service = TelegramDocService(settings)
        snapshot = service.health_snapshot()

        self.assertEqual(snapshot["state"], "unavailable")
        self.assertNotIn("secret", str(snapshot))
        self.assertTrue(service.results.empty())
        self.assertIsNone(service._thread)


if __name__ == "__main__":
    unittest.main(verbosity=2)
