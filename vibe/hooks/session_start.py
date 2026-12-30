"""A session that begins under Vibe begins with a name of its own (#532, RT-6.36).

The bus keeps the session's own part of its name in a state file beside its endpoint file
(nonce-vibe-<folder key>-<pid>.env, session_file._unbound_nonce_path): the folder the plugin
serves and the Vibe process that serves it. A new Vibe process in the same folder can get the
number an earlier one had — process numbers come round again after a reboot — and would then
find that session's file and take its name, which the bus takes for the same agent. So a
session_start that may meet a dead one's number (`source` startup, and resume: a /resume in a
new app server can come up with that number) removes the file before the server reads it, and
only while no server of the session runs: the lock beside it is a server's for its whole run
(session_file._hold_nonce), so a free lock means no server is there and the part is a dead
session's, while a held one means the name is that server's and stays. The lock file itself is
never removed: see forget.

/clear and /fork continue a session, and so does /resume inside one: no new app server starts,
so the process, its tie and its lock stay as they are and the name stays with them. Measured
under a pty, one Vibe session's four turns, /clear, /resume and /fork included: every hook event
reports the same app-server parent, so the number the tie is hashed from does not change.

Nothing here ever fails the hook: a file that is not there, and every other OSError, is
swallowed. Nothing goes to stdout (the hook's answer is probe-session-start.sh's);
probe_json.write_log notes what came of it, as the other hooks do. Stdlib only.
"""

from __future__ import annotations

import fcntl
import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import probe_json  # noqa: E402
import turn_end  # noqa: E402

#: The `source`s of a session_start that may meet a dead session's number, as Vibe names them.
#: Any other one (/clear, /fork) continues a session whose server keeps running.
BEGIN = ("startup", "resume")


def kept_file(payload: dict[str, Any]) -> Path | None:
    """The file this session's name would be kept in (turn_end.state_file, the name the server
    owns), None while no Vibe process names the session (CB_VIBE_PID, hooks/probe-lib.sh)."""
    if not turn_end.vibe_pid():
        return None
    return turn_end.state_file("nonce", payload)


def forget(path: Path) -> str:
    """Remove `path`, the file this session's name would be kept in, and say what came of it in
    one word: "removed", "nothing kept" or "running". Only while no server of this session runs:
    the lock beside the file (<name>.lock) is a server's for its whole run
    (session_file._hold_nonce), so it is taken without waiting first and only its holder removes
    the file, while a server that starts at this instant waits for it
    (session_file.NONCE_LOCK_WAIT_SEC). The lock file stays even then: a server opens it and locks
    it afterwards, so one removed in between is locked as a deleted file, and a second server
    would take a fresh lock on the same name while the first still holds the old one."""
    lock = path.with_suffix(".lock")
    if not path.exists() and not lock.exists():
        return "nothing kept"  # no server ran here: there is no name of a dead session's
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return "running"  # no lock we may make or take: nothing here is ours to remove
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return "running"  # a server of this session holds it: the name is its own
        try:
            path.unlink()
        except OSError:
            return "nothing kept"
        return "removed"
    finally:
        os.close(fd)  # the lock goes with the descriptor; the file stays


def came_of(payload: dict[str, Any]) -> str:
    """What this did, for the log: one word, never a path or a name."""
    if payload.get("source") not in BEGIN:
        return "continued"  # /clear, /fork: the session and its server keep the name they had
    path = kept_file(payload)
    if path is None:
        return "no pid"
    return forget(path)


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
