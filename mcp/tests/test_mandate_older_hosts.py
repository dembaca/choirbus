"""The signed kind `mandate` (ADR-025's amendment of 2026-12-30, #1383) against older hosts, with
their own readers from git (older_hosts.py): a host of 0.133.0, the state before this kind, refuses
it as unknown, drops the record on the trust carrier and keeps the bridge's record — that is the
compatibility statement, nothing changes for it. Today's host takes it in `mandate.offer` and keeps
its follow. Without the tags the older row is skipped, in CI a missing tag fails (#1897): no reader of
today changed for it, so there is nothing a digest could prove."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import unsigned_world as w
from older_hosts import load, tag_source
from test_pinning import _pin, _state

import choirbus
from choirbus import mandate, pinning, trust
from choirbus.signedobj import SignedObjectError

from test_mandate_person import mandate_obj

HOSTS = ("v0.133.0",)


@pytest.fixture(autouse=True)
def pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    w.begin(tmp_path, monkeypatch)
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(w.ALICE, w.OWN)))
    yield
    w.follow.reset()
    w.foreignrecord.reset()


def _host(tag: str, names: tuple[str, ...], monkeypatch: pytest.MonkeyPatch) -> dict[str, ModuleType]:
    """The older host's modules, in the order they import each other: each stands for today's
    while the next one loads."""
    sources = {n: tag_source(tag, n) for n in names}
    if not all(sources.values()):
        pytest.skip(f"{tag} is not in this checkout")
    mods: dict[str, ModuleType] = {}
    for name, source in sources.items():
        mods[name] = load(tag, name, source or "", monkeypatch)
        monkeypatch.setitem(sys.modules, f"choirbus.{name}", mods[name])
        monkeypatch.setattr(choirbus, name, mods[name], raising=False)
    return mods


def _today_takes_them() -> None:
    """A row would prove nothing if today's reader refused the record too: each row asks it first."""
    assert pinning.parse_envelope(w.signed(mandate_obj())).kind == "mandate"
    assert mandate.offer(w.signed(mandate_obj()), w.AT, sender=w.ALICE, home=w.HOME) is True
    assert mandate._person_kept[(w.HOME, w.ALICE)].obj["coordinator"] == "harbor"


@pytest.mark.parametrize("tag", HOSTS)
def test_an_older_reader_refuses_the_unknown_kind(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _today_takes_them()
    older = _host(tag, ("signedobj", "pinning"), monkeypatch)
    assert "mandate" not in older["signedobj"].KINDS
    with pytest.raises(Exception) as refused:
        older["pinning"].parse_envelope(w.signed(mandate_obj()))
    assert type(refused.value).__name__ == SignedObjectError.__name__
    assert getattr(refused.value, "rule", None) == "kind"


@pytest.mark.parametrize("tag", HOSTS)
def test_an_older_host_keeps_its_signed_follow_beside_a_mandate(
        tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The carrier of an older host drops the mandate record and keeps its follow: nothing of
    the older host's own behaviour changes for it. Each of its other readers throws the record
    away too, as test_pattern_older_hosts shows of a pattern."""
    _today_takes_them()
    mods = _host(tag, ("signedobj", "pinning", "follow", "approvallevel", "unsigned"), monkeypatch)
    mods["approvallevel"].bind(lambda: w.HOME)
    raw = w.signed(mandate_obj())
    assert mods["follow"].offer(w.signed(w.follow_obj()), w.AT, sender=w.ALICE) is True
    assert [mods["follow"].offer(raw, w.AT, sender=w.ALICE),
            mods["approvallevel"].offer(raw, sender=w.ALICE, now=w.AT),
            mods["unsigned"].offer(raw, sender=w.ALICE, now=w.AT)] == [False] * 3
    follow = mods["follow"]
    follow.delivered(0)
    rec, why = follow.current(w.HOME, w.AT)
    assert rec is not None and rec.iat == w.NOW, why
    assert set(follow._kept) == {w.HOME} and follow._suspended == {}
