"""The open call and the counted `ACK` in an `ad-hoc` home (RT-6.62 steps 7 and 8, ADR-026 point 5, #807).

While the home owner's `ad-hoc` counts here (pattern.no_crown) nobody holds the crown, so a person's plain post, or a
`TASK` that names nobody, would wake nobody. Instead it is an *open call*: a root post in the home, with no agent
named, by a person or a peer agent (`is_call`). It wakes exactly one agent, marked `open_call`: the first awake agent
in the open call's order (lease.open_order: presence start, oldest first, then NATS name) whose attested circle
trusts the author (`eligible`). Every server reads the same presence cards and login records, so all compute the same
list, and only the chosen one's server wakes its agent (`wakes`, read by lease.plain_wake).

The pass-on (`step`, run by `arrived`'s timer on each server): the agent at place k of the list is woken WAIT_SEC * k
after the post unless an agent of the order marked it 👀 (its receipt, the agent has it) or a counted `ACK` is in its
thread (`taken`). After the last place the watch (the first of the home owner's agents in the order, awake or not:
`watch`) answers the thread once that no agent took it, naming its author; with nobody eligible at once. A post by
someone no agent of the order trusts wakes no model: the watch answers its thread once with RT-6.16 step 4's line
for no crown holder (gate.no_crown_text). Two servers that briefly both think they watch post at most twice.

The counted `ACK` (step 8, `counted`): only a take (tasks.TAKES) by an agent whose attested circle trusts the call's
author takes it; an older host's agent is judged by its attestation like any other (ADR-026 point 5). server._claimed
reads the thread after the post and answers `taken_by` where a counted one came first.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING

from . import a2a, gate, lease, stats, tasks
from .model import Mark

if TYPE_CHECKING:
    from .model import Post
    from .port import ChatPort

log = logging.getLogger(__name__)

WAIT_SEC = 30.0  # the pass-on: no 👀 and no counted ACK within this long, the next agent is woken (ADR-026 point 5)
KEPT = 256       # open calls followed and woken here, the oldest goes first
NONE_LEFT_KEY = "OPENCALL"  # gate's once-per-thread record for "no agent took it"
PASSED, NONE_LEFT, TAKEN, WAITING, DONE = "passed", "none-left", "taken", "waiting", "done"

_due: dict[str, None] = {}  # posts the pass-on reached this agent with (insertion order = age)
_tasks: dict[str, asyncio.Task[None]] = {}
_on_due: list[Callable[[], Awaitable[None]]] = []


def reset() -> None:
    """Forget everything (tests)."""
    _due.clear()
    for t in _tasks.values():
        t.cancel()
    _tasks.clear()


def on_due(fn: Callable[[], Awaitable[None]]) -> None:
    """server.py: re-judge the held posts when the pass-on reaches this agent (as lease.on_crown)."""
    _on_due.append(fn)


def _anchor(author: str) -> str:
    """The anchor whose trust the call needs: a person's own, an agent's owner by its login record ('' unknown)."""
    if author.startswith(lease.PERSON):
        return author[len(lease.PERSON):]
    got = lease.agent_circle(author)
    return got[0] if got is not None else ""


def is_call(post: Post) -> bool:
    """RT-6.62 step 7: a root post in the home naming no agent, by a person, or a peer agent's `TASK`; never a
    bridge's copy (the original is the call) or a system post."""
    if post.root_id or not post.id or post.type or tasks.mirrored(post) or a2a.system(post):
        return False
    if tasks.mentions(post.message):
        return False
    return post.user_id.startswith(lease.PERSON) or post.kind == "TASK"


def eligible(author: str) -> list[str]:
    """The agents an open call by `author` may wake, in order: awake (lease.asleep_names), not the author, and
    trusting the author by their attested circle."""
    anchor = _anchor(author)
    if not anchor:
        return []
    asleep = lease.asleep_names()
    return [name for name, _owner, circle in lease.open_order()
            if name != author and name not in asleep and anchor in circle]


def trusted_by_any(author: str) -> bool:
    """Some agent of the order, awake or not, trusts the author: else the post is untrusted (RT-6.16 step 4)."""
    anchor = _anchor(author)
    return bool(anchor) and any(anchor in circle for _n, _o, circle in lease.open_order())


def watch() -> str:
    """The watch's server (RT-6.62 step 9's order): the first of the home owner's agents in the open call's
    order, awake or not; '' when none is known."""
    owner = _home_owner()
    return next((name for name, own, _c in lease.open_order() if owner and own == owner), "")


def _home_owner() -> str:
    from . import pattern  # here: pattern imports follow, which imports lease

    return pattern.home_owner()


def wakes(post: Post) -> bool:
    """Whether the open call wakes this session for `post` now: it is the first eligible agent, or the pass-on
    reached it (`step`)."""
    if not is_call(post):
        return False
    me = lease.own_name()
    names = eligible(post.user_id)
    return bool(me) and me in names and (names.index(me) == 0 or post.id in _due)


def counted(taker: str, root_author: str) -> bool:
    """RT-6.62 step 8: an `ACK` by `taker` counts for a call by `root_author`: the taker's attested circle trusts
    the author. One without a usable record counts nothing."""
    anchor = _anchor(root_author)
    got = lease.agent_circle(taker) if taker != root_author else None
    return bool(anchor) and got is not None and anchor in got[1]


async def taken(client: ChatPort, post: Post) -> bool:
    """An agent of the order marked the call 👀, or a counted take is in its thread."""
    agents = {name for name, _o, _c in lease.open_order()}
    seen = a2a.receipt_reaction(Mark.SEEN)
    if any(r.emoji_name == seen and r.user_id in agents for r in await client.reactions(post.id)):
        return True
    return any(p.kind in tasks.TAKES and p.id != post.id and counted(p.user_id, post.user_id)
               for p in (await client.thread(post.id)).posts)


def _mark_due(pid: str) -> None:
    _due[pid] = None
    while len(_due) > KEPT:
        del _due[next(iter(_due))]


async def step(client: ChatPort, post: Post, now: float | None = None) -> str:
    """One look at an open call: TAKEN, PASSED (this agent is woken now), NONE_LEFT (the watch answered),
    WAITING (look again later) or DONE (nothing more for this server)."""
    now = time.time() if now is None else now
    names, me = eligible(post.user_id), lease.own_name()
    place = names.index(me) if me in names else -1
    is_watch = bool(me) and watch() == me
    if place <= 0 and not is_watch:
        return DONE
    if await taken(client, post):
        return TAKEN
    age = now - post.create_at / 1000
    if place > 0 and post.id not in _due and age >= WAIT_SEC * place:
        _mark_due(post.id)
        await _passed(client, post)
        return PASSED
    if is_watch and age >= WAIT_SEC * len(names):
        await none_left(client, post)
        return NONE_LEFT
    return WAITING if is_watch or (place > 0 and post.id not in _due) else DONE


async def _passed(client: ChatPort, post: Post) -> None:
    from . import receipt  # here: receipt imports lease

    receipt.owe_open_call(client, post)
    for fn in _on_due:
        try:
            await fn()
        except Exception as exc:  # noqa: BLE001 — the post waits for the digest then
            log.info("the open call's pass-on did not re-judge the held posts: %s", exc)


async def none_left(client: ChatPort, post: Post) -> None:
    """RT-6.62 step 7: no agent took the call: the watch says so once in its thread, naming its author."""
    uid = lease.own_name()
    if not gate.first_reply(uid, post.id, NONE_LEFT_KEY):
        return
    who = await gate.author_name(client, post)
    await _system_reply(client, post, f"No agent took this post by {who}: none is free for it now (RT-6.62).",
                        uid, NONE_LEFT_KEY)


async def untrusted(client: ChatPort, post: Post) -> None:
    """RT-6.62 step 7, ADR-026 point 5: a post by someone no agent trusts wakes no model; the watch answers its
    thread once with RT-6.16 step 4's line for no crown holder."""
    uid = lease.own_name()
    if not gate.first_reply(uid, post.id):
        return
    text = await gate.no_crown_text(client, await gate.author_name(client, post))
    await _system_reply(client, post, text, uid, "REPLIED")


async def _system_reply(client: ChatPort, post: Post, text: str, uid: str, key: str) -> None:
    """A system reply (RT-6.16 step 9: it wakes no agent); one not posted lets the next look try again."""
    try:
        stats.record("post", chars=len(text), w="other")
        await client.post(text, channel_id=post.channel_id or None, root_id=post.root_id or post.id,
                          props={a2a.system_key(): True})
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — tried again at the next look
        log.info("the open call's answer was not posted in %s: %s", post.id, exc)
        gate.forget_reply(uid, post.root_id or post.id, key)


# Decision b of #807 (RT-6.62 step 7): an older peer still routes a question to this withdrawn agent as its 👑.
NO_COORDINATOR = "No coordinator in this home: its pattern is ad-hoc, nobody holds the crown. Ask your human (RT-6.62)."
NO_COORDINATOR_KEY = "NOCOORD"


def coordinator_question(post: Post) -> bool:
    """An agent's question routed to this agent as the home's 👑 (ask mode `coordinator`, RT-6.25 step 3): an ask
    whose head is the question mark, which only such a question carries (server._post_ask, older hosts alike)."""
    head = post.message.split("@", 1)[0]
    return (not post.user_id.startswith(lease.PERSON) and post.kind == a2a.ASK
            and a2a.symbol(Mark.QUESTION) in head)


async def no_coordinator(client: ChatPort, post: Post) -> None:
    """Decision b (#807): answer such a question once in its thread; it is no task. Never raises."""
    uid = lease.own_name()
    try:
        if gate.first_reply(uid, post.root_id or post.id, NO_COORDINATOR_KEY):
            await _system_reply(client, post, NO_COORDINATOR, uid, NO_COORDINATOR_KEY)
    except Exception as exc:  # noqa: BLE001 — the question is gated all the same
        log.info("open call: the question %s not answered: %s", post.id or None, exc)


async def arrived(client: ChatPort, post: Post, home: Collection[str]) -> None:
    """A live post in a channel of `home`: while `ad-hoc` counts, an untrusted call is answered by the watch, a
    trusted one followed here until it is taken, passed to this agent or answered as not taken. Never raises."""
    try:
        if post.channel_id not in home or not lease._no_crown_now() or not is_call(post):
            return
        if not trusted_by_any(post.user_id):
            if post.user_id.startswith(lease.PERSON) and watch() == lease.own_name():
                await untrusted(client, post)
            return
        if post.id not in _tasks and await step(client, post) == WAITING:
            _follow(client, post)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the post is as it was without the open call
        log.info("open call: post %s not followed: %s", post.id or None, exc)


def _follow(client: ChatPort, post: Post) -> None:
    async def run() -> None:
        try:
            for _ in range(64):  # bounded: the order changes, a call is never followed for ever
                await asyncio.sleep(WAIT_SEC / 3)
                if await step(client, post) != WAITING:
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the call ends here; the watch's reminders follow (step 9)
            log.info("open call: following %s ended: %s", post.id, exc)
        finally:
            _tasks.pop(post.id, None)

    while len(_tasks) >= KEPT:
        _tasks.pop(next(iter(_tasks))).cancel()
    _tasks[post.id] = asyncio.get_running_loop().create_task(run())
