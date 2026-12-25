"""RT-6.55 step 5a (#1538): the key lists of more people than a host holds (`HELD_ANCHORS`). The
owner's record is never dropped once the owner or the own login is known; one that was dropped before
closes the host until it comes again, and never makes it a host whose owner has no key."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_ownerkeys import MEM, _creds, _entry, _pin_line, _rec, _state_now, make_host
from test_ownerkeys_login import ALICE, BOB, _attested, _bus, _keys, _nothing_counts, _who
from test_pinning import ANN_PC, BOB_PC, NOW, OWN

from choirbus import ownerkeys, ownerpin, trust

HELD = ownerkeys.HELD_ANCHORS
MANY = [HELD, HELD + 1, 3 * HELD]
SIDES = [(ALICE, ALICE), ("", ALICE), (ALICE, "")]  # (attested, own login) known when the records arrive


@pytest.fixture()
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = make_host(tmp_path, monkeypatch)
    _who("", "")
    return folder


def _others(count: int, start: int = 0) -> None:
    for i in range(start, start + count):
        _keys(f"p{i}", ANN_PC)


# --- the owner has a key list ------------------------------------------------------------------

@pytest.mark.parametrize("many", MANY)
@pytest.mark.parametrize("known", SIDES)
def test_the_owners_record_stays_once_the_owner_or_the_own_login_is_known(host: Path, known: tuple[str, str], many: int) -> None:
    _who(*known)
    _keys(ALICE, OWN)
    _others(many)
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred}
    assert len(ownerkeys._records) == HELD


@pytest.mark.parametrize("many", MANY)
def test_a_record_dropped_before_the_owner_is_known_closes_the_host_until_it_comes_again(host: Path, many: int) -> None:
    _keys(ALICE, OWN)
    _others(many)
    _who(ALICE, ALICE)
    assert _nothing_counts(_state_now()) and not (host / MEM).exists()
    problem = ownerkeys.info(NOW + 120)["problem"]
    assert "dropped" in problem and "15 minutes" in problem and "restart" in problem
    _others(HELD, start=many)                                                # others' records do not open it
    assert _nothing_counts(_state_now())
    _keys(ALICE, OWN, iat=NOW + 5, seq=2)
    assert _creds(_state_now()) == {OWN.cred} and "problem" not in ownerkeys.info(NOW + 120)
    _others(HELD, start=many + HELD)
    assert _creds(_state_now()) == {OWN.cred}


def test_a_dropped_record_closes_the_host_while_its_own_login_is_not_known(host: Path) -> None:
    _keys(ALICE, OWN)
    _others(HELD)
    _who(ALICE, "")
    assert _nothing_counts(_state_now())


def test_a_dropped_record_of_the_own_login_is_one_not_read_yet(host: Path) -> None:
    """RT-6.63 step 4: another circle's requests wait for it (`State.unread`), as for one that is late; not where
    the attested owner is not known to be this host's own login."""
    _keys(ALICE, OWN)
    _others(HELD)
    for login, unread in ((ALICE, True), ("", False), (BOB, False)):
        _who(ALICE, login)
        state = _state_now()
        assert _nothing_counts(state) and state.unread is unread


def test_the_attested_owner_s_and_the_own_login_s_records_both_stay_where_they_differ(host: Path) -> None:
    """Nothing counts then (step 7a), but neither is dropped, so either is read once the two agree."""
    _who(BOB, ALICE)
    _keys(ALICE, OWN)
    _keys(BOB, BOB_PC)
    _others(HELD)
    assert _nothing_counts(_state_now()) and {ALICE, BOB} <= set(ownerkeys._records)
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred}


def test_a_drop_changes_an_answer_already_given(host: Path) -> None:
    """The owner is attested, runs out while the records arrive, and is attested again, all in one minute."""
    _who(ALICE, ALICE)
    assert _state_now() == trust.UNPINNED
    _who("", "")
    _keys(ALICE, OWN)
    _others(HELD)
    _who(ALICE, ALICE)
    assert _nothing_counts(_state_now())


@pytest.mark.parametrize("known", [*SIDES, ("", "")])
def test_the_owners_record_that_arrives_last_counts(host: Path, known: tuple[str, str]) -> None:
    _who(*known)
    _others(3 * HELD)
    _keys(ALICE, OWN)
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred}


def test_a_record_dropped_and_read_again_before_the_owner_is_known_counts(host: Path) -> None:
    _keys(ALICE, OWN)
    _others(HELD)
    _keys(ALICE, OWN)                                                        # the same record, delivered again
    assert not ownerkeys._dropped & set(ownerkeys._records)                  # one held again takes no room there
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred}


# --- the owner has none ------------------------------------------------------------------------

@pytest.mark.parametrize("known", [*SIDES, ("", "")])
def test_an_owner_without_a_key_list_is_not_closed_by_the_others(host: Path, known: tuple[str, str]) -> None:
    _who(*known)
    _others(10 * HELD)
    _who(ALICE, ALICE)
    assert _state_now() == trust.UNPINNED and "problem" not in ownerkeys.info(NOW + 120)


# --- a flood -----------------------------------------------------------------------------------

@pytest.fixture()
def room(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(ownerkeys, "DROPPED_MAX", 20)
    return 20


def test_a_flood_of_anchors_stays_in_bounds_and_leaves_an_unknown_owner_unsure(host: Path, room: int) -> None:
    _others(HELD + room)
    _who(ALICE, ALICE)
    assert _state_now() == trust.UNPINNED                                    # every dropped anchor is remembered: not alice's
    _who("", "")
    _others(100, start=HELD + room)
    assert len(ownerkeys._records) == HELD and len(ownerkeys._dropped) == room
    _who(ALICE, ALICE)
    assert _nothing_counts(_state_now())                                     # it may have been alice's
    _keys(ALICE, OWN)
    assert ownerkeys._held(ALICE)[1] is False                                # held now, whatever was dropped
    assert _creds(_state_now()) == {OWN.cred}


@pytest.mark.parametrize("known", SIDES)
def test_a_flood_closes_no_host_that_knew_its_owner_or_its_login(host: Path, room: int, known: tuple[str, str]) -> None:
    _who(*known)
    _others(HELD + room + 100)
    _who(ALICE, ALICE)
    assert _state_now() == trust.UNPINNED
    _who(BOB, BOB)                                                           # nothing kept bob's
    assert _nothing_counts(_state_now())


def test_only_who_was_known_at_every_drop_of_a_flood_is_sure(host: Path, room: int) -> None:
    _who(BOB, BOB)
    _others(HELD + room + 1)
    _who(ALICE, ALICE)
    _others(1, start=HELD + room + 1)
    assert _nothing_counts(_state_now())
    _who(BOB, BOB)
    assert _nothing_counts(_state_now())


# --- below the limit, a reset, the pin ----------------------------------------------------------

def test_up_to_the_limit_nothing_changes(host: Path) -> None:
    _keys(ALICE, OWN)
    _others(HELD - 1)
    assert not ownerkeys._dropped
    _who(ALICE, ALICE)
    assert _creds(_state_now()) == {OWN.cred}
    _keys(ALICE, OWN, iat=NOW + 5, seq=2)                                    # a newer record of one held drops nobody
    assert not ownerkeys._dropped and len(ownerkeys._records) == HELD


def test_a_reset_forgets_what_was_dropped(host: Path, room: int) -> None:
    _keys(ALICE, OWN)
    _others(HELD + room + 1)
    _who(ALICE, ALICE)
    assert _nothing_counts(_state_now())
    ownerkeys.reset()
    assert _state_now() == trust.UNPINNED


def test_a_remembered_or_fixed_pin_stays_closed_without_the_record(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _who(ALICE, ALICE)
    _keys(ALICE, OWN)
    assert _creds(_state_now()) == {OWN.cred}
    ownerkeys.reset()
    _who("", "")
    _keys(ALICE, OWN)
    _others(HELD)
    _who(ALICE, ALICE)
    assert _nothing_counts(_state_now())
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN, anchor=ALICE))
    monkeypatch.setattr(ownerpin, "_cache", None)
    assert _nothing_counts(_state_now())
    _keys(ALICE, OWN)
    assert _creds(_state_now()) == {OWN.cred}


# --- the carrier ---------------------------------------------------------------------------------

def test_the_servers_own_login_keeps_its_record_before_any_attestation(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new host as it starts: the login is known, the records arrive, the attestation comes last; then a
    new login delivers them all again."""
    monkeypatch.setattr(ownerkeys.time, "time", lambda: float(NOW + 60))
    bus = _bus()

    def deliver(anchor: str, dev: object, seq: int) -> None:
        reply = f"$JS.ACK.KEYS.{bus.name}_keys.1.{seq}.{seq}.{NOW * 10**9}.0"
        asyncio.run(bus._on_keys_msg(SimpleNamespace(
            reply=reply, data=_rec(_entry(dev), anchor=anchor), subject=f"{bus._s.presence}_keys.{anchor}.v1")))

    for _login in range(2):
        deliver(ALICE, OWN, 1)
        for i in range(3 * HELD):
            deliver(f"p{i}", BOB_PC, i + 2)
        _attested(bus, 1, ALICE, "alice")
        assert _creds(trust.load()) == {OWN.cred} and len(ownerkeys._records) == HELD


def test_bus_info_says_why_nothing_counts_after_a_drop(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ownerkeys.time, "time", lambda: float(NOW + 120))
    _keys(ALICE, OWN)
    _others(HELD)
    _who(ALICE, ALICE)
    shown = trust.info(NOW + 120)
    assert shown["pinned"] is True and shown["pins"] == [] and "warning" not in shown
    assert "dropped" in shown["problem"] and "dropped" in shown["keys"]["problem"]
