"""#1419 (RT-6.10 step 9): a running session without a connection says it is not on the bus, and after
ten minutes of refused tries names both likely causes; it comes back by itself."""

from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace
from typing import Any

import nkeys
import pytest
from test_natsbus import FakeLogin, Rig, rig, until  # noqa: F401 — the live fixture

from choirbus import compose, identity, lease, outage, server
from choirbus.nats_port import ChannelNames, NatsPort
from choirbus.natsbus import NatsSettings


class Clocks:
    """The two clocks of outage: `run` is time awake; `sleep` moves them as a laptop's sleep does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mono = self.wall = 1000.0
        monkeypatch.setattr(outage, "time", SimpleNamespace(monotonic=lambda: self.mono, time=lambda: self.wall))

    def run(self, state: outage.Outage, sec: float) -> None:
        while sec > 0:
            step = min(sec, outage.TICK_SEC)
            sec -= step
            self.mono += step
            self.wall += step
            state.read()

    def sleep(self, sec: float, mono_runs: bool) -> None:
        self.wall += sec
        self.mono += sec if mono_runs else 0.0


def _port(state: outage.Outage, guests: tuple[str, ...] = ()) -> NatsPort:
    port = NatsPort(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=guests), ("home",),
                    names=ChannelNames("home", "", "", guests))
    ids = {ch: "h" * 26 for ch in ("home", *guests)}
    port.use_bus(SimpleNamespace(outage=state, channel_ids=lambda: ids, home_grant="",  # type: ignore[arg-type]
                                 channels=["home", *guests]))
    return port


async def test_one_minute_says_it_without_a_cause_and_ten_with_both(monkeypatch: pytest.MonkeyPatch) -> None:
    clocks, state = Clocks(monkeypatch), outage.Outage()
    port = _port(state)
    state.tried(refused=True)
    clocks.run(state, 59)
    state.tried(refused=True)
    assert port.offline() == ""
    clocks.run(state, 121)
    assert port.offline() == "no connection to the bus for 3 min; the server keeps trying"
    clocks.run(state, 420)
    said = port.offline()
    assert "for 10 min" in said and "likely" in said
    assert "home ~home" in said and "Homes page" in said and "login service is not answering" in said
    state.connected()
    assert port.offline() == ""


@pytest.mark.parametrize(("tries", "guests"), [
    ([True], ()),  # one refusal is not two
    ([True, True, False], ()),  # the server is away now
    ([False, False], ()),
    ([True, True], ("guest",)),  # another channel would have let it in
])
async def test_no_cause_without_refusals_or_with_another_channel(monkeypatch: pytest.MonkeyPatch,
                                                                 tries: list[bool], guests: tuple[str, ...]) -> None:
    clocks, state = Clocks(monkeypatch), outage.Outage()
    state.lost()
    for refused in tries:
        state.tried(refused)
    clocks.run(state, 900)
    said = _port(state, guests).offline()
    assert said.startswith("no connection to the bus for 15 min") and "likely" not in said
    state.connected()


@pytest.mark.parametrize("mono_runs", [True, False])
async def test_after_a_sleep_the_cause_waits_for_new_refusals(monkeypatch: pytest.MonkeyPatch,
                                                              mono_runs: bool) -> None:
    clocks, state = Clocks(monkeypatch), outage.Outage()
    port = _port(state)
    state.tried(refused=True)
    state.tried(refused=True)
    clocks.run(state, 120)
    clocks.sleep(8 * 3600, mono_runs)
    assert port.offline().startswith("no connection to the bus for 2 min")  # the sleep is not counted
    clocks.run(state, 480)
    assert "likely" not in port.offline()
    state.tried(refused=True)
    assert "likely" not in port.offline()
    state.tried(refused=True)
    assert "likely" in port.offline()
    clocks.sleep(3600, mono_runs)
    assert "likely" not in port.offline()  # not at once after the next wake-up either
    state.connected()


def _new_key() -> Any:
    return nkeys.from_seed(nkeys.encode_seed(os.urandom(32), nkeys.PREFIX_BYTE_USER))


async def _info() -> dict[str, Any]:
    began = time.monotonic()
    info: dict[str, Any] = json.loads(await server.bus_info())
    assert time.monotonic() - began < 5
    return info


async def test_a_refused_renewal_goes_off_the_bus_and_comes_back(rig: Rig,  # noqa: F811
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CB_AGENT_LOBBY", raising=False)
    monkeypatch.setenv("CB_AGENT_HOMES", "home")
    monkeypatch.setattr(server, "_nats_phase", "")
    monkeypatch.setattr(outage, "NEUTRAL_SEC", 1.0)
    monkeypatch.setattr(outage, "CAUSE_SEC", 4.0)
    monkeypatch.setattr(outage, "TICK_SEC", 0.2)
    login: FakeLogin = rig.logins["alice"]
    bus, _ = await rig.agent("alice", bus_kw={"renew_sec": 2.0})
    port = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",), names=ChannelNames("home", "", "", ()))
    port.use_bus(bus)
    monkeypatch.setattr(bus, "channel_ids", lambda: {"home": "h" * 26})
    client = compose.Remembered(port)  # type: ignore[arg-type]
    monkeypatch.setattr(server, "_get_client", lambda: client)
    lease.use_nats("home", port)  # type: ignore[arg-type]
    try:
        assert server._on_the_bus(client)
        key, login.kp = login.kp, _new_key()  # every renewal from now on: "authorization violation"
        await until(lambda: bool(port.offline()), timeout=20)
        info = await _info()
        assert info["on_bus"] is False and "no connection to the bus" in info["reason"]
        assert "likely" not in info["reason"] and info["how"] == server.OFFLINE_HOW
        await until(lambda: "likely" in port.offline(), timeout=20)
        info = await _info()
        assert info["on_bus"] is False and "login service is not answering" in info["reason"]
        login.kp = key  # access is back
        await until(lambda: bus.connected, timeout=45)
        assert port.offline() == "" and server._on_the_bus(client)
    finally:
        lease.use_nats("", None)
        identity.reset()
