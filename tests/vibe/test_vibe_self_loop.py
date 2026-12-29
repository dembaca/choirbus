"""The agent sets up the wake loop itself (RT-6.69, #532) in a real Vibe session, against the
fake model and the stand-in bus of test_vibe_e2e.py: the session_start text has the agent
schedule the loop with Vibe's `cron` tool, the loop survives a resume of the session (created
once, still listed), a pass of it while nothing waits is refused — the deny sends
`hide_message`, which Vibe 3.2.1 ignores — and a prompt of the person is never refused.

The resume is driven with the folder trusted, as Vibe asks the person: without trust it loads
no plugin, and nothing refuses the empty passes.

    uv run --directory mcp pytest ../tests/vibe/test_vibe_self_loop.py -rs

How it stays on this machine, and what is skipped without `vibe`: test_vibe_e2e.py.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from test_vibe_e2e import CONFIG, REPLY, ROOT, VIBE, FakeModel, text, world
from test_vibe_wake import CALL_LIMIT_S, LOOP, OWN, AppServer, WakeBus, WAITS

#: What the session_start text has the agent schedule, every 5 minutes; the test asks for
#: 30 s so the pass comes sooner, the shortest interval Vibe allows.
SCHEDULE = {"tool": "cron", "args": {"action": "schedule", "interval_seconds": 30, "prompt": LOOP}}
LIST = {"tool": "cron", "args": {"action": "list"}}

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")


def test_the_texts_agree_on_the_loops_words() -> None:
    """RT-6.69: what the session_start text has the agent schedule is what wake.sh matches."""
    start = (ROOT / "vibe/hooks/probe-session-start.sh").read_text()
    wake = (ROOT / "vibe/hooks/wake.sh").read_text()
    assert json.dumps(LOOP)[1:-1] in start, "the text names title and instructions word for word"
    assert "interval_seconds 300" in start
    assert json.dumps(LOOP) in wake
    assert "hide_message" in wake, "the refused pass is hidden from Vibe 3.2.3 on"


@dataclass
class SelfLoop:
    """What the two app servers left: the turns, the loop store, what the model was told."""

    turns: dict[str, dict[str, Any]] = field(default_factory=dict)
    loops: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    requests: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    egress: list[str] = field(default_factory=list)
    left_running: list[int] = field(default_factory=list)


def _turn(vibe: AppServer, sid: str, message: str, name: str, got: SelfLoop, model: FakeModel) -> None:
    before = len(model.requests["main"])
    vibe.call("turn/start", sessionId=sid, message=[{"type": "text", "text": message}])
    got.turns[name] = vibe.ended.get(timeout=CALL_LIMIT_S)
    got.requests[name] = model.requests["main"][before:]


@pytest.fixture(scope="module")
def self_loop() -> Iterator[SelfLoop]:
    """One session whose agent schedules the loop; its pass is refused; then a trusted resume
    of it, whose quiet pass is refused and whose waiting pass reaches the model."""
    got = SelfLoop()
    with (world() as w, FakeModel({"main": [SCHEDULE, text(REPLY), text(REPLY), LIST, text(REPLY)],
                                   "child": [text("no child was planned")]}) as model,
          WakeBus([{"action": "idle"}], str) as bus):
        for server in (model, bus):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        bus.endpoint_file(w)
        (w.top / "vibe-home/config.toml").write_text(CONFIG.format(url=model.url))
        vibe = AppServer(w, model.url)
        try:
            sid = vibe.start(w.project)
            _turn(vibe, sid, "begin", "create", got, model)
            got.loops["after create"] = vibe.call("loops/list", sessionId=sid)["loops"]
            _turn(vibe, sid, OWN, "own prompt", got, model)
            got.turns["fired pass"] = vibe.ended.get(timeout=90)  # 30 s after the schedule
        finally:
            vibe.end()  # the app server dies; the session and its loops stay in VIBE_HOME
        vibe = AppServer(w, model.url)
        try:
            vibe.call("initialize", clientInfo={"name": "test", "version": "1"})
            vibe._send({"method": "initialized", "params": {}})
            resumed = vibe.call("session/resume", sessionId=sid, agentConfig={
                "cwd": str(w.project), "trustWorkspace": True, "autoApprove": True})
            rid = resumed.get("state", {}).get("session", {}).get("id", sid)
            got.loops["after resume"] = vibe.call("loops/list", sessionId=rid)["loops"]
            _turn(vibe, rid, "is the wake loop still there?", "lists", got, model)
            got.turns["quiet pass"] = vibe.ended.get(timeout=90)    # the next pass, nothing waits
            bus.wake = WAITS
            got.turns["waiting pass"] = vibe.ended.get(timeout=90)  # the pass after that
        finally:
            vibe.end()
            bus.over.set()
            for server in (model, bus):
                server.shutdown()
        got.requests["all"] = model.requests["main"]
        got.asked = [e["payload"]["bus"] for e in w._take("vibe-home/plugin-data/**/probe/events.jsonl")
                     if e["event"] == "wake"]
        got.egress = model.egress
        got.left_running = [m["pid"] for m in w._take("mcp.jsonl") if "pid" in m and _ends(m["pid"])]
        yield got


def _ends(pid: int) -> bool:
    from test_vibe_e2e import _end

    return _end(pid)


def test_the_session_start_text_has_the_model_schedule_the_loop(self_loop: SelfLoop) -> None:
    """RT-6.69: the text reaches the model with the session's first message."""
    first = json.dumps(self_loop.requests["create"][0]["messages"])
    assert "call the tool bus_info" in first
    assert json.dumps(LOOP)[1:-1] in first, "the loop's words, word for word"
    assert "interval_seconds 300" in first
    calls = [c["function"]["name"] for r in self_loop.requests["create"]
             for m in r["messages"] if m.get("role") == "assistant"
             for c in m.get("tool_calls", [])]
    assert calls == ["cron"], calls


def test_the_loop_is_created_once(self_loop: SelfLoop) -> None:
    assert [l.get("prompt") for l in self_loop.loops["after create"]] == [LOOP]


def test_a_resume_keeps_the_loop_listed(self_loop: SelfLoop) -> None:
    """What this can show with a stand-in model: the loop itself survives a resume — still
    one entry, its next fire time aside — and the agent's `cron` list still sees it. That a
    real model would not schedule a second one is obedience, not mechanics."""
    shape = [{k: l.get(k) for k in ("id", "prompt", "intervalSeconds")}
             for l in self_loop.loops["after resume"]]
    assert shape == [{k: l.get(k) for k in ("id", "prompt", "intervalSeconds")}
                     for l in self_loop.loops["after create"]]
    told = json.dumps(self_loop.requests["lists"][-1]["messages"])
    assert "Choirbus wake" in told, "the list answered with our loop"


def test_a_prompt_of_the_human_is_never_refused(self_loop: SelfLoop) -> None:
    """RT-6.69: nor is the bus asked about it."""
    turn = self_loop.turns["own prompt"]
    assert turn.get("skipReason") is None, turn
    assert [OWN in str([m for m in r["messages"] if m["role"] == "user"][-1]["content"])
            for r in self_loop.requests["own prompt"]] == [True]


def test_the_pass_of_the_agent_made_loop_is_refused(self_loop: SelfLoop) -> None:
    """RT-6.69: the deny carries hide_message, which 3.2.1 ignores; the pass never reaches
    the model, and the bus was asked."""
    turn = self_loop.turns["fired pass"]
    assert (turn.get("skipReason") or "").startswith("Choirbus: "), turn
    assert self_loop.asked[0] == "nothing"


def test_after_a_resume_the_quiet_pass_is_refused_and_the_waiting_pass_reaches_the_model(
        self_loop: SelfLoop) -> None:
    """RT-6.69: with the folder trusted, the loop keeps working over a resume."""
    quiet, waiting = self_loop.turns["quiet pass"], self_loop.turns["waiting pass"]
    assert (quiet.get("skipReason") or "").startswith("Choirbus: "), quiet
    assert waiting.get("skipReason") is None, waiting
    prompts = [str([m for m in r["messages"] if m["role"] == "user"][-1]["content"])
               for r in self_loop.requests["all"]]
    assert LOOP in prompts[-1], "the waiting pass reached the model"
    assert self_loop.asked == ["nothing", "nothing", "dm"]


def test_only_the_turns_reached_the_model(self_loop: SelfLoop) -> None:
    assert len(self_loop.requests["all"]) == 6, "create 2, own 1, lists 2, the waiting pass 1"


def test_nothing_left_the_machine(self_loop: SelfLoop) -> None:
    assert self_loop.egress == []


def test_nothing_is_left_running(self_loop: SelfLoop) -> None:
    assert self_loop.left_running == []
