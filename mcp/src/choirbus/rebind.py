"""The server follows its Claude Code session to a new session id (RT-6.60, ADR-038 point 8 as
amended on 2026-12-21 and 2026-12-23).

After `/clear`, an in-session `/resume` or `/branch` Claude Code keeps this MCP server process but
gives the conversation a new session id, which the server's environment does not learn. Then the
hooks would find no endpoint file under their id. Claude Code's `mcp_tool` hooks call the hidden
tool `rebind_session` over this server's own stdio connection (the proof that the caller is the
Claude Code process that started it):

- after `/clear` (`source` `clear`, at SessionStart), armed by the old id: the `SessionEnd` hook,
  which still finds the server, arms it (`arm`, POST /v1/rebind/arm) for one call within ARM_SEC;
- after `/resume` or `/branch` at the next prompt (`source` `prompt`), armed the same way, but
  until that prompt: at a resume's SessionStart no hook calls, since a launch with `--resume` or
  `--continue` has that source too, before the server is connected, and Claude Code would show the
  hook as failed (#1422);
- at a prompt unarmed only while the server is not bound: the first prompt's call with the
  server's own id binds it, and one with another id moves it once. It is the safety net for a
  server that started under another id than the conversation's (`--continue`).

Every such call uses the arming up, also one that moves nothing (`use_arming`).

The agent's name stays the process's: its kept part (the nonce) is copied to the new id, and the
old id's file and lock stay, so a later `--resume` of the old conversation gets a name of its own
while this server runs (RT-6.36)."""

from __future__ import annotations

import logging
import math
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
RESUME = "resume"  # SessionEnd's reason for `/resume` and `/branch`: armed until the next prompt
# Claude Code's session ids are UUIDs; anything else is no id (a hook that substituted nothing).
_SID = re.compile(r"[0-9A-Za-z][0-9A-Za-z-]{7,63}")

_armed_until = 0.0
_armed_resume = False
_bound = False


def reset() -> None:
    """Tests: unarmed and unbound."""
    global _bound
    _disarm()
    _bound = False


def arm(reason: str = "", now: float | None = None) -> float | None:
    """The SessionEnd hook saw the conversation end under this server's id, for `reason`: one
    rebind may follow. For a resume until the next prompt (None), which a person may type much
    later; else within ARM_SEC (returned), also for a hook before 0.132.0, which names no reason.
    A later arming replaces an earlier one."""
    global _armed_until, _armed_resume
    _armed_resume = reason == RESUME
    if _armed_resume:
        _armed_until = math.inf
        return None
    _armed_until = (time.monotonic() if now is None else now) + ARM_SEC
    return ARM_SEC


def _disarm() -> None:
    global _armed_until, _armed_resume
    _armed_until, _armed_resume = 0.0, False


def use_arming(source: str, client: str) -> str:
    """A call of Claude Code's hooks uses the arming up, whatever comes of it: a move, a refusal,
    the server's own id or no id. So one arming never moves the server twice, and none outlives
    the next prompt. `/clear`'s own call comes before the new conversation's first prompt, so a
    prompt closes an arming for `/clear` too. What the conversation came from, as `line` and
    `context` name it: "" at a prompt that follows no resume."""
    if client != CLAUDE_CODE or source not in ARMED | {PROMPT}:
        return ""
    came = source if source in ARMED else RESUME if _armed_resume else ""
    _disarm()
    return came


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
        return "already bound" if _bound and not _armed_resume else ""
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
    global _bound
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
    _disarm()
    _bound = True


def note_bound(*, probe: bool = False) -> None:
    """A call with the server's own id, or a hook API request that found the server under it
    (hookapi): from now on a prompt's call with another id is refused. `probe`: the request was
    another server's start check (hookapi.PROBE_HEADER), which found this one through the
    workspace's file, so it binds nothing: a server no hook has found stays unbound."""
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


def line(source: str, open_ids: list[str] | None, *, cut: bool = False) -> str:
    """The fyi line in the HELLO thread: the model may not have posted an IDLE before `/clear`.
    None: the TASKs could not be read; `cut`: they were, but not from the whole window (#1861)."""
    what = "context cleared" if source == "clear" else "conversation resumed"
    if open_ids is None:
        return f"{what} · open TASKs not read"
    return f"{what} · open: {', '.join(open_ids) or '–'}" + (" · older posts not read" if cut else "")


def context(source: str, hello: str, rows: list[dict[str, object]] | None, carried: str = "", *,
            cut: bool = False) -> str:
    """The new conversation's context (the hook's additionalContext): what it took over. `rows`
    None: the TASKs could not be read (in time); `cut`: read, but not from the whole window, so the
    list may lack older ones (#1861). `carried`: after `/clear` the asks; the own latest posts, the
    last IDLE and the crown's note."""
    what = "after /clear" if source == "clear" else "after /resume"
    head = (f"Choirbus (RT-6.60): {what} this conversation keeps the running bus session: your agent "
            f"name and your HELLO thread{f' {hello}' if hello else ''}.")
    if rows is None:
        head += " Your open TASKs could not be read; look for them with list_recent."
    elif rows:
        tasks = "; ".join(f"{r.get('task')} \"{r.get('title', '')}\" ({r.get('state', '')})" for r in rows)
        head += f" Open TASKs assigned to you, each a thread root: {tasks}. Read each with get_thread."
    elif not cut:
        head += " No open TASK is assigned to you."
    else:
        head += " No open TASK assigned to you was found."
    if rows is not None and cut:
        head += " Older posts were not read, so this may be incomplete; look for older TASKs with list_recent."
    return head + " Load the skill choirbus:choirbus before your next bus post." + carried
