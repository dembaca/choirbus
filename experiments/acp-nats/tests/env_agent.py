"""The fake agent as a stand-in for an ACP adapter, for the tests of the env allowlist and the
`claude` template. Started with `python -I` (directly or by a shell stub as `--claude-cmd`), so it
puts src/ on sys.path itself. Beside the fake agent's prompts:

  ENV    one chunk: JSON of the names in its environment, the values of PATH and of every
         CLAUDE_*, ANTHROPIC_* and TEST_* name, and its arguments
  NOISE  five each of `_auth/status_update`, `auth/status_update`, `quota/status_update` (as the
         Claude adapter sends them), then the fake's echo
  MODE   a `current_mode_update` to `bypassPermissions`, then the fake's echo
Its answer to session/new names `modes.currentModeId`, as the Claude adapter does: `default`, or the
value after `--mode`. Arguments: `--needs-login` answers session/new with ACP's -32000 "Authentication
required"; `--loud` writes 2 MiB to stderr at start."""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from acpx import fake_agent  # noqa: E402

_handle = fake_agent.handle
SHOWN = ("PATH", "CLAUDE_", "ANTHROPIC_", "TEST_")


def _report(msg: dict[str, Any]) -> None:
    env = {k: v for k, v in os.environ.items() if k.startswith(SHOWN)}
    text = json.dumps({"names": sorted(os.environ), "values": env, "argv": sys.argv[1:]})
    session = msg["params"]["sessionId"]
    fake_agent.update(session, "agent_message_chunk", text)
    fake_agent.send({"jsonrpc": "2.0", "id": msg["id"], "result": {"stopReason": "end_turn"}})


def _noise(session: str) -> None:
    for method in ("_auth/status_update", "auth/status_update", "quota/status_update") * 5:
        fake_agent.send({"jsonrpc": "2.0", "method": method, "params": {"sessionId": session}})


def _new_session(rid: Any) -> None:
    """The fake's session/new, with the permission mode the Claude adapter names in its answer."""
    session = f"fs-{uuid.uuid4().hex[:12]}"
    fake_agent._history(session).parent.mkdir(exist_ok=True)
    fake_agent._history(session).touch()
    mode = sys.argv[sys.argv.index("--mode") + 1] if "--mode" in sys.argv else "default"
    fake_agent.send({"jsonrpc": "2.0", "id": rid, "result": {
        "sessionId": session, "modes": {"currentModeId": mode, "availableModes": []}}})


def handle(msg: dict[str, Any]) -> None:
    method, params = msg.get("method"), msg.get("params") or {}
    text = json.dumps(params.get("prompt")) if method == "session/prompt" else ""
    if method == "session/new" and "--needs-login" in sys.argv:
        fake_agent.send({"jsonrpc": "2.0", "id": msg["id"],
                         "error": {"code": -32000, "message": "Authentication required"}})
    elif method == "session/new":
        _new_session(msg["id"])
    elif "ENV" in text:
        _report(msg)
    else:
        if "NOISE" in text:
            _noise(params["sessionId"])
        if "MODE" in text:
            fake_agent.send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": params["sessionId"],
                             "update": {"sessionUpdate": "current_mode_update", "currentModeId": "bypassPermissions"}}})
        _handle(msg)


fake_agent.handle = handle

if __name__ == "__main__":
    if "--loud" in sys.argv:
        sys.stderr.write("x" * (2 * 1024 * 1024))
        sys.stderr.flush()
    fake_agent.main()
