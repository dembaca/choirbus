"""What a person and an agent are told while a login approval waits elsewhere, expired or was
granted elsewhere (#1310, RT-6.34 step 10): `/choirbus:join`'s lines (cli/choirbus-login.sh on the
hook API's login state), `bus_info` and the terminal line. Fake Keycloak (`test_login.Script`) and
in-memory stores only."""

import asyncio
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import httpx
import pytest
from test_bus_info import _NoBotClient
from test_join_dialog import CodeScript
from test_join_dialog import mk as dialog_mk
from test_login import ISSUER, Script, _login_env, put, stored

from choirbus import compose, hookapi, identity, keystore, login, loginwait, pendingpost, server

SCRIPT = Path(__file__).resolve().parents[2] / "cli" / "choirbus-login.sh"
ENTRY = keystore.refresh_entry(ISSUER, "agent-bus", "alice")
MARK = keystore.approval_entry(ISSUER, "agent-bus", "alice")
WHO = keystore.who_entry(ISSUER, "agent-bus", "alice")
TRIES = keystore.tries_entry(ISSUER, "agent-bus", "alice")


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
    monkeypatch.setattr(login, "ROTATE_LOCK_WAIT_SEC", 0.05)
    identity.reset()
    monkeypatch.setattr(server, "_client", _NoBotClient())
    monkeypatch.setattr(compose, "all_channels_listed", lambda client, environ=None: True)


class Clock:
    offset = 0.0

    def now(self):
        return time.monotonic() + self.offset

    def wall(self):
        return time.time() + self.offset


@dataclass
class _How:
    """With `gate` the approval polls only once it is set."""
    gate: asyncio.Event | None = None
    notifier: _Quiet | pendingpost.Announced | None = None
    nkey_store: str = "ephemeral"


def _session(store, script, clock=None, how=None):
    """One agent's login on the shared store."""
    clock, how = clock or Clock(), how or _How()
    sleep = (lambda s: how.gate.wait()) if how.gate else (lambda s: asyncio.sleep(0))
    return login.Login(login.Settings(ISSUER, "agent-bus", how.nkey_store), store=store, human=lambda: "alice",
                       http=httpx.AsyncClient(transport=httpx.MockTransport(script)),
                       notifier=how.notifier or _Quiet(), sleep=sleep, now=clock.now, wall=clock.wall)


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
    """(/choirbus:join's lines, bus_info, the terminal line) of the session whose login is `lg`."""
    monkeypatch.setattr(login, "current", lambda: lg)
    status, state = await hookapi.login_state(None, {}, {})
    assert status == 200
    lines = await asyncio.to_thread(_script_lines, state, tmp_path)
    info = await server.bus_info_dict()
    return lines, {k: info[k] for k in ("reason", "login")}, hookapi.login_line()


async def _waiting_pair(store, script, notifier=None):
    """One session's approval waits, a second follows it; (first, second, gate, their tasks)."""
    gate = asyncio.Event()
    first = _session(store, script, how=_How(gate, notifier))
    second = _session(store, script)
    a = asyncio.create_task(first.access_token())
    await _until(lambda: store.load(MARK) is not None)
    b = asyncio.create_task(second.access_token())
    await _until(lambda: second.state().by == "other")
    return first, second, gate, (a, b)


async def test_the_approval_waits_in_another_session(monkeypatch, tmp_path):
    """The holder's project, harness and end; never its link or code."""
    monkeypatch.setenv("CB_AGENT_PROJECT", "bus")
    monkeypatch.setenv("CLAUDECODE", "1")
    store, script = keystore.Ephemeral(), Script(device_errors=())
    _, second, gate, tasks = await _waiting_pair(store, script)
    who = json.loads(store.load(WHO))
    assert sorted(who) == ["harness", "listed", "project", "until"]
    assert who["until"] == float(store.load(MARK))  # the mark stays a bare float
    at = time.strftime("%H:%M", time.localtime(who["until"]))
    text = (f"Login approval waiting in another session (bus, {who['harness']}) until {at}. Approve it "
            "with the code that session shows; this agent then logs in by itself.")
    lines, info, terminal = await _told(monkeypatch, tmp_path, second)
    assert info["login"]["reason"] == text and info["reason"] == text
    assert f"Reason: {text}\n" in lines and terminal == f"Bus login: {text}"
    assert "ABCD-EFGH" not in lines + json.dumps(info) + terminal + store.load(WHO)
    second.shown()
    assert hookapi.login_line() == ""
    gate.set()
    await asyncio.gather(*tasks)
    assert store.load(WHO) is None and store.load(MARK) is None


@pytest.mark.parametrize("status,listed", [(200, True), (404, False), (500, False)])
async def test_the_console_row_is_named_only_once_the_console_accepted_it(monkeypatch, status, listed):
    async def post(url, payload):
        return status, {"id": "a" * 32, "renew_sec": 120}, 0.0

    pendingpost._no_route.clear()
    monkeypatch.setattr(pendingpost, "create_body", lambda env: ("https://console.example", {"v": 1}))
    store, script = keystore.Ephemeral(), Script(device_errors=())
    notifier = pendingpost.Announced(_Quiet(), {}, post)
    _, second, gate, tasks = await _waiting_pair(store, script, notifier)
    await asyncio.sleep(0.05)
    await _until(lambda: ('Listed in the console under "Waiting to join".' in _refreshed(second)) is listed)
    gate.set()
    await asyncio.gather(*tasks)
    assert store.load(WHO) is None
    pendingpost._no_route.clear()


def _refreshed(lg):
    lg._follow_mark("alice")
    return lg.state().note


@pytest.mark.parametrize("raw", [None, "not json", "[]", '{"until": 1.0, "project": "x", "harness": "pi"}'])
async def test_without_a_matching_who_the_general_text_is_shown(raw):
    """A 0.131.0 holder writes the mark only; a `who_` of another approval is not trusted."""
    store = keystore.Ephemeral()
    store.try_lock(ENTRY)
    store.save(MARK, f"{time.time() + 300}")
    if raw:
        store.save(WHO, raw)
    lg = _session(store, Script())
    lg._follow_mark("alice")
    assert lg.state().note == loginwait.HELD_TEXT


async def test_who_is_only_text_from_a_file():
    store = keystore.Ephemeral()
    until = time.time() + 1e9
    store.save(WHO, json.dumps({"until": until, "project": "a\x1b[2J\n" + "p" * 200,
                                "harness": "evil", "listed": "yes"}))
    who = loginwait.load_who(store, WHO, until, 5000.0)
    assert who == loginwait.Who(5000.0, ("a[2J" + "p" * 200)[:64], "other", False)


async def test_an_old_holder_without_a_mark(monkeypatch, tmp_path):
    """A 0.130.0 server holds the lock through its approval and writes no mark."""
    store = keystore.Ephemeral()
    held = store.try_lock(ENTRY)
    lg = _session(store, Script())
    with pytest.raises(login.LoginError):
        await lg.access_token()
    lines, info, terminal = await _told(monkeypatch, tmp_path, lg)
    assert f"Reason: {loginwait.HELD_TEXT}\n" in lines and terminal == f"Bus login: {loginwait.HELD_TEXT}"
    assert info["reason"] == info["login"]["reason"] == loginwait.HELD_TEXT
    assert "lock" not in loginwait.HELD_TEXT and "lock" not in info["reason"]
    store.unlock(held)


async def _expire(lg, clock):
    clock.offset += login.COOLDOWN_SEC + 1
    with pytest.raises(login.ApprovalExpired):
        await lg.access_token()


async def test_after_three_expired_approvals_only_join_asks(monkeypatch, tmp_path):
    store, script, clock = keystore.Ephemeral(), Script(device_errors=("expired_token",) * 4), Clock()
    first = _session(store, script, clock)
    for n in (1, 2, 3):
        await _expire(first, clock)
        assert store.load(TRIES) == str(n)
    assert first.state().note.endswith(f"/choirbus:join requests one in {login.COOLDOWN_SEC} s.")
    assert first.notice() == loginwait.CAPPED_TEXT  # during the cooldown too, without its seconds
    first.shown()
    clock.offset += 2
    assert first.notice() == ""
    clock.offset += 10 * 86400  # no time reset
    other = _session(store, script, clock)
    with pytest.raises(login.ApprovalCapped):
        await other.access_token()
    assert script.device_requests == 3 and other.state().note == loginwait.CAPPED_TEXT
    assert hookapi._other_text(other.notice()) == f"Bus login: {loginwait.CAPPED_TEXT}"
    # /choirbus:join asks; that one expires too and it stays so
    lines, info, _ = await _told(monkeypatch, tmp_path, other)
    await _until(lambda: not other._busy)
    assert script.device_requests == 4 and store.load(TRIES) == "4"
    clock.offset += login.COOLDOWN_SEC + 1
    with pytest.raises(login.ApprovalCapped):
        await first.access_token()
    assert script.device_requests == 4
    # `join again` asks too, and a login that works resets the count
    assert first.again() == ""
    await _until(lambda: not first._busy)
    assert first.state().state == "token" and store.load(TRIES) is None and first.state().note == ""


async def test_a_join_that_never_reached_the_cap_check_asks_for_nothing_later(monkeypatch):
    """The person's request is spent by its own attempt: none starts by itself afterwards."""
    store, script = keystore.Ephemeral(), Script()
    store.save(TRIES, "3")
    held = store.try_lock(ENTRY)
    lg = _session(store, script)
    assert await lg.ask_if_capped() == ""
    await _until(lambda: not lg._busy)
    store.unlock(held)
    with pytest.raises(login.ApprovalCapped):
        await lg.access_token()
    assert script.device_requests == 0


async def test_a_refusal_does_not_count():
    store, script = keystore.Ephemeral(), Script(device_errors=("access_denied",))
    with pytest.raises(login.ApprovalDenied):
        await _session(store, script).access_token()
    assert store.load(TRIES) is None


async def test_under_way_is_not_said_when_nothing_runs():
    """The follower saw no error of its own: after the cooldown nothing runs."""
    store, clock = keystore.Ephemeral(), Clock()
    store.save(keystore.cooldown_entry(ISSUER, "agent-bus", "alice"), f"{time.time() + 30} expired")
    lg = _session(store, Script(), clock)
    with pytest.raises(login.CoolingDown):
        await lg.access_token()
    clock.offset = 31.0
    out = login.describe(lg.state())
    assert out == {"state": "error", "reason": loginwait.IDLE_TEXT} and lg.notice() == ""


async def test_a_waiting_session_takes_a_login_another_one_fetched(monkeypatch):
    """Only the store is read until a login is there: no request to Keycloak, no approval."""
    asked = []
    store, script = keystore.Ephemeral(), Script()

    def keycloak(request):
        asked.append(request.url.path)
        return script(request)

    held = store.try_lock(ENTRY)
    lg = _session(store, keycloak)
    with pytest.raises(login.LoginError):
        await lg.access_token()
    store.unlock(held)
    await lg.pick_up()
    assert asked == [] and lg.state().state == "error"
    put(store, "refresh-secret-0")
    monkeypatch.setattr(login, "STORE_READ_SEC", 0.01)
    lg.watch()
    await _until(lambda: lg.state().state == "token")
    lg.cancel()
    assert script.refreshed == ["refresh-secret-0"] and script.device_requests == 0


async def test_a_refused_stored_token_starts_no_approval_from_the_watch():
    store, script = keystore.Ephemeral(), Script()
    script.invalid_grant = True
    put(store, "refresh-secret-0")
    lg = _session(store, script)
    await lg.pick_up()
    assert script.device_requests == 0 and stored(store) is None


@pytest.mark.parametrize("refused", [False, True])
async def test_a_waiting_approval_ends_when_a_login_appears_in_the_store(refused):
    store, clock = keystore.Ephemeral(), Clock()
    script = Script(device_errors=("authorization_pending",) * 10_000)
    script.invalid_grant = refused
    note: list[str] = []

    class Note(_Quiet):
        async def settled(self, outcome):
            note.append(outcome)

    lg = _session(store, script, clock, _How(notifier=Note()))
    task = asyncio.create_task(lg.access_token())
    await _until(lambda: lg.pending() is not None)
    put(store, "refresh-secret-0")
    await asyncio.sleep(0.05)
    assert not task.done() and script.refreshed == []  # read once a minute, not at every poll
    clock.offset = login.STORE_READ_SEC + 1
    if refused:
        await _until(lambda: stored(store) is None)
        assert not task.done()
        task.cancel()
        return
    await asyncio.wait_for(task, 2)
    assert note == ["approved"] and script.refreshed == ["refresh-secret-0"]
    assert stored(store) == "refresh-secret-1" and store.load(MARK) is None


async def test_rotate_takes_turns_with_a_sign_in_stored_without_the_lock(monkeypatch):
    """#1365: the dialog's sign-in stored without the entry's lock and a rotate's removals take
    turns (`Login._storing`): without it the sign-in is stored after the removal and stays."""
    monkeypatch.setattr(login, "DIALOG_LOCK_WAIT_SEC", 0.05)
    saving, go = threading.Event(), threading.Event()

    class Slow(keystore.Ephemeral):
        def save(self, name, value):
            if name == ENTRY:
                saving.set()
                go.wait(5)
            super().save(name, value)

    store = Slow()
    lg = dialog_mk(CodeScript(), store)
    lg.settings = login.Settings(ISSUER, "agent-bus", "host")
    held = store.try_lock(ENTRY)  # a silent holder
    signin = asyncio.create_task(lg.take_code("c", "http://127.0.0.1:5/callback", "v"))
    await asyncio.to_thread(saving.wait, 5)
    store.unlock(held)
    rotate = asyncio.create_task(lg.rotate())
    await asyncio.sleep(0.2)
    assert not rotate.done()
    go.set()
    await signin
    assert await rotate == login.ROTATED
    assert stored(store) is None


async def _capped_session_that_rotates(store, script, clock):
    lg = _session(store, script, clock, _How(nkey_store="host"))
    for _ in range(3):
        await _expire(lg, clock)
    assert await lg.rotate() == login.ROTATED
    return lg


async def test_the_session_that_rotated_says_how_to_get_back(monkeypatch, tmp_path):
    """After a rotate this session starts no approval: it says to restart or reconnect, never
    that /choirbus:join requests one, and the rotate clears the expired count."""
    store, script, clock = keystore.Ephemeral(), Script(device_errors=("expired_token",) * 3), Clock()
    lg = await _capped_session_that_rotates(store, script, clock)
    assert store.load(TRIES) is None
    lines, info, _ = await _told(monkeypatch, tmp_path, lg)
    assert info["login"]["reason"] == info["reason"] == login.ROTATED_RESTART
    assert f"Reason: {login.ROTATED_RESTART}\n" in lines
    with pytest.raises(login.LoginError):
        await lg.access_token()
    _, info, _ = await _told(monkeypatch, tmp_path, lg)
    assert info["login"]["reason"] == login.ROTATED_RESTART and script.device_requests == 3


async def test_a_rotated_session_is_not_capped_by_another_sessions_expiries(monkeypatch, tmp_path):
    store, script = keystore.Ephemeral(), Script()
    lg = _session(store, script, how=_How(nkey_store="host"))
    await lg.rotate()
    with pytest.raises(login.LoginError):
        await lg.access_token()
    store.save(TRIES, "3")
    _, info, _ = await _told(monkeypatch, tmp_path, lg)
    assert info["login"]["reason"] == login.ROTATED_RESTART and script.device_requests == 0


async def test_a_broken_count_does_not_lock_the_login(tmp_path):
    store, script = keystore.HostFile(tmp_path / "login"), Script()
    store.save(TRIES, "1")
    (tmp_path / "login" / TRIES).write_bytes(b"\xff\xfe")
    await _session(store, script).access_token()
    assert script.device_requests == 1 and store.load(TRIES) is None


async def test_the_watch_refreshes_nothing_while_another_holds_the_lock():
    """#427: two processes refreshing one token would drop the other's."""
    store, script = keystore.Ephemeral(), Script()
    put(store, "refresh-secret-0")
    store.try_lock(ENTRY)
    lg = _session(store, script)
    with pytest.raises(login.HeldElsewhere):
        await lg.pick_up()
    assert script.refreshed == []


async def test_start_starts_the_look_into_the_store(monkeypatch, tmp_path):
    looked = asyncio.Event()

    async def pick_up(self):
        looked.set()

    _login_env(monkeypatch, tmp_path)
    monkeypatch.setattr(login, "STORE_READ_SEC", 0.01)
    monkeypatch.setattr(login.Login, "pick_up", pick_up)
    try:
        login.start(lambda: asyncio.sleep(0, None))
        await asyncio.wait_for(looked.wait(), 2)
    finally:
        login.stop()


async def test_an_approval_by_the_wrong_person_does_not_count_as_expired():
    store, script = keystore.Ephemeral(), Script(user="mallory", device_errors=())
    with pytest.raises(login.WrongHuman):
        await _session(store, script).access_token()
    assert store.load(TRIES) is None


async def test_a_console_answer_as_the_approval_ends_leaves_no_who():
    """The row is accepted while the approval settles: the write lands after the removal."""
    writing, go = threading.Event(), threading.Event()

    class Slow(keystore.Ephemeral):
        def save(self, name, value):
            if name == WHO and '"listed": true' in value:
                writing.set()
                go.wait(5)
            super().save(name, value)

    class Listing(_Quiet):
        task = None

        def on_listed(self, listed):
            self.listed = listed

        async def waiting(self, grant):
            self.task = asyncio.create_task(self.listed())
            await asyncio.to_thread(writing.wait, 5)

        async def settled(self, outcome):
            self.task.cancel()  # as pendingpost.Announced ends its announcement

    store = Slow()
    await _session(store, Script(device_errors=()), how=_How(notifier=Listing())).access_token()
    go.set()
    await _until(lambda: writing.is_set() and store.load(WHO) is None)
    await asyncio.sleep(0.1)
    assert store.load(WHO) is None


async def test_a_holder_left_without_its_mark_is_removed_too():
    store, script = keystore.Ephemeral(), Script()
    put(store, "refresh-secret-0")
    store.save(WHO, "{}")
    await _session(store, script).access_token()
    assert store.load(WHO) is None


async def test_after_a_cooling_refusal_no_token_is_claimed():
    store, script, clock = keystore.Ephemeral(), Script(), Clock()
    lg = _session(store, script, clock)
    await lg.access_token()
    script.invalid_grant = True
    clock.offset = 3600.0
    store.save(keystore.cooldown_entry(ISSUER, "agent-bus", "alice"), f"{clock.wall() + 30} expired")
    with pytest.raises(login.CoolingDown):
        await lg.access_token()
    clock.offset = 7200.0
    assert lg.state().state != "token"


async def test_the_count_goes_even_when_the_cooldown_cannot_be_removed():
    class Stuck(keystore.Ephemeral):
        def delete(self, name):
            if name.startswith("cool_"):
                raise OSError("stuck")
            super().delete(name)

    store = Stuck()
    store.save(TRIES, "2")
    await _session(store, Script()).access_token()
    assert store.load(TRIES) is None


def test_no_empty_parentheses_for_an_unknown_holder():
    text = loginwait.waiting_text(loginwait.Who(time.time() + 60, "", "other"))
    assert text.startswith("Login approval waiting in another session until ")
    assert "(bus, other)" in loginwait.waiting_text(loginwait.Who(time.time() + 60, "bus", "other"))
