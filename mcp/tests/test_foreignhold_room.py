"""A "No" that falls out of the store for want of room leaves the mark that "No"s are lost (RT-6.63 step 5, #1545):
until a record signed after it is in force, approved people and home members are asked about."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import FRIEND, HOME, Client, _arrive, _event, _setting, gatehost  # noqa: F401
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401
from test_pinning import NOW

from choirbus import foreignarrival, foreignform, foreignhold, foreignrecord, natsbus

LOST, NOS_MAX = foreignform.LOST, foreignform.NOS_MAX
CARL = natsbus.agent_name("carl", "U" + "B" * 55)  # an agent whose owner is `carl` (test_foreigngate.Client)


def _nos(count: int, first: int) -> dict[str, tuple[int, int]]:
    """`count` "No"s, one a second from `first` on."""
    return {f"p{n} {HOME}": (first + n, 1) for n in range(count)}


def _bytes_for(count: int, first: int) -> int:
    return len(foreignform._encode(foreignform._State({}, _nos(count, first))))


def _pruned(nos: dict[str, tuple[int, int]], now: int) -> dict[str, tuple[int, int]]:
    return foreignform._pruned(foreignform._State({}, nos), now).nos


def test_the_newest_no_past_the_count_gives_the_mark_its_time() -> None:
    now = int(time.time())
    first = now - 1000
    kept = _pruned(_nos(NOS_MAX + 3, first), now)
    assert kept.pop(LOST) == (first + 2, first + 2) and len(kept) == NOS_MAX
    assert LOST not in _pruned(_nos(NOS_MAX, first), now)                    # room for all: no mark


def test_pruned_twice_is_pruned_once() -> None:
    now = int(time.time())
    once = _pruned(_nos(NOS_MAX + 3, now - 1000), now)
    assert LOST in once and _pruned(once, now) == once


def test_a_later_mark_stays_and_an_earlier_one_gives_way() -> None:
    now = int(time.time())
    first = now - 1000
    for mark, want in ((now - 5, now - 5), (first - 5, first)):
        assert _pruned(_nos(NOS_MAX + 1, first) | {LOST: (mark, mark)}, now)[LOST] == (want, want)


def test_a_lapsed_no_sets_no_mark_and_the_mark_lapses_with_its_no() -> None:
    now = int(time.time())
    lapsed = {f"old{n} {HOME}": (now - foreignform.NO_SEC - n, 1) for n in range(3)}
    assert LOST not in _pruned(lapsed | _nos(NOS_MAX, now - 1000), now)
    kept = _pruned(_nos(NOS_MAX + 1, now - 1000), now)
    end = now - 1000 + foreignform.NO_SEC
    assert LOST in _pruned(kept, end - 1) and LOST not in _pruned(kept, end)


@pytest.mark.parametrize("room", range(0, 60, 7))
def test_an_entry_cut_to_its_size_limit_is_marked_within_it(monkeypatch: pytest.MonkeyPatch, room: int) -> None:
    """The mark takes bytes too: the entry with it is within the limit, whatever was left before."""
    now = int(time.time())
    first = now - 1000
    limit = _bytes_for(20, first) - room - 1
    monkeypatch.setattr(foreignform, "BYTES_MAX", limit)
    state = foreignform._State({}, _nos(20, first))
    foreignform._fit(state, now)
    mark = state.nos.pop(LOST)
    assert mark[0] == min(at for at, _iat in state.nos.values()) - 1          # the newest one that fell out
    state.nos[LOST] = mark
    assert len(foreignform._encode(state)) <= limit


def test_a_size_limit_below_every_entry_ends_with_the_mark_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(foreignform, "BYTES_MAX", 1)
    state = foreignform._State({}, _nos(5, now - 1000))
    foreignform._fit(state, now)
    assert state.nos == {LOST: (now - 996, now - 996)}


def test_a_lapsed_no_cut_for_size_sets_no_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(foreignform, "BYTES_MAX", _bytes_for(3, now - 1000))
    state = foreignform._State({}, {f"old {HOME}": (now - foreignform.NO_SEC, 1)} | _nos(3, now - 1000))
    foreignform._fit(state, now)
    assert set(state.nos) == set(_nos(3, 0))


def _store_reads(mark: int) -> None:
    """Read by this session, by one started anew, and after one more write: the same mark."""
    assert foreignhold.nos_lost() == mark
    foreignhold.reset()
    assert foreignhold.nos_lost() == mark
    foreignhold.dm_sent("me-agent", "hu:someone")
    foreignhold.reset()
    assert foreignhold.nos_lost() == mark


def _refuse_all(nos: dict[str, tuple[int, int]]) -> None:
    for key, (at, iat) in nos.items():
        anchor, home = key.split(" ")
        foreignhold.refuse(anchor, home, iat, now=at)


def test_the_store_reads_the_mark_it_wrote_past_the_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(foreignform, "NOS_MAX", 4)
    first = int(time.time()) - 1000
    _refuse_all(_nos(6, first))
    _store_reads(first + 1)


def test_the_store_reads_the_mark_it_wrote_past_the_size(monkeypatch: pytest.MonkeyPatch) -> None:
    first = int(time.time()) - 1000
    monkeypatch.setattr(foreignform, "BYTES_MAX", _bytes_for(6, first))
    _refuse_all(_nos(7, first))
    mark = foreignhold.nos_lost()
    assert mark >= first
    monkeypatch.setattr(foreignform, "BYTES_MAX", _bytes_for(9, first))       # room for the DM of the next write
    _store_reads(mark)


@pytest.mark.parametrize("who", [("approved", FRIEND, "alice"), ("members", CARL, "carl")])
@pytest.mark.parametrize("bound", ["count", "size"])
def test_a_person_whose_no_fell_out_is_asked_about_until_a_record_signed_after_it(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace, who: tuple[str, str, str], bound: str) -> None:
    """At "People I approve" and at "Home members", by either bound."""
    level, author, anchor = who
    people = ("alice",) if level == "approved" else ()
    client = Client()
    client.members = {CARL}
    monkeypatch.setattr(foreignhold.time, "time", lambda: NOW + 120.0)        # the clock the records are signed by
    _setting(level, people=people)
    foreignhold.refuse(anchor, HOME, NOW, now=NOW + 10)
    with monkeypatch.context() as m:
        m.setattr(foreignform, *{"count": ("NOS_MAX", 4), "size": ("BYTES_MAX", _bytes_for(5, NOW + 11))}[bound])
        _refuse_all(_nos(5, NOW + 11))
    assert not foreignhold.refused_iat(anchor, HOME)
    e = _event(author)
    assert _arrive(client, e) == foreignarrival.DECIDED and e.held_back and not e.request_ok
    assert len(gatehost.asked) == 1
    assert "no room" in asyncio.run(foreignrecord.info(NOW + 120))["warning"]
    _offer(_record(level, at=100, people=people))
    e = _event(author, 2)
    assert _arrive(client, e) == foreignarrival.DECIDED and e.request_ok
    assert "warning" not in asyncio.run(foreignrecord.info(NOW + 120))


# --- the number of the record in force, ahead of this host's clock -------------------------------------------

def _ends_with_a_higher_number(asked: list[object], number: int) -> None:
    """With the record `number` in force `alice` is held; the next number approves again."""
    assert foreignhold.nos_lost() in (0, NOW + number)
    e = _event(FRIEND)
    assert _arrive(Client(), e) == foreignarrival.DECIDED and e.held_back and not e.request_ok
    assert len(asked) == bool(foreignhold.nos_lost())                        # a kept "No" is held with no ask
    _offer(_record("approved", at=number + 1, people=("alice",)))
    e = _event(FRIEND, 2)
    assert _arrive(Client(), e) == foreignarrival.DECIDED and e.request_ok


@pytest.mark.parametrize("room", [NOS_MAX, 4])
def test_a_no_kept_or_dropped_holds_until_a_record_with_a_higher_number(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace, room: int) -> None:
    monkeypatch.setattr(foreignhold.time, "time", lambda: NOW + 120.0)
    monkeypatch.setattr(foreignform, "NOS_MAX", room)
    _offer(_record("approved", at=30, people=("alice",)))
    foreignhold.refuse("alice", HOME, NOW + 30, now=NOW + 10)
    _refuse_all(_nos(4, NOW + 11))
    assert bool(foreignhold.refused_iat("alice", HOME)) == (room == NOS_MAX)  # kept, or dropped
    _ends_with_a_higher_number(gatehost.asked, 30)


@pytest.mark.parametrize("writable", [True, False])
def test_nos_that_cannot_be_read_hold_until_a_record_with_a_higher_number(
        monkeypatch: pytest.MonkeyPatch, gatehost: SimpleNamespace, writable: bool) -> None:
    """The mark goes into the store, or into this session's own entries while the store's lock is not free."""
    _offer(_record("approved", at=30, people=("alice",)))
    assert asyncio.run(foreignrecord.current(NOW + 40)).iat == NOW + 30
    store = foreignhold._store()
    store.save(foreignhold._name(), "{ broken")
    foreignhold._forget()
    with monkeypatch.context() as m:
        m.setattr(foreignhold.time, "time", lambda: NOW + 10.0)
        if not writable:
            m.setattr(foreignhold, "LOCK_SEC", 0.0)
            m.setattr(type(store), "try_lock", lambda *_a: None)
        assert foreignhold.nos_lost() == NOW + 30
    assert (LOST in foreignhold._local.nos) != writable
    _ends_with_a_higher_number(gatehost.asked, 30)


def test_without_a_record_checked_the_mark_is_of_its_time_alone() -> None:
    foreignhold._store().save(foreignhold._name(), "{ broken")
    foreignhold._forget()
    at, iat = foreignhold.load().nos[LOST]
    assert at == iat == foreignhold.nos_lost()


def test_of_two_nos_the_later_time_and_the_higher_number_make_the_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """The older "No" has the higher number: neither is taken with the other's."""
    now = int(time.time())
    two = {f"older {HOME}": (now - 100, now + 50), f"newer {HOME}": (now - 50, now - 60)}
    assert _pruned(two | _nos(NOS_MAX, now - 40), now)[LOST] == (now - 50, now + 50)
    monkeypatch.setattr(foreignform, "BYTES_MAX", 1)
    state = foreignform._State({}, two)
    foreignform._fit(state, now)
    assert state.nos == {LOST: (now - 50, now + 50)}


def _save_mark(mark: list[int]) -> None:
    foreignhold._store().save(foreignhold._name(), json.dumps({"form": foreignform.FORM, "nos": {LOST: mark}}))
    foreignhold._forget()


def test_the_store_s_mark_and_this_session_s_give_the_later_time_and_the_higher_number() -> None:
    now = int(time.time())
    _save_mark([now - 50, now + 30])
    foreignhold._local.nos[LOST] = (now - 20, now - 20)
    assert foreignhold.load().nos[LOST] == (now - 20, now + 30) and foreignhold.nos_lost() == now + 30
    end = now - 20 + foreignform.NO_SEC                                       # it lapses by its time
    assert foreignhold.nos_lost(end - 1) and not foreignhold.nos_lost(end)


def test_a_mark_of_one_time_reads_as_that_time() -> None:
    at = int(time.time()) - 50
    _save_mark([at, at])
    _store_reads(at)
