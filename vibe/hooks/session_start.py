"""A session that begins under Vibe begins with the name it had (#532, #1908, RT-6.36).

The bus keeps the session's own part of its name in a state file beside its endpoint file
(nonce-vibe-<folder key>-<pid>.env, session_file._unbound_nonce_path): the folder the plugin
serves and the Vibe process that serves it. Vibe hands the plugin's server no session id (its env
carries only PLUGIN_ROOT and PLUGIN_DATA), so the process is what names a session — and a
`vibe --resume` in a new terminal is a new process. `session_start` does learn the session id,
and it does keep the same id across a resume (`--resume` reopens it, `--continue` finds it
again), so the hook can hand the part from the dead process of that session to this one.

Two files per process, then:

* session-vibe-<folder key>-<pid>.env, written at every `session_start` and deleted first:
  which session this process runs right now (`CB_VIBE_SESSION`, the first 16 hex of the sha1 of
  the id), when (`CB_AT`). `/clear` and `/fork` overwrite it. Nothing of the id itself is kept.
* nonce-vibe-<folder key>-<pid>.env, the part: the name the server keeps while it runs.

On `resume` the hook looks for a process file of this folder that names this session, and for
one whose Vibe process is gone and whose part no server holds. It takes the lock beside **its
own** part first and keeps it until the part is written — without waiting for it, since a server
of that very number holds it for its whole run — and the settling server waits up to
session_file.NONCE_LOCK_WAIT_SEC (6 s) for that lock before it reads a part, so the order is the
lock's and not Vibe's hook timing. The waits the hook does make (a dying old process, the old
part's lock) share DEADLINE_SEC (5 s), so it is done before a server that waits gives up. Then:
the part is read, the dead process's part and its process file are removed, and this process's
part is written with the name — a crash in between costs the name, it never doubles it, and a
part that cannot be removed stops the move there, with the old name and not two.

A new Vibe process in the same folder can also get the number an earlier one had — process
numbers come round again after a reboot — and would then find that session's files. So `startup`
forgets the part of such a dead session before the server reads it, as before; a `resume` keeps
the part when the record that stood at its own number already named this session and the part
holds a nonce (the number came round to the session it ran before), and otherwise forgets its own
part first. A resume hands a part on only while the old process is gone, its part is unlocked, its
record still names this session, and the part holds a valid nonce.

What never moves: `/clear`, `/fork` and a `/resume` inside one session keep the app server, so
the process, its tie, its lock and its name stay as they are — the name belongs to the session
that ran in the process last, so a fork made there keeps it when it is resumed and its origin
takes a new one. The lock file is never removed: a server opens it and locks it afterwards, so
one removed in between is locked as a deleted file, and a second server would take a fresh lock
on the same name while the first still holds the old one (forget).

Nothing here ever fails the hook: a file that is not there, and every other OSError, is
swallowed. Nothing goes to stdout (the hook's answer is session-start.sh's); hook_json.write_log
notes what came of it, as the other hooks do. Stdlib only.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True  # Vibe keeps its copy of the plugin read-only
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hook_json  # noqa: E402
import turn_end  # noqa: E402

#: The `source`s of a session_start that may meet a dead session's number, as Vibe names them.
#: Any other one (/clear, /fork) continues a session whose server keeps running.
BEGIN = ("startup", "resume")
#: The file name of this process's own record (#1908), under turn_end.state_file.
PROCESS = "session"
#: How long a quitting Vibe process may take to go before this is read as "still alive".
ALIVE_SEC = 1.0
#: Every wait of one run, together — the own part's lock, a dying process, the old part's lock —
#: so the hook never holds its own part's lock longer than a settling server waits for it
#: (session_file.NONCE_LOCK_WAIT_SEC, 6 s): a server that gave up would run under a name that is
#: not kept, while the hook then wrote a part beside it. The hook has 10 s in all.
DEADLINE_SEC = 5.0
STEP_SEC = 0.02
#: A part as the server keeps it (session_file.NONCE_RE): 16 random bytes as base32.
NONCE = re.compile(r"[a-z2-7]{26}")


def state(payload: dict[str, Any] | None = None) -> Path:
    """The folder the session's files live in (turn_end.state_folder)."""
    return Path(turn_end.state_folder())


def folder_key(payload: dict[str, Any]) -> str:
    """The folder's part of every file name (turn_end.state_file, session_file.keyed_path)."""
    return hashlib.sha1(turn_end.workspace(payload).encode()).hexdigest()[:16]


def session_key(payload: dict[str, Any]) -> str:
    """This session's part of its process file's content: the first 16 hex of its id's sha1, ""
    while the payload names no session (the hook then keeps nothing and moves nothing)."""
    sid = payload.get("session_id")
    return hashlib.sha1(sid.encode()).hexdigest()[:16] if isinstance(sid, str) and sid else ""


def _read(path: Path) -> dict[str, str]:
    """The NAME=value lines of a state file, its last spelling of a name winning, {} for none."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name:
            out[name] = value
    return out


def _write(path: Path, body: str) -> None:
    """`body` into `path`, this user's alone and whole: a temporary file renamed, so a reader sees
    the old file or the new one, never half of either."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, body.encode())
    finally:
        os.close(fd)
    os.replace(tmp, path)


def _lock(path: Path, wait: float) -> int | None:
    """Take the lock beside `path`, waiting up to `wait` seconds; None when it stays another's or
    cannot be made. The lock file itself is never removed (see the module's text)."""
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        return None
    end = time.monotonic() + wait
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            if time.monotonic() >= end:
                os.close(fd)
                return None
            time.sleep(STEP_SEC)


def _left(end: float) -> float:
    """What is left of this run's deadline (DEADLINE_SEC) for the next wait of it."""
    return max(0.0, end - time.monotonic())


def _alive(pid: str) -> bool:
    """Whether the Vibe process `pid` still runs: a signal 0 asks, as session_file._pid_alive does."""
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OverflowError, ValueError):
        return True  # another user's, or no number: not ours to take a name from
    return True


def kept_file(payload: dict[str, Any]) -> Path | None:
    """The file this session's name would be kept in (turn_end.state_file, the name the server
    owns), None while no Vibe process names the session (CB_VIBE_PID, hooks/hook-lib.sh)."""
    if not turn_end.vibe_pid():
        return None
    return turn_end.state_file("nonce", payload)


def process_file(payload: dict[str, Any]) -> Path | None:
    """The file that says which session this Vibe process runs (#1908), None without a pid."""
    if not turn_end.vibe_pid():
        return None
    return turn_end.state_file(PROCESS, payload)


def note_process(payload: dict[str, Any]) -> tuple[int | None, dict[str, str]]:
    """This process's session, written anew at every `session_start`: the old file goes first, so
    a stale one never stands, and without a session id none is written. The second it was written
    at — the line between a predecessor and a process that began after this one — and what the
    file said before, which names the session this process number ran last."""
    path = process_file(payload)
    if path is None:
        return None, {}
    prior = _read(path)
    try:
        path.unlink()
    except OSError:
        pass
    key = session_key(payload)
    if not key:
        return None, prior
    at = int(time.time())
    try:
        _write(path, f"CB_VIBE_SESSION={key}\nCB_AT={at}\nCB_SOURCE="
                     f"{payload.get('source') if isinstance(payload.get('source'), str) else ''}\n")
    except OSError:
        return None, prior
    return at, prior


def forget(path: Path) -> str:
    """Remove `path`, the file this session's name would be kept in, and say what came of it in
    one word: "removed", "nothing kept" or "running". Only while no server of this session runs."""
    lock = path.with_suffix(".lock")
    if not path.exists() and not lock.exists():
        return "nothing kept"  # no server ran here: there is no name of a dead session's
    fd = _lock(lock, 0.0)
    if fd is None:
        return "running"  # a server of this session holds it: the name is its own
    try:
        try:
            path.unlink()
        except OSError:
            return "nothing kept"
        return "removed"
    finally:
        os.close(fd)  # the lock goes with the descriptor; the file stays


def _candidates(payload: dict[str, Any], session: str, before: int) -> list[tuple[float, str, Path]]:
    """Every other process file of this folder that names this session and was written before this
    one (`before`, note_process's second), newest first: (CB_AT, its pid, the file). A file of a
    process that began at this very second is no predecessor: two resumes at once then race for the
    one old part instead of taking each other's."""
    mine, folder = turn_end.vibe_pid(), folder_key(payload)
    found: list[tuple[float, str, Path]] = []
    for path in state().glob(f"{PROCESS}-vibe-{folder}-*.env"):
        pid = path.name[len(f"{PROCESS}-vibe-{folder}-"):-len(".env")]
        if not pid.isdigit() or pid == mine:
            continue
        lines = _read(path)
        if lines.get("CB_VIBE_SESSION") != session:
            continue
        try:
            at = float(lines.get("CB_AT") or 0.0)
        except ValueError:
            at = 0.0
        if at >= before:
            continue
        found.append((at, pid, path))
    return sorted(found, reverse=True)


def _move(payload: dict[str, Any], own: Path, before: int, end: float) -> str:
    """The part of the dead process that ran this session comes to this one (#1908). Called with
    the lock beside `own` held, `before` this process's own second, `end` the deadline of this
    run. One word: "moved", or why not."""
    key = session_key(payload)
    if not key:
        return "no session"
    for _at, pid, record in _candidates(payload, key, before):
        start = time.monotonic()
        while _alive(pid) and time.monotonic() < min(start + ALIVE_SEC, end):
            time.sleep(STEP_SEC)
        if _alive(pid):
            return "alive"  # a second terminal on this session: its name stays its own
        old = state() / f"nonce-vibe-{folder_key(payload)}-{pid}.env"
        fd = _lock(old.with_suffix(".lock"), _left(end))
        if fd is None:
            return "running"  # its server is still in its exit work
        try:
            if _read(record).get("CB_VIBE_SESSION") != key:  # another session's by now
                return "changed"
            value = _read(old).get("CB_SESSION_NONCE", "")
            if not NONCE.fullmatch(value):
                return "gone"  # no part, or none the server would take: a name of its own
            try:
                old.unlink()  # the dead process's part goes before this one's is written
            except FileNotFoundError:
                pass  # already gone: nothing to write beside
            except OSError:
                return "stuck"  # the old part stays where it is: one name, never two
            try:
                record.unlink()  # and its record, so no later resume finds it twice
            except OSError:
                pass
            _write(own, f"CB_SESSION_NONCE={value}\n")
            return "moved"
        finally:
            os.close(fd)
    return "gone"  # no process of this folder names this session any more


def resume(payload: dict[str, Any], own: Path, before: int, prior: dict[str, str]) -> str:
    """A resume in a new process: keep the part when this number already ran this session (`prior`,
    read before this run's record was written), else forget what a dead session left under the
    number and hand this session's part on (#1908). The lock beside `own` is taken and held until
    the part is written, so the settling server waits for this (session_file._hold_nonce); it is
    taken without waiting, since a server of this very number holds it for its whole run (an
    in-process `/resume`), and the deadline of the run covers the old process and the old part."""
    end = time.monotonic() + DEADLINE_SEC
    lock = own.with_suffix(".lock")
    fd = _lock(lock, 0.0)
    if fd is None:
        return "running"  # a server of this very number runs: nothing here is ours
    try:
        key = session_key(payload)
        if key and prior.get("CB_VIBE_SESSION") == key and NONCE.fullmatch(_read(own).get("CB_SESSION_NONCE", "")):
            return "kept"  # the number came round to this session: the part is the right one
        had = own.exists()
        try:
            own.unlink()  # a dead session's part under a number come round again
        except OSError:
            pass
        came = _move(payload, own, before, end)
        # Nothing to hand on: that is the forget of a dead session's part, in its own words.
        if came in ("gone", "no session"):
            return "removed" if had else "nothing kept"
        return came
    finally:
        os.close(fd)  # the lock file stays, free, as a server leaves it


def came_of(payload: dict[str, Any]) -> str:
    """What this did, for the log: one word, never a path, a name or an id. `seen` carries the
    process file's outcome apart (`bus` is the name's)."""
    if not turn_end.vibe_pid():
        return "no pid"
    mine, prior = note_process(payload)
    if payload.get("source") not in BEGIN:
        return "continued"  # /clear, /fork: the session and its server keep the name they had
    path = kept_file(payload)
    if path is None:
        return "no pid"
    if payload.get("source") == "startup":
        return forget(path)
    return resume(payload, path, mine if mine is not None else int(time.time()), prior)


def main() -> None:
    try:
        payload = hook_json.read()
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
        hook_json.write_log("session_start_name", seen)
    except (OSError, KeyError):
        pass  # no PLUGIN_DATA, no folder to write in: a hook log that cannot be written


if __name__ == "__main__":
    main()
