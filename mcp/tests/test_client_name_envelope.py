"""#1302, RT-6.51 step 5: the client's name on both MCP revisions. Up to 2025-11-25 it comes in
`initialize`; on 2026-07-28 no initialize comes, and every request carries the name in its
envelope (`params._meta`), read from the first. A later, different name is ignored and logged; a
request on 2026-07-28 with no envelope before any name leaves the name unknown, so a ?owner= join
fails closed and says so (#1275) instead of waiting for good."""
from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

import pytest
from mcp_types import CLIENT_CAPABILITIES_META_KEY, CLIENT_INFO_META_KEY, PROTOCOL_VERSION_META_KEY

from choirbus import server, stats


@pytest.fixture
def fresh(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """No name yet; the join's gate recorded instead of decided."""
    joined: list[str] = []
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_client_kind", "")
    monkeypatch.setattr(server, "_handshake_done", False)
    monkeypatch.setattr(server, "_hook_api", None)
    monkeypatch.setattr(server, "_join_client", lambda name, *_: joined.append(name))
    monkeypatch.setattr(stats, "_client_name", "")
    return joined


def _enveloped(name: str | None, caps: dict[str, Any] | None = None) -> dict[str, Any]:
    meta: dict[str, Any] = {PROTOCOL_VERSION_META_KEY: "2026-07-28",
                            CLIENT_CAPABILITIES_META_KEY: caps or {"elicitation": {"url": {}}}}
    if name is not None:
        meta[CLIENT_INFO_META_KEY] = {"name": name, "version": "2.1.400"}
    return {"_meta": meta}


async def _call(method: str, params: dict[str, Any], protocol: str = "2026-07-28") -> list[str]:
    seen: list[str] = []

    async def next_(ctx: Any) -> dict[str, Any]:
        seen.append(ctx.method)
        return {}

    await server._note_client(SimpleNamespace(method=method, params=params, protocol_version=protocol,
                                              session=SimpleNamespace(client_capabilities=None)), next_)
    return seen


@pytest.mark.asyncio
async def test_on_2026_07_28_the_first_requests_envelope_names_the_client(fresh: list[str],
                                                                          caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="choirbus.server")
    assert await _call("tools/list", _enveloped("claude-code")) == ["tools/list"]
    assert server._client_named and server._client_kind == "claude-code" and server._handshake_done
    assert fresh == ["claude-code"] and stats.client_name() == "claude-code"
    # the start's line: the revision and the dialog modes the client offers
    assert "client claude-code, MCP 2026-07-28, elicitation: url" in caplog.text


@pytest.mark.asyncio
async def test_on_2025_11_25_initialize_names_the_client_and_logs_its_modes(fresh: list[str],
                                                                            caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="choirbus.server")
    await _call("initialize", {"protocolVersion": "2025-11-25", "clientInfo": {"name": "claude-code"},
                               "capabilities": {"elicitation": {"form": {}, "url": {}}}}, protocol="2025-11-25")
    assert server._client_kind == "claude-code" and fresh == ["claude-code"]
    assert not server._handshake_done  # notifications/initialized ends the handshake there
    assert "client claude-code, MCP 2025-11-25, elicitation: form, url" in caplog.text
    # later requests carry no envelope there: nothing is read again
    await _call("tools/list", {}, protocol="2025-11-25")
    assert fresh == ["claude-code"]


@pytest.mark.asyncio
async def test_a_later_different_name_is_ignored_and_logged(fresh: list[str],
                                                            caplog: pytest.LogCaptureFixture) -> None:
    await _call("tools/list", _enveloped("claude-code"))
    await _call("tools/call", _enveloped("claude-code"))  # the same name: nothing to say
    assert "ignored" not in caplog.text
    await _call("tools/call", _enveloped("cursor"))
    assert server._client_kind == "claude-code" and fresh == ["claude-code"]
    assert "a later name 'cursor' ignored, the session keeps 'claude-code'" in caplog.text


@pytest.mark.asyncio
async def test_an_envelope_without_a_name_names_nothing_and_a_later_one_counts(
        fresh: list[str], caplog: pytest.LogCaptureFixture) -> None:
    """Review of #1303: an envelope without clientInfo does not fix the name as unknown; the
    login waits and says so (#1275), and a later envelope with a name names the client."""
    caplog.set_level(logging.INFO, logger="choirbus.server")
    await _call("tools/list", _enveloped(None))
    assert not server._client_named and fresh == [] and server._handshake_done
    assert "no clientInfo in the envelope" in caplog.text
    await _call("tools/call", _enveloped("claude-code"))
    assert server._client_kind == "claude-code" and fresh == ["claude-code"]


@pytest.mark.asyncio
async def test_on_2026_07_28_a_notification_names_nothing(fresh: list[str]) -> None:
    """Review of #1303: a notification before the first request (a cancel) carries no envelope:
    it names nothing and ends no login."""
    await _call("notifications/cancelled", {"requestId": 1})
    assert not server._client_named and fresh == []
    await _call("tools/list", _enveloped("claude-code"))
    assert fresh == ["claude-code"]


@pytest.mark.asyncio
async def test_on_2025_11_25_a_request_before_initialize_names_nothing(fresh: list[str]) -> None:
    await _call("tools/list", {}, protocol="2025-11-25")
    assert not server._client_named and fresh == []


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,named_by", [("2026-07-28", "the envelope"), ("legacy", "initialize")])
async def test_through_the_sdks_client_both_revisions_name_the_client(fresh: list[str], mode: str,
                                                                      named_by: str) -> None:
    """The middleware as server.mcp carries it, behind the MCP SDK's own client on each revision."""
    from mcp.client import Client
    from mcp.server.mcpserver import MCPServer
    app = MCPServer("name-test")
    app._lowlevel_server.middleware.append(server._note_client)

    @app.tool()
    async def ping() -> str:
        return "pong"

    async with Client(app, mode=mode) as client:
        await client.call_tool("ping", {})
    assert server._client_named and fresh and fresh[0] == server._client_kind != "", named_by
