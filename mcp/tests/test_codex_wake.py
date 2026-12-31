"""RT-6.2: an idle Codex thread wakes through its app server, with tool attribution."""

import asyncio
import json
import time
from collections import deque
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from fakes import WORK, HookClient

from choirbus import codexwake, server
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

THREAD = "457c94b6-e4b4-4f3d-af2e-33a90cb2957a"
FIRST = codexwake.WakeEvent("mention", "post-one", 1)
SECOND = FIRST._replace(post_id="post-two", queued_at=2)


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
    await codexwake.Listener(available=lambda: [FIRST])._listen(app, AsyncMock(return_value=[FIRST]))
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
        return []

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
    await codexwake.Listener(available=lambda: [FIRST])._listen(app, AsyncMock(return_value=[FIRST]))
    assert [row["method"] for row in socket.sent] == ["thread/read", "thread/read"]


@pytest.mark.asyncio
async def test_notice_survives_a_prompt_and_a_poll_of_other_events(caplog: pytest.LogCaptureFixture) -> None:
    listener = codexwake.Listener(available=lambda: [FIRST, SECOND])
    socket = Socket("idle", "idle", "idle", "idle", "idle")
    app = codexwake.AppServer(socket, THREAD)
    check = AsyncMock(side_effect=[[FIRST], [FIRST], [SECOND]])
    caplog.set_level("INFO", logger=codexwake.__name__)
    await listener._listen(app, check)
    listener.turn("prompt", check)
    listener.delivered([codexwake.WakeEvent("watched_channel", "unrelated", 3)])
    await listener._listen(app, check)
    assert [row["method"] for row in socket.sent].count("turn/start") == 2
    assert [record.getMessage() for record in caplog.records] == [
        "Codex turn/start for [('post-one', 'mention')]",
        "Codex turn/start for [('post-two', 'mention')]",
    ]


@pytest.mark.asyncio
async def test_claimed_after_check_does_not_wake() -> None:
    listener = codexwake.Listener(available=tuple)
    socket = Socket("idle", "idle", "notLoaded")
    await listener._listen(codexwake.AppServer(socket, THREAD), AsyncMock(return_value=[FIRST]))
    assert "turn/start" not in [row["method"] for row in socket.sent]


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_reply", [False, True])
async def test_an_undelivered_notice_retries_once_after_the_delay(monkeypatch, lost_reply) -> None:
    now = 0.0
    monkeypatch.setattr(codexwake, "monotonic", lambda: now)
    listener = codexwake.Listener(available=lambda: [FIRST])
    app = Mock()
    app.read_thread = AsyncMock(side_effect=[
        {"status": {"type": status}} for status in ("idle", "idle", "idle", "idle", "idle", "idle", "notLoaded")
    ])
    app.wake = AsyncMock(side_effect=[TimeoutError() if lost_reply else None, None])
    check = AsyncMock(return_value=[FIRST])
    if lost_reply:
        with pytest.raises(TimeoutError):
            await listener._listen(app, check)
    else:
        assert await listener._listen(app, check)
    listener.turn("prompt", check)
    now = codexwake.RETRY_SEC - 1
    assert not listener.due(FIRST)
    now += 1
    assert listener.due(FIRST)
    assert await listener._listen(app, check)
    now += 2 * codexwake.RETRY_SEC
    assert not listener.due(FIRST)
    assert not await listener._listen(app, check)
    assert app.wake.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "answer"), [
    ("reaction", "yes"), ("reaction", "no"), ("mention", None), ("dm", None), ("watched_channel", None),
])
async def test_real_inbox_delivers_the_human_event_that_woke_it(monkeypatch, tmp_path, caplog, kind, answer) -> None:
    human, ask, pid = "h" * 26, "a" * 26, "p" * 26
    client = HookClient(trusted={human: "dembaca"})
    inbox = WebSocketInbox(client=client, typing_sec=0)
    monkeypatch.setattr(inbox, "ensure_connected", AsyncMock(return_value=True))
    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_my_threads", {ask})
    monkeypatch.setattr(server, "_my_roots", {ask})
    monkeypatch.setattr(server.lease, "plain_wake", lambda *_: "")
    monkeypatch.setattr(server.session_file, "state_dir", lambda: tmp_path)
    listener = codexwake.Listener(available=server._codex_available)
    monkeypatch.setattr(server, "_codex_listener", listener)
    event = ClassifiedEvent(kind, Post(id=pid, root_id=ask if kind in ("reaction", "watched_channel") else "",
                                       channel_id=WORK, user_id=human, create_at=int(time.time() * 1000)),
                            raw={"ask": ask, "emoji": "+1" if answer == "yes" else "-1"} if answer else None)
    inbox._announce(event)
    caplog.set_level("INFO", logger=codexwake.__name__)
    socket = Socket("idle", "idle")
    await listener._listen(codexwake.AppServer(socket, THREAD), server._codex_waiting)
    assert socket.sent[-1]["method"] == "turn/start"
    claimed = await inbox.claim(timeout_sec=0)
    assert claimed == [event] and await server._codex_waiting() == []
    inbox.nack(claimed)
    assert await server._codex_waiting() == []
    [item] = json.loads(await server.wait_for_events(timeout_sec=0))
    assert item["kind"] == kind and item["from_trusted_human"] is True
    assert item.get("answer") == answer
    assert await server._codex_waiting() == []
    logged = [(ask if answer else pid, kind)]
    assert f"Codex turn/start for {logged}" in caplog.text
    assert f"Codex wait_for_events delivered {logged}" in caplog.text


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
