"""#1401 (RT-6.38 step 2, RT-6.35 step 3a): after a lost connection the host rereads presence.

A crown claim, release or handover the presence consumer pushed to a dead socket the server still
counted alive was gone for good: the login service kept the consumer, and the host named a holder
from stale claims. Now a login whose hello says `lost` makes `<agent>_presence` anew, paused for
10 s like the channels' consumers (services/auth/internal/consumers, its Go tests in
services/auth/internal/callout/presence_lost_test.go), and the host's view stays unknown until the
replay has nothing pending. A jump in the presence consumer's delivery numbers counts as a gap and
reconnects as lost.

The safeguards, each pinned here: the first delivery after a lost login and a planned renewal are
no jump; two gap reconnects are PRESENCE_GAP_SEC apart at least; during the pause the holder keeps
the crown, nobody claims, takes or hands over, and the own-echo check does not take the connection
for dead; owners and attestations stay known through the reset.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import pytest
from test_attest_nats import body as attestation
from test_crown_after_sleep import BOT as HOME_BOT
from test_crown_after_sleep import _crowned, _item, home  # noqa: F401 — home: a fixture
from test_crown_listening import LEASE, _holder, _log, _run, _unknown, clock  # noqa: F401 — clock: a fixture
from test_crown_nats import NAME_A, NAME_ME, _two
from test_lost_posts import _drop, _spy_hellos
from test_natsbus import T0, FakeMsg, Rig, _api, _consumer_specs, _presence, _presence_reply, _unit_bus, until

from choirbus import channel, lease, natsbus, server
from choirbus.natsbus import NatsBus, encode_claim, encode_presence

PAUSE_SEC = 1.0  # the stand-in's pause: the login service's is 10 s (consumers.DefaultPauseAfterLoss)
LOGIN_PAUSE_SEC = 10.0  # consumers.DefaultPauseAfterLoss
WINDOW_SEC = 0.2  # PRESENCE_GAP_SEC in the window-end tests


async def _deliver(bus: NatsBus, cseq: int, sseq: int | None = None, pending: int = 0) -> None:
    """A presence delivery numbered `cseq` (another agent's crown claim)."""
    reply = _presence_reply(bus, sseq or cseq, cseq, T0 + cseq)[:-1] + str(pending)
    await bus._on_presence_msg(FakeMsg("presence.crown.home.agent-other", reply, encode_claim()))


# --- the jump ------------------------------------------------------------------------------------

async def test_a_jump_in_the_presence_consumer_reconnects_as_lost() -> None:
    """A delivery number more than one past the last is a delivery this connection lost: the next
    login says lost (the login service then makes the consumer anew) and it comes at once."""
    bus, _ = _unit_bus()
    for n in (1, 2, 3):
        await _deliver(bus, n)
    assert not bus._wake.is_set() and not bus._lost
    await _deliver(bus, 5)
    assert bus._wake.is_set() and bus._lost


async def test_a_consumer_made_anew_is_no_jump_and_keeps_owners_and_attestations() -> None:
    """A delivery number not above the last: the consumer was made anew. The claims go, the view is
    unknown until the replay ends, no reconnect follows; owners and attestations stay, so the
    owner's own agents are no foreign senders for those seconds."""
    bus, _ = _unit_bus()
    await bus._on_presence_msg(FakeMsg("presence.attest.agent-them.v1", _presence_reply(bus, 10, 1, T0),
                                       attestation()))
    await bus._on_presence_msg(FakeMsg("presence.alice.agent-them", _presence_reply(bus, 11, 2, T0),
                                       encode_presence("online")))
    await bus._on_presence_msg(FakeMsg("presence.crown.home.agent-them", _presence_reply(bus, 12, 3, T0),
                                       encode_claim()))
    assert bus.synced and bus.claimed("home", "agent-them")
    await _deliver(bus, 1, sseq=40, pending=5)  # the replay of the consumer made anew begins
    assert not bus._wake.is_set() and not bus._lost
    assert not bus.synced and not bus.claimed("home", "agent-them")
    assert bus.owner_of("agent-them") == "alice" and bus.attestation_of("agent-them") is not None


async def test_the_first_delivery_after_a_lost_login_is_no_jump() -> None:
    """A login that said lost: its first delivery is no jump, whatever its number (a login service
    before #1401 kept the consumer: what went to the dead socket is gone, and another reconnect
    would not bring it). The next one is judged again."""
    bus, _ = _unit_bus()
    for n in (1, 2):
        await _deliver(bus, n)
    bus._lost, bus._stood = True, True
    bus._before_login()
    bus._lost = False  # as _open, once logged in
    await _deliver(bus, 9)
    await _deliver(bus, 10)
    assert not bus._wake.is_set() and not bus._lost
    await _deliver(bus, 12)
    assert bus._wake.is_set()


async def test_a_planned_renewal_is_no_jump() -> None:
    """A planned renewal keeps the consumer (its hello says no lost): the numbers go on by one on
    the new connection, as the old one's drain handed the rest."""
    bus, _ = _unit_bus()
    for n in (1, 2, 3):
        await _deliver(bus, n)
    bus._stood = True
    bus._before_login()  # the renewal's login, not lost
    assert not bus._presence_after_loss
    for n in (4, 5):
        await _deliver(bus, n)
    assert not bus._wake.is_set() and not bus._lost


async def test_two_gap_reconnects_are_at_least_the_interval_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    """No loop: within PRESENCE_GAP_SEC of a gap reconnect a second jump does not reconnect; it
    marks the next login lost (at the latest the renewal). Past the interval it reconnects again."""
    mono = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    bus, _ = _unit_bus()
    await _deliver(bus, 1)
    await _deliver(bus, 3)
    assert bus._wake.is_set()
    bus._wake.clear()
    bus._lost = False  # the reconnect logged in
    mono[0] += natsbus.PRESENCE_GAP_SEC - 1
    await _deliver(bus, 5)
    assert not bus._wake.is_set() and bus._lost
    bus._lost = False
    mono[0] += 2
    await _deliver(bus, 7)
    assert bus._wake.is_set() and bus._lost


async def _held_back_gap(monkeypatch: pytest.MonkeyPatch) -> NatsBus:
    """A connected bus with a second jump within the window (WINDOW_SEC) of a gap reconnect."""
    monkeypatch.setattr(natsbus, "PRESENCE_GAP_SEC", WINDOW_SEC)
    bus, _ = _unit_bus()
    bus._connected = True
    await _deliver(bus, 1)
    await _deliver(bus, 3)
    bus._wake.clear()  # that reconnect logged in
    bus._lost = False
    await _deliver(bus, 5)
    assert not bus._wake.is_set() and bus._lost
    return bus


async def test_a_gap_within_the_window_reconnects_at_its_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1690: not at the next renewal, and once per window only: further jumps add no reconnect, and
    one after the window-end reconnect waits for the end of the next window."""
    bus = await _held_back_gap(monkeypatch)
    timer = bus._presence_gap_timer
    await _deliver(bus, 7)
    assert bus._presence_gap_timer is timer and not bus._wake.is_set()
    await asyncio.wait_for(bus._wake.wait(), WINDOW_SEC * 4)
    assert time.monotonic() - bus._last_presence_gap < WINDOW_SEC  # it opened the next window
    bus._wake.clear()
    bus._lost = False
    await _deliver(bus, 9)
    assert not bus._wake.is_set() and bus._lost
    await asyncio.wait_for(bus._wake.wait(), WINDOW_SEC * 4)


@pytest.mark.parametrize("end", ["stop", "leave", "lost", "login"])
async def test_no_window_end_reconnect_once_the_connection_or_session_ends(
        end: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1690: a planned sign-off (stop, or a leave before it, RT-6.59 step 2), a connection gone
    meanwhile, or one already replaced, gets no login from the window's timer."""
    bus = await _held_back_gap(monkeypatch)
    if end == "stop":
        await bus.stop()
        assert bus._presence_gap_timer is None
        bus._stopping = False  # the timer alone is judged here
    elif end == "leave":
        bus.left_source = lambda: True
    elif end == "lost":
        bus._connected = False
    else:
        bus._cancel_presence_gap_timer()  # as _open does
    bus._wake.clear()
    await asyncio.sleep(WINDOW_SEC * 2)
    assert not bus._wake.is_set()


async def test_a_new_connection_cancels_the_window_end_reconnect(rig: Rig) -> None:
    """#1690: _open covers the gap (its hello said lost), so it drops the timer."""
    bus, _ = await rig.agent("alice")
    bus._last_presence_gap = time.monotonic()
    bus._presence_gap(3, 5)
    assert bus._presence_gap_timer is not None
    bus._wake.set()  # a lost connection: a reconnect
    await until(lambda: bus._presence_gap_timer is None and bus.connected)


async def test_a_late_start_of_the_replay_is_a_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    """A login slower than the pause: the remade consumer's first deliveries went to the dead
    connection again, so the first one seen is not 1 but, here, 4, below the last. A smaller number
    proves a consumer made anew, which starts at 1: a gap, also as the first delivery after a lost
    login, with the same interval between two reconnects."""
    mono = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    bus, _ = _unit_bus()
    for n in range(1, 8):
        await _deliver(bus, n)
    bus._lost, bus._stood = True, True
    bus._before_login()  # the login says lost: its first delivery is otherwise no jump
    bus._lost = False
    await _deliver(bus, 4, sseq=40, pending=3)
    assert bus._wake.is_set() and bus._lost and not bus.synced
    bus._wake.clear()
    bus._lost = False
    mono[0] += 10
    await _deliver(bus, 3, sseq=41, pending=2)  # made anew again within the interval: no second reconnect
    assert not bus._wake.is_set() and bus._lost


async def test_a_replay_that_starts_at_1_is_no_gap() -> None:
    """The control: a consumer made anew whose first delivery is 1 reconnects nobody."""
    bus, _ = _unit_bus()
    for n in range(1, 8):
        await _deliver(bus, n)
    await _deliver(bus, 1, sseq=40, pending=3)
    assert not bus._wake.is_set() and not bus._lost


async def test_the_last_delivery_once_more_is_no_gap() -> None:
    """The same delivery reaching the process twice (a second subscription): the same delivery
    number and stream sequence again is no consumer made anew, so no gap."""
    bus, _ = _unit_bus()
    for n in range(1, 4):
        await _deliver(bus, n)
    assert bus.synced and bus.claimed("home", "agent-other")
    await _deliver(bus, 3)
    assert not bus._wake.is_set() and not bus._lost
    assert bus.synced and bus.claimed("home", "agent-other")  # the holder is still known


async def test_the_same_numbers_at_another_time_are_a_stream_made_anew() -> None:
    """A PRESENCE stream made anew can repeat the delivery number and stream sequence; its server time
    differs, so it is no duplicate: the claims are forgotten and it is a late start (a gap)."""
    bus, _ = _unit_bus()
    for n in range(1, 4):
        await _deliver(bus, n)
    reply = _presence_reply(bus, 3, 3, T0 + 500)
    await bus._on_presence_msg(FakeMsg("presence.crown.home.agent-new", reply, encode_claim()))
    assert not bus.claimed("home", "agent-other") and bus._wake.is_set()


async def test_the_bus_says_once_per_replay_that_its_view_is_known_again() -> None:
    """on_synced: the first delivery with nothing pending after the view was unknown (the start, a
    consumer made anew), once each; the deliveries after it say nothing."""
    bus, _ = _unit_bus()
    told: list[int] = []
    bus.on_synced = lambda: told.append(bus._presence_cseq)
    await _deliver(bus, 1, pending=1)
    await _deliver(bus, 2)
    await _deliver(bus, 3)
    assert told == [2]
    await _deliver(bus, 1, sseq=40, pending=1)  # made anew: unknown until its replay is read
    await _deliver(bus, 2, sseq=41)
    await _deliver(bus, 3, sseq=42)
    assert told == [2, 2]


# --- during the pause -------------------------------------------------------------------------------

async def test_the_own_echo_check_waits_out_the_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """While the remade presence consumer is paused no echo of the own presence comes: the check
    gives a new connection OWN_ECHO_SEC, well past the login service's pause, so it does not take
    the connection for dead."""
    assert natsbus.OWN_ECHO_SEC > 3 * LOGIN_PAUSE_SEC
    mono = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    bus, _ = _unit_bus()
    bus._connected = True
    bus._own_echo = mono[0]  # as _open
    mono[0] += LOGIN_PAUSE_SEC + 5  # the pause and a slow replay
    bus._check_own_echo()
    assert not bus._wake.is_set()
    await _presence(bus, bus.name, 1, T0)  # the replay brings the echo
    assert bus.own_echo_age() == 0


async def test_the_holder_keeps_the_crown_through_the_pause_and_claims_nothing(
        clock: list[float], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 — the fixture
    """The holder's view unknown for the pause and its replay (12 s): the crown is kept, no claim,
    no lapse, no second gain; take and release decide nothing while it is unknown."""
    w = await _holder(monkeypatch)
    switch = _unknown(w, monkeypatch, "unsynced")
    claims = len(w.fake.claimed_homes)
    seen = await _run(w, clock, monkeypatch, 5 * 60, at=lambda t: switch(60 <= t < 72))
    assert all(held for _, held in seen) and lease.crown_held(NAME_ME)
    assert _log() == [("gained", "nats")]
    assert len(w.fake.claimed_homes) == claims
    switch(True)
    assert (await lease.command(w.port, "release")).startswith("not released: the NATS crown cannot be read")
    assert len(w.fake.claimed_homes) == claims and lease.crown_held(NAME_ME)
    assert LEASE > 12


async def test_nobody_takes_the_crown_while_its_view_is_unknown(clock: list[float]) -> None:  # noqa: F811
    """An agent behind the holder whose own view is unknown (its pause after a loss) claims, takes
    and hands over nothing: an unknown view is neither free nor its own."""
    from test_crown_nats import World

    w = World()
    w.attest_all()
    await w.prime()
    await _two(w, me_first=False)  # agent-a holds it
    await w.tick()
    claims = len(w.fake.claimed_homes)
    w.fake.synced = False
    await w.tick()
    assert (await lease.command(w.port, "take")).startswith("pending: the NATS crown cannot be read")
    assert await lease.command(w.port, "release", to=NAME_A) != "released"
    assert len(w.fake.claimed_homes) == claims and not lease.crown_held(NAME_ME)


# --- against a real nats-server ---------------------------------------------------------------------

def _lost_login(call: int, ref: list[NatsBus]) -> bool:
    """Whether login number call is a later one whose hello says lost."""
    return call >= 2 and bool(ref) and ref[0]._lost


def _paused_presence(rig: Rig, ref: list[NatsBus]) -> Any:
    """The login service's step at each login after the first: a hello that says lost makes the
    presence consumer anew, paused for PAUSE_SEC (consumers/manager.go startsOver, pause.go add)."""
    async def at_login(call: int) -> None:
        if not _lost_login(call, ref):
            return
        bus = ref[0]
        ((_s, name, cfg),) = [s for s in _consumer_specs(bus.name, ["home"], {}) if s[0] == "PRESENCE"]
        until_ = time.time() + PAUSE_SEC
        cfg["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(until_)) + f".{int(until_ % 1 * 1e6):06d}Z"
        await rig.admin.request(f"$JS.API.CONSUMER.DELETE.PRESENCE.{name}", b"", timeout=5)
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.PRESENCE.{name}", {"stream_name": "PRESENCE", "config": cfg})
    return at_login


async def test_a_lost_connection_rereads_presence_with_the_view_unknown_meanwhile(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A claim that went to the dead socket comes with the replay of the consumer made anew; until
    its end the view is unknown (not synced), a sender stays known, and no further reconnect
    follows (the replay starting at 1 is no jump)."""
    hellos = _spy_hellos(monkeypatch)
    login = rig.logins["bob"]
    ref: list[NatsBus] = []
    login.hook = _paused_presence(rig, ref)
    alice_name = rig.names["alice"]
    bob, _ = await rig.agent("bob")
    ref.append(bob)
    now = int(time.time())
    await rig.admin.publish(f"presence.attest.{alice_name}.v1",
                            attestation(agent=alice_name, iat=now, exp=now + 900))
    await rig.admin.publish(f"presence.alice.{alice_name}", encode_presence("online"))
    await rig.admin.flush()
    await until(lambda: bob.synced and bob.attestation_of(alice_name) is not None
                and bob.owner_of(alice_name) == "alice", what="alice known")
    await _drop(bob)
    await until(lambda: login.calls == 2, timeout=15, what="the reconnect's login")
    await rig.admin.publish(f"presence.crown.home.{alice_name}", encode_claim())  # while bob is away
    await rig.admin.flush()
    await until(lambda: bob._connected, timeout=15, what="the reconnect")
    assert not bob.synced  # paused: the view is unknown, no holder named from the old claims
    assert bob.owner_of(alice_name) == "alice" and bob.attestation_of(alice_name) is not None
    await until(lambda: bob.synced and bob.claimed("home", alice_name), timeout=10, what="the replay")
    await asyncio.sleep(PAUSE_SEC + 1.5)  # past the wait before an unplanned reconnect
    assert login.calls == 2 and [h.get("lost", False) for h in hellos] == [False, True]


async def test_renewals_with_presence_traffic_make_no_gap(rig: Rig, monkeypatch: pytest.MonkeyPatch,
                                                          caplog: pytest.LogCaptureFixture) -> None:
    """The planned renewal with its two connections, one drained before the other: with presences
    coming all the time (heartbeats every 0.2 s) no delivery number jumps, so no hello says lost."""
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    hellos = _spy_hellos(monkeypatch)
    login = rig.logins["bob"]
    await rig.agent("alice")
    bob, _ = await rig.agent("bob", bus_kw={"renew_sec": 1.0})
    await until(lambda: login.calls >= 4 and bob._connected, timeout=30, what="three renewals")
    assert not any(h.get("lost", False) for h in hellos)
    assert "gap on presence" not in caplog.text


# --- a person's post while the view was unknown -----------------------------------------------------

async def test_a_post_held_while_the_view_was_unknown_is_pushed_once_it_is_known(
        home: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811 — the fixture
    """RT-6.6 step 5, RT-6.12 step 3: after a drop the post consumers' and the presence consumer's
    pauses end almost together, so a person's plain post can come before the replay is through. The
    holder is in a turn: its crown counts as not held while the view is unknown, and the post is held
    for the digest. Once the view is known again (lease.view_returned, which the bus's on_synced
    starts) it is pushed marked for_crown, once; a second return pushes nothing again."""
    state = [lease.NatsState("unknown")]
    monkeypatch.setattr(lease, "_nats_home", "agents")
    monkeypatch.setattr(lease, "nats_state", lambda: state[0])
    pusher = server._pusher
    _crowned()
    item = _item("deploy now?")
    assert not lease.crown_held(HOME_BOT) and not await server._push_addressed(item)
    pusher.held.append(item)
    await lease.view_returned()  # still unknown: nothing is judged
    assert pusher.connection.sent == [] and pusher.held == [item]
    state[0] = lease.NatsState("ok", lease.CrownView(me=HOME_BOT, holder=HOME_BOT))
    await lease.view_returned()
    assert pusher.connection.sent == [channel.notification(item)] and pusher.held == []
    assert pusher.connection.sent[0]["meta"]["for_crown"] == "true"
    await lease.view_returned()
    assert len(pusher.connection.sent) == 1
