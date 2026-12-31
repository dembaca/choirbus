"""RT-6.64 (#1494): "Accept foreign requests from" without a signature. It counts while no key of the person was ever
pinned, holds on after the first passkey only as the record noted here, and a signed one always wins."""
from __future__ import annotations

import asyncio
import fcntl
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import unsigned_world as w
from test_ownerkeys import _pin_line
from test_pinning import OWN_PHONE
from unsigned_world import ALICE, AT, BOB, DAY, ENTRY, FRIEND, HOME, NOW, OWN, SIGNED_ENTRY

from choirbus import (approvallevel, follow, foreignask, foreignhold, foreignmark, foreignrecord as rec, foreignrequests as fr,
                      foreignterm, foreignunsigned, keystore, natsbus, ownerkeys, signedobj, unsigned)

TODAY = fr.AS_TODAY


@pytest.fixture(autouse=True)
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    folder = w.begin(tmp_path, monkeypatch)
    yield folder
    while LOCKS:
        if (handle := LOCKS.pop()) is not None:
            keystore.HostFile(folder).unlock(handle)
    follow.reset()
    rec.reset()


def _digest(raw: bytes) -> str:
    return signedobj.digest(signedobj.unb64u(signedobj.loads(raw)["object"]))


def _held(got: rec.Setting) -> bool:
    """In doubt: held, no ask, no level."""
    return got.wait and got.level == TODAY and not got.record and not got.sure


APPROVED = w.bare(w.requests_obj("approved", 0, FRIEND))
MEMBERS = w.bare(w.requests_obj("members", 20))


# --- rules 2 and 6: while never pinned ------------------------------------------------------------------------------

@pytest.mark.parametrize("level", signedobj.FOREIGN_LEVELS)
def test_each_level_counts_while_no_key_was_ever_pinned(level: str, host: Path) -> None:
    raw = w.bare(w.requests_obj(level, 0, FRIEND))
    assert w.send(raw) == [True]
    got = w.setting()
    assert (got.level, got.people, got.iat, got.until, got.home) == (level, (FRIEND,), NOW, NOW + 30 * DAY, HOME)
    assert got.unsigned and got.record == raw and not got.wait and not got.sure
    assert w.entry(host) == {"form": 1, "digest": _digest(raw), "iat": NOW, "until": NOW + 30 * DAY}
    assert w.entry(host, SIGNED_ENTRY) is None               # the signed records' entry is never touched
    assert w.told()["unsigned"] == "not signed: no passkey yet" and w.told()["level"] == level


@pytest.mark.parametrize("said", ["never", "listed", "", None])
def test_without_an_unsigned_record_ever_seen_nothing_changes(said: str | None, host: Path,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    """Rule 6: no doubt of any kind holds a post on a host that never saw one; `standing` is not even asked."""
    monkeypatch.setattr(ownerkeys, "standing", lambda now=None: 1 / 0)
    w.word(said)
    for _ in range(2):
        got = w.setting()
        assert (got.level, got.wait, got.unsigned) == (TODAY, False, False) and "unsigned" not in w.told()
        follow.lost()
    assert w.entry(host) is None


def test_the_newest_unsigned_one_holds_and_none_of_two_of_one_second() -> None:
    w.send(MEMBERS, APPROVED)
    assert w.setting().level == "members"
    w.send(w.bare(w.requests_obj("nobody", 20)))
    got = w.setting()
    assert got.level == TODAY and got.act and not got.sure and "same second" in got.why
    w.send(w.bare(w.requests_obj("nobody", 21)))
    assert w.setting().level == "nobody"


def _not_on_the_bus(got: rec.Setting) -> bool:
    return got.level == TODAY and got.act and not got.sure and "not on the bus" in got.why


@pytest.mark.parametrize("key", [False, True])
def test_a_newer_one_noted_that_is_not_on_the_bus_is_never_silently_as_today(key: bool, host: Path) -> None:
    """Point 2 of 38206, while never pinned and after the first passkey."""
    w.send(APPROVED, MEMBERS)
    assert w.setting().level == "members"
    w.restart("listed" if key else "never")
    if key:
        w.key_list(OWN)
    w.send(APPROVED)
    assert _not_on_the_bus(w.setting()) and "not on the bus" in w.told()["why"]
    assert (w.entry(host) or {})["digest"] == _digest(MEMBERS)
    rec.reset()
    assert _not_on_the_bus(w.setting())                       # nothing on it at all


def test_one_that_ran_out_leaves_today_s_rule_and_says_so() -> None:
    w.send(w.bare(w.requests_obj("nobody", 0, until=AT + 50)))
    assert w.setting(AT + 49).level == "nobody"
    for _ in range(2):
        got = w.setting(AT + 50)
        assert got.level == TODAY and got.sure and got.act and "unsigned setting ended on" in got.why
        w.key_list(OWN)                                       # and after the first passkey


def test_a_level_of_a_later_release_reads_as_people_i_approve() -> None:
    w.send(w.bare(w.requests_obj("later", 0, FRIEND)))
    got = w.setting()
    assert got.level == "approved" and got.act and "update this host" in got.why and got.unsigned


# --- in doubt: held, bounded ------------------------------------------------------------------------------------------

def _write(host: Path, name: str, text: str) -> None:
    host.mkdir(mode=0o700, parents=True, exist_ok=True)
    (host / name).write_text(text)
    (host / name).chmod(0o600)


LOOK_SEC = 60  # a held post is judged more often still, so the doubt is one (foreignterm.GAP_SEC)
LOCKS: list[Any] = []  # held until the test ends


def _memory_lock(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The keys' memory has a lock file of its own form (ownerkeys), held by another process."""
    host.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(host / (ownerkeys.memory_name() + ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    LOCKS.append(fd)


DOUBTS: dict[str, Callable[[Path, pytest.MonkeyPatch], Any]] = {
    "the attestation says nothing": lambda h, m: w.word(""),
    "no valid attestation": lambda h, m: w.word(None),
    "the attested owner is another": lambda h, m: ownerkeys.bind(lambda: BOB, lambda: ALICE),
    "the carrier not read": lambda h, m: follow.lost(),
    "a memory's lock is held": _memory_lock,
    "the entry's lock is held": lambda h, m: LOCKS.append(keystore.HostFile(h).try_lock(ENTRY)),
    "the entry does not decode": lambda h, m: _write(h, ENTRY, "{}"),
    "the entry of another form": lambda h, m: _write(h, ENTRY, '{"digest":"x","form":1,"iat":1,"until":2}'),
    "the signed entry does not decode": lambda h, m: _write(h, SIGNED_ENTRY, "{}"),
    "no home attested": lambda h, m: approvallevel.bind(lambda: ""),
    "a signed one came": lambda h, m: w.send(w.signed(w.requests_obj("nobody", -500))),
    "the judgement fails": lambda h, m: m.setattr(foreignunsigned, "_judge", lambda *a: 1 / 0),
    "the entry cannot be written": lambda h, m: m.setattr(keystore.HostFile, "save", _full),
}


def _full(*_a: Any) -> None:
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("known", [False, True])
@pytest.mark.parametrize("what", sorted(DOUBTS))
def test_in_doubt_it_does_not_count_and_posts_are_held_for_a_bounded_time(what: str, known: bool, host: Path,
                                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """`known`: the record counted before, so the doubt follows a certain answer."""
    monkeypatch.setattr(approvallevel, "LOCK_SEC", 0.0)
    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.0)
    w.send(APPROVED)
    if known:
        assert w.setting().level == "approved"
        w.send(MEMBERS)
    DOUBTS[what](host, monkeypatch)
    clock = _clock(monkeypatch)
    got = w.setting()
    assert _held(got) and got.unsigned and got.why and w.told()["wait"] is True
    assert _held(_lasts(clock, rec.WAIT_SEC - 1))
    clock[0] += 1
    _today_for_good(w.setting())


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The monotonic clock the doubts' terms go by; the wall clock stands still at AT."""
    clock = [1000.0]
    monkeypatch.setattr(foreignterm.time, "monotonic", lambda: clock[0])
    return clock


def _lasts(clock: list[float], sec: float, now: int = AT) -> rec.Setting:
    """The setting after the doubt lasted `sec` more, looked at all the while, as a held post's timer does."""
    end = clock[0] + sec
    while clock[0] < end:
        clock[0] = min(clock[0] + LOOK_SEC, end)
        got = w.setting(now)
    return got


def _today_for_good(got: rec.Setting) -> None:
    assert (got.level, got.wait, got.act, got.sure) == (TODAY, False, True, False) and "15 minutes" in got.why


def test_a_doubt_that_passes_counts_at_the_next_use_and_the_next_doubt_waits_anew(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _clock(monkeypatch)
    w.send(APPROVED)
    for _ in range(3):
        w.word(None)
        assert _held(w.setting()) and _held(_lasts(clock, rec.WAIT_SEC - 1))
        w.word("never")
        assert w.setting().level == "approved"


def test_a_doubt_after_nothing_unsigned_was_there_waits_anew(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One look at which no unsigned record is known, the entry away for a moment, ends the term before it."""
    w.send(APPROVED)
    assert w.setting().level == "approved"                    # noted
    unsigned.reset(unsigned.REQUESTS)
    w.word(None)
    clock = _clock(monkeypatch)
    assert _held(w.setting()) and _held(_lasts(clock, rec.WAIT_SEC - 120))
    (host / ENTRY).rename(host / "away")
    clock[0] += 30
    assert not w.setting().wait
    (host / "away").rename(host / ENTRY)
    clock[0] += 30
    assert _held(w.setting()) and _held(_lasts(clock, rec.WAIT_SEC - 1))


@pytest.mark.parametrize("before", [foreignterm.GAP_SEC, rec.WAIT_SEC + 1], ids=["within the wait", "past it"])
def test_after_a_quiet_time_the_next_request_waits_the_whole_time_again(before: float,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """The doubt lasts, but no request was judged for long: the next one is not cut short by the first one's wait."""
    clock = _clock(monkeypatch)
    w.word(None)
    w.send(APPROVED)
    assert _held(w.setting()) and _held(_lasts(clock, before)) is (before < rec.WAIT_SEC)
    clock[0] += 2 * rec.WAIT_SEC
    assert _held(w.setting()) and _held(_lasts(clock, rec.WAIT_SEC - 1))
    _today_for_good(_lasts(clock, 1))


def test_what_is_only_shown_starts_no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """bus_info and the heartbeat's presence, through a doubt in which no request came."""
    clock = _clock(monkeypatch)
    w.word(None)
    w.send(APPROVED)
    for _ in range(2 * rec.WAIT_SEC // LOOK_SEC):
        assert w.told()["wait"] is True and asyncio.run(rec.stated(AT)) is None
        clock[0] += LOOK_SEC
    assert _held(w.setting()) and _held(_lasts(clock, rec.WAIT_SEC - 1))


NOBODY = w.bare(w.requests_obj("nobody", 10))


def _a_long_doubt(monkeypatch: pytest.MonkeyPatch, now: int = AT) -> rec.Setting:
    """The setting at the end of a doubt much longer than one is held for."""
    with monkeypatch.context() as m:
        clock = _clock(m)
        w.setting(now)
        return _lasts(clock, 2 * rec.WAIT_SEC, now)


@pytest.mark.parametrize("what", sorted(DOUBTS))
def test_a_nobody_found_in_force_holds_through_every_doubt_until_its_end(what: str, host: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approvallevel, "LOCK_SEC", 0.0)
    monkeypatch.setattr(ownerkeys, "LOCK_SEC", 0.0)
    w.send(NOBODY)
    assert w.setting().level == "nobody"
    if what == "the entry cannot be written":
        w.send(w.bare(w.requests_obj("members", 20)))         # only a new record is written
    DOUBTS[what](host, monkeypatch)
    got = _a_long_doubt(monkeypatch)
    assert (got.level, got.wait, got.unsigned) == ("nobody", False, True) and got.why
    assert w.told()["level"] == "nobody" and "holds on" in w.told()["unsigned"]
    assert _a_long_doubt(monkeypatch, got.until - 1).level == "nobody"
    foreignunsigned._sure()
    assert _a_long_doubt(monkeypatch, got.until).level == TODAY


def test_a_nobody_never_found_in_force_is_held_for_a_bounded_time(monkeypatch: pytest.MonkeyPatch) -> None:
    w.word(None)
    w.send(NOBODY)
    _today_for_good(_a_long_doubt(monkeypatch))
    w.word("never")
    assert w.setting().level == "nobody"
    w.restart(None)                                           # a new process has judged nothing
    w.send(NOBODY)
    _today_for_good(_a_long_doubt(monkeypatch))


def test_a_newer_record_found_in_force_ends_a_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(NOBODY)
    assert w.setting().level == "nobody"
    w.word(None)
    w.send(MEMBERS)
    assert _a_long_doubt(monkeypatch).level == "nobody"       # not judged yet
    w.word("never")
    assert w.setting().level == "members"
    w.word(None)
    _today_for_good(_a_long_doubt(monkeypatch))


def test_a_nobody_holds_for_no_other_home(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(NOBODY)
    assert w.setting().level == "nobody"
    approvallevel.bind(lambda: "elsewhere")
    w.word(None)
    _today_for_good(_a_long_doubt(monkeypatch))


def test_a_nobody_holds_not_against_a_known_signed_record(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(NOBODY)
    assert w.setting().level == "nobody"
    _first_passkey()
    w.send(w.signed(w.requests_obj("members", 61)))
    assert w.setting().level == "members" and not w.setting().unsigned
    follow.lost()                                             # the signed one's own doubt, by its own rules
    got = _a_long_doubt(monkeypatch)
    assert (got.level, got.wait, got.unsigned) == (TODAY, False, False)
    assert foreignunsigned._last is None


def test_a_newer_record_that_ran_out_ends_a_nobody_too(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(NOBODY)
    assert w.setting().level == "nobody"
    w.send(w.bare(w.requests_obj("members", 20, until=AT + 50)))
    assert w.setting(AT + 60).level == TODAY and "ended on" in w.setting(AT + 60).why
    w.word(None)
    _today_for_good(_a_long_doubt(monkeypatch, AT + 60))


@pytest.mark.parametrize("what", ["the first passkey", "a fixed pin that cannot be read"])
def test_a_nobody_holds_not_once_it_is_certain_that_no_unsigned_record_counts(what: str, host: Path,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(NOBODY)
    assert w.setting().level == "nobody"
    (host / ENTRY).unlink()
    if what == "the first passkey":
        _first_passkey()
    else:
        monkeypatch.setenv("CB_OWNER_PIN", "no pin line")
    assert w.setting().level == TODAY and foreignunsigned._last is None


# --- rule 5: after the first passkey ----------------------------------------------------------------------------------

def _first_passkey(added: int = NOW + 60) -> None:
    w.word("listed")
    w.key_list(OWN, added=added, iat=NOW + 60)


def test_it_holds_on_after_the_first_passkey_and_a_restart_and_nothing_newer_replaces_it(host: Path) -> None:
    w.send(APPROVED)
    assert w.setting().level == "approved"
    noted = w.entry(host)
    _first_passkey()
    for restarted in (False, True):
        if restarted:
            w.restart("listed")
            w.key_list(OWN, added=NOW + 60, iat=NOW + 60)
            w.send(APPROVED)
        w.send(MEMBERS, w.bare(w.requests_obj("nobody", 90)))
        got = w.setting()
        assert (got.level, got.people, got.iat, got.unsigned) == ("approved", (FRIEND,), NOW, True)
        assert "before the first passkey" in w.told()["unsigned"]
        assert w.entry(host) == noted                         # frozen
    assert w.setting(NOW + 30 * DAY - 1).level == "approved"
    got = w.setting(NOW + 30 * DAY)
    assert got.level == TODAY and "ended on" in got.why


@pytest.mark.parametrize("dropped", [False, True], ids=["late", "dropped"])
def test_it_holds_on_while_the_key_list_is_not_read(dropped: bool, host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The key list, read or not, changes nothing about the noted record: no doubt, so no 15 minutes and then today's rule.
    Dropped: before the login was known, on a host that remembers no key (RT-6.55 step 5a)."""
    w.send(APPROVED)
    assert w.setting().level == "approved"
    _first_passkey()
    assert w.setting().unsigned and w.trust.load().pinned
    w.restart("listed")
    if dropped:
        ownerkeys._dropped.add(ALICE)
        for f in host.glob("owner_keys*"):
            f.unlink()
        assert w.trust.load().problem == ownerkeys.DROPPED
    w.send(APPROVED)
    assert w.trust.load().unread
    got = _a_long_doubt(monkeypatch)
    assert (got.level, got.wait, got.unsigned) == ("approved", False, True)


def test_it_holds_on_when_every_passkey_is_gone_again() -> None:
    w.send(APPROVED)
    assert w.setting().level == "approved"
    _first_passkey()
    ownerkeys.offer(w._rec(removed={OWN.cred: NOW + 70}, anchor=ALICE, iat=NOW + 70), ALICE, 2, AT)
    assert w.trust.load().problem and w.setting().level == "approved"
    client = SimpleNamespace(own_attestation=lambda: SimpleNamespace(owner_anchor=ALICE, owner_name="alice"))
    assert foreignask.owner(client) == ("", "")              # nobody may answer an ask there
    assert foreignask.judged_owner(client, w.setting()) == ALICE
    assert foreignask.judged_owner(client, rec.Setting()) == ""


def test_it_holds_on_where_the_fixed_pin_names_another_person(monkeypatch: pytest.MonkeyPatch) -> None:
    w.send(APPROVED)
    assert w.setting().level == "approved"
    monkeypatch.setenv("CB_OWNER_PIN", _pin_line(OWN, anchor=BOB))
    client = SimpleNamespace(own_attestation=lambda: SimpleNamespace(owner_anchor=ALICE, owner_name="alice"))
    got = w.setting()
    assert w.trust.load().pinned and (got.level, got.unsigned) == ("approved", True)
    assert foreignask.owner(client) == ("", "")              # nobody is asked
    assert foreignask.judged_owner(client, got) == ALICE
    assert foreignask.judged_owner(client, rec.Setting()) == ""


@pytest.mark.parametrize("first", ["the passkey", "listed", "an empty key list"])
def test_a_host_without_the_entry_takes_none_once_a_key_was_there(first: str, host: Path) -> None:
    {"the passkey": _first_passkey, "listed": lambda: w.word("listed"), "an empty key list": w.key_list}[first]()
    w.send(APPROVED)
    got = w.setting()
    assert got.level == TODAY and not got.wait and not got.unsigned and w.entry(host) is None
    assert "signs it with a passkey" in w.told()["unsigned"]


def test_bus_info_names_the_note_last_and_for_the_person_alone(host: Path) -> None:
    w.key_list()
    w.restart()
    w.send(APPROVED)
    why = w.told()["unsigned"]
    assert why.index("signs it with a passkey") < why.index("ever_pinned_") and "never you" in why
    assert w.setting().level == TODAY and not w.setting().wait


# --- rule 3: a signed one always wins ------------------------------------------------------------------------------------

def test_the_first_signed_one_counts_at_once_on_a_host_that_went_by_an_unsigned_one(host: Path) -> None:
    """Point 1 of 38206: signed right after the passkey was made, before this host first looked with it."""
    w.send(w.bare(w.requests_obj("nobody", 100)))
    assert w.setting().level == "nobody"
    _first_passkey(added=NOW + 60)
    w.send(w.signed(w.requests_obj("approved", 65, FRIEND)))  # a lower number than the unsigned one's
    got = w.setting()
    assert (got.level, got.people, got.iat, got.unsigned) == ("approved", (FRIEND,), NOW + 65, False)
    assert w.entry(host) is None and "unsigned" not in w.told()


@pytest.mark.parametrize("added,start", [(NOW + 60, NOW), (NOW + 10 ** 6, AT), (NOW - 9 * DAY, NOW - 9 * DAY - 60), (5, 0)])
def test_where_the_signed_memory_starts(added: int, start: int, host: Path) -> None:
    w.send(APPROVED)
    assert w.setting().level == "approved"
    _first_passkey(added)
    w.setting()
    assert w.entry(host, SIGNED_ENTRY) == {"form": 1, "iat": start, "digest": ""}


def test_a_new_host_s_signed_memory_starts_now(host: Path) -> None:
    _first_passkey()
    w.send(APPROVED, w.signed(w.requests_obj("approved", 65, FRIEND)))
    got = w.setting()
    assert w.entry(host, SIGNED_ENTRY) == {"form": 1, "iat": AT, "digest": ""}
    assert got.level == TODAY and "signed before" in got.why and not got.unsigned


@pytest.mark.parametrize("end", ["deleting fails", "the signed one ran out", "withheld after a restart"])
def test_once_a_signed_one_was_known_no_unsigned_one_counts_again(end: str, host: Path,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """Point 3 of 38206."""
    w.send(APPROVED)
    assert w.setting().level == "approved"
    noted = (host / ENTRY).read_text()
    _first_passkey()
    if end == "deleting fails":
        monkeypatch.setattr(keystore.HostFile, "delete", _full)
    w.send(w.signed(w.requests_obj("members", 65, until=AT + 50)))
    assert w.setting().level == "members"
    assert (host / ENTRY).exists() is (end == "deleting fails")
    _write(host, ENTRY, noted)
    if end == "withheld after a restart":
        w.restart("listed")
        w.key_list(OWN, added=NOW + 60, iat=NOW + 60)
        w.send(APPROVED)
        got = w.setting()
        assert got.level == TODAY and got.act and "did not come here" in got.why
    got = w.setting(AT + 50)
    assert got.level == TODAY and not got.unsigned


def test_a_signed_nobody_counts_on_beside_newer_unsigned_ones() -> None:
    _first_passkey(added=NOW - DAY)
    w.setting(NOW + 1)
    w.send(w.signed(w.requests_obj("nobody", 10)))
    assert w.setting().level == "nobody"
    w.send(w.bare(w.requests_obj("members", 50)), w.bare(w.requests_obj("approved", 55, BOB)))
    assert w.setting().level == "nobody" and not w.setting().unsigned
    follow.lost()
    assert w.setting().level == "nobody"


def test_a_forged_signed_one_ends_nothing_where_the_keys_can_be_used() -> None:
    w.send(APPROVED)
    assert w.setting().level == "approved"
    _first_passkey()
    w.send(w.signed(w.requests_obj("members", 80), OWN_PHONE))
    assert w.setting().level == "approved"
    rec._dropped = NOW + 80                                   # one this host could not keep: it may be the owner's
    assert _held(w.setting())


# --- rule 2: once per judgement, never kept --------------------------------------------------------------------------------

def test_the_question_is_asked_once_per_judgement_and_never_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[int] = []
    real = ownerkeys.standing
    monkeypatch.setattr(ownerkeys, "standing", lambda now=None: (asked.append(1), real(now))[1])
    w.send(APPROVED)
    for n in range(1, 4):
        assert w.setting().level == "approved" and len(asked) == n
    w.word("")
    assert _held(w.setting())


def test_while_the_last_message_is_taken_the_answer_is_still_unsure_and_the_next_use_counts(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """`follow.delivered` follows the record itself (natsbus._on_trust_msg): nothing judges it as it arrives."""
    follow.reset()
    during: list[rec.Setting] = []
    real = natsbus._take_trust_object

    def take(data: bytes, sender: str, home: str = "", written: float = 0.0) -> bool:
        got = real(data, sender, home, written)
        during.append(rec._holds(AT, 0.0))
        return got
    monkeypatch.setattr(natsbus, "_take_trust_object", take)
    bus = SimpleNamespace(name="agent-a", _later_login=False)
    msg = SimpleNamespace(reply=f"$JS.ACK.TRUST.agent-a_trust.1.1.1.{NOW}000000000.0", data=APPROVED,
                          subject=f"trust.{HOME}.{ALICE}")
    asyncio.run(natsbus.NatsBus._on_trust_msg(bus, msg))  # type: ignore[arg-type]
    assert _held(during[0]) and w.setting().level == "approved"


@pytest.mark.parametrize("noted", [False, True])
def test_a_setting_counts_only_once_everything_before_it_is_read(noted: bool, host: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.64: an older one counts not, and is not noted, while the newer one arrives and ends the replay."""
    if noted:
        w.send(APPROVED, MEMBERS)
        assert w.setting().level == "members"
        w.restart()
    follow.reset()
    w.send(APPROVED)
    before, real, came = w.entry(host), unsigned.requests, []

    def then_the_rest_comes(*a: Any, **kw: Any) -> Any:
        got = real(*a, **kw)
        if not came:
            came.append(1)
            w.send(MEMBERS)
            follow.delivered(0, first=True)
        return got
    monkeypatch.setattr(unsigned, "requests", then_the_rest_comes)
    got = w.setting()
    assert came and _held(got) and w.entry(host) == before
    assert w.setting().level == "members"


# --- rule 8: the ask, its mark and its answers -------------------------------------------------------------------------------

def _mark(setting: rec.Setting) -> foreignmark.Mark:
    line = foreignmark.mark_line(foreignmark.Mark("person", "mallory", HOME, f"n1:{HOME}:7", setting.iat, setting.record))
    card = {"scope": foreignmark.MARK_SCOPE, "kind": "question", "class": "approach", "action": "",
            "answers": list(foreignmark.ANSWERS), "object": f"n1:{HOME}:7", "context": "x\n" + line}
    got = foreignmark.read_mark(card)
    assert got is not None
    return got


def test_the_mark_carries_an_unsigned_record_and_the_answers_count_as_with_a_signed_one() -> None:
    w.send(APPROVED)
    m = _mark(w.setting())
    assert m.record == APPROVED and foreignmark.yes_here_offered(m)
    assert fr.answered(0, m, w.setting(), "mallory") == "once"  # no newer record: this post alone
    made = foreignmark.approve_here(unsigned.parse(m.record).obj, HOME, "mallory", NOW + 30)
    w.send(w.bare(w.requests_obj() | made))
    assert w.setting().people == (FRIEND, "mallory")
    assert [fr.answered(n, m, w.setting(), "mallory") for n in range(3)] == ["yes_here", "once", "no"]
    assert fr.answered(0, m, w.setting(), "somebody") == ""
    w.word(None)
    assert fr.answered(0, m, w.setting(), "mallory") == "once"  # in doubt: never more than this post


def test_an_unsigned_yes_and_here_after_the_first_passkey_is_only_once() -> None:
    w.send(APPROVED)
    m = _mark(w.setting())
    _first_passkey()
    w.setting()
    w.send(w.bare(w.requests_obj("approved", 80, FRIEND, "mallory")))
    assert w.setting().people == (FRIEND,) and fr.answered(0, m, w.setting(), "mallory") == "once"


def test_the_presence_states_the_number_of_the_unsigned_one_in_force() -> None:
    w.send(APPROVED)
    assert asyncio.run(rec.stated(AT)) == {"iat": NOW}
    w.word(None)
    assert asyncio.run(rec.stated(AT)) is None


@pytest.mark.parametrize("doubt", [False, True])
def test_the_mark_for_lost_nos_holds_the_number_of_an_unsigned_record_too(doubt: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63, #1545: a record whose number is ahead of this host's clock ends no mark set while it was in force, also
    where it cannot be judged at that moment."""
    foreignhold.reset()
    w.send(MEMBERS)
    assert w.setting().iat == NOW + 20
    if doubt:
        w.word(None)
        assert _held(w.setting())
    foreignhold._store().save(foreignhold._name(), "{ broken")
    foreignhold._forget()
    monkeypatch.setattr(foreignhold.time, "time", lambda: NOW + 5.0)
    assert foreignhold.nos_lost() == NOW + 20
