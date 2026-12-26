"""RT-6.13 step 5 (#1680): the hooks' part of closing a permission prompt at the person's next prompt.
The prompt hook says when the prompt came, and nothing for a prompt Claude Code made itself; the
PermissionRequest hook says which tool asks and whether for a subagent, and nothing else."""

from __future__ import annotations

import json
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


def _request(**more):
    return json.dumps({"session_id": "s", "hook_event_name": "PermissionRequest", "tool_name": "Bash",
                       "tool_input": {"command": "cat secret-file"}, **more})


@pytest.mark.parametrize(("more", "who"), [
    ({}, promptorigin.MAIN), ({"agent_type": "reviewer"}, promptorigin.MAIN),
    ({"agent_id": "a1", "agent_type": "Explore"}, promptorigin.SUBAGENT)])
def test_the_request_hook_says_the_tool_and_who_asks(run, more, who):
    """`agent_type` alone is a session started with --agent: the main conversation."""
    r = run(REQUEST, stdin=_request(**more))
    assert (r.code, r.stdout, r.stderr) == (0, "", "")
    assert [seen[:2] for seen in promptorigin._seen] == [("Bash", who)]


def test_the_request_hook_sends_nothing_of_the_call(run, monkeypatch):
    got = []

    async def asked(client, query, body):
        got.append(body)
        return 200, {}

    monkeypatch.setitem(hookapi._ROUTES, ("POST", "/v1/permission/asked"), asked)
    run(REQUEST, stdin=_request())
    assert got == [{"tool": "Bash", "subagent": False}]


@pytest.mark.parametrize(("stdin", "bus"), [("not json", "env"), ("{}", "env"), (_request(), None)])
def test_the_request_hook_fails_open(run, stdin, bus):
    r = run(REQUEST, stdin=stdin, bus=bus)
    assert (r.code, r.stdout) == (0, "") and not promptorigin._seen


def test_hooks_json_runs_it_where_it_can_decide_nothing():
    """`async`: Claude Code ignores whatever such a hook answers, and does not wait for it."""
    hooks = json.loads((ROOT / "hooks" / "hooks.json").read_text())
    ((entry,),) = (e["hooks"] for e in hooks["hooks"]["PermissionRequest"])
    assert entry["command"].endswith('/hooks/permission-request.sh"') and entry["async"] is True
