"""RT-6.36 step 7 (#1640): a DM to an agent whose session signed off (presence `bye`) or whose presence lapsed goes
over NATS and waits in the stream while its presence is kept (a day) and states a DM lane; named by its NATS name or
its readable name, on exactly one hit. Else a clear refusal; a fresh agent always wins."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pytest
from test_nats_port import FakeNats, NatsPort, make
from test_restart_dms import handed, inbox_of, process

from choirbus import natsbus, server
from choirbus.natsbus import DM_SINCE, Event, Message

OLD = "o" * 25  # a signed-off agent's NATS name (25 base32 characters)
OLD2 = "q" * 25
NEW = "n" * 25
PRESENCE_KEPT_AGE = natsbus.PRESENCE_KEPT_SEC + 60
READABLE = "nats-dembaca-choirbus-q4pu"
BOT = "bot-of-" + OLD  # a bridge bot's username


def _record(fake: FakeNats, name: str, alias: str = READABLE) -> None:
    fake.attestations[name] = natsbus.Attestation("a", "alice", (), False, fake.server_now + 600, alias=alias)


def _gone(fake: FakeNats, name: str, *, status: str = "bye", age: float = 3600.0) -> None:
    """A session that left: its presence (kept), its DM lane and its readable name."""
    fake.presence[name] = status
    fake.seen_at[name] = fake.server_now - age
    fake.dm_lane.add(name)
    _record(fake, name)


async def _post(port: NatsPort, monkeypatch: pytest.MonkeyPatch, to: str) -> dict[str, Any]:
    monkeypatch.setattr(server, "_get_client", lambda: port)
    out: dict[str, Any] = json.loads(await server.post_message("`PING` · hi", to=to))
    return out


def _sent(fake: FakeNats) -> list[tuple[Any, ...]]:
    return [t for t in fake.sent if t[0] == "dm"]


@pytest.mark.parametrize("to", [OLD, READABLE, "@" + READABLE.upper()])
async def test_a_dm_to_a_signed_off_agent_goes_over_nats_and_says_so(
        monkeypatch: pytest.MonkeyPatch, to: str) -> None:
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    out = await _post(port, monkeypatch, to)
    assert (out["posted"], out["over"], out["to"]) == (True, "nats", OLD)
    assert [t[1] for t in _sent(fake)] == [OLD]
    assert "recipient offline (signed off since" in out["message"]
    assert "same session is resumed, within 14 days" in out["message"]


async def test_an_older_sign_off_is_said_with_its_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """HH:MMZ alone is ambiguous after a day: more than 12 h old, or of another UTC day, it carries the date."""
    port, _, fake = make()
    assert fake is not None
    fake.server_now = 1_800_000_000.0
    _gone(fake, OLD, age=20 * 3600.0)
    out = await _post(port, monkeypatch, OLD)
    when = datetime.fromtimestamp(fake.server_now - 20 * 3600.0, timezone.utc)
    assert f"signed off since {when:%Y-%m-%d %H:%MZ})" in out["message"]
    _gone(fake, OLD2, age=PRESENCE_KEPT_AGE)
    refused = await _post(port, monkeypatch, OLD2)
    seen = datetime.fromtimestamp(fake.server_now - PRESENCE_KEPT_AGE, timezone.utc)
    assert f"was last seen {seen:%Y-%m-%d %H:%MZ}," in refused["refused"]


async def test_a_recent_same_day_sign_off_is_said_by_its_time_only(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _, fake = make()
    assert fake is not None
    fake.server_now = 1_800_000_000.0 - 1_800_000_000.0 % 86400 + 12 * 3600  # 12:00Z of some day
    _gone(fake, OLD, age=3600.0)
    out = await _post(port, monkeypatch, OLD)
    assert "(signed off since 11:00Z)" in out["message"]


async def test_a_lapsed_agent_is_said_not_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD, status="online", age=natsbus.PRESENCE_FRESH_SEC + 60)
    out = await _post(port, monkeypatch, OLD)
    assert out["over"] == "nats" and "recipient offline (not seen since" in out["message"]


async def test_past_the_kept_day_nothing_is_sent_and_the_last_seen_is_named(
        monkeypatch: pytest.MonkeyPatch) -> None:
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD, age=natsbus.PRESENCE_KEPT_SEC + 60)
    out = await _post(port, monkeypatch, OLD)
    assert out["posted"] is False and "last seen" in out["refused"] and "nothing sent" in out["refused"]
    assert _sent(fake) == []


async def test_an_unknown_nats_name_is_said_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _, fake = make()
    assert fake is not None
    out = await _post(port, monkeypatch, NEW)
    assert out["posted"] is False and "no agent of that name is known" in out["refused"]
    assert _sent(fake) == []


async def test_two_signed_off_agents_of_one_readable_name_are_ambiguous(
        monkeypatch: pytest.MonkeyPatch) -> None:
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    _gone(fake, OLD2)
    out = await _post(port, monkeypatch, READABLE)
    assert out["posted"] is False and "ambiguous" in out["refused"]
    assert _sent(fake) == []
    assert (await _post(port, monkeypatch, OLD2))["to"] == OLD2  # by its NATS name it is one


async def test_a_fresh_agent_wins_over_a_signed_off_one_of_the_same_name(
        monkeypatch: pytest.MonkeyPatch) -> None:
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    fake.presence[NEW] = "online"
    fake.dm_lane.add(NEW)
    _record(fake, NEW)
    out = await _post(port, monkeypatch, READABLE)
    assert out["to"] == NEW and "offline" not in out["message"]
    assert [t[1] for t in _sent(fake)] == [NEW]


async def test_another_bot_than_an_offline_agents_is_refused_as_unknown(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.47 (#1746): a username that is no agent's (a Mattermost bot of its own) is refused by
    this server, nothing sent; there is no relay through the bridge any more."""
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    fake.bots[OLD] = "1" * 26
    out = await _post(port, monkeypatch, "some-bot")
    assert out["posted"] is False and "no agent of that name is known" in out["refused"]
    assert _sent(fake) == []


async def test_a_dm_to_a_signed_off_session_is_read_once_when_the_same_session_returns(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The round trip: sign off, send, the same session comes back and reads the DM once, `replayed`."""
    sender, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    out = await _post(sender, monkeypatch, READABLE)
    assert out["over"] == "nats"
    text = _sent(fake)[0][2]
    back = process()  # the resumed session: its connect replays the stream's DM, written before its start
    at = back._born_ms / 1000 - 3600
    await back._on_event(Event(DM_SINCE, NEW, 21, at, Message("post", text)))
    inbox = inbox_of(back)
    assert await handed(inbox) == [("n1:@dm:21", True)]
    await inbox.close()
    again = inbox_of(back)
    assert await handed(again) == []
    await again.close()


@pytest.mark.parametrize("to", [OLD, READABLE])
async def test_one_signed_off_agent_is_nothing_unreachable(to: str) -> None:
    """RT-6.36 step 7 (#1640): `dm_unreachable` says nothing for the one signed-off agent a name fits: `named_signed_off`
    sends to it (the live test of a real nats-server found it said "last seen" here)."""
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    assert port.named_signed_off(to) == OLD
    assert port.dm_unreachable(to) == ""


async def test_a_session_that_never_had_a_dm_names_the_dm_lane_after_its_first_channel_post() -> None:
    """RT-6.36 step 7 (#1640): the login service deletes the `_dm` consumer at a bye and makes it anew from the hello's
    `@dm` start. A session that got a channel post but no DM has no `@dm` mark, so its first channel post (BUS stream
    sequence, same stream as the DMs) sets it: a DM after that point is replayed after a sign-off and return."""
    from choirbus import identity
    from choirbus.nats_port import _since_from_read_mark

    port = process()
    assert _since_from_read_mark(identity.key_now(port), {"home"}).get(DM_SINCE) is None
    await port._on_event(Event("home", natsbus_alice(), 30, 1_800_000_000.0, Message("post", "hello")))
    await port._on_event(Event("home", natsbus_alice(), 31, 1_800_000_001.0, Message("post", "again")))
    since = _since_from_read_mark(identity.key_now(port), {"home"})
    assert since[DM_SINCE] == (30, 1_800_000_000_000)  # the first one's: set once, not moved by the second


async def test_an_existing_dm_mark_is_left_as_it_is_by_a_channel_post() -> None:
    from choirbus import identity, watermark
    from choirbus.nats_port import _since_from_read_mark, dm_post_id

    port = process()
    watermark.advance(identity.key_now(port), watermark.DM_LANE, dm_post_id(12), 1_700_000_000_000)
    await port._on_event(Event("home", natsbus_alice(), 30, 1_800_000_000.0, Message("post", "hello")))
    assert _since_from_read_mark(identity.key_now(port), {"home"})[DM_SINCE] == (12, 1_700_000_000_000)


def natsbus_alice() -> str:
    from test_nats_port import ALICE

    return ALICE


async def test_a_dm_while_the_list_of_agents_is_not_read_yet_says_it_is_loading(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 7 (#1640): right after a start or reconnect (`bus.synced` False) an unknown NATS name may be an
    agent whose presence is not read yet: said so, nothing sent; once synced it is `no agent of that name is known`."""
    port, _, fake = make()
    assert fake is not None
    fake.synced = False
    out = await _post(port, monkeypatch, NEW)
    assert out["posted"] is False and "list of agents is still loading" in out["refused"]
    assert "try again in a moment" in out["refused"] and "nothing sent" in out["refused"]
    assert "no agent of that name" not in out["refused"]
    assert _sent(fake) == []
    fake.synced = True
    assert "no agent of that name is known" in (await _post(port, monkeypatch, NEW))["refused"]


async def test_a_replayed_channel_post_sets_no_dm_mark() -> None:
    """A post written before this process started is a replay (the session's start is not there): no mark from it."""
    from choirbus import identity
    from choirbus.nats_port import _since_from_read_mark

    port = process()
    await port._on_event(Event("home", natsbus_alice(), 30, port._born_ms / 1000 - 3600, Message("post", "old")))
    assert _since_from_read_mark(identity.key_now(port), {"home"}).get(DM_SINCE) is None


async def test_a_sessions_own_post_sets_the_dm_mark_so_its_own_hello_counts() -> None:
    """RT-6.36 step 7 (#1640): the session's own post comes back from the stream (its echo, which `post` waits for) and
    runs through the same hand-over as any post, so its own HELLO is the first post live and sets the `@dm` mark."""
    from choirbus import identity
    from choirbus.nats_port import _since_from_read_mark

    port = process()
    assert _since_from_read_mark(identity.key_now(port), {"home"}).get(DM_SINCE) is None
    await port.post("`HELLO` · I am here")
    seq, at = _since_from_read_mark(identity.key_now(port), {"home"})[DM_SINCE]
    assert seq >= 1 and at >= port._born_ms  # the own post's stream sequence and time, after this process's birth


async def test_while_the_list_is_loading_a_signed_off_one_never_wins_over_a_running_one(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 7 (#1640): two sessions of one readable name, one signed off, one running; before the presences are
    read (`synced` false) only the signed-off one may show. Nothing is sent then; once the running one is read, it wins."""
    port, _, fake = make()
    assert fake is not None
    fake.synced = False
    _gone(fake, OLD)
    out = await _post(port, monkeypatch, READABLE)
    assert out["posted"] is False and "list of agents is still loading" in out["refused"]
    assert port.named_signed_off(READABLE) == ""
    assert _sent(fake) == []
    fake.presence[NEW] = "online"
    fake.dm_lane.add(NEW)
    _record(fake, NEW)
    fake.synced = True
    out = await _post(port, monkeypatch, READABLE)
    assert out["to"] == NEW and "offline" not in out["message"]
    assert [t[1] for t in _sent(fake)] == [NEW]


@pytest.mark.parametrize("to", [NEW, OLD, "nobody"])
async def test_a_dm_while_the_bus_is_not_connected_says_so_and_names_no_recipient(
        monkeypatch: pytest.MonkeyPatch, to: str) -> None:
    """RT-6.36 step 7 (#1746): while the bus is not connected, a DM to a running agent, a signed-off one or any name is
    refused for that reason, nothing sent, to be tried again later; never blamed on the recipient or its name."""
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    fake.presence[NEW] = "online"
    fake.dm_lane.add(NEW)
    fake.connected = False
    out = await _post(port, monkeypatch, to)
    assert out["posted"] is False
    assert out["refused"] == f"the bus is not connected right now: nothing sent to {to}; try again later"
    assert _sent(fake) == []


@pytest.mark.parametrize("to", ["bb-" + OLD, "@BB-" + READABLE.upper()])
async def test_a_dm_to_a_signed_off_agent_by_its_bot_name_waits_as_by_its_nats_name(
        monkeypatch: pytest.MonkeyPatch, to: str) -> None:
    """RT-6.36 step 7 (#1746): `shown_as`, the bridge's bot of the NATS name or of the readable name (its home's bridge
    prefix before it), addresses a signed-off agent as its NATS name does: the DM goes over NATS and waits."""
    port, _, fake = make()
    assert fake is not None
    fake.prefixes["home"] = "bb-"
    _gone(fake, OLD)
    out = await _post(port, monkeypatch, to)
    assert (out["posted"], out["over"], out["to"]) == (True, "nats", OLD)
    assert [t[1] for t in _sent(fake)] == [OLD]
    assert "recipient offline (signed off since" in out["message"]


async def test_a_dm_to_a_signed_off_agent_by_its_bot_of_another_home_waits_by_the_bridges_record(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 7 (#1746): the bridge's bot of a home whose prefix this session does not know names the signed-off
    agent its bot record names, fresh or stale (`recorded_bot`): the DM goes over NATS and waits."""
    port, _, fake = make()
    assert fake is not None
    _gone(fake, OLD)
    monkeypatch.setattr(fake, "recorded_bot", lambda username: OLD if username == "far-" + OLD else "",
                        raising=False)
    out = await _post(port, monkeypatch, "far-" + OLD)
    assert (out["posted"], out["over"], out["to"]) == (True, "nats", OLD)


async def test_a_readable_name_two_running_agents_carry_is_refused_as_ambiguous(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 7 (#1746): a readable name two running agents' records state (never honestly) names neither: the
    refusal says so and which NATS names to use, nothing sent; it never says no such agent is known."""
    port, _, fake = make()
    assert fake is not None
    for name in (NEW, OLD2):
        fake.presence[name] = "online"
        fake.dm_lane.add(name)
        _record(fake, name)
    out = await _post(port, monkeypatch, READABLE)
    assert out["posted"] is False
    assert out["refused"] == (f"{READABLE} is ambiguous: it names 2 agents ({NEW}, {OLD2}); nothing sent: address "
                              "one by its NATS name")
    assert _sent(fake) == []


async def test_a_readable_name_while_the_list_of_agents_is_loading_says_it_is_loading(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 7 (#1746): before the presences are read (`synced` false) a readable name of no agent read yet may
    be one not read yet: said so, nothing sent; once synced and still nobody's, it is `no agent of that name is known`."""
    port, _, fake = make()
    assert fake is not None
    fake.synced = False
    out = await _post(port, monkeypatch, READABLE)
    assert out["posted"] is False
    assert out["refused"] == f"the list of agents is still loading: nothing sent to {READABLE}; try again in a moment"
    assert _sent(fake) == []
    fake.synced = True
    assert "no agent of that name is known" in (await _post(port, monkeypatch, READABLE))["refused"]
