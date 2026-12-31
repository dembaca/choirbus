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
from time import monotonic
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
RETRY_SEC = 180
START_BACKOFF_SEC = 30
MAX_BACKOFF_SEC = 900
COMPLETION_SEC = 60
APP_ERRORS = (OSError, TimeoutError, WebSocketException, AttributeError, KeyError, TypeError, ValueError)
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


class WakeFailed(Exception):
    """The app server refused the start, or reported that its wake turn failed."""


class AppServer:
    def __init__(self, socket: Socket, thread: str) -> None:
        self.socket = socket
        self.thread = thread
        self.sequence = 0
        self._early_completion: dict[str, str] = {}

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
                if method == "turn/start" and (completion := self._completion(reply)):
                    turn_id, status = completion
                    self._early_completion[turn_id] = status

    async def initialize(self) -> None:
        await self.request("initialize", {"clientInfo": {"name": "choirbus", "version": "1"}})
        await self.socket.send(json.dumps({"method": "initialized"}))

    async def read_thread(self) -> dict[str, Any]:
        reply = await self.request("thread/read", {"threadId": self.thread})
        thread = reply["thread"]
        return thread if thread["id"] == self.thread else {}

    async def set_name(self, name: str) -> None:
        await self.request("thread/name/set", {"threadId": self.thread, "name": name})

    async def wake(self) -> str:
        self._early_completion.clear()
        result = await self.request("turn/start", {"threadId": self.thread, "input": [], "toolOutput": {
            "name": "choirbus_inbox", "output": NOTICE,
        }})
        turn = result.get("turn", {})
        return str(turn.get("id", ""))

    async def wake_failed(self, turn_id: str) -> bool:
        """Watch for the wake turn's terminal error without reading thread history."""
        if not turn_id:
            return False
        if turn_id in self._early_completion:
            return self._early_completion[turn_id] == "failed"
        try:
            async with asyncio.timeout(COMPLETION_SEC):
                while True:
                    completion = self._completion(json.loads(await self.socket.recv()))
                    if completion is not None and completion[0] == turn_id:
                        return completion[1] == "failed"
        except TimeoutError:
            return await self._latest_wake_failed(turn_id)

    async def _latest_wake_failed(self, turn_id: str) -> bool:
        # A connection that didn't see the live event can read the last turn's status.
        try:
            result = await self.request("thread/turns/list", {
                "threadId": self.thread, "limit": 1, "itemsView": "notLoaded",
            })
        except APP_ERRORS:
            return False
        return any(turn.get("id") == turn_id and turn.get("status") == "failed" for turn in result.get("data", []))

    def _completion(self, message: Any) -> tuple[str, str] | None:
        if not isinstance(message, dict) or message.get("method") != "turn/completed":
            return None
        params = message.get("params", {})
        if params.get("threadId") != self.thread:
            return None
        turn = params.get("turn", {})
        return str(turn.get("id", "")), str(turn.get("status", ""))


class Listener:
    def __init__(self, joined_name: Callable[[], str] = str, available: WakeAvailable = tuple) -> None:
        self.thread = ""
        self._joined_name = joined_name
        self._named = False
        self._available = available
        self.task: asyncio.Task[None] | None = None
        self.paused = False
        self.state = "waiting for a trusted Codex Stop hook"
        self.noticed: dict[WakeEvent, float | None] = {}
        self._retry_delay = 0

    def cancel(self) -> asyncio.Task[None] | None:
        task, self.task = self.task, None
        if task is not None:
            task.cancel()
        return task

    def drained(self) -> None:
        self.noticed.clear()

    def delivered(self, events: Collection[WakeEvent]) -> None:
        if self.noticed.keys() & events:
            log.info("Codex wait_for_events delivered %s", _summary(events))
            for event in events:
                self.noticed.pop(event, None)

    def retain_noticed(self, events: Collection[WakeEvent]) -> None:
        for event in self.noticed.keys() - events:
            del self.noticed[event]

    def due(self, event: WakeEvent) -> bool:
        if event not in self.noticed:
            return True
        retry_at = self.noticed[event]
        return retry_at is not None and retry_at <= monotonic()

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
        self._retry_delay = 0
        self.paused = event == "interrupt"
        self.state = "paused after interrupt" if self.paused else "waiting for the turn to finish"

    async def _run(self, thread: str, check: WakeCheck) -> None:
        reconnect = True
        while True:
            try:
                async with unix_connect(_socket_path(), open_timeout=RPC_SEC, close_timeout=1) as socket:
                    app = AppServer(socket, thread)
                    await app.initialize()
                    while await self._listen(app, check):
                        pass
                return
            except WakeFailed as exc:
                if not self._retry_delay:
                    log.info("Codex wake delayed: %s", exc)
            except APP_ERRORS as exc:
                if not self._retry_delay:
                    self.state = "local Codex app server unavailable; checking by polling"
                    log.debug("Codex wake unavailable: %s", type(exc).__name__)
                    if reconnect and any(self.noticed.get(event) is not None for event in self._available()):
                        reconnect = False
                        continue
                    return
            self._retry_delay = min(MAX_BACKOFF_SEC, (2 * self._retry_delay) or START_BACKOFF_SEC)
            self.state = "backing off after a failed Codex wake"
            life.sign()
            await asyncio.sleep(self._retry_delay)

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

    async def _listen(self, app: AppServer, check: WakeCheck) -> bool:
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
            fresh = [event for event in pending if event in available and self.due(event)]
            if status == "idle" and fresh:
                await self._wake(app, fresh)
                return True
            if status == "active":
                await asyncio.sleep(5)
        self.state = "Codex thread is not open for idle wake; checking by polling"
        return False

    async def _wake(self, app: AppServer, events: Sequence[WakeEvent]) -> None:
        previous = {event: self.noticed[event] for event in events if event in self.noticed}
        retry_at = monotonic() + RETRY_SEC
        for event in events:
            self.noticed[event] = None if event in previous else retry_at
        try:
            turn_id = await app.wake()
        except APP_ERRORS as exc:
            self._restore_attempt(events, previous)
            raise WakeFailed(type(exc).__name__) from exc
        if not self._retry_delay:
            log.info("Codex turn/start for %s", _summary(events))
        life.pushed()
        self.state = "inbox notice sent"
        if await app.wake_failed(turn_id):
            self._restore_attempt(events, previous)
            raise WakeFailed("wake turn failed")
        if self._retry_delay:
            log.info("Codex turn/start for %s after backoff", _summary(events))
            self._retry_delay = 0

    def _restore_attempt(self, events: Sequence[WakeEvent], previous: Mapping[WakeEvent, float | None]) -> None:
        for event in events:
            if event in previous and event in self.noticed:
                self.noticed[event] = previous[event]
            else:
                self.noticed.pop(event, None)


def _summary(events: Collection[WakeEvent]) -> list[tuple[str, str]]:
    return [(event.post_id, event.kind) for event in events]
