"""#1908 in a real `vibe`: quit, resume at once, and the name — with what is kept under it — stays.

Two `vibe -p` runs in one project, one HOME and one state folder, the plugin as a person has it
(the copied `vibe/`, its real `session_start` hook in front of the stand-in server), a fake model
and no bus, no login and no real model call. The first run leaves what a settled server of its
process would have written: the part (`nonce-vibe-<folder key>-<pid>.env`, the name is the nonce
in it) and the state keyed by that name (`asks-`, `read-`). The second run resumes that session in
a new process — `--resume <session id>`, the number the hook is told is a new one — while the
first part's lock is held for a moment, as a quitting server's exit work holds it, and the hook
must hand the part on: the same nonce, the same name, the same open task and read mark.

    uv run --directory mcp pytest ../tests/vibe/test_vibe_resume_name.py -s

Without `vibe` on the PATH it is SKIPPED, with that reason.

What it does not prove: the part is planted and so is the process number (the copied
`hook-lib.sh`'s `CB_TEST_VIBE_PID`, as in every test of this folder), so it shows the hook and the
resume, not a real server's part. Nothing in the server removes a part at its end, so a real one
stands there to be handed on.
"""

from __future__ import annotations

import fcntl
import os
import threading

import pytest

from test_vibe_e2e import REPLY, VIBE, Run, text, world

pytestmark = pytest.mark.skipif(VIBE is None, reason="`vibe` is not on the PATH: nothing was checked")

#: 26 lower-case base32 characters, as a part of a name is (session_file.NONCE_RE).
NONCE = "abcdefghijklmnopqrstuvwxyz"
#: The state a name keeps: an open task and a read mark, as the server writes them.
OPEN_TASK = 'CB_ASKS=[{"id": "a1", "what": "the open task"}]\n'
READ_MARK = "CB_READ=42\n"


def dead_pid() -> str:
    """A process number no process has: the number a quitting Vibe leaves behind."""
    for _ in range(50):
        pid = int.from_bytes(os.urandom(2), "big") % 30000 + 20000
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return str(pid)
        except (PermissionError, OverflowError):
            continue
    raise RuntimeError("no dead process number was found")


def session_of(run: Run) -> str:
    """The session id the plugin's `session_start` hook was given: what `--resume` takes."""
    ids = [p["session_id"] for p in run.payloads("session_start") if p.get("session_id")]
    assert ids, run
    return ids[-1]


def outcome(run: Run) -> str:
    """The hook's own word for what it did with the name (`session_start_name`'s `bus`)."""
    seen = run.payloads("session_start_name")
    assert seen, run
    return seen[-1]["bus"]


def test_a_resume_in_a_new_process_keeps_the_name_and_its_state() -> None:
    """The whole of #1908 in a real Vibe: the part is handed on, and the name it carries is
    still the one the open task and the read mark are kept under."""
    with world() as w:
        state = w.top / "home/.local/state/choirbus"
        state.mkdir(parents=True, exist_ok=True)
        w.vibe_pid = dead_pid()  # the run a person quits: its process is gone afterwards
        first = w.run([text(REPLY)])
        sid = session_of(first)
        old = w.vibe_pid
        # What a settled server of that process had written: the part, and the state of its name.
        (state / f"nonce-vibe-{w.folder_key()}-{old}.env").write_text(f"CB_SESSION_NONCE={NONCE}\n")
        (state / f"asks-{NONCE}.env").write_text(OPEN_TASK)
        (state / f"read-{NONCE}.env").write_text(READ_MARK)

        w.vibe_pid = dead_pid()  # the resume at once: a new process, the same session id
        fd = os.open(state / f"nonce-vibe-{w.folder_key()}-{old}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)  # the quitting server's exit work, for a moment
        threading.Timer(1.5, lambda: os.close(fd)).start()
        second = w.run([text(REPLY)], args=("--resume", sid))

        assert session_of(second) == sid, second  # the resume really reopened that session
        assert second.payloads("session_start")[-1]["source"] == "resume", second
        assert outcome(second) == "moved", second
        assert (state / f"nonce-vibe-{w.folder_key()}-{w.vibe_pid}.env").read_text() == \
            f"CB_SESSION_NONCE={NONCE}\n"
        assert not (state / f"nonce-vibe-{w.folder_key()}-{old}.env").exists()
        assert not (state / f"session-vibe-{w.folder_key()}-{old}.env").exists()
        assert (state / f"asks-{NONCE}.env").read_text() == OPEN_TASK
        assert (state / f"read-{NONCE}.env").read_text() == READ_MARK
