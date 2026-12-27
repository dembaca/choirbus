"""The host process of the #1473 experiment: ACP agents on this machine, reached over NATS.

Subjects (private nats-server only):
  acpx.ctl.<machine>              request/reply: {"op": "start"|"stop"|"ping", ...}
  acpx.<machine>.<session>.in     client -> host frames
  acpx.<machine>.<session>.out    host -> client frames (and gap notices)
  acpx.<machine>.<session>.ack    client -> host: {"ack": n} or {"resend": n}

A start's request is {"op": "start", "session": <id>, "envelope": <signed acp-start>}; the
session id has the form `SESSION_RE`, `[A-Za-z0-9_-]{8,64}`, a NATS subject token. The outer
`session` only routes: it must equal the `session` signed in the envelope (else
`session-mismatch`, nothing spent, nothing started), and only the signed value is used.

Per client message: dedupe by (epoch, seq), reassemble, parse strictly (`parse`: UTF-8 only,
decoded before anything else and handed to `json` as `str`; at most `DEPTH_MAX` levels of
nesting, counted in one linear pass that stops past the limit; no NaN or Infinity, no float that
overflows), `Gate.allowed`, for a prompt `signed.verify_prompt` (which spends its nonce `open`),
then `Gate.rewrite` last, then the agent's stdin. A message that does not parse gets -32700
`not-utf8` or `parse-error`, or -32600 `too-deep`, when its top level still shows a request with
an id (read for that answer only, a UTF-16 or UTF-32 one in its own encoding); anything else that
fails is dropped.
Per agent message: the same parse, `Gate.allowed`, `Gate.rewrite` (which marks a prompt's nonce
answered when its response passes), then frames to `.out`. Everything forwarded is serialised
with `allow_nan=False`. Nonces left open by an earlier run are listed in the next start's reply
as `unfinished`; a prompt that spends one again gets -32011 `nonce-unfinished` (both in
`signed` and `nonces`).

Two writers per session, and nothing else writes:
- `.out` has one writer task, which takes whole messages from the session's queue and alone
  numbers them, so seqs go up in order and a message's parts are contiguous. The agent's
  reader hands it one message and waits until all its parts are in the buffer (backpressure:
  a full buffer stops the reading of the agent); the host's own replies to the client are
  queued without waiting (at most `REPLY_BACKLOG_MAX` bytes, beyond that dropped and logged).
- the agent's stdin has one writer task, fed by a queue of at most `TO_AGENT_MAX` bytes. A
  client message that finds it full is refused -32012 `agent-busy` before the gate looks at it.
The `.in` callback awaits neither buffer space nor `drain()` and never raises: a session whose
client does not acknowledge, or whose agent does not read, holds up no other session.

The agent runs from a fixed template in its own process group, which the host ends on stop,
on its own exit and on error, by the group id recorded at spawn even when the group's leader has
exited already; the agent itself ends at end of file on stdin, so also when the host is killed.
The group is ended once (`Host._end_group`): when the agent exits by itself, at once (SIGTERM, a
grace, SIGKILL); at the end of its output the session is closed (`ended`, its tasks cancelled).
Then `Session.pgid` is None, and no later stop, close or start signals that id, which the system
may by then have given to someone else.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import re
import signal
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from choirbus.signedobj import SignedObjectError, unb64u

from . import signed
from .frames import (CLIENT_TO_HOST_MAX, EPOCH, HOST_TO_CLIENT_MAX, INCOMPLETE_SEC, MIB, PART_MAX,
                     Dedupe, Frame, FrameError, Outgoing, Reassembler)
from .methods import Gate, error_reply, id_key
from .nonces import NonceStore
from .resume import BUFFER_MAX, GAP, STALL_SEC, OutBuffer, gap_header

log = logging.getLogger("acpx.host")

TEMPLATES: dict[str, list[str]] = {
    "fake": [sys.executable, "-I", str(Path(__file__).with_name("fake_agent.py"))],
}
MACHINE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: how much of the agent's output the pipe reader takes ahead (it pauses at twice this)
READ_AHEAD = 64 * 1024
#: how deep a message may nest (objects and arrays); deeper is refused before it is parsed
DEPTH_MAX = 64
#: what may wait for the agent's stdin, per session; beyond it a client message is refused
TO_AGENT_MAX = 4 * MIB
#: the host's own replies that may wait for the `.out` writer, per session; beyond it dropped
REPLY_BACKLOG_MAX = 1 * MIB
PARSE_ERROR, INVALID_REQUEST, AGENT_BUSY = -32700, -32600, -32012


@dataclass
class Options:
    buffer_limit: int = BUFFER_MAX
    stall_after: float = STALL_SEC
    watch_every: float = 1.0
    incomplete_sec: float = INCOMPLETE_SEC
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time


@dataclass
class Session:
    name: str
    ctx: signed.SessionContext
    gate: Gate
    proc: asyncio.subprocess.Process
    #: the agent's process group, recorded at spawn; None once `Host._end_group` has ended it
    pgid: int | None
    out: Outgoing
    buf: OutBuffer
    inbound: Reassembler
    seen: Dedupe = field(default_factory=Dedupe)
    state: str = "running"
    lines_read: int = 0
    refused: int = 0
    cancel_sent: bool = False
    tasks: list[asyncio.Task[None]] = field(default_factory=list)
    #: whole messages for `.out`: (payload, a future the agent's reader waits on, or None for a reply)
    outq: asyncio.Queue[tuple[bytes, asyncio.Future[None] | None]] = field(default_factory=asyncio.Queue)
    reply_bytes: int = 0
    #: lines for the agent's stdin
    agentq: asyncio.Queue[bytes] = field(default_factory=asyncio.Queue)
    agent_bytes: int = 0
    #: the one ending of the process group (`Host._end_group`), which every later caller awaits
    ending: asyncio.Future[None] | None = None


# -- strict JSON ------------------------------------------------------------------------------

def _brackets(text: str) -> Iterator[tuple[int, str]]:
    """(index, char) of every `[ ] { }` outside a string, in one pass over `text`: a state machine
    of in-string and escape, no regex, so no input makes it go back over what it has read."""
    in_string = escaped = False
    for i, c in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif c == "\\":
                escaped = True
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
        elif c in "[]{}":
            yield i, c


def _too_deep(text: str, limit: int = DEPTH_MAX) -> bool:
    """Nests deeper than `limit`? Counts brackets outside strings, without parsing; stops at the
    first bracket past `limit`."""
    depth = 0
    for _, c in _brackets(text):
        if c in "[{":
            depth += 1
            if depth > limit:
                return True
        else:
            depth -= 1
    return False


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("a number out of range")
    return value


def loads(text: str) -> Any:
    """JSON without NaN, Infinity, -Infinity and floats that overflow (1e400). Takes `str` only:
    given bytes, `json.loads` would guess UTF-16 or UTF-32 by itself."""
    return json.loads(text, parse_constant=_no_constant, parse_float=_finite)


def dumps(msg: Any) -> bytes:
    """Compact JSON; ValueError for a value JSON has no form for."""
    return json.dumps(msg, separators=(",", ":"), allow_nan=False).encode()


def parse(payload: bytes) -> tuple[Any, str]:
    """(message, "") or (None, rule): `not-utf8` for bytes that are not strict UTF-8 (UTF-16 and
    UTF-32 included), `too-deep` past DEPTH_MAX, `parse-error` for anything not strict JSON.
    Linear in the payload's size; never raises."""
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None, "not-utf8"
    if _too_deep(text):
        return None, "too-deep"
    try:
        return loads(text), ""
    except (ValueError, RecursionError):
        return None, "parse-error"


def _shallow(text: str) -> str:
    """`text` with every array or object inside the top-level one replaced by null: the top
    level's names and scalar values, however deep or broken what is under them."""
    out, depth, keep = [], 0, 0
    for i, c in _brackets(text):
        if c in "[{":
            depth += 1
            if depth == 2:
                out.append(text[keep:i])
        else:
            if depth == 2:
                out.append("null")
                keep = i + 1
            depth -= 1
    out.append(text[keep:] if depth < 2 else "")
    return "".join(out)


def _request_id(payload: bytes) -> Any:
    """The id of a message that did not parse, when its top level still reads as a request (a
    `method` string and an int or string `id`); None otherwise, and then nobody is answered.
    Only to answer: bytes that are not UTF-8 are read here in the encoding `json` detects (UTF-16
    or UTF-32), undecodable bytes replaced, and nothing read here is ever forwarded."""
    try:
        text = payload.decode(json.detect_encoding(payload), errors="replace")
        head = loads(_shallow(text))
    except (ValueError, RecursionError):
        return None
    if isinstance(head, dict) and isinstance(head.get("method"), str) and id_key(head.get("id")) is not None:
        return head["id"]
    return None


def _is_request(msg: Any) -> bool:
    return isinstance(msg, dict) and isinstance(msg.get("method"), str) and id_key(msg.get("id")) is not None


async def _lines(stream: asyncio.StreamReader, limit: int) -> AsyncIterator[bytes]:
    """Lines of at most `limit` bytes; reads only as far as its consumer takes them."""
    buf = bytearray()
    while chunk := await stream.read(PART_MAX):
        buf += chunk
        while (i := buf.find(b"\n")) >= 0:
            line = bytes(buf[:i])
            del buf[:i + 1]
            yield line
        if len(buf) > limit:
            raise FrameError("message-too-large")


def _signed_session(envelope: Any) -> str | None:
    """The `session` the envelope's object names, read before it is verified (verify_start then
    binds it), or None when the envelope does not decode that far."""
    try:
        obj = json.loads(unb64u(json.loads(envelope)["object"]).decode("utf-8"))
    except (TypeError, ValueError, KeyError, RecursionError, SignedObjectError):
        return None
    session = obj.get("session") if isinstance(obj, dict) else None
    return session if isinstance(session, str) else None


def _signal_group(pgid: int, sig: int) -> None:
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        pass                     # the whole group is gone
    except PermissionError:
        log.warning("process group %d: no right to signal it", pgid)


def group_alive(pgid: int) -> bool:
    """Does the group have a member left? Asked by its id, not by a process listing."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True              # someone is in it; the caller's grace bounds the wait
    return True


async def _group_ended(proc: asyncio.subprocess.Process, pgid: int, grace: float) -> bool:
    """The leader reaped and the group empty within `grace` seconds?"""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + grace
    try:
        await asyncio.wait_for(proc.wait(), grace)
    except TimeoutError:
        return False
    while group_alive(pgid):
        if loop.time() >= deadline:
            return False
        await asyncio.sleep(0.02)
    return True


async def end_process(proc: asyncio.subprocess.Process, grace: float = 2.0,
                      pgid: int | None = None) -> None:
    """Ends the agent's process group: end of file, SIGTERM, then SIGKILL, each to the whole group
    (`pgid`, recorded at spawn; by default the leader's pid, as `start_new_session` makes it), also
    when the leader has exited already: a child it left behind still gets the signal."""
    group = proc.pid if pgid is None else pgid
    if proc.stdin and not proc.stdin.is_closing():
        proc.stdin.close()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        _signal_group(group, sig)
        if await _group_ended(proc, group, grace):
            return
    log.warning("process group %d: still there after SIGKILL", group)


class Host:
    """`roots`: template -> the directory a start's cwd must lie in; `signers`: the pins of
    `--signer-file` (`signed.load_signers`)."""

    def __init__(self, nc: Any, machine: str, nonces: NonceStore, roots: Mapping[str, str],
                 signers: Mapping[str, tuple[bytes, ...]], opts: Options | None = None) -> None:
        if not MACHINE_RE.fullmatch(machine):
            raise ValueError("machine name")
        self.nc, self.machine, self.nonces = nc, machine, nonces
        self.roots = {t: r for t, r in roots.items() if t in TEMPLATES}
        self.signers = signers
        self.opts = opts or Options()
        self.epoch = time.time_ns()
        self.sessions: dict[str, Session] = {}
        self.subs: list[Any] = []

    async def start(self) -> None:
        base = f"acpx.{self.machine}"
        self.subs = [await self.nc.subscribe(f"acpx.ctl.{self.machine}", cb=self._on_ctl),
                     await self.nc.subscribe(f"{base}.*.in", cb=self._on_in),
                     await self.nc.subscribe(f"{base}.*.ack", cb=self._on_ack)]
        await self.nc.flush()        # the server knows the subscriptions before "ready" goes out

    async def close(self) -> None:
        for name in list(self.sessions):
            await self.stop_session(name)
        for sub in self.subs:
            try:
                await sub.unsubscribe()
            except Exception:  # noqa: BLE001 - the connection may be gone already
                pass

    # -- control -------------------------------------------------------------------------

    async def _on_ctl(self, msg: Any) -> None:
        req, _ = parse(msg.data)
        op = req.get("op") if isinstance(req, dict) else None
        handler = {"start": self._start, "stop": self._stop, "ping": self._ping}.get(op or "")
        reply = await handler(req) if handler else {"ok": False, "rule": "unknown-op"}
        await msg.respond(json.dumps(reply).encode())

    async def _ping(self, req: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "epoch": self.epoch,
                "sessions": {n: s.state for n, s in self.sessions.items()}}

    async def _stop(self, req: dict[str, Any]) -> dict[str, Any]:
        name = req.get("session")
        if name not in self.sessions:
            return {"ok": False, "rule": "no-session"}
        await self.stop_session(name)
        return {"ok": True}

    async def _start(self, req: dict[str, Any]) -> dict[str, Any]:
        outer, name = req.get("session"), _signed_session(req.get("envelope"))
        if name is not None and name != outer:
            log.info("start refused: session-mismatch")
            return {"ok": False, "error": "refused", "rule": "session-mismatch"}
        name = outer if name is None else name   # undecodable: verify_start refuses it
        if not isinstance(name, str) or not signed.SESSION_RE.fullmatch(name):
            return {"ok": False, "error": "refused", "rule": "bad-session"}
        if name in self.sessions and self.sessions[name].state != "ended":
            return {"ok": False, "error": "refused", "rule": "session-running"}
        if name in self.sessions:
            await self.stop_session(name)   # its agent ended: a new start may follow
        ctx = signed.SessionContext(self.machine, name, self.roots, self.signers, self.nonces,
                                    clock=self.opts.wall)
        reply = signed.verify_start(req.get("envelope"), ctx)
        if not reply.get("ok"):
            log.info("start refused: %s", reply.get("rule"))
            return reply
        try:
            proc = await asyncio.create_subprocess_exec(
                *TEMPLATES[str(ctx.template)], stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                cwd=ctx.cwd, start_new_session=True, limit=READ_AHEAD)
        except OSError:
            log.warning("start: the agent did not start")
            return {"ok": False, "error": "refused", "rule": "spawn-failed"}
        o = self.opts
        s = Session(name, ctx, Gate(ctx), proc, proc.pid, Outgoing(self.epoch),
                    OutBuffer(o.buffer_limit, o.stall_after, o.clock),
                    Reassembler(CLIENT_TO_HOST_MAX, 1, o.incomplete_sec, o.clock))
        self.sessions[name] = s
        s.tasks = [asyncio.create_task(c) for c in (self._read_agent(s), self._await_exit(s), self._watch(s),
                                                    self._write_out(s), self._write_agent(s))]
        return {**reply, "session": name, "epoch": self.epoch, "pid": proc.pid}

    async def stop_session(self, name: str) -> None:
        s = self.sessions.pop(name)
        s.state = "ended"
        for task in s.tasks:
            task.cancel()
        await self._end_group(s)

    async def _end_group(self, s: Session) -> None:
        """Ends the agent's process group once (`end_process`), then forgets its id: the first
        caller signals, every later one (stop, close, a new start, the agent's own exit) waits for
        that ending and signals nothing, so a pgid the system has given out again is never hit."""
        if s.ending is None:
            s.ending = asyncio.ensure_future(self._reap(s))
        await asyncio.shield(s.ending)

    async def _reap(self, s: Session) -> None:
        if s.pgid is not None:
            await end_process(s.proc, pgid=s.pgid)
        s.pgid = None

    async def _await_exit(self, s: Session) -> None:
        """The agent exited by itself: its group is ended at once, while its id is still the
        agent's; what it wrote before is still read to the end of its output."""
        await s.proc.wait()
        log.info("session %s: the agent exited; ending its process group", s.name)
        await self._end_group(s)

    # -- agent -> client -----------------------------------------------------------------

    async def _read_agent(self, s: Session) -> None:
        """Reads the agent to the end of its output; then (or when its output is refused) ends its
        group and closes the session: state `ended`, its other tasks cancelled. A stop that is
        cancelling this task does that itself."""
        try:
            async for line in _lines(s.proc.stdout, HOST_TO_CLIENT_MAX):  # type: ignore[arg-type]
                s.lines_read += 1
                await self._from_agent(s, line)
            log.info("session %s: the agent's output ended", s.name)
        except FrameError as e:
            log.warning("session %s: agent output refused: %s; ending it", s.name, e.rule)
        s.state = "ended"
        await self._end_group(s)
        for task in s.tasks:
            if task is not asyncio.current_task():
                task.cancel()

    async def _from_agent(self, s: Session, line: bytes) -> None:
        """One agent message to the `.out` writer; returns once all its parts are buffered."""
        msg, rule = parse(line)
        if rule:
            log.info("session %s: agent line refused: %s", s.name, rule)
            return
        verdict = s.gate.allowed("agent", msg)
        if not verdict.ok:
            log.info("session %s: agent message refused: %s", s.name, verdict.rule)
            if verdict.reply:
                self._to_agent(s, verdict.reply)
            return
        try:
            payload = dumps(s.gate.rewrite("agent", msg))
        except ValueError:
            log.warning("session %s: agent message dropped: no JSON form", s.name)
            return
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        s.outq.put_nowait((payload, done))
        await done

    def _reply(self, s: Session, msg: dict[str, Any]) -> None:
        """The host's own answer to the client, queued for the `.out` writer; never waits."""
        try:
            payload = dumps(msg)
        except ValueError:
            log.warning("session %s: reply dropped: no JSON form", s.name)
            return
        if s.reply_bytes and s.reply_bytes + len(payload) > REPLY_BACKLOG_MAX:
            log.warning("session %s: reply dropped: reply-backlog", s.name)
            return
        s.reply_bytes += len(payload)
        s.outq.put_nowait((payload, None))

    async def _write_out(self, s: Session) -> None:
        """The session's only writer to `.out`: numbers each message as it takes it."""
        while True:
            payload, done = await s.outq.get()
            if done is None:
                s.reply_bytes -= len(payload)
            try:
                await self._emit(s, payload)
            except FrameError as e:
                log.warning("session %s: message to the client dropped: %s", s.name, e.rule)
            finally:
                if done is not None and not done.done():
                    done.set_result(None)

    async def _emit(self, s: Session, payload: bytes) -> None:
        for frame in s.out.split(payload):
            await s.buf.put(frame)
            await self._publish(s.name, frame.data, frame.headers())

    async def _publish(self, name: str, data: bytes, headers: dict[str, str]) -> None:
        try:
            await self.nc.publish(f"acpx.{self.machine}.{name}.out", data, headers=headers)
        except Exception as e:  # noqa: BLE001 - the frame stays buffered for a resend
            log.info("session %s: publish failed (%s); kept for a resend", name, type(e).__name__)

    async def _watch(self, s: Session) -> None:
        while True:
            await asyncio.sleep(self.opts.watch_every)
            s.inbound.expire()
            if s.buf.overdue():
                log.warning("session %s: no ack for %.0f s: stalled", s.name, s.buf.stall_after)
                s.buf.stall()
                s.state = "stalled"
                s.cancel_sent = True
                for acp in sorted(s.ctx.acp_sessions):
                    self._to_agent(s, {"jsonrpc": "2.0", "method": "session/cancel",
                                       "params": {"sessionId": acp}})
            elif s.state == "stalled" and not s.buf.stalled:
                s.state = "running"

    # -- client -> agent -----------------------------------------------------------------

    def _session(self, subject: str) -> Session | None:
        s = self.sessions.get(subject.split(".")[2])
        return s if s and s.state != "ended" else None

    async def _on_ack(self, msg: Any) -> None:
        s = self._session(msg.subject)
        req, _ = parse(msg.data)
        if s is None or not isinstance(req, dict):
            return
        n = req.get("ack", req.get("resend"))
        if not isinstance(n, int) or isinstance(n, bool):
            return
        if "ack" in req:
            s.buf.ack(n)
            return
        gap, frames = s.buf.since(n)
        if gap:
            await self._publish(s.name, b"", {EPOCH: str(self.epoch), GAP: gap_header(*gap)})
        for frame in frames:
            await self._publish(s.name, frame.data, frame.headers())

    async def _on_in(self, msg: Any) -> None:
        """Awaits nothing and raises nothing: whatever one session's client or agent does, the
        next frame of any session is handled at once."""
        s = self._session(msg.subject)
        if s is None:
            return
        try:
            frame = Frame.parse(msg.headers, msg.data)
            payload = s.inbound.add(frame) if s.seen.fresh(frame) else None
            if payload is not None:
                self._from_client(s, payload)
        except FrameError as e:
            s.refused += 1
            log.info("session %s: frame refused: %s", s.name, e.rule)
        except Exception as e:  # noqa: BLE001 - one bad message must not end the subscription
            s.refused += 1
            log.warning("session %s: client message dropped: %s", s.name, type(e).__name__)

    def _refuse_unparsed(self, s: Session, payload: bytes, rule: str) -> None:
        s.refused += 1
        log.info("session %s: client message refused: %s", s.name, rule)
        rid = _request_id(payload)
        if rid is None:
            return
        code, text = (INVALID_REQUEST, "Invalid Request") if rule == "too-deep" else (PARSE_ERROR, "Parse error")
        self._reply(s, error_reply(rid, code, text, rule))

    def _from_client(self, s: Session, payload: bytes) -> None:
        msg, rule = parse(payload)
        if rule:
            self._refuse_unparsed(s, payload, rule)
            return
        if s.agent_bytes >= TO_AGENT_MAX:       # before the gate: no id taken, no nonce spent
            log.info("session %s: client message refused: agent-busy", s.name)
            if _is_request(msg):
                self._reply(s, error_reply(msg["id"], AGENT_BUSY, "Agent not reading", "agent-busy"))
            return
        verdict = s.gate.allowed("client", msg)
        if verdict.ok and msg.get("method") == "session/prompt":
            verdict = signed.verify_prompt(msg, s.ctx)
        if not verdict.ok:
            log.info("session %s: client message refused: %s", s.name, verdict.rule)
            if verdict.reply:
                self._reply(s, verdict.reply)
            return
        if not self._to_agent(s, s.gate.rewrite("client", msg)) and _is_request(msg):
            self._reply(s, error_reply(msg["id"], INVALID_REQUEST, "Invalid Request", "unforwardable"))

    def _to_agent(self, s: Session, msg: dict[str, Any]) -> bool:
        """Queues `msg` for the agent's stdin; False when it has no JSON form or the queue is full."""
        try:
            line = dumps(msg) + b"\n"
        except ValueError:
            log.warning("session %s: message to the agent dropped: no JSON form", s.name)
            return False
        if s.agent_bytes >= TO_AGENT_MAX:
            log.warning("session %s: message to the agent dropped: agent-busy", s.name)
            return False
        s.agent_bytes += len(line)
        s.agentq.put_nowait(line)
        return True

    async def _write_agent(self, s: Session) -> None:
        """The session's only writer to the agent's stdin; only this task waits on `drain()`."""
        while True:
            line = await s.agentq.get()
            s.agent_bytes -= len(line)
            stdin = s.proc.stdin
            if stdin is None or stdin.is_closing():
                continue
            try:
                stdin.write(line)
                await stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                log.info("session %s: agent's stdin is closed", s.name)


async def _serve(args: argparse.Namespace) -> None:
    import nats  # from mcp's environment, as choirbus is

    signers = signed.load_signers(args.signer_file)   # refused before anything starts
    nc = await nats.connect(args.nats, name="acpx-host", max_reconnect_attempts=-1,
                            reconnect_time_wait=0.2)
    host = Host(nc, args.machine, NonceStore(args.state_dir), {"fake": args.fake_root}, signers)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await host.start()
        print("ready", host.epoch, flush=True)
        await stop.wait()
    finally:
        await host.close()
        await nc.drain()


def parser() -> argparse.ArgumentParser:
    """The host's only switches. None of them, and no environment variable, lifts the nonce
    store's boot fence: only the clock, past the end the `acp_nonces` file in --state-dir records."""
    p = argparse.ArgumentParser(description="ACP over NATS host (experiment #1473)")
    p.add_argument("--nats", required=True)
    p.add_argument("--machine", required=True)
    p.add_argument("--state-dir", required=True, help="the used nonces' directory")
    p.add_argument("--signer-file", required=True)
    p.add_argument("--fake-root", required=True, help="where a start of `fake` may set its cwd")
    return p


def main() -> None:
    args = parser().parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    asyncio.run(_serve(args))


if __name__ == "__main__":
    main()
