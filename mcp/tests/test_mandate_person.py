"""The mandate as the owner's own signed record (ADR-025's amendment of 2026-12-30, #1383): the
kind `mandate` on the trust carrier, kept as a follow record is kept; the end, remembered; the
choice by `trust.pinned`, under which the bridge's record counts nothing, not even where none
of the person's can be read; and the read of the home's own name only."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterator

import pytest
import unsigned_world as w
from test_pinning import OWN_PHONE as _PHONE
from test_pinning import _pin, _state

from choirbus import attest, mandate, pinning, trust
from choirbus.signedobj import SignedObjectError

DAY = 86400
OTHER_HOME = "harbor"


def mandate_obj(coordinator: str = OTHER_HOME, at: int = 0, **kw: Any) -> dict[str, Any]:
    """The owner's mandate for their own home, made `at` seconds after NOW."""
    return {"v": 1, "kind": "mandate", "signer": w.ALICE, "signer_key": "", "home": w.HOME,
            "coordinator": coordinator, "until": w.NOW + at + 30 * DAY, "note": "release",
            **w._times(w.NOW + at)} | kw


def an_end(at: int = 0, **kw: Any) -> dict[str, Any]:
    """The record that ends the mandate: no coordinator, no note, the whole term."""
    return mandate_obj("", at, note="") | kw


@pytest.fixture
def pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    w.begin(tmp_path, monkeypatch)
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(w.ALICE, w.OWN)))
    yield
    w.follow.reset()
    w.foreignrecord.reset()


class _Home:
    """The host's own home, as refresh reads it; `read` counts the bridge's record's asks."""

    def __init__(self) -> None:
        self.work_channel_name = f"~{w.HOME}"
        self.reads = 0

    async def work_channel_id(self) -> str:
        return "c" * 26

    async def mandate_record(self, home: str) -> str | None:
        self.reads += 1
        return None


async def _refresh(pins: bool = True) -> tuple[bool, Any]:
    """One refresh of the host's own home; `pins`: the person's key is pinned."""
    saved = trust.pinned
    trust.pinned = lambda: pins
    try:
        home = _Home()
        ok = await mandate.refresh(home, float(w.AT))
        return ok, home
    finally:
        trust.pinned = saved


# --- the carrier takes the record ----------------------------------------------------------

def test_the_owner_s_record_is_kept_from_their_own_subject(pinned: None) -> None:
    assert mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE) is True
    kept = mandate._person_kept[w.HOME]
    assert kept.obj["coordinator"] == OTHER_HOME
    # a follow record stays a follow record: the carrier hands each kind to its own reader
    assert mandate.offer(w.signed(w.follow_obj()), w.AT, sender=w.ALICE) is False


def test_another_signers_record_is_dropped_without_a_word(pinned: None) -> None:
    assert mandate.offer(w.signed(mandate_obj(signer=w.FRIEND, signer_key=_PHONE.cred)),
                        w.AT, sender=w.FRIEND) is True
    assert mandate._person_kept == {}


def test_the_newest_by_iat_wins_and_an_older_replay_changes_nothing(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(at=1)), w.AT, sender=w.ALICE)
    mandate.offer(w.signed(mandate_obj(coordinator="proj-b", at=0)), w.AT, sender=w.ALICE)
    assert mandate._person_kept[w.HOME].obj["coordinator"] == OTHER_HOME


def test_an_end_is_remembered_and_an_older_mandate_revives_it_not(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(at=0)), w.AT, sender=w.ALICE)
    mandate.offer(w.signed(an_end(at=1)), w.AT, sender=w.ALICE)
    assert mandate._person_kept[w.HOME].obj["coordinator"] == ""
    mandate.offer(w.signed(mandate_obj(at=0)), w.AT, sender=w.ALICE)  # a replay of the older one
    assert mandate._person_kept[w.HOME].obj["coordinator"] == ""
    mandate.offer(w.signed(mandate_obj(coordinator="proj-b", at=2)), w.AT, sender=w.ALICE)
    assert mandate._person_kept[w.HOME].obj["coordinator"] == "proj-b"  # a newer one goes again


def test_of_two_records_of_one_second_the_end_wins(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(at=3)), w.AT, sender=w.ALICE)
    mandate.offer(w.signed(an_end(at=3)), w.AT, sender=w.ALICE)
    assert mandate._person_kept[w.HOME].obj["coordinator"] == ""


def test_a_record_that_names_another_home_is_kept_only_for_that_home(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(home="elsewhere")), w.AT, sender=w.ALICE)
    assert set(mandate._person_kept) == {"elsewhere"}


async def test_a_record_that_no_longer_verifies_is_none_not_the_bridge_s(pinned: None) -> None:
    """A key removed since: the kept record fails at the read, and no mandate holds — never the
    bridge's record beside it."""
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE)
    trust.load = lambda: _state(_pin(w.ALICE, w.OWN), removed={w.ALICE: w.NOW + 1})
    ok, home = await _refresh()
    assert (ok, home.reads) == (True, 0)  # the bridge's record was not even asked for
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "no longer verifies" in why


# --- the choice by the person's pin ---------------------------------------------------------

async def test_with_the_person_s_key_pinned_their_record_alone_counts(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE)
    ok, home = await _refresh()
    assert (ok, home.reads) == (True, 0)  # the bridge's record counts nothing, not even a look
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m.role, m.by, m.note, m.source, m.home) == \
        (f"coordinator of ~{OTHER_HOME}", w.ALICE, "release", mandate.PERSON, OTHER_HOME)
    assert why == "" and m.post.startswith("mandate-") and not m.home_id


async def test_without_any_of_the_person_s_records_none_holds(pinned: None) -> None:
    ok, home = await _refresh()
    assert (ok, home.reads) == (True, 0)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "none signed by this home's owner" in why


async def test_the_end_read_is_a_mandate_of_none(pinned: None) -> None:
    mandate.offer(w.signed(an_end()), w.AT, sender=w.ALICE)
    await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "ended the mandate" in why


async def test_a_record_that_cannot_be_judged_suspends_the_home(pinned: None) -> None:
    """A newer record of the owner's own subject that this host cannot judge: no mandate counts
    until one at least as new verifies — in doubt, no mandate."""
    mandate.offer(w.signed(mandate_obj(at=0)), w.AT, sender=w.ALICE)
    mandate.offer(w.signed(mandate_obj(at=1), _PHONE),  # a valid gesture of a key that is not pinned
                  w.AT, sender=w.ALICE)
    assert mandate._person_suspended[w.HOME][1] == "signer-key"
    await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "could not be judged" in why
    mandate.offer(w.signed(mandate_obj(at=2)), w.AT, sender=w.ALICE)  # at least as new: it goes again
    await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")


async def test_without_pins_the_bridge_s_record_counts_as_today(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The host pins nobody: as today, the registrar's record is the one read (here: asked for,
    and none set, so none holds); the owner's own record verifies against nothing."""
    from test_ask_mode_signed import _key, _x

    monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))  # the registrar's keys, as a record-reading host has
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE)  # kept, but without pins: unreadable
    ok, home = await _refresh(pins=False)
    assert (ok, home.reads) == (True, 1)  # the bridge's record was asked for
    trust.load = lambda: _state()  # nobody pinned: the kept record verifies against nothing
    with pytest.raises(SignedObjectError):
        pinning.mandate(mandate._person_kept[w.HOME], pinning.Host(_state(), w.AT))
