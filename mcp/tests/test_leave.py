"""RT-6.59: `/choirbus:leave` ends in `session_end`, which takes the session off the bus (its NATS bus
says bye, no lease or crown is renewed), and `/choirbus:join` brings it back."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fakes import FakeBus, FakeEvents, FakeRegistrar

from choirbus import compose, hookapi, lease, server
from choirbus.websocket_inbox import WebSocketInbox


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


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> FakeEvents:
    """A session whose inbox is open on these events, which come from a bus still up."""
    chat, source = FakeBus(FakeRegistrar()), FakeEvents()
    monkeypatch.setattr(server, "_client", chat)
    monkeypatch.setattr(server, "_inbox", WebSocketInbox(client=chat, source=source))  # type: ignore[arg-type]
    return source


def _stopping(monkeypatch: pytest.MonkeyPatch, stop: Any) -> None:
    monkeypatch.setattr(compose, "stop_nats", stop)


@pytest.mark.parametrize("read", [server._push_wait, lambda sec: server._get_inbox().wait_for_events(timeout_sec=sec)])
async def test_session_end_ends_the_read_under_way(
        monkeypatch: pytest.MonkeyPatch, events: FakeEvents, read: Any) -> None:
    """RT-6.59 step 2, RT-6.12 (#1667): the pusher's read, or a wait_for_events, returns with the leave, not at its
    timeout on an inbox nothing feeds any more."""
    async def stop(client: object) -> None:
        return None

    _stopping(monkeypatch, stop)
    reading = asyncio.create_task(read(60.0))
    await asyncio.sleep(0.01)
    await server.session_end()
    assert await asyncio.wait_for(reading, 1) == []
    assert server._inbox is None and events.closed


@pytest.mark.parametrize("read", [server._push_wait, server.wait_for_events])
async def test_no_read_begins_while_the_bus_stops(
        monkeypatch: pytest.MonkeyPatch, events: FakeEvents, read: Any) -> None:
    """RT-6.59 step 2 (#1667): the inbox is closed before the bus stops; a read that begins meanwhile is refused at
    once, instead of waiting for its whole timeout on a new inbox of that bus."""
    seen: list[object] = []

    async def stop(client: object) -> None:
        seen.extend([server._inbox, events.closed])
        with pytest.raises(RuntimeError, match="left the bus|no NATS name"):
            await asyncio.wait_for(read(60.0), 1)
        seen.append(server._inbox)

    _stopping(monkeypatch, stop)
    await server.session_end()
    assert seen == [None, True, None] and server._tool_idle.is_set()


async def test_a_close_that_fails_keeps_no_session_on_the_bus(
        monkeypatch: pytest.MonkeyPatch, events: FakeEvents) -> None:
    """RT-6.59 step 2: the inbox is dropped and the bus stops all the same."""
    stopped: list[object] = []

    async def stop(client: object) -> None:
        stopped.append(client)

    async def close() -> None:
        raise OSError("gone")

    _stopping(monkeypatch, stop)
    monkeypatch.setattr(events, "close", close)
    assert '"ok":true' in (await server.session_end()).replace(" ", "")
    assert stopped == [server._client] and server._inbox is None and lease.has_left()


async def test_join_after_a_leave_starts_the_bus_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 4: the hook API's login state, which `/choirbus:join` reads, restarts the bus
    once; a session that never left starts nothing; a start still under way is not doubled."""
    started: list[int] = []
    release = asyncio.Event()

    async def start() -> None:
        started.append(1)
        await release.wait()

    monkeypatch.setattr(server, "_nats_start", start)
    monkeypatch.setattr(server, "_nats_task", None)
    assert await server.rejoin() is False and started == []
    lease.set_left(True)
    assert await server.rejoin() is True
    await asyncio.sleep(0)
    assert started == [1] and not lease.has_left()
    lease.set_left(True)
    assert await server.rejoin() is True          # the start is still under way: no second one
    await asyncio.sleep(0)
    assert started == [1]
    release.set()
    await server._nats_task
    assert await server.rejoin() is False


async def test_a_leave_ends_a_start_under_way(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 2: a leave while the bus still waits for its login ends that start, so it
    does not go online afterwards; the exit ends a rejoin's start the same way."""
    went_online: list[int] = []

    async def start() -> None:
        await asyncio.sleep(60)
        went_online.append(1)

    async def stop(client: object) -> None:
        return None

    monkeypatch.setattr(server, "_client", FakeBus(FakeRegistrar()))
    monkeypatch.setattr(compose, "stop_nats", stop)
    monkeypatch.setattr(server, "_nats_start", start)
    server._start_nats()
    task = server._nats_task
    await asyncio.sleep(0)
    await server._leave_bus()
    assert task is not None and task.cancelled() and went_online == []
    assert await server.rejoin() is True
    again = server._nats_task
    assert again is not task and again is not None and not again.done()
    await server._stop_nats_start()
    assert again.cancelled()


async def test_after_a_leave_the_turn_ends_idle_and_the_port_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59: no drain, sign-off or listen window for a session that left, and a send says it left."""
    from choirbus import nats_port

    lease.set_left(True)
    status, answer = await hookapi.turn_end(FakeBus(FakeRegistrar()), {}, {})
    assert status == 200 and answer["action"] == "idle" and "listen_until" not in answer
    port = nats_port.NatsPort.__new__(nats_port.NatsPort)
    port._fatal, port._bus, port.left = None, None, True
    with pytest.raises(nats_port.NatsPortError, match="left the bus"):
        port._require()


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


@pytest.mark.parametrize(("back", "on", "joining"), [(True, False, True), (False, False, False), (True, True, False)])
async def test_the_join_line_says_joining_only_for_a_session_it_brought_back(
        monkeypatch: pytest.MonkeyPatch, back: bool, on: bool, joining: bool) -> None:
    """RT-6.59 step 4: the join that ended a leave marks its bus line `joining` (the bus starts in
    the background), so the login command says `↻ Joining again`; not a session that had not left,
    nor one already on."""
    async def rejoin() -> bool:
        return back

    async def bus_info_dict() -> dict:
        return {"on_bus": on, "reason": "waiting for the NATS login", "home": "shop", "nats_name": "n"}

    monkeypatch.setattr(server, "rejoin", rejoin)
    monkeypatch.setattr(server, "bus_info_dict", bus_info_dict)
    monkeypatch.setattr(server, "login_info", lambda *a, **k: {"state": "token"})
    _, answer = await hookapi.login_state(FakeBus(FakeRegistrar()), {}, {})
    assert answer["bus"].get("joining", False) is joining


async def test_a_join_during_a_leave_is_not_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 steps 2 and 4: a join that comes while the leave still stops the bus waits for it
    and then starts the bus again: the mark is clear and a start runs, never neither."""
    gate = asyncio.Event()
    started: list[int] = []

    async def start() -> None:
        started.append(1)
        await asyncio.sleep(60)

    async def stop(client: object) -> None:
        await gate.wait()

    monkeypatch.setattr(server, "_client", FakeBus(FakeRegistrar()))
    monkeypatch.setattr(server, "_nats_task", None)
    monkeypatch.setattr(compose, "stop_nats", stop)
    monkeypatch.setattr(server, "_nats_start", start)
    leaving = asyncio.create_task(server._leave_bus())
    await asyncio.sleep(0.01)
    joining = asyncio.create_task(server.rejoin())
    await asyncio.sleep(0.01)
    assert not joining.done()                      # waits for the leave
    gate.set()
    await leaving
    assert await joining is True
    await asyncio.sleep(0)
    assert not lease.has_left() and started == [1]
    await server._stop_nats_start()


def test_the_status_says_left(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 3: the status line's conn and bus_info's reason after a leave."""
    chat = FakeBus(FakeRegistrar())
    lease.set_left(True)
    assert server._status_conn(chat) == ("off", "left")  # type: ignore[arg-type]
    assert "left with /choirbus:leave" in server._off_bus_reason(chat, RuntimeError("x"))  # type: ignore[arg-type]


@pytest.mark.parametrize("case", [
    ("claude-code", {"ctx": 12}, "n", "on"), ("claude-code", None, "n", "not_seen"),
    ("claude-code", None, "", "no_name"), ("opencode", {"ctx": 12}, "n", None)])
async def test_status_says_whether_claude_codes_status_line_reported(
        monkeypatch: pytest.MonkeyPatch, case: tuple[str, dict | None, str, str | None]) -> None:
    """RT-6.58: `/choirbus:status` names the status line for Claude Code only: `on` once its script
    reported the numbers (POST /v1/usage, ADR-008), else whether it could have yet."""
    from choirbus import usage

    client, report, name, want = case

    async def bus_info_dict() -> dict:
        return {"on_bus": True, "nats_name": name}

    monkeypatch.setattr(server, "_client_kind", client)
    monkeypatch.setattr(server, "bus_info_dict", bus_info_dict)
    monkeypatch.setattr(usage, "_last", report)
    _, answer = await hookapi.info(None, {"what": "status"}, {})
    assert answer.get("status_line") == want
