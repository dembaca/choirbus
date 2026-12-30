"""The person's /choirbus-join under Vibe (RT-6.34 step 10, #532) in a real Vibe session,
against the fake model and the stand-in bus of test_vibe_e2e.py: the command's answer — the
lines of cli/choirbus-login.sh, a waiting login's invented link and code among them — reaches
the person's transcript alone. The model never sees the prompt, the answer, the link or the
code, not in a later turn and not after a trusted resume; the probe log keeps none of it; no
login is marked shown (the hook makes no POST /v1/login/shown, as Claude Code's command);
`rotate` is refused in one line, without a server our own first line answers (not the
script's Claude-Code advice), whatever the shell that started `vibe` holds the command shows
this session's login and no other's, and whatever fails — no script, a script without
output — the plain line refuses the prompt. The lines themselves are the script's, pinned
with the OpenCode and pi plugins in tests/vectors/login-lines.json
(tests/hooks/test_login_command_hooks.py runs the script against every vector case).

    uv run --directory mcp pytest ../tests/vibe/test_vibe_join.py -rs

How it stays on this machine, and what is skipped without `vibe`: test_vibe_e2e.py.
"""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from test_vibe_e2e import CONFIG, REPLY, ROOT, VIBE, FakeModel, text, world
from test_vibe_wake import CALL_LIMIT_S, AppServer, FakeBus

#: Invented, never a real login: the server checks the shapes, the script prints the pair.
LINK, CODE = "https://kc.example/realms/bus/device", "BCDF-GHJK"
WAITING = {"state": "waiting", "by": "link", "link": LINK, "code": CODE, "expires_in": 500,
           "reason": "waiting for the device login", "join": {"source": "env"},
           "bus": {"on_bus": False, "reason": "login"}}
ON_BUS = {"state": "token", "logged_in_as": "dembaca", "join": {"source": "env"},
          "bus": {"on_bus": True, "home": "e2e-home", "name": "tdmd"}}
ROTATE = ("Choirbus: Vibe cannot rotate the host key: no proof exists that you typed this. "
          "A new host key is /choirbus:join rotate, typed in Claude Code.")

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


def _join() -> Any:
    spec = importlib.util.spec_from_file_location("join", ROOT / "vibe/hooks/join.py")
    join = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(join)
    return join


def test_the_probe_log_keeps_one_word_of_state() -> None:
    """What the note reads out of the script's lines: on or off the bus and the state, or the
    script's no-server line — never a link, a code or a reason."""
    join = _join()
    waiting = ["Approve at: this machine (the device login)", f"Link: {LINK}", f"Code: {CODE}",
               "To approve: open the link, log in and type the code.", "Good for: 500 s",
               "\u2717 Not on the bus: login", "Join: from CB_JOIN_URL", "Login state: waiting",
               "Reason: waiting for the device login"]
    on_bus = ["\u2713 On the bus: ~e2e-home as tdmd", "Join: from CB_JOIN_URL",
              "Login state: token", "Logged in as: dembaca"]
    ended = ["! Still connected as tdmd, but its login is not in order (Login state below): "
             "it leaves the bus at its next reconnect", "Login state: waiting"]
    none = ["No MCP server of this session answers, so its login state is not known here.",
            "Join: none. Set CB_JOIN_URL, the URL from the console's \"Add agent\", "
            "in this project's environment.",
            "Cause: no choirbus server answers in this session: /mcp, choose choirbus, reconnect"]
    assert join.state_of(waiting) == "off bus, waiting"
    assert join.state_of(on_bus) == "on bus, token"
    assert join.state_of(ended) == "on bus, waiting"
    assert join.state_of(none) == "no server"
    assert not [w for w in (LINK, CODE) for lines in (waiting, on_bus, ended, none)
                if w in join.state_of(lines)]


def test_the_login_script_never_sees_the_shells_vibe_session(tmp_path: Path) -> None:
    """#532 review: a Vibe started from a Vibe shell hands VIBE_SESSION on to this hook and to the
    script it runs, and there `cb_vibe_pid` takes the script's own parent — join.py — for the
    session's process, reads a file no server wrote and finds no server at all. SCRUB drops it;
    the hook's own CB_VIBE_PID is the number the script keys this session's files on."""
    script = tmp_path / "login.sh"
    script.write_text('printf "VIBE_SESSION=%s\\nCB_VIBE_PID=%s\\n" "${VIBE_SESSION:-none}" '
                      '"${CB_VIBE_PID:-none}"\n')
    got = subprocess.run([sys.executable, "-IS", str(ROOT / "vibe/hooks/join.py")],
                         input=json.dumps({"prompt": "/choirbus-join", "cwd": str(tmp_path)}),
                         env={"HOME": str(tmp_path), "PATH": os.environ["PATH"],
                              "PLUGIN_ROOT": str(tmp_path / "plugin"), "PLUGIN_DATA": str(tmp_path),
                              "CB_LOGIN_SCRIPT": str(script), "VIBE_SESSION": "1",
                              "CB_VIBE_PID": "4321"},
                         capture_output=True, text=True, timeout=30)
    assert got.returncode == 0, got.stderr
    assert "VIBE_SESSION=none" in got.stdout, got.stdout
    assert "CB_VIBE_PID=4321" in got.stdout, got.stdout


#: Two invented logins, this session's and another's.
LINK_OWN, LINK_OTHER = "https://kc.example/realms/bus/mine", "https://kc.example/realms/bus/OTHER"


class _LoginServer(http.server.BaseHTTPRequestHandler):
    """One stand-in for a bus server's login route: answers everything with one waiting
    login (its class holds it)."""

    answer: dict[str, Any] = {}

    def log_message(self, *_: Any) -> None:
        pass

    def _serve(self) -> None:
        data = json.dumps(type(self).answer).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = _serve


def test_the_script_sees_only_this_sessions_server(tmp_path: Path) -> None:
    """Whatever the shell that starts `vibe` holds — a Claude Code session id, another
    project, another endpoint, another state folder — the command shows this session's
    login, never another session's: join.py scrubs those variables out of
    the script's environment. An inherited endpoint with the own server gone answers
    `not started yet`, which is right there too."""
    home, mine, other, plug, xdg = (tmp_path / n for n in ("home", "mine", "other", "plugin", "xdg"))
    for folder in (home, mine, other, plug, xdg):
        folder.mkdir()

    def serve(link: str) -> int:
        class Handler(_LoginServer):
            answer = {**WAITING, "link": link}
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server.server_address[1]

    def key(text: str) -> str:
        return hashlib.sha1(text.encode()).hexdigest()[:16]

    state = home / ".local/state/choirbus"
    state.mkdir(parents=True)
    own, alien = serve(LINK_OWN), serve(LINK_OTHER)

    def endpoint(name: str, port: int, tie: str) -> None:
        (state / name).write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:{port}\nCB_BUS_KEY=key\nCB_TIE={tie}\n")

    endpoint(f"endpoint-{key(str(mine))}.env", own, f"workspace:{key(str(mine))}")
    endpoint(f"endpoint-{key(str(other))}.env", alien, f"workspace:{key(str(other))}")
    endpoint(f"endpoint-sid-{key('claude-1')}.env", alien, f"claude:{key('claude-1')}")
    (plug / "mcp.json").write_text(json.dumps(
        {"mcpServers": {"choirbus-vibe": {"env": {"CB_WORKSPACE": str(mine)}}}}))
    base = {"HOME": str(home), "PATH": os.environ["PATH"], "TMPDIR": str(tmp_path),
            "PLUGIN_ROOT": str(plug), "PLUGIN_DATA": str(tmp_path),
            "CB_LOGIN_SCRIPT": str(ROOT / "cli/choirbus-login.sh")}
    payload = json.dumps({"prompt": "/choirbus-join", "cwd": str(mine)})

    def ask(env: dict[str, str]) -> str:
        got = subprocess.run([sys.executable, "-IS", str(ROOT / "vibe/hooks/join.py")],
                             env=base | env, cwd=mine, text=True, input=payload,
                             capture_output=True, timeout=30)
        return got.stdout

    cases = {  # what the shell that starts `vibe` may hold
        "nothing": {},
        "a Claude Code session id": {"CLAUDE_CODE_SESSION_ID": "claude-1"},
        "a hook's session id": {"CB_HOOK_SESSION_ID": "claude-1"},
        "a Claude Code project": {"CLAUDE_PROJECT_DIR": str(other)},
        "a Cursor project": {"CURSOR_PROJECT_DIR": str(other)},
        "another state folder": {"XDG_STATE_HOME": str(xdg)},
    }
    for name, extra in cases.items():
        out = ask(extra)
        assert LINK_OWN in out, (name, out)
        assert LINK_OTHER not in out, name
    own_file = state / f"endpoint-{key(str(mine))}.env"
    own_file.unlink()  # the own server is not up; an inherited endpoint points elsewhere
    out = ask({"CB_BUS_ENDPOINT": f"http://127.0.0.1:{alien}", "CB_BUS_KEY": "key"})
    assert "No bus session answers here" in out, out
    assert LINK_OTHER not in out


class JoinBus(FakeBus):
    """Answers the login routes by a settable state; nothing else waits. Notes /v1/login/shown
    too, which no hook of this plugin may call."""

    def __init__(self, state: dict[str, Any]) -> None:
        super().__init__([{"action": "idle"}], str)
        self.join_state = state

    def answer(self, call: dict[str, Any]) -> dict[str, Any] | None:
        if call["path"] in ("/v1/login/state", "/v1/login/again", "/v1/login/shown"):
            self.calls.append(call | {"told": self.told()})
            return {} if call["path"] == "/v1/login/shown" else self.join_state
        return super().answer(call)


@dataclass
class Join:
    """What the session left: the person's history, what the model was told, the bus's calls."""

    history: dict[str, str] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)
    shown: list[str] = field(default_factory=list)
    events: str = ""
    egress: list[str] = field(default_factory=list)


def _turn(vibe: AppServer, sid: str, message: str, name: str, got: Join, model: FakeModel) -> None:
    before = len(model.requests["main"])
    vibe.call("turn/start", sessionId=sid, message=[{"type": "text", "text": message}])
    vibe.ended.get(timeout=CALL_LIMIT_S)
    got.requests += model.requests["main"][before:]
    history = vibe.call("session/history/list", sessionId=sid)["items"]
    got.history[name] = json.dumps(history)


def _secret(haystack: str) -> list[str]:
    return [w for w in (LINK, CODE) if w in haystack]


def _probe_env(w: Any) -> None:
    """What the installer writes beside the plugin (scripts/vibe-plugin-install.sh): the one
    copy of the command's lines, cli/choirbus-login.sh of this checkout, exported for the
    hook's child process."""
    (w.project / ".vibe/plugins/choirbus-vibe/hooks/probe-env.sh").write_text(
        f"CB_LOGIN_SCRIPT={ROOT}/cli/choirbus-login.sh\nexport CB_LOGIN_SCRIPT\n")


@pytest.fixture(scope="module")
def joined() -> Iterator[Join]:
    """One session whose /choirbus-join answers a waiting login, then an on-bus state."""
    got = Join()
    with (world() as w, FakeModel({"main": [text(REPLY)], "child": [text("no child was planned")]}) as model,
          JoinBus(WAITING) as bus):
        _probe_env(w)
        for server in (model, bus):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        bus.endpoint_file(w)
        (w.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
        vibe = AppServer(w, model.url)
        try:
            sid = vibe.start(w.project)
            _turn(vibe, sid, "/choirbus-join", "join", got, model)
            _turn(vibe, sid, "say hello", "hello", got, model)
        finally:
            vibe.end()
        bus.join_state = ON_BUS
        vibe = AppServer(w, model.url)
        try:
            vibe.call("initialize", clientInfo={"name": "test", "version": "1"})
            vibe._send({"method": "initialized", "params": {}})
            rid = vibe.call("session/resume", sessionId=sid, agentConfig={
                "cwd": str(w.project), "trustWorkspace": True, "autoApprove": True})["state"]["session"]["id"]
            _turn(vibe, rid, "say hello again", "after resume", got, model)
            _turn(vibe, rid, "/choirbus-join again", "again", got, model)
            _turn(vibe, rid, "/choirbus-join", "on the bus", got, model)
            _turn(vibe, rid, "/choirbus-join rotate", "rotate", got, model)
        finally:
            vibe.end()
            bus.over.set()
            for server in (model, bus):
                server.shutdown()
        got.shown = [c["path"] for c in bus.calls]
        got.egress = model.egress
        got.events = "".join(p.read_text() for p in w.top.glob("vibe-home/plugin-data/**/probe/events.jsonl"))
        yield got


def test_the_waiting_answer_reaches_the_person_alone(joined: Join) -> None:
    assert not _secret(json.dumps(joined.requests)), "link and code never reach the model"
    assert "On the bus" not in joined.history["join"]
    assert not _secret(joined.events), "the probe log keeps neither link nor code"
    for line in ("Approve at: this machine (the device login)", f"Link: {LINK}", f"Code: {CODE}",
                 "To approve: open the link, log in and type the code.", "Good for: 500 s",
                 "Login state: waiting"):
        assert line in joined.history["join"], line
    where = joined.history["join"]
    assert where.index(f"Link: {LINK}") < where.index("Not on the bus"), \
        "the waiting link and code come before the bus line (#1260)"


def test_no_model_request_for_the_command(joined: Join) -> None:
    """Four commands, two hello turns: only the hello turns reached the model."""
    assert len(joined.requests) == 2


def test_no_login_is_marked_shown(joined: Join) -> None:
    """No POST /v1/login/shown: a call that hangs before the lines are printed would lose
    them to the hook's alarm, and Claude Code's command makes none either."""
    assert "/v1/login/shown" not in joined.shown
    assert joined.shown.count("/v1/login/again") == 1


def test_the_bus_line_and_the_again_argument(joined: Join) -> None:
    assert "On the bus: ~e2e-home as tdmd" in joined.history["on the bus"]
    assert "Logged in as: dembaca" in joined.history["on the bus"]


def test_rotate_is_refused_in_one_line(joined: Join) -> None:
    """Vibe's payload does not say that a person typed the prompt, so no nonce proves a
    rotate: the command changes nothing, and the model never sees it."""
    assert ROTATE in joined.history["rotate"]


def test_nothing_left_the_machine(joined: Join) -> None:
    assert joined.egress == []


def test_before_the_first_bus_tool_call() -> None:
    """No server yet: our own first line answers (the bus session starts with the agent's
    first bus tool call), never the script's advice for Claude Code's /mcp, to the person
    alone, and the prompt is refused."""
    with (world() as w, FakeModel({"main": [text(REPLY)], "child": [text("no child")]}) as model):
        _probe_env(w)
        threading.Thread(target=model.serve_forever, daemon=True).start()
        (w.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
        vibe = AppServer(w, model.url)
        try:
            sid = vibe.start(w.project)
            vibe.call("turn/start", sessionId=sid, message=[{"type": "text", "text": "/choirbus-join"}])
            vibe.ended.get(timeout=CALL_LIMIT_S)
            history = json.dumps(vibe.call("session/history/list", sessionId=sid)["items"])
        finally:
            vibe.end()
            model.shutdown()
        assert "No bus session answers here" in history
        assert "/mcp" not in history, "the script's Claude-Code advice stays out"
        assert model.requests["main"] == [], "the prompt never reached the model"


def _refused_without_an_answer(env: dict[str, str] | None) -> None:
    """One session whose /choirbus-join gets no lines (a script that is missing, or one that
    prints nothing): the plain line refuses the prompt, and the model is never asked."""
    with (world() as w, FakeModel({"main": [text(REPLY)], "child": [text("no child")]}) as model):
        if env is not None:
            (w.project / ".vibe/plugins/choirbus-vibe/hooks/probe-env.sh").write_text(
                "\n".join(f"{k}={v}" for k, v in env.items()) + "\nexport CB_LOGIN_SCRIPT\n")
        threading.Thread(target=model.serve_forever, daemon=True).start()
        (w.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
        vibe = AppServer(w, model.url)
        try:
            sid = vibe.start(w.project)
            vibe.call("turn/start", sessionId=sid, message=[{"type": "text", "text": "/choirbus-join"}])
            vibe.ended.get(timeout=CALL_LIMIT_S)
            history = json.dumps(vibe.call("session/history/list", sessionId=sid)["items"])
        finally:
            vibe.end()
            model.shutdown()
        assert "could not read the login state" in history
        assert model.requests["main"] == [], "the prompt never reached the model"


def test_a_missing_script_still_refuses_the_prompt() -> None:
    """An install from before the script (no CB_LOGIN_SCRIPT): the plain line answers."""
    _refused_without_an_answer(None)


def test_a_script_that_prints_nothing_still_refuses_the_prompt(tmp_path: Path) -> None:
    """A script that runs and prints nothing: the plain line answers, never the model."""
    empty = tmp_path / "empty.sh"
    empty.write_text("#!/bin/sh\nexit 0\n")
    _refused_without_an_answer({"CB_LOGIN_SCRIPT": str(empty)})
