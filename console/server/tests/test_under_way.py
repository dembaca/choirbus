"""#1883: one load of the Manage page may do with fewer requests of the person's rate limit. The console server joins
two reads of the same session and the same route while the first is still under way — never across sessions, and never
across an act: a read begun before an act is not joined after it. An error, or a first caller that goes away, does not
take the caller that joined with it.

Red first, at the head before it: a second `/v1/homes` at once spent a second request of the limit.
"""

# ruff: noqa: F811 — the fixtures are imported by name

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from console_server import app, homes
from console_server.app import Console
from test_everyone import homes_login, secure  # noqa: F401 — the console the page talks to
from test_http import get
from test_person import until
from test_retry_after import _post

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


class Acted(httpx.AsyncBaseTransport):
    """The login service during an act: `GET /v1/homes` answers the list as it was when its call began (held at
    `release`), and the act waits at `go`, then flips the list."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.doc: dict[str, Any] = {"owned": [{"name": "dev"}], "offered": [], "member": [], "names": {}}
        self.held = asyncio.Event()     # the act reached the login service
        self.go = asyncio.Event()       # ... and may finish
        self.reading = asyncio.Event()  # a read is under way, held
        self.release = asyncio.Event()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path))
        if request.method == "GET" and request.url.path == "/v1/homes":
            doc = self.doc  # as it is when this call began: a later read must not get it
            self.reading.set()
            await self.release.wait()
            return httpx.Response(200, json=doc, request=request)
        self.held.set()
        await self.go.wait()
        self.doc = {"owned": [], "offered": [], "member": [], "names": {}}
        return httpx.Response(200, json={"ok": True}, request=request)


async def _acted(secure: Console) -> tuple[str, Acted]:
    cookie, _authd = await homes_login(secure)
    acted = Acted()
    secure.directory = homes.Directory(secure.settings, transport=acted)
    return cookie, acted


def _joiners(console: Console) -> list[int]:
    """How often a caller came through `_UnderWay.call`: two means the second read reached the join."""
    calls: list[int] = []
    real = console._under_way.call

    async def counted(*a: Any, **k: Any) -> Any:
        calls.append(1)
        return await real(*a, **k)

    console._under_way.call = counted  # type: ignore[method-assign]
    return calls


# --- the route: two reads at once ---------------------------------------------------------------

async def test_two_homes_reads_at_once_make_one_request(secure: Console) -> None:
    cookie, slow = await _slow(secure)
    calls = _joiners(secure)
    first = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    await until(lambda: len(slow.calls) == 1, 10)
    second = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    await until(lambda: len(calls) == 2, 10)  # the second caller is at the join, not after the release
    slow.release.set()
    got = await asyncio.gather(first, second)
    assert [status for status, _h, _b in got] == [200, 200]
    assert slow.calls == [("GET", "/v1/homes")]


async def test_a_read_that_ran_during_an_act_is_not_joined_after_it(secure: Console) -> None:
    """The act is held at the login service and a read runs while it is under way; once it is over, a read begun after
    it asks anew: the list from before the act stays where it was read (#1883's review)."""
    cookie, acted = await _acted(secure)
    calls = _joiners(secure)
    act = asyncio.ensure_future(_post(secure, "/v1/homes/act", {"act": "retire", "home": "dev"}, cookie))
    await until(acted.held.is_set, 10)
    during = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    await until(acted.reading.is_set, 10)
    acted.go.set()
    await act  # the act is over, before the read it ran beside has answered
    after = asyncio.ensure_future(get(secure, "/v1/homes", cookie=cookie))
    await until(lambda: len(calls) == 2, 10)
    acted.release.set()
    got = await asyncio.gather(during, after)
    assert [status for status, _h, _b in got] == [200, 200]
    assert json.loads(got[0][2])["owned"] == [{"name": "dev"}]  # read before the act
    assert json.loads(got[1][2])["owned"] == []                 # and read again after it
    assert [c for c in acted.calls if c == ("GET", "/v1/homes")] == [("GET", "/v1/homes")] * 2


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
    under.act()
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
