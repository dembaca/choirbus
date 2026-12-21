"""The server follows its Claude Code session to a new session id (RT-6.60, ADR-038 point 8 as
amended on 2026-12-21).

After `/clear` or an interactive `/resume` Claude Code keeps this MCP server process but gives the
conversation a new session id, which the server's environment does not learn; after `--continue`
(or `--resume` without an id) a fresh server may start under the launch's own id while the hooks
carry the continued one. Either way the hooks would find no endpoint file under their id. Claude
Code's `mcp_tool` hooks call the hidden tool `rebind` over this server's own stdio connection
(the proof that the caller is the Claude Code process that started it):

- after `/clear` or `/resume` (`source` `clear` or `resume`), armed by the old id: the
  `SessionEnd` hook, which still finds the server, arms it (`arm`, POST /v1/rebind/arm) for one
  call within ARM_SEC;
- at every prompt (`source` `prompt`), unarmed, only while the server is not bound: the first
  prompt's call with the server's own id binds it, and one with another id moves it once.

The agent's name stays the process's: its kept part (the nonce) is copied to the new id, and the
old id's file and lock stay, so a later `--resume` of the old conversation gets a name of its own
while this server runs (RT-6.36)."""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from pathlib import Path

from . import config, session_file, startstage

log = logging.getLogger(__name__)

ARM_SEC = 30.0
ARMED = frozenset({"clear", "resume"})
PROMPT = "prompt"
# Claude Code's session ids are UUIDs; anything else is no id (a hook that substituted nothing).
_SID = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{7,63}")

_armed_until = 0.0
_bound = False


def reset() -> None:
    """Tests: unarmed and unbound."""
    global _armed_until, _bound
    _armed_until, _bound = 0.0, False


def arm(now: float | None = None) -> None:
    """The SessionEnd hook saw `/clear` or `/resume` under this server's id: one rebind may follow."""
    global _armed_until
    _armed_until = (time.monotonic() if now is None else now) + ARM_SEC


def bound() -> bool:
    return _bound


CLAUDE_CODE = "claude-code"


def check(new: str, source: str, client: str, now: float | None = None) -> str:
    """Why the server may not take `new` from a call with `source`: "" when it may, "same" when
    it already serves that id. `client`: the name the MCP client gave in its handshake; only
    Claude Code hides the tool from its model, so a call through any other client (Codex,
    Cursor, Vibe, which list it to theirs) moves nothing. Pure but for the clock and the
    environment's session id."""
    if client != CLAUDE_CODE:
        return "not Claude Code"
    if session_file.session_tie()[0] != "claude":
        return "not a Claude Code session"
    if not _SID.fullmatch(new):
        return "no session id"
    if new == session_file.session_id():
        return "same"
    if source in ARMED:
        return "" if (time.monotonic() if now is None else now) <= _armed_until else "not armed"
    if source == PROMPT:
        return "already bound" if _bound else ""
    return "unknown source"


def taken(new: str) -> str:
    """Why `new` belongs to another live server ("" when not): its endpoint file names a live
    process other than this one, or another live process holds the lock beside its nonce file.
    Taking that lock keeps it for this process, as the start does (session_file._hold_nonce)."""
    data = session_file.parse(session_file.keyed_path("endpoint", new))
    if _another_live(config.value(data, "CB_BUS_PID")):
        return "another live server serves that session"
    if not session_file._hold_nonce(session_file.keyed_path("nonce", new)):
        return "another live server holds that session's name"
    return ""


def _another_live(pid: str) -> bool:
    """A live process other than this one."""
    if not pid or pid == str(os.getpid()):
        return False
    return session_file._pid_alive(pid)


def move(new: str, *, rekey: Callable[[], None] | None = None,
         status_moved: Callable[[Path], object] | None = None) -> None:
    """Make `new` this server's session id: the kept part of the name copied to it, then the
    environment, then the endpoint file (`rekey`, new first, old gone), the status line's file
    (`status_moved(old path)`) and the start report moved. The caller ran check and taken."""
    global _bound, _armed_until
    old_nonce = session_file.keyed_path("nonce")
    old_stage = startstage.path()
    old_status = session_file.keyed_path("status").with_suffix(".json")
    if part := session_file._nonce_in(old_nonce):
        session_file._keep_nonce(session_file.keyed_path("nonce", new), part)
    os.environ["CLAUDE_CODE_SESSION_ID"] = new
    if rekey is not None:
        rekey()
    if status_moved is not None:
        status_moved(old_status)
    _move_file(old_stage, startstage.path())
    _bound, _armed_until = True, 0.0


def note_bound(*, probe: bool = False) -> None:
    """A call with the server's own id, or a hook API request that found the server under it
    (hookapi): from now on a prompt's call with another id is refused. `probe`: the request was
    another server's start check (hookapi.PROBE_HEADER), which found this one through the
    workspace's file, so it binds nothing: a `--continue` server stays unbound."""
    global _bound
    if not probe:
        _bound = True


def _move_file(old: Path, new: Path) -> None:
    if old == new or old.is_symlink():
        return
    if not old.exists():
        return
    try:
        os.replace(old, new)
    except OSError as exc:
        log.info("rebind: %s not moved: %s", old.name, type(exc).__name__)


def line(source: str, open_ids: list[str]) -> str:
    """The fyi line in the HELLO thread: the model may not have posted an IDLE before `/clear`."""
    what = "context cleared" if source == "clear" else "conversation resumed"
    return f"{what} · open: {', '.join(open_ids) or '–'}"


def context(source: str, hello: str, rows: list[dict[str, object]]) -> str:
    """The new conversation's context (SessionStart's additionalContext): what it took over."""
    what = "after /clear" if source == "clear" else "after /resume"
    head = (f"Choirbus (RT-6.60): {what} this conversation keeps the running bus session: your agent "
            f"name, your crown status and your HELLO thread{f' {hello}' if hello else ''}.")
    if rows:
        tasks = "; ".join(f"{r.get('task')} \"{r.get('title', '')}\" ({r.get('state', '')})" for r in rows)
        head += f" Open TASKs assigned to you, each a thread root: {tasks}. Read each with get_thread."
    else:
        head += " No open TASK is assigned to you."
    return head + " Load the skill choirbus:choirbus before your next bus post."
