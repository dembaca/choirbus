"""Hook API: the turn hooks and the shell scripts ask the MCP server, not
Mattermost (RT-6.17 in docs/arc42/06-runtime-view.md).

The hooks (hooks/*.sh) and the scripts an agent runs (cli/choirbus-listen.sh,
-post, -poll, -status) hold no bot token. They call this small HTTP API
instead, served next to the WebSocket inbox in the server's event loop:

    GET  /v1/me             {user_id, username, project, crown_until, channel, state_key?}
    GET  /v1/pending        {count[, stall: 1][, channels: [{id, type, pending, fyi}]]}
                            (?detail=1: up to 5 channels, with fyi counts)
    GET  /v1/last-post      {at, message, signed_off[, release][, unanswered][, card][, back]}: the own latest
                            post in the work channel; release {newest, line}: the notice of a
                            release the bridge's signed record names (CB_RECORDS_URL), for
                            the turn-end banner (RT-6.30);
                            ?unanswered=1: unanswered [{post_id, root_id, channel, author}],
                            the posts that wait for an answer in their thread and were not
                            reminded of yet; reading marks nothing (RT-6.2 step 2)
    POST /v1/reminded       {post_ids: [...]} → {ok, marked}: the caller blocked a turn end
                            for these posts, so none blocks again (RT-6.2 step 2)
    GET  /v1/posts          {channel, posts: [{id, user_id, root_id, create_at, type,
                            message, to, intent, fyi, quiet, gated, names_agent, agent_thread,
                            absent[, files]}]},
                            work channel
                            (or ?channel=ID|NAME of the project or default
                            channel, else 403), newest first (?limit=N, at
                            most 200, or ?since=MS)
    GET  /v1/ask-reactions  {fresh}: reactions to open asks not handed over yet
    POST /v1/presence       {state: working|idle|listening|bus, label?, until?, prompt_at?} → {ok}
                            (idle, listening: the turn ended, open permission
                            prompts close, a subagent's only when the turn's
                            /v1/background names none; working with prompt_at, epoch s: the person's
                            prompt, the main conversation's older ones close, RT-6.13)
    POST /v1/permission/asked {tool, subagent} → {}: Claude Code opened a permission prompt
                            (PermissionRequest hook, RT-6.13 step 5)
    POST /v1/rebind/arm     {reason?: clear|resume} → {armed}: /clear, /resume or /branch under
                            this server's id; the hidden tool `rebind_session` may take the new id
                            once, within `armed` seconds or (resume, null) at the next prompt (RT-6.60)
    POST /v1/denied         {tool, preview, reason} → {}: auto mode refused a tool call
                            (PermissionDenied hook, bounded again, RT-6.13 step 8)
    GET  /v1/denied         {denied: [{tool, preview, reason, at_ms}], asked_after} (RT-6.13 step 8)
    POST /v1/denied/reminded {} → {}: the Stop hook asked once, the list is empty now
    POST /v1/card/reminded  {} → {}: the Stop hook gave last-post's `card` reminder (a card
                            without a task, RT-6.14 step 1): none again in this process
    POST /v1/usage          {ctx?, ctx_size?, five_hour?: {used?, resets_at?},
                            seven_day?: {…}} → {ok} (the status line's numbers, RT-6.10
                            step 3, ADR-008: valid fields kept, the rest ignored)
    POST /v1/stat           {k: turn|turn_end|block|compact|wake|transcript|inject|usage, …} → {ok}
                            (one overhead counter, RT-6.9: the hooks of a keyless
                            session cannot reach the server's state dir, RT-6.18)
    POST /v1/files          ?name=N[&channel=ID|NAME | &root=ID | &to=AGENT], the raw bytes
                            (at most attach.FILE_MAX, refused before they are read) →
                            {file_id, name, type, size, channel}: checked and uploaded
                            to the home, a guest channel, the lobby or a DM of the bot
                            (else 403), for a post's `files` (RT-6.33, ADR-012)
    POST /v1/post           {message, channel_id?, channel?, root_id?, to?, kind?, files?} →
                            what post_message returns, a refusal included;
                            channel: the home, a guest channel or the lobby by
                            name (RT-6.22), any other a 400, nothing joined
    POST /v1/reply          {root_id, message, channel_id?, to?, kind?, files?} → what
                            reply_in_thread returns (choirbus-post.sh): the tools'
                            own code (server.py), not a second implementation
    GET  /v1/turn-end       {action: drain|answer|signoff|idle, reason?, banner?, pending?,
                            posts?, listen_since?, listen_until?} (?drains=N&signoff_asked=0|1
                            &by_bus=0|1&push=0|1&listen_since=S&unanswered=0|1): the Stop hook's
                            decision, words and listen window for a turn plugin (RT-6.20)
    GET  /v1/wake           {wake, reason: dm|stall|reaction|addressed|digest|'', count, text}
                            (?since=MS&until=S): the listener's decision inside the
                            listen window (RT-6.20), the inbox opened for it (RT-6.2
                            step 4); ?wait=S (at most MAX_WAIT_SEC,
                            until optional): a long poll held until that decision
                            wakes or S passed, reason "replaced" when a newer one
                            took over (ADR-009 phase 1, RT-6.17 step 7)
    POST /v1/context-reset  {action: prepare|none, reason?, banner?}: the Stop hook, a long
                            session (RT-6.68)
    GET  /v1/handoff        {context} (?runtime=claude-code|opencode|pi): the own
                            latest posts and the bus skill after a compaction,
                            the skill verbatim unless the runtime's cap would cut
                            it (RT-6.7, RT-6.20)
    GET  /v1/instructions   {instructions}: the MCP instructions this server serves its
                            model, for a harness that cannot receive an MCP server's
                            instructions itself (pi's exposure direct, RT-6.27, #153)

HTTP/1.1 on 127.0.0.1 only, an ephemeral port, one random key per server: every
request carries ``Authorization: Bearer <key>``, compared in constant time, or
gets 401 (a malformed request: 400, before the key is looked at). 503 means
no bus session: the session has no NATS name yet (every route keys by the NATS
name, identity.py; no session holds a Mattermost bot, ADR-032). 502 means the chat failed. At most
MAX_CONNECTIONS connections at once and MAX_HEAVY_RUNS Mattermost-heavy requests; a check of
/v1/wake ends with its slot when its caller leaves, a route that writes never does.
The hooks find endpoint and key in CB_BUS_ENDPOINT / CB_BUS_KEY, else in the
discovery file ``endpoint-sid-<key>.env`` (0600) in the state dir, keyed like the
session file (session_file.keyed_path: the Claude Code session, else the
workspace), with the bot's id once known; it is removed when the server ends.
A file of another server that still runs is not overwritten: one MCP server
per workspace, and per Claude Code session id (a harness started from a Claude
Code shell inherits it; the file names each server's MCP client, warning()).
No file is keyed on /, the home directory or above it (session_file.unkeyed):
the server waits for the client's roots or a variable naming the workspace.

The answers come from the server's own modules, no script runs behind them:
the status from lease.py, the pending count from unread.py.
"""

from __future__ import annotations

import asyncio
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import sys
import time
from collections.abc import Awaitable, Callable, Collection, Coroutine, Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

from . import config
from . import (
    a2a, asklapse, asks, attach, channel, consoleid, contextreset, ctxhandover, denials, files, foreignview, gate, hellocard, homeaccess, identity, joined, lease, life, model, opencall, owners, ownpost, promptorigin,
    rebind, release, rolewake,
    session_file, stall, startstage, stats, statuspost, tasks, threadread, turnend, unanswered, unread, usage,
)
from .homes import watched_channel_ids
from .ids import NATS_DM, NATS_POST, InvalidId, mm_name, post_id_arg
# model.NotAllowed and model.NotFound stay qualified below: attach.NotAllowed,
# a refused file, is a different one.
from .model import Post, Refused
from .session_file import _pid_alive

if TYPE_CHECKING:
    from .port import ChatPort

log = logging.getLogger(__name__)

FILE_PREFIX = "endpoint"
MAX_BODY = 64 * 1024
MAX_HEADERS = 64
READ_TIMEOUT_SEC = 5.0
# Writing the answer to a client that does not read it gives up after this.
WRITE_TIMEOUT_SEC = 5.0
# Connections served at once; one more is closed without an answer.
MAX_CONNECTIONS = 32
# Requests that make several Mattermost calls each (pending, presence) at once.
MAX_HEAVY_RUNS = 2
# The pending detail reads up to six channels' posts.
ROUTE_TIMEOUT_SEC = 90.0
PRESENCE = ("working", "idle", "listening", "bus")
MAX_LABEL = 64
# A listen window ends within Claude Code's 2 h limit; a day is ample.
MAX_UNTIL_AHEAD_SEC = 86400
MAX_POSTS = 200
# Thread reads one /v1/posts request may make for agent_thread and my_thread
# (RT-6.6 step 5, RT-6.2 step 4; each root read once and kept, so only new
# roots count). A reply beyond it stays unmarked, as without the marks (before
# #214 and #220): the crown wakes for it, the listener's last MAX_POSTS posts
# decide its threads; the next request reads on. Never a wrong suppression.
MAX_THREAD_READS = 20
# The long poll of GET /v1/wake?wait=S (ADR-009 phase 1, RT-6.17 step 7): held
# at most MAX_WAIT_SEC; checked again when the inbox queues an event (ring),
# no sooner than MIN_GAP_SEC after the last check, and at the latest every
# RECHECK_SEC for what the inbox does not see (a digest coming due, an inbox
# not connected yet): as often as the plugin's timer polled before.
MAX_WAIT_SEC = 55
MIN_GAP_SEC = 1.0
RECHECK_SEC = 15.0
# The empty answer's reason for a long poll a newer one of the session replaced.
REPLACED = "replaced"
_REASONS = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
            413: "Payload Too Large", 422: "Unprocessable Entity", 502: "Bad Gateway",
            503: "Service Unavailable"}

Reply = tuple[int, dict[str, Any]]
Route = Callable[[Any, Mapping[str, str], Mapping[str, Any]], Awaitable[Reply]]
_UID = re.compile(r"[a-z0-9]{26}")
# One per waiting long poll; ring() sets them all (ADR-009 phase 1).
_bells: set[asyncio.Event] = set()


_ONE_AGENT_HOOKS = ("one agent, one bot (RT-6.18 step 6). Continue that session or start a new corral session")


def client_session_refusal(sent: str, environ: Mapping[str, str] | None = None, *,
                           unnamed_ok: bool = False) -> str:
    """Why the hook API refuses a caller, or "" (RT-6.18 step 6): a server
    started for one OpenCode session (OPENCODE_SESSION_ID in its environment)
    serves that one; a hook call naming another one is refused, so a second OpenCode process
    or a restarted one never sets this bot's presence or reads its posts. A call naming
    none is refused too (#469): the shell scripts of another session in the same checkout,
    or under a corral relay's CB_BUS_ENDPOINT, name none, and must not speak as this
    session's agent; the plugin names its session on every call, and a shell script names
    it when its shell has OPENCODE_SESSION_ID. unnamed_ok: a route that needs no session
    (POST /v1/waiting, sent before one is bound)."""
    own = (os.environ if environ is None else environ).get("OPENCODE_SESSION_ID", "")
    if not own or (not sent and unnamed_ok) or (sent and hmac.compare_digest(sent.encode(), own.encode())):
        return ""
    return ("this bus serves another OpenCode session: " + _ONE_AGENT_HOOKS)


def ring() -> None:
    """Something was queued for the agent: a waiting long poll checks again.
    The inbox calls it, in the server's event loop (server._get_inbox)."""
    for bell in _bells:
        bell.set()


class BadRequest(ValueError):
    pass


class Forbidden(ValueError):
    """A request the key does not cover: a 403."""


# How long another server's hook API may take to show it is alive.
PROBE_TIMEOUT_SEC = 1.0
# Marks the start check of another server (_answers): it found this one through the workspace's
# file, not under its own session id, so it binds nothing (RT-6.60 step 4, review of #1232).
PROBE_HEADER = "x-bus-probe"
# How often a server whose endpoint file another installation's server holds looks whether
# that one still runs (#1335), and how many unanswered probes of a living pid it takes before
# this one takes the file over: a busy server is not a dead one.
CLASH_RECHECK_SEC = 2.0
CLASH_MISSES = 3


def _status(endpoint: str, key: str) -> int:
    """The HTTP status the server at this loopback endpoint (http://127.0.0.1:<port>) gives an
    authenticated GET /v1/me within PROBE_TIMEOUT_SEC; 0 for none."""
    host, _, port = urlsplit(endpoint).netloc.rpartition(":")
    if host != "127.0.0.1" or not port.isdigit() or not key:
        return 0
    conn = http.client.HTTPConnection(host, int(port), timeout=PROBE_TIMEOUT_SEC)
    try:
        conn.request("GET", "/v1/me", headers={"Authorization": f"Bearer {key}", PROBE_HEADER: "1"})
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return 0
    finally:
        conn.close()


def _answers(endpoint: str, key: str) -> bool:
    """The server at this endpoint answers for its key. Listening is not enough: an orphan
    whose event loop is stuck still accepts connections. A 403 answers too: a server that
    serves an OpenCode session refuses a probe that names none (#469)."""
    return _status(endpoint, key) in (200, 403)


def _runs(path: Path, data: Mapping[str, str], key: str) -> bool:
    """Whether the server that wrote `path` (`data`) still runs. One of another installation
    also counts while its bus is down (503): its file is not this one's to take (#1335)."""
    endpoint = config.value(dict(data), "CB_BUS_ENDPOINT")
    if _answers(endpoint, key):
        return True
    stated = {"install": config.value(dict(data), "CB_INSTALL"),
              "console": config.value(dict(data), "CB_BUS_CONSOLE")}
    return _other_installation(path, stated) and _status(endpoint, key) == 503


NEEDS_BOT = ("a DM or a Mattermost post's channel needs a Mattermost bot, and no session holds "
             "one (ADR-032, RT-6.33): upload to the home, a guest channel or the lobby, or to a "
             "thread there")
NO_NAME = ("no Mattermost bot in this session and its NATS bus is not up yet, so it has no NATS "
           "name to answer for (plan B piece 14c-2b, RT-6.17): try again in a moment")
# A 503's reason while the gate is closed (RT-6.48 step 11, #1469); the settings' reason follows.
GATED = "this session stays off the bus and session_start cannot help; tell your human: "


def _no_bot_reason(client: ChatPort | None) -> str:
    """Why a session is not served: with a client, its NATS bus is not up (no name yet; every
    session runs without a bot, ADR-032); without one, the closed gate's reason as `/v1/login`'s
    start report says it (sanitised: one line, long runs redacted), else ''."""
    if client is not None:
        return NO_NAME
    from . import hostsettings

    why = hostsettings.gate()
    return GATED + startstage.sanitise(why) if why else ""


def served(client: ChatPort) -> bool:
    """The hook API answers for this client (RT-6.17) once it has its NATS name (identity.key_now).
    Never a wrong key: a session whose bus is down has no name and gets 503. Authentication is
    this server's own key (_authorized)."""
    return bool(identity.key_now(client))


def _other_installation(path: Path, other: Mapping[str, Any] | None) -> bool:
    """Whether the server that holds `path` is of another Choirbus installation than this one
    (#1335): both state an installation and they differ; where one states none (a server
    whose served settings failed has no login settings), both name a console and those
    differ. Never for a session's own file (endpoint-sid-): a session with an id is at one
    installation."""
    if not other or path.name.startswith(f"{FILE_PREFIX}-sid-"):
        return False
    theirs, mine = str(other.get("install", "")), session_file.install()
    if not (theirs and mine):
        theirs, mine = str(other.get("console", "")), consoleid.own()
    return bool(theirs and mine) and theirs != mine


def _silent_owner(path: Path, found: Mapping[str, Any] | None) -> bool:
    """Whether the owner of the endpoint file `path` did not answer (`found` is None) although
    the file names a process that may still run."""
    return found is None and _pid_alive(config.value(session_file.parse(path), "CB_BUS_PID"))


def _private_tmp(path: Path, values: Mapping[str, str]) -> Path:
    """`values` as KEY=value lines in a new 0600 file beside `path`, to be renamed to it."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("".join(f"{k}={v}\n" for k, v in values.items()))
    return tmp


def file_path() -> Path:
    """Where the hooks find endpoint and key (cb_bus in cli/choirbus-lib.sh)."""
    return session_file.keyed_path(FILE_PREFIX)


class HookAPI:
    """The server side of RT-6.17: one per MCP server."""

    def __init__(self, get_client: Callable[[], Awaitable[ChatPort | None]],
                 key: str | None = None) -> None:
        self._get_client = get_client
        self.key = key or secrets.token_urlsafe(32)
        self.endpoint = ""
        self._server: asyncio.Server | None = None
        self._file: Path | None = None
        # The file a rekey is moving away from, while it is still on disk
        # beside the new one: the exit work removes both (RT-6.10).
        self._moving: Path | None = None
        # The clash file this server wrote beside another installation's endpoint file
        # (#1335), and the task that watches that server meanwhile.
        self._clash: Path | None = None
        self._watch: asyncio.Task[None] | None = None
        self._open = 0
        self._heavy = asyncio.Semaphore(MAX_HEAVY_RUNS)
        self._writes = False
        # Another live server owns this workspace's file (RT-6.17 error handling).
        self.conflict: dict[str, Any] | None = None
        # The directory no file is keyed on (/, home or above), while it is the key.
        self.unkeyed = ""
        # The MCP client's name (clientInfo), written into the file.
        self.client = ""
        # The waiting long poll of /v1/wake (ADR-009), and when the session's
        # last check of one ended (loop time): MIN_GAP_SEC runs from there.
        self._poll: _Poll | None = None
        self._checked = float("-inf")

    async def start(self, *, write_file: bool = True) -> str:
        """Listen on 127.0.0.1 and (by default) write the discovery file."""
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.endpoint = f"http://127.0.0.1:{port}"
        self._writes = write_file
        if write_file:
            self._write_file()
            session_file.on_state_key(self._note_state_key)
            session_file.on_alias(self._note_alias)  # #413: the readable name, when it lands
        return self.endpoint

    def _note_state_key(self) -> None:
        """The kept state's key became the NATS name (RT-6.2 step 9): into the file, while
        it is this server's, so choirbus-sweep.sh keeps that name's files (RT-6.1 step 7)."""
        if self._file is None:
            return
        try:
            if config.value(session_file.parse(self._file), "CB_BUS_KEY") == self.key:
                self._write_file()
        except OSError as exc:
            log.info("hook API: endpoint file not updated: %s", exc)

    def _note_alias(self) -> None:
        """The session's own record stated a readable name (#413): into the file, while it
        is this server's, so the status line can show it beside the NATS name."""
        if self._file is None:
            return
        try:
            if config.value(session_file.parse(self._file), "CB_BUS_KEY") == self.key:
                self._write_file()
        except OSError as exc:
            log.info("hook API: endpoint file not updated: %s", exc)

    def rekey(self) -> None:
        """The workspace is known now (the client's roots arrived): the file
        moves to its name, if another live server does not own that one."""
        if not self._writes or self._server is None or self._file == file_path():
            return
        # The new file first, then the old one goes: a shell never finds neither.
        # Both are named for the exit work (RT-6.10) while they are both there:
        # `_file` kept pointing at the new one only, and clearing it first left
        # the new file beyond any cleanup's reach (review of #34).
        old, self._moving = self._file, self._file
        try:
            self._write_file()
        except OSError as exc:
            log.warning("hook API: endpoint file not written: %s", exc)
        if old is None:
            self._moving = None
            return
        if self._file == old:
            # Nothing took the old file's place (unkeyed, another server's, or
            # the write failed): it goes, as when `_file` was cleared first.
            self._file = None
        self._unlink_own(old)
        self._moving = None

    def note_client(self, name: str) -> None:
        """The MCP client's name from the handshake: into the file, while it is
        this server's, so a second server can say whose file it is."""
        self.client = " ".join(str(name).split())[:64]
        if self._file is None:
            return
        try:
            if config.value(session_file.parse(self._file), "CB_BUS_KEY") == self.key:
                self._write_file()
        except OSError as exc:
            log.info("hook API: endpoint file not updated: %s", exc)

    def warning(self) -> str:
        """Why the hooks and shell scripts here do not reach this server, or ''."""
        if self.unkeyed:
            return (f"no endpoint file: the workspace would be {self.unkeyed}, which is / or "
                    "the home directory (or above it), so the hooks and shell scripts here "
                    "find no server until the MCP client names its workspace (roots). Set "
                    "CB_WORKSPACE in the server's env or start it in the project (RT-6.17)")
        if not self.conflict:
            return self._taken()
        if self._clash is not None:
            return self._clash_text(self.conflict)
        other = self.conflict.get("client", "")
        who = f"pid {self.conflict['pid']}" + (f", client {other}" if other else "")
        text = (f"another MCP server ({who}) owns {self.conflict['file']}: the hooks and "
                "shell scripts here reach that one, not this one. ")
        if not Path(self.conflict["file"]).name.startswith(f"{FILE_PREFIX}-sid-"):
            return text + ("Run one MCP server per workspace: close the other window or "
                           "instance, then restart this one (RT-6.17)")
        mine = f" (this server's client is {self.client})" if self.client and self.client != other else ""
        return text + (f"It has the same CLAUDE_CODE_SESSION_ID{mine}: a harness started from "
                       "a Claude Code shell inherits it. Start that harness with "
                       "`env -u CLAUDE_CODE_SESSION_ID …` (RT-6.17)")

    def _clash_text(self, conflict: Mapping[str, Any]) -> str:
        """The warning where the other server is of another installation (#1335): for the
        person, both consoles and the remedy."""
        theirs = consoleid.shown(conflict.get("console") or "")
        mine = consoleid.shown(consoleid.own())
        return (f"another MCP server (pid {conflict['pid']}) of another Choirbus installation owns "
                f"{conflict['file']}: it follows the console {theirs}, this one {mine}. The hooks and "
                "shell scripts here do not reach this server, and those that name no console are "
                "refused. Tell your human: run each installation's harness in its own folder or git "
                "worktree, or set CB_JOIN_URL in the shell's environment to the console meant (the "
                "person sets it, never the agent) (RT-6.17)")

    def _mark_clash(self, path: Path) -> None:
        """Keep the clash file as `self.conflict` says (#1335): written beside `path` while its
        server is of another installation, else removed. It names this server's endpoint and
        key, so a shell counts it only while this server answers (cb_console_clash)."""
        target = (path.with_name(f"{path.stem}.{os.getpid()}.clash")
                  if _other_installation(path, self.conflict) else None)
        old, self._clash = self._clash, target
        if old is not None and old != target:
            self._unlink_own(old)
        if target is None:
            return
        session_file.judge_written(target.parent)
        os.replace(_private_tmp(target, {
            "CB_BUS_ENDPOINT": self.endpoint, "CB_BUS_KEY": self.key, "CB_BUS_PID": str(os.getpid()),
            "CB_BUS_CONSOLE": consoleid.own(), "CB_INSTALL": session_file.install()}), target)
        if self._watch is None or self._watch.done():
            self._watch = asyncio.get_running_loop().create_task(self._watch_clash())

    async def _watch_clash(self) -> None:
        """While this server's clash file stands: once the other server is gone, take its
        endpoint file over, which removes the clash file (#1335)."""
        misses = 0
        while self._clash is not None and self.conflict:
            await asyncio.sleep(CLASH_RECHECK_SEC)
            misses = await self._look_at_owner(misses)

    async def _look_at_owner(self, misses: int) -> int:
        """One look at the server that holds the file; returns the looks in a row that a
        living pid did not answer."""
        conflict = self.conflict
        if self._clash is None or not conflict:
            return 0
        path = Path(conflict["file"])
        found = await asyncio.to_thread(self._foreign, path)
        if self._clash is None or found == conflict:
            return 0
        if _silent_owner(path, found) and misses + 1 < CLASH_MISSES:
            return misses + 1
        try:
            self._write_file()
        except OSError as exc:
            log.warning("hook API: endpoint file not written: %s", exc)
        return 0

    def _taken(self) -> str:
        """Another live server took this one's endpoint file, or '' (#469): a server of a
        harness session takes it from one that serves only the workspace (_foreign). For the
        OpenCode plugin's reload that is its own successor; for any other server of the
        checkout (Cursor, one run by hand) it is said here, as for a second server."""
        if self._file is None:
            return ""
        data = session_file.parse(self._file)
        pid = config.value(data, "CB_BUS_PID")
        if not data or config.value(data, "CB_BUS_KEY") in ("", self.key) or not _pid_alive(pid):
            return ""
        other = config.value(data, "CB_BUS_CLIENT")
        who = f"pid {pid}" + (f", client {other}" if other else "")
        return (f"another MCP server ({who}), which serves a harness session, took {self._file}: "
                "the hooks and shell scripts here reach that one, not this one. Run one MCP "
                "server per workspace (RT-6.17)")

    def _foreign(self, path: Path) -> dict[str, Any] | None:
        """The file of another server that still runs: a second server in the
        same workspace, or a harness started from a Claude Code shell with its
        session id, must not take the first one's hooks and scripts. A newer
        server of the same session (`claude --continue`) takes the file over:
        the old one is gone by then."""
        data = session_file.parse(path)
        pid = config.value(data, "CB_BUS_PID")
        key = config.value(data, "CB_BUS_KEY")
        if not data or key == self.key or not _pid_alive(pid):
            return None
        # #469: a server of a harness session takes the file over from one that serves only
        # the workspace: the OpenCode plugin binds a session after the location's server
        # started, and the reload's new server starts while the old one still answers.
        if (config.value(data, "CB_TIE").startswith("workspace:")
                and not session_file.tie().startswith("workspace:")):
            log.warning("hook API: %s taken from the workspace's server (pid %s, client %s): "
                        "this server serves a harness session (RT-6.17)", path, pid,
                        config.value(data, "CB_BUS_CLIENT") or "unknown")
            return None
        if not _runs(path, data, key):
            return None  # a crash or a stuck orphan left it behind; its pid may be reused
        return {"file": str(path), "pid": int(pid), "client": config.value(data, "CB_BUS_CLIENT"),
                "install": config.value(data, "CB_INSTALL"), "console": config.value(data, "CB_BUS_CONSOLE")}

    def _write_file(self) -> None:
        path = file_path()
        self.unkeyed = session_file.unkeyed()
        if self.unkeyed:
            self.conflict = None
            log.warning("hook API: %s", self.warning())
            return
        # One state folder since 0.113.0 (#356): a server of a release before 0.111.0, which
        # wrote `mm-agent-bus`, is no longer found here.
        self.conflict = self._foreign(path)
        self._mark_clash(path)
        if self.conflict:
            log.warning("hook API: %s", self.warning())
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        session_file.judge_written(path.parent)  # the key goes only into this user's folder (#356)
        # Every key under both names (docs/env-names.md): an older sweep,
        # plugin or hook of an update in progress reads the old one.
        values = {"CB_BUS_ENDPOINT": self.endpoint, "CB_BUS_KEY": self.key, "CB_BUS_PID": str(os.getpid()),
                  # The NATS name the kept state is keyed by (plan B piece 2b): the sweep
                  # keeps that name's files while CB_BUS_PID lives (RT-6.1 step 7).
                  **({"CB_STATE_KEY": key} if (key := session_file.nats_state_key()) else {}),
                  # The readable name the own record stated (#413): shown beside the
                  # NATS name by the status line; never a key of anything.
                  **({"CB_AGENT_ALIAS": alias} if (alias := session_file.nats_alias()) else {}),
                  **({"CB_BUS_CLIENT": self.client} if self.client else {}),
                  # The harness session this server serves, hashed as the latch's marker
                  # (#469): a shell of another session in the same workspace finds this
                  # file and must refuse it (cb_bus_file, RT-6.17 step 2).
                  "CB_TIE": session_file.tie(),
                  # The workspace this server serves, keyed as keyed_path keys it: a hook whose
                  # session ids name no file (after /clear or a resume) names this server as
                  # the cause by it, never speaks through it (cb_bus_moved_server, RT-6.57).
                  "CB_WORKSPACE_KEY": session_file.workspace_key(),
                  # Which console and installation this server is at (#1335): a shell that names
                  # another console refuses the file (cb_console_refusal), and a server of
                  # another installation writes its clash file beside it.
                  **({"CB_BUS_CONSOLE": console} if (console := consoleid.own()) else {}),
                  **({"CB_INSTALL": mine} if (mine := session_file.install()) else {})}
        tmp = _private_tmp(path, {k: v for name, value in values.items()
                                  for k, v in config.both(name, value).items()})
        # `_file` names the path before the file can exist: the exit work
        # (RT-6.10) removes the endpoint file by that name, and a SIGTERM
        # between the replace and the assignment leaves it behind. A real gap,
        # but not the flake of PR #27: that write happens before the client's
        # handshake, and the test sends SIGTERM only after it (review of #34).
        # A failed replace restores the earlier name, so a rewrite that fails
        # does not forget the file that is still there.
        old, self._file = self._file, path
        try:
            os.replace(tmp, path)
        except OSError:
            self._file = old
            raise

    def remove_file(self) -> None:
        """Remove the discovery file while it is still this server's: one that
        took the session over (`claude --continue`) may have written its own.
        A rekey's old file is still on disk beside the new one: it goes too.

        Unlink first, then forget: an exit work that runs between the two finds
        the names still set and tries again, which is harmless; clearing first
        left a file that nothing named (review of #34)."""
        path, moving, clash = self._file, self._moving, self._clash
        for left in (path, moving, clash):
            if left is not None:
                self._unlink_own(left)
        self._file, self._moving, self._clash = None, None, None

    def _unlink_own(self, path: Path) -> None:
        try:
            if config.value(session_file.parse(path), "CB_BUS_KEY") == self.key:
                path.unlink()
        except OSError:
            pass

    async def close(self) -> None:
        if self._poll is not None:
            self._poll.end()  # the server's exit ends the wait: it answers empty
        self.remove_file()
        if self._watch is not None:
            self._watch.cancel()
        if self._server is not None:
            self._server.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 1.0)
            except asyncio.TimeoutError:
                pass
            self._server = None

    # --- HTTP -------------------------------------------------------------------

    def _authorized(self, header: str) -> bool:
        return hmac.compare_digest(header.encode(), f"Bearer {self.key}".encode())

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._open >= MAX_CONNECTIONS:
            writer.close()  # too many at once: no answer, no work
            return
        self._open += 1
        try:
            await self._serve(reader, writer)
        finally:
            self._open -= 1

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            status, body = await self._respond(reader)
        except Exception as exc:  # noqa: BLE001 — a malformed request, never the key
            log.info("hook API: bad request (%s)", type(exc).__name__)
            status, body = 400, {"error": "bad request"}
        data = json.dumps(body).encode()
        head = (f"HTTP/1.1 {status} {_REASONS.get(status, '')}\r\n"
                "Content-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        try:
            writer.write(head.encode() + data)
            await asyncio.wait_for(writer.drain(), WRITE_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            writer.transport.abort()  # a client that does not read holds nothing
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def _respond(self, reader: asyncio.StreamReader) -> Reply:
        method, target, headers = await asyncio.wait_for(_read_head(reader), READ_TIMEOUT_SEC)
        if not self._authorized(headers.get("authorization", "")):
            return 401, {"error": "unauthorized"}
        length = int(headers.get("content-length") or 0)
        url = urlsplit(target)
        route = _ROUTES.get((method, url.path))
        # A file's bytes may be longer (RT-6.33); refused before they are read.
        if length < 0 or length > (attach.FILE_MAX if route is files_route else MAX_BODY):
            return 413, {"error": "body too large" if route is not files_route else
                         f"file over {attach.FILE_MAX // 2**20} MB"}
        raw = await asyncio.wait_for(reader.readexactly(length), READ_TIMEOUT_SEC) if length else b""
        if route is None:
            return 404, {"error": "no such route"}
        # RT-6.18 step 6: the hooks of another OpenCode session than the one this
        # server serves are refused, marked so the plugin tells its session.
        sent = headers.get(CLIENT_HEADER, "")
        if why := client_session_refusal(sent, unnamed_ok=route is waiting):
            log.warning("hook API %s %s refused: %s", method, url.path, why)
            return 403, {"error": why, "client_session": "refused"}
        # A hook or script found this server under its session id (RT-6.60 step 4): the first
        # prompt's rebind call then moves nothing, unless it is armed (step 2).
        # Another server's start check (PROBE_HEADER) found it through the workspace: no binding.
        rebind.note_bound(probe=bool(headers.get(PROBE_HEADER)))
        query = {k: v[-1] for k, v in parse_qs(url.query).items()}
        payload, refused = _body(route, method, raw, query)
        if refused is not None:
            return refused
        if route in _NO_CLIENT_ROUTES:
            # Need no chat client: a session asks before its server is up or a bot is
            # registered, and gets the answer whatever the bus session's state (#153,
            # #155, #198), the theft warning likewise (RT-6.34).
            try:
                return await route(None, query, payload)  # type: ignore[arg-type]
            except BadRequest as exc:  # the message, as for every other route (review of #362)
                return 400, {"error": str(exc)}
        try:
            client = await self._get_client()
        except Exception:  # noqa: BLE001 — no bus configured
            client = None
        if client is None or not served(client):
            # No chat to check the turn against, but a login may wait: its line goes
            # with the 503, so a session without a bot (plan B) does not lose the
            # approval (review of #230).
            answer: dict[str, Any] = {"error": "no bus session"}
            if why := _no_bot_reason(client):
                answer["no_bot"] = why
            if route is turn_end:
                if line := login_line():
                    answer["login"] = line
                answer.update(theft_fields())
            return 503, answer
        try:
            run = (self._wake(client, query, payload, reader) if route is wake
                   else self._run(route, client, query, payload))
            reply = await asyncio.wait_for(run, ROUTE_TIMEOUT_SEC)
        except (BadRequest, InvalidId) as exc:  # InvalidId: refused before any request (#81)
            return 400, {"error": str(exc)}
        except Forbidden as exc:
            return 403, {"error": str(exc)}
        except identity.NoName:  # the name went while the route ran (a bus stop, a restart)
            return 503, {"error": "no bus session", "no_bot": NO_NAME}
        except Exception as exc:  # noqa: BLE001 — Mattermost failed: the hook fails open
            log.info("hook API %s %s: %s", method, url.path, type(exc).__name__)
            return 502, {"error": "bus unreachable"}
        return reply

    async def _run(self, route: Route, client: ChatPort,
                   query: Mapping[str, str], payload: Mapping[str, Any]) -> Reply:
        state = payload.get("state") if route is presence else None
        if route in _SIGN_ROUTES or state == "bus":
            life.sign()
        elif route in _TAKE_UP_ROUTES:
            life.take_up()
        elif state in PRESENCE:
            life.turn(state == "working")  # before the slot: a turn begins or ends
        with owners.no_wait():  # #1420: a hook's call is over after 3 s
            if route not in _HEAVY_ROUTES:
                reply = await route(client, query, payload)
            else:
                async with self._heavy:  # each makes several Mattermost calls: a few at a time
                    reply = await route(client, query, payload)
        status, answer = reply
        if status == 200 and (answer.get("count", 0) > 0 if route is pending else
                              route is ask_reactions and answer.get("fresh", 0) > 0):
            life.pushed()  # the listener or the plugin wakes the agent with it
        return reply

    async def _wake(self, client: ChatPort, query: Mapping[str, str],
                    payload: Mapping[str, Any], reader: asyncio.StreamReader) -> Reply:
        """GET /v1/wake: the long poll, or one check (without wait, and wait=0). A wake is noted
        as pushed only while its caller is still there to take it."""
        long = "wait" in query and wait_sec(query) > 0
        with _caller(reader) as gone:
            reply = await (self._long_poll(client, query, payload, gone) if long else
                           _while_there(self._run(wake, client, query, payload), gone))
            if reply[1].get("wake") and not gone.done():
                life.pushed()
        return reply

    async def _wake_check(self, client: ChatPort, query: Mapping[str, str],
                          payload: Mapping[str, Any]) -> Reply:
        """One check of a long poll: the inbox connected first (it is the one
        that rings the next; never for a session that left the bus, #1700), then
        wake() in its slot."""
        await _inbox_open()
        return await self._run(wake, client, query, payload)

    async def _long_poll(self, client: ChatPort, query: Mapping[str, str],
                         payload: Mapping[str, Any], gone: asyncio.Future[bytes]) -> Reply:
        """GET /v1/wake?wait=S (ADR-009 phase 1, RT-6.17 step 7): hold the
        request until wake() says the agent wakes, by the rules it has
        without wait, and answer as it does; S seconds (at most MAX_WAIT_SEC)
        are a hard deadline: then empty, a check still running given up.
        Only looks, like wake(). One per session: a newer one ends it with
        reason "replaced" and gives up its check, the heavy slot with it; the
        client closing its side or the server's exit ends it empty. A slot is
        held only for a check; the session's checks are MIN_GAP_SEC apart,
        from the end of one to the start of the next."""
        wait = wait_sec(query)
        _wake_query(query)  # a bad since or until: 400 before an older wait ends
        loop = asyncio.get_running_loop()
        end = loop.time() + wait
        if self._poll is not None:
            self._poll.end(replaced=True)  # one waiting request per session
        poll = self._poll = _Poll()
        bell = asyncio.Event()
        _bells.add(bell)
        check: asyncio.Future[Reply] | None = None
        due = loop.time()  # the first check at once, as far as the session's gap allows
        try:
            while True:
                now = loop.time()
                if poll.over.is_set() or gone.done() or now >= end:
                    return 200, poll.answer()
                # Due: rung, or RECHECK_SEC after the last check; never sooner
                # than MIN_GAP_SEC after the end of the session's last check.
                at = max(now if bell.is_set() else due, self._checked + MIN_GAP_SEC)
                if now < at:
                    await _first(min(at, end) - now, gone, poll.over, *(() if bell.is_set() else (bell,)))
                    continue
                bell.clear()  # a ring from now on, during the check too, asks again
                check = asyncio.ensure_future(self._wake_check(client, query, payload))
                await _first(end - now, gone, poll.over, check)
                if not check.done():  # replaced, gone or the deadline
                    await _give_up(check)
                    return 200, poll.answer()
                self._checked = loop.time()
                reply = check.result()  # Mattermost failed: 502, as without wait
                if reply[1].get("wake") and not (poll.over.is_set() or gone.done()):
                    return reply
                due = self._checked + RECHECK_SEC
        finally:
            if check is not None and not check.done():
                check.cancel()
            _bells.discard(bell)
            if self._poll is poll:
                self._poll = None


class _Poll:
    """The waiting long poll of a session (ADR-009 phase 1, RT-6.17 step 7)."""

    def __init__(self) -> None:
        self.over = asyncio.Event()
        self.replaced = False

    def end(self, *, replaced: bool = False) -> None:
        """A newer request (replaced) or the server's exit ends it."""
        self.replaced = replaced
        self.over.set()

    def answer(self) -> dict[str, Any]:
        """Empty; reason "replaced" when a newer request took over, so a
        client can back off instead of asking again at once."""
        return {**turnend.no_wake(), "reason": REPLACED} if self.replaced else turnend.no_wake()


def _body(route: Route, method: str, raw: bytes,
          query: Mapping[str, str] | None = None) -> tuple[dict[str, Any], Reply | None]:
    """The request's body as its route takes it (a file's bytes as `data`, else a JSON object),
    or the reply that refuses it: no JSON object (400), or a body or query the shell posts - a
    post, a reply, a file and its name, a status label - that carries the waiting login
    approval's code or link (RT-6.34 step 11, 422; the login's own routes carry none)."""
    from . import login as login_mod

    payload: Any = {"data": raw} if route is files_route else json.loads(raw) if raw else {}
    if not isinstance(payload, dict):
        return {}, (400, {"error": "body must be a JSON object"})
    if method == "POST" and route not in _LOGIN_ROUTES and (
            refusal := login_mod.refusal_in(payload, dict(query or {}))):
        return payload, (422, {"error": refusal})
    return payload, None


@contextmanager
def _caller(reader: asyncio.StreamReader) -> Iterator[asyncio.Future[bytes]]:
    """Done once the request's caller is gone: it sends nothing after its request
    (Connection: close), so EOF or a reset says so."""
    gone = asyncio.ensure_future(reader.read(1))
    try:
        yield gone
    finally:
        if gone.done() and not gone.cancelled():
            gone.exception()  # a reset connection: retrieved, not logged
        else:
            gone.cancel()


async def _while_there(asked: Coroutine[Any, Any, Reply], gone: asyncio.Future[bytes]) -> Reply:
    """The answer of a check that only looks, given up with its heavy slot once its caller is
    gone; what runs in a task of its own goes on (the inbox's connect, a thread's read). Never
    for a route that writes: that one ends whoever waits for it."""
    check = asyncio.ensure_future(asked)
    either: set[asyncio.Future[Any]] = {gone, check}
    try:
        await asyncio.wait(either, return_when=asyncio.FIRST_COMPLETED)
        return check.result() if check.done() else (200, turnend.no_wake())
    finally:
        if not check.done():
            await _give_up(check)


async def _give_up(check: asyncio.Future[Reply]) -> None:
    """Cancel a check and wait until it let go of its heavy slot."""
    check.cancel()
    await asyncio.wait([check])
    if not check.cancelled():
        check.exception()  # it ended meanwhile: retrieved, not logged


async def _first(timeout: float, *what: asyncio.Event | asyncio.Future[Any]) -> None:
    """Wait until one of the futures is done or one of the events set, or timeout s passed."""
    waits = [asyncio.ensure_future(w.wait()) for w in what if isinstance(w, asyncio.Event)]
    either: list[asyncio.Future[Any]] = [w for w in what if not isinstance(w, asyncio.Event)]
    try:
        await asyncio.wait([*either, *waits], timeout=max(0.0, timeout),
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waits:
            w.cancel()


async def _read_head(reader: asyncio.StreamReader) -> tuple[str, str, dict[str, str]]:
    parts = (await reader.readline()).decode("latin-1").split()
    if len(parts) != 3:
        raise BadRequest("request line")
    headers: dict[str, str] = {}
    for _ in range(MAX_HEADERS):
        line = await reader.readline()
        if line in (b"\r\n", b"\n", b""):
            return parts[0], parts[1], headers
        name, sep, value = line.decode("latin-1").partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    raise BadRequest("too many headers")


# --- routes -------------------------------------------------------------------

async def _uid(client: ChatPort) -> str:
    """The session's own key (identity.self_key): the bot's id, without a bot its NATS name."""
    return await identity.self_key(client)


def _project(client: ChatPort) -> bool:
    return bool(client.project_channel_name)


async def me(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """Who the bot is, whether it works in a project channel, its crown (RT-6.6)."""
    who = await identity.self_me(client)  # without a bot: the NATS name (plan B piece 14c-2b)
    uid = who.id
    project = _project(client)
    # channel: the agent confirmed the channel check (RT-6.12).
    return 200, {"user_id": uid, "username": who.username,
                 "project": project, "crown_until": lease.crown_until(uid),
                 "channel": session_file.key_ok(uid) and channel.confirmed(uid),
                 # The key of the kept state when it is not the bot id (RT-6.2 step 9): the NATS
                 # name with plan B piece 2 on; the hooks' files follow it (cb_state_key).
                 **({"state_key": key} if (key := session_file.state_key(uid)) != uid else {})}


def _home_waits() -> int:
    """The server's own events that wait in the inbox as a message does: the own home came or went (RT-6.10 step 8),
    an ask lapsed (RT-6.11)."""
    return int(homeaccess.waiting()) + int(asklapse.waiting())


async def pending(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """Unread mentions, DMs and posts for all agents (RT-6.2 step 1, unread.py),
    plus a stall event still to collect (RT-6.19); with detail=1 per channel,
    with its fyi posts (RT-6.14)."""
    rows = await counted(client)
    # A stall the server noticed waits in the inbox like a message (RT-6.19).
    waits = 1 if stall.waiting() else 0
    ctx_waits = 1 if ctxhandover.waiting() else 0  # the holder's context reminder (RT-6.6 step 16)
    role_waits = 1 if rolewake.waiting() else 0  # a role or the owner's wish (RT-6.70 steps 4 and 6)
    result: dict[str, Any] = {"count": sum(r.waiting for r in rows) + waits + ctx_waits + role_waits + _home_waits()}
    if waits:
        result["stall"] = waits
    if ctx_waits:
        result["crown_ctx"] = ctx_waits
    if role_waits:
        result["role"] = role_waits
    if rows and query.get("detail") == "1":
        result["channels"] = await unread.detail(client, rows)
    return 200, result


async def last_post(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The own latest post in the work channel (RT-6.2 step 2): from
    last-<uid>.env (ownpost.py) without a request, else from the channel's last
    100 posts; at 0 when there is none. unanswered=1 (the Stop hook): the posts
    that wait for an answer in their thread, not reminded of yet; the hook marks
    those it blocks for (POST /v1/reminded), so a dropped read marks nothing.
    card: the one reminder to announce while the card states no task (RT-6.14 step 1), until
    the hook marks it given (POST /v1/card/reminded).
    back: true when that post is a BYE the session is back from (_back)."""
    at, message, signed_off = await _last(client, query, body)
    out: dict[str, Any] = {"at": at, "message": message, "signed_off": signed_off, **_release()}
    uid = await _uid(client)
    if _flag(query, "unanswered") and (rows := unanswered.due(uid)):
        out["unanswered"] = rows
    if text := card_due(uid):
        out["card"] = text
    if _back(uid, message):
        out["back"] = True
    return 200, out


def _back(uid: str, message: str) -> bool:
    """The latest own post `message` is the BYE of an earlier server process: the same session is back (RT-6.2 step 3);
    never while it has left, where nothing wakes a listener (RT-6.59, #1608)."""
    return a2a.status_word(message) == "BYE" and not ownpost.posted_here(uid) and not lease.has_left()


def _listens(client: ChatPort, uid: str, message: str) -> bool:
    """The gates of /v1/wake: turnend.listens, and never for a session that left the bus (RT-6.59 step 3)."""
    return not lease.has_left() and turnend.listens(message, project=_project(client), back=_back(uid, message))


def card_due(uid: str) -> str:
    """The reminder to announce while this session's card states no task (RT-6.14 step 1): the
    card of this process's announce, else the one the session kept; '' once given, and while the
    home is away, where no HELLO can go (RT-6.10 step 8)."""
    if lease.home_away():
        return ""
    return hellocard.card_reminder(hellocard.CARD or ownpost.hello_card(uid))


def _signoff(uid: str) -> dict[str, Any]:
    """The sign-off a turn-end route asks for, with the card reminder after its words while due
    (RT-6.14 step 1), which it then marks given."""
    sign = turnend.signoff(card_due(uid))
    if "card" in sign:
        hellocard.card_reminded()
    return sign


async def card_reminded(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The Stop hook gave the card reminder (RT-6.14 step 1): never again in this process."""
    hellocard.card_reminded()
    return 200, {}


def _release() -> dict[str, Any]:
    """The release notice for the turn-end banner (RT-6.30, RT-6.2 step 8),
    riding on the read the Stop hook makes every turn end: the bridge's signed
    record when CB_RECORDS_URL is set (plan B piece 14b), else none.
    older: the newest is older than this server's version, decided where the
    line is (RT-6.30 step 3).
    source: "record", so the hook names the harness's marketplace (RT-6.30 step 6)."""
    if not release.records_configured():
        return {}
    state, _why = release.cached_record()
    text = release.record_line(state=state)
    if not (state and text):
        return {}
    return {"release": {"newest": state.newest, "line": text, "source": "record",
                        **({"older": True} if release.older(state) else {})}}


async def _last(client: ChatPort, query: Mapping[str, str],
                body: Mapping[str, Any]) -> tuple[int, str, bool]:
    """last_post's (at, message, signed_off): signed_off when nothing changed
    on the bus since the agent's IDLE/BYE (ownpost.signed_off). A reminder the
    server sent on its own is no post of the agent's (RT-6.19)."""
    uid = await _uid(client)
    rec = ownpost.read(uid)
    away = bool(lease.home_away())  # no sign-off is due where none can be posted (RT-6.10 step 8)
    if rec.get("AT", "").isdigit() and rec.get("MSG"):
        return int(rec["AT"]), rec["MSG"], away or ownpost.signed_off(rec["MSG"], rec)
    if away:
        return 0, "", True
    for post in await client.channel_posts(await client.work_channel_id(), per_page=100):
        if post.user_id == uid and post.kind not in a2a.SERVER_OWN:
            message = a2a.strip_crown(post.message).replace("\n", " ").strip()
            return post.create_at, message, ownpost.signed_off(message)
    return 0, "", False


def _slim(post: Post, agents: set[str], gated: set[str], absent: set[str],
          agent_threads: Collection[str] = (),
          mine: Mapping[str, tuple[bool, bool]] | None = None,
          joined_open: Collection[str] = (), home: bool = True) -> dict[str, Any]:
    intent = post.intent or ""
    my_thread, my_root = (mine or {}).get(post.id, (False, False))
    out: dict[str, Any] = {
        "id": post.id,
        "user_id": post.user_id,
        "root_id": post.root_id,
        "create_at": post.create_at,
        "type": post.type,
        "message": post.text,  # an ask's question with it (RT-6.11 step 1)
        "to": post.to,
        "intent": intent,
        # Only an agent's intent counts: anyone can write props (RT-6.14).
        "fyi": intent == a2a.FYI and post.user_id in agents,
        # RT-6.6 step 9: another agent's context line wakes nobody, enters no digest.
        "quiet": post.kind in a2a.QUIET and post.user_id in agents,
        "gated": post.id in gated,
        "names_agent": channel.names_agent(post),
        # RT-6.14 step 8: an agent's post for the agents it names; BLOCKED, NO or CANCEL wakes its starter too.
        "names_others": home and post.user_id in agents and channel.names_others(post),
        "starter_too": channel.wakes_starter(post),
        # RT-6.6 step 15: another agent's new HELLO that leaves it free for a TASK wakes the holder,
        # another owner's within the budget (_joined_open).
        "joined_open": post.id in joined_open,
        # RT-6.6 step 5: a human's reply in another agent's thread, that agent's, not the 👑's.
        "agent_thread": post.id in agent_threads,
        "absent": post.id in absent,
        # RT-6.62 step 7: in an `ad-hoc` home the open call wakes this agent for it; the key only while ad-hoc counts.
        **({"open_call": opencall.wakes(post)} if home and lease._no_crown_now() else {}),
        # RT-6.2 step 4: a reply in a thread this agent posted in / started, read from
        # the whole thread (?since= only), so also beyond the listener's last 200 posts.
        "my_thread": my_thread,
        "my_root": my_root,
    }
    if post.user_id in agents and channel.answers_person(post):
        out[channel.ANSWERS_PERSON] = True  # RT-6.14 step 8: it wakes its thread's starter and the coordinator
    return out | _only_where_set(post)


def _only_where_set(post: Post) -> dict[str, Any]:
    """The fields of a posts row that stand only where they apply."""
    out: dict[str, Any] = {}
    if post.files:
        out["files"] = [files.hint(f) for f in post.files]  # RT-6.23: get_file fetches one
    if tasks.mirrored(post):
        out["copy"] = True  # RT-6.2 step 4: a bridge's copy wakes nobody
    return out


async def watched(client: ChatPort) -> set[str]:
    """The channels the bus watches, the inbox's list (homes.watched_channel_ids):
    the work, project and default channel and the guest channels (RT-6.22).
    Never a DM or group channel."""
    return await watched_channel_ids(client)


def _no_edits() -> list[unread.Pending]:
    return []


# Set by server.py: the edits that made a post name this agent, still queued in
# the inbox (WebSocketInbox.edits, RT-6.12 step 3). Their posts are behind the
# read watermark, which unread.channels reads from.
edits: Callable[[], list[unread.Pending]] = _no_edits

# Set by server.py: what waits in the inbox's queue per channel (WebSocketInbox.queued), the
# count of a session without a bot (#812).
queued: Callable[[], list[unread.Pending]] = _no_edits

# Set by server.py: the note that the session is back still waits in the inbox (RT-6.59 step 4).
# It wakes, but is no unread message: neither /v1/pending nor the turn end counts it.
back_waits: Callable[[], bool] = lambda: False  # noqa: E731


async def _not_judged() -> tuple[list[str], list[dict[str, Any]]] | None:
    return None


# Set by server.py: what waits in the inbox, judged by the channel push's rules (RT-6.2 step 4):
# (the kinds of what wakes at once, the digest's posts); None with no inbox to judge.
judge_waiting: Callable[[], Awaitable[tuple[list[str], list[dict[str, Any]]] | None]] = _not_judged

# A wake check without ?wait= joins the inbox's connect for this long, so that a slow connect
# leaves the listener's 15 s to the check itself. The connect goes on by itself.
CONNECT_WAIT_SEC = 1.0

# Set by server.py: opens the inbox if it is not open and waits for that at most the seconds
# given (None: until it is through), so a DM and what came before the listener started are
# queued for the check (RT-6.2 step 4) and a post rings a waiting long poll (ADR-009 phase 2,
# RT-6.17 step 7). Called by a wake check: the listener's after its gates, a long poll's before
# each check, neither for a session that left the bus (_inbox_open). Never raises into it; a
# failed connect stays for the agent's next wait_for_events.
connect: Callable[[float | None], Awaitable[None]] | None = None


async def _inbox_open(wait: float | None = None) -> None:
    """The inbox connected for a wake check (waited for at most `wait` s), as far as it can
    be: the check still looks without it (the listener's next poll, a long poll's check every
    RECHECK_SEC, finds what the inbox has queued by then). Never for a session that left the
    bus (RT-6.59 step 3, #1700): a long poll asks before wake()'s gates, and where the session's
    name outlives the leave the hook API still answers it."""
    if connect is None or lease.has_left():
        return
    try:
        await connect(wait)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — no bus yet, no token, the bus down: the check goes on
        log.info("wake check: inbox not connected: %s", exc)


async def counted(client: ChatPort) -> list[unread.Pending]:
    """What waits for the agent (RT-6.2 step 1): in a guest channel only a
    mention or a reply in its own thread there (RT-6.22); and the queued edits
    that made a post name it (RT-6.12 step 3), each post once."""
    # A session over NATS has no chat counters to read (#812): what waits is what the inbox
    # queued, the events wait_for_events hands over, each post once with the edits.
    await _uid(client)  # a name that went mid-route is a 503, never a count (RT-6.17)
    rows = list(queued())
    have = {p.id for row in rows for p in row.posts}
    for row in edits():
        posts = [p for p in row.posts if p.id not in have]
        if posts:
            rows.append(unread.Pending(row.channel, len(posts), posts))
    return rows


async def _channel(client: ChatPort, chan: str) -> str:
    """The work channel, or the one named (an id, or a name in the bot's team)
    when the bus watches it (watched()): the key reads no DM, no group and no
    other channel the bot is in (arc42 §7.3)."""
    if not chan:
        return await client.work_channel_id()
    if _UID.fullmatch(chan):
        cid = chan
    else:
        name = mm_name(chan, "channel")  # InvalidId: a 400, before any request
        try:
            cid = await client.get_channel_id(name)
        except model.NotFound as exc:
            raise BadRequest(f"no channel {chan} in the team") from exc
    if cid not in await watched(client):
        raise Forbidden("channel: only the work, project, default and guest channels")
    return cid


async def _agent_threads(client: ChatPort, raw: list[Post], uid: str) -> set[str]:
    """RT-6.6 step 5, as the push decides it (server._agent_thread): the
    replies naming no agent that a trusted human wrote, or with the gate off
    anyone but an agent (RT-6.16), in the thread of a reachable peer other
    than `uid` (gate.other_agents_thread: started by it, or a human's thread
    naming it that it has posted in). Unsure: none, the
    crown wakes as before."""
    replies = [p for p in raw if p.root_id and p.user_id and p.user_id != uid and not p.type
               and not tasks.mentions(p.message)]
    if not replies:
        return set()
    try:
        if await gate.active(client):
            trusted = await client.trusted_humans()
            replies = [p for p in replies if p.user_id in trusted and not p.from_webhook]
        else:
            agents = await client.agents({p.user_id for p in replies})
            replies = [p for p in replies if p.user_id not in agents]
    except Exception as exc:  # noqa: BLE001 — unsure who wrote them: no mark
        log.info("hook API: reply authors unknown: %s", type(exc).__name__)
        return set()
    return {p.id for p in replies if await gate.other_agents_thread(
        client, p.root_id, uid, circle=lease.plain_wake(uid, p.user_id, p) == lease.WAKE_CIRCLE)}


def _marks_agent_threads(raw: list[Post], uid: str) -> bool:
    """Whether /v1/posts marks agent_thread (RT-6.6 step 5): where this agent wakes as the 👑
    (lease.wakes_as_crown: the holder, or the awaited taker, #618), or where a reply's author is
    a person whose plain post wakes it as the first agent of their circle (RT-6.53 step 6,
    #1057), as the push decides it (server: `agent_thread=crown and …`). Without the marks
    such an agent counts a person's reply in another agent's thread as its own, and two wake."""
    return lease.wakes_as_crown(uid) or any(
        lease.plain_wakes_listener(p.user_id, False) for p in raw if p.root_id and p.user_id)


async def posts(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The work channel's posts (or ?channel=), newest first: the last
    ?limit=N, or those since ?since=MS (created or edited). Each says whether
    it is for all agents, an agent's fyi post (RT-6.14), gated by the
    server (RT-6.16), names an agent (no task for the coordinator, RT-6.6 step 5)
    or one gone or not here that this server answers (RT-6.21), and names its
    files (RT-6.23). While this agent wakes as the crown, or for a reply's author as
    the first agent of their circle (_marks_agent_threads), agent_thread marks a
    human's reply in a thread another agent owns (RT-6.6 step 5, RT-6.53 step 6,
    _agent_threads). With ?since=, my_thread / my_root mark a reply in a
    thread this agent posted in / started, read from the whole thread
    (gate.in_thread: one read per root, kept), so the listener and /v1/wake
    see their threads beyond the last MAX_POSTS posts; they add to what
    those posts show, never remove. choirbus-poll.sh reads them too."""
    since, limit = query.get("since", ""), query.get("limit", "60")
    if not (since or limit).isdigit():
        raise BadRequest("since: epoch ms, limit: a count")
    uid = await _uid(client)
    if not query.get("channel") and (away := lease.home_away()):  # RT-6.10 step 8: none to read
        return 200, {"channel": client.work_channel_name, "posts": [], "why": away}
    cid = await _channel(client, query.get("channel", ""))
    # RT-6.63 step 5: a post held from this agent shows only who sent it
    raw = await foreignview.shown(client, await _raw_posts(client, cid, since, limit), uid)
    agents = await _agent_authors(client, raw)
    home = await gate.in_own_home(client, cid)  # RT-6.14 step 8: names_others counts only there
    for p in raw:
        gate.saw(p)  # its author posted in its thread (RT-6.6 step 5)
    with gate.thread_reads(MAX_THREAD_READS):  # RT-6.6 step 5: a busy channel, bounded cost
        # The agent's own threads first (#226): with the crown held, a busy channel's
        # other roots must not use the budget before its own replies are marked
        # (RT-6.2 step 4). A root the request carries costs no read; a root read for
        # one is kept for the other (gate._roots).
        mine = await _my_threads(client, raw, uid) if since else {}
        agent_threads = await _agent_threads(client, raw, uid) if _marks_agent_threads(raw, uid) else set()
    gated, absent = gate.gated(uid), gate.absent(uid)
    opened = await _joined_open(client, raw, agents)
    shown = _with_remembered(raw, mine, uid) if since else mine
    status = await _statuses(client, raw, agents, uid, mine) if since and home else {}
    # Which channel this is, for choirbus-poll.sh to say: as asked, else the work channel's name.
    return 200, {"channel": query.get("channel", "") or client.work_channel_name,
                 "posts": [_slim(p, agents, gated, absent, agent_threads, shown, opened, home) | status.get(p.id, {})
                           for p in raw]}


async def _statuses(client: ChatPort, raw: Sequence[Post], agents: set[str], uid: str,
                    mine: Mapping[str, tuple[bool, bool]]) -> dict[str, dict[str, str]]:
    """RT-6.14 step 8 (#1843): `status` of the listed pure status posts of other agents (statuspost.of). An `ACK`
    in a thread this agent has no post in, by `_my_threads`, needs no read of it."""
    pure = [p for p in raw if p.user_id != uid and p.user_id in agents and statuspost.word(p)]
    said = await asyncio.gather(*(statuspost.of(client, p, uid, mine=mine.get(p.id, (None,))[0]) for p in pure))
    return {p.id: {"status": got} for p, got in zip(pure, said, strict=True)}


async def _agent_authors(client: ChatPort, raw: Sequence[Post]) -> set[str]:
    """The authors that are agents, of the posts where it decides something: an fyi post (RT-6.14),
    one for the agents it names or an `ANSWER` (step 8); none where that cannot be read."""
    authors = {p.user_id for p in raw if p.user_id and (
        p.intent == a2a.FYI or channel.answers_person(p) or channel.names_others(p) or statuspost.word(p))}
    try:
        return await client.agents(authors) if authors else set()
    except Exception as exc:  # noqa: BLE001 — nobody counts as an agent then
        log.info("hook API: agent authors unknown: %s", type(exc).__name__)
        return set()


async def _raw_posts(client: ChatPort, cid: str, since: str, limit: str) -> list[Post]:
    if since:
        return await client.channel_posts(cid, since_ms=int(since))
    return await client.channel_posts(cid, per_page=max(1, min(int(limit), MAX_POSTS)))


async def _joined_open(client: ChatPort, raw: Sequence[Post], agents: set[str]) -> set[str]:
    """RT-6.6 step 15: the listed new HELLOs that wake the holder (`joined.opens`), another
    owner's agents (ADR-001; in doubt, foreign) within the budget the push keeps for them
    (`joined.listed_wakes`), so a flood of foreign HELLOs reaches the listener's digest, not a wake."""
    opening = [p for p in raw if joined.opens(p, agents)]
    if not opening:
        return set()
    foreign = await owners.foreign(client, {p.user_id for p in opening})
    return {p.id for p in opening if joined.listed_wakes(p.id, p.user_id in foreign)}


async def _my_threads(client: ChatPort, raw: list[Post], uid: str) -> dict[str, tuple[bool, bool]]:
    """RT-6.2 step 4: for each reply by someone else, (this agent posted in
    its thread, started it), from the whole thread (gate.in_thread); a thread
    that cannot be read is left out (the listener's own window still counts).
    A root the request itself carries is known without a read: this agent
    started it, so the reply is in its own thread (#226, no budget spent; a
    webhook's root is judged as a human's, as elsewhere, and read). A root
    outside the request takes a read, so a crown-heavy request marks what it
    carries and the rest within the budget (the next poll finds the others'
    roots kept)."""
    roots = {p.id: p for p in raw if not p.root_id and not p.type}
    out: dict[str, tuple[bool, bool]] = {}
    for p in raw:
        if p.root_id and p.user_id != uid and not p.type:
            root = roots.get(p.root_id)
            if root is not None and not root.from_webhook and root.user_id == uid:
                out[p.id] = (True, True)
                continue
            if ownpost.remembered(uid, p.root_id) == ownpost.STARTED:
                continue  # known without a read (_with_remembered)
            got = await gate.in_thread(client, p.root_id, uid)
            if got is not None:
                out[p.id] = got
    return out


def _with_remembered(raw: list[Post], read: Mapping[str, tuple[bool, bool]],
                     uid: str) -> dict[str, tuple[bool, bool]]:
    """`read` (_my_threads) with what mine-<key>.env remembers (#1858), for the listener's waking alone: a thread
    started is this agent's without a read, one written in even where it cannot be read. An ACK's status is
    judged by `read` alone (_statuses)."""
    out = dict(read)
    for p in raw:
        if not p.root_id or p.user_id == uid or p.type:
            continue
        kind = ownpost.remembered(uid, p.root_id)
        if kind:
            started = kind == ownpost.STARTED or out.get(p.id, (False, False))[1]
            out[p.id] = (True, started)
    return out


async def ask_reactions(client: ChatPort, query: Mapping[str, str],
                        body: Mapping[str, Any]) -> Reply:
    """Reactions to the agent's open asks it has not been handed yet (RT-6.11):
    a reaction raises no unread counter. One the server gated wakes nobody (RT-6.16). What is
    new goes by the person's last word that reached the agent, as in the inbox (asks.is_news,
    RT-6.11 steps 3 and 4): the reads show a reaction, a console answer too, with its time."""
    uid = await _uid(client)
    gated = gate.gated(uid)
    words = asks.last_words(uid)
    fresh = 0
    for pid in asks.agent_asks(uid):
        try:
            reactions = await client.reactions(pid)
        except Exception:  # noqa: BLE001 — look again next time
            continue
        for r in reactions:
            who, emoji = r.user_id, r.emoji_name
            key = asks.seen_key(pid, who, emoji)
            if who != uid and key not in gated and asks.is_news(
                    words.get((pid, who)), asks.word_of(emoji, r.create_at), asks.was_seen(uid, key)):
                fresh += 1
    return 200, {"fresh": fresh}


_asking: set[asyncio.Task[None]] = set()  # the asks for /clear on their way (RT-6.68)


def _turn_starts(client: ChatPort, body: Mapping[str, Any]) -> None:
    """A new turn: what the last one left goes. `prompt_at` comes only with a prompt of the person
    (hooks/turn-status.sh); without it nothing says that the turn before is over (RT-6.13 step 5)."""
    from . import background

    at = promptorigin.prompt_at(body)
    if at == promptorigin.NO_TIME:
        raise BadRequest("prompt_at: epoch seconds")
    denials.turn_started()  # no refusal of the last one (#650)
    background.clear()  # its own state says more (#664); its Stop reports again
    tools = _tools()
    if at is not None and tools is not None:
        tools.permissions_left(client, min(at, time.time()))


async def presence(client: ChatPort, query: Mapping[str, str],
                   body: Mapping[str, Any]) -> Reply:
    """Set the status for a turn (RT-6.2, RT-6.3, RT-6.6, lease.py): working,
    idle or bus with the project label, listening until an epoch."""
    state = body.get("state")
    if state not in PRESENCE:
        raise BadRequest("state: working, idle, listening or bus")
    if state == "listening":
        until = body.get("until")
        if type(until) is not int or not 0 < until <= time.time() + MAX_UNTIL_AHEAD_SEC:
            raise BadRequest("until: epoch seconds, within a day")
        arg = str(until)
    else:
        label = body.get("label") or ""
        if not isinstance(label, str):
            raise BadRequest("label: a string")
        # " · " separates the segments of the status text, which another agent's roster
        # reads back (usage.from_status): a label never carries one.
        arg = label.strip().replace(" · ", " ")
        if len(arg) > MAX_LABEL or any(c < " " or c == "\x7f" for c in arg):
            raise BadRequest(f"label: one line, at most {MAX_LABEL} characters")
    if state == "working":
        _turn_starts(client, body)
    await lease.set_status(client, state, arg)
    tools = _tools()
    if state in ("idle", "listening") and tools is not None:
        await tools.permissions_obsolete(client)  # the turn ended (RT-6.13 step 5)
    return 200, {"ok": True}


async def background_route(client: ChatPort, query: Mapping[str, str],
                           body: Mapping[str, Any]) -> Reply:
    """Background work that outlives a turn (#664, RT-6.6 step 14): `{"subagents": n, "jobs": m}`,
    two counts from the harness (Claude Code's Stop and SubagentStop hooks from their
    `background_tasks`, the OpenCode plugin from its running child sessions), numbers only.
    A change renews the status, so the presence card carries it (lease.background_changed)."""
    from . import background

    counts = background.parse(body)
    if counts is None:
        raise BadRequest("subagents, jobs: counts from 0")
    if background.record(counts):
        await lease.background_changed(client)
    return 200, {"ok": True}


async def _model_reported(client: ChatPort, body: Mapping[str, Any]) -> None:
    """#688: the report's `model` (Claude Code's status line, the OpenCode plugin) keeps the card
    current; a real switch posts its line at most once a minute (hellocard.reported)."""
    from . import hellocard, ownpost

    model = hellocard.model_of(body)
    if not model:
        return
    try:
        uid = await lease._user_id(client)
    except Exception as exc:  # noqa: BLE001 — no identity yet: the card waits for the next report
        log.info("model not taken: %s", exc)
        return
    if not hellocard.CARD:  # a restarted server: the card the session's announce kept (#352)
        hellocard.CARD.update(ownpost.hello_card(uid))
    changed, line = hellocard.reported(model)
    if not changed:
        return
    try:
        ownpost.keep_hello(uid, **hellocard.CARD)
    except Exception as exc:  # noqa: BLE001 — the card in memory holds; the file is for a restart
        log.info("model not kept: %s", exc)
    await lease.card_changed(client)
    if line:
        await lease.model_line(client, line)


async def usage_route(client: ChatPort, query: Mapping[str, str],
                      body: Mapping[str, Any]) -> Reply:
    """The status line's numbers (ADR-008, RT-6.10 step 3): the valid fields
    are kept as this session's last report, anything else ignored, never a
    400: the status line's call must not fail on a number. A band crossed
    (usage.band_due) writes the status once, lease.py; the context at
    usage.CTX_LINE_AT posts one line in the HELLO thread (RT-6.6 step 9)."""
    usage.record(body)
    await _model_reported(client, body)
    if usage.band_due():
        await lease.usage_crossed(client)
    if usage.ctx_line_due():
        await lease.ctx_line(client)
    if usage.handover_due(ctxhandover.AT, ctxhandover.REARM_BELOW):
        await lease.ctx_handover(client)
    return 200, {"ok": True}


# The counters the hooks and the listener note (cli/choirbus-lib.sh cb_stat).
STAT_KINDS = frozenset({"turn", "turn_end", "block", "compact", "wake", "transcript", "inject", "usage"})
MAX_STAT_FIELDS = 4
MAX_STAT_VALUE = 4096
MAX_INJECT_CHARS = 10**7  # an inject's length: no text put into a context comes near it
_FIELD = re.compile(r"[a-z][a-z_]{0,15}")


MAX_REMINDED = 20


async def reminded(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The caller blocked a turn end for these posts (RT-6.2 step 2): none of
    them blocks again (unanswered.remind). Marked by the caller, not the read,
    so a check whose answer was dropped leaves them due."""
    ids = body.get("post_ids")
    if (not isinstance(ids, list) or len(ids) > MAX_REMINDED
            or not all(isinstance(i, str) and any(r.fullmatch(i) for r in (_UID, NATS_POST, NATS_DM)) for i in ids)):
        # A Mattermost post id or a NATS one (n1:<channel>:<seq>, n1:@dm:<seq>): a NATS home's posts and DMs wait too.
        raise BadRequest(f"post_ids: at most {MAX_REMINDED} post ids")
    return 200, {"ok": True, "marked": unanswered.remind(await _uid(client), ids)}


async def idle_asked(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The caller blocked a turn end to ask for an IDLE (RT-6.2 step 2): the next
    request is due after CB_IDLE_ASK_SEC (ownpost.idle_asked). /v1/turn-end marks
    it itself; the Stop hook, which decides from /v1/last-post, calls this."""
    ownpost.idle_asked(await _uid(client))
    return 200, {"ok": True}


async def stat(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """One overhead counter for this session (RT-6.9) into the server's own
    stats file. Names and values only, as cb_stat writes them; a transcript
    path is read at session end only where stats.transcript allows."""
    kind = body.get("k")
    if kind not in STAT_KINDS:
        raise BadRequest(f"k: one of {', '.join(sorted(STAT_KINDS))}")
    values = {k: v for k, v in body.items() if k not in ("k", "t")}
    if kind == "usage":
        # A plugin's token split of one turn (RT-6.9 step 1): exactly its integer fields, each
        # 0 to USAGE_MAX, overhead and coordination within the total of their type, the
        # uncovered input (h_) within the task work that is left.
        if (set(values) != stats.USAGE_FIELDS
                or not all(type(v) is int and 0 <= v <= stats.USAGE_MAX for v in values.values())
                or any(values[f"o_{x}"] + values[f"c_{x}"] > values[f"a_{x}"]
                       for x in stats.USAGE_TYPES.values())
                or any(values[f"h_{x}"] > values[f"a_{x}"] - values[f"o_{x}"] - values[f"c_{x}"]
                       for x in stats.USAGE_HEAD.values())):
            raise BadRequest(f"usage: exactly {', '.join(sorted(stats.USAGE_FIELDS))}, integers "
                             f"0 to {stats.USAGE_MAX}, o_x + c_x at most a_x, h_x at most the rest")
    elif len(values) > MAX_STAT_FIELDS:
        raise BadRequest(f"at most {MAX_STAT_FIELDS} fields")
    for k, v in values.items():
        if not _FIELD.fullmatch(k) or not (
                (type(v) is int and abs(v) < 2**53)
                or (isinstance(v, str) and len(v) <= MAX_STAT_VALUE and "\x00" not in v)):
            raise BadRequest("fields: short lowercase names, numbers or strings")
    if kind == "inject" and (set(values) != {"name", "chars"} or values["name"] not in stats.INJECT_KINDS
                             or type(values["chars"]) is not int
                             or not 0 <= values["chars"] <= MAX_INJECT_CHARS):
        # A text put into the context: its kind and length only, never the text (RT-6.9 step 1).
        raise BadRequest(f"inject: name (one of {', '.join(sorted(stats.INJECT_KINDS))}) "
                         f"and chars (0 to {MAX_INJECT_CHARS}) only")
    stats.set_user(await _uid(client))
    stats.record(kind, **values)
    return 200, {"ok": True}


POST_FIELDS = ("message", "channel_id", "channel", "root_id", "to", "kind")
REPLY_FIELDS = ("message", "channel_id", "root_id", "to", "kind")


def _fields(body: Mapping[str, Any], required: str,
            allowed: tuple[str, ...] = REPLY_FIELDS) -> tuple[dict[str, str], list[str]]:
    """The post fields as strings, and `files` (RT-6.33): a list of at most
    attach.POST_MAX file ids; an unknown field or another type is a 400."""
    unknown = sorted(set(body) - set(allowed) - {"files"})
    if unknown:
        raise BadRequest(f"unknown field {unknown[0]}: {', '.join(allowed)}, files")
    out: dict[str, str] = {}
    for name in allowed:
        value = body.get(name, "")
        if not isinstance(value, str):
            raise BadRequest(f"{name}: a string")
        out[name] = value
    ids = body.get("files", [])
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or len(ids) > attach.POST_MAX:
        raise BadRequest(f"files: a list of at most {attach.POST_MAX} file ids")
    if required != "message" and not out[required].strip():
        raise BadRequest(f"{required}: required")
    if not ids and not {n for n, v in out.items() if v.strip()} & {"message", "kind"}:
        raise BadRequest("message: required (or a kind alone, e.g. IDLE, or files)")
    return out, ids


def _tools() -> Any:
    """The MCP server's module, whose tools post: loaded by the stdio server,
    never imported from here."""
    return sys.modules.get(f"{__package__}.server")


async def post_route(client: ChatPort, query: Mapping[str, str],
                     body: Mapping[str, Any]) -> Reply:
    """post_message for the shell (choirbus-post.sh): the tool's own code,
    its result, refusals included (RT-6.17)."""
    tools = _tools()
    if tools is None:
        return 503, {"error": "the MCP server is not loaded yet"}
    fields, ids = _fields(body, "message", POST_FIELDS)
    name = fields.pop("channel").strip().lstrip("~")
    if name:
        if any(fields.pop(k).strip() for k in ("channel_id", "to")):
            raise BadRequest("channel: by name or channel_id or to, one of them")
        fields.update(channel_id=await _post_channel(client, name), to="")
    return 200, await tools.post_as_bot(client, **fields, **({"files": ids} if ids else {}))


async def _post_channel(client: ChatPort, name: str) -> str:
    """POST /v1/post channel=<name>: the home, a guest channel or the lobby
    (RT-6.22), the channels the bus watches. The shell joins nothing: a channel
    of the team the bot is not in is a 400, like one that does not exist."""
    try:
        return await _channel(client, name)
    except Forbidden as exc:
        raise BadRequest(f"channel {name}: not the home, a guest channel or the lobby of this "
                         "bot; the bot joins a public channel with post_message(channel=…)") from exc


async def reply_route(client: ChatPort, query: Mapping[str, str],
                      body: Mapping[str, Any]) -> Reply:
    """reply_in_thread for the shell (choirbus-post.sh --root)."""
    tools = _tools()
    if tools is None:
        return 503, {"error": "the MCP server is not loaded yet"}
    fields, ids = _fields(body, "root_id")
    return 200, await tools.reply_as_bot(client, **fields, **({"files": ids} if ids else {}))


async def upload_channel(client: ChatPort, cid: str) -> str:
    """`cid` when a file may be uploaded there (RT-6.33 step 2): the home, a guest channel
    or the lobby (the channels the bus watches); anything else, a DM or a group, is Forbidden."""
    if cid in await watched(client):
        return cid
    # A DM of the bot is Mattermost's, and no session has a bot (ADR-032, B2b-3).
    raise Forbidden(f"channel {cid}: not the home, a guest channel or the lobby; {NEEDS_BOT}")


async def files_route(client: ChatPort, query: Mapping[str, str],
                      body: Mapping[str, Any]) -> Reply:
    """POST /v1/files (RT-6.33, ADR-012): the bytes the shell read in the
    sandbox, checked (attach.check) and uploaded to the channel the post will
    go to: ?channel= (an id or the name of one of the bot's channels, default
    the home), ?root= (the thread's channel) or ?to= (the DM with that agent).
    The server opens no path: the body is the file."""
    name = query.get("name", "")
    if not name:
        raise BadRequest("name: required, the file name with its extension")
    where = {k: query.get(k, "").strip() for k in ("channel", "root", "to")}
    if sum(bool(v) for v in where.values()) > 1:
        raise BadRequest("channel, root, to: one of them")
    if where["to"] or (where["root"] and not NATS_POST.fullmatch(where["root"])):
        # A DM's channel and a Mattermost post's channel are Mattermost's (ADR-032: no bot).
        raise Forbidden(f"{'to' if where['to'] else 'root'}: {NEEDS_BOT}")
    if where["root"]:
        cid = await client.post_channel_id(post_id_arg(where["root"]))
    elif _UID.fullmatch(where["channel"]):
        cid = where["channel"]
    else:
        cid = await _post_channel(client, where["channel"].lstrip("~"))
    cid = await upload_channel(client, cid)
    try:
        return 200, await attach.upload(client, name, body.get("data", b""), cid)
    except attach.NotAllowed as exc:
        raise BadRequest(str(exc)) from exc
    except Refused as exc:  # Mattermost's no: over its MaxFileSize, attachments off, no permission
        return 422, {"error": str(exc)}


def _flag(query: Mapping[str, str], name: str) -> bool:
    value = query.get(name, "0")
    if value not in ("0", "1"):
        raise BadRequest(f"{name}: 0 or 1")
    return value == "1"


def login_line() -> str:
    """The waiting login approval as one line for a harness's terminal (#198), "" when
    none waits; `Login.pending_line` checked the link and the code and gives the time
    left, so the line never outlives the approval."""
    from . import login as login_mod

    running = login_mod.current()
    if running is None:
        return ""
    line = running.pending_line()
    if line is None:
        return _other_text(running.notice())
    link, code, expires_in = line
    return _line_text(link, code, expires_in, running.elsewhere())


def theft_fields(*, start: bool = False) -> dict[str, Any]:
    """The theft warning of a copied login key (RT-6.34) for the harness's terminal: `theft`, the
    line(s), and `theft_keys`, what POST /v1/notice/shown takes back; {} when none is due. At a
    session start (`start`) every live record, at a turn end those not shown yet. The turn end
    carries the unverified console certificate's line the same way (RT-6.48 step 12)."""
    from . import hostsettings, login_notice

    due = [(t.line(), t.key) for t in login_notice.theft_now(start=start)]
    if not start and (line := hostsettings.certificate_notice()):
        due.append((line, hostsettings.CERT_KEY))
    if not due:
        return {}
    return {"theft": "\n".join(line for line, _ in due), "theft_keys": [key for _, key in due]}


def _line_text(link: str, code: str, expires_in: int, notice: str = "") -> str:
    """The one wording of the terminal line (#198), for the turn end and for the
    start hooks that ask `/v1/login`."""
    from . import login as login_mod

    return (f"Bus login: open {link}, log in and type the code {code} shown here; "
            f"the code is good for {login_mod.span_text(expires_in)}. {notice}").rstrip()


def _other_text(note: str) -> str:
    """The line about an approval this session does not show itself (#1310): another session's, or
    that none starts by itself; never a link or a code."""
    return f"Bus login: {note}" if note else ""


async def turn_end(client: ChatPort, query: Mapping[str, str],
                   body: Mapping[str, Any]) -> Reply:
    """`_turn_end`, plus the waiting login line (#198) in the answer: a grant that
    began after the session start reaches the terminal at this turn's end."""
    if lease.has_left():
        return 200, {"action": "idle"}  # RT-6.59: off the bus, nothing to drain, sign off or listen for
    status, answer = await _turn_end(client, query, body)
    if status == 200:
        line = login_line()
        if line:
            answer = {**answer, "login": line}
        answer = {**answer, **theft_fields()}
    return status, answer


async def _turn_end(client: ChatPort, query: Mapping[str, str],
                    body: Mapping[str, Any]) -> Reply:
    """The Stop hook's checks for a turn plugin (RT-6.20; RT-6.2 steps 1–2):
    drain while messages wait (at most turnend.MAX_DRAIN rounds a turn, the
    caller counts them), then a sign-off once a turn, else idle. The caller
    keeps the turn's state; push=1: the plugin wakes the agent between turns,
    so a turn the bus started needs no sign-off. On idle, the listen window
    (step 3) the plugin wakes the agent in: listen_since/listen_until in epoch
    s, absent when there is none; ?listen_since= is the running one's start.
    unanswered=1: posts that wait for an answer in their thread (RT-6.2 step 2)
    block as `answer`, or with the sign-off in one reason; `posts` names them,
    and the caller marks them (POST /v1/reminded) only when it really blocks."""
    drains, since = query.get("drains", "0"), query.get("listen_since", "0")
    if not drains.isdigit():
        raise BadRequest("drains: a count")
    if not since.isdigit():
        raise BadRequest("listen_since: epoch s")
    asked, by_bus, push, ask_answer = (_flag(query, n) for n in ("signoff_asked", "by_bus", "push", "unanswered"))
    if int(drains) < turnend.MAX_DRAIN:
        rows = await counted(client)
        count = sum(r.waiting for r in rows) + (1 if stall.waiting() else 0) + _home_waits()  # as /v1/pending
        if count > 0:
            return 200, turnend.drain(count, await unread.detail(client, rows) if rows else [])
    at, message, signed_off = await _last(client, query, body)
    uid = await _uid(client)
    due = unanswered.due(uid) if ask_answer else []  # marked by the caller once it blocks
    if turnend.needs_signoff(message, asked=asked, by_bus=by_bus, push=push,
                             signed_off=signed_off):
        sign = _signoff(uid)
        ownpost.idle_asked(uid)  # the caller blocks with it: no second request for CB_IDLE_ASK_SEC
        return 200, turnend.combine(turnend.answer(due), sign) if due else sign
    if due:
        return 200, turnend.answer(due)
    start, until = turnend.listen_window(message, at, project=_project(client),
                                         coordinator=lease.crown_until(uid) > time.time(),
                                         since=int(since), back=_back(uid, message))
    return 200, {"action": "idle", **({"listen_since": start, "listen_until": until} if until else {})}


# The agent's own recent posts (the threads it is in), per client and bot,
# with the own latest post they were read at: an idle session's wake checks
# read them again only once the agent posted or OWN_TTL_SEC passed.
OWN_TTL_SEC = 300
REASON_MAX = 600  # of a reason shown to the person: two long home names fit (natsbus.home_no_chat_text)
_own_cache: dict[tuple[int, str], tuple[str, float, list[dict[str, Any]]]] = {}


async def _own_posts(client: ChatPort, uid: str, body: Mapping[str, Any]) -> list[dict[str, Any]]:
    key, mark = (id(client), uid), ownpost.read(uid).get("ID", "")
    hit = _own_cache.get(key)
    if hit and hit[0] == mark and time.monotonic() - hit[1] < OWN_TTL_SEC:
        return hit[2]
    _, recent = await posts(client, {"limit": str(MAX_POSTS)}, body)
    own = [p for p in recent["posts"] if p.get("user_id") == uid]
    _own_cache[key] = (mark, time.monotonic(), own)
    return own


def wait_sec(query: Mapping[str, str]) -> int:
    """?wait=S of the long poll (ADR-009 phase 1): whole seconds, at most MAX_WAIT_SEC."""
    raw = query.get("wait", "")
    if not raw.isdigit():
        raise BadRequest("wait: seconds")
    return min(int(raw), MAX_WAIT_SEC)


def _wake_query(query: Mapping[str, str]) -> tuple[int, int | None]:
    """?since=MS and ?until=S of /v1/wake. until is needed without wait (the
    listen window, RT-6.2 step 3); a long poll may leave it out, then no
    window ends it (None) and the other gates hold (ADR-009 phase 1)."""
    since, until = query.get("since", ""), query.get("until", "")
    if not since.isdigit():
        raise BadRequest("since: epoch ms")
    if not until and "wait" in query:
        return int(since), None
    if not until.isdigit():
        raise BadRequest("until: epoch s")
    return int(since), int(until)


async def worked_on(client: ChatPort, pid: str, root: str = "") -> bool:
    """Whether an agent of this owner's has dealt with the post (tasks.answerers), by a read of its
    thread, which may be one up to threadread.KEEP_SEC old (a newer post drops it, a reaction
    does not); False where it cannot be read: a post is handed over once too often rather than
    lost. Owners are read only where the thread shows an answer to judge, and only for its
    authors: a read for nothing would change what is remembered of them (owners.mine)."""
    try:
        by = tasks.answerers(pid, (await threadread.read(client, root or pid)).posts)
        if not by:
            return False
        agents = tasks.agents_of(by, await client.usernames(by))
        return bool(agents) and bool(agents - set(await owners.foreign(client, agents)))
    except Exception as exc:  # noqa: BLE001 — in doubt: hand it over
        log.info("a post's thread not read for the crown: %s", exc)
        return False


# The posts the listener's check found dealt with, oldest first: a post once dealt with stays so, and
# the listener asks every few seconds. "Not dealt with" is not kept: an answer may still come.
_dealt: dict[str, None] = {}
DEALT_KEPT = 2000


async def _dealt_with(client: ChatPort, listed: Sequence[Mapping[str, Any]], uid: str, holds: bool) -> set[str]:
    """Of the listed posts that would wake this agent as addressed by the rule for a plain post
    alone, those an agent has dealt with (worked_on, #1614): they wait for the digest."""
    found: set[str] = set()
    for p in listed:
        if not _wakes_as_plain(p, uid, holds):
            continue
        pid = p["id"]
        if p.get("open_call") and not await opencall.still_open(client, pid):
            found.add(pid)  # RT-6.62 step 7: another agent took the open call meanwhile
            continue
        if pid not in _dealt and await worked_on(client, pid):
            _dealt[pid] = None
            while len(_dealt) > DEALT_KEPT:
                del _dealt[next(iter(_dealt))]
        if pid in _dealt:
            found.add(pid)
    return found


# A listed post (_slim) with one of these never wakes by the rule for a plain post alone (turnend.wake):
# the agent's own name in it wakes anyway, the rest waits for the digest or is skipped.
_NOT_PLAIN = ("gated", "names_agent", "agent_thread", "fyi", "quiet", "type")


def _wakes_as_plain(p: Mapping[str, Any], uid: str, holds: bool) -> bool:
    """A listed post of another's that the rule for a plain post alone would wake this agent for."""
    if p.get("user_id") == uid or any(p.get(mark) for mark in _NOT_PLAIN):
        return False
    return plain_listener(p, holds)


def plain_listener(p: Mapping[str, Any], holds: bool) -> bool:
    """lease.plain_wakes_listener for a listed post; in an `ad-hoc` home its open call (`open_call`, RT-6.62 step 7)."""
    if "open_call" in p:
        return bool(p["open_call"])
    return lease.plain_wakes_listener(str(p.get("user_id") or ""), holds)


async def wake(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The listener's checks for a turn plugin (RT-6.20; RT-6.2 step 4): is
    anything on the bus for the agent since ?since=MS, or a stall event
    (RT-6.19)? Only inside the listen window ending at ?until=S and while its
    gates hold (RT-6.2 step 3). Only looks: the agent collects with
    wait_for_events, which marks read. The long poll (?wait=S) asks it again
    whenever the inbox queues something (HookAPI._long_poll, RT-6.17 step 7).
    Past its gates a check without ?wait= opens the inbox first (#1639), waiting at
    most CONNECT_WAIT_SEC: a DM, and a mention older than `since`, are only in its
    queue. A session past its window opens nothing, and one that left the bus
    neither, with or without ?wait= (_inbox_open, #1700).
    What waits in the inbox is then judged as the channel push judges it (`judge_waiting`),
    however long it has waited, and nothing collected is reported again. With no inbox to
    judge, the counters and the posts since `since` decide."""
    since, until = _wake_query(query)
    _, message, _ = await _last(client, query, body)
    if (until is not None and until <= time.time()) or not _listens(client, await _uid(client), message):
        return 200, turnend.no_wake()
    if "wait" not in query:  # a long poll opened it before this check (_wake_check); wait=0 opens nothing
        await _inbox_open(CONNECT_WAIT_SEC)
    judged = await judge_waiting()
    waits = 1 if stall.waiting() else 0  # a stall event for the coordinator (RT-6.19)
    ctx_waits = 1 if ctxhandover.waiting() else 0  # the holder's context reminder (RT-6.6 step 16)
    role_waits = 1 if rolewake.waiting() else 0  # a role or the owner's wish (RT-6.70 steps 4 and 6)
    if pending_now := await _wake_messages(client, judged, waits + ctx_waits + role_waits):
        return 200, pending_now
    if waits:
        return 200, turnend.wake_stall()
    if ctx_waits:
        return 200, turnend.wake_crown_ctx()
    if role_waits:
        return 200, turnend.wake_role()
    if back_waits():
        return 200, turnend.wake_back()
    _, fresh = await ask_reactions(client, query, body)
    if fresh["fresh"] > 0:
        return 200, turnend.wake_reactions(fresh["fresh"])
    if judged is not None:
        return 200, turnend.wake_digest(judged[1], channel.digest_sec())
    return 200, await _wake_posts(client, since, body)


async def _wake_messages(client: ChatPort, judged: tuple[list[str], list[dict[str, Any]]] | None,
                         extra: int) -> dict[str, Any] | None:
    """`wake`'s answer for the messages that wake at once, None for none; extra: a stall and the
    context reminder, counted with them."""
    home = _home_waits()
    if judged is None:
        count = sum(r.waiting for r in await counted(client)) + home
        return turnend.wake_pending(count + extra) if count else None
    return turnend.wake_waiting(judged[0], home + extra) if judged[0] or home else None


async def _wake_posts(client: ChatPort, since: int, body: Mapping[str, Any]) -> dict[str, Any]:
    """`wake`'s look at the work channel's posts since `since` (ms), for a session whose inbox
    is not connected."""
    who = await identity.self_me(client)
    uid = who.id
    own = await _own_posts(client, uid, body)
    _, new = await posts(client, {"since": str(since)}, body)
    holds = lease.wakes_as_crown(uid)  # the holder, or the awaited taker (#618), as the push
    done = await _dealt_with(client, new["posts"], uid, holds)
    return turnend.wake(new["posts"], own, me=uid,
                             username=who.username, since_ms=since,
                             coordinator=holds, digest_sec=channel.digest_sec(),
                             plain=lambda p: p.get("id") not in done
                             and plain_listener(p, holds))


async def handoff(client: ChatPort, query: Mapping[str, str],
                  body: Mapping[str, Any]) -> Reply:
    """After a compaction (RT-6.7, RT-6.20): the own latest posts and the bus
    skill, for the runtime that asks (?runtime=claude-code: its cap, see
    turnend.CAPPED). A missing or unreadable SKILL.md is left out; the
    reload line for a capped runtime needs none."""
    runtime = query.get("runtime", "")
    if runtime not in turnend.RUNTIMES:
        raise BadRequest("runtime: " + ", ".join(r for r in turnend.RUNTIMES if r))
    uid = await _uid(client)
    if runtime == "claude-code":
        contextreset.compacted(uid)  # RT-6.68
    _, got = await posts(client, {"limit": str(MAX_POSTS)}, body)
    try:
        skill = release.SKILL_FILE.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        skill = ""
    return 200, {"context": turnend.handoff(got["posts"], uid, skill=skill, runtime=runtime,
                                            crown=crown_note(uid, runtime))}


def crown_note(uid: str, runtime: str) -> str:
    """turnend.crown_note for this session: its own asks to a person, never the server's ask
    for a held stranger's post (RT-6.63)."""
    if not (word := lease.crown_word(uid)):
        return ""
    return turnend.crown_note(word, own_asks(uid), runtime=runtime)


def own_asks(uid: str) -> list[tuple[str, str, bool | None]]:
    """The agent's own open asks as (id, title, answered), never the server's; answered is None where no
    answer counts any more (lapsed, or unanswered and older than 24 h)."""
    gone, now = asks.lapsed_asks(uid), time.time()
    return [(pid, title, None if pid in gone or (not done and now - at >= asks.APPROVAL_SEC) else done)
            for pid, at, _, title, _, done, _ in asks.records(uid) if not asks.is_server(uid, pid)]


def asks_back(uid: str, *, listed: bool) -> str:
    """The open and queued asks for the context after `/clear` (RT-6.68); `listed`: the crown's
    note named the open ones already."""
    queued = [(str(e.get("id", "")), str(e.get("need", ""))) for e in asks.queued(uid)]
    return turnend.asks_back([] if listed else own_asks(uid), queued)


async def own_latest(client: ChatPort) -> str:
    """The own latest posts for the context after `/clear` (RT-6.60 step 6)."""
    uid = await _uid(client)
    _, got = await posts(client, {"limit": str(MAX_POSTS)}, {})
    return turnend.own_posts(got["posts"], uid)


async def kept_handoff(client: ChatPort, shown: str) -> str:
    """The kept `IDLE` (RT-6.68) where the latest posts in `shown` do not hold it."""
    kept = contextreset.handoff(await _uid(client))
    return turnend.kept_handoff(kept, shown)


async def context_reset(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The Stop hook's check for a long session (RT-6.68), Claude Code only: `{action: "prepare",
    reason, banner}` asks the agent for its `IDLE` handoff; `{action: "none"}` otherwise, also
    when this turn end posts the ask to the person."""
    from . import background, server  # server: loaded by now, imported here against a cycle

    none = {"action": "none"}
    if not server.is_claude_code() or lease.has_left() or lease.home_away():
        return 200, none  # away: no IDLE can be posted, so the one request per context is not used up
    uid = await _uid(client)
    if not ownpost.read(uid).get("HELLO"):
        return 200, none
    action, why = contextreset.step(uid, usage.ctx(), background.quiet())
    if action == "ask":
        task = asyncio.create_task(contextreset.request(uid, why))
        _asking.add(task)
        task.add_done_callback(_asking.discard)
    if action != "prepare":
        return 200, none
    ownpost.idle_asked(uid)  # the handoff is the IDLE: no second request
    return 200, turnend.prepare_reset(why)


async def instructions(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The MCP instructions this server serves its model (RT-6.27, #153): a harness whose MCP
    client drops an MCP server's `instructions` (pi, exposure direct) asks for them here and
    puts them into the session as a system prompt section. The text the server would serve,
    never a copy."""
    from . import server  # the module holds the served text; imported here, not at load, against a cycle

    return 200, {"instructions": server.mcp.instructions or ""}


def standing_notes() -> list[str]:
    """The start notes that belong in the `warning` of a session on NATS (#1458): every unknown
    `CB_` name (RT-6.17) and the pins' line (an unusable pin stands under `trust.problem` of
    `bus_info` too). Both are judged at the call, so neither outlives its cause."""
    from . import config, trust

    return [*config.unknown_names(), *([n] if (n := trust.note()) else [])]


def start_notes() -> list[str]:
    """What a session's start line says besides the login (#261): every unknown `CB_` name
    and that the served settings keep the bus off (RT-6.48).
    Names, never values."""
    from . import config, hostsettings, trust

    return [*config.unknown_names(),
            *([n] if (n := hostsettings.note()) else []), *hostsettings.notices(),
            *([n] if (n := trust.note()) else []),
            *([n] if (n := startstage.note()) else [])]


async def login_link(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The NATS login approval waiting right now, for the harness's own terminal (#198): the
    link and the code — never a token — or an empty object when nothing waits. One line per
    login: whichever channel shows it first marks it (#198)."""
    from . import login as login_mod

    running = login_mod.current()
    line = running.pending_line() if running is not None else None
    from . import compose

    if (port := compose.nats_port_of(client)) is not None:
        port.check_homes()  # #825: a channel the credential did not grant is told once
    notes = start_notes()
    # The theft warning (RT-6.34): `start=1` (a session start) every live one, else the new ones.
    extra = {**({"notes": notes} if notes else {}), **theft_fields(start=query.get("start") == "1")}
    if line is None:
        # #1260: another session's approval this one waits for: the line only, no link or code
        other = _other_text(running.notice()) if running is not None else ""
        return 200, {**({"line": other, "other": True} if other else {}), **extra}
    link, code, expires_in = line
    return 200, {"link": link, "user_code": code, "expires_in": expires_in,
                 "line": _line_text(link, code, expires_in, running.elsewhere() if running else ""), **extra}


PROMPT_JOIN = "choirbus: not on the bus \u00b7 type /choirbus:join"
PROMPT_CODE = "choirbus: sign in at {link} with code {code}, or open your console"


async def login_prompt(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The line Claude Code shows the person at every prompt while this session has no token
    (ADR-040, RT-6.34 step 3), as the hook's `systemMessage`, which never reaches the model: with the
    harness's dialog offered, to type `/choirbus:join`; else the waiting device login's link and
    code. `{}` with a token, without a login, or with nothing to say. Reads only: it marks nothing
    shown and starts nothing. Needs no chat client: a session without a token has none."""
    from . import jointool
    from . import login as login_mod

    running = login_mod.current()
    if running is None:
        return 200, {}
    now = running.state()
    if now.state == "token":
        return 200, {}
    if jointool.offered(stats.client_name() or ""):
        return 200, {"line": PROMPT_JOIN}
    line = _code_line(now)
    return 200, {"line": line} if line else {}


def _code_line(now: Any) -> str:
    """The waiting device login's line (its checked link and code), '' when none waits. Never
    marked shown: it comes at every prompt while the approval waits."""
    if now.state != "waiting":
        return ""
    if not (now.link and now.code):
        return ""
    return f"{PROMPT_CODE.format(link=now.link, code=now.code)} {now.elsewhere}".rstrip()


async def login_shown(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The harness put the line into its terminal: no second one this login (#198)."""
    from . import login as login_mod

    running = login_mod.current()
    if running is not None:
        running.shown()
    return 200, {}


async def client_ui(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The harness's plugin says whether a UI shows the login's line to its person (#788,
    ADR-028's amendment, RT-6.51 step 5): OpenCode's server plugin once its terminal called the
    login RPC, pi's extension with its `hasUI`. `{"login_shown": true|false}`. Until one comes,
    OpenCode and pi count as clients that reach their person only through the model
    (hostjoin.keeps_code_out fails closed). Any local process of the person can send it, as it
    can read the waiting code here (GET /v1/login): it decides only where the code is shown,
    never who may approve."""
    from . import hostjoin

    shown = body.get("login_shown")
    if not isinstance(shown, bool):
        return 400, {"error": "login_shown: true or false"}
    hostjoin.ui_reported(shown)
    return 200, {"login_shown": shown}


def _for_the_person(info: dict[str, Any]) -> dict[str, Any]:
    """The login state as `/choirbus:join` shows it to the person (#772, RT-6.34 step 10):
    `bus_info.login`'s keys, the link and the code while a grant waits, `logged_in_as` while a
    token is held, and `join`, where the console, the home and the owner come from
    (hostjoin.info). For the person's terminal only: the hook API is the harness's, never a
    tool's result."""
    from . import hostjoin, login as login_mod

    running = login_mod.current()
    snap = running.state() if running is not None else None
    out = dict(info)
    # The link and the code from the state itself, not from `info`: `login_info`'s default
    # carries them today, and part B of #772 (`login_info(for_model=...)`) keeps them out of
    # `bus_info` only; this route serves the person, so it never depends on that default.
    if snap is not None and snap.state == "waiting" and snap.link and snap.code:
        out |= {"link": snap.link, "code": snap.code}
    if snap is not None and snap.state == "token" and snap.user:
        out["logged_in_as"] = snap.user
    out["join"] = hostjoin.info()
    return out


async def login_state(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The NATS login's state for the login command (RT-6.34 step 10): what `bus_info.login`
    says, with the link and the code, who logged in and the join (`_for_the_person`, #772);
    `state` "none" without a login. Never a token."""
    from . import server  # the cause rule is the server's; imported here, not at load, against a cycle

    from . import jointool, stats
    from . import login as login_mod

    back = await server.rejoin()  # RT-6.59 step 4: after /choirbus:leave this brings the session back
    start = startstage.current()
    # #1310: after too many expired approvals only the person's /choirbus:join asks for one
    running = login_mod.current()
    why = await running.ask_if_capped() if running is not None else ""
    # ADR-040: the hook hands `/choirbus:join` to the tool `join` and its dialog
    dialog = jointool.offered(stats.client_name() or "")
    return 200, {**_for_the_person(server.login_info(why)), **({"start": start} if start else {}),
                 **({"dialog": True} if dialog else {}), "bus": await _bus_line(server, joining=back)}


async def _bus_line(server: Any, *, joining: bool = False) -> dict[str, Any]:
    """Whether the session is on the bus, for the line `/choirbus:join` starts with (the login's
    `reason` says only what the token is, not whether the session is connected): `on_bus`, the
    home and the NATS name, else `reason` (on the bus too while its home is not granted), and `joining` when this join brought back a session
    that had left (RT-6.59 step 4: its bus starts in the background, so it is not on yet). Read
    from `bus_info`'s own answer; never fails."""
    try:
        got = await server.bus_info_dict()
    except Exception as exc:  # noqa: BLE001 — the line is told, the rest of the state still comes
        return {"on_bus": False, "reason": f"not read: {type(exc).__name__}"}
    on = bool(got.get("on_bus"))
    return {"on_bus": on, **({"home": got["home"]} if on and got.get("home") else {}),
            **({"name": got["nats_name"]} if on and got.get("nats_name") else {}),
            # on the bus with a reason: only without its home (RT-6.10 step 8)
            **({"reason": str(got.get("reason", ""))[:REASON_MAX]} if not on or got.get("reason") else {}),
            **({"joining": True} if joining and not on else {})}


def _status_line(got: Mapping[str, Any]) -> str:
    """Whether Claude Code's status line runs in this session (RT-6.58): `on` once its script
    reported the session's numbers (POST /v1/usage, ADR-008) to this server; `not_seen` when none
    came, though the session has the name the script reports under; `no_name` before it has one
    (the script sends nothing then). The settings are not read: the report is the proof."""
    if usage.last() is not None:
        return "on"
    return "not_seen" if got.get("nats_name") else "no_name"


async def info(client: ChatPort | None, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """What `/choirbus:me`, `/choirbus:status` and `/choirbus:roster` show the person (RT-6.58):
    `bus_info`'s own answer (the person's client prints named fields only, never a link or code), and for `me` and
    `roster` the home's roster rows. Served to the person's terminal alone; no tool carries it, so
    it is not counted as a tool result (RT-6.9). A roster that cannot be read says why in
    `roster_error`; the rest still comes."""
    from . import server  # as login_state: the server's own functions, imported here against a cycle

    what = query.get("what", "")
    if what not in ("me", "status", "roster"):
        raise BadRequest("what: me, status or roster")
    out: dict[str, Any] = {"what": what}
    if what != "roster":
        out["info"] = await server.bus_info_dict()
    if what == "status" and server.is_claude_code():
        out["status_line"] = _status_line(out["info"])
    if what != "status":
        try:
            bus = server._get_client()
            posts, names = await server._work_posts(bus)
            out["roster"] = (await server._roster_out(bus, posts, names))["roster"]
        except Exception as exc:  # noqa: BLE001 — a roster not read is told, never a failure
            out["roster_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    return 200, out


async def login_again(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """A new approval now, for the login command's `again` (RT-6.34 step 10): started in the
    background unless a grant waits, a cooldown runs or a token is held, never more than
    `login.AGAIN_MAX` an hour; the answer is the state after it, as `GET /v1/login/state`.
    503 when no login runs in this session."""
    from . import login as login_mod
    from . import server

    startstage.reset_stops()  # #825: asked again, so a stopped start tries again (at the next start)
    back = await server.rejoin()  # RT-6.59 step 4: `join again` signs a session that left on again too
    running = login_mod.current()
    if running is None:
        return 503, {"error": "no NATS login in this session", **_for_the_person(server.login_info()),
                     "bus": await _bus_line(server, joining=back)}
    return 200, {**_for_the_person(server.login_info(running.again())), "bus": await _bus_line(server, joining=back)}


async def login_rotate(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """`/choirbus:join rotate` (RT-6.34 step 10): the host key's seed and the stored refresh token
    leave this session's store (`Login.rotate`, its store calls off the event loop); nothing is
    revoked at Keycloak (#1315), so every agent of that console on the store starts with a new key
    and a new approval while the old token stays valid until it runs out; `rotated` says what was done (or why not: at most
    `login.ROTATE_MAX` an hour, or another process holding the store's lock past
    `login.ROTATE_LOCK_WAIT_SEC`, or a store slower than `login.ROTATE_ANSWER_SEC` in all, which fits the
    prompt hook's 3 s for the call), for the person's
    terminal, beside the state as `GET /v1/login/state`. 503 when no login runs in this session.
    Only with the one-time `nonce` the prompt hook wrote when the person typed the command
    (`rotate_nonce.take`, taken first, so it is used up whatever follows); without it 403, nothing
    rotated, `rotated` saying why."""
    from . import login as login_mod
    from . import rotate_nonce, server

    refused = rotate_nonce.take(body.get("nonce"))
    running = login_mod.current()
    if running is None:
        return 503, {"error": "no NATS login in this session", **_for_the_person(server.login_info()),
                     "bus": await _bus_line(server)}
    if refused:
        log.warning("rotate refused: the person's nonce is %s", refused)
        return 403, {"error": "rotate needs the person's /choirbus:join rotate", "rotated": rotate_nonce.refusal(refused),
                     **_for_the_person(server.login_info()), "bus": await _bus_line(server)}
    rotated = await running.rotate()
    return 200, {**_for_the_person(server.login_info()), "rotated": rotated, "bus": await _bus_line(server)}


async def notice_shown(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The harness put the theft warning into its terminal (RT-6.34): no second one at a turn end
    of this process. Takes `key` or `keys` as GET /v1/login and the turn end gave them."""
    from . import hostsettings, login_notice

    keys = body.get("keys", [body["key"]] if "key" in body else [])
    most = login_notice.THEFT_MAX + 1  # and the certificate's (RT-6.48 step 12)
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys) or len(keys) > most:
        raise BadRequest("key: a string, keys: a list of strings")
    return 200, {"marked": sum(hostsettings.certificate_shown() if k == hostsettings.CERT_KEY
                               else login_notice.theft_shown(k) for k in keys)}


async def rebind_arm(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The SessionEnd hook saw `/clear`, `/resume` or `/branch` under this server's session id
    (RT-6.60): the hidden tool `rebind_session` may take the conversation's new id once, for the
    `reason` `resume` at the next prompt, else (none too, a hook before 0.132.0) within 30 s."""
    return 200, {"armed": rebind.arm(str(body.get("reason") or ""))}


async def denied_post(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """Auto mode refused a tool call (#650, RT-6.13 step 8): kept for this turn, bounded."""
    if not all(isinstance(body.get(k), str) for k in ("tool", "preview", "reason")):
        raise BadRequest("tool, preview, reason: strings")
    denials.add(body["tool"], body["preview"], body["reason"], int(time.time() * 1000))
    return 200, {}


async def denied_get(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """This turn's refusals not yet asked about, and whether this session opened an ask after
    the newest (#650, RT-6.13 step 8)."""
    pending_ = denials.pending()
    newest = max((int(d["at_ms"]) for d in pending_), default=0)
    asked = bool(pending_) and denials.asked_since(await _uid(client), newest)
    return 200, {"denied": pending_, "asked_after": asked}


async def denied_reminded(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """The Stop hook asked once this turn (#650): the list is empty from now on."""
    denials.reminded()
    return 200, {}


async def waiting(client: ChatPort, query: Mapping[str, str], body: Mapping[str, Any]) -> Reply:
    """A harness plugin under the old host hooks' variables says it waits for its first
    session (RT-6.20 step 1): answered, nothing to do since the host process is gone
    (RT-6.18 step 15)."""
    return 200, {"ok": True}


# The harness session a hook call speaks for (RT-6.18 step 6), lower case as read.
CLIENT_HEADER = "x-bus-client-session"

_ROUTES: dict[tuple[str, str], Route] = {
    ("GET", "/v1/me"): me,
    ("POST", "/v1/rebind/arm"): rebind_arm,
    ("GET", "/v1/pending"): pending,
    ("GET", "/v1/last-post"): last_post,
    ("GET", "/v1/posts"): posts,
    ("GET", "/v1/ask-reactions"): ask_reactions,
    ("POST", "/v1/presence"): presence,
    ("POST", "/v1/background"): background_route,
    ("POST", "/v1/usage"): usage_route,
    ("POST", "/v1/stat"): stat,
    ("POST", "/v1/reminded"): reminded,
    ("POST", "/v1/idle-asked"): idle_asked,
    ("POST", "/v1/post"): post_route,
    ("POST", "/v1/reply"): reply_route,
    ("POST", "/v1/files"): files_route,
    ("GET", "/v1/turn-end"): turn_end,
    ("GET", "/v1/wake"): wake,
    ("GET", "/v1/handoff"): handoff,
    ("POST", "/v1/context-reset"): context_reset,
    ("GET", "/v1/instructions"): instructions,
    ("GET", "/v1/login"): login_link,
    ("POST", "/v1/login/shown"): login_shown,
    ("GET", "/v1/login/prompt"): login_prompt,
    ("POST", "/v1/client/ui"): client_ui,
    ("GET", "/v1/login/state"): login_state,
    ("POST", "/v1/login/again"): login_again,
    ("POST", "/v1/login/rotate"): login_rotate,
    ("GET", "/v1/info"): info,
    ("POST", "/v1/notice/shown"): notice_shown,
    ("POST", "/v1/waiting"): waiting,
    ("POST", "/v1/permission/asked"): promptorigin.asked_route,
    ("POST", "/v1/denied"): denied_post,
    ("GET", "/v1/denied"): denied_get,
    ("POST", "/v1/denied/reminded"): denied_reminded,
    ("POST", "/v1/card/reminded"): card_reminded,
}
# Routes that need no chat client: a session asks before its server is up or a bot is registered,
# and gets the answer whatever the bus session's state (#153, #155, #198, RT-6.34).
_NO_CLIENT_ROUTES = frozenset({instructions, login_link, login_shown, notice_shown, login_state,
                               login_again, login_rotate, client_ui, info, rebind_arm, login_prompt,
                               promptorigin.asked_route})
# The login's own routes, which the outbound check of RT-6.34 step 11 leaves alone.
_LOGIN_ROUTES = frozenset({login_link, login_shown, login_state, login_again, login_rotate})
# Routes that make several Mattermost calls: at most MAX_HEAVY_RUNS at once.
_HEAVY_ROUTES = frozenset({pending, presence, post_route, reply_route, files_route, turn_end, wake,
                           handoff})
# ADR-007 amendment step 1: the hooks' and the listener's reads are a sign of
# the agent, its posts through the shell take up what was pushed; presence
# begins or ends a turn (HookAPI._run). Not /v1/me, /v1/usage or
# /v1/stat: the status line asks those, which shows a drawn screen, not a
# working agent.
_SIGN_ROUTES = frozenset({pending, last_post, posts, ask_reactions, turn_end, wake, handoff})
_TAKE_UP_ROUTES = frozenset({post_route, reply_route})
