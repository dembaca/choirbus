"""A small terminal client of the #1473 host: `python -m acpx.client`.

  keygen --key FILE --pin FILE [--anchor A]   a P-256 test key (0600, never overwritten) and its pin
                                              line appended to FILE, the host's --signer-file
  run --nats URL --machine M --key FILE --template fake|claude --cwd DIR [--session ID] [--anchor A]
      [--nats-user client --nats-password-file FILE]   the server's user `client` (`natsconf`)

`run` signs a start (`acp-start`) for the template and cwd, sends `initialize` (protocol 1, no fs, no
terminal) and `session/new`, then takes one prompt per line on stdin and signs each (`acp-prompt`).
It shows the agent's text chunks as they come and every other update as one short line, asks
`allow? [y/N]` for a `session/request_permission` (yes: `allow_once`, no: `reject_once`, never
`allow_always`), and ends a turn at its `stopReason`. While a question is open, updates are shown
and the question asked again; another request of the agent (a second permission request too) waits
and is asked after it. At a terminal only a line typed after the question was shown answers it;
from a pipe the next line does, also one typed ahead. Ctrl-C in a turn sends `session/cancel`; a
second Ctrl-C in that turn, a Ctrl-C at the prompt or SIGTERM sends `stop` and exits. End of file
means no more input: the turn and the lines typed ahead still run (a question with no line left
is answered `cancelled`), then `stop`; so `printf 'hello\nASK\ny\n' | ... run ...` works.
ACP's `Authentication required` error (code -32000 and a message that says so) to `session/new` or a prompt prints that Claude Code is not
logged in on this machine and stops. Exit codes: 0 a session that ended as asked, 1 one that ended
on an error answer, 2 a start that was refused.

Frames as the host wants them (`frames`, `resume`): `.out` in order, `{"ack": n}` for what arrived,
`{"resend": n}` for a hole and after a second of silence while it waits, a gap reported as a line.
What the agent sends is printed without control characters, so it cannot steer the terminal.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import signal
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, TextIO

from . import natsconf
from .frames import CLIENT_TO_HOST_MAX, EPOCH, HOST_TO_CLIENT_MAX, Frame, FrameError, Outgoing, Reassembler
from .host import dumps, parse
from .methods import CLIENT_CAPABILITIES, PROTOCOL_VERSION
from .resume import GAP, InOrder, parse_gap
from .signed import SESSION_RE
from .signer import Signer

AUTH_REQUIRED = -32000   # ACP's "Authentication required" (RequestError.authRequired)
AUTH_TEXT = re.compile(r"\bauth(?:entication)?[ _-]?required\b", re.IGNORECASE)
QUESTION = "allow? [y/N] "
NOT_LOGGED_IN = "Claude Code is not logged in on this machine"
CTL_TIMEOUT = 15.0
Event = tuple[str, Any]  # ("msg"|"gap"|"bad"|"line"|"eof"|"sigint"|"term", value)


class Quit(Exception):
    """Leave: the session is stopped on the way out."""


def clean(text: str) -> str:
    """`text` without control characters but newline and tab: agent output cannot steer the terminal."""
    return "".join(c for c in text if c in "\n\t" or not (c < " " or "\x7f" <= c <= "\x9f"))


def short(value: Any, limit: int = 160) -> str:
    text = clean(value if isinstance(value, str) else json.dumps(value, separators=(",", ":")))
    return text if len(text) <= limit else text[:limit - 1] + "…"


class Terminal:
    """Streams text chunks; every other line starts on a line of its own."""

    def __init__(self, out: TextIO = sys.stdout) -> None:
        self.out = out
        self.mid_line = False

    def text(self, text: str) -> None:
        text = clean(text)
        if text:
            self.out.write(text)
            self.out.flush()
            self.mid_line = not text.endswith("\n")

    def line(self, text: str) -> None:
        self.out.write(("\n" if self.mid_line else "") + text + "\n")
        self.out.flush()
        self.mid_line = False

    def ask(self, text: str) -> None:
        self.out.write(("\n" if self.mid_line else "") + text)
        self.out.flush()
        self.mid_line = False


class Tunnel:
    """One session's frames: sends framed messages to `.in`; receives `.out` in order into `events`,
    acknowledges and asks for holes again."""

    def __init__(self, nc: Any, machine: str, session: str, events: asyncio.Queue[Event]) -> None:
        self.nc, self.events = nc, events
        self.subject = f"acpx.{machine}.{session}"
        self.out = Outgoing(time.time_ns())
        self.order = InOrder()
        self.asm = Reassembler(HOST_TO_CLIENT_MAX)
        self.asked = 0

    async def attach(self) -> None:
        await self.nc.subscribe(f"{self.subject}.out", cb=self.on_out)
        await self.resend(1)

    async def resend(self, n: int) -> None:
        await self.nc.publish(f"{self.subject}.ack", json.dumps({"resend": n}).encode())

    async def poke(self) -> None:
        await self.resend(self.order.next)

    async def send(self, msg: dict[str, Any]) -> None:
        for frame in self.out.split(dumps(msg), CLIENT_TO_HOST_MAX):
            await self.nc.publish(f"{self.subject}.in", frame.data, headers=frame.headers())

    async def on_out(self, msg: Any) -> None:
        try:
            frames = self._frames(msg.headers or {}, msg.data)
            for frame in frames:
                self._deliver(frame)
        except (FrameError, ValueError) as exc:
            self.events.put_nowait(("bad", getattr(exc, "rule", "bad-frame")))
            return
        if frames:
            await self.nc.publish(f"{self.subject}.ack", json.dumps({"ack": self.order.next - 1}).encode())
        missing = self.order.missing
        if missing and missing != self.asked:
            self.asked = missing
            await self.resend(missing)

    def _frames(self, headers: dict[str, str], data: bytes) -> list[Frame]:
        if GAP not in headers:
            return self.order.push(Frame.parse(headers, data))
        before = len(self.order.gaps)
        frames = self.order.gap(int(headers[EPOCH]), *parse_gap(headers[GAP]))
        if len(self.order.gaps) > before:
            self.events.put_nowait(("gap", self.order.gaps[-1]))
        return frames

    def _deliver(self, frame: Frame) -> None:
        payload = self.asm.add(frame)
        if payload is None:
            return
        msg, rule = parse(payload)
        self.events.put_nowait(("msg", msg) if not rule else ("bad", rule))


def choose(options: Any, yes: bool | None) -> dict[str, Any]:
    """The outcome for a permission request: yes the first `allow_once`, no the first `reject_once`,
    None (or no such option) `cancelled`. Never `allow_always`."""
    want = {True: "allow_once", False: "reject_once"}.get(yes) if yes is not None else None
    for option in options if isinstance(options, list) else []:
        if isinstance(option, dict) and option.get("kind") == want and isinstance(option.get("optionId"), str):
            return {"outcome": "selected", "optionId": option["optionId"]}
    return {"outcome": "cancelled"}


def _summary(update: dict[str, Any]) -> str:
    content = update.get("content")
    if isinstance(content, dict) and content.get("type") == "text":
        return short(content.get("text", ""))
    if "title" in update or "status" in update:
        return short(f"{update.get('title', '')} ({update.get('status', '')})")
    return short({k: v for k, v in update.items() if k != "sessionUpdate"})


def _is_auth_error(error: Any) -> bool:
    """ACP's auth-required error only: code -32000 and a message "Authentication required" (or "auth
    required"); not any message with "auth" in it ("author", "OAuth")."""
    return (isinstance(error, dict) and error.get("code") == AUTH_REQUIRED
            and isinstance(error.get("message"), str) and bool(AUTH_TEXT.search(error["message"])))


def _option_label(option: dict[str, Any]) -> str:
    """An option as `kind: name` (the name says what the kind means here, e.g. a mode switch)."""
    kind, name = short(option.get("kind"), 20), option.get("name")
    return f"{kind}: {short(name, 60)}" if isinstance(name, str) and name else kind


def _yes(line: Any) -> bool:
    return str(line).strip().lower() in ("y", "yes")


class ClientSession:
    """One signed session from start to stop."""

    def __init__(self, nc: Any, args: argparse.Namespace, signer: Signer, term: Terminal) -> None:
        self.nc, self.args, self.signer, self.term = nc, args, signer, term
        self.events: asyncio.Queue[Event] = asyncio.Queue()
        self.tunnel = Tunnel(nc, args.machine, args.session, self.events)
        self.later: deque[Event] = deque()     # agent messages that came while a question waited
        self.held: deque[str] = deque()        # lines typed during a turn: the next prompts
        self.next_id = 1
        self.seq = 0
        self.start_nonce = ""
        self.acp = ""
        self.exit_code = 0
        self.eof = False                       # stdin has ended: no line comes after `held`
        self.tty = sys.stdin.isatty()
        self.echo = not self.tty               # a terminal shows what is typed by itself

    # -- events ------------------------------------------------------------------------------

    async def next_event(self, poke: bool = True) -> Event:
        if self.later:
            return self.later.popleft()
        while True:
            try:
                return await asyncio.wait_for(self.events.get(), 1.0)
            except TimeoutError:
                if poke:
                    await self.tunnel.poke()

    def aside(self, kind: str, value: Any) -> None:
        """An event that is neither the awaited answer nor a stop: kept or reported."""
        if kind == "line":
            self.held.append(value)
        elif kind == "eof":
            self.eof = True
        elif kind == "gap":
            self.term.line(f"[gap: frames {value[0]}..{value[1] - 1} lost]")
        elif kind == "bad":
            self.term.line(f"[refused from the host: {value}]")
        elif kind == "msg":
            self.term.line(f"[unexpected] {short(value)}")

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        rid, self.next_id = self.next_id, self.next_id + 1
        return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}

    # -- control -----------------------------------------------------------------------------

    async def ctl(self, req: dict[str, Any]) -> dict[str, Any]:
        reply = await self.nc.request(f"acpx.ctl.{self.args.machine}", json.dumps(req).encode(),
                                      timeout=CTL_TIMEOUT)
        got = json.loads(reply.data)
        return got if isinstance(got, dict) else {"ok": False, "rule": "bad-reply"}

    async def start(self) -> bool:
        envelope, self.start_nonce = self.signer.start(self.args.machine, self.args.session,
                                                       self.args.template, self.args.cwd)
        reply = await self.ctl({"op": "start", "session": self.args.session, "envelope": envelope})
        if not reply.get("ok"):
            self.term.line(f"[start refused: {reply.get('rule')}]")
            return False
        unfinished = reply.get("unfinished") or []
        self.term.line(f"[started {self.args.template} session={self.args.session} epoch={reply.get('epoch')} pid={reply.get('pid')}"
                       + (f" unfinished={len(unfinished)}" if unfinished else "") + "]")
        return True

    async def stop(self) -> None:
        try:
            reply = await self.ctl({"op": "stop", "session": self.args.session})
        except Exception as exc:  # noqa: BLE001 - leaving anyway; say why
            self.term.line(f"[stop failed: {type(exc).__name__}]")
            return
        self.term.line("[stopped]" if reply.get("ok") else f"[stop: {reply.get('rule')}]")

    # -- ACP ---------------------------------------------------------------------------------

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Sends a request and returns its answer; shows what comes meanwhile."""
        msg = self.request(method, params)
        await self.tunnel.send(msg)
        while True:
            kind, value = await self.next_event()
            if kind in ("sigint", "term"):
                raise Quit
            if kind == "msg" and isinstance(value, dict) and value.get("id") == msg["id"] and "method" not in value:
                return value
            if kind == "msg" and isinstance(value, dict) and "method" in value:
                await self.from_agent(value, cancelled=False)
            else:
                self.aside(kind, value)

    def failed(self, what: str, answer: dict[str, Any]) -> None:
        """Raises Quit for an error answer, with a line that says what failed."""
        error = answer.get("error")
        if error is None:
            return
        self.exit_code = 1
        if _is_auth_error(error):
            self.term.line(f"[{NOT_LOGGED_IN}]")
        else:
            self.term.line(f"[{what} failed: {short(error)}]")
        raise Quit

    async def handshake(self) -> None:
        init = await self.call("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                              "clientCapabilities": CLIENT_CAPABILITIES,
                                              "clientInfo": {"name": "acpx-client", "version": "0"}})
        self.failed("initialize", init)
        result = init.get("result") or {}
        self.term.line(f"[initialize] protocolVersion={result.get('protocolVersion')} "
                       f"agent={short(result.get('agentInfo', {}).get('name', '-'), 40)}")
        new = await self.call("session/new", {"cwd": self.args.cwd, "mcpServers": []})
        self.failed("session/new", new)
        self.acp = str((new.get("result") or {}).get("sessionId", ""))
        self.term.line(f"[session {short(self.acp, 80)}] type a prompt; Ctrl-C cancels a turn, "
                       "Ctrl-C at the prompt or end of file stops")

    async def from_agent(self, msg: dict[str, Any], cancelled: bool) -> bool:
        """Shows an update or answers a request of the agent; whether the turn is cancelled now."""
        method, params = msg.get("method"), msg.get("params")
        params = params if isinstance(params, dict) else {}
        if method == "session/update":
            self.show(params.get("update"))
        elif method == "session/request_permission" and "id" in msg:
            return await self.permission(msg["id"], params, cancelled)
        elif "id" in msg:
            await self.tunnel.send({"jsonrpc": "2.0", "id": msg["id"],
                                    "error": {"code": -32601, "message": "Method not found"}})
        else:
            self.term.line(f"[{short(method, 60)}] {short(params)}")
        return cancelled

    def show(self, update: Any) -> None:
        if not isinstance(update, dict):
            return
        content = update.get("content")
        if update.get("sessionUpdate") == "agent_message_chunk" and isinstance(content, dict) \
                and content.get("type") == "text":
            self.term.text(str(content.get("text", "")))
        else:
            self.term.line(f"[{short(update.get('sessionUpdate'), 40)}] {_summary(update)}")

    async def permission(self, rid: Any, params: dict[str, Any], cancelled: bool) -> bool:
        """Asks in the terminal (unless the turn is cancelled already, then `cancelled`) and answers.
        A Ctrl-C or end of file instead of an answer answers `cancelled` and cancels the turn."""
        options = params.get("options")
        answer: bool | None = None
        if not cancelled:
            tool = params.get("toolCall")
            call: dict[str, Any] = tool if isinstance(tool, dict) else {}
            labels = ", ".join(_option_label(o) for o in options or [] if isinstance(o, dict))
            self.term.line(f"[permission] {short(call.get('title', '?'), 120)} ({labels})")
            self.term.ask(QUESTION)
            answer, how = await self.read_answer()
            cancelled = how != "line"
        await self.tunnel.send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": choose(options, answer)}})
        return cancelled

    async def read_answer(self) -> tuple[bool | None, str]:
        """(yes?, how): from a line typed now, or from a pipe one typed ahead; (None, why) when none
        comes: end of file, Ctrl-C or SIGTERM, and then the turn is cancelled. At a terminal a line
        typed ahead is no answer (it stays the next prompt): only one typed after the question was
        shown counts. While it waits it awaits the event queue itself, so Ctrl-C and stdin are never
        starved: an update is shown and the question asked again, a gap or refusal reported, and
        any other event (another permission request, an answer) waits in `later` for the turn."""
        if self.held and not self.tty:
            line = self.held.popleft()
            self.typed(line, True)
            return _yes(line), "line"
        kind, value = ("eof", None) if self.eof else await self.events.get()
        while kind != "line":
            if kind in ("sigint", "term", "eof"):
                return await self.no_answer(kind)
            self.while_asking(kind, value)
            kind, value = await self.events.get()
        self.typed(str(value), False)
        return _yes(value), "line"

    def while_asking(self, kind: str, value: Any) -> None:
        """An event while a question is open: shown (then the question again) or kept for later."""
        if kind == "msg" and isinstance(value, dict) and value.get("method") == "session/update" \
                and "id" not in value:
            params = value.get("params")
            self.term.line("")
            self.show(params.get("update") if isinstance(params, dict) else None)
            self.term.ask(QUESTION)
        elif kind in ("gap", "bad"):
            self.term.line("")
            self.aside(kind, value)
            self.term.ask(QUESTION)
        else:
            self.later.append((kind, value))

    async def no_answer(self, kind: str) -> tuple[None, str]:
        self.term.line("[no answer: cancelled]")
        self.eof = self.eof or kind == "eof"
        if kind == "term":
            self.later.append((kind, None))    # the turn leaves after the answer
        await self.cancel()
        return None, kind

    def typed(self, line: str, ahead: bool) -> None:
        """Shows a line typed ahead (during a turn), or one from a stdin that is no terminal."""
        if ahead or self.echo:
            self.term.text(clean(line) + "\n")

    async def cancel(self) -> None:
        self.term.line("[cancelling]")
        await self.tunnel.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.acp}})

    async def turn(self, text: str) -> None:
        self.seq += 1
        params = {"sessionId": self.acp, "prompt": [{"type": "text", "text": text}]}
        msg = self.request("session/prompt", self.signer.prompt(params, self.args.machine, self.args.session,
                                                                self.start_nonce, self.seq))
        await self.tunnel.send(msg)
        cancelled = False
        while True:
            kind, value = await self.next_event()
            if kind == "term" or (kind == "sigint" and cancelled):
                raise Quit
            if kind == "sigint":
                cancelled = True
                await self.cancel()
            elif kind == "msg" and isinstance(value, dict) and value.get("id") == msg["id"] and "method" not in value:
                self.end_turn(value)
                return
            elif kind == "msg" and isinstance(value, dict) and "method" in value:
                cancelled = await self.from_agent(value, cancelled)
            else:
                self.aside(kind, value)

    def end_turn(self, answer: dict[str, Any]) -> None:
        self.failed("session/prompt", answer)
        self.term.line(f"[{short((answer.get('result') or {}).get('stopReason', '?'), 40)}]")

    async def read_line(self) -> str | None:
        """The next prompt: a line typed during the last turn, else one from stdin; None to leave."""
        if self.eof and not self.held:
            return None
        self.term.ask("> ")
        if self.held:
            line = self.held.popleft()
            self.typed(line, True)
            return line
        while True:
            kind, value = await self.next_event(poke=False)
            if kind == "line":
                self.typed(value, False)
                return str(value)
            if kind in ("sigint", "term", "eof"):
                return None
            if kind == "msg" and isinstance(value, dict) and "method" in value:
                await self.from_agent(value, cancelled=False)
            else:
                self.aside(kind, value)

    async def repl(self) -> None:
        while (line := await self.read_line()) is not None:
            if line.strip():
                await self.turn(line)


# -- the process ------------------------------------------------------------------------------

def _read_stdin(loop: asyncio.AbstractEventLoop, events: asyncio.Queue[Event]) -> None:
    """A daemon thread: stdin's lines into `events`, then "eof"."""
    try:
        for line in sys.stdin:
            loop.call_soon_threadsafe(events.put_nowait, ("line", line.rstrip("\n")))
        loop.call_soon_threadsafe(events.put_nowait, ("eof", None))
    except RuntimeError:
        pass   # the loop is closed: the client is leaving


async def _connect(url: str, on_reconnect: Callable[[], Awaitable[None]], creds: dict[str, str]) -> Any:
    """`creds`: `natsconf.credentials` (user and password, never in the URL or argv), or {}."""
    import nats  # from mcp's environment, as choirbus is
    return await nats.connect(url, name="acpx-client", max_reconnect_attempts=-1,
                              reconnect_time_wait=0.2, reconnected_cb=on_reconnect, **creds)


async def run(args: argparse.Namespace, creds: dict[str, str]) -> int:
    signer = Signer.load(Path(args.key), args.anchor)
    holder: list[ClientSession] = []

    async def again() -> None:
        if holder:
            await holder[0].tunnel.poke()

    nc = await _connect(args.nats, again, creds)
    cs = ClientSession(nc, args, signer, Terminal())
    holder.append(cs)
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, cs.events.put_nowait, ("sigint" if sig == signal.SIGINT else "term", None))
    threading.Thread(target=_read_stdin, args=(loop, cs.events), daemon=True).start()
    started = False
    try:
        await cs.tunnel.attach()
        started = await cs.start()
        if started:
            await cs.handshake()
            await cs.repl()
    except Quit:
        pass
    finally:
        if started:
            await cs.stop()
        await nc.drain()
    return cs.exit_code if started else 2


def keygen(args: argparse.Namespace) -> int:
    signer = Signer(args.anchor)
    signer.save(Path(args.key))
    fd = os.open(args.pin, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as pins:
        pins.write(signer.pin_line())
    print(f"key {args.key}; its pin for --signer-file appended to {args.pin} (signer {args.anchor})")
    return 0


def _session_id(text: str) -> str:
    if not SESSION_RE.fullmatch(text):
        raise argparse.ArgumentTypeError("8 to 64 of A-Z a-z 0-9 _ -")
    return text


def _abs_dir(text: str) -> str:
    return os.path.abspath(text)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m acpx.client", description="ACP over NATS client (#1473)")
    sub = p.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen", help="a test key and its pin line")
    k.add_argument("--key", required=True, help="the new private key's file (0600, never overwritten)")
    k.add_argument("--pin", required=True, help="the host's --signer-file; the pin line is appended")
    k.add_argument("--anchor", default="owner")
    r = sub.add_parser("run", help="start a session and talk to its agent")
    r.add_argument("--nats", required=True)
    r.add_argument("--machine", required=True)
    r.add_argument("--key", required=True)
    r.add_argument("--anchor", default="owner")
    r.add_argument("--template", required=True, help="fake, or claude where the host has it")
    r.add_argument("--cwd", required=True, type=_abs_dir, help="under the template's root on the host")
    r.add_argument("--session", type=_session_id, default=f"cli-{secrets.token_hex(6)}")
    natsconf.add_switches(r)
    return p


def main() -> None:
    p = parser()
    args = p.parse_args()
    if args.cmd == "keygen":
        sys.exit(keygen(args))
    try:
        creds = natsconf.credentials(args.nats_user, args.nats_password_file)
    except natsconf.PasswordFileError as exc:
        p.error(str(exc))
    sys.exit(asyncio.run(run(args, creds)))


if __name__ == "__main__":
    main()
