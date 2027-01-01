"""RT-6.56 step 5b (#1881): the five rules a person's own signature can fail, each end to end — the port, the inbox
and the item the agent gets — on a host whose owner's signed setting lets an unsigned yes approve (RT-6.11 step 12,
levels `most` and `none`) and on one without such a setting.

The owner's own approval is refused by exactly one rule of `approvals.verify`; the agent is told once, `refused` with
that rule and its hint, never `signed` and never `signature_waived`, the ask stays open, and the valid answer after it
counts. A `refused` the server has no hint for is no answer either, and a valid answer that needs no signature takes
the note off the person's card.
"""
from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from test_approvals import OWN, SPKI, _cert, _obj, _raw_sig
from test_nats_port import ME
from waiver_world import OWNER, ROUTINE, Host, counts

from choirbus import a2a, approvals, askrefused, asks, gate, nats_port, natsbus, server, signedobj, trust
from choirbus.natsbus import AnswerEvent, ConsoleAnswer

RULES = ("card", "iat-future", "not-pinned", "signer", "certificate")
LEVELS = (None, "most", "none")  # None: no setting of the owner's, every approval needs a signature
DAY = 86400


@pytest_asyncio.fixture
async def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Host]:
    askrefused.BOOK.clear()
    h = Host(monkeypatch, tmp_path)
    await h.inbox.ensure_connected()
    yield h
    await h.inbox.close()
    askrefused.BOOK.clear()


def _facts(host: Host, ask: Any) -> approvals.AskFacts:
    """The ask as the port holds it against an approval for `go` (NatsPort._verify_proof)."""
    return approvals.AskFacts(id=ask.mm, agent=host.port.own_name(), home="home", card=natsbus.ask_card_sha256_v3(ask),
                              cls=ask.cls, action=ask.action, object=ask.object, scope=ask.scope, answers=("go",))


def _own_proof(host: Host, rule: str) -> bytes:
    """The owner's own signed approval of the open ask, which `approvals.verify` refuses by `rule` alone. Two of
    the rules are the host's state and no property of the approval: it is set here (`host.state`)."""
    (ask,) = server._open_asks()
    f, now = _facts(host, ask), int(time.time())
    obj = _obj(f, approvals.key_id(SPKI), iat=now, exp=now + 300, signer=OWNER)
    homes = ["home"]
    if rule == "card":
        obj["card"] = "0" * 64  # the card the console showed is not the ask's any more
    elif rule == "iat-future":
        obj |= {"iat": now + 600, "exp": now + 900}  # their clock is ten minutes ahead
    elif rule == "not-pinned":
        host.state = replace(host.state, rp="")  # pinned, the owner trusted, and no passkey can be checked
    elif rule == "signer":  # the owner's pin is live, and none of its keys counts for approvals (RT-6.55)
        host.state = replace(host.state, pins=(trust.Pin(OWNER, "", (OWN.key,), now + DAY, now - DAY, frozenset()),))
    elif rule == "certificate":
        homes = ["another-home"]  # the session key was certified for another home
    cert = _cert(iat=now - 60, exp=now + 3600, homes=homes, signer=OWNER)
    env = approvals.make_envelope(obj, {"session_signature": signedobj.b64u(_raw_sig(signedobj.canonical(obj))),
                                        "certificate": signedobj.b64u(cert)})
    with pytest.raises(signedobj.SignedObjectError) as refused:
        approvals.verify(env, f, trust.load(), now)
    assert refused.value.rule == rule, refused.value.rule
    return env


async def _console(host: Host, proof: bytes) -> tuple[Any, dict[str, Any]] | None:
    """The owner's go on the console with `proof`; the one thing the agent is told of it, None for nothing."""
    (ask,) = server._open_asks()
    host._seq += 1
    await host.port._on_console_answer(AnswerEvent("home", OWNER, host._seq, host.when(), ConsoleAnswer(
        int(ask.mm.rsplit(":", 1)[1]), "go", natsbus.ask_card_sha256_v3(ask), proof)))
    got = await host.items(timeout=0.3)
    assert len(got) <= 1, got
    return got[0] if got else None


def _no_answer(ident: str, event: Any, item: dict[str, Any]) -> None:
    assert not {"signed", "signature_waived", "unsigned", "unsigned_hint", "expired"} & set(item), item
    assert not counts(item) and not server._ask_answer(event, item)
    assert not server._may_approve(ME, ident, gate.TRUSTED, item)
    (record,) = server._open_asks()
    assert not record.answered and asks.is_open(ME, ident) and [a[0] for a in asks.waiting(ME)] == [ident]


def test_the_three_lists_of_rules_are_one() -> None:
    """The port tells a rule, the server has its hint and the record carries its note: one set, in three modules."""
    assert set(server.REFUSED_HINTS) == set(nats_port.NOTICED) == set(askrefused.RULES) == set(RULES)


@pytest.mark.parametrize("level", LEVELS, ids=["signed only", "most", "none"])
@pytest.mark.parametrize("rule", RULES)
async def test_each_rule_is_told_once_and_approves_nothing_at_any_level(host: Host, rule: str, level: str | None) -> None:
    if level:
        host.setting(level)
    ident = await host.ask(**ROUTINE)
    good = host.state
    proof = _own_proof(host, rule)
    event, notice = await _console(host, proof) or (None, {})
    assert notice.get("refused") == rule and notice["refused_hint"] == server.REFUSED_HINTS[rule], notice
    assert notice["via"] == "console" and notice["ask"] == ident
    _no_answer(ident, event, notice)
    assert [(n.ask, n.rule, n.who) for n in askrefused.BOOK.items()] == [(ident, rule, OWNER)]
    assert await _console(host, proof) is None  # the same once more: a repeat
    host.state = good
    event, item = await host.console_told(proof=True) or (None, {})
    assert item["signed"] is True and not {"signature_waived", "refused", "refused_hint"} & set(item), item
    assert counts(item) and server._ask_answer(event, item)
    assert askrefused.BOOK.items() == []


@pytest.mark.parametrize("level", LEVELS, ids=["signed only", "most", "none"])
async def test_a_refusal_by_a_rule_the_server_has_no_hint_for_is_no_answer_at_any_level(
        host: Host, level: str | None) -> None:
    """The port's event says `refused` with a rule this server has no text for (a list that moved apart): it is a
    notice all the same, never an unsigned console answer that a loose level lets through."""
    if level:
        host.setting(level)
    ident = await host.ask(**ROUTINE)
    (ask,) = server._open_asks()
    cid = (await host.port._people_map())["home"]
    host._seq += 1
    ev = AnswerEvent("home", OWNER, host._seq, host.when(), ConsoleAnswer(
        int(ident.rsplit(":", 1)[1]), "go", natsbus.ask_card_sha256_v3(ask), b"x"))
    assert host.port._tell_notice(ev, ask, a2a.console_reaction("go"), cid, "some-new-rule") == ""
    ((event, item),) = await host.items(timeout=0.5)
    assert item.get("refused") == "some-new-rule" and "it approves nothing" in item["refused_hint"], item
    _no_answer(ident, event, item)


@pytest.mark.parametrize("item", [{"refused": "some-new-rule"}, {"refused": "card"}, {"refused": True}])
def test_refused_alone_says_no_answer(item: dict[str, Any]) -> None:
    """The two guards read `refused` itself, with or without a hint beside it."""
    full = {"from_trusted_human": True, "answer": "yes", "via": "console"} | item
    from types import SimpleNamespace
    assert not server._ask_answer(SimpleNamespace(kind="reaction", gated=False), full)
    assert not server._may_approve(ME, "n1:home:1", gate.TRUSTED, full)
    assert server._may_approve(ME, "n1:home:1", gate.TRUSTED, {"from_trusted_human": True, "answer": "yes"})


@pytest.mark.parametrize("level", ["most", "none"])
@pytest.mark.parametrize("way", ["console", "chat"])
async def test_a_valid_answer_that_needs_no_signature_takes_the_note_off_the_card(
        host: Host, level: str, way: str) -> None:
    """The owner's signature was refused, and then they answer without one where their setting says that is enough
    (`signature_waived`): the ask is answered, so the card says "refused" no longer."""
    host.setting(level)
    ident = await host.ask(**ROUTINE)
    _event, notice = await _console(host, _own_proof(host, "card")) or (None, {})
    assert notice.get("refused") == "card", notice
    assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ident, "card")]
    item = await host.console() if way == "console" else await host.react(ident)
    assert item and item.get("signature_waived") and counts(item), item
    assert askrefused.BOOK.items() == []


async def test_an_unsigned_answer_that_needs_a_signature_keeps_the_note(host: Host) -> None:
    """Without the owner's setting the unsigned yes approves nothing, and the card goes on saying what was refused."""
    ident = await host.ask(**ROUTINE)
    assert await _console(host, _own_proof(host, "card")) is not None
    item = await host.console()
    assert item and item["unsigned"] is True and "signature_waived" not in item
    assert [(n.ask, n.rule) for n in askrefused.BOOK.items()] == [(ident, "card")]
