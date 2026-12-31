"""#532: in Vibe a session is the app server's process and the folder it serves (RT-6.10, RT-6.17).

Vibe starts a plugin's hooks and the commands of its shell tool as children of one process, and
sets VIBE_SESSION for them: there $PPID is that process. A hook hands the number on as
CB_VIBE_PID (the login script it starts has another parent). The session's endpoint file is
endpoint-vibe-<folder key>-<pid>.env and its tie vibe:<first 16 hex of sha1("<pid>\0<folder>")>,
so neither the number alone — which comes round again after a reboot — nor the folder alone —
which two sessions share — names a session; the folder's own server is another session's and is
never spoken for. Cursor, Codex and OpenCode keep the workspace's file.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest

from hook_rig import ROOT

LIB = ROOT / "cli" / "choirbus-lib.sh"
PID = "4321"


def _key(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()[:16]


def _folder(tmp_path: Path) -> str:
    """The folder the library cuts the key from: the shell's $PWD, resolved (cb_workspace_dir)."""
    return str(tmp_path.resolve())


def _vibe_name(tmp_path: Path, pid: str, folder: str | None = None) -> str:
    """The endpoint file of a Vibe session: its folder and its process (#532)."""
    return f"endpoint-vibe-{_key(folder or _folder(tmp_path))}-{pid}.env"


def _vibe_tie(tmp_path: Path, pid: str, folder: str | None = None) -> str:
    """session_file.tie's `vibe:` answer: the hash of the process and the folder both."""
    return "vibe:" + _key(f"{pid}\0{folder or _folder(tmp_path)}")


def _lib(script: str, tmp_path: Path, where: Path | None = None, **env: str) -> subprocess.CompletedProcess:
    """The library sourced in a shell of its own, with a private state dir. That shell's parent
    is this test's process: `$PPID` names it (bash's PPID is read-only, so it cannot be set).
    `where`: the folder it runs in, `tmp_path` (whose key the files of these tests are named
    after) by default."""
    base = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s")}
    base.update(env)
    return subprocess.run(["bash", "-c", f'source "$1"; {script}', "_", str(LIB)], env=base,
                          capture_output=True, text=True, timeout=30, cwd=where or tmp_path)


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
    """$PPID is the app server: the file keyed on it and this folder is this session's."""
    parent = str(os.getpid())
    f = _endpoint(tmp_path, _vibe_name(tmp_path, parent), _vibe_tie(tmp_path, parent))
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1")
    assert r.returncode == 0 and r.stdout == str(f)
    r = _lib("cb_bus_file", tmp_path)  # elsewhere nothing changes: a plain shell takes none
    assert r.returncode == 1 and r.stdout == ""


def test_the_pid_the_hooks_hand_on_names_the_file(tmp_path):
    """A shell a hook starts — /choirbus-join's — takes the number the hook hands on (#532)."""
    f = _endpoint(tmp_path, _vibe_name(tmp_path, PID), _vibe_tie(tmp_path, PID))
    r = _lib("cb_bus_file", tmp_path, CB_VIBE_PID=PID)
    assert r.returncode == 0 and r.stdout == str(f)


def test_a_command_vibes_shell_tool_runs_takes_its_parent_never_a_variable(tmp_path):
    """#532 review: Vibe's shell tool hands its environment on, so a CB_VIBE_PID in it could name
    another session's server. There the parent decides, and the variable is not read."""
    parent = str(os.getpid())
    ppid_file = _endpoint(tmp_path, _vibe_name(tmp_path, parent), _vibe_tie(tmp_path, parent))
    _endpoint(tmp_path, _vibe_name(tmp_path, PID), _vibe_tie(tmp_path, PID))
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.returncode == 0 and r.stdout == str(ppid_file)
    r = _lib("cb_shell_tie", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)
    assert r.stdout == _vibe_tie(tmp_path, parent)


def test_the_same_process_in_another_folder_is_another_session(tmp_path):
    """#532: the number comes round again after a reboot, so the folder is in the name too; the
    other folder's file is never this shell's."""
    parent = str(os.getpid())
    other = tmp_path / "other"
    other.mkdir()
    elsewhere = _endpoint(tmp_path, _vibe_name(tmp_path, parent, folder=str(other.resolve())),
                          _vibe_tie(tmp_path, parent, folder=str(other.resolve())))
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1")
    assert r.returncode == 1 and r.stdout == "", (r.returncode, r.stdout, elsewhere)
    f = _endpoint(tmp_path, _vibe_name(tmp_path, parent), _vibe_tie(tmp_path, parent))
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1")
    assert r.returncode == 0 and r.stdout == str(f)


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


def test_a_vibe_shells_tie_is_its_process_and_folder(tmp_path):
    """session_file.tie's `vibe:` answer, beside the OpenCode and pi ones that stay as they are."""
    parent = str(os.getpid())
    r = _lib("cb_shell_tie", tmp_path, VIBE_SESSION="1", CB_VIBE_PID=PID)  # the parent decides
    assert r.stdout == _vibe_tie(tmp_path, parent)
    r = _lib("cb_shell_tie", tmp_path, CB_VIBE_PID=PID)  # a hook's shell: the number handed on
    assert r.stdout == _vibe_tie(tmp_path, PID)
    r = _lib("cb_shell_tie", tmp_path, OPENCODE_SESSION_ID="oc-1")
    assert r.stdout == f"opencode:{_key('oc-1')}"
    r = _lib("cb_shell_tie", tmp_path, PI_SESSION_ID="pi-1")
    assert r.stdout == f"pi:{_key('pi-1')}"
    r = _lib("cb_shell_tie", tmp_path)  # no harness session at all: nothing to say
    assert r.returncode == 0 and r.stdout == ""


@pytest.mark.parametrize("value", ["0", "1", "00", "01", " 2x", "²"])
def test_a_number_no_process_has_names_no_session(tmp_path, value):
    """0 and 1 belong to no Vibe process, and anything but digits is no number (#532)."""
    r = _lib("cb_vibe_pid || echo none", tmp_path, CB_VIBE_PID=value)
    assert r.returncode == 0 and r.stdout.strip() == "none", r.stderr


def test_the_number_is_printed_without_leading_zeros(tmp_path):
    """"08" is 8: the number goes into a file name, and the server writes it without a zero."""
    r = _lib("cb_vibe_pid", tmp_path, CB_VIBE_PID="08")
    assert r.returncode == 0 and r.stdout == "8", r.stderr


def test_a_vibe_shell_never_speaks_as_the_claude_session_it_inherits(tmp_path):
    """#532 review, RT-6.10: a Vibe started from a Claude Code shell hands that session's
    CLAUDE_CODE_SESSION_ID on to every command of its shell tool, and endpoint-sid-<key>.env is
    another agent's file: with VIBE_SESSION set the Vibe tie is asked first and Claude's id never,
    so the shell reaches its own session or none."""
    parent = str(os.getpid())
    claude = _endpoint(tmp_path, f"endpoint-sid-{_key('c-1')}.env", f"claude:{_key('c-1')}")
    vibe = _endpoint(tmp_path, _vibe_name(tmp_path, parent), _vibe_tie(tmp_path, parent))
    env = {"VIBE_SESSION": "1", "CLAUDE_CODE_SESSION_ID": "c-1"}
    r = _lib("cb_bus_file", tmp_path, **env)
    assert r.returncode == 0 and r.stdout == str(vibe), (r.returncode, r.stdout, r.stderr)
    assert claude.exists()
    vibe.unlink()  # no file of this shell's own: none at all, never the Claude agent's
    r = _lib("cb_bus_file", tmp_path, **env)
    assert r.returncode == 1 and r.stdout == "", (r.returncode, r.stdout)


def test_a_vibe_shells_start_report_is_never_the_claude_sessions(tmp_path):
    """#532 review: cb_start_file follows the same rule — this session's report is the one keyed
    on the Vibe process and the folder, never the start stage of the id it inherits."""
    parent = str(os.getpid())
    d = tmp_path / "s" / "choirbus"
    d.mkdir(parents=True)
    d.chmod(0o700)
    claude = d / f"start-stage-sid-{_key('c-1')}.json"
    claude.write_text("[]")
    vibe = d / f"start-stage-vibe-{_key(_folder(tmp_path))}-{parent}.json"
    vibe.write_text("[]")
    env = {"VIBE_SESSION": "1", "CLAUDE_CODE_SESSION_ID": "c-1"}
    r = _lib("cb_start_file", tmp_path, **env)
    assert r.returncode == 0 and r.stdout == str(vibe), (r.returncode, r.stdout, r.stderr)
    vibe.unlink()
    r = _lib("cb_start_file", tmp_path, **env)
    assert r.returncode == 1 and r.stdout == "", (r.returncode, r.stdout)


def test_an_opencode_file_in_the_folder_is_named_as_one(tmp_path):
    """#532 review: the folder's file may be a session of any harness — an OpenCode one, not "a
    Vibe session" — and the reason names the session it found, its CB_TIE's harness."""
    ws = tmp_path / "ws"
    ws.mkdir()
    wkey = _key(str(ws.resolve()))
    _endpoint(tmp_path, f"endpoint-{wkey}.env", f"opencode:{_key('oc-1')}", ws=wkey)
    env = {"VIBE_SESSION": "1", "CB_VIBE_PID": PID, "CB_WORKSPACE": str(ws)}
    r = _lib("cb_bus_file", tmp_path, **env)
    assert r.returncode == 1 and r.stdout == "", (r.returncode, r.stdout)
    r = _lib("cb_bus_explain", tmp_path, **env)
    assert "another opencode session" in r.stderr, r.stderr
    assert "another Vibe session" not in r.stderr, r.stderr


def test_a_claude_hooks_shell_in_a_vibe_shell_is_not_told_the_vibe_advice(tmp_path):
    """#532 second review: a hook of another harness started from a Vibe shell inherits
    VIBE_SESSION=1, and with no server of its own cb_bus_explain handed it the Vibe advice — for a
    session it does not have. The Vibe branch asks Vibe only where no hook id came
    (CB_HOOK_SESSION_ID empty), so such a shell is told what is true for it."""
    env = {"VIBE_SESSION": "1", "CB_HOOK_SESSION_ID": "h-1"}
    r = _lib("cb_bus_explain", tmp_path, **env)
    assert "no MCP server of this session found" in r.stderr, r.stderr
    assert "exec <script>" not in r.stderr, r.stderr


def test_a_shell_in_a_subfolder_is_told_the_folder_that_works(tmp_path):
    """#532 review, RT-6.10: this session's file is keyed on the folder its server serves, so a
    shell in a subfolder names none, and `exec <script>` keeps that folder and fails there too.
    The reason names that folder and the form that works: `cd <folder> && exec <script>`."""
    parent = str(os.getpid())
    _endpoint(tmp_path, _vibe_name(tmp_path, parent), _vibe_tie(tmp_path, parent))
    sub = tmp_path / "sub"
    sub.mkdir()
    env = {"VIBE_SESSION": "1"}
    r = _lib("cb_bus_file", tmp_path, where=sub, **env)
    assert r.returncode == 1 and r.stdout == "", (r.returncode, r.stdout)
    r = _lib("cb_bus_explain", tmp_path, where=sub, **env)
    assert f"'cd {tmp_path} && exec <script>'" in r.stderr, r.stderr
    assert "belongs to another" not in r.stderr, r.stderr


def test_a_hooks_claude_session_in_a_vibe_shell_finds_its_own_file(tmp_path):
    """#532 review, RT-6.10: another harness started from a Vibe shell inherits VIBE_SESSION=1, and
    each of its commands then looks for the Vibe session's file — which no such process has, so a
    hook finds no server at all. A hook hands its input's session id on (CB_HOOK_SESSION_ID), and
    that file is the session's own; only a command without one asks the Vibe tie, as a Vibe shell
    always did (a plain command there names nothing and still exits 3)."""
    parent = str(os.getpid())
    hook = _endpoint(tmp_path, f"endpoint-sid-{_key('h-1')}.env", f"claude:{_key('h-1')}")
    vibe = _endpoint(tmp_path, _vibe_name(tmp_path, parent), _vibe_tie(tmp_path, parent))
    env = {"VIBE_SESSION": "1", "CB_HOOK_SESSION_ID": "h-1"}
    r = _lib("cb_bus_file", tmp_path, **env)
    assert r.returncode == 0 and r.stdout == str(hook), (r.returncode, r.stdout, r.stderr)
    r = _lib("cb_bus_file", tmp_path, VIBE_SESSION="1")  # no hook input: the Vibe session's own
    assert r.returncode == 0 and r.stdout == str(vibe), (r.returncode, r.stdout, r.stderr)


def test_a_hooks_claude_session_in_a_vibe_shell_finds_its_own_start_report(tmp_path):
    """The same rule for cb_start_file: the start report keyed on the session id the hook input
    names, never the Vibe session's — and the Vibe one for a command that names no id."""
    parent = str(os.getpid())
    d = tmp_path / "s" / "choirbus"
    d.mkdir(parents=True)
    d.chmod(0o700)
    hook = d / f"start-stage-sid-{_key('c-1')}.json"
    hook.write_text("[]")
    vibe = d / f"start-stage-vibe-{_key(_folder(tmp_path))}-{parent}.json"
    vibe.write_text("[]")
    env = {"VIBE_SESSION": "1", "CLAUDE_CODE_SESSION_ID": "c-1", "CB_HOOK_SESSION_ID": "c-1"}
    r = _lib("cb_start_file", tmp_path, **env)
    assert r.returncode == 0 and r.stdout == str(hook), (r.returncode, r.stdout, r.stderr)
    r = _lib("cb_start_file", tmp_path, VIBE_SESSION="1", CLAUDE_CODE_SESSION_ID="c-1")
    assert r.returncode == 0 and r.stdout == str(vibe), (r.returncode, r.stdout, r.stderr)
