"""The agent is told that an open ask of its own lapsed (RT-6.11): what a person wrote on it could not be handed on
(RT-6.65 step 4), and it may have ended an answer the agent holds. The mark is asks' (`asks.lapse`). The event is the
server's own, so it does not take the way that failed; it comes once per ask, also when the process ended before the
agent got it. The server's own ask for a held foreign request is not the agent's: its owner is asked anew
(foreigngate.Gate.ask_lapsed, RT-6.63 step 7), and the agent hears nothing."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import a2a, askhint, askrefused, asks, foreignopenask

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

KIND = a2a.ASK_LAPSED  # the server's own event (websocket_inbox.OWN_EVENTS)
# Set by server.py: the session's inbox; and whether the event waits in it, for the hook API's count.
inbox: Callable[[], Any] = lambda: None  # noqa: E731
waiting: Callable[[], bool] = lambda: False  # noqa: E731


def tell(uid: str) -> None:
    """One event per lapsed ask the agent was not told of (`asks.lapses_untold`). The inbox is asked for only then:
    server.py builds the client and the inbox where there is none yet."""
    untold = asks.lapses_untold(uid) if uid else []
    box = inbox() if untold else None
    if box is None:
        return
    queued = {(e.raw or {}).get("ask") for e in box.unhanded() if e.kind == KIND}
    for ask, sure in untold:
        _tell_one(uid, box, ask, sure, queued)


def _tell_one(uid: str, box: Any, ask: str, sure: bool, queued: set[Any]) -> None:
    """The event of one lapsed ask, unless it is in the queue already (`queued`); a foreign request's is the gate's."""
    if _foreign(uid, ask, sure):
        box.foreign_ask_lapsed(ask)
    elif ask not in queued:
        askhint.BOOK.drop(ask)
        askrefused.BOOK.drop(ask)  # #1881: the ask waits again, so no note of a refused answer stays
        box.notify(KIND, _text(ask, sure), {"ask": ask, "lapsed_hint": asks.LAPSED_HINT})


def _foreign(uid: str, ask: str, sure: bool) -> bool:
    """The server's ask for a held foreign request: by the asks file, or while that cannot be read by the entry."""
    return asks.is_foreign(uid, ask) if sure else foreignopenask.entry_of_ask(uid, ask) is not None


def _text(ask: str, sure: bool) -> str:
    failed = "something a person wrote on it could not be handed on to you"
    if sure:
        return f"Your ask {ask} lapsed: {failed}."
    return f"Your asks file cannot be read. If {ask} is an ask of yours, or one is in its thread, it lapsed: {failed}."


async def tick(client: ChatPort, uid: str, now: float | None = None) -> None:
    """The heartbeat's look: what was not told yet, or whose owner was not asked anew."""
    tell(uid)
