"""RT-6.11 step 14: a console remark is no answer and no reply of its person anywhere an answer is counted."""

from __future__ import annotations

import pytest

from test_asks_not_read import _unread
from test_nats_port import ME

from choirbus import asks, backlog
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


QUESTION = "n1:home:77"


def _question(uid: str, typed: dict[str, str] | None = None, kind: str = "question") -> None:
    asks.add(uid, QUESTION, "dembaca", QUESTION, title="Which way?", kind=kind, typed=typed)


def test_an_asks_file_that_cannot_be_read_leaves_the_question_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 14: what the file holds is not known, so the remark ends no wait."""
    _question(ME)
    assert asks.takes_remark_answer(ME, QUESTION)
    _unread(monkeypatch, 10 ** 6)
    assert not asks.takes_remark_answer(ME, QUESTION)


def test_a_write_between_the_kind_and_the_card_gives_no_mixed_view(monkeypatch: pytest.MonkeyPatch) -> None:
    """The kind and the card come from one read of the file: a question for an approval read before a write that
    makes the ask an approval without a class is not read as a question without one."""
    _question(ME, {"class": "deploy", "action": "", "object": "", "scope": ""})
    _question("other" + "o" * 20, kind="")
    later = asks._path("other" + "o" * 20).read_text().replace("other" + "o" * 20, ME)
    real = asks.kinds

    def kinds(uid: str) -> dict[str, str]:
        out = real(uid)
        asks._path(ME).write_text(later)
        return out
    monkeypatch.setattr(asks, "kinds", kinds)
    assert not asks.takes_remark_answer(ME, QUESTION)
