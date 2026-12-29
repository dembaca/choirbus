"""A planned renewal hands over what the old connection already received (RT-6.36 step 2, #1348).

The consumers push without acks and move on as they send, so a message whose handler was still
queued at the close was gone. A renewal ends the delivery first and lets the handlers finish; the
durable consumers keep their position while nobody listens."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import pytest
from test_natsbus import Rig, _api, _login_service, rig, until  # noqa: F401 — the live fixture

from choirbus import natsbus
from choirbus.natsbus import BUS_STREAM, Event, NatsBus, NatsSettings, PersonEvent, parse_ack

ANCHOR = "a~b"


def _person_post(n: int) -> bytes:
    return json.dumps({"v": 1, "kind": "post", "mm": f"{n:026d}", "name": "anna", "text": f"p{n}"}).encode()


async def _people_consumer(r: Rig, name: str, since: dict[str, Any] | None = None) -> None:
    """`<name>_hu_home` as the login service makes it (consumers/manager.go): new posts, no ack; with
    the hello's people cursor (`@hu.home`, SinceHu) made anew one message after it, at every login,
    a renewal's too (ensureConsumer, start)."""
    cfg: dict[str, Any] = {
        "durable_name": f"{name}_hu_home", "deliver_subject": f"deliver.{name}.hu.home", "ack_policy": "none",
        "deliver_policy": "new", "filter_subjects": ["bus.ans.home.*", "bus.hu.home.*"],
        "inactive_threshold": 3_600_000_000_000, "metadata": {"agent": name}}
    cursor = (since or {}).get(natsbus.HU_SINCE + "home")
    if cursor:
        seq = cursor[0] if isinstance(cursor, tuple) else cursor
        cfg["deliver_policy"], cfg["opt_start_seq"] = "by_start_sequence", seq + 1
        r_ = await r.admin.request(f"$JS.API.CONSUMER.DELETE.BUS.{name}_hu_home", b"", timeout=5)
        assert json.loads(r_.data).get("error", {}).get("err_code") in (None, 10014), r_.data
    await _api(r.admin, f"$JS.API.CONSUMER.CREATE.BUS.{name}_hu_home", {"stream_name": "BUS", "config": cfg})


_TEXT = re.compile(rb'"text"\s*:\s*"([ap]\d+)"')


def _text(data: bytes) -> str:
    m = _TEXT.search(data)
    return m.group(1).decode() if m else ""


@dataclass
class _Trace:
    """What reached bob's bus, for a failure's report (#1446): each raw delivery from the
    connection (text -> (connection number, stream seq, consumer seq)), the consumer sequences
    in order of arrival per kind, and the texts whose handler began."""
    conns: list[Any] = field(default_factory=list)  # the connections themselves: an id() is reused
    raw: dict[str, list[tuple[int, int, int]]] = field(default_factory=dict)
    cseqs: dict[str, list[tuple[int, int]]] = field(default_factory=lambda: {"a": [], "p": []})
    entered: set[str] = field(default_factory=set)
    sent: list[str] = field(default_factory=list)  # what the test posted, in order
    got: list[str] = field(default_factory=list)  # what bob's handlers saw, in order

    def conn(self, bus: NatsBus) -> int:
        nc = bus._nc
        for i, known in enumerate(self.conns):
            if known is nc:
                return i
        self.conns.append(nc)
        return len(self.conns) - 1

    def install(self, bus: NatsBus) -> None:
        on_deliver, on_person = bus._on_deliver, bus._on_person_deliver

        def note(kind: str, reply: str | None, data: bytes) -> None:
            ack = parse_ack(reply)
            if ack is None:
                return
            c = self.conn(bus)
            self.raw.setdefault(_text(data), []).append((c, ack.stream_seq, ack.consumer_seq))
            self.cseqs[kind].append((c, ack.consumer_seq))

        async def deliver(where: str, subject: str, reply: str | None, data: bytes, headers: Any = None) -> None:
            note("a", reply, data)
            await on_deliver(where, subject, reply, data, headers)

        async def person(channel: str, subject: str, reply: str | None, data: bytes, headers: Any = None) -> None:
            note("p", reply, data)
            await on_person(channel, subject, reply, data, headers)

        bus._on_deliver = deliver  # type: ignore[method-assign]
        bus._on_person_deliver = person  # type: ignore[method-assign]


async def _slow_bob(r: Rig, wait: float, got: list[str], trace: _Trace | None = None) -> NatsBus:
    """bob's bus with handlers that take `wait` seconds for each post, an agent's or a person's."""
    login, name = r.logins["bob"], r.names["bob"]

    async def on_event(ev: Event) -> None:
        if trace is not None:
            trace.entered.add(ev.message.text)
        await asyncio.sleep(wait)
        got.append(ev.message.text)

    async def on_person(ev: PersonEvent) -> None:
        if trace is not None:
            trace.entered.add(ev.message.text)
        await asyncio.sleep(wait)
        got.append(ev.message.text)

    ref: list[NatsBus] = []

    async def at_login(call: int) -> None:  # what the login service does at each login
        since = ref[0]._hello_since() if ref else {}  # what the host's hello carries, people's cursor too
        await _login_service(r.admin, name, ["home"], since)
        await _people_consumer(r, name, since)

    login.hook = at_login
    bus = NatsBus(NatsSettings(servers=(r.url,), home="home"), login, "bob", on_event, on_person=on_person,
                  heartbeat_sec=0.2)
    ref.append(bus)
    if trace is not None:
        trace.install(bus)
    await bus.start()
    r.buses.append(bus)
    return bus


async def test_the_answer_of_a_request_under_way_is_not_drained(rig: Rig) -> None:  # noqa: F811
    """A request to the bridge waits on a subscription of its own (requests.request): the drain ends
    the feeds and leaves it, so an answer that comes before the close still arrives."""
    bus = await _slow_bob(rig, 0, [])
    got: list[bytes] = []

    async def on_answer(msg: Any) -> None:
        got.append(msg.data)

    nc: Any = bus._nc
    await nc.subscribe(f"deliver.{bus.name}.req.r1", cb=on_answer)
    assert await bus._drain_feeds() == []
    assert [s.subject for s in nc._subs.values()] == [f"deliver.{bus.name}.req.r1"]
    await rig.admin.publish(f"deliver.{bus.name}.req.r1", b"answer")
    await until(lambda: got == [b"answer"], what="the answer")


def _renew(bus: NatsBus) -> None:
    """What _renew_after does when the credential is about to expire."""
    bus._planned = True
    bus._wake.set()


async def _position(r: Rig, consumer: str) -> int:
    info: dict[str, Any] = await _api(r.admin, f"$JS.API.CONSUMER.INFO.BUS.{consumer}")
    return int(info["delivered"]["stream_seq"])


async def test_a_renewal_lets_the_queued_handlers_finish(rig: Rig) -> None:  # noqa: F811
    """Posts of agents and people pushed to the old connection, their handlers still queued and
    nothing handed yet (so no `since` to restart from), all arrive once and in order."""
    alice, _ = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.05, got)
    for i in range(8):
        await alice.post("home", f"a{i}")
        await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(i))
    await rig.admin.flush()
    old = bob._nc
    assert old is not None
    assert len(got) < 16, "the handlers are not slow enough to be caught by the renewal"
    _renew(bob)
    await until(lambda: bob._nc is not old and bob.connected, timeout=10)
    await alice.post("home", "a8")
    await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(8))
    await until(lambda: "a8" in got and "p8" in got, timeout=10)
    assert [t for t in got if t[0] == "a"] == [f"a{i}" for i in range(9)]
    assert [t for t in got if t[0] == "p"] == [f"p{i}" for i in range(9)]


async def test_the_durable_consumers_keep_their_position_while_the_renewal_is_away(rig: Rig) -> None:  # noqa: F811
    """What is posted between the end of the delivery and the new connection waits in the stream:
    the consumer's position stays, and the new connection gets it."""
    alice, _ = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.0, got)
    name = rig.names["bob"]
    before = {c: await _position(rig, f"{name}_{c}") for c in ("ch_home", "hu_home")}
    login, inner = rig.logins["bob"], rig.logins["bob"].hook
    assert inner is not None

    async def at_login(call: int) -> None:
        # the old connection is closed, the new one not open
        await alice.post("home", "a0")
        await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(0))
        await rig.admin.flush()
        await asyncio.sleep(0.2)
        assert {c: await _position(rig, f"{name}_{c}") for c in before} == before
        await inner(call)

    login.hook = at_login
    _renew(bob)
    await until(lambda: "a0" in got and "p0" in got, timeout=10)
    assert sorted(got) == ["a0", "p0"]


async def _stream_seqs(r: Rig) -> dict[str, tuple[int, str]]:
    """Every post's text in the BUS stream -> (stream seq, subject)."""
    info = await _api(r.admin, f"$JS.API.STREAM.INFO.{BUS_STREAM}")
    out: dict[str, tuple[int, str]] = {}
    for seq in range(int(info["state"]["first_seq"]), int(info["state"]["last_seq"]) + 1):
        resp = await r.admin.request(f"$JS.API.STREAM.MSG.GET.{BUS_STREAM}", json.dumps({"seq": seq}).encode(),
                                     timeout=5)
        msg = json.loads(resp.data).get("message")
        if msg:
            out.setdefault(_text(base64.b64decode(msg.get("data", ""))), (seq, msg["subject"]))
    return out


def _holes(seqs: list[tuple[int, int]]) -> list[str]:
    """The consumer sequences that never reached the bus: (connection, after, before)."""
    out = []
    for (c0, s0), (c1, s1) in zip(seqs, seqs[1:], strict=False):
        if s1 > s0 + 1:
            out.append(f"conn {c0}->{c1}: {s0 + 1}..{s1 - 1}")
    return out


def _consumer_line(kind: str, i: dict[str, Any], trace: _Trace) -> str:
    return (f"consumer {kind}: delivered={i['delivered']} ack_floor={i['ack_floor']} "
            f"num_ack_pending={i.get('num_ack_pending')} num_redelivered={i.get('num_redelivered')} "
            f"num_pending={i.get('num_pending')} consumer-seq holes={_holes(trace.cseqs[kind])}")


def _missing_line(t: str, stream: dict[str, tuple[int, str]], consumers: dict[str, Any], trace: _Trace) -> str:
    seq, subject = stream.get(t, (0, ""))
    pos = int(consumers[t[0]]["delivered"]["stream_seq"])
    return (f"  {t}: stream seq {seq or 'NOT IN STREAM'} {subject}; consumer past it: {seq <= pos}; "
            f"raw deliveries (conn, sseq, cseq): {trace.raw.get(t, [])}; handler began: {t in trace.entered}")


async def _late_or_never(missing: list[str], got: list[str]) -> str:
    """Waits 60 s more and says which missing posts came late and which never."""
    try:
        await until(lambda: all(t in got for t in missing), timeout=60)
    except AssertionError:
        pass
    late = [t for t in missing if t in got]
    return f"after 60 s more: late {late}; never {[t for t in missing if t not in got]}"


async def _explain(r: Rig, trace: _Trace, said: str) -> str:
    """A failure's report (#1446): for each missing post whether it is in the stream, how far its
    consumer got, whether it reached the bus and its handler; then, after 60 s more, which came
    late and which never."""
    name, got = r.names["bob"], trace.got
    missing = [t for t in trace.sent if t not in set(got)]
    stream = await _stream_seqs(r)
    consumers = {kind: await _api(r.admin, f"$JS.API.CONSUMER.INFO.{BUS_STREAM}.{name}_{c}")
                 for kind, c in (("a", "ch_home"), ("p", "hu_home"))}
    lines = [f"{said}; {len(missing)} missing; {len(trace.conns)} connections"]
    lines += [_consumer_line(kind, i, trace) for kind, i in consumers.items()]
    lines += [_missing_line(t, stream, consumers, trace) for t in missing]
    lines.append(await _late_or_never(missing, got))
    return "\n".join(lines)


async def _all_arrive(r: Rig, trace: _Trace) -> None:
    """Every post sent reaches bob within 20 s, or the failure says how far each missing one came."""
    said = f"{len(trace.got)} of {len(trace.sent)}"
    try:
        await until(lambda: len(trace.got) >= len(trace.sent), timeout=20, what=said)
    except AssertionError:
        raise AssertionError(await _explain(r, trace, f"timed out: {said}")) from None


async def test_many_renewals_under_load_lose_and_repeat_nothing(rig: Rig) -> None:  # noqa: F811
    """RT-6.36 step 2: six planned renewals while agents and people post lose and repeat nothing.
    A failure says, for each missing post, how far it came (#1446)."""
    alice, _ = await rig.agent("alice")
    trace = _Trace()
    got, sent = trace.got, trace.sent
    bob = await _slow_bob(rig, 0.004, got, trace)
    stop = asyncio.Event()

    async def talk() -> None:
        i = 0
        while not stop.is_set():
            await alice.post("home", f"a{i}")
            await rig.admin.publish(f"bus.hu.home.{ANCHOR}", _person_post(i))
            sent.extend((f"a{i}", f"p{i}"))
            i += 1
            await asyncio.sleep(0.005)

    talker = asyncio.create_task(talk())
    for _ in range(6):
        old = bob._nc
        await asyncio.sleep(0.15)
        _renew(bob)
        await until(lambda old=old: bob._nc not in (None, old) and bob.connected, timeout=10)  # type: ignore[misc]
    stop.set()
    await talker
    await rig.admin.flush()
    await _all_arrive(rig, trace)
    await asyncio.sleep(0.2)
    for kind in "ap":
        assert [t for t in got if t[0] == kind] == [t for t in sent if t[0] == kind]


async def test_a_handler_that_never_ends_holds_the_renewal_up_only_for_a_while(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:  # noqa: F811
    monkeypatch.setattr(natsbus, "DRAIN_SEC", 0.3)
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    alice, _ = await rig.agent("alice")
    bob = await _slow_bob(rig, 3600, [])
    await alice.post("home", "stuck")
    await asyncio.sleep(0.2)
    old = bob._nc
    _renew(bob)
    await until(lambda: bob._nc not in (None, old) and bob.connected, timeout=5)
    assert "still busy" in caplog.text


async def test_a_handler_that_posts_does_not_block_the_renewal(rig: Rig) -> None:  # noqa: F811
    """The drain holds no send lock: a queued handler that sends itself finishes too."""
    alice, a_ev = await rig.agent("alice")
    got: list[str] = []
    bob = await _slow_bob(rig, 0.0, got)

    async def answer(ev: Event) -> None:
        if ev.sender == alice.name:
            await asyncio.sleep(0.05)
            await bob.post("home", f"re {ev.message.text}")

    bob._on_event = answer
    for i in range(4):
        await alice.post("home", f"a{i}")
    old = bob._nc
    _renew(bob)
    await until(lambda: bob._nc not in (None, old) and bob.connected, timeout=4)
    await until(lambda: len([e for e in a_ev if e.sender == bob.name]) == 4, timeout=5)
