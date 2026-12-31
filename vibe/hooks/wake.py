"""Whether the bus has something to wake the agent for (RT-6.69), asked of the session's bus
server over its hook API (RT-6.17): one GET /v1/wake, the check of Claude Code's listener.

The payload of a pass of the person's wake loop is on stdin. Prints "wake" when the server says
so, and nothing in every other case; wake.sh refuses the pass then. Asking reads nothing: the
agent collects with wait_for_events. Stdlib only; run by wake.sh.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hook_json  # noqa: E402
import turn_end  # noqa: E402

#: This process ends after so long, whatever it waits for: below the hook's 15 s in hooks.toml,
#: past which Vibe would let the prompt through.
LIMIT_SEC = 10
#: The end of the listen window the server is asked for, from now: this one check.
WINDOW_SEC = 60


def since(payload: dict[str, Any]) -> int:
    """The last turn's end (ms) of this session, as turn_end.py noted it. Without one it is now,
    and stays so for the passes after this one."""
    try:
        return int(turn_end.last_end(payload).read_text())
    except (OSError, ValueError):
        return turn_end.note_end(payload)


def ask(payload: dict[str, Any]) -> tuple[str, bool]:
    """What came of it, for the log, and whether the agent wakes."""
    if payload.get("parent_session_id"):
        return "sub-agent", False  # a sub-agent or a fork: off the bus (#532)
    # The payload's own folder: Vibe runs a hook in the plugin's folder, and a hand install
    # writes no CB_WORKSPACE into mcp.json (#532).
    to = turn_end.server(payload)
    if to is None:
        return "no server", False
    query = f"/v1/wake?since={since(payload)}&until={int(time.time()) + WINDOW_SEC}"
    status, got = turn_end.call(to, "GET", query, turn_end.DEADLINE_SEC)
    if status != 200:
        return f"status {status}", False
    return (str(got.get("reason")), True) if got.get("wake") is True else ("nothing", False)


def main() -> None:
    signal.alarm(LIMIT_SEC)
    payload = hook_json.read()
    try:
        came, wakes = ask(payload)
    except Exception as exc:  # noqa: BLE001 — whatever fails, this pass does not wake
        came, wakes = f"failed: {type(exc).__name__}", False
    if wakes:
        print("wake", flush=True)
    hook_json.write_log("wake", {**payload, "bus": came})


if __name__ == "__main__":
    main()
