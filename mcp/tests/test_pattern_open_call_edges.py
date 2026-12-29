"""The open call's edges (RT-6.62 step 7, #807): a call judged before the bus is synced, a thread that cannot be
read, the 👀 that comes only with the call, the order without guests, the question to a former 👑, the mark
`answers_ask_of` and RT-6.21's answer in an `ad-hoc` home.

On the worlds of test_pattern_open_call.py (agent-a oldest, this agent, agent-b; all the owner's).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World
from test_pattern_crown import T0, ad_hoc, alices_host, coordinator, w  # noqa: F401 — the fixtures
from test_pattern_open_call import OWNER_POST, Chat, _as, _Eyes, _reply, _settled, _uid, call, three  # noqa: F401 — `three` a fixture

from choirbus import a2a, channel, lease, life, opencall, receipt, server, threadread
from choirbus.model import BusNotFound, Mark, Post, Thread
from choirbus.websocket_inbox import ClassifiedEvent


async def _until(what: Any, sec: float = 3.0) -> None:
    deadline = time.monotonic() + sec
    while not what():
        assert time.monotonic() < deadline, "not reached in time"
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("case", ["call", "awake-thread", "untrusted"])
async def test_a_post_judged_before_the_bus_is_synced_is_judged_at_the_first_look_with_the_order(
        three: World, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    """RT-6.62 step 7: after a reconnect the order is empty until the bus is synced. A post judged then is noted
    unchecked and wakes nobody yet; the first look with the order judges it: a call goes to the first agent (its
    held posts re-judged), a reply in an awake agent's thread stays that agent's, an untrusted author gets the
    watch's answer."""
    monkeypatch.setattr(opencall, "WAIT_SEC", 0.3)
    rejudged: list[int] = []

    async def rejudge() -> None:
        rejudged.append(1)

    monkeypatch.setattr(opencall, "_on_due", [rejudge])
    root = call(by=NAME_B, message="RESULT: built")
    post = {"call": call(), "awake-thread": _reply(root), "untrusted": call(by="hu:stranger")}[case]
    chat = Chat(posts=(root, post) if case == "awake-thread" else (post,))
    _as(three, NAME_A)
    three.fake.synced = False
    await opencall.judge(chat, post, {"work"})
    assert not opencall.wakes(post) and not chat.sent
    three.fake.synced = True
    await _until(lambda: post.id not in opencall._tasks or opencall.wakes(post))
    await opencall.drain()
    if case == "call":
        assert opencall.wakes(post) and rejudged
        assert lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN
    else:
        assert not opencall.wakes(post) and not rejudged
        assert len(chat.sent) == (1 if case == "untrusted" else 0)


def _item(post: Post, home: str) -> Any:
    item = server._PushItem({"kind": "watched_channel", "from_trusted_human": True, channel.CHANNEL_ID: home,
                             "post": {"id": post.id, "root_id": post.root_id, "message": post.message}})
    item.event = ClassifiedEvent(kind="watched_channel", post=post)
    return item


async def _pushed(world: World, monkeypatch: pytest.MonkeyPatch, chat: Any, post: Post, home: str,
                  names: tuple[str, ...] = (NAME_A, NAME_ME, NAME_B)) -> dict[str, tuple[str, Any, Any]]:
    """On each agent's server: the post judged as it arrives, then the push's reason and marks (unsure=True, as
    the push asks)."""
    out = {}
    for name in names:
        _as(world, name)
        opencall.reset()
        server._my_threads.clear()
        server._my_roots.clear()
        await opencall.judge(chat, post, {home})
        monkeypatch.setattr(lease, "_user_id", _uid(name))
        item = _item(post, home)
        out[name] = (await server._push_reason(item), item.get("open_call"), item.get("answers_ask_of"))
    return out


class _NoThread(Chat):
    """A thread neither the bus nor the session's memory holds the root of."""

    async def thread(self, post_id: str) -> Thread:
        raise BusNotFound("not in this session's NATS memory")

    def thread_in_memory(self, root: str) -> list[Post]:
        return [p for p in self.posts if p.id != root]


async def test_a_reply_whose_root_cannot_be_read_wakes_one_marked_answers_ask_of_unknown(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7's error rows: a person's reply in a thread whose root cannot be read is, in doubt, a call: it
    wakes one agent, not every agent unsure of its thread, marked `answers_ask_of` "unknown" (it may answer an
    ask; it approves nothing)."""
    async def unread(*_a: Any, **_k: Any) -> Any:
        raise BusNotFound("no")

    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    monkeypatch.setattr(threadread, "read", unread)
    home = next(iter(await lease.routes(three.port)))
    root = Post(id=f"n1:{HOME}:5", channel_id=home, user_id="g" * 25, kind=a2a.ASK, message="deploy?", create_at=1)
    yes = Post(id=f"n1:{HOME}:6", channel_id=home, root_id=root.id, user_id=OWNER_POST, message="yes", create_at=5)
    woken = await _pushed(three, monkeypatch, _NoThread(posts=(root, yes)), yes, home)
    assert woken == {NAME_A: (channel.CROWN, True, opencall.UNKNOWN), NAME_ME: ("", None, None),
                     NAME_B: ("", None, None)}


SEEN = a2a.receipt_reaction(Mark.SEEN)


def _receipts_to(monkeypatch: pytest.MonkeyPatch, chat: _Eyes, name: str) -> None:
    receipt.reset()
    chat.me = name
    monkeypatch.setattr(receipt, "_client", chat)
    monkeypatch.setattr(receipt, "pushes", lambda: True)


async def test_a_call_passed_on_owes_no_eyes_until_it_goes_to_the_model(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: the pass-on brings the call to this agent while its turn runs; no 👀 is owed for it yet,
    neither in memory nor on disk, so the turn's end, a restart or a turn back to `coordinator` gives no 👀 for a
    call no model has (another agent would stop on it). Its hand-over owes it."""
    post = call()
    chat = _Eyes(posts=(post,))
    _as(three, NAME_ME)
    _receipts_to(monkeypatch, chat, NAME_ME)
    receipt.restore(chat, NAME_ME)  # type: ignore[arg-type]
    life.turn(True)
    opencall.note(post, 0.0)
    assert await opencall.step(chat, post, 31) == opencall.PASSED  # type: ignore[arg-type]
    await _settled()
    path = receipt._path(NAME_ME)
    assert post.id not in receipt._owed and not (path and path.exists() and post.id in path.read_text())
    life.turn(False)
    await _settled()
    assert [r for r in chat.reacts if r.emoji_name == SEEN] == []
    opencall.hand_over(chat, post.id)  # type: ignore[arg-type]
    life.turn(True)
    await _settled()
    life.turn(False)
    assert [r.user_id for r in chat.reacts if r.emoji_name == SEEN] == [NAME_ME]


async def test_a_push_that_does_not_wake_the_agent_hands_the_call_over_to_nobody(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: the pass-on brought the call here, but the push's reason says it does not wake this agent
    (here: its channel is no route of the home): it has not gone to the model, so no 👀 is owed for it."""
    post = call()
    chat = _Eyes(posts=(post,))
    _as(three, NAME_ME)
    _receipts_to(monkeypatch, chat, NAME_ME)
    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    monkeypatch.setattr(lease, "_user_id", _uid(NAME_ME))
    opencall.note(post, 0.0)
    assert await opencall.step(chat, post, 31) == opencall.PASSED  # type: ignore[arg-type]
    assert await server._push_reason(_item(post, post.channel_id)) == ""
    assert opencall.unhanded(post.id) and post.id not in receipt._owed


class _SlowBoth(Chat):
    """A thread and its reactions the bridge gives slowly (a Mattermost thread of a NatsPort)."""

    async def thread(self, post_id: str) -> Thread:
        await asyncio.sleep(60)
        return await super().thread(post_id)

    async def reactions(self, post_id: str) -> list[Any]:
        await asyncio.sleep(60)
        return []


@pytest.mark.parametrize("replies", [1, 10])
async def test_replies_in_a_slow_thread_hold_the_inbox_one_read_bound_in_all(
        three: World, monkeypatch: pytest.MonkeyPatch, replies: int) -> None:
    """RT-6.62 step 7's error row: the thread and its root's reactions are read together, so a reply holds the
    inbox READ_SEC at most, not once for each read; and a root whose thread was not read is not read again for a
    while, so ten replies in that thread hold it no longer than one (here with the bound at 0.5 s)."""
    monkeypatch.setattr(opencall, "READ_SEC", 0.5)
    root = call(by=NAME_B, message="RESULT: built")
    chat = _SlowBoth(posts=(root,))
    _as(three, NAME_A)
    started = time.monotonic()
    for i in range(replies):
        reply = Post(id=f"n1:{HOME}:{50 + i}", channel_id="work", root_id=root.id, user_id=OWNER_POST,
                     message="any news?", create_at=2_000_000 + i)
        await opencall.judge(chat, reply, {"work"})
        assert opencall.wakes(reply)  # in doubt a call, to the first agent
    assert time.monotonic() - started < 0.85
