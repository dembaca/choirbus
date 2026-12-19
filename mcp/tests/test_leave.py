"""RT-6.59: `/choirbus:leave` ends in `session_end`, which takes the session off the bus (its NATS bus
says bye, no lease or crown is renewed), and `/choirbus:join` brings it back."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fakes import FakeBus, FakeRegistrar

from choirbus import compose, hookapi, lease, server


@pytest.fixture(autouse=True)
def _in_again() -> Any:
    lease.set_left(False)
    yield
    lease.set_left(False)


async def test_session_end_stops_the_bus_and_the_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 steps 1 and 2: after session_end the NATS bus is stopped and the session beats no more."""
    chat = FakeBus(FakeRegistrar())
    stopped: list[object] = []

    async def stop(client: object) -> None:
        stopped.append(client)

    monkeypatch.setattr(server, "_client", chat)
    monkeypatch.setattr(compose, "stop_nats", stop)
    assert json.loads(await server.session_end()) == {"ok": True, "ended": ""}
    assert stopped == [chat]
    assert lease.has_left() and lease._beats(chat) is False


async def test_session_end_survives_a_bus_that_will_not_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 error handling: a failing stop still ends the session's beats and the sign-off answers ok."""
    async def stop(client: object) -> None:
        raise RuntimeError("down")

    monkeypatch.setattr(server, "_client", FakeBus(FakeRegistrar()))
    monkeypatch.setattr(compose, "stop_nats", stop)
    assert json.loads(await server.session_end())["ok"] is True
    assert lease.has_left()


async def test_join_after_a_leave_starts_the_bus_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 4: the hook API's login state, which `/choirbus:join` reads, restarts the bus
    once; a session that never left starts nothing."""
    started: list[int] = []

    async def start() -> None:
        started.append(1)

    monkeypatch.setattr(server, "_nats_start", start)
    assert await server.rejoin() is False and started == []
    lease.set_left(True)
    assert await server.rejoin() is True
    assert server._rejoining is not None
    await server._rejoining
    assert started == [1] and not lease.has_left()
    assert await server.rejoin() is False  # once


async def test_the_login_state_route_rejoins(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 4: GET /v1/login/state is what the join command asks."""
    called: list[int] = []

    async def rejoin() -> bool:
        called.append(1)
        return True

    monkeypatch.setattr(server, "rejoin", rejoin)
    monkeypatch.setattr(server, "login_info", lambda *a, **k: {"state": "none"})
    status, _ = await hookapi.login_state(FakeBus(FakeRegistrar()), {}, {})
    assert status == 200 and called == [1]
