"""One host, several consoles (RT-6.57, ADR-038 point 4): the hook finds its server by the
session id of its environment, then the one in its input, then the workspace with its tie check."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from conftest import ROOT

LIB = ROOT / "cli" / "choirbus-lib.sh"


def _key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _lib(script: str, tmp_path: Path, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
    base = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s"), **env}
    return subprocess.run(["bash", "-c", f'source "$1"; {script}', "_", str(LIB)], input=stdin,
                          env=base, capture_output=True, text=True, timeout=30, cwd=tmp_path)


def _endpoint(tmp_path: Path, name: str, tie: str = "") -> Path:
    d = tmp_path / "s" / "choirbus"
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_text("CB_BUS_ENDPOINT=http://127.0.0.1:1\nCB_BUS_KEY=k\n" + (f"CB_TIE={tie}\n" if tie else ""))
    return f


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


def test_with_no_file_for_either_id_the_workspace_is_tried_with_its_tie_check(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    name = f"endpoint-{_key(str(ws.resolve()))}.env"
    f = _endpoint(tmp_path, name, "workspace:x")
    r = _lib("cb_bus_file", tmp_path, CLAUDE_CODE_SESSION_ID="env-sid", CB_WORKSPACE=str(ws))
    assert r.returncode == 0 and r.stdout == str(f)
    _endpoint(tmp_path, name, "opencode:another")  # another session's server: refused, never spoken for
    r = _lib("cb_bus_file", tmp_path, CLAUDE_CODE_SESSION_ID="env-sid", CB_WORKSPACE=str(ws))
    assert r.returncode == 1


def test_the_input_id_is_kept_beside_the_environments(tmp_path):
    r = _lib('cb_read_hook_input; printf "%s %s" "$CLAUDE_CODE_SESSION_ID" "$CB_HOOK_SESSION_ID"', tmp_path,
             json.dumps({"session_id": "input-sid"}), CLAUDE_CODE_SESSION_ID="env-sid")
    assert r.stdout == "env-sid input-sid"
    r = _lib('cb_read_hook_input; printf "%s %s" "$CLAUDE_CODE_SESSION_ID" "$CB_HOOK_SESSION_ID"', tmp_path,
             json.dumps({"session_id": "input-sid"}))
    assert r.stdout == "input-sid input-sid"
