"""RT-6.13 step 5 (#1680): the hooks' part of closing a permission prompt at the person's next prompt.
The prompt hook says when the prompt came, and nothing for a prompt Claude Code made itself; the
PermissionRequest hook says which tool asks and whether for a subagent, and nothing else."""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import threading
import time

import pytest
from hook_rig import ROOT

from choirbus import hookapi, promptorigin

PROMPT = "hooks/turn-status.sh"
REQUEST = "hooks/permission-request.sh"


@pytest.fixture
def bodies(monkeypatch):
    """What the server gets on /v1/presence, from the real hook."""
    got = []
    real = hookapi.presence

    async def presence(client, query, body):
        got.append(dict(body))
        return await real(client, query, body)

    monkeypatch.setitem(hookapi._ROUTES, ("POST", "/v1/presence"), presence)
    return got


@pytest.fixture(autouse=True)
def fresh():
    promptorigin.forget()
    yield
    promptorigin.forget()


def _prompt(run, text):
    r = run(PROMPT, stdin=json.dumps({"session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": text}))
    assert r.code == 0 and r.stdout == ""


@pytest.mark.parametrize("text", ["go on", "  fix a < b, please", "/deploy staging"])
def test_the_persons_prompt_says_when_it_came(run, bodies, text):
    before = int(time.time())
    _prompt(run, text)
    (body,) = bodies
    assert body["state"] == "working" and type(body["prompt_at"]) is int
    assert before <= body["prompt_at"] <= time.time()


@pytest.mark.parametrize("text", [
    "<task-notification>\n<task-id>a1</task-id>\n</task-notification>",
    "<system-reminder>\n<task-notification>x</task-notification>\n</system-reminder>",
    "Another session sent a message:\n<cross-session-message from=\"x\">hi</cross-session-message>",
    "<teammate-message teammate_id=\"r\">hi</teammate-message>",
    "<channel source=\"plugin:choirbus:choirbus\" kind=\"dm\">hi</channel>", "", "  "])
def test_a_prompt_claude_code_made_itself_closes_nothing(run, bodies, text):
    """It may come in the middle of a turn, so nothing says that the turn before is over."""
    _prompt(run, text)
    (body,) = bodies
    assert body["state"] == "working" and "prompt_at" not in body


SECRET = "hunter2-in-the-call"


def _request(**more):
    return json.dumps({"session_id": "s", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                       "tool_input": {"command": f"curl -H 'X-Key: {SECRET}' https://x.example", "description": SECRET},
                       "permission_suggestions": [{"type": "addRules", "rules": [{"ruleContent": SECRET}]}], **more})


def _silent(run, stdin=None, **kw):
    """The hook ran, printed nothing on either stream and exited 0."""
    r = run(REQUEST, stdin=_request() if stdin is None else stdin, **kw)
    assert (r.code, r.stdout, r.stderr) == (0, "", "")


@pytest.mark.parametrize(("more", "who"), [
    ({}, promptorigin.MAIN), ({"agent_type": "reviewer"}, promptorigin.MAIN),
    ({"agent_id": "a1", "agent_type": "Explore"}, promptorigin.SUBAGENT)])
def test_the_request_hook_says_the_tool_and_who_asks(run, more, who):
    """`agent_type` alone is a session started with --agent: the main conversation."""
    _silent(run, _request(**more))
    assert [seen[:2] for seen in promptorigin._seen] == [("Bash", who)]


def test_the_request_hook_sends_the_tool_and_who_asks_and_nothing_else(run, wire):
    """The very bytes on the connection: nothing of the call, whose input holds a secret."""
    wire.answer = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
    _silent(run, bus=None, **wire.env)
    head, body = wire.got.split(b"\r\n\r\n", 1)
    assert head.startswith(b"POST /v1/permission/asked HTTP/1.1\r\n") and SECRET.encode() not in wire.got
    assert body == b'{"tool":"Bash","subagent":false}'


@pytest.fixture
def wire():
    """A server on 127.0.0.1 that accepts one call, keeps what it sent, and gives `answer`; without
    one it never answers."""
    class Wire:
        got, answer = b"", b""

    w, over = Wire(), threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(20)

    def serve():
        with contextlib.suppress(OSError):
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(1)
                with contextlib.suppress(TimeoutError):
                    while not w.got.endswith(b"}"):
                        w.got += conn.recv(65536)
                conn.sendall(w.answer) if w.answer else over.wait(20)

    t = threading.Thread(target=serve)
    t.start()
    w.env = {"MM_BUS_ENDPOINT": f"http://127.0.0.1:{listener.getsockname()[1]}", "MM_BUS_KEY": "k"}
    yield w
    over.set()
    listener.close()
    t.join(5)


def test_the_request_hook_is_silent_without_a_server(run):
    _silent(run, bus=None)


def test_the_request_hook_is_silent_when_nobody_listens(run):
    _silent(run, bus=None, MM_BUS_ENDPOINT="http://127.0.0.1:9", MM_BUS_KEY="k")


def test_the_request_hook_is_silent_when_the_server_refuses(run, wire):
    wire.answer = b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 9\r\nConnection: close\r\n\r\n{\"e\":\"x\"}"
    _silent(run, bus=None, **wire.env)
    assert wire.got  # it was asked


def test_the_request_hook_is_silent_when_the_server_never_answers(run, wire):
    """It gives up by itself, before the 5 s after which Claude Code would end it."""
    began = time.monotonic()
    _silent(run, bus=None, **wire.env)
    assert wire.got and time.monotonic() - began < 5


@pytest.mark.parametrize("stdin", ["not json", "", "{}", "[]", '{"tool_name": 7}', '{"tool_name": ""}'])
def test_the_request_hook_is_silent_and_sends_nothing_for_broken_input(run, stdin):
    _silent(run, stdin)
    assert not promptorigin._seen


def test_the_request_hook_is_silent_without_jq(run, tmp_path):
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("bash", "env", "cat", "dirname", "basename", "date", "curl", "sed", "grep", "tr", "head", "id", "stat"):
        if found := shutil.which(name):
            (tools / name).symlink_to(found)
    _silent(run, PATH=str(tools))
    assert not promptorigin._seen


def test_hooks_json_runs_it_where_it_can_decide_nothing():
    """`async`: Claude Code ignores whatever such a hook answers, and does not wait for it."""
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())
    ((entry,),) = (e["hooks"] for e in hooks["hooks"]["PermissionRequest"])
    assert entry["command"].endswith('/hooks/permission-request.sh"') and entry["async"] is True
