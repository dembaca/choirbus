"""The tool `join`: the sign-in through the harness's dialog (ADR-040 point 2, RT-6.34 step 3).

`/choirbus:join` hands the model one instruction, to call `join`. Round 1 opens a loopback
listener (codeflow.Flow) and answers with an `InputRequiredResult` holding an elicitation in URL
mode (protocol 2026-07-28, MCP SDK 2.x): the harness shows the person a dialog with the sign-in
URL; the model never sees it. Round 2 comes with the person's answer: on "accept" (Claude Code's
"I'm done, continue") the tool waits for the redirect, at most codeflow.WAIT_SEC from round 1, and
hands the code to the login (`Login.take_code`); on "decline" or "cancel" it closes the listener
and the device login goes on as the fallback (ADR-040 point 3). A client without URL mode, a
protocol before 2026-07-28 and a remote session (CLAUDE_CODE_REMOTE) get no dialog: the device
login is the way there. Every answer to the model names only the outcome, never a URL or a code.
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from mcp_types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult

from . import codeflow, hostjoin, login, owners, stats

log = logging.getLogger(__name__)

PROTOCOL = "2026-07-28"  # the first revision that elicits through InputRequiredResult
KEY = "signin"

NO_LOGIN = "not signed in: no NATS login runs in this session; /choirbus:join shows why"
ALREADY = "already signed in as {user}; nothing to do"
NO_DIALOG = ("no sign-in dialog here ({why}); the device login is the way in this session: "
             "/choirbus:join shows it to the person")
DECLINED = ("the person closed the sign-in dialog; the device login stays the way: "
            "/choirbus:join shows it to the person")
NOT_SIGNED = "not signed in ({why}); the device login stays the way: /choirbus:join shows it"
JOINED = "signed in as {user}; the session joins the bus"

# Round 1's open sign-ins by their request state: each a task that waits for the redirect and
# hands the code to the login as soon as it comes, whether or not the person also answers the
# dialog (round 2 only reads its outcome), and that closes the listener at the latest at
# codeflow.WAIT_SEC.
_flows: dict[str, tuple[codeflow.Flow, asyncio.Task[str]]] = {}


async def _sign_in(running: login.Login, flow: codeflow.Flow) -> str:
    try:
        code = await flow.code(codeflow.WAIT_SEC)
    except codeflow.Declined as exc:
        return NOT_SIGNED.format(why=f"Keycloak sent the person back: {exc}")
    except TimeoutError:
        return NOT_SIGNED.format(why="no sign-in came back in time")
    finally:
        flow.close()
    try:
        user = await running.take_code(code, flow.redirect, flow.verifier)
    except login.LoginError as exc:
        return NOT_SIGNED.format(why=str(exc)[:160])
    log.warning("login: signed in through the dialog")
    return JOINED.format(user=user)


def _keep(key: str, running: login.Login, flow: codeflow.Flow) -> None:
    task = asyncio.create_task(_sign_in(running, flow))
    _flows[key] = (flow, task)
    task.add_done_callback(lambda _t: _flows.pop(key, None) if _flows.get(key, (None, None))[1] is _t else None)


def offered(client: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether `/choirbus:join` hands over to the tool (its hook's `dialog`): a login runs without
    a token, and the client is Claude Code on this machine (hostjoin.keeps_code_out: never a
    remote session). The tool itself still checks the client's dialog and answers why not."""
    running = login.current()
    if not isinstance(running, login.Login) or running.state().state == "token":
        return False
    env = os.environ if environ is None else environ
    return stats.harness(client) == "claude-code" and hostjoin.keeps_code_out(client, env)


def _dialog_refusal(protocol: str | None, caps: Any, environ: Mapping[str, str]) -> str:
    """Why this session gets no dialog, '' when it does."""
    if environ.get("CLAUDE_CODE_REMOTE", "").strip().lower() == "true":
        return "a remote session: a browser elsewhere never reaches its loopback"
    if not protocol or protocol < PROTOCOL:
        return f"the client speaks MCP {protocol or 'unknown'}, the dialog needs {PROTOCOL}"
    elicitation = getattr(caps, "elicitation", None)
    if elicitation is None or getattr(elicitation, "url", None) is None:
        return "the client offers no dialog in URL mode"
    return ""


def _message() -> str:
    """The dialog's text: the console and the person it signs in, as the person checks them."""
    joined = hostjoin.state().url
    where = urlsplit(joined.console).hostname if joined is not None else ""
    owner = owners.responsible_human()
    return (f"Sign in to the agent bus{f' of {where}' if where else ''}"
            f"{f' as {owner}' if owner else ''}. Without a browser here (a sandbox): "
            "\u2318-click or copy the link, sign in, then choose \"I'm done\".")


def _action(answer: Any) -> str:
    value = getattr(answer, "action", None)
    if value is None and isinstance(answer, Mapping):
        value = answer.get("action")
    return str(value or "")


async def run(protocol: str | None, caps: Any, responses: Mapping[str, Any] | None,
              request_state: str | None, environ: Mapping[str, str] | None = None) -> str | InputRequiredResult:
    """One round of the tool (see the module's text)."""
    running = login.current()
    if not isinstance(running, login.Login):
        return NO_LOGIN
    now = running.state()
    if now.state == "token":
        return ALREADY.format(user=now.user)
    held = _flows.get(request_state) if request_state else None
    if held is None or not responses:
        return await _open(running, protocol, caps, os.environ if environ is None else environ)
    return await _finish(*held, responses.get(KEY))


async def _open(running: login.Login, protocol: str | None, caps: Any,
                environ: Mapping[str, str]) -> str | InputRequiredResult:
    """Round 1: the listener and the dialog, or why not."""
    if why := _dialog_refusal(protocol, caps, environ):
        return NO_DIALOG.format(why=why)
    try:
        authorize = await running.authorization_endpoint()
    except login.LoginError as exc:
        return NO_DIALOG.format(why=str(exc)[:120])
    if not authorize:
        return NO_DIALOG.format(why="Keycloak names no authorization endpoint")
    try:
        flow = await codeflow.Flow.open(authorize, running.settings.client_id)
    except OSError as exc:
        return NO_DIALOG.format(why=f"no loopback port ({type(exc).__name__})")
    key = secrets.token_urlsafe(16)
    _keep(key, running, flow)
    ask = ElicitRequest(params=ElicitRequestURLParams(message=_message(), url=flow.url, elicitation_id=key))
    return InputRequiredResult(input_requests={KEY: ask}, request_state=key)


async def _finish(flow: codeflow.Flow, task: asyncio.Task[str], answer: Any) -> str:
    """Round 2: the person's answer; on "accept" the sign-in's outcome once it is there."""
    if _action(answer) != "accept" and not task.done():
        flow.close()
        task.cancel()
        return DECLINED
    return await asyncio.shield(task)
