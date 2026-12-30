"""RT-6.56 step 5b (#1881): a console answer whose signed approval this host refused, at the asking host.

The person signed and it counts for nothing: the agent is told once, as a notice — `refused: "<rule>"` with a
`refused_hint`, never `signed` — the ask stays open, no nonce is spent, and the person's card gets a note of its
own (`askrefused.BOOK`) that goes as soon as an answer of theirs is told. Only the rules a person's own signature
can fail are told (`card`, `iat-future`, `not-pinned`, `signer`, `certificate`), and only for a person whose
answer could count for the ask: `_check_ask` and the times come before any key is checked, so another member's
answer would be no notice of theirs. A garbled, forged or another ask's approval stays a log line.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from test_console_answer import ASK_ID
from test_nats_port import ME
from test_signed_approval_answer import _approval, _world

from choirbus import askrefused, asks, channel, server

OTHER = "someone-else"  # a member of the home whose answer could count for no ask of this session
CARD_LOG = "the signed approval was refused (card)"


@pytest.fixture(autouse=True)
def _the_book_of_the_host() -> Any:
    """The host's book of refused answers is one per process: empty at each test, empty after it."""
    askrefused.BOOK.clear()
    yield
    askrefused.BOOK.clear()


def _the_notice(e: Any, item: dict[str, Any], rule: str) -> None:
    """The item the agent sees: data, `refused` with its rule and hint, no approval in any reading."""
    assert item["kind"] == "reaction" and item["via"] == "console" and item["ask"] == ASK_ID
    assert item["refused"] == rule and item["refused_hint"] == server.REFUSED_HINTS[rule]
    assert "ask again" in item["refused_hint"] or "terminal" in item["refused_hint"]
    assert not {"signed", "unsigned", "unsigned_hint", "signature_waived", "expired"} & set(item)
    assert not server._ask_answer(e, item)
    assert not server._may_approve(ME, ASK_ID, "trusted", item)
    meta = channel.notification(item)["meta"]
    assert meta["refused"] == rule and meta["refused_hint"] == server.REFUSED_HINTS[rule]
    assert "signed" not in meta and "expired" not in meta


def _ask_still_open() -> None:
    assert asks.is_open(ME, ASK_ID)
    assert ASK_ID in [a[0] for a in asks.waiting(ME)]
    (record,) = [a for a in server._open_asks() if a.mm == ASK_ID]
    assert not record.answered


async def test_a_signed_go_for_another_card_is_told_once_with_its_rule(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881: the person signed an approval for another card of this ask (the wording changed under their click, or
    an older console hashes it differently): the card rule of approvals.verify refuses it. The agent is told once —
    `refused: card` with its hint, never `signed`, no nonce spent — and the person's card gets the note. A second
    copy in the same process is a repeat, and the log says nothing of it (a refusal is no log line)."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)  # a signed approval for another card, everything else the same
        await w.answer("go", proof=env)
        ((e, item),) = await w.items()
        _the_notice(e, item, "card")
        _ask_still_open()
        assert w.port._reacts == {}  # not kept for the reads as a reaction on the ask
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
        await w.answer("go", proof=env)
        assert await w.items(timeout=0.3) == []
        assert CARD_LOG not in caplog.text  # never the log line the other rules keep
        _ask_still_open()
    finally:
        await w.inbox.close()


async def test_a_refusal_of_a_person_who_could_not_count_for_the_ask_is_no_notice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881: `_check_ask` comes before any key is checked, so another member of the home can reach the `card` rule
    with an answer that could never count. Nothing is told and no note is written: the log line stays what it was."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env, anchor=OTHER)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_LOG in caplog.text
        _ask_still_open()
    finally:
        await w.inbox.close()


async def test_an_answer_the_host_does_not_count_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881: the approval names an answer the ask does not offer — a mixup or a forged claim, nothing a person's
    signature can fail. Not told, no note, the log line as before."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, answer="C")
        await w.answer("go", proof=env)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert "the signed approval was refused (answer)" in caplog.text
        _ask_still_open()
    finally:
        await w.inbox.close()


async def test_an_answer_of_theirs_that_is_told_clears_the_note(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881: the note is for the ask's card while nothing of theirs counts. Once an answer of theirs is told — here
    an unsigned one, which this world's session takes — the note is done."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env)
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
        await w.answer("go")
        assert askrefused.BOOK.items() == []
    finally:
        await w.inbox.close()


def test_the_book_keeps_the_newest_per_ask_and_forgets_past_the_asks_day() -> None:
    """#1881: one note per ask, the newest rule; a note older than the ask's 24 h is gone; at most 20, the oldest
    give way."""
    day = float(askrefused.REFUSED_KEEP_SEC)
    book = askrefused.RefusedBook(clock=lambda: 200.0 + day)
    book.add("n1:home:2", "card", 200.0)
    book.add("n1:home:2", "signer", 200.0)
    assert [(n.ask, n.rule) for n in book.items()] == [("n1:home:2", "signer")]  # the newest per ask
    book.add("n1:home:1", "card", 100.0)  # older than a day: dropped
    book.add("n1:home:2", "certificate", 200.0 + day)
    assert [n.ask for n in book.items()] == ["n1:home:2"]  # the first is past the ask's day
    for i in range(3, 30):
        book.add(f"n1:home:{i}", "card", 200.0 + day)
    assert len(book.items()) == askrefused.REFUSED_MAX
    book.drop("n1:home:29")
    assert "n1:home:29" not in [n.ask for n in book.items()]
    book.add("n1:home:1", "chapter", 200.0 + day)  # a rule off the list: not noted
    book.add("not an ask", "card", 200.0 + day)
    assert "n1:home:1" not in {n.ask for n in book.items()}


async def test_a_signed_go_with_a_key_the_host_does_not_count_is_told_as_a_signer(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881: the approval is well made but names a person this host does not pin for approvals (RT-6.55): the
    `signer` rule refuses it, and the agent hears it — the person needs to know before signing again."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, signer="mallory")
        await w.answer("go", proof=env)
        ((e, item),) = await w.items()
        _the_notice(e, item, "signer")
    finally:
        await w.inbox.close()
