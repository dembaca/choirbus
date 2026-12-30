"""RT-6.38 step 3 (#1806): the heartbeat's early wake never spins. A round that ends before its tick
(the client gone, an error, a sweep that raises) while the NATS view gives this agent the crown leaves
the reason unnoted; the wait still lets the first half second pass, so the event loop keeps running."""

import asyncio
import time

import pytest

from choirbus import lease, receipt
from test_crown_mark_follows_view import w  # noqa: F401
from test_crown_nats import NAME_ME


def _client(w, how, calls, broken):  # noqa: F811
    """The heartbeat's get_client: the port, until broken turns on and `how` takes the client away."""
    async def get_client():
        calls["n"] += 1
        if calls["n"] > 3000:
            raise asyncio.CancelledError  # the only way out of a loop that never yields
        if not broken["on"]:
            return w.port
        if how == "client gone":
            return None
        if how == "raises":
            raise RuntimeError("no client")
        return w.port

    return get_client


def _break(monkeypatch, how):
    """What else `how` breaks besides the client: the sweep, or the mirror."""
    def bad():
        raise OSError("disk full")

    if how == "sweep raises":
        monkeypatch.setattr(receipt, "sweep", bad)
    if how == "not mirrored":
        monkeypatch.setattr(lease, "status_mirrored", lambda *_a: False)


@pytest.mark.parametrize("how", ["not mirrored", "client gone", "raises", "sweep raises"])
async def test_a_round_before_its_tick_does_not_spin(w, monkeypatch, how):  # noqa: F811
    monkeypatch.setenv("CB_CROWN_BEAT_SEC", "60")
    calls = {"n": 0}
    broken = {"on": False}
    task = asyncio.get_running_loop().create_task(lease.heartbeat(_client(w, how, calls, broken)))
    await asyncio.sleep(0.7)
    assert lease.crown_shown(NAME_ME)
    broken["on"] = True
    _break(monkeypatch, how)
    lease._note_beat(NAME_ME, "")
    lease._save_coord(NAME_ME, 0, 0, 0)  # the mirror ran out: the view gives the crown, nothing armed
    before = calls["n"]
    lease.crown_input()
    started = time.monotonic()
    await asyncio.sleep(0.2)
    blocked = time.monotonic() - started
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert calls["n"] - before <= 2, how
    assert blocked < 0.5, how
