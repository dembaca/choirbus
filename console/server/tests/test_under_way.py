"""#1883: one load of the Manage page may do with fewer requests of the person's rate limit. The console server joins
two reads of the same session and the same route while the first is still under way — never across sessions, and never
across an act: a read begun before an act is not joined after it. An error, or a first caller that goes away, does not
take the caller that joined with it.

Red first, at the head before it: a second `/v1/homes` at once spent a second request of the limit.
"""

# ruff: noqa: F811 — the fixtures are imported by name

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from console_server import app, homes
from console_server.app import Console
from test_everyone import homes_login, secure  # noqa: F401 — the console the page talks to
from test_http import get
from test_person import until

HOMES = {"owned": [], "offered": [], "member": [], "names": {}}


class Slow(httpx.AsyncBaseTransport):
    """The login service's person routes, answering only once `release` is set: a call under way, held."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        await self.release.wait()
        return httpx.Response(200, json=HOMES, request=request)


async def _slow(secure: Console) -> tuple[str, Slow]:
    cookie, _authd = await homes_login(secure)
    slow = Slow()
    secure.directory = homes.Directory(secure.settings, transport=slow)
    return cookie, slow


# --- the route: two reads at once ---------------------------------------------------------------

async def test_two_homes_reads_at_once_make_one_request(secure: Console) -> None:
    cookie, slow = await _slow(secure)
    first = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    await until(lambda: len(slow.calls) == 1, 10)
    second = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    await asyncio.sleep(0.1)  # the second arrives and joins
    slow.release.set()
    got = await asyncio.gather(first, second)
    assert [status for status, _h, _b in got] == [200, 200]
    assert slow.calls == [("GET", "/v1/homes")]


async def test_two_sessions_never_share(secure: Console) -> None:
    cookie, _ = await homes_login(secure)
    other, _ = await homes_login(secure)
    slow = Slow()
    secure.directory = homes.Directory(secure.settings, transport=slow)
    first = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    second = asyncio.ensure_future(get(secure, "/v1/homes", cookie=other))
    await until(lambda: len(slow.calls) == 2, 10)
    slow.release.set()
    got = await asyncio.gather(first, second)
    assert [status for status, _h, _b in got] == [200, 200]
    assert slow.calls == [("GET", "/v1/homes")] * 2


# --- the registry: what is joined, and what is not ----------------------------------------------

async def test_a_read_begun_before_an_act_is_not_joined_after_it() -> None:
    under = app._UnderWay()
    gate, calls = asyncio.Event(), []

    async def make() -> str:
        calls.append("call")
        await gate.wait()
        return "answer"

    first = asyncio.ensure_future(under.call("s", "homes", make))
    await until(lambda: calls == ["call"], 10)
    under.act("s")
    second = asyncio.ensure_future(under.call("s", "homes", make))
    await until(lambda: len(calls) == 2, 10)
    gate.set()
    assert await first == "answer" and await second == "answer"


async def test_an_error_reaches_everyone_and_the_next_call_is_a_new_one() -> None:
    under = app._UnderWay()
    gate, calls = asyncio.Event(), []

    async def broken() -> str:
        calls.append("call")
        await gate.wait()
        raise homes.Unreachable("the login service answered 500")

    first = asyncio.ensure_future(under.call("s", "homes", broken))
    await until(lambda: calls == ["call"], 10)
    second = asyncio.ensure_future(under.call("s", "homes", broken))
    await asyncio.sleep(0)
    gate.set()
    for task in (first, second):
        with pytest.raises(homes.Unreachable):
            await task
    async def again() -> str:
        calls.append("call")
        return "answer"
    assert await under.call("s", "homes", again) == "answer" and calls == ["call", "call"]


async def test_a_first_caller_that_goes_away_does_not_take_the_second_with_it() -> None:
    under = app._UnderWay()
    gate, calls = asyncio.Event(), []

    async def make() -> str:
        calls.append("call")
        await gate.wait()
        return "answer"

    first: Any = asyncio.ensure_future(under.call("s", "homes", make))
    await until(lambda: calls == ["call"], 10)
    second = asyncio.ensure_future(under.call("s", "homes", make))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    gate.set()
    assert await second == "answer" and calls == ["call"]
