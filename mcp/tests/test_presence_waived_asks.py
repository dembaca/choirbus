"""RT-6.52 step 13, #1379: an agent's presence names its open asks for which an unsigned approval is enough
(ADR-025's amendment of 2026-12-23, point 11), by the same level it states. A hint to show, never decided by:
it goes first when the body gets too long, and its reading costs neither the level nor the presence."""
from __future__ import annotations

import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from test_approvallevel_presence import _beating
from test_home_access import World as RealBus
from test_home_access import world as real_bus  # noqa: F401 — a session over a real nats-server
from test_nats_port import ME
from test_natsbus import _unit_bus, rig, until  # noqa: F401 — `rig`: for real_bus
from waiver_world import HOST, IMPACT, ROUTINE, Host

from choirbus import approvallevel, asks, ids, natsbus, server, stats
from choirbus.approvallevel import ASKS_MAX, Level

LONGEST = [f"n1:{'h' * 64}:{10**17 + n}" for n in range(ASKS_MAX)]


@pytest_asyncio.fixture
async def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Host]:
    h = Host(monkeypatch, tmp_path)
    monkeypatch.setattr(stats, "bot_id", lambda: ME)
    await h.inbox.ensure_connected()
    yield h
    await h.inbox.close()


async def _said(source: Callable[[Level], list[str]] = server._waived_asks) -> dict[str, Any]:
    got = await approvallevel.stated(open_asks=source)
    assert got is not None
    return got


# --- which asks ---------------------------------------------------------------------------------------------

async def test_the_presence_names_the_open_asks_that_need_no_signature(host: Host) -> None:
    number = host.setting("host")
    assert "asks" not in await _said()                                        # none: left out
    first, second = await host.ask(**IMPACT), await host.ask(**ROUTINE, human="bob")
    assert second != first and (await _said()) == {
        "level": "host", "until": number + 30 * 86400, "iat": number, "asks": [first]}
    asks.resolve(ME, second)
    third = await host.ask(**HOST, human="bob")
    assert (await _said())["asks"] == [first] and third != first
    host.setting("most")                                                      # tightened: a merge needs one again
    assert "asks" not in await _said()


@pytest.mark.parametrize("end", ["answered", "resolved", "a day old"])
async def test_an_ask_that_is_over_leaves_the_list(host: Host, end: str, monkeypatch: pytest.MonkeyPatch) -> None:
    host.setting("none", until=int(time.time()) + 30 * 86400)
    ident = await host.ask(**IMPACT)
    assert (await _said())["asks"] == [ident]
    if end == "answered":
        await host.react(ident)
    elif end == "resolved":
        asks.resolve(ME, ident)
    else:
        now = time.time() + asks.APPROVAL_SEC + 5
        monkeypatch.setattr(time, "time", lambda: now)
    got = await _said()
    assert got["level"] == "none" and "asks" not in got


async def test_of_more_than_sixteen_the_newest_are_named(host: Host) -> None:
    host.setting("none")
    every = [f"n1:home:{n}" for n in range(1, 21)]
    assert (await _said(lambda _level: every))["asks"] == every[-ASKS_MAX:] and ASKS_MAX == 16


# --- by one judgement, off the loop, at no cost ----------------------------------------------------------------

async def test_level_and_asks_come_from_one_judgement(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    host.setting("host")
    judged: list[Level] = []
    handed: list[tuple[Level, int]] = []
    real = approvallevel.current

    async def current(now: float | None = None) -> Level:
        judged.append(await real(now))
        return judged[-1]

    monkeypatch.setattr(approvallevel, "current", current)
    await _said(lambda level: handed.append((level, threading.get_ident())) or [])  # type: ignore[func-returns-value]
    ((level, thread),) = handed
    assert len(judged) == 1 and level is judged[0] and thread != threading.get_ident()
    host.setting("all")
    await _said(lambda level: handed.append((level, 0)) or [])  # type: ignore[func-returns-value]
    assert len(handed) == 1                                                   # at `all` there is none to read


async def test_a_reading_that_hangs_or_fails_costs_only_the_list(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    number = host.setting("host")
    monkeypatch.setattr(approvallevel, "ASKS_SEC", 0.05)
    release = threading.Event()

    def hang(_level: Level) -> list[str]:
        release.wait(10)
        return ["n1:home:1"]

    def broken(_level: Level) -> list[str]:
        raise RuntimeError("no")

    start = time.monotonic()
    try:
        for source in (hang, broken):
            assert await _said(source) == {"level": "host", "until": number + 30 * 86400, "iat": number}
        assert time.monotonic() - start < 2
    finally:
        release.set()


async def test_the_heartbeat_states_them_and_a_posted_ask_goes_out_soon(host: Host) -> None:
    host.setting("host")
    asked: list[int] = []
    host.fake.presence_soon = lambda: asked.append(1)  # type: ignore[method-assign]
    needs_one = await host.ask(**HOST)
    assert asked == [1]                                                       # a post as any other (#1644), no more
    asks.resolve(ME, needs_one)
    ident = await host.ask(**IMPACT)
    assert asked == [1, 1, 1]                                                 # the post, and the ask to be named
    bus, _ = _unit_bus(heartbeat_sec=0.05)
    bus.waived_source = server._waived_asks
    nc, beat = await _beating(bus)
    approvallevel.bind(lambda: host.home)
    await until(lambda: bool(nc.bodies), what="a presence")
    assert nc.bodies[0]["approvals"]["asks"] == [ident]
    asks.resolve(ME, ident)
    seen = len(nc.bodies)
    await until(lambda: len(nc.bodies) > seen + 1, what="the next presence")
    beat.cancel()
    assert nc.bodies[seen + 1]["approvals"]["level"] == "host" and "asks" not in nc.bodies[seen + 1]["approvals"]


async def test_the_server_wires_them_to_the_bus_it_starts(real_bus: RealBus) -> None:  # noqa: F811
    await real_bus.start("home", "guest", "lobby")
    assert real_bus.port._bus.waived_source is server._waived_asks  # type: ignore[union-attr]


# --- the body's length ------------------------------------------------------------------------------------------

FULL = {"level": "most", "until": 2**53 - 1, "iat": 2**53 - 1, "asks": LONGEST}


def test_sixteen_of_the_longest_ids_fit_the_login_services_bound() -> None:
    assert all(ids.NATS_POST.fullmatch(i) for i in LONGEST) and len(LONGEST[0]) == 86
    assert len(json.dumps(FULL)) <= 2048                                      # presenceflags.go's approvalsMax
    body = natsbus.encode_presence("online", "b" * 26, "n" * 64, natsbus.PresenceCard(harness="claude-code", task="a task"),
                                   follows=True, pinned=True, approvals=FULL)
    assert len(body) <= natsbus.PRESENCE_BODY_MAX and json.loads(body)["approvals"] == FULL


def test_the_list_goes_before_anything_else_of_a_body_that_is_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    card = natsbus.PresenceCard(harness="claude-code", branch="b" * 100, project="o/r", model="m" * 60,
                                capabilities="c" * 100)
    whole = natsbus.encode_presence("online", "b" * 26, "n" * 64, card, approvals=FULL)
    monkeypatch.setattr(natsbus, "PRESENCE_BODY_MAX", len(whole) - 1)
    got = json.loads(natsbus.encode_presence("online", "b" * 26, "n" * 64, card, approvals=FULL))
    assert got == {**json.loads(whole), "approvals": {k: v for k, v in FULL.items() if k != "asks"}}
    assert "capabilities" in got
    monkeypatch.setattr(natsbus, "PRESENCE_BODY_MAX", 260)                     # then the card's, never the level
    got = json.loads(natsbus.encode_presence("online", "b" * 26, "n" * 64, card, approvals=FULL))
    assert got["approvals"] == {"level": "most", "until": 2**53 - 1, "iat": 2**53 - 1} and "capabilities" not in got
    assert FULL["asks"] == LONGEST                                             # the caller's own is untouched
