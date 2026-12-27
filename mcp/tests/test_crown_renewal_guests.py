"""Who holds the crown's renewal back (RT-6.38 step 1, #1588): the agents with a claim in the home, whose hosts
read the claim order, and no guest. The live tests need a real nats-server (CB_TEST_NATS=1, CB_NATS_SERVER)."""

from __future__ import annotations

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World, _two, w  # noqa: F401 — w is the fixture
from test_natsbus import Rig, _login_service, rig, until  # noqa: F401

from choirbus import lease
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Attestation, NatsBus, NatsSettings, PresenceCard

NEW, OLD = "v0.133.0 plugin", "v0.130.0 plugin"


async def _renewed(w: World, *, claim: bool, presence: str = "online", owner: str = "alice") -> list[float]:  # noqa: F811
    """This agent holds, agent-a is current and agent-b, a member, is on 0.130.0. How far each renewal that
    named a `since` is from this agent's place, after its tick 23 h later."""
    await _two(w, me_first=True)
    await w.tick()
    place = w.fake.claims[HOME][NAME_ME][1]
    w.fake.cards |= {NAME_ME: PresenceCard(release=NEW), NAME_A: PresenceCard(release=NEW),
                     NAME_B: PresenceCard(release=OLD)}
    w.fake.members.add((HOME, NAME_B))
    w.fake.owners[NAME_B] = owner
    w.fake.server_now += lease.CLAIM_RENEW_SEC + 1
    if claim:
        w.fake.claims[HOME][NAME_B] = (99, w.fake.server_now - 3600)
    w.fake.presence |= {NAME_ME: "online", NAME_A: "online", NAME_B: presence}
    await w.tick()
    return [since - place for since in w.fake.renewals]


async def test_an_older_guest_holds_no_renewal_back(w: World) -> None:  # noqa: F811
    """The roster does not list it either, so nobody could see why the crown moved."""
    assert await _renewed(w, claim=False) == [0.0]
    assert {r["id"]: r["guest"] for r in w.port.roster_rows(HOME)}[NAME_B] is True
    assert NAME_B not in {r.user_id for r in await lease.roster(w.port)}  # type: ignore[arg-type]
    assert lease.renewal_held() == {}


@pytest.mark.parametrize("presence", ["online", "bye"])
@pytest.mark.parametrize("owner", ["alice", "carol"])
async def test_an_older_agent_of_the_home_still_does(w: World, presence: str, owner: str) -> None:  # noqa: F811
    """It has a claim: it reads the order, also as another person's agent, which may follow the crown (RT-6.54)."""
    assert await _renewed(w, claim=True, presence=presence, owner=owner) == []


async def test_another_persons_agent_claims_in_its_home_though_it_never_holds(w: World) -> None:  # noqa: F811
    """What the rule stands on: each host that reads the order has a claim, one that may not hold the crown too."""
    await _two(w, me_first=False)
    w.fake.claims[HOME].pop(NAME_ME, None)
    w.fake.owners[NAME_ME] = "carol"
    w.fake.attestations[NAME_ME] = Attestation("carol", "carol", (("carol", "carol"),), False,
                                               w.fake.server_now + 3600, home_owner="alice")
    await w.tick()
    view = w.port.crown_view(HOME)
    assert view is not None and view.holder == NAME_A and NAME_ME not in view.candidates
    assert NAME_ME in w.fake.claims[HOME]


async def test_a_guest_computes_no_crown_of_the_channel_it_visits(w: World) -> None:  # noqa: F811
    await _two(w, me_first=True)
    w.fake.members.add(("other", NAME_ME))
    w.fake.claims["other"] = {NAME_A: (3, w.fake.server_now)}
    assert w.port.crown_view(HOME) is not None and w.port.crown_view("other") is None


# --- on a real server --------------------------------------------------------------------------------

async def _host(rig: Rig, who: str, release: str, home: str = HOME) -> NatsBus:  # noqa: F811
    """The real bus of `who`, a member of HOME; its own home is `home`."""
    guests = () if home == HOME else (HOME,)
    bus = NatsBus(NatsSettings(servers=(rig.url,), home=home, guests=guests), rig.logins[who], who, [].append,
                  heartbeat_sec=0.2)
    bus.card_source = lambda: PresenceCard(harness="claude-code", release=release)
    await _login_service(rig.admin, bus.name, [home, *guests], {})
    await bus.start()
    rig.buses.append(bus)
    await until(lambda: bus.connected and bus.synced, timeout=10, what=f"{who} synced")
    await bus.member(HOME)
    return bus


async def test_live_a_guest_holds_nothing_back_and_a_claim_does(rig: Rig) -> None:  # noqa: F811
    """Three real buses: with the older guest here the renewal is free, once an older agent claims it is not."""
    alice, bob = await _host(rig, "alice", NEW), await _host(rig, "bob", OLD, home="other")
    await alice.claim(HOME)
    await until(lambda: bob.name in alice.member_names(HOME) and alice.card_of(bob.name).release == OLD
                and alice.name in alice.claim_info(HOME), what="the guest and the claim are read")
    assert NatsPort._held_back_by(alice, HOME) == []
    dave = await _host(rig, "dave", OLD)
    await dave.claim(HOME)
    await until(lambda: dave.name in alice.claim_info(HOME) and alice.card_of(dave.name).release == OLD,
                what="the older agent's claim is read")
    assert NatsPort._held_back_by(alice, HOME) == [(dave.name, "0.130.0")]
