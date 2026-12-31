"""A stdio MCP server that records the process it was started from (#532, proof only).

Usage: parent_mcp.py <messages-log> <parent-log> [die-after]

Like dummy_mcp.py, but every start writes `{pid, ppid}` to <parent-log>, so a test can see which
process started the server. `die-after <n>` ends the process after the n-th `tools/call`, which
is how a restart of the server inside one Vibe run is provoked.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, TextIO

TOOLS = [
    {"name": "bus_info", "description": "Stand-in bus_info", "inputSchema": {"type": "object", "properties": {}}},
]


def answer(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "parent-probe", "version": "0"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return {"content": [{"type": "text", "text": "PROBE-OK"}], "isError": False}
    return {} if method == "ping" else None


def write_seen(parents: str) -> None:
    """One line per start, so a test sees which process started the server."""
    with open(parents, "a", buffering=1) as log:
        log.write(json.dumps({"seen": "server", "pid": os.getpid(), "ppid": os.getppid()}) + "\n")


def reply_of(message: dict[str, Any]) -> dict[str, Any] | None:
    """The reply to one message, None for a message that asks for none (no `id`, no `method`)."""
    if "id" not in message:
        return None
    if "method" not in message:
        return None
    reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
    result = answer(message["method"], message.get("params") or {})
    if result is None:
        reply["error"] = {"code": -32601, "message": "method not found"}
    else:
        reply["result"] = result
    return reply


def handle(line: str, log: TextIO) -> bool:
    """One message: logged as it came, answered when it asks; True for a `tools/call`."""
    message = json.loads(line)
    log.write(json.dumps(message) + "\n")
    got = reply_of(message)
    if got is None:
        return False
    print(json.dumps(got), flush=True)
    return message["method"] == "tools/call"


def serve(messages: str, die_after: int) -> None:
    """Answer the client's messages in order; end after the n-th `tools/call` when a test
    asked for it, which is how a restart of the server inside one Vibe run is provoked."""
    calls = 0
    with open(messages, "a", buffering=1) as log:
        for line in sys.stdin:
            calls += handle(line, log)
            if die_after and calls >= die_after:
                return


def main() -> None:
    messages, parents = sys.argv[1], sys.argv[2]
    die_after = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    write_seen(parents)
    serve(messages, die_after)


if __name__ == "__main__":
    main()
