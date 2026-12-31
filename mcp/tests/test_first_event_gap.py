"""RT-6.35 step 3a: a consumer's first event that is not its number 1, or a number that jumps, means that something is
missing: a channel, its people and the direct messages are read again from their cursor, once per cursor. What stays
missing makes the asks of that channel lapse that the agent holds an answer to (RT-6.65 step 4).

The live tests (CB_TEST_NATS=1) run natsbus's own login against a real nats-server; `Service` does what the login
service does with the hello, or what one does that keeps its consumers and their numbers."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import nats.errors
import pytest
from test_leave_rejoin_live import _channel_record
from test_lost_posts import _people, _person
from test_natsbus import Rig, _api, _consumer_specs, _reply, _unit_bus, attested, hold_reconnect, make_consumer, rig, until  # noqa: F401 — the fixture

from choirbus import backlog, lease, natsbus, nats_port
from choirbus.natsbus import DM_SINCE, HU_SINCE, UNHANDLED_KEY, Message, NatsBus, NatsSettings, encode

HU, CH, DM = "hu.home", "home", DM_SINCE
LANES = pytest.mark.parametrize("lane", [HU, CH, DM], ids=["people", "agents", "dms"])
PAUSE_SEC = 0.6  # the login service's is 10 s
HOLD_SEC = 60.0  # a pause `Service.holds` keeps lasts until its `release`, at most this long
LANE_SUBJECTS = ("ch.home", "hu.home", "dm")


class Service:
    """The login service's part in alice's logins, by the hello as it was sent. `misses`: at that many of the next
    logins the first events of each consumer made anew are missing."""

    def __init__(self, rig: Rig, monkeypatch: pytest.MonkeyPatch, *, keeps: bool = False, record: bool = True) -> None:  # noqa: F811
        self.rig, self.keeps, self.record = rig, keeps, record
        self.name = rig.names["alice"]
        self.hellos: list[dict[str, Any]] = []
        self.misses, self.missed = 0, 0
        self.starts: dict[str, int] = {}
        self.kept: set[str] = set()  # the hello's keys of consumers without a start by sequence: the marker leaves them
        self.between: Callable[[], Awaitable[None]] | None = None  # what happens once, while nobody is connected
        self.holds = False  # a lost login's pauses last until `release`, not PAUSE_SEC: a test looks while they run
        self.held: set[str] = set()
        real = NatsBus._dial

        async def dial(bus: NatsBus, servers: Any, window: Any, hooks: Any) -> Any:
            if bus.name == self.name:
                await self.login(json.loads(hooks.hello))
            return await real(bus, servers, window, hooks)

        monkeypatch.setattr(NatsBus, "_dial", dial)
        monkeypatch.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: 0.05, None))

    def _specs(self) -> dict[str, dict[str, Any]]:
        """The hello's key of each consumer on BUS -> its configuration."""
        specs = {DM if n.endswith("_dm") else CH: c for s, n, c in _consumer_specs(self.name, ["home"], {}) if s == "BUS"}
        return {**specs, HU_SINCE + "home": _people(self.name, "home")}

    async def login(self, hello: dict[str, Any]) -> None:
        self.hellos.append(hello)
        if self.between is not None:
            happens, self.between = self.between, None
            await happens()
        since, first = hello.get("since", {}), len(self.hellos) == 1
        if first:
            (presence,) = [c for s, _n, c in _consumer_specs(self.name, ["home"], {}) if s == "PRESENCE"]
            await self._make("PRESENCE", presence)
        if hello.get("lost"):
            await self._deaf()
        subs = [await self.rig.admin.subscribe(f"deliver.{self.name}.{x}") for x in LANE_SUBJECTS] if self.misses else []
        await self.rig.admin.flush()
        pushes = 0
        last = (await _api(self.rig.admin, "$JS.API.STREAM.INFO.BUS"))["state"]["last_seq"]
        for key, cfg in self._specs().items():
            start = since.get(key) or (self.starts.get(key) if UNHANDLED_KEY in since and key not in self.kept else None)
            if first or (start is not None and not self.keeps):
                self.starts[key] = last if start is None else start
                cfg |= {"deliver_policy": "by_start_sequence", "opt_start_seq": self.starts[key] + 1}
                if hello.get("lost") and not self.misses:
                    at = time.time() + (HOLD_SEC if self.holds else PAUSE_SEC)
                    cfg["pause_until"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + f".{int(at % 1 * 1e6):06d}Z"
                pushes += await self._make("BUS", cfg)
        if subs:
            await until(lambda: sum(s.pending_msgs for s in subs) >= pushes, timeout=10, what=f"{pushes} events that go missing")
            self.missed += sum(s.pending_msgs for s in subs)
            for s in subs:
                await s.unsubscribe()
            self.misses -= 1
        if self.record:
            await self.records(not self.keeps)
        await self.rig.admin.flush()

    async def release(self) -> None:
        """Ends the pauses `holds` kept, as the login service lifts one once the connection has subscribed."""
        for name in sorted(self.held):
            await _api(self.rig.admin, f"$JS.API.CONSUMER.PAUSE.BUS.{name}")
        self.held.clear()

    async def records(self, echo: bool) -> None:
        await _channel_record(self.rig.admin, self.name, {"for": self.hellos[-1]["cuts"], "channels": []} if echo else None)

    async def _deaf(self) -> None:
        """Waits until the server has dropped the lost connection's subscriptions, however late it does. The login service's
        pause covers that time (10 s); one of PAUSE_SEC need not: what a consumer pushes meanwhile would be missing."""
        for x in LANE_SUBJECTS:
            end = time.monotonic() + 10
            while time.monotonic() < end:
                try:
                    await self.rig.admin.request(f"deliver.{self.name}.{x}", b"", timeout=0.05)
                except nats.errors.NoRespondersError:
                    break
                except nats.errors.TimeoutError:
                    continue
            else:
                raise AssertionError(f"timed out: the lost connection still has its subscription to {x}")

    async def _make(self, stream: str, cfg: dict[str, Any]) -> int:
        """The consumer made anew; how many events it has to push."""
        name = cfg["durable_name"]
        await self.rig.admin.request(f"$JS.API.CONSUMER.DELETE.{stream}.{name}", b"", timeout=5)
        if self.holds and "pause_until" in cfg:  # no lift at its end: `release` ends it
            self.held.add(name)
            made = await _api(self.rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{name}", {"stream_name": stream, "config": cfg})
        else:
            made = await make_consumer(self.rig.admin, stream, cfg)
        return int(made["num_pending"] + made["delivered"]["consumer_seq"])


class Alice:
    """alice's bus, what reached her per lane, and the asks her agent holds an answer to."""

    def __init__(self, rig: Rig, service: Service, **kw: Any) -> None:  # noqa: F811
        self.rig, self.service = rig, service
        self.got: dict[str, list[str]] = {HU: [], CH: [], DM: []}
        self.answered, self.lapsed = [7], []  # type: ignore[var-annotated]
        self.bus = NatsBus(NatsSettings(servers=(rig.url,), home="home"), rig.logins["alice"], "alice",
                           lambda ev: self.got[ev.where].append(ev.message.text),
                           on_person=lambda ev: self.got[HU].append(ev.message.text), **{"heartbeat_sec": 0.2, **kw})
        attested(self.bus)
        self.bus.answered_asks = lambda _ch: list(self.answered)
        self.bus.lapse_ask = self._lapse

    def _lapse(self, _ch: str, i: backlog.Item, _at: float) -> bool:
        self.lapsed.append(i.target)
        self.answered.remove(i.target)
        return True

    async def up(self) -> Alice:
        await self.bus.start()
        self.rig.buses.append(self.bus)
        await until(lambda: self.bus._presence_read and self.bus._cut_for is not None, timeout=10, what="the records")
        return self

    async def says(self, lane: str, *texts: str) -> None:
        bob = self.rig.names["bob"]
        for text in texts:
            if lane == HU:
                await _person(self.rig, "home", {"kind": "post", "mm": f"{text:z<26}", "text": text})
            else:
                to = f"bus.ch.home.{bob}" if lane == CH else f"bus.dm.{self.bus.name}.{bob}"
                await self.rig.admin.publish(to, encode(Message("post", text)))
        await self.rig.admin.flush()

    async def hears(self, lane: str, *texts: str) -> None:
        await until(lambda: self.got[lane][-len(texts):] == list(texts), timeout=10, what=f"{texts}",
                    last=lambda: {"got": self.got[lane], "logins": self.logins, "missed": self.service.missed,
                                  "missing": self.bus.gaps_left(), "read again": self.bus._stale,
                                  "held": {k: list(v) for k, v in self.bus._gap_held.items()}})

    async def next_login(self, renewal: bool = False) -> None:
        was = self.bus._nc
        assert was is not None
        if renewal:
            self.bus._planned = True
            self.bus._wake.set()
        else:
            was._transport.close()
        await until(lambda: self.bus._nc not in (None, was) and self.bus._connected, timeout=10, what="a login")

    @property
    def logins(self) -> int:
        return len(self.service.hellos)


# --- read again -----------------------------------------------------------------------------------------------

@LANES
@pytest.mark.parametrize("renewal", [True, False], ids=["renewal", "lost"])
@pytest.mark.parametrize("cursor", [True, False], ids=["cursor", "none handed yet"])
async def test_what_is_missing_before_a_first_number_is_read_again(  # noqa: PLR0913
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str, renewal: bool, cursor: bool) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    other = HU if lane == CH else CH
    first = ["a"] if cursor else []
    await alice.says(lane, *first)
    await alice.says(other, "x")
    await alice.hears(other, "x")
    await alice.hears(lane, *first) if first else None

    service.misses, service.between = 1, lambda: alice.says(lane, "b", "c")
    await alice.next_login(renewal)
    assert service.missed >= 2 and alice.got[lane] == first
    await alice.says(other, "y")  # the lane's start does not follow what is handed on another one
    await alice.hears(other, "y")
    await alice.says(lane, "d")
    await alice.hears(lane, "b", "c", "d")
    await alice.says(lane, "e")
    await alice.hears(lane, "e")
    assert alice.got[lane] == [*first, "b", "c", "d", "e"]
    assert alice.logins == 3 and service.hellos[-1]["lost"] and not alice.lapsed


@LANES
async def test_so_is_what_a_jump_in_the_numbers_skipped(rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:  # noqa: F811
    alice = await Alice(rig, Service(rig, monkeypatch)).up()
    await alice.says(lane, "a")
    await alice.hears(lane, "a")
    lost = [1]
    for name, real in (("_on_deliver", NatsBus._on_deliver), ("_on_person_deliver", NatsBus._on_person_deliver)):
        async def deliver(bus: NatsBus, *msg: Any, real: Any = real) -> None:
            if lost and any(isinstance(m, bytes) and b'"b"' in m for m in msg):  # the headers come after the body
                lost.pop()
            else:
                await real(bus, *msg)

        monkeypatch.setattr(NatsBus, name, deliver)
    await alice.says(lane, "b", "c")
    await alice.hears(lane, "a", "b", "c")
    assert not lost and alice.logins == 2 and not alice.lapsed


@pytest.mark.parametrize("while_open", [True, False], ids=["seen while the login runs", "seen after it"])
async def test_a_renewal_that_comes_before_a_held_back_try_is_the_try(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, while_open: bool) -> None:  # noqa: F811
    """It says `lost`, so that its consumers wait for its subscriptions."""
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service, heartbeat_sec=30).up()  # at most one reconnect in 30 s
    for lane in (CH, DM):
        await alice.says(lane, "a")
        await alice.hears(lane, "a")

    async def both() -> None:
        await alice.says(CH, "b")
        await alice.says(DM, "b")

    async def second_gap() -> None:
        await alice.says(DM, "c")
        await until(lambda: DM in alice.bus._stale, what="the second gap")

    real, todo = alice.bus._watch_level, [while_open]  # a login calls it once its subscriptions stand

    async def watch() -> Any:
        if alice.logins == 3 and todo and todo.pop():
            await second_gap()
        return await real()

    monkeypatch.setattr(alice.bus, "_watch_level", watch)
    service.misses, service.between = 2, both
    await alice.next_login()
    await alice.says(CH, "c")
    await until(lambda: alice.logins == 3 and alice.bus._connected, timeout=10, what="the new try")
    if not while_open:
        await second_gap()
    await asyncio.sleep(0.3)
    assert alice.logins == 3
    await alice.next_login(renewal=True)
    await alice.hears(DM, "a", "b", "c")
    assert alice.logins == 4 and service.hellos[-1]["lost"]


async def test_so_is_one_that_comes_before_the_try_brought_anything(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The try's consumers wait in their pause, held until the test has looked: what the try brings comes only after it."""
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    await alice.says(HU, "a")
    await alice.hears(HU, "a")
    service.misses, service.between, service.holds = 1, lambda: alice.says(HU, "b"), True
    await alice.next_login()
    await alice.says(HU, "c")
    await until(lambda: alice.logins == 3 and HU not in alice.bus._stale and alice.bus._connected, timeout=10, what="the try")
    await alice.next_login(renewal=True)
    assert alice.got[HU] == ["a"] and alice.logins == 4 and service.held
    await service.release()
    await alice.hears(HU, "a", "b", "c")
    await alice.next_login(renewal=True)
    assert [h.get("lost", False) for h in service.hellos] == [False, True, True, True, False]


@pytest.mark.parametrize("renewal", [True, False], ids=["renewal", "lost"])
async def test_the_new_try_leaves_out_nothing_of_a_lane_that_showed_no_gap(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, renewal: bool) -> None:  # noqa: F811
    """The people's lane has handed nothing on yet, and nobody knows of its missing event."""
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    await alice.says(DM, "a")
    await alice.hears(DM, "a")

    async def both() -> None:
        await alice.says(HU, "b")
        await alice.says(DM, "b")

    service.misses, service.between = 1, both
    await alice.next_login(renewal)
    await alice.says(CH, "x")
    await alice.hears(CH, "x")
    await alice.says(DM, "c")
    await alice.hears(DM, "a", "b", "c")
    await alice.hears(HU, "b")
    assert alice.logins == 3 and alice.got[CH] == ["x"]


def _hold_back(bus: NatsBus, lane: str) -> None:
    """A gap on `lane` right after a reconnect for one."""
    bus._last_gap_reconnect = time.monotonic()
    bus._gap(lane)


@pytest.mark.parametrize("when", ["the wait before it", "the login", "the close before it"])
async def test_a_login_that_covers_a_held_back_gap_is_the_only_one(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, when: str) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service, gap_reconnect_sec=0.4).up()
    if when == "the wait before it":
        hold_reconnect(monkeypatch, alice.bus, 0.8)
    else:
        service.between = lambda: asyncio.sleep(0.8)
    if when == "the close before it":
        real = alice.bus._close_for_renewal

        async def close() -> None:
            await real()
            _hold_back(alice.bus, DM)

        monkeypatch.setattr(alice.bus, "_close_for_renewal", close)
    else:
        _hold_back(alice.bus, DM)
    began = time.monotonic()
    await alice.next_login(renewal=when == "the close before it")
    assert time.monotonic() - began >= 0.8  # the held-back gap's moment (0.4 s) came before the login
    await asyncio.sleep(0.8)
    assert alice.logins == 2 and service.hellos[-1]["lost"]
    _hold_back(alice.bus, DM)  # one seen on the new connection has a login of its own
    await until(lambda: alice.logins == 3, what="its login")


# --- a consumer the marker leaves as it is ----------------------------------------------------------------------

async def _unhanded(alice: Alice, lane: str, n: int) -> None:
    """`n` events the bus receives and hands to nobody: the lane has no cursor."""
    subject = {HU: "bus.hu.home.!", CH: "bus.ch.home.!", DM: f"bus.dm.{alice.bus.name}.!"}[lane]
    for _ in range(n):
        await alice.rig.admin.publish(subject, b"{}")
    await until(lambda: alice.bus._gaps._last.get(lane) == n, what="the events nobody gets")


KEY = {HU: HU_SINCE + "home", CH: CH, DM: DM}


@LANES
@pytest.mark.parametrize("renewal", [True, False], ids=["renewal", "lost"])
async def test_a_consumer_kept_without_a_loss_costs_nothing(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str, renewal: bool) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    service.kept = {KEY[lane]}
    alice = await Alice(rig, service).up()
    await _unhanded(alice, lane, 2)
    for _ in range(2):  # nothing comes over the second connection
        await alice.next_login(renewal)
    await alice.says(lane, "a", "b")
    await alice.hears(lane, "a", "b")
    await asyncio.sleep(0.3)
    assert UNHANDLED_KEY in service.hellos[-1]["since"] and KEY[lane] not in service.hellos[-1]["since"]
    assert alice.logins == 3 and not alice.lapsed and not alice.bus.gaps_left()


@LANES
async def test_a_try_that_a_kept_consumer_goes_on_after_brought_nothing(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    service.kept = {KEY[lane]}
    alice = await Alice(rig, service, gap_reconnect_sec=0.8).up()
    service.misses, service.between = 1, lambda: alice.says(lane, "b")
    await alice.next_login()
    alice.bus._last_gap_reconnect = time.monotonic()
    alice.answered.clear()  # answered only once the try runs
    await alice.says(lane, "c", "d", "e")
    await until(lambda: alice.logins == 3 and alice.bus._connected, timeout=10, what="the try")
    alice.answered.append(7)
    assert alice.got[lane] == [] and not alice.bus.gaps_left()
    await alice.says(lane, "f", "g")
    await alice.hears(lane, "f", "g")
    await asyncio.sleep(1.0)
    assert alice.logins == 3 and list(alice.bus.gaps_left()) == [lane]
    assert alice.lapsed == ([7] if lane == HU else [])


# --- what the new try does not bring ----------------------------------------------------------------------------

@LANES
async def test_one_try_then_the_lane_goes_on_and_the_answered_asks_lapse(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service, gap_reconnect_sec=0.1).up()
    await alice.says(lane, "a")
    await alice.hears(lane, "a")
    service.misses, service.between = 9, lambda: alice.says(lane, "b")
    await alice.next_login()
    await alice.says(lane, "c")
    await until(lambda: alice.logins == 3 and alice.bus._connected, timeout=10, what="the new try")
    for text in ("d", "e"):
        await alice.says(lane, text)
        await until(lambda text=text: alice.got[lane][-1] == text, timeout=10, what=text)  # type: ignore[misc]
    await asyncio.sleep(1.0)
    assert alice.logins == 3 and alice.got[lane][-1] == "e" and "b" not in alice.got[lane]
    assert alice.lapsed == ([7] if lane == HU else [])


async def test_they_lapse_too_where_nothing_at_all_comes_after_the_new_try(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """What was dropped for the new try should have come at least. A later login brings all of it."""
    monkeypatch.setattr(backlog, "SETTLE_SEC", 1.0)
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    await alice.says(HU, "a")
    await alice.hears(HU, "a")
    service.misses, service.between = 2, lambda: alice.says(HU, "b")
    await alice.next_login()
    await asyncio.sleep(1.5)
    assert not alice.lapsed  # nobody knows
    monkeypatch.setattr(backlog, "SETTLE_SEC", HOLD_SEC)  # held open until the test has looked
    await alice.says(HU, "c")
    await until(lambda: alice.logins == 3 and alice.bus._connected, timeout=10, what="the new try")
    await asyncio.sleep(0.3)  # past a heartbeat: the bus has looked too
    assert not alice.lapsed
    monkeypatch.setattr(backlog, "SETTLE_SEC", 1.0)
    await until(lambda: alice.lapsed == [7], timeout=5, what="the lapse")
    assert alice.got[HU] == ["a"] and alice.logins == 3 and list(alice.bus.gaps_left()) == [HU]
    service.misses = 2
    for _ in range(2):
        await alice.next_login(renewal=True)
    assert alice.got[HU] == ["a"] and list(alice.bus.gaps_left()) == [HU]
    await alice.next_login(renewal=True)
    await alice.hears(HU, "a", "b", "c")
    assert alice.bus.gaps_left() == {}
    await alice.says(HU, "d")
    await alice.hears(HU, "a", "b", "c", "d")
    assert [h.get("lost", False) for h in service.hellos] == [False, True, True, False, False, False]
    assert alice.lapsed == [7]


async def test_they_lapse_at_once_where_the_new_try_has_to_wait(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()  # at most one reconnect in 30 s
    for lane in (CH, HU):
        await alice.says(lane, "a")
        await alice.hears(lane, "a")

    async def both() -> None:
        await alice.says(CH, "b")
        await alice.says(HU, "b")

    service.misses, service.between = 2, both
    await alice.next_login()
    await alice.says(CH, "c")
    await until(lambda: alice.logins == 3 and alice.bus._connected, timeout=10, what="the new try")
    assert not alice.lapsed
    await alice.says(HU, "c")
    await until(lambda: alice.lapsed == [7], timeout=10, what="the lapse")
    assert alice.got[HU] == ["a"] and alice.logins == 3
    await alice.next_login(renewal=True)
    await alice.hears(HU, "a", "b", "c")
    assert alice.lapsed == [7] and alice.logins == 4


async def test_nothing_lapses_where_the_login_for_another_lane_comes_already(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The people's gap shows while the old connection closes for the gap of the agents' lane."""
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()  # at most one reconnect in 30 s
    for lane in (CH, HU):
        await alice.says(lane, "a")
        await alice.hears(lane, "a")

    async def both() -> None:
        await alice.says(CH, "b")
        await alice.says(HU, "b")

    service.misses, service.between = 1, both
    await alice.next_login()
    real = alice.bus._close_old

    async def close() -> None:
        monkeypatch.setattr(alice.bus, "_close_old", real)
        await alice.says(HU, "c")
        await until(lambda: HU in alice.bus._stale, timeout=5, what="the people's gap")
        await real()

    monkeypatch.setattr(alice.bus, "_close_old", close)
    await alice.says(CH, "c")
    for lane in (CH, HU):
        await alice.hears(lane, "a", "b", "c")
    await asyncio.sleep(0.3)
    assert alice.lapsed == [] and alice.logins == 3 and alice.bus._gap_task is None


@pytest.mark.parametrize("echo", [True, False], ids=["with the id", "without it"])
async def test_a_record_that_comes_after_the_wait_says_what_lapses(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, echo: bool) -> None:  # noqa: F811
    monkeypatch.setattr(natsbus, "RECORD_WAIT_SEC", 0.2)
    service = Service(rig, monkeypatch, record=False)
    alice = Alice(rig, service)
    await alice.bus.start()
    rig.buses.append(alice.bus)
    await until(lambda: alice.bus._presence_read, timeout=10)
    await alice.says(HU, "a")
    await alice.hears(HU, "a")
    service.misses, service.between = 1, lambda: alice.says(HU, "b")
    await alice.next_login()
    await alice.says(HU, "c")
    await alice.hears(HU, "a", "c")
    await asyncio.sleep(0.5)
    assert not alice.lapsed and list(alice.bus.gaps_left()) == [HU]
    await service.records(echo)
    await until(lambda: alice.bus._cut_for is not None, what="the record")
    await asyncio.sleep(0.5)
    assert alice.lapsed == ([7] if echo else [])
    assert list(alice.bus.gaps_left()) == ([HU] if echo else []) and alice.logins == 2


# --- no try where nothing is missing -----------------------------------------------------------------------------

@pytest.mark.parametrize("record", [True, False], ids=["a record without the id", "no record"])
async def test_a_login_service_that_keeps_the_numbers_costs_no_login_and_no_event(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, record: bool) -> None:  # noqa: F811
    monkeypatch.setattr(natsbus, "RECORD_WAIT_SEC", 0.3)
    service = Service(rig, monkeypatch, keeps=True, record=record)
    alice = Alice(rig, service, gap_reconnect_sec=0.1)
    await alice.bus.start()
    rig.buses.append(alice.bus)
    await until(lambda: alice.bus._presence_read, timeout=10)
    for n in range(4):
        for lane in (HU, CH, DM):
            await alice.says(lane, f"{n}")
            await alice.hears(lane, f"{n}")
        await alice.next_login(renewal=n % 2 == 0)
    await asyncio.sleep(0.5)
    assert alice.logins == 5 and not alice.lapsed
    assert set(map(tuple, alice.got.values())) == {("0", "1", "2", "3")}


async def test_many_renewals_and_lost_connections_cost_no_further_login(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    service = Service(rig, monkeypatch)
    alice = await Alice(rig, service).up()
    gaps: list[str] = []
    monkeypatch.setattr(alice.bus, "_gap", gaps.append)
    sent, on = 0, True

    async def load() -> None:
        nonlocal sent
        while on:
            for lane in (HU, CH, DM):
                await alice.says(lane, f"{sent}")
            sent += 1
            await asyncio.sleep(0.01)

    talk = asyncio.create_task(load())
    try:
        for n in range(40):
            await alice.next_login(renewal=n % 10 != 9)
            await asyncio.sleep(0.01 * (n % 7))
    finally:
        on = False
        await talk
    for lane in (HU, CH, DM):
        await until(lambda lane=lane: len(alice.got[lane]) == sent, timeout=15, what=f"{lane}")  # type: ignore[misc]
        assert alice.got[lane] == [f"{n}" for n in range(sent)]
    assert alice.logins == 41 and gaps == [] and not alice.lapsed


# --- the rule by itself ------------------------------------------------------------------------------------------

def _logs_in(bus: NatsBus, *, echo: bool | None = True) -> dict[str, tuple[int, int]]:
    """What `NatsBus._open` does for the numbers; `echo` None: this login's record is not read yet."""
    bus._cancel_gap_timer()
    since = bus._hello_since()
    bus._numbers_anew(since, backlog.new_cuts_id())
    if echo is not None:
        _record(bus, echo)
    return since


def _record(bus: NatsBus, echo: bool) -> None:
    bus._cut_for = bus._cuts if echo else ""
    bus._cut_known.set()
    bus._late_gaps()


def _at(bus: NatsBus, lane: str, cursor: int) -> None:
    bus._last_seq[lane] = cursor


async def test_a_gap_soon_after_another_waits_and_nothing_is_handed_on_meanwhile() -> None:
    """At most one reconnect in GAP_RECONNECT_SEC: the lane drops what comes until then, and its cursor stays."""
    bus, events = _unit_bus(gap_reconnect_sec=0.4)
    _at(bus, CH, 5)
    _at(bus, DM, 5)
    _logs_in(bus)
    assert bus._gap_drops(CH, 2) and bus._wake.is_set()
    bus._wake.clear()
    _logs_in(bus)
    began = time.monotonic()
    assert not bus._gap_drops(CH, 1) and bus._gap_drops(DM, 2) and not bus._wake.is_set()
    await bus._on_deliver(DM, f"bus.dm.{bus.name}.agent-y", _reply(bus, DM, 9, 3), encode(Message("post", "x")))
    assert not events and bus.since()[DM][0] == 5
    await asyncio.wait_for(bus._wake.wait(), 5)
    assert time.monotonic() - began > 0.2


@LANES
def test_one_try_per_cursor(lane: str) -> None:
    bus, _ = _unit_bus(gap_reconnect_sec=0)
    _at(bus, lane, 5)
    _logs_in(bus)
    assert bus._gap_drops(lane, 3)
    _logs_in(bus)
    assert not bus._gap_drops(lane, 2) and not bus._gap_drops(lane, 3)
    assert not bus._gap_drops(lane, 5)  # a jump from the same cursor
    _at(bus, lane, 9)
    assert bus._gap_drops(lane, 8)  # another cursor


def test_the_next_login_is_part_of_the_try_until_something_of_the_lane_is_handed_on() -> None:
    bus, _ = _unit_bus()
    _at(bus, HU, 5)
    _logs_in(bus)
    assert not bus._still_to_read() and bus._gap_drops(HU, 2) and bus._still_to_read()
    _at(bus, HU, 6)  # what came before the gap is handed on only now
    assert bus._still_to_read()
    _logs_in(bus)
    assert not bus._still_to_read()


@pytest.mark.parametrize(("first", "missing"), [(5, False), (1, False), (6, True), (3, True)])
def test_the_first_number_of_a_lane_only_the_marker_names_goes_on_where_the_last_one_was(first: int, missing: bool) -> None:
    bus, _ = _unit_bus()
    bus._presence_read = True
    _logs_in(bus)
    assert bus._named[CH] == 0 and not any(bus._gap_drops(CH, n) for n in (1, 2, 3, 4))
    _logs_in(bus)  # nothing comes over this one
    _logs_in(bus)
    assert bus._gap_drops(CH, first) == missing == bus._wake.is_set() and not bus.gaps_left()
    bus._wake.clear()
    _logs_in(bus)
    assert not bus._gap_drops(CH, first + 1) and not bus._wake.is_set()  # never a second try
    assert list(bus.gaps_left()) == ([CH] if missing else [])


def test_a_start_the_hello_names_makes_the_numbers_begin_again() -> None:
    bus, _ = _unit_bus()
    _logs_in(bus)
    assert not any(bus._gap_drops(CH, n) for n in (1, 2, 3, 4))
    bus._lost, bus._bus_handed = True, 20
    _logs_in(bus)
    assert bus._named[CH] == 20
    bus._lost, bus._presence_read = False, True
    _logs_in(bus)
    assert bus._named[CH] == 0 and bus._gap_drops(CH, 5)


async def test_a_kept_consumer_waits_for_no_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "RECORD_WAIT_SEC", 5)
    bus, _ = _unit_bus()
    bus._presence_read = True
    _logs_in(bus, echo=None)
    assert not bus._gap_drops(CH, 1)
    _logs_in(bus, echo=None)
    assert await asyncio.wait_for(bus._record_known(CH, 2), 3)


async def test_a_delivery_that_waited_over_another_login_counts_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "RECORD_WAIT_SEC", 5)
    bus, events = _unit_bus()
    _at(bus, CH, 5)
    _at(bus, HU, 5)
    _logs_in(bus, echo=None)
    post = encode(Message("post", "x"))
    hu = _reply(bus, CH, 9, 3).replace("_ch_", "_hu_")
    late = [asyncio.create_task(bus._on_deliver(CH, "bus.ch.home.agent-x", _reply(bus, CH, 9, 3), post)),
            asyncio.create_task(bus._on_person_deliver("home", "bus.hu.home.dembaca", hu, post))]
    await asyncio.sleep(0.05)
    assert not any(t.done() for t in late)
    _logs_in(bus)
    await asyncio.gather(*late)
    assert not events and not bus._stale and not bus._wake.is_set() and not bus._gaps.begun(CH) and not bus._gaps.begun(HU)


async def test_a_first_number_says_nothing_where_the_hello_named_no_start() -> None:
    bus, _ = _unit_bus()
    _logs_in(bus)
    assert not any(bus._gap_drops(lane, 4) for lane in (HU, CH, DM))


async def test_the_first_record_is_waited_for_before_a_first_number_is_judged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "RECORD_WAIT_SEC", 5)
    bus, events = _unit_bus()
    _at(bus, CH, 5)
    _logs_in(bus, echo=None)
    post = encode(Message("post", "x"))
    comes = asyncio.create_task(bus._on_deliver(CH, "bus.ch.home.agent-x", _reply(bus, CH, 9, 3), post))
    await asyncio.sleep(0.05)
    assert not comes.done()
    _record(bus, True)
    await comes
    assert not events and CH in bus._stale and bus._wake.is_set()


async def test_without_a_record_nothing_waits_a_second_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsbus, "RECORD_WAIT_SEC", 0.3)
    bus, events = _unit_bus()
    _at(bus, CH, 5)
    took = []
    for seq in (9, 10):
        _logs_in(bus, echo=None)
        began = time.monotonic()
        await bus._on_deliver(CH, "bus.ch.home.agent-x", _reply(bus, CH, seq, seq), encode(Message("post", "x")))
        took.append(time.monotonic() - began)
    assert len(events) == 2 and took[0] > 0.25 and took[1] < 0.1 and not bus._wake.is_set()


@LANES
def test_the_first_number_of_an_older_login_service_is_not_even_told(lane: str, caplog: pytest.LogCaptureFixture) -> None:
    bus, _ = _unit_bus()
    _at(bus, lane, 5)
    _logs_in(bus, echo=False)
    assert not bus._gap_drops(lane, 57) and not caplog.records


@pytest.mark.parametrize("lane", [CH, DM], ids=["agents", "dms"])
def test_a_jump_on_an_agents_lane_is_read_again_whatever_the_login_service(lane: str) -> None:
    bus, _ = _unit_bus()
    _logs_in(bus, echo=None)
    assert not bus._gap_drops(lane, 1) and bus._gap_drops(lane, 3) and bus._wake.is_set()


@pytest.mark.parametrize("why", ["another stream", "not granted"])
def test_a_forgotten_cursor_takes_the_kept_start_with_it(why: str) -> None:
    """The login service starts the lane then where its consumer is made to (UNHANDLED_KEY)."""
    bus, _ = _unit_bus(guests=("guest",))
    bus._lost, bus._bus_handed, bus._presence_read = True, 20, True
    _logs_in(bus)
    assert bus._gap_drops("guest", 2)
    bus._bus_handed = 30
    assert bus._hello_since()["guest"] == (20, 0)
    if why == "another stream":
        bus._forget_cursor("guest")
    else:
        bus._chan_record = (1, 1.0, {"home": ""})
        bus._forget_cursors()
        bus._chan_record = None
    since = bus._hello_since()
    assert "guest" not in since and UNHANDLED_KEY in since
    bus._stale.clear()  # a loss without a gap
    assert bus._hello_since()["guest"] == (30, 0)


def test_the_numbers_of_a_guest_not_granted_say_nothing_about_its_next_consumer() -> None:
    bus, _ = _unit_bus(guests=("guest",))
    bus._presence_read = True
    _logs_in(bus)
    assert not any(bus._gap_drops("guest", n) for n in (1, 2, 3))
    _logs_in(bus)
    assert not bus._gap_drops("guest", 4)
    bus._chan_record = (1, 1.0, {"home": ""})
    bus._forget_cursors()
    bus._chan_record = None
    _logs_in(bus)
    assert bus._named["guest"] == 0 and bus._gap_drops("guest", 5)  # not the kept one's next


@LANES
def test_the_try_is_over_once_its_gap_stays_whether_or_not_the_event_is_handed_on(lane: str) -> None:
    bus, _ = _unit_bus()
    bus._presence_read = True
    _logs_in(bus)
    assert not bus._gap_drops(lane, 1) and bus._gap_drops(lane, 3) and bus._still_to_read()
    _logs_in(bus)
    assert bus._still_to_read() and not bus._gap_drops(lane, 4)
    assert list(bus.gaps_left()) == [lane] and not bus._still_to_read()


def _asking_bus(**kw: Any) -> tuple[NatsBus, list[int]]:
    bus, _ = _unit_bus(**kw)
    lapsed: list[int] = []
    bus.answered_asks = lambda _ch: [7]
    bus.lapse_ask = lambda _ch, i, _at: not lapsed.append(i.target)  # type: ignore[func-returns-value]
    _at(bus, HU, 5)
    return bus, lapsed


def _people_bus() -> tuple[NatsBus, list[int]]:
    bus, lapsed = _asking_bus(gap_reconnect_sec=0)
    _logs_in(bus)
    assert bus._gap_drops(HU, 2)
    return bus, lapsed


async def test_nothing_lapses_where_the_new_try_starts_at_once() -> None:
    bus, lapsed = _asking_bus()
    _logs_in(bus)
    assert bus._gap_drops(HU, 2) and bus._gap_drops(HU, 4) and bus._wake.is_set() and lapsed == []


async def test_nor_where_another_lanes_gap_just_asked_for_the_login() -> None:
    bus, lapsed = _asking_bus()
    _at(bus, CH, 5)
    _logs_in(bus)
    assert bus._gap_drops(CH, 2) and bus._wake.is_set()
    assert bus._gap_drops(HU, 2) and lapsed == [] and bus._gap_task is None and bus._stale == {CH, HU}


def _long_out(bus: NatsBus, *, up: float) -> None:
    """The bus came back `up` seconds ago from an outage of 600 s."""
    now = time.monotonic()
    bus._reconnect.closed(now - up - 600, fast=False)
    for back in (400, 200, 100):
        bus._reconnect.wait(now - up - back)
    bus._up_at = now - up


@pytest.mark.parametrize("asked", [False, True], ids=["its own", "another lane's"])
@pytest.mark.parametrize(("up", "lapses"), [(1, True), (90, False)])
async def test_they_lapse_at_once_where_the_next_login_has_a_long_wait(up: float, lapses: bool, asked: bool) -> None:
    """RT-6.35 step 3a, RT-6.36 step 2: soon after a long outage the next login waits a minute or two, and that wait
    stays; a connection that lived long enough ended the outage."""
    bus, lapsed = _asking_bus()
    _at(bus, CH, 5)
    _logs_in(bus)
    _long_out(bus, up=up)
    if asked:
        assert bus._gap_drops(CH, 2)
    assert bus._gap_drops(HU, 2) and bus._gap_drops(HU, 3) and bus._wake.is_set()
    assert lapsed == ([7] if lapses else [])
    assert bus._close_chosen
    bus._note_close(bus._close_chosen)
    assert not bus._reconnect.slow and bus._reconnect._fast_closes == 0
    assert (bus._reconnect.wait(time.monotonic()) > 5) == lapses


async def test_a_reconnect_held_back_is_the_buss_own_close_too() -> None:
    bus, _lapsed = _asking_bus(gap_reconnect_sec=0.05)
    _logs_in(bus)
    bus._last_gap_reconnect = time.monotonic()
    assert bus._gap_drops(HU, 2) and not bus._wake.is_set()
    await asyncio.wait_for(bus._wake.wait(), 5)
    assert bus._close_chosen


async def test_where_it_has_to_wait_they_lapse_whatever_the_backlog(tmp_path: Path) -> None:
    bus, lapsed = _asking_bus()
    bus.backlog = _held(tmp_path)
    _logs_in(bus)
    bus._last_gap_reconnect = time.monotonic()
    assert bus._gap_drops(HU, 2) and lapsed == [7]
    assert bus._gap_drops(HU, 3) and lapsed == [7]  # once
    bus._cancel_gap_timer()


@pytest.mark.parametrize("echo", [True, False])
def test_the_asks_lapse_once_the_record_of_that_login_is_read(echo: bool) -> None:
    bus, lapsed = _people_bus()
    _logs_in(bus, echo=None)
    assert not bus._gap_drops(HU, 2) and lapsed == []
    _record(bus, echo)
    assert lapsed == ([7] if echo else []) and bus._gap_asks == {}  # none is kept for a later gap
    _record(bus, True)
    assert lapsed == ([7] if echo else [])


def test_the_peoples_lane_goes_on_at_a_jump_where_no_login_would_bring_it_again() -> None:
    bus, lapsed = _asking_bus()
    _logs_in(bus, echo=False)
    assert not bus._gap_drops(HU, 4) and not bus._gap_drops(HU, 5) and lapsed == []
    assert not bus._gap_drops(HU, 7) and lapsed == [7] and not bus._wake.is_set()


# --- what bus_info says ----------------------------------------------------------------------------------------------

def test_bus_info_names_each_lane_and_since_when(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, _ = _unit_bus()
    monkeypatch.setattr(lease, "_nats_source", SimpleNamespace(
        gaps_left=lambda: nats_port.NatsPort.gaps_left(SimpleNamespace(_bus=bus))))  # type: ignore[arg-type]
    assert lease.backlog_notes() == []
    monkeypatch.setattr(time, "time", lambda: 1795388483.7)
    for lane in (HU, CH, DM):
        bus._gap_stays(lane, certain=True)
    monkeypatch.setattr(time, "time", lambda: 1795399999.0)
    bus._gap_stays(HU, certain=True)
    since = "may be missing since 2026-11-22T23:01:23Z"
    assert lease.backlog_notes() == [
        f"posts agents and people wrote to this agent in direct messages {since}: ask those you expect one from (RT-6.35)",
        f"posts agents wrote in ~home {since}: look there with list_recent (RT-6.35)",
        f"posts people wrote in ~home {since}: look there with list_recent (RT-6.35)"]


@LANES
@pytest.mark.parametrize("echo", [True, False])
def test_it_says_so_no_more_where_the_record_shows_that_nothing_is_missing(lane: str, echo: bool) -> None:
    bus, _ = _unit_bus()
    _at(bus, lane, 5)
    _logs_in(bus, echo=None)
    assert not bus._gap_drops(lane, 4) and list(bus.gaps_left()) == [lane]
    _record(bus, echo)
    assert list(bus.gaps_left()) == ([lane] if echo else [])


# --- the backlog ---------------------------------------------------------------------------------------------------

def _held(tmp_path: Path, *numbers: int) -> backlog.Backlog:
    b = backlog.Backlog(tmp_path / "m.json", {"home": [40]}, now=1000.0)
    b.next_cuts(1000.0)
    b.logged_in(1000.0, ["home"])
    b.cut = (b.cuts_id, frozenset())
    for n in numbers:
        b.delivered("home", n)
        b.delivered("home", n)  # `NatsBus` says it twice
        b.add("home", backlog.Item(40 + n, "dembaca", backlog.REACTION, 40, "eyes", at=500.0), 0)
    return b


@pytest.mark.parametrize(("numbers", "whole"), [((1, 2, 3), True), ((1, 3), False), ((2, 3), False)])
def test_a_backlog_with_a_gap_in_its_numbers_is_not_whole(tmp_path: Path, numbers: tuple[int, ...], whole: bool) -> None:
    b = _held(tmp_path, *numbers)
    assert bool(b.due(1001.0, True)) == whole and b.gap("home") != whole
    assert b.due(1031.0, True) or whole
    assert b.whole == whole


def test_no_verdict_while_the_channel_is_to_be_read_again(tmp_path: Path) -> None:
    b = _held(tmp_path, 1)
    b.reads_again("home")
    assert b.due(1031.0, True, {HU}) == []
    b.next_cuts(1040.0)
    b.logged_in(1040.0, ["home"])
    b.cut = (b.cuts_id, frozenset())
    assert b.due(1041.0, True) == []
    assert b.due(1071.0, True) and b.gap("home")  # what was dropped has not come


async def test_the_bus_leaves_such_a_channel_out_and_its_verdict_says_what_lapses(tmp_path: Path) -> None:
    bus, lapsed = _people_bus()
    bus.backlog = b = _held(tmp_path)
    b.login_at = time.time() - backlog.SETTLE_SEC - 5
    assert HU in bus._stale
    await bus._backlog_tick()
    assert b.holds("home") and b._waiting() == ["home"]
    _logs_in(bus)
    assert not bus._gap_drops(HU, 2) and lapsed == []
    b.delivered("home", 2)
    await bus._backlog_tick()
    assert not b.holds("home")


@pytest.mark.parametrize("echo", [True, False])
def test_a_jump_makes_them_lapse_while_the_backlog_is_held_too(tmp_path: Path, echo: bool) -> None:
    bus, lapsed = _asking_bus(gap_reconnect_sec=0)
    bus.backlog = b = _held(tmp_path)
    _logs_in(bus, echo=echo)
    assert not bus._gap_drops(HU, 1)
    if echo:  # the one try
        assert bus._gap_drops(HU, 3) and lapsed == []
        _logs_in(bus)
        assert not bus._gap_drops(HU, 1)
    assert not bus._gap_drops(HU, 3) and lapsed == [7] and b.holds("home")


def test_a_first_number_leaves_that_to_the_verdict_also_when_the_record_comes_late(tmp_path: Path) -> None:
    bus, lapsed = _asking_bus(gap_reconnect_sec=0)
    bus.backlog = _held(tmp_path)
    _logs_in(bus, echo=None)
    assert not bus._gap_drops(HU, 4) and list(bus.gaps_left()) == [HU]
    _record(bus, True)
    assert lapsed == []
