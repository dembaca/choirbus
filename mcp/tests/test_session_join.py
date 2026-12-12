"""session_start side effects: project-channel join, suffix, hook hand-over."""

import json
import os
import subprocess
import time
from pathlib import Path

import httpx
import pytest

from choirbus import session_file
from choirbus.client import unique_name
from choirbus.session_file import SessionInfo

REPO = Path(__file__).resolve().parents[2]
INFO = SessionInfo(
    url="https://mm.example", name="proj-ab12cd34", username="agent-proj-ab12cd34",
    user_id="uid10000000000000000000000", bot_token="tok-secret",
)


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)




def _handler(join_status):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        p = req.url.path
        if p == "/api/v4/teams/name/agents":
            return httpx.Response(200, json={"id": "tid00000000000000000000000"})
        if p == "/api/v4/teams/tid00000000000000000000000/channels/name/proj-chan":
            return httpx.Response(200, json={"id": "cid00000000000000000000000"})
        if p == "/api/v4/channels/cid00000000000000000000000/members":
            assert json.loads(req.content) == {"user_id": "uid10000000000000000000000"}
            return httpx.Response(join_status, json={})
        if p.startswith("/api/v4/users/me/teams/"):
            return httpx.Response(200, json=[])
        return httpx.Response(404, json={})

    return handler, calls












def test_unique_name_suffix_and_length():
    n = unique_name("vtpm-hogan")
    assert n.startswith("vtpm-hogan-") and len(n) == len("vtpm-hogan-") + 4
    long = unique_name("a" * 32)
    assert len(long) <= 32 and long.rsplit("-", 1)[0] == "a" * 27  # 32 - "-" - 4 random chars
    assert unique_name("vtpm") != unique_name("vtpm")


def test_unique_name_uses_session_id(monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "018ggFVR-xxxx")
    a, b = unique_name("vtpm"), unique_name("vtpm")
    assert a.startswith("vtpm-018gg") and a != b  # same session, new name each time


def test_session_file_is_private_and_removed():
    path = session_file.write(INFO, "agents", "agents")
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert "MM_BOT_TOKEN=tok-secret" in path.read_text()
    session_file.remove()
    assert not path.exists()
    session_file.remove()  # idempotent


def _bash(script, **env):
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True,
        env={**os.environ, **env}, cwd=REPO,
    )


FIND = f'source "{REPO}/cli/choirbus-lib.sh"; cb_bus_file; echo "[$MM_BOT_TOKEN]"'


def _endpoint(session_path):
    """The endpoint file the server writes next to its session file, same key:
    the file cb_bus_file looks for."""
    path = session_path.with_name(session_path.name.replace("mcp-", "endpoint-", 1))
    path.write_text("")
    return path


def test_hooks_find_the_file_the_server_names():
    """RT-6.10, RT-6.17 step 2: Python and bash derive the same file name —
    otherwise hooks stay inert. The shell finds the file; it never loads the
    token from it (no token in an agent's shell)."""
    path = _endpoint(session_file.write(INFO, "agents", "agents"))
    r = _bash(FIND, CB_MM_BOT_TOKEN="")
    assert r.stdout.strip() == f"{path}[]", r.stderr
    assert "mm_load_hook_session" not in (REPO / "cli" / "choirbus-lib.sh").read_text()


def test_hooks_launch_under_bash():
    """Regression: `sh` is dash on Debian; the scripts use <<< and [[ ]]."""
    hooks = json.loads((REPO / "hooks/hooks.json").read_text())["hooks"]
    for entries in hooks.values():
        for entry in entries:
            for hook in entry["hooks"]:
                assert hook["command"].startswith("bash "), hook["command"]


def test_stop_hook_without_bus_exits_zero():
    r = subprocess.run(
        ["bash", str(REPO / "hooks/stop-inbox-check.sh")],
        input='{"stop_hook_active": false}', capture_output=True, text=True,
        env={k: v for k, v in os.environ.items() if not k.startswith(("MM_", "MATTERMOST"))},
    )
    assert r.returncode == 0, r.stderr






def test_a_shell_in_a_subdirectory_walks_up_to_the_workspace(tmp_path):
    """RT-6.17 step 2: no variable names the workspace (OpenCode's shell): the
    shell walks up from its real directory to the server's file. A named
    workspace is taken as it is, with no walk."""
    path = _endpoint(session_file.write(INFO, "agents", "agents"))  # keyed on CLAUDE_PROJECT_DIR=tmp_path
    sub = tmp_path / "src" / "deep"
    sub.mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    r = subprocess.run(["bash", "-c", FIND], capture_output=True, text=True, env=env, cwd=sub)
    assert r.stdout.strip() == f"{path}[]", r.stderr
    assert _bash(FIND, CLAUDE_PROJECT_DIR=str(sub)).stdout.strip() == "[]"


def test_hook_outside_project_finds_nothing(tmp_path):
    other = tmp_path.parent / "elsewhere"
    other.mkdir(exist_ok=True)
    r = _bash(FIND, CB_MM_BOT_TOKEN="", CLAUDE_PROJECT_DIR=str(other))
    assert r.stdout.strip() == "[]"




def _patch_http(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(
        "choirbus.client.httpx.Client",
        lambda **kw: real(transport=httpx.MockTransport(handler), **kw),
    )










def test_two_sessions_in_one_checkout_keep_their_own_bot(monkeypatch):
    """RT-6.10: keyed on the project alone, the second session's file replaced the
    first one's, and the first agent's hooks ran as the second bot."""
    other = SessionInfo(url=INFO.url, name="proj-zz99", username="agent-proj-zz99",
                        user_id="uid2", bot_token="tok-other")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-one")
    first = session_file.write(INFO, "agents", "agents")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-two")
    second = session_file.write(other, "agents", "agents")
    assert first != second and first.exists() and second.exists()
    for sid, path in (("sess-one", _endpoint(first)), ("sess-two", _endpoint(second))):
        r = _bash(FIND, CB_MM_BOT_TOKEN="", CLAUDE_CODE_SESSION_ID=sid)
        assert r.stdout.strip() == f"{path}[]", r.stderr
    session_file.remove()  # sess-two ends; sess-one keeps its file
    assert first.exists() and not second.exists()


def test_hook_with_session_id_ignores_a_project_keyed_file():
    """RT-6.10: a project-keyed file may belong to another session."""
    session_file.write(INFO, "agents", "agents")  # no session id: project key
    r = _bash(FIND, CB_MM_BOT_TOKEN="", CLAUDE_CODE_SESSION_ID="sess-new")
    assert r.stdout.strip() == "[]"


def test_hook_takes_the_session_id_from_its_input(monkeypatch):
    """RT-6.10: without CLAUDE_CODE_SESSION_ID in the environment the hook payload's
    session_id keys the lookup."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-one")
    path = _endpoint(session_file.write(INFO, "agents", "agents"))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    r = subprocess.run(
        ["bash", "-c", f'source "{REPO}/cli/choirbus-lib.sh"; cb_read_hook_input; cb_bus_file'],
        input='{"session_id": "sess-one"}', capture_output=True, text=True,
        env={**os.environ, "CB_MM_BOT_TOKEN": ""}, cwd=REPO,
    )
    assert r.stdout.strip() == str(path), r.stderr












# --- a harness restarts the server, no session id (RT-6.10 step 7) -----------













def _other_session(name, *, pid, age_sec, extra=""):
    d = session_file.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"mcp-sid-{name}.env"
    p.write_text(f"MM_REG_BOT_NAME={name}\nMM_BOT_TOKEN=tok-{name}\nMM_SESSION_PID={pid}\n{extra}")
    t = time.time() - age_sec
    os.utime(p, (t, t))
    return p






# --- any registrar prefix (arc42 §7.1) ---------------------------------------

def test_agent_prefix_is_learned_from_the_registration():
    """MM_AGENT_PREFIX wins; else the username minus the registered name; else agent-."""
    ap = session_file.agent_prefix
    assert ap({}) == "agent-"
    assert ap({"CB_MM_BOT_USERNAME": "bot-mac-1", "MM_REG_BOT_NAME": "mac-1"}) == "bot-"
    assert ap({"CB_MM_BOT_USERNAME": "bot-mac-1", "MM_REG_BOT_NAME": "other"}) == "agent-"
    assert ap({"CB_MM_BOT_USERNAME": "mac-1", "MM_REG_BOT_NAME": "mac-1"}) == "agent-"
    assert ap({"MM_AGENT_PREFIX": "ai-", "CB_MM_BOT_USERNAME": "bot-mac-1",
               "MM_REG_BOT_NAME": "mac-1"}) == "ai-"


def test_agent_prefix_reads_the_environment(monkeypatch):
    monkeypatch.setenv("CB_MM_BOT_USERNAME", "bot-mac-1")
    monkeypatch.setenv("MM_REG_BOT_NAME", "mac-1")
    assert session_file.agent_prefix() == "bot-"
    monkeypatch.setenv("MM_AGENT_PREFIX", "ai-")
    assert session_file.agent_prefix() == "ai-"










