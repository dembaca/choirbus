"""A person's own setting without a signature (RT-6.64, ADR-025's amendment of 2026-12-24, #1494): its form, and
what the trust carrier brought of it.

Two kinds only: `follow` ("Accept tasks from") and `foreign-requests` ("Accept foreign requests from"). The envelope is
the signed one with **both** the object's `signer_key` NO_KEY and `proofs` empty; one without the other is refused, by
this module and by the signed kinds' readers. Everything else is checked as for the signed twin. The subject's anchor
must be the record's signer and this host's own login; that this is the attested owner too is `ownerkeys.standing`'s.

**Nothing is judged here.** A record is kept as it came, apart from every signed one, so it can neither displace nor
suspend one; whether it counts is asked at each use (`unsignedfollow`, `foreignunsigned`).
"""
from __future__ import annotations

import logging
import threading
import time
from types import MappingProxyType
from typing import Any

from . import ownerkeys, pinning, signedobj
from .everpinned import NOTED, ONCE, Standing
from .signedobj import SignedObjectError

log = logging.getLogger(__name__)

FOLLOW, REQUESTS = KINDS = ("follow", "foreign-requests")
NO_KEY = ""        # the one `signer_key` of an unsigned record; no credential id is empty, so older hosts refuse it
_STAND_IN = "AA"   # a credential id in NO_KEY's place, so that the object meets its signed twin's schema
_ENVELOPE = {"v", "kind", "object", "proofs"}
KEPT_MAX = 32      # records kept per kind: as many as the carrier holds on one subject; the oldest goes first

_lock = threading.Lock()
_kept: dict[str, dict[str, pinning.Checked]] = {k: {} for k in KINDS}  # kind -> digest -> a record as it came
_signed: set[str] = set()  # the kinds of which the own login sent a signed record since this server's start


def reset(kind: str) -> None:
    """Forget what the carrier brought of `kind` (a server that starts anew reads the carrier again)."""
    with _lock:
        _kept[kind].clear()
        _signed.discard(kind)


# --- the form ----------------------------------------------------------------------------------------------

def parse(raw: bytes) -> pinning.Checked:
    """The unsigned record of an envelope's bytes, checked as strictly as a signed one, or SignedObjectError."""
    env = signedobj.loads(raw)
    if not _proofless(env):
        raise SignedObjectError("envelope", "not an envelope of v 1 with empty proofs")
    body = signedobj.unb64u(env["object"])
    obj = signedobj.loads(body)
    _of_no_key(obj)
    signedobj.check_object({**obj, "signer_key": _STAND_IN})
    if signedobj.canonical(obj) != body:
        raise SignedObjectError("not-canonical", "the bytes are not the canonical ones")
    return pinning.Checked(obj["kind"], MappingProxyType(obj), body, MappingProxyType({}))


def _of_no_key(obj: Any) -> None:
    if not isinstance(obj, dict) or obj.get("kind") not in KINDS:
        raise SignedObjectError("kind", "only a person's own settings come unsigned")
    if obj.get("signer_key") != NO_KEY:
        raise SignedObjectError("signer-key", "an unsigned record names no key")


def _proofless(env: Any) -> bool:
    if not isinstance(env, dict) or set(env) != _ENVELOPE:
        return False
    return (type(env["v"]), env["v"], env["kind"], env["proofs"]) == (int, signedobj.V, "envelope", {})


# --- what the carrier brings --------------------------------------------------------------------------------

def offer(raw: bytes, *, sender: str = "", now: float | None = None) -> bool:
    """An envelope from the carrier that no signed kind's reader took. True when it is an unsigned record, kept or
    not. `sender`: the anchor the carrier's subject names."""
    try:
        c = parse(raw)
    except SignedObjectError:
        return False
    try:
        _check(c, sender, int(time.time() if now is None else now))
    except SignedObjectError as exc:
        log.info("an unsigned %s record not kept: %s", c.kind, exc)
        return True
    with _lock:
        mine = _kept[c.kind]
        mine[c.digest] = c
        while len(mine) > KEPT_MAX:
            del mine[min(mine, key=lambda d: int(mine[d].obj["iat"]))]
    return True


def _check(c: pinning.Checked, sender: str, now: int) -> None:
    if not _own(c, sender):
        raise SignedObjectError("signer", "not from the subject of this host's own login")
    signedobj.check_signed_times(c.obj, now)


def _own(c: pinning.Checked, sender: str) -> bool:
    """From the signer's own subject, and the signer is this host's own login."""
    return bool(sender) and (c.obj["signer"], ownerkeys._login()) == (sender, sender)


def signed_came(kind: str, c: pinning.Checked, sender: str) -> None:
    """A signed record of `kind` came, verified or not: the reader of the signed kind tells it before it judges.
    One from the own login says that there is a passkey, also where nothing else says so yet."""
    if _own(c, sender):
        with _lock:
            _signed.add(kind)


def has_signed(kind: str) -> bool:
    return kind in _signed


# --- what was kept ------------------------------------------------------------------------------------------

def any_of(kind: str) -> bool:
    return bool(_kept[kind])


def _of(kind: str, now: float) -> list[pinning.Checked]:
    """The kept records of `kind` that are not of the future, in the order they came."""
    with _lock:
        return [c for c in _kept[kind].values() if c.obj["iat"] <= now + signedobj.SKEW_SEC]


def follow_of(home: str, now: float) -> pinning.Checked | None:
    """The newest unsigned follow record for `home`; of two of one second, the one that names nobody."""
    mine = [c for c in _of(FOLLOW, now) if c.obj["home"] == home]
    return max(mine, key=lambda c: (c.obj["iat"], not c.obj["persons"] and c.obj["owner"] != "any"), default=None)


def requests(now: float) -> list[pinning.Checked]:
    """The newest unsigned `foreign-requests` record; more than one only for one second."""
    mine = _of(REQUESTS, now)
    top = max((c.obj["iat"] for c in mine), default=0)
    return [c for c in mine if c.obj["iat"] == top]


def request(digest: str) -> pinning.Checked | None:
    """The unsigned `foreign-requests` record with exactly this digest."""
    return _kept[REQUESTS].get(digest)


# --- bus_info ------------------------------------------------------------------------------------------------

COUNTS = "not signed: no passkey yet"
SIGN_IT = "your human signs it with a passkey on the console's Manage page"
PINNED = f"an unsigned one came and does not count: this host pins a key of its owner; {SIGN_IT}"


def why_not(got: Standing) -> str:
    """Why an unsigned record does not count, in words for bus_info. The note (`everpinned`) is the last way out."""
    if got.kind != ONCE:
        return f"an unsigned one came and does not count while it is not sure that no passkey was ever pinned: {got.why}"
    text = f"an unsigned one came and does not count: {got.why}; {SIGN_IT}"
    if got.why != NOTED:
        return text
    return text + "; only if that pin was a mistake, they (never you) delete the file ever_pinned_… in the login store"
