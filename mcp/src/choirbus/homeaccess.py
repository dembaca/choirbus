"""The own home comes or goes under a running session (RT-6.10 step 8, #1348), or a guest channel or
the lobby does (#1423), which only needs a line to the agent.

The login service grants a session its home or does not, at each credential. While it does not
(the person is no member, or no home of that name exists: the two are never told apart), the
session runs in its other granted channels: nothing meant for the home goes anywhere else, and
the crown is not its to hold. natsbus.py makes the verdict, nats_port.py follows it with the
channel ids and the crown; here is what waited for the home and what the agent is told.

What waits is not kept for the return: a queued ask is dropped, an open one gets no reminder and
a question to the 👑 no fallback to the human any more, so nothing goes out by itself once the
home is back. The event names them, and the agent decides.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable

from . import a2a, asks, remind

log = logging.getLogger(__name__)

# Set by server.py: whether the event waits in the inbox, for the hook API's count (as stall.waiting).
waiting: Callable[[], bool] = lambda: False  # noqa: E731

KIND = a2a.HOME_ACCESS  # the server's own event (websocket_inbox.OWN_EVENTS)
TITLE_MAX = 80
SHOWN = 5  # titles named in the event; the rest are counted


def _named(titles: list[str]) -> str:
    shown = "; ".join(t[:TITLE_MAX] for t in titles[:SHOWN])
    return shown + (f"; and {len(titles) - SHOWN} more" if len(titles) > SHOWN else "")


def drop_waiting(uid: str) -> list[str]:
    """Take every queued ask out of the queue (RT-6.11 step 2) and hold the open ones: no reminder
    (RT-6.19), no fallback of a question (RT-6.25 step 6). The dropped ones' titles."""
    dropped: list[str] = []
    with contextlib.suppress(asks.Unread):  # what cannot be taken out stays queued, and is not named as dropped
        for entry in asks.queued(uid):
            if (got := asks.claim(uid, str(entry.get("id", "")))) is not None:
                dropped.append(" ".join(str(got.get("need", "")).split()) or "an ask without a text")
        for pid, *_ in asks.questions_open(uid):
            asks.question_settled(uid, pid)
    remind.hold(uid)
    return dropped


def lost_text(why: str, dropped: list[str]) -> str:
    text = (f"Your home is away: {why}. Posts, asks and the crown there are refused until it is back, which "
            "you are told; do not post them in another channel.")
    return text + _dropped_text(dropped, "ask again once it is back")


def _dropped_text(dropped: list[str], then: str) -> str:
    return f" Dropped, never sent: {len(dropped)} queued ask(s) ({_named(dropped)}); {then}." if dropped else ""


def back_text(home: str, open_titles: list[str], dropped: list[str]) -> str:
    text = (f"Your home ~{home} is there now: read and post in it as usual, announce yourself if you have no "
            'HELLO there, and ask coordinator("who") who holds the crown (it may be you).')
    if open_titles:
        text += (f" Still open there from before: {len(open_titles)} ask(s) ({_named(open_titles)}), without "
                 "reminders since: resolve_ask what is settled, ask again what still counts.")
    return text + _dropped_text(dropped, "ask again what still counts")


def others_text(chans: list[str], here: bool, off: str = "") -> str:
    """The line for guests and the lobby that came (`here`) or went. `off`: why no channel is left."""
    named = ", ".join(f"~{ch}" for ch in chans)
    if here:
        return f"You have {named} now: read and post there as in any guest channel or lobby."
    text = f"You no longer have {named}: posts there are refused; do not post them in another channel."
    return f"{text} {off[:1].upper()}{off[1:]}" if off else text


def open_titles(uid: str) -> list[str]:
    titles = asks.titles(uid)
    return [titles.get(pid) or pid for pid in asks.agent_asks(uid)]
