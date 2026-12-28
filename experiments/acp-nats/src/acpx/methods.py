"""The closed list of ACP methods the host passes, and what it changes in them (ADR-034 point 7).

`Gate.allowed(direction, frame)` says whether a frame may pass; `Gate.rewrite(direction, frame)` is
the last step before the host forwards it: it gives the frame to forward and records a forwarded
request's id as open, so that exactly one response to it passes back. `direction` is the side the
frame came from: "client" (client -> agent) or "agent" (agent -> client).

- A refused **request** gets `Verdict.reply`, the host's own JSON-RPC answer (-32601 "Method not
  found", `data.rule`), sent back on the side it came from, so the sender never waits forever.
- A refused **notification**, **response** or malformed frame is dropped with no answer.
- The client's answer to `session/request_permission` is checked before its id is taken: only
  `{"outcome": {"outcome": "cancelled"}}` or `{"outcome": {"outcome": "selected", "optionId": <one the
  host forwarded>}}`. The choice of an option the host held back (`allow_always`) becomes `cancelled`;
  any other answer is refused `bad-permission-answer` and the id stays open for a correct one.
- Each refusal writes one JSON line to stderr: the direction, the method (ASCII, at most 64
  characters), whether the frame had an id, and the rule. Never `params`: that is content.
"""
from __future__ import annotations

import json
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .signed import SessionContext

CLIENT = "client"
AGENT = "agent"

# ADR-034 point 7. A test holds both against a spelled-out literal.
CLIENT_TO_AGENT = frozenset({"initialize", "authenticate", "session/new", "session/load", "session/prompt",
                             "session/cancel"})
AGENT_TO_CLIENT = frozenset({"session/update", "session/request_permission"})
NOTIFICATIONS = frozenset({"session/cancel", "session/update"})  # the rest of both lists are requests

NOT_FOUND = -32601   # JSON-RPC 2.0's "Method not found"
REFUSED = -32010     # a signed word refused (ours, in JSON-RPC's server range)
UNFINISHED = -32011  # a prompt whose nonce a crashed host spent and never saw answered
MODE_REFUSED = -32013  # a session the agent opened in another permission mode than its template's

#: The permission mode an agent's session must be in, by template: the client's permission questions
#: count only there (ADR-034 point 7). `claude`'s adapter starts in `auto` without a setting, and there
#: Claude Code decides alone what it does unasked. A session/new or session/load answered in another
#: mode, or without one, is refused and the session ended; so is a later current_mode_update away from it.
REQUIRED_MODE = {"claude": "default"}

# What the host tells the agent the client can do: nothing (no fs, no terminal, no auth.terminal,
# no elicitation).
CLIENT_CAPABILITIES = {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False}
PROTOCOL_VERSION = 1
SIGNED_META = "choirbus/signed"  # the key in a prompt's `_meta` its envelope travels under


@dataclass(frozen=True)
class Verdict:
    ok: bool
    rule: str = "ok"
    reply: dict[str, Any] | None = None


PASS = Verdict(True)


def log_line(record: dict[str, Any]) -> None:
    """One JSON line on stderr. Callers put no content in it."""
    sys.stderr.write(json.dumps(record, sort_keys=True, ensure_ascii=True) + "\n")


def error_reply(msg_id: Any, code: int, message: str, rule: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message, "data": {"rule": rule}}}


def id_key(value: Any) -> str | None:
    """A JSON-RPC id as a key (1 and "1" stay apart); None for an id that is no int or string."""
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return json.dumps(value)


def _ascii(text: Any, limit: int = 64) -> str:
    if not isinstance(text, str):
        return ""
    return "".join(c for c in text if " " <= c <= "~")[:limit]


def _other(direction: str) -> str:
    if direction not in (CLIENT, AGENT):
        raise ValueError(f"direction is {CLIENT!r} or {AGENT!r}")
    return AGENT if direction == CLIENT else CLIENT


def classify(msg: Any) -> tuple[str, str]:
    """(form, rule): form is request, notification, response, or bad with the rule saying why."""
    if isinstance(msg, list):
        return "bad", "batch"
    if not isinstance(msg, dict):
        return "bad", "not-object"
    if msg.get("jsonrpc") != "2.0":
        return "bad", "not-jsonrpc"
    if "method" in msg:
        if not isinstance(msg["method"], str) or "result" in msg or "error" in msg:
            return "bad", "malformed"
        return ("request" if "id" in msg else "notification"), ""
    if "id" in msg and (("result" in msg) != ("error" in msg)):
        return "response", ""
    return "bad", "malformed"


def _params(msg: dict[str, Any]) -> dict[str, Any]:
    p = msg.get("params")
    return p if isinstance(p, dict) else {}


def _option_ids(options: Any) -> set[str]:
    """The string `optionId`s of a permission request's `options`."""
    if not isinstance(options, list):
        return set()
    return {o["optionId"] for o in options if isinstance(o, dict) and isinstance(o.get("optionId"), str)}


def _pick(params: dict[str, Any], *names: str) -> dict[str, Any]:
    return {k: params[k] for k in names if k in params}


def unsigned_params(params: dict[str, Any]) -> dict[str, Any]:
    """`params` without `_meta["choirbus/signed"]`, and without `_meta` when that leaves it empty: what a
    prompt's `digest` covers and what reaches the agent."""
    out = dict(params)
    meta = out.pop("_meta", None)
    if isinstance(meta, dict):
        meta = {k: v for k, v in meta.items() if k != SIGNED_META}
        if meta:
            out["_meta"] = meta
    elif meta is not None:
        out["_meta"] = meta
    return out


class Gate:
    """The closed list for one tunnel, with its open ids. `ctx` is the session's context: the signed
    start's `cwd`, the agent's session ids, the prompts' nonces (`signed.SessionContext`)."""

    def __init__(self, ctx: SessionContext, log: Callable[[dict[str, Any]], None] = log_line) -> None:
        self.ctx = ctx
        self.load_session = False  # the agent named `loadSession` in its answer to `initialize`
        self._open: dict[str, dict[str, str]] = {CLIENT: {}, AGENT: {}}  # requester -> id -> method
        self._loading: dict[str, str] = {}  # id of a forwarded session/load -> its sessionId
        # id of a forwarded permission request -> (option ids forwarded, option ids held back)
        self._options: dict[str, tuple[set[str], set[str]]] = {}
        self._log = log
        self.ended = ""  # a rule when the host must end the session (the agent left its permission mode)

    # --- allowed ---------------------------------------------------------------------------

    def allowed(self, direction: str, msg: Any) -> Verdict:
        verdict = self._judge(direction, msg)
        if not verdict.ok:
            self._log({"dir": direction, "method": _ascii(msg.get("method")) if isinstance(msg, dict) else "",
                       "id": isinstance(msg, dict) and "id" in msg, "rule": verdict.rule})
        return verdict

    def _judge(self, direction: str, msg: Any) -> Verdict:
        _other(direction)
        form, rule = classify(msg)
        if form == "bad":
            return Verdict(False, rule)
        if form == "response":
            return self._response_verdict(direction, msg)
        rule = self._method_rule(direction, msg["method"], form) or self._id_rule(direction, msg, form)
        if not rule:
            return PASS
        reply = error_reply(msg["id"], NOT_FOUND, "Method not found", rule) if form == "request" else None
        return Verdict(False, rule, reply)

    def _method_rule(self, direction: str, method: str, form: str) -> str:
        names = CLIENT_TO_AGENT if direction == CLIENT else AGENT_TO_CLIENT
        if method not in names:
            return "not-allowed"
        if (method in NOTIFICATIONS) != (form == "notification"):
            return "wrong-form"
        if method == "session/load" and not self.load_session:
            return "no-load-session"
        if direction == CLIENT and form == "request" and self.ctx.start_nonce is None:
            return "no-start"  # ADR-034 point 6: they count only inside a session whose start was signed
        return ""

    def _response_verdict(self, direction: str, msg: dict[str, Any]) -> Verdict:
        key = id_key(msg["id"])
        method = self._open[_other(direction)].get(key) if key is not None else None
        if method is None:
            return Verdict(False, "stray-response")
        if direction == CLIENT and method == "session/request_permission" \
                and not self._permission_choice(key, msg):
            return Verdict(False, "bad-permission-answer")
        return PASS

    def _permission_choice(self, key: str, msg: dict[str, Any]) -> str:
        """`cancelled`, `selected` (an option the host forwarded), `held` (one it held back), or "" for
        any other answer. Only these shapes, nothing beside them: `{"outcome": {"outcome": "cancelled"}}`,
        `{"outcome": {"outcome": "selected", "optionId": <str>}}`."""
        result = msg.get("result")
        outcome = result.get("outcome") if isinstance(result, dict) and set(result) == {"outcome"} else None
        if outcome == {"outcome": "cancelled"}:
            return "cancelled"
        if not (isinstance(outcome, dict) and set(outcome) == {"outcome", "optionId"}
                and outcome["outcome"] == "selected" and isinstance(outcome["optionId"], str)):
            return ""
        forwarded, held = self._options.get(key, (set(), set()))
        if outcome["optionId"] in forwarded:
            return "selected"
        return "held" if outcome["optionId"] in held else ""

    def _id_rule(self, direction: str, msg: dict[str, Any], form: str) -> str:
        if form != "request":
            return ""
        key = id_key(msg["id"])
        if key is None:
            return "bad-id"
        return "id-in-use" if key in self._open[direction] else ""

    # --- rewrite ---------------------------------------------------------------------------

    def rewrite(self, direction: str, msg: dict[str, Any]) -> dict[str, Any]:
        """The frame to forward, as point 7 changes it. Call it only for a frame `allowed` passed,
        right before forwarding: a forwarded request's id is recorded as open here."""
        if not self._judge(direction, msg).ok:
            raise ValueError("rewrite takes only a frame allowed passes")
        form, _ = classify(msg)
        if form == "response":
            return self._response(direction, msg)
        if direction == AGENT and msg["method"] == "session/update":
            self._watch_mode(msg)
        out = dict(msg)
        fix = _REWRITES.get((direction, msg["method"]))
        if fix is not None:
            out["params"] = fix(self, msg)
        if form == "request":
            self._record(direction, msg, out)
        return out

    def _record(self, direction: str, msg: dict[str, Any], out: dict[str, Any]) -> None:
        key = id_key(msg["id"])
        assert key is not None
        self._open[direction][key] = msg["method"]
        sid = _params(msg).get("sessionId")
        if msg["method"] == "session/load" and isinstance(sid, str):
            self._loading[key] = sid
        if msg["method"] == "session/request_permission":
            forwarded = _option_ids(_params(out).get("options"))
            self._options[key] = (forwarded, _option_ids(_params(msg).get("options")) - forwarded)

    def _response(self, direction: str, msg: dict[str, Any]) -> dict[str, Any]:
        key = id_key(msg["id"])
        assert key is not None
        method = self._open[_other(direction)].pop(key)
        if direction == AGENT:
            self._agent_answered(key, method, msg)
            if self.ended and method in ("session/new", "session/load") and "result" in msg:
                return error_reply(msg["id"], MODE_REFUSED, "Agent not in its permission mode", self.ended)
            return msg
        if method == "session/request_permission":
            return self._permission_answer(key, msg)
        return msg

    def _agent_answered(self, key: str, method: str, msg: dict[str, Any]) -> None:
        result = msg.get("result")
        result = result if isinstance(result, dict) else {}
        loading = self._loading.pop(key, None)
        if method == "session/prompt":
            nonce = self.ctx.prompt_nonces.pop(key, None)
            if nonce is not None:
                self.ctx.nonces.answered(nonce)
        elif method == "initialize":
            caps = result.get("agentCapabilities")
            self.load_session = isinstance(caps, dict) and caps.get("loadSession") is True
        elif method in ("session/new", "session/load") and "result" in msg and not self._mode_ok(method, result):
            self.ended = "agent-mode"
        elif method == "session/new" and isinstance(result.get("sessionId"), str):
            self.ctx.acp_sessions.add(result["sessionId"])
        elif method == "session/load" and "result" in msg and isinstance(loading, str):
            self.ctx.acp_sessions.add(loading)

    def _mode_ok(self, method: str, result: dict[str, Any]) -> bool:
        """Whether the answer to `method` names the template's `REQUIRED_MODE` (true for a template without one)."""
        want = REQUIRED_MODE.get(self.ctx.template or "")
        if want is None:
            return True
        modes = result.get("modes")
        current = modes.get("currentModeId") if isinstance(modes, dict) else None
        self._log({"dir": AGENT, "method": method, "mode": _ascii(current) if isinstance(current, str) else ""})
        return current == want

    def _watch_mode(self, msg: dict[str, Any]) -> None:
        """An agent's `session/update` that moves its mode away from the template's `REQUIRED_MODE` ends it."""
        want = REQUIRED_MODE.get(self.ctx.template or "")
        update = _params(msg).get("update")
        if want is None or not isinstance(update, dict) or update.get("sessionUpdate") != "current_mode_update":
            return
        if update.get("currentModeId") != want:
            self._log({"dir": AGENT, "method": "session/update", "mode": _ascii(str(update.get("currentModeId")))})
            self.ended = "agent-mode"

    def _permission_answer(self, key: str, msg: dict[str, Any]) -> dict[str, Any]:
        """The answer `_judge` passed, rebuilt from its checked parts; the choice of an option the host held
        back (an `allow_always`) becomes `cancelled`."""
        choice = self._permission_choice(key, msg)
        self._options.pop(key, None)
        outcome = {"outcome": "cancelled"} if choice in ("cancelled", "held") else msg["result"]["outcome"]
        return {"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": dict(outcome)}}

    def _cwd(self) -> str:
        if self.ctx.cwd is None:
            raise ValueError("no signed start: no working directory")
        return self.ctx.cwd


# --- point 7's rewrites, by (direction, method): each gives the new params ---------------------

def _initialize(gate: Gate, msg: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"protocolVersion": PROTOCOL_VERSION, "clientCapabilities": CLIENT_CAPABILITIES}
    info = _params(msg).get("clientInfo")
    if isinstance(info, dict):
        out["clientInfo"] = info
    return out


def _session_new(gate: Gate, msg: dict[str, Any]) -> dict[str, Any]:
    return {"cwd": gate._cwd(), "mcpServers": []}


def _session_load(gate: Gate, msg: dict[str, Any]) -> dict[str, Any]:
    return {**_pick(_params(msg), "sessionId"), "cwd": gate._cwd(), "mcpServers": []}


def _session_prompt(gate: Gate, msg: dict[str, Any]) -> dict[str, Any]:
    return _pick(unsigned_params(_params(msg)), "sessionId", "prompt", "_meta")


def _request_permission(gate: Gate, msg: dict[str, Any]) -> dict[str, Any]:
    params = dict(_params(msg))
    options = params.get("options")
    if isinstance(options, list):
        params["options"] = [o for o in options if not (isinstance(o, dict) and o.get("kind") == "allow_always")]
    return params


_REWRITES: dict[tuple[str, str], Callable[[Gate, dict[str, Any]], dict[str, Any]]] = {
    (CLIENT, "initialize"): _initialize,
    (CLIENT, "authenticate"): lambda gate, msg: _pick(_params(msg), "methodId"),
    (CLIENT, "session/new"): _session_new,
    (CLIENT, "session/load"): _session_load,
    (CLIENT, "session/prompt"): _session_prompt,
    (CLIENT, "session/cancel"): lambda gate, msg: _pick(_params(msg), "sessionId"),
    (AGENT, "session/request_permission"): _request_permission,
}
