import asyncio
import importlib
import importlib.util
import socket
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch


FIXTURE = Path(__file__).parent / "fixtures" / "phase5_mcp_server.py"


class ServerConfigTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("mcp_client"),
                             "Phase 5 MCP client is missing")
        self.module = importlib.import_module("mcp_client")
        self.Config = self.module.ServerConfig

    def test_disabled_by_default(self):
        config = self.Config("local", command=sys.executable)
        self.assertFalse(config.enabled)

    def test_rejects_invalid_settings_before_launch(self):
        bad = [
            {"name": "../bad"}, {"name": "A"},
            {"name": "x", "timeout": 0}, {"name": "x", "timeout": True},
            {"name": "x", "timeout": float("nan")},
            {"name": "x", "enabled": "yes"},
            {"name": "x", "transport": "shell"},
            {"name": "x", "args": "one string"},
            {"name": "x", "env": {"TOKEN": "literal-secret-value"}},
        ]
        for settings in bad:
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.Config(command=sys.executable, **settings)

    def test_http_requires_tls_except_loopback_and_no_url_credentials(self):
        for url in ("http://example.com/mcp", "https://user:pass@example.com/mcp",
                    "file:///tmp/server", "https://example.com/mcp?token=secret"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.Config("remote", transport="http", url=url)
        self.Config("local", transport="http", url="http://127.0.0.1:12345/mcp")
        self.Config("remote", transport="http", url="https://example.com/mcp")

    def test_secrets_are_resolved_only_from_environment(self):
        config = self.Config("local", command=sys.executable,
                             env={"TOOL_TOKEN": "PHASE5_TOKEN"})
        with patch.dict("os.environ", {"PHASE5_TOKEN": "synthetic-secret"}):
            self.assertEqual(config.environment(), {"TOOL_TOKEN": "synthetic-secret"})
        self.assertNotIn("synthetic-secret", repr(config))
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(self.module.MCPUnavailable) as caught:
                config.environment()
        self.assertNotIn("synthetic-secret", str(caught.exception))


class SDKAbsenceTests(unittest.IsolatedAsyncioTestCase):
    """The degraded path has to be proven in the environment that lacks the SDK.

    Every transport leg below is gated on `find_spec("mcp")`, so in the app
    interpreter they skip and the suite reports green without ever touching a
    server. This leg runs everywhere and pins the contract that unconfigured
    MCP reads as an unavailable capability, never an import crash.
    """

    def setUp(self):
        self.module = importlib.import_module("mcp_client")

    async def test_missing_sdk_degrades_to_unavailable(self):
        config = self.module.ServerConfig(
            "ghost", enabled=True, command=sys.executable, args=("-c", "pass"), timeout=5)
        with patch.dict("sys.modules", {"mcp": None}):
            with self.assertRaisesRegex(self.module.MCPUnavailable, "unavailable"):
                await self.module.MCPClient(config).list_tools()

    def test_client_imports_without_the_sdk(self):
        # `mcp_host` imports the SDK nowhere at module scope, which is what lets
        # `tests.test_mcp_metadata` exercise the host legs in the app
        # interpreter with the SDK absent. Asserting it here keeps the reason for
        # that suite's coverage explicit if a top-level import is ever added.
        probe = ("import sys; sys.modules['mcp'] = None; "
                 "import mcp_client, mcp_host; print('imported')")
        done = subprocess.run([sys.executable, "-c", probe], capture_output=True,
                              text=True, cwd=str(Path(__file__).resolve().parents[1]))
        self.assertEqual(done.returncode, 0, done.stderr[-400:])
        self.assertIn("imported", done.stdout)


@unittest.skipUnless(importlib.util.find_spec("mcp"), "Run in the isolated Phase 5 MCP environment")
class MCPTransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("mcp_client"),
                             "Phase 5 MCP client is missing")
        self.module = importlib.import_module("mcp_client")
        self.config = self.module.ServerConfig(
            "fixture", enabled=True, command=sys.executable,
            args=(str(FIXTURE), "stdio"), timeout=10)
        self.client = self.module.MCPClient(self.config)

    async def test_stdio_lists_and_calls_real_server(self):
        tools = await self.client.list_tools()
        self.assertEqual({tool["name"] for tool in tools},
                         {"echo", "hostile", "write_marker", "environment", "hang", "crash"})
        result = await self.client.call_tool("echo", {"text": "hello"})
        self.assertFalse(result["isError"])
        self.assertEqual(result["content"][0]["text"], "echo:hello")

    async def test_disabled_server_never_launches(self):
        config = self.module.ServerConfig("disabled", command="nonexistent-phase5-command")
        with self.assertRaisesRegex(self.module.MCPUnavailable, "disabled"):
            await self.module.MCPClient(config).list_tools()

    async def test_pre_cancelled_operation_never_launches(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(InterruptedError):
            await self.client.list_tools(stop_event=stop)

    async def test_hung_initialization_times_out(self):
        config = self.module.ServerConfig(
            "hung", enabled=True, command=sys.executable,
            args=("-c", "import time; time.sleep(60)"), timeout=0.3)
        started = time.monotonic()
        with self.assertRaisesRegex(self.module.MCPUnavailable, "timed out"):
            await self.module.MCPClient(config).list_tools()
        self.assertLess(time.monotonic() - started, 6)

    async def test_crash_is_unavailable_and_next_request_recovers(self):
        with self.assertRaises(self.module.MCPUnavailable) as caught:
            await self.client.call_tool("crash", {})
        self.assertNotIn("Traceback", str(caught.exception))
        result = await self.client.call_tool("echo", {"text": "still alive"})
        self.assertEqual(result["content"][0]["text"], "echo:still alive")

    async def test_stop_cancels_running_server(self):
        stop = threading.Event()
        async def cancel():
            await asyncio.sleep(1)
            stop.set()
        cancellation = asyncio.create_task(cancel())
        started = time.monotonic()
        try:
            with self.assertRaises(InterruptedError):
                await self.client.call_tool("hang", {}, stop_event=stop)
        finally:
            await cancellation
        self.assertLess(time.monotonic() - started, 6)

    async def test_environment_references_reach_subprocess(self):
        config = self.module.ServerConfig(
            "fixture", enabled=True, command=sys.executable,
            args=(str(FIXTURE), "stdio"), env={"CHILD_TEST": "PARENT_TEST"}, timeout=10)
        with patch.dict("os.environ", {"PARENT_TEST": "synthetic-value"}):
            result = await self.module.MCPClient(config).call_tool("environment", {"name": "CHILD_TEST"})
        self.assertEqual(result["content"][0]["text"], "synthetic-value")

    async def test_streamable_http_lists_and_calls_real_server(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        process = subprocess.Popen(
            [sys.executable, str(FIXTURE), "streamable-http", str(port)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while True:
                self.assertIsNone(process.poll(), "HTTP test server exited before readiness")
                try:
                    reader, writer = await asyncio.open_connection("127.0.0.1", port)
                    writer.close()
                    await writer.wait_closed()
                    break
                except OSError:
                    self.assertLess(time.monotonic(), deadline, "HTTP server did not start")
                    await asyncio.sleep(0.05)
            config = self.module.ServerConfig(
                "http_fixture", enabled=True, transport="http",
                url=f"http://127.0.0.1:{port}/mcp", timeout=10)
            client = self.module.MCPClient(config)
            self.assertIn("echo", {tool["name"] for tool in await client.list_tools()})
            result = await client.call_tool("echo", {"text": "http"})
            self.assertEqual(result["content"][0]["text"], "echo:http")
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
