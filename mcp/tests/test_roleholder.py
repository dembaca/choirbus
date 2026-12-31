"""Steering roles at the crown holder's host (RT-6.70, #1643): the owner's wishes read from `PRESENCE`, the role
record the holder keeps and writes, the switches it acts on only when sure, and the crown wish."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import pytest
from test_natsbus import FakeMsg, _presence_reply, _unit_bus

from choirbus import lease, pattern, roleholder, roles
from choirbus.lease import CrownView
from choirbus.natsbus import Attestation, PresenceCard, PublishRefused

T0 = 1_800_000_000
HOME, OWNER, OTHER = "home", "olga", "pete"


def _att(owner: str, home: str = HOME, home_owner: str = OWNER) -> Attestation:
    return Attestation(owner_anchor=owner, owner_name=owner, trusted=(), cut=False, exp=T0 + 10**6, home=home,
                       home_owner=home_owner)


class FakeBus:
    """The holder's view of the bus (roleholder.Bus): attestations, its own ground, the server's clock, writes."""

    def __init__(self, me: str = "crown1", owners: dict[str, str] | None = None) -> None:
        self._name = me
        self.owners = {me: OWNER, "rev1": OWNER, "rev2": OWNER, "rev3": OWNER, "rev4": OWNER, "rev5": OWNER,
                       "next": OWNER, "crown0": OWNER, "foreign": OTHER, **(owners or {})}
        self.ground: tuple[str, str] | None = (HOME, OWNER)
        self.now = 0.0  # the server's time now (server_clock); 0.0: not known, this host's clock counts
        self.newest: float | None = None  # the newest stamp seen (server_now), `now` when not set
        self.written: list[bytes] = []
        self.refuse: Exception | None = None
        self.places: dict[str, float] = {}
        self.cards: dict[str, PresenceCard] = {}
        self.presence: dict[str, float] = {}
        self.synced_at: float | None = time.monotonic() - 5.0  # the last full read of PRESENCE (monotonic)

    @property
    def name(self) -> str:
        return self._name

    def synced_for(self) -> float | None:
        return None if self.synced_at is None else time.monotonic() - self.synced_at

    def reread(self) -> None:
        """A reconnect: PRESENCE was read again in full just now."""
        self.synced_at = time.monotonic()

    def attestation_of(self, agent: str) -> Attestation | None:
        owner = self.owners.get(agent)
        return _att(owner) if owner else None

    def role_ground(self) -> tuple[str, str] | None:
        return self.ground

    @property
    def server_now(self) -> float:
        return self.now if self.newest is None else self.newest

    def server_clock(self) -> float:
        return self.now

    def claim_place(self, agent: str) -> float | None:
        return self.places.get(agent, float(T0 - 100))

    async def publish_role(self, body: bytes) -> None:
        if self.refuse is not None:
            raise self.refuse
        self.written.append(body)

    def card_of(self, agent: str) -> PresenceCard:
        return self.cards.get(agent, PresenceCard())

    def presence_at(self, agent: str) -> float | None:
        return self.presence.get(agent)


def _wish(role: str, want: str = "on", iat: int = T0, term: int = 600) -> bytes:
    return json.dumps({"v": 1, "role": role, "want": want, "iat": iat, "until": iat + term}).encode()


def _offer(agent: str, role: str, want: str = "on", *, anchor: str = OWNER, iat: int = T0, at: int = T0,
           seq: int = 1, term: int = 600) -> None:
    roleholder.offer_wish(agent, role, anchor, _wish(role, want, iat, term), at, seq)


def _view(me: str = "crown1", holder: str = "crown1", candidates: tuple[str, ...] = ("crown1",),
          claim_age: float = 5.0) -> CrownView:
    return CrownView(me=me, holder=holder, candidates=candidates, member=True, claim_age=claim_age)


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> FakeBus:
    b = FakeBus()
    roleholder.bind(b)
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: pattern.DESIGNATED)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", _view()))  # held and sure at a call
    return b


def _last(b: FakeBus) -> dict[str, Any]:
    return dict(json.loads(b.written[-1]))


async def _never(_agent: str) -> bool:
    raise AssertionError("no step aside expected")


# --- the wishes as the bus delivers them -------------------------------------------------------------------

async def test_the_bus_routes_wishes_and_role_records_of_its_own_home() -> None:
    """RT-6.70 steps 3 and 5: `<presence>.wish.<home>.<agent>.<role>.<anchor>` and `<presence>.role.<home>.<agent>`
    of the session's home reach the holder's reader with the message's server time; another home's do not."""
    nb, _ = _unit_bus()
    msgs = [("presence.wish.home.rev1.reviewer.olga", _wish("reviewer")),
            ("presence.wish.other.rev1.reviewer.olga", _wish("reviewer")),
            ("presence.wish.home.rev2.crown.olga", _wish("crown")),
            ("presence.role.home.crown1", roles.encode_role_record([], [])),
            ("presence.role.other.crown1", b"{}")]
    for i, (subject, data) in enumerate(msgs, start=1):
        await nb._on_presence_msg(FakeMsg(subject, _presence_reply(nb, i, i, T0 + i), data))
    assert set(roleholder._wishes) == {("rev1", "reviewer"), ("rev2", "crown")}
    assert roleholder._wishes[("rev1", "reviewer")].written == T0 + 1
    assert list(roleholder._records) == ["crown1"]


def test_a_wish_counts_only_from_the_home_owner_for_the_owners_own_agents(bus: FakeBus,
                                                                          caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.70 step 3: the subject's anchor is the home owner and so is the wished agent's attestation owner; the
    rest is dropped silently, with a debug line."""
    caplog.set_level(logging.DEBUG, logger=roleholder.log.name)
    _offer("rev1", "reviewer")
    _offer("rev2", "reviewer", anchor=OTHER)       # not the home owner's wish
    _offer("foreign", "reviewer")                  # another person's agent
    _offer("rev3", "reviewer", term=10**6)         # a term too long: refused whole
    assert [h.agent for h in roleholder.wishes(T0 + 1)] == ["rev1"]
    assert "not the home owner's own agent" in caplog.text
    assert not [r for r in caplog.records if r.levelno > logging.DEBUG]
    assert roleholder.wishes(T0 + 600) == []       # run out by this host's clock
    bus.ground = None                              # no own login record: none counts
    assert roleholder.wishes(T0 + 1) == []


def test_a_newer_wish_replaces_the_older_by_the_servers_time() -> None:
    _offer("rev1", "reviewer", "on", at=T0 + 5, seq=5)
    _offer("rev1", "reviewer", "end", at=T0 + 1, seq=9)  # older by the server's time
    assert roleholder._wishes[("rev1", "reviewer")].wish.want == "on"
    _offer("rev1", "reviewer", "end", iat=T0 + 6, at=T0 + 6, seq=10)
    assert roleholder._wishes[("rev1", "reviewer")].wish.want == "end"


# --- the reviewers, only when sure -------------------------------------------------------------------------

async def _hold_with(b: FakeBus, *agents: str) -> None:
    await roleholder.hold(_view(), T0)
    for agent in agents:
        assert roleholder.assign(agent, "on", T0) == ""
    await roleholder.flush(T0)


async def _tick_on(start: int, end: int, step: int = 300) -> None:
    """The holder ticks every `step` from `start` to `end`: on the bus without a break."""
    for at in range(start, end + 1, step):
        await roleholder.hold(_view(), at)


@pytest.mark.parametrize("state", [None, "lost"], ids=["right after the start", "after a lost connection"])
async def test_in_doubt_the_holder_changes_no_role(bus: FakeBus, monkeypatch: pytest.MonkeyPatch,
                                                   state: str | None) -> None:
    """RT-6.70 step 8: pattern.reviewers_state None (the carrier not read yet, or a lost connection until its
    replay is through) turns no reviewer `ending`, and no new one is assigned."""
    await _hold_with(bus, "rev1")
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: None)
    await roleholder.hold(_view(), T0 + 60)
    assert [r.state for r in roleholder.reviewers()] == ["active"]
    assert roleholder.assign("rev2", "on", T0 + 60) != ""


async def test_a_sure_none_turns_every_reviewer_ending_for_eight_hours(bus: FakeBus,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 8: on a sure `none` the holder marks every reviewer `ending`, until 8 h after it writes."""
    await _hold_with(bus, "rev1", "rev2")
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: pattern.NO_REVIEWERS)
    await roleholder.hold(_view(), T0 + 100)
    rec = _last(bus)
    assert [(r["state"], r["until"]) for r in rec["reviewers"]] == [("ending", T0 + 100 + roles.ENDING_MAX_SEC)] * 2
    await roleholder.hold(_view(), T0 + 200)  # an `ending` until is never extended
    assert roleholder.reviewers()[0].until == T0 + 100 + roles.ENDING_MAX_SEC
    assert roleholder.assign("rev3", "on", T0 + 200) != ""


async def test_a_sure_designated_lets_the_holder_assign_within_the_bounds(bus: FakeBus) -> None:
    """RT-6.70 steps 5 and 9: on a sure `designated` the holder assigns at most three by its own choice, only the
    home owner's agents, never itself; the owner's wishes go beyond, up to eight; a valid `want: end` blocks."""
    await roleholder.hold(_view(), T0)
    assert roleholder.assign("foreign", "on", T0) != ""
    assert roleholder.assign("crown1", "on", T0) != ""
    for agent in ("rev1", "rev2", "rev3"):
        assert roleholder.assign(agent, "on", T0) == ""
    assert "own choice" in roleholder.assign("rev4", "on", T0)
    _offer("rev4", "reviewer", "on")
    assert roleholder.assign("rev4", "on", T0 + 1) == ""
    assert roleholder.outcomes() == (roles.Outcome("rev4", "reviewer", T0, "done"),)
    _offer("rev5", "reviewer", "end")
    assert "wished" in roleholder.assign("rev5", "on", T0 + 1)
    _offer("rev1", "reviewer", "end", seq=2)
    assert roleholder.assign("rev1", "end", T0 + 2) == ""
    assert roleholder.reviewers()[-1] == roles.Reviewer("rev1", T0, "ending", T0 + 2 + roles.ENDING_MAX_SEC)
    await roleholder.flush(T0 + 2)
    assert not isinstance(roles.decode_role_record(bus.written[-1], T0 + 2, T0 + 2), roles.Refused)


async def test_an_ending_reviewer_turned_on_again_counts_for_the_own_choice_like_a_new_one(bus: FakeBus) -> None:
    """RT-6.70 step 5: only an entry already `active` passes the bounds at once; an `ending` one turned `on` again by
    the holder's own choice counts against the three like a new one."""
    await roleholder.hold(_view(), T0)
    assert roleholder.assign("rev4", "on", T0) == ""
    assert roleholder.assign("rev4", "end", T0 + 1) == ""
    for agent in ("rev1", "rev2", "rev3"):
        assert roleholder.assign(agent, "on", T0 + 2) == ""
    assert "own choice" in roleholder.assign("rev4", "on", T0 + 3)
    assert roleholder.assign("rev1", "on", T0 + 3) == ""  # already active: its place and its count stay


async def test_an_ending_reviewer_keeps_its_place_among_the_eight(bus: FakeBus) -> None:
    """RT-6.70 step 5: with eight entries, an `ending` one the owner wishes `on` again is not refused by the eight:
    it already holds its place in the list."""
    names = [f"w{i}" for i in range(8)]
    bus.owners.update(dict.fromkeys(names, OWNER))
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer(n, T0 - 900, "ending" if n == "w0" else "active", T0 + 900 if n == "w0" else None)
         for n in names], []), T0 - 800, 1)
    await roleholder.hold(_view(), T0)
    assert len(roleholder.reviewers()) == 8
    _offer("w0", "reviewer", "on")
    assert roleholder.assign("w0", "on", T0 + 1) == ""
    assert "already 8" in roleholder.assign("rev1", "on", T0 + 1)


async def test_ending_reviewers_free_the_own_choice_but_count_for_the_eight(bus: FakeBus) -> None:
    """RT-6.70 step 5: the three by the holder's own choice count only `active` entries, so three ended reviews do
    not block a new assignment for 8 h; the eight in all count every entry, `ending` ones too."""
    bus.owners.update({f"rev{i}": OWNER for i in range(6, 10)})
    await roleholder.hold(_view(), T0)
    for agent in ("rev1", "rev2", "rev3"):
        assert roleholder.assign(agent, "on", T0) == ""
        assert roleholder.assign(agent, "end", T0 + 1) == ""
    assert roleholder.assign("rev4", "on", T0 + 2) == ""
    for agent in ("rev5", "rev6"):
        assert roleholder.assign(agent, "on", T0 + 2) == ""
        assert roleholder.assign(agent, "end", T0 + 3) == ""
    assert roleholder.assign("rev7", "on", T0 + 4) == ""
    assert roleholder.assign("rev8", "on", T0 + 4) == ""             # the third active one by its own choice
    assert [r.state for r in roleholder.reviewers()].count("ending") == 5
    assert "already 8 reviewers" in roleholder.assign("rev9", "on", T0 + 5)
    _offer("rev9", "reviewer", "on")
    assert "already 8 reviewers" in roleholder.assign("rev9", "on", T0 + 6)  # the owner's wish too


async def test_a_reviewer_whose_session_ended_can_be_ended_and_turns_ending_by_itself(bus: FakeBus) -> None:
    """RT-6.70 step 5: once a reviewer's login record has run out (its session ended), the holder may still end its
    entry, and on a sure reading the entry turns `ending` for 8 h by itself, so it is gone then."""
    await _hold_with(bus, "rev1", "rev2")
    del bus.owners["rev1"], bus.owners["rev2"]
    assert roleholder.assign("rev1", "end", T0 + 1) == ""
    gone = T0 + int(roleholder.GONE_SEC)
    await _tick_on(T0 + 300, gone - 300)
    assert {r.agent: r.state for r in roleholder.reviewers()} == {"rev1": "ending", "rev2": "active"}
    await roleholder.hold(_view(), gone)
    assert {r.agent: (r.state, r.until) for r in roleholder.reviewers()} == {
        "rev1": ("ending", T0 + 1 + roles.ENDING_MAX_SEC), "rev2": ("ending", gone + roles.ENDING_MAX_SEC)}
    await roleholder.hold(_view(), gone + 1 + roles.ENDING_MAX_SEC)
    assert roleholder.reviewers() == ()


async def test_a_reviewer_whose_session_ended_does_not_count_for_the_three(bus: FakeBus,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 5: an entry gone (`roleholder.GONE_SEC` on the bus without a valid login record) counts no more
    for the three by the holder's own choice, also before a tick turned it `ending` and while the reading is in
    doubt; before that it still counts."""
    await _hold_with(bus, "rev1", "rev2", "rev3")
    del bus.owners["rev1"]
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: None)   # in doubt: the tick turns nothing
    gone = T0 + int(roleholder.GONE_SEC)
    await _tick_on(T0 + 300, gone - 300)
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: pattern.DESIGNATED)
    assert "already 3" in roleholder.assign("rev4", "on", gone - 299)
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: None)
    await roleholder.hold(_view(), gone)
    assert roleholder.reviewers()[0].state == "active"
    monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: pattern.DESIGNATED)
    assert roleholder.assign("rev4", "on", gone + 1) == ""


async def test_an_owners_wish_takes_the_place_of_the_oldest_reviewer_whose_session_ended(bus: FakeBus) -> None:
    """RT-6.70 step 5: a gone entry counts for the eight while it stands in the record, since every reader refuses
    a record with more; an owner's wish for a ninth agent takes the place of the oldest gone entry."""
    names = [f"w{i}" for i in range(9)]
    bus.owners.update(dict.fromkeys(names, OWNER))
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer(n, T0 - 900 + i, "active") for i, n in enumerate(names[:8])], []), T0 - 800, 1)
    await roleholder.hold(_view(), T0)
    del bus.owners["w3"], bus.owners["w5"]
    gone = T0 + int(roleholder.GONE_SEC)
    await _tick_on(T0 + 300, gone)
    assert "already 8" in roleholder.assign("w8", "on", gone + 2)        # by its own choice: no place made
    _offer("w8", "reviewer", "on", iat=gone, at=gone + 2)
    assert roleholder.assign("w8", "on", gone + 3) == ""
    await roleholder.flush(gone + 3)
    got = roles.decode_role_record(bus.written[-1], gone + 3, gone + 3)
    assert not isinstance(got, roles.Refused)
    assert [r.agent for r in got.reviewers] == [n for n in names if n != "w3"]


async def test_a_decline_carries_the_reason_and_a_reviewer_holding_the_crown_leaves(bus: FakeBus) -> None:
    await _hold_with(bus, "rev1")
    _offer("rev2", "reviewer")
    assert roleholder.decline("rev2", "reviewer", "busy with the release", T0 + 1) == ""
    assert roleholder.decline("rev3", "reviewer", "no wish", T0 + 1) != ""
    assert roleholder.decline("rev2", "reviewer", "\u200b", T0 + 1) != ""
    await roleholder.flush(T0 + 1)
    assert _last(bus)["wishes"] == [{"agent": "rev2", "role": "reviewer", "iat": T0, "outcome": "declined",
                                     "why": "busy with the release"}]
    roleholder._end_tenure()
    other = FakeBus(me="rev1")
    roleholder.bind(other)
    await roleholder.hold(_view(me="rev1", holder="rev1", candidates=("rev1",)), T0 + 2)
    assert roleholder.reviewers() == ()  # RT-6.70 step 9: a reviewer that holds the crown leaves the list


# --- the record's writes -----------------------------------------------------------------------------------

async def test_the_record_is_written_on_a_change_and_at_the_hourly_check(bus: FakeBus) -> None:
    await _hold_with(bus, "rev1")
    n = len(bus.written)
    await roleholder.hold(_view(), T0 + 60)
    assert len(bus.written) == n  # unchanged: not written again
    await _tick_on(T0 + 300, T0 + roleholder.ROLE_REWRITE_SEC - 300)   # on the bus all along: no gap
    assert len(bus.written) == n
    await roleholder.hold(_view(), T0 + roleholder.ROLE_REWRITE_SEC + 1)
    assert len(bus.written) == n + 1


async def test_a_record_that_does_not_fit_is_not_written_and_logged_once_per_state(
        bus: FakeBus, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.70 step 5: with fit_role_record's RecordTooLarge the holder writes nothing, and it says so once per
    state, not at every try; a new state is said again."""
    caplog.set_level(logging.WARNING, logger=roleholder.log.name)
    await _hold_with(bus, "rev1")
    n = len(bus.written)

    def too_large(*_a: Any) -> bytes:
        raise roles.RecordTooLarge("protected outcomes")

    monkeypatch.setattr(roles, "fit_role_record", too_large)
    for t in range(3):
        await roleholder.hold(_view(), T0 + 10 + t)
        await roleholder.flush(T0 + 10 + t)
    assert len(bus.written) == n
    assert caplog.text.count("does not fit") == 1
    assert roleholder.assign("rev2", "on", T0 + 20) == ""
    await roleholder.flush(T0 + 20)
    assert caplog.text.count("does not fit") == 2


async def test_an_older_login_service_refusing_the_record_is_taken_quietly(bus: FakeBus,
                                                                            caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.70 step 5's error table: the refusal disturbs nothing and is said once."""
    caplog.set_level(logging.INFO, logger=roleholder.log.name)
    bus.refuse = PublishRefused("publish refused by the server: no permission for it")
    for t in range(3):
        await roleholder.hold(_view(), T0 + roleholder.ROLE_REWRITE_SEC * t)
    assert caplog.text.count("refused the role record") == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


async def test_a_new_holder_adopts_the_record_that_counts_as_it_stands(bus: FakeBus) -> None:
    """RT-6.70 step 5: a crown change ends no role; the new holder starts from roles.pick_record and extends no
    until."""
    old = roles.encode_role_record([roles.Reviewer("rev1", T0 - 50, "active"),
                                    roles.Reviewer("rev2", T0 - 50, "ending", T0 + 3600)], [])
    roleholder.offer_record("crown0", old, T0 - 40, 3)
    await roleholder.hold(_view(), T0)
    assert roleholder.reviewers() == (roles.Reviewer("rev1", T0 - 50, "active"),
                                      roles.Reviewer("rev2", T0 - 50, "ending", T0 + 3600))
    assert bus.written


async def test_an_unreadable_role_record_counts_as_none_and_never_writes_an_empty_list(
        bus: FakeBus, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 5: an error while the holder reads the records takes no tenure up, so the next tick neither skips
    the adoption nor writes an empty reviewer list over the record that counts."""
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev1", T0 - 50, "active")], []),
                            T0 - 40, 3)

    readable, decode = False, roles.decode_role_record

    def unreadable(*a: Any) -> roles.RoleRecord | roles.Refused:
        if readable:
            return decode(*a)
        raise RuntimeError("any error")

    monkeypatch.setattr(roles, "decode_role_record", unreadable)
    for t in range(2):
        with pytest.raises(RuntimeError):
            await roleholder.hold(_view(), T0 + t)
    assert not roleholder.holding() and bus.written == []
    readable = True
    await roleholder.hold(_view(), T0 + 2)
    assert [r.agent for r in roleholder.reviewers()] == ["rev1"] and _last(bus)["reviewers"]


async def test_a_call_in_doubt_records_nothing_and_keeps_the_tenure(bus: FakeBus,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 4: `assign`, `decline` and `flush` ask the crown at the moment of the call; in doubt (unknown or
    down) a refusal and no record, the tenure stays; sure and held again, the call is recorded and written."""
    await _hold_with(bus, "rev1")
    _offer("rev2", "reviewer")
    written = len(bus.written)
    for state in (lease.NatsState("unknown"), lease.NatsState("down", why="gone")):
        monkeypatch.setattr(lease, "nats_state", lambda s=state: s)
        assert "cannot be read" in roleholder.assign("rev2", "on", T0 + 1)
        assert "cannot be read" in roleholder.assign("rev1", "end", T0 + 1)
        assert "cannot be read" in roleholder.decline_open("rev2", "busy", T0 + 1)
        assert "cannot be read" in roleholder.decline("rev2", "reviewer", "busy", T0 + 1)
        await roleholder.flush(T0 + 1)
        assert len(bus.written) == written and roleholder.holding()
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", _view()))
    assert roleholder.assign("rev2", "on", T0 + 2) == ""
    await roleholder.flush(T0 + 2)
    assert [r["agent"] for r in _last(bus)["reviewers"]] == ["rev1", "rev2"]


async def test_after_the_crown_went_away_no_call_records_before_the_next_tick(bus: FakeBus,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 4: after the crown went to another agent, before the next tick ends the tenure, neither a call
    nor a `flush` of a change made while it held writes a record."""
    await _hold_with(bus)
    assert roleholder.assign("rev1", "on", T0 + 1) == ""  # held: recorded, not written yet
    written = len(bus.written)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", _view(holder="next",
                                                                                  candidates=("next", "crown1"))))
    assert roleholder.assign("rev2", "on", T0 + 2) == "not the crown holder"
    _offer("rev3", "reviewer")
    assert roleholder.decline_open("rev3", "busy", T0 + 2) == "not the crown holder"
    await roleholder.flush(T0 + 2)
    assert len(bus.written) == written


async def test_an_entry_adopted_from_after_the_claims_place_takes_its_echo(bus: FakeBus) -> None:
    """RT-6.70 step 5: adopted means remembered at the adoption, not older than the tenure: a claim that stood long
    (T0-5000) before the takeover, an entry the previous holder assigned after it (T0-900), and its host's `ending`
    echo: the entry takes the echo and holds no place of the own choice."""
    bus.places["crown1"] = float(T0 - 5000)
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev1", T0 - 900, "active")], []),
                            T0 - 800, 1)
    bus.cards = {"rev1": PresenceCard(review=roles.Review("ending", T0 + 300))}
    bus.presence = {"rev1": T0 - 10}
    await roleholder.hold(_view(), T0)
    assert roleholder.reviewers() == (roles.Reviewer("rev1", T0 - 900, "ending", T0 + 300),)
    for agent in ("rev2", "rev3", "rev4"):
        assert roleholder.assign(agent, "on", T0 + 1) == ""


@pytest.mark.parametrize("state", ["on", "end"])
async def test_a_new_assignment_of_an_adopted_entry_is_never_ended_by_an_old_echo(bus: FakeBus, state: str) -> None:
    """RT-6.70 step 5: an assignment (on or end) of an adopted entry forgets it as adopted, so an old `ending` echo,
    written after the adopted record but before the assignment reached the reviewer's host, changes it no more."""
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev1", T0 - 900, "active")], []),
                            T0 - 800, 1)
    await roleholder.hold(_view(), T0)
    assert roleholder.assign("rev1", state, T0 + 1) == ""
    mine = roleholder.reviewers()
    bus.cards = {"rev1": PresenceCard(review=roles.Review("ending", T0 + 300))}
    bus.presence = {"rev1": T0 + 1}
    await roleholder.hold(_view(), T0 + 2)
    assert roleholder.reviewers() == mine
    assert mine[0].state == ("active" if state == "on" else "ending") and mine[0].until != T0 + 300


async def test_an_end_without_an_entry_answers_the_owners_end_wish(bus: FakeBus) -> None:
    """RT-6.70 step 4: `assign(agent, "end")` for an agent without an entry gives the owner's valid `want: end` for
    it the outcome `done`, and the record carries it."""
    await roleholder.hold(_view(), T0)
    _offer("rev1", "reviewer", "end")
    assert roleholder.assign("rev1", "end", T0 + 1) == ""
    assert roleholder.outcomes() == (roles.Outcome("rev1", "reviewer", T0, "done"),)
    await roleholder.flush(T0 + 1)
    assert _last(bus)["wishes"] == [roles.Outcome("rev1", "reviewer", T0, "done").to_json()]


# --- the crown wish ----------------------------------------------------------------------------------------

async def test_a_crown_wish_worn_is_used_and_stays_used_after_a_restart(bus: FakeBus) -> None:
    """RT-6.70 step 10: the wished agent that wears the crown after the wish records `used`; a host that restarts
    within the wish's hour reads it back and steps aside for it no more."""
    nxt = FakeBus(me="next")
    roleholder.bind(nxt)
    _offer("next", "crown", at=T0 + 2)
    await roleholder.tick(_view(me="next", holder="next", candidates=("next",)), False, _never, now=T0 + 10)
    assert roleholder.outcomes() == (roles.Outcome("next", "crown", T0, "used"),)
    record = nxt.written[-1]
    roleholder.reset()  # a restart: only PRESENCE is left
    roleholder.bind(FakeBus(me="crown1"))
    roleholder.offer_record("next", record, T0 + 10, 4)
    _offer("next", "crown", at=T0 + 2)
    gone = _view(me="crown1", holder="crown1", candidates=("crown1", "next"))
    roleholder._first_holder[("next", T0 + 2)] = "oldholder"
    assert roleholder.step_aside_for(gone, frozenset(), T0 + 20) is None


async def test_the_claims_ahead_step_aside_once_when_the_holder_is_gone(bus: FakeBus) -> None:
    """RT-6.70 step 10: with the holder of the wish's first tick gone, a claim ahead of the standing, awake wished
    agent steps aside once per wish, keyed by the wish message's server time; a holder still standing decides."""
    _offer("next", "crown", at=T0 + 2)
    asked: list[str] = []

    async def aside(agent: str) -> bool:
        asked.append(agent)
        return True

    standing = _view(me="crown1", holder="old", candidates=("old", "crown1", "next"))
    await roleholder.tick(standing, False, aside, now=T0 + 5)
    assert asked == []  # the holder stands: its decision
    gone = _view(me="crown1", holder="crown1", candidates=("crown1", "next"))
    await roleholder.tick(gone, False, aside, now=T0 + 6)
    await roleholder.tick(gone, False, aside, now=T0 + 7)
    assert asked == ["next"]
    assert roleholder.step_aside_for(gone, frozenset({"next"}), T0 + 8) is None


async def test_no_crown_wish_acts_without_a_coordinator_or_for_a_sleeping_agent(bus: FakeBus) -> None:
    _offer("next", "crown", at=T0 + 2)
    view = _view(me="crown1", holder="", candidates=("crown1", "next"))
    await roleholder.tick(view, True, _never, now=T0 + 5)  # `ad-hoc` (or its bounded wait): nothing
    assert not roleholder.holding()
    roleholder._first_holder.clear()
    assert roleholder.step_aside_for(view, frozenset({"next"}), T0 + 5) is None


async def test_a_crown_wish_worn_elsewhere_moves_nothing_more(bus: FakeBus) -> None:
    _offer("next", "crown", at=T0 + 2)
    worn = _view(me="crown1", holder="next", candidates=("next", "crown1"))
    assert roleholder.step_aside_for(worn, frozenset(), T0 + 5) is None
    back = _view(me="crown1", holder="crown1", candidates=("crown1", "next"))
    roleholder._first_holder[("next", T0 + 2)] = ""
    assert roleholder.step_aside_for(back, frozenset(), T0 + 6) is None  # used: it does not swing back


async def test_the_tenure_starts_at_the_claims_place_carried_through_renewals(bus: FakeBus) -> None:
    """RT-6.70 step 5: the takeover time is the place of the holder's claim (Bus.claim_place, kept through the 23 h
    renewals), so its own record written after that place but before the last renewal still counts; one written
    before it does not, and the newest record of the owner's agents counts instead."""
    mine = roles.encode_role_record([roles.Reviewer("rev1", T0 - 900, "active")], [])
    theirs = roles.encode_role_record([roles.Reviewer("rev2", T0 - 900, "active")], [])
    bus.places["crown1"] = T0 - 3 * 86400  # took its place three days ago, renewed since
    roleholder.offer_record("crown1", mine, T0 - 20 * 3600, 5)
    roleholder.offer_record("crown0", theirs, T0 - 60, 6)
    await roleholder.hold(_view(claim_age=60.0), T0)  # the renewal's age says nothing
    assert [r.agent for r in roleholder.reviewers()] == ["rev1"]
    roleholder._end_tenure()
    bus.places["crown1"] = T0 - 10 * 3600  # its claim's place is after its own old record
    await roleholder.hold(_view(), T0)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]


def _echo(b: FakeBus, agent: str, at: float, seq: int) -> None:
    """The holder's own record as `PRESENCE` delivers it back."""
    roleholder.offer_record(agent, b.written[-1], at, seq)


async def test_a_holder_that_was_away_adopts_the_record_a_crown_wearer_wrote_meanwhile(bus: FakeBus) -> None:
    """RT-6.70 step 5: crown1 sleeps, crown0 wears the crown meanwhile and changes the reviewers; crown1 wakes with its
    claim's place kept and its tenure still set (it never saw a tick without the crown). It adopts crown0's newer
    record as at a handover, so a reviewer crown0 ended stays ended and one it appointed keeps the role."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer("rev1", T0, "ending", T0 + 400 + roles.ENDING_MAX_SEC),
         roles.Reviewer("rev2", T0 + 400, "active")], []), T0 + 400, 3)
    await roleholder.hold(_view(), T0 + 900)                  # woke: 900 s since its last tick
    assert roleholder.holding()
    assert {r.agent: r.state for r in roleholder.reviewers()} == {"rev1": "ending", "rev2": "active"}
    assert {r["agent"]: r["state"] for r in _last(bus)["reviewers"]} == {"rev1": "ending", "rev2": "active"}


async def test_a_holder_that_stayed_keeps_its_list_over_a_former_holders_late_write(bus: FakeBus) -> None:
    """RT-6.70 step 5, the reverse: crown0 wore the crown briefly and fell asleep while crown1 went on; crown0 wakes
    and writes once before it notices the crown is gone. crown1 ticked all along, so it keeps its own list, and every
    reader's `roles.pick_record` keeps the holder's record too."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    stale = roles.encode_role_record([roles.Reviewer("rev2", T0 - 600, "active")], [])
    await roleholder.hold(_view(), T0 + 300)
    roleholder.offer_record("crown0", stale, T0 + 350, 3)
    await roleholder.hold(_view(), T0 + 600)
    assert [r.agent for r in roleholder.reviewers()] == ["rev1"]
    got = roleholder.picked("crown1", T0 - 100, T0 + 600)
    assert got is not None and got.agent == "crown1"


async def test_after_the_bounded_wait_of_a_reconnect_the_holder_looks_for_a_later_record(bus: FakeBus) -> None:
    """RT-6.70 step 5: a reconnect's bounded wait marks a time away too, even within the beat."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev2", T0 + 50, "active")], []),
                            T0 + 50, 3)
    await roleholder.tick(_view(), False, _never, waits=True, now=T0 + 60)
    await roleholder.hold(_view(), T0 + 120)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]


# --- gone only after GONE_SEC on the bus, never "not read yet" or "ran out while asleep" (step 5) ---------------

def _record_of(*agents: str) -> None:
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer(a, T0 - 900 + i, "active") for i, a in enumerate(agents)], []), T0 - 800, 1)


async def _fresh(b: FakeBus, *agents: str, unread: str) -> None:
    """A holder freshly started: it adopts crown0's record of `agents`, `unread`'s login record not read yet."""
    _record_of(*agents)
    del b.owners[unread]
    await roleholder.hold(_view(), T0)


async def _reconnected(b: FakeBus, *agents: str, unread: str) -> None:
    """A holder that ticked with `agents` and reconnects: `unread`'s login record was seen and ran out meanwhile."""
    _record_of(*agents)
    await roleholder.hold(_view(), T0)
    del b.owners[unread]
    b.reread()
    await roleholder.hold(_view(), T0 + 60)


@pytest.mark.parametrize("start", [_fresh, _reconnected], ids=["fresh, not read yet", "seen, ran out, reconnected"])
async def test_a_reviewer_whose_login_record_is_not_valid_yet_stays_active(bus: FakeBus, start: Any) -> None:
    """RT-6.70 step 5: on a sure reading, an entry whose agent's login record this holder has not read yet, or saw
    run out while it was away, stays `active`: gone means GONE_SEC on the bus without a valid one."""
    await start(bus, "rev1", "rev2", unread="rev1")
    assert [(r.agent, r.state) for r in roleholder.reviewers()] == [("rev1", "active"), ("rev2", "active")]


@pytest.mark.parametrize("start", [_fresh, _reconnected], ids=["fresh, not read yet", "seen, ran out, reconnected"])
async def test_a_reviewer_whose_login_record_is_not_valid_yet_counts_for_the_three(bus: FakeBus,
                                                                                    start: Any) -> None:
    """RT-6.70 step 5: such an entry still counts for the three by the holder's own choice."""
    await start(bus, "rev1", "rev2", "rev3", unread="rev1")
    assert "already 3" in roleholder.assign("rev4", "on", T0 + 61)


@pytest.mark.parametrize("start", [_fresh, _reconnected], ids=["fresh, not read yet", "seen, ran out, reconnected"])
async def test_a_reviewer_whose_login_record_is_not_valid_yet_makes_no_room_at_eight(bus: FakeBus,
                                                                                      start: Any) -> None:
    """RT-6.70 step 5: an owner's wish for a ninth agent displaces no such entry."""
    names = [f"w{i}" for i in range(9)]
    bus.owners.update(dict.fromkeys(names, OWNER))
    await start(bus, *names[:8], unread="w3")
    _offer("w8", "reviewer", "on", iat=T0 + 60, at=T0 + 61)
    assert "already 8" in roleholder.assign("w8", "on", T0 + 62)
    assert len(roleholder.reviewers()) == 8


async def test_a_reviewer_without_a_valid_login_record_gone_sec_on_the_bus_turns_ending(bus: FakeBus) -> None:
    """RT-6.70 step 5: on the bus GONE_SEC without a break and no valid login record of the agent all that time: the
    entry turns `ending`; a re-read on the way starts the GONE_SEC anew."""
    await _hold_with(bus, "rev1", "rev2")
    del bus.owners["rev1"]
    await _tick_on(T0 + 300, T0 + 900)
    bus.reread()
    gone = T0 + 1200 + int(roleholder.GONE_SEC)
    await _tick_on(T0 + 1200, gone - 300)
    assert [r.state for r in roleholder.reviewers()] == ["active", "active"]
    await roleholder.hold(_view(), gone)
    assert {r.agent: r.state for r in roleholder.reviewers()} == {"rev1": "ending", "rev2": "active"}


async def test_a_reviewer_that_slept_with_the_holder_keeps_its_role(bus: FakeBus) -> None:
    """RT-6.70 step 5: every agent on one laptop that slept an hour; the holder ticks first, the reviewer's login
    record ran out and its new one is not here yet."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    del bus.owners["rev1"]                       # an hour asleep: its record ran out, the new one not here yet
    await roleholder.hold(_view(), T0 + 3600)
    bus.owners["rev1"] = OWNER                   # signed on again seconds later
    await roleholder.hold(_view(), T0 + 3602)
    assert [r.state for r in roleholder.reviewers()] == ["active"]


# --- the catch-up after a time away (step 5) -------------------------------------------------------------------

async def test_after_a_short_absence_with_a_reread_the_holder_adopts_the_record_written_meanwhile(
        bus: FakeBus) -> None:
    """RT-6.70 step 5: crown1 was cut off about 4 minutes, its ticks stayed within the beat and no tick fell into the
    bounded wait; crown0 took over meanwhile. The re-read of PRESENCE alone marks the time away."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    await roleholder.hold(_view(), T0 + 60)
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev2", T0 + 150, "active")], []),
                            T0 + 150, 3)
    bus.reread()
    await roleholder.hold(_view(), T0 + 300)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]


async def test_a_tick_on_waking_before_the_drop_is_noticed_looks_again_after_the_reread(bus: FakeBus) -> None:
    """RT-6.70 step 5: crown1 wakes and ticks on its old view before the drop is noticed and finds nothing; it writes
    nothing of its own while it looks, and after the re-read it adopts crown0's record."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    written = len(bus.written)
    await roleholder.hold(_view(), T0 + 900)
    assert roleholder.looking(T0 + 900) and len(bus.written) == written
    assert roleholder.assign("rev3", "on", T0 + 901) == roleholder.AWAY_LOOK
    assert await roleholder.flush(T0 + 901) == roleholder.LOOKING and len(bus.written) == written
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev2", T0 + 400, "active")], []),
                            T0 + 400, 3)
    bus.reread()
    await roleholder.hold(_view(), T0 + 905)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]
    assert not roleholder.looking(T0 + 905) and [r["agent"] for r in _last(bus)["reviewers"]] == ["rev2"]


async def test_after_a_gap_alone_the_holder_looks_for_a_while_then_writes_its_own(bus: FakeBus) -> None:
    """RT-6.70 step 5: a gap without a re-read: a record delivered only after the first tick is still adopted within
    LOOK_SEC; with none the holder writes its own list again after LOOK_SEC."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    await roleholder.hold(_view(), T0 + 900)
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev2", T0 + 400, "active")], []),
                            T0 + 400, 3)
    await roleholder.hold(_view(), T0 + 960)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]
    await roleholder.hold(_view(), T0 + 2000)    # a second gap, nobody wrote meanwhile
    assert roleholder.assign("rev3", "on", T0 + 2001) == roleholder.AWAY_LOOK
    end = T0 + 2000 + int(roleholder.LOOK_SEC)
    await roleholder.hold(_view(), end)
    written = len(bus.written)
    assert not roleholder.looking(end) and roleholder.assign("rev3", "on", end) == ""
    assert await roleholder.flush(end) == "" and len(bus.written) == written + 1


async def test_a_late_record_known_before_a_short_reconnect_is_not_adopted(bus: FakeBus) -> None:
    """RT-6.70 step 5: crown0 woke and wrote its old list once while crown1 ticked along and kept its own; a later
    short reconnect of crown1 does not adopt that record, which it already knew."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    stale = roles.encode_role_record([roles.Reviewer("rev2", T0 - 600, "active")], [])
    await roleholder.hold(_view(), T0 + 300)
    roleholder.offer_record("crown0", stale, T0 + 350, 3)
    await roleholder.hold(_view(), T0 + 600)     # ticked all along: kept
    await roleholder.tick(_view(), False, _never, waits=True, now=T0 + 700)   # a short reconnect later
    await roleholder.hold(_view(), T0 + 720)
    assert [r.agent for r in roleholder.reviewers()] == ["rev1"]


async def test_a_later_record_whose_writer_is_not_known_yet_is_adopted_once_it_is(bus: FakeBus) -> None:
    """RT-6.70 step 5: crown0's role record came before its login record; the holder keeps looking until it is
    known, at most LOOK_SEC."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    del bus.owners["crown0"]
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer("rev2", T0 + 400, "active")], []), T0 + 400, 3)
    await roleholder.hold(_view(), T0 + 3600)    # woke; crown0's login record is not here yet
    bus.owners["crown0"] = OWNER
    await roleholder.hold(_view(), T0 + 3602)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]


async def test_a_tick_only_one_beat_after_the_look_began_still_adopts_the_record_of_a_writer_known_since(
        bus: FakeBus) -> None:
    """RT-6.70 step 5: crown0's login record came 5 s after the first tick, and no early tick ran: the next tick, a
    full beat later and past LOOK_SEC, looks once more before it counts crown0's record as known, so the holder
    adopts it instead of writing its old list."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    del bus.owners["crown0"]
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer("rev2", T0 + 400, "active")], []), T0 + 400, 3)
    await roleholder.hold(_view(), T0 + 3600)    # woke; crown0's login record is not here yet
    assert roleholder.looking(T0 + 3600)
    bus.owners["crown0"] = OWNER                 # 5 s later
    await roleholder.hold(_view(), T0 + 3600 + 300)
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]
    assert [r["agent"] for r in _last(bus)["reviewers"]] == ["rev2"]


@pytest.mark.parametrize(("presence_at", "kept"), [(T0 - 800 + 600, False), (T0 - 800 + 599, True)],
                         ids=["ended by its host", "just appointed, its echo not come yet"])
async def test_an_adopted_active_entry_whose_host_states_no_review_long_after_the_record_is_left_out(
        bus: FakeBus, presence_at: int, kept: bool) -> None:
    """RT-6.70 step 5: the reviewer's host ended the role itself (the record still says `active`, no until); a new
    holder leaves it out when the agent is reachable, its host states `reviewers` and no `review`, and that presence
    is 10 minutes or more newer than the record. A reviewer just appointed, whose echo has not come yet, stays."""
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev1", T0 - 900, "active")], []),
                            T0 - 800, 1)
    bus.cards["rev1"] = PresenceCard(reviewers="designated")
    bus.presence["rev1"] = presence_at
    bus.now = T0 - 800 + 600 + 30
    await roleholder.hold(_view(), bus.now)
    assert [r.agent for r in roleholder.reviewers()] == (["rev1"] if kept else [])


async def test_no_tenure_before_the_holders_claim_is_in_view(bus: FakeBus) -> None:
    bus.places["crown1"] = None  # type: ignore[assignment]
    await roleholder.hold(_view(), T0)
    assert not roleholder.holding() and bus.written == []


async def test_the_bus_names_the_claims_place_through_a_renewal() -> None:
    """RT-6.70 step 5: NatsBus.claim_place is the place a renewal keeps (natsbus.renewal_place), not its message's
    time."""
    from choirbus.natsbus import encode_claim

    nb, _ = _unit_bus()
    first = float(T0)
    await nb._on_presence_msg(FakeMsg("presence.crown.home.crown1", _presence_reply(nb, 1, 1, first),
                                      encode_claim(False, "", 0.0)))
    assert nb.claim_place("crown1") == first
    renewed = first + 23 * 3600
    await nb._on_presence_msg(FakeMsg("presence.crown.home.crown1", _presence_reply(nb, 2, 2, renewed),
                                      encode_claim(False, "", first)))
    assert nb.claim_place("crown1") == first
    assert nb.claim_place("nobody") is None


# --- the switch for a role off after a wish lapses it (RT-6.70 step 8) -------------------------------------

async def test_the_switch_off_after_them_lapses_open_wishes_but_not_a_role_they_became(
        bus: FakeBus, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[tuple[str, ...]] = []
    monkeypatch.setattr(roleholder.rolewake, "wish", lambda *a: told.append(a))
    await roleholder.hold(_view(), T0)
    _offer("rev1", "reviewer", iat=T0, at=T0)
    _offer("rev2", "reviewer", iat=T0, at=T0)
    assert roleholder.assign("rev1", "on", T0 + 1) == ""             # rev1's wish became a role
    monkeypatch.setattr(pattern, "switched_off", lambda role: T0 + 5 if role == "reviewer" else 0)  # Reviewers No
    assert [h.agent for h in roleholder.wishes(T0 + 6)] == ["rev1"]
    await roleholder.hold(_view(), T0 + 6)
    assert told == []                         # rev1's is answered (`done`), rev2's lapsed: it wakes nobody
    assert [(r.agent, r.state) for r in roleholder.reviewers()] == [("rev1", "active")]
    _offer("rev3", "reviewer", "end", iat=T0, at=T0)                  # an end does not lapse
    assert [h.agent for h in roleholder.wishes(T0 + 6)] == ["rev1", "rev3"]


async def test_a_switch_off_lapses_only_the_wishes_of_its_role_written_before_it(
        bus: FakeBus, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 8: "Designated Reviewers: No" lapses no crown wish, and a wish written after the switch was
    off (by the messages' server times, never `iat`) stays; a re-sign with the same value moves nothing."""
    monkeypatch.setattr(pattern, "switched_off", lambda role: T0 + 5 if role == "reviewer" else 0)
    _offer("rev1", "reviewer", iat=T0 + 50, at=T0)        # the console's clock ahead: written before the switch
    _offer("rev2", "reviewer", iat=T0, at=T0 + 6)         # written after it
    _offer("rev3", "crown", iat=T0, at=T0)
    assert sorted(h.agent for h in roleholder.wishes(T0 + 7)) == ["rev2", "rev3"]


async def test_the_switches_are_read_once_per_tick(bus: FakeBus, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 8: the holder's tick asks for the wishes several times; the switches are read once for it."""
    read: list[str] = []
    monkeypatch.setattr(pattern, "switched_off", lambda role: read.append(role) or 0)
    _offer("rev1", "reviewer", iat=T0, at=T0)
    _offer("rev2", "crown", iat=T0, at=T0)
    await roleholder.hold(_view(), T0)
    assert sorted(read) == ["crown", "reviewer"]
    await roleholder.hold(_view(), T0 + 1)          # the next tick reads them anew
    assert len(read) == 4


# --- the bounded wait ends no tenure (RT-6.70 step 4) ------------------------------------------------------

async def test_the_bounded_wait_after_a_reconnect_keeps_the_tenure_and_its_held_change(bus: FakeBus) -> None:
    await roleholder.hold(_view(), T0)
    bus.refuse = TimeoutError()
    assert roleholder.assign("rev1", "on", T0 + 1) == ""
    assert await roleholder.flush(T0 + 1) == roleholder.UNWRITTEN    # held in memory only
    await roleholder.tick(_view(), False, _never, now=T0 + 5, waits=True)   # the trust carrier's wait runs
    assert roleholder.holding()
    bus.refuse = None
    await roleholder.tick(_view(), False, _never, now=T0 + 40)
    assert [r["agent"] for r in _last(bus)["reviewers"]] == ["rev1"]
    assert await roleholder.flush(T0 + 41) == ""


async def test_a_refusing_login_service_is_tried_again_only_at_the_hourly_check(bus: FakeBus) -> None:
    bus.refuse = PublishRefused("older login service")
    await roleholder.hold(_view(), T0)
    bus.refuse = None
    assert roleholder.assign("rev1", "on", T0 + 1) == ""
    assert await roleholder.flush(T0 + 1) == roleholder.REFUSED and bus.written == []
    assert await roleholder.flush(T0 + roleholder.ROLE_REWRITE_SEC) == ""
    assert [r["agent"] for r in _last(bus)["reviewers"]] == ["rev1"]


# --- another person's coordinator assigns nothing (RT-6.70 step 4) ------------------------------------------

async def test_another_persons_coordinator_declines_each_wish_itself_without_waking_its_agent(
        monkeypatch: pytest.MonkeyPatch) -> None:
    b = FakeBus(me="foreign")
    roleholder.bind(b)
    view = _view(me="foreign", holder="foreign", candidates=("foreign",))
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", view))
    told: list[tuple[str, ...]] = []
    monkeypatch.setattr(roleholder.rolewake, "wish", lambda *a: told.append(a))
    adopted = roles.encode_role_record([roles.Reviewer("rev1", T0 - 50, "active")], [])
    roleholder.offer_record("crown0", adopted, T0 - 40, 3)
    _offer("rev2", "reviewer", iat=T0, at=T0)
    _offer("next", "crown", iat=T0, at=T0, seq=2)
    await roleholder.hold(view, T0 + 1)
    assert told == []
    body = _last(b)
    assert {(w["agent"], w["role"], w["outcome"], w["why"]) for w in body["wishes"]} == {
        ("rev2", "reviewer", "declined", roleholder.FOREIGN), ("next", "crown", "declined", roleholder.FOREIGN)}
    assert [(r["agent"], r["state"]) for r in body["reviewers"]] == [("rev1", "ending")]
    assert roleholder.assign("rev2", "on", T0 + 2) == roleholder.FOREIGN


# --- an `ending` until by the server's clock (RT-6.70 step 5) -----------------------------------------------

async def test_a_holder_whose_clock_runs_ahead_writes_an_ending_every_reader_keeps(bus: FakeBus) -> None:
    bus.now = float(T0)                       # the server's time
    local = T0 + 120                          # this host's clock runs two minutes ahead
    await roleholder.hold(_view(), local)
    assert roleholder.assign("rev1", "on", local) == ""
    assert roleholder.assign("rev1", "end", local + 1) == ""
    assert await roleholder.flush(local + 1) == ""
    got = roles.decode_role_record(bus.written[-1], T0, T0)   # written at the server's T0
    assert not isinstance(got, roles.Refused), got
    assert got.reviewers[0].until == T0 + roles.ENDING_MAX_SEC


async def test_after_a_long_sleep_the_holder_ends_a_reviewer_eight_hours_from_waking(bus: FakeBus) -> None:
    """RT-6.70 step 5: the newest stamp seen stands still while nothing comes (a sleep, a restart); the `until`
    goes by the server's time now, or by this host's clock where that is not known, never by an old stamp."""
    bus.now = bus.newest = float(T0)
    await roleholder.hold(_view(), T0)
    assert roleholder.assign("rev1", "on", T0) == ""
    woke = T0 + 10 * 3600
    bus.now = 0.0                             # not known again until the next own echo
    assert roleholder.assign("rev1", "end", woke) == ""
    assert [(r.state, r.until) for r in roleholder.reviewers()] == [("ending", woke + roles.ENDING_MAX_SEC)]


async def test_an_ending_stamped_without_the_servers_time_is_lowered_once_it_is_known(bus: FakeBus) -> None:
    """RT-6.70 step 5: this host's clock 3 min ahead, the laptop asleep 10 h, "Reviewers: No" meanwhile: the first
    tick after waking has no server time and stamps by this host's clock, beyond the readers' limit; the next tick
    that knows the server's time lowers the `until` and writes the record again, which every reader keeps."""
    bus.now = bus.newest = float(T0)
    await roleholder.hold(_view(), T0 + 180)
    assert roleholder.assign("rev1", "on", T0 + 180) == ""
    server = T0 + 10 * 3600
    bus.now = 0.0                                       # no own echo yet since waking
    assert roleholder.assign("rev1", "end", server + 180) == ""
    assert roleholder.reviewers()[0].until == server + 180 + roles.ENDING_MAX_SEC
    bus.now = float(server + 5)                         # the first echo came
    bus.reread()                                        # PRESENCE read again after waking: nobody wrote meanwhile
    await roleholder.hold(_view(), server + 185)
    assert roleholder.reviewers()[0].until == server + 5 + roles.ENDING_MAX_SEC
    got = roles.decode_role_record(bus.written[-1], server + 5, server + 5)
    assert not isinstance(got, roles.Refused), got
    assert got.reviewers[0].until == server + 5 + roles.ENDING_MAX_SEC
    bus.now = float(server + 100)                       # never raised again
    await roleholder.hold(_view(), server + 280)
    assert roleholder.reviewers()[0].until == server + 5 + roles.ENDING_MAX_SEC


def test_a_holder_whose_own_attestation_is_not_known_yet_is_not_taken_for_another_persons() -> None:
    b = FakeBus(me="ghost")                   # no attestation of its own in view yet
    roleholder.bind(b)
    assert roleholder._foreign() is False
    roleholder.bind(FakeBus(me="foreign"))
    assert roleholder._foreign() is True


async def test_a_new_wish_or_record_pulls_the_roles_tick_forward_once_never_beside_the_full_tick(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 4: a wish or a record of the home that arrives runs the roles' part about two seconds later, once
    for all that come meanwhile, and never at the same time as the full tick (they share the holder's state)."""
    running, most, runs = 0, 0, []

    async def part(client: object) -> None:
        nonlocal running, most
        running += 1
        most = max(most, running)
        runs.append(client)
        await asyncio.sleep(0.05)
        running -= 1

    monkeypatch.setattr(lease, "_role_tick", part)
    monkeypatch.setattr(lease, "ROLE_SOON_SEC", 0.02)
    monkeypatch.setattr(lease, "_role_client", None)
    monkeypatch.setattr(lease, "_role_soon", None)
    lease.role_soon()                              # before any full tick: no client, nothing
    client = object()
    full = asyncio.create_task(lease.role_tick(client))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    nb, _ = _unit_bus()
    for i, subject in enumerate(("presence.wish.home.rev1.reviewer.olga", "presence.role.home.crown0"), start=1):
        await nb._on_presence_msg(FakeMsg(subject, _presence_reply(nb, i, i, T0 + i), _wish("reviewer")))
    await full
    await asyncio.sleep(0.2)
    assert runs == [client, client] and most == 1


def _early_ticks(monkeypatch: pytest.MonkeyPatch, part: Any) -> None:
    monkeypatch.setattr(lease, "_role_tick", part)
    monkeypatch.setattr(lease, "ROLE_SOON_SEC", 0.02)
    monkeypatch.setattr(lease, "LOOK_TICK_SEC", 0.03, raising=False)
    monkeypatch.setattr(lease, "_role_client", None)
    monkeypatch.setattr(lease, "_role_soon", None)
    monkeypatch.setattr(lease, "_role_again", False, raising=False)


async def test_while_the_holder_looks_early_ticks_follow_until_the_writer_is_known(
        bus: FakeBus, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 5: after a gap the holder looks; the early ticks come every LOOK_TICK_SEC (lease.role_soon), not
    one look per beat, so crown0's login record, which came only after the first early tick, is known at the next
    one, which adopts crown0's record; then the early ticks stop."""
    await _hold_with(bus, "rev1")
    _echo(bus, "crown1", T0, 2)
    del bus.owners["crown0"]
    roleholder.offer_record("crown0", roles.encode_role_record(
        [roles.Reviewer("rev2", T0 + 400, "active")], []), T0 + 400, 3)
    clock, runs = [float(T0 + 3600)], []        # woke after a gap
    monkeypatch.setattr(time, "time", lambda: clock[0])

    async def part(_client: object) -> None:
        runs.append(clock[0])
        await roleholder.hold(_view(), clock[0])
        if len(runs) == 2:                       # after the first early tick: crown0's login record is here
            bus.owners["crown0"] = OWNER
        clock[0] += 15

    _early_ticks(monkeypatch, part)
    await lease.role_tick(object())  # type: ignore[arg-type]   # the full tick: crown0 not known, it looks
    assert roleholder.looking(clock[0])
    for _ in range(50):
        await asyncio.sleep(0.02)
        if not roleholder.looking(clock[0]):
            break
    await asyncio.sleep(0.15)
    assert len(runs) == 3                        # the full tick and two early ones in a row, then none
    assert [r.agent for r in roleholder.reviewers()] == ["rev2"]
    assert [r["agent"] for r in _last(bus)["reviewers"]] == ["rev2"]


async def test_a_wish_that_comes_while_an_early_tick_runs_gets_one_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 4: a wish or record that arrives while an early tick runs is not left for the next beat."""
    runs: list[object] = []

    async def part(client: object) -> None:
        runs.append(client)
        if len(runs) == 2:
            lease.role_soon()                    # came during the first early tick
        await asyncio.sleep(0.01)

    _early_ticks(monkeypatch, part)
    client = object()
    await lease.role_tick(client)  # type: ignore[arg-type]
    lease.role_soon()
    await asyncio.sleep(0.3)
    assert runs == [client, client, client]


# --- a login record while the holder looks brings the early tick (step 5) -----------------------------------------

async def _login_record_of(agent: str, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`agent`'s login record as `PRESENCE` delivers it (natsbus's attestation path, `_login_came`); the early
    ticks it asks for (lease.role_soon) are recorded."""
    soon: list[str] = []
    monkeypatch.setattr(lease, "role_soon", lambda: soon.append(agent))
    body = json.dumps({"v": 1, "agent": agent, "home": HOME, "home_owner": OWNER,
                       "owner": {"anchor": OWNER, "name": OWNER}, "trusted": [], "cut": False,
                       "iat": T0, "exp": T0 + 900}).encode()
    nb, _ = _unit_bus()
    await nb._on_presence_msg(FakeMsg(f"presence.attest.{agent}.v1", _presence_reply(nb, 9, 9, T0 + 9), body))
    return soon


async def test_a_login_record_while_the_holder_looks_brings_the_early_tick(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 5: the holder looks and keeps a role record of crown0, whose writer it did not know; crown0's
    login record comes, so the roles' part runs early instead of waiting for the next beat."""
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev2", T0, "active")], []), T0, 1)
    monkeypatch.setattr(roleholder, "_look_until", time.time() + roleholder.LOOK_SEC)
    assert await _login_record_of("crown0", monkeypatch) == ["crown0"]


@pytest.mark.parametrize("looks", [False, True], ids=["not looking", "looking, no record of that agent"])
async def test_a_login_record_brings_no_early_tick_unless_the_holder_looks_for_that_agent(
        monkeypatch: pytest.MonkeyPatch, looks: bool) -> None:
    """RT-6.70 step 5: when the holder is not looking (or keeps no role record of the agent), nothing happens."""
    roleholder.offer_record("crown0", roles.encode_role_record([roles.Reviewer("rev2", T0, "active")], []), T0, 1)
    if looks:
        monkeypatch.setattr(roleholder, "_look_until", time.time() + roleholder.LOOK_SEC)
    assert roleholder.looking(time.time()) == looks
    assert await _login_record_of("crown9" if looks else "crown0", monkeypatch) == []
