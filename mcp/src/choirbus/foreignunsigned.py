"""An unsigned `foreign-requests` record ("Accept foreign requests from") at this host (RT-6.64, ADR-025's amendment
of 2026-12-24, ADR-045, #1494): when it holds instead of a signed one.

`over` gets what `foreignrecord` made of the signed records and gives it back unchanged unless an unsigned record of the
own login came or was noted here, so a host that never saw one behaves as before. **A signed record always wins:** once
one is known (in force or not, in the login store or verified in this process) no unsigned one counts again. Else the
answer of `ownerkeys.standing`, asked once for this judgement, in its thread, decides:

- `never`: the newest one by `iat` holds, and is noted in an entry of its own (digest, `iat`, `until`) first.
- `once`: only the record with exactly the noted digest holds on, until a signed one comes or it runs out; the entry is
  never written again. A host without the entry, a new one or one that pinned before, takes none.
- `unsure`, an entry that is locked or cannot be read, or a signed record that cannot be checked now: it does not
  count, and foreign requests are held with no ask, as in any doubt, for at most foreignrecord.WAIT_SEC, a
  term of its own (foreignterm.Term). A "Nobody"
  this process found in force for this home (`_last`) holds on instead, until its end: it only narrows.

One that ran out, or a noted one that is not on the carrier now, leaves today's rule and says so in bus_info. The entry
of signed records is never written here (`first_seen` only says where it starts).
"""
from __future__ import annotations

import os
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

from . import approvallevel, follow, foreignrecord as fr, foreignterm, keystore, ownerkeys, pinning, signedobj, trust, unsigned
from .approvallevel import Mark, _Doubt
from .everpinned import NEVER, ONCE, Standing
from .foreignrecord import Setting
from .signedobj import SignedObjectError

FORM = 1
AFTER_KEY = "not signed: set before the first passkey; it holds until its end or until it is signed on the console's Manage page"
NOBODY_IN_DOUBT = ("not signed; whether it counts is not certain now (see trust.ever_pinned): \"Nobody\" holds on meanwhile, "
                   "until its end")
SIGNED_CAME = "a signed setting came too, and the owner's keys cannot be used now"
_ENTRY = signedobj._obj({"form": signedobj._int(FORM, FORM), "digest": signedobj._hex64, "iat": signedobj._int(),
                         "until": signedobj._int()})

_lock = threading.Lock()
_doubt = foreignterm.Term()  # how long an unsigned record is in doubt
_last: Setting | None = None  # the unsigned setting the last certain judgement found in force (foreignrecord._last's twin)


@dataclass(frozen=True)
class Entry:
    """The unsigned record that last counted here while no key of the owner ever was."""

    digest: str
    iat: int
    until: int


@dataclass(frozen=True)
class _Look:
    """One judgement: the newest unsigned records (more than one only for one second), the entry's name, whether it is
    there, the attested home, now, how long the entry's lock may take and why the carrier was not read to its end
    before the records were ("" when it was)."""

    top: list[pinning.Checked]
    name: str
    noted: bool
    home: str
    now: int
    wait: float
    unread: str


def reset() -> None:
    """Forget what the carrier brought and the doubt; the entry stays, as at a restart."""
    unsigned.reset(unsigned.REQUESTS)
    _sure()
    _none_holds()


def over(signed: Setting, now: int, wait: float, unread: str) -> Setting:
    """The setting that holds: `signed`, or an unsigned record's; `unread` as foreignrecord._holds asked it, before any
    record was read. In a thread. Never raises."""
    look = _look(now, wait, unread)
    if look is None:
        _sure()
        return signed
    try:
        got = _judge(signed, look)
    except _Doubt as exc:
        return _in_doubt(str(exc), look)
    except Exception as exc:  # noqa: BLE001 — in doubt: held
        return _in_doubt(f"the unsigned setting could not be judged ({type(exc).__name__})", look)
    _checked_now(got)
    return got


def _checked_now(got: Setting) -> None:
    """A judgement not in doubt: the unsigned record it found in force, or that one ran out, is what doubt later goes
    by (as foreignrecord._checked_now); that no unsigned one counts, `_judge` says itself (`_none_holds`)."""
    global _last
    _sure()
    if got.unsigned:
        with _lock:
            _last = got
    elif got.sure:
        _none_holds()


def _none_holds() -> None:
    global _last
    with _lock:
        _last = None


def _look(now: int, wait: float, unread: str) -> _Look | None:
    """None where nothing unsigned of the own login ever came or was noted."""
    try:
        name = _name(ownerkeys._login())
        noted = bool(name) and os.path.lexists(keystore.store_directory() / name)
    except Exception:  # noqa: BLE001 — no store to look into: none noted
        name, noted = "", False
    top = unsigned.requests(now)
    return _Look(top, name, noted, approvallevel._home(), now, wait, unread) if top or noted else None


def _name(owner: str) -> str:
    got = ownerkeys.installation()
    return keystore.unsigned_requests_entry(*got, owner) if got is not None and owner else ""


def _judge(signed: Setting, look: _Look) -> Setting:
    if _signed_known(signed, look.now):
        _none_holds()
        _forget(look)
        return signed
    got = ownerkeys.standing(look.now)
    if got.kind == ONCE and not look.noted:
        _none_holds()
        return replace(signed, note=unsigned.why_not(got))
    _certain(got, signed, look)
    return _newest(look) if got.kind == NEVER else _noted_one(look)


# --- what stands against it ----------------------------------------------------------------------------------

def _signed_known(signed: Setting, now: int) -> bool:
    """A signed record of the owner is known: in force, waited for, verified in this process, or in the login store.
    A store that cannot say is a doubt."""
    if signed.iat or signed.wait:
        return True
    return _signed_noted() or fr._verified(trust.load(), now)


def _signed_noted() -> bool:
    got = ownerkeys.installation()
    if got is None:
        raise _Doubt("this session's installation is not known yet (no running login)")
    store = keystore.HostFile(keystore.store_directory())
    try:
        mark = approvallevel._load(store, keystore.foreign_requests_entry(*got, ownerkeys._login()))
    except (keystore.KeyStoreError, OSError, ValueError):
        raise _Doubt("the login store's entry of the signed setting cannot be read") from None
    return mark is not None and bool(mark.digest)


def _certain(got: Standing, signed: Setting, look: _Look) -> None:
    """_Doubt while something unknown may speak against every unsigned record."""
    if signed.doubt:
        raise _Doubt(signed.why)
    if why := _owner_doubt(got, look.home):
        raise _Doubt(why)
    if why := look.unread or follow.carrier_unread() or _signed_unchecked():
        raise _Doubt(why)


def _owner_doubt(got: Standing, home: str) -> str:
    if got.kind not in (NEVER, ONCE):
        return unsigned.why_not(got)
    if not home:
        return fr.NO_HOME
    return "" if got.owner == ownerkeys._login() else "the attested owner is not this host's own login, or not known now"


def _signed_unchecked() -> str:
    """A signed record came that this host could not check: it may be the owner's, and would win."""
    if not unsigned.has_signed(unsigned.REQUESTS):
        return ""
    if fr._dropped >= 0:
        return "a signed setting came that this host could not check and keep: sign it again"
    return "" if approvallevel._owner(trust.load()) else SIGNED_CAME


# --- which record holds ---------------------------------------------------------------------------------------

def _newest(look: _Look) -> Setting:
    """While no key ever was: the newest record, noted before it counts."""
    if not look.top:
        return _not_here(_load(look), look)
    if len(look.top) > 1:
        return _none("two unsigned settings were made in the same second: save it once more", look)
    c = look.top[0]
    if c.obj["until"] <= look.now:
        return _ran_out(int(c.obj["until"]), look)
    mine = Entry(c.digest, int(c.obj["iat"]), int(c.obj["until"]))
    held = _load(look, lambda held: mine if held is None or held.iat < mine.iat else None)
    return _counts(c, look, unsigned.COUNTS) if held == mine else _not_here(held, look)


def _noted_one(look: _Look) -> Setting:
    """After the first key: the noted record alone, whatever came since."""
    held = _load(look)
    c = unsigned.request(held.digest) if held is not None and held.until > look.now else None
    return _not_here(held, look) if c is None else _counts(c, look, AFTER_KEY)


def _counts(c: pinning.Checked, look: _Look, note: str) -> Setting:
    return replace(fr._in_force([c], look.home, look.now), unsigned=True, note=note)


def _not_here(held: Entry | None, look: _Look) -> Setting:
    """The noted record is not the one the carrier brought: never silently as today."""
    if held is not None and held.until <= look.now:
        return _ran_out(held.until, look)
    return _none("the setting this host last went by is not on the bus now: save it again on the console's Manage page",
                 look)


def _ran_out(until: int, look: _Look) -> Setting:
    why = f"the unsigned setting ended on {approvallevel._utc(until)}: save it again on the console's Manage page"
    return replace(_none(why, look), sure=True)


def _none(why: str, look: _Look) -> Setting:
    return Setting(why=why, act=True, home=look.home)


# --- in doubt ---------------------------------------------------------------------------------------------------

def _in_doubt(why: str, look: _Look) -> Setting:
    """A "Nobody" found in force here holds on until its end; else held for a time."""
    with _lock:
        last = _last
    if fr._nobody_holds(last, look.now) and look.home in ("", last.home):
        return replace(last, why=why, note=NOBODY_IN_DOUBT)
    return _held(why, look.home)


def _held(why: str, home: str) -> Setting:
    """Held with no ask, bounded as every doubt of the setting is; then today's rule."""
    if _doubt.waited() >= fr.WAIT_SEC:
        return Setting(why=f"{why}, for over {fr.WAIT_SEC // 60} minutes", act=True, home=home, unsigned=True)
    return Setting(why=why, wait=True, home=home, unsigned=True)


def _sure() -> None:
    """Judged without a doubt: the next one waits anew."""
    _doubt.clear()


# --- the entry --------------------------------------------------------------------------------------------------

def _load(look: _Look, change: Callable[[Entry | None], Entry | None] | None = None) -> Entry | None:
    """The entry under its lock, with what `change` makes of it written first; _Doubt when it cannot be read or
    written."""
    if not look.name:
        raise _Doubt("this session's installation is not known yet (no running login)")
    store = keystore.HostFile(keystore.store_directory())
    try:
        handle = approvallevel._take_lock(store, look.name, look.wait)
        try:
            held = _read(store, look.name)
            new = change(held) if change is not None else None
            if new is None:
                return held
            store.save(look.name, signedobj.canonical({"form": FORM, "digest": new.digest, "iat": new.iat,
                                                       "until": new.until}).decode())
            return new
        finally:
            store.unlock(handle)
    except (keystore.KeyStoreError, OSError, SignedObjectError) as exc:
        raise _Doubt(f"the entry {look.name} of the login store cannot be used ({type(exc).__name__})") from None


def _read(store: keystore.HostFile, name: str) -> Entry | None:
    text = store.load(name)
    if text is None:
        return None
    doc = signedobj.loads(text.encode())
    _ENTRY(doc)
    return Entry(doc["digest"], doc["iat"], doc["until"])


def _forget(look: _Look) -> None:
    """A signed record is known: the entry has no use any more. Left where it cannot be deleted: it says nothing."""
    try:
        if look.noted and _signed_noted():
            keystore.HostFile(keystore.store_directory()).delete(look.name)
    except (_Doubt, keystore.KeyStoreError, OSError):
        pass


def first_seen(owner: str, now: int) -> Mark | None:
    """Where the login store's entry of **signed** records starts on a host that went by an unsigned one: at the
    earliest key the owner has, less the clocks' skew, never in the future, so that the record they sign with their
    first passkey counts at once. None on any other host: it starts now."""
    name = _name(owner)
    if not name or not os.path.lexists(keystore.store_directory() / name):
        return None
    rec = ownerkeys.record_of(owner)
    added = min((k.added for k in rec.keys), default=now) if rec is not None else now
    return Mark(max(0, min(now, added - signedobj.SKEW_SEC)), "")
