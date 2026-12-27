"""A tiny ACP agent over stdio JSON-RPC lines, for the #1473 experiment. Standard library only.

initialize, session/new, session/load (replays the history kept in <cwd>/.fake-acp/),
session/prompt (streams session/update notifications, then ends the turn), session/cancel
(the turn ends with stopReason "cancelled"). A prompt's text picks the stream:
  BIG   one chunk of BIG_SIZE bytes        MANY  200 chunks of 1000 bytes
  FLOOD 2000 chunks of 1000 bytes at once SLOW  a chunk every 50 ms for 10 s
  HOLD  no output for 3 s, then the answer
  ASK   a tool_call update, then session/request_permission (allow_once, allow_always, reject_once,
        as the Claude adapter offers them); the chunk "permission: <optionId>" or "permission:
        cancelled" says the answer; a session/cancel while it waits ends the turn "cancelled"
  else  three short chunks echoing the text
Ends at end of file on stdin.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

BIG_SIZE = 3 * 1024 * 1024
_out = threading.Lock()
_cancel: dict[str, threading.Event] = {}
#: the agent's own open requests: id -> (answered, the response once it is)
_pending: dict[str, tuple[threading.Event, list[dict[str, Any]]]] = {}
PERMISSION_OPTIONS = [{"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
                      {"optionId": "allow-always", "name": "Always allow", "kind": "allow_always"},
                      {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"}]
ASK_WAIT = 60.0


def big_text() -> str:
    return ("0123456789abcdef" * (BIG_SIZE // 16 + 1))[:BIG_SIZE]


def send(msg: dict[str, Any]) -> None:
    line = json.dumps(msg, separators=(",", ":")) + "\n"
    with _out:
        sys.stdout.write(line)
        sys.stdout.flush()


def update(session: str, kind: str, text: str) -> None:
    send({"jsonrpc": "2.0", "method": "session/update", "params": {
        "sessionId": session, "update": {"sessionUpdate": kind, "content": {"type": "text", "text": text}}}})


def _history(session: str) -> Path:
    return Path.cwd() / ".fake-acp" / f"{session}.jsonl"


def _remember(session: str, kind: str, text: str) -> None:
    with _history(session).open("a") as f:
        f.write(json.dumps({"kind": kind, "text": text}) + "\n")


def _chunks(text: str) -> tuple[list[str], float]:
    if "BIG" in text:
        return [big_text()], 0.0
    if "FLOOD" in text:
        return [f"flood {i} ".ljust(1000, ".") for i in range(2000)], 0.0
    if "MANY" in text:
        return [f"chunk {i} ".ljust(1000, ".") for i in range(200)], 0.01
    if "SLOW" in text:
        return [f"slow {i}" for i in range(200)], 0.05
    if "HOLD" in text:
        return [], 3.0
    return ["echo: ", text, " (done)"], 0.0


def ask_permission(session: str, cancel: threading.Event) -> str:
    """Asks the client; the chosen optionId, or "cancelled" (also on session/cancel or no answer)."""
    rid = f"fake-{uuid.uuid4().hex[:8]}"
    answered: threading.Event = threading.Event()
    _pending[rid] = (answered, [])
    send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": {
        "sessionUpdate": "tool_call", "toolCallId": "call-1", "title": "Write notes.txt", "kind": "edit",
        "status": "pending"}}})
    send({"jsonrpc": "2.0", "id": rid, "method": "session/request_permission", "params": {
        "sessionId": session, "options": PERMISSION_OPTIONS,
        "toolCall": {"toolCallId": "call-1", "title": "Write notes.txt", "kind": "edit"}}})
    deadline = time.monotonic() + ASK_WAIT
    while not answered.wait(0.05) and not cancel.is_set() and time.monotonic() < deadline:
        pass
    _, got = _pending.pop(rid)
    outcome = (got[0].get("result") or {}).get("outcome") if got else None
    if isinstance(outcome, dict) and outcome.get("outcome") == "selected":
        return str(outcome.get("optionId"))
    return "cancelled"


def prompt(rid: Any, params: dict[str, Any]) -> None:
    session = params["sessionId"]
    text = "".join(p.get("text", "") for p in params.get("prompt", []) if isinstance(p, dict))
    _remember(session, "user_message_chunk", text)
    cancel = _cancel.setdefault(session, threading.Event())
    cancel.clear()
    chunks, pause = _chunks(text)
    if "ASK" in text:
        chunks = [f"permission: {ask_permission(session, cancel)}"]
    if not chunks:
        cancel.wait(pause)
    for chunk in chunks:
        if cancel.is_set():
            break
        update(session, "agent_message_chunk", chunk)
        if pause:
            time.sleep(pause)
    stop = "cancelled" if cancel.is_set() else "end_turn"
    _remember(session, "agent_message_chunk", f"[{stop}] {text[:40]}")
    send({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": stop}})


def new_session(rid: Any) -> None:
    session = f"fs-{uuid.uuid4().hex[:12]}"
    _history(session).parent.mkdir(exist_ok=True)
    _history(session).touch()
    send({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": session}})


def load_session(rid: Any, params: dict[str, Any]) -> None:
    session = str(params.get("sessionId", ""))
    path = _history(session)
    if "/" in session or not path.exists():
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32002, "message": "no such session"}})
        return
    for line in path.read_text().splitlines():
        entry = json.loads(line)
        update(session, entry["kind"], entry["text"])
    send({"jsonrpc": "2.0", "id": rid, "result": {}})


def handle(msg: dict[str, Any]) -> None:
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method is None and isinstance(rid, str) and rid in _pending:   # an answer to our request
        answered, got = _pending[rid]
        got.append(msg)
        answered.set()
    elif method == "initialize":
        send({"jsonrpc": "2.0", "id": rid, "result": {
            "protocolVersion": 1, "agentCapabilities": {"loadSession": True}, "authMethods": []}})
    elif method == "session/new":
        new_session(rid)
    elif method == "session/load":
        load_session(rid, params)
    elif method == "session/prompt":
        threading.Thread(target=prompt, args=(rid, params), daemon=True).start()
    elif method == "session/cancel":
        _cancel.setdefault(params.get("sessionId", ""), threading.Event()).set()
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}})


def main() -> None:
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if isinstance(msg, dict):
            handle(msg)
    os._exit(0)  # end of file: the prompt threads go with the process


if __name__ == "__main__":
    main()
