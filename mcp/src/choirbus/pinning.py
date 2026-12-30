"""What a host checks of its owner's signed objects (ADR-024 points 3 and 5, RT-6.52, RT-6.54,
RT-6.55): the envelope, the signatures, the order. Three kinds are judged in full: a `follow` the TRUST stream
brings (RT-6.54), a `pattern` judged alike (ADR-026 point 3), and a `key-added` in the login service's key list record (`ownerkeys`, RT-6.55).
From 0.130.0 (ADR-038) no command at the host pins a key, so an `owner-key` or a `key-removed` still
parses but nothing acts on it. Who signed a `chat-approvals` (RT-6.52 step 12, #1379) or a
`foreign-requests` (ADR-045 point 2, #1495) is checked for `approvallevel` and `foreignrecord`, nothing else of them.
Inviting other persons is gone since 0.123.0 (ADR-024's amendment of 2026-12-15): an invitation, an
acceptance, a renewal, a removal or a withdrawal is of no known kind and refused where it is parsed.

Pure functions over a `trust.State` and the host's own facts (`Host`): they read no file, no clock and
no network and write nothing; the gate on a pinned host is `nats_port._pinned`, `permission_approves`
and `server._unsigned_approval` (RT-6.52 step 8).

An object reaches the host in an **envelope**: the canonical bytes of the object (base64url) and the
proofs its kind needs, exactly those: an assertion of a passkey over the bytes, and, per kind, the new
key's own assertion (`key-added`) or the code's MAC (an `owner-key`, no longer acted on). The host judges only what it parsed from those bytes, by its own clock, never the
console's words about them.

A check that passes returns what it means (a waiting key, a new state); one that fails raises
`SignedObjectError` with a `rule`. A new key is bound by a removal that came later (point 7: an `iat`
equal to a removal's counts as older).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from . import signedobj, trust
from .signedobj import SignedObjectError, check_signed_times, unb64u

PENDING_GRACE = 7 * 24 * 3600  # a waiting key lives to its object's `exp` plus a week (point 5)
_ASSERTION = {"authenticator_data", "client_data_json", "signature"}
# The proofs each kind's envelope holds, exactly (ADR-024 points 3 and 5).
PROOFS: dict[str, frozenset[str]] = {
    "owner-key": frozenset({"assertion", "mac"}),
    "key-added": frozenset({"assertion", "new_key_assertion"}),
    "key-removed": frozenset({"assertion"}),
    "follow": frozenset({"assertion"}),  # ADR-030 point 3
    "chat-approvals": frozenset({"assertion"}),  # ADR-025's amendment of 2026-12-23 (#1379)
    "foreign-requests": frozenset({"assertion"}),  # ADR-045 point 2 (#1495), as a chat-approvals
    "pattern": frozenset({"assertion"}),  # ADR-026 point 3 (#807), as a follow
    "mandate": frozenset({"assertion"}),  # ADR-025's amendment of 2026-12-30 (#1383), as a follow
}


def _refuse(rule: str, text: str) -> SignedObjectError:
    return SignedObjectError(rule, text)


@dataclass(frozen=True)
class Checked:
    """An object whose bytes parsed and whose proofs are still to be checked by the kind's rule."""

    kind: str
    obj: Mapping[str, Any]
    raw: bytes
    proofs: Mapping[str, Any]

    @property
    def digest(self) -> str:
        return signedobj.digest(self.raw)


@dataclass(frozen=True)
class Host:
    """What a host knows when it judges an object: its pin and its own clock."""

    state: trust.State
    now: int


@dataclass(frozen=True)
class Pending:
    """A new key of the owner that a `key-added` of the key list record brought in (point 5,
    RT-6.55). `expires` is the end of its life: the object's `exp` plus a week."""

    person: str  # the owner's anchor
    key: Mapping[str, str]
    until: int  # the pin's term: a key adds none
    signed: int  # `iat` of the `key-added`, for the removal's order
    expires: int


# --- the envelope -----------------------------------------------------------------------------

def _assertion(proof: Any) -> dict[str, bytes]:
    if not isinstance(proof, dict) or set(proof) != _ASSERTION:
        raise _refuse("proof", "an assertion has authenticator_data, client_data_json and signature")
    return {k: unb64u(v) for k, v in proof.items()}


def parse_envelope(raw: bytes) -> Checked:
    """The envelope's object parsed (strictly, canonical), and its proofs' shape checked: exactly
    the keys its kind needs, each well formed. No signature is checked here."""
    env = signedobj.loads(raw)
    if not isinstance(env, dict) or set(env) != {"v", "kind", "object", "proofs"} \
            or env["v"] != signedobj.V or isinstance(env["v"], bool) or env["kind"] != "envelope":
        raise _refuse("envelope", "not an envelope of v 1")
    obj_raw = unb64u(env["object"])
    kind, obj = signedobj.parse(obj_raw)
    proofs = env["proofs"]
    if not isinstance(proofs, dict) or set(proofs) != PROOFS[kind]:
        raise _refuse("proof", f"a {kind} carries exactly {sorted(PROOFS[kind])}")
    for name in ("assertion", "new_key_assertion"):
        if name in proofs:
            _assertion(proofs[name])
    if "mac" in proofs:
        unb64u(proofs["mac"])
    return Checked(kind, MappingProxyType(obj), obj_raw, MappingProxyType(dict(proofs)))


def make_envelope(obj: Mapping[str, Any], proofs: Mapping[str, Any]) -> bytes:
    """The canonical bytes of an envelope (the console's page and the tests make them)."""
    return signedobj.canonical({"v": signedobj.V, "kind": "envelope",
                                "object": signedobj.b64u(signedobj.canonical(obj)),
                                "proofs": dict(proofs)})


def _check_assertion(proof: Any, key: Mapping[str, str], c: Checked, state: trust.State) -> None:
    a = _assertion(proof)
    signedobj.verify_assertion(
        public=unb64u(key["pub"]), alg=key["alg"], authenticator_data=a["authenticator_data"],
        client_data_json=a["client_data_json"], signature=a["signature"], challenge_bytes=c.raw,
        rp_id=state.rp, origin=state.origin)


# --- the pins an object may touch -------------------------------------------------------------

def _pin_of(state: trust.State, anchor: str) -> trust.Pin | None:
    return next((p for p in state.pins if p.anchor == anchor), None)


def _signer(host: Host, c: Checked) -> trust.Pin:
    """The owner's pin as the object's signer: live, and holding the credential the object names;
    the assertion over the bytes is by that pinned key. A host pins nobody else, so no one else signs."""
    st = host.state
    if not st.pinned or st.problem or not st.rp or not st.origin:
        raise _refuse("not-pinned", "this host has no usable pins")
    pin = _pin_of(st, c.obj["signer"])
    if pin is None or not pin.live(host.now):
        raise _refuse("signer", "the signer is not this host's owner with a live pin")
    key = next((k for k in pin.keys if k["cred"] == c.obj["signer_key"]), None)
    if key is None:
        raise _refuse("signer-key", "the credential is not pinned for the signer")
    _check_assertion(c.proofs["assertion"], key, c, st)
    return pin


def _not_removed(state: trust.State, anchor: str, iat: int) -> None:
    """Point 7: a new key signed no later than a removal is refused, so the removal is not undone by
    an older object that comes after it."""
    if state.removed.get(anchor, -1) >= iat:
        raise _refuse("removed", "a removal is later than this object")


def _cred_free(state: trust.State, cred: str) -> None:
    if any(k["cred"] == cred for p in state.pins for k in p.keys):
        raise _refuse("credential", "the credential is pinned already")


def _kind(c: Checked, want: str) -> None:
    if c.kind != want:
        raise _refuse("kind", f"a {want} is needed, not a {c.kind}")


# --- point 5: another device ------------------------------------------------------------------

def key_added(c: Checked, host: Host) -> Pending:
    """A `key-added`: a pinned key of the owner signs the new key in, which signs the same bytes
    as its proof of possession. The caller (`ownerkeys`, RT-6.55) decides what the waiting key
    counts for; this check pins nothing."""
    _kind(c, "key-added")
    obj = c.obj
    check_signed_times(obj, host.now)
    pin = _signer(host, c)
    if len(pin.keys) >= trust.MAX_KEYS:
        raise _refuse("keys", f"a person has at most {trust.MAX_KEYS} keys")
    _not_removed(host.state, pin.anchor, obj["iat"])
    key = dict(obj["key"])
    _cred_free(host.state, key["cred"])
    _check_assertion(c.proofs["new_key_assertion"], key, c, host.state)
    return Pending(pin.anchor, key, pin.until, obj["iat"], obj["exp"] + PENDING_GRACE)


# --- ADR-030 point 3: the follow record ---------------------------------------------------------

def follow(c: Checked, host: Host) -> Mapping[str, Any]:
    """A `follow` (RT-6.54): signed by a live pinned key of this host's owner with a fresh gesture,
    not in the future, and no older than a removal. Returns the object. It pins
    nothing and changes no state: the server judges it in memory (follow.py), at every use again,
    so a key removed since, a pin that ended or a host that is no longer pinned ends it."""
    _kind(c, "follow")
    check_signed_times(c.obj, host.now)
    pin = _signer(host, c)
    _not_removed(host.state, pin.anchor, c.obj["iat"])
    return c.obj


def pattern(c: Checked, host: Host) -> Mapping[str, Any]:
    """A `pattern` (ADR-026 point 3): judged as a `follow` is, in the same order. Returns the object; the
    server keeps it in memory and judges it again at every use (pattern.py)."""
    _kind(c, "pattern")
    check_signed_times(c.obj, host.now)
    pin = _signer(host, c)
    _not_removed(host.state, pin.anchor, c.obj["iat"])
    return c.obj


def mandate(c: Checked, host: Host) -> Mapping[str, Any]:
    """A `mandate` (ADR-025's amendment of 2026-12-30, #1383): judged as a `follow` is, in the same
    order. Returns the object; the server keeps it in memory and judges it again at every use
    (mandate.py, the person's record beside the bridge's)."""
    _kind(c, "mandate")
    check_signed_times(c.obj, host.now)
    pin = _signer(host, c)
    _not_removed(host.state, pin.anchor, c.obj["iat"])
    return c.obj


# --- ADR-025's amendment of 2026-12-23: which approvals need a signature ---------------------------

def chat_approvals(c: Checked, host: Host) -> None:
    """Whether this host's owner signed the bytes of a `chat-approvals` with a key that counts for
    **approvals**: one the login service merely lists counts for following only (RT-6.55 step 7). It
    judges who signed and nothing else, neither the kind, nor the time, nor whether a newer one exists:
    `approvallevel` does, also for a record this release cannot read."""
    pin = _signer(host, c)
    if pin.approves is not None and c.obj["signer_key"] not in pin.approves:
        raise _refuse("signer-key", "the credential counts for following only")
    _not_removed(host.state, pin.anchor, c.obj["iat"])


def foreign_requests(c: Checked, host: Host) -> None:
    """Whether this host's owner signed a `foreign-requests` with a key that counts for approvals (ADR-045 point 2,
    #1495): the check of `chat_approvals`, since it opens the agents to others as a looser approval level does."""
    chat_approvals(c, host)
