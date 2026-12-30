"""A post read again that cannot be read and whose entry can no longer be released (RT-6.63 steps 5 to 6, #1753):
the gate answers LATER and starts no timer, because nothing will bring it back — the entry is past HELD_SEC and the
post was not there to read. An entry still inside HELD_SEC is tried again from its timer."""

from __future__ import annotations

import time

from choirbus import foreignentry, foreigngate
from choirbus.foreignarrival import LATER
from choirbus.foreignpost import UNREAD

HOME = "harbor"
AGENT = "nats-bot-of-a"
ANCHOR = "alice"


def _held(at: int) -> foreignentry.Held:
    return foreignentry.Held(
        post="p1",
        root="",
        channel="c1",
        kind="mention",
        source="person",
        who=ANCHOR,
        anchor=ANCHOR,
        home=HOME,
        agent=AGENT,
        at=at,
    )


class Gate:
    """Only what `_not_read` asks of its gate: a timer and a judging again."""

    def __init__(self) -> None:
        self.timers: list[str] = []

    def once_in(self, key: str, sec: float, job: object) -> None:
        self.timers.append(key)

    async def safely(self, pid: str, **kw: object) -> str:
        return ""


async def test_a_post_past_held_sec_that_cannot_be_read_is_not_tried_again() -> None:
    """The entry can no longer be released: no timer, LATER all the same (never a verdict, never released)."""
    gate, now = Gate(), int(time.time())
    got = await foreigngate.Gate._not_read(
        gate, _held(now - foreignentry.HELD_SEC - 1), UNREAD, False
    )
    assert (got, gate.timers) == (LATER, [])


async def test_a_post_inside_held_sec_that_cannot_be_read_is_tried_again() -> None:
    """Still releasable: the same LATER, and one timer for it."""
    gate, now = Gate(), int(time.time())
    got = await foreigngate.Gate._not_read(gate, _held(now), UNREAD, False)
    assert (got, gate.timers) == (LATER, ["p1"])
