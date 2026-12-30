"""RT-6.65 step 4, RT-6.11: a person's event on an open ask whose hand-over always fails is tried for 30 s, live and in
the backlog alike. Then the ask lapses: no answer to it counts, an earlier or a later one, the event is skipped, what
came later passes, and the agent is told once by an event of the server's own. The mark stands in the asks file as long
as the ask; while the file does not take it, it holds in the process and the durable position stays before the event."""
# ruff: noqa: F811 — the fixtures imported from other tests are taken by name

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import older_host_seen
from test_backlog_stuck import MESSAGE, SECRET
from test_backlog_tried_again import ALWAYS, SKIPPED, THEN, _breaks, _heard, _post, _tick, at, fails
from test_console_answer import ASK_ID, SEQ, World
from test_live_tried_again import Live, live, signed  # noqa: F401
from test_nats_port import ME
from test_natsbus import until
from test_signed_approval_answer import OWNER
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body, _comes, _console, _go

from choirbus import asklapse, asks, backlog, channel, debug, hookapi, lease, natsbus, remind, server, session_file, slim, stall
from choirbus.natsbus import NatsBus

OTHER, OTHER_ID = SEQ + 7, f"n1:home:{SEQ + 7}"  # a second ask
KIND = "ask_lapsed"
TRIED = 0.15  # stands for the 30 s


@pytest.fixture(autouse=True)
def short(monkeypatch: pytest.MonkeyPatch) -> None:
    assert natsbus.ASK_LAPSES_SEC == 30.0 and natsbus.BACKLOG_STUCK_AFTER == 5
    monkeypatch.setattr(natsbus, "ASK_LAPSES_SEC", TRIED)
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.01)


def _told_by(monkeypatch: pytest.MonkeyPatch, w: World, bus: NatsBus) -> None:
    """The wiring of nats_port and server.wire_nats."""
    monkeypatch.setattr(asklapse, "inbox", lambda: w.inbox)
    monkeypatch.setattr(asklapse, "waiting", lambda: w.inbox.waits(KIND))
    bus.lapse_ask = w.port._lapse_ask
    w.port.on_ask_lapsed = lambda: asklapse.tell(ME)
    w.fake.backlog_skipped = bus.backlog_skipped
    lease.use_nats("home", w.port)


class Session:
    """A session whose agent heard dembaca's yes on its open ask, `live` or back with a `backlog`."""

    def __init__(self, w: World, bus: NatsBus, path: Path, lane: Any = None) -> None:
        self.w, self.bus, self.path, self.lane = w, bus, path, lane
        self._cseq = 0
        self.first = 60 if lane is not None else 62

    async def comes(self, seq: int, body: bytes, kind: str = "hu") -> None:
        if self.lane is not None:
            self.lane.comes(seq, body, kind=kind)
            return
        self._cseq += 1
        if kind == "ans":
            await _console(self.w, self.bus, seq, self._cseq, body, minutes=9, pending=1)
        else:
            await _comes(self.w, self.bus, seq, self._cseq, body, 9, int(seq < self.first + 1))

    async def passed(self, seq: int) -> None:
        if self.lane is None:
            end = time.monotonic() + 5
            while not await _tick(self.bus):
                assert time.monotonic() < end, "the backlog still waits"
                await asyncio.sleep(0.01)
        await until(lambda: self.bus._last_seq.get("hu.home", 0) >= seq, what=f"the cursor at {seq}")

    async def told(self) -> list[dict[str, Any]]:
        out = []
        while got := await self.w.items(timeout=0.1):
            await self.w.inbox.ack([e for e, _i in got])
            out += [i for _e, i in got]
        return out


@pytest.fixture(params=["live", "backlog"])
async def heard(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Session]:
    if request.param == "live":
        w, bus, _b = _wired(monkeypatch, tmp_path / "m.json")
        await w.inbox.ensure_connected()
        one = Live(w, bus, tmp_path / "m.json")
        _told_by(monkeypatch, w, bus)
        one.lane.comes(59, _reaction_body(SEQ))
        await one.passed(59)
        assert [i["answer"] for i in await one.told()] == ["yes"]
        yield Session(w, bus, tmp_path / "m.json", one.lane)
        await one.ends()
        return
    w, bus = await _heard(monkeypatch, tmp_path / "m.json", ["+1"])
    _told_by(monkeypatch, w, bus)
    yield Session(w, bus, tmp_path / "m.json")
    lease.use_nats("", None)
    await w.inbox.close()


def _another_process() -> None:
    """What this process knows of a lapse is gone; the file stays."""
    asks._lapsing.clear()
    asks._lapse_told.clear()


def _nothing_counts(ask: str = ASK_ID) -> None:
    """Every place that says an ask is answered, waits for a person or may be approved."""
    assert asks.is_open(ME, ask) and asks.lapsed(ME, ask) and asks.expired(ME, ask)
    assert ask not in asks._read_answered(ME) and ask not in asks.chosen_answers(ME)
    assert not [who for pid, who in asks.last_words(ME, asks.COUNTED) if pid == ask]
    assert ask not in [a[0] for a in asks.waiting(ME)] and asks.held_asks(ME)[ask] is False
    assert not asks.open_on(ME, ask, time.time()) and asks.answered(ME, ask, chosen="yes") is None


def _kinds(items: list[dict[str, Any]]) -> list[str]:
    return [i["kind"] for i in items]


# --- the lapse ------------------------------------------------------------------------------------

@pytest.mark.parametrize("entry", [*THEN, "console"])
async def test_an_event_on_the_ask_that_always_fails_lapses_it_and_later_ones_pass(heard: Session, entry: str,
                                                                                   caplog: pytest.LogCaptureFixture) -> None:
    """The yes the agent heard counts no more, and it is told so once, as no withdrawal of anyone's."""
    s, n = heard, heard.first
    assert asks.chosen_answers(ME) or asks._read_answered(ME)
    started = time.monotonic()
    _breaks(s.bus, n)
    await s.comes(n, _go(s.w) if entry == "console" else THEN[entry], "ans" if entry == "console" else "hu")
    await s.comes(n + 1, _post(mm="s"))
    await s.passed(n + 1)
    assert TRIED <= time.monotonic() - started < 5
    _nothing_counts()
    items = await s.told()
    assert sorted(_kinds(items)) == [KIND, "mention"]
    (gone,) = [i for i in items if i["kind"] == KIND]
    assert gone["ask"] == ASK_ID and gone["lapsed_hint"] == asks.LAPSED_HINT and not gone["from_trusted_human"]
    assert "withdrawn" not in gone and "withdrawn_hint" not in gone and "intent" not in gone
    assert backlog.load_marks(s.path).seq == {"home": n + 1}
    notes = lease.backlog_notes()
    assert len(notes) == 2 and f"your ask {ASK_ID} lapsed" in notes[0] and SKIPPED in notes[1], notes
    assert MESSAGE not in caplog.text + str(notes) and SECRET not in caplog.text + str(notes)
    asklapse.tell(ME)
    assert await s.told() == [], "told once"
    assert asks.resolve(ME, ASK_ID)
    assert [SKIPPED in line for line in lease.backlog_notes()] == [True]


async def test_two_events_on_one_ask_that_always_fail_do_not_add_up(heard: Session) -> None:
    s, n, tries = heard, heard.first, dict[int, int]()
    person = s.bus._on_person
    assert person is not None

    def broken(ev: Any) -> Any:
        if ev.stream_seq in (n, n + 1):
            tries[ev.stream_seq] = tries.get(ev.stream_seq, 0) + 1
            raise KeyError(MESSAGE)
        return person(ev)
    s.bus._on_person = broken
    await s.comes(n, _reaction_body(SEQ, "-1"))
    await s.comes(n + 1, _post(SEQ, mm="t"))
    await s.comes(n + 2, _post(mm="s"))
    await s.passed(n + 2)
    assert tries[n] > 5 and tries[n + 1] == 5
    assert sorted(_kinds(await s.told())) == [KIND, "mention"]


async def test_an_event_on_no_ask_lapses_none(heard: Session) -> None:
    s, n = heard, heard.first
    s.bus._on_person = fails(s.bus._on_person, 5, at(n))
    await s.comes(n, _post(SEQ + 400, mm="t"))
    await s.comes(n + 1, _post(mm="s"))
    await s.passed(n + 1)
    assert _kinds(await s.told()) == ["mention"] and not asks.lapsed(ME, ASK_ID)
    assert ASK_ID in asks._read_answered(ME)


async def test_an_ask_closed_while_its_event_is_tried_does_not_lapse(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    _told_by(monkeypatch, live.w, live.bus)
    monkeypatch.setattr(natsbus, "ASK_LAPSES_SEC", 60.0)
    _breaks(live.bus, 60)
    live.lane.comes(60, _reaction_body(SEQ, "-1"))
    await until(lambda: "hu.home" in live.bus._live_tries and live.bus._live_tries["hu.home"].times > 7)
    assert asks.resolve(ME, ASK_ID)
    await live.passed(60)
    assert not asks.lapsed(ME, ASK_ID) and await live.told() == []


@pytest.mark.parametrize("on", ["thread", "one ask"])
async def test_a_reply_lapses_every_ask_of_its_thread_and_a_reaction_its_own(heard: Session, on: str) -> None:
    s, n = heard, heard.first
    asks.add(ME, OTHER_ID, "dembaca", ASK_ID, title="Second?", at=time.time() - 60)
    _breaks(s.bus, n)
    await s.comes(n, _post(SEQ, mm="t") if on == "thread" else _reaction_body(OTHER, "-1"))
    await s.comes(n + 1, _post(mm="s"))
    await s.passed(n + 1)
    items = await s.told()
    gone = {ASK_ID, OTHER_ID} if on == "thread" else {OTHER_ID}
    assert {i["ask"] for i in items if i["kind"] == KIND} == gone == asks.lapsed_asks(ME)
    assert asks.expired(ME, ASK_ID, thread=True) is (on == "thread")
    asks.add(ME, "n1:home:900", "dembaca", ASK_ID, title="Asked again", at=time.time() + 1)
    assert not asks.lapsed(ME, "n1:home:900"), "a new ask in the thread does not lapse"


async def test_a_second_event_in_the_thread_lapses_the_ask_that_was_asked_anew(live: Live,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    """The first lapse of a thread says nothing about an ask posted there after it; one event more does."""
    _told_by(monkeypatch, live.w, live.bus)
    _breaks(live.bus, 60)
    _breaks(live.bus, 61)
    live.lane.comes(60, _post(SEQ, mm="t"))
    await live.passed(60)
    asks.resolve(ME, ASK_ID)
    asks.add(ME, OTHER_ID, "dembaca", ASK_ID, title="Again?", at=time.time() + 0.001)
    asks._lapsing.update({k: v - 60 for k, v in asks._lapsing.items()})  # asked a minute after the lapse
    assert not asks.lapsed(ME, OTHER_ID)
    live.lane.comes(61, _post(SEQ, mm="u"))
    await live.passed(61)
    assert asks.lapsed(ME, OTHER_ID) and [i["ask"] for i in await live.told()][-1] == OTHER_ID


# --- no answer counts -----------------------------------------------------------------------------

async def test_a_later_signed_go_reaches_the_agent_expired_and_approves_nothing(signed: tuple[Live, bytes],
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    s, body = signed
    _told_by(monkeypatch, s.w, s.bus)
    person = s.bus._on_person
    _breaks(s.bus, 60)
    s.lane.comes(60, _reaction_body(SEQ, "-1"), who=OWNER)
    await s.passed(60)
    assert _kinds(await s.told()) == [KIND]
    s.bus._on_person = person
    s.lane.comes(61, body, who=OWNER, kind="ans")
    await s.passed(61)
    ((e, item),) = await s.w.items()
    assert item["signed"] is True and item["expired"] is True and not server._ask_answer(e, item)
    await s.w.inbox.ack([e])
    _nothing_counts()


@pytest.mark.parametrize("then", ["white_check_mark", "-1", "reply", "back"])
async def test_a_later_answer_reaches_the_agent_expired(heard: Session, then: str) -> None:
    s, n = heard, heard.first
    s.bus._on_person = fails(s.bus._on_person, ALWAYS, at(n))
    await s.comes(n, _reaction_body(SEQ, "eyes"))
    await s.comes(n + 1, _post(mm="s"))
    await s.passed(n + 1)
    await s.told()
    s.w._seq = n + 1
    if then == "reply":
        await s.bus._on_person(_event(n + 2, {"kind": "post", "text": f"@{ME} yes", "mm": "r" * 26, "root": SEQ}))
    elif then == "back":
        await s.bus._on_person(_event(n + 2, json.loads(_back_body(SEQ))))
    else:
        await s.w.chat(then)
    ((e, item),) = await s.w.items()
    assert item["expired"] is True and not server._ask_answer(e, item)
    if then == "back":
        assert item["withdrawn_hint"] == server.WITHDRAWN_OTHER_HINT, "the ask is not open again"
    await s.w.inbox.ack([e])
    _nothing_counts()


def _event(seq: int, body: dict[str, Any]) -> natsbus.PersonEvent:
    message = natsbus.decode_person(json.dumps({"v": 1, "name": "dembaca"} | body).encode())
    return natsbus.PersonEvent("home", "dembaca", seq, time.time(), message)


async def test_a_yes_that_waits_in_the_queue_as_the_ask_lapses_is_expired(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    _told_by(monkeypatch, live.w, live.bus)
    live.lane.comes(59, _reaction_body(SEQ))
    await live.passed(59)
    _breaks(live.bus, 60)
    live.lane.comes(60, _reaction_body(SEQ, "-1"))
    await live.passed(60)
    yes, gone = sorted(await live.told(), key=lambda i: i["kind"] == KIND)
    assert yes["answer"] == "yes" and yes["expired"] is True and gone["kind"] == KIND
    _nothing_counts()


async def test_no_reminder_goes_out_for_a_lapsed_ask(heard: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nor after a withdrawal, which starts the reminders of an open ask again."""
    assert asks.lapse(ME, ASK_ID, time.time())
    remind.resume(ME, ASK_ID)
    monkeypatch.setattr(asks, "APPROVAL_SEC", 10 * 86400)

    async def post(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("a reminder")
    client: Any = SimpleNamespace(post=post)
    assert await remind._tick(client, ME, time.time() + 5 * 86400) is None


async def test_a_question_that_lapsed_goes_to_no_person(live: Live) -> None:
    asks.add(ME, OTHER_ID, "kim-crown", OTHER_ID, title="Which?", question="dembaca", kind="question")
    assert [q[0] for q in asks.questions_open(ME)] == [OTHER_ID]
    assert asks.lapse(ME, OTHER_ID, time.time()) and asks.questions_open(ME) == []


async def test_the_records_name_no_lapsed_ask_as_answerable(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """The console shows no ask to answer; another session's look at the open asks takes no chat reaction for one."""
    out: dict[str, bytes] = {}

    async def publish(subject: str, body: bytes, *_a: Any, **_kw: Any) -> None:
        out[subject.split(".")[1]] = body
    monkeypatch.setattr(live.bus, "_publish", publish)
    live.bus.ask_source = server._open_asks
    assert await live.bus.publish_asks()
    assert [a["mm"] for a in json.loads(out["ask"])["asks"]] == [ASK_ID]
    assert asks.lapse(ME, ASK_ID, time.time()) and await live.bus.publish_asks()
    assert json.loads(out["ask"])["asks"] == []
    (state,) = json.loads(out["askstate"])["asks"]
    assert (state["mm"], state["answered"], state["plain_no"]) == (ASK_ID, False, False)


def test_the_card_of_a_lapsed_ask_shows_its_answer_expired(live: Live) -> None:
    at_ms = int(time.time() * 1000)
    post = SimpleNamespace(id=ASK_ID, user_id=ME, edit_at=0, create_at=at_ms, props={})
    said: Any = SimpleNamespace(emoji_name="+1", user_id="u", create_at=at_ms + 5)
    facts: dict[str, Any] = {"answer": "yes"}
    slim._card_caveats(post, said, frozenset(), facts)  # type: ignore[arg-type]
    assert facts == {"answer": "yes"}
    assert asks.lapse(ME, ASK_ID, time.time())
    slim._card_caveats(post, said, frozenset(), facts)  # type: ignore[arg-type]
    assert facts == {"answer": "yes", "expired": True}


# --- the mark -------------------------------------------------------------------------------------

async def test_the_mark_outlives_a_restart_and_every_rewrite_of_the_file(heard: Session) -> None:
    assert asks.lapse(ME, ASK_ID, time.time())
    _another_process()
    who = lease.PERSON + "dembaca"
    asks.answered(ME, ASK_ID, chosen="go")
    asks.handed(ME, asks.seen_key(ASK_ID, who, "+1"), ASK_ID, who, asks.Word("yes", 5))
    asks.add(ME, OTHER_ID, "dembaca", OTHER_ID)
    asks.enqueue(ME, "dembaca", {"need": "more"})
    asks.question_settled(ME, OTHER_ID)
    server.takenback.reopened(ME, ASK_ID, stands=asks.Word("yes", 5))
    server.takenback.counted(ME, (ASK_ID, who), asks.Word("yes", 9), True)
    _nothing_counts()
    assert not asks.lapsed(ME, OTHER_ID)
    assert asks.resolve(ME, ASK_ID) and asks.LAPSED not in asks._path(ME).read_text(), "kept as long as the ask"


async def test_a_host_that_knows_no_lapse_keeps_the_mark(live: Live) -> None:
    """It keeps the SEEN keys of an open ask, and a write of another process that read the file before is made good."""
    before = asks._path(ME).read_text()
    assert asks.lapse(ME, ASK_ID, time.time())
    assert [v for v in asks._lines(ME, "SEEN") if asks._of_open_ask(v, [ASK_ID])] == [f"{ASK_ID}:{asks.LAPSED}"]
    says = f"ANSWERED={ASK_ID}\nCHOSEN={ASK_ID} yes\n{asks.COUNTED}={ASK_ID} dembaca 1 0 0 1 yes\n"
    asks._path(ME).write_text(before + says)
    _nothing_counts()
    older_host_seen(ME, asks.seen_key(ASK_ID, "u", "eyes"))
    asks.handed(ME, "", ASK_ID, "u", None)  # this host's next write of the file
    _another_process()
    _nothing_counts()
    assert not [v for name in ("ANSWERED", "CHOSEN", asks.COUNTED) for v in asks._lines(ME, name) if ASK_ID in v]


async def test_an_agent_not_told_before_the_process_ended_is_told_by_the_next(heard: Session) -> None:
    assert asks.lapse(ME, ASK_ID, time.time())
    _another_process()
    await asklapse.tick(None, ME)  # type: ignore[arg-type]
    await asklapse.tick(None, ME)  # type: ignore[arg-type]
    assert _kinds(await heard.told()) == [KIND]
    _another_process()
    await asklapse.tick(None, ME)  # type: ignore[arg-type]
    assert await heard.told() == []


async def test_a_heartbeat_with_nothing_to_tell_asks_for_no_inbox(heard: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """server.py builds the client and the inbox where there is none yet."""
    asked: list[int] = []
    monkeypatch.setattr(asklapse, "inbox", lambda: asked.append(1))
    await asklapse.tick(None, ME)  # type: ignore[arg-type]
    assert asked == []
    assert asks.lapse(ME, ASK_ID, time.time())
    await asklapse.tick(None, ME)  # type: ignore[arg-type]
    assert asked == [1]


@pytest.mark.parametrize("ends", ["writable again", "a new process"])
async def test_an_asks_file_that_takes_no_mark_holds_the_durable_position(heard: Session, monkeypatch: pytest.MonkeyPatch,
                                                                          ends: str) -> None:
    s, n, write = heard, heard.first, session_file.write_private

    def refused(path: Path, text: str) -> None:
        if path == asks._path(ME):
            raise PermissionError("read-only")
        write(path, text)
    _breaks(s.bus, n)
    await s.comes(n, _reaction_body(SEQ, "-1"))
    await s.comes(n + 1, _post(mm="s"))
    with monkeypatch.context() as m:
        m.setattr(session_file, "write_private", refused)
        await s.passed(n + 1)
        s.bus._lapses_again()
        _nothing_counts()
        got = [e for e, _i in await s.w.items()]
        while len(got) < 2 and (more := await s.w.items()):  # the two may come one after the other
            got += [e for e, _i in more]
        assert sorted(e.kind for e in got) == [KIND, "mention"]
        await s.w.inbox.ack(got)
        assert asks.LAPSED not in asks._path(ME).read_text()
        assert backlog.load_marks(s.path).seq.get("home", 0) < n
    if ends == "a new process":
        _another_process()
        assert asks.open_on(ME, ASK_ID, time.time()), "the next process reads the event again, on an open ask"
        return
    s.bus._lapses_again()
    assert f"SEEN={ASK_ID}:{asks.LAPSED}" in asks._path(ME).read_text()
    assert backlog.load_marks(s.path).seq == {"home": n + 1}
    asklapse.tell(ME)
    assert await s.told() == [], "told once"


async def test_the_waiting_mark_is_written_by_the_ask_records_loop(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    left = [2]
    monkeypatch.setattr(live.bus, "lapse_ask", lambda ch, i, at: bool(left.append(left.pop() - 1)) or left[0] < 0)
    assert live.bus._tried_enough("home", backlog.Item(60, "dembaca", backlog.REACTION, SEQ, "-1"), 5, 0.0)
    assert len(live.bus._lapses) == 1
    live.bus._heartbeat_sec = 0.01
    task = asyncio.ensure_future(live.bus._announce_asks())
    try:
        await until(lambda: live.bus._lapses == [], what="the mark written")
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_the_ask_records_loop_goes_on_after_an_unexpected_error(live: Live, monkeypatch: pytest.MonkeyPatch,
                                                                     caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.65 step 4 (#1874): a round that fails is logged by its type and the next one goes on; a cancellation still
    ends the loop."""
    rounds, lapses_again = [0], live.bus._lapses_again

    def breaks_once() -> None:
        rounds[0] += 1
        if rounds[0] == 1:
            raise RuntimeError("a post's text")
        lapses_again()
    monkeypatch.setattr(live.bus, "_lapses_again", breaks_once)
    live.bus._heartbeat_sec = 0.01
    with caplog.at_level(logging.WARNING, logger="choirbus.natsbus"):
        task = asyncio.ensure_future(live.bus._announce_asks())
        try:
            await until(lambda: rounds[0] >= 3, what="the rounds after the failed one")
            assert not task.done()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    said = [r.getMessage() for r in caplog.records if "RuntimeError" in r.getMessage()]
    assert len(said) == 1 and "a post's text" not in said[0]


async def test_an_asks_file_that_cannot_be_read_lapses_what_the_event_is_on(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nobody knows whether an ask is open there: the agent is told as much, and of the ask itself nothing twice."""
    s = live
    _told_by(monkeypatch, s.w, s.bus)
    path, kept = asks._path(ME), asks._path(ME).read_bytes()
    path.write_bytes(b"\xff\xfe")
    _breaks(s.bus, 60)
    s.lane.comes(60, _reaction_body(SEQ, "-1"))
    s.lane.comes(61, _post(mm="s"))
    await s.passed(61)
    assert not asks.open_on(ME, ASK_ID, time.time()) and asks.expired(ME, ASK_ID)
    assert backlog.load_marks(s.path).seq.get("home", 0) < 60
    path.write_bytes(kept)
    _nothing_counts()
    s.bus._lapses_again()
    assert f"SEEN={ASK_ID}:{asks.LAPSED}" in path.read_text()
    items = await s.told()
    (gone,) = [i for i in items if i["kind"] == KIND]
    assert gone["post"]["message"].startswith("Your asks file cannot be read. If ")
    assert backlog.load_marks(s.path).seq == {"home": 61}
    asklapse.tell(ME)
    assert await s.told() == []


# --- what the agent hears -------------------------------------------------------------------------

async def test_the_event_wakes_as_a_withdrawal_does_and_blames_nobody(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    _told_by(monkeypatch, live.w, live.bus)
    waits = hookapi._home_waits()
    assert asks.lapse(ME, ASK_ID, time.time())
    asklapse.tell(ME)
    assert hookapi._home_waits() == waits + 1
    ((_e, item),) = await live.w.items()
    assert channel.wake_reason(item, coordinator=False, in_my_thread=False) == channel.ADDRESSED
    tag = channel.notification(item)
    assert tag["meta"]["kind"] == KIND and tag["meta"]["ask"] == ASK_ID and ASK_ID in tag["content"]
    hint = tag["meta"]["lapsed_hint"]
    assert "resolve_ask" in hint and "ask again" in hint and "undo nothing" in hint
    for word in ("took", "taken back", "withdr", "person changed"):
        assert word not in hint + tag["content"]


# --- the server's own ask for a held foreign request (RT-6.63 step 7) -----------------------------

async def test_the_agent_hears_nothing_of_a_foreign_requests_ask_that_lapsed(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    _told_by(monkeypatch, live.w, live.bus)
    asks.add(ME, OTHER_ID, "dembaca", OTHER_ID, kind="question", typed={"class": "approach", "scope": asks.FOREIGN_SCOPE})
    anew: list[str] = []
    monkeypatch.setattr(live.w.inbox._foreign, "ask_lapsed", anew.append)
    _breaks(live.bus, 60)
    live.lane.comes(60, _reaction_body(OTHER, "two"))
    live.lane.comes(61, _post(mm="s"))
    await live.passed(61)
    assert anew == [OTHER_ID] and _kinds(await live.told()) == ["mention"]
    assert not [n for n in lease.backlog_notes() if OTHER_ID in n]


async def test_the_agent_hears_nothing_of_the_servers_ask_for_clear_that_lapsed(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.68: the agent never asked it, so neither an event nor bus_info names it."""
    _told_by(monkeypatch, live.w, live.bus)
    asks.add(ME, OTHER_ID, "dembaca", OTHER_ID, kind="question", typed={"class": "approach", "scope": asks.RESET_SCOPE})
    _breaks(live.bus, 60)
    live.lane.comes(60, _reaction_body(OTHER, "two"))
    live.lane.comes(61, _post(mm="s"))
    await live.passed(61)
    assert asks.lapsed(ME, OTHER_ID) and _kinds(await live.told()) == ["mention"]
    assert not [n for n in lease.backlog_notes() if OTHER_ID in n]


async def test_the_heartbeat_tells_what_was_not_told_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    looked: list[str] = []
    monkeypatch.setattr(asklapse, "tell", looked.append)
    monkeypatch.setattr(lease, "crown_held", lambda uid: False)

    async def me(_client: Any) -> str:
        return ME

    monkeypatch.setattr(lease, "_user_id", me)
    await stall.watch(SimpleNamespace())  # type: ignore[arg-type]
    assert looked == [ME]


async def test_the_debug_line_says_that_the_ask_lapsed(live: Live) -> None:
    item = {"kind": "reaction", "ask": ASK_ID, "answer": "yes", "expired": True, "from_trusted_human": True}
    assert "more than 24 h after the ask" in debug._asks(item, ME, "", time.time())
    assert asks.lapse(ME, ASK_ID, time.time())
    assert "does not count: the ask lapsed" in debug._asks(item, ME, "", time.time())
