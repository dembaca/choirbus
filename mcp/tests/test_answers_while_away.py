"""RT-6.65 (#1524): answers to open asks are read back after a restart, whole or not at all.

The pure evaluation (`backlog`), the hello's start, `lost` and `cuts`, the record's `cut`, the crash rule, the
24 h, the signature on a pinned host, and, for a held foreign request (RT-6.63 step 7), the backlog read before
the old ask is closed and asked anew. Three cases run against a real nats-server (CB_TEST_NATS=1)."""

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
from test_natsbus import FakeLogin, Rig, _login_service, _unit_bus, until

from choirbus import asks, backlog, foreigngate, foreignhold, nats_port, natsbus, ownerkeys, server, trust
from choirbus.backlog import ANSWER, POST, REACTION, UNREACTION, Backlog, Item, Marks
from choirbus.natsbus import NatsBus, NatsSettings, PersonEvent, PersonMessage

YES, NO = "+1", "-1"
ASK = 40


def ANY(who: str, emoji: str) -> bool:
    return True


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
    assert backlog.survivors([_r(41), _r(42, kind=UNREACTION)], asks_, 0, False) == []
    assert _seqs(backlog.survivors([_r(41), _r(42, NO)], asks_, 0, False)) == [42]
    console = Item(43, "dembaca", ANSWER, ASK, "no")
    assert _seqs(backlog.survivors([_r(41), console], asks_, 0, False)) == [43]
    # each person's own state: another person's yes stands
    assert _seqs(backlog.survivors([_r(41), _r(42, anchor="bob"), _r(43, kind=UNREACTION)], asks_, 0, False)) == [42]
    # a remark and a reply stand beside the answer
    reply = Item(44, "dembaca", POST, ASK)
    assert _seqs(backlog.survivors([_r(41, "eyes"), _r(42), reply], asks_, 0, False)) == [41, 42, 44]


def test_a_withdrawal_of_an_answer_already_handed_on_is_told() -> None:
    """The yes at 41 was handled before the crash (the mark at 41): its withdrawal at 42 goes on, the yes not."""
    got = backlog.survivors([_r(41), _r(42, kind=UNREACTION)], frozenset({ASK}), 41, False)
    assert _seqs(got) == [42]


def test_more_than_two_hundred_events_are_all_held_and_evaluated(tmp_path: Path) -> None:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    for n in range(300):
        b.add("home", _r(ASK + 1 + n, anchor=f"p{n}"), pending=299 - n)
    b.cuts_id, b.cut = "a" * 32, ("a" * 32, frozenset())
    [(ch, keep, dropped)] = b.due(1001.0, ready=True)
    assert ch == "home" and len(keep) == 300 and dropped == []
    b.finish()
    assert b.settled.is_set() and b.whole and b.take_answered("home", ASK, ANY) and not b.take_answered("home", ASK, ANY)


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
    assert b.settled.is_set() and not b.whole and not b.take_answered("home", ASK, ANY)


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
    backlog.save_marks(path, Marks({"home": seq}, at, clean))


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
    assert _seqs(keep) == ([ASK + 1, ASK + 2] if others else [ASK + 1])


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
    [kept] = backlog.survivors([_r(41)], frozenset({ASK}), 0, False)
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


# --- a held foreign request: the backlog before a new ask (RT-6.63 step 7) --------------------------

def _held_request() -> foreignhold.Held:
    return foreignhold.Held(post="p1", root="", channel="home", kind="mention", source="person", who="erin",
                            anchor="erin", home="home", agent="bot1", at=int(time.time()), ask="n1:home:40",
                            by="an earlier process")


@pytest.mark.parametrize("case", [
    ("dembaca", "two", True),     # the owner's keycap: no new ask
    ("bob", "two", False),        # another person's: the owner is asked anew
    ("dembaca", YES, False),      # no answer of the server's ask
    ("dembaca", "four", False),   # a keycap the ask does not offer
])
async def test_a_held_requests_old_ask_is_asked_anew_only_when_the_backlog_holds_no_answer(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: tuple[str, str, bool]) -> None:
    """Only the owner's valid answer counts (RT-6.63 step 7): `take_answered` hears who and what."""
    who, emoji, answered = case
    cleared: list[str] = []
    asked: list[str] = []
    b = Backlog(tmp_path / "m.json", {}, now=1000.0)
    b.answered[("home", 40)] = [(who, emoji)]

    async def backlog_answered(ask: str, counts: Any) -> bool:
        return b.take_answered("home", 40, counts)

    async def close_ask(client: Any, held: Any) -> None:
        pass

    async def ask(g: Any, held: Any, post: Any, setting: Any) -> str:
        asked.append(held.post)
        return ""

    monkeypatch.setattr(foreigngate, "owner", lambda client: ("dembaca", "dembaca"))
    monkeypatch.setattr(foreignhold, "clear_ask", lambda key, ask, **kw: cleared.append(ask) or True)
    monkeypatch.setattr(foreigngate, "close_ask", close_ask)
    monkeypatch.setattr(foreigngate.foreignsweep, "ask", ask)
    client = SimpleNamespace(backlog_answered=backlog_answered)
    g = foreigngate.Gate(inbox=SimpleNamespace(client=client, _bot_user_id="bot1"))
    await g._ask_again(_held_request(), SimpleNamespace(), SimpleNamespace())
    assert (cleared, asked) == (([], []) if answered else (["n1:home:40"], ["p1"]))


async def test_the_port_waits_for_the_verdict_and_tells_an_answer_once(tmp_path: Path) -> None:
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=time.time())
    b.answered[("home", ASK)] = [("dembaca", "one")]
    port = SimpleNamespace(_bus=SimpleNamespace(backlog=b))
    waiting = asyncio.ensure_future(nats_port.NatsPort.backlog_answered(port, f"n1:home:{ASK}", ANY))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    assert not waiting.done()  # no verdict yet: it waits
    b.settled.set()
    assert await waiting
    assert not await nats_port.NatsPort.backlog_answered(port, f"n1:home:{ASK}", ANY)  # type: ignore[arg-type]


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


# --- against a real nats-server ---------------------------------------------------------------------

async def _seq_of(rig: Rig, subject: str, body: bytes) -> int:
    """Published, and its stream sequence: BUS takes no acks (`no_ack`), so the stream's last one."""
    await rig.admin.publish(subject, body)
    await rig.admin.flush()
    r = await rig.admin.request("$JS.API.STREAM.INFO.BUS", b"", timeout=5)
    return int(json.loads(r.data)["state"]["last_seq"])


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
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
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
    assert bus.backlog.whole and people == [] and bus._last_seq.get("hu.home") == last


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
    assert people[0].stream_seq == yes and people[0].replayed and bus.backlog.whole
    assert bus.backlog.take_answered("home", ask, ANY)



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
    """45 kept (bob's yes), 50 and 51 dropped (dembaca's yes, withdrawn): the cursor ends past 51, and 60, which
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
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    for d in (_pending(_delivery(45, "reaction", anchor="bob"), 2), _pending(_delivery(50, "reaction"), 1),
              _delivery(51, "unreaction")):
        assert bus._backlog_holds(d)
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    await bus._backlog_tick()
    assert done == [45, 60] and bus._last_seq["hu.home"] == 60 and backlog.load_marks(b.path).seq == {"home": 60}
    bus._handed("hu.home", 51, 0)  # a late hand-over never moves the cursor back
    assert bus._last_seq["hu.home"] == 60


def test_a_position_of_before_a_clean_end_is_no_crash_position(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Process 1 ended clean at 100; process 2 reads on from it, moves nothing and crashes: process 3 reads on from
    100 too, but what lies past it counts as answers alone, never as today (the position is `carried`). A start of
    the same process tried again (`prior`) reads no crash of its own."""
    path = tmp_path / "m.json"
    _marks(path, 100, 1000.0 - 5 * 86400, clean=True)
    Backlog(path, {}, now=1000.0)
    assert backlog.load_marks(path).seq == {"home": 100} and backlog.load_marks(path).carried == {"home"}
    third = Backlog(path, {}, now=1060.0)
    assert third.fresh and third.starts() == {"home": 100} and third._processed("home") == (100, False)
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
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
    assert bus._backlog_holds(_delivery(45, "reaction", anchor="bob")._replace(ack=natsbus.Ack(45, 1, now - 99, 0)))
    b.cut = (b.cuts_id, frozenset())
    await bus._backlog_tick()
    assert done == [45, 61] and b.settled.is_set()


def test_a_yes_withdrawn_after_the_login_is_no_answer(tmp_path: Path) -> None:
    """The yes (45) is backlog, its withdrawal (60) came after the login: the latest state counts, no answer; a
    new post (61) on no ask still goes on."""
    b = Backlog(tmp_path / "m.json", {"home": [ASK]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1001.0)
    b.cut = (b.cuts_id, frozenset())
    b.add("home", Item(45, "dembaca", REACTION, ASK, YES, at=900.0), pending=1)
    b.add("home", Item(60, "dembaca", UNREACTION, ASK, YES, at=1003.0), pending=0)
    b.add("home", Item(61, "bob", POST, 0, at=1004.0), pending=0)
    [(_ch, keep, dropped)] = b.due(1005.0, ready=True)
    assert _seqs(keep) == [61] and _seqs(dropped) == [45, 60]
    b.finish()
    assert not b.take_answered("home", ASK, ANY)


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
    assert not b.take_answered("home", ASK, ANY)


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
    assert len(b.due(now + backlog.SETTLE_SEC, ready=True)) == 1
    b.finish()
    assert b.whole == whole and b.take_answered("home", ASK, ANY) == whole


# --- two marks: the bus's cursor and the durable people position (#1524) --------------------------------

def _hu(bus: NatsBus, sseq: int, cseq: int, pending: int = 0, t: float | None = None) -> str:
    """The reply subject of the bus's people consumer of home, with `pending` more behind it."""
    at = time.time() - 600 if t is None else t
    return f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{int(at * 1e9)}.{pending}"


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
