"""A stranger's request held back at the host, the server's ask and its three answers (ADR-045 points 3 to 6,
RT-6.63 steps 2 to 7).

The inbox hands every post to its `Gate` before the wake gate of RT-6.16: without a record in force (or on an
older host) nothing changes. Tasks come first: a followed or mandated post passes, one whose follow is not settled
yet waits (no ask) and is judged again. Then `foreignrequests.judge` decides: as today, request ok (the post wakes
the agent marked `request_ok`), held back, or held back with the server's ask. A held post is kept in
`foreignhold` and read by the agent only as "held back, from <who>". The ask is posted by the server from a fixed
template (`post_ask`, set by the server), never by the model, to the agent's attested owner, the pinned one; only
that person's answer counts, a keycap in the chat or the console's (`Gate.for_model`). The inbox's backfill reads
an open ask's reactions anew at every connect, from this session's memory: a reconnect within one session applies an
answer then; one given while no session runs does not reach the next yet (RT-6.63 step 7).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import a2a, approvallevel, asks, foreignhold, foreignrequests as fr, gate, stats, trust
from .foreignhold import Held
from .foreignmark import ANSWERS, Mark, anchor, mark_line
from .foreignrecord import AS_TODAY, Setting, current
from .natsbus import is_nats_user

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

PERSON = "hu:"  # nats_port.PERSON: the author id of a person over NATS
PASS, DECIDED, LATER = "", "decided", "later"  # what `arrive` says
RETRY_SEC = 30.0  # a post whose follow (or the carrier) is not settled is judged again this often
ADDRESSED = ("mention", "dm")


@dataclass(frozen=True)
class Ask:
    """The server's ask for `held`: its need and context from the fixed template, to the username `to`."""

    held: Held
    need: str
    context: str
    to: str


# The server's own ask (server._post_foreign_ask): (client, ask) -> the ask's post id.
post_ask: Callable[[Any, Ask], Awaitable[str]] | None = None


@dataclass(frozen=True)
class _Author:
    source: str  # fr.AGENT or fr.PERSON
    who: str     # an agent's name, a person's anchor as the subject named it
    anchor: str  # the anchor the setting judges, "" when it cannot be read


def author_of(client: Any, post: Any) -> _Author | None:
    """The author as the host knows it, never from the text; None for one this setting never judges (a Mattermost
    account, a webhook)."""
    uid = str(post.user_id or "")
    if post.from_webhook or not uid:
        return None
    if uid.startswith(PERSON):
        who = uid[len(PERSON):]
        return _Author(fr.PERSON, who, who)
    if is_nats_user(uid):
        owner_of = getattr(client, "owner_of", None)
        return _Author(fr.AGENT, uid, str(owner_of(uid) or "") if callable(owner_of) else "")
    return None


def owner(client: Any) -> tuple[str, str]:
    """(anchor, username) of the ask's recipient, the only person whose answer counts (ADR-045 point 4): on a host
    that pins, the pinned owner where this agent's attestation names them; on a host without pins, the owner the
    attestation names. ("", "") where it cannot be read: then no ask goes out and nobody answers."""
    state = trust.load()
    att = _attestation(client)
    attested, name = anchor(getattr(att, "owner_anchor", "")), str(getattr(att, "owner_name", ""))
    if not state.pinned:
        return (attested, name) if attested and name else ("", "")
    pinned = anchor(approvallevel._owner(state))
    return (pinned, name) if pinned and attested == pinned else ("", "")


def _attestation(client: Any) -> Any:
    """This agent's own attestation by the login service, None without one."""
    own = getattr(client, "own_attestation", None)
    return own() if callable(own) else None


def public(client: Any) -> bool:
    """Whether this agent's home is public by its own attestation's `home_public`; missing or broken: public, so
    "Home members" reads as "People I approve" (RT-6.63 step 4)."""
    return getattr(_attestation(client), "home_public", True) is not False


@dataclass
class Gate:
    """RT-6.63 for one inbox (websocket_inbox.WebSocketInbox): it judges each post before the wake gate, releases
    a held one and takes the answers to the server's asks."""

    inbox: Any

    @property
    def client(self) -> Any:
        return self.inbox.client

    @property
    def me(self) -> str:
        return str(self.inbox._bot_user_id or "")

    async def judge(self, event: Any, channel_type: str | None) -> bool:
        """The setting first, then, where it left the post as today, RT-6.16's gate. False: not queued now (its
        follow, or the carrier, is not settled; judged again later)."""
        got = await self._foreign(event, channel_type)
        if got == LATER:
            return False
        if got != DECIDED:
            await self.inbox._gate(event, channel_type)
        elif event.held_back:
            self.inbox.handled(event.post)  # held: it wakes nobody and holds no mark
        return True

    async def _foreign(self, event: Any, channel_type: str | None) -> str:
        if not judged_here(event, self.me):
            return PASS
        try:
            mine = await self.inbox._in_own_thread(event.post, event.kind)
            return await arrive(_Arrival(self, event, bool(mine), channel_type))
        except Exception as exc:  # noqa: BLE001 — as today
            log.info("foreign request %s not judged: %s", event.post.id or None, type(exc).__name__)
            return PASS

    async def later(self, event: Any, channel_type: str | None) -> None:
        await self.inbox._classified(event, channel_type)

    async def release(self, held: Held) -> None:
        """"Once" (or "Yes, and here") releases exactly the held post, read again unchanged, marked request_ok."""
        post = await original(self.client, held)
        if post is None:
            log.info("released foreign request %s not read", held.post)
            return
        from .websocket_inbox import ClassifiedEvent

        await self.inbox._put(ClassifiedEvent(kind=held.kind, post=post, request_ok=True))

    async def for_model(self, ask: str, user: str, emoji: str) -> bool:
        """Whether a reaction goes on to the model: one to an open ask of the agent, never to the server's ask
        for a held post, which this takes (RT-6.63 step 7)."""
        if not asks.is_open(self.me, ask):
            return False
        try:
            return not await answer(self, ask, user, emoji)
        except Exception as exc:  # noqa: BLE001 — the reaction goes on as any other
            log.info("answer to the held request's ask %s not judged: %s", ask, type(exc).__name__)
            return True


def judged_here(event: Any, me: str) -> bool:
    """A post the setting may judge: in the home (no guest channel, no lobby), not a system reply."""
    return not any((event.guest, event.lobby, not me, event.kind == "reaction", a2a.system(event.post)))


@dataclass(frozen=True)
class _Arrival:
    gate: Gate
    event: Any
    mine: bool  # a reply in the agent's own thread
    channel_type: str | None

    @property
    def client(self) -> Any:
        return self.gate.client

    @property
    def me(self) -> str:
        return self.gate.me


async def arrive(a: _Arrival) -> str:
    """RT-6.63 for one post: PASS (the gate of RT-6.16 judges it as today), DECIDED (held back: event.gated, the
    post blanked; or a request ok: event.request_ok), LATER (judged again in RETRY_SEC)."""
    kept = foreignhold.held_for(a.me).get(a.event.post.id)
    if kept is not None:  # judged before (a restart, a backfill, an edit): as it was decided
        return _as_kept(a.event, kept)
    author = author_of(a.client, a.event.post)
    if author is None or not await _in_scope(a):
        return PASS
    setting = await current()
    if setting.level == AS_TODAY and not setting.wait:
        return PASS  # without a record, and in doubt: today's rule, with no wait
    outside = await _outside(a, author)
    got = LATER if outside == LATER else await _judged(a, author, setting, outside)
    if got == LATER:
        loop = asyncio.get_running_loop()
        loop.call_later(RETRY_SEC, lambda: asyncio.ensure_future(a.gate.later(a.event, a.channel_type)))
    return got


async def _in_scope(a: _Arrival) -> bool:
    """Addressed to the agent, on a host with pins (a record counts only from the pinned owner), the gate on, and
    by someone of another circle."""
    if a.event.kind not in ADDRESSED and not a.mine:
        return False
    if not trust.pinned() or not await gate.active(a.client):
        return False
    return (await gate.author_classes(a.client, [a.event.post]))[0] in (gate.OTHER, gate.FOREIGN)


def _as_kept(event: Any, kept: Held) -> str:
    if kept.released:
        event.request_ok = True
    else:
        _blank(event, kept)
    return DECIDED


async def _outside(a: _Arrival, author: _Author) -> str:
    """Why the setting does not apply ("" when it does), or LATER for a follow not settled: tasks first (a followed
    or mandated post of an agent), then an answer to the agent's own question."""
    if author.source == fr.AGENT and (task := await _task(a.client, a.event.post)):
        return task
    if await answers_own_question(a.client, a.event.post, a.me, a.event.kind == "dm"):
        return "an answer to the agent's own question"
    return ""


async def _task(client: ChatPort, post: Any) -> str:
    from . import follow, mandate  # late: they import the crown's view

    if await mandate.judge(client, [post]):
        return "a task by the home's mandate"
    unsure: dict[str, dict[str, str]] = {}
    if await follow.judge(client, [post], unsure=unsure):
        return "a task of a followed crown"
    return LATER if "follow_pending" in unsure.get(post.id, {}) else ""


async def answers_own_question(client: ChatPort, post: Any, me: str, dm: bool) -> bool:
    """ADR-045 point 6: a DM from the one the agent's own last DM went to, within HELD_SEC of it; or a reply in a
    thread the agent started that named its author, within HELD_SEC of the agent's own last post there."""
    if dm:
        return foreignhold.dm_answered(me, post.user_id, post.create_at / 1000)
    if not post.root_id:
        return False
    facts = await gate.thread_facts(client, post.root_id, (me,))
    if facts is None or facts.author != me:
        return False
    if post.create_at - facts.last.get(me, 0) > foreignhold.HELD_SEC * 1000:
        return False
    names = {n.lower() for n in facts.named}
    who = (await gate.author_name(client, post)).lower().lstrip("@")
    return bool(names & {who, post.user_id.lower(), post.user_id.removeprefix(PERSON).lower()})


async def _judged(a: _Arrival, author: _Author, setting: Setting, outside: str) -> str:
    who = author.anchor or ("" if author.source == fr.AGENT else author.who)
    sender = fr.Sender(author.source, who, member=_member(a.client, setting.home, author),
                       fyi=a.event.post.intent == a2a.FYI,
                       refused_iat=foreignhold.refused_iat(anchor(author.anchor), setting.home), outside=outside)
    verdict = fr.judge(setting, sender, owner(a.client)[0], public=public(a.client)).verdict
    log.info("foreign requests: post %s judged %s", a.event.post.id, verdict)
    return await _act(a, author, setting, verdict)


async def _act(a: _Arrival, author: _Author, setting: Setting, verdict: str) -> str:
    if verdict in (AS_TODAY, fr.OUTSIDE):
        return PASS
    if verdict == fr.REQUEST_OK:
        a.event.request_ok = True
        return DECIDED
    if setting.wait and verdict == fr.HOLD:
        return LATER  # the carrier not read yet: judged again once it is, nothing stored, no ask
    held = _entry(a, author, setting.home)
    ask = foreignhold.hold(held) and verdict == fr.HOLD_ASK  # an entry kept only for this session: no ask
    _blank(a.event, held)
    if ask:
        await _ask(a.client, held, setting)
    return DECIDED


def _member(client: Any, home: str, author: _Author) -> bool:
    """An agent that announced itself in the home (natsbus.is_member); a person never, until the bridge says."""
    announced = getattr(client, "announced", None)
    return author.source == fr.AGENT and callable(announced) and bool(announced(home, author.who))


def _entry(a: _Arrival, author: _Author, home: str) -> Held:
    post = a.event.post
    who = author.who if author.source == fr.AGENT else anchor(author.who) or author.who
    return Held(post=post.id, root=post.root_id, channel=post.channel_id, kind=a.event.kind, source=author.source,
                who=who, anchor=anchor(author.anchor), home=home, agent=a.me, at=int(time.time()))


def _blank(event: Any, held: Held) -> None:
    event.post = foreignhold.blank(event.post, held)
    event.gated = foreignhold.held_text(held.who)
    event.held_back = True
    gate.mark_gated(held.agent, held.post)


# --- the ask -------------------------------------------------------------------------------------------------

def ask_texts(held: Held, setting: Setting) -> tuple[str, str]:
    """The ask's need and context from the fixed template: who asks and the held post, never its text (ADR-045
    point 4); the context's last line the mark (foreignmark.mark_line)."""
    who = f"the agent {held.who} of {held.anchor or 'an unknown owner'}" if held.source == fr.AGENT else held.who
    need = f"May I answer a request from {who}?"
    iat = setting.iat if setting.record else 0
    mark = mark_line(Mark(held.source, _requester(held), held.home, held.post, iat, setting.record))
    context = (f"Held back: post {held.post} in {held.home}. Its text reaches nobody before your answer.\n"
               f"{ANSWERS[0]}: this post and later ones of theirs here. {ANSWERS[1]}: this post only. "
               f"{ANSWERS[2]}: none, for 30 days.\n{mark}")
    return need, context


def _requester(held: Held) -> str:
    return held.who if held.source == fr.AGENT else held.anchor


async def _ask(client: ChatPort, held: Held, setting: Setting) -> None:
    """The server's ask, to the attested owner only (ADR-045 point 4), and one system reply in the requester's
    thread. One per person, home and agent, at most three open."""
    to = owner(client)[1]
    if post_ask is None or not _may_ask(to, held):
        return
    try:
        ask = await post_ask(client, Ask(held, *ask_texts(held, setting), to=to))
    except Exception as exc:  # noqa: BLE001 — the post stays held, without an ask
        log.info("foreign requests: no ask for post %s: %s", held.post, type(exc).__name__)
        return
    foreignhold.asked(held.post, ask, setting.iat if setting.record else 0)
    await _tell_requester(client, held)


def _may_ask(to: str, held: Held) -> bool:
    return bool(to) and foreignhold.may_ask(held.agent, held.anchor, held.home)


async def _tell_requester(client: ChatPort, held: Held) -> None:
    text = "This agent asked its person about this request."
    stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
    try:
        await client.post(text, channel_id=held.channel or None, root_id=held.root or held.post,
                          props={a2a.system_key(): True})
    except Exception as exc:  # noqa: BLE001 — the ask is out all the same
        log.info("foreign requests: no system reply in thread %s: %s", held.root or held.post, type(exc).__name__)


# --- the answers -----------------------------------------------------------------------------------------------

async def answer(g: Gate, ask: str, user: str, emoji: str) -> bool:
    """A reaction to an ask: True when it is the server's ask for a held post (it never reaches the model). Only
    the attested owner's keycap answers it (Yes, and here, Once, No, by position), in the chat or the console."""
    held = foreignhold.entry_of_ask(g.me, ask)
    if held is None:
        return False
    if not held.answer and await _from_owner(g.client, user):
        in_force = await current()
        index = (asks.choice_of(emoji) or 0) - 1
        got = fr.answered(index, Mark(held.source, _requester(held), held.home, held.post, held.iat), in_force,
                          held.anchor)
        await _apply(held, got, in_force, g.release)
    return True


async def _from_owner(client: ChatPort, user: str) -> bool:
    """The answerer is the attested owner: a person's id over NATS (`hu:<anchor>`, the console's too) by its
    anchor, any other account by its username."""
    mine, name = owner(client)
    if not mine:
        return False
    if user.startswith(PERSON):
        return anchor(user[len(PERSON):]) == mine
    try:
        return (await client.usernames({user})).get(user, "").lower() == name.lower()
    except Exception as exc:  # noqa: BLE001 — unsure: no answer
        log.info("foreign requests: the answerer was not read: %s", type(exc).__name__)
        return False


async def _apply(held: Held, got: str, in_force: Setting, release: Callable[[Held], Awaitable[None]]) -> None:
    if got == foreignhold.NO:
        foreignhold.refuse(held.anchor, held.home, max(held.iat, in_force.iat, 1))
    if got:
        foreignhold.answer(held.post, got)
        asks.resolve(held.agent, held.ask)
    if got in foreignhold.RELEASED:
        await release(held)


async def original(client: ChatPort, held: Held) -> Any:
    """The held post as it was, read again for its release; None when it cannot be read."""
    thread = await client.thread(held.root or held.post)
    return next((p for p in thread.posts if p.id == held.post), None)
