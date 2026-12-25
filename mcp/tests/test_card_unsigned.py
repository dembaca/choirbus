"""#1596 (RT-6.11): `ask_card` says of an answer that does not count that it does not, as its event did."""
from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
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
    keys = ("answer", "chosen", "unsigned", "not_approver")
    assert {k: other.get(k) for k in keys} == {k: card.get(k) for k in keys}
    return card


def _uncounted(card: dict[str, Any]) -> bool:
    assert card["answer"] == "yes" and card["chosen"] == "go"
    return card.get("unsigned") is True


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


async def test_after_a_restart_a_signed_yes_reads_as_unsigned_rather_than_as_nothing(host: Host) -> None:
    ask = await host.ask(**IMPACT)
    assert (await host.console(proof=True)) is not None
    host.port._answered.clear()  # what a restarted process remembers
    assert _uncounted(await _card(ask))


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
    assert _uncounted(await _card(ask))


async def test_a_host_without_a_pin_marks_nothing(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "load", lambda: trust.State(False, (), problem=""))
    monkeypatch.setattr(trust, "trusted", lambda now=None: {})

    async def trusted() -> dict[str, str]:
        return {f"hu:{OWNER}": OWNER}

    monkeypatch.setattr(host.port, "trusted_humans", trusted)
    ask = await host.ask(**IMPACT)
    await host.react(ask)
    assert not _uncounted(await _card(ask))
