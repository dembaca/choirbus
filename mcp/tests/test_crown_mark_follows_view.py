"""#1806, RT-6.38 step 3: the 👑 on a post follows the session's own NATS view at once.

A crown that passes to this agent is armed when the view says so (the NATS side's word,
lease.crown_input, wakes the heartbeat), not at the next crown beat; a holder that moves behind
ends its mirror before the claim the others read, so two sessions never both mark; an unknown view
marks nothing. The other agent is a claimant of the fake bus; its server runs the same code as this
one, whose order of writes the claims here record."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from test_crown_nats import NAME_A, NAME_ME, World, _released_to_me, _two  # noqa: F401
from choirbus import lease

MARK_SEC = 3.0  # what "at once" may take here: the event, a tick, the yield's end (1 s)


@pytest.fixture
async def w() -> World:
    world = World()
    world.attest_all()
    await world.prime()
    await _two(world, me_first=True)
    return world


def _writes(w: World, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether this agent wore the 👑 at the moment of each claim it wrote, the write the other
    sessions' views follow."""
    seen: list[bool] = []
    real = w.fake.claim

    async def claim(channel: str, take: bool = False, to: str = "", since: float = 0.0) -> None:
        seen.append(lease.crown_shown(NAME_ME))
        await real(channel, take, to, since)

    monkeypatch.setattr(w.fake, "claim", claim)
    return seen


async def _marked_within(w: World, sec: float) -> float:
    """Seconds until this agent marks its posts; it never marks while its view names another."""
    start = time.monotonic()
    while time.monotonic() - start < sec:
        shown = lease.crown_shown(NAME_ME)
        view = w.view()
        assert not shown or (view is not None and view.held)
        if shown:
            return time.monotonic() - start
        await asyncio.sleep(0.02)
    raise AssertionError("no 👑 although the view says this agent holds the crown")


async def _beating(w: World) -> asyncio.Task[None]:
    async def get_client() -> Any:
        return w.port

    task = asyncio.get_running_loop().create_task(lease.heartbeat(get_client))
    await asyncio.sleep(0.3)  # its first tick, then the wait of a crown beat (60 s)
    return task


async def test_a_handover_there_and_back_marks_at_once_and_never_twice(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 3 (#1806), the lab's round: this agent hands the crown to agent-a, agent-a
    hands it back (this agent's take is pending, agent-a's release names it), this agent hands it on
    again. Each release ends the mirror before its claim is written, so no view can name the next
    holder while the old one marks; the crown that comes back is armed as soon as the view says so
    and the yield ran out, not at the next beat."""
    monkeypatch.setenv("CB_CROWN_BEAT_SEC", "60")
    writes = _writes(w, monkeypatch)
    await w.tick()
    assert lease.crown_shown(NAME_ME)
    assert await lease.command(w.port, "release") == "released"  # type: ignore[arg-type]
    assert writes == [False]  # A → B: unmarked before agent-a's view could name agent-a
    assert w.view().holder == NAME_A and not lease.crown_shown(NAME_ME)  # type: ignore[union-attr]
    assert (await lease.command(w.port, "take")).startswith("pending")  # type: ignore[arg-type]
    assert writes == [False, False]
    lease._save_coord(NAME_ME, 0, 1, int(time.time()) + 1)  # its yield ends within a second
    task = await _beating(w)
    try:
        assert not lease.crown_shown(NAME_ME)
        _released_to_me(w, NAME_A, 50)  # B → A: agent-a's release names this agent
        lease.crown_input()  # the claim came in over NATS
        assert await _marked_within(w, MARK_SEC) < MARK_SEC  # armed at the yield's end, not at the beat
        assert w.view().held  # type: ignore[union-attr]
        assert await lease.command(w.port, "release") == "released"  # type: ignore[arg-type]
        assert writes[-1] is False and not lease.crown_shown(NAME_ME)  # A → B again
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_a_crown_that_comes_and_goes_within_a_tick_leaves_no_mark(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 3 (#1806): the view gives this agent the crown and takes it back at once. Its
    posts never wear the 👑 once the view names another, whether the heartbeat armed the mirror in
    between or not, and a mirror armed for it ends at the next status write."""
    monkeypatch.setenv("CB_CROWN_BEAT_SEC", "60")
    w.fake.claims["home"][NAME_A] = (1, w.fake.server_now)  # agent-a holds it
    task = await _beating(w)
    try:
        assert not lease.crown_shown(NAME_ME) and lease.crown_until(NAME_ME) == 0
        # gone and back before the heartbeat woke: nothing armed, nothing marked
        w.fake.presence[NAME_A] = "offline"
        lease.crown_input()
        w.fake.presence[NAME_A] = "online"
        await asyncio.sleep(0.3)
        assert not lease.crown_shown(NAME_ME) and lease.crown_until(NAME_ME) == 0
        # gone long enough to be armed, then back: the mark ends with the view, not with the mirror
        w.fake.presence[NAME_A] = "offline"
        lease.crown_input()
        assert await _marked_within(w, MARK_SEC) < MARK_SEC
        w.fake.presence[NAME_A] = "online"
        assert not lease.crown_shown(NAME_ME)
        assert lease.with_crown("hi", NAME_ME, here=True) == "hi"
        await lease.set_status(w.port, "renew")  # type: ignore[arg-type]
        assert lease.crown_until(NAME_ME) == 0
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


async def test_an_unknown_view_marks_nothing(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 2 and 3 (#1806): while the view is unknown (the pause after a disconnect, not
    synced) no post wears the 👑, also where the holder keeps its crown for its duties (ADR-007
    amendment 2 point 1)."""
    await w.tick()
    assert lease.crown_shown(NAME_ME)
    monkeypatch.setattr(lease, "_unknown_kept", lambda _uid: True)
    w.fake.synced = False
    assert w.view() is None
    assert lease.crown_held(NAME_ME)  # kept for the duties
    assert not lease.crown_shown(NAME_ME)
    assert lease.with_crown("hi", NAME_ME, here=True) == "hi"
    assert not await lease.crown_here(w.port, NAME_ME, wait=False)  # type: ignore[arg-type]


async def test_a_holder_ends_its_mirror_before_its_self_yield(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5 (#1806): the self-yield's claim is written after the mirror ended."""
    writes = _writes(w, monkeypatch)
    await w.tick()
    assert lease.crown_shown(NAME_ME)
    lease._nats_yielded = False
    monkeypatch.setattr(lease, "_nats_reachable", lambda _rows, _uid: False)
    monkeypatch.setattr(lease, "_awake_peers", lambda *_a: True)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert writes == [False]
    assert not lease.crown_shown(NAME_ME)


async def test_a_claim_read_tells_the_crown(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 3 (#1806): every presence or claim message the bus reads tells the port, which
    wakes the heartbeat (NatsPort wires on_presence_read to lease.crown_input)."""
    from test_natsbus import T0, _claim, _unit_bus

    bus, _ = _unit_bus()
    told: list[int] = []
    bus.on_presence_read = lambda: told.append(1)
    await _claim(bus, "agent-b", "home", 501, T0)
    assert told == [1]
    woke = lease._input_event()
    woke.clear()
    lease.crown_input()
    assert woke.is_set()
