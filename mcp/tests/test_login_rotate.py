"""RT-6.34 step 10: a new host key on demand (`/choirbus:join rotate`, `POST /v1/login/rotate`,
`Login.rotate`): the host key's seed and the stored refresh token leave this session's store, the
stored token is revoked, and the running process keeps its login in memory only."""
import asyncio
import contextlib
import os
import threading
import time

import httpx
from collections.abc import Awaitable, Callable
import pytest
from test_login import ISSUER, SEED, Note, Script, mk, put, stored
from test_login_command import api  # noqa: F401, F811 — the hook API fixture

from choirbus import keystore, login, login_notice, natsbus, rotate_nonce, session_file


def _host(store: keystore.KeyStore, transport: httpx.MockTransport | None = None,
          clock: list[float] | None = None) -> login.Login:
    clock = clock if clock is not None else [1000.0]
    http = httpx.AsyncClient(transport=transport) if transport else None
    return login.Login(login.Settings(ISSUER, "agent-bus", "host"), store=store, human=lambda: "alice",
                       http=http, notifier=Note(), now=lambda: clock[0], sleep=lambda s: asyncio.sleep(0))


async def _settled(lg: login.Login) -> None:
    """The rotation's tasks (store work, revocations) run to their end, each logged, never raised."""
    while lg._rotate_tasks:
        await asyncio.gather(*lg._rotate_tasks, return_exceptions=True)
        await asyncio.sleep(0)  # the done callbacks that drop them run next

async def test_rotate_removes_the_host_key_and_the_stored_login_and_keeps_the_live_key(tmp_path, monkeypatch):
    """RT-6.34 step 10: rotate marks this installation's seed rotated (#1266) and removes the
    refresh token from the store and from the earlier store a start would take it over from; the
    shared seed of a release before 0.131.0 stays, in either store, and no start takes it back. The
    running process keeps its key (its NATS name hangs on it), and the next start makes a new one."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv("CORRAL_SANDBOX", raising=False)
    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store)
    live = lg.nkey().public_key
    store.save(lg._entry("alice"), "refresh")
    old = keystore.HostFile(login.session_file.host_state_dir() / "login")
    old.save(lg._entry("alice"), "refresh")
    old.save(keystore.NKEY_SEED, store.load(SEED) or "")  # as a release before 0.131.0 left it
    assert await lg.rotate() == login.ROTATED
    assert store.load(SEED) == keystore.NKEY_ROTATED and store.load(lg._entry("alice")) is None
    assert old.load(lg._entry("alice")) is None
    assert old.load(keystore.NKEY_SEED)  # the shared seed stays for an older host
    assert lg.nkey().public_key == live
    nxt = _host(store)
    nxt._migrate_old("alice")  # the next start moves the earlier store's entries over
    assert store.load(keystore.NKEY_SEED) and nxt.nkey().public_key != live  # never taken over again


async def test_rotate_revokes_the_stored_token_and_the_login_lives_on_in_memory_only(tmp_path, monkeypatch):
    """RT-6.34 step 10: the stored refresh token is read before the delete and revoked; at the
    next NATS renew (natsbus.RENEW_SEC) the process refreshes the token it keeps in memory: no
    second device request, and the store stays empty, the new refresh token too."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, store, clock = Script(), keystore.HostFile(tmp_path / "login"), [1000.0]
    lg = _host(store, httpx.MockTransport(script), clock)
    first = await lg.access_token()
    assert script.device_requests == 1 and stored(store) == "refresh-secret-1"
    assert await lg.rotate() == login.ROTATED_REVOKING
    await _settled(lg)
    assert script.revoked == ["refresh-secret-1"]
    clock[0] += natsbus.RENEW_SEC
    assert await lg.access_token() != first
    assert script.refreshed == ["refresh-secret-1"] and script.device_requests == 1
    assert stored(store) is None and store.load(SEED) == keystore.NKEY_ROTATED
    clock[0] += natsbus.RENEW_SEC
    await lg.access_token()  # the token refreshed in memory is the one refreshed next
    assert script.refreshed == ["refresh-secret-1", "refresh-secret-2"] and stored(store) is None


async def test_after_rotate_an_ended_login_asks_for_a_restart_not_an_approval(tmp_path, monkeypatch):
    """A kept token Keycloak no longer takes (the rotation revoked it) starts no approval: it
    would bind a new login to the old key."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, store, clock = Script(), keystore.HostFile(tmp_path / "login"), [1000.0]
    lg = _host(store, httpx.MockTransport(script), clock)
    await lg.access_token()
    await lg.rotate()
    script.invalid_grant = True
    clock[0] += natsbus.RENEW_SEC
    with pytest.raises(login.LoginError, match="host key was rotated"):
        await lg.access_token()
    assert script.device_requests == 1 and stored(store) is None


async def test_a_failing_revoke_still_rotates(tmp_path, monkeypatch):
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script = Script()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/revoke"):
            raise httpx.ConnectError("down")
        return script(request)

    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store, httpx.MockTransport(handler))
    lg.nkey()
    put(store, "refresh-old")
    assert await lg.rotate() == login.ROTATED_REVOKING
    await _settled(lg)  # logged, never raised
    assert stored(store) is None and store.load(SEED) == keystore.NKEY_ROTATED


async def test_rotate_is_bounded_per_hour(tmp_path, monkeypatch):
    """At most ROTATE_MAX an hour, counted in memory as `again`'s AGAIN_MAX."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    clock = [1000.0]
    lg = _host(keystore.HostFile(tmp_path / "login"), clock=clock)
    for _ in range(login.ROTATE_MAX):
        assert await lg.rotate() == login.ROTATED
    assert await lg.rotate() == login.ROTATE_CAP_REASON
    clock[0] += login.AGAIN_WINDOW_SEC
    assert await lg.rotate() == login.ROTATED


async def test_rotate_with_an_ephemeral_key_says_there_is_none(tmp_path):
    store = keystore.HostFile(tmp_path / "login")
    lg = mk(store)
    lg.nkey()
    store.save(lg._entry("alice"), "refresh")
    assert await lg.rotate() == login.ROTATE_EPHEMERAL
    assert store.load(lg._entry("alice")) == "refresh"  # nothing removed


async def test_rotate_says_so_when_the_store_refuses(monkeypatch):
    class Refusing(keystore.Ephemeral):
        def delete(self, name: str) -> None:
            raise keystore.KeyStoreError("locked")

    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    assert await _host(Refusing()).rotate() == login.ROTATE_FAILED


NONCE = "0123456789abcdef" * 4


def _nonce(text: str = NONCE, age: float = 0.0) -> None:
    """The prompt hook's nonce file, as cb_rotate_nonce writes it, `age` seconds old."""
    p = rotate_nonce.path()
    session_file.write_private(p, text + "\n")
    t = time.time() - age
    os.utime(p, (t, t))


async def test_the_rotate_route_answers_what_it_did_beside_the_state(api, monkeypatch):  # noqa: F811
    h = await api()
    _nonce()
    r = await h.post("/v1/login/rotate", json={"nonce": NONCE})
    assert r.status_code == 503 and r.json()["state"] == "none" and "rotated" not in r.json()
    assert not rotate_nonce.path().exists()  # taken even so
    lg = _host(keystore.Ephemeral())
    monkeypatch.setattr(login, "current", lambda: lg)
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    _nonce()
    got = (await h.post("/v1/login/rotate", json={"nonce": NONCE})).json()
    assert got["rotated"] == login.ROTATED and got["state"] == "starting" and "bus" in got


async def test_the_rotate_route_takes_a_valid_nonce_once(api, monkeypatch):  # noqa: F811
    """RT-6.34 step 10: the person's nonce rotates once; the same nonce again is refused, since
    the file is gone."""
    h = await api()
    lg = _host(keystore.Ephemeral())
    monkeypatch.setattr(login, "current", lambda: lg)
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    _nonce()
    first = await h.post("/v1/login/rotate", json={"nonce": NONCE})
    assert first.status_code == 200 and first.json()["rotated"] == login.ROTATED
    again = await h.post("/v1/login/rotate", json={"nonce": NONCE})
    assert again.status_code == 403 and again.json()["rotated"] == rotate_nonce.refusal("missing")


@pytest.mark.parametrize("case", [
    (None, NONCE, "missing"),            # no file: the person typed nothing
    (NONCE, None, "wrong"),              # the call carries none
    (NONCE, "f" * 64, "wrong"),          # another nonce
    (NONCE, 12345, "wrong"),             # not a string
    ("", "", "missing"),                 # an empty file never matches an empty nonce
    ("not-hex", "not-hex", "missing"),   # only the hook's form counts
])
async def test_the_rotate_route_refuses_without_the_persons_nonce(api, monkeypatch, case):  # noqa: F811
    """RT-6.34 step 10: without the nonce the prompt hook wrote, nothing rotates: 403, `rotated`
    says why without the nonce, and the file is gone whether or not it matched.
    `case` is (written, sent, why)."""
    written, sent, why = case
    h = await api()
    rotated: list[bool] = []

    async def rotate() -> str:
        rotated.append(True)
        return login.ROTATED

    lg = _host(keystore.Ephemeral())
    monkeypatch.setattr(lg, "rotate", rotate)
    monkeypatch.setattr(login, "current", lambda: lg)
    if written is not None:
        _nonce(written)
    r = await h.post("/v1/login/rotate", json={} if sent is None else {"nonce": sent})
    assert r.status_code == 403 and rotated == []
    assert r.json()["rotated"] == rotate_nonce.refusal(why) and NONCE not in r.text
    assert not rotate_nonce.path().exists()


async def test_the_rotate_route_refuses_an_expired_nonce(api, monkeypatch):  # noqa: F811
    """RT-6.34 step 10: a nonce older than rotate_nonce.TTL_SEC counts as none, and is removed."""
    h = await api()
    monkeypatch.setattr(login, "current", lambda: _host(keystore.Ephemeral()))
    _nonce(age=rotate_nonce.TTL_SEC + 5)
    r = await h.post("/v1/login/rotate", json={"nonce": NONCE})
    assert r.status_code == 403 and r.json()["rotated"] == rotate_nonce.refusal("expired")
    assert not rotate_nonce.path().exists()


def test_a_nonce_file_open_to_others_or_a_link_counts_as_none(tmp_path):
    """RT-6.34 step 10: only a regular file of this user, closed to group and world, holds the
    nonce; a link in its place is removed, never followed."""
    _nonce()
    rotate_nonce.path().chmod(0o644)
    assert rotate_nonce.take(NONCE) == "missing" and not rotate_nonce.path().exists()
    target = tmp_path / "elsewhere"
    target.write_text(NONCE)
    target.chmod(0o600)
    rotate_nonce.path().symlink_to(target)
    assert rotate_nonce.take(NONCE) == "missing"
    assert not rotate_nonce.path().is_symlink() and target.exists()


def test_the_texts_name_the_store_and_the_keycloak_session():
    """RT-6.34 step 10: the rotation acts on this session's store; a copy of the token is ended
    by ending the Keycloak session."""
    for text in (login.ROTATED, login.ROTATED_REVOKING, login_notice.NOTICE_HOST_KEY):
        assert "same corral sandbox" in text and "outside corral" in text and "account page, Sessions" in text
        assert "console" in text  # only this console's key (#1266)
    assert "choirbus-login.sh rotate" not in login_notice.NOTICE_HOST_KEY  # it needs the one-time code
    # the revocation is named only where a login was stored
    assert "revoked at Keycloak" in login.ROTATED_REVOKING and "none is revoked" in login.ROTATED


class Gated(keystore.HostFile):
    """A store whose next lock, once armed, waits in its thread until released: the renewal held
    at the file lock while `rotate` runs."""

    def __init__(self, path) -> None:
        super().__init__(path)
        self.armed, self.entered, self.release = False, threading.Event(), threading.Event()

    def try_lock(self, name: str) -> object | None:
        if self.armed:
            self.armed = False
            self.entered.set()
            self.release.wait(5)
        return super().try_lock(name)


async def test_a_renewal_waiting_on_the_file_lock_while_rotate_runs_asks_no_approval(tmp_path, monkeypatch):
    """RT-6.34 step 10, the race: the NATS renewal has passed the `_kept` check and waits for the
    entry's lock; `rotate` (which takes no `self._lock`) removes the login meanwhile. Once it has
    the lock, the renewal reads `_kept` again: no second device request, no cooldown written, the
    store stays empty."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, store, clock = Script(), Gated(tmp_path / "login"), [1000.0]
    lg = _host(store, httpx.MockTransport(script), clock)
    await lg.access_token()
    store.armed = True
    clock[0] += natsbus.RENEW_SEC
    renewal = asyncio.create_task(lg.access_token())
    assert await asyncio.to_thread(store.entered.wait, 5)
    assert await lg.rotate() == login.ROTATED_REVOKING
    store.release.set()
    with contextlib.suppress(login.LoginError):  # the kept token, or a restart once revoked
        await renewal
    await _settled(lg)
    assert script.device_requests == 1 and stored(store) is None
    assert store.load(keystore.cooldown_entry(ISSUER, "agent-bus", "alice")) is None


async def test_rotate_answers_before_the_revocation(tmp_path, monkeypatch):
    """The route answers within the hook's time: the revocation runs after it, in the background."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, go = Script(), asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/revoke"):
            await go.wait()
        return script(request)

    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store, httpx.MockTransport(handler))
    lg.nkey()
    put(store, "refresh-old")
    assert await lg.rotate() == login.ROTATED_REVOKING
    assert script.revoked == [] and stored(store) is None
    go.set()
    await _settled(lg)
    assert script.revoked == ["refresh-old"]


async def test_rotate_with_the_lock_held_elsewhere_is_busy_removes_nothing_and_is_not_counted(
        tmp_path, monkeypatch):
    """Another process holds the entry's lock past ROTATE_LOCK_WAIT_SEC (an approval waiting):
    ROTATE_BUSY, nothing removed, and it does not count against ROTATE_MAX."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    monkeypatch.setattr(login, "ROTATE_LOCK_WAIT_SEC", 0.0)
    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store)
    lg.nkey()
    put(store, "refresh-old")
    other = keystore.HostFile(tmp_path / "login").try_lock(lg._entry("alice"))
    assert other is not None
    for _ in range(login.ROTATE_MAX + 1):
        assert await lg.rotate() == login.ROTATE_BUSY
    assert stored(store) == "refresh-old" and store.load(SEED) not in (None, keystore.NKEY_ROTATED)
    assert lg._kept is None  # the login still lives in the store
    store.unlock(other)
    assert await lg.rotate() == login.ROTATED_REVOKING
    await _settled(lg)


def test_the_rotate_lock_wait_fits_the_hook():
    """The prompt hook gives its call to the route CB_BUS_MAX_TIME's 3 s: the lock wait leaves room
    for the store calls."""
    assert login.ROTATE_LOCK_WAIT_SEC <= 2.0 < login.LOCK_WAIT_SEC


async def test_a_second_rotate_keeps_the_login_held_in_memory(tmp_path, monkeypatch):
    """A second rotation keeps a kept token that may still be good (its revocation failed, or none
    was stored), so the running login goes on until the restart."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, clock = Script(), [1000.0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/revoke"):
            return httpx.Response(503)
        return script(request)

    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store, httpx.MockTransport(handler), clock)
    await lg.access_token()
    assert await lg.rotate() == login.ROTATED_REVOKING
    await _settled(lg)
    assert lg._kept == "refresh-secret-1"
    assert await lg.rotate() == login.ROTATED  # nothing stored any more
    assert lg._kept == "refresh-secret-1"
    clock[0] += natsbus.RENEW_SEC
    await lg.access_token()
    assert script.refreshed == ["refresh-secret-1"] and script.device_requests == 1


async def test_rotate_removes_the_refresh_entry_from_the_login_store_and_the_seed_from_the_key_store(
        tmp_path, monkeypatch):
    """With the two stores apart (injected; one store in production), each entry leaves its own."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    tokens, keys = keystore.HostFile(tmp_path / "tokens"), keystore.HostFile(tmp_path / "keys")
    lg = login.Login(login.Settings(ISSUER, "agent-bus", "host"), store=tokens, nkey_store=keys,
                     human=lambda: "alice", notifier=Note())
    lg.nkey()
    put(tokens, "refresh-old")
    lg._revoke = lambda token: asyncio.sleep(0)  # type: ignore[method-assign]
    assert await lg.rotate() == login.ROTATED_REVOKING
    await _settled(lg)
    assert stored(tokens) is None and keys.load(SEED) == keystore.NKEY_ROTATED


def _stalled_revoke(script: Script, gate: asyncio.Event) -> Callable[[httpx.Request], Awaitable[httpx.Response]]:
    """Keycloak's revoke endpoint held until `gate` opens; every other call as `script` answers."""
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/revoke"):
            await gate.wait()
        return script(request)
    return handler


async def test_every_revocation_is_held_until_done(tmp_path, monkeypatch):
    """Review of #1222: asyncio holds a task weakly, and a second rotation overwrote the first
    one's revocation. Each one is held in `_rotate_tasks` and dropped once done."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, store, gate = Script(), keystore.HostFile(tmp_path / "login"), asyncio.Event()
    lg = _host(store, httpx.MockTransport(_stalled_revoke(script, gate)))
    lg.nkey()
    put(store, "refresh-a")
    assert await lg.rotate() == login.ROTATED_REVOKING
    put(store, "refresh-b")
    assert await lg.rotate() == login.ROTATED_REVOKING
    assert len(lg._rotate_tasks) == 2  # both revocations, neither lost
    gate.set()
    await _settled(lg)
    assert sorted(script.revoked) == ["refresh-a", "refresh-b"] and lg._rotate_tasks == set()


async def test_the_rotation_tasks_end_with_the_login(tmp_path, monkeypatch):
    """Review of #1222: `cancel` (the server stops) cancels a revocation still running, as it
    cancels `again`'s request."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    script, store = Script(), keystore.HostFile(tmp_path / "login")
    lg = _host(store, httpx.MockTransport(_stalled_revoke(script, asyncio.Event())))
    lg.nkey()
    put(store, "refresh-a")
    assert await lg.rotate() == login.ROTATED_REVOKING
    (task,) = lg._rotate_tasks
    lg.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled() and lg._rotate_tasks == set() and script.revoked == []


async def test_a_slow_store_still_gets_an_answer_in_time(tmp_path, monkeypatch, caplog):
    """Review of #1222: the lock wait is not the whole budget, the store's calls (a keychain's
    subprocesses) add to it. Past ROTATE_ANSWER_SEC the person gets ROTATE_SLOW, the work ends in
    the background and the log says how."""
    release = threading.Event()

    class Slow(keystore.Ephemeral):
        def delete(self, name: str) -> None:
            release.wait(5)
            super().delete(name)

    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    monkeypatch.setattr(login, "ROTATE_ANSWER_SEC", 0.1)
    lg = _host(Slow())
    lg.nkey()
    loop = asyncio.get_running_loop()
    start = loop.time()
    assert await lg.rotate() == login.ROTATE_SLOW
    assert loop.time() - start < 1.0 and lg._rotate_tasks
    release.set()
    with caplog.at_level("WARNING", logger="choirbus.login"):
        await _settled(lg)
    assert "rotate: finished after the answer: Host key rotated" in caplog.text


def test_the_answer_fits_the_hooks_call():
    """The lock wait and the store's calls together stay inside the prompt hook's 3 s."""
    assert login.ROTATE_LOCK_WAIT_SEC < login.ROTATE_ANSWER_SEC < 3.0
    assert "2.5 s" in login.ROTATE_SLOW


async def test_a_rotate_whose_seed_lock_stays_held_fails_and_marks_nothing(tmp_path, monkeypatch):
    """#1271: the seed entry's lock held by another process past its wait: ROTATE_FAILED, the seed
    as it was; never a mark written without the lock."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    monkeypatch.setattr(keystore, "SEED_LOCK_WAIT_SEC", 0.1)
    store = keystore.HostFile(tmp_path / "login")
    lg = _host(store)
    lg.nkey()
    seed = store.load(SEED)
    other = keystore.HostFile(tmp_path / "login").try_lock(SEED)
    try:
        assert await lg.rotate() == login.ROTATE_FAILED
    finally:
        store.unlock(other)
    assert store.load(SEED) == seed
