"""RT-6.65 (#1524): two people marks. The bus's in-process cursor follows every person's event it passed on; the
durable position in the marks file moves only once an event reached the agent or its verdict dropped it, never past
one still queued or held back by the foreign gate (RT-6.63), and the next process sends it after a clean `bye` too."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_console_answer import SEQ, World
from test_natsbus import FakeLogin, _unit_bus

from choirbus import backlog, foreigngate, natsbus
from choirbus.backlog import POST, REACTION, Backlog, Item
from choirbus.natsbus import NatsBus, NatsSettings


def _seqs(items: list[Item]) -> list[int]:
    return [i.seq for i in items]


def _hu(bus: NatsBus, sseq: int, cseq: int, pending: int = 0) -> str:
    """The reply subject of the bus's people consumer of home, ten minutes old, with `pending` more behind it."""
    return f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{int((time.time() - 600) * 1e9)}.{pending}"


def _post_body(mm: str) -> bytes:
    return json.dumps({"v": 1, "kind": "post", "text": "hi", "name": "dembaca", "mm": mm}).encode()


def _reaction_body(ref: int, emoji: str = "+1") -> bytes:
    return json.dumps({"v": 1, "name": "dembaca", "kind": "reaction", "mm": "q" * 26, "emoji": emoji,
                       "ref": ref}).encode()


def _wired(monkeypatch: pytest.MonkeyPatch, path: Path, open_asks: dict[str, list[int]] | None = None,
           ask: bool = True) -> tuple[World, NatsBus, Backlog]:
    """A process: the port and its inbox (`World`), its bus and its backlog, wired as nats_port does."""
    w = World(monkeypatch, ask=ask)
    bus, _ = _unit_bus()
    b = Backlog(path, open_asks or {})
    bus.backlog = w.fake.backlog = b
    bus._on_person = w.port._on_person
    bus.on_answer = w.port._on_console_answer
    return w, bus, b


@pytest.mark.parametrize("held_by", ["queue", "foreign gate"])
async def test_the_durable_mark_never_passes_an_event_still_waiting_when_a_later_one_is_handed_over(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, held_by: str) -> None:
    """RT-6.65 step 5: dembaca's post 30 waits in the queue (or the foreign gate holds it, RT-6.63), the yes 31 on the
    open ask is handed over: the bus's cursor is at 31, the durable mark stays at 29 until 30 is let go."""
    path = tmp_path / "m.json"
    w, bus, b = _wired(monkeypatch, path)
    gate = w.inbox._foreign
    if held_by == "foreign gate":
        async def later(event: Any, channel_type: str | None) -> str:
            return foreigngate.LATER
        monkeypatch.setattr(gate, "_foreign", later)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 30, 1), _post_body("p" * 26))
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 31, 2), _reaction_body(SEQ))
        await asyncio.sleep(0.05)
        events = await w.inbox.take(timeout_sec=1, max_events=1)
        assert [e.kind for e in events] == ["reaction"]
        await w.inbox.ack(events)
        assert bus._last_seq["hu.home"] == 31 and backlog.load_marks(path).seq == {"home": 29}
        if held_by == "queue":
            rest = await w.inbox.take(timeout_sec=1)
            assert [e.post.id for e in rest] == ["p" * 26]
            await w.inbox.ack(rest)
        else:
            gate.let_go("p" * 26)  # its ask answered (foreignanswer.apply)
        assert backlog.load_marks(path).seq == {"home": 31}
    finally:
        await w.inbox.close()


async def test_after_a_bye_the_next_process_starts_after_the_mark_and_nothing_handed_comes_again(
        tmp_path: Path) -> None:
    """RT-6.65 step 1: process 1 handled up to 40 and said bye (its consumer goes): the next one's first hello sends
    40 without an open ask, so the consumer made anew starts after it; 40 itself is no part of the backlog."""
    path = tmp_path / "m.json"
    first = Backlog(path, {})
    first.handled("home", 40)
    first.bye()
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    bus.backlog = b = Backlog(path, {})
    assert b.starts() == {"home": 40}
    assert bus._backlog_cuts() and bus._hello_since()[natsbus.HU_SINCE + "home"] == (40, 0)
    b.add("home", Item(40, "dembaca", POST, 0, at=1.0), pending=1)  # a repeat (a start by time): not held
    b.add("home", Item(41, "dembaca", POST, 0, at=2.0), pending=0)
    b.cut = (b.cuts_id, frozenset())
    [(_ch, keep, dropped)] = b.due(time.time(), ready=True)
    assert keep == [] and _seqs(dropped) == [41]  # after a clean end only answers to open asks come back
    assert bus._backlog_task is not None
    bus._backlog_task.cancel()


async def test_a_remark_and_a_verdict_before_the_end_do_not_come_again(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    """RT-6.65 step 5: a 👀 on no ask (a remark the inbox drops) at 50 and a permission verdict at 51 move the
    durable mark by their verdict; after the bye the next process starts after 51, and neither is read back."""
    path = tmp_path / "m.json"
    w, bus, b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 50, 1), _reaction_body(SEQ + 400, "eyes"))
        verdict = {"v": 1, "kind": "verdict", "agent": bus.name, "request": "abcde", "behavior": "deny"}
        await bus._on_person_deliver("home", "bus.ans.home.dembaca", _hu(bus, 51, 2), json.dumps(verdict).encode())
        await asyncio.sleep(0.05)
        assert await w.inbox.take(timeout_sec=0.2) == []
        assert backlog.load_marks(path).seq == {"home": 51}
        await bus.stop()  # not connected: no bye, the durable mark written all the same
        b.bye()
    finally:
        await w.inbox.close()
    nxt = Backlog(path, {"home": [SEQ]})
    assert nxt.starts() == {"home": 51} and nxt._processed("home") == (51, False)  # the older of ask and mark
    alone = Backlog(path, {})
    assert alone.starts() == {"home": 51}
    for seq in (50, 51):
        alone.add("home", Item(seq, "dembaca", REACTION, 0, "eyes", at=1.0), pending=0)
    assert alone._chans["home"].items == []


async def test_a_death_between_hand_over_and_file_hands_on_twice_but_approves_once(monkeypatch: pytest.MonkeyPatch,
                                                                                   tmp_path: Path) -> None:
    """RT-6.65 step 5: process 1 hands the yes 60 to the agent and dies before the file says so, and dies with the post
    61 still queued: process 2 (a fresh crash) reads both back. The post comes again, marked replayed: rather twice
    than lost. The yes comes to no second approval: its seen mark (asks.mark_seen) is kept at the hand-over."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 59, 1), _reaction_body(SEQ + 400, "eyes"))
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 60, 2), _reaction_body(SEQ))
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 61, 3), _post_body("r" * 26))
        await asyncio.sleep(0.05)
        events = await w.inbox.take(timeout_sec=1, max_events=1)
        assert [e.kind for e in events] == ["reaction"]
        assert backlog.load_marks(path).seq == {"home": 59}  # neither 60 nor 61 has reached the agent
        monkeypatch.setattr(backlog, "save_marks", lambda p, m: None)  # dies before the file is written
        await w.inbox.ack(events)
        monkeypatch.undo()
    finally:
        await w.inbox.close()
    w2, bus2, b2 = _wired(monkeypatch, path, {"home": [SEQ]}, ask=False)
    assert b2.fresh and b2.starts() == {"home": 59}
    bus2.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus2._presence_read = True
    b2.cuts_id = "a" * 32
    b2.cut = (b2.cuts_id, frozenset())
    try:
        await w2.inbox.ensure_connected()
        await bus2._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus2, 60, 1, 1), _reaction_body(SEQ))
        await bus2._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus2, 61, 2, 0), _post_body("r" * 26))
        await bus2._backlog_tick()
        await asyncio.sleep(0.05)
        events = await w2.inbox.take(timeout_sec=1)
        assert [(e.kind, e.post.id, e.replayed) for e in events] == [("watched_channel", "r" * 26, True)]
        await w2.inbox.ack(events)
        assert backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w2.inbox.close()
