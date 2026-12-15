"""What a host checks of a person's signed objects and what each does to its pins (RT-6.52, ADR-024
points 3 to 7), with a software passkey that signs as a browser's would. Forged and replayed objects,
a removal racing an acceptance, a credential of another person, the terms."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519

from choirbus import pinning, signedobj, trust
from choirbus.signedobj import SignedObjectError as Refused
from choirbus.signedobj import b64u

RP, ORIGIN = "console.example.org", "https://console.example.org"
NOW = 1_800_000_000
DAY = 86400
CODE = "ABCDEFGHIJKLMNOP"  # the owner-key's code, 16 characters
INVITE_CODE = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"[:26]
SALT = bytes(range(16))
OWNER, ANN, BOB = "hu:owner", "hu:ann", "hu:bob"


@dataclass
class Dev:
    """A passkey: an ES256 key and its credential id."""

    name: str
    priv: ec.EllipticCurvePrivateKey

    @classmethod
    def make(cls, name: str) -> Dev:
        return cls(name, ec.generate_private_key(ec.SECP256R1()))

    @property
    def cred(self) -> str:
        return b64u(f"cred-{self.name}".encode())

    @property
    def key(self) -> dict[str, str]:
        spki = self.priv.public_key().public_bytes(serialization.Encoding.DER,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo)
        return {"cred": self.cred, "pub": b64u(spki), "alg": "ES256", "label": self.name}

    def assertion(self, raw: bytes, *, flags: int = 0x05, origin: str = ORIGIN) -> dict[str, str]:
        client = json.dumps({"type": "webauthn.get", "origin": origin,
                             "challenge": b64u(hashlib.sha256(raw).digest())}, separators=(",", ":")).encode()
        auth = hashlib.sha256(RP.encode()).digest() + bytes([flags]) + bytes(4)
        sig = self.priv.sign(auth + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {"authenticator_data": b64u(auth), "client_data_json": b64u(client), "signature": b64u(sig)}


OWN, ANN_PC, ANN_PHONE, BOB_PC = (Dev.make(n) for n in ("owner-yubikey", "ann-laptop", "ann-phone", "bob-laptop"))


def _times(iat: int = NOW, life: int = 3600) -> dict[str, Any]:
    return {"iat": iat, "exp": iat + life, "nonce": b64u(bytes(16))}


def _wrap(obj: dict[str, Any], **proofs: Any) -> pinning.Checked:
    return pinning.parse_envelope(pinning.make_envelope(obj, proofs))


def _signed(obj: dict[str, Any], dev: Dev, **more: Any) -> pinning.Checked:
    return _wrap(obj, assertion=dev.assertion(signedobj.canonical(obj)), **more)


def _pin(anchor: str, dev: Dev, *, owner: bool = False, until: int = NOW + 60 * DAY, confirmed: int = NOW - DAY,
         classes: tuple[str, ...] = ("approach", "effect"), keys: tuple[Dev, ...] = ()) -> trust.Pin:
    return trust.Pin(anchor, anchor, owner, tuple(d.key for d in (dev, *keys)), classes,
                     () if owner else ("agent-a",), () if owner else ("home-x",), until, confirmed, "")


def _state(*pins: trust.Pin, removed: dict[str, int] | None = None) -> trust.State:
    return trust.State(True, pins, RP, ORIGIN, MappingProxyType(removed or {}))


def _host(*pins: trust.Pin, now: int = NOW + 60, removed: dict[str, int] | None = None) -> pinning.Host:
    return pinning.Host(_state(*(pins or (_pin(OWNER, OWN, owner=True),)), removed=removed),
                        frozenset({"agent-a", "agent-b"}), frozenset({"home-x"}), now)


def _code_key() -> ed25519.Ed25519PrivateKey:
    seed, _ = signedobj.derive_code_key(INVITE_CODE, SALT)
    return ed25519.Ed25519PrivateKey.from_private_bytes(seed)


def _invitation(**kw: Any) -> dict[str, Any]:
    _, public = signedobj.derive_code_key(INVITE_CODE, SALT)
    return {"v": 1, "kind": "invitation", "signer": OWNER, "signer_key": OWN.cred, "person": ANN,
            "agents": ["agent-a"], "homes": ["home-x"], "classes": ["approach", "effect"],
            "until": NOW + 30 * DAY, "salt": b64u(SALT), "code_key": b64u(public), "class": "host",
            "action": "trust", **_times(life=7 * DAY)} | kw


def _inv(**kw: Any) -> pinning.Checked:
    return _signed(_invitation(**kw), OWN)


def _acceptance(inv: pinning.Checked, dev: Dev = ANN_PC, **kw: Any) -> pinning.Checked:
    obj = {"v": 1, "kind": "acceptance", "invitation": inv.digest, "signer": ANN, "key": dev.key,
           "iat": NOW + 10, "exp": inv.obj["exp"], "nonce": b64u(bytes(16))} | kw
    raw = signedobj.canonical(obj)
    return _wrap(obj, assertion=dev.assertion(raw), code_sig=b64u(_code_key().sign(raw)))


def _rule(fn: Any, *args: Any, **kw: Any) -> str:
    with pytest.raises(Refused) as e:
        fn(*args, **kw)
    return e.value.rule


# --- the envelope ----------------------------------------------------------------------------

def test_an_envelope_carries_exactly_the_proofs_of_its_kind() -> None:
    obj = _invitation()
    assert _rule(pinning.parse_envelope, pinning.make_envelope(obj, {})) == "proof"
    assert _rule(pinning.parse_envelope, pinning.make_envelope(
        obj, {"assertion": OWN.assertion(b""), "mac": "AA"})) == "proof"
    bad = OWN.assertion(b"")
    del bad["signature"]
    assert _rule(pinning.parse_envelope, pinning.make_envelope(obj, {"assertion": bad})) == "proof"
    env = json.loads(pinning.make_envelope(obj, {"assertion": OWN.assertion(b"")}))
    env["kind"] = "approval"
    assert _rule(pinning.parse_envelope, json.dumps(env, sort_keys=True, separators=(",", ":")).encode()) == "envelope"


def test_an_object_whose_bytes_are_not_canonical_is_no_object() -> None:
    obj = _invitation()
    spaced = json.dumps(obj, sort_keys=True).encode()  # with spaces: another spelling of the value
    env = signedobj.canonical({"v": 1, "kind": "envelope", "object": b64u(spaced),
                               "proofs": {"assertion": OWN.assertion(spaced)}})
    assert _rule(pinning.parse_envelope, env) == "not-canonical"


# --- point 3: the owner's first key ----------------------------------------------------------

def _owner_key(dev: Dev = OWN, **kw: Any) -> pinning.Checked:
    obj = {"v": 1, "kind": "owner-key", "anchor": OWNER, "host": "host-1", "key": dev.key, "rp": RP,
           "origin": ORIGIN, **_times(life=600)} | kw
    raw = signedobj.canonical(obj)
    return _wrap(obj, assertion=dev.assertion(raw), mac=b64u(signedobj.owner_key_mac(CODE, raw)))


def _first(c: pinning.Checked, **kw: Any) -> trust.State:
    args: dict[str, Any] = {"code": CODE, "login_anchor": OWNER, "name": "dembaca", "rp": RP, "origin": ORIGIN,
                            "state": trust.State(), "now": NOW + 30} | kw
    return pinning.owner_key(c, **args)


def test_the_owner_key_pins_the_owner_with_every_class_and_agent() -> None:
    st = _first(_owner_key())
    (pin,) = st.pins
    assert pin.owner and pin.anchor == OWNER and pin.classes == signedobj.CLASSES and pin.agents == pin.homes == ()
    assert pin.keys[0]["label"] == "owner-yubikey" and pin.until == NOW + 30 + signedobj.TERM_MAX
    assert st.rp == RP and st.origin == ORIGIN and st.pinned


@pytest.mark.parametrize("why, make, kw, rule", [
    ("another code", lambda: _owner_key(), {"code": "ABCDEFGHIJKLMNOQ"}, "mac"),
    ("another login", lambda: _owner_key(), {"login_anchor": "hu:mallory"}, "anchor"),
    ("another console", lambda: _owner_key(), {"origin": "https://evil.example.org"}, "origin"),
    ("an expired code", lambda: _owner_key(), {"now": NOW + 601}, "expired"),
    ("a future iat", lambda: _owner_key(), {"now": NOW - 120}, "iat-future"),
    ("the object's anchor is not the login's", lambda: _owner_key(anchor="hu:mallory"), {}, "anchor"),
])
def test_an_owner_key_the_host_did_not_ask_for_pins_nothing(why: str, make: Any, kw: dict[str, Any], rule: str) -> None:
    assert _rule(_first, make(), **kw) == rule, why


def test_an_owner_key_signed_by_another_key_than_it_names_is_refused() -> None:
    obj = {"v": 1, "kind": "owner-key", "anchor": OWNER, "host": "host-1", "key": OWN.key, "rp": RP,
           "origin": ORIGIN, **_times(life=600)}
    raw = signedobj.canonical(obj)
    forged = _wrap(obj, assertion=BOB_PC.assertion(raw), mac=b64u(signedobj.owner_key_mac(CODE, raw)))
    assert _rule(_first, forged) == "signature"


def test_an_owner_key_for_an_anchor_pinned_as_a_person_is_refused() -> None:
    state = _state(_pin(OWNER, ANN_PC))  # the host's login anchor is pinned as an ordinary person
    assert _rule(_first, _owner_key(), state=state) == "pinned"


def test_a_second_owner_key_needs_a_reset_first() -> None:
    first = _first(_owner_key())
    assert _rule(_first, _owner_key(OWN), state=first) == "owner-pinned"
    assert _rule(_first, _owner_key(Dev.make("other")), state=first) == "owner-pinned"


def test_an_owner_key_the_assertion_of_which_lacks_user_verification_is_refused() -> None:
    obj = {"v": 1, "kind": "owner-key", "anchor": OWNER, "host": "host-1", "key": OWN.key, "rp": RP,
           "origin": ORIGIN, **_times(life=600)}
    raw = signedobj.canonical(obj)
    weak = _wrap(obj, assertion=OWN.assertion(raw, flags=0x01), mac=b64u(signedobj.owner_key_mac(CODE, raw)))
    assert _rule(_first, weak) == "user-verification"


# --- point 4: invitation, acceptance, confirmation -------------------------------------------

def test_an_invitation_signed_by_the_owners_pinned_key_is_taken() -> None:
    inv = _inv()
    assert pinning.invitation(inv, _host()) is inv


@pytest.mark.parametrize("why, kw, rule", [
    ("a scope that is not this host's agent", {"agents": ["agent-z"]}, "scope"),
    ("a home that is not of this host's agents", {"homes": ["home-y"]}, "scope"),
    ("the owner invites themselves", {"person": OWNER}, "person"),
    ("a credential that is not the owner's", {"signer_key": b64u(b"cred-x")}, "signer-key"),
    ("another signer", {"signer": ANN}, "signer"),
    ("signed in the future", {"iat": NOW + 600, "exp": NOW + 600 + 3600}, "iat-future"),
])
def test_a_forged_invitation_is_refused(why: str, kw: dict[str, Any], rule: str) -> None:
    assert _rule(pinning.invitation, _inv(**kw), _host()) == rule, why


def test_an_invitation_by_a_pinned_person_who_is_not_the_owner_is_refused() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC))
    inv = _signed(_invitation(signer=ANN, signer_key=ANN_PC.cred, person=BOB), ANN_PC)
    assert _rule(pinning.invitation, inv, host) == "signer"


def test_an_invitation_signed_by_another_device_than_it_names_is_refused() -> None:
    inv = _wrap(_invitation(), assertion=BOB_PC.assertion(signedobj.canonical(_invitation())))
    assert _rule(pinning.invitation, inv, _host()) == "signature"


def test_an_invitation_without_a_fresh_gesture_is_refused() -> None:
    obj = _invitation()
    inv = _wrap(obj, assertion=OWN.assertion(signedobj.canonical(obj), flags=0x01))
    assert _rule(pinning.invitation, inv, _host()) == "user-verification"


def test_an_invitation_the_owners_pin_of_which_has_ended_is_refused() -> None:
    host = _host(_pin(OWNER, OWN, owner=True, until=NOW))
    assert _rule(pinning.invitation, _inv(), host) == "signer"


def test_an_invitation_that_reached_a_host_after_its_exp_is_still_checked_by_its_signed_times() -> None:
    inv = _inv()
    assert pinning.invitation(inv, _host(now=NOW + 9 * DAY)) is inv  # a host that was away takes it (point 4)


def test_the_host_without_pins_takes_no_object() -> None:
    assert _rule(pinning.invitation, _inv(), pinning.Host(trust.State(), frozenset({"agent-a"}),
                                                          frozenset({"home-x"}), NOW)) == "not-pinned"


def test_an_acceptance_with_both_signatures_is_a_pending_pin() -> None:
    inv = _inv()
    pending = pinning.acceptance(_acceptance(inv), inv, _host())
    assert pending.person == ANN and pending.key["cred"] == ANN_PC.cred and pending.classes == ("approach", "effect")
    assert pending.agents == ("agent-a",) and pending.until == NOW + 30 * DAY and pending.invitation == inv.digest
    assert pending.expires == inv.obj["exp"] + 7 * DAY


@pytest.mark.parametrize("why, kw, rule", [
    ("another invitation's digest", {"invitation": "1" * 64}, "invitation"),
    ("another person", {"signer": BOB}, "person"),
    ("an exp that is not the invitation's", {"exp": NOW + 99}, "time"),
    ("signed after the invitation's exp", {"iat": NOW + 8 * DAY, "exp": NOW + 7 * DAY}, "time"),
    ("signed before the invitation", {"iat": NOW - 1}, "time"),
    ("signed in the future", {"iat": NOW + 3600}, "iat-future"),
])
def test_a_forged_acceptance_is_refused(why: str, kw: dict[str, Any], rule: str) -> None:
    inv = _inv()
    if rule == "iat-future":
        host = _host(now=NOW - 120 + 3600 - 3600)
    else:
        host = _host()
    obj = {"v": 1, "kind": "acceptance", "invitation": inv.digest, "signer": ANN, "key": ANN_PC.key,
           "iat": NOW + 10, "exp": inv.obj["exp"], "nonce": b64u(bytes(16))} | kw
    raw = signedobj.canonical(obj)
    try:
        acc = _wrap(obj, assertion=ANN_PC.assertion(raw), code_sig=b64u(_code_key().sign(raw)))
    except Refused as e:  # an exp over the kind's life is the reader's refusal
        assert e.rule == "life"
        return
    assert _rule(pinning.acceptance, acc, inv, host) == rule, why


def test_an_acceptance_without_the_code_is_refused() -> None:
    inv = _inv()
    wrong = ed25519.Ed25519PrivateKey.from_private_bytes(bytes(range(40, 72)))
    obj = {"v": 1, "kind": "acceptance", "invitation": inv.digest, "signer": ANN, "key": ANN_PC.key,
           "iat": NOW + 10, "exp": inv.obj["exp"], "nonce": b64u(bytes(16))}
    raw = signedobj.canonical(obj)
    acc = _wrap(obj, assertion=ANN_PC.assertion(raw), code_sig=b64u(wrong.sign(raw)))
    assert _rule(pinning.acceptance, acc, inv, _host()) == "signature"


def test_an_acceptance_by_a_carrier_that_holds_the_invitation_but_not_the_code_is_refused() -> None:
    """A carrier sees the invitation and can make a key of its own, but not the code key's signature."""
    inv = _inv()
    mallory = Dev.make("mallory")
    obj = {"v": 1, "kind": "acceptance", "invitation": inv.digest, "signer": ANN, "key": mallory.key,
           "iat": NOW + 10, "exp": inv.obj["exp"], "nonce": b64u(bytes(16))}
    raw = signedobj.canonical(obj)
    acc = _wrap(obj, assertion=mallory.assertion(raw), code_sig=b64u(mallory.priv.sign(raw, ec.ECDSA(hashes.SHA256()))[:64]))
    assert _rule(pinning.acceptance, acc, inv, _host()) == "signature"


def test_an_acceptance_signed_by_another_key_than_it_names_is_refused() -> None:
    inv = _inv()
    obj = {"v": 1, "kind": "acceptance", "invitation": inv.digest, "signer": ANN, "key": ANN_PC.key,
           "iat": NOW + 10, "exp": inv.obj["exp"], "nonce": b64u(bytes(16))}
    raw = signedobj.canonical(obj)
    acc = _wrap(obj, assertion=BOB_PC.assertion(raw), code_sig=b64u(_code_key().sign(raw)))
    assert _rule(pinning.acceptance, acc, inv, _host()) == "signature"


def test_a_credential_pinned_for_another_person_cannot_be_accepted_again() -> None:
    inv = _inv()
    host = _host(_pin(OWNER, OWN, owner=True), _pin(BOB, ANN_PC))  # ann's device is bob's pinned key
    assert _rule(pinning.acceptance, _acceptance(inv), inv, host) == "credential"


def test_a_person_pinned_already_needs_key_added_not_a_second_acceptance() -> None:
    inv = _inv()
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PHONE))
    assert _rule(pinning.acceptance, _acceptance(inv), inv, host) == "pinned"


@pytest.mark.parametrize("removed_at", [NOW, NOW + 5, NOW + 10, NOW + 11])
def test_a_removal_that_arrived_first_is_not_undone_by_an_older_grant(removed_at: int) -> None:
    """Equal to the invitation's iat, between the two, equal to the acceptance's, after both: the
    invitation (iat NOW) is no later than every one of these, so it is outdated and the acceptance
    with it (ADR-024 point 7)."""
    inv = _inv()
    assert _rule(pinning.acceptance, _acceptance(inv), inv, _host(removed={ANN: removed_at})) == "removed"


def test_a_removal_after_the_invitation_and_before_the_acceptance_is_seen_at_the_confirmation_in_either_order() -> None:
    """Invite at T, removal at T+5, acceptance at T+10 (the review of #926): the removal outdates the
    invitation and the acceptance both, whichever of them reached the host first."""
    inv = _inv()
    pending = pinning.acceptance(_acceptance(inv), inv, _host())  # the acceptance came first
    gone = _host(removed={ANN: NOW + 5}, now=NOW + 100)
    assert _rule(pinning.confirm, pending, gone) == "removed"
    assert pending.invited == NOW and pending.signed == NOW + 10


def test_an_acceptance_of_an_invitation_that_was_never_checked_is_refused() -> None:
    """acceptance() checks the invitation itself: a forged invitation gives no pending pin."""
    host = _host(_pin(OWNER, OWN, owner=True), _pin(BOB, BOB_PC))
    obj = _invitation(signer=BOB, signer_key=BOB_PC.cred)
    forged = _signed(obj, BOB_PC)  # a pinned person who is not the owner
    assert _rule(pinning.acceptance, _acceptance(forged), forged, host) == "signer"
    wrong_key = _wrap(_invitation(), assertion=BOB_PC.assertion(signedobj.canonical(_invitation())))
    assert _rule(pinning.acceptance, _acceptance(wrong_key), wrong_key, host) == "signature"


def test_an_invitation_after_a_removal_is_a_new_start() -> None:
    inv = _inv(iat=NOW + 100, exp=NOW + 100 + 3600)
    assert pinning.invitation(inv, _host(removed={ANN: NOW + 50})) is inv


def test_the_owners_yes_pins_the_person_with_the_grant_the_owner_signed() -> None:
    inv = _inv()
    host = _host(now=NOW + 100)
    pending = pinning.acceptance(_acceptance(inv), inv, host)
    st = pinning.confirm(pending, host)
    pin = next(p for p in st.pins if p.anchor == ANN)
    assert not pin.owner and pin.classes == ("approach", "effect") and pin.agents == ("agent-a",)
    assert pin.confirmed == NOW + 100 and pin.invitation == inv.digest and pin.until == NOW + 30 * DAY
    assert pin.keys[0]["cred"] == ANN_PC.cred


def test_a_confirmation_late_in_the_grace_week_still_works_and_after_it_does_not() -> None:
    inv = _inv()
    pending = pinning.acceptance(_acceptance(inv), inv, _host())
    assert pinning.confirm(pending, _host(now=pending.expires)).pins
    assert _rule(pinning.confirm, pending, _host(now=pending.expires + 1)) == "expired"


@pytest.mark.parametrize("why, host_kw, rule", [
    ("the inviting key is no longer pinned", {"owner_keys": ()}, "inviter"),
    ("a removal of the person since", {"removed": {ANN: NOW + 60}}, "removed"),
])
def test_the_confirmation_checks_again(why: str, host_kw: dict[str, Any], rule: str) -> None:
    inv = _inv()
    pending = pinning.acceptance(_acceptance(inv), inv, _host())
    owner = _pin(OWNER, OWN, owner=True)
    if "owner_keys" in host_kw:
        owner = replace(owner, keys=(dict(Dev.make("replacement").key),))
    host = _host(owner, now=NOW + 100, removed=host_kw.get("removed"))
    assert _rule(pinning.confirm, pending, host) == rule, why


def test_a_person_pinned_meanwhile_or_a_credential_taken_meanwhile_is_refused_at_the_confirmation() -> None:
    inv = _inv()
    pending = pinning.acceptance(_acceptance(inv), inv, _host())
    assert _rule(pinning.confirm, pending, _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PHONE))) == "pinned"
    assert _rule(pinning.confirm, pending, _host(_pin(OWNER, OWN, owner=True), _pin(BOB, ANN_PC))) == "credential"


def test_a_pin_never_outlives_90_days_from_its_confirmation() -> None:
    inv = _inv(until=NOW + 89 * DAY)
    pending = pinning.acceptance(_acceptance(inv), inv, _host())
    st = pinning.confirm(pending, _host(now=NOW + 10 * DAY))
    assert next(p for p in st.pins if p.anchor == ANN).until == NOW + 89 * DAY  # within 90 days of the yes
    late = replace(pending, until=NOW + 200 * DAY)
    assert next(p for p in pinning.confirm(late, _host(now=NOW + 10 * DAY)).pins
                if p.anchor == ANN).until == NOW + 100 * DAY


# --- point 5: another device, a lost key -----------------------------------------------------

def _two_hosts() -> pinning.Host:
    return _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC))


def _key_added(new: Dev = ANN_PHONE, signer: Dev = ANN_PC, **kw: Any) -> pinning.Checked:
    obj = {"v": 1, "kind": "key-added", "signer": ANN, "signer_key": signer.cred, "key": new.key, **_times(life=3600)} | kw
    raw = signedobj.canonical(obj)
    return _wrap(obj, assertion=signer.assertion(raw), new_key_assertion=new.assertion(raw))


def test_another_device_is_pending_until_the_owner_confirms_it() -> None:
    host = _two_hosts()
    pending = pinning.key_added(_key_added(), host)
    assert pending.person == ANN and pending.key["cred"] == ANN_PHONE.cred and pending.invitation == ""
    assert [k["cred"] for k in next(p for p in host.state.pins if p.anchor == ANN).keys] == [ANN_PC.cred]  # not pinned yet
    st = pinning.confirm_key(pending, replace(host, now=NOW + 200))
    pin = next(p for p in st.pins if p.anchor == ANN)
    assert [k["cred"] for k in pin.keys] == [ANN_PC.cred, ANN_PHONE.cred] and pin.confirmed == NOW - DAY  # a new key does not renew the pin's 90 days


def test_a_new_key_needs_its_own_signature_and_one_not_pinned_elsewhere() -> None:
    host = _two_hosts()
    obj = {"v": 1, "kind": "key-added", "signer": ANN, "signer_key": ANN_PC.cred, "key": ANN_PHONE.key, **_times()}
    raw = signedobj.canonical(obj)
    no_proof = _wrap(obj, assertion=ANN_PC.assertion(raw), new_key_assertion=BOB_PC.assertion(raw))
    assert _rule(pinning.key_added, no_proof, host) == "signature"
    assert _rule(pinning.key_added, _key_added(), _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC), _pin(BOB, ANN_PHONE))) \
        == "credential"
    assert _rule(pinning.key_added, _key_added(signer=BOB_PC), host) == "signer-key"


def test_a_ninth_key_is_refused() -> None:
    many = tuple(Dev.make(f"d{i}") for i in range(7))
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, keys=many))  # eight keys
    assert _rule(pinning.key_added, _key_added(), host) == "keys"


def test_a_key_added_by_someone_not_pinned_or_after_a_removal_is_refused() -> None:
    assert _rule(pinning.key_added, _key_added(), _host()) == "signer"
    assert _rule(pinning.key_added, _key_added(), replace(_two_hosts(), state=_state(
        _pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC), removed={ANN: NOW}))) == "removed"


def test_a_pending_key_is_refused_when_the_person_was_removed_meanwhile() -> None:
    host = _two_hosts()
    pending = pinning.key_added(_key_added(), host)
    gone = _host(_pin(OWNER, OWN, owner=True), now=NOW + 100)
    assert _rule(pinning.confirm_key, pending, gone) == "signer"


def test_another_key_removes_a_lost_one_at_once_and_never_itself() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, keys=(ANN_PHONE,)))

    def removal(target: Dev, signer: Dev) -> pinning.Checked:
        return _signed({"v": 1, "kind": "key-removed", "signer": ANN, "signer_key": signer.cred,
                        "target": target.cred, **_times()}, signer)
    st = pinning.key_removed(removal(ANN_PC, ANN_PHONE), host)
    assert [k["cred"] for k in next(p for p in st.pins if p.anchor == ANN).keys] == [ANN_PHONE.cred]
    assert _rule(pinning.key_removed, removal(ANN_PC, ANN_PC), host) == "target"
    assert _rule(pinning.key_removed, removal(BOB_PC, ANN_PHONE), host) == "target"


def test_the_key_removal_the_consoles_page_builds_passes_the_hosts_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.52 step 10c: bytes the page's builder made (`console/web`'s `keyRemovedEnvelope`, compared with this
    file by `build.test.ts`) go through the host's parse, its times and its rule. The browser's assertion is
    its own, so the signature check is left out here; `test_another_key_removes_a_lost_one_at_once` covers it."""
    raw = (Path(__file__).parent / "testdata" / "console_key_removed.json").read_bytes()
    checked = pinning.parse_envelope(raw)
    assert checked.kind == "key-removed" and checked.obj["signer"] == "ann"
    monkeypatch.setattr(pinning, "_check_assertion", lambda *a, **k: None)
    phone, laptop = ({**d.key, "cred": c} for d, c in ((ANN_PHONE, checked.obj["signer_key"]), (ANN_PC, checked.obj["target"])))
    pin = trust.Pin("ann", "ann", False, (laptop, phone), ("approach",), ("agent-a",), ("home-x",), NOW + 60 * DAY, NOW - DAY, "")
    st = pinning.key_removed(checked, _host(_pin(OWNER, OWN, owner=True), pin, now=checked.obj["iat"] + 60))
    assert [k["cred"] for k in next(p for p in st.pins if p.anchor == "ann").keys] == [checked.obj["signer_key"]]


# --- point 6: a term, renewing it ------------------------------------------------------------

def _renewal(persons: list[str], until: int, **kw: Any) -> pinning.Checked:
    return _signed({"v": 1, "kind": "renewal", "signer": OWNER, "signer_key": OWN.cred, "persons": persons,
                    "until": until, "class": "host", "action": "trust", **_times()} | kw, OWN)


def test_a_renewal_extends_live_pins_within_90_days_of_their_confirmation() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, until=NOW + 10 * DAY, confirmed=NOW - 20 * DAY),
                 _pin(BOB, BOB_PC, until=NOW + 5 * DAY, confirmed=NOW - 5 * DAY))
    st = pinning.renewal(_renewal([ANN, BOB], NOW + 60 * DAY), host)
    assert {p.anchor: p.until for p in st.pins if not p.owner} == {ANN: NOW + 60 * DAY, BOB: NOW + 60 * DAY}
    assert _rule(pinning.renewal, _renewal([ANN], NOW + 70 * DAY + 1), host) == "term"  # 90 d after NOW - 20 d
    assert _rule(pinning.renewal, _renewal([ANN], NOW + 10 * DAY), host) == "term"  # not an extension


def test_a_renewal_held_back_for_more_than_a_week_past_its_exp_is_refused() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, until=NOW + 10 * DAY, confirmed=NOW - 20 * DAY))
    ren = _renewal([ANN], NOW + 60 * DAY)  # exp = NOW + 1 h
    assert pinning.renewal(ren, replace(host, now=NOW + 3600 + 7 * DAY)).pins
    assert _rule(pinning.renewal, ren, replace(host, now=NOW + 3600 + 7 * DAY + 1)) == "expired"


def test_a_renewal_never_renews_the_owner_or_an_ended_pin_or_a_removed_person() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, until=NOW - 1))
    assert _rule(pinning.renewal, _renewal([OWNER], NOW + 30 * DAY), host) == "person"
    assert _rule(pinning.renewal, _renewal([ANN], NOW + 30 * DAY), host) == "person"
    live = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, until=NOW + DAY), removed={ANN: NOW})
    assert _rule(pinning.renewal, _renewal([ANN], NOW + 30 * DAY), live) == "removed"


def test_a_renewal_signed_by_a_person_who_is_not_the_owner_is_refused() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC))
    forged = _signed({"v": 1, "kind": "renewal", "signer": ANN, "signer_key": ANN_PC.cred, "persons": [ANN],
                      "until": NOW + 40 * DAY, "class": "host", "action": "trust", **_times()}, ANN_PC)
    assert _rule(pinning.renewal, forged, host) == "signer"


# --- point 7: removal acts at once -----------------------------------------------------------

def _removal(person: str = ANN, target: str = "", iat: int = NOW) -> pinning.Checked:
    return _signed({"v": 1, "kind": "removal", "signer": OWNER, "signer_key": OWN.cred, "person": person,
                    "target": target, "class": "host", "action": "trust", **_times(iat)}, OWN)


def test_a_removal_drops_the_person_and_notes_its_iat() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC))
    st = pinning.removal(_removal(), host)
    assert [p.anchor for p in st.pins] == [OWNER] and st.removed == {ANN: NOW}


def test_a_removal_of_one_key_keeps_the_person_and_notes_the_iat_and_the_last_key_drops_them() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC, keys=(ANN_PHONE,)))
    st = pinning.removal(_removal(target=ANN_PHONE.cred), host)
    assert [k["cred"] for k in next(p for p in st.pins if p.anchor == ANN).keys] == [ANN_PC.cred]
    assert st.removed == {ANN: NOW}
    st2 = pinning.removal(_removal(target=ANN_PC.cred, iat=NOW + 1), replace(host, state=st))
    assert [p.anchor for p in st2.pins] == [OWNER] and st2.removed == {ANN: NOW + 1}
    assert _rule(pinning.removal, _removal(target=BOB_PC.cred), host) == "target"


def test_a_removal_of_a_person_not_pinned_still_refuses_their_older_grants() -> None:
    host = _host()
    st = pinning.removal(_removal(person=BOB), host)
    assert st.removed == {BOB: NOW} and [p.anchor for p in st.pins] == [OWNER]
    inv = _inv(person=BOB, iat=NOW - 5, exp=NOW - 5 + 3600)
    assert _rule(pinning.invitation, inv, replace(host, state=st)) == "removed"


def test_a_removal_never_lowers_a_noted_iat_and_one_equal_to_it_counts_as_older() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), removed={ANN: NOW + 100})
    assert pinning.removal(_removal(iat=NOW + 10), host).removed == {ANN: NOW + 100}
    assert _rule(pinning.invitation, _inv(iat=NOW + 100, exp=NOW + 100 + 3600), replace(host, now=NOW + 200)) == "removed"


def test_the_removal_notes_stay_within_what_the_file_holds() -> None:
    notes: Any = {f"hu:p{i}": NOW - 40 * DAY + i for i in range(trust.MAX_REMOVED)}  # all older than a month
    out = pinning.noted(notes, "hu:new", NOW, NOW + 1)
    assert len(out) <= trust.MAX_REMOVED and out["hu:new"] == NOW  # old notes go first; the removal acts
    recent: Any = {f"hu:p{i}": NOW - DAY + i for i in range(trust.MAX_REMOVED)}  # none older than a month
    out = pinning.noted(recent, "hu:new", NOW, NOW + 1)
    assert len(out) == trust.MAX_REMOVED and out["hu:new"] == NOW and "hu:p0" not in out  # the oldest goes
    again = pinning.noted(out, "hu:new", NOW - 5, NOW + 1)
    assert again["hu:new"] == NOW  # a removal never lowers a noted time


def test_the_owners_own_pin_is_never_removed_by_an_object() -> None:
    assert _rule(pinning.removal, _removal(person=OWNER), _host()) == "person"


def test_a_removal_signed_by_anyone_but_the_owner_is_refused() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC), _pin(BOB, BOB_PC))
    forged = _signed({"v": 1, "kind": "removal", "signer": ANN, "signer_key": ANN_PC.cred, "person": BOB,
                      "target": "", "class": "host", "action": "trust", **_times()}, ANN_PC)
    assert _rule(pinning.removal, forged, host) == "signer"


def test_a_removal_that_reached_a_host_offline_for_a_month_still_applies() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC), now=NOW + 30 * DAY)
    st = pinning.removal(_removal(), host)
    assert [p.anchor for p in st.pins] == [OWNER]  # the removal's exp is long past: it applies (point 8)


def test_a_withdrawal_drops_the_person_and_not_the_owner() -> None:
    host = _host(_pin(OWNER, OWN, owner=True), _pin(ANN, ANN_PC))
    obj = {"v": 1, "kind": "withdrawal", "signer": ANN, "signer_key": ANN_PC.cred, **_times()}
    st = pinning.withdrawal(_signed(obj, ANN_PC), host)
    assert [p.anchor for p in st.pins] == [OWNER] and st.removed == {ANN: NOW}
    own = {"v": 1, "kind": "withdrawal", "signer": OWNER, "signer_key": OWN.cred, **_times()}
    assert _rule(pinning.withdrawal, _signed(own, OWN), host) == "person"


def test_pending_pins_of_a_removed_person_are_dropped() -> None:
    inv = _inv()
    pend = pinning.acceptance(_acceptance(inv), inv, _host())
    other = replace(pend, person=BOB)
    assert pinning.drop_pending((pend, other), ANN) == (other,)


def test_a_removal_between_the_prompt_and_the_write_is_seen_by_the_confirmation() -> None:
    inv = _inv()
    host = _host(now=NOW + 100)
    pending = pinning.acceptance(_acceptance(inv), inv, host)
    after = pinning.removal(_removal(person=ANN, iat=NOW + 50), host)  # arrives while the owner reads the prompt
    assert _rule(pinning.confirm, pending, replace(host, state=after)) == "removed"


def test_an_object_of_the_wrong_kind_is_refused_by_each_check() -> None:
    inv = _inv()
    assert _rule(pinning.removal, inv, _host()) == "kind"
    assert _rule(pinning.invitation, _removal(), _host()) == "kind"
    assert _rule(pinning.withdrawal, _removal(), _host()) == "kind"


def test_a_host_whose_pin_file_is_unreadable_takes_no_object() -> None:
    broken = pinning.Host(trust.State(True, (), problem="trust.json: broken"), frozenset({"agent-a"}),
                          frozenset({"home-x"}), NOW)
    assert _rule(pinning.invitation, _inv(), broken) == "not-pinned"


def test_the_module_reads_no_clock_file_or_network() -> None:
    from pathlib import Path
    src = Path(pinning.__file__).read_text()
    for word in ("import time", "datetime", "open(", "os.environ", "socket", "httpx", "Path(", "os.replace"):
        assert word not in src, word
