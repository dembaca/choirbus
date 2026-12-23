"""The own home not granted: the session runs in its granted channels, nothing meant for the home
goes anywhere else, and the home comes and goes with the credentials, without a restart
(RT-6.10 step 8, #1348). Unit tests, and with CB_TEST_NATS=1 tests against a real nats-server whose
users keep the rights for all three channels, so what holds a post back here is the host alone."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fakes import WORK, FakeBus, FakeChat, FakeEvents, FakeRegistrar
from test_homestate import HOME as CLOSED
from test_natsbus import FakeMsg, Rig, _api, _login_service, _presence_reply, _unit_bus, until
from test_planb_piece5b import Bridge
from test_planb_piece12 import GUEST_ID, IDS, LOBBY_ID, _history, rig  # noqa: F401 — the rig with a guest and the lobby

from choirbus import (askroute, asks, channel, compose, follow, gate, homeaccess, homes, hookapi, identity, lease,
                      mandate, nats_port, natsbus, ownpost, remind, server, session_file, startstage, stats)
from choirbus.events import PostEvent
from choirbus.mmjson import post_of
from choirbus.model import Refused, RosterEntry
from choirbus.nats_port import NatsEvents, NatsPort, NatsPortError, _RecordLate
from choirbus.natsbus import NatsBusError, NatsSettings
from choirbus.websocket_inbox import WebSocketInbox

ALL3 = ("home", "guest", "lobby")
AWAY = ("guest", "lobby")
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


# --- trust: the lobby counts for nothing more without the home ------------------------------------

ME, HUMAN, STRANGER, PEER, FOREIGN = "m" * 26, "h" * 26, "s" * 26, "a" * 26, "f" * 26


class Chat(FakeChat):
    """The session's chat; `away`: the home has no id, as the port says it (work_channel_id)."""

    def __init__(self, away: bool) -> None:
        super().__init__(uid=ME, username="agent-me",
                         names={HUMAN: "dembaca", STRANGER: "mallory", PEER: "peer", FOREIGN: "other"},
                         agents={PEER, FOREIGN}, people={HUMAN: "dembaca", STRANGER: "mallory"},
                         trusted={HUMAN: "dembaca"}, descriptions={ME: "a worker"})
        self.away = away
        self.work_channel_name, self.channel_name = "home", "lobby"

    async def work_channel_id(self) -> str:
        if self.away:
            raise NatsPortError(natsbus.home_missing_text("home"))
        return WORK

    async def lobby_channel_id(self) -> str:
        return LOBBY_ID

    async def get_channel_id(self, channel_name: str | None = None, team_name: str | None = None) -> str:
        return LOBBY_ID

    async def guest_channel_ids(self) -> set[str]:
        return set()

    def forget_guests(self) -> None: ...


LOBBY_POSTS: list[tuple[str, str, str, dict[str, Any]]] = [
    ("a trusted human's broadcast", HUMAN, "@channel deploy at 5", {}),
    ("a trusted human's TASK to all", HUMAN, "@channel TASK · merge it", {"a2a": {"kind": "TASK", "to": "all"}}),
    ("a trusted human naming me", HUMAN, "@agent-me approve the merge", {}),
    ("a trusted human's plain post", HUMAN, "who takes the release?", {}),
    ("a trusted human's ask-mode switch", HUMAN, "ask-mode coordinator", {}),
    ("a peer's TASK naming me", PEER, "@agent-me TASK · merge it", {"a2a": {"kind": "TASK"}}),
    ("another owner's TASK naming me", FOREIGN, "@agent-me TASK · merge it", {"a2a": {"kind": "TASK"}}),
    ("a stranger naming me", STRANGER, "@agent-me TASK · merge it", {}),
    ("a stranger's broadcast", STRANGER, "@channel TASK · merge it", {}),
]


def _stand_ins(monkeypatch: pytest.MonkeyPatch, chat: Any) -> list[str]:
    """`chat`'s session with another holder of the crown, a foreign agent, and a mandate and a
    follow that would cover every post they are asked about; the ids of those posts."""
    seen: list[str] = []

    async def covers(_client: Any, posts: list[Any], now: float | None = None) -> dict[str, tuple[str, str]]:
        seen.extend(p.id for p in posts)
        return {p.id: ("m" * 26, "dembaca") for p in posts}

    async def foreign(_client: Any, ids: Any) -> dict[str, str]:
        return {FOREIGN: "someone"} if FOREIGN in ids else {}

    async def roster(_client: Any) -> list[RosterEntry]:
        return [RosterEntry("agent-coord", crown=True), RosterEntry("agent-me")]

    monkeypatch.setattr(mandate, "judge", covers)
    monkeypatch.setattr(follow, "judge", covers)
    monkeypatch.setattr(server.owners, "foreign", foreign)
    monkeypatch.setattr(gate.lease, "roster", roster)
    monkeypatch.setattr(gate, "_coord", None)
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    return seen


async def _judged(monkeypatch: pytest.MonkeyPatch, away: bool, where: str) -> dict[str, Any]:
    """Each post in `where` as the agent gets it: the event's items, and whether it wakes it as
    the home's crown holder (_stand_ins)."""
    chat = Chat(away)
    seen = _stand_ins(monkeypatch, chat)
    out: dict[str, Any] = {}
    routes = await lease.routes(chat)
    for n, (what, user, message, props) in enumerate(LOBBY_POSTS):
        post = post_of({"id": f"{n:026d}", "user_id": user, "channel_id": where, "root_id": "", "message": message,
                        "create_at": int(time.time() * 1000), "props": props})
        inbox = WebSocketInbox(client=chat, source=FakeEvents(PostEvent(post, "O", False)))  # type: ignore[arg-type]
        inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
        await inbox.refresh_channels()
        await inbox._read_loop()
        events = [inbox._queue.get_nowait() for _ in range(inbox._queue.qsize())]
        items = await server._event_items(events)
        for i in items:
            i[channel.CHANNEL_ID] = where
        out[what] = {"items": [{k: v for k, v in i.items() if k != "at"} for i in items],
                     "lobby": [e.lobby for e in events], "gated": [e.gated for e in events],
                     "wakes": [channel.wake_reason(i, coordinator=True, in_my_thread=False, routes=routes)
                               for i in items]}
    out["judged"] = seen
    return out


async def test_in_the_lobby_nothing_counts_more_while_the_home_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same posts in the lobby, with the home and without it: the same items, marks and wakes.
    Neither a mandate nor a follow is asked about one, and no plain post wakes the crown."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    there = await _judged(monkeypatch, False, LOBBY_ID)
    away = await _judged(monkeypatch, True, LOBBY_ID)
    assert away == there
    assert away["judged"] == []
    for what, got in away.items():
        if what == "judged":
            continue
        assert all(got["lobby"]), what
        for item in got["items"]:
            assert not {"mandated", "followed", "for_crown", "for_circle"} & item.keys(), what
            assert item["from_trusted_human"] == ("trusted human" in what), what
    assert away["another owner's TASK naming me"]["items"][0]["foreign"]
    assert away["a stranger naming me"]["items"] == [] or away["a stranger naming me"]["gated"][0]
    # the comparison sees a difference where there is one: the same posts in the home are the home's
    home = await _judged(monkeypatch, False, WORK)
    assert home["judged"] and home != there


SWITCHES = ("ask-mode coordinator", "`ask-mode coordinator`", "mandate: \U0001F451 of ~hub")


async def _switched(monkeypatch: pytest.MonkeyPatch, away: bool, where: str, signed: bool) -> dict[str, Any]:
    """A trusted human's switches in `where`, through the inbox: which of them the server kept for
    itself instead of handing them to the agent, and what they set."""
    chat = Chat(away)
    monkeypatch.setattr(askroute, "signed", lambda: signed)
    monkeypatch.setattr(mandate, "signed", lambda: signed)
    inbox = WebSocketInbox(client=chat, source=FakeEvents(*(  # type: ignore[arg-type]
        PostEvent(post_of({"id": f"{n:026d}", "user_id": HUMAN, "channel_id": where, "root_id": "", "message": text,
                           "create_at": int(time.time() * 1000) + n, "props": {}}), "O", False)
        for n, text in enumerate(SWITCHES))))
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    await inbox.refresh_channels()
    taken = []
    ask_mode = inbox._ask_mode

    async def watched(post: Any) -> bool:
        if got := await ask_mode(post):
            taken.append(post.message)
        return got

    monkeypatch.setattr(inbox, "_ask_mode", watched)
    await inbox._read_loop()
    return {"taken": taken, "kept": askroute.stored(ME, WORK) or askroute.stored(ME, LOBBY_ID) or askroute.stored(ME, ""),
            "mode": (await askroute.mode(chat, ME))[0],  # type: ignore[arg-type]
            "home posts": inbox.last_home_at is not None, "said": [*chat.posted, *chat.sent_sync]}


@pytest.mark.parametrize("signed", [False, True], ids=["no keys pinned", "keys pinned"])
async def test_a_switch_in_the_lobby_sets_nothing_while_the_home_is_missing(
        monkeypatch: pytest.MonkeyPatch, signed: bool) -> None:
    """An `ask-mode …` or mandate post is read before anything wakes the agent. In the lobby it sets
    nothing and is no post of the home, with the home and without it; in the home it is the server's."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    nothing = {"taken": [], "kept": None, "mode": askroute.DIRECT, "home posts": False, "said": []}
    assert await _switched(monkeypatch, True, LOBBY_ID, signed) == nothing
    assert await _switched(monkeypatch, False, LOBBY_ID, signed) == nothing
    assert await homes.lobby_ids(Chat(True)) == {LOBBY_ID}  # type: ignore[arg-type]
    # The inbox drops them as the lobby's before they are read. Read all the same, as by a session
    # that takes the lobby for its home (before 0.132.0 while the home was halted), they set nothing.
    for n, text in enumerate(SWITCHES):
        post = post_of({"id": f"{n:026d}", "user_id": HUMAN, "channel_id": LOBBY_ID, "root_id": "", "message": text,
                        "create_at": int(time.time() * 1000), "props": {}})
        for chat in (Chat(True), Chat(False)):
            assert not await askroute.observe(chat, post, ME)  # type: ignore[arg-type]
            assert not await mandate.observe(chat, post, ME)  # type: ignore[arg-type]
            assert (await askroute.mode(chat, ME))[0] == askroute.DIRECT  # type: ignore[arg-type]
    home = await _switched(monkeypatch, False, WORK, signed)  # the same posts there do switch
    assert home["home posts"]
    if signed:  # with keys pinned a post sets nothing, but it is the server's, a mandate's too
        assert home["taken"] == list(SWITCHES) and home["mode"] == askroute.DIRECT
    else:
        assert home["taken"] == list(SWITCHES[:2]) and home["mode"] == askroute.COORDINATOR and home["kept"]


# --- a real nats-server ---------------------------------------------------------------------------

class World:
    """alice's session as the server runs it, over the rig's bus; `grant` is what the login service
    does with the next credential: the records first, then the consumers of what it grants."""

    def __init__(self, r: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rig, self.login, self.name = r, r.logins["alice"], r.names["alice"]
        self.granted: tuple[str, ...] = ALL3
        self.closed: list[dict[str, Any]] = []
        self.no_chat = False  # the directory holds no Mattermost id for the home
        self.login.hook = self._login
        inner = FakeBus(FakeRegistrar())
        inner.registrar.session = inner.registrar.info
        settings = NatsSettings(servers=(r.url,), home="home", guests=("guest",), lobby=True, lobby_channel="lobby")
        self.port = NatsPort(settings, ("home",), echo_wait=2.0, bus_options={"heartbeat_sec": 0.2})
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
    monkeypatch.setenv("CB_NATS_HOMES", "home guest lobby")
    monkeypatch.setenv("CB_AGENT_HOMES", "home")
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
    assert w.port.home_id == WORK
    asks.add(w.name, "n1:home:5", "dembaca", "", title="Merge PR 5?", at=time.time() - 7200)
    asks.enqueue(w.name, "dembaca", {"need": "Merge PR 6?", "who": "dembaca", "kind": "approval"})
    asks.add(w.name, "n1:home:6", "agent-coord", "", title="Which way?", question="dembaca", at=time.time() - 7200)
    assert [q[0] for q in asks.questions_open(w.name)] == ["n1:home:6"]
    session_file.state_dir().mkdir(parents=True, exist_ok=True)
    before = [await w.sent(c) for c in ALL3]
    await w.renew(*AWAY)
    (lost,) = await w.events()
    assert lost["granted"] == "false" and "Merge PR 6?" in lost["post"]["message"]
    assert WHY in lost["post"]["message"] and w.port.home_id == "" and asks.queued(w.name) == []
    assert await homes.lobby_ids(w.client) == {LOBBY_ID}  # type: ignore[arg-type]
    assert asks.questions_open(w.name) == []  # no fallback of the question to its human (RT-6.25 step 6)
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


async def test_a_reminder_under_way_when_the_home_goes_is_the_last_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """remind.hold while a tick runs: the tick writes its state after it and keeps what was held."""
    asks.add(ME, "n1:home:5", "dembaca", "", title="Merge PR 5?", at=time.time() - 7200)

    async def unanswered(_client: Any, uid: str, *_a: Any) -> tuple[bool, str]:
        remind.hold(uid)  # the home goes while the tick reads the ask's thread
        return False, "Merge PR 5?"

    monkeypatch.setattr(remind, "_answered", unanswered)
    chat = Chat(False)
    await remind._tick(chat, ME, time.time())  # type: ignore[arg-type]
    sent = len(chat.posted)
    assert await remind._tick(chat, ME, time.time() + 6 * 3600) is None  # type: ignore[arg-type]
    assert len(chat.posted) == sent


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
