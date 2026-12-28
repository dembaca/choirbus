"""Where the home's consumer of a new process starts, so the held posts can be read again (RT-6.63 step 7):
at the oldest entry that may still come through, handed to the agent no second time (nats_port)."""

from __future__ import annotations

import time

from . import foreignhandover, foreignhold
from .foreignentry import Held
from .ids import NATS_POST

def rewind(since: dict[str, tuple[int, int]], agent: str, home: str) -> tuple[dict[str, tuple[int, int]],
                                                                                dict[str, tuple[int, int]]]:
    """RT-6.63 step 7: the home's consumer of a new process starts at the oldest held post of `agent` that is still
    able to come through (`Held.releasable`), when the read mark (`since`) lies past it; returns the cursors and, per channel rewound, the read mark up to which the replay is handed to nobody: its
    sequence and its post's server time (ms), (0, 0) without one: what came before the process. People's messages are never read again."""
    try:
        entries = [*foreignhold.held_for(agent).values(), *foreignhandover.out_for(agent)]  # handed on, not collected
    except foreignhold.Busy:
        return since, {}  # the store not read: no rewind; the sweep reads its held posts again once it is
    seqs = [(seq, h.post_at) for h in entries if (seq := _open_in(h, home))]
    if not seqs:
        return since, {}
    seq, at = min(seqs)
    mark = since.get(home, (0, 0))
    if seq <= 1 or 0 < mark[0] < seq:
        return since, {}  # the consumer reads it anyway
    return {**since, home: (seq - 1, max(1, at))}, {home: mark}


def _open_in(h: Held, home: str) -> int:
    """The sequence of `h`'s post in the home's channel while it may still come through (`Held.releasable`),
    0 otherwise."""
    m = NATS_POST.fullmatch(h.post)
    if m is None or m["channel"] != home:
        return 0
    return int(m["seq"]) if h.releasable(time.time()) else 0
