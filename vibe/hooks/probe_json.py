"""The JSON of the choirbus-vibe hooks (stdlib only, called by probe-lib.sh and turn_end.py).

    probe_json.py field <name>         the payload on stdin: prints its own string field <name>,
                                       never one nested in a tool's arguments; nothing when it
                                       is missing, null or no string
    probe_json.py log <event>          the payload on stdin: adds its KEPT fields to the log
    probe_json.py say <name> <value>…  prints one JSON object of these strings
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

#: What the log keeps of a payload: never a prompt, a reply or a tool's arguments.
KEPT = ("hook_event_name", "session_id", "parent_session_id", "turn_id", "agent_name", "model", "source",
        "reason", "notification_type", "tool_name", "tool_call_id", "finish_reason", "usage", "line", "bus")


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


def write_log(event: str, payload: dict[str, Any]) -> None:
    folder = os.path.join(os.environ["PLUGIN_DATA"], "probe")
    os.makedirs(folder, exist_ok=True)
    line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "event": event,
            "payload": {name: payload[name] for name in KEPT if name in payload}}
    with open(os.path.join(folder, "events.jsonl"), "a") as out:
        out.write(json.dumps(line) + "\n")


def main(args: list[str]) -> None:
    if args[0] == "say":
        print(json.dumps({args[i]: args[i + 1] for i in range(1, len(args), 2)}))
    else:
        {"field": field, "log": log}[args[0]](args[1])


if __name__ == "__main__":
    main(sys.argv[1:])
