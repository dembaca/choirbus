"""Who may wake an agent (RT-6.16 in docs/arc42/06-runtime-view.md).

Every post's author is one of four classes, by the account Mattermost
authenticates, never by what the post says: trusted (a trusted human, RT-6.8),
agent (a peer: a bus agent whose owner and trusted humans are all mine,
ADR-001), foreign (any other bus agent, owners.py) or other (people, bots that
are no bus agents, and every webhook post, whatever account it names). While
the owner split is off, every bus agent is an agent.

With trusted humans configured, a post by `other` that would wake a worker is
gated: it reaches the agent only as data, and the worker's MCP server answers
in the thread itself, once per thread, without the model. The coordinator is
never gated. What the gate did lives next to asks-<uid>.env, in gate-<uid>.env:

    REPLIED=<root_id> <epoch>   a thread this bot answered "Not woken" in
    REPLIED=dm:<author> <epoch> a person whose direct message it answered so, once a day (RT-6.67)
    GATED=<post_id> <epoch>     a gated post: the listener does not wake for it
    GATED=<ask>:<user>:<emoji> <epoch>   a gated reaction to an open ask, likewise
    DEPARTED=<root_id>:<name> <epoch>  a thread told that agent is gone (RT-6.21)
    OPENCALL=<root_id> <epoch>  an open call the watch answered "no agent took it" (RT-6.62 step 7)
    NOCOORD=<root_id> <epoch>   a question for a coordinator answered "no coordinator" in `ad-hoc` (RT-6.62)

Entries older than MAX_AGE_SEC are dropped.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import a2a, channel, identity, lease, owners, session_file, tasks, threadread
from .model import Mark, Post

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .port import ChatPort

TRUSTED, AGENT, FOREIGN, OTHER = "trusted", "agent", "foreign", "other"
AGENTS = frozenset({AGENT, FOREIGN})  # bus agents, peer or foreign
MAX_AGE_SEC = 7 * 86400
# The coordinator's name is read with the roster, several requests: at most this often.
COORD_TTL_SEC = 60.0

_coord: tuple[float, str] | None = None


def author_class(post: Post, trusted: Mapping[str, str], agents: set[str],
                 foreign: Collection[str] = ()) -> str:
    if post.from_webhook:
        return OTHER
    uid = post.user_id
    if uid in trusted:
        return TRUSTED
    if uid not in agents:
        return OTHER
    return FOREIGN if uid in foreign else AGENT


def refuser(client: ChatPort, event: Any) -> str:
    """RT-6.42 step 9b: the name of the owner whose reaction only refuses while their keys are not read, "" else."""
    said = getattr(client, "refuser", None)
    return said(event.post.user_id, event.raw or {}) if said is not None and event.kind == "reaction" else ""


TRUSTED_VARS = owners.TRUSTED_VARS


async def active(client: ChatPort) -> bool:
    """The gate and the owner split are on (RT-6.16 step 2): trusted humans
    are configured, whether or not a lookup resolved them now. In doubt on
    (ADR-016): a failed lookup leaves trusted_humans() empty, never the gate
    off. With trust closed (plan B piece 4 without a fresh own attestation,
    RT-6.41 step 6, or a pinned host of which no key counts now, RT-6.55 step
    10) on, also without any of the host's variables."""
    if owners.configured() or await client.trust_closed():
        return True
    return bool(await client.trusted_humans())


async def author_classes(client: ChatPort, posts: Sequence[Post], *,
                         at: Mapping[str, float] | None = None) -> list[str]:
    """The class of each post's author; raises when the accounts cannot be
    read. Whether an agent is foreign never raises: in doubt, it is foreign
    (ADR-016, after owners.OWNER_GRACE_SEC). `at` maps a post's id to its time for
    posts read from history (#438): each such post is judged on its own, by the record
    that covered its time, so one post's time never judges another post of the same
    author; a post without a time (a live post) by the live rule."""
    await owners.settle_posts(client, posts)  # #1420: before anything is read
    trusted = await client.trusted_humans()
    agents = await client.agents({p.user_id for p in posts} - {""})
    live = await owners.foreign(client, agents)
    if not at:
        return [author_class(p, trusted, agents, live) for p in posts]
    judged: dict[tuple[str, float], Mapping[str, str]] = {}
    out = []
    for p in posts:
        t = at.get(p.id)
        if t is None or p.user_id not in agents:
            out.append(author_class(p, trusted, agents, live))
            continue
        if (p.user_id, t) not in judged:
            judged[(p.user_id, t)] = await owners.foreign(client, {p.user_id}, at={p.user_id: t})
        out.append(author_class(p, trusted, agents, judged[(p.user_id, t)]))
    return out


@dataclass
class _Root:
    """RT-6.6 step 5: what a thread root says about whose thread it is: its
    author ('' for a webhook post), the agents its text names, and who has
    posted in the thread as last read (it only grows: a post stays)."""

    author: str
    by_agent: bool  # read only for a root that names an agent
    named: tuple[str, ...]
    posters: set[str]
    read_at: float = 0.0  # time.monotonic() of the read
    people: tuple[str, ...] = ()  # the names its text mentions that are no agent's (tasks.person_mentions)
    # RT-6.6 step 5: the replies that name agents, (create_at, author, names), and each poster's
    # newest create_at: a forward to B is B's thread once B posted after it (forwarded_to).
    forwards: list[tuple[int, str, frozenset[str]]] = field(default_factory=list)
    last: dict[str, int] = field(default_factory=dict)

    def add(self, post: Post) -> None:
        """A post in the thread, the root aside: its author has posted, at its time; one that
        names agents is a forward to them. A post of the watch (a2a.of_watch, RT-6.62 step 9) is none: it makes
        no thread its author's, also after a switch back to `coordinator`."""
        if not post.user_id or post.from_webhook or a2a.of_watch(post):
            return
        self.posters.add(post.user_id)
        self.last[post.user_id] = max(self.last.get(post.user_id, 0), post.create_at)
        named = frozenset(tasks.mentions(post.message)) if post.root_id else frozenset()
        if named:
            self.forwards.append((post.create_at, post.user_id, named))


# Each root read once; the thread again, at most every ROOT_TTL_SEC, only while
# an agent its root names has not posted there as last read; posts the hook
# API reads add their authors at once (saw). The oldest go first beyond ROOTS_KEPT. Whether an agent is a reachable
# peer of the home is read from the roster each time, at most every
# COORD_TTL_SEC (_reach), never kept with the root.
_roots: dict[str, _Root] = {}
ROOTS_KEPT = 2000
ROOT_TTL_SEC = 60.0
_reach: tuple[float, dict[str, frozenset[str]]] | None = None


# A thread that could not be read, root → time.monotonic() of the failure: not
# read again for ROOT_TTL_SEC (the first read and a re-read alike).
_failed: dict[str, float] = {}
# The thread reads one request may still make (thread_reads); None: no limit.
_budget: ContextVar[list[int] | None] = ContextVar("thread_read_budget", default=None)


@contextmanager
def thread_reads(limit: int) -> Iterator[None]:
    """At most `limit` thread reads inside (RT-6.6 step 5: one /v1/posts
    request). Beyond it a read is skipped as unsure: the caller does as
    without a record (the crown wakes, a reply stays unmarked), never worse."""
    token = _budget.set([limit])
    try:
        yield
    finally:
        _budget.reset(token)


def saw(post: Post) -> None:
    """A post the hook API read or this agent made (post_message,
    reply_in_thread): its author has posted in its thread."""
    facts = _roots.get(post.root_id) if post.root_id else None
    if facts is not None:
        facts.add(post)


async def thread_facts(client: ChatPort, root_id: str,
                       want: Collection[str] = (), *, stale: bool = False) -> _Root | None:
    """The record of the thread `root_id` (_roots, read once). Read again
    when none of `want` has posted there as last read, or with `stale` (a
    forward not answered yet: a post of its agent shows), and that read is older
    than ROOT_TTL_SEC, so a new post of one of them shows within that time.
    A failed read is not tried again for ROOT_TTL_SEC either (_failed).
    None: never read and unreadable now (a failed re-read keeps the record)."""
    facts = _roots.get(root_id)
    if facts is None or ((stale or (want and not set(want) & facts.posters))
                         and time.monotonic() - facts.read_at > ROOT_TTL_SEC):
        failed = _failed.get(root_id)
        if failed is not None and time.monotonic() - failed <= ROOT_TTL_SEC:
            return facts
        facts = await _read_root(client, root_id) or facts
    return facts


async def _reachable_here(client: ChatPort) -> dict[str, frozenset[str]]:
    """The peers in the home's channel that answer in their own thread now, id → every name it is
    mentioned by, lower case (lease.thread_agents): home agents, guests and ambassadors of the
    same owner alike (RT-6.22), each awake (not silent, not 💤 idle: a sleeping agent's thread is
    the crown's again), without foreign agents (owners.foreign, in doubt foreign: ADR-001, the
    crown defers only to a peer: it cannot know a foreign agent's gate); empty when the channel
    cannot be read, and so for COORD_TTL_SEC."""
    global _reach
    now = time.monotonic()
    if _reach is None or now - _reach[0] > COORD_TTL_SEC:
        rows = await lease.thread_agents(client)
        foreign = set(await owners.foreign(client, set(rows)))
        _reach = (now, {i: n for i, n in rows.items() if i not in foreign})
    return _reach[1]


async def _read_root(client: ChatPort, root_id: str) -> _Root | None:
    """The thread `root_id` read (one request; one more for the author's
    account when the root names an agent), kept in _roots; None: unreadable
    (kept in _failed) or over the request's budget (thread_reads)."""
    budget = _budget.get()
    if budget is not None:
        if budget[0] <= 0:
            return None
        budget[0] -= 1
    old = _roots.get(root_id)
    try:
        thread = await threadread.read(client, root_id)
        root = next((p for p in thread.posts if p.id == root_id), None)
        if root is None:
            raise LookupError("no root in the thread")
        author = "" if root.from_webhook else root.user_id
        named = tuple(tasks.mentions(root.message))
        people = tuple(tasks.person_mentions(root.message))
        by_agent = old.by_agent if old else bool(
            named and author and await client.agents({author}))
    except threadread.Unread:  # the inbox waits no longer: no failure, the next to ask reads it
        return None
    except Exception as exc:  # noqa: BLE001 — unsure
        log.info("thread root %s not read: %s", root_id, type(exc).__name__)
        _failed.pop(root_id, None)
        _failed[root_id] = time.monotonic()
        while len(_failed) > ROOTS_KEPT:
            del _failed[next(iter(_failed))]
        return None
    _failed.pop(root_id, None)
    facts = _Root(author=author, by_agent=by_agent, named=named, posters=set(),
                  read_at=time.monotonic(), people=people)
    for p in thread.posts:
        facts.add(p)
    _roots.pop(root_id, None)
    _roots[root_id] = facts
    while len(_roots) > ROOTS_KEPT:
        del _roots[next(iter(_roots))]
    return facts


async def other_agents_thread(client: ChatPort, root_id: str, uid: str, *,
                              circle: bool = False) -> bool | None:
    """Whether the thread `root_id` is another agent's (RT-6.6 step 5), with
    an agent B, not `uid`, that the roster shows as a reachable peer of this
    home now (awake: a sleeping B's thread is the crown's again): B posted the
    root; or a reply by `uid` or by a peer named B (a forward) and B has
    posted after it; or a human (or webhook) posted the root naming B and B
    has posted in the thread since, and the root does not name this agent.
    With `circle` (`uid` is asked as the first agent of a person's circle,
    RT-6.53 step 6) any reachable peer but `uid` that has posted in the
    thread makes it that peer's. Not: a root by a human that names no agent,
    or only agents that have not answered there yet, are foreign, departed,
    not here or not reachable; a root by this agent (the crown wakes as
    before). Names are the roster's names now: a root naming an agent by a
    name it no longer has (renamed) names nobody here, as Mattermost
    notifies nobody. None: the thread cannot be read (unsure: the caller
    wakes as before)."""
    facts = await thread_facts(client, root_id)
    if facts is None:
        return None
    if facts.author == uid:
        return False
    ask = _Ask(client, root_id, uid, await _reachable_here(client))
    if facts.author in ask.peers:
        return True
    if circle and await _peer_posted(ask, facts):
        return True
    if await _forward_answered(ask, facts):
        return True
    if facts.by_agent:
        return False  # an agent's root, not a reachable peer's: the crown's
    return await _root_names_peer(ask, facts)


@dataclass(frozen=True)
class _Ask:
    """One other_agents_thread question: the thread, the agent asking and the home's reachable
    peers (id -> every name it is mentioned by) as read for it."""

    client: ChatPort
    root_id: str
    uid: str
    peers: Mapping[str, frozenset[str]]

    async def again(self, facts: _Root, want: Collection[str] = (), *, stale: bool = False) -> _Root:
        """The thread's record, read again after ROOT_TTL_SEC as thread_facts does; the
        record at hand where that read fails."""
        return await thread_facts(self.client, self.root_id, want, stale=stale) or facts


async def _peer_posted(ask: _Ask, facts: _Root) -> bool:
    """RT-6.53 step 6: a reachable peer other than the asking agent has posted in the thread
    (read again after ROOT_TTL_SEC while none has): it answers there, the circle's agent is not
    woken."""
    others = set(ask.peers) - {ask.uid}
    facts = await ask.again(facts, want=others)
    return bool(others & facts.posters)


def _forwards(ask: _Ask, facts: _Root) -> list[tuple[int, str]]:
    """The forwards in the thread, (create_at, B): a reply by the asking agent or by a reachable
    peer that names B, a reachable peer other than the asking agent and the reply's author
    (RT-6.6 step 5)."""
    by = set(ask.peers) | {ask.uid}
    return [(at, b) for at, author, names in facts.forwards if author in by
            for b, own in ask.peers.items() if b not in (ask.uid, author) and own & names]


async def _forward_answered(ask: _Ask, facts: _Root) -> bool:
    """RT-6.6 step 5: B, forwarded to in the thread, has posted there after the forward: the
    thread is B's. Not answered yet: the thread is read again after ROOT_TTL_SEC."""
    handed = _forwards(ask, facts)
    if not handed:
        return False
    if not any(facts.last.get(b, 0) > at for at, b in handed):
        facts = await ask.again(facts, stale=True)
        handed = _forwards(ask, facts)
    return any(facts.last.get(b, 0) > at for at, b in handed)


async def _root_names_peer(ask: _Ask, facts: _Root) -> bool | None:
    """RT-6.6 step 5: a human's root names B, a reachable peer, not the asking agent, and B has
    posted in the thread since. None: the asking agent's own name cannot be read."""
    named = {i for i, names in ask.peers.items() if names & set(facts.named) and i != ask.uid}
    if not named:
        return False
    try:
        if (await identity.self_name(ask.client)).lower() in facts.named:
            return False  # the root names this agent too: its thread as well
    except Exception as exc:  # noqa: BLE001 — unsure
        log.info("own name not read: %s", type(exc).__name__)
        return None
    # B may have answered since the last read: read again after ROOT_TTL_SEC.
    facts = await ask.again(facts, want=named)
    return bool(named & facts.posters)


async def in_thread(client: ChatPort, root_id: str, uid: str) -> tuple[bool, bool] | None:
    """RT-6.2 step 4, RT-6.6 step 5: (uid has posted in the thread, uid
    posted its root) from the whole thread (thread_facts, read once), not
    from the last posts of the channel. A later post of uid's is added when
    the hook API reads it (saw: its listener reads its last MAX_POSTS posts at
    each start), so this reads no thread again. None: unreadable."""
    facts = await thread_facts(client, root_id)
    if facts is None:
        return None
    return uid in facts.posters or facts.author == uid, facts.author == uid


async def in_own_home(client: ChatPort, channel_id: str) -> bool:
    """The channel is the own home; False where that cannot be told (no channel record yet, a
    closed home)."""
    try:
        return channel_id == await lease.home_id(client)
    except Exception as exc:  # noqa: BLE001 — not known: wake as before
        log.info("home not read: %s", type(exc).__name__)
        return False


async def left_to_named(client: ChatPort, post: Post, uid: str, named: bool | None = None) -> bool:
    """RT-6.14 step 8: an agent's post (the caller knows the author) is for the agents it names,
    none of the thread's business for `uid` beyond its digest; a BLOCKED, NO or CANCEL one stays
    the thread starter's. Only in the own home (a guest channel and the lobby have no digest). An
    unreadable thread or home: not left, it wakes as before. `named`: what the inbox fixed when the
    post arrived (ClassifiedEvent.named_awake); None: told now."""
    named = channel.names_others(post) if named is None else named
    if not (named and await in_own_home(client, post.channel_id)):
        return False
    if not (post.root_id and channel.wakes_starter(post)):
        return True
    got = await in_thread(client, post.root_id, uid)
    return got is not None and not got[1]


async def left_to_crown(client: ChatPort, post: Post, uid: str) -> bool:
    """RT-6.14 step 8 (#1787): an agent's post (the caller knows the author) is an `ANSWER` that wakes the
    coordinator and its thread's starter, and `uid` did not start the thread. An unreadable thread: not
    left, it wakes as before."""
    if not (post.root_id and channel.answers_person(post)):
        return False
    got = await in_thread(client, post.root_id, uid)
    return got is not None and not got[1]


def wake_reason(kind: str, post: Post, in_my_thread: bool) -> str:
    """Why the post would wake a worker (RT-6.2 step 4): mention, dm, thread or
    broadcast (@channel in the text, or props to="all"); '' for a post that
    only goes into the digest."""
    if kind in ("mention", "dm"):
        return kind
    if in_my_thread:
        return "thread"
    return "broadcast" if post.to == a2a.ALL or channel.broadcast(post.message) else ""


def digest_only(uid: str, event: Any) -> bool:
    """Whether the push leaves an inbox event's post that addresses nobody here to the digest, as things stand now:
    not where this session is woken for a plain post of the home (lease.plain_wake: the crown's holder and awaited
    taker, the author's circle), which one in a guest channel or the lobby is not."""
    if not event.unaddressed:
        return False
    if event.guest or event.lobby:
        return True
    return not lease.plain_wake(uid, event.post.user_id, event.post)


async def author_name(client: ChatPort, post: Post) -> str:
    if post.from_webhook:
        return "a webhook"
    uid = post.user_id
    return (await client.usernames({uid})).get(uid) or uid


async def coordinator_name(client: ChatPort) -> str:
    """The agent wearing a live 👑, '' when none. Only a crown counts: the
    roster's agent next in line for the crown coordinates nothing yet. An unreadable
    roster is not remembered."""
    global _coord
    now = time.monotonic()
    if _coord is None or now - _coord[0] > COORD_TTL_SEC:
        rows = await lease.roster(client)
        if not rows:
            return ""
        _coord = (now, next((r.username for r in rows if r.crown), ""))
    return _coord[1]


async def coordinator_in(client: ChatPort, guest: str = "") -> str:
    """The coordinator a gated post's author is pointed to: the home's, or in
    the guest channel `guest` (an id) that channel's own (RT-6.22)."""
    return await lease.coordinator_of(client, guest) if guest else await coordinator_name(client)


async def names_coordinator(client: ChatPort, post: Post, guest: str = "") -> bool:
    """RT-6.16 step 3: the post already @-mentions the agent wearing the 👑: it was told, an
    answer saying that it will look would only repeat it. guest: as coordinator_in."""
    name = await coordinator_in(client, guest)
    return bool(name) and re.search(
        rf"(?<![\w.-])@{re.escape(name)}(?![\w-]|\.\w)", post.message, re.I) is not None


async def mentioned_agent_trusts(client: ChatPort, post: Post, author: str, me: str) -> bool:
    """RT-6.16 step 3: another agent the post @-mentions trusts its author (its
    description names them as owner or trusted): that one wakes and answers,
    a "Not woken" here would only add noise. Reads the roster, never fails. A mention
    counts by the registrar's prefix or as a NATS name, which has none since #274 (#599);
    a NATS row matches by its username or its NATS name. Only the notice depends on it:
    the trust is the mentioned agent's own circle, read below."""
    named = set(tasks.mentions(post.message))  # any agent name (tasks.is_agent_name, RT-6.6 step 5)
    if not named or post.from_webhook:
        return False
    try:
        rows = await lease.roster(client)
    except Exception as exc:  # noqa: BLE001 — unsure: the answer goes out
        log.info("mentioned agents not read: %s", exc)
        return False
    own = lease.roster_self(client, me)  # its NATS name on plan B piece 2
    for r in rows:
        if r.user_id and r.user_id != own and named & {r.username.lower(), r.user_id.lower()}:
            agent = await owners.read(client, r.user_id)
            if agent is not None and author.lower() in agent.display_circle():
                return True
    return False


async def reply_text(client: ChatPort, author: str, *, dm: bool, guest: str = "") -> str:
    """The answer to a gated post. Names stay plain: only ask_human notifies a
    person, and the coordinator sees every channel post anyway (one naming an
    agent with its digest, RT-6.6 step 5). guest:
    the guest channel (an id) the post is in, whose own coordinator it names,
    the crown holder of the channel whose home it is (RT-6.22)."""
    coord = await coordinator_in(client, guest)
    head = f"Not woken: {author} is not on my trusted list"
    if coord and dm:
        # The coordinator cannot see a DM.
        return f"{head}. Ask in ~{client.work_channel_name}, where {coord} ({a2a.symbol(Mark.CROWN)}) coordinates."
    if coord:
        return f"{head}. {coord} ({a2a.symbol(Mark.CROWN)}) will look at it."
    where = f"~{(await client.get_channel(guest)).name}" if guest else "right now"
    return await _ask_trusted(client, head, where)


async def no_crown_text(client: ChatPort, author: str) -> str:
    """RT-6.16 step 4's line for no crown holder, which the watch posts in an `ad-hoc` home (RT-6.62 step 7): an
    older host's crown there is none (ADR-026 point 5)."""
    return await _ask_trusted(client, f"Not woken: {author} is not on my trusted list", "right now")


async def _ask_trusted(client: ChatPort, head: str, where: str) -> str:
    trusted = await client.trusted_humans()
    names = list(dict.fromkeys(n for n in trusted.values() if n)) or sorted(
        (await client.usernames(set(trusted))).values())
    return f"{head}, and no agent coordinates {where}. Ask {', '.join(names)}."


def _path(uid: str) -> Path:
    return session_file.state_dir() / f"gate-{session_file.state_key(uid)}.env"


def _read(uid: str) -> dict[str, dict[str, float]]:
    # REPLIED: a thread the gate answered; GATED: a post held back; DEPARTED:
    # `<root>:<agent>`, a thread told about it (RT-6.21 step 4); ABSENT: a post
    # naming an absent agent that this server answers, so it wakes (step 5).
    # OPENCALL, NOCOORD: a thread the open call answered "no agent took it", "no coordinator" (RT-6.62 step 7).
    # PENDING: `<key>:<root>`, an answer claimed and not posted yet (`claim_reply`).
    state: dict[str, dict[str, float]] = {"REPLIED": {}, "GATED": {}, "DEPARTED": {}, "ABSENT": {}, "OPENCALL": {},
                                          "NOCOORD": {}, "PENDING": {}}
    try:
        lines = _path(uid).read_text().splitlines()
    except OSError:
        return state
    now = time.time()
    for line in lines:
        key, _, val = line.partition("=")
        parts = val.split()
        if key not in state or not parts:
            continue
        try:
            when = float(parts[1])
        except (IndexError, ValueError):
            when = now
        if now - when < MAX_AGE_SEC:
            state[key][parts[0]] = when
    return state


def _write(uid: str, state: dict[str, dict[str, float]]) -> None:
    lines = [f"{key}={pid} {int(at)}" for key, ids in state.items() for pid, at in ids.items()]
    path = _path(uid)
    if not lines:
        path.unlink(missing_ok=True)
        return
    session_file.write_private(path, "\n".join(lines) + "\n")


def mark_gated(uid: str, post_id: str) -> None:
    state = _read(uid)
    state["GATED"][post_id] = time.time()
    _write(uid, state)


def unmark_gated(uid: str, post_id: str) -> None:
    """RT-6.63 step 7: a held post released: the listener wakes for it again."""
    state = _read(uid)
    if state["GATED"].pop(post_id, None) is not None:
        _write(uid, state)


def gated(uid: str) -> set[str]:
    return set(_read(uid)["GATED"])


def mark_absent(uid: str, post_id: str) -> None:
    """RT-6.21: the post names an agent gone or not here, and this server answers it."""
    state = _read(uid)
    state["ABSENT"][post_id] = time.time()
    _write(uid, state)


def absent(uid: str) -> set[str]:
    return set(_read(uid)["ABSENT"])


DM_REPLY_SEC = 86400  # a person gets the gate's answer in their DM once in this time (RT-6.67 step 10)


def dm_claim(author: str) -> str:
    """REPLIED's entry for a person's direct messages (RT-6.67 step 10): a DM has no thread to answer once in,
    so the one answer is the person's, by their bus id (`hu:<anchor>`), and comes again after DM_REPLY_SEC."""
    return f"dm:{author}"


def _claimed(at: float | None, every: float) -> bool:
    """Whether a claim made at `at` (None: none) still stands: for good without `every`, else for so many seconds."""
    if at is None:
        return False
    return not every or time.time() - at < every


def first_reply(uid: str, root_id: str, key: str = "REPLIED", *, every: float = 0) -> bool:
    """Claim the thread for the one answer: False when it had one already; with `every`, when it had one
    within so many seconds."""
    state = _read(uid)
    if _claimed(state[key].get(root_id), every):
        return False
    state[key][root_id] = time.time()
    _write(uid, state)
    return True


CLAIM_SEC = 120.0  # an answer claimed but never posted (its host gone on the way) frees the thread after this long


def claim_reply(uid: str, root_id: str, key: str) -> bool:
    """Claim the thread for the one answer before it is posted: False when it had it, or another look's claim
    is younger than CLAIM_SEC (it may be posting now). The claim holds for good only once posted (`confirm_reply`);
    one not posted goes (`forget_reply`), and one whose host ended before its post lapses: a later look posts it."""
    state = _read(uid)
    if root_id in state[key] or _claimed(state["PENDING"].get(f"{key}:{root_id}"), CLAIM_SEC):
        return False
    state["PENDING"][f"{key}:{root_id}"] = time.time()
    _write(uid, state)
    return True


def confirm_reply(uid: str, root_id: str, key: str) -> None:
    """The claimed answer is posted: the thread had its one answer."""
    state = _read(uid)
    state["PENDING"].pop(f"{key}:{root_id}", None)
    state[key][root_id] = time.time()
    _write(uid, state)


def forget_reply(uid: str, root_id: str, key: str = "REPLIED") -> None:
    """The answer was not posted: the next gated post there may try again."""
    state = _read(uid)
    done, pending = state[key].pop(root_id, None), state["PENDING"].pop(f"{key}:{root_id}", None)
    if done is not None or pending is not None:
        _write(uid, state)
