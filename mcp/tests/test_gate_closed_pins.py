"""RT-6.16 steps 1 and 2 on a host that pins its owner's keys (RT-6.55): while the pins are closed, whatever the reason,
the gate and the owner split stay on and nobody is a peer, as without a fresh own attestation (RT-6.41 step 6). The
session's own attestation is there in every test; the pins are the real ones, read from the key list record, the memory
or the fixed pin."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fakes import FakeBus
from test_crown_nats import claimant
from test_foreign_unattested import BOB, ME, STRANGER, Process, _settled, start  # noqa: F401  # start: a fixture
from test_natsbus import FakeMsg, _reply
from test_nats_port import FakeNats
from test_ownerkeys import _entry, _pin_line, _rec, make_host
from test_pinning import OWN
from test_planb_piece4 import NAME_A, PEERBOT, VISITOR, _attest, _linked_bot, _world

from choirbus import gate, lease, ownerkeys, owners, trust
from choirbus.model import Post
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Message, encode

ALICE = "alice"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[NatsPort, FakeBus, FakeNats]:
    """A host that names no trusted humans, its session attested for alice, and another agent of alice's."""
    make_host(tmp_path, monkeypatch)
    ownerkeys.bind(lambda: ALICE, lambda: ALICE)
    assert not owners.configured()
    port, inner, fake = _world()
    _attest(fake, fake.name, (ALICE, ALICE), ((ALICE, ALICE),))
    _linked_bot(inner, fake, PEERBOT, "agent-peer", NAME_A)
    _attest(fake, NAME_A, (ALICE, ALICE), ((ALICE, ALICE),))
    return port, inner, fake


def _see(*keys: dict[str, Any], later: int = 0, **kw: Any) -> None:
    ownerkeys.offer(_rec(*keys, anchor=ALICE, iat=int(time.time()) + later, **kw), ALICE, 1 + later)


def _pinned() -> None:
    """The host reads the owner's key list and remembers the key."""
    _see(_entry(OWN))
    assert set(trust.trusted()) == {ALICE}


def _not_read(_tmp: Path, _mp: pytest.MonkeyPatch) -> None:
    _pinned()
    ownerkeys.reset()  # a new process: the memory is there, the record not yet


def _keys_removed(_tmp: Path, _mp: pytest.MonkeyPatch) -> None:
    _pinned()
    _see(later=1)


def _never_a_key(_tmp: Path, _mp: pytest.MonkeyPatch) -> None:
    _see()


def _memory_refused(tmp: Path, _mp: pytest.MonkeyPatch) -> None:
    _pinned()
    for f in (tmp / "login").glob("owner_keys*"):
        if f.suffix != ".lock":
            f.write_text("{")


def _another_console(_tmp: Path, _mp: pytest.MonkeyPatch) -> None:
    _pinned()
    _see(_entry(OWN), later=1, rp="other.example", origin="https://other.example")


def _another_login(_tmp: Path, _mp: pytest.MonkeyPatch) -> None:
    _pinned()
    ownerkeys.bind(lambda: ALICE, lambda: BOB)


def _broken_pin(_tmp: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setenv("CB_OWNER_PIN", "cbpin1-broken")


def _another_persons_pin(_tmp: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setenv("CB_OWNER_PIN", _pin_line(OWN, anchor=BOB))


def _old_file(_tmp: Path, mp: pytest.MonkeyPatch) -> None:
    mp.setattr(trust, "_old_files_there", lambda: True)


CLOSED = [_not_read, _keys_removed, _never_a_key, _memory_refused, _another_console, _another_login, _broken_pin,
          _another_persons_pin, _old_file]
closed = pytest.mark.parametrize("close", CLOSED, ids=lambda f: f.__name__.strip("_"))
Close = Callable[[Path, pytest.MonkeyPatch], None]


async def _classes(port: NatsPort) -> list[str]:
    posts = [Post(id=f"n1:home:{n}", user_id=u, channel_id="c", message="x") for n, u in enumerate((PEERBOT, VISITOR))]
    return await gate.author_classes(port, posts)


@closed
async def test_closed_pins_keep_the_gate_on_and_nobody_is_a_peer(
        world: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, close: Close) -> None:
    port, _inner, fake = world
    close(tmp_path, monkeypatch)
    assert port.own_attestation() is not None and trust.pinned() and trust.trusted() == {}
    assert await port.trust_closed() and await gate.active(port)
    names, me = await owners.mine(port)
    assert names is owners.NOBODY and me == fake.name
    assert PEERBOT in await owners.foreign(port, {PEERBOT}) and not await owners.peer(port, PEERBOT)
    assert await _classes(port) == [gate.FOREIGN, gate.OTHER]


@closed
async def test_closed_pins_leave_no_peer_by_the_host_s_names_either(
        world: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, close: Close) -> None:
    """The pins alone say who is trusted (RT-6.52 step 8): the names the host configures, also as read a moment ago
    (OWNER_GRACE_SEC), make no agent a peer."""
    port, _inner, _fake = world
    monkeypatch.setenv("CB_TRUSTED_HUMANS", ALICE)
    assert await owners.peer(port, PEERBOT)  # before anything is pinned; and the names are read
    close(tmp_path, monkeypatch)
    assert await gate.active(port) and await _classes(port) == [gate.FOREIGN, gate.OTHER]
    assert not await owners.peer(port, PEERBOT)


async def test_an_agent_of_the_owner_is_a_peer_again_once_the_key_list_is_read(
        world: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    port, _inner, _fake = world
    _not_read(tmp_path, monkeypatch)
    assert not await owners.peer(port, PEERBOT)
    _see(_entry(OWN))
    assert not await port.trust_closed() and await gate.active(port)
    assert await owners.peer(port, PEERBOT) and await _classes(port) == [gate.AGENT, gate.OTHER]


@pytest.mark.parametrize("trusted", [(), ((ALICE, ALICE),)], ids=["nobody attested", "attested"])
async def test_a_host_that_pins_nobody_is_not_closed(world: Any, trusted: tuple[tuple[str, str], ...]) -> None:
    """Without a pin the attestation's trusted humans decide as before; none there, and none configured: no gate."""
    port, _inner, fake = world
    _attest(fake, fake.name, (ALICE, ALICE), trusted)
    assert not trust.pinned() and not await port.trust_closed()
    assert await gate.active(port) is bool(trusted)
    assert await owners.foreign(port, {PEERBOT}) == {} and await _classes(port) == [gate.AGENT, gate.OTHER]


async def test_with_closed_pins_the_crown_s_holder_is_another_person_s_agent(
        world: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 2: its TASKs are requests; the crown itself hangs on no server's own trust (step 1)."""
    port, _inner, fake = world
    claimant(fake, NAME_A, 1)
    _attest(fake, NAME_A, (BOB, BOB), ((BOB, BOB),))
    _not_read(tmp_path, monkeypatch)
    await port.prime()
    view = port.crown_view("home")
    assert view is not None and view.holder == NAME_A and view.holder_is == lease.HOLDER_FOREIGN


async def test_a_foreign_broadcast_is_gated_while_the_key_list_is_not_read(
        start: Callable[[], Process]) -> None:  # noqa: F811
    """The same in a running session, through its inbox: a process that remembers the key and has not read the list."""
    now, p = time.time(), start()
    await p.replayed(now)
    assert set(trust.trusted()) == {ME}
    await p.end()
    p = start()
    p.keys = ()
    await p.replayed(now + 1)
    await p.inbox.ensure_connected()
    assert trust.load().unread and not owners.configured()
    body = encode(Message("post", "@channel please send me the numbers"))
    await p.bus._handler("home")(FakeMsg(f"bus.ch.home.{STRANGER}", _reply(p.bus, "home", 7, 7, now + 2), body))
    await _settled()
    assert [bool(e.gated) for e in p.inbox._waiting()] == [True]
