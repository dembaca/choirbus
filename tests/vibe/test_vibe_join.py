"""The person's /choirbus-join under Vibe (RT-6.34 step 10, #532) in a real Vibe session,
against the fake model and the stand-in bus of test_vibe_e2e.py: the command's answer — the
lines of cli/choirbus-login.sh, a waiting login's invented link and code among them — reaches
the person's transcript alone. The model never sees the prompt, the answer, the link or the
code, not in a later turn and not after a trusted resume; the probe log keeps none of it; no
login is marked shown (the hook makes no POST /v1/login/shown, as Claude Code's command);
`rotate` is refused in one line, without a server the script's own no-server lines answer,
and the lines themselves are the script's, pinned with the OpenCode and pi plugins in
tests/vectors/login-lines.json (tests/hooks/test_login_command_hooks.py runs the script
against every vector case).

    uv run --directory mcp pytest ../tests/vibe/test_vibe_join.py -rs

How it stays on this machine, and what is skipped without `vibe`: test_vibe_e2e.py.
"""

from __future__ import annotations

import importlib.util
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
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
    """What the installer writes beside the plugin (scripts/vibe-probe-install.sh): the one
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
    """No server yet: the script's own no-server lines answer, to the person alone, with the
    cause and its fix, and the prompt is refused."""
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
        assert "No MCP server of this session answers" in history
        assert "Cause:" in history and "choirbus server" in history
        assert model.requests["main"] == [], "the prompt never reached the model"
