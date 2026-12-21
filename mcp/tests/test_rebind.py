"""RT-6.60: the server follows its Claude Code session to a new session id after `/clear`, an
interactive `/resume` or `--continue` (ADR-038 point 8 as amended on 2026-12-21, #1232): armed by
the old id or unbound at the first prompt, never onto another live server's id, and only the files
keyed by the session id move; the agent's name stays the process's."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from choirbus import hookapi, lease, rebind, server, session_file, startstage, statusfile

C = rebind.CLAUDE_CODE
OLD = "11111111-1111-4111-8111-111111111111"
NEW = "22222222-2222-4222-8222-222222222222"
VARS = ("CLAUDE_CODE_SESSION_ID", "CLAUDE_SESSION_ID", "CLAUDE_PROJECT_DIR", "CB_WORKSPACE",
        "OPENCODE_SESSION_ID", "PI_SESSION_ID")


@pytest.fixture(autouse=True)
def _clean(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    for var in VARS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", OLD)
    monkeypatch.setattr(session_file, "_nonce_fds", {})
    monkeypatch.setattr(server, "_hook_api", None)
    monkeypatch.setattr(server, "_client_kind", rebind.CLAUDE_CODE)
    rebind.reset()
    yield
    rebind.reset()


# --- whether it may move -----------------------------------------------------------------

def test_a_call_with_the_own_id_binds_and_moves_nothing():
    assert rebind.check(OLD, rebind.PROMPT, C) == "same"


def test_the_first_prompt_with_another_id_may_move_an_unbound_server():
    """--continue: the server started under the launch's id, the hooks carry the continued one."""
    assert rebind.check(NEW, rebind.PROMPT, C) == ""
    rebind.note_bound()
    assert rebind.check(NEW, rebind.PROMPT, C) == "already bound"


@pytest.mark.parametrize("source", ["clear", "resume"])
def test_clear_and_resume_move_only_while_armed(source: str):
    assert rebind.check(NEW, source, C, now=100.0) == "not armed"
    rebind.arm(now=100.0)
    assert rebind.check(NEW, source, C, now=100.0 + rebind.ARM_SEC) == ""
    assert rebind.check(NEW, source, C, now=100.0 + rebind.ARM_SEC + 0.1) == "not armed"


def test_a_bound_server_still_moves_when_armed():
    rebind.note_bound()
    rebind.arm(now=5.0)
    assert rebind.check(NEW, "clear", C, now=6.0) == ""


@pytest.mark.parametrize(("sid", "source", "why"), [
    ("", rebind.PROMPT, "no session id"),
    ("${session_id}", rebind.PROMPT, "no session id"),
    (NEW, "fork", "unknown source"),
    (NEW, "", "unknown source"),
])
def test_what_is_no_call_to_move(sid: str, source: str, why: str):
    assert rebind.check(sid, source, C) == why


def test_a_session_other_than_claude_codes_never_moves(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_1")
    rebind.arm()
    assert rebind.check(NEW, "clear", C) == "not a Claude Code session"


@pytest.mark.parametrize("client", ["codex-mcp-client", "cursor", ""])
def test_a_call_through_another_client_never_moves(client: str):
    """Review of #1232: only Claude Code hides the tool from its model; Codex, Cursor or Vibe,
    started with Claude Code's inherited session id, list it to theirs."""
    rebind.arm()
    assert rebind.check(NEW, rebind.PROMPT, client) == "not Claude Code"
    assert rebind.check(NEW, "clear", client) == "not Claude Code"


async def test_a_hook_api_request_binds_the_server():
    """RT-6.60 step 4: a hook that found the server under its id (an ordinary start's
    SessionStart hook) binds it, so only `--continue`'s server stays unbound; the arming too,
    which moves it only on the armed path."""
    import httpx

    async def no_client() -> None:
        return None

    a = hookapi.HookAPI(no_client)
    await a.start(write_file=False)
    try:
        async with httpx.AsyncClient(base_url=a.endpoint, headers={"Authorization": f"Bearer {a.key}"}) as h:
            async with httpx.AsyncClient(base_url=a.endpoint) as anon:
                assert (await anon.get("/v1/info")).status_code == 401
            assert not rebind.bound()
            assert (await h.post("/v1/rebind/arm", json={})).status_code == 200
            assert rebind.bound()
            assert rebind.check(NEW, rebind.PROMPT, C) == "already bound"
            assert rebind.check(NEW, "clear", C) == ""
    finally:
        await a.close()


async def test_another_servers_start_check_binds_nothing():
    """Review of #1232: a second server in the checkout checks the first through the workspace's
    endpoint file (hookapi._answers, GET /v1/me); that must not bind a `--continue` server, or its
    first prompt's call could never move it."""
    import asyncio

    async def no_client() -> None:
        return None

    a = hookapi.HookAPI(no_client)
    await a.start(write_file=False)
    try:
        assert await asyncio.to_thread(hookapi._answers, a.endpoint, a.key) in (True, False)
        assert not rebind.bound()
        assert rebind.check(NEW, rebind.PROMPT, C) == ""
    finally:
        await a.close()


def test_never_onto_a_live_servers_id(tmp_path: Path):
    endpoint = session_file.keyed_path("endpoint", NEW)
    endpoint.parent.mkdir(parents=True, exist_ok=True)
    endpoint.write_text(f"CB_BUS_PID={os.getppid()}\nCB_BUS_KEY=k\n")
    assert rebind.taken(NEW) == "another live server serves that session"
    endpoint.write_text(f"CB_BUS_PID={os.getpid()}\nCB_BUS_KEY=k\n")  # this server's own file
    assert rebind.taken(NEW) == ""


def test_never_onto_an_id_whose_name_lock_another_holds():
    lock = session_file.keyed_path("nonce", NEW).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert rebind.taken(NEW) == "another live server holds that session's name"
    finally:
        os.close(fd)


# --- what moves --------------------------------------------------------------------------

def test_the_move_carries_the_name_and_moves_the_keyed_files():
    """The kept part goes to the new id (the name follows the process), the old one stays; the
    environment takes the new id; the endpoint file, the status file and the start report move."""
    session_file._keep_nonce(session_file.keyed_path("nonce"), "a" * 26)
    old_stage = startstage.path()
    old_stage.write_text("{}")
    calls: list[Any] = []
    rebind.move(NEW, rekey=lambda: calls.append(("rekey", session_file.session_id())),
                status_moved=lambda old: calls.append(("status", old)))
    assert os.environ["CLAUDE_CODE_SESSION_ID"] == NEW
    assert session_file._nonce_in(session_file.keyed_path("nonce", NEW)) == "a" * 26
    assert session_file._nonce_in(session_file.keyed_path("nonce", OLD)) == "a" * 26
    assert calls == [("rekey", NEW), ("status", session_file.keyed_path("status", OLD).with_suffix(".json"))]
    assert not old_stage.exists() and startstage.path().read_text() == "{}"
    assert rebind.bound() and rebind.check(NEW, "clear", C) == "same"


def test_a_session_without_a_kept_part_carries_none():
    rebind.move(NEW)
    assert not session_file.keyed_path("nonce", NEW).exists()


def test_the_status_file_is_written_new_and_the_old_one_goes():
    old = statusfile.path()
    status = statusfile.StatusFile()
    status.update(conn="online")
    assert old.exists()
    os.environ["CLAUDE_CODE_SESSION_ID"] = NEW
    assert status.moved(old)
    assert not old.exists() and json.loads(statusfile.path().read_text())["conn"] == "online"


async def test_the_arm_route_arms_one_rebind():
    """RT-6.60 step 2: the SessionEnd hook's POST /v1/rebind/arm; it needs no bus session."""
    assert rebind.check(NEW, "clear", C) == "not armed"
    code, body = await hookapi.rebind_arm(None, {}, {})
    assert code == 200 and body == {"armed": rebind.ARM_SEC}
    assert rebind.check(NEW, "clear", C) == ""
    assert hookapi._ROUTES[("POST", "/v1/rebind/arm")] is hookapi.rebind_arm
    assert hookapi.rebind_arm in hookapi._NO_CLIENT_ROUTES


# --- the tool ----------------------------------------------------------------------------

async def test_the_tool_after_clear_posts_the_line_and_hands_over(monkeypatch: pytest.MonkeyPatch):
    """RT-6.60 step 6: after /clear a line in the HELLO thread and the new conversation's context
    with the open TASKs, each a thread root."""
    lines: list[str] = []

    async def bus_client() -> object:
        return object()

    async def state(_client: object) -> tuple[str, list[dict[str, Any]]]:
        return "n1:home:7", [{"task": "n1:home:9", "title": "fix the rebind", "state": "working"}]

    async def hello_line(_client: object, line: str) -> None:
        lines.append(line)

    monkeypatch.setattr(server, "_bus_client", bus_client)
    monkeypatch.setattr(server, "_rebind_state", state)
    monkeypatch.setattr(lease, "hello_line", hello_line)
    monkeypatch.setattr(server, "_status_file", statusfile.StatusFile())
    assert json.loads(await server.rebind_session(NEW, "clear")) == {}  # not armed
    rebind.arm()
    out = json.loads(await server.rebind_session(NEW, "clear"))
    assert lines == ["context cleared · open: n1:home:9"]
    ctx = out["hookSpecificOutput"]
    assert ctx["hookEventName"] == "SessionStart"
    assert "n1:home:9" in ctx["additionalContext"] and "n1:home:7" in ctx["additionalContext"]
    assert "choirbus:choirbus" in ctx["additionalContext"]
    assert session_file.session_id() == NEW
    assert json.loads(await server.rebind_session(OLD, "clear")) == {}  # the arming is used up


async def test_the_tool_at_a_prompt_moves_quietly(monkeypatch: pytest.MonkeyPatch):
    """RT-6.60 step 6: a move at the first prompt (--continue) posts nothing and adds no context."""
    async def no_line(*_a: object) -> None:
        raise AssertionError("no line at a prompt")

    monkeypatch.setattr(lease, "hello_line", no_line)
    monkeypatch.setattr(server, "_status_file", statusfile.StatusFile())
    assert json.loads(await server.rebind_session(NEW, rebind.PROMPT)) == {}
    assert session_file.session_id() == NEW
    assert json.loads(await server.rebind_session(OLD, rebind.PROMPT)) == {}
    assert session_file.session_id() == NEW


async def test_the_tool_is_hidden_from_the_model():
    """RT-6.60 step 3: listed for Claude Code's own use only, so no model calls it."""
    tools = {t.name: t for t in await server.mcp.list_tools()}
    meta = tools["rebind_session"].meta or {}
    assert meta.get("ui", {}).get("visibility") == ["app"]


def test_the_line_and_the_context_words():
    assert rebind.line("clear", []) == "context cleared · open: –"
    assert rebind.line("resume", ["a", "b"]) == "conversation resumed · open: a, b"
    assert "No open TASK" in rebind.context("clear", "", [])


def test_the_plugin_hooks_call_the_tool():
    """RT-6.60 steps 2 and 3: SessionEnd arms, SessionStart (clear|resume) and every prompt call
    the hidden tool on the plugin's server with the hook's session id."""
    hooks = json.loads((Path(__file__).resolve().parents[2] / "hooks" / "hooks.json").read_text())["hooks"]
    calls = _mcp_tool_hooks(hooks, "SessionStart") + _mcp_tool_hooks(hooks, "UserPromptSubmit")
    assert {(h["server"], h["tool"]) for h in calls} == {("plugin:choirbus:choirbus", "rebind_session")}
    sources = {h["input"]["source"] for h in calls}
    assert sources == {"${source}", rebind.PROMPT}
    assert all(h["input"]["session_id"] == "${session_id}" for h in calls)
    starts = [g.get("matcher") for g in hooks["SessionStart"] if _mcp_tool_hooks({"x": [g]}, "x")]
    assert starts == ["clear|resume"]
    assert "session-end-arm.sh" in hooks["SessionEnd"][0]["hooks"][0]["command"]


def _mcp_tool_hooks(hooks: dict[str, Any], event: str) -> list[dict[str, Any]]:
    return [h for group in hooks.get(event, []) for h in group["hooks"] if h["type"] == "mcp_tool"]
