"""RT-6.34 step 10: the login command (`commands/login.md`) and its script, cli/choirbus-login.sh.

What counts is what the script prints: the named fields of the server's answer, never the
answer itself, so a token or a device code the answer might carry never reaches the terminal."""

from __future__ import annotations

import json
import os
import subprocess
import threading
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


def _serve(answers: dict[tuple[str, str], tuple[int, dict]], seen: list[tuple[str, str]]) -> HTTPServer:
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
            self.rfile.read(length)
            self._answer()

        def log_message(self, *_args: object) -> None:
            pass

    srv = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _run(tmp_path: Path, endpoint: str, *args: str, sid: str = "", **extra: str) -> subprocess.CompletedProcess[str]:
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


@pytest.mark.parametrize("sends_line", [True, False])
def test_a_refused_join_prints_the_join_line_on_a_line_of_its_own(tmp_path, sends_line):
    """RT-6.51, RT-6.34 step 10: /choirbus:join with a refused join (a reason set) prints the
    "Join refused" line and, after it, the join line; an older server sends no `line`, then the
    script builds it from the note's version, else the plugin's."""
    version = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())["version"]
    line = (f"uvx --no-config --from 'git+https://github.com/dembaca/choirbus@v{version}"
            "#subdirectory=mcp' choirbus join '<url>'")
    join = {"source": "file", "reason": "the join file's owner is not the responsible human"}
    if sends_line:
        join["line"] = line
    p, _ = _with(tmp_path, {("GET", "/v1/login/state"): (200, {"state": "none", "join": join})})
    assert p.returncode == 0
    out = p.stdout.splitlines()
    refused = [i for i, ln in enumerate(out) if ln.startswith("Join refused: ")]
    assert len(refused) == 1
    nxt = out[refused[0] + 1]
    assert nxt.startswith("Join with, in your own shell on this host: "
                          "uvx --no-config --from 'git+https://github.com/dembaca/choirbus@v")
    assert nxt.endswith("#subdirectory=mcp' choirbus join '<url>'")
    assert sum(ln.startswith("Join with") for ln in out) == 1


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


def _join_file(home: Path, doc: object, mode: int = 0o600, folder_mode: int = 0o700) -> Path:
    folder = home / ".config" / "choirbus"
    folder.mkdir(parents=True, exist_ok=True)
    folder.chmod(folder_mode)
    f = folder / "join.json"
    f.write_text(doc if isinstance(doc, str) else json.dumps(doc))
    f.chmod(mode)
    return f


GOOD = {"form": 1, "url": "https://console.example/join/dev?owner=pat", "owner": "pat.k", "at": 1}


def test_no_join_file_says_so_and_prints_the_join_line(tmp_path):
    out = _join_lines(tmp_path)
    assert "Join: none yet. Get a join URL from the console's \"Add agent\"." in out
    assert "Join with, in your own shell on this host: uvx --no-config --from 'git+https://github.com/dembaca/choirbus@v" in out
    assert out.rstrip().endswith("choirbus join '<join URL from the console>'")
    assert "Console:" not in out


def test_a_join_file_shows_its_console_home_and_owner_as_data(tmp_path):
    f = _join_file(tmp_path, {**GOOD, "url": "https://console.example/join/dev"})
    out = _join_lines(tmp_path)
    assert f"Join: from the join file ({f})" in out
    assert "Console: https://console.example" in out and "Home: dev" in out
    assert "Owner: pat.k" in out and "\x1b" not in out and "Join with" not in out
    # a console under a path prefix, no home
    _join_file(tmp_path, {**GOOD, "url": "https://console.example/bus/join"})
    out = _join_lines(tmp_path)
    assert "Console: https://console.example/bus" in out and "Home:" not in out and "Owner: pat.k" in out


@pytest.mark.parametrize("doc,mode,folder_mode", [
    ('{"form": 2, "url": "x", "owner": "y"}', 0o600, 0o700),                  # not of its form
    ("not json", 0o600, 0o700),
    ({**GOOD, "url": "http://console.example/join"}, 0o600, 0o700),            # not https
    ({**GOOD, "owner": 7}, 0o600, 0o700),
    ({**GOOD, "url": "https://pat@console.example/join"}, 0o600, 0o700),     # a user part
    ({**GOOD, "url": "https://console.example/join/Dev"}, 0o600, 0o700),     # a home in capitals
    ({**GOOD, "url": "https://consol%65.example/join"}, 0o600, 0o700),       # a percent sign
    ({**GOOD, "url": "https://console.example/join?x=1"}, 0o600, 0o700),     # another query
    ({**GOOD, "url": "https://console.example/join#fp"}, 0o600, 0o700),      # a fragment
    ({**GOOD, "owner": "pat.k\x1b[31m"}, 0o600, 0o700),                       # an owner no login has
    (GOOD, 0o666, 0o700),                                                     # others may write it
    (GOOD, 0o600, 0o777),                                                     # or its folder
    (dict(GOOD, pad="x" * 5000), 0o600, 0o700),                               # over 4096 bytes
])
def test_a_join_file_the_server_would_refuse_is_not_shown(tmp_path, doc, mode, folder_mode):
    _join_file(tmp_path, doc, mode, folder_mode)
    out = _join_lines(tmp_path)
    assert "Join: the join file is not" in out and "the server refuses it" in out
    assert "Console:" not in out and "console.example" not in out
    assert "Join with, in your own shell on this host:" in out


def test_a_linked_join_file_is_refused(tmp_path):
    other = tmp_path / "elsewhere.json"
    other.write_text(json.dumps(GOOD))
    folder = tmp_path / ".config" / "choirbus"
    folder.mkdir(parents=True)
    folder.chmod(0o700)
    (folder / "join.json").symlink_to(other)
    out = _join_lines(tmp_path)
    assert "is a link" in out and "console.example" not in out


def test_under_corral_an_invisible_folder_names_the_grant(tmp_path):
    out = _join_lines(tmp_path, CORRAL_SANDBOX="1")
    assert "providers.paths.ro" in out and "~/.config/choirbus" in out
    assert "Join with, in your own shell on this host:" in out
    assert "providers.paths.ro" not in _join_lines(tmp_path)


def test_the_join_url_of_the_environment_is_named_not_shown(tmp_path):
    out = _join_lines(tmp_path, CB_JOIN_URL="https://secret.example/join")
    assert "Join: from CB_JOIN_URL" in out and "secret.example" not in out


def test_without_a_server_it_reads_the_join_file_then_names_the_cause(tmp_path):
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


def test_a_linked_folder_is_allowed_as_the_server_allows_it(tmp_path):
    real = tmp_path / "dotfiles" / "choirbus"
    real.mkdir(parents=True)
    real.chmod(0o700)
    (real / "join.json").write_text(json.dumps(GOOD))
    (real / "join.json").chmod(0o600)
    cfg = tmp_path / "home" / ".config"
    cfg.mkdir(parents=True)
    (cfg / "choirbus").symlink_to(real)
    out = _join_lines(tmp_path / "home")
    assert "Join: from the join file" in out and "Console: https://console.example" in out


def test_the_host_is_shown_lower_case_and_a_format_character_is_dropped(tmp_path):
    _join_file(tmp_path, {**GOOD, "url": "https://Console.Example:8443/bus/join/dev"})
    out = _join_lines(tmp_path)
    assert "Console: https://console.example:8443/bus" in out and "Home: dev" in out
