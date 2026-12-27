"""Frames: split, dedupe, reassemble, limits (#1473). No server needed."""

from __future__ import annotations

import asyncio
import os

import pytest
from acpx.frames import (CLIENT_TO_HOST_MAX, ENC, HOST_TO_CLIENT_MAX, MIB, PART_MAX, Dedupe,
                         Frame, FrameError, Outgoing, Reassembler)
from acpx.host import _lines


def _wire(frame: Frame, **headers: str) -> Frame:
    return Frame.parse({**frame.headers(), **headers}, frame.data)


def test_three_megabytes_come_back_byte_equal() -> None:
    payload = os.urandom(3 * MIB)
    frames = Outgoing(epoch=7).split(payload)
    assert len(frames) == 12 and all(len(f.data) <= PART_MAX for f in frames)
    assert [f.seq for f in frames] == list(range(1, 13)) and {f.msg for f in frames} == {1}
    asm = Reassembler(HOST_TO_CLIENT_MAX)
    results = [asm.add(_wire(f)) for f in frames]
    assert results[:-1] == [None] * 11 and results[-1] == payload


def test_parts_in_the_order_three_one_two() -> None:
    payload = os.urandom(2 * PART_MAX + 10)
    f1, f2, f3 = Outgoing(epoch=1).split(payload)
    asm = Reassembler(HOST_TO_CLIENT_MAX)
    assert asm.add(f3) is None and asm.add(f1) is None
    assert asm.add(f2) == payload


def test_a_duplicate_frame_is_seen_once() -> None:
    f1, f2 = Outgoing(epoch=1).split(os.urandom(PART_MAX + 1))
    seen, asm = Dedupe(), Reassembler(HOST_TO_CLIENT_MAX)
    assert seen.fresh(f1) and not seen.fresh(f1)
    assert asm.add(f1) is None and asm.add(f1) is None  # a part twice is counted once
    assert asm.buffered == PART_MAX
    assert seen.fresh(f2) and asm.add(f2) is not None


def test_dedupe_follows_the_newest_epoch() -> None:
    old = Outgoing(epoch=1).split(b"a")[0]
    new = Outgoing(epoch=2).split(b"b")[0]
    seen = Dedupe()
    assert seen.fresh(old) and seen.fresh(new)
    assert not seen.fresh(old)          # an older epoch after a newer one: dropped
    assert not seen.fresh(new)


def test_a_missing_part_leaves_the_message_open_until_its_deadline() -> None:
    now = [0.0]
    f1, _f2 = Outgoing(epoch=1).split(os.urandom(PART_MAX + 1))
    asm = Reassembler(CLIENT_TO_HOST_MAX, 1, 30.0, clock=lambda: now[0])
    assert asm.add(f1) is None and len(asm.partial) == 1
    now[0] = 29.0
    asm.expire()
    assert len(asm.partial) == 1
    now[0] = 30.5
    asm.expire()
    assert asm.partial == {} and asm.dropped == 1


@pytest.mark.parametrize("enc", ["gzip", "aes-gcm", "", None])
def test_any_encoding_but_none_is_refused(enc: str | None) -> None:
    frame = Outgoing(epoch=1).split(b"{}")[0]
    headers = frame.headers()
    if enc is None:
        del headers[ENC]
    else:
        headers[ENC] = enc
    with pytest.raises(FrameError) as e:
        Frame.parse(headers, frame.data)
    assert e.value.rule == "enc-not-none"


@pytest.mark.parametrize("bad", [{"Acp-Part": "3/2"}, {"Acp-Part": "x"}, {"Acp-Seq": "0"},
                                 {"Acp-Epoch": "-1"}, {"Acp-Msg": ""}])
def test_bad_headers_are_refused(bad: dict[str, str]) -> None:
    frame = Outgoing(epoch=1).split(b"{}")[0]
    with pytest.raises(FrameError, match="bad-headers"):
        _wire(frame, **bad)


def test_a_stream_of_half_messages_does_not_grow_the_buffer() -> None:
    out = Outgoing(epoch=1)
    asm = Reassembler(CLIENT_TO_HOST_MAX, max_incomplete=1, deadline=30.0)
    for _ in range(50):
        first = out.split(os.urandom(3 * PART_MAX))[0]
        assert asm.add(first) is None
        assert len(asm.partial) == 1 and asm.buffered <= PART_MAX
    assert asm.dropped == 49


def test_one_mebibyte_passes_one_more_byte_is_refused() -> None:
    out = Outgoing(epoch=1)
    asm = Reassembler(CLIENT_TO_HOST_MAX, 1, 30.0)
    exact = out.split(os.urandom(CLIENT_TO_HOST_MAX), CLIENT_TO_HOST_MAX)
    assert [asm.add(f) for f in exact][-1] is not None
    over = out.split(os.urandom(CLIENT_TO_HOST_MAX + 1), CLIENT_TO_HOST_MAX + 1)
    with pytest.raises(FrameError, match="message-too-large"):
        asm.add(over[0])
    with pytest.raises(FrameError, match="message-too-large"):
        out.split(b"x" * (CLIENT_TO_HOST_MAX + 1), CLIENT_TO_HOST_MAX)


def test_a_part_that_names_another_count_is_refused() -> None:
    asm = Reassembler(3 * PART_MAX, 1)
    parts = [Frame(1, i, 1, i, 3, b"x" * PART_MAX) for i in (1, 2)]
    assert asm.add(parts[0]) is None and asm.add(parts[1]) is None
    with pytest.raises(FrameError, match="parts-mismatch"):
        asm.add(Frame(1, 3, 1, 3, 2, b"x"))


async def test_an_agent_line_over_the_limit_is_refused() -> None:
    stream = asyncio.StreamReader()
    stream.feed_data(b'{"a":1}\n' + b"x" * 100)
    stream.feed_eof()
    lines = _lines(stream, 50)
    assert await anext(lines) == b'{"a":1}'
    with pytest.raises(FrameError, match="message-too-large"):
        await anext(lines)
