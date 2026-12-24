"""The owner's answer to the server's ask for a held foreign request (RT-6.63 step 7): who may answer, and the
answer set once under the store's lock, then acted on by the gate (foreigngate.Gate: release, the next ask)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import asks, foreignhold
from .foreignask import owner
from .foreignhold import Held
from .foreignmark import anchor
from .foreignpost import off_loop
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


def answerable(held: Held) -> bool:
    """Not answered yet, its post still readable, and its ask not lapsed (HELD_SEC): a later answer releases
    nothing."""
    return not held.answer and not held.gone and not held.lapsed(time.time())


async def from_owner(client: ChatPort, user: str) -> bool:
    """The answerer is the attested owner: a person's id over NATS (`hu:<anchor>`, the console's too) by its
    anchor, any other account by its username."""
    mine, name = owner(client)
    if not mine:
        return False
    if user.startswith(PERSON):
        return anchor(user[len(PERSON):]) == mine
    if not name:
        return False  # without the owner's name only the anchor counts: "" never matches
    try:
        return (await client.usernames({user})).get(user, "").lower() == name.lower()
    except Exception as exc:  # noqa: BLE001 — unsure: no answer
        log.info("foreign requests: the answerer was not read: %s", type(exc).__name__)
        return False


async def apply(g: Any, a: Answer, tries: int = ANSWER_TRIES) -> None:
    """The answer set under the store's lock; only the call that set it acts (two answers at once release once).
    A lock not free (foreignhold.Busy) loses no answer: it is tried again."""
    held, got, in_force = a.held, a.got, a.in_force
    try:
        claimed = await off_loop(foreignhold.answer_once, held.post, held.ask, got)
    except foreignhold.Busy:
        log.info("foreign requests: the answer to %s waits for the store's lock", held.ask)
        if tries > 1:
            g.once_in(" answer " + held.post, ANSWER_RETRY_SEC, lambda: apply(g, a, tries - 1))
        return
    if claimed is None:
        return
    if got == foreignhold.NO:
        await off_loop(foreignhold.refuse, held.anchor, held.home, max(held.iat, in_force.iat, 1))
    asks.resolve(held.agent, held.ask)
    if got in foreignhold.RELEASED:
        await g.release(claimed)
    await g.ask_waiting()  # a slot is free
