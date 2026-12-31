"""An entry handed on whose post a new process cannot read stays `out` for the next sweep (RT-6.63 step 7, #1753):
the failed read is not a lost post, so nothing is queued, nobody is told to write anew, and the post is handed on
once, at the sweep that reads it. The process, its inbox and the store are the `One` rig's, the real ones."""

# ruff: noqa: F811 — the fixtures are imported by name

from __future__ import annotations

from typing import Any

from test_foreign_one_path import One, one  # noqa: F401 — the rig and its fixture
from test_foreign_unattested import asked, start  # noqa: F401 — what the rig is built on

from choirbus import foreignhandover, foreignhold, foreignrequests as fr, foreignsweep
from choirbus.foreignpost import UNREAD


async def test_a_hand_on_whose_post_is_not_read_is_handed_on_by_the_next_sweep(
    one: One,
) -> None:  # noqa: F811
    await one.waits("mention")
    one.cancel_timer()
    handed_on = foreignhandover.settle(one.key, later=True)  # not collected since
    assert handed_on
    real = foreignsweep.original

    async def unread(*_a: Any) -> Any:
        return UNREAD

    one.mp.setattr(foreignsweep, "original", unread)
    # RELEASE_TRIES sweeps: one miss of either kind waits, so only the full count tells "not read" from "not there".
    for _ in range(foreignsweep.RELEASE_TRIES):
        await one.path("sweep")
        kept = foreignhold.load().held[one.key]
        # Nothing queued, the entry still out, and nobody told to write anew: the post is only not read.
        assert one.states() == [] and kept.out and not kept.gone
        assert [h.post for h in foreignhandover.out_for(one.p.me)] == [one.post]
    one.mp.setattr(foreignsweep, "original", real)
    one.steps.verdicts = [""] * one.steps.count["verdict"] + [fr.REQUEST_OK] * 4
    await one.path("sweep")  # the next sweep reads it
    assert one.states() == ["request ok"] and await one.gets() == ["request ok"]
    assert not foreignhandover.out_for(one.p.me)
