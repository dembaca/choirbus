"""The coordinator notices a stall (RT-6.19 in docs/arc42/06-runtime-view.md).

A quiet bus wakes nobody, so a coordinator that only runs when woken never
sees work stall. The MCP server of the agent wearing the 👑 looks for it in its
heartbeat (lease.heartbeat, watch()): no model, no tokens while it is quiet.

A **stall** is something open — a task in open / active / blocked / review
(tasks.build, as coordinator("tasks") gives them, not one that waits on
purpose: who is next said WAITING, the coordinator as well, _waits), an ask_human ask without its answer, or a
post in the work channel that @-mentions a reachable agent and has no reply
by that agent in its thread after it (not an agent's fyi post, not older than
a day) — and for CB_STALL_SEC (default 600 s) no post there by an agent or a
trusted human (the ask reminders of remind.py are none), no answer on an
ask (a yes, no or choice emoji by the human asked or a trusted one, as
ends its shield: the task the ask shielded gets that long before it is
due) and no agent with the
status `working` or with background work still running after its turn (#664); the crown holder's own posts and status are none either (its
nudges would start a new quiet period), they only push the next wake to
CB_STALL_SEC after them. Without any activity in the window the quiet period
starts with the oldest open item. An ask within its 24 h whose asking agent is
still on the roster (the crown holder's own too) is listed but is no reason to
wake it: that agent's remind.py nudges the human, the coordinator would find
nothing to do, so a stall whose only items they are wakes nobody (RT-6.19
step 2). A task whose assignee has such an ask open waits on that human as
well: listed with the ask, no reason to wake either; an answered ask shields
nothing. An ask expired, or whose agent left (no reminders any more), still
wakes it, and so does any other item: a question to the 👑 (RT-6.25) too. Then the server wakes its agent with an event
`{kind: "stall"}` whose text lists the items: what, who is next, the last
activity. The event goes into the inbox queue, so it reaches the agent like
any event: pushed as a channel tag (RT-6.12), from wait_for_events, and the
hooks' pending count (/v1/pending) includes it for the Stop hook's drain and
the listener.

Wakes back off: CB_STALL_SEC after the last activity, then twice that after
the wake, doubling, each gap capped at CB_REMIND_MAX_SEC (8 h). Activity
starts over only when the open items changed since the last wake (#666);
over the same list it moves the next wake to at least CB_STALL_SEC after it,
and the gaps go on growing up to the cap, never to silence. The server looks
at every heartbeat while it holds the crown (one read of the work channel, as
coordinator("tasks") makes), sooner when a wake is due. stall-<uid>.env in
the state dir keeps QUIET (epoch ms of the activity it counts from), of the
last wake WAKES (its number), NEXT (epoch of the next possible one), LIST
(_list_key of its items) and SEEN (its QUIET), and FROM (taking the crown, or
a restart with it, allows no wake for CB_STALL_SEC: the previous holder's
backoff is not on the bus), so a restart does not wake early. DMs
between other agents are theirs: the coordinator sees the work channel only.
"""

from __future__ import annotations

import logging
import time
import zlib
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from . import a2a, asklapse, asks, debug, gate, lease, mandate, owners, remind, session_file, stats, tasks
from .model import Mark, Post

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

KIND = "stall"
OPEN = ("open", "active", "blocked", "review")
ADDRESSED_KEEP_SEC = 86400
MAX_ITEMS = 8
LINE = 200
TITLE = 60
MAX_TEXT = 2000

# Set by server.py: queue an event for the agent (False: no inbox yet, try
# again at the next tick), and whether one still waits to be collected.
def _none_waits() -> bool:
    return False


sink: Callable[[str], bool] | None = None
waiting: Callable[[], bool] = _none_waits
_held = False  # whether this server held the crown at its last watch


def stall_sec() -> int:
    """Quiet time before a stall (CB_STALL_SEC, default 600 s, at least 60)."""
    return remind._sec("CB_STALL_SEC", 600)


def backoff(wakes: int) -> float:
    """The gap after the wakes so far in one quiet period: 10, 20, 40 … min, capped."""
    return min(stall_sec() * 2.0 ** min(wakes, 32), remind.remind_max_sec())


# --- what is open ------------------------------------------------------------------

def _at(p: Post) -> int:
    return p.create_at


def _hhmm(ms: int) -> str:
    return time.strftime("%H:%M", time.localtime(ms / 1000)) if ms else "–"


def _accounts(uid: str, bots: Mapping[str, str]) -> set[str]:
    """The authors an agent's posts are read under: itself and its bridge bot; none without `uid`."""
    return {uid, *(bot for bot, agent in bots.items() if agent == uid)} if uid else set()


def quiet_since(posts: Sequence[Post], classes: list[str], uid: str = "",
                bots: Mapping[str, str] = MappingProxyType({})) -> tuple[int, int]:
    """Epoch ms of the newest post by an agent or trusted human other than
    `uid` (the crown holder), and of the newest post by `uid`; reminders and
    system posts do not count. 0 without one. A post by `uid`'s bridge bot
    (`bots`: tasks.copiers), the copy of one of its own, is its own (#1851)."""
    mine = _accounts(uid, bots)
    counted = [p for p, c in zip(posts, classes, strict=True)
               if c != gate.OTHER and not p.type and not p.delete_at
               and p.kind not in a2a.SERVER_OWN]
    return (max((_at(p) for p in counted if p.user_id not in mine), default=0),
            max((_at(p) for p in counted if p.user_id in mine), default=0))


_seen_answers: dict[str, int] = {}  # answer → first look that saw it, for one without create_at


def answered_since(posts: Sequence[Post], names: Mapping[str, str],
                   trusted: Collection[str], now_ms: int,
                   unapproved: Collection[tuple[str, ...]] = ()) -> int:
    """Epoch ms of the newest reaction that answers an ask among `posts`, by
    the rule that ends its shield (tasks.answering: the human asked or a
    trusted one); 0 without one. A reply is a post and counts in quiet_since
    already. A reaction without its time counts from the first look that sees
    it, kept for the server's life (rare, and never counted fresh again)."""
    newest = 0
    for p in posts:
        if p.kind != a2a.ASK or p.delete_at:
            continue
        head = a2a.ask_head(p.message)
        for r in tasks.answering(p.reactions, names, head[1] if head else "", trusted, unapproved):
            at = r.create_at or _seen_answers.setdefault(f"{p.id}:{r.user_id}:{r.emoji_name}", now_ms)
            newest = max(newest, at)
    return newest


def _last(thread: Sequence[Post], names: Mapping[str, str]) -> tuple[int, str]:
    if not thread:
        return 0, ""
    p = max(thread, key=_at)
    who = names.get(p.user_id, "")
    return _at(p), f"{who} {p.kind or 'post'} {_hhmm(_at(p))}".strip()


def _busy(row: Any) -> bool:
    """An agent at work: in a turn (`working`), or with background work still running after
    one (its presence's subagents and background jobs, #664); either is activity."""
    return row.status == "working" or bool(getattr(row, "background", ""))


def _name(row: Any) -> str:
    """An agent's one name in the check: its NATS name, which its posts carry; the roster may show it by its
    bridge bot's. A row without one goes by its username."""
    return str(row.user_id or row.username)


def _agents(roster: Sequence[Any]) -> dict[str, str]:
    """Who is on the roster (tasks.reachable, #651): each name it has an agent by, lower case as
    tasks.mentions reads them, and the agent's one name (_name)."""
    return {n.lower(): _name(r) for r in roster for n in (r.username, r.user_id) if n}


def _addressed(message: str, agents: Mapping[str, str], author: str) -> list[str]:
    """The agents of the roster (`agents`: _agents) a post names, by any name of theirs as a TASK's are read
    (tasks.agent_of: NATS name, bridge bot, readable name), without its author."""
    named = (agents.get(tasks.agent_of(name).lower(), "") for name in tasks.mentions(message))
    return [agent for agent in dict.fromkeys(named) if agent not in ("", author)]


def _name_originals(found: Sequence[dict[str, Any]], copied: Mapping[str, str]) -> None:
    """An item that is the bridge's copy goes by its NATS original's id (`copied`: tasks.originals), as before
    the restart, so the list and its backoff stay the same (#1851)."""
    for i in found:
        i["id"] = copied.get(i["id"], i["id"])


async def _asks_back(client: ChatPort, uid: str, posts: Sequence[Post], copied: Mapping[str, str],
                     bots: Mapping[str, str], roster: Sequence[Any], chan: str, now_ms: int) -> dict[str, str]:
    """The copied asks that may still wait, copy id -> NATS id (RT-6.19 step 2, #1851). The bridge's history shows
    people's reactions, not the ✅ of an agent that closed an ask, so the asker says it: this session's own asks
    file, else the fresh ask state record of an agent on the `roster`, which covers its own home's asks alone (none
    in a guest channel `chan`). Without either an ask counts for its 24 h, not for the days of the read (#730)."""
    asked = [p for p in posts if p.kind == a2a.ASK and p.id in copied]
    if not asked:
        return {}
    waits = {} if chan else await _waiting_asks(client, {_name(r) for r in roster if not r.crown_of})
    waits[uid] = _own_waiting(uid)
    return {p.id: copied[p.id] for p in asked if _may_wait(p, copied[p.id], waits.get(bots[p.user_id]), now_ms)}


async def _waiting_asks(client: ChatPort, here: Collection[str]) -> dict[str, set[str]]:
    """Agent -> its asks that wait by its own record, for the agents in `here`; {} when it cannot be read."""
    try:
        got = await client.asks_waiting()
    except Exception as exc:  # noqa: BLE001 — not known: an ask counts for its 24 h
        log.debug("ask state records not read: %s", type(exc).__name__)
        return {}
    return {agent: set(open_) for agent, open_ in got.items() if agent in here}


def _own_waiting(uid: str) -> set[str]:
    """This session's own open asks: those to a human, and its questions to the 👑 (asks.waiting leaves them out)."""
    return {a[0] for a in (*asks.waiting(uid), *asks.questions_open(uid))}


def _may_wait(p: Post, nats: str, waits: Collection[str] | None, now_ms: int) -> bool:
    return now_ms - _at(p) < asks.APPROVAL_SEC * 1000 if waits is None else nats in waits


def _waits(row: Mapping[str, Any], thread: Sequence[Post], who: Callable[[Post], str], me: str) -> bool:
    """Whether the task waits on purpose (RT-6.19 step 2): its assignee's last status word is WAITING, or,
    where the turn is not the assignee's (blocked, review, nobody assigned), the last one since by the
    task's author or the crown holder `me` is: the coordinator itself waits, say for CI before a merge."""
    agent = row.get("agent")
    said = [(who(p), p.kind) for p in sorted(thread, key=_at) if a2a.status(p.kind)]
    last = _last_by(said, agent)
    if last >= 0 and said[last][1] == "WAITING":
        return True
    if agent and row.get("status") not in ("blocked", "review"):
        return False
    return _last_waits(said[last + 1:], (row.get("by"), me))


def _last_by(said: Sequence[tuple[str, str | None]], agent: Any) -> int:
    """The index of the assignee's last status word in `said`, -1 for none (or no assignee)."""
    return max((n for n, (author, _) in enumerate(said) if agent and author == agent), default=-1)


def _last_waits(said: Sequence[tuple[str, str | None]], whose: tuple[Any, str]) -> bool:
    """Whether the last status word by one of `whose` (the task's author, the crown holder) is WAITING."""
    since = [word for author, word in said if author and author in whose]
    return bool(since) and since[-1] == "WAITING"


def items(posts: Sequence[Post], names: Mapping[str, str], classes: list[str],
          rows: Sequence[Mapping[str, Any]], agents: Mapping[str, str], now_ms: int,
          trusted: Collection[str] = (), me: str = "",
          foreign: Collection[str] = (), unapproved: Collection[tuple[str, ...]] = (),
          over_nats: bool = False, held: Mapping[str, bool] = tasks.NO_HELD) -> list[dict[str, Any]]:
    """The open items, longest quiet first: {what, id, title, next, last, at}; `held`: tasks.open_asks.
    An ask still within its 24 h by `me` (the crown holder) or by an agent in
    `agents` (_agents) is marked reminded: that agent's server reminds the human
    (remind.py), so it is listed but wakes nobody (RT-6.19 step 2). So is a
    task whose assignee has such an ask open: it waits on that human."""
    live = [p for p in posts if not p.type and not p.delete_at]
    by_thread: dict[str, list[Post]] = {}
    for p in live:
        by_thread.setdefault(p.thread, []).append(p)

    def who(p: Post) -> str:
        name = names.get(p.user_id, "")
        return agents.get(name.lower(), name)

    out: list[dict[str, Any]] = []
    on_human: dict[str, dict[str, Any]] = {}  # agent → its reminded ask
    by_id = {p.id: p for p in live}
    for a in tasks.actionable(tasks.open_asks(live, names, trusted, foreign, unapproved, held), by_id, agents,
                              me, now_ms, over_nats):
        post = by_id.get(a["ask"])
        asked = _at(post) if post else 0
        at, last = _last(by_thread.get((post.root_id if post else "") or a["ask"], []), names)
        by = a.get("by", "")
        reminded = bool(by) and (by == me or by in agents)
        if asked and now_ms - asked >= asks.APPROVAL_SEC * 1000:
            what, nxt = "ask expired", f"{by or '–'}: resolve it, open a new ask"
        elif a.get("question"):
            # RT-6.25 step 7: a question to the 👑 wakes it; its human is
            # asked by the asking agent's server once the wait is over.
            what, nxt = "question", f"{a.get('human', '–')} ({a2a.symbol(Mark.CROWN)}: answer it, or ask the human)"
            reminded = False
        elif reminded:
            what, nxt = "ask", f"{a.get('human', '–')} (human; reminded automatically)"
        else:
            what, nxt = "ask", f"{a.get('human', '–')} (human; {by or 'its agent'} left: not reminded)"
        item = {"what": what, "id": a["ask"], "title": a.get("need", ""),
                "next": nxt, "last": last, "at": at}
        if what == "ask" and reminded:
            item["reminded"] = True
            on_human.setdefault(by, a)
        out.append(item)

    for r in rows:
        status = r.get("status", "open")
        if status not in OPEN:
            continue
        thread = by_thread.get(r["task"], [])
        agent = r.get("agent")
        if _waits(r, thread, who, me):
            continue
        nxt = {"open": agent or "nobody: assign it", "active": agent,
               "blocked": r.get("by"), "review": r.get("by")}[status] or "–"
        at, last = _last(thread, names)
        item = {"what": f"task {status}", "id": r["task"], "title": r.get("title", ""),
                "next": nxt, "last": last, "at": at}
        if agent and (waits := on_human.get(agent)):
            # Its assignee waits on a human's answer, reminded by its server.
            item["next"] = f"{waits.get('human', '–')} (ask {waits['ask']} of {agent}; reminded automatically)"
            item["reminded"] = True
        out.append(item)

    cls = {p.id: c for p, c in zip(posts, classes, strict=True)}
    for p in sorted(live, key=_at):
        pid = p.id
        kind = p.kind
        if (cls.get(pid, gate.OTHER) == gate.OTHER or now_ms - _at(p) > ADDRESSED_KEEP_SEC * 1000
                or kind in (a2a.ASK, a2a.PERMISSION, *a2a.SERVER_OWN)
                or (kind in ("TASK", "DELEGATE") and not p.root_id)
                or (cls[pid] in gate.AGENTS and p.intent == a2a.FYI)):
            continue
        thread = by_thread.get(p.root_id or pid, [])
        for agent in _addressed(p.message, agents, who(p)):
            if any(who(q) == agent and _at(q) > _at(p) for q in thread):
                continue
            out.append({"what": "post", "id": pid, "title": tasks.title(p.message),
                        "next": agent, "last": f"{who(p)} {_hhmm(_at(p))}", "at": _at(p)})
            break
    return sorted(out, key=lambda i: i["at"])


def digest(found: Sequence[Mapping[str, Any]], quiet_ms: int, now: float,
           guests: Sequence[str] = ()) -> str:
    """The stall event's text: one line per item, capped. `guests`: the mandated
    guest channels among them; their items are marked `~channel`."""
    since = f" since {_hhmm(quiet_ms)}" if quiet_ms else ""
    quiet = round((now - quiet_ms / 1000) / 60) if quiet_ms else 0
    # The crown holder's own posts are no activity (its nudges would restart
    # the quiet period), so the text says whose posts it counts.
    head = (f"Stall: no post or answer by another agent or a trusted human{since} ({quiet} min; "
            f"your own posts do not count), no agent working, {len(found)} open:"
            ) if quiet_ms else f"Stall: {len(found)} open, nobody working:"
    if guests:  # the quiet times differ per channel: none in the head
        head = (f"Stall: {len(found)} open, items marked ~channel are in the guest channels of "
                f"your mandate ({', '.join('~' + g for g in guests)}), the others in your home:")
    lines = [head]
    for i in found[:MAX_ITEMS]:
        t = str(i.get("title") or "")
        title = f' "{t[:TITLE - 1] + "…" if len(t) > TITLE else t}"' if t else ""
        where = f"~{i['channel']}: " if i.get("channel") else ""
        lines.append(f"- {where}{i['what']} {i['id']}{title} · next: {i['next']} · last: {i['last'] or '–'}"[:LINE])
    if len(found) > MAX_ITEMS:
        lines.append(f"- … and {len(found) - MAX_ITEMS} more (coordinator(\"tasks\"))")
    lines.append("Per item nudge exactly one addressee in its thread (coordinator.md), "
                 "in the channel the item is from; if the wait is fine, do nothing."
                 if guests else
                 "Per item nudge exactly one addressee in its thread (coordinator.md); "
                 "if the wait is fine, do nothing.")
    text = "\n".join(lines)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


# --- the state ---------------------------------------------------------------------

_KEYS = ("QUIET", "WAKES", "NEXT", "LIST", "SEEN", "FROM")


def _path(uid: str) -> Path:
    return session_file.state_dir() / f"stall-{session_file.state_key(uid)}.env"


def _raw(uid: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in _path(uid).read_text().splitlines():
            k, _, v = line.partition("=")
            if k.partition("@")[0] in _KEYS and v.replace(".", "", 1).isdigit():
                out[k] = v
    except OSError:
        pass
    return out


def _read(uid: str, chan: str = "") -> dict[str, float]:
    """The saved state of the home, or of the mandated guest channel `chan`
    (its keys carry `@<channel id>`: one file per bot, as before)."""
    raw, sfx = _raw(uid), f"@{chan}" if chan else ""
    return {k: float(raw.get(k + sfx, 0.0)) for k in _KEYS}


def _save(uid: str, chan: str = "", **values: float) -> None:
    """Write these keys of the home, or of the guest channel `chan`; the others stay. FROM is the
    home's alone: a guest inherits it (a fresh crown, RT-6.19 step 4)."""
    sfx = f"@{chan}" if chan else ""
    _write(uid, _raw(uid) | {k + sfx: str(v) if isinstance(v, int) else f"{v:.3f}" for k, v in values.items()})


def _write(uid: str, raw: dict[str, str]) -> None:
    try:
        session_file.write_private(_path(uid), "".join(f"{k}={v}\n" for k, v in sorted(raw.items())))
    except OSError as exc:
        log.debug("stall state not saved: %s", exc)


def _forget(uid: str, keep: Collection[str]) -> None:
    """Drop the saved state of guest channels no longer mandated (RT-6.19 step 6)."""
    raw = _raw(uid)
    kept = {k: v for k, v in raw.items() if "@" not in k or k.partition("@")[2] in keep}
    if kept != raw:
        _write(uid, kept)


def crowned(uid: str, now: float | None = None) -> None:
    """The server just took the crown (or restarted with it): the previous
    holder's backoff is not on the bus, so the first wake comes not before
    CB_STALL_SEC from now (FROM)."""
    _save(uid, FROM=(now or time.time()) + stall_sec())


def _list_key(found: Sequence[Mapping[str, Any]]) -> int:
    """The open items that need an agent, by what and id, as one number: whether the list is still the
    last wake's (#666). A reminded item wakes nobody, so it does not change the list."""
    return zlib.crc32("\n".join(sorted(f"{i['what']} {i['id']}" for i in found if not i.get("reminded"))).encode())


def _due(st: Mapping[str, float], key: int, quiet: int) -> tuple[int, float]:
    """(wakes so far, epoch of the next one) in the backoff (RT-6.19 step 4). Activity since the last wake
    (SEEN) starts it over only with another list than that wake's (LIST); over the same list it moves the
    next wake to CB_STALL_SEC after it at least. Judged anew at each look and not saved, so an item that
    comes and goes between two wakes leaves the backoff as it was."""
    wakes, soonest = int(st["WAKES"]), quiet / 1000 + stall_sec()
    if wakes and (key == st["LIST"] or quiet <= st["SEEN"]):
        return wakes, max(st["NEXT"], soonest)
    return 0, soonest


# --- the check -----------------------------------------------------------------------

class _Look:
    """What one channel shows at a check: its open items and its place in
    the quiet period (RT-6.19 steps 2 to 4)."""

    def __init__(self, uid: str, chan: str, name: str, found: list[dict[str, Any]],
                 quiet: int, wakes: int, nxt: float) -> None:
        self.uid, self.chan, self.name, self.found = uid, chan, name, found
        self.quiet, self.wakes, self.nxt = quiet, wakes, nxt

    def save(self) -> None:
        """No wake at this look: what the last one left stays."""
        _save(self.uid, self.chan, QUIET=self.quiet)

    def woke(self, now: float) -> float:
        """The agent is woken for this channel: the gap until the next wake."""
        self.wakes += 1
        gap = backoff(self.wakes)
        _save(self.uid, self.chan, QUIET=self.quiet, WAKES=self.wakes, NEXT=now + gap,
              LIST=_list_key(self.found), SEEN=self.quiet)
        return gap


async def _look(client: ChatPort, uid: str, now: float, chan: str = "", name: str = "",
                frm: float = 0.0) -> _Look | None:
    """One channel: the home (`chan` empty) or a guest where this coordinator's
    mandate stands (step 6). None for a guest whose home has a reachable coordinator of
    its own: that one looks first, this one only steps in when it is gone."""
    if chan and lease.guest_crown(name):
        return None
    now_ms = int(now * 1000)
    roster = lease.guest_roster(name) if chan else await lease.roster(client)
    st = _read(uid, chan)
    posts = await (client.posts_after(tasks.since_ms(now), channel_id=chan) if chan
                   else client.posts_after(tasks.since_ms(now)))
    from . import foreignview  # late: it reads the inbox's judgement

    posts = await foreignview.shown(client, posts, uid)  # RT-6.63 step 5: a held stranger's post is no item
    reactors = {r.user_id for p in posts for r in p.reactions}
    names = await client.usernames(({p.user_id for p in posts} | reactors | {uid}) - {""})
    # After a restart the read holds the bridge's copies in place of the posts the session no longer has: each
    # counts as its agent's original, once, in the original's thread (#1851).
    bots = tasks.copiers(posts, names, await lease.bot_agents(client, posts))
    copied, posts = tasks.originals(posts, bots), tasks.one_thread(posts, bots)
    classes = await gate.author_classes(client, posts)
    # The crown holder's own posts (its nudges) and own `working` (its wake
    # turn) start no quiet period: only someone else's activity does.
    quiet, own = quiet_since(posts, classes, uid, bots)
    trusted = await client.trusted_humans()
    unapproved = await client.unapproved(posts)  # RT-6.42: a not_approver answer answers nothing
    # RT-6.19 step 2 (0.71.33): a human's answer on an ask is activity like
    # their post: the task it shielded gets CB_STALL_SEC before it is due.
    quiet = max(quiet, answered_since(posts, names, trusted, now_ms, unapproved))
    if any(_busy(r) and _name(r) not in (uid, names.get(uid)) for r in roster):
        quiet = now_ms
    untrusted: set[str] = set()
    gated = await gate.active(client)  # in doubt on (ADR-016), not "trusted resolved"
    if gated:
        untrusted = {p.id for p, c in zip(posts, classes, strict=True)
                     if c in (gate.OTHER, gate.FOREIGN) and not p.root_id}
    rows = tasks.build(posts, names, now_ms=now_ms, untrusted=untrusted,
                       coordinators=tasks.coordinators(roster),
                       bots=bots)
    # From here on a copy's author goes by its agent's NATS name, and a copied ask that may wait is its original.
    names = {**names, **bots, **dict(zip(bots.values(), bots.values(), strict=True))}
    posts = tasks.as_originals(posts, await _asks_back(client, uid, posts, copied, bots, roster, chan, now_ms), bots)
    # A foreign agent's ✅ keeps an ask open (RT-6.11, ADR-001).
    foreign = await owners.foreign(client, tasks.ask_closers(posts)) if gated else {}
    found = items(posts, names, classes, rows, _agents(roster), now_ms, trusted,
                  me=names.get(uid, ""), foreign=set(foreign), unapproved=unapproved,
                  over_nats=await lease.channel_over_nats(client, chan),
                  held={**await client.held_by_askers(posts), **asks.held_asks(uid)})
    if chan:
        for i in found:
            i["channel"] = name
    _name_originals(found, copied)
    if not quiet:  # nothing that counts in the window: the saved start, else the oldest open item
        quiet = int(st["QUIET"]) or min((i["at"] for i in found if i["at"]), default=now_ms)
    quiet = max(quiet, int(st["QUIET"]))
    wakes, nxt = _due(st, _list_key(found), quiet)
    # Own posts and a fresh crown only push the next wake out; the backoff goes on.
    nxt = max(nxt, own / 1000 + stall_sec() if own else 0.0, frm)
    return _Look(uid, chan, name, found, quiet, wakes, nxt)


async def check(client: ChatPort, uid: str, now: float | None = None) -> float | None:
    """One look while holding the crown: wake the agent when the bus stalls,
    in the home or in a guest channel where its mandate stands (RT-6.26 step 9).
    Seconds until the next wake could be due; None to look at the next tick.
    Times in the state are whole: QUIET in ms as Mattermost gives them. One
    event for all channels that are due; each keeps its own quiet period."""
    now = now or time.time()
    frm = _read(uid)["FROM"]
    looks = [lk for lk in [await _look(client, uid, now, frm=frm)] if lk is not None]
    try:
        guests, unsure = await mandate.held(client, now)
        # Only a guest whose mandate is known to be gone loses its state: one
        # not judged this time (a failed read) keeps it (RT-6.19 step 6).
        _forget(uid, {g["id"] for g in guests} | unsure)
    except Exception as exc:  # noqa: BLE001 — the home alone, nothing forgotten
        log.info("stall: mandated guests not read: %s", exc)
        guests = []
    for g in guests:
        try:
            if (lk := await _look(client, uid, now, g["id"], g["name"], frm)) is not None:
                looks.append(lk)
        except Exception as exc:  # noqa: BLE001 — that guest is left out, its state kept
            log.info("stall: ~%s not read: %s", g["name"], exc)
    waits: list[float] = []
    due: list[_Look] = []
    for lk in looks:
        if all(i.get("reminded") for i in lk.found):
            # RT-6.19 step 2: nothing open, or only asks their agents' servers
            # remind and tasks whose assignee waits on such an ask: the human
            # is nudged already, a wake would find nothing to do. The quiet period and backoff are kept, so a later item that
            # needs an agent wakes as if these had not been there.
            lk.save()
        elif lk.nxt > now:
            lk.save()
            waits.append(lk.nxt - now)
        else:
            due.append(lk)
    if not due:
        return min(waits, default=None)
    text = digest([i for lk in due for i in lk.found], min(lk.quiet for lk in due), now,
                  [lk.name for lk in due if lk.chan])
    if not waiting() and (sink is None or not sink(text)):
        return None  # nobody to wake yet: look again at the next tick
    return min(waits + [lk.woke(now) for lk in due])


async def watch(client: ChatPort) -> float | None:
    """The heartbeat's watch (lease.heartbeat): the own asks' reminders, a
    day's overhead stats (RT-6.9), and with the crown the stall check. Seconds until one of them is due next;
    never raises."""
    try:
        uid = await lease._user_id(client)
    except Exception as exc:  # noqa: BLE001
        log.debug("watch: %s", exc)
        return None
    global _held
    try:
        await lease.home_id(client)  # crown_held compares with it: this home's crown only (#258)
    except Exception as exc:  # noqa: BLE001 — the crown as last resolved
        log.debug("watch: home not resolved: %s", exc)
    held = lease.crown_held(uid)
    if held and not _held:
        crowned(uid)
    _held = held
    waits: list[float] = []
    # RT-6.26 step 1: the home's pinned posts read again for a mandate; RT-6.31
    # step 2: the home's debug record read again; RT-6.9 step 2: a day's STATS part;
    # RT-6.6 step 7: the holder's header once the mode or the mandate changed.
    for name, step in (("lapsed asks", asklapse.tick), ("reminders", remind.tick), ("mandate", mandate.tick),
                       ("header", lease.header_tick), ("debug", debug.tick),
                       ("stats", stats.tick), ("stall", check)):
        if step is check and not held:
            continue
        try:
            got = await step(client, uid)
        except Exception as exc:  # noqa: BLE001 — try again at the next tick
            log.debug("%s: %s", name, exc)
            continue
        if got is not None:
            waits.append(got)
    return min(waits, default=None)
