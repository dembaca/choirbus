"""RT-6.56 steps 5a and 5b: a notice answers no question of the server.

A console answer whose signed approval ran out (`expired`) or was refused (`refused`) is told to the agent as a
notice of its own ask. It is no answer: it reaches neither the server's ask for a held foreign request (RT-6.63)
nor the one for `/clear` (RT-6.68), and it displaces no answer that waits there. The inbox decides that at one
place, before the gate takes the reaction (`foreigngate.Gate.for_model`, `notice`); the gate's own cases are in
test_foreignanswer_busy.py.
"""
from __future__ import annotations

import time
from typing import Any

import pytest
from test_console_answer import ASK_ID, World
from test_nats_port import ME

from choirbus import asks, contextreset, foreignanswer
from choirbus.events import ReactionEvent
from choirbus.model import Reaction
from choirbus.nats_port import person_id

NOTICES = [{"refused": "card"}, {"expired": True}]
SERVER_ASKS = {"held request": asks.FOREIGN_SCOPE, "clear": asks.RESET_SCOPE}


def _event(emoji: str, seq: int, **notice: Any) -> ReactionEvent:
    """A console answer of the pinned owner to the ask, as the port hands it to the inbox."""
    reaction = Reaction(user_id=person_id("dembaca"), post_id=ASK_ID, emoji_name=emoji, create_at=int(time.time() * 1000))
    return ReactionEvent(reaction, "", via="console", answer_seq=seq, **notice)


@pytest.mark.parametrize("notice", NOTICES, ids=["refused", "expired"])
@pytest.mark.parametrize("which", list(SERVER_ASKS))
async def test_a_notice_reaches_no_ask_of_the_server_s_and_the_answer_after_it_counts(
        monkeypatch: pytest.MonkeyPatch, which: str, notice: dict[str, Any]) -> None:
    """Through the inbox: the notice is no answer to the server's ask and nothing for the model; the person's answer
    after it is taken as ever."""
    w = World(monkeypatch, ask=False)
    asks.add(ME, ASK_ID, "dembaca", kind="question",
             typed={"class": "approach", "object": "n1:x:1", "scope": SERVER_ASKS[which]})
    taken: list[tuple[str, str]] = []

    async def held_answer(_gate: Any, r: foreignanswer.Reaction) -> None:
        taken.append(("held request", r.emoji))

    async def clear_answer(_client: Any, _uid: str, _ask: str, _person: str, emoji: str) -> None:
        taken.append(("clear", emoji))

    async def counts(*_a: Any) -> bool:
        return True

    monkeypatch.setattr(foreignanswer, "answer", held_answer)
    monkeypatch.setattr(foreignanswer, "counts", counts)
    monkeypatch.setattr(contextreset, "reaction", clear_answer)
    emoji = "two" if which == "held request" else "-1"
    try:
        await w.inbox.ensure_connected()
        await w.inbox._queue_reaction(_event(emoji, 7, **notice))
        assert taken == [] and asks.is_open(ME, ASK_ID)
        assert await w.items(timeout=0.3) == []
        await w.inbox._queue_reaction(_event(emoji, 8))
        assert taken == [(which, emoji)]
        assert await w.items(timeout=0.3) == []  # the server's own ask: never the model's
    finally:
        await w.inbox.close()


@pytest.mark.parametrize("notice", NOTICES, ids=["refused", "expired"])
async def test_a_notice_of_the_agent_s_own_ask_goes_on_to_the_model(
        monkeypatch: pytest.MonkeyPatch, notice: dict[str, Any]) -> None:
    w = World(monkeypatch)
    try:
        await w.inbox.ensure_connected()
        await w.inbox._queue_reaction(_event("+1", 7, **notice))
        ((_e, item),) = await w.items()
        assert item["ask"] == ASK_ID and ("refused" in item or item.get("expired") is True) and "signed" not in item
    finally:
        await w.inbox.close()
