"""The person's `foreign-requests` record in force at this host (ADR-045 points 1 and 2, #1495): what the carrier
brings (`offer`), what holds now for this session's home (`current`), and `bus_info`'s line (`info`).

The record is kind `foreign-requests` of `signedobj.py`, sent and checked as `chat-approvals` is (RT-6.52 steps 1a,
1d and 12). The levels: `nobody`, `approved` ("People I approve"), `members` ("Home members"), and AS_TODAY, which no
record names: without a record, or one that cannot count, the rule of today holds. `foreigngate` acts on it (RT-6.63).
Where no key of the person was ever pinned, their unsigned record may hold instead (`foreignunsigned`, RT-6.64).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, TypeGuard

from . import approvallevel, follow, foreignterm, keystore, ownerkeys, pinning, signedobj, trust, unsigned
from .approvallevel import Mark as Entry
from .signedobj import SignedObjectError

log = logging.getLogger(__name__)

KIND = "foreign-requests"
NOBODY, APPROVED, MEMBERS = signedobj.FOREIGN_LEVELS
AS_TODAY = "as-today"  # no record counts: RT-6.16 steps 2 and 5, unchanged
# The presence's field: `{"iat": n}`, the number of the record in force at the host, left out for none. A page
# that knows a higher number than a card's `iat` signs no "Yes, and here" on that card.
PRESENCE_KEY = "foreign_requests"

# --- the record in force at this host ----------------------------------------------------------------------
#
# As `approvallevel` judges `chat-approvals` (RT-6.52 step 12): from the signer's own subject, signed by this
# host's pinned owner with a key that counts for approvals, the newest by `iat`, remembered with its digest in
# the login store so that an older record never comes back. Two rules differ (ADR-045 points 1 and 2):
# - **"Nobody" only narrows.** A verified record that says `nobody` for the home counts where a looser one would
#   not: on a host whose entry is newer (its first look, or a newer record the carrier holds back), after
#   `until`, beside a record this host could not keep. Any other level counts only as `chat-approvals` would.
# - **In doubt, today's rule** (AS_TODAY), never a stricter one; except that a host whose store knows a record
#   holds foreign requests back (`wait`) while the carrier is not read to its end, at most WAIT_SEC.

KEPT_MAX = approvallevel.KEPT_MAX
PEOPLE_MAX = approvallevel.PEOPLE_MAX
WAIT_SEC = 15 * 60
_lock = threading.Lock()
_kept: dict[str, dict[str, pinning.Checked]] = {}  # anchor -> digest -> a record from that person's own subject
_dropped = -1  # the highest `iat` of a record this host could not keep or judge (approvallevel._drop)
_carrier = foreignterm.Term()  # how long the carrier is seen unread with a record known
_doubt = foreignterm.Term()  # how long the setting is in doubt with a record known
_last: Setting | None = None  # the record in force as this process last checked it, for the home attested then


@dataclass(frozen=True)
class Setting:
    """What holds now for this session's home: `level` one of FOREIGN_LEVELS or AS_TODAY, `people` the anchors
    approved in the home, `why` why it is AS_TODAY (or why it waits), `act`: a person can do something about it,
    `wait`: foreign requests are held back until the carrier is read (no ask), `until` and `iat` those of the
    record in force, 0 without one; `record` its envelope as the carrier brought it, b"" without one: the host's
    ask carries it on its card (ADR-045 point 2). `sure`: AS_TODAY for certain, no record or one that lapsed,
    never in doubt: only that frees a held post (RT-6.63 step 7). `doubt`: it could not be judged now. `unsigned`: an
    unsigned record made it, in force or in doubt (`foreignunsigned`); `note`: bus_info's words on an unsigned one."""

    level: str = AS_TODAY
    people: tuple[str, ...] = ()
    why: str = ""
    act: bool = False
    wait: bool = False
    home: str = ""
    until: int = 0
    iat: int = 0
    record: bytes = field(default=b"", compare=False, repr=False)
    sure: bool = False
    doubt: bool = field(default=False, compare=False)
    unsigned: bool = False
    note: str = field(default="", compare=False)


def reset() -> None:
    """Forget what the carrier brought (tests; a server that starts anew has nothing)."""
    global _dropped, _last
    from . import foreignunsigned  # late: it imports this module

    foreignunsigned.reset()
    with _lock:
        _kept.clear()
        _dropped = -1
        _last = None
    _carrier.clear()
    _doubt.clear()


def offer(raw: bytes, *, sender: str = "", now: float | None = None) -> bool:
    """An envelope from the carrier. True when it is a `foreign-requests` record, kept or not. Never raises and
    waits for no lock: `current` judges and remembers."""
    c = _parse(raw)
    if c is None:
        return False
    unsigned.signed_came(KIND, c, sender)
    try:
        _keep(c, sender, int(time.time() if now is None else now))
    except Exception as exc:  # noqa: BLE001 — the carrier's other records go on
        _missed(c, int(time.time() if now is None else now))
        log.info("foreign requests: a record was not judged as it came: %s", type(exc).__name__)
    return True


def _parse(raw: bytes) -> pinning.Checked | None:
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return _unreadable(raw)
    return c if c.kind == KIND else None


_SIGNED = {k: signedobj.SCHEMAS[KIND][k] for k in ("signer", "signer_key", "iat")}


def _unreadable(raw: bytes) -> pinning.Checked | None:
    """An envelope that claims KIND and breaks its schema (a later release's form), with who signed it and when."""
    try:
        env = signedobj.loads(raw)
        body = signedobj.unb64u(env["object"])
        obj = signedobj.loads(body)
        if obj["kind"] != KIND:
            return None
        named = {k: obj[k] for k in _SIGNED}
        signedobj._fit(named, _SIGNED)
        return pinning.Checked(approvallevel.UNREADABLE, named, body, {"assertion": env["proofs"]["assertion"]})
    except (SignedObjectError, KeyError, TypeError, IndexError):
        return None


def _keep(c: pinning.Checked, sender: str, now: int) -> None:
    """Kept in memory, bounded: from the signer's own subject, and only the owner's once the pins name them."""
    state = trust.load()
    owner = approvallevel._owner(state)
    if not _from_owner(c, sender, owner, state):
        return
    with _lock:
        _make_room(owner, sender)
        mine = _kept.setdefault(sender, {})
        mine[c.digest] = c
        if len(mine) > KEPT_MAX:
            _drop(mine, state, now)


def _from_owner(c: pinning.Checked, sender: str, owner: str, state: trust.State) -> bool:
    if not sender or c.obj["signer"] != sender:
        return False
    return sender == owner if owner else state.pinned


def _make_room(owner: str, sender: str) -> None:
    """With the owner known only theirs stay; before that at most PEOPLE_MAX people's, the first goes."""
    if owner:
        for other in [a for a in _kept if a != owner]:
            del _kept[other]
    elif sender not in _kept and len(_kept) >= PEOPLE_MAX:
        del _kept[next(iter(_kept))]


def _drop(mine: dict[str, pinning.Checked], state: trust.State, now: int) -> None:
    """As approvallevel._drop: one the owner's keys did not sign goes first, then the oldest."""
    global _dropped
    gone = min(mine, key=lambda d: (_signed(mine[d], state, now), int(mine[d].obj["iat"])))
    iat = int(mine[gone].obj["iat"])
    if iat <= now + signedobj.SKEW_SEC and not _signed(mine[gone], state, now):
        _dropped = max(_dropped, iat)
    del mine[gone]


def _missed(c: pinning.Checked, now: int) -> None:
    global _dropped
    iat = int(c.obj["iat"])
    if iat <= now + signedobj.SKEW_SEC:
        with _lock:
            _dropped = max(_dropped, iat)


def _signed(c: pinning.Checked, state: trust.State, now: int) -> bool:
    try:
        pinning.foreign_requests(c, pinning.Host(state, now))
    except SignedObjectError:
        return False
    return True


def _newest(state: trust.State, now: int, upto: int | None = None) -> list[pinning.Checked]:
    """The kept records with the highest `iat` the owner signed, by the pins now; more than one only for one second.
    With `upto`, of those whose `iat` is not past it."""
    with _lock:
        mine = sorted(_kept.get(approvallevel._owner(state), {}).values(), key=lambda c: int(c.obj["iat"]),
                      reverse=True)
    top: list[pinning.Checked] = []
    for c in mine:
        if upto is not None and c.obj["iat"] > upto:
            continue
        if top and c.obj["iat"] < top[0].obj["iat"]:
            break
        if _signed(c, state, now):
            top.append(c)
    return top


def _entry(owner: str) -> str:
    got = ownerkeys.installation()
    if got is None:
        raise approvallevel._Doubt("this session's installation is not known yet (no running login)")
    return keystore.foreign_requests_entry(*got, owner)


def _remember(owner: str, seen: Entry | None, now: int, wait: float) -> Entry:
    """The login store's entry with `seen` taken in, as approvallevel._remember, under the entry's own name. The first
    one starts now, on a host that went by an unsigned record at the owner's first key (foreignunsigned.first_seen)."""
    from . import foreignunsigned  # late: it imports this module

    name = _entry(owner)
    store = keystore.HostFile(keystore.store_directory())
    try:
        handle = approvallevel._take_lock(store, name, wait)
        try:
            held = approvallevel._load(store, name)
            mark = approvallevel._next(held or foreignunsigned.first_seen(owner, now), seen, now)
            if mark != held:
                store.save(name, signedobj.canonical({"form": approvallevel.FORM, "iat": mark.iat,
                                                      "digest": mark.digest}).decode())
            return mark
        finally:
            store.unlock(handle)
    except OSError as exc:
        raise approvallevel._Doubt(f"the entry {name} of the login store cannot be used ({exc.strerror or 'error'})") \
            from None
    except (keystore.KeyStoreError, ValueError) as exc:
        raise approvallevel._Doubt(f"the entry {name} of the login store cannot be used ({exc})") from None


async def current(now: float | None = None) -> Setting:
    """The setting that holds now for this session's attested home. Ask again for every decision. Never raises."""
    return await asyncio.to_thread(_holds, int(time.time() if now is None else now), approvallevel.LOCK_SEC)


def _holds(at: int, wait: float) -> Setting:
    """The signed record's setting, or an unsigned one's where it has a say. Its number is what the mark for lost
    "No"s goes by (foreignhold.record_checked); one that cannot be judged now leaves the number as it was."""
    from . import foreignhold, foreignunsigned  # late: they import this module, or are the store's

    # asked before the keys and the records are read: what ends the replay while they are read is not among them
    unread = follow.carrier_unread()
    got = foreignunsigned.over(_look(at, wait, unread), at, wait, unread)
    if got.iat or got.sure:
        foreignhold.record_checked(got.iat)
    return got


def _look(at: int, wait: float, unread: str) -> Setting:
    state: trust.State | None = None
    try:
        state = trust.load()
        got = _judge(state, at, wait, unread)
    except approvallevel._Doubt as exc:
        return _in_doubt(Setting(why=str(exc), act=True, doubt=True), state, at)
    except Exception as exc:  # noqa: BLE001 — in doubt: held where a record is known, else today's rule
        log.warning("foreign requests: not judged: %s", type(exc).__name__)
        return _in_doubt(Setting(why=f"it could not be judged ({type(exc).__name__})", doubt=True), state, at)
    if got.why == NO_HOME or state.unread:
        return _in_doubt(replace(got, doubt=got.why == NO_HOME), state, at)
    _checked_now(got)
    return got


NO_HOME = "the login service attests no home for this session now"


def _checked_now(got: Setting) -> None:
    """A judgement not in doubt: the record it found (or that none holds) is what doubt later goes by."""
    global _last
    _doubt.clear()
    with _lock:
        if got.iat:
            _last = got
        elif got.sure:
            _last = None


def _in_doubt(doubt: Setting, state: trust.State | None, now: int) -> Setting:
    """The setting while it cannot be judged (no home attested, as at every disconnect; this session's own attestation
    or the owner's key list not read; the record's entry locked):
    a checked Nobody counts on for the home this process last judged it for; where a record of the owner is known
    (checked in this process, or noted in the login store's entry, read without its lock), held back with no ask
    (`wait`) for at most WAIT_SEC; with none known, today's rule."""
    with _lock:
        last = _last
    if _nobody_holds(last, now):
        return replace(last, why=doubt.why)
    if last is None and not _known(state, now):
        return doubt
    home = last.home if last is not None else doubt.home
    if _doubt.waited() >= WAIT_SEC:
        return replace(doubt, why=doubt.why + f", for over {WAIT_SEC // 60} minutes", home=home)
    return Setting(why=doubt.why, act=doubt.act, wait=True, home=home)


def _nobody_holds(last: Setting | None, now: int) -> TypeGuard[Setting]:
    """The last checked record says Nobody and has not ended."""
    return last is not None and last.level == NOBODY and last.until > now


def _known(state: trust.State | None, now: int) -> bool:
    """A record of the owner is known: one the carrier brought and this process verified, or one noted in the login
    store's entry."""
    return _verified(state, now) or _noted(state)


def _verified(state: trust.State | None, now: int) -> bool:
    if state is None or not approvallevel._owner(state):
        return False
    try:
        return bool(_newest(state, now))
    except Exception:  # noqa: BLE001 — not read: the store's note decides
        return False


def _noted(state: trust.State | None) -> bool:
    """The login store's entry of the owner notes a record (its digest), read without the lock. While the owner's
    pin is not read (`State.unread`), the entry of the host's own login, whom the attested owner must equal: it only
    tells that a record is known, so requests wait; nothing counts, passes or is freed by it."""
    owner = (approvallevel._owner(state) or ownerkeys.own_login()) if state is not None else ""
    if not owner:
        return False
    try:
        mark = approvallevel._load(keystore.HostFile(keystore.store_directory()), _entry(owner))
    except Exception:  # noqa: BLE001 — not read: none known
        return False
    return mark is not None and bool(mark.digest)


def _whose(state: trust.State) -> tuple[str, str] | Setting:
    """(owner, home) to judge for, or today's rule with why there is none."""
    owner = approvallevel._owner(state)
    if not owner:
        return Setting(why=f"the owner's keys cannot be used: {state.problem or 'this host pins none'}")
    home = approvallevel._home()
    if not home:
        return Setting(why=NO_HOME)
    return owner, home


def _judge(state: trust.State, now: int, wait: float, unread: str) -> Setting:
    whose = _whose(state)
    if isinstance(whose, Setting):
        return whose
    owner, home = whose
    top = _newest(state, now)
    ahead = bool(top) and top[0].obj["iat"] > now + signedobj.SKEW_SEC
    seen = None if ahead else approvallevel._mark(top)
    # a verified Nobody only narrows: it counts before anything that says "as today", an unread carrier and a
    # login store that cannot be used (`_remember` in doubt) too; a record of the future hides none of before it
    nobody = _nobody(_newest(state, now, now + signedobj.SKEW_SEC) if ahead else top, home)
    mark = _remembered(owner, seen, now, wait, nobody is not None)
    unread = unread or follow.carrier_unread()  # a connection lost meanwhile counts too
    if not unread:
        _carrier.clear()  # read to its end: the next wait starts anew, also where Nobody holds
    if nobody is not None:
        return nobody
    assert mark is not None  # None only where a Nobody holds
    if unread:
        return _unread(unread, home, bool(mark.digest))
    return _checked(top, home, now, (ahead, seen, mark))


def _remembered(owner: str, seen: Entry | None, now: int, wait: float, nobody: bool) -> Entry | None:
    """`_remember`; in doubt None where a verified Nobody holds, which needs no entry, else the doubt."""
    try:
        return _remember(owner, seen, now, wait)
    except approvallevel._Doubt:
        if not nobody:
            raise
        return None


def _checked(top: list[pinning.Checked], home: str, now: int, look: tuple[bool, Entry | None, Entry]) -> Setting:
    """With the carrier read: today's rule where the newest record cannot count, else the record in force."""
    ahead, seen, mark = look
    if ahead:
        return Setting(why="the newest setting is of the future by this host's clock", act=True, home=home)
    if why := approvallevel._unlike(seen, mark, now).replace("chat_approvals_", "foreign_requests_"):
        return Setting(why=why, act=True, home=home)
    if top and top[0].obj["iat"] < _dropped:
        return Setting(why="a newer setting came that this host could not check and keep: sign it again", act=True,
                       home=home)
    return _in_force(top, home, now)


def _unread(why: str, home: str, known: bool) -> Setting:
    """While the carrier is not read to its end: held back at most WAIT_SEC where the store knows a record."""
    if not known:
        return Setting(why=why, home=home)
    if _carrier.waited() >= WAIT_SEC:
        return Setting(why=why + f", for over {WAIT_SEC // 60} minutes", home=home)
    return Setting(why=why, wait=True, home=home)


def _nobody(top: list[pinning.Checked], home: str) -> Setting | None:
    """The newest verified record when it says `nobody` for the home: it only narrows, so it counts whatever the
    login store's entry, its term or a dropped record say. Of two of one second, both must say it."""
    if not top or any(c.kind != KIND for c in top):
        return None
    levels = {signedobj.foreign_request_level(c.obj, home)[0] for c in top}
    if levels != {NOBODY}:
        return None
    c = top[0]
    return Setting(NOBODY, (), "", False, False, home, int(c.obj["until"]), int(c.obj["iat"]), _envelope(c))


def _envelope(c: pinning.Checked) -> bytes:
    """The record's envelope, byte for byte as it was sent: its parts are canonical."""
    return signedobj.canonical({"v": signedobj.V, "kind": "envelope", "object": signedobj.b64u(c.raw),
                                "proofs": dict(c.proofs)})


def _in_force(top: list[pinning.Checked], home: str, now: int) -> Setting:
    if not top:
        return Setting(why="no signed setting of this host's owner", home=home, sure=True)
    c = top[0]
    if c.kind != KIND:
        return Setting(why="this release cannot read the newest signed setting: update this host", act=True, home=home)
    if c.obj["until"] <= now:
        return Setting(why=f"the signed setting ended on {approvallevel._utc(c.obj['until'])}: sign it again",
                       act=True, home=home, sure=True)
    level, people = signedobj.foreign_request_level(c.obj, home)
    got = Setting(level, people, "", False, False, home, int(c.obj["until"]), int(c.obj["iat"]), _envelope(c))
    if level in signedobj.FOREIGN_LEVELS:
        return got
    # a level of a later release: "People I approve" with the record's people (the coordinator's decision)
    return replace(got, level=APPROVED, why=f"this release does not know the level {level!r}: update this host",
                   act=True)



# --- bus_info ------------------------------------------------------------------------------------------------

NOTES = {
    AS_TODAY: "today's rule: foreign requests as before",
    NOBODY: "a foreign request is held back",
    APPROVED: "a request of an approved person or their agents reaches the agent; anyone else's is held back",
    MEMBERS: "a request of an agent of the home or an approved person reaches the agent; anyone else's is held back",
}


async def info(now: float | None = None) -> Mapping[str, Any]:
    """bus_info's `foreign_requests`: the level for this session's home, until when, how many persons are approved
    there, why it is today's rule where a person can act, whether requests wait for the carrier, whether an unsigned
    record counts or why not (RT-6.64), and what the level means (RT-6.63)."""
    with foreignterm.showing():
        got = await current(now)
    if got.wait:
        got = replace(got, act=True)
    return {"level": got.level, **({"until": approvallevel._utc(got.until)} if got.until else {}),
            **({"approved": len(got.people)} if got.people else {}), **({"wait": True} if got.wait else {}),
            **({"why": got.why} if got.act else {}), **({"unsigned": got.note} if got.note else {}),
            "note": NOTES.get(got.level, NOTES[AS_TODAY]),
            **_lost_warning(got)}


NOS_LOST = ("this host's store of held requests could not be read and was started anew, or had no room for every "
            "\"No\": earlier \"No\" answers are forgotten, and approved people and home members are asked about, "
            "not let through, until the setting is saved again on the console's Manage page")
STORE_UNREADABLE = ("this host's store of held requests cannot be read: held requests stay held, and answers to "
                    "the agent's own asks wait until it can be read")


def _lost_warning(got: Setting) -> dict[str, str]:
    """bus_info's warning while the "No"s kept are lost and no record signed since is in force."""
    from . import foreignhold  # late: it is the store's

    try:
        lost = foreignhold.nos_lost()
    except foreignhold.Busy:
        return {"warning": STORE_UNREADABLE}
    return {"warning": NOS_LOST} if lost and got.iat <= lost else {}


async def stated(now: float | None = None) -> dict[str, int] | None:
    """The presence's `foreign_requests` (PRESENCE_KEY, RT-6.52 step 13): `iat`, the number of the record in force
    at this host, None without one. A page that knows a higher number signs no "Yes, and here" on an older card."""
    with foreignterm.showing():
        got = await current(now)
    return {"iat": got.iat} if got.iat else None

