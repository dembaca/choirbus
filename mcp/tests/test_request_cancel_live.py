"""RT-6.36 step 2 (#1726): a request to the bridge whose first flush (the one after its subscription, before its
publish) is cancelled or runs out gives the connection up, as a send does.

nats-py matches PONGs to flushes in order and keeps the cancelled PONG future in its queue: the PONG's arrival then ends
the connection's read loop, while the bus went on saying it was connected and heard nothing more, until the missing echo
of its own presence (75 s). The cancel runs against a real nats-server (CB_TEST_NATS=1, the `rig` of test_natsbus.py).
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_natsbus import Rig, _unit_bus, until

from choirbus import requests


async def test_a_request_cancelled_in_its_first_flush_leaves_no_deaf_bus(rig: Rig) -> None:
    """The cancel, then the late PONG, then a message: the bus made a new connection and hears it."""
    alice, _ = await rig.agent("alice")
    bus, events = await rig.agent("bob")
    nc: Any = bus._nc
    gate, waiting, answer = asyncio.Event(), asyncio.Event(), nc._process_pong

    async def held() -> None:
        waiting.set()
        await gate.wait()
        await answer()

    nc._process_pong = held
    asking = asyncio.create_task(requests.request(bus, "history", {}))
    await asyncio.wait_for(waiting.wait(), 5)  # its PING is out and answered; the PONG is held back
    asking.cancel()
    await asyncio.gather(asking, return_exceptions=True)
    assert asking.cancelled()
    gate.set()
    await until(nc._reading_task.done, what="the old connection's read loop to end")
    # before it the server may still hand a message to the old one, and this rig has no login service that would have
    # it read again (RT-6.35 step 3a: test_lost_posts.py)
    await until(lambda: bus.connected and bus._nc is not nc, timeout=8, what="the new connection")
    await alice.post("home", "after the cancel")
    await until(lambda: any("after the cancel" in str(e) for e in events), timeout=8, what="the message")


class Silent:
    """A connection whose flush hears no PONG in time."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def subscribe(self, subject: str, cb: Any = None) -> Silent:
        self.calls.append("subscribe")
        return self

    async def unsubscribe(self) -> None:
        self.calls.append("unsubscribe")

    async def publish(self, subject: str, body: bytes) -> None:
        self.calls.append("publish")

    async def flush(self, timeout: int = 10) -> None:
        raise asyncio.TimeoutError


@pytest.mark.parametrize("replaced", [False, True])
async def test_a_request_whose_first_flush_runs_out_gives_its_connection_up(
        monkeypatch: pytest.MonkeyPatch, replaced: bool) -> None:
    """It fails as a RequestError, with nothing published, and the supervisor makes a new connection; one that
    replaced it meanwhile (`replaced`) stays."""
    bus, _ = _unit_bus()
    nc, newer = Silent(), Silent()
    bus._nc, bus._connected = nc, True  # type: ignore[assignment]
    if replaced:
        async def flush(timeout: int = 10) -> None:
            bus._nc = newer  # type: ignore[assignment]
            raise asyncio.TimeoutError
        monkeypatch.setattr(nc, "flush", flush)
    with pytest.raises(requests.RequestError, match="stopped answering; the request was not sent"):
        await requests.request(bus, "history", {})
    assert nc.calls == ["subscribe", "unsubscribe"] and not newer.calls
    assert bus._connected is replaced and bus._wake.is_set() is not replaced
