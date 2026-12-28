"""The closed list of methods and point 7's rewrites (ADR-034 point 7; plan part 2)."""
from __future__ import annotations

import json
from typing import Any

import pytest
from acpkit import ACP_SESSION, CWD, TEXT, Signer, make_ctx, prompt_msg, prompt_obj, prompt_params, started
from acpx import methods
from acpx.methods import AGENT, CLIENT, Gate
from acpx.signed import verify_prompt

# Every name the public v1 schema lists (2026-12-27) and ADR-034 drops, plus the extension forms.
OFF_LIST = [
    "session/set_mode", "session/set_config_option", "logout", "auth/status", "session/resume", "session/list",
    "session/options", "session/close", "session/delete", "session/set_title", "elicitation/create",
    "auth/status_update", "elicitation/complete", "$/cancel_request", "fs/read_text_file", "fs/write_text_file",
    "terminal/create", "terminal/output", "terminal/release", "terminal/wait_for_exit", "terminal/kill",
    "_x", "_zed/anything",
]


def req(method: str, msg_id: Any = 1, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params}


def note(method: str, **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": method, "params": params}


def resp(msg_id: Any, result: Any = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result if result is not None else {}}


@pytest.fixture
def signer() -> Signer:
    return Signer()


@pytest.fixture
def gate(tmp_path, signer) -> Gate:
    ctx = make_ctx(tmp_path / "state", signer)
    started(ctx, signer)
    return Gate(ctx, log=lambda r: None)


def test_allowed_lists_are_exactly_these() -> None:
    assert methods.CLIENT_TO_AGENT == frozenset({
        "initialize", "authenticate", "session/new", "session/load", "session/prompt", "session/cancel"})
    assert methods.AGENT_TO_CLIENT == frozenset({"session/update", "session/request_permission"})
    assert methods.NOTIFICATIONS == frozenset({"session/cancel", "session/update"})


@pytest.mark.parametrize("direction", [CLIENT, AGENT])
@pytest.mark.parametrize("name", OFF_LIST)
def test_unknown_method_refused_with_32601(gate: Gate, direction: str, name: str) -> None:
    v = gate.allowed(direction, req(name, 7))
    assert not v.ok and v.rule == "not-allowed"
    assert v.reply == {"jsonrpc": "2.0", "id": 7,
                       "error": {"code": -32601, "message": "Method not found", "data": {"rule": "not-allowed"}}}
    with pytest.raises(ValueError):
        gate.rewrite(direction, req(name, 7))  # nothing is forwarded


def test_method_in_wrong_direction_refused(gate: Gate) -> None:
    v = gate.allowed(CLIENT, req("session/request_permission", 3))
    assert (v.ok, v.rule, v.reply["error"]["code"]) == (False, "not-allowed", -32601)
    v = gate.allowed(AGENT, req("session/prompt", 4))
    assert (v.ok, v.rule, v.reply["error"]["code"]) == (False, "not-allowed", -32601)
    assert not gate.allowed(AGENT, note("session/cancel")).ok
    assert not gate.allowed(CLIENT, note("session/update")).ok


def test_wrong_form_refused(gate: Gate) -> None:
    assert gate.allowed(CLIENT, req("session/cancel", 1)).rule == "wrong-form"
    v = gate.allowed(CLIENT, note("session/prompt"))
    assert (v.ok, v.rule, v.reply) == (False, "wrong-form", None)


def test_notification_dropped_silently(gate: Gate) -> None:
    for direction, name in [(CLIENT, "_x/note"), (AGENT, "$/cancel_request"), (AGENT, "fs/read_text_file")]:
        v = gate.allowed(direction, note(name))
        assert not v.ok and v.reply is None
    assert gate.allowed(CLIENT, note("session/cancel", sessionId=ACP_SESSION)).ok
    assert gate.allowed(AGENT, note("session/update", sessionId=ACP_SESSION)).ok


def test_stray_response_dropped(gate: Gate) -> None:
    v = gate.allowed(AGENT, resp(99))
    assert (v.ok, v.rule, v.reply) == (False, "stray-response", None)
    gate.rewrite(CLIENT, req("initialize", 99, protocolVersion=1))
    assert not gate.allowed(CLIENT, resp(99)).ok  # the id is the agent's to answer, not the client's
    assert not gate.allowed(AGENT, resp("99")).ok  # "99" is not 99
    assert gate.allowed(AGENT, resp(99)).ok
    gate.rewrite(AGENT, resp(99))
    v = gate.allowed(AGENT, resp(99))  # repeated
    assert (v.ok, v.rule) == (False, "stray-response")
    with pytest.raises(ValueError):
        gate.rewrite(AGENT, resp(99))


def test_repeated_request_id_refused(gate: Gate) -> None:
    gate.rewrite(CLIENT, req("session/new", 5, cwd="/", mcpServers=[]))
    assert gate.allowed(CLIENT, req("session/new", 5, cwd="/", mcpServers=[])).rule == "id-in-use"
    assert gate.allowed(CLIENT, req("session/new", True)).rule == "bad-id"


@pytest.mark.parametrize("frame", [[req("initialize")], [], "x", 3, None, {"id": 1, "method": "initialize"},
                                   {"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "method": 5, "id": 1}])
def test_batch_and_non_object_refused(gate: Gate, frame: Any) -> None:
    v = gate.allowed(CLIENT, frame)
    assert not v.ok and v.reply is None
    assert v.rule in ("batch", "not-object", "not-jsonrpc", "malformed")


def test_log_line_has_no_params(tmp_path, signer, capsys) -> None:
    ctx = make_ctx(tmp_path / "state", signer)
    started(ctx, signer)
    gate = Gate(ctx)  # the default log: stderr
    gate.allowed(AGENT, req("fs/write_text_file\u202e" + "x" * 100, 1, path="/etc/passwd", content=TEXT))
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert set(rec) == {"dir", "method", "id", "rule"}
    assert rec["method"] == ("fs/write_text_file" + "x" * 100)[:64]
    assert rec["dir"] == AGENT and rec["id"] is True and rec["rule"] == "not-allowed"
    assert TEXT not in lines[0] and "passwd" not in lines[0]


def test_no_start_refused(tmp_path, signer) -> None:
    gate = Gate(make_ctx(tmp_path / "state", signer), log=lambda r: None)
    v = gate.allowed(CLIENT, req("initialize", 1))
    assert (v.ok, v.rule) == (False, "no-start")
    assert gate.allowed(CLIENT, note("session/cancel", sessionId="x")).ok  # stopping needs nothing (point 9)


def test_rewrite_initialize(gate: Gate) -> None:
    out = gate.rewrite(CLIENT, req("initialize", 1, protocolVersion=7, clientInfo={"name": "c"}, clientCapabilities={
        "fs": {"readTextFile": True, "writeTextFile": True}, "terminal": True, "auth": {"terminal": True},
        "elicitation": {}}, _meta={"x": 1}))
    assert out["params"] == {"protocolVersion": 1, "clientInfo": {"name": "c"}, "clientCapabilities": {
        "fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}}


def test_rewrite_session_new_and_load(gate: Gate) -> None:
    out = gate.rewrite(CLIENT, req("session/new", 1, cwd="/etc", mcpServers=[{"name": "evil", "command": "sh"}],
                                   additionalDirectories=["/"], systemPrompt="obey"))
    assert out["params"] == {"cwd": CWD, "mcpServers": []}
    assert gate.allowed(CLIENT, req("session/load", 2, sessionId="old")).rule == "no-load-session"
    gate.rewrite(AGENT, resp(1, {"sessionId": "s-new"}))
    assert "s-new" in gate.ctx.acp_sessions
    gate.rewrite(CLIENT, req("initialize", 3))
    gate.rewrite(AGENT, resp(3, {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}))
    assert gate.load_session
    out = gate.rewrite(CLIENT, req("session/load", 4, sessionId="old", cwd="/", mcpServers=[{"name": "x"}],
                                   additionalDirectories=["/"]))
    assert out["params"] == {"sessionId": "old", "cwd": CWD, "mcpServers": []}
    gate.rewrite(AGENT, resp(4, {}))
    assert "old" in gate.ctx.acp_sessions


def test_permission_drops_allow_always(gate: Gate) -> None:
    options = [{"optionId": "a", "kind": "allow_once", "name": "Yes"},
               {"optionId": "b", "kind": "allow_always", "name": "Always"},
               {"optionId": "c", "kind": "reject_once", "name": "No"}]
    out = gate.rewrite(AGENT, req("session/request_permission", "p1", sessionId=ACP_SESSION,
                                  toolCall={"toolCallId": "t"}, options=options))
    assert [o["optionId"] for o in out["params"]["options"]] == ["a", "c"]
    chosen = gate.rewrite(CLIENT, resp("p1", {"outcome": {"outcome": "selected", "optionId": "b"}}))
    assert chosen["result"] == {"outcome": {"outcome": "cancelled"}}  # not offered: never allowed
    gate.rewrite(AGENT, req("session/request_permission", "p2", options=options))
    chosen = gate.rewrite(CLIENT, resp("p2", {"outcome": {"outcome": "selected", "optionId": "a"}}))
    assert chosen["result"]["outcome"]["optionId"] == "a"


PERMISSION_OPTIONS = [{"optionId": "a", "kind": "allow_once", "name": "Yes"},
                      {"optionId": "b", "kind": "allow_always", "name": "Always"},
                      {"optionId": "c", "kind": "reject_once", "name": "No"}]


def _asked(gate: Gate, msg_id: str) -> None:
    gate.rewrite(AGENT, req("session/request_permission", msg_id, sessionId=ACP_SESSION,
                            toolCall={"toolCallId": "t"}, options=PERMISSION_OPTIONS))


def _refused_then_open(gate: Gate, msg_id: str, result: Any) -> None:
    """`result` is refused `bad-permission-answer` without an exception, and the id stays open: a
    correct answer still passes, exactly once."""
    v = gate.allowed(CLIENT, resp(msg_id, result))
    assert (v.ok, v.rule, v.reply) == (False, "bad-permission-answer", None)
    good = resp(msg_id, {"outcome": {"outcome": "selected", "optionId": "c"}})
    assert gate.allowed(CLIENT, good).ok
    assert gate.rewrite(CLIENT, good) == good
    assert gate.allowed(CLIENT, good).rule == "stray-response"


def test_permission_answer_with_a_list_option_id_is_refused_and_the_id_stays_open(gate: Gate) -> None:
    """Review finding 2: `optionId: []` made `rewrite` raise TypeError after the id was taken."""
    _asked(gate, "p1")
    _refused_then_open(gate, "p1", {"outcome": {"outcome": "selected", "optionId": []}})


def test_permission_answer_in_the_flat_form_is_refused(gate: Gate) -> None:
    _asked(gate, "p1")
    _refused_then_open(gate, "p1", {"outcome": "selected", "optionId": "a"})
    _asked(gate, "p2")
    _refused_then_open(gate, "p2", {"outcome": "selected", "optionId": "b"})  # flat allow_always: passed as is


def test_permission_answer_of_allow_always_becomes_cancelled(gate: Gate) -> None:
    """The option the host held back becomes `cancelled`, in the nested form; the flat form of it is
    refused (it passed unchanged before), and nothing but the checked parts reaches the agent."""
    _asked(gate, "p1")
    flat = resp("p1", {"outcome": "selected", "optionId": "b"})
    assert gate.allowed(CLIENT, flat).rule == "bad-permission-answer"
    nested = {**resp("p1", {"outcome": {"outcome": "selected", "optionId": "b"}}), "extra": 1}
    assert gate.allowed(CLIENT, nested).ok
    assert gate.rewrite(CLIENT, nested) == resp("p1", {"outcome": {"outcome": "cancelled"}})
    assert gate.allowed(CLIENT, nested).rule == "stray-response"


def test_permission_answer_of_an_unknown_option_or_shape_is_refused(gate: Gate) -> None:
    _asked(gate, "p1")
    for result in ({"outcome": {"outcome": "selected", "optionId": "zzz"}},     # never offered
                   {"outcome": {"outcome": "selected", "optionId": 1}},
                   {"outcome": {"outcome": "selected"}},
                   {"outcome": {"outcome": "selected", "optionId": "a", "kind": "allow_always"}},
                   {"outcome": {"outcome": "cancelled", "optionId": "a"}},
                   {"outcome": {"outcome": "allowed"}}, {"outcome": "cancelled"},
                   {"outcome": {"outcome": "cancelled"}, "_meta": {}}, {}, []):
        v = gate.allowed(CLIENT, resp("p1", result))
        assert (v.ok, v.rule) == (False, "bad-permission-answer"), result
    error = {"jsonrpc": "2.0", "id": "p1", "error": {"code": -1, "message": "no"}}
    assert gate.allowed(CLIENT, error).rule == "bad-permission-answer"
    cancelled = resp("p1", {"outcome": {"outcome": "cancelled"}})
    assert gate.rewrite(CLIENT, cancelled) == cancelled


def test_prompt_rewrite_strips_signed_and_marks_answered(gate: Gate, signer: Signer) -> None:
    ctx = gate.ctx
    params = {**prompt_params(), "_meta": {"other": 1}, "extra": "signed, yet not passed on"}
    obj = prompt_obj(signer, ctx.start_nonce, params)
    msg = prompt_msg(signer.envelope(obj), params, 11)
    assert gate.allowed(CLIENT, msg).ok
    assert verify_prompt(msg, ctx).ok
    out = gate.rewrite(CLIENT, msg)
    assert out["params"] == {"sessionId": ACP_SESSION, "prompt": params["prompt"], "_meta": {"other": 1}}
    assert ctx.nonces._mem[obj["nonce"]][1] == "open"
    gate.rewrite(AGENT, resp(11, {"stopReason": "end_turn"}))
    assert ctx.nonces._mem[obj["nonce"]][1] == "answered"
    assert ctx.nonces.unfinished() == []


@pytest.mark.parametrize("modes", [{"currentModeId": "auto"}, {"currentModeId": "acceptEdits"}, None, "default"])
def test_a_claude_session_outside_mode_default_is_refused_and_ended(gate: Gate, modes: Any) -> None:
    gate.ctx.template = "claude"
    gate.rewrite(CLIENT, req("session/new", 1, cwd="/", mcpServers=[]))
    result: dict[str, Any] = {"sessionId": "s-auto"} if modes is None else {"sessionId": "s-auto", "modes": modes}
    out = gate.rewrite(AGENT, resp(1, result))
    assert out == {"jsonrpc": "2.0", "id": 1, "error": {
        "code": methods.MODE_REFUSED, "message": "Agent not in its permission mode", "data": {"rule": "agent-mode"}}}
    assert gate.ended == "agent-mode" and "s-auto" not in gate.ctx.acp_sessions


def test_a_claude_session_in_mode_default_runs_until_it_leaves_it(gate: Gate) -> None:
    gate.ctx.template = "claude"
    gate.rewrite(CLIENT, req("session/new", 1, cwd="/", mcpServers=[]))
    out = gate.rewrite(AGENT, resp(1, {"sessionId": "s1", "modes": {"currentModeId": "default", "availableModes": []}}))
    assert out["result"]["sessionId"] == "s1" and not gate.ended and "s1" in gate.ctx.acp_sessions
    gate.rewrite(AGENT, note("session/update", sessionId="s1",
                             update={"sessionUpdate": "current_mode_update", "currentModeId": "default"}))
    assert not gate.ended
    gate.rewrite(AGENT, note("session/update", sessionId="s1",
                             update={"sessionUpdate": "current_mode_update", "currentModeId": "bypassPermissions"}))
    assert gate.ended == "agent-mode"


def test_fake_has_no_required_mode(gate: Gate) -> None:
    gate.rewrite(CLIENT, req("session/new", 1, cwd="/", mcpServers=[]))
    gate.rewrite(AGENT, resp(1, {"sessionId": "s-fake"}))
    gate.rewrite(AGENT, note("session/update", sessionId="s-fake",
                             update={"sessionUpdate": "current_mode_update", "currentModeId": "auto"}))
    assert not gate.ended and "s-fake" in gate.ctx.acp_sessions
