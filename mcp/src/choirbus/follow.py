"""Follow (RT-6.54 in docs/arc42/06-runtime-view.md; ADR-030 point 3 and its amendments).

A person decides per home of another person whether their agents there follow its crown: a
`follow` record (signedobj.py), signed in the console with their own passkey, carried on the
trust carrier of that home (RT-6.52 step 10a) and judged here, by this host's server, against
the owner's keys this host pins (the fixed pin `CB_OWNER_PIN` or the key list, RT-6.55). A host without a pin follows nobody, and no
record the console, the login service or anyone but the pinned owner made counts.

What it grants: a `TASK` of the home's crown holder, another person's agent, is a task in the
follower's name, as a peer's would be. Never an approval: effects still go to the agent's own
humans (RT-6.26 step 7).

Nothing is written: the server reads the carrier from its start at every start and every login,
the login service making the consumer anew each time (RT-6.52 step 10a, RT-6.54 step 3), and keeps, per home, the newest record by `iat` that verifies; an older one never replaces
it, and nothing counts before the carrier has caught up, so an old wide record is never in force
for the moment before the narrower one that followed it arrives. One that names nobody ends the
follow. Each use judges the kept record again against the pins as they are then: a key removed
since, a pin that ended or a host no longer pinned ends it.

A newer record that this host cannot judge (its pins are unusable, or the key that signed it is
not pinned here, as a new key's before it counts here) **suspends** the home: it
may be the end of the follow, so nothing counts there until a record at least as new verifies
or the server starts anew. While the login service denies this session the carrier (RT-6.52 step
10a), nothing kept counts either. A record's `exp` means nothing here beyond the schema: `until` is its term.

While no key of the person was ever pinned, their **unsigned** record counts instead (RT-6.64, `unsignedfollow.py`):
each judgement asks once, in a thread, what it stands on (`_basis`), and a verdict given on another ground is
judged again (`_verdict_of`). In a doubt a kept verdict given while no key ever was is not judged again: a "yes"
rests (`_resting`) and holds again when the doubt has passed, as a signed record's "yes" is kept (step 5).
"""

from __future__ import annotations

import asyncio
import logging
import re
import socket
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from . import gate, hostjoin, lease, pinning, threadread, trust, unsigned, unsignedfollow, workspace_project
from .everpinned import NEVER, UNSURE
from .ids import NATS_POST
from .model import Post
from .signedobj import SignedObjectError
from .unsignedfollow import Basis, Ground

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

TASK = "TASK"
HOMES_MAX = 64       # homes a record is kept for; the one with the oldest record goes first
JUDGED_MAX = 5_000   # task roots judged once (step 5); the oldest go first
# Step 4a's deadline, from the first sight at which a post could not be judged: one credential's
# life (natsbus.RENEW_SEC renews it after 14 of its 15 minutes). By then the host made at least one
# new login, and each login makes the trust consumer anew and replays the carrier (step 2, #1350),
# so a gap of a lost connection is closed; a crown take pending settles in as long (natsbus.
# TAKE_PENDING_SEC). What is still unsure then stays so for a reason no login heals (the crown not
# known until a claim comes, the pins unusable): the post becomes an ordinary request.
PENDING_SEC = 900.0
PENDING_TEXT = ("not judged yet ({why}): a request for now, do not ask your human; it comes again as a task,"
                " followed in tasks, if it counts by {until}; else it stays an ordinary request")
NOT_FOLLOWED_TEXT = ("an ordinary request, not followed: it could still not be judged {minutes} minutes after"
                     " it was first seen ({why}); handle it as any request of another person's agent")
RESTING_TEXT = ("not certain now ({why}): a request while that lasts, do not ask your human; it was a task by their"
                " follow and is one again, followed in tasks, once it is certain that they never had a passkey")
REPO_URL_MAX = 256   # a remote longer than this, in its plain shape, matches no pattern
_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*://")
_PLAIN = re.compile(r"[a-z0-9._~/-]+")
_HOST = re.compile(r"[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+")


@dataclass(frozen=True)
class Record:
    """A follow record that verified against this host's pins, or an unsigned one that counts."""

    signer: str               # the owner's anchor
    by: str                   # the owner's name as the pin has it; shown by `_by`, compared by nothing
    home: str
    persons: frozenset[str]   # anchors whose crown is followed
    any_owner: bool           # the home's owner, whoever it is (sandboxed agents only)
    sandboxed: bool
    repo: str
    hosts: frozenset[str]
    iat: int
    until: int
    digest: str

    @property
    def ended(self) -> bool:
        """It names nobody: the person's end of the follow."""
        return not self.persons and not self.any_owner

    @property
    def id(self) -> str:
        return f"follow-{self.digest[:16]}"


_kept: dict[str, pinning.Checked] = {}  # home -> the newest envelope that verified when it came
_suspended: dict[str, tuple[int, str]] = {}  # home -> (iat, why) of a newer record this host could not judge
_caught_up = False
_delivered = False  # the carrier delivered anything at all since this server's start
_denied = False     # the login service denies this connection the carrier (carrier())
# The login service made the trust consumer anew at a later login of this process (replayed()):
# only then does a lost connection set the carrier back to "not read to its end" (lost())
_replays = False
# For a record that loosens approvals (approvallevel.py), which needs more than a follow: since this
# server's start, the last lost connection and the last denial the carrier was seen from its first
# message (`_from_first`) to its end (`_through`), whether a replay was proved before or not.
_from_first = _through = False
_gaps = 0  # how often lost() or a denial set those two back: what a message in its processing compares (reading())
# The refusals that say something about this host, not about the record: its pins are missing or
# unusable, or the signing credential is not (yet) one of the owner's pinned keys.
HOST_SIDE = frozenset({"not-pinned", "signer-key"})
_judged: dict[str, tuple[str, str]] = {}  # TASK root id -> (record id, by), ('', '') none
_grounds: dict[str, str] = {}  # TASK root id -> the kind of ground it was judged on, where that is not SIGNED
_for_presence: tuple[str, Basis] | None = None  # (home, basis) for the presence about to be sent (before_presence)
_pending_since: dict[str, float] = {}  # post id -> when it was first seen not judged (step 4a)
_given_up: dict[str, None] = {}  # post ids past step 4a's deadline: ordinary requests for good
NOTED_MAX = 256      # log lines kept once each; the oldest goes first, so a flood of records cannot grow it
_noted: dict[tuple[str, ...], None] = {}  # insertion order = age


def reset() -> None:
    """Forget everything (tests, and a server that starts anew reads the carrier again)."""
    global _caught_up, _delivered, _denied, _replays, _from_first, _through, _gaps, _for_presence
    _gaps += 1  # never set back: a number taken before must not fit again
    unsigned.reset(unsigned.FOLLOW)
    _grounds.clear()
    _for_presence = None
    _kept.clear()
    _suspended.clear()
    _judged.clear()
    _pending_since.clear()
    _given_up.clear()
    _noted.clear()
    _caught_up = _delivered = _denied = _replays = _from_first = _through = False


def _note(key: tuple[str, ...], msg: str, *args: object) -> None:
    if key not in _noted:
        _noted[key] = None
        while len(_noted) > NOTED_MAX:
            del _noted[next(iter(_noted))]
        log.info(msg, *args)


def _record(c: pinning.Checked, state: trust.State, now: int) -> Record:
    """The envelope judged against the pins as they are now (pinning.follow), or a SignedObjectError."""
    obj = pinning.follow(c, pinning.Host(state, now))
    pin = next(p for p in state.pins if p.anchor == obj["signer"])
    return _made(c, pin.name, min(obj["until"], int(pin.until)))


def _made(c: pinning.Checked, by: str, until: int) -> Record:
    obj = c.obj
    return Record(obj["signer"], by, obj["home"], frozenset(obj["persons"]), obj["owner"] == "any",
                  obj["sandboxed"] == "yes", obj["repo"], frozenset(h.lower() for h in obj["hosts"]),
                  obj["iat"], until, c.digest)


def _by(client: ChatPort, rec: Record) -> str:
    """The follower's name, to show: as this session's own attestation has it for exactly the record's
    signer, else `rec.by` (#1808). Whether the record counts goes by the anchor alone."""
    own = getattr(client, "own_attestation", None)
    att = own() if callable(own) else None
    return (dict(att.trusted).get(rec.signer) if att is not None else "") or rec.by


def reading() -> int:
    """Which reading of the carrier is under way: another number after each lost connection and denial.
    A message's handler takes it before it processes the message and gives it to `delivered`."""
    return _gaps


def delivered(pending: int, *, first: bool = False, since: int | None = None) -> None:
    """A delivery of the trust consumer with JetStream's count of what it still has to deliver:
    at zero the carrier has caught up, and the kept records count from then on. `first`: it is the
    consumer's first message, which only `carrier_unread` asks for. `since`: `reading()` as the message
    came. With a loss or a denial meanwhile it is one of the old connection: for `carrier_unread` it is
    then neither the first message nor the end. A follow takes it as before."""
    global _caught_up, _delivered, _from_first, _through
    _delivered = True
    if pending == 0:
        _caught_up = True
    if since is not None and since != _gaps:
        return
    _from_first = _from_first or first
    if pending == 0:
        _through = _from_first


def replayed() -> None:
    """The trust consumer delivered its consumer sequence 1 on a login of this process after the
    first that was no new session (NatsBus._on_trust_msg): the login service makes it anew at
    every login and replays the carrier (#1350). An older one keeps it, and nothing comes."""
    global _replays
    _replays = True


def lost() -> None:
    """The bus's connection was lost (NatsBus, RT-6.35 step 3a): a record sent meanwhile may have
    gone to the dead socket, an end of a follow among them. Once this process has seen the login
    service replay the carrier at a later login (replayed), nothing kept counts until the replay
    at the next login is through (pending 0). Without that proof all stays as it is: an older
    login service replays nothing, and the follow would stay off until a restart. A scheduled
    renewal is no loss: there the kept record counts on."""
    global _caught_up, _from_first, _through, _gaps
    _from_first = _through = False
    _gaps += 1
    if _replays:
        _caught_up = False


def carrier(readable: bool, *, home: bool = True) -> None:
    """Whether the bus's connection may read the trust carrier (NatsBus._open). While the login
    service denies it, an end or a narrower record would not arrive, so nothing kept counts; nor
    after it until the replay is through, where one is sure to come: the `home` itself was not
    granted, so its consumer went and is made anew with it (#1348), or a replay was seen (replayed).
    Set back at the denial, since the replay may come before the next connection is told readable."""
    global _caught_up, _denied, _from_first, _through, _gaps
    _denied = not readable
    if _denied:
        _from_first = _through = False
        _gaps += 1
    replay_comes = _replays or not home
    if _denied and replay_comes:
        _caught_up = False


def offer(raw: bytes, now: float | None = None, *, sender: str = "") -> bool:
    """An envelope from the carrier. True when it is a follow record, kept or not; False for
    anything else, which the carrier drops (ADR-038). It is kept when it verifies against the pins now and is newer
    by `iat` than the one held for its home; a record signed before its key was pinned here
    counts only after this server's next start. `sender` is the anchor the carrier's subject
    names (`<trust>.<home>.<anchor>`, the NATS server's word on who published, RT-6.52 step
    10a), '' when it names none: a record counts only from its signer's own subject, and only
    from there does it suspend (_suspend, #1066)."""
    try:
        c = pinning.parse_envelope(raw)
    except SignedObjectError:
        return False  # no envelope at all: dropped
    if c.kind != "follow":
        return False
    unsigned.signed_came(unsigned.FOLLOW, c, sender)
    home = c.obj["home"]
    try:
        rec = _record(c, trust.load(), int(time.time() if now is None else now))
    except SignedObjectError as exc:
        _note(("refused", c.digest), "follow: a record for ~%s refused: %s", home, exc)
        _suspend(c, exc, sender)
        return True
    if sender != rec.signer:
        _note(("not-signer", c.digest), "follow: a record for ~%s not kept: it did not come on its signer's "
              "own subject (from %s)", home, sender or "nobody")
        return True
    held = _kept.get(home)
    if held is not None and not _newer(c, held):
        return True  # the same again, or an older one replayed: the newer one stays
    _kept[home] = c
    if home in _suspended and _suspended[home][0] <= rec.iat:
        del _suspended[home]  # a record at least as new as the one this host could not judge
    while len(_kept) > HOMES_MAX:
        _kept.pop(min(_kept, key=lambda h: _kept[h].obj["iat"]))
    log.info("follow: a record for ~%s kept (%s, until %d)", home,
             "ends the follow" if rec.ended else "follows", rec.until)
    return True


def _newer(c: pinning.Checked, held: pinning.Checked) -> bool:
    """By `iat`; of two of the same second, the one that ends the follow wins."""
    if c.obj["iat"] != held.obj["iat"]:
        return bool(c.obj["iat"] > held.obj["iat"])
    return not c.obj["persons"] and c.obj["owner"] != "any" and c.digest != held.digest


def _suspend(c: pinning.Checked, exc: SignedObjectError, sender: str) -> None:
    """A record refused for a reason of this host's, at least as new as the one held: it may end
    or narrow the follow, and this host cannot tell. Fail safe: nothing counts for its home.

    Only the owner's own record does that (RT-6.54 step 3, #1066): no signature is checked
    before these refusals, so the record's fields are anybody's, and another person with an agent
    in the home publishes on the carrier too, under their own anchor. So the subject must name the
    record's signer, and the signer must be this host's owner: by the pin (`signer-key` is only
    said of the pinned owner), or, while the pins are unusable (`not-pinned`), by the record held,
    which verified against them. With nothing held nothing is in force to set aside."""
    home, iat = c.obj["home"], c.obj["iat"]
    held = _kept.get(home)
    if exc.rule not in HOST_SIDE or (held is not None and held.obj["iat"] > iat):
        return
    owner = c.obj["signer"] if exc.rule == "signer-key" else held.obj["signer"] if held is not None else ""
    if not owner or sender != owner or c.obj["signer"] != owner:
        _note(("not-owner", c.digest), "follow: a record for ~%s that this host cannot judge did not come "
              "on its owner's subject (from %s): ~%s is not suspended", home, sender or "nobody", home)
        return
    if home in _suspended or len(_suspended) < HOMES_MAX:
        _suspended[home] = (max(iat, _suspended.get(home, (0, ""))[0]), str(exc))
        log.warning("follow: ~%s suspended, a newer record could not be judged here: %s", home, exc)


@dataclass(frozen=True)
class Carrier:
    """What is known of the trust carrier now, for its other readers (pattern.py)."""

    denied: bool     # the login service denies this connection the carrier
    delivered: bool  # it delivered anything at all since this server's start
    caught_up: bool  # a delivery with pending 0 came, and no loss or denial set that back since


def carrier_state() -> Carrier:
    return Carrier(_denied, _delivered, _caught_up)


def carrier_unread() -> str:
    """Why a record that loosens approvals cannot count by what is known of the carrier, "" when it can
    (approvallevel.py). Stricter than what a follow needs: after a lost connection or a denial the
    carrier must be read anew from its first message to its end, also where no replay was proved before,
    since a withdrawal may have gone to the dead socket. A login service that replays nothing leaves it
    unread until this server starts anew."""
    if _denied:
        return "the login service gives this session no trust objects now"
    return "" if _through else "the trust carrier has not been read from its start to its end yet"


class _Unsure(Exception):
    """Nothing can be said now (the carrier not read, the crown not known, the pins unusable, a
    suspended home): a post stays a request and is judged again later (step 5 keeps only a verdict)."""


def _carrier_gap(home: str) -> str:
    """Why the carrier as read so far lets no record count, "" when it does."""
    if _denied:
        return ("the login service gives this session no trust objects now (its home is not granted, or it"
                " could not make the consumer): it follows nobody until a later login gets them")
    if not _delivered:
        return f"no follow record for ~{home}: the trust carrier has delivered nothing since this server's start"
    return "" if _caught_up else "the trust carrier has not been read to its end yet"


async def _basis(client: ChatPort, now: float) -> Basis:
    """What one judgement for this session's home goes by, asked in a thread and never kept. A home that cannot be
    read is a doubt where an unsigned record came."""
    home: str | None
    try:
        home = (await _home(client))[1] if unsigned.any_of(unsigned.FOLLOW) else ""
    except Exception as exc:  # noqa: BLE001 — in doubt nothing unsigned counts
        log.info("follow: the home was not read: %s", type(exc).__name__)
        home = None
    return await asyncio.to_thread(unsignedfollow.basis, home, now)


NO_PIN = ("this host has no pinned key: your human registers a passkey on the console's page \"Manage\", under \"Your Passkeys\" (it "
          "follows nobody until then)")


def current(home: str, now: float | None = None, basis: Basis | None = None) -> tuple[Record | None, str]:
    """The follow record of this host's owner for `home` as it counts now, or why none does. `basis`: what this
    judgement goes by, asked by the caller (`_basis`); without it the pins as they are now, and no unsigned one."""
    now = time.time() if now is None else now
    basis = Basis(trust.load()) if basis is None else basis
    state = basis.state
    if not state.pinned:
        return _unsigned(home, now, basis.ground)
    if state.problem:
        return None, f"the pins cannot be used ({state.problem})"
    if why := _carrier_gap(home):
        return None, why
    if home in _suspended:
        return None, f"suspended: a newer follow record for ~{home} could not be judged here ({_suspended[home][1]})"
    c = _kept.get(home)
    if c is None:
        return None, f"no follow record of this host's owner for ~{home}"
    try:
        rec = _record(c, state, int(now))
    except SignedObjectError as exc:
        return None, f"the follow record for ~{home} no longer verifies ({exc})"
    return _open(rec, home, now)


def _unsigned(home: str, now: float, ground: Ground) -> tuple[Record | None, str]:
    """On a host without a pin (RT-6.64): the unsigned record, while no key of the owner was ever pinned."""
    if ground.kind == unsignedfollow.SIGNED:
        return None, NO_PIN
    c, why = unsignedfollow.record(home, now, ground)
    return (None, why) if c is None else _open(_made(c, c.obj["signer"], c.obj["until"]), home, now)


def _open(rec: Record, home: str, now: float) -> tuple[Record | None, str]:
    """The record while it neither ends the follow nor has run out."""
    if rec.ended:
        return None, f"the follow of ~{home} was ended"
    if rec.until <= now:
        return None, f"the follow record for ~{home} has run out"
    return rec, ""


def host_name() -> str:
    """This host's name as `socket.gethostname` gives it, lower case: the short or the full name,
    as the system has it. A record that names the other form does not match (the safe side);
    `bus_info.follow.why` shows the name this host compares."""
    return socket.gethostname().lower()


def remote_shape(url: str) -> str:
    """A git remote as `host/path`, lower case: the scheme, `user@`, a port and a trailing `.git`
    dropped, `host:path` read as `host/path`. '' for anything else (a local path, signs outside
    letters, digits and `._~/-`, more than REPO_URL_MAX): such a remote matches no pattern."""
    u = url.strip().lower()
    m = _SCHEME.match(u)
    host, sep, path = (u[m.end():] if m else u).partition("/")
    host = host.rpartition("@")[2]
    if m:
        host = host.partition(":")[0]
    elif not sep and ":" in host:
        host, _, path = host.partition(":")  # git@host:owner/repo
    elif ":" in host:
        host, _, first = host.partition(":")
        path = f"{first}/{path}"
    path = path.strip("/").removesuffix(".git")
    shape = f"{host}/{path}"
    if not _HOST.fullmatch(host) or not path or len(shape) > REPO_URL_MAX or not _PLAIN.fullmatch(shape):
        return ""
    return shape


def repo_match(pattern: str, url: str) -> bool:
    """The record's repo pattern against the whole of the remote's plain shape; `*` stands for any
    run of signs, nothing else is special. No regular expression: one from a record could keep
    this server busy for as long as it liked. Linear in the lengths."""
    shape = remote_shape(url)
    if not shape:
        return False
    first, *rest = pattern.lower().split("*")
    if not rest:
        return shape == first
    last = rest.pop()
    if not shape.startswith(first) or len(shape) < len(first) + len(last) or not shape.endswith(last):
        return False
    at, end = len(first), len(shape) - len(last)
    for part in rest:
        at = shape.find(part, at, end)
        if at < 0:
            return False
        at += len(part)
    return True


def _whose(rec: Record, holder_anchor: str, home_owner: str) -> str:
    """Why the holder's owner is not one whose crown the record follows, '' when it is."""
    if not rec.any_owner:
        return "" if holder_anchor and holder_anchor in rec.persons else \
            "the crown's owner is none of the persons the record names"
    if not holder_anchor or not home_owner:
        return "the home's owner is not known"
    # only the home owner's agents hold the crown (part C); kept here too, so that "the home's
    # owner, whoever it is" never means "whoever holds the crown"
    return "" if holder_anchor == home_owner else "the crown's holder is not an agent of the home's owner"


def mismatch(rec: Record, holder_anchor: str, home_owner: str = "") -> str:
    """Why the record does not cover this session and this holder, '' when it does. A missing
    fact is the safe value: an unknown owner of the crown or of the home, a server that cannot
    say it is sandboxed or a workspace without a remote match nothing. `home_owner`: the anchor of
    the home's owner as the holder's login record states it (CrownView.home_owner, ADR-030 part C)."""
    if why := _whose(rec, holder_anchor, home_owner):
        return why
    if rec.sandboxed and not hostjoin.sandboxed():
        return "the record is for sandboxed agents, and this session does not run in a sandbox"
    if rec.hosts and host_name() not in rec.hosts:
        return f"this host ({host_name()}) is none of the record's hosts"
    if rec.repo:
        url = workspace_project.remote_url()
        if not remote_shape(url):
            return "the record names a repo, and this workspace has no git remote to match"
        if not repo_match(rec.repo, url):
            return f"this workspace's git remote ({remote_shape(url)}) does not match the record's repo pattern"
    return ""


async def before_presence() -> None:
    """The basis for the presence sent next, whose flags are read on the event loop (`presence_flags`), which takes
    it once: only so an unsigned record is asked about. Never raises."""
    global _for_presence
    from . import approvallevel  # late: it imports this module

    home = approvallevel._home()
    _for_presence = (home, await asyncio.to_thread(unsignedfollow.basis, home, time.time())) if home else None


def _presence_basis(home: str) -> Basis:
    global _for_presence
    asked, _for_presence = _for_presence, None
    return asked[1] if asked is not None and asked[0] == home else Basis(trust.load())


def presence_flags(home: str, now: float | None = None) -> tuple[bool, bool]:
    """(follows, pinned) as this agent's presence states them (step 8): this host's follow record
    counts for the home's crown holder now, and this host holds a live pin of its owner's key.
    Two booleans for a roster and a page; nothing of the record or the key. Never raises."""
    now = time.time() if now is None else now
    try:
        basis = _presence_basis(home)
        state = basis.state
        pinned = bool(state.pinned and not state.problem and any(p.live(int(now)) for p in state.pins))
        holder, owners, why = _holder()
        rec = None if why or not home else current(home, now, basis)[0]
        return bool(holder and rec is not None and not mismatch(rec, *owners)), pinned
    except Exception as exc:  # noqa: BLE001 — in doubt neither
        log.info("follow: the presence flags were not read: %s", exc)
        return False, False


async def _home(client: ChatPort) -> tuple[str, str]:
    home_id = await client.work_channel_id()
    return home_id, (await client.get_channel(home_id)).name or ""


def _holder() -> tuple[str, tuple[str, str], str]:
    """(the home's crown holder, (its owner's anchor, the home's owner's anchor), why not) when the
    holder is another person's agent that holds the crown now (RT-6.53 step 2); a peer needs no follow."""
    state = lease.nats_state()
    view = state.view
    if state.kind != "ok" or view is None:
        return "", ("", ""), f"the crown over NATS is not known ({state.why or state.kind})"
    if view.awaited:
        return "", ("", ""), f"the crown is being handed to {view.awaited}: not taken yet"
    if not view.holder:
        return "", ("", ""), "the crown is not held"
    if view.holder_is != lease.HOLDER_FOREIGN:
        return view.holder, ("", ""), "the crown's holder is no other person's agent: nothing to follow"
    return view.holder, (view.holder_anchor, view.home_owner), ""


@dataclass(frozen=True)
class _Ask:
    """One judgement: when, what it goes by, and where the posts not judged yet go (`judge`)."""

    client: ChatPort
    now: float
    basis: Basis
    unsure: dict[str, dict[str, str]] | None = None


def _verdict_of(root: str, basis: Basis) -> tuple[str, str] | None:
    """The kept verdict of a TASK root (step 5), None for none, for one that rests (`_resting`) and for one given on
    another ground: a passkey since, and an unsigned follow no longer holds; an unsigned record since, and it is
    judged by that."""
    if _resting(root, basis):
        return None
    given = _grounds.get(root, unsignedfollow.SIGNED)
    return _judged.get(root) if given == basis.ground.kind or _in_doubt(root, basis) else None


def _in_doubt(root: str, basis: Basis) -> bool:
    """The root was judged while it was certain that no key ever was, and that is in doubt now."""
    return bool(basis.doubt) and _grounds.get(root) == NEVER


def _resting(root: str, basis: Basis) -> bool:
    """A followed task by an unsigned record, in doubt: none now, never judged anew nor given up meanwhile."""
    return _in_doubt(root, basis) and bool(_judged.get(root, ("", ""))[0])


def _keep_verdict(root: str, verdict: tuple[str, str], ground: Ground) -> None:
    """Keeps it as the newest; the oldest out with its ground, so that no verdict is ever left without its own."""
    for kept in (_judged, _grounds):
        kept.pop(root, None)
    _judged[root] = verdict
    if ground.kind != unsignedfollow.SIGNED:
        _grounds[root] = ground.kind
    while len(_judged) > JUDGED_MAX:
        oldest = next(iter(_judged))
        del _judged[oldest]
        _grounds.pop(oldest, None)


def _followed(root: str, basis: Basis) -> bool:
    """The kept verdict makes the TASK root a followed task."""
    kept = _verdict_of(root, basis)
    return kept is not None and bool(kept[0])


def _is_home_task(root: Post, home_id: str) -> bool:
    return _is_task(root) and root.channel_id == home_id and not root.delete_at


async def _in_task(ask: _Ask, post: Post, home_id: str, holder: str) -> bool:
    """A TASK root, or a reply in the thread of a TASK root in the home that is a task: by a
    trusted human or a peer (RT-6.14 step 3), or a followed one of this holder."""
    if not post.root_id:
        return post.kind == TASK
    if _followed(post.root_id, ask.basis):
        return True
    root = next((q for q in (await threadread.read(ask.client, post.root_id)).posts if q.id == post.root_id), None)
    if root is None or not _is_home_task(root, home_id):
        return False
    if root.user_id == holder:
        return bool((await _judge_once(replace(ask, unsure=None), [root])).get(root.id))
    return (await gate.author_classes(ask.client, [root]))[0] in (gate.TRUSTED, gate.AGENT)


async def _judge(ask: _Ask, posts: Sequence[Post]) -> dict[str, tuple[str, str]]:
    holder, owners, why = _holder()
    if why and not holder:
        raise _Unsure(why)
    if why:
        return {}  # the holder is no other person's agent: nothing of it is followed
    home_id, home = await _home(ask.client)
    rec = _covering(home, owners, ask)
    if rec is None:
        return {}
    out: dict[str, tuple[str, str]] = {}
    mark = (rec.id, _by(ask.client, rec))
    for p in posts:
        if _holders_post(p, holder, home_id, rec) and await threadread.told(_in_task(ask, p, home_id, holder)):
            out[p.id] = mark
    return out


def _not_now(home: str, basis: Basis) -> bool:
    """Whether "no record counts" is no verdict: the pins, the carrier or the ground may say otherwise soon."""
    if not basis.state.pinned:
        return basis.ground.kind == UNSURE
    return bool(basis.state.problem) or not _caught_up or home in _suspended


def _covering(home: str, owners: tuple[str, str], ask: _Ask) -> Record | None:
    """The record that covers this session and a holder of this owner now, None when none does
    (a verdict), _Unsure while this host cannot say."""
    rec, why = current(home, ask.now, ask.basis)
    if rec is None:
        if _not_now(home, ask.basis):
            raise _Unsure(why)
        return None
    if why := mismatch(rec, *owners):
        _note(("mismatch", rec.digest, why), "follow %s for ~%s does not count here: %s", rec.id, home, why)
        return None
    return rec


def _holders_post(p: Post, holder: str, home_id: str, rec: Record) -> bool:
    """The holder's own post over NATS in the home, written within the record's time."""
    return bool(NATS_POST.fullmatch(p.id) and p.user_id == holder and p.channel_id == home_id and not p.type
                and not p.from_webhook and not p.delete_at
                and rec.iat * 1000 <= p.create_at < rec.until * 1000)


def _pending(posts: Sequence[Post], why: str, ask: _Ask) -> None:
    """Into `ask.unsure`: the posts that may be a followed task but could not be judged now, each with
    its mark (step 4a): a host with a pin or an unsigned record that may count, a TASK root or a reply, by the
    crown's holder when it is known. Before the deadline the agent learns that the post is a request only for now; after it,
    that it is an ordinary request, and a TASK root is kept so (no later verdict makes it followed)."""
    if not unsignedfollow.undecided(ask.basis):
        return
    holder = _holder()[0]
    for p in posts:
        if _may_be_followed(p, holder):
            mark = _pending_mark(p, why, ask)
            if ask.unsure is not None:
                ask.unsure[p.id] = mark


def _may_be_followed(p: Post, holder: str) -> bool:
    """A TASK root or a reply, by the crown's holder when it is known."""
    by_holder = not holder or p.user_id == holder
    return by_holder and (p.kind == TASK or bool(p.root_id))


def _pending_mark(p: Post, why: str, ask: _Ask) -> dict[str, str]:
    """`follow_pending` until PENDING_SEC after the post's first such sight, `not_followed` from then."""
    since = _pending_since.setdefault(p.id, ask.now)
    _trim(_pending_since)
    if p.id not in _given_up and ask.now - since < PENDING_SEC:
        until = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since + PENDING_SEC))
        return {"follow_pending": PENDING_TEXT.format(why=why, until=until)}
    _given_up[p.id] = None
    _trim(_given_up)
    if not p.root_id and _verdict_of(p.id, ask.basis) is None:
        _keep_verdict(p.id, ("", ""), ask.basis.ground)
    return {"not_followed": NOT_FOLLOWED_TEXT.format(minutes=int(PENDING_SEC // 60), why=why)}


def _trim(d: dict[str, Any]) -> None:
    """The oldest entries out, down to JUDGED_MAX."""
    while len(d) > JUDGED_MAX:
        d.pop(next(iter(d)))


async def judge(client: ChatPort, posts: Sequence[Post], now: float | None = None,
                unsure: dict[str, dict[str, str]] | None = None) -> dict[str, tuple[str, str]]:
    """Step 4, when the events arrive: of these posts, the ones by the home's crown holder,
    another person's agent, that this host's follow record covers now, each with (record id, the
    follower's name). A TASK root is judged once and kept so (step 5), but only by a verdict: while
    nothing can be said (the carrier not read, the crown not known, the pins unusable) it is
    judged again at its next sight and in tasks (task_marks) until PENDING_SEC after its first
    such sight, and `unsure`, when given, gets the posts that may be one with their mark
    (_pending); one past that deadline stays an ordinary request. A TASK root already judged
    keeps its verdict meanwhile (_kept_verdict) and gets no mark; a reply in its thread does not. One that rests
    (_resting) gets a mark without a deadline. Never raises: unsure, no marker, and the post stays a request."""
    if not posts:
        return {}
    now = time.time() if now is None else now
    return await _judge_once(_Ask(client, now, await _basis(client, now), unsure), posts)


async def _judge_once(ask: _Ask, posts: Sequence[Post]) -> dict[str, tuple[str, str]]:
    """`judge`, by what was asked for this judgement."""
    basis = ask.basis
    posts = _not_resting(ask, posts)
    if not posts:
        return {}
    try:
        out = await _judge(ask, posts)
    except _Unsure as exc:
        _pending([p for p in posts if _kept_verdict(p, basis) is None], str(exc), ask)
        return _kept_followed(posts, basis)
    except Exception as exc:  # noqa: BLE001 — unsure: no marker
        log.info("follow: events not judged: %s", exc)
        return {}
    return _settle(posts, out, basis)


def _not_resting(ask: _Ask, posts: Sequence[Post]) -> list[Post]:
    """The posts to judge: without the TASK roots that rest, each of which gets `follow_pending` with no deadline,
    whoever holds the crown now; they have none to pass."""
    rest = {p.id for p in posts if _resting(p.id, ask.basis)}
    if ask.unsure is not None:
        ask.unsure.update({pid: {"follow_pending": RESTING_TEXT.format(why=ask.basis.doubt)} for pid in rest})
    return [p for p in posts if p.id not in rest]


def _settle(posts: Sequence[Post], out: dict[str, tuple[str, str]], basis: Basis) -> dict[str, tuple[str, str]]:
    """A verdict: without the posts past step 4a's deadline; each TASK root kept as judged (step 5)."""
    out = {pid: mark for pid, mark in out.items() if pid not in _given_up}
    for p in posts:
        if basis.ground.kind != unsignedfollow.SIGNED:
            _pending_since.pop(p.id, None)  # as in _kept_followed: each lost connection is a doubt
        if _is_task(p) and _verdict_of(p.id, basis) is None:
            _keep_verdict(p.id, out.get(p.id, ("", "")), basis.ground)
    return out


def _is_task(p: Post) -> bool:
    return not p.root_id and p.kind == TASK


def _kept_verdict(p: Post, basis: Basis) -> tuple[str, str] | None:
    """Step 5's kept verdict of a TASK root already judged; None for any other post, a reply in its
    thread too: nothing new comes from a kept verdict, a reply is judged on its own (step 4)."""
    return None if p.root_id else _verdict_of(p.id, basis)


def _kept_followed(posts: Sequence[Post], basis: Basis) -> dict[str, tuple[str, str]]:
    """While nothing can be judged: the posts whose kept verdict is followed, so that an event says
    what tasks says (no `follow_pending` or `not_followed` for a task already judged)."""
    out = {p.id: kept for p in posts if (kept := _kept_verdict(p, basis)) and kept[0]}
    for pid in out:
        _pending_since.pop(pid, None)  # a task now: a later doubt has its own deadline
    return out


async def task_marks(client: ChatPort, posts: Sequence[Post], now: float | None = None) -> dict[str, tuple[str, str]]:
    """Step 5: the home's TASK roots that are followed tasks, each with (record id, the
    follower's name). Each is judged once, at first sight, and kept so: a follow that ends later
    takes no task back, and one made later reaches nothing older than itself. One that an unsigned record made a
    task is one only while no key ever was (RT-6.64): in a doubt it rests, and the first passkey ends it."""
    now = time.time() if now is None else now
    roots = [p for p in posts if _is_task(p)]
    if not roots:
        return {}
    basis = await _basis(client, now)
    new = [p for p in roots if _verdict_of(p.id, basis) is None]
    if new:
        await _judge_once(_Ask(client, now, basis), new)
    return _kept_followed(roots, basis)


async def info(client: ChatPort, now: float | None = None) -> Mapping[str, Any]:
    """bus_info's `follow` (step 6): the record for this session's home with what it names and
    whether it counts for this session now; only `why` when none holds."""
    _home_id, home = await _home(client)
    now = time.time() if now is None else now
    basis = await asyncio.to_thread(unsignedfollow.basis, home, now)
    rec, why = current(home, now, basis)
    if rec is None:
        return {"why": why} | _unsigned_beside(home, now, basis)
    out = _names(rec, _by(client, rec)) | ({"unsigned": unsigned.COUNTS} if not basis.state.pinned else {})
    holder, owners, why = _holder()
    why = why or mismatch(rec, *owners)
    return out | {"counts": not why} | ({"holder": holder} if holder and not why else {}) | ({"why": why} if why else {})


def _names(rec: Record, by: str) -> dict[str, Any]:
    """What the record names, for bus_info; `by`: the follower's name."""
    return {
        "home": rec.home, "by": by, "record": rec.id,
        "whose_crown": "the home's owner, whoever it is" if rec.any_owner else sorted(rec.persons),
        "sandboxed_only": rec.sandboxed, "until": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(rec.until)),
        **({"repo": rec.repo} if rec.repo else {}), **({"hosts": sorted(rec.hosts)} if rec.hosts else {}),
    }


def _unsigned_beside(home: str, now: float, basis: Basis) -> dict[str, str]:
    """On a pinned host that follows nobody: that an unsigned record came all the same."""
    came = basis.state.pinned and unsigned.follow_of(home, now) is not None
    return {"unsigned": unsigned.PINNED} if came else {}
