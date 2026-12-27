"""RT-6.65 step 4: a person's live event or console answer whose callback fails is tried again in place, as an entry of
the backlog is: what came later in the channel waits, the event arrives once and as live as it came. After 5 failures
in a row it is skipped and `bus_info` says so, but for one on an ask of the session's that is open and under 24 h. A
connection's close cancels the hand-over: the next connection brings the event again, and it arrives then."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_backlog_stuck import MESSAGE, SECRET
from test_backlog_tried_again import ALWAYS, SKIPPED, THEN, WITHDRAWN, YES, _breaks, _heard, _post, _tick, _words, at, fails
from test_console_answer import ASK_ID, SEQ, World
from test_lost_posts import PAUSE_SEC, _drop, _make_people, _person, _service
from test_nats_port import ME
from test_natsbus import Rig, _unit_bus, until
from test_signed_approval_answer import OWNER
from test_signed_go_after_crash import _process, _signed_go
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body, _comes, _go

from choirbus import asks, backlog, handover, lease, natsbus
from choirbus.natsbus import NatsBus, PersonEvent

FIRST, SECOND = "f" * 26, "s" * 26  # Mattermost ids of posts


class Lane:
    """One connection's subscription to a channel's people as nats-py runs it (`Subscription._wait_for_msgs`): one task,
    one callback after the other; the connection's close cancels it, and what still waits in it is gone."""

    def __init__(self, bus: NatsBus, ch: str = "home") -> None:
        self.bus, self.ch, self._cseq = bus, ch, 0
        self._queue: asyncio.Queue[tuple[str, str, bytes]] = asyncio.Queue()
        self.task = asyncio.ensure_future(self._run())

    async def _run(self) -> None:
        while True:
            await self.bus._on_person_deliver(self.ch, *await self._queue.get())
            self._queue.task_done()

    def comes(self, sseq: int, body: bytes, *, who: str = "dembaca", kind: str = "hu", at_ns: int = 0) -> None:
        self._cseq += 1
        reply = f"$JS.ACK.BUS.{self.bus.name}_hu_{self.ch}.1.{sseq}.{self._cseq}.{at_ns or time.time_ns()}.0"
        self._queue.put_nowait((f"bus.{kind}.{self.ch}.{who}", reply, body))

    async def close(self) -> None:
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        self.bus._gaps.reset()


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.01)


class Live:
    """A session on the bus with an open ask: the port and its inbox, the bus and its marks file, one connection."""

    def __init__(self, w: World, bus: NatsBus, path: Path) -> None:
        self.w, self.bus, self.path, self.lane = w, bus, path, Lane(bus)
        bus.bears_on_ask = w.port._bears_on_ask
        w.fake.backlog_skipped = bus.backlog_skipped
        w.fake.live_stuck = lambda: bus.live_stuck()
        lease.use_nats("home", w.port)

    async def passed(self, seq: int) -> None:
        await until(lambda: self.bus._last_seq.get("hu.home", 0) >= seq, what=f"the cursor at {seq}")

    async def told(self) -> list[dict[str, Any]]:
        """What the agent gets until nothing more comes, each handed over; live, never marked otherwise."""
        out = []
        while got := await self.w.items(timeout=0.1):
            await self.w.inbox.ack([e for e, _i in got])
            out += [i for _e, i in got]
        assert not [i for i in out if "replayed" in i or "stale" in i], out
        return out

    async def reconnects(self) -> None:
        await self.lane.close()
        self.lane = Lane(self.bus)

    async def ends(self) -> None:
        await self.lane.close()
        lease.use_nats("", None)
        await self.w.inbox.close()
        assert not handover._tries


@pytest.fixture
async def live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Live]:
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    await w.inbox.ensure_connected()
    s = Live(w, bus, path)
    yield s
    await s.ends()


@pytest.fixture
async def signed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[tuple[Live, bytes]]:
    """The same with an ask that wants a signature, and the person's signed go to it."""
    body = _signed_go(monkeypatch, tmp_path)
    w, bus = _process(monkeypatch, tmp_path, True)
    await w.inbox.ensure_connected()
    s = Live(w, bus, tmp_path / "m.json")
    yield s, body
    await s.ends()


def tried(bus: NatsBus) -> int:
    """How often in a row home's event failed."""
    t = bus._live_tries.get("hu.home")
    return t.times if t is not None else 0


def notes() -> list[str]:
    out = lease.backlog_notes()
    assert not [n for n in out if MESSAGE in n or SECRET in n or "dembaca" in n], out
    return out


# --- tried again ---------------------------------------------------------------------------------

@pytest.mark.parametrize("point", ["_judge", "_pin", "_tell_person"])
async def test_a_live_post_whose_callback_fails_once_arrives_once_and_before_the_next(live: Live, point: str) -> None:
    """Also where the failed try had taken the post's key."""
    port = live.w.port
    setattr(port, point, fails(getattr(port, point), 1, after=point != "_tell_person"))
    live.lane.comes(60, _post(mm="f"))
    live.lane.comes(61, _post(mm="s"))
    await live.passed(61)
    assert [i["post"]["id"] for i in await live.told()] == [FIRST, SECOND] and notes() == []


@pytest.mark.parametrize("point", ["_judge", "_pin", "_tell_person"])
@pytest.mark.parametrize("kind", ["reaction", "withdrawal", "console"])
async def test_a_live_answer_whose_callback_fails_once_arrives_once_and_before_the_next(live: Live, kind: str,
                                                                                         point: str) -> None:
    port, lane = live.w.port, live.lane
    if kind == "withdrawal":
        lane.comes(59, _reaction_body(SEQ))
        await live.passed(59)
        assert [i["answer"] for i in await live.told()] == [YES]
    setattr(port, point, fails(getattr(port, point), 1, after=point != "_tell_person"))
    if kind == "console":
        lane.comes(60, _go(live.w), kind="ans")
    else:
        lane.comes(60, _back_body(SEQ) if kind == "withdrawal" else _reaction_body(SEQ))
    lane.comes(61, _post(mm="s"))
    await live.passed(61)
    first, second = await live.told()
    assert first.get("withdrawn", False) is (kind == "withdrawal") and second["post"]["id"] == SECOND
    assert _words() == {"dembaca": WITHDRAWN if kind == "withdrawal" else YES}


async def test_a_live_signed_go_that_fails_after_its_nonce_was_spent_counts_once(signed: tuple[Live, bytes]) -> None:
    """The nonce passes again for the next try of this very answer alone."""
    s, body = signed
    s.w.port._tell_person = fails(s.w.port._tell_person, 2)  # type: ignore[method-assign]
    s.lane.comes(60, body, who=OWNER, kind="ans")
    s.lane.comes(61, body, who=OWNER, kind="ans")  # the same approval in another answer
    await s.passed(61)
    (item,) = await s.told()
    assert item["signed"] is True and item["answer"] == YES and s.w.port._claimed is None


@pytest.mark.parametrize("kind", ["post", "reaction", "console"])
async def test_a_callback_that_fails_after_the_event_was_queued_queues_it_once(live: Live, kind: str) -> None:
    """Counted at the port: the inbox alone would drop the second one."""
    port, queued = live.w.port, list[Any]()
    tell = port._tell
    port._tell = lambda item: (queued.append(item), tell(item))[1]  # type: ignore[method-assign]
    port._tell_person = fails(port._tell_person, 1, after=True)  # type: ignore[method-assign]
    if kind == "console":
        live.lane.comes(60, _go(live.w), kind="ans")
    else:
        live.lane.comes(60, _post(mm="f") if kind == "post" else _reaction_body(SEQ))
    await live.passed(60)
    live.lane.comes(61, _post(mm="s"))
    await live.passed(61)
    assert len(queued) == 2 and len(await live.told()) == 2 and backlog.load_marks(live.path).seq == {"home": 61}


async def test_an_entry_of_the_backlog_that_fails_after_it_was_queued_is_queued_once(monkeypatch: pytest.MonkeyPatch,
                                                                                      tmp_path: Path) -> None:
    w, bus = await _heard(monkeypatch, tmp_path / "m.json", [])
    w.port._tell_person = fails(w.port._tell_person, 1, after=True)  # type: ignore[method-assign]
    try:
        await _comes(w, bus, 62, 1, _reaction_body(SEQ), 9)
        assert await _tick(bus) and bus._last_seq["hu.home"] == 62
        assert len(await w.items(timeout=0.3)) == 1 and await w.items(timeout=0.1) == []
    finally:
        await w.inbox.close()


async def test_a_retried_event_holds_the_durable_position_until_it_is_handed_over(live: Live) -> None:
    """While it is tried, an agent's post gives the channel no position past it; once told, it is not `done` as long
    as it waits in the inbox's queue."""
    person = live.bus._on_person
    live.bus._on_person = fails(person, ALWAYS)
    live.lane.comes(60, _reaction_body(SEQ))
    await until(lambda: tried(live.bus) > 2)
    assert live.bus.backlog is not None
    live.bus.backlog.begin("home", 70, time.time())
    assert backlog.load_marks(live.path).seq == {}
    live.bus._on_person = person
    await live.passed(60)
    marks = backlog.load_marks(live.path)
    assert marks.seq.get("home", 0) < 60 and marks.done == {}
    assert len(await live.told()) == 1 and backlog.load_marks(live.path).seq == {"home": 60}


# --- skipped, or in front ------------------------------------------------------------------------

async def test_a_live_event_whose_callback_always_fails_is_skipped_and_named(live: Live,
                                                                             caplog: pytest.LogCaptureFixture) -> None:
    calls: list[int] = []
    live.bus._on_person = fails(live.bus._on_person, ALWAYS, lambda ev: at(60)(ev) and not calls.append(1))
    live.lane.comes(60, _post(mm="f"))
    live.lane.comes(61, _post(mm="s"))
    await live.passed(61)
    assert [i["post"]["id"] for i in await live.told()] == [SECOND] and len(calls) == 5
    (line,) = notes()
    assert SKIPPED in line and line.startswith("1 of") and "~home" in line and "(KeyError)" in line, line
    assert backlog.load_marks(live.path).seq == {"home": 61}, "the durable position passes it"
    assert caplog.text.count("person callback failed") == 1 and caplog.text.count("is skipped") == 1
    assert MESSAGE not in caplog.text and SECRET not in caplog.text


@pytest.mark.parametrize("ends", ["goes through", "closed"])
@pytest.mark.parametrize("entry", [*THEN, "console"])
async def test_a_live_event_on_an_open_ask_is_never_skipped_and_named(live: Live, entry: str, ends: str) -> None:
    """It may end the answer the agent holds: it stays in front, what came later waits, and bus_info says to act on no
    answer there. It arrives once its hand-over goes through; once the ask is closed it is skipped."""
    bus, lane = live.bus, live.lane
    lane.comes(59, _reaction_body(SEQ))
    await live.passed(59)
    assert len(await live.told()) == 1
    person, answer = bus._on_person, bus.on_answer
    _breaks(bus, 60)
    lane.comes(60, _go(live.w) if entry == "console" else THEN[entry], kind="ans" if entry == "console" else "hu")
    lane.comes(61, _post(mm="s"))
    await until(lambda: bool(notes()), what="the line")
    (line,) = notes()
    assert "on an open ask of yours" in line and "do not act on an answer" in line and "~home" in line, line
    assert "(KeyError)" in line and SKIPPED not in line and "while this session was off" not in line, line
    await until(lambda: tried(bus) > 12)
    assert await live.told() == [] and bus._last_seq["hu.home"] == 59
    if ends == "closed":
        assert asks.resolve(ME, ASK_ID)
    else:
        bus._on_person, bus.on_answer = person, answer
    await live.passed(61)
    got = await live.told()
    assert got[-1]["post"]["id"] == SECOND
    assert len(got) == 1 + (ends == "goes through" and entry != "console")  # the console's same yes is a repeat
    assert [SKIPPED in n for n in notes()] == ([True] if ends == "closed" else [])


async def test_channels_that_fail_at_once_count_apart_and_from_the_backlog(tmp_path: Path) -> None:
    """home's event is always failing, guest's three times, and a third channel's backlog twice: each has its own five
    tries, and none counts for another."""
    bus, _ = _unit_bus(guests=("guest", "third"))
    left, got = {"home": ALWAYS, "guest": 3, "third": 2}, []

    def on_person(ev: PersonEvent) -> None:
        if ev.stream_seq != 61 and left[ev.where] > 0:
            left[ev.where] -= 1
            raise KeyError(MESSAGE)
        got.append((ev.where, ev.stream_seq, ev.replayed))

    bus._on_person = on_person
    bus.bears_on_ask = lambda ch, i: False
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    bus.backlog = b = backlog.Backlog(tmp_path / "m.json", {"third": [SEQ]})
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    lanes = {ch: Lane(bus, ch) for ch in left}
    try:
        lanes["third"].comes(SEQ + 1, _reaction_body(SEQ), at_ns=time.time_ns() - 10**12)
        await until(lambda: bool(b._chans["third"].items))
        assert not await _tick(bus)
        for ch in ("home", "guest"):
            lanes[ch].comes(60, _post(mm="f"))
            lanes[ch].comes(61, _post(mm="s"))
        await until(lambda: left["guest"] <= 2)
        assert not await _tick(bus) and bus._backlog_tries == (("third", SEQ + 1), 2)
        for ch in ("home", "guest"):
            await until(lambda ch=ch: bus._last_seq.get(f"hu.{ch}") == 61)  # type: ignore[misc]
        assert await _tick(bus)
        assert sorted(got) == [("guest", 60, False), ("guest", 61, False), ("home", 61, False), ("third", SEQ + 1, True)]
        assert ALWAYS - left["home"] == 5
        assert [(s.channel, s.number) for s in bus.backlog_skipped()] == [("home", 1)]
    finally:
        for lane in lanes.values():
            await lane.close()


# --- a hand-over cancelled -----------------------------------------------------------------------

async def test_a_post_cancelled_on_its_way_arrives_by_the_next_connection_as_live_as_it_came(live: Live) -> None:
    """The close cancels the callback after the post's key was taken: the replay is no repeat. Its server time lies
    before the new connection, and it is no late one: this process got it live."""
    port, reached, real = live.w.port, asyncio.Event(), live.w.port._with_files

    async def hangs(post: Any) -> Any:
        reached.set()
        await asyncio.Event().wait()
    port._with_files = hangs  # type: ignore[method-assign]
    body, now = json.dumps(json.loads(_post(mm="f")) | {"files": ["x" * 26]}).encode(), time.time_ns()
    live.lane.comes(60, body, at_ns=now)
    await asyncio.wait_for(reached.wait(), 5)
    await live.reconnects()
    port._with_files = real  # type: ignore[method-assign]
    live.bus._open_wall = time.time() + 3600
    live.lane.comes(60, body, at_ns=now)
    live.lane.comes(61, _post(mm="s"), at_ns=now + 7200 * 10**9)
    await live.passed(61)
    assert [i["post"]["id"] for i in await live.told()] == [FIRST, SECOND]


async def test_a_close_while_it_waits_for_the_next_try_loses_nothing_and_the_count_goes_on(live: Live) -> None:
    person, now = live.bus._on_person, time.time_ns()
    live.bus._on_person = fails(person, ALWAYS)
    live.lane.comes(60, _reaction_body(SEQ), at_ns=now)
    live.lane.comes(61, _post(mm="s"), at_ns=now)
    await until(lambda: tried(live.bus) > 5)
    since = live.bus._live_tries["hu.home"].since
    await live.reconnects()
    assert live.bus._last_seq.get("hu.home", 0) < 60 and len(notes()) == 1
    live.lane.comes(60, _reaction_body(SEQ), at_ns=now)
    live.lane.comes(61, _post(mm="s"), at_ns=now)
    await until(lambda: tried(live.bus) > 8)
    assert live.bus._live_tries["hu.home"].since == since
    live.bus._on_person = person
    await live.passed(61)
    first, second = await live.told()
    assert first["answer"] == YES and second["post"]["id"] == SECOND and notes() == []


@pytest.mark.parametrize("claimed", ["before the replay", "after the replay came"])
async def test_a_signed_go_cancelled_while_its_nonce_is_spent_counts_once(signed: tuple[Live, bytes],
                                                                          claimed: str) -> None:
    """The nonce is spent off the loop, and a cancel does not stop it: the replay of this very answer passes, whether
    the claim ended before it or still ran; the same approval in another answer does not."""
    s, body = signed
    now, store = time.time_ns(), s.w.port._nonces
    spent, go_on, ended, real = threading.Event(), threading.Event(), threading.Event(), store.claim

    def slow(*a: Any, **kw: Any) -> bool:
        got = real(*a, **kw)
        if not spent.is_set():
            spent.set()
            go_on.wait(5)
            ended.set()
        return got
    store.claim = slow  # type: ignore[method-assign]
    try:
        s.lane.comes(60, body, who=OWNER, kind="ans", at_ns=now)
        await until(spent.is_set)
        await s.reconnects()
        if claimed == "before the replay":
            go_on.set()
            await until(ended.is_set)
        s.lane.comes(60, body, who=OWNER, kind="ans", at_ns=now)
        await asyncio.sleep(0.05)
        go_on.set()
        s.lane.comes(61, body, who=OWNER, kind="ans", at_ns=now + 10**6)
        await s.passed(61)
    finally:
        go_on.set()
    (item,) = await s.told()
    assert item["signed"] is True and item["answer"] == YES and s.w.port._claimed is None


async def test_a_stop_whose_close_is_cut_short_ends_the_tries_too(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """The connection was given up, so its close may never come to its subscriptions."""
    async def hangs() -> None:
        await asyncio.Event().wait()
    monkeypatch.setattr(natsbus, "STOP_BYE_FLUSH_SEC", 0.05)
    monkeypatch.setattr(live.bus, "_say_bye", lambda *_a: asyncio.sleep(0))
    live.bus._on_person = fails(live.bus._on_person, ALWAYS)
    live.lane.comes(60, _reaction_body(SEQ))
    await until(lambda: tried(live.bus) > 5)
    live.bus._nc = SimpleNamespace(close=hangs, is_closed=False,  # type: ignore[assignment]
                                   _subs={1: SimpleNamespace(_wait_for_msgs_task=live.lane.task)})
    live.bus._given_up = True
    await asyncio.wait_for(live.bus.stop(), 5)
    await asyncio.wait({live.lane.task}, timeout=1)
    assert live.lane.task.done() and live.bus._last_seq.get("hu.home", 0) < 60


# --- on a real server ----------------------------------------------------------------------------

def _mm(n: int) -> dict[str, Any]:
    return {"kind": "post", "mm": "abc"[n] * 26, "text": f"post {n}"}


async def _alice(rig: Rig, on_person: Callable[[PersonEvent], None]) -> NatsBus:
    ref: list[NatsBus] = []
    rig.logins["alice"].hook = _service(rig, ref, ["home", "guest"])
    alice, _ = await rig.agent("alice", ["home", "guest"], bus_kw={"on_person": on_person})
    alice.bears_on_ask = lambda ch, i: True
    ref.append(alice)
    for ch in ("home", "guest"):
        await _make_people(rig, alice.name, ch)
    return alice


async def test_the_first_event_of_a_channel_waits_over_a_lost_connection(rig: Rig) -> None:
    """home handed nothing yet, so it has no cursor, and guest goes on meanwhile: the new connection starts home's
    people before the event that waits, not after guest's newest."""
    got: list[tuple[str, str]] = []
    broken = [True]

    def on_person(ev: PersonEvent) -> None:
        if broken[0] and ev.message.text == "post 0":
            raise KeyError(MESSAGE)
        got.append((ev.where, ev.message.text))
    alice = await _alice(rig, on_person)
    await _person(rig, "guest", _mm(1))
    await _person(rig, "home", _mm(0))
    await _person(rig, "home", _mm(1))
    await until(lambda: tried(alice) > 5)
    await _person(rig, "guest", _mm(2))
    await until(lambda: got == [("guest", "post 1"), ("guest", "post 2")], what="the other channel goes on")
    await _drop(alice)
    await until(lambda: rig.logins["alice"].calls == 2 and alice._connected, timeout=10)
    broken[0] = False
    await until(lambda: len(got) == 4, timeout=PAUSE_SEC + 5, what="both posts of home")
    assert got[2:] == [("home", "post 0"), ("home", "post 1")]


async def test_a_stop_while_it_waits_ends_the_tries_and_leaves_the_cursor_before_it(rig: Rig) -> None:
    calls: list[int] = []

    def on_person(ev: PersonEvent) -> None:
        calls.append(ev.stream_seq)
        raise KeyError(MESSAGE)
    alice = await _alice(rig, on_person)
    await _person(rig, "home", _mm(0))
    await _person(rig, "home", _mm(1))
    await until(lambda: len(calls) > 5)
    await asyncio.wait_for(alice.stop(), 10)
    n = len(calls)
    await asyncio.sleep(0.1)
    assert len(calls) == n and set(calls) == {calls[0]} and "hu.home" not in alice._last_seq
