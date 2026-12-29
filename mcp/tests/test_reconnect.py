"""#1819 (RT-6.36 step 2): the waits before a reconnect to a server that is away. Fast for 90 s, then
slower to 2 min; a run of connections closed at once (a limiter or a proxy in front of NATS) slows down
sooner; only a connection that lived 60 s starts afresh. All on fake clocks: nothing here waits."""

from __future__ import annotations

import asyncio
import heapq
import random
from collections import deque
from types import SimpleNamespace
from typing import Any

import pytest
from nats.errors import Error as NatsError

from choirbus import natsbus, outage, reconnect
from choirbus.nats_port import ChannelNames, NatsPort
from choirbus.natsbus import ConnectBoth, NatsSettings
from choirbus.reconnect import Schedule, accepted_then_closed

EOF_BEFORE_INFO = "nats: empty response from server when expecting INFO message"


def _upper(lo: float, hi: float) -> float:
    return hi


def _lower(lo: float, hi: float) -> float:
    return lo


def _rejected_fast(s: Schedule, now: float, times: int = reconnect.REJECTED_FAST_RUN) -> None:
    for _ in range(times):
        s.closed(now, fast=True)


# --- the schedule ------------------------------------------------------------------------------------

def test_the_fast_phase_waits_one_to_five_seconds_for_ninety_seconds() -> None:
    """#222: a restarted server is found soon: for 90 s after the loss each wait is in [1, 5] s."""
    rng = random.Random(1819)
    s = Schedule(rng.uniform)
    t = 0.0
    waits = []
    while t < reconnect.FAST_PHASE_SEC:
        w = s.wait(t)
        waits.append(w)
        s.closed(t, fast=False)  # a server that is not there: a refused connect
        t += w
    assert len(waits) > 15 and all(1.0 <= w <= 5.0 for w in waits)
    assert not s.slow


def test_the_slow_phase_starts_at_ten_doubles_and_stops_at_two_minutes() -> None:
    s = Schedule(_upper)
    s.closed(0.0, fast=False)
    assert s.wait(89.0) == 5.0  # still the fast phase
    assert [s.wait(90.0 + i) for i in range(7)] == [10.0, 20.0, 40.0, 80.0, 120.0, 120.0, 120.0]
    low = Schedule(_lower)
    low.closed(0.0, fast=False)
    assert [low.wait(100.0 + i) for i in range(6)] == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0]  # U(step/2, step)


def test_four_fast_closes_in_a_row_go_slow_at_once_and_grow_only_from_ninety_seconds() -> None:
    """The rejected-fast rule: after 4 closes in a row within 2 s of the accept the waits are the slow
    phase's, U(5, 10) s, but the step stays at 10 s until 90 s after the loss, then doubles to 120 s."""
    s = Schedule(_upper)
    _rejected_fast(s, 1.0, 3)
    assert not s.slow and s.wait(2.0) == 5.0
    s.closed(3.0, fast=True)
    assert s.slow
    assert [s.wait(t) for t in (4.0, 30.0, 60.0, 89.9)] == [10.0] * 4
    assert [s.wait(91.0 + i) for i in range(6)] == [10.0, 20.0, 40.0, 80.0, 120.0, 120.0]  # lost at 1.0


def test_a_slow_close_ends_a_run_of_fast_ones() -> None:
    s = Schedule(_upper)
    _rejected_fast(s, 1.0, 3)
    s.closed(2.0, fast=False)  # a refused connect, or a connection that stood longer than 2 s
    _rejected_fast(s, 3.0, 3)
    assert not s.slow
    s.closed(4.0, fast=True)
    assert s.slow


def test_reset_starts_with_the_fast_phase_again() -> None:
    s = Schedule(_upper)
    s.closed(0.0, fast=False)
    _rejected_fast(s, 1.0)
    for i in range(4):
        s.wait(100.0 + i)
    s.reset()
    assert not s.slow and s.wait(500.0) == 5.0 and s.wait(589.0) == 5.0
    assert s.wait(590.0) == 10.0


@pytest.mark.parametrize("rand", [_upper, _lower, *(random.Random(seed).uniform for seed in range(200))])
def test_behind_a_proxy_a_server_away_for_30_s_is_reached_within_40_s_of_its_return(rand: Any) -> None:
    """HARD constraint of #1819: NATS behind a TCP proxy, which accepts and closes at once while NATS is
    away; NATS is gone for 30 s. Every try in that time is a fast close, so the rejected-fast rule takes
    the host into the slow waits, which stay at U(5, 10) s until 90 s after the loss: the host is back
    at most 10 s after the server (bound: 40 s). The supervisor's order: the loss, a wait, a try."""
    back_at, s = 30.0, Schedule(rand)
    t = s.wait(0.0)
    while t < back_at:
        s.closed(t, fast=True)  # the proxy closed it before NATS spoke (EOF before INFO)
        t += s.wait(t)
    assert t - back_at <= 10.0 <= 40.0


def test_twenty_five_hosts_behind_one_limiter_are_back_within_three_minutes() -> None:
    """The lab's limiter (HAProxy `conn_rate(60s)`): more than 120 new connections in a sliding 60 s
    window are closed at once, and the refused ones count too; its cap of concurrent connections is set
    above 25 here. 25 hosts behind one address lose NATS for 107 s (off 86 s, ready 21 s later, as in the
    lab round for 0.133.0); before #1819 they kept themselves out for 25 minutes."""
    away, hosts = 107.0, 25
    worst = max(_limiter_round(random.Random(seed), hosts, away) for seed in range(20))
    assert worst <= 180.0, worst


def _limiter_round(rng: random.Random, hosts: int, away: float) -> float:
    """One round of the limiter test: how long after NATS's return the last of the hosts is back."""
    scheds = [Schedule(rng.uniform) for _ in range(hosts)]
    window: deque[float] = deque()
    due = [(s.wait(0.0), i) for i, s in enumerate(scheds)]
    heapq.heapify(due)
    back: dict[int, float] = {}
    while due:
        t, i = heapq.heappop(due)
        while window and window[0] <= t - 60.0:
            window.popleft()
        over = len(window) >= 120
        window.append(t)
        if t >= away and not over:
            back[i] = t
            continue
        scheds[i].closed(t, fast=True)  # the proxy (NATS away) or the limiter closed it at once
        heapq.heappush(due, (t + scheds[i].wait(t), i))
        assert t < away + 3600, "a host never came back"
    assert len(back) == hosts
    return max(back.values()) - away


# --- what counts as closed at once ---------------------------------------------------------------------

@pytest.mark.parametrize(("exc", "fast"), [
    (NatsError(EOF_BEFORE_INFO), True),
    (ConnectionResetError(), True),
    (ConnectBoth("both failed", ConnectionRefusedError(), NatsError(EOF_BEFORE_INFO)), True),
    (ConnectionRefusedError(), False),  # nothing listens: the server is away
    (asyncio.TimeoutError(), False),
    (NatsError("nats: 'Authorization Violation'"), False),
])
def test_accepted_then_closed(exc: BaseException, fast: bool) -> None:
    assert accepted_then_closed(exc) is fast


def test_a_reset_in_the_chain_is_found() -> None:
    try:
        try:
            raise ConnectionResetError()
        except ConnectionResetError as inner:
            raise OSError("wrapped") from inner
    except OSError as exc:
        assert accepted_then_closed(exc)


def _bus(now: list[float], monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(natsbus, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0]))
    monkeypatch.setattr(outage, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0]))
    bus = natsbus.NatsBus.__new__(natsbus.NatsBus)
    bus._reconnect = Schedule(_upper)
    bus.outage = outage.Outage()
    bus._up_at = bus._dial_at = 0.0
    bus._stood, bus.too_large, bus.login_refused, bus._looks_until = True, False, False, 0.0
    return bus


async def test_four_tries_closed_within_two_seconds_of_the_dial_go_slow(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    bus = _bus(now, monkeypatch)
    waits = []
    for i in range(1, 5):
        bus._dial_at = now[0] - 0.5
        waits.append(bus._reconnect_failed(NatsError(EOF_BEFORE_INFO), i, iter(())))
        now[0] += 1.0
    assert waits == [5.0, 5.0, 5.0, 10.0] and bus._reconnect.slow
    # One closed only after 2 s, or refused, is no fast close: it ends the run.
    slow = _bus(now, monkeypatch)
    for i in range(1, 5):
        slow._dial_at = now[0] - 3.0
        slow._reconnect_failed(NatsError(EOF_BEFORE_INFO), i, iter(()))
    assert not slow._reconnect.slow
    bus.outage.connected()
    slow.outage.connected()


async def test_a_brief_connection_resets_neither_the_waits_nor_the_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a connection that lived 60 s ends the outage and its waits; one the limiter let in for 10 s
    keeps both, so down_since stays the first loss's time; one closed within 2 s of its login counts
    as a fast close."""
    now = [1000.0]
    bus = _bus(now, monkeypatch)
    bus.outage.lost()
    _rejected_fast(bus._reconnect, now[0])
    for lived in (10.0, 1.0, 59.0):
        bus.outage.up()
        assert bus.outage.down_since() is None and bus.outage.read() == (0.0, False)
        bus._up_at = now[0]
        now[0] += lived
        bus._note_close(False)
        bus.outage.lost()
        assert bus._reconnect.slow and bus.outage.down_since() == 1000.0
    bus.outage.up()
    bus._up_at = now[0]
    now[0] += reconnect.STEADY_SEC
    bus._note_close(False)
    assert not bus._reconnect.slow and bus.outage.down_since() is None
    bus.outage.lost()
    assert bus.outage.down_since() == now[0]
    bus.outage.connected()


async def test_closes_within_two_seconds_of_the_login_count_as_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [1000.0]
    bus = _bus(now, monkeypatch)
    for _ in range(reconnect.REJECTED_FAST_RUN):
        bus._up_at = now[0]
        now[0] += 1.0
        bus._note_close(False)
    assert bus._reconnect.slow


async def test_a_presence_gap_reconnect_is_no_quick_abort(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1819 with #1690: the bus closing a connection for a presence gap, at once or at the window's
    end, is its own choice and never counts as a limiter's quick abort, however young the connection;
    an unplanned close within REJECTED_FAST_SEC of the login still does."""
    now = [1000.0]
    bus = _bus(now, monkeypatch)
    bus._stopping = bus._planned = bus._lost = bus._close_chosen = False
    bus._wake, bus._ready, bus._renew_task = asyncio.Event(), asyncio.Event(), None
    bus._presence_gap_timer, bus._last_presence_gap = None, -1e18
    bus._gap_task = None  # RT-6.35 step 3a: the held-back gap's try, which `_supervise` cancels
    bus._connected, bus.left_source = True, None
    bus._reconnect.wait = lambda now: 0.0  # type: ignore[method-assign]
    opened = asyncio.Event()

    async def fake_open() -> None:
        bus._up_at = now[0]
        opened.set()

    async def fake_close() -> None:
        return

    bus._open = fake_open  # type: ignore[method-assign]
    bus._close_old = fake_close  # type: ignore[method-assign]
    task = asyncio.create_task(bus._supervise())

    async def close_young(close: Any) -> None:
        bus._up_at = now[0]
        now[0] += 0.5  # well within REJECTED_FAST_SEC of the login
        opened.clear()
        close()
        await asyncio.wait_for(opened.wait(), 5)

    try:
        for i in range(reconnect.REJECTED_FAST_RUN * 2):
            if i % 2:
                await close_young(bus._presence_gap_due)  # the window's end (#1690)
            else:
                now[0] += natsbus.PRESENCE_GAP_SEC  # outside the window: at once
                await close_young(lambda: bus._presence_gap(3, 5))
            assert not bus._close_chosen and bus._reconnect._fast_closes == 0 and not bus._reconnect.slow
        for _ in range(reconnect.REJECTED_FAST_RUN):
            await close_young(bus._wake.set)  # a dead socket, an echo, a flush: unplanned
        assert bus._reconnect.slow
    finally:
        bus._stopping = True
        task.cancel()
        bus.outage.connected()


async def test_bus_info_says_connected_and_since_when_it_is_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """bus_info's `connected` and `down_since` (via NatsPort.link) say a drop at once, unlike on_bus."""
    now = [1767225600.0]  # 2026-01-01T00:00:00Z
    monkeypatch.setattr(outage, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0]))
    state = outage.Outage()
    bus = SimpleNamespace(outage=state, connected=True)
    port = NatsPort(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), ("home",),
                    names=ChannelNames("home", "", "", ()))
    port.use_bus(bus)  # type: ignore[arg-type]
    assert port.link() == {"connected": True, "down_since": None}
    bus.connected = False
    state.lost()
    now[0] += 20.0
    assert port.link() == {"connected": False, "down_since": "2026-01-01T00:00:00+00:00"}
    assert port.offline() == ""  # on_bus keeps its 60 s (outage.NEUTRAL_SEC)
    state.connected()
