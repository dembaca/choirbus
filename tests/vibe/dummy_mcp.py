"""A stdio MCP server in place of the bus's, for test_vibe_e2e.py (stdlib only).

Usage: dummy_mcp.py <log>. Every message it gets becomes a line of <log>, after a first
line with its own process id. `post_message` takes a nested object beside its text, as a
bus tool may one day: the sub-agent guard must not read a field out of it.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any

TOOLS = [
    {"name": "bus_info", "description": "Dummy bus_info", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "post_message", "description": "Dummy post_message", "inputSchema": {
        "type": "object", "required": ["text"],
        "properties": {"text": {"type": "string"},
                       "meta": {"type": "object", "additionalProperties": {"type": "string"}}}}},
]


def answer(method: str, params: dict[str, Any]) -> dict[str, Any] | None:
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "dummy-choirbus", "version": "0"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        return {"content": [{"type": "text", "text": "DUMMY-OK"}], "isError": False}
    return {} if method == "ping" else None


def main() -> None:
    with open(sys.argv[1], "a", buffering=1) as log:
        log.write(json.dumps({"pid": os.getpid()}) + "\n")
        for line in sys.stdin:
            message = json.loads(line)
            log.write(json.dumps(message) + "\n")
            if "id" not in message or "method" not in message:
                continue
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"]}
            result = answer(message["method"], message.get("params") or {})
            if result is None:
                reply["error"] = {"code": -32601, "message": "method not found"}
            else:
                reply["result"] = result
            print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    main()
