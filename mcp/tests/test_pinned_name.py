"""RT-6.52 step 8, RT-6.54 step 4 (#1808): a pinned host shows its owner under the name this session's own attestation
gives for the pinned anchor. The pins, here the real ones read from the key list record, which holds no name, alone say
who is trusted; the name decides nothing."""
from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import unsigned_world as w
from test_ask_human import _Client as AskClient
from test_follow import HOLDER, _Client, _post
from test_nats_port import FakeNats
from test_ownerkeys import _entry, _rec, make_host
from test_pinning import OWN
from trust_world import VISITOR, _attest, _world

from choirbus import follow, gate, lease, mandate, ownerkeys, server, trust
from choirbus.model import Post
from choirbus.nats_port import NatsPort, person_id
from choirbus.natsbus import Attestation
from choirbus.websocket_inbox import ClassifiedEvent

ANCHOR, NAME = "alice", "alice.smith"  # the owner's anchor and what the login service calls them
OTHER = "u9"                           # whom VISITOR's account is bound to; no pin of this host names them


@pytest.fixture
def pinned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[NatsPort, FakeNats]:
    """A session of ANCHOR's on a host that read their key list; the attestation names OTHER as trusted too."""
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    make_host(tmp_path, monkeypatch)
    ownerkeys.bind(lambda: ANCHOR, lambda: ANCHOR)
    port, _inner, fake = _world()
    _attest(fake, fake.name, (ANCHOR, NAME), ((ANCHOR, NAME), (OTHER, "mallory")))
    ownerkeys.offer(_rec(_entry(OWN), anchor=ANCHOR, iat=int(time.time())), ANCHOR, 1)
    assert trust.trusted() == {ANCHOR: ""}  # the key list names nobody
    return port, fake


async def test_the_event_of_the_owner_names_them(
        pinned: tuple[NatsPort, FakeNats], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.8 step 3: `trusted_human` on a pinned host."""
    port, _fake = pinned
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(gate, "_coord", None)
    posts = [Post(id=c * 26, channel_id="c" * 26, user_id=u, message="hello")
             for c, u in (("1", person_id(ANCHOR)), ("2", person_id(OTHER)), ("3", VISITOR))]
    items = await server._event_items([ClassifiedEvent(kind="watched_channel", post=p) for p in posts])
    assert [(i["from_trusted_human"], i.get("trusted_human")) for i in items] == [(True, NAME), (False, None), (False, None)]


@pytest.mark.parametrize("theirs", ["mallory", NAME, ANCHOR], ids=["their own", "the owner's name", "the owner's anchor"])
async def test_a_name_for_an_anchor_that_is_not_pinned_adds_nobody(
        pinned: tuple[NatsPort, FakeNats], theirs: str) -> None:
    port, fake = pinned
    _attest(fake, fake.name, (ANCHOR, NAME), ((OTHER, theirs),))
    assert await port.trusted_humans() == {person_id(ANCHOR): NAME}
    assert await port.own_anchors() == {ANCHOR}
    for who in (person_id(OTHER), VISITOR):
        assert await port.may_approve(who) is False
    assert not port.permission_refuses(OTHER) and not port.permission_approves(OTHER)
    assert port.permission_target(NAME) == (ANCHOR, NAME)
    if theirs != NAME:
        assert port.permission_target(theirs) is None


async def test_the_name_follows_the_attestation_and_moves_no_trust(pinned: tuple[NatsPort, FakeNats]) -> None:
    port, fake = pinned
    _attest(fake, fake.name, (ANCHOR, "alice.jones"), ((ANCHOR, NAME), (OTHER, NAME)))  # renamed; another has the old name
    assert await port.trusted_humans() == {person_id(ANCHOR): "alice.jones"}  # the owner's name before a trusted entry's
    assert await port.may_approve(person_id(ANCHOR)) is True and await port.may_approve(person_id(OTHER)) is False


async def test_an_attestation_without_the_owners_name_keeps_the_trusted_entrys(pinned: tuple[NatsPort, FakeNats]) -> None:
    port, fake = pinned
    _attest(fake, fake.name, (ANCHOR, ""), ((ANCHOR, NAME),))
    assert await port.trusted_humans() == {person_id(ANCHOR): NAME}


async def test_without_a_pin_that_counts_or_an_attestation_a_name_makes_nobody_trusted(
        pinned: tuple[NatsPort, FakeNats]) -> None:
    port, fake = pinned
    ownerkeys.reset()  # a new process: the memory is there, the record not yet
    assert trust.pinned() and port.own_attestation() is not None
    assert await port.trusted_humans() == {} and await port.own_anchors() == frozenset()
    assert await port.trust_closed() is True
    del fake.attestations[fake.name]
    assert port.own_attestation() is None and NatsPort._pinned(None) is None


async def test_ask_human_without_human_asks_the_owner(
        pinned: tuple[NatsPort, FakeNats], monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 1, without `CB_RESPONSIBLE_HUMAN`; the HELLO names the same person (RT-6.14 step 1)."""
    port, _fake = pinned
    chat = AskClient()
    monkeypatch.setattr(chat, "trusted_humans", port.trusted_humans)
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    out = json.loads(await server.ask_human(need="Which name for the branch?", kind="question"))
    assert "refused" not in out and chat.posted[0]["message"].endswith(f"@{NAME}")
    assert await server._responsible_and_trusted(port) == (NAME, [NAME])


@pytest.mark.parametrize(("bound", "owner", "first"), [
    ({}, ANCHOR, NAME), ({"a" * 26: "aaron", "b" * 26: ANCHOR}, ANCHOR, NAME), ({}, "gone", "aaron.jones"),
], ids=["over NATS", "with accounts bound to them", "an owner no pin names"])
async def test_ask_human_without_human_asks_the_owner_among_several_pinned(
        pinned: tuple[NatsPort, FakeNats], monkeypatch: pytest.MonkeyPatch, bound: dict[str, str], owner: str,
        first: str) -> None:
    """RT-6.11 step 1: the owner before a pinned person whose anchor sorts before theirs; an owner without a pin is not added."""
    port, fake = pinned
    pins = tuple(trust.Pin(a, "", (), 4_000_000_000, 1) for a in ("aaron", ANCHOR))
    monkeypatch.setattr(trust, "load", lambda: trust.State(True, pins))
    fake.accounts = bound
    _attest(fake, fake.name, (owner, NAME if owner == ANCHOR else "gone.away"), (("aaron", "aaron.jones"), (ANCHOR, NAME)))
    chat = AskClient()
    monkeypatch.setattr(chat, "trusted_humans", port.trusted_humans)
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    out = json.loads(await server.ask_human(need="Which name for the branch?", kind="question"))
    assert "refused" not in out and chat.posted[0]["message"].endswith(f"@{first}")
    assert await port.own_anchors() == {"aaron", ANCHOR}


async def test_the_owners_name_is_known_in_a_plain_post(pinned: tuple[NatsPort, FakeNats]) -> None:
    """RT-6.11 step 3: a mention becomes the bare name, and a post that waits on them without an ask says so."""
    port, _fake = pinned
    assert await server._unmention(port, f"thanks @{NAME}, and @mallory") == (f"thanks {NAME}, and @mallory", [NAME])
    assert await server._unasked(port, f"the merge waits on {NAME}", "") == [NAME]


@pytest.mark.parametrize("name", ["bob", ""])
def test_the_pins_own_name_stays_where_the_attestation_has_none(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    pin = trust.Pin("u2", name, (), 4_000_000_000, 1)
    monkeypatch.setattr(trust, "load", lambda: trust.State(True, (pin,)))
    att = NatsPort._pinned(Attestation(ANCHOR, NAME, ((ANCHOR, NAME), ("U2", "mallory")), False, 1e9))
    assert att is not None and att.trusted == (("u2", name),)  # exactly that anchor: another letter case is another one


# --- the follow record ---------------------------------------------------------------------------------------------

class _Attested(_Client):
    """test_follow's client with this session's own attestation as the port reads it."""

    named: tuple[str, str] = (ANCHOR, NAME)

    def own_attestation(self) -> Attestation | None:
        return NatsPort._pinned(Attestation(*self.named, (self.named, (w.BOB, "bob.miller")), False, 1e12))


@pytest.fixture
def followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """ANCHOR's agent in bob's home, whose crown bob's agent holds; ANCHOR signed a follow with a key of the key list."""
    w.begin(tmp_path, monkeypatch)
    view = lease.CrownView(me="me", holder=HOLDER, holder_anchor=w.BOB, home_owner=w.BOB, holder_is=lease.HOLDER_FOREIGN)
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", view))
    monkeypatch.setattr(follow.time, "time", lambda: float(w.AT + 400))
    w.key_list(OWN)
    w.send(w.signed(w.follow_obj()))
    follow.delivered(0, first=True)
    assert trust.trusted(w.AT) == {ANCHOR: ""}
    yield
    follow.reset()


def _marks(client: _Client, task: Post, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The event's marks of the crown holder's TASK, as the server makes them."""
    async def no_mandate(_client: Any, _posts: list[Post]) -> dict[str, tuple[str, str]]:
        return {}

    monkeypatch.setattr(mandate, "judge", no_mandate)
    monkeypatch.setattr(gate, "author_class", lambda *_a: gate.FOREIGN)
    event = SimpleNamespace(kind="post", guest=False, lobby=False, post=task)
    got = asyncio.run(server._task_marks(client, [event], {}, {}, lambda _e: {}))  # type: ignore[arg-type]
    return got[task.id]


@pytest.mark.usefixtures("followed")
def test_a_signed_follow_names_the_follower(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.54 steps 4 and 6: `followed_by` and `bus_info.follow.by`."""
    task = _post(1)
    client = _Attested([task])
    got = _marks(client, task, monkeypatch)
    assert got["followed"].startswith("follow-") and got["followed_by"] == NAME
    info = asyncio.run(follow.info(client, w.AT + 400))  # type: ignore[arg-type]
    assert (info["by"], info["counts"]) == (NAME, True)


@pytest.mark.usefixtures("followed")
def test_a_follow_counts_by_the_anchor_whatever_the_attestation_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.54 step 4: no name for the signer's anchor leaves the pin's own, here none; the follow counts all the same."""
    task = _post(1)
    client = _Attested([task])
    client.named = (OTHER, NAME)
    got = _marks(client, task, monkeypatch)
    assert got["followed"].startswith("follow-") and got["followed_by"] == ""
