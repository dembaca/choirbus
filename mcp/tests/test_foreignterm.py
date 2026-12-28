"""RT-6.63 step 4: the 15 minutes a request waits in doubt. Each doubt has a term of its own: one that begins long after
the last is not cut short by it, and one that lasts is not made longer by what comes in it."""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import gatehost  # noqa: F401 — the fixture
from test_foreigngate_handover import NOW, _no_home, _setting
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import foreignjudge, foreignrecord, foreignsweep, foreignunsigned

WAIT, STEP = foreignrecord.WAIT_SEC, 30.0


class Clock:
    def __init__(self) -> None:
        self.mono, self.wall = 1000.0, float(NOW + 120)

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def on(self, sec: float) -> None:
        self.mono, self.wall = self.mono + sec, self.wall + sec


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    got = Clock()
    for name in ("foreignterm", "foreignrecord", "foreigngate"):
        try:
            module = importlib.import_module(f"choirbus.{name}")
        except ImportError:
            continue
        monkeypatch.setattr(module, "time", got)
    return got


def _look() -> bool:
    return asyncio.run(foreignrecord.current(NOW + 120)).wait


def _carrier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignrecord.follow, "carrier_unread", lambda: "not read yet")


def _owner(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The gate's own clock: the owner not read while the setting itself is judged."""
    setting = foreignrecord.Setting("approved", iat=NOW)
    client = SimpleNamespace(own_attestation=lambda: None)
    return lambda: foreignjudge._owner_waits(client, "agent-a", setting)


def _unsigned() -> bool:
    """The doubt about an unsigned setting (RT-6.64)."""
    return foreignunsigned._held("not certain", "home").wait


@pytest.fixture(params=["in doubt", "carrier", "owner", "unsigned"])
def waits(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, clock: Clock) -> Any:
    """A look at each of the clocks, its doubt begun by none yet."""
    _setting()
    assert not _look()
    foreignjudge._OWNER_UNREAD.clear()
    foreignunsigned._doubt.clear()
    if request.param == "unsigned":
        return _unsigned
    if request.param == "owner":
        return _owner(monkeypatch)
    (_no_home if request.param == "in doubt" else _carrier)(monkeypatch)
    return _look


def test_a_second_doubt_has_its_own_full_wait(waits: Any, clock: Clock) -> None:
    """Nobody judged anything between the two, so nothing told the first one's end."""
    assert waits()
    clock.on(20 * 60)
    assert waits()
    for _ in range(int(WAIT / STEP) - 1):
        clock.on(STEP)
        assert waits()
    clock.on(STEP)
    assert not waits()


def test_a_held_post_waits_one_term_whatever_comes_meanwhile(waits: Any, clock: Clock) -> None:
    """Judged every RETRY_SEC, also a late one or two, with further looks between: 15 minutes and no more."""
    began, n = clock.mono, 0
    while waits():
        n += 1
        clock.on(7 if n % 3 else 2.5 * STEP)
        assert clock.mono - began < WAIT + 3 * STEP
    assert WAIT <= clock.mono - began
    clock.on(STEP)
    assert not waits()  # past it while it is looked at: no new term


def test_after_a_quiet_time_a_doubt_that_lasts_starts_a_new_wait(waits: Any, clock: Clock) -> None:
    while waits():
        clock.on(STEP)
    clock.on(3 * STEP)
    assert not waits()
    clock.on(3 * STEP + 1)
    assert waits()


@pytest.mark.parametrize("wall", [8 * 3600.0, -8 * 3600.0], ids=["slept", "set back"])
def test_the_wait_is_measured_by_the_clock_nobody_sets(waits: Any, clock: Clock, wall: float) -> None:
    """The monotonic clock stands still while the machine sleeps, so the wall clock tells the gap: a new term. A wall
    clock set back changes nothing."""
    assert waits()
    for _ in range(int(WAIT / STEP) - 1):
        clock.on(STEP)
        assert waits()
    clock.wall += wall
    clock.mono += STEP
    assert waits() is (wall > 0)


def test_a_wall_clock_set_back_hides_no_quiet_time(waits: Any, clock: Clock) -> None:
    assert waits()
    clock.on(20 * 60)
    clock.wall -= 3600
    assert waits()


def test_what_is_only_shown_starts_and_keeps_no_wait(clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """The heartbeat reads the setting every 30 s, through an outage too: it must not use up the wait of the first
    request after it."""
    _setting()
    assert not _look()
    _no_home(monkeypatch)
    for _ in range(40):
        asyncio.run(foreignrecord.stated(NOW + 120))
        assert asyncio.run(foreignrecord.info(NOW + 120)).get("wait")
        clock.on(STEP)
    assert _look()


def test_the_gap_is_three_rounds_of_the_retry_timer() -> None:
    from choirbus import foreignterm
    assert foreignterm.GAP_SEC == 3 * foreignsweep.RETRY_SEC
