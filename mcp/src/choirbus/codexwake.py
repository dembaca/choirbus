"""Codex's local idle wake (RT-6.2). The MCP server owns the listener, so it
cannot outlive the session and no model turn is needed to wait for the bus.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, NamedTuple, Protocol
from uuid import UUID

from websockets.asyncio.client import unix_connect
from websockets.exceptions import WebSocketException

from . import life

log = logging.getLogger(__name__)


class WakeEvent(NamedTuple):
    kind: str
    post_id: str
    queued_at: float


WakeCheck = Callable[[], Awaitable[Sequence[WakeEvent]]]
WakeAvailable = Callable[[], Collection[WakeEvent]]
Turn = Literal["prompt", "stop", "interrupt"]
RPC_SEC = 3
NOTICE = ("Choirbus has an update for this session. Call wait_for_events(timeout_sec=1) "
          "and handle events under the Choirbus skill's trust and approval rules. "
          "Collect any more_pending batches. If nothing needs a reply, end silently.")


def thread_id(session_id: str, metadata: Any) -> str:
    """Require both the hook input and Codex's request metadata. Never match by cwd."""
    if not isinstance(metadata, Mapping) or metadata.get("threadId") != session_id:
        return ""
    try:
        return session_id if str(UUID(session_id)) == session_id else ""
    except ValueError:
        return ""


def _socket_path() -> Path:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    if not home.is_absolute():
        raise OSError("Codex home must be absolute")
    # Codex publishes a symlink to its protected socket on Unix.
    endpoint = home / "app-server-control" / "app-server-control.sock"
    try:
        path = endpoint.resolve(strict=True)
    except RuntimeError as exc:  # pathlib before 3.13 reports a symlink loop this way
        raise OSError("cannot resolve Codex socket") from exc
    info, directory = path.stat(), path.parent.stat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("no same-user local Codex app-server socket")
    if directory.st_uid != info.st_uid or directory.st_mode & 0o077:
        raise OSError("Codex socket directory is not private")
    return path


class Socket(Protocol):
    async def send(self, message: str) -> None: ...

    async def recv(self) -> str | bytes: ...


class AppServer:
    def __init__(self, socket: Socket, thread: str) -> None:
        self.socket = socket
        self.thread = thread
        self.sequence = 0

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self.sequence += 1
        async with asyncio.timeout(RPC_SEC):
            await self.socket.send(json.dumps({"id": self.sequence, "method": method, "params": params}))
            while True:
                reply = json.loads(await self.socket.recv())
                if reply.get("id") == self.sequence:
                    result = reply.get("result")
                    if not isinstance(result, dict):
                        raise OSError(f"Codex declined {method}")
                    return result

    async def initialize(self) -> None:
        await self.request("initialize", {"clientInfo": {"name": "choirbus", "version": "1"}})
        await self.socket.send(json.dumps({"method": "initialized"}))

    async def read_thread(self) -> dict[str, Any]:
        reply = await self.request("thread/read", {"threadId": self.thread})
        thread = reply["thread"]
        return thread if thread["id"] == self.thread else {}

    async def set_name(self, name: str) -> None:
        await self.request("thread/name/set", {"threadId": self.thread, "name": name})

    async def wake(self) -> None:
        await self.request("turn/start", {"threadId": self.thread, "input": [], "toolOutput": {
            "name": "choirbus_inbox", "output": NOTICE,
        }})


class Listener:
    def __init__(self, joined_name: Callable[[], str] = str, available: WakeAvailable = tuple) -> None:
        self.thread = ""
        self._joined_name = joined_name
        self._named = False
        self._available = available
        self.task: asyncio.Task[None] | None = None
        self.paused = False
        self.state = "waiting for a trusted Codex Stop hook"
        self.noticed: set[WakeEvent] = set()

    def cancel(self) -> asyncio.Task[None] | None:
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
        return task

    def drained(self) -> None:
        self.noticed.clear()

    def delivered(self, events: Collection[WakeEvent]) -> None:
        if self.noticed.intersection(events):
            log.info("Codex wait_for_events delivered %s", _summary(events))
            self.noticed.difference_update(events)

    def bind(self, thread: str) -> bool:
        if not thread or self.thread not in ("", thread):
            return False
        self.thread = thread
        return True

    def turn(self, event: Turn, check: WakeCheck) -> None:
        thread = self.thread
        if event == "stop":
            if not self.paused and (self.task is None or self.task.done()):
                self.task = asyncio.create_task(self._run(thread, check))
            return
        self.cancel()
        self.paused = event == "interrupt"
        self.state = "paused after interrupt" if self.paused else "waiting for the turn to finish"

    async def _run(self, thread: str, check: WakeCheck) -> None:
        try:
            async with unix_connect(_socket_path(), open_timeout=RPC_SEC, close_timeout=1) as socket:
                app = AppServer(socket, thread)
                await app.initialize()
                await self._listen(app, check)
        except (OSError, TimeoutError, WebSocketException, AttributeError, KeyError, TypeError, ValueError) as exc:
            self.state = "local Codex app server unavailable; checking by polling"
            log.debug("Codex wake unavailable: %s", type(exc).__name__)

    async def _inspect(self, app: AppServer) -> str:
        thread = await app.read_thread()
        if not thread:
            return ""
        status = str(thread["status"]["type"])
        if status in ("active", "idle") and not self._named and (alias := self._joined_name()):
            title = thread.get("name") or ""
            prefix = f"{alias} · "
            if title != alias and not title.startswith(prefix):
                try:
                    await app.set_name(prefix + title if title else alias)
                except (OSError, TimeoutError, WebSocketException) as exc:
                    log.debug("Codex thread name unavailable: %s", type(exc).__name__)
                    return status
            self._named = True
        return status

    async def _listen(self, app: AppServer, check: WakeCheck) -> None:
        # Stop runs before the turn ends, so the first read may still report active.
        status = await self._inspect(app)
        while status in ("active", "idle"):
            self.state = "listening"
            life.sign()
            pending = await check()
            status = await self._inspect(app)
            if not pending:
                continue
            available = self._available()
            fresh = [event for event in pending if event in available and event not in self.noticed]
            if status == "idle" and fresh:
                # Set this before sending: on a lost reply we cannot tell if Codex started.
                self.noticed.update(fresh)
                log.info("Codex turn/start for %s", _summary(fresh))
                await app.wake()
                life.pushed()
                self.state = "inbox notice sent"
                return
            if status == "active":
                await asyncio.sleep(5)
        self.state = "Codex thread is not open for idle wake; checking by polling"


def _summary(events: Collection[WakeEvent]) -> list[tuple[str, str]]:
    return [(event.post_id, event.kind) for event in events]
