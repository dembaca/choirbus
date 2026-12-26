"""#1596 (RT-6.11): `ask_card` says of an answer that does not count that it does not, as its event did."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from waiver_world import HOST, IMPACT, OWNER, Host

from choirbus import askhint, asks, server, trust


@pytest_asyncio.fixture
async def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Host]:
    h = Host(monkeypatch, tmp_path)
    await h.inbox.ensure_connected()
    yield h
    await h.inbox.close()


async def _card(ask: str) -> dict[str, Any]:
    """The ask's card as get_thread shows it; list_recent shows the same."""
    thread = json.loads(await server.get_thread(ask))
    (card,) = [p["ask_card"] for p in thread["posts"] if p["id"] == ask]
    recent = json.loads(await server.list_recent())
    (other,) = [p["ask_card"] for p in recent if p["id"] == ask]
    keys = ("answer", "chosen", "unsigned", "not_approver", "not_verified")
    assert {k: other.get(k) for k in keys} == {k: card.get(k) for k in keys}
    return card


def _uncounted(card: dict[str, Any]) -> bool:
    assert card["answer"] == "yes" and card["chosen"] == "go"
    assert "not_verified" not in card
    return card.get("unsigned") is True


def _not_verified(card: dict[str, Any]) -> bool:
    """The third state: the yes is shown, neither as unsigned nor as one that approves."""
    assert card["answer"] == "yes" and "unsigned" not in card
    return card.get("not_verified") is True and "not an approval" in card["not_verified_hint"]


@pytest.mark.parametrize("level", ["all", "host"], ids=["nothing-waived", "host-only"])
async def test_an_unsigned_yes_to_an_effect_ask_reads_as_its_event_did(host: Host, level: str) -> None:
    host.setting(level)
    ask = await host.ask(**IMPACT)
    item = await host.react(ask)
    askhint.BOOK.clear()
    assert _uncounted(await _card(ask)) is bool(item.get("unsigned")) is (level == "all")
    assert not askhint.BOOK.items()  # a read writes no note to sign


async def test_a_signed_yes_carries_no_mark_also_once_the_ask_is_closed(host: Host) -> None:
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    assert _uncounted(await _card(ask))
    item = await host.console(proof=True)
    assert item is not None and item["signed"] is True
    assert not _uncounted(await _card(ask))
    await server.resolve_ask(ask)
    assert not _uncounted(await _card(ask))


async def test_an_unsigned_yes_stays_marked_once_the_ask_is_closed(host: Host) -> None:
    ask = await host.ask(**HOST)
    await host.react(ask)
    await server.resolve_ask(ask)
    assert asks.approval_open(host.port.own_name(), ask) is False
    assert _uncounted(await _card(ask))


@pytest.mark.parametrize("signed", [True, False], ids=["was-signed", "was-unsigned"])
async def test_after_a_restart_a_yes_reads_as_not_verified_never_as_approval(host: Host, signed: bool) -> None:
    ask = await host.ask(**IMPACT)
    if signed:
        assert (await host.console(proof=True)) is not None
    else:
        await host.react(ask)
    host.port._answered.clear()  # what a restarted process remembers
    card = await _card(ask)
    assert _not_verified(card)
    assert card["not_verified_hint"] == server.NOT_VERIFIED_HINT


async def test_a_signed_yes_that_came_again_reads_as_not_verified(host: Host) -> None:
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    host.port._spent_before[(ask, OWNER)] = 0.0  # its signed approval came again, the nonce spent
    assert _not_verified(await _card(ask))


async def test_after_a_restart_a_yes_that_needs_no_signature_carries_no_mark(host: Host) -> None:
    host.setting("host")
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    host.port._answered.clear()
    assert not _uncounted(await _card(ask))


async def test_another_agents_ask_gets_no_mark(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    host.port._answered.clear()

    async def other(_client: object) -> Any:
        return SimpleNamespace(id="another-agent")

    monkeypatch.setattr(server.identity, "self_me", other)
    card = await _card(ask)
    assert card["answer"] == "yes" and "unsigned" not in card and "not_verified" not in card


QUESTION = {"need": "Which order, the docs first?", "kind": "question"}
APPROACH = QUESTION | {"ask_class": "approach"}


@pytest.mark.parametrize("seen", [True, False], ids=["same-process", "after-restart"])
@pytest.mark.parametrize("what", [QUESTION, APPROACH], ids=["question", "approach"])
async def test_a_closed_question_carries_no_mark(host: Host, what: dict[str, str], seen: bool) -> None:
    ask = await host.ask(**what)
    await host.react(ask)
    await server.resolve_ask(ask)
    if not seen:
        host.port._answered.clear()
    card = await _card(ask)
    assert card["answer"] == "yes" and "unsigned" not in card and "not_verified" not in card


@pytest.mark.parametrize("seen", [True, False], ids=["same-process", "after-restart"])
@pytest.mark.parametrize("described", [True, False], ids=["class-kept", "nothing-kept"])
async def test_a_closed_approval_keeps_its_mark(host: Host, monkeypatch: pytest.MonkeyPatch, described: bool,
                                                seen: bool) -> None:
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    await server.resolve_ask(ask)
    if not described:
        monkeypatch.setattr(asks, "_all_cards", lambda _uid: {})  # its lines cut since
    if not seen:
        host.port._answered.clear()
    card = await _card(ask)
    assert _uncounted(card) if seen else _not_verified(card)


async def test_a_plain_no_needs_no_mark(host: Host) -> None:
    ask = await host.ask(**IMPACT)
    await host.react(ask, "-1")
    await server.resolve_ask(ask)
    card = await _card(ask)
    assert card["answer"] == "no" and "unsigned" not in card


async def test_a_judgement_that_fails_marks_the_yes(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    ask = await host.ask(**IMPACT)
    await host.react(ask)

    async def broken(*_a: Any, **_k: Any) -> None:
        raise OSError("the asks file cannot be read")

    monkeypatch.setattr(server, "_judge_unsigned", broken)
    assert _not_verified(await _card(ask))


async def test_a_host_without_a_pin_marks_nothing(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "load", lambda: trust.State(False, (), problem=""))
    monkeypatch.setattr(trust, "trusted", lambda now=None: {})

    async def trusted() -> dict[str, str]:
        return {f"hu:{OWNER}": OWNER}

    monkeypatch.setattr(host.port, "trusted_humans", trusted)
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    assert not _uncounted(await _card(ask))
