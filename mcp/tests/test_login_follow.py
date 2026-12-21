"""One approval for every session on the store, and a line that says when no browser opened
(#1260, RT-6.34 steps 4 and 10)."""

import asyncio
import io

import httpx
import pytest
from test_login import ISSUER, Script, mk, put, stored

from choirbus import hookapi, keystore, login, login_notice


def _mark(store) -> str | None:
    return store.load(keystore.approval_entry(ISSUER, "agent-bus", "alice"))


class _Quiet:
    """A notifier that says nothing and opened no browser."""

    async def start(self):
        pass

    async def waiting(self, grant):
        return False

    async def settled(self, outcome):
        pass

    async def refused(self):
        pass


async def _until(cond, tries=500):
    for _ in range(tries):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(login, "LOCK_POLL_SEC", 0.01)
    monkeypatch.setattr(login, "APPROVAL_MARK_READ_SEC", 0.0)
    monkeypatch.setattr(login, "LOCK_WAIT_SEC", 0.05)


async def test_a_second_session_waits_for_the_first_ones_approval_and_takes_its_login(quick):
    """RT-6.34 step 10 (#1260): after a rotate every session on the store needs a login; the first
    one's approval holds the lock, the others follow its mark instead of giving up after
    LOCK_WAIT_SEC, and take the stored token: one approval, one device request."""
    store, script, gate = keystore.Ephemeral(), Script(device_errors=()), asyncio.Event()
    first = login.Login(login.Settings(ISSUER, "agent-bus"), store=store, human=lambda: "alice",
                        http=httpx.AsyncClient(transport=httpx.MockTransport(script)),
                        notifier=_Quiet(), sleep=lambda s: gate.wait())
    second = mk(store, transport=httpx.MockTransport(script), notifier=_Quiet())
    a = asyncio.create_task(first.access_token())
    await _until(lambda: _mark(store) is not None)       # the approval waits, its mark is stored
    assert first.state().state == "waiting" and first.browser_opened() is False
    b = asyncio.create_task(second.access_token())
    await _until(lambda: second.state().by == "other")
    await asyncio.sleep(0.1)                             # past LOCK_WAIT_SEC: still waiting
    assert not b.done() and second.state().state == "waiting"
    assert second.state().link == "" and second.state().code == ""   # never another's link or code
    assert 0 < second.other_waiting() <= 600
    assert "another agent's session on this machine" in hookapi._other_text(second.other_waiting())
    second.shown()
    assert second.other_waiting() == 0                   # its line went out once
    gate.set()
    await a
    token = await b
    assert login.payload_of(token)["preferred_username"] == "alice"
    assert script.device_requests == 1                   # one approval for both
    assert _mark(store) is None                          # the mark goes with the approval
    assert stored(store) == "refresh-secret-2"           # the second refreshed the stored token
    assert second.state().state == "token"


async def test_a_declined_approval_cools_the_follower_down_and_leaves_no_mark(quick):
    """RT-6.34 steps 8 and 10 (#1260, the review of 855df7ce5): the first session's approval is
    declined; the follower reads its cooldown mark once it has the lock and starts no second
    approval at the device; the approval mark is gone with the failed approval."""
    store, script, gate = keystore.Ephemeral(), Script(device_errors=("access_denied",)), asyncio.Event()
    first = login.Login(login.Settings(ISSUER, "agent-bus"), store=store, human=lambda: "alice",
                        http=httpx.AsyncClient(transport=httpx.MockTransport(script)),
                        notifier=_Quiet(), sleep=lambda s: gate.wait())
    second = mk(store, transport=httpx.MockTransport(script), notifier=_Quiet())
    a = asyncio.create_task(first.access_token())
    await _until(lambda: _mark(store) is not None)
    b = asyncio.create_task(second.access_token())
    await _until(lambda: second.state().by == "other")
    gate.set()
    with pytest.raises(login.ApprovalDenied):
        await a
    with pytest.raises(login.CoolingDown):
        await b
    assert script.device_requests == 1                   # no second approval at the device
    assert _mark(store) is None


async def test_a_stale_mark_is_removed_by_the_next_login_that_takes_the_lock(quick):
    """The review of 855df7ce5, finding 1: a mark a killed process left must not hold a later
    follower; the next login that holds the lock removes it, and with the lock free nobody waits."""
    store, script = keystore.Ephemeral(), Script()
    put(store, "refresh-secret-0")
    store.save(keystore.approval_entry(ISSUER, "agent-bus", "alice"), "1e12")
    lg = mk(store, transport=httpx.MockTransport(script), notifier=_Quiet())
    await lg.access_token()
    assert _mark(store) is None and script.device_requests == 0


async def test_without_a_mark_the_lock_wait_still_ends_with_its_error(quick):
    """A held lock without an approval mark (a server that did not end) stops as before (#427)."""
    store = keystore.Ephemeral()
    put(store, "refresh-secret-0")
    held = store.try_lock(keystore.refresh_entry(ISSUER, "agent-bus", "alice"))
    assert held is not None
    lg = mk(store, notifier=_Quiet())
    with pytest.raises(login.LoginError, match="held by another process"):
        await lg.access_token()
    assert lg.other_waiting() == 0


async def test_a_mark_that_is_over_is_not_followed(quick):
    store = keystore.Ephemeral()
    store.save(keystore.approval_entry(ISSUER, "agent-bus", "alice"), "1.0")   # long past
    store.try_lock(keystore.refresh_entry(ISSUER, "agent-bus", "alice"))
    lg = mk(store, notifier=_Quiet())
    with pytest.raises(login.LoginError, match="held by another process"):
        await lg.access_token()


async def test_a_mark_far_ahead_is_capped(quick):
    store = keystore.Ephemeral()
    store.save(keystore.approval_entry(ISSUER, "agent-bus", "alice"), "1e12")
    lg = mk(store, notifier=_Quiet())
    lg._follow_mark("alice")
    assert lg.other_waiting() <= login.APPROVAL_FOLLOW_MAX_SEC


async def test_the_line_says_when_no_browser_opened():
    """RT-6.34 step 4 (#1260): under corral macOS refuses `open`; the line says to open the link."""
    grant = login.DeviceGrant(f"{ISSUER}/device", "", "BCDF-GHJK", 600)
    shown = login_notice.Shown(ISSUER, opener=lambda url: False, err=io.StringIO())
    assert await shown.waiting(grant) is False
    opened = login_notice.Shown(ISSUER, opener=lambda url: True, err=io.StringIO())
    assert await opened.waiting(grant) is True
    line = hookapi._line_text(f"{ISSUER}/device", "BCDF-GHJK", 600, False)
    assert line.endswith(hookapi.NO_BROWSER) and "BCDF-GHJK" in line
    assert hookapi.NO_BROWSER not in hookapi._line_text(f"{ISSUER}/device", "BCDF-GHJK", 600, True)
    assert hookapi.NO_BROWSER not in hookapi._line_text(f"{ISSUER}/device", "BCDF-GHJK", 600)


def test_inside_corral_no_browser_is_tried(monkeypatch):
    """RT-6.34 step 4 (#1260, the owner's decision of 2026-12-21): under corral `open` is refused
    its Mach services and none is opened for it, so the server does not start it at all."""
    started = []
    class Done:
        returncode = 0

    monkeypatch.setattr(login_notice.subprocess, "run", lambda *a, **kw: started.append(a) or Done())
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    assert login_notice.open_browser(f"{ISSUER}/device") is False
    assert started == []
    monkeypatch.delenv("CORRAL_SANDBOX")
    monkeypatch.setattr(login_notice.sys, "platform", "darwin")
    login_notice.open_browser(f"{ISSUER}/device")
    assert started and started[0][0] == ["/usr/bin/open", f"{ISSUER}/device"]


def test_the_waiting_state_of_another_sessions_approval_is_described():
    snap = login.LoginState("waiting", by="other", left=300)
    out = login.describe(snap)
    assert out["by"] == "other" and out["expires_in"] == 300 and "link" not in out
    assert "another agent's session" in out["reason"]
