"""Presence lease, coordinator crown and roster (RT-6.6 in docs/arc42/06-runtime-view.md).

The MCP server keeps them. Mattermost carries them as the bot's user status and
custom status (emoji, text, expiry), read and written here only (since 0.118.0 no
host writes it: the status goes to the bridge in the presence). Two files in the state dir hold the local side: presence-<uid>.env (the
state and label last reported, STATE / LABEL) and coord-<uid>.env (the crown
lease CROWN_UNTIL, the home it was claimed in CROWN_HOME, a pending take,
YIELD_UNTIL after a release); the status line (cli/choirbus-statusline.sh)
reads CROWN_UNTIL. The crown is its home's (ADR-002, RT-6.6 step 5): held
only while CROWN_HOME is this server's home (crown_held).

Every status is a lease of CB_LEASE_SEC (default 900 s). heartbeat() renews it
every CB_HEARTBEAT_SEC (default 300 s) while the session lives, faster while a
take is pending, and claims or yields the crown on the way (tick). A session
that dies stops renewing, so its status, and a crown, run out on their own.
The crown is short (ADR-007 phase 1, RT-6.6 steps 2 and 6): its holder renews
it every CB_CROWN_BEAT_SEC (default 60 s) and it ends after CB_CROWN_LEASE_SEC
(default 150 s); in a home over NATS the claim order decides who holds it (RT-6.38).
Everything here fails open: presence is cosmetic and must never disturb a
session.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
import weakref
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from . import a2a, asks, channel, crownlog, crownmove, ctxhandover, identity, life, owners, ownpost, release, session_file, stats, tasks, usage
from . import config
from .model import ChannelUser, Mark, Post, Refused, RosterEntry, StatusMark

if TYPE_CHECKING:
    from .backlog import Stuck
    from .port import ChatPort

log = logging.getLogger(__name__)

PENDING_POLL_SEC = 30.0
# ADR-007 step 2: the n-th agent that stands looks for a free crown n slots
# after the holder's status would end.
STATES = ("working", "listening", "idle", "bus", "offline")
# The status text's first word for an agent without a sign (ADR-007 amendment step 1).
SILENT = "silent"
# Also after `coordinator · `: a silent holder within its last crown lease (#64).
_SILENT_SINCE = re.compile(rf"(?:coordinator · )?{SILENT} · no sign since (\d\d:\d\dZ)")
# A segment of a holder's status text: its server sets the receipts (👀, ⏳) on the
# posts that wake it (ADR-007 amendment, decided 2026-11-12; RT-6.6 step 10). A
# holder without it (an older plugin) is judged as before: nobody claims over it.
RECEIPT_MARK = a2a.symbol(Mark.SEEN)
# A segment of an agent's status text while its coordinator("take") waits (RT-6.6 step 4,
# #64): `take pending until HH:MM:SSZ`. Its peers in the same home leave a free crown to
# it until then. Only the server writes it, renewed at each of the taker's checks
# (PENDING_POLL_SEC) for two of them; a label never carries the words (_NO_TAKE_WORDS).
TAKE_PENDING = "take pending"
TAKE_MARK_SEC = 60
_TAKE_SKEW_SEC = 15  # the clocks of two hosts may differ a little
_TAKE_PENDING = re.compile(rf"(?:^| · ){TAKE_PENDING} until (\d\d):(\d\d):(\d\d)Z(?: · |$)")
_NO_TAKE_WORDS = re.compile(r"take\W*pending|handed\W*to", re.IGNORECASE)


def _take_mark(now: float) -> str:
    return f"{TAKE_PENDING} until {time.strftime('%H:%M:%SZ', time.gmtime(now + TAKE_MARK_SEC))}"


def _mark_at(m: re.Match[str] | None, now: float) -> float:
    """The epoch of a mark's `HH:MM:SSZ` (groups 1 to 3) nearest to now; 0 without one."""
    if not m:
        return 0.0
    day = now - now % 86400
    at = day + int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
    if at - now > 43200:
        at -= 86400  # written before midnight, read after it
    elif now - at > 43200:
        at += 86400
    return at


def _take_at(text: str, now: float) -> float:
    """When a waiting take's mark in the status text runs out (epoch s): 0 when there is none, or
    its time has run out or lies far ahead. Marks renewed alike: the earlier, the earlier take."""
    at = _mark_at(_TAKE_PENDING.search(text), now)
    return at if 0 < at - now <= TAKE_MARK_SEC + _TAKE_SKEW_SEC else 0.0


ACTIONS = ("who", "take", "release", "tick")
_UID = re.compile(r"[a-z0-9]{26}")
# One lock per event loop: a status, take, release or tick reads and writes
# coord-<uid>.env around awaits, so they never interleave (a release during a
# tick's renewal would otherwise be undone by the tick's stale reading).
_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _LOCKS.get(loop)
    if lock is None:
        lock = _LOCKS[loop] = asyncio.Lock()
    return lock


def _state_word(emoji: str) -> str:
    """The lease's status emoji as a word, for a status without text (the
    crown's is none)."""
    mark = a2a.status_of(emoji)
    return mark.value if mark and mark is not StatusMark.COORDINATOR else ""


def heartbeat_sec() -> float:
    try:
        return max(30.0, float(config.env("CB_HEARTBEAT_SEC", "300")))
    except ValueError:
        return 300.0


def lease_sec() -> int:
    """How long a status lives without renewal (CB_LEASE_SEC, default 900 s),
    also the window of the agent's sign of life (life.window_sec)."""
    return life.window_sec()


def crown_beat_sec() -> int:
    """How often the holder renews its crown (ADR-007 step 1:
    CB_CROWN_BEAT_SEC, default 60 s, at least 15)."""
    s = config.env("CB_CROWN_BEAT_SEC")
    return max(15, int(s)) if s.isdigit() else 60


def crown_lease_sec() -> int:
    """How long a crown lives without its beat (ADR-007 step 1:
    CB_CROWN_LEASE_SEC, default 150 s, never below two beats)."""
    s = config.env("CB_CROWN_LEASE_SEC")
    return max(2 * crown_beat_sec(), int(s) if s.isdigit() else 150)


# --- local state ----------------------------------------------------------------

def _file(kind: str, user_id: str) -> Path | None:
    """presence-<uid>.env or coord-<uid>.env; None for an id that is none. The key is a bot
    id, or a NATS name (session_file.key_ok, RT-6.2: the kept state since plan B piece 2b)."""
    key = session_file.state_key(user_id)
    return session_file.state_dir() / f"{kind}-{key}.env" if session_file.key_ok(key) else None


def _read(path: Path | None) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text().splitlines() if path else ():
            k, sep, v = line.partition("=")
            if sep and k not in out:
                out[k] = v
    except OSError:
        pass
    return out


def _write(path: Path | None, text: str) -> None:
    if path is None:
        return
    try:
        session_file.write_private(path, text)
    except OSError:
        pass


def _bot_coord(user_id: str) -> Path | None:
    """coord-<bot id>.env while the state is keyed by the NATS name (RT-6.2 step 9): the server
    writes the crown lease there too, so a hook from before piece 14c-1 (the status line)
    still finds it. None while the key is the bot id, or without one."""
    if not _UID.fullmatch(user_id) or session_file.state_key(user_id) == user_id:
        return None
    return session_file.state_dir() / f"coord-{user_id}.env"


def _write_coord(user_id: str, text: str) -> None:
    _write(_file("coord", user_id), text)
    if (bot := _bot_coord(user_id)) is not None:
        session_file.write_mirror(bot, text)  # never over another server's own file


def _coord(user_id: str) -> dict[str, int]:
    return {k: int(v) for k, v in _read(_file("coord", user_id)).items() if v.isdigit()}


def _save_coord(user_id: str, crown_until: int, pending: int, yield_until: int,
                home: str | None = None) -> None:
    """home: the home the crown is claimed in (CROWN_HOME); None keeps the
    recorded one. Written only with a crown."""
    if home is None:
        home = crown_home(user_id)
    _write_coord(user_id,
           f"CROWN_UNTIL={crown_until}\nPENDING={pending}\nYIELD_UNTIL={yield_until}\n"
           + (f"CROWN_HOME={home}\n" if crown_until and _UID.fullmatch(home) else ""))


# The home's id as this server resolved it last (home_id): what CROWN_HOME is
# held against; empty until it was resolved once.
_home: list[str] = [""]


async def home_id(client: ChatPort) -> str:
    """client.work_channel_id, kept for crown_held (ADR-002); raises as it does."""
    cid = await client.work_channel_id()
    _home[0] = cid
    return cid


def crown_home(user_id: str) -> str:
    """The home the crown was claimed in (CROWN_HOME); '' when none is recorded."""
    return _read(_file("coord", user_id)).get("CROWN_HOME", "")


def _at_this_home(user_id: str, home: str | None = None) -> bool:
    """The recorded CROWN_HOME is `home` (None: this server's, home_id).
    Before the home is known, or for a file without CROWN_HOME (a server
    before #258 wrote it; the next beat records it), the lease alone counts."""
    want, got = _home[0] if home is None else home, crown_home(user_id)
    return not want or not got or want == got


# --- a home over NATS (RT-6.38, ADR-014 point 16) ----------------------------------------

# A claim older than this (by the NATS server's time, never the local clock) is renewed:
# the presence stream keeps one for 24 h.
CLAIM_RENEW_SEC = 23 * 3600
# After a release or a self-yield the file lease is not armed again for this long: the
# claim's copy takes a moment to come back, and until then the view still names this agent.
NATS_YIELD_SEC = 10
# How long a holder's server keeps the agent its HANDOVER named, for the release that follows
# (RT-6.38 step 12, #454).
HANDOVER_KEEP_SEC = 1800
HINT_NATS_DOWN = "crown over NATS not reachable"


@dataclass(frozen=True)
class CrownView:
    """What the NATS bus says about the crown of this session's home (RT-6.38). me: this
    session's NATS name; holder: the NATS name that holds it ('' none; while a handover counts,
    its taker, #588); candidates: the
    names that may hold it, in claim order (fresh presence, a member, a standing peer);
    member: this session announced its membership of the home; claim_age: how old its own
    claim is by the server's clock, None without one; claimants: the claims with a fresh
    presence of a member, in claim order, before the standing rule; members: the names among
    the claimants and the fresh presences that announced their membership; why: why nobody
    stands ('' while somebody does), for `take` and the `crown` debug lines (#243);
    take_pending: this session's own claim is a pending take; handover: (holder, taker, server
    time) of a recorded handover that still counts (step 12: young enough, the taker stands
    with a pending take), None otherwise; takers: the other candidates whose take is pending, in
    claim order (the earliest take first: a take claim moves behind); handed_by: the standing
    holder of a young handover naming this session, pending take or not ('' none; ADR-007
    amendment 2 point 3, the hand-back); awaited: the holder is the taker a release named whose
    take has not landed yet (#618: it holds the view for at most two crown beats, its own server
    arms no 👑 until it takes), '' otherwise; passed: the claimants passed over for want of a
    usable login record, in claim order (RT-6.53 step 1: they block nobody); holder_owner: the
    holder's owner as people read it; holder_anchor: that owner's anchor from the holder's login
    record ('' without records), for what checks the holder rather than shows it (a later follow,
    ADR-030 part D); home_owner: the anchor of the home's owner as the holder's record states it
    ('' when it states none; ADR-030 part C, for the follow's condition "the home's owner");
    holder_is: what the holder is for this session's agent
    (holder_is: HOLDER_SELF, HOLDER_PEER, HOLDER_SPLIT_OFF, HOLDER_FOREIGN; RT-6.53 step 2);
    circles: (name, owner anchor and trusted anchors) from the login record of each claimant that
    has a usable one, in claim order, whoever stands (the owner filter of step 1 does not apply:
    a person's plain post wakes their own circle's agent also in another person's home or one
    without a crown, plain_post_wakes, RT-6.53 step 6); a claimant without a record has none; my_anchor: this session's own owner anchor from its login record ('' without one)."""

    me: str
    holder: str = ""
    candidates: tuple[str, ...] = ()
    member: bool = False
    claim_age: float | None = None
    claimants: tuple[str, ...] = ()
    members: tuple[str, ...] = ()
    why: str = ""
    take_pending: bool = False
    handover: tuple[str, str, float] | None = None
    takers: tuple[str, ...] = ()
    handed_by: str = ""
    awaited: str = ""
    passed: tuple[str, ...] = ()
    holder_owner: str = ""
    holder_anchor: str = ""
    home_owner: str = ""
    holder_is: str = ""
    circles: tuple[tuple[str, frozenset[str]], ...] = ()
    my_anchor: str = ""

    @property
    def mine(self) -> bool:
        return bool(self.me) and self.holder == self.me

    @property
    def held(self) -> bool:
        """This session holds the crown and may wear it: the view names it, and not only as the
        taker a release named whose take has not landed (#618: its take arms the 👑)."""
        return self.mine and self.awaited != self.me


class NatsSource(Protocol):
    """What lease needs of the NATS side (nats_port.NatsPort)."""

    def down(self) -> str:
        """Why the NATS side cannot work for good (failed), '' while it can."""
        ...

    def guest_holder(self, channel: str) -> str | None:
        """The reachable coordinator of a guest channel, '' for none, None while unknown."""
        ...

    def crown_view(self, home: str) -> CrownView | None:
        """The view of the home's crown, None while unknown (bus not attached, not
        connected, not synced)."""
        ...

    async def prime(self) -> None:
        """Read what the view needs from Mattermost (the trusted humans)."""
        ...

    async def claim(self, home: str, take: bool = False, to: str = "", renew: bool = False) -> None: ...

    async def withdraw(self, home: str) -> None:
        """Withdraw this agent's crown claim in `home` (RT-6.62 step 6, RT-6.38 step 1)."""
        ...

    def own_echo_age(self) -> float:
        """Seconds since this agent's own presence last came back over NATS (#539)."""
        ...

    def named(self, to: str) -> str:
        """The one fresh NATS name `to` names by a name only that session owns, '' for none."""
        ...

    def linked(self, rows: Iterable[Mapping[str, Any]]) -> dict[str, str]: ...

    def roster_rows(self, home: str) -> list[dict[str, Any]]:
        """The home's agents from NATS alone (plan B piece 2)."""
        ...

    def own_name(self) -> str:
        """This session's NATS name, '' without a bus."""
        ...

    def owned_link(self, name: str, home: str) -> Any:
        """The bridge's bot record that is the name's link (username, bot), None for none."""
        ...

    async def bot_rows(self, names: Iterable[str]) -> list[dict[str, Any]]:
        """The bots the fresh presences of `names` name, as Mattermost has them (#402)."""
        ...

    def names_of(self, name: str) -> list[str]:
        """The names a NATS name is reached by that only its session owns (#402)."""
        ...

    def readable(self) -> bool:
        """The bus is connected and has read the stored presences."""
        ...

    def owner_of(self, name: str) -> str: ...

    def lowest_claim(self, home: str, names: Iterable[str]) -> str: ...

    @property
    def bridge_bot(self) -> str:
        """CB_MM_BRIDGE_BOT, the bot the bridge mirrors the home into Mattermost with
        (RT-6.36 step 6); "" when none is set."""
        ...

    def ambiguous(self) -> list[str]: ...

    def people_unheard(self) -> list[str]:
        """Plan B piece 11 (RT-6.42 step 12): the channels whose people this session does not
        hear now, the switch on and no fresh signal of the bridge; sorted."""
        ...

    def closed_homes(self) -> list[dict[str, Any]]:
        """This session's halted or retired homes (RT-6.50 step 8): dicts with channel (with ~),
        state, by, why (cleaned, data) and since (ISO 8601 UTC or None)."""
        ...

    def permission_unrelayed(self) -> bool:
        """Plan B piece 10 (RT-6.13 step 7): the switch on and no fresh signal of the bridge
        that relays permission prompts: they stay in the terminal."""
        ...

    def presence_soon(self) -> None:
        """Plan B piece 9: the next presence goes out now, not at the next heartbeat."""
        ...

    async def header_line(self, home: str, line: str) -> bool:
        """Plan B piece 9: the bus line sent to the bridge for the home's header
        (`<req>.header.<agent>`); True when the bridge changed the header. Raises when the
        bridge refused it or did not answer."""
        ...


@dataclass(frozen=True)
class NatsState:
    """kind: `none` (this session's home does not run over NATS), `down` (it does, and the
    NATS side is not built or failed: no crown, no election), `unknown` (not readable now:
    never free, never mine), `ok` (view). why: why it is down, else ''. A claimant's missing
    login record no longer makes the view unknown: it is passed over (RT-6.53 step 1)."""

    kind: str
    view: CrownView | None = None
    why: str = ""


_nats_home = ""
_nats_source: NatsSource | None = None
_nats_why = ""
_nats_warned: set[str] = set()


def use_nats(home: str, source: NatsSource | None, why: str = "") -> None:
    """Register this session's NATS home and its NATS
    side; `source` None where none was built (no login, no URL): the home then has no crown
    and no Mattermost election, logged once. use_nats("", None) clears it."""
    global _nats_home, _nats_source, _nats_why, _view_gave_up
    _view_gave_up = False  # another NATS side: its view was not waited for yet
    _nats_home = home.lstrip("~").lower()
    _nats_source, _nats_why = source, why
    if _nats_home and source is None:
        _warn_down(why or "no NATS side was built")


def followers(names: Iterable[str]) -> set[str]:
    """Of these agents of this session's home, by their NATS names, those whose presence says
    their host follows the home's crown now (RT-6.54 step 8): only for the session that holds
    that crown (the followed person's own agent); for every other session nobody."""
    state, source = nats_state(), _nats_source
    stated = getattr(source, "followers", None)
    if state.kind != "ok" or state.view is None or state.view.holder_is != HOLDER_SELF or stated is None:
        return set()
    try:
        return set(stated(names))
    except Exception as exc:  # noqa: BLE001 — a label in a roster, never a failure
        log.info("the followers were not read: %s", exc)
        return set()


def is_nats_home(name: str) -> bool:
    """The channel `name` is this session's home and it runs over NATS."""
    return bool(_nats_home) and name.lower() == _nats_home


def _warn_down(why: str) -> None:
    if why not in _nats_warned:
        _nats_warned.add(why)
        log.warning("the home ~%s runs its crown over NATS, but the NATS side is not "
                    "reachable (%s): no crown and no Mattermost election there (RT-6.38)", _nats_home, why)


def nats_state() -> NatsState:
    """This session's home as the crown sees it (RT-6.38): see NatsState. A view seen again ends
    view_back's give-up, whoever looked: the next renewal is waited for (#1577)."""
    global _view_gave_up
    if not _nats_home:
        return NatsState("none")
    source = _nats_source
    why = (_nats_why or "no NATS side was built") if source is None else source.down()
    if why:
        _view_gave_up = False
        _warn_down(why)
        return NatsState("down", why=why)
    assert source is not None
    view = _crown_away(source) or source.crown_view(_nats_home)
    if view is not None:
        _view_gave_up = False
        return NatsState("ok", view)
    return NatsState("unknown")


def _crown_away(source: NatsSource) -> CrownView | None:
    """Nobody's crown, with the reason, while the login service grants this session no access to
    its home (RT-6.10 step 8) or the home is closed; None while it does."""
    away = getattr(source, "crown_away", None)  # a stand-in of a test has none
    return away() if away is not None else None


def home_away() -> str:
    """Why nothing goes to this session's home now (NatsPort.home_away): not granted (RT-6.10
    step 8), halted or retired (RT-6.50 step 8); '' while it is there, and never raises."""
    away = getattr(_nats_source, "home_away", None)
    try:
        return str(away() or "") if away is not None else ""
    except Exception as exc:  # noqa: BLE001 — a reason to show, never a failure
        log.info("the home's state is unreadable: %s", type(exc).__name__)
        return ""


async def home_lost(client: ChatPort) -> None:
    """The home went away under a running session (RT-6.10 step 8): what this server remembers of a
    crown there ends with it (no move is told, no hand-back waits), and a tick drops the 👑."""
    crownmove.reset()
    _forget_handover()
    await command(client, "tick")


def renewal_held() -> dict[str, Any]:
    """bus_info's `renewal_held_by` (RT-6.38 step 1): the agents because of which the next renewal
    of this home's crown would go out as a plain claim, {} when none; never raises."""
    read = getattr(_nats_source, "renewal_held_by", None)  # a stand-in of a test has none
    try:
        held = read(_nats_home) if read is not None and _nats_home else []
    except Exception as exc:  # noqa: BLE001 — a diagnostic, never a failure
        log.info("who holds the renewal back is unreadable: %s", type(exc).__name__)
        return {}
    return {"renewal_held_by": [{"agent": agent, "version": version} for agent, version in held]} if held else {}


def crown_view_line(view: CrownView) -> str:
    """The `crown` debug line (RT-6.31, RT-6.38 step 9): the view as one tick sees it. NATS names
    only, never a value."""
    def names(xs: Iterable[str]) -> str:
        return ", ".join(xs) or "none"
    return (f"crown view: me {view.me} ({'member' if view.member else 'not a member'}, claim "
            f"{'none' if view.claim_age is None else f'{int(view.claim_age)} s old'}); claimants in order "
            f"{names(view.claimants)}; members {names(view.members)}; standing {names(view.candidates)}; "
            f"holder {view.holder or 'none'}" + (f" ({view.holder_is})" if view.holder_is else "")
            + (f"; passed over {names(view.passed)}" if view.passed else "")
            + (f"; nobody stands: {view.why}" if view.why else ""))


def crown_hint(name: str) -> str:
    """The roster's hint for the home `name` (RT-6.38): that its crown over NATS cannot be
    reached; '' for any other home or while it can."""
    return HINT_NATS_DOWN if is_nats_home(name) and nats_state().kind == "down" else ""


def nobody_why(view: CrownView) -> str:
    """Why nobody stands, as `take`, `who` and `roster` say it (RT-6.38 step 4, RT-6.53 step 1):
    the view's reason, and the claimants passed over for want of a usable login record."""
    why = view.why or "no reason known"
    if view.passed:
        why += ": " + ", ".join(view.passed)
    return why


def crown_of(name: str) -> dict[str, str]:
    """`crown_owner` and `crown_is` for `who` and `roster` (RT-6.53 step 2): the holder's owner and
    what the holder is for this session's agent; {} for a home not over NATS or without a holder."""
    if not is_nats_home(name):
        return {}
    state = nats_state()
    view = state.view if state.kind == "ok" else None
    if view is None or not view.holder or not view.holder_is:
        return {}
    out = {"crown_owner": view.holder_owner or "not known", "crown_is": HOLDER_TEXT[view.holder_is]}
    if wakes := my_owner_wakes(view):
        out["my_owner_wakes"] = wakes  # RT-6.53 step 6: whom a plain post of your own human wakes
    return out


def no_coordinator(name: str) -> str:
    """Why the home `name` has no coordinator now, for `who` and `roster` (RT-6.6 step 2,
    RT-6.38 step 4): nobody stands (with the reason), the crown cannot be read or is not
    reachable; '' for a home not over NATS and while the view names a holder. So an agent
    does not take a crown that nobody may hold for one that is about to come back."""
    if not is_nats_home(name):
        return ""
    state = nats_state()
    why = f" ({state.why})" if state.why else ""
    if state.kind == "down":
        return f"no crown: {HINT_NATS_DOWN}{why}"
    if state.kind != "ok" or state.view is None:
        return f"the NATS crown cannot be read now{why}"
    if _no_crown_now():
        return NO_CROWN_WHO
    if state.view.holder:
        return ""
    return f"nobody stands: {nobody_why(state.view)}"


# RT-6.62 step 6: why `who`, the roster and `@crown-<home>` name no coordinator in an `ad-hoc` home.
NO_CROWN_WHO = ("no crown: this home's pattern is ad-hoc, nobody coordinates; a person's post or a TASK naming nobody "
                "comes to one agent as open_call (RT-6.62)")


async def channel_over_nats(client: Any, channel_id: str = "") -> bool:
    """Whether a channel's posts go over NATS: the home (`channel_id` empty) when it does
    (nats_visibility), a guest when the port names it a NATS home; False for a channel on
    Mattermost, also when the port cannot tell (#769: an expired ask with a Mattermost id is
    left out only where resolve_ask cannot mark it)."""
    if not nats_visibility():
        return False
    if not channel_id:
        return True
    probe = getattr(client, "is_nats_channel", None)
    if probe is None:
        return False
    try:
        return bool(await probe(channel_id))
    except Exception as exc:  # noqa: BLE001 — not known: as on Mattermost, the ask stays listed
        log.debug("channel_over_nats %s: %s", channel_id, exc)
        return False


def nats_visibility() -> str:
    """What bus_info says about a home over NATS (RT-6.36 step 6, #66): with a bridge
    (CB_MM_BRIDGE_BOT) people see its agents' posts in Mattermost as the bridge bot's copies,
    which the server drops for the agent; without one they are not in Mattermost, so people
    do not see them there; '' for a home on Mattermost."""
    if not _nats_home or _nats_source is None:  # none built: the home stays on Mattermost
        return ""
    bridge = _nats_source.bridge_bot
    seen = (f"go over NATS; the bridge bot @{bridge} mirrors them into Mattermost, so people see them "
            "there (this server drops those copies for you: you have the posts from NATS)"
            if bridge else "are not in Mattermost, and people do not see them")
    # #599: where asks (plan B piece 6, RT-6.11) and agent DMs (piece 3, RT-6.36 step 7) go now.
    ask = ("goes over NATS, and the bridge posts it for people" if bool(_nats_home)
           else "goes over Mattermost")
    dms = ("over NATS to an agent whose presence says it reads them there, else over Mattermost"
           if bool(_nats_home) else "over Mattermost")
    return (f"the home ~{_nats_home} runs over NATS: the agents' posts, threads and reactions there "
            f"{seen}; reach a person with ask_human, which {ask}; DMs between agents go {dms}")


async def shown_as(client: ChatPort, user_ids: AbstractSet[str]) -> dict[str, str]:
    """NATS name -> the username of its bot, for the NATS senders among `user_ids` whose link
    is proven now by the one test of a link (_linked_owned: bot and name name each other, the
    name fresh, the bot's owner the name's), read afresh on every call, nothing cached (#66):
    agents DM a NATS sender by it (post_message to=), so it must never name a bot whose link
    is gone. Not an identity: a post's author stays the NATS name, which decisions go by."""
    from .natsbus import is_nats_user  # natsbus pulls in the NATS client: only when asked

    names = {u for u in user_ids if is_nats_user(u)}
    source = _nats_source
    if not names or not _nats_home or source is None:  # a lost side links none (linked)
        return {}
    if nats_roster_on(_nats_home):
        # plan B piece 2: the bridge's bot record names the agent's bot (no session holds a bot of
        # its own to read the link of, ADR-032)
        recs = {n: source.owned_link(n, _nats_home) for n in names}
        return {n: str(r.username) for n, r in recs.items() if r is not None and r.username}
    try:
        rows = await _rows(client, await client.get_channel_id(_nats_home))
        links = await _linked_owned(client, source, rows)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — shown_as is left out
        log.info("NATS senders not shown by their bots: %s", exc)
        return {}
    by_id = {str(r["id"]): str(r["username"]) for r in rows}
    return {name: by_id[bot] for bot, name in links.items() if name in names and bot in by_id}


def closed_homes() -> list[dict[str, Any]]:
    """The halted or retired homes of this session (RT-6.50 step 8); [] without a NATS source,
    and never raises."""
    if _nats_source is None:
        return []
    try:
        return list(_nats_source.closed_homes())
    except Exception as exc:
        log.info("closed homes unreadable: %s", exc)
        return []


def missing_home_note() -> str:
    """bus_info's note while the login service does not grant this session's own home (RT-6.10
    step 8), else ''."""
    missing = getattr(_nats_source, "home_missing", None)
    return str(missing() or "") if missing is not None else ""


def closed_home_note() -> str:
    """bus_info's note when this session's own home is halted or retired (RT-6.50 step 8), else ''."""
    mine = next((h for h in closed_homes() if h.get("channel") == f"~{_nats_home}"), None) if _nats_home else None
    if mine is None:
        return ""
    by = "its owner" if mine.get("by") == "owner" else "an administrator"
    why = f": {mine['why']}" if mine.get("why") else ""
    if mine.get("state") == "retired":
        return (f"your home ~{_nats_home} is retired by {by}{why}: the login service grants it to no one "
                "for good (RT-6.50 step 8)")
    return (f"your home ~{_nats_home} is halted by {by}{why}: the login service grants it to no one, so "
            "nothing reaches you there and nothing you post there is sent until the halt is lifted "
            "(RT-6.50 step 8)")


ASKS_UNREAD_NOTE = ("the file that keeps your open asks cannot be read now: ask_human is refused and no answer approves "
                    "anything until it can be; tell your human (RT-6.11)")


def backlog_notes() -> list[str]:
    """bus_info's notes on the people's backlog (RT-6.65 step 4, #1749): that the same post or answer cannot be
    handed on, time after time, what was skipped, one per channel, each open ask that lapsed, that the asks file
    cannot be read (RT-6.11), and each lane of which posts may be missing (RT-6.35 step 3a). Never a text, an author or an error's message."""
    stuck = _of_source("backlog_stuck", None)
    out = [f"{s.number} of the posts and answers people wrote {_where(s.channel)} while this session was off, or since, "
           f"could not be handed on since {_rfc3339(int(s.since))} ({s.error}) and were skipped; "
           "tell your human, who can read them in the chat (RT-6.65)"
           for s in _of_source("backlog_skipped", ())]
    gone = [f"your ask {ask} lapsed: {asks.LAPSED_HINT}" for ask in _of_source("lapsed_asks", ())]
    late = _of_source("name_late", 0.0)
    waits = [f"what people write to this session is not handed on since {_rfc3339(int(late))}: it has no name yet; "
             "it arrives once the session has one, tell your human (RT-6.65)"] if late else []
    unread = [ASKS_UNREAD_NOTE] if _of_source("asks_unread", False) else []
    return waits + unread + ([_stuck_note(stuck)] if stuck is not None else []) + gone + out + _gap_notes()


def _gap_notes() -> list[str]:
    """A lane is a channel's agents' (its name), its people's (`hu.` + name) or the direct messages'."""
    out = []
    for lane, since in sorted(_of_source("gaps_left", {}).items()):
        channel = lane.removeprefix("hu.")
        who = "people" if channel != lane else "agents and people" if lane.startswith("@") else "agents"
        do = "ask those you expect one from" if lane.startswith("@") else "look there with list_recent"
        out.append(f"posts {who} wrote {_where(channel)} may be missing since {_rfc3339(int(since))}: {do} (RT-6.35)")
    return out


def _where(channel: str) -> str:
    """`channel` as a note names it; the lane of direct messages (natsbus.DM_SINCE) is no channel."""
    return "to this agent in direct messages" if channel.startswith("@") else f"in ~{channel}"


def _of_source(name: str, none: Any) -> Any:
    """What the NATS side says to `name`; `none` without one, and for a stand-in of a test that has none."""
    read = getattr(_nats_source, name, None)
    return read() if read is not None else none


def _stuck_note(stuck: Stuck) -> str:
    where = f" in ~{stuck.channel}" if stuck.channel else ""
    return (f"what people wrote{where} while this session was off, and since, waits: handing it on has failed every "
            f"time since {_rfc3339(int(stuck.since))} ({stuck.error}); it is tried again by itself; tell your human "
            "(RT-6.65)")


def nats_notes() -> list[str]:
    """What bus_info says about the crown over NATS (RT-6.38 steps 7 and 8): the home that
    has no NATS side, a link tag that fits more than one fresh name; the channels whose
    people are not heard (plan B piece 11, RT-6.42 step 12); and people's posts that wait
    because one of them cannot be handed on, or that were skipped (RT-6.65 step 4)."""
    out: list[str] = []
    if refused := session_file.latch_refused():
        out.append(f"the kept state stays keyed by the bot id, not by the NATS name: {refused} "
                   "(plan B piece 2, RT-6.2 step 9)")
    if refused := session_file.tie_refused():
        out.append(f"this session takes no earlier state over and leaves none for a later start, and its "
                   f"NATS name is not kept either: {refused} "
                   "(the workspace tie without a bot, plan B piece 2, RT-6.2 step 9)")
    state = nats_state()
    if state.kind == "down":
        out.append(f"the home ~{_nats_home} runs its crown over NATS, but the NATS side is not reachable "
                   f"({state.why}): no crown and no Mattermost election there (RT-6.38)")
    if _nats_source is not None and state.kind != "none":
        out.extend(f"the link tag {tag} fits more than one fresh NATS name: no bot is linked by it (RT-6.37)"
                   for tag in _nats_source.ambiguous())
        out.extend(f"people in ~{ch} are not heard now: no fresh signal of the bridge reaches this session "
                   "for it (the bridge or NATS is down), and plan B piece 11 reads nothing of them on "
                   "Mattermost; their posts and reactions, an answer to an ask too, reach you over NATS once "
                   f"NATS is up and the bridge carries ~{ch} again (what it missed, up to 10 minutes back) "
                   "(RT-6.42)"
                   for ch in _nats_source.people_unheard())
        if _nats_source.permission_unrelayed():
            out.append(f"plan B piece 10 is on in ~{_nats_home}, but no fresh signal of the bridge says it relays "
                       "tool permission prompts there (the bridge is down, older, or its switch is not read yet): "
                       "your permission prompts stay in your terminal, none goes to Mattermost (RT-6.13)")
    out.extend(note for note in (closed_home_note(), missing_home_note(), _dm_mark_note(), *backlog_notes()) if note)
    return out


def _dm_mark_note() -> str:
    """RT-6.67 step 13: the `@dm` mark is older than the bus's history (the port's `dm_mark_note`)."""
    note = getattr(_nats_source, "dm_mark_note", None)
    try:
        return str(note()) if callable(note) else ""
    except Exception as exc:  # noqa: BLE001 — a note, never a reason for bus_info to fail
        log.info("the direct messages' read mark was not looked at: %s", type(exc).__name__)
        return ""


def wakes_as_crown(user_id: str) -> bool:
    """Wakes as the 👑 for what wakes only the coordinator (RT-6.6 step 5): it holds the crown, or,
    in a home over NATS, it is the taker a release named whose take has not landed yet (#618,
    `CrownView.awaited`). For those two crown beats no server holds the crown (the taker's own server
    wears no 👑 until its take), so a person's plain post would wake nobody; the taker is woken for
    it, without the 👑 or a holder duty."""
    if crown_held(user_id):
        return True
    if not _nats_home:
        return False
    state = nats_state()
    view = state.view
    return state.kind == "ok" and view is not None and bool(view.awaited) and view.awaited == view.me


# A person's author id over NATS: PERSON + anchor (nats_port.PERSON, RT-6.42).
PERSON = "hu:"
# How a person's plain post in the home wakes this session (plain_wake, RT-6.53 step 6): as the
# crown's holder (marked for_crown) or as the first agent of the author's circle (for_circle); in an
# `ad-hoc` home as the agent an open call wakes (open_call, RT-6.62 step 7).
WAKE_CROWN, WAKE_CIRCLE, WAKE_OPEN = "crown", "circle", "open"


def plain_post_wakes(view: CrownView, author: str, follows: Mapping[str, str] | None = None,
                     asleep: AbstractSet[str] = frozenset()) -> str:
    """RT-6.53 step 6 (ADR-030 point 5): the NATS name a person's plain post in the home wakes, the
    same on every server that reads the same login records (RT-6.41). The holder where its
    attested list (owner anchor and trusted anchors) holds the author; else the first claimant, in
    claim order, with a usable login record whose list holds it (standing or not: only the home
    owner's agents hold, so a person's own agent in another person's home is woken here); else the
    holder, which answers it as today (RT-6.16 step 5: no task from it). The holder is the view's,
    the awaited taker included (#618). An author that is no person (an agent) wakes the holder, as
    before. '' where there is no holder and no claimant of the author's circle.
    `follows` is the place of ADR-030 part D's follow (a person's anchor -> the agent it follows,
    "the author follows the holder -> the holder"): not read until part D is built. `asleep`: the
    claimants that are not awake now (asleep_names: silent or 💤 idle), which are never the
    author's circle agent, so the post goes on to the next one or the holder (RT-6.53 step 6)."""
    anchor = author[len(PERSON):] if author.startswith(PERSON) else ""
    if not anchor:
        return view.holder
    circles = dict(view.circles)
    if view.holder and anchor in circles.get(view.holder, frozenset()):
        return view.holder
    return next((a for a in view.claimants if a not in asleep and anchor in circles.get(a, frozenset())),
                view.holder)


def _plain_view(author: str) -> CrownView | None:
    """The known crown view of this session's NATS home, with or without a holder, for a person's
    post (RT-6.53 step 6); None otherwise: the crown's rule alone decides then."""
    if not _nats_home or not author.startswith(PERSON):
        return None
    state = nats_state()
    view = state.view if state.kind == "ok" else None
    return view if view is not None and view.me else None


def plain_wake(user_id: str, author: str, post: Post | None = None) -> str:
    """How a person's plain post in the home (no mention, not in an agent's thread) wakes this
    session (RT-6.53 step 6): WAKE_CROWN as the holder (wakes_as_crown, RT-6.6 step 5), WAKE_CIRCLE
    as the first agent of the author's circle that is not the holder (plain_post_wakes), or '':
    another agent is woken and this one gets it with its digest. An agent's post, a view not known
    or a home not over NATS: the crown's rule, as before. While `ad-hoc` counts (RT-6.62 step 7) no
    crown wakes: WAKE_OPEN where the open call wakes this session for `post` (opencall.wakes), else ''."""
    if _nats_home and _no_crown_now():
        from . import opencall  # here: opencall imports lease

        return WAKE_OPEN if post is not None and opencall.wakes(post) else ""
    circle = _circle_wake(author)
    if circle is not None:
        return circle
    return WAKE_CROWN if wakes_as_crown(user_id) else ""


def _circle_wake(author: str) -> str | None:
    """RT-6.53 step 6: where the author's circle decides, WAKE_CIRCLE for this session when it is
    the first agent of that circle, '' when another agent is woken instead; None where the
    crown's rule decides (an agent's post, a view not known, the holder's own circle)."""
    view = _plain_view(author)
    woken = plain_post_wakes(view, author, asleep=asleep_names()) if view is not None else ""
    if view is not None and woken != view.holder:
        return WAKE_CIRCLE if woken == view.me else ""
    return None


def plain_wakes_listener(author: str, holds: bool) -> bool:
    """Whether a person's plain post wakes this session at the turn hooks' wake (`/v1/wake`,
    #1057, RT-6.53 step 6): as the first agent of its author's circle, else as the holder
    (`holds`: hookapi.wake passes wakes_as_crown, the awaited taker included) unless another
    agent is woken; while `ad-hoc` counts never (hookapi reads the open call per post, RT-6.62
    step 7). The same check as the channel push (plain_wake)."""
    if _nats_home and _no_crown_now():
        return False
    circle = _circle_wake(author)
    return holds if circle is None else bool(circle)


def _no_crown_now() -> bool:
    """pattern.no_crown, in doubt False (today's crown): `ad-hoc` counts for this session's home."""
    from . import pattern  # here: pattern imports follow, which imports lease

    try:
        return pattern.no_crown()
    except Exception as exc:  # noqa: BLE001 — in doubt `coordinator` (RT-6.62 step 5)
        log.info("the home's pattern not read: %s", type(exc).__name__)
        return False


def open_order() -> tuple[tuple[str, str, frozenset[str], bool], ...]:
    """RT-6.62 step 7: the home's listening agents in the open call's order (NatsPort.open_order), () off NATS
    or while it cannot be read."""
    fn = getattr(_nats_source, "open_order", None)
    if not _nats_home or fn is None:
        return ()
    try:
        return tuple(fn(_nats_home))
    except Exception as exc:  # noqa: BLE001 — not known: nobody is in the order
        log.info("the open call's order not read: %s", type(exc).__name__)
        return ()


def agent_circle(agent: str) -> tuple[str, frozenset[str]] | None:
    """RT-6.62 step 8: an agent's owner anchor and trusted anchors by its login record (NatsPort.agent_circle)."""
    fn = getattr(_nats_source, "agent_circle", None)
    if fn is None:
        return None
    try:
        got = fn(agent)
    except Exception as exc:  # noqa: BLE001 — not known: its ACK counts nothing
        log.info("an agent's circle not read: %s", type(exc).__name__)
        return None
    return got if got is None else (str(got[0]), frozenset(got[1]))


def my_owner_wakes(view: CrownView) -> str:
    """`who`'s my_owner_wakes (RT-6.53 step 6): the agent a plain post of this session's own owner
    wakes, 'you' for this one; '' without an own record (or where nobody is woken)."""
    if not view.my_anchor:
        return ""
    woken = plain_post_wakes(view, PERSON + view.my_anchor, asleep=asleep_names())
    return "you" if woken == view.me else woken


def crown_held(user_id: str, home: str | None = None) -> bool:
    """This agent holds its home's crown (RT-6.6, ADR-002): the lease runs and
    it was claimed in this server's home (or `home`). A crown recorded for
    another channel is none here: never a prefix or a duty there (#258). In a home over
    NATS (RT-6.38) the lease is only the mirror: the NATS view must say this agent holds
    the crown too, and unknown is neither free nor mine."""
    if not (_coord(user_id).get("CROWN_UNTIL", 0) > time.time() and _at_this_home(user_id, home)):
        return False
    if not _nats_home or (home is not None and _home[0] and home != _home[0]):
        return True
    state = nats_state()
    if _view_known(state):
        return _note_view(state)
    return _unknown_kept(user_id)


def crown_word(user_id: str) -> str:
    """What a fresh context is told about the crown (RT-6.7, RT-6.60): "held", "unknown" (the
    crown was last here and the NATS view cannot say now) or ""."""
    if _nats_home and not _view_known(nats_state()):
        return "unknown" if _at_this_home(user_id) and _coord(user_id).get("CROWN_UNTIL", 0) else ""
    return "held" if crown_held(user_id) else ""


def _view_known(state: NatsState) -> bool:
    return state.kind == "ok" and state.view is not None


def _note_view(state: NatsState) -> bool:
    """A known view's word on this agent's crown, remembered for _unknown_kept: the time is the own
    presence's last echo, the last proof the connection carried, not this read's, so a half-open
    connection's believing (up to OWN_ECHO_SEC before the view turns unknown) counts against the
    lease (the crown's read of 6bf1cb90)."""
    global _nats_mine_at, _nats_mine_mono, _nats_other_seen
    view = state.view
    mine = bool(view is not None and view.held)
    age = _echo_age() if mine else 0.0
    _nats_mine_at = time.time() - age if mine else 0.0
    _nats_mine_mono = time.monotonic() - age if mine else 0.0
    if view is not None and not mine and view.holder and view.holder != view.me:
        _nats_other_seen = True  # another holds it (#618: this session awaited as a taker is none)
    return mine


def _echo_age() -> float:
    """The own presence echo's age (s, not negative); a lease and more when it is not known."""
    try:
        age = float(_nats_source.own_echo_age()) if _nats_source is not None else 0.0
    except Exception:  # noqa: BLE001 — unreadable: unknown age, which keeps nothing (fcae45)
        return crown_lease_sec() + 1.0
    return age if 0.0 <= age < float("inf") else crown_lease_sec() + 1.0


def _unknown_kept(user_id: str) -> bool:
    """ADR-007 amendment 2 point 1 (#539): an unknown NATS view (a reconnect, the replay after it,
    an own echo older than 75 s, a claimant without its login record) keeps the crown of a holder
    idle as a confirmed channel session (👂) for at most one crown lease after its own presence
    last came back while a known view said it holds it; the confirmation stands only while the
    push works (a failed push or an ended connection ends it, Pusher._lost). Never a silent one,
    never one 💤 idle; a holder in a turn keeps the rule of RT-6.38 (unknown is neither free nor
    mine), as amendment 2 point 1 decided it for the listening holder only.
    Past that the mirror lapses as before: a server cut off from NATS never keeps a crown the
    claims may have given to another agent meanwhile. A yield, a release or a step aside ends it
    at once (_claim_again)."""
    return (bool(_nats_mine_at) and 0.0 <= _kept_age() <= crown_lease_sec()
            and _judged(user_id)[1] and not _silent(user_id))


def _renewed_until(now: int, nats: NatsState | None) -> int:
    """How far the beat renews the mirror: one crown lease; kept through an unknown view (#539),
    no further than the bound, so the status and the hooks' coordinator flag end with it."""
    until = now + crown_lease_sec()
    if nats is not None and not _view_known(nats):
        until = min(until, int(_nats_mine_at + crown_lease_sec()))
    return until


def _kept_age() -> float:
    """The age of the last proof (#539): the larger of its wall-clock age, which runs on through a
    sleep, and its monotonic age, which a wall clock set back does not shorten; negative (the
    wall clock set back past the proof) when the wall clock went back further."""
    wall = time.time() - _nats_mine_at
    return wall if wall < 0 else max(wall, time.monotonic() - _nats_mine_mono)


async def _claim_again(source: NatsSource, name: str, *, to: str = "", left: bool = False) -> None:
    """This agent claims again and moves behind (a yield, a release, a step aside, the 23 h
    renewal): from here no unknown view keeps a crown for it (#539, fcae45's read of 6bf1cb90).
    left: its own release or step aside, whose loss is no move to tell (ADR-007 amendment 2
    point 2); a self-yield of its server and the renewal are. It is told only once the claim
    returned: a claim that raised is no own leaving (#1836). The unknown view's keeping ends before
    the claim all the same, whether it returns or not."""
    global _nats_mine_at
    _nats_mine_at = 0.0
    if to:
        await source.claim(name, to=to)
    else:
        await source.claim(name)
    if left:
        crownmove.left()


def _mirror_off(user_id: str, now: int) -> None:
    """Before a claim that moves this agent behind (a release, a self-yield, a step aside; #1806):
    its mirror ends first, so no other session's view can name the next holder while this one still
    wears the 👑; NATS_YIELD_SEC keeps the tick from arming it again before the claim's copy is back."""
    _save_coord(user_id, 0, 0, now + NATS_YIELD_SEC)


def _nats_mine(user_id: str, state: NatsState) -> bool:
    """The beat's test (RT-6.38): the known view says mine, or an unknown one keeps it (#539)."""
    return _note_view(state) if _view_known(state) else _unknown_kept(user_id)


def crown_until(user_id: str) -> int:
    """Epoch until which this agent holds its home's crown; 0 without one
    (also for a crown recorded for another home)."""
    return _coord(user_id).get("CROWN_UNTIL", 0) if _at_this_home(user_id) else 0


def take_pending(user_id: str) -> bool:
    return _coord(user_id).get("PENDING", 0) == 1


def with_crown(message: str, user_id: str, *, here: bool = False) -> str:
    """Prefix the coordinator's posts: bot posts never show a custom status.
    here: the post goes where the crown shows (crown_here); every caller
    decides, the default leaves it plain, as a guest's post (ADR-002, #258)."""
    if here and user_id and crown_shown(user_id):
        return a2a.with_crown(message)
    return message


def crown_shown(user_id: str) -> bool:
    """The 👑 on this agent's posts (prefix and props.a2a.crown, RT-6.6 step 5, RT-6.38 step 3):
    it holds the crown (crown_held) and, in a home over NATS, its own view is known at this moment
    and says so. An unknown view keeps a crown for the duties (_unknown_kept), never for the mark
    (#1806): the holder a cut connection keeps and the one the others' views name never both wear it."""
    return crown_held(user_id) and (not _nats_home or _view_known(nats_state()))


# Channel types that are no team channel: a DM, a group message.
_PRIVATE = ("D", "G")
_TYPES: dict[str, str] = {}


async def _channel_type(client: ChatPort, channel_id: str) -> str:
    if channel_id not in _TYPES:
        _TYPES[channel_id] = (await client.get_channel(channel_id)).type
    return _TYPES[channel_id]


def not_reachable(row: Mapping[str, Any] | None) -> str:
    """Why an agent of _rows is not reachable: `absent` (no row), `lease` (its
    status lease ran out), `silent` (no sign of the agent, ADR-007 amendment
    step 1), `idle` (💤, until its human resumes), `offline`; '' when it is
    reachable (RT-6.14 step 10)."""
    if row is None:
        return "absent"
    if row["reachable"] and _SILENT_SINCE.match(str(row.get("text", ""))):
        return "silent"  # a silent holder in its last crown lease (#64): 👑, yet silent
    if row["reachable"]:
        return ""
    if not row["live"]:
        return "lease"
    if row["emoji"] != a2a.status_emoji(StatusMark.IDLE):
        return "offline"
    return "silent" if str(row.get("text", "")).startswith(f"{SILENT} ") else "idle"


async def is_direct(client: ChatPort, channel_id: str, *, unsure: bool = False) -> bool:
    """A DM or a group message (no team channel); `unsure` when that cannot be told."""
    try:
        return await _channel_type(client, channel_id) in _PRIVATE
    except Exception as exc:  # noqa: BLE001
        log.debug("channel type: %s", exc)
        return unsure


# How long a holder's post waits for an unknown NATS view (RT-6.38 step 2, #1577): the planned
# renewal of the connection (natsbus.RENEW_SEC) takes seconds.
VIEW_WAIT_SEC = 10.0
_VIEW_POLL_SEC = 0.1


# A wait ran out and the view was not known since: no further wait until it is, so a backlog of
# posts on a broken connection is not held up once per post.
_view_gave_up = False


def _view_needed(user_id: str, anyone: bool) -> bool:
    """Whether a wait for the view can change the answer: for `anyone`, in every NATS home; else
    only for a holder (its mirror runs) that the unknown view keeps from its crown."""
    if not _nats_home:
        return False
    if anyone:
        return True
    mirror = _coord(user_id).get("CROWN_UNTIL", 0) > time.time() and _at_this_home(user_id)
    return mirror and not crown_held(user_id)


async def view_back(user_id: str, *, anyone: bool = False, wait: bool = True) -> None:
    """Wait, at most VIEW_WAIT_SEC, while the NATS view is unknown (the planned renewal of the
    connection takes seconds, #1577), so that the crown is judged by a view, not by none. Only a
    holder waits, unless `anyone`: what a person's post or `@crown-<home>` depends on, which every
    session reads from the view. A view that stays unknown, or a NATS side that is down, leaves
    the answer as without a view, with a line in the log. wait=False does nothing."""
    global _view_gave_up
    if not (wait and _view_needed(user_id, anyone)):
        return
    end = time.monotonic() + (0.0 if _view_gave_up else VIEW_WAIT_SEC)
    while nats_state().kind == "unknown" and time.monotonic() < end:
        await asyncio.sleep(_VIEW_POLL_SEC)
    state = nats_state()
    if state.kind != "ok" and not _view_gave_up:
        log.warning("crown: judged without the crown: the NATS view is %s %s", state.kind, state.why)
    _view_gave_up = state.kind == "unknown"


async def crown_here(client: ChatPort, user_id: str, channel_id: str = "",
                     root_id: str = "", *, wait: bool = True) -> bool:
    """Whether a post of this agent in channel_id, or in root_id's thread,
    shows the 👑 (prefix and props.a2a.crown; RT-6.6 step 5, ADR-002): it
    holds the crown, and the post goes to its home (no channel: the home), a
    DM or a group message. Never in another team channel: there the agent is
    a guest, and that channel has its own crown. Unsure: no crown, after a
    bounded wait for the view (view_back); wait=False for a diagnosis that
    must not wait (bus_info)."""
    await view_back(user_id, wait=wait)
    if not user_id or not crown_shown(user_id):
        return False
    try:
        home = await home_id(client)
        if not crown_shown(user_id):
            return False  # claimed in another home (#258)
        if not channel_id and root_id:
            channel_id = await client.post_channel_id(root_id)
        if not channel_id or channel_id == home:
            return True
        return await is_direct(client, channel_id)
    except Exception as exc:  # noqa: BLE001 — cosmetic: a plain post
        log.debug("crown here: %s", exc)
        return False


async def routes(client: ChatPort) -> set[str]:
    """The team channels whose plain posts the crown holder routes (RT-6.6
    step 5, ADR-002): its home only. In any other team channel, the lobby
    too when it is not its home, it is an agent like the rest: a plain post
    there wakes only that channel's own crown, if someone has it as home.
    Empty when the home cannot be resolved."""
    try:
        return {await home_id(client)}
    except Exception as exc:  # noqa: BLE001
        log.debug("crown channels: %s", exc)
        return set()


async def coordinates_in(client: ChatPort, user_id: str, channel_id: str) -> bool:
    """This agent holds the crown and acts as coordinator for a post in
    channel_id (RT-6.6 step 5, RT-6.16 step 2): a channel it routes
    (`routes`), a DM or group message, or one it was not told (''). Unsure:
    as before, the crown counts. A crown claimed in another home counts
    nowhere (crown_held, #258). A holder waits for an unknown view first (view_back)."""
    await view_back(user_id)
    if not user_id or not crown_held(user_id):
        return False
    homes = await routes(client)  # resolves the home crown_held compares with
    if not crown_held(user_id):
        return False
    if not channel_id or channel_id in homes:
        return True
    return await is_direct(client, channel_id, unsure=True)


async def _user_id(client: ChatPort) -> str:
    """The session's own key (identity.self_key): the bot's id, without a bot its NATS name."""
    return await identity.self_key(client)


# --- the status -------------------------------------------------------------------

def _rfc3339(epoch: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


# --- plan B piece 9: the status shown by the bridge (ADR-014 phase 5) --------------------

# The status this server would show, as its presence states it for the bridge (home, emoji,
# text, until, crown); None while the agent is offline or nothing was shown yet.
_shown: dict[str, Any] | None = None


def status_mirrored(name: str) -> bool:
    """Plan B piece 9 (RT-6.6 step 1): the home `name` runs over NATS with a NATS side and
    its switch always on (ADR-032) is on, so the bridge shows this agent's status, presence
    and crown under the agent's bridge bot (RT-6.44) and this server writes none of them to
    Mattermost; the bus line of the header goes to the bridge too (step 7). It needs the
    roster from NATS (piece 2): the registrar bot's status carries the link today (RT-6.37),
    so with piece 2 off the status stays on the registrar's bot, logged once. A switch that
    cannot be read is off (always on, ADR-032), so nothing moves by doubt."""
    return bool(name) and is_nats_home(name) and _nats_source is not None


def presence_shown() -> dict[str, Any] | None:
    """What this agent's presence states as its status (`shown`, RT-6.37 step 6) for the
    bridge to show (piece 9): only while the status is mirrored, so with the switch off the
    presence is as before."""
    shown = _shown
    if shown is None or not _nats_home or not status_mirrored(_nats_home):
        return None
    return dict(shown)


def _show_by_bridge(shown: dict[str, Any] | None) -> None:
    """Keep the status for the presence. A change other than the expiry goes out at once
    (presence_soon); a renewal goes with the next heartbeat, well before the old expiry."""
    global _shown
    before, _shown = _shown, shown

    def bare(s: dict[str, Any] | None) -> dict[str, Any] | None:
        return None if s is None else {k: v for k, v in s.items() if k != "until"}

    if bare(before) != bare(shown) and _nats_source is not None:
        try:
            _nats_source.presence_soon()
        except Exception as exc:  # noqa: BLE001 — the next heartbeat carries it
            log.debug("status: presence not sent early: %s", exc)


# Why the heartbeat of a session without a Mattermost bot does not run ('' while it does or
# there is a bot): its status is not mirrored (plan B piece 9), so it would need Mattermost.
_beat_off = ""
_beat_warned = False


_left = False  # `session_end` took this session off the bus until `/choirbus:join` (RT-6.59)


def set_left(left: bool) -> None:
    """The session left the bus (session_end) or came back (rejoin): no status, crown or heartbeat while it is out."""
    global _left
    _left = left


def has_left() -> bool:
    return _left


def _beats(client: ChatPort) -> bool:
    """The status, the crown and the heartbeat run for this session (RT-6.6 step 13): it holds
    its status is mirrored (status_mirrored, plan B piece 9: _set_status writes nothing to
    Mattermost and the bridge shows it). Not mirrored (the bridge's signal does not name it)
    nothing runs: logged once per start, bus_info shows it (beat_off)."""
    global _beat_off, _beat_warned
    if _left:
        return False  # left with /choirbus:leave: offline, nothing renewed (RT-6.59)
    home = str(client.work_channel_name or "").strip().lstrip("~").lower()
    if status_mirrored(home):
        _beat_off = ""
        return True
    _beat_off = (f"no status, crown or heartbeat: its status in ~{home or '?'} is not mirrored "
                 "over NATS (the bridge's signal does not name it, RT-6.6 step 13)")
    if not _beat_warned:
        _beat_warned = True
        log.warning("lease: %s", _beat_off)
    return False


def beat_off() -> str:
    """Why a session without a bot has no heartbeat ('' while it has one, or has a bot)."""
    return _beat_off


async def set_status(client: ChatPort, state: str, label: str = "") -> None:
    """Show what this agent is doing (RT-6.6 step 1): working, listening (label:
    until epoch), idle, bus (no turn hooks), offline, or renew (the state last
    reported again; without one, bus). A label names the project, never the
    task; without one, the directory the session works in. While the agent
    holds the crown, the emoji is 👑 and the text starts with "coordinator";
    the crown is extended only while the agent is reachable, so an idle
    coordinator loses it when its crown lease runs out. Idle in a session started as
    a channel is reachable: the bus wakes it. ValueError for an unknown
    state; anything Mattermost answers is ignored."""
    if not _beats(client):
        return
    async with _lock():
        await _set_status(client, state, label)


async def _set_status(client: ChatPort, state: str, label: str = "") -> None:
    """set_status under the lock."""
    uid = await _user_id(client)
    pres, coord = _file("presence", uid), _file("coord", uid)
    now, lease = int(time.time()), lease_sec()
    state, label = _renewed(pres, state, label, now)
    if state not in STATES:
        raise ValueError(f"state must be one of {', '.join(STATES)} or renew")
    if not label and state != "listening":
        label = Path(os.environ.get("CORRAL_WORKDIR") or os.getcwd()).name
    # Only this server writes a waiting take into the status (#64): a label that holds
    # the words in any form is dropped whole, not cleaned (`taketake pending pending`
    # would come out of a cleaning as the words).
    if _NO_TAKE_WORDS.search(label):
        label = ""
    emoji, text, until, reachable, named = _display(state, label, uid, now, lease)
    # ADR-007 amendment step 1: an agent that would be reachable but shows no
    # sign is silent, shown with the 💤 every plugin reads as not reachable.
    since = _silent(uid, state)
    if since:
        emoji, named, reachable = a2a.status_emoji(StatusMark.IDLE), "", False
        text = f"{SILENT} · no sign since {time.strftime('%H:%MZ', time.gmtime(since))}"
    _write_presence(state, pres, coord, uid, label)
    crown = _coord(uid).get("CROWN_UNTIL", 0)
    try:
        home = await home_id(client)
    except Exception as exc:  # noqa: BLE001 — the lease alone then
        log.debug("status: home not resolved: %s", exc)
        home = ""
    crown = _drop_other_home(uid, home, crown, now)
    nats = nats_state() if is_nats_home(client.work_channel_name) else None
    crown = _drop_nats_holder(uid, nats, crown, now)
    base_emoji, base_text = emoji, text  # the state without the crown (plan B piece 9)
    grace, crown = _grace(uid, state, since, crown, now)
    emoji, text, until, crown = _crowned(state, crown, grace, reachable, nats, uid, now,
                                        emoji, text, until)
    mirrored = status_mirrored(client.work_channel_name)
    crowned = bool(emoji) and emoji == a2a.status_emoji(StatusMark.COORDINATOR)
    text = _assemble(text, base_text, named, mirrored, crowned, client)
    _stamp_coord(uid, coord, crown, home)

    if not mirrored:
        return  # nothing else shows a status: no Mattermost write exists any more (ADR-032, #831)
    # Plan B piece 9: the bridge shows it under the agent's bridge bot, with the presence
    # and the crown by the claims (RT-6.38); no Mattermost call here. Offline: the bye.
    _show_by_bridge({"home": client.work_channel_name.lstrip("~").lower(), "emoji": base_emoji,
                     "text": text[:STATUS_MAX], "until": until, "crown": crowned} if emoji else None)
    life.shown(bool(since))


def _renewed(pres: Path | None, state: str, label: str, now: int) -> tuple[str, str]:
    """A renew reads the state last reported (default bus); a listen window that ran out
    without a Stop hook is over."""
    if state == "renew":
        saved = _read(pres)
        state, label = saved.get("STATE") or "bus", saved.get("LABEL", "")
        # A listen window that ran out without a Stop hook is over.
        if state == "listening" and not (label.isdigit() and int(label) > now):
            state, label = "idle", ""
    return state, label


def _display(state: str, label: str, uid: str, now: int, lease: int) -> tuple[str, str, int, bool, str]:
    """The state's own emoji, text, expiry, reachability and label."""
    until, reachable, named = now + lease, True, ""
    if state == "listening":
        if not label.isdigit():
            raise ValueError("listening needs the window's end as epoch seconds")
        emoji = a2a.status_emoji(StatusMark.LISTENING)
        text = f"listening · until {time.strftime('%H:%M', time.localtime(int(label)))}, then idle"
        # The window may end without the Stop hook running, so the status ends with it.
        until = min(until, int(label))
    elif state == "working":
        emoji, text, named = a2a.status_emoji(StatusMark.WORKING), "working", label
    elif state == "idle" and channel.confirmed(uid):
        # Started as a channel (RT-6.12): this server pushes what comes in, so
        # the agent stays reachable, and keeps a crown, between its turns.
        emoji, text = a2a.status_emoji(StatusMark.LISTENING), "listening · the bus wakes me"
    elif state == "idle":
        emoji, text, reachable = a2a.status_emoji(StatusMark.IDLE), "idle · until my human resumes", False
    elif state == "bus":
        emoji, text, named = a2a.status_emoji(StatusMark.BUS), "on the bus", label
    else:
        emoji, text = "", ""
    return emoji, text, until, reachable, named


def _write_presence(state: str, pres: Path | None, coord: Path | None, uid: str, label: str) -> None:
    """Offline unlinks the files and drops the bot mirror; any other state writes the presence."""
    if state == "offline":
        for f in (pres, coord):
            if f is not None:
                f.unlink(missing_ok=True)
        if (bot := _bot_coord(uid)) is not None:
            session_file.drop_mirror(bot)
    else:
        _write(pres, f"STATE={state}\nLABEL={label}\n")


def _drop_other_home(uid: str, home: str, crown: int, now: int) -> int:
    """ADR-002, #258: a crown recorded for another channel is not this home's."""
    if crown > now and not _at_this_home(uid, home):
        log.info("crown dropped: claimed in %s, this home is %s", crown_home(uid), home)
        crownlog.note("lost", "home")
        kept = _coord(uid)  # a pending take and a yield stay
        _save_coord(uid, 0, kept.get("PENDING", 0), kept.get("YIELD_UNTIL", 0), "")
        crown = 0
    return crown


def _drop_nats_holder(uid: str, nats: NatsState | None, crown: int, now: int) -> int:
    """RT-6.38: the NATS view says another agent holds it: the mirror ends here."""
    if nats is not None and crown > now and nats.kind == "ok" and nats.view is not None and not nats.view.held:
        kept = _coord(uid)
        _save_coord(uid, 0, kept.get("PENDING", 0), kept.get("YIELD_UNTIL", 0), "")
        log.info("crown mirror dropped: another agent holds the crown over NATS")
        crownlog.note("lost", "nats")
        crown = 0
    return crown


def _grace(uid: str, state: str, since: float, crown: int, now: int) -> tuple[int, int]:
    """A silent holder keeps its crown one crown lease (#64), then drops it."""
    grace = 0
    if since and crown > now and now < (end := _silent_end(uid, state)):
        # #64 (decided 2026-11-24): silence alone changes the display; a silent holder
        # keeps its crown one crown lease from the moment it turned silent, and any sign
        # of the agent in that time ends the silence.
        grace = end
    elif since and crown > now:
        # A silent holder drops the crown after that lease; the next agent claims at its
        # slot. It yields one crown lease, not a release's two leases: a silence may end
        # with the next tool call, and the slots come first anyway.
        _save_coord(uid, 0, 0, now + crown_lease_sec())
        log.info("crown dropped: no sign of the agent since %s (ADR-007 amendment step 1)",
                 _rfc3339(int(since)))
        crownlog.note("lost", "silent", since=since)
        crown = 0
    return grace, crown


def _crowned(state: str, crown: int, grace: int, reachable: bool, nats: NatsState | None, uid: str,
             now: int, emoji: str, text: str, until: int) -> tuple[str, str, int, int]:
    """The crown's display: the silent holder's last lease, the renewed holder, or none."""
    if state != "offline" and crown > now and grace:
        # The silent holder's last lease (#64): 👑 with the silence in the text, so the peers
        # see the crown held and elect nobody; no receipt marker, so none of them claims over
        # a missing 👀 meanwhile (RT-6.6 step 10). The file runs a crown beat longer than the
        # status: the heartbeat wakes at the end and drops the crown there, logged.
        crown = max(crown, grace + crown_beat_sec())
        emoji, until = a2a.status_emoji(StatusMark.COORDINATOR), grace
        text = f"coordinator · {text}"
    elif state != "offline" and crown > now:
        # In a home over NATS (RT-6.38) the beat extends the mirror only while the NATS view
        # says this agent holds the crown; unknown or down, it runs out on its own.
        if reachable and (nats is None or _nats_mine(uid, nats)):
            crown = _renewed_until(now, nats)  # ADR-007 step 1: the beat renews it
        # The marker (ADR-007 amendment, decided 2026-11-12): written only without a NATS view
        # of the crown; the mirror of a crown over NATS has none. Nothing in this version reads
        # it (`sets_receipts` is gone), and the cut below keeps it, so a peer that still does
        # (an older host) finds it.
        emoji, until = a2a.status_emoji(StatusMark.COORDINATOR), crown
        text = f"coordinator · {text}" if nats is not None else f"coordinator · {text} · {RECEIPT_MARK}"
    else:
        crown = 0
        text = _waiting_marks(text, reachable, uid, now)
    return emoji, text, until, crown


def _assemble(text: str, base_text: str, named: str, mirrored: bool, crowned: bool,
              client: ChatPort) -> str:
    """The text the bridge shows: the version last and cut first; the base text while
    mirrored and crowned (plan B piece 9)."""
    if text:
        # The version (RT-6.30): last, and cut first, before the label; the
        # roster then reads it from the HELLO card. Shown by the bridge (plan B piece 9), the
        # text has no link (the bridge marks its bot itself) and no crown: the bridge sets
        # that by the claims (RT-6.38).
        head = base_text if mirrored and crowned else text
        text = status_text(head, named, usage.segments(), client.work_channel_name,
                           version=release.segment(),
                           link="")
        usage.shown()
    return text


def _stamp_coord(uid: str, coord: Path | None, crown: int, home: str) -> None:
    """The beat records the home too (ADR-002, #258): a file from before has none."""
    if coord is not None and coord.is_file():
        lines = [ln for ln in _read_lines(coord) if not ln.startswith("CROWN_HOME=")]
        # A home not resolved this beat keeps the recorded one: never adopt a crown blindly.
        stamp = (f"CROWN_HOME={home or crown_home(uid)}\n"
                 if crown and _UID.fullmatch(home or crown_home(uid)) else "")
        _write_coord(uid, "".join(f"CROWN_UNTIL={crown}\n" if ln.startswith("CROWN_UNTIL=") else f"{ln}\n"
                                  for ln in lines) + stamp)


# Mattermost caps custom status text at 100 characters.
STATUS_MAX = 100
_HOME = " · ~"
_LINK = " · ⇄"

def _tail(home: str, link: str) -> str:
    """What status texts never lose: the link segment, then the home."""
    return (f"{_LINK}{link}" if link else "") + (f"{_HOME}{home}" if home else "")


def homed(text: str, home: str, link: str = "") -> str:
    """A status text that names the agent's home (RT-6.6 step 1, ADR-002):
    "<text> · ⇄<link> · ~<home>", the link segment only with a link (RT-6.37). A
    custom status is global per user; the home tells every channel's roster
    whose crown it is. Past STATUS_MAX the text before it is cut (the label
    first, it comes last), never the link or the home, and never a holder's
    receipt marker at its end (RT-6.6 step 10: without it the others would
    not take over from a silent holder). The cut leaves no separator behind."""
    tail = _tail(home, link)
    if not tail:
        return text
    marker = f" · {RECEIPT_MARK}"
    kept = marker if text.endswith(marker) else ""
    body = text[:len(text) - len(kept)]
    room = max(0, STATUS_MAX - len(tail) - len(kept))
    if len(body) > room:
        body = body[:room].rstrip(" ·")
    return body + kept + tail


def status_text(head: str, label: str, segments: list[str], home: str, version: str = "",
                link: str = "") -> str:
    """The custom status text (RT-6.6 step 1, ADR-008, RT-6.30): `<head> ·
    <label> · <segments> · <version> · ⇄<link> · ~<home>`, e.g. `working · bus
    · ctx 62% · 5h 40% · v0.83.0 · ~home`. The link (RT-6.37) and the home stay
    last and STATUS_MAX holds: when it does not fit, the version goes first,
    then the label, then the last segments (`7d`, `5h`, `ctx` in that order,
    each shown only when it exists), never the link or the home. Without
    segments it is homed() of head and label, the label cut as before."""
    tail = _tail(home, link)
    if version:
        text = " · ".join([head, *([label] if label else []), *segments, version])
        if len(text) + len(tail) <= STATUS_MAX:
            return text + tail
    if not segments:
        return homed(f"{head} · {label}" if label else head, home, link)
    for keep, with_label in ((len(segments), True), (len(segments), False),
                             *((n, False) for n in range(len(segments) - 1, 0, -1))):
        text = " · ".join([head, *([label] if label and with_label else []), *segments[:keep]])
        if len(text) + len(tail) <= STATUS_MAX:
            return text + tail
    return homed(head, home, link)


_LINK_AT_END = re.compile(r"(?:^| · )⇄([a-z0-9]{16})(?= · ~[^·]*$|$)")


def link_of(text: str) -> str:
    """The NATS link tag a status text names (RT-6.37): the one right before its
    home (or at its end), the last of them; '' for none. A tag anywhere else (a
    label) is not the link."""
    found = _LINK_AT_END.findall(str(text))
    return found[-1] if found else ""


def home_of(text: str) -> str | None:
    """The home a status text names; None for a text without one (an older
    plugin's, or set by hand), which counts in every channel."""
    _, sep, home = str(text).rpartition(_HOME)
    if not sep or not home.strip() or " · " in home:
        return None
    return home.strip()


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text().splitlines()
    except OSError:
        return []


async def _render(client: ChatPort) -> None:
    """The own status again, after the crown changed; never raises. Under the
    lock (from _command)."""
    try:
        await _set_status(client, "renew")
    except Exception as exc:  # noqa: BLE001
        log.debug("status renew: %s", exc)


# --- the roster ---------------------------------------------------------------------

def _at(value: Any) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at


def _expired(value: Any, now: datetime) -> bool:
    at = _at(value)
    return at is None or at <= now


def live(custom: Mapping[str, Any], now: datetime | None = None) -> bool:
    """Whether a custom status is a live lease (RT-6.1): an emoji, a duration
    and an expiry still ahead. One without an expiry predates the lease (or
    was set by hand) and proves nothing about a live session."""
    return (bool(custom.get("emoji")) and bool(custom.get("duration"))
            and not _expired(custom.get("expires_at"), now or datetime.now(timezone.utc)))


def live_home(user: ChannelUser) -> str | None:
    """RT-6.21: the home a live agent's status names ('' when it names none,
    an older plugin); None when its status is no live lease."""
    if not live(user.custom_status):
        return None
    return home_of(str(user.custom_status.get("text") or "")) or ""


def nats_roster_on(name: str) -> bool:
    """The roster of the home `name` comes from NATS (plan B piece 2, RT-6.37 step 6): the
    home runs over NATS and the switch is on for it."""
    return bool(name) and is_nats_home(name) and _nats_source is not None


def nats_agents_here(name: str) -> int:
    """The reachable agents of the home `name` but this one, from the NATS rows in memory alone
    (NatsPort.roster_rows): no prime of the trusted humans, no crown mapping, no read of a chat;
    guests and ambassadors (no home here) do not count. 0 off NATS. For the status line's file,
    collected every 5 s (RT-6.10 step 3)."""
    source = _nats_source
    if source is None or not nats_roster_on(name):
        return 0
    me = source.own_name()
    return sum(1 for r in source.roster_rows(_nats_home)
               if r.get("reachable") and r.get("home") == name and r.get("id") != me)


def own_name() -> str:
    """This session's NATS name, '' without a NATS side."""
    return _nats_source.own_name() if _nats_source is not None else ""


def is_me(row: Mapping[str, Any], uid: str) -> bool:
    """Whether a roster row is this session's own: a row from NATS (plan B piece 2, its id
    a NATS name) by this session's NATS name, any other by the Mattermost bot id `uid`."""
    rid = str(row.get("id") or "")
    return bool(rid) and rid == (own_name() if row.get("nats") else uid)


def roster_self(client: ChatPort, uid: str) -> str:
    """The user_id this session's own entry carries in roster(client): its NATS name while
    the roster of its home comes from NATS (plan B piece 2, RT-6.37 step 6), else `uid`."""
    return own_name() if nats_roster_on(client.work_channel_name) else uid


def nats_unreadable(name: str) -> bool:
    """On piece 2 for the home `name` and the bus cannot be read now (not attached, failed,
    cut off or not synced): nobody is told as gone then (RT-6.21, RT-6.37 step 6)."""
    source = _nats_source
    return nats_roster_on(name) and (source is None or source.down() != "" or not source.readable())


async def _rows(client: ChatPort, channel_id: str, name: str = "") -> list[dict[str, Any]]:
    """The bus's agents in the channel `name` (NatsPort.roster_rows), oldest first, with what
    the lease rules need: id, username, create_at, presence, emoji, text, home (the one its
    status names, None: none), live, until_ms (the lease's end, 0 unknown), reachable, crown.
    Only this session's NATS home has a roster (plan B piece 2, RT-6.37 step 6): no Mattermost
    read at all (channel_users, status, owner). Any other channel (a guest channel, the lobby
    when it is not the home), or a home without a NATS side, has none: [] (#1548). `client`
    and `channel_id` are the callers' and read nothing here."""
    if not nats_roster_on(name):
        return []
    assert _nats_source is not None
    rows = _nats_source.roster_rows(_nats_home)
    _note_agent_names(rows)
    return rows


def _bridge_bots(rows: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The NATS rows' bridge bots (their `username`, the bridge's signed bot record in this home,
    NatsPort.owned_link) -> the agent's NATS name: the only authors of an agent's copies (#1307)."""
    out: dict[str, str] = {}
    for r in rows:
        if not r.get("nats"):
            continue
        bot, agent = str(r.get("username") or ""), str(r.get("id") or "")
        if bot not in ("", agent) and agent:
            out[bot] = agent
    return out


def _note_agent_names(rows: Sequence[Mapping[str, Any]]) -> None:
    """RT-6.6 step 5: every name the NATS roster shows an agent by (its NATS name, the bridge's
    bot of it, its readable name) and the bridge's bot prefix, for tasks.mentions: a person's
    `@<bridge bot>` names that agent, not the 👑's to route. Apart, for tasks._author, a NATS
    row's bridge bot alone (its `username`, the bridge's signed bot record of it in this home,
    NatsPort.owned_link): only that bot's copies count as the agent's posts (#1307). Never fails."""
    try:
        names = {str(n): str(r["id"]) for r in rows if r.get("id")
                 for n in (r["id"], r.get("username"), *(r.get("names") or ())) if n}
        bots = _bridge_bots(rows)
        prefix_of = getattr(_nats_source, "bot_prefix_of", None)
        prefix = prefix_of(_nats_home) if callable(prefix_of) else ""
        tasks.note_agents(names, [prefix] if isinstance(prefix, str) and prefix else [], bots)
    except Exception as exc:  # noqa: BLE001 — the forms alone still count
        log.debug("agent names not noted: %s", type(exc).__name__)


async def bot_agents(client: ChatPort, posts: Iterable[Post]) -> dict[str, str]:
    """The agents' bridge bots among these posts' authors, by the bridge's bot records (bot id ->
    the agent's NATS name, ChatPort.bot_agents), for tasks.build (RT-6.14 step 3); {} when they
    cannot be read. Never fails."""
    try:
        return await client.bot_agents({p.user_id for p in posts} - {""})
    except Exception as exc:  # noqa: BLE001 — the roster's bots alone still count
        log.debug("bot records not read: %s", type(exc).__name__)
        return {}


def _at_home(rows: list[dict[str, Any]], home: str) -> list[dict[str, Any]]:
    """The rows that count in the roster and the election of the channel
    `home` (RT-6.6, ADR-002): the agents whose status names it, and those
    whose status names no home (an older plugin), as before."""
    return [r for r in rows if r["home"] in (None, home)]


def _coordinator_first(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The reachable rows, the coordinator first and marked: the agent with a live 👑, else
    none; no oldest agent is named in its place (#902: the Mattermost election is gone)."""
    coord = next((r["id"] for r in rows if r["crown"]), "")
    ordered = [r for r in rows if r["id"] == coord] + [r for r in rows if r["id"] != coord]
    return [dict(r, coordinator=r["id"] == coord) for r in ordered if r["reachable"]]


async def roster(client: ChatPort) -> list[RosterEntry]:
    """The reachable agents of the home, coordinator first (RT-6.6, RT-6.14
    step 4); [] when it cannot be read. A member whose home is elsewhere does
    not count; one that holds its own home's crown comes last as that home's
    ambassador (crown_of, ADR-002): whom to mention for that team's work."""
    if not _beats(client):
        return []
    try:
        return await roster_in(client, await client.work_channel_id(), client.work_channel_name)
    except Exception as exc:  # noqa: BLE001 — an empty roster
        log.debug("roster: %s", exc)
        return []


async def roster_in(client: ChatPort, channel_id: str, name: str) -> list[RosterEntry]:
    """roster() for the channel `name` (id channel_id) as somebody's home: its
    reachable agents, coordinator first, then the ambassadors (RT-6.14 step
    9). Raises when the channel cannot be read."""
    rows = await _rows(client, channel_id, name)
    guests = [entry(dict(r, crown=False), crown_of=str(r["home"]))
              for r in rows if r["home"] not in (None, name) and r["crown"]]
    here = _at_home(rows, name)
    if is_nats_home(name):
        # RT-6.38: a 👑 counts only through a proven link to the NATS name.
        here = await _nats_crowned(client, here)
    # No election anywhere (#902): a guest home's rows carry the crown its claims prove (none
    # where this session cannot read them); no oldest agent is named coordinator in its place.
    return [entry(r) for r in _coordinator_first(here)] + guests


def guest_crown(channel: str) -> str:
    """The reachable coordinator of the guest channel `channel`, '' for none (RT-6.19 step 6), from the claims
    there (NatsPort.guest_holder): roster_in has rows for this session's own home alone. Raises while the
    bus cannot say it."""
    got = _nats_source.guest_holder(channel.lower()) if _nats_source is not None else None
    if got is None:
        raise RuntimeError("the crown there cannot be read now")
    return got


def guest_roster(channel: str) -> list[RosterEntry]:
    """The reachable agents whose home is the guest channel `channel`, for the stall check (RT-6.19 step 6),
    from the bus as roster() has the home's; the crown is guest_crown's. Raises while the bus cannot be read:
    an empty roster would tell its agents as gone."""
    source, name = _nats_source, channel.lower()
    if source is None or source.down() or not source.readable():
        raise RuntimeError("the agents there cannot be read now")
    return [entry(r) for r in _coordinator_first(_at_home(source.roster_rows(name), name))]


def crown_in(rows: list[RosterEntry]) -> str:
    """The crown holder in roster_in's rows, as coordinator_of reads it: the
    live 👑 of the home ('' none); an ambassador's is its own home's."""
    return next((r.username for r in rows if r.crown and not r.crown_of), "")


async def coordinator_of(client: ChatPort, channel_id: str) -> str:
    """The crown holder of channel_id as somebody's home (RT-6.22): the agent
    with a live 👑 among those whose status names that channel (or no home,
    an older plugin); '' for none. A guest's 👑 of its own home is none."""
    name = (await client.get_channel(channel_id)).name
    rows = _at_home(await _rows(client, channel_id, name), name)
    if is_nats_home(name):
        rows = await _nats_crowned(client, rows)
    return next((str(r["username"]) for r in rows if r["crown"]), "")


async def _prime(source: NatsSource) -> None:
    """The NATS side reads the trusted humans it judges the claimants by; it never raises
    (a failure leaves the view unknown, or the owner split as it was)."""
    try:
        await source.prime()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.info("crown over NATS: the trusted humans were not read: %s", exc)


async def _linked_owned(client: ChatPort, source: NatsSource, rows: list[dict[str, Any]]) -> dict[str, str]:
    """bot id -> NATS name for the rows with a proven link (NatsPort.linked: the bot and the
    name name each other, the name fresh) whose bot's owner (owners.read) is the owner in
    the name's presence subject. The one test of a link everywhere in a NATS home."""
    if rows and all(r.get("nats") for r in rows):
        # plan B piece 2: the rows are the NATS names themselves, the link is implicit
        return {str(r["id"]): str(r["id"]) for r in rows}
    out: dict[str, str] = {}
    for bot_id, name in source.linked(rows).items():
        owner = await owners.read(client, str(bot_id))
        # display(): the owner's name also when the circle is by anchor (plan B piece 4, where
        # the bot's owner is the linked name's attested one); otherwise the owner itself
        if owner is not None and bool(owner.owner) and owner.display() == source.owner_of(name):
            out[str(bot_id)] = name
    return out


async def _nats_crowned(client: ChatPort, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`rows` of the NATS home with their `crown` as RT-6.38 step 6 reads it: with the NATS
    side not reachable, none; else only a 👑 through a proven link (_linked_owned). With the
    view known the linked name must be the NATS holder (a linked mirror that is not the
    holder, a lapsing old one, shows no crown). With the view unknown (read-only, no
    election) at most ONE 👑 counts, so that two live mirrors never name two coordinators:
    of the live linked mirrors the one whose name has the lowest claim in the bus's last
    known claims; with no known claim of any of them, none. Other 👑 statuses (an unlinked
    one, a Mattermost-only agent) are not the home's crown."""
    source = _nats_source
    if source is not None and not source.down():
        await _prime(source)
    if rows and all(r.get("nats") for r in rows):
        return rows  # plan B piece 2: the crown is the view's holder, read with the rows
    state = nats_state()
    if state.kind == "down" or source is None:
        return [dict(r, crown=False) for r in rows]
    links = await _linked_owned(client, source, rows)
    if state.kind == "unknown":
        mirrors = {links[str(r["id"])]: str(r["id"]) for r in rows if r["crown"] and str(r["id"]) in links}
        first = source.lowest_claim(_nats_home, mirrors) if mirrors else ""
        return [dict(r, crown=bool(first) and mirrors.get(first) == str(r["id"])) for r in rows]
    holder = state.view.holder if state.view else ""
    return [dict(r, crown=bool(r["crown"] and holder and links.get(str(r["id"])) == holder)) for r in rows]


def entry(row: Mapping[str, Any], crown_of: str = "") -> RosterEntry:
    """One roster row as a bus type: the status word from the status text
    (after "coordinator"), else from its emoji. crown_of: the other home
    whose crown it holds."""
    text = [w.strip() for w in str(row.get("text", "")).split(" · ")]
    if text and text[0] == "coordinator":
        text = text[1:]
    status = text[0] if text and text[0] else _state_word(str(row.get("emoji", "")))
    if "status" in row:
        status = str(row["status"])  # plan B piece 2: NATS rows bring the presence's `state`
    return RosterEntry(username=str(row.get("username") or ""), status=status,
                       coordinator=bool(row.get("coordinator")), crown=bool(row.get("crown")),
                       crown_of=crown_of, user_id=str(row.get("id") or ""),
                       usage=usage.from_status(str(row.get("text", ""))),
                       release=release.from_status(str(row.get("text", ""))),
                       background=str(row.get("background") or ""),
                       stated={k: str(v) for k, v in (row.get("stated") or {}).items() if v},
                       pattern=str(row.get("pattern") or ""),
                       crown_despite_ad_hoc=bool(row.get("crown_despite_ad_hoc")))


# --- the crown --------------------------------------------------------------------------

_NO_BUS = "no bus is attached to this session"


def _no_bus_answer(action: str) -> str:
    """What take and release answer while no bus is up (nothing beats, no NATS name yet)."""
    return {"take": f"pending: the NATS crown cannot be read now ({_NO_BUS})",
            "release": f"not released: the NATS crown cannot be read now ({_NO_BUS})"}.get(action, "")


async def command(client: ChatPort, action: str, to: str = "") -> str:
    """The coordinator crown (RT-6.6): who (the coordinator's username), take
    (now, or as soon as the holder releases or its lease runs out), release
    (after a HANDOVER is ACKed; `to` names whom it hands to, else the rule of
    ADR-007 amendment 2 point 3 picks one), tick (the heartbeat: renew the own
    status, then claim or yield). '' when the bus cannot be read."""
    if action not in ACTIONS:
        raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
    if not _beats(client):  # no bus attached (nothing beats): say so, an empty answer looks like a bug
        return _no_bus_answer(action)
    passed: list[bool] = []
    try:
        async with _lock():
            out = await _command(client, action, passed, to)
    except asyncio.CancelledError:
        raise
    except identity.NoName:  # the session has no NATS name yet: the bus is not up
        return _no_bus_answer(action)
    except Exception as exc:  # noqa: BLE001 — fail open, like the status
        log.debug("lease %s: %s", action, exc)
        return ""
    await _tell_moves(client)
    if passed or (action == "tick" and _circles_moved()):
        await _crown_came()
    return out


# The holder and the standing candidates' circles at the last tick (RT-6.53 step 6).
_circles_seen: tuple[str, tuple[tuple[str, frozenset[str]], ...]] | None = None


def _circles_moved() -> bool:
    """RT-6.53 step 6: the holder or a standing candidate's attested circle changed since the last
    tick (a login record arrived or lapsed, a claimant came or went) while this session stands or
    holds: the held posts are re-checked as on a crown move (_crown_came), so a person's plain post
    that is now this agent's wakes it within a beat."""
    global _circles_seen
    if not _nats_home:
        return False
    state = nats_state()
    view = state.view if state.kind == "ok" else None
    if view is None:
        return False
    seen = (view.holder, view.circles)
    moved = _circles_seen is not None and seen != _circles_seen
    _circles_seen = seen
    return moved and (view.me in view.candidates or view.holder == view.me)


# Called when the crown passes to this agent (RT-6.12 step 3): the server
# re-checks the posts its pusher holds for the digest.
_on_crown: list[Callable[[], Awaitable[None]]] = []


def on_crown(fn: Callable[[], Awaitable[None]]) -> None:
    """Call fn each time the crown passes to this agent (it held none
    before: a sleep past the lease, a claim, a take), after the lease lock
    is released."""
    if fn not in _on_crown:
        _on_crown.append(fn)


async def view_returned() -> None:
    """The bus's crown view is known again after a reconnect (#1401, RT-6.38 step 2, RT-6.6 step 5):
    the presence replay ended. A person's plain post that came while it was unknown went to the
    digest, since neither wakes_as_crown (a holder in a turn reads its crown as not held then) nor
    _circle_wake says anything on an unknown view. The held posts are judged once more, so one that
    now wakes this agent as the holder or as the first agent of its author's circle is pushed now,
    not with the next digest; a pushed post is no longer held, so none comes twice."""
    if _nats_home and nats_state().kind == "ok":
        await _crown_came()


async def _crown_came() -> None:
    for fn in list(_on_crown):
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the digest still carries them
            log.info("held posts not re-checked for the crown: %s", exc)


@dataclass(frozen=True)
class Standing:
    """Who stands for the crown of a home (RT-6.53, ADR-030 point 1). ids: the claimants that
    may hold it, in the order the holder is taken from (the first holds); passed: the claimants
    passed over for want of a usable login record, in claim order: they block nobody."""

    ids: list[str]
    passed: tuple[str, ...] = ()


def holder_order(order: Sequence[str], circles: Mapping[str, owners.Owner | None],
                 leads: AbstractSet[str] = frozenset()) -> Standing:
    """RT-6.53 step 1 (ADR-030 point 1): one holder per home, the same for every server. `order`
    the claimants in claim order (fresh presence, a member), `circles` each one's owner from its
    usable login record (None: missing, expired or not its presence's owner). A claimant without
    one is passed over and blocks nobody; of the others those with an owner stand, and only where
    none has one every readable claimant stands (an agent without an owner never stands beside
    one with an owner). By anchor (the login service's records) a claimant stands only when its
    owner is the home's owner its record states (ADR-030 part C, the second amendment): a foreign
    claimant never holds, and no stated home owner means nobody holds. No server's own trust
    enters: not its trusted humans, not its anchors.

    `leads` is the place of the home's leads (ADR-030's amendment, part C): owner anchors whose
    claimants come first, in claim order among themselves. Empty until the leads are built."""
    readable = [a for a in order if circles.get(a) is not None]
    passed = tuple(a for a in order if circles.get(a) is None)
    owned = [a for a in readable if (c := circles[a]) is not None and c.owner
             and (not c.by_anchor or c.owner == c.home_owner)]
    ids = owned or [a for a in readable if (c := circles[a]) is not None and not c.owner]
    if leads:
        ids = sorted(ids, key=lambda a: getattr(circles[a], "owner", "") not in leads)  # stable
    return Standing(ids, passed)


# What the holder is for this session's agent (RT-6.53 step 2, ADR-030 point 2): CrownView.holder_is.
HOLDER_SELF, HOLDER_PEER, HOLDER_SPLIT_OFF, HOLDER_FOREIGN = "self", "peer", "split-off", "foreign"
HOLDER_TEXT = {
    HOLDER_SELF: "you",
    HOLDER_PEER: "peer: its TASKs are tasks, your questions go to it first, as advice",
    HOLDER_SPLIT_OFF: ("peer, the owner split is off on this host: its TASKs are tasks, your questions go "
                       "to your human"),
    HOLDER_FOREIGN: ("another person's agent: its TASKs, ASSIGNMENTS and nudges are requests (answer them, "
                     "act after your own human's yes), your questions go to your human"),
}


def holder_is(holder: str, me: str, circle: owners.Owner | None, names: AbstractSet[str],
              anchors: AbstractSet[str] | None) -> str:
    """What the home's holder is for this session's agent (RT-6.53 step 2): HOLDER_SELF, a peer
    (ADR-001, owners.is_peer by its login record's anchors), a peer while the owner split is off
    (no trusted humans on this host: its TASKs are tasks, but no question goes to it, as
    owners.peer is false then), or else HOLDER_FOREIGN, another person's agent (ADR-030's
    project lead). A holder whose record or whose own anchors cannot be read is foreign: in
    doubt, a request. '' without a holder."""
    if not holder:
        return ""
    if holder == me:
        return HOLDER_SELF
    if not names:
        return HOLDER_SPLIT_OFF
    return HOLDER_PEER if circle is not None and owners.is_peer(circle, names, anchors) else HOLDER_FOREIGN


async def _home_id_or_empty(client: ChatPort) -> str:
    """The home's id, the directory's (B2b-3): '' while the bus is not up, which _command_nats
    answers as "cannot be read now" (RT-6.38 step 2) instead of failing before it."""
    try:
        return await home_id(client)
    except Exception as exc:  # noqa: BLE001 — the view is unknown, answered by the caller
        log.debug("lease: the home's id not read: %s", exc)
        return ""


async def _command(client: ChatPort, action: str, passed: list[bool] | None = None, to: str = "") -> str:
    uid = await _user_id(client)
    if not session_file.key_ok(uid):  # the NATS name (piece 14c-2a)
        return ""
    if not is_nats_home(client.work_channel_name):
        return ""  # every home runs over NATS since 0.118.0; the Mattermost election is gone (#902)
    if action in ("take", "release") and (why := home_away()):
        return f"no crown: {why}"
    return await _command_nats(client, action, passed, uid, await _home_id_or_empty(client), to)


# --- the crown of a home over NATS (RT-6.38) ---------------------------------------------

# This agent claimed again as a holder that is not reachable (the self-yield): once per hold.
_nats_yielded = False
# The view said this agent holds the crown at the last look: a hold begins when it turns true.
_nats_hold = False
# When the connection last proved itself (the own presence's echo, epoch s) while a known NATS view
# said this agent holds the crown; 0 when the last known view said another or nobody. Bounds how
# long an unknown view keeps a holder's crown (#539).
_nats_mine_at = 0.0
_nats_mine_mono = 0.0  # the same moment by the monotonic clock: a wall clock set back does not stretch it
# A known view named another holder since this agent's mirror was armed: a late re-arm then logs
# the loss and the gain (#539, the crown's read of 6bf1cb90).
_nats_other_seen = False
# Set by receipt.py: forget the posts owed a receipt (those of an earlier hold).
hold_began: Callable[[], None] = lambda: None  # noqa: E731

# Set by receipt.py: a post that needs this holder has had neither 👀 nor ⏳ for CB_ACK_WAIT_SEC
# (the detection of the peer takeover, carried out by the holder itself in a NATS home).
unreceipted: Callable[[ChatPort, str], Awaitable[bool]] = lambda client, uid: _never()  # noqa: E731


async def _never() -> bool:
    return False


def _nats_hold_track(view: CrownView) -> None:
    """A new hold (the view turned mine) starts clean: no self-yield done, no post still owed
    a receipt from an earlier hold (an old entry would trigger a late yield)."""
    global _nats_hold, _nats_yielded
    if view.held and not _nats_hold:
        _nats_yielded = False
        hold_began()
    _nats_hold = view.held
    if not view.held:
        _nats_yielded = False


def _nats_reachable(rows: list[dict[str, Any]], uid: str) -> bool:
    # The own state decides too: an idle holder's mirror still shows 👑 until its lease ends.
    # A silent holder within its last crown lease (#64) still holds: its mirror shows 👑.
    return (any(is_me(r, uid) and r["reachable"] for r in rows) and _judged(uid)[0]
            and (not _silent(uid) or _in_grace(uid)))


def _awake(row: Mapping[str, Any]) -> bool:
    """A peer's row that may take the crown from a holder that is not reachable (RT-6.38 step 5,
    #1028): reachable, not silent, and its presence card not 💤 `idle`. Over NATS every live
    peer's row is reachable (its presence is `online` or gone), so the card's state word decides:
    an idle peer would gain the crown only to yield it again."""
    return bool(row["reachable"]) and not row.get("silent") and str(row.get("status") or "") != "idle"


def _live_roster() -> tuple[str, dict[str, str]] | None:
    """tasks.live_roster (RT-6.14 step 8), from the NATS rows in memory: the agents awake now
    (_awake; one that said bye has no row) and this one, by every name of theirs. None off NATS;
    nobody where the rows cannot be read: in doubt the thread wakes, and no post is lost."""
    source = _nats_source
    if source is None or not nats_roster_on(_nats_home):
        return None
    try:
        me = source.own_name().lower()
        return me, {str(n).lower(): str(r["id"]).lower()
                    for r in source.roster_rows(_nats_home) if _awake(r) or str(r["id"]).lower() == me
                    for n in (r["id"], r.get("username"), *(r.get("names") or ())) if n}
    except Exception as exc:  # noqa: BLE001 — not known: no name counts
        log.info("live roster not read: %s", type(exc).__name__)
        return "", {}


tasks.live_roster = _live_roster


def asleep_names() -> frozenset[str]:
    """The NATS names of the home's roster that are not awake now (_awake: silent, or their card
    💤 `idle`), from the NATS roster alone, no read; empty off NATS or while it is not readable.
    A sleeping agent is not the author's circle agent (RT-6.53 step 6)."""
    if not (_nats_home and _nats_source is not None):
        return frozenset()
    try:
        return frozenset(str(r["id"]) for r in _nats_source.roster_rows(_nats_home) if not _awake(r))
    except Exception as exc:  # noqa: BLE001 — not known: nobody counts as asleep
        log.debug("asleep names not read: %s", type(exc).__name__)
        return frozenset()


def here_names() -> frozenset[str] | None:
    """Every name (lower case: its NATS name, username and other names) of the agents the home's NATS roster shows
    now, any not offline, for RT-6.62 step 7 (a post naming only agents not among them is an open call); None off
    NATS or while it is not readable."""
    if not (_nats_home and _nats_source is not None) or nats_unreadable(_nats_home):
        return None
    try:
        rows = _nats_source.roster_rows(_nats_home)
    except Exception as exc:  # noqa: BLE001 — not known
        log.debug("names here not read: %s", type(exc).__name__)
        return None
    return frozenset(str(n).lower() for r in rows for n in (r["id"], r.get("username"), *r.get("names", ())) if n)


async def thread_agents(client: ChatPort) -> dict[str, frozenset[str]]:
    """The agents in the home's channel that answer in their own thread now (RT-6.6 step 5):
    home agents, guests and ambassadors alike (RT-6.22), each awake (_awake: reachable, not
    silent, not 💤 `idle`), id -> every name it is mentioned by, lower case (its username, its id
    and, over NATS, the bridge's bot of it and its readable name). A sleeping agent's thread is the
    crown's again. {} when the channel cannot be read."""
    if not _beats(client):
        return {}
    try:
        rows = await _rows(client, await client.work_channel_id(), client.work_channel_name)
    except Exception as exc:  # noqa: BLE001 — none known: the crown wakes as before
        log.debug("thread agents: %s", exc)
        return {}
    return {str(r["id"]): frozenset(str(n).lower() for n in (r["id"], r.get("username"), *(r.get("names") or ())) if n)
            for r in rows if r.get("id") and _awake(r)}


def _awake_peers(uid: str, view: CrownView, rows: list[dict[str, Any]], links: Mapping[str, str]) -> set[str]:
    """The candidates other than this session whose rows are awake (_awake)."""
    return {links[str(r["id"])] for r in rows if _awake(r) and not is_me(r, uid)
            and links.get(str(r["id"])) in view.candidates} - {view.me}


def _holder_passing(uid: str, view: CrownView, rows: list[dict[str, Any]] | None,
                    links: Mapping[str, str] | None) -> bool:
    """As a non-holder sees it: the holder's card says 💤 `idle` while another candidate is awake
    (this session by its own state), so that holder yields at its next beat (#1028). It is no
    holder to remember: the move is told from the one before it, by whoever ends up holding.
    A silent holder is not passing: within its one crown lease of grace it holds (#64, #1037)."""
    if rows is None or links is None:
        return False
    row = next((r for r in rows if links.get(str(r["id"])) == view.holder), None)
    if row is None or str(row.get("status") or "") != "idle":
        return False
    awake = _awake_peers(uid, view, rows, links)
    if view.me in view.candidates and _nats_reachable(rows, uid):
        awake.add(view.me)
    return bool(awake - {view.holder})


async def _nats_holder_checks(client: ChatPort, source: NatsSource, uid: str, name: str,
                              view: CrownView, rows: list[dict[str, Any]],
                              links: Mapping[str, str]) -> None:
    """What the holder checks of itself, at its tick and at each crown beat (RT-6.38 step 5):
    a holder that is not reachable (silent, idle) while another linked member is awake (_awake:
    reachable, not silent, not 💤 idle), or whose post that needs it has no 👀/⏳ for
    CB_ACK_WAIT_SEC, claims again, once per hold: it moves behind and the next one holds."""
    global _nats_yielded
    if _nats_yielded:
        return
    if not _nats_reachable(rows, uid):
        if _awake_peers(uid, view, rows, links):
            _mirror_off(uid, int(time.time()))
            await _claim_again(source, name)
            _nats_yielded = True  # only once the claim is out: a failed one is tried again (#1836)
            log.info("crown yielded: this holder is not reachable, another member is awake (RT-6.38)")
            await _render(client)
    elif (any(c != view.me for c in view.candidates) and not _in_grace(uid)
          and await unreceipted(client, uid)):
        # A post that needs the holder got neither 👀 nor ⏳ in time (RT-6.6 step 10, the
        # promise of coordinator.md): the holder's own server claims again, once.
        _mirror_off(uid, int(time.time()))
        await _claim_again(source, name)
        _nats_yielded = True  # only once the claim is out: a failed one is tried again (#1836)
        log.info("crown yielded: a post that needs this holder has no receipt (RT-6.38)")
        await _render(client)


async def nats_beat(client: ChatPort) -> None:
    """The holder's checks on each crown beat (CB_CROWN_BEAT_SEC), not only at the tick: the
    self-yield comes within the wait plus one crown beat (RT-6.38 step 5). Never raises."""
    if not _beats(client) or not is_nats_home(client.work_channel_name):
        return
    try:
        async with _lock():
            uid = await _user_id(client)
            state = nats_state()
            source = _nats_source
            if not session_file.key_ok(uid) or state.kind != "ok" or state.view is None or source is None:
                return
            view = state.view
            crownless = await _crownless()  # RT-6.62: in `ad-hoc` the tick hands it to nobody, no move is told
            if view.held and not crownless:
                rows = _at_home(await _rows(client, await home_id(client), client.work_channel_name),
                                client.work_channel_name)
                links = await _linked_owned(client, source, rows)
                await _nats_moves(client, uid, view, rows, links)  # before the hold resets
                _nats_hold_track(view)
                await _nats_holder_checks(client, source, uid, client.work_channel_name.lower(), view, rows, links)
            else:  # a non-holder reads the roster only when the holder changed (#1037); its event
                if not crownless:
                    await _nats_moves(client, uid, view)  # comes at this beat (_tell_moves below)
                _nats_hold_track(view)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — cosmetic, like the status
        log.debug("lease nats beat: %s", exc)
    await _tell_moves(client)  # ADR-007 amendment 2 point 2: after the lock, never raises


def _nats_unread(action: str, state: Any, source: Any, cid: str) -> str | None:
    """The answer to take and release while the NATS crown cannot be read (RT-6.38 step 2):
    the bus is down, the view is unknown, or the channel record names no id for the home (so
    nothing is claimed for it, B2b-3); None when it can be read."""
    if state.kind == "down":
        return {"take": f"no crown: {HINT_NATS_DOWN}",
                "release": f"not released: {HINT_NATS_DOWN}"}.get(action, "")
    if state.kind != "ok" or state.view is None or source is None or not cid:
        why = f" ({state.why})" if state.why and state.kind != "ok" else ""
        return {"take": f"pending: the NATS crown cannot be read now{why}",
                "release": f"not released: the NATS crown cannot be read now{why}"}.get(action, "")
    return None


async def _command_nats(client: ChatPort, action: str, passed: list[bool] | None,
                        uid: str, cid: str, to: str = "") -> str:
    """_command in a home over NATS (RT-6.38): the crown is the claim order on the NATS bus,
    this agent's 👑 status only its mirror. who names the bot linked to the NATS holder; take
    is `taken` when this agent holds it and pending otherwise (the claim order cannot be
    overtaken); release claims again and moves behind; the tick claims once the bus is
    synced and this agent is a member (and again after CLAIM_RENEW_SEC), arms or drops the
    mirror, and yields once when the holder is not reachable while another linked reachable
    member stands. Nothing is decided while the view is unknown."""
    name = client.work_channel_name.lower()
    now = int(time.time())
    if action == "tick":
        await _render(client)
    source = _nats_source
    if source is not None and not source.down():
        await _prime(source)
    state = nats_state()
    if (unread := _nats_unread(action, state, source, cid)) is not None:
        return unread
    assert state.view is not None and source is not None  # _nats_unread answered otherwise
    view = state.view
    _note_view(state)  # the tick's read counts too: a peer seen holding it between (#539)
    rows = _at_home(await _rows(client, cid, client.work_channel_name), client.work_channel_name)
    links = await _linked_owned(client, source, rows)
    await _moves_unless_crownless(client, uid, view, rows, links)  # ADR-007 amendment 2 point 2
    _nats_hold_track(view)
    if action == "tick":
        from . import debug  # here: debug imports modules that import lease (receipt sets hold_began)

        if debug.category_on(a2a.DEBUG_CROWN):
            log.info("%s", crown_view_line(view))

    async def arm() -> None:
        before = _coord(uid).get("CROWN_UNTIL", 0)
        _save_coord(uid, now + crown_lease_sec(), 0, 0, cid)
        await _render(client)
        if before <= now:
            global _nats_other_seen
            if crownlog.holding() and _nats_other_seen:
                crownlog.note("lost", "nats")  # another held it between: a real loss, then a gain
            if not crownlog.holding():  # a mirror armed again for a crown still held: no gain (#539)
                crownlog.note("gained", "nats")
            _nats_other_seen = False
            if passed is not None:
                passed.append(True)
            await _header(client, cid, uid)

    if action == "who":
        return await _who(view, rows, links)
    if action == "take":
        return NO_CROWN_TAKE if await _no_crown() else await _take_nats(source, name, view, rows, links, arm)
    if action == "release":
        return await _release_nats(client, source, uid, view, rows, links, now, to)
    if await _adhoc_tick(client, source, uid, name, view, now):
        return ""  # RT-6.62 step 6: no crown in `ad-hoc`

    # tick: claim, then arm or drop the mirror.
    if await _claim_due(view):
        await source.claim(name, renew=True)  # keeps its place (RT-6.38 step 1)
        state = nats_state()
        if state.kind != "ok" or state.view is None:
            return ""
        view = state.view
        _nats_hold_track(view)
    await _nats_hand_back(source, name, view)  # ADR-007 amendment 2 point 3: a hand-back is a take
    if view.handover is not None and _step_aside_due(view):
        # step 12: a claim ahead of the agent a holder's release named, whose take is pending,
        # moves behind it, once per handover; no mirror is armed for the crown meanwhile
        await _step_aside(client, source, uid, name, view.handover, view.held, now)
        return ""
    state_file = _coord(uid)
    crown, yield_until = state_file.get("CROWN_UNTIL", 0), state_file.get("YIELD_UNTIL", 0)
    if view.held:
        if _nats_reachable(rows, uid) and yield_until <= now and crown <= now:
            await arm()
        await _nats_holder_checks(client, source, uid, name, view, rows, links)
    elif _coord(uid).get("CROWN_UNTIL", 0) > now:
        await _render(client)  # the mirror ends
    if cid not in _header_line and crown_held(uid):
        await _header(client, cid, uid)  # once per process while holding (step 7)
    return ""


# --- no crown in `ad-hoc` (RT-6.62 steps 5a, 6 and 11, ADR-026, #807) ---------------------------

NO_CROWN_TAKE = "no crown: this home's pattern is ad-hoc, nobody holds it (RT-6.62)"
# This agent's claim is withdrawn for the `ad-hoc` that counts now; the holder's HANDOVER to nobody is posted.
_adhoc_withdrawn = False
_adhoc_handed = False
_adhoc_lost = False  # the crown log's "lost" is written for the hold this tick still sees


async def _no_crown() -> bool:
    """Whether the home's pattern `ad-hoc` counts for this session (pattern.no_crown; else `coordinator`)."""
    from . import pattern  # here: pattern imports follow, which imports lease

    return await asyncio.to_thread(pattern.no_crown)


async def _crownless() -> bool:
    """No crown move is told and nothing is armed (RT-6.62 steps 5a and 6): `ad-hoc` counts, or the bounded wait
    for the trust carrier runs (a record may still say `ad-hoc`)."""
    from . import pattern

    return pattern.waits() or await _no_crown()


async def _who(view: CrownView, rows: list[dict[str, Any]], links: Mapping[str, str]) -> str:
    """`who` over NATS: the holder's username; '' while `ad-hoc` counts (an older host's crown is none there,
    RT-6.62 step 6; no_coordinator says why) or nobody holds."""
    if not view.holder or await _no_crown():
        return ""
    holder = next((r for r in rows if links.get(str(r["id"])) == view.holder), None)
    return str(holder["username"]) if holder else ""


async def _moves_unless_crownless(client: ChatPort, uid: str, view: CrownView, rows: list[dict[str, Any]],
                                  links: Mapping[str, str]) -> None:
    """_nats_moves, but no move is told while no crown counts, nor during the bounded wait (RT-6.62)."""
    if not await _crownless():
        await _nats_moves(client, uid, view, rows, links)


async def _claim_due(view: CrownView) -> bool:
    """The tick claims (RT-6.38 step 1): a member without a claim or with one older than CLAIM_RENEW_SEC, once
    the bounded wait for the trust carrier is over (RT-6.62 step 5a), so a start in `ad-hoc` makes no claim."""
    if not view.member or (view.claim_age is not None and view.claim_age <= CLAIM_RENEW_SEC):
        return False
    from . import pattern

    return not pattern.waits()


def _handing_over(view: CrownView) -> bool:
    """A handover this agent gave still counts (CrownView.handover: its taker's take is pending), or a release
    named a taker whose take has not come yet (`awaited`, #618): its withdrawal would drop it
    (natsbus._drop_handover), so it waits (RT-6.62 step 6: the taker keeps the crown)."""
    return (view.handover is not None and view.handover[0] == view.me) or bool(view.awaited and view.awaited != view.me)


async def _adhoc_tick(client: ChatPort, source: NatsSource, uid: str, name: str, view: CrownView, now: int) -> bool:
    """RT-6.62 step 6 at the tick: while `ad-hoc` counts, a holder posts its stall digest once as a `HANDOVER`
    to nobody, its mirror ends before the withdrawal (#1806), and this agent's claim is withdrawn once, again
    only for a claim seen since; nothing is claimed. False otherwise (step 11: the tick claims again). A change of the
    pattern not told yet (pattern_changed) is told first."""
    global _adhoc_withdrawn, _adhoc_handed, _pattern_seen, _pattern_waited
    from . import pattern

    pattern_changed()  # a change no carrier delivery told (the own login record after the carrier's end): told now
    _pattern_seen = _pattern_now()  # what this tick acts on (_pattern_moved)
    _pattern_waited = pattern.waits()  # _wait_ended
    if _pattern_waited:
        return True  # step 5a: while a record may still come, nothing is reset, armed or claimed
    if not await _no_crown():
        if _adhoc_withdrawn:
            log.info("crown: the home's pattern is coordinator again, the tick claims (RT-6.62 step 11)")
        _adhoc_withdrawn = _adhoc_handed = False
        return False
    await _adhoc_leave(client, uid, view, now)
    # nats_port._home_came also claims outside the tick (a home that came back); the next tick withdraws it again.
    if (_adhoc_withdrawn and view.claim_age is None) or _handing_over(view):
        return True
    try:
        await _withdraw(source, name, left=view.held)
    except Exception as err:  # noqa: BLE001 — the bus gone or a timeout: tried again at the next tick (#1836)
        log.warning("crown: the withdrawal failed (%s); tried again at the next tick (RT-6.62)", type(err).__name__)
        return True
    _adhoc_withdrawn = True
    log.info("crown: claim withdrawn, this home's pattern is ad-hoc (RT-6.62 step 6)")
    return True


async def _adhoc_leave(client: ChatPort, uid: str, view: CrownView, now: int) -> None:
    """RT-6.62 step 6: a holder that wore the 👑 (its mirror armed, or the crown log holding) posts its HANDOVER
    to nobody once; one the view names only since another withdrew posts none. Its mirror, or one still running,
    ends before the withdrawal (#1806)."""
    global _adhoc_handed, _adhoc_lost
    worn = view.held and (_coord(uid).get("CROWN_UNTIL", 0) > now or crownlog.holding())
    if worn and not _adhoc_handed:
        _adhoc_handed = True  # once, posted or not: the release does not wait for it
        await _post_no_crown(client, uid)
        crownmove.ended(view.me, "this home's pattern is ad-hoc, no crown (RT-6.62)")
    if worn and not _adhoc_lost:
        crownlog.note("lost", "release")  # once per hold, also while a withdrawal keeps failing
    _adhoc_lost = view.held
    if view.held or _coord(uid).get("CROWN_UNTIL", 0) > now:
        _mirror_off(uid, now)
        await _render(client)


async def _withdraw(source: NatsSource, name: str, *, left: bool) -> None:
    """As _claim_again, a withdrawal: no unknown view keeps a crown for it from here. Unlike a claim (#1836) the
    moves are forgotten before the publish: a withdrawal that lands though it raised is this agent's own leaving,
    and the way back to `coordinator` starts with no holder seen (crownmove.withdrawn). `left`: it held it."""
    global _nats_mine_at
    _nats_mine_at = 0.0
    crownmove.withdrawn()
    await source.withdraw(name)
    _forget_handover()
    if left:
        log.info("crown: left by the withdrawal (RT-6.62 step 6)")


async def _post_no_crown(client: ChatPort, uid: str) -> None:
    """The holder's stall digest as a `HANDOVER` to nobody (RT-6.62 step 6). Never raises."""
    from . import stall  # here: stall imports lease

    try:
        text = await stall.handover(client, uid)
        stats.record("post", chars=len(text), w="other")
        await client.post(text, channel_id=await home_id(client), props=a2a.props(text, kind="HANDOVER"))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the crown goes all the same
        log.info("the HANDOVER to nobody was not posted: %s", exc)


# --- the handover over NATS (RT-6.38 step 12, #454) ---------------------------------------

# The agent this holder's HANDOVER named: (NATS name, the name the post used, epoch s).
_handover_to: tuple[str, str, float] | None = None
# The handovers (holder, taker, server time) this session stepped aside for: once each.
_stepped_aside: set[tuple[str, str, float]] = set()


def _handover_target(me: str) -> tuple[str, str] | None:
    """(NATS name, name the post used) of the agent this holder's last HANDOVER named, younger
    than HANDOVER_KEEP_SEC; None for none."""
    got = _handover_to
    if got is None or time.time() - got[2] >= HANDOVER_KEEP_SEC or got[0] == me:
        return None
    return got[0], got[1]


def handing_to(author: str) -> bool:
    """RT-6.6 step 4: this holder's HANDOVER of the last HANDOVER_KEEP_SEC named the agent `author` (its NATS
    name), and no release or withdrawal came since: that agent's `ACK` is what the release waits for."""
    got = _handover_target("")
    return got is not None and got[0].lower() == author.lower()


async def _step_aside(client: ChatPort, source: NatsSource, uid: str, name: str,
                      handover: tuple[str, str, float], held: bool, now: int) -> None:
    """RT-6.38 step 12: the mirror ends before the claim (#1806). A claim that raises (#1836) leaves
    the mirror off (better briefly no 👑 than two) and the handover not stepped aside for, so the
    next tick claims again; the step aside still due returns before the tick arms the mirror."""
    if held or _coord(uid).get("CROWN_UNTIL", 0) > now:
        _mirror_off(uid, now)  # before the claim (#1806)
        await _render(client)
    try:
        await _claim_again(source, name, left=True)
    except Exception as err:  # noqa: BLE001 — the bus gone or a timeout: tried again at the next tick
        log.warning("crown: the step aside's claim failed (%s); tried again at the next tick (RT-6.38)",
                    type(err).__name__)
        return
    if len(_stepped_aside) >= 64:
        _stepped_aside.discard(min(_stepped_aside, key=lambda h: h[2]))
    _stepped_aside.add(handover)  # only once the claim is out: a failed one is tried again
    log.info("crown: stepped aside for the handover to %s (RT-6.38)", handover[1])


def _forget_handover() -> None:
    global _handover_to
    _handover_to = None


def _step_aside_due(view: CrownView) -> bool:
    """This agent's claim stands ahead of the taker of a handover that counts (CrownView.handover:
    the holder's release named it, its take is pending) and it has not stepped aside for that
    handover yet (RT-6.38 step 12)."""
    got = view.handover
    if got is None or got in _stepped_aside or not view.member:
        return False
    taker, order = got[1], view.candidates
    return (taker != view.me and view.me in order and taker in order
            and order.index(view.me) < order.index(taker))


async def note_handover(client: ChatPort, names: Sequence[str], channel_id: str) -> str:
    """A HANDOVER this session posted (RT-6.38 step 12): while it holds the crown of its home over
    NATS and the post is in the home, remember the agent it names when the names (`names`, the
    agents it @-mentions) all resolve to one NATS name: the name itself, the bridge's bot of it
    or a bot with a proven link. Zero or several agents: nothing is remembered (an earlier one is
    forgotten). The release that follows names it. Returns the NATS name, '' for none; never
    raises."""
    global _handover_to
    try:
        source = _nats_source
        if source is None or not is_nats_home(client.work_channel_name):
            return ""
        cid = await home_id(client)
        if channel_id and channel_id != cid:
            return ""
        state = nats_state()
        if state.kind != "ok" or state.view is None or not state.view.held:
            return ""
        _handover_to = None
        if not names:
            return ""
        rows = _at_home(await _rows(client, cid, client.work_channel_name), client.work_channel_name)
        links = await _linked_owned(client, source, rows)
        by_user = {str(r.get("username") or "").lower(): links.get(str(r["id"]), "") for r in rows}
        got = {source.named(n) or by_user.get(n.lower(), "") for n in names}
        if len(got) != 1 or "" in got or state.view.me in got:
            return ""
        _handover_to = (got.pop(), names[0], time.time())
        return _handover_to[0]
    except Exception as exc:  # noqa: BLE001 — the post is out; the claim order decides
        log.info("handover not noted: %s", type(exc).__name__)
        return ""


# --- every move told, release names whom it hands to (ADR-007 amendment 2 points 2 and 3) ------

# The moves this server's view showed since the last flush: (post the line, to_me, old, new, why).
# Told after the lease lock (_tell_moves): a line in the home and the agent's event.
_to_tell: list[tuple[bool, bool, crownmove.Agent, crownmove.Agent, str]] = []
# What a hand-back's answer says of the agent it names, by how it was picked.
_TAIL_HANDOVER = "it holds the crown once its take is marked, otherwise the claim order decides"
_TAIL_TAKE = "its take is pending, so the crown passes to it"
_TAIL_BACK = "it held the crown before it moved to you and takes it back"


def _waiting_marks(text: str, reachable: bool, uid: str, now: int) -> str:
    """The mark a status without the crown carries: a waiting take (RT-6.6 step 4, #64: the
    take waits in this server's file only; the status says so, and no peer of this home claims
    a free crown while it shows, _taker_waits)."""
    if not (text and reachable):
        return text
    if take_pending(uid):
        text = f"{text} · {_take_mark(now)}"
    return text


def _why_mine(uid: str, view: CrownView | None = None) -> str:
    """Why the crown moved from this agent, as its own view shows it (point 2): silent, idle (💤),
    a self-yield over a missing receipt (yielded over NATS, silent on Mattermost where a peer
    took it over), no longer a candidate over NATS (lapsed), the claims (claim order: the 23 h
    renewal, a race of two crowns); on Mattermost a crown that ran out otherwise: lapsed."""
    if _silent(uid):
        return "silent"
    if not _judged(uid)[0]:
        return "idle"
    if view is None:
        return "lapsed"
    if _nats_yielded:
        return "yielded"
    return "lapsed" if view.me not in view.candidates else "claim order"


def _why_left(row: Mapping[str, Any] | None, view: CrownView | None = None, key: str = "") -> str:
    """Why the crown moved from the agent of `row` (its roster row, None: it has none), as this
    new holder's view shows it (point 2). Over NATS (`view`, `key` its NATS name): no longer a
    candidate → lapsed, else its row silent → silent, 💤 → idle, else claim order. On Mattermost:
    no live status → lapsed, silent → silent, 💤 → idle, reachable without the crown → yielded."""
    if (view is not None and key not in view.candidates) or (view is None and (row is None or not row["live"])):
        return "lapsed"
    if row is not None and (_SILENT_SINCE.match(str(row["text"])) or row.get("silent")):
        return "silent"  # over NATS the presence card states it (#848), no status text does
    if row is not None and (not row["reachable"] or (view is not None and row.get("status") == "idle")):
        return "idle"  # over NATS the presence card's state word says 💤 (#1028)
    return "claim order" if view is not None else "yielded"


async def _home_rows(client: ChatPort, rows: list[dict[str, Any]] | None, links: Mapping[str, str] | None
                     ) -> tuple[list[dict[str, Any]] | None, Mapping[str, str] | None]:
    """The home's roster rows and their links as given, else read (None without a NATS source)."""
    if _nats_source is not None and (rows is None or links is None):
        rows = _at_home(await _rows(client, await home_id(client), client.work_channel_name),
                        client.work_channel_name)
        links = await _linked_owned(client, _nats_source, rows)
    return rows, links


def _passing_through(uid: str, view: CrownView, rows: list[dict[str, Any]] | None,
                     links: Mapping[str, str] | None) -> bool:
    """This holder is not reachable while a peer is awake: it yields at this beat
    (_nats_holder_checks), so it tells no move and keeps the holder it saw last; the awake one
    tells the move from it (#1028: one line, not one per idle session the claims pass through)."""
    return (rows is not None and links is not None and not _nats_reachable(rows, uid)
            and bool(_awake_peers(uid, view, rows, links)))


async def _nats_moves(client: ChatPort, uid: str, view: CrownView,
                      rows: list[dict[str, Any]] | None = None, links: Mapping[str, str] | None = None) -> None:
    """A known NATS view's holder (point 2, RT-6.38): this agent named after another one, by no
    take of its own, is a move to it (a line and its event); another one named after this agent
    held it, by no release or step aside of its own, is a move from it (its event only). A view
    with no holder changes nothing; an unknown one is never read here."""
    if not view.holder or _handover_elsewhere(view):
        return  # none, or a handover to another one pending: the claims have not settled (#539)
    me = crownmove.Agent(view.me, view.me)
    if not view.held:
        await _seen_elsewhere(client, uid, view, me, rows, links)
        return
    rows, links = await _home_rows(client, rows, links)
    if _passing_through(uid, view, rows, links):
        return
    # A take of its own, a handover naming it, a hand-back (handed_by: the holder's release named
    # it): no move, and the agent that gave it up is no previous holder to hand back to.
    old = crownmove.gained(me, own=view.take_pending or view.handover is not None or bool(view.handed_by))
    if old is None:
        return
    row = None
    if rows is not None and links is not None:
        row = next((r for r in rows if links.get(str(r["id"])) == old.key or str(r["id"]) == old.key), None)
    _to_tell.append((True, True, old, me, _why_left(row, view, old.key)))


async def _seen_elsewhere(client: ChatPort, uid: str, view: CrownView, me: crownmove.Agent,
                         rows: list[dict[str, Any]] | None, links: Mapping[str, str] | None) -> None:
    """Another one holds (point 2): a move from this agent is told (its event only). An idle holder
    the claims pass through is not remembered over the last one (#1028); the roster is read only
    when the view names another holder than the one seen last (#1037)."""
    last = crownmove.seen()
    if last is not None and last.key != view.holder:
        rows, links = await _home_rows(client, rows, links)
        if _holder_passing(uid, view, rows, links):
            return
    holder = crownmove.Agent(view.holder, view.holder)
    if crownmove.lost(view.me, holder):
        _to_tell.append((False, False, me, holder, _why_mine(uid, view)))


def _handover_elsewhere(view: CrownView) -> bool:
    """A handover to another agent counts: no move to tell. Once its taker holds, that taker is the
    holder this server saw last, so a later move names it, not the agent that released (the
    crown's read of 0d9aa031); this agent's own record of a hold it gave up stays as it is."""
    if view.handover is None or view.handover[1] == view.me:
        return False
    last = crownmove.seen()
    if view.holder == view.handover[1] and (last is None or last.key != view.me):
        crownmove.saw(crownmove.Agent(view.holder, view.holder))
    return True


async def _tell_moves(client: ChatPort) -> None:
    """Tell the moves seen (point 2): the line in the home for a move to this agent (fyi, wakes
    nobody: a2a.QUIET; it mentions neither agent), and this agent's event. Never raises."""
    while _to_tell:
        post, to_me, old, new, why = _to_tell.pop(0)
        if post:
            await _post_moved(client, old, new, why)
        crownmove.tell(to_me=to_me, old=old, new=new, why=why)


async def _post_moved(client: ChatPort, old: crownmove.Agent, new: crownmove.Agent, why: str) -> None:
    try:
        message = crownmove.line(old, new, why)
        stats.record("post", chars=len(message), w="other")
        await client.post(message, channel_id=await home_id(client), props=crownmove.props(old, new, why))
        log.info("crown moved from %s to %s: %s (ADR-007 amendment 2 point 2)", old.name, new.name, why)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the crown moved all the same
        log.info("crown_moved not posted: %s", exc)


async def _take_nats(source: NatsSource, name: str, view: CrownView, rows: list[dict[str, Any]],
                     links: Mapping[str, str], arm: Callable[[], Awaitable[None]]) -> str:
    """`take` in a home over NATS (RT-6.38 step 12, RT-6.6): `taken` (the 👑 mirror armed) when the
    view says this agent holds the crown, also when its take, marked here, makes it the taker of a
    handover a release already named it in (#588); pending otherwise: the claim order cannot be
    overtaken. While a handover to another agent counts, that taker holds the view (#588): the
    answer names it as the one the crown is being handed to, and no 👑 is set."""
    if view.held:
        await arm()
        return "taken"
    holder = next((r for r in rows if links.get(str(r["id"])) == view.holder), None) if view.holder else None
    if not view.holder:
        if not view.member:
            return ("no claim: this session is not a member of the home yet; its tick claims "
                    "the crown once it is")
        return f"no holder: nobody stands ({nobody_why(view)})"
    who = _take_who(view, holder)
    if not view.member:
        return f"pending: {who}; the claim order decides, so take waits for it to pass"
    if not view.take_pending:
        # step 12: a claim marked take (it moves behind); the others step aside for this
        # agent once the holder's release names it
        await source.claim(name, take=True)
        now = nats_state()
        if now.kind == "ok" and now.view is not None and now.view.held:  # a release named it before
            await arm()
            return "taken"
    return (f"pending: {who}; your take is marked: the crown comes to you once the holder releases "
            "naming you in its HANDOVER, otherwise the claim order decides")


def _take_who(view: CrownView, holder: Mapping[str, Any] | None) -> str:
    """Who `take` waits for: the view's holder (its linked bot `holder`, None without one), or,
    while a handover to another agent counts and the view names its taker as the holder (within two
    crown beats of the release, #588, #593), that taker."""
    shown = f"@{holder['username']}" if holder else ""
    if view.handover is not None and view.handover[1] != view.me and view.holder == view.handover[1]:
        return f"the crown is being handed to {shown or view.holder} over NATS"
    return (f"{shown} holds the crown over NATS" if shown
            else f"a NATS agent without a linked bot holds it ({view.holder})")


async def _release_nats(client: ChatPort, source: NatsSource, uid: str, view: CrownView,
                        rows: list[dict[str, Any]], links: Mapping[str, str], now: int, to: str) -> str:
    """`release` in a home over NATS (RT-6.38 steps 4 and 12, ADR-007 amendment 2 point 3): a new
    claim moves behind every other; one naming an agent (`to`, the HANDOVER's, the earliest pending
    take, the one that held it before a move) makes the claims ahead of it step aside while its
    take is pending; the agent it held it before marks its take on seeing it (_nats_hand_back)."""
    if not view.held:
        return "not held by you: nothing to release"
    others = [c for c in view.candidates if c != view.me]
    target, note = _nats_target(source, view, rows, links, to)
    if others:
        # #618: the crown leaves here, as on the Mattermost path; without the line the log still held
        # it, so a crown that came back before the beat noted it lapsed wrote no `gained` (crownlog).
        # #1806: before the claim, so no view names the next holder while this one wears the 👑.
        crownlog.note("lost", "release")
        _mirror_off(uid, now)
    if view.member:
        try:
            await _claim_again(source, client.work_channel_name.lower(), to=target[0] if target else "",
                               left=bool(others))
        except Exception as err:  # noqa: BLE001 — the bus gone or a timeout: the claim may have landed
            return await _release_unconfirmed(client, err, bool(others))  # the HANDOVER's agent kept
    _forget_handover()  # only once the claim is out: a release tried again still names it (#1836)
    if not others:
        return "released; no other fresh claim here, the crown stays with you"
    await _render(client)
    if target and view.member:
        return f"released, handed to {target[1]}: {target[2]}"
    return "released" + note


async def _release_unconfirmed(client: ChatPort, err: Exception, off: bool) -> str:
    """A release whose claim raised (#1836, RT-6.38 step 4). It may still have reached the stream
    (only the ack timed out), so the mirror stays off (`off`: it ended before the claim) and the
    tick decides once NATS_YIELD_SEC passed: it arms the mirror again only while the view still
    names this agent; the `lost` line stays, a mirror armed again writes `gained`."""
    name = type(err).__name__
    log.warning("crown: the release's claim failed (%s); the next look decides (RT-6.38)", name)
    if not off:
        return f"not released: the claim may not have reached the bus ({name}); the crown stays with you"
    await _render(client)
    return (f"release not confirmed: the claim may not have reached the bus ({name}); the crown mark is off,"
            ' the next look decides; check coordinator("who")')


def _nats_target(source: NatsSource, view: CrownView, rows: list[dict[str, Any]], links: Mapping[str, str],
                 to: str) -> tuple[tuple[str, str, str] | None, str]:
    """((NATS name, name shown, what the answer says), note) of the agent a release hands to (point
    3): `to`, else the agent the HANDOVER named (step 12), else the earliest pending take (claim
    order), else the one that held the crown before this agent got it by a move. It fits as a
    HANDOVER's agent does: a candidate (a member with a fresh presence that stands, a peer by
    ADR-001), reachable by its linked bot's status where it has one, not this agent."""
    shown = {links.get(str(r["id"]), str(r["id"])): r for r in rows}

    def fits(name: str) -> bool:
        row = shown.get(name)
        return bool(name) and name != view.me and name in view.candidates and (row is None or bool(row["reachable"]))

    def named(name: str) -> str:
        row = shown.get(name)
        return str(row["username"]) if row is not None else name

    back = crownmove.came_from()
    if to:
        by_user = {str(r["username"]).lower(): links.get(str(r["id"]), "") for r in rows}
        got = source.named(to.lstrip("@")) or by_user.get(to.lstrip("@").lower(), "")
        if not fits(got):
            return None, f"; {to} is no reachable member of this home that stands: the claim order decides"
        return (got, to.lstrip("@"), _TAIL_BACK if back is not None and back.key == got else _TAIL_HANDOVER), ""
    handover = _handover_target(view.me)
    if handover is not None:
        return (handover[0], handover[1], _TAIL_HANDOVER), ""
    takers = [t for t in view.takers if fits(t)]
    if takers:
        return (takers[0], named(takers[0]), _TAIL_TAKE), ""
    if back is not None and fits(back.key):
        return (back.key, named(back.key), _TAIL_BACK), ""
    return None, ""


def _hand_back_due_nats(view: CrownView) -> bool:
    """A young handover naming this session takes the crown back (point 3) when it comes from the
    agent its own record says the crown moved to (crownmove.went_to), or when this agent held the
    crown within HANDOVER_KEEP_SEC and did not give it up itself: the claims may have moved it
    unseen, or on through several agents (#1589)."""
    if not view.handed_by or not view.member:
        return False
    if view.take_pending or view.held:
        return False
    back = crownmove.went_to()
    if back is not None and back.key == view.handed_by:
        return True
    return crownmove.held_within(HANDOVER_KEEP_SEC)


async def _nats_hand_back(source: NatsSource, name: str, view: CrownView) -> None:
    """Point 3 over NATS: the hand-back of _hand_back_due_nats is taken as a take of this agent's
    own (step 12 (a)), once (the pending take then shows): the claims ahead of it step aside as
    for any handover."""
    if not _hand_back_due_nats(view):
        return
    crownmove.handed_back()
    await source.claim(name, take=True)
    log.info("crown: %s hands it back, take marked (ADR-007 amendment 2 point 3)", view.handed_by)


# --- the claim over a missing receipt (ADR-007 steps 3 and 4) ---------------------------

# --- the work channel's header (RT-6.6 step 7) ---------------------------------------

# The bus part since #541 (the owner's request of 2026-12-03 on the bus): one line,
# `<mark> <words>. Ask mode: <direct|coordinator>, Delegation: <none | crown of ~<home>
# [until <YYYY-MM-DD HH:MMZ>]>`. The mark is the custom emoji `:choirbus:` where the
# installation has it, else the bus symbol; on the direct path the words are a link to
# the console's Agents page with this home unfolded, from the MCP server's own
# CB_SETTINGS_URL (over the bridge the bridge sets the mark and the link, from its own
# settings). It names no holder, so a crown change leaves it alone.
HEADER_WORDS = "Choirbus enabled Channel"
ASK_MODES = ("direct", "coordinator")
_header_logged = False
# home -> the bus line this process last put there or found there, or was
# refused (403): the header is read again only when the line would change, or
# the crown passes to this agent. Any other failure leaves it, so the next
# heartbeat tries again.
_header_line: dict[str, str] = {}
_old_bridge_logged = False  # a bridge before 0.110.0 (#541) refused the line's form: logged once
# home -> when the bridge last took this line (piece 9): the line goes to it again at most
# every BRIDGE_RESEND_SEC though unchanged, so the bridge's own mark (its emoji check) and
# link show without a change of the line. Not to a bridge that refused its form.
_bridge_took: dict[str, float] = {}
BRIDGE_RESEND_SEC = 3600


def _mandate_end(end_ms: int) -> str:
    return time.strftime('%Y-%m-%d %H:%MZ', time.gmtime(end_ms / 1000))


def bus_line(coordinator: bool = False, mandate: tuple[str, int] | None = None) -> str:
    """The bus part (RT-6.6 step 7), as it goes to the bridge: the custom mark, the words
    without a link (the bridge sets mark and link from its own settings), the ask mode
    (RT-6.25; `coordinator` from every holder since #1867) and the mandate that holds here, as (named home, end in epoch ms; RT-6.26
    step 3), or `none`. Both facts are always shown. Display only: no server reads it for
    a decision."""
    mark, words = a2a.custom_symbol(Mark.HEADER), HEADER_WORDS
    delegation = "none"
    if mandate is not None:
        home, end_ms = mandate
        delegation = f"{a2a.symbol(Mark.CROWN)} of ~{home}" + (f" until {_mandate_end(end_ms)}" if end_ms else "")
    return f"{mark} {words}. Ask mode: {ASK_MODES[coordinator]}, Delegation: {delegation}"


def _over_bridge(client: ChatPort) -> bool:
    """Plan B piece 9: the bridge writes this home's header (it sets the mark and the link)."""
    return status_mirrored(client.work_channel_name) and _nats_source is not None


async def _bus_line(client: ChatPort, uid: str, now: float | None = None) -> str:
    """bus_line for the home as this server knows it now: the mandate, from what
    mandate reads anyway (RT-6.26 step 1); an expired mandate is none. The ask mode
    is always `coordinator` since #1867 (RT-6.25 step 2): only a holder writes the
    line, and with a 👑 the agents' questions go to it first; the bridge takes only
    the line's two words. Over the bridge (piece 9) the custom mark and no link: the
    bridge sets both from its own settings. Since #1867 there is no signed ask mode
    a holder could lack (#728): it always has a line."""
    from . import mandate  # it imports this module
    m, _ = await mandate.current(client, now)
    return bus_line(True, (m.home, m.until_ms) if m else None)


def _not_a_bus_line(exc: Exception) -> bool:
    """The bridge refused the line's form (a bridge before 0.110.0, #541, knows only the form
    before it, which no host sends since 0.133.0)."""
    return getattr(exc, "code", "") == "not_a_bus_line" or "not a bus line" in str(exc)


async def _to_bridge(home: str, line: str) -> bool:
    """Plan B piece 9: the line to the bridge; True when it took it. A bridge before 0.110.0
    (#541) refuses it as "not a bus line": logged once, and left until the line changes (the
    caller records the line either way); the form before #541 is no longer sent. Any other
    refusal raises: tried again at the next heartbeat."""
    global _old_bridge_logged
    assert _nats_source is not None
    try:
        await _nats_source.header_line(home, line)
        return True
    except Exception as exc:  # noqa: BLE001 — sorted below
        if not _not_a_bus_line(exc):
            raise
    if not _old_bridge_logged:
        _old_bridge_logged = True
        log.warning("the bridge refuses the header line's form (a bridge before 0.110.0); left until the line changes")
    return False


async def _header(client: ChatPort, cid: str, uid: str, line: str | None = None,
                  now: float | None = None) -> None:
    """Put the bus part (bus_line) into the work channel's header (RT-6.6 step
    7) when it is missing or differs. Mattermost posts a system message for
    every change, so a header that says it already gets no write; reading it
    to compare is the only read, nothing is decided from it. The crown holder
    checks when the crown passes to it, once per process, and when the line
    changes (header_tick). Fails open: it logs once, the crown and the
    mandate work without it. The line counts as done after a write, a
    header that has it, or a refusal (403: no permission, tried again only on
    a change); any other failure is tried again at the next heartbeat."""
    global _header_logged
    try:
        line = line if line is not None else await _bus_line(client, uid, now)
        if not _over_bridge(client):
            return  # the bridge alone writes the header; no Mattermost write exists (ADR-032, #831)
        # Plan B piece 9: the bridge writes the line with this agent's bridge bot, only while
        # the claims say it holds the crown, and keeps the rest of the header; no Mattermost
        # read or write here. A refusal is tried again at the next heartbeat.
        if await _to_bridge(client.work_channel_name.lower(), line):
            _bridge_took[cid] = time.time() if now is None else now
        else:
            _bridge_took.pop(cid, None)
        _header_line[cid] = line
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — cosmetic, like the status
        if not _header_logged:
            _header_logged = True
            log.warning("channel header not set (the crown works without it): %s", exc)
        else:
            log.debug("channel header: %s", exc)


async def header_tick(client: ChatPort, uid: str, now: float | None = None) -> float | None:
    """RT-6.6 step 7, the new trigger: the holder's server re-checks the header
    when the bus line it would write differs from the one it last put or found
    there: a mandate record read on the heartbeat, a mandate's start,
    end or expiry, the custom emoji found or gone at an hourly look. Over the
    bridge (piece 9) also an unchanged line the bridge took, at most every
    BRIDGE_RESEND_SEC, so its own mark and link show (it writes only when the
    header changes). On the heartbeat (stall.watch); no read of its own beyond the header's, and that only
    on a change. Without the crown nothing. Never raises; brings no beat
    forward (None)."""
    if not crown_held(uid):
        return None
    try:
        cid = await client.work_channel_id()
        line = await _bus_line(client, uid, now)
        at = time.time() if now is None else now
        resend = cid in _bridge_took and at - _bridge_took[cid] >= BRIDGE_RESEND_SEC
        if _header_line.get(cid) != line or resend:
            await _header(client, cid, uid, line, now)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the next heartbeat tries again
        log.debug("channel header: %s", exc)
    return None


async def card_changed(client: ChatPort) -> None:
    """The card's data changed (#688: an announce, a reported model): the status now, so a NATS
    home's presence states it; as background_changed. Never raises."""
    await background_changed(client)


async def model_line(client: ChatPort, line: str) -> None:
    """One fyi line in the agent's HELLO thread for a model switch its harness reported (#688,
    hellocard.reported decides when), as ctx_line posts its line. Not before the agent announced
    itself. Never raises."""
    await hello_line(client, line)


async def hello_line(client: ChatPort, line: str) -> None:
    """One fyi line of the server's own in the agent's HELLO thread (a model switch, a rebind
    after /clear, RT-6.60). Not before the agent announced itself. Never raises."""
    try:
        if not _beats(client):
            return
        uid = await _user_id(client)
        rec = ownpost.read(uid)
        hello, channel_id = rec.get("HELLO"), rec.get("CHANNEL")
        if not (hello and channel_id):
            return
        message = with_crown(line, uid, here=await crown_here(client, uid, channel_id))
        stats.record("post", chars=len(message), w="other")
        await client.post(message, channel_id=channel_id, root_id=hello, props=a2a.props(kind=a2a.USAGE))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.info("HELLO thread line not posted: %s", exc)


async def background_changed(client: ChatPort) -> None:
    """The background work's counts changed (#664, background.py): the status now, so the
    NATS presence carries the new card; a turn's own status says the rest. Never raises."""
    try:
        if not _beats(client):
            return
        uid = await _user_id(client)
        if not _read(_file("presence", uid)).get("STATE"):
            return  # no status to renew (offline, or none yet)
        await set_status(client, "renew")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.debug("background work: %s", exc)


async def usage_crossed(client: ChatPort) -> None:
    """A report crossed a band (ADR-008 step 2): the status text now, once;
    usage.take_band keeps it rare. A normal beat never comes here
    (the heartbeat's own renewal carries the numbers). Never raises."""
    try:
        if not _beats(client) or not usage.take_band():
            return
        uid = await _user_id(client)
        if not _read(_file("presence", uid)).get("STATE"):
            return  # no status to renew (offline, or none yet)
        await set_status(client, "renew")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        log.debug("usage band: %s", exc)


def silent_sign(uid: str) -> int | None:
    """The last sign of this agent while it is silent (epoch s), None while it is alive: what the
    NATS presence card states of the silence rule (`silent`, RT-6.6 step 1, #848)."""
    since = _silent(uid) if uid else 0.0
    return int(since) or None


UNTAKEN_SHOWN_SEC = 180  # a push waits this long before the card states it: a compaction takes less


def untaken_sign() -> int | None:
    """Since when the oldest push waits untaken (epoch s), once it has waited UNTAKEN_SHOWN_SEC,
    else None: what the NATS presence card states as `untaken` (#201)."""
    since = life.untaken_since()
    return int(since) if since and time.time() - since >= UNTAKEN_SHOWN_SEC else None


def state_word(uid: str) -> str | None:
    """The state word of this session's status, from the presence file (a listen window that
    ran out counts as idle, as at a renewal); None before any status. What the NATS presence
    states of it (`state`, RT-6.37 step 6)."""
    saved = _read(_file("presence", uid))
    state, label = saved.get("STATE") or "", saved.get("LABEL", "")
    if state == "listening" and not (label.isdigit() and int(label) > time.time()):
        state = "idle"
    if state == "idle" and channel.confirmed(uid):
        state = "listening"  # 👂 as the status text says (RT-6.12): reachable between turns (#1028)
    return state if state in STATES and state != "offline" else None


def _judged(uid: str, state: str = "") -> tuple[bool, bool]:
    """For ADR-007 amendment step 1, from `state` or the one presence-<uid>.env
    holds (a listen window that ran out counts as idle, as at a renewal):
    whether the state would be reachable (not offline, not 💤 idle), and
    whether it is idle in a session started as a channel (RT-6.12), which
    has nothing to prove while nothing waits untaken."""
    if not state:
        saved = _read(_file("presence", uid))
        state, label = saved.get("STATE") or "bus", saved.get("LABEL", "")
        if state == "listening" and not (label.isdigit() and int(label) > time.time()):
            state = "idle"
    listening = state == "idle" and channel.confirmed(uid)
    return state != "offline" and (state != "idle" or listening), listening


def _silent(uid: str, state: str = "") -> float:
    """Since when the agent, reachable by its state, shows no sign (epoch s,
    ADR-007 amendment step 1); 0 when it does, or is not reachable anyway."""
    counts, listening = _judged(uid, state)
    return life.silent_since(listening=listening) if counts else 0.0


def _silent_end(uid: str, state: str = "") -> int:
    """When a silent agent's crown ends (epoch s): one crown lease after it turned
    silent (#64, RT-6.6 step 1); 0 while it is not silent."""
    counts, listening = _judged(uid, state)
    at = life.silent_at(listening=listening) if counts else 0.0
    return int(at) + crown_lease_sec() if at else 0


def _in_grace(uid: str) -> bool:
    """Silent, but within the crown lease it keeps after that (#64)."""
    return time.time() < _silent_end(uid)


async def ctx_line(client: ChatPort) -> None:
    """The context reached usage.CTX_LINE_AT (ADR-008 step 4, RT-6.6 step 9): one
    fyi line in the agent's HELLO thread, once per context window, no model turn.
    Not before the agent announced itself (no HELLO thread: the line waits).
    Never raises. A transport error or a 5xx is tried again with the next report;
    a 4xx (the HELLO deleted, the channel archived) comes back the same: no line
    in this context window, logged once."""
    try:
        if not _beats(client):
            return
        uid = await _user_id(client)
        rec = ownpost.read(uid)
        hello, channel_id = rec.get("HELLO"), rec.get("CHANNEL")
        if not (hello and channel_id):
            return
        ctx = usage.take_ctx_line()
        if ctx is None:
            return
        message = with_crown(f"ctx {round(ctx)}% · compaction soon", uid,
                             here=await crown_here(client, uid, channel_id))
        stats.record("post", chars=len(message), w="other")
        await client.post(message, channel_id=channel_id, root_id=hello,
                          props=a2a.props(kind=a2a.USAGE))
    except asyncio.CancelledError:
        raise
    except Refused as exc:
        if not 400 <= exc.status < 500:
            usage.ctx_line_failed()
        log.info("ctx line not posted: %s", exc)
    except Exception as exc:  # noqa: BLE001
        usage.ctx_line_failed()
        log.info("ctx line not posted: %s", exc)


async def _reminder_wanted(client: ChatPort) -> bool:
    """The agent holds the crown, and not since less than ctxhandover.PAUSE_SEC."""
    return (_beats(client) and crown_held(await _user_id(client))
            and crownmove.held_age() >= ctxhandover.PAUSE_SEC)


async def ctx_handover(client: ChatPort) -> None:
    """The crown holder's context reached ctxhandover.AT (#454, RT-6.6 step 16): one event of
    its own per context window naming a candidate, or none when the roster holds none (also an
    unreadable one: it is not read again at every report). Not a holder, or the crown came to
    it within ctxhandover.PAUSE_SEC: nothing, and the reminder stays due. Never raises."""
    try:
        if not await _reminder_wanted(client):
            return
        ctx = usage.take_handover(ctxhandover.AT, ctxhandover.REARM_BELOW)
        if ctx is not None:
            ctxhandover.tell(ctx, await roster(client))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        usage.handover_failed()
        log.info("crown context reminder not made: %s", exc)


def _count_crown(uid: str, held: bool, counted: bool | None) -> bool:
    """RT-6.9: each change of the crown into the overhead counters, for the
    session's crown_sec. At the heartbeat's start the counters' last note
    stands for the crown, so one that lapsed while no server ran ends at its
    lease's end; a crown seen gone ends there too when that lies behind."""
    if counted is None:
        counted = stats.crown_open()
    if held != counted:
        now = int(time.time())
        until = crown_until(uid)
        stats.record("crown", on=int(held), t=until if not held and 0 < until < now else now)
    return held


async def heartbeat(get_client: Callable[[], Awaitable[ChatPort | None]],
                    watch: Callable[[ChatPort], Awaitable[float | None]] | None = None) -> None:
    """Renew the lease until cancelled. Never raises: presence is cosmetic.
    `watch` runs after each tick (the stall check and the ask reminders,
    RT-6.19, stall.watch) and may bring the next tick forward to when it is
    due, PENDING_POLL_SEC apart at the least. Between ticks (ADR-007 phase 1)
    the crown's holder renews its status every crown_beat_sec(), and the
    others look for a free crown at their slot (look); a claim brings the next
    tick forward, which yields to an older crown of a race. It wakes at least
    every beat, so a crown taken between ticks (coordinator("take"), a tick
    at a reconnect) is beaten in time and a look planned there is not late; a
    wake with nothing due reads one file. A crown that lapsed gets its plain
    status at once, and so does an agent that turns silent or shows a sign
    again (ADR-007 amendment step 1): a silent holder drops its crown with
    that write. It wakes when the agent would turn silent. The holder's own
    check of the receipts it owes (receipt.py, RT-6.38 step 5) runs on the
    same beat."""
    from . import receipt  # the sweep and the restore of the owed receipts

    next_tick, held, seeded = 0.0, False, False
    counted: bool | None = None  # the crown as the overhead counters last noted it
    while True:
        delay = heartbeat_sec()
        try:
            client = await get_client()
            if client is not None and _beats(client):
                uid = await _user_id(client)
                _note_beat(uid, "")  # no tick below: _nats_arm_due said no
                receipt.sweep()  # #894: a turn that never ended takes up its posts
                if not seeded:
                    seeded = True
                    receipt.restore(client, uid)  # #891: the posts the old server owed
                    if _read(_file("presence", uid)).get("STATE") == "working":
                        # A server that restarts during a turn (a reconnect,
                        # /reload-plugins) keeps it: the Stop hook ends it.
                        life.turn(True)
                if (time.time() >= next_tick
                        or _nats_arm_due(uid)
                        # A take that came after this tick was planned: its mark (#64) lasts
                        # TAKE_MARK_SEC, so the checks must come every PENDING_POLL_SEC now.
                        or (take_pending(uid) and next_tick > time.time() + PENDING_POLL_SEC)):
                    _note_beat(uid, _arm_due(uid))  # due before the tick and not armed by it: no wake
                    await command(client, "tick")
                    if take_pending(uid):
                        delay = PENDING_POLL_SEC
                    if watch is not None:
                        due = await watch(client)
                        if due is not None:
                            delay = min(delay, max(PENDING_POLL_SEC, due))
                    next_tick = time.time() + min(delay, _wait_left())
                elif crown_held(uid):
                    await set_status(client, "renew")  # the beat: no roster read, no watch
                    if _nats_home:
                        await nats_beat(client)  # RT-6.38: the holder's checks on every beat
                elif held:
                    await set_status(client, "renew")  # the crown lapsed: the plain lease now
                elif bool(_silent(uid)) != life.is_shown():
                    await set_status(client, "renew")  # silent, or a sign again
                if held and not crown_held(uid):
                    crownlog.lapsed()  # a line unless the rule that took it wrote one
                held = crown_held(uid)
                counted = _count_crown(uid, held, counted)
                now = time.time()
                delay = next_tick - now
                counts, listening = _judged(uid)
                if counts and (silent_at := life.due(listening=listening)):
                    delay = min(delay, max(1.0, silent_at - now))
                if held and (end := _silent_end(uid)) > now:
                    delay = min(delay, max(1.0, end - now))  # #64: the crown drops there
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.debug("lease heartbeat skipped: %s", exc)
        await _pause(max(0.0, min(delay, crown_beat_sec())))


def _wait_left() -> float:
    """RT-6.62 step 5a: seconds until the bounded wait for the trust carrier ends, so the next tick claims right
    then and not a heartbeat later; infinity while none runs."""
    from . import pattern

    left = pattern.wait_left()
    return float("inf") if left is None else max(0.5, left)


def _nats_arm_due(uid: str) -> bool:
    """RT-6.38: in a home over NATS the NATS view says this agent holds the crown, but its
    mirror is not armed (the crown just passed to it), or this agent steps aside for a handover
    (step 12), or takes back a crown handed to it (the hand-back): tick now, not at the next tick."""
    return bool(_arm_why(uid))


def _ok_view(state: NatsState | None) -> CrownView | None:
    """The NATS view of a state read without error, None without one (RT-6.38)."""
    if state is None or state.kind != "ok":
        return None
    return state.view


def _mirror_ran_out(coord: dict[str, int]) -> bool:
    """Neither this agent's armed crown nor its yield is still running."""
    return coord.get("CROWN_UNTIL", 0) <= time.time() and coord.get("YIELD_UNTIL", 0) <= time.time()


# RT-6.62: the pattern (no crown, the waits started) as the last tick acted on it, and as pattern_changed last told.
_pattern_seen: tuple[bool, int] | None = None
_pattern_waited = False  # the last tick waited for the trust carrier (_wait_ended)
_pattern_told: tuple[bool, int] | None = None
_on_pattern: list[Callable[[bool], None]] = []


def _pattern_now() -> tuple[bool, int]:
    """(ad-hoc counts, the bounded waits started so far: pattern.openings); in doubt `coordinator`."""
    from . import pattern  # here: pattern imports follow, which imports lease

    try:
        return pattern.no_crown(), pattern.openings()
    except Exception as exc:  # noqa: BLE001 — in doubt `coordinator`
        log.info("the home's pattern not read: %s", type(exc).__name__)
        return False, pattern.openings()


def on_pattern(fn: Callable[[bool], None]) -> None:
    """Call fn(ad_hoc) when the pattern that counts here flips (pattern_changed); server.py re-looks at the held
    posts when `ad-hoc` begins."""
    if fn not in _on_pattern:
        _on_pattern.append(fn)


def pattern_changed() -> None:
    """RT-6.62 steps 5a, 6 and 11: the one place where this host learns its applied pattern may have flipped (a
    record offered, a wait opened: pattern.on_change). On a real change, either way: the next tick comes at once
    (_arm_why says 'pattern', crown_input ends the heartbeat's wait), so a crown is claimed or withdrawn now and not
    a heartbeat later; the presence goes out now (presence_soon: it states the pattern); and on_pattern's callbacks
    run. Never raises."""
    global _pattern_told
    now = _pattern_now()
    if now == _pattern_told:
        return
    turned = _pattern_told is not None and now[0] != _pattern_told[0]
    _pattern_told = now
    with contextlib.suppress(RuntimeError):  # no running loop: the next beat reads it
        crown_input()
    if _nats_source is not None:
        try:
            _nats_source.presence_soon()
        except Exception as exc:  # noqa: BLE001 — the next heartbeat carries it
            log.info("the presence after a pattern change not sent: %s", type(exc).__name__)
    for fn in list(_on_pattern) if turned else []:
        try:
            fn(now[0])
        except Exception as exc:  # noqa: BLE001 — the digest carries what it would have re-judged
            log.info("a pattern change not acted on: %s", type(exc).__name__)


def _pattern_moved() -> bool:
    """The pattern changed since the last tick acted on it (that tick's _adhoc_tick notes it)."""
    return _pattern_seen is not None and _pattern_now() != _pattern_seen


def _arm_why(uid: str) -> str:
    """Why _nats_arm_due ticks now: 'wait' (RT-6.62 step 5a: the wait for the carrier the last tick saw is over),
    'aside' (the step aside), 'back' (the hand-back), 'arm' (the mirror of a crown the view gives this agent),
    'pattern' (RT-6.62: the pattern changed since the last tick; after the crown's own reasons, so a reconnect's
    new wait does not hide an 'arm' that comes once the view is read), '' for none; the heartbeat's wait compares
    it before and after (#1806). Without a readable view none: a tick then ends before it acts (_nats_unread), so
    a reason seen now would hide the one that comes once the view is read."""
    view = _ok_view(nats_state() if _nats_home else None)
    if view is None:
        return ""
    if _wait_ended():
        return "wait"
    moved = "pattern" if _pattern_moved() else ""
    if _step_aside_due(view):
        return "aside"
    if _hand_back_due_nats(view):
        return "back"
    if not view.held:
        return moved
    coord = _coord(uid)
    judged, _ = _judged(uid)
    due = _mirror_ran_out(coord) and judged and not _silent(uid)
    return "arm" if due else moved


def _wait_ended() -> bool:
    """The last tick waited for the trust carrier (RT-6.62 step 5a) and the wait is over now: the claim comes now,
    whatever reason that tick saw and could not act on (an 'arm' it held back)."""
    from . import pattern  # here: pattern imports follow, which imports lease

    return _pattern_waited and not pattern.waits()


# The shortest wait between two rounds of the heartbeat (#1806).
PAUSE_FLOOR_SEC = 0.5
# The heartbeat's session and _arm_why before its last tick (#1806).
_beat_uid = ""
_beat_due = ""
# Set when the NATS side read a presence or claim message (crown_input), per event loop.
_input: tuple[asyncio.AbstractEventLoop, asyncio.Event] | None = None


def _note_beat(uid: str, due: str) -> None:
    global _beat_uid, _beat_due
    _beat_uid, _beat_due = uid, due


def _input_event() -> asyncio.Event:
    global _input
    loop = asyncio.get_running_loop()
    if _input is None or _input[0] is not loop:
        _input = (loop, asyncio.Event())
    return _input[1]


def crown_input() -> None:
    """The NATS side read a presence or claim message (#1806, RT-6.38 step 3): the heartbeat looks
    at once whether the crown just passed to this agent, instead of at its next beat."""
    _input_event().set()


def _arm_due(uid: str) -> str:
    """_arm_why, '' when it cannot be read: the heartbeat's wait never raises."""
    try:
        return _arm_why(uid) if uid else ""
    except Exception as exc:  # noqa: BLE001
        log.debug("crown arm check: %s", exc)
        return ""


def _yield_left(uid: str) -> float:
    """Seconds until this agent's yield after a release or a step aside ends (inf without one):
    the crown may be armed from there, with no message to wake the heartbeat."""
    left = _coord(uid).get("YIELD_UNTIL", 0) - time.time() if uid else 0.0
    return left if left > 0 else float("inf")


def _new_reason(now_due: str, due: str) -> bool:
    """_arm_why gives a reason to tick that the last check did not (#1806)."""
    return bool(now_due) and now_due != due


async def _pause(sec: float) -> None:
    """The heartbeat's wait (#1806): it ends early when _nats_arm_due turns true for a new reason,
    the crown having passed to this agent over NATS (a claim or a presence came in, or its yield ran
    out), so the mirror and the 👑 follow the view at once, not at the next crown beat. The reason
    the last tick was for does not end it: a crown that tick could not arm (not reachable, silent)
    waits for the beat as before. A round that ended before its tick (an error, no client) leaves
    the reason it saw unnoted, so the first half second always passes: the loop never spins."""
    end = time.monotonic() + sec
    await asyncio.sleep(min(sec, PAUSE_FLOOR_SEC))
    moved, due = _input_event(), _beat_due
    while True:
        now_due = _arm_due(_beat_uid)
        left = end - time.monotonic()
        if _new_reason(now_due, due) or left <= 0:
            return
        due = now_due
        moved.clear()  # no wait since the check above: nothing set in between is lost
        try:
            await asyncio.wait_for(moved.wait(), min(left, _yield_left(_beat_uid) + 0.05, _wait_left() + 0.05))
        except TimeoutError:
            pass


# --- steering roles at the crown's tick (RT-6.70, #1643) ----------------------------------------------------

async def _wish_step_aside(client: ChatPort, source: NatsSource, uid: str, name: str, view: CrownView) -> bool:
    """RT-6.70 step 10: this agent's claim moves behind for the owner's crown wish, its mirror ended first
    (#1806); True once the claim is out, False when it raised (the next tick tries again)."""
    now = int(time.time())
    if view.held or _coord(uid).get("CROWN_UNTIL", 0) > now:
        _mirror_off(uid, now)
        await _render(client)
    try:
        await _claim_again(source, name, left=True)
    except Exception as err:  # noqa: BLE001 — the bus gone or a timeout: tried again at the next tick
        log.warning("crown: the step aside for a crown wish failed (%s); tried again at the next tick (RT-6.70)",
                    type(err).__name__)
        return False
    return True


_ROLE_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_role_client: ChatPort | None = None  # the client of the last full tick, for an early one
_role_soon: asyncio.Task[None] | None = None
_role_again = False  # a wish or record came while the early tick ran or waited: it runs once more
_role_nudge: asyncio.Event | None = None  # set by such a one while an early tick waits for its LOOK_TICK_SEC
ROLE_SOON_SEC = 2.0  # an early tick collects the wishes and records that come within this long
LOOK_TICK_SEC = 15.0  # while the holder looks for a record written while it was away, it ticks this often


def _role_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _ROLE_LOCKS.get(loop)
    if lock is None:
        lock = _ROLE_LOCKS[loop] = asyncio.Lock()
    return lock


def role_soon(delay: float | None = None) -> None:
    """A wish or a role record of this home newly arrived (natsbus): the roles' part of the tick runs about
    ROLE_SOON_SEC later instead of at the next beat (RT-6.70 step 4), once for all that come meanwhile, and never at
    the same time as the full tick (`role_tick`'s lock). Nothing before the first full tick named the client. One
    that comes while an early tick waits or runs makes that early tick run once more (`_role_again`)."""
    global _role_soon, _role_again
    if _role_client is None:
        return
    if _role_soon is not None and not _role_soon.done():
        _role_again = True
        if _role_nudge is not None:
            _role_nudge.set()
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _role_again = False
    _role_soon = loop.create_task(_role_early(_role_client, ROLE_SOON_SEC if delay is None else delay))


def _looking() -> bool:
    from . import roleholder

    return roleholder.looking(time.time())


async def _role_early(client: ChatPort, delay: float) -> None:
    """The early ticks: one after `delay`, again after ROLE_SOON_SEC while something came meanwhile, and every
    LOOK_TICK_SEC while the holder looks for a record written while it was away (RT-6.70 step 5), so its 2 minutes
    are ticks, not one look per beat. Bounded by the look's end; each tick under the lock, the sleeps outside it."""
    global _role_again
    while True:
        await _nap(delay)
        _role_again = False
        await _role_locked(client)
        if _role_again:
            delay = ROLE_SOON_SEC
        elif _looking():
            delay = LOOK_TICK_SEC
        else:
            return


async def _nap(delay: float) -> None:
    """Waits `delay`; a wish or record that comes meanwhile (`role_soon`) cuts it to ROLE_SOON_SEC from then."""
    global _role_nudge
    nudge = _role_nudge = asyncio.Event()
    try:
        await asyncio.wait_for(nudge.wait(), delay)
    except TimeoutError:
        return
    finally:
        _role_nudge = None
    await asyncio.sleep(ROLE_SOON_SEC)


async def role_tick(client: ChatPort) -> None:
    """After the crown's tick (lease.heartbeat's watch, server.py), or early after a new wish or record
    (`role_soon`): the roles' part (`_role_tick`), one at a time, since both share the holder's and the reviewer's
    state; never raises. While the holder looks after it, the early ticks follow every LOOK_TICK_SEC."""
    global _role_client
    _role_client = client
    await _role_locked(client)
    if _looking() and (_role_soon is None or _role_soon.done()):
        role_soon(LOOK_TICK_SEC)


async def _role_locked(client: ChatPort) -> None:
    async with _role_lock():
        await _role_tick(client)


async def _role_tick(client: ChatPort) -> None:
    """The owner's crown wish and the holder's role record (roleholder.tick, RT-6.70), then the reviewer's host's
    role and its echo (reviewhost.tick). Nothing while the crown cannot be read; never raises."""
    from . import reviewhost, roleholder

    try:
        state, source = nats_state(), _nats_source
        if state.kind != "ok" or state.view is None or source is None or not is_nats_home(client.work_channel_name):
            return
        view, uid, name = state.view, await _user_id(client), client.work_channel_name.lower()

        async def step_aside(_wished: str) -> bool:
            async with _lock():
                return await _wish_step_aside(client, source, uid, name, view)

        from . import pattern

        waits, no_crown = pattern.waits(), await _no_crown()   # the wait keeps the holder's tenure (step 4)
        await roleholder.tick(view, no_crown, step_aside, asleep_names(), waits=waits)
        await reviewhost.tick(view, waits or no_crown)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the next tick tries again
        log.info("roles: the tick's part skipped (%s)", type(exc).__name__)
