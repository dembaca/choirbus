"""RT-6.42 step 9a: the session's own attestation ends on time, also while nothing arrives that says how late it is."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from replay_rig import _raw
from test_answers_wait_attestation import OWNER, TRUSTED, Lane, lane, pinned  # noqa: F401 — the live session, fixtures
from test_leave_rejoin_live import HOME, world  # noqa: F401 — a fixture
from test_lost_posts import _drop, _person
from test_natsbus import _unit_bus, until

from choirbus import natsbus

LEFT = 3  # seconds the attestation has to go when the connection drops


async def _attested(lane: Lane, left: float, trusted: tuple[str, ...]) -> None:  # noqa: F811
    now = int(time.time())
    body = {"v": 1, "agent": lane.w.me, "home": HOME, "owner": {"anchor": OWNER, "name": OWNER}, "iat": now,
            "exp": int(now + left), "cut": False, "trusted": [{"anchor": a, "name": a} for a in trusted]}
    await lane.w.rig.admin.publish(f"presence.attest.{lane.w.me}.v1", json.dumps(body).encode())
    await lane.w.rig.admin.flush()


def _paused(lane: Lane, seconds: float) -> None:  # noqa: F811
    """The login service's pause after a loss: nothing of the consumers comes for `seconds`."""
    real = lane.w.auth._specs

    def specs() -> list[Any]:
        until_ = time.time() + seconds
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(until_)) + f".{int(until_ % 1 * 1e6):06d}Z"
        return [(s, n, c | {"pause_until": stamp}, k) for s, n, c, k in real()]

    lane.w.auth._specs = specs  # type: ignore[method-assign]


async def _outage(lane: Lane, monkeypatch: pytest.MonkeyPatch, text: str, who: str) -> None:  # noqa: F811
    """The connection is lost until after the attestation's end; `who` writes meanwhile, and the bridge's history brings
    it on the next connection while the consumers are still paused."""
    monkeypatch.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: LEFT + 1.5, None))
    # a server that is away takes reconnect.Schedule's waits (#1819), not `reconnect_waits`
    monkeypatch.setattr(lane.bus._reconnect, "wait", lambda now: LEFT + 1.5)
    port, now = lane.w.port, int(time.time())
    await lane.w.rig.admin.publish(f"presence.bridge.{HOME}.v1", json.dumps(
        {"v": 1, "home": HOME, "people": True, "iat": now, "exp": now + 900}).encode())
    await until(lambda: lane.bus.people_switched(HOME), what="the bridge's signal")
    await port.check_people()
    await _attested(lane, LEFT, (OWNER, "bob", TRUSTED))
    await asyncio.sleep(0.3)
    _paused(lane, 4)
    old = lane.bus._nc
    await _drop(lane.bus)
    await until(lambda: not lane.bus._connected, what="the loss")
    await port.check_people()
    mm, root = "y" * 26, text == "yes"
    said = text if root else f"@{lane.w.me} {text}"
    lane.w.history.append(_raw(mm, int(time.time() * 1000), message=said, root=lane.pid if root else "", anchor=who))
    await _person(lane.w.rig, HOME, {"kind": "post", "mm": mm, "text": said} | ({"root": lane.ask} if root else {}), who)
    await until(lambda: lane.bus._nc not in (None, old) and lane.bus._connected, timeout=20, what="the next connection")


async def _read(lane: Lane, seconds: float) -> list[dict[str, Any]]:  # noqa: F811
    got, end = [], time.monotonic() + seconds
    while time.monotonic() < end:
        await lane.w.port.check_people()
        got += await lane.read(0.3)
    return [i for i in got if "post" in i]


@pytest.mark.parametrize("still", [True, False], ids=["still trusted", "no longer trusted"])
@pytest.mark.parametrize("text", ["yes", "please look"])
async def test_the_first_post_after_an_outage_waits_for_the_new_attestation(
        lane: Lane, monkeypatch: pytest.MonkeyPatch, text: str, still: bool) -> None:  # noqa: F811
    await _outage(lane, monkeypatch, text, TRUSTED)
    assert await _read(lane, 2.5) == [] and not lane.answered()
    await _attested(lane, 900, (OWNER, "bob", *((TRUSTED,) if still else ())))
    got = await _read(lane, 5)
    assert [i["from_trusted_human"] for i in got] == [still], got
    assert lane.answered() is (still and text == "yes")


async def test_with_pinned_keys_the_pins_say_who_counts(pinned: Lane, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """Whatever the last attestation said: a person without a pinned key approves nothing."""
    await _outage(pinned, monkeypatch, "yes", TRUSTED)
    got = await _read(pinned, 2.5)
    await _attested(pinned, 900, (OWNER, "bob", TRUSTED))
    got += await _read(pinned, 5)
    assert not any(i["from_trusted_human"] for i in got) and not pinned.answered()


# --- the clock alone ---------------------------------------------------------------------------------------------------

@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The steady clock, set by the test; the wall clock and time.monotonic() stay the host's."""
    at = [5000.0]
    monkeypatch.setattr(natsbus, "steady", lambda: at[0])
    return at


def _ends(exp: float) -> natsbus.NatsBus:
    bus, _ = _unit_bus()
    bus._see(1000.0)
    bus._keep_attestation(bus.name, 1, 1000.0, natsbus.Attestation(
        owner_anchor=OWNER, owner_name=OWNER, trusted=((TRUSTED, TRUSTED),), cut=False, exp=exp))
    return bus


def test_an_attestation_ends_while_nothing_comes(clock: list[float]) -> None:
    bus = _ends(1100.0)
    clock[0] += 99
    assert bus.attestation_of(bus.name)
    clock[0] += 1
    assert bus.attestation_of(bus.name) is None and bus.server_now == 1000.0


def test_an_older_message_sets_the_clock_not_back(clock: list[float]) -> None:
    bus = _ends(1100.0)
    clock[0] += 200
    bus._see(1010.0)  # newer than the last one seen, older than what has passed since: delivered again
    assert bus.attestation_of(bus.name) is None
    clock[0] += 1
    bus._see(1300.0)
    clock[0] += 5
    assert bus._passed() == 1305.0


def _echo(bus: natsbus.NatsBus, header: dict[str, str], stamp: float) -> None:
    """The own presence comes back, stamped by the server at `stamp`."""
    bus._note_echo(SimpleNamespace(headers=header, subject=bus._presence_subject), SimpleNamespace(time=stamp))
    bus._see(stamp)


@pytest.mark.parametrize("took", [0.0, 0.2, 60.0])
def test_the_own_echo_brings_a_clock_that_is_ahead_back(clock: list[float], took: float) -> None:
    """The server's clock ran 1200 s ahead and was set right; the real time has caught up with the newest stamp."""
    bus = _ends(1100.0)
    bus._see(2200.0)
    clock[0] += 1300
    sent = bus._sending()
    assert bus._passed() == 3500.0
    clock[0] += took
    _echo(bus, sent, 2300.0 + took / 2)  # the server's time is 2300 + took
    for _ in range(2):
        assert 2300.0 + took <= bus._passed() - (clock[0] - 6300.0 - took) <= 2300.0 + took * 1.5
        clock[0] += 10


def test_an_own_echo_never_sets_the_clock_behind_the_server(clock: list[float]) -> None:
    """An echo stamped late, after a wait in the send buffer, and one that is delivered late."""
    bus = _ends(1100.0)
    late, slow = bus._sending(), bus._sending()
    clock[0] += 100
    assert bus.attestation_of(bus.name) is None
    _echo(bus, late, 1100.0)  # stamped only now
    assert bus._passed() == 1100.0
    _echo(bus, slow, 1000.0)  # stamped at once, here only now
    assert bus._passed() == 1100.0 and bus.attestation_of(bus.name) is None


@pytest.mark.parametrize("by", [-86400.0, 86400.0])
def test_a_wall_clock_that_jumps_changes_nothing(monkeypatch: pytest.MonkeyPatch, by: float) -> None:
    bus, real = _ends(1100.0), time.time
    monkeypatch.setattr(time, "time", lambda: real() + by)
    assert bus.attestation_of(bus.name) and bus._passed() < 1060


def test_the_steady_clock_never_lags_behind_the_one_that_stops_in_a_sleep() -> None:
    a, b = time.monotonic(), natsbus.steady()
    time.sleep(0.05)
    assert natsbus.steady() - b >= time.monotonic() - a - 0.02
