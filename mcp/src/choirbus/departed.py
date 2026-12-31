"""Departed agents and agents not here (RT-6.21 in docs/arc42/06-runtime-view.md).

A post in the work channel that @-mentions an agent which is gone, or a live
one that is no member of the channel, reaches nobody. One server answers it in
the thread, without the model: the coordinator's (a live 👑 here); with no crown
nobody answers (#902: no election names a stand-in). For a gone agent the answer says since when
and links its BYE (its handoff) or its last post; for one not here, that it
is not in this channel and where its home is. The event wakes the answering
agent, which routes or forwards the work.

Gone: its status lease ran out (no live custom status), or it is no member of
the work channel any more while its HELLO is still there. An agent whose HELLO
came over NATS (RT-6.36) has no lease: it is gone when its NATS presence is not
fresh (RT-6.37). A BYE alone is not
(it may mean "task finished"); for a gone agent whose latest post in its newest
HELLO thread is a BYE, that BYE gives the time and the handoff link. 💤 idle
and 👂 listening run on a live lease: not gone. Not here: a bot account by
that name on a live lease that is no member of the channel, read only for the
names neither in the channel's roster nor gone. Each thread is told once per
agent (gate-<uid>.env, DEPARTED=<root_id>:<name>).
"""

from __future__ import annotations

import difflib
import logging
import re
import time
from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import a2a, gate, lease, stats, tasks
from .ids import _ID
from .model import Post
from .natsbus import NAME_HASH_LEN, is_nats_user

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

# How far back the work channel is read for HELLO, BYE and last posts.
RECENT = 200


@dataclass(frozen=True)
class Departure:
    username: str
    since_ms: int  # 0: unknown
    bye: bool  # else the lease ran out
    post_id: str  # its BYE, else its last post; '' when none is in reach


@dataclass(frozen=True)
class Elsewhere:
    """A live agent that is no member of the channel the post is in."""

    username: str
    home: str  # the home its status names; '' unknown


Absent = Departure | Elsewhere


def mentioned(message: str, me: str, own: Collection[str] = ()) -> list[str]:
    """The bus agents a message @-mentions, not me nor one of my own names `own`
    (identity.own_names): any name of the bus's agents (tasks.is_agent_name, RT-6.6 step 5): a bot
    of the registrar's prefix, a NATS name or the bridge's bot of it (#402), the bridge's bot
    prefix, or a name the roster showed (a readable name)."""
    mine = {n.lower() for n in (me, *own) if n}
    return [n for n in tasks.mentions(message) if n not in mine]  # one rule (tasks.is_agent_name)


async def answers(client: ChatPort, uid: str, name: str, own: Collection[str] = ()) -> bool:
    """Whether this server is the one that answers (RT-6.21 step 2): it holds its home's 👑,
    or its row heads the roster as the coordinator, which lease.roster marks only by a live
    👑 (#902); with no crown nobody answers. While `ad-hoc` counts (RT-6.62 step 7) the server that answers a call
    nobody took does (opencall.watch)."""
    if lease._no_crown_now():
        from . import opencall  # here: opencall imports gate, which departed's users import

        return bool(lease.own_name()) and opencall.watch() == lease.own_name()
    if lease.crown_held(uid):
        return True
    if await gate.coordinator_name(client):
        return False
    rows = await lease.roster(client)
    # its own row by any of its own names (#402): its bot, its NATS name, the bridge's bot of it
    return bool(rows) and rows[0].coordinator and rows[0].username.lower() in {
        n.lower() for n in (name, *own) if n}


def _hello_of(post: Post, name: str, authors: dict[str, str]) -> bool:
    """Whether `post` is the HELLO of `name`: by its author, else (a HELLO
    before 0.65.4 whose author cannot be read) by `HELLO @<name>`."""
    if authors.get(post.user_id, "").lower() == name.lower():
        return True
    first = post.message.split("\n", 1)[0]
    return re.search(rf"(?<![\w.-])@{re.escape(name)}(?![\w-])", first, re.I) is not None


async def _authors(client: ChatPort, posts: list[Post]) -> dict[str, str]:
    """{user_id: username} of the posts' authors. No session reads a Mattermost account
    (ADR-032): a NATS author is its name."""
    return {p.user_id: p.user_id for p in posts if is_nats_user(p.user_id)}


async def _members(client: ChatPort, channel_id: str) -> dict[str, dict[str, Any]]:
    """The channel's agents by lower-case name, with their lease (lease._rows): by the
    username and, for a row from NATS, by each name only that agent owns (`names`: its NATS
    name, the bridge's bot of it)."""
    rows = await lease._rows(client, channel_id, client.work_channel_name)
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        for n in (r["username"], *r.get("names", ())):
            out.setdefault(str(n).lower(), r)
    return out


def did_you_mean(name: str, rows: dict[str, dict[str, Any]], mine: Collection[str] = ()) -> str:
    """The name of a row of `rows` (_members) that `name` probably means (#402): one that
    ends in the same NATS name (another prefix before it), else the closest; '' for none.
    Never the row of the sender, any of whose names is in `mine`."""
    skip = {n.lower() for n in mine if n}
    own = {str(r["id"]) for k, r in rows.items() if k in skip}
    rows = {k: r for k, r in rows.items() if str(r["id"]) not in own}
    tail = name[-NAME_HASH_LEN:] if is_nats_user(name) else ""
    for key, row in rows.items():
        if tail and key.endswith(tail):
            return str(row["username"])
    close = difflib.get_close_matches(name, list(rows), n=1, cutoff=0.8)
    return str(rows[close[0]]["username"]) if close else ""


async def _bots(client: ChatPort, names: set[str]) -> dict[str, Any]:
    """{}: no session reads a bot on Mattermost (ADR-032), a NATS-form name is answered by the
    NATS side alone (#402)."""
    return {}


async def gone(client: ChatPort, names: list[str],
               rows: dict[str, dict[str, Any]] | None = None) -> list[Departure]:
    """Which of the named agents are gone, with since when and the post to link.
    rows: the work channel's agents (_members) when read already."""
    if lease.nats_unreadable(client.work_channel_name):
        # plan B piece 2 (RT-6.21): the bus is cut off or not read yet, so who is here is not
        # known: nobody is told as gone
        return []
    cid = await client.work_channel_id()
    if rows is None:
        rows = await _members(client, cid)
    posts, hellos, authors = await _read(client, cid, rows, names)
    out = []
    for name in names:
        row = rows.get(name)
        traced = _trace(name, row, posts, hellos, authors)
        if traced is None:
            continue  # no agent of this bus that we know of
        uid, own, last = traced
        if await _here(client, name, row, uid):
            continue
        out.append(_departure(name, row, own, last))
    return out


async def _read(client: ChatPort, cid: str, rows: dict[str, dict[str, Any]],
                names: list[str]) -> tuple[list[Post], list[Post], dict[str, str]]:
    """The channel's recent posts (newest first, no typed or deleted one), its HELLOs and —
    for a name no row names — the HELLO authors."""
    posts = [p for p in await client.channel_posts(cid, per_page=RECENT)
             if not p.type and not p.delete_at]  # newest first
    hellos = [p for p in posts if not p.root_id and a2a.word(p.message) == "HELLO"]
    # A member no longer in the channel has no row: its HELLO's author names it.
    authors = await _authors(client, hellos) if any(n not in rows for n in names) else {}
    return posts, hellos, authors


def _hello_of_uid(uid: str, name: str, hellos: list[Post],
                  authors: dict[str, str]) -> Post | None:
    """The HELLO of the agent: by its author id when a row gave one, else by name."""
    return next((p for p in hellos if (p.user_id == uid if uid else _hello_of(p, name, authors))), None)


def _own_last(uid: str, hello: Post | None, posts: list[Post]) -> tuple[list[Post], Post | None]:
    """The agent's own posts (newest first) and its last post in the newest HELLO thread."""
    own = [p for p in posts if p.user_id == uid]
    last = next((p for p in own if hello and hello.id in (p.id, p.root_id)), None)
    return own, last


def _trace(name: str, row: dict[str, Any] | None, posts: list[Post], hellos: list[Post],
           authors: dict[str, str]) -> tuple[str, list[Post], Post | None] | None:
    """The agent's user id, its own posts and its last post in the newest HELLO thread;
    None when no agent of this bus is known by that name."""
    uid = str(row["id"]) if row else ""
    hello = _hello_of_uid(uid, name, hellos, authors)
    uid = uid or (hello.user_id if hello else "")
    if not uid:
        return None  # no agent of this bus that we know of
    own, last = _own_last(uid, hello, posts)
    return uid, own, last


async def _here(client: ChatPort, name: str, row: dict[str, Any] | None, uid: str) -> bool:
    """Whether the agent is here: a live lease (BYE or not, "task finished"), or — an agent
    over NATS (RT-6.36) has no lease on Mattermost — its NATS presence, fresh by the NATS
    server's clock (RT-6.37); a failed read is unknown, not told as gone."""
    if row is not None and row.get("live"):
        return True  # a live lease: here, BYE or not ("task finished")
    if row is None and not _ID.fullmatch(uid):
        # An agent over NATS (RT-6.36) has no lease on Mattermost: its NATS presence,
        # fresh by the NATS server's clock, says whether it is here (RT-6.37).
        try:
            if (await client.presences([uid])).get(uid, "offline") != "offline":
                return True
        except Exception as exc:  # noqa: BLE001 — unknown: not told as gone
            log.info("departed: presence of %s not read: %s", name, exc)
            return True
    return False


def _departure(name: str, row: dict[str, Any] | None, own: list[Post],
               last: Post | None) -> Departure:
    """The departure of a gone agent: its BYE in the newest HELLO thread (the time and the
    handoff link), else the lease's end or its newest own post, with that post to link."""
    if last and a2a.word(last.message) == "BYE":
        return Departure(name, last.create_at, True, last.id)
    since = (row or {}).get("until_ms") or (own[0].create_at if own else 0)
    return Departure(name, int(since), False, own[0].id if own else "")


async def elsewhere(client: ChatPort, channel_id: str, names: list[str]) -> list[Elsewhere]:
    """Of the named agents, none in the channel's roster nor gone, the live
    ones that are no member of it (RT-6.21 step 3): a bot account by that
    name whose status is a live lease. One read for all names, one per live
    one for its membership (both cached by the adapter); a person or a name
    nobody has is left to Mattermost. [] when they cannot be read."""
    if not names:
        return []
    try:
        bots = await _bots(client, set(names))
        out = []
        for name in names:
            user = bots.get(name)
            if user is None and is_nats_user(name):
                # A NATS name (no Mattermost account), by its membership (RT-6.37): fresh,
                # but no member of this home.
                if await _whereabouts(client, channel_id, name) == "elsewhere":
                    out.append(Elsewhere(name, _nats_home(client, name)))
                continue
            home = lease.live_home(user) if user is not None else None
            if user is None or home is None or await client.is_member(channel_id, user.id):
                continue
            out.append(Elsewhere(name, home))
        return out
    except Exception as exc:  # noqa: BLE001 — fail open: the gone ones still get their answer
        log.info("departed: agents not here not read: %s", exc)
        return []


def not_here(found: list[Absent]) -> str:
    """The event's `not_here`: `<agent> (~<home>)`, comma-separated."""
    return ", ".join(f"{d.username} (~{d.home})" if d.home else d.username
                     for d in found if isinstance(d, Elsewhere))


def _when(ms: int) -> str:
    at = time.gmtime(ms / 1000)
    same_day = time.strftime("%Y-%m-%d", at) == time.strftime("%Y-%m-%d", time.gmtime())
    return time.strftime("%H:%M UTC" if same_day else "%Y-%m-%d %H:%M UTC", at)


def reply_text(found: list[Absent], permalink_base: str, channel: str = "") -> str:
    """One sentence per agent (RT-6.21 step 4): the gone ones and "I route
    this instead.", then the ones not in `channel`."""
    lines, away = [], []
    where = f"~{channel}" if channel else "this channel"
    for d in found:
        if isinstance(d, Elsewhere):
            home = f" (home ~{d.home})" if d.home else ""
            away.append(f"{d.username} is not in {where}{home}: add it to the channel, or I forward it.")
            continue
        since = f" since {_when(d.since_ms)}" if d.since_ms else ""
        why = "BYE" if d.bye else "its lease ran out"
        link = (f", see its {'handoff' if d.bye else 'last post'}: {permalink_base}{d.post_id}"
                if d.post_id else "")
        lines.append(f"{d.username} is gone{since} ({why}){link}.")
    if lines:
        lines.append("I route this instead.")
    return " ".join(lines + away)


async def _present(client: ChatPort, channel_id: str, names: list[str]) -> list[str]:
    """Of the names the channel's page of agents lacks, the live ones that are
    members after all (a channel of more than 200 accounts), and the names of a NATS agent
    that is a member of this home (RT-6.37): its NATS name or the bridge's bot of it (named,
    #402), also with plan B piece 2 off, where such an agent without a bot has no row."""
    if not names:
        return []
    named = getattr(client, "named", None)
    nats = {n: (named(n) if named is not None else "") or (n if is_nats_user(n) else "") for n in names}
    out, rest = [], []
    for n in names:
        if nats[n] and await _whereabouts(client, channel_id, nats[n]) == "here":
            out.append(n)  # a NATS agent that is a member of this home (RT-6.37)
        else:
            rest.append(n)
    bots = await _bots(client, set(rest)) if rest else {}
    for n in rest:
        u = bots.get(n)
        if u is not None and lease.live_home(u) is not None and await client.is_member(channel_id, u.id):
            out.append(n)
    return out


async def _whereabouts(client: Any, channel_id: str, name: str) -> str | None:
    """The NATS port's answer (here, elsewhere, gone) for a NATS name in the channel,
    None when the client is no NATS port or cannot tell (RT-6.37)."""
    ask = getattr(client, "whereabouts", None)
    if ask is None:
        return None
    res = await ask(channel_id, name)
    return res if isinstance(res, str) else None


def _nats_home(client: Any, name: str) -> str:
    """The home of a NATS name as the login service's attestation states it (the port's
    agent_home, RT-6.41), '' when the client is no NATS port or no record names one (#599)."""
    home = getattr(client, "agent_home", None)
    got = home(name) if callable(home) else ""
    return got if isinstance(got, str) else ""


async def unreachable(client: ChatPort, message: str, me: str, channel_id: str,
                      own: Collection[str] = ()) -> tuple[list[str], list[str]]:
    """The agents an outgoing task names (@, not me nor my own names `own`) that the
    roster of `channel_id` does not show as reachable, each `<name> (<why>)` (RT-6.14
    step 10), and the names no agent has that I can see, each `<name> (<hint>)` with
    `did you mean @<name>?` where a row is close (#402): those are not told as not
    reachable. Reachable is a live lease, online, not idle: not that the agent
    listens right now (a lease outlives its session by up to CB_LEASE_SEC).
    One read of the channel's agents for all names; ([], []) when none is named or
    when they cannot be read (fail open: the post is out anyway)."""
    names = mentioned(message, me, own)
    if not names:
        return [], []
    try:
        rows = await _members(client, channel_id)
        why_not = await _why_not(client, channel_id, names, rows)
        bad = [n for n in names if why_not[n]]
        if not bad:
            return [], []
        departures, away = await _bad_reads(client, channel_id, rows, bad, why_not)
    except Exception as exc:  # noqa: BLE001 — fail open: no warning
        log.info("unreachable agents not read: %s", exc)
        return [], []
    return _render(bad, why_not, rows, departures, away, me, own)


async def _why_not(client: ChatPort, channel_id: str, names: list[str],
                   rows: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Why each named agent is not reachable by the channel's roster (lease.not_reachable):
    '' for one the roster's page does not show but that is a member after all (_present)."""
    why_not = {n: lease.not_reachable(rows.get(n)) for n in names}
    # A channel's agents are read up to a page: one beyond it is no absent one.
    for n in await _present(client, channel_id, [n for n in names if why_not[n] == "absent"]):
        why_not[n] = ""
    return why_not


def _left(bad: list[str], why_not: dict[str, str]) -> list[str]:
    """The bad names `gone` is asked about: absent from the roster or a lease that ran out."""
    return [n for n in bad if why_not[n] in ("absent", "lease")]


async def _bad_reads(client: ChatPort, channel_id: str, rows: dict[str, dict[str, Any]],
                     bad: list[str], why_not: dict[str, str]
                     ) -> tuple[dict[str, Departure], dict[str, Elsewhere]]:
    """Of the bad names, the gone ones (`gone`: only in the work channel, only those `left`)
    and the ones that live in another channel (`elsewhere`), each by name."""
    work = channel_id == await client.work_channel_id()
    left = _left(bad, why_not)
    departures = {d.username: d for d in await gone(client, left, rows)} if work and left else {}
    away = {e.username: e for e in await elsewhere(
        client, channel_id, [n for n in bad if n not in rows and n not in departures])}
    return departures, away


def _render(bad: list[str], why_not: dict[str, str], rows: dict[str, dict[str, Any]],
            departures: dict[str, Departure], away: dict[str, Elsewhere],
            me: str, own: Collection[str]) -> tuple[list[str], list[str]]:
    """The answer's two lists: each bad name as `<name> (<why>)` (out), and each name no
    agent of this bus has that I can see as `<name> (<hint>)`, with `did you mean @<name>?`
    where a row is close (unknown, #402): those are not told as not reachable."""
    out, unknown = [], []
    for n in bad:
        d = departures.get(n)
        if d is not None:
            since = f" since {_when(d.since_ms)}" if d.since_ms else ""
            why = f"gone{since}, {'BYE' if d.bye else 'its lease ran out'}"
        elif n in away:
            home = f"~{away[n].home}" if away[n].home else "another channel"
            why = f"live in {home}, not in this channel"
        elif why_not[n] == "absent":
            guess = did_you_mean(n, rows, (me, *own))
            unknown.append(f"{n} (no agent of this bus by that name that I can see"
                           + (f"; did you mean @{guess}?)" if guess else ")"))
            continue
        else:
            why = {"lease": "its lease ran out", "idle": "idle, until its human resumes",
                   "silent": "silent, its session shows no sign of life",
                   "offline": "offline"}[why_not[n]]
        out.append(f"{n} ({why})")
    return out, unknown


async def check(client: ChatPort, post: Post, uid: str,
                name: str, own: Collection[str] = ()) -> tuple[list[Absent], list[Absent]]:
    """The agents a work-channel post mentions that are gone or not here, and
    of those the ones this server has to tell its thread about (claimed in
    gate-<uid>.env). Both empty when another server answers. `own`: the session's
    other own names (identity.own_names), never told about."""
    names = mentioned(post.message, name, own)
    if not names or post.type or not await answers(client, uid, name, own):
        return [], []
    cid = await client.work_channel_id()
    if post.channel_id != cid:
        return [], []
    rows = await _members(client, cid)
    found: list[Absent] = list(await gone(client, names, rows))
    known = set(rows) | {d.username for d in found}
    found += await elsewhere(client, cid, [n for n in names if n not in known])
    root = post.thread
    return found, [d for d in found if gate.first_reply(uid, f"{root}:{d.username}", "DEPARTED")]


async def names_present(client: ChatPort, post: Post, name: str, own: Collection[str] = ()) -> bool:
    """Whether the post also names an agent that is here and reachable: that agent's own server
    receipts it (#893), so no 👻 says nobody will. False when the channel's agents cannot be read."""
    try:
        rows = await _members(client, post.channel_id)
        return any(n in rows and not lease.not_reachable(rows[n]) for n in mentioned(post.message, name, own))
    except Exception as exc:  # noqa: BLE001 — fail open: the mark is only a hint
        log.info("present agents in post %s not read: %s", post.id or None, exc)
        return False


async def mark(client: ChatPort, post: Post) -> None:
    """The visible 'no agent here' on a post that names an agent gone or not here (#893): a reaction
    from the answering server, over NATS like every receipt (the bridge shows it). Only on a post
    no present agent is named in and the server did not gate (`names_present`); also one whose
    thread was told before; best effort, never raises."""
    try:
        await client.add_reaction(post.id, a2a.nobody_reaction())
    except Exception as exc:  # noqa: BLE001 — the note and the wake-up stand all the same
        log.info("no mark on the post %s that names an absent agent: %s", post.id or None, exc)


async def tell(client: ChatPort, post: Post, uid: str,
               found: list[Absent]) -> None:
    """Answer in the post's thread; when that fails, the next mention may try again."""
    root = post.thread
    try:
        here = await lease.crown_here(client, uid, post.channel_id, root)
        text = lease.with_crown(reply_text(found, client.permalink_base, client.work_channel_name), uid,
                                here=here)
        stats.record("post", chars=len(text), w="other")  # RT-6.9: the server's own post
        await client.post(text, channel_id=post.channel_id or None, root_id=root,
                          props={a2a.system_key(): True})
    except Exception as exc:  # noqa: BLE001 — the wake-up stands all the same
        log.info("no answer on departed or absent agents in thread %s: %s", root, exc)
        for d in found:
            gate.forget_reply(uid, f"{root}:{d.username}", "DEPARTED")
