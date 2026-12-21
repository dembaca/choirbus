"""RT-6.34 step 10: the login command (`commands/login.md`) and its script, cli/choirbus-login.sh.

What counts is what the script prints: the named fields of the server's answer, never the
answer itself, so a token or a device code the answer might carry never reaches the terminal."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "cli" / "choirbus-login.sh"
COMMAND = ROOT / "commands" / "login.md"
JOIN = ROOT / "commands" / "join.md"

WAITING = {"state": "waiting", "reason": "waiting for the device login: the link and the code are at this machine",
           "by": "link", "link": "https://kc.example/realms/bus/device",
           "code": "BCDF-GHJK", "expires_in": 500}
# Keys a server must never send, and the script must never print even if one did.
EXTRA = {"access_token": "acc-" + "x" * 40, "refresh_token": "ref-" + "y" * 40,
         "device_code": "dev-" + "z" * 40, "token": "tok-" + "w" * 40}


def _serve(answers: dict[tuple[str, str], tuple[int, dict]], seen: list[tuple[str, str]],
           on_post: Callable[[bytes], None] | None = None) -> HTTPServer:
    class Stub(BaseHTTPRequestHandler):
        def _answer(self) -> None:
            seen.append((self.command, self.path))
            status, body = answers.get((self.command, self.path), (404, {"error": "no such route"}))
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            self._answer()

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            if on_post:
                on_post(raw)
            self._answer()

        def log_message(self, *_args: object) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _run(tmp_path: Path, endpoint: str, *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    """The script with `extra` in its environment; `sid` there is CLAUDE_CODE_SESSION_ID."""
    sid = extra.pop("sid", "")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"), **extra}
    if endpoint:  # "": no endpoint at all, as a session whose server never started
        env |= {"CB_BUS_ENDPOINT": endpoint, "CB_BUS_KEY": "k" * 32}
    if sid:
        env["CLAUDE_CODE_SESSION_ID"] = sid
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True,
                          timeout=30)


def _with(tmp_path: Path, answers: dict, *args: str) -> tuple[subprocess.CompletedProcess[str], list]:
    seen: list[tuple[str, str]] = []
    srv = _serve(answers, seen)
    try:
        return _run(tmp_path, f"http://127.0.0.1:{srv.server_port}", *args), seen
    finally:
        srv.shutdown()


def test_without_a_server_it_exits_3_with_a_plain_sentence(tmp_path):
    p = _run(tmp_path, "http://127.0.0.1:1")
    assert p.returncode == 3
    assert p.stdout.splitlines()[0] == "No MCP server of this session answers, so its login state is not known here."


def test_a_server_that_never_started_names_one_cause_in_one_line(tmp_path):
    """RT-6.34, RT-6.57, #881: no server and no start report: one line with the one cause found and
    its one fix, linking the list of all causes; no list of guesses, nothing of a last start."""
    p = _run(tmp_path, "", sid="never")
    assert p.returncode == 3 and "Last start" not in p.stdout
    [cause] = [line for line in p.stdout.splitlines() if line.startswith("Cause: ")]
    assert "no choirbus server answers in this session: /mcp, choose choirbus, reconnect" in cause
    assert cause.endswith("docs/join.md#when-the-session-has-no-mcp-server).")
    assert "Most likely causes" not in p.stdout and "/plugin" not in p.stdout
    assert p.stderr == ""  # the explanation's line is replaced by the cause


def _ps_works() -> bool:
    try:
        return subprocess.run(["ps", "-o", "args=", "-p", str(os.getpid())], capture_output=True,
                              timeout=10).returncode == 0
    except OSError:
        return False


@pytest.mark.skipif(not _ps_works(), reason="ps cannot look at processes here (a sandbox): the cause is skipped")
def test_a_harness_started_with_strict_mcp_config_is_named_first(tmp_path):
    """RT-6.57: a parent process's command line names --strict-mcp-config."""
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
           "CLAUDE_CODE_SESSION_ID": "never"}
    p = subprocess.run(["bash", "-c", 'bash "$0"; exit $?', str(SCRIPT), "--strict-mcp-config"], env=env,
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 3
    assert "Cause: Claude Code was started with --strict-mcp-config" in p.stdout


def test_without_uv_the_cause_is_uv(tmp_path):
    import shutil

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "jq", "ps", "tr", "cut", "date", "stat", "find", "wc", "id", "dirname", "cat",
                 "sha1sum", "shasum", "head", "sed", "grep"):
        if found := shutil.which(tool):
            (bin_dir / tool).symlink_to(found)
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
           "CLAUDE_CODE_SESSION_ID": "never"}
    p = subprocess.run([str(bin_dir / "bash"), str(SCRIPT)], env=env, capture_output=True, text=True, timeout=30)
    assert "Cause: uv and uvx are not on the PATH" in p.stdout


def test_a_server_of_this_workspace_under_another_session_is_named(tmp_path):
    """RT-6.57: after /clear or a resume the workspace's server serves another session's tie."""
    import hashlib

    ws = tmp_path / "ws"
    ws.mkdir()
    d = tmp_path / "state" / "choirbus"
    d.mkdir(parents=True)
    key = hashlib.sha1(str(ws.resolve()).encode()).hexdigest()[:16]
    (d / f"endpoint-{key}.env").write_text("CB_BUS_ENDPOINT=http://127.0.0.1:1\nCB_BUS_KEY=" + "k" * 32
                                            + "\nCB_TIE=opencode:abc\n")
    p = _run(tmp_path, "", CLAUDE_PROJECT_DIR=str(ws))
    assert "Cause: a choirbus server of this workspace runs under another session id: after /clear or a resume" in p.stdout


def test_a_server_that_is_there_but_does_not_answer_is_not_told_it_never_started(tmp_path):
    """An endpoint that answers nothing (000) is a stale or dead server, not one that never
    started: it deletes its start report after a good start, so the missing report proves nothing."""
    p = _run(tmp_path, "http://127.0.0.1:1", sid="dead")
    assert p.returncode == 3 and "never started" not in p.stdout
    assert "Cause: no choirbus server answers in this session: /mcp, choose choirbus, reconnect" in p.stdout


def test_a_server_with_a_start_report_does_not_say_it_never_started(tmp_path):
    import time

    _start_file(tmp_path, [{"stage": "login", "why": "refused", "step": "restart", "at": int(time.time()),
                            "count": 1, "key": ""}], sid="ran")
    p = _run(tmp_path, "http://127.0.0.1:1", sid="ran")
    assert "Last start" in p.stdout and "never started" not in p.stdout


def test_it_prints_only_the_named_fields(tmp_path):
    p, seen = _with(tmp_path, {("GET", "/v1/login/state"): (200, {**WAITING, **EXTRA})})
    assert p.returncode == 0, p.stderr
    assert seen == [("GET", "/v1/login/state")]
    assert p.stdout.splitlines() == [
        "Login state: waiting",
        "Reason: waiting for the device login: the link and the code are at this machine",
        "Approve at: this machine (the device login)",
        "Link: https://kc.example/realms/bus/device",
        "Code: BCDF-GHJK",
        "To approve: open the link, log in and type the code.",
        "Good for: 500 s",
    ]
    for value in EXTRA.values():
        assert value not in p.stdout + p.stderr


def test_again_posts_and_prints_the_state_after_it(tmp_path):
    answer = {"state": "cooling", "reason": "the last approval was declined; a new one can start in 61 s",
              "again_in": 61, **EXTRA}
    p, seen = _with(tmp_path, {("POST", "/v1/login/again"): (200, answer)}, "again")
    assert p.returncode == 0, p.stderr
    assert seen == [("POST", "/v1/login/again")]
    assert p.stdout.splitlines() == [
        "Login state: cooling",
        "Reason: the last approval was declined; a new one can start in 61 s",
        "New approval possible in: 61 s",
    ]
    assert not any(v in p.stdout for v in EXTRA.values())


NONCE = "ab" * 32


def test_rotate_posts_the_nonce_and_prints_what_it_did_first(tmp_path):
    """RT-6.34 step 10: `rotate`, as join-command.sh runs it with the nonce it wrote, asks the
    server's rotate route with that nonce and prints its line before the state."""
    answer = {"rotated": "Host key rotated: restart every agent on it.", "state": "token",
              "reason": "a token is held", **EXTRA}
    seen: list[tuple[str, str]] = []
    bodies: list[bytes] = []
    srv = _serve({("POST", "/v1/login/rotate"): (200, answer)}, seen, bodies.append)
    try:
        p = _run(tmp_path, f"http://127.0.0.1:{srv.server_port}", "rotate", CB_LOGIN_ROTATE_NONCE=NONCE)
    finally:
        srv.shutdown()
    assert p.returncode == 0, p.stderr
    assert seen == [("POST", "/v1/login/rotate")] and json.loads(bodies[0]) == {"nonce": NONCE}
    assert p.stdout.splitlines()[:2] == ["Host key rotated: restart every agent on it.", "Login state: token"]
    assert not any(v in p.stdout for v in EXTRA.values())


@pytest.mark.parametrize("nonce", [None, "", "x" * 64, NONCE[:-2]])
def test_the_script_offers_no_rotate_of_its_own(tmp_path, nonce):
    """RT-6.34 step 10: a new host key is the person's typed /choirbus:join rotate; the script
    with `rotate` and no nonce from the prompt hook asks nothing and says so, and its usage line
    names no rotate."""
    extra = {} if nonce is None else {"CB_LOGIN_ROTATE_NONCE": nonce}
    seen: list[tuple[str, str]] = []
    srv = _serve({}, seen)
    try:
        p = _run(tmp_path, f"http://127.0.0.1:{srv.server_port}", "rotate", **extra)
    finally:
        srv.shutdown()
    assert p.returncode == 2 and seen == []
    assert "/choirbus:join rotate" in p.stderr
    usage = _run(tmp_path, "", "nope")
    assert usage.returncode == 2 and usage.stderr.rstrip().endswith("choirbus-login.sh [again]")
    assert "choirbus-login.sh rotate" not in SCRIPT.read_text()


def test_a_refused_rotation_prints_why_and_fails(tmp_path):
    """RT-6.34 step 10: the server's 403 for a missing or wrong nonce is printed as the state is,
    its `rotated` line first, and the script exits 1."""
    answer = {"error": "rotate needs the person's /choirbus:join rotate", "state": "token",
              "rotated": "Host key not rotated: no proof (wrong)."}
    seen: list[tuple[str, str]] = []
    srv = _serve({("POST", "/v1/login/rotate"): (403, answer)}, seen)
    try:
        p = _run(tmp_path, f"http://127.0.0.1:{srv.server_port}", "rotate", CB_LOGIN_ROTATE_NONCE=NONCE)
    finally:
        srv.shutdown()
    assert p.returncode == 1
    assert p.stdout.splitlines()[:2] == ["Host key not rotated: no proof (wrong).", "Login state: token"]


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


def test_again_without_a_login_says_so_and_fails(tmp_path):
    answer = {"error": "no NATS login in this session", "state": "none",
              "reason": "no NATS login runs in this session"}
    p, _ = _with(tmp_path, {("POST", "/v1/login/again"): (503, answer)}, "again")
    assert p.returncode == 1
    assert p.stdout.splitlines() == ["Login state: none", "Reason: no NATS login runs in this session"]


def test_a_link_or_code_that_fails_the_check_is_left_out(tmp_path):
    odd = {**WAITING, "link": "javascript:alert(1)", "code": "BCDF GHJK\nrm -rf", "reason": "a\u0007b\nc"}
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, odd)})
    assert p.returncode == 0
    assert "Link:" not in p.stdout and "Code:" not in p.stdout and "\x07" not in p.stdout
    assert "Reason: abc" in p.stdout


@pytest.mark.parametrize("source", ["env", "file"])
def test_a_refused_join_prints_its_reason_and_no_command(tmp_path, source):
    """RT-6.57 (ADR-038): a refused join prints its reason and no command for the host, even
    where an older server still sends one (`line`) or names the join file as its source."""
    join = {"source": source, "reason": "the owner is not the responsible human",
            "line": "uvx --no-config --from 'git+https://x@v1#subdirectory=mcp' choirbus join '<url>'"}
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, {"state": "none", "join": join})})
    assert p.returncode == 0
    assert "Join refused: the owner is not the responsible human" in p.stdout
    assert "choirbus join" not in p.stdout and "uvx" not in p.stdout and "join file" not in p.stdout


def test_an_answer_without_a_state_is_an_error(tmp_path):
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, {"access_token": EXTRA["access_token"]})})
    assert p.returncode == 1 and p.stdout == ""
    assert EXTRA["access_token"] not in p.stderr


def test_a_wrong_argument_is_a_usage_error(tmp_path):
    p = _run(tmp_path, "http://127.0.0.1:1", "now")
    assert p.returncode == 2 and "usage" in p.stderr


def test_the_commands_run_nothing_and_leave_the_answer_to_the_hook():
    """#772 (ADR-028's amendment, RT-6.34 step 10): /choirbus:join and its old name are answered
    by the prompt hook (hooks/join-command.sh), to the person alone. The command files run
    nothing: no allowed tool, no `!` expansion, no script, so a model that reads them (the hook
    did not answer) cannot bring the link or the code into its context; the model may not start
    them on its own either."""
    for command in (JOIN, COMMAND):
        text = command.read_text()
        head, _, body = text.removeprefix("---\n").partition("\n---\n")
        keys = {line.split(":", 1)[0] for line in head.splitlines() if ":" in line}
        assert {"description", "argument-hint", "disable-model-invocation"} <= keys, command
        assert "allowed-tools" not in keys and "disable-model-invocation: true" in head
        assert "!`" not in text and "$ARGUMENTS" not in body and "choirbus-login.sh\"" not in body
        assert "Run nothing" in body and "RT-6.34" in body and "Never" in body
    assert "/choirbus:join" in COMMAND.read_text()  # the old name points to the new one
    assert os.access(SCRIPT, os.X_OK)

VECTORS = ROOT / "tests" / "vectors" / "login-lines.json"
CASES = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_script_prints_the_shared_lines(tmp_path, case):
    """RT-6.34 step 10, #555: the script, the OpenCode plugin and the pi extension print the
    same lines for the same answer (tests/vectors/login-lines.json)."""
    status = case.get("status", 200)
    p, _seen = _with(tmp_path, {("GET", "/v1/login/state"): (status, case["body"])})
    if case["lines"] is None:
        assert p.returncode == 1 and p.stdout == "", (p.stdout, p.stderr)
    else:
        # A 503 prints the state all the same and exits 1, as the server has no login running.
        assert p.returncode == (0 if status == 200 else 1), p.stderr
        assert p.stdout.splitlines() == case["lines"]


def _start_file(tmp_path: Path, rows: list[dict], sid: str = "") -> None:
    import hashlib
    import json as _json

    d = tmp_path / "state" / "choirbus"
    d.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(sid.encode()).hexdigest()[:16]
    (d / f"start-stage-sid-{key}.json").write_text(_json.dumps(rows))


def test_without_a_server_it_prints_the_last_start_from_the_file(tmp_path):
    """RT-6.34, RT-6.48: no server answers, the last start's failure is read as data (#825)."""
    import time

    _start_file(tmp_path, [
        {"stage": "settings", "why": "the lookup failed\x1b[31m (no answer)", "step": "restart the session",
         "at": int(time.time()) - 120, "count": 1, "key": ""},
        {"stage": "name", "why": "old", "step": "old", "at": int(time.time()) - 5 * 86400, "count": 1, "key": ""},
    ], sid="sess-1")
    p = _run(tmp_path, "http://127.0.0.1:1", sid="sess-1")
    assert p.returncode == 3
    lines = p.stdout.splitlines()
    assert lines[0].startswith("No MCP server of this session answers")
    assert "Last start (2 min ago): settings: the lookup failed[31m (no answer). Next: restart the session." in lines
    assert "\x1b" not in p.stdout
    assert "old" not in p.stdout


def test_it_reads_only_its_own_sessions_start_file(tmp_path):
    """RT-6.34: another session's file is not this session's last start (#825)."""
    import time

    row = {"stage": "login", "why": "the other one", "step": "restart", "at": int(time.time()), "count": 1, "key": ""}
    _start_file(tmp_path, [row], sid="other")
    mine = _run(tmp_path, "http://127.0.0.1:1", sid="mine")
    assert mine.returncode == 3 and "Last start" not in mine.stdout
    assert "Last start" in _run(tmp_path, "http://127.0.0.1:1", sid="other").stdout


def test_the_state_prints_start_lines(tmp_path):
    """RT-6.34: /choirbus:join prints what failed at the start with its next step (#825)."""
    start = [{"stage": "login", "why": "no login is set up", "step": "join a console", "at": 1, "count": 1}]
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, {**WAITING, "start": start})})
    assert p.returncode == 0, p.stderr
    assert "Start: login: no login is set up. Next: join a console." in p.stdout.splitlines()


# --- RT-6.34 step 10: no server answers, the join is read from the join file itself ---------------

LIB = ROOT / "cli" / "choirbus-lib.sh"


def _join_lines(home: Path, **env: str) -> str:
    """cb_join_file_lines with the user database's home put in place of the real one."""
    script = f'source "{LIB}"; cb_passwd_home() {{ printf %s "{home}"; }}; cb_join_file_lines'
    e = {"PATH": os.environ["PATH"], "HOME": "/nonexistent"} | env
    return subprocess.run(["bash", "-c", script], env=e, capture_output=True, text=True, timeout=30).stdout


def test_without_cb_join_url_it_says_to_set_it_and_names_no_command(tmp_path):
    # RT-6.57: the join is CB_JOIN_URL alone; a join file is not read, not even shown
    folder = tmp_path / ".config" / "choirbus"
    folder.mkdir(parents=True)
    (folder / "join.json").write_text(json.dumps(
        {"form": 1, "url": "https://console.example/join/dev?owner=pat", "owner": "pat", "at": 1}))
    out = _join_lines(tmp_path)
    assert "Join: none. Set CB_JOIN_URL" in out and "this project's environment" in out
    assert "console.example" not in out and "choirbus join" not in out and "uvx" not in out


def test_the_join_url_of_the_environment_is_named_not_shown(tmp_path):
    out = _join_lines(tmp_path, CB_JOIN_URL="https://secret.example/join")
    assert "Join: from CB_JOIN_URL" in out and "secret.example" not in out


def test_without_a_server_it_names_the_join_then_the_cause(tmp_path):
    p = _run(tmp_path, "", sid="never")
    assert p.returncode == 3
    out = p.stdout
    assert out.index("Join:") < out.index("Cause:")  # the join first, then why


def test_a_start_report_keeps_its_line_and_the_restart_hint(tmp_path):
    import time

    _start_file(tmp_path, [{"stage": "settings", "why": "refused", "step": "join again",
                            "at": int(time.time()) - 600, "count": 1, "key": ""}], sid="rep")
    p = _run(tmp_path, "http://127.0.0.1:1", sid="rep")
    assert p.returncode == 3
    assert "Last start (10 min ago): settings: refused. Next: join again." in p.stdout
    assert "Most likely causes" not in p.stdout  # a start report means it ran and failed
    assert "fix that, then /mcp, choose the choirbus server, reconnect." in p.stdout




INFO = ROOT / "cli" / "choirbus-info.sh"
BUS_INFO = {
    "nats_name": "nats-ann-shop-ab12", "alias": "ann-shop-ab12", "version": "0.130.0", "on_bus": True,
    "home": "shop", "guests": ["ops"], "lobby": "lobby", "crown": "~shop",
    "trusted_humans": {"humans": [{"id": "hu:x", "username": "ann"}], "source": "attested"},
    "login": {"state": "token", "reason": "logged in", "link": "https://kc.example/device", "code": "BCDF-GHJK"},
    "settings": {"source": "console", "console": "https://console.example", "differs": [], "fingerprint_source": "given"},
    "ask_mode": {"mode": "coordinator", "signed": True},
    "trust": {"pinned": True, "pins": [{"name": "ann"}]},
    "warning": "a \x1b[31mred\x1b[0m warning",
}
ROSTER = [{"agent": "nats-ann-shop-ab12", "status": "idle", "model": "opus", "task": "ship it", "owner": "ann",
           "skills": ["go", "review"], "coordinator": "👑"},
          {"agent": "nats-bob-x", "status": "working", "model": "sonnet", "task": "tests"}]


def _info(tmp_path, what, body, status=200):
    seen: list = []
    srv = _serve({("GET", f"/v1/info?what={what}"): (status, body)}, seen)
    try:
        return _run_script(INFO, tmp_path, f"http://127.0.0.1:{srv.server_port}", what), seen
    finally:
        srv.shutdown()


def _run_script(script, tmp_path, endpoint, *args):
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path / "state"),
           "CB_BUS_ENDPOINT": endpoint, "CB_BUS_KEY": "k" * 32}
    return subprocess.run(["bash", str(script), *args], env=env, capture_output=True, text=True, timeout=30)


def test_me_prints_the_named_fields_and_never_the_login_link_or_code(tmp_path):
    """RT-6.58: /choirbus:me shows name, alias, home, crown, owner, trusted humans, capabilities,
    model and version; the login's link and code never (that is /choirbus:join's)."""
    p, seen = _info(tmp_path, "me", {"what": "me", "info": BUS_INFO, "roster": ROSTER})
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert "Name: nats-ann-shop-ab12 (ann-shop-ab12)" in out
    assert "Home: shop; guests: ops; lobby: lobby" in out and "Crown: yes" in out
    assert "Owner: ann" in out and "Trusted humans: ann" in out
    assert "Capabilities: go, review" in out and "Model: opus" in out and "Version: 0.130.0" in out
    assert "BCDF-GHJK" not in out and "https://kc.example/device" not in out
    assert seen == [("GET", "/v1/info?what=me")]


def test_status_names_connection_console_login_ask_mode_pin_and_warning_without_control_characters(tmp_path):
    p, _ = _info(tmp_path, "status", {"what": "status", "info": BUS_INFO})
    assert p.returncode == 0, p.stderr
    out = p.stdout
    assert "Connection: on the bus" in out and "Console: https://console.example" in out
    # RT-6.58: a token's reason is the model's text, so the person's line is the state alone
    assert "Fingerprint: matches (given)" in out and "Login: token\n" in out and "logged in" not in out
    assert "Ask mode: coordinator (signed)" in out and "Pin and keys: pinned (ann)\n" in out
    assert "Warning: a [31mred[0m warning" in out and "\x1b" not in out
    assert "BCDF-GHJK" not in out


def test_roster_is_one_row_per_agent_with_the_crown(tmp_path):
    p, _ = _info(tmp_path, "roster", {"what": "roster", "roster": ROSTER})
    assert p.returncode == 0, p.stderr
    rows = p.stdout.splitlines()
    assert rows[0].startswith("👑  nats-ann-shop-ab12  [idle]  opus  ship it") and "{go, review}" in rows[0]
    assert rows[1].startswith("  ") and "nats-bob-x  [working]  sonnet  tests" in rows[1]


def test_a_roster_that_could_not_be_read_says_so(tmp_path):
    p, _ = _info(tmp_path, "roster", {"what": "roster", "roster_error": "RuntimeError: no bus"})
    assert p.returncode == 0 and "Roster not read: RuntimeError: no bus" in p.stdout


def test_info_without_a_server_exits_3_with_the_cause(tmp_path):
    p = _run_script(INFO, tmp_path, "http://127.0.0.1:1", "status")
    assert p.returncode == 3 and p.stdout.splitlines()[0].startswith("No MCP server of this session answers")
    assert any(line.startswith("Cause: ") for line in p.stdout.splitlines())


def test_info_takes_only_the_three_words(tmp_path):
    p = _run_script(INFO, tmp_path, "http://127.0.0.1:1", "login")
    assert p.returncode == 2 and "usage" in p.stderr


def test_the_info_commands_run_nothing_and_the_skill_leaves_the_menu():
    """RT-6.58: me, status and roster are answered by the prompt hook and run nothing, like the join;
    the skill is no menu entry (the commands are)."""
    for name in ("me", "status", "roster"):
        text = (ROOT / "commands" / f"{name}.md").read_text()
        head, _, body = text.removeprefix("---\n").partition("\n---\n")
        assert "disable-model-invocation: true" in head and "allowed-tools" not in head
        assert "!`" not in text and "Run nothing" in body and "RT-6.58" in body
    skill = (ROOT / "skills" / "choirbus" / "SKILL.md").read_text().split("\n---\n", 1)[0]
    assert "user-invocable: false" in skill


def test_status_shows_the_pin_and_the_keys_as_words_not_json(tmp_path):
    """RT-6.58 (dembaca's test of 0.130.0): `Pin and keys` names the pins, the keys and where they
    come from, how old the record is and how many approve; a pin without names is `pinned`, never `pinned ()`."""
    keys = {"source": "memory", "keys": ["1password"], "approvals": ["c1s8jZjq"], "record_age_sec": 40}
    p, _ = _info(tmp_path, "status", {"what": "status", "info": {**BUS_INFO, "trust": {"pinned": True, "pins": [], "keys": keys}}})
    assert p.returncode == 0, p.stderr
    assert "Pin and keys: pinned · keys: 1password (from memory, 40 s old) · 1 approving key\n" in p.stdout
    assert "{" not in p.stdout and "()" not in p.stdout
    bad = {"source": "pin", "keys": [], "problem": "the fixed pin cannot be used"}
    p, _ = _info(tmp_path, "status", {"what": "status", "info": {**BUS_INFO, "trust": {"pinned": False, "keys": bad}}})
    assert "Pin and keys: no pin · keys: none (from pin) · the fixed pin cannot be used\n" in p.stdout


@pytest.mark.parametrize(("seen", "line"), [
    ("on", "Status line: on"),
    ("not_seen", "Status line: not seen yet (it reports within a minute; if it stays, set it up: https://github.com/dembaca/choirbus/blob/main/adapters/claude.md#status-line)"),
    ("no_name", "Status line: not known yet (it reports once the session has its name on the bus)"),
    (None, None),  # not Claude Code: no status line to speak of
])
def test_status_says_whether_the_status_line_runs(tmp_path, seen, line):
    """RT-6.58 (dembaca's test of 0.130.0): for Claude Code the server says whether the status
    line's script reported to it (`status_line`); other clients get no such line."""
    body = {"what": "status", "info": BUS_INFO, **({"status_line": seen} if seen else {})}
    p, _ = _info(tmp_path, "status", body)
    assert p.returncode == 0, p.stderr
    shown = [x for x in p.stdout.splitlines() if x.startswith("Status line")]
    assert shown == ([line] if line else [])


def test_a_join_after_a_leave_says_the_bus_starts_again(tmp_path):
    """RT-6.59 step 4 (dembaca's test of 0.130.0): the join that brought a session back after
    /choirbus:leave starts its bus in the background; its first line says so, not ✗ waiting."""
    token = {"state": "token", "reason": "the NATS login holds a token (whether the session is on the bus is bus_info's on_bus)"}
    back = {**token, "bus": {"on_bus": False, "reason": "waiting for the NATS login", "joining": True}}
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, back)})
    lines = p.stdout.splitlines()
    assert lines[0] == "↻ Joining again: the bus starts; /choirbus:status shows when it is on", lines
    assert "Login state: token" in lines and not any(line.startswith(("Reason:", "✗")) for line in lines)


def test_the_join_starts_with_whether_the_session_is_on_the_bus_and_drops_the_reason_when_all_is_well(tmp_path):
    """RT-6.34 step 10 (dembaca's test of 0.130.0): the first line says `✓ On the bus: ~home as name` or `✗ Not
    on the bus: <cause>`, read from the server (`bus`); with a token held on the bus the `Reason:` line
    falls away, since the login's reason says what the token is, not whether the session is connected."""
    token = {"state": "token", "reason": "the NATS login holds a token (whether the session is on the bus is bus_info's on_bus)"}
    on = {**token, "bus": {"on_bus": True, "home": "shop", "name": "nats-ann-shop-ab12"}}
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, on)})
    assert p.stdout.splitlines() == ["✓ On the bus: ~shop as nats-ann-shop-ab12", "Login state: token"]
    off = {**token, "bus": {"on_bus": False, "reason": "the NATS bus is not up yet"}}
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, off)})
    assert p.stdout.splitlines()[0] == "✗ Not on the bus: the NATS bus is not up yet"
    assert not any(line.startswith("Reason:") for line in p.stdout.splitlines())  # a token's reason is the model's text
    waiting = {**WAITING, "bus": {"on_bus": False, "reason": "waiting for the login"}}
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, waiting)})
    lines = p.stdout.splitlines()
    assert lines[0].startswith("✗ Not on the bus") and "Link: https://kc.example/realms/bus/device" in lines and "Code: BCDF-GHJK" in lines
