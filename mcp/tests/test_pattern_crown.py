"""No crown in `ad-hoc` (RT-6.62 steps 5a, 6 and 11, ADR-026, #807): lease._adhoc_tick, pattern.no_crown/waits,
askroute's fallback.

On the crown's fake bus of test_crown_nats.py (World) with the pattern records of test_pattern.py: the switch at a
holder (its stall digest once as a `HANDOVER` to nobody, the mirror off, the withdrawal), the way back to
`coordinator`, a handover pending at the switch, a record that arrives after the start, an older host's crown passed
over, each fallback that keeps today's crown, and ask mode `coordinator` shown as `direct`.
"""
from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import BOT
from test_crown_nats import CROWN, HOME, NAME_A, NAME_B, NAME_ME, PREFIX, World, _take, _three, _two, claimant
from test_pattern import OWN_ATT, rec
from test_pinning import DAY, NOW, OWN, _pin, _state
from unsigned_world import ALICE, BOB, signed

import asyncio

from choirbus import askroute, crownmove, follow, lease, pattern, stall, trust

T0 = NOW + 120  # the pattern module's clock: the records are made at NOW


class _Clock:
    """`time` as pattern.py reads it: the wall clock set to the records' times, the rest as it is."""

    def __init__(self) -> None:
        self.now = float(T0)

    def time(self) -> float:
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


@pytest.fixture(autouse=True)
def alices_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Clock]:
    """Alice's host: her pin, her session's own attestation, the carrier read to its end (test_pattern.py's)."""
    clock = _Clock()
    monkeypatch.setattr(pattern, "time", clock)
    follow.reset()
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(ALICE, OWN)))
    pattern.bind(lambda: OWN_ATT)
    follow.delivered(0, first=True)
    yield clock
    follow.reset()


@pytest.fixture
async def w() -> World:
    """test_crown_nats.py's world, with a bus that takes a withdrawal as natsbus does: the own claim, its flags
    and a handover it gave or took are dropped (NatsBus.withdraw, _drop_handover)."""
    world = World()
    world.attest_all()
    await world.prime()
    fake: Any = world.fake
    fake.withdrawn = []

    async def withdraw(channel: str) -> None:
        fake.withdrawn.append(channel)
        fake.claims.get(channel, {}).pop(fake.name, None)
        fake.flags.get(channel, {}).pop(fake.name, None)
        got = fake.handovers.get(channel)
        if got is not None and fake.name in got[:2]:
            del fake.handovers[channel]

    fake.withdraw = withdraw
    return world


def ad_hoc(at: int = 0) -> None:
    assert pattern.offer(signed(rec("ad-hoc", at)), T0 + at, sender=ALICE)
    pattern.carrier_moved()  # as NatsBus._on_trust_msg after the offer
    assert pattern.no_crown(T0 + at)


def coordinator(at: int) -> None:
    assert pattern.offer(signed(rec("coordinator", at)), T0 + at, sender=ALICE)
    pattern.carrier_moved()


def handovers(w: World) -> list[str]:
    """The texts this agent's server posted as its HANDOVER to nobody."""
    return [str(s[2]) for s in w.fake.sent if s[0] == "post" and stall.NO_CROWN_HANDOVER in str(s[2])]


def wears_crown(w: World) -> bool:
    status = w.last_status()
    return lease.crown_held(NAME_ME) or (status is not None and status.get("emoji") == CROWN)


def _member(w: World) -> None:
    """This agent: a fresh member of the home with its bot, no claim yet."""
    w.fake.members.add((HOME, NAME_ME))
    w.fake.presence[NAME_ME] = "online"
    w.fake.bots[NAME_ME] = BOT


async def test_the_holder_hands_the_crown_to_nobody_once_and_withdraws(w: World,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 6 (#807): at its next tick in `ad-hoc` the holder posts its stall digest once as a `HANDOVER`
    to nobody, its 👑 ends, its claim is withdrawn; later ticks post, claim and withdraw nothing more, past the
    renewal age too."""
    item = {"what": "task", "id": "p1", "title": "fix it", "next": "agent-a", "last": "agent-me 10:00", "at": 1}

    async def look(client: Any, uid: str, now: float, *a: Any, **kw: Any) -> Any:
        return SimpleNamespace(found=[item])

    monkeypatch.setattr(stall, "_look", look)
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    ad_hoc()
    claims = len(w.fake.claimed_homes)
    await w.tick()
    assert len(handovers(w)) == 1 and "1 open:\n- task p1 \"fix it\" · next: agent-a" in handovers(w)[0]
    assert w.fake.withdrawn == [HOME]  # type: ignore[attr-defined]
    assert not wears_crown(w) and lease.crown_until(NAME_ME) == 0
    assert w.view().holder == NAME_A  # type: ignore[union-attr] — another host's view would show agent-a
    for _ in range(3):
        w.fake.server_now += lease.CLAIM_RENEW_SEC + 1
        await w.tick()
    assert len(w.fake.claimed_homes) == claims and w.fake.withdrawn == [HOME]  # type: ignore[attr-defined]
    assert len(handovers(w)) == 1 and not wears_crown(w)
    assert await lease.command(w.port, "take") == lease.NO_CROWN_TAKE  # type: ignore[arg-type]
    assert len(w.fake.claimed_homes) == claims


async def test_a_withdrawal_that_raises_is_tried_again_with_the_mirror_off(w: World) -> None:
    """RT-6.62 step 6 (#807), as #1836 for a claim: the mirror ends before the withdrawal; one that raises leaves
    it off, posts no second `HANDOVER`, and the next tick withdraws."""
    await _two(w, me_first=True)
    await w.tick()
    ad_hoc()
    fake: Any = w.fake
    kept = fake.withdraw

    async def fails(channel: str) -> None:
        assert lease.crown_until(NAME_ME) == 0  # the mirror is off before it (#1806)
        raise TimeoutError

    fake.withdraw = fails
    await w.tick()
    assert fake.withdrawn == [] and not wears_crown(w)
    fake.withdraw = kept
    await w.tick()
    assert fake.withdrawn == [HOME] and not wears_crown(w)
    assert len(handovers(w)) == 1 and "the open items could not be read" in handovers(w)[0]  # the fake reads none


async def test_the_crown_log_notes_the_loss_once_while_withdrawals_fail(w: World,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 6 (#807): a withdrawal that keeps failing writes the crown log's "lost" once per hold, not
    at every tick."""
    await _two(w, me_first=True)
    await w.tick()
    ad_hoc()
    notes: list[tuple[str, str]] = []
    monkeypatch.setattr(lease.crownlog, "note", lambda what, why, **kw: notes.append((what, why)))
    fake: Any = w.fake

    async def fails(channel: str) -> None:
        raise TimeoutError

    fake.withdraw = fails
    for _ in range(3):
        await w.tick()
    assert notes.count(("lost", "release")) == 1


async def test_back_to_coordinator_the_host_claims_at_its_next_tick_and_can_hold(w: World) -> None:
    """RT-6.62 step 11 (#807): a newer `coordinator` record ends `ad-hoc`; the next tick claims, and the claim
    order picks the holder."""
    await _two(w, me_first=True)
    await w.tick()
    ad_hoc()
    await w.tick()
    claims = len(w.fake.claimed_homes)
    coordinator(60)
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1
    w.fake.presence[NAME_A] = "offline"
    lease._save_coord(NAME_ME, 0, 0, 0)  # the withdrawal's yield (NATS_YIELD_SEC) is over
    await w.tick()
    assert w.view().holder == NAME_ME and lease.crown_held(NAME_ME)  # type: ignore[union-attr]


async def test_at_until_the_host_claims_again(w: World, alices_host: _Clock) -> None:
    """RT-6.62 step 11 (#807): at the record's `until` the host is `coordinator` again and claims."""
    claimant(w.fake, NAME_ME, 5, bot_id=BOT)
    ad_hoc()
    await w.tick()
    assert w.fake.withdrawn == [HOME] and w.fake.claimed_homes == []  # type: ignore[attr-defined]
    alices_host.now = float(NOW + 30 * DAY)
    await w.tick()
    assert w.fake.claimed_homes == [HOME]


async def test_a_handover_pending_at_the_switch_is_not_broken(w: World) -> None:
    """RT-6.62 step 6 (#807): an agent that handed its crown to a named taker whose take is pending does not
    withdraw while that handover counts (the withdrawal would drop it): the taker keeps the crown. Once the
    handover no longer counts, the claim is withdrawn."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert await lease.note_handover(w.port, [PREFIX + NAME_B], "") == NAME_B  # type: ignore[arg-type]
    _take(w, NAME_B, 20)
    assert (await lease.command(w.port, "release")).startswith("released, handed to")  # type: ignore[arg-type]
    ad_hoc()
    await w.tick()
    assert w.fake.withdrawn == [] and handovers(w) == []  # type: ignore[attr-defined]
    assert w.fake.handovers[HOME][:2] == (NAME_ME, NAME_B) and w.view().holder == NAME_B  # type: ignore[union-attr]
    assert not wears_crown(w)
    del w.fake.handovers[HOME]  # the taker took and claimed plainly: the handover is spent
    await w.tick()
    assert w.fake.withdrawn == [HOME]  # type: ignore[attr-defined]


async def test_a_handover_posted_but_not_released_at_the_switch(w: World) -> None:
    """RT-6.62 step 6 (#807): the holder posted a `HANDOVER` naming an agent but has not released when `ad-hoc`
    starts: it posts its `HANDOVER` to nobody as well and withdraws; the named agent's `take` (on its own host in
    `ad-hoc`, the same command) answers "no crown", and at the end no claim of this agent stands."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert lease.crown_held(NAME_ME)
    assert await lease.note_handover(w.port, [PREFIX + NAME_B], "") == NAME_B  # type: ignore[arg-type]
    ad_hoc()
    await w.tick()
    assert len(handovers(w)) == 1 and not wears_crown(w)
    assert w.fake.withdrawn == [HOME] and NAME_ME not in w.fake.claims[HOME]  # type: ignore[attr-defined]
    assert HOME not in w.fake.handovers
    assert await lease.command(w.port, "take") == lease.NO_CROWN_TAKE  # type: ignore[arg-type]
    await w.tick()
    assert NAME_ME not in w.fake.claims[HOME] and len(handovers(w)) == 1


async def test_no_claim_before_the_wait_and_a_claim_made_meanwhile_is_withdrawn(w: World) -> None:
    """RT-6.62 step 5a (#807): before the trust carrier has caught up (or 30 s passed) the tick claims nothing;
    after the wait `coordinator` holds and it claims; a record that arrives later counts at the next tick and the
    claim made meanwhile is withdrawn."""
    _member(w)
    follow.reset()
    pattern.opened()
    await w.tick()
    assert w.fake.claimed_homes == []
    pattern.opened(time.monotonic() - pattern.WAIT_SEC)  # the wait ran out, an empty carrier
    pattern._ready = False
    await w.tick()
    assert w.fake.claimed_homes == [HOME] and w.fake.withdrawn == []  # type: ignore[attr-defined]
    follow.delivered(0, first=True)
    ad_hoc()
    await w.tick()
    assert w.fake.withdrawn == [HOME] and NAME_ME not in w.fake.claims[HOME]  # type: ignore[attr-defined]
    assert w.fake.claimed_homes == [HOME]


async def test_an_older_hosts_crown_is_passed_over(w: World) -> None:
    """RT-6.62 step 6's error row (#807): an older host of the owner claims and holds; the `ad-hoc` host neither
    claims nor wears the 👑, takes nothing, and has nothing of that holder to follow (a peer, follow._holder)."""
    _member(w)
    claimant(w.fake, NAME_A, 3, owner="alice")
    ad_hoc()
    await w.tick()
    await w.tick()
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.holder_is == lease.HOLDER_PEER
    assert w.fake.claimed_homes == [] and not wears_crown(w) and not lease.wakes_as_crown(NAME_ME)
    assert await lease.command(w.port, "take") == lease.NO_CROWN_TAKE  # type: ignore[arg-type]
    assert w.fake.claimed_homes == []
    assert follow._holder()[2] == "the crown's holder is no other person's agent: nothing to follow"


@pytest.mark.parametrize("case", ["no-pins", "no-home-owner", "another-owner"])
async def test_no_wait_where_no_record_could_count(w: World, case: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 5a (#807): a host without a pinned key, or whose own login record names no home owner or
    another one, does not wait for the trust carrier: its first tick claims at once."""
    if case == "no-pins":
        monkeypatch.setattr(trust, "load", trust.State)
    else:
        pattern.bind(lambda: replace(OWN_ATT, home_owner="" if case == "no-home-owner" else BOB))
    _member(w)
    follow.reset()
    pattern.opened()
    assert not pattern.waits()
    await w.tick()
    assert w.fake.claimed_homes == [HOME]


def _no_home_owner() -> None:
    pattern.bind(lambda: replace(OWN_ATT, home_owner=""))


def _another_owner() -> None:
    pattern.bind(lambda: replace(OWN_ATT, home_owner=BOB))


def _pins_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "load", lambda: replace(_state(_pin(ALICE, OWN)), problem="unreadable"))


def _not_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(ALICE, OWN, until=T0 - 1)))


def _carrier_not_read() -> None:
    follow.reset()
    follow.delivered(3, first=True)


@pytest.mark.parametrize("case", ["no-record", "ran-out", "signer-not-the-owner", "no-home-owner",
                                  "pins-unreadable", "no-longer-verifies", "carrier-not-read-to-its-end"])
async def test_each_fallback_keeps_today_s_crown(w: World, case: str, alices_host: _Clock,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 steps 5 and 6, the error table (#807): whenever `ad-hoc` does not count, the host is `coordinator`:
    it claims, holds, wears the 👑 and withdraws nothing; ask mode stays as set."""
    monkeypatch.setenv(askroute.ENV, "coordinator")
    monkeypatch.setattr(askroute, "signed", lambda: False)
    _member(w)
    if case != "no-record":
        assert pattern.offer(signed(rec()), T0, sender=ALICE)
    setup = {"ran-out": lambda: setattr(alices_host, "now", float(NOW + 30 * DAY)),
             "signer-not-the-owner": _another_owner, "no-home-owner": _no_home_owner,
             "pins-unreadable": lambda: _pins_unreadable(monkeypatch),
             "no-longer-verifies": lambda: _not_verified(monkeypatch),
             "carrier-not-read-to-its-end": _carrier_not_read}.get(case)
    if setup is not None:
        setup()
    assert not pattern.no_crown()
    await w.tick()
    await w.tick()
    assert w.fake.claimed_homes == [HOME] and w.fake.withdrawn == []  # type: ignore[attr-defined]
    assert w.view().holder == NAME_ME and lease.crown_held(NAME_ME)  # type: ignore[union-attr]
    assert (await askroute.info(_ask_client(), NAME_ME))["mode"] == askroute.COORDINATOR


def _ask_client() -> Any:
    async def work_channel_id() -> str:
        return "home-id"

    return SimpleNamespace(work_channel_id=work_channel_id)


async def test_ask_mode_coordinator_falls_back_to_direct_and_bus_info_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 6 (#807): while `ad-hoc` counts, ask mode `coordinator` is `direct` (no 👑 to ask), and
    bus_info's `ask_mode` and `pattern` say so; `direct` stays `direct`."""
    monkeypatch.setenv(askroute.ENV, "coordinator")
    monkeypatch.setattr(askroute, "signed", lambda: False)
    client = _ask_client()
    assert await askroute.mode(client, NAME_ME) == (askroute.COORDINATOR, askroute.ENV_SOURCE)
    ad_hoc()
    assert await askroute.mode(client, NAME_ME) == (askroute.DIRECT, askroute.ENV_SOURCE)
    got = await askroute.info(client, NAME_ME)
    assert got["mode"] == askroute.DIRECT and got["set"] == askroute.COORDINATOR
    assert got["pattern"] == askroute.NO_CROWN_FALLBACK
    assert (await pattern.info())["effect"] == "no crown"
    monkeypatch.setenv(askroute.ENV, "direct")
    assert "set" not in await askroute.info(client, NAME_ME)


# --- the switch with several agents of the owner (the second reader's probes, #807) -----------------------------


def moves(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    """The crown-move events told to this agent's model (crownmove.sink)."""
    got: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(crownmove, "sink", lambda text, fields: got.append((text, fields)))
    return got


def posts(w: World) -> list[str]:
    return [str(s[2]) for s in w.fake.sent if s[0] == "post"]


@pytest.mark.parametrize("place", [0, 1, 2])
@pytest.mark.parametrize("via", ["tick", "beat"])
async def test_the_owners_agents_switch_one_after_another(w: World, monkeypatch: pytest.MonkeyPatch,
                                                          place: int, via: str) -> None:
    """RT-6.62 step 6 (#807): three agents of the owner switch to `ad-hoc` one after another, the holder first.
    This agent, at `place` in the claim order, sees the ones before it withdraw (their claims gone) and becomes
    the view's holder by no hold of its own: it tells no crown move, posts no 👑 line and no HANDOVER; only the
    holder that wore the 👑 posts one. At the end no claim stands."""
    order = [NAME_A, NAME_B]
    order.insert(place, NAME_ME)
    await _three(w, {name: 5 + i for i, name in enumerate(order)})
    await w.tick()
    told = moves(monkeypatch)
    ad_hoc()
    for name in order:
        if name == NAME_ME:
            if via == "beat":
                await lease.nats_beat(w.port)  # type: ignore[arg-type]
            await w.tick()
            await w.tick()
        else:
            w.fake.claims[HOME].pop(name, None)  # that host withdrew at its tick; this one has not ticked since
    assert [f for _t, f in told if f.get("to")] == [] and not any(CROWN in p and "moved" in p for p in posts(w))
    assert len([t for t, _f in told if t.startswith("Your crown ended")]) == (1 if place == 0 else 0)
    assert len(handovers(w)) == (1 if place == 0 else 0) and not wears_crown(w)
    assert w.fake.claims[HOME] == {} and w.fake.withdrawn == [HOME]  # type: ignore[attr-defined]


async def test_the_handover_to_nobody_mentions_nobody(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 6 (#807): a title with `@agent` or `@channel` is quoted in the HANDOVER to nobody as plain
    words: it wakes and notifies nobody. The post is a HANDOVER by its props."""
    item = {"what": "post", "id": "p1", "title": f"@{PREFIX}{NAME_A} @channel do it", "next": NAME_A,
            "last": "x 10:00", "at": 1}

    async def look(*a: Any, **kw: Any) -> Any:
        return SimpleNamespace(found=[item])

    monkeypatch.setattr(stall, "_look", look)
    await _two(w, me_first=True)
    await w.tick()
    ad_hoc()
    await w.tick()
    sent = [x for x in w.fake.sent if x[0] == "post" and stall.NO_CROWN_HANDOVER in str(x[2])]
    assert len(sent) == 1 and "@" not in str(sent[0][2]) and f"{PREFIX}{NAME_A} channel do it" in str(sent[0][2])
    assert sent[0][4]["x_a2a_kind"] == "handover"  # the bus word on the wire (a2a.props)


async def test_the_first_claim_comes_right_after_the_wait(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 5a (#807): with an empty carrier and a long heartbeat the first claim comes when the bounded
    wait ends, not a heartbeat later."""
    monkeypatch.setenv("CB_HEARTBEAT_SEC", "60")
    monkeypatch.setattr(pattern, "WAIT_SEC", 1.0)
    _member(w)
    follow.reset()
    pattern.opened()

    async def client() -> Any:
        return w.port

    t0 = time.monotonic()
    task = asyncio.create_task(lease.heartbeat(client))
    try:
        while time.monotonic() - t0 < 8 and not w.fake.claimed_homes:
            await asyncio.sleep(0.05)
    finally:
        task.cancel()
    assert w.fake.claimed_homes == [HOME] and time.monotonic() - t0 < 4


async def test_a_reconnect_during_the_wait_arms_nothing_and_resets_nothing(w: World) -> None:
    """RT-6.62 steps 5a and 6 (#807): a withdrawal fails, then a reconnect whose trust replay has not come
    through (`pattern.waits`): its tick arms no 👑 and resets nothing, so no second HANDOVER follows."""
    await _two(w, me_first=True)
    await w.tick()
    ad_hoc()
    fake: Any = w.fake
    kept = fake.withdraw

    async def fails(channel: str) -> None:
        raise TimeoutError

    fake.withdraw = fails
    await w.tick()
    follow.reset()
    follow.delivered(3, first=True)  # reconnected: the replay is not through
    pattern.opened()
    pattern._ready = False
    lease._save_coord(NAME_ME, 0, 0, 0)  # the withdrawal's yield (NATS_YIELD_SEC) is over
    await w.tick()
    assert not wears_crown(w)
    follow.delivered(0)
    fake.withdraw = kept
    await w.tick()
    assert not wears_crown(w) and len(handovers(w)) == 1 and fake.withdrawn == [HOME]


async def test_a_withdrawal_that_raised_but_landed_tells_no_move(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 6 (#807): the withdrawal arrives but the publish raises; the next ticks tell the model no
    "crown moved from you" and post one HANDOVER only."""
    await _two(w, me_first=True)
    await w.tick()
    told = moves(monkeypatch)
    ad_hoc()
    fake: Any = w.fake
    kept = fake.withdraw

    async def lands_then_raises(channel: str) -> None:
        await kept(channel)
        raise TimeoutError

    fake.withdraw = lands_then_raises
    await w.tick()
    fake.withdraw = kept
    await w.tick()
    await w.tick()
    assert [f for _t, f in told if f.get("to")] == [] and len(handovers(w)) == 1 and not wears_crown(w)
    assert NAME_ME not in fake.claims[HOME]


@pytest.mark.parametrize("through_adhoc", [True, False])
async def test_after_the_way_back_a_real_loss_is_told(w: World, monkeypatch: pytest.MonkeyPatch,
                                                      through_adhoc: bool) -> None:
    """RT-6.62 step 11 (#807): after `ad-hoc` and back to `coordinator` this agent holds again; a later loss
    to another agent (no release of its own) is told as a move from it, as without the switch."""
    await _two(w, me_first=True)
    w.fake.claims[HOME].pop(NAME_A)
    await w.tick()
    assert wears_crown(w)
    told = moves(monkeypatch)
    if through_adhoc:
        ad_hoc()
        await w.tick()
        coordinator(60)
        await w.tick()
        lease._save_coord(NAME_ME, 0, 0, 0)
        await w.tick()
        await w.tick()
    assert wears_crown(w)
    w.fake.claims[HOME][NAME_A] = (1, w.fake.server_now)  # the crown moves to agent-a, by no release
    await w.tick()
    assert [f.get("to_me") for _t, f in told if f.get("to")] == [False]


async def test_a_release_whose_take_has_not_come_keeps_the_crown_for_its_taker(w: World) -> None:
    """RT-6.62 step 6 (#807): a release named a taker whose take has not come (`awaited`, no recorded handover
    that counts): the giver does not withdraw until it came, so the taker holds, not a third agent."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert await lease.note_handover(w.port, [PREFIX + NAME_B], "") == NAME_B  # type: ignore[arg-type]
    w.fake.server_now += 60
    await lease.command(w.port, "release")  # type: ignore[arg-type]
    view = w.view()
    assert view is not None and view.awaited == NAME_B
    ad_hoc()
    await w.tick()
    assert w.fake.withdrawn == []  # type: ignore[attr-defined]
    _take(w, NAME_B, 20)
    view = w.view()
    assert view is not None and view.holder == NAME_B


async def test_back_with_another_holder_no_move_from_this_agent_is_told(w: World,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 steps 6 and 11 (#807): this agent held, withdrew in `ad-hoc`, and on the way back another agent
    holds first: that is no move from this agent (it left by the withdrawal), so none is told."""
    await _two(w, me_first=True)
    await w.tick()
    assert wears_crown(w)
    told = moves(monkeypatch)
    ad_hoc()
    await w.tick()
    w.fake.claims[HOME][NAME_A] = (1, w.fake.server_now)  # agent-a claims first on the way back
    coordinator(60)
    await w.tick()
    await w.tick()
    view = w.view()
    assert view is not None and view.holder == NAME_A and [f for _t, f in told if f.get("to")] == []


async def test_a_second_switch_posts_a_second_handover(w: World) -> None:
    """RT-6.62 steps 6 and 11 (#807): `ad-hoc`, back to `coordinator` where this agent holds again, then `ad-hoc`
    once more: each hold ends with its own HANDOVER to nobody."""
    await _two(w, me_first=True)
    w.fake.claims[HOME].pop(NAME_A)
    await w.tick()
    ad_hoc()
    await w.tick()
    coordinator(60)
    await w.tick()
    lease._save_coord(NAME_ME, 0, 0, 0)
    await w.tick()
    assert wears_crown(w)
    ad_hoc(120)
    await w.tick()
    assert len(handovers(w)) == 2 and not wears_crown(w)


async def test_the_crown_beat_waits_for_the_tick_s_lock(w: World) -> None:
    """RT-6.62 step 6 (#807): the crown beat runs under the lock the tick holds, so it never reads a view the
    withdrawal is changing."""
    await _two(w, me_first=True)
    await w.tick()
    ad_hoc()
    async with lease._lock():
        beat = asyncio.create_task(lease.nats_beat(w.port))  # type: ignore[arg-type]
        await asyncio.sleep(0.1)
        assert not beat.done()
    await asyncio.wait_for(beat, 5)


async def test_the_holder_is_told_its_crown_ended_and_who_names_ad_hoc(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 6 (#807): the holder's model is told once that its crown ended for `ad-hoc`; `who` names
    nobody, an older host's crown neither, and says why."""
    await _two(w, me_first=True)
    await w.tick()
    told = moves(monkeypatch)
    ad_hoc()
    await w.tick()
    await w.tick()
    assert [t for t, _f in told if t.startswith("Your crown ended")] == [told[0][0]] and "ad-hoc" in told[0][0]
    assert await lease.command(w.port, "who") == ""  # type: ignore[arg-type]
    assert lease.no_coordinator(HOME) == lease.NO_CROWN_WHO


async def test_a_record_delivered_before_the_carrier_s_end_tells_the_change_after_it(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 steps 5a and 6, after a start or a reconnect: the `ad-hoc` record comes in the replay's last message,
    offered before that message marks the carrier read (follow.delivered). The change is told once after it: the
    next tick at once, the presence sent, the held posts looked at again (lease.pattern_changed)."""
    from choirbus import natsbus

    sent: list[int] = []
    monkeypatch.setattr(w.port, "presence_soon", lambda: sent.append(1))
    turned: list[bool] = []
    monkeypatch.setattr(lease, "_on_pattern", [turned.append])
    follow.reset()  # reconnected: the carrier not read yet
    lease.pattern_changed()
    await w.tick()
    sent.clear()
    reply = "$JS.ACK.TRUST.me_trust.1.1.1." + str(int(T0) * 10**9) + ".0"
    subject = "trust." + HOME + "." + ALICE.replace(".", "~")
    await natsbus.NatsBus._on_trust_msg(  # type: ignore[arg-type]
        SimpleNamespace(name="me", _later_login=False),
        SimpleNamespace(reply=reply, data=signed(rec("ad-hoc", 0)), subject=subject))
    assert pattern.no_crown(T0)
    assert sent == [1] and turned == [True] and lease._arm_why(NAME_ME) == "pattern"


async def test_after_a_reconnect_the_new_wait_does_not_hide_a_crown_that_passed_here(w: World) -> None:
    """RT-6.38 in an ordinary home, RT-6.62 step 5a: a reconnect opens a new wait for the carrier ('pattern' until
    a tick acts on it); the crown passing to this agent meanwhile is a new reason ('arm'), so the heartbeat's wait
    ends at once and not at the next beat."""
    await _two(w, me_first=False)
    await w.tick()
    pattern.opened()  # the reconnect: the carrier read before stays read, the wait is over at once
    due = lease._arm_why(NAME_ME)
    assert due == "pattern"
    w.fake.presence[NAME_A] = "offline"
    assert lease._arm_why(NAME_ME) == "arm" and lease._new_reason("arm", due)


async def test_the_heartbeat_ticks_when_the_carrier_wait_ends(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 5a: the tick came while the wait for the trust carrier ran, so it claimed nothing; when the
    wait ends by its time ('wait') the heartbeat's wait ends too and the next tick claims, not a beat later."""
    await _two(w, me_first=True)
    follow.reset()  # the carrier not read
    monkeypatch.setattr(pattern, "WAIT_SEC", 0.3)
    pattern.opened()
    await w.tick()
    due = lease._arm_why(NAME_ME)  # the crown is this agent's, the tick held its claim back
    assert pattern.waits() and due == "arm"
    lease._note_beat(NAME_ME, due)
    started = time.monotonic()
    await asyncio.wait_for(lease._pause(10.0), 3)
    assert time.monotonic() - started < 2 and lease._arm_why(NAME_ME) == "wait"


async def test_a_carrier_wait_that_ends_while_the_view_cannot_be_read_ticks_once_the_view_comes(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 5a's error row: the wait for the trust carrier ends while the crown's view cannot be read (the
    bus not synced). A tick then ends before it acts, so no reason counts meanwhile; when the view comes, 'wait' is
    a new reason and the heartbeat's wait ends at once, not a beat later."""
    await _two(w, me_first=True)
    follow.reset()  # the carrier not read
    monkeypatch.setattr(pattern, "WAIT_SEC", 0.3)
    pattern.opened()
    await w.tick()
    assert pattern.waits()
    w.fake.synced = False
    await asyncio.sleep(0.4)
    assert not pattern.waits()
    due = lease._arm_why(NAME_ME)
    assert due == ""
    w.fake.synced = True
    assert lease._arm_why(NAME_ME) == "wait" and lease._new_reason("wait", due)
