"""The owner's answer to the server's ask for a held foreign request (RT-6.63 step 7): who may answer, and the
answer set once under the store's lock, then acted on by the gate (foreigngate.Gate: release, the next ask)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import asks, foreignhold
from . import foreignrequests as fr
from .foreignask import owner, requester
from .foreignhold import Held
from .foreignmark import Mark, anchor
from .foreignpost import off_loop, once_note
from .foreignrecord import Setting

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

PERSON = "hu:"  # nats_port.PERSON: the author id of a person over NATS
ANSWER_TRIES = 5        # an owner's answer while the store is locked (foreignhold.Busy) is tried again so often,
ANSWER_RETRY_SEC = 2.0  # this many seconds apart


@dataclass(frozen=True)
class Answer:
    held: Held
    got: str
    in_force: Setting
    as_once: bool = False  # "Yes, and here" counted as "Once" (from Mattermost): the owner is told so (once_note)


def answerable(held: Held) -> bool:
    """Not answered yet, its post still readable, and its ask not lapsed (HELD_SEC): a later answer releases
    nothing."""
    return not held.answer and not held.gone and not held.lapsed(time.time())


async def from_owner(client: ChatPort, user: str) -> bool:
    """The answerer is the attested owner, by its anchor: a person's id over NATS (`hu:<anchor>`, the bridge's
    subject for a person, a Mattermost reaction and the console's too). Never by a name: an id that is no person's
    (an agent's NATS id, a relayed bot's stated name) is named by itself, so a name like the owner's proves
    nothing."""
    mine, _name = owner(client)
    if not mine or not user.startswith(PERSON):
        return False
    return anchor(user[len(PERSON):]) == mine


async def apply(g: Any, a: Answer, tries: int = ANSWER_TRIES) -> None:
    """The answer set under the store's lock; only the call that set it acts (two answers at once release once).
    A lock not free (foreignhold.Busy) loses no answer: it is tried again."""
    held, got, in_force = a.held, a.got, a.in_force
    try:
        no = (held.anchor, held.home, max(held.iat, in_force.iat, 1)) if got == foreignhold.NO else None
        claimed = await off_loop(foreignhold.answer_once, held.key, held.ask, got, no=no)
    except foreignhold.Busy:
        log.info("foreign requests: the answer to %s waits for the store's lock", held.ask)
        if tries > 1:
            g.once_in(" answer " + held.post, ANSWER_RETRY_SEC, lambda: apply(g, a, tries - 1))
        return
    if claimed is None:
        return
    asks.resolve(held.agent, held.ask)
    g.let_go(held.post)  # RT-6.65: answered: a released post is the store's to hand over now
    if a.as_once:
        await once_note(g.client, held)  # the record is the console's to write, never the host's
    if got in foreignhold.RELEASED:
        await g.release(claimed)
    await g.ask_waiting()  # a slot is free


async def answer(g: Any, ask: str, user: str, emoji: str) -> bool:
    """A reaction to an ask: True when it is the server's ask for a held post (it never reaches the model). Only
    the attested owner's keycap answers it (Yes, and here, Once, No, by position), in the chat or the console."""
    from . import foreigngate as fg  # late: it imports this module

    held = foreignhold.entry_of_ask(g.me, ask)
    if held is None:
        return False
    if not answerable(held) or not await from_owner(g.client, user):
        return True
    in_force = await fg.current()
    index = (asks.choice_of(emoji) or 0) - 1
    got = fr.answered(index, Mark(held.source, requester(held), held.home, held.post, held.iat), in_force,
                      held.anchor)
    if got:
        await apply(g, Answer(held, got, in_force, as_once=index == 0 and got == foreignhold.ONCE))
    return True
