"""Steering roles at the reviewer's host (RT-6.70 steps 5 to 9, #1643): the role record that counts, the hour
without a holder, the switch only when sure, the owner's wish taken at once without a coordinator, the presence
echo `review`, and the state kept through a restart."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_roleholder import OTHER, OWNER, T0, FakeBus, _offer, _view

from choirbus import pattern, reviewhost, roleholder, roles
from choirbus.natsbus import encode_presence

ME = "reva234567abcdefghijklmno"  # a NATS name, so the state file has a key (session_file.key_ok)
EIGHT_H = roles.ENDING_MAX_SEC


class ReviewerBus(FakeBus):
    def __init__(self) -> None:
        super().__init__(me=ME, owners={ME: OWNER, "crown1": OWNER, "crown2": OWNER})
        self.soon = 0

    def presence_soon(self) -> None:
        self.soon += 1


class Home:
    """The home's pattern as this host reads it (monkeypatched pattern functions)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.adhoc, self.sure, self.reviewers = False, True, pattern.DESIGNATED
        monkeypatch.setattr(pattern, "no_crown", lambda *_a: self.adhoc)
        monkeypatch.setattr(pattern, "coordinator_sure", lambda *_a: self.sure and not self.adhoc)
        monkeypatch.setattr(pattern, "reviewers_state", lambda *_a: self.reviewers)


@pytest.fixture
def bus() -> ReviewerBus:
    b = ReviewerBus()
    roleholder.bind(b)
    reviewhost.bind(b)
    return b


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> Home:
    return Home(monkeypatch)


def _record(*reviewers: roles.Reviewer, by: str = "crown1", at: int = T0, seq: int = 1) -> None:
    roleholder.offer_record(by, roles.encode_role_record(list(reviewers), []), at, seq)


def _me(state: str = "active", since: int = T0 - 50, until: int | None = None) -> roles.Reviewer:
    return roles.Reviewer(ME, since, state, until)


async def _tick(at: float, holder: str = "crown1", crownless: bool = False) -> dict[str, Any] | None:
    await reviewhost.tick(_view(me=ME, holder=holder, candidates=(holder,) if holder else ()), crownless, at)
    return reviewhost.stated(at)


# --- with a coordinator: the role record decides -----------------------------------------------------------

async def test_the_record_that_counts_lists_the_reviewer_and_the_echo_follows(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 steps 5 and 6: active, ending until its until, and gone once the record removes the entry."""
    _record(_me())
    assert await _tick(T0 + 1) == {"state": "active"}
    assert bus.soon == 1
    _record(_me("ending", until=T0 + 600), at=T0 + 2, seq=2)
    assert await _tick(T0 + 3) == {"state": "ending", "until": T0 + 600}
    assert await _tick(T0 + 600) is None
    _record(_me(), at=T0 + 700, seq=3)
    assert await _tick(T0 + 701) == {"state": "active"}
    _record(at=T0 + 800, seq=4)
    assert await _tick(T0 + 801) is None


async def test_a_sure_none_turns_the_role_ending_and_doubt_turns_nothing(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 8: the owner's hosts end the role on their own sure reading; in doubt they leave it."""
    _record(_me())
    home.reviewers = None
    assert await _tick(T0) == {"state": "active"}
    home.reviewers = pattern.NO_REVIEWERS
    assert await _tick(T0 + 10) == {"state": "ending", "until": T0 + 10 + EIGHT_H}
    assert await _tick(T0 + 20) == {"state": "ending", "until": T0 + 10 + EIGHT_H}  # no until extended
    assert await _tick(T0 + 10 + EIGHT_H) is None
    home.reviewers = pattern.DESIGNATED  # the old record still lists the same entry: it stays ended
    assert await _tick(T0 + 11 + EIGHT_H) is None
    _record(_me(since=T0 + EIGHT_H), at=T0 + EIGHT_H + 20, seq=2)  # a new assignment
    assert await _tick(T0 + 21 + EIGHT_H) == {"state": "active"}


async def test_one_hour_without_a_holder_turns_the_role_ending_for_eight_hours(bus: ReviewerBus,
                                                                              home: Home) -> None:
    """RT-6.70 step 5: a crown change ends no role; an hour with nobody holding it does, until 8 h after."""
    _record(_me())
    assert await _tick(T0) == {"state": "active"}
    assert await _tick(T0 + 10, holder="") == {"state": "active"}
    assert await _tick(T0 + 10 + reviewhost.HOUR_SEC - 1, holder="") == {"state": "active"}
    gone = T0 + 10 + reviewhost.HOUR_SEC
    assert await _tick(gone + 5, holder="") == {"state": "ending", "until": gone + EIGHT_H}
    assert await _tick(gone + 60) == {"state": "ending", "until": gone + EIGHT_H}  # a holder again: still ending
    assert await _tick(gone + EIGHT_H) is None  # at its until, whatever the record says
    assert await _tick(gone + EIGHT_H + 1) is None


async def test_a_holder_back_within_the_hour_keeps_the_role(bus: ReviewerBus, home: Home) -> None:
    _record(_me())
    await _tick(T0, holder="")
    assert await _tick(T0 + 3000, holder="crown2") == {"state": "active"}
    assert await _tick(T0 + 3000 + reviewhost.HOUR_SEC - 1, holder="") == {"state": "active"}


async def test_the_hour_counts_only_while_a_coordinator_surely_counts(bus: ReviewerBus, home: Home) -> None:
    _record(_me())
    home.sure = False
    await _tick(T0, holder="")
    assert await _tick(T0 + 2 * reviewhost.HOUR_SEC, holder="") == {"state": "active"}
    home.sure = True
    await _tick(T0 + 2 * reviewhost.HOUR_SEC + 1, holder="")
    assert await _tick(T0 + 3 * reviewhost.HOUR_SEC, holder="") == {"state": "active"}
    assert (await _tick(T0 + 3 * reviewhost.HOUR_SEC + 1, holder=""))["state"] == "ending"  # type: ignore[index]


async def test_the_hour_and_the_ending_are_kept_through_a_restart(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 steps 5 and 6: a host that restarts goes on with the hour it counted and the until it set."""
    _record(_me())
    await _tick(T0, holder="")
    reviewhost.reset()  # the server starts anew; the state file stays
    reviewhost.bind(bus)
    gone = T0 + reviewhost.HOUR_SEC
    assert await _tick(gone, holder="") == {"state": "ending", "until": gone + EIGHT_H}
    reviewhost.reset()
    reviewhost.bind(bus)
    assert await _tick(gone + 100) == {"state": "ending", "until": gone + EIGHT_H}


async def test_no_role_for_another_persons_agent_nor_while_wearing_the_crown(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 9: the host ignores a role while its own owner is not the home owner, and a reviewer that holds
    the crown leaves the list."""
    _record(_me())
    assert await _tick(T0, holder=ME) is None
    assert await _tick(T0 + 1) == {"state": "active"}
    bus.owners[ME] = OTHER
    assert await _tick(T0 + 2) is None


async def test_in_doubt_the_state_stays_and_an_until_still_ends_it(bus: ReviewerBus, home: Home) -> None:
    _record(_me("ending", until=T0 + 100))
    assert await _tick(T0) == {"state": "ending", "until": T0 + 100}
    bus.ground = None  # no own login record now
    assert await _tick(T0 + 50) == {"state": "ending", "until": T0 + 100}
    assert await _tick(T0 + 100) is None
    bus.ground = (bus.ground or ("home", OWNER))
    assert await _tick(T0 + 101, crownless=True) is None


# --- without a coordinator: the owner's wish at once -------------------------------------------------------

async def test_without_a_coordinator_the_owners_wish_takes_effect_at_once(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: in `ad-hoc` with designated reviewers the wish acts on the reviewer's own host, without any
    holder; the role outlasts the wish, and `want: end` ends it."""
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0, term=600)
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    assert await _tick(T0 + 10 * reviewhost.HOUR_SEC, holder="") == {"state": "active"}  # no hour rule, no wish
    _offer(ME, "reviewer", "end", iat=T0 + 20 * 3600, at=T0 + 20 * 3600, seq=2)
    end = T0 + 20 * 3600 + 5
    assert await _tick(end, holder="") == {"state": "ending", "until": end + EIGHT_H}
    _offer(ME, "reviewer", iat=end + 10, at=end + 10, seq=3)
    assert await _tick(end + 11, holder="") == {"state": "active"}


async def test_without_a_coordinator_only_a_sure_designated_and_the_owners_wish_count(bus: ReviewerBus,
                                                                                     home: Home) -> None:
    home.adhoc, home.reviewers = True, None
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") is None  # in doubt: nothing
    home.reviewers = pattern.NO_REVIEWERS
    assert await _tick(T0 + 2, holder="") is None
    home.reviewers = pattern.DESIGNATED
    _offer(ME, "reviewer", anchor=OTHER, iat=T0 + 3, at=T0 + 3, seq=2)  # not the home owner's wish
    assert await _tick(T0 + 4, holder="") is None
    _offer(ME, "reviewer", iat=T0 + 5, at=T0 + 5, seq=3)
    assert await _tick(T0 + 6, holder="") == {"state": "active"}
    home.reviewers = pattern.NO_REVIEWERS  # the switch: ending
    assert await _tick(T0 + 7, holder="") == {"state": "ending", "until": T0 + 7 + EIGHT_H}
    home.reviewers = pattern.DESIGNATED  # the same wish is not taken twice
    assert await _tick(T0 + 8, holder="") == {"state": "ending", "until": T0 + 7 + EIGHT_H}


async def test_a_role_from_a_wish_survives_a_restart_and_ends_when_a_coordinator_does_not_list_it(
        bus: ReviewerBus, home: Home) -> None:
    home.adhoc = True
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    reviewhost.reset()
    reviewhost.bind(bus)
    assert await _tick(T0 + 2, holder="") == {"state": "active"}
    home.adhoc = False  # "No coordinator" switched off: the record does not list it
    assert await _tick(T0 + 3) == {"state": "ending", "until": T0 + 3 + EIGHT_H}


# --- the presence -----------------------------------------------------------------------------------------

def test_the_presence_states_review_as_every_reader_takes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 6: the key `review`, read back by roles.decode_review; absent without a role and in a bye."""
    from test_natsbus import _unit_bus

    nb, _ = _unit_bus()
    assert "review" not in json.loads(nb._presence_body("online"))
    ending = {"state": "ending", "until": T0 + 100}
    monkeypatch.setattr(reviewhost, "stated", lambda *_a: ending)
    body = json.loads(nb._presence_body("online"))
    assert body["review"] == ending
    assert roles.decode_review(body["review"], T0, T0) == roles.Review("ending", T0 + 100)
    assert "review" not in json.loads(nb._presence_body("bye"))
    assert json.loads(encode_presence("online", review={"state": "active"}))["review"] == {"state": "active"}
