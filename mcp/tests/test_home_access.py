"""The own home not granted: the session runs in its granted channels, nothing meant for the home
goes anywhere else, and the home comes and goes with the credentials, without a restart
(RT-6.10 step 8, #1348). With CB_TEST_NATS=1 against a real nats-server whose
users keep the rights for all three channels, so what holds a post back here is the host alone."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fakes import WORK, FakeBus, FakeRegistrar
from test_homestate import HOME as CLOSED
from test_natsbus import Rig, _api, _login_service, until
from bridge_rig import Bridge
from bridge_rig import GUEST_ID, IDS, LOBBY_ID, _history, rig  # noqa: F401 — the rig with a guest and the lobby

from choirbus import (asks, channel, compose, homeaccess, homes, hookapi, identity, lease,
                      nats_port, natsbus, ownpost, remind, server, session_file, startstage, stats)
from choirbus.model import Refused
from choirbus.nats_port import NatsEvents, NatsPort
from choirbus.natsbus import NatsBusError, NatsSettings
from choirbus.websocket_inbox import WebSocketInbox

ALL3 = ("home", "guest", "lobby")
AWAY = ("guest", "lobby")
WHY = "access to your home ~home is missing"


class World:
    """alice's session as the server runs it, over the rig's bus; `grant` is what the login service
    does with the next credential: the records first, then the consumers of what it grants."""

    def __init__(self, r: Rig, monkeypatch: pytest.MonkeyPatch, guests: tuple[str, ...] = ("guest",),
                 lobby: str = "lobby") -> None:
        self.rig, self.login, self.name = r, r.logins["alice"], r.names["alice"]
        self.granted: tuple[str, ...] = ALL3
        self.closed: list[dict[str, Any]] = []
        self.no_chat = False  # the directory holds no Mattermost id for the home
        self.login.hook = self._login
        inner = FakeBus(FakeRegistrar())
        inner.registrar.session = inner.registrar.info
        settings = NatsSettings(servers=(r.url,), home="home", guests=guests, lobby=bool(lobby),
                                lobby_channel=lobby or "lobby")
        names = nats_port.ChannelNames("home", lobby, "", guests)
        self.port = NatsPort(settings, ("home",), names=names, echo_wait=2.0, bus_options={"heartbeat_sec": 0.2})
        server.wire_nats(self.port)
        self.client = compose.Remembered(self.port)  # type: ignore[arg-type]
        self.inbox = WebSocketInbox(client=self.client, source=NatsEvents(self.port))  # type: ignore[arg-type]
        monkeypatch.setattr(server, "_get_client", lambda: self.client)
        monkeypatch.setattr(server, "_get_inbox", lambda: self.inbox)
        monkeypatch.setattr(server, "_inbox", self.inbox)
        monkeypatch.setattr(stats, "bot_id", lambda: self.name)
        lease.use_nats("home", self.port)  # type: ignore[arg-type]

    async def _login(self, _call: int) -> None:
        admin, bus = self.rig.admin, self.port._bus
        await admin.publish(f"presence.directory.{self.name}.v1", json.dumps(
            {"v": 1, "agent": self.name, "iat": 1,
             "channels": {c: "" if c == "home" and self.no_chat else IDS[c] for c in self.granted},
             "exp": 2 ** 40}).encode())
        if self.closed:
            await admin.publish(f"presence.homestate.{self.name}.v1", json.dumps(
                {"v": 1, "agent": self.name, "homes": self.closed, "iat": 1, "exp": 2 ** 40}).encode())
        await admin.flush()
        if "home" not in self.granted:
            await admin.request(f"$JS.API.CONSUMER.DELETE.BUS.{self.name}_ch_home", b"", timeout=5)
        await _login_service(admin, self.name, list(self.granted), bus.since() if bus is not None else {})  # type: ignore[attr-defined]

    async def start(self, *granted: str) -> None:
        self.granted = granted
        await asyncio.wait_for(self.port.start(self.login, owner="alice"), 15)
        await self.inbox.ensure_connected()

    async def renew(self, *granted: str) -> None:
        self.granted = granted
        bus: Any = self.port._bus
        old = bus._nc
        bus._planned = True
        bus._wake.set()
        await until(lambda: bus._nc is not old and bus.connected and bus.synced, timeout=10, what="the renewal")

    async def events(self, n: int = 1) -> list[dict[str, Any]]:
        """The next `n` home_access events, as the agent gets them."""
        out: list[dict[str, Any]] = []
        while len(out) < n:
            got = await asyncio.wait_for(self.inbox.take(timeout_sec=10, max_events=10), 12)
            assert got, "no home_access event came"
            self.inbox._release(got)  # handed over, as the pusher says once it is out
            out += [i for i in await server._event_items(got) if i["kind"] == homeaccess.KIND]
        assert len(out) == n
        return out

    async def sent(self, where: str) -> int:
        """How many messages of alice the stream holds in the channel."""
        subject = f"bus.ch.{where}.{self.name}"
        info = await _api(self.rig.admin, "$JS.API.STREAM.INFO.BUS", {"subjects_filter": subject})
        return int((info["state"].get("subjects") or {}).get(subject, 0))


@pytest.fixture
async def world(rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> AsyncIterator[World]:  # noqa: F811
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("CB_AGENT_HOMES", "home guest")
    monkeypatch.setenv("CB_AGENT_LOBBY", "lobby")
    monkeypatch.setattr("choirbus.arrival.AUTO_HELLO_SEC", 60.0)
    monkeypatch.setattr(server, "_hello", {})
    monkeypatch.setattr(server, "_announce_called", False)  # another file's test may have announced
    w = World(rig, monkeypatch)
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


def _refusal(out: str) -> str:
    got = json.loads(out)
    return str(got.get("refused") or got.get("reason") or got.get("hint") or "") if isinstance(got, dict) else ""


async def test_a_start_without_the_home_is_on_the_bus_and_the_home_comes_by_itself(world: World) -> None:
    """RT-6.10 step 8, from the start to the grant, with no restart."""
    w = world
    await w.start(*AWAY)
    port = w.port
    assert port.started and port.failure is None and port.home_id == ""
    assert (await w.events())[0] | {"post": None} == {
        "kind": "home_access", "home": "home", "granted": "false", "from_trusted_human": False,
        "from_agent": False, "post": None}
    assert WHY in startstage.line()
    info = await server._no_bot_info(w.client)  # type: ignore[arg-type]
    assert info["on_bus"] is True and WHY in info["reason"] and WHY in info["warning"] and info["crown"] is False
    # a granted channel works, by its name, and a reply in its thread needs none
    root = json.loads(await server.post_message("hello lobby", channel_id="~lobby"))
    assert root["id"].startswith("n1:lobby:")
    again = json.loads(await server.reply_in_thread(root["id"], "and again"))
    assert again["id"].startswith("n1:lobby:")
    await w.renew(*ALL3)
    await _the_home_came(w)


async def test_a_home_without_a_chat_id_comes_once_it_has_one(world: World) -> None:
    """The person has access, but the bridge has not made the home's Mattermost channel yet: said as
    that, at the start and after access was given, and the home is told as there only with the id."""
    w = world
    w.no_chat = True
    await w.start(*ALL3)
    assert w.port.started and w.port.failure is None and w.port.home_id == ""
    assert [e["granted"] for e in await w.events()] == ["false"]
    info = await server._no_bot_info(w.client)  # type: ignore[arg-type]
    assert info["on_bus"] is True and "has no Mattermost channel yet" in info["reason"]
    assert "has no Mattermost channel yet" in startstage.line() and "access" not in startstage.line()
    await w.renew(*AWAY)
    await until(lambda: WHY in w.port.home_missing(), what="the access taken away")
    w.port.check_homes()
    assert WHY in startstage.line()
    await w.renew(*ALL3)
    await until(lambda: "no Mattermost channel" in w.port.home_missing(), what="the access without the id")
    w.no_chat = False
    await w.renew(*ALL3)
    await _the_home_came(w)


async def test_bus_info_names_no_home_stage_it_itself_clears(world: World) -> None:
    """RT-6.10 step 8: the check that clears a stale home stage runs before the answer is read.
    While the credential's record is still being read, nothing clears the stage a start wrote, so
    the first bus_info after the record is readable must not tell the person the home is missing
    while that very call clears the stage."""
    w = world
    await w.start(*AWAY)
    await w.events()  # the "false" of the start
    real = w.port.check_homes
    w.port.check_homes = lambda: None  # type: ignore[method-assign]  # the record is not read yet
    try:
        await w.renew(*ALL3)
        (came,) = await w.events()
        assert came["granted"] == "true" and w.port.home_missing() == ""
        assert WHY in startstage.line()  # the stage the grant could not clear: no record to judge
    finally:
        w.port.check_homes = real  # type: ignore[method-assign]
    info = await server.bus_info_dict()
    assert WHY not in json.dumps(info), info.get("for_person")
    assert startstage.current() == []  # cleared by that very call


async def _the_home_came(w: World) -> None:
    port = w.port
    (event,) = await w.events()
    assert event["granted"] == "true" and "~home is there now" in event["post"]["message"]
    assert port.home_id == WORK and startstage.current() == [] and port.home_away() == ""
    assert "reason" not in await server._no_bot_info(w.client)  # type: ignore[arg-type]
    bus: Any = port._bus
    await until(lambda: bus.is_member("home", w.name), what="the membership of the home")
    done = json.loads(await server.post_message("PROGRESS · here"))
    assert done["id"].startswith("n1:home:")
    assert WORK in w.inbox.watched_channel_ids
    # the home is read: a post of another agent there arrives
    bob, _ = await w.rig.agent("bob", ["guest", "lobby"])
    await w.rig.admin.publish(f"bus.ch.home.{bob.name}", natsbus.encode(
        natsbus.Message("post", f"@{(await identity.self_me(w.client)).username} look"), "x_"))  # type: ignore[arg-type]
    got = await asyncio.wait_for(w.inbox.take(timeout_sec=5, max_events=10), 8)
    assert [e.post.channel_id for e in got] == [WORK]


async def test_nothing_meant_for_the_home_goes_anywhere_while_it_is_missing(world: World) -> None:
    """The most important sentence of RT-6.10 step 8: never the lobby instead."""
    w = world
    await w.start(*AWAY)
    tries: dict[str, Callable[[], Any]] = {
        "announce": lambda: server.announce("p", "t", "m", "c"),
        "post": lambda: server.post_message("TASK · x"),
        "post by name": lambda: server.post_message("TASK · x", channel_id="~home"),
        "post by id": lambda: server.post_message("TASK · x", channel_id=WORK),
        "reply in the home": lambda: server.reply_in_thread("n1:home:7", "x"),
        "ask": lambda: server.ask_human("Merge PR 1?", context="c", recommendation="r", decision="merge PR 1",
                                        human="dembaca"),
        "attach": lambda: server.attach_text(name="a.txt", text="x"),
        "goal read": lambda: server.goal(),
        "goal write": lambda: server.goal("write", goals=[{"id": "g"}]),
        "tasks": lambda: server.coordinator("tasks"),
        "roster": lambda: server.coordinator("roster"),
    }
    for what, call in tries.items():
        assert WHY in _refusal(await call()), what
    take = json.loads(await server.coordinator("take"))
    assert WHY in take["result"]
    who = json.loads(await server.coordinator("who"))
    assert WHY in who["no_coordinator"]
    with pytest.raises(Refused, match=WHY):
        await w.port.post("x", root_id="n1:home:7")
    with pytest.raises(Exception, match=WHY):
        await w.port.claim("home")
    assert await server._auto_hello(w.client, 0) == "failed"  # type: ignore[arg-type]
    asks.add(w.name, "n1:home:9", "dembaca", "", title="old")
    closed = json.loads(await server.resolve_ask("n1:home:9", "settled"))
    assert closed["was_open"] and WHY in closed["note_not_sent"]
    await asyncio.sleep(0.3)
    assert [await w.sent(c) for c in ALL3] == [0, 0, 0]
    assert not lease.crown_held(w.name)


async def test_losing_the_home_drops_what_waited_and_its_return_sends_nothing(world: World) -> None:
    """Queued asks are dropped and named, open ones get no reminder, and both the loss and the
    return are told; nothing of it reaches the home or the lobby by itself."""
    w = world
    await w.start(*ALL3)
    before = [await w.sent(c) for c in ALL3]
    await _the_home_goes_with_asks_waiting(w)
    await remind.tick(w.client, w.name)
    assert WHY in _refusal(await server.post_message("x"))
    await w.renew(*AWAY)  # the next credential says the same: no second event
    await w.renew(*ALL3)
    (back,) = await w.events()
    assert back["granted"] == "true" and "Merge PR 5?" in back["post"]["message"]
    assert "Merge PR 6?" not in back["post"]["message"] and w.port.home_id == WORK
    assert await remind.tick(w.client, w.name) is None  # no reminder of its own for the old ask
    await asyncio.sleep(0.3)
    assert [await w.sent(c) for c in ALL3] == before


async def _the_home_goes_with_asks_waiting(w: World) -> None:
    """An open ask, a queued one and a question to the crown; then the credential without the home."""
    assert w.port.home_id == WORK
    asks.add(w.name, "n1:home:5", "dembaca", "", title="Merge PR 5?", at=time.time() - 7200)
    asks.enqueue(w.name, "dembaca", {"need": "Merge PR 6?", "who": "dembaca", "kind": "approval"})
    asks.add(w.name, "n1:home:6", "agent-coord", "", title="Which way?", question="dembaca", at=time.time() - 7200)
    assert [q[0] for q in asks.questions_open(w.name)] == ["n1:home:6"]
    await w.renew(*AWAY)
    (lost,) = await w.events()
    assert lost["granted"] == "false" and "Merge PR 6?" in lost["post"]["message"]
    assert WHY in lost["post"]["message"] and w.port.home_id == "" and asks.queued(w.name) == []
    assert await homes.lobby_ids(w.client) == {LOBBY_ID}  # type: ignore[arg-type]
    assert asks.questions_open(w.name) == []  # no fallback of the question to its human (RT-6.25 step 6)


async def test_a_home_in_use_stays_when_its_chat_id_goes(world: World) -> None:
    """Its owner turned Mattermost off for it: the session keeps the home by the id it had, and posts
    there and in the lobby go out, also after another channel of the session was halted."""
    w = world
    await w.start(*ALL3)
    w.no_chat = True
    await w.renew(*ALL3)
    await _posts_go_out(w)
    w.closed = [CLOSED | {"channel": "guest"}]
    await w.renew("home", "lobby")
    await until(lambda: w.port._shut() == {"guest"}, what="the halt of the guest channel")
    await _posts_go_out(w)
    (event,) = await w.events()  # the guest's alone (test_late_channels.py)
    assert (event["channels"], event["granted"]) == ("guest", "false")
    assert w.port.home_id == WORK and w.port.home_away() == "" and not w.inbox.waits(homeaccess.KIND)


async def _posts_go_out(w: World) -> None:
    for where, args in (("home", {}), ("lobby", {"channel_id": "~lobby"})):
        assert json.loads(await server.post_message("still here", **args))["id"].startswith(f"n1:{where}:")


async def test_the_turn_end_counts_the_event_and_asks_for_no_sign_off_without_the_home(world: World) -> None:
    """The hooks' side: the event waits like a message, then no IDLE and no HELLO is asked for that
    the home could not take, and the reads of the home are empty with the reason."""
    w = world
    await w.start(*AWAY)
    ownpost.keep_hello(w.name, task="")
    await until(lambda: w.inbox.waits(homeaccess.KIND), what="the event")
    assert (await hookapi.pending(w.client, {}, {}))[1]["count"] == 1  # type: ignore[arg-type]
    end = (await hookapi.turn_end(w.client, {}, {}))[1]  # type: ignore[arg-type]
    assert end["action"] == "drain"
    await w.events()
    assert (await hookapi.pending(w.client, {}, {}))[1]["count"] == 0  # type: ignore[arg-type]
    session_file.write_private(session_file.state_dir() / f"last-{session_file.state_key(w.name)}.env",
                               f"AT={int(time.time() * 1000)}\nMSG=PROGRESS · half\n")
    last = (await hookapi.last_post(w.client, {"unanswered": "1"}, {}))[1]  # type: ignore[arg-type]
    assert last["signed_off"] is True and "card" not in last
    assert (await hookapi.turn_end(w.client, {}, {}))[1]["action"] == "idle"  # type: ignore[arg-type]
    listed = (await hookapi.posts(w.client, {}, {}))[1]  # type: ignore[arg-type]
    assert listed["posts"] == [] and WHY in listed["why"]


async def test_a_crown_claimed_before_the_loss_moves_behind_at_the_return(world: World) -> None:
    """The old claim stands on the presence stream for a day: at the return it is made anew, so it
    does not take the crown back from who claimed meanwhile."""
    w = world
    await w.start(*ALL3)
    bus: Any = w.port._bus
    await w.port.claim("home")
    await until(lambda: w.name in bus.claim_info("home"), what="the own claim")
    old = bus.claim_info("home")[w.name]
    await w.renew(*AWAY)
    await w.events()
    view = lease.nats_state().view
    assert view is not None and view.holder == "" and view.member is False and WHY in view.why
    bob = w.rig.names["bob"]
    await w.rig.admin.publish(f"presence.crown.home.{bob}", b'{"v":1}')
    await w.renew(*ALL3)
    await w.events()
    await until(lambda: bus.claim_info("home").get(w.name, old)[0] > old[0], what="the claim made anew")
    assert bus.claim_info("home")[w.name][0] > old[0]


@pytest.mark.parametrize("breaks", ["raises", "is never seen"])
async def test_a_claim_that_fails_at_the_return_is_made_again_before_the_crown_counts(
        world: World, monkeypatch: pytest.MonkeyPatch, breaks: str) -> None:
    """The connection breaks just when the home is back: the old claim would still stand in front, so
    the crown is not this session's and the agent is not told until the claim is made anew."""
    monkeypatch.setattr(nats_port, "HOME_RETRY_SEC", 0.05)
    w = world
    await w.start(*ALL3)
    bus: Any = w.port._bus
    await w.port.claim("home")
    await until(lambda: w.name in bus.claim_info("home"), what="the own claim")
    old = bus.claim_info("home")[w.name]
    await w.renew(*AWAY)
    await w.events()
    claim, tries, mended = w.port.claim, [], asyncio.Event()

    async def broken(home: str, **kw: Any) -> None:
        tries.append(home)
        if mended.is_set():
            await claim(home, **kw)
        elif breaks == "raises":
            raise NatsBusError("the connection is closed")

    monkeypatch.setattr(w.port, "claim", broken)
    await w.renew(*ALL3)
    await until(lambda: len(tries) >= 2, what="a second try")
    away = w.port.crown_away()
    assert away is not None and "has just come back" in away.why and not w.inbox.waits(homeaccess.KIND)
    mended.set()
    assert (await w.events())[0]["granted"] == "true"
    assert bus.claim_info("home")[w.name][0] > old[0] and w.port.crown_away() is None


async def test_a_halted_home_goes_the_same_way_with_its_own_words(world: World) -> None:
    """RT-6.50 step 8: halted in mid-session: told, the queue dropped, never a `home` stage, and back
    by itself at the lift."""
    w = world
    await w.start(*ALL3)
    w.closed = [CLOSED | {"channel": "home"}]
    await w.renew(*AWAY)
    (lost,) = await w.events()
    assert "~home is halted" in lost["post"]["message"] and WHY not in lost["post"]["message"]
    assert startstage.current() == [] and w.port.home_missing() == ""
    assert "~home is halted" in _refusal(await server.post_message("x"))
    w.closed = []
    await w.renew(*ALL3)
    assert (await w.events())[0]["granted"] == "true"


def test_the_event_wakes_the_agent_and_its_tag_names_the_home() -> None:
    item = {"kind": "home_access", "home": "home", "granted": "false", "post": {"message": "x"}}
    assert channel.wake_reason(item, coordinator=False, in_my_thread=False) == channel.ADDRESSED
    meta = channel.notification(item)["meta"]
    assert (meta["home"], meta["granted"], meta["from_trusted_human"]) == ("home", "false", "false")
