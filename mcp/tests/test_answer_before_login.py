"""RT-6.65 step 4: an answer on an open ask that came live but waits still as the connection breaks or the start is tried
again. The person may take it back in the gap, so past a new login it counts only where the backlog is whole; else it
lapses, and only a no or a withdrawal goes on. A person's post stays live, a reply in a thread comes `replayed`."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from test_backlog_tried_again import YES, _heard, _post, _tick, _words
from test_console_answer import SEQ, World
from test_signed_approval_answer import OWNER
from test_signed_go_after_crash import _process, _signed_go
from test_two_people_marks import _reaction_body
from test_withdrawn_marks import _back_body

from choirbus import backlog
from choirbus.events import ReactionEvent
from choirbus.natsbus import NatsBus

ANSWER, BACK, POST = 60, 61, 59  # places in the stream


class Waits:
    """The process whose backlog is not judged yet: a post and an answer came live after its first login."""

    def __init__(self, w: World, bus: NatsBus, body: bytes, how: str, who: str = OWNER) -> None:
        self.who, self.w, self.bus, self.body, self.lane = who, w, bus, body, "ans" if how == "console" else "hu"
        self.t0, self._cseq = time.time() - 60, 0
        self.logs_in(self.t0)

    @property
    def b(self) -> backlog.Backlog:
        assert self.bus.backlog is not None
        return self.bus.backlog

    def logs_in(self, at: float) -> None:
        self.b.next_cuts(at)
        self.b.logged_in(at)
        self.b.offset, self._cseq = 0.0, 0

    def again(self, retried: bool, at: float) -> None:
        """The connection broke 25 s after the first login, or the start is tried again: the next login."""
        if retried:
            kept = backlog.Kept(self.b.path, self.b.prior)
            self.bus.backlog = self.w.fake.backlog = backlog.Backlog(kept, {"home": [SEQ]})
        self.logs_in(at)

    def record(self, *cut: str) -> None:
        self.b.cut = (self.b.cuts_id, frozenset(cut))

    async def comes(self, seq: int, body: bytes, lane: str = "hu", pending: int = 0, skip: int = 0) -> None:
        """Stored 10 s after the first login and later: before the second one."""
        self._cseq += 1 + skip
        ns = int((self.t0 + 10 + seq - POST) * 1e9)
        await self.bus._on_person_deliver("home", f"bus.{lane}.home.{self.who}",
                                          f"$JS.ACK.BUS.{self.bus.name}_hu_home.1.{seq}.{self._cseq}.{ns}.{pending}", body)

    async def both(self, pending: int, skip: int = 0) -> None:
        await self.comes(POST, _post(), pending=pending + 1, skip=skip)
        await self.comes(ANSWER, self.body, self.lane, pending)

    async def told(self) -> list[dict[str, Any]]:
        await asyncio.sleep(0.05)
        got = await self.w.items(timeout=0.2)
        await self.w.inbox.ack([e for e, _i in got])
        return [i for _e, i in got]


@pytest.fixture
async def waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str) -> AsyncIterator[Waits]:
    (tmp_path / "m.json").write_text(json.dumps({"seq": {"home": 58}, "at": time.time() - 900, "clean": True}))
    signed = _signed_go(monkeypatch, tmp_path)
    w, bus = _process(monkeypatch, tmp_path, False)
    await w.inbox.ensure_connected()
    s = Waits(w, bus, signed if how == "console" else _reaction_body(SEQ), how)
    await s.both(0)
    yield s
    await w.inbox.close()


def _again(tmp_path: Path) -> backlog.Backlog:
    """A start tried again: the process's first login began at 1000, this start's at 1020."""
    first = backlog.Backlog(tmp_path / "m.json", {"home": [SEQ]}, now=1000.0)
    first.next_cuts(1000.0)
    first.logged_in(1000.0)
    b = backlog.Backlog(backlog.Kept(first.path, first.prior), {"home": [SEQ]}, now=1020.0)
    b.next_cuts(1020.0)
    b.logged_in(1020.0)
    b.offset = 0.0
    return b


def test_a_start_tried_again_marks_a_reply_as_read_back_and_an_answer_since_counts(tmp_path: Path) -> None:
    b = _again(tmp_path)
    b.add("home", backlog.Item(60, "dembaca", backlog.POST, SEQ, at=1010.0), pending=2)
    b.add("home", backlog.Item(61, "dembaca", backlog.POST, SEQ, at=1021.0), pending=1)
    b.add("home", backlog.Item(62, "dembaca", backlog.REACTION, SEQ, "+1", at=1022.0), pending=0)
    [(_ch, keep, _dropped)] = b.due(1020.0 + backlog.SETTLE_SEC, ready=True)
    assert [(i.seq, i.live) for i in keep] == [(60, False), (61, True), (62, True)]


def test_in_a_first_start_what_came_after_the_consumer_caught_up_stays_live(tmp_path: Path) -> None:
    """Whether the server's clock is known or not."""
    b = backlog.Backlog(tmp_path / "m.json", {"home": [SEQ]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1000.0)
    b.add("home", backlog.Item(59, "dembaca", backlog.POST, at=900.0), pending=0)
    b.add("home", backlog.Item(60, "dembaca", backlog.POST, SEQ, at=1001.0), pending=0)
    [(_ch, keep, _dropped)] = b.due(1000.0 + backlog.SETTLE_SEC, ready=True)
    assert [i.live for i in keep if i.seq == 60] == [True]


@pytest.mark.parametrize("offset", [0.0, None])
def test_a_yes_from_before_a_start_tried_again_lapses_and_its_withdrawal_goes_on(tmp_path: Path,
                                                                                offset: float | None) -> None:
    """Also while the server's clock is not known."""
    b = _again(tmp_path)
    b.add("home", backlog.Item(59, "dembaca", backlog.POST, at=1005.0), pending=0)
    b.add("home", backlog.Item(60, "dembaca", backlog.REACTION, SEQ, "+1", at=1010.0), pending=1)
    b.add("home", backlog.Item(61, "dembaca", backlog.UNREACTION, SEQ, "+1", at=1015.0), pending=0)
    b.offset = offset
    [(_ch, keep, _dropped)] = b.due(1020.0 + backlog.SETTLE_SEC, ready=True)
    assert [i.seq for i in keep if i.answer] == [61]


LATE = 35.0  # so long ago the second login began: its 30 s are over


@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("why", ["consumer", "cut"])
@pytest.mark.parametrize("how", ["chat", "console"])
async def test_an_answer_and_what_ended_it_read_together_count_as_ended(waits: Waits, why: str, retried: bool) -> None:
    """The new consumer caught up with the withdrawal or the no, in a backlog that is not whole: the yes is never told."""
    waits.again(retried, time.time() - LATE)
    waits.record(*(["home"] if why == "cut" else []))
    await waits.both(1, skip=1 if why == "consumer" else 0)
    await waits.comes(BACK, _back_body(SEQ) if waits.lane == "hu" else _reaction_body(SEQ, "-1"))
    got: list[Any] = []
    tell = waits.w.port._tell_person
    waits.w.port._tell_person = lambda ev, *a, **k: (got.append(ev), tell(ev, *a, **k))[1]  # type: ignore[method-assign,assignment,func-returns-value]
    assert await _tick(waits.bus)
    said = [i.get("answer") for i in await waits.told() if i["kind"] == "reaction"]
    assert said == ([] if waits.lane == "hu" else ["no"])
    assert not [e for e in got if isinstance(e, ReactionEvent) and e.reaction.emoji_name != "-1" and not e.withdrawn]


@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("why", ["consumer", "cut", "late"])
@pytest.mark.parametrize("how", ["chat", "console"])
async def test_an_answer_from_before_the_login_lapses_where_the_backlog_is_not_whole(waits: Waits, why: str,
                                                                                     retried: bool) -> None:
    """Its withdrawal is stored, and has not been delivered when the verdict falls: the consumer's beginning went
    elsewhere, the record names the channel, or the 30 s ran out."""
    waits.again(retried, time.time() - LATE)
    waits.record(*(["home"] if why == "cut" else []))
    await waits.both(1, skip=1 if why == "consumer" else 0)
    assert await _tick(waits.bus)
    (post,) = await waits.told()
    assert post["post"]["id"] == "p" * 26 and "stale" not in post and "replayed" not in post
    await waits.comes(BACK, _back_body(SEQ))
    assert await waits.told() == [] and _words() == {}
    assert waits.b.settled.is_set() and backlog.load_marks(waits.b.path).seq == {"home": BACK}


@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("taken_back", [False, True])
@pytest.mark.parametrize("how", ["chat", "console"])
async def test_the_verdict_waits_until_the_new_connection_caught_up(waits: Waits, retried: bool,
                                                                    taken_back: bool) -> None:
    """The record of the new login comes before what the person said in the gap: nothing is judged by the connection
    before, and a whole backlog gives the answer that stands."""
    waits.again(retried, time.time())
    waits.record()
    assert await _tick(waits.bus) and await waits.told() == []
    await waits.both(1 if taken_back else 0)
    if taken_back:
        assert await _tick(waits.bus) and await waits.told() == []
        await waits.comes(BACK, _back_body(SEQ) if waits.lane == "hu" else _reaction_body(SEQ, "-1"))
    assert await _tick(waits.bus)
    said = [i.get("answer") for i in await waits.told() if i["kind"] == "reaction"]
    assert said == ([YES] if not taken_back else [] if waits.lane == "hu" else ["no"])


@pytest.mark.parametrize("how", ["chat"])
async def test_nothing_is_judged_between_two_connections(waits: Waits) -> None:
    """What the person says meanwhile is not known: not by the last connection's record, nor once its 30 s are over."""
    waits.record()
    waits.bus._stood, waits.bus._connected = True, False
    assert await _tick(waits.bus) and await waits.told() == []
    waits.bus._connected = True
    assert await _tick(waits.bus)
    assert len(await waits.told()) == 2


@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("what", ["withdrawal", "no"])
async def test_a_no_or_a_withdrawal_goes_on_whole_or_not(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, what: str,
                                                         retried: bool) -> None:
    """The agent heard the yes from the process before; what ends it came before the new login too."""
    w, bus = await _heard(monkeypatch, tmp_path / "m.json", ["+1"])
    body = _back_body(SEQ) if what == "withdrawal" else _reaction_body(SEQ, "-1")
    s = Waits(w, bus, body, "chat", "dembaca")
    try:
        await s.comes(BACK, body)
        s.again(retried, time.time() - LATE)
        await s.comes(BACK, body, pending=1)
        assert await _tick(bus)
        (got,) = await s.told()
        assert got["withdrawn"] is True if what == "withdrawal" else got["answer"] == "no"
    finally:
        await w.inbox.close()
