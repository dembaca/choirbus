"""What a credential says of the session's own home, and what the port makes of it
(RT-6.10 step 8, #1348)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from fakes import WORK
from test_homestate import HOME as CLOSED
from test_natsbus import FakeMsg, _presence_reply, _unit_bus
from test_planb_piece12 import GUEST_ID, LOBBY_ID

from choirbus import hookapi, nats_port, natsbus
from choirbus.nats_port import NatsPort, NatsPortError, _RecordLate
from choirbus.natsbus import NatsBusError, NatsSettings

WHY = "access to your home ~home is missing"


# --- the verdict (natsbus) ------------------------------------------------------------------------

def _directory(bus: Any, seq: int, channels: dict[str, str], pending: int = 0) -> Any:
    body = {"v": 1, "agent": bus.name, "channels": channels, "iat": 1, "exp": 2 ** 40}
    return FakeMsg(f"presence.directory.{bus.name}.v1", _reply(bus, seq, pending), json.dumps(body).encode())


def _states(bus: Any, seq: int, homes_: list[dict[str, Any]], exp: int = 2 ** 40) -> Any:
    body = {"v": 1, "agent": bus.name, "homes": homes_, "iat": 1, "exp": exp}
    return FakeMsg(f"presence.homestate.{bus.name}.v1", _reply(bus, seq, 0), json.dumps(body).encode())


def _reply(bus: Any, seq: int, pending: int) -> str:
    base = _presence_reply(bus, seq, seq, 1_800_000_000.0 + seq)
    return base.rsplit(".", 1)[0] + f".{pending}"


def _bus() -> tuple[Any, list[str]]:
    bus, _ = _unit_bus(home="home", guests=("guest",))
    told: list[str] = []
    bus.on_home_grant = told.append
    return bus, told


async def test_a_home_in_neither_record_is_missing_only_once_everything_stored_was_read() -> None:
    bus, told = _bus()
    await bus._on_presence(_directory(bus, 1, {"guest": GUEST_ID}, pending=1))
    assert bus.home_grant == "" and told == []  # the home state record may still come
    await bus._on_presence(_states(bus, 2, [CLOSED | {"channel": "guest"}]))
    assert bus.home_grant == natsbus.HOME_MISSING and told == [natsbus.HOME_MISSING]


async def test_a_halted_home_is_closed_and_stays_so_when_its_record_expires() -> None:
    bus, told = _bus()
    await bus._on_presence(_directory(bus, 1, {"guest": GUEST_ID}, pending=1))
    await bus._on_presence(_states(bus, 2, [CLOSED | {"channel": "home"}], exp=1_800_000_100))
    assert told == [natsbus.HOME_CLOSED]
    bus._server_now = 1_800_000_200.0
    bus._judge_home()
    assert bus.closed_homes() == () and bus.home_grant == natsbus.HOME_CLOSED


async def test_a_home_granted_without_a_chat_id_is_not_there_yet_and_one_in_use_stays() -> None:
    """Nothing can be sent to a home the directory holds no Mattermost id for: it comes with the id.
    A home the session already uses keeps its id when the record names none any more."""
    bus, told = _bus()
    await bus._on_presence(_directory(bus, 1, {"home": "", "guest": GUEST_ID}))
    assert told == [natsbus.HOME_MISSING] and bus.home_missing_why() == natsbus.home_no_chat_text("home")
    with pytest.raises(NatsBusError, match="has no Mattermost channel yet"):
        await bus.post("home", "x")
    await bus._on_presence(_directory(bus, 2, {"home": WORK, "guest": GUEST_ID}))
    await bus._on_presence(_directory(bus, 3, {"home": "", "guest": GUEST_ID}))
    assert told == [natsbus.HOME_MISSING, natsbus.HOME_GRANTED]


async def test_a_later_credential_changes_the_verdict_and_nothing_is_sent_to_a_missing_home() -> None:
    bus, told = _bus()
    await bus._on_presence(_directory(bus, 1, {"guest": GUEST_ID}))
    for send in (bus.post("home", "x"), bus.react("home", 1, "+1"), bus.unreact("home", 1, "+1"), bus.claim("home")):
        with pytest.raises(NatsBusError, match=WHY):
            await send
    bus._goal["home"] = object()
    await bus._on_presence(_directory(bus, 2, {"guest": GUEST_ID, "home": WORK}))
    await bus._on_presence(_directory(bus, 3, {"guest": GUEST_ID}))
    assert told == [natsbus.HOME_MISSING, natsbus.HOME_GRANTED, natsbus.HOME_MISSING]
    assert "home" not in bus._goal


# --- the port -------------------------------------------------------------------------------------

class SmallBus:
    """What the port's resolve reads of a bus."""

    name, connected, synced = "alice-1", True, True
    dm_source = shown_source = None

    def __init__(self, ids: dict[str, str] | None, verdict: str = "") -> None:
        self.ids, self.home_grant = ids, verdict

    def channel_ids(self) -> dict[str, str] | None:
        return self.ids

    async def wait_channel_ids(self, _timeout: float) -> dict[str, str] | None:
        return self.ids

    async def wait_home_grant(self, _timeout: float) -> str:
        return self.home_grant

    def closed_homes(self) -> tuple[Any, ...]:
        return ()

    def presence_soon(self) -> None: ...


def _small_port(bus: Any) -> NatsPort:
    port = NatsPort(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=("guest",), lobby=True,
                                 lobby_channel="lobby"), ("home",))
    port.use_bus(bus)
    return port


async def test_a_record_that_has_not_come_is_still_late_and_never_a_missing_home() -> None:
    """RT-6.10 step 8: no record, or none that judges the home yet, is tried again (_final)."""
    from choirbus.nats_port import _final

    for bus in (SmallBus(None), SmallBus({"guest": GUEST_ID, "lobby": LOBBY_ID})):
        port = _small_port(bus)
        with pytest.raises(_RecordLate) as got:
            await port.resolve()
        assert not _final(got.value) and port.home_away() == ""


async def test_a_record_that_has_not_come_is_waited_for_once() -> None:
    """RT-6.48 step 20: a refused login looks like a late record, and the person is told once the
    start gave up the first time: after one wait for it, not two."""
    waits: list[float] = []

    class Refused(SmallBus):
        async def wait_channel_ids(self, timeout: float) -> dict[str, str] | None:
            waits.append(timeout)
            return None

    with pytest.raises(_RecordLate, match="the channel record of the login service for ~home has not come"):
        await _small_port(Refused(None)).resolve()
    assert waits == [nats_port.CHANNEL_RECORD_WAIT_SEC]


async def test_a_missing_home_is_left_out_and_named_and_the_lobby_stays() -> None:
    port = _small_port(SmallBus({"guest": GUEST_ID, "lobby": LOBBY_ID}, natsbus.HOME_MISSING))
    assert await port.resolve() == {"guest": GUEST_ID, "lobby": LOBBY_ID}
    with pytest.raises(NatsPortError, match=WHY):
        await port.work_channel_id()
    assert await port.lobby_channel_id() == LOBBY_ID and port.failure is None


async def test_the_text_never_says_whether_the_home_exists_or_whose_it_is() -> None:
    text = natsbus.home_missing_text("no-such-home")
    assert text.replace("no-such-home", "home") == natsbus.home_missing_text("home")
    longest = "h" * 64  # the directory's limit of a name; the hook API cuts no reason of these
    assert max(len(f(longest)) for f in (natsbus.home_missing_text, natsbus.home_no_chat_text)) <= hookapi.REASON_MAX
    assert "Homes page" in text and "granted channels" in text
