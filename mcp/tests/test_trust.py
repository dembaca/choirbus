"""The host's pin and the gate around it (RT-6.52, RT-6.55, ADR-024 points 1 and 2): the pins as
the only trusted people, unsigned approvals refused on a pinned host, `bus_info` and the start note.
From 0.130.0 (ADR-038) the pin comes from the fixed pin or the key list record (`ownerkeys`, tested in
test_ownerkeys.py); here it is handed in as the state `ownerkeys.overlay` would make. A host without
one runs as before."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from collections.abc import Callable

import asyncio
import pytest
from trust_world import ALICE, HUMAN, _attest, _world

from choirbus import asks, channel, gate, joinfile, ownerkeys, server, signedobj, trust
from choirbus.nats_port import NatsPort, person_id
from choirbus.natsbus import Attestation

NOW = 1_800_000_000
RP, ORIGIN = "console.example.org", "https://console.example.org"

Pins = Callable[..., None]


def _key(cred: str, label: str = "Laptop") -> dict[str, str]:
    return {"cred": signedobj.b64u(cred.encode()), "pub": signedobj.b64u(b"k" * 91), "alg": "ES256", "label": label}


def _pin(anchor: str = "u2", name: str = "bob", *, until: int = NOW + 86400 * 30) -> trust.Pin:
    return trust.Pin(anchor, name, (_key("cred-" + anchor),), until, NOW)


@pytest.fixture()
def pins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Pins:
    """Hands the host a pin state, as the fixed pin or the key list record would make it (RT-6.55)."""
    monkeypatch.setattr(joinfile, "directory", lambda: tmp_path / "settings")
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: base)

    def put(*p: trust.Pin, problem: str = "") -> None:
        state = trust.State(True, p, RP, ORIGIN, problem=problem)
        monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: state)
    return put


# --- the gate on the port --------------------------------------------------------------------

async def test_an_unpinned_host_is_as_before() -> None:
    port, _inner, _fake = _world()
    assert await port.trusted_humans() == {HUMAN: "alice", person_id("u1"): "alice"}
    assert port.permission_approves("u1") is True


async def test_on_a_pinned_host_the_pins_alone_say_who_is_trusted(pins: Pins) -> None:
    pins(_pin("u2", "bob", until=4_000_000_000))
    port, _inner, fake = _world()
    fake.accounts["b" * 26] = "u2"
    # the login service attests alice (u1); the pin names bob (u2): only bob is trusted
    assert await port.trusted_humans() == {"b" * 26: "bob", person_id("u2"): "bob"}
    assert await port.may_approve(person_id("u2")) is True
    assert await port.may_approve(person_id("u1")) is False and await port.may_approve(HUMAN) is False
    assert await port.own_anchors() == frozenset({"u2"})


def test_the_pinned_attestation_names_the_owner_and_never_another_person(pins: Pins) -> None:
    pins(_pin("u2", "bob", until=4_000_000_000))
    att = Attestation("u2", "bob", (("u3", "cy"), ("u9", "mallory")), False, 1e9)
    pinned = NatsPort._pinned(att)
    assert pinned is not None and pinned.trusted == (("u2", "bob"),)


async def test_on_a_pinned_host_with_a_pin_that_cannot_be_used_nobody_is_trusted(pins: Pins) -> None:
    pins(problem="the owner's key list is not read yet: nothing counts")
    port, _inner, _fake = _world()
    assert await port.trusted_humans() == {}
    assert await port.may_approve(person_id("u1")) is False and await port.own_anchors() == frozenset()


async def test_a_pinned_host_trusts_nobody_the_attestation_adds_and_needs_the_attestation_to_be_on_the_bus(
        pins: Pins) -> None:
    pins(_pin("u2", "bob", until=4_000_000_000))
    port, _inner, fake = _world()
    _attest(fake, fake.name, ("u1", "alice"), ALICE + (("u9", "mallory"),))
    assert set(await port.trusted_humans()) == {person_id("u2")}  # never u1 or u9
    del fake.attestations[fake.name]
    assert await port.trusted_humans() == {}  # no attestation: not on the bus, nobody


async def test_an_unsigned_permission_verdict_approves_nothing_on_a_pinned_host(pins: Pins) -> None:
    pins(_pin("u1", "alice", until=4_000_000_000))
    port, _inner, _fake = _world()
    assert await port.may_approve(person_id("u1")) is True  # a pinned person's words still count...
    assert port.permission_approves("u1") is False  # ...but an unsigned verdict never (ADR-022 point 5)
    assert port.permission_refuses("u1") is True  # a refusal needs no signature (point 2, #1382)
    assert port.permission_refuses("u2") is False and port.permission_refuses("") is False


async def test_a_pinned_anchor_without_a_name_never_takes_another_persons(pins: Pins) -> None:
    """RT-6.13 step 7: the attestation's owner name stands in for its owner's anchor alone: a prompt
    is never asked for another pinned anchor (u2) under the owner's name (alice, u1)."""
    pins(_pin("u2", "", until=4_000_000_000))
    port, _inner, _fake = _world()
    att = port.own_attestation()
    assert att is not None and (att.owner_anchor, att.owner_name) == ("u1", "alice")
    assert port.permission_target("") == ("u2", "")  # the bridge refuses an empty name
    assert port.permission_target("alice") is None


# --- the unsigned approvals the server refuses -----------------------------------------------

def _ask(uid: str, post_id: str, **kw: Any) -> None:
    asks.add(uid, post_id, "dembaca", **kw)


@pytest.mark.parametrize("kind, item, expected", [
    ("post", {}, True),                                    # a reply in an approval ask's thread
    ("reaction", {"answer": "yes"}, True),                 # 👍
    ("reaction", {"choice": 2}, True),                     # a keycap
    ("reaction", {"answer": "no"}, False),                 # a plain refusal needs no signature
    ("reaction", {"answer": "no", "chosen": "no, ask @x"}, True),  # on a two-answer ask 👎 picks an answer
    ("reaction", {}, False),                               # a remark answers nothing
])
def test_an_unsigned_answer_to_an_approval_counts_nothing_on_a_pinned_host(
        pins: Pins, kind: str, item: dict[str, Any], expected: bool) -> None:
    pins(_pin())
    _ask("bot1", "ask1")
    assert server._unsigned_approval("bot1", "ask1", kind, item) is expected


def test_a_question_and_a_post_that_is_no_ask_are_of_the_class_approach(pins: Pins) -> None:
    pins(_pin())
    _ask("bot1", "q1", kind="question")
    assert server._unsigned_approval("bot1", "q1", "post", {}) is False
    assert server._unsigned_approval("bot1", "no-ask", "post", {}) is False


def test_an_unpinned_host_refuses_no_answer(pins: Pins) -> None:  # noqa: ARG001 — no pin handed in
    _ask("bot1", "ask1")
    assert server._unsigned_approval("bot1", "ask1", "post", {}) is False


def test_an_unsigned_yes_says_where_the_signed_answer_comes_from_also_in_the_pushed_tag(pins: Pins) -> None:
    """RT-6.52 (#1153): `unsigned` alone was read as "no right": the event carries `unsigned_hint`
    (the console's Asks page with a passkey, or the go at the terminal), and a pushed tag carries
    both, which it did not carry before."""
    pins(_pin())
    _ask("bot1", "ask1")
    item: dict[str, Any] = {"kind": "reaction", "answer": "yes", "post": {"id": "r1", "root_id": "ask1"}}
    server._mark_unsigned("bot1", "ask1", gate.TRUSTED, "reaction", item)
    assert item["not_approver"] is True and item["unsigned"] is True
    assert "console's Asks page" in item["unsigned_hint"] and "terminal" in item["unsigned_hint"]
    meta = channel.notification(item)["meta"]
    assert meta["unsigned"] == "true" and meta["not_approver"] == "true"
    assert meta["unsigned_hint"] == server.UNSIGNED_HINT
    plain: dict[str, Any] = {"kind": "reaction", "answer": "no", "post": {"id": "r2", "root_id": "ask1"}}
    server._mark_unsigned("bot1", "ask1", gate.TRUSTED, "reaction", plain)  # a plain 👎: no hint
    assert "unsigned_hint" not in channel.notification(plain)["meta"]


async def test_bus_info_names_an_attested_person_without_a_name_by_the_anchor() -> None:
    """#1153 (RT-6.52, RT-6.42): an attestation that names an anchor without a name showed
    `username: null`, read as a missing account record; a person over NATS shows the anchor."""
    class _Client:
        trusted_source = "the login service's attestation of this session"

        async def trusted_humans(self) -> dict[str, str]:
            return {person_id("dembaca"): "", "mm-account": "", person_id("carol"): "Carol"}

    humans = (await server._no_bot_trust(_Client()))["trusted_humans"]["humans"]  # type: ignore[arg-type]
    assert humans == [{"id": person_id("dembaca"), "username": "dembaca"},
                      {"id": "mm-account", "username": None},
                      {"id": person_id("carol"), "username": "Carol"}]


# --- bus_info and the start note -----------------------------------------------------------------

def test_bus_info_shows_the_pins_on_a_host_that_pins(pins: Pins) -> None:
    pins(_pin())
    line = asyncio.run(server._trust_line())
    assert line["trust"]["pinned"] is True and line["trust"]["pins"][0]["anchor"] == "u2"
    assert "warning" not in line["trust"]


def test_bus_info_warns_on_a_host_without_a_pin_and_names_the_keys_page_and_the_fixed_pin(pins: Pins) -> None:  # noqa: ARG001
    """RT-6.52 step 1, ADR-024 point 9, ADR-038: an unpinned host says so in bus_info, names the console's
    page "Manage", under "Your Passkeys", and CB_OWNER_PIN, no command at the host, and tells the agent never to pin itself."""
    line = asyncio.run(server._trust_line())["trust"]
    assert line["pinned"] is False
    assert "pins nobody" in line["warning"] and "Your Passkeys" in line["warning"] and "CB_OWNER_PIN" in line["warning"]
    assert "choirbus-trust" not in line["warning"] and "never you" in line["warning"]
    assert "hidden" not in line and "writable" not in line
    assert trust.note() == ""  # the session's start line stays as it was: bus_info says it


def test_the_start_note_and_the_hooks_carry_a_pin_that_cannot_be_used(pins: Pins) -> None:
    from choirbus import hookapi
    assert not any(n.startswith("trust:") for n in hookapi.start_notes())
    pins(problem="the owner's key list is not read yet: nothing counts")
    assert any(n.startswith("trust:") and "nobody is trusted" in n for n in hookapi.start_notes())


def test_the_module_reads_no_file_of_the_settings_directory_and_writes_nothing() -> None:
    """ADR-038 point 4: ~/.config/choirbus holds nothing the server reads; only whether an old file is
    there is looked at, for the start note."""
    src = Path(trust.__file__).read_text()
    for word in ("os.replace", "os.O_WRONLY", "write_bytes", "write_text", ".chmod(", "open(", "read_bytes",
                 "read_text", "os.read("):
        assert word not in src, word
    for gone in ("FILE", "MARK", "reset", "load_file", "encode_file"):
        assert not hasattr(trust, gone), gone


# --- #1881 (RT-6.56 step 5b): a host that can take no signed answer at all ------------------------

def _no_key(anchor: str = "u2") -> trust.Pin:
    """The pin whose key counts for no approval (RT-6.55): an older key that no counted one signed in."""
    return trust.Pin(anchor, "bob", (_key("cred-" + anchor),), NOW + 86400 * 30, NOW, frozenset({"cred-old"}))


def test_bus_info_says_no_signed_answer_counts_where_no_key_of_the_owner_approves(pins: Pins) -> None:
    """#1881: pinned and no problem, yet no key of the owner's counts for approvals: every signature is refused
    there and the console offers no gesture, so `bus_info` says it once, in its own words."""
    pins(_no_key())
    line = asyncio.run(server._trust_line())["trust"]
    assert line["pinned"] is True and line["warning"] == trust.NO_APPROVING_KEY_WARNING
    assert "no signed answer can be taken" in line["warning"] and "Your Passkeys" in line["warning"]


def test_bus_info_stays_quiet_where_a_key_approves(pins: Pins) -> None:
    pins(_pin("u2", "bob", until=NOW + 86400 * 30))
    assert "warning" not in asyncio.run(server._trust_line())["trust"]


def test_a_problem_speaks_for_itself_and_the_new_warning_stays_out_of_it(pins: Pins) -> None:
    pins(_no_key(), problem="the owner's key list is not read yet: nothing counts")
    line = asyncio.run(server._trust_line())["trust"]
    assert "problem" in line and "warning" not in line
