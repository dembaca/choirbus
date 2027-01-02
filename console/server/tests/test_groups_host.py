"""The Agents page grouped by host (#1623, RT-6.43 step 11): one group per proven owner and
machine, as the graph's frames; a machine the viewer may not see is in no answer."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from choirbus.natsbus import encode_machine
from console_server import groups
from console_server.app import Console
from console_server.fleet import person_id
from test_everyone import console, person_login  # noqa: F401 — the fixture
from test_fleet import attestation_of
from test_http import get
from test_person import Dialer, ack, logged_in, record

# agent: the owner token of its records' subjects, its attested owner, the machine it states
AGENTS = {
    "hers": ("ann~k", "ann.k", "box-of-ann"),
    "hers-too": ("ann~k", "ann.k", "Kubernetes"),
    "his": ("bob", "bob", "Kubernetes"),
    "his-too": ("bob", "bob", "box-of-bob"),
    "claims-her": ("ann~k", "bob", "box-of-mallory"),   # only its subject names her
    "attested-hers": ("bob", "ann.k", "box-of-trent"),  # only its attestation names her
}
HIDDEN = ("his", "his-too", "claims-her", "attested-hers")


async def _deliver(view: Any, conn: Any) -> None:
    """The agents' presences, machine records and attestations, as the bus delivers them."""
    seq = 1
    for agent, (token, anchor, machine) in AGENTS.items():
        for subject, data in (
                (f"presence.{token}.{agent}", b'{"v":1,"status":"online"}'),
                (f"presence.machine.{token}.{agent}", encode_machine(machine)),
                attestation_of(agent, anchor, anchor.split(".")[0])):
            seq += 1
            await conn.subs[view.reader.deliver_presence](
                SimpleNamespace(subject=subject, data=data, reply=ack("svc-own-name", seq)))


def _agents(doc: dict[str, Any]) -> dict[str, list[str]]:
    return {g["key"]: g["agents"] for g in doc["groups"]}


@pytest.mark.parametrize("scope", groups.SCOPES)
async def test_a_member_learns_no_machine_of_another_persons_agents(console: Console, scope: str) -> None:  # noqa: F811
    """The route's whole answer names no machine the viewer may not see and no owner of one; the
    agents on them share the last group with no word of why."""
    dialer = Dialer()
    cookie = await person_login(console, dialer=dialer)
    view = console.sessions.views()[0]
    await dialer.conns[0].subs[view.reader.deliver_presence](record(view.reader, 1))
    await _deliver(view, dialer.conns[0])
    status, _h, body = await get(console, f"/v1/groups?by=host&scope={scope}", cookie=cookie)
    text = body.decode() if isinstance(body, bytes) else body
    assert status == 200, text
    for secret in ("box-of-bob", "box-of-mallory", "box-of-trent", person_id("bob")):
        assert secret not in text
    doc = json.loads(body)
    me = person_id("ann~k")
    own = {f"machine:{me}\u001fbox-of-ann": ["hers"], f"machine:{me}\u001fKubernetes": ["hers-too"]}
    assert {k: v for k, v in _agents(doc).items() if k} == own
    # no heading names an owner: one would say that somebody else's machine has the same name
    assert not any("owner" in g for g in doc["groups"])
    last = doc["groups"][-1]
    assert (last["key"], last["label"]) == ("", "Host unknown")
    if scope == "everyone":
        assert last["agents"] == sorted(HIDDEN)
    # one rule: the groups hold exactly what the cards, which the graph frames, state
    cards = {c["name"]: c for c in view.fleet.cards(view.anchor())}
    assert {n for n, c in cards.items() if c.get("machine")} == {n for v in own.values() for n in v}


async def test_an_operator_sees_two_persons_machines_of_one_name_apart(console: Console) -> None:  # noqa: F811
    """An operator sees every machine; one no attestation proves an owner of stands alone."""
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.views()[0]
    await _deliver(view, dialer.conns[0])
    _status, _h, body = await get(console, "/v1/groups?by=host&scope=everyone", cookie=cookie)
    doc = json.loads(body)
    ann, bob = person_id("ann~k"), person_id("bob")
    assert _agents(doc) == {
        f"machine:{ann}\u001fbox-of-ann": ["hers"], f"machine:{ann}\u001fKubernetes": ["hers-too"],
        f"machine:{bob}\u001fKubernetes": ["his"], f"machine:{bob}\u001fbox-of-bob": ["his-too"],
        "machine:agent:claims-her\u001fbox-of-mallory": ["claims-her"],
        "machine:agent:attested-hers\u001fbox-of-trent": ["attested-hers"]}
    # only the two of one name say whose they are, in the order of their owners
    assert [(g["label"], g["owner"]) for g in doc["groups"] if "owner" in g] == [
        ("Kubernetes", "ann"), ("Kubernetes", "bob")]


def test_a_machine_name_that_stands_twice_names_only_proven_owners() -> None:
    """The name is the one the viewer's card states as `for`; without a proven person there is none."""
    def card(name: str, machine: str, owner: str | None) -> dict[str, Any]:
        return {"name": name, "state": "idle", "home": "~a", "guests": [], "for": f"of-{name}",
                "machine": machine, "machineOwner": owner}
    cards = [card("a", "box", "person:1"), card("b", "box", None), card("c", "zoo", "person:1"),
             card("d", "Host unknown", "person:1"), card("e", "", None)]
    got = groups.groups(cards, [], [], by="host", scope="everyone", own=[], own_or_trusted=[])["groups"]
    assert {g["agents"][0]: g.get("owner") for g in got} == {
        "a": "of-a", "b": None, "c": None, "d": None, "e": None}


def test_the_agents_of_no_known_machine_come_last_whatever_they_ask() -> None:
    def card(name: str, **machine: Any) -> dict[str, Any]:
        return {"name": name, "state": "idle", "home": "~a", "guests": [], "for": "ann", **machine}
    cards = [card("none", machine=None, machineOwner=None), card("hidden"),
             card("z", machine="zoo", machineOwner="person:1"), card("b", machine="box", machineOwner="person:1")]
    asks = [{"by": "hidden", "end": "open", "for_me": True}]
    got = groups.groups(cards, asks, [], by="host", scope="everyone", own=[], own_or_trusted=[])["groups"]
    assert [(g["label"], g["agents"]) for g in got] == [
        ("box", ["b"]), ("zoo", ["z"]), ("Host unknown", ["hidden", "none"])]


def test_the_status_grouping_of_an_older_page_answers_by_home() -> None:
    card = {"name": "a", "state": "idle", "home": "~a", "guests": []}
    def ask(by: str) -> dict[str, Any]:
        return groups.groups([card], [], [], by=by, scope="everyone", own=[], own_or_trusted=[])
    assert "status" not in groups.BY
    assert ask("status") == ask("home")
