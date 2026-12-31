"""The agent's own latest post in the work channel (RT-6.2 in docs/arc42/06-runtime-view.md).

Two readers ask what the agent last said there: the Stop hook, whether it signed
off, and the exit handler, whether it left without. Finding it in the channel
cost the hook a 100-post fetch on every turn, so whoever posts as the agent keeps
it in ``last-<uid>.env`` in the state directory (``cb_bot_state_file last``):

    CHANNEL=<channel id>   the work channel
    ID=<post id>           its latest post there, any thread
    AT=<create_at ms>
    MSG=<first words>      one line, without the 👑 (RT-6.6)
    HELLO=<post id>        the agent's announcement: the thread a BYE goes to
    HELLO_MODEL=, HELLO_TASK=, HELLO_BRANCH=
                           what the last announce stated, for the presence card of
                           the next server of the same session (RT-6.37 step 6)
    DIRTY=0|1              0: since the agent's last IDLE/BYE it posted only plain replies in
                           threads (no status word, no top-level post); a missing key is 1
                           (RT-6.2 step 2, since 0.119.0)
    IDLE_ASKED=<epoch s>   when a turn end last asked it for an IDLE (the 30-minute rule,
                           CB_IDLE_ASK_SEC)
    TOOK=<root id> …       the task threads this session took (RT-6.14 step 3), the latest
                           last, at most TOOK_MAX: a restarted server's next claim there
                           leaves the card alone, as the first server's did (since 0.131.0)
    DELIVERED=1            an addressed event (a mention, a DM, a human's task,
                           a trusted human's answer on an ask) reached the
                           agent after this post: a sign-off no longer covers
                           it (RT-6.2 step 2); the next own post clears it
    NEWS=<n>               how many such events reached it since the last request for an
                           IDLE, counted up to IDLE_BUSY: then the next one waits longer

A reminder the server sends on its own (remind.py, RT-6.19), or its context
line (lease.ctx_line, RT-6.6 step 9), is not the agent's post: it is not
remembered, so it neither undoes a sign-off nor opens a new listen window.

Written by the MCP server (client.post) and cli/choirbus-post.sh; a reader
without a file asks the channel as before.

The threads the agent took part in in guest channels (RT-6.22) live next to
it, in ``threads-<uid>.env``, one line per thread, the latest last:

    <root id> <channel name> <bus word of the agent's latest post there>

A reply there wakes the agent (it is its thread), and a BYE lists those not
ended with DONE or CANCEL. A post by another route leaves it
stale, accepted: the hook asked for a sign-off before it too only saw what the
channel showed it a moment later.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING

from . import a2a, config, contextreset, postcount, session_file
from .model import Post

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger("choirbus.ownpost")

# What the Stop hook counts as a sign-off (a HANDOVER is not: the agent is
# still there). Same words as `^(IDLE|BYE)` in hooks/stop-inbox-check.sh.
SIGN_OFFS = ("IDLE", "BYE")
BYE = "BYE · session ended without sign-off"
# An exit handler has little time and the unregistering comes after it.
BYE_TIMEOUT_SEC = 1.5
_MSG_CHARS = 80
_here = ""  # the id of the latest own post this server process made


def path(uid: str) -> Path:
    """The kept record of the bot `uid`, under the session's state key (RT-6.2): the NATS
    name with plan B piece 2 on, else the bot id."""
    return session_file.state_dir() / f"last-{session_file.state_key(uid)}.env"


def read(uid: str) -> dict[str, str]:
    return session_file.parse(path(uid)) if uid else {}


def record(uid: str, channel_id: str, post: Post) -> None:
    """Remember `post`, the bot's latest in the work channel."""
    if not uid or not post.id or post.kind in a2a.SERVER_OWN:
        return
    global _here
    _here = post.id
    message = a2a.strip_crown(post.message).strip()
    contextreset.posted(uid, post.id, message, post.create_at)
    prev = read(uid)
    postcount.note(uid, channel_id, post, prev)
    hello = post.id if not post.root_id and a2a.word(message) == "HELLO" else (
        prev.get("HELLO", "") if prev.get("CHANNEL") == channel_id else "")
    lines = [f"CHANNEL={channel_id}", f"ID={post.id}", f"AT={post.create_at}",
             f"MSG={' '.join(message.split())[:_MSG_CHARS]}", f"HELLO={hello}", *_carried(prev, post, message, channel_id)]
    p = path(uid)
    try:
        session_file.write_private(p, "\n".join(lines) + "\n")
    except OSError as exc:
        log.info("own post not remembered: %s", exc)


def posted_here(uid: str) -> bool:
    """The latest own post is this server process's, not one's before it (`claude --resume`, a /mcp reconnect).
    By its id: no clock of the host is compared with the server's."""
    return bool(_here) and read(uid).get("ID", _here) == _here


def returned() -> None:
    """`/choirbus:join` after a leave (RT-6.59 step 4): the BYE of the leave is as an earlier process's."""
    global _here
    _here = ""


def _carried(prev: dict[str, str], post: Post, message: str, channel_id: str) -> list[str]:
    """The lines a new own post keeps of the record before it: DIRTY (a plain reply in a thread
    changes nothing for the others since the last IDLE/BYE), the announce's data and IDLE_ASKED,
    only from this channel's record (another home's is not this one's)."""
    same = not prev.get("CHANNEL") or prev.get("CHANNEL") == channel_id
    reply = bool(post.root_id) and not a2a.word(message)
    dirty = "0" if _SIGNED_OFF.match(message) else (prev.get("DIRTY", "1") if reply and same else "1")
    lines = [f"DIRTY={dirty}"]
    if same:
        lines += [f"{k}={prev[k]}" for k in (*HELLO_KEYS.values(), "IDLE_ASKED", "NEWS", "TOOK") if prev.get(k)]
    return lines


# What the last announce stated, kept in the last-<key>.env record (RT-6.37 step 6).
HELLO_KEYS = {"model": "HELLO_MODEL", "task": "HELLO_TASK", "branch": "HELLO_BRANCH",
              "project": "HELLO_PROJECT", "capabilities": "HELLO_CAPABILITIES",
              "pr": "HELLO_PR", "pr_repo": "HELLO_PR_REPO"}
_HELLO_CHARS = 200


def keep_hello(uid: str, **stated: str) -> None:
    """Keep what the announce stated (model, task, branch, and since 0.108.0 the project,
    `HELLO_PROJECT`) beside the own post's record, so a server restarted in the same session
    states it in its presence again (RT-6.37 step 6, #352, #473). Replaces the earlier ones;
    never raises."""
    if not uid:
        return
    rec = {k: v for k, v in read(uid).items() if k not in HELLO_KEYS.values()}
    for name, key in HELLO_KEYS.items():
        text = " ".join(str(stated.get(name) or "").split())[:_HELLO_CHARS]
        if text:
            rec[key] = text
    try:
        session_file.write_private(path(uid), "".join(f"{k}={v}\n" for k, v in rec.items()))
    except OSError as exc:
        log.info("announce data not remembered: %s", exc)


TOOK_MAX = 32  # task threads kept: the oldest falls out


def took(uid: str) -> list[str]:
    """The task threads this session took, as `keep_took` kept them (RT-6.14 step 3)."""
    return read(uid).get("TOOK", "").split()


def _keepable(uid: str, root_id: str) -> bool:
    """A bot and a thread id that fits the record's space-separated TOOK line."""
    return bool(uid and root_id) and not any(c.isspace() for c in root_id)


def keep_took(uid: str, root_id: str) -> None:
    """Keep that this session took the task in thread root_id, so a server restarted in the same
    session knows it (the card's task stays the later announce's, RT-6.14 step 1); never raises.
    Needs no lock: every writer of the record (`record`, `keep_hello`, `delivered`, `idle_asked`
    and this) runs in this server, synchronously, on its one event loop (the hook API included),
    so no two read-and-writes interleave; the cli scripts post through this server."""
    if not _keepable(uid, root_id):
        return
    rec = read(uid)
    ids = [r for r in rec.get("TOOK", "").split() if r != root_id][-(TOOK_MAX - 1):]
    rec["TOOK"] = " ".join([*ids, root_id])
    try:
        session_file.write_private(path(uid), "".join(f"{k}={v}\n" for k, v in rec.items()))
    except OSError as exc:
        log.info("taken task not remembered: %s", exc)


def hello_card(uid: str, home: str = "") -> dict[str, str]:
    """What the last announce of this session stated, {model, task, branch} as far as kept;
    none when the record is of another channel than `home` (an earlier session's, in another home)."""
    rec = read(uid)
    if home and rec.get("CHANNEL") not in ("", None, home):
        return {}
    return {name: rec[key] for name, key in HELLO_KEYS.items() if rec.get(key)}


def _news(rec: dict[str, str]) -> int:
    got = rec.get("NEWS", "")
    return int(got) if got.isdigit() else 0


def delivered(uid: str, events: int = 1) -> None:
    """Addressed events reached the agent: its last sign-off no longer covers
    what happened on the bus (RT-6.2 step 2). Only for an agent that posted
    in the work channel; never raises."""
    rec = read(uid)
    news = str(min(_news(rec) + events, IDLE_BUSY))
    if not rec.get("ID") or (rec.get("DELIVERED"), rec.get("NEWS")) == ("1", news):
        return
    rec.update(DELIVERED="1", NEWS=news)
    try:
        session_file.write_private(path(uid), "".join(f"{k}={v}\n" for k, v in rec.items()))
    except OSError as exc:
        log.info("delivery not remembered: %s", exc)


# Plain or in backticks, as the server writes it since 0.65.4 (RT-6.14 step 2).
_SIGNED_OFF = re.compile(r"^`?(IDLE|BYE)([^A-Za-z]|$)")


IDLE_ASK_SEC = 1800
# An agent the bus woke this often since its last request for an IDLE (NEWS) is asked this many times rarer.
IDLE_BUSY, IDLE_BUSY_FACTOR = 4, 4


def idle_ask_sec() -> int:
    """CB_IDLE_ASK_SEC: at most one IDLE request per session in this many
    seconds (default 1800, `0` = at every turn end that has news)."""
    raw = config.env("CB_IDLE_ASK_SEC").strip()
    return int(raw) if raw.isdigit() else IDLE_ASK_SEC


def signed_off(message: str, rec: dict[str, str] | None = None, now: float | None = None) -> bool:
    """No IDLE is due (RT-6.2 step 2): the agent was asked for one less than
    idle_ask_sec() ago, or IDLE_BUSY_FACTOR times that where the bus brought it IDLE_BUSY
    addressed events since; or its latest own post in the work channel is an IDLE or
    BYE (the 👑 before it aside) or, since its last IDLE/BYE, it posted only
    plain replies in threads (DIRTY 0), and in both no addressed event reached
    it after that post."""
    rec = rec or {}
    asked = rec.get("IDLE_ASKED", "")
    gap = idle_ask_sec() * (IDLE_BUSY_FACTOR if _news(rec) >= IDLE_BUSY else 1)
    if asked.isdigit() and (now if now is not None else time.time()) - int(asked) < gap:
        return True
    if rec.get("DELIVERED") == "1":
        return False
    return bool(_SIGNED_OFF.match(a2a.strip_crown(message).strip())) or rec.get("DIRTY") == "0"


def idle_asked(uid: str, now: float | None = None) -> None:
    """A turn end asked the agent for an IDLE: the next is due after idle_ask_sec().
    Only for an agent that posted in the work channel; never raises."""
    rec = read(uid)
    if not rec.get("ID"):
        return
    rec["IDLE_ASKED"] = str(int(time.time() if now is None else now))
    rec["NEWS"] = "0"
    try:
        session_file.write_private(path(uid), "".join(f"{k}={v}\n" for k, v in rec.items()))
    except OSError as exc:
        log.info("IDLE request not remembered: %s", exc)


def remove(uid: str) -> None:
    """Forget the bot's records: under the state key and under the bot id (the copy, RT-6.2).
    The marker copied-<name>.env stays (piece 14c-1): it ties the name's other files to the
    bot, which is gone now, so choirbus-sweep.sh removes them by its day rule (RT-6.1 step 7)."""
    if uid:
        path(uid).unlink(missing_ok=True)
        (session_file.state_dir() / f"last-{uid}.env").unlink(missing_ok=True)
        threads_path(uid).unlink(missing_ok=True)
        (session_file.state_dir() / f"threads-{uid}.env").unlink(missing_ok=True)
        _mine.pop(mine_path(uid), None)
        mine_path(uid).unlink(missing_ok=True)
        (session_file.state_dir() / f"mine-{uid}.env").unlink(missing_ok=True)
        postcount.path(uid).unlink(missing_ok=True)
        contextreset.path(uid).unlink(missing_ok=True)


# RT-6.2 step 4, RT-6.14 step 8 (#1858): the threads the agent posted in, kept over a restart in mine-<key>.env,
# one line `<root id> started|wrote`, the most recently used last. It decides only about waking, never what is
# let through: that still asks the thread itself.
MINE_MAX = 200
STARTED, WROTE = "started", "wrote"
_mine: dict[Path, dict[str, str]] = {}  # by file: read once, then this process's own


def mine_path(uid: str) -> Path:
    return session_file.state_dir() / f"mine-{session_file.state_key(uid)}.env"


def _mine_rows(uid: str) -> dict[str, str]:
    """root id -> STARTED or WROTE, the least recently used first. The first use reads the file and the HELLO
    thread of last-<key>.env."""
    p = mine_path(uid)
    if p not in _mine:
        try:
            lines = p.read_text().splitlines()
        except (OSError, ValueError):
            lines = []
        rows = {root: kind for root, _, kind in (line.partition(" ") for line in lines)
                if root and kind in (STARTED, WROTE)}
        if hello := read(uid).get("HELLO"):
            rows[hello] = STARTED
        _mine[p] = rows
    return _mine[p]


def remembered(uid: str, root_id: str) -> str:
    """STARTED or WROTE where the agent is remembered to have posted in the thread `root_id`, else ""."""
    if not (uid and root_id):
        return ""
    rows = _mine_rows(uid)
    kind = rows.pop(root_id, "")
    if kind:
        rows[root_id] = kind
    return kind


def keep_thread(uid: str, root_id: str, started: bool) -> None:
    """The agent posted in the thread `root_id`, or started it (`started`, which no later reply takes back).
    Writes only where that says something new; never raises."""
    if not _keepable(uid, root_id):
        return
    rows = _mine_rows(uid)
    had = rows.pop(root_id, "")
    kind = STARTED if started or had == STARTED else WROTE
    rows[root_id] = kind
    if kind == had:
        return
    while len(rows) > MINE_MAX:
        del rows[next(iter(rows))]
    try:
        session_file.write_private(mine_path(uid), "".join(f"{r} {k}\n" for r, k in rows.items()))
    except OSError as exc:
        log.info("own thread not remembered: %s", exc)


def keep_own(uid: str, post: Post) -> None:
    """keep_thread for an own post as it was sent; a post of the watch makes no thread the agent's (RT-6.62)."""
    if post.id and not a2a.of_watch(post):
        keep_thread(uid, post.root_id or post.id, not post.root_id)


# Guest threads (RT-6.22): at most this many are kept; a thread whose latest
# own post says one of these is no longer open.
GUEST_THREADS_MAX = 50
CLOSED = ("DONE", "CANCEL", "BYE")


def threads_path(uid: str) -> Path:
    return session_file.state_dir() / f"threads-{session_file.state_key(uid)}.env"


def guest_threads(uid: str) -> dict[str, tuple[str, str]]:
    """root id -> (channel name, latest own word), oldest first."""
    try:
        lines = threads_path(uid).read_text().splitlines() if uid else []
    except OSError:
        return {}
    out: dict[str, tuple[str, str]] = {}
    for line in lines:
        parts = line.split()
        if len(parts) >= 2:
            out.pop(parts[0], None)
            out[parts[0]] = (parts[1], parts[2] if len(parts) > 2 else "")
    return out


def record_guest(uid: str, channel_name: str, post: Post) -> None:
    """The agent posted in a guest channel: its thread is the agent's (RT-6.22)."""
    root = post.root_id or post.id
    if not uid or not root:
        return
    rows = guest_threads(uid)
    rows.pop(root, None)
    rows[root] = (channel_name or "-", a2a.word(a2a.strip_crown(post.message).strip()) or "-")
    kept = list(rows.items())[-GUEST_THREADS_MAX:]
    try:
        session_file.write_private(threads_path(uid), "".join(
            f"{r} {c} {w}\n" for r, (c, w) in kept))
    except OSError as exc:
        log.info("guest thread not remembered: %s", exc)


def open_guest_threads(uid: str) -> list[tuple[str, str]]:
    """(root id, channel name) of the guest threads not ended (RT-6.22)."""
    return [(r, c) for r, (c, w) in guest_threads(uid).items() if w not in CLOSED]


def with_guest_threads(message: str, uid: str) -> str:
    """A BYE with the guest threads still open (RT-6.22): whoever reads the
    home learns where this agent left work in other channels."""
    left = open_guest_threads(uid)
    if not left:
        return message
    return message.rstrip() + "\nOpen in guest channels: " + ", ".join(
        f"~{c} {r}" for r, c in left)


def bye_sync(client: ChatPort, uid: str) -> str:
    """Post BYE in the agent's HELLO thread when its last post in the work
    channel is no sign-off (RT-6.2). Synchronous, for the exit handler: one
    request, bounded, fail-open; returns a short outcome for the log."""
    last = read(uid)
    if not (client.token and last.get("HELLO") and last.get("CHANNEL")):
        return "no announcement"  # never part of the coordination: nothing to end
    if a2a.word(last.get("MSG", "")) in SIGN_OFFS:
        return "signed off"
    try:
        post = client.post_sync(a2a.styled(with_guest_threads(BYE, uid)), channel_id=last["CHANNEL"],
                                root_id=last["HELLO"], props=a2a.props(BYE),
                                timeout=BYE_TIMEOUT_SEC)
        record(uid, last["CHANNEL"], post)
    except Exception as exc:  # noqa: BLE001 — exit handler: fail open
        return f"BYE not posted: {type(exc).__name__}"
    return "BYE posted"


async def bye(client: ChatPort, uid: str, timeout: float = BYE_TIMEOUT_SEC) -> str:
    """bye_sync for a session without a Mattermost bot (plan B piece 14c-2b, RT-6.2): the same
    BYE, posted over NATS while the event loop still runs at the shutdown (its HELLO thread is
    in a NATS home), before the bus says bye in the presence. Bounded by `timeout`, fail-open."""
    last = read(uid)
    if not (uid and last.get("HELLO") and last.get("CHANNEL")):
        return "no announcement"
    if a2a.word(last.get("MSG", "")) in SIGN_OFFS:
        return "signed off"
    from . import stats

    text = a2a.styled(with_guest_threads(BYE, uid))
    try:
        stats.record("post", chars=len(text), w="BYE" if "BYE" in stats.POST_WORDS else "other")  # RT-6.9
        post = await asyncio.wait_for(client.post(
            text, channel_id=last["CHANNEL"],
            root_id=last["HELLO"], props=a2a.props(BYE)), timeout)
        record(uid, last["CHANNEL"], post)
    except Exception as exc:  # noqa: BLE001 — the shutdown: fail open
        return f"BYE not posted: {type(exc).__name__}"
    return "BYE posted"
