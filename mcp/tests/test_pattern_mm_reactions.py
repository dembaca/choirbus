"""RT-6.62 step 9 (#807): the watch reads the home's posts (`posts_after`); a person's post (a Mattermost id) that an
agent of the order marked 👀 over NATS is taken, though the bridge's history shows no bot's reaction (#845). The
real NatsPort; only the bridge's history is faked."""

from __future__ import annotations

import pytest
from reply_world import PERSON_POST, _world
from test_nats_port_mm_reactions import OTHER, _react, _row, _serve

from choirbus import opencall, stall


@pytest.fixture
def watch(monkeypatch: pytest.MonkeyPatch) -> object:
    port, _inner, _fake = _world(monkeypatch)
    _serve(port, monkeypatch, [_row()])
    port._saw_mm(PERSON_POST, "home")
    monkeypatch.setattr(opencall, "counted", lambda taker, author: taker == OTHER)
    monkeypatch.setattr(opencall, "is_call", lambda p: True)
    monkeypatch.setattr(opencall, "trusted_by_any", lambda author: True)
    return port


async def _open(port: object) -> bool:
    (post,) = [p for p in await port.posts_after(0) if p.id == PERSON_POST]  # type: ignore[attr-defined]
    return stall._untaken(post, {})


async def test_the_watch_skips_a_persons_post_another_agent_marked_eyes(watch: object) -> None:
    assert await _open(watch)
    await _react(watch)  # type: ignore[arg-type]
    assert not await _open(watch)
    await _react(watch, "unreaction")  # type: ignore[arg-type]
    assert await _open(watch)
