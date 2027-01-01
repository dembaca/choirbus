"""The work channel as tasks and agents, read from its posts (RT-6.14).

Pure functions over the work channel's posts: the coordinator gets the state of
the work in a few hundred characters instead of reading the channel, and
bystanders get other agents' status posts cut short. Nothing is stored; the
posts (and their props, a2a.py) are the record.
"""

from __future__ import annotations

import dataclasses
import re
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from . import a2a, asks, ids, mmjson, session_file
from .model import Mark, Post, Reaction, RosterEntry

_NONE: Mapping[str, str] = MappingProxyType({})

WINDOW_DAYS = 14
DONE_KEEP_MS = 24 * 3600 * 1000
# A task in hand stays listed while its thread is younger than this (RT-6.14 step 3): three days
# without a post of anyone there.
SILENT_MS = 3 * 24 * 3600 * 1000
TITLE = 90
LINE = 160
# Other agents' status posts: a bystander needs their first line at most.
COMPACT = frozenset({"IDLE", "BYE", "ACK", "PROGRESS", "ASSIGNMENTS"})
# What the assignee may say about its task; the task's author and the
# coordinator only close it.
_ASSIGNEE = frozenset({"ACK", "PROGRESS", "BLOCKED", "WAITING", "RESULT", "DONE", "NO"})
_CLOSERS = frozenset({"DONE", "CANCEL"})
# The words that claim a task (RT-6.14 step 3).
TAKES = frozenset({"ACK", "PROGRESS", "RESULT"})
# Before 0.46.0 the crown was only the 👑 the server put in front of an
# agent's text; an agent's post from before this cutover (2026-10-28T00:00Z)
# still closes a task with it (RT-6.14 step 3). Remove this, and its use in
# _crown, once the date is WINDOW_DAYS (14) behind us: no such post is read then.
LEGACY_CROWN_BEFORE_MS = 1_793_145_600_000

_ISSUE = re.compile(r"(?<![\w/&])#(\d+)\b")
_SPEC = re.compile(r"\bRT-\d+\.\d+\b|\b[A-Z][A-Z0-9]+-\d+\b(?!\.\d)")
_LEAD = re.compile(r"^[^\w@#]*(TASK|DELEGATE)\b[\s·:–`-]*")  # `TASK` too (RT-6.14 step 2)


_MENTION = re.compile(r"(?<![\w.-])@([a-z0-9][\w.-]*\w)", re.I)
# The bus's agent names known beside the forms (RT-6.6 step 5): the roster's usernames, NATS names
# and every name a row owns (the bridge's bot of it, its readable name), and the bridge's bot
# prefixes, as the last roster read over NATS found them (lease._rows, note_agents).
_known: frozenset[str] = frozenset()
_prefixes: frozenset[str] = frozenset()
# Each such name -> the agent's NATS name (its row's id), so a TASK to `@cb-…` or a readable name
# is taken by that agent's ACK, which carries its NATS name (RT-6.14 step 3).
_agent_of: dict[str, str] = {}
# The bridge's bot username of each agent, as the bridge's signed bot records give it
# (NatsPort.bridge_name) -> the agent's NATS name: the only authors whose copies count as the
# agent's posts (`_author`, #1307). Never the bare readable name or the NATS name itself: anyone
# allowed to make a Mattermost bot could take those.
_bot_agent: dict[str, str] = {}


def note_agents(names: Collection[str] | Mapping[str, str], prefixes: Collection[str] = (),
                bots: Mapping[str, str] | None = None) -> None:
    """Remember the agent names and bridge bot prefixes of the last roster read (lease._rows);
    a mapping also says whose each name is (name -> NATS name). `bots`: the bridge's bot
    username of each agent by the bridge's records -> its NATS name (`_bot_agent`)."""
    global _known, _prefixes, _agent_of, _bot_agent
    _known = frozenset(n.lower() for n in names if n)
    _prefixes = frozenset(p.lower() for p in prefixes if p)
    _agent_of = ({n.lower(): str(i).lower() for n, i in names.items() if n and i}
                 if isinstance(names, Mapping) else {})
    _bot_agent = {n.lower(): str(i).lower() for n, i in (bots or {}).items() if n and i}


def agent_of(name: str) -> str:
    """The NATS name of the agent `name` names, as the last roster read showed it; else `name`."""
    return _agent_of.get(name.lower(), name)


def is_agent_name(name: str) -> bool:
    """A name of the bus's agents (RT-6.6 step 5, #402): the registrar's prefix (arc42 §7.1), a
    NATS name or the bridge's bot of one by its form (natsbus.is_nats_user: it ends in the name's
    25 characters of base32), the bridge's bot prefix, or a name the roster showed. Lower case."""
    from .natsbus import is_nats_user  # natsbus pulls in the NATS client: only when asked

    return (name.startswith(session_file.agent_prefix().lower()) or name in _known
            or any(_bot_of(name, p) for p in _prefixes) or is_nats_user(name))


def _bot_of(name: str, prefix: str) -> bool:
    """`name` is a bot of the bridge's `prefix`: it needs no separator (2–32 characters), so
    `cb` would also start `@cbauer`; a bot name has one between prefix and rest (`cb-…`)."""
    rest = name[len(prefix):] if name.startswith(prefix) else ""
    sep = ("-", "_", ".")
    return bool(rest) and (prefix.endswith(sep) or (rest[0] in sep and len(rest) > 1))


def mentions(message: str) -> list[str]:
    """Agents a post @-mentions, each once, lower case (is_agent_name): any name of the bus's
    agents, not only the registrar's prefix, so a person's `@cb-…` or `@<readable name>` names an
    agent too (RT-6.6 step 5). Read as departed.mentioned does (no `a@agent-x.example`)."""
    out: list[str] = []
    for m in _MENTION.findall(a2a.visible(message or "")):
        name = m.rstrip(".").lower()
        if name not in out and is_agent_name(name):
            out.append(name)
    return out


def _no_roster() -> tuple[str, Mapping[str, str]] | None:
    return None


# This session's NATS name and every name of an agent awake in its home's roster now -> that
# agent's NATS name; None without a NATS roster. Set by lease.
live_roster: Callable[[], tuple[str, Mapping[str, str]] | None] = _no_roster


def names_another(message: str, author: str) -> bool:
    """The text @-mentions an agent that is awake now (live_roster; without one, one the last
    roster read showed, note_agents), other than its author `author` (an agent's user id), and
    does not name this agent. A name of an agent's form that no agent has is none."""
    names = mentions(message)
    if not names:
        return False  # most posts: no roster to build
    me, here = live_roster() or ("", {n: agent_of(n).lower() for n in _known})
    named = {here[n] for n in names if n in here}
    return me not in named and bool(named - {author.lower()})


def names_beside(message: str, author: str) -> bool:
    """The text @-mentions an agent, awake or not, other than its author `author` (an agent's user id): none
    of that one's names counts, readable, NATS or the bridge's bot of it."""
    names = mentions(message)
    if not names:
        return False
    here = (live_roster() or ("", {}))[1]
    return any(author.lower() not in (n, agent_of(n).lower(), here.get(n, ""), _bot_agent.get(n, "")) for n in names)


def person_mentions(message: str) -> list[str]:
    """The names a post @-mentions that are no agent's (`mentions` has those), each once, lower case: a
    person's username as the chat writes it. ADR-045 point 6 reads by them whom a root addressed."""
    out: list[str] = []
    for m in _MENTION.findall(a2a.visible(message or "")):
        name = m.rstrip(".").lower()
        if name not in out and not is_agent_name(name):
            out.append(name)
    return out


def since_ms(now: float | None = None) -> int:
    return int(((now or time.time()) - WINDOW_DAYS * 86400) * 1000)


def _when(ms: int) -> str:
    return time.strftime("%m-%d %H:%M", time.localtime(ms / 1000)) if ms else ""


def _first_line(message: str, limit: int) -> str:
    lines = (message or "").strip().splitlines()
    line = " ".join(lines[0].split()) if lines else ""
    if len(line) > limit or len(lines) > 1:
        return line[: limit - 1].rstrip() + "…"
    return line


def compact(message: str) -> str:
    """A bystander's view of a post: other agents' status posts cut to their
    first line (LINE characters), everything else as it is."""
    if a2a.word(message) in COMPACT:
        return _first_line(message, LINE)
    return message


def title(message: str) -> str:
    first = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    return _first_line(_LEAD.sub("", first), TITLE)


def _copy_of(p: Post, names: Mapping[str, str]) -> str:
    """The NATS name of the agent whose NATS post `p` is the bridge's copy of: a `mirrored` post
    whose author's username is that agent's bridge bot by the bridge's signed bot records
    (`_bot_agent`); else "". A bot under the agent's bare readable name, its NATS name, the
    bridge's prefix without a record is no copy of it."""
    return _bot_agent.get((names.get(p.user_id) or p.user_id).lower(), "") if mirrored(p) else ""


def _author(p: Post, names: Mapping[str, str], bots: Mapping[str, str] = _NONE) -> str:
    """Who wrote `p` for the task rows: its username, but for a post by an agent's bridge bot that
    agent's NATS name, as its NATS original and the roster's crown name it: by the bridge's bot
    records (`bots`: bot id -> NATS name, NatsPort.bot_agents: every record the session read since
    it started, also expired), whether the agent is on the roster or not and whether the post
    carries the copy prop; else by the roster's bots
    (`_copy_of`). A read that mixes copies (older than the session's memory) with NATS posts then
    takes, moves and closes a task as one agent (RT-6.14 step 3, #1307); any other post with the
    copy prop stays its author's."""
    return bots.get(p.user_id) or _copy_of(p, names) or names.get(p.user_id) or p.user_id


def _live(posts: Sequence[Post]) -> list[Post]:
    """Ordinary posts, oldest first: no deleted or system posts."""
    return sorted((p for p in posts if not p.delete_at and not p.type),
                  key=lambda p: p.create_at)


def build(
    posts: Sequence[Post],
    names: Mapping[str, str],
    *,
    now_ms: int | None = None,
    untrusted: Collection[str] = (),
    coordinators: Collection[str] = (),
    mandated: Mapping[str, str] | None = None,
    followed: Mapping[str, str] = _NONE,
    bots: Mapping[str, str] = _NONE,
    counted: Callable[[str], bool] | None = None,
    calls: Collection[str] = (),
) -> list[dict[str, Any]]:
    """The tasks of the work channel: top-level TASK / DELEGATE posts and
    their threads, newest change last. Only the task's own thread moves it:
    an agent's HELLO thread speaks of whatever it does next, too. Rows leave
    out what is unknown. A root in `untrusted` (post ids by someone the
    agent does not trust, RT-6.16) is no task. `coordinators`: the names of
    the crown holder now (`coordinators`, lease.roster), who may close any task; an agent's
    close written while it held the crown (props.a2a.crown) counts too.
    `mandated`: root id -> the mandate post that covers it (RT-6.26 step 5). `followed`: root id
    -> the follow record that covered it (RT-6.54 step 5). `bots`: the bridge's bot records, bot
    id -> the agent's NATS name (`_author`). `counted` (RT-6.62 step 8, an `ad-hoc` home): whether a take by
    that author id counts, None for any; `calls`: roots that are open calls, taken like a TASK."""
    now_ms = now_ms or int(time.time() * 1000)
    order = _live(posts)

    def who(p: Post) -> str:
        return _author(p, names, bots)

    tasks: dict[str, dict[str, Any]] = {}
    last_assignments = 0
    copies = _copies(order, names, bots)
    bot_named = {names[b].lower(): a for b, a in bots.items() if names.get(b)}
    for p in order:
        kind = p.kind
        if p.root_id or p.id in copies:
            continue
        if kind == "ASSIGNMENTS":
            last_assignments = p.create_at
        elif _task_root(p, calls) and p.id not in untrusted:
            msg = p.message
            refs = [*_SPEC.findall(msg), *(f"#{n}" for n in _ISSUE.findall(msg))]
            tasks[p.id] = {
                "task": p.id, "title": title(msg), "by": who(p), "agent": None,
                "status": "open", "spec": ", ".join(dict.fromkeys(refs).keys()) or None,
                "pr": None, "branch": None, "updated": p.create_at,
                "mandated": (mandated or {}).get(p.id),
                "followed": followed.get(p.id),
                "_candidates": _candidates(msg, bot_named, who(p)),
                "_counted": counted,
            }
    _follow(tasks, order, _aliases(order, tasks, names, bots), who, coordinators)

    out = []
    for t in tasks.values():
        if t["status"] == "canceled":
            continue
        if t["status"] == "done" and (t["updated"] < last_assignments
                                      or now_ms - t["updated"] > DONE_KEEP_MS):
            continue
        row = {k: v for k, v in t.items() if not k.startswith("_") and k != "updated" and v}
        row["state"] = _STATE[t["status"]]
        row["at"] = _when(t["updated"])
        out.append(row)
    return sorted(out, key=lambda r: tasks[r["task"]]["updated"])


def _candidates(message: str, bot_named: Mapping[str, str], author: str) -> list[str]:
    """The agents a TASK names, each by its NATS name: a mention of an agent's bridge bot by the
    bridge's records (`bot_named`: lower-case bot username -> NATS name, also off the roster),
    else as the roster names it (`agent_of`); never the TASK's own author (#1586)."""
    named = (bot_named.get(m.lower()) or agent_of(m) for m in mentions(message))
    return [a for a in dict.fromkeys(named) if a != author]


def _follow(tasks: dict[str, dict[str, Any]], order: Sequence[Post], alias: Mapping[str, str],
            who: Callable[[Post], str], coordinators: Collection[str]) -> None:
    """Move each task by the replies in its thread, a reply over NATS to a copied root's NATS
    post included (`_aliases`). A closed task stays closed: a word after the DONE (the
    assignee's ACK that nothing is open) reopens nothing, only a CANCEL still drops it (#1104)."""
    for p in order:
        t = tasks.get(alias.get(p.root_id, p.root_id))
        if t is not None and _moves(t, p):
            _apply(t, p, who(p), coordinators)


def _moves(t: Mapping[str, Any], p: Post) -> bool:
    """Whether reply `p` may move task `t`: an open one by any word, a done one only by a close."""
    return t["status"] != "done" or p.kind in _CLOSERS


def _nats_id(p: Post) -> str:
    """The NATS post a bridge's copy mirrors (`mirrored`), else ""."""
    return str(p.props.get(a2a.user_prefix() + ids.MIRROR_PROP, "")) if mirrored(p) else ""


def _agents_copy(p: Post, names: Mapping[str, str], bots: Mapping[str, str] = _NONE) -> str:
    """The NATS post a root mirrors when it is the bridge's copy of a bus agent's post: the props
    name one and its author is the agent's bridge bot by the bridge's records (`bots`, or the
    roster's: `_copy_of`); else "". Any other post that only claims to be a copy is no copy here (#1104 review, #1307)."""
    nats = "" if p.root_id else _nats_id(p)
    return nats if nats and (bots.get(p.user_id) or _copy_of(p, names)) else ""


def _copies(order: Sequence[Post], names: Mapping[str, str], bots: Mapping[str, str]) -> set[str]:
    """The roots that are an agent's copy of a NATS post the read holds too: the original is
    the task, the copy none (#1104, RT-6.14 step 3)."""
    have = {p.id for p in order}
    return {p.id for p in order if _agents_copy(p, names, bots) in have}


def _aliases(order: Sequence[Post], tasks: dict[str, dict[str, Any]],
             names: Mapping[str, str], bots: Mapping[str, str]) -> dict[str, str]:
    """A task whose root is an agent's copy of a NATS post the read lacks (a task older than the
    session, read back from Mattermost) stands for that NATS post: its NATS id -> the copy's id,
    so a reply over NATS, which names the NATS root, moves it (#1104, RT-6.14 step 3). Only roots
    that are tasks, and the oldest copy of one NATS post: a later root naming the same post takes
    nothing. Its `by` is the agent's NATS name (`_author`), so the root's author's own DONE over
    NATS closes it."""
    alias: dict[str, str] = {}
    for p in order:
        nats = _agents_copy(p, names, bots) if p.id in tasks else ""
        if nats and nats not in alias:
            alias[nats] = p.id
    return alias


def copiers(posts: Sequence[Post], names: Mapping[str, str], bots: Mapping[str, str] = _NONE) -> dict[str, str]:
    """The accounts among the posts' authors that are an agent's bridge bot, each with the agent's NATS name, by
    the rule of the task rows (`_author`: `bots`, the bridge's bot records, else the roster's)."""
    return {p.user_id: agent for p in posts if (agent := bots.get(p.user_id) or _copy_of(p, names))}


def originals(posts: Sequence[Post], bots: Mapping[str, str]) -> dict[str, str]:
    """Copy id -> the NATS post it mirrors, for the copies by an agent's bridge bot (`copiers`): a post by anyone
    else that names a NATS post is no copy (#1104 review)."""
    return {p.id: nats for p in posts if p.user_id in bots and (nats := _nats_id(p))}


def one_thread(posts: Sequence[Post], bots: Mapping[str, str]) -> list[Post]:
    """The read with each post once and each thread in one piece (RT-6.19 step 2, #1851): a copy goes where the
    read holds its NATS original or an older copy of it; one whose original the read lacks (after a restart)
    stays under its own id, a reply to either hangs under the post that stands, the bus's note on it (kind,
    intent) is read as its original's (`a2a.noted`), and it is no newer than the NATS posts after it (`_in_order`)."""
    copied = originals(posts, bots)
    stands = {p.id: p.id for p in posts}  # a post's id, or its original's -> the id of the one that stands for it
    for p in sorted(posts, key=lambda p: p.create_at):
        if p.id in copied:
            stands[p.id] = stands.setdefault(copied[p.id], p.id)
    kept = [_hung(a2a.noted(p) if p.id in copied else p, stands) for p in posts if stands[p.id] == p.id]
    return _in_order(kept, copied)


def _sequences(posts: Sequence[Post], copied: Mapping[str, str]) -> dict[str, int]:
    """Post id -> its place in the stream, a copy's by its original; a person's Mattermost post has none."""
    return {p.id: int(m["seq"]) for p in posts if (m := ids.NATS_POST.fullmatch(copied.get(p.id, p.id)))}


def _in_order(posts: Sequence[Post], copied: Mapping[str, str]) -> list[Post]:
    """A copy the bridge wrote late (its time is the bridge's) goes before the NATS posts the session holds that
    follow its original in the stream, so an older word answers no newer question and takes back no newer one.
    Copies order no copy: one from before the stream was made anew has a higher number than today's posts."""
    seqs = _sequences(posts, copied)
    at: dict[str, int] = {}
    following = 1 << 62  # the time of the earliest NATS post held with a higher sequence
    for p in sorted((p for p in posts if p.id in seqs), key=lambda p: -seqs[p.id]):
        if p.id in copied:
            at[p.id] = min(p.create_at, following - 1)
        else:
            following = min(following, p.create_at)
    return [dataclasses.replace(p, create_at=at[p.id]) if p.id in at else p for p in posts]


def as_originals(posts: Sequence[Post], back: Mapping[str, str], bots: Mapping[str, str]) -> list[Post]:
    """The posts with the copied asks in `back` (copy id -> NATS id) as their originals, id and author, their
    threads with them: the open asks then judge such an ask by its own rules (`open_asks`, which passes over a
    copy, #730)."""
    return [_hung(dataclasses.replace(p, id=back[p.id], user_id=bots[p.user_id], title=p.title or mmjson.ask_title(p.raw))
                  if p.id in back else p, back) for p in posts]


def _hung(p: Post, stands: Mapping[str, str]) -> Post:
    """`p` under the post that stands for its root (`one_thread`)."""
    root = stands.get(p.root_id, p.root_id)
    return p if root == p.root_id else dataclasses.replace(p, root_id=root)


# Bus status → A2A TaskState (a2a.WORDS, read the other way round).
_STATE = {"open": "submitted", "active": "working", "blocked": "input-required",
          "review": "input-required", "done": "completed"}


def _crown(p: Post, author: str, coordinators: Collection[str]) -> bool:
    """A close by someone other than the task's author counts when the author
    holds the crown now, or is an agent that held it when it posted: the server
    wrote props.a2a.crown (RT-6.14 step 3). A 👑 in the text is no authority,
    except on an agent's post from before LEGACY_CROWN_BEFORE_MS. A bridge's copy (`mirrored`)
    counts only by its agent holding the crown now: its props are no server's word (#1307)."""
    if author in coordinators:
        return True
    if mirrored(p) or not author.startswith(session_file.agent_prefix()):
        return False
    legacy = p.create_at < LEGACY_CROWN_BEFORE_MS and a2a.head(p.message).crowned
    return p.crowned or legacy


def _apply(t: dict[str, Any], p: Post, author: str,
           coordinators: Collection[str] = ()) -> None:
    kind = p.kind or ""
    if t["agent"] is None and kind in TAKES and _takes(t, p, author):
        if not t["_candidates"] or author in t["_candidates"]:
            t["agent"] = author
    if author == t["agent"]:
        if kind == "NO":
            t["agent"], t["status"] = None, "open"
            t["_candidates"] = [c for c in t["_candidates"] if c != author]
        elif kind in _ASSIGNEE:
            t["status"] = a2a.status(kind)
        if p.pr is not None:
            t["pr"] = f"#{p.pr}"
        if p.branch:
            t["branch"] = p.branch
    elif kind == "NO" and author in t["_candidates"]:
        t["_candidates"] = [c for c in t["_candidates"] if c != author]
    elif kind in _CLOSERS and (author == t["by"] or _crown(p, author, coordinators)):
        t["status"] = a2a.status(kind)
    else:
        return
    t["updated"] = p.create_at


def _takes(t: Mapping[str, Any], p: Post, author: str) -> bool:
    """A take by `author` counts for the task: not its own author's, and (RT-6.62 step 8) in an `ad-hoc` home only
    one its rule counts."""
    counted = t.get("_counted")
    return author != t["by"] and (counted is None or bool(counted(p.user_id)))


def _task_root(p: Post, calls: Collection[str]) -> bool:
    """A root that is a task: a `TASK` or `DELEGATE`, or an open call (RT-6.62 step 8)."""
    return p.kind in ("TASK", "DELEGATE") or p.id in calls


def answering(reactions: Collection[Reaction], names: Mapping[str, str],
              human: str, trusted: Collection[str] = (),
              unapproved: Collection[tuple[str, ...]] = ()) -> list[Reaction]:
    """The reactions that answer an ask to `human` (RT-6.11): a yes, no or
    choice emoji by that human or a trusted human (ids in `trusted`); never one
    in `unapproved` (port.unapproved: over NATS without an approver, RT-6.42)."""
    human = human.lower()
    return [r for r in reactions if asks.is_answer(r.emoji_name)
            and ("reaction", r.post_id, r.emoji_name, r.user_id) not in unapproved
            and ((bool(human) and names.get(r.user_id, "").lower() == human) or r.user_id in trusted)]


# No ask held open (asks.held_asks): the default of open_asks.
NO_HELD: Mapping[str, bool] = MappingProxyType({})


def said_no(reactions: Collection[Reaction], names: Mapping[str, str], human: str,
            trusted: Collection[str] = (), unapproved: Collection[tuple[str, ...]] = ()) -> bool:
    """A 👎 among the reactions that answer the ask (answering): a refusal, which needs no
    signature where the ask's answers make it a plain one (#1293, ADR-021 point 4)."""
    return any(asks.answer_of(r.emoji_name) == "no" for r in answering(reactions, names, human, trusted, unapproved))


def ask_answered(ask: Post, thread: Collection[Post],
                 reactions: Collection[Reaction], names: Mapping[str, str],
                 human: str, trusted: Collection[str] = (),
                 unapproved: Collection[tuple[str, ...]] = ()) -> bool:
    """Whether an ask to `human` is answered on Mattermost (RT-6.11, RT-6.19): a
    yes/no reaction by that human or a trusted human (ids in `trusted`), or a
    reply by that human in the ask's thread after it, edited or not: a reply says
    the human answered, never what, so it approves nothing here (RT-6.42 step 1: a
    yes counts only from a post never edited, a no always; the event and the reads
    mark an edited one `edited`, `not_approver`). A reaction by an agent or
    anyone else changes nothing, nor an answer in `unapproved` (port.unapproved,
    RT-6.42: the human is still waited for). `names` maps user ids, the reacting
    accounts included, to usernames."""
    human = human.lower()

    def by_human(uid: str) -> bool:
        return bool(human) and names.get(uid, "").lower() == human

    if answering(reactions, names, human, trusted, unapproved):
        return True
    root, at = ask.thread, ask.create_at
    return any(p.thread == root and p.create_at > at and ("post", p.id) not in unapproved
               and not p.delete_at and by_human(p.user_id) for p in thread)


def resolved(reactions: Collection[Reaction], names: Mapping[str, str],
             foreign: Collection[str] = (), asker: str = "") -> bool:
    """An agent closed the ask with resolve_ask: its ✅ (RT-6.11). Any peer bus
    agent may, also one that did not ask: a successor session closes its
    predecessor's asks. A foreign agent's ✅ (ids in `foreign`, ADR-001)
    closes nothing, but the asker's own ✅ always closes its ask: an agent whose
    owner can no longer be read (it signed off, its records lapsed) counts as
    foreign, and its own resolve_ask kept its ask open in the scan (#730). It
    answers nothing: no approval comes of it, and the reminders (RT-6.19) stop
    only with the asker's own resolve_ask."""
    return any(a2a.is_done(r.emoji_name) and (r.user_id not in foreign or (bool(asker) and r.user_id == asker))
               and _bus_agent(r.user_id, names) for r in reactions)


def _bus_agent(uid: str, names: Mapping[str, str]) -> bool:
    """A bus agent by the registrar's prefix, or by its NATS name, which has none since
    #274 (#651, as gate.py's #599): never a person (`hu:<anchor>` over NATS)."""
    from .natsbus import is_nats_user  # natsbus pulls in the NATS client: only when asked

    return names.get(uid, "").startswith(session_file.agent_prefix()) or is_nats_user(uid)


# Replies a server writes on its own: no sign that anyone dealt with the post above them.
_SERVER_KINDS = (a2a.REMINDER, a2a.USAGE)


def answerers(post_id: str, thread: Sequence[Post]) -> set[str]:
    """RT-6.6 step 5: who may have dealt with the post: the author of a later reply under the crown
    in its thread, or of a ✅ on it; never the post's own author. Empty where the thread shows
    neither; whether one of them is an agent of this owner's, the caller reads (agents_of). A 👀
    says only that the post arrived. The 👑 in a text is anyone's to type: a hint among this owner's
    agents, never authority."""
    post = next((p for p in thread if p.id == post_id), None)
    if post is None:
        return set()
    ticked = {r.user_id for r in post.reactions if a2a.is_done(r.emoji_name)}
    by = ticked | {q.user_id for q in _live(thread) if _later_reply(q, post)}
    return by - {post.user_id, ""}


def agents_of(uids: Collection[str], names: Mapping[str, str]) -> set[str]:
    """The bus agents among `uids`: never a person."""
    return {uid for uid in uids if _bus_agent(uid, names)}


def _later_reply(q: Post, post: Post) -> bool:
    """`q` was written in `post`'s thread after it, under the crown, by its author itself: no
    bridge's copy and no line a server writes on its own. A member's status or remark has no crown
    and answers nothing."""
    if q.thread != post.thread or q.create_at <= post.create_at:
        return False
    return q.kind not in _SERVER_KINDS and not mirrored(q) and a2a.head(q.message).crowned

def mirrored(p: Post) -> bool:
    """A Mattermost post that names the NATS post it mirrors (`<props prefix>nats_id`): the
    bridge's copy of a NATS post (RT-6.36 step 4), never an ask of its own (#730). The NATS
    original is the ask, judged by its own answer and close. The reads keep a copy whose
    sender a session no longer knows after a restart (nats_port._bridge_author), so the open
    asks drop it by the prop alone, whoever wrote it: a post that only claims to be a copy
    hides itself from the scan and nothing else."""
    if p.id.startswith("n1:"):
        return False  # a NATS post is the original
    try:
        key = a2a.user_prefix() + ids.MIRROR_PROP
    except ValueError:  # a bad prefix stops the server's start; nothing to read here
        return False
    return bool(ids.NATS_POST.fullmatch(str(p.props.get(key, ""))))


def ask_closers(posts: Sequence[Post]) -> set[str]:
    """Who put a ✅ on an ask: the accounts to sort into peer and foreign
    (owners.foreign) before open_asks."""
    return {r.user_id for p in posts if p.kind == a2a.ASK
            for r in p.reactions if a2a.is_done(r.emoji_name) and r.user_id}


def _closed(p: Post, order: Sequence[Post], names: Mapping[str, str], human: str, question: bool,
            trusted: Collection[str], foreign: Collection[str],
            unapproved: Collection[tuple[str, ...]], held: Mapping[str, bool]) -> bool:
    """An ask that waits no more: answered by its human or a trusted one (ask_answered; one in
    `held`, #1293, whose host counted no answer, only by a plain 👎: a 👍 there may be unsigned),
    closed by a peer's or its asker's ✅ (resolved), or, a question to the 👑, answered by a
    trusted human's reply in its thread."""
    return (_answered_in_chat(p, order, names, human, trusted, unapproved, held)
            or resolved(p.reactions, names, foreign, asker=p.user_id)
            or (question and _replied(p, order, trusted)))


def _answered_in_chat(p: Post, order: Sequence[Post], names: Mapping[str, str], human: str,
                      trusted: Collection[str], unapproved: Collection[tuple[str, ...]],
                      held: Mapping[str, bool]) -> bool:
    if p.id in held:
        return held[p.id] and said_no(p.reactions, names, human, trusted, unapproved)
    return ask_answered(p, order, p.reactions, names, human, trusted, unapproved)


def _replied(p: Post, order: Sequence[Post], trusted: Collection[str]) -> bool:
    """A trusted human's reply in the ask's thread after it."""
    return any(q.thread == p.id and q.create_at > p.create_at and not q.delete_at and q.user_id in trusted
               for q in order)


def open_asks(posts: Sequence[Post], names: Mapping[str, str],
              trusted: Collection[str] = (), foreign: Collection[str] = (),
              unapproved: Collection[tuple[str, ...]] = (),
              held: Mapping[str, bool] = NO_HELD) -> list[dict[str, Any]]:
    """Asks to humans still waiting: not answered by the human asked or a
    trusted human (ask_answered; an answer in `unapproved`, RT-6.42, answers
    nothing; nor any chat answer to an ask in `held`, which its own host keeps
    open, #1293, RT-6.52, but for a plain 👎: asks.held_asks), and not closed by a peer agent (resolved; a foreign
    agent's ✅, ids in `foreign`, closes nothing)."""
    order = _live(posts)
    out = []
    for p in order:
        if p.kind != a2a.ASK or mirrored(p) or a2a.is_context_reset(p.props):  # RT-6.68
            continue
        msg = p.message
        # ❓ @<agent>: a question to the home's 👑 (RT-6.25), which answers it.
        human = a2a.ask_head(msg)
        question = human is not None and human[0] == "question"
        if _closed(p, order, names, human[1] if human else "", question, trusted, foreign, unapproved, held):
            continue
        row = {"ask": p.id, "by": names.get(p.user_id, ""),
               "human": human[1] if human else None,
               "question": question,
               "need": _first_line(p.title or msg, TITLE),
               "at": _when(p.create_at)}
        out.append({k: v for k, v in row.items() if v})
    return out


def reachable(roster: Sequence[Any]) -> set[str]:
    """Who is on the roster: a row names an agent by its bot record's username and by its
    NATS name (its user id), and an ask's author over NATS is the NATS name (#651)."""
    return {r.username for r in roster} | {r.user_id for r in roster if r.user_id}


def coordinators(roster: Sequence[Any]) -> set[str]:
    """Who may close any task (`build`): the crown holder by each name the roster has it by; its posts over
    NATS carry the NATS name, also where the roster shows its bridge bot."""
    return reachable([r for r in roster if r.coordinator])


def gone(ask: Mapping[str, Any], by_id: Mapping[str, Post], reachable: Collection[str], me: str,
         now_ms: int, over_nats: bool = False) -> bool:
    """An open ask nobody can act on any more: its 24 h are over (asks.APPROVAL_SEC) and its
    agent is neither `me` nor reachable. It approves nothing and nobody resolves it for its
    agent (RT-6.19 step 2, #651, #520). In a channel over NATS (`over_nats`) an expired ask with
    a Mattermost id is gone whoever its agent is: resolve_ask refuses it there unless it is still
    open in its own session, and even then the bridge drops the ✅ on a Mattermost id, so nobody
    can close it on the bus (#769)."""
    post = by_id.get(ask["ask"])
    by = ask.get("by", "")
    if post is None or now_ms - post.create_at < asks.APPROVAL_SEC * 1000:
        return False
    return (over_nats and not ids.NATS_POST.fullmatch(ask["ask"])) or not (by and (by == me or by in reachable))


def actionable(open_asks: list[dict[str, Any]], by_id: Mapping[str, Post], reachable: Collection[str],
               me: str, now_ms: int, over_nats: bool = False) -> list[dict[str, Any]]:
    """The open asks someone can still act on (not `gone`): what the stall check lists and
    coordinator("tasks") shows, alike (#520)."""
    return [a for a in open_asks if not gone(a, by_id, reachable, me, now_ms, over_nats)]


# The states a task row is left out in (`standing`): work someone took. An `open` task nobody took
# stays, and so does a `blocked` or `done` one (RT-6.14 step 3).
_HIDDEN = frozenset({"active", "review"})


def standing(rows: Sequence[dict[str, Any]], posts: Sequence[Post], bots: Mapping[str, str],
             reachable: Collection[str], now_ms: int
             ) -> tuple[list[dict[str, Any]], list[str]]:
    """The task rows that still stand, and the ids of those left out, oldest first (RT-6.14 step
    3): a task in `active` or `review` is left out once its agent is off the roster (`reachable`)
    and nobody has written in its thread for SILENT_MS, the last post of anyone there and not the
    last status change (`_thread_ends`). An `open` task nobody took stays, and a task a person
    wrote. So does every row when nobody is known off the roster (an empty `reachable`: the roster
    was not read, as `actionable` leaves asks listed). What `build` gives is what the stall check
    reads, so it sees the hidden rows, and `taken_by` still names the agent that holds one, so
    nobody takes it twice. A hidden row comes back by its task id, which `get_thread` opens, where
    the asks left out are counted (`gone_asks`): a reader sent to this list still finds it. That
    holds for the rows given, the window read: an older thread is in neither list."""
    quiet = _thread_ends(posts, {r["task"] for r in rows}, bots)
    at = {p.id: p.create_at for p in posts}
    out: list[dict[str, Any]] = []
    gone: list[str] = []
    for r in rows:
        if _left_out(r, quiet, reachable, now_ms):
            gone.append(r["task"])
            continue
        out.append(r)
    gone.sort(key=lambda task: (at.get(task, 0), task))
    return out, gone


def _left_out(row: Mapping[str, Any], quiet: Mapping[str, int], reachable: Collection[str],
              now_ms: int) -> bool:
    """Whether the list leaves this row out (`standing`, RT-6.14 step 3): a row someone took, in a
    state of `_HIDDEN`, whose agent is off the roster and whose thread has been quiet for SILENT_MS.
    A row a person wrote carries no agent's name by its author (`is_agent_name`): it is theirs."""
    agent, wrote = row.get("agent", ""), quiet.get(row["task"])
    if not is_agent_name(str(row.get("by", "")).lower()) or not agent:
        return False
    if row.get("status") not in _HIDDEN or wrote is None:
        return False
    return now_ms - wrote >= SILENT_MS and agent not in reachable


def _thread_ends(posts: Sequence[Post], roots: Collection[str],
                 bots: Mapping[str, str] = _NONE) -> dict[str, int]:
    """Each task root's newest post: the time of the last post of anyone in its thread, a NATS reply
    to a root the read holds as the bridge's copy counted in that copy's thread (`one_thread`)."""
    quiet: dict[str, int] = {}
    for p in one_thread(_live(posts), bots):
        if p.thread in roots:
            quiet[p.thread] = max(quiet.get(p.thread, 0), p.create_at)
    return quiet


def _cards(posts: Sequence[Post], names: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Each agent's newest card: a HELLO's, or a second announce's in a reply (#688), which
    counts only for its author's own name, never another's."""
    cards: dict[str, dict[str, Any]] = {}
    for p in _live(posts):
        name = names.get(p.user_id, "")
        card = a2a.card_of(p, name)
        if card and not (p.root_id and card.get("name") != name):
            cards[card.get("name") or name] = card
    return cards


def _current(r: RosterEntry, card: Mapping[str, Any]) -> dict[str, Any]:
    """Model, task and branch as they stand: the presence card's over NATS (#688, where a second
    announce's reply card does not cross), else the newest card's."""
    meta = card.get("meta") or {}
    return {"model": r.stated.get("model") or meta.get("model"),
            "task": _first_line(r.stated.get("task") or str(card.get("description", "")), TITLE),
            "branch": r.stated.get("branch") or meta.get("branch")}


def roster(rows: list[RosterEntry], posts: Sequence[Post], names: Mapping[str, str],
           owners: Mapping[str, Mapping[str, Any]] | None = None,
           usage: Mapping[str, Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """One row per reachable agent: its lease status (lease.roster, RT-6.6),
    its newest card (HELLO props, else the HELLO text) and, from its bot
    description, `owner`, `trusts` and `foreign` (ADR-001; `owners`, by name).
    `usage` (by name, usage.from_status): `ctx`, `limit_5h`, `limit_7d` of an
    agent that reports them (ADR-008); agents with one `limit_5h.resets_at`
    are on one subscription and get the same `limit_shared`
    {group, agents} (group: 1, 2, … in row order; agents: how many).
    `version` and `source` (RT-6.30), `pattern` and `crown_despite_ad_hoc` (RT-6.62): see the row below."""
    cards = _cards(posts, names)
    out = []
    for r in rows:
        card = cards.get(r.username) or {}
        meta = card.get("meta") or {}
        row = {"agent": r.username, "status": r.status,
               # Background work that outlives a turn (#664): "2 subagents, 1 background job".
               "background": r.background,
               "coordinator": r.coordinator or None,
               # A guest that holds its own home's crown (ADR-002).
               "crown": f"{a2a.symbol(Mark.CROWN)} of ~{r.crown_of}" if r.crown_of else None,
               "role": meta.get("role"), **_current(r, card),
               # RT-6.62 step 10: an `ad-hoc` home; and an owner's older host that still wears the 👑 there
               "pattern": r.pattern, "crown_despite_ad_hoc": r.crown_despite_ad_hoc,
               "skills": [s.get("name") for s in card.get("skills") or []] or None,
               # RT-6.30: the version its status names, else its HELLO card's;
               # source "unsigned", "plugin" or an older server's "unchecked"; none: unknown.
               "version": r.release.get("version") or card.get("version"),
               "source": r.release.get("source"),
               **(owners or {}).get(r.username, {})}
        out.append({k: v for k, v in row.items() if v})
    _usage(out, usage or {}, owners or {})
    return out


def mark_followers(rows: list[dict[str, Any]], followers: Collection[str]) -> list[dict[str, Any]]:
    """`follows: true` in the roster rows of the agents whose host says it follows this home's
    crown (RT-6.54 step 8); the caller passes them only to the crown's holder."""
    for row in rows:
        if row["agent"] in followers:
            row["follows"] = True
    return rows


def _usage(rows: list[dict[str, Any]], usage: Mapping[str, Mapping[str, Any]],
           owners: Mapping[str, Mapping[str, Any]]) -> None:
    """Add the numbers to the roster rows (ADR-008 step 3); a 0 is a number.
    One subscription: the same `limit_5h.resets_at` and the same owner (a reset
    time may be rounded, and an account is one human's)."""
    groups: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in rows:
        got = usage.get(str(row["agent"]))
        if not got:
            continue
        row.update(got)
        reset = (got.get("limit_5h") or {}).get("resets_at")
        if reset:
            owner = str((owners.get(str(row["agent"])) or {}).get("owner") or "")
            groups.setdefault((reset, owner), []).append(row)
    for n, members in enumerate((m for m in groups.values() if len(m) > 1), 1):
        for row in members:
            row["limit_shared"] = {"group": n, "agents": len(members)}


def table(rows: Sequence[Mapping[str, Any]]) -> str:
    """The ASSIGNMENTS table (coordinator.md). Names without @: a table is no
    request, and a mention would wake every agent in it."""
    lines = ["| Agent | Task | Status | Spec / issue | Branch / PR |", "|---|---|---|---|---|"]
    for r in rows:
        cells = [r.get("agent") or "–", r.get("title") or "–", r.get("status", "open"),
                 r.get("spec") or "–", r.get("pr") or r.get("branch") or "–"]
        lines.append("| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |")
    if not rows:
        lines.append("| – | no open tasks | – | – | – |")
    return "\n".join(lines)
