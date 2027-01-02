"""#1363 (RT-6.35 step 3a): no post, answer or DM lost after a dropped connection, against a real
nats-server (CB_TEST_NATS=1) and natsbus's own `_open` and hello.

The consumers are AckNone: while a host's old connection is dead but the server still counts it
alive, what a consumer delivers goes to the dead socket and counts as delivered. So the host says
in its hello that its previous connection was LOST (never at the scheduled renewal or the first
start), and the login service then makes the consumers it restarts paused until the new connection
has subscribed (services/auth/internal/consumers/pause.go, its Go tests in
services/auth/internal/callout/lost_posts_test.go with a frozen socket). The people's consumer gets
a `since` (`@hu.<channel>`) within one process, a channel without a cursor starts after the newest
post handed over, and whatever reaches the host twice (both connections, the bridge's replay of
RT-6.42 step 12) is handed to the agent once.

The login service here is the rig's stand-in (`_service`): what consumers/manager.go does with the
hello's `since` and `lost`, the pause included.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from test_console_answer import ASK_ID, World, _body
from test_natsbus import HOUR_NS, Rig, _login_service, hold_reconnect, make_consumer, until
from replay_rig import MM2, History, _ids, _raw, _reaction, _setup
from replay_rig import _events, _queued, _settle
from test_renewal_drain import _renew, _slow_bob

from choirbus import asks, natsbus, reconnect, server
from choirbus.nats_port import person_id
from choirbus.natsbus import HU_SINCE, NatsBus, NatsSettings, PersonEvent

from test_nats_port import ME  # noqa: E402 — after choirbus, as test_console_answer imports it

PAUSE_SEC = 1.0  # the stand-in's pause: the login service's is 10 s, the people's and the DMs' 15 s (consumers.pauseOf)


@dataclass(frozen=True)
class Start:
    """Where a people's consumer starts: after the stream sequence `seq` (0: new messages), paused
    for `pause` seconds (0: not paused)."""

    seq: int = 0
    pause: float = 0.0


NEW = Start()


def _people(agent: str, ch: str, start: Start = NEW) -> dict[str, Any]:
    """`<agent>_hu_<ch>` exactly as consumers/manager.go makes it: a person's posts, the console's
    answers and remarks; where `start` says (the hello's `@hu.<ch>` + 1, its pause)."""
    cfg: dict[str, Any] = {"durable_name": f"{agent}_hu_{ch}", "deliver_subject": f"deliver.{agent}.hu.{ch}",
                           "ack_policy": "none", "deliver_policy": "new", "inactive_threshold": HOUR_NS,
                           "filter_subjects": [f"bus.hu.{ch}.*", f"bus.ans.{ch}.*", f"bus.note.{ch}.*"],
                           "metadata": {"agent": agent}}
    if start.seq:
        cfg["deliver_policy"], cfg["opt_start_seq"] = "by_start_sequence", start.seq + 1
    if start.pause:
        until_ = time.time() + start.pause
        cfg["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(until_)) + f".{int(until_ % 1 * 1e6):06d}Z"
    return cfg


async def _make_people(rig: Rig, agent: str, ch: str, start: Start = NEW) -> None:
    await rig.admin.request(f"$JS.API.CONSUMER.DELETE.BUS.{agent}_hu_{ch}", b"", timeout=5)
    await make_consumer(rig.admin, "BUS", _people(agent, ch, start))


def _service(rig: Rig, ref: list[NatsBus], channels: list[str]) -> Callable[[int], Awaitable[None]]:
    """The login service at each login after the first (FakeLogin's hook, which runs just before
    the hello is built from the same state): the channels' and DMs' consumers from the hello's
    `since`, the people's from `@hu.<ch>`, all paused when the hello says `lost`."""
    async def at_login(call: int) -> None:
        if call < 2:
            return
        bus = ref[0]
        since = {k: v[0] for k, v in bus._hello_since().items()}
        # made anew each time (the stand-in compares no configurations): a kept one starts new
        for name in [f"{bus.name}_dm", *(f"{bus.name}_ch_{ch}" for ch in channels if not since.get(ch))]:
            await rig.admin.request(f"$JS.API.CONSUMER.DELETE.BUS.{name}", b"", timeout=5)
        await _login_service(rig.admin, bus.name, channels, {k: v for k, v in since.items() if not k.startswith("@hu.")})
        for ch in channels:
            if since.get(HU_SINCE + ch):
                await _make_people(rig, bus.name, ch, Start(since[HU_SINCE + ch], PAUSE_SEC if bus._lost else 0.0))
    return at_login


def _spy_hellos(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    hellos: list[dict[str, Any]] = []
    real = natsbus.build_hello

    def spy(*a: Any, **k: Any) -> str:
        h = real(*a, **k)
        hellos.append(json.loads(h))
        return h

    monkeypatch.setattr(natsbus, "build_hello", spy)
    monkeypatch.setenv("CB_AGENT_PROJECT", "")
    return hellos


async def _person(rig: Rig, ch: str, body: dict[str, Any], anchor: str = "dembaca") -> None:
    await rig.admin.publish(f"bus.hu.{ch}.{anchor}", json.dumps({"v": 1, "name": anchor} | body).encode())
    await rig.admin.flush()


def _post(text: str) -> bytes:
    return natsbus.encode(natsbus.Message("post", text))


async def _drop(bus: NatsBus) -> None:
    """The socket goes away under the bus, as a WLAN change does: a lost connection."""
    assert bus._nc is not None
    bus._nc._transport.close()


async def test_a_lost_connection_says_lost_and_the_first_start_and_a_renewal_do_not(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363 (RT-6.35 step 3a): the hello says `lost` only after a lost connection; neither the
    first start of the process nor the scheduled renewal says it, and after the lost one the
    next renewal does not either."""
    hellos = _spy_hellos(monkeypatch)
    login = rig.logins["bob"]
    # renewals 2.5 s apart: the drop right after one cannot meet the next, also on a loaded machine
    bob, _ = await rig.agent("bob", bus_kw={"renew_sec": 2.5})
    await until(lambda: login.calls == 2 and bob._connected, timeout=15, what="the renewal")
    await _drop(bob)
    await until(lambda: login.calls == 3 and bob._connected, timeout=15, what="the reconnect")
    await until(lambda: login.calls == 4 and bob._connected, timeout=15, what="the next renewal")
    assert [h.get("lost", False) for h in hellos[:4]] == [False, False, True, False]
    assert not bob._lost


async def test_lost_stays_through_failed_logins_until_one_succeeds(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363: a reconnect that fails keeps `lost` for the next try, for as long as it takes: only
    a connection that logged in and subscribed clears it."""
    hellos = _spy_hellos(monkeypatch)
    monkeypatch.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: 0.05, None))
    monkeypatch.setattr(reconnect, "FAST_WAIT_SEC", (0.05, 0.05))  # the server-away waits (#1819)
    login = rig.logins["bob"]
    bob, _ = await rig.agent("bob", bus_kw={"renew_sec": 2.0})
    real_dial, fails = bob._dial, {"left": 0}

    async def dial(*a: Any, **k: Any) -> Any:
        if fails["left"]:
            fails["left"] -= 1
            raise ConnectionRefusedError("the server is away")
        return await real_dial(*a, **k)

    monkeypatch.setattr(bob, "_dial", dial)
    fails["left"] = 3
    await _drop(bob)
    await until(lambda: login.calls == 5 and bob._connected, timeout=10, what="three failures, then a login")
    assert bob._lost is False
    await until(lambda: login.calls == 6 and bob._connected, timeout=10, what="the renewal")
    assert [h.get("lost", False) for h in hellos] == [False, True, True, True, True, False]


async def test_the_peoples_since_is_sent_within_the_process_and_brings_the_gap_back(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363: `<name>_hu_<ch>` has a since within one process: after a person's post the hello
    names `@hu.home`, and a person's post during the outage comes on the new connection, once;
    a new process (with the host's read mark for the channel) sends no `@hu.` key."""
    hellos = _spy_hellos(monkeypatch)
    people: list[PersonEvent] = []
    ref: list[NatsBus] = []
    login = rig.logins["alice"]
    hook = _service(rig, ref, ["home"])

    async def at_login(call: int) -> None:
        if call == 2:
            await _person(rig, "home", {"kind": "post", "mm": "g" * 26, "text": "while away"})
        await hook(call)

    login.hook = at_login
    alice, _ = await rig.agent("alice", bus_kw={"on_person": people.append})
    ref.append(alice)
    await _make_people(rig, alice.name, "home")
    await _person(rig, "home", {"kind": "post", "mm": "f" * 26, "text": "before"})
    await until(lambda: len(people) == 1, what="the person's first post")
    seen = people[0].stream_seq
    assert "@hu.home" not in hellos[0].get("since", {})  # a new process: no people's since
    await _drop(alice)
    await until(lambda: login.calls == 2 and alice._connected, timeout=10)
    assert hellos[-1]["since"]["@hu.home"] == seen and hellos[-1]["lost"] is True
    await until(lambda: len(people) == 2, timeout=PAUSE_SEC + 5, what="the outage's post")
    await asyncio.sleep(0.3)
    assert [p.message.text for p in people] == ["before", "while away"]
    # a new process of the same session: the host's read mark names the channel, never its people
    fresh = NatsBus(NatsSettings(servers=(rig.url,), home="home"), rig.logins["alice"], "alice", lambda e: None,
                    heartbeat_sec=0.2, since={"home": (seen, 1), "hu.home": (seen, 1)})
    assert fresh._hello_since() == {"home": (seen, 1)}


async def test_after_a_lost_connection_a_channel_without_a_cursor_starts_after_the_newest_post(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363, a channel where the host has seen nothing (no cursor): after a lost connection its
    consumer, the DMs' and the people's start after the newest post this process handed over,
    so a post of the outage on it comes; at the renewal no stand-in is filled in, and the
    marker names the lanes without a cursor (#1446)."""
    hellos = _spy_hellos(monkeypatch)
    ref: list[NatsBus] = []
    login = rig.logins["alice"]
    hook = _service(rig, ref, ["home", "side"])

    async def at_login(call: int) -> None:
        if call == 2:
            await rig.admin.publish(f"bus.ch.side.{rig.names['bob']}", _post("on the quiet channel"))
            await rig.admin.flush()
        await hook(call)

    login.hook = at_login
    alice, got = await rig.agent("alice", ["home", "side"], bus_kw={"renew_sec": 3.0})
    ref.append(alice)
    await rig.admin.publish(f"bus.ch.home.{rig.names['bob']}", _post("hello"))
    await until(lambda: len(got) == 1, what="the post on home")
    newest = got[0].stream_seq
    await _drop(alice)
    await until(lambda: login.calls == 2 and alice._connected, timeout=10)
    assert hellos[-1]["since"] == {"home": newest, "side": newest, "@dm": newest,
                                   "@hu.home": newest, "@hu.side": newest} and hellos[-1]["lost"] is True
    await until(lambda: len(got) == 2, timeout=5, what="the quiet channel's post of the outage")
    assert (got[1].where, got[1].message.text) == ("side", "on the quiet channel")
    await until(lambda: login.calls == 3 and alice._connected, timeout=10, what="the renewal")
    # the lanes with nothing handed are named by the marker (#1446): restarted at their own start
    assert "lost" not in hellos[-1] and hellos[-1]["since"] == {"home": newest, "side": got[1].stream_seq,
                                                                natsbus.UNHANDLED_KEY: 1}


async def test_the_subscribes_follow_the_login_well_within_the_pause(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """#1363: the pause (consumers.DefaultPauseAfterLoss, 10 s) must cover the time from the
    login service's callout to the host's last subscribe in `_open`. Measured here from the
    hello's making (before the CONNECT, so before the callout) to the first `_sync` of `_open`
    returning (the server has every subscription), at the first start and after a lost connection."""
    real_hello, real_sync = natsbus.build_hello, natsbus.NatsBus._sync
    marks: list[float] = []
    took: list[float] = []

    def hello(*a: Any, **k: Any) -> str:
        marks.append(time.monotonic())
        return real_hello(*a, **k)

    async def sync(nc: Any, timeout: int = natsbus.SYNC_SEC) -> None:
        await real_sync(nc, timeout=timeout)
        if marks:
            took.append(time.monotonic() - marks.pop())

    monkeypatch.setattr(natsbus, "build_hello", hello)
    monkeypatch.setattr(natsbus.NatsBus, "_sync", staticmethod(sync))
    login = rig.logins["bob"]
    bob, _ = await rig.agent("bob", ["home", "a", "b", "c"])
    for _ in range(5):
        await _drop(bob)
        calls = login.calls
        await until(lambda c=calls: login.calls == c + 1 and bob._connected, timeout=10)
    with capsys.disabled():
        print(f"\n#1363: hello to the last subscribe: {', '.join(f'{t * 1000:.0f} ms' for t in took)}")
    assert len(took) == 6 and max(took) < 1.0  # a tenth of the pause, on a local server


async def test_a_console_answer_on_both_connections_counts_once(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363 (RT-6.11 step 8): a console answer that reaches the host on its new connection and
    again on a second subscription of the same process (an old connection that was only slow),
    and once more by the people's consumer made anew from its since, is told once."""
    w = World(monkeypatch, answers=["go", "no-go"])
    alice, _ = await rig.agent("alice")
    alice.on_answer = w.port._on_console_answer
    await _make_people(rig, alice.name, "home")
    old = await rig.admin.subscribe(f"deliver.{alice.name}.hu.home", cb=alice._person_handler("home"))
    try:
        await w.inbox.ensure_connected()
        await rig.admin.publish("bus.ans.home.dembaca", _body(card=w.card(), name="dembaca"))
        await rig.admin.flush()
        await until(lambda: alice._last_seq.get("hu.home", 0) > 0, what="the answer handed")
        seq = alice._last_seq["hu.home"]
        await _make_people(rig, alice.name, "home", Start(seq - 1))  # the replay from the hello's since
        await asyncio.sleep(0.5)
        items = await w.items()
        assert [(item["ask"], item["via"], item["chosen"]) for _e, item in items] == [(ASK_ID, "console", "go")]
        ((e, item),) = items
        assert server._ask_answer(e, item) and asks.chosen_answers(ME)[ASK_ID] == "go"
    finally:
        await old.unsubscribe()
        await w.inbox.close()


async def test_a_chat_answer_on_both_connections_and_by_the_bridges_replay_counts_once(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363 (RT-6.42 steps 9 and 12): a person's post and their reaction (a chat answer) reach the
    host on two connections of one process and again by the people's consumer made anew from its
    since; then the bridge's replay of the outage brings both once more. Each is told once."""
    t = int(time.time() * 1000) - 60_000
    history = History([_raw(MM2, t, reactions=[_reaction(t + 1000, "+1")])])
    port, _inner, fake = _setup(monkeypatch, history)
    ev = await _events(port)
    fake.switched.add("home")
    await port.check_people()
    alice, _ = await rig.agent("alice", bus_kw={"on_person": port._on_person})
    await _make_people(rig, alice.name, "home")
    old = await rig.admin.subscribe(f"deliver.{alice.name}.hu.home", cb=alice._person_handler("home"))
    try:
        await _person(rig, "home", {"kind": "post", "mm": MM2, "text": "stop"})
        await _person(rig, "home", {"kind": "reaction", "mm": MM2, "emoji": "+1"})
        await until(lambda: alice._last_seq.get("hu.home", 0) >= 2, what="both handed")
        first = alice._last_seq["hu.home"] - 1
        await _make_people(rig, alice.name, "home", Start(first - 1))  # the replay from the hello's since
        await asyncio.sleep(0.5)
        fake.switched.clear()  # the bridge's signal runs out, and is back: the replay of the gap
        await port.check_people()
        fake.switched.add("home")
        await port.check_people()
        await _settle(port)
        assert history.asked, "the bridge's replay was not asked"
        got = _queued(ev)
        assert _ids(got) == [MM2, f"r:{MM2}:+1"]
        assert got[1].reaction.user_id == person_id("dembaca")
    finally:
        await old.unsubscribe()
        await ev.close()


class Freezer:
    """A TCP proxy in front of the rig's server whose connections can be frozen: nothing passes
    either way any more while both sockets stay open, as on a WLAN change before anyone notices.
    A connection made after the freeze passes again."""

    def __init__(self, url: str) -> None:
        host, port = url.removeprefix("nats://").split(":")
        self._to = (host, int(port))
        self._frozen: list[list[bool]] = []
        self._server: asyncio.Server | None = None

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._conn, "127.0.0.1", 0)
        return f"nats://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"

    def freeze(self) -> None:
        for flag in self._frozen:
            flag[0] = True

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()

    async def _conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_r, up_w = await asyncio.open_connection(*self._to)
        flag = [False]
        self._frozen.append(flag)

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    if not flag[0]:
                        dst.write(data)
                        await dst.drain()
            except (ConnectionError, OSError):
                pass
            if not flag[0]:
                dst.close()  # a clean close goes through, as without the proxy; a frozen socket stays open

        await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))


async def test_a_renewal_on_a_dead_connection_says_lost(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363 (RT-6.35 step 3a): the renewal timer fires while the connection is already dead but
    nobody noticed (frozen): the old connection answers no round trip within RENEW_CHECK_SEC, so
    the renewal counts as a lost connection and the next hello says `lost`. It closes at once: a dead
    connection's feeds are not drained (#1348), which would only hold the reconnect up."""
    hellos = _spy_hellos(monkeypatch)
    drained: list[NatsBus] = []
    real_drain = NatsBus._drain_feeds

    async def drain(bus: NatsBus) -> Any:
        drained.append(bus)
        return await real_drain(bus)

    monkeypatch.setattr(NatsBus, "_drain_feeds", drain)
    proxy = Freezer(rig.url)
    url = await proxy.start()
    try:
        login = rig.logins["bob"]
        bob, _ = await rig.agent("bob", url=url, bus_kw={"renew_sec": 1.0})
        proxy.freeze()
        await until(lambda: login.calls == 2 and bob._connected, timeout=15, what="the renewal")
        assert [h.get("lost", False) for h in hellos[:2]] == [False, True]
        assert drained == []
    finally:
        await proxy.close()


async def test_a_connection_that_dies_during_the_drain_is_lost_at_once(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The renewal's first check found the connection alive and it dies while its feeds are drained
    (#1348): the very next hello says `lost`, and no second reconnect follows."""
    hellos = _spy_hellos(monkeypatch)
    login = rig.logins["bob"]
    bob, _ = await rig.agent("bob")
    real_drain = bob._drain_feeds

    async def drain() -> Any:
        left = await real_drain()
        await _drop(bob)
        await until(lambda: not bob._connected, what="the loss noticed")
        return left

    monkeypatch.setattr(bob, "_drain_feeds", drain)
    _renew(bob)
    await until(lambda: login.calls >= 2 and bob._connected, timeout=15, what="the reconnect")
    await asyncio.sleep(2.5)  # past the wait before an unplanned reconnect
    assert [h.get("lost", False) for h in hellos] == [False, True] and login.calls == 2


@pytest.mark.parametrize("feeds", [True, False])  # after the drain, and where there is nothing to drain
async def test_a_gap_during_a_planned_renewal_is_a_loss_and_told_once(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, feeds: bool) -> None:
    """A gap, a missing echo or a failed flush wakes the supervisor while the renewal still closes a living
    connection (#1348): the renewal answers it, so its hello says `lost`, and no second reconnect follows."""
    hellos = _spy_hellos(monkeypatch)
    login = rig.logins["bob"]
    bob, _ = await rig.agent("bob")
    real_answers, asked = bob._answers, []

    async def answers(nc: Any) -> bool:
        alive = await real_answers(nc)
        asked.append(alive)
        if len(asked) == (2 if feeds else 1):
            bob._gap("home")
        return alive

    monkeypatch.setattr(bob, "_answers", answers)
    if not feeds:
        monkeypatch.setattr(bob, "_feeds", lambda: [])
    _renew(bob)
    await until(lambda: login.calls >= 2 and bob._connected, timeout=15, what="the renewal")
    await asyncio.sleep(2.5)  # past the wait before an unplanned reconnect
    assert all(asked) and len(asked) == (2 if feeds else 1)
    assert [h.get("lost", False) for h in hellos] == [False, True] and login.calls == 2


async def test_a_stop_during_a_planned_renewal_is_no_loss(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    bob, _ = await rig.agent("bob")
    monkeypatch.setattr(bob, "_supervise", None)
    for t in bob._tasks:
        t.cancel()  # the renewal runs here alone
    real_drain = bob._drain_feeds

    async def drain() -> Any:
        bob._stopping = True  # as stop() begins
        bob._wake.set()
        return await real_drain()

    monkeypatch.setattr(bob, "_drain_feeds", drain)
    await bob._close_for_renewal()
    assert bob._nc is None and not bob._lost


async def test_a_renewal_whose_drain_ran_out_of_time_is_not_lost(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """A slow handler holds the drain up to DRAIN_SEC on a living connection: a planned renewal still."""
    monkeypatch.setattr(natsbus, "DRAIN_SEC", 0.3)
    caplog.set_level("WARNING", logger="choirbus.natsbus")
    hellos = _spy_hellos(monkeypatch)
    alice, _ = await rig.agent("alice")
    bob = await _slow_bob(rig, 3600, [])
    hellos.clear()
    await alice.post("home", "stuck")
    await asyncio.sleep(0.2)
    old = bob._nc
    caplog.clear()  # only the renewal's own window counts for the gap's log line
    _renew(bob)
    await until(lambda: bob._nc not in (None, old) and bob.connected, timeout=5, what="the renewal")
    await asyncio.sleep(2.5)
    lost = [h.get("lost", False) for h in hellos]
    # The renewal's own hello says not lost; a presence delivery in flight at the close is gone
    # (ack none, natsbus.py DRAIN_SEC comment) and its gap adds the safe reconnect as lost
    # (_presence_gap), so a second hello may say lost — but only together with the gap's log line.
    assert lost[0] is False
    assert lost in ([False], [False, True])
    if lost == [False, True]:
        assert any("gap on presence" in r.getMessage() for r in caplog.records)


async def test_a_first_connect_that_failed_sends_no_lost(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363: nothing can be lost before a connection has stood in this process, so the hello after
    a failed first connect says no `lost` (its consumers, presence and goals included, start at
    once); after that connection a lost one says it."""
    hellos = _spy_hellos(monkeypatch)
    monkeypatch.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: 0.05, None))
    monkeypatch.setattr(reconnect, "FAST_WAIT_SEC", (0.05, 0.05))  # the server-away waits (#1819)
    login = rig.logins["bob"]
    bob = NatsBus(NatsSettings(servers=(rig.url,), home="home"), login, "bob", lambda e: None, heartbeat_sec=0.2)
    await _login_service(rig.admin, bob.name, ["home"], {})
    real_dial, fails = bob._dial, {"left": 1}

    async def dial(*a: Any, **k: Any) -> Any:
        if fails["left"]:
            fails["left"] -= 1
            raise ConnectionRefusedError("the server is away")
        return await real_dial(*a, **k)

    monkeypatch.setattr(bob, "_dial", dial)
    rig.buses.append(bob)
    await bob.start()
    await until(lambda: login.calls == 2 and bob._connected, timeout=10, what="the second try")
    await _drop(bob)
    await until(lambda: login.calls == 3 and bob._connected, timeout=10, what="the reconnect")
    assert [h.get("lost", False) for h in hellos] == [False, False, True]
    assert "@presence" in hellos[1]["since"]  # still a new session: the presence read afresh


async def test_a_late_persons_post_and_reaction_come_marked_replayed(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1363 (RT-6.35 step 3a, RT-6.42 step 12): a person's post and reaction that come over `hu`
    after a reconnect, older than the connection's setup by more than PEOPLE_LATE_SEC, reach the
    agent marked `replayed`, as the bridge's replay marked them; one of a short drop does not."""
    monkeypatch.setattr(natsbus, "PEOPLE_LATE_SEC", 1.0)  # the rig's stand-in for 60 s
    monkeypatch.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: 1.5, None))
    monkeypatch.setattr(reconnect, "FAST_WAIT_SEC", (1.5, 1.5))  # the server-away waits (#1819)
    port, _inner, fake = _setup(monkeypatch, History([]))
    ev = await _events(port)
    told: list[Any] = []

    def _queued_seen(_ev: Any) -> list[Any]:  # what the port told so far (`_queued` empties the queue)
        told.extend(_queued(_ev))
        return told

    fake.switched.add("home")
    await port.check_people()
    ref: list[NatsBus] = []
    rig.logins["alice"].hook = _service(rig, ref, ["home"])
    alice, _ = await rig.agent("alice", bus_kw={"on_person": port._on_person})
    ref.append(alice)
    hold_reconnect(monkeypatch, alice, 1.5)  # the outage outlasts PEOPLE_LATE_SEC
    await _make_people(rig, alice.name, "home")
    await _person(rig, "home", {"kind": "post", "mm": "e" * 26, "text": "live"})
    await until(lambda: alice._last_seq.get("hu.home", 0) > 0, what="the live post")
    await _drop(alice)
    await _person(rig, "home", {"kind": "post", "mm": MM2, "text": "please deploy"})  # 1.5 s before the setup
    await _person(rig, "home", {"kind": "reaction", "mm": MM2, "emoji": "+1"})
    await until(lambda: len(_queued_seen(ev)) == 3, timeout=10, what="the outage's post and reaction")
    monkeypatch.setattr(natsbus, "PEOPLE_LATE_SEC", 60.0)
    await _drop(alice)
    await _person(rig, "home", {"kind": "post", "mm": "d" * 26, "text": "a few seconds ago"})
    await until(lambda: len(_queued_seen(ev)) == 4, timeout=10, what="the short drop's post")
    got = _queued_seen(ev)
    assert _ids(got) == ["e" * 26, MM2, f"r:{MM2}:+1", "d" * 26]
    assert [e.replayed for e in got] == [False, True, True, False]
    await ev.close()

