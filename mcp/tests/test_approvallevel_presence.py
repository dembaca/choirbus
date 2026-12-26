"""RT-6.52 step 13, #1379: each agent's presence states the level of signed approvals that holds in its home
and the highest number (`iat`) its host knows the owner signed (ADR-025's amendment of 2026-12-23, points 10
and 11). It is shown, never decided by; it never states a looser level than the one that holds."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from older_hosts import OLDER_HOSTS, RENAMED_HOSTS, load, tag_source
from test_approvallevel import (  # noqa: F401 — `host` and `world`: the pinned host, for every test here
    HOME, ME, _entry, _file, _offer, _record, _restart, host, world,
)
from test_natsbus import _unit_bus, until
from test_pinning import ANN_PC, DAY, NOW, OWN, OWN_PHONE, _chat_approvals_obj, _pin, _state, _times

from choirbus import approvallevel, follow, keystore, natsbus, ownerkeys, trust


def _stated(at: int = 120) -> dict[str, Any] | None:
    return asyncio.run(approvallevel.stated(NOW + at))


# --- which number, in each case --------------------------------------------------------------------

def test_the_record_in_force_gives_level_until_and_number() -> None:
    _offer(_record("host"))
    assert _stated() == {"level": "host", "until": NOW + 30 * DAY, "iat": NOW}
    _offer(_record("all", 10))                                  # withdrawn: the newer number, not the old one
    assert _stated() == {"level": "all", "until": NOW + 30 * DAY, "iat": NOW + 10}


def test_a_hosts_first_entry_is_no_signed_number() -> None:
    """The entry of a new host holds the present time and no digest."""
    follow.delivered(0, first=True)
    assert _entry() == (NOW - DAY, "") and _stated() == {"level": "all"}
    _offer(_record("none", -2 * DAY))                           # signed before the entry: known, not in force
    assert _entry()[1] == "" and _stated() == {"level": "all", "iat": NOW - 2 * DAY}


@pytest.mark.parametrize("record, at", [
    (_record("none", 5, until=NOW + 100), 120),                 # it ended
    (_record("later", 5), 120),                                 # a level this release does not know
    (_record("none", 5), 5 - 61),                               # of the future by this host's clock
], ids=["ended", "unknown-level", "future"])  # signed anew in each process: not an id
def test_a_record_that_is_not_in_force_still_gives_its_number(record: bytes, at: int) -> None:
    _offer(_record("host", -100, until=NOW + 50), record, now=NOW)
    got = _stated(at)
    assert got is not None and got["level"] == "all" and got["iat"] == NOW + 5


def test_a_record_this_release_cannot_read_gives_its_number_a_forged_one_none() -> None:
    from test_follow import _raw

    _offer(_record("host"))
    for at, dev in ((5, OWN), (6, ANN_PC)):
        _offer(_raw(_chat_approvals_obj(dev, signer=ME, classes=["routine"], **_times(NOW + at)), dev))
    _offer(_record("none", 7, ANN_PC))
    assert _stated() == {"level": "all", "iat": NOW + 5}


def test_two_records_of_one_second_give_their_number() -> None:
    _offer(_record("none", 5), _record("host", 5))
    assert _entry() == (NOW + 5, "") and _stated() == {"level": "all", "iat": NOW + 5}


def test_the_login_stores_newer_number_is_stated_when_the_carrier_holds_it_back() -> None:
    _offer(_record("none"), _record("all", 10))
    _restart()
    _offer(_record("none"))
    assert _stated() == {"level": "all", "iat": NOW + 10}
    _restart()
    follow.delivered(0, first=True)                             # and one that brings nothing at all
    assert _stated() == {"level": "all", "iat": NOW + 10}


def test_a_key_removed_since_leaves_the_number(host: SimpleNamespace) -> None:  # noqa: F811
    host.state = _state(_pin(ME, OWN, keys=(OWN_PHONE,)))
    _offer(_record("none", 5, OWN_PHONE))
    assert _stated() == {"level": "none", "until": NOW + 30 * DAY, "iat": NOW + 5}
    host.state = _state(_pin(ME, OWN))
    assert _stated() == {"level": "all", "iat": NOW + 5}


def test_in_doubt_it_is_all_with_the_number_known(host: SimpleNamespace,  # noqa: F811
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """The home, the carrier, the pins, the login store or the check itself fails: `all`, and the number stays."""
    _offer(_record("none"))
    known = {"level": "all", "iat": NOW}
    assert (_stated() or {})["level"] == "none"
    approvallevel.bind(lambda: "")
    assert _stated() == known
    approvallevel.bind(lambda: HOME)
    follow.lost()
    assert _stated() == known
    follow.delivered(0, first=True)
    usable, host.state = host.state, trust.State(True, (), problem="no record read yet")
    assert _stated() == known
    host.state = usable
    text = _file().read_text()
    _file().write_text("{")
    assert _stated() == known
    _file().write_text(text)
    with monkeypatch.context() as m:
        m.setattr(ownerkeys, "installation", lambda: None)
        assert _stated() == known
        m.setattr(approvallevel, "_judge", lambda *_a: 1 / 0)
        assert _stated() == known
    assert (_stated() or {})["level"] == "none"


def test_another_owner_does_not_inherit_the_number(host: SimpleNamespace) -> None:  # noqa: F811
    _offer(_record("none"))
    assert (_stated() or {})["iat"] == NOW
    host.state = _state(_pin("ann", ANN_PC))
    assert _stated() == {"level": "all"}


def test_a_host_without_pins_states_nothing(host: SimpleNamespace) -> None:  # noqa: F811
    _offer(_record("none"))
    host.state = trust.UNPINNED
    assert _stated() is None
    assert "approvals" not in json.loads(natsbus.encode_presence("online"))


# --- the presence -----------------------------------------------------------------------------------

class _Nc:
    """A connection that keeps what is published on the presence subject."""

    is_closed = False

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    async def publish(self, subject: str, body: bytes, **_kw: Any) -> None:
        if len(subject.split(".")) == 3:
            self.bodies.append(json.loads(body))


async def _beating(bus: natsbus.NatsBus) -> tuple[_Nc, asyncio.Task[None]]:
    nc = _Nc()
    bus._nc, bus._connected = nc, True  # type: ignore[assignment]
    bus._check_own_echo = lambda: None  # type: ignore[method-assign]
    approvallevel.bind(lambda: HOME)    # the bus bound its own
    return nc, asyncio.create_task(bus._heartbeat())


async def test_a_changed_level_goes_out_with_the_next_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: float(NOW + 120))
    bus, _ = _unit_bus(heartbeat_sec=0.05)
    _offer(_record("none"))
    nc, beat = await _beating(bus)
    await until(lambda: bool(nc.bodies), what="a presence")
    assert nc.bodies[0]["approvals"] == {"level": "none", "until": NOW + 30 * DAY, "iat": NOW}
    await asyncio.to_thread(_offer, _record("all", 10))
    seen = len(nc.bodies)
    await until(lambda: len(nc.bodies) > seen + 1, what="the next presence")
    beat.cancel()
    # the one being judged as the record came may still say the older; the one after it does not
    assert nc.bodies[seen + 1]["approvals"] == {"level": "all", "until": NOW + 30 * DAY, "iat": NOW + 10}
    assert "approvals" not in json.loads(bus._presence_body("bye"))


async def test_a_held_lock_holds_up_neither_the_loop_nor_the_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: float(NOW + 120))
    monkeypatch.setattr(approvallevel, "LOCK_SEC", 0.3)
    bus, _ = _unit_bus(heartbeat_sec=0.01)
    await asyncio.to_thread(_offer, _record("none"))
    store, main = keystore.HostFile(keystore.store_directory()), threading.get_ident()
    waits: list[int] = []
    take = approvallevel._take_lock
    monkeypatch.setattr(approvallevel, "_take_lock", lambda *a: (waits.append(threading.get_ident()), take(*a))[1])
    handle = store.try_lock(_file().name)
    assert handle is not None
    try:
        nc, beat = await _beating(bus)
        ticks = 0
        while not nc.bodies:
            await asyncio.sleep(0.01)
            ticks += 1
            assert ticks < 300
    finally:
        store.unlock(handle)
    assert ticks > 5 and nc.bodies[0]["approvals"] == {"level": "all", "iat": NOW}
    beat.cancel()
    assert waits and main not in waits


async def test_a_judgement_that_hangs_costs_the_level_not_the_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    _offer(_record("none"), now=NOW + 60)
    monkeypatch.setattr(approvallevel, "STATED_SEC", 0.05)

    async def hang(_now: float | None = None) -> approvallevel.Level:
        await asyncio.sleep(60)
        raise AssertionError

    monkeypatch.setattr(approvallevel, "current", hang)
    start = time.monotonic()
    assert await approvallevel.stated() == {"level": "all", "iat": NOW}
    assert time.monotonic() - start < 2


async def test_a_failing_statement_costs_no_presence(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken() -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(approvallevel, "stated", broken)
    bus, _ = _unit_bus(heartbeat_sec=0.01)
    nc, beat = await _beating(bus)
    await until(lambda: bool(nc.bodies), what="a presence")
    beat.cancel()
    assert nc.bodies[0]["status"] == "online" and "approvals" not in nc.bodies[0]


def test_a_full_card_never_sheds_the_statement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "PRESENCE_BODY_MAX", 260)
    said = {"level": "most", "until": 2**53 - 1, "iat": 2**53 - 1}
    card = natsbus.PresenceCard(harness="h" * 64, task="t" * 2000, branch="b" * 100, project="p" * 64,
                                model="m" * 200, capabilities=("c" * 20,) * 5)
    body = natsbus.encode_presence("online", "b" * 26, "n" * 64, card, follows=True, pinned=True, approvals=said)
    got = json.loads(body)
    assert len(body) <= 260 and got["approvals"] == said and "capabilities" not in got and "branch" not in got


@pytest.mark.parametrize("tag", ("today", *OLDER_HOSTS, *RENAMED_HOSTS, "v0.130.0", "v0.131.0"))
def test_every_host_reads_a_presence_that_states_the_level(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older host reads what it knows and ignores the new key, also with the ids of the open asks."""
    old: ModuleType = natsbus
    if tag != "today":
        source = tag_source(tag, "natsbus")
        if source is None:
            pytest.skip(f"{tag} is not fetched")
        old = load(tag, "natsbus", source, monkeypatch)
    body = natsbus.encode_presence("online", "b" * 26, "a-bot", natsbus.PresenceCard(harness="claude-code"), dm=True,
                                   approvals={"level": "host", "until": 9, "iat": 7, "asks": ["n1:home:7"]})
    assert old.decode_presence(body) == "online"
    assert old.decode_presence_bot(body) == "b" * 26
    assert old.decode_presence_card(body).harness == "claude-code"
    assert old.decode_presence_dm(body) is True
