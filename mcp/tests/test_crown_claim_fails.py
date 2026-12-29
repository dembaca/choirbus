"""#1836, RT-6.38 steps 4 and 12: a release's or a step aside's claim that raises (the bus gone, a
timeout). Its claim may still have reached the stream (only the ack timed out), so the mirror stays
off and the view decides: the tick arms the 👑 again after the yield only while the view still names
this agent; a step aside is tried again at the next tick. A claim that raised is no own leaving."""

from __future__ import annotations

import json
import logging

import pytest
from fakes import BOT

from test_crown_nats import (CROWN, NAME_A, NAME_B, NAME_ME, PREFIX, World, _file_crown, _handed_to_b,
                             _take, _three, _two, claimant)
from choirbus import crownlog, crownmove, lease

UNCONFIRMED = ("release not confirmed: the claim may not have reached the bus (TimeoutError); the crown mark is off,"
               ' the next look decides; check coordinator("who")')


@pytest.fixture
async def w() -> World:
    world = World()
    world.attest_all()
    await world.prime()
    claimant(world.fake, NAME_ME, 5, bot_id=BOT)
    return world


def _failing(w: World, monkeypatch: pytest.MonkeyPatch, *, lands: bool) -> list[bool]:
    """The fake bus's claim raises TimeoutError while the switch holds [True]; with `lands` the claim
    reached the stream first (only its ack timed out)."""
    on = [True]
    real = w.fake.claim

    async def claim(channel: str, take: bool = False, to: str = "", since: float = 0.0) -> None:
        if on[0] and not lands:
            raise TimeoutError
        await real(channel, take, to, since)
        if on[0]:
            raise TimeoutError

    monkeypatch.setattr(w.fake, "claim", claim)
    return on


def _ways() -> list[str]:
    log = crownlog.log_path()
    return [] if log is None else [json.loads(ln)["event"] for ln in log.read_text().splitlines()]


def _crowned(w: World) -> bool:
    status = w.last_status()
    return lease.crown_shown(NAME_ME) and status is not None and status.get("emoji") == CROWN


async def _holding(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await _two(w, me_first=True)
    await w.tick()
    assert _crowned(w)
    monkeypatch.setattr(lease, "NATS_YIELD_SEC", 0)  # the yield passed by the next tick


async def test_a_release_whose_claim_never_arrived_keeps_the_mark_off_until_the_tick_finds_it_held(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 4 (#1836): the claim raises and never reached the bus. The mark is off, the answer
    says the release is not confirmed, the agent did not leave; the next tick reads the view, which
    still names this agent, and arms the 👑 again (`lost`, then `gained`). A later release with a
    working claim releases."""
    await _holding(w, monkeypatch)
    on = _failing(w, monkeypatch, lands=False)
    assert await lease.command(w.port, "release") == UNCONFIRMED  # type: ignore[arg-type]
    assert not lease.crown_shown(NAME_ME) and not crownmove._left
    assert w.last_status() is None or w.last_status().get("emoji") != CROWN  # type: ignore[union-attr]
    assert w.view().holder == NAME_ME  # type: ignore[union-attr]
    await w.tick()
    assert _crowned(w)
    assert _ways()[-2:] == ["lost", "gained"]
    on[0] = False
    assert await lease.command(w.port, "release") == "released"  # type: ignore[arg-type]
    assert w.view().holder == NAME_A and not lease.crown_shown(NAME_ME)  # type: ignore[union-attr]
    assert crownmove._left


async def test_a_release_whose_claim_landed_before_it_raised_never_arms_the_mark_again(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 4 (#1836): the claim reached the stream, only its ack timed out. The mark stays
    off; after the yield the tick reads a view that names agent-a and arms nothing: never two 👑."""
    await _holding(w, monkeypatch)
    _failing(w, monkeypatch, lands=True)
    assert await lease.command(w.port, "release") == UNCONFIRMED  # type: ignore[arg-type]
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    await w.tick()
    assert not lease.crown_shown(NAME_ME) and lease.crown_until(NAME_ME) == 0
    assert _ways()[-1] == "lost"


async def test_a_step_aside_whose_claim_never_arrived_is_tried_again_at_the_next_tick(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 12 (#1836): the step aside's claim raises; the tick does not, the mirror stays off
    and the handover is not marked stepped aside, so the next tick, with a working claim, steps aside."""
    await _handed_to_b(w)
    _file_crown()
    on = _failing(w, monkeypatch, lands=False)
    assert await w.tick() == ""
    assert lease._stepped_aside == set() and not crownmove._left
    assert lease.crown_until(NAME_ME) == 0 and not lease.crown_shown(NAME_ME)
    assert w.fake.claim_marks == []
    on[0] = False
    await w.tick()
    assert w.fake.claim_marks == [(False, "")] and crownmove._left
    view = w.view()
    assert view is not None and view.handover in lease._stepped_aside and view.holder == NAME_B
    assert lease.crown_until(NAME_ME) == 0


async def test_a_step_aside_whose_claim_landed_before_it_raised_claims_no_more(
        w: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.38 step 12 (#1836): the step aside's claim reached the stream, only its ack timed out.
    The tick logs it and does not raise (lease.command fails open besides), the agent is not marked
    as leaving; it now stands behind the taker, so the next tick neither claims again nor arms the
    mirror."""
    await _handed_to_b(w)
    _file_crown()
    on = _failing(w, monkeypatch, lands=True)
    with caplog.at_level(logging.WARNING, logger=lease.__name__):
        assert await w.tick() == ""
    assert [r.getMessage() for r in caplog.records if r.name == lease.__name__] == [
        "crown: the step aside's claim failed (TimeoutError); tried again at the next tick (RT-6.38)"]
    assert w.fake.claim_marks == [(False, "")] and lease._stepped_aside == set() and not crownmove._left
    on[0] = False
    await w.tick()
    assert w.fake.claim_marks == [(False, "")]
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    assert lease.crown_until(NAME_ME) == 0 and not lease.crown_shown(NAME_ME)


async def test_a_release_whose_claim_raised_keeps_the_handovers_agent_for_the_next_try(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 12 (#1836): a HANDOVER named agent-b; the release's claim raises and never
    arrived. The remembered target stays, so the release tried again still names agent-b (`to=`)
    and answers handed to it."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert await lease.note_handover(w.port, [PREFIX + NAME_B], "") == NAME_B  # type: ignore[arg-type]
    _take(w, NAME_B, 20)
    on = _failing(w, monkeypatch, lands=False)
    assert await lease.command(w.port, "release") == UNCONFIRMED  # type: ignore[arg-type]
    assert w.fake.claim_marks == [] and lease._handover_to is not None
    on[0] = False
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert out.startswith(f"released, handed to {PREFIX}{NAME_B}"), out
    assert w.fake.claim_marks == [(False, NAME_B)]
    assert w.view().holder == NAME_B  # type: ignore[union-attr]


def _unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    """This holder is not reachable and another member is awake: its own server yields (step 5)."""
    lease._nats_yielded = False
    monkeypatch.setattr(lease, "_nats_reachable", lambda _rows, _uid: False)
    monkeypatch.setattr(lease, "_awake_peers", lambda *_a: True)


async def test_a_self_yield_whose_claim_never_arrived_is_tried_again_at_the_next_beat(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5 (#1836): the unreachable holder's yield claim raises and never reached the bus;
    the yield is not marked done, so the next beat, with a working claim, yields."""
    await _holding(w, monkeypatch)
    _unreachable(monkeypatch)
    on = _failing(w, monkeypatch, lands=False)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert not lease._nats_yielded and w.fake.claim_marks == []
    on[0] = False
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert lease._nats_yielded and len(w.fake.claim_marks) == 1
    assert w.view().holder == NAME_A  # type: ignore[union-attr]


async def test_a_self_yield_whose_claim_landed_before_it_raised_is_not_marked_done(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5 (#1836): the yield claim reached the stream, only its ack timed out: the yield
    is not marked done, the mark is off, and the view (agent-a ahead) decides."""
    await _holding(w, monkeypatch)
    _unreachable(monkeypatch)
    _failing(w, monkeypatch, lands=True)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert not lease._nats_yielded and len(w.fake.claim_marks) == 1
    assert not lease.crown_shown(NAME_ME) and w.view().holder == NAME_A  # type: ignore[union-attr]


async def test_a_failed_step_aside_drops_no_remembered_handover(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 12 (#1836): with 64 handovers stepped aside for, a step aside whose claim raises
    drops none of them; only one that went out makes room."""
    old = {(NAME_A, f"agent-{i}", float(i)) for i in range(64)}
    lease._stepped_aside = set(old)
    await _handed_to_b(w)
    _file_crown()
    on = _failing(w, monkeypatch, lands=False)
    assert await w.tick() == ""
    assert lease._stepped_aside == old
    on[0] = False
    await w.tick()
    assert len(lease._stepped_aside) == 64 and (NAME_A, "agent-0", 0.0) not in lease._stepped_aside
