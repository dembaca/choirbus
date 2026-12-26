"""A crown claim's withdrawal (#1573, RT-6.38 step 1): the JSON text "withdrawn" on the claim's
subject drops the agent's claim, its place and any handover it gave or took; the withdrawal is kept
24 h, so a late claim from before it, or a renewal of such a claim, counts for nothing. The shared
cases (tests/vectors/crown-withdraw.json) are read by the console's and the bridge's tests too."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from test_nats_port import _settings as _port_settings
from test_natsbus import FakeMsg, _presence_reply, _unit_bus

from choirbus import lease, natsbus
from choirbus.nats_port import NatsPort, _awaited_of, _handover_of, _view_holder
from choirbus.natsbus import NatsBus, encode_claim, encode_withdrawal

_VECTORS = Path(__file__).resolve().parents[2] / "tests" / "vectors" / "crown-withdraw.json"
HOME = "home"


class _Feed:
    """Delivers messages to a bus's presence consumer: one consumer sequence for all, every
    delivery with nothing pending (the bus is synced)."""

    def __init__(self, bus: NatsBus) -> None:
        self.bus, self.cseq, self.latest = bus, 0, 0.0

    async def send(self, subject: str, data: bytes, sseq: int, at: float) -> None:
        self.cseq += 1
        await self.bus._on_presence_msg(FakeMsg(subject, _presence_reply(self.bus, sseq, self.cseq, at), data))

    async def fresh(self, names: list[str], at: float) -> None:
        """Every name's presence at `at`, when it is the newest time yet."""
        if at <= self.latest:
            return
        self.latest = at
        for name in names:
            await self.send(f"presence.-.{name}", natsbus.encode_presence("online"), 900_000 + self.cseq, at)


def _body(ev: dict[str, Any]) -> bytes:
    if "body" in ev:
        return str(ev["body"]).encode()
    if ev.get("withdrawn"):
        return encode_withdrawal()
    return encode_claim(bool(ev.get("take")), str(ev.get("to", "")), float(ev.get("since", 0.0)))


def _holder(bus: NatsBus, now: float) -> str:
    """The view's holder as NatsPort computes it (_handover_of, _awaited_of, _view_holder), every
    candidate standing."""
    standing = bus.candidates(HOME, now)
    got, info, flags = bus.handover(HOME), bus.claim_info(HOME), bus.claim_flags(HOME)

    def last(a: str) -> float:
        return info.get(a, (0, 0.0))[1]

    def pending(a: str) -> bool:
        return flags.get(a, (False, ""))[0] and now - last(a) < natsbus.TAKE_PENDING_SEC

    within = got is not None and now - max(got[2], last(got[1])) < 2 * lease.crown_beat_sec()
    handover, _ = _handover_of(got, now, "me", standing, pending)
    awaited = "" if handover is not None else _awaited_of(got, now, standing, within, last)
    return _view_holder(standing, handover, within, awaited)


@pytest.mark.parametrize("case", json.loads(_VECTORS.read_text())["cases"], ids=lambda c: c["name"])
async def test_the_withdraw_vectors_hold_as_on_the_bridge(case: dict[str, Any],
                                                          caplog: pytest.LogCaptureFixture) -> None:
    """#1573 (RT-6.38 step 1): the claim order and the holder after withdrawals, from the cases the
    bridge's presence.Claims and the console's fleet view read too; an empty body stays an error."""
    caplog.set_level(logging.WARNING, logger=natsbus.log.name)
    bus, _ = _unit_bus()
    feed, events = _Feed(bus), case["events"]
    names = sorted({ev["name"] for ev in events})
    for i, name in enumerate(names):
        await feed.send(f"presence.member.{HOME}.{name}", encode_claim(), 800_000 + i, float(events[0]["at"]))
    for i, ev in enumerate(events, 1):
        await feed.fresh(names, float(ev["at"]))
        caplog.clear()
        await feed.send(f"presence.crown.{HOME}.{ev['name']}", _body(ev), int(ev.get("seq", i)), float(ev["at"]))
        assert ("dropped a malformed presence message" in caplog.text) == bool(ev.get("error")), ev
    now = float(case["now"])
    await feed.fresh(names, now)
    assert bus.candidates(HOME, now) == case["order"]
    assert _holder(bus, now) == case["holder"]


def test_a_withdrawal_is_the_json_text_and_nothing_else_is() -> None:
    """#1573: a JSON string, not an object; an empty body, another text or an object is none."""
    assert encode_withdrawal() == b'"withdrawn"'
    assert natsbus.is_withdrawal(b'"withdrawn"') and natsbus.is_withdrawal(b' "withdrawn"\n')
    for body in (b"", b'"Withdrawn"', b'{"v":1,"withdrawn":true}', b"withdrawn", b"\xff", b'"withdrawn"' * 9):
        assert not natsbus.is_withdrawal(body), body
    with pytest.raises(natsbus.MessageError):
        natsbus.decode_claim(encode_withdrawal())  # no claim: the membership subject refuses it


async def test_a_withdrawal_is_kept_a_day_then_forgotten() -> None:
    """#1573: the withdrawal's time and sequence are kept MAX_AGE_SEC, as the stream keeps a claim."""
    bus, _ = _unit_bus()
    feed = _Feed(bus)
    await feed.send(f"presence.crown.{HOME}.a", encode_claim(), 1, 1000.0)
    await feed.send(f"presence.crown.{HOME}.a", encode_withdrawal(), 2, 1010.0)
    assert bus._withdrawn == {(HOME, "a"): (1010.0, 2)} and "a" not in bus.claim_info(HOME)
    await feed.send("presence.-.b", natsbus.encode_presence("online"), 3, 1010.0 + natsbus.MAX_AGE_SEC + 61)
    assert bus._withdrawn == {}


async def test_a_withdrawal_older_than_the_claim_in_view_changes_nothing() -> None:
    """#1573: a claim newer than the withdrawal stays (by time, then sequence)."""
    bus, _ = _unit_bus()
    feed = _Feed(bus)
    await feed.send(f"presence.crown.{HOME}.a", encode_claim(), 5, 1000.0)
    await feed.send(f"presence.crown.{HOME}.a", encode_withdrawal(), 4, 990.0)
    assert bus.claim_info(HOME) == {"a": (5, 1000.0)} and not bus._withdrawn


async def test_the_claim_after_a_withdrawal_names_no_since(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1573 (RT-6.38 step 1): the writer clears `since`. A renewal names its claim's place while
    the claim is in view; after NatsBus.withdraw the bus has no claim of its own, so the next
    renewal (lease's `claim(home, renew=True)`) goes out as a plain claim without `since`."""
    bus, _ = _unit_bus()
    sent: list[tuple[str, bytes]] = []
    feed = _Feed(bus)

    async def publish(subject: str, data: bytes) -> None:
        sent.append((subject, data))
        await feed.send(subject, data, 10 + len(sent), 90_000.0 + len(sent))  # its own copy comes back

    bus._publish = publish  # type: ignore[method-assign]
    monkeypatch.setattr(NatsPort, "_renews_everywhere", staticmethod(lambda bus, home, place: True))
    port = NatsPort(_port_settings(), (HOME,), echo_wait=0.5)  # type: ignore[arg-type]
    port.use_bus(bus)
    await feed.send(f"presence.crown.{HOME}.{bus.name}", encode_claim(), 1, 1000.0)
    await port.claim(HOME, renew=True)
    assert natsbus.decode_claim_since(sent[-1][1]) == 1000.0  # the renewal keeps the place
    await bus.withdraw(HOME)
    assert sent[-1] == (f"presence.crown.{HOME}.{bus.name}", b'"withdrawn"')
    assert bus.name not in bus.claim_info(HOME)
    await port.claim(HOME, renew=True)
    assert natsbus.decode_claim_since(sent[-1][1]) == 0.0  # a plain claim, at the back
    assert bus.claim_info(HOME)[bus.name][1] == 90_003.0
