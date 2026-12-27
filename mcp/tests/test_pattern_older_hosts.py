"""The signed kind `pattern` (ADR-026 point 3, #807) against older hosts, with their own readers from git
(older_hosts.py): a host of 0.131.0, of 0.132.0 and of the state before it (0.133.0, `dev`'s commit this kind was
added on) refuses the unknown kind, drops the record on the trust carrier and keeps its signed follow, with nothing
suspended. Today's host takes it in `pattern.offer` and keeps its follow, with nothing suspended. Without the tags (CI's
shallow checkout) the older rows are skipped: no reader of today changed for them, so there is nothing a digest
could prove."""
from __future__ import annotations

import asyncio
import sys
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import unsigned_world as w
from older_hosts import load, tag_source
from test_pinning import _pin, _state

import choirbus
from choirbus import pattern, pinning, trust
from choirbus.signedobj import SignedObjectError

STATE_0133 = "4ab11ad59a6f9800801d8407396dc7b90563a431"  # the commit the kind was added on, before 0.133.0's tag
HOSTS = ("v0.131.0", "v0.132.0", STATE_0133)


def pattern_obj(pattern: str = "ad-hoc", at: int = 0, **kw: Any) -> dict[str, Any]:
    """Alice's pattern for her home, made `at` seconds after NOW."""
    return {"v": 1, "kind": "pattern", "signer": w.ALICE, "signer_key": "", "home": w.HOME, "pattern": pattern,
            "partners": "none", "until": w.NOW + at + 30 * w.DAY, **w._times(w.NOW + at)} | kw


PATTERNS = [w.signed(pattern_obj()), w.signed(pattern_obj("coordinator", 1, partners="allowed"))]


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


def _today_takes_them() -> None:
    """A row would prove nothing if today's reader refused the records too: each row asks it first."""
    assert [pinning.parse_envelope(raw).kind for raw in PATTERNS] == ["pattern"] * len(PATTERNS)


@pytest.mark.parametrize("tag", HOSTS)
def test_an_older_reader_refuses_the_unknown_kind(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _today_takes_them()
    older = _host(tag, ("signedobj", "pinning"), monkeypatch)
    assert "pattern" not in older["signedobj"].KINDS
    for raw in PATTERNS:
        with pytest.raises(Exception) as refused:
            older["pinning"].parse_envelope(raw)
        assert type(refused.value).__name__ == SignedObjectError.__name__
        assert getattr(refused.value, "rule", None) == "kind"


@pytest.mark.parametrize("tag", HOSTS)
def test_an_older_host_keeps_its_signed_follow_beside_a_pattern(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _today_takes_them()
    follow = _host(tag, ("signedobj", "pinning", "follow"), monkeypatch)["follow"]
    assert follow.offer(w.signed(w.follow_obj()), w.AT, sender=w.ALICE) is True
    assert [follow.offer(raw, w.AT, sender=w.ALICE) for raw in PATTERNS] == [False] * len(PATTERNS)
    follow.delivered(0)
    rec, why = follow.current(w.HOME, w.AT)
    assert rec is not None and rec.iat == w.NOW, why
    assert set(follow._kept) == {w.HOME} and follow._suspended == {}


@pytest.mark.parametrize("tag", HOSTS[1:])
def test_the_older_settings_readers_take_no_pattern(tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """From 0.132.0 the carrier also feeds `chat-approvals` and `foreign-requests`: neither takes a pattern."""
    _today_takes_them()
    mods = _host(tag, ("signedobj", "pinning", "follow", "approvallevel", "foreignrecord"), monkeypatch)
    mods["approvallevel"].bind(lambda: w.HOME)
    for raw in PATTERNS:
        assert mods["approvallevel"].offer(raw, sender=w.ALICE, now=w.AT) is False
        assert mods["foreignrecord"].offer(raw, sender=w.ALICE, now=w.AT) is False


def _readers(tag: str) -> tuple[str, ...]:
    """The older host's own carrier handler with the readers it hands a record to (from 0.132.0 two more)."""
    if tag == "v0.131.0":
        return ("signedobj", "pinning", "follow", "natsbus")
    return ("signedobj", "pinning", "follow", "approvallevel", "foreignrecord", "natsbus")


@pytest.mark.parametrize("follow_first", [True, False], ids=["follow-first", "follow-last"])
@pytest.mark.parametrize("tag", HOSTS)
def test_the_older_carrier_handler_drops_it_and_keeps_the_follow(tag: str, follow_first: bool,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    """The older host's own handler and readers: the follow before the patterns and after them stays in force."""
    _today_takes_them()
    mods = _host(tag, _readers(tag), monkeypatch)
    if "approvallevel" in mods:
        mods["approvallevel"].bind(lambda: w.HOME)
    follow, older = mods["follow"], mods["natsbus"]
    fol = w.signed(w.follow_obj())
    order = (fol, *PATTERNS) if follow_first else (*PATTERNS, fol)
    bus = SimpleNamespace(name="agent-a", _later_login=False)
    for n, raw in enumerate(order, start=1):
        reply = f"$JS.ACK.TRUST.agent-a_trust.1.{n}.{n}.{w.NOW}000000000.{len(order) - n}"
        asyncio.run(older.NatsBus._on_trust_msg(
            bus, SimpleNamespace(reply=reply, data=raw, subject=f"trust.{w.HOME}.{w.ALICE}")))
    rec, why = follow.current(w.HOME, w.AT)
    assert rec is not None and rec.iat == w.NOW, why
    assert set(follow._kept) == {w.HOME} and follow._suspended == {}


def test_today_s_host_takes_it_in_pattern_offer_and_keeps_its_follow() -> None:
    """Today's host takes the record in `pattern.offer` (ADR-026 point 3, no effect yet): the follow stays and
    nothing is suspended, neither the follow nor the pattern."""
    _today_takes_them()
    assert w.send(w.signed(w.follow_obj()), *PATTERNS) == [True] * (1 + len(PATTERNS))
    assert set(pattern._kept) == {w.HOME}
    w.follow.delivered(0)
    rec, why = w.follow.current(w.HOME, w.AT)
    assert rec is not None and rec.iat == w.NOW, why
    assert w.follow._suspended == {} and pattern._suspended == {}
