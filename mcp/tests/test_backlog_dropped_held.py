"""RT-6.65 with RT-6.63, #1638: a held_back event a release superseded is dropped where it would reach the agent
(the inbox's take, `_batch`; the channel's digest, `Pusher._digest`), never handed over. Its mark must not stay
`queued` for that: once the gate let the post go at its release, the durable people position moves past it, so a
restart does not read the same backlog again."""
# ruff: noqa: F811
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_foreign_held_after_release import (  # noqa: F401
    _hold,
    _post,
    _read_all,
    _setup,
    env,
    gatehost,
    host,
    world,
)
from test_foreigngate import OWNER_ID

from choirbus import backlog, channel
from choirbus.backlog import Backlog

SEQ = 30


def _pinned(i: Any, b: Backlog) -> Any:
    """The queued held_back event of the post with a person's mark, as nats_port and the gate give it: queued in
    the inbox, held by the gate; the bus's cursor has passed it, the durable position stays before it."""
    old = next(e for e in i._waiting() if e.held_back)
    old.mark = b.pin("home", SEQ)
    backlog.queued(old.mark)
    i._foreign._pin(old)
    b.handled("home", SEQ)
    assert backlog.load_marks(b.path).seq.get("home", 0) < SEQ
    return old


def test_a_held_back_event_the_take_drops_as_superseded_lets_the_durable_position_pass(
        env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 7, #1638: the post is held, the owner's "Once" releases it (request_ok queued, the gate lets the
    mark go); the agent's read drops the old held_back event in `_batch` and is handed the request_ok. The durable
    position is past the post now."""
    post = _post()
    i = _setup(env, monkeypatch, post)
    b = Backlog(tmp_path / "m.json", {})

    async def run() -> list[Any]:
        held = await _hold(i, post)
        _pinned(i, b)
        assert await i._foreign.for_model(held.ask, OWNER_ID, "two") is False   # "Once": released
        return await _read_all(i)
    got = asyncio.run(run())
    assert [e.request_ok for e in got if e.post.id == post.id] == [True]
    assert backlog.load_marks(b.path).seq == {"home": SEQ}, "a dropped held_back event kept the position (#1638)"


def test_a_held_back_event_the_digest_drops_as_stale_lets_the_durable_position_pass(
        env: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 7, #1638: the channel pusher took the held_back event and held it for the digest (dealt with:
    acknowledged, as server._push_delivered does); the owner's "Once" releases the post; the digest leaves the old
    item out as stale and sends nothing. The durable position is past the post once the agent has the request_ok."""
    post = _post()
    i = _setup(env, monkeypatch, post)
    b = Backlog(tmp_path / "m.json", {})
    pusher = channel.Pusher(digest_sec=0)
    sent: list[Any] = []

    async def send(tag: Any) -> bool:
        sent.append(tag)
        return True
    monkeypatch.setattr(pusher, "send", send)
    pusher.stale = lambda item: i.superseded(item["event"])

    async def run() -> None:
        held = await _hold(i, post)
        _pinned(i, b)
        taken = await i.take(timeout_sec=0.05)
        assert [e.held_back for e in taken] == [True]
        pusher.held.append({"kind": taken[0].kind, "event": taken[0]})
        await i.ack(taken, typing=False)                 # held for the digest: dealt with
        assert await i._foreign.for_model(held.ask, OWNER_ID, "two") is False   # "Once": released
        await pusher._send_digest()
        assert backlog.load_marks(b.path).seq.get("home", 0) < SEQ   # released, and not with the agent yet
        assert [e.request_ok for e in await _read_all(i)] == [True]
    asyncio.run(run())
    assert sent == [] and pusher.held == []
    assert backlog.load_marks(b.path).seq == {"home": SEQ}, "a held_back item the digest dropped kept the position"
