"""RT-6.11 step 14: a console remark is no answer and no reply of its person anywhere an answer is counted."""

from __future__ import annotations

import pytest

from choirbus import backlog
from choirbus.backlog import POST, REACTION, UNREACTION, Item

ASK, YES = 40, "+1"


@pytest.mark.parametrize("remark, spared", [(True, {ASK}), (False, set())], ids=["a remark", "a reply"])
def test_a_remark_before_an_unreadable_entry_takes_back_nothing_the_withdrawal_ended(remark: bool,
                                                                                    spared: set[int]) -> None:
    """RT-6.65 step 4: the person's yes was taken back before the entry that cannot be read; a remark after the
    withdrawal is no word of theirs on the ask, so the ask stays spared as without it. A reply stands (`_spared`)."""
    u = Item(ASK + 4, "dembaca", backlog.UNREAD)
    items = [Item(ASK + 1, "dembaca", REACTION, ASK, YES, done=True), Item(ASK + 2, "dembaca", UNREACTION, ASK, YES),
             Item(ASK + 3, "dembaca", POST, ASK, remark=remark), u]
    assert backlog._spared(u, items, [], True) == spared
