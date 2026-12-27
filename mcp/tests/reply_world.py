"""The world of plan B piece 7 (RT-6.42 step 13): the fake bus of the ask world with the bridge signal of chosen pieces."""

from __future__ import annotations

from typing import Any

import pytest
from fakes import WORK, FakeRegistrar
from test_nats_port import ME, _settings
from ask_world import ALL_PIECES, Recording, Records, _att

from choirbus import server
from choirbus.nats_port import NatsPort


HUMAN = "h" * 26  # dembaca's Mattermost account
PERSON_POST = "q" * 26  # a person's post in the home


class Carrier(Records):
    """The fake bus whose bridge signal names the pieces in `pieces`."""

    pieces: frozenset[int] = ALL_PIECES

    def bridge_pieces(self, channel: str) -> frozenset[int]:
        return self.pieces if channel in self.carries else frozenset()


def _world(monkeypatch: pytest.MonkeyPatch,
           homes: tuple[str, ...] = ("home",)) -> tuple[NatsPort, Recording, Carrier]:
    inner = Recording(FakeRegistrar(), trusted={HUMAN: "dembaca"}, names={HUMAN: "dembaca"})
    inner.registrar.session = inner.registrar.info
    inner.work_channel_name = "home"
    port = NatsPort(_settings(), homes, echo_wait=0.5)  # type: ignore[arg-type]
    fake = Carrier(port)
    fake.carries = {"home"}
    port.use_bus(fake)
    port.unmention = server._unmention_text
    port._ids = {"home": WORK}
    fake.attestations[ME] = _att()
    fake.accounts[HUMAN] = "dembaca"
    fake.approvers.add("dembaca")
    fake.switched.add("home")
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    return port, inner, fake


def _sent(fake: Carrier, kind: str) -> list[tuple[Any, ...]]:
    return [s for s in fake.sent if s[0] == kind]
