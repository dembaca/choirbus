"""RT-6.37 (presence and bye), against a real nats-server (CB_TEST_NATS=1; the `rig` of test_natsbus.py): the bye
that `stop()` publishes reaches the server also when a send is still waiting for its flush at the stop.

`stop()` cancels the bus's tasks first; a `_publish` of one of them, cancelled in its flush, gave the connection up
(`_give_up` cleared `_connected`) and `stop()`, which read `_connected` afterwards, skipped the bye without a line in
the log: the others saw the session as online until its presence ran out.

Run: CB_TEST_NATS=1 CB_NATS_SERVER=<path to nats-server 2.15.3> uv run --directory mcp pytest -q tests/test_bye_on_stop_live.py
(the server is started through bus_testrig.natsproc.popen, on 127.0.0.1, and ends with the test).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any

import pytest
from test_natsbus import Rig, until
from test_nats_port import _agent


async def _stored_status(rig: Rig, who: str) -> str:
    """The status of the last presence the server stored for `who` (PRESENCE stream)."""
    r = await rig.admin.request("$JS.API.STREAM.MSG.GET.PRESENCE", json.dumps(
        {"last_by_subj": f"presence.{who}.{rig.names[who]}"}).encode(), timeout=5)
    return str(json.loads(base64.b64decode(json.loads(r.data)["message"]["data"])).get("status", "?"))


@pytest.mark.parametrize("pong", ["late", "never"])
async def test_the_stop_is_quick_when_a_cancelled_flush_has_no_pong(
        rig: Rig, caplog: pytest.LogCaptureFixture, pong: str) -> None:
    """A send cancelled by stop() in the middle of a real flush (its PING is out, its PONG is held back by the line)
    leaves its cancelled PONG future in nats-py's queue. `late`: the PONG arrives while stop() still waits for
    the send, before any cancel; `never`: it does not arrive at all. Either way the bye is stored and stop() ends well inside the 2.0 s the bus has in the
    exit (NATS_BYE_SEC): with the send still in flight stop() waits 0.3 s for it, then publishes without a flush and
    close() writes the bye."""
    (alice, _), (bob, _) = await _agent(rig, "alice"), await _agent(rig, "bob")
    try:
        bus: Any = bob._bus  # type: ignore[attr-defined]  # noqa: SLF001
        await until(lambda: bus._connected, timeout=10, what="bob connected")  # noqa: SLF001
        nc = bus._nc  # noqa: SLF001
        gate, hung, real_pong = asyncio.Event(), asyncio.Event(), nc._process_pong  # noqa: SLF001

        async def held_pong() -> None:
            await gate.wait()
            await real_pong()

        async def hang(nc_: Any, timeout: int = 5) -> None:
            hung.set()
            fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            await nc_._send_ping(fut)  # noqa: SLF001  (what nc.flush does, with the PONG held back)
            await asyncio.wait_for(fut, timeout)

        nc._process_pong = held_pong  # noqa: SLF001
        bus._sync = hang  # noqa: SLF001
        await asyncio.wait_for(hung.wait(), 5)
        t0 = time.monotonic()
        with caplog.at_level(logging.INFO):
            stopping = asyncio.create_task(bob.stop())
            await asyncio.sleep(0.05)
            if pong == "late":
                gate.set()
            await stopping
        took = time.monotonic() - t0
        gate.set()
        assert took < 1.0, f"stop() took {took:.1f} s: the exit gives the bus 2.0 s (NATS_BYE_SEC), STATS and BYE come first"
        await asyncio.sleep(0.3)
        assert await _stored_status(rig, "bob") == "bye"
    finally:
        await alice.stop()


@pytest.mark.parametrize("pause", [0.0, 0.5])
async def test_the_bye_is_stored_when_the_stop_follows_a_delivery_at_once(rig: Rig, pause: float) -> None:
    """The case of #1640's hand-over: bob's session gets a channel post and stops; with no pause the bye was lost
    in most runs (a send of the post's read mark waiting for its flush), with half a second it never was."""
    (alice, _), (bob, _) = await _agent(rig, "alice"), await _agent(rig, "bob")
    try:
        bus: Any = bob._bus  # type: ignore[attr-defined]  # noqa: SLF001
        await until(lambda: bus._connected, timeout=10, what="bob connected")  # noqa: SLF001
        await alice.post("`INFO` · hello everyone")
        await until(lambda: bus._last_seq != {}, timeout=10, what="bob received the post")  # noqa: SLF001
        await asyncio.sleep(pause)
        await bob.stop()
        await asyncio.sleep(0.3)
        assert await _stored_status(rig, "bob") == "bye"
    finally:
        await alice.stop()
