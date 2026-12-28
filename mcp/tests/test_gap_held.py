"""RT-6.35 step 3a: what a lane drops while it is read again is held. Where the new try does not bring it, it is handed on
in stream order, once, before what comes next; where the try works, the lane brings it itself."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_first_event_gap import CH, DM, HU, LANES, Alice, Service, _at, _held, _logs_in, _record
from test_natsbus import Rig, _reply, _unit_bus, rig, until  # noqa: F401 — the fixture
from test_people_over_nats import _hu_reply

from choirbus import backlog, natsbus
from choirbus.natsbus import Message, encode

AGENTS = pytest.mark.parametrize("lane", [CH, DM], ids=["agents", "dms"])


class Lane:
    """One lane of a bus without a server: `comes` is a delivery of stream sequence `seq`, number `n` of its consumer."""

    def __init__(self, lane: str = CH, cursor: int = 5, **kw: Any) -> None:
        self.lane, self.got, self.marked, self.noted = lane, [], [], []  # type: ignore[var-annotated]
        self.bus, self.events = _unit_bus(gap_reconnect_sec=0, **kw)
        self.bus._on_event = lambda ev: self.got.append(ev.message.text)
        self.bus._on_person = lambda ev: (self.got.append(ev.message.text or ev.message.emoji),
                                          self.marked.append((ev.replayed, ev.off)))[0]
        self.bus.on_gap = lambda lane, ranges: self.noted.append((lane, ranges, list(self.got)))
        if cursor:
            _at(self.bus, lane, cursor)
        self.at = time.time()
        self.logs_in()

    def logs_in(self, **kw: Any) -> None:
        _logs_in(self.bus, **kw)
        self.bus._wake.clear()

    async def comes(self, seq: int, n: int, body: dict[str, Any] | None = None) -> None:
        bus, at = self.bus, self.at + seq / 1000
        if self.lane != HU:
            subject = f"bus.ch.home.{bus.name}" if self.lane == CH else f"bus.dm.{bus.name}.{bus.name}"
            await bus._on_deliver(self.lane, subject, _reply(bus, self.lane, seq, n, at), encode(Message("post", str(seq))))
            return
        body = {"v": 1, "mm": f"{seq:z<26}", "name": "dembaca"} | (body or {"kind": "post", "text": str(seq)})
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu_reply(bus.name, "home", seq, n, at), json.dumps(body).encode())

    async def twice(self, *numbers: tuple[int, int]) -> None:
        """`numbers` are dropped for a new try, whose login is made."""
        for seq, n in numbers:
            await self.comes(seq, n)
        assert self.got == []
        self.logs_in()


# --- the new try does not bring it -----------------------------------------------------------------------------------

@LANES
async def test_what_was_dropped_goes_on_in_order_once_before_the_next(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service, gap_reconnect_sec=0.5).up()
    alice.bus.on_gap = lambda _lane, _ranges: noted.append(list(alice.got[lane]))
    noted: list[list[str]] = []
    await alice.says(lane, "a")
    await alice.hears(lane, "a")
    service.misses, service.between = 2, lambda: alice.says(lane, "b")
    alice.bus._last_gap_reconnect = time.monotonic() + 0.5  # so that two are dropped before the try
    await alice.next_login()
    await alice.says(lane, "c", "d")
    await until(lambda: alice.logins == 3 and alice.bus._connected, timeout=10, what="the new try")
    assert alice.got[lane] == ["a"]
    await alice.says(lane, "e", "f")
    await alice.hears(lane, "e", "f")
    await alice.next_login(renewal=True)
    await alice.says(lane, "g")
    await alice.hears(lane, "g")
    assert alice.got[lane] == ["a", "c", "d", "e", "f", "g"] and noted == [["a"]]
    assert not any(alice.bus._gap_held.values())


@LANES
async def test_what_the_try_brings_again_is_handed_on_once(lane: str) -> None:
    one = Lane(lane)
    await one.twice((8, 2), (9, 3))
    for seq, n in ((7, 1), (8, 2), (9, 3), (10, 4)):
        await one.comes(seq, n)
    assert one.got == ["7", "8", "9", "10"] and one.noted == [] and one.bus._gap_held == {lane: {}}


@LANES
async def test_nor_twice_where_it_brings_a_part(lane: str) -> None:
    """The last one of what was held comes itself; the two before it do not."""
    one = Lane(lane)
    await one.twice((8, 2), (9, 3), (11, 4))
    await one.comes(11, 4)
    await one.comes(12, 5)
    assert one.got == ["8", "9", "11", "12"]


async def test_another_gap_while_something_is_still_held() -> None:
    """What the first one held past the event that goes on fills the second one."""
    one = Lane()
    await one.twice((8, 2), (9, 3), (11, 4))
    await one.comes(9, 3)  # goes on, and with it 8
    assert one.got == ["8", "9"]
    await one.comes(14, 6)
    one.logs_in()
    await one.comes(15, 3)
    assert one.got == ["8", "9", "11", "14", "15"]


@LANES
async def test_the_newest_are_kept(monkeypatch: pytest.MonkeyPatch, lane: str) -> None:
    monkeypatch.setattr(natsbus, "GAP_HELD_MAX", 3)
    one = Lane(lane)
    await one.twice(*((8 + i, 2 + i) for i in range(5)))
    await one.comes(20, 8)
    assert one.got == ["10", "11", "12", "20"]
    assert one.noted == [(lane, [(6, 9), (13, 19)], [])]


async def test_every_place_something_may_be_missing_is_noted_before_anything_goes_on() -> None:
    """After the cursor, where the numbers of what is held jump, and before the event that goes on."""
    one = Lane()
    await one.twice((8, 2), (10, 3), (14, 5))
    await one.comes(18, 9)
    assert one.noted == [(CH, [(6, 7), (11, 13), (15, 17)], [])] and one.got == ["8", "10", "14", "18"]


async def test_the_numbers_of_two_logins_do_not_follow_each_other() -> None:
    one = Lane()
    await one.twice((8, 2))
    await one.comes(12, 3)
    assert one.noted == [(CH, [(6, 7), (9, 11)], [])]


async def test_a_message_that_is_not_the_agents_is_none_either_way() -> None:
    """Handed on late, it passes every check of a delivery."""
    one = Lane()
    bus = one.bus
    for seq, subject, body in ((8, "bus.ch.other.agent-x", encode(Message("post", "8"))), (9, f"bus.ch.home.{bus.name}", b"{}")):
        await bus._on_deliver(CH, subject, _reply(bus, CH, seq, seq - 6), body)
    one.logs_in()
    await one.comes(12, 6)
    assert one.got == ["12"]


@pytest.mark.parametrize("why", ["another stream", "not granted"])
async def test_a_forgotten_cursor_takes_it_along(why: str) -> None:
    one = Lane(guests=("guest",))
    await one.comes(8, 2)
    if why == "another stream":
        one.bus._forget_cursor(CH)
    else:
        one.bus._gap_held["guest"] = one.bus._gap_held.pop(CH)
        one.bus._chan_record = (1, 1.0, {"home": ""})
        one.bus._forget_cursors()
    assert not one.bus._gap_held


# --- nothing comes after the try --------------------------------------------------------------------------------------

@AGENTS
async def test_it_goes_on_without_a_next_event_and_a_later_login_still_brings_the_rest(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:  # noqa: F811
    monkeypatch.setattr(backlog, "SETTLE_SEC", 0.6)
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    noted: list[Any] = []
    alice.bus.on_gap = lambda *a: noted.append(a)
    await alice.says(lane, "a")
    await alice.hears(lane, "a")
    service.misses, service.between = 2, lambda: alice.says(lane, "b")
    await alice.next_login()
    await alice.says(lane, "c")
    await alice.hears(lane, "a", "c")
    assert alice.logins == 3 and len(noted) == 1 and list(alice.bus.gaps_left()) == [lane]
    await alice.next_login(renewal=True)
    await alice.hears(lane, "a", "c", "b")
    await alice.says(lane, "d")
    await alice.hears(lane, "d")
    assert alice.got[lane] == ["a", "c", "b", "d"] and alice.bus.gaps_left() == {}


async def _silence(one: Lane) -> None:
    one.bus._connected, one.bus._opened_at = True, time.monotonic() - backlog.SETTLE_SEC - 1
    one.bus._gaps_silent()
    await asyncio.sleep(0.02)


async def test_the_next_event_after_that_leaves_nothing_out() -> None:
    one = Lane()
    await one.twice((8, 2))
    await _silence(one)
    await _silence(one)
    assert one.got == ["8"] and one.bus.since()[CH][0] == 5
    await one.comes(12, 4)
    assert one.got == ["8", "12"] and [r for _, r, _ in one.noted] == [[(6, 7)], [(9, 11)]]


async def test_a_persons_events_wait_for_the_next_one() -> None:
    one = Lane(HU)
    await one.twice((8, 2))
    await _silence(one)
    assert one.got == [] and one.noted == [] and one.bus._hello_since()[natsbus.HU_SINCE + "home"][0] == 5
    await one.comes(12, 4)
    assert one.got == ["8", "12"]


async def test_an_event_that_comes_meanwhile_waits_its_turn() -> None:
    one, slow = Lane(), asyncio.Event()
    await one.twice((8, 2), (9, 3))

    async def hands(ev: Any) -> None:
        await slow.wait()
        one.got.append(ev.message.text)

    one.bus._on_event = hands
    await _silence(one)
    later = asyncio.create_task(one.comes(12, 6))
    await asyncio.sleep(0.02)
    slow.set()
    await later
    assert one.got == ["8", "9", "12"] and one.bus.since()[CH][0] == 12


async def test_nothing_goes_on_by_itself_once_something_comes() -> None:
    """The event came just before: what is held past it waits for the lane."""
    one = Lane()
    await one.twice((8, 2), (9, 3))

    async def hands(ev: Any) -> None:
        await asyncio.sleep(0.02)
        one.got.append(ev.message.text)

    one.bus._on_event = hands
    one.bus._connected, one.bus._opened_at = True, time.monotonic() - backlog.SETTLE_SEC - 1
    one.bus._gaps_silent()
    await one.comes(8, 2)
    await asyncio.sleep(0.05)
    assert one.got == ["8"] and one.bus.since()[CH][0] == 8
    await one.comes(9, 3)
    assert one.got == ["8", "9"]


# --- the end meanwhile ------------------------------------------------------------------------------------------------

@LANES
async def test_a_session_that_ends_during_the_try_hands_on_nothing(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:  # noqa: F811
    monkeypatch.setattr(backlog, "SETTLE_SEC", 0.3)
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    await alice.says(lane, "a")
    await alice.hears(lane, "a")
    service.misses, service.between = 2, lambda: alice.says(lane, "b")
    await alice.next_login()
    await alice.says(lane, "c")
    await until(lambda: alice.logins == 3 and alice.bus._connected and bool(alice.bus._gap_held.get(lane)),
                timeout=10, what="the try")
    await alice.bus.stop()
    await asyncio.sleep(0.6)
    assert alice.got[lane] == ["a"] and not alice.bus._gap_held


async def test_nor_does_one_that_ends_while_it_is_handed_on() -> None:
    one = Lane()
    await one.twice((8, 2), (9, 3))

    def last(ev: Any) -> None:
        one.got.append(ev.message.text)
        one.bus._stopping = True

    one.bus._on_event = last
    await one.bus._gap_hands(CH)
    assert one.got == ["8"]


@LANES
async def test_a_connection_that_ends_meanwhile_loses_none_of_it(lane: str) -> None:
    one, waits = Lane(lane), asyncio.Event()
    await one.twice((8, 2), (9, 3))
    hands = one.bus._on_event, one.bus._on_person

    async def stuck(ev: Any) -> None:
        if ev.stream_seq == 9:
            await waits.wait()
        one.got.append(ev.message.text)

    one.bus._on_event = one.bus._on_person = stuck
    coming = asyncio.create_task(one.comes(12, 5))
    await asyncio.sleep(0.02)
    coming.cancel()
    await asyncio.gather(coming, return_exceptions=True)
    one.bus._on_event, one.bus._on_person = hands
    assert one.got == ["8"]
    one.logs_in()
    await one.comes(13, 3)
    one.logs_in()
    await one.comes(14, 4)
    assert one.got == ["8", "9", "13", "14"]


# --- what people said on an ask -----------------------------------------------------------------------------------------

YES, NO = {"kind": "reaction", "emoji": "+1", "ref": 3}, {"kind": "reaction", "emoji": "-1", "ref": 3}
BACK, SEEN = {"kind": "unreaction", "emoji": "+1", "ref": 3}, {"kind": "reaction", "emoji": "eyes", "ref": 3}
REPLIES, SAYS = {"kind": "post", "text": "go", "root": 3}, {"kind": "post", "text": "hello"}
HOLDS = {
    "a yes": (YES, [], [3]), "a reply": (REPLIES, [("go", (True, backlog.REPLY))], [3]),
    "a no": (NO, [("-1", (False, ""))], []), "a withdrawal": (BACK, [("+1", (False, ""))], []),
    "a remark": (SEEN, [("eyes", (False, ""))], []), "a post": (SAYS, [("hello", (False, ""))], []),
}


def _asks(one: Lane, is_open: bool, path: Path) -> list[int]:
    lapsed: list[int] = []
    one.bus.bears_on_ask = lambda _ch, i: is_open and i.target == 3
    one.bus.lapse_ask = lambda _ch, i, _at: not lapsed.append(i.target)  # type: ignore[func-returns-value]
    one.bus.backlog = b = backlog.Backlog(path, {})
    b.live_from = one.at - 60
    return lapsed


@pytest.mark.parametrize("body, goes_on, lapses", HOLDS.values(), ids=HOLDS)
async def test_an_answer_held_meanwhile_counts_not_and_its_ask_lapses(
        tmp_path: Path, body: dict[str, Any], goes_on: list[Any], lapses: list[int]) -> None:
    """A later word of its person may be missing. A no and a withdrawal end an answer only; a reply comes `stale`."""
    one = Lane(HU)
    lapsed = _asks(one, True, tmp_path / "m.json")
    await one.comes(8, 2, body)
    one.logs_in()
    assert one.got == [] and lapsed == []
    await one.comes(12, 5)
    assert list(zip(one.got, one.marked, strict=True)) == [*goes_on, ("12", (False, ""))] and lapsed == lapses


async def test_on_an_ask_that_is_not_open_it_goes_on_as_any_event(tmp_path: Path) -> None:
    one = Lane(HU)
    lapsed = _asks(one, False, tmp_path / "m.json")
    await one.comes(8, 2, YES)
    one.logs_in()
    await one.comes(12, 5)
    assert one.got == ["+1", "12"] and lapsed == []


async def test_the_answers_the_agent_had_lapse_before_anything_goes_on() -> None:
    one = Lane(HU)
    one.bus.answered_asks = lambda _ch: [7]
    one.bus.lapse_ask = lambda _ch, i, _at: not one.got.append(f"lapsed {i.target}")
    await one.comes(8, 2)
    one.logs_in()
    await one.comes(12, 5)
    assert one.got == ["lapsed 7", "8", "12"]


async def test_while_the_backlog_is_held_it_joins_it_and_counts_as_from_before_the_loss(tmp_path: Path) -> None:
    one = Lane(HU, cursor=0)
    one.bus.backlog = b = _held(tmp_path)
    one.logs_in()
    b.live_from = one.at - 60
    b.offset = 0.0
    await one.comes(48, 2, YES | {"ref": 40})
    await one.comes(49, 3)
    b.lost()
    b.next_cuts(one.at)
    b.logged_in(one.at, ["home"])
    one.logs_in()
    await one.comes(52, 5)
    c = b._chans["home"]
    assert one.got == [] and [i.seq for i in c.items] == [48, 49, 52] and c.broke == {48, 49} and c.missed
    ((_ch, keep, dropped),) = b.due(one.at + backlog.SETTLE_SEC + 1, True)
    assert [i.seq for i in keep] == [49, 52] and [(i.seq, i.unsure) for i in dropped] == [(48, True)]


# --- a gap that was none ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("echo", [True, False])
async def test_the_ranges_of_a_gap_that_was_none_end(echo: bool) -> None:
    """The record says only later that the login service keeps its consumers' numbers."""
    one, over = Lane(cursor=5), []  # type: ignore[var-annotated]
    one.bus.on_gap_over = lambda *a: bool(over.append(a))
    one.bus._no_record = True
    one.logs_in(echo=None)
    one.bus._cut_for = None
    await one.comes(8, 4)
    assert one.got == ["8"] and one.noted == [(CH, [(6, 7)], [])] and over == []
    _record(one.bus, echo)
    assert over == ([] if echo else [(CH, 5, 7)])


@LANES
async def test_a_lane_read_again_whole_ends_its_ranges_as_it_passes_them(lane: str) -> None:
    left, over = [True, False], []  # type: ignore[var-annotated]
    one = Lane(lane)

    def ends(*a: Any) -> bool:
        over.append(a)
        return left.pop(0)

    one.bus.on_gap_over = ends
    for n in range(4):
        await one.comes(6 + n, 1 + n)
    assert over == [(lane, 5, 6), (lane, 5, 7)]  # until none is left


async def test_not_where_its_numbers_jump_after_all() -> None:
    one, over = Lane(), []  # type: ignore[var-annotated]
    one.bus.on_gap_over = lambda *a: not over.append(a)  # type: ignore[func-returns-value]
    await one.comes(6, 1)
    await one.comes(9, 3)
    one.logs_in()
    await one.comes(10, 3)
    assert over == [(CH, 5, 6)] and one.got == ["6", "9", "10"] and one.noted == [(CH, [(7, 8)], ["6"])]


async def test_nor_where_they_jump_and_the_lane_goes_on_at_once() -> None:
    """The first event's hand-over failed, so the cursor, and with it the one try, is the same."""
    one, over = Lane(), []  # type: ignore[var-annotated]
    one.bus.on_gap_over = lambda *a: not over.append(a)  # type: ignore[func-returns-value]
    await one.twice((9, 3))
    hands = one.bus._on_event

    def fails(_ev: Any) -> None:
        raise RuntimeError

    one.bus._on_event = fails
    await one.comes(6, 1)
    one.bus._on_event = hands
    await one.comes(12, 5)
    assert one.got == ["9", "12"] and over == [] and one.noted == [(CH, [(6, 8), (10, 11)], [])]
