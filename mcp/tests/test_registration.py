"""The server drives the registrar session through registration.RegistrationPort
(arc42 §5.2): the bot's start, take-over, keep and end, against FakeRegistrar,
with no registrar and no Mattermost (RT-6.1, RT-6.10, RT-6.18)."""

from __future__ import annotations


import pytest
from fakes import BOT, FakeRegistrar

from choirbus import ownpost, server
from choirbus.session_file import SessionInfo

KEPT = SessionInfo(url="https://mm.example", name="agent-old", username="agent-agent-old",
                   user_id="k" * 26, bot_token="t")


@pytest.fixture
def exit_state(monkeypatch):
    monkeypatch.setattr(server, "_exit_handled", False)
    monkeypatch.setattr(server, "_confirmed", None)
    monkeypatch.setattr(server, "_hook_api", None)
    monkeypatch.setattr(server.stats, "summary", lambda *a: None)


def test_the_server_takes_over_the_kept_bot(monkeypatch):
    """RT-6.10: the bot of the server that ended becomes this server's, and
    the stats count for it."""
    users: list[str] = []
    monkeypatch.setattr(server.stats, "set_user", users.append)
    reg = FakeRegistrar(kept=KEPT)
    server._adopt(reg)
    assert reg.session == KEPT and users == [KEPT.user_id]
    server._adopt(reg)  # nothing left to take over
    assert users == [KEPT.user_id]


def test_a_kept_bot_signs_off_with_no_bye(monkeypatch, exit_state):
    """RT-6.10: a bot kept for the next server goes without BYE and without
    being unregistered."""
    byes: list[str] = []
    monkeypatch.setattr(ownpost, "bye_sync", lambda *_: byes.append("bye") or "BYE posted")
    reg = FakeRegistrar(keeps=True)
    reg.session = reg.info
    monkeypatch.setattr(server, "_client", reg)
    server._cleanup_on_exit()
    assert byes == [] and reg.calls == ["shutdown_sync"] and reg.session is None


def test_a_bot_not_kept_says_bye_then_goes(monkeypatch, exit_state):
    """RT-6.10: BYE first, then unregistered."""
    order: list[str] = []
    monkeypatch.setattr(ownpost, "bye_sync", lambda _c, uid: order.append(f"bye {uid}") or "BYE posted")
    reg = FakeRegistrar()
    reg.session = reg.info
    monkeypatch.setattr(server, "_client", reg)
    server._cleanup_on_exit()
    assert order == [f"bye {BOT}"] and reg.calls == ["shutdown_sync"]


