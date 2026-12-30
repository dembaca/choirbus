"""#532 review: the plugin's session_start hook keeps or forgets a Vibe session's kept name by the
lock beside it (RT-6.36).

Vibe gives a plugin's hooks and its MCP server no session id: a session is the app server's
process and the folder it serves, and the bus keeps its own part of the agent's name in
nonce-vibe-<folder key>-<pid>.env, with the lock nonce-vibe-<folder key>-<pid>.lock that the
server holds for its whole run (session_file._hold_nonce, turn_end.state_file in the hook). A
process number comes round again after a reboot, so a session that begins in a number a dead one
had would find that session's part and take its name: the hook removes it first
(vibe/hooks/session_start.py).

What the lock settles: a held lock means a server of this session runs, so the kept part is that
server's and stays; a free lock means no server runs, so the part is a dead session's and goes.
The lock file itself is never removed — a server opens it and then locks it, so a file removed in
between would be locked as a deleted one, and a second server would take a fresh lock on the same
name beside the first.

Which sources come by the lock: `startup`, and `resume`, which can come up in a new app server
with the number of a dead one. `/clear` and `/fork` continue a session, and so does `/resume`
inside one: the app server keeps running (measured under a pty, every hook event of one Vibe
process reports one ppid across /clear, /resume and /fork), so its lock is held and its tie is
unchanged, and the name stays either way.

The hook is run as Vibe runs it (hooks/probe-lib.sh: `python -IS session_start.py`, the payload on
stdin, CB_VIBE_PID from the hook's own parent), and what came of it is read from the log it
writes into PLUGIN_DATA.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
HOOK = ROOT / "vibe" / "hooks" / "session_start.py"
PID = "4321"
NONCE = "abcdefghijklmnopqrstuvwxyz"  # 26 lower-case base32 characters


class World:
    """One Vibe process of one folder, as the hook beside it sees it."""

    def __init__(self, top: Path) -> None:
        self.top = top
        self.folder, self.state, self.data = top / "project", top / "state", top / "data"
        for folder in (self.folder, self.state, self.data, top / "home"):
            folder.mkdir(parents=True)

    def kept(self) -> Path:
        """The file the bus keeps this session's name in (turn_end.state_file's name)."""
        key = hashlib.sha1(str(self.folder.resolve()).encode()).hexdigest()[:16]
        return self.state / f"nonce-vibe-{key}-{PID}.env"

    @property
    def lock(self) -> Path:
        """The lock a server of this session holds for its whole run."""
        return self.kept().with_suffix(".lock")

    def kept_already(self) -> Path:
        """The part an earlier session of this folder and this number left."""
        path = self.kept()
        path.write_text(f"CB_SESSION_NONCE={NONCE}\n")
        return path

    def hold(self) -> int:
        """A server of this session: it opens the lock beside the part, then holds it."""
        fd = os.open(self.lock, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def session_start(self, source: str) -> dict[str, Any]:
        """The hook's run for a session_start of this `source`, and the log line it wrote."""
        payload = {"hook_event_name": "session_start", "source": source, "session_id": "v-1",
                   "cwd": str(self.folder)}
        env = {"PATH": os.environ["PATH"], "HOME": str(self.top / "home"),
               "PLUGIN_DATA": str(self.data), "CB_PROBE_STATE_DIR": str(self.state),
               "CB_VIBE_PID": PID}
        ran = subprocess.run([sys.executable, "-IS", str(HOOK)], input=json.dumps(payload),
                             env=env, capture_output=True, text=True, timeout=30)
        assert ran.returncode == 0, ran.stderr
        assert ran.stdout == "", ran.stdout  # the hook's answer is the shell hook's
        lines = (self.data / "probe" / "events.jsonl").read_text().splitlines()
        return json.loads(lines[-1])["payload"]


def test_a_held_lock_keeps_the_kept_name_and_the_lock(tmp_path: Path) -> None:
    """#532 review: a held lock means a server of this session runs, so the part is its name and
    stays, and the lock file stays with it: a second server would else take a fresh lock on the
    same name beside the first."""
    w = World(tmp_path)
    kept = w.kept_already()
    fd = w.hold()
    try:
        assert w.session_start("startup")["bus"] == "running"
        assert kept.exists() and w.lock.exists()
    finally:
        os.close(fd)
    # No server of this session runs now: the part is a dead session's and goes, the lock file
    # stays, free, as a server leaves it.
    assert w.session_start("startup")["bus"] == "removed"
    assert not kept.exists() and w.lock.exists()


def test_a_resume_in_a_new_server_forgets_a_dead_sessions_name(tmp_path: Path) -> None:
    """#532 review: /resume can come up in an app server with the number a session that died in
    this folder had, and no server holds the lock: that session's part is not this one's name."""
    w = World(tmp_path)
    kept = w.kept_already()
    assert w.session_start("resume")["bus"] == "removed"
    assert not kept.exists() and w.lock.exists()


def test_a_resume_inside_the_session_keeps_the_name(tmp_path: Path) -> None:
    """The measured case: /resume, /clear and /fork inside one session run no new app server, so
    its lock stays held and the name stays — the rule spares the session it belongs to."""
    w = World(tmp_path)
    kept = w.kept_already()
    fd = w.hold()
    try:
        for source in ("resume", "clear", "fork"):
            assert w.session_start(source)["bus"] in ("running", "continued")
            assert kept.exists()
    finally:
        os.close(fd)


def test_clear_and_fork_never_forget_the_name_even_without_a_server(tmp_path: Path) -> None:
    """#532: /clear and /fork continue a session whose server keeps its name; a hook that removed
    a free part here would hand the continued session a new agent."""
    w = World(tmp_path)
    kept = w.kept_already()
    for source in ("clear", "fork"):
        assert w.session_start(source)["bus"] == "continued"
        assert kept.exists()


def test_without_a_vibe_pid_nothing_is_named(tmp_path: Path) -> None:
    """A hook Vibe did not start names no session (probe-lib.sh hands no CB_VIBE_PID): no part
    of another session's is ever read or removed."""
    w = World(tmp_path)
    kept = w.kept_already()
    payload = {"hook_event_name": "session_start", "source": "startup", "cwd": str(w.folder)}
    env = {"PATH": os.environ["PATH"], "HOME": str(w.top / "home"), "PLUGIN_DATA": str(w.data),
           "CB_PROBE_STATE_DIR": str(w.state)}
    ran = subprocess.run([sys.executable, "-IS", str(HOOK)], input=json.dumps(payload), env=env,
                         capture_output=True, text=True, timeout=30)
    assert ran.returncode == 0, ran.stderr
    seen = json.loads((w.data / "probe" / "events.jsonl").read_text().splitlines()[-1])["payload"]
    assert seen["bus"] == "no pid"
    assert kept.exists()
