"""#1365: the sign-in through the dialog (ADR-040, `Login.take_code`) while another session's
device approval, or a silent holder, has the store's lock (RT-6.34 step 3). Fake Keycloak
(`test_join_dialog.CodeScript`) and in-memory stores only."""

import asyncio
import contextlib

import httpx
import pytest
from test_join_dialog import CodeScript, mk
from test_login import ISSUER, jwt, put, stored

from choirbus import keystore, login

ENTRY = keystore.refresh_entry(ISSUER, "agent-bus", "alice")
MARK = keystore.approval_entry(ISSUER, "agent-bus", "alice")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(login, "LOCK_POLL_SEC", 0.01)
    monkeypatch.setattr(login, "APPROVAL_MARK_READ_SEC", 0.0)
    monkeypatch.setattr(login, "LOCK_WAIT_SEC", 0.05)
    monkeypatch.setattr(login, "DIALOG_LOCK_WAIT_SEC", 0.1)


async def _until(cond):
    for _ in range(500):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


async def _end(*tasks):
    for t in tasks:
        t.cancel()
        with contextlib.suppress(BaseException):
            await t


def _signin(lg):
    return asyncio.create_task(lg.take_code("c", "http://127.0.0.1:5/callback", "v"))


async def _a_waits_b_starts(script=None):
    """A holds the lock in its device approval; B's background start follows it."""
    script, store = script or CodeScript(), keystore.Ephemeral()
    a, b = mk(script, store), mk(script, store)
    holder = asyncio.create_task(a.access_token())
    await _until(lambda: store.load(MARK) is not None)
    start = asyncio.create_task(b.run())
    await _until(lambda: b.state().by == "other")
    return script, store, b, holder, start


async def test_the_dialogs_token_ends_the_waiting_start_at_once():
    script, store, b, holder, start = await _a_waits_b_starts()
    mark = store.load(MARK)
    assert await asyncio.wait_for(_signin(b), 2) == "alice"
    await asyncio.wait_for(start, 2)  # the start took the token in and ended
    assert stored(store) == "code-refresh-1" and b.state().state == "token" and script.revoked == []
    assert not holder.done() and store.load(MARK) == mark  # A still waits, its mark stays
    assert script.device_requests == 1 and script.refreshed == []  # nothing asked without the lock
    await _end(holder)


async def test_the_dialog_alone_signs_in_past_a_holder_without_a_mark():
    """A 0.130.0 holder writes no approval mark and keeps the lock past LOCK_WAIT_SEC."""
    script, store = CodeScript(), keystore.Ephemeral()
    store.try_lock(ENTRY)
    b = mk(script, store)
    assert await asyncio.wait_for(_signin(b), 2) == "alice"
    assert stored(store) == "code-refresh-1" and script.revoked == [] and script.device_requests == 0


async def test_a_short_holder_is_waited_for(monkeypatch):
    """A refresh holds the lock only briefly: the token is stored under the lock, in order."""
    monkeypatch.setattr(login, "DIALOG_LOCK_WAIT_SEC", 60.0)
    script, store = CodeScript(), keystore.Ephemeral()
    handle = store.try_lock(ENTRY)
    signin = _signin(mk(script, store))
    await asyncio.sleep(0.2)  # past LOCK_WAIT_SEC too: the dialog's wait has no other end
    assert not signin.done() and stored(store) is None
    store.unlock(handle)
    assert await asyncio.wait_for(signin, 2) == "alice"
    assert stored(store) == "code-refresh-1" and store.try_lock(ENTRY) is not None


async def _held_back(monkeypatch):
    """B's sign-in handed to its waiting start, the lock still tried."""
    monkeypatch.setattr(login, "DIALOG_LOCK_WAIT_SEC", 60.0)
    script, store, b, holder, start = await _a_waits_b_starts()
    signin = _signin(b)
    await _until(lambda: b._handoff is not None)
    return script, store, b, holder, start, signin


async def test_a_cancelled_sign_in_that_still_waits_is_dropped_not_revoked(monkeypatch):
    script, store, b, holder, start, signin = await _held_back(monkeypatch)
    await _end(signin)
    assert script.revoked == [] and stored(store) is None and b._handoff is None
    assert not start.done()  # it follows A again
    await _end(holder, start)


async def test_after_a_rotate_the_sign_in_is_dropped_neither_stored_nor_revoked(monkeypatch):
    script, store, b, holder, start, signin = await _held_back(monkeypatch)
    b._kept, b._give_way_at = "", 0.0  # as a rotate leaves it
    with pytest.raises(login.LoginError, match="host key was rotated"):
        await asyncio.wait_for(signin, 2)
    assert script.revoked == [] and stored(store) is None and b._handoff is None
    await _end(holder, start)


async def test_a_sign_in_without_the_lock_waits_for_a_rotations_removals():
    script, store = CodeScript(), keystore.Ephemeral()
    store.try_lock(ENTRY)
    b = mk(script, store)
    async with b._storing:  # as `_rotate_store` holds it
        signin = _signin(b)
        await asyncio.sleep(0.3)
        assert not signin.done() and stored(store) is None
    assert await asyncio.wait_for(signin, 2) == "alice"


class _Foreign(CodeScript):
    """The code's token of another issuer or client."""

    def __init__(self, claims):
        super().__init__()
        self.claims = claims

    def __call__(self, request: httpx.Request) -> httpx.Response:
        resp = super().__call__(request)
        if b"grant_type=authorization_code" not in request.content:
            return resp
        return httpx.Response(200, json={**resp.json(), "access_token": jwt("alice", **self.claims)})


@pytest.mark.parametrize("claims", [{"iss": "https://elsewhere.test"}, {"azp": "other-client"}])
async def test_another_issuers_or_clients_token_is_refused_before_the_waiting_start_sees_it(claims):
    script, store, b, holder, start = await _a_waits_b_starts(_Foreign(claims))
    with pytest.raises(login.LoginError, match="another (issuer|client)"):
        await _signin(b)
    assert script.revoked == ["code-refresh-1"] and b._handoff is None and stored(store) is None
    assert not start.done()
    await _end(holder, start)


async def test_another_persons_sign_in_leaves_the_waiting_start_waiting():
    script, store, b, holder, start = await _a_waits_b_starts(CodeScript(code_user="mallory"))
    with pytest.raises(login.WrongHuman):
        await _signin(b)
    assert script.revoked == ["code-refresh-1"] and stored(store) is None and not start.done()
    await _end(holder, start)


def _invalid():
    return httpx.Response(400, json={"error": "invalid_grant"})


def _mallory():
    return httpx.Response(200, json={"access_token": jwt("mallory"), "refresh_token": "m", "expires_in": 300})


class _Slow(CodeScript):
    """A refresh answered with `answer`, only once the test releases it."""

    def __init__(self, answer):
        super().__init__()
        self.answer, self.asked, self.release = answer, asyncio.Event(), asyncio.Event()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if b"grant_type=refresh_token" in request.content:
            self.asked.set()
            await self.release.wait()
            return self.answer()
        return self(request)


def _refreshing(answer):
    """A, refreshing the stored token "old" under the lock."""
    script, store = _Slow(answer), keystore.Ephemeral()
    put(store, "old")
    a = mk(script, store)
    a._http = httpx.AsyncClient(transport=httpx.MockTransport(script.handle))
    return script, store, asyncio.create_task(a.access_token())


@pytest.mark.parametrize("answer", [_invalid, _mallory])
async def test_a_holders_refused_refresh_does_not_delete_the_sign_in_stored_meanwhile(answer):
    script, store, holder = _refreshing(answer)
    await asyncio.wait_for(script.asked.wait(), 2)
    assert await asyncio.wait_for(_signin(mk(script, store)), 2) == "alice"
    script.release.set()
    await asyncio.sleep(0.1)  # A takes the refusal in
    assert stored(store) == "code-refresh-1"
    await _end(holder)


@pytest.mark.parametrize("answer", [_invalid, _mallory])
async def test_the_refused_refresh_token_itself_still_goes(answer):
    script, store, holder = _refreshing(answer)
    script.release.set()
    await _until(lambda: stored(store) is None)
    await _end(holder)


async def test_two_dialogs_of_one_process_both_end_and_nothing_is_revoked():
    script, store, b, holder, start = await _a_waits_b_starts()
    results = await asyncio.wait_for(asyncio.gather(_signin(b), _signin(b), return_exceptions=True), 3)
    assert "alice" in results and stored(store) is not None and script.revoked == []
    assert b._handoff is None
    await _end(holder, start)
