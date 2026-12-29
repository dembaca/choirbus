"""#1841 (RT-6.62 step 13, RT-6.42 step 11): the bridge's history names the agents' 👀 on a person's post
(`agent_reactions`), so a session that started after the 👀 still reads it. The real NatsPort; only the bridge's
history is faked."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from fakes import WORK
from reply_world import PERSON_POST, _world
from test_nats_port_mm_reactions import EYES, OTHER, _eyes, _react, _row, _serve

from choirbus import nats_port, opencall, stall
from choirbus.nats_port import NatsPort, post_id

THIRD = "c" * 25


def _agents(*names: str, emoji: str = EYES, at: int = 7) -> list[dict[str, Any]]:
    return [{"agent": n, "emoji_name": emoji, "create_at": at} for n in names]


def _port(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]], counted: str = OTHER) -> NatsPort:
    """A session that just started: nothing kept from the live lane."""
    port, _inner, _fake = _world(monkeypatch)
    _serve(port, monkeypatch, rows)
    port._saw_mm(PERSON_POST, "home")
    monkeypatch.setattr(opencall, "counted", lambda taker, author: taker == counted)
    return port


async def _every_read(port: NatsPort) -> list[set[str]]:
    (got,) = [p for p in await port.posts_after(0) if p.id == PERSON_POST]
    return [_eyes(await port.reactions(PERSON_POST)), _eyes((await port.thread(PERSON_POST)).posts[0].reactions),
            _eyes(got.reactions)]


async def test_the_eyes_are_read_after_a_restart(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _port(monkeypatch, [_row(agent_reactions=_agents(OTHER))])
    assert await _every_read(port) == [{OTHER}] * 3
    post = (await port.thread(PERSON_POST)).posts[0]
    assert await opencall.taken(port, post)
    assert not stall._untaken(post, {}, port)


async def test_an_agent_the_author_does_not_trust_takes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _port(monkeypatch, [_row(agent_reactions=_agents(OTHER))], counted="")
    assert await _every_read(port) == [{OTHER}] * 3  # shown, as a live one is
    assert not await opencall.taken(port, (await port.thread(PERSON_POST)).posts[0])


@pytest.mark.parametrize("row", [
    {"agent": OTHER, "emoji_name": "+1", "create_at": 7},
    {"agent": OTHER, "emoji_name": "-1", "create_at": 7},
    {"agent": OTHER, "emoji_name": "white_check_mark", "create_at": 7},
    {"agent": "hu:dembaca", "emoji_name": EYES, "create_at": 7},
    {"agent": "dembaca", "emoji_name": EYES, "create_at": 7},  # no NATS name
    {"agent": "console " + OTHER, "emoji_name": EYES, "create_at": 7},
    {"agent": 3, "emoji_name": EYES, "create_at": 7},
    {"agent": OTHER, "emoji_name": EYES, "create_at": True},
    {"agent": OTHER, "emoji_name": EYES},
    "junk",
])
async def test_only_an_agents_eyes_travel_in_the_field(row: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Also forged with 👍: the field answers no ask and resolves no approval, the persons' path never reads it."""
    port = _port(monkeypatch, [_row(agent_reactions=[row])])
    judged: list[Any] = []
    monkeypatch.setattr(port, "_judge", lambda key, *a, **kw: judged.append(key))
    assert await port.reactions(PERSON_POST) == []
    assert (await port.thread(PERSON_POST)).posts[0].reactions == ()
    assert not [key for key in judged if key[0] == "reaction"]


@pytest.mark.parametrize("field", [None, "junk", {}, 3])
async def test_without_a_list_nothing_changes(field: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    port = _port(monkeypatch, [_row(agent_reactions=field)])
    assert await port.reactions(PERSON_POST) == []


async def test_a_bots_post_takes_no_field(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _port(monkeypatch, [_row(agent_reactions=_agents(OTHER), bot=True, anchor="")])
    assert await port.reactions(PERSON_POST) == []
    (got,) = (await port.thread(PERSON_POST)).posts
    assert got.reactions == () and "agent_reactions" not in got.raw


async def test_one_seen_live_is_shown_once(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _port(monkeypatch, [_row(agent_reactions=_agents(OTHER, OTHER, THIRD))])
    await _react(port)
    assert sorted(r.user_id for r in await port.reactions(PERSON_POST)) == sorted([OTHER, THIRD])


async def test_a_withdrawn_eyes_does_not_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_row(agent_reactions=_agents(OTHER))]
    port = _port(monkeypatch, rows)
    assert await _every_read(port) == [{OTHER}] * 3
    rows[0] = _row()  # withdrawn: the next answer names nobody, and nothing of the last one is kept
    assert await _every_read(port) == [set()] * 3
    assert port._mm_reacts == {}


async def test_an_answer_older_than_the_withdrawal_brings_nothing_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """The unreaction reaches a session before the bridge has mirrored it: its history still names the agent."""
    port = _port(monkeypatch, [_row(agent_reactions=_agents(OTHER, THIRD))])
    await _react(port)
    await _react(port, "unreaction")
    assert await _every_read(port) == [{THIRD}] * 3
    await _react(port)  # set again: shown again
    assert await _every_read(port) == [{OTHER, THIRD}] * 3


def _reply_port(monkeypatch: pytest.MonkeyPatch) -> tuple[NatsPort, list[dict[str, Any]]]:
    """A person's reply under a NATS post: the session's memory keeps it (piece 6) and merges it into its reads."""
    rows = [_row(root_id=post_id("home", 1), agent_reactions=_agents(OTHER))]
    port = _port(monkeypatch, rows)
    monkeypatch.setattr(port, "_piece6", lambda ch: True)
    return port, rows


async def _listed(port: NatsPort) -> set[str]:
    (got,) = [p for p in await port.posts_after(0) if p.id == PERSON_POST]
    return _eyes(got.reactions)


def _held(port: NatsPort) -> set[str]:
    (got,) = [p for p in port._memory_thread("home", post_id("home", 1)) if p.id == PERSON_POST]
    return _eyes(got.reactions)


async def test_a_persons_reply_under_a_nats_post_keeps_its_eyes_in_every_read(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _rows = _reply_port(monkeypatch)
    assert await _listed(port) == {OTHER}
    (recent,) = [p for p in await port.list_recent(channel_id=WORK) if p.id == PERSON_POST]
    assert _eyes(recent.reactions) == {OTHER}
    assert _held(port) == {OTHER}  # what `thread` of the NATS post shows


async def test_a_copy_of_the_reply_without_reactions_hides_none_of_the_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """A live copy of the reply that came after the read holds no reaction: the read's stand."""
    port, _rows = _reply_port(monkeypatch)
    (read,) = await port._history_posts("home", since_ms=0, per_page=None)
    port._person_replies[PERSON_POST] = dataclasses.replace(read, reactions=())
    (got,) = port._merged("home", [read], lambda p: True)
    assert _eyes(got.reactions) == {OTHER}


async def test_a_withdrawn_eyes_leaves_the_kept_reply_too(monkeypatch: pytest.MonkeyPatch) -> None:
    port, rows = _reply_port(monkeypatch)
    assert await _listed(port) == {OTHER}
    await _react(port, "unreaction")  # seen live, before any read
    assert _held(port) == set()
    assert await _listed(port) == set()
    await _react(port)
    rows[0] = _row(root_id=post_id("home", 1))  # withdrawn unseen: the next read names nobody
    port._mm_reacts.clear()
    assert await _listed(port) == set()
    assert _held(port) == set()


async def test_one_agents_withdrawals_push_out_no_other_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nats_port, "MM_REACTS_MAX", 10)
    monkeypatch.setattr(nats_port, "MM_REACTS_PER_SENDER", 3)
    port = _port(monkeypatch, [_row(agent_reactions=_agents(OTHER))])
    await _react(port, "unreaction")
    for i in range(20):
        await _react(port, "unreaction", by=THIRD, post=f"{i:026d}")
    assert await port.reactions(PERSON_POST) == []
    assert len(port._mm_withdrawn) == 4


async def test_a_withdrawn_eyes_stays_away_from_the_kept_reply_past_the_note(monkeypatch: pytest.MonkeyPatch) -> None:
    """The note of a withdrawal goes once its agent withdrew many more: the kept reply lost the 👀 at once."""
    monkeypatch.setattr(nats_port, "MM_REACTS_PER_SENDER", 3)
    port, _rows = _reply_port(monkeypatch)
    (read,) = await port._history_posts("home", since_ms=0, per_page=None)
    await _react(port, "unreaction")
    (got,) = port._merged("home", [read], lambda p: True)  # a read from before the withdrawal
    assert _eyes(got.reactions) == set()
    for i in range(5):
        await _react(port, "unreaction", post=f"{i:026d}")
    assert ("home", PERSON_POST, OTHER) not in port._mm_withdrawn
    assert _held(port) == set()
