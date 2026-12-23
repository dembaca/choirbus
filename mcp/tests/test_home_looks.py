"""A session without its home renews sooner for a while, so the home comes soon after the person was
let in (RT-6.10 step 8, #1348); it stops at the first sign that this costs more than it brings."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import pytest
from test_home_access import ALL3, World, world  # noqa: F401 — the live fixture
from test_home_verdict import _bus
from test_natsbus import rig, until  # noqa: F401 — the live fixture

from choirbus import natsbus
from choirbus.natsbus import HOME_CLOSED, HOME_GRANTED, HOME_LOOK_SEC, HOME_MISSING, RENEW_SEC


async def test_only_a_missing_home_is_looked_for_sooner_spread_and_for_an_hour() -> None:
    bus, _ = _bus()
    assert bus._renew_wait() == RENEW_SEC  # before the first verdict
    bus._set_home_grant(HOME_MISSING)
    waits = [bus._renew_wait() for _ in range(300)]
    assert HOME_LOOK_SEC * 0.75 <= min(waits) < HOME_LOOK_SEC * 0.85
    assert HOME_LOOK_SEC * 1.15 < max(waits) <= HOME_LOOK_SEC * 1.25
    left = bus._looks_until - time.monotonic()
    assert natsbus.HOME_LOOK_WINDOW_SEC - 5 < left <= natsbus.HOME_LOOK_WINDOW_SEC
    bus._looks_until = time.monotonic() - 1  # the hour is over
    assert bus._renew_wait() == RENEW_SEC
    for verdict in (HOME_GRANTED, HOME_CLOSED):  # let in; halted or retired: no look brings it back
        bus._set_home_grant(HOME_MISSING)
        assert bus._renew_wait() < RENEW_SEC
        bus._set_home_grant(verdict)
        assert bus._renew_wait() == RENEW_SEC
    bus._renew_sec = 1.0  # never later than the credential's own renewal
    bus._set_home_grant(HOME_MISSING)
    assert bus._renew_wait() == 1.0


async def test_a_verdict_on_a_running_connection_moves_its_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The records may come once the connection's renewal is planned: it is planned anew, both ways."""
    monkeypatch.setattr(natsbus, "HOME_LOOK_SEC", 0.1)
    bus, _ = _bus()
    bus._connected, bus._opened_at = True, time.monotonic()
    bus._schedule_renew()  # as _open does before a verdict
    bus._set_home_grant(HOME_MISSING)
    bus._set_home_grant(HOME_GRANTED)
    await asyncio.sleep(0.3)
    assert not bus._planned
    bus._set_home_grant(HOME_MISSING)
    await until(lambda: bus._planned, timeout=5, what="the look")
    bus._cancel_timers()


async def test_another_address_of_this_host_ends_the_looks_and_is_not_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    bus, _ = _bus()
    bus._note_address("192.0.2.1")
    bus._set_home_grant(HOME_MISSING)
    for same in ("192.0.2.1", None, "", "192.0.2.1"):  # none named: no change, and the last one is kept
        bus._note_address(same)
        assert bus._renew_wait() < RENEW_SEC
    bus._note_address("198.51.100.7")
    assert bus._renew_wait() == RENEW_SEC
    bus._note_address("192.0.2.1")
    assert bus._renew_wait() == RENEW_SEC  # for the rest of that state
    assert "network changed" in caplog.text
    assert "192.0.2" not in caplog.text and "198.51.100" not in caplog.text


async def _quiet(world: World, sec: float = 1.5) -> None:  # noqa: F811
    """No login within `sec`: some looks' time here."""
    calls = world.login.calls
    await asyncio.sleep(sec)
    assert world.login.calls == calls


@pytest.fixture
def soon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "HOME_LOOK_SEC", 0.4)


async def test_the_home_comes_by_a_look_and_the_looks_end(soon: None, world: World) -> None:  # noqa: F811
    await world.start("guest", "lobby")
    bus: Any = world.port._bus
    assert bus._client_ip == "127.0.0.1"  # a real server names the address
    assert (await world.events())[0]["granted"] == "false"
    calls = world.login.calls
    await until(lambda: world.login.calls >= calls + 2, timeout=10, what="two looks")
    world.granted = ALL3
    (event,) = await world.events()
    assert event["granted"] == "true"
    await until(lambda: bus.connected and bus.synced, timeout=10, what="the last look's connection")
    await _quiet(world)


async def test_a_look_that_fails_is_the_last_one(soon: None, world: World) -> None:  # noqa: F811
    await world.start("guest", "lobby")
    bus: Any = world.port._bus
    inner, failed = world.login.hook, []

    async def once(call: int) -> None:
        if not failed:
            failed.append(call)
            raise natsbus.NatsBusError("refused")
        await inner(call)

    world.login.hook = once
    await until(lambda: bool(failed), timeout=10, what="the failed look")
    old = bus._nc
    await until(lambda: bus._nc is not old and bus.connected and bus.synced, timeout=15, what="the reconnect")
    assert bus.home_grant == HOME_MISSING
    await _quiet(world)


async def test_a_look_from_another_network_is_the_last_one(
        soon: None, world: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The rig's server listens on one address, so a stand-in for the client's `client_ip` gives the
    second one; the connections are real."""
    await world.start("guest", "lobby")
    bus: Any = world.port._bus
    monkeypatch.setattr(natsbus.NatsClient, "client_ip", property(lambda self: "198.51.100.7"))
    await until(lambda: bus._client_ip == "198.51.100.7" and bus.connected and bus.synced, timeout=10,
                what="the look from there")
    assert bus.home_grant == HOME_MISSING
    await _quiet(world)
