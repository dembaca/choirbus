"""A Codex stdio server stays private to one thread even inside a shared app server."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import anyio
import pytest
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp_types import (CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY, INVALID_REQUEST,
                       PROTOCOL_VERSION_META_KEY, JSONRPCNotification, JSONRPCRequest, JSONRPCResponse)

from choirbus import codexwake, server, stats


FIRST = "019abcd0-0000-7000-8000-0123456789ab"
SECOND = "019abcd0-0000-7000-8000-0123456789ac"
LEGACY = "2025-06-18"
MODERN = "2026-07-28"
CAPS = {"elicitation": {"url": {}}}


async def send(stream: Any, message: Any) -> None:
    await stream.send(SessionMessage(message=message))


async def receive(stream: Any) -> dict[str, Any]:
    with anyio.fail_after(5):
        item = await stream.receive()
    return item.message.model_dump(by_alias=True, exclude_none=True)


def request(rid: int, method: str, params: dict[str, Any]) -> JSONRPCRequest:
    return JSONRPCRequest(jsonrpc="2.0", id=rid, method=method, params=params)


def discover(name: str) -> JSONRPCRequest:
    return request(1, "server/discover", {"_meta": {
        PROTOCOL_VERSION_META_KEY: MODERN, CLIENT_INFO_META_KEY: {"name": name, "version": "test"},
        CLIENT_CAPABILITIES_META_KEY: CAPS,
    }})


@pytest.fixture
def plain(monkeypatch: pytest.MonkeyPatch) -> MCPServer:
    app = MCPServer("isolated-test")
    app._lowlevel_server.middleware.append(server._note_client)
    monkeypatch.setattr(server, "mcp", app)
    monkeypatch.setattr(server, "PUSH", False)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_client_kind", "")
    monkeypatch.setattr(server, "_handshake_done", False)
    monkeypatch.setattr(server, "_hook_api", None)
    monkeypatch.setattr(server, "_join_client", lambda *_: None)
    monkeypatch.setattr(server, "_codex_listener", codexwake.Listener())
    monkeypatch.setattr(stats, "_client_name", "")
    return app


@pytest.mark.anyio
async def test_codex_probe_falls_back_on_the_same_stdio_connection_and_can_elicit(plain: MCPServer) -> None:
    @plain.tool()
    async def dialog(ctx: Context) -> str:
        answer = await ctx.elicit_url("Continue in your browser", "https://example.test/continue", "test")
        return answer.action

    async with create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)):
        async with anyio.create_task_group() as tg:
            tg.start_soon(server.serve, s_read, s_write)
            await send(c_write, discover("codex-mcp-client"))
            assert (await receive(c_read))["error"]["code"] == INVALID_REQUEST
            assert not server._client_named

            await send(c_write, request(2, "initialize", {"protocolVersion": LEGACY, "capabilities": CAPS,
                                                        "clientInfo": {"name": "codex-mcp-client", "version": "test"}}))
            assert (await receive(c_read))["result"]["protocolVersion"] == LEGACY
            await send(c_write, JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
            await send(c_write, request(3, "tools/call", {"name": "dialog", "arguments": {}}))
            prompt = await receive(c_read)
            assert prompt["method"] == "elicitation/create" and prompt["params"]["mode"] == "url"
            await send(c_write, JSONRPCResponse(jsonrpc="2.0", id=prompt["id"], result={"action": "accept"}))
            final = await receive(c_read)
            assert final["id"] == 3 and final["result"]["content"][0]["text"] == "accept"
            await send(c_write, request(4, "tools/call", {"name": "dialog", "arguments": {},
                                                         "_meta": {"threadId": FIRST}}))
            prompt = await receive(c_read)
            assert prompt["method"] == "elicitation/create"
            await send(c_write, JSONRPCResponse(jsonrpc="2.0", id=prompt["id"], result={"action": "accept"}))
            assert (await receive(c_read))["id"] == 4
            assert server._codex_listener.thread == FIRST
            await send(c_write, request(5, "tools/call", {"name": "dialog", "arguments": {},
                                                         "_meta": {"threadId": SECOND}}))
            mismatch = await receive(c_read)
            assert mismatch["id"] == 5 and mismatch["error"]["code"] == INVALID_REQUEST
            assert "codex --no-daemon" in mismatch["error"]["message"]
            assert server._codex_listener.thread == FIRST
            tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_another_client_can_still_negotiate_modern_stdio(plain: MCPServer) -> None:
    async with create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)):
        async with anyio.create_task_group() as tg:
            tg.start_soon(server.serve, s_read, s_write)
            await send(c_write, discover("opencode"))
            assert MODERN in (await receive(c_read))["result"]["supportedVersions"]
            assert server._client_kind == "opencode"
            tg.cancel_scope.cancel()


@pytest.mark.anyio
async def test_non_codex_client_can_still_initialize_and_call_tools(plain: MCPServer) -> None:
    @plain.tool()
    async def probe() -> str:
        return "ok"

    async with create_client_server_memory_streams() as ((c_read, c_write), (s_read, s_write)):
        async with anyio.create_task_group() as tg:
            tg.start_soon(server.serve, s_read, s_write)
            await send(c_write, request(1, "initialize", {"protocolVersion": LEGACY, "capabilities": {},
                                                         "clientInfo": {"name": "vibe", "version": "test"}}))
            assert (await receive(c_read))["result"]["protocolVersion"] == LEGACY
            await send(c_write, JSONRPCNotification(jsonrpc="2.0", method="notifications/initialized"))
            await send(c_write, request(2, "tools/call", {"name": "probe", "arguments": {}}))
            assert (await receive(c_read))["result"]["content"][0]["text"] == "ok"
            assert server._client_kind == "vibe"
            tg.cancel_scope.cancel()


@pytest.mark.asyncio
async def test_a_second_verified_hook_thread_is_refused_and_first_keeps_the_server(plain: MCPServer) -> None:
    server._client_kind = "codex-mcp-client"
    ctx = Mock()
    ctx.request_context.params = {"_meta": {"threadId": FIRST}}
    await server.codex_turn(ctx, "prompt", SECOND)  # argument alone cannot take the listener
    assert not server._codex_listener.thread
    await server.codex_turn(ctx, "prompt", FIRST)
    ctx.request_context.params = {"_meta": {"threadId": SECOND}}
    with pytest.raises(ToolError, match="codex --no-daemon"):
        await server.codex_turn(ctx, "prompt", SECOND)
    assert server._codex_listener.thread == FIRST
