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
    # after a clean end only answers to open asks come back, and a post from while no process ran, marked so: the
    # port keeps of those what is for the agent (step 8, #1645)
    assert _seqs(keep) == [41] and dropped == [] and b.off("home", 41) == backlog.OFF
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
    assert nxt.starts() == {"home": 51} and nxt._processed("home") == (51, backlog.NEVER)  # the older of ask and mark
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


def _judge(b: Backlog) -> tuple[list[Item], list[Item]]:
    """The verdict of a whole backlog of home, as the record for this login says."""
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    [(_ch, keep, dropped)] = b.due(time.time(), ready=True)
    return keep, dropped


def test_a_held_post_does_not_bring_what_was_handed_after_it_again_after_a_crash(tmp_path: Path) -> None:
    """RT-6.65 step 7: post 11 waits at the foreign gate (its ask may wait a day), 12 to 19 are handed over, then the
    process dies. The durable mark stays at 10, and the file names 12 to 19 as done: the next process (a fresh crash)
    reads 11 back as today and skips the eight it already handed over."""
    path = tmp_path / "m.json"
    first = Backlog(path, {})
    first.pin("home", 11).held = True
    for seq in range(11, 20):
        first.handled("home", seq)
    assert backlog.load_marks(path).seq == {"home": 10}
    done = json.loads(path.read_text()).get("done")
    nxt = Backlog(path, {})
    assert nxt.fresh and nxt.starts() == {"home": 10}
    for seq in range(11, 20):
        nxt.add("home", Item(seq, "dembaca", POST, 0, at=1.0), pending=19 - seq)
    keep, dropped = _judge(nxt)
    assert _seqs(keep) == [11] and dropped == []
    assert done == {"home": list(range(12, 20))}


def test_past_the_cap_the_durable_mark_moves_past_a_held_post(tmp_path: Path) -> None:
    """RT-6.65 step 7: the file names at most DONE_CAP events done past the mark; one more and the mark moves anyway,
    past the post still held (the foreign gate keeps its entry), so the file stays small."""
    path = tmp_path / "m.json"
    b = Backlog(path, {})
    p = b.pin("home", 11)
    p.held = True
    last = 11 + backlog.DONE_CAP + 1
    for seq in range(11, last + 1):
        b.handled("home", seq)
    marks = backlog.load_marks(path)
    assert marks.seq == {"home": 12} and marks.done["home"] == list(range(13, last + 1))
    assert len(marks.done["home"]) == backlog.DONE_CAP
    b.handled("home", last + 1)  # the next one moves it on by one
    assert backlog.load_marks(path).seq == {"home": 13} and len(backlog.load_marks(path).done["home"]) == backlog.DONE_CAP
    p.held = False
    p.settle()  # let go below the mark: nothing moves back
    assert backlog.load_marks(path).seq == {"home": last + 1} and "home" not in backlog.load_marks(path).done


@pytest.mark.parametrize("way", ["held in the backlog", "pinned after it"])
def test_the_first_live_post_after_a_clean_start_is_not_lost_at_a_crash(tmp_path: Path, way: str) -> None:
    """RT-6.65 step 7: process 1 ended clean at 40; process 2 gets the post 41 live, it waits in the queue, and process
    2 dies before it moves the mark. The file names 41 as the first sequence that counts as today: process 3 (a fresh
    crash) reads it back as today, while what lies between the mark and it counts as after a clean end."""
    path = tmp_path / "m.json"
    first = Backlog(path, {})
    first.handled("home", 40)
    first.bye()
    second = Backlog(path, {})
    now = time.time()
    second.next_cuts(now)
    second.logged_in(now)
    if way == "held in the backlog":
        second.add("home", Item(41, "dembaca", POST, 0, at=now + 1), pending=0)
        assert second._chans["home"].items[0].live
    else:
        second.close("home")
        second.pin("home", 41).queued = True
        second.handled("home", 41)
    assert backlog.load_marks(path).seq == {"home": 40}
    today = json.loads(path.read_text()).get("today")
    third = Backlog(path, {})
    third.add("home", Item(41, "dembaca", POST, 0, at=now + 1), pending=0)
    keep, _dropped = _judge(third)
    assert _seqs(keep) == [41]
    assert today == {"home": 41} and third.fresh and third._processed("home") == (40, 41)


async def test_a_stream_made_anew_while_no_process_ran_drops_the_mark(monkeypatch: pytest.MonkeyPatch,
                                                                      tmp_path: Path) -> None:
    """RT-6.65 step 1: the mark is 5000, `BUS` is made anew and numbers from 1; the ask 12 is open and dembaca's 👍 is
    13. A new process has no cursor to reset (`NatsBus._stream_reset`), but the 👍 lies below the mark and was stored
    after the newest event the mark handled (`stamp`): the mark falls away, and the 👍 counts."""
    path = tmp_path / "m.json"
    old = time.time() - 3600
    path.write_text(json.dumps({"seq": {"home": 5000}, "at": old, "clean": True, "stamp": {"home": old}}))
    _w, bus, b = _wired(monkeypatch, path, {"home": [12]}, ask=False)
    assert b.starts() == {"home": 11}
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 13, 1, 0), _reaction_body(12))
    assert "home" not in b.marks.seq and b._processed("home") == (0, backlog.NEVER)
    keep, _dropped = _judge(b)
    assert _seqs(keep) == [13]


def test_the_marks_file_of_before_reads_on(tmp_path: Path) -> None:
    """RT-6.65 step 1: a file with `carried` (or none) reads as today past each position not carried; the new fields
    are written beside the old, so an older host reads on from it."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 40, "town": 7}, "at": 1.0, "clean": False, "carried": ["town"]}))
    assert backlog.load_marks(path).today == {"home": 41}
    path.write_text(json.dumps({"seq": {"home": 40}, "at": 1.0, "clean": False}))
    assert backlog.load_marks(path).today == {"home": 41}
    backlog.save_marks(path, backlog.Marks({"home": 40, "town": 7}, 1.0, False, {"home": 41}, {"home": [43]}))
    raw = json.loads(path.read_text())
    assert raw["carried"] == ["town"] and raw["seq"] == {"home": 40, "town": 7}
    assert backlog.load_marks(path).done == {"home": [43]}


@pytest.mark.parametrize("whole", [True, False])
def test_a_console_verdict_never_comes_back_after_a_fresh_crash(tmp_path: Path, whole: bool) -> None:
    """RT-6.65 step 4: a `deny` from the console's pause (an `OTHER` of the people's lane) came past the mark before a
    crash: after a fresh crash it is no part of what counts as today, whole or not; only a live one goes on."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 30}, "at": time.time() - 60, "clean": False}))
    b = Backlog(path, {})
    assert b.fresh
    b.add("home", Item(31, "dembaca", backlog.OTHER, at=1.0), pending=1)
    b.add("home", Item(32, "dembaca", REACTION, 0, "eyes", at=1.0), pending=0)
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset() if whole else frozenset({"home"}))
    b.logged_in(time.time() - backlog.SETTLE_SEC)
    [(_ch, keep, dropped)] = b.due(time.time(), ready=True)
    assert _seqs(keep) == [32] and _seqs(dropped) == [31]


def test_a_channel_the_settings_no_longer_name_loses_its_position_but_one_the_credential_leaves_out_keeps_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 1: the file holds positions for home and the guest town. A session whose settings still name town
    keeps its position even while the credential does not grant it (RT-6.10 step 8); one whose settings no longer
    name it deletes it at once, so town joined again later starts at new messages, not at 14 days of backlog."""
    from choirbus import nats_port
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 40, "town": 70}, "at": time.time() - 5 * 86400, "clean": True}))
    monkeypatch.setattr(backlog, "marks_path", lambda key: path)
    monkeypatch.setattr(nats_port, "_open_ask_seqs", lambda key, now: {})
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=("town",)), FakeLogin(), "alice",
                  lambda e: None)
    bus._chan_record = (0, 0.0, {"home": ""})  # the credential leaves town out
    assert bus._not_granted("town")
    bus._forget_cursors()
    b = nats_port._backlog_of("bot1", {}, bus.channels)
    assert b is not None and b.starts() == {"home": 40, "town": 70}
    assert backlog.load_marks(path).seq == {"home": 40, "town": 70}
    alone = nats_port._backlog_of("bot1", {}, ["home"])
    assert alone is not None and alone.starts() == {"home": 40}
    assert backlog.load_marks(path).seq == {"home": 40}
