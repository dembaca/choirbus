"""The open call's edges (RT-6.62 step 7, #807): a call judged before the bus is synced, a thread that cannot be
read, the 👀 that comes only with the call, the order without guests, the question to a former 👑, the mark
`answers_ask_of` and RT-6.21's answer in an `ad-hoc` home.

On the worlds of test_pattern_open_call.py (agent-a oldest, this agent, agent-b; all the owner's).
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World
from test_pattern_crown import T0, ad_hoc, alices_host, coordinator, w  # noqa: F401 — the fixtures
from test_pattern_open_call import (OWNER_POST, Chat, _agents, _as, _Eyes, _inbox, _reply, _settled, _uid, call,  # noqa: F401
                                     judged_as, three)  # noqa: F401 — `three` a fixture

from choirbus import a2a, asks, channel, follow, lease, life, opencall, receipt, server, threadread
from choirbus.model import BusNotFound, Mark, Post, Reaction, Thread
from choirbus.websocket_inbox import ClassifiedEvent


async def _until(what: Any, sec: float = 3.0) -> None:
    deadline = time.monotonic() + sec
    while not what():
        assert time.monotonic() < deadline, "not reached in time"
        await asyncio.sleep(0.02)


@pytest.mark.parametrize("case", ["call", "awake-thread", "untrusted"])
async def test_a_post_judged_before_the_bus_is_synced_is_judged_at_the_first_look_with_the_order(
        three: World, monkeypatch: pytest.MonkeyPatch, case: str) -> None:  # noqa: F811
    """RT-6.62 step 7: after a reconnect the order is empty until the bus is synced. A post judged then is noted
    unchecked and wakes nobody yet; the first look with the order judges it: a call goes to the first agent (its
    held posts re-judged), a reply in an awake agent's thread stays that agent's (no longer followed, its held post
    judged again as any post: on_left), an untrusted author gets the watch's answer."""
    monkeypatch.setattr(opencall, "WAIT_SEC", 0.3)
    rejudged: list[int] = []
    left: list[str] = []

    async def rejudge() -> None:
        rejudged.append(1)

    async def let_go(post_id: str) -> None:
        left.append(post_id)

    monkeypatch.setattr(opencall, "_on_due", [rejudge])
    monkeypatch.setattr(opencall, "_on_left", [let_go])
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
        assert left == ([post.id] if case == "awake-thread" else [])
        assert opencall.followed(post.id) == (case == "untrusted")


async def test_a_reply_held_as_a_call_before_the_sync_wakes_the_threads_agent_once_it_is_none(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 step 7: on agent-b's server, the owner's reply in agent-b's thread comes before the bus is synced
    (noted unchecked) and the thread cannot be read at the push: held as the open call's. The first look with the
    order finds it no call; the held post is judged again as any post, in doubt waking: agent-b wakes for it."""
    async def unread(*_a: Any, **_k: Any) -> Any:
        raise BusNotFound("no")

    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    monkeypatch.setattr(threadread, "read", unread)
    home = next(iter(await lease.routes(three.port)))
    root = Post(id=f"n1:{HOME}:5", channel_id=home, user_id=NAME_B, message="RESULT: built", create_at=1)
    reply = Post(id=f"n1:{HOME}:6", channel_id=home, root_id=root.id, user_id=OWNER_POST, message="any news?",
                 create_at=5)
    chat = Chat(posts=(root, reply))
    _as(three, NAME_B)
    server._my_threads.clear()
    monkeypatch.setattr(lease, "_user_id", _uid(NAME_B))
    three.fake.synced = False
    await opencall.judge(chat, reply, {home})
    assert opencall.followed(reply.id)
    item = _item(reply, home)
    assert await server._push_reason(item) == ""  # held: the open call's
    woken: list[Any] = []

    async def recheck(wakes: Any, pushed: Any = None) -> int:
        woken.extend([i for i in list(held.held) if await wakes(i)])
        return len(woken)

    held = SimpleNamespace(held=[item], recheck=recheck)
    monkeypatch.setattr(server, "_pusher", held)
    three.fake.synced = True
    assert await opencall.step(chat, reply) == opencall.DONE
    assert not opencall.followed(reply.id) and woken == [item]


async def test_a_post_naming_only_a_gone_agent_before_the_sync_is_judged_at_the_first_look(
        three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: before the bus is synced the roster cannot tell whether the agent a post names is here. The
    post is noted unchecked all the same; the first look with the order finds the named agent gone and passes the
    call to the first agent, so it is not lost when every server reconnects at once."""
    post = call(message="@" + "g" * 25 + " please fix the build")
    chat = Chat(posts=(post,))
    _as(three, NAME_A)
    three.fake.synced = False
    await opencall.judge(chat, post, {"work"})
    [t.cancel() for t in opencall._tasks.values()]
    assert opencall.followed(post.id) and not opencall.wakes(post)
    three.fake.synced = True
    assert await opencall.step(chat, post, opencall._calls[post.id].since + 1) != opencall.DONE
    assert opencall.wakes(post) and lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN


async def test_the_first_look_reads_a_thread_again_that_failed_before_the_sync(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: a reply's thread could not be read while the bus was away (before the sync); the first look
    with the order reads it again rather than the session's memory of the failure: the thread is agent-b's, awake,
    so the reply is no call and wakes no second agent."""
    root = call(by=NAME_B, message="RESULT: built")
    reply = _reply(root)

    class Away(Chat):
        async def thread(self, post_id: str) -> Thread:
            if not three.fake.synced:
                raise BusNotFound("away")
            return await super().thread(post_id)

    chat = Away(posts=(root, reply))
    _as(three, NAME_A)
    three.fake.synced = False
    await opencall.judge(chat, reply, {"work"})
    [t.cancel() for t in opencall._tasks.values()]
    three.fake.synced = True
    assert await opencall.step(chat, reply, opencall._calls[reply.id].since + 10) == opencall.DONE
    assert not opencall.wakes(reply)


async def test_a_sync_during_the_judging_read_leaves_the_post_unchecked(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: the bus is synced while `judge` still reads a reply's thread, read with the order still
    empty (no awake agent known yet). The order counts as it was before the read: the reply is noted unchecked and
    wakes nobody, not judged a call by a read that knew no agent."""
    root = call(by=NAME_B, message="RESULT: built")
    reply = _reply(root)

    class Syncing(Chat):
        async def thread(self, post_id: str) -> Thread:
            three.fake.synced = True
            return await super().thread(post_id)

    _as(three, NAME_A)
    three.fake.synced = False
    await opencall.judge(Syncing(posts=(root, reply)), reply, {"work"})
    [t.cancel() for t in opencall._tasks.values()]
    assert opencall._calls[reply.id].unchecked and not opencall.wakes(reply)


async def test_an_order_read_only_after_65_seconds_starts_the_pass_on_then(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: a call noted before the sync, the order readable only 65 s later: the pass-on counts from
    that first look, so the later agents are not due at once (two answers), this agent only 30 s after it."""
    out = {}
    for name in (NAME_ME, NAME_B):
        opencall.reset()
        _as(three, name)
        three.fake.synced = False
        post = call()
        chat = Chat(posts=(post,))
        await opencall.judge(chat, post, {"work"})
        [t.cancel() for t in opencall._tasks.values()]
        three.fake.synced = True
        since = opencall._calls[post.id].since
        out[name] = [await opencall.step(chat, post, since + 65), await opencall.step(chat, post, since + 96)]
    assert out == {NAME_ME: [opencall.WAITING, opencall.PASSED], NAME_B: [opencall.WAITING, opencall.WAITING]}


async def test_back_to_coordinator_the_looks_end_without_the_watchs_answer(three: World) -> None:  # noqa: F811
    """RT-6.62 steps 6 and 7: the home turns back to `coordinator` while a call is followed; the looks end there
    (the crown takes the post), and the watch posts no "No agent has taken this post" once the wait is over."""
    post = call()
    chat = Chat(posts=(post,))
    _as(three, NAME_A)
    opencall.note(post, 0.0)
    coordinator(60)
    assert not lease._no_crown_now()
    assert await opencall.step(chat, post, 95) == opencall.DONE
    await opencall.drain()
    assert chat.sent == []
    assert not opencall.followed(post.id)  # forgotten: a later switch to ad-hoc follows it anew
    ad_hoc(70)
    await opencall.judge(chat, post, {"work"})
    [t.cancel() for t in opencall._tasks.values()]
    assert opencall.followed(post.id)


async def test_a_short_connection_loss_does_not_end_the_looks(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: after a lost connection `ad-hoc` is in doubt until the login service's replay is through
    (follow.lost); a look then neither ends the call nor passes it on. Once the replay is through the second agent's
    turn comes as before: the call is not lost when every server reconnects at once."""
    post = call()
    chat = Chat(posts=(post,))
    _as(three, NAME_ME)
    await opencall.judge(chat, post, {"work"})
    [t.cancel() for t in opencall._tasks.values()]
    since = opencall._calls[post.id].since
    follow.replayed()
    follow.lost()
    assert not lease._no_crown_now()
    assert await opencall.step(chat, post, since + 35) == opencall.WAITING
    assert opencall.followed(post.id) and not opencall.wakes(post)
    follow.delivered(0, first=True)
    assert await opencall.step(chat, post, since + 36) == opencall.WAITING  # the pass-on counts from here
    assert await opencall.step(chat, post, since + 67) == opencall.PASSED
    assert opencall.wakes(post)


async def test_after_a_long_doubt_the_later_agents_are_not_due_at_once(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: `ad-hoc` in doubt for 65 s (a lost connection, the replay not through); the first look after it
    counts the pass-on anew, so this agent and agent-b are not both due at once (two answers), this agent 30 s
    after that look."""
    out = {}
    for name in (NAME_ME, NAME_B):
        opencall.reset()
        _as(three, name)
        post = call()
        chat = Chat(posts=(post,))
        opencall.note(post, 0.0)
        follow.replayed()
        follow.lost()
        looks = [await opencall.step(chat, post, 10)]
        follow.delivered(0, first=True)
        looks += [await opencall.step(chat, post, 75), await opencall.step(chat, post, 106)]
        out[name] = looks
    assert out == {NAME_ME: [opencall.WAITING, opencall.WAITING, opencall.PASSED],
                   NAME_B: [opencall.WAITING, opencall.WAITING, opencall.WAITING]}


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
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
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


async def test_a_yes_in_an_unreadable_thread_wakes_the_present_agent_whose_open_ask_is_its_root(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 step 7's error rows: agent-b, awake, asked; its thread cannot be read and is not yet among the threads
    it knows it posted in. A person's yes under its ask is its own all the same (the session's open asks name the
    root): agent-b wakes for it."""
    async def unread(*_a: Any, **_k: Any) -> Any:
        raise BusNotFound("no")

    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    monkeypatch.setattr(threadread, "read", unread)
    home = next(iter(await lease.routes(three.port)))
    root = Post(id=f"n1:{HOME}:5", channel_id=home, user_id=NAME_B, kind=a2a.ASK, message="deploy?", create_at=1)
    yes = Post(id=f"n1:{HOME}:6", channel_id=home, root_id=root.id, user_id=OWNER_POST, message="yes", create_at=5)
    monkeypatch.setattr(asks, "is_open", lambda uid, pid: uid == NAME_B and pid == root.id)
    woken = await _pushed(three, monkeypatch, _NoThread(posts=(root, yes)), yes, home, names=(NAME_B,))
    assert woken[NAME_B][0]


SEEN = a2a.receipt_reaction(Mark.SEEN)


def _receipts_to(monkeypatch: pytest.MonkeyPatch, chat: _Eyes, name: str) -> None:
    receipt.reset()
    chat.me = name
    monkeypatch.setattr(receipt, "_client", chat)
    monkeypatch.setattr(receipt, "pushes", lambda: True)


async def test_a_post_held_when_ad_hoc_began_gets_the_first_agents_eyes_and_stays_with_it(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 step 7: a post held for the digest when `ad-hoc` begins is judged as a call then (server._adhoc_began),
    after its arrival, which owed no receipt. The first agent's hand-over owes its 👀, so the second agent, 31 s
    later, finds it taken: one answer, not two."""
    post = call()
    chat = _Eyes(posts=(post,))
    _as(three, NAME_A)
    _receipts_to(monkeypatch, chat, NAME_A)
    life.turn(False)
    await opencall.judge(chat, post, {"work"})
    assert opencall.wakes(post)
    opencall.hand_over(chat, post.id)
    life.turn(True)
    await _settled()
    life.turn(False)
    assert [r.emoji_name for r in chat.reacts] == [SEEN]
    _as(three, NAME_ME)
    opencall.reset()
    opencall.note(post, 0.0)
    assert await opencall.step(chat, post, 31) == opencall.TAKEN


async def test_a_call_passed_on_owes_no_eyes_until_it_goes_to_the_model(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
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
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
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
        three: World, monkeypatch: pytest.MonkeyPatch, replies: int) -> None:  # noqa: F811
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


# --- faults that would hit a person: each test names the mutation it catches ----------------------------------------

async def test_the_first_agent_gives_its_eyes_at_the_take_up_and_the_call_stays_with_it(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 step 7: the first agent in the order has the call from its arrival; its receipt owes the 👀
    (receipt._plain_owes for WAKE_OPEN) and the take-up gives it (opencall.unhanded is only for a call passed
    on), so the next agent's look at 31 s finds it taken. Catches: no 👀 owed for an open call, or every call
    counted unhanded: each call would wander on every 30 s and get several answers."""
    from choirbus import identity

    given: list[str] = []

    async def react(post_id: str, emoji: str) -> None:
        given.append(emoji)

    monkeypatch.setattr(three.port, "add_reaction", react)
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    home = await lease.home_id(three.port)
    post = call(channel_id=home)
    _as(three, NAME_A)
    receipt.reset()
    life.turn(False)
    await identity.self_me(three.port)
    opencall.note(post, 0.0)
    await receipt.arrived(three.port, post, NAME_A, False)  # type: ignore[arg-type]
    life.turn(True)
    await _settled()
    life.turn(False)
    assert given == [SEEN]
    _as(three, NAME_ME)
    opencall.reset()
    opencall.note(post, 0.0)
    chat = Chat(posts=(post,), reactions=(Reaction(NAME_A, post.id, SEEN),))
    assert await opencall.step(chat, post, 31) == opencall.TAKEN  # type: ignore[arg-type]
    assert not opencall.wakes(post)


async def test_a_guest_of_the_home_is_not_in_the_open_calls_order(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: an agent of another home, a member here as a guest and present longer than all, is not in
    the order: the call wakes agent-a, never the guest. Catches: the order without the stated-home check
    (NatsPort.open_order), which would hand a person's call to an agent of another home."""
    guest = "g" * 25
    _agents(three, {guest: 50})
    three.fake.homes[guest] = "other-home"  # type: ignore[attr-defined]
    post = call()
    assert opencall.eligible(post.user_id) == [NAME_A, NAME_ME, NAME_B]
    assert judged_as(three, guest, post) == ""
    assert judged_as(three, NAME_A, post) == lease.WAKE_OPEN


async def test_a_question_routed_to_the_former_crown_is_held_back_not_a_task(three: World) -> None:  # noqa: F811
    """Decision b of #807: an older peer's question to this agent as the home's 👑 is gated by the inbox (data
    only) and answered once by the server. Catches: the gate dropped, which would hand it to the model as a task
    for a coordinator the home does not have."""
    question = Post(id=f"n1:{HOME}:20", channel_id="work", user_id=NAME_A, kind=a2a.ASK,
                    message=f"{a2a.symbol(Mark.QUESTION)} @{NAME_ME}")
    chat = Chat()
    inbox = _inbox(three, NAME_ME, chat)
    event = ClassifiedEvent(kind="mention", post=question)
    await inbox._open_call(event)
    await asyncio.gather(*list(inbox._gate_tasks))
    assert event.gated and chat.sent == [(opencall.NO_COORDINATOR, question.id)]


async def test_a_yes_under_a_gone_agents_result_answers_no_ask(three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 step 7: a person's reply under a gone agent's post that is no `ASK` is an open call without
    `answers_ask_of`. Catches: the mark on the root of any agent, which would have the woken agent refuse a
    plain follow-up as another's approval."""
    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    home = next(iter(await lease.routes(three.port)))
    root = Post(id=f"n1:{HOME}:5", channel_id=home, user_id="g" * 25, kind="RESULT", message="built", create_at=1)
    yes = Post(id=f"n1:{HOME}:6", channel_id=home, root_id=root.id, user_id=OWNER_POST, message="yes, and x?",
               create_at=5)
    woken = await _pushed(three, monkeypatch, Chat(posts=(root, yes)), yes, home, names=(NAME_A,))
    assert woken == {NAME_A: (channel.CROWN, True, None)}


def test_answers_ask_of_goes_when_the_post_no_longer_wakes_as_the_open_call() -> None:
    """RT-6.62 step 7: a held post marked `answers_ask_of` and re-judged once another agent took the call loses the
    mark with `open_call`. Catches: the mark not withdrawn, which would tell an agent a stale ask is answered."""
    item = {"post": {"id": "p"}, "open_call": True, server.ANSWERS_ASK_OF: "g" * 25}
    server._mark_crown(item, "", lease.WAKE_OPEN)
    assert "open_call" not in item and server.ANSWERS_ASK_OF not in item


async def test_the_watchs_inbox_tells_the_thread_a_named_agent_is_gone(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.21 in an `ad-hoc` home: a post naming a gone agent is an open call, and the inbox of the server that
    answers still tells its thread the agent is gone. Catches: that answer dropped in `ad-hoc` (no 👑 answers it,
    so the person would never learn it)."""
    from choirbus import departed

    gone = departed.Departure(username="g" * 25, since_ms=0, bye=True, post_id="")
    told: list[list[Any]] = []

    async def check(*_a: Any, **_k: Any) -> tuple[list[Any], list[Any]]:
        return [gone], [gone]

    async def tell(_client: Any, _post: Any, _uid: str, found: list[Any]) -> None:
        told.append(found)

    monkeypatch.setattr(departed, "check", check)
    monkeypatch.setattr(departed, "tell", tell)
    inbox = _inbox(three, NAME_A, Chat())
    event = ClassifiedEvent(kind="watched_channel", post=call(message=f"@{'g' * 25} please fix the build"))
    await inbox._departed(event)
    await asyncio.gather(*list(inbox._gate_tasks))
    assert told == [[gone]] and not event.departed


class _FailedBridgeRead(Chat):
    """A person's thread whose read through the bridge failed: nats_port._history_thread gives the asked root with
    no posts; the session's NATS memory still holds the thread."""

    def __init__(self, memory: tuple[Post, ...]) -> None:
        super().__init__(posts=())
        self.memory = memory

    async def thread(self, post_id: str) -> Thread:
        return Thread(post_id)

    def thread_in_memory(self, root: str) -> list[Post]:
        return list(self.memory)


async def test_a_failed_bridge_read_is_not_read_and_the_memory_counts(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7's error rows: a thread read through the bridge that comes back without its root (the read
    failed) is not read: the session's memory counts (agent-b's post there keeps the reply its own), and the root is
    not read again for UNREAD_SEC."""
    root = Post(id="mmroot0000000000000000000d", channel_id="work", user_id=OWNER_POST, message="the build",
                create_at=999_000)
    by_b = Post(id=f"n1:{HOME}:30", root_id=root.id, channel_id="work", user_id=NAME_B, message="on it",
                create_at=1_000_000)
    chat = _FailedBridgeRead((root, by_b))
    opencall._unread.pop(root.id, None)
    posts, _reacts = await opencall._root_reads(chat, root.id)
    assert by_b in posts and root.id in opencall._unread
    assert by_b in await opencall._thread_posts(chat, root.id)
