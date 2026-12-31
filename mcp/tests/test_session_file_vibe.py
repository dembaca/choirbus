"""#532: a Vibe session is the app server's process and its folder, not either alone (RT-6.10,
RT-6.17).

Vibe starts a plugin's MCP server and the hooks of the same session as children of one process
and gives neither of them a session id. The pid of that process arrives as CB_VIBE_PID
(vibe/server.sh hands it on): the endpoint file is keyed <prefix>-vibe-<folder key>-<pid>.env,
the tie the server writes is vibe:<first 16 hex of sha1("<pid>\0<folder>")>, and no workspace
keys anything alone then. A process number alone is not enough: after a reboot it comes round
again, and a session that took the number of an old one would adopt its name, its bot and its
files. A Claude Code session id still wins over the pid, and without either every name is as
it was.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from choirbus import session_file
from takeover_rig import NAME, NAME_B

PID = "4321"


def _hex(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


@pytest.fixture(autouse=True)
def _one_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No session id of any harness, no Vibe pid, a workspace of its own and a state dir of its
    own (the session files of this host are never read)."""
    for var in ("CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID", "PI_SESSION_ID", "CB_VIBE_PID",
                "CLAUDE_PROJECT_DIR", "CB_WORKSPACE"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(session_file, "_roots_dir", None)
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path / "ws")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


@pytest.mark.parametrize(("value", "expected"), [("", ""), ("abc", ""), ("0", ""), ("1", ""),
                                                 ("²", ""), ("4321", "4321"), (" 4321\n", "4321"),
                                                 ("08", "8")])
def test_the_vibe_pid_is_the_process_that_serves_the_session(monkeypatch, value: str,
                                                             expected: str) -> None:
    """A pid goes into a file name and, hashed, into CB_TIE: anything but ASCII digits that name
    a process is none (``isdigit`` alone takes "²", and `int` would raise on it)."""
    monkeypatch.setenv("CB_VIBE_PID", value)
    assert session_file.vibe_pid() == expected


def test_without_the_variable_the_vibe_pid_is_empty():
    assert "CB_VIBE_PID" not in os.environ
    assert session_file.vibe_pid() == ""


def test_a_vibe_process_keys_the_endpoint_file_on_its_pid_and_folder(tmp_path: Path, monkeypatch) -> None:
    """CB_VIBE_PID=4321: endpoint-vibe-<folder key>-4321.env, and no file of the folder alone."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    key = session_file.workspace_key()
    path = session_file.keyed_path("endpoint")
    assert path.name == f"endpoint-vibe-{key}-4321.env"
    assert path == tmp_path / "state" / "choirbus" / f"endpoint-vibe-{key}-4321.env"
    assert path.parent == session_file.state_dir()
    # The folder keys nothing alone: another Vibe session in the same checkout has its own pid,
    # and the folder's file would be that session's (RT-6.10).
    assert path != session_file.state_dir() / f"endpoint-{key}.env"
    assert session_file.keyed_path("session").name == f"session-vibe-{key}-4321.env"  # every prefix


def test_the_tie_names_the_vibe_process_and_the_folder_it_serves(monkeypatch) -> None:
    """/clear and /resume change the session, not the process (#532): the tie holds; and the
    folder is in it, since after a reboot the number comes round again."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    folder = session_file.project_dir()
    assert session_file.session_tie() == ("vibe", f"{PID}\0{folder}")
    assert session_file.tie() == "vibe:" + _hex(f"{PID}\0{folder}")


def test_the_same_pid_in_another_folder_is_another_session(tmp_path: Path, monkeypatch) -> None:
    """#532: a reboot gives a new session the number of an old one; the folder tells the two
    apart, so the new session never reads the old session's file or tie."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    here = {"path": session_file.keyed_path("endpoint"), "tie": session_file.tie()}
    (tmp_path / "other").mkdir()
    monkeypatch.chdir(tmp_path / "other")
    assert session_file.keyed_path("endpoint") != here["path"]
    assert session_file.keyed_path("endpoint").name == f"endpoint-vibe-{session_file.workspace_key()}-4321.env"
    assert session_file.tie() != here["tie"]
    assert session_file.session_tie()[0] == "vibe"


def test_the_kept_name_is_never_another_folders(tmp_path: Path, monkeypatch) -> None:
    """#532: the name is kept in this folder's and this process's file, the one the plugin's
    session_start hook removes (vibe/hooks/session_start.py)."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    here = session_file._unbound_nonce_path()
    assert here is not None and here.name == f"nonce-vibe-{session_file.workspace_key()}-4321.env"
    (tmp_path / "other").mkdir()
    monkeypatch.chdir(tmp_path / "other")
    there = session_file._unbound_nonce_path()
    assert there is not None and there != here
    assert there.name == f"nonce-vibe-{session_file.workspace_key()}-4321.env"


def test_a_session_id_still_beats_the_pid(monkeypatch) -> None:
    """A Claude Code session id keys its own file: the pid never names one beside it."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s1")
    assert session_file.keyed_path("endpoint").name == f"endpoint-sid-{_hex('s1')}.env"
    assert session_file.session_tie() == ("claude", "s1")


def test_without_either_the_workspace_keys_as_before() -> None:
    """Regression: Cursor, Codex and every pre-0.108.0 session keep the folder's names."""
    path = session_file.keyed_path("endpoint")
    assert path.name == f"endpoint-{session_file.workspace_key()}.env"
    assert path == session_file.state_dir() / f"endpoint-{_hex(session_file.project_dir())}.env"
    assert session_file.session_tie() == ("workspace", session_file.project_dir())
    assert session_file.tie() == "workspace:" + _hex(session_file.project_dir())


def test_a_vibe_process_is_never_unkeyed_not_even_in_the_home_directory(monkeypatch) -> None:
    """The pid and the folder key the file, so no workspace is too broad (#532); the home
    directory stays refused as before without one (session_file.too_broad)."""
    home = Path(os.environ["HOME"])
    monkeypatch.chdir(home)
    assert session_file.unkeyed() == session_file.workspace()[0] != ""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    assert session_file.unkeyed() == ""


def test_a_reused_pid_takes_no_old_sessions_state_over(monkeypatch) -> None:
    """#532 review, RT-6.2 step 9: after a reboot a new Vibe process can come up with the number
    of one that died in the same folder, so its CB_TIE is that session's — and the latch would
    copy the open asks and threads of a session it never was. The Vibe tie takes no predecessor:
    a restarted server of one session keeps its nonce instead, so its name is its own and needs
    no takeover."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://login.example/realms/choirbus")
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "choirbus-host")
    state = session_file.state_dir()
    state.mkdir(parents=True)
    # The dead session of this folder and this number: its marker names this very tie, and its
    # lock lies free beside it.
    gone = NAME
    (state / f"copied-{gone}.env").write_text(f"CB_TIE={session_file.tie()}\n"
                                              f"CB_INSTALL={session_file.install()}\n")
    (state / f"asks-{gone}.env").write_text("an open ask\n")
    (state / f"threads-{gone}.env").write_text("a thread\n")
    (state / f"key-{gone}.lock").write_text("")
    assert session_file.latch(NAME_B, "work", "") == []
    assert not (state / f"asks-{NAME_B}.env").exists()
    assert not (state / f"threads-{NAME_B}.env").exists()
    assert "CB_TAKEN_BY" not in (state / f"copied-{gone}.env").read_text()
    assert session_file.state_key("") == NAME_B
