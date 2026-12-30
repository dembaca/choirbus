"""The signed ask-mode record (RT-6.25 step 8, ADR-005 phase 2) as `attest.verify_mode`
reads it: the record and its interop vector. Since #1867 (0.134.0) this host reads no ask
mode: the record is checked here for the hosts before it, which still read it with the same
reader (test_bridge_records_older_hosts.py), and its signing helpers serve the other
record tests."""

import base64
import hashlib
import json
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from choirbus import attest

from fakes import WORK

HUMAN = "h" * 26   # a trusted human, dembaca

# The interop vector shared with the registrar (its Go test checks the same
# prefix): a public test seed, no credential.
SEED = bytes(range(32))
VECTOR_HEADER = b'{"alg":"EdDSA","typ":"mm-agent-mode+jwt","kid":"Vkdap1RjR0wChd9d"}'
VECTOR_PAYLOAD = (b'{"channel_id":"c0000000000000000000000000","mode":"coordinator",'
                  b'"set_by":"alice","set_by_id":"u0000000000000000000000000",'
                  b'"set_at_ms":1699999000000,"iat":1700000000,"exp":1700003600}')
VECTOR_SHA256 = "8663e8575e142e7c"
VCHANNEL = "c0000000000000000000000000"




def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _key(seed: bytes = SEED) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(seed)


def _x(k: Ed25519PrivateKey) -> str:
    return _b64(k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def _sign(header: bytes, payload: bytes, k: Ed25519PrivateKey | None = None) -> str:
    signing = f"{_b64(header)}.{_b64(payload)}"
    return f"{signing}.{_b64((k or _key()).sign(signing.encode()))}"


def record(mode="coordinator", *, set_at=1_000, by=HUMAN, name="dembaca", channel=WORK,
           typ=attest.MODE_TYP, iat=None, **over) -> str:
    """A record as the registrar signs it, fresh (iat now, exp an hour later)."""
    iat = int(time.time()) if iat is None else iat
    claims = {"channel_id": channel, "mode": mode, "set_by": name, "set_by_id": by,
              "set_at_ms": set_at, "iat": iat, "exp": iat + 3600} | over
    header = {"alg": "EdDSA", "typ": typ, "kid": "Vkdap1RjR0wChd9d"}
    return _sign(json.dumps(header).encode(), json.dumps(claims).encode())


def _sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# --- the record (attest.verify_mode) ----------------------------------------------------

def test_the_interop_vector_holds():
    """RT-6.25 step 8: the registrar's vector, the same bytes as its Go test."""
    k = _key()
    assert attest.kid_of(base64.urlsafe_b64decode(_x(k) + "=")) == "Vkdap1RjR0wChd9d"
    tok = _sign(VECTOR_HEADER, VECTOR_PAYLOAD, k)
    assert _sha(tok).startswith(VECTOR_SHA256)
    keys = attest.pinned(_x(k))
    got, why = attest.verify_mode(tok, keys, channel_id=VCHANNEL, now=1700000100)
    assert why == "" and got is not None
    assert (got.mode, got.set_by, got.set_by_id, got.set_at_ms) == (
        "coordinator", "alice", "u0000000000000000000000000", 1699999000000)
    assert attest.verify_mode(tok, keys, channel_id=WORK, now=1700000100) == (
        None, "channel_id mismatch")
    late = 1700003600 + attest.SKEW_SEC
    assert attest.verify_mode(tok, keys, channel_id=VCHANNEL, now=late) == (None, "expired")
    as_attestation = VECTOR_HEADER.replace(b"mm-agent-mode+jwt", b"mm-agent-attestation+jwt")
    assert attest.verify_mode(_sign(as_attestation, VECTOR_PAYLOAD, k), keys,
                              channel_id=VCHANNEL, now=1700000100) == (None, "wrong typ")
    # And an attestation check refuses a mode record.
    assert attest.verify(tok, keys, bot_id="x", username="y", now=1700000100) == (None, "wrong typ")


@pytest.mark.parametrize("over,why", [
    ({"mode": "delegated"}, "unsupported mode"),
    ({"mode": 1}, "bad claims"),
    ({"channel_id": "C" * 26}, "bad claims"),
    ({"set_by_id": "u" * 25}, "bad claims"),
    # a person over the bus (ADR-029): hu: and an anchor, nothing else
    ({"set_by_id": "hu:"}, "bad claims"),
    ({"set_by_id": "hu:Dembaca"}, "bad claims"),
    ({"set_by_id": "hu:-dembaca"}, "bad claims"),
    ({"set_by_id": "HU:dembaca"}, "bad claims"),
    ({"set_by_id": "hu:dembaca x"}, "bad claims"),
    ({"set_by_id": "hu:" + "a" * 65}, "bad claims"),
    ({"set_by_id": "hu:dembaca\n"}, "bad claims"),
    ({"set_by": "not a handle"}, "bad claims"),
    ({"set_at_ms": 0}, "bad claims"),
    ({"set_at_ms": True}, "bad claims"),
    ({"exp": 1}, "bad claims"),
])
def test_records_that_do_not_hold(over, why):
    keys = attest.pinned(_x(_key()))
    assert attest.verify_mode(record(**over), keys, channel_id=WORK) == (None, why)


def test_a_setter_over_the_bus_is_read():
    """ADR-029: the console's settings, which the bridge signs naming the setter by anchor."""
    keys = attest.pinned(_x(_key()))
    for anchor in ("dembaca", "andreas.dembach", "9" + ".a_-" * 15 + "zzz"):
        got, why = attest.verify_mode(record(by="hu:" + anchor), keys, channel_id=WORK)
        assert why == "" and got is not None and got.set_by_id == "hu:" + anchor


def test_a_record_never_raises_and_needs_a_pinned_key():
    assert attest.verify_mode(record(), {}, channel_id=WORK) == (None, "no pinned key")
    keys = attest.pinned(_x(_key()))
    for junk in (None, 7, "", "a.b", "a.b.c", "é.é.é"):
        assert attest.verify_mode(junk, keys, channel_id=WORK)[0] is None
    other = attest.pinned(_x(_key(bytes(32))))
    assert attest.verify_mode(record(), other, channel_id=WORK) == (None, "key not pinned")
