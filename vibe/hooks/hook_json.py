"""The JSON of the choirbus-vibe hooks (stdlib only, called by hook-lib.sh and turn_end.py).

    hook_json.py field <name>         the payload on stdin: prints its own string field <name>,
                                       never one nested in a tool's arguments; nothing when it
                                       is missing, null or no string
    hook_json.py log <event>          the payload on stdin: adds its KEPT fields to the log
    hook_json.py env <name>           the plugin's own mcp.json (PLUGIN_ROOT): the string <name>
                                       of its server's env, nothing without one
    hook_json.py say <name> <value>…  prints one JSON object of these strings
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

#: What the log keeps of a payload: never a prompt, a reply or a tool's arguments.
#: `bus` and `ctx` are the hook's own fixed status words, never file or message content.
KEPT = ("hook_event_name", "session_id", "parent_session_id", "turn_id", "agent_name", "model", "source",
        "line", "bus", "ctx")


def read() -> dict[str, Any]:
    payload = json.load(sys.stdin)
    if not isinstance(payload, dict):
        raise ValueError("the payload is no JSON object")
    return payload


def field(name: str) -> None:
    value = read().get(name)
    if isinstance(value, str):
        print(value)


def log(event: str) -> None:
    write_log(event, read())


def plugin_env(name: str) -> str:
    """The plugin's own mcp.json (PLUGIN_ROOT), the directory a hook runs in: the string `name`
    of its server's env, "" without the file or the name. json.dumps wrote the file, so a path
    that is not ASCII stands there as an escape: a reader that takes the text as it stands gets
    the escape and misses the folder it names (tests/hooks/test_vibe_statusline.py)."""
    try:
        servers = json.loads((Path(os.environ["PLUGIN_ROOT"]) / "mcp.json").read_text())["mcpServers"]
        value = servers["choirbus-vibe"]["env"].get(name)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def env(name: str) -> None:
    value = plugin_env(name)
    if value:
        print(value)


def write_log(event: str, payload: dict[str, Any]) -> None:
    folder = os.path.join(os.environ["PLUGIN_DATA"], "log")
    os.makedirs(folder, exist_ok=True)
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event,
            "payload": {name: payload[name] for name in KEPT if name in payload}}
    with open(os.path.join(folder, "events.jsonl"), "a") as out:
        out.write(json.dumps(line) + "\n")


def main(args: list[str]) -> None:
    if args[0] == "say":
        print(json.dumps({args[i]: args[i + 1] for i in range(1, len(args), 2)}))
    else:
        {"field": field, "log": log, "env": env}[args[0]](args[1])


if __name__ == "__main__":
    main(sys.argv[1:])
