"""RT-6.65 step 4, RT-6.11: only the answer of a person who may approve makes an ask lapse. Another's is dropped and the
answer the agent holds stands. While this session's own attestation cannot be read nobody is known not to approve."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from test_answer_unsure import CHOICES, NOW, OLD, ONE, THREE, TWO, Session, _position
from test_backlog_tried_again import _tick
from test_console_answer import ASK_ID
from test_nats_port import ME

from choirbus import asks

OTHER = "mallory"  # not in the attestation
Begin = Callable[..., Any]


@pytest.fixture
async def begin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Begin]:
    s = Session(monkeypatch, tmp_path / "m.json")

    async def go(given: list[tuple[str, str]], answers: list[str] | None) -> Session:
        """The process before heard `given` (who, what) from 60 on."""
        await s.begins([], answers)
        for n, (who, what) in enumerate(given):
            await s.comes(60 + n, what, OLD, who=who)
            await s.told()
        await s.restarts()
        return s
    yield go
    await s.w.inbox.close()


# the answers as posted, what dembaca said, the other person's later answer
ASKS = pytest.mark.parametrize(("answers", "given", "then"), [
    (None, "reply", "+1"), (["go", "no-go"], "reply", "+1"), (CHOICES, "reply", ONE), ([*CHOICES, "ask"], "reply", "four"),
], ids=["yes or no", "go or no-go", "three", "four"])


@ASKS
@pytest.mark.parametrize("comes", [NOW, 9.0], ids=["live", "read back"])
async def test_an_answer_of_somebody_who_may_not_approve_leaves_a_yes_given_as_a_reply(
        begin: Begin, answers: list[str] | None, given: str, then: str, comes: float) -> None:
    s = await begin([("dembaca", given)], answers)
    await s.comes(61, then, comes, pending=1, who=OTHER)
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)
    assert ASK_ID in asks._read_answered(ME) and _position(s) == {"home": 61}


async def test_nor_does_their_changed_choice_end_the_one_that_counted(begin: Begin) -> None:
    s = await begin([("dembaca", THREE), (OTHER, ONE)], CHOICES)
    await s.comes(62, TWO, pending=1, who=OTHER)
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)
    assert asks.chosen_answers(ME)[ASK_ID] == CHOICES[2]


@ASKS
async def test_the_same_from_who_may_approve_lapses_the_ask(begin: Begin, answers: list[str] | None, given: str,
                                                            then: str) -> None:
    s = await begin([("dembaca", given)], answers)
    await s.comes(61, then, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)


async def test_nobody_is_ruled_out_while_the_attestation_cannot_be_read(begin: Begin) -> None:
    s = await begin([("dembaca", THREE)], CHOICES)
    del s.w.fake.attestations[ME]
    await s.comes(61, ONE, pending=1)
    assert await _tick(s.bus)
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize("what", ["-1", "back +1"])
async def test_a_no_and_a_withdrawal_are_judged_as_before(begin: Begin, what: str) -> None:
    """Of whoever: neither lapses the ask nor ends another's answer."""
    s = await begin([("dembaca", "reply"), (OTHER, "+1")], None)
    s.logs_in()
    await s.comes(62, what, 9.0, pending=1, who=OTHER)
    assert await _tick(s.bus)
    assert await s.told() == ["no" if what == "-1" else "withdrawn"]
    assert not asks.lapsed(ME, ASK_ID) and ASK_ID in asks._read_answered(ME)


async def test_somebody_nobody_is_bound_to_never_approves(begin: Begin) -> None:
    s = await begin([("dembaca", "reply")], None)
    del s.w.fake.attestations[ME]
    await s.comes(61, "+1", pending=1, who="-")
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)
