"""RT-6.65 step 4: a person's live event that comes before the session has its name waits for it, and is not lost where
the bus ends or reconnects meanwhile, in a channel the first hello named no start for either.

The four cases run against a real nats-server (CB_TEST_NATS=1), with the start held before the name and the stand-ins
of test_backlog_after_name; the bridge's history names no post here, so nothing else brings one back.
"""
# ruff: noqa: F811 — the fixtures imported from other tests are taken by name

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import pytest
from test_backlog_after_name import TICKS, Off, stored
from test_leave_rejoin_live import HOME, World, world  # noqa: F401
from test_live_tried_again import Lane, Live, _breaks, live  # noqa: F401
from test_backlog_tried_again import _post
from test_lost_posts import _drop, _person
from test_natsbus import until
from test_renewal_drain import _renew

from choirbus import asks, backlog, compose, identity, lease, nats_port, natsbus, server, stats
from choirbus.nats_port import NatsPort

LATE = "it has no name yet"


class Early(Off):
    """alice's session without an open ask and without a position: its first start is held before it has its name."""

    async def begins(self) -> None:
        before = await self.w.auth._last()
        for _ in range(2):
            await self.w.rig.admin.publish(f"bus.ch.{HOME}.{self.w.me}", b"{}")
        await self.w.rig.admin.flush()
        await stored(self.w, before, 2)
        await self.logged_in()
        bus = self.w.port._bus
        assert bus is not None and bus.backlog is not None and not bus.backlog.starts()

    async def writes(self) -> int:
        """A person's post for the agent, waiting in the bus: its place in the stream."""
        before = await self.w.auth._last()
        await _person(self.w.rig, HOME, {"kind": "post", "mm": "p" * 26, "text": f"@{self.w.me} hello"})
        seq = await stored(self.w, before)
        await asyncio.sleep(TICKS)
        return seq

    async def hears(self, seconds: float = 4.0) -> list[dict[str, Any]]:
        """The person's posts and reactions that reach the agent once it has its name; half a second longer for a
        second time."""
        self.named.set()
        await self.w.up()
        got: list[dict[str, Any]] = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            items = json.loads(await server.wait_for_events(timeout_sec=left))
            new = [i for i in items if i.get("kind") == "reaction" or "hello" in (i.get("post") or {}).get("message", "")]
            if new and not got:
                end = time.monotonic() + 0.5
            got += new
        return got

    async def ends(self) -> None:
        """The process ends without its name, with a bye."""
        await server._stop_nats_start()
        await compose.stop_nats(server._client)


@pytest.fixture
async def early(world: World, monkeypatch: pytest.MonkeyPatch) -> Early:
    monkeypatch.setattr(backlog, "SKEW_SEC", 0.0)  # as if minutes lay between two starts, not a second
    identity.reset()
    stats.set_user("")
    e = Early(world, monkeypatch)
    await e.begins()
    return e


# --- the bus ends or reconnects before the name ------------------------------------------------------

async def test_the_next_process_reads_what_came_before_a_stop_without_a_name(early: Early) -> None:
    seq = await early.writes()
    await early.ends()
    left = backlog.load_marks(backlog.marks_path(early.w.me))
    assert left.seq == {HOME: seq - 1} and left.today == {HOME: seq}, "after a crash it counts as today"
    early.w.port._backlog_prior = {}  # another process knows only the file
    server._start_nats()
    assert len(await early.hears()) == 1


async def test_the_next_process_counts_an_answer_to_an_ask_copied_only_with_the_name(
        early: Early, monkeypatch: pytest.MonkeyPatch) -> None:
    """The predecessor's asks are copied to the session's name once it has it, after the bus read its starts."""
    pid, real = nats_port.post_id(HOME, 1), compose._keep_state_key

    def copies(client: object, port: NatsPort) -> None:
        asks.add(early.w.me, pid, "dembaca", pid, title="Merge?", answers=["yes", "no"], kind="approval",
                 at=time.time() - 60)
        real(client, port)

    monkeypatch.setattr(compose, "_keep_state_key", copies)
    await _person(early.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "+1", "ref": 1})
    await asyncio.sleep(TICKS)
    await early.ends()
    early.w.port._backlog_prior = {}
    server._start_nats()
    (got,) = await early.hears()
    assert (got["ask"], got["answer"], got["from_trusted_human"]) == (pid, "yes", True)


async def test_a_join_reads_what_came_before_a_leave_without_a_name(early: Early) -> None:
    await early.writes()
    await early.w.leave()
    early.named.set()
    await early.w.back()
    assert len(await early.hears()) == 1


@pytest.mark.parametrize("what", ["post", "answer"])
async def test_a_start_tried_again_reads_what_came_to_the_one_before(early: Early, monkeypatch: pytest.MonkeyPatch,
                                                                     what: str) -> None:
    """The process got it live, so it stays live: an answer on an ask it does not know yet is not dropped either."""
    real, held = NatsPort.resolve, asyncio.Event()
    await early.ends()
    early.w.port._backlog_prior = {}
    calls: list[int] = []

    async def late(port: NatsPort) -> dict[str, str]:
        calls.append(1)
        if len(calls) == 1:
            await held.wait()
            raise nats_port._RecordLate("the channel record has not come")
        return await real(port)

    monkeypatch.setattr(NatsPort, "resolve", late)
    await early.logged_in()
    if what == "post":
        await early.writes()
    else:
        await _person(early.w.rig, HOME, {"kind": "reaction", "mm": "a" * 26, "emoji": "+1", "ref": 1})
        await asyncio.sleep(TICKS)
        pid = nats_port.post_id(HOME, 1)
        monkeypatch.setattr(server, "_settle_name", _then_an_ask(early.w.me, pid, server._settle_name))
    held.set()
    (got,) = await early.hears(8.0)
    assert got["from_trusted_human"] is True and "stale" not in got and "replayed" not in got
    assert len(calls) > 1


def _then_an_ask(me: str, pid: str, real: Any) -> Any:
    def settle(client: Any, port: Any) -> None:
        asks.add(me, pid, "dembaca", pid, title="Merge?", answers=["yes", "no"], kind="approval", at=time.time() - 60)
        real(client, port)
    return settle


async def test_a_reconnect_brings_what_waits_though_an_agents_later_post_is_handed_on(early: Early) -> None:
    seq = await early.writes()
    bus = early.w.port._bus
    assert bus is not None
    await early.w.dm("later")
    await until(lambda: bus._bus_handed > seq, what="the agent's post handed on")
    first = bus._nc
    await _drop(bus)  # type: ignore[arg-type]
    await until(lambda: bus._nc is not first and bus._connected, timeout=10, what="a new connection")
    await asyncio.sleep(TICKS)
    assert len(await early.hears()) == 1


async def test_a_planned_renewal_brings_what_waits_once(early: Early, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its drain waits for the handler, which waits for the name; the next connection brings the event again."""
    monkeypatch.setattr(natsbus, "DRAIN_SEC", 0.3)
    await early.writes()
    bus = early.w.port._bus
    assert bus is not None
    first = bus._nc
    _renew(bus)  # type: ignore[arg-type]
    await until(lambda: bus._nc is not first and bus._connected, timeout=10, what="a new connection")
    await asyncio.sleep(TICKS)
    assert len(await early.hears()) == 1


async def test_the_server_says_so_before_the_name(early: Early, monkeypatch: pytest.MonkeyPatch) -> None:
    """In the notes bus_info joins to its warning."""
    monkeypatch.setattr(backlog, "NAME_LATE_SEC", 0.2)
    await early.writes()
    assert LATE in str(lease.nats_notes())
    assert len(await early.hears()) == 1
    assert LATE not in str(lease.nats_notes())


# --- two connections ---------------------------------------------------------------------------------

@pytest.mark.parametrize("fails", [0, 1])
async def test_an_event_that_waits_on_two_connections_is_handed_on_once(live: Live, fails: int) -> None:
    """A planned renewal's drain: the old connection's delivery waits still as the new one brings the event again."""
    calls: list[int] = []
    if fails:
        _breaks(live.bus, 60, fails)
    person = live.bus._on_person
    assert person is not None

    async def slow(ev: Any) -> None:
        calls.append(ev.stream_seq)
        await asyncio.sleep(0.05)  # the other delivery runs meanwhile
        res = person(ev)
        if res is not None:
            await res

    live.bus._on_person = slow
    live.bus.asks_known = asyncio.Event()
    other, body, at = Lane(live.bus), _post(mm="f"), time.time_ns()
    live.lane.comes(60, body, at_ns=at)
    other.comes(60, body, at_ns=at)
    live.lane.comes(61, _post(mm="s"))
    await asyncio.sleep(0.05)
    assert calls == []
    live.bus.asks_known.set()
    await live.passed(61)
    await asyncio.wait_for(other._queue.join(), 5)
    assert calls == [60] * (1 + fails) + [61] and len(await live.told()) == 2
    await other.close()


async def test_a_stream_made_anew_while_an_event_waits_is_no_repeat(live: Live) -> None:
    """The new stream's first event waits behind the old one's, whose sequence is higher."""
    live.bus.asks_known = asyncio.Event()
    live.lane.comes(60, _post(mm="f"))
    other = Lane(live.bus)
    await asyncio.sleep(0.05)
    other.comes(1, _post(mm="s"), at_ns=time.time_ns() + 10**9)
    await asyncio.sleep(0.05)
    live.bus.asks_known.set()
    await asyncio.wait_for(other._queue.join(), 5)
    assert len(await live.told()) == 2
    await other.close()


# --- it is said --------------------------------------------------------------------------------------

async def test_a_long_wait_is_logged_once_and_named_until_the_name_is_there(
        live: Live, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """Counted from the first wait on, over a reconnect and a start tried again; no content, no sender."""
    assert backlog.NAME_LATE_SEC == 30.0
    monkeypatch.setattr(backlog, "NAME_LATE_SEC", 0.2)
    caplog.set_level(logging.INFO)
    known = live.bus.asks_known = live.w.port.asks_known = backlog.AsksKnown()
    assert lease.backlog_notes() == []
    live.lane.comes(60, _post(mm="f"))
    await asyncio.sleep(0.05)
    assert lease.backlog_notes() == []
    await until(lambda: lease.backlog_notes() != [], what="the note")
    await live.reconnects()
    live.lane.comes(60, _post(mm="f"))
    await asyncio.sleep(0.3)
    (line,) = lease.backlog_notes()
    assert LATE in line and "RT-6.65" in line
    assert caplog.text.count(LATE) == 1 and "dembaca" not in caplog.text + line and "notes" not in caplog.text + line
    live.w.port.left = True
    assert lease.backlog_notes() == []
    live.w.port.left = False
    known.set()
    assert lease.backlog_notes() == []
    await live.passed(60)
    assert len(await live.told()) == 1
