"""The bot-less session start of plan B piece 14: the bus fake, the clean state (autouse where imported) and the real-nats start."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeBus, FakeRegistrar
from test_natsbus import _login_service

from choirbus import compose, identity
from choirbus.nats_port import NatsPort
from choirbus.natsbus import NatsSettings


ALL = frozenset(range(1, 14))
CHANNELS = ("home", "guest", "lobby")


@dataclass
class Bus:
    """What bot_needed reads of a natsbus.NatsBus: its channels, whether it is connected and
    has read the presence replay, and the plan B pieces of each channel's record (as the bus
    holds them: a stale record reads as none)."""

    people_overdue = False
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
