"""The person's own signed settings, read back over the session's own reader (#1595, RT-6.52 step 10d): the count that
says whether everything came, a consumer made anew, the bounds, and `GET /v1/trust/own` with its "Try again"."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from types import SimpleNamespace
from typing import Any
from unittest import mock

import httpx
import pytest

from choirbus import pinning, signedobj
from console_server import nats_read, owntrust
from console_server.app import Console
from console_server.auth import AuthError, Refused
from console_server.nats_read import PersonReader
from console_server.owntrust import OwnTrust
from test_http import get
from test_person import Dialer, console, logged_in, other_connection, reader_with, record, until  # noqa: F401

ME = "ann~k"


def beat(n: int) -> SimpleNamespace:
    return SimpleNamespace(subject="deliver", data=b"", reply="", headers={
        "Status": "100", "Description": "Idle Heartbeat", "Nats-Last-Consumer": str(n), "Nats-Last-Stream": "9"})


def rec(cseq: int, sseq: int | None = None, home: str = "dev", who: str = ME, body: bytes | None = None,
        subject: str | None = None) -> SimpleNamespace:
    sseq = cseq if sseq is None else sseq
    return SimpleNamespace(subject=subject or f"trust.{home}.{who}", data=body or f"raw-{sseq}".encode(), headers=None,
                           reply=f"$JS.ACK.TRUST.own_trust.1.{sseq}.{cseq}.1.0")


def feed(t: OwnTrust, *msgs: SimpleNamespace, conn: int = 1, now: float = 1.0) -> None:
    for m in msgs:
        t.take(m.subject, m.data, m.headers, m.reply, conn, now)


def joined() -> OwnTrust:
    t = OwnTrust("trust", 0.0)
    t.join(1, 0.0)
    return t


def got(t: OwnTrust, anchor: str = ME) -> list[tuple[str, str]]:
    return [(r["home"], base64.urlsafe_b64decode(r["envelope"] + "==").decode()) for r in t.records(anchor)]


def test_complete_once_a_heartbeat_names_what_came() -> None:
    t = joined()
    assert t.state(1.0) == "reading"
    feed(t, rec(1), rec(2, 7, "ops"))
    assert t.state(1.0) == "reading"
    feed(t, beat(2))
    assert t.state(1.0) == "complete" and got(t) == [("dev", "raw-1"), ("ops", "raw-7")]
    feed(t, rec(3, 8))                      # a record sent later goes through
    assert t.state(1.0) == "complete" and got(t)[-1] == ("dev", "raw-8")


def test_nothing_sent_is_complete_with_a_heartbeat_of_none() -> None:
    t = joined()
    feed(t, beat(0))
    assert t.state(1.0) == "complete" and got(t) == [] and not t.gap


def test_silence_is_no_empty_reading_and_a_late_heartbeat_ends_it() -> None:
    t = joined()
    assert [t.state(at) for at in (14.9, 15.0)] == ["reading", "unreadable"] and not t.gap
    t.wait_again(20.0)
    assert [t.state(at) for at in (34.9, 35.0)] == ["reading", "unreadable"]
    feed(t, beat(0), now=40.0)
    assert t.state(40.0) == "complete"


def test_a_hole_is_a_gap() -> None:
    t = joined()
    feed(t, rec(1), rec(3), beat(3))
    assert t.gap and t.state(1.0) == "reading" and t.state(15.0) == "unreadable"
    late = joined()
    feed(late, rec(1), beat(1), now=1.0)
    feed(late, beat(2), now=50.0)           # one lost on the way after all was complete
    assert late.gap and late.state(51.0) == "reading" and late.state(65.0) == "unreadable"


def test_a_message_that_is_dropped_still_came() -> None:
    t = joined()
    feed(t, rec(1), rec(2, subject="other.dev.ann~k"), rec(3, subject="trust.in.dev.ann~k"),
         rec(4, subject="trust.No.ann~k"), rec(5, who="bob~k"), beat(5))
    assert t.state(1.0) == "complete" and got(t) == [("dev", "raw-1")]


def test_two_connections_of_a_renewal_count_each_record_once() -> None:
    t = joined()
    feed(t, rec(1), rec(2), beat(2), now=99.0)
    t.join(2, 100.0)
    assert t.state(101.0) == "complete"     # a renewal hides nothing
    feed(t, rec(4), conn=2, now=101.0)      # the new connection is ahead of the old one
    feed(t, rec(3), rec(4), beat(4), conn=1, now=101.0)
    feed(t, beat(4), conn=2, now=101.0)
    assert t.state(101.0) == "complete" and not t.gap
    assert [raw for _h, raw in got(t)] == ["raw-1", "raw-2", "raw-3", "raw-4"]
    feed(t, beat(4), conn=1, now=102.0)     # a heartbeat the old one brings late
    assert t.state(102.0) == "complete"


def test_a_connection_without_heartbeats_ends_a_complete_reading() -> None:
    """An older login service again, or a consumer it could not keep: the records may be old by now."""
    t = joined()
    feed(t, beat(0), now=99.0)
    t.join(2, 100.0)
    assert t.state(114.0) == "complete" and t.state(115.0) == "unreadable"


def test_heartbeats_that_stop_end_a_complete_reading_on_a_standing_connection() -> None:
    """The consumer is gone and the connection stands: what was read may be old by now."""
    t = joined()
    feed(t, rec(1), beat(1), now=1.0)
    feed(t, beat(1), now=6.0)
    assert [t.state(at) for at in (20.9, 21.0)] == ["complete", "unreadable"] and not t.gap
    t.wait_again(30.0)
    assert [t.state(at) for at in (44.9, 45.0)] == ["reading", "unreadable"]
    feed(t, beat(1), now=50.0)
    assert t.state(50.0) == "complete" and got(t) == [("dev", "raw-1")]


def test_a_delivery_is_a_sign_of_life_too() -> None:
    """A consumer that delivers sends no idle heartbeat meanwhile."""
    t = joined()
    feed(t, beat(0), now=1.0)
    feed(t, rec(1), now=14.0)
    assert [t.state(at) for at in (28.9, 29.0)] == ["complete", "unreadable"]


def test_a_renewal_after_silence_waits_anew_and_carries_nothing() -> None:
    t = joined()
    feed(t, beat(0), now=1.0)
    t.join(2, 100.0)
    assert [t.state(at) for at in (100.0, 114.9, 115.0)] == ["reading", "reading", "unreadable"]


def test_a_late_repeat_past_the_remembered_deliveries_is_no_gap() -> None:
    """`Dedupe` remembers 512: a new connection may read later what the old one read long before."""
    t = joined()
    feed(t, rec(1), beat(1))
    t.join(2, 2.0)
    feed(t, rec(2), rec(3), beat(3), conn=1, now=2.0)
    t._order._seen.clear()
    t._order._seen_set.clear()
    feed(t, rec(2), rec(3), beat(3), conn=2, now=3.0)
    assert t.state(3.0) == "complete" and not t.gap and len(got(t)) == 3


@pytest.mark.parametrize("conn", [1, 2])
def test_a_consumer_made_anew_starts_over(conn: int) -> None:
    """The numbers begin at 1 again: the old list is gone and nothing is complete until a heartbeat matches."""
    t = joined()
    feed(t, rec(1), rec(2), rec(3, 5), beat(3))
    if conn == 2:
        t.join(2, 100.0)
        feed(t, beat(3), conn=2, now=100.0)
    feed(t, rec(1, 2), conn=conn, now=101.0)
    assert t.state(101.0) == "reading" and not t.gap and got(t) == [("dev", "raw-2")]
    feed(t, rec(2, 5), beat(2), conn=conn, now=101.0)
    assert t.state(101.0) == "complete" and [raw for _h, raw in got(t)] == ["raw-2", "raw-5"]


def test_a_consumer_made_anew_at_a_renewal_reaches_both_connections() -> None:
    t = joined()
    feed(t, rec(1), rec(2), beat(2))
    t.join(2, 100.0)
    feed(t, rec(1), rec(2), beat(2), conn=1, now=101.0)
    feed(t, rec(1), rec(2), beat(2), conn=2, now=101.0)
    feed(t, rec(3), beat(3), conn=2, now=102.0)
    assert t.state(102.0) == "complete" and len(got(t)) == 3


def test_a_lower_heartbeat_is_a_consumer_made_anew_that_has_nothing() -> None:
    t = joined()
    feed(t, rec(1), rec(2), beat(2), beat(0), now=1.0)
    assert t.state(1.0) == "complete" and got(t) == []
    # over a renewal's overlap, where the old connection finds it and the new one still has the old number
    t = joined()
    feed(t, rec(1), rec(2), beat(2))
    t.join(2, 100.0)
    feed(t, beat(0), conn=1, now=101.0)
    feed(t, beat(2), conn=2, now=101.0)
    assert got(t) == []
    feed(t, beat(0), conn=2, now=106.0)
    assert t.state(106.0) == "complete" and got(t) == []


def test_records_without_the_logins_own_record_are_unreadable_after_the_wait() -> None:
    t = joined()
    feed(t, rec(1), beat(1), now=5.0)
    assert [t.state_for(ME, 5.0), t.state_for(None, 5.0)] == ["complete", "reading"]
    feed(t, beat(1), now=15.0)
    assert [t.state_for(None, at) for at in (19.9, 20.0)] == ["reading", "unreadable"]
    t.join(2, 20.0)                         # a renewal gives it no further time
    feed(t, beat(1), conn=2, now=21.0)
    assert [t.state_for(None, 21.0), t.state_for(ME, 21.0)] == ["unreadable", "complete"]
    feed(t, beat(0), conn=2, now=22.0)      # nor does a consumer made anew
    assert [t.state_for(None, 22.0), t.state_for(ME, 22.0)] == ["unreadable", "complete"]


def test_a_reading_that_is_not_complete_says_so_whether_the_own_record_came_or_not() -> None:
    t = joined()
    assert [t.state_for(None, at) for at in (14.9, 15.0)] == ["reading", "unreadable"]


def test_a_refused_subscription_cannot_be_read_until_a_heartbeat_comes() -> None:
    t = joined()
    t.deny(1)
    assert t.state(1.0) == "unreadable" and not t.gap
    t.join(2, 600.0)
    feed(t, beat(0), conn=2, now=601.0)
    assert t.state(601.0) == "complete"


def test_the_newest_of_a_home_are_kept_and_all_are_counted() -> None:
    t = joined()
    feed(t, *(rec(i) for i in range(1, 41)), beat(40))
    assert t.state(1.0) == "complete"
    assert [raw for _h, raw in got(t)] == [f"raw-{i}" for i in range(9, 41)]


def test_past_the_bounds_nothing_is_kept_or_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(owntrust, "RECORDS_MAX", 3)
    t = joined()
    feed(t, *(rec(i, home=f"h{i}") for i in range(1, 5)), beat(4))
    assert t.state(1.0) == "unreadable" and got(t) == [] and not t.gap
    monkeypatch.setattr(owntrust, "RECORDS_MAX", 100)
    monkeypatch.setattr(owntrust, "BYTES_MAX", 10)
    t = joined()
    feed(t, rec(1, body=b"x" * 11), beat(1))
    assert t.state(1.0) == "unreadable" and got(t) == []


def test_other_status_messages_and_unreadable_numbers_say_nothing() -> None:
    t = joined()
    for headers in ({"Status": "409"}, {"Status": "100"}, {"Status": "100", "Nats-Last-Consumer": "-1"}):
        t.take("deliver", b"", headers, "", 1, 1.0)
    assert t.state(1.0) == "reading" and t.state(15.0) == "unreadable"


def test_a_reader_is_replaced_twice_in_a_quarter_of_an_hour() -> None:
    r = owntrust.Replaced()
    assert [r.allowed(at) for at in (0.0, 10.0, 20.0, 899.0, 900.0, 901.0)] == [True, True, False, False, True, False]


async def test_the_reader_keeps_the_records_over_its_renewal_and_logs_none(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    dialer = Dialer()
    r, view = reader_with(dialer, renew=None)
    r.start()
    try:
        await until(lambda: r.state.startswith("waiting"))
        first = dialer.conns[0]
        await first.subs[r.deliver_trust](rec(1, body=b"SECRET-CONTENT"))
        await first.subs[r.deliver_trust](beat(1))
        assert view.own_trust() == {"state": "reading", "records": []}   # whose they are is not known yet
        await first.subs[r.deliver_presence](record(r, 1))
        assert view.own_trust()["state"] == "complete" and len(view.own_trust()["records"]) == 1
        second = await other_connection(r)
        await second.subs[r.deliver_trust](beat(1))
        assert len(view.own_trust()["records"]) == 1
        assert r._optional_denied(f'nats: permissions violation for subscription to "{r.deliver_trust}"', second)
        assert view.own_trust() == {"state": "unreadable", "records": []}
    finally:
        await r.aclose()
    assert view.own_trust()["state"] == "unreadable"
    assert "SECRET-CONTENT" not in caplog.text and "U0VDUkVU" not in caplog.text


async def own(c: Console, cookie: str | None) -> tuple[int, Any]:
    status, headers, body = await get(c, "/v1/trust/own?anchor=bob~k&login=x", cookie=cookie)
    assert headers["cache-control"] == "no-store"
    return status, json.loads(body)


async def retry(c: Console, cookie: str | None, origin: str = "http://127.0.0.1:8747") -> tuple[int, Any]:
    head = {":method": "POST", "origin": origin, **({"cookie": cookie} if cookie else {})}
    answer = await c.handle("/v1/trust/own/retry", {}, head)
    return answer.status, json.loads(answer.body)   # type: ignore[union-attr]


async def test_a_session_reads_its_own_persons_records_only(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    a, b = await logged_in(console, dialer), await logged_in(console, dialer)
    readers = [console.sessions.view(x.split("=", 1)[1]).reader for x in (a, b)]
    await dialer.conns[0].subs[readers[0].deliver_trust](rec(1))
    for conn, r, n in zip(dialer.conns, readers, (1, 0), strict=True):
        await conn.subs[r.deliver_trust](beat(n))
    assert (await own(console, a))[1] == {
        "state": "complete", "records": [{"home": "dev", "envelope": base64.b64encode(b"raw-1").decode().rstrip("=")}]}
    assert (await own(console, b))[1] == {"state": "complete", "records": []}
    assert (await own(console, None))[0] == 401


async def test_a_mandate_record_is_handed_back_as_it_was_signed(console: Console) -> None:  # noqa: F811
    """The dialog before a passkey is removed reads it (#1383, #1768): the bytes are the ones the page judges, for an
    end too."""
    def raw(coordinator: str) -> bytes:
        obj = {"v": 1, "kind": "mandate", "signer": "ann.k", "signer_key": "AAAA", "home": "dev", "coordinator": coordinator,
               "note": "", "until": 2_000_000, "iat": 1_000_000, "exp": 1_000_600, "nonce": signedobj.b64u(bytes(16))}
        proof = dict.fromkeys(("authenticator_data", "client_data_json", "signature"), "AAAA")
        return pinning.make_envelope(obj, {"assertion": proof})
    dialer, sent = Dialer(), [raw("web"), raw("")]
    cookie = await logged_in(console, dialer)
    reader = console.sessions.view(cookie.split("=", 1)[1]).reader
    for n, body in enumerate(sent, 1):
        await dialer.conns[0].subs[reader.deliver_trust](rec(n, body=body))
    await dialer.conns[0].subs[reader.deliver_trust](beat(2))
    answer = (await own(console, cookie))[1]
    came = [base64.b64decode(r["envelope"] + "=" * (-len(r["envelope"]) % 4), altchars=b"-_") for r in answer["records"]]
    assert answer["state"] == "complete" and came == sent
    assert [pinning.parse_envelope(c).obj["coordinator"] for c in came] == ["web", ""]


async def test_try_again_is_the_pages_own_and_only_waits_without_a_gap(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    assert (await retry(console, cookie, "https://evil.example.org"))[0] == 403
    assert (await retry(console, None))[0] == 401
    assert (await get(console, "/v1/trust/own/retry", cookie=cookie))[0] == 405
    view = console.sessions.view(cookie.split("=", 1)[1])
    reader = view.reader
    view.own_trust()
    reader.own_trust._since -= 20
    assert (await own(console, cookie))[1]["state"] == "unreadable"
    for _ in range(5):                      # waiting anew is no login, so nothing limits it
        assert await retry(console, cookie) == (200, {"did": "waiting"})
    assert (await own(console, cookie))[1]["state"] == "reading"
    assert view.reader is reader and len(dialer.conns) == 1


async def replace(c: Console, cookie: str, dialer: Dialer, *, answers: bool = True) -> str:
    """"Try again" with a gap; the new reader's own record comes, or not."""
    view = c.sessions.view(cookie.split("=", 1)[1])
    n = len(dialer.tokens)
    with mock.patch.object(PersonReader, "dial", lambda self, *a: dialer(self, *a)), \
            mock.patch.object(nats_read, "REPLACE_WAIT_SEC", 0.3), \
            mock.patch.object(view.keys, "access", mock.AsyncMock(return_value="fresh")):
        job = asyncio.create_task(retry(c, cookie))
        if answers:
            await until(lambda: view._next is not None and view._next.connects == 1 or job.done())
            if view._next is not None:
                assert view.own_trust()["state"] == "reading" and len(dialer.tokens) == n + 1
                await dialer.conns[-1].subs[view._next.deliver_presence](record(view._next, 1))
        return (await job)[1]["did"]


async def gap(view: Any, conn: Any) -> None:
    await conn.subs[view.reader.deliver_trust](beat(2))
    assert view.reader.own_trust.gap and await view.own_trust_retry() == "waiting"   # the 15 s are not over
    view.reader.own_trust._since -= 20
    assert view.own_trust()["state"] == "unreadable"


async def test_with_a_gap_a_new_login_reads_from_the_start_at_most_twice(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    first = view.reader
    for _ in range(2):
        old = view.reader
        await gap(view, dialer.conns[-1])
        assert await replace(console, cookie, dialer) == "replaced"
        assert view.reader is not old and view.reader.public_key != old.public_key
        await until(lambda: not old.running)  # noqa: B023
        assert not old.holds_secrets and view.anchor() == ME and view.reader.state == "reading"
    await gap(view, dialer.conns[-1])
    kept = view.reader
    assert await replace(console, cookie, dialer) == "later" and view.reader is kept
    assert console.sessions.view(cookie.split("=", 1)[1]) is view and view.reader._on_end is first._on_end
    assert len(dialer.tokens) == 3


async def anchorless(console: Console, dialer: Dialer) -> tuple[str, Any]:  # noqa: F811
    """A session whose reader got every record but the login's own, 15 s ago."""
    cookie = await logged_in(console, dialer, send_record=False)
    view = console.sessions.view(cookie.split("=", 1)[1])
    for m in (rec(1), beat(1)):
        await dialer.conns[-1].subs[view.reader.deliver_trust](m)
    assert view.own_trust() == {"state": "reading", "records": []} and await view.own_trust_retry() == "waiting"
    view.reader.own_trust._first_beat -= 20
    assert view.own_trust() == {"state": "unreadable", "records": []}
    return cookie, view


async def test_the_own_record_that_comes_late_makes_the_reading_complete(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    _cookie, view = await anchorless(console, dialer)
    await dialer.conns[-1].subs[view.reader.deliver_presence](record(view.reader, 1))
    assert view.own_trust()["state"] == "complete" and len(view.own_trust()["records"]) == 1


async def test_without_the_own_record_try_again_logs_in_anew_within_the_same_limit(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    cookie, view = await anchorless(console, dialer)
    old = view.reader
    assert await replace(console, cookie, dialer) == "replaced"
    assert view.reader is not old and view.anchor() == ME and len(dialer.tokens) == 2
    for m in (rec(1), beat(1)):
        await dialer.conns[-1].subs[view.reader.deliver_trust](m)
    assert view.own_trust()["state"] == "complete" and len(view.own_trust()["records"]) == 1
    assert view._replaced.allowed() and not view._replaced.allowed()   # one of the two was used


async def test_without_the_own_record_a_try_past_the_limit_keeps_the_reader(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    cookie, view = await anchorless(console, dialer)
    old = view.reader
    for did in ("failed", "failed", "later"):   # the new login gets no record either
        assert await replace(console, cookie, dialer, answers=False) == did
        assert view.reader is old and view.own_trust()["state"] == "unreadable"
    assert len(dialer.tokens) == 3


@pytest.mark.parametrize("outcome", ["authz", "down", "silent"])
async def test_a_replacement_that_fails_leaves_the_reader_and_the_session(console: Console, outcome: str) -> None:  # noqa: F811
    """A refused login (the person has 8 already) is tried once: a refusal counts against the console's address."""
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    old = view.reader
    await gap(view, dialer.conns[0])
    dialer.script = ["ok" if outcome == "silent" else outcome]
    assert await replace(console, cookie, dialer, answers=False) == "failed"
    assert view.reader is old and old.running and old.state == "reading" and len(dialer.tokens) == 2
    assert view._next is None and console.sessions.view(cookie.split("=", 1)[1]) is view
    assert not dialer.conns[0].is_closed


@pytest.mark.parametrize("error", [Refused("no"), AuthError("down"), httpx.ConnectError("gone")])
async def test_without_an_access_token_try_again_fails_and_costs_no_replacement(console: Console, error: Exception) -> None:  # noqa: F811
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    await gap(view, dialer.conns[0])
    with mock.patch.object(view.keys, "access", mock.AsyncMock(side_effect=error)):
        for _ in range(3):
            assert await retry(console, cookie) == (200, {"did": "failed"})
    assert not view._replacing and len(dialer.tokens) == 1
    assert await replace(console, cookie, dialer) == "replaced"


async def test_a_fault_of_the_console_itself_is_no_failed_try(console: Console) -> None:  # noqa: F811
    """Only a refusal and an unreachable realm are `failed`; anything else shows, and the next try is free."""
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    await gap(view, dialer.conns[0])
    with mock.patch.object(view.keys, "access", mock.AsyncMock(side_effect=RuntimeError("a bug"))), pytest.raises(RuntimeError):
        await view.own_trust_retry()
    assert not view._replacing


async def test_a_logout_while_the_access_token_is_fetched_starts_no_reader(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    await gap(view, dialer.conns[0])
    asked = asyncio.Event()

    async def access() -> str:
        await asked.wait()
        return "fresh"

    with mock.patch.object(PersonReader, "start") as start, mock.patch.object(view.keys, "access", access):
        job = asyncio.create_task(view.own_trust_retry())
        await asyncio.sleep(0)
        console.sessions.drop(cookie.split("=", 1)[1])
        asked.set()
        assert await job == "failed"
    start.assert_not_called()
    assert view._next is None


async def test_two_retries_at_once_start_one_reader(console: Console) -> None:  # noqa: F811
    """The access token may take a while: a second click or tab in that time starts no second login."""
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    await gap(view, dialer.conns[0])
    asked = asyncio.Event()

    async def access() -> str:
        await asked.wait()
        return "fresh"

    dialer.script = ["down"]
    with mock.patch.object(PersonReader, "dial", lambda self, *a: dialer(self, *a)), \
            mock.patch.object(view.keys, "access", access):
        first = asyncio.create_task(view.own_trust_retry())
        await asyncio.sleep(0)
        assert view.own_trust()["state"] == "reading"
        second = asyncio.create_task(view.own_trust_retry())
        await asyncio.sleep(0)
        asked.set()
        assert await asyncio.gather(first, second) == ["failed", "waiting"]
    assert len(dialer.tokens) == 2 and view.own_trust()["state"] == "unreadable"


async def test_a_logout_during_the_replacement_stops_both(console: Console) -> None:  # noqa: F811
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.view(cookie.split("=", 1)[1])
    old = view.reader
    await gap(view, dialer.conns[0])
    with mock.patch.object(PersonReader, "dial", lambda self, *a: dialer(self, *a)), \
            mock.patch.object(view.keys, "access", mock.AsyncMock(return_value="fresh")):
        job = asyncio.create_task(view.own_trust_retry())
        await until(lambda: view._next is not None and view._next.connects == 1)
        new = view._next
        console.sessions.drop(cookie.split("=", 1)[1])
        assert await job == "failed"
    await until(lambda: not old.running and not new.running)
    assert not old.holds_secrets and not new.holds_secrets
