"""RT-6.56 step 5b, RT-6.11 step 11 (#1881): the record a host sends people about the answers it refused.

A note and never an answer: it names the ask, the rule of approvals.verify that refused it, and the person whose
answer it was. Strict, as the other records, and a record of its own beside `askhint`: an older console drops it
whole and loses nothing it had (its decoder asks for the hint record's keys and its three hint keys), and this
decoder refuses a hint record in turn. A rule this release does not tell is read and passed on — the app shows
nothing for it — so one more rule in a newer host hides no note.
"""
from __future__ import annotations

import json
import time

import pytest

from choirbus import askhint, askrefused

ASK = "n1:home:77"
WHO = "dembaca"
THREE = [
    askrefused.Refused(ASK, "card", 1_800_000_000, WHO),
    askrefused.Refused("n1:home:78", "signer", 1_800_000_001, WHO),
    askrefused.Refused("n1:home:79", "certificate", 1_800_000_002, "carol"),
]


def _note(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {"ask": ASK, "rule": "card", "at": 1_800_000_000, "who": WHO}
    return base | kw


def _body(**kw: object) -> bytes:
    base: dict[str, object] = {"v": 1, "refused": [_note()], "iat": 1_800_000_000,
                               "exp": 1_800_000_000 + askrefused.REFUSED_VALID_SEC}
    return json.dumps(base | kw).encode()


def test_the_record_round_trips_and_carries_ask_rule_time_and_person() -> None:
    """The four words of a note, in order, oldest first; the record's own times a console bounds itself by."""
    data = askrefused.encode(THREE, 1_800_000_010)
    notes, iat, exp = askrefused.decode(data)
    assert notes == THREE and (iat, exp) == (1_800_000_010, 1_800_000_010 + askrefused.REFUSED_VALID_SEC)
    assert json.loads(data)["v"] == 1


def test_it_keeps_the_twenty_newest_notes() -> None:
    many = [askrefused.Refused(f"n1:home:{i}", "card", 1_800_000_000, WHO) for i in range(30)]
    notes, _iat, _exp = askrefused.decode(askrefused.encode(many, 1_800_000_010))
    assert len(notes) == askrefused.REFUSED_MAX and notes[-1].ask == "n1:home:29"


def test_a_rule_a_newer_host_tells_is_read_and_passed_on() -> None:
    """#1881, 7dw7's third point: a record is not dropped for a rule this release does not know — the port never
    writes one (`RULES`), a newer host may, and the app shows nothing for it rather than hiding the other notes."""
    notes, _iat, _exp = askrefused.decode(_body(refused=[_note(rule="mood")]))
    assert [(n.ask, n.rule, n.who) for n in notes] == [(ASK, "mood", WHO)]
    assert "mood" not in askrefused.RULES  # the record says one thing, this release tells another


def test_one_ask_may_carry_a_note_per_person() -> None:
    """Two approvers, two refused answers: the note is theirs, and the console shows it to that one alone."""
    notes, _iat, _exp = askrefused.decode(_body(refused=[_note(), _note(who="carol")]))
    assert [(n.ask, n.who) for n in notes] == [(ASK, WHO), (ASK, "carol")]


@pytest.mark.parametrize("body", [
    _body(v=2),  # another version: a console of this one says nothing of it
    _body(another="key"),  # an unknown key of the record
    _body(refused=[_note(rule="Card!")]),  # a rule off the form (a newer rule is read, see above)
    _body(refused=[_note(ask="not an ask")]),
    _body(refused=[_note(who="no good anchor")]),
    _body(refused=[{"ask": ASK, "rule": "card", "at": 1}]),  # a key missing
    _body(refused=[_note(at=-1)]),  # no negative time
    _body(refused=[_note(at=True)]),  # a bool is no number
    _body(refused=[_note(), _note(rule="signer")]),  # twice for one person
    _body(refused=[_note()] * (askrefused.REFUSED_MAX + 1)),  # too many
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


def test_the_book_keeps_the_newest_per_ask_and_person_and_forgets_past_the_asks_day() -> None:
    """#1881: one note per ask and person, the newest rule; another person's is a note of its own; a note older
    than the ask's 24 h is gone; at most 20, the oldest give way; a rule this release does not tell is not written."""
    day = float(askrefused.REFUSED_KEEP_SEC)
    book = askrefused.RefusedBook(clock=lambda: 200.0 + day)
    book.add("n1:home:2", "card", WHO, 200.0)
    book.add("n1:home:2", "signer", WHO, 200.0)
    assert [(n.ask, n.rule, n.who) for n in book.items()] == [("n1:home:2", "signer", WHO)]
    book.add("n1:home:2", "card", "carol", 200.0)  # the same ask, another person: a note of their own
    assert {n.who for n in book.items()} == {WHO, "carol"}
    book.add("n1:home:1", "card", WHO, 100.0)  # older than a day: dropped
    assert {n.ask for n in book.items()} == {"n1:home:2"}
    for i in range(3, 30):
        book.add(f"n1:home:{i}", "card", WHO, 200.0 + day)
    assert len(book.items()) == askrefused.REFUSED_MAX
    book.drop("n1:home:2")  # an ask: every person's note of it
    assert "n1:home:2" not in {n.ask for n in book.items()}
    book.add("n1:home:1", "mood", WHO, 200.0 + day)  # a rule this release does not tell: not noted
    book.add("not an ask", "card", WHO, 200.0 + day)
    assert "n1:home:1" not in {n.ask for n in book.items()}


def test_the_book_dates_a_note_itself_when_no_time_is_given() -> None:
    """The port hands the answer's own time; a note added without one is dated by the book's clock."""
    book = askrefused.RefusedBook(clock=lambda: 1_800_000_000.9)
    book.add(ASK, "card", WHO)
    now = int(time.time())
    assert book.items()[0].at in (1_800_000_000, now)  # the injected clock, or a book on the real one
    assert (book.items()[0].rule, book.items()[0].who) == ("card", WHO)
