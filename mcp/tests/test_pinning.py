"""What a host checks of its owner's signed objects (RT-6.52, RT-6.55, ADR-024 points 3, 5 and 7),
with a software passkey that signs as a browser's would: the envelope, a `key-added` of the key
list record, forged objects, a key of a stranger, a removal racing a new key, and the kinds that
left with 0.123.0. From 0.130.0 (ADR-038) no `owner-key` or `key-removed` is acted on: they still
parse (the carrier drops them, test_follow.py)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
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
OWNER = "hu.owner"  # in the form a carrier's subject can name (natsbus.owner_token)
ANN, BOB = "hu:ann", "hu:bob"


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


def _chat_approvals_obj(by: Dev = OWN, **kw: Any) -> dict[str, Any]:
    """A `chat-approvals` (#1379) that would loosen everything: no approval needs a signature."""
    return {"v": 1, "kind": "chat-approvals", "signer": OWNER, "signer_key": by.cred, "default": "none",
            "homes": [{"home": "projekt-x", "level": "none"}], "until": NOW + 30 * DAY, **_times()} | kw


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
                              "key-removed": {"assertion"}, "follow": {"assertion"},
                              "chat-approvals": {"assertion"}, "foreign-requests": {"assertion"},
                              "pattern": {"assertion"}, "mandate": {"assertion"}}
    assert set(pinning.PROOFS) == set(signedobj.KINDS)  # a kind without its proofs would be a KeyError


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


# --- point 3: the owner's first key, still parseable (an older console's) ------------------

def _owner_key(dev: Dev = OWN, **kw: Any) -> pinning.Checked:
    obj = {"v": 1, "kind": "owner-key", "anchor": OWNER, "host": "host-1", "key": dev.key, "rp": RP,
           "origin": ORIGIN, **_times(life=600)} | kw
    raw = signedobj.canonical(obj)
    return _wrap(obj, assertion=dev.assertion(raw), mac=b64u(signedobj.owner_key_mac(CODE, raw)))


def test_the_host_without_pins_takes_no_object() -> None:
    assert _rule(pinning.key_added, _key_added(), pinning.Host(trust.State(), NOW)) == "not-pinned"


# --- point 5: another device ------------------------------------------------------------------

def _key_added(new: Dev = OWN_PHONE, signer: Dev = OWN, **kw: Any) -> pinning.Checked:
    obj = {"v": 1, "kind": "key-added", "signer": OWNER, "signer_key": signer.cred, "key": new.key,
           **_times(life=3600)} | kw
    raw = signedobj.canonical(obj)
    return _wrap(obj, assertion=signer.assertion(raw), new_key_assertion=new.assertion(raw))


def test_another_device_is_pending_and_pins_nothing_itself() -> None:
    host = _host()
    pending = pinning.key_added(_key_added(), host)
    assert pending.person == OWNER and pending.key["cred"] == OWN_PHONE.cred and pending.signed == NOW
    assert pending.expires == NOW + 3600 + pinning.PENDING_GRACE
    assert [k["cred"] for k in host.state.pins[0].keys] == [OWN.cred]  # not pinned by the check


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


def test_a_key_added_without_a_live_pin_or_after_a_removal_is_refused() -> None:
    assert _rule(pinning.key_added, _key_added(), _host(_pin(OWNER, OWN, until=NOW))) == "signer"
    assert _rule(pinning.key_added, _key_added(), _host(removed={OWNER: NOW})) == "removed"
    assert pinning.key_added(_key_added(), _host(removed={OWNER: NOW - 1})).person == OWNER


def test_an_object_of_the_wrong_kind_is_refused_by_each_check() -> None:
    removal = _signed(_removed_obj(OWN_PHONE, OWN), OWN)
    assert _rule(pinning.key_added, removal, _host()) == "kind"
    assert _rule(pinning.follow, _key_added(), _host()) == "kind"
    assert _rule(pinning.follow, _owner_key(), _host()) == "kind"
    chat = _signed(_chat_approvals_obj(), OWN)  # well signed by the pinned owner, and still nobody's (#1379)
    assert _rule(pinning.key_added, chat, _host()) == "kind"
    assert _rule(pinning.follow, chat, _host()) == "kind"


def test_the_checks_that_pinned_at_the_terminal_are_gone() -> None:
    """ADR-038 points 3 and 4: no command at the host, so nothing here pins a key or takes one away."""
    for gone in ("owner_key", "confirm_key", "key_removed", "noted"):
        assert not hasattr(pinning, gone), gone


def test_a_host_whose_pin_file_is_unreadable_takes_no_object() -> None:
    broken = pinning.Host(trust.State(True, (), problem="the key list is not read yet"), NOW)
    assert _rule(pinning.key_added, _key_added(), broken) == "not-pinned"


def test_the_module_reads_no_clock_file_or_network() -> None:
    src = Path(pinning.__file__).read_text()
    for word in ("import time", "datetime", "open(", "os.environ", "socket", "httpx", "Path(", "os.replace"):
        assert word not in src, word
