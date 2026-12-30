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
