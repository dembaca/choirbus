"""Foreign requests per person (ADR-045 points 1, 2 and 6, #1495): the record in force at a pinned host
(foreignrecord.current), as `chat-approvals` is judged, with its two rules of its own ("Nobody" only narrows,
in doubt today's rule), and the judgement of a post's sender by it. Nothing acts on a verdict yet."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import _raw, world  # noqa: F401 — the pinned host, for every test here
from test_pinning import ANN_PC, DAY, NOW, OWN, OWN_PHONE, _pin, _state, _times

from choirbus import approvallevel, follow, foreignrecord, foreignrequests as fr, keystore, ownerkeys, server
from choirbus.foreignrequests import AS_TODAY, Sender, Setting

ME, ANN = "owner", "ann"
HOME = "projekt-x"


def _record(level: str = "approved", at: int = 0, **kw: Any) -> bytes:
    """A setting that gives this home `level` with `people` (a keyword, none by default), signed `at` seconds after
    NOW by `dev` (a keyword, the owner's key by default); other keywords replace the object's."""
    dev, people = kw.pop("dev", OWN), kw.pop("people", ())
    obj = {"v": 1, "kind": fr.KIND, "signer": ME, "signer_key": dev.cred, "default": "members",
           "homes": [{"home": HOME, "level": level, "people": list(people)}], "until": NOW + at + 30 * DAY,
           **_times(NOW + at)} | kw
    return _raw(obj, dev)


def _offer(*records: bytes, sender: str = ME, now: int = NOW + 60) -> None:
    for raw in records:
        assert fr.offer(raw, sender=sender, now=now) is True
    follow.delivered(0, first=True)


def _now(at: int = 120) -> Setting:
    return asyncio.run(fr.current(NOW + at))


def _file(owner: str = ME) -> Path:
    return keystore.store_directory() / keystore.foreign_requests_entry(*(ownerkeys.installation() or ("", "")), owner)


def _restart() -> None:
    follow.reset()
    fr.reset()
    approvallevel.bind(lambda: HOME)


@pytest.fixture(autouse=True)
def host(world: SimpleNamespace) -> SimpleNamespace:  # noqa: F811
    """A host that pinned its owner and looked for a setting a day before NOW, with nothing signed yet."""
    world.state = _state(_pin(ME, OWN))
    _restart()
    follow.delivered(0, first=True)
    assert asyncio.run(fr.current(NOW - DAY)).level == AS_TODAY
    assert json.loads(_file().read_text()) == {"form": 1, "iat": NOW - DAY, "digest": ""}
    return world


# --- the record in force ------------------------------------------------------------------------------------

def test_a_signed_record_gives_this_home_its_level_and_people() -> None:
    _offer(_record("approved", people=("alice", "bob")))
    got = _now()
    assert (got.level, got.people, got.iat, got.until) == ("approved", ("alice", "bob"), NOW, NOW + 30 * DAY)


def test_without_a_record_today_s_rule_holds() -> None:
    got = _now()
    assert got.level == AS_TODAY and "no signed setting" in got.why


def test_a_new_host_takes_nobody_at_once_and_a_looser_level_only_after_a_new_signature() -> None:
    _restart()
    _file().unlink()                                         # a host without an entry
    follow.delivered(0, first=True)
    _offer(_record("nobody", at=-DAY // 2))  # signed before this host first looked (now)
    assert _now().level == "nobody"
    _restart()
    _file().unlink()
    follow.delivered(0, first=True)
    _offer(_record("approved", at=-DAY // 2, people=("alice",)))
    assert _now().level == AS_TODAY and "signed before" in _now().why
    _offer(_record("approved", at=200, people=("alice",)))  # "Renew": signed after the first look
    assert _now(300).level == "approved"


def test_an_older_record_never_comes_back_but_an_older_nobody_counts() -> None:
    _offer(_record("approved", at=0), _record("members", at=10))
    assert _now().level == "members"
    _restart()
    _offer(_record("approved", at=0))                       # the carrier holds the newest back
    assert _now().level == AS_TODAY and "newer" in _now().why
    _restart()
    _offer(_record("nobody", at=5))                          # an older Nobody: it only narrows
    assert _now().level == "nobody"


def test_past_until_today_s_rule_except_nobody() -> None:
    _offer(_record("approved", until=NOW + 100))
    assert _now(200).level == AS_TODAY and "ended" in _now(200).why
    _offer(_record("nobody", at=10, until=NOW + 110))
    assert _now(200).level == "nobody"


def test_a_record_of_another_person_or_another_key_does_not_count() -> None:
    _offer(_record("nobody", signer=ANN), sender=ANN)
    assert _now().level == AS_TODAY
    _offer(_record("nobody", dev=ANN_PC))
    assert _now().level == AS_TODAY


def test_an_unknown_level_counts_as_people_i_approve_with_its_people_and_a_notice() -> None:
    _offer(_record("later", people=("alice",)))
    got = _now()
    assert (got.level, got.people) == ("approved", ("alice",)) and got.act and "update this host" in got.why
    shown = asyncio.run(fr.info(NOW + 120))
    assert shown["level"] == "approved" and "update this host" in shown["why"]


def test_an_unpinned_host_or_no_attested_home_is_today_s_rule(host: SimpleNamespace) -> None:
    _offer(_record("nobody"))
    approvallevel.bind(lambda: "")
    assert _now().level == AS_TODAY
    approvallevel.bind(lambda: HOME)
    host.state = _state()
    assert _now().level == AS_TODAY


def test_a_carrier_not_read_waits_only_where_the_store_knows_a_record(monkeypatch: pytest.MonkeyPatch) -> None:
    follow.lost()
    assert not _now().wait                                   # nothing known: today's rule, no wait
    follow.delivered(0, first=True)
    _offer(_record("approved"))
    assert _now().level == "approved"
    follow.lost()
    assert _now().wait
    clock = [0.0]
    monkeypatch.setattr(foreignrecord.time, "monotonic", lambda: clock[0])
    foreignrecord._carrier.clear()
    for at in range(0, foreignrecord.WAIT_SEC, 60):
        clock[0] = at
        assert _now().wait
    clock[0] = foreignrecord.WAIT_SEC
    got = _now()
    assert not got.wait and got.level == AS_TODAY and "15 minutes" in got.why


def test_a_verified_nobody_holds_also_past_the_wait_for_the_carrier(monkeypatch: pytest.MonkeyPatch) -> None:
    _offer(_record("nobody"))
    assert _now().level == "nobody"
    follow.lost()
    clock = [0.0]
    monkeypatch.setattr(foreignrecord.time, "monotonic", lambda: clock[0])
    assert _now().level == "nobody"
    clock[0] = foreignrecord.WAIT_SEC + 1
    assert _now().level == "nobody"                          # never "as today" while the Nobody verifies


def test_a_verified_nobody_holds_while_the_login_store_cannot_be_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """The record's entry in the login store locked, not writable or unknown (`_remember` in doubt) in a process
    that never judged the Nobody before: it holds at once and past WAIT_SEC, never "as today" (ADR-045 point 1)."""
    def unusable(*_a: Any) -> Any:
        raise approvallevel._Doubt("another process holds the lock of the entry in the login store")
    monkeypatch.setattr(foreignrecord, "_remember", unusable)
    _offer(_record("nobody"))
    assert foreignrecord._last is None  # this process never judged a record yet
    clock = [0.0]
    monkeypatch.setattr(foreignrecord.time, "monotonic", lambda: clock[0])
    assert _now().level == "nobody"
    clock[0] = foreignrecord.WAIT_SEC + 1
    assert _now().level == "nobody"


def test_a_nobody_of_the_future_does_not_count_also_while_the_login_store_cannot_be_used(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """A Nobody whose `iat` lies past this host's clock (beyond SKEW_SEC) counts for nothing; with the login store
    in doubt too, in a process that judged nothing yet, it never holds by the doubt's way either."""
    def unusable(*_a: Any) -> Any:
        raise approvallevel._Doubt("another process holds the lock of the entry in the login store")
    future = foreignrecord.signedobj.SKEW_SEC + 3600
    _offer(_record("nobody", at=future))
    assert _now().level != "nobody"
    assert "future" in _now().why
    monkeypatch.setattr(foreignrecord, "_remember", unusable)
    clock = [0.0]
    monkeypatch.setattr(foreignrecord.time, "monotonic", lambda: clock[0])
    clock[0] = foreignrecord.WAIT_SEC + 1
    assert _now().level != "nobody"


def test_a_record_of_the_future_hides_no_nobody_from_before_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A record whose `iat` lies past this host's clock says "as today" by itself; a verified Nobody before it
    still holds, also while the login store cannot be used."""
    _offer(_record("nobody", at=5))
    _offer(_record("approved", at=foreignrecord.signedobj.SKEW_SEC + 3600))
    assert _now().level == "nobody"

    def unusable(*_a: Any) -> Any:
        raise approvallevel._Doubt("another process holds the lock of the entry in the login store")
    monkeypatch.setattr(foreignrecord, "_remember", unusable)
    assert _now().level == "nobody"


def test_beside_a_record_of_the_future_an_older_one_only_narrows() -> None:
    """An older "approved" beside it releases nothing (today's rule, as for the future record alone); two older
    records of one second of which only one says Nobody are no Nobody, as without the future one."""
    future = foreignrecord.signedobj.SKEW_SEC + 3600
    _offer(_record("approved", at=5))
    _offer(_record("approved", at=future))
    got = _now()
    assert got.level != "approved" and "future" in got.why
    _offer(_record("nobody", at=7))
    _offer(_record("approved", people=("bob",), at=7))
    assert _now().level != "nobody"
    _offer(_record("nobody", at=9))
    assert _now().level == "nobody"


def test_a_read_carrier_starts_the_next_wait_anew_also_while_nobody_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(foreignrecord.time, "monotonic", lambda: clock[0])
    _offer(_record("approved"))
    follow.lost()
    for at in range(0, foreignrecord.WAIT_SEC, 60):
        clock[0] = at
        assert _now().wait                                   # the wait starts at 0
    follow.delivered(0, first=True)
    _offer(_record("nobody", at=10))
    assert _now().level == "nobody"                          # read to its end, on the Nobody path
    _offer(_record("approved", at=20))
    clock[0] = foreignrecord.WAIT_SEC + 5                    # no silence that would end the first wait by itself
    follow.lost()
    assert _now().wait                                       # a new wait, not one over at once


def test_the_carrier_takes_the_record_beside_the_other_kinds() -> None:
    from choirbus import natsbus

    assert natsbus._take_trust_object(_record("nobody"), ME) is True
    follow.delivered(0, first=True)
    assert _now().level == "nobody"


def test_bus_info_shows_the_setting_and_the_presence_its_number() -> None:
    _offer(_record("approved", people=("alice",)))
    got = asyncio.run(fr.info(NOW + 120))
    assert got["level"] == "approved" and got["approved"] == 1 and "effect" not in got
    assert asyncio.run(foreignrecord.stated(NOW + 120)) == {"iat": NOW}  # RT-6.63: the record in force
    client: Any = SimpleNamespace()
    shown = asyncio.run(server._home_records(client, "me"))["foreign_requests"]
    assert shown["level"] == "as-today"  # by the real clock NOW is ahead: today's rule


@pytest.mark.parametrize("read", ["keys", "records"])
def test_a_setting_counts_only_once_everything_before_it_is_read(read: str, host: SimpleNamespace,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63 step 4: whether the carrier was read to its end is asked before the keys and the records are read. What
    ends the replay while they are read is not among them, so that judgement still waits and the next one counts."""
    _offer(_record("approved", people=("alice",)))
    assert _now().level == "approved"
    _restart()
    module, name = {"keys": (approvallevel.trust, "load"), "records": (foreignrecord, "_newest")}[read]
    real, came = getattr(module, name), []

    def then_the_rest_comes(*a: Any, **kw: Any) -> Any:
        got = real(*a, **kw)
        if not came:
            came.append(1)
            if read == "keys":
                host.state = _state(_pin(ME, OWN, keys=(OWN_PHONE,)))
                _offer(_record("approved", at=30, people=("bob",), dev=OWN_PHONE), now=NOW + 100)
            else:
                _offer(_record("approved", people=("alice",)))
        return got
    monkeypatch.setattr(module, name, then_the_rest_comes)
    got = _now()
    assert came and got.wait and got.level == AS_TODAY and not got.sure
    assert (_now().level, _now().people) == ("approved", ("bob",) if read == "keys" else ("alice",))


# --- the judgement --------------------------------------------------------------------------------------------

AT = {lv: Setting(lv, ("alice",)) for lv in ("nobody", "approved", "members")}
TODAY = Setting()


@pytest.mark.parametrize("case", [
    (AT["approved"], Sender("person", "-"), ME, False, fr.REFUSE),               # bound to nobody: always
    (TODAY, Sender("person", "-"), ME, False, fr.REFUSE),
    (AT["nobody"], Sender("agent", ME), ME, False, fr.OUTSIDE),                  # own agents are never foreign
    (AT["nobody"], Sender("agent", "carl", outside="a followed task"), ME, False, fr.OUTSIDE),
    (AT["nobody"], Sender("agent", "carl"), "", False, AS_TODAY),               # the owner cannot be read
    (TODAY, Sender("agent", "carl"), ME, False, AS_TODAY),                       # no record: as today
    (Setting(wait=True), Sender("agent", "carl"), ME, False, fr.HOLD),          # the carrier not read
    (AT["approved"], Sender("agent", ""), ME, False, fr.WAIT),                  # its attestation unread: waits
    (AT["nobody"], Sender("person", "alice"), ME, False, fr.HOLD),
    (AT["nobody"], Sender("agent", "carl", member=True), ME, False, fr.HOLD),
    (AT["approved"], Sender("person", "alice"), ME, False, fr.REQUEST_OK),
    (AT["approved"], Sender("agent", "alice"), ME, False, fr.REQUEST_OK),       # an approved person's agent
    (AT["approved"], Sender("person", "carl"), ME, False, fr.HOLD_ASK),
    (AT["approved"], Sender("agent", "carl", member=True), ME, False, fr.HOLD_ASK),  # an agent of the home: asked too
    (AT["approved"], Sender("person", "carl", fyi=True), ME, False, fr.HOLD),
    (AT["approved"], Sender("person", "alice", refused_iat=NOW), ME, False, fr.HOLD),  # no newer record than at the No
    (AT["members"], Sender("agent", "carl", member=True), ME, False, fr.REQUEST_OK),
    (AT["members"], Sender("agent", "carl", member=True), ME, True, fr.HOLD_ASK),  # public: as approved
    (AT["members"], Sender("person", "carl", member=True), ME, False, fr.HOLD_ASK),  # persons not yet
    (AT["members"], Sender("agent", "carl"), ME, False, fr.HOLD_ASK),
])
def test_the_judgement(case: tuple[Setting, Sender, str, bool, str]) -> None:
    setting, sender, owner, public, verdict = case
    assert fr.judge(setting, sender, owner, public=public).verdict == verdict
