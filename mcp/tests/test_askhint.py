"""RT-6.11 step 11 (#1265): the host notes an unsigned answer it dropped as a hint record on its own
subject. A note for people: the record names the ask, the emoji and the time, never decides whether
an ask is answered, and the ask record, whose decoder is strict, is not touched."""
from __future__ import annotations

import json
import types
from typing import Any

import pytest
from test_trust import Pins, _ask, _pin, pins  # noqa: F401 — the fixture

from choirbus import askhint, gate, server
from choirbus.askhint import AskHint, HintBook, HintError

ASK = "n1:home:42"
MM = "a" * 26


def test_a_hint_record_round_trips_and_is_strict() -> None:
    body = askhint.encode([AskHint(ASK, "+1", 100), AskHint(MM, "", 200)], 1000)
    assert askhint.decode(body) == ([AskHint(ASK, "+1", 100), AskHint(MM, "", 200)], 1000, 1000 + askhint.HINT_VALID_SEC)
    good = json.loads(body)
    for bad in (
        {**good, "more": 0},                                      # an unknown key
        {k: v for k, v in good.items() if k != "iat"},            # a missing one
        {**good, "v": 2},
        {**good, "exp": good["iat"] + askhint.HINT_VALID_SEC + 1},
        {**good, "hints": [{"ask": ASK, "emoji": "+1", "at": 1, "who": "x"}]},   # a name is no part of it
        {**good, "hints": [{"ask": "no id", "emoji": "+1", "at": 1}]},
        {**good, "hints": [{"ask": ASK, "emoji": "+1 ", "at": 1}]},
        {**good, "hints": [{"ask": ASK, "emoji": "+1", "at": 1}, {"ask": ASK, "emoji": "", "at": 2}]},  # a repeat
        {**good, "hints": [{"ask": ASK, "emoji": "+1", "at": -1}]},
    ):
        with pytest.raises(HintError):
            askhint.decode(json.dumps(bad).encode())
    with pytest.raises(HintError):
        askhint.decode(b"not json")


def test_the_book_keeps_the_newest_hint_per_ask_and_drops_old_ones() -> None:
    now = [10_000_000.0]
    book = HintBook(lambda: now[0])
    seen: list[int] = []
    book.on_change = lambda: seen.append(1)
    book.add(ASK, "+1")
    book.add(MM, "")
    book.add(ASK, "-1")   # the same ask again: the newer one stands, and moves to the end
    book.add("not an id", "+1")
    book.add(ASK, "not an emoji!")
    assert [(h.ask, h.emoji) for h in book.items()] == [(MM, ""), (ASK, "-1")]
    assert len(seen) == 3
    now[0] += askhint.HINT_KEEP_SEC + 1
    assert book.items() == []


def test_the_book_holds_at_most_hint_max_hints() -> None:
    book = HintBook(lambda: 5.0)
    for n in range(askhint.HINT_MAX + 5):
        book.add(f"n1:home:{n}", "+1", 5)
    assert [h.ask for h in book.items()][0] == "n1:home:5" and len(book.items()) == askhint.HINT_MAX


def test_an_unsigned_answer_the_host_drops_makes_a_hint_and_nothing_else_does(
        pins: Pins,  # noqa: F811 — the fixture of test_trust
) -> None:
    pins(_pin())
    _ask("bot1", ASK)
    askhint.BOOK.clear()
    plain: dict[str, Any] = {"kind": "reaction", "answer": "no", "emoji": "-1", "post": {"id": "r2", "root_id": ASK}}
    server._mark_unsigned("bot1", ASK, gate.TRUSTED, "reaction", plain)   # a plain 👎 approves nothing: no hint
    assert askhint.BOOK.items() == []
    item: dict[str, Any] = {"kind": "reaction", "answer": "yes", "emoji": "+1", "post": {"id": "r1", "root_id": ASK}}
    server._mark_unsigned("bot1", ASK, gate.TRUSTED, "reaction", item)
    assert item["unsigned"] is True and [(h.ask, h.emoji) for h in askhint.BOOK.items()] == [(ASK, "+1")]
    other: dict[str, Any] = {"kind": "reaction", "answer": "yes", "emoji": "+1", "post": {"id": "r3", "root_id": ASK}}
    server._mark_unsigned("bot1", ASK, gate.OTHER, "reaction", other)
    assert len(askhint.BOOK.items()) == 1   # a stranger's answer makes none
    askhint.BOOK.clear()


async def test_the_bus_publishes_the_hint_record_only_after_a_hint() -> None:
    from choirbus import natsbus
    bus = natsbus.NatsBus.__new__(natsbus.NatsBus)
    bus._hint_sent, bus._hint_sent_at = None, 0.0
    bus._iat = lambda: 1000   # type: ignore[method-assign]
    sent: list[tuple[str, bytes]] = []

    async def publish(subject: str, body: bytes) -> None:
        sent.append((subject, body))

    bus._publish = publish   # type: ignore[method-assign]
    bus._s = types.SimpleNamespace(presence="presence", home="home")   # type: ignore[assignment]
    bus._name = "agent-x"
    book = HintBook(lambda: 1000.0)
    bus.hint_source = book.items
    assert await bus.publish_hints() is False and sent == []            # never a hint: no record, no subject
    book.add(ASK, "+1", 1000)
    assert await bus.publish_hints() is True
    assert sent[0][0] == "presence.askhint.home.agent-x" and askhint.decode(sent[0][1])[0] == [AskHint(ASK, "+1", 1000)]
    assert await bus.publish_hints() is False                           # nothing changed, not yet due
    book.clear()
    assert await bus.publish_hints() is True and askhint.decode(sent[1][1])[0] == []   # it replaces the old record
    assert await bus.publish_hints() is False


def test_the_ask_record_is_untouched_by_a_hint() -> None:
    """The row for older readers: a hint never enters the ask record, whose decoder is strict, so a
    console or host before 0.131.0 reads every ask of a host that has dropped an unsigned answer."""
    from choirbus import natsbus
    askhint.BOOK.add(ASK, "+1")
    body = natsbus.encode_ask_record((natsbus.OpenAsk(mm=ASK, kind="approval", human=natsbus.NO_OWNER, title="t", asked=1),),
                                     1000, home="home")
    assert b"hint" not in body and b"unsigned" not in body
    assert natsbus.decode_ask_record(body, home="home").asks[0].mm == ASK
    askhint.BOOK.clear()
