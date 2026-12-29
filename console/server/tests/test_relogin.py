"""A new login after missing deliveries (#1491, RT-6.43 step 4): a gap in a consumer's delivery
numbers makes the reader sign in once more with a new key, at most once in 15 minutes."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from console_server import early, nats_read, notices, relogin
from console_server.dedupe import Dedupe
from console_server.nats_read import PersonReader
from test_person import FakeConn, ack, online, reader_with, record, until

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


def test_no_gap_without_a_predecessor_for_repeats_or_in_a_new_run() -> None:
    d = Dedupe()
    d.join(1)
    read(d, 1, (10, 7), (11, 8), (11, 8))       # the first number read has none before it
    d.join(2)
    read(d, 2, (11, 8))
    assert not d.gap
    read(d, 2, (20, 12))
    assert d.gap
    read(d, 2, (20, 1), (21, 2))                # made anew: what was missing is delivered again
    assert not d.gap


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


async def started(dialer: Dialer, limit: early.Limit | None = None, *, member: bool = False):
    async def renew(refresh: str):
        from console_server import auth
        return auth.Tokens("fresh", refresh)

    r, view = reader_with(dialer, renew=renew, member=member)
    r.dial = dialer  # type: ignore[method-assign,assignment]
    r.relogin.limit = limit or early.Limit(gap=0.001, burst=100)
    r.start()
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
        assert set(dialer.conns[1].subs) == {f"deliver.person.{r.login}.{s}" for s in SUBJECTS}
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
async def test_a_new_key_refused_keeps_the_one_in_use_and_the_session(outcome: str) -> None:
    dialer = Dialer(outcome)
    r, view = await started(dialer)
    ended: list[bool] = []
    r._on_end = lambda: ended.append(True)
    try:
        key, login = r._key, r.login
        r.credential_exp = 0                                # past what a refusal is retried for
        await deliver(r, dialer.conns[0], "presence", 1, 5)
        await until(lambda: len(dialer.logins) >= 3 and r.connects == 2)
        assert r.login == login and r._key is key and r.running and not ended
        assert dialer.logins[1] is not None and dialer.logins[1].key is None
        assert dialer.logins[2] is None and r.relogin.wanted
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
