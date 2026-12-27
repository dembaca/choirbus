"""RT-6.43 step 5, #1767: an ask's full card is a core publish nobody confirms, so the host sends it
again while the ask is open (`NatsBus.publish_cards`)."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from choirbus import natsbus
from choirbus.natsbus import OpenAsk
from test_console_records import _bus_with_capture


class _Clock:
    """natsbus's time, moved by hand; asyncio's own clock is not touched."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return 1764061800.0 + self.now


def _card_bus(monkeypatch: pytest.MonkeyPatch, asked: int = 1) -> tuple[Any, list[int], list[OpenAsk], _Clock]:
    """A bus with `asked` open asks n1:home:1…, the sequences of the cards it sent, and the clock."""
    bus, sent = _bus_with_capture()
    clock = _Clock()
    monkeypatch.setattr(natsbus, "time", clock)
    seqs: list[int] = []

    async def publish(subject: str, body: bytes) -> None:
        seqs.append(int(subject.rsplit(".", 1)[1]))
    bus._publish = publish
    open_asks = [OpenAsk(f"n1:home:{n}", "approval", "carol", f"Merge {n}?", 100 + n) for n in range(1, asked + 1)]
    bus.ask_source = lambda: list(open_asks)
    return bus, seqs, open_asks, clock


def _beats(bus: Any, clock: _Clock, seqs: list[int], n: int) -> list[list[int]]:
    """`n` heartbeats: what each sent."""
    out = []
    for _ in range(n):
        clock.now += natsbus.HEARTBEAT_SEC
        had = len(seqs)
        asyncio.run(bus.publish_cards())
        out.append(seqs[had:])
    return out


def test_a_lost_first_card_goes_out_again_after_a_minute_and_then_every_ten(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bus, seqs, _, clock = _card_bus(monkeypatch)
    asyncio.run(bus.publish_cards())  # this one the server never stores
    assert seqs == [1]
    assert _beats(bus, clock, seqs, 2) == [[], [1]]
    again = _beats(bus, clock, seqs, 43)
    assert [i for i, got in enumerate(again) if got] == [20, 41]  # over ASK_RENEW_SEC since the last


def test_a_card_pushed_out_by_twenty_newer_ones_comes_back(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, seqs, open_asks, clock = _card_bus(monkeypatch)
    asyncio.run(bus.publish_cards())
    _beats(bus, clock, seqs, 2)
    for n in range(2, 22):  # each asked, shown and resolved: a console of 20 has dropped card 1
        open_asks.append(OpenAsk(f"n1:home:{n}", "approval", "zed", "x", 100 + n))
        _beats(bus, clock, seqs, 1)
        open_asks.pop()
    assert seqs.count(1) == 2 and len(set(seqs)) == 21
    assert [1] in _beats(bus, clock, seqs, 2)


def test_a_resolved_asks_card_never_goes_out_again(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, seqs, open_asks, clock = _card_bus(monkeypatch)
    asyncio.run(bus.publish_cards())
    open_asks.clear()  # resolve_ask
    assert not any(_beats(bus, clock, seqs, 45)) and seqs == [1]
    assert not bus._cards_sent


def test_many_asks_send_one_card_a_heartbeat_and_only_the_records_asks(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """25 open asks: a card for the 20 the record lists alone; the second copies and then the
    renewals one per heartbeat, none kept longer than ASK_RENEW_SEC plus the other 19's turns."""
    bus, seqs, _, clock = _card_bus(monkeypatch, asked=25)
    asyncio.run(bus.publish_cards())
    assert seqs == list(range(1, natsbus.ASK_MAX + 1))
    got = _beats(bus, clock, seqs, 200)
    assert max(len(g) for g in got) == 1
    second = [g[0] for g in got[1:21]]
    assert sorted(second) == list(range(1, 21))
    last: dict[int, int] = dict.fromkeys(range(1, 21), 0)
    for beat, g in enumerate(got):
        for seq in g:
            assert beat - last[seq] <= 22
            last[seq] = beat
    assert all(200 - beat <= 22 for beat in last.values())
    # a wake between two heartbeats (asks_changed) sends nothing again
    had = len(seqs)
    asyncio.run(bus.publish_cards())
    assert len(seqs) == had


def test_a_refused_second_copy_waits_and_is_sent_later(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, seqs, _, clock = _card_bus(monkeypatch)
    asyncio.run(bus.publish_cards())
    accept = bus._publish

    async def refuse(subject: str, body: bytes) -> None:
        raise natsbus.NatsBusError("publish refused by the server: no permission for it")
    bus._publish = refuse
    _beats(bus, clock, seqs, 2)
    bus._publish = accept
    assert not any(_beats(bus, clock, seqs, 19))  # CARD_RETRY_SEC
    assert any(_beats(bus, clock, seqs, 2)) and seqs == [1, 1]
