"""The closed method lists (#1473) — stub until 3syn's module lands.

Same interface as 3syn's `methods.py`: `Gate(ctx).allowed(direction, msg) -> Verdict(ok, rule,
reply)` and `Gate.rewrite(direction, msg)`, called last, right before forwarding: only there a
request's id becomes open, and the agent's response to a prompt marks its nonce answered.
`direction` is the side a message came from: "client" or "agent". The stub keeps the lists,
`no-start`, stray responses and the prompt's `_meta` stripping; not the permission rewrite or
the refusal log lines.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .signed import SessionContext

CLIENT, AGENT = "client", "agent"
CLIENT_TO_AGENT = frozenset({"initialize", "authenticate", "session/new", "session/load",
                             "session/prompt", "session/cancel"})
AGENT_TO_CLIENT = frozenset({"session/update", "session/request_permission"})
NOTIFICATIONS = frozenset({"session/cancel", "session/update"})
NOT_FOUND, REFUSED, UNFINISHED = -32601, -32010, -32011
SIGNED_META = "choirbus/signed"


@dataclass(frozen=True)
class Verdict:
    ok: bool
    rule: str = "ok"
    reply: dict[str, Any] | None = None


PASS = Verdict(True)


def error_reply(msg_id: Any, code: int, message: str, rule: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message, "data": {"rule": rule}}}


def id_key(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return json.dumps(value)


def unsigned_params(params: dict[str, Any]) -> dict[str, Any]:
    out = dict(params)
    meta = out.pop("_meta", None)
    if isinstance(meta, dict):
        meta = {k: v for k, v in meta.items() if k != SIGNED_META}
    if meta:
        out["_meta"] = meta
    return out


def _form(msg: Any) -> str:
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return "bad"
    if isinstance(msg.get("method"), str):
        return "request" if "id" in msg else "notification"
    return "response" if "id" in msg and (("result" in msg) != ("error" in msg)) else "bad"


class Gate:  # stub until 3syn's module lands
    def __init__(self, ctx: SessionContext) -> None:
        self.ctx = ctx
        self.load_session = False
        self._open: dict[str, dict[str, str]] = {CLIENT: {}, AGENT: {}}  # requester -> id -> method
        self._loading: dict[str, str] = {}

    def allowed(self, direction: str, msg: Any) -> Verdict:
        form = _form(msg)
        other = AGENT if direction == CLIENT else CLIENT
        if form == "bad":
            return Verdict(False, "malformed")
        if form == "response":
            return PASS if id_key(msg["id"]) in self._open[other] else Verdict(False, "stray-response")
        rule = self._rule(direction, msg, form)
        if not rule:
            return PASS
        reply = error_reply(msg["id"], NOT_FOUND, "Method not found", rule) if form == "request" else None
        return Verdict(False, rule, reply)

    def _rule(self, direction: str, msg: dict[str, Any], form: str) -> str:
        method = msg["method"]
        if method not in (CLIENT_TO_AGENT if direction == CLIENT else AGENT_TO_CLIENT):
            return "not-allowed"
        if (method in NOTIFICATIONS) != (form == "notification"):
            return "wrong-form"
        if method == "session/load" and not self.load_session:
            return "no-load-session"
        if direction == CLIENT and form == "request" and self.ctx.start_nonce is None:
            return "no-start"
        if form == "request" and id_key(msg["id"]) is None:
            return "bad-id"
        return "id-in-use" if form == "request" and id_key(msg["id"]) in self._open[direction] else ""

    def rewrite(self, direction: str, msg: dict[str, Any]) -> dict[str, Any]:
        if not self.allowed(direction, msg).ok:
            raise ValueError("rewrite takes only a message allowed passes")
        if "method" not in msg:
            return self._response(direction, msg)
        out, params = dict(msg), dict(msg.get("params") or {})
        method = msg["method"]
        if direction == CLIENT and method == "session/prompt":
            out["params"] = {k: v for k, v in unsigned_params(params).items()
                             if k in ("sessionId", "prompt", "_meta")}
        elif direction == CLIENT and method in ("session/new", "session/load"):
            keep = {"sessionId": params["sessionId"]} if "sessionId" in params else {}
            out["params"] = {**keep, "cwd": self.ctx.cwd, "mcpServers": []}
        if "id" in msg:
            key = id_key(msg["id"])
            assert key is not None
            self._open[direction][key] = method
            if method == "session/load" and isinstance(params.get("sessionId"), str):
                self._loading[key] = params["sessionId"]
        return out

    def _response(self, direction: str, msg: dict[str, Any]) -> dict[str, Any]:
        key = id_key(msg["id"])
        assert key is not None
        method = self._open[AGENT if direction == CLIENT else CLIENT].pop(key)
        if direction != AGENT:
            return msg
        result = msg.get("result") if isinstance(msg.get("result"), dict) else {}
        loading = self._loading.pop(key, None)
        if method == "session/prompt" and (nonce := self.ctx.prompt_nonces.pop(key, None)):
            self.ctx.nonces.answered(nonce)
        elif method == "initialize":
            caps = result.get("agentCapabilities")
            self.load_session = isinstance(caps, dict) and caps.get("loadSession") is True
        elif method == "session/new" and isinstance(result.get("sessionId"), str):
            self.ctx.acp_sessions.add(result["sessionId"])
        elif method == "session/load" and "result" in msg and loading:
            self.ctx.acp_sessions.add(loading)
        return msg
