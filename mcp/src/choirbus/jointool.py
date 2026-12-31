"""The tool `join`: the sign-in through the harness's dialog (ADR-040 point 2, RT-6.34 step 3).

`/choirbus:join` hands the model one instruction, to call `join`. Round 1 opens a loopback
listener (codeflow.Flow) and answers with an `InputRequiredResult` holding an elicitation in URL
mode (protocol 2026-07-28, MCP SDK 2.x): the harness shows the person a dialog with the sign-in
URL; the model never sees it. Round 2 comes with the person's answer: on "accept" (Claude Code's
"I'm done, continue") the tool waits for the redirect, at most codeflow.WAIT_SEC from round 1, and
hands the code to the login (`Login.take_code`); on "decline" or "cancel" it closes the listener
and the device login goes on as the fallback (ADR-040 point 3). A token the login gets by that
device login, or from a login another session stored, ends the wait too and closes the listener:
the outcome is "signed in" whichever way brought it (#1617). A client without URL mode, a
protocol before 2026-07-28 and a remote session (CLAUDE_CODE_REMOTE) get no dialog: the device
login is the way there. Every answer to the model names only the outcome, never a URL or a code.

On a protocol from 2025-11-25 up to 2026-07-28 (a channel session: Claude Code registers a channel
only there, channel.py; #1302) the same dialog goes as the server's own request, `elicitation/create`
in URL mode, while the tool call waits for the person's answer; that answer is round 2. A client
before 2025-11-25 has no URL mode at all.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import sys
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

from mcp_types import ElicitRequest, ElicitRequestURLParams, InputRequiredResult

from . import codeflow, hostjoin, login, owners, stats

log = logging.getLogger(__name__)

PROTOCOL = "2026-07-28"  # the first revision that elicits through InputRequiredResult
URL_MODE = "2025-11-25"  # the first revision with URL mode, there as the server's own request (#1302)
CODEX_URL_MODE = "2025-06-18"  # Codex advertises URL mode on this revision and handles elicitation/create
_PLATFORM = sys.platform  # the host's, read once; the tests set it
KEY = "signin"
DEVICE_KEY = "device"
DEVICE_CLOSED = "The person closed the device sign-in prompt."
DEVICE_WAITING = "Finish signing in in your browser, then check whether Choirbus joined."

NO_LOGIN = "not signed in: no NATS login runs in this session; /choirbus:join shows why"
ALREADY = "already signed in as {user}; nothing to do"
NO_DIALOG = ("no sign-in dialog here ({why}); the device login is the way in this session: "
             "/choirbus:join shows it to the person")
DECLINED = ("the person closed the sign-in dialog; the device login stays the way: "
            "/choirbus:join shows it to the person")
NOT_SIGNED = "not signed in ({why}); the device login stays the way: /choirbus:join shows it"
JOINED = "signed in as {user}; the session joins the bus"
GONE = ("the sign-in dialog's outcome is no longer known; "
        "/choirbus:join shows the login's state to the person")
STILL_WAITING = ("no sign-in came back from the browser yet; the bus waits for it until {until}, "
                 "after that or to try again: /choirbus:join")
# #1618: how long "I'm done" waits for the sign-in before it answers STILL_WAITING; the sign-in
# goes on to its own codeflow.WAIT_SEC.
ACCEPT_WAIT_SEC = 20.0
# How long a sign-in's outcome waits for round 2 after it ended.
KEEP_SEC = 120.0
# Beyond codeflow.WAIT_SEC, how long the dialog's own request (before PROTOCOL) may still wait.
DIALOG_GRACE_SEC = 15.0
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class Round:
    """What one call of the tool brings: the session's protocol and capabilities, and in round 2
    the person's answers and the request state of round 1."""

    protocol: str | None
    caps: Any
    responses: Mapping[str, Any] | None = None
    request_state: str | None = None
    # Before PROTOCOL: sends the dialog as the server's own request and returns the person's answer
    # (message, url, elicitation id); None where the connection can send none.
    elicit: Callable[[str, str, str], Awaitable[Any]] | None = None
    codex: bool = False


# Round 1's open sign-ins by their request state: each a task that waits for the redirect and
# hands the code to the login as soon as it comes, whether or not the person also answers the
# dialog (round 2 only reads its outcome), and that closes the listener at the latest at
# codeflow.WAIT_SEC. An ended one stays KEEP_SEC for round 2 to read its outcome. At most one
# waits at a time (ADR-040 point 2.5): a second call shows the same dialog again.
_flows: dict[str, tuple[codeflow.Flow, asyncio.Task[str]]] = {}
_until: dict[str, float] = {}  # each sign-in's end on the wall clock, for STILL_WAITING (#1618)


async def _sign_in(running: login.Login, flow: codeflow.Flow) -> str:
    try:
        code, user = await _redirect_or_token(running, flow)
    except codeflow.Declined as exc:
        return _unless_signed(running, NOT_SIGNED.format(why=f"Keycloak sent the person back: {exc}"))
    except TimeoutError:
        return _unless_signed(running, NOT_SIGNED.format(why="no sign-in came back in time"))
    finally:
        flow.close()
    if not code:  # the login got its token another way, the device login: the listener is closed
        log.warning("login: signed in by the device login while the dialog waited")
        return JOINED.format(user=user)
    try:
        user = await running.take_code(code, flow.redirect, flow.verifier)
    except login.LoginError as exc:
        return _unless_signed(running, NOT_SIGNED.format(why=str(exc)[:160]))
    except Exception as exc:  # noqa: BLE001 - the store or the network: the kind only, never the text
        log.warning("login: the dialog's sign-in failed (%s)", type(exc).__name__)
        return _unless_signed(running, NOT_SIGNED.format(why=f"the sign-in was not taken in ({type(exc).__name__})"))
    log.warning("login: signed in through the dialog")
    return JOINED.format(user=user)


async def _redirect_or_token(running: login.Login, flow: codeflow.Flow) -> tuple[str, str]:
    """The redirect's code and '', or '' and the person once the login holds a token by another
    way first (#1617: the device login shown beside the dialog). Declined or TimeoutError from the
    redirect as `Flow.code` raises them; a token wins over a redirect that came at the same moment,
    whose code would only be refused as "already signed in"."""
    redirect = asyncio.ensure_future(flow.code(codeflow.WAIT_SEC))
    token = asyncio.ensure_future(running.signed_in())
    try:
        await asyncio.wait({redirect, token}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiting in (redirect, token):
            waiting.cancel()  # a no-op on the one that ended
    if token.done() and not token.cancelled():
        return "", token.result()
    return redirect.result(), ""


def _unless_signed(running: login.Login, failed: str) -> str:
    """A sign-in through the dialog that brought no token: JOINED all the same where the login holds
    one by now, whichever way brought it (#1617), else `failed`."""
    now = running.state()
    return JOINED.format(user=now.user) if now.state == "token" else failed


def _keep(key: str, running: login.Login, flow: codeflow.Flow) -> None:
    task = asyncio.create_task(_sign_in(running, flow))
    _flows[key] = (flow, task)
    _until[key] = time.time() + codeflow.WAIT_SEC

    def forget(ended: asyncio.Task[str]) -> None:
        if _flows.get(key, (None, None))[1] is ended:
            _flows.pop(key, None)
            _until.pop(key, None)

    task.add_done_callback(lambda ended: asyncio.get_running_loop().call_later(KEEP_SEC, forget, ended))


def _waiting() -> tuple[str, codeflow.Flow, asyncio.Task[str]] | None:
    """The sign-in still under way, if one is: waiting for its redirect, or taking its code in."""
    return next(((key, flow, task) for key, (flow, task) in _flows.items() if not task.done()), None)


def offered(client: str, environ: Mapping[str, str] | None = None) -> bool:
    """Whether `/choirbus:join` hands over to the tool (its hook's `dialog`): a login runs without
    a token, and the client is Claude Code on this machine (hostjoin.keeps_code_out: never a
    remote session). The tool itself still checks the client's dialog and answers why not."""
    running = login.current()
    if not isinstance(running, login.Login) or running.state().state == "token":
        return False
    env = os.environ if environ is None else environ
    return (stats.harness(client) == "claude-code" and hostjoin.keeps_code_out(client, env)
            and not _no_browser_here(env))


def _no_browser_here(environ: Mapping[str, str]) -> str:
    """Why no browser on this machine reaches the flow's loopback redirect, '' when one may (#1302):
    an SSH session's person sits at another machine, and a Linux host without a display has no
    browser of its own; a browser elsewhere reaches 127.0.0.1 only through a tunnel, so the device
    login is the way there. corral on macOS keeps the dialog (shown there): the link is copied
    into the browser beside it; elsewhere a sandbox keeps it where it passes the display through."""
    if environ.get("SSH_CONNECTION") or environ.get("SSH_TTY"):
        return "an SSH session: a browser at another machine never reaches this one's loopback"
    if _PLATFORM.startswith("linux") and not _display(environ):
        return "no display here: no browser on this machine reaches its loopback"
    return ""


def _display(environ: Mapping[str, str]) -> bool:
    """Whether a Linux host has a browser of its own: an X or a Wayland display, or WSL, where
    Claude Code opens the Windows browser and Windows forwards localhost to the Linux side."""
    names = ("DISPLAY", "WAYLAND_DISPLAY", "WSL_DISTRO_NAME", "WSL_INTEROP")
    return any(environ.get(name) for name in names)


def _before(protocol: str | None, revision: str) -> bool:
    """Whether the client's protocol is before `revision` (one that is no date counts as before)."""
    if not protocol or not _DATE.fullmatch(protocol):
        return True
    return protocol < revision


def _url_capability(caps: Any) -> bool:
    if isinstance(caps, Mapping):
        modes = caps.get("elicitation")
        return isinstance(modes, Mapping) and isinstance(modes.get("url"), Mapping)
    return getattr(getattr(caps, "elicitation", None), "url", None) is not None


def codex_url_dialog(protocol: str | None, caps: Any) -> bool:
    """Codex must advertise URL elicitation in the handshake or the request envelope."""
    return protocol in (CODEX_URL_MODE, URL_MODE, PROTOCOL) and _url_capability(caps)


def _dialog_refusal(call: Round, environ: Mapping[str, str]) -> str:
    """Why this session gets no dialog, '' when it does."""
    if environ.get("CLAUDE_CODE_REMOTE", "").strip().lower() == "true":
        return "a remote session: a browser elsewhere never reaches its loopback"
    if why := _no_browser_here(environ):
        return why
    if _before(call.protocol, URL_MODE) and not call.codex:
        return f"the client speaks MCP {call.protocol or 'unknown'}, the dialog needs {URL_MODE} or later"
    if _before(call.protocol, PROTOCOL) and call.elicit is None:
        return "this connection cannot send the dialog"
    if not _url_capability(call.caps):
        return "the client offers no dialog in URL mode"
    return ""


def _message(flow: codeflow.Flow) -> str:
    """The dialog's text (#1618): the console and the person it signs in, and Keycloak's host,
    which the person checks in the browser, since the link itself is the listener's short one."""
    joined = hostjoin.state().url
    where = urlsplit(joined.console).hostname if joined is not None else ""
    owner = owners.responsible_human()
    keycloak = urlsplit(flow.authorize).hostname or "Keycloak"
    return (f"Sign in to the agent bus{f' of {where}' if where else ''}"
            f"{f' as {owner}' if owner else ''}: the link opens the sign-in at {keycloak} in your "
            "browser. Check that address before you type your password, then choose \"I'm done\". "
            "Where no browser opens (a sandbox), copy the link into the browser on this machine. A "
            "browser page that asks for a code is the device login, the other way: either one is enough.")


def _action(answer: Any) -> str:
    value = getattr(answer, "action", None)
    if value is None and isinstance(answer, Mapping):
        value = answer.get("action")
    return str(value or "")


async def run(call: Round, environ: Mapping[str, str] | None = None, *,
              device: bool = False) -> str | InputRequiredResult:
    """One round of the tool (see the module's text). Round 2 reads its sign-in's outcome before
    anything else: once signed in, the token is there, and the outcome is still JOINED."""
    if call.responses and call.request_state and call.request_state != DEVICE_KEY:
        held = _flows.get(call.request_state)
        return GONE if held is None else await _finish(*held, call.responses.get(KEY), call.request_state)
    running = login.current()
    if not isinstance(running, login.Login):
        return NO_LOGIN
    now = running.state()
    if now.state == "token":
        return ALREADY.format(user=now.user)
    if call.codex and call.responses and call.request_state == DEVICE_KEY:
        return _device_outcome(call.responses.get(DEVICE_KEY))
    env = os.environ if environ is None else environ
    if device or (call.codex and _no_browser_here(env)):
        if not call.codex:
            return "This session cannot show a device login in the Codex interface."
        return await _device_dialog(call, running)
    return await _browser_dialog(call, running, env)


async def _browser_dialog(call: Round, running: login.Login,
                          env: Mapping[str, str]) -> str | InputRequiredResult:
    if why := _dialog_refusal(call, env):
        return NO_DIALOG.format(why=why)
    if (waiting := _waiting()) is not None:  # one dialog at a time: the same one again
        key, flow, task = waiting
        # its redirect came, the listener is closed: the outcome, never a dead port
        return await asyncio.shield(task) if flow.done else await _ask(call, key, flow, task)
    return await _open(call, running)


def _device_outcome(answer: Any) -> str:
    return DEVICE_WAITING if _action(answer) == "accept" else DEVICE_CLOSED


async def _device_dialog(call: Round, running: login.Login) -> str | InputRequiredResult:
    """Show the checked device link and code only in the Codex prompt."""
    if why := await running.ask_if_capped():
        return why
    now = running.state()
    if now.state == "token":
        return ALREADY.format(user=now.user)
    if not (now.link and now.code):
        return cast(str, login.describe(now)["reason"])
    message = (f"Sign in to Choirbus as {owners.responsible_human()} and enter {now.code}. "
               f"Approve only a login you just started. The code is valid for {login.span_text(now.left)}.")
    key = secrets.token_urlsafe(16)
    if not _before(call.protocol, PROTOCOL):
        return _url_prompt(DEVICE_KEY, message, now.link, key, DEVICE_KEY)
    if call.elicit is None:
        return "This connection cannot show the Codex device sign-in prompt."
    try:
        answer = await asyncio.wait_for(call.elicit(message, now.link, key), now.left)
    except TimeoutError:
        return _unless_signed(running, "The device sign-in prompt expired. Ask to join Choirbus again.")
    except Exception as exc:  # noqa: BLE001 - an MCP error could include the prompt
        log.warning("login: the device sign-in prompt was not shown (%s)", type(exc).__name__)
        return _unless_signed(running, "Codex could not show the device sign-in prompt. Check the Choirbus MCP log.")
    return _unless_signed(running, _device_outcome(answer))


def _url_prompt(name: str, message: str, url: str, key: str, state: str) -> InputRequiredResult:
    ask = ElicitRequest(params=ElicitRequestURLParams(message=message, url=url, elicitation_id=key))
    return InputRequiredResult(input_requests={name: ask}, request_state=state)


async def _ask(call: Round, key: str, flow: codeflow.Flow, task: asyncio.Task[str]) -> str | InputRequiredResult:
    """The dialog: from PROTOCOL in the tool's result, before it as the server's own request,
    whose answer is round 2 at once (#1302)."""
    if _before(call.protocol, PROTOCOL) and call.elicit is not None:
        return await _ask_itself(call.elicit, key, flow, task)
    return _url_prompt(KEY, _message(flow), flow.link, key, key)


async def _ask_itself(elicit: Callable[[str, str, str], Awaitable[Any]], key: str, flow: codeflow.Flow,
                      task: asyncio.Task[str]) -> str:
    """Before PROTOCOL: the dialog as the server's own request, raced against the sign-in (review
    of #1303): the person's answer is round 2 at once; a sign-in that ends first (the redirect came
    and was taken in, or its listener ran out) gives its outcome and the dialog's request is
    withdrawn, so a dialog nobody answers never holds the tool call past the listener's
    codeflow.WAIT_SEC. A second /choirbus:join while it is open sends the same dialog again (the
    same elicitation id), raced against the same sign-in."""
    dialog = asyncio.ensure_future(elicit(_message(flow), flow.link, key))
    try:
        await asyncio.wait({dialog, task}, timeout=codeflow.WAIT_SEC + DIALOG_GRACE_SEC,
                           return_when=asyncio.FIRST_COMPLETED)
    except asyncio.CancelledError:
        # the tool call was cancelled: the dialog goes, the listener stays until its own
        # codeflow.WAIT_SEC, so a sign-in the person finishes is still taken in
        dialog.cancel()
        raise
    if not dialog.done():
        dialog.cancel()
        return await asyncio.shield(task) if task.done() else _gave_up(flow, task)
    try:
        answer = dialog.result()
    except Exception as exc:  # noqa: BLE001 - no back channel, a refused request: no dialog, the kind only
        log.warning("login: the sign-in dialog was not shown (%s)", type(exc).__name__)
        _end(flow, task)
        return NO_DIALOG.format(why=f"the client did not show it ({type(exc).__name__})")
    return await _finish(flow, task, answer, key)


def _gave_up(flow: codeflow.Flow, task: asyncio.Task[str]) -> str:
    _end(flow, task)
    return NOT_SIGNED.format(why="the dialog was not answered in time")


def _waits(flow: codeflow.Flow, task: asyncio.Task[str]) -> bool:
    """Whether a sign-in still waits for its redirect (none came, nothing ended it)."""
    return not (flow.done or task.done())


def _end(flow: codeflow.Flow, task: asyncio.Task[str]) -> None:
    """Close a sign-in whose redirect has not come: the listener and its waiting task."""
    if _waits(flow, task):
        flow.close()
        task.cancel()


async def _open(call: Round, running: login.Login) -> str | InputRequiredResult:
    """Round 1: the listener and the dialog, or why not."""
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
    return await _ask(call, key, flow, _flows[key][1])


async def _finish(flow: codeflow.Flow, task: asyncio.Task[str], answer: Any, key: str) -> str:
    """Round 2: the person's answer; on "accept" the sign-in's outcome once it is there, at most
    ACCEPT_WAIT_SEC (#1618), else STILL_WAITING while the sign-in goes on. A decline after the
    redirect came does not stop the sign-in under way."""
    if _action(answer) != "accept" and _waits(flow, task):
        _end(flow, task)
        return DECLINED
    if task.cancelled():  # a second answer after a decline
        return DECLINED
    try:
        return await asyncio.wait_for(asyncio.shield(task), ACCEPT_WAIT_SEC)
    except TimeoutError:
        until = time.strftime("%H:%M", time.localtime(_until.get(key, time.time())))
        return STILL_WAITING.format(until=until)
