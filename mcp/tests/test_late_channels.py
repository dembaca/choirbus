"""A guest channel or the lobby granted, or no longer granted, by a later credential: the running session
follows without a restart, with its home and without it (RT-6.10 step 8, #1423). With CB_TEST_NATS=1
against a real nats-server; the login service's part is test_home_access.World's."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import pytest
from fakes import WORK
from test_home_access import World
from test_home_verdict import SmallBus, _directory
from test_homestate import HOME as CLOSED
from test_natsbus import Rig, _login_service, _unit_bus, until
from bridge_rig import GUEST_ID, IDS, LOBBY_ID, _history, rig  # noqa: F401 — the live fixture
from bridge_rig import Bridge, _post

from choirbus import arrival, channel, homeaccess, identity, lease, natsbus, nats_port, server, startstage, unread, watermark
from choirbus.nats_port import NatsPort
from choirbus.natsbus import NatsSettings

MISSING = "access to your home ~home is missing"
OFF = "this session is off the bus"


class Late(World):
    """World, whose login service deletes the consumers of every channel it no longer grants, and lists
    channels nobody asked for as well (`beside`)."""

    beside: dict[str, str] = {}
    no_ids: tuple[str, ...] = ()  # granted, but the directory holds no chat id for them
    history: Callable[[dict[str, Any]], Any] = staticmethod(_history)  # the bridge's, for people's posts
    between: Callable[[], Any] | None = None  # what happens once the consumers are made, before the records

    async def _login(self, call: int) -> None:
        """World's, the records first; with `between` in the login service's own order: the consumers, then
        the records, both before it answers the login."""
        if self.between is not None:
            bus: Any = self.port._bus
            await _login_service(self.rig.admin, self.name, list(self.granted), bus.since())
            await self.between()
        for ch in ("guest", "lobby"):
            if ch not in self.granted:
                for kind in ("ch", "hu"):
                    await self.rig.admin.request(f"$JS.API.CONSUMER.DELETE.BUS.{self.name}_{kind}_{ch}", b"", timeout=5)
        await super()._login(call)
        if self.beside or self.no_ids:
            await self.rig.admin.publish(f"presence.directory.{self.name}.v1", json.dumps(
                {"v": 1, "agent": self.name, "iat": 1, "exp": 2 ** 40,
                 "channels": {c: "" if c in self.no_ids else IDS[c] for c in self.granted} | self.beside}).encode())
            await self.rig.admin.flush()

    async def others(self, n: int = 1) -> list[tuple[str, str]]:
        """The next `n` events, all of guests or the lobby: (channels, granted)."""
        return [(e["channels"], e["granted"]) for e in await self.events(n)]

    async def quiet(self) -> None:
        """No event waits, also after what a renewal started has run."""
        await asyncio.sleep(0.3)
        assert not self.inbox.waits(homeaccess.KIND)

    async def bob_says(self, where: str, text: str) -> None:
        await self.rig.admin.publish(f"bus.ch.{where}.{self.rig.names['bob']}",
                                     natsbus.encode(natsbus.Message("post", text), "x_"))
        await self.rig.admin.flush()

    async def me(self) -> str:
        return "@" + (await identity.self_me(self.client)).username  # type: ignore[arg-type]

    async def heard(self, n: int = 1) -> list[str]:
        """The texts of the next `n` posts the agent gets, and that no other waits."""
        out: list[str] = []
        while len(out) < n:
            got = await asyncio.wait_for(self.inbox.take(timeout_sec=5, max_events=10), 8)
            assert got, f"only {out} came"
            self.inbox._release(got)
            posts = [e.post for e in got if e.kind != homeaccess.KIND]
            for p in posts:
                self.inbox.handled(p)
            out += [p.message for p in posts]
        more = await self.inbox.take(timeout_sec=0.3, max_events=10)
        assert [e.post.message for e in more] == []
        return out


@pytest.fixture
async def make(rig: Rig, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> AsyncIterator[Callable[..., Late]]:  # noqa: F811
    """`make(guests, lobby)`: a session that asks for them."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr("choirbus.arrival.AUTO_HELLO_SEC", 60.0)
    monkeypatch.setattr(server, "_hello", {})
    monkeypatch.setattr(server, "_announce_called", False)
    arrival.reset()
    worlds: list[Late] = []

    def one(guests: tuple[str, ...] = ("guest",), lobby: str = "lobby") -> Late:
        monkeypatch.setenv("CB_AGENT_HOMES", " ".join(("home", *guests)))
        monkeypatch.setenv("CB_AGENT_LOBBY", lobby) if lobby else monkeypatch.delenv("CB_AGENT_LOBBY", raising=False)
        worlds.append(Late(rig, monkeypatch, guests=guests, lobby=lobby))
        return worlds[-1]

    try:
        async with Bridge(rig, lambda payload: worlds[-1].history(payload)):
            yield one
    finally:
        for t in list(server._background):
            t.cancel()
        for w in worlds:
            await w.inbox.close()
            await w.port.stop()
        arrival.reset()
        lease.use_nats("", None)
        identity.reset()


async def _posts_to(w: Late, where: str) -> None:
    done = json.loads(await server.post_message("here", channel_id=f"~{where}"))
    assert done["id"].startswith(f"n1:{where}:"), done


# --- with the home ------------------------------------------------------------------------------------

@pytest.mark.parametrize(("late", "there"), [("guest", "lobby"), ("lobby", "guest")])
async def test_one_granted_later_is_used_at_the_next_credential(make: Any, late: str, there: str) -> None:
    """RT-6.10 step 8: id, inbox, membership, start stage and one event; nothing said before is new."""
    w = make()
    await w.start("home", there)
    bus: Any = w.port._bus
    await until(lambda: f"~{late}" in startstage.line(), what="the start report")
    assert "but not granted to it now" in await server.post_message("x", channel_id=f"~{late}")
    await w.bob_says(late, f"{await w.me()} before the grant")
    tell, line_then = cast(Any, w.port.on_others), []

    async def on_others(came: dict[str, str], went: dict[str, str]) -> None:
        line_then.append(startstage.line())
        await tell(came, went)

    w.port.on_others = on_others
    await w.renew("home", "guest", "lobby")
    (event,) = await w.events()
    assert len(line_then) == 1 and f"~{late}" not in line_then[0]  # bus_info is right once the agent is told
    assert (event["channels"], event["granted"]) == (late, "true") and "home" not in event
    assert f"~{late}" in event["post"]["message"] and event["from_trusted_human"] is False
    assert IDS[late] in w.inbox.watched_channel_ids
    assert (IDS[late] in w.inbox.guest_channel_ids) is (late == "guest")
    assert w.inbox.lobby_channel_ids == {LOBBY_ID}
    await until(lambda: bus.is_member(late, w.name), what="the membership")
    await until(lambda: startstage.current() == [], what="the start report cleared")
    await _posts_to(w, late)
    await w.bob_says(late, f"{await w.me()} after the grant")
    assert await w.heard() == [f"{await w.me()} after the grant"]
    assert w.port.home_id == WORK and w.port._extra_ids() == {"guest": GUEST_ID, "lobby": LOBBY_ID}


async def test_the_joined_line_goes_out_in_a_guest_that_came_and_never_twice(make: Any) -> None:
    """RT-6.22 step 9: once per grant; the lobby gets none; one that went gets no `left`."""
    w = make()
    await w.start("home")
    await w.renew("home", "guest", "lobby")
    await w.others()
    await until(lambda: arrival._joined == {GUEST_ID}, what="the line")
    assert [await w.sent(c) for c in ("guest", "lobby")] == [1, 0]
    await asyncio.gather(arrival.guests_joined(w.client, "home"), arrival.guests_joined(w.client, "home"))
    assert await w.sent("guest") == 1
    await w.renew("home", "lobby")
    await w.others()
    assert arrival._joined == set()


async def test_the_line_is_not_said_twice_while_the_first_is_on_its_way(make: Any) -> None:
    w = make()
    await w.start("home", "guest")
    await asyncio.gather(arrival.guests_joined(w.client, "home"), arrival.guests_joined(w.client, "home"))
    assert await w.sent("guest") == 1


async def test_a_line_that_goes_out_as_the_guest_goes_is_said_again_at_its_return(make: Any) -> None:
    w = make()
    await w.start("home", "guest")
    arrival.reset()
    post, sent = w.client.post, asyncio.Event()

    async def slow(*a: Any, **kw: Any) -> Any:
        sent.set()
        await asyncio.sleep(0.2)
        return await post(*a, **kw)

    w.client.post = slow
    task = asyncio.create_task(arrival.guests_joined(w.client, "home"))
    await sent.wait()
    arrival.lost([GUEST_ID])
    assert await task == [] and arrival._joined == set()
    assert await arrival.guests_joined(w.client, "home") == [GUEST_ID]


async def test_only_a_channel_of_the_settings_comes(make: Any) -> None:
    """The record alone gives nothing: a channel the session does not ask for stays none of its own."""
    w = make(guests=(), lobby="")
    await w.start("home")
    w.beside = {"guest": GUEST_ID, "lobby": LOBBY_ID}
    await w.renew("home")
    bus: Any = w.port._bus
    await until(lambda: "guest" in (bus.channel_ids() or {}), what="the record")
    await w.quiet()
    assert await w.port.resolve() == {"home": WORK} and w.port.others() == [] and bus.other_grants == {}
    assert w.inbox.watched_channel_ids == {WORK}
    assert "unknown channel" in await server.post_message("x", channel_id="~guest")


async def test_one_no_longer_granted_goes_and_its_return_replays_nothing(make: Any) -> None:
    """Withdrawn: told, refused, off the lists. Granted again: what was said meanwhile is not new, and
    neither is what was read before."""
    w = make()
    await w.start("home", "guest", "lobby")
    bus: Any = w.port._bus
    await w.bob_says("guest", f"{await w.me()} read")
    assert await w.heard() == [f"{await w.me()} read"]
    assert bus.since()["guest"][0] > 0
    lane = f"{GUEST_ID}{watermark.NATS_LANE}"
    read = watermark.read(w.name)[lane]
    assert read.post_id.startswith("n1:guest:")
    await w.renew("home", "lobby")
    (event,) = await w.events()
    assert (event["channels"], event["granted"]) == ("guest", "false")
    assert "refused" in event["post"]["message"] and OFF not in event["post"]["message"]
    assert GUEST_ID not in w.inbox.watched_channel_ids and "guest" not in bus.since()
    assert "but not granted to it now" in await server.post_message("x", channel_id="~guest")
    gone = watermark.read(w.name)[lane]
    assert gone.at >= read.at and gone.post_id == "-"  # a server started later asks for nothing from before
    assert "guest" not in nats_port._since_from_read_mark(w.name, {"guest"})
    await w.bob_says("guest", f"{await w.me()} meanwhile")
    await w.renew("home", "guest", "lobby")
    assert await w.others() == [("guest", "true")]
    assert watermark.read(w.name)[lane].at >= gone.at
    assert await unread.channels(w.client, w.inbox.watched_channel_ids, {GUEST_ID}) == []
    await w.bob_says("guest", f"{await w.me()} again")
    assert await w.heard() == [f"{await w.me()} again"]


@pytest.mark.parametrize("person", [False, True], ids=["agent", "person"])
async def test_a_post_on_its_way_at_the_loss_does_not_move_the_read_mark_back(
        make: Any, monkeypatch: pytest.MonkeyPatch, person: bool) -> None:
    """RT-6.10 step 8: the inbox takes it after the channel went. It is read, but a server started later
    starts at the loss, not before that post; one of after the return holds the mark as always (#213)."""
    w = make()
    await w.start("home", "guest", "lobby")
    lane = GUEST_ID if person else f"{GUEST_ID}{watermark.NATS_LANE}"
    text, held, free, gate = f"{await w.me()} on its way", asyncio.Event(), asyncio.Event(), w.inbox._departed

    async def slow(event: Any) -> None:
        if event.post.message == text:
            held.set()
            await free.wait()
        await gate(event)

    async def open_gate(*_: Any) -> None:
        """Both authors are trusted: a gated post holds no mark."""

    monkeypatch.setattr(w.inbox, "_departed", slow)
    monkeypatch.setattr(w.inbox, "_gate", open_gate)
    if person:
        await w.port._on_person(natsbus.PersonEvent(
            "guest", "dembaca", 1, time.time(), natsbus.PersonMessage("post", "m" * 26, "dembaca", text)))
    else:
        await w.bob_says("guest", text)
    await asyncio.wait_for(held.wait(), 10)
    await w.renew("home", "lobby")
    await until(lambda: lane in watermark.read(w.name), what="the mark at the loss")
    gone = watermark.read(w.name)[lane]
    puts: list[Any] = []
    put = w.inbox._queue.put_nowait
    monkeypatch.setattr(w.inbox._queue, "put_nowait", lambda e: (puts.append(e), put(e))[1])
    free.set()
    await until(lambda: any(e.post.message == text for e in puts), what="the post in the inbox")
    assert watermark.read(w.name)[lane] == gone
    assert "guest" not in nats_port._since_from_read_mark(w.name, {"guest"})
    await w.renew("home", "guest", "lobby")
    await until(lambda: watermark.read(w.name)[lane].at > gone.at, what="the mark at the return")
    back = watermark.read(w.name)[lane].at
    watermark.advance(w.name, lane, "", back + 1000)
    watermark.hold(w.name, lane, back + 500, "m" * 26 if person else "n1:guest:9")
    assert watermark.read(w.name)[lane] == (("-" if person else "n1:guest:8"), back + 499)


@pytest.mark.parametrize("lost", [False, True], ids=["renewal", "lost connection"])
async def test_a_post_between_the_consumers_and_the_record_comes_once(make: Any, lost: bool) -> None:
    """The login service makes the consumers first and writes the records then: what is said in between
    is of after the grant, and on the new connection it comes before the record that names its channel."""
    w = make()
    await w.start("home", "lobby")
    await w.bob_says("guest", f"{await w.me()} before the grant")
    w.between = lambda: w.bob_says("guest", f"{me} between")
    me, bus = await w.me(), cast(Any, w.port._bus)
    on_presence = bus._on_presence

    async def later(msg: Any) -> None:
        """The records are read after the post: they come from another stream."""
        await asyncio.sleep(0.2)
        await on_presence(msg)

    bus._on_presence = later
    if lost:
        w.granted, old = ("home", "guest", "lobby"), bus._nc
        bus._wake.set()  # not planned: the supervisor takes it as a loss
        await until(lambda: bus._nc is not old and bus.connected and bus.synced, timeout=15, what="the new connection")
    else:
        await w.renew("home", "guest", "lobby")
    assert await w.heard() == [f"{me} between"]
    w.between, bus._on_presence = None, on_presence
    await w.renew("home", "guest", "lobby")
    await w.bob_says("guest", f"{me} later")
    assert await w.heard() == [f"{me} later"]


async def test_a_persons_old_post_is_not_new_either(make: Any) -> None:
    """People's posts are read back through the bridge, a day of them: only what came after the grant counts."""
    w = make()
    me, now = "", int(time.time() * 1000)
    old, new = "a" * 26, "b" * 26

    def history(payload: dict[str, Any]) -> Any:
        out = _history(payload)
        if payload["channel"] == "guest" and "thread" not in payload:
            out["posts"] = [_post(old, message=f"{me} old", anchor="dembaca", create_at=now - 600_000) | {"channel_id": GUEST_ID},
                            _post(new, message=f"{me} new", anchor="dembaca", create_at=int(time.time() * 1000) + 500)
                            | {"channel_id": GUEST_ID}]
        return out

    await w.start("home")
    me, w.history = await w.me(), history
    await w.renew("home", "guest")
    await w.others()
    w.port._people_post_at["guest"] = int(time.time() * 1000) + 500  # as a person's live post dates the row
    rows = await unread.channels(w.client, w.inbox.watched_channel_ids, {GUEST_ID})
    assert [p.id for r in rows for p in r.posts] == [new]


async def test_the_replay_of_a_gap_starts_at_the_grant_not_before(make: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.42 step 12: the bridge's signal came back after the return; the gap it replays is no older."""
    w = make()
    await w.start("home", "guest")
    asked: list[int] = []

    async def replay(_ch: str, since: int, _tries: int) -> None:
        asked.append(since)

    monkeypatch.setattr(w.port, "_replay", replay)
    await w.renew("home")
    await w.renew("home", "guest")
    await w.others(2)
    w.port._start_replay("guest", 1000, 3)
    await until(lambda: asked, what="the replay")
    assert asked == [w.port._came_at["guest"]] and asked[0] > w.port._born_ms


async def test_a_guest_in_use_stays_when_its_chat_id_goes(make: Any) -> None:
    """As the home does: its owner turned Mattermost off for it, the login service still grants it."""
    w = make()
    await w.start("home", "guest", "lobby")
    w.no_ids = ("guest",)
    await w.renew("home", "guest", "lobby")
    await w.quiet()
    await _posts_to(w, "guest")


# --- without the home ---------------------------------------------------------------------------------

async def _off_the_bus(make: Any) -> Late:
    """A session whose home has no Mattermost channel yet, and that was granted nothing else."""
    w: Late = make()
    w.no_chat = True
    await w.start("home")
    assert [e["granted"] for e in await w.events()] == ["false"]
    assert not w.port.started and OFF in (await server.bus_info_dict())["reason"]
    return w


@pytest.mark.parametrize("late", ["guest", "lobby"])
async def test_a_session_off_the_bus_comes_on_by_a_guest_or_the_lobby(make: Any, late: str) -> None:
    """The grant alone brings it on the bus, in that channel; what is the home's stays refused."""
    w = await _off_the_bus(make)
    await w.renew("home", late)
    assert await w.others() == [(late, "true")]
    assert w.port.started and w.port.alone() == "" and w.port.home_id == ""
    info = await server.bus_info_dict()
    assert info["on_bus"] is True and OFF not in info["reason"] and "no Mattermost channel yet" in info["reason"]
    await until(lambda: OFF not in startstage.line(), what="the start report")
    assert "granted channels" in startstage.line()
    await _posts_to(w, late)
    assert "no Mattermost channel yet" in await server.post_message("x")  # the home's stays the home's


@pytest.mark.parametrize("late", ["guest", "lobby"])
async def test_a_session_whose_last_channel_goes_is_off_the_bus_again(make: Any, late: str) -> None:
    w = await _off_the_bus(make)
    await w.renew("home", late)
    await w.others()
    assert w.port.started
    await w.renew("home")
    (event,) = await w.events()
    assert (event["channels"], event["granted"]) == (late, "false") and OFF in event["post"]["message"].lower()
    info = await server.bus_info_dict()
    assert not w.port.started and info["on_bus"] is False and OFF in info["reason"]
    assert server._status_conn(w.client) == ("off", "home")


async def test_the_home_and_a_guest_change_places(make: Any) -> None:
    """The home halted in the credential that brings the guest, and the other way round: each is told
    once, no read of the ids in between fails, and the lobby's posts go on."""
    w = make()
    await w.start("home", "lobby")
    w.closed = [CLOSED | {"channel": "home"}]
    await w.renew("guest", "lobby")
    events = await w.events(2)
    assert {(e.get("channels") or e["home"], e["granted"]) for e in events} == {("guest", "true"), ("home", "false")}
    assert w.port._shut() == w.port._ids_shut == {"home"} and w.port.home_id == ""
    assert await w.port.resolve() == {"guest": GUEST_ID, "lobby": LOBBY_ID}
    await _posts_to(w, "lobby")
    w.closed = []
    await w.renew("home", "lobby")
    events = await w.events(2)
    assert {(e.get("channels") or e["home"], e["granted"]) for e in events} == {("guest", "false"), ("home", "true")}
    assert await w.port.resolve() == {"home": WORK, "lobby": LOBBY_ID} and w.port.home_id == WORK
    await w.quiet()


async def test_two_renewals_in_quick_succession_end_in_the_last_ones_state(make: Any) -> None:
    w = make()
    await w.start("home", "lobby")
    await w.renew("home", "guest")
    await w.renew("home", "lobby")
    await until(lambda: w.port._extra_ids() == {"lobby": LOBBY_ID}, what="the last record")
    await until(lambda: w.port._others_was == {"lobby": LOBBY_ID}, what="the change taken")
    async with asyncio.timeout(10), w.port._others_lock:
        pass  # the changes taken are told in order under this lock: the last one is in the inbox now
    last: dict[str, str] = {}  # each change told, or both of a channel passed over: the last word is right
    for e in await w.inbox.take(timeout_sec=1, max_events=10):
        last[str(e.raw["channels"])] = str(e.raw["granted"])
    assert last.get("lobby", "true") == "true" and last.get("guest", "false") == "false"
    await until(lambda: w.inbox.watched_channel_ids == {WORK, LOBBY_ID}, what="the inbox's lists")
    await _posts_to(w, "lobby")


# --- the pieces ---------------------------------------------------------------------------------------

def _late_port(ids: dict[str, str], others: dict[str, str] | None) -> tuple[NatsPort, Any]:
    port = NatsPort(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=("guest",)), ("home",))
    bus: Any = SmallBus(ids, natsbus.HOME_GRANTED)
    bus.other_grants = others
    port.use_bus(bus)
    return port, bus


async def test_a_record_read_before_the_home_is_judged_moves_nothing_yet() -> None:
    """The home closes in the record that brings the guest: until the bus judged both, the ids stay as
    they were, and a read of them does not fail for the home that is not in the record any more."""
    port, bus = _late_port({"home": WORK}, {})
    assert await port.resolve() == {"home": WORK}
    bus.ids = {"guest": GUEST_ID}
    assert await port.resolve() == {"home": WORK}
    bus.other_grants, bus.home_grant = {"guest": GUEST_ID}, natsbus.HOME_CLOSED
    assert await port.resolve() == {"guest": GUEST_ID}


async def test_the_first_post_waits_for_the_record_it_overtook() -> None:
    """Another stream carries it: a post, or a person's, on a new connection whose records are not read yet
    is not dropped as one of a channel the session does not have."""
    port, bus = _late_port({"home": WORK}, {})
    await port.resolve()
    bus.synced, seen = False, []
    port._dispatch = lambda ev, cid: seen.append((ev.where, cid))  # type: ignore[method-assign]
    event = natsbus.Event("guest", "b" * 25, 7, 1.0, natsbus.Message("post", "x"))
    task = asyncio.create_task(port._on_event(event))
    await asyncio.sleep(0.15)
    assert seen == [] and not task.done()
    bus.ids = {"home": WORK, "guest": GUEST_ID}
    bus.other_grants, bus.synced = {"guest": GUEST_ID}, True
    await asyncio.wait_for(task, 5)
    assert seen == [("guest", GUEST_ID)]


async def test_a_lost_connection_starts_no_channel_the_last_credential_did_not_grant() -> None:
    """RT-6.35 step 3a fills in a start for a channel without a cursor: for one that was not granted, that
    would hand over what stood there before the grant."""
    bus, _ = _unit_bus(home="home", guests=("guest", "other"))
    bus._last_seq |= {"guest": 5, "hu.guest": 6, "other": 7}
    await bus._on_presence(_directory(bus, 1, {"home": WORK, "other": ""}))
    bus._lost, bus._bus_handed = True, 40
    assert {k: v[0] for k, v in bus._hello_since().items()} == {
        "home": 40, "@hu.home": 40, "other": 7, "@hu.other": 40, "@dm": 40}


async def test_the_bus_tells_a_change_once_and_only_of_what_was_asked_for() -> None:
    bus, _ = _unit_bus(home="home", guests=("guest",))
    told: list[dict[str, str]] = []
    bus.on_other_grants = lambda: told.append(dict(bus.other_grants or {}))
    await bus._on_presence(_directory(bus, 1, {"home": WORK}))
    await bus._on_presence(_directory(bus, 2, {"home": WORK, "guest": GUEST_ID, "foreign": "f" * 26}))
    await bus._on_presence(_directory(bus, 3, {"home": WORK, "guest": GUEST_ID}))
    await bus._on_presence(_directory(bus, 4, {"home": WORK}))
    assert told == [{}, {"guest": GUEST_ID}, {}]


def test_the_events_tag_names_the_channels() -> None:
    item = {"kind": "home_access", "channels": "guest", "granted": "true", "post": {"message": "x"}}
    meta = channel.notification(item)["meta"]
    assert (meta["channels"], meta["granted"], meta["from_trusted_human"]) == ("guest", "true", "false")
    assert "home" not in meta
