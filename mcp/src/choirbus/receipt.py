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

(The members' watch of the holder's receipt and the claim over a missing one, ADR-007 steps 3 and
4, were the Mattermost election's and are gone, #902: in a home over NATS the holder's own server
yields a crown it cannot receipt for, `silent_holder`, RT-6.38 step 5.)

The posts a server owes a receipt for are kept in `receipts-<key>.env` in the state
directory (#891, RT-6.12 step 7), so a restart or a `--resume` gives them back (`restore`);
A turn whose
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
from typing import TYPE_CHECKING, Any

from . import a2a, channel, gate, identity, lease, life, session_file, statuspost, tasks, unread
from .ids import dm_seq
from .model import Mark, Post
from .natsbus import is_nats_user

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

# ADR-007 step 3: the one more look after the wait.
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
# Set by server.py: the post waits in the pusher's bundle (RT-6.12 step 3), so no take-up has it yet.
bundled: Callable[[str], bool] = lambda _pid: False  # noqa: E731

_client: ChatPort | None = None
# The holder's side: post id -> (it came during a turn, when): its 👀 waits for the take-up.
_owed: dict[str, tuple[bool, float]] = {}
# Of those, the posts the crown's holder owes as the holder (the rest are this agent's own: as an
# addressee, or as the awaited taker before its take lands, #618).
_crown_owed: set[str] = set()
# The posts whose ⏳ or 👀 this server set (the call succeeded): the holder's own receipt, which
# `silent_holder` counts without reading it back. A post of a person comes back through the
# bridge's history, whose `reactions` leave out every bot's (#845) and whose `agent_reactions` name
# 👀 alone (#1841, RT-6.42 step 11); the NATS port keeps the agents' reactions on it as they come
# (bounded, for a day) but forgets them on a restart, so the read may show no ⏳ of before.
_set_by_me: dict[str, float] = {}
_tasks: set[asyncio.Task[None]] = set()
# The posts a receipt was ever owed for (once per post, also for an edit that wakes later).
_ever: OrderedDict[str, None] = OrderedDict()
_uid = ""  # whose state file keeps the owed posts (#891); "" none yet


def reset() -> None:
    """A new process's state (tests)."""
    global _client, _last_failure, _uid
    _client = None
    _uid = ""
    _owed.clear()
    _crown_owed.clear()
    _ever.clear()
    _set_by_me.clear()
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
    post, a bridge's copy (its original is the post), the holder's own or an agent's quiet line."""
    if not post.id or post.channel_id != home or post.type or post.user_id == holder_id:
        return False
    if tasks.mirrored(post):
        return False
    if cls in gate.AGENTS and post.kind in a2a.QUIET:
        return False
    if unread.names_me(post.message, holder_id, holder_name):
        return True
    return (cls not in gate.AGENTS and not post.from_webhook
            and not tasks.mentions(post.message) and not channel.broadcast(post.message))


async def arrived(client: ChatPort, post: Post, uid: str, gated: bool, mine: bool = False,
                  kind: str = "", dm: bool = False, status: str = "") -> None:
    """A live post the inbox queued (websocket_inbox._on_post), after its gate.
    The receipt is owed by whom the post wakes, as `channel.wake_reason` pushes
    (RT-6.12 step 7, #813): the addressee of a mention (`kind`, as the inbox read
    it, by any of its names) or a reply in its own thread (`mine`, not an fyi
    post), in the home, a guest channel or the lobby; the crown holder, or the
    awaited taker (#618), for a post that wakes only the crown (`crown_owes`), or the first
    agent of a person's circle for that person's plain post (RT-6.53 step 6), and
    neither for a human's reply in another agent's thread. A DM (`dm`) is owed by its addressee
    when a NATS agent sent it (#890: the reaction goes on the DM lane to that agent); a DM
    of anyone else or a group DM has no NATS route and is none. An owed receipt is a ⏳ now while a turn runs
    and a 👀 at the take-up. An edited post that now wakes this agent
    (RT-6.12 step 3) is receipted once like a new one (#892). `status`: an agent's pure status
    post (statuspost.of): an `ACK` that wakes nobody owes nothing; the rest owe the receipt their
    delivery brings, the holder's bundle included, but never the crown (`silent_holder`).
    Never raises."""
    global _client, _uid
    _client = client
    if uid and not _uid:
        restore(client, uid)  # the first post of a process that has not yet run the heartbeat's restore
    try:
        if gated or statuspost.later(status, holder=False):
            return  # RT-6.16: a post this server gates starts nothing; nor does one that waits for the digest
        me = await identity.self_name(client)
        cls = (await gate.author_classes(client, [post]))[0]
        if status == statuspost.TAKES or await _owes(client, post, uid, me, cls, mine, kind, dm):
            held = not status and await _held_here(client, post, cls, uid, me)
            _owe(client, post, held)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a receipt is never worth a lost post
        log.info("receipt: post %s not judged: %s", post.id or None, exc)


async def _held_here(client: ChatPort, post: Post, cls: str, uid: str, me: str) -> bool:
    """The post wakes the crown this agent holds in its home, whatever else it also is (a routed
    question names the holder, RT-6.25): it counts toward the self-yield (`silent_holder`)."""
    return (lease.crown_held(uid) and post.channel_id == await lease.home_id(client)
            and await crown_owes(client, post, cls, uid, me, post.channel_id))


def owe_open_call(client: ChatPort, post: Post) -> None:
    """RT-6.62 step 7: an open call the pass-on brought to this agent went to the model (opencall.hand_over): its
    👀 at the take-up, as for any post that wakes it (never the holder's self-yield). Never raises."""
    try:
        _owe(client, post, False)
    except Exception as exc:  # noqa: BLE001 — a receipt is never worth a lost post
        log.info("receipt: open call %s not owed: %s", post.id or None, exc)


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


async def crown_owes(client: ChatPort, post: Post, cls: str, holder_id: str, holder_name: str,
                     home: str, circle: bool = False) -> bool:
    """The post wakes the crown's holder (RT-6.6 step 5): `wakes_holder`, but not a human's reply
    in another agent's thread (`gate.other_agents_thread`), which is that agent's and wakes the
    crown only where it names the holder. One rule for the holder's own receipt and for the
    peers' watch of it. `circle`: asked for the first agent of the author's circle (RT-6.53
    step 6), whose thread rule counts any reachable peer that posted there."""
    if not wakes_holder(post, cls, holder_id, holder_name, home):
        return False
    if not post.root_id or cls in gate.AGENTS or unread.names_me(post.message, holder_id, holder_name):
        return True
    return not await gate.other_agents_thread(client, post.root_id, holder_id, circle=circle)


CROWN, ADDRESSED = "crown", "addressed"
BROADCAST = "broadcast"  # a post for all agents (`@channel`, `@here`, `@all`, `to all`): each one is woken


def _dm_route(post: Post) -> bool:
    """#890: a DM from a NATS agent has a reaction lane back to it; any other (a person's, a group
    DM) has no route."""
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
    wake = await _plain_wake_here(client, post, uid)
    if owed := await _plain_owes(client, post, cls, uid, me, wake):
        return owed
    return ADDRESSED if mine and await _thread_wakes(client, post, cls, uid, wake == lease.WAKE_CROWN) else ""


async def _plain_owes(client: ChatPort, post: Post, cls: str, uid: str, me: str, wake: str) -> str:
    """What a plain post's wake (lease.plain_wake) owes: CROWN for the holder, ADDRESSED for the first of a circle
    and for the agent an open call woke (RT-6.62 step 7: opencall.is_call judged the post), else ''."""
    if wake == lease.WAKE_OPEN:
        return ADDRESSED
    if wake and await crown_owes(client, post, cls, uid, me, post.channel_id, circle=wake == lease.WAKE_CIRCLE):
        return CROWN if wake == lease.WAKE_CROWN else ADDRESSED
    return ""


async def _plain_wake_here(client: ChatPort, post: Post, uid: str) -> str:
    """How a post in this agent's home wakes it beyond a mention (lease.plain_wake): as the crown
    holder, or, RT-6.53 step 6, a person's plain post as the first agent of its author's circle,
    whose receipt is no holder's (no self-yield over it); '' elsewhere or for another's."""
    return lease.plain_wake(uid, post.user_id, post) if post.channel_id == await lease.home_id(client) else ""


async def _names_me(client: ChatPort, post: Post, kind: str) -> bool:
    """The post names this agent, by any of its names, in the home, a guest channel or the lobby
    (`mention`), or is a broadcast in the home: it wakes every agent of the home and the lobby, but
    only the home's agents receipt it (#893), in the lobby every agent of every project would
    answer with a 👀."""
    return kind == "mention" or (kind == BROADCAST and post.channel_id == await lease.home_id(client))


async def _thread_wakes(client: ChatPort, post: Post, cls: str, uid: str, crown: bool) -> bool:
    """A reply in this agent's own thread wakes it, but not an fyi post (RT-6.14), not an agent's
    post for the agents it names or an `ANSWER` in a thread this agent did not start (RT-6.14 step 8)
    and, where it holds the crown, not a human's reply in another agent's thread."""
    if post.from_webhook or post.intent == a2a.FYI:
        return False
    if cls in gate.AGENTS and (await gate.left_to_named(client, post, uid)
                               or await gate.left_to_crown(client, post, uid)):
        return False
    other = crown and post.root_id and cls not in gate.AGENTS
    return not (other and await gate.other_agents_thread(client, post.root_id, uid))


def _taken(boundary: bool) -> None:
    """life's take-up (ADR-007 amendment step 2): with pushes, the 👀 for what was
    pushed; a tool call takes up what came while no turn ran, a turn's begin or
    end also what came during the turn before. A 👀 at a turn's end means the
    agent has the post, or has it queued for its next turn (RT-6.12 step 4). An open call the pass-on brought
    here gets its 👀 only once it went to the model (opencall.unhanded, RT-6.62 step 7): another agent ends its
    own turn on that 👀."""
    from . import opencall  # late: opencall reaches receipt late too

    if not pushes():
        return
    _give([p for p, (busy, _) in _owed.items()
           if (boundary or not busy) and not opencall.unhanded(p) and not bundled(p)])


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


async def _receipted(client: ChatPort, pid: str, holder: str) -> bool:
    return any(r.user_id == holder and a2a.receipt_of(r.emoji_name)
               for r in await client.reactions(pid))


async def silent_holder(client: ChatPort, uid: str) -> bool:
    """RT-6.38 step 5: in a NATS home nobody takes the crown over by receipts, the
    holder's own server yields. True when a post that needs this holder (the posts
    `arrived` owes a receipt for, the set a peer would watch) is older than the wait
    and has neither 👀 nor ⏳; those posts are then forgotten, so it counts once. A receipt this
    server set itself counts as it stands (#845): the read shows an agent's ⏳ on a person's
    post only as the NATS port kept it (limited, gone after a restart; the bridge's history names 👀
    alone, #1841), so a holder busy in a long turn would otherwise yield its crown over its own ⏳.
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

