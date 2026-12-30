"""RT-6.65 step 1: people's and agents' posts of a channel come through two consumers, so an agent's later post may be
handed on before a person's earlier event arrives. The position that post gave (`Backlog.begin`) then goes back before
the event, so what is not handed over yet is read again by the next connection, the join or the next process.

Against a real nats-server (CB_TEST_NATS=1), with the stand-ins of test_leave_rejoin_live; the order is forced by
holding the people's deliveries until the agent's post was handed on.
"""
# ruff: noqa: F811 — the fixtures imported from other tests are taken by name

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_backlog_after_name import stored
from test_leave_rejoin_live import HOME, World, world  # noqa: F401
from test_live_before_name import Early
from test_lost_posts import _drop, _person
from test_natsbus import until

from choirbus import backlog, identity, nats_port, server, stats
from choirbus.nats_port import NatsPort
from choirbus.natsbus import NatsBus


class Crossed(Early):
    """alice's session, held once its start is through and before it has its name; its file holds no position. An ask is
    known to the bus only with the name (a predecessor's, copied with it)."""

    def __init__(self, w: World, monkeypatch: pytest.MonkeyPatch) -> None:
        resolve = NatsPort.resolve
        super().__init__(w, monkeypatch)
        monkeypatch.setattr(NatsPort, "resolve", resolve)
        self.arrives = asyncio.Event()
        self.arrives.set()
        start, deliver, open_asks = NatsPort.start, NatsBus._on_person_deliver, nats_port._open_ask_seqs

        async def started(port: NatsPort, *a: Any) -> None:
            await start(port, *a)
            await self.named.wait()

        async def crossed(bus: NatsBus, *a: Any) -> None:
            await self.arrives.wait()
            await deliver(bus, *a)

        monkeypatch.setattr(NatsPort, "start", started)
        monkeypatch.setattr(NatsBus, "_on_person_deliver", crossed)
        monkeypatch.setattr(nats_port, "_open_ask_seqs", lambda k, n: open_asks(k, n) if stats.bot_id() else {})

    @property
    def bus(self) -> NatsBus:
        bus = self.w.port._bus
        assert bus is not None
        return bus  # type: ignore[return-value]

    def another(self) -> None:
        """The next start is another process's: it knows only the files."""
        identity.reset()
        stats.set_user("")
        self.w.port._backlog_prior = {}

    async def heard_a_yes(self) -> None:
        """An earlier process, under another name, told the agent the yes."""
        self.named.set()
        await self.w.start()
        await self.says("chat")
        (got,) = await self.answers()
        assert got["answer"] == "yes"
        await server.wait_for_events(timeout_sec=0.2)  # the next read hands the last one over
        await self.ends()
        backlog.marks_path(self.w.me).unlink()
        self.named = asyncio.Event()
        self.another()

    async def held_up(self, what: str) -> int:
        """The person's event, and an agent's later post handed on before it: the event's place in the stream."""
        self.arrives.clear()
        before = await self.w.auth._last()
        if what == "post":
            await _person(self.w.rig, HOME, {"kind": "post", "mm": "p" * 26, "text": f"@{self.w.me} hello"})
        else:
            kind, emoji = {"yes": ("reaction", "+1"), "no": ("reaction", "-1"), "withdrawal": ("unreaction", "+1")}[what]
            await _person(self.w.rig, HOME, {"kind": kind, "mm": "a" * 26, "emoji": emoji, "ref": self.ask})
        seq = await stored(self.w, before)
        await self.w.mention("later")
        await until(lambda: self.bus._bus_handed > seq, what="the agent's post handed on")
        assert backlog.load_marks(self.path).seq == {HOME: seq + 1}
        return seq

    async def comes(self) -> None:
        self.arrives.set()
        await until(lambda: "hu." + HOME in self.bus._live_tries, what="the person's event")

    @property
    def path(self) -> Path:
        return backlog.marks_path(self.w.me)

    async def breaks_off(self, how: str) -> None:
        """The bus ends or loses its connection, and what comes after it is up."""
        if how == "reconnect":
            first = self.bus._nc
            await _drop(self.bus)
            await until(lambda: self.bus._nc is not first and self.bus._connected, timeout=10, what="a new connection")
        elif how == "join":
            await self.w.leave()
            self.named.set()
            await self.w.back()
        else:
            await self.ends()
            self.another()
            server._start_nats()


@pytest.fixture
async def crossed(world: World, monkeypatch: pytest.MonkeyPatch) -> Crossed:
    monkeypatch.setattr(backlog, "SKEW_SEC", 0.0)  # as if minutes lay between two starts, not a second
    identity.reset()
    stats.set_user("")
    c = Crossed(world, monkeypatch)
    await c.asks()
    return c


def test_only_the_position_an_agents_post_gave_goes_back(tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    b = backlog.Backlog(path, {})
    b.begin(HOME, 50, 1.0)
    b.pin(HOME, 40)
    assert backlog.load_marks(path).seq == {HOME: 39}
    b.reset(HOME)  # a stream made anew
    b.handled(HOME, 39)
    b.pin(HOME, 30)
    assert backlog.load_marks(path).seq == {HOME: 39}, "a person's event moved it"
    kept = backlog.Backlog(path, {})
    kept.close(HOME)
    kept.pin(HOME, 30)
    assert backlog.load_marks(path).seq == {HOME: 39}, "the file held it"


def test_an_event_at_the_streams_first_place_leaves_the_position(tmp_path: Path) -> None:
    """A position of 0 is none: what comes after the agent's post is read again at least."""
    b = backlog.Backlog(tmp_path / "m.json", {})
    b.begin(HOME, 2, 1.0)
    b.pin(HOME, 1)
    assert backlog.load_marks(b.path).seq == {HOME: 2}


@pytest.mark.parametrize("taken_back", [False, True])
async def test_a_yes_that_waits_over_a_reconnect_is_followed_by_what_ended_it(crossed: Crossed,
                                                                              taken_back: bool) -> None:
    """A channel without a backlog has no verdict: the next connection brings the yes and what came after it in order."""
    await crossed.logged_in()
    await crossed.says("chat")
    await crossed.comes()
    first = crossed.bus._nc
    await _drop(crossed.bus)
    if taken_back:
        await _person(crossed.w.rig, HOME, {"kind": "unreaction", "mm": "a" * 26, "emoji": "+1", "ref": crossed.ask})
    await until(lambda: crossed.bus._nc is not first and crossed.bus._connected, timeout=10, what="a new connection")
    got = await crossed.hears()
    if taken_back:
        assert not got or got[-1]["withdrawn"] is True
    else:
        assert [i["answer"] for i in got] == ["yes"]


@pytest.mark.parametrize("how", ["stop", "join", "reconnect"])
@pytest.mark.parametrize("what", ["post", "yes", "withdrawal", "no"])
async def test_a_persons_event_after_an_agents_later_post_is_read_again(crossed: Crossed, what: str, how: str) -> None:
    if what in ("withdrawal", "no"):
        await crossed.heard_a_yes()
    await crossed.logged_in()
    seq = await crossed.held_up(what)
    await crossed.comes()
    await crossed.breaks_off(how)
    (got,) = await crossed.hears()
    if what == "withdrawal":
        assert got["withdrawn"] is True
    elif what != "post":
        assert got["answer"] == what and got["from_trusted_human"] is True
    await until(lambda: backlog.load_marks(crossed.path).seq.get(HOME, 0) >= seq, what="the position")


@pytest.mark.parametrize("what", ["post", "withdrawal"])
async def test_the_same_where_the_hand_over_fails_after_the_name(crossed: Crossed, monkeypatch: pytest.MonkeyPatch,
                                                                 what: str) -> None:
    if what == "withdrawal":
        await crossed.heard_a_yes()
    crossed.named.set()
    await crossed.w.start()
    await crossed.held_up(what)
    with monkeypatch.context() as m:
        m.setattr(crossed.w.port, "_tell_person", lambda *_a, **_kw: 1 / 0)
        await crossed.comes()
        await crossed.breaks_off("stop")
    assert len(await crossed.hears()) == 1
