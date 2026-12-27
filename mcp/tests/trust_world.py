"""The fakes of plan B piece 4 (RT-6.41 step 6): a NatsPort without a bot whose trust and owners come from attestation and account records."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fakes import WORK, FakeBus, FakeRegistrar
from test_nats_port import FakeNats, make
from test_natsbus import Rig, _api, _consumer_specs
from record_rig import _record

from choirbus.nats_port import NatsPort
from choirbus.natsbus import Attestation, BotRecord, NatsSettings


HUMAN = "h" * 26      # alice's Mattermost account, bound to the anchor u1
VISITOR = "v" * 26    # a person bound to u9, whom this session does not trust
PEERBOT = "p" * 26    # a registrar bot of a peer agent, linked to NAME_A
NAME_A = "a" * 25
ALICE = (("u1", "alice"),)


def _boom(what: str) -> Any:
    async def boom(*_a: Any, **_k: Any) -> Any:
        raise AssertionError(f"plan B piece 4: a Mattermost call for {what}")
    return boom


def _no_mattermost_trust(monkeypatch: pytest.MonkeyPatch, inner: FakeBus) -> None:
    """Every read the switch takes away fails the test when made."""
    for name in ("trusted_humans", "may_approve", "bot_description", "agent_owner",
                 "agent_attestation", "attestation_record"):
        monkeypatch.setattr(inner, name, _boom(name))


def _attest(fake: FakeNats, agent: str, owner: tuple[str, str], trusted: tuple[tuple[str, str], ...],
            cut: bool = False, exp: float | None = None) -> None:
    fake.owners[agent] = owner[0]
    fake.attestations[agent] = Attestation(owner[0], owner[1], trusted, cut,
                                           fake.server_now + 600 if exp is None else exp)


def _world(**chat: Any) -> tuple[NatsPort, FakeBus, FakeNats]:
    """A port that runs without a bot (ADR-032): its key is its NATS name, no registered bot."""
    port, inner, fake = make(**chat)
    assert fake is not None
    inner.registrar.session = None  # no bot is registered
    inner.token = None  # and none handed in
    fake.server_now = 1_000_000.0
    fake.accounts = {HUMAN: "u1", VISITOR: "u9"}
    _attest(fake, fake.name, ("u1", "alice"), ALICE)
    inner.trusted = {HUMAN: "alice", "x" * 26: "bob"}  # what the host's lookup would say
    return port, inner, fake


def _linked_bot(inner: FakeBus, fake: FakeNats, bot_id: str, username: str, name: str,
                tag: str | None = None) -> None:
    """The bridge's fresh bot record of `name` (RT-6.44 step 3; ADR-032 point 4: the hosts take
    it on its word): the bot, its username the bridge's prefix plus the name, and the owner
    account it names, beside a fresh presence of the name. `tag` is unused (the Mattermost
    status's link tag is gone)."""
    inner.names[bot_id] = username
    inner._agents.add(bot_id)
    fake.prefixes["home"] = "agent-"
    fake.bot_recs[name] = BotRecord(name, bot_id, "agent-" + name, HUMAN, fake.server_now + 600)
    fake.presence[name] = "online"
    fake.bots[name] = bot_id


async def _agent4(rig: Rig, who: str, owner: str | None = None) -> tuple[NatsPort, FakeBus]:
    """An agent whose presence consumer delivers the login service's records, as
    consumers/manager.go makes it: attestations, account records and the home's plan B record."""
    inner = FakeBus(FakeRegistrar())
    inner.registrar.session = inner.registrar.info
    inner.work_channel_name = "home"
    name = rig.names[who]
    for stream, cname, cfg in _consumer_specs(name, ["home"], {}):
        if cname.endswith("_presence"):
            cfg = cfg | {"filter_subjects": [*cfg["filter_subjects"],
                                             "presence.account.mattermost.*.v1"]}  # planb: _consumer_specs
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{cname}", {"stream_name": stream, "config": cfg})
    port = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                    bus_options={"heartbeat_sec": 0.2})
    await _record(rig, who, {"home": WORK})  # the credential's channel record (piece 1)
    await port.start(rig.logins[who], owner=owner or who)
    return port, inner


async def _publish(rig: Rig, subject: str, body: dict[str, Any]) -> None:
    """As the login service writes a record (the streams acknowledge nothing: no_ack)."""
    await rig.admin.publish(subject, json.dumps(body).encode())
    await rig.admin.flush()
