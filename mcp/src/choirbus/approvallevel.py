"""Which approvals need a signature at this host: the person's signed setting (RT-6.52 step 12; ADR-025's
amendment of 2026-12-23, "Signed approvals"; #1379).

It says which level holds; what a level loosens is `approvalclass.py`'s and `waiver.py`'s (RT-6.11 step 12),
which ask it as an ask goes out and again as its answer comes. `bus_info` shows it and the
agent's presence states it (`stated`, step 13).

The setting is one record per person, kind `chat-approvals` (signedobj.py), on the trust carrier beside the
follow records. `offer` takes what the carrier brings, `current` is the one question a caller asks. It
takes no home, no record and no key, so no caller can ask it about the wrong one: the home is the one
the login service attests for this session (`bind`), the signer this host's pinned owner. **In doubt it is
`all`,** every approval needs a signature, with the reason in words.

**An older record never comes back.** The host's login store holds, per installation and owner, the
highest `iat` this host saw signed and that record's digest (`Mark`). The newest record the carrier
delivered counts only when it is exactly that one, so a carrier that holds the newest back and offers an
older, looser one gets `all`, after a restart too. A host without an entry writes one with the present
time: what was signed before does not count until the person signs once more. The agent can write that
file; with it alone it loosens nothing, since the record must also be the newest the carrier delivered.

Every use judges the kept records again by the pins as they are then, so a key removed since ends what it
signed, and a record that came before the owner's key list was read counts once it is. All of it runs in a
thread (`current`) or in the carrier's own (`offer`): the store's lock is never waited for on the loop.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from . import follow, keystore, ownerkeys, pinning, signedobj, trust
from .signedobj import SignedObjectError

log = logging.getLogger(__name__)

KIND = "chat-approvals"
ALL = signedobj.APPROVAL_LEVELS[0]
UNREADABLE = "unreadable"  # Checked.kind of a record that claims KIND and that this release cannot read
KEPT_MAX = 8       # records kept of one person: the owner's own before others, then the highest `iat`
PEOPLE_MAX = 32    # people kept while the owner's keys are not read yet; after that the owner alone
FORM = 1
LOCK_SEC = 1.0     # how long `current` waits, in its thread, for another session's lock of the entry
LOCK_POLL_SEC = 0.02
STATED_SEC = 5.0   # how long a presence waits for `current`; past it the level is stated as `all`
ASKS_SEC = 1.0     # and for the open asks beside it; past it none is stated
ASKS_MAX = 16      # the most of them a presence states, the newest
# What a record this release cannot read must still say in the known form: who signed it and when.
_SIGNED = {k: signedobj.SCHEMAS[KIND][k] for k in ("signer", "signer_key", "iat")}


@dataclass(frozen=True)
class Level:
    """What holds now for this session's home. `level` is one of signedobj.APPROVAL_LEVELS, `all` in
    doubt; `why` says why it is `all`, "" otherwise; `act`: a person can do something about it. `until`
    and `iat` (the record's running number) are those of the record in force, 0 without one. `signed` is
    the highest number this host knows the owner signed, in force or not, 0 for none: to show, never to
    decide by."""

    level: str = ALL
    why: str = ""
    act: bool = False
    home: str = ""
    until: int = 0
    iat: int = 0
    signed: int = 0


# The post ids of the open asks that need no signature at a level, oldest first (waiver.open_asks).
OpenAsks = Callable[[Level], list[str]]


@dataclass(frozen=True)
class Mark:
    """The login store's entry: the highest `iat` seen signed, and that record's digest; "" when no record
    of that second counts (the first entry of a host, or two records signed in one second)."""

    iat: int
    digest: str


class _Doubt(Exception):
    """The login store cannot say, or cannot keep, what was seen: `all`."""


def _no_home() -> str:
    return ""


_home: Callable[[], str] = _no_home
_lock = threading.Lock()
_kept: dict[str, dict[str, pinning.Checked]] = {}  # anchor -> digest -> a record from that person's own subject
_dropped = -1  # the highest `iat` of a record that went before the pins could say whose it was (_drop, _missed)
_known: tuple[str, int] = ("", 0)  # the owner and the highest `iat` known as signed by them (Level.signed)


def bind(home: Callable[[], str]) -> None:
    """The server's way to the home the login service attests for this session, "" while it attests none
    or the connection is lost (NatsBus._level_home)."""
    global _home
    _home = home


def reset() -> None:
    """Forget what the carrier brought and the bound home (tests; a server that starts anew has neither)."""
    global _home, _dropped, _known
    _home = _no_home
    with _lock:
        _kept.clear()
        _dropped = -1
        _known = ("", 0)


# --- what the carrier brings --------------------------------------------------------------------

def offer(raw: bytes, *, sender: str = "", now: float | None = None) -> bool:
    """An envelope from the carrier. True when it is a `chat-approvals` record, kept or not. `sender` is the
    anchor the carrier's subject names, the NATS server's word on who published: a record that names
    another signer is not kept. Never raises and waits for no lock: `current` stores what this could not."""
    c = _parse(raw)
    if c is None:
        return False
    at = int(time.time() if now is None else now)
    try:
        if _keep(c, sender, at):
            _look(now, 0.0)
    except Exception as exc:  # noqa: BLE001 — the carrier's other records go on; `current` judges again
        _missed(c, at)
        log.info("signed approvals: a record was not judged as it came: %s", type(exc).__name__)
    return True


def _parse(raw: bytes) -> pinning.Checked | None:
    """The envelope's `chat-approvals` record; one that this release cannot read as UNREADABLE, since it may
    be the newest; None for anything else."""
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return _unreadable(raw)
    return c if c.kind == KIND else None


def _unreadable(raw: bytes) -> pinning.Checked | None:
    """An envelope that claims KIND but breaks its schema (a later release's form), with only the fields that
    say who signed it and when, and its signature: whether the owner did is judged as for any other."""
    try:
        env = signedobj.loads(raw)
        body = signedobj.unb64u(env["object"])
        obj = signedobj.loads(body)
        if obj["kind"] != KIND:
            return None
        named = {k: obj[k] for k in _SIGNED}
        signedobj._fit(named, _SIGNED)
        return pinning.Checked(UNREADABLE, named, body, {"assertion": env["proofs"]["assertion"]})
    except (SignedObjectError, KeyError, TypeError, IndexError):
        return None


def _keep(c: pinning.Checked, sender: str, now: int) -> bool:
    """Kept in memory, bounded: from the signer's own subject, and only the owner's once the pins name them."""
    if not sender or c.obj["signer"] != sender:
        return False
    state = trust.load()
    owner = _owner(state)
    if not (sender == owner if owner else state.pinned):
        return False
    with _lock:
        _make_room(owner, sender)
        mine = _kept.setdefault(sender, {})
        mine[c.digest] = c
        if len(mine) > KEPT_MAX:
            _drop(mine, state, now)
        return c.digest in mine


def _drop(mine: dict[str, pinning.Checked], state: trust.State, now: int) -> None:
    """One record goes: one the owner's keys did not sign before one they did, then the oldest. So forged
    ones with high numbers push out no withdrawal before it is stored. One that did not verify may still
    be the owner's (the key list is not read yet, or a key just added does not stand in it): nothing older
    than it counts then (`_judge`), whether the owner's keys are read or not. So a forged one that has to
    go does the same: whoever holds only the owner's console login can bring this host to `all` until the
    owner signs anew or the server starts again, never to a looser level. One of the future does not count
    here: it could not hold, and it would keep what the owner signs now from counting."""
    global _dropped
    gone = min(mine, key=lambda d: (_signed(mine[d], state, now), int(mine[d].obj["iat"])))
    iat = int(mine[gone].obj["iat"])
    if iat <= now + signedobj.SKEW_SEC and not _signed(mine[gone], state, now):
        _dropped = max(_dropped, iat)
    del mine[gone]


def _missed(c: pinning.Checked, now: int) -> None:
    """A record that came while the pins could not be read is not kept, and it may be the owner's withdrawal:
    nothing older than it counts then, as for one that had to go (_drop), until it comes again, a newer one
    is signed or the server starts anew. Not one of the future; one from another's subject never gets here
    (_keep refuses it before it reads the pins)."""
    global _dropped
    iat = int(c.obj["iat"])
    if iat <= now + signedobj.SKEW_SEC:
        with _lock:
            _dropped = max(_dropped, iat)


def _signed(c: pinning.Checked, state: trust.State, now: int) -> bool:
    """Whether a key of this host's owner that counts for approvals signed it, by the pins as they are now."""
    try:
        pinning.chat_approvals(c, pinning.Host(state, now))
    except SignedObjectError:
        return False
    return True


def _make_room(owner: str, sender: str) -> None:
    """With the owner known only theirs stay; before that at most PEOPLE_MAX people's, the first goes."""
    if owner:
        for other in [a for a in _kept if a != owner]:
            del _kept[other]
    elif sender not in _kept and len(_kept) >= PEOPLE_MAX:
        del _kept[next(iter(_kept))]


def _owner(state: trust.State) -> str:
    """The pinned owner's anchor, "" while the pins cannot be used."""
    return state.pins[0].anchor if state.pinned and not state.problem and state.pins else ""


def _newest(state: trust.State, now: int) -> list[pinning.Checked]:
    """The kept record with the highest `iat` that a key of the owner that counts for approvals signed, by the
    pins as they are now; more than one only when they were signed in the same second."""
    with _lock:
        mine = sorted(_kept.get(_owner(state), {}).values(), key=lambda c: int(c.obj["iat"]), reverse=True)
    top: list[pinning.Checked] = []
    for c in mine:
        if top and c.obj["iat"] < top[0].obj["iat"]:
            break
        if _signed(c, state, now):  # else not the owner's word: the owner's own record stays in force
            top.append(c)
    return top


# --- the login store ------------------------------------------------------------------------------

def _entry(owner: str) -> str:
    got = ownerkeys.installation()
    if got is None:
        raise _Doubt("this session's installation is not known yet (no running login)")
    return keystore.chat_approvals_entry(*got, owner)


def _next(held: Mark | None, seen: Mark | None, now: int) -> Mark:
    """What the entry says after `seen`: the higher `iat` wins whatever its level; of two records of one
    second neither counts (which is the looser one differs by home); without an entry nothing known counts."""
    if held is None:
        return Mark(max(now, seen.iat if seen else 0), "")
    if seen is None or seen.iat < held.iat:
        return held
    if seen.iat > held.iat:
        return seen
    return held if seen.digest == held.digest else Mark(held.iat, "")


def _remember(owner: str, seen: Mark | None, now: int, wait: float) -> Mark:
    """The entry with `seen` taken in, read and written under its lock; _Doubt when it cannot be."""
    name = _entry(owner)
    store = keystore.HostFile(keystore.store_directory())
    try:
        handle = _take_lock(store, name, wait)
        try:
            held = _load(store, name)
            mark = _next(held, seen, now)
            if mark != held:
                store.save(name, signedobj.canonical({"form": FORM, "iat": mark.iat, "digest": mark.digest}).decode())
                log.info("signed approvals: the login store's entry is now %d", mark.iat)
            return mark
        finally:
            store.unlock(handle)
    except OSError as exc:
        raise _Doubt(f"the entry {name} of the login store cannot be used ({exc.strerror or 'error'})") from None
    except (keystore.KeyStoreError, ValueError) as exc:
        raise _Doubt(f"the entry {name} of the login store cannot be used ({exc})") from None


def _take_lock(store: keystore.HostFile, name: str, wait: float) -> object:
    end = time.monotonic() + wait
    while (handle := store.try_lock(name)) is None:
        if time.monotonic() >= end:
            raise _Doubt(f"another process holds the lock of {name} in the login store")
        time.sleep(LOCK_POLL_SEC)
    return handle


def _digest_or_none(v: Any) -> None:
    if v != "":
        signedobj._hex64(v)


_STORED = {"form": signedobj._int(FORM, FORM), "iat": signedobj._int(), "digest": _digest_or_none}


def _load(store: keystore.HostFile, name: str) -> Mark | None:
    """The entry, None when there is none; ValueError (SignedObjectError) for one of another form."""
    text = store.load(name)
    if text is None:
        return None
    doc = signedobj.loads(text.encode())
    signedobj._obj(_STORED)(doc)
    return Mark(doc["iat"], doc["digest"])


# --- the one question -----------------------------------------------------------------------------

async def current(now: float | None = None) -> Level:
    """The level that holds now for this session's attested home (Level). Ask again for every decision:
    it judges the time, the pins, the carrier and the login store anew. Never raises."""
    return await asyncio.to_thread(_look, now, LOCK_SEC)


def _look(now: float | None, wait: float) -> Level:
    at = int(time.time() if now is None else now)
    try:
        got = _judge(trust.load(), at, wait)
    except _Doubt as exc:
        got = Level(why=str(exc), act=True)
    except Exception as exc:  # noqa: BLE001 — in doubt every approval needs a signature
        log.warning("signed approvals: not judged, so every approval needs a signature: %s", type(exc).__name__)
        got = Level(why=f"it could not be judged ({type(exc).__name__})")
    return replace(got, signed=_known[1])


def _know(owner: str, iat: int) -> None:
    """A number the owner signed. It only rises, and stays while the pins or the login store are in doubt;
    another owner starts anew."""
    global _known
    with _lock:
        _known = (owner, max(iat, _known[1] if _known[0] == owner else 0))


def _judge(state: trust.State, now: int, wait: float) -> Level:
    owner = _owner(state)
    if not owner:
        return Level(why=f"the owner's keys cannot be used: {state.problem or 'this host pins none'}")
    home = _home()
    not_now = _not_now(home)  # before the records are read: what ends the replay meanwhile is not among them
    top = _newest(state, now)
    _know(owner, top[0].obj["iat"] if top else 0)
    ahead = bool(top) and top[0].obj["iat"] > now + signedobj.SKEW_SEC
    seen = None if ahead else _mark(top)
    mark = _remember(owner, seen, now, wait)  # without a home or a record too: a new host's entry starts now
    _know(owner, mark.iat if mark.digest else 0)  # without a digest it may be this host's own time
    if not_now:
        return Level(why=not_now, home=home)
    if why := "the newest signed setting is of the future by this host's clock" if ahead else _unlike(seen, mark, now):
        return Level(why=why, act=True, home=home)
    if top and top[0].obj["iat"] < _dropped:
        return Level(why="a newer setting came that this host could not check and keep: sign it again", act=True, home=home)
    return _in_force(top, home, now)


def _not_now(home: str) -> str:
    """Why nothing can be said for this session at the moment, whatever was signed; "" when it can."""
    return follow.carrier_unread() if home else "the login service attests no home for this session now"


def _mark(top: list[pinning.Checked]) -> Mark | None:
    """What the newest record says to the entry: two of one second name no digest, so neither counts."""
    return Mark(top[0].obj["iat"], top[0].digest if len(top) == 1 else "") if top else None


def _unlike(seen: Mark | None, mark: Mark, now: int) -> str:
    """Why the newest record the carrier delivered is not the one the login store holds; "" when it is, or
    when there is neither."""
    if seen == (mark if mark.digest else None):
        return ""
    if mark.iat > now + signedobj.SKEW_SEC:
        return ("the login store's entry is of the future by this host's clock: if the clock was wrong, delete "
                "its file chat_approvals_… and sign the setting again")
    if seen is None or mark.digest:
        return "a newer signed setting was seen on this machine and did not come here: sign it again for this home"
    if seen.iat < mark.iat:
        return "the setting was signed before this host first looked for one: sign it once more"
    return "the setting was signed in the same second as another, or as this host first looked: sign it once more"


def _in_force(top: list[pinning.Checked], home: str, now: int) -> Level:
    """The level of the record that counts, or `all` with neither a record nor a trace of one."""
    if not top:
        return Level(why="no signed setting of this host's owner", home=home)
    c = top[0]
    if c.kind != KIND:
        return Level(why="this release cannot read the newest signed setting: update this host", act=True, home=home)
    if c.obj["until"] <= now:
        return Level(why=f"the signed setting ended on {_utc(c.obj['until'])}: sign it again", act=True, home=home)
    got = Level(signedobj.chat_approval_level(c.obj, home), "", False, home, c.obj["until"], c.obj["iat"])
    if got.level != ALL:
        return got
    stated = next((e["level"] for e in c.obj["homes"] if e["home"] == home), c.obj["default"])
    if stated == ALL:
        return replace(got, why="the signed setting says so")
    return replace(got, why=f"this release does not know the level {stated!r}: update this host", act=True)


def _utc(at: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


async def stated(now: float | None = None, open_asks: OpenAsks | None = None) -> dict[str, Any] | None:
    """The presence's `approvals` (RT-6.52 step 13), None on a host without pins: the level that holds,
    `until` of the record in force and `iat`, the highest number known as signed, in force or not; and
    `asks`, of `open_asks` by this same level, the newest ASKS_MAX that need no signature."""
    if not trust.pinned():
        return None
    try:
        got = await asyncio.wait_for(current(now), STATED_SEC)
    except asyncio.TimeoutError:
        got = Level(signed=_known[1])
    asks = await _asks(got, open_asks)
    return {"level": got.level, **({"until": got.until} if got.until else {}),
            **({"iat": got.signed} if got.signed else {}), **({"asks": asks} if asks else {})}


async def _asks(level: Level, open_asks: OpenAsks | None) -> list[str]:
    """What `open_asks` names at `level`, read in a thread; none when it fails or takes over ASKS_SEC: a
    display, never a reason to state no level or to send the presence late. At `all` it is not asked."""
    if open_asks is None or level.level == ALL:
        return []
    try:
        return (await asyncio.wait_for(asyncio.to_thread(open_asks, level), ASKS_SEC))[-ASKS_MAX:]
    except Exception as exc:  # noqa: BLE001 — see above; a timeout too
        log.info("signed approvals: the open asks were not read (%s): not stated", type(exc).__name__)
        return []


# What holds at a level, for bus_info (RT-6.11 step 12): from the level that counts, never the one signed.
_ONLY_OWNER = "; only this host's owner's own yes, to an ask in this home"
HOLDS = {
    "all": "every approval needs a signature",
    "most": "the yes to a routine ask (an issue, a comment on one, a CI run) counts without a signature, every other "
            "approval needs one" + _ONLY_OWNER,
    "host": "the yes to a routine or an impact ask (merge, tag, release, publish, deploy, push, spend) counts without "
            "a signature; what may touch a machine needs one" + _ONLY_OWNER,
    "none": "an approval counts without a signature" + _ONLY_OWNER,
}


async def info(now: float | None = None) -> Mapping[str, Any] | None:
    """bus_info's `signed_approvals`, None on a host without pins: which approvals the person's setting asks
    a signature for in this home, until when, why it is `all` where a person can do something about it, and
    what the level means."""
    if not trust.pinned():
        return None
    got = await current(now)
    return {"level": got.level, **({"until": _utc(got.until)} if got.until else {}),
            **({"why": got.why} if got.act else {}), "note": HOLDS[got.level]}
