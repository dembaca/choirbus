"""The host reads and shows a home's pattern record (ADR-026 point 3, #807): what `offer` keeps, what `current` lets
count, the start's bounded wait (`ready`) and `bus_info.pattern`. A row per row of the scenario's error table for the
record, the carrier, the host's check, the session's own login record and the wait, and beside them another owner's
host, a replayed older record, `iat` in the future and an attestation without `home_owner`. Nothing routes by the
record but the crown (test_pattern_crown.py): `bus_info.pattern.effect` says which."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from test_pinning import BOB_PC, DAY, NOW, OWN, _pin, _state, _times
from unsigned_world import ALICE, BOB, HOME, signed

from choirbus import follow, natsbus, pattern, pinning, server, trust
from choirbus.natsbus import Attestation

AT = NOW + 120
OWN_ATT = Attestation(owner_anchor=ALICE, owner_name=ALICE, trusted=(), cut=False, exp=NOW + DAY, home=HOME,
                      home_owner=ALICE)


def rec(kind: str = "ad-hoc", at: int = 0, **kw: Any) -> dict[str, Any]:
    """Alice's pattern for her home, made `at` seconds after NOW."""
    return {"v": 1, "kind": "pattern", "signer": ALICE, "signer_key": "", "home": HOME, "pattern": kind,
            "partners": "none", "until": NOW + at + 30 * DAY, **_times(NOW + at)} | kw


@pytest.fixture(autouse=True)
def alices_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Alice's host: her pin, her session's own attestation, the carrier read to its end."""
    follow.reset()
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(ALICE, OWN)))
    pattern.bind(lambda: OWN_ATT)
    follow.delivered(0, first=True)
    yield
    follow.reset()


def offer(raw: bytes, sender: str = ALICE, now: int = AT, written: float = 0.0) -> bool:
    return pattern.offer(raw, now, sender=sender, written=written)


def counts(now: int = AT) -> tuple[str, str]:
    """The pattern that counts now and why; `coordinator` with a why when none does."""
    got, why = pattern.current(now)
    return (got.pattern if got is not None else "coordinator"), why


def test_the_owner_s_record_counts_on_her_own_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pattern.time, "time", lambda: float(AT))  # the carrier's handler judges by the clock
    assert offer(signed(rec())) is True
    assert counts() == ("ad-hoc", "")
    assert natsbus._take_trust_object(signed(rec("coordinator", 1)), ALICE) is True  # the carrier hands it here
    assert counts() == ("coordinator", "")


# --- step 1: the record ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("bad", [rec(extra=1), rec(until=NOW + 91 * DAY), rec("anarchy")],
                         ids=["off-the-schema", "term-over-90-days", "unknown-pattern"])
def test_step1_a_record_off_the_schema_is_refused_and_nothing_is_kept(bad: dict[str, Any]) -> None:
    assert offer(signed(bad)) is False  # no pattern at all: the carrier drops it
    assert pattern._kept == {} and counts()[0] == "coordinator"


# --- step 3: the carrier --------------------------------------------------------------------------------------

def test_step3_a_record_held_back_leaves_the_held_one_until_its_term() -> None:
    offer(signed(rec()))
    assert counts(NOW + 29 * DAY) == ("ad-hoc", "")
    assert counts(NOW + 30 * DAY) == ("coordinator", f"the pattern record for ~{HOME} ran out")


def test_step3_with_none_held_the_host_is_coordinator() -> None:
    assert counts() == ("coordinator", f"no pattern record of this host's owner for ~{HOME}")


# --- step 4: what a server keeps ------------------------------------------------------------------------------

def test_step4_a_key_this_host_does_not_pin_on_the_owner_s_subject_suspends_the_home(
        caplog: pytest.LogCaptureFixture) -> None:
    offer(signed(rec()))
    caplog.set_level(logging.INFO, "choirbus.pattern")
    caplog.clear()
    unpinned = signed(rec("coordinator", 1), BOB_PC)  # Alice's anchor, a credential this host does not pin
    assert offer(unpinned) is True and offer(unpinned) is True
    assert [r.getMessage() for r in caplog.records if "refused" in r.getMessage()] == [
        f"pattern: a record of this host's owner for ~{HOME} refused: signer-key"]  # once, the rule only
    assert counts()[1].startswith("suspended:")
    assert set(pattern._kept) == {HOME}  # the record held stays, and counts again once a newer one verifies
    offer(signed(rec("ad-hoc", 2)))
    assert counts() == ("ad-hoc", "")


def test_step4_on_another_subject_the_same_suspends_nothing() -> None:
    offer(signed(rec()))
    assert offer(signed(rec("coordinator", 1), BOB_PC), sender=BOB) is True
    assert pattern._suspended == {} and counts() == ("ad-hoc", "")


def test_step4_anyone_but_the_owner_is_dropped_silently(caplog: pytest.LogCaptureFixture) -> None:
    offer(signed(rec()))
    caplog.set_level(logging.INFO, "choirbus.pattern")
    caplog.clear()
    assert offer(signed(rec("coordinator", 1, signer=BOB), BOB_PC), sender=BOB) is True
    assert caplog.records == [] and pattern._suspended == {} and counts() == ("ad-hoc", "")


def test_step4_iat_in_the_future_is_refused_and_logged_once(caplog: pytest.LogCaptureFixture) -> None:
    offer(signed(rec()))
    caplog.set_level(logging.INFO, "choirbus.pattern")
    caplog.clear()
    future = signed(rec("coordinator", 3600))
    assert offer(future) is True and offer(future) is True
    assert [r.getMessage() for r in caplog.records] == [
        f"pattern: a record of this host's owner for ~{HOME} refused: iat-future"]
    assert pattern._suspended == {} and counts() == ("ad-hoc", "")


def test_step4_an_older_record_replayed_changes_nothing() -> None:
    newer, older = signed(rec("ad-hoc", 10)), signed(rec("coordinator"))
    offer(newer)
    assert offer(older) is True
    got = pattern.current(AT)[0]
    assert got is not None and (got.pattern, got.iat) == ("ad-hoc", NOW + 10)
    assert offer(newer) is True and set(pattern._kept) == {HOME}


def test_step4_of_two_in_the_same_second_coordinator_replaces_ad_hoc_once(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, "choirbus.pattern")
    offer(signed(rec()))
    for _ in range(3):  # each delivery again: the pair settles on coordinator, with one line for the change
        offer(signed(rec("coordinator")))
        offer(signed(rec(partners="allowed")))
    assert counts() == ("coordinator", "")
    assert len([r for r in caplog.records if "kept" in r.getMessage()]) == 2


def test_step4_of_two_in_the_same_second_the_held_one_stays(caplog: pytest.LogCaptureFixture) -> None:
    """Held `coordinator`: neither an `ad-hoc` nor another `coordinator` of the same second replaces it."""
    caplog.set_level(logging.INFO, "choirbus.pattern")
    offer(signed(rec("coordinator")))
    held = pattern._kept[HOME].digest
    for _ in range(3):
        offer(signed(rec()))
        offer(signed(rec("coordinator", partners="allowed")))
    assert pattern._kept[HOME].digest == held and counts() == ("coordinator", "")
    assert len([r for r in caplog.records if "kept" in r.getMessage()]) == 1


@pytest.mark.parametrize("first", [0, 1])
def test_step4_of_the_same_second_and_pattern_partners_none_wins_in_either_order(first: int) -> None:
    pair = [signed(rec(partners="allowed")), signed(rec(partners="none"))]
    offer(pair[first])
    offer(pair[1 - first])
    assert pattern._kept[HOME].obj["partners"] == "none"


@pytest.mark.parametrize("first", [0, 1])
def test_step4_of_the_same_second_pattern_and_partners_reviewers_none_wins_in_either_order(first: int) -> None:
    """RT-6.70 step 8 (#1643): a record without `reviewers` goes before one with `designated` of the same second."""
    pair = [signed(rec("coordinator", reviewers="designated")), signed(rec("coordinator"))]
    offer(pair[first])
    offer(pair[1 - first])
    assert "reviewers" not in pattern._kept[HOME].obj
    assert pattern.reviewers_state(AT) == "none"


def test_the_record_that_counts_says_whether_it_designates_reviewers() -> None:
    """RT-6.70 step 8: `Record.reviewers` and `reviewers_state` for the record that counts: a sure "none" without
    the key and without a record, "designated" with it, None in doubt."""
    assert pattern.reviewers_state(AT) == "none"  # the carrier read to its end, no record kept: surely none
    offer(signed(rec("coordinator")))
    got = pattern.current(AT)[0]
    assert got is not None and got.reviewers is False and pattern.reviewers_state(AT) == "none"
    offer(signed(rec("coordinator", 5, reviewers="designated")))
    got = pattern.current(AT)[0]
    assert got is not None and got.reviewers is True and pattern.reviewers_state(AT) == "designated"
    assert pattern.reviewers_state(NOW + 5 + 30 * DAY) == "none"  # the record ran out: surely none
    pattern.bind(lambda: replace(OWN_ATT, home_owner=""))
    assert pattern.reviewers_state(AT) is None


def test_a_switch_off_notes_its_messages_server_time_per_role_and_a_re_sign_moves_nothing() -> None:
    """RT-6.70 step 8 (#1643): an owner's open `on` wish lapses only when the switch for its role was off after
    it; `switched_off` is the server's time of the message that brought that record in force. Renew, a passkey
    removed or only the other switch changed move nothing."""
    assert pattern.switched_off("reviewer") == pattern.switched_off("crown") == 0
    offer(signed(rec("coordinator", 5, reviewers="designated")), written=AT + 1)   # Reviewers Yes: nothing off
    offer(signed(rec("coordinator", 6, reviewers="designated")), written=AT + 2)   # Renew
    assert pattern.switched_off("reviewer") == pattern.switched_off("crown") == 0
    offer(signed(rec("coordinator", 7)), written=AT + 3)                           # Reviewers No
    assert (pattern.switched_off("reviewer"), pattern.switched_off("crown")) == (AT + 3, 0)
    offer(signed(rec("ad-hoc", 8)), written=AT + 4)                                # Coordinator No only
    offer(signed(rec("ad-hoc", 9)), written=AT + 5)                                # signed anew (#1768)
    assert (pattern.switched_off("reviewer"), pattern.switched_off("crown")) == (AT + 3, AT + 4)
    pattern.bind(lambda: replace(OWN_ATT, home_owner=""))
    assert pattern.switched_off("reviewer") == 0


def test_a_switch_off_seen_stays_known_while_the_host_is_in_doubt() -> None:
    """RT-6.70 step 8 (#1643): "Coordinator: No" and "Yes" again lapse the open crown wish; a host that reconnects
    and has not read the carrier to its end yet still knows that switch, so the wish does not count again. Only
    a record of the home's owner, by the session's own login record, counts."""
    offer(signed(rec("ad-hoc", 5)), written=AT + 1)
    offer(signed(rec("coordinator", 6)), written=AT + 2)
    assert pattern.switched_off("crown") == AT + 1
    follow.reset()                                        # reconnected: the carrier not read to its end
    assert pattern._sure_ground() is None
    assert pattern.switched_off("crown") == AT + 1
    pattern.bind(lambda: None)                            # no own login record: no home known
    assert pattern.switched_off("crown") == 0
    pattern.bind(lambda: replace(OWN_ATT, home_owner="someone-else"))
    assert pattern.switched_off("crown") == 0


def test_a_first_record_read_at_the_start_is_no_switch_this_host_saw() -> None:
    """RT-6.70 step 8, a known limit: a host that did not see the "No" (a restart) lets the wish count until it
    expires; a record that comes live with none before switches off from today's coordinator."""
    follow.reset()
    offer(signed(rec("ad-hoc", 5)), written=AT + 1)       # the replay at the start, the carrier not read to its end
    follow.delivered(0, first=True)
    assert pattern.switched_off("crown") == 0
    offer(signed(rec("coordinator", 6)), written=AT + 2)
    offer(signed(rec("ad-hoc", 7)), written=AT + 3)
    assert pattern.switched_off("crown") == AT + 3
    pattern.reset()
    pattern.bind(lambda: OWN_ATT)
    offer(signed(rec("ad-hoc", 8)), written=AT + 4)       # live, none kept before: off from today's coordinator
    assert pattern.switched_off("crown") == AT + 4


def test_reviewers_on_a_host_of_another_owner_are_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.70 step 8 (#1643): Bob's host in Alice's home pins only Bob, so it never holds Alice's record; its
    "none" would not be sure, so reviewers_state is None there, also with a record of its own owner kept."""
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(BOB, BOB_PC)))
    pattern.bind(lambda: replace(OWN_ATT, owner_anchor=BOB, owner_name=BOB))
    assert pattern.reviewers_state(AT) is None  # no record kept: no sure "none" there
    assert offer(signed(rec("coordinator", signer=BOB, reviewers="designated"), BOB_PC), sender=BOB) is True
    assert set(pattern._kept) == {HOME}
    assert pattern.reviewers_state(AT) is None  # its own owner's record, not the home owner's


def test_reviewers_right_after_the_start_are_not_known() -> None:
    """RT-6.70 step 8 (#1643): before the trust carrier is read to its end the host does not know; not "none"."""
    follow.reset()
    assert pattern.reviewers_state(AT) is None
    follow.delivered(2, first=True)  # still reading
    assert pattern.reviewers_state(AT) is None
    follow.delivered(0)
    assert pattern.reviewers_state(AT) == "none"


def test_reviewers_after_a_lost_connection_are_not_known() -> None:
    """RT-6.70 step 8 (#1643): a lost connection makes the reviewers unknown, never "none", until the replay is
    through; without the session's own login record, too."""
    follow.reset()
    _a_replay_proved()
    offer(signed(rec("coordinator", reviewers="designated")))
    assert pattern.reviewers_state(AT) == "designated"
    follow.lost()  # the carrier is set back
    assert pattern.reviewers_state(AT) is None
    follow.delivered(1, first=True)
    follow.delivered(0)
    assert pattern.reviewers_state(AT) == "designated"
    pattern.bind(lambda: None)  # NatsBus._pattern_attestation while the connection is lost
    assert pattern.reviewers_state(AT) is None


@pytest.mark.parametrize("first", [0, 1])
def test_step4_of_the_same_second_pattern_and_partners_the_lower_digest_wins_in_either_order(
        first: int, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, "choirbus.pattern")
    pair = [signed(rec(until=NOW + 20 * DAY)), signed(rec(until=NOW + 21 * DAY))]
    lowest = min(_digest(raw) for raw in pair)
    for _ in range(3):  # each delivery again: one line per change, no more
        offer(pair[first])
        offer(pair[1 - first])
    assert pattern._kept[HOME].digest == lowest
    assert len([r for r in caplog.records if "kept" in r.getMessage()]) <= 2


def _digest(raw: bytes) -> str:
    return pinning.parse_envelope(raw).digest


def test_step4_the_owner_s_record_on_a_member_s_subject_is_dropped(caplog: pytest.LogCaptureFixture) -> None:
    """A pattern counts only on its signer's own subject: Alice's validly signed record re-sent on Bob's is dropped
    without a word, also when nothing is held yet."""
    caplog.set_level(logging.INFO, "choirbus.pattern")
    assert offer(signed(rec()), sender=BOB) is True
    assert offer(signed(rec()), sender="") is True  # a subject that names no anchor
    assert pattern._kept == {} and pattern._suspended == {} and caplog.records == []
    assert counts() == ("coordinator", f"no pattern record of this host's owner for ~{HOME}")


def test_step4_a_host_of_another_owner_drops_it_silently(monkeypatch: pytest.MonkeyPatch,
                                                        caplog: pytest.LogCaptureFixture) -> None:
    """Bob's host in Alice's home: it pins Bob, its own attestation names Bob as its owner."""
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(BOB, BOB_PC)))
    pattern.bind(lambda: replace(OWN_ATT, owner_anchor=BOB, owner_name=BOB))
    caplog.set_level(logging.INFO, "choirbus.pattern")
    caplog.clear()
    assert offer(signed(rec())) is True and offer(signed(rec(), BOB_PC)) is True
    assert caplog.records == [] and pattern._kept == {} and pattern._suspended == {}
    assert counts()[0] == "coordinator"


def test_step4_a_member_s_validly_signed_record_does_not_count_on_his_own_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bob, a member of Alice's home, signs a pattern for it on his own subject with his own pinned key: his host
    keeps it, but his own attestation names Alice as the home's owner, so it does not count."""
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(BOB, BOB_PC)))
    pattern.bind(lambda: replace(OWN_ATT, owner_anchor=BOB, owner_name=BOB))
    assert offer(signed(rec(signer=BOB), BOB_PC), sender=BOB) is True and set(pattern._kept) == {HOME}
    assert counts() == ("coordinator", f"its signer is not the owner of ~{HOME} by this session's login record")


def test_step4_the_homes_kept_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pattern, "HOMES_MAX", 2)
    for n, home in enumerate(("a-home", "b-home", "c-home")):
        offer(signed(rec(at=n, home=home)))
    assert set(pattern._kept) == {"b-home", "c-home"}


# --- step 5: the check at every use ---------------------------------------------------------------------------

@pytest.mark.parametrize(("att", "why"), [
    (replace(OWN_ATT, home="other-home"), "no pattern record of this host's owner for ~other-home"),
    (replace(OWN_ATT, home_owner=""), f"the login service names no owner of ~{HOME}"),
    (replace(OWN_ATT, home=None), "this session's own login record names no home now"),
    (None, "this session has no login record of its own now (the connection is lost, or it backs no home)"),
    (replace(OWN_ATT, home_owner=BOB), f"its signer is not the owner of ~{HOME} by this session's login record"),
    (replace(OWN_ATT, owner_anchor=BOB), f"its signer is not the owner of ~{HOME} by this session's login record"),
], ids=["another-home", "no-home-owner", "no-home-word", "no-attestation", "owner-handed-over", "another-owner"])
def test_step5_the_session_s_own_login_record_decides(att: Attestation | None, why: str) -> None:
    offer(signed(rec()))
    pattern.bind(lambda: att)
    assert counts() == ("coordinator", why)


def test_step5_pins_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch) -> None:
    offer(signed(rec()))
    monkeypatch.setattr(trust, "load", lambda: replace(_state(_pin(ALICE, OWN)), problem="unreadable"))
    assert counts() == ("coordinator", "the pins cannot be used (unreadable)")
    monkeypatch.setattr(trust, "load", trust.State)
    assert counts() == ("coordinator", "this host has no pinned key")


def test_step5_a_record_that_no_longer_verifies(monkeypatch: pytest.MonkeyPatch) -> None:
    offer(signed(rec()))
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(ALICE, OWN, until=AT - 1)))
    assert counts()[1].startswith(f"the pattern record for ~{HOME} no longer verifies")


def test_step5_the_carrier_not_read_to_its_end() -> None:
    follow.reset()
    offer(signed(rec()))
    assert counts() == ("coordinator", "the trust carrier has delivered nothing since this server's start")
    follow.delivered(3, first=True)
    assert counts() == ("coordinator", "the trust carrier has not been read to its end yet")
    follow.delivered(0)
    assert counts() == ("ad-hoc", "")
    follow.carrier(False)
    assert counts() == ("coordinator", "the login service gives this session no trust objects now")


def test_step5_a_suspended_home() -> None:
    offer(signed(rec()))
    pattern._suspended[HOME] = (NOW + 1, "signer-key")
    assert counts()[1] == f"suspended: a newer pattern record for ~{HOME} could not be judged here (signer-key)"


# --- step 5a: the bounded wait --------------------------------------------------------------------------------

def test_step5a_the_wait_ends_30_seconds_after_the_opening() -> None:
    follow.reset()
    assert pattern.ready(100.0) is False  # not opened yet
    pattern.opened(100.0)
    assert pattern.ready(129.9) is False
    assert pattern.ready(130.0) is True
    assert pattern.ready(130.5) is True  # over stays over on this connection


def _a_replay_proved() -> None:
    """The order operation produces: the first login reads the carrier, a loss, and the next login's consumer made
    anew delivers its sequence 1 (NatsBus._on_trust_msg calls follow.replayed) through to pending 0."""
    pattern.opened(100.0)
    follow.delivered(0, first=True)
    follow.lost()  # NatsBus._before_login after a loss: no replay proved yet, the carrier stays read
    pattern.opened(200.0)
    follow.replayed()
    follow.delivered(1, first=True)
    follow.delivered(0)
    assert pattern.ready(200.0) is True


def test_step5a_a_drop_after_a_replay_proved_waits_anew_until_the_replay_ends() -> None:
    """ADR-026 point 3: the 30 s run from the moment *the connection* opened the trust consumer, anew once a loss
    interrupted the reading and a replay is sure to come."""
    follow.reset()
    _a_replay_proved()
    follow.lost()  # now the carrier is set back
    pattern.opened(300.0)  # the new connection's trust subscribe
    assert pattern.ready(301.0) is False
    follow.delivered(3, first=True)
    assert pattern.ready(302.0) is False
    follow.delivered(0)  # the replay's end on the new connection
    assert pattern.ready(302.0) is True


def test_step5a_the_wait_after_a_drop_expires_30_seconds_after_the_new_opening() -> None:
    follow.reset()
    _a_replay_proved()
    follow.lost()
    pattern.opened(500.0)
    assert pattern.ready(529.9) is False  # not 30 s from the first opening: from this one
    assert pattern.ready(530.0) is True


def test_step5a_a_first_drop_before_any_replay_proved_leaves_the_record_counting() -> None:
    """A drop restarts the wait only once a replay was proved: before that the carrier stays read, the record
    held counts on, and `ready` and `current` agree; the replay that then comes changes neither."""
    follow.reset()
    pattern.opened(100.0)
    offer(signed(rec()))
    follow.delivered(0, first=True)
    assert pattern.ready(100.0) is True and counts() == ("ad-hoc", "")
    follow.lost()
    pattern.opened(200.0)
    assert pattern.ready(200.0) is True and counts() == ("ad-hoc", "")
    follow.replayed()  # the new connection's consumer delivers sequence 1
    follow.delivered(1, first=True)
    assert pattern.ready(200.0) is True and counts() == ("ad-hoc", "")


def test_step5a_a_planned_renewal_keeps_the_wait_with_an_empty_carrier() -> None:
    """Nobody signed anything: no delivery comes. The wait ends 30 s after the first opening, and a planned
    renewal (NatsBus._before_login calls no follow.lost) neither starts it anew nor ends one that is over."""
    follow.reset()
    pattern.opened(100.0)
    pattern.stood()  # NatsBus._open: the connection stood
    pattern.opened(110.0)  # a planned renewal while the wait runs: it runs on from 100
    pattern.stood()
    assert pattern.ready(129.9) is False
    assert pattern.ready(130.0) is True
    pattern.opened(300.0)  # a planned renewal after it
    assert pattern.ready(300.0) is True
    assert pattern._opened == 100.0


def test_step5a_a_delivery_with_pending_0_ends_the_wait() -> None:
    follow.reset()
    pattern.opened(100.0)
    follow.delivered(2, first=True)
    assert pattern.ready(101.0) is False
    follow.delivered(0)
    assert pattern.ready(101.0) is True


def test_step5a_a_refused_carrier_ends_the_wait_at_once() -> None:
    follow.reset()
    pattern.opened(100.0)
    follow.carrier(False, home=False)  # NatsBus._tell_carrier, before the connection stands
    pattern.stood()
    assert pattern.ready(100.0) is True
    assert counts()[0] == "coordinator"


def test_step5a_a_first_opening_whose_connection_never_stood_keeps_no_wait() -> None:
    """The first login subscribes to the trust consumer, then fails (its sync, the level, the presence): it never
    stood, so NatsBus calls no follow.lost and the reading looks unbroken. The retry waits 30 s from its own opening."""
    follow.reset()
    pattern.opened(0.0)  # no pattern.stood(): the connection failed
    pattern.opened(45.0)
    assert pattern.ready(45.0) is False  # nothing was delivered
    assert pattern.ready(74.9) is False
    assert pattern.ready(75.0) is True


def test_step5a_the_previous_connection_s_refusal_does_not_end_the_new_wait() -> None:
    """Between the trust subscribe (pattern.opened) and NatsBus._tell_carrier, follow still holds the previous
    connection's verdict: a refusal from then ends nothing; this connection's own does, once it stood."""
    follow.reset()
    pattern.opened(100.0)
    follow.carrier(False, home=False)
    pattern.stood()
    assert pattern.ready(100.0) is True
    pattern.opened(200.0)  # the reading was interrupted by the refusal: the wait starts anew
    assert pattern.ready(200.0) is False  # the old refusal, before this connection was told
    follow.carrier(True)
    pattern.stood()
    assert pattern.ready(229.9) is False
    assert pattern.ready(230.0) is True


def test_step5a_a_record_after_the_wait_counts_at_the_next_use() -> None:
    follow.reset()
    pattern.opened(100.0)
    assert pattern.ready(130.0) is True and counts()[0] == "coordinator"
    offer(signed(rec()))
    follow.delivered(0)
    assert counts() == ("ad-hoc", "")


# --- the session's attestation and bus_info -------------------------------------------------------------------

def test_the_bus_hands_over_its_own_attestation_only_with_a_home_word() -> None:
    bus = SimpleNamespace(_lost=False, name="agent-a", home_of=lambda _n: HOME, attestation_of=lambda _n: OWN_ATT)
    assert natsbus.NatsBus._pattern_attestation(bus) is OWN_ATT  # type: ignore[arg-type]
    bus.home_of = lambda _n: None
    assert natsbus.NatsBus._pattern_attestation(bus) is None  # type: ignore[arg-type]
    bus.home_of, bus._lost = (lambda _n: HOME), True
    assert natsbus.NatsBus._pattern_attestation(bus) is None  # type: ignore[arg-type]


def test_bus_info_says_the_pattern_and_its_effect() -> None:
    """RT-6.62 step 10 (#807): `effect` is "no crown" while `ad-hoc` counts (step 6), "none" otherwise."""
    offer(signed(rec()))
    assert asyncio.run(pattern.info(AT)) == {"pattern": "ad-hoc", "by": ALICE, "until": "2027-02-14T08:00:00Z",
                                             "counts": True, "effect": "no crown", "reviewers": "none"}
    pattern.bind(lambda: replace(OWN_ATT, home_owner=""))
    assert asyncio.run(pattern.info(AT)) == {"pattern": "coordinator", "counts": False, "effect": "none",
                                             "why": f"the login service names no owner of ~{HOME}",
                                             "reviewers": "unknown"}
    client: Any = SimpleNamespace()
    assert asyncio.run(server._home_records(client, "me"))["pattern"]["effect"] == "none"
