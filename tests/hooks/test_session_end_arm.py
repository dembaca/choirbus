"""RT-6.60 step 2: the SessionEnd hook arms this session's server for one rebind, under the old
session id it still finds the server by, and only when Claude Code ends the conversation for
`/clear` or `/resume`; any other end arms nothing, and the hook never fails."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from hook_rig import ROOT

from choirbus import hookapi, rebind, session_file, statusfile
from choirbus import server as choirbus_server

HOOK = ROOT / "hooks" / "session-end-arm.sh"
SID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def server() -> Iterator[tuple[str, list[tuple[str, str, str, str]]]]:
    seen: list[tuple[str, str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            sent = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            seen.append((self.command, self.path, self.headers.get("Authorization", ""), sent))
            body = b'{"armed": 30.0}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", seen
    finally:
        srv.shutdown()


def _run(tmp_path: Path, endpoint: str, payload: dict[str, str]) -> subprocess.CompletedProcess[str]:
    state = tmp_path / "s" / "choirbus"
    state.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(SID.encode()).hexdigest()[:16]
    (state / f"endpoint-sid-{key}.env").write_text(
        f"CB_BUS_ENDPOINT={endpoint}\nCB_BUS_KEY=the-key\nCB_BUS_PID={os.getpid()}\n")
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s")}
    return subprocess.run(["bash", str(HOOK)], input=json.dumps({"session_id": SID, **payload}),
                          env=env, capture_output=True, text=True, timeout=30)


@pytest.mark.parametrize("reason", ["clear", "resume"])
def test_clear_and_resume_arm_the_server_under_the_old_id(tmp_path: Path, server, reason: str):
    endpoint, seen = server
    r = _run(tmp_path, endpoint, {"hook_event_name": "SessionEnd", "reason": reason})
    assert r.returncode == 0 and r.stdout == ""
    assert [c[:3] for c in seen] == [("POST", "/v1/rebind/arm", "Bearer the-key")]
    assert json.loads(seen[0][3]) == {"reason": reason}  # a resume arms until the next prompt (#1422)


@pytest.mark.parametrize("reason", ["prompt_input_exit", "logout", "other", ""])
def test_any_other_end_arms_nothing(tmp_path: Path, server, reason: str):
    endpoint, seen = server
    r = _run(tmp_path, endpoint, {"hook_event_name": "SessionEnd", "reason": reason})
    assert r.returncode == 0 and r.stdout == ""
    assert seen == []


def test_no_server_fails_open(tmp_path: Path):
    r = _run(tmp_path, "http://127.0.0.1:9", {"hook_event_name": "SessionEnd", "reason": "clear"})
    assert r.returncode == 0 and r.stdout == ""


# --- RT-6.60 step 3: the prompt hook waits briefly for the move after --continue -----------

LIB = ROOT / "cli" / "choirbus-lib.sh"
OTHER = "33333333-3333-4333-8333-333333333333"


def _wait(tmp_path: Path, *, moved: bool, appear_after: float | None) -> tuple[int, float]:
    """cb_wait_rebind in a workspace; `moved`: a live Claude Code server of this workspace under
    another id; `appear_after`: the own endpoint file shows up that many seconds later."""
    state = tmp_path / "s" / "choirbus"
    state.mkdir(parents=True, exist_ok=True)
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    wskey = hashlib.sha1(str(ws.resolve()).encode()).hexdigest()[:16]
    if moved:
        other = hashlib.sha1(OTHER.encode()).hexdigest()[:16]
        (state / f"endpoint-sid-{other}.env").write_text(
            f"CB_BUS_ENDPOINT=http://127.0.0.1:9\nCB_BUS_KEY=k\nCB_BUS_PID={os.getpid()}\n"
            f"CB_TIE=claude:{other}\nCB_WORKSPACE_KEY={wskey}\n")
    own = state / f"endpoint-sid-{hashlib.sha1(SID.encode()).hexdigest()[:16]}.env"
    later = (f"(sleep {appear_after}; printf 'CB_BUS_ENDPOINT=x\\n' > '{own}') & "
             if appear_after is not None else "")
    script = f'source "$1"; {later}cb_wait_rebind; echo "rc=$?"'
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s"),
           "CLAUDE_CODE_SESSION_ID": SID, "CLAUDE_PROJECT_DIR": str(ws)}
    start = time.monotonic()
    r = subprocess.run(["bash", "-c", script, "_", str(LIB)], env=env, capture_output=True, text=True,
                       timeout=30, cwd=ws)
    took = time.monotonic() - start
    return int(r.stdout.strip().removeprefix("rc=")), took


def test_no_server_in_the_workspace_waits_not_at_all(tmp_path: Path):
    rc, took = _wait(tmp_path, moved=False, appear_after=None)
    assert rc == 1 and took < 0.45


def test_the_move_to_this_id_is_waited_for(tmp_path: Path):
    rc, took = _wait(tmp_path, moved=True, appear_after=0.25)
    assert rc == 0 and took < 1.5


def test_a_server_that_does_not_move_is_waited_for_briefly(tmp_path: Path):
    rc, took = _wait(tmp_path, moved=True, appear_after=None)
    assert rc == 1 and 0.5 <= took < 2.0


# --- RT-6.60: from an in-session /resume to the first prompt, with the real server and hooks ----

RESUMED = "22222222-2222-4222-8222-222222222222"


def _hook(script: str, payload: dict[str, object], tmp_path: Path) -> tuple[int, str, str]:
    """One hook script as Claude Code runs it after the switch: the session id of `payload` in the
    environment too. A thread's work, so the server's loop keeps running beside it."""
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s"),
           "CLAUDE_CODE_SESSION_ID": str(payload["session_id"]), "CLAUDE_PROJECT_DIR": str(tmp_path / "ws")}
    r = subprocess.run(["bash", str(ROOT / script)], input=json.dumps(payload), env=env,
                       capture_output=True, text=True, timeout=30, cwd=tmp_path / "ws")
    return r.returncode, r.stdout, r.stderr


@pytest.fixture
def real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The server's hook API under SID with its endpoint file, off the bus; `run(steps)` runs an
    async function beside it."""
    (tmp_path / "ws").mkdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "s"))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "ws"))
    monkeypatch.setattr(session_file, "_nonce_fds", {})
    monkeypatch.setattr(choirbus_server, "_client_kind", rebind.CLAUDE_CODE)
    monkeypatch.setattr(choirbus_server, "_status_file", statusfile.StatusFile())

    async def no_client() -> None:
        return None

    monkeypatch.setattr(choirbus_server, "_bus_client", no_client)
    rebind.reset()

    def run(steps: Callable[[], Awaitable[None]]) -> None:
        async def main() -> None:
            api = hookapi.HookAPI(no_client)
            await api.start()
            monkeypatch.setattr(choirbus_server, "_hook_api", api)
            try:
                await steps()
            finally:
                await api.close()
        asyncio.run(main())

    yield run
    rebind.reset()


def _endpoint(tmp_path: Path, sid: str) -> Path:
    return tmp_path / "s" / "choirbus" / f"endpoint-sid-{hashlib.sha1(sid.encode()).hexdigest()[:16]}.env"


def test_the_first_prompt_after_a_resume_finds_the_server(tmp_path: Path, real):
    """RT-6.60 steps 2 to 4: the SessionEnd hook arms the bound server; the prompt's own hook, run
    beside the call that moves it, waits for the move (cb_wait_rebind) and then reaches it."""
    async def steps() -> None:
        end = {"hook_event_name": "SessionEnd", "session_id": SID, "reason": "resume"}
        assert await asyncio.to_thread(_hook, "hooks/session-end-arm.sh", end, tmp_path) == (0, "", "")
        assert _endpoint(tmp_path, SID).exists()
        script = f'source "{LIB}"; cb_wait_rebind; echo "rc=$?"; cb_bus GET "/v1/login?start=1"; echo "$CB_BUS_STATUS"'
        env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "XDG_STATE_HOME": str(tmp_path / "s"),
               "CLAUDE_CODE_SESSION_ID": RESUMED, "CLAUDE_PROJECT_DIR": str(tmp_path / "ws")}
        waiting = asyncio.create_task(asyncio.to_thread(
            subprocess.run, ["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30,
            cwd=tmp_path / "ws"))
        await asyncio.sleep(0.15)
        assert await choirbus_server.rebind_session(RESUMED, "prompt") == "{}"
        r = await waiting
        assert r.stdout.split()[0] == "rc=0" and r.stdout.split()[1] == "200", (r.stdout, r.stderr)
        assert _endpoint(tmp_path, RESUMED).exists() and not _endpoint(tmp_path, SID).exists()

    real(steps)


@pytest.mark.parametrize(("script", "payload"), [
    ("hooks/stop-inbox-check.sh", {"hook_event_name": "Stop", "stop_hook_active": False,
                                   "background_tasks": []}),
    ("hooks/subagent-stop.sh", {"hook_event_name": "SubagentStop", "background_tasks": []}),
    ("hooks/session-start-link.sh", {"hook_event_name": "SessionStart", "source": "resume"}),
    ("hooks/permission-request.sh", {"hook_event_name": "PermissionRequest", "tool_name": "Bash"}),
    ("hooks/permission-denied.sh", {"hook_event_name": "PermissionDenied", "tool_name": "Bash",
                                    "tool_input": {"command": "x"}, "reason": "no"}),
])
def test_between_a_resume_and_the_first_prompt_the_hooks_stay_quiet(
        tmp_path: Path, real, script: str, payload: dict[str, object]):
    """RT-6.60's error table: the server still has the old id, so a turn that began without a
    prompt ends without the bus: no output, no block, no error, and the arming stays."""
    async def steps() -> None:
        end = {"hook_event_name": "SessionEnd", "session_id": SID, "reason": "resume"}
        await asyncio.to_thread(_hook, "hooks/session-end-arm.sh", end, tmp_path)
        assert await asyncio.to_thread(_hook, script, {"session_id": RESUMED, **payload}, tmp_path) == (0, "", "")
        assert rebind.check(RESUMED, "prompt", rebind.CLAUDE_CODE) == ""

    real(steps)
