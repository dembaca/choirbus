"""Claude Code channel: push bus events into the session (RT-6.12).

Research preview (code.claude.com/docs/en/channels-reference). A server that
declares the experimental `claude/channel` capability and is opted in with
`--channels` (or `--dangerously-load-development-channels`) may send
`notifications/claude/channel`; Claude Code wakes the session with it, or
queues it for the next turn while one runs. That replaces the background
listener and the Stop hook's listen window.

Claude Code never acknowledges such a notification and drops it silently when
the session did not opt the server in. So the server looks at how its Claude
Code was started (an ancestor process named claude with --channels or
--dangerously-load-development-channels naming this plugin; CB_CHANNEL_PUSH=1
or 0 overrides that), and it still checks: its first push asks the agent to call channel_ok with a
code only that push carries. Until the agent does, the server reads nothing
from the inbox (nothing is marked read unseen) and the hooks keep the
listener; channel-<uid>.env says it is confirmed.

Pushing is a wake-up, and every wake-up is a model turn: the same rules as the
background listener decide what wakes the agent at once. Everything else is
held and pushed as one digest once the oldest is CB_LISTEN_DIGEST_SEC old; the
coordinator's status posts as one bundle within two minutes (statuspost.py).

Two constraints of the preview shape the transport:
  - Claude Code does not register a channel on MCP revision 2026-07-28, which
    this SDK would negotiate, so the server answers on the handshake era only
    (an enveloped `server/discover` probe gets an error, the client falls back
    to `initialize`).
  - The push needs the connection outside any request, so the server keeps it.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import secrets
import signal
import time
from collections import deque
from collections.abc import Awaitable, Callable, Collection, Coroutine, Mapping, Sequence
from pathlib import Path
from typing import Any

import anyio
from mcp.server.connection import Connection
from mcp.server.runner import ServerRunner, _has_modern_envelope, aclose_shielded
from mcp.shared.exceptions import MCPError
from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
from mcp_types import INVALID_REQUEST

from . import a2a, files, joined, life, permission, session_file, slim, stats, statuspost, tasks
from . import config
from .model import Post

log = logging.getLogger(__name__)

CAPABILITY = "claude/channel"
METHOD = "notifications/claude/channel"
# A message that names everyone wakes everyone, as in the listener; so does a
# post whose props say to="all", which is what agents write (RT-6.11).
BROADCAST = ("@channel", "@all", "@here")
# Claude Code wraps a push in <channel …>: a post's text must not close or open one.
_TAG = re.compile(r"<(?=/?channel)", re.I)


# The channel entry that names this plugin: `choirbus` alone since 0.113.0 (#356; the old
# `plugin:ai-agent-bus@…` was read until 0.112.0).
PLUGINS = ("plugin:choirbus@",)
FLAGS = ("--channels", "--dangerously-load-development-channels")


def enabled() -> bool:
    """CB_CHANNEL_PUSH overrides; unset, Claude Code's own command line decides."""
    value = config.env("CB_CHANNEL_PUSH").strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    try:
        return started_as_channel()
    except Exception as exc:  # noqa: BLE001 — unreadable: no channel, the listener stays
        log.info("could not read how Claude Code was started: %s", exc)
        return False


def names_this_plugin(argv: list[str]) -> bool:
    """argv opts this plugin in as a channel: `--channels plugin:…@…` (one or
    more entries, space or comma separated, or `--channels=…`)."""
    on = False
    for arg in argv[1:]:
        flag, eq, value = arg.partition("=")
        if flag in FLAGS:
            on = True
            if not eq:
                continue
            arg = value
        elif arg.startswith("-"):
            on = False
            continue
        if on and any(v.startswith(PLUGINS) for v in arg.replace(",", " ").split()):
            return True
    return False


def started_as_channel(
    pid: int | None = None,
    *,
    argv_of: Callable[[int], list[str]] | None = None,
    parent_of: Callable[[int], int] | None = None,
) -> bool:
    """The nearest ancestor named claude was started with this plugin as a channel."""
    argv_of = argv_of or _argv
    parent_of = parent_of or _parent
    pid = os.getppid() if pid is None else pid
    for _ in range(12):  # uv, python and shells sit between
        if pid <= 1:
            return False
        argv = argv_of(pid)
        if argv and os.path.basename(argv[0]) == "claude":
            return names_this_plugin(argv)
        pid = parent_of(pid)
    return False


def _argv(pid: int) -> list[str]:
    proc = Path(f"/proc/{pid}/cmdline")
    if proc.exists():
        return [a for a in proc.read_bytes().decode(errors="replace").split("\0") if a]
    import ctypes
    import struct

    libc = ctypes.CDLL(None, use_errno=True)
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    size = ctypes.c_size_t(262144)
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return []
    raw = buf.raw[: size.value]
    argc = struct.unpack("i", raw[:4])[0]
    # argc, the executable path, padding, then argv.
    parts = [x for x in raw[4:].split(b"\0") if x][1 : argc + 1]
    return [x.decode(errors="replace") for x in parts]


def _parent(pid: int) -> int:
    stat = Path(f"/proc/{pid}/stat")
    if stat.exists():
        return int(stat.read_text().rsplit(")", 1)[1].split()[1])
    import ctypes

    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    buf = ctypes.create_string_buffer(136)  # struct proc_bsdinfo
    if libproc.proc_pidinfo(pid, 3, 0, buf, 136) <= 0:  # PROC_PIDTBSDINFO
        return 0
    return int.from_bytes(buf.raw[16:20], "little")  # pbi_ppid


def digest_sec() -> float:
    try:
        return max(0.0, float(config.env("CB_LISTEN_DIGEST_SEC", "1800")))
    except ValueError:
        return 1800.0


_BOT = re.compile(r"[a-z0-9]{26}")  # a Mattermost bot id


def confirmed_file(user_id: str) -> Path:
    """Exists while this bot's session confirmed the channel (the hooks read it), under the
    session's state key (RT-6.2 step 9: the NATS name with plan B piece 2 on)."""
    return session_file.state_dir() / f"channel-{session_file.state_key(user_id)}.env"


def stop_listener(user_id: str) -> None:
    """The channel is confirmed: a background listener still waiting is of no use (RT-6.12 step 1).
    Ends it and closes its window, as the prompt hook does when the human is back. The listen
    file is the agent's to write: only a process that runs choirbus-listen.sh is signalled, and
    a file whose process is gone goes all the same."""
    f = session_file.state_dir() / f"listen-{session_file.state_key(user_id)}.env"
    try:
        pid = next((int(ln[4:]) for ln in f.read_text().splitlines() if ln.startswith("PID=") and ln[4:].isdigit()), 0)
    except OSError:
        return
    if pid > 1 and _is_listener(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    f.unlink(missing_ok=True)


def _listener_script() -> str:
    """This plugin's listener, the path the Stop hook names (its `cli/`, beside this package's)."""
    return os.path.realpath(Path(__file__).resolve().parents[3] / "cli" / "choirbus-listen.sh")


def _is_listener(pid: int) -> bool:
    """The process runs this plugin's `choirbus-listen.sh --until <epoch>`: the script is argv[0] or,
    after an interpreter, argv[1]. A process that only has the name somewhere in its arguments
    (an editor on the file) is no listener and is not signalled."""
    try:
        argv = _argv(pid)
        script = _listener_script()
        return any(os.path.realpath(a) == script for a in argv[:2]) and "--until" in argv
    except Exception:  # noqa: BLE001 — unreadable: not signalled
        return False


def confirmed(user_id: str) -> bool:
    """Whether the session confirmed the channel (confirmed_file exists). While the key is the
    NATS name and the bot `user_id` exists, channel-<bot id>.env follows it, so a hook from
    before piece 14c-1 still reads the confirmation (mixed versions, RT-6.2 step 9)."""
    f = confirmed_file(user_id)
    yes = f.is_file()
    if _BOT.fullmatch(user_id) and f.name != f"channel-{user_id}.env":
        bot = f.with_name(f"channel-{user_id}.env")
        try:
            if yes and not bot.exists():
                session_file.write_mirror(bot, f.read_text())
            elif not yes:
                session_file.drop_mirror(bot)  # only the one this process wrote
        except OSError:
            pass
    return yes


def check(code: str) -> dict[str, Any]:
    """The first push: proves the session receives what the server sends."""
    return {
        "content": (
            "Bus channel check. Call channel_ok(code=\"" + code + "\") now, then finish "
            "your turn without another word. From then on bus messages arrive here "
            "by themselves; until then the turn hooks deliver them as before."
        ),
        "meta": {"kind": "channel_check"},
    }


def broadcast(message: str) -> bool:
    """The message names everyone: @channel, @all or @here, as it stands: a bridge's copy, which has a zero-width
    mark after the @, wakes nobody (RT-6.2 step 4)."""
    return any(w.rstrip(".,:;!?") in BROADCAST for w in message.lower().split())


def inert(text: str) -> str:
    """A post's text as push content: `<channel` and `</channel` lose their `<`
    (RT-6.16), so a body can neither end the tag it comes in nor fake one."""
    return _TAG.sub("‹", text)


# Why a post wakes the agent (wake_reason): it is for it (a mention, a DM, a
# reaction, to all, its own thread…), or only because it holds the crown
# (RT-6.6 step 5): a post that names no agent, its to answer or route.
ADDRESSED = "addressed"
CROWN = "crown"
# It would wake the crown's holder, but waits for the bundle (statuspost.later, RT-6.6 step 5).
BUNDLE = statuspost.BUNDLE


def at_once(why: str) -> bool:
    """Whether a wake_reason wakes the agent now."""
    return why not in ("", BUNDLE)


def wakes(item: Mapping[str, Any], *, coordinator: bool, in_my_thread: bool,
          my_root: bool = False, routes: Collection[str] | None = None,
          agent_thread: bool = False) -> bool:
    """Whether the post wakes the agent at once (wake_reason)."""
    return at_once(wake_reason(item, coordinator=coordinator, in_my_thread=in_my_thread,
                               my_root=my_root, routes=routes, agent_thread=agent_thread))


def names_others(post: Post) -> bool:
    """RT-6.14 step 8: what an agent's post says wakes only the agents it names: it names one this
    bus knows beside its author (tasks.names_another), and is neither fyi (its own rule), for all
    agents nor a broadcast. The caller knows whether the author is an agent."""
    if post.intent == a2a.FYI or post.to == a2a.ALL or broadcast(post.message):
        return False
    return tasks.names_another(post.message, post.user_id)


def wakes_starter(post: Post) -> bool:
    """A `BLOCKED`, `NO` or `CANCEL` post: it wakes its thread's starter, who waits on it, also where it
    names others (RT-6.14 step 8)."""
    return (post.kind or a2a.word(post.message) or "").upper() in ("BLOCKED", "NO", "CANCEL")


# An item's or a listed post's mark: an agent's `ANSWER` that also wakes the coordinator (answers_person).
ANSWERS_PERSON = "answers_person"


def answers_person(post: Post) -> bool:
    """RT-6.14 step 8 (#1787): an `ANSWER` without the fyi intent: it wakes the coordinator, which checks that
    the person's question is settled, and its thread's starter, not the others in the thread. The caller
    knows whether the author is an agent."""
    return (post.kind or "").upper() == a2a.ANSWER and post.intent != a2a.FYI


# An item's mark: the agents such an `ANSWER` @-mentions are its author alone (names_agent).
NAMES_ITSELF = "names_itself"


def names_agent(post: Post) -> bool:
    """RT-6.6 step 5: the text @-mentions an agent, so it is not the coordinator's to route. An `ANSWER` for
    the coordinator (answers_person) that names its own author alone does not (RT-6.14 step 8)."""
    if answers_person(post):
        return tasks.names_beside(post.message, post.user_id)
    return bool(tasks.mentions(post.message))


def item_names_agent(item: Mapping[str, Any]) -> bool:
    """names_agent for a delivered item, by its mark."""
    return not item.get(NAMES_ITSELF) and bool(tasks.mentions(str((item.get("post") or {}).get("message", ""))))


def for_the_named(item: Mapping[str, Any], my_root: bool) -> bool:
    """RT-6.14 step 8: the item is an agent's post for the agents it names (names_others), which
    leaves this thread asleep; a BLOCKED, NO or CANCEL one not where this agent started it
    (`my_root`). Only in the own home: a guest channel and the lobby have no digest to carry it."""
    if item.get("guest") or item.get("lobby"):
        return False
    return bool(item.get("names_others")) and not (my_root and item.get("starter_too"))


# What wakes by itself: for this agent alone, or one the server raises (RT-6.19).
_OWN_KINDS = ("mention", "dm", "reaction", "stall")


def _addressed(item: Mapping[str, Any]) -> bool:
    """RT-6.2 step 4: for this agent or for all, outside a guest channel."""
    return any((item.get("kind") in (*_OWN_KINDS, a2a.HOME_ACCESS, a2a.ASK_LAPSED, a2a.SESSION_BACK), item.get("to") == a2a.ALL,
                item.get("departed"), item.get("not_here"),
                broadcast(str((item.get("post") or {}).get("message", "")))))


def _guest_reason(item: Mapping[str, Any], in_my_thread: bool, my_root: bool) -> str:
    """wake_reason in a guest channel (RT-6.22)."""
    if item.get("kind") in _OWN_KINDS:
        return ADDRESSED
    if not in_my_thread:
        return ""
    fyi = item.get("intent") == a2a.FYI or item.get(ANSWERS_PERSON)
    return "" if fyi and not my_root else ADDRESSED


def _in_thread_or_plain(item: Mapping[str, Any], coordinator: bool, in_my_thread: bool, my_root: bool) -> str:
    """wake_reason for a post that wakes by its thread or as a plain one: an fyi post only the thread's
    starter, an ANSWER without that intent the starter and the coordinator (RT-6.14 step 8)."""
    if my_root:
        return ADDRESSED if in_my_thread else CROWN if coordinator else ""
    if item.get("intent") == a2a.FYI:
        return ""
    if in_my_thread and not item.get(ANSWERS_PERSON):
        return ADDRESSED
    return CROWN if coordinator else ""


def _held(item: Mapping[str, Any]) -> bool:
    """A post that wakes nobody here: one the inbox gated (RT-6.16), or an agent's ask to
    a human or its link post that does not name this agent (RT-6.6 step 5, #666): the
    asking agent owns it."""
    return bool(item.get("gated")) or (bool(item.get("human_ask")) and item.get("kind") not in ("mention", "dm"))


def without_thread(item: Mapping[str, Any]) -> str | None:
    """wake_reason where the item alone decides, before its thread is read; None: the thread counts."""
    own = _own_rules({**item, "guest": False}, False, False)  # one held back is data for the digest (RT-6.16)
    if own is not None:
        return own
    status = str(item.get(statuspost.MARK) or "")
    if status == statuspost.TAKES:
        return ADDRESSED
    return "" if statuspost.later(status, holder=False) else None


# How often one person's remarks wake a session per home (ADR-031 point 7); further ones are data.
REMARK_WAKES, REMARK_WINDOW_SEC = 20, 3600.0


class RemarkWakes:
    """The hourly bound of a session's wakes by console remarks (RT-6.11 step 14)."""

    def __init__(self) -> None:
        self._woke: dict[tuple[str, str], deque[float]] = {}

    def take(self, key: tuple[str, str]) -> bool:
        """Whether a remark of this (person, home) may wake: at most REMARK_WAKES within REMARK_WINDOW_SEC."""
        now = time.monotonic()
        woke = self._woke.setdefault(key, deque())
        while woke and now - woke[0] >= REMARK_WINDOW_SEC:
            woke.popleft()
        if len(woke) >= REMARK_WAKES:
            return False
        woke.append(now)
        return True


def _own_rules(item: Mapping[str, Any], in_my_thread: bool, my_root: bool) -> str | None:
    """wake_reason's verdict for an item with rules of its own, None for every other: one held
    back, a console remark, a post in a guest channel."""
    if _held(item):
        return ""
    if item.get("kind") == "remark":  # RT-6.11 step 14: a trusted person's, within the hourly bound
        return ADDRESSED if item.get("remark_by_trusted") and not item.get("remark_held") else ""
    return _guest_reason(item, in_my_thread, my_root) if item.get("guest") else None


def quiet_in_doubt(item: Mapping[str, Any]) -> bool:
    """RT-6.2 step 4, RT-6.14 step 8 (#1858): where its thread cannot be read, this post does not wake for that
    alone: an agent's fyi post, or one for the agents it names, but no BLOCKED, NO or CANCEL one. It is judged
    as in another's thread. Only in the own home: a guest channel and the lobby have no digest to carry it."""
    if item.get("guest") or item.get("lobby"):
        return False
    return item.get("intent") == a2a.FYI or bool(item.get("names_others") and not item.get("starter_too"))


def wake_reason(item: Mapping[str, Any], *, coordinator: bool, in_my_thread: bool,
                my_root: bool = False, routes: Collection[str] | None = None,
                agent_thread: bool = False, holder: bool = False) -> str:
    """Why the post wakes the agent: ADDRESSED, CROWN, "" (it does not), or BUNDLE: a pure
    status post that would wake the crown's `holder`, which gets it in the bundle (#1843).
    An agent's `ACK` wakes nobody but the author of the HANDOVER it answers. Every path
    decides here or by the same statuspost.later.
    The listener's rules (RT-6.2): what is for this agent is pushed at once,
    a stall the server noticed, too (RT-6.19).
    The coordinator wakes for a post that names no agent (RT-6.6 step 5),
    which it routes, and only in a channel of `routes` (its home: lease.routes,
    ADR-002); routes None, or an item without its channel: anywhere. A post
    to another agent is that agent's: the coordinator gets it in the digest,
    also when that agent's gate held it back (RT-6.16). So is a human's reply
    in a reachable peer's thread (agent_thread, gate.other_agents_thread:
    the peer started it, or a human's root names it and it posted there
    since): it wakes that agent as its thread, the
    coordinator not even where it posted in that thread, unless the reply
    names it; the server passes agent_thread only for a trusted human's
    reply (anyone's but an agent's with the gate off, RT-6.16) whose root it
    could read (unsure: False, it wakes as before). The check reads the whole text, before any cut (slim.cut_item). A post the inbox gated wakes
    nobody here (RT-6.16); a mention of a departed agent or one not here wakes
    the one that answers it (RT-6.21). An agent's fyi post
    (RT-6.14) wakes only whom it names and the author of its thread's root,
    who waits for it; the coordinator and others in the thread get it in the
    digest. An agent's post that names agents (item names_others,
    RT-6.14 step 8) wakes only those: the rest of its thread, its starter
    included, gets it in the digest; a BLOCKED or NO one still wakes the starter.
    An agent's ANSWER without the fyi intent (item answers_person, #1787) wakes the
    thread's starter and the coordinator, not the others in the thread; its author's own
    name in it names no agent (item names_itself).
    In a guest channel (item guest, RT-6.22) only a mention, a DM, a
    reaction or a reply in its own thread wakes it: no broadcast, no
    coordinator, and what does not wake goes into no digest either. In the
    lobby while it is not the home (item lobby, RT-6.22 step 3) a broadcast
    wakes it too (the gate held back an untrusted one), the crown never.
    CROWN: only the crown wakes it, not its own thread (RT-6.6 step 5,
    RT-6.12 step 3): the push says so (for_crown="true"); the server passes `coordinator`
    for a person's plain post also to the first agent of its author's circle, which the
    push marks for_circle="true" instead (RT-6.53 step 6). An agent's ask to a
    human and its link post (item human_ask, #666) wake nobody, the coordinator and
    the task thread's starter included, unless they name this agent: the
    asking agent owns them, and they reach the others in the digest."""
    got = without_thread(item)
    if got is not None:
        return got
    why = _by_thread(item, coordinator and _routes_here(item, routes), in_my_thread, my_root, agent_thread)
    later = statuspost.later(str(item.get(statuspost.MARK) or ""), holder=holder, dm=item.get("kind") == "dm")
    return later if why and later else why


def _routes_here(item: Mapping[str, Any], routes: Collection[str] | None) -> bool:
    """RT-6.6 step 5: whether the item is a coordinator's to route here: not in the lobby (RT-6.22 step 3),
    not in a channel with its own crown (`routes`), and naming no agent, whose it would be."""
    where = str(item.get(CHANNEL_ID) or "")
    if item.get("lobby") or (routes is not None and where and where not in routes):
        return False
    return not item_names_agent(item)


def _by_thread(item: Mapping[str, Any], coordinator: bool, in_my_thread: bool, my_root: bool,
               agent_thread: bool) -> str:
    """wake_reason beside the pure status posts; `coordinator`: the item is this agent's to route."""
    if (own := _own_rules(item, in_my_thread, my_root)) is not None:
        return own
    if _addressed(item):
        return ADDRESSED
    if for_the_named(item, my_root):
        return ""
    if coordinator and agent_thread and not my_root:
        return ""  # RT-6.6 step 5: a human's reply in another agent's thread is that agent's
    return _in_thread_or_plain(item, coordinator, in_my_thread, my_root)


# A digest lists at most this many posts, the rest as one line (RT-6.12 step 3).
DIGEST_LINES = 20


def _more(rest: Sequence[Mapping[str, Any]]) -> str:
    """The posts a digest leaves out: how many, and the list_recent call per
    channel that shows them (they are the channel's newest since the oldest)."""
    since: dict[str, int] = {}
    for item in rest:
        cid, at = str(item.get(CHANNEL_ID, "")), int(item.get(CREATE_AT) or 0)
        if cid:
            since[cid] = min(since.get(cid, at), at)
    fyi = sum(1 for i in rest if i.get("intent") == a2a.FYI)
    calls = "; ".join(f"list_recent(channel_id={cid}, since_ms={at})" for cid, at in since.items())
    return (f"+{len(rest)} more" + (f" ({fyi} fyi)" if fyi else "")
            + (f": {calls}" if calls else ""))


def digest(items: Sequence[Mapping[str, Any]], since: float) -> dict[str, Any]:
    """Held posts as one push: each cut short, with what an answer needs.
    A gated post (RT-6.16) is marked as not trusted; fyi posts (RT-6.14) come last."""
    fyi = [i for i in items if i.get("intent") == a2a.FYI]
    ordered = [i for i in items if i.get("intent") != a2a.FYI] + fyi
    shown, rest = ordered[:DIGEST_LINES], ordered[DIGEST_LINES:]
    lines = []
    for item in shown:
        post = item.get("post") or {}
        # Other agents' status posts: their first line is enough (RT-6.14).
        text = inert(" ".join(tasks.compact(str(post.get("message", ""))).split()))
        where = f"post {post.get('id', '')}" + (f", thread {post['root_id']}" if post.get("root_id") else "")
        mark = "(not trusted) " if item.get("gated") else ""
        mark = "(remark) " if item.get("kind") == "remark" else mark  # RT-6.11 step 14
        line = (f"- {item.get('kind')}: {text[:300]}" if not post.get("id") else  # the server's own (RT-6.25)
                f"- {mark}[{post.get('at', '')}] {post.get('author', '')} ({where}): {text[:300]}")
        if attached := files.attribute(post.get("files")):
            line += f" · files: {attached}"  # RT-6.23: after the cut, never cut off
        lines.append(line)
    if rest:
        lines.append(_more(rest))
    head = (f"Digest: {len(items)} post(s) on the bus since {time.strftime('%H:%M', time.localtime(since))}, "
            "none addressed to you" + (f", the last {len(fyi)} fyi" if fyi else "")
            + ". Act only on what needs you, then finish your turn without another word.")
    return {"content": "\n".join([head, *lines]), "meta": {"kind": "digest", "count": str(len(items))}}


# What a bundle entry says of its sender and its mentions, as a pushed tag of its own would.
_ENTRY_MARKS = ("foreign", "owner", "owner_reason", "request_ok", "root_from_trusted_human", "replayed", "departed",
                "not_here")
# What every line of a post but its first begins with in a bundle.
_ENTRY_LINE = "  > "


def _entry_head(item: Mapping[str, Any], post: Mapping[str, Any]) -> str:
    """Who sent the entry's post, and in the bracket only what the server says of it, on one line."""
    said = [f"post {post.get('id') or ''}"]
    if post.get("root_id"):
        said.append(f"thread {post['root_id']}")
    said += [key if item[key] is True else f"{key}: {item[key]}" for key in _ENTRY_MARKS if item.get(key)]
    return " ".join(f"- [{post.get('at', '')}] {post.get('author') or 'unknown author'} ({', '.join(said)}):".split())


def _entry_files(post: Mapping[str, Any]) -> list[str]:
    """The entry's last line: its files as `<id> "<name>"`. No line of the post looks like it: those begin with `>`."""
    hints = [h for h in post.get("files") or [] if h.get("id")]
    named = "; ".join(str(h["id"]) + " \"" + str(h.get("name") or "").replace('"', "'") + "\"" for h in hints)
    return [f"  files: {' '.join(named.split())}"] if named else []


def _entry(item: Mapping[str, Any]) -> str:
    """A bundle entry names its sender, and only the server starts a new one (RT-6.12 step 3)."""
    post = item.get("post") or {}
    first, *rest = slim.cut(str(post.get("message", "")), str(post.get("id") or "")).splitlines() or [""]
    return inert("\n".join([f"{_entry_head(item, post)} {first}", *(_ENTRY_LINE + line for line in rest),
                            *_entry_files(post)]))


def bundle(items: Sequence[Mapping[str, Any]], since: float) -> dict[str, Any]:
    """The coordinator's status posts as one push (RT-6.12 step 3), every one shown, each whole up to a push's
    own cut: they would have come as pushes of their own."""
    parts = [_entry(item) for item in items]
    head = (f"Digest: {len(items)} status post(s) for you as the coordinator since "
            f"{time.strftime('%H:%M', time.localtime(since))}; `>` leads a post's further lines. "
            "Act only on what needs you, then finish your turn without another word.")
    return {"content": "\n".join([head, *parts]), "meta": {"kind": "digest", "count": str(len(items))}}


# Where a held post is, for the digest's last line; the pusher's read adds
# them, and nothing pushed shows them.
CHANNEL_ID = "_channel_id"
CREATE_AT = "_create_at"
# When the inbox got it (epoch s): the bundle's time runs from there, also for one that came back (_hold).
QUEUED_AT = "_queued_at"
# Set on an item once it was pushed into the session (not held, not dropped):
# it reached the agent, so it may wait for an answer (RT-6.2 step 2).
PUSHED = "_pushed"
# Set on an item that waits for the bundle: it counts as handed over only once the bundle
# went out, so a restart brings it again (RT-6.12 step 3).
BUNDLED = "_bundled"
# Set on a held item whose wake is still being checked (an `ACK` whose thread is read, RT-6.14 step 8): not handed
# over either, until `Pusher.settle`.
CHECKING = "_checking"


# The marks a pushed tag carries as ="true", in this order.
_FLAGS = (
    "guest",  # RT-6.22: not your home; a task goes there
    "lobby",  # RT-6.22 step 3: the lobby, not your home
    "foreign",  # ADR-001: another owner's agent, a request
    "request_ok",  # RT-6.63: a foreign request the person's setting accepts: an answer, information only
    "held_back",  # RT-6.63: a stranger's request held back, its text withheld; the server asked the person
    "expired",  # RT-6.11: too late to approve
    "not_approver",  # RT-6.42 step 9: no fresh approver record, approves nothing
    "unsigned",  # RT-6.52 (#1153): an unsigned answer on a pinned host; unsigned_hint says what to do (RT-6.11 step 11: may be said again after each unsigned 👍)
    "signed",  # RT-6.56: a console answer whose signed approval this host checked against its pinned keys
    "withdrawn",  # RT-6.11 step 3: the person took their answer back; withdrawn_hint says what that means
    "replayed",  # RT-6.42 step 12: read back after an outage, late
    "stale",  # RT-6.65 step 8: written while the session was off, not trusted; stale_hint says to ask again
    "for_crown",  # RT-6.6 step 5: the crown holder's to answer or route
    "for_circle",  # RT-6.53 step 6: the first agent of the author's circle answers
    "open_call",  # RT-6.62 step 7: an `ad-hoc` home's open call woke this agent: take it with ACK, or leave it
    "task_only",  # RT-6.67 step 10: a person's direct message: a task at most, never an approval
    "cut",  # RT-6.67 step 10: the bridge shortened that direct message's body at its bound
    "remark_by_trusted",  # RT-6.11 step 14: a console remark's writer is trusted; it approves nothing
)


def notification(item: Mapping[str, Any]) -> dict[str, Any]:
    """One wait_for_events item as channel params: the message as content,
    everything to route an answer by as tag attributes (string values; keys
    are identifiers, others Claude Code drops)."""
    post = item.get("post") or {}
    meta: dict[str, str] = {"kind": str(item.get("kind", ""))}
    for key in ("id", "root_id", "channel", "author", "shown_as", "at"):  # shown_as (#66): to show and to DM, never an identity
        if post.get(key):
            meta["post_id" if key == "id" else key] = str(post[key])
    meta["from_trusted_human"] = "true" if item.get("from_trusted_human") else "false"
    meta["from_agent"] = "true" if item.get("from_agent") else "false"
    for key in ("trusted_human", "ask", "emoji", "answer", "to", "intent", "departed",
                "not_here", "owner", "owner_reason", "root_from_trusted_human", "advice", "mandated",
                "mandated_by", "followed", "followed_by", "follow_pending", "not_followed",  # RT-6.54 step 4a
                "choice", "chosen", "via", "to_me", "from", "why",  # to_me, from, why: crown_moved
                "ctx", "candidate",  # crown_ctx (RT-6.6 step 16)
                "role", "want", "state", "until",  # role and role_wish (RT-6.70 steps 4 and 6)
                "home", "channels", "granted",  # home_access (RT-6.10 step 8)
                "unsigned_hint",  # RT-6.52 (#1153): where a signed answer comes from
                "withdrawn_hint",  # RT-6.11 step 3: the ask waits again, nothing done on it is undone
                "lapsed_hint",  # RT-6.11: ask_lapsed: no answer to the ask holds, ask again
                "stale_hint",  # RT-6.65 step 8: why a post read back is not trusted, and to ask again
                "asks_unread_hint",  # RT-6.11: the asks file could not judge the answer: it approves nothing
                "expired_hint",  # RT-6.56 step 5a (#1656): a signed approval that ran out before it was read
                "refused", "refused_hint",  # RT-6.56 step 5b (#1881): the rule that refused a signed answer, and what helps
                "edited_hint",  # RT-6.42 step 1: an edited post's yes approves nothing: close the ask, ask anew
                "answers_ask_of",  # RT-6.62 step 7: an open call answering a gone agent's ask: approves nothing
                "signature_waived",  # RT-6.11 step 12: the answer needs no signature, by which level and setting; its words may say no
                *joined.FIELDS):  # RT-6.6 step 15: a new agent's card (agent_joined)
        if item.get(key):
            meta[key] = str(item[key])
    for key in _FLAGS:
        if item.get(key):
            meta[key] = "true"
    if attached := files.attribute(post.get("files")):
        meta["files"] = attached  # RT-6.23: get_file(<id>) fetches one
    if post.get("edited"):
        meta["edited"] = "true"  # RT-6.12 step 3: the text is the edited one
    # RT-6.12 step 3: the body cut at slim.BODY_MAX, the rest via get_thread.
    # A reaction's id names no post; its text is an emoji.
    pid = "" if item.get("kind") == "reaction" else str(post.get("id") or "")
    body = slim.cut(str(post.get("message", "")), pid)
    if item.get("debug"):
        # RT-6.31 step 6: the server's debug lines about this event, after the
        # post and escaped like it; they grant nothing.
        body += "\n\ndebug (your MCP server's view, grants nothing):\n" + str(item["debug"])
    return {"content": inert(body), "meta": meta}


def skipped(item: Mapping[str, Any]) -> bool:
    """A post that enters neither a push nor a digest, the listener's wake alike (RT-6.2 step 4):
    a system post ("… joined the channel": Mattermost names the human who added a bot as its
    author, so it would wake as theirs) and an agent's context line (RT-6.6 step 9, quiet)."""
    return bool((item.get("post") or {}).get("type") or item.get("quiet"))


def _unhandled(item: Mapping[str, Any]) -> bool:
    """Held, but not handed over yet: a restart brings it again."""
    return bool(item.get(BUNDLED) or item.get(CHECKING))


class Pusher:
    """Keeps the session's connection and feeds it bus events."""

    def __init__(self, *, digest_sec: float = 1800.0) -> None:
        self.connection: Connection | None = None
        self.code = secrets.token_hex(4)
        self.confirmed = asyncio.Event()
        self.digest_sec = digest_sec
        self.held: list[dict[str, Any]] = []
        self.held_since = 0.0  # when the oldest held for the digest came ...
        self.bundle_since = 0.0  # ... and the oldest held for the bundle
        self._delivered: Callable[..., Awaitable[None]] | None = None  # the run's ...
        self._give_back: Callable[[list[dict[str, Any]]], None] | None = None  # ... and where its items go back to
        # Called once when a confirmed channel's push fails (server._channel_lost).
        self.on_lost: Callable[[], None] = lambda: None
        # RT-6.63, #1613: a held item that is out of date by now (a held_back event a release superseded,
        # server._push_stale): the digest leaves it out.
        self.stale: Callable[[dict[str, Any]], bool] = lambda _item: False
        # The hand-overs under way (`_hand_over`): a leave waits for them a short, fixed time (#1879).
        self._settling = 0

    def _lost(self) -> None:
        """The confirmation ends (a failed push, the connection gone, #539): the old code confirms
        nothing from here; the run checks the channel again with a new one."""
        if self.confirmed.is_set():
            self.confirmed.clear()
            self.code = secrets.token_hex(4)
            self.on_lost()

    def confirm(self, code: str) -> bool:
        if code.strip() != self.code:
            return False
        self.confirmed.set()
        return True

    async def send(self, params: dict[str, Any], *, wakes: bool = True) -> bool:
        """Push `params` on the live connection; True once the connection took
        it, False when there is none or it failed: then nothing went out. A
        push that `wakes` (not the channel check) waits to be taken up
        (ADR-007 amendment step 1, life.pushed). A confirmed channel whose push
        fails is no longer confirmed (ADR-007 amendment 2 point 1, #539): the
        session shows 💤 and, holding the crown, loses it after one crown lease."""
        conn = self.connection
        if conn is None:
            self._lost()
            return False
        try:
            await conn.notify(METHOD, params)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a dropped connection
            log.info("push not sent: %s", exc)
            self._lost()
            return False
        if wakes:
            life.pushed()
        return True

    async def verdict(self, request_id: str, behavior: str) -> None:
        """Answer a relayed permission prompt (RT-6.13)."""
        if self.connection is not None:
            await self.connection.notify(
                permission.VERDICT, {"request_id": request_id, "behavior": behavior})

    async def recheck(self, wakes: Callable[[dict[str, Any]], Awaitable[bool]],
                      pushed: Callable[[dict[str, Any]], Awaitable[None]] | None = None) -> int:
        """RT-6.12 step 3: the crown came back (RT-6.6 step 6), so push at once,
        in their order, the held posts that `wakes` now says wake the agent;
        the rest stay for the digest. A gated item is never pushed. Each goes
        out once: taken from the held list before it is sent, marked PUSHED and
        handed to `pushed` once sent (RT-6.2 step 2). What waits for the bundle stays in
        it, also once the crown is gone; a push takes the bundle along. The number sent."""
        if not self.confirmed.is_set():
            return 0  # a reconnect not confirmed yet: the held posts stay, the digest sends them once it is
        sent = 0
        before = list(self.held)
        for item in before:
            if not await self._rises(item, wakes):
                continue
            self.held = [h for h in self.held if h is not item]
            if not await self.send(notification(item)):
                self._hold_again(item, before)
                break
            sent += 1
            item[PUSHED] = True
            if pushed is not None:
                await pushed(item)
        if sent:
            await self._send_bundle()
        if not self.confirmed.is_set():
            self.unbundle()  # a push failed, and the run may wait long for its next event
        return sent

    def _hold_again(self, item: dict[str, Any], before: list[dict[str, Any]]) -> None:
        """Not out: back into the held list as it is now (the run may have added to it or sent a
        digest meanwhile), at its place among the entries of `before` that are still held."""
        ahead = before[:next(i for i, h in enumerate(before) if h is item)]
        self.held.insert(sum(1 for h in self.held if any(h is a for a in ahead)), item)

    async def _rises(self, item: dict[str, Any], wakes: Callable[[dict[str, Any]], Awaitable[bool]]) -> bool:
        """The held item now wakes the agent, and went into no digest while that was asked."""
        if item.get("gated") or _unhandled(item) or not await wakes(item):
            return False
        return any(h is item for h in self.held)

    def bundled(self) -> list[dict[str, Any]]:
        """The held items that wait for the bundle."""
        return [h for h in self.held if h.get(BUNDLED)]

    def unhandled(self) -> list[dict[str, Any]]:
        """The held items not handed over yet: the bundle's, and what is still being checked."""
        return [h for h in self.held if _unhandled(h)]

    def unbundle(self) -> None:
        """RT-6.12 step 3: what is held but not handed over goes back into the inbox: no push takes it out any more
        (the run ends, the channel is no longer confirmed), or the agent reads the inbox itself (wait_for_events)."""
        waiting = self.unhandled()
        if waiting and self._give_back is not None:
            self.drop_bundle()
            self._give_back(waiting)

    def drop_bundle(self) -> None:
        """The inbox the unhandled items came from is closed (RT-6.59): the next one reads its posts again."""
        self.held = [h for h in self.held if not _unhandled(h)]

    async def settle(self, item: dict[str, Any], *, wakes: bool) -> None:
        """The check of a held item (CHECKING) is through: it is pushed now or stays for the digest, and counts as
        handed over from here. One no longer held went back into the inbox, where it is judged by the check."""
        if not any(h is item for h in self.held):
            return
        if not self.confirmed.is_set() or (wakes and not await self._send_out([item], notification(item))):
            self.unbundle()
            return
        del item[CHECKING]
        if wakes:
            item[PUSHED] = True
        else:
            self.held = [h for h in self.held if h is not item]
            self._hold(item)
        if self._delivered is not None:
            await self._hand_over(item)
        if wakes:
            await self._send_bundle()

    def _dues(self) -> tuple[float, float]:
        """When the digest and the bundle go out (epoch s); inf where nothing waits for it."""
        return (self.held_since + self.digest_sec if len(self.held) > len(self.unhandled()) else math.inf,
                self.bundle_since + min(statuspost.BUNDLE_SEC, self.digest_sec) if self.bundled() else math.inf)

    def _timeout(self, cap: float) -> float:
        return max(0.0, min(cap, min(self._dues()) - time.time()))

    async def run(
        self,
        wait: Callable[[float], Awaitable[list[dict[str, Any]]]],
        *,
        prepare: Callable[[], Awaitable[None]] | None = None,
        addressed: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
        intercept: Callable[[dict[str, Any]], Awaitable[bool]] | None = None,
        delivered: Callable[..., Awaitable[None]] | None = None,
        give_back: Callable[[list[dict[str, Any]]], None] | None = None,
        retry_sec: float = 5.0,
        wait_cap: float = 300.0,
        check_after: tuple[float, ...] = (3.0, 30.0, 120.0),
        check_every: float = 600.0,
    ) -> None:
        """Check the channel, then push what `wait(timeout)` returns, forever.

        `prepare` (forget an older confirmation) and `wait` raise while the bus
        is not reachable yet; both are retried. `addressed` says whether an
        event wakes the agent now; the rest goes into the next digest.
        `intercept` takes an event out before that: a verdict on a permission
        prompt is for Claude Code, not the agent (RT-6.13). An item counts as
        delivered only once it is dealt with: pushed on a live connection,
        held for the digest, or dropped on purpose; then `delivered(item)` hands
        it over (the read watermark). What is not dealt with when the connection
        ends or a push fails goes to `give_back(items)`, back into the inbox
        (RT-6.12 step 3): nothing is lost, and nothing pushed is pushed twice.
        One held for the bundle is delivered only once the bundle went out, all of
        them by one `delivered(*items)`, and an `ACK` in its check once that is through
        (`settle`); until then they go back like the others (`unbundle`).
        """
        self._delivered, self._give_back = delivered, give_back
        conn = self.connection
        if conn is None:
            return
        await conn.initialized.wait()
        # A connection is confirmed by its own check, also one of a process that
        # lived on (a reconnect: /reload-plugins, /mcp). Reset
        # before prepare, which waits for the network and forgets the
        # confirmation file: in that time the old code must confirm nothing,
        # or channel_ok would write the file again beside an unconfirmed pusher.
        self.confirmed.clear()
        self.code = secrets.token_hex(4)
        while prepare is not None:
            try:
                await prepare()
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — no bus yet
                log.info("channel check waits for the bus: %s", exc)
                await asyncio.sleep(retry_sec)
        await self._checked(check_after, check_every)
        try:
            while True:
                if not self.confirmed.is_set():
                    # A push failed and ended the confirmation (#539): check the channel again
                    # with a new code before anything else is pushed; the inbox waits meanwhile,
                    # the bundle in it.
                    self.unbundle()
                    self.code = secrets.token_hex(4)
                    await self._checked(check_after, check_every)
                if not await self._round(lambda: wait(self._timeout(wait_cap)), intercept, addressed):
                    await asyncio.sleep(retry_sec)  # what did not go out is still due: no tight loop
        finally:
            self.unbundle()  # after the batch: the older posts go in front

    async def _round(self, wait: Callable[[], Awaitable[list[dict[str, Any]]]],
                     intercept: Callable[[dict[str, Any]], Awaitable[bool]] | None,
                     addressed: Callable[[dict[str, Any]], Awaitable[bool]] | None) -> bool:
        """One read of the run, dealt with, and what is due then. False: not all of it went out, or no bus yet."""
        batch: list[dict[str, Any]] = []
        woke = False
        try:
            batch = list(await wait())
            if not self.confirmed.is_set():  # lost meanwhile, by a push beside the run: checked again first
                self._return(batch)
                return True
            while batch:
                item = batch[0]
                await self._deal(item, intercept, addressed)
                batch.pop(0)  # dealt with: before anything can end the loop
                woke = woke or bool(item.get(PUSHED))
                if not _unhandled(item):
                    await self._hand_over(item)
        except asyncio.CancelledError:
            self._return(batch)
            raise
        except Exception as exc:  # noqa: BLE001 — no bus yet, or a dropped socket
            self._return(batch)
            log.info("channel push waits for the bus: %s", exc)
            if self.confirmed.is_set() and self._dues()[1] <= time.time():
                await self._send_bundle()  # its deadline holds while the inbox cannot be read, too
            return False
        return await self._send_due(woke)

    async def _deal(self, item: dict[str, Any], intercept: Callable[[dict[str, Any]], Awaitable[bool]] | None,
                    addressed: Callable[[dict[str, Any]], Awaitable[bool]] | None) -> None:
        """One item of the run: dropped, pushed (raises where it did not go out) or held."""
        if skipped(item) or (intercept is not None and await intercept(item)):
            return
        if addressed is None or await addressed(item):
            if not await self.send(notification(item)):
                raise ConnectionError("push not sent")
            item[PUSHED] = True
        elif not (item.get("guest") or item.get("lobby")):  # RT-6.22: neither has a digest
            self._hold(item)

    async def _hand_over(self, *items: dict[str, Any]) -> None:
        """The push is out: `delivered` hands it over (the read mark), and a leave waits for this (`settled`)."""
        if self._delivered is None:
            return
        self._settling += 1
        try:
            await self._delivered(*items)
        finally:
            self._settling -= 1

    async def settled(self, timeout: float) -> None:
        """Wait, at most `timeout`, for the hand-overs under way. A leave waits so, because the read mark of what
        it pushed is written by the inbox the push came from, also after that inbox's close (#1879). Whatever is
        missing by then stays unmarked and the join brings its post again: twice, never not at all."""
        end = time.monotonic() + timeout
        while self._settling and (left := end - time.monotonic()) > 0:
            await asyncio.sleep(min(0.01, left))

    def _hold(self, item: dict[str, Any]) -> None:
        """Held for the digest, whose time runs from the first one held for it, or for the bundle, whose
        time runs from the arrival of its oldest post."""
        if item.get(BUNDLED):
            came = float(item.get(QUEUED_AT) or time.time())
            self.bundle_since = min(self.bundle_since, came) if self.bundled() else came
        elif not item.get(CHECKING) and len(self.held) == len(self.unhandled()):
            self.held_since = time.time()
        self.held.append(item)

    async def _send_due(self, woke: bool) -> bool:
        """The digest and the bundle, each once due; what wakes the agent earlier (`woke`, or the digest)
        takes the bundle along, in a tag of its own. False: one of them did not go out."""
        digest_at, bundle_at = self._dues()
        now = time.time()
        if digest_at <= now:
            if not await self._send_digest():
                return False
            woke = True
        return await self._send_bundle() if woke or bundle_at <= now else True

    async def _send_digest(self) -> bool:
        """The held posts pushed as one digest, less those out of date by now (`stale`); none left, none sent."""
        self.held = [h for h in self.held if _unhandled(h) or not self.stale(h)]
        held = [h for h in self.held if not _unhandled(h)]
        return await self._send_held(held, digest(held, self.held_since)) if held else True

    async def _send_bundle(self) -> bool:
        """What waits for the bundle, at most DIGEST_LINES posts a push; only what went out counts as handed
        over (RT-6.12 step 3)."""
        while held := self.bundled()[:DIGEST_LINES]:
            if not await self._send_held(held, bundle(held, self.bundle_since)):
                return False
            if self._delivered is not None:
                await self._hand_over(*held)  # at once: a run that ends in between leaves none of them behind
        return True

    async def _send_held(self, items: list[dict[str, Any]], tag: dict[str, Any]) -> bool:
        """The held `items` go out as `tag`, a digest's (`_send_out`)."""
        sent = await self._send_out(items, tag)
        if sent:
            stats.record("inject", name="digest", chars=len(tag["content"]))  # RT-6.9 step 2
        return sent

    async def _send_out(self, items: list[dict[str, Any]], tag: dict[str, Any]) -> bool:
        """The held `items` go out as `tag`, once: out of the held list first, back in front if it failed."""
        self.held = [h for h in self.held if not any(h is i for i in items)]
        sent = False
        try:
            sent = await self.send(tag)
        finally:
            if not sent:
                self.held = items + self.held
        return sent

    async def _checked(self, check_after: tuple[float, ...], check_every: float) -> None:
        """Until the session confirms the code: unconfirmed, the session may not see a single
        push, so the inbox is left to wait_for_events and the listener, which mark read what
        they hand over. Claude Code drops a push that comes before it registered the channel
        (some 100 ms after the handshake), and the session may be busy: send the check a
        little later, then again with growing gaps."""
        gaps = iter(check_after)
        while not self.confirmed.is_set():
            try:
                await asyncio.wait_for(self.confirmed.wait(), next(gaps, check_every))
                break
            except asyncio.TimeoutError:
                tag = check(self.code)
                if await self.send(tag, wakes=False):
                    stats.record("inject", name="check", chars=len(tag["content"]))  # RT-6.9 step 2

    def _return(self, batch: list[dict[str, Any]]) -> None:
        """What a run did not deal with goes back where it came from."""
        if batch and self._give_back is not None:
            self._give_back(batch)


async def serve_handshake_only(
    server: Any,
    read_stream: Any,
    write_stream: Any,
    *,
    lifespan_state: Any,
    init_options: Any,
    pusher: Pusher,
    on_connected: Callable[[], Coroutine[Any, Any, None]],
    on_permission: Callable[[dict[str, Any]], Coroutine[Any, Any, None]] | None = None,
    on_initialize: Callable[[Any], Any] | None = None,
) -> None:
    """The SDK's handshake-era loop, keeping the connection for the pusher.

    Mirrors mcp.server.runner._serve_legacy_stream; a request in the
    2026-07-28 envelope is refused, which makes the client fall back to
    `initialize` — the revision Claude Code can register a channel on.
    A permission prompt (RT-6.13) goes to `on_permission` in a task of its
    own, so posting it never holds up the connection.
    """
    dispatcher: JSONRPCDispatcher[Any] = JSONRPCDispatcher(
        read_stream, write_stream, inline_methods=frozenset({"initialize"})
    )
    connection = Connection.for_loop(dispatcher)
    pusher.connection = connection
    runner = ServerRunner(server, connection, lifespan_state, init_options=init_options)

    async def on_request(dctx: Any, method: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
        if method != "initialize" and _has_modern_envelope(params):
            raise MCPError(
                code=INVALID_REQUEST,
                message="channel server: handshake protocol era only",
            )
        if method == "initialize" and on_initialize is not None:
            # The client names itself: other options for one that is no
            # Claude Code (RT-6.12).
            opts = on_initialize(params)
            if opts is not None:
                runner.init_options = opts
        return await runner.on_request(dctx, method, params)

    try:
        async with anyio.create_task_group() as tg:
            async def on_notify(dctx: Any, method: str, params: Mapping[str, Any] | None) -> None:
                if method == permission.REQUEST:
                    if on_permission is not None:
                        tg.start_soon(on_permission, dict(params or {}))
                    else:  # RT-6.13 step 6: nobody to answer, the relay is off
                        rid, tool = (params or {}).get("request_id", ""), (params or {}).get("tool_name", "")
                        permission.note("request received", rid, tool)
                        permission.note("not relayed", rid, tool, "relay off: nobody to answer")
                    return
                await runner.on_notify(dctx, method, params)

            tg.start_soon(on_connected)
            await dispatcher.run(on_request, on_notify)
            tg.cancel_scope.cancel()
    finally:
        pusher._lost()  # a connection that ends without a failed push ends the confirmation too (#539)
        pusher.connection = None
        await aclose_shielded(connection)
        await write_stream.aclose()
