"""#1275 (RT-6.51 step 5): a ?owner= join's login starts when the client names itself, however
late; meanwhile the start stage `login` says why, and the off-bus reason never says "waiting for
the NATS login" with no login to wait for."""
from __future__ import annotations

from test_join import URL, boot

from choirbus import hostsettings, login, server, stats


def test_a_late_name_still_starts_the_login_and_the_stage_says_why_meanwhile(tmp_path, monkeypatch):
    """#1275 (RT-6.51 step 5): a client that names itself after SETTLE_SEC (a /mcp reconnect) still
    gets its login; while it waits, the start stage `login` and bus_info's login say why, and once
    the name came the stage is gone."""
    import asyncio

    from choirbus import startstage
    seen: list[str] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(hostsettings.gate()) or None)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(server, "NAME_POLL_SEC", 0.05)
    boot({"CB_JOIN_URL": URL}, tmp_path)

    async def run() -> None:
        server._deferred_login = asyncio.create_task(server._login_after_name(timeout=0.1))
        await asyncio.sleep(0.4)  # past the settle time: before #1275 the login gave up here
        assert seen == [] and not server._deferred_login.done()
        rows = [e for e in startstage.current() if e["stage"] == "login"]
        assert rows and rows[0]["why"] == server.NAME_WAIT_WHY and "reconnect" in rows[0]["step"]
        info = server.login_info()
        assert info == {"state": "none", "reason": server.NAME_WAIT_WHY}
        assert server._login_wait_reason() == server.NAME_WAIT_WHY
        monkeypatch.setattr(server, "_client_named", True)  # the name, late
        monkeypatch.setattr(stats, "_client_name", "claude-code")
        server._join_client("claude-code")
        await asyncio.wait_for(server._deferred_login, 2)
    asyncio.run(run())
    assert seen == [""]  # login.start ran, with the gate open for claude-code
    assert not [e for e in startstage.current() if e["stage"] == "login"]


def test_no_name_at_all_starts_no_login_and_names_the_wait(tmp_path, monkeypatch):
    """#1275: without the name the gate stays undecided and no login starts (fail closed); the
    stage and the off-bus reason name the wait, never "waiting for the NATS login"."""
    import asyncio

    from choirbus import startstage
    seen: list[bool] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(True) or None)
    monkeypatch.setattr(server, "_client_named", False)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(server, "NAME_POLL_SEC", 0.05)
    boot({"CB_JOIN_URL": URL}, tmp_path)

    async def run() -> None:
        server._deferred_login = asyncio.create_task(server._login_after_name(timeout=0.05))
        await asyncio.sleep(0.3)
        assert seen == []
        assert "client has not named itself" in startstage.line()
        assert not server._login_wait_reason().startswith("waiting for the NATS login")
        server._deferred_login.cancel()
    asyncio.run(run())


def test_with_no_login_running_the_reason_is_the_login_stage(monkeypatch):
    """#1275 point 3: no login runs and none waits: the login stage's refusal with its step,
    else that no login runs."""
    from choirbus import startstage
    monkeypatch.setattr(login, "current", lambda: None)
    monkeypatch.setattr(server, "_deferred_login", None)
    monkeypatch.setattr(startstage, "_entries", {})
    monkeypatch.setattr(startstage, "_notes", [])
    monkeypatch.setattr(hostsettings, "gate", lambda: "")
    assert server._login_wait_reason() == "no NATS login runs in this session"
    monkeypatch.setattr(startstage, "current", lambda: [
        {"stage": "login", "why": "the login is off: x", "step": "fix y", "at": 0, "count": 1}])
    assert server._login_wait_reason() == "the login is off: x; next: fix y"


def test_three_servers_that_ended_waiting_never_stop_the_fourths_login(tmp_path, monkeypatch):
    """Review of #1276: each /mcp reconnect ends a waiting server without clearing its stage; three
    such in 5 minutes counted as three refused starts and stopped the login of a fourth server
    whose client named itself at once. The wait is no refusal: the fourth one's login starts."""
    import asyncio

    from choirbus import startstage
    boot({"CB_JOIN_URL": URL}, tmp_path)
    for _ in range(3):  # three servers, each a process of its own that ended waiting
        monkeypatch.setattr(startstage, "_entries", {})
        startstage.report("login", server.NAME_WAIT_WHY, server.NAME_WAIT_STEP)
    monkeypatch.setattr(startstage, "_entries", {})  # the fourth server's own process
    assert startstage.stopped("login")  # what login.start would have refused on
    seen: list[str] = []
    monkeypatch.setattr(login, "start", lambda get_client: seen.append(startstage.stopped("login")) or None)
    monkeypatch.setattr(server, "_client_named", True)  # named at once
    monkeypatch.setattr(stats, "_client_name", "claude-code")
    server._join_client("claude-code")
    asyncio.run(server._login_after_name(timeout=0.1))
    assert seen == [""]  # login.start ran and found no stop
