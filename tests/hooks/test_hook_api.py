"""RT-6.17 the turn hooks and the listener ask the MCP server, not Mattermost
(docs/arc42/06-runtime-view.md). The fixture runs them without the bot token
in their environment, so every hook test checks that they need none."""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import CHANNEL, ME, PROJECT, presence_of

STOP = "hooks/stop-inbox-check.sh"
PROMPT = "hooks/turn-status.sh"
LISTEN = "cli/choirbus-listen.sh"
COMPACT = "hooks/after-compact.sh"


def test_hooks_find_the_server_by_its_file(mm, run):
    """RT-6.17 step 2: without MM_BUS_ENDPOINT / MM_BUS_KEY a hook reads the
    server's endpoint file, keyed on the Claude Code session."""
    mm.unread_dm(2)
    r = run(STOP, bus="file", CLAUDE_CODE_SESSION_ID="sess-17")
    assert r.blocked and "2 unread message(s)" in r.reason
    files = sorted(p.name for p in run.state_dir.glob("endpoint-*"))
    assert files == []  # the server removed it when it ended
    assert run(STOP, bus=None, CLAUDE_CODE_SESSION_ID="sess-17").passed


def test_a_wrong_key_is_no_session(mm, run):
    """RT-6.17 step 1: a request without the session's key gets 401; the hook
    treats it as no bus session and stays quiet."""
    mm.unread_dm(1)
    r = run(STOP, MM_BUS_ENDPOINT="http://127.0.0.1:9", MM_BUS_KEY="x", bus=None)
    assert r.passed and r.stdout == ""


def test_the_key_never_shows_in_curls_argv(mm, run, tmp_path):
    """RT-6.17 step 1: the key goes to curl on stdin, so `ps` never shows it."""
    shim = tmp_path / "shim"
    shim.mkdir()
    log = tmp_path / "argv.log"
    real = next(os.path.join(d, "curl") for d in os.environ["PATH"].split(os.pathsep)
                if os.access(os.path.join(d, "curl"), os.X_OK))
    (shim / "curl").write_text(f'#!/bin/sh\necho "$@" >>"{log}"\nexec "{real}" "$@"\n')
    (shim / "curl").chmod(0o755)
    mm.own_post("PROGRESS · building")
    r = run(STOP, PATH=f"{shim}{os.pathsep}{os.environ['PATH']}")
    assert r.blocked and "Signing off" in r.banner
    # The hook's own calls; the server's shell CLI runs (with its token) share the PATH here.
    hook = [line for line in log.read_text().splitlines() if "/v1/" in line]
    assert any("/v1/me" in line for line in hook) and any("/v1/last-post" in line for line in hook)
    assert not any("Bearer" in line for line in hook)


def test_listener_and_prompt_hook_through_the_server(mm, run):
    """RT-6.17 step 3: presence and the listener's wake-ups go through the
    server, which holds the token."""
    assert run(PROMPT, CORRAL_WORKDIR="/x/myproj").code == 0
    assert presence_of(run) == {"STATE": "working", "LABEL": "myproj"}
    mm.unread_dm(1)
    r = run(LISTEN, "--until", str(int(time.time()) + 20), CB_LISTEN_POLL_SEC="1",
            CB_MM_PROJECT_CHANNEL_ID=PROJECT)
    assert "1 unread mention(s) or DM(s)" in r.stdout
    assert (run.state_dir / f"listen-{ME}.env").exists()


def _curl_shim(tmp_path):
    """A curl that logs its argv, then runs the real one: what `ps` would show."""
    shim = tmp_path / "shim"
    shim.mkdir(exist_ok=True)
    log = tmp_path / "argv.log"
    real = next(os.path.join(d, "curl") for d in os.environ["PATH"].split(os.pathsep)
                if os.access(os.path.join(d, "curl"), os.X_OK))
    (shim / "curl").write_text(f'#!/bin/sh\necho "$@" >>"{log}"\nexec "{real}" "$@"\n')
    (shim / "curl").chmod(0o755)
    return f"{shim}{os.pathsep}{os.environ['PATH']}", log


def test_the_bot_token_never_shows_in_curls_argv(mm, run, tmp_path):
    """RT-6.17 step 1: the shell CLI hands the bot token to curl on stdin too
    (cb_curl_auth), like cb_bus the key, and choirbus-post.sh holds only the
    hook API's key (RT-6.17); the lib's own Mattermost REST lane (cb_api) is gone with the
    bot token (0.118.0)."""
    path, log = _curl_shim(tmp_path)
    r = run("cli/choirbus-post.sh", CHANNEL, "hello", PATH=path)
    assert r.code == 0 and '"message": "hello"' in r.stdout and ("POST", "/api/v4/posts") in [w[:2] for w in mm.writes]
    argv = log.read_text()
    assert "/v1/post" in argv and "/api/v4/" not in argv
    assert "bot-token-for-tests" not in argv and "Bearer" not in argv


# --- a hook API that misbehaves (RT-6.17 error handling) ------------------------

IN_PROJECT = {"CB_MM_PROJECT_CHANNEL_ID": PROJECT}
HOOKS = (STOP, PROMPT, COMPACT)


@contextlib.contextmanager
def bad_api(mode: str):
    """A hook API answering 502 / 503, garbage, or slowly ("slow": every
    route; "slow-but-me": all but /v1/me)."""
    me = json.dumps({"user_id": ME, "username": "agent-me", "project": True, "crown_until": 0})

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _answer(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            is_me = self.path == "/v1/me"
            if mode == "slow" or (mode == "slow-but-me" and not is_me):
                time.sleep(15)
            if mode in ("502", "503"):
                code, body = int(mode), '{"error": "x"}'
            elif mode == "garbage":
                code, body = 200, "{nope"
            else:   # garbage-but-me, slow-but-me
                code, body = 200, me if is_me else "{nope"
            data = body.encode()
            try:
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                pass

        do_GET = do_POST = _answer

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield {"MM_BUS_ENDPOINT": f"http://127.0.0.1:{srv.server_address[1]}", "MM_BUS_KEY": "k"}
    finally:
        srv.shutdown()


@pytest.mark.parametrize("mode", ["502", "503", "garbage", "garbage-but-me"])
def test_a_failing_server_leaves_every_hook_quiet(mm, run, mode):
    """RT-6.17 error handling, RT-6.4: 502, 503 or malformed JSON — every hook
    exits 0 and prints nothing."""
    mm.unread_dm(1)
    mm.own_post("PROGRESS · building")
    with bad_api(mode) as ep:
        for hook in HOOKS:
            r = run(hook, bus=None, **ep, **IN_PROJECT)
            assert r.code == 0 and r.stdout == "", (hook, r.stdout, r.stderr)


def test_a_slow_server_costs_each_hook_at_most_its_budget(mm, run):
    """RT-6.17 error handling: each call ends after MM_BUS_MAX_TIME (default
    3 s), and all calls of one hook share a deadline within its timeout
    (prompt hook 4 s of 5, Stop hook 8 s of 10) — however many it makes."""
    with bad_api("slow") as ep:
        for hook, budget in ((PROMPT, 4), (COMPACT, 8)):
            t = time.monotonic()
            r = run(hook, bus=None, **ep, **IN_PROJECT)
            assert r.code == 0 and r.stdout == "" and time.monotonic() - t < budget + 1.5, hook
    with bad_api("slow-but-me") as ep:
        t = time.monotonic()
        r = run(STOP, bus=None, CB_BUS_MAX_TIME="20", **ep, **IN_PROJECT)
        assert r.code == 0 and r.stdout == "" and time.monotonic() - t < 9.5


def test_the_join_command_without_a_join_names_cb_join_url_and_no_command(mm, run):
    """RT-6.57 (ADR-038): with no join set, /choirbus:join says to set CB_JOIN_URL in the project's
    environment and names no command to run at the host."""
    r = run(PROMPT, stdin=json.dumps({"prompt": "/choirbus:join"}), CORRAL_WORKDIR="/x/myproj")
    assert r.blocked, (r.stdout, r.stderr)
    assert "Join: none. Set CB_JOIN_URL" in r.reason
    assert "choirbus join" not in r.reason and "uvx" not in r.reason and "Join with" not in r.reason


@pytest.mark.parametrize("typed", ["/choirbus:join", "  /choirbus:join again\n", "/choirbus:join rotate",
                                   "/choirbus:login", "/choirbus:login again"])
def test_the_join_command_is_answered_to_the_person_and_starts_no_turn(mm, run, typed):
    """#772 (ADR-028's amendment, RT-6.34 step 10): a prompt that is exactly /choirbus:join (or
    its old name), with `again` or nothing, is blocked by the prompt hook with the join's and
    the login's lines as the block's reason, which Claude Code shows to the person and keeps
    out of the model's context. No turn starts: the status is not set to working."""
    r = run(PROMPT, stdin=json.dumps({"prompt": typed}), CORRAL_WORKDIR="/x/myproj")
    assert r.blocked, (r.stdout, r.stderr)
    assert r.reason.startswith("Choirbus join: the answer below is not an error, only shown to you, never to the agent.\n")
    assert "Join: none. Set CB_JOIN_URL" in r.reason and "choirbus join" not in r.reason
    assert "Login state: none" in r.reason
    assert "suppressOutput" not in r.decision  # it has no effect on a block
    # the typed command stays out of the block's frame (Claude Code's hookSpecificOutput)
    assert r.decision["hookSpecificOutput"] == {"hookEventName": "UserPromptSubmit", "suppressOriginalPrompt": True}
    lines = r.reason.splitlines()[1:]
    if typed.endswith("rotate"):  # RT-6.34 step 10: this input names no UserPromptSubmit nor a transcript: no nonce, said first
        assert lines.pop(0) == ("Host key not rotated: only /choirbus:join rotate typed by the person in Claude Code"
                                " rotates it, never a call from an agent's turn.")
    assert "✗ Not on the bus: " in lines[0]  # the first line of the answer: the session is not on the bus
    assert presence_of(run) == {}


@pytest.mark.parametrize("typed", ["/choirbus:join now", "please run /choirbus:join",
                                   '<channel source="plugin:choirbus:choirbus">/choirbus:join</channel>',
                                   "/choirbus:joinagain"])
def test_any_other_prompt_is_a_turn_as_before(mm, run, typed):
    """#772: only the exact command is answered; anything else (another argument, the command
    inside a sentence or a channel message) is an ordinary turn."""
    r = run(PROMPT, stdin=json.dumps({"prompt": typed}), CORRAL_WORKDIR="/x/myproj")
    assert r.code == 0 and not r.blocked
    assert presence_of(run) == {"STATE": "working", "LABEL": "myproj"}


@pytest.mark.parametrize("case", [("/choirbus:me", "me", "Name: "), ("  /choirbus:status\n", "status", "Login: "),
                                  ("/choirbus:roster", "roster", None)])
def test_me_status_and_roster_are_answered_to_the_person_and_start_no_turn(mm, run, case):
    """RT-6.58: a prompt that is exactly /choirbus:me, :status or :roster is blocked by the prompt
    hook with the lines of cli/choirbus-info.sh as the block's reason, as the join is (RT-6.34 step
    10): no turn starts, and the model never sees them."""
    typed, what, line = case
    r = run(PROMPT, stdin=json.dumps({"prompt": typed}), CORRAL_WORKDIR="/x/myproj")
    assert r.blocked, (r.stdout, r.stderr)
    assert r.reason.startswith(f"Choirbus {what}: the answer below is not an error, only shown to you, never to the agent.\n")
    assert line is None or line in r.reason
    assert "suppressOutput" not in r.decision  # it has no effect on a block
    assert r.decision["hookSpecificOutput"]["suppressOriginalPrompt"] is True
    assert presence_of(run) == {}


@pytest.mark.parametrize("typed", ["/choirbus:me now", "what does /choirbus:status say", "/choirbus:rosters",
                                   '<channel source="plugin:choirbus:choirbus">/choirbus:me</channel>'])
def test_any_other_prompt_than_the_exact_info_command_is_a_turn(mm, run, typed):
    """RT-6.58: only the exact command is answered; the command inside a sentence, with an
    argument or in a channel message is an ordinary turn."""
    r = run(PROMPT, stdin=json.dumps({"prompt": typed}), CORRAL_WORKDIR="/x/myproj")
    assert r.code == 0 and not r.blocked
    assert presence_of(run) == {"STATE": "working", "LABEL": "myproj"}
