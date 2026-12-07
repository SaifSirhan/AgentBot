import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import config
import system_watcher

# The redirect has to outlive the import, and it has to carry a real directory.
#
# agent.py freezes memory paths into module constants the first time it is
# imported (TODO_FILE at agent.py:248, SKILLS_DIR at :254, MOOD_FILE at :882,
# AGENT_NAME_FILE at :4914), so a `with` block that closes right after
# `import agent` leaves those four pointing wherever the import resolved to --
# no later patch can move them.
#
# The block this replaces did both halves of the bug: it was scoped to the
# import, and its return value was dict(config.DEFAULTS), whose
# AGENT_MEMORY_DIR is "". config.memory_dir() treats an empty value as unset and
# falls through to DEFAULT_MEMORY_DIR, the user's live AgentMemory directory. So
# the patch read like a guard while actually aiming the import straight at the
# real conversation store.
_memory_tmp = tempfile.TemporaryDirectory()
_memory_patcher = mock.patch.object(config, "load_config", return_value={
    **config.DEFAULTS, "AGENT_MEMORY_DIR": _memory_tmp.name})
_memory_mock = _memory_patcher.start()
import agent  # noqa: E402

# Premise check, and the only place the import-time snapshot can be observed:
# if agent.py ever stops pointing its cached constants at this temp dir, the
# rest of this module is writing to the user's store again.
assert Path(config.memory_dir()).samefile(Path(_memory_tmp.name)), \
    "memory dir must stay inside this module's temp dir"
assert Path(config.memory_path("conversation.json")).is_relative_to(
    Path(_memory_tmp.name))
assert Path(agent.TODO_FILE).is_relative_to(Path(_memory_tmp.name)), \
    "agent's import-time path constants must not resolve to the live store"


def _arm_memory_guard():
    """Re-arm the module redirect if something else tore it down.

    The whole test tree shares one process under unittest discovery, and
    mock.patch.stopall() -- called by tests/test_gui_capability_health.py --
    stops every patcher that is currently started, including a module-level one
    that began during collection. The identity check is what makes this safe:
    starting an already-applied patcher would record the mock as its own
    "original" and leave config.load_config patched permanently.
    """
    if config.load_config is not _memory_mock:
        _memory_patcher.start()
    return _memory_tmp.name


def tearDownModule():
    # Stop the patcher before removing the directory, so any late history write
    # still resolves inside it.
    _memory_patcher.stop()
    _memory_tmp.cleanup()


class SystemWatcherTests(unittest.TestCase):
    def setUp(self):
        _arm_memory_guard()
        patcher = mock.patch.object(agent, "note_tool_result")
        patcher.start()
        self.addCleanup(patcher.stop)
        # These tests drive the loop through the text protocol on purpose: they
        # assert engine semantics (grants, DONE checks, batching), not transport.
        p = mock.patch.object(agent, "_autonomous_native_reply",
                              return_value=None)
        p.start()
        self.addCleanup(p.stop)
        self.threads = []
        real_thread = threading.Thread
        self.thread_type = real_thread

        def make_thread(*args, **kwargs):
            thread = real_thread(*args, **kwargs)
            self.threads.append(thread)
            return thread

        patcher = mock.patch.object(system_watcher, "threading", SimpleNamespace(Thread=make_thread))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = mock.patch.object(system_watcher, "Notification")
        self.notification = patcher.start()
        self.addCleanup(patcher.stop)

    def wait_for_watch(self):
        self.assertEqual(len(self.threads), 1)
        self.assertTrue(self.threads[0].daemon)
        self.threads[0].join(timeout=2)
        self.assertFalse(self.threads[0].is_alive(), "One-shot watcher did not terminate")

    def test_battery_polls_every_30_seconds_until_full_then_alerts_once(self):
        samples = [SimpleNamespace(percent=value) for value in (98, 98, 99.5, 100)]
        with mock.patch.object(system_watcher.psutil, "sensors_battery", side_effect=samples), \
                mock.patch.object(system_watcher.time, "sleep") as sleep:
            result = system_watcher.start_watch("battery", 100, "Battery is fully charged!")
            self.wait_for_watch()
        self.assertIn("Watching battery", result)
        self.assertEqual(sleep.call_args_list, [mock.call(30), mock.call(30)])
        self.notification.assert_called_once_with(
            app_id="Agent", title="System monitor", msg="Battery is fully charged!", duration="short")
        self.notification.return_value.show.assert_called_once_with()

    def test_cpu_crossing_threshold_triggers_without_exact_equality(self):
        with mock.patch.object(system_watcher.psutil, "cpu_percent", side_effect=[89, 92]) as cpu, \
                mock.patch.object(system_watcher.time, "sleep") as sleep:
            result = system_watcher.start_watch("cpu", 90, "CPU usage is high")
            self.wait_for_watch()
        self.assertIn("Watching cpu", result)
        self.assertEqual(cpu.call_args_list, [mock.call(interval=1), mock.call(interval=1)])
        sleep.assert_called_once_with(30)
        self.notification.return_value.show.assert_called_once_with()

    def test_ram_at_threshold_alerts_immediately(self):
        with mock.patch.object(system_watcher.psutil, "virtual_memory",
                               side_effect=[SimpleNamespace(percent=80)]), \
                mock.patch.object(system_watcher.time, "sleep") as sleep:
            result = system_watcher.start_watch(" RAM ", "80", "RAM is high")
            self.wait_for_watch()
        self.assertIn("Watching ram", result)
        sleep.assert_not_called()
        self.notification.return_value.show.assert_called_once_with()

    def test_start_returns_while_daemon_is_waiting(self):
        entered = threading.Event()
        release = threading.Event()

        def wait(_seconds):
            entered.set()
            if not release.wait(timeout=2):
                raise RuntimeError("Test did not release watcher")

        with mock.patch.object(system_watcher.psutil, "virtual_memory", side_effect=[
                SimpleNamespace(percent=40), SimpleNamespace(percent=90)]), \
                mock.patch.object(system_watcher.time, "sleep", side_effect=wait):
            try:
                result = system_watcher.start_watch("ram", 90, "High RAM")
                self.assertIn("Watching ram", result)
                self.assertTrue(entered.wait(timeout=1))
                self.assertTrue(self.threads[0].is_alive())
                self.assertTrue(self.threads[0].daemon)
                self.notification.assert_not_called()
            finally:
                release.set()
                for thread in self.threads:
                    thread.join(timeout=2)
        self.notification.return_value.show.assert_called_once_with()

    def test_invalid_requests_do_not_start_threads(self):
        cases = [
            ("disk", 90, "alert"), (None, 90, "alert"),
            ("cpu", -1, "alert"), ("cpu", 101, "alert"),
            ("cpu", "not a number", "alert"), ("cpu", "nan", "alert"),
            ("ram", float("inf"), "alert"), ("cpu", True, "alert"),
            ("ram", None, "alert"), ("ram", 90, "  "), ("ram", 90, None),
        ]
        for args in cases:
            with self.subTest(args=args):
                result = system_watcher.start_watch(*args)
                self.assertTrue(result.startswith("ERROR:"), result)
        self.assertEqual(self.threads, [])
        self.notification.assert_not_called()

    def test_no_battery_fails_before_starting_thread(self):
        with mock.patch.object(system_watcher.psutil, "sensors_battery", return_value=None):
            result = system_watcher.start_watch("battery", 100, "Charged")
        self.assertIn("ERROR:", result)
        self.assertIn("battery", result.lower())
        self.assertEqual(self.threads, [])

    def test_missing_notification_backend_is_reported(self):
        with mock.patch.object(system_watcher, "Notification", None):
            result = system_watcher.start_watch("cpu", 90, "High CPU")
        self.assertIn("ERROR:", result)
        self.assertEqual(self.threads, [])

    def test_sampling_failure_is_logged_and_stops_without_notification(self):
        with mock.patch.object(system_watcher.psutil, "virtual_memory",
                               side_effect=RuntimeError("Sensor unavailable")), \
                self.assertLogs("system_watcher", level="ERROR") as logs:
            system_watcher.start_watch("ram", 80, "RAM alert")
            self.wait_for_watch()
        self.assertIn("Sensor unavailable", "\n".join(logs.output))
        self.notification.assert_not_called()

    def test_task_loop_starts_real_watcher_through_dispatch(self):
        replies = iter([
            '{"tool":"watch_system_condition","input":"ram|80|RAM is high"}',
            'DONE',
            '{"goal_met":true,"reason":"Background RAM watch registered"}',
        ])
        with mock.patch.object(agent, "GROUP_MODE", False), \
                mock.patch.object(agent, "ask_llm_direct", side_effect=lambda _: next(replies)), \
                mock.patch.object(system_watcher.psutil, "virtual_memory",
                                  side_effect=[SimpleNamespace(percent=80)]):
            step_log = agent.run_agent_turn("/task notify me when RAM reaches 80%", [])
            self.wait_for_watch()
        self.assertIn("Watching ram for 80%", "\n".join(step_log))
        self.assertIn("Execution and goal checks passed", "\n".join(step_log))
        self.notification.return_value.show.assert_called_once_with()

    def test_battery_disappearing_stops_and_logs_error(self):
        with mock.patch.object(system_watcher.psutil, "sensors_battery",
                               side_effect=[SimpleNamespace(percent=50), None]), \
                self.assertLogs("system_watcher", level="ERROR") as logs:
            system_watcher.start_watch("battery", 100, "Charged")
            self.wait_for_watch()
        self.assertIn("Battery is no longer available", "\n".join(logs.output))
        self.notification.assert_not_called()

    def test_battery_sensor_failure_is_reported_before_startup(self):
        with mock.patch.object(system_watcher.psutil, "sensors_battery",
                               side_effect=OSError("Battery sensor unavailable")):
            result = system_watcher.start_watch("battery", 100, "Charged")
        self.assertIn("ERROR: Cannot read battery status: Battery sensor unavailable", result)
        self.assertEqual(self.threads, [])

    def test_thread_start_failure_does_not_claim_a_watch_is_active(self):
        with mock.patch.object(self.thread_type, "start", side_effect=RuntimeError("Cannot create thread")):
            result = system_watcher.start_watch("ram", 80, "High RAM")
        self.assertIn("ERROR: Cannot start system watcher: Cannot create thread", result)
        self.notification.assert_not_called()

    def test_notification_failure_is_logged_and_not_retried(self):
        self.notification.return_value.show.side_effect = RuntimeError("Toast service unavailable")
        with mock.patch.object(system_watcher.psutil, "virtual_memory",
                               return_value=SimpleNamespace(percent=90)), \
                self.assertLogs("system_watcher", level="ERROR") as logs:
            system_watcher.start_watch("ram", 80, "RAM alert")
            self.wait_for_watch()
        self.assertIn("Toast service unavailable", "\n".join(logs.output))
        self.notification.return_value.show.assert_called_once_with()


class SystemWatcherToolTests(unittest.TestCase):
    def setUp(self):
        _arm_memory_guard()
        patcher = mock.patch.object(agent, "note_tool_result")
        patcher.start()
        self.addCleanup(patcher.stop)
        agent._clear_turn_route()
        self.addCleanup(agent._clear_turn_route)
        patcher = mock.patch.object(agent, "GROUP_MODE", False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_dispatch_passes_condition_target_and_complete_message(self):
        with mock.patch.object(system_watcher, "start_watch", return_value="Watching battery") as start:
            result = agent.execute_tool({
                "tool": "watch_system_condition", "input": "battery|100|Charged | unplug now"})
        self.assertEqual(result, "Watching battery")
        start.assert_called_once_with("battery", "100", "Charged | unplug now")

    def test_malformed_tool_input_cannot_start_a_watcher(self):
        for value in ("", "battery|100", {"condition": "cpu"}):
            with self.subTest(value=value), \
                    mock.patch.object(system_watcher, "start_watch") as start:
                result = agent.execute_tool({"tool": "watch_system_condition", "input": value})
            self.assertTrue(result.startswith("ERROR:"), result)
            start.assert_not_called()

    def test_notification_requests_route_to_watcher(self):
        for goal in ("notify me when battery reaches 100%", "notify me when CPU goes above 90%",
                     "watch RAM usage and alert at 80%"):
            with self.subTest(goal=goal):
                agent._set_turn_route(goal)
                action, error = agent.parse_action(
                    '{"tool":"watch_system_condition","input":"cpu|90|High CPU"}')
                self.assertIsNone(error)
                self.assertEqual(action["tool"], "watch_system_condition")
        # The `skills` collapse took the watcher spelling out of the advertised
        # line: the name above still routes because `ALIASES` maps it, not because
        # the model is shown it.
        self.assertIn("skills", agent.TOOL_DESCRIPTIONS)
        self.assertNotIn("watch_system_condition", agent.TOOL_DESCRIPTIONS)

    def test_group_mode_cannot_start_a_system_watcher(self):
        with mock.patch.object(agent, "GROUP_MODE", True), \
                mock.patch.object(system_watcher, "start_watch") as start:
            result = agent.execute_tool({"tool": "watch_system_condition", "input": "cpu|90|High CPU"})
        self.assertIn("disabled in group chats", result)
        start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
