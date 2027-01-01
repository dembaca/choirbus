"""#1892: the fail-open cases of `_event_items` no row pinned before the split - the own-events
filter on `posts`, the agents-read failure and the self_me failure. Each shown red under its own
break, one at a time and restored."""

from __future__ import annotations

import test_crown_after_sleep as after_sleep
from fakes import WORK
from test_crown_after_sleep import BOT, HUMAN

from choirbus import identity, server
from choirbus.mmjson import post_of
from choirbus.websocket_inbox import ClassifiedEvent

home = after_sleep.home  # the fixture: a home whose crown has lapsed, its client wired as _get_client


def _post(pid: str, user: str, message: str, root: str = "", at: int = 1000):
    return post_of({"id": pid, "user_id": user, "root_id": root, "channel_id": WORK,
                    "message": message, "create_at": at})


async def test_an_own_event_before_a_post_keeps_the_slim_posts_aligned(home, monkeypatch):
    """#1892: own events are filtered out of `posts`, so the slim iterator stays aligned with the
    events that consume it; with the filter gone the own post shifts every later item's post."""
    own = _post("o" * 26, BOT, "own stall")
    human = _post("h" * 26, HUMAN, "deploy now?", at=2000)
    home.posts = [own, human]
    events = [ClassifiedEvent(kind="stall", post=own), ClassifiedEvent(kind="watched_channel", post=human)]
    items = await server._event_items(events, False)
    assert [i["kind"] for i in items] == ["stall", "watched_channel"]
    assert items[1]["post"]["message"] == "deploy now?"


async def test_an_unreadable_agents_list_still_hands_the_events_over(home, monkeypatch):
    """#1892: the agents read fails open - log, empty set, nobody counts as an agent; the events
    still come, and an agent's post is from_agent False where the read works it is True."""
    home._agents.add(BOT)
    post = _post("a" * 26, BOT, "status")
    home.posts = [post]
    events = [ClassifiedEvent(kind="watched_channel", post=post)]
    control = await server._event_items(events, False)
    assert control[0]["from_agent"] is True

    async def boom(user_ids):
        raise RuntimeError("down")

    monkeypatch.setattr(home, "agents", boom)
    items = await server._event_items(events, False)
    assert items[0]["from_agent"] is False


async def test_an_unreadable_own_id_asks_no_questions_and_marks_nothing(home, monkeypatch):
    """#1892: self_me fails open - log, uid empty: no exception, asks.questions is never asked, so
    no answer is marked expired and no advice is given."""
    root = "r" * 26
    post = _post("p" * 26, HUMAN, "yes", root=root)
    home.posts = [post]
    events = [ClassifiedEvent(kind="watched_channel", post=post)]
    asked: list[str] = []
    real = server.asks.questions
    monkeypatch.setattr(server.asks, "questions", lambda uid: asked.append(uid) or real(uid))

    class _Me:
        id = BOT

    async def me_ok(client):
        return _Me()

    monkeypatch.setattr(identity, "self_me", me_ok)
    await server._event_items(events, False)
    assert asked and asked[0] == BOT

    asked.clear()

    async def me_down(client):
        raise RuntimeError("down")

    monkeypatch.setattr(identity, "self_me", me_down)
    items = await server._event_items(events, False)
    assert asked == []
    assert all("expired" not in i and "advice" not in i for i in items)
