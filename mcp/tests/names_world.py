"""The world of plan B piece 2 (RT-6.37, RT-6.44): a home over NATS whose roster, bot link and account records come from presence records."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fakes import WORK, FakeBus, FakeRegistrar
from test_nats_port import _settings
from test_natsbus import T0, FakeMsg, _presence_reply, _unit_bus

from choirbus import lease, natsbus
from choirbus.nats_port import NatsPort
from choirbus.natsbus import NatsBus, encode_presence


BOT_A = "a" * 26
ALICE = "u" * 26  # alice's Mattermost account
AGENT_A = "m" * 25  # a NATS name: 25 characters, since #274
AGENT_B = "n" * 25


def _bot_body(agent: str = AGENT_A, **over: Any) -> bytes:
    rec: dict[str, Any] = {"v": 1, "agent": agent, "bot": BOT_A, "username": "bb-" + agent,
                           "owner_account": ALICE, "iat": int(T0), "exp": int(T0) + 180}
    rec.update(over)
    return json.dumps(rec).encode()


def _account_body(**over: Any) -> bytes:
    rec: dict[str, Any] = {"v": 1, "account": ALICE, "anchor": "alice", "name": "alice", "approver": False,
                           "token_iat": 1, "iat": 2, "exp": int(T0) + 900}
    rec.update(over)
    return json.dumps(rec).encode()


TRAPPED = ("channel_users", "presences", "usernames", "username", "agents", "bot_accounts", "agent_owner",
           "bot_description", "agent_attestation", "attestation_record", "bots_named", "is_member",
           "attested_circle", "own_anchors", "may_approve", "humans_among", "post_channel_id")


class NoMattermost(FakeBus):
    """A chat that records every read of Mattermost's users, statuses, owners and channel members."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.reads: list[str] = []


def _trap(name: str) -> Any:
    original = getattr(FakeBus, name)

    async def trapped(self: NoMattermost, *a: Any, **kw: Any) -> Any:
        self.reads.append(name)
        return await original(self, *a, **kw)
    return trapped


for _n in TRAPPED:
    setattr(NoMattermost, _n, _trap(_n))


async def _world(monkeypatch: pytest.MonkeyPatch, records: bool = True,
                 claims: tuple[str, ...] = (AGENT_A, AGENT_B), attested: bool = False) -> tuple[NatsPort, NatsBus, NoMattermost]:
    """A home `home` over NATS: agent-a (owner alice, a bridge bot, a card), agent-b (owner alice,
    no bot), the bridge's signal naming the prefix `bb-`, alice's account record. `attested`: the
    login service's records of both agents and of this session, which the crown needs, since
    every owner comes from the login service (plan B piece 4, RT-6.38 step 1)."""
    inner = NoMattermost(FakeRegistrar())
    inner.registrar.session = inner.registrar.info
    inner.work_channel_name = "home"
    bus, _ = _unit_bus()
    port = NatsPort(_settings(), ("home",))  # type: ignore[arg-type]
    port.use_bus(bus)
    port._ids = {"home": WORK}
    port._names = {}
    bus._connected, bus._nc, bus._synced = True, object(), True  # type: ignore[assignment]
    seq = 0

    async def msg(subject: str, data: bytes, t: float) -> None:
        nonlocal seq
        seq += 1
        await bus._on_presence_msg(FakeMsg(subject, _presence_reply(bus, seq, seq, t), data))

    card = natsbus.PresenceCard(usage="ctx 62% · 5h 40%", release="v0.104.0 unchecked", state="working")
    await msg(f"presence.alice.{AGENT_A}", encode_presence("online", "", "", card), T0)
    await msg(f"presence.alice.{AGENT_B}", encode_presence("online"), T0)
    for who in (AGENT_A, AGENT_B):
        await msg(f"presence.member.home.{who}", natsbus.encode_claim(), T0)
    for who in claims:  # the crown claim is the login-pinned sign of the hello's home (perms.go)
        await msg(f"presence.crown.home.{who}", natsbus.encode_claim(), T0)
    await msg("presence.bridge.home.v1", json.dumps({"v": 1, "home": "home", "people": True, "iat": int(T0),
                                                     "exp": int(T0) + 180, "bot_prefix": "bb-"}).encode(), T0)
    if records:
        await msg(f"presence.account.mattermost.{ALICE}.v1", _account_body(), T0)
        await msg(f"presence.bot.{AGENT_A}.v1", _bot_body(), T0)
    if attested:  # this session's own presence pins its anchor (no membership: no row of its own)
        await msg(f"presence.alice.{bus.name}", encode_presence("online"), T0)
        for who in (AGENT_A, AGENT_B, bus.name):
            await msg(f"presence.attest.{who}.v1", _attest_body(who, "home"), T0)
    lease.use_nats("home", port)  # type: ignore[arg-type]
    return port, bus, inner


def _attest_body(agent: str, home: str, owner: str = "alice") -> bytes:
    """The login service's record with the hello's home (RT-6.41, #255), as it writes it."""
    return json.dumps({"v": 1, "agent": agent, "home": home,
                       "home_owner": owner, "owner": {"anchor": owner, "name": owner}, "trusted": [], "cut": False,
                       "iat": int(T0), "exp": int(T0) + 900}).encode()
