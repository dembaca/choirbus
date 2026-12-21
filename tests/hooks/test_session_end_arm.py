"""RT-6.60 step 2: the SessionEnd hook arms this session's server for one rebind, under the old
session id it still finds the server by, and only when Claude Code ends the conversation for
`/clear` or `/resume`; any other end arms nothing, and the hook never fails."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from conftest import ROOT

HOOK = ROOT / "hooks" / "session-end-arm.sh"
SID = "11111111-1111-4111-8111-111111111111"


@pytest.fixture
def server() -> Iterator[tuple[str, list[tuple[str, str, str]]]]:
    seen: list[tuple[str, str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            seen.append((self.command, self.path, self.headers.get("Authorization", "")))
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
    assert seen == [("POST", "/v1/rebind/arm", "Bearer the-key")]


@pytest.mark.parametrize("reason", ["prompt_input_exit", "logout", "other", ""])
def test_any_other_end_arms_nothing(tmp_path: Path, server, reason: str):
    endpoint, seen = server
    r = _run(tmp_path, endpoint, {"hook_event_name": "SessionEnd", "reason": reason})
    assert r.returncode == 0 and r.stdout == ""
    assert seen == []


def test_no_server_fails_open(tmp_path: Path):
    r = _run(tmp_path, "http://127.0.0.1:9", {"hook_event_name": "SessionEnd", "reason": "clear"})
    assert r.returncode == 0 and r.stdout == ""
