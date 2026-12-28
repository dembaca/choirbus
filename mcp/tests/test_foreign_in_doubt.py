"""RT-6.63 step 7: a new process whose first sweep finds the owner's setting in doubt looks at the entries an earlier
process asked about, or held a slot for, once the setting can be read again; until then they stay held."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, HOME, gatehost  # noqa: F401
from test_foreigngate_release import quick  # noqa: F401
from test_foreignrequests_judge import NOW, _offer, _record, host  # noqa: F401
from test_foreignslot import FIRST, SECOND, Case, _until, case, fast  # noqa: F401

from choirbus import foreignarrival, foreignentry, foreignhold, foreignrecord, foreignsweep

DOUBT = foreignrecord.Setting(why="the carrier is not read, for over 15 minutes", home=HOME)


def _held_by_an_earlier_process(case: Case, ask: str) -> None:
    case.waiting()
    foreignhold.update(case.key, ask=ask, by="earlier", wants_ask=False, **foreignentry.as_read(case.old))
    if ask == FIRST:
        case.sent(FIRST)
        case.asked.append(None)  # the first ask took the first id
    case.write.set()
    case.landed.set()


async def _in_doubt(case: Case) -> Any:
    """The first sweep while the setting is in doubt, and a few of its timers; gives the way back to a read one."""
    read = foreignarrival.current

    async def doubt(_now: float | None = None) -> foreignrecord.Setting:
        return DOUBT
    case.monkeypatch.setattr(foreignarrival, "current", doubt)
    before = case.held()
    await case.g.connected()
    await asyncio.sleep(0.1)
    assert case.held() == before and case.delivered() == [] and case.client.marked == []
    return lambda: case.monkeypatch.setattr(foreignarrival, "current", read)


@pytest.mark.parametrize("ask", [foreignentry.RESERVED, FIRST])
def test_the_post_is_asked_about_anew_once_the_setting_is_read_again(case: Case, ask: str) -> None:
    _held_by_an_earlier_process(case, ask)
    new = SECOND if ask == FIRST else FIRST

    async def run() -> None:
        (await _in_doubt(case))()
        await _until(lambda: case.held().ask == new, 2.0)
        assert case.held().ask == new and case.delivered() == []
        case.sent(new)
        await case.once(new)
    asyncio.run(run())
    assert case.delivered() == [case.old.message]


@pytest.mark.parametrize("ask", [foreignentry.RESERVED, FIRST])
def test_the_slot_is_freed_with_no_ask_where_the_setting_holds_the_post_quietly(case: Case, ask: str) -> None:
    _held_by_an_earlier_process(case, ask)
    _offer(_record("nobody", people=(), at=30))
    asked = len(case.asked)

    async def run() -> None:
        (await _in_doubt(case))()
        await _until(lambda: not case.held().ask, 2.0)
        await asyncio.sleep(0.05)
    asyncio.run(run())
    assert not case.held().ask and case.delivered() == [] and len(case.asked) == asked


def test_once_the_setting_is_read_the_first_sweep_is_over(case: Case) -> None:
    """No entry is judged from its timer any longer, and an ask of this process is never asked anew."""
    _held_by_an_earlier_process(case, FIRST)

    async def run() -> None:
        (await _in_doubt(case))()
        await _until(lambda: case.held().ask == SECOND, 2.0)
        await case.g.connected()
        assert AGENT in foreignsweep._SWEPT
        await asyncio.sleep(0.1)
    asyncio.run(run())
    assert case.held().ask == SECOND and len(case.asked) == 2 and case.old.id not in case.g._timers


def test_a_newest_record_dated_ahead_of_the_hosts_clock_is_such_a_doubt(case: Case) -> None:
    """The setting as the host reads it, no stand-in: in doubt until the clock reaches the record."""
    _held_by_an_earlier_process(case, FIRST)
    _offer(_record("approved", people=("alice",), at=2000))

    async def run() -> None:
        got = await foreignarrival.current()
        assert got.level == foreignrecord.AS_TODAY and not got.sure and not got.wait
        await case.g.connected()
        await asyncio.sleep(0.1)
        assert case.held().ask == FIRST and case.delivered() == []
        case.monkeypatch.setattr(foreignarrival, "current", lambda now=None: foreignrecord.current(NOW + 2060))
        await _until(lambda: case.held().ask == SECOND, 2.0)
    asyncio.run(run())
    assert case.held().ask == SECOND and case.delivered() == []


def test_a_setting_that_surely_ended_is_no_doubt(case: Case) -> None:
    """No record counts for certain (it lapsed): the first sweep hands the post on by today's rule, as before."""
    _held_by_an_earlier_process(case, FIRST)

    async def ended(_now: float | None = None) -> foreignrecord.Setting:
        return foreignrecord.Setting(why="the signed setting ended", home=HOME, sure=True)

    async def as_written(*_a: Any) -> bool:
        return True  # the inbox's own step after the gate passed it (RT-6.2 step 4)
    case.monkeypatch.setattr(foreignarrival, "current", ended)
    case.monkeypatch.setattr(case.g.inbox, "as_written", as_written, raising=False)
    asyncio.run(case.g.connected())
    assert case.delivered() == [case.old.message] and case.client.marked == [(FIRST, "white_check_mark")]
