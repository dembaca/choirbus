"""RT-6.56 step 5b, RT-6.11 step 11 (#1881): the record a host sends people about the answers it refused.

A note and never an answer: it names the ask and the rule of approvals.verify that refused it. Strict, as the
other records, and a record of its own beside `askhint`: an older console drops it whole and loses nothing it had
(its decoder asks for the hint record's four keys and its three hint keys), and this decoder refuses a hint record
in turn.
"""
from __future__ import annotations

import json
import time

import pytest

from choirbus import askhint, askrefused

ASK = "n1:home:77"
THREE = [
    askrefused.Refused(ASK, "card", 1_800_000_000),
    askrefused.Refused("n1:home:78", "signer", 1_800_000_001),
    askrefused.Refused("n1:home:79", "certificate", 1_800_000_002),
]


def _body(**kw: object) -> bytes:
    base: dict[str, object] = {"v": 1, "refused": [{"ask": ASK, "rule": "card", "at": 1_800_000_000}],
                               "iat": 1_800_000_000, "exp": 1_800_000_000 + askrefused.REFUSED_VALID_SEC}
    return json.dumps(base | kw).encode()


def test_the_record_round_trips_and_carries_ask_rule_and_time() -> None:
    """The three words of a note, in order, oldest first; the record's own times a console bounds itself by."""
    data = askrefused.encode(THREE, 1_800_000_010)
    notes, iat, exp = askrefused.decode(data)
    assert notes == THREE and (iat, exp) == (1_800_000_010, 1_800_000_010 + askrefused.REFUSED_VALID_SEC)
    assert json.loads(data)["v"] == 1


def test_it_keeps_the_twenty_newest_notes() -> None:
    many = [askrefused.Refused(f"n1:home:{i}", "card", 1_800_000_000) for i in range(30)]
    notes, _iat, _exp = askrefused.decode(askrefused.encode(many, 1_800_000_010))
    assert len(notes) == askrefused.REFUSED_MAX and notes[-1].ask == "n1:home:29"


@pytest.mark.parametrize("body", [
    _body(v=2),  # another version: a console of this one says nothing of it
    _body(another="key"),  # an unknown key of the record
    _body(refused=[{"ask": ASK, "rule": "chapter", "at": 1}]),  # a rule off the list
    _body(refused=[{"ask": "not an ask", "rule": "card", "at": 1}]),
    _body(refused=[{"ask": ASK, "rule": "card"}]),  # a key missing
    _body(refused=[{"ask": ASK, "rule": "card", "at": -1}]),  # no negative time
    _body(refused=[{"ask": ASK, "rule": "card", "at": True}]),  # a bool is no number
    _body(refused=[{"ask": ASK, "rule": "card", "at": 1}, {"ask": ASK, "rule": "signer", "at": 2}]),  # twice
    _body(refused=[{"ask": ASK, "rule": "card", "at": 1}] * (askrefused.REFUSED_MAX + 1)),  # too many
    _body(exp=1_800_000_000),  # no time at all
    _body(exp=1_800_000_000 + askrefused.REFUSED_VALID_SEC + 1),  # longer than a record may live
    b"not json", b"[]", b"{}",
])
def test_a_record_off_the_form_is_dropped_whole(body: bytes) -> None:
    """Nothing of a record that does not hold is used: a console shows no note rather than half of one."""
    with pytest.raises(askrefused.RefusedError):
        askrefused.decode(body)


def test_the_two_records_do_not_read_each_other() -> None:
    """A record of its own: the hint decoder refuses this one whole, and this decoder a hint record — so an older
    console shows neither a note nor a missing ask."""
    refused = askrefused.encode(THREE, 1_800_000_010)
    hint = askhint.encode([askhint.AskHint(ASK, "+1", 1_800_000_000)], 1_800_000_010)
    with pytest.raises(askrefused.RefusedError):
        askrefused.decode(hint)
    with pytest.raises(askhint.HintError):
        askhint.decode(refused)


def test_the_book_dates_a_note_itself_when_no_time_is_given() -> None:
    """The port hands the answer's own time; a note added without one is dated by the book's clock."""
    book = askrefused.RefusedBook(clock=lambda: 1_800_000_000.9)
    book.add(ASK, "card")
    now = int(time.time())
    assert book.items()[0].at in (1_800_000_000, now)  # the injected clock, or a book on the real one
    assert book.items()[0].rule == "card"
