"""One host, several consoles (RT-6.57, ADR-038 point 8): the hook finds its server by the
session id of its environment, then the one in its input, then the workspace with its tie check."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from hook_rig import ROOT

LIB = ROOT / "cli" / "choirbus-lib.sh"


def _key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _lib(script: str, tmp_path: Path, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
    base = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s"), **env}
    return subprocess.run(["bash", "-c", f'source "$1"; {script}', "_", str(LIB)], input=stdin,
                          env=base, capture_output=True, text=True, timeout=30, cwd=tmp_path)


def _endpoint(tmp_path: Path, name: str, tie: str = "", **more: object) -> Path:
    """An endpoint file; `more` may name its workspace key (`ws`) and its server's pid (`pid`)."""
    ws, pid = more.get("ws", ""), more.get("pid", 0)
    d = tmp_path / "s" / "choirbus"
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    f = d / name
    f.write_text("CB_BUS_ENDPOINT=http://127.0.0.1:1\nCB_BUS_KEY=k\n" + (f"CB_TIE={tie}\n" if tie else "")
                 + (f"CB_WORKSPACE_KEY={ws}\n" if ws else "") + (f"CB_BUS_PID={pid}\n" if pid else ""))
    return f


def _gone_pid() -> int:
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def test_the_hook_inputs_session_id_is_tried_after_the_environments(tmp_path):
    """After /clear or a resume the environment's id names no file; the input's does."""
    f = _endpoint(tmp_path, f"endpoint-sid-{_key('input-sid')}.env")
    r = _lib("cb_read_hook_input; cb_bus_file", tmp_path, json.dumps({"session_id": "input-sid"}),
             CLAUDE_CODE_SESSION_ID="env-sid")
    assert r.returncode == 0 and r.stdout == str(f)
    first = _endpoint(tmp_path, f"endpoint-sid-{_key('env-sid')}.env")
    r = _lib("cb_read_hook_input; cb_bus_file", tmp_path, json.dumps({"session_id": "input-sid"}),
             CLAUDE_CODE_SESSION_ID="env-sid")
    assert r.stdout == str(first)  # the environment's id first


def test_without_a_session_id_the_workspace_is_tried_with_its_tie_check(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    name = f"endpoint-{_key(str(ws.resolve()))}.env"
    f = _endpoint(tmp_path, name, "workspace:x")
    r = _lib("cb_bus_file", tmp_path, CB_WORKSPACE=str(ws))
    assert r.returncode == 0 and r.stdout == str(f)
    _endpoint(tmp_path, name, "opencode:another")  # another session's server: refused, never spoken for
    r = _lib("cb_bus_file", tmp_path, CB_WORKSPACE=str(ws))
    assert r.returncode == 1


def test_with_a_claude_id_a_workspace_file_counts_only_for_one_of_its_ids(tmp_path):
    """RT-6.10: a Claude Code shell never takes a Cursor's, Codex's or a pre-0.108.0 server."""
    ws = tmp_path / "ws"
    ws.mkdir()
    name = f"endpoint-{_key(str(ws.resolve()))}.env"
    for tie in ("", "workspace:x", f"claude:{_key('third')}"):
        _endpoint(tmp_path, name, tie)
        r = _lib("cb_bus_file", tmp_path, CLAUDE_CODE_SESSION_ID="env-sid", CB_WORKSPACE=str(ws))
        assert r.returncode == 1, tie
    f = _endpoint(tmp_path, name, f"claude:{_key('input-sid')}")
    r = _lib("cb_read_hook_input; cb_bus_file", tmp_path, json.dumps({"session_id": "input-sid"}),
             CLAUDE_CODE_SESSION_ID="env-sid", CB_WORKSPACE=str(ws))
    assert r.returncode == 0 and r.stdout == str(f)


def test_a_server_under_a_third_id_is_named_as_the_cause_never_taken(tmp_path):
    """#1193: the server was started under A, the hook's environment and input both name B. Nothing
    tells it from another session's server in the same checkout (RT-6.10), so it is not taken;
    --any-tie finds it, so the cause line names a server under another session and its fix."""
    ws = tmp_path / "ws"
    ws.mkdir()
    wkey = _key(str(ws.resolve()))
    hook = json.dumps({"session_id": "b"})
    env = {"CLAUDE_CODE_SESSION_ID": "b", "CB_WORKSPACE": str(ws)}
    a = _endpoint(tmp_path, f"endpoint-sid-{_key('a')}.env", f"claude:{_key('a')}", ws=wkey, pid=os.getpid())
    r = _lib("cb_read_hook_input; cb_bus_file", tmp_path, hook, **env)
    assert r.returncode == 1 and r.stdout == ""
    r = _lib("cb_read_hook_input; cb_bus_file --any-tie", tmp_path, hook, **env)
    assert r.returncode == 0 and r.stdout == str(a)
    # another workspace's, a gone one's and a non-Claude one's server are not named
    a.unlink()
    _endpoint(tmp_path, f"endpoint-sid-{_key('o')}.env", f"claude:{_key('o')}", ws="0" * 16, pid=os.getpid())
    _endpoint(tmp_path, f"endpoint-sid-{_key('g')}.env", f"claude:{_key('g')}", ws=wkey, pid=_gone_pid())
    _endpoint(tmp_path, f"endpoint-sid-{_key('w')}.env", "workspace:x", ws=wkey, pid=os.getpid())
    r = _lib("cb_read_hook_input; cb_bus_file --any-tie", tmp_path, hook, **env)
    assert r.returncode == 1 and r.stdout == ""


def test_the_server_writes_the_workspace_key_the_hook_computes(tmp_path, monkeypatch):
    import sys
    sys.path.insert(0, str(ROOT / "mcp" / "src"))
    from choirbus import session_file
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setenv("CB_WORKSPACE", str(ws))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    r = _lib("cb_workspace_key", tmp_path, CB_WORKSPACE=str(ws))
    assert r.stdout.strip() == session_file.workspace_key() == _key(str(ws.resolve()))


def test_the_input_id_is_kept_beside_the_environments(tmp_path):
    r = _lib('cb_read_hook_input; printf "%s %s" "$CLAUDE_CODE_SESSION_ID" "$CB_HOOK_SESSION_ID"', tmp_path,
             json.dumps({"session_id": "input-sid"}), CLAUDE_CODE_SESSION_ID="env-sid")
    assert r.stdout == "env-sid input-sid"
    r = _lib('cb_read_hook_input; printf "%s %s" "$CLAUDE_CODE_SESSION_ID" "$CB_HOOK_SESSION_ID"', tmp_path,
             json.dumps({"session_id": "input-sid"}))
    assert r.stdout == "input-sid input-sid"
