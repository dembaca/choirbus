"""A session whose own home is missing and that has no other channel, since no lobby is assumed any
more (#1326): off the bus with the reason, still looking for the home (RT-6.10 step 8, #1348); and
the words of one that has guest channels but no lobby."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from test_home_access import World
from test_home_verdict import SmallBus
from test_natsbus import Rig, until
from test_planb_piece12 import GUEST_ID, IDS, _history, rig  # noqa: F401 — the live fixture
from test_planb_piece5b import Bridge

from choirbus import compose, hookapi, identity, lease, login, natsbus, nats_port, server, startstage
from choirbus.nats_port import NatsPort, NatsPortError
from choirbus.natsbus import NatsSettings

NO_CHAT = "your home ~home has no Mattermost channel yet"
ELSEWHERE = "granted channels"  # what a session with another channel is told
OFF = "this session is off the bus"


def _port(guests: tuple[str, ...], ids: dict[str, str] | None, verdict: str = natsbus.HOME_MISSING) -> NatsPort:
    port = NatsPort(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=guests), ("home",),
                    names=nats_port.ChannelNames("home", "", "", guests))
    bus = SmallBus(ids, verdict)
    bus.channels = ["home", *guests]  # type: ignore[attr-defined]
    port.use_bus(bus)  # type: ignore[arg-type]
    return port


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Any:
    """`use(port)`: the server's session over that port, without a lobby."""
    monkeypatch.delenv("CB_AGENT_LOBBY", raising=False)
    monkeypatch.setenv("CB_AGENT_HOMES", "home")
    monkeypatch.setattr(server, "_nats_phase", "")

    def use(port: NatsPort) -> Any:
        client = compose.Remembered(port)  # type: ignore[arg-type]
        monkeypatch.setattr(server, "_get_client", lambda: client)
        lease.use_nats("home", port)  # type: ignore[arg-type]
        return client

    yield use
    lease.use_nats("", None)
    identity.reset()


# --- guests, but no lobby and no home --------------------------------------------------------------

@pytest.mark.parametrize(("lobby", "cause"), [("", "CB_AGENT_LOBBY is unset"),
                                              ("Town Square", "CB_AGENT_LOBBY is not a channel name")])
def test_the_lobby_note_names_the_channels_there_are(session: Any, monkeypatch: pytest.MonkeyPatch,
                                                     lobby: str, cause: str) -> None:
    """#1326's hint says "with its home and guests alone": not while the home is missing."""
    if lobby:
        monkeypatch.setenv("CB_AGENT_LOBBY", lobby)
    client = session(_port(("guest", "other"), {"guest": GUEST_ID}))
    note = server._lobby_note(client)["lobby_note"]
    assert cause in note and "its home and guests" not in note
    assert "~guest" in note and "~other" not in note  # asked for, but not granted
    assert "your human" in note and "never you" in note
    there = session(_port(("guest",), {"home": "h" * 26, "guest": GUEST_ID}, natsbus.HOME_GRANTED))
    assert "its home and guests alone" in server._lobby_note(there)["lobby_note"]


def test_with_a_guest_the_session_is_on_the_bus(session: Any) -> None:
    port = _port(("guest",), {"guest": GUEST_ID})
    port._up = True
    assert port.started and port.alone() == "" and ELSEWHERE in port.home_missing()


async def test_a_guest_granted_after_the_ids_were_read_brings_the_session_on_the_bus(session: Any) -> None:
    """RT-6.10 step 8, #1423 (test_late_channels.py has the rest): not said before its id is taken over."""
    port = _port(("guest",), {"home": "", "guest": GUEST_ID})
    port._up, port._ids, port._ids_shut = True, {}, port._shut()
    assert await port.resolve() == {}  # in the record, but not judged yet
    assert not port.started and OFF in port.alone()
    port._live().other_grants = {"guest": GUEST_ID}  # type: ignore[union-attr]
    assert not port.started  # judged, not taken over: a post there would still be refused
    assert await port.resolve() == {"guest": GUEST_ID}
    assert port.started and port.alone() == ""


# --- nothing at all --------------------------------------------------------------------------------

@pytest.mark.parametrize(("ids", "guests", "says"), [
    ({"home": ""}, (), NO_CHAT),
    ({"home": "", "guest": ""}, ("guest",), NO_CHAT),  # the guest has no id either
    ({"guest": ""}, ("guest",), "access to your home ~home is missing"),
])
def test_without_any_channel_the_session_is_off_the_bus(session: Any, ids: dict[str, str], guests: tuple[str, ...],
                                                        says: str) -> None:
    port = _port(guests, ids)
    port._up = True
    assert not port.started and port.failure is None  # it runs on, to see the home come
    why = port.alone()
    assert says in why and OFF in why and ELSEWHERE not in why
    assert "none granted" in why and "no lobby" not in why  # one may be configured, and not granted
    assert "without a restart" in why
    assert "guest channel or lobby of its settings granted later, comes by itself, without a restart" in why


def test_the_status_line_and_the_start_report_say_it_too(session: Any) -> None:
    port = _port(("guest",), {"home": "", "guest": ""})
    port._up = True
    client = session(port)
    assert not server._on_the_bus(client) and server._status_conn(client) == ("off", "home")
    port.check_homes()
    line = startstage.line()
    assert ELSEWHERE not in line and "off the bus" in line and "none granted" in line and "no lobby" not in line
    assert "granted later, comes by itself" in line and "restart" not in line  # whole, not cut


async def test_bus_info_and_the_join_say_it(session: Any) -> None:
    port = _port((), {"home": ""})
    port._up = True
    session(port)
    info = await server.bus_info_dict()
    assert info["on_bus"] is False and info["reason"] == port.alone()
    assert "your human" in info["how"] and "never you" in info["how"] and "approve" not in info["how"]
    assert "no channel at all" in info["lobby_note"]
    line = await hookapi._bus_line(server)
    assert line == {"on_bus": False, "reason": port.alone()}  # whole, not cut


async def test_a_halted_home_and_nothing_else_is_off_the_bus_too() -> None:
    port = _port(("guest",), {"guest": ""}, natsbus.HOME_CLOSED)
    port._up = True
    assert not port.started and "halted or retired" in port.alone() and OFF in port.alone()


async def test_nothing_goes_out_by_dm_either(session: Any) -> None:
    session(_port((), {"home": ""}))
    port = compose.nats_port_of(server._get_client())
    assert port is not None
    assert await port.dm("bob", "x") == ""  # left to the relay, which refuses it
    with pytest.raises(ValueError, match=OFF):
        await port.dm_relay("bob", "x")
    with pytest.raises(NatsPortError, match=OFF):
        await port.permission_prompt("abcde", "anchor", "dembaca", "x")


def test_the_texts_fit_the_hook_apis_reason() -> None:
    name = "h" * 64
    for text in (natsbus.home_missing_text, natsbus.home_no_chat_text):
        assert len(text(name, alone=True)) <= hookapi.REASON_MAX


# --- the login service lets nobody in whom it grants no channel -------------------------------------

@pytest.mark.parametrize(("guests", "alone"), [((), True), (("guest",), False)])
async def test_a_refused_login_with_the_home_alone_names_the_likely_cause(session: Any, guests: tuple[str, ...],
                                                                          alone: bool) -> None:
    """RT-6.48 step 20: no channel record comes. With no guest and no lobby asked for, a person who is no
    member of the home is refused the login itself, so the reason names that, as a likely cause."""
    port = _port(guests, None, "")
    client = session(port)
    assert port.alone() == ""  # nothing is known before the start gave up once
    port._record_late = True  # as start() notes it
    nats_port._tell_retry(nats_port._RecordLate("the channel record of the login service for ~home has not come"),
                          port._asks_home_alone())
    line = startstage.line()
    assert "the session keeps trying" in line and ("Homes page" in line) is alone
    why = port.alone()
    assert bool(why) is alone
    if alone:
        assert "asks for no guest channel and no lobby" in why and "Homes page" in why and "keeps trying" in why
        assert "if the login waits or failed" in line  # the report stays while the next try waits for one
        assert server._off_bus_reason(client, RuntimeError("x")) == why
        assert "never you" in server._off_how(client)
    assert server._status_conn(client)[0] == "connecting"


class _Login:
    """A running login in one state."""

    def __init__(self, snap: login.LoginState) -> None:
        self.snap = snap

    def state(self) -> login.LoginState:
        return self.snap


HELD = [(login.LoginState("waiting", by="link", left=60), "waiting for the device login", ("connecting", "login")),
        (login.LoginState("cooling", why="was declined", again_in=30), "the last approval was declined", ("off", "login")),
        (login.LoginState("error", error=login.LoginError("x")), "the last login failed", ("off", "login"))]


@pytest.mark.parametrize("held", HELD)
@pytest.mark.parametrize("ids", [None, {"home": ""}])  # the start gave up once; on NATS without any channel
async def test_a_login_that_waits_or_failed_is_the_reason(
        session: Any, monkeypatch: pytest.MonkeyPatch, ids: dict[str, str] | None,
        held: tuple[login.LoginState, str, tuple[str, str]]) -> None:
    """The home's owner cannot help while the login itself is held: its own reason comes first."""
    snap, says, conn = held
    port = _port((), ids, natsbus.HOME_MISSING if ids else "")
    port._record_late, port._up = ids is None, ids is not None
    client = session(port)
    monkeypatch.setattr(login, "_current", _Login(snap))
    info = await server.bus_info_dict()
    assert info["on_bus"] is False and info["reason"].startswith(says) and info["how"] == server.LOGIN_HOW
    assert server._status_conn(client) == conn
    assert (await hookapi._bus_line(server))["reason"].startswith(says)
    assert not port.started  # without a channel it is off the bus all the same
    if ids is None:
        assert port.alone() == "" and "lobby_note" not in info
    else:
        assert OFF in port.alone() and "no channel at all" in info["lobby_note"]
    monkeypatch.setattr(login, "_current", _Login(login.LoginState("token")))
    assert (await server.bus_info_dict())["reason"] == port.alone() != ""


# --- live --------------------------------------------------------------------------------------------

@pytest.fixture
async def world(rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> AsyncIterator[World]:  # noqa: F811
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CB_AGENT_HOMES", "home")
    monkeypatch.delenv("CB_AGENT_LOBBY", raising=False)
    monkeypatch.setattr("choirbus.arrival.AUTO_HELLO_SEC", 60.0)
    monkeypatch.setattr(server, "_hello", {})
    monkeypatch.setattr(server, "_announce_called", False)
    w = World(rig, monkeypatch, guests=(), lobby="")
    try:
        async with Bridge(rig, _history):
            yield w
    finally:
        for t in list(server._background):
            t.cancel()
        await w.inbox.close()
        await w.port.stop()
        lease.use_nats("", None)
        identity.reset()


async def test_the_home_comes_by_itself_to_a_session_without_any_channel(world: World) -> None:
    """The home is granted, but the bridge has not made its Mattermost channel yet: off the bus, every
    send refused, and on it with the credential that names the id, without a restart."""
    w = world
    w.no_chat = True
    w.port._record_late = True  # an earlier try gave up: over with the start that succeeds
    await w.start("home")
    assert w.port._record_late is False
    bus: Any = w.port._bus
    assert not w.port.started and w.port.failure is None and bus._looks_until > 0
    info = await server.bus_info_dict()
    assert info["on_bus"] is False and NO_CHAT in info["reason"]
    assert [e["granted"] for e in await w.events()] == ["false"]
    for call in (server.post_message("x"), server.post_message("x", to=w.rig.names["bob"]),
                 server.announce("p", "t", "m", "c")):
        assert OFF in await call
    w.no_chat = False
    await w.renew("home")
    (event,) = await w.events()
    assert event["granted"] == "true"
    await until(lambda: w.port.started, what="the session on the bus")
    assert w.port._record_late is False
    info = await server.bus_info_dict()
    assert info["on_bus"] is True and "reason" not in info and startstage.current() == []
    assert info["lobby_note"] == server.NO_LOBBY_NOTE
    assert json.loads(await server.post_message("PROGRESS · here"))["id"].startswith("n1:home:")
    await asyncio.sleep(0)
    assert IDS["home"] in w.inbox.watched_channel_ids
