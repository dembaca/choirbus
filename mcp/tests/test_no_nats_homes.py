"""#1326: no CB_NATS_HOMES. A session's channels are its home, its guests and a configured lobby;
no list decides, no lobby name is assumed, and a variable a host still sets is ignored with one
log line (the owner's decision of 2026-12-22, zagojtmuspyt7q6ifmpc1jfgqw)."""
from __future__ import annotations

import logging

import pytest

from choirbus import compose, lease, login
from choirbus.compose import BusRuntimeError
from choirbus.nats_port import NatsPort

ISSUER = "https://kc.example/realms/x"


@pytest.fixture
def nats_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CB_NATS_HOMES", "MM_NATS_HOMES", "CB_AGENT_HOMES", "CB_AGENT_LOBBY", "CB_LOGIN_NKEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CB_NATS_URL", "tls://nats.example:4222")
    monkeypatch.setenv("CB_LOGIN_ISSUER", ISSUER)
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "bus")
    monkeypatch.setattr(compose, "_nats_homes_said", False)
    yield
    lease.use_nats("", None)


def test_an_installation_without_a_lobby_runs_the_home_and_guests(
        nats_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_AGENT_HOMES", "proj,~guest")
    names = compose.channel_names_from_env()
    assert (names.work, names.lobby, names.guests) == ("proj", "", ("guest",))  # no `agents` assumed
    port = compose.nats_port_of(compose.client_from_env())
    assert isinstance(port, NatsPort) and compose.has_nats_side(port)
    assert compose.session_channels(port) == ["proj", "guest"]
    assert port._s.lobby is False and port._s.guests == ("guest",)
    assert login.settings_from_env().nkey_store == "host"  # the host key is kept


def test_an_installation_with_a_lobby_asks_for_it_too(nats_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_AGENT_HOMES", "proj")
    monkeypatch.setenv("CB_AGENT_LOBBY", "~agents-test")
    port = compose.nats_port_of(compose.client_from_env())
    assert compose.session_channels(port) == ["proj", "agents-test"]
    assert port._s.lobby is True and port._s.lobby_channel == "agents-test"


def test_without_a_home_the_configured_lobby_is_the_home(nats_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """#721 is decided apart: until then the lobby is the home of a session that names none."""
    monkeypatch.setenv("CB_AGENT_LOBBY", "agents")
    names = compose.channel_names_from_env()
    assert (names.work, names.lobby) == ("agents", "agents")
    assert compose.has_nats_side(compose.nats_port_of(compose.client_from_env()))
    assert login.settings_from_env().nkey_store == "host"


def test_without_a_home_and_a_lobby_the_session_has_no_channel(nats_env: None) -> None:
    with pytest.raises(BusRuntimeError, match="has no home") as raised:
        compose.client_from_env()
    assert "?home=" in str(raised.value) and "CB_AGENT_HOMES" in str(raised.value)
    assert login.settings_from_env().nkey_store == "ephemeral"  # nothing to keep a key for


def test_a_cb_nats_homes_still_set_is_ignored_with_one_line(
        nats_env: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A console before 0.132.0 serves it, a host before it needs it: here it decides nothing."""
    monkeypatch.setenv("CB_AGENT_HOMES", "proj,guest")
    monkeypatch.setenv("CB_AGENT_LOBBY", "agents")
    monkeypatch.setenv("CB_NATS_HOMES", "other")  # names none of the session's channels
    with caplog.at_level(logging.INFO, logger="choirbus.compose"):
        port = compose.nats_port_of(compose.client_from_env())
        compose.client_from_env()
    assert compose.session_channels(port) == ["proj", "guest", "agents"]
    assert port._s.guests == ("guest",) and port._s.lobby is True
    assert [r.getMessage() for r in caplog.records].count(compose.NATS_HOMES_IGNORED) == 1
    assert login.settings_from_env().nkey_store == "host"


@pytest.mark.parametrize("value", ["Town Square", "a.b", "x" * 65])
def test_a_lobby_that_is_no_channel_name_is_left_out_and_said(
        nats_env: None, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, value: str) -> None:
    monkeypatch.setenv("CB_AGENT_HOMES", "proj")
    monkeypatch.setenv("CB_AGENT_LOBBY", value)
    with caplog.at_level(logging.WARNING, logger="choirbus.compose"):
        port = compose.nats_port_of(compose.client_from_env())
    assert compose.session_channels(port) == ["proj"] and port._s.lobby is False
    assert compose.lobby_problem() == compose.LOBBY_INVALID
    assert compose.LOBBY_INVALID in caplog.text and value not in caplog.text


def test_an_invalid_lobby_is_named_when_there_is_no_home(nats_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_AGENT_LOBBY", "Town Square")
    with pytest.raises(BusRuntimeError, match="CB_AGENT_LOBBY is not a channel name"):
        compose.client_from_env()


def test_a_lobby_in_capitals_stays(nats_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_AGENT_LOBBY", "~Agents")
    assert compose.configured_lobby() == "Agents" and compose.lobby_problem() == ""
