"""The world of plan B piece 6 (RT-6.11): a NatsPort over a fake bus beside a chat that records every Mattermost call an ask could make."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from fakes import WORK, FakeBus, FakeRegistrar
from test_nats_port import ME, FakeNats, _settings

from choirbus import a2a, server
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Attestation, PersonEvent, PersonMessage


HUMAN = "h" * 26  # dembaca's Mattermost account
MM_COPY = "c" * 26  # the bridge's copy of the ask in Mattermost
P = a2a.DEFAULT_PREFIX
ALL_PIECES = frozenset(n for n in range(1, 16) if n != 14)  # every plan B piece (ADR-032)

# What an ask could call on Mattermost: none of it may run with the switch on.
TRAPPED = ("post", "add_reaction", "remove_reaction", "reactions", "thread", "humans_among",
           "post_sync", "dm")


class Recording(FakeBus):
    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.mm_calls: list[str] = []


def _trap(name: str) -> Any:
    original = getattr(FakeBus, name)

    async def trapped(self: Recording, *a: Any, **kw: Any) -> Any:
        self.mm_calls.append(name)
        return await original(self, *a, **kw)
    return trapped


for _n in TRAPPED:
    if hasattr(FakeBus, _n) and asyncio.iscoroutinefunction(getattr(FakeBus, _n)):
        setattr(Recording, _n, _trap(_n))


class Records(FakeNats):
    """The fake bus with the login service's account records by name (RT-6.42 step 3)."""

    carries: set[str] = {"home"}  # channels whose fresh bridge signal names every piece

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.stale: set[str] = set()  # accounts whose own record is stale: they name nobody

    def bridge_pieces(self, channel: str) -> frozenset[int]:
        return ALL_PIECES if channel in self.carries else frozenset()

    def bot_records(self) -> dict[str, Any]:
        return {}  # no agent's bot record: piece 2 names agents by their NATS names

    def channel_ids(self) -> dict[str, str] | None:
        return {"home": WORK}  # the credential's channel record (piece 1)

    def account_person(self, account: str) -> tuple[str, str] | None:
        anchor = self.accounts.get(account, "-")
        return (anchor, anchor) if anchor != "-" and account not in self.stale else None


def _att() -> Attestation:
    return Attestation(owner_anchor="dembaca", owner_name="dembaca", trusted=(("dembaca", "dembaca"),),
                       cut=False, exp=1e12)


def _world(monkeypatch: pytest.MonkeyPatch) -> tuple[NatsPort, Recording, Records]:
    inner = Recording(FakeRegistrar(), trusted={HUMAN: "dembaca"}, names={HUMAN: "dembaca"})
    inner.registrar.session = None  # no bot is registered (ADR-032)
    inner.token = None
    inner.work_channel_name = "home"
    port = NatsPort(_settings(), ("home",), echo_wait=0.5)  # type: ignore[arg-type]
    fake = Records(port)
    fake.carries = {"home"}
    port.use_bus(fake)
    port.unmention = server._unmention_text
    port._ids = {"home": WORK}
    fake.attestations[ME] = _att()
    fake.accounts[HUMAN] = "dembaca"
    fake.approvers.add("dembaca")
    fake.switched.add("home")  # the bridge carries the home's people (RT-6.42 step 7)
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    return port, inner, fake


def _person(seq: int, message: PersonMessage, t: float | None = None, anchor: str = "dembaca") -> PersonEvent:
    return PersonEvent("home", anchor, seq, time.time() if t is None else t, message)
