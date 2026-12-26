"""RT-6.52 step 12, #1379: which approvals need a signature by the person's own signed setting, as this
host judges and remembers it (ADR-025's amendment of 2026-12-23, points 1, 2, 3 and 10). In doubt `all`,
an older record never comes back. What a level loosens: test_waiver.py."""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import _deliver, _obj, _raw, world  # noqa: F401 — the pinned host, for every test here
from test_pinning import ANN_PC, DAY, NOW, OWN, OWN_PHONE, _chat_approvals_obj, _pin, _state, _times

from choirbus import approvallevel, follow, keystore, natsbus, ownerkeys, pinning, server, signedobj, trust
from choirbus.approvallevel import Level

ME, ANN = "owner", "ann"  # anchors as a subject's token spells them
HOME = "projekt-x"


def _record(level: str = "host", at: int = 0, dev: Any = OWN, **kw: Any) -> bytes:
    """A setting that gives this home `level`, signed `at` seconds after NOW."""
    obj = _chat_approvals_obj(dev, **{"signer": ME, "default": "all", "homes": [{"home": HOME, "level": level}],
                                      **_times(NOW + at)} | kw)
    return _raw(obj, dev)


def _offer(*records: bytes, sender: str = ME, now: int = NOW + 60) -> None:
    for raw in records:
        assert approvallevel.offer(raw, sender=sender, now=now) is True
    follow.delivered(0, first=True)


def _now(at: int = 120) -> Level:
    return asyncio.run(approvallevel.current(NOW + at))


def _file(owner: str = ME) -> Path:
    return keystore.store_directory() / keystore.chat_approvals_entry(*(ownerkeys.installation() or ("", "")), owner)


def _entry() -> tuple[int, str]:
    doc = json.loads(_file().read_text())
    return doc["iat"], doc["digest"]


def _digest(raw: bytes) -> str:
    return pinning.parse_envelope(raw).digest


def _restart() -> None:
    """The server ends and starts again: its memory is gone, the login store stays."""
    follow.reset()
    approvallevel.reset()
    approvallevel.bind(lambda: HOME)


@pytest.fixture(autouse=True)
def host(world: SimpleNamespace) -> SimpleNamespace:  # noqa: F811
    """A host that pinned its owner and looked for a setting a day before NOW, with nothing signed yet."""
    world.state = _state(_pin(ME, OWN))
    _restart()
    asyncio.run(approvallevel.current(NOW - DAY))
    assert _entry() == (NOW - DAY, "")
    return world


# --- what holds -----------------------------------------------------------------------------------

def test_the_signed_setting_gives_this_home_its_level() -> None:
    _offer(_record("host"))
    assert _now() == Level("host", "", False, HOME, NOW + 30 * DAY, NOW, NOW)
    assert _entry() == (NOW, _digest(_record("host")))
    _offer(_record(homes=[{"home": "elsewhere", "level": "none"}], default="most", at=1))
    assert _now().level == "most"                               # the home the record does not name
    _offer(_record("all", 2))
    assert (_now().level, _now().act) == ("all", False) and "says so" in _now().why


# --- rule 1: only the owner's, by a key that counts for approvals ---------------------------------

def test_only_the_pinned_owners_record_by_a_key_that_counts_for_approvals_counts(host: SimpleNamespace) -> None:
    """Another person's record, one on the owner's subject that someone else signed, one that names the owner
    on another subject and one by a key that counts for following only: ignored, the owner's stays."""
    pin = trust.Pin(ME, ME, (OWN.key, OWN_PHONE.key), NOW + 60 * DAY, NOW - DAY, frozenset({OWN.cred}))
    host.state = _state(pin)
    _offer(_record("host"))
    _offer(_record("none", 10, ANN_PC, signer=ANN), sender=ANN)
    _offer(_record("none", 11, ANN_PC, signer=ANN))             # Ann's own on the owner's subject
    _offer(_record("none", 12), sender=ANN)                     # the owner's, not on the owner's subject
    _offer(_record("none", 12), sender="")
    _offer(_record("none", 13, ANN_PC))                         # names the owner, a key nobody pinned
    forged = json.loads(_record("none", 14))
    forged["proofs"] = json.loads(_record("none", 15))["proofs"]  # a signature over other bytes
    _offer(signedobj.canonical(forged))
    _offer(_record("none", 16, OWN_PHONE))                      # following only (RT-6.55 step 7)
    assert _now().level == "host" and _entry()[0] == NOW
    assert {c.obj["signer"] for c in approvallevel._kept[ME].values()} == {ME}  # Ann's takes no room of the owner's
    host.state = _state(_pin(ME, OWN, keys=(OWN_PHONE,)))       # once that key counts for approvals, it does
    assert _now().level == "none" and _entry()[0] == NOW + 16


# --- rule 2: in doubt all -------------------------------------------------------------------------

def test_without_a_record_or_a_home_it_is_all() -> None:
    follow.delivered(0, first=True)
    assert _now() == Level(why="no signed setting of this host's owner", home=HOME)
    _offer(_record("none"))
    approvallevel.bind(lambda: "")
    assert _now().level == "all" and "attests no home" in _now().why


def test_a_setting_that_ended_is_all() -> None:
    _offer(_record("none", until=NOW + 100))
    assert _now(99).level == "none"
    assert _now(100).level == "all" and _now(100).act and "ended on" in _now(100).why


def test_a_setting_of_the_future_is_all_and_not_the_older_one() -> None:
    _offer(_record("none"), _record("most", 60 + 61))
    assert _now(60).level == "all" and "future" in _now(60).why and _now(60).act
    assert _entry()[0] == NOW                                   # a wrong clock is not remembered
    assert _now(61).level == "most"                             # within the skew of a minute


def test_an_unknown_level_is_all_and_never_the_default() -> None:
    _offer(_record("later", default="none"))
    got = _now()
    assert got.level == "all" and got.act and "'later'" in got.why


def test_a_signed_record_this_release_cannot_read_is_all_a_forged_one_nothing() -> None:
    """A later release's form may hold the withdrawal: signed by the owner it ends the older one."""
    _offer(_record("none"))
    for at, dev in ((5, ANN_PC), (6, OWN)):
        obj = _chat_approvals_obj(dev, signer=ME, classes=["routine"], **_times(NOW + at))
        _offer(_raw(obj, dev))
        assert _now().level == ("none" if dev is ANN_PC else "all")
    assert "cannot read" in _now().why and _entry()[0] == NOW + 6
    _offer(_record("host", 7))
    assert _now().level == "host"


def test_without_usable_pins_it_is_all_and_the_key_list_may_come_later(host: SimpleNamespace) -> None:
    _offer(_record("none"))
    usable = host.state
    for state in (trust.State(), trust.State(True, (), problem="no record read yet"),
                  _state(_pin(ME, OWN, until=NOW + 120)), _state(_pin(ME, ANN_PC)), _state(_pin(ANN, ANN_PC))):
        host.state = state
        assert _now().level == "all"
    _restart()
    host.state = trust.State(True, (), problem="no record read yet")
    _offer(_record("none"))                                     # the carrier was faster than the key list
    assert _now().level == "all"
    host.state = usable
    assert _now().level == "none"


def test_a_key_removed_since_ends_what_it_signed(host: SimpleNamespace) -> None:
    host.state = _state(_pin(ME, OWN, keys=(OWN_PHONE,)))
    _offer(_record("none"), _record("host", 5, OWN_PHONE))
    assert _now().level == "host"
    host.state = _state(_pin(ME, OWN))                          # the older one does not come back either
    assert _now().level == "all" and _now().act


def test_a_failure_nobody_thought_of_is_all(monkeypatch: pytest.MonkeyPatch) -> None:
    _offer(_record("none"))
    monkeypatch.setattr(trust, "load", lambda: 1 / 0)
    assert _now().level == "all" and approvallevel.offer(_record("none", 1), sender=ME) is True


# --- rule 3: an older record never comes back -----------------------------------------------------

def test_an_older_record_never_comes_back_also_after_a_restart() -> None:
    loose, tight = _record("none"), _record("all", 10)
    _offer(loose)
    assert _now().level == "none"
    _offer(tight)
    assert _now().level == "all" and _entry() == (NOW + 10, _digest(tight))
    _offer(loose)
    assert _now().level == "all"
    _restart()
    _offer(loose)                                               # the carrier holds the newest back
    got = _now()
    assert got.level == "all" and got.act and "did not come here" in got.why
    assert _entry() == (NOW + 10, _digest(tight))
    _restart()
    follow.delivered(0, first=True)                             # and one that brings none
    assert _now().level == "all" and "did not come here" in _now().why
    _offer(_record("most", 20))
    assert _now().level == "most"                               # a newer one counts whatever its level


@pytest.mark.parametrize("first, second", [("none", "all"), ("all", "none"), ("host", "none")])
def test_of_two_records_of_one_second_neither_counts(first: str, second: str) -> None:
    _offer(_record(first), _record(second))
    assert _now().level == "all" and _entry() == (NOW, "")
    _restart()
    _offer(_record(first))
    assert _now().level == "all"
    _restart()
    _offer(_record(second))
    assert _now().level == "all" and "same second" in _now().why
    _offer(_record("none", 1))
    assert _now().level == "none"


# --- rule 4: no entry, a store that cannot be used ------------------------------------------------

def test_a_host_without_an_entry_counts_nothing_signed_before() -> None:
    _offer(_record("none"))
    _file().unlink()                                            # a new host, a lost file
    got = _now()
    assert got.level == "all" and got.act and "sign it once more" in got.why and _entry() == (NOW + 120, "")
    _offer(_record("none", 121), now=NOW + 130)
    assert _now(140).level == "none"


def test_a_first_record_within_the_clocks_skew_does_not_count_either() -> None:
    _file().unlink()
    _offer(_record("none", 90))                                 # 30 s ahead of this host's clock
    assert _now(300).level == "all" and _entry() == (NOW + 90, "")


@pytest.mark.parametrize("content", ["{", "x" * 70_000, '{"digest":"","form":2,"iat":1}', '{"digest":"zz","form":1,"iat":1}',
                                     '{"digest":"","form":1,"iat":-1}', '[]'])
def test_an_entry_that_cannot_be_read_is_all_and_is_left_as_it_is(content: str) -> None:
    _offer(_record("none"))
    _file().write_text(content)
    assert _now().level == "all" and _now().act and _file().name in _now().why
    assert _file().read_text() == content


def test_an_entry_others_may_read_or_a_link_is_refused(tmp_path: Path) -> None:
    _offer(_record("none"))
    _file().chmod(0o644)
    assert _now().level == "all"
    text = _file().read_text()
    _file().unlink()
    (tmp_path / "other").write_text(text)
    _file().symlink_to(tmp_path / "other")
    assert _now().level == "all"


def test_a_store_that_cannot_be_written_is_all(monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_a: Any) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(keystore.HostFile, "save", full)
        _offer(_record("none"))
        assert _now().level == "all" and "No space left" in _now().why
    assert _now().level == "none"                               # stored at the next look


def test_an_entry_of_the_future_is_named_as_the_clocks_fault() -> None:
    _offer(_record("none"))
    _file().write_text('{"digest":"","form":1,"iat":%d}' % (NOW + 400 * DAY))
    assert _now().level == "all" and "clock" in _now().why


def test_an_unknown_installation_is_all() -> None:
    _offer(_record("none"))
    ownerkeys.bind_installation(lambda: None)
    assert _now().level == "all" and "installation" in _now().why


def test_a_held_lock_is_all_and_holds_up_neither_the_loop_nor_the_carrier(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(approvallevel, "LOCK_SEC", 0.3)
    _offer(_record("none"))
    store = keystore.HostFile(keystore.store_directory())
    handle = store.try_lock(_file().name)

    async def look() -> tuple[Level, float]:
        worst, last, asked = 0.0, time.monotonic(), asyncio.create_task(approvallevel.current(NOW + 120))
        while not asked.done():
            await asyncio.sleep(0.005)
            worst, last = max(worst, time.monotonic() - last), time.monotonic()
        return await asked, worst

    got, worst = asyncio.run(look())
    assert got.level == "all" and "holds the lock" in got.why and worst < 0.2
    monkeypatch.setattr(approvallevel.time, "sleep", lambda _s: pytest.fail("the carrier waited for the lock"))
    approvallevel.offer(_record("host", 5), sender=ME, now=NOW + 60)
    store.unlock(handle)
    assert _entry()[0] == NOW and _now().level == "host" and _entry()[0] == NOW + 5  # stored at the next look


# --- rule 5: the carrier read to its end ----------------------------------------------------------

def test_nothing_is_loosened_before_the_carrier_was_read_from_its_start_to_its_end() -> None:
    raw = _record("none")
    _deliver(raw, 2, pending=0, subject=f"trust.{HOME}.{ME}")    # the start of the replay went elsewhere
    assert _now().level == "all" and "from its start to its end" in _now().why
    _deliver(raw, 1, pending=1, subject=f"trust.{HOME}.{ME}")
    assert _now().level == "all"
    _deliver(b"not json", 2, pending=0, subject=f"trust.{HOME}.{ME}")
    assert _now().level == "none"


def test_a_replay_that_ends_while_it_is_judged_counts_only_at_the_next_look(monkeypatch: pytest.MonkeyPatch) -> None:
    approvallevel.offer(_record("none"), sender=ME, now=NOW + 60)
    remember = approvallevel._remember

    def meanwhile(*a: Any) -> Any:
        follow.delivered(0, first=True)                         # a withdrawal may have come with it, not read here
        return remember(*a)

    monkeypatch.setattr(approvallevel, "_remember", meanwhile)
    assert _now().level == "all"
    assert _now().level == "none"


def test_after_a_lost_connection_the_carrier_is_read_anew_also_without_the_proof_a_follow_waits_for() -> None:
    _offer(_record("none"))
    follow.lost()
    assert follow._caught_up and _now().level == "all"          # the follow counts on (RT-6.54 step 3)
    follow.delivered(0)                                         # a delivery that is no replay
    assert _now().level == "all"
    follow.delivered(1, first=True)
    assert _now().level == "all"
    follow.delivered(0)
    assert _now().level == "none"


def test_a_denied_carrier_is_all_until_it_was_read_anew() -> None:
    _offer(_record("none"))
    follow.carrier(True)                                        # a scheduled renewal is no gap
    assert _now().level == "none"
    follow.carrier(False)
    assert _now().level == "all" and "no trust objects" in _now().why
    follow.carrier(True)
    assert _now().level == "all"
    follow.delivered(0, first=True)
    assert _now().level == "none"


@pytest.mark.parametrize("gap", ["lost", "denied", "none"])
def test_a_message_of_the_old_connection_never_ends_the_reading_after_a_loss(
        gap: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The connection goes while the carrier's only message is judged in its thread: it is neither the first
    nor the last of the reading that follows. The follow takes it as ever."""
    take = natsbus._take_trust_object

    def meanwhile(*a: Any) -> bool:
        if gap == "lost":
            follow.lost()
        elif gap == "denied":
            follow.carrier(False)
            follow.carrier(True)
        return take(*a)

    monkeypatch.setattr(natsbus, "_take_trust_object", meanwhile)
    _deliver(_record("none"), 1, pending=0, subject=f"trust.{HOME}.{ME}")
    assert follow._caught_up and follow._delivered
    assert _now().level == ("none" if gap == "none" else "all")
    monkeypatch.setattr(natsbus, "_take_trust_object", take)
    _deliver(_record("none"), 1, pending=0, subject=f"trust.{HOME}.{ME}")   # the new connection's replay
    assert _now().level == "none"


# --- rule 6: several sessions of one installation -------------------------------------------------

def test_sessions_that_write_at_once_lose_no_update(monkeypatch: pytest.MonkeyPatch) -> None:
    load = approvallevel._load

    def slow(*a: Any) -> Any:
        got = load(*a)
        time.sleep(0.01)                                        # another session's turn, without the lock
        return got

    monkeypatch.setattr(approvallevel, "_load", slow)
    marks = [approvallevel.Mark(NOW + i, f"{i:064x}") for i in (3, 9, 1, 7, 5, 8, 2, 6, 4)]
    threads = [threading.Thread(target=approvallevel._remember, args=(ME, m, NOW + 60, 10.0)) for m in marks]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert _entry() == (NOW + 9, f"{9:064x}")


def test_what_another_session_saw_ends_the_older_one_here() -> None:
    _offer(_record("none"))
    assert _now().level == "none"
    approvallevel._remember(ME, approvallevel.Mark(NOW + 5, "a" * 64), NOW + 60, 1.0)
    assert _now().level == "all" and "did not come here" in _now().why


def test_each_owner_and_installation_has_an_entry_of_its_own() -> None:
    names = {keystore.chat_approvals_entry(i, c, o) for i in ("https://a.example", "https://b.example")
             for c in ("bus", "other") for o in (ME, "Owner")}
    assert len(names) == 8 and all(keystore._NAME_RE.fullmatch(n) for n in names)


# --- rule 7: a flood, a malformed record ----------------------------------------------------------

def test_a_flood_costs_no_unbounded_memory_and_no_lock(host: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _record("none", 10, ANN_PC, signer=ANN)
    host.state = trust.State(True, (), problem="no record read yet")
    for i in range(approvallevel.PEOPLE_MAX + 20):
        obj = _chat_approvals_obj(ANN_PC, signer=f"p{i}", **_times(NOW))
        approvallevel.offer(_raw(obj, ANN_PC), sender=f"p{i}")
    assert len(approvallevel._kept) == approvallevel.PEOPLE_MAX
    host.state = _state(_pin(ME, OWN))
    _offer(*(_record("host", i) for i in range(approvallevel.KEPT_MAX + 12)))
    assert set(approvallevel._kept) == {ME} and len(approvallevel._kept[ME]) == approvallevel.KEPT_MAX
    assert _now().iat == NOW + approvallevel.KEPT_MAX + 11
    monkeypatch.setattr(approvallevel, "_look", lambda *_a: pytest.fail("a stranger's record was judged"))
    approvallevel.offer(raw, sender=ANN)
    assert set(approvallevel._kept) == {ME}


def test_forged_records_with_high_numbers_push_out_no_withdrawal() -> None:
    loose, withdrawn = _record("none"), _record("all", 5)
    forged = [_record("none", 1000 + i, ANN_PC) for i in range(approvallevel.KEPT_MAX + 2)]  # not the owner's key
    _offer(loose, *forged)
    assert _now().level == "none"                               # forged ones end nothing either
    _offer(withdrawn, *forged)
    assert _entry() == (NOW + 5, _digest(withdrawn)) and _now().level == "all"
    _restart()
    _offer(loose)                                               # the carrier holds only the older one now
    assert _now().level == "all" and "a newer signed setting was seen" in _now().why


def test_what_went_before_the_owners_keys_were_read_lets_no_older_one_count(host: SimpleNamespace) -> None:
    _offer(_record("none"))
    assert _now().level == "none"
    pins, host.state = host.state, trust.State(True, (), problem="no record read yet")
    _offer(_record("all", 5), *(_record("none", 1000 + i, ANN_PC) for i in range(approvallevel.KEPT_MAX)))
    host.state = pins
    _offer(_record("none"))                                     # kept again, but a newer one went unread
    assert _entry()[0] == NOW and _now().level == "all" and "could not check" in _now().why
    _offer(_record("host", 60))                                 # signed again
    assert _now().level == "host"


def test_a_withdrawal_that_came_while_the_pins_could_not_be_read_is_not_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing older counts until it comes again or a newer one is signed. One of the future, or on another
    person's subject, does not do that, and the handler never raises."""
    def broken() -> trust.State:
        raise OSError("the trust store is busy")

    def unread(raw: bytes, sender: str = ME) -> None:
        with monkeypatch.context() as m:
            m.setattr(trust, "load", broken)
            _offer(raw, sender=sender)

    _offer(_record("none"))
    unread(_record("all", 5), sender=ANN)
    unread(_record("all", 5), sender="")
    unread(_record("all", 60 + signedobj.SKEW_SEC + 1))
    assert _now().level == "none"
    unread(_record("all", 5))
    assert _now().level == "all" and "could not check" in _now().why
    _offer(_record("none"))                                     # the older one again
    assert _now().level == "all"
    _offer(_record("host", 10))                                 # signed again
    assert _now().level == "host"


@pytest.mark.parametrize("raw", [b"", b"[]", b"not json", b'"x"', bytes(9000), b'{"object":1,"proofs":[]}',
                                 _raw(_obj()), _record()[:-20], signedobj.canonical({"object": signedobj.b64u(b"[1]"), "proofs": {}})],
                         # signed anew in each process: named here, so every xdist worker collects the same ids
                         ids=["empty", "list", "no-json", "string", "too-long", "no-object", "unsigned-kind", "cut-short",
                              "object-is-a-list"])
def test_what_is_no_setting_is_not_taken(raw: bytes) -> None:
    assert approvallevel.offer(raw, sender=ME) is False


@pytest.mark.parametrize("broken", [{"iat": "soon"}, {"iat": -1}, {"signer": 5}, {"signer_key": None}])
def test_a_record_that_does_not_say_who_and_when_leaves_the_owners_in_force(broken: dict[str, Any]) -> None:
    _offer(_record("host"))
    obj = _chat_approvals_obj(signer=ME, **_times(NOW + 5)) | broken
    assert approvallevel.offer(_raw(obj), sender=ME, now=NOW + 60) is False
    assert _now().level == "host"


def test_a_malformed_setting_does_no_harm_to_the_follow_beside_it() -> None:
    now = int(time.time())
    subject = f"trust.{HOME}.{ME}"
    _deliver(_raw(_obj(signer=ME, until=now + DAY, **_times(now - 60))), 1, pending=2, subject=subject)
    bad = signedobj.canonical({"v": 1, "kind": "envelope", "proofs": {"assertion": 5}, "object": signedobj.b64u(
        signedobj.canonical({"kind": "chat-approvals", "signer": ME, "signer_key": "x", "iat": now}))})
    _deliver(bad, 2, pending=1, subject=subject)
    _deliver(_record("none"), 3, subject=subject)
    assert follow.current(HOME, now)[0] is not None and follow._suspended == {}


# --- bus_info ---------------------------------------------------------------------------------------

def _shown(at: int = 120) -> Any:
    return asyncio.run(approvallevel.info(NOW + at))


def test_bus_info_shows_the_level_until_when_and_what_a_person_can_do(host: SimpleNamespace) -> None:
    every, impact = ({"note": approvallevel.HOLDS[level]} for level in ("all", "host"))
    follow.delivered(0, first=True)
    assert _shown() == {"level": "all"} | every                  # nothing signed: nothing to put right
    _offer(_record("host"))
    until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW + 30 * DAY))
    assert _shown() == {"level": "host", "until": until} | impact
    assert "ended on" in _shown(31 * DAY)["why"] and _shown(31 * DAY)["level"] == "all"
    assert _shown(31 * DAY)["note"] == approvallevel.HOLDS["all"] == "every approval needs a signature"
    assert set(approvallevel.HOLDS) == set(signedobj.APPROVAL_LEVELS)
    host.state = trust.State()
    assert _shown() is None


def test_bus_info_leaves_the_line_out_on_a_host_without_pins(host: SimpleNamespace) -> None:
    client: Any = SimpleNamespace()
    assert asyncio.run(server._home_records(client, "me"))["signed_approvals"]["level"] == "all"
    host.state = trust.State()
    assert "signed_approvals" not in asyncio.run(server._home_records(client, "me"))


def test_the_entry_is_a_private_file() -> None:
    assert os.stat(_file()).st_mode & 0o777 == 0o600
