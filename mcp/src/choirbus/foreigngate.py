"""A stranger's request held back at the host, the server's ask and its three answers (ADR-045 points 3 to 6,
RT-6.63 steps 2 to 7).

The inbox asks `arrive` for every post addressed to its agent before the wake gate of RT-6.16: without a record
in force (or on an older host) nothing changes. Tasks come first: a followed or mandated post passes, one whose
follow is not settled yet waits (no ask) and is judged again. Then `foreignrequests.judge` decides: as today, request
ok (the post wakes the agent marked `request_ok`), held back, or held back with the server's ask. A held post is kept
in `foreignhold` and read by the agent only as "held back, from <who>". The ask is posted by the server from a fixed
template (`post_ask`, set by the server), never by the model; its answers come as reactions (`answer`), and an answer
that came while the agent's session was gone is applied at the next start (`apply_at_start`).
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
PASS, DECIDED, LATER = "", "decided", "later"  # what `arrive` says to the inbox
RETRY_SEC = 30.0  # a post whose follow is not settled is judged again this often
ADDRESSED = ("mention", "dm")

# The server's own ask (server._post_foreign_ask): (client, held entry, need, context) -> the ask's post id.
post_ask: Callable[[Any, Held, str, str], Awaitable[str]] | None = None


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
        owner = owner_of(uid) if callable(owner_of) else ""
        return _Author(fr.AGENT, uid, str(owner or ""))
    return None


async def arrive(client: ChatPort, event: Any, me: str, mine: bool, later: Callable[[Any], Awaitable[None]]) -> str:
    """RT-6.63 for one post addressed to agent `me` (`mine`: a reply in its own thread). PASS: the gate of RT-6.16
    judges it as today; DECIDED: held back (event.gated, the post blanked) or a request ok (event.request_ok);
    LATER: a follow not yet settled, judged again by `later` (RT-6.63 step 2)."""
    post = event.post
    kept = foreignhold.held_for(me).get(post.id)
    if kept is not None:  # judged before (a restart, a backfill, an edit): as it was decided
        return _as_kept(event, kept)
    if not (event.kind in ADDRESSED or mine) or not trust.pinned() or not await gate.active(client):
        return PASS  # a record counts only from the pinned owner (foreignrecord): without pins, today's rule
    author = author_of(client, post)
    if author is None or (await gate.author_classes(client, [post]))[0] not in (gate.OTHER, gate.FOREIGN):
        return PASS
    setting = await current()
    if setting.level == AS_TODAY and not setting.wait:
        return PASS  # without a record, and in doubt: today's rule, with no wait
    outside = await _outside(client, event, me, author)
    got = LATER if outside == LATER else await _judged(client, event, me, author, setting, outside)
    if got == LATER:
        asyncio.get_running_loop().call_later(RETRY_SEC, lambda: asyncio.ensure_future(later(event)))
    return got


def _as_kept(event: Any, kept: Held) -> str:
    if kept.released:
        event.request_ok = True
    else:
        _blank(event, kept)
    return DECIDED


async def _outside(client: ChatPort, event: Any, me: str, author: _Author) -> str:
    """Why the setting does not apply ("" when it does), or LATER for a follow not settled: tasks first (a followed
    or mandated post of an agent), then an answer to the agent's own question."""
    post = event.post
    if author.source == fr.AGENT:
        from . import follow, mandate  # late: they import the crown's view

        if await mandate.judge(client, [post]):
            return "a task by the home's mandate"
        unsure: dict[str, dict[str, str]] = {}
        if await follow.judge(client, [post], unsure=unsure):
            return "a task of a followed crown"
        if "follow_pending" in unsure.get(post.id, {}):
            return LATER
    if await answers_own_question(client, post, me, event.kind == "dm"):
        return "an answer to the agent's own question"
    return ""


async def answers_own_question(client: ChatPort, post: Any, me: str, dm: bool) -> bool:
    """A reply in a thread the agent started that named its author (or in a DM), up to HELD_SEC after the agent's
    own last post there (ADR-045 point 6)."""
    if not post.root_id:
        return False
    facts = await gate.thread_facts(client, post.root_id, (me,))
    if facts is None or facts.author != me:
        return False
    if post.create_at - facts.last.get(me, 0) > foreignhold.HELD_SEC * 1000:
        return False
    if dm:
        return True
    names = {n.lower() for n in facts.named}
    who = (await gate.author_name(client, post)).lower().lstrip("@")
    return bool(names & {who, post.user_id.lower(), post.user_id.removeprefix(PERSON).lower()})


async def _judged(client: ChatPort, event: Any, me: str, author: _Author, setting: Setting, outside: str) -> str:
    sender = fr.Sender(author.source, author.anchor or ("" if author.source == fr.AGENT else author.who),
                       member=_member(client, setting.home, author), fyi=event.post.intent == a2a.FYI,
                       refused_iat=foreignhold.refused_iat(anchor(author.anchor), setting.home), outside=outside)
    verdict = fr.judge(setting, sender, approvallevel._owner(trust.load()))
    log.info("foreign requests: post %s judged %s (%s)", event.post.id, verdict.verdict, verdict.why)
    if verdict.verdict in (AS_TODAY, fr.OUTSIDE):
        return PASS
    if verdict.verdict == fr.REQUEST_OK:
        event.request_ok = True
        return DECIDED
    if setting.wait and verdict.verdict == fr.HOLD:
        return LATER  # the carrier not read yet: judged again once it is, nothing stored, no ask
    held = _entry(event, me, author, setting.home)
    stored = foreignhold.hold(held)
    _blank(event, held)
    if verdict.verdict == fr.HOLD_ASK and stored and foreignhold.may_ask(me, held.anchor, held.home):
        await _ask(client, held, setting)
    return DECIDED


def _member(client: Any, home: str, author: _Author) -> bool:
    """An agent that announced itself in the home (natsbus.is_member); a person never, until the bridge says."""
    announced = getattr(client, "announced", None)
    return author.source == fr.AGENT and callable(announced) and bool(announced(home, author.who))


def _entry(event: Any, me: str, author: _Author, home: str) -> Held:
    post = event.post
    return Held(post=post.id, root=post.root_id, channel=post.channel_id, kind=event.kind, source=author.source,
                who=author.who if author.source == fr.AGENT else anchor(author.who) or author.who,
                anchor=anchor(author.anchor), home=home, agent=me, at=int(time.time()))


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
    mark = mark_line(Mark(held.source, held.who if held.source == fr.AGENT else held.anchor, held.home,
                                held.post, setting.iat if setting.record else 0, setting.record))
    context = (f"Held back: post {held.post} in {held.home}. Its text reaches nobody before your answer.\n"
               f"{ANSWERS[0]}: this post and later ones of theirs here. {ANSWERS[1]}: this post only. "
               f"{ANSWERS[2]}: none, for 30 days.\n{mark}")
    return need, context


async def _ask(client: ChatPort, held: Held, setting: Setting) -> None:
    """The server's ask and the one system reply in the requester's thread (ADR-045 point 4)."""
    if post_ask is None:
        return
    try:
        need, context = ask_texts(held, setting)
        ask = await post_ask(client, held, need, context)
    except Exception as exc:  # noqa: BLE001 — the post stays held, without an ask
        log.info("foreign requests: no ask for post %s: %s", held.post, type(exc).__name__)
        return
    foreignhold.asked(held.post, ask, setting.iat if setting.record else 0)
    try:
        text = "This agent asked its person about this request."
        stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
        await client.post(text, channel_id=held.channel or None,
                          root_id=held.root or held.post, props={a2a.system_key(): True})
    except Exception as exc:  # noqa: BLE001 — the ask is out all the same
        log.info("foreign requests: no system reply in thread %s: %s", held.root or held.post, type(exc).__name__)


# --- the answers -----------------------------------------------------------------------------------------------

async def answer(client: ChatPort, me: str, ask: str, user_id: str, emoji: str,
                 release: Callable[[Held], Awaitable[None]]) -> bool:
    """A reaction to an ask: True when it is the server's ask for a held post (it never reaches the model). Only a
    trusted human's keycap answers it (Yes, and here, Once, No, by position); `release` hands the post on."""
    held = foreignhold.entry_of_ask(me, ask)
    if held is None:
        return False
    if held.answer or not await _trusted(client, user_id):
        return True
    index = (asks.choice_of(emoji) or 0) - 1
    mark = Mark(held.source, held.who if held.source == fr.AGENT else held.anchor, held.home, held.post,
                   held.iat)
    in_force = await current()
    got = fr.answered(index, mark, in_force, held.anchor)
    await _apply(held, got, in_force, release)
    return True


async def _trusted(client: ChatPort, user_id: str) -> bool:
    from .model import Post

    try:
        return (await gate.author_classes(client, [Post(id="-", user_id=user_id)]))[0] == gate.TRUSTED
    except Exception as exc:  # noqa: BLE001 — unsure: no answer
        log.info("foreign requests: the answerer was not judged: %s", type(exc).__name__)
        return False


async def _apply(held: Held, got: str, in_force: Setting, release: Callable[[Held], Awaitable[None]]) -> None:
    if got == foreignhold.NO:
        foreignhold.refuse(held.anchor, held.home, max(held.iat, in_force.iat, 1))
    if got:
        foreignhold.answer(held.post, got)
        asks.resolve(held.agent, held.ask)
    if got in foreignhold.RELEASED:
        await release(held)


async def apply_at_start(client: ChatPort, me: str, release: Callable[[Held], Awaitable[None]]) -> None:
    """An answer that came while the agent's session was gone, read from its ask's reactions (RT-6.63 step 7)."""
    for held in foreignhold.open_asks(me):
        try:
            thread = await client.thread(held.ask)
        except Exception as exc:  # noqa: BLE001 — read again at the next start
            log.info("foreign requests: ask %s not read: %s", held.ask, type(exc).__name__)
            continue
        root = next((p for p in thread.posts if p.id == held.ask), None)
        for r in (root.reactions if root is not None else ()):
            if asks.choice_of(r.emoji_name) and await answer(client, me, held.ask, r.user_id, r.emoji_name, release):
                if foreignhold.entry_of_ask(me, held.ask) is None or foreignhold.held_for(me)[held.post].answer:
                    break


async def original(client: ChatPort, held: Held) -> Any:
    """The held post as it was, read again for its release; None when it cannot be read."""
    thread = await client.thread(held.root or held.post)
    return next((p for p in thread.posts if p.id == held.post), None)
