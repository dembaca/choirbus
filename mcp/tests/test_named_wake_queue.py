"""RT-6.14 step 8 (#1698) with the queue `/v1/wake` judges (RT-6.2 step 4, #1510): whether a post
names an agent that is awake, so it wakes only that one, is fixed as the post arrives; all else
is judged anew at each check."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from choirbus import a2a, lease, server, tasks, threadread
from choirbus.websocket_inbox import WebSocketInbox

from fakes import WORK
import test_listener_opens_inbox as listener
from test_listener_opens_inbox import EMPTY, OTHER, PERSON, UID, Fresh

fresh = listener.fresh  # the hook API over an inbox never opened
REAL_IN_MY_THREAD = server._in_my_thread
NAMED = "n" * 26
PID = "a" * 26
ROOT = "h"  # the fixture's HELLO: this agent's own thread


class Here:
    """The roster: whether the named agent is awake now; and whether the threads are this agent's."""

    awake = True


@pytest.fixture
def here(fresh: Fresh, monkeypatch: pytest.MonkeyPatch) -> Iterator[Here]:
    out = Here()
    monkeypatch.setattr(tasks, "live_roster",
                        lambda: ("agent-me", {"agent-named": "agent-named"} if out.awake else {}))
    tasks.note_agents({"agent-me": UID, "agent-peer": OTHER, "agent-named": NAMED})

    async def agents(ids: Any) -> set[str]:
        return {OTHER, NAMED} & set(ids)

    async def mine(_item: Any, _uid: str) -> bool:
        return True

    monkeypatch.setattr(fresh.client, "agents", agents)
    monkeypatch.setattr(server, "_in_my_thread", mine)
    yield out
    tasks.note_agents({})


def arrive(fresh: Fresh, message: str, user: str = OTHER, root: str = "r" * 26, props: Any = None) -> None:
    fresh.post(PID, message, fresh.now - 1000, user=user)
    fresh.client.posts[0] |= {"root_id": root, "props": props or {}}


async def test_named_awake_at_arrival_and_idle_later_wakes_nobody_and_comes_with_the_digest(
        fresh: Fresh, here: Here, monkeypatch: pytest.MonkeyPatch) -> None:
    arrive(fresh, "@agent-named rebase")
    assert await fresh.woken(tries=2) == EMPTY
    here.awake = False
    assert await fresh.wake() == EMPTY
    monkeypatch.setenv("CB_LISTEN_DIGEST_SEC", "1")
    await asyncio.sleep(1.1)
    got = await fresh.wake()
    assert (got["wake"], got["reason"], got["count"]) == (True, "digest", 1), got
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == [PID]


async def test_named_asleep_at_arrival_wakes_the_thread(fresh: Fresh, here: Here) -> None:
    here.awake = False
    arrive(fresh, "@agent-named rebase")
    got = await fresh.woken(tries=2)
    assert (got["wake"], got["reason"]) == (True, "addressed"), got
    here.awake = True  # fixed at arrival: it coming back takes nothing back
    assert await fresh.wake() == got


@pytest.mark.parametrize("word", ["BLOCKED", "NO", "CANCEL"])
async def test_a_blocked_no_or_cancel_post_still_wakes_the_starter(fresh: Fresh, here: Here, word: str,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_my_roots", {ROOT})
    arrive(fresh, f"{word} @agent-named", root=ROOT, props={"a2a": {"v": 1, "kind": word}})
    got = await fresh.woken(tries=2)
    assert got["wake"], got


async def test_after_a_restart_the_post_is_read_and_judged_again(
        fresh: Fresh, here: Here, monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing is kept in a file and nothing was collected: the next server's backfill brings the
    post again, and it is judged by the roster of then."""
    arrive(fresh, "@agent-named rebase")
    assert await fresh.woken(tries=2) == EMPTY
    await fresh.inbox.close()
    here.awake = False
    again = WebSocketInbox(client=fresh.client, watched_channel_ids={WORK}, source=fresh.source)
    monkeypatch.setattr(server, "_inbox", again)
    got = await fresh.woken(tries=2)
    assert got["wake"], got
    assert [e.post.id for e in await again.wait_for_events(timeout_sec=1)] == [PID]
    await again.close()


async def test_a_post_for_the_holder_wakes_me_once_the_crown_moved_to_me(
        fresh: Fresh, here: Here, monkeypatch: pytest.MonkeyPatch) -> None:
    """A person's plain post, queued while another holds the 👑."""
    crown = [False]
    monkeypatch.setattr(lease, "wakes_as_crown", lambda _uid: crown[0])

    async def not_mine(_item: Any, _uid: str) -> bool:
        return False

    monkeypatch.setattr(server, "_in_my_thread", not_mine)
    arrive(fresh, "where are we?", user=PERSON, root="")
    assert await fresh.woken(tries=2) == EMPTY
    crown[0] = True
    got = await fresh.wake()
    assert got["wake"], got


# --- RT-6.2 step 4, RT-6.14 step 8 (#1858): an older thread that cannot be read after a restart ---


@pytest.fixture
def unreadable(here: Here, monkeypatch: pytest.MonkeyPatch) -> None:
    async def lost(_client: Any, _root: str) -> Any:
        raise RuntimeError("not in this session's memory")

    monkeypatch.setattr(server, "_in_my_thread", REAL_IN_MY_THREAD)
    monkeypatch.setattr(threadread, "read", lost)


def said(message: str, word: str = "") -> dict[str, Any]:
    return {"a2a": a2a.annotate(message, kind=word)} if word else {}


async def pushes(fresh: Fresh) -> bool:
    """What the channel push decides for the one queued post."""
    [event] = [e for e in fresh.inbox.unhanded() if e.post.id == PID]
    [item] = await server._wake_items([event])
    return await server._push_addressed(item)


@pytest.mark.parametrize(("message", "word"), [("RESULT the build is green", "RESULT"),
                                               ("@agent-named rebase, please", ""),
                                               ("RESULT @agent-named done", "RESULT")])
async def test_an_fyi_post_or_one_for_another_in_an_unread_thread_comes_with_the_digest(
        fresh: Fresh, unreadable: None, monkeypatch: pytest.MonkeyPatch, message: str, word: str) -> None:
    arrive(fresh, message, props=said(message, word))
    assert await fresh.woken(tries=2) == EMPTY
    assert not await pushes(fresh)
    monkeypatch.setenv("CB_LISTEN_DIGEST_SEC", "1")
    await asyncio.sleep(1.1)
    got = await fresh.wake()
    assert (got["wake"], got["reason"], got["count"]) == (True, "digest", 1), got
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == [PID]


@pytest.mark.parametrize(("message", "word", "user"), [
    ("who has the key?", "", OTHER), ("TASK rebase the branch", "TASK", OTHER),
    ("BLOCKED @agent-named needs the key", "BLOCKED", OTHER), ("NO @agent-named not mine", "NO", OTHER),
    ("CANCEL @agent-named stop", "CANCEL", OTHER), ("RESULT I merged it", "RESULT", PERSON),
    ("@agent-named is right", "", PERSON),
])
async def test_what_may_wait_on_this_agent_still_wakes_in_doubt(
        fresh: Fresh, unreadable: None, message: str, word: str, user: str) -> None:
    arrive(fresh, message, user=user, props=said(message, word))
    got = await fresh.woken(tries=2)
    assert (got["wake"], got["reason"]) == (True, "addressed"), got
    assert await pushes(fresh)


async def test_the_long_poll_leaves_the_fyi_post_of_an_unread_thread_too(fresh: Fresh, unreadable: None) -> None:
    arrive(fresh, "RESULT the build is green", props=said("RESULT the build is green", "RESULT"))
    assert await fresh.woken(tries=2) == EMPTY
    assert await fresh.wake(listener.LONG_POLL) == EMPTY


@pytest.mark.parametrize(("marks", "wakes"), [
    ({}, False),
    ({"kind": "dm"}, True), ({"kind": "mention"}, True), ({"to": a2a.ALL}, True),
    ({"guest": True}, True), ({"lobby": True}, True),  # no digest there
])
async def test_an_fyi_post_of_an_unread_thread_still_wakes_where_it_is_addressed_or_has_no_digest(
        fresh: Fresh, unreadable: None, marks: dict[str, Any], wakes: bool) -> None:
    item = {"kind": "watched_channel", "from_agent": True, "intent": a2a.FYI,
            "post": {"id": PID, "root_id": "r" * 26, "message": "RESULT done"}, **marks}
    assert await server._push_addressed(item) is wakes
