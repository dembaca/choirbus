"""What a host checks of its owner's signed objects and what each does to its pin (RT-6.52, ADR-024
points 3, 5 and 7), with a software passkey that signs as a browser's would. Forged objects, a key
of a stranger, a removal at the terminal racing a new key, and the kinds that left with 0.123.0."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from choirbus import pinning, signedobj, trust
from choirbus.signedobj import SignedObjectError as Refused
from choirbus.signedobj import b64u

RP, ORIGIN = "console.example.org", "https://console.example.org"
NOW = 1_800_000_000
DAY = 86400
CODE = "ABCDEFGHIJKLMNOP"  # the owner-key's code, 16 characters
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



OWN, OWN_PHONE, ANN_PC, BOB_PC = (Dev.make(n) for n in ("owner-yubikey", "owner-phone", "ann-laptop", "bob-laptop"))
VECTORS = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "signed-approval.json").read_text())


def _times(iat: int = NOW, life: int = 3600) -> dict[str, Any]:
    return {"iat": iat, "exp": iat + life, "nonce": b64u(bytes(16))}


def _wrap(obj: dict[str, Any], **proofs: Any) -> pinning.Checked:
    return pinning.parse_envelope(pinning.make_envelope(obj, proofs))


def _signed(obj: dict[str, Any], dev: Dev, **more: Any) -> pinning.Checked:
    return _wrap(obj, assertion=dev.assertion(signedobj.canonical(obj)), **more)


def _pin(anchor: str, dev: Dev, *, until: int = NOW + 60 * DAY, confirmed: int = NOW - DAY,
         keys: tuple[Dev, ...] = ()) -> trust.Pin:
    return trust.Pin(anchor, anchor, tuple(d.key for d in (dev, *keys)), until, confirmed)


def _state(*pins: trust.Pin, removed: dict[str, int] | None = None) -> trust.State:
    return trust.State(True, pins, RP, ORIGIN, MappingProxyType(removed or {}))


def _host(*pins: trust.Pin, now: int = NOW + 60, removed: dict[str, int] | None = None) -> pinning.Host:
    return pinning.Host(_state(*(pins or (_pin(OWNER, OWN),)), removed=removed), now)


def _rule(fn: Any, *args: Any, **kw: Any) -> str:
    with pytest.raises(Refused) as e:
        fn(*args, **kw)
    return e.value.rule


def _removed_obj(target: Dev, signer: Dev, **kw: Any) -> dict[str, Any]:
    return {"v": 1, "kind": "key-removed", "signer": OWNER, "signer_key": signer.cred, "target": target.cred,
            **_times()} | kw


# --- the envelope ----------------------------------------------------------------------------

def test_an_envelope_carries_exactly_the_proofs_of_its_kind() -> None:
    obj = _removed_obj(OWN_PHONE, OWN)
    assert _rule(pinning.parse_envelope, pinning.make_envelope(obj, {})) == "proof"
    assert _rule(pinning.parse_envelope, pinning.make_envelope(
        obj, {"assertion": OWN.assertion(b""), "mac": "AA"})) == "proof"
    bad = OWN.assertion(b"")
    del bad["signature"]
    assert _rule(pinning.parse_envelope, pinning.make_envelope(obj, {"assertion": bad})) == "proof"
    env = json.loads(pinning.make_envelope(obj, {"assertion": OWN.assertion(b"")}))
    env["kind"] = "approval"
    assert _rule(pinning.parse_envelope, json.dumps(env, sort_keys=True, separators=(",", ":")).encode()) == "envelope"


def test_the_proofs_are_those_of_the_own_keys_kinds_and_the_follow_record_and_no_more() -> None:
    assert pinning.PROOFS == {"owner-key": {"assertion", "mac"}, "key-added": {"assertion", "new_key_assertion"},
                              "key-removed": {"assertion"}, "follow": {"assertion"}}


def test_an_envelope_of_a_kind_that_left_with_0_123_0_is_refused_as_unknown() -> None:
    old = [c for c in VECTORS["bad_objects"] if c["why"].endswith("no kind since 0.123.0")]
    assert len(old) == 5
    for c in old:
        env = signedobj.canonical({"v": 1, "kind": "envelope", "object": b64u(c["raw"].encode()),
                                   "proofs": {"assertion": OWN.assertion(c["raw"].encode())}})
        assert _rule(pinning.parse_envelope, env) == "kind", c["why"]


def test_an_object_whose_bytes_are_not_canonical_is_no_object() -> None:
    spaced = json.dumps(_removed_obj(OWN_PHONE, OWN), sort_keys=True).encode()  # with spaces: another spelling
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
    assert pin.anchor == OWNER and pin.name == "dembaca"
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


def test_a_second_owner_key_needs_a_reset_first() -> None:
    first = _first(_owner_key())
    assert _rule(_first, _owner_key(OWN), state=first) == "owner-pinned"
    assert _rule(_first, _owner_key(Dev.make("other")), state=first) == "owner-pinned"
    assert _rule(_first, _owner_key(), state=_state(_pin(OWNER, ANN_PC))) == "owner-pinned"


def test_an_owner_key_the_assertion_of_which_lacks_user_verification_is_refused() -> None:
    obj = {"v": 1, "kind": "owner-key", "anchor": OWNER, "host": "host-1", "key": OWN.key, "rp": RP,
           "origin": ORIGIN, **_times(life=600)}
    raw = signedobj.canonical(obj)
    weak = _wrap(obj, assertion=OWN.assertion(raw, flags=0x01), mac=b64u(signedobj.owner_key_mac(CODE, raw)))
    assert _rule(_first, weak) == "user-verification"


def test_the_host_without_pins_takes_no_object() -> None:
    assert _rule(pinning.key_added, _key_added(), pinning.Host(trust.State(), NOW)) == "not-pinned"


# --- point 5: another device, a lost key -----------------------------------------------------

def _key_added(new: Dev = OWN_PHONE, signer: Dev = OWN, **kw: Any) -> pinning.Checked:
    obj = {"v": 1, "kind": "key-added", "signer": OWNER, "signer_key": signer.cred, "key": new.key,
           **_times(life=3600)} | kw
    raw = signedobj.canonical(obj)
    return _wrap(obj, assertion=signer.assertion(raw), new_key_assertion=new.assertion(raw))


def test_another_device_is_pending_until_the_owner_confirms_it() -> None:
    host = _host()
    pending = pinning.key_added(_key_added(), host)
    assert pending.person == OWNER and pending.key["cred"] == OWN_PHONE.cred and pending.signed == NOW
    assert [k["cred"] for k in host.state.pins[0].keys] == [OWN.cred]  # not pinned yet
    st = pinning.confirm_key(pending, replace(host, now=NOW + 200))
    (pin,) = st.pins
    assert [k["cred"] for k in pin.keys] == [OWN.cred, OWN_PHONE.cred] and pin.confirmed == NOW - DAY  # a new key does not renew the pin's 90 days


def test_a_new_key_needs_its_own_signature_and_one_not_pinned_elsewhere() -> None:
    host = _host()
    obj = {"v": 1, "kind": "key-added", "signer": OWNER, "signer_key": OWN.cred, "key": OWN_PHONE.key, **_times()}
    raw = signedobj.canonical(obj)
    no_proof = _wrap(obj, assertion=OWN.assertion(raw), new_key_assertion=BOB_PC.assertion(raw))
    assert _rule(pinning.key_added, no_proof, host) == "signature"
    assert _rule(pinning.key_added, _key_added(), _host(_pin(OWNER, OWN, keys=(OWN_PHONE,)))) == "credential"
    assert _rule(pinning.key_added, _key_added(signer=BOB_PC), host) == "signer-key"


def test_a_key_added_signed_by_a_key_that_is_not_the_owners_pinned_key_is_refused() -> None:
    host = _host()
    stranger = {"v": 1, "kind": "key-added", "signer": ANN, "signer_key": ANN_PC.cred, "key": OWN_PHONE.key, **_times()}
    raw = signedobj.canonical(stranger)
    foreign = _wrap(stranger, assertion=ANN_PC.assertion(raw), new_key_assertion=OWN_PHONE.assertion(raw))
    assert _rule(pinning.key_added, foreign, host) == "signer"
    # the owner's name with a device the host never pinned: the credential is not pinned for the owner
    assert _rule(pinning.key_added, _key_added(signer=ANN_PC), host) == "signer-key"
    # the owner's credential named but another device's assertion over the bytes
    obj = {"v": 1, "kind": "key-added", "signer": OWNER, "signer_key": OWN.cred, "key": OWN_PHONE.key, **_times()}
    raw = signedobj.canonical(obj)
    forged = _wrap(obj, assertion=ANN_PC.assertion(raw), new_key_assertion=OWN_PHONE.assertion(raw))
    assert _rule(pinning.key_added, forged, host) == "signature"


def test_a_ninth_key_is_refused() -> None:
    many = tuple(Dev.make(f"d{i}") for i in range(7))
    host = _host(_pin(OWNER, OWN, keys=many))  # eight keys
    assert _rule(pinning.key_added, _key_added(), host) == "keys"


def test_a_key_added_without_a_live_pin_or_after_a_removal_at_the_terminal_is_refused() -> None:
    assert _rule(pinning.key_added, _key_added(), _host(_pin(OWNER, OWN, until=NOW))) == "signer"
    assert _rule(pinning.key_added, _key_added(), _host(removed={OWNER: NOW})) == "removed"
    assert pinning.key_added(_key_added(), _host(removed={OWNER: NOW - 1})).person == OWNER


def test_a_pending_key_is_refused_when_the_pin_ended_or_a_removal_came_meanwhile() -> None:
    host = _host()
    pending = pinning.key_added(_key_added(), host)
    assert _rule(pinning.confirm_key, pending, _host(_pin(OWNER, OWN, until=NOW + 50), now=NOW + 100)) == "signer"
    assert _rule(pinning.confirm_key, pending, _host(removed={OWNER: NOW + 5}, now=NOW + 100)) == "removed"
    assert _rule(pinning.confirm_key, pending, _host(now=pending.expires + 1)) == "expired"
    assert pinning.confirm_key(pending, _host(now=pending.expires)).pins


def test_the_confirmation_checks_the_credential_and_the_room_again() -> None:
    pending = pinning.key_added(_key_added(), _host())
    assert _rule(pinning.confirm_key, pending, _host(_pin(OWNER, OWN, keys=(OWN_PHONE,)), now=NOW + 100)) == "credential"
    many = tuple(Dev.make(f"d{i}") for i in range(7))
    assert _rule(pinning.confirm_key, pending, _host(_pin(OWNER, OWN, keys=many), now=NOW + 100)) == "keys"


def test_another_key_removes_a_lost_one_at_once_and_never_itself() -> None:
    host = _host(_pin(OWNER, OWN, keys=(OWN_PHONE,)))

    def removal(target: Dev, signer: Dev) -> pinning.Checked:
        return _signed(_removed_obj(target, signer), signer)
    st = pinning.key_removed(removal(OWN, OWN_PHONE), host)
    assert [k["cred"] for k in st.pins[0].keys] == [OWN_PHONE.cred]
    assert _rule(pinning.key_removed, removal(OWN, OWN), host) == "target"
    assert _rule(pinning.key_removed, removal(BOB_PC, OWN_PHONE), host) == "target"


def test_a_key_removed_signed_by_a_stranger_is_refused() -> None:
    host = _host(_pin(OWNER, OWN, keys=(OWN_PHONE,)))
    assert _rule(pinning.key_removed, _signed(_removed_obj(OWN, ANN_PC) | {"signer": ANN}, ANN_PC), host) == "signer"
    assert _rule(pinning.key_removed, _signed(_removed_obj(OWN, ANN_PC), ANN_PC), host) == "signer-key"


def test_a_key_removed_that_reached_a_host_offline_for_a_month_still_applies() -> None:
    host = _host(_pin(OWNER, OWN, keys=(OWN_PHONE,)), now=NOW + 30 * DAY)
    st = pinning.key_removed(_signed(_removed_obj(OWN, OWN_PHONE), OWN_PHONE), host)
    assert [k["cred"] for k in st.pins[0].keys] == [OWN_PHONE.cred]  # the exp is long past: it applies (point 8)


def test_the_key_removal_the_consoles_page_builds_passes_the_hosts_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.52 step 10c: bytes the page's builder made (`console/web`'s `keyRemovedEnvelope`, compared with this
    file by `build.test.ts`) go through the host's parse, its times and its rule. The browser's assertion is
    its own, so the signature check is left out here; `test_another_key_removes_a_lost_one_at_once` covers it."""
    raw = (Path(__file__).parent / "testdata" / "console_key_removed.json").read_bytes()
    checked = pinning.parse_envelope(raw)
    assert checked.kind == "key-removed" and checked.obj["signer"] == "ann"
    monkeypatch.setattr(pinning, "_check_assertion", lambda *a, **k: None)
    phone, laptop = ({**d.key, "cred": c} for d, c in ((OWN_PHONE, checked.obj["signer_key"]), (OWN, checked.obj["target"])))
    pin = trust.Pin("ann", "ann", (laptop, phone), NOW + 60 * DAY, NOW - DAY)
    st = pinning.key_removed(checked, _host(pin, now=checked.obj["iat"] + 60))
    assert [k["cred"] for k in st.pins[0].keys] == [checked.obj["signer_key"]]


# --- point 7: the removal at the terminal, noted ----------------------------------------------

def test_the_removal_notes_stay_within_what_the_file_holds() -> None:
    notes: Any = {f"hu:p{i}": NOW - 40 * DAY + i for i in range(trust.MAX_REMOVED)}  # all older than a month
    out = pinning.noted(notes, "hu:new", NOW, NOW + 1)
    assert len(out) <= trust.MAX_REMOVED and out["hu:new"] == NOW  # old notes go first; the removal acts
    recent: Any = {f"hu:p{i}": NOW - DAY + i for i in range(trust.MAX_REMOVED)}  # none older than a month
    out = pinning.noted(recent, "hu:new", NOW, NOW + 1)
    assert len(out) == trust.MAX_REMOVED and out["hu:new"] == NOW and "hu:p0" not in out  # the oldest goes
    again = pinning.noted(out, "hu:new", NOW - 5, NOW + 1)
    assert again["hu:new"] == NOW  # a removal never lowers a noted time


def test_an_object_of_the_wrong_kind_is_refused_by_each_check() -> None:
    removal = _signed(_removed_obj(OWN_PHONE, OWN), OWN)
    assert _rule(pinning.key_added, removal, _host()) == "kind"
    assert _rule(pinning.key_removed, _key_added(), _host()) == "kind"
    assert _rule(_first, removal) == "kind"


def test_a_host_whose_pin_file_is_unreadable_takes_no_object() -> None:
    broken = pinning.Host(trust.State(True, (), problem="trust.json: broken"), NOW)
    assert _rule(pinning.key_added, _key_added(), broken) == "not-pinned"


def test_the_module_reads_no_clock_file_or_network() -> None:
    src = Path(pinning.__file__).read_text()
    for word in ("import time", "datetime", "open(", "os.environ", "socket", "httpx", "Path(", "os.replace"):
        assert word not in src, word
