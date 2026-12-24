"""RT-6.18 step 13, RT-6.10 step 8: a session with a NATS side registers no Mattermost bot and holds
no token: plan B is the only plan (ADR-032 point 1), no record is waited for. The MCP server's
session_start and its start settle the session (identity.settle) when every channel of the
session has a NATS side with a home (compose.has_nats_side; no CB_NATS_HOMES since #1326).

Unit tests on a fake bus, and, with CB_TEST_NATS=1 and CB_NATS_SERVER, against a real nats-server
whose records the test publishes as the login service does, with a registrar that records calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeBus, FakeRegistrar
from test_natsbus import _login_service
from test_planb_piece12 import rig  # noqa: F401 — the real nats-server's fixture

from choirbus import compose, hookapi, identity, lease, sandbox, server, stats
from choirbus.nats_port import NatsPort
from choirbus.natsbus import NatsSettings

ALL = frozenset(range(1, 14))
CHANNELS = ("home", "guest", "lobby")


@dataclass
class Bus:
    """What bot_needed reads of a natsbus.NatsBus: its channels, whether it is connected and
    has read the presence replay, and the plan B pieces of each channel's record (as the bus
    holds them: a stale record reads as none)."""

    pieces: dict[str, frozenset[int]] = field(default_factory=lambda: {c: ALL for c in CHANNELS})
    channels: list[str] = field(default_factory=lambda: list(CHANNELS))
    connected: bool = True
    synced: bool = True
    dm_source: Any = None
    shown_source: Any = None
    # the credential's granted channels (name -> id); None while no record was read (#428)
    granted: dict[str, str] | None = None

    def channel_ids(self) -> dict[str, str] | None:
        return self.granted

    def planb_pieces(self, channel: str) -> frozenset[int]:
        return self.pieces.get(channel, frozenset()) if channel in self.channels else frozenset()

    def presence_soon(self) -> None:
        pass


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Any:
    identity.reset()
    monkeypatch.setenv("CB_NATS_HOMES", "home guest lobby")
    monkeypatch.delenv("CB_MM_STATS_CHANNEL", raising=False)
    monkeypatch.delenv("CB_MM_STATS_CHANNEL", raising=False)
    yield
    identity.reset()


def _inner() -> FakeBus:
    inner = FakeBus(FakeRegistrar())
    inner.token = None  # no bot yet
    inner.work_channel_name = "home"
    inner.guest_channel_names = ["guest"]  # type: ignore[attr-defined]
    inner.channel_name = "lobby"
    return inner


def _port(bus: Bus | None = None, inner: FakeBus | None = None) -> tuple[NatsPort, FakeBus, Bus]:
    inner = inner or _inner()
    settings = NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=("guest",), lobby=True,
                            lobby_channel="lobby")
    port = NatsPort(settings, ("home",))  # type: ignore[arg-type]
    bus = bus or Bus()
    port.use_bus(bus)  # type: ignore[arg-type]
    return port, inner, bus


# --- who may be on the bus -----------------------------------------------------------

def test_a_nats_side_may_be_on_the_bus_whatever_cb_nats_homes_says(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1326: no list decides; a CB_NATS_HOMES a console before 0.132.0 serves leaves a guest in."""
    port, _, _ = _port()
    assert compose.has_nats_side(port)
    monkeypatch.setenv("CB_NATS_HOMES", "home lobby")
    assert compose.has_nats_side(port)  # the guest is not listed: no matter


async def test_a_bus_starts_without_the_bots_id() -> None:
    port, inner, _ = _port()
    assert await port._bot_id() == ""  # no session holds a bot (ADR-032): the key is the NATS name


# --- without the bot: what needs Mattermost fails closed --------------------------------------





# --- the MCP server without corral (RT-6.10 step 8) -------------------------------------------

@pytest.fixture
def mcp(monkeypatch: pytest.MonkeyPatch) -> Any:
    for name, value in (("STALE", ""), ("_client", None), ("_inbox", None), ("_client_named", True),
                        ("_adopt_tried", True), ("_roots_pending", False), ("_handshake_done", True)):
        monkeypatch.setattr(server, name, value)
    for marker in sandbox.SANDBOX_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.setattr(stats, "_uid", "")

    def use(port: NatsPort) -> None:
        monkeypatch.setattr(server, "_client", compose.Remembered(port))  # type: ignore[arg-type]

    return use


async def test_session_start_registers_no_bot_when_all_is_on(
        mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    port, inner, bus = _port()
    mcp(port)
    out = json.loads(await server.session_start("x"))
    assert out["registered"] is False and "no Mattermost bot" in out["no_bot"]
    assert inner.registrar.calls == []
    again = json.loads(await server.session_start("x"))  # kept for the session
    assert again["registered"] is False and inner.registrar.calls == []


    # #527 row 9: on the bus as the hook API's gate reads it - without its NATS name the bus is
    # not up, and the decision alone does not say otherwise. #1275: no login runs here, so the
    # reason says so instead of "waiting for the NATS login".
    info = json.loads(await server.bus_info())
    assert info["on_bus"] is False and info["reason"] == "no NATS login runs in this session"
    assert info["login"] == {"state": "none", "reason": "no NATS login runs in this session"}
    bus.name = "a" * 25  # type: ignore[attr-defined]  # the NATS name the credential gave
    info = json.loads(await server.bus_info())
    assert info["on_bus"] is False  # the bus has its name, but no channel record came yet (RT-6.48 step 20)
    bus.channel_ids = lambda: {"home": "h" * 26}  # type: ignore[attr-defined]  # the record came
    port._up = True
    info = json.loads(await server.bus_info())
    assert info["on_bus"] is True and "bot" not in info and info["home"] == "home"
    assert "reason" not in info
    # #429 point 6: the runbook's "Crown election" row reads bus_info.crown, also without a bot.
    assert info["crown"] is False

    async def crowned(_client: Any, _name: str, **kw: Any) -> bool:
        assert kw == {"wait": False}  # bus_info, a diagnosis, never waits for the view (#1577)
        return True

    monkeypatch.setattr(lease, "crown_here", crowned)
    monkeypatch.setattr(identity, "nats_name", lambda _client: "agent-name")
    info = json.loads(await server.bus_info())
    assert info["nats_name"] == "agent-name" and info["crown"] == "~home"


async def test_in_a_corral_sandbox_session_start_decides_before_it_refuses(
        mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.18, RT-6.10 step 8 (plan B piece 14d, review of #365): with the host process gone,
    session_start decides in a corral sandbox as anywhere. Every channel in CB_NATS_HOMES and
    every piece on: held, no refusal and no registration. With a piece off the sandbox refusal is
    as before (test_in_a_corral_sandbox_session_start_never_registers)."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    port, inner, _ = _port()
    mcp(port)
    monkeypatch.setenv("CORRAL_SANDBOX", "1")  # the fixture cleared the markers
    out = json.loads(await server.session_start("x"))
    assert out["registered"] is False and "no Mattermost bot" in out["no_bot"] and "refused" not in out
    assert inner.registrar.calls == []


async def test_in_a_corral_sandbox_session_start_never_registers(
        mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.18 step 13 after the flip (plan B piece 14c-2c), inside a corral sandbox:
    session_start registers nothing from inside and calls no registrar; the registration secret
    never reaches the sandbox."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    port, inner, _ = _port()
    mcp(port)
    out = json.loads(await server.session_start("x"))
    assert out["registered"] is False and ("refused" in out or "no_bot" in out), out
    assert inner.registrar.calls == []


async def test_in_a_corral_sandbox_the_server_decides_at_its_start(
        mcp: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.18 step 13, plan B piece 14d: nobody calls session_start for a corral session, so the
    server's start (`_nats_start`) decides: the session holds no bot, and no registrar is
    called."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    port, inner, _ = _port()
    mcp(port)

    async def started(_client: object) -> None:
        return None

    monkeypatch.setattr(compose, "start_nats", started)
    with caplog.at_level(logging.INFO):
        await server._nats_start()
    assert inner.registrar.calls == []
    assert "a bot is needed" not in caplog.text


async def test_outside_a_sandbox_the_server_decides_at_its_start_too(
        mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.18 step 13: a plain session (no corral) with every channel and piece on is decided at
    the server's start as well; no registrar call, and session_start then keeps the decision."""
    port, inner, _ = _port()
    mcp(port)

    async def started(_client: object) -> None:
        return None

    monkeypatch.setattr(compose, "start_nats", started)
    await server._nats_start()
    assert inner.registrar.calls == []
    out = json.loads(await server.session_start("x"))
    assert out["registered"] is False and "no_bot" in out and inner.registrar.calls == []


async def test_session_start_with_a_channel_left_out_of_cb_nats_homes_registers_nothing(
        mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-032 (#831), #1326: no session registers a bot, and a channel a CB_NATS_HOMES leaves out
    no longer keeps it off: session_start answers no_bot at once, nothing reaches the registrar."""
    monkeypatch.setenv("CB_NATS_HOMES", "home")
    port, inner, _ = _port()  # the guest and the lobby not listed
    mcp(port)
    out = json.loads(await asyncio.wait_for(server.session_start("x"), 5))
    assert out["registered"] is False and "no_bot" in out
    assert inner.registrar.calls == []


# --- against a real nats-server (CB_TEST_NATS=1) ----------------------------------------------

async def _real(rig: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,  # noqa: F811
                pieces: dict[str, list[int]]) -> tuple[NatsPort, FakeBus]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    for ch, ps in pieces.items():
        await rig.admin.publish(f"presence.planb.{ch}.v1", json.dumps({"v": 1, "channel": ch, "pieces": ps}).encode())
    name = rig.names["alice"]
    await rig.admin.publish(f"presence.directory.{name}.v1", json.dumps(
        {"v": 1, "agent": name, "channels": {"home": "h" * 26, "guest": "g" * 26, "lobby": "l" * 26},
         "iat": 1, "exp": 2 ** 40}).encode())
    await rig.admin.flush()
    await _login_service(rig.admin, name, list(CHANNELS), {})
    inner = _inner()
    settings = NatsSettings(servers=(rig.url,), home="home", guests=("guest",), lobby=True, lobby_channel="lobby")
    port = NatsPort(settings, ("home",), bus_options={"heartbeat_sec": 0.2})  # type: ignore[arg-type]
    assert compose.has_nats_side(port)
    await asyncio.wait_for(port.start(rig.logins["alice"], owner="alice"), 20)
    return port, inner


async def test_real_nats_all_on_registers_nothing(rig: Any, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                  tmp_path: Path) -> None:
    port, inner = await _real(rig, monkeypatch, tmp_path, {c: sorted(ALL) for c in CHANNELS})
    try:
        identity.settle(port)
        assert inner.registrar.calls == [] and inner.token is None
    finally:
        await port.stop()


# --- bus_info and session_end without a bot -----------------------------------------------------







def test_bus_info_says_how_to_get_on_while_the_login_waits(monkeypatch) -> None:
    """#637: while the session waits for the NATS login, bus_info's `how` points at the
    login, not at the sandbox's refusal ("no bus here … Tell your human"), which
    read as an error at the moment a person follows the quick start's login step."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    monkeypatch.setattr(server, "STALE", "")
    monkeypatch.setattr(server.hostsettings, "gate", lambda: "")
    monkeypatch.setattr(compose, "has_nats_side", lambda client: True)
    assert server._off_how(object()) == server.LOGIN_HOW
    assert "refused" not in server.LOGIN_HOW and "Tell your human" not in server.LOGIN_HOW
    monkeypatch.setattr(compose, "has_nats_side", lambda client: False)
    assert server._off_how(object()).startswith("no bus here")
    assert identity.NO_BOT_STATE.startswith("no Mattermost bot") and "restart" not in identity.NO_BOT_STATE


async def test_bus_info_without_a_client_is_off_the_bus(mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def stale() -> Any:
        raise RuntimeError("a stale copy")
    monkeypatch.setattr(server, "_get_client", stale)
    info = json.loads(await server.bus_info())
    assert info["on_bus"] is False and info["reason"] == "a stale copy"


async def test_session_end_without_a_bot_says_why(mcp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-032 (#831): session_end has no bot to unregister: it closes the inbox and says so,
    also with an old bot's name in the environment."""
    monkeypatch.setenv("MM_REG_BOT_NAME", "host-proj-abc")
    chat = FakeBus(FakeRegistrar())
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    assert json.loads(await server.session_end()) == {"ok": True, "ended": ""}


async def test_on_the_bus_another_installations_server_is_still_warned_of(
        mcp: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.17, #1454: bus_info and session_start of a server on the bus carry the warning about
    another installation's server that holds the folder's endpoint file."""
    for name in ("CLAUDE_CODE_SESSION_ID", "CLAUDE_PROJECT_DIR", "CURSOR_PROJECT_DIR", "OPENCODE_SESSION_ID",
                 "PI_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CB_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("CB_JOIN_URL", "https://console-b.example.org/join")
    theirs = hookapi.file_path()
    theirs.parent.mkdir(parents=True)
    theirs.write_text(f"CB_BUS_KEY={'k' * 32}\nCB_BUS_PID={os.getpid()}\n"
                      "CB_BUS_CONSOLE=https://console-a.example.org:443\n")
    monkeypatch.setattr(hookapi, "_runs", lambda *_: True)  # the first server answers

    async def no_client() -> None:
        return None

    api = hookapi.HookAPI(no_client)
    await api.start()
    try:
        monkeypatch.setattr(server, "_hook_api", api)
        port, _, bus = _port()
        mcp(port)
        bus.name = "a" * 25  # type: ignore[attr-defined]
        bus.channel_ids = lambda: {"home": "h" * 26}  # type: ignore[attr-defined]
        port._up = True
        info = json.loads(await server.bus_info())
        assert info["on_bus"] is True
        started = json.loads(await server.session_start("x"))
        for warning in (info["warning"], started["warning"]):
            assert "console-a.example.org:443" in warning and "console-b.example.org:443" in warning
            assert "CB_JOIN_URL" in warning
    finally:
        await api.close()
