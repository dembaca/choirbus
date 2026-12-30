"""The open call's one-time answers and its end (RT-6.62 step 7, ADR-026 point 5): an answer claimed but not posted
(the look cancelled, the host gone between claim and post) frees its claim, two answers rather than none. "No agent
took it" comes with the next look (`_follow`); the untrusted author's and the "no coordinator" answer have no looks
of their own: they come when the post is judged again (read back, a held post when `ad-hoc` begins), which these
tests call by hand. A call once taken stays taken, whatever read comes last, and is never told nobody took it; two
judgings of one post keep the first.

On the worlds of test_pattern_open_call.py (agent-a oldest, this agent, agent-b; all the owner's).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, World
from test_pattern_crown import T0, ad_hoc, alices_host, coordinator, w  # noqa: F401 — the fixtures
from test_pattern_open_call import NAME_GONE, OWNER_POST, Chat, _as, _reply, call, three  # noqa: F401 — `three`

from choirbus import a2a, gate, opencall
from choirbus.model import Mark, Post, Reaction, Thread

LIMIT_SEC = 5.0  # every wait here ends by this, whatever the code does


def _question() -> Post:
    return Post(id=f"n1:{HOME}:20", user_id=NAME_A, kind=a2a.ASK, message=f"{a2a.symbol(Mark.QUESTION)} @{NAME_B}")


def _answer(kind: str) -> tuple[Post, Any]:
    """The post each one-time answer is for, and the call that gives it (none_left, untrusted, no_coordinator)."""
    if kind == "none-left":
        post = call()
        return post, lambda chat: opencall.none_left(chat, post, True)
    if kind == "untrusted":
        post = call(by="hu:stranger")
        return post, lambda chat: opencall.untrusted(chat, post)
    post = _question()
    return post, lambda chat: opencall.no_coordinator(chat, post)


class Stuck(Chat):
    """A chat whose post never returns: the look is under way between its claim and its post."""

    def __init__(self, posts: tuple[Post, ...] = ()) -> None:
        super().__init__(posts)
        self.posting = asyncio.Event()

    async def post(self, message: str, **kw: Any) -> Post:
        self.posting.set()
        await asyncio.Event().wait()
        raise AssertionError("not reached")


async def _stuck(post: Post, answer: Any) -> asyncio.Task[Any]:
    chat = Stuck((post,))
    task = asyncio.get_running_loop().create_task(answer(chat))
    await asyncio.wait_for(chat.posting.wait(), LIMIT_SEC)
    return task


@pytest.mark.parametrize("kind", ["none-left", "untrusted", "no-coordinator"])
async def test_an_answer_whose_look_is_cancelled_before_it_is_posted_is_posted_by_a_later_look(
        three: World, kind: str) -> None:  # noqa: F811
    """RT-6.62 step 7: the look is cancelled between the claim and the post: the claim goes with it, the next
    look posts the answer (two answers beat none)."""
    _as(three, NAME_A)
    post, answer = _answer(kind)
    task = await _stuck(post, answer)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, LIMIT_SEC)
    chat = Chat(posts=(post,))
    await asyncio.wait_for(answer(chat), LIMIT_SEC)
    assert len(chat.sent) == 1


@pytest.mark.parametrize("kind", ["none-left", "untrusted", "no-coordinator"])
async def test_an_answer_claimed_by_a_host_gone_before_its_post_is_posted_once_the_claim_lapses(
        three: World, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 step 7: the host ends between the claim and the post (the state file as it was then): a look right
    after posts nothing (another server of the agent may still be posting), one after the claim's short lifetime
    posts the answer, not never."""
    _as(three, NAME_A)
    post, answer = _answer(kind)
    task = await _stuck(post, answer)
    path = gate._path(NAME_A)
    on_disk = path.read_text()  # what the host left when it ended
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    path.write_text(on_disk)
    soon = Chat(posts=(post,))
    await asyncio.wait_for(answer(soon), LIMIT_SEC)
    assert soon.sent == []
    later, now = Chat(posts=(post,)), time.time()
    monkeypatch.setattr(gate.time, "time", lambda: now + 600)
    await asyncio.wait_for(answer(later), LIMIT_SEC)
    assert len(later.sent) == 1
    again = Chat(posts=(post,))  # posted: the claim now holds for good
    monkeypatch.setattr(gate.time, "time", lambda: now + 6000)
    await asyncio.wait_for(answer(again), LIMIT_SEC)
    assert again.sent == []


async def test_a_call_once_taken_stays_taken_when_an_older_or_failed_read_ends_last(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: a look's read is slow; meanwhile the hand-over's read finds agent-b's 👀: the call is taken.
    The slow read then ends with nothing, and a later one fails: the call stays taken, never handed over again."""
    post = call()
    eyes = Reaction(NAME_B, post.id, a2a.receipt_reaction(Mark.SEEN))

    class Slow(Chat):
        def __init__(self) -> None:
            super().__init__(posts=(post,))
            self.reads, self.go = 0, asyncio.Event()

        async def reactions(self, post_id: str) -> list[Reaction]:
            self.reads += 1
            if self.reads == 1:  # the look's read, older than the one that sees the 👀
                await self.go.wait()
                return []
            if self.reads == 2:
                return [eyes]
            raise RuntimeError("the bus away")

    _as(three, NAME_A)
    opencall.note(post, 0.0)
    assert opencall.wakes(post)
    chat = Slow()
    look = asyncio.get_running_loop().create_task(opencall.step(chat, post, 5.0))
    while chat.reads < 1:
        await asyncio.sleep(0)
    assert not await asyncio.wait_for(opencall.still_open(chat, post.id), LIMIT_SEC)
    chat.go.set()
    await asyncio.wait_for(look, LIMIT_SEC)
    assert not opencall.wakes(post)
    assert not await asyncio.wait_for(opencall.still_open(chat, post.id), LIMIT_SEC)
    assert not opencall.wakes(post)


async def test_two_judgings_of_one_post_keep_the_first(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: the live judging of a reply reads its thread before the sync (the order empty) and slowly;
    the read-back judging after the sync notes the call checked and due. The slow one, ending last, leaves it so."""
    root = call(by=NAME_GONE, message="the build")
    reply = _reply(root)

    class Slow(Chat):
        def __init__(self) -> None:
            super().__init__(posts=(root, reply))
            self.reading, self.go = asyncio.Event(), asyncio.Event()

        async def thread(self, post_id: str) -> Thread:
            self.reading.set()
            await self.go.wait()
            return await super().thread(post_id)

    _as(three, NAME_A)
    three.fake.synced = False
    slow = Slow()
    live = asyncio.get_running_loop().create_task(opencall.judge(slow, reply, {"work"}))
    await asyncio.wait_for(slow.reading.wait(), LIMIT_SEC)
    three.fake.synced = True
    await asyncio.wait_for(opencall.judge(Chat(posts=(root, reply)), reply, {"work"}), LIMIT_SEC)
    assert opencall.wakes(reply)
    slow.go.set()
    await asyncio.wait_for(live, LIMIT_SEC)
    [t.cancel() for t in opencall._tasks.values()]
    assert not opencall._calls[reply.id].unchecked and opencall.wakes(reply)


async def test_a_taken_call_is_never_told_nobody_took_it_when_later_reads_fail(three: World) -> None:  # noqa: F811
    """RT-6.62 step 7: the hand-over's read finds agent-b's 👀 (the call taken); every later read fails. The looks
    find it taken, end there, and the watch never says that no agent took it."""
    post = call()

    class Flaky(Chat):
        fail = False

        async def reactions(self, post_id: str) -> list[Reaction]:
            if self.fail:
                raise RuntimeError("the bus away")
            return [Reaction(NAME_B, post.id, a2a.receipt_reaction(Mark.SEEN))]

    _as(three, NAME_A)
    chat = Flaky(posts=(post,))
    opencall.note(post, 0.0)
    assert not await asyncio.wait_for(opencall.still_open(chat, post.id), LIMIT_SEC)
    chat.fail = True
    got = [await asyncio.wait_for(opencall.step(chat, post, t), LIMIT_SEC) for t in (40.0, 100.0, 130.0)]
    assert got == [opencall.TAKEN] * 3 and chat.sent == []
