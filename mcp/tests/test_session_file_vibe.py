"""#532: a Vibe session is the app server's process, not the folder (RT-6.10, RT-6.17).

Vibe starts a plugin's MCP server and the hooks of the same session as children of one process
and gives neither of them a session id. The pid of that process arrives as CB_VIBE_PID
(vibe/server.sh hands it on): the endpoint file is keyed <prefix>-vibe-<pid>.env, the tie the
server writes is vibe:<first 16 hex of sha1(pid)>, and no workspace keys anything then. A Claude
Code session id still wins over the pid, and without either every name is as it was.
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
                                                 ("4321", "4321"), (" 4321\n", "4321")])
def test_the_vibe_pid_is_the_process_that_serves_the_session(monkeypatch, value: str,
                                                             expected: str) -> None:
    """A pid goes into a file name and, hashed, into CB_TIE: anything but a plain pid is none."""
    monkeypatch.setenv("CB_VIBE_PID", value)
    assert session_file.vibe_pid() == expected


def test_without_the_variable_the_vibe_pid_is_empty():
    assert "CB_VIBE_PID" not in os.environ
    assert session_file.vibe_pid() == ""


def test_a_vibe_process_keys_the_endpoint_file_on_its_pid(tmp_path: Path, monkeypatch) -> None:
    """CB_VIBE_PID=4321: endpoint-vibe-4321.env, and nothing named after the workspace."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    path = session_file.keyed_path("endpoint")
    assert path.name == "endpoint-vibe-4321.env"
    assert path.name.endswith("endpoint-vibe-4321.env")
    assert path == tmp_path / "state" / "choirbus" / "endpoint-vibe-4321.env"
    assert path.parent == session_file.state_dir()
    # The workspace keys nothing here: another Vibe session in the same checkout has its own
    # pid, and the folder's file would be that session's (RT-6.10).
    assert session_file.workspace_key() not in path.name
    assert path != session_file.state_dir() / f"endpoint-{session_file.workspace_key()}.env"
    assert session_file.keyed_path("session").name == "session-vibe-4321.env"  # every prefix


def test_the_tie_names_the_vibe_process_across_its_restarts(monkeypatch) -> None:
    """/clear and /resume change the session, not the process (#532): the tie holds."""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    assert session_file.session_tie() == ("vibe", "4321")
    assert session_file.tie() == "vibe:" + _hex("4321")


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
    """The pid keys the file, so no workspace is too broad (#532); the home directory stays
    refused as before without one (session_file.too_broad)."""
    home = Path(os.environ["HOME"])
    monkeypatch.chdir(home)
    assert session_file.unkeyed() == session_file.workspace()[0] != ""
    monkeypatch.setenv("CB_VIBE_PID", PID)
    assert session_file.unkeyed() == ""
