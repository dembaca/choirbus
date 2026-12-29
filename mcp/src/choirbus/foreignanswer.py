"""The owner's answer to the server's ask for a held foreign request (RT-6.63 step 7): who may answer, and the
answer set once under the store's lock, then acted on by the gate (foreigngate.Gate: release, the next ask)."""
from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import a2a, asks, foreignarrival, foreignentry, foreignhold, foreignopenask
from . import foreignrequests as fr
from .foreignask import owner, requester
from .foreignentry import Held
from .foreignmark import Mark, anchor
from .foreignpost import off_loop, once_note
from .foreignrecord import Setting

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

PERSON = "hu:"  # nats_port.PERSON: the author id of a person over NATS
ANSWER_RETRY_SEC = 2.0  # an owner's answer while the store is locked (foreignhold.Busy) is tried again so often,
#                         as long as its ask is open (foreignanswer.apply)
NEWER = "a newer answer took its place"
ANSWERS = (1, 2, 3)     # the server's ask's choices: "Yes, and here", "Once", "No" (asks.choice_of)


@dataclass(frozen=True)
class Answer:
    held: Held
    got: str
    in_force: Setting
    as_once: bool = False  # "Yes, and here" counted as "Once" (from Mattermost): the owner is told so (once_note)


@dataclass(eq=False)
class Reaction:
    """A reaction to an open ask (foreigngate.Gate.for_model): `own`, the agent's own ask, not the server's;
    `again` takes it anew. Compared by identity: the newest answer to an ask is this very one."""
    ask: str
    user: str
    emoji: str
    again: Callable[[], Awaitable[Any]] | None
    own: bool


async def counts(client: ChatPort, user: str, emoji: str) -> bool:
    """One of the server's ask's three answers ("Yes, and here", "Once", "No"), by the attested owner."""
    return (asks.choice_of(emoji) or 0) in ANSWERS and await from_owner(client, user)


def unanswerable(held: Held | None) -> str:
    """Why an answer to the ask of `held` counts for nothing, "" where it may count: not answered yet, its post
    still readable, and its ask not lapsed (HELD_SEC)."""
    if held is None:
        return "no entry names it"
    if held.answer:
        return foreignopenask.ANSWERED
    if held.gone:
        return "its post is gone"
    if asks.lapsed(held.agent, held.ask):
        return "its ask lapsed"  # RT-6.11: the owner is asked anew (foreigngate.Gate.ask_lapsed)
    return "it lapsed" if held.lapsed(time.time()) else ""


def _discarded(ask: str, why: str) -> None:
    """The owner's answer to `ask` counts for nothing: said in the log, by the ask's id alone."""
    log.info("foreign requests: the answer to %s counts for nothing: %s", ask, why)


async def from_owner(client: ChatPort, user: str) -> bool:
    """The answerer is the attested owner, by its anchor: a person's id over NATS (`hu:<anchor>`, the bridge's
    subject for a person, a Mattermost reaction and the console's too). Never by a name: an id that is no person's
    (an agent's NATS id, a relayed bot's stated name) is named by itself, so a name like the owner's proves
    nothing."""
    mine, _name = owner(client)
    if not mine or not user.startswith(PERSON):
        return False
    return anchor(user[len(PERSON):]) == mine


async def apply(g: Any, a: Answer) -> None:
    """The answer set under the store's lock; only the call that set it acts (two answers at once release once).
    A lock not free (foreignhold.Busy) loses no answer: it is tried again every ANSWER_RETRY_SEC as long as its ask
    is open. While none is written the newest answer to the post counts (another ask of it, a "No" after a "Once"):
    it takes the waiting one's place (`g.answers`); one whose ask lapsed meanwhile releases nothing."""
    g.answers[a.held.post] = a
    await _attempt(g, a.held.post)


def _still_open(held: Held) -> bool:
    return not unanswerable(held) and asks.is_open(held.agent, held.ask)


async def _attempt(g: Any, post: str) -> None:
    """The answer waiting for `post`, written; on Busy tried again, under the post's one timer."""
    a = g.answers.get(post)
    if a is None:
        return
    if not _still_open(a.held):
        g.answers.pop(post, None)
        log.info("foreign requests: the answer to %s waited past its ask: nothing counts", a.held.ask)
        return
    try:
        claimed = await off_loop(foreignopenask.answer_once, a.held.key, a.held.ask, a.got, no=_no(a),
                                 still=lambda: g.answers.get(post) is a and _still_open(a.held))  # decided under the lock
    except foreignhold.Busy:
        log.info("foreign requests: the answer to %s waits for the store's lock", a.held.ask)
        g.once_in(" answer " + post, ANSWER_RETRY_SEC, lambda: _attempt(g, post), closed=True)
        return
    newest = g.answers.get(post) is a
    if newest:
        del g.answers[post]
    if claimed is not None:
        await _acted(g, a, claimed)
    else:
        _discarded(a.held.ask, foreignopenask.uncounted(a.held.key, a.held.ask) if newest else NEWER)


def _no(a: Answer) -> tuple[str, str, int] | None:
    """A "No": the person, home and the record's number it is kept under (foreignopenask.answer_once)."""
    if a.got != foreignentry.NO:
        return None
    return a.held.anchor, a.held.home, max(a.held.iat, a.in_force.iat, 1)


async def _acted(g: Any, a: Answer, claimed: Held) -> None:
    held = a.held
    asks.resolve(held.agent, held.ask)
    g._let_go_answered(held.post)  # RT-6.65: a released post's position waits until it is queued (`release`)
    if (now := g.now()) is not g:  # the session that waited for the lock ended: the one that runs hands it over
        g = now
        g._let_go_answered(held.post)
    if a.as_once:
        await once_note(g.client, held)  # the record is the console's to write, never the host's
    if a.got in foreignentry.RELEASED:
        await g.release(claimed)
    g.ask_next()  # a slot is free
    await _close(g.client, held.ask)  # last: a slow ✅ holds up no next ask


async def _close(client: ChatPort, ask: str) -> None:
    """The server's ✅ on its ask, as resolve_ask's: the answer counted, so no open-ask list
    keeps it (#1614). It answers nothing itself; a ✅ not set leaves the answer as it is."""
    try:
        await client.add_reaction(ask, a2a.done_reaction())
    except Exception as exc:  # noqa: BLE001 — cosmetic: the answer is written and acted on
        log.info("foreign requests: no done mark on the answered ask %s: %s", ask, exc)


async def answer(g: Any, r: Reaction) -> bool:
    """A reaction to an ask: True when it is the server's ask for a held post (it never reaches the model). Only
    the attested owner's keycap answers it (Yes, and here, Once, No, by position), in the chat or the console; on
    the server's ask only while it is the owner's newest (foreigngate.Gate.newest), also after the wait for the
    setting in force."""
    held = foreignopenask.entry_of_ask(g.me, r.ask)
    if not await counts(g.client, r.user, r.emoji):
        return held is not None
    why = unanswerable(held)
    if held is None or why:
        _discarded(r.ask, why)
        return held is not None
    a = _answer_of(held, r.emoji, await foreignarrival.current())
    if a is not None and g.newest(r):
        await apply(g, a)
    else:
        _discarded(r.ask, NEWER if a is not None else "the newer record in force does not name the requester")
    return True


def _answer_of(held: Held, emoji: str, in_force: Setting) -> Answer | None:
    index = (asks.choice_of(emoji) or 0) - 1
    got = fr.answered(index, Mark(held.source, requester(held), held.home, held.post, held.iat), in_force,
                      held.anchor)
    return Answer(held, got, in_force, as_once=index == 0 and got == foreignentry.ONCE) if got else None
