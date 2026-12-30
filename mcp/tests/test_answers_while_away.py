"""RT-6.65 (#1524): answers to open asks are read back after a restart, whole or not at all.

The pure evaluation (`backlog`), the hello's start, `lost` and `cuts`, the record's `cut`, the crash rule, the
24 h and the signature on a pinned host; that an answer read back for the ask of a held foreign request releases
nothing is in test_foreignslot (RT-6.63 step 7). Three cases run against a real nats-server (CB_TEST_NATS=1)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_console_answer import ASK_ID, SEQ, World, _att, _trust
from test_lost_posts import PAUSE_SEC, Start, _make_people, _spy_hellos
from test_nats_port import ME
from test_natsbus import FakeLogin, Rig, _login_service, attested, until

from choirbus import asks, backlog, foreignentry, foreigngate, foreignopenask, nats_port, natsbus, ownerkeys, server, session_file, trust
from choirbus.backlog import ANSWER, POST, REACTION, UNREACTION, Backlog, Item, Marks
from choirbus.natsbus import (AnswerEvent, ConsoleAnswer, NatsBus, NatsSettings, PersonEvent,
                              PersonMessage)

YES, NO = "+1", "-1"
ASK = 40
ASK_AT = f"n1:home:{ASK}"


def _r(seq: int, emoji: str = YES, kind: str = REACTION, anchor: str = "dembaca") -> Item:
    return Item(seq, anchor, kind, ASK, emoji)


def _on(seq: int, target: int) -> Item:
    """A yes on another ask than ASK."""
    return dataclasses.replace(_r(seq), target=target)


def _seqs(items: list[Item]) -> list[int]:
    return [i.seq for i in items]


# --- the latest state per person -------------------------------------------------------------------

def test_a_yes_taken_back_is_no_answer_and_the_latest_answer_counts_alone() -> None:
    asks_ = frozenset({ASK})
    # its withdrawal alone goes on: it may end an answer the agent heard before (RT-6.11 step 3), the inbox decides
    assert _seqs(backlog.survivors([_r(41), _r(42, kind=UNREACTION)], asks_, 0, backlog.NEVER)) == [42]
    assert _seqs(backlog.survivors([_r(41), _r(42, NO)], asks_, 0, backlog.NEVER)) == [42]
    console = Item(43, "dembaca", ANSWER, ASK, "no")
    assert _seqs(backlog.survivors([_r(41), console], asks_, 0, backlog.NEVER)) == [43]
    # each person's own state: another person's yes stands
    assert _seqs(backlog.survivors([_r(41), _r(42, anchor="bob"), _r(43, kind=UNREACTION)], asks_, 0, backlog.NEVER)) == [42, 43]
    # a remark and a reply stand beside the answer
    reply = Item(44, "dembaca", POST, ASK)
    assert _seqs(backlog.survivors([_r(41, "eyes"), _r(42), reply], asks_, 0, backlog.NEVER)) == [41, 42, 44]


def test_a_withdrawal_of_an_answer_already_handed_on_is_told() -> None:
    """The yes at 41 was handled before the crash (the mark at 41): its withdrawal at 42 goes on, the yes not."""
    got = backlog.survivors([_r(41), _r(42, kind=UNREACTION)], frozenset({ASK}), 41, backlog.NEVER)
    assert _seqs(got) == [42]


def test_more_than_two_hundred_events_are_all_held_and_evaluated(tmp_path: Path) -> None:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    for n in range(300):
        b.add("home", _r(ASK + 1 + n, anchor=f"p{n}"), pending=299 - n)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    [(ch, keep, dropped)] = b.due(1001.0, ready=True)
    assert ch == "home" and len(keep) == 300 and dropped == []
    b.finish()
    assert b.settled.is_set() and b.whole and {(i.target, i.answer) for i in keep} == {(ASK, True)}


# --- whole or lapsed -----------------------------------------------------------------------------

def _held(tmp_path: Path, cut: tuple[str, frozenset[str]] | None, cuts_id: str = "a" * 32) -> Backlog:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.logged_in(1000.0)
    b.cuts_id = cuts_id
    b.add("home", _r(ASK + 1), pending=0)
    b.cut = cut
    return b


@pytest.mark.parametrize("cut", [
    ("a" * 32, frozenset({"home"})),   # the stream no longer held the start
    None,                              # a login service before 0.133.0: no `cut`
    ("b" * 32, frozenset()),           # another login's record
])
def test_a_backlog_not_known_to_be_whole_lets_its_answers_lapse(tmp_path: Path,
                                                                cut: tuple[str, frozenset[str]] | None) -> None:
    b = _held(tmp_path, cut)
    assert b.due(1000.0 + backlog.SETTLE_SEC - 1, ready=True) == []  # held, not dropped, while it may still come
    [(_ch, keep, dropped)] = b.due(1000.0 + backlog.SETTLE_SEC, ready=True)
    assert keep == [] and _seqs(dropped) == [ASK + 1]
    b.finish()
    assert b.settled.is_set() and not b.whole and not any(i.answer for i in keep)  # its answer lapsed


def test_a_start_of_zero_is_never_whole(tmp_path: Path) -> None:
    """An ask at the stream's first message starts at 0, which the login service ignores (`startsOf`)."""
    b = Backlog(tmp_path / "m.json", {"home": [1]}, now=1000.0)
    b.logged_in(1000.0)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    b.add("home", _on(2, 1), pending=0)
    assert b.due(1001.0, ready=True) == []
    [(_ch, keep, _dropped)] = b.due(1000.0 + backlog.SETTLE_SEC, ready=True)
    assert keep == []


def test_nothing_is_evaluated_before_the_attestation_and_presences_are_read(tmp_path: Path) -> None:
    b = _held(tmp_path, ("a" * 32, frozenset()))
    assert b.due(1001.0, ready=False) == []
    assert [len(k) for _c, k, _d in b.due(1002.0, ready=True)] == [1]


def test_a_start_by_time_delivers_more_and_what_lies_before_the_start_is_no_part(tmp_path: Path) -> None:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.add("home", _on(ASK - 5, ASK - 5), pending=1)
    b.add("home", _r(ASK + 1), pending=0)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    [(_ch, keep, dropped)] = b.due(1001.0, ready=True)
    assert _seqs(keep) == [ASK + 1] and dropped == []


# --- the crash rule ------------------------------------------------------------------------------

def _marks(path: Path, seq: int, at: float, clean: bool) -> None:
    backlog.save_marks(path, Marks({"home": seq}, at, clean, {"home": seq + 1}))


def test_the_start_is_the_older_of_the_oldest_ask_and_the_handled_position(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    _marks(path, 30, 1000.0 - 60, clean=False)
    assert Backlog(path, {"home": [ASK, ASK + 9]}, now=1000.0).starts() == {"home": 30}
    _marks(path, 50, 1000.0 - 60, clean=True)
    assert Backlog(path, {"home": [ASK]}, now=1000.0).starts() == {"home": ASK - 1}
    _marks(path, 50, 1000.0 - 60, clean=True)
    assert Backlog(path, {}, now=1000.0).starts() == {"home": 50}  # a clean end, no ask: after the mark (#1524)
    _marks(path, 50, 1000.0 - 60, clean=False)
    assert Backlog(path, {}, now=1000.0).starts() == {"home": 50}  # a fresh crash: what came after it
    _marks(path, 50, 1000.0 - backlog.CRASH_SEC - 1, clean=False)
    assert Backlog(path, {}, now=1000.0).starts() == {"home": 50}  # past the consumer's hour: after the mark too


@pytest.mark.parametrize(("ago", "clean", "others"), [
    (60.0, False, True),                       # a crash within the hour: everything past the mark, as today
    (backlog.CRASH_SEC + 1, False, False),     # later: answers to open asks alone
    (60.0, True, False),                       # after a clean bye: answers to open asks alone
])
def test_the_crash_rule(tmp_path: Path, ago: float, clean: bool, others: bool) -> None:
    path = tmp_path / "m.json"
    _marks(path, 30, 1000.0 - ago, clean)
    b = Backlog(path, {"home": [ASK]}, now=1000.0)
    post = Item(ASK + 2, "dembaca", POST, 0)
    for i, item in enumerate([Item(25, "dembaca", POST, 0), _r(ASK + 1), post]):
        b.add("home", item, pending=2 - i)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    [(_ch, keep, _dropped)] = b.due(1001.0, ready=True)
    # the post on no ask goes on either way: as today after a fresh crash (whatever its kind), else as one from
    # while no process ran, of which the port keeps what is for the agent; the port judges both by age and thread
    # (step 8, #1645)
    assert _seqs(keep) == [ASK + 1, ASK + 2]
    assert b.off("home", ASK + 2) == (backlog.TODAY if others else backlog.OFF) and b.off("home", ASK + 1) == ""


def test_the_marks_follow_the_handled_events_and_a_bye_is_a_clean_end(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    b = Backlog(path, {}, now=1000.0)
    assert not backlog.load_marks(path).clean   # running: a crash unless it says bye
    b.handled("home", 77)
    assert backlog.load_marks(path).seq == {"home": 77}
    b.bye()
    assert backlog.load_marks(path).clean


# --- the 24 h and the signature --------------------------------------------------------------------

def _event(kind: str, create_at_s: float, replayed: bool) -> Any:
    return SimpleNamespace(kind=kind, replayed=replayed, post=SimpleNamespace(create_at=int(create_at_s * 1000)))


def test_an_answer_read_back_after_the_asks_24_hours_is_expired() -> None:
    now = time.time()
    asks.add("bot1", "n1:home:40", "alice", "n1:home:40", at=now - 25 * 3600)
    given = now - 24 * 3600 + 600  # within its 24 h, read back after them
    assert server._too_late("bot1", "n1:home:40", _event("reaction", given, replayed=True))
    assert not server._too_late("bot1", "n1:home:40", _event("reaction", given, replayed=False))
    assert nats_port._open_ask_seqs("bot1", now) == {}  # an ask over 24 h starts no backlog


@pytest.mark.parametrize("cls", ["effect", "host"])
def test_an_unsigned_answer_read_back_on_a_pinned_host_approves_nothing(monkeypatch: pytest.MonkeyPatch,
                                                                        cls: str) -> None:
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: trust.State(True, (), problem="pinned"))
    asks.add("bot1", "n1:home:40", "alice", "n1:home:40", typed={"class": cls})
    [kept] = backlog.survivors([_r(41)], frozenset({ASK}), 0, backlog.NEVER)
    assert kept.answer
    assert server._unsigned_approval("bot1", "n1:home:40", "reaction", {"answer": "yes"})


async def test_a_read_back_answer_from_someone_no_longer_trusted_approves_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.65: alice was trusted when she said yes to the open ask while no session ran; at the next start the
    settings no longer name her. Trust is judged when the host evaluates the read-back answer, not when it was
    given: it reaches the agent as no trusted human's, approves nothing, and the ask stays open."""
    w = World(monkeypatch)
    _trust(w, "alice")  # trusted when she answered
    w.fake.approvers.add("alice")
    w.fake.attestations[ME] = _att()  # the settings changed while the agent was away: alice is gone
    try:
        await w.inbox.ensure_connected()
        await w.port._on_person(PersonEvent("home", "alice", 501, time.time() - 600,
                                            PersonMessage("reaction", "q" * 26, "alice", emoji=YES, ref=SEQ),
                                            replayed=True))
        ((e, item),) = await w.items()
        assert item["replayed"] is True and item["from_trusted_human"] is False
        assert not server._ask_answer(e, item)
        assert ASK_ID in [a[0] for a in asks.waiting(ME)]
    finally:
        await w.inbox.close()


async def test_a_read_back_console_answer_from_someone_no_longer_trusted_approves_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The same for an answer given on the console, the way an ended agent's ask is answered (#1547)."""
    w = World(monkeypatch)
    _trust(w, "alice")  # trusted when she answered
    w.fake.approvers.add("alice")
    w.fake.attestations[ME] = _att()  # the settings changed while the agent was away: alice is gone
    try:
        await w.inbox.ensure_connected()
        await w.port._on_console_answer(AnswerEvent(
            "home", "alice", 501, time.time() - 600,
            ConsoleAnswer(SEQ, "go", w.card(ASK_ID)), replayed=True))
        ((e, item),) = await w.items()
        assert item["replayed"] is True and item["via"] == "console" and item["from_trusted_human"] is False
        assert not server._ask_answer(e, item)
        assert ASK_ID in [a[0] for a in asks.waiting(ME)]
    finally:
        await w.inbox.close()


# --- a held foreign request: an answer read back releases nothing (RT-6.63 step 7, #1707) -----------

def _held_request() -> foreignentry.Held:
    return foreignentry.Held(post="p1", root="", channel="home", kind="mention", source="person", who="erin",
                             anchor="erin", home="home", agent="bot1", at=int(time.time()), ask="n1:home:40",
                             by="an earlier process")


async def test_a_held_requests_old_ask_is_asked_anew_whatever_the_backlog_holds(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """An ask an earlier process sent is closed and asked anew by the new one, also where a whole backlog holds the
    owner's answer to it (RT-6.65, RT-6.63 step 7): only the process that sent an ask knows its slot."""
    cleared: list[str] = []
    asked: list[str] = []

    async def close_ask(client: Any, held: Any) -> None:
        pass

    async def ask(g: Any, held: Any, post: Any, setting: Any) -> str:
        asked.append(held.post)
        return ""

    monkeypatch.setattr(foreigngate.foreignask, "owner", lambda client: ("dembaca", "dembaca"))
    monkeypatch.setattr(foreignopenask, "clear_ask", lambda key, ask, **kw: cleared.append(ask) or True)
    monkeypatch.setattr(foreigngate, "close_ask", close_ask)
    monkeypatch.setattr(foreigngate.foreignsweep, "ask", ask)
    g = foreigngate.Gate(inbox=SimpleNamespace(client=SimpleNamespace(), _bot_user_id="bot1"))
    await g._ask_again(_held_request(), SimpleNamespace(), SimpleNamespace())
    assert (cleared, asked) == (["n1:home:40"], ["p1"])


# --- the record's `cut` and the hello --------------------------------------------------------------

def _record(agent: str, cut: object = None) -> bytes:
    body: dict[str, Any] = {"v": 1, "agent": agent, "channels": {"home": ""}, "iat": 1, "exp": 2**40}
    if cut is not None:
        body["cut"] = cut
    return json.dumps(body).encode()


def test_the_record_decodes_its_cut_strictly() -> None:
    good = {"for": "a" * 32, "channels": ["home"]}
    assert natsbus.decode_channel_record_full(_record("x", good), "x")[0] == {"home": ""}
    assert natsbus.decode_channel_cut(_record("x", good)) == ("a" * 32, frozenset({"home"}))
    assert natsbus.decode_channel_cut(_record("x")) is None
    for bad in ([], {"for": "short", "channels": []}, {"for": "a" * 32}, {"for": "a" * 32, "channels": ["a b"]}):
        with pytest.raises(natsbus.MessageError):
            natsbus.decode_channel_record_full(_record("x", bad), "x")


def test_the_hello_carries_cuts() -> None:
    hello = json.loads(natsbus.build_hello("t", "home", (), False, {"@hu.home": 39}, lost=True, cuts="c" * 32))
    assert hello["cuts"] == "c" * 32 and hello["since"] == {"@hu.home": 39} and hello["lost"] is True
    assert "cuts" not in json.loads(natsbus.build_hello("t", "home", (), False, {}))


async def test_every_login_gets_a_fresh_cuts_id_and_an_earlier_logins_record_matches_no_more(tmp_path: Path) -> None:
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK]})
    first = bus._backlog_cuts()
    bus._stood = True  # the first connection stood; then it was lost and logs in again
    second = bus._backlog_cuts()
    assert first != second and all(natsbus.CUTS_ID_RE.fullmatch(c) for c in (first, second))
    assert bus._backlog_since() == {"@hu.home": (ASK - 1, 0)}  # the start again, in the reconnect's hello
    b.add("home", _r(ASK + 1), pending=0)
    b.add("home", _r(ASK + 1), pending=0)  # the reconnect's repeat
    b.cut = (first, frozenset())
    assert b.due(time.time(), ready=True) == []  # the first login's record: not this login's
    b.cut = (second, frozenset())
    [(_ch, keep, _d)] = b.due(time.time(), ready=True)
    assert _seqs(keep) == [ASK + 1]
    assert bus._backlog_task is not None
    bus._backlog_task.cancel()


async def test_a_login_retried_after_the_people_consumer_was_made_anew_asks_for_the_same_start_with_a_new_cuts(
        tmp_path: Path) -> None:
    """RT-6.65 step 1 (#1524): the login service made the people consumer anew at a login that then failed, or the
    connection fell after it; every later attempt until the backlog's verdict (`finish`) asks again for the same
    people start and with a new `cuts` id; only after the verdict neither is sent."""
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK]})
    start = {"@hu.home": (ASK - 1, 0)}
    seen: list[str] = []
    try:
        seen.append(bus._backlog_cuts())  # the first login: the service makes the people consumer anew ...
        assert bus._backlog_since() == start
        b.logged_in(time.time())
        b.add("home", _r(ASK + 1), pending=3)  # ... it began to deliver, then the connection fell
        bus._stood = True
        for _attempt in range(3):  # logins that fail: no logged_in, no verdict in between
            seen.append(bus._backlog_cuts())
            assert bus._backlog_since() == start
        assert all(natsbus.CUTS_ID_RE.fullmatch(c) for c in seen) and len(set(seen)) == len(seen)
        b.logged_in(time.time())  # the last one succeeds: a login alone is no verdict
        assert b.cuts_id == seen[-1] and bus._backlog_since() == start
        b.add("home", _r(ASK + 1), pending=0)  # the consumer made anew delivers the backlog again
        b.cut = (seen[-1], frozenset())
        [(_ch, keep, _d)] = b.due(time.time(), ready=True)
        assert _seqs(keep) == [ASK + 1]
        b.finish()
        assert b.settled.is_set() and bus._backlog_since() == {} and bus._backlog_cuts() == ""
    finally:
        if bus._backlog_task is not None:
            bus._backlog_task.cancel()


# --- against a real nats-server ---------------------------------------------------------------------

async def _last_of_bus(rig: Rig) -> int:
    r = await rig.admin.request("$JS.API.STREAM.INFO.BUS", b"", timeout=5)
    return int(json.loads(r.data)["state"]["last_seq"])


async def _seq_of(rig: Rig, subject: str, body: bytes, timeout: float = 5.0) -> int:
    """Published, and its stream sequence. BUS takes no acks (`no_ack`): a flush says that the server has the
    message, not that the stream stored it, so this waits until the stream's last number has moved (#1795)."""
    before = await _last_of_bus(rig)
    await rig.admin.publish(subject, body)
    await rig.admin.flush()
    end = time.monotonic() + timeout
    while (last := await _last_of_bus(rig)) <= before:
        if time.monotonic() > end:
            raise AssertionError(f"BUS stored nothing within {timeout} s of the publish to {subject}: "
                                 f"its last number is still {before}")
        await asyncio.sleep(0.02)
    return last


class _LateStore:
    """A rig whose BUS, at number 5, stores a published message only after the first read that follows it."""

    def __init__(self) -> None:
        self.admin, self.reads_since_publish = self, -1

    async def publish(self, subject: str, body: bytes) -> None:
        self.reads_since_publish = 0

    async def flush(self) -> None:
        pass

    async def request(self, subject: str, body: bytes, timeout: float) -> Any:
        stored = self.reads_since_publish > 0
        if self.reads_since_publish >= 0:
            self.reads_since_publish += 1
        return SimpleNamespace(data=json.dumps({"state": {"last_seq": 6 if stored else 5}}).encode())


async def test_the_number_of_a_message_the_stream_stores_late_is_waited_for() -> None:
    assert await _seq_of(_LateStore(), "bus.ch.home.someone", b"{}") == 6  # type: ignore[arg-type]


async def _ask(rig: Rig) -> int:
    """An ask's place in BUS, after one message: a start of 0 would be ignored (`startsOf`)."""
    await _seq_of(rig, "bus.ch.home.someone", b"{}")
    return await _seq_of(rig, "bus.ch.home.someone", b"{}")


async def _react(rig: Rig, kind: str, ref: int, emoji: str = YES) -> int:
    body = {"v": 1, "name": "dembaca", "kind": kind, "mm": "a" * 26, "emoji": emoji, "ref": ref}
    return await _seq_of(rig, "bus.hu.home.dembaca", json.dumps(body).encode())


async def _away_bus(rig: Rig, tmp_path: Path, ask: int, people: list[PersonEvent]) -> NatsBus:
    """A new process with an open ask at `ask`: its backlog, its people consumer where the hello asks."""
    bus = NatsBus(NatsSettings(servers=(rig.url,), home="home"), rig.logins["alice"], "alice", lambda e: None,
                  heartbeat_sec=0.2, on_person=people.append)
    bus.backlog = Backlog(tmp_path / "marks.json", {"home": [ask]})
    attested(bus)
    await _login_service(rig.admin, bus.name, ["home"], {})
    await _make_people(rig, bus.name, "home", Start(ask - 1, PAUSE_SEC))
    await bus.start()
    rig.buses.append(bus)
    return bus


async def _publish_record(rig: Rig, bus: NatsBus, cut_for: str) -> None:
    cut = {"for": cut_for, "channels": []}
    await rig.admin.publish(f"presence.directory.{bus.name}.v1", _record(bus.name, cut))
    await rig.admin.flush()


async def test_the_first_hello_carries_the_backlogs_start_and_cuts_and_no_lost(
        rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No `lost` in a new process's first hello (RT-6.65 step 1): the login service would make every consumer it
    makes anew paused for 10 s, the session's own attestation too where presence is paused (#1401), and in those
    seconds the host knows no owner and judges a stranger's request as today, ungated (RT-6.63 step 4)."""
    hellos = _spy_hellos(monkeypatch)
    ask = await _ask(rig)
    bus = await _away_bus(rig, tmp_path, ask, [])
    first = hellos[0]
    assert "@hu.home" in first.get("since", {}), f"no start for @hu.home in the first HELLO, ask={ask}: {first!r}"
    assert first["since"]["@hu.home"] == ask - 1 and "lost" not in first
    assert natsbus.CUTS_ID_RE.fullmatch(first["cuts"]) and bus.backlog and first["cuts"] == bus.backlog.cuts_id


async def test_a_yes_then_withdrawn_approves_nothing(rig: Rig, tmp_path: Path) -> None:
    people: list[PersonEvent] = []
    ask = await _ask(rig)
    await _react(rig, "reaction", ask)
    last = await _react(rig, "unreaction", ask)
    bus = await _away_bus(rig, tmp_path, ask, people)
    assert bus.backlog is not None
    await _publish_record(rig, bus, bus.backlog.cuts_id)
    await until(lambda: bus.backlog is not None and bus.backlog.settled.is_set(), timeout=PAUSE_SEC + 10,
                what="the verdict")
    # only the withdrawal goes on, never the yes: it may end an answer heard before (RT-6.11 step 3), the inbox decides
    assert bus.backlog.whole and bus._last_seq.get("hu.home") == last
    assert [(p.stream_seq, p.message.kind) for p in people] == [(last, "unreaction")] and people[0].unheard[0] > 0 == people[0].unheard[1]


async def test_a_backlog_that_comes_before_the_channel_record_is_held_not_dropped(
        rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backlog, "SKEW_SEC", 0.0)  # the yes of just before the login is backlog, not new
    people: list[PersonEvent] = []
    ask = await _ask(rig)
    yes = await _react(rig, "reaction", ask)
    bus = await _away_bus(rig, tmp_path, ask, people)
    assert bus.backlog is not None
    await asyncio.sleep(PAUSE_SEC + 1.5)  # delivered by now, and held: no record yet
    assert people == [] and not bus.backlog.settled.is_set()
    await _publish_record(rig, bus, bus.backlog.cuts_id)
    await until(lambda: len(people) == 1, timeout=5, what="the held answer")
    assert people[0].stream_seq == yes and people[0].replayed and bus.backlog.whole  # the answer handed on



# --- the review of #1553 ------------------------------------------------------------------------------

def _delivery(seq: int, kind: str, emoji: str = YES, anchor: str = "dembaca") -> natsbus._Delivery:
    body = {"v": 1, "name": anchor, "kind": kind, "mm": "a" * 26, "emoji": emoji, "ref": ASK}
    ack = natsbus.Ack(seq, 1, time.time(), 0)  # a consumer's first delivery: number 1
    return natsbus._Delivery("home", "hu.home", anchor, ack, json.dumps(body).encode(), False)


def _pending(d: natsbus._Delivery, pending: int) -> natsbus._Delivery:
    """The delivery with `pending` more behind it on its consumer."""
    return d._replace(ack=dataclasses.replace(d.ack, pending=pending))


def test_what_the_server_took_after_the_login_is_live_whole_or_not(tmp_path: Path) -> None:
    """A new post after the login is live: never a backlog event, also where an older login service leaves the
    backlog unsure and its answers lapse."""
    for cut in (("a" * 32, frozenset()), None):
        b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
        b.cuts_id = b.next_cuts(1000.0)
        b.logged_in(1001.0)
        b.cut = (b.cuts_id, frozenset()) if cut else None
        b.add("home", Item(ASK + 3, "dembaca", POST, 0, at=1005.0), pending=0)
        [(_ch, keep, dropped)] = b.due(1001.0 + backlog.SETTLE_SEC, ready=True)
        assert _seqs(keep) == [ASK + 3] and dropped == []


async def test_the_backlog_goes_on_in_stream_order_and_nothing_overtakes_it(tmp_path: Path) -> None:
    """45 and 51 kept (bob's yes, dembaca's withdrawal), 50 dropped (the yes it took back): the cursor ends past 51, and 60, which
    comes while 45 is handed on, follows the backlog."""
    done: list[int] = []
    late = _delivery(60, "reaction", "eyes")

    async def on_person(e: PersonEvent) -> None:
        if e.stream_seq == 45:
            if not bus._backlog_holds(late):  # what `_on_person_deliver` does with a delivery
                await bus._hand_person(late, replayed=False)
            await bus._backlog_tick()
        done.append(e.stream_seq)

    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None,
                  on_person=on_person)
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=time.time())
    attested(bus)
    bus._presence_read = True
    for d in (_pending(_delivery(45, "reaction", anchor="bob"), 2), _pending(_delivery(50, "reaction"), 1),
              _delivery(51, "unreaction")):
        assert bus._backlog_holds(d)
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    await bus._backlog_tick()
    assert done == [45, 51, 60] and bus._last_seq["hu.home"] == 60 and backlog.load_marks(b.path).seq == {"home": 60}
    bus._handed("hu.home", 51, 0)  # a late hand-over never moves the cursor back
    assert bus._last_seq["hu.home"] == 60


# --- an entry that cannot be read ---------------------------------------------------------------------

UNREADABLE = b"no event"


def _reaction(emoji: str = YES, kind: str = "reaction") -> bytes:
    return json.dumps({"v": 1, "name": "n", "kind": kind, "mm": "a" * 26, "emoji": emoji, "ref": ASK}).encode()


def _console(choice: str = "go") -> bytes:
    return json.dumps({"v": 1, "kind": "answer", "ask": ASK, "choice": choice, "card": "a" * 64, "name": "n"}).encode()


async def _reads_back(tmp_path: Path, entries: list[tuple[str, str, bytes]], *, pending: int = 0,
                      cut: frozenset[str] | None = frozenset(), late: bool = False,
                      ) -> tuple[NatsBus, Backlog, list[tuple[str, str]]]:
    """A login that reads these entries back, each (word, person, body), then its verdict; `late`: the one past the time
    the backlog has to be whole. What of it was handed on: (person, kind and emoji)."""
    got: list[tuple[str, str]] = []
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None,
                  on_person=lambda e: got.append((e.anchor, f"{e.message.kind} {e.message.emoji}")))
    bus.on_answer = lambda e: got.append((e.anchor, f"answer {e.answer.choice}"))
    now = time.time()
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=now)
    attested(bus)
    bus._presence_read = True
    b.logged_in(now + 60)  # the server stored all of them before this login: backlog, not live
    for n, (word, anchor, body) in enumerate(entries, start=1):
        reply = f"$JS.ACK.BUS.{bus.name}_hu_home.1.{ASK + n}.{n}.{int((now - 60) * 1e9)}.{len(entries) - n + pending}"
        await bus._on_person_deliver("home", f"bus.{word}.home.{anchor}", reply, body)
    b.cuts_id = "a" * 32
    b.cut = None if cut is None else (b.cuts_id, cut)
    if late:
        b.login_at = now - backlog.SETTLE_SEC
    await bus._backlog_tick()
    return bus, b, got


unreadable = pytest.mark.parametrize("word", ["hu", "ans"])


@unreadable
@pytest.mark.parametrize("place", [0, 1, 2], ids=["first", "between", "last"])
async def test_an_entry_that_cannot_be_read_is_dropped_the_others_hold(tmp_path: Path, word: str, place: int) -> None:
    """It counts as read: the yes of one person and the no of another are judged as if it had not been there."""
    entries = [("hu", "bob", _reaction()), ("hu", "carol", _reaction(NO))]
    entries.insert(place, (word, "dembaca", UNREADABLE))
    bus, b, got = await _reads_back(tmp_path, entries)
    assert got == [("bob", "reaction +1"), ("carol", "reaction -1")] and b.whole and b.settled.is_set()
    assert bus._last_seq["hu.home"] == ASK + 3 and backlog.load_marks(b.path).seq == {"home": ASK + 3}


@unreadable
async def test_alone_it_ends_the_wait_and_nothing_goes_on(tmp_path: Path, word: str) -> None:
    bus, b, got = await _reads_back(tmp_path, [(word, "dembaca", UNREADABLE)])
    assert got == [] and b.whole and b.settled.is_set() and bus._last_seq["hu.home"] == ASK + 1


@unreadable
@pytest.mark.parametrize("ends, told", [(_reaction(kind="unreaction"), "unreaction +1"), (_reaction(NO), "reaction -1")],
                         ids=["withdrawn", "a no after it"])
@pytest.mark.parametrize("place", [0, 1, 2], ids=["first", "between", "last"])
async def test_beside_it_an_answer_taken_back_stays_so(
        tmp_path: Path, word: str, ends: bytes, told: str, place: int) -> None:
    entries = [("hu", "bob", _reaction()), ("hu", "bob", ends)]
    entries.insert(place, (word, "dembaca", UNREADABLE))
    _bus, b, got = await _reads_back(tmp_path, entries)
    assert got == [("bob", told)] and b.whole


# In doubt the yes lapses: an entry that cannot be read may have ended the earlier yes of its person, by either way.

BY_CHAT, BY_CONSOLE = ("hu", _reaction(), "reaction +1"), ("ans", _console(), "answer go")
said_by = pytest.mark.parametrize("said", [BY_CHAT, BY_CONSOLE], ids=["chat", "console"])


@unreadable
@said_by
async def test_in_doubt_the_yes_lapses(tmp_path: Path, word: str, said: tuple[str, bytes, str]) -> None:
    """The person counts, not the way: a yes from the chat lapses by an entry of the console, and the other way round.
    The yes of another person stands."""
    entries = [(said[0], "bob", said[1]), (said[0], "dembaca", said[1]), (word, "dembaca", UNREADABLE)]
    bus, b, got = await _reads_back(tmp_path, entries)
    assert got == [("bob", said[2])] and b.whole and b.settled.is_set() and bus._last_seq["hu.home"] == ASK + 3


@said_by
async def test_an_unreadable_remark_is_discarded_and_the_others_count(tmp_path: Path, said: tuple[str, bytes, str]) -> None:
    """RT-6.65 step 4: a remark on `<bus>.note` is never an answer. One that cannot be read is discarded, and the yes of
    its person counts, from the chat and from the console."""
    entries = [(said[0], "dembaca", said[1]), (natsbus.REMARK_TOKEN, "dembaca", UNREADABLE)]
    bus, b, got = await _reads_back(tmp_path, entries)
    assert got == [("dembaca", said[2])] and b.whole and b.settled.is_set() and bus._last_seq["hu.home"] == ASK + 2


def test_a_live_unreadable_remark_is_discarded_too() -> None:
    """RT-6.65 step 4: an unreadable remark is `OTHER`, an unreadable event of a person `UNREAD`."""
    ack = natsbus.Ack(stream_seq=7, consumer_seq=1, time=1.0, pending=0)
    remark = natsbus._Delivery("home", "hu.home", "dembaca", ack, UNREADABLE, False, remark=True)
    person = remark._replace(remark=False)
    assert natsbus._backlog_item(remark).kind == backlog.OTHER
    assert natsbus._backlog_item(person).kind == backlog.UNREAD


@unreadable
@said_by
async def test_a_yes_after_it_counts(tmp_path: Path, word: str, said: tuple[str, bytes, str]) -> None:
    _bus, _b, got = await _reads_back(tmp_path, [(word, "dembaca", UNREADABLE), (said[0], "dembaca", said[1])])
    assert got == [("dembaca", said[2])]


@unreadable
async def test_a_new_yes_counts_alone(tmp_path: Path, word: str) -> None:
    entries = [("ans", "dembaca", _console()), (word, "dembaca", UNREADABLE), ("hu", "dembaca", _reaction())]
    _bus, _b, got = await _reads_back(tmp_path, entries)
    assert got == [("dembaca", "reaction +1")]


def test_the_signed_answer_before_it_goes_on_with_no_new_yes(tmp_path: Path) -> None:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    signed = Item(ASK + 1, "dembaca", ANSWER, ASK, YES, signed=True)
    for n, i in enumerate([signed, Item(ASK + 2, "dembaca", backlog.UNREAD), _r(ASK + 3)], start=1):
        b.add("home", i, pending=3 - n)
    [(_ch, keep, dropped)] = b.due(1001.0, ready=True)
    assert _seqs(keep) == [ASK + 3] and _seqs(dropped) == [ASK + 1, ASK + 2]


@unreadable
@pytest.mark.parametrize("ends, told", [(_reaction(kind="unreaction"), "unreaction +1"), (_reaction(NO), "reaction -1")],
                         ids=["a withdrawal", "a no"])
async def test_a_no_and_a_withdrawal_of_the_same_person_stand(tmp_path: Path, word: str, ends: bytes, told: str) -> None:
    entries = [("hu", "dembaca", _reaction()), ("hu", "dembaca", ends), (word, "dembaca", UNREADABLE)]
    _bus, _b, got = await _reads_back(tmp_path, entries)
    assert got == [("dembaca", told)]


def _spares(b: Backlog, start: int) -> list[int]:
    """The asks the entry that cannot be read leaves alone, in a whole backlog after `start`: before it an answer taken back."""
    b.knows({"home": [ASK]})
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    entries = [_r(start + 2, "white_check_mark"), _r(start + 3, "white_check_mark", UNREACTION),
               Item(start + 4, "dembaca", backlog.UNREAD)]
    for n, i in enumerate(entries, start=1):
        b.add("home", i, pending=3 - n)
    [(_ch, _keep, dropped)] = b.due(time.time() + 1, ready=True)
    [entry] = [i for i in dropped if i.kind == backlog.UNREAD]
    assert b.whole and entry.unsure
    return sorted(entry.spared)


@pytest.mark.parametrize("start, spared", [(ASK - 1, [ASK]), (ASK, [ASK]), (ASK + 1, []), (ASK + 20, [])])
def test_every_answer_taken_back_counts_only_where_the_backlog_begins_at_the_ask(
        tmp_path: Path, start: int, spared: list[int]) -> None:
    """In doubt the yes lapses: a backlog that begins after the ask does not have every answer to it."""
    path = tmp_path / "m.json"
    backlog.save_marks(path, Marks({"home": start}, time.time(), True))
    b = Backlog(path, {})
    assert b.starts() == {"home": start}
    assert _spares(b, start) == spared


@pytest.mark.parametrize("read", [True, False], ids=["known at the start", "known later"])
def test_an_ask_known_only_after_the_start_lapses_in_doubt(monkeypatch: pytest.MonkeyPatch, read: bool) -> None:
    now, key = time.time(), ME
    path = backlog.marks_path(session_file.state_key(key))
    backlog.save_marks(path, Marks({"home": ASK + 20}, now, True))
    asks.add(key, ASK_AT, "dembaca", ASK_AT, at=now - 60)
    with monkeypatch.context() as m:
        if not read:
            m.setattr(asks, "_text", lambda uid: [])
        b = nats_port._backlog_of(key, {})
    assert b is not None and b.starts() == {"home": ASK - 1 if read else ASK + 20}
    assert _spares(b, ASK + 20) == ([ASK] if read else [])


async def test_a_verdict_on_a_permission_prompt_is_no_such_entry(tmp_path: Path) -> None:
    verdict = json.dumps({"v": 1, "kind": "verdict"}).encode()
    assert natsbus._is_verdict(verdict)
    _bus, _b, got = await _reads_back(tmp_path, [("hu", "dembaca", _reaction()), ("ans", "dembaca", verdict)])
    assert got == [("dembaca", "reaction +1")]


def test_a_reply_before_it_approves_nothing(tmp_path: Path) -> None:
    """It goes on marked, so that a no in it is read."""
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    b.add("home", Item(ASK + 1, "dembaca", POST, ASK), pending=2)
    b.add("home", Item(ASK + 2, "bob", POST, ASK), pending=1)
    b.add("home", Item(ASK + 3, "dembaca", backlog.UNREAD), pending=0)
    [(_ch, keep, _dropped)] = b.due(1001.0, ready=True)
    assert _seqs(keep) == [ASK + 1, ASK + 2]
    assert (b.off("home", ASK + 1), b.off("home", ASK + 2)) == (backlog.REPLY, "")


@unreadable
@pytest.mark.parametrize("kw", [{"pending": 1}, {"cut": frozenset({"home"})}, {"cut": None}],
                         ids=["more to come", "cut", "an older login service"])
async def test_it_makes_no_backlog_whole(tmp_path: Path, word: str, kw: dict[str, Any]) -> None:
    """Where something else may be missing the yes lapses still; before the time is over there is no verdict."""
    entries = [("hu", "bob", _reaction()), (word, "dembaca", UNREADABLE)]
    _bus, b, got = await _reads_back(tmp_path, entries, **kw)
    assert got == [] and not b.settled.is_set()
    _bus, b, got = await _reads_back(tmp_path, entries, late=True, **kw)
    assert got == [] and b.settled.is_set() and not b.whole


@unreadable
def test_a_number_missing_before_it_leaves_the_backlog_not_whole(tmp_path: Path, word: str) -> None:
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=time.time())
    yes = _pending(_delivery(ASK + 1, "reaction", anchor="bob"), 2)
    last = _delivery(ASK + 3, "reaction")._replace(data=UNREADABLE, answer=word == "ans")
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    assert bus._backlog_holds(yes) and bus._backlog_holds(last._replace(ack=dataclasses.replace(last.ack, consumer_seq=3)))
    assert b._chans["home"].whole and not b._whole("home")  # it caught up, and yet number 2 is missing


def test_a_position_of_before_a_clean_end_is_no_crash_position(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Process 1 ended clean at 100; process 2 reads on from it, moves nothing and crashes: process 3 reads on from
    100 too, but what lies past it counts as answers alone, never as today (the position is `carried`). A start of
    the same process tried again (`prior`) reads no crash of its own."""
    path = tmp_path / "m.json"
    _marks(path, 100, 1000.0 - 5 * 86400, clean=True)
    Backlog(path, {}, now=1000.0)
    assert backlog.load_marks(path).seq == {"home": 100} and backlog.load_marks(path).today == {}
    third = Backlog(path, {}, now=1060.0)
    assert third.fresh and third.starts() == {"home": 100} and third._processed("home") == (100, backlog.NEVER)
    _marks(path, 100, 1000.0 - 5 * 86400, clean=True)
    monkeypatch.setattr(backlog, "marks_path", lambda key: path)
    monkeypatch.setattr(nats_port, "_open_ask_seqs", lambda key, now: {"home": [120]})
    priors: dict[str, Marks] = {}
    first, again = nats_port._backlog_of("bot1", priors), nats_port._backlog_of("bot1", priors)
    assert first and again and not again.fresh and again.starts() == first.starts() == {"home": 100}


def test_the_thirty_seconds_run_from_the_login(tmp_path: Path) -> None:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.add("home", _r(ASK + 1), pending=0)
    assert b.due(1000.0 + backlog.SETTLE_SEC + 60, ready=True) == []  # no login yet: nothing lapses
    b.logged_in(1100.0)
    assert b.due(1100.0 + backlog.SETTLE_SEC - 1, ready=True) == []
    [(_ch, keep, dropped)] = b.due(1100.0 + backlog.SETTLE_SEC, ready=True)
    assert keep == [] and _seqs(dropped) == [ASK + 1]


async def test_a_stream_made_anew_resets_the_people_mark(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None,
                  on_person=lambda e: None)
    attested(bus)
    bus.backlog = Backlog(path, {}, now=time.time())
    bus._handed("hu.home", 5000, 1000)
    assert backlog.load_marks(path).seq == {"home": 5000}
    body = {"v": 1, "name": "dembaca", "kind": "post", "mm": "b" * 26, "text": "anew"}
    reply = f"$JS.ACK.BUS.{bus.name}_hu_home.1.12.1.{time.time_ns()}.0"  # consumer number 1, newer: BUS made anew
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply, json.dumps(body).encode())
    assert backlog.load_marks(path).seq == {"home": 12}
    # the next process after a crash: an ask at 11 of the new stream, a yes at 13 counts
    nxt = Backlog(path, {"home": [11]}, now=time.time() + 1)
    nxt.add("home", _on(13, 11), pending=0)
    nxt.cuts_id, nxt.cut = "a" * 32, ("a" * 32, frozenset())
    [(_ch, keep, _d)] = nxt.due(time.time(), ready=True)
    assert _seqs(keep) == [13]


async def test_stop_cancels_the_backlog_task(tmp_path: Path) -> None:
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    bus.backlog = Backlog(tmp_path / "m.json", {"home": [ASK]})
    await bus.start()
    task = bus._backlog_task
    assert task is not None and task in bus._tasks
    await bus.stop()
    assert task.done()


async def test_a_new_post_after_the_login_arrives(rig: Rig, tmp_path: Path) -> None:
    """A clean end, an open ask, no backlog: dembaca's new post after the login is live and goes on."""
    people: list[PersonEvent] = []
    ask = await _ask(rig)
    bus = await _away_bus(rig, tmp_path, ask, people)
    assert bus.backlog is not None
    await until(lambda: bus._nc is not None, timeout=5, what="the login")
    await asyncio.sleep(PAUSE_SEC + 0.5)  # the consumer's pause is over
    body = {"v": 1, "name": "dembaca", "kind": "post", "mm": "c" * 26, "text": "new"}
    post = await _seq_of(rig, "bus.hu.home.dembaca", json.dumps(body).encode())
    await _publish_record(rig, bus, bus.backlog.cuts_id)
    await until(lambda: len(people) == 1, timeout=5, what="the new post")
    assert people[0].stream_seq == post and not people[0].replayed


# --- the second review of #1553 -----------------------------------------------------------------------

async def test_a_new_post_of_a_channel_judged_with_another_follows_its_empty_verdict(tmp_path: Path) -> None:
    """home and work get their verdict at once; while home's 45 is handed on, 61 comes in work, whose verdict is
    empty: `more` is asked before work is closed, and 61 goes on."""
    done: list[int] = []
    late = _delivery(61, "reaction", "eyes")._replace(channel="work", key="hu.work")

    async def on_person(e: PersonEvent) -> None:
        if e.stream_seq == 45:
            assert bus._backlog_holds(late)
            await bus._backlog_tick()
        done.append(e.stream_seq)

    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None,
                  on_person=on_person)
    now = time.time()
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK], "work": [ASK]}, now=now - backlog.SETTLE_SEC)
    b.next_cuts(now - backlog.SETTLE_SEC - 1)
    b.logged_in(now - backlog.SETTLE_SEC - 1)
    b.offset = 0.0  # the server's clock known, as the host's (RT-6.65 step 3)
    attested(bus)
    bus._presence_read = True
    assert bus._backlog_holds(_delivery(45, "reaction", anchor="bob")._replace(ack=natsbus.Ack(45, 1, now - 99, 0)))
    b.cut = (b.cuts_id, frozenset())
    await bus._backlog_tick()
    assert done == [45, 61] and b.settled.is_set()


def test_a_yes_withdrawn_after_the_login_is_no_answer(tmp_path: Path) -> None:
    """The yes (45) is backlog, its withdrawal (60) came after the login: the latest state counts, no answer, and
    the withdrawal goes on alone; a new post (61) on no ask goes on too."""
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1001.0)
    b.cut = (b.cuts_id, frozenset())
    b.add("home", Item(45, "dembaca", REACTION, ASK, YES, at=900.0), pending=1)
    b.add("home", Item(60, "dembaca", UNREACTION, ASK, YES, at=1003.0), pending=0)
    b.add("home", Item(61, "bob", POST, 0, at=1004.0), pending=0)
    [(_ch, keep, dropped)] = b.due(1005.0, ready=True)
    assert _seqs(keep) == [60, 61] and _seqs(dropped) == [45]
    b.finish()
    assert [i.kind for i in keep] == [UNREACTION, POST]  # no answer handed on


def test_a_new_streams_new_posts_below_the_start_arrive(tmp_path: Path) -> None:
    """BUS made anew: its posts lie below the start 39. What the server took after the login goes on; an older
    one, and its repeat after the consumer caught up, is no part (by time, not by `whole`)."""
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1001.0)
    b.cut = (b.cuts_id, frozenset())
    b.add("home", Item(2, "bob", POST, at=900.0), pending=1)
    b.add("home", Item(3, "bob", POST, at=1002.0), pending=0)
    b.add("home", Item(2, "bob", POST, at=900.0), pending=0)
    [(_ch, keep, dropped)] = b.due(1003.0, ready=True)
    assert _seqs(keep) == [3] and dropped == []


def test_a_local_clock_three_seconds_ahead_still_delivers_the_first_post(tmp_path: Path) -> None:
    """The login began at local 1000, the server's 997: its first post, stored at 997.5, is new (SKEW_SEC)."""
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1000.5)
    b.cut = (b.cuts_id, frozenset())
    b.add("home", Item(ASK + 3, "bob", POST, 0, at=997.5), pending=0)
    [(_ch, keep, _dropped)] = b.due(1001.0, ready=True)
    assert _seqs(keep) == [ASK + 3]


@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("whole", [True, False])
def test_a_quick_restart_hands_on_nothing_the_previous_process_handled(tmp_path: Path, clean: bool,
                                                                         whole: bool) -> None:
    """The previous process handled the yes 43 and the post 44 (mark 44) and ended 3 s ago; both were stored
    within SKEW_SEC before the login: neither comes again, after a clean end or a crash, whole or not. The post
    45 of the same seconds, past the mark, is new."""
    path = tmp_path / "m.json"
    _marks(path, ASK + 4, 997.0, clean)
    b = Backlog(path, {"home": [ASK]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1000.5)
    b.cut = (b.cuts_id, frozenset()) if whole else None
    b.add("home", Item(ASK + 3, "dembaca", REACTION, ASK, YES, at=996.0), pending=2)
    b.add("home", Item(ASK + 4, "bob", POST, 0, at=996.5), pending=1)
    b.add("home", Item(ASK + 5, "bob", POST, 0, at=997.0), pending=0)
    [(_ch, keep, dropped)] = b.due(1001.0 if whole else 1000.5 + backlog.SETTLE_SEC, ready=True)
    assert _seqs(keep) == [ASK + 5] and _seqs(dropped) == [ASK + 3, ASK + 4]
    b.finish()
    assert not any(i.answer for i in keep)  # the yes 43 the previous process handled: not handed on again


# --- the fourth review of #1553 -----------------------------------------------------------------------

@pytest.mark.parametrize(("firsts", "whole"), [
    ([1], True),      # the consumer's beginning came here
    ([3], False),     # 1 and 2 went to the old connection the server still counted alive
    ([1, 2], False),  # after a second login the consumer made anew began elsewhere
])
def test_a_backlog_is_whole_only_where_each_logins_consumer_begins_at_number_1(tmp_path: Path, firsts: list[int],
                                                                              whole: bool) -> None:
    """The first hello sends no `lost`, so the new consumer is not paused: what it delivers before the new process
    subscribes may go to the dead socket of the old one. A first delivery past number 1 makes the backlog not
    whole: its answers lapse, and the agent asks anew (RT-6.65 step 1)."""
    now = time.time()
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    bus.backlog = b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=now)
    b.next_cuts(now)
    for n, cseq in enumerate(firsts):
        b.logged_in(now)
        d = _delivery(ASK + 1 + n, "reaction")
        assert bus._backlog_holds(d._replace(ack=natsbus.Ack(ASK + 1 + n, cseq, now - 99, 0)))
    b.cut = (b.cuts_id, frozenset())
    [(_ch, keep, _dropped)] = b.due(now + backlog.SETTLE_SEC, ready=True)
    b.finish()
    read_back = [i for i in keep if i.answer and not i.live]  # what came live after a later login goes on anyway
    assert b.whole == whole and _seqs(read_back) == ([ASK + 1] if whole else [])
