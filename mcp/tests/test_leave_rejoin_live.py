"""RT-6.59 against a real nats-server (CB_TEST_NATS=1): a session that left with `session_end` and came back in
the same process with `rejoin` gets what agents wrote to it meanwhile and everything new within seconds and once,
as a Claude Code channel (channel.Pusher, RT-6.12) and without one (/v1/wake, wait_for_events) (#1667).

Real: the client compose builds from the environment, NatsPort, NatsBus, its connection and durable consumers, the
inbox on NatsEvents, server.session_end, rejoin and _nats_start, the pusher with the server's own functions and
wait_cap, the read mark. Stood in: the login (a token and the rig's nkey), the login service (`AuthService`, the
rules of services/auth/internal/consumers), the MCP client (`Client`), the bridge (a person's post, its history).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import WORK
from test_lost_posts import _people, _person
from test_natsbus import Rig, _api, _consumer_specs, make_consumer, until
from replay_rig import _raw
from bridge_rig import Bridge

from choirbus import backlog, channel, compose, foreigngate, hookapi, identity, lease, login, server, unanswered
from choirbus.nats_port import NatsPort
from choirbus.natsbus import HU_SINCE, NatsBus, NatsBusError
from choirbus.websocket_inbox import WebSocketInbox

HOME = "home"
RETRY = 0.5  # the pusher's retry_sec here; server.py runs it with the default, 5 s
SOON = RETRY + 1.5  # "within seconds", far from the wait_cap of 300 s, which is the default here too
Spec = tuple[str, str, dict[str, Any], str]  # stream, consumer, its configuration, the lane's key in `since`


class AuthService:
    """The login service's consumers of one agent, as consumers/manager.go keeps them: a bye removes them
    (WatchByes), a login makes each anew after the hello's `since`, else after what a kept one had delivered
    (restartOf), else after the stream's last message (startOf); the presence one from the start. A login whose hello
    asks with `cuts` gets its channel record with the answer (chanrecord.go, RT-6.65 step 1): nothing was cut."""

    def __init__(self, rig: Rig, name: str, bus: Callable[[], NatsBus | None]) -> None:
        self.admin, self.name, self.bus = rig.admin, name, bus
        self.byes = 0
        self._answers: set[asyncio.Task[None]] = set()

    async def watch(self) -> None:
        await self.admin.subscribe(f"presence.*.{self.name}", cb=self._presence)
        await self.admin.flush()

    def _specs(self) -> list[Spec]:
        hu = _people(self.name, HOME)
        out: list[Spec] = [("BUS", hu["durable_name"], hu, HU_SINCE + HOME)]
        for stream, name, cfg in _consumer_specs(self.name, [HOME], {}):
            if stream == "PRESENCE":
                cfg["filter_subjects"] += ["presence.anchor.*.v1", f"presence.bridge.{HOME}.v1"]
            out.append((stream, name, cfg, "" if stream == "PRESENCE" else "@dm" if name.endswith("_dm") else HOME))
        return out

    async def _presence(self, msg: Any) -> None:
        if json.loads(msg.data).get("status") == "bye":
            for stream, name, _, _ in self._specs():
                await self._delete(stream, name)
            self.byes += 1

    async def _delete(self, stream: str, name: str) -> None:
        await self.admin.request(f"$JS.API.CONSUMER.DELETE.{stream}.{name}", b"", timeout=5)

    async def _delivered(self, stream: str, name: str) -> int:
        """The stream sequence a kept consumer delivered last, 0 for none."""
        got = json.loads((await self.admin.request(f"$JS.API.CONSUMER.INFO.{stream}.{name}", b"", timeout=5)).data)
        return int(got.get("delivered", {}).get("stream_seq", 0))

    async def at_login(self, _call: int) -> None:
        bus = self.bus()
        if bus is None:
            return  # the token read for the owner's name (nats_port._owner_of): no login yet
        if bus.backlog is not None:  # the hello, and with it `cuts`, is made after the token this hook is part of
            self._answers.add(asyncio.ensure_future(self._cuts_answered(bus.backlog, bus.backlog.cuts_id)))
        since = self._since(bus)
        for stream, name, cfg, key in self._specs():
            if key:
                after = since.get(key) or await self._delivered(stream, name) or await self._last()
                cfg |= {"deliver_policy": "by_start_sequence", "opt_start_seq": after + 1}
            await self._delete(stream, name)
            await make_consumer(self.admin, stream, cfg)

    @staticmethod
    def _since(bus: Any) -> dict[str, int]:
        """The starts the hello asks for; the backlog's are in it once it has its `cuts`."""
        since = {k: v[0] for k, v in bus._hello_since().items()}
        if bus.backlog is not None and not bus.backlog.settled.is_set():
            since |= {HU_SINCE + ch: start for ch, start in bus.backlog.starts().items()}
        return since

    async def _cuts_answered(self, held: backlog.Backlog, before: str) -> None:
        with contextlib.suppress(AssertionError):  # no new id: this hello asks nothing
            await until(lambda: held.cuts_id != before, timeout=3, what="the hello's cuts")
            if held.cuts_id:
                await _channel_record(self.admin, self.name, {"for": held.cuts_id, "channels": []})

    async def _last(self) -> int:
        return int((await _api(self.admin, "$JS.API.STREAM.INFO.BUS"))["state"]["last_seq"])


class Client:
    """The MCP client's end of a channel session: takes the notifications and answers the channel check with
    the real channel_ok tool, as the agent does."""

    def __init__(self) -> None:
        self.initialized = asyncio.Event()
        self.initialized.set()
        self.pushed: list[tuple[float, str]] = []  # when, and the tag's text
        self._answers: set[asyncio.Task[Any]] = set()

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        assert method == channel.METHOD
        if params["meta"]["kind"] == "channel_check":
            self._answers.add(asyncio.create_task(server.channel_ok(server._pusher.code)))
        else:
            self.pushed.append((time.monotonic(), params["content"]))


class World:
    """alice, the session under test, bob, another agent on a bus of his own, and dembaca, a person."""

    def __init__(self, rig: Rig) -> None:
        self.rig, self.me = rig, rig.names["alice"]
        self.port: NatsPort = compose.nats_port_of(server._get_client())  # type: ignore[assignment]
        self.auth = AuthService(rig, self.me, lambda: self.port._bus)  # type: ignore[arg-type,return-value]
        self.client = Client()
        self.said: dict[str, float] = {}  # text -> when it was posted
        self.got: list[tuple[float, str]] = []  # when, and the post's text, from wait_for_events
        self.history: list[dict[str, Any]] = []
        self.runner: asyncio.Task[None] | None = None
        self.bob: Any = None
        self.bridge: Any = None

    # --- the posts
    def _note(self, text: str) -> str:
        self.said[text] = time.monotonic()
        return text

    async def mention(self, text: str) -> None:
        await self.bob.post(HOME, f"@{self.me} {self._note(text)}")

    async def dm(self, text: str) -> None:
        await self.bob.dm(self.me, self._note(text))

    async def person(self, text: str) -> None:
        mm = f"{len(self.history) + 1:026d}".replace("0", "z")
        body = f"@{self.me} {self._note(text)}"
        self.history.append(_raw(mm, int(time.time() * 1000), message=body))
        await _person(self.rig, HOME, {"kind": "post", "mm": mm, "text": body})

    def answer_history(self, payload: dict[str, Any]) -> Any:
        """The bridge's history: every person's post since `since`."""
        posts = [p for p in self.history if p["create_at"] >= payload.get("since", 0)]
        return {"v": 1, "channel": HOME, "channel_id": WORK, "posts": posts}

    def times(self, text: str) -> int:
        """How often the post reached the agent."""
        return sum(text in said for _, said in [*self.got, *self.client.pushed])

    async def arrived(self, *texts: str, timeout: float = SOON) -> None:
        await until(lambda: all(self.times(t) for t in texts), timeout=timeout, what=f"{texts} to arrive")

    # --- the session
    async def start(self) -> None:
        server._start_nats()
        await self.up()

    async def up(self) -> None:
        await until(lambda: self.port.started and self.port._bus is not None and self.port._bus._connected,  # type: ignore[attr-defined]
                    timeout=20, what="the bus up")

    def push(self) -> None:
        """What server.serve's connected() runs, with a shorter retry and the channel check at once."""
        server._pusher.connection = self.client  # type: ignore[assignment]
        self.runner = asyncio.create_task(server._pusher.run(
            server._push_wait, prepare=server._push_prepare, addressed=server._push_addressed,
            delivered=server._push_delivered, give_back=server._push_give_back, check_after=(0.1,), retry_sec=RETRY))

    async def leave(self) -> None:
        """session_end, and the login service's removal of the consumers waited for."""
        byes = self.auth.byes
        assert json.loads(await server.session_end())["ok"] is True
        await until(lambda: self.auth.byes == byes + 1, what="the bye")

    async def end(self) -> None:
        """The process ends, and the login service's removal of its consumers is waited for: this stand-in has no time
        of the bye, so one handled late would remove the next login's consumers too (manager.go keeps those)."""
        byes = self.auth.byes
        await server._stop_nats_start()
        await compose.stop_nats(server._client)
        await until(lambda: self.auth.byes == byes + 1, what="the bye")

    async def back(self) -> None:
        assert await server.rejoin() is True
        await self.up()

    async def read(self, seconds: float) -> None:
        """What an agent without a channel gets from wait_for_events."""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            items = json.loads(await server.wait_for_events(timeout_sec=left))
            self.got += [(time.monotonic(), (i.get("post") or {}).get("message", "")) for i in items]


def _session(monkeypatch: pytest.MonkeyPatch, url: str) -> None:
    """The environment of alice's session, and a server whose MCP handshake is over."""
    env = {"CB_AGENT_HOMES": HOME, "CB_NATS_URL": url, "CB_TRUSTED_HUMANS": "dembaca",
           "CB_LOGIN_ISSUER": "https://kc.example/realms/x", "CB_LOGIN_CLIENT_ID": "bus"}
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    for name in ("_client", "_inbox", "_nats_task", "_arrival_task", "_confirmed"):
        monkeypatch.setattr(server, name, None)
    for name in ("_client_named", "_handshake_done"):
        monkeypatch.setattr(server, name, True)
    monkeypatch.setattr(server, "_return_untold", False)
    monkeypatch.setattr(server, "_pusher", channel.Pusher(digest_sec=3600.0))


def _login(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The running login: a token that names its person, the rig's nkey, `at_login` at each login."""
    fake: Any = w.rig.logins["alice"]
    real: Callable[[], Awaitable[str]] = fake.access_token
    payload = base64.urlsafe_b64encode(b'{"preferred_username":"alice"}').decode().rstrip("=")

    async def token() -> str:
        await real()
        return f"x.{payload}.x"

    fake.hook, fake.access_token, fake.state = w.auth.at_login, token, lambda: SimpleNamespace(state="token")
    monkeypatch.setattr(login, "_current", fake)
    w.port._session_pending = False  # no part of its own in the name: the rig's credential names it without


async def _records(rig: Rig) -> None:
    """What the login service writes with the credentials: one circle, alice's channel record."""
    now = int(time.time())
    circle = {"trusted": [{"anchor": a, "name": a} for a in ("alice", "bob", "dembaca")], "cut": False}
    bodies: dict[str, dict[str, Any]] = {
        f"attest.{rig.names[who]}": {"agent": rig.names[who], "home": HOME, "owner": {"anchor": who, "name": who},
                                     "iat": now, "exp": now + 900, **circle} for who in ("alice", "bob")}
    for subject, body in bodies.items():
        await rig.admin.publish(f"presence.{subject}.v1", json.dumps({"v": 1, **body}).encode())
    await _channel_record(rig.admin, rig.names["alice"])


async def _channel_record(admin: Any, agent: str, cut: dict[str, Any] | None = None) -> None:
    body = {"v": 1, "agent": agent, "channels": {HOME: WORK}, "iat": 1, "exp": 2 ** 40} | ({"cut": cut} if cut else {})
    await admin.publish(f"presence.directory.{agent}.v1", json.dumps(body).encode())
    await admin.flush()


@pytest.fixture
async def world(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[World]:
    _session(monkeypatch, rig.url)
    w = World(rig)
    _login(w, monkeypatch)
    await w.auth.watch()
    await _records(rig)
    w.bob, _ = await rig.agent("bob")
    async with Bridge(rig, w.answer_history) as w.bridge:
        try:
            yield w
        finally:
            if w.runner is not None:
                w.runner.cancel()
                await asyncio.gather(w.runner, return_exceptions=True)
            await server.session_end()
            lease.use_nats("", None)


@pytest.fixture
async def pushed(world: World) -> World:
    """alice as a confirmed channel that got a mention and a DM before, so both lanes have a read mark; its
    pusher waits for the next event."""
    await world.start()
    world.push()
    await until(server._pusher.confirmed.is_set, what="the channel confirmed")
    await world.mention("before-mention")
    await world.dm("before-dm")
    await world.arrived("before-mention", "before-dm")
    await asyncio.sleep(0.1)
    return world


BACK = "This session is back on the bus"  # the server's own note of the return (#1668)
AWAY, NEW = ("away-mention", "away-dm"), ("new-mention", "new-dm", "new-person")


async def _away_and_back(w: World) -> None:
    """The leave, an agent's posts meanwhile, the join, and new posts as soon as the bus is up."""
    await w.leave()
    await w.mention("away-mention")
    await w.dm("away-dm")
    await w.back()
    await w.mention("new-mention")
    await w.dm("new-dm")
    await w.person("new-person")


@pytest.mark.parametrize("slow", [0.0, 0.8])
async def test_a_channel_is_pushed_what_waits_soon_after_the_join(
        pushed: World, monkeypatch: pytest.MonkeyPatch, slow: float) -> None:
    """RT-6.59 steps 2 and 4, RT-6.12: the read under way ends with the leave, also one that takes a while with the
    bus still up (`slow`: the guest channels' `left` lines), so nothing waits for its wait_cap."""
    lines = server._guests_left

    async def guests_left() -> None:
        await asyncio.sleep(slow)
        await lines()

    monkeypatch.setattr(server, "_guests_left", guests_left)
    await _away_and_back(pushed)
    await pushed.arrived(*AWAY, *NEW)
    await asyncio.sleep(0.3)
    assert [pushed.times(t) for t in (*AWAY, *NEW, BACK)] == [1] * 6
    await pushed.mention("late-mention")
    await pushed.arrived("late-mention", timeout=RETRY)


async def test_a_leave_during_the_backfill_leaves_the_pusher_alive(world: World) -> None:
    """RT-6.59 step 2: the leave cuts the inbox's connect while its backfill reads the history; the pusher that
    waits for it asks again and pushes after the join."""
    hold = asyncio.Event()

    async def slow(payload: dict[str, Any]) -> Any:
        await hold.wait()
        return world.answer_history(payload)

    await world.start()
    await world.person("before-person")
    await until(lambda: bool(world.port._unheard_people), what="the person's post")
    world.bridge.handler = slow
    world.push()
    await until(lambda: bool(world.bridge.asked), what="the backfill reads the history")
    await world.leave()
    hold.set()
    await world.back()
    await world.mention("new-mention")
    await world.arrived("new-mention")
    assert world.runner is not None and not world.runner.done()


@pytest.mark.parametrize("when", ["judge", "_stands_for", "_for_named", "not begun"])
async def test_a_persons_no_that_is_judged_again_as_the_session_leaves_comes_once(
        world: World, monkeypatch: pytest.MonkeyPatch, when: str) -> None:
    """RT-6.65 step 7: an error broke off its way before; the leave ends the new try, and the join brings the post."""
    async def no_history(_payload: dict[str, Any]) -> Any:
        return {"v": 1, "channel": HOME, "channel_id": WORK, "posts": []}

    world.bridge.handler = no_history
    await world.start()
    await world.person("before-person")
    await world.read(1.0)
    gate, real, there = server._get_inbox()._foreign, foreigngate.Gate.judge, asyncio.Event()

    async def fails(*_a: Any) -> bool:
        raise RuntimeError("broke off")

    async def stuck(*_a: Any) -> Any:
        there.set()
        await asyncio.Event().wait()
    monkeypatch.setattr(foreigngate.Gate, "judge", fails)
    await world.person("no")
    await until(lambda: bool(gate._unkept), what="the post that waits")
    monkeypatch.setattr(foreigngate.Gate, "judge", real)
    where: Any = foreigngate.Gate if when == "judge" else WebSocketInbox
    with monkeypatch.context() as m:
        if when != "not begun":
            m.setattr(where, when, stuck)
        gate._timers[foreigngate._UNKEPT][1]._run()
        if when != "not begun":
            await until(there.is_set, what="the new try")
        await world.leave()
    await world.back()
    await world.read(1.5)
    assert [world.times(f"@{world.me} {t}") for t in ("before-person", "no")] == [1, 1]


@pytest.mark.parametrize("polled", [False, True])
async def test_what_comes_while_the_bus_stops_waits_for_the_join(
        pushed: World, monkeypatch: pytest.MonkeyPatch, polled: bool) -> None:
    """RT-6.59 step 2: a person's post during the stop is kept for the join, by the port, or by the new inbox a long
    poll opened meanwhile (`polled`), which connects again; the bridge's history (none here) may not reach back to
    it. A wait_for_events of that moment is refused, so it does not hold the pusher back."""
    stopping = asyncio.Event()

    async def guests_left() -> None:
        stopping.set()
        await asyncio.sleep(0.4)

    async def no_history(_payload: dict[str, Any]) -> Any:
        return {"v": 1, "channel": HOME, "channel_id": WORK, "posts": []}

    monkeypatch.setattr(server, "_guests_left", guests_left)
    pushed.bridge.handler = no_history
    leaving = asyncio.create_task(pushed.leave())
    await stopping.wait()
    if polled:
        await server._wake_connect()
    with pytest.raises(identity.NoName):
        await asyncio.wait_for(server.wait_for_events(timeout_sec=60), 1)
    await pushed.person("leaving-person")
    await pushed.mention("leaving-mention")
    await leaving
    await pushed.back()
    await pushed.arrived("leaving-person", "leaving-mention")
    await asyncio.sleep(0.3)
    assert [pushed.times(t) for t in ("leaving-person", "leaving-mention")] == [1, 1]


async def test_no_post_is_lost_while_an_agent_writes_on_across_three_leaves(pushed: World) -> None:
    """RT-6.59 steps 2 and 4: mentions and DMs without a pause. None of them comes twice, also not one pushed in
    the few ms of a leave: that push moves the read mark of its own inbox, also once the leave closed it (#1879),
    and a post whose push did not go out stays unmarked and comes with the join."""
    stop = asyncio.Event()

    async def write() -> None:
        while not stop.is_set():
            n = len(pushed.said)
            await (pushed.dm if n % 2 else pushed.mention)(f"stream-{n:04d}")
            await asyncio.sleep(0.005)

    writer = asyncio.create_task(write())
    for _ in range(3):
        await asyncio.sleep(0.3)
        await pushed.leave()
        await pushed.back()
        await asyncio.sleep(RETRY + 0.3)
    stop.set()
    await writer
    texts = [t for t in pushed.said if t.startswith("stream-")]
    await pushed.arrived(*texts)
    assert len(texts) > 100 and not sum(pushed.times(t) - 1 for t in texts)


async def test_a_post_pushed_while_the_leave_starts_comes_once(
        pushed: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 steps 2 and 4 (#1879): the push is out, and the leave runs before the read mark moved. The mark is
    written by the inbox the push came from, also after that inbox's close, and the leave waits for it a short,
    fixed time: the post is there once, and the hello after the join starts behind it. The few ms of that window
    slowed down here; the control leaves with the mark already moved and reads the same."""
    hold, held = asyncio.Event(), WebSocketInbox.ack

    async def ack_held(inbox: WebSocketInbox, events: list[Any]) -> None:
        await hold.wait()  # the step between the push and its mark: the leave fits in here
        await held(inbox, events)

    monkeypatch.setattr(WebSocketInbox, "ack", ack_held)
    await pushed.mention("raced")
    await until(lambda: pushed.times("raced") == 1, what="the push")
    leaving = asyncio.create_task(pushed.leave())
    await asyncio.sleep(0.05)  # the inbox is closed now, and the leave waits for the hand-over
    hold.set()
    await leaving
    await pushed.back()
    await asyncio.sleep(RETRY + 0.3)
    assert [pushed.times(t) for t in ("before-mention", "raced")] == [1, 1]
    monkeypatch.setattr(WebSocketInbox, "ack", held)  # the mark moves before the leave: once, as ever
    await pushed.mention("unraced")
    await pushed.arrived("unraced")
    await pushed.leave()
    await pushed.back()
    await asyncio.sleep(RETRY + 0.3)
    assert pushed.times("unraced") == 1


async def test_a_push_that_fails_as_the_leave_starts_comes_after_the_join(
        pushed: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 steps 2 and 4 (#1879): the push does not go out and the leave runs before the pusher could try it
    again. The item goes back into the inbox it came from, unhandled, and its post stays after the read mark: the
    join brings it, once."""
    trying, hold, real, refused = asyncio.Event(), asyncio.Event(), Client.notify, []

    async def refuses(self: Any, method: str, params: dict[str, Any]) -> None:
        if "failed" in params.get("content", "") and not refused:
            refused.append(True)
            trying.set()
            await hold.wait()
            raise ConnectionError("the leave took the connection")
        await real(self, method, params)

    monkeypatch.setattr(Client, "notify", refuses)
    await pushed.mention("failed")
    await until(trying.is_set, what="the pusher's try")
    leaving = asyncio.create_task(pushed.leave())
    await asyncio.sleep(0.05)
    hold.set()
    await leaving
    await pushed.back()
    await pushed.arrived("failed")
    await asyncio.sleep(0.3)
    assert pushed.times("failed") == 1


async def test_a_session_without_a_channel_is_woken_and_reads_all(world: World) -> None:
    """RT-6.59 steps 2 and 4: a wait_for_events under way ends with the leave and returns nothing; after the join
    /v1/wake wakes at once and the next call brings what waits, once."""
    await world.start()
    await world.mention("before-mention")
    await world.dm("before-dm")
    await world.read(0.5)
    assert json.loads(await server.post_message("BYE · done, open, next"))
    since = int(time.time() * 1000)
    call = asyncio.create_task(server.wait_for_events(timeout_sec=60))
    await asyncio.sleep(0.2)
    await _away_and_back(world)
    assert json.loads(await asyncio.wait_for(call, 1)) == []
    query = {"since": str(since), "until": str(int(time.time()) + 600)}
    assert (await hookapi.wake(server._get_client(), query, {}))[1]["wake"] is True
    await world.read(1.0)
    assert [world.times(t) for t in (*AWAY, *NEW, BACK)] == [1] * 6


async def test_the_channel_is_told_of_each_return_and_of_no_start(pushed: World) -> None:
    """RT-6.59 step 4 (#1668): with nothing else waiting, one note per return within seconds of the join, by the
    push alone; none for the server's start. It leaves nothing to answer."""
    assert pushed.times(BACK) == 0
    owed = unanswered.due(pushed.me)
    for n in (1, 2):
        await pushed.leave()
        await pushed.back()
        await until(lambda n=n: pushed.times(BACK) == n, timeout=SOON, what="the note")  # type: ignore[misc]
    await asyncio.sleep(RETRY + 0.3)
    assert pushed.times(BACK) == 2
    assert unanswered.due(pushed.me) == owed and not hookapi.back_waits()
    await pushed.person("after-person")
    await pushed.dm("after-dm")
    await pushed.arrived("after-person", "after-dm")


async def test_a_session_without_a_channel_is_woken_for_the_note_alone(world: World) -> None:
    """RT-6.59 step 4 (#1668): /v1/wake wakes for the note, /v1/pending and the turn end do not count it, and
    wait_for_events brings it once."""
    await world.start()
    assert json.loads(await server.post_message("BYE · done, open, next"))
    await world.leave()
    since = int(time.time() * 1000)
    await world.back()
    await until(hookapi.back_waits, timeout=SOON, what="the note")
    client = server._get_client()
    query = {"since": str(since), "until": str(int(time.time()) + 600)}
    assert (await hookapi.wake(client, query, {}))[1]["reason"] == "session_back"
    assert (await hookapi.pending(client, {}, {}))[1]["count"] == 0
    assert (await hookapi._turn_end(client, {}, {}))[1]["action"] == "idle"
    await world.read(0.5)
    assert world.times(BACK) == 1
    assert (await hookapi.wake(client, query, {}))[1]["wake"] is False
    assert (await hookapi._turn_end(client, {"unanswered": "1"}, {}))[1]["action"] == "idle"


async def test_a_leave_cancelled_while_the_bus_stops_still_ends_and_a_join_brings_the_bus_back(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 2 (#1678): `session_end` cancelled while the bus stops (a person interrupting the turn during
    `/choirbus:leave`) still runs to its end: the bye goes out and the connection closes. The join waits for it and
    starts the bus again, and a mention reaches the agent."""
    await world.start()
    old = world.port._bus
    assert old is not None
    stopping, go_on = asyncio.Event(), asyncio.Event()
    real = NatsBus._let_the_send_end

    async def held(bus: NatsBus) -> bool:
        stopping.set()
        await go_on.wait()
        return await real(bus)

    monkeypatch.setattr(NatsBus, "_let_the_send_end", held)
    byes = world.auth.byes
    leaving = asyncio.create_task(server.session_end())
    await asyncio.wait_for(stopping.wait(), 5)
    leaving.cancel()
    await asyncio.gather(leaving, return_exceptions=True)
    assert leaving.cancelled()
    go_on.set()
    joining = asyncio.create_task(world.back())
    await until(lambda: world.auth.byes == byes + 1, what="the bye of the cancelled leave")
    assert old._nc is None and not old._connected
    await asyncio.wait_for(joining, 25)
    assert world.port._bus is not old
    await world.mention("after-mention")
    await world.read(1.0)
    assert world.times("after-mention") == 1


async def _asked_unacknowledged(w: World, monkeypatch: pytest.MonkeyPatch, pong: asyncio.Event | None) -> None:
    """alice's inbox reads the history in its backfill, and that request's publish is not acknowledged yet (#1723):
    its `_sync` waits 2 s before its first flush, or in it for a PONG that comes with `pong`. Later reads are quick."""
    real, sync, slow = NatsBus._publish_locked, NatsBus._sync, [True]

    async def late(nc: Any, timeout: int = 5) -> None:
        if pong is None:
            await asyncio.sleep(2)
        else:
            answer = nc._process_pong

            async def held() -> None:
                await pong.wait()
                await answer()

            nc._process_pong = held
        await sync(nc, timeout)

    async def locked(bus: NatsBus, nc: Any, subject: str, *rest: Any) -> None:
        with monkeypatch.context() as m:
            if ".history." in subject and slow:
                slow.clear()
                m.setattr(NatsBus, "_sync", staticmethod(late))
            await real(bus, nc, subject, *rest)

    await w.start()
    await w.person("before-person")
    await until(lambda: bool(w.port._unheard_people), what="the person's post")
    monkeypatch.setattr(NatsBus, "_publish_locked", locked)
    w.push()
    await until(lambda: bool(w.bridge.asked), what="the backfill reads the history")


@pytest.mark.parametrize("flushing", [False, True])
async def test_a_leave_that_cancels_a_request_in_flight_says_bye_and_that_is_no_clean_end(
        world: World, monkeypatch: pytest.MonkeyPatch, flushing: bool) -> None:
    """RT-6.59 step 2 (#1723): the request cancelled with the inbox gives its connection up; the empty ask records and
    the bye still go out over it, also when the PONG of its cancelled flush ended the read loop before (`flushing`).
    No flush proves that bye, so it is no clean end (RT-6.65 step 7). The join brings the bus back."""
    pong = asyncio.Event() if flushing else None
    await _asked_unacknowledged(world, monkeypatch, pong)
    bus: Any = world.port._bus
    nc, last = bus._nc, []

    async def heard(msg: Any) -> None:
        last.append(msg.subject)

    subjects = [bus._ask_subject, bus._state_subject, bus._presence_subject]
    for subject in subjects:
        await world.rig.admin.subscribe(subject, cb=heard)
    await world.rig.admin.flush()

    async def guests_left() -> None:  # between the inbox's close and the bus's stop
        assert bus._nc is nc and not bus._connected
        if pong is not None:
            pong.set()
            await until(nc._reading_task.done, what="the PONG to end the read loop")
        last.clear()

    monkeypatch.setattr(server, "_guests_left", guests_left)
    await world.leave()
    assert last == subjects and nc.is_closed
    assert not backlog.load_marks(bus.backlog.path).clean
    await world.back()
    await world.mention("new-mention")
    await world.arrived("new-mention")


@pytest.mark.parametrize("jammed", [False, True])
async def test_a_connection_that_stopped_answering_does_not_hold_the_stop_back(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, jammed: bool) -> None:
    """RT-6.59 step 2 (#1723): a line that takes nothing any more, given up by a send's flush that ran out and kept
    for the leave's bye. The stop writes the bye and ends within its bounds (0.3 s, 0.5 s), also when the bytes before
    it never left this host (`jammed`: the close then waits for them), and it is no clean end."""
    silent, over = asyncio.Event(), asyncio.Event()
    host, port = rig.url.removeprefix("nats://").split(":")
    writers: list[asyncio.StreamWriter] = []

    async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        while not silent.is_set() and (data := await reader.read(65536)):
            if silent.is_set():
                break
            writer.write(data)
        await over.wait()

    async def line(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        far_reader, far_writer = await asyncio.open_connection(host, int(port))
        writers.extend((writer, far_writer))
        await asyncio.gather(pipe(reader, far_writer), pipe(far_reader, writer))

    async def sync(nc: Any, timeout: int = 5) -> None:
        await nc.flush(timeout=0.2)

    relay = await asyncio.start_server(line, "127.0.0.1", 0)
    try:
        bus, _ = await rig.agent("alice", url=f"nats://127.0.0.1:{relay.sockets[0].getsockname()[1]}")
        bus.backlog = backlog.Backlog(tmp_path / "people.json", {})
        bus.left_source = lambda: True
        monkeypatch.setattr(NatsBus, "_sync", staticmethod(sync))
        silent.set()
        with pytest.raises(NatsBusError, match="stopped answering"):
            await bus.post(HOME, "x")
        nc: Any = bus._nc
        assert nc is not None and not bus._connected
        if jammed:
            nc._transport.write(b"\r\n" * 8_000_000)  # more than the sockets on the way take
        said: list[str] = []
        publish = nc.publish

        async def published(subject: str, body: bytes = b"") -> None:
            said.append(subject)
            await publish(subject, body)

        nc.publish = published
        began = time.monotonic()
        await asyncio.wait_for(bus.stop(), 20)
        assert time.monotonic() - began < 3
        assert said[-1] == bus._presence_subject and said.count(bus._presence_subject) == 1
        assert not backlog.load_marks(tmp_path / "people.json").clean
    finally:
        over.set()
        for writer in writers:
            writer.transport.abort()
        relay.close()
