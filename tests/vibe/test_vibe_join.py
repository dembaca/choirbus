"""The person's /choirbus-join under Vibe (RT-6.34 step 10, #532) in a real Vibe session,
against the fake model and the stand-in bus of test_vibe_e2e.py: the command's answer — the
session's bus line, the NATS login state, a waiting login's invented link and code — reaches
the person's transcript alone. The model never sees the prompt, the answer, the link or the
code, not in a later turn and not after a trusted resume; the probe log keeps none of it;
a waiting link and code shown are marked shown; before the first bus tool call the command
says the session has not started yet. The lines themselves are pinned by
tests/vectors/login-lines.json.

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

#: Invented, never a real login: the server checks the shapes, the hook prints the pair.
LINK, CODE = "https://kc.example/realms/bus/device", "BCDF-GHJK"
WAITING = {"state": "waiting", "by": "link", "link": LINK, "code": CODE, "expires_in": 500,
           "reason": "waiting for the device login", "join": {"source": "env"},
           "bus": {"on_bus": False, "reason": "login"}}
ON_BUS = {"state": "token", "logged_in_as": "dembaca", "join": {"source": "env"},
          "bus": {"on_bus": True, "name": "tdmd"}}
WORDS = (LINK, CODE, "Login state", "Approve at", "Not on the bus", "On the bus")

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


def test_the_lines_match_the_vectors() -> None:
    """The same lines the sh script and the OpenCode and pi plugins print (login-lines.json)."""
    spec = importlib.util.spec_from_file_location("join", ROOT / "vibe/hooks/join.py")
    join = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(join)
    cases = json.loads((ROOT / "tests/vectors/login-lines.json").read_text())["cases"]
    for case in cases:
        assert join.login_lines(case["body"]) == case["lines"], case["name"]
        assert not any(w in json.dumps(join.login_lines(case["body"]) or [])
                       for w in ("access_token", "refresh_token", "device_code")), case["name"]


class JoinBus(FakeBus):
    """Answers the login routes by a settable state; nothing else waits."""

    def __init__(self, state: dict[str, Any]) -> None:
        super().__init__([{"action": "idle"}], str)
        self.join_state = state

    def answer(self, call: dict[str, Any]) -> dict[str, Any] | None:
        if call["path"] in ("/v1/login/state", "/v1/login/again"):
            self.calls.append(call | {"told": self.told()})
            return self.join_state
        if call["path"] == "/v1/login/shown":
            self.calls.append(call | {"told": self.told()})
            return {}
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


@pytest.fixture(scope="module")
def joined() -> Iterator[Join]:
    """One session whose /choirbus-join answers a waiting login, then an on-bus state."""
    got = Join()
    with (world() as w, FakeModel({"main": [text(REPLY)], "child": [text("no child was planned")]}) as model,
          JoinBus(WAITING) as bus):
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
                 "Login state: waiting"):
        assert line in joined.history["join"], line


def test_no_model_request_for_the_command(joined: Join) -> None:
    """Three commands, two hello turns: only the hello turns reached the model."""
    assert len(joined.requests) == 2


def test_a_shown_login_is_marked(joined: Join) -> None:
    assert joined.shown.count("/v1/login/shown") == 1, "the waiting pair shown was marked once"
    assert "/v1/login/again" in joined.shown


def test_the_bus_line_and_the_again_argument(joined: Join) -> None:
    assert "On the bus: yes as tdmd" in joined.history["on the bus"]
    assert "Logged in as: dembaca" in joined.history["on the bus"]


def test_nothing_left_the_machine(joined: Join) -> None:
    assert joined.egress == []


def test_before_the_first_bus_tool_call() -> None:
    """No server yet: the command says so, to the person alone, and refuses the prompt."""
    with (world() as w, FakeModel({"main": [text(REPLY)], "child": [text("no child")]}) as model):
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
        assert "has not started yet" in history
        assert model.requests["main"] == [], "the prompt never reached the model"
