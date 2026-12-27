"""Resume: the host's buffer, acks, resends, gaps, backpressure, stalls (#1473). No server."""

from __future__ import annotations

import asyncio

import pytest
from acpx.frames import Frame
from acpx.resume import InOrder, OutBuffer


def _frame(seq: int, size: int = 10, epoch: int = 1) -> Frame:
    return Frame(epoch, seq, seq, 1, 1, b"x" * size)


async def _filled(n: int, **kw: object) -> OutBuffer:
    buf = OutBuffer(**kw)  # type: ignore[arg-type]
    for seq in range(1, n + 1):
        await buf.put(_frame(seq))
    return buf


async def test_a_missing_frame_is_asked_for_and_sent_again() -> None:
    buf = await _filled(3)
    client = InOrder()
    assert client.push(_frame(1)) == [_frame(1)]
    assert client.push(_frame(3)) == [] and client.missing == 2
    gap, frames = buf.since(client.missing)
    assert gap is None and [f.seq for f in frames] == [2, 3]
    delivered = [f.seq for f in frames for f in client.push(f)]
    assert delivered == [2, 3] and client.missing is None and client.next == 4


async def test_what_the_buffer_no_longer_holds_is_an_explicit_gap() -> None:
    buf = await _filled(6)
    buf.ack(4)                     # another reader acknowledged up to 4
    gap, frames = buf.since(2)
    assert gap == (2, 5) and [f.seq for f in frames] == [5, 6]
    client = InOrder()
    client.push(_frame(1))
    assert client.gap(1, *gap) == []
    assert client.gaps == [(2, 5)] and client.next == 5
    assert [f.seq for f in frames for f in client.push(f)] == [5, 6]


async def test_duplicates_and_older_epochs_are_dropped_by_the_client() -> None:
    client = InOrder()
    assert client.push(_frame(1, epoch=2))
    assert client.push(_frame(1, epoch=2)) == []
    assert client.push(_frame(2, epoch=1)) == []
    assert [f.seq for f in client.push(_frame(1, epoch=3))] == [1]  # a new epoch starts at 1


async def test_a_full_buffer_waits_until_an_ack() -> None:
    buf = await _filled(10, limit=100)
    assert buf.full
    put = asyncio.create_task(buf.put(_frame(11)))
    await asyncio.sleep(0.05)
    assert not put.done() and buf.last_seq == 10   # backpressure: nothing dropped
    buf.ack(1)
    await asyncio.wait_for(put, 1)
    assert buf.last_seq == 11 and buf.size <= 100


async def test_no_ack_for_too_long_stalls_and_keeps_the_newest() -> None:
    now = [0.0]
    buf = await _filled(10, limit=100, stall_after=120.0, clock=lambda: now[0])
    put = asyncio.create_task(buf.put(_frame(11)))
    now[0] = 119.0
    assert not buf.overdue()
    now[0] = 120.0
    assert buf.overdue()
    buf.stall()
    await asyncio.wait_for(put, 1)          # stalled: the oldest frame made room
    assert not buf.overdue()
    gap, frames = buf.since(1)
    assert gap == (1, 2) and [f.seq for f in frames] == list(range(2, 12))


async def test_an_ack_ends_a_stall() -> None:
    buf = await _filled(3, stall_after=1.0, clock=lambda: 5.0)
    buf.stall()
    buf.ack(3)
    assert not buf.stalled and buf.waiting_since is None and buf.since(1) == ((1, 4), [])


@pytest.mark.parametrize("n", [0, 99])
async def test_a_resend_outside_what_was_sent(n: int) -> None:
    buf = await _filled(3)
    gap, frames = buf.since(n)
    assert gap is None and [f.seq for f in frames] == ([] if n > 3 else [1, 2, 3])
