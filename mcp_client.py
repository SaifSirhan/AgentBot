"""Bounded MCP exchanges; runtime authorization belongs in the host adapter."""

import asyncio
import math
import os
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from types import MappingProxyType
from urllib.parse import urlsplit


_NAME = re.compile(r"[a-z][a-z0-9_]{0,31}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_HEADER_NAME = re.compile(r"[A-Za-z0-9-]+")


class MCPUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class ServerConfig:
    name: str
    enabled: bool = False
    transport: str = "stdio"
    command: str = ""
    args: tuple[str, ...] = ()
    url: str = ""
    env: dict = field(default_factory=dict, repr=False)
    headers: dict = field(default_factory=dict, repr=False)
    timeout: float = 30

    def __post_init__(self):
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name) or "__" in self.name:
            raise ValueError("invalid MCP server name")
        if not isinstance(self.enabled, bool):
            raise ValueError("MCP enabled must be boolean")
        if (isinstance(self.timeout, bool) or not isinstance(self.timeout, (int, float))
                or not math.isfinite(self.timeout) or not 0 < self.timeout <= 300):
            raise ValueError("MCP timeout must be between 0 and 300 seconds")
        if self.transport not in ("stdio", "http"):
            raise ValueError("MCP transport must be stdio or http")
        if (not isinstance(self.args, (list, tuple))
                or any(not isinstance(arg, str) or "\0" in arg for arg in self.args)):
            raise ValueError("MCP args must be a list of strings")
        object.__setattr__(self, "args", tuple(self.args))
        if self.transport == "stdio":
            if not isinstance(self.command, str) or not self.command.strip() or "\0" in self.command:
                raise ValueError("MCP stdio requires a command")
            if self.url or self.headers:
                raise ValueError("MCP stdio cannot use HTTP options")
        else:
            if not isinstance(self.url, str):
                raise ValueError("MCP HTTP requires a URL")
            parsed = urlsplit(self.url)
            local = parsed.hostname in ("localhost", "127.0.0.1", "::1")
            if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment
                    or not (parsed.scheme == "https" or (parsed.scheme == "http" and local))):
                raise ValueError("MCP HTTP requires HTTPS (or loopback HTTP), without URL credentials")
            if self.command or self.args or self.env:
                raise ValueError("MCP HTTP cannot use process options")
        for attr, key_pattern in (("env", _ENV_NAME), ("headers", _HEADER_NAME)):
            mapping = getattr(self, attr)
            if not isinstance(mapping, dict):
                raise ValueError("MCP secret references must be a mapping")
            if any(not isinstance(key, str) or not key_pattern.fullmatch(key)
                   or not isinstance(value, str) or not _ENV_NAME.fullmatch(value)
                   for key, value in mapping.items()):
                raise ValueError("MCP secrets must reference environment variable names")
            object.__setattr__(self, attr, MappingProxyType(dict(mapping)))

    def _resolve(self, references):
        result = {}
        for key, source in references.items():
            value = os.environ.get(source)
            if value is None:
                raise MCPUnavailable(f"MCP server {self.name}: required environment variable is missing")
            result[key] = value
        return result

    def environment(self):
        return self._resolve(self.env)

    def http_headers(self):
        return self._resolve(self.headers)


class MCPClient:
    def __init__(self, config: ServerConfig):
        self.config = config

    async def list_tools(self, *, stop_event=None):
        return await self._request("list", stop_event=stop_event)

    async def call_tool(self, name, arguments, *, stop_event=None):
        return await self._request("call", name, arguments, stop_event=stop_event)

    async def _exchange(self, operation, name, arguments):
        from mcp import ClientSession, StdioServerParameters, types
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client

        config = self.config
        async with AsyncExitStack() as stack:
            if config.transport == "stdio":
                stderr = stack.enter_context(open(os.devnull, "w"))
                streams = await stack.enter_async_context(stdio_client(
                    StdioServerParameters(command=config.command, args=list(config.args),
                                          env=config.environment()), errlog=stderr))
            else:
                import httpx2
                http = await stack.enter_async_context(httpx2.AsyncClient(
                    headers=config.http_headers(), timeout=config.timeout,
                    follow_redirects=False, trust_env=False))
                streams = await stack.enter_async_context(
                    streamable_http_client(config.url, http_client=http))
            session = await stack.enter_async_context(ClientSession(
                streams[0], streams[1], read_timeout_seconds=config.timeout))
            await session.initialize()
            if operation == "call":
                result = await session.call_tool(name, arguments=arguments)
                return result.model_dump(mode="json", by_alias=True)
            tools = []
            cursor = None
            seen = set()
            while True:
                params = types.PaginatedRequestParams(cursor=cursor) if cursor else None
                result = await session.list_tools(params=params)
                tools.extend(tool.model_dump(mode="json", by_alias=True) for tool in result.tools)
                if len(tools) > 10000:
                    raise MCPUnavailable("MCP tool inventory exceeds the safety limit")
                cursor = result.next_cursor
                if not cursor:
                    return tools
                if cursor in seen or len(seen) >= 100:
                    raise MCPUnavailable("MCP tool pagination did not finish")
                seen.add(cursor)

    async def _request(self, operation, name=None, arguments=None, *, stop_event=None):
        if not self.config.enabled:
            raise MCPUnavailable(f"MCP server {self.config.name} is disabled")
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("MCP operation stopped")

        async def stopped():
            while stop_event is None or not stop_event.is_set():
                await asyncio.sleep(0.05)

        exchange = asyncio.create_task(self._exchange(operation, name, arguments))
        cancellation = asyncio.create_task(stopped())
        try:
            done, _ = await asyncio.wait(
                (exchange, cancellation), timeout=self.config.timeout,
                return_when=asyncio.FIRST_COMPLETED)
            if cancellation in done:
                raise InterruptedError("MCP operation stopped")
            if exchange not in done:
                raise MCPUnavailable(f"MCP server {self.config.name} timed out")
            return exchange.result()
        except (MCPUnavailable, InterruptedError):
            raise
        except Exception:
            raise MCPUnavailable(f"MCP server {self.config.name} is unavailable") from None
        finally:
            for task in (exchange, cancellation):
                if not task.done():
                    task.cancel()
            await asyncio.gather(exchange, cancellation, return_exceptions=True)
