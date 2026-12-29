"""The wake loop of the native Vibe plugin (RT-6.69) in a real Vibe session, against a fake model
and a stand-in for the bus server's hook API: a loop runs only in a session that stays open, so
this drives Vibe's app server, the process behind its terminal UI, over stdio.

    uv run --directory mcp pytest ../tests/vibe/test_vibe_wake.py -rs

How it stays on this machine, and what is skipped without `vibe`: test_vibe_e2e.py. The hook
against the server's own hook API, without Vibe: mcp/tests/test_vibe_turn_end.py.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from test_vibe_e2e import CONFIG, REPLY, VIBE, FakeBus, FakeModel, World, _end, text, world

LOOP = "Choirbus wake\nRead what waits for you on the bus with wait_for_events and deal with it."
#: What the person's own prompts and loops say; the first holds the loop's words.
OWN = f"What does this do: {LOOP}"
OTHER_LOOP = "Tests\nRun the tests."
QUIET = {"wake": False, "reason": "", "count": 0, "text": ""}
WAITS = {"wake": True, "reason": "dm", "count": 1, "text": "Bus: 1 unread"}
CALL_LIMIT_S = 60

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


class WakeBus(FakeBus):
    """Answers GET /v1/wake with `wake` (None: never); nothing ever waits at a turn's end."""

    wake: dict[str, Any] | None = QUIET

    def answer(self, call: dict[str, Any]) -> dict[str, Any] | None:
        got = super().answer(call)
        return self.wake if call["path"] == "/v1/wake" else got


class AppServer:
    """One `vibe-app-server` on stdio: JSON-RPC, one message a line."""

    def __init__(self, w: World, proxy: str) -> None:
        assert VIBE
        self.answers: queue.Queue[dict[str, Any]] = queue.Queue()
        self.ended: queue.Queue[dict[str, Any]] = queue.Queue()
        self.sent = 0
        self.errors = (w.top / "stderr.txt").open("w")
        self.process = subprocess.Popen(
            [str(Path(VIBE).resolve().with_name("vibe-app-server"))], cwd=w.project, env=w.env(proxy),
            start_new_session=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.process.stdout
        for line in self.process.stdout:
            message = json.loads(line)
            if "method" not in message:
                self.answers.put(message)
            elif message["method"] == "turn/completed":
                self.ended.put(message["params"]["turn"])

    def _send(self, message: dict[str, Any]) -> None:
        assert self.process.stdin
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0"} | message).encode() + b"\n")
        self.process.stdin.flush()

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self.sent += 1
        self._send({"id": self.sent, "method": method, "params": params})
        got = self.answers.get(timeout=CALL_LIMIT_S)
        assert got["id"] == self.sent and "result" in got, got
        result: dict[str, Any] = got["result"]
        return result

    def start(self, project: Path) -> str:
        self.call("initialize", clientInfo={"name": "test", "version": "1"})
        self._send({"method": "initialized", "params": {}})
        config = {"cwd": str(project), "trustWorkspace": True, "autoApprove": True}
        return str(self.call("session/start", agentConfig=config)["state"]["session"]["id"])

    def end(self) -> None:
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait()
        self.errors.close()


@dataclass
class Turn:
    """What one turn left: why Vibe skipped it, the prompts the model got, what the hook logged."""

    skipped: str | None
    prompts: list[str]
    asked: list[str]
    seconds: float


@dataclass
class Session:
    turns: dict[str, Turn] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    egress: list[str] = field(default_factory=list)
    left_running: list[int] = field(default_factory=list)


def _drive(w: World, model: FakeModel, bus: WakeBus, vibe: AppServer) -> Session:
    got, sid = Session(), vibe.start(w.project)

    def loop(prompt: str) -> str:
        return str(vibe.call("loops/create", sessionId=sid, interval="1d", prompt=prompt)["loop"]["id"])

    def turn(name: str, method: str, **params: Any) -> None:
        before, began = len(model.requests["main"]), time.monotonic()
        vibe.call(method, sessionId=sid, **params)
        ended = vibe.ended.get(timeout=CALL_LIMIT_S)
        asked = [e["payload"]["bus"] for e in w._take("vibe-home/plugin-data/**/probe/events.jsonl")
                 if e["event"] == "wake"]
        prompts = [str([m for m in r["messages"] if m["role"] == "user"][-1]["content"])
                   for r in model.requests["main"][before:]]
        got.turns[name] = Turn(ended.get("skipReason"), prompts, asked, time.monotonic() - began)

    wake, other = loop(LOOP), loop(OTHER_LOOP)
    turn("no server", "loops/run", loopId=wake)
    bus.endpoint_file(w)
    turn("quiet", "loops/run", loopId=wake)
    bus.wake = None
    turn("silent", "loops/run", loopId=wake)
    bus.wake = QUIET
    turn("own prompt", "turn/start", message=[{"type": "text", "text": OWN}])
    turn("other loop", "loops/run", loopId=other)
    bus.wake = WAITS
    turn("waits", "loops/run", loopId=wake)
    got.history = vibe.call("session/history/list", sessionId=sid)["items"]
    return got


@pytest.fixture(scope="module")
def session() -> Iterator[Session]:
    """One session with the wake loop and another loop, each pass made due at once."""
    with (world() as w, FakeModel({"main": [text(REPLY)], "child": [text("no child was planned")]}) as model,
          WakeBus([{"action": "idle"}], str) as bus):
        for server in (model, bus):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        (w.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
        vibe = AppServer(w, model.url)
        try:
            got = _drive(w, model, bus, vibe)
        finally:
            vibe.end()
            bus.over.set()
            for server in (model, bus):
                server.shutdown()
        got.egress = model.egress
        got.left_running = [m["pid"] for m in w._take("mcp.jsonl") if "pid" in m and _end(m["pid"])]
        yield got


@pytest.mark.parametrize(("name", "came"), [("no server", "no server"), ("quiet", "nothing"), ("silent", "status 0")])
def test_an_empty_pass_makes_no_request_to_the_model(session: Session, name: str, came: str) -> None:
    """RT-6.69: also in doubt."""
    turn = session.turns[name]
    assert turn.prompts == []
    assert turn.asked == [came]
    assert (turn.skipped or "").startswith("Choirbus: "), turn


def test_a_silent_server_holds_the_session_less_than_the_hooks_time(session: Session) -> None:
    assert session.turns["silent"].seconds < 15


def test_a_pass_reaches_the_model_when_something_waits(session: Session) -> None:
    """RT-6.69: also after passes that were refused."""
    turn = session.turns["waits"]
    assert turn.asked == ["dm"]
    assert [LOOP in p for p in turn.prompts] == [True], turn
    assert turn.skipped is None


@pytest.mark.parametrize(("name", "prompt"), [("own prompt", OWN), ("other loop", OTHER_LOOP)])
def test_another_prompt_is_never_refused(session: Session, name: str, prompt: str) -> None:
    """RT-6.69: nor is the bus asked about it."""
    turn = session.turns[name]
    assert turn.asked == []
    assert [prompt in p for p in turn.prompts] == [True], turn


def test_what_an_empty_pass_leaves_in_the_session(session: Session) -> None:
    """The person sees that the loop ran; the model never gets the refused prompt, not later either."""
    fired = [e for e in session.history if (e.get("detail") or {}).get("kind") == "scheduled_loop_fired"]
    assert len(fired) == 5
    refused = [e for e in session.history if (e.get("outcome") or {}).get("type") == "discarded"]
    assert len(refused) == 3


def test_nothing_left_the_machine(session: Session) -> None:
    assert session.egress == []


def test_nothing_is_left_running(session: Session) -> None:
    assert session.left_running == []
