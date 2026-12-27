"""RT-6.65 (#1524): two people marks. The bus's in-process cursor follows every person's event it passed on; the
durable position in the marks file moves only once an event reached the agent or its verdict dropped it, never past
one still queued or held back by the foreign gate (RT-6.63), and the next process sends it after a clean `bye` too."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_console_answer import SEQ, World
from test_natsbus import FakeLogin, _unit_bus

from choirbus import backlog, foreignarrival, foreignentry, natsbus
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
            return foreignarrival.LATER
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


async def test_a_held_post_handed_on_by_a_changed_setting_lets_the_durable_mark_pass(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 7 (#1524): the foreign gate holds dembaca's post 30; no answer releases it, a changed setting does
    (`_held_again` or the sweep, both by `_hand_on`, its entry marked `out`). Then the durable mark passes 30: the
    entry, not the mark, brings it back until the agent took it, so a crash after that hands it on no second time."""
    path = tmp_path / "m.json"
    w, bus, b = _wired(monkeypatch, path)
    gate = w.inbox._foreign

    async def later(event: Any, channel_type: str | None) -> str:
        return foreignarrival.LATER
    monkeypatch.setattr(gate, "_foreign", later)
    handed: list[str] = []

    async def classified(event: Any, channel_type: str | None) -> None:
        handed.append(event.post.id)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 30, 1), _post_body("p" * 26))
        await asyncio.sleep(0.05)
        assert bus._last_seq["hu.home"] == 30 and backlog.load_marks(path).seq.get("home", 0) < 30
        held = foreignentry.Held(post="p" * 26, root="", channel="home", kind="mention", source="person",
                                 who="dembaca", anchor="dembaca", home="home", agent=gate.me or "bot1",
                                 at=int(time.time()), out=True)
        monkeypatch.setattr(w.inbox, "_classified", classified)
        await gate._hand_on(held, SimpleNamespace(id="p" * 26, channel_id="home"))
        assert handed == ["p" * 26] and backlog.load_marks(path).seq == {"home": 30}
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
    assert _seqs(keep) == [11] and _seqs(dropped) == list(range(12, 20))  # the cursor passes them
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
    second.offset = 0.0  # the server's clock known, as the host's (RT-6.65 step 3)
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


# --- the fifth review of #1553 ------------------------------------------------------------------------

ASKED = 50  # the open ask the answers below bear on


def _go(seq: int, choice: str = "go", signed: bool = True, done: bool = False) -> Item:
    """dembaca's console answer to ASKED, `signed` with a proof, `done` by the previous process."""
    return Item(seq, "dembaca", backlog.ANSWER, ASKED, "+1" if choice == "go" else "-1", signed=signed, done=done)


def _thumb(seq: int, emoji: str = "+1", done: bool = False, kind: str = REACTION) -> Item:
    return Item(seq, "dembaca", kind, ASKED, emoji, done=done)


@pytest.mark.parametrize(("items", "goes_on"), [
    ([_go(60), _thumb(61)], [60, 61]),                       # the signed go keeps its proof beside the 👍
    ([_go(60), _go(61, signed=False), _thumb(62)], [60, 62]),  # an unsigned go between is the same word
    ([_go(60), _thumb(61, "-1"), _thumb(62)], [62]),          # a 👎 between: the go was taken back
    ([_go(60), _go(61, "no"), _thumb(62)], [62]),             # a console no between: the same
    ([_go(60), _thumb(61, "-1")], [61]),                      # a no after it: the no alone
    ([_go(60, signed=False), _thumb(61)], [61]),              # nothing signed: the latest alone
    # what the previous process handed over (`done`) counts for the last word and never goes on
    ([_thumb(60), _thumb(61, "-1", done=True)], []),          # a yes waiting, the no after it handed over
    ([_go(60), _thumb(61, "-1", done=True)], []),             # the same with a signed go
    ([_thumb(60), _thumb(61, done=True, kind=backlog.UNREACTION)], []),  # a 👍 waiting, its withdrawal handed over
    ([_thumb(60), _thumb(61, "-1", done=True), _thumb(62, done=True)], []),  # yes, no, yes: the first yes not
    ([_go(60), _thumb(61, done=True)], [60]),                 # a signed go waiting, then its 👍 handed over
    ([_go(59), _go(60, signed=False), _thumb(61, done=True)], [59, 60]),  # the waiting word keeps its proof
    # a 👎 taken back no longer stands: the signed go and the 👍 are one run again
    ([_go(60), _thumb(61, "-1"), _thumb(62, "-1", kind=backlog.UNREACTION), _thumb(63)], [60, 63]),
    ([_thumb(60), _thumb(61, done=True)], [60]),              # the same 👍 again, handed over: the waiting one goes on
    ([_thumb(60, "-1"), _go(61), _thumb(62, "-1", done=True)], []),  # a no again handed over: the go stays taken back
    ([_thumb(60, done=True), _thumb(61, "-1"), _thumb(62, "-1", kind=backlog.UNREACTION), _thumb(63, done=True)], []),
])
def test_a_signed_go_before_the_same_word_unsigned_goes_on_and_never_past_a_no(items: list[Item],
                                                                                 goes_on: list[int]) -> None:
    """RT-6.65 step 4: per person and ask the latest answer alone, but a signed console go followed by the same word
    unsigned (a 👍 in the chat) hands on both, so a pinned host still gets the proof. A different word between them
    (a 👎, a console no) means the go was taken back: it never comes back to life. What the previous process handed
    over (`done`) counts for the last word but never goes on: where it is the last word, the newest waiting one of
    the same word before it goes on in its place, none past another word that still stands; a withdrawn one ends no
    run."""
    assert _seqs(backlog.survivors(items, frozenset({ASKED}), 0, backlog.NEVER)) == goes_on


def test_the_withdrawal_of_a_thumb_handed_over_is_told_also_after_an_earlier_one_that_waited() -> None:
    """RT-6.65 step 4: dembaca's 👍 at 60 waited and was taken back at 61, the 👍 at 62 was handed over (`done`) and
    taken back at 63. What the withdrawal at 63 bears on is the 👍 at 62, the newest before it: it is told; the
    withdrawal at 61, of a 👍 never handed on, is not."""
    items = [_thumb(60), _thumb(61, kind=backlog.UNREACTION), _thumb(62, done=True), _thumb(63, kind=backlog.UNREACTION)]
    assert _seqs(backlog.survivors(items, frozenset({ASKED}), 0, backlog.NEVER)) == [63]


@pytest.mark.parametrize(("items", "processed", "told"), [
    ([_thumb(60, done=True), _thumb(61), _thumb(62, kind=backlog.UNREACTION)], 0, [62]),  # the first 👍 handed over
    ([_thumb(60), _thumb(61), _thumb(62, kind=backlog.UNREACTION)], 60, [62]),            # the first 👍 before the mark
    ([_thumb(60), _thumb(61), _thumb(62, kind=backlog.UNREACTION)], 0, [62]),             # neither: the inbox decides (`given`)
    ([_thumb(60, done=True), _go(61), _thumb(62, kind=backlog.UNREACTION)], 0, [61, 62]),  # a go between stands
])
def test_the_withdrawal_of_the_same_thumb_twice_is_told_when_either_was_handed_on(
        items: list[Item], processed: int, told: list[int]) -> None:
    """RT-6.65 step 4: dembaca's 👍 came twice, at 60 and 61, and was taken back at 62. The withdrawal takes back
    both, so it is told when one of them was handed on (`done`, or at most `processed`), not only the newest."""
    assert _seqs(backlog.survivors(items, frozenset({ASKED}), processed, backlog.NEVER)) == told


def _answer_body(proof: str = "") -> bytes:
    body = {"v": 1, "kind": "answer", "ask": ASKED, "choice": "go", "card": "a" * 64, "name": "dembaca"}
    return json.dumps(body | ({"proof": proof} if proof else {})).encode()


@pytest.mark.parametrize("clean", [False, True])
async def test_a_signed_go_and_then_a_thumb_hand_on_the_signed_go(tmp_path: Path, clean: bool) -> None:
    """RT-6.65: dembaca answers the open ask 50 with a signed console go at 60 and a 👍 at 61, either after the
    previous process handled 59 and crashed (a fresh crash) or while no process ran (a clean end long ago). The next
    process hands on the signed go with its proof, then the 👍: the inbox's rules decide, the proof is not lost."""
    path = tmp_path / "m.json"
    at = time.time() - (5 if not clean else 5 * 3600)
    path.write_text(json.dumps({"seq": {"home": 59}, "at": at, "clean": clean}))
    answers: list[natsbus.AnswerEvent] = []
    people: list[int] = []
    bus, _ = _unit_bus()
    bus.on_answer = answers.append
    bus._on_person = lambda e: people.append(e.stream_seq)
    bus.backlog = b = Backlog(path, {"home": [ASKED]})
    assert b.starts() == {"home": 49}
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    await bus._on_person_deliver("home", "bus.ans.home.dembaca", _hu(bus, 60, 1, 1), _answer_body("c2lnbmVk"))
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 61, 2, 0), _reaction_body(ASKED))
    await bus._backlog_tick()
    assert [(a.stream_seq, a.answer.choice, a.answer.proof) for a in answers] == [(60, "go", b"signed")]
    assert people == [61]


NS = int(time.time() - 600) * 10**9 + 123_456_789  # sub-millisecond: whole ms would hide the first case


def _ack_ns(bus: NatsBus, sseq: int, cseq: int, pending: int = 0) -> str:
    return f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{NS + sseq * 10**9}.{pending}"


async def _deliver(bus: NatsBus, seqs: tuple[int, int, int], body: bytes) -> None:
    """dembaca's event at (stream sequence, consumer sequence, pending)."""
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", _ack_ns(bus, *seqs), body)


async def test_the_newest_handled_event_read_back_is_no_new_stream(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    """RT-6.65 step 1: process 1 hands on 40 (stored at a time with sub-millisecond digits) and ends. Process 2 reads
    from before the older open ask 12, and 40 comes again: stored no later than the newest handled event (`stamp`,
    whole milliseconds on both sides), so the stream is the same and the position stays."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _deliver(bus, (40, 1, 0), _reaction_body(SEQ + 400, "eyes"))
        await asyncio.sleep(0.05)
        assert backlog.load_marks(path).seq == {"home": 40}
    finally:
        await w.inbox.close()
    _w2, bus2, b2 = _wired(monkeypatch, path, {"home": [12]}, ask=False)
    assert b2.starts() == {"home": 11}
    await _deliver(bus2, (40, 1, 1), _reaction_body(SEQ + 400, "eyes"))
    assert b2.prior.seq == {"home": 40}, "the position fell away"


async def test_what_the_previous_process_did_does_not_come_at_a_reconnect(monkeypatch: pytest.MonkeyPatch,
                                                                          tmp_path: Path) -> None:
    """RT-6.65 step 7: the previous process handed 61 over past the held 60 and crashed. The next one skips 61 at the
    backlog, and its cursor passes it with the verdict: a reconnect that starts after the cursor brings it no more."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 59}, "at": time.time(), "clean": False, "today": {"home": 60},
                                "done": {"home": [61]}, "stamp": {"home": (NS + 61 * 10**9) / 1e9 + 1}}))
    w, bus, b = _wired(monkeypatch, path, ask=False)
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    try:
        await w.inbox.ensure_connected()
        await _deliver(bus, (60, 1, 1), _post_body("p" * 26))
        await _deliver(bus, (61, 2, 0), _post_body("r" * 26))
        await bus._backlog_tick()
        await asyncio.sleep(0.05)
        first = await w.inbox.take(timeout_sec=1)
        assert [e.post.id for e in first] == ["p" * 26]
        await w.inbox.ack(first)
        assert bus._last_seq["hu.home"] == 61
        await _deliver(bus, (61, 1, 0), _post_body("r" * 26))  # the reconnect starts after the cursor
        await asyncio.sleep(0.05)
        assert await w.inbox.take(timeout_sec=0.5) == [], "61 was handed over by the previous process"
    finally:
        await w.inbox.close()


def _crashed(path: Path, done: list[int]) -> Backlog:
    """The next process after a fresh crash of one that handled 59 and, past the 60 still waiting, `done`."""
    path.write_text(json.dumps({"seq": {"home": 59}, "at": time.time() - 5, "clean": False, "today": {"home": 60},
                                "done": {"home": done}}))
    return Backlog(path, {"home": [ASKED]})


def test_a_thumb_waiting_and_the_same_thumb_again_handed_over_comes_after_a_crash(tmp_path: Path) -> None:
    """RT-6.65 steps 4 and 7: dembaca's 👍 at 60 waited in the queue when the same 👍 came again at 61 (a resend) and
    was dropped as a repeat (`done`); the process crashed. The next process still hands on the yes at 60."""
    b = _crashed(tmp_path / "m.json", [61])
    b.add("home", Item(60, "dembaca", REACTION, ASKED, "+1", at=1.0), pending=1)
    b.add("home", Item(61, "dembaca", REACTION, ASKED, "+1", at=1.0), pending=0)
    keep, _dropped = _judge(b)
    assert _seqs(keep) == [60]


@pytest.mark.parametrize("events", [
    [(60, REACTION, "+1"), (61, REACTION, "-1")],             # the 👍 waited at the foreign gate, 👎 handed over
    [(60, REACTION, "+1"), (61, backlog.UNREACTION, "+1")],   # the 👍 waited in the queue, taken back
    [(60, REACTION, "+1"), (61, REACTION, "-1"), (62, REACTION, "+1")],  # yes, no, yes: both handed over
])
def test_a_no_the_previous_process_handed_over_keeps_a_waiting_yes_from_coming_back(
        tmp_path: Path, events: list[tuple[int, str, str]]) -> None:
    """RT-6.65 steps 4 and 7: dembaca's 👍 at 60 still waited (at the foreign gate's busy store, or in the queue)
    when the 👎 or its withdrawal at 61 (and a 👍 at 62) was handed over, and the process crashed. The next process
    skips those but counts them for the last word: the 👍 at 60 does not come back, and the cursor passes them all."""
    b = _crashed(tmp_path / "m.json", [s for s, _k, _e in events if s > 60])
    for n, (seq, kind, emoji) in enumerate(events):
        b.add("home", Item(seq, "dembaca", kind, ASKED, emoji, at=1.0), pending=len(events) - 1 - n)
    keep, dropped = _judge(b)
    assert keep == [] and _seqs(dropped) == [s for s, _k, _e in events]


async def test_a_signed_go_waiting_comes_back_when_its_thumb_was_handed_over(tmp_path: Path) -> None:
    """RT-6.65: the signed console go at 60 still waited when the 👍 at 61 was handed over, and the process crashed.
    The next process hands on the go with its proof; the 👍 not again."""
    answers: list[natsbus.AnswerEvent] = []
    people: list[int] = []
    bus, _ = _unit_bus()
    bus.on_answer = answers.append
    bus._on_person = lambda e: people.append(e.stream_seq)
    bus.backlog = b = _crashed(tmp_path / "m.json", [61])
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    await bus._on_person_deliver("home", "bus.ans.home.dembaca", _hu(bus, 60, 1, 1), _answer_body("c2lnbmVk"))
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 61, 2, 0), _reaction_body(ASKED))
    await bus._backlog_tick()
    assert [(a.stream_seq, a.answer.proof) for a in answers] == [(60, b"signed")] and people == []
    assert bus._last_seq["hu.home"] == 61


async def test_a_thumb_waiting_in_the_queue_and_taken_back_does_not_come_after_the_end(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 7: process 1 queues dembaca's 👍 at 60 on the open ask, nobody takes it, and the withdrawal at 61
    takes it out of the queue (RT-6.11 step 3): the position passes both. Where the 👍 waited at the foreign gate
    instead, 60 is still open behind 61 (done). Process 2 reads both back: the withdrawal counts, nothing goes on."""
    path = tmp_path / "m.json"
    un = json.dumps({"v": 1, "name": "dembaca", "kind": "unreaction", "mm": "q" * 26, "emoji": "+1",
                     "ref": SEQ}).encode()

    async def both(bus: NatsBus, cseq: int) -> None:
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 60, cseq, 1), _reaction_body(SEQ))
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 61, cseq + 1), un)

    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 59, 1), _reaction_body(SEQ + 400, "eyes"))
        await asyncio.sleep(0.05)
        await w.inbox.ack(await w.inbox.take(timeout_sec=1, max_events=1))
        await both(bus, 2)
        await asyncio.sleep(0.05)
        marks = backlog.load_marks(path)
        assert marks.seq == {"home": 61} and marks.done == {}
    finally:
        await w.inbox.close()
    path.write_text(json.dumps(json.loads(path.read_text()) | {"seq": {"home": 59}, "done": {"home": [61]}}))
    w2, bus2, b2 = _wired(monkeypatch, path, {"home": [SEQ]}, ask=False)
    bus2.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus2._presence_read = True
    b2.cuts_id = "a" * 32
    b2.cut = (b2.cuts_id, frozenset())
    try:
        await w2.inbox.ensure_connected()
        await both(bus2, 1)
        await bus2._backlog_tick()
        await asyncio.sleep(0.05)
        assert await w2.inbox.take(timeout_sec=0.5) == []
    finally:
        await w2.inbox.close()


@pytest.mark.parametrize(("back", "fresh"), [
    (0.0, True),      # the next process starts at once
    (30.0, True),     # the clock was set back a little
    (61.0, False),    # set back by more than a minute: no fresh crash
])
def test_a_crash_read_back_at_once_or_with_a_clock_set_back_a_little_is_fresh(tmp_path: Path, back: float,
                                                                             fresh: bool) -> None:
    """RT-6.65 step 1: the marks file keeps the last sign of life in whole ms rounded down, never ahead of it, and a
    crash whose sign of life lies up to a minute ahead of the next start (a clock set back) is fresh still."""
    at = 1_700_000_000.0006  # 0.6 ms past a whole ms: rounded to the nearest it would lie ahead
    path = tmp_path / "m.json"
    backlog.save_marks(path, backlog.Marks({"home": 59}, at, False))
    found = backlog.load_marks(path)
    assert found.at <= at
    assert found.fresh_crash(at - back) is fresh


# --- a hand-over cancelled (RT-6.65 step 4) ------------------------------------------------------------

def _hu_of(bus: NatsBus, ch: str, sseq: int, cseq: int, pending: int = 0) -> str:
    return f"$JS.ACK.BUS.{bus.name}_hu_{ch}.1.{sseq}.{cseq}.{int((time.time() - 600) * 1e9)}.{pending}"


@pytest.mark.parametrize("where", ["first of two channels", "middle of a channel"])
async def test_a_cancelled_hand_over_loses_nothing_and_hands_nothing_twice(tmp_path: Path, where: str) -> None:
    """RT-6.65 step 4: the verdict on home and town goes on while the port judges the posts from while no process
    ran (`on_people_off`). The hand-over is cancelled there (a `stop`): in home before anything of it went on, or,
    home's backlog not whole and lapsed at SETTLE_SEC, after home's first post went on and the one that came
    meanwhile waits for its judgement. The next tick goes on where it stood: every post goes on exactly once, in
    stream order, each marked as written while no process ran (`stale` at the port), and no channel is closed
    before its verdict went on."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 40, "town": 70}, "at": time.time() - 5 * 3600, "clean": True}))
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=("town",)), FakeLogin(), "alice",
                  lambda e: None)
    got: list[tuple[str, int, str]] = []
    bus._on_person = lambda e: got.append((e.where, e.stream_seq, e.off))
    bus.backlog = b = Backlog(path, {})
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    middle = where == "middle of a channel"
    b.logged_in(time.time() - (backlog.SETTLE_SEC + 1 if middle else 0))
    how = backlog.CUT if middle else backlog.OFF
    judging = asyncio.Event()
    calls: list[list[int]] = []

    async def deliver(ch: str, sseq: int, cseq: int, pending: int) -> None:
        await bus._on_person_deliver(ch, f"bus.hu.{ch}.dembaca", _hu_of(bus, ch, sseq, cseq, pending),
                                     _post_body(chr(ord("a") + sseq % 26) * 26))

    async def off(events: list[natsbus.PersonEvent]) -> None:
        calls.append([e.stream_seq for e in events])
        if middle and len(calls) == 1:
            await deliver("home", 42, 2, 3)  # comes while home's verdict goes on, more behind it: `more`
            return
        if len(calls) == (2 if middle else 1):
            judging.set()
            await asyncio.Event().wait()  # cancelled here

    bus.on_people_off = off
    await asyncio.wait_for(deliver("home", 41, 1, 4 if middle else 0), 1)  # a callback hands nothing on
    await asyncio.wait_for(deliver("town", 71, 1, 0), 1)
    tick = asyncio.ensure_future(bus._backlog_tick())
    await asyncio.wait_for(judging.wait(), 5)
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick
    assert b.holds("home") and b.holds("town"), "no channel closed before its verdict went on"
    await bus._backlog_tick()
    home = [("home", 41, how), ("home", 42, how)] if middle else [("home", 41, how)]
    assert got == [*home, ("town", 71, backlog.OFF)], got
    assert b.settled.is_set()


async def test_a_held_delivery_hands_nothing_on_in_the_subscriptions_callback(tmp_path: Path) -> None:
    """RT-6.65 step 4: nats-py cancels a subscription's callback at the connection's close (a reconnect). A
    delivery the backlog holds therefore only wakes `_backlog_wait`: the callback returns at once, even where the
    verdict is due and the port's judgement would wait, and the wait task hands the post on, marked."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 40}, "at": time.time() - 5 * 3600, "clean": True}))
    bus, _ = _unit_bus()
    got: list[tuple[int, str]] = []
    bus._on_person = lambda e: got.append((e.stream_seq, e.off))
    bus.backlog = b = Backlog(path, {})
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    hold = asyncio.Event()

    async def off(events: list[natsbus.PersonEvent]) -> None:
        await hold.wait()

    bus.on_people_off = off
    assert bus._backlog_cuts()  # the hello's cuts start the wait task
    b.cut = (b.cuts_id, frozenset())
    b.logged_in(time.time())
    await asyncio.wait_for(bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 41, 1, 0),
                                                  _post_body("a" * 26)), 1)
    assert got == []
    hold.set()
    assert bus._backlog_task is not None
    await asyncio.wait_for(bus._backlog_task, 5)
    assert got == [(41, backlog.OFF)]


async def test_a_tick_that_fails_ends_no_hand_over_and_is_logged_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                      caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.65 step 4: `_backlog_wait` is the only task that hands the people's backlog on. A tick that raises
    unexpectedly does not end it: the next tick hands the post on exactly once, and two failures of the same type
    in a row are logged once, by the error's type, never its text."""
    path = tmp_path / "m.json"
    path.write_text(json.dumps({"seq": {"home": 40}, "at": time.time() - 5 * 3600, "clean": True}))
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.01)
    bus, _ = _unit_bus()
    got: list[tuple[int, str]] = []
    bus._on_person = lambda e: got.append((e.stream_seq, e.off))
    bus.backlog = b = Backlog(path, {})
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    tick, fails = bus._backlog_tick, [0]

    async def flaky() -> None:
        if fails[0] < 2:
            fails[0] += 1
            raise RuntimeError("a post's text")
        await tick()

    bus._backlog_tick = flaky  # type: ignore[method-assign]
    caplog.set_level("WARNING", logger=natsbus.__name__)
    assert bus._backlog_cuts()
    b.cut = (b.cuts_id, frozenset())
    b.logged_in(time.time())
    await asyncio.wait_for(bus._on_person_deliver("home", "bus.hu.home.dembaca", _hu(bus, 41, 1, 0),
                                                  _post_body("a" * 26)), 1)
    assert bus._backlog_task is not None
    await asyncio.wait_for(bus._backlog_task, 5)
    assert fails[0] == 2
    assert got == [(41, backlog.OFF)]
    warned = [r.getMessage() for r in caplog.records if r.name == natsbus.__name__ and "tick failed" in r.getMessage()]
    assert len(warned) == 1 and "RuntimeError" in warned[0] and "a post's text" not in warned[0], warned
