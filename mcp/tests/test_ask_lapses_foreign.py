"""RT-6.63 step 7, RT-6.11: the server's own ask for a held foreign request lapses (test_ask_lapses): the text stays
hidden, no earlier or later answer to it releases the post, the agent is told nothing, and the owner is asked anew."""
# ruff: noqa: F811 — the fixtures, imported, are taken by name

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, gatehost  # noqa: F401
from test_foreigngate_release import quick  # noqa: F401
from test_foreignrequests_judge import host  # noqa: F401
from test_foreignslot import FIRST, SECOND, Case, _until, case, fast  # noqa: F401

from choirbus import asklapse, asks, foreignanswer, foreignhold, foreignopenask


def _lapses(case: Case) -> None:
    """The first ask is out and written; it lapses, as the port and the heartbeat say it."""
    case.monkeypatch.setattr(asklapse, "inbox", lambda: SimpleNamespace(
        unhanded=lambda: [], foreign_ask_lapsed=case.g.ask_lapsed, notify=lambda *_a: pytest.fail("the agent was told")))
    assert asks.lapse(AGENT, FIRST, time.time())
    asklapse.tell(AGENT)


async def _out(case: Case) -> None:
    """The post held, the server's ask for it out by this process."""
    case.write.set()
    await case.g.inbox._classified(case.event, None)
    assert await _until(lambda: case.held().ask == FIRST)
    case.sent(FIRST)


async def _soon(case: Case, done: Callable[[], bool]) -> None:
    await _until(done)
    await asyncio.gather(*case.g._tasks, return_exceptions=True)


def test_a_foreign_requests_ask_that_lapsed_is_asked_anew_and_no_answer_to_it_releases(case: Case) -> None:
    async def run() -> None:
        await _out(case)
        _lapses(case)
        await case.once(FIRST)  # before the new ask is out
        await _soon(case, lambda: case.held().ask == SECOND)
        case.sent(SECOND)
        await case.once(FIRST)
        assert case.delivered() == [] and not case.held().answer and not asks.is_open(AGENT, FIRST)
        asklapse.tell(AGENT)
        await asyncio.sleep(0)
        assert case.held().ask == SECOND and len(case.asked) == 2
        await case.once(SECOND)
        await _soon(case, lambda: bool(case.delivered()))
    asyncio.run(run())
    assert len(case.delivered()) == 1


def test_an_answer_that_waits_for_the_store_as_its_ask_lapses_releases_nothing(case: Case) -> None:
    real = foreignopenask.answer_once

    def busy(*_a: Any, **_kw: Any) -> None:
        raise foreignhold.Busy("locked")

    async def run() -> None:
        await _out(case)
        case.monkeypatch.setattr(foreignopenask, "answer_once", busy)
        case.monkeypatch.setattr(foreignanswer, "ANSWER_RETRY_SEC", 0.05)
        await case.once(FIRST)
        assert case.g.answers
        assert asks.lapse(AGENT, FIRST, time.time())
        case.monkeypatch.setattr(foreignopenask, "answer_once", real)
        await _soon(case, lambda: not case.g.answers)
        assert case.delivered() == [] and not case.held().answer
    asyncio.run(run())


def test_an_answer_being_written_as_its_ask_lapses_releases_nothing(case: Case) -> None:
    """The lapse is asked for once more under the store's lock."""
    real = foreignopenask.answer_once

    def late(*a: Any, **kw: Any) -> Any:
        assert asks.lapse(AGENT, FIRST, time.time())
        return real(*a, **kw)

    async def run() -> None:
        await _out(case)
        case.monkeypatch.setattr(foreignopenask, "answer_once", late)
        await case.once(FIRST)
        assert case.delivered() == [] and not case.held().answer
    asyncio.run(run())


def test_a_foreign_ask_not_asked_anew_yet_is_tried_at_the_next_heartbeat(case: Case) -> None:
    real, left = foreignopenask.clear_ask, [1]

    def clear(*a: Any, **kw: Any) -> bool:
        if left[0]:
            left[0] -= 1
            raise OSError("no store")
        return real(*a, **kw)

    async def run() -> None:
        await _out(case)
        case.monkeypatch.setattr(foreignopenask, "clear_ask", clear)
        _lapses(case)
        await _soon(case, lambda: left[0] == 0)
        assert case.held().ask == FIRST
        await asklapse.tick(None, AGENT)  # type: ignore[arg-type]
        await _soon(case, lambda: case.held().ask == SECOND)
    asyncio.run(run())




def test_the_third_answer_to_the_servers_ask_is_a_no_without_its_card(case: Case) -> None:
    """Whose ask it is says the held request's entry where the asks file has lost the ask's card; while the store cannot
    tell, and for an ask of the agent's with three answers, the third answer is no refusal."""
    asyncio.run(_out(case))
    case.monkeypatch.setattr(asks, "_all_cards", lambda _uid: {})
    three = ["Yes, and here", "Once", "No"]
    asks.add(AGENT, FIRST, "dembaca", kind="question", answers=three)
    asks.add(AGENT, "own", "dembaca", answers=three)
    assert not asks.is_foreign(AGENT, FIRST)
    assert asks.noes(AGENT, FIRST) == {"no", "choice 3"}
    assert asks.noes(AGENT, "own") == {"no"}

    def busy(*_a: Any) -> None:
        raise foreignhold.Busy("locked")
    case.monkeypatch.setattr(foreignopenask, "entry_of_ask", busy)
    assert asks.noes(AGENT, FIRST) == {"no"}
