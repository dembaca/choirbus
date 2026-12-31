"""The owner's keys at a host, from the login service's key list record (ADR-024, the second
amendment of 2026-12-15; RT-6.55, RT-6.52 steps 7 and 9, RT-6.54 step 3).

No command at the host. The login service writes `<presence>.keys.<anchor token>.v1`: the keys a
person registered on the console (credential id, public key, algorithm, label, the `key-added` an
older key signed for a second key) and the credential ids they removed. Every agent's presence
consumer delivers it; the host keeps the newest record of its owner's anchor by `iat` (then the
stream's sequence) and judges **what counts** from it:

- **Without a fixed pin** the host keeps a **memory** (`owner_keys` in its login store): at first
  use (a missing file or entry) it takes the record's keys, writes their credential ids into
  `first_keys` and says so. After that **a key counts only while both the current record and the
  memory hold it**, so an agent that edits the memory can only take keys away, never add its own.
  A key that is new on the server counts for **following** at once, reported; for **approvals**
  only when it is one of `first_keys` or a `key-added` that verifies, signed by a key that counted
  for approvals at that moment, has brought it in (`approvals_since`, judged once). A removed
  credential id never counts for approvals again; one the server lists again counts for following
  only, reported. A record that names another relying party id or origin than the memory's counts
  nothing.
- **With a fixed pin** (`ownerpin.py`: `CB_OWNER_PIN`, `CB_OWNER_PIN_FILE`) a key counts only for
  the keys the pin names that the record also lists: the server side can take a key away, never add one. For
  approvals the pin needs no `key-added`.
- **No record read yet, or one past its `exp`**: nothing counts. A record with an `iat` more than
  five minutes ahead of the host's clock, or an `exp` more than seven days after its `iat`, is
  refused. A key list that is empty is a record, not a missing one. One past its `exp` is a list the host no
  longer has, never one it never had: for its own login, as one not read yet (`RAN_OUT`, #1635).
- **More people than a host holds** (#1538): the records of all people reach every host, which keeps
  sixteen. The owner's own is never dropped once the owner or the own login is known; dropped before,
  it is not a missing one either: nothing counts until it comes again (`_was_dropped`).

**Whose keys** (#1397): the attestation names the owner, and a captured login service writes it. So the
anchor it names must be the username of the host's **own** Keycloak login, byte for byte: the agent's
name is made of both the same way, so a host whose anchor differs never starts (`NameMismatch`,
RISK-19). While they differ nothing counts, with or without a memory (`_owner_unsure`); the name the
attestation writes beside the anchor decides nothing. A fixed pin names its anchor itself and is not
asked this.

The result is a `trust.State` (the pins `trust.load` hands to the follow record and the gate), so
nothing downstream changes. The memory is the server's to write and the agent's to damage: it can
only remove trust (see the threats table of the proposal in docs/proposals/pin-without-host-commands).
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeGuard

from . import keystore, ownerpin, ownertakeover, pinning, signedobj, trust
from .signedobj import SignedObjectError

if TYPE_CHECKING:
    from .everpinned import Said, Standing

# The one memory every installation on a store shared before 0.131.0 (#1330). From 0.131.0 a host
# never writes it: each installation keeps its own (`keystore.owner_keys_entry`), and this one is
# read only to take an entry over (`_legacy`), so a host before 0.131.0 on the same store keeps it.
ENTRY = "owner_keys"
# The start of each installation's own memory's name (`keystore.owner_keys_entry`).
OWN_PREFIX = "owner_keys_"
FORM = 1
RECORD_MAX = 256 * 1024
MAX_KEYS = 8
MAX_REMOVED = 1024
STORE_REMOVED = 2048   # what the memory file may hold of removal notes: young ones are never pushed out
RETIRED_MAX = 1024     # keys the memory held and lost
NOTE_KEEP_SEC = 7 * 24 * 3600 + 300  # a key-added lives seven days; a note this young is never pushed out
LOCK_SEC = 2.0
MAX_ANCHORS = 8        # the memory's entries
HELD_ANCHORS = 16      # the records a host keeps, its owner's always among them once known (`_make_room`)
DROPPED_MAX = 4096     # the anchors it remembers of the records it dropped
FUTURE_SEC = 300       # a record's `iat` ahead of the host's clock
EXP_MAX = 7 * 24 * 3600
STALE_SEC = 2 * 24 * 3600  # `bus_info` warns when the newest record is older
MEMORY_MAX = 2 * 1024 * 1024
CHANGES_KEPT = 20

_Check = signedobj.Check
_CRED = signedobj._bytes(maxlen=1024)
_KEY: dict[str, _Check] = {
    "credential_id": _CRED, "alg": signedobj._enum(*signedobj.ALGS), "public_key": signedobj._bytes(maxlen=1024),
    "label": signedobj._str(64), "added": signedobj._int(),
}
_RECORD: dict[str, _Check] = {
    "v": signedobj._int(1, 1), "anchor": signedobj._str(128), "rp_id": signedobj._str(253),
    "origin": signedobj._str(256), "iat": signedobj._int(), "exp": signedobj._int(),
    "keys": lambda v: None, "removed": lambda v: None,  # judged below
}
_REMOVED = signedobj._obj({"credential_id": _CRED, "at": signedobj._int()})


@dataclass(frozen=True)
class RecKey:
    cred: str
    pub: str
    alg: str
    label: str
    added: int
    key_added: str = ""  # b64u of the envelope's canonical bytes, '' for a first key

    def as_key(self) -> dict[str, str]:
        return {"cred": self.cred, "pub": self.pub, "alg": self.alg, "label": self.label}


@dataclass(frozen=True)
class Change:
    """One report of `bus_info`'s `changes` (RT-6.55 step 11); `cred` is the key it says counts, "" for any other."""
    text: str
    cred: str = ""


@dataclass(frozen=True)
class Record:
    anchor: str
    rp: str
    origin: str
    iat: int
    exp: int
    keys: tuple[RecKey, ...]
    removed: Mapping[str, int]
    seq: int = 0
    digest: str = ""


def _bad(text: str) -> SignedObjectError:
    return SignedObjectError("record", text)


def _rec_key(item: Any) -> RecKey:
    if not isinstance(item, dict):
        raise _bad("a key is no object")
    extra = item.get("key_added", "")
    plain = {k: v for k, v in item.items() if k != "key_added"}
    signedobj._fit(plain, _KEY)
    if extra != "":
        if not isinstance(extra, str) or len(extra) > 64 * 1024:
            raise _bad("key_added is too big")
        signedobj.unb64u(extra)
    return RecKey(plain["credential_id"], plain["public_key"], plain["alg"], plain["label"], plain["added"], extra)


def parse_record(raw: bytes, now: float | None = None, seq: int = 0) -> Record:
    """The key list record of bytes (canonical, strict), or SignedObjectError: the schema, at most
    eight keys and 1024 removals, no `iat` more than five minutes ahead of the host's clock, an
    `exp` after the `iat` by at most seven days."""
    at = int(time.time() if now is None else now)
    obj = signedobj.loads(raw, RECORD_MAX)
    if signedobj.canonical(obj) != raw:
        raise _bad("not the canonical bytes")
    if not isinstance(obj, dict):
        raise _bad("an object is needed")
    signedobj._fit(obj, _RECORD)
    keys, removed = obj["keys"], obj["removed"]
    if not isinstance(keys, list) or len(keys) > MAX_KEYS or not isinstance(removed, list) or len(removed) > MAX_REMOVED:
        raise _bad(f"at most {MAX_KEYS} keys and {MAX_REMOVED} removals")
    recs = tuple(_rec_key(k) for k in keys)
    for r in removed:
        _REMOVED(r)
    if len({k.cred for k in recs}) != len(recs):
        raise _bad("a credential twice")
    if obj["iat"] > at + FUTURE_SEC:
        raise SignedObjectError("iat-future", "the record is from the future")
    if not obj["iat"] < obj["exp"] <= obj["iat"] + EXP_MAX:
        raise SignedObjectError("life", "an exp after the iat by at most seven days is needed")
    return Record(obj["anchor"], obj["rp_id"], obj["origin"], obj["iat"], obj["exp"], recs,
                  {r["credential_id"]: r["at"] for r in removed}, seq, signedobj.digest(raw))


# --- what the host holds ----------------------------------------------------------------------

_lock = threading.RLock()
_records: dict[str, Record] = {}          # anchor -> the newest record
_dropped: set[str] = set()                # the anchors whose record was dropped for others (#1538)
# None while `_dropped` had room for all; then the anchors that were safe at every drop beyond it, so
# that any other's record may have been dropped
_spared: frozenset[str] | None = None


def _no_owner() -> str:
    return ""


_owner: Callable[[], str] = _no_owner     # this session's owner anchor, from its attestation record
_login: Callable[[], str] = _no_owner     # the username of this host's own Keycloak login (#1397)
_changes: list[Change] = []               # what `bus_info` reports of the last changes
_resolved: tuple[tuple[Any, ...], trust.State, dict[str, Any]] | None = None
_shown: dict[str, Any] = {}  # what `info` shows of the last resolution, cached or not
_mem_only: dict[tuple[str, str], dict[str, Any]] = {}  # (memory, anchor) -> an entry not written, for this run


def _from_login() -> tuple[str, str] | None:
    """This session's installation: the issuer and client of its running login, None without one."""
    from . import login

    settings = getattr(login.current(), "settings", None)
    issuer, client = getattr(settings, "issuer", ""), getattr(settings, "client_id", "")
    return (issuer, client) if isinstance(issuer, str) and isinstance(client, str) and issuer and client else None


_installation: Callable[[], tuple[str, str] | None] = _from_login


def bind_installation(installation: Callable[[], tuple[str, str] | None]) -> None:
    """Tests' way to name the installation; the server's is its running login (`_from_login`)."""
    global _installation
    _installation = installation


def installation() -> tuple[str, str] | None:
    """This session's installation (issuer, client), None while it is not known."""
    return _installation()


def memory_name() -> str:
    """The entry of this installation's memory (#1330), "" while the installation is not known."""
    got = _installation()
    return keystore.owner_keys_entry(*got) if got else ""


def own_login() -> str:
    """The username of this host's own login, which the attested owner must equal (#1397); "" while not known.
    It says whose the host is, never that an owner is attested: no key and no record counts by it."""
    return _login()


def bind(owner: Callable[[], str], login: Callable[[], str]) -> None:
    """The server's way to the owner's anchor (the attestation record names it) and to the username of
    this host's own Keycloak login, which that anchor must equal (#1397); each "" while not known."""
    global _owner, _login
    _owner, _login = owner, login


def reset() -> None:
    global _resolved, _spared
    with _lock:
        _records.clear()
        _dropped.clear()
        _spared = None
        _changes.clear()
        _mem_only.clear()
        _shown.clear()
        _resolved = None
    from . import everpinned, removedkeys  # the first imports this module

    everpinned.reset()
    removedkeys.reset()


def standing(now: float | None = None, checks: tuple[Callable[[str, float], "Said | None"], ...] | None = None) -> Standing:
    """Whether a key of the owner was ever pinned at this host: `never`, `unsure` or `once` (everpinned.py,
    #1494). Ask it at every use; in doubt it is not `never`. Never raises. `checks`: the mandate's ground
    passes `MANDATE_CHECKS` (#1383). It reads files and waits up to
    0.25 s while a memory's lock is held: a caller on the event loop uses a thread (`asyncio.to_thread`)."""
    from . import everpinned  # it imports this module

    return everpinned.standing(now, checks)


def offer(raw: bytes, anchor: str, seq: int = 0, now: float | None = None) -> Record:
    """A key list record from the carrier, for the anchor its subject names. Only the newest by
    `iat`, then the stream's sequence, is kept; an older one, a replay included, changes nothing.
    A record whose body names another anchor than its subject is refused (SignedObjectError)."""
    rec = parse_record(raw, now, seq)
    if rec.anchor != anchor:
        raise _bad("the body names another anchor than the subject")
    mine = frozenset((_owner(), _login()))
    with _lock:
        held = _records.get(anchor)
        if held is None or (rec.iat, rec.seq) > (held.iat, held.seq):
            if held is None and len(_records) >= HELD_ANCHORS:
                _make_room(mine)
            _records[anchor] = rec
            _dropped.discard(anchor)
    return rec


def _make_room(mine: frozenset[str]) -> None:
    """Drops the oldest record that is not of `mine` (the attested owner and the own login, which must
    be the same person, #1397) and remembers whose it was (RT-6.55 step 5a, #1538). Under `_lock`."""
    global _spared
    oldest = next(a for a in _records if a not in mine)
    del _records[oldest]
    if len(_dropped) < DROPPED_MAX:
        _dropped.add(oldest)
    else:
        _spared = mine if _spared is None else _spared & mine


def _was_dropped(anchor: str) -> bool:
    """Whether the record of `anchor` was dropped, or may have been: more were than are remembered."""
    return anchor in _dropped or (_spared is not None and anchor not in _spared)


def record_of(anchor: str) -> Record | None:
    with _lock:
        return _records.get(anchor)


def _held(owner: str) -> tuple[Record | None, bool]:
    """The owner's record, and whether it is missing only because this host dropped it; read as one."""
    if not owner:
        return None, False
    with _lock:
        rec = _records.get(owner)
        return rec, rec is None and _was_dropped(owner)


def _note(now: int, *said: Change) -> None:
    """Keeps reports for `bus_info`, each with its time (UTC)."""
    at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
    with _lock:
        _changes.extend(Change(f"{at} {c.text}", c.cred) for c in said)
        del _changes[:-CHANGES_KEPT]


def _forget_gone(owners: Mapping[str, Mapping[str, Any]]) -> None:
    """Drops the reports that a key counts once the memory lists it no more, whichever process took the
    removal in (RT-6.55 step 11, #1674). By credential id, never by label; display only."""
    listed = {k["credential_id"] for entry in owners.values() for k in entry["keys"]}
    with _lock:
        _changes[:] = [c for c in _changes if not c.cred or c.cred in listed]


# --- the memory --------------------------------------------------------------------------------

def _mem_key(k: RecKey, now: int) -> dict[str, Any]:
    return {"credential_id": k.cred, "alg": k.alg, "public_key": k.pub, "label": k.label, "seen": now}


def _removal_list(removed: Mapping[str, int], iat: int, now: int) -> list[dict[str, Any]]:
    """The removal notes, no time later than the record's own `iat`. A note younger than a `key-added`
    can live (seven days and a skew) is never pushed out; older ones go oldest first beyond 1024. What
    the memory held and lost is also in `retired`. A list of young notes over its room (`crowded`) is
    kept to STORE_REMOVED and refuses approvals for new keys; nothing else is thrown away."""
    items = sorted(((c, min(at, iat)) for c, at in removed.items()), key=lambda kv: (kv[1], kv[0]))
    old = [kv for kv in items if kv[1] <= now - NOTE_KEEP_SEC]
    young = [kv for kv in items if kv[1] > now - NOTE_KEEP_SEC]
    keep = young + old[max(0, len(items) - MAX_REMOVED):] if len(items) > MAX_REMOVED else items
    keep = sorted(keep, key=lambda kv: (kv[1], kv[0]))[-STORE_REMOVED:]
    return [{"credential_id": c, "at": at} for c, at in keep]


def crowded(entry: Mapping[str, Any], now: int) -> bool:
    """Whether the memory's lists have no room for another key's history: 1024 young removal notes or
    1024 retired keys. Then a new key counts for following only, whatever its `key-added` says."""
    young = sum(1 for r in entry["removed"] if r["at"] > now - NOTE_KEEP_SEC)
    return young >= MAX_REMOVED or len(entry["retired"]) >= RETIRED_MAX


def _gone(entry: Mapping[str, Any]) -> set[str]:
    """The credential ids that never count for approvals again: the notes and the retired."""
    return {r["credential_id"] for r in entry["removed"]} | set(entry["retired"])


def first_use(rec: Record, now: int) -> dict[str, Any]:
    """The entry a first use writes: the record's keys as they are (those it also lists as removed
    excepted), their credential ids in `first_keys`, and its removals."""
    keys = [k for k in rec.keys if k.cred not in rec.removed]
    return {"rp_id": rec.rp, "origin": rec.origin, "first_seen": now, "first_keys": [k.cred for k in keys],
            "keys": [_mem_key(k, now) for k in keys], "removed": _removal_list(rec.removed, rec.iat, now),
            "retired": [], "newest_iat": min(rec.iat, now), "newest_seq": rec.seq}


def _approval_dicts(entry: Mapping[str, Any]) -> list[dict[str, str]]:
    """The memory's keys that count for approvals, in the pin's form."""
    gone = _gone(entry)
    first = set(entry["first_keys"])
    return [{"cred": k["credential_id"], "pub": k["public_key"], "alg": k["alg"], "label": k["label"]}
            for k in entry["keys"]
            if k["credential_id"] not in gone and (k["credential_id"] in first or "approvals_since" in k)]


def _chain_ok(entry: Mapping[str, Any], anchor: str, k: RecKey, now: int) -> bool:
    """Whether the `key-added` the record carries for `k` verifies: signed by a key that counts for
    approvals in the memory now and by `k` itself, for the same key (RT-6.52 steps 1 to 5)."""
    if not k.key_added:
        return False
    signers = _approval_dicts(entry)
    if not signers:
        return False
    try:
        c = pinning.parse_envelope(signedobj.unb64u(k.key_added))
        pin = trust.Pin(anchor, "", tuple(signers), now + 3600, int(entry["first_seen"]))
        state = trust.State(True, (pin,), entry["rp_id"], entry["origin"])
        pending = pinning.key_added(c, pinning.Host(state, now))
    except SignedObjectError:
        return False
    return c.obj["signer"] == anchor and pending.key["cred"] == k.cred and pending.key["pub"] == k.pub \
        and pending.key["alg"] == k.alg


def _drop(entry: dict[str, Any], cred: str, removed: dict[str, int], at: int) -> None:
    if (any(k["credential_id"] == cred for k in entry["keys"]) or cred in entry["first_keys"]) \
            and cred not in entry["retired"] and len(entry["retired"]) < RETIRED_MAX:
        entry["retired"].append(cred)  # held, then lost: no approvals again, whatever is pushed out later
    entry["keys"] = [k for k in entry["keys"] if k["credential_id"] != cred]
    entry["first_keys"] = [c for c in entry["first_keys"] if c != cred]
    removed[cred] = max(removed.get(cred, 0), at)


def merge(entry: Mapping[str, Any], rec: Record, now: int) -> tuple[dict[str, Any], list[Change]]:
    """The memory's entry with a newer record taken in, and what to report. Pure: a record that is
    not newer than `newest_iat`, or names another relying party or origin, changes nothing."""
    out = copy.deepcopy(dict(entry))
    if (rec.rp, rec.origin) != (out["rp_id"], out["origin"]) or (rec.iat, rec.seq) <= (out["newest_iat"], out["newest_seq"]):
        return out, []
    said: list[Change] = []
    removed = {r["credential_id"]: r["at"] for r in out["removed"]}
    listed = {k.cred: k for k in rec.keys}
    for cred, at in rec.removed.items():
        if any(k["credential_id"] == cred for k in out["keys"]):
            said.append(Change(f"removed on the server: {cred[:8]}"))
        _drop(out, cred, removed, at)
    for k in list(out["keys"]):
        if k["credential_id"] not in listed:
            said.append(Change(f"dropped by the server: {k['label']} ({k['credential_id'][:8]})"))
            _drop(out, k["credential_id"], removed, rec.iat)
    have = {k["credential_id"]: k for k in out["keys"]}
    for k in rec.keys:
        said += _take(out, have, removed, rec, k, now)
    out["removed"] = _removal_list(removed, rec.iat, now)
    out["newest_iat"] = min(rec.iat, now)
    out["newest_seq"] = rec.seq
    return out, said


def _take(out: dict[str, Any], have: dict[str, dict[str, Any]], removed: dict[str, int], rec: Record,
          k: RecKey, now: int) -> list[Change]:
    if k.cred in rec.removed:
        return []
    if k.cred in have:
        mem = have[k.cred]
        if (mem["public_key"], mem["alg"]) != (k.pub, k.alg):
            return [Change(f"a key changed under its credential id: {k.label} ({k.cred[:8]}) counts nothing new")]
        mem["label"] = k.label
        return []
    key = _mem_key(k, now)
    if k.cred in removed or k.cred in out["retired"]:  # the server lists a removed id again: following only, never approvals
        out["keys"].append(key)
        return [Change(f"listed again after its removal: {k.label} ({k.cred[:8]}): counts for following, "
                       "never for approvals", k.cred)]
    waits = ""
    if crowded(out, now):
        waits = ", the memory's lists of removed keys are full: no approvals for new keys until they have room"
    elif _chain_ok(out, rec.anchor, k, now):
        key["approvals_since"] = now
    else:
        waits = ", waiting for a signed key-added before it counts for approvals"
    out["keys"].append(key)
    return [Change(f"new on the server: {k.label} ({k.cred[:8]}): counts for following{waits}", k.cred)]


# --- the memory file ---------------------------------------------------------------------------

_ENTRY: dict[str, _Check] = {
    "rp_id": signedobj._str(253), "origin": signedobj._str(256), "first_seen": signedobj._int(),
    "first_keys": signedobj._list(_CRED, 0, MAX_KEYS), "removed": signedobj._list(_REMOVED, 0, STORE_REMOVED),
    "newest_iat": signedobj._int(), "newest_seq": signedobj._int(), "retired": signedobj._list(_CRED, 0, RETIRED_MAX),
    "keys": signedobj._list(lambda v: _mem_check(v), 0, MAX_KEYS),
}


def _mem_check(v: Any) -> None:
    if not isinstance(v, dict):
        raise _bad("a key of the memory is no object")
    plain = {k: x for k, x in v.items() if k not in ("seen", "approvals_since")}
    signedobj._fit(plain, {"credential_id": _CRED, "alg": _KEY["alg"], "public_key": _KEY["public_key"],
                           "label": _KEY["label"]})
    signedobj._int()(v.get("seen", 0))
    if "approvals_since" in v:
        signedobj._int()(v["approvals_since"])


def _store() -> keystore.HostFile:
    return keystore.HostFile(keystore.store_directory())


def load_memory(store: keystore.HostFile | None = None, name: str = ENTRY) -> dict[str, dict[str, Any]]:
    """The memory's entries by anchor, {} when there is no file; keystore.KeyStoreError for a
    file that is refused (a link, another user's, too open) and ValueError for one that does not
    decode: then nothing counts, never a first use."""
    text = (store or _store()).load(name, limit=MEMORY_MAX)
    if text is None:
        return {}
    try:
        doc = signedobj.loads(text.encode("utf-8"), MEMORY_MAX)
        if not isinstance(doc, dict) or set(doc) != {"form", "owners"} or doc["form"] != FORM \
                or not isinstance(doc["owners"], dict) or len(doc["owners"]) > MAX_ANCHORS:
            raise _bad("not a memory of form 1")
        for anchor, entry in doc["owners"].items():
            signedobj._str(128)(anchor)
            signedobj._fit(entry, _ENTRY)
    except SignedObjectError as exc:
        raise ValueError(f"{name} does not decode ({exc})") from None
    return dict(doc["owners"])


def save_memory(owners: Mapping[str, Mapping[str, Any]], store: keystore.HostFile | None = None,
                name: str = ENTRY) -> None:
    """Writes the memory after the same checks that read it: a memory that would break its own schema
    is never written (SignedObjectError), the file stays as it was."""
    for entry in owners.values():
        signedobj._fit(entry, _ENTRY)
    (store or _store()).save(name, signedobj.canonical({"form": FORM, "owners": dict(owners)}).decode("utf-8"))


# --- what counts -------------------------------------------------------------------------------

def _pin_state(anchor: str, keys: list[dict[str, str]], approves: frozenset[str], rec: Record, since: int,
               **kw: Any) -> trust.State:
    if not keys:  # a pin with no key trusts nobody, whatever its term
        return _closed("no key of the owner counts now (the key list is empty, or none of its keys is both "
                       "remembered or pinned here and listed)", **kw)
    pin = trust.Pin(anchor, "", tuple(keys), rec.exp, since, approves)
    return trust.State(True, (pin,), rec.rp, rec.origin, **kw)


def _closed(why: str, **kw: Any) -> trust.State:
    return trust.State(True, (), problem=why, **kw)


class LockError(OSError):
    """The memory's lock cannot be taken: nothing counts meanwhile (fail closed)."""


class LockHeld(LockError):
    """Another process holds it: a doubt that passes (`trust.State.unread`)."""


@contextlib.contextmanager
def _file_lock(name: str = ENTRY) -> Iterator[None]:
    """An exclusive lock for the memory's read-change-write, so that two servers of one user never
    write over each other. Taken without blocking and tried again for LOCK_SEC; a lock file that is a
    link, cannot be opened or stays held leaves nothing counting (LockError), never the code without one."""
    fd = -1
    try:
        folder = keystore.store_directory()
        os.makedirs(folder, mode=0o700, exist_ok=True)
        fd = os.open(folder / (name + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        end = time.monotonic() + LOCK_SEC
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    raise LockHeld("the lock of the memory of the owner's keys is held by another process") from None
                time.sleep(0.05)
    except LockError:
        os.close(fd)
        raise
    except OSError as exc:
        if fd >= 0:
            os.close(fd)
        raise LockError(f"the lock of the memory of the owner's keys cannot be opened ({exc.strerror or 'error'})") from None
    try:
        yield
    finally:
        os.close(fd)


def from_memory(owner: str, rec: Record | None, now: int) -> tuple[trust.State | None, dict[str, Any]]:
    """The state this installation's memory and the record make for `owner`, with what `bus_info`
    shows. None (names, as before) while there is neither an entry nor a record for this `owner`:
    they have registered no key. Other owners' entries do not change that (`elsewhere` counts them),
    so `owner` must have been checked against the host's own login first (`_owner_unsure`, #1397). A
    record without a key and no entry is a person who removed every key: nothing counts. The
    memory is written when a record is taken in; each installation keeps its own (#1330), and the one
    shared before 0.131.0 is only read (`_legacy`)."""
    info: dict[str, Any] = {"source": "memory"}
    name = memory_name()
    if not name:
        if rec is None and not _remembers():
            return None, info
        why = "this session's installation is not known yet (no running login): nothing counts"
        return _closed(why), {**info, "problem": why, "transient": True}
    try:
        with _file_lock(name):
            return _locked_memory(name, owner, rec, now, info)
    except LockError as exc:
        return (_closed(f"{exc}: nothing counts", unread=isinstance(exc, LockHeld)),
                {**info, "problem": str(exc), "transient": True})


def _locked_memory(name: str, owner: str, rec: Record | None, now: int,
                   info: dict[str, Any]) -> tuple[trust.State | None, dict[str, Any]]:
    try:
        owners = {**load_memory(name=name), **{a: e for (n, a), e in _mem_only.items() if n == name}}
    except (keystore.KeyStoreError, ValueError, OSError) as exc:
        return _closed(f"the memory of the owner's keys is refused: {exc}"), {**info, "problem": str(exc)}
    entry, merges = owners.get(owner), True
    if entry is None:
        entry, merges, early = _start(name, owners, owner, rec, now, info)
        if early is not None:
            return early
    if merges and _news_for(rec, entry):
        entry, said = merge(entry, rec, now)
        _note(now, *said)
        owners[owner] = entry
        _persist(name, owners, owner, now)
    _forget_gone(owners)
    return _counting(name, owner, entry, rec, now, info)


def _news_for(rec: Record | None, entry: Mapping[str, Any]) -> TypeGuard[Record]:
    """Whether `rec` is of the entry's relying party and origin and newer than what it holds."""
    if rec is None or (rec.rp, rec.origin) != (entry["rp_id"], entry["origin"]):
        return False
    return (rec.iat, rec.seq) > (entry["newest_iat"], entry["newest_seq"])


Result = tuple[trust.State | None, dict[str, Any]]


def _full(name: str, info: dict[str, Any]) -> Result:
    """A memory that holds MAX_ANCHORS owners takes no more, by first use or takeover."""
    return _closed(f"the memory holds eight owners: delete {name} to start it anew"), info


def _start(name: str, owners: dict[str, dict[str, Any]], owner: str, rec: Record | None, now: int,
           info: dict[str, Any]) -> tuple[dict[str, Any], bool, Result | None]:
    """An owner this installation's memory has no entry for: an entry taken over (`ownertakeover`:
    another installation's for the record's console, else the shared one of hosts before 0.131.0),
    which a newer record then merges into, else a first use from the record, which it does not; or
    the result to give at once (closed, or names)."""
    taken = ownertakeover.take(name, owner, rec)
    if taken.why is not None:
        why = taken.why
        return {}, False, (_closed(why, unread=taken.held),
                           {**info, "problem": why, **({"transient": True} if taken.again else {})})
    if taken.entry is not None:
        if len(owners) >= MAX_ANCHORS:
            return {}, False, _full(name, info)
        owners[owner] = taken.entry
        _note(now, Change(taken.said))
        _persist(name, owners, owner, now)
        return taken.entry, True, None
    if rec is None:
        return {}, False, ((None, info) if not owners else (None, {**info, "elsewhere": len(owners)}))
    if not [k for k in rec.keys if k.cred not in rec.removed]:
        why = "the owner's key list is empty: nothing counts until the person registers a key"
        return {}, False, (_closed(why), {**info, "problem": why})
    if len(owners) >= MAX_ANCHORS:
        return {}, False, _full(name, info)
    entry = first_use(rec, now)
    beside = f"; {len(owners)} other owner(s) remembered here stay as they are" if owners else ""
    _note(now, Change(f"first use: the owner's {len(entry['keys'])} key(s) from the server's list are remembered{beside}"))
    owners[owner] = entry
    _persist(name, owners, owner, now)
    return entry, False, None


def is_memory(name: str) -> bool:
    """Whether a file of the login store is a memory by its name: the shared one or an installation's."""
    return name == ENTRY or (name.startswith(OWN_PREFIX) and not name.endswith(".lock"))


def memory_files() -> list[str]:
    """The names of the memories in the login store: the shared one and each installation's."""
    try:
        names = os.listdir(keystore.store_directory())
    except OSError:
        return []
    return sorted(filter(is_memory, names))


def _persist(name: str, owners: dict[str, dict[str, Any]], owner: str, now: int) -> None:
    try:
        save_memory(owners, name=name)
        _mem_only.pop((name, owner), None)
    except (keystore.KeyStoreError, OSError, SignedObjectError) as exc:
        _mem_only[(name, owner)] = owners[owner]
        _note(now, Change(f"the memory could not be written ({exc}): kept for this run only"))


def _with_warning(shown: dict[str, Any], entry: Mapping[str, Any], now: int, name: str = ENTRY) -> dict[str, Any]:
    """`shown` with the standing warning while the memory's lists are full (RT-6.55 step 7)."""
    if crowded(entry, now):
        shown["warning"] = ("the memory's lists of removed keys are full: new keys count for following only, "
                            f"and stay so until the file {name} is deleted; deleting it trusts the current "
                            "record as a first use (RT-6.55 step 7)")
    return shown


def _counting(name: str, owner: str, entry: dict[str, Any], rec: Record | None, now: int,
              info: dict[str, Any]) -> tuple[trust.State, dict[str, Any]]:
    if rec is None:
        why = (f"no record read yet: the owner's key list of this installation (console {entry['origin']}) is not "
               "read yet, so nothing counts; it comes with the login service's record once the session is on the bus")
        return _closed("the owner's key list is not read yet: nothing counts", unread=True), {**info, "problem": why}
    if (rec.rp, rec.origin) != (entry["rp_id"], entry["origin"]):
        why = ("the record names another relying party id or origin than the memory's: nothing counts; if the "
               f"console moved on purpose, delete the file {name} in the login store to start the memory anew")
        return _closed(why), {**info, "problem": why}
    mem = {k["credential_id"]: k for k in entry["keys"]}
    following = [k for k in rec.keys if k.cred in mem and (mem[k.cred]["public_key"], mem[k.cred]["alg"]) == (k.pub, k.alg)]
    ok = {k["cred"] for k in _approval_dicts(entry)}
    state = _pin_state(owner, [k.as_key() for k in following], frozenset(c for c in (k.cred for k in following) if c in ok),
                       rec, int(entry["first_seen"]))
    shown = {**info, "keys": [k.label for k in following],
             "approvals": sorted(c[:8] for c in ok & {k.cred for k in following})}
    return state, _with_warning(shown, entry, now, name)


def from_pin(pin: ownerpin.OwnerPin, owner: str, rec: Record | None, source: str) -> tuple[trust.State, dict[str, Any]]:
    """The fixed pin's keys that the record also lists. Nothing counts when the pin's anchor is not
    the owner's, no record is read, or the record names another relying party id or origin."""
    info: dict[str, Any] = {"source": "pin", "via": source}
    unread = rec is None and pin.anchor == owner == _login()
    if pin.anchor != owner:
        why = "the pin's anchor is not this session's owner"
    elif rec is None:
        why = "the owner's key list is not read yet"
    elif (rec.rp, rec.origin) != (pin.rp, pin.origin):
        why = "the record names another relying party id or origin than the pin"
    else:
        return _intersect(pin, rec, info)
    return _closed(f"{why}: nothing counts", unread=unread), {**info, "problem": why}


def _intersect(pin: ownerpin.OwnerPin, rec: Record, info: dict[str, Any]) -> tuple[trust.State, dict[str, Any]]:
    mine = set(pin.keys)
    gone = set(rec.removed)
    counted = []
    for k in rec.keys:
        form = ownerpin.shortest(signedobj.unb64u(k.pub), k.alg)
        if form is not None and (k.alg, form) in mine and k.cred not in gone:
            counted.append(k)
    since = rec.iat
    state = _pin_state(pin.anchor, [k.as_key() for k in counted], frozenset(k.cred for k in counted), rec, since)
    return state, {**info, "keys": [k.label for k in counted],
                   "unpinned": [k.label for k in rec.keys if k not in counted]}


# --- the one question trust.load asks ---------------------------------------------------------

DROPPED = (f"the owner's key list may have been dropped: this host holds the lists of {HELD_ANCHORS} people and more "
           "came before it knew its owner, so nothing counts until the owner's comes again; the login service "
           "writes it at this session's next credential, within 15 minutes; if this stays, restart the session")


RAN_OUT = ("the owner's key list record has run out and no newer one came: nothing counts until it does; the login "
           "service writes it at this session's next credential")


def overlay(file_state: trust.State, now: float | None = None) -> trust.State:
    """The host's pin state: the environment's fixed pin first, then the memory; `file_state`
    (`trust.UNPINNED`) otherwise. From 0.130.0 no `trust.json` is read (ADR-038 point 4).
    Cached while nothing it reads changed."""
    global _resolved
    at = int(time.time() if now is None else now)
    owner, login = _owner(), _login()
    got = ownerpin.given()
    rec, dropped = _held(owner)
    ran_out = rec is not None and at >= rec.exp
    key = (id(file_state), owner, login, rec.digest if rec else "", dropped, got.source, got.problem,
           got.pin, memory_name(), _memory_sig(), at // 60 if rec is None else 0, ran_out)
    with _lock:
        if _resolved is not None and _resolved[0] == key:
            return _resolved[1]
        state, info = _resolve(file_state, (owner, login), rec, got, at)
        if dropped and not state.pinned:  # not "no key list": it is not known (#1538)
            state, info = _closed(DROPPED, unread=owner == login), {**info, "source": "memory", "problem": DROPPED}
        elif ran_out and state.pins:  # not "no key list" either: one this host no longer has (#1635)
            state, info = _closed(RAN_OUT, unread=owner == login), {**info, "problem": RAN_OUT}
        _resolved = None if info.pop("transient", False) else (key, state, info)  # a failed lock is tried again
        _shown.clear()
        _shown.update(info)
        return state


def _memory_sig() -> tuple[Any, ...]:
    """Every memory in the store (the shared one and each installation's, #1330), by name and stat:
    another installation's takeover changes what counts here too."""
    out = []
    folder = keystore.store_directory()
    for name in memory_files():
        try:
            st = (folder / name).stat()
        except OSError:
            continue
        out.append((name, st.st_ino, st.st_size, st.st_mtime_ns))
    return tuple(out)


def _remembers() -> bool:
    """Whether this host remembers any owner's keys: a memory in the store, or an entry that could not
    be written and is kept for this run."""
    return bool(_memory_sig() or _mem_only)


def _owner_unsure(owner: str, login: str, rec: Record | None) -> str:
    """Why it is not sure that the attested owner is the person of this host's own login (#1397); "" when
    it is, or when no key is remembered or listed that this could judge wrongly. Compared by the anchor,
    byte for byte, never by the name the attestation writes beside it."""
    if owner and login:
        return "" if owner == login else (
            f"the login service attests {owner} as this session's owner, but this host's own login is {login}: "
            "nothing counts, whatever keys either has; a login service that works never does this, so tell "
            "whoever runs it")
    if not owner:  # no attestation yet or it ran out: with a memory that is no names
        return "the session's owner is not known now: nothing counts until its attestation is read" if _remembers() else ""
    if rec is not None or _remembers():
        return (f"the username of this host's own login is not known now, so whether it is the attested owner {owner} "
                "is open: nothing counts until it is")
    return ""


def _resolve(file_state: trust.State, who: tuple[str, str], rec: Record | None, got: ownerpin.Given,
             now: int) -> tuple[trust.State, dict[str, Any]]:
    """`who`: the attested owner's anchor and the username of the host's own login."""
    owner, login = who
    if got.problem:
        return _closed(f"the fixed pin ({got.source}) cannot be used: {got.problem}"), {"source": "pin", "problem": got.problem}
    if got.pin is not None:
        if not owner:
            why = "the fixed pin cannot be checked: this session's owner is not known yet"
            return _closed(why, unread=True), {"source": "pin"}
        return from_pin(got.pin, owner, rec, got.source)
    if why := _owner_unsure(owner, login, rec):
        named = {"attested_owner": owner, "own_login": login} if owner and login else {}
        return _closed(why, unread=not owner), {"source": "memory", "problem": why, **named}
    if not owner:
        return file_state, {}
    state, info = from_memory(owner, rec, now)
    return (state if state is not None else file_state), info


def info(now: float | None = None) -> dict[str, Any]:
    """What `bus_info.trust.keys` shows: where the keys come from, which count (by label and the
    start of the credential id), which were removed and what ended with them (removedkeys.py), what
    changed lately, the record's age. Never a key's bytes."""
    from . import removedkeys

    at = int(time.time() if now is None else now)
    with _lock:
        shown = dict(_shown)
        owner = _owner()
        rec = _records.get(owner) if owner else None
        out = {**shown, **({"changes": [c.text for c in _changes]} if _changes else {})}
    if rec is not None:
        if rec.removed:
            out["removed"] = removedkeys.shown(owner, rec.removed)
        out["record_age_sec"] = max(0, at - rec.iat)
        if at - rec.iat > STALE_SEC:
            out["warning"] = "the newest key list record is over two days old: the login service may not be writing it"
        if at >= rec.exp:
            out["warning"] = "the newest key list record has run out: nothing counts until a new one arrives"
    return _with_others(out, rec)


def _with_others(out: dict[str, Any], rec: Record | None) -> dict[str, Any]:
    """`out` naming the other consoles this computer knows passkeys from (#1400), display only."""
    from . import knownconsoles  # it imports this module

    if other := knownconsoles.others(knownconsoles.console(), rec.origin if rec else ""):
        out["other_consoles"] = other
    return out
