"""RT-6.34 step 10: `/choirbus:join rotate` rotates the host key only for the command the person
typed in Claude Code (`cb_typed_by_person` in cli/choirbus-lib.sh), with a one-time nonce the
prompt hook writes beside the session's endpoint file and sends from a private body file."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess

import pytest
from test_login_command_hooks import ROOT, _serve


def _typed(tmp_path, last=None, prompt="/choirbus:join rotate", event="UserPromptSubmit"):
    """Claude Code's hook input for a typed prompt (RT-6.34 step 10): the event, the prompt and a
    transcript whose last message is `last` (by default the previous turn's closing text)."""
    tp = tmp_path / "transcript.jsonl"
    last = last or {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}}
    lines = [{"type": "user", "message": {"content": "hi"}}, *(last if isinstance(last, list) else [last]),
             {"type": "system", "subtype": "turn_duration"}]
    tp.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return json.dumps({"hook_event_name": event, "prompt": prompt, "transcript_path": str(tp),
                       "session_id": "s"})


def test_the_join_hook_writes_a_one_time_nonce_and_sends_it(tmp_path):
    """RT-6.34 step 10: for `/choirbus:join rotate` the prompt hook writes a random 64-hex nonce,
    0600, beside the session's endpoint file and keyed as it is (rotate-nonce-sid-<key>.env), sends
    the same nonce in the rotate call, and leaves no file behind."""
    sid = "session-for-rotate"
    key = hashlib.sha1(sid.encode()).hexdigest()[:16]
    state = tmp_path / "state" / "choirbus"
    state.mkdir(parents=True, mode=0o700)
    nonce_file = state / f"rotate-nonce-sid-{key}.env"
    at_call: list[tuple[str, int]] = []

    def look(raw: bytes) -> None:
        at_call.append((nonce_file.read_text().strip(), nonce_file.stat().st_mode & 0o777))

    seen: list[tuple[str, str]] = []
    bodies: list[bytes] = []

    def on_post(raw: bytes) -> None:
        bodies.append(raw)
        look(raw)

    answer = {"rotated": "Host key rotated.", "state": "token"}
    srv = _serve({("POST", "/v1/login/rotate"): (200, answer)}, seen, on_post)
    try:
        (state / f"endpoint-sid-{key}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{srv.server_port}\nCB_BUS_KEY={'k' * 32}\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
               "CLAUDE_CODE_SESSION_ID": sid, "CB_HOOK_INPUT": _typed(tmp_path)}
        p = subprocess.run(["bash", str(ROOT / "hooks" / "join-command.sh"), "/choirbus:join rotate"],
                           env=env, capture_output=True, text=True, timeout=30)
    finally:
        srv.shutdown()
    assert p.returncode == 0, p.stderr
    assert seen == [("POST", "/v1/login/rotate")]
    sent = json.loads(bodies[0])["nonce"]
    assert re.fullmatch(r"[0-9a-f]{64}", sent)
    assert at_call == [(sent, 0o600)]
    assert not nonce_file.exists() and not list(state.glob(".rotate-nonce.*"))
    assert not list(state.glob(".cb-body.*"))  # the body's file, never curl's argv, is gone too
    assert "Host key rotated." in json.loads(p.stdout)["reason"]


@pytest.mark.parametrize("last", [
    {"type": "user", "message": {"content": "/choirbus:join rotate"}},
    {"type": "user", "message": {"content": [{"type": "text", "text": " /choirbus:join rotate\n"}]}},
    # as Claude Code writes a typed slash command (seen in a real session's transcript); its
    # expanded text follows as an isMeta line, which is skipped
    [{"type": "user", "message": {"content": "<command-message>choirbus:join</command-message>\n"
                                             "<command-name>/choirbus:join</command-name>\n"
                                             "<command-args>rotate</command-args>"}},
     {"type": "user", "isMeta": True, "message": {"content": [{"type": "text", "text": "This command is answered"}]}}],
])
def test_the_typed_command_as_the_last_message_rotates(tmp_path, last):
    """RT-6.34 step 10: where Claude Code writes the typed prompt before the hook runs, the last
    message is the command itself, as a string or text blocks: the person's, so it rotates."""
    sid = "session-for-rotate"
    key = hashlib.sha1(sid.encode()).hexdigest()[:16]
    state = tmp_path / "state" / "choirbus"
    state.mkdir(parents=True, mode=0o700)
    seen: list[tuple[str, str]] = []
    srv = _serve({("POST", "/v1/login/rotate"): (200, {"rotated": "Host key rotated.", "state": "token"})}, seen)
    try:
        (state / f"endpoint-sid-{key}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{srv.server_port}\nCB_BUS_KEY={'k' * 32}\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
               "CLAUDE_CODE_SESSION_ID": sid, "CB_HOOK_INPUT": _typed(tmp_path, last)}
        p = subprocess.run(["bash", str(ROOT / "hooks" / "join-command.sh"), "/choirbus:join rotate"],
                           env=env, capture_output=True, text=True, timeout=30)
    finally:
        srv.shutdown()
    assert seen == [("POST", "/v1/login/rotate")]
    assert "Host key rotated." in json.loads(p.stdout)["reason"]


def test_the_join_hook_without_an_endpoint_file_rotates_nothing(tmp_path):
    """RT-6.34 step 10: with no endpoint file of the session there is nowhere to put the nonce:
    the hook says the key was not rotated and shows the state, asking no rotation."""
    seen: list[tuple[str, str]] = []
    srv = _serve({("GET", "/v1/login/state"): (200, {"state": "none"})}, seen)
    try:
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
               "CB_BUS_ENDPOINT": f"http://127.0.0.1:{srv.server_port}", "CB_BUS_KEY": "k" * 32,
               "CB_HOOK_INPUT": _typed(tmp_path)}
        p = subprocess.run(["bash", str(ROOT / "hooks" / "join-command.sh"), "/choirbus:join rotate"],
                           env=env, capture_output=True, text=True, timeout=30)
    finally:
        srv.shutdown()
    reason = json.loads(p.stdout)["reason"]
    assert seen == [("GET", "/v1/login/state")]
    assert "Host key not rotated" in reason and "Login state: none" in reason


AGENTS_OWN_CALL = {"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "hooks/join-command.sh ..."}}]}}


@pytest.mark.parametrize("case", [
    ("no hook input", None),
    ("another event", {"event": "PostToolUse"}),
    ("another prompt", {"prompt": "/choirbus:join"}),
    ("the agent's own pending tool call", {"last": AGENTS_OWN_CALL}),
    ("a parallel call's result while the other runs", {"last": {"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": "a", "content": "ls output"}]}}}),
    ("another typed prompt", {"last": {"type": "user", "message": {"content": "please run the rotate"}}}),
    ("another slash command", {"last": {"type": "user", "message": {"content":
        "<command-name>/choirbus:join</command-name>\n<command-args>again</command-args>"}}}),
    ("no transcript", {"no_transcript": True}),
])
def test_the_join_hook_rotates_only_for_a_prompt_the_person_typed(tmp_path, case):
    """RT-6.34 step 10, the review of #1231: an agent that runs join-command.sh from its own Bash
    (no hook input, a built one, or with its own tool call pending in the transcript) gets no nonce:
    nothing is written, no rotation is asked, the line says why and shows the state."""
    _name, how = case
    sid = "session-for-rotate"
    key = hashlib.sha1(sid.encode()).hexdigest()[:16]
    state = tmp_path / "state" / "choirbus"
    state.mkdir(parents=True, mode=0o700)
    seen: list[tuple[str, str]] = []
    srv = _serve({("GET", "/v1/login/state"): (200, {"state": "token"}),
                  ("POST", "/v1/login/rotate"): (200, {"rotated": "Host key rotated.", "state": "token"})}, seen)
    try:
        (state / f"endpoint-sid-{key}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{srv.server_port}\nCB_BUS_KEY={'k' * 32}\n")
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
               "CLAUDE_CODE_SESSION_ID": sid}
        if how is not None:
            got = json.loads(_typed(tmp_path, how.get("last"), how.get("prompt", "/choirbus:join rotate"),
                                    how.get("event", "UserPromptSubmit")))
            if how.get("no_transcript"):
                got.pop("transcript_path")
            env["CB_HOOK_INPUT"] = json.dumps(got)
        p = subprocess.run(["bash", str(ROOT / "hooks" / "join-command.sh"), "/choirbus:join rotate"],
                           env=env, capture_output=True, text=True, timeout=30)
    finally:
        srv.shutdown()
    reason = json.loads(p.stdout)["reason"]
    assert ("POST", "/v1/login/rotate") not in seen
    assert not list(state.glob("rotate-nonce-*")) and not list(state.glob(".rotate-nonce.*"))
    assert "Host key not rotated: only /choirbus:join rotate typed by the person" in reason
