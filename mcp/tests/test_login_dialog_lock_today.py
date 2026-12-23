"""TODAY (#1310): the sign-in through the dialog (ADR-040, `Login.take_code`) while another
session's device approval holds the store's lock. These pin the faulty behaviour; a fix changes
them. Fake Keycloak (`test_join_dialog.CodeScript`) and in-memory stores only."""

import asyncio
import contextlib

import pytest
from test_join_dialog import CodeScript, mk
from test_login import ISSUER, stored

from choirbus import keystore, login

ENTRY = keystore.refresh_entry(ISSUER, "agent-bus", "alice")
MARK = keystore.approval_entry(ISSUER, "agent-bus", "alice")


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(login, "LOCK_POLL_SEC", 0.01)
    monkeypatch.setattr(login, "APPROVAL_MARK_READ_SEC", 0.0)
    monkeypatch.setattr(login, "LOCK_WAIT_SEC", 0.05)


async def _until(cond):
    for _ in range(500):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


async def _a_waits_b_signs_in():
    """A holds the lock in its device approval; B, its own start following it, gets the dialog's code."""
    script, store = CodeScript(), keystore.Ephemeral()
    a, b = mk(script, store), mk(script, store)
    holder = asyncio.create_task(a.access_token())
    await _until(lambda: store.load(MARK) is not None)
    start = asyncio.create_task(b.run())
    await _until(lambda: b.state().by == "other")
    signin = asyncio.create_task(b.take_code("c", "http://127.0.0.1:5/callback", "v"))
    await _until(lambda: script.exchanges)
    await asyncio.sleep(0.2)  # past LOCK_WAIT_SEC
    return script, store, a, b, holder, start, signin


async def _end(*tasks):
    for t in tasks:
        t.cancel()
        with contextlib.suppress(BaseException):
            await t


async def test_the_dialogs_login_waits_for_the_other_sessions_approval():
    script, store, _a, b, holder, start, signin = await _a_waits_b_signs_in()
    assert not signin.done() and stored(store) is None  # exchanged, but only in B's memory
    assert b.state().state == "waiting" and b.state().by == "other" and script.revoked == []
    await _end(holder)  # A's approval ends: the lock is free, B's start takes the handed token in
    assert await asyncio.wait_for(signin, 2) == "alice"
    assert stored(store) == "code-refresh-1" and b.state().state == "token" and script.revoked == []
    await _end(start)


async def test_a_cancelled_sign_in_that_still_waits_is_revoked():
    script, store, _a, _b, holder, start, signin = await _a_waits_b_signs_in()
    await _end(signin)
    assert script.revoked == ["code-refresh-1"] and stored(store) is None
    await _end(holder, start)


def test_the_event_loops_teardown_revokes_it_too():
    """A server that ends by its stdin closing: asyncio cancels what is left, the finally revokes."""
    seen = []

    async def server_life():
        script, store, *_tasks = await _a_waits_b_signs_in()
        seen.extend((script, store))

    asyncio.run(server_life())
    script, store = seen
    assert script.revoked == ["code-refresh-1"] and stored(store) is None


async def test_a_holder_without_a_mark_gets_the_sign_in_revoked_with_no_cancel_at_all():
    """A 0.130.0 holder writes no approval mark: B gives up after LOCK_WAIT_SEC and revokes the
    token the person just signed in for."""
    script, store = CodeScript(), keystore.Ephemeral()
    store.try_lock(ENTRY)
    b = mk(script, store)
    with pytest.raises(login.LoginError, match="held by another process"):
        await b.take_code("c", "http://127.0.0.1:5/callback", "v")
    assert script.revoked == ["code-refresh-1"] and stored(store) is None
