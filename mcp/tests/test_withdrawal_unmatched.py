"""RT-6.65 step 4, RT-6.11: from a backlog that is not whole, the withdrawal of an answer that is not in it. The answer may
never have arrived and would have ended the one before it: where the agent holds another answer of that person, the ask
lapses."""

from __future__ import annotations

import pytest
from test_answer_unsure import CHOICES, NOW, ONE, THREE
from test_backlog_tried_again import _tick
from test_console_answer import ASK_ID
from test_nats_port import ME
from test_reply_unsure import READ_BACK, Begin, begin  # noqa: F401 — the fixture

from choirbus import asks


@pytest.mark.parametrize("comes", [NOW, READ_BACK], ids=["live", "read back"])
@pytest.mark.parametrize(("given", "answers", "back"), [
    ("+1", None, "-1"), ("+1", ["go", "no-go"], "-1"), (THREE, CHOICES, ONE), (THREE, CHOICES, "-1"),
    ("reply", None, "-1"),
])
async def test_the_withdrawal_of_an_answer_that_is_missing_lapses_the_ask(  # noqa: PLR0913
        begin: Begin, given: str, answers: list[str] | None, back: str, comes: float) -> None:  # noqa: F811
    s = await begin([given], answers)
    await s.comes(62, f"back {back}", comes)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize(("given", "back", "who", "told"), [
    (["+1"], "+1", "dembaca", ["withdrawn"]),
    ([ONE, THREE], ONE, "dembaca", []),
    ([THREE], ONE, "mallory", []),
    (["reply"], "-1", "mallory", []),
    ([], ONE, "dembaca", []),
], ids=["what the agent holds", "one it heard before", "not an approver", "nor on a reply", "it holds none"])
async def test_it_does_not_where_no_answer_can_have_ended_unheard(begin: Begin, given: list[str], back: str, who: str,  # noqa: F811, PLR0913
                                                                  told: list[str]) -> None:
    s = await begin(given)
    await s.comes(65, f"back {back}", READ_BACK, who=who)
    assert await _tick(s.bus)
    assert await s.told() == told and not asks.lapsed(ME, ASK_ID)


async def test_nor_in_a_whole_backlog(begin: Begin) -> None:  # noqa: F811
    s = await begin([THREE])
    s.logs_in(whole=True)
    await s.comes(62, f"back {ONE}", READ_BACK)
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)
