"""A session that begins under Vibe begins with a name of its own (#532, RT-6.36).

The bus keeps the session's own part of its name in a state file beside its endpoint file
(nonce-vibe-<folder key>-<pid>.env, session_file._unbound_nonce_path): the folder the plugin
serves and the Vibe process that serves it. A new Vibe process in the same folder can get the
number an earlier one had — process numbers come round again after a reboot — and would then
find that session's file and take its name, which the bus takes for the same agent. So a
session_start that begins a session (`source` startup) removes the file, and the lock beside
it, before the server reads them: /clear, /resume and /fork continue a session and keep it.

Nothing here ever fails the hook: a file that is not there, and every other OSError, is
swallowed. Nothing goes to stdout (the hook's answer is probe-session-start.sh's);
probe_json.write_log notes what came of it, as the other hooks do. Stdlib only.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import probe_json  # noqa: E402
import turn_end  # noqa: E402

#: The `source` of a session_start that begins a session, as Vibe names it: every other one
#: (/clear, /resume, /fork) continues a session, whose name stays.
FRESH = "startup"


def kept_file(payload: dict[str, Any]) -> Path | None:
    """The file this session's name would be kept in (turn_end.state_file, the name the server
    owns), None while no Vibe process names the session (CB_VIBE_PID, hooks/probe-lib.sh)."""
    if not turn_end.vibe_pid():
        return None
    return turn_end.state_file("nonce", payload)


def forget(path: Path) -> bool:
    """Remove `path` and the lock beside it — the server makes <name without .env>.lock and holds
    it for its run (session_file._hold_nonce) — each only if it is there. Whether a file went."""
    went = False
    for target in (path, path.with_suffix(".lock")):
        try:
            target.unlink()
            went = True
        except OSError:  # not there, or not ours to remove: the server makes a fresh name then
            continue
    return went


def came_of(payload: dict[str, Any]) -> str:
    """What this did, for the log: one word, never a path or a name."""
    if payload.get("source") != FRESH:
        return "continued"  # /clear, /resume, /fork: the session keeps the name it had
    path = kept_file(payload)
    if path is None:
        return "no pid"
    return "removed" if forget(path) else "nothing kept"


def main() -> None:
    try:
        payload = probe_json.read()
    except (OSError, ValueError):
        return  # no payload: nothing is named, so nothing is forgotten
    try:
        came = came_of(payload)
    except Exception as exc:  # noqa: BLE001 — whatever fails, the session starts as it would
        came = f"failed: {type(exc).__name__}"
    seen: dict[str, Any] = {"bus": came}
    if isinstance(payload.get("source"), str):
        seen["source"] = payload["source"]
    try:
        probe_json.write_log("session_start_name", seen)
    except (OSError, KeyError):
        pass  # no PLUGIN_DATA, no folder to write in: a probe log that cannot be written


if __name__ == "__main__":
    main()
