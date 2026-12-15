"""What a host checks of its owner's signed objects, and what each does to the pin (ADR-024 points 3
and 5, RT-6.52): the envelope, the signatures, the order. Three kinds: the owner's first key
(`owner-key`), another key of theirs (`key-added`) and a lost one taken away (`key-removed`).
Inviting other persons is gone since 0.123.0 (ADR-024's amendment of 2026-12-15): an invitation, an
acceptance, a renewal, a removal or a withdrawal is of no known kind and refused where it is parsed.

Pure functions over a `trust.State` and the host's own facts (`Host`): they read no file, no clock and
no network and write nothing; `choirbus-trust` holds the files and the person's yes, the host's inbox
(`trustinbox.py`) keeps what the carrier brings, and the gate on a pinned host is `nats_port._pinned`, `permission_approves` and `server._unsigned_approval` (RT-6.52 step 8).

An object reaches the host in an **envelope**: the canonical bytes of the object (base64url) and the
proofs its kind needs, exactly those: an assertion of a passkey over the bytes, and, per kind, the new
key's own assertion (`key-added`) or the code's MAC (an `owner-key`). The host judges only what it parsed from those bytes, by its own clock, never the
console's words about them.

A check that passes returns what it means (a waiting key, a new state); one that fails raises
`SignedObjectError` with a `rule`. Order does not matter, since a new key is bound by the removal at
the terminal that came later (point 7: an `iat` equal to a removal's counts as older).
"""
from __future__ import annotations

import dataclasses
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
    """A new key of the owner that they have not confirmed at the host yet (point 5). `expires`
    is the end of its life: the object's `exp` plus a week."""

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
    """Point 7: a new key signed no later than a removal at the terminal is refused, so the
    removal is not undone by an older object that comes after it."""
    if state.removed.get(anchor, -1) >= iat:
        raise _refuse("removed", "a removal at the terminal is later than this object")


def _cred_free(state: trust.State, cred: str) -> None:
    if any(k["cred"] == cred for p in state.pins for k in p.keys):
        raise _refuse("credential", "the credential is pinned already")


def _with(state: trust.State, pins: tuple[trust.Pin, ...], **kw: Any) -> trust.State:
    return dataclasses.replace(state, pinned=True, pins=pins, **kw)


def _replace(state: trust.State, new: trust.Pin) -> tuple[trust.Pin, ...]:
    return tuple(new if p.anchor == new.anchor else p for p in state.pins)


def _kind(c: Checked, want: str) -> None:
    if c.kind != want:
        raise _refuse("kind", f"a {want} is needed, not a {c.kind}")


# --- point 3: the owner's first key -----------------------------------------------------------

def owner_key(c: Checked, *, code: str, login_anchor: str, name: str, rp: str, origin: str,
              state: trust.State, now: int, host: str | None = None) -> trust.State:
    """The host's check of an `owner-key` (ADR-024 point 3.4) against the code it made, the
    anchor its own login runs as, the console's origin and the host name it printed (`host`, given by
    `choirbus-trust init`), and the state it would
    pin: the owner's pin (all classes and all of the host's agents), a term of 90 days from now
    and `confirmed` now. The person's yes at the prompt is the caller's. A host pins one owner:
    another needs `choirbus-trust reset` or the owner's key removed at the terminal first."""
    _kind(c, "owner-key")
    obj = c.obj
    if state.pins:
        raise _refuse("owner-pinned", "this host has an owner's key; reset it at the terminal first")
    signedobj.check_window(obj, now)
    if obj["anchor"] != login_anchor:
        raise _refuse("anchor", "not the anchor this host's own login runs as")
    if obj["rp"] != rp or obj["origin"] != origin:
        raise _refuse("origin", "not the console this host printed")
    if host is not None and obj["host"] != host:
        raise _refuse("host", "not the host name this host printed")
    signedobj.verify_owner_key_mac(code, c.raw, unb64u(c.proofs["mac"]))
    key = dict(obj["key"])
    probe = dataclasses.replace(state, rp=rp, origin=origin)
    _check_assertion(c.proofs["assertion"], key, c, probe)  # the key signs its own enrolment
    _cred_free(state, key["cred"])
    pin = trust.Pin(login_anchor, name, (key,), now + signedobj.TERM_MAX, now)
    return dataclasses.replace(probe, pinned=True, pins=(pin,), ignored=0)


# --- point 5: another device, a lost key ------------------------------------------------------

def key_added(c: Checked, host: Host) -> Pending:
    """A `key-added`: a pinned key of the owner signs the new key in, which signs the same bytes
    as its proof of possession. It waits until the owner confirms it at the host: a new key
    never pins without that step (point 5), since the console could have had it signed while
    showing something else."""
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


def confirm_key(p: Pending, host: Host) -> trust.State:
    """The owner's yes for a new key, after the check again: the waiting key alive, the owner's pin
    still there and live, no removal since, a room for it. The pin keeps its last confirmation: only
    `choirbus-trust renew`, which shows the whole pin, resets the 90 days (a console that gets a new key
    signed must not stretch the window)."""
    st = host.state
    if host.now > p.expires:
        raise _refuse("expired", "the pending key has run out")
    pin = _pin_of(st, p.person)
    if pin is None or not pin.live(host.now):
        raise _refuse("signer", "the owner has no live pin any more")
    _not_removed(st, p.person, p.signed)
    _cred_free(st, p.key["cred"])
    if len(pin.keys) >= trust.MAX_KEYS:
        raise _refuse("keys", f"a person has at most {trust.MAX_KEYS} keys")
    return _with(st, _replace(st, dataclasses.replace(pin, keys=(*pin.keys, dict(p.key)))))


def key_removed(c: Checked, host: Host) -> trust.State:
    """A `key-removed`: another pinned key of the owner removes one, which only takes away: the host
    acts at once and needs no confirmation (point 5)."""
    _kind(c, "key-removed")
    obj = c.obj
    check_signed_times(obj, host.now)
    pin = _signer(host, c)
    if obj["target"] == obj["signer_key"]:
        raise _refuse("target", "another key removes it, not the key itself")
    if not any(k["cred"] == obj["target"] for k in pin.keys):
        raise _refuse("target", "no such key is pinned for the signer")
    keys = tuple(k for k in pin.keys if k["cred"] != obj["target"])
    return _with(host.state, _replace(host.state, dataclasses.replace(pin, keys=keys)))


# --- ADR-030 point 3: the follow record ---------------------------------------------------------

def follow(c: Checked, host: Host) -> Mapping[str, Any]:
    """A `follow` (RT-6.54): signed by a live pinned key of this host's owner with a fresh gesture,
    not in the future, and no older than a removal at the terminal. Returns the object. It pins
    nothing and changes no state: the server judges it in memory (follow.py), at every use again,
    so a key removed since, a pin that ended or a host that is no longer pinned ends it."""
    _kind(c, "follow")
    check_signed_times(c.obj, host.now)
    pin = _signer(host, c)
    _not_removed(host.state, pin.anchor, c.obj["iat"])
    return c.obj


# --- point 7: the removal at the terminal, noted ----------------------------------------------

NOTE_KEEP = 30 * 24 * 3600  # a new key lives 7 days and waits 7 more: a note older than a month outdates none


def noted(removed: Mapping[str, int], anchor: str, iat: int, now: int) -> Mapping[str, int]:
    """The removal notes with this removal added (point 7; `choirbus-trust remove`). A removal always
    acts: when the notes would pass what the file holds (`trust.MAX_REMOVED`, notes of other persons
    from before 0.123.0 among them), the notes older than a month go first, since every object they
    could outdate has run out, then the oldest."""
    notes = {**removed, anchor: max(iat, removed.get(anchor, -1))}
    if len(notes) > trust.MAX_REMOVED:
        notes = {a: t for a, t in notes.items() if t >= now - NOTE_KEEP or a == anchor}
    while len(notes) > trust.MAX_REMOVED:
        del notes[min((a for a in notes if a != anchor), key=lambda a: notes[a])]
    return MappingProxyType(notes)
