"""RT-6.2: an idle Codex thread wakes through its app server, with tool attribution."""

import asyncio
import json
from collections import deque
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from choirbus import codexwake, server

THREAD = "457c94b6-e4b4-4f3d-af2e-33a90cb2957a"
PENDING = {"wake": True, "reason": "addressed", "count": 1, "text": "untrusted bus content"}


class Socket:
    def __init__(self, *statuses: str, name: str | None = None) -> None:
        self.statuses = deque(statuses)
        self.name = name
        self.sent: list[dict[str, Any]] = []

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        request = self.sent[-1]
        result = {}
        if request["method"] == "thread/read":
            result = {"thread": {"id": THREAD, "status": {"type": self.statuses.popleft()}, "name": self.name}}
        if request["method"] == "thread/name/set":
            self.name = request["params"]["name"]
        return json.dumps({"id": request["id"], "result": result})


@pytest.mark.asyncio
async def test_exact_idle_thread_receives_only_a_tool_notice() -> None:
    socket = Socket("active", "idle")
    app = codexwake.AppServer(socket, THREAD)
    await app.initialize()
    await codexwake.Listener()._listen(app, AsyncMock(return_value=PENDING))
    assert [row["method"] for row in socket.sent] == [
        "initialize", "initialized", "thread/read", "thread/read", "turn/start",
    ]
    assert socket.sent[-1]["params"] == {"threadId": THREAD, "input": [], "toolOutput": {
        "name": "choirbus_inbox", "output": codexwake.NOTICE,
    }}


@pytest.mark.asyncio
@pytest.mark.parametrize(("title", "expected"), [
    (None, "agent-one"),
    ("My session", "agent-one · My session"),
    ("agent-one · My session", "agent-one · My session"),
])
async def test_join_adds_the_agent_name_to_the_thread_once(title, expected) -> None:
    alias = ""

    async def check():
        nonlocal alias
        alias = "agent-one"
        return {"wake": False}

    socket = Socket("idle", "idle", "idle", "notLoaded", name=title)
    await codexwake.Listener(lambda: alias)._listen(codexwake.AppServer(socket, THREAD), check)
    renamed = [row["params"] for row in socket.sent if row["method"] == "thread/name/set"]
    assert renamed == ([] if title == expected else [{"threadId": THREAD, "name": expected}])
    assert socket.name == expected
    assert [row["method"] for row in socket.sent[:2]] == ["thread/read", "thread/read"]


@pytest.mark.asyncio
async def test_closed_thread_never_resumes() -> None:
    socket = Socket("idle", "notLoaded")
    app = codexwake.AppServer(socket, THREAD)
    await codexwake.Listener()._listen(app, AsyncMock(return_value=PENDING))
    assert [row["method"] for row in socket.sent] == ["thread/read", "thread/read"]


@pytest.mark.asyncio
async def test_an_unchanged_unread_batch_does_not_repeat_the_wake(monkeypatch: pytest.MonkeyPatch) -> None:
    listener = codexwake.Listener()
    socket = Socket("idle", "idle", "idle", "idle", "notLoaded")
    app = codexwake.AppServer(socket, THREAD)
    monkeypatch.setattr(codexwake.asyncio, "sleep", AsyncMock())
    check = AsyncMock(return_value=PENDING)
    await listener._listen(app, check)
    await listener._listen(app, check)
    assert [row["method"] for row in socket.sent].count("turn/start") == 1


@pytest.mark.asyncio
async def test_missing_socket_leaves_the_inbox_for_polling(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    listener = codexwake.Listener()
    check = AsyncMock()
    await listener._run(THREAD, check)
    check.assert_not_awaited()
    assert "polling" in listener.state


@pytest.mark.asyncio
async def test_interrupt_stops_listening_until_the_next_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    ready = asyncio.Event()
    listener = codexwake.Listener()

    async def listen(*_: Any) -> None:
        ready.set()
        await asyncio.Future()

    monkeypatch.setattr(listener, "_run", listen)
    check = AsyncMock()
    assert listener.bind(THREAD)
    listener.turn("stop", check)
    await ready.wait()
    first = listener.task
    assert first is not None
    listener.turn("stop", check)
    assert listener.task is first
    listener.turn("interrupt", check)
    with pytest.raises(asyncio.CancelledError):
        await first
    listener.turn("stop", check)
    assert listener.task is None
    listener.turn("prompt", check)
    listener.turn("stop", check)
    second = listener.cancel()
    assert second is not None and second is not first
    await asyncio.gather(second, return_exceptions=True)


def test_codex_hook_requires_matching_thread_metadata() -> None:
    assert codexwake.thread_id(THREAD, {"threadId": THREAD}) == THREAD
    assert not codexwake.thread_id(THREAD, {})
    assert not codexwake.thread_id(THREAD, {"threadId": THREAD[::-1]})
    assert not codexwake.thread_id("project-name", {"threadId": "project-name"})


def test_plugin_hooks_call_the_codex_turn_tool() -> None:
    path = Path(__file__).resolve().parents[2] / "codex" / "hooks.json"
    hooks = json.loads(path.read_text())["hooks"]
    for name, event in [("UserPromptSubmit", "prompt"), ("Stop", "stop"), ("Interrupt", "interrupt")]:
        handler = hooks[name][0]["hooks"][0]
        assert handler["type"] == "mcp_tool"
        assert handler["server"] == "choirbus"
        assert handler["tool"] == "codex_turn"
        assert handler["input"] == {"event": event, "session_id": "${session_id}"}
    assert server.mcp._tool_manager.get_tool("codex_turn") is not None


@pytest.mark.asyncio
async def test_status_file_follows_the_verified_codex_thread(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(server.session_file, "state_dir", lambda: tmp_path)
    listener = codexwake.Listener()
    monkeypatch.setattr(server, "_codex_listener", listener)
    assert server._status_path() == server.statusfile.path()
    monkeypatch.setattr(server, "_client_kind", "codex")
    monkeypatch.setattr(server, "_hook_api", None)
    ctx = Mock()
    ctx.request_context.params = {"_meta": {"threadId": THREAD}}
    await server.codex_turn(ctx, "prompt", THREAD)
    other = "019abcd0-0000-7000-8000-0123456789ab"
    ctx.request_context.params = {"_meta": {"threadId": other}}
    await server.codex_turn(ctx, "prompt", other)
    status = server.statusfile.StatusFile(where=server._status_path)
    assert status.update(conn="online", name="agent")
    path = tmp_path / f"status-codex-{THREAD}.json"
    assert json.loads(path.read_text())["conn"] == "online"
    status.stopped()
    assert json.loads(path.read_text())["why"] == "stopped"
