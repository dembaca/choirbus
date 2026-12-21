# ruff: noqa: F811 — pytest fixtures imported from test_crown_nats
"""The crown holder is reminded to hand over before its context runs out (#454 part 2, RT-6.6
step 16; ctxhandover.py, usage.py, lease.ctx_handover).

At 75 % one event of its own names the reachable agent with the strongest known model and a
context under 50 %; with none it says to ask the human for a fresh session. It is a hint: the
crown does not move, and the pause after the crown came to this agent holds back the reminder
only, never a `release` (with or without `to`) or the takeover over a silent holder.
"""

import time
from typing import Any

import pytest
from test_crown_nats import NAME_A, NAME_B, NAME_ME, PREFIX, World, _three, w  # noqa: F401 — fixtures

from choirbus import crownmove, ctxhandover, lease, usage
from choirbus.model import RosterEntry


def _row(name: str, model: str, ctx: float | None, **kw: Any) -> RosterEntry:
    return RosterEntry(username=name, status="idle", usage={} if ctx is None else {"ctx": ctx},
                       stated={"model": model} if model else {}, **kw)


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []
    monkeypatch.setattr(ctxhandover, "sink", lambda text, fields: got.append({"text": text, **fields}))
    usage.reset()
    return got


def test_the_candidate_is_the_strongest_model_with_clearly_more_room() -> None:
    rows = [_row("boss", "Claude Opus 5.5", 80, coordinator=True),
            _row("a", "Claude Sonnet 5.5", 10),
            _row("b", "Fable 5.2", 40),
            _row("c", "Claude Opus 5.5", 5),
            _row("d", "Fable 5.2", 60),  # no room
            _row("e", "", 1),            # model unknown
            _row("f", "Fable 5.2", None)]  # no context reported
    cand = ctxhandover.pick(rows)
    assert cand is not None and cand.username == "b"
    assert ctxhandover.pick([r for r in rows if r.username not in ("b",)]).username == "c"  # type: ignore[union-attr]
    assert ctxhandover.pick([rows[0], rows[4], rows[5], rows[6]]) is None


def test_without_a_candidate_it_says_to_ask_the_human(told: list[dict[str, Any]]) -> None:
    fields = ctxhandover.tell(76, [_row("a", "Claude Haiku 5.5", 10, coordinator=False),
                                   _row("b", "Fable 5.2", 70)])
    assert fields["candidate"] is None
    assert "fresh session" in told[0]["text"] and "release" not in told[0]["text"]


def test_the_reminder_comes_once_per_window_and_rearms_below_60(told: list[dict[str, Any]]) -> None:
    usage.record({"ctx": 74})
    assert not usage.handover_due(ctxhandover.AT, ctxhandover.REARM_BELOW)
    usage.record({"ctx": 75})
    assert usage.take_handover(ctxhandover.AT, ctxhandover.REARM_BELOW) == 75.0
    assert usage.take_handover(ctxhandover.AT, ctxhandover.REARM_BELOW) is None
    usage.record({"ctx": 70})  # a jitter, no compaction
    assert not usage.handover_due(ctxhandover.AT, ctxhandover.REARM_BELOW)
    usage.record({"ctx": 30})  # a compaction (every report asks, hookapi.usage_route)
    assert not usage.handover_due(ctxhandover.AT, ctxhandover.REARM_BELOW)
    usage.record({"ctx": 80})
    assert usage.handover_due(ctxhandover.AT, ctxhandover.REARM_BELOW)


async def test_only_the_holder_is_reminded_and_not_right_after_the_crown_came(
        w: World, told: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    async def rows(client: Any) -> list[RosterEntry]:
        return [_row("agent-me", "Claude Sonnet 5.5", 80, coordinator=True), _row("agent-b", "Fable 5.2", 10)]

    monkeypatch.setattr(lease, "roster", rows)
    usage.record({"ctx": 80})
    await w.tick()
    assert crownmove.held_age() < ctxhandover.PAUSE_SEC
    await lease.ctx_handover(w.port)  # type: ignore[arg-type]
    assert told == []  # the crown came just now: the pause
    assert usage.handover_due(ctxhandover.AT, ctxhandover.REARM_BELOW)  # still due
    monkeypatch.setattr(crownmove, "_gained_at", time.monotonic() - ctxhandover.PAUSE_SEC - 1)
    await lease.ctx_handover(w.port)  # type: ignore[arg-type]
    assert len(told) == 1 and told[0]["candidate"] == "agent-b" and told[0]["ctx"] == 80
    await lease.ctx_handover(w.port)  # type: ignore[arg-type]
    assert len(told) == 1  # once per window


async def test_the_pause_blocks_neither_a_release_to_nor_a_takeover(w: World) -> None:
    """The pause holds back the reminder only: a handover by `release(to=)` goes through while
    the crown has just come, and the crown still moves by the claim order, not by the context."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert crownmove.held_age() < ctxhandover.PAUSE_SEC
    out = await lease.command(w.port, "release", PREFIX + NAME_B)  # type: ignore[arg-type]
    assert out.startswith(f"released, handed to {PREFIX}{NAME_B}: ")


async def test_an_unreadable_roster_still_gives_the_event_once(w: World, told: list[dict[str, Any]],
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    async def none(client: Any) -> list[RosterEntry]:
        return []

    monkeypatch.setattr(lease, "roster", none)
    usage.record({"ctx": 90})
    await w.tick()
    monkeypatch.setattr(crownmove, "_gained_at", time.monotonic() - ctxhandover.PAUSE_SEC - 1)
    await lease.ctx_handover(w.port)  # type: ignore[arg-type]
    await lease.ctx_handover(w.port)  # type: ignore[arg-type]
    assert len(told) == 1 and told[0]["candidate"] is None and "fresh session" in told[0]["text"]


async def test_a_hooks_only_session_hears_it_and_the_push_carries_its_fields(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The count and the wake of the hooks (`/v1/pending`, `/v1/wake`) and the channel push:
    the event is waiting, like a stall, and its `ctx` and `candidate` reach the tag."""
    from choirbus import channel, hookapi, turnend

    monkeypatch.setattr(ctxhandover, "waiting", lambda: True)

    async def counted(client: Any) -> list[Any]:
        return []

    monkeypatch.setattr(hookapi, "counted", counted)
    code, out = await hookapi.pending(None, {}, {})  # type: ignore[arg-type]
    assert code == 200 and out["count"] == 1 and out["crown_ctx"] == 1
    assert turnend.wake_crown_ctx()["reason"] == "crown_ctx"
    meta = channel.notification({"kind": ctxhandover.KIND, "post": {"message": "m"}, "ctx": 80,
                                 "candidate": "agent-b"})["meta"]
    assert meta["ctx"] == "80" and meta["candidate"] == "agent-b"
