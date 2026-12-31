"""The mandate as the owner's own signed record (ADR-025's amendment of 2026-12-30, #1383): the
kind `mandate` on the trust carrier, kept as a follow record is kept; the end, remembered; the
choice by `trust.pinned`, under which the bridge's record counts nothing, not even where none
of the person's can be read; and the read of the home's own name only."""

from __future__ import annotations

import time
from types import MappingProxyType
from pathlib import Path
from typing import Any, Iterator

import pytest
import unsigned_world as w
from test_pinning import OWN_PHONE as _PHONE
from test_pinning import _pin, _state, _times

from choirbus import attest, everpinned, follow, mandate, natsbus, ownerkeys, pinning, trust
from choirbus.model import NotFound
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
        self.channel_ids = {OTHER_HOME: "h" * 26}  # the channel directory, as get_channel_id reads it
        self.reads = 0

    async def work_channel_id(self) -> str:
        return "c" * 26

    async def get_channel_id(self, channel_name: str | None = None,
                             team_name: str | None = None) -> str:
        if not channel_name or channel_name.lstrip("~").lower() == w.HOME:
            return "c" * 26
        if channel_name in self.channel_ids:
            return self.channel_ids[channel_name]
        raise NotFound(f"no channel {channel_name}")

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
    assert mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME) is True
    kept = mandate._person_kept[(w.HOME, w.ALICE)]
    assert kept.obj["coordinator"] == OTHER_HOME
    # a follow record stays a follow record: the carrier hands each kind to its own reader
    assert mandate.offer(w.signed(w.follow_obj()), w.AT, sender=w.ALICE, home=w.HOME) is False


def test_another_signers_record_is_dropped_without_a_word(pinned: None) -> None:
    assert mandate.offer(w.signed(mandate_obj(signer=w.FRIEND, signer_key=_PHONE.cred)),
                        w.AT, sender=w.FRIEND, home=w.HOME) is True
    assert mandate._person_kept == {}


def test_the_newest_by_iat_wins_and_an_older_replay_changes_nothing(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(at=1)), w.AT, sender=w.ALICE, home=w.HOME)
    mandate.offer(w.signed(mandate_obj(coordinator="proj-b", at=0)), w.AT, sender=w.ALICE, home=w.HOME)
    assert mandate._person_kept[(w.HOME, w.ALICE)].obj["coordinator"] == OTHER_HOME


def test_an_end_is_remembered_and_an_older_mandate_revives_it_not(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(at=0)), w.AT, sender=w.ALICE, home=w.HOME)
    mandate.offer(w.signed(an_end(at=1)), w.AT, sender=w.ALICE, home=w.HOME)
    assert mandate._person_kept[(w.HOME, w.ALICE)].obj["coordinator"] == ""
    mandate.offer(w.signed(mandate_obj(at=0)), w.AT, sender=w.ALICE, home=w.HOME)  # a replay of the older one
    assert mandate._person_kept[(w.HOME, w.ALICE)].obj["coordinator"] == ""
    mandate.offer(w.signed(mandate_obj(coordinator="proj-b", at=2)), w.AT, sender=w.ALICE, home=w.HOME)
    assert mandate._person_kept[(w.HOME, w.ALICE)].obj["coordinator"] == "proj-b"  # a newer one goes again


def test_of_two_records_of_one_second_the_end_wins(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj(at=3)), w.AT, sender=w.ALICE, home=w.HOME)
    mandate.offer(w.signed(an_end(at=3)), w.AT, sender=w.ALICE, home=w.HOME)
    assert mandate._person_kept[(w.HOME, w.ALICE)].obj["coordinator"] == ""


def test_a_record_counts_only_on_its_own_home_s_subject(pinned: None) -> None:
    """The carrier's subject names the home (`<trust>.<home>.<anchor>`, 7ihd's fourth finding):
    a record that names another is taken but not kept — whatever its signer, it suspends nothing.
    On its own subject it is kept, and one that names no home (the reader's word, #1383) is
    refused too."""
    assert mandate.offer(w.signed(mandate_obj(home="elsewhere")), w.AT, sender=w.ALICE,
                         home=w.HOME) is True
    assert mandate._person_kept == {}
    assert mandate.offer(w.signed(mandate_obj(home="elsewhere")), w.AT, sender=w.ALICE,
                        home="elsewhere") is True
    assert set(mandate._person_kept) == {("elsewhere", w.ALICE)}
    assert mandate.offer(w.signed(mandate_obj(home="elsewhere")), w.AT, sender=w.ALICE) is True
    assert mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME) is True
    assert set(mandate._person_kept) == {("elsewhere", w.ALICE), (w.HOME, w.ALICE)}
    mandate._person_kept.clear()
    assert mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE) is True  # no home named
    assert mandate._person_kept == {}


def test_the_home_is_the_subject_s_second_last_token_whatever_the_prefix() -> None:
    """The trust subject's prefix is a setting, so the home is the second-last token
    of the subject — the owner's and the member's form alike — and '' where the subject names
    no home."""
    assert natsbus._trust_home("trust.projekt-x.hu~owner") == "projekt-x"
    assert natsbus._trust_home("trust.in.projekt-x.hu~owner") == "projekt-x"
    assert natsbus._trust_home("bus.trust.projekt-x.hu~owner") == "projekt-x"  # another prefix
    assert natsbus._trust_home("trust.hu~owner") == ""
    assert natsbus._trust_home("hu~owner") == ""


def test_the_carrier_s_handler_hands_the_record_its_subject_s_home(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through `NatsBus._on_trust_msg`: the home the subject names — the second-last
    token, whatever prefix the login service was told — is handed to the reader, whose word it
    is on whose record this is; a subject that names none hands it to no one."""
    from test_follow import _deliver

    seen: list[str] = []
    monkeypatch.setattr(mandate, "offer", lambda raw, now=None, *, sender="", home="":
                        seen.append(home) or True)
    _deliver(w.signed(mandate_obj()), 1, subject=f"trust.{w.HOME}.hu~owner")
    _deliver(w.signed(mandate_obj()), 2, subject=f"trust.in.{w.HOME}.hu~owner")
    _deliver(w.signed(mandate_obj()), 3, subject=f"bus.trust.{w.HOME}.hu~owner")
    _deliver(w.signed(mandate_obj()), 4, subject="trust.hu~owner")
    assert seen == [w.HOME, w.HOME, w.HOME, ""]


async def test_a_member_s_host_does_not_take_the_home_owner_s_mandate(pinned: None) -> None:
    """Per person it stays (7dw7's second decision): a host that pins the member's key takes only
    a record the member signed; the home owner's mandate, signed with a key this host never
    pinned, mandates nothing there — the owner cannot change that by signing."""
    owner = mandate_obj(signer=w.FRIEND, signer_key=_PHONE.cred, note="by the owner")
    assert mandate.offer(w.signed(owner), w.AT, sender=w.FRIEND, home=w.HOME) is True  # dropped without a word
    assert mandate._person_kept == {}
    ok, home = await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (ok, m) == (True, None) and "none signed by this host's owner" in why


async def test_a_record_that_no_longer_verifies_is_none_not_the_bridge_s(pinned: None) -> None:
    """A key removed since: the kept record fails at the read, and no mandate holds — never the
    bridge's record beside it."""
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)
    trust.load = lambda: _state(_pin(w.ALICE, w.OWN), removed={w.ALICE: w.NOW + 1})
    ok, home = await _refresh()
    assert (ok, home.reads) == (True, 0)  # the bridge's record was not even asked for
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "no longer verifies" in why


# --- the choice by the person's pin ---------------------------------------------------------

async def test_with_the_person_s_key_pinned_their_record_alone_counts(pinned: None) -> None:
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)
    ok, home = await _refresh()
    assert (ok, home.reads) == (True, 0)  # the bridge's record counts nothing, not even a look
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m.role, m.by, m.note, m.source, m.home) == \
        (f"coordinator of ~{OTHER_HOME}", w.ALICE, "release", mandate.PERSON, OTHER_HOME)
    assert why == "" and m.post.startswith("mandate-") and m.home_id == "h" * 26


async def test_without_any_of_the_person_s_records_none_holds(pinned: None) -> None:
    ok, home = await _refresh()
    assert (ok, home.reads) == (True, 0)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "none signed by this host's owner" in why


async def test_the_end_read_is_a_mandate_of_none(pinned: None) -> None:
    mandate.offer(w.signed(an_end()), w.AT, sender=w.ALICE, home=w.HOME)
    await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "ended the mandate" in why


async def test_a_record_that_comes_before_the_key_list_is_kept_and_judged_once_it_is_read(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A mandate record that arrives before the key list is kept, not dropped, and
    no final "none signed" is said meanwhile: no verdict until the key list is read, then the
    kept record counts at once. A record of a key that is not on the read list says so — the
    key does not count here — and a verifiable one at least as new goes again."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)  # the owner has a key list, only its record is not read
    monkeypatch.setattr(trust, "load", lambda: unread)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # before the key list
    assert (w.HOME, w.ALICE) in mandate._person_kept
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "key list is not read yet" in why
    monkeypatch.setattr(trust, "load", lambda: good)  # the key list record came
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")
    # a valid gesture of a key that is not on the read list: the key does not count here, and
    # one at least as new that verifies goes again
    mandate.offer(w.signed(mandate_obj(at=1), _PHONE), w.AT, sender=w.ALICE, home=w.HOME)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "does not count here" in why
    mandate.offer(w.signed(mandate_obj(at=2)), w.AT, sender=w.ALICE, home=w.HOME)  # at least as new
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")


async def test_once_the_list_is_read_another_member_s_records_fill_nothing(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Where the key list is read, a record of a signer this host pins nobody of is dropped
    without a word, however many homes it names: the store stays the owner's own — even
    sixty-four newer records of another member evict nothing of hers."""
    good = trust.load()
    # the list is read, but the pins cannot be used: every record fails "not-pinned"
    monkeypatch.setattr(trust, "load", lambda: trust.State(
        True, good.pins, good.rp, good.origin, MappingProxyType({}), "the pins cannot be used"))
    monkeypatch.setattr(trust, "pinned", lambda: True)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # the owner's, at 0
    for i in range(mandate._PERSON_HOMES):  # newer records of another member, one per home
        home = f"home-{i:03d}"
        mandate.offer(w.signed(mandate_obj(home=home, signer=w.FRIEND, at=i + 1), _PHONE),
                      w.AT, sender=w.FRIEND, home=home)
    assert set(mandate._person_kept) == {(w.HOME, w.ALICE)}


async def test_while_the_list_is_unread_one_member_of_many_homes_displaces_nobody(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """While the key list is not read nobody can tell whose record counts, so when the store
    is full the signer with the most entries loses their oldest: a member of many homes
    evicts neither the owner nor anybody else."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    monkeypatch.setattr(trust, "load", lambda: unread)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # the owner's, at 0
    for i in range(mandate._PERSON_HOMES):  # a member of sixty-four homes, all newer
        home = f"home-{i:03d}"
        mandate.offer(w.signed(mandate_obj(home=home, signer=w.FRIEND, at=i + 1), _PHONE),
                      w.AT, sender=w.FRIEND, home=home)
    assert (w.HOME, w.ALICE) in mandate._person_kept  # the owner's stays
    assert len(mandate._person_kept) == mandate._PERSON_HOMES
    assert ("home-000", w.FRIEND) not in mandate._person_kept  # the member's oldest went


async def test_the_owner_s_entry_is_never_swept_whatever_the_order_of_arrival(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sixty-four other signers of the home, one entry each — the case this host's own trust
    consumer delivers — and the owner's own entry, in both orders of arrival, all before the
    key list is read: the attestation names her, so her entry is never swept, and once the
    list is read her mandate counts."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    monkeypatch.setattr(trust, "load", lambda: unread)

    def others(at: int) -> None:
        for i in range(mandate._PERSON_HOMES):
            signer = f"mem~ber{i:02d}"
            mandate.offer(w.signed(mandate_obj(signer=signer, at=at)), w.AT, sender=signer, home=w.HOME)

    monkeypatch.setattr(trust, "load", lambda: unread)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # hers first, the oldest
    others(1)
    monkeypatch.setattr(trust, "load", lambda: good)  # the key list record came
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")  # her entry survived the sweep
    mandate._person_kept.clear()
    monkeypatch.setattr(trust, "load", lambda: unread)
    others(1)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # hers last, the newest
    monkeypatch.setattr(trust, "load", lambda: good)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")


async def test_a_sweep_while_nobody_knew_the_owner_is_no_certain_none(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Without an attestation nobody can tell whose record counts, so a swept entry may have
    been the owner's: her entry missing afterwards is no certain none but a doubt, until an
    entry of hers comes or the carrier is read anew."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    monkeypatch.setattr(trust, "load", lambda: unread)
    monkeypatch.setattr(ownerkeys, "_owner", lambda: "")  # no attestation names her
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # hers first, the oldest
    for i in range(mandate._PERSON_HOMES):  # sixty-four other signers sweep hers away
        signer = f"mem~ber{i:02d}"
        mandate.offer(w.signed(mandate_obj(signer=signer, at=i + 1)), w.AT, sender=signer, home=w.HOME)
    assert (w.HOME, w.ALICE) not in mandate._person_kept
    monkeypatch.setattr(trust, "load", lambda: good)  # the key list record came
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "swept" in why  # a doubt, never a certain none
    mandate.offer(w.signed(mandate_obj(at=100)), w.AT, sender=w.ALICE, home=w.HOME)  # hers came again
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")
    # and the doubt returns nothing: it ends with the carrier read anew as well
    mandate._person_kept.clear()
    mandate._person_evicted[w.HOME] = follow.reading()
    w.follow.reset()  # a lost connection: the carrier is unread
    await mandate.current(_Home(), float(w.AT))
    w.follow.delivered(0, first=True)  # read anew from its start
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and why == "none signed by this host's owner: no mandate"


async def test_a_sweep_in_the_reading_that_ends_keeps_the_doubt_alive(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sweep hits while the carrier is being read; the doubt outlives that reading's end,
    for within it the swept entry cannot come back — only a new reading, after a lost
    connection, brings every record again, and without her entry it ends (#1383 review)."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    monkeypatch.setattr(trust, "load", lambda: unread)
    monkeypatch.setattr(ownerkeys, "_owner", lambda: "")  # no attestation names her
    w.follow.reset()  # a new reading of the carrier is under way
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # hers first, the oldest
    for i in range(mandate._PERSON_HOMES):  # sixty-four other signers sweep hers away mid-reading
        signer = f"mem~ber{i:02d}"
        mandate.offer(w.signed(mandate_obj(signer=signer, at=i + 1)), w.AT, sender=signer, home=w.HOME)
    assert (w.HOME, w.ALICE) not in mandate._person_kept
    monkeypatch.setattr(trust, "load", lambda: good)  # the key list record came
    w.follow.delivered(0, first=True)  # the reading is through — her swept entry cannot come back in it
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "swept" in why  # the doubt outlives the reading's end: no certain none
    w.follow.lost()  # a lost connection: a new reading brings every record again
    w.follow.delivered(0, first=True)  # it is through without her entry
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and why == "none signed by this host's owner: no mandate"


async def test_another_member_s_record_never_displaces_the_owner_s(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Kept per home and signer: a record of another member of the home — newer, arriving
    while the key list is not read — never displaces the owner's own, and once the keys are
    there only the owner's record counts. Both orders of arrival."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    monkeypatch.setattr(trust, "load", lambda: unread)
    member = w.signed(mandate_obj(signer=w.FRIEND, signer_key=_PHONE.cred, at=1), _PHONE)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # the owner's, at 0
    mandate.offer(member, w.AT, sender=w.FRIEND, home=w.HOME)  # newer, of another member
    assert set(mandate._person_kept) == {(w.HOME, w.ALICE), (w.HOME, w.FRIEND)}
    monkeypatch.setattr(trust, "load", lambda: good)  # the key list record came
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "") and m.home == OTHER_HOME  # not displaced
    # the other order: the member's newer record first, the owner's older one after it
    mandate._person_kept.clear()
    monkeypatch.setattr(trust, "load", lambda: unread)
    mandate.offer(member, w.AT, sender=w.FRIEND, home=w.HOME)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # older, still kept
    monkeypatch.setattr(trust, "load", lambda: good)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "") and m.home == OTHER_HOME
    # without the owner's own, another member's record counts as none signed by the owner
    mandate._person_kept.pop((w.HOME, w.ALICE))
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "none signed by this host's owner" in why


async def test_a_key_of_the_owner_that_was_pinned_once_leaves_no_mandate_at_all(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through the real `standing` (nothing replaced): the login service keeps a key
    list for the owner and this host pins none of its keys — a key was pinned here once and is
    no more: neither their signed record nor the bridge's counts, none holds."""
    good = trust.load()
    monkeypatch.setattr(everpinned, "_word", lambda now: (w.ALICE, "listed"))  # the login service keeps a list
    monkeypatch.setattr(trust, "load", lambda: trust.State(False, (), good.rp, good.origin,
                                                           MappingProxyType({}), "", False))
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # counts nothing
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "was pinned here once and is no more" in why


async def test_an_unsure_mandate_judges_no_task_and_keeps_no_verdict(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """What cannot be said now is no verdict — the judge raises the doubt, so a task
    is judged again, never kept as none."""
    good = trust.load()
    unread = trust.State(False, (), good.rp, good.origin, MappingProxyType({}),
                         "the owner's key list is not read yet: nothing counts", True)
    monkeypatch.setattr(trust, "pinned", lambda: True)
    monkeypatch.setattr(trust, "load", lambda: unread)
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)
    with pytest.raises(follow._Unsure):
        await mandate._judge(_Home(), [], float(w.AT))


async def test_a_bridge_record_that_cannot_be_read_is_no_verdict(
        pinned: None, registrar: None) -> None:
    """Where the directory knows the coordinator home not, the bridge's own record is
    the only word on its id; one that cannot be read is no verdict — the mandate is judged
    again, not kept as none."""
    class _Unread(_Home):
        """The host's own home whose bridge record cannot be read at all."""

        async def mandate_record(self, home: str) -> str | None:
            self.reads += 1
            raise RuntimeError("the console is down")

    mandate.offer(w.signed(mandate_obj(coordinator="nowhere")), w.AT, sender=w.ALICE, home=w.HOME)
    m, why = await mandate.current(_Unread(), float(w.AT))
    assert m is None and "was not read" in why


async def test_the_end_counts_at_the_next_use_not_at_the_next_refresh(pinned: None) -> None:
    """The owner's own record is judged at every use, not as last kept: an end counts at the
    next look, without a refresh in between (the choice of _chosen holds)."""
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)
    await _refresh()
    m, _ = await mandate.current(_Home(), float(w.AT))
    assert m is not None
    mandate.offer(w.signed(an_end(at=1)), w.AT, sender=w.ALICE, home=w.HOME)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "ended the mandate" in why


async def test_after_a_lost_connection_nothing_counts_until_all_is_newly_read(pinned: None) -> None:
    """Stricter than a follow's gap (follow.carrier_unread, as approvallevel reads it): a mandate
    spares an ask, so after a start or a lost connection the carrier is read anew from its first
    message to its end, and until then no record counts — an old mandate whose end may still be
    in flight counts not."""
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)
    w.follow.reset()  # as after a start: nothing read through yet
    await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and why == "the trust carrier has not been read from its start to its end yet"
    w.follow.delivered(3, first=True)  # three more to come: not through either
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and why == "the trust carrier has not been read from its start to its end yet"
    w.follow.delivered(0, first=True)
    m, why = await mandate.current(_Home(), float(w.AT))
    assert (m is not None, why) == (True, "")


async def test_a_home_the_directory_does_not_know_and_the_bridge_names_none_is_no_mandate(
        pinned: None) -> None:
    """The named home's id comes from the channel directory, as work_channel_id reads it; where
    that knows the home not, only the id is taken from the bridge's own record of this home
    (7dw7's first point) — and where that names none, the mandate is none and names why."""
    mandate.offer(w.signed(mandate_obj(coordinator="nowhere")), w.AT, sender=w.ALICE, home=w.HOME)
    mandate._bridge.clear()  # another test's read of this home counts no longer here
    await _refresh()
    m, why = await mandate.current(_Home(), float(w.AT))
    assert m is None and "does not name it (none set in the console)" in why


class _Bridge(_Home):
    """The host's own home whose bridge record the fallback reads: `token`, what the console set."""

    def __init__(self, token: str | None) -> None:
        super().__init__()
        self.token = token

    async def mandate_record(self, home: str) -> str | None:
        self.reads += 1
        return self.token


@pytest.fixture
def registrar(monkeypatch: pytest.MonkeyPatch) -> None:
    """The registrar's keys, as a host that reads the bridge's records has them pinned."""
    from test_ask_mode_signed import _key, _x

    monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))


async def test_where_the_directory_knows_the_home_not_only_the_id_comes_from_the_bridge_s_record(
        pinned: None, registrar: None) -> None:
    """Only the id, and only where the record's home is exactly the signed coordinator: value,
    end and note stay from the signature. A home the console's record names not leaves none."""
    from test_mandate_signed import record

    mandate._bridge.clear()  # another test's read of this home counts no longer here

    def token(home_name: str, home: str) -> str:
        return record(channel="c" * 26, home=home, home_name=home_name,
                      iat=int(w.AT), exp=int(w.AT) + 3600)

    cid = "h" * 26
    bridge = _Bridge(token("nowhere", cid))
    mandate.offer(w.signed(mandate_obj(coordinator="nowhere")), w.AT, sender=w.ALICE, home=w.HOME)
    await mandate.refresh(bridge, float(w.AT))
    m, why = await mandate.current(bridge, float(w.AT))
    assert (m.role, m.home, m.home_id, m.by, m.note, why) == \
        ("coordinator of ~nowhere", "nowhere", cid, w.ALICE, "release", "")
    # a record that names another home gives no id: none holds, the why names the other home
    mandate._bridge.clear()  # the read is kept for the home, as a crown record's is
    other = _Bridge(token("elsewhere", "x" * 26))
    await mandate.refresh(other, float(w.AT))
    m, why = await mandate.current(other, float(w.AT))
    assert m is None and "names another home (~elsewhere)" in why
    # the read is cached: one ask serves every judgement until it runs out
    assert bridge.reads == 1
    await mandate.current(bridge, float(w.AT))
    assert bridge.reads == 1


async def test_a_named_home_that_is_this_home_itself_is_no_mandate(
        pinned: None, registrar: None) -> None:
    """An id that is this home's own counts none, whichever way it was read — the
    directory's and the bridge's record's alike: a mandate never points at the home that reads
    it. (A record that names the signed home itself is malformed already, signedobj refuses it.)"""
    from test_mandate_signed import record

    class _Twin(_Home):
        """The host's own home under another name: the directory maps the name to this home's own id."""

        def __init__(self) -> None:
            super().__init__()
            self.channel_ids = {"twin": "c" * 26}

    mandate.offer(w.signed(mandate_obj(coordinator="twin")), w.AT, sender=w.ALICE, home=w.HOME)
    twin = _Twin()
    await mandate.refresh(twin, float(w.AT))
    m, why = await mandate.current(twin, float(w.AT))
    assert m is None and "~twin is this home itself" in why
    # the bridge's record names the home with this home's own id: none holds for the same word
    mandate._bridge.clear()
    bridge = _Bridge(record(channel="c" * 26, home="c" * 26, home_name="twin",
                            iat=int(w.AT), exp=int(w.AT) + 3600))
    mandate.offer(w.signed(mandate_obj(coordinator="twin", at=1)), w.AT, sender=w.ALICE, home=w.HOME)
    await mandate.refresh(bridge, float(w.AT))
    m, why = await mandate.current(bridge, float(w.AT))
    assert m is None and "~twin is this home itself" in why


async def test_without_pins_the_bridge_s_record_counts_as_today(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """The host pins nobody: as today, the registrar's record is the one read (here: asked for,
    and none set, so none holds); the owner's own record verifies against nothing."""
    from test_ask_mode_signed import _key, _x

    monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))  # the registrar's keys, as a record-reading host has
    mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME)  # kept, but without pins: unreadable
    ok, home = await _refresh(pins=False)
    assert (ok, home.reads) == (True, 1)  # the bridge's record was asked for
    trust.load = lambda: _state()  # nobody pinned: the kept record verifies against nothing
    with pytest.raises(SignedObjectError):
        pinning.mandate(mandate._person_kept[(w.HOME, w.ALICE)], pinning.Host(_state(), w.AT))


async def test_a_host_whose_trust_stream_stays_empty_keeps_the_bridge_s_record(
        pinned: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """the blocker of #1383, through the real `standing` (nothing replaced): the carrier check waits
    for a trust stream an empty one never delivers, so a host without any passkey lost its mandate
    to an unsure standing. The mandate's ground leaves that check out — the attestation alone says
    the owner never had a key list, and the bridge's record counts as today."""
    from test_ask_mode_signed import _key, _x

    monkeypatch.setenv(attest.KEYS_ENV, _x(_key()))  # the registrar's keys, as a record-reading host has
    w.follow.reset()  # nothing delivered: the carrier is unread, and an empty stream never will be
    ok, home = await _refresh(pins=False)
    assert (ok, home.reads) == (True, 1)  # the bridge's record was asked for and counts


# --- the whole way: the foreign crown's task carries the mark (#1383) ---------------------

from records_url_rig import _chat  # noqa: E402
from test_crown_record_holder import HUB as OTHER_HUB, HUB_NAME, crown  # noqa: E402
from test_mandate import MINE, _event, _items, _nats_post  # noqa: E402


def _real(coordinator: str = "hub", at: int = 0, **kw: Any) -> dict[str, Any]:
    """The owner's record for this host's own home (~agents), made `at` seconds before now."""
    now = int(time.time()) + at
    return {"v": 1, "kind": "mandate", "signer": w.ALICE, "signer_key": "", "home": "agents",
            "coordinator": coordinator, "until": now + 30 * DAY, "note": "",
            **_times(now)} | kw


@pytest.fixture
def whole(monkeypatch):
    """The whole way over a FakeChat: this host pins the owner's key, their signed record names
    ~hub's crown, and the bridge's crown record of ~hub names its holder. The clock is real."""
    monkeypatch.setenv("CB_RECORDS_URL", "https://bridge.example")
    c = _chat(monkeypatch, own=False)  # the registrar's keys pinned, as a record-reading host has
    c.mandate_records.clear()  # the person's record alone counts, the bridge's never
    c._agents |= {HUB_NAME}
    c.descriptions[HUB_NAME] = MINE  # ~hub's holder is a peer of this session
    c.crown_records[OTHER_HUB] = crown()
    now = int(time.time())
    pin = trust.Pin(w.ALICE, "dembaca", (w.OWN.key,), now + 60 * DAY, now - DAY)
    monkeypatch.setattr(trust, "load", lambda: _state(pin))
    w.follow.reset()
    w.follow.delivered(0, first=True)  # the carrier read from its first message to its end
    yield c
    w.follow.reset()


async def test_the_foreign_crown_s_task_carries_the_mark_and_the_end_takes_it(whole):
    """Point 1 and 2 over the whole way: the mandate of the owner's signed record marks the
    foreign crown's TASK — through the channel directory and the bridge's crown record of the
    named home — and the end record takes it at the next use, without a refresh between."""
    iat = int(time.time()) - 60
    mandate.offer(w.signed(_real(at=-60)), float(time.time()), sender=w.ALICE, home="agents")
    task = _nats_post(HUB_NAME, seq=7, at=int(time.time() * 1000))
    [item] = await _items(_event(task, "mention"))
    assert item["mandated"] == f"mandate-{iat * 1000}"
    assert item["mandated_by"] == "dembaca"  # the pin's name, not the anchor
    assert item["from_agent"] is True and item["from_trusted_human"] is False
    assert whole.mandate_records.keys() == set()  # the bridge's record was never asked for
    mandate.offer(w.signed(_real("", at=-30)), float(time.time()), sender=w.ALICE, home="agents")
    [next_one] = await _items(_event(_nats_post(HUB_NAME, seq=8, at=int(time.time() * 1000)),
                                     "mention"))
    assert "mandated" not in next_one


# --- over a real nats-server: the foreign home's id (7dw7's first point) ---------------------

async def test_over_nats_the_foreign_home_s_id_comes_from_the_bridge_s_record(
        rig: object, pinned: None, registrar: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """A session over NATS knows only its own home, its guests and the lobby in the channel
    directory (nats_port.get_channel_id): a foreign coordinator home is no channel of it, and
    the id comes from the bridge's own record alone."""
    from fakes import WORK
    from test_nats_port import _agent

    port, _ = await _agent(rig, "alice")  # type: ignore[arg-type]
    mandate._bridge.clear()  # another test's read of this home counts no longer here
    cid = "h" * 26
    with pytest.raises(NotFound):
        await port.get_channel_id("harbor")  # the directory knows the foreign home not
    from test_mandate_signed import record

    async def bridge(channel_id: str) -> str | None:
        assert channel_id == WORK
        return record(channel=WORK, home=cid, home_name="harbor",
                      iat=int(w.AT), exp=int(w.AT) + 3600)

    monkeypatch.setattr(port, "mandate_record", bridge)
    assert mandate.offer(w.signed(mandate_obj(home="home", coordinator="harbor")),
                         w.AT, sender=w.ALICE, home="home") is True
    m, why = await mandate.current(port, float(w.AT))
    assert (m.home, m.home_id, why) == ("harbor", cid, "")
