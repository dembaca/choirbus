"""The theft notice in the console (RT-6.34, RT-6.43 step 3, the ADR-015 addition of
2026-11-29 "a theft notice stays until its owner confirms it"): the login service's records of
the operator's own anchor in the notices bucket, read strictly, shown only to the login whose
own record gives that anchor; an open copied one stays past the old 24 h + 24 h until its owner
says "Seen" (the record comes back confirmed, in every view of that owner) or its 30 days; one
of another anchor is dropped, counted."""
from __future__ import annotations

import asyncio
import pytest
import json
from typing import Any

from console_server import notices
from console_server.fleet import NOTICE_MAX, Fleet
from console_server.nats_read import View

NOW = 1764061800.0
KEY = "k3x9q2m4n5p6r7s8"
MOVED = "m000000000000001"
LOGIN = "u" + "a" * 55
ALICE = notices.anchor_key("alice~example") or ""


def ack(seq: int, ts: float) -> str:
    return f"$JS.ACK.{notices.STREAM}.console.{seq}.{seq}.{seq}.{int(ts * 1e9)}.0"


def presence_ack(seq: int, ts: float) -> str:
    return f"$JS.ACK.PRESENCE.console.{seq}.{seq}.{seq}.{int(ts * 1e9)}.0"


def record(key: str = KEY, **over: Any) -> bytes:
    rec: dict[str, Any] = {"v": 1, "key": key, "kind": "session", "verdict": "copied",
                           "agent": "agent-b", "iat": int(NOW), "exp": int(NOW + 30 * 86400),
                           "state": "open"}
    rec.update(over)
    return json.dumps(rec).encode()


def moved(**over: Any) -> bytes:
    return record(MOVED, kind="host_key", verdict="moved", iat=int(NOW) + 5,
                  exp=int(NOW) + 5 + 86400, **over)


def subject(owner: str = ALICE, key: str = KEY) -> str:
    return f"$KV.{notices.BUCKET}.{owner}.{key}"


def deliver(f: Fleet, seq: int, body: bytes, owner: str = ALICE, key: str = KEY,
            at: float = NOW, headers: dict[str, str] | None = None, anew: bool = False) -> bool:
    return f.on_notice(subject(owner, key), body, headers, ack(seq, at), "console", anew)


def tick(f: Fleet, seq: int, at: float) -> None:
    """A presence delivery: the server's clock moves on."""
    f.on_delivery("presence.alice.agent-x", b'{"v":1,"status":"online"}', presence_ack(seq, at),
                  "PRESENCE", "console")


def test_the_own_anchors_notice_is_shown_without_the_session_or_the_network() -> None:
    f = Fleet()
    assert deliver(f, 1, record())
    assert deliver(f, 2, moved(), key=MOVED)
    assert f.notices(None) == []  # no own record yet: nothing is "for you"
    rows = f.notices("alice~example")
    assert [(r["verdict"], r["kind"]) for r in rows] == [("moved", "host_key"), ("copied", "session")]
    assert rows[1] == {"id": KEY, "agent": "agent-b", "kind": "session", "verdict": "copied",
                       "at": int(NOW) * 1000, "exp": int(NOW + 30 * 86400) * 1000,
                       "state": "unconfirmed"}
    assert "sid" not in json.dumps(rows) and "network" not in json.dumps(rows)


def test_a_record_is_read_strictly() -> None:
    """Strict: v1, the subject's key, the kind and verdict words, a life within its verdict's,
    a state; a record outside the rules is dropped, counted."""
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    bad = [record(v=2), record(key="zzzzzzzzzzzzzzzz"), record(verdict="stolen"), record(kind="token"),
           record(agent="a b"), record(exp=int(NOW) - 1), record(exp=int(NOW + 31 * 86400)),
           record(verdict="moved"), record(state="seen"), record(confirmed_at=int(NOW)),
           record(state="confirmed"), record(state="confirmed", confirmed_at=int(NOW), confirmed_by="bob"),
           record(sid="x"), b"not json", record(iat=True), record(v=1.0)]
    for i, body in enumerate(bad, 1):
        assert not deliver(f, i, body), body
    n = len(bad)
    # not a notice's subject: another bucket, no hex, no key, an unknown operation
    assert not f.on_notice(f"$KV.BUS_DIRECTORY.{ALICE}.{KEY}", record(), None, ack(n + 1, NOW), "console")
    assert not f.on_notice(f"$KV.{notices.BUCKET}.alice.{KEY}", record(), None, ack(n + 2, NOW), "console")
    assert not f.on_notice(f"$KV.{notices.BUCKET}.{ALICE}.short", record(), None, ack(n + 3, NOW), "console")
    assert not deliver(f, n + 4, record(), headers={"KV-Operation": "ROLLUP"})
    # another stream's ack: not this consumer's delivery, not counted
    assert not f.on_notice(subject(), record(), None, presence_ack(n + 5, NOW), "console")
    assert len(counted) == n + 4 and f.notices("alice~example") == []


def test_another_owners_notice_is_dropped_counted() -> None:
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    deliver(f, 1, record(), owner=notices.anchor_key("bob") or "")
    deliver(f, 2, record("b000000000000002"), key="b000000000000002")
    assert [r["id"] for r in f.notices("alice~example")] == ["b000000000000002"]
    assert len(counted) == 1
    assert f.notices("bob") == []  # dropped, not kept for someone else
    assert not f.notice_open("alice~example", KEY)


def test_an_unconfirmed_notice_survives_the_old_expiry() -> None:
    """The old console showed a notice 24 h and then 24 h as expired; an unconfirmed copied
    one now stays until its 30 days, a moved one keeps its day."""
    f = Fleet()
    deliver(f, 1, record())
    deliver(f, 2, moved(), key=MOVED)
    tick(f, 3, NOW + 49 * 3600)
    rows = f.notices("alice~example")
    assert [r["id"] for r in rows] == [KEY] and rows[0]["state"] == "unconfirmed"
    tick(f, 4, NOW + 29 * 86400)
    assert f.notice_open("alice~example", KEY)
    tick(f, 5, NOW + 30 * 86400)
    assert f.notices("alice~example") == []


def test_a_confirmed_notice_is_gone_in_every_view() -> None:
    """Two browsers of one owner: each login's own consumer delivers the confirmed record,
    and the notice is gone in both."""
    views = [Fleet(), Fleet()]
    for f in views:
        assert deliver(f, 1, record())
        assert f.notice_open("alice~example", KEY)
    confirmed = record(state="confirmed", confirmed_at=int(NOW) + 60, confirmed_by=LOGIN)
    for f in views:
        assert deliver(f, 2, confirmed, at=NOW + 60)
        assert f.notices("alice~example") == []
    # a third, later: the consumer replays the confirmed record, nothing shows
    later = Fleet()
    assert not deliver(later, 1, confirmed, at=NOW + 60)
    assert later.notices("alice~example") == []


def test_a_delete_and_a_replay_are_read() -> None:
    f = Fleet()
    assert deliver(f, 1, record())
    assert len(f.notices("alice~example")) == 1
    assert deliver(f, 2, b"", headers={"KV-Operation": "DEL"})  # dropped at the cap
    assert f.notices("alice~example") == []
    # a consumer made anew replays: what it does not deliver again is gone
    deliver(f, 3, record("c000000000000004"), key="c000000000000004")
    deliver(f, 1, record("c000000000000005"), key="c000000000000005", anew=True)
    assert [r["id"] for r in f.notices("alice~example")] == ["c000000000000005"]


def test_seen_waits_for_the_confirmed_record() -> None:
    """View.confirm_notice: an unknown key sends nothing; an own open one is published and
    answered `confirmed` once the record came back confirmed, else `sent`."""

    class Reader:
        def __init__(self) -> None:
            self.sent: list[str] = []
            self.anchor = "alice~example"

        async def confirm(self, key: str) -> bool:
            self.sent.append(key)
            return True

    async def run() -> None:
        view = View("presence")
        reader = Reader()
        view.reader = reader  # type: ignore[assignment]
        assert await view.confirm_notice(KEY, wait=0.05) == "unknown"
        assert reader.sent == []
        deliver(view.fleet, 1, record())
        assert await view.confirm_notice(KEY, wait=0.05) == "sent"

        async def back() -> None:
            await asyncio.sleep(0.02)
            if deliver(view.fleet, 2, record(state="confirmed", confirmed_at=int(NOW) + 1,
                                             confirmed_by=LOGIN), at=NOW + 1):
                view.fire()

        task = asyncio.create_task(back())
        assert await view.confirm_notice(KEY, wait=2) == "confirmed"
        await task
        assert reader.sent == [KEY, KEY]
        assert await view.confirm_notice(KEY, wait=0.05) == "unknown"

    asyncio.run(run())


def test_the_cap_drops_the_oldest_iat_and_keeps_the_rest() -> None:
    """`NOTICE_MAX` records are kept: the 65th open record drops the one with the oldest
    `iat` — not the first delivered, not the oldest key — and the cap holds there."""
    f = Fleet()
    keys = [f"c{i:015d}" for i in range(NOTICE_MAX + 1)]
    for i, key in enumerate(keys, 1):
        # the first delivered carries the newest iat, a middle one the oldest: the drop
        # must follow the iat, not the delivery order or the key
        iat = int(NOW) + (1000 if i == 1 else -1000 if i == 33 else i)
        assert deliver(f, i, record(key=key, iat=iat, exp=iat + 86400), key=key) is True
    assert len(f._notices) == NOTICE_MAX
    assert set(f._notices) == set(keys) - {keys[32]}     # the oldest iat goes, nothing else
    assert keys[0] in f._notices                          # the first delivered stays
    rows = f.notices("alice~example")
    assert len(rows) == NOTICE_MAX and {r["id"] for r in rows} == set(keys) - {keys[32]}


def test_a_delete_of_a_key_that_is_not_there_changes_nothing() -> None:
    """DEL and PURGE on a key that is not held say False, count nothing and warn nothing;
    only a delete of a held key says True, and PURGE removes like DEL."""
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    assert deliver(f, 1, b"", headers={"KV-Operation": "DEL"}) is False
    assert deliver(f, 2, b"", key=MOVED, headers={"KV-Operation": "PURGE"}) is False
    assert deliver(f, 3, record()) is True                                    # held now
    assert deliver(f, 4, b"", headers={"KV-Operation": "PURGE"}) is True     # PURGE removes like DEL
    assert f.notices("alice~example") == []
    assert deliver(f, 5, b"", headers={"KV-Operation": "DEL"}) is False      # gone again
    assert counted == []


def test_an_expired_record_on_delivery_removes_what_it_names() -> None:
    """A record already past its exp when it is delivered is not kept: it removes the key it
    names — a held record goes with it — and says False when it named nothing. A refusal
    would count, so the empty count also pins that the record itself was read as valid."""
    counted: list[int] = []
    f = Fleet(count=lambda: counted.append(1))
    stale = record(iat=int(NOW) - 100000, exp=int(NOW) - 1)
    assert deliver(f, 1, stale) is False        # valid, past its exp, nothing held under the key
    assert deliver(f, 2, record()) is True      # a fresh one is held under the same key
    assert deliver(f, 3, stale) is True         # the stale one removes it
    assert f.notices("alice~example") == []
    assert counted == []


def test_a_record_over_the_cap_is_refused_before_it_is_read() -> None:
    """RECORD_MAX: over 512 bytes the record is refused whole, whatever else it carries —
    the size check stands before the reading."""
    with pytest.raises(ValueError, match="^record too big$"):
        notices.decode_record(record() + b" " * 512, KEY)
    with pytest.raises(ValueError, match="^record too big$"):
        notices.decode_record(b"x" * 600, KEY)   # too big and not JSON: the size first


def test_a_record_without_the_optional_agent_is_accepted() -> None:
    """`agent` is optional: a record without it decodes with the empty name."""
    body = json.dumps({"v": 1, "key": KEY, "kind": "session", "verdict": "copied",
                       "iat": int(NOW), "exp": int(NOW + 30 * 86400), "state": "open"}).encode()
    got = notices.decode_record(body, KEY)
    assert got.agent == "" and got.state == "open" and got.kind == "session"


def test_a_confirmation_before_the_ask_or_without_a_login_is_refused() -> None:
    """A confirmed record's time must not lie before its iat, and its login must be a login."""
    with pytest.raises(ValueError, match="^a confirmation without its time or login$"):
        notices.decode_record(record(state="confirmed", confirmed_at=int(NOW) - 1, confirmed_by=LOGIN), KEY)
    with pytest.raises(ValueError, match="^a confirmation without its time or login$"):
        notices.decode_record(record(state="confirmed", confirmed_at=int(NOW) + 1, confirmed_by=5), KEY)


def test_a_float_expiry_is_refused() -> None:
    """The times are integers: a float exp is no time."""
    with pytest.raises(ValueError, match="^times$"):
        notices.decode_record(record(exp=float(int(NOW) + 100)), KEY)


def test_the_checks_keep_their_order() -> None:
    """Two faults each: the first check's text is the one raised, as on the wire."""
    cases = [
        (record(v=2, key="zzzzzzzzzzzzzzzz"), "v is not 1"),                  # v before the key
        (record(kind="token", agent="a b"), "kind or verdict"),                # kind/verdict before the agent
        (record(agent="a b", exp=int(NOW) - 1), "agent is not an agent name"),  # agent before the times
        (record(exp=int(NOW) - 1, state="seen"), "times"),                     # times before the state
        (record(state="seen", confirmed_at=int(NOW)), "state"),                # state before the open rule
    ]
    for body, text in cases:
        with pytest.raises(ValueError, match=f"^{text}$"):
            notices.decode_record(body, KEY)


@pytest.mark.parametrize(("body", "text"), [
    (b'{"v": 1}', "not the record's fields"),                                # a required field missing
    (b'["v", "key", "kind", "verdict", "iat", "exp", "state"]',
     "not the record's fields"),                                             # the fields, as a list
    (b"[1, 2]", "not the record's fields"),                                  # no object
    (b'"session"', "not the record's fields"),                               # no object either
    (record(verdict="stolen"), "kind or verdict"),                            # unknown verdict, known kind
    (record(agent=5), "agent is not an agent name"),                          # the agent is no string
    (record(iat=float(int(NOW))), "times"),                                   # a float iat
    (record(exp=int(NOW)), "times"),                                          # iat equal to exp
    (record(confirmed_by=LOGIN), "an open record names a confirmation"),       # an open one with only `by`
    (record(state="confirmed", confirmed_at=float(int(NOW)) + 1.0, confirmed_by=LOGIN),
     "a confirmation without its time or login"),                             # confirmed_at no integer
], ids=["missing-field", "list-of-fields", "array", "string", "unknown-verdict",
        "agent-not-a-string", "float-iat", "iat-equals-exp", "open-with-only-by",
        "float-confirmed-at"])
def test_a_record_outside_the_login_services_shape_is_refused(body: bytes, text: str) -> None:
    """A review's rows, refused today: a required field missing, JSON that is no object, an unknown
    verdict beside a known kind, an `agent` that is not a string, a float `iat`, `iat` equal to
    `exp`, an open record that names only `confirmed_by`, a `confirmed_at` that is no integer —
    each its own refusal, in that order, as the strict decoder reads the login service."""
    with pytest.raises(ValueError, match=f"^{text}$"):
        notices.decode_record(body, KEY)


def test_a_record_of_exactly_the_cap_is_read() -> None:
    """A review's row: `RECORD_MAX` is the most, never one less — a record of exactly 512 bytes is
    read, one byte more is refused whole."""
    body = record()
    exact = body + b" " * (notices.RECORD_MAX - len(body))
    assert len(exact) == notices.RECORD_MAX
    assert notices.decode_record(exact, KEY).key == KEY
    with pytest.raises(ValueError, match="^record too big$"):
        notices.decode_record(exact + b" ", KEY)


def test_a_confirmation_in_the_asks_own_second_is_accepted() -> None:
    """A confirmation may come in the ask's own second: `confirmed_at` equal to `iat` is
    accepted; only a confirmation before the ask is refused."""
    rec = notices.decode_record(
        record(state="confirmed", confirmed_at=int(NOW), confirmed_by=LOGIN), KEY)
    assert rec.state == "confirmed" and rec.iat == int(NOW)
