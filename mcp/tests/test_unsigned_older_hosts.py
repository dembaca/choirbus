"""RT-6.64 (#1494) against older hosts, with their own readers from git (older_hosts.py): an unsigned envelope on the
trust carrier is dropped as a message that is no envelope, and what they hold signed stays in force. The hosts before
0.120.0 read no trust carrier; 0.120.0 to 0.122.0 keep each message as a file for a command of their person's, whose
reader refuses it; from 0.123.0 the server reads follow records; 0.132.0 has no tag yet, so its state is `dev`'s commit
before 0.133.0's first change. Without the tags each row is skipped, in CI a missing release tag fails (#1897):
no reader of today changed for them, so there is nothing a digest could prove."""
from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
import unsigned_world as w
from older_hosts import OLDER_HOSTS, RENAMED_HOSTS, load, tag_source
from test_pinning import _pin, _state

import choirbus
from choirbus import trust
from choirbus.signedobj import SignedObjectError

DEV_0132 = "8a23e0b464bc62af9b158d65caa6a6d08d7635d2"
FOLLOWERS = ("v0.123.0", "v0.125.0", "v0.131.0", DEV_0132)
UNSIGNED = [w.bare(w.follow_obj(50, persons=[])), w.bare(w.follow_obj(51, persons=["carol"])),
            w.bare(w.requests_obj("nobody", 52)), w.bare(w.requests_obj("members", 53))]


@pytest.fixture(autouse=True)
def pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    w.begin(tmp_path, monkeypatch)
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(w.ALICE, w.OWN)))
    yield
    w.follow.reset()
    w.foreignrecord.reset()


def _host(tag: str, names: tuple[str, ...], monkeypatch: pytest.MonkeyPatch) -> dict[str, ModuleType]:
    """The older host's modules, in the order they import each other: each stands for today's while the next one loads."""
    sources = {n: tag_source(tag, n) for n in names}
    if not all(sources.values()):
        pytest.skip(f"{tag} is not in this checkout")
    mods = {}
    for name, source in sources.items():
        mods[name] = load(tag, name, source or "", monkeypatch)
        monkeypatch.setitem(sys.modules, f"choirbus.{name}", mods[name])
        monkeypatch.setattr(choirbus, name, mods[name], raising=False)
    return mods


@pytest.mark.parametrize("tag", [*OLDER_HOSTS, *RENAMED_HOSTS, "v0.117.0"])
def test_a_host_before_0_120_0_reads_no_trust_carrier(tag: str) -> None:
    source = tag_source(tag, "natsbus")
    if source is None:
        pytest.skip(f"{tag} is not in this checkout")
    assert "_on_trust_msg" not in source and "TRUST_STREAM" not in source


@pytest.mark.parametrize("tag", ["v0.120.0", *FOLLOWERS])
def test_no_older_reader_takes_an_unsigned_envelope(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    pinning = _host(tag, ("signedobj", "pinning"), monkeypatch)["pinning"]
    for raw in UNSIGNED:
        with pytest.raises(Exception) as refused:
            pinning.parse_envelope(raw)
        assert type(refused.value).__name__ == SignedObjectError.__name__


@pytest.mark.parametrize("tag", FOLLOWERS)
def test_an_older_host_keeps_its_signed_follow_beside_newer_unsigned_ones(tag: str,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    follow = _host(tag, ("signedobj", "pinning", "follow"), monkeypatch)["follow"]
    who = {} if tag == "v0.123.0" else {"sender": w.ALICE}  # from 0.124.0 it is told whose subject it was
    assert follow.offer(w.signed(w.follow_obj()), w.AT, **who) is True
    assert [follow.offer(raw, w.AT, **who) for raw in UNSIGNED] == [False] * 4
    follow.delivered(0)
    rec, why = follow.current(w.HOME, w.AT)
    assert rec is not None and rec.iat == w.NOW, why
    assert set(follow._kept) == {w.HOME} and follow._suspended == {}


def test_the_state_of_0_132_0_keeps_its_signed_setting_beside_newer_unsigned_ones(
        monkeypatch: pytest.MonkeyPatch) -> None:
    mods = _host(DEV_0132, ("signedobj", "pinning", "follow", "approvallevel", "foreignrecord"), monkeypatch)
    record = mods["foreignrecord"]
    mods["approvallevel"].bind(lambda: w.HOME)
    mods["follow"].delivered(0, first=True)
    assert asyncio.run(record.current(w.NOW - w.DAY)).level == w.foreignrecord.AS_TODAY
    assert record.offer(w.signed(w.requests_obj("approved", 0, w.FRIEND)), sender=w.ALICE, now=w.AT) is True
    for raw in UNSIGNED:
        assert record.offer(raw, sender=w.ALICE, now=w.AT) is False
        assert mods["approvallevel"].offer(raw, sender=w.ALICE, now=w.AT) is False
    got = asyncio.run(record.current(w.AT))
    assert (got.level, got.people, got.iat, got.wait) == ("approved", (w.FRIEND,), w.NOW, False)


@pytest.mark.parametrize("tag", FOLLOWERS)
def test_the_older_carrier_handler_drops_it_and_reads_on(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    mods = _host(tag, ("signedobj", "pinning", "follow", "natsbus"), monkeypatch)
    natsbus, follow = mods["natsbus"], mods["follow"]
    bus = SimpleNamespace(name="agent-a", _later_login=False)
    for n, raw in enumerate((*UNSIGNED, w.signed(w.follow_obj())), start=1):
        reply = f"$JS.ACK.TRUST.agent-a_trust.1.{n}.{n}.{w.NOW}000000000.{len(UNSIGNED) + 1 - n}"
        asyncio.run(natsbus.NatsBus._on_trust_msg(
            bus, SimpleNamespace(reply=reply, data=raw, subject=f"trust.{w.HOME}.{w.ALICE}")))
    assert follow.current(w.HOME, w.AT)[0] is not None
