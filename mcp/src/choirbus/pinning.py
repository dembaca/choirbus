"""What a host checks of a person's signed objects, and what each does to the pins (ADR-024 points 3
to 7, RT-6.52): the envelope, the signatures, the order, the terms.

Pure functions over a `trust.State` and the host's own facts (`Host`): they read no file, no clock and
no network and write nothing; `choirbus-trust` holds the files and the person's yes, the host's inbox
(`trustinbox.py`) keeps what the carrier brings, and the gate on a pinned host is `nats_port._pinned`, `permission_approves` and `server._unsigned_approval` (RT-6.52 step 8).

An object reaches the host in an **envelope**: the canonical bytes of the object (base64url) and the
proofs its kind needs, exactly those: an assertion of a passkey over the bytes, and, per kind, the code
key's signature (an acceptance), the new key's own assertion (`key-added`) or the code's MAC (an
`owner-key`). The host judges only what it parsed from those bytes, by its own clock, never the
console's words about them.

A check that passes returns what it means (a pin, a pending pin, a new state); one that fails raises
`SignedObjectError` with a `rule`. Order does not matter, since every grant is bound by the removal
that came later (point 7: an `iat` equal to a removal's counts as older).
"""
from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from . import signedobj, trust
from .signedobj import SignedObjectError, check_signed_times, unb64u

PENDING_GRACE = 7 * 24 * 3600  # a pending pin lives to its object's `exp` plus a week (point 4)
_ASSERTION = {"authenticator_data", "client_data_json", "signature"}
# The proofs each kind's envelope holds, exactly (ADR-024 points 3 to 7).
PROOFS: dict[str, frozenset[str]] = {
    "owner-key": frozenset({"assertion", "mac"}),
    "invitation": frozenset({"assertion"}),
    "acceptance": frozenset({"assertion", "code_sig"}),
    "key-added": frozenset({"assertion", "new_key_assertion"}),
    "key-removed": frozenset({"assertion"}),
    "renewal": frozenset({"assertion"}),
    "removal": frozenset({"assertion"}),
    "withdrawal": frozenset({"assertion"}),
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
    """What a host knows when it judges an object: its pins, this host's agents and the homes of
    them (ADR-024 point 4.3), and its own clock."""

    state: trust.State
    agents: frozenset[str]
    homes: frozenset[str]
    now: int


@dataclass(frozen=True)
class Pending:
    """A person's acceptance the owner has not confirmed yet (point 4.4), or a new key of theirs
    (point 5). `expires` is the end of its life: the object's `exp` plus a week."""

    person: str
    key: Mapping[str, str]
    classes: tuple[str, ...]
    agents: tuple[str, ...]
    homes: tuple[str, ...]
    until: int
    invitation: str  # the invitation's digest, '' for a key
    inviter: str  # the owner's anchor and the credential that signed the invitation
    inviter_cred: str
    signed: int  # `iat` of the acceptance or `key-added`, for the removal's order
    expires: int
    invited: int = 0  # `iat` of the invitation: a removal no earlier than it outdates the whole grant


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
    for name in ("mac", "code_sig"):
        if name in proofs:
            unb64u(proofs[name])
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


def _signer(host: Host, c: Checked, *, owner: bool = False) -> trust.Pin:
    """The pin of the object's signer, which must be live, hold the credential the object names and,
    where `owner`, be the owner's; the assertion over the bytes is by that pinned key."""
    st = host.state
    if not st.pinned or st.problem or not st.rp or not st.origin:
        raise _refuse("not-pinned", "this host has no usable pins")
    pin = _pin_of(st, c.obj["signer"])
    if pin is None or not pin.live(host.now):
        raise _refuse("signer", "the signer is not a pinned person with a live pin")
    if owner and not pin.owner:
        raise _refuse("signer", "only the owner may sign this")
    key = next((k for k in pin.keys if k["cred"] == c.obj["signer_key"]), None)
    if key is None:
        raise _refuse("signer-key", "the credential is not pinned for the signer")
    _check_assertion(c.proofs["assertion"], key, c, st)
    return pin


def _not_removed(state: trust.State, anchor: str, iat: int) -> None:
    """Point 7: a grant for a person signed no later than a removal of them is refused, so a
    removal that arrives first is not undone by an older grant."""
    if state.removed.get(anchor, -1) >= iat:
        raise _refuse("removed", "a removal of this person is later than this object")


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
    pin: the owner's pin with all classes and all of the host's agents, a term of 90 days from now
    and `confirmed` now. The person's yes at the prompt is the caller's. A host pins one owner:
    another needs `choirbus-trust reset` or the owner's key removed at the terminal first."""
    _kind(c, "owner-key")
    obj = c.obj
    if any(p.owner for p in state.pins):
        raise _refuse("owner-pinned", "this host has an owner's key; reset it at the terminal first")
    if _pin_of(state, login_anchor) is not None:
        raise _refuse("pinned", "this anchor is pinned already as a person; remove that pin first")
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
    pin = trust.Pin(login_anchor, name, True, (key,), signedobj.CLASSES, (), (),
                    now + signedobj.TERM_MAX, now, "")
    return dataclasses.replace(probe, pinned=True, pins=(*state.pins, pin))


# --- point 4: invitation, acceptance, confirmation --------------------------------------------

def invitation(c: Checked, host: Host) -> Checked:
    """An `invitation` signed with a fresh gesture by a pinned key of the owner, naming agents that
    are this host's and homes of its agents, for a person no removal outdates (point 4.3)."""
    _kind(c, "invitation")
    obj = c.obj
    check_signed_times(obj, host.now)
    _signer(host, c, owner=True)
    if obj["person"] == obj["signer"]:
        raise _refuse("person", "the owner invites no one but another person")
    if not set(obj["agents"]) <= host.agents or not set(obj["homes"]) <= host.homes:
        raise _refuse("scope", "an agent or home that is not this host's")
    _not_removed(host.state, obj["person"], obj["iat"])
    return c


def acceptance(c: Checked, inv: Checked, host: Host) -> Pending:
    """An `acceptance` of a checked invitation (point 4.3): it names its digest, is signed by the
    invited person's accepted key (which proves they hold it) and by the code key (which proves
    they know the code), within the invitation's time and no older than a removal. A host takes
    one acceptance per invitation: the caller refuses a second. The result is a pending pin."""
    _kind(c, "acceptance")
    invitation(inv, host)  # the invitation is checked here too: its signature, signer and scope
    obj, iv = c.obj, inv.obj
    st = host.state
    if obj["invitation"] != inv.digest:
        raise _refuse("invitation", "the acceptance names another invitation")
    if obj["signer"] != iv["person"]:
        raise _refuse("person", "the acceptance is not by the invited person")
    if obj["exp"] != iv["exp"] or not iv["iat"] <= obj["iat"] <= iv["exp"]:
        raise _refuse("time", "the acceptance was not signed within the invitation's time")
    check_signed_times(obj, host.now)
    if _pin_of(st, obj["signer"]) is not None:
        raise _refuse("pinned", "this person is pinned already: another device is a key-added")
    _cred_free(st, obj["key"]["cred"])
    _not_removed(st, obj["signer"], obj["iat"])
    _not_removed(st, obj["signer"], iv["iat"])
    key = dict(obj["key"])
    _check_assertion(c.proofs["assertion"], key, c, st)  # the accepted key signs its own acceptance
    signedobj.verify_ed25519(unb64u(iv["code_key"]), c.raw, unb64u(c.proofs["code_sig"]))
    return Pending(obj["signer"], key, tuple(iv["classes"]), tuple(iv["agents"]), tuple(iv["homes"]),
                   iv["until"], inv.digest, iv["signer"], iv["signer_key"], obj["iat"],
                   iv["exp"] + PENDING_GRACE, iv["iat"])


def confirm(p: Pending, host: Host) -> trust.State:
    """The owner's yes at the host (point 4.4), after the check again: the pending pin alive, the
    owner's key that signed the invitation still pinned, no removal of the person since, the person
    not pinned meanwhile. It writes the pin, with a term of at most 90 days from now."""
    st = host.state
    if host.now > p.expires:
        raise _refuse("expired", "the pending pin has run out")
    owner = _pin_of(st, p.inviter)
    if owner is None or not owner.owner or not owner.live(host.now) \
            or not any(k["cred"] == p.inviter_cred for k in owner.keys):
        raise _refuse("inviter", "the owner's key that signed the invitation is no longer pinned")
    # every grant signed no later than a removal is refused (point 7), the invitation's too: a
    # removal that came after the invitation and before the acceptance outdates both
    _not_removed(st, p.person, min(p.signed, p.invited) if p.invited else p.signed)
    if _pin_of(st, p.person) is not None:
        raise _refuse("pinned", "this person is pinned already")
    _cred_free(st, p.key["cred"])
    pin = trust.Pin(p.person, p.person, False, (dict(p.key),), p.classes, p.agents, p.homes,
                    min(p.until, host.now + signedobj.TERM_MAX), host.now, p.invitation)
    if pin.until <= host.now:
        raise _refuse("expired", "the term has ended")
    return _with(st, (*st.pins, pin))


# --- point 5: another device, a lost key ------------------------------------------------------

def key_added(c: Checked, host: Host) -> Pending:
    """A `key-added`: a pinned key of the person signs the new key in, which signs the same bytes
    as its proof of possession. It is pending until the owner confirms it at the host: a new key
    never pins without that step (point 5)."""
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
    return Pending(pin.anchor, key, pin.classes, pin.agents, pin.homes, pin.until, "", "", "",
                   obj["iat"], obj["exp"] + PENDING_GRACE)


def confirm_key(p: Pending, host: Host) -> trust.State:
    """The owner's yes for a new key, after the check again: the pending key alive, the person's pin
    still there and live, no removal since, a room for it. The pin keeps its last confirmation: only
    `choirbus-trust renew`, which shows the whole pin, resets the 90 days (a console that gets a new key
    signed must not stretch the window)."""
    st = host.state
    if host.now > p.expires:
        raise _refuse("expired", "the pending key has run out")
    pin = _pin_of(st, p.person)
    if pin is None or not pin.live(host.now):
        raise _refuse("signer", "the person has no live pin any more")
    _not_removed(st, p.person, p.signed)
    _cred_free(st, p.key["cred"])
    if len(pin.keys) >= trust.MAX_KEYS:
        raise _refuse("keys", f"a person has at most {trust.MAX_KEYS} keys")
    return _with(st, _replace(st, dataclasses.replace(pin, keys=(*pin.keys, dict(p.key)))))


def key_removed(c: Checked, host: Host) -> trust.State:
    """A `key-removed`: another pinned key of the person removes one, which only takes away: the host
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


# --- point 6: a term, renewing it -------------------------------------------------------------

def renewal(c: Checked, host: Host) -> trust.State:
    """A `renewal` signed by the owner with a fresh gesture: it extends live pins of other people to
    a new `until` and adds no key, class or scope. At most 90 days after each pin's last
    confirmation at the host: past that, and for the owner's own pin, only `choirbus-trust renew`."""
    _kind(c, "renewal")
    obj = c.obj
    check_signed_times(obj, host.now)
    if host.now > obj["exp"] + PENDING_GRACE:
        # it needs no confirmation, so one held back would act whenever it came: a grant is no
        # older than two weeks, which is what makes the removal notes' month safe (the review of #926)
        raise _refuse("expired", "a renewal that came more than a week after its exp is no renewal")
    owner = _signer(host, c, owner=True)
    st = host.state
    new: dict[str, trust.Pin] = {}
    for anchor in obj["persons"]:
        pin = _pin_of(st, anchor)
        if pin is None or pin.owner or anchor == owner.anchor or not pin.live(host.now):
            raise _refuse("person", "a renewal extends the live pins of other people")
        _not_removed(st, anchor, obj["iat"])
        if obj["until"] <= pin.until or obj["until"] > pin.confirmed + signedobj.TERM_MAX:
            raise _refuse("term", "a renewal extends a pin, to at most 90 days after its last "
                                  "confirmation at the host")
        new[anchor] = dataclasses.replace(pin, until=obj["until"])
    return _with(st, tuple(new.get(p.anchor, p) for p in st.pins))


# --- point 7: removal acts at once ------------------------------------------------------------

NOTE_KEEP = 30 * 24 * 3600  # a grant lives 7 days and waits 7 more: a note older than a month outdates none


def noted(removed: Mapping[str, int], anchor: str, iat: int, now: int) -> Mapping[str, int]:
    """The removal notes with this removal added (point 7). A removal always acts: when the notes would
    pass what the file holds (`trust.MAX_REMOVED`), the notes older than a month go first, since every
    grant they could outdate has run out, then the oldest."""
    notes = {**removed, anchor: max(iat, removed.get(anchor, -1))}
    if len(notes) > trust.MAX_REMOVED:
        notes = {a: t for a, t in notes.items() if t >= now - NOTE_KEEP or a == anchor}
    while len(notes) > trust.MAX_REMOVED:
        del notes[min((a for a in notes if a != anchor), key=lambda a: notes[a])]
    return MappingProxyType(notes)


def _note(st: trust.State, anchor: str, iat: int, now: int) -> Mapping[str, int]:
    return noted(st.removed, anchor, iat, now)


def removal(c: Checked, host: Host) -> trust.State:
    """A `removal` signed by the owner: of a person (empty `target`) or of one key. The host acts at
    once and notes the removal's `iat` for that anchor, also for a person it does not pin (a
    removal that comes before an acceptance refuses it). The owner's own pin goes at the terminal."""
    _kind(c, "removal")
    obj = c.obj
    check_signed_times(obj, host.now)
    owner = _signer(host, c, owner=True)
    st, anchor = host.state, obj["person"]
    if anchor == owner.anchor:
        raise _refuse("person", "the owner's own pin is removed at the terminal")
    pin = _pin_of(st, anchor)
    pins = st.pins
    if pin is not None:
        if obj["target"] == "":
            pins = tuple(p for p in st.pins if p.anchor != anchor)
        else:
            keys = tuple(k for k in pin.keys if k["cred"] != obj["target"])
            if len(keys) == len(pin.keys):
                raise _refuse("target", "no such key is pinned for this person")
            pins = tuple(p for p in st.pins if p.anchor != anchor) if not keys else _replace(
                st, dataclasses.replace(pin, keys=keys))
    return _with(st, pins, removed=_note(st, anchor, obj["iat"], host.now))


def withdrawal(c: Checked, host: Host) -> trust.State:
    """A `withdrawal`: the person leaves, signed with any key pinned for them. Acts at once and notes
    the `iat`. The owner withdraws at the terminal."""
    _kind(c, "withdrawal")
    obj = c.obj
    check_signed_times(obj, host.now)
    pin = _signer(host, c)
    if pin.owner:
        raise _refuse("person", "the owner's own pin is removed at the terminal")
    return _with(host.state, tuple(p for p in host.state.pins if p.anchor != pin.anchor),
                 removed=_note(host.state, pin.anchor, obj["iat"], host.now))


def drop_pending(pending: tuple[Pending, ...], anchor: str) -> tuple[Pending, ...]:
    """The pending pins left after a removal or withdrawal of `anchor`: none of theirs (point 4)."""
    return tuple(p for p in pending if p.person != anchor)
