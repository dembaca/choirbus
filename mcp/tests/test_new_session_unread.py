"""#1670 (RT-6.2 step 1): a new session is told of nothing that was posted before it began. The
home's older posts, which the bridge's history still holds, are no unread message for it, and the
turn end's count agrees with what wait_for_events hands over."""

from __future__ import annotations

from typing import Any

import pytest
from fakes import WORK, FakeBus, FakeRegistrar
from test_nats_port import ME, FakeNats, _settings, arrive
from test_people_over_nats import _att, all_on
from test_planb_gate5_replay import HOUR_MS, MM1, MM2, MM3, History, _now, _raw

from choirbus import compose, hookapi, server, watermark
from choirbus.natsbus import Message
from choirbus.nats_port import NatsEvents, NatsPort
from choirbus.websocket_inbox import WebSocketInbox


class _Session:
    """A session over NATS whose home holds `old` posts in the bridge's history, from its start on:
    the inbox the hooks count and wait_for_events reads."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, posts: list[dict[str, Any]]) -> None:
        inner = FakeBus(FakeRegistrar())
        inner.registrar.session = None  # no bot (ADR-032)
        inner.token = None
        inner.work_channel_name = "home"
        self.history = History(posts)
        self.port = NatsPort(_settings(), ("home",), echo_wait=0.5)  # type: ignore[arg-type]
        fake = all_on(FakeNats(self.port))
        fake.attestations[ME] = _att()
        fake.approvers.add("dembaca")  # the person's mention is the agent's to answer
        self.port.use_bus(fake)
        self.port._history = self.history  # type: ignore[method-assign]
        self.client = compose.Remembered(self.port)  # type: ignore[arg-type]
        monkeypatch.setattr(server, "_get_client", lambda: self.client)
        self.inbox = WebSocketInbox(client=self.client, watched_channel_ids={WORK},  # type: ignore[arg-type]
                                    source=NatsEvents(self.port))
        monkeypatch.setattr(server, "_inbox", self.inbox)

    def start(self) -> None:
        """What compose.start_nats does once the bus has the session's name."""
        compose._keep_state_key(self.client, self.port)

    async def turn_end(self) -> tuple[int, list[str]]:
        """The Stop hook's count (GET /v1/pending), then what wait_for_events hands over."""
        count = (await hookapi.pending(self.client, {}, {}))[1]["count"]
        events = await self.inbox.wait_for_events(timeout_sec=0.1, max_events=100)
        return count, [e.post.id for e in events]


def _old(pid: str, hours: float, message: str = "older news") -> dict[str, Any]:
    return _raw(pid, _now() - int(hours * HOUR_MS), message=message)


async def test_a_new_session_in_a_home_with_older_posts_has_nothing_unread(
        monkeypatch: pytest.MonkeyPatch) -> None:
    s = _Session(monkeypatch, [_old(MM1, 5), _old(MM2, 2, f"@{ME} from before you"), _old(MM3, 0.1)])
    # anything at all in the home since the session began makes the home read: its own HELLO does
    await arrive(s.port, "home", ME, 10, Message("post", "HELLO"))
    s.start()
    try:
        await s.inbox.ensure_connected()
        assert await s.turn_end() == (0, [])
    finally:
        await s.inbox.close()


async def test_a_post_after_the_session_began_counts_and_is_handed_over(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Also one that came before the first wait_for_events opened the inbox (#450)."""
    posts = [_old(MM1, 2)]
    s = _Session(monkeypatch, posts)
    posts.append(_raw(MM2, _now() + 5, message=f"@{ME} your task"))
    await arrive(s.port, "home", ME, 10, Message("post", "HELLO"))
    s.start()
    try:
        await s.inbox.ensure_connected()
        assert await s.turn_end() == (1, [MM2])
    finally:
        await s.inbox.close()


async def test_a_restarted_session_keeps_what_came_while_it_was_down(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A later server of the session goes on from the first one's start, not from its own: a
    mention written between the two, in a lane with no mark yet, is still unread."""
    first = _Session(monkeypatch, [])
    first.port._born_ms -= 3 * HOUR_MS
    first.start()
    await first.inbox.close()
    s = _Session(monkeypatch, [_old(MM1, 4, f"@{ME} before you"), _old(MM2, 2, f"@{ME} while you were down")])
    s.start()
    await arrive(s.port, "home", ME, 10, Message("post", "HELLO"))
    try:
        await s.inbox.ensure_connected()
        assert await s.turn_end() == (1, [MM2])
    finally:
        await s.inbox.close()


def test_marks_kept_by_an_older_version_get_no_start() -> None:
    """A session that already has marks was not born now: no start is written into them."""
    watermark.advance(ME, WORK, "", 5)
    watermark.born(ME, 10)
    assert watermark.at(ME, watermark.BORN) == 0 and watermark.at(ME, WORK) == 5
