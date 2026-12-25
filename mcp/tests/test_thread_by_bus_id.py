"""#1629 (RT-6.42 step 11): `get_thread` by a bus id this session's memory lacks reads the thread
from the bridge's history (`nats_thread`, only while the bridge's signal names piece 13), shows
the memory's own posts first and never a post twice, and takes nothing from a copy but its bus id.
Only the tool reads that way (`shown_thread`): the checks that decide by a thread (`thread`,
`server._in_my_thread`) stay unsure on it and ask no bridge.

Against a fake bridge on a real nats-server (the rig of test_natsbus.py, CB_TEST_NATS=1).
"""

from typing import Any

import pytest
from fakes import WORK
from test_natsbus import Rig
from test_planb_piece5b import (
    BOT,
    HOME,
    P2,
    Bridge,
    Refused,
    _account,
    _now,
    _post,
    _result,
    _setup,
)

from choirbus import nats_port, server
from choirbus.model import BusNotFound, Post
from choirbus.nats_port import NatsPort

ROOT_MM = "k" * 26  # the root's copy in Mattermost
REPLY_MM = "m" * 26  # an agent's reply's copy


def _pieces(port: NatsPort, monkeypatch: pytest.MonkeyPatch, *pieces: int) -> None:
    assert port._bus is not None
    monkeypatch.setattr(port._bus, "bridge_pieces", lambda _ch: frozenset(pieces))


def _thread(port: NatsPort, base: int) -> list[dict[str, Any]]:
    """A thread whose root and one agent reply are copies, and a person's reply between them."""
    prefix = port._s.props_prefix
    alice = _account("alice-anchor", name="alice")
    return [
        _post(ROOT_MM, message="TASK from before", bot=True, create_at=base - 3000,
              props={f"{prefix}nats_id": "n1:home:5"}),
        _post(P2, message="a person's reply", anchor="alice-anchor", account=alice,
              create_at=base - 2000, root=ROOT_MM),
        _post(REPLY_MM, message="the copy's text", bot=True, create_at=base - 1000, root=ROOT_MM,
              props={f"{prefix}nats_id": "n1:home:6"}),
    ]


async def test_an_older_thread_is_read_from_the_history_by_its_bus_id(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    rows = _thread(port, _now() * 1000)
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)) as bridge:
            got = await port.shown_thread("n1:home:5")
        assert bridge.asked == [{"channel": HOME, "nats_thread": "n1:home:5", "limit": nats_port.HISTORY_LIMIT}]
        assert got.root_id == "n1:home:5"
        assert [p.id for p in got.posts] == ["n1:home:5", P2, "n1:home:6"]
        assert got.posts[1].root_id == "n1:home:5" and got.posts[2].root_id == "n1:home:5"
        # a copy keeps Mattermost's author: never taken for its NATS sender (#1629, trust)
        assert got.posts[0].user_id == BOT and got.posts[2].user_id == BOT
        assert got.posts[1].user_id == "hu:alice-anchor"
    finally:
        await port.stop()


async def test_what_the_memory_holds_counts_and_no_post_stands_twice(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reply in memory whose root the memory let go: the history is asked by the root's bus
    id, and the memory's reply stands, not its copy."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 13)
    base = _now() * 1000
    mine = Post(id="n1:home:6", channel_id=WORK, root_id="n1:home:5", user_id="agent",
                create_at=base - 1000, message="from memory")
    port._posts.setdefault(HOME, type(port._posts.get(HOME, {}))())[6] = mine  # type: ignore[index]
    rows = _thread(port, base)
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)) as bridge:
            got = await port.shown_thread("n1:home:6")
        assert bridge.asked[0]["nats_thread"] == "n1:home:5"
        assert [p.id for p in got.posts] == ["n1:home:5", P2, "n1:home:6"]
        assert got.posts[2].message == "from memory"
    finally:
        await port.stop()


async def test_a_bridge_without_piece_13_is_not_asked(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """An older bridge refuses the payload's key: the session asks only while the signal names
    13, and says why the thread is not there."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 8, 10)
    try:
        async with Bridge(rig, lambda _p: _result([], thread=ROOT_MM)) as bridge:
            with pytest.raises(BusNotFound, match="reads no thread by its bus id"):
                await port.shown_thread("n1:home:5")
        assert bridge.asked == []
    finally:
        await port.stop()


async def test_a_bus_id_the_history_does_not_have_either_says_so(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge's `not_found` (no copy, or a reused number whose copy names another post)."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 13)
    try:
        async with Bridge(rig, lambda _p: Refused("the bridge knows no copy of that post in this channel",
                                                  "not_found")):
            with pytest.raises(BusNotFound, match="the channel's history has no copy of it either"):
                await port.shown_thread("n1:home:5")
    finally:
        await port.stop()


async def test_a_copy_of_another_channel_in_the_answer_keeps_its_mattermost_id(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a bot's post whose nats_id names this channel takes a bus id: a person's post with
    a forged prop, or a copy naming another channel, stays as Mattermost has it."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 13)
    prefix = port._s.props_prefix
    base = _now() * 1000
    rows = _thread(port, base)
    rows[1]["props"] = {f"{prefix}nats_id": "n1:home:9"}  # a person's post: no copy
    rows[2]["props"] = {f"{prefix}nats_id": "n1:other:6"}
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)):
            got = await port.shown_thread("n1:home:5")
        assert [p.id for p in got.posts] == ["n1:home:5", P2, REPLY_MM]
    finally:
        await port.stop()


async def test_the_checks_that_decide_by_a_thread_ask_no_bridge_and_stay_unsure(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review of #1634: a copy read under its bus id would read as the original, so whose
    thread a reply is (RT-6.63 step 5) stays None, unsure, for a thread outside the memory."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 13)
    rows = _thread(port, _now() * 1000)
    monkeypatch.setattr(server, "_get_client", lambda: port)
    server._my_threads.clear()
    item = {"post": {"id": "n1:home:7", "root_id": "n1:home:5"}}
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)) as bridge:
            with pytest.raises(BusNotFound, match="not in this session's NATS memory"):
                await port.thread("n1:home:5")
            assert await server._in_my_thread(item, "agent") is None
            assert await server._in_my_thread(item, "agent", copies_unsure=True) is None
        assert bridge.asked == []
    finally:
        await port.stop()


async def test_the_root_comes_first_when_the_bridge_copied_it_late(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """After an outage the bridge may copy the root after replies the memory holds."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 13)
    base = _now() * 1000
    mine = Post(id="n1:home:6", channel_id=WORK, root_id="n1:home:5", user_id="agent",
                create_at=base - 5000, message="from memory")
    port._posts.setdefault(HOME, type(port._posts.get(HOME, {}))())[6] = mine  # type: ignore[index]
    rows = _thread(port, base)  # the root's copy at base - 3000: after the reply
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)):
            got = await port.shown_thread("n1:home:6")
        assert got.order[0] == "n1:home:5"
        assert list(got.order) == ["n1:home:5", "n1:home:6", P2]
    finally:
        await port.stop()


async def test_a_persons_root_the_history_does_not_give_is_refused_with_its_reason(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reply in memory to a person's post: its root's thread is read by the Mattermost id,
    and a read that gives nothing is refused with a word, never an empty thread (#856)."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 13)
    mine = Post(id="n1:home:6", channel_id=WORK, root_id=P2, user_id="agent",
                create_at=_now() * 1000, message="to a person")
    port._posts.setdefault(HOME, type(port._posts.get(HOME, {}))())[6] = mine  # type: ignore[index]
    port._note_mm(P2, HOME)
    try:
        async with Bridge(rig, lambda _p: "the bridge could not read that thread"):
            with pytest.raises(BusNotFound, match="the thread's root is a person's post"):
                await port.shown_thread("n1:home:6")
    finally:
        await port.stop()
