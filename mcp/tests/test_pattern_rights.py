"""Only a home's owner changes the home's organisation pattern, at the host (ADR-020, ADR-026 points 2 and 3,
RT-6.62 steps 3 to 5, #807).

Every attempt goes through the trust carrier's own handler (`NatsBus._on_trust_msg`) with real ES256 signatures
and has no effect; the owner's own record does. Who may publish on which trust subject is the login service's
rule, shown against a real NATS server in services/auth/internal/callout/pattern_rights_test.go.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from test_pinning import BOB_PC, DAY, NOW, OWN, Dev, _pin, _state, _times
from unsigned_world import ALICE, BOB, HOME, signed

from choirbus import follow, natsbus, pattern, pinning, signedobj, trust
from choirbus.natsbus import Attestation

AT = NOW + 120
AGENT = "agent-a"
ADMIN = "root"
ADMIN_PC, BRIDGE_KEY = Dev.make("admin-laptop"), Dev.make("bridge-made")
OWN_ATT = Attestation(owner_anchor=ALICE, owner_name=ALICE, trusted=(), cut=False, exp=NOW + DAY, home=HOME,
                      home_owner=ALICE)
# who is not the home's owner but has a passkey of their own: a member, the owner of another home, an administrator
OTHERS = pytest.mark.parametrize(("who", "key"), [(BOB, BOB_PC), ("carol", Dev.make("carol-laptop")),
                                                  (ADMIN, ADMIN_PC)],
                                 ids=["member", "owner-of-another-home", "administrator"])


def rec(kind: str, at: int = 0, **kw: Any) -> dict[str, Any]:
    return {"v": 1, "kind": "pattern", "signer": ALICE, "signer_key": "", "home": HOME, "pattern": kind,
            "partners": "none", "until": NOW + at + 30 * DAY, **_times(NOW + at)} | kw


@pytest.fixture(autouse=True)
def alices_host(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Alice's host in her own home, the carrier read to its end."""
    follow.reset()
    monkeypatch.setattr(pattern.time, "time", lambda: float(AT))
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(ALICE, OWN)))
    pattern.bind(lambda: OWN_ATT)
    follow.delivered(0, first=True)
    yield
    follow.reset()


def host_of(monkeypatch: pytest.MonkeyPatch, who: str, key: Dev) -> None:
    """The host of another person with an agent in Alice's home: it pins them, its login record names Alice as
    the home's owner."""
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(who, key)))
    pattern.bind(lambda: replace(OWN_ATT, owner_anchor=who, owner_name=who))


def carry(raw: bytes, sender: str = ALICE, *, consumer: str = f"TRUST.{AGENT}_trust", reply: str | None = None) -> None:
    """A message as a subscription hands it to the server: the subject names the publisher, the reply the
    consumer that delivered it."""
    msg = SimpleNamespace(data=raw, subject=f"trust.{HOME}.{natsbus.owner_token(sender)}",
                          reply=f"$JS.ACK.{consumer}.1.7.2.{AT}000000000.0" if reply is None else reply)
    bus: Any = SimpleNamespace(name=AGENT, _later_login=False)
    asyncio.run(natsbus.NatsBus._on_trust_msg(bus, msg))


def counts() -> str:
    got, _why = pattern.current(AT)
    return got.pattern if got is not None else "coordinator"


def test_the_owner_s_own_record_takes_effect() -> None:
    """The counter-check: the same path, the owner's passkey."""
    assert counts() == "coordinator"
    carry(signed(rec("ad-hoc")))
    assert counts() == "ad-hoc"
    carry(signed(rec("coordinator", 1)))
    assert counts() == "coordinator"
    carry(signed(rec("ad-hoc", 2)))
    assert counts() == "ad-hoc"


# --- the bridge's key, and the console login without the owner's passkey --------------------------------------

@pytest.mark.parametrize("signer_key", [OWN.cred, BRIDGE_KEY.cred], ids=["naming-the-owner-s-key", "naming-its-own"])
def test_a_key_that_is_not_the_owner_s_passkey_sets_nothing(signer_key: str) -> None:
    """The bridge (and a console server) can make a key pair and sign with it, naming the owner as signer."""
    obj = rec("ad-hoc", signer_key=signer_key)
    carry(pinning.make_envelope(obj, {"assertion": BRIDGE_KEY.assertion(signedobj.canonical(obj))}))
    assert counts() == "coordinator" and pattern._kept == {}


def test_a_record_without_a_signature_sets_nothing() -> None:
    """The console login's server may publish on the owner's subject; the unsigned form some settings take
    (RT-6.64) is none a pattern has."""
    carry(pinning.make_envelope(rec("ad-hoc", signer_key=OWN.cred), {}))
    assert counts() == "coordinator" and pattern._kept == {}


# --- a chat account: its words reach a host over the bus's posts and DMs, never the trust consumer -----------

@pytest.mark.parametrize("how", [{"consumer": f"BUS.{AGENT}_dm"}, {"consumer": f"BUS.{AGENT}"}, {"reply": "_INBOX.x"}],
                         ids=["a-dm", "a-post", "a-plain-publish"])
def test_a_record_that_does_not_come_from_the_trust_consumer_is_dropped(how: dict[str, str]) -> None:
    """Even the owner's genuine signature, sent the way a chat account's words come: the message is not read."""
    carry(signed(rec("ad-hoc")), **how)  # type: ignore[arg-type]
    assert counts() == "coordinator" and pattern._kept == {}


# --- another person: a member, the owner of another home, an administrator ------------------------------------

@OTHERS
@pytest.mark.parametrize("held", ["coordinator", "ad-hoc"])
def test_another_person_s_record_changes_nothing_on_the_owner_s_host(who: str, key: Dev, held: str) -> None:
    """Validly signed by their own passkey, on their own subject, newer than the owner's: dropped."""
    if held == "ad-hoc":
        carry(signed(rec("ad-hoc")))
    want = dict(pattern._kept)
    other = "coordinator" if held == "ad-hoc" else "ad-hoc"
    carry(signed(rec(other, 60, signer=who), key), sender=who)
    assert counts() == held and pattern._kept == want and pattern._suspended == {}


@OTHERS
def test_another_person_s_record_does_not_count_on_their_own_host(monkeypatch: pytest.MonkeyPatch, who: str,
                                                                  key: Dev) -> None:
    """Their host pins them and keeps the record, but its own login record names Alice as the home's owner."""
    host_of(monkeypatch, who, key)
    carry(signed(rec("ad-hoc", signer=who), key), sender=who)
    assert set(pattern._kept) == {HOME}  # it verified here: only the ownership stands in the way
    assert counts() == "coordinator"


@OTHERS
def test_the_owner_s_record_re_sent_on_another_person_s_subject_changes_nothing(who: str, key: Dev) -> None:
    """A genuine record of the owner counts only as published by the owner: whoever else holds it (one signed
    and not sent, say) cannot put it into force."""
    carry(signed(rec("ad-hoc")), sender=who)
    assert counts() == "coordinator" and pattern._kept == {}
