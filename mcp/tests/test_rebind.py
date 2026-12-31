"""RT-6.60: the server follows its Claude Code session to a new session id after `/clear`, an
interactive `/resume` or `--continue` (ADR-038 point 8 as amended on 2026-12-21, #1232): armed by
the old id or unbound at the first prompt, never onto another live server's id, and only the files
keyed by the session id move; the agent's name stays the process's."""

from __future__ import annotations

import asyncio
import fcntl
import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from choirbus import hookapi, identity, lease, rebind, server, session_file, startstage, statusfile

C = rebind.CLAUDE_CODE
OLD = "11111111-1111-4111-8111-111111111111"
NEW = "22222222-2222-4222-8222-222222222222"
THIRD = "33333333-3333-4333-8333-333333333333"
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


# --- armed for a resume: the next prompt's call (#1422) ------------------------------------

def _bound_and_armed(reason: str, now: float | None = None) -> None:
    """As in a running session: the arming request itself binds the server."""
    rebind.note_bound()
    rebind.arm(reason, now=now)


async def _call(sid: str, source: str) -> dict[str, Any]:
    """The hidden tool, as Claude Code's `mcp_tool` hook calls it."""
    out: dict[str, Any] = json.loads(await server.rebind_session(sid, source))
    return out


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_client() -> None:
        return None

    monkeypatch.setattr(server, "_bus_client", no_client)
    monkeypatch.setattr(server, "_status_file", statusfile.StatusFile())


def test_armed_for_a_resume_a_prompt_moves_a_bound_server_after_any_time():
    """RT-6.60 step 2: the person may type the first prompt after `/resume` much later."""
    _bound_and_armed("resume", now=100.0)
    assert rebind.check(NEW, rebind.PROMPT, C, now=100.0 + 100 * rebind.ARM_SEC) == ""


@pytest.mark.parametrize("reason", ["clear", "", "other"])
def test_armed_for_anything_else_a_prompt_moves_no_bound_server(reason: str):
    _bound_and_armed(reason, now=100.0)
    assert rebind.check(NEW, rebind.PROMPT, C, now=101.0) == "already bound"
    assert rebind.check(NEW, "clear", C, now=101.0) == ""


@pytest.mark.parametrize("source", ["clear", "resume"])
def test_armed_for_a_resume_a_session_start_call_moves_too(source: str):
    """`/resume`, then `/clear` before any prompt (its SessionEnd hook finds no server under the
    id in between), and a hooks.json before 0.132.0, which calls at a resume's SessionStart."""
    _bound_and_armed("resume", now=100.0)
    assert rebind.check(NEW, source, C, now=100.0 + 100 * rebind.ARM_SEC) == ""


def test_a_clear_after_a_resume_has_its_30_seconds_only():
    _bound_and_armed("resume", now=100.0)
    rebind.arm("clear", now=200.0)
    assert rebind.check(NEW, rebind.PROMPT, C, now=201.0) == "already bound"
    assert rebind.check(NEW, "clear", C, now=230.0) == ""
    assert rebind.check(NEW, "clear", C, now=230.1) == "not armed"


async def test_a_resume_arming_moves_once(quiet: None):
    """RT-6.60 step 4: a second call without a new arming moves nothing."""
    _bound_and_armed("resume", now=-1000.0)
    await _call(NEW, rebind.PROMPT)
    assert session_file.session_id() == NEW
    for source in (rebind.PROMPT, "resume", "clear"):
        await _call(THIRD, source)
        assert session_file.session_id() == NEW


@pytest.mark.parametrize("sid", [OLD, "", "${session_id}"])
async def test_a_prompt_that_moves_nothing_uses_the_arming_up(quiet: None, sid: str):
    """The server's own id (the conversation never changed) and what is no id."""
    _bound_and_armed("resume")
    await _call(sid, rebind.PROMPT)
    assert session_file.session_id() == OLD
    await _call(NEW, rebind.PROMPT)
    assert session_file.session_id() == OLD


async def test_a_prompt_refused_for_another_live_server_uses_the_arming_up(quiet: None):
    endpoint = session_file.keyed_path("endpoint", NEW)
    endpoint.parent.mkdir(parents=True, exist_ok=True)
    endpoint.write_text(f"CB_BUS_PID={os.getppid()}\nCB_BUS_KEY=k\n")
    _bound_and_armed("resume")
    await _call(NEW, rebind.PROMPT)
    assert session_file.session_id() == OLD
    endpoint.unlink()
    await _call(NEW, rebind.PROMPT)
    assert session_file.session_id() == OLD


async def test_a_prompt_closes_a_clear_arming_too(quiet: None):
    """`/clear`'s own call comes before the new conversation's first prompt, so an arming still
    open at a prompt has missed it."""
    _bound_and_armed("clear")
    await _call(OLD, rebind.PROMPT)
    await _call(NEW, "clear")
    assert session_file.session_id() == OLD


async def test_resume_then_clear_before_any_prompt_moves_to_the_last_one(quiet: None):
    _bound_and_armed("resume")
    await _call(NEW, "clear")
    assert session_file.session_id() == NEW
    await _call(THIRD, rebind.PROMPT)
    assert session_file.session_id() == NEW


async def test_a_call_through_another_client_leaves_the_arming(quiet: None, monkeypatch: pytest.MonkeyPatch):
    _bound_and_armed("resume")
    monkeypatch.setattr(server, "_client_kind", "codex-mcp-client")
    await _call(NEW, rebind.PROMPT)
    assert session_file.session_id() == OLD
    monkeypatch.setattr(server, "_client_kind", C)
    await _call(NEW, rebind.PROMPT)
    assert session_file.session_id() == NEW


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
    assert rebind.check(NEW, "resume", C) == ""  # a SessionEnd hook before 0.132.0 names no reason
    rebind.note_bound()
    assert rebind.check(NEW, rebind.PROMPT, C) == "already bound"
    assert hookapi._ROUTES[("POST", "/v1/rebind/arm")] is hookapi.rebind_arm
    assert hookapi.rebind_arm in hookapi._NO_CLIENT_ROUTES


@pytest.mark.parametrize(("reason", "armed", "prompt"), [
    ("resume", None, ""), ("clear", rebind.ARM_SEC, "already bound"),
    (7, rebind.ARM_SEC, "already bound"), (None, rebind.ARM_SEC, "already bound")])
async def test_the_arm_route_takes_the_reason(reason: object, armed: float | None, prompt: str):
    """RT-6.60 step 2: for a resume until the next prompt (`armed` null), else 30 s."""
    rebind.note_bound()
    code, body = await hookapi.rebind_arm(None, {}, {"reason": reason})
    assert code == 200 and body == {"armed": armed}
    assert rebind.check(NEW, rebind.PROMPT, C) == prompt


# --- the tool ----------------------------------------------------------------------------

async def test_the_tool_after_clear_posts_the_line_and_hands_over(monkeypatch: pytest.MonkeyPatch):
    """RT-6.60 step 6: after /clear a line in the HELLO thread and the new conversation's context
    with the open TASKs, each a thread root."""
    lines: list[str] = []

    async def bus_client() -> object:
        return object()

    async def hello(_client: object) -> str:
        return "n1:home:7"

    async def rows(_client: object, _sec: float) -> tuple[list[dict[str, Any]], bool]:
        return [{"task": "n1:home:9", "title": "fix the rebind", "state": "working"}], False

    async def hello_line(_client: object, line: str) -> None:
        lines.append(line)

    monkeypatch.setattr(server, "_bus_client", bus_client)
    monkeypatch.setattr(server, "_rebind_hello", hello)
    monkeypatch.setattr(server, "_rebind_tasks", rows)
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


def _handover(monkeypatch: pytest.MonkeyPatch, *, reads: float = 0.0, posts: float = 0.0) -> list[str]:
    """A bus session whose reads and post take that many seconds; the lines it posted."""
    lines: list[str] = []

    async def bus_client() -> object:
        return object()

    async def hello(_client: object) -> str:
        return "n1:home:7"

    async def rows(_client: object, sec: float) -> tuple[list[dict[str, Any]] | None, bool]:
        if reads > sec:
            await asyncio.sleep(sec)
            return None, False
        await asyncio.sleep(reads)
        return [{"task": "n1:home:9", "title": "fix the rebind", "state": "working"}], False

    async def hello_line(_client: object, line: str) -> None:
        await asyncio.sleep(posts)
        lines.append(line)

    monkeypatch.setattr(server, "_bus_client", bus_client)
    monkeypatch.setattr(server, "_rebind_hello", hello)
    monkeypatch.setattr(server, "_rebind_tasks", rows)
    monkeypatch.setattr(lease, "hello_line", hello_line)
    monkeypatch.setattr(server, "_status_file", statusfile.StatusFile())
    return lines


async def test_the_first_prompt_after_a_resume_hands_over(monkeypatch: pytest.MonkeyPatch):
    """RT-6.60 step 6: the line and the context as after /clear, under the prompt hook's own event
    name: Claude Code drops a context that names another event."""
    lines = _handover(monkeypatch)
    _bound_and_armed("resume")
    ctx = (await _call(NEW, rebind.PROMPT))["hookSpecificOutput"]
    assert ctx["hookEventName"] == "UserPromptSubmit"
    assert "after /resume" in ctx["additionalContext"] and "n1:home:9" in ctx["additionalContext"]
    assert lines == ["conversation resumed · open: n1:home:9"]
    assert await _call(NEW, rebind.PROMPT) == {}  # the next prompts say nothing


@pytest.mark.parametrize("slow", [{"reads": 30.0}, {"posts": 30.0}])
async def test_a_slow_bus_at_the_prompt_moves_and_answers_in_time(monkeypatch: pytest.MonkeyPatch,
                                                                  slow: dict[str, float]):
    """RT-6.60 step 6: the prompt hook has 5 s; the cap runs out before, the server has moved and
    the short context claims nothing about the TASKs."""
    monkeypatch.setattr(server, "REBIND_PROMPT_SEC", 0.05)
    _handover(monkeypatch, **slow)
    _bound_and_armed("resume")
    out = await asyncio.wait_for(_call(NEW, rebind.PROMPT), 3)
    assert session_file.session_id() == NEW
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "No open TASK" not in text
    assert ("n1:home:9" in text) == ("posts" in slow)


def test_the_cap_stays_below_the_prompt_hooks_timeout():
    hooks = json.loads((Path(__file__).resolve().parents[2] / "hooks" / "hooks.json").read_text())["hooks"]
    assert [h["timeout"] for h in _mcp_tool_hooks(hooks, "UserPromptSubmit")] == [5]
    assert server.REBIND_PROMPT_SEC <= 3


async def test_the_tool_is_hidden_from_the_model():
    """RT-6.60 step 3: listed for Claude Code's own use only, so no model calls it."""
    tools = {t.name: t for t in await server.mcp.list_tools()}
    meta = tools["rebind_session"].meta or {}
    assert meta.get("ui", {}).get("visibility") == ["app"]


@pytest.mark.parametrize("came", ["clear", "resume"])
async def test_the_new_context_brings_the_crown_and_the_posts(monkeypatch: pytest.MonkeyPatch,
                                                             came: str):
    """RT-6.60 step 6, RT-6.6 step 17: the holder is told after /clear and a resume, and gets its
    own latest posts."""
    _handover(monkeypatch)

    async def own(_client: object) -> str:
        return " POSTS"

    async def key(_client: object) -> str:
        return "me"

    monkeypatch.setattr(hookapi, "own_latest", own)
    monkeypatch.setattr(identity, "self_key", key)
    monkeypatch.setattr(lease, "crown_word", lambda uid: "held")
    _bound_and_armed(came)
    source = "clear" if came == "clear" else rebind.PROMPT
    text = (await _call(NEW, source))["hookSpecificOutput"]["additionalContext"]
    assert "You hold the crown" in text and "CronList" in text
    assert " POSTS" in text


async def test_posts_that_take_too_long_leave_the_context(monkeypatch: pytest.MonkeyPatch):
    """RT-6.60 step 6: the hook has 10 s; the rest of the context comes without the posts."""
    _handover(monkeypatch)

    async def slow(_client: object) -> str:
        await asyncio.sleep(30)
        return " POSTS"

    monkeypatch.setattr(hookapi, "own_latest", slow)
    monkeypatch.setattr(server, "REBIND_POSTS_SEC", 0.05)
    _bound_and_armed("clear")
    out = await asyncio.wait_for(_call(NEW, "clear"), 3)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "n1:home:9" in text and " POSTS" not in text and "crown" not in text


@pytest.mark.parametrize(("came", "limit"), [("resume", "REBIND_PROMPT_SEC"), ("clear", "REBIND_CLEAR_SEC")])
async def test_slow_tasks_leave_the_crown_note(monkeypatch: pytest.MonkeyPatch, came: str, limit: str):
    """RT-6.60 step 6: the crown's note is read first, so it goes out when the time runs out on
    the TASKs, at a prompt and after /clear."""
    _handover(monkeypatch, reads=30.0)

    async def key(_client: object) -> str:
        return "me"

    monkeypatch.setattr(identity, "self_key", key)
    monkeypatch.setattr(lease, "crown_word", lambda uid: "held")
    monkeypatch.setattr(server, limit, 0.05)
    _bound_and_armed(came)
    source = "clear" if came == "clear" else rebind.PROMPT
    out = await asyncio.wait_for(_call(NEW, source), 3)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "You hold the crown" in text and "could not be read" in text


def test_the_clear_cap_stays_below_the_hooks_timeout():
    hooks = json.loads((Path(__file__).resolve().parents[2] / "hooks" / "hooks.json").read_text())["hooks"]
    assert [h["timeout"] for h in _mcp_tool_hooks(hooks, "SessionStart")] == [10]
    assert server.REBIND_POSTS_SEC < server.REBIND_CLEAR_SEC <= 8


def test_the_line_and_the_context_words():
    assert rebind.line("clear", []) == "context cleared · open: –"
    assert rebind.line("resume", ["a", "b"]) == "conversation resumed · open: a, b"
    assert "No open TASK" in rebind.context("clear", "", [])
    assert rebind.line("resume", None) == "conversation resumed · open TASKs not read"
    unread = rebind.context("resume", "", None)
    assert "No open TASK" not in unread and "could not be read" in unread
    assert "may be incomplete" not in unread  # not read at all is not cut short (#1861)


@pytest.mark.parametrize("cut", [True, False])
def test_a_cut_short_read_is_named_in_the_line_and_the_context(cut: bool):
    """#1861, RT-6.60 step 6: the TASKs were read, but not from the whole window: the line and
    the context say the list may lack older ones; a whole read says nothing; never read stays
    `open TASKs not read`, without that note."""
    rows = [{"task": "n1:home:9", "title": "fix the rebind", "state": "working"}]
    assert rebind.line("clear", ["n1:home:9"], cut=cut).endswith("· older posts not read") == cut
    assert ("may be incomplete" in rebind.context("clear", "", rows, cut=cut)) == cut
    empty = rebind.context("clear", "", [], cut=cut)
    assert ("No open TASK is assigned to you." in empty) != cut and ("may be incomplete" in empty) == cut
    assert rebind.line("clear", None, cut=cut) == "context cleared · open TASKs not read"


@pytest.mark.parametrize("second_fails", [True, False])
async def test_the_handover_reads_the_window_and_says_when_it_was_cut_short(
        monkeypatch: pytest.MonkeyPatch, second_fails: bool):
    """#1861, RT-6.60 step 6: `_rebind_tasks` on a read whose second page failed returns the open
    TASKs found and that the read was cut short; the HELLO line and the context say so. A whole
    read returns False and neither says it."""
    from fakes import WORK, FakeChat
    from window_reads import give_reach, reach_of

    me, human = "m" * 26, "h" * 26
    task = {"id": "t" * 26, "user_id": human, "message": "TASK · fix login · @agent-me",
            "channel_id": WORK, "root_id": "", "create_at": int(time.time() * 1000) - 60_000}
    ack = {**task, "id": "a" * 26, "user_id": me, "message": "ACK", "root_id": "t" * 26,
           "create_at": task["create_at"] + 1000}  # the agent took it
    chat = FakeChat(uid=me, username="agent-me", names={me: "agent-me", human: "dembaca"},
                    agents={me}, trusted={human: "dembaca"}, posts=[task, ack])
    reach = await reach_of(second_fails=second_fails)
    give_reach(chat, lambda _ch: reach)

    async def self_me(_client: object) -> identity.Me:
        return identity.Me(id=me, username="agent-me")

    monkeypatch.setattr(identity, "self_me", self_me)
    rows, cut = await server._rebind_tasks(chat, 3.0)
    assert [r["task"] for r in rows or []] == ["t" * 26] and cut == second_fails
    lines: list[str] = []

    async def bus_client() -> object:
        return chat

    async def nothing(*_a: object, **_kw: object) -> str:
        return ""

    async def hello_line(_client: object, line: str) -> None:
        lines.append(line)

    monkeypatch.setattr(server, "_bus_client", bus_client)
    for read in ("_rebind_hello", "_rebind_crown", "_rebind_asks", "_rebind_posts", "_context_cleared"):
        monkeypatch.setattr(server, read, nothing)
    monkeypatch.setattr(lease, "hello_line", hello_line)
    out = await server._rebind_handover("clear", at_prompt=False)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert lines == ["context cleared · open: " + "t" * 26 + (" · older posts not read" if second_fails else "")]
    assert ("may be incomplete" in text) == second_fails and "t" * 26 in text


async def test_an_own_open_task_from_two_days_ago_comes_back_after_clear(monkeypatch: pytest.MonkeyPatch):
    """#1862, ADR-047, RT-6.60 step 6: the hand-over after /clear reads the whole 14-day window, no
    coordinator's floor: an own open TASK from two days ago comes back."""
    from fakes import WORK, FakeChat
    from window_reads import give_reach, reach_of

    me, human = "m" * 26, "h" * 26
    floors: list[object] = []
    task = {"id": "t" * 26, "user_id": human, "message": "TASK · fix login · @agent-me",
            "channel_id": WORK, "root_id": "", "create_at": int(time.time() * 1000) - 2 * 86_400_000}
    ack = {**task, "id": "a" * 26, "user_id": me, "message": "ACK", "root_id": "t" * 26,
           "create_at": task["create_at"] + 1000}
    chat = FakeChat(uid=me, username="agent-me", names={me: "agent-me", human: "dembaca"},
                    agents={me}, trusted={human: "dembaca"}, posts=[task, ack])
    reach = await reach_of(second_fails=False)
    give_reach(chat, lambda _ch: reach)
    read = chat.posts_after_reach

    async def recorded(since_ms: int, **kw: object) -> object:
        floors.append(kw.get("floor_ms"))
        return await read(since_ms, **kw)

    chat.posts_after_reach = recorded

    async def self_me(_client: object) -> identity.Me:
        return identity.Me(id=me, username="agent-me")

    monkeypatch.setattr(identity, "self_me", self_me)
    rows, cut = await server._rebind_tasks(chat, 3.0)
    assert [r["task"] for r in rows or []] == ["t" * 26] and not cut and floors == [None]


def test_the_plugin_hooks_call_the_tool():
    """RT-6.60 steps 2 and 3: SessionEnd arms, SessionStart after `/clear` and every prompt call
    the hidden tool on the plugin's server with the hook's session id. Never for `resume`: a
    launch with --resume or --continue has that source too, before the server is connected, and
    Claude Code shows the hook as failed (#1422)."""
    hooks = json.loads((Path(__file__).resolve().parents[2] / "hooks" / "hooks.json").read_text())["hooks"]
    calls = _mcp_tool_hooks(hooks, "SessionStart") + _mcp_tool_hooks(hooks, "UserPromptSubmit")
    assert {(h["server"], h["tool"]) for h in calls} == {("plugin:choirbus:choirbus", "rebind_session")}
    sources = {h["input"]["source"] for h in calls}
    assert sources == {"${source}", rebind.PROMPT}
    assert all(h["input"]["session_id"] == "${session_id}" for h in calls)
    starts = [g.get("matcher") for g in hooks["SessionStart"] if _mcp_tool_hooks({"x": [g]}, "x")]
    assert starts == ["clear"]
    assert "session-end-arm.sh" in hooks["SessionEnd"][0]["hooks"][0]["command"]


def _mcp_tool_hooks(hooks: dict[str, Any], event: str) -> list[dict[str, Any]]:
    return [h for group in hooks.get(event, []) for h in group["hooks"] if h["type"] == "mcp_tool"]
