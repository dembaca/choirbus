"""The coordinator notices a stall (RT-6.19 in docs/arc42/06-runtime-view.md).

A quiet bus wakes nobody, so a coordinator that only runs when woken never
sees work stall. The MCP server of the agent wearing the 👑 looks for it in its
heartbeat (lease.heartbeat, watch()): no model, no tokens while it is quiet.

A **stall** is something open — a task in open / active / blocked / review
(tasks.build, also the rows coordinator("tasks") names in `gone_tasks`, not one
that waits on purpose: who is next said WAITING, the coordinator as well, _waits), an ask_human ask without its answer, or a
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
import re
import time
import zlib
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

from . import a2a, asklapse, asks, debug, gate, history_cache, lease, mandate, owners, pattern, remind, session_file, stats, tasks
from .model import Mark, Post

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

KIND = "stall"
OPEN = ("open", "active", "blocked", "review")
ADDRESSED_KEEP_SEC = 86400
# A person's item the watch never reminded rests only this long after its last activity (RT-6.62 step 9): a weekend
# with every host off, or an agent at work for a day, would let the one day pass unreminded. Capped, since after a
# restart old 👀 are missing where the bridge's history does not name them (RT-6.42 step 11, #1841):
# uncapped, every 👀-only post of the read's 14 days would get a reminder.
NEVER_REMINDED_KEEP_SEC = 3 * 86400
MAX_ITEMS = 8
NOBODY_TOOK = "nobody: assign it"  # items' `next` for an open task nobody took
LINE = 200
TITLE = 60
MAX_TEXT = 2000
RETRY_SEC = 120.0  # #1861: after a failed history read the next look comes this soon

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
    """The thread's last activity: its newest post, a post of the watch (a2a.of_watch, also a bridge's copy) not
    counted, so the watch's own reminders do not keep an item awake (RT-6.62 step 9); other system posts count."""
    said = [p for p in thread if not a2a.of_watch(p)]
    if not said:
        return 0, ""
    p = max(said, key=_at)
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
          over_nats: bool = False, held: Mapping[str, bool] = tasks.NO_HELD,
          keep_sec: int = ADDRESSED_KEEP_SEC) -> list[dict[str, Any]]:
    """The open items, longest quiet first: {what, id, title, next, last, at}; `held`: tasks.open_asks; a post
    naming an agent for `keep_sec` (the watch's: NEVER_REMINDED_KEEP_SEC, `_adhoc_items` cuts it).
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
        nxt = {"open": agent or NOBODY_TOOK, "active": agent,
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
        if (cls.get(pid, gate.OTHER) == gate.OTHER or now_ms - _at(p) > keep_sec * 1000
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
    lines = [head, *_item_lines(found)]
    lines.append("Per item nudge exactly one addressee in its thread (coordinator.md), "
                 "in the channel the item is from; if the wait is fine, do nothing."
                 if guests else
                 "Per item nudge exactly one addressee in its thread (coordinator.md); "
                 "if the wait is fine, do nothing.")
    text = "\n".join(lines)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


def _item_lines(found: Sequence[Mapping[str, Any]]) -> list[str]:
    """One line per open item, capped at MAX_ITEMS (the digest's and the handover's)."""
    lines = []
    for i in found[:MAX_ITEMS]:
        t = str(i.get("title") or "")
        title = f' "{t[:TITLE - 1] + "…" if len(t) > TITLE else t}"' if t else ""
        where = f"~{i['channel']}: " if i.get("channel") else ""
        lines.append(f"- {where}{i['what']} {i['id']}{title} · next: {i['next']} · last: {i['last'] or '–'}"[:LINE])
    if len(found) > MAX_ITEMS:
        lines.append(f"- … and {len(found) - MAX_ITEMS} more (coordinator(\"tasks\"))")
    return lines


# The holder's last post when its home's pattern becomes `ad-hoc` (RT-6.62 step 6).
NO_CROWN_HANDOVER = "HANDOVER to nobody: this home has no coordinator now (its pattern is ad-hoc, RT-6.62)"


def handover_text(found: Sequence[Mapping[str, Any]] | None) -> str:
    """The holder's stall digest as a `HANDOVER` to nobody (RT-6.62 step 6): what is open, with who is next;
    `found` None: the open items could not be read."""
    if found is None:
        return f"{NO_CROWN_HANDOVER}; the open items could not be read (coordinator(\"tasks\"))."
    head = f"{NO_CROWN_HANDOVER}; {len(found)} open:" if found else f"{NO_CROWN_HANDOVER}; nothing open."
    text = "\n".join([head, *(_unmentioned(line) for line in _item_lines(found))])
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 1] + "…"


# An @ before a name or @channel/@here/@all: the HANDOVER to nobody names whom it names as plain words, as the
# tools' posts do (server._unmention), so a title quoted in it wakes and notifies nobody.
_AT = re.compile(r"@(?=[\w.-])")


def _unmentioned(line: str) -> str:
    return _AT.sub("", line)


async def handover(client: ChatPort, uid: str, now: float | None = None) -> str:
    """The text of the holder's `HANDOVER` to nobody (RT-6.62 step 6): the home's open items as the stall check
    finds them (`_look`), whether a wake is due or not; nothing of the stall state is written. A read that fails
    still gives the text: the crown goes all the same."""
    try:
        look = await _look(client, uid, time.time() if now is None else now)
    except Exception as exc:  # noqa: BLE001 — said in the text
        log.info("stall: the open items for the HANDOVER to nobody not read: %s", exc)
        return handover_text(None)
    return handover_text(look.found if look is not None else [])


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


def _due(st: Mapping[str, float], key: int, quiet: int, keep: bool = False) -> tuple[int, float]:
    """(wakes so far, epoch of the next one) in the backoff (RT-6.19 step 4). Activity since the last wake
    (SEEN) starts it over only with another list than that wake's (LIST); over the same list it moves the
    next wake to CB_STALL_SEC after it at least. Judged anew at each look and not saved, so an item that
    comes and goes between two wakes leaves the backoff as it was."""
    wakes, soonest = int(st["WAKES"]), quiet / 1000 + stall_sec()
    # `keep`: a look on a failed history read (#1861) sees a smaller list, which says nothing about
    # a change: the backoff goes on from the saved wake.
    if wakes and (keep or key == st["LIST"] or quiet <= st["SEEN"]):
        return wakes, max(st["NEXT"], soonest)
    return 0, soonest


# --- the check -----------------------------------------------------------------------

class _Look:
    """What one channel shows at a check: its open items and its place in
    the quiet period (RT-6.19 steps 2 to 4); `posts` the posts it read."""

    def __init__(self, uid: str, chan: str, name: str, found: list[dict[str, Any]],
                 quiet: int, wakes: int, nxt: float, posts: Sequence[Post] = (), failed: str = "") -> None:
        self.uid, self.chan, self.name, self.found = uid, chan, name, found
        self.quiet, self.wakes, self.nxt, self.posts = quiet, wakes, nxt, posts
        # #1861: the history read failed (PARTIAL: judged on the range read; BLIND: not even the
        # newest page, nothing judged); the next look comes within RETRY_SEC
        self.failed = failed

    def save(self) -> None:
        """No wake at this look: what the last one left stays. After a failed history read not
        even the quiet period is written (#1861): the state stays exactly as the last whole read left it."""
        if not self.failed:
            _save(self.uid, self.chan, QUIET=self.quiet)

    def woke(self, now: float) -> float:
        """The agent is woken for this channel: the gap until the next wake."""
        self.wakes += 1
        gap = backoff(self.wakes)
        if self.failed:  # #1861: only the backoff moves on (never down); what the last whole read left stays
            self.wakes = max(self.wakes, int(_read(self.uid, self.chan)["WAKES"]) + 1)
            gap = backoff(self.wakes)
            _save(self.uid, self.chan, WAKES=self.wakes, NEXT=now + gap)
            return gap
        _save(self.uid, self.chan, QUIET=self.quiet, WAKES=self.wakes, NEXT=now + gap,
              LIST=_list_key(self.found), SEEN=self.quiet)
        return gap


Adjust = Callable[[list[dict[str, Any]], Sequence[Post], Mapping[str, str], int], list[dict[str, Any]]]


def _as_is(found: list[dict[str, Any]], posts: Sequence[Post], names: Mapping[str, str],
           now_ms: int) -> list[dict[str, Any]]:
    return found


async def _look(client: ChatPort, uid: str, now: float, chan: str = "", name: str = "",
                frm: float = 0.0, adjust: Adjust = _as_is, keep_sec: int = ADDRESSED_KEEP_SEC) -> _Look | None:
    """One channel: the home (`chan` empty) or a guest where this coordinator's
    mandate stands (step 6). None for a guest whose home has a reachable coordinator of
    its own: that one looks first, this one only steps in when it is gone. `adjust`: the
    watch's items in an `ad-hoc` home (RT-6.62 step 9, `_adhoc_items`, with its `keep_sec`), else the items as
    they are."""
    if chan and lease.guest_crown(name):
        return None
    now_ms = int(now * 1000)
    roster = lease.guest_roster(name) if chan else await lease.roster(client)
    st = _read(uid, chan)
    posts, reach = await history_cache.posts_with_reach(client, tasks.since_ms(now), chan or None)
    roots, failed = _in_reach(reach, posts)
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
    found = adjust(items(posts, names, classes, rows, _agents(roster), now_ms, trusted,
                         me=names.get(uid, ""), foreign=set(foreign), unapproved=unapproved,
                         over_nats=await lease.channel_over_nats(client, chan),
                         held={**await client.held_by_askers(posts), **asks.held_asks(uid)}, keep_sec=keep_sec),
                   posts, names, now_ms)
    found = _items_in_reach(found, posts, roots)
    if chan:
        for i in found:
            i["channel"] = name
    _name_originals(found, copied)
    if not quiet:  # nothing that counts in the window: the saved start, else the oldest open item
        quiet = int(st["QUIET"]) or min((i["at"] for i in found if i["at"]), default=now_ms)
    quiet = max(quiet, int(st["QUIET"]))
    wakes, nxt = _due(st, _list_key(found), quiet, keep=bool(failed))
    # Own posts and a fresh crown only push the next wake out; the backoff goes on.
    nxt = max(nxt, own / 1000 + stall_sec() if own else 0.0, frm)
    return _Look(uid, chan, name, found, quiet, wakes, nxt, posts, failed)


PARTIAL, BLIND = "partial", "blind"  # #1861: how a look's history read failed


def _in_reach(reach: Any, posts: Sequence[Post]) -> tuple[set[str] | None, str]:
    """#1861 (RT-6.19 step 2): after a failed history read (`reach`, this very read's) the roots of
    the threads that lie inside the range read (None after a read that did not fail), and PARTIAL,
    or BLIND when not even the newest page was read ("" for a read that did not fail)."""
    if reach is None or not getattr(reach, "partial", False):
        return None, ""
    roots = {p.id for p in posts if not p.root_id and p.create_at >= reach.back_to_ms}
    return roots, BLIND if getattr(reach, "newest_failed", False) else PARTIAL


def _items_in_reach(found: list[dict[str, Any]], posts: Sequence[Post],
                    roots: set[str] | None) -> list[dict[str, Any]]:
    """#1861: after a failed history read only the items whose thread's root lies inside the range
    read; a thread whose root is older or missing is not judged at all (no guess). The quiet time
    is the whole read's: only the items are cut."""
    if roots is None:
        return found
    thread_of = {p.id: p.root_id or p.id for p in posts}
    return [i for i in found if thread_of.get(i["id"], i["id"]) in roots]


def _read_whole(looks: list[_Look]) -> tuple[list[_Look], list[float]]:
    """#1861: the looks to judge, and a wait of RETRY_SEC after a failed history read. A look that
    read not even the newest page wakes nobody and saves nothing; it is read again soon."""
    return [lk for lk in looks if lk.failed != BLIND], [RETRY_SEC] if any(lk.failed for lk in looks) else []


async def check(client: ChatPort, uid: str, now: float | None = None) -> float | None:
    """One look while holding the crown: wake the agent when the bus stalls,
    in the home or in a guest channel where its mandate stands (RT-6.26 step 9).
    Seconds until the next wake could be due; None to look at the next tick.
    Times in the state are whole: QUIET in ms as Mattermost gives them. One
    event for all channels that are due; each keeps its own quiet period."""
    now = now or time.time()
    await term_notice(client)  # "Designated Reviewers: Yes" ends with its record (RT-6.70 step 8)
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
    looks, waits = _read_whole(looks)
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


# --- the watch of an `ad-hoc` home (RT-6.62 step 9, ADR-026 point 5, #807) ------------------

_watching = False  # whether this server watched at its last heartbeat


def watches() -> bool:
    """This server is the watch of its home: `ad-hoc` counts here and its agent is the first of the home owner's
    agents in the open call's order whose presence says `ad-hoc` (opencall.watch, the server that answers a call
    nobody took). Never while `coordinator` counts, also in doubt."""
    from . import opencall  # here: opencall imports lease

    me = lease.own_name()
    return bool(me) and lease._no_crown_now() and opencall.watch() == me


def _stall_step(uid: str, held: bool) -> Callable[..., Any] | None:
    """The heartbeat's stall step: the crown's check while holding it, the watch's in an `ad-hoc` home where this
    server watches (`watches`), else none. Like a new crown, a new watch allows no reminder for CB_STALL_SEC
    (FROM): the previous watch's backoff is not on the bus."""
    global _watching
    watching = not held and watches()
    if watching and not _watching:
        crowned(uid)
        _save(uid, WAKES=0)  # the crown's backoff, if it held: the watch's is per item, in the home
    _watching = watching
    return check if held else watch_check if watching else None


def _untaken(p: Post, by_thread: Mapping[str, Sequence[Post]], client: ChatPort | None = None) -> bool:
    """A person's root post that is an open call (opencall.is_call), trusted by an agent of the order, and that no
    counted agent (opencall.counted) marked 👀 or answered in its thread (`_answers`): live, backfilled or
    `replayed` alike, since the watch reads the home's posts, not what the open call followed."""
    from . import opencall  # here: opencall imports lease

    author, seen = p.user_id, a2a.receipt_reaction(Mark.SEEN)
    if (not author.startswith(lease.PERSON) or p.kind in ("TASK", "DELEGATE") or not opencall.is_call(p)
            or not opencall.trusted_by_any(author)):
        return False
    thread = by_thread.get(p.id, ())
    return not any(r.emoji_name == seen and opencall.counted(r.user_id, author) for r in p.reactions) and not any(
        q.id != p.id and _answers(q, author, client, thread) for q in thread)


def _answers(q: Post, author: str, client: ChatPort | None, thread: Sequence[Post]) -> bool:
    """Whether a reply takes a person's call for the watch: one by a counted agent, a bridge's copy by the post it
    mirrors (foreignview.original); in doubt taken: a copy whose original this session does not know (it started
    later), an agent's reply whose login record is not (or no longer) usable. A system post, a person's and a
    Mattermost account's take nothing, nor a post of the watch (a2a.of_watch: its reminder, the "No agent…" line),
    also as a bridge's copy whose original is not known."""
    from . import foreignview, natsbus, opencall  # late: foreignview reads the inbox; opencall imports lease

    if a2a.of_watch(q):
        return False
    counts, got = foreignview.for_watch(client, q, thread) if client is not None else (True, q)
    if not counts:
        return False  # a copy counts only when its origin is proven
    if got is None:
        return True
    if a2a.system(got) or not natsbus.is_nats_user(got.user_id):
        return False
    return lease.agent_circle(got.user_id) is None or opencall.counted(got.user_id, author)


def _ended_by_author(p: Post, by_thread: Mapping[str, Sequence[Post]]) -> bool:
    """The item's author ended it (RT-6.62 step 9): their ✅ on it, or for a person's post (not a `TASK`, which
    ends by DONE or CANCEL: a follow-up "part 2: …" is common) a later reply of theirs in its thread ("done,
    thanks"); an agent's reply ends none of its items (its ask's progress line). A system post of the author's
    server ends nothing."""
    done = a2a.done_reaction()
    if any(r.user_id == p.user_id and r.emoji_name == done for r in p.reactions):
        return True
    return p.user_id.startswith(lease.PERSON) and p.kind not in ("TASK", "DELEGATE") and any(
        q.id != p.id and q.user_id == p.user_id and _at(q) > _at(p) and not a2a.system(q)
        for q in by_thread.get(p.thread, ()))


def _addressed_done(i: Mapping[str, Any], by_id: Mapping[str, Post]) -> bool:
    """RT-6.19 step 2's post naming an agent, which the watch leaves out: an agent's (only its `TASK`s are the
    watch's, as task items), or a person's once the agent it names marked it 👀."""
    p = by_id.get(i["id"]) if i["what"] == "post" else None
    if p is None:
        return False
    seen = a2a.receipt_reaction(Mark.SEEN)
    return not p.user_id.startswith(lease.PERSON) or any(
        r.user_id == i["next"] and r.emoji_name == seen for r in p.reactions)


def _adhoc_items(found: list[dict[str, Any]], posts: Sequence[Post], names: Mapping[str, str],
                 now_ms: int, client: ChatPort | None = None) -> list[dict[str, Any]]:
    """The watch's items (RT-6.62 step 9): RT-6.19 step 2's, an open task nobody took naming its author as next,
    and every trusted person's open call nobody took, its author next; each with its thread. An item is the
    watch's for one day from the last activity in its thread (`_last`), a person's never reminded for three
    (`_awake`), then it rests until something new is written there; `coordinator("tasks")` still
    lists it, or names it in `gone_tasks` where its agent is off the roster, if the window that call
    reads holds its thread (RT-6.14 step 3)."""
    by_id = {p.id: p for p in posts}
    had = _reminders(client, posts) if client is not None else {}
    by_thread: dict[str, list[Post]] = {}
    for p in posts:
        by_thread.setdefault(p.thread, []).append(p)

    def author(pid: str) -> str:
        uid = by_id[pid].user_id if pid in by_id else ""
        return names.get(uid) or uid or "–"

    calls = _calls(posts, by_thread, author, now_ms, client)
    found = [i for i in found if not _addressed_done(i, by_id)]
    awake = [i for i in [*found, *calls] if _awake(i, by_id.get(i["id"]), had, now_ms)]
    out = sorted([i for i in awake if i["id"] not in by_id or not _ended_by_author(by_id[i["id"]], by_thread)],
                 key=lambda i: i["at"])
    for i in out:
        if i["next"] == NOBODY_TOOK:
            i["next"] = f"{author(i['id'])} (its author)"
        got = by_id.get(i["id"])
        i["root"] = (got.root_id if got is not None else "") or i["id"]
    return out


def _calls(posts: Sequence[Post], by_thread: Mapping[str, Sequence[Post]], author: Callable[[str], str],
           now_ms: int, client: ChatPort | None) -> list[dict[str, Any]]:
    """The watch's open calls nobody took (`_untaken`) of the last NEVER_REMINDED_KEEP_SEC, their author next."""
    return [{"what": "post", "id": p.id, "title": tasks.title(p.message), "next": f"{author(p.id)} (its author)",
             "last": f"{author(p.id)} {_hhmm(_at(p))}", "at": _at(p)}
            for p in posts if now_ms - _at(p) <= NEVER_REMINDED_KEEP_SEC * 1000 and _untaken(p, by_thread, client)]


def _awake(i: Mapping[str, Any], p: Post | None, had: Mapping[str, tuple[int, int]], now_ms: int) -> bool:
    """Whether an item is still the watch's (RT-6.62 step 9): one day from its last activity, three for a
    person's item (post or `TASK`) the watch never reminded (NEVER_REMINDED_KEEP_SEC)."""
    never = p is not None and p.user_id.startswith(lease.PERSON) and not had.get(i["id"], (0, 0))[0]
    return not i["at"] or now_ms - i["at"] <= (NEVER_REMINDED_KEEP_SEC if never else ADDRESSED_KEEP_SEC) * 1000


def _watch_mark(item: Mapping[str, Any], n: int) -> str:
    """What names a reminder's item and number (ADR-026 point 5): the watch counts an item's reminders by them."""
    return f"{item['id']}#{n}"


def _marker(client: ChatPort, p: Post, posts: Sequence[Post], unplaced: bool = False) -> bool:
    """Whether a post's watch mark counts: anyone can write props, so only one by an agent of the home's owner
    (its login record), a bridge's copy by the NATS post it mirrors (foreignview.original); none by a person or
    by another owner's agent. A copy whose original is not known counts as `unplaced` says."""
    from . import foreignview, opencall  # late: foreignview reads the inbox's judgement; opencall imports lease

    counts, got = foreignview.for_watch(client, p, posts)
    if not counts:
        return False  # a copy counts only when its origin is proven
    if got is None:
        return unplaced
    if got.user_id.startswith(lease.PERSON):
        return False
    circle, owner = lease.agent_circle(got.user_id), opencall._home_owner()
    return bool(owner) and circle is not None and circle[0] == owner


MARK_DIGITS = 3  # a watch mark's number has at most this many digits (`_mark_number`)


def _mark_number(n: str) -> bool:
    """Whether `n` is a watch mark's number: ASCII decimal digits, at most MARK_DIGITS (anyone can write props; a
    superscript digit passes str.isdigit and fails int())."""
    return 0 < len(n) <= MARK_DIGITS and n.isascii() and n.isdecimal()


def _reminders(client: ChatPort, posts: Sequence[Post]) -> dict[str, tuple[int, int]]:
    """Item id -> (its reminders so far, ms of the last) by the watch marks standing in the home (props
    `<prefix>watch`, which a bridge's copy keeps): each item's backoff, the same on every server and across a
    change of the watch."""
    key, out = f"{a2a.user_prefix()}watch", dict[str, tuple[int, int]]()
    for p in posts:
        mark = p.props.get(key)
        item, _, n = mark.rpartition("#") if isinstance(mark, str) else ("", "", "")
        if not (item and _mark_number(n) and _marker(client, p, posts)):
            continue
        had, last = out.get(item, (0, 0))
        out[item] = (max(had, int(n)), max(last, _at(p)))
    return out


def _due_items(found: Sequence[dict[str, Any]], had: Mapping[str, tuple[int, int]],
               now: float) -> list[dict[str, Any]]:
    """The items whose own backoff (RT-6.19 step 4's, per item) makes a reminder due now: people's posts first,
    then those reminded least, the oldest first among equals; at most MAX_ITEMS."""
    def due(i: Mapping[str, Any]) -> bool:
        n, last = had.get(i["id"], (0, 0))
        return not n or last / 1000 + backoff(n) <= now

    got = [i for i in found if not i.get("reminded") and due(i)]
    got.sort(key=lambda i: (i["what"] != "post", had.get(i["id"], (0, 0))[0], i["at"]))
    return got[:MAX_ITEMS]


def watch_text(item: Mapping[str, Any], n: int) -> str:
    """A reminder of the watch: its item and who is next, mentions defused (no live `@`)."""
    return _unmentioned(f"{a2a.symbol(Mark.REMINDER)} Still open: {item['what']} · next: {item['next']} · "
                        f"last: {item['last'] or '–'} · reminder {n} (RT-6.62)")[:LINE]


_noticed: set[int] = set()  # the `until`s whose notice this server found standing or posted


def _what_ends(rec: pattern.Record) -> str:
    if rec.reviewers:
        return f"Pattern {rec.pattern} and designated reviewers of this home end" if rec.pattern == pattern.AD_HOC \
            else "Designated reviewers of this home end"
    return f"Pattern {rec.pattern} of this home ends"


def term_text(rec: pattern.Record) -> str:
    """The owner's notice before `until` (RT-6.62 step 11, RT-6.70 step 8): what ends (the pattern `ad-hoc`,
    the designated reviewers, or both), the date, who renews it where."""
    day = time.strftime("%Y-%m-%d", time.gmtime(rec.until))
    return _unmentioned(f"{a2a.symbol(Mark.REMINDER)} {_what_ends(rec)} {day} (UTC): "
                        f"{rec.by or 'its owner'} renews it in the console (RT-6.62)")[:LINE]


async def term_notice(client: ChatPort) -> None:
    """RT-6.62 step 11, #807: the watch posts one notice in the home when the `ad-hoc` record ends within 7 days
    (pattern.notice_due), at once for one that comes with less: a system post of kind reminder (fyi), no live
    `@`, no DM, waking no model. One per `until`: none where its mark (`<prefix>term`) stands in the home's
    posts, so neither a restart nor a second watch posts it twice; a mark counts by `_marker`, a bridge's copy
    whose original this session does not know included (else every restart posts it again). Never raises; a
    failed post is tried again."""
    rec = pattern.notice_due()
    if rec is None or rec.until in _noticed:
        return
    key, mark = f"{a2a.user_prefix()}term", str(rec.until)
    try:
        posts = await client.posts_after(tasks.since_ms())
        if not any(p.props.get(key) == mark and _marker(client, p, posts, unplaced=True) for p in posts):
            props = {**(a2a.props(kind=a2a.REMINDER) or {}), a2a.system_key(): True, key: mark}
            text = term_text(rec)
            stats.record("post", chars=len(text), w="other")
            await client.post(text, props=props)
        _noticed.add(rec.until)
    except Exception as exc:  # noqa: BLE001 — the next heartbeat tries again
        log.info("watch: the term notice not posted: %s", exc)


async def watch_check(client: ChatPort, uid: str, now: float | None = None) -> float | None:
    """RT-6.62 step 9: one look of the watch of an `ad-hoc` home. Once the home was quiet for CB_STALL_SEC (RT-6.19
    step 3), it posts one reminder in the thread of each item whose own backoff makes one due (`_due_items`: by
    the marks of its reminders standing in the home, `_reminders`), as a system reply of kind reminder (fyi): it
    wakes no model and grants nothing. A post that fails leaves its item due, so the next heartbeat tries again.
    Seconds until the next look could post; None to look at the next tick."""
    now = now or time.time()
    await term_notice(client)
    lk = await _look(client, uid, now, frm=_read(uid)["FROM"], keep_sec=NEVER_REMINDED_KEEP_SEC,
                     adjust=lambda found, posts, names, now_ms: _adhoc_items(found, posts, names, now_ms, client))
    if lk is None:
        return None
    if lk.failed:
        return RETRY_SEC  # #1861: no reminder judged on a failed history read; it is read again soon
    lk.save()  # the watch keeps no backoff of its own: each item's is in the home
    if lk.nxt > now:
        return lk.nxt - now
    had = _reminders(client, lk.posts)
    key = f"{a2a.user_prefix()}watch"
    try:
        for i in _due_items(lk.found, had, now):
            n = had.get(i["id"], (0, 0))[0] + 1
            props = {**(a2a.props(kind=a2a.REMINDER) or {}), a2a.system_key(): True, key: _watch_mark(i, n)}
            text = watch_text(i, n)
            stats.record("post", chars=len(text), w="other")
            await client.post(text, root_id=i["root"], props=props)
    except Exception as exc:  # noqa: BLE001 — the next heartbeat tries again; what went out stands
        log.info("watch: a reminder not posted: %s", exc)
        return None
    return float(stall_sec())


async def watch(client: ChatPort) -> float | None:
    """The heartbeat's watch (lease.heartbeat): the own asks' reminders, a
    day's overhead stats (RT-6.9), and with the crown the stall check, in an `ad-hoc` home
    the watch's instead where this server watches (RT-6.62 step 9). Seconds until one of them is due next;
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
    try:
        stalled = _stall_step(uid, held)
    except Exception as exc:  # noqa: BLE001 — the crown's check as before, no watch this tick
        log.debug("watch: the stall step not chosen: %s", exc)
        stalled = check if held else None
    waits: list[float] = []
    # RT-6.26 step 1: the home's pinned posts read again for a mandate; RT-6.31
    # step 2: the home's debug record read again; RT-6.9 step 2: a day's STATS part;
    # RT-6.6 step 7: the holder's header once the mode or the mandate changed.
    for name, step in (("lapsed asks", asklapse.tick), ("reminders", remind.tick), ("mandate", mandate.tick),
                       ("header", lease.header_tick), ("debug", debug.tick),
                       ("stats", stats.tick), ("stall", stalled)):
        if step is None:
            continue
        try:
            got = await step(client, uid)
        except Exception as exc:  # noqa: BLE001 — try again at the next tick
            log.debug("%s: %s", name, exc)
            continue
        if got is not None:
            waits.append(got)
    return min(waits, default=None)
