"""Steering roles at the reviewer's host (RT-6.70 steps 5 to 9, #1643): the role record that counts, the hour
without a holder, the switch only when sure, the owner's wish taken at once without a coordinator, the presence
echo `review`, and the state kept through a restart."""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_roleholder import OTHER, OWNER, T0, FakeBus, _offer, _view

from choirbus import lease, pattern, reviewhost, roleholder, roles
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
        self.adhoc, self.sure, self.reviewers, self.switched = False, True, pattern.DESIGNATED, 0
        monkeypatch.setattr(pattern, "switched_off", lambda role: self.switched if role == "reviewer" else 0)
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


async def test_an_ending_stamped_without_the_servers_time_is_lowered_once_it_is_known(bus: ReviewerBus,
                                                                                         home: Home) -> None:
    """RT-6.70 step 5: this host's clock 3 min ahead and "Reviewers: No" seen at the first tick after a long sleep,
    the server's time not known yet: the `until` and the cut's end, stamped by this host's clock, are lowered to
    8 h after the server's time once it is known, kept through a restart, and never raised."""
    _record(_me())
    assert await _tick(T0 + 180) == {"state": "active"}
    home.reviewers = pattern.NO_REVIEWERS
    bus.now = 0.0
    woke = T0 + 10 * 3600
    assert await _tick(woke + 180) == {"state": "ending", "until": woke + 180 + EIGHT_H}
    bus.now = float(woke + 5)
    assert await _tick(woke + 185) == {"state": "ending", "until": woke + 5 + EIGHT_H}
    reviewhost.reset()
    reviewhost.bind(bus)
    bus.now = float(woke + 100)
    assert await _tick(woke + 280) == {"state": "ending", "until": woke + 5 + EIGHT_H}
    assert reviewhost._kept is not None and reviewhost._kept.cut_until == woke + 5 + EIGHT_H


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


async def test_an_end_in_the_same_second_as_the_on_still_takes_effect(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: a wish is told apart by its `iat` and its `want`, so a double click (an `on`, then an `end` in
    the same second) ends the role."""
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0)
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    _offer(ME, "reviewer", "end", iat=T0, at=T0 + 1, seq=2)
    assert await _tick(T0 + 2, holder="") == {"state": "ending", "until": T0 + 2 + EIGHT_H}


async def test_a_state_file_without_the_wanted_word_reads_as_before(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: an older state file names only the wish's `iat`; it still reads, and that wish acts no
    second time."""
    path = reviewhost._path()
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"home=home\nstate=active\nsince={T0}\nby_wish=1\nwish_iat={T0}\n")
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0)
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    assert reviewhost._kept is not None and reviewhost._kept.since == T0


@pytest.mark.parametrize("content", [b"\xff\xfe\x00home=home\n", b"home=home\nstate=active\nsince=soon\n",
                                     b"home=elsewhere\nstate=active\nsince=5\n"],
                         ids=["not-utf-8", "garbled", "another-home"])
async def test_a_broken_or_foreign_state_file_reads_as_empty_and_is_overwritten(bus: ReviewerBus, home: Home,
                                                                              content: bytes) -> None:
    """RT-6.70 step 5: a state file that does not read (not UTF-8, a bad number, another home's) counts as empty, so
    the tick goes on and the next store writes a good one."""
    path = reviewhost._path()
    assert path is not None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    _record(_me())
    assert await _tick(T0) == {"state": "active"}
    assert "state=active" in path.read_text()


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


# --- the hour, the cut and the wish at their edges ---------------------------------------------------------

HOUR = reviewhost.HOUR_SEC


async def test_no_coordinator_in_between_starts_the_hour_anew(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 steps 5 and 7: while "No coordinator" counts nobody wears the crown, so an hour counted before it
    is dropped; back to a coordinator, the hour starts at the first tick without a holder."""
    _record(_me())
    await _tick(T0, holder="")
    home.adhoc = True
    await _tick(T0 + 60, holder="")
    home.adhoc = False
    assert await _tick(T0 + 3 * HOUR, holder="") == {"state": "active"}
    assert (await _tick(T0 + 4 * HOUR, holder=""))["state"] == "ending"  # type: ignore[index]


async def test_wearing_the_crown_starts_the_hour_anew(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 steps 5 and 9: while this agent wears the crown someone holds it, so the hour starts anew after."""
    _record(_me())
    await _tick(T0, holder="")
    assert await _tick(T0 + 60, holder=ME) is None
    assert await _tick(T0 + 2 * HOUR, holder="") == {"state": "active"}


async def test_in_doubt_the_hour_does_not_run_out(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 5: in doubt the hour neither starts nor ends; it runs out once `coordinator` surely counts."""
    _record(_me())
    await _tick(T0, holder="")
    home.sure = False
    assert await _tick(T0 + HOUR + 5, holder="") == {"state": "active"}
    home.sure = True
    assert (await _tick(T0 + HOUR + 6, holder=""))["state"] == "ending"  # type: ignore[index]


async def test_after_a_restart_the_hour_counts_from_no_earlier_than_the_record_that_counts(bus: ReviewerBus,
                                                                                         home: Home) -> None:
    """RT-6.70 step 5: a host down for hours, while the holder held and rewrote its record hourly, does not end
    the role at once: the record's server time shows someone held then, so the hour starts no earlier."""
    _record(_me())
    await _tick(T0, holder="")
    reviewhost.reset()
    reviewhost.bind(bus)
    _record(_me(), at=T0 + 3 * HOUR, seq=2)
    assert await _tick(T0 + 3 * HOUR + 10, holder="") == {"state": "active"}
    assert await _tick(T0 + 4 * HOUR - 1, holder="") == {"state": "active"}
    assert await _tick(T0 + 4 * HOUR, holder="") == {"state": "ending", "until": T0 + 4 * HOUR + EIGHT_H}


async def test_a_role_from_a_wish_stays_as_it_is_while_the_pattern_is_in_doubt(bus: ReviewerBus,
                                                                              home: Home) -> None:
    """RT-6.70 step 7: after a restart, before the pattern is read, a role taken from a wish neither ends nor
    uses up its wish; once "No coordinator" is read again it is still active."""
    home.adhoc = True
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    reviewhost.reset()
    reviewhost.bind(bus)
    home.adhoc, home.sure, home.reviewers = False, False, None  # the pattern not read yet
    assert await _tick(T0 + 2, holder="") == {"state": "active"}
    home.adhoc, home.reviewers = True, pattern.DESIGNATED
    assert await _tick(T0 + 3, holder="") == {"state": "active"}


async def test_an_entry_this_host_ended_stays_ended_while_the_record_is_missing(bus: ReviewerBus,
                                                                                home: Home) -> None:
    """RT-6.70 step 5: the cut of an entry is kept while no record is found (not read yet); the same entry read
    back later stays `ending`."""
    _record(_me())
    await _tick(T0, holder="")
    assert (await _tick(T0 + HOUR, holder=""))["state"] == "ending"  # type: ignore[index]
    kept = dict(roleholder._records)
    roleholder._records.clear()
    await _tick(T0 + HOUR + 10)
    roleholder._records.update(kept)
    assert (await _tick(T0 + HOUR + 20))["state"] == "ending"  # type: ignore[index]


async def test_a_wish_on_a_listed_role_ends_it_softly_when_a_coordinator_does_not_list_it(bus: ReviewerBus,
                                                                                        home: Home) -> None:
    """RT-6.70 step 7: a role the record listed and the owner then wished in "No coordinator" counts as taken
    from the wish: back to a coordinator whose record does not list it, it turns `ending`, not gone at once."""
    _record(_me())
    await _tick(T0)
    home.adhoc = True
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    home.adhoc = False
    _record(at=T0 + 5, seq=2)
    assert await _tick(T0 + 6) == {"state": "ending", "until": T0 + 6 + EIGHT_H}


async def test_a_role_this_host_ended_comes_back_by_a_new_assignment(bus: ReviewerBus, home: Home,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 steps 4 and 5, both sides: the hour without a holder ends the role on the reviewer's host; a new
    holder adopts the record as it stands (the same `since`: still ended there), and its `on` sets a new `since`,
    so the reviewer's host is `active` again."""
    from test_roleholder import FakeBus

    _record(_me())
    await _tick(T0, holder="")
    gone = T0 + HOUR
    assert (await _tick(gone, holder=""))["state"] == "ending"  # type: ignore[index]
    holder = FakeBus(me="crown2", owners={ME: OWNER, "crown1": OWNER})
    roleholder.bind(holder)
    await roleholder.hold(_view(me="crown2", holder="crown2", candidates=("crown2",)), gone + 60)
    assert roleholder.reviewers() == (_me(),)
    roleholder.offer_record("crown2", holder.written[-1], gone + 60, 1)
    roleholder.bind(bus)
    assert (await _tick(gone + 65, holder="crown2"))["state"] == "ending"  # type: ignore[index]
    roleholder.bind(holder)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", _view(me="crown2", holder="crown2",
                                                                                  candidates=("crown2",))))
    assert roleholder.assign(ME, "on", gone + 70) == ""
    await roleholder.flush(gone + 70)
    assert roleholder.reviewers() == (roles.Reviewer(ME, gone + 70, "active"),)
    roleholder.offer_record("crown2", holder.written[-1], gone + 70, 2)
    roleholder.bind(bus)
    assert await _tick(gone + 80, holder="crown2") == {"state": "active"}


async def test_the_owners_end_without_a_coordinator_outlasts_the_switch_back(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: the owner's `want: end` for a listed role while "No coordinator" counts is the owner's last
    word: back to a coordinator whose old record still lists the role `active`, it stays `ending`, never active."""
    _record(_me())
    assert await _tick(T0) == {"state": "active"}
    home.adhoc = True
    _offer(ME, "reviewer", want="end")
    assert await _tick(T0 + 1, holder="") == {"state": "ending", "until": T0 + 1 + EIGHT_H}
    home.adhoc = False
    assert await _tick(T0 + 5) == {"state": "ending", "until": T0 + 1 + EIGHT_H}


async def test_a_wished_listed_role_the_switch_ended_does_not_come_back_with_the_record(bus: ReviewerBus,
                                                                                         home: Home) -> None:
    """RT-6.70 steps 7 and 8: a listed role the owner wished as well, ended by "Designated Reviewers: No" while
    "No coordinator" counts and past its 8 h, stays ended when a coordinator returns with the old record."""
    _record(_me())
    assert await _tick(T0) == {"state": "active"}
    home.adhoc = True
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    home.reviewers = pattern.NO_REVIEWERS
    assert (await _tick(T0 + 2, holder=""))["state"] == "ending"  # type: ignore[index]
    assert await _tick(T0 + 3 + EIGHT_H, holder="") is None
    home.adhoc, home.reviewers = False, pattern.DESIGNATED
    assert await _tick(T0 + 4 + EIGHT_H) is None


async def test_an_owners_on_after_a_cut_ends_softly_when_a_coordinator_returns(bus: ReviewerBus,
                                                                             home: Home) -> None:
    """RT-6.70 steps 5 and 7: the hour without a holder ended the entry here; the owner's later `on` without a
    coordinator is the last word, so back to a coordinator whose old record lists the entry the role is not gone
    at once: it turns `ending`, 8 h on, as a role taken from a wish."""
    _record(_me())
    await _tick(T0, holder="")
    assert (await _tick(T0 + HOUR, holder=""))["state"] == "ending"  # type: ignore[index]
    late = T0 + HOUR + EIGHT_H + 10
    assert await _tick(late, holder="") is None
    home.adhoc = True
    _offer(ME, "reviewer", iat=late, at=late, term=EIGHT_H)
    assert await _tick(late + 1, holder="") == {"state": "active"}
    home.adhoc = False
    assert await _tick(late + 5) == {"state": "ending", "until": late + 5 + EIGHT_H}


async def test_a_coordinator_back_assigns_a_role_from_a_wish_anew(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: a role taken from a wish turns ending when a coordinator is back; the holder may assign it
    anew, and its new entry counts at the first tick."""
    home.adhoc = True
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    home.adhoc = False
    assert (await _tick(T0 + 5))["state"] == "ending"
    _record(_me(since=T0 + 60), at=T0 + 60)
    assert await _tick(T0 + 61) == {"state": "active"}


async def test_an_assignment_before_the_first_tick_with_a_coordinator_counts(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: the holder assigns a role from a wish anew before this host's first tick with a coordinator."""
    home.adhoc = True
    _offer(ME, "reviewer")
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    home.adhoc = False
    _record(_me(since=T0 + 60), at=T0 + 60)
    assert await _tick(T0 + 61) == {"state": "active"}


async def test_a_listed_role_wished_as_well_is_assigned_anew(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 step 7: a listed role the owner wished as well ends softly with a coordinator back, and a new
    assignment makes it active again."""
    _record(_me())
    await _tick(T0)
    home.adhoc = True
    _offer(ME, "reviewer")
    await _tick(T0 + 1, holder="")
    home.adhoc = False
    assert (await _tick(T0 + 5))["state"] == "ending"
    _record(_me(since=T0 + 60), at=T0 + 60)
    assert await _tick(T0 + 61) == {"state": "active"}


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


# --- an end wish that ran out while the host was away (RT-6.70 step 7) --------------------------------------

async def test_an_owners_end_that_ran_out_while_the_host_was_away_still_ends_the_role(bus: ReviewerBus,
                                                                                      home: Home) -> None:
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0, term=600)
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    _offer(ME, "reviewer", "end", iat=T0 + 100, at=T0 + 100, seq=2, term=600)  # until T0 + 700
    assert await _tick(T0 + 800, holder="") == {"state": "ending", "until": T0 + 800 + EIGHT_H}


async def test_an_owners_end_older_than_a_newer_assignment_does_not_cut_it(bus: ReviewerBus, home: Home) -> None:
    _offer(ME, "reviewer", "end", iat=T0, at=T0, term=600)            # until T0 + 600
    _record(_me(since=T0 + 1000), at=T0 + 1000)                       # the holder assigns it later
    assert await _tick(T0 + 1001) == {"state": "active"}
    home.adhoc = True                                                 # "Designated Coordinator: No"
    assert await _tick(T0 + 1100, holder="") == {"state": "active"}


async def test_an_on_wish_past_its_until_starts_no_role(bus: ReviewerBus, home: Home) -> None:
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0, term=600)
    assert await _tick(T0 + 700, holder="") is None


# --- an old `on` wish does not act again (RT-6.70 steps 7 and 8) --------------------------------------------

async def test_a_wish_the_coordinator_carried_out_and_ended_is_not_taken_again_without_one(bus: ReviewerBus,
                                                                                          home: Home) -> None:
    _offer(ME, "reviewer", iat=T0, at=T0, term=EIGHT_H)
    _record(_me(since=T0 + 10), at=T0 + 10, seq=1)                    # the holder assigns it
    assert await _tick(T0 + 11) == {"state": "active"}
    _record(_me("ending", since=T0 + 10, until=T0 + 200), at=T0 + 20, seq=2)   # and ends it
    assert (await _tick(T0 + 21))["state"] == "ending"  # type: ignore[index]
    assert await _tick(T0 + 200) is None
    home.adhoc = True                                                 # "Designated Coordinator: No"
    assert await _tick(T0 + 300, holder="") is None


async def test_a_wish_made_while_the_role_was_ending_acts_once_the_home_has_no_coordinator(bus: ReviewerBus,
                                                                                         home: Home) -> None:
    """Only a wish from before the role's start is marked as acted on when the role ends: the owner's new click
    while it was `ending` is the owner's new word (RT-6.70 step 7)."""
    _offer(ME, "reviewer", iat=T0, at=T0, term=EIGHT_H)
    _record(_me(since=T0 + 10), at=T0 + 10, seq=1)                    # the holder assigns it
    assert await _tick(T0 + 11) == {"state": "active"}
    _record(_me("ending", since=T0 + 10, until=T0 + 200), at=T0 + 20, seq=2)   # and ends it
    assert (await _tick(T0 + 21))["state"] == "ending"  # type: ignore[index]
    _offer(ME, "reviewer", iat=T0 + 100, at=T0 + 100, seq=2, term=EIGHT_H)    # the owner wants it again
    assert (await _tick(T0 + 101))["state"] == "ending"  # type: ignore[index]
    assert await _tick(T0 + 200) is None
    home.adhoc = True                                                 # "Designated Coordinator: No"
    assert await _tick(T0 + 300, holder="") == {"state": "active"}


async def test_a_wish_the_record_lists_done_is_not_taken_again_without_a_coordinator(bus: ReviewerBus,
                                                                                    home: Home) -> None:
    _offer(ME, "reviewer", iat=T0, at=T0, term=EIGHT_H)
    done = roles.Outcome(ME, "reviewer", T0, "done")
    roleholder.offer_record("crown1", roles.encode_role_record([], [done]), T0 + 10, 1)
    home.adhoc = True
    assert await _tick(T0 + 20, holder="") is None


async def test_reviewers_no_after_an_open_wish_lapses_it(bus: ReviewerBus, home: Home) -> None:
    """"Designated Reviewers: No" and Yes again within the wish's 8 h: the wish written before does not act."""
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0, term=EIGHT_H)               # wished while Yes, host not ticked yet
    home.reviewers, home.switched = pattern.NO_REVIEWERS, T0 + 1
    assert await _tick(T0 + 1, holder="") is None
    home.reviewers, home.switched = pattern.DESIGNATED, T0 + 2
    assert await _tick(T0 + 3, holder="") is None
    _offer(ME, "reviewer", iat=T0 + 4, at=T0 + 4, seq=2, term=EIGHT_H)  # a new click counts
    assert await _tick(T0 + 5, holder="") == {"state": "active"}


async def test_a_wish_lapsing_after_it_became_a_role_ends_no_role(bus: ReviewerBus, home: Home) -> None:
    """A running role taken from a wish stays when that wish lapses later (step 8); a switch record signed anew
    with the same value (#1768) lapses nothing at all (test_pattern)."""
    home.adhoc = True
    _offer(ME, "reviewer", iat=T0, at=T0, term=EIGHT_H)
    assert await _tick(T0 + 1, holder="") == {"state": "active"}
    home.switched = T0 + 50
    assert await _tick(T0 + 60, holder="") == {"state": "active"}



async def test_a_reviewer_whose_clock_runs_ahead_echoes_an_ending_every_reader_keeps(bus: ReviewerBus,
                                                                                    home: Home) -> None:
    """RT-6.70 step 5: the echo's `until` is held to 8 h after its presence's server time, so it is stamped by
    the server's clock where this host's runs ahead."""
    home.adhoc = True
    bus.now = float(T0)
    local = T0 + 120
    _offer(ME, "reviewer", iat=T0, at=T0)
    await _tick(local, holder="")
    _offer(ME, "reviewer", "end", iat=T0 + 1, at=T0 + 1, seq=2)
    bus.now = float(T0 + 1)
    echo = await _tick(local + 1, holder="")
    assert echo == {"state": "ending", "until": T0 + 1 + EIGHT_H}
    assert not isinstance(roles.decode_review(echo, T0 + 1, T0 + 1), roles.Refused)


async def test_the_switchs_cut_is_stamped_by_the_servers_clock_too(bus: ReviewerBus, home: Home) -> None:
    """RT-6.70 steps 5 and 8: an entry this host cuts on a sure `none` ends 8 h after the server's time where
    this host's clock runs ahead."""
    _record(_me())
    assert await _tick(T0) == {"state": "active"}
    bus.now = float(T0 + 10)
    home.reviewers = pattern.NO_REVIEWERS
    assert await _tick(T0 + 130) == {"state": "ending", "until": T0 + 10 + EIGHT_H}


async def test_a_role_ended_by_this_agents_own_crown_marks_no_wish_as_acted_on(bus: ReviewerBus,
                                                                              home: Home) -> None:
    """RT-6.70 steps 7 and 9: the role ends because this agent took the crown, not by the owner's word, so the
    owner's valid wish from before it is not marked acted on: without a coordinator it still takes effect."""
    _offer(ME, "reviewer", iat=T0 - 100, at=T0 - 100, term=EIGHT_H)
    _record(_me(since=T0 - 50))
    assert await _tick(T0) == {"state": "active"}
    assert await _tick(T0 + 10, holder=ME) is None          # it wears the crown: no reviewer role
    home.adhoc = True
    assert await _tick(T0 + 20, holder="") == {"state": "active"}


async def test_after_a_long_sleep_the_switchs_ending_runs_eight_hours_from_waking(bus: ReviewerBus,
                                                                                  home: Home) -> None:
    """RT-6.70 steps 5 and 8: a laptop with an active role sleeps 10 h while "Designated Reviewers: Yes" lapses;
    the first tick after waking turns the role `ending` for about 8 h, not ended at once by a stale stamp."""
    _record(_me())
    bus.now = bus.newest = float(T0)
    assert await _tick(T0) == {"state": "active"}
    woke = T0 + 10 * 3600
    bus.now = 0.0                     # the server's clock not known again until the next own echo
    home.reviewers = pattern.NO_REVIEWERS
    assert await _tick(woke) == {"state": "ending", "until": woke + EIGHT_H}


async def test_an_end_the_coordinator_carried_out_while_the_host_slept_ends_the_role(bus: ReviewerBus,
                                                                                     home: Home) -> None:
    """RT-6.70 step 7: the host sleeps with an active role, the owner wishes the end, the coordinator carries it out
    (outcome `done`, the entry `ending`), then "Designated Coordinator: No": the woken host turns the role `ending`,
    since only an `on` the record lists `done` acts no second time."""
    _record(_me(since=T0), at=T0, seq=1)
    assert await _tick(T0 + 1) == {"state": "active"}
    _offer(ME, "reviewer", "end", iat=T0 + 100, at=T0 + 100, term=EIGHT_H)
    roleholder.offer_record("crown1", roles.encode_role_record(
        [_me("ending", since=T0, until=T0 + 200 + EIGHT_H)],
        [roles.Outcome(ME, "reviewer", T0 + 100, "done")]), T0 + 200, 2)
    home.adhoc = True
    assert await _tick(T0 + 300, holder="") == {"state": "ending", "until": T0 + 300 + EIGHT_H}
    assert await _tick(T0 + 400, holder="") == {"state": "ending", "until": T0 + 300 + EIGHT_H}


async def test_an_old_end_the_coordinator_carried_out_cuts_no_newer_assignment(bus: ReviewerBus,
                                                                               home: Home) -> None:
    """RT-6.70 step 7: an end from before the running role's start acts not, carried out or not."""
    _offer(ME, "reviewer", "end", iat=T0 + 100, at=T0 + 100, term=EIGHT_H)
    roleholder.offer_record("crown1", roles.encode_role_record(
        [_me(since=T0 + 150)], [roles.Outcome(ME, "reviewer", T0 + 100, "done")]), T0 + 200, 2)
    assert await _tick(T0 + 210) == {"state": "active"}
    home.adhoc = True
    assert await _tick(T0 + 300, holder="") == {"state": "active"}
