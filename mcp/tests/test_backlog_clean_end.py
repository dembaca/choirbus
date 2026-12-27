"""RT-6.65 step 7 (#1524): a `bye` is a clean end only once it was put on the wire: the last send ended and the
bounded flush after the bye succeeded. Otherwise the marks file says no clean end, so the next process reads the
backlog back by the crash rule."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_natsbus import FakeLogin

from choirbus import backlog, natsbus
from choirbus.backlog import Backlog
from choirbus.natsbus import NatsBus, NatsSettings


class FakeNc:
    """publish, flush (hanging when asked) and close, as NatsBus.stop uses them."""

    def __init__(self, hang: bool = False) -> None:
        self.hang = hang
        self.published: list[str] = []
        self.closed = self.is_closed = False
        self._reading_task: asyncio.Task[None] | None = None

    async def publish(self, subject: str, payload: bytes = b"") -> None:
        self.published.append(subject)

    async def flush(self) -> None:
        if self.hang:
            await asyncio.sleep(60)

    async def close(self) -> None:
        self.closed = True


def _bus(tmp_path: Path, nc: FakeNc) -> tuple[NatsBus, Path]:
    bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice", lambda e: None)
    path = tmp_path / "people.json"
    bus.backlog = Backlog(path, {})
    bus._nc = nc  # type: ignore[assignment]
    bus._connected = True
    return bus, path


@pytest.mark.parametrize("case", ["ended", "send not ended", "flush ran out"])
async def test_a_bye_is_a_clean_end_only_once_it_was_put_on_the_wire(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str) -> None:
    """RT-6.65 step 7 (#1524): clean only when the send ended and the flush after the bye succeeded."""
    monkeypatch.setattr(natsbus, "STOP_BYE_FLUSH_SEC", 0.05)
    nc = FakeNc(hang=case == "flush ran out")
    bus, path = _bus(tmp_path, nc)
    assert not backlog.load_marks(path).clean  # a running process
    if case == "send not ended":
        async def not_ended() -> bool:
            return False
        monkeypatch.setattr(bus, "_let_the_send_end", not_ended)
    await bus.stop()
    assert nc.published and nc.closed  # the bye was published and the connection closed in every case
    assert backlog.load_marks(path).clean == (case == "ended")


@pytest.mark.parametrize("case", ["given up", "given up and closed", "read loop ended"])
async def test_a_connection_that_proves_no_round_trip_makes_no_clean_end(tmp_path: Path, case: str) -> None:
    """RT-6.65 step 7 (#1723): the bye goes out over a connection given up but still open, and over one whose read
    loop ended (nats-py's flush then returns at once), but neither is a clean end; a closed one gets no bye."""
    nc = FakeNc()
    bus, path = _bus(tmp_path, nc)
    if case == "read loop ended":
        nc._reading_task = asyncio.create_task(asyncio.sleep(0))
        await nc._reading_task
    else:
        bus._give_up(nc)  # type: ignore[arg-type]
        nc.is_closed = case == "given up and closed"
        assert not bus._connected
    await bus.stop()
    assert nc.published == ([] if case == "given up and closed" else [bus._presence_subject])
    assert nc.closed and not backlog.load_marks(path).clean
