"""#1629 (RT-6.42 step 11): `get_thread` by a bus id this session's memory lacks reads the thread
from the bridge's history (`nats_thread`, only while the bridge's signal names piece 13), shows
the memory's own posts first and never a post twice, and takes nothing from a copy but its bus id.
Only the tool reads that way (`shown_thread`): the checks that decide by a thread (`thread`,
`server._in_my_thread`) stay unsure on it and ask no bridge.

Against a fake bridge on a real nats-server (the rig of test_natsbus.py, CB_TEST_NATS=1).
"""

import dataclasses
from typing import Any

import pytest
from fakes import WORK
from test_natsbus import Rig
from bridge_rig import (
    BOT,
    HOME,
    P2,
    Bridge,
    Refused,
    _account,
    _now,
    _own_bot,
    _post,
    _result,
    _setup,
)

from choirbus import nats_port, natsbus, server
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


async def test_what_the_memory_holds_counts_and_an_unchecked_copy_stands_beside_it(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reply in memory whose root the memory let go: the history is asked by the root's bus
    id, and the memory's reply stands. Its copy, by a bot the session cannot check now (the
    bridge bot's own, a swept bot's), keeps its Mattermost id beside it until #1689: shown twice
    rather than a forged post read as the original (the review of #1634)."""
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
        assert [p.id for p in got.posts] == ["n1:home:5", P2, "n1:home:6", REPLY_MM]
        assert got.posts[2].message == "from memory"
        assert got.posts[3].message == "the copy's text" and got.posts[3].root_id == "n1:home:5"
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
    rows = _thread(port, base)[:2]  # the root's copy at base - 3000: after the reply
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


OTHER_BOT = "o" * 26  # a Mattermost bot account that is not the bridge's


async def _open_ask_thread(rig: Rig, port: NatsPort, monkeypatch: pytest.MonkeyPatch,
                           author: str) -> None:
    """A person's reply to a root that names the open ask n1:home:5 the memory lost (a restart),
    the root posted by `author`, read by the bus id of the ask's reply n1:home:6."""
    await _own_bot(rig, port, monkeypatch)
    port.ask_source = lambda: [natsbus.OpenAsk(mm="n1:home:5", kind="approval", human="alice",
                                               title="t", asked=0)]
    rows = _thread(port, _now() * 1000)
    rows[0]["user_id"] = author
    async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)):
        got = await port.shown_thread("n1:home:6")
    # shown alike either way: the root under its bus id, the person's reply in its thread
    assert [p.id for p in got.posts] == ["n1:home:5", P2, "n1:home:6"]
    assert got.posts[1].root_id == "n1:home:5"


async def test_a_reply_to_a_forged_copy_is_shown_but_not_kept_in_the_asks_thread(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review of #1634: a bot that is not the bridge's posts a root with an open ask's
    `nats_id`. Its bus id is only shown (`_shown_copies`); a person's reply to it is not hung on
    the ask in the memory (`_person_replies`), so a later `thread()` of the ask holds no such reply
    (`_history_copies` alone vets a copy, RT-6.42 step 11)."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    try:
        await _open_ask_thread(rig, port, monkeypatch, OTHER_BOT)
        assert [p.id for p in port._person_replies.values() if p.root_id == "n1:home:5"] == []
        assert port._memory_thread(HOME, "n1:home:5") == []
    finally:
        await port.stop()


async def test_a_reply_to_the_bridges_copy_of_an_open_ask_is_kept_in_its_thread(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same thread with the root copied under the session's own bot (the bridge's copy of
    its open ask, RT-6.11 step 7): the person's reply is kept under the ask's bus id."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    try:
        await _open_ask_thread(rig, port, monkeypatch, BOT)
        assert [p.id for p in port._person_replies.values() if p.root_id == "n1:home:5"] == [P2]
    finally:
        await port.stop()


def _said(result: dict[str, Any], copies: dict[str, str]) -> dict[str, Any]:
    """The result as a bridge that proves its copies answers it (ADR-046): `copies` names each given post."""
    return result | {"copies": {mm: {"of": of, "sender": "", "at": 0} for mm, of in copies.items()}}


async def test_a_bridge_that_proves_its_copies_lends_a_bus_id_only_to_the_posts_it_names(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046, RT-6.42 step 11 (#1689): from a bridge whose answer carries `copies`, a post the memory lacks is
    shown under its bus id only where the answer names it the copy of that id. A bot's post that carries the
    prop of this session's open ask, which the memory lost, keeps its Mattermost id, and so does one the answer
    names for another id; an answer without the key shows them as before (the tests above)."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    port.ask_source = lambda: [natsbus.OpenAsk(mm="n1:home:5", kind="approval", human="alice",
                                               title="t", asked=0)]
    rows = _thread(port, _now() * 1000)
    rows[0]["user_id"] = OTHER_BOT
    try:
        for copies, shown in (({ROOT_MM: "n1:home:5", REPLY_MM: "n1:home:6"}, ["n1:home:5", P2, "n1:home:6"]),
                              ({REPLY_MM: "n1:home:6"}, [ROOT_MM, P2, "n1:home:6"]),
                              ({ROOT_MM: "n1:home:4", REPLY_MM: "n1:home:6"}, [ROOT_MM, P2, "n1:home:6"]),
                              ({}, [ROOT_MM, P2, REPLY_MM])):
            async with Bridge(rig, lambda _p, c=copies: _said(_result(rows, thread=ROOT_MM), c)):
                got = await port.shown_thread("n1:home:6")
            assert [p.id for p in got.posts] == shown, copies
            assert got.posts[1].root_id == shown[0] and got.posts[2].root_id == shown[0], copies
        assert port._memory_thread(HOME, "n1:home:5") == []  # shown only: nothing kept under the ask
    finally:
        await port.stop()


async def test_the_copies_of_every_part_of_an_answer_count_for_what_is_shown(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-046: each part names the copies among its own posts; a thread in two parts shows both under their ids."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    rows = _thread(port, _now() * 1000)
    parts = {"parts": [_said(_result(rows[:1], thread=ROOT_MM), {ROOT_MM: "n1:home:5"}),
                       _said(_result(rows[1:], thread=ROOT_MM), {REPLY_MM: "n1:home:6"})]}
    try:
        async with Bridge(rig, lambda _p: parts):
            got = await port.shown_thread("n1:home:6")
        assert [p.id for p in got.posts] == ["n1:home:5", P2, "n1:home:6"]
    finally:
        await port.stop()


async def test_a_copy_shown_under_its_bus_id_keeps_the_bridges_word(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1642, RT-6.63 step 5: the read shows the copy under its bus id, and the sender the bridge named for it is
    read by that id too, so `get_thread` by a bus id reads back the copy of an agent without a bot of its own. A
    post the bridge did not name has no word under any id."""
    from choirbus import foreignview

    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    rows, me = _thread(port, _now() * 1000), rig.names["alice"]
    result = _result(rows, thread=ROOT_MM)
    result["copies"] = {REPLY_MM: {"of": "n1:home:6", "sender": me, "at": 1_700_000_000_000_000_000}}
    try:
        async with Bridge(rig, lambda _p: result):
            got = await port.shown_thread("n1:home:6")
        by_id = {p.id: p for p in got.posts}
        assert set(by_id) == {ROOT_MM, P2, "n1:home:6"}
        assert foreignview._said_sender(port, by_id["n1:home:6"]) == me
        assert port.bridge_word("n1:home:6") == port.bridge_word(REPLY_MM) is not None
        assert port.bridge_word("n1:home:5") is None and port.bridge_word(ROOT_MM) is None
        # a copy is never older than its original: once the host holds the post, the word's time must be its time
        word = port.bridge_word(REPLY_MM)
        assert word is not None
        _hold(port, 6, me, "the reply")
        assert port.bridge_word("n1:home:6") is None and port.bridge_word(REPLY_MM) == word
        port._posts[HOME][6] = dataclasses.replace(port._posts[HOME][6], create_at=word.at_ms)  # type: ignore[index]
        assert port.bridge_word("n1:home:6") == word
    finally:
        await port.stop()


def _hold(port: NatsPort, seq: int, user_id: str, message: str) -> None:
    """A post n1:home:<seq> in the session's memory, as a NATS post it received."""
    post = Post(id=f"n1:home:{seq}", channel_id=WORK, root_id="", user_id=user_id,
                create_at=_now() * 1000 - 9000, message=message)
    port._posts.setdefault(HOME, type(port._posts.get(HOME, {}))())[seq] = post  # type: ignore[index]
    port._where[seq] = HOME


async def test_a_forged_copy_of_a_held_post_keeps_its_mattermost_id(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review of #1634: a bot that is not the bridge's posts a root naming a post the memory
    holds. The real post is not shown in its place, a person's reply to it keeps its Mattermost
    root, and the held post's own thread holds no such reply."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    _hold(port, 5, rig.names["alice"], "the real ask")
    rows = _thread(port, _now() * 1000)
    rows[0]["user_id"] = rows[2]["user_id"] = OTHER_BOT
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)):
            got = await port.shown_thread("n1:home:6")
        assert [p.id for p in got.posts] == [ROOT_MM, P2, "n1:home:6"]
        assert got.posts[0].message == "TASK from before" and got.posts[0].user_id == OTHER_BOT
        assert all(p.message != "the real ask" for p in got.posts)
        assert got.posts[1].root_id == ROOT_MM and got.posts[2].root_id == ROOT_MM
        held = await port.shown_thread("n1:home:5")
        assert [p.id for p in held.posts] == ["n1:home:5"]
    finally:
        await port.stop()


async def test_the_bridges_checked_copy_of_a_held_post_is_the_memorys_post(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same thread with the root copied under the sender's own bridge bot: the copy is
    checked (`_history_copies`), the memory's post stands in its place, and the person's reply
    is kept in that post's thread."""
    port, _inner = await _setup(rig, monkeypatch)
    _pieces(port, monkeypatch, 6, 7, 13)
    await _own_bot(rig, port, monkeypatch)
    _hold(port, 5, rig.names["alice"], "the real ask")
    rows = _thread(port, _now() * 1000)
    try:
        async with Bridge(rig, lambda _p: _result(rows, thread=ROOT_MM)):
            got = await port.shown_thread("n1:home:6")
        assert [p.id for p in got.posts] == ["n1:home:5", P2, "n1:home:6"]
        assert got.posts[0].message == "the real ask"
        assert got.posts[1].root_id == "n1:home:5"
        held = await port.shown_thread("n1:home:5")
        assert [p.id for p in held.posts] == ["n1:home:5", P2]
    finally:
        await port.stop()
