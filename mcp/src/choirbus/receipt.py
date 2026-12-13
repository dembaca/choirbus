"""The 👑's receipts and the claim over a missing one (ADR-007 steps 3 to 5 and
amendment step 2, phase E; RT-6.6 step 10, RT-6.12 step 7, RT-6.25 step 6).

A post that wakes the crown holder in its home (a human's plain post, a mention
of the holder there, a question routed to it) gets a receipt from the holder's
server, no model turn:

- **👀 when the agent has it.** A push is taken up (life.py: a turn begins or a
  tool call comes), and a post `wait_for_events` returns is delivered with that
  return (the Stop hook's drain, a listen window's wake, the OpenCode plugin).
  Without a channel only that return delivers it.
- **⏳ at once while a turn runs** (decided 2026-11-12: every waking post, not
  only a push): the server has it, the agent gets it with the next turn; the
  👀 follows at the take-up.

Every other server of the home that would count the post as such a wake (its
own trust: a post it would gate starts nothing, RT-6.16) watches it, but only
when the holder's status shows the receipt marker (lease.RECEIPT_MARK; decided
2026-11-12: an older plugin's holder is judged as before). It hears the
holder's reaction on its WebSocket; without one it reads the reactions after
CB_ACK_WAIT_SEC and once more SECOND_LOOK_SEC later. Still neither 👀 nor ⏳:
the holder's server or its WebSocket is gone, or its session takes nothing up,
and this agent claims at its slot after the wait (lease.take_over), the oldest
that stands first, then posts crown_taken.

The posts a server owes a receipt for are kept in `receipts-<key>.env` in the state
directory (#891, RT-6.12 step 7), so a restart or a `--resume` gives them back (`restore`);
what it watches of the holder's is in memory, a new server watches nothing. A turn whose
Stop hook never ran (an interrupt, a failed hook) is ended for the receipts after
TURN_QUIET_SEC without a sign of the agent (`sweep`, #894).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Callable, Coroutine, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import a2a, channel, gate, identity, lease, life, session_file, tasks, unread
from .ids import dm_seq
from .model import Mark, Post, Reaction
from .natsbus import is_nats_user

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

# ADR-007 step 3: the one more look after the wait.
SECOND_LOOK_SEC = 10.0
# A receipt owed longer than this is forgotten (the agent never took it up).
KEEP_SEC = 3600.0
# A turn that shows no sign of the agent (a tool call, a hook, the listener's read) for this
# long is taken as ended for the receipts: the Stop hook never ran (#894), so the posts that
# came during it get their 👀 (the agent has them queued) instead of staying at ⏳.
TURN_QUIET_SEC = 600.0
# The posts that got a receipt owed (an edit that wakes later is receipted once, #892), newest last.
_RECEIPTED_MAX = 512
OWED_MAX = 50  # at most this many owed posts are kept in the file
_OWED_ID = re.compile(r"[A-Za-z0-9:@_-]{1,64}")

# Set by server.py: the session takes pushes (a confirmed channel, RT-6.12), so a
# take-up delivers what was pushed; without one only wait_for_events does.
pushes: Callable[[], bool] = lambda: False  # noqa: E731

_client: ChatPort | None = None
# The holder's side: post id -> (it came during a turn, when): its 👀 waits for the take-up.
_owed: dict[str, tuple[bool, float]] = {}
# Of those, the posts the crown's holder owes as the holder (the rest are this agent's own: as an
# addressee, or as the awaited taker before its take lands, #618).
_crown_owed: set[str] = set()
# The posts whose ⏳ or 👀 this server set (the call succeeded): the holder's own receipt, which
# `silent_holder` counts without reading it back. A post of a person comes back through the
# bridge's history, which leaves out every bot's reaction (#845), so the read never shows it.
_set_by_me: dict[str, float] = {}
_tasks: set[asyncio.Task[None]] = set()
# The posts a receipt was ever owed for (once per post, also for an edit that wakes later).
_ever: OrderedDict[str, None] = OrderedDict()
_uid = ""  # whose state file keeps the owed posts (#891); "" none yet


@dataclass
class _Watch:
    at: float      # when this server saw the post
    holder: str    # the holder's id then
    due: float     # the next look
    step: int = 0  # 0 the look after the wait, 1 the second look, 2 the claim at the slot
    slot: int = 0


_watch: dict[str, _Watch] = {}


def reset() -> None:
    """A new process's state (tests)."""
    global _client, _last_failure, _uid
    _client = None
    _uid = ""
    _owed.clear()
    _crown_owed.clear()
    _ever.clear()
    _set_by_me.clear()
    _watch.clear()
    _counts.update(set=0, failed=0)
    _last_failure = ""


def _path(uid: str) -> Any:
    key = session_file.state_key(uid)
    return session_file.state_dir() / f"receipts-{key}.env" if key else None


def _save() -> None:
    """Keep the owed posts in the state directory (#891): one line each, `<post id> <when, epoch
    s>`, the newest last. Never raises: a receipt is not worth a lost post."""
    path = _path(_uid) if _uid else None
    if path is None:
        return
    try:
        if not _owed:
            path.unlink(missing_ok=True)
            return
        rows = list(_owed.items())[-OWED_MAX:]
        session_file.write_private(path, "".join(f"{p} {int(at)}\n" for p, (_, at) in rows))
    except OSError as exc:
        log.info("receipts owed not kept: %s", exc)


def restore(client: ChatPort, uid: str) -> None:
    """A new server of the session (a restart, `--resume`) takes back the posts the old one owed
    a receipt for (#891), none older than KEEP_SEC. The ⏳ they got stays on the post; their 👀
    follows at the next take-up, as before the restart. Once per process; never raises."""
    global _client, _uid
    if _uid == uid or not uid:
        return
    _client, _uid = client, uid
    path = _path(uid)
    try:
        lines = path.read_text().splitlines() if path is not None else []
    except OSError:
        return
    cutoff = time.time() - KEEP_SEC
    for line in lines:
        f = line.split()
        if len(f) == 2 and _OWED_ID.fullmatch(f[0]) and f[1].isdigit() and int(f[1]) >= cutoff:
            # not busy: no turn of the old server runs on (a running one is `life.turn(True)` again)
            _owed.setdefault(f[0], (False, float(f[1])))
            _remember(f[0])


def _remember(pid: str) -> None:
    _ever[pid] = None
    _ever.move_to_end(pid)
    while len(_ever) > _RECEIPTED_MAX:
        _ever.popitem(last=False)


def sweep() -> None:
    """The heartbeat's look (#894): a turn that shows no sign of the agent for TURN_QUIET_SEC never
    got its Stop hook (an interrupt, a failed hook), so its posts would keep ⏳ and get no 👀
    until the next prompt. They are taken up now, as at a turn's end (the agent has them queued)."""
    if life.in_turn() and time.time() - life.last_sign() >= TURN_QUIET_SEC:
        _taken(True)


def wakes_holder(post: Post, cls: str, holder_id: str, holder_name: str, home: str) -> bool:
    """The post wakes the holder in its home (RT-6.12 step 3, RT-6.6 step 5): it
    names the holder (a question routed to it is such a mention, RT-6.25), or it
    is a human's plain post naming no agent and not everyone. Never a system
    post, the holder's own or an agent's quiet line."""
    if not post.id or post.channel_id != home or post.type or post.user_id == holder_id:
        return False
    if cls in gate.AGENTS and post.kind in a2a.QUIET:
        return False
    if unread.names_me(post.message, holder_id, holder_name):
        return True
    return (cls not in gate.AGENTS and not post.from_webhook
            and not tasks.mentions(post.message) and not channel.broadcast(post.message))


async def arrived(client: ChatPort, post: Post, uid: str, gated: bool, mine: bool = False,
                  kind: str = "", dm: bool = False, edited: bool = False) -> None:
    """A live post the inbox queued (websocket_inbox._on_post), after its gate.
    A crown_taken naming this agent goes to the lease (it yields at its tick).
    The receipt is owed by whom the post wakes, as `channel.wake_reason` pushes
    (RT-6.12 step 7, #813): the addressee of a mention (`kind`, as the inbox read
    it, by any of its names) or a reply in its own thread (`mine`, not an fyi
    post), in the home, a guest channel or the lobby; the crown holder, or the
    awaited taker (#618), for a post that wakes only the crown (`crown_owes`), and
    neither for a human's reply in another agent's thread. A DM (`dm`) is owed by its addressee
    when a NATS agent sent it (#890: the reaction goes on the DM lane to that agent); a DM
    of a Mattermost bot (relayed) or a group DM has no NATS route and is none. An owed receipt is a ⏳ now while a turn runs
    and a 👀 at the take-up. Else, with a marked holder, a post that wakes the
    holder is watched (the same `crown_owes`). An edited post that now wakes this agent
    (`edited`, RT-6.12 step 3) is receipted once like a new one, and never watched (#892).
    Never raises."""
    global _client, _uid
    _client = client
    if uid and not _uid:
        restore(client, uid)  # the first post of a process that has not yet run the heartbeat's restore
    try:
        if post.kind == a2a.CROWN_TAKEN:
            if lease.a2a_holder(post.props) == uid and post.user_id != uid:
                lease.ousted(post.user_id, post.create_at / 1000)
            return
        if gated:
            return  # RT-6.16: a post this server gates starts nothing
        me = await identity.self_name(client)
        cls = (await gate.author_classes(client, [post]))[0]
        owes = await _owes(client, post, uid, me, cls, mine, kind, dm)
        if owes:
            held = await _held_here(client, post, cls, uid, me)
            _owe(client, post, held)
        elif not edited:
            await _watch_holder(client, post, uid, cls)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a receipt is never worth a lost post
        log.info("receipt: post %s not judged: %s", post.id or None, exc)


async def _held_here(client: ChatPort, post: Post, cls: str, uid: str, me: str) -> bool:
    """The post wakes the crown this agent holds in its home, whatever else it also is (a routed
    question names the holder, RT-6.25): it counts toward the self-yield (`silent_holder`)."""
    return (lease.crown_held(uid) and post.channel_id == await lease.home_id(client)
            and await crown_owes(client, post, cls, uid, me, post.channel_id))


def _owe(client: ChatPort, post: Post, held: bool) -> None:
    """Record the receipt this agent owes for the post: a ⏳ now while a turn runs, the 👀 at
    the take-up. Only the posts the holder owes as the holder feed the self-yield
    (`silent_holder`); the awaited taker's window posts stay its own."""
    if post.id in _ever:
        return  # once per post: a replay after a restart, an edit of one already receipted (#892)
    now = time.time()
    for pid in [p for p, (_, at) in _owed.items() if now - at > KEEP_SEC]:
        _owed.pop(pid, None)
        _crown_owed.discard(pid)
    for pid in [p for p, at in _set_by_me.items() if now - at > KEEP_SEC]:
        del _set_by_me[pid]
    busy = life.in_turn()
    _owed[post.id] = (busy, now)
    _remember(post.id)
    if held:
        _crown_owed.add(post.id)
    _save()
    if busy:
        _spawn(_react(client, [post.id], Mark.WAITS))


async def _watch_holder(client: ChatPort, post: Post, uid: str, cls: str) -> None:
    """A member's side: with a marked holder, a post that wakes the holder is watched for its
    receipt (ADR-007 step 3), by the same `crown_owes`."""
    holder, name, marked = lease.holder()
    if lease.crown_held(uid) or not (holder and marked):
        return  # holding: nothing to watch; no holder seen, or an older plugin's: judged as before
    home = await lease.home_id(client)
    if post.channel_id != home or post.user_id == holder:
        return
    if cls in (gate.OTHER, gate.FOREIGN) and await gate.active(client):
        return  # its own trust (RT-6.16): it would not count the post as a wake
    if await crown_owes(client, post, cls, holder, name, home):
        now = time.time()
        _watch[post.id] = _Watch(at=now, holder=holder, due=now + life.ack_wait_sec())


async def crown_owes(client: ChatPort, post: Post, cls: str, holder_id: str, holder_name: str,
                     home: str) -> bool:
    """The post wakes the crown's holder (RT-6.6 step 5): `wakes_holder`, but not a human's reply
    in another agent's thread (`gate.other_agents_thread`), which is that agent's and wakes the
    crown only where it names the holder. One rule for the holder's own receipt and for the
    peers' watch of it."""
    if not wakes_holder(post, cls, holder_id, holder_name, home):
        return False
    if not post.root_id or cls in gate.AGENTS or unread.names_me(post.message, holder_id, holder_name):
        return True
    return not await gate.other_agents_thread(client, post.root_id, holder_id)


CROWN, ADDRESSED = "crown", "addressed"
BROADCAST = "broadcast"  # a post for all agents (`@channel`, `@here`, `@all`, `to all`): each one is woken


def _dm_route(post: Post) -> bool:
    """#890: a DM from a NATS agent has a reaction lane back to it; any other (a relayed bot's,
    a group DM) has no route."""
    return dm_seq(post.id) is not None and is_nats_user(post.user_id)


async def _owes(client: ChatPort, post: Post, uid: str, me: str, cls: str, mine: bool, kind: str,
                dm: bool = False) -> str:
    """What this agent owes for the post: CROWN (it wakes the crown's holder here), ADDRESSED
    (it wakes this agent as its addressee), or "" (nothing), by the rules `channel.wake_reason`
    pushes by."""
    if not post.id or post.type or post.user_id == uid:
        return ""
    if cls in gate.AGENTS and post.kind in a2a.QUIET:
        return ""
    if dm or kind == "dm":
        return ADDRESSED if _dm_route(post) else ""
    if await _names_me(client, post, kind):
        return ADDRESSED
    crown = lease.wakes_as_crown(uid) and post.channel_id == await lease.home_id(client)
    if crown and await crown_owes(client, post, cls, uid, me, post.channel_id):
        return CROWN
    return ADDRESSED if mine and await _thread_wakes(client, post, cls, uid, crown) else ""


async def _names_me(client: ChatPort, post: Post, kind: str) -> bool:
    """The post names this agent, by any of its names, in the home, a guest channel or the lobby
    (`mention`), or is a broadcast in the home: it wakes every agent of the home and the lobby, but
    only the home's agents receipt it (#893), in the lobby every agent of every project would
    answer with a 👀."""
    return kind == "mention" or (kind == BROADCAST and post.channel_id == await lease.home_id(client))


async def _thread_wakes(client: ChatPort, post: Post, cls: str, uid: str, crown: bool) -> bool:
    """A reply in this agent's own thread wakes it, but not an fyi post (RT-6.14) and, where it
    holds the crown, not a human's reply in another agent's thread."""
    if post.from_webhook or post.intent == a2a.FYI:
        return False
    other = crown and post.root_id and cls not in gate.AGENTS
    return not (other and await gate.other_agents_thread(client, post.root_id, uid))


def _taken(boundary: bool) -> None:
    """life's take-up (ADR-007 amendment step 2): with pushes, the 👀 for what was
    pushed; a tool call takes up what came while no turn ran, a turn's begin or
    end also what came during the turn before. A 👀 at a turn's end means the
    agent has the post, or has it queued for its next turn (RT-6.12 step 4)."""
    if not pushes():
        return
    _give([p for p, (busy, _) in _owed.items() if boundary or not busy])


life.on_take_up(_taken)


def delivered(post_ids: Iterable[str]) -> None:
    """wait_for_events returned these posts: delivered, so the 👀 for those owed."""
    _give([p for p in post_ids if p in _owed])


def _give(ids: list[str]) -> None:
    for pid in ids:
        _owed.pop(pid, None)
        _crown_owed.discard(pid)
    if ids:
        _save()
    if ids and _client is not None:
        _spawn(_react(_client, ids, Mark.SEEN))


def _spawn(coro: Coroutine[Any, Any, None]) -> None:
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()  # no loop (a sync caller): no receipt
        return
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


_counts = {"set": 0, "failed": 0}
_last_failure = ""


def info() -> dict[str, Any]:
    """bus_info's `receipts` (#813): the posts owed a receipt now, the reactions set (⏳ and 👀 each
    count) and failed since the start, and the last failure's text."""
    return {"owed": len(_owed), **_counts, **({"last_failure": _last_failure} if _last_failure else {})}


async def _react(client: ChatPort, ids: list[str], mark: Mark) -> None:
    """Put the receipt on each post; a failed call is tried once more (the
    amendment's open question: a WebSocket dead one way); one that fails twice
    is a warning and counted (`info`), never silent."""
    global _last_failure
    for pid in ids:
        for attempt in (1, 2):
            try:
                await client.add_reaction(pid, a2a.receipt_reaction(mark))
                _counts["set"] += 1
                _set_by_me[pid] = time.time()
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — the others may claim: a clean handover
                if attempt == 2:
                    _counts["failed"] += 1
                    _last_failure = f"{mark.value} on {pid}: {type(exc).__name__}: {exc}"[:200]
                    log.warning("receipt %s not set on %s: %s", mark.value, pid, exc)


def heard(reaction: Reaction) -> None:
    """A reaction on the WebSocket: the watched holder's 👀 or ⏳ ends the watch,
    so an answered post costs nothing."""
    w = _watch.get(reaction.post_id)
    if w is not None and reaction.user_id == w.holder and a2a.receipt_of(reaction.emoji_name):
        del _watch[reaction.post_id]


def due() -> float:
    """When the next watched post is due for a look (epoch s); 0 none."""
    return min((w.due for w in _watch.values()), default=0.0)


async def _receipted(client: ChatPort, pid: str, holder: str) -> bool:
    return any(r.user_id == holder and a2a.receipt_of(r.emoji_name)
               for r in await client.reactions(pid))


async def check(client: ChatPort) -> bool:
    """The watched posts whose look is due (ADR-007 step 3): a receipt ends the
    watch; none after the wait, one more look SECOND_LOOK_SEC later; none then,
    this agent's slot (lease.slot_over) after the wait, and a claim there
    (lease.take_over) when nobody took it before. True when it claimed."""
    now, wait = time.time(), life.ack_wait_sec()
    for pid, w in list(_watch.items()):
        if w.due > now:
            continue
        try:
            if w.step < 2 or w.slot > 1:
                if await _receipted(client, pid, w.holder):
                    del _watch[pid]
                    continue
            if w.step == 0:
                w.step, w.due = 1, w.at + wait + SECOND_LOOK_SEC
                continue
            if w.step == 1:
                w.slot = await lease.slot_over(client, w.holder)
                if not w.slot:
                    del _watch[pid]
                    continue
                w.step, w.due = 2, w.at + wait + lease.SLOT_SEC * w.slot
                if w.due > now:
                    continue
            del _watch[pid]
            if await lease.take_over(client, w.holder, pid):
                _watch.clear()  # this agent holds the crown now
                return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — unsure: no claim
            log.info("receipt watch of %s ended: %s", pid, exc)
            _watch.pop(pid, None)
    return False


async def silent_holder(client: ChatPort, uid: str) -> bool:
    """RT-6.38 step 5: in a NATS home nobody takes the crown over by receipts, the
    holder's own server yields. True when a post that needs this holder (the posts
    `arrived` owes a receipt for, the set a peer would watch) is older than the wait
    and has neither 👀 nor ⏳; those posts are then forgotten, so it counts once. A receipt this
    server set itself counts as it stands (#845): the read back cannot show a bot's reaction on a
    person's post, so a holder busy in a long turn would yield its crown over its own ⏳.
    Unreadable reactions: not silent."""
    now, wait = time.time(), life.ack_wait_sec()
    old = [p for p, (_, at) in _owed.items() if p in _crown_owed and now - at >= wait]
    try:
        for pid in old:
            if pid not in _set_by_me and not await _receipted(client, pid, uid):
                for p in old:
                    _owed.pop(p, None)
                    _crown_owed.discard(p)
                _save()
                return True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — unsure: no yield
        log.info("receipt of %s not read: %s", old, exc)
    return False


lease.unreceipted = silent_holder


def _forget_crown_owed() -> None:
    """A hold began (or ended): the crown's posts of an earlier hold are forgotten; the receipts this
    agent owes as an addressee stay (the awaited taker keeps its window's, #618)."""
    for pid in list(_crown_owed):
        _owed.pop(pid, None)
    _crown_owed.clear()
    _save()


lease.hold_began = _forget_crown_owed


async def missing(client: ChatPort, pid: str, holder_name: str) -> bool:
    """RT-6.25 step 6 (ADR-007 step 5): the question `pid` to the 👑 `holder_name`
    has neither its 👀 nor its ⏳ after the wait, from a holder that sets
    receipts, or no 👀 from one that turned silent (its ⏳ counts no more): the
    human is asked now. A holder without the marker is judged as before (False).
    Raises when Mattermost cannot be read."""
    holder, state = await lease.receipt_holder(client, holder_name)
    if not holder:
        return False
    found = [a2a.receipt_of(r.emoji_name) for r in await client.reactions(pid) if r.user_id == holder]
    if state == "silent":
        return Mark.SEEN not in found
    return not found
