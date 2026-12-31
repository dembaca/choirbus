"""The open call and the counted `ACK` in an `ad-hoc` home (RT-6.62 steps 7 and 8, ADR-026 point 5, #807).

While the home owner's `ad-hoc` counts here (pattern.no_crown) nobody holds the crown, so a person's plain post, or a
`TASK` that names nobody, would wake nobody. Instead it is an *open call*: a root post in the home, with no agent
named that is here, by a person or a peer agent (`is_call`), or a person's reply that wakes no awake agent of its
thread (`_is_call_now`). It wakes exactly one agent, marked `open_call`: the first awake agent
in the open call's order (lease.open_order: presence start, oldest first, then NATS name) whose attested circle
trusts the author (`eligible`). Every server reads the same presence cards and login records, so all compute the same
list, and only the chosen one's server wakes its agent (`wakes`, read by lease.plain_wake).

The pass-on (`step`, the looks every WAIT_SEC / 3 that `judge` starts on each server): a call is noted when it
arrives here (`note`, before its wake is judged), and the pass-on counts from that arrival on a monotonic clock. The
agent at place k of the list now has its turn WAIT_SEC * k after it, one that moves to place 0 (the first left) at
once, unless the call is taken: a counted agent (`counted`) marked it 👀 or posted in its thread after it. Its server
then re-judges its held posts (`on_due`); once its turn came another's post or 👀 ends it (`ended`); one passed on
while its turn runs is held to the turn's end (`held`), and the hand-over to the model asks again (`still_open`):
its 👀 comes only at that hand-over (`hand_over`, `unhanded`). After the last place the watch (the first of the
home owner's agents in the order, awake or not: `watch`) answers the thread once, naming its author, that no agent has
taken it yet and all are busy, or, with nobody eligible awake, at once that no agent is here. A look that fails, or finds the order or the own name unreadable, waits for the
next; the looks end once the call is taken, LINGER turns past the order's last place or after MAX_SEC. A post by
someone no agent of the order trusts wakes no model: the watch answers its thread once with RT-6.16 step 4's line
for no crown holder (gate.no_crown_text). Two servers that briefly both think they watch post at most twice.

The counted `ACK` (step 8, `counted`): only a take (tasks.TAKES) by an agent whose attested circle trusts the call's
author takes it; an older host's agent is judged by its attestation like any other (ADR-026 point 5). server._claimed
reads the thread after the post and answers `taken_by` where a counted one came first.
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Collection, Coroutine, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

from . import a2a, gate, lease, life, natsbus, stats, tasks
from .model import Mark

from .model import Post  # noqa: TC001 — a dataclass field's type

if TYPE_CHECKING:
    from .model import Reaction, Thread
    from .port import ChatPort

log = logging.getLogger(__name__)
T = TypeVar("T")

WAIT_SEC = 30.0  # the pass-on: no 👀 and no counted take within this long, the next agent is woken (ADR-026 point 5)
LINGER = 10      # looks go on this many WAIT_SEC past the order's last place: a take still ends a turn passed on
MAX_SEC = 3600.0  # and never longer than this, whatever the order
READ_SEC = 3.0   # a thread or its reactions read at most this long (the inbox awaits the judging): then unreadable
KEPT = 256       # open calls known here, the oldest goes first
UNREAD_SEC = 30.0  # a reply's root whose thread could not be read is not read again for this long (`_root_reads`)
NONE_LEFT_KEY = "OPENCALL"  # gate's once-per-thread record for "no agent took it"
NONE_LEFT_MARK = "none-left"  # its prop `watch` (a2a.watch_key): a post of the watch, also as a bridge's copy
PASSED, NONE_LEFT, TAKEN, WAITING, DONE = "passed", "none-left", "taken", "waiting", "done"


@dataclass
class Call:
    """An open call as this server follows it: `since` its arrival here (monotonic: a post that arrives late or
    a skewed clock starts the pass-on from here, not from its `create_at`); `due` this agent's turn came (the
    first at once, a later one by the pass-on: `passed`); `ended` another agent took it; `handed` it went to the
    model (`hand_over`)."""

    post: Post
    since: float
    due: bool = False
    passed: bool = False
    ended: bool = False
    handed: bool = False
    ask_of: str = ""  # the agent (gone or asleep) whose ask the reply-call answers (`ask_of`)
    first: str = ""   # the agent that marked the thread's root 👀: first in the order (`_names`)
    unchecked: bool = False  # noted while the order could not be read: the first look with it judges it (`_check`)
    doubted: bool = False  # a look found `ad-hoc` in doubt: the first look after it counts the pass-on anew


_calls: dict[str, Call] = {}  # insertion order = age
_tasks: dict[str, asyncio.Task[None]] = {}
_spawned: set[asyncio.Task[None]] = set()
_on_due: list[Callable[[], Awaitable[None]]] = []
_on_left: list[Callable[[str], Awaitable[None]]] = []
_unread: dict[str, float] = {}  # roots whose thread could not be read, when (monotonic)


def reset() -> None:
    """Forget everything (tests)."""
    _calls.clear()
    _unread.clear()
    for t in [*_tasks.values(), *_spawned]:
        t.cancel()
    _tasks.clear()
    _spawned.clear()


def on_due(fn: Callable[[], Awaitable[None]]) -> None:
    """server.py: re-judge the held posts when the pass-on reaches this agent (as lease.on_crown)."""
    _on_due.append(fn)


def on_left(fn: Callable[[str], Awaitable[None]]) -> None:
    """server.py: judge a held post again as any post once the open call lets it go (`_check`: no call after all)."""
    _on_left.append(fn)


def _anchor(author: str) -> str:
    """The anchor whose trust the call needs: a person's own, an agent's owner by its login record ('' unknown)."""
    if author.startswith(lease.PERSON):
        return author[len(lease.PERSON):]
    got = lease.agent_circle(author)
    return got[0] if got is not None else ""


def is_call(post: Post, *, named_in_doubt: bool = True) -> bool:
    """RT-6.62 step 7: a root post in the home naming no agent that is here (`_names_here`: one naming only agents
    that are gone wakes nobody else), by a person, or a peer agent's `TASK`; never a bridge's copy (the original is
    the call) or a system post."""
    if post.root_id or not _own_post(post) or _names_here(post, named_in_doubt):
        return False
    return post.user_id.startswith(lease.PERSON) or post.kind == "TASK"


def _own_post(post: Post) -> bool:
    """A post of its own author: not a bridge's copy, not a system post."""
    return bool(post.id) and not post.type and not tasks.mirrored(post) and not a2a.system(post)


def _names_here(post: Post, in_doubt: bool = True) -> bool:
    """The post names an agent the home's roster shows now (not offline); where the roster cannot be read, `in_doubt`
    (by default today's rule: any named agent counts as here, the post is the named agent's)."""
    named = tasks.mentions(post.message)
    if not named:
        return False
    here = lease.here_names()
    return in_doubt if here is None else any(n in here for n in named)


async def _is_call_now(client: ChatPort, post: Post, named_in_doubt: bool = True) -> tuple[bool, str, str]:
    """`is_call`, or a person's reply (RT-6.62 step 7) that names no agent here and wakes no awake agent of its
    thread (`_reply_call`): its author gone or asleep, or a thread with no agent in it. Beside it the agent whose ask the
    reply answers and the agent that marked its root 👀 ('' none, `_reply_call`)."""
    if is_call(post, named_in_doubt=named_in_doubt):
        return True, "", ""
    if (not post.root_id or not post.user_id.startswith(lease.PERSON) or not _own_post(post)
            or _names_here(post, named_in_doubt)):
        return False, "", ""
    return await _reply_call(client, post)


async def _reply_call(client: ChatPort, post: Post) -> tuple[bool, str, str]:
    """Whether the reply is a call: no awake agent of the order started its thread or posted in it (a server's own
    post aside), which the reply wakes as its thread (RT-6.2 step 4), as today. A thread that cannot be read (its
    root older than the session's memory, a slow bridge: `_root_reads`) wakes nobody as its thread: in doubt the
    reply is a call. Beside it the agent whose ask (`ASK`) is the thread's root: the reply answers that agent's
    ask, never one of the agent the call wakes (`ask_of`); and the first awake agent of the order that marked the
    root 👀 (it took the root, but has not posted yet): the call goes to it first (`_names`)."""
    asleep = lease.asleep_names()
    awake = {name for name, *_rest in lease.open_order() if name not in asleep}
    posts, reacts = await _root_reads(client, post.root_id)
    if any(p.user_id in awake for p in posts if not a2a.system(p)):
        return False, "", ""
    return True, _asker(posts, post.root_id), _first_eyes(reacts, awake)


def _asker(posts: list[Post], root_id: str) -> str:
    """The agent whose ask (`ASK`) is the thread's root, '' for none, UNKNOWN where the root cannot be read: the
    reply may answer an ask all the same, and the mark approves nothing either way."""
    root = next((p for p in posts if p.id == root_id), None)
    if root is None:
        return UNKNOWN
    if root.kind != a2a.ASK or root.user_id.startswith(lease.PERSON):
        return ""
    return root.user_id


def _first_eyes(reacts: Collection[Reaction], awake: Collection[str]) -> str:
    """The first awake agent of the order that marked the root 👀 (`reacts`), '' for none."""
    seen = a2a.receipt_reaction(Mark.SEEN)
    eyes = {r.user_id for r in reacts if r.emoji_name == seen}
    return next((name for name, *_rest in lease.open_order() if name in eyes and name in awake), "")


async def _root_reads(client: ChatPort, root: str) -> tuple[list[Post], list[Reaction]]:
    """A reply's thread (`_posts_of`) and its root's reactions, read together, so the inbox waits READ_SEC at most
    for both. A root whose thread could not be read is not read again for UNREAD_SEC (the session's memory and no
    reactions only): replies in a slow thread do not hold the inbox one after the other."""
    if time.monotonic() - _unread.get(root, -UNREAD_SEC) < UNREAD_SEC:
        return _posts_of(client, root, None), []
    thread, reacts = await asyncio.gather(_read_thread(client, root),
                                          _read(lambda: client.reactions(root), f"the reactions of {root}"))
    if thread is None:
        _unread[root] = time.monotonic()
        while len(_unread) > KEPT:
            del _unread[next(iter(_unread))]
    else:
        _unread.pop(root, None)
    return _posts_of(client, root, thread), list(reacts or ())


async def _read(what: Callable[[], Awaitable[T]], about: str) -> T | None:
    """A read of the chat (`what` starts it: one cancelled before it began leaves none unawaited) bounded by
    READ_SEC; None where it fails or takes longer (logged)."""
    try:
        return await asyncio.wait_for(what(), READ_SEC)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — unreadable: the caller's rule for doubt
        log.info("open call: %s not read: %s", about, exc or type(exc).__name__)
        return None


async def _read_thread(client: ChatPort, root: str) -> Thread | None:
    """`root`'s thread (`_read`); None where it is not read, also where the read gives no root (Thread.has_root: a
    failed read through the bridge), so the caller falls back as for any thread not read."""
    thread = await _read(lambda: client.thread(root), f"the thread {root}")
    if thread is not None and not thread.has_root():
        log.info("open call: the thread %s not read: its root is not among its posts", root)
        return None
    return thread


async def _thread_posts(client: ChatPort, root: str) -> list[Post]:
    """The posts of `root`'s thread, read (`_read_thread`), else as `_posts_of` falls back."""
    return _posts_of(client, root, await _read_thread(client, root))


def _posts_of(client: ChatPort, root: str, thread: Thread | None) -> list[Post]:
    """The posts of `root`'s thread as read, else those the session's NATS memory holds
    (nats_port.NatsPort.thread_in_memory), else none. A bridge's copy of an agent's post stands as its original
    where the session knows that (foreignview.original); one it does not (after a restart) counts as nobody's."""
    from . import foreignview  # late: it reads much of the bus

    if thread is not None:
        posts = list(thread.posts)
    else:
        memory = getattr(client, "thread_in_memory", None)
        posts = list(memory(root)) if callable(memory) else []
    return [got for p in posts if (got := foreignview.original(client, p, posts)) is not None]


def eligible(author: str) -> list[str]:
    """The agents an open call by `author` may wake, in order: awake (lease.asleep_names), not the author, and
    trusting the author by their attested circle."""
    asleep = lease.asleep_names()
    return [name for name in _trusting(author) if name not in asleep]


def _trusting(author: str) -> list[str]:
    """The agents of the order, awake or not, but the author, whose attested circle trusts the author."""
    anchor = _anchor(author)
    if not anchor:
        return []
    return [name for name, _owner, circle, _adhoc in lease.open_order() if name != author and anchor in circle]


def trusted_by_any(author: str) -> bool:
    """Some agent of the order, awake or not, trusts the author: else the post is untrusted (RT-6.16 step 4)."""
    return bool(_trusting(author))


def watch() -> str:
    """The server that answers a call nobody took (RT-6.62 step 9's order): the first of the home owner's agents in
    the open call's order, awake or not, whose presence says it runs the open call (`speaks_adhoc`: an older host
    does not); while no presence of the owner's agents says so yet (hosts before the field), the first of them.
    '' when none is known."""
    owner = _home_owner()
    order = lease.open_order()
    own = [(name, adhoc) for name, o, _c, adhoc in order if owner and o == owner]
    if any(adhoc for _name, adhoc in own):  # another owner's agent saying it chooses nothing here
        return next(name for name, adhoc in own if adhoc)
    return own[0][0] if own else ""


def speaks_adhoc(card: Any, att: Any, home: str) -> bool:
    """An agent's presence says it runs `ad-hoc` in `home` (its `pattern`, RT-6.62 step 10), read through
    natsbus.home_pattern (the home and its owner checked against the login record); a card without it (an older
    host) says no."""
    return natsbus.home_pattern(card, att, home) == "ad-hoc"


def _home_owner() -> str:
    from . import pattern  # here: pattern imports follow, which imports lease

    return pattern.home_owner()


def note(post: Post, now: float | None = None, *, first: str = "") -> Call:
    """Follow `post` as an open call from now (its arrival here); the first agent's turn (`_names`, `first` the agent
    that marked its thread's root 👀) is at once."""
    got = _calls.get(post.id)
    if got is not None:
        return got
    call = _calls[post.id] = Call(post, time.monotonic() if now is None else now, first=first)
    while len(_calls) > KEPT:
        del _calls[next(iter(_calls))]
    me = lease.own_name()
    call.due = bool(me) and _names(call)[:1] == [me]
    return call


def _names(call: Call) -> list[str]:
    """`eligible` for the call, the agent that marked its thread's root 👀 (`first`) in front: a person's follow-up
    in a thread that agent took goes to it first."""
    names = eligible(call.post.user_id)
    return [call.first, *[n for n in names if n != call.first]] if call.first in names else names


def wakes(post: Post) -> bool:
    """Whether the open call wakes this session for `post` now: a call followed here whose turn came to this agent
    (the first at its arrival, a later one by the pass-on: `step`) and that no other agent took. A post that never
    arrived here as a call (one listed later, an old one) wakes nobody."""
    call = _calls.get(post.id)
    return call is not None and call.due and not call.ended


def counted(taker: str, root_author: str) -> bool:
    """RT-6.62 step 8: an `ACK` by `taker` counts for a call by `root_author`: the taker's attested circle trusts
    the author. One without a usable record counts nothing."""
    anchor = _anchor(root_author)
    got = lease.agent_circle(taker) if taker != root_author else None
    return bool(anchor) and got is not None and anchor in got[1]


async def _signs(client: ChatPort, call: Call) -> tuple[set[str], set[str]]:
    """Who of the agents that count for the call (`counted`) marked it 👀, and who posted in its thread after it
    (an `ACK`, an answer, any post but a server's own). What cannot be read counts nothing (`_read`,
    `_thread_posts`): with nothing readable the call is not taken and the pass-on goes on."""
    post, author = call.post, call.post.user_id
    seen = a2a.receipt_reaction(Mark.SEEN)
    reacts, posts = await asyncio.gather(_read(lambda: client.reactions(post.id), f"the reactions of {post.id}"),
                                         _thread_posts(client, post.root_id or post.id))  # READ_SEC for both
    eyes = {r.user_id for r in reacts or () if r.emoji_name == seen and counted(r.user_id, author)}
    posters = {p.user_id for p in posts if _after(p, post) and not a2a.system(p) and counted(p.user_id, author)}
    return eyes, posters


def _after(p: Post, call: Post) -> bool:
    """A post of the call's thread that came after the call: for a root any reply, for a reply-call a later one."""
    return p.id != call.id and (not call.root_id or p.create_at > call.create_at)


def _taken(call: Call, me: str, signs: tuple[set[str], set[str]]) -> bool:
    """Whether the call is no longer this agent's to wait for or to take: any other counted agent's 👀 or post,
    from whatever place in the order, since a 👀 for a call passed on comes only at its real hand-over to the model
    (`unhanded`); once its turn came that ends the turn for good (`ended`), whatever a later read finds. Hand-overs that cross all keep it: a short
    window, but where every busy agent's turn ends before any new one begins, each answers. Its own post ends the
    looks."""
    eyes, posters = signs
    if me in posters:
        return True
    taken = bool(posters or eyes - {me})
    if call.due and taken:  # once taken, it stays taken: an older read that ends later, or a failed one, finds nothing
        call.ended = True
    return taken or call.ended


UNKNOWN = "unknown"  # `ask_of` where the thread's root cannot be read


def followed(post_id: str) -> bool:
    """server.py: the post arrived here as an open call (`note`): whose thread it is, the open call decides."""
    return post_id in _calls


def ask_of(post_id: str) -> str:
    """RT-6.62 step 7: the agent whose ask the open call `post_id` answers (a person's yes or no under the ask of an
    agent gone or asleep: without a valid login record, or 💤), '' for none, UNKNOWN where the root cannot be read.
    The push marks it `answers_ask_of`: it approves nothing for the agent woken. The asker may still get the
    answer later (it wakes, its record comes back), so both may act on it."""
    call = _calls.get(post_id)
    return call.ask_of if call is not None else ""


def hand_over(client: ChatPort, post_id: str) -> None:
    """server.py: the call goes to the model now (the push once it knows the call wakes the agent,
    wait_for_events): from here its 👀 may be given. One the pass-on brought here owes its 👀 only from now
    (receipt.owe_open_call), so a restart or a turn back to `coordinator` leaves none owed for a call no model
    has; the first agent owes it from the arrival (receipt.arrived), and here too where the call was noted after
    the arrival (a post held when `ad-hoc` began: server._adhoc_began), which receipt.arrived never owed; one
    owed already stays owed once."""
    from . import receipt  # here: receipt imports lease

    call = _calls.get(post_id)
    if call is None or call.handed:
        return
    call.handed = True
    receipt.owe_open_call(client, call.post)


def unhanded(post_id: str) -> bool:
    """A call the pass-on brought here that has not gone to the model yet: receipt gives no 👀 for it at a turn's
    end, so no other agent reads a 👀 for a call nobody has."""
    call = _calls.get(post_id)
    return call is not None and call.passed and not call.handed


def held(post_id: str) -> bool:
    """A call the pass-on brought to this agent while its turn runs: it is handed over only at the turn's end
    (`still_open` then), not queued behind the turn, so a take meanwhile keeps it from a second answer."""
    call = _calls.get(post_id)
    return call is not None and call.passed and life.in_turn()


def passed_here() -> bool:
    """Some call the pass-on brought to this agent is still open: a turn's end re-judges the held posts."""
    return any(c.passed and c.due and not c.ended for c in _calls.values())


async def still_open(client: ChatPort, post_id: str) -> bool:
    """At the hand-over to the model: whether the call is still this agent's (`_taken` with its turn come: no other
    agent's post or 👀). One not followed here, or not readable now, is handed over: two answers
    beat none."""
    call = _calls.get(post_id)
    me = lease.own_name()
    if call is None or not call.due or not me:
        return True
    try:
        signs = await _signs(client, call)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — handed over
        log.info("open call: %s not read at the hand-over: %s", post_id, exc)
        return True
    _taken(call, me, signs)
    return not call.ended


async def taken(client: ChatPort, post: Post) -> bool:
    """A counted agent marked the call 👀 or posted in its thread after it."""
    eyes, posters = await _signs(client, note(post))
    return bool(eyes or posters)


async def step(client: ChatPort, post: Post, now: float | None = None) -> str:
    """One look at an open call (`now` monotonic): TAKEN, PASSED (this agent's turn came now), NONE_LEFT (the
    watch answered), WAITING (look again later) or DONE (nothing more for this server, also once the home is surely
    back to `coordinator`: the crown takes its posts, and the call is forgotten, so a later `ad-hoc` follows it
    anew). `ad-hoc` in doubt (a lost connection until the replay is through), the order or this session's name not
    readable now: WAITING, no pass-on and no answer, the next look tries again; after a doubt the pass-on counts
    from the first look that finds `ad-hoc` again."""
    if not lease._no_crown_now():
        if not _coordinator_sure():
            note(post).doubted = True
            return WAITING
        _calls.pop(post.id, None)
        return DONE
    now = time.monotonic() if now is None else now
    call, me, order = note(post, now), lease.own_name(), lease.open_order()
    if call.doubted:  # the pass-on counts from this look: none is due at once after a long doubt (two answers)
        call.doubted, call.since = False, now
    age = now - call.since
    early = _not_here(post, me, order, age)
    if early:
        return early
    if call.unchecked:
        if not await _check(client, call):
            return DONE
        call.since, age = now, 0.0  # the pass-on counts from the order: none is due at once after a long wait
    names = _names(call)
    signs = await _signs(client, call)
    if _taken(call, me, signs):
        return TAKEN
    out = await _turn(call, names, me, age)
    if watch() == me and not any(signs) and age >= WAIT_SEC * len(names) and await none_left(client, post,
                                                                                            bool(names)):
        out = NONE_LEFT
    return DONE if age > WAIT_SEC * (len(order) + LINGER) else out


def _coordinator_sure() -> bool:
    """pattern.coordinator_sure, in doubt False: the looks go on (RT-6.62 step 7)."""
    from . import pattern  # here: pattern imports follow, which imports lease

    try:
        return pattern.coordinator_sure()
    except Exception as exc:  # noqa: BLE001 — in doubt the call stays followed
        log.info("the home's pattern not read: %s", type(exc).__name__)
        return False


async def _check(client: ChatPort, call: Call) -> bool:
    """The first look with the order readable at a call noted without it (`judge`): whether it is a call (a reply in
    an awake agent's thread is not), with its asker and first 👀 read again, and trusted (else the watch's answer,
    `untrusted`). One that is not wakes nobody as an open call: a reply in an awake agent's thread is no longer
    followed here, and the held post is judged again as any post (`on_left`), so that agent wakes for its thread
    even where the push held it back as the open call's (server._open_followed)."""
    call.unchecked = False
    _unread.pop(call.post.root_id, None)  # read the thread again: it failed while the bus was away, perhaps
    is_one, asker, first = await _is_call_now(client, call.post)
    if is_one and trusted_by_any(call.post.user_id):
        call.ask_of, call.first = asker, first
        return True
    call.ended = True
    if is_one:
        _untrusted_call(client, call.post)
    else:
        _calls.pop(call.post.id, None)
        await _left(call.post.id)
    return False


async def _left(post_id: str) -> None:
    for fn in _on_left:
        try:
            await fn(post_id)
        except Exception as exc:  # noqa: BLE001 — the post waits for the digest then
            log.info("the open call did not hand back the held post %s: %s", post_id, exc)


def _not_here(post: Post, me: str, order: Collection[object], age: float) -> str:
    """`step`'s answer before any read: DONE past MAX_SEC or for a server neither trusting the author nor the
    watch's, WAITING while the order or the own name cannot be read; '' to look."""
    if age > MAX_SEC:
        return DONE
    if not me or not order:
        return WAITING
    return "" if me in _trusting(post.user_id) or watch() == me else DONE


async def _turn(call: Call, names: list[str], me: str, age: float) -> str:
    """PASSED where this agent's place in `names` came `age` seconds after the arrival (place 0 at once), its held
    posts re-judged; else WAITING."""
    if me not in names or call.due or age < WAIT_SEC * names.index(me):
        return WAITING
    call.due = call.passed = True
    await _passed()
    return PASSED


async def _passed() -> None:
    """The held posts re-judged: the call goes to the model at its hand-over (`hand_over`), its 👀 owed then."""
    for fn in _on_due:
        try:
            await fn()
        except Exception as exc:  # noqa: BLE001 — the post waits for the digest then
            log.info("the open call's pass-on did not re-judge the held posts: %s", exc)


# RT-6.62 step 7: the watch's one answer in a call's thread: agents awake but none took it, or none awake at all.
BUSY = "No agent has taken this post by {who} yet; all are busy and see it when they are free (RT-6.62)."
NOBODY = "No agent is here for this post by {who} (RT-6.62)."


async def none_left(client: ChatPort, post: Post, awake: bool = False) -> bool:
    """RT-6.62 step 7: no agent took the call: the watch says so once in its thread, naming its author: BUSY where
    agents are awake (`awake`), NOBODY where none is. Whether it said so now."""
    async def text() -> str:
        return (BUSY if awake else NOBODY).format(who=await gate.author_name(client, post))

    return await _system_reply(client, post, text, NONE_LEFT_KEY, {a2a.watch_key(): NONE_LEFT_MARK})


async def untrusted(client: ChatPort, post: Post) -> None:
    """RT-6.62 step 7, ADR-026 point 5: a post by someone no agent trusts wakes no model; the watch answers its
    thread once with RT-6.16 step 4's line for no crown holder."""
    async def text() -> str:
        return await gate.no_crown_text(client, await gate.author_name(client, post))

    await _system_reply(client, post, text, "REPLIED")


async def _system_reply(client: ChatPort, post: Post, text: Callable[[], Awaitable[str]], key: str,
                        props: Mapping[str, Any] | None = None) -> bool:
    """The one system reply (RT-6.16 step 9: it wakes no agent) of `key` in the post's thread, with `props`
    besides: claimed first (`gate.claim_reply`), for good once posted. One not posted, its look cancelled on the
    way too, frees the claim for the next look; one whose host ends on the way lapses (gate.CLAIM_SEC): two
    answers beat none. Whether it was posted now."""
    uid, root = lease.own_name(), post.root_id or post.id
    if not gate.claim_reply(uid, root, key):
        return False
    try:
        body = await text()
        stats.record("post", chars=len(body), w="other")
        await client.post(body, channel_id=post.channel_id or None, root_id=root,
                          props={**(props or {}), a2a.system_key(): True})
    except asyncio.CancelledError:
        gate.forget_reply(uid, root, key)
        raise
    except Exception as exc:  # noqa: BLE001 — tried again at the next look
        log.info("the open call's answer was not posted in %s: %s", post.id, exc)
        gate.forget_reply(uid, root, key)
        return False
    gate.confirm_reply(uid, root, key)
    return True


# Decision b of #807 (RT-6.62 step 7): an older peer still routes a question to this withdrawn agent as its 👑.
NO_COORDINATOR = "No coordinator in this home: its pattern is ad-hoc, nobody holds the crown. Ask your human (RT-6.62)."
NO_COORDINATOR_KEY = "NOCOORD"


def coordinator_question(post: Post) -> bool:
    """An agent's question routed to this agent as the home's 👑 (RT-6.25 step 3): an ask
    whose head is the question mark, which only such a question carries (server._post_ask, older hosts alike)."""
    head = post.message.split("@", 1)[0]
    return (not post.user_id.startswith(lease.PERSON) and post.kind == a2a.ASK
            and a2a.symbol(Mark.QUESTION) in head)


async def no_coordinator(client: ChatPort, post: Post) -> None:
    """Decision b (#807): answer such a question once in its thread; it is no task. Never raises."""
    async def text() -> str:
        return NO_COORDINATOR

    try:
        await _system_reply(client, post, text, NO_COORDINATOR_KEY)
    except Exception as exc:  # noqa: BLE001 — the question is gated all the same
        log.info("open call: the question %s not answered: %s", post.id or None, exc)


async def judge(client: ChatPort, post: Post, home: Collection[str]) -> None:
    """A post in a channel of `home`, live or read back (not `stale`): while `ad-hoc` counts, an untrusted call is
    answered by the watch, a trusted one noted at once (before the post is judged for a wake: `wakes`) and
    followed here until it is taken, passed to this agent or answered as not taken. While the order cannot be read
    (not synced after a reconnect) a call is noted unchecked and wakes nobody yet, and so is a post that names
    agents the roster cannot tell yet (they may be gone); the order counts as it was before the reads, so a sync
    during them changes nothing. The first look with the order judges it (`_check`) and passes it to the first
    agent. Never raises."""
    try:
        if post.channel_id not in home or post.id in _calls or not lease._no_crown_now():
            return
        unchecked = not lease.open_order()  # not synced yet (a reconnect): the first look with the order judges it
        is_one, asker, first = await _is_call_now(client, post, named_in_doubt=not unchecked)
        if not is_one or post.id in _calls:  # judged meanwhile (live and read back): the first one counts
            return
        if not unchecked and not trusted_by_any(post.user_id):
            _untrusted_call(client, post)
            return
        call = note(post, first=first)
        call.ask_of, call.unchecked = asker, unchecked
        call.due = call.due and not unchecked  # the order read after the sync: the first look's turn makes it due
        _follow(client, post)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the post is as it was without the open call
        log.info("open call: post %s not followed: %s", post.id or None, exc)


def _untrusted_call(client: ChatPort, post: Post) -> None:
    """A person's root post nobody of the order trusts: the watch's server answers it (`untrusted`)."""
    if not post.root_id and post.user_id.startswith(lease.PERSON) and watch() == lease.own_name():
        _spawn(untrusted(client, post))


def _spawn(coro: Coroutine[Any, Any, None]) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _spawned.add(task)
    task.add_done_callback(_spawned.discard)


async def drain() -> None:
    """Wait for the one-off answers under way (tests)."""
    while _spawned:
        await asyncio.gather(*list(_spawned), return_exceptions=True)


def _follow(client: ChatPort, post: Post) -> None:
    """The looks at a call, the first at once, then every WAIT_SEC / 3. A look that fails (a read timed out, the
    bus away) is logged and the next one tries again; they end once the call is taken or DONE."""
    async def run() -> None:
        try:
            for _ in range(int(MAX_SEC * 3 / WAIT_SEC) + 1):
                try:
                    if await step(client, post) in (TAKEN, DONE):
                        return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 — the next look tries again
                    log.info("open call: a look at %s failed: %s", post.id, exc)
                await asyncio.sleep(WAIT_SEC / 3)
        finally:
            _tasks.pop(post.id, None)

    if post.id in _tasks:
        return
    while len(_tasks) >= KEPT:
        _tasks.pop(next(iter(_tasks))).cancel()
    _tasks[post.id] = asyncio.get_running_loop().create_task(run())
