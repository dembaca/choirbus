"""#532: in Vibe a session is the app server's process, not the folder (RT-6.10, RT-6.17).

Vibe starts a plugin's hooks and the commands of its shell tool as children of one process, and
sets VIBE_SESSION for them: there $PPID is that process. A hook hands the number on as
CB_VIBE_PID (the login script it starts has another parent). The session's endpoint file is
endpoint-vibe-<pid>.env and its tie vibe:<first 16 hex of sha1(pid)>; the folder's own server is
another session's and is never spoken for. Cursor, Codex and OpenCode keep the workspace's file.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

from hook_rig import ROOT

LIB = ROOT / "cli" / "choirbus-lib.sh"
PID = "4321"


def _key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _lib(script: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """The library sourced in a shell of its own, with a private state dir. That shell's parent
    is this test's process: `$PPID` names it (bash's PPID is read-only, so it cannot be set)."""
    base = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s")}
    base.update(env)
    return subprocess.run(["bash", "-c", f'source "$1"; {script}', "_", str(LIB)], env=base,
                          capture_output=True, text=True, timeout=30, cwd=tmp_path)


def _endpoint(tmp_path: Path, name: str, tie: str = "", ws: str = "") -> Path:
    """An endpoint file in the state dir, as the server of a session writes it."""
    d = tmp_path / "s" / "choirbus"
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    f = d / name
    f.write_text("CB_BUS_ENDPOINT=http://127.0.0.1:1\nCB_BUS_KEY=k\n"
                 + (f"CB_TIE={tie}\n" if tie else "")
                 + (f"CB_WORKSPACE_KEY={ws}\n" if ws else ""))
    return f


def _said(stderr: str) -> bool:
    """Whether a reason says the folder's server belongs to another session (a Vibe one) and
    names the fix: use the bus tools of this session."""
    return any(re.search(r"belongs to another\s+(\w+\s+)?session", line) and "use the bus tools" in line
               for line in stderr.splitlines())


def test_a_vibe_shell_finds_the_file_of_the_process_that_started_it(tmp_path):
    """$PPID is the app server: the file keyed on it is this session's, whatever the folder."""
    parent = str(os.getpid())
    f = _endpoint(tmp_path, f"endpoint-vibe-{parent}.env", f"vibe:{_key(parent)}")
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1")
    assert r.returncode == 0 and r.stdout == str(f)
    r = _lib("cb_bus_file", tmp_path)  # elsewhere nothing changes: a plain shell takes none
    assert r.returncode == 1 and r.stdout == ""


def test_the_pid_the_hooks_hand_on_names_the_file(tmp_path):
    """The plugin's hooks pass the server's pid as CB_VIBE_PID (#532)."""
    f = _endpoint(tmp_path, f"endpoint-vibe-{PID}.env", f"vibe:{_key(PID)}")
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.returncode == 0 and r.stdout == str(f)


def test_the_pid_handed_on_wins_over_the_parent(tmp_path):
    """A login script the hooks start has the hook for a parent, so the variable decides."""
    parent = str(os.getpid())
    ppid_file = _endpoint(tmp_path, f"endpoint-vibe-{parent}.env", f"vibe:{_key(parent)}")
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1")
    assert r.returncode == 0 and r.stdout == str(ppid_file)  # without the variable: $PPID
    f = _endpoint(tmp_path, f"endpoint-vibe-{PID}.env", f"vibe:{_key(PID)}")
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.returncode == 0 and r.stdout == str(f)
    r = _lib("cb_shell_tie", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.stdout == f"vibe:{_key(PID)}"


def test_the_folders_server_is_another_sessions_in_vibe(tmp_path):
    """Only endpoint-<workspace key>.env there: another session's server, so the shell has none
    of its own and is told why, never speaking as that session's agent (RT-6.10)."""
    ws = tmp_path / "ws"
    ws.mkdir()
    wkey = _key(str(ws.resolve()))
    _endpoint(tmp_path, f"endpoint-{wkey}.env", f"workspace:{wkey}", ws=wkey)
    env = {"VIBE_SESSION": "1", "CB_VIBE_PID": PID, "CB_WORKSPACE": str(ws)}
    r = _lib("cb_bus_file", tmp_path, **env)
    assert r.returncode == 1 and r.stdout == ""
    r = _lib("cb_bus_explain", tmp_path, **env)
    assert _said(r.stderr), r.stderr
    assert "no MCP server of this session found" not in r.stderr


def test_a_workspace_tie_is_another_sessions_in_vibe_and_the_shells_elsewhere(tmp_path):
    """Regression: a plain shell (Cursor, Codex) keeps taking its workspace's file (#469)."""
    ws = tmp_path / "ws"
    ws.mkdir()
    wkey = _key(str(ws.resolve()))
    f = _endpoint(tmp_path, f"endpoint-{wkey}.env", f"workspace:{wkey}")
    tie_ok = f'cb_bus_tie_ok "{f}" && echo ok || echo no'
    r = _lib(tie_ok, tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.stdout.strip() == "no", r.stderr
    r = _lib(tie_ok, tmp_path)
    assert r.stdout.strip() == "ok", r.stderr


def test_a_vibe_shells_tie_is_its_process(tmp_path):
    """session_file.tie's `vibe:` answer, beside the OpenCode and pi ones that stay as they are."""
    r = _lib("cb_shell_tie", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.stdout == f"vibe:{_key(PID)}"
    r = _lib("cb_shell_tie", tmp_path, VIBE_SESSION="1")  # Vibe's shell tool: $PPID
    assert r.stdout == f"vibe:{_key(str(os.getpid()))}"
    r = _lib("cb_shell_tie", tmp_path, OPENCODE_SESSION_ID="oc-1")
    assert r.stdout == f"opencode:{_key('oc-1')}"
    r = _lib("cb_shell_tie", tmp_path, PI_SESSION_ID="pi-1")
    assert r.stdout == f"pi:{_key('pi-1')}"
    r = _lib("cb_shell_tie", tmp_path)  # no harness session at all: nothing to say
    assert r.returncode == 0 and r.stdout == ""
