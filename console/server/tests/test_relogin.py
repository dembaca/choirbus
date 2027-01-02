"""A new login after missing deliveries (#1491, RT-6.43 step 4): a gap in a consumer's delivery
numbers makes the reader sign in once more with a new key, at most once in 15 minutes."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from console_server import auth, early, homes, nats_read, notices, relogin, threads
from console_server.dedupe import Dedupe
from console_server.nats_read import PersonReader, View
from test_person import SETTINGS, FakeConn, ack, online, reader_with, record, until

C = "svc-own-name"
ANCHOR = "ann~k"
KEY = "k3x9q2m4n5p6r7s8"


def reply(sseq: int, cseq: int) -> str:
    return f"$JS.ACK.PRESENCE.{C}.1.{sseq}.{cseq}.1700000000000000000.0"


def read(d: Dedupe, conn: int, *pairs: tuple[int, int]) -> None:
    for s, c in pairs:
        d.take(reply(s, c), conn)


def test_a_missing_number_is_a_gap_until_it_comes() -> None:
    d = Dedupe()
    d.join(1)
    read(d, 1, (10, 1), (11, 2))
    d.join(2)
    read(d, 2, (15, 5))
    assert d.gap
    read(d, 1, (12, 3), (13, 4))      # late, on the old connection
    assert not d.gap


def test_no_gap_for_repeats_or_in_a_new_run_read_from_1() -> None:
    d = Dedupe()
    d.join(1)
    read(d, 1, (10, 1), (11, 2))
    d.join(2)
    read(d, 2, (12, 3))
    read(d, 1, (12, 3))                         # the overlap's repeat
    assert not d.gap
    read(d, 2, (20, 6))
    assert d.gap
    read(d, 2, (20, 1), (21, 2))                # made anew: what was missing is delivered again
    assert not d.gap


@pytest.mark.parametrize("first", [31, 2])
def test_a_run_that_does_not_start_at_1_is_a_gap(first: int) -> None:
    """A consumer made anew whose first deliveries came nowhere, and a quiet one whose first did."""
    d = Dedupe()
    d.join(1)
    read(d, 1, (10, first))
    assert d.gap
    e = Dedupe()                                # the same after a run that was read whole
    e.join(1)
    read(e, 1, *((n, n) for n in range(1, 40)))
    e.join(2)
    read(e, 2, (99, first))
    assert e.gap


def test_the_old_consumers_late_delivery_on_the_newer_connection_is_no_gap() -> None:
    d = Dedupe()
    d.join(1)
    read(d, 1, (1, 1), (2, 2))
    d.join(2)
    read(d, 1, (9, 1))                          # made anew, found by the old connection
    read(d, 2, (3, 40), (9, 1), (10, 2))        # the newer one: the old one's tail first
    assert not d.gap
    read(d, 2, (15, 6))
    assert d.gap


class Dialer:
    """Connections in order, each with the login it was made for. ``script`` answers the dials
    for a login not yet in use."""

    def __init__(self, *script: str) -> None:
        self.script = list(script)
        self.conns: list[FakeConn] = []
        self.logins: list[relogin.Login | None] = []
        self.hold: asyncio.Event | None = None

    async def __call__(self, access: str, lost: Any, at: relogin.Login | None = None) -> FakeConn:
        self.logins.append(at)
        if at is not None:
            if self.hold is not None:
                await self.hold.wait()
            outcome = self.script.pop(0) if self.script else "ok"
            if outcome == "authz":
                raise Exception("nats: 'Authorization Violation'")
            if outcome == "timeout":
                raise asyncio.TimeoutError
        conn = FakeConn(lost)
        self.conns.append(conn)
        return conn


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(relogin, "GAP_SETTLE_SEC", 0.05)
    monkeypatch.setattr(nats_read, "RECORD_WAIT_SEC", 0.05)   # no record is delivered here


async def started(dialer: Dialer, limit: early.Limit | None = None, *, member: bool = False,
                  renew: Any = None, record_first: bool = False):
    async def fresh(refresh: str):
        return auth.Tokens("fresh", refresh)

    r, view = reader_with(dialer, renew=renew or fresh, member=member)
    r.dial = dialer  # type: ignore[method-assign,assignment]
    r.relogin.limit = limit or early.Limit(gap=0.001, burst=100)
    r.start()
    if record_first:                              # a member's reading ends without its record
        await until(lambda: bool(dialer.conns) and r.deliver_presence in dialer.conns[0].subs)
        await dialer.conns[0].subs[r.deliver_presence](record(r, 1))
        await until(lambda: r.state == "reading")
    else:
        await until(lambda: r.state.startswith("waiting: for the login"))
    return r, view


SUBJECTS = ["presence", "stats", "goals", "askcards", "prompts", "notices"]


async def deliver(r: PersonReader, conn: FakeConn, what: str, *cseqs: int) -> None:
    subject = next(s for s in conn.subs if s.endswith("." + what))
    for n in cseqs:
        await conn.subs[subject](SimpleNamespace(subject="x", data=b"{}", headers=None,
                                                 reply=ack(f"own-{what}", n)))


@pytest.mark.parametrize("what", SUBJECTS)
async def test_a_gap_on_each_consumer_signs_in_once_with_a_new_key(what: str) -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        key, login = r._key, r.login
        await deliver(r, dialer.conns[0], what, 1, 5, 9)
        await until(lambda: r.connects == 2)
        await asyncio.sleep(0.1)
        assert len(dialer.conns) == 2 and r.login != login and dialer.conns[0].is_closed
        assert not hasattr(key, "_seed")                    # the old key is wiped
        assert set(dialer.conns[1].subs) == {f"deliver.person.{r.login}.{s}" for s in [*SUBJECTS, "req.>", "trust"]}
    finally:
        await r.aclose()


async def test_a_new_login_reads_the_trust_records_anew() -> None:
    """The trust consumer is the login's own: a new one starts a reading of its own, and hears its heartbeat."""
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        before = r.own_trust
        await deliver(r, dialer.conns[0], "presence", 5)
        await until(lambda: r.connects == 2)
        assert r.own_trust is not before
        await dialer.conns[1].subs[r.deliver_trust](SimpleNamespace(
            subject=r.deliver_trust, data=b"", reply="",
            headers={"Status": "100", "Nats-Last-Consumer": "0"}))
        assert r.own_trust.state() == "complete"
    finally:
        await r.aclose()


async def test_an_overlaps_late_delivery_repeats_and_a_restart_at_1_sign_in_no_more() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        old = dialer.conns[0]
        await deliver(r, old, "presence", 1, 2, 2, 3)
        r._retiring = True                                  # a renewal's two connections
        new = FakeConn(lambda: asyncio.sleep(0))
        await r._subscribe(new)
        await deliver(r, new, "presence", 6)
        await asyncio.sleep(0.15)
        await deliver(r, old, "presence", 4, 5)
        r._retiring = False
        await deliver(r, new, "presence", 6, 7, 1, 2)       # repeats, then made anew
        await asyncio.sleep(0.15)
        assert r.connects == 1 and not r.relogin.wanted
    finally:
        await r.aclose()


async def test_a_dead_connection_and_a_renewal_signs_in_anew() -> None:
    """The renewal's connection goes on after what the dead one was sent."""
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 2)
        r.early.due.set()
        await until(lambda: r.connects == 2)
        await deliver(r, dialer.conns[1], "presence", 5)
        await until(lambda: r.connects == 3)
        assert [at is None for at in dialer.logins] == [True, True, False]
    finally:
        await r.aclose()


@pytest.mark.parametrize("outcome", ["authz", "timeout"])
async def test_a_new_key_refused_stays_on_the_connection_that_stands(outcome: str) -> None:
    dialer = Dialer(outcome)
    r, view = await started(dialer)
    ended: list[bool] = []
    r._on_end = lambda: ended.append(True)
    try:
        await dialer.conns[0].subs[r.deliver_presence](record(r, 1))
        await until(lambda: r.state == "reading")
        key, login = r._key, r.login
        await dialer.conns[0].subs[r.deliver_presence](record(r, 5))
        await until(lambda: len(dialer.logins) == 2)
        await asyncio.sleep(0.2)
        new = dialer.logins[1]
        assert new is not None and new.key is None
        assert len(dialer.logins) == 2 and r.connects == 1 and not dialer.conns[0].is_closed
        assert r.login == login and r._key is key and r.running and not ended
        assert r.state == "reading" and r.relogin.wanted
        r.early.due.set()                                   # the renewal goes on as ever
        await until(lambda: r.connects == 2)
        assert dialer.logins[2] is None and r.login == login
    finally:
        await r.aclose()


async def test_a_new_key_refused_with_the_connection_gone_connects_with_the_one_in_use() -> None:
    dialer = Dialer("authz")
    r, _ = await started(dialer)
    dialer.hold = asyncio.Event()
    try:
        login = r.login
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: len(dialer.logins) == 2)
        await dialer.conns[0]._lost()
        dialer.hold.set()
        await until(lambda: r.connects == 2)
        assert dialer.logins[2] is None and r.login == login
    finally:
        await r.aclose()


async def test_a_renewal_asked_for_goes_out_though_the_new_key_is_refused() -> None:
    dialer = Dialer("authz")
    r, _ = await started(dialer)
    dialer.hold = asyncio.Event()
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: len(dialer.logins) == 2)
        r.early._tried["dion"] = r.early.dials              # this connect was to bring it
        dialer.hold.set()
        await until(lambda: r.connects == 2)
        assert dialer.logins[2] is None
    finally:
        await r.aclose()


@pytest.mark.parametrize("why", ["the gap is filled", "the person's cap is full"])
async def test_no_new_key_after_the_token_is_fetched_means_no_connect(why: str) -> None:
    dialer = Dialer()
    fetched: list[bool] = []

    async def renew(refresh: str) -> auth.Tokens:
        if why == "the gap is filled":
            await deliver(r, dialer.conns[0], "presence", 1, 2, 3)   # made anew, read whole
        else:
            r.relogin.persons.take(r.relogin.person)
            r.relogin.persons.take(r.relogin.person)
        fetched.append(True)
        return auth.Tokens("fresh", refresh)

    r, _ = await started(dialer, renew=renew)
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: bool(fetched))
        await asyncio.sleep(0.2)
        assert len(dialer.logins) == 1 and r.connects == 1 and not dialer.conns[0].is_closed
        assert r.relogin.wanted == (why == "the person's cap is full")
        r.early.due.set()                                   # the renewal goes on as ever
        await until(lambda: r.connects == 2)
        assert dialer.logins[1] is None
    finally:
        await r.aclose()


async def test_a_gap_of_a_members_reader_signs_in_with_a_new_key() -> None:
    dialer = Dialer()
    r, _ = await started(dialer, member=True, record_first=True)
    try:
        login = r.login
        await dialer.conns[0].subs[r.deliver_presence](record(r, 5))
        await until(lambda: r.connects == 2)
        assert r.login != login and dialer.logins[1] is not None and r.running
        assert set(dialer.conns[1].subs) == {
            f"deliver.person.{r.login}.{s}" for s in [*SUBJECTS, "req.>", "trust"] if s != "stats"}
    finally:
        await r.aclose()


async def test_a_second_gap_within_15_minutes_waits() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: r.connects == 2)
        await deliver(r, dialer.conns[1], "presence", 1, 5)
        await asyncio.sleep(0.2)
        assert r.connects == 2 and r.relogin.wanted
    finally:
        await r.aclose()


async def test_the_remembered_gap_is_done_after_the_window() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    r.relogin.every = 0.3
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: r.connects == 2)
        await deliver(r, dialer.conns[1], "presence", 1, 5)
        await until(lambda: r.connects == 3)
        assert [at is None for at in dialer.logins] == [True, False, False]
    finally:
        await r.aclose()


async def test_without_a_slot_of_the_process_the_key_stays() -> None:
    limit = early.Limit(gap=3600, burst=1)
    limit.reserve()
    dialer = Dialer()
    r, _ = await started(dialer, limit)
    try:
        login = r.login
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await asyncio.sleep(0.2)
        assert r.login == login and len(dialer.conns) == 1
    finally:
        await r.aclose()


def claim(r: PersonReader, n: int) -> SimpleNamespace:
    return SimpleNamespace(subject="presence.crown.dev.agent-a", data=b'{"v": 1}', reply=ack(C, n))


def notice(n: int) -> SimpleNamespace:
    now = int(time.time())
    body = {"v": 1, "key": KEY, "kind": "session", "verdict": "copied", "iat": now,
            "exp": now + 86400, "state": "open"}
    return SimpleNamespace(subject=f"$KV.BUS_NOTICES.{notices.anchor_key(ANCHOR)}.{KEY}",
                           headers=None, data=json.dumps(body).encode(),
                           reply=f"$JS.ACK.KV_BUS_NOTICES.own.1.{n}.{n}.{now * 10**9}.0")


async def test_the_change_forgets_once_and_drops_the_old_logins_deliveries() -> None:
    dialer = Dialer()
    r, view = await started(dialer)
    dialer.hold = asyncio.Event()
    forgot: list[bool] = []
    forget = view.fleet.forget

    def counting() -> None:
        forgot.append(True)
        forget()

    view.fleet.forget = counting  # type: ignore[method-assign]
    try:
        old = dialer.conns[0]
        await old.subs[r.deliver_presence](record(r, 1))
        await old.subs[r.deliver_presence](online("agent-a", ack(C, 2)))
        await old.subs[r.deliver_presence](claim(r, 3))
        await old.subs[r.deliver_notices](notice(1))
        assert view.fleet.holder_of("dev") == "agent-a" and view.notices()
        confirming = asyncio.create_task(view.confirm_notice(KEY, wait=0.6))
        old_presence, old_notices = old.subs[r.deliver_presence], old.subs[r.deliver_notices]
        await old_presence(online("agent-a", ack(C, 9)))
        await until(lambda: dialer.logins[-1] is not None)
        assert view.fleet.holder_of("dev") == "agent-a"     # nothing goes before the new login stands
        dialer.hold.set()
        await until(lambda: r.connects == 2)
        assert forgot == [True]
        assert view.fleet.holder_of("dev") is None and not view.notices()
        assert not r._record.is_set() and r.state == "waiting: for the login's own record"
        await old_presence(claim(r, 10))                    # of the login before: dropped
        await old_notices(notice(2))
        assert view.fleet.holder_of("dev") is None and not view.notices()
        assert await confirming == "sent"                   # cleared is not confirmed
    finally:
        await r.aclose()


async def test_what_the_new_login_is_sent_while_it_subscribes_is_kept() -> None:
    class Early(FakeConn):
        async def subscribe(self, subject: str, cb: Any = None) -> None:
            await super().subscribe(subject, cb)
            if subject.endswith(".presence"):
                await cb(online("agent-b", ack(C, 1)))

    class EarlyDialer(Dialer):
        async def __call__(self, access: str, lost: Any, at: relogin.Login | None = None) -> FakeConn:
            conn = await super().__call__(access, lost, at)
            if at is None:
                return conn
            self.conns[-1] = Early(lost)
            return self.conns[-1]

    dialer = EarlyDialer()
    r, view = await started(dialer)
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: r.connects == 2)
        assert [c["name"] for c in view.fleet.cards()] == ["agent-b"]
    finally:
        await r.aclose()


async def test_a_sign_out_while_signing_in_wipes_both_keys() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    dialer.hold = asyncio.Event()
    await deliver(r, dialer.conns[0], "presence", 1, 5)
    await until(lambda: dialer.logins[-1] is not None)
    new = dialer.logins[-1]
    assert new is not None and new.key is not None
    await r.aclose()
    assert new.key is None and r._key is None and not r.holds_secrets
    assert dialer.conns[0].is_closed


# --- the lost start of a consumer, what is remembered, and the person's cap --------------------


async def test_a_consumer_first_read_above_1_signs_in_anew() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        await deliver(r, dialer.conns[0], "goals", 2)
        await until(lambda: r.connects == 2)
    finally:
        await r.aclose()


async def test_a_remembered_gap_of_a_consumer_read_anew_is_dropped() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    r.relogin.every = 0.4
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: r.connects == 2)
        await deliver(r, dialer.conns[1], "presence", 1, 5)
        await until(lambda: r.relogin.wanted)
        await deliver(r, dialer.conns[1], "presence", 1, 2, 3)     # made anew, read whole
        await asyncio.sleep(0.8)
        assert r.connects == 2 and len(dialer.conns) == 2 and not r.relogin.wanted
    finally:
        await r.aclose()


async def test_a_refused_new_login_pauses_the_process() -> None:
    limit = early.Limit(gap=0.001, burst=2)
    dialer = Dialer("authz")
    r, _ = await started(dialer, limit)
    other = Dialer()
    r2, _ = await started(other, limit)
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: limit.held > time.monotonic())
        await deliver(r2, other.conns[0], "presence", 1, 5)
        await asyncio.sleep(0.3)
        assert len(other.conns) == 1 and r2.relogin.wanted
    finally:
        await r.aclose()
        await r2.aclose()


def test_a_held_limit_gives_no_saved_up_slots_after_the_pause() -> None:
    limit = early.Limit(gap=10.0, burst=2)
    limit.hold(60.0, now=100.0)
    assert [limit.reserve(now=100.0), limit.reserve(now=100.0)] == [60.0, 70.0]


async def person_readers(limits: early.Limits, persons: list[str], dialers: list[Dialer]):
    readers: list[PersonReader] = []

    async def renew(refresh: str) -> auth.Tokens:
        return auth.Tokens("fresh", refresh)

    for person, dialer in zip(persons, dialers, strict=True):
        view = View("presence")
        r = PersonReader(SETTINGS, auth.Tokens("a", "r"), renew, view, until=time.time() + 3600,
                         on_end=lambda: None, early_limits=limits, person=person)
        r.dial = dialer  # type: ignore[method-assign,assignment]
        r.start()
        await until(lambda r=r: r.state.startswith("waiting: for the login"))
        readers.append(r)
    return readers


async def test_one_persons_sessions_get_two_new_logins_in_15_minutes() -> None:
    """Also one whose connection stood and whose subscribe failed: its consumers are held."""
    limits = early.Limits(relogin=early.Limit(gap=0.001, burst=100))
    dialers: list[Dialer] = [StuckDialer("fails"), Dialer(), Dialer(), Dialer(), Dialer()]
    readers = await person_readers(limits, ["ann", "ann", "ann", "ann", "bo"], dialers)
    try:
        for r, dialer in zip(readers, dialers, strict=True):
            await deliver(r, dialer.conns[0], "presence", 1, 5)
            await asyncio.sleep(0.15)
        new = [sum(at is not None for at in d.logins) for d in dialers]
        assert new == [1, 1, 0, 0, 1]
        assert all(r.relogin.wanted for r in readers[2:4])
    finally:
        for r in readers:
            await r.aclose()


def test_the_persons_cap_opens_again_after_its_window() -> None:
    cap = early.PersonCap(most=2, window=900.0)
    cap.take("ann", now=0.0)
    cap.take("ann", now=100.0)
    assert cap.wait("ann", now=200.0) == 700.0
    assert cap.wait("bo", now=200.0) == 0.0
    assert cap.wait("ann", now=900.0) == 0.0


async def test_seen_on_a_notice_being_read_anew_goes_out_and_waits() -> None:
    dialer = Dialer()
    r, view = await started(dialer)
    try:
        await dialer.conns[0].subs[r.deliver_presence](record(r, 1))
        await dialer.conns[0].subs[r.deliver_notices](notice(1))
        view.fleet.forget()                                       # as a new login does
        assert await view.confirm_notice(KEY, wait=0.3) == "sent"
        assert await view.confirm_all_notices(wait=0.3) == ("sent", 1)
        sent = [s for s, _ in dialer.conns[0].published]
        assert sent[:2] == [f"notice.confirm.{ANCHOR}.{r.login}"] * 2
        assert await view.confirm_notice("z" * 16) == "unknown"
    finally:
        await r.aclose()


async def test_the_paced_seen_all_spends_no_slot_on_an_expired_notice(monkeypatch) -> None:
    monkeypatch.setattr(nats_read, "SEEN_ALL_GAP_SEC", 0.01)
    dialer = Dialer()
    r, view = await started(dialer)
    try:
        await dialer.conns[0].subs[r.deliver_presence](record(r, 1))
        assert await view._send_paced(ANCHOR, ["y" * 16])          # no such notice any more
        assert dialer.conns[0].published == []
    finally:
        await r.aclose()


# --- the switch itself ----------------------------------------------------------------------


class Stuck(FakeConn):
    """A connection whose presence subscription fails, or waits."""

    def __init__(self, lost: Any, how: str) -> None:
        super().__init__(lost)
        self.how = how
        self.reached = asyncio.Event()

    async def subscribe(self, subject: str, cb: Any = None) -> None:
        self.reached.set()
        if self.how == "fails":
            raise OSError("gone")
        await asyncio.Event().wait()


class StuckDialer(Dialer):
    def __init__(self, how: str) -> None:
        super().__init__()
        self.how = how
        self.stuck: list[Stuck] = []

    async def __call__(self, access: str, lost: Any, at: relogin.Login | None = None) -> FakeConn:
        conn = await super().__call__(access, lost, at)
        if at is None:
            return conn
        self.stuck.append(Stuck(lost, self.how))
        self.conns[-1] = self.stuck[-1]
        return self.stuck[-1]


async def test_a_subscribe_that_fails_at_the_switch_keeps_the_login_in_use() -> None:
    dialer = StuckDialer("fails")
    r, _ = await started(dialer)
    try:
        key, login = r._key, r.login
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: bool(dialer.stuck) and dialer.stuck[0].is_closed)
        await asyncio.sleep(0.2)
        new = dialer.logins[1]
        assert new is not None and new.key is None
        assert r.login == login and r._key is key and r.running and r.relogin.wanted
        assert len(dialer.logins) == 2 and r.connects == 1 and not dialer.conns[0].is_closed
        # the login service holds the new login's consumers all the same: it counted for the person
        assert len(r.relogin.persons._taken[r.relogin.person]) == 1
    finally:
        await r.aclose()


async def test_a_sign_out_during_the_new_logins_subscribe_leaves_nothing() -> None:
    dialer = StuckDialer("waits")
    r, _ = await started(dialer)
    await deliver(r, dialer.conns[0], "presence", 1, 5)
    await until(lambda: bool(dialer.stuck))
    await dialer.stuck[0].reached.wait()
    new = dialer.logins[1]
    assert new is not None
    await r.aclose()
    assert new.key is None and r._key is None
    assert dialer.conns[0].is_closed and dialer.stuck[0].is_closed


async def test_a_sign_out_while_the_replaced_connection_retires_leaves_nothing() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    old_key = r._key
    async with r._answering:                       # retire waits for what is being sent
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: r._key is not old_key)
        new = r._at
        assert not dialer.conns[0].is_closed
        await r.aclose()
    assert new.key is None and r._key is None and not hasattr(old_key, "_seed")
    assert all(c.is_closed for c in dialer.conns)


async def test_an_answer_in_flight_during_the_switch_is_sent_on_the_old_connection() -> None:
    class Slow(FakeConn):
        gate: asyncio.Event | None = None

        async def flush(self, *a: Any, **k: Any) -> None:
            if self.gate is not None:
                await self.gate.wait()
            await super().flush()

    class SlowDialer(Dialer):
        async def __call__(self, access: str, lost: Any, at: relogin.Login | None = None) -> FakeConn:
            await super().__call__(access, lost, at)
            self.conns[-1] = Slow(lost)
            return self.conns[-1]

    dialer = SlowDialer()
    r, _ = await started(dialer)
    try:
        await dialer.conns[0].subs[r.deliver_presence](record(r, 1))
        old = dialer.conns[0]
        assert isinstance(old, Slow)
        old.gate = asyncio.Event()
        answering = asyncio.create_task(r.send_answer("dev", lambda: b"x", "the answer"))
        await until(lambda: bool(old.published))
        login = r.login
        await deliver(r, old, "goals", 2)
        await until(lambda: r.login != login)
        assert not old.is_closed                   # waited for
        old.gate.set()
        assert await answering == "sent"
        await until(lambda: old.is_closed)
        assert [s for s, _ in old.published] == [f"bus.ans.dev.{ANCHOR}"]
    finally:
        await r.aclose()


# --- beside a second reader, and what is under way --------------------------------------


async def test_no_new_login_while_a_second_reader_fills_the_page() -> None:
    dialer = Dialer()
    r, view = await started(dialer)
    forgot: list[bool] = []
    view.fleet.forget = lambda: forgot.append(True)  # type: ignore[method-assign]
    view._next = r                                          # "Try again" is under way
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await asyncio.sleep(0.3)
        assert len(dialer.logins) == 1 and not forgot and r.relogin.wanted
        view._next = None                                   # it failed: the next renewal takes it
        r.early.due.set()
        await until(lambda: r.connects == 2)
        assert dialer.logins[1] is not None and forgot == [True]
    finally:
        view._next = None
        await r.aclose()


async def test_a_new_login_under_way_is_dropped_when_a_second_reader_starts() -> None:
    dialer = Dialer()
    r, view = await started(dialer)
    dialer.hold = asyncio.Event()
    forgot: list[bool] = []
    view.fleet.forget = lambda: forgot.append(True)  # type: ignore[method-assign]
    try:
        login = r.login
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: len(dialer.logins) == 2)
        view._next = r
        dialer.hold.set()
        await until(lambda: len(dialer.conns) == 2 and dialer.conns[1].is_closed)
        assert r.login == login and not forgot and not dialer.conns[0].is_closed and r.relogin.wanted
    finally:
        view._next = None
        await r.aclose()


async def test_the_new_login_waits_for_a_read_under_way() -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        login = r.login
        async with r.read_lock:
            await deliver(r, dialer.conns[0], "presence", 1, 5)
            await until(lambda: len(dialer.conns) == 2)
            await asyncio.sleep(0.2)
            assert r.login == login and not dialer.conns[0].is_closed
        await until(lambda: r.connects == 2)
        assert r.login != login
    finally:
        await r.aclose()


async def test_a_read_names_the_login_in_use_when_its_turn_comes() -> None:
    asked: list[str] = []

    async def post_read(access: str, body: dict[str, Any]) -> homes.Answer:
        asked.append(body["login"])
        return homes.Answer(403, {})

    reader = SimpleNamespace(login="before", read_lock=asyncio.Lock())
    reads = threads.Reads(SETTINGS, SimpleNamespace(post_read=post_read), reader, "sub")  # type: ignore[arg-type]
    async with reader.read_lock:
        reading = asyncio.create_task(reads._run("t", {"login": reader.login}, SimpleNamespace()))  # type: ignore[arg-type]
        await asyncio.sleep(0.05)
        reader.login = "after"
    await reading
    assert asked == ["after"]


async def test_a_new_login_due_does_not_say_the_record_is_missing(monkeypatch) -> None:
    monkeypatch.setattr(nats_read, "RECORD_WAIT_SEC", 30.0)
    dialer = Dialer()
    r, _ = await started(dialer)
    dialer.hold = asyncio.Event()
    try:
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: len(dialer.logins) == 2)
        assert r.state == "waiting: for the login's own record"
    finally:
        await r.aclose()


@pytest.mark.parametrize("since", ["a renewal", "a new login"])
async def test_a_refusal_counts_for_the_connection_it_comes_from(since: str) -> None:
    dialer = Dialer()
    r, _ = await started(dialer)
    try:
        old, subject = dialer.conns[0], r.deliver_trust
        if since == "a renewal":
            r.early.due.set()
        else:
            await deliver(r, old, "presence", 1, 5)
        await until(lambda: r.connects == 2)
        refusal = 'nats: permissions violation for subscription to "{}"'
        assert r._optional_denied(refusal.format(subject), old)
        assert r.own_trust.state() == "reading"
        assert r._optional_denied(refusal.format(r.deliver_trust), dialer.conns[1])
        assert r.own_trust.state() == "unreadable"
    finally:
        await r.aclose()
