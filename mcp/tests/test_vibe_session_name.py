"""#1908: a resumed Vibe session keeps its name, and never takes one it must not have.

Vibe gives the plugin's server no session id, so a session's part of its name lives in
nonce-vibe-<folder key>-<pid>.env and the Vibe process is what names it (RT-6.10 step 2). The
`session_start` hook does get the session id, and Vibe keeps it across `--resume` and
`--continue` (same id, `source` resume; a `/fork` gets a new id, `/clear` a new harness session),
so the hook hands the part from the dead process of that session to the new one
(vibe/hooks/session_start.py).

What each test holds:
- the part moves, and only with the old process gone, its part unlocked, its record still naming
  this session, and a valid nonce in it;
- two resumes at once: exactly one gets the name;
- the old server still in its exit work: the hook waits for its lock, inside one deadline
  (DEADLINE_SEC, 5 s) that covers every wait of the run, and gives up on a lock nobody releases;
- a server of this very number (an in-process `/resume`) holds the part's lock: `running` at once,
  no wait, the part untouched;
- a part that cannot be removed stops the move (`stuck`): one name, never two;
- the number come round to the very session it ran before: the part stays, no forget, no search;
- the old process alive: its name stays its own, this one gets a new one;
- `/clear` or a reused process number with another session: no name moves;
- the process file holds a hash, is rewritten at every session_start, and is not written at all
  while the payload names no session.

The hook is run as Vibe runs it (hooks/hook-lib.sh: `python -IS session_start.py`, the payload on
stdin, CB_VIBE_PID from the hook's own parent), and what came of it is read from its log line.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "vibe" / "hooks" / "session_start.py"
NONCE = "abcdefghijklmnopqrstuvwxyz"  # 26 base32 characters, as the server keeps a part


def sid_key(sid: str) -> str:
    return hashlib.sha1(sid.encode()).hexdigest()[:16]


class Room:
    """One folder with its state folder: several Vibe processes' files side by side."""

    def __init__(self, top: Path) -> None:
        self.top = top
        self.folder, self.state, self.data = top / "project", top / "state", top / "data"
        for folder in (self.folder, self.state, self.data, top / "home"):
            folder.mkdir(parents=True)
        self.key = hashlib.sha1(str(self.folder.resolve()).encode()).hexdigest()[:16]

    def part(self, pid: str) -> Path:
        """The file a server of `pid` keeps the name in (nonce-vibe-<folder key>-<pid>.env)."""
        return self.state / f"nonce-vibe-{self.key}-{pid}.env"

    def record(self, pid: str) -> Path:
        """The file that says which session the process `pid` runs (session_start.PROCESS)."""
        return self.state / f"session-vibe-{self.key}-{pid}.env"

    def ran(self, pid: str, sid: str) -> None:
        """A session of `sid` that ran in `pid`: its part and its record, as the hook left them —
        five seconds ago, since only a record older than this run's counts as a predecessor."""
        self.part(pid).write_text(f"CB_SESSION_NONCE={NONCE}\n")
        self.record(pid).write_text(f"CB_VIBE_SESSION={sid_key(sid)}\nCB_AT={int(time.time()) - 5}\n"
                                    f"CB_SOURCE=startup\n")

    def lock(self, pid: str) -> int:
        """A server of `pid` holding the lock beside that process's part."""
        fd = os.open(self.part(pid).with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def start(self, pid: str, source: str, sid: str | None = "v-1") -> str:
        """The hook's run for one session_start of `pid`: its word."""
        return start(self, pid, source, sid)

    def run(self, payload: dict[str, Any], env: dict[str, str]) -> str:
        ran = subprocess.run([sys.executable, "-IS", str(HOOK)], input=json.dumps(payload),
                             env=env, capture_output=True, text=True, timeout=30)
        assert ran.returncode == 0, ran.stderr
        assert ran.stdout == "", ran.stdout  # the hook's answer is the shell hook's
        line = (Path(env["PLUGIN_DATA"]) / "log" / "events.jsonl").read_text().splitlines()[-1]
        return json.loads(line)["payload"]["bus"]

    def env(self, pid: str) -> dict[str, str]:
        return {"PATH": os.environ["PATH"], "HOME": str(self.top / "home"),
                "PLUGIN_DATA": str(self.data / pid), "CB_PLUGIN_STATE_DIR": str(self.state),
                "CB_VIBE_PID": pid}


def start(room: Room, pid: str, source: str, sid: str | None = "v-1") -> str:
    payload: dict[str, Any] = {"hook_event_name": "session_start", "source": source,
                               "cwd": str(room.folder)}
    if sid is not None:
        payload["session_id"] = sid
    return room.run(payload, room.env(pid))


def test_a_resume_in_a_new_process_keeps_the_name(tmp_path: Path) -> None:
    """The core of #1908: the session ran in 4321, the process is gone, the resume comes in 5555 —
    the part moves, so the name and everything kept under it stay."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    assert start(room, "5555", "resume") == "moved"
    assert room.part("5555").read_text() == f"CB_SESSION_NONCE={NONCE}\n"
    assert not room.part("4321").exists() and not room.record("4321").exists()
    assert f"CB_VIBE_SESSION={sid_key('v-1')}" in room.record("5555").read_text()


def test_two_resumes_at_once_hand_the_name_to_exactly_one(tmp_path: Path) -> None:
    """42aq's race: both new processes find the same record. The old part's lock decides, so one
    keeps the name and the other gets a new one — never both the same."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    out: dict[str, str] = {}

    def one(pid: str) -> None:
        out[pid] = start(room, pid, "resume")

    threads = [threading.Thread(target=one, args=(pid,)) for pid in ("5555", "6666")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(w == "moved" for w in out.values()) == 1, out
    assert sum(room.part(pid).exists() for pid in ("5555", "6666")) == 1


def test_a_lock_still_held_is_waited_for(tmp_path: Path) -> None:
    """The old server's exit work holds the lock: the hook waits for it, so a quick quit and
    resume keeps the name (42aq's first change)."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    fd = room.lock("4321")
    threading.Timer(0.3, lambda: os.close(fd)).start()
    assert start(room, "5555", "resume") == "moved"
    assert room.part("5555").exists()


def test_the_whole_wait_has_one_deadline(tmp_path: Path) -> None:
    """42aq's second correction: every wait of one run shares DEADLINE_SEC (5 s), so the hook is
    done before the settling server gives up on its lock (session_file's 6 s) and runs under a
    name that is not kept. A lock nobody releases is given up on, not waited for twice."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    fd = room.lock("4321")
    try:
        began = time.monotonic()
        assert start(room, "5555", "resume") == "running"
        took = time.monotonic() - began
    finally:
        os.close(fd)
    assert 4.0 <= took <= 7.0, took  # one 5 s deadline, not 1 s + 6 s
    assert not room.part("5555").exists()


def test_the_number_come_round_to_its_own_session_keeps_its_part(tmp_path: Path) -> None:
    """42aq's first correction: if the record that stood at this very number already named this
    session, the part is this session's and stays — no forget, no search."""
    room = Room(tmp_path)
    room.ran("5555", "v-1")
    assert start(room, "5555", "resume", sid="v-1") == "kept"
    assert room.part("5555").read_text() == f"CB_SESSION_NONCE={NONCE}\n"
    at = int(re.search(r"CB_AT=(\d+)", room.record("5555").read_text()).group(1))
    assert abs(at - time.time()) <= 3  # the record is this run's, not the old one


def test_a_server_of_this_very_number_answers_at_once(tmp_path: Path) -> None:
    """42aq: a `/resume` inside a running Vibe comes as `source: resume`, and its own server holds
    the part's lock for its whole run. The hook must not wait for it — the person's next message
    would wait behind the hook — and the part stays as it is."""
    room = Room(tmp_path)
    room.ran("5555", "v-1")
    fd = room.lock("5555")
    try:
        began = time.monotonic()
        assert start(room, "5555", "resume", sid="v-1") == "running"
        took = time.monotonic() - began
    finally:
        os.close(fd)
    assert took < 2.0, took  # no deadline waited, just the run
    assert room.part("5555").read_text() == f"CB_SESSION_NONCE={NONCE}\n"


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="no user file flags here (macOS)")
def test_a_part_that_cannot_be_removed_stops_the_move(tmp_path: Path) -> None:
    """42aq: a part that cannot be removed would stand beside this process's copy of the same
    name. The move stops there (`stuck`) and the session gets a name of its own."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    part = room.part("4321")
    os.chflags(part, stat.UF_IMMUTABLE)
    try:
        assert start(room, "5555", "resume") == "stuck"
    finally:
        os.chflags(part, 0)
    assert not room.part("5555").exists()
    assert part.read_text() == f"CB_SESSION_NONCE={NONCE}\n"


def test_a_live_old_process_keeps_its_name(tmp_path: Path) -> None:
    """A second terminal on the same session: the old Vibe process still runs, so its name stays
    its own and this one gets a new one (42aq's second change)."""
    room = Room(tmp_path)
    room.ran(str(os.getpid()), "v-1")
    assert start(room, "5555", "resume") == "alive"
    assert not room.part("5555").exists()
    assert room.part(str(os.getpid())).exists()


def test_clear_then_resuming_the_old_session_moves_no_name(tmp_path: Path) -> None:
    """/clear keeps the process and overwrites its record with the new session: a later resume of
    the OLD id finds no process of it, so it gets a new name (the issue's rule)."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    assert start(room, "4321", "clear", sid="v-2") in ("continued",)
    assert start(room, "5555", "resume", sid="v-1") in ("gone", "nothing kept")
    assert not room.part("5555").exists()


def test_a_reused_process_number_with_another_session_moves_no_name(tmp_path: Path) -> None:
    """After a reboot the number may be a new session's: the record names it, not this one, so a
    resume of another id takes nothing (RT-6.10 step 7's rule, kept)."""
    room = Room(tmp_path)
    room.ran("5555", "v-other")
    assert start(room, "5555", "startup", sid="v-1") == "removed"  # the dead one's part goes
    assert not room.part("5555").exists()


def test_the_process_file_holds_only_a_hash_and_is_rewritten(tmp_path: Path) -> None:
    """42aq's fourth change: one file per process, deleted first, rewritten at every
    session_start, and the id never stands in it."""
    room = Room(tmp_path)
    start(room, "4321", "startup", sid="v-1")
    first = room.record("4321").read_text()
    assert f"CB_VIBE_SESSION={sid_key('v-1')}" in first and "v-1" not in first
    start(room, "4321", "clear", sid="v-2")
    assert f"CB_VIBE_SESSION={sid_key('v-2')}" in room.record("4321").read_text()
    assert f"CB_VIBE_SESSION={sid_key('v-1')}" not in room.record("4321").read_text()


def test_without_a_session_id_no_process_file_is_written_and_no_name_moves(tmp_path: Path) -> None:
    """A payload without a session id names nothing: no record, and a resume moves nothing, so
    the session gets a name of its own."""
    room = Room(tmp_path)
    room.ran("4321", "v-1")
    assert start(room, "4321", "startup", sid=None) == "removed"
    assert not room.record("4321").exists()
    room.ran("4322", "v-1")
    assert start(room, "5555", "resume", sid=None) in ("nothing kept", "gone")
    assert not room.part("5555").exists()
