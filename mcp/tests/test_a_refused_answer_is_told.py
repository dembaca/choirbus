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
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from test_console_answer import ASK_ID
from test_nats_port import ME
from test_signed_approval_answer import CARD, OWNER, _approval, _signing, _world

from choirbus import a2a, approvals, askrefused, asks, channel, server, trust
from choirbus.nats_port import person_id

OTHER = "someone-else"  # a member of the home whose answer could count for no ask of this session
CARD_LOG = "the signed approval was refused (card)"
CARD_MISMATCH_LOG = "the card does not match the ask"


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


def _not_pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """The host pins its owner and cannot check a passkey just now (no relying party): the `not-pinned` rule for
    every approval, while the owner is still the trusted human."""
    state = replace(trust.load(), rp="")
    monkeypatch.setattr(trust, "load", lambda: state)


@pytest.mark.parametrize("rule", ["card", "iat-future", "not-pinned", "signer"])
async def test_an_approval_that_names_another_signer_stays_a_log_line_under_every_rule(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, rule: str) -> None:
    """#1881: the approval itself names another person as its signer, and comes under the owner's login, inside its
    ten minutes. Whatever rule refuses it, it says nothing about the owner's own signature: no notice, no note on
    their card, the log line as before. (`certificate` is not reached that way: the signer's pin is checked first,
    and a host pins its owner alone.)"""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        now = int(time.time())
        kw: dict[str, Any] = {"signer": "mallory"}
        if rule == "card":
            kw["card"] = "b" * 64
        if rule == "iat-future":
            kw |= {"iat": now + 600, "exp": now + 900}
        _card, env = _approval(w, **kw)
        if rule == "not-pinned":
            _not_pinned(monkeypatch)
        await w.answer("go", proof=env)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert f"the signed approval was refused ({rule})" in caplog.text and "told as a notice" not in caplog.text
        _ask_still_open()
    finally:
        await w.inbox.close()


async def test_an_older_card_with_an_approval_that_names_another_signer_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881: the same on the older card's way (`_card_mismatch`): the proof parses as this ask's, this choice's and
    this card's, and names another person as its signer. No notice, no note."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        older = "b" * 64
        _card, env = _approval(w, card=older, signer="mallory")
        (ask,) = server._open_asks()
        assert approvals.names(env, ask.mm, older, "go")
        await w.answer("go", card=older, proof=env)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_MISMATCH_LOG in caplog.text and "told as a notice" not in caplog.text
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


async def test_an_unsigned_answer_that_approves_nothing_keeps_the_note(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881, jhaq's F2: on a host that pins keys an unsigned 👍 approves nothing, so the note stays on the card: the
    person must still read that their signature did not count."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env)
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
        await w.answer("go")  # unsigned: told, approves nothing on this host
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
    finally:
        await w.inbox.close()


async def test_a_signed_answer_that_counts_clears_the_note(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881: a signed answer of theirs reaches the agent — the nonce spent, the answer counts — and the note on the
    card is done."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env)
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
        _signing(w, monkeypatch)
        await w.answer("go", proof=b"n-1")  # a signed go, which counts here
        assert askrefused.BOOK.items() == []
    finally:
        await w.inbox.close()


def test_only_the_card_rule_asks_for_a_new_ask() -> None:
    """#1881, 7dw7's fourth point: the ask is still open after every one of these, so four hints say to leave it open
    and let the person answer again; only a card that moved needs a new ask. And every hint says the answer approves
    nothing."""
    for rule in ("iat-future", "not-pinned", "signer", "certificate"):
        assert "ask again" not in server.REFUSED_HINTS[rule], rule
        assert "open" in server.REFUSED_HINTS[rule], rule
    assert "ask again" in server.REFUSED_HINTS["card"]
    for rule, hint in server.REFUSED_HINTS.items():
        assert "it approves nothing" in hint, rule


async def test_a_console_that_showed_an_older_card_is_told_as_the_card_rule(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881, 7dw7's first point: a console that shows an older wording sends that card's hash in the answer and in
    the approval alike, so `_card_mismatch` is where its answer ends — the person is told there too, and the agent
    hears the rule, whether or not the proof itself would have passed."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        older = "b" * 64
        _card, env = _approval(w, card=older)  # the approval names the card the console showed
        await w.answer("go", card=older, proof=env)  # and its answer carries the same hash
        ((e, item),) = await w.items()
        _the_notice(e, item, "card")
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
    finally:
        await w.inbox.close()


@pytest.mark.parametrize("typed", [None, {"class": "approach", "action": "", "object": "", "scope": ""}],
                         ids=["no class", "approach"])
async def test_an_older_card_on_an_ask_that_takes_no_signed_approval_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture,
        typed: dict[str, str] | None) -> None:
    """RT-6.56 step 5b: a proof on an ask that takes none (no class, or `approach`) is a log line, as `_verify_proof`
    says of it, on the older card's way too: no notice for the agent and no note on the person's card."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        older = "b" * 64
        _card, env = _approval(w, card=older)  # signed while the ask had its class, as an older console showed it
        asks.resolve(ME, ASK_ID)
        asks.add(ME, ASK_ID, OWNER, ASK_ID, title="Merge PR 118?", answers=["go", "no-go"], at=time.time(), card=CARD,
                 typed=typed)
        (ask,) = server._open_asks()
        assert ask.cls in ("", "approach")
        assert approvals.names(env, ask.mm, older, "go")  # it parses as this ask's, this card's, this choice's
        await w.answer("go", card=older, proof=env)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_MISMATCH_LOG in caplog.text and "told as a notice" not in caplog.text
        _ask_still_open()
    finally:
        await w.inbox.close()


async def test_an_older_card_without_a_proof_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Without a proof nothing was signed, so there is no signature to excuse: the log line as before."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        await w.answer("go", card="b" * 64)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_MISMATCH_LOG in caplog.text
    finally:
        await w.inbox.close()


async def test_an_older_card_with_a_proof_that_does_not_parse_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881, 7dw7's third point: a notice for the card rule only where the proof really is this ask's, this
    choice's and this card's signed approval (`approvals.names`, which is as far as verify gets before a signature).
    A blob that does not parse proves nothing about a signature, so the log line stays as it was."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        await w.answer("go", card="b" * 64, proof=b"not an approval at all")
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_MISMATCH_LOG in caplog.text
    finally:
        await w.inbox.close()


async def test_a_proof_for_another_ask_on_an_older_card_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881: the proof parses, but it is another ask's. Told as the card rule it would say that this person's
    signature for this ask failed, and it never was for this ask."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        older = "b" * 64
        _card, env = _approval(w, ask="n1:ai-agent-bus-dev:77:other", card=older)
        await w.answer("go", card=older, proof=env)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_MISMATCH_LOG in caplog.text
    finally:
        await w.inbox.close()


async def test_an_unread_own_attestation_tells_no_notice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """#1881, 7dw7's third point: in doubt no notice. While this session's own attestation cannot be read, nobody
    knows whether this person's answer could count for the ask, and a notice would call them to sign again for
    nothing: the refusal stays a log line, and the card gets no note."""
    caplog.set_level(logging.INFO)
    w = _world(monkeypatch, tmp_path)
    monkeypatch.setattr(type(w.port), "_own_attestation", lambda self: None)
    try:
        await w.inbox.ensure_connected()
        assert w.port._may_count(OWNER)  # the answer itself keeps the benefit of the doubt
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env)
        assert await w.items(timeout=0.3) == []
        assert askrefused.BOOK.items() == []
        assert CARD_LOG in caplog.text
        _ask_still_open()
    finally:
        await w.inbox.close()


async def test_an_answer_that_counted_before_the_refusal_keeps_the_note_off_the_card(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881, 7dw7's first point, one order: the person's signed answer reached the agent before the refused one is
    read. The agent still hears that a signature of theirs did not count (`_the_notice`), and the card says nothing
    of it — an answered ask does not read "refused". The answer that counts is signed, and another choice's, so the
    notice is told beside it: an unsigned 👍 on a host that pins keys would count for nothing and rightly keep the
    note (`_answer_counts`)."""
    w = _world(monkeypatch, tmp_path)
    real = w.port._verify_proof
    _signing(w, monkeypatch)  # a pinned host's check without a passkey, and the nonces
    monkeypatch.setattr(w.port, "_verify_proof",
                        lambda ask, got, anchor, card, bound=None: ("", (got.proof.decode(), 2_000_000_000))
                        if got.proof == b"n-1" else real(ask, got, anchor, card))
    try:
        await w.inbox.ensure_connected()
        await w.answer("no", proof=b"n-1")  # a signed no, which counts here: the ask has an answer now
        ((e0, first),) = await w.items()
        assert first.get("signed") is True
        await w.inbox.ack([e0])
        _card, env = _approval(w, card="b" * 64)  # a signed go for another card: refused
        await w.answer("go", proof=env)
        ((e, item),) = await w.items()
        _the_notice(e, item, "card")
        assert askrefused.BOOK.items() == []
    finally:
        await w.inbox.close()


async def test_resolving_the_ask_drops_the_note(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.56 step 5b: the note goes when the ask is resolved. The ask is closed, so its card has no "refused" left
    to say."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env)
        ((e, _item),) = await w.items()
        await w.inbox.ack([e])
        assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ASK_ID, "card")]
        assert asks.resolve(ME, ASK_ID)
        assert askrefused.BOOK.items() == []
    finally:
        await w.inbox.close()


async def test_the_notice_leaves_the_answer_unseen_so_a_later_read_tells_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1881, jhaq's F1: the notice writes a SEEN key of its own, never the answer's. So the same answer, read again
    by the next process — the keys back, the approval still inside its ten minutes — is not dropped as seen: it is
    told, and counts."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        _card, env = _approval(w, card="b" * 64)
        await w.answer("go", proof=env)
        ((e, _item),) = await w.items()
        await w.inbox.ack([e])  # handed over, as the next process finds it
    finally:
        await w.inbox.close()
    prefix = asks.seen_key(ASK_ID, person_id(OWNER), a2a.console_reaction("go"))
    seen = asks._read(ME)[1]
    assert any(k.startswith(prefix) and "@notice" in k for k in seen), seen
    assert not any(re.fullmatch(re.escape(prefix) + r"@\d+", k) for k in seen), seen
