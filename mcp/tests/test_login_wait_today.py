"""What a person and an agent are told TODAY while a login approval is open, expired or was
granted elsewhere (#1310): `/choirbus:join`'s lines (cli/choirbus-login.sh on the hook API's
login state) and `bus_info`. These pin today's behaviour; the design for #1310 changes them.
Fake Keycloak (`test_login.Script`) and in-memory stores only."""

import asyncio
import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from test_bus_info import _NoBotClient
from test_login import ISSUER, Script, mk, stored

from choirbus import compose, hookapi, identity, keystore, login, server

SCRIPT = Path(__file__).resolve().parents[2] / "cli" / "choirbus-login.sh"
ENTRY = keystore.refresh_entry(ISSUER, "agent-bus", "alice")
MARK = keystore.approval_entry(ISSUER, "agent-bus", "alice")
# What is shown of the lock error: the entry's name redacted, cut at login.MAX_CAUSE_CHARS.
LOCK_SHOWN = ("the last login failed: LoginError: the store's lock for [redacted] is held by another "
              "process of this user after 0.05 s (an approval waiting fo")
# bus_info's own `reason` while off the bus, whatever the login does: its `login` field says more.
OFF_BUS = server.LOGIN_WAIT_REASON


class _Quiet:
    async def start(self):
        pass

    async def waiting(self, grant):
        return None

    async def settled(self, outcome):
        pass

    async def refused(self):
        pass


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(login, "LOCK_POLL_SEC", 0.01)
    monkeypatch.setattr(login, "APPROVAL_MARK_READ_SEC", 0.0)
    monkeypatch.setattr(login, "LOCK_WAIT_SEC", 0.05)
    identity.reset()
    monkeypatch.setattr(server, "_client", _NoBotClient())
    monkeypatch.setattr(compose, "all_channels_listed", lambda client, environ=None: True)


class Clock:
    offset = 0.0

    def now(self):
        return time.monotonic() + self.offset

    def wall(self):
        return time.time() + self.offset


def _session(store, script, clock, gate=None):
    """One agent's login on the shared store; with `gate` its approval polls only once it is set."""
    sleep = (lambda s: gate.wait()) if gate else (lambda s: asyncio.sleep(0))
    return login.Login(login.Settings(ISSUER, "agent-bus"), store=store, human=lambda: "alice",
                       http=httpx.AsyncClient(transport=httpx.MockTransport(script)),
                       notifier=_Quiet(), sleep=sleep, now=clock.now, wall=clock.wall)


async def _until(cond):
    for _ in range(500):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


def _script_lines(answer, tmp_path):
    class Stub(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            raw = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "XDG_STATE_HOME": str(tmp_path),
           "CB_BUS_ENDPOINT": f"http://127.0.0.1:{srv.server_port}", "CB_BUS_KEY": "k" * 32}
    try:
        return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True,
                              timeout=30).stdout
    finally:
        srv.shutdown()


async def _told(monkeypatch, tmp_path, lg):
    """(/choirbus:join's lines, bus_info) of the session whose login is `lg`."""
    monkeypatch.setattr(login, "current", lambda: lg)
    status, state = await hookapi.login_state(None, {}, {})
    assert status == 200
    lines = await asyncio.to_thread(_script_lines, state, tmp_path)
    info = await server.bus_info_dict()
    keep = {k: info[k] for k in ("reason", "login")}
    print(f"\n--- /choirbus:join\n{lines}--- bus_info\n{json.dumps(keep)}\n--- terminal line\n{hookapi.login_line()}")
    return lines, keep


async def test_a_the_approval_waits_in_another_session(monkeypatch, tmp_path):
    store, script, clock, gate = keystore.Ephemeral(), Script(device_errors=()), Clock(), asyncio.Event()
    first, second = _session(store, script, clock, gate), _session(store, script, clock)
    a = asyncio.create_task(first.access_token())
    await _until(lambda: store.load(MARK) is not None)
    b = asyncio.create_task(second.access_token())
    await _until(lambda: second.state().by == "other")
    lines, info = await _told(monkeypatch, tmp_path, second)
    assert "Approve at: another agent's session on this machine (its window shows the link and the code)" in lines
    assert "Code:" not in lines and "link" not in info["login"]
    assert info["login"]["reason"] == login._WAITING["other"]
    assert info["reason"] == OFF_BUS
    gate.set()
    await a
    await b


async def test_a_holder_that_writes_no_mark_leaves_the_lock_error(monkeypatch, tmp_path):
    """A 0.130.0 server holds the lock through its approval and writes no mark."""
    store, script, clock = keystore.Ephemeral(), Script(), Clock()
    held = store.try_lock(ENTRY)
    lg = _session(store, script, clock)
    with pytest.raises(login.LoginError):
        await lg.access_token()
    lines, info = await _told(monkeypatch, tmp_path, lg)
    assert f"Reason: {LOCK_SHOWN}\n" in lines
    assert info["reason"] == OFF_BUS and info["login"]["reason"] == LOCK_SHOWN
    store.unlock(held)


async def test_b_the_approval_just_expired_and_the_next_retry_asks_again(monkeypatch, tmp_path):
    store, clock, gate = keystore.Ephemeral(), Clock(), asyncio.Event()
    script = Script(device_errors=("expired_token", "expired_token"))
    first, second = _session(store, script, clock, gate), _session(store, script, clock)
    a = asyncio.create_task(first.access_token())
    await _until(lambda: store.load(MARK) is not None)
    b = asyncio.create_task(second.access_token())
    await _until(lambda: second.state().by == "other")
    gate.set()
    with pytest.raises(login.ApprovalExpired):
        await a
    with pytest.raises(login.CoolingDown):
        await b
    for lg in (first, second):
        lines, info = await _told(monkeypatch, tmp_path, lg)
        assert "Login state: cooling" in lines and "the last approval expired; a new one can start in" in lines
        assert info["reason"] == OFF_BUS and info["login"]["reason"].startswith("the last approval expired;")
    clock.offset = login.COOLDOWN_SEC + 1
    # the follower never saw an error of its own: after the cooldown it says "under way"
    lines, info = await _told(monkeypatch, tmp_path, second)
    assert "Login state: starting" in lines and "the NATS login is under way" in lines
    # the bus's reconnect calls access_token again: a new approval, with nobody asking for it
    with pytest.raises(login.ApprovalExpired):
        await second.access_token()
    assert script.device_requests == 2


async def test_c_granted_elsewhere_after_a_long_time(monkeypatch, tmp_path):
    """The follower gave up; another session fetches the token later. It keeps the old text
    until its next token request, which then needs no approval."""
    store, script, clock = keystore.Ephemeral(), Script(), Clock()
    held = store.try_lock(ENTRY)
    lg = _session(store, script, clock)
    with pytest.raises(login.LoginError):
        await lg.access_token()
    store.unlock(held)
    clock.offset = 3600.0
    other = mk(store, transport=httpx.MockTransport(script), notifier=_Quiet())
    await other.access_token()
    assert stored(store) and script.device_requests == 1
    lines, info = await _told(monkeypatch, tmp_path, lg)
    assert LOCK_SHOWN in lines and info["login"]["reason"] == LOCK_SHOWN
    await lg.access_token()
    assert script.device_requests == 1 and lg.state().state == "token"
