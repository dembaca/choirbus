"""Steering roles, the parts the agent sees (RT-6.70 steps 4 to 6, #1643): the wake events `role` and `role_wish`,
the presence echo `review` as a reader takes it, the holder that takes over a reviewer's `ending` from that echo,
and the `coordinator` tool's two actions."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_reviewhost import ReviewerBus, _me, _record, _tick
from test_roleholder import T0, FakeBus, _offer, _view

from choirbus import lease, pattern, reviewhost, roleholder, roles, rolewake, server, stats, turnend
from choirbus.natsbus import PresenceCard, PublishRefused, decode_presence_card

EIGHT_H = roles.ENDING_MAX_SEC


@pytest.fixture
def told(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    got: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(rolewake, "sink", lambda kind, text, fields: got.append((kind, {**fields, "text": text})))
    return got


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pattern, "no_crown", lambda *_a: False)
    monkeypatch.setattr(pattern, "coordinator_sure", lambda *_a: True)
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: pattern.DESIGNATED)


@pytest.fixture
def rbus() -> ReviewerBus:
    b = ReviewerBus()
    roleholder.bind(b)
    reviewhost.bind(b)
    return b


# --- the wake event `role` at the reviewer's host -----------------------------------------------------------

async def test_the_role_event_wakes_on_each_change_of_state_only(rbus: ReviewerBus, home: None,
                                                                 told: list[Any]) -> None:
    """RT-6.70 step 6: kind `role` with `active`, `ending` (and its `until`) and `ended`, each once; a new `since`
    of a role that stays `active` (the holder's `on` again) wakes nothing."""
    _record(_me())
    assert await _tick(T0) == {"state": "active"}
    _record(_me(since=T0 + 5), at=T0 + 5, seq=2)  # assign(on) again: a new since, the state stays
    assert await _tick(T0 + 6) == {"state": "active"}
    await _tick(T0 + 7)
    _record(_me("ending", since=T0 + 5, until=T0 + 100), at=T0 + 8, seq=3)
    await _tick(T0 + 9)
    await _tick(T0 + 100)
    assert [(k, f["state"], f.get("until")) for k, f in told] == [
        ("role", "active", None), ("role", "ending", T0 + 100), ("role", "ended", None)]
    assert "never your own work" in told[0][1]["text"] and told[0][1]["intent"] == "fyi"


async def test_a_restart_that_keeps_the_role_wakes_nothing(rbus: ReviewerBus, home: None, told: list[Any]) -> None:
    """RT-6.70 step 6: the state read back from the state folder is what the agent was told; only a change wakes."""
    _record(_me())
    await _tick(T0)
    reviewhost.reset()
    reviewhost.bind(rbus)
    told.clear()
    assert await _tick(T0 + 60) == {"state": "active"}
    assert told == []


def test_role_is_a_wake_reason_and_the_hooks_wake_for_it() -> None:
    """RT-6.70 steps 4 and 6: the stop hook's wake `role` is counted under its own reason."""
    assert "role" in stats.WAKE_REASONS
    assert turnend.wake_role()["reason"] == "role"
    assert set(rolewake.KINDS) <= set(server.OWN_EVENTS) and set(rolewake.KINDS) <= set(server.FYI_EVENTS)


# --- the wake event `role_wish` at the holder ---------------------------------------------------------------

@pytest.fixture
def hbus(monkeypatch: pytest.MonkeyPatch) -> FakeBus:
    b = FakeBus()
    roleholder.bind(b)
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: pattern.DESIGNATED)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", _view()))  # held and sure at a call
    return b


async def test_a_new_wish_wakes_the_holder_once_until_it_is_answered(hbus: FakeBus, told: list[Any]) -> None:
    """RT-6.70 step 4: kind `role_wish` with agent, role, want and until, once per wish (its `iat`); an answered
    wish and the holder's own crown wish are not told; a changed wish (a new `iat`) is."""
    _offer("rev1", "reviewer")
    _offer("crown1", "crown")  # worn by the holder: used, not told
    await roleholder.hold(_view(), T0)
    await roleholder.hold(_view(), T0 + 1)
    assert [(k, f["agent"], f["role"], f["want"], f["until"]) for k, f in told] == [
        ("role_wish", "rev1", "reviewer", "on", T0 + 600)]
    assert 'coordinator("reviewer", agent="rev1", state="on")' in told[0][1]["text"]
    _offer("rev1", "reviewer", "end", iat=T0 + 2, at=T0 + 2, seq=2)
    _offer("rev2", "reviewer", iat=T0 + 2, at=T0 + 2, seq=3)
    assert roleholder.decline("rev2", "reviewer", "busy", T0 + 3) == ""
    await roleholder.hold(_view(), T0 + 3)
    assert [(f["agent"], f["want"]) for _k, f in told[1:]] == [("rev1", "end")]


# --- the echo as a reader takes it, and the holder that takes over an `ending` --------------------------------

def test_the_card_reads_review_at_the_presence_messages_server_time() -> None:
    """RT-6.70 step 6: `review` decodes by roles.decode_review against the message's server time; without that
    time (an older caller), refused or absent it is None, and the rest of the card stays."""
    body = json.dumps({"v": 1, "status": "online", "model": "m", "review": {"state": "ending", "until": T0 + 60}}).encode()
    assert decode_presence_card(body, T0).review == roles.Review("ending", T0 + 60)
    assert decode_presence_card(body).review is None
    far = json.dumps({"v": 1, "status": "online", "review": {"state": "ending", "until": T0 + EIGHT_H + 61}}).encode()
    assert decode_presence_card(far, T0).review is None
    assert decode_presence_card(json.dumps({"v": 1, "status": "online", "model": "m", "review": {"state": "x"}}).encode(),
                                T0).model == "m"


async def test_a_new_holder_takes_over_a_reviewers_ending_from_its_echo(hbus: FakeBus) -> None:
    """RT-6.70 step 5: an adopted entry the reviewer's host turned `ending` itself, by an echo written after the
    adopted record, takes that `ending` and its `until`, the earlier one of two; a stale echo and an entry the
    holder assigned in its own tenure keep theirs."""
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer("rev1", T0 - 900, "active"), roles.Reviewer("rev2", T0 - 900, "active"),
         roles.Reviewer("rev3", T0 - 900, "ending", T0 + 500)], []), T0 - 800, 1)
    hbus.cards = {"rev1": PresenceCard(review=roles.Review("ending", T0 + 300)),
                  "rev2": PresenceCard(review=roles.Review("ending", T0 + 300)),
                  "rev3": PresenceCard(review=roles.Review("ending", T0 + 900))}
    hbus.presence = {"rev1": T0 - 10, "rev2": T0 - 850, "rev3": T0 - 10}
    await roleholder.hold(_view(), T0)
    assert roleholder.reviewers() == (roles.Reviewer("rev1", T0 - 900, "ending", T0 + 300),
                                      roles.Reviewer("rev2", T0 - 900, "active"),
                                      roles.Reviewer("rev3", T0 - 900, "ending", T0 + 500))
    assert roleholder.assign("rev2", "on", T0 + 1) == ""
    hbus.presence["rev2"] = T0
    await roleholder.hold(_view(), T0 + 2)
    assert ("rev2", "active") in [(r.agent, r.state) for r in roleholder.reviewers()]


# --- the coordinator tool's two actions ----------------------------------------------------------------------

async def test_the_coordinator_tool_assigns_ends_and_declines(hbus: FakeBus) -> None:
    """RT-6.70 step 4: `coordinator("reviewer", agent=…, state="on"|"end")` and `coordinator("decline", agent=…,
    why=…)`, checked by the host (another person's agent refused) and written at once."""
    async def call(*a: Any, **kw: Any) -> dict[str, Any]:
        return dict(json.loads(await server.coordinator(*a, **kw)))

    assert "not the crown holder" in json.dumps(await call("reviewer", agent="rev1", state="on"))
    await roleholder.hold(_view(), T0)
    assert await call("reviewer", agent="rev1", state="on") == {"action": "reviewer", "agent": "rev1",
                                                                 "state": "on", "result": "recorded"}
    assert roles.decode_role_record(hbus.written[-1], T0, T0).reviewers[0].agent == "rev1"  # type: ignore[union-attr]
    assert (await call("reviewer", agent="rev1", state="end"))["result"] == "recorded"
    assert roleholder.reviewers()[0].state == "ending"
    assert "owner" in json.dumps(await call("reviewer", agent="foreign", state="on"))
    for bad in ({"agent": "rev1"}, {"agent": "rev1", "state": "maybe"}, {"state": "on"},
                {"agent": "rev1", "state": "on", "why": "x"}):
        assert (await call("reviewer", **bad)).get("refused")
    assert (await call("who", agent="rev1")).get("refused")
    assert "no open wish" in json.dumps(await call("decline", agent="rev2", why="busy"))
    import time
    _offer("rev2", "reviewer", iat=int(time.time()), at=int(time.time()))
    _offer("rev2", "crown", iat=int(time.time()), at=int(time.time()), seq=2)
    assert (await call("decline", agent="rev2", why="busy")) == {"action": "decline", "agent": "rev2",
                                                                 "result": "recorded"}
    assert {(o.role, o.outcome, o.why) for o in roleholder.outcomes()} == {("reviewer", "declined", "busy"),
                                                                             ("crown", "declined", "busy")}
    assert (await call("decline", agent="rev2")).get("refused")


@pytest.mark.parametrize("failure,why", [(TimeoutError(), roleholder.UNWRITTEN),
                                         (PublishRefused("older login service"), roleholder.REFUSED)])
async def test_the_coordinator_tool_answers_held_while_the_record_is_not_on_the_bus(
        hbus: FakeBus, failure: Exception, why: str) -> None:
    """RT-6.70 step 4: "recorded" only once the record is written; else "held", and why says whether it is
    retried by itself."""
    await roleholder.hold(_view(), T0)
    hbus.refuse = failure
    out = json.loads(await server.coordinator("reviewer", agent="rev1", state="on"))
    assert out == {"action": "reviewer", "agent": "rev1", "state": "on", "result": "held", "why": why}
    assert [r.agent for r in roleholder.reviewers()] == ["rev1"]  # held in memory
