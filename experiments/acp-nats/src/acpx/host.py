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

Per client message: dedupe by (epoch, seq), reassemble, `Gate.allowed`, for a prompt
`signed.verify_prompt` (which spends its nonce `open`), then `Gate.rewrite` last, then the
agent's stdin. Per agent message: `Gate.allowed`, `Gate.rewrite` (which marks a prompt's nonce
answered when its response passes), then frames to `.out`. Nonces left open by an earlier run
are listed in the next start's reply as `unfinished`; a prompt that spends one again gets
-32011 `nonce-unfinished` (both in `signed` and `nonces`).

The agent runs from a fixed template in its own process group, which the host ends on stop,
on its own exit and on error; the agent itself ends at end of file on stdin, so also when the
host is killed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import signal
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from choirbus.signedobj import SignedObjectError, unb64u

from . import signed
from .frames import (CLIENT_TO_HOST_MAX, EPOCH, HOST_TO_CLIENT_MAX, INCOMPLETE_SEC, PART_MAX,
                     Dedupe, Frame, FrameError, Outgoing, Reassembler)
from .methods import Gate
from .nonces import NonceStore
from .resume import BUFFER_MAX, GAP, STALL_SEC, OutBuffer, gap_header

log = logging.getLogger("acpx.host")

TEMPLATES: dict[str, list[str]] = {
    "fake": [sys.executable, "-I", str(Path(__file__).with_name("fake_agent.py"))],
}
MACHINE_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
#: how much of the agent's output the pipe reader takes ahead (it pauses at twice this)
READ_AHEAD = 64 * 1024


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
    out: Outgoing
    buf: OutBuffer
    inbound: Reassembler
    seen: Dedupe = field(default_factory=Dedupe)
    state: str = "running"
    lines_read: int = 0
    refused: int = 0
    cancel_sent: bool = False
    tasks: list[asyncio.Task[None]] = field(default_factory=list)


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
        obj = json.loads(unb64u(json.loads(envelope)["object"]))
    except (TypeError, ValueError, KeyError, SignedObjectError):
        return None
    session = obj.get("session") if isinstance(obj, dict) else None
    return session if isinstance(session, str) else None


async def end_process(proc: asyncio.subprocess.Process, grace: float = 2.0) -> None:
    """Ends the agent's process group: end of file, SIGTERM, then SIGKILL."""
    if proc.stdin and not proc.stdin.is_closing():
        proc.stdin.close()
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(proc.wait(), grace)
            return
        except TimeoutError:
            continue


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
        try:
            req = json.loads(msg.data)
        except ValueError:
            req = None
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
        s = Session(name, ctx, Gate(ctx), proc, Outgoing(self.epoch),
                    OutBuffer(o.buffer_limit, o.stall_after, o.clock),
                    Reassembler(CLIENT_TO_HOST_MAX, 1, o.incomplete_sec, o.clock))
        self.sessions[name] = s
        s.tasks = [asyncio.create_task(self._read_agent(s)), asyncio.create_task(self._watch(s))]
        return {**reply, "session": name, "epoch": self.epoch, "pid": proc.pid}

    async def stop_session(self, name: str) -> None:
        s = self.sessions.pop(name)
        s.state = "ended"
        for task in s.tasks:
            task.cancel()
        await end_process(s.proc)

    # -- agent -> client -----------------------------------------------------------------

    async def _read_agent(self, s: Session) -> None:
        try:
            async for line in _lines(s.proc.stdout, HOST_TO_CLIENT_MAX):  # type: ignore[arg-type]
                s.lines_read += 1
                await self._from_agent(s, line)
        except FrameError as e:
            log.warning("session %s: agent output refused: %s; ending it", s.name, e.rule)
            await end_process(s.proc)
        finally:
            s.state = "ended"

    async def _from_agent(self, s: Session, line: bytes) -> None:
        try:
            msg = json.loads(line)
        except ValueError:
            log.info("session %s: agent line is no JSON", s.name)
            return
        verdict = s.gate.allowed("agent", msg)
        if not verdict.ok:
            log.info("session %s: agent message refused: %s", s.name, verdict.rule)
            if verdict.reply:
                await self._to_agent(s, verdict.reply)
            return
        try:
            await self._emit(s, s.gate.rewrite("agent", msg))
        except FrameError as e:
            log.warning("session %s: agent message dropped: %s", s.name, e.rule)

    async def _emit(self, s: Session, msg: dict[str, Any]) -> None:
        payload = json.dumps(msg, separators=(",", ":")).encode()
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
                    await self._to_agent(s, {"jsonrpc": "2.0", "method": "session/cancel",
                                             "params": {"sessionId": acp}})
            elif s.state == "stalled" and not s.buf.stalled:
                s.state = "running"

    # -- client -> agent -----------------------------------------------------------------

    def _session(self, subject: str) -> Session | None:
        s = self.sessions.get(subject.split(".")[2])
        return s if s and s.state != "ended" else None

    async def _on_ack(self, msg: Any) -> None:
        s = self._session(msg.subject)
        try:
            req = json.loads(msg.data)
        except ValueError:
            return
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
        s = self._session(msg.subject)
        if s is None:
            return
        try:
            frame = Frame.parse(msg.headers, msg.data)
            payload = s.inbound.add(frame) if s.seen.fresh(frame) else None
        except FrameError as e:
            s.refused += 1
            log.info("session %s: frame refused: %s", s.name, e.rule)
            return
        if payload is not None:
            await self._from_client(s, payload)

    async def _from_client(self, s: Session, payload: bytes) -> None:
        try:
            msg = json.loads(payload)
        except ValueError:
            s.refused += 1
            return
        verdict = s.gate.allowed("client", msg)
        if verdict.ok and msg.get("method") == "session/prompt":
            verdict = signed.verify_prompt(msg, s.ctx)
        if not verdict.ok:
            log.info("session %s: client message refused: %s", s.name, verdict.rule)
            if verdict.reply:
                await self._emit(s, verdict.reply)
            return
        await self._to_agent(s, s.gate.rewrite("client", msg))

    async def _to_agent(self, s: Session, msg: dict[str, Any]) -> None:
        stdin = s.proc.stdin
        if stdin is None or stdin.is_closing():
            return
        try:
            stdin.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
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
