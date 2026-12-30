"""Posts that were missing and come after the lane's read mark passed them (RT-6.35 step 3a, RT-6.63 step 7): a new process
starts a lane at its oldest range (`rewind`), hands on what is in one, marked `replayed`, and leaves the read mark where it
is. The range on disk stands for such a post until the agent has it (`Late`); what is in a range and not for the agent ends
it as the lane's cursor passes, or as the inbox drops it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import watermark
from .backlog import Pin


class Late(Pin):
    """Such a post, or the bridge's copy of it, on its way to the agent: it keeps its place in the range as a person's event
    keeps the durable position (RT-6.65). `low`: where that place begins, after the lane's delivery before it."""

    __slots__ = ("low",)
    by_entry = True

    def __init__(self, owner: Owed, lane: str, seq: int) -> None:
        super().__init__(owner, lane, seq)
        self.low = seq


class Owed:
    """The posts of the ranges that came and that the agent does not have yet, one `Late` for a post and its copy."""

    def __init__(self, over: Callable[[str, int, int], bool]) -> None:
        self._over = over  # watermark.gap_over of this session
        self._pins: dict[tuple[str, int], Late] = {}
        self._passed: dict[str, int] = {}

    def pin(self, lane: str, seq: int) -> Late:
        return self._pins.setdefault((lane, seq), Late(self, lane, seq))

    def _unpin(self, p: Pin) -> None:
        if isinstance(p, Late) and self._pins.pop((p.ch, p.seq), None) is not None:
            self._over(p.ch, p.low - 1, p.seq)

    def passed(self, lane: str, after: int, upto: int) -> bool:
        """The lane, read again whole after `after`, came to `upto`: so much of its ranges ends, but for the places of what
        the agent does not have yet. Whether a range past `upto` is left."""
        was = self._passed.get(lane, after)
        at = was if after <= was < upto else after
        for p in sorted((p for (ch, seq), p in self._pins.items() if ch == lane and at < seq <= upto), key=lambda p: p.seq):
            p.low, at = at + 1, p.seq
        self._passed[lane] = upto
        return self._over(lane, at, upto)


def rewind(since: dict[str, tuple[int, int]], rewound: dict[str, tuple[int, int]], uid: str,
           marks: dict[str, tuple[int, int]]) -> tuple[dict[str, tuple[int, int]], dict[str, tuple[int, int]]]:
    """A new process reads a channel again from its oldest range up to the read mark (`marks`), so that what is missing
    there comes; the rest of that replay is handed to nobody (`rewound`, as foreignrewind.rewind). No start lies before the
    stream's first post, so a range of that one alone begins no replay: its copy stands for it."""
    since, rewound = dict(since), dict(rewound)
    for lane, (seq, at) in marks.items():
        lows = [low for low, high in watermark.noted(uid, lane) if low <= seq and high > 1]
        if not lows or lane == watermark.DM_LANE:
            continue
        since[lane] = min(since[lane], (max(1, min(lows) - 1), at))
        rewound.setdefault(lane, (seq, at))
    return since, rewound


def under_mark(event: Any) -> bool:
    """Whether the lane's read mark is past this event's post already: it neither holds that mark nor moves it."""
    post = event.post
    return isinstance(event.mark, Late) and watermark.lane(post.channel_id, post.id) != post.channel_id
