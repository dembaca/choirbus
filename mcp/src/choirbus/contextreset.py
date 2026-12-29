"""A session that has run long: the server asks its person for `/clear` (#208, RT-6.68).

Claude Code only: it alone reports compactions with a `/clear` the server sees. Due after
`COMPACTIONS_DUE` compactions since the last `/clear`, or with a reported context of `CTX_DUE` %
(an unknown context is not 0 and not due), and only in a pause: a turn end with a fresh report of
no subagent and no background job (no report counts as busy, so a session that reports none is
never due). Then, once per context and at most every `REQUEST_EVERY_SEC`:

1. the turn end asks the agent for its `IDLE` handoff (`step`, the Stop hook's `POST /v1/context-reset`);
2. at the next turn end after that post the server asks the person for `/clear` (`request`), a question
   of its own (`asks.RESET_SCOPE`): it counts in no ask queue, gets no reminder, and no answer to it
   approves anything. A 👎 closes it;
3. the server sees the `/clear` (`done`), closes the ask and starts counting anew.

`request` and `done` are the one place that knows how a session is reset, so that a command over ACP
can replace the question to the person later. The three numbers are estimates.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from . import a2a, asks, session_file

log = logging.getLogger(__name__)

COMPACTIONS_DUE = 2
CTX_DUE = 60
REQUEST_EVERY_SEC = 4 * 3600
HANDOFF_CHARS = 600  # of the kept IDLE, as turnend._posts cuts a post
_PENDING = f"pending:{uuid.uuid4().hex}"  # asked, the post on its way in this process


async def _no_sink(_why: str) -> str:
    return ""


# Set by server.py: posts the ask to the person, returns its id ("" for none).
sink: Callable[[str], Awaitable[str]] = _no_sink


async def _no_mark(_ask: str) -> None:
    pass


# Set by server.py: marks an ask closed by a `/clear` with its ✅.
closed: Callable[[str], Awaitable[None]] = _no_mark


def path(uid: str) -> Path:
    return session_file.state_dir() / f"context-{session_file.state_key(uid)}.json"


def _read(uid: str) -> dict[str, Any]:
    if not uid:
        return {}
    try:
        got = json.loads(path(uid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _write(uid: str, state: dict[str, Any]) -> bool:
    """Whether the state was kept: nothing is asked that cannot be noted as asked."""
    if not uid:
        return False
    try:
        session_file.write_private(path(uid), json.dumps(state))
    except OSError as exc:
        log.info("context state not kept: %s", exc)
        return False
    return True


def _asked(state: dict[str, Any]) -> str:
    """The ask of this context ("" for none): a post an earlier process never noted is none."""
    asked = str(state.get("asked") or "")
    return "" if asked.startswith("pending") and asked != _PENDING else asked


def _open_resets(uid: str) -> list[str]:
    return [ask for ask in asks.open_asks(uid) if asks.is_reset(uid, ask)]


def compacted(uid: str) -> None:
    """One compaction more since the last `/clear`."""
    state = _read(uid)
    _write(uid, state | {"compactions": int(state.get("compactions", 0)) + 1})


def posted(uid: str, post_id: str, message: str, at_ms: int) -> None:
    """An own post in the work channel: an `IDLE` is kept as the handoff, for the context after
    `/clear`, and is the one a pending request waits for."""
    if a2a.status_word(message) != "IDLE":
        return
    state = _read(uid)
    state["handoff"] = {"id": post_id, "at": at_ms, "message": message[:HANDOFF_CHARS]}
    if state.get("prepared") and not state.get("asked"):
        state["ready"] = True
    _write(uid, state)


def handoff(uid: str) -> dict[str, Any]:
    """The kept `IDLE` ({id, at, message}), {} for none."""
    got = _read(uid).get("handoff")
    return got if isinstance(got, dict) else {}


def due(uid: str, ctx: float | None, quiet: bool, now: float | None = None) -> str:
    """Why a `/clear` is due, "" where it is not (see the module's text)."""
    state = _read(uid)
    if not uid or not quiet or state.get("prepared"):
        return ""
    if (time.time() if now is None else now) - float(state.get("last", 0)) < REQUEST_EVERY_SEC:
        return ""
    if (count := int(state.get("compactions", 0))) >= COMPACTIONS_DUE:
        return f"{count} compactions since the last /clear"
    return f"context at {round(ctx)} %" if ctx is not None and ctx >= CTX_DUE else ""


def step(uid: str, ctx: float | None, quiet: bool, now: float | None = None) -> tuple[str, str]:
    """What a turn end does: ("prepare", why) once when due, ("ask", why) once the handoff
    is posted, else ("", ""). Either is noted here, so it happens once per context."""
    now = time.time() if now is None else now
    state = _read(uid)
    if quiet and state.get("ready") and not _asked(state):
        if out := _open_resets(uid):  # posted, but the process ended before it noted it
            _write(uid, state | {"asked": out[-1]})
        elif _write(uid, state | {"asked": _PENDING}):
            return "ask", str(state.get("why", ""))
    elif (why := due(uid, ctx, quiet, now)) and _write(uid, state | {"prepared": True, "why": why, "last": now}):
        return "prepare", why
    return "", ""


async def request(uid: str, why: str) -> None:
    """Ask the person for `/clear`; one that could not be posted is tried at the next turn end."""
    try:
        ask = await sink(why)
    except Exception as exc:  # noqa: BLE001 — the next turn end tries again
        log.info("the ask for /clear failed: %s", exc)
        ask = (_open_resets(uid) or [""])[-1]  # it failed after the ask was out: not asked twice
    state = _read(uid)
    if state.get("asked") == _PENDING:
        _write(uid, state | {"asked": ask})
    elif ask and asks.resolve(uid, ask):  # a `/clear` came while it went out
        try:
            await closed(ask)
        except Exception as exc:  # noqa: BLE001 — the ask is closed all the same
            log.info("the ask for /clear is closed, not marked: %s", type(exc).__name__)


def done(uid: str) -> list[str]:
    """The server saw the `/clear`: a new context. Every open ask for one closes, noted here or not,
    and their ids are returned; the time of the last request and the kept handoff stay."""
    _write(uid, {k: v for k, v in _read(uid).items() if k in ("last", "handoff")})
    return [ask for ask in _open_resets(uid) if asks.resolve(uid, ask)]


async def reaction(client: Any, uid: str, ask: str, person: str, emoji: str) -> None:
    """A reaction on the server's ask: a trusted human's 👎 closes it, not again in this context
    (the state stays as asked). Every other answer changes nothing, and none reaches the model."""
    try:
        if asks.answer_of(emoji) != "no" or person not in await client.trusted_humans():
            return
        # the ✅ first: one that fails leaves the ask open, for the next 👎 or the `/clear`
        await client.add_reaction(ask, a2a.done_reaction())
        asks.resolve(uid, ask)
    except Exception as exc:  # noqa: BLE001 — never ends the reader that brought the reaction
        log.info("answer to the ask for /clear not taken: %s", type(exc).__name__)
