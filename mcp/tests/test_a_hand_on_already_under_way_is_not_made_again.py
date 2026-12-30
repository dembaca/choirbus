"""A hand-on already on its way to the agent's queue is not made again by a sweep (RT-6.63 step 7, #1753): the entry's
event is in flight (`Gate.fly`) but not queued yet (`foreignhandover.settled_here`), and a sweep that ran meanwhile
read the post and handed it on a second time — the agent got it twice. `_gone` answers both: queued, or in flight.
"""

# ruff: noqa: F811 — the fixtures are imported by name

from __future__ import annotations

from test_foreign_one_path import One, one  # noqa: F401 — the rig and its fixture
from test_foreign_unattested import asked, start  # noqa: F401 — what the rig is built on

from choirbus import foreignhandover, foreignhold


async def test_a_hand_on_already_under_way_is_not_made_again(one: One) -> None:  # noqa: F811
    await one.waits("mention")
    one.cancel_timer()
    assert foreignhandover.settle(one.key, later=True)  # handed on, and the agent did not collect it
    one.g.fly(one.key, one.event())  # the hand-on's event is on its way to the queue, not queued yet
    await one.path("sweep")
    assert one.states() == []  # nothing beside it
    assert foreignhold.load().held[one.key].out
    assert [h.post for h in foreignhandover.out_for(one.p.me)] == [one.post]
