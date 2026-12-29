"""RT-6.35 step 3a, RT-6.63 step 7: a post that was missing and that a later process's replay brings reaches the agent once,
also where the process ends meanwhile. The read mark stays where it is, and the range on disk stays until the agent has
the post, or until it shows that nothing in it is for the agent."""

from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from fakes import WORK
from test_copy_after_restart import SIBLING, SIBLINGS_BOT, Host, copy, mm, restarted  # noqa: F401 — the fixture
from test_first_event_gap import _logs_in
from test_foreign_unattested import STRANGER, TEXT, _settled, asked, start  # noqa: F401 — the fixtures
from test_person_dm import dm  # noqa: F401 — the fixture
from test_natsbus import FakeMsg, _reply

from choirbus import (a2a, backlog, comeback, foreignarrival, foreignentry, foreigngate, foreignhandover, foreignhold,
                      foreignjudge, foreignopenask, foreignrequests, foreignrewind, foreignsweep, latepost, watermark)
from choirbus.nats_port import _since_from_read_mark
from choirbus.natsbus import DM_SINCE, Message, encode
from choirbus.watermark import NATS_LANE

BEGAN = time.time() - 3600
HOME = "home"
lanes = pytest.mark.parametrize("lane", [HOME, DM_SINCE], ids=["the home", "direct messages"])


def _key(lane: str) -> str:
    return watermark.DM_LANE if lane == DM_SINCE else f"{WORK}{NATS_LANE}"


def _ids(lane: str, *seqs: int) -> list[str]:
    return [f"n1:{lane}:{n}" for n in seqs]


def _mark(lane: str, seq: int) -> watermark.Mark:
    return watermark.Mark(f"n1:{lane}:{seq}", int((BEGAN + seq) * 1000))


async def _marked(restarted: Any, *ranges: tuple[int, int], lane: str = HOME) -> str:  # noqa: F811
    """A session that ended with its mark at 8 and these ranges."""
    h = await restarted(opens=False)
    watermark.first(h.p.me, WORK, "n1:home:3", int((BEGAN + 3) * 1000))
    watermark.advance(h.p.me, _key(lane), *_mark(lane, 8))
    watermark.gap(h.p.me, lane, ranges, int(time.time() * 1000))
    await h.p.end()
    return str(h.p.me)


async def _brings(h: Host, *seqs: int, lane: str = HOME, upto: int = 8, first: int = 1, sender: str = SIBLING,
                  data: bytes | None = None) -> None:
    """The lane's consumer, made anew from 3 on, brings `seqs`, each with its own time; `first`: the first one's number."""
    bus, port = h.p.bus, h.p.port
    if first == 1:
        bus.on_gap, bus.on_gap_over, port._rewound = port._gap_kept, port._gap_ended, {lane: (upto, int((BEGAN + upto) * 1000))}
        bus._last_seq[lane] = 3
        _logs_in(bus)
    for n, seq in enumerate(seqs, first):
        by = sender if seq == 5 else SIBLING
        subject = f"bus.dm.{h.p.me}.{by}" if lane == DM_SINCE else f"bus.ch.home.{by}"
        body = data if data is not None and seq == 5 else encode(Message("post", f"post {seq}"))
        await bus._handler(lane)(FakeMsg(subject, _reply(bus, lane, seq, n, BEGAN + seq), body))
    await _settled()


async def _opened(h: Host) -> list[Any]:
    """What waits for the agent once the inbox is open."""
    await h.p.inbox.ensure_connected()
    await _settled()
    return h.events()


async def _next(restarted: Any, lane: str) -> tuple[list[str], Any]:  # noqa: F811
    """What the next process hands on of a replay of the lane, and the mark it started from."""
    h = await restarted(opens=False)
    mark = _since_from_read_mark(h.p.me, {HOME})[lane][0]
    await _brings(h, 4, 5, 6, 7, 8, lane=lane)
    got = await _opened(h)
    await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01) if got else [])
    await h.p.end()
    return [e.post.id for e in got], mark


# --- a process that ends anywhere ------------------------------------------------------------------------------------

@lanes
@pytest.mark.parametrize("ends", ["before an inbox listens", "in the queue", "taken", "collected"])
async def test_it_comes_once_in_this_process_or_the_next(restarted: Any, lane: str, ends: str) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5), lane=lane)
    h = await restarted(opens=False)
    await _brings(h, 4, 5, 6, 7, 8, lane=lane)
    assert watermark.missing(me, lane) == ((5, 5),) and watermark.read(me)[_key(lane)] == _mark(lane, 8)
    if ends != "before an inbox listens":
        got = await _opened(h)
        assert [(e.post.id, e.replayed) for e in got] == [(f"n1:{lane}:5", True)]
    if ends in ("taken", "collected"):
        got = await h.p.inbox.take(timeout_sec=0.01)
    if ends == "collected":
        await h.p.inbox.ack(got)
    assert watermark.missing(me, lane) == (() if ends == "collected" else ((5, 5),))
    assert watermark.read(me)[_key(lane)] == _mark(lane, 8)
    await h.p.end()
    assert await _next(restarted, lane) == ([] if ends == "collected" else _ids(lane, 5), 8)
    assert await _next(restarted, lane) == ([], 8) and watermark.missing(me, lane) == ()


@lanes
async def test_the_mark_goes_on_with_what_comes_after(restarted: Any, lane: str) -> None:  # noqa: F811
    """While it still waits: what the agent collected meanwhile comes no second time."""
    me = await _marked(restarted, (5, 5), lane=lane)
    h = await restarted(opens=False)
    await _brings(h, 4, 5, 6, 7, 8, 9, lane=lane)
    assert sorted(e.post.id for e in await _opened(h)) == _ids(lane, 5, 9)
    got = await h.p.inbox.take(timeout_sec=0.01)
    await h.p.inbox.ack([e for e in got if e.post.id.endswith(":9")])
    assert watermark.read(me)[_key(lane)] == _mark(lane, 9) and watermark.missing(me, lane) == ((5, 5),)
    await h.p.end()
    assert await _next(restarted, lane) == (_ids(lane, 5), 9)


async def test_what_a_closing_inbox_did_not_read_waits_for_the_next(restarted: Any) -> None:  # noqa: F811
    await _marked(restarted, (5, 5))
    h = await restarted(opens=False)
    q = h.p.port.subscribe()
    await _brings(h, 4, 5, 6, 7, 8)
    h.p.port.unsubscribe(q)
    assert [e.post.id for e in await _opened(h)] == _ids(HOME, 5)


async def test_what_is_collected_first_ends_its_own_place_alone(restarted: Any) -> None:  # noqa: F811
    me = await _marked(restarted, (4, 20))
    h = await restarted(opens=False)
    await _brings(h, 5, 7, 8)
    assert watermark.missing(me, HOME) == ((4, 20),)
    await _opened(h)
    got = await h.p.inbox.take(timeout_sec=0.01)
    left = [((4, 5), (8, 20)), ((8, 20),), ((9, 20),)]
    for event, ranges in zip((got[1], got[0], got[2]), left, strict=True):
        await h.p.inbox.ack([event])
        assert watermark.missing(me, HOME) == ranges


async def test_a_persons_direct_message_keeps_its_place_alike(dm: Any) -> None:  # noqa: F811
    p, now = dm(), int(time.time() * 1000)
    await p.up()
    me = p.me
    watermark.advance(me, watermark.DM_LANE, *_mark(DM_SINCE, 8))
    watermark.gap(me, DM_SINCE, [(5, 5)], now)
    p.port._rewound = {DM_SINCE: (8, int((BEGAN + 8) * 1000))}
    for seq in (4, 5, 6):
        await p.hears(seq, at=BEGAN + seq)
    await p.comes()
    await _settled()
    (event,) = p.events()
    assert (event.post.id, event.replayed, event.stale) == ("n1:@dm:5", True, comeback.AWAY)
    assert watermark.read(me)[watermark.DM_LANE] == _mark(DM_SINCE, 8) and watermark.missing(me, DM_SINCE) == ((5, 5),)
    await p.inbox.ack(await p.inbox.take(timeout_sec=0.01))
    assert watermark.missing(me, DM_SINCE) == ()


def _request(h: Host) -> bytes:
    return encode(Message("post", f"@{h.p.me} {TEXT}"))


async def _held(h: Host) -> foreignhold.Held:
    """A stranger's request 5 among an own agent's posts 4 to 8: held, all else collected, the mark at 8."""
    await _brings(h, 4, 5, 6, 7, 8, upto=3, sender=STRANGER, data=_request(h))
    await _opened(h)
    await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
    assert watermark.read(h.p.me)[_key(HOME)] == _mark(HOME, 8)
    return foreignhold.held_for(h.p.me)["n1:home:5"]


@pytest.mark.parametrize("way", ["released", "handed on"])
@pytest.mark.parametrize("ends", ["in the queue", "taken", "collected"])
async def test_what_the_gate_hands_over_moves_no_mark_and_its_entry_brings_it_back(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, way: str, ends: str) -> None:  # noqa: F811
    """RT-6.63 step 7: until the agent collected it the next process hands it over again, and nothing beside it."""
    h = await restarted(record=(), opens=False)
    held = await _held(h)
    gate, me = h.p.inbox._foreign, h.p.me
    if way == "released":
        claimed = foreignopenask.answer_once(held.key, held.ask, foreignentry.ONCE)
        assert claimed is not None and await gate.release(claimed)
    else:
        real = foreignjudge.verdict

        async def allowed(a: Any) -> Any:
            return replace(await real(a), got=foreignrequests.REQUEST_OK)
        monkeypatch.setattr(foreignjudge, "verdict", allowed)  # the person's setting lets the stranger through now
        await gate.rejudge(held.post)
        assert [o.post for o in foreignhandover.out_for(me)] == _ids(HOME, 5)
    assert [e.post.id for e in h.events()] == _ids(HOME, 5) and watermark.read(me)[_key(HOME)] == _mark(HOME, 8)
    got = await h.p.inbox.take(timeout_sec=0.01) if ends != "in the queue" else []
    if ends == "collected":
        await h.p.inbox.ack(got)
        await _settled()
    assert watermark.read(me)[_key(HOME)] == _mark(HOME, 8)
    await h.p.end()
    since, upto = foreignrewind.rewind({HOME: (8, 1)}, me, HOME)
    assert (since[HOME][0], upto) == ((8, {}) if ends == "collected" else (4, {HOME: (8, 1)}))
    after = await restarted(opens=False)
    await _brings(after, 5, 6, 7, 8, sender=STRANGER, data=_request(after))
    await _opened(after)
    assert [e.post.id for e in after.events() if not e.held_back] == ([] if ends == "collected" else _ids(HOME, 5))


async def test_a_range_ends_where_its_post_is_held_back_and_the_agent_was_told(restarted: Any) -> None:  # noqa: F811
    """The entry stands for the post, whose ask is still open: a second path of it keeps no range."""
    h = await restarted(record=(), opens=False)
    held, gate, lane = await _held(h), h.p.inbox._foreign, HOME
    watermark.gap(h.p.me, lane, ((5, 5),), int(time.time() * 1000))
    mark = h.p.port._lates.pin(lane, 5)
    event = foreigngate._again(h.p.inbox.client, kind="mention", post=h.p.port.known_post(held.post), mark=mark)
    assert watermark.missing(h.p.me, lane) == ((5, 5),) and not await gate.judge(event, "O")
    assert foreignhold.held_for(h.p.me)[held.post].ask == held.ask and watermark.missing(h.p.me, lane) == ()


async def test_the_mark_waits_where_the_entry_is_kept_for_this_session_alone(
        restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """No store could take the entry, so nothing but the read mark brings the post back to the next process."""
    monkeypatch.setattr(foreignhold, "_name", lambda: "")
    h = await restarted(record=(), opens=False)
    held = await _held(h)
    claimed = foreignopenask.answer_once(held.key, held.ask, foreignentry.ONCE)
    assert claimed is not None and await h.p.inbox._foreign.release(claimed)
    assert [e.post.id for e in h.events()] == _ids(HOME, 5)
    assert watermark.at(h.p.me, _key(HOME)) < _mark(HOME, 5)[1]
    await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
    assert watermark.read(h.p.me)[_key(HOME)] == _mark(HOME, 8)


async def test_the_mark_waits_for_a_direct_message_the_gate_hands_over(restarted: Any) -> None:  # noqa: F811
    """No entry brings one back, since that lane is read again from its mark alone: what comes later moves it once the
    agent has the earlier one."""
    me = await _marked(restarted, lane=DM_SINCE)
    h = await restarted(opens=False)
    await _brings(h, 4, 5, 6, 7, 8, lane=DM_SINCE)
    assert await _opened(h) == []
    post = h.p.port.known_post("n1:@dm:5")
    await h.p.inbox._put(foreigngate._again(h.p.inbox.client, kind="dm", post=post, owed=foreignsweep.entry_owes(foreignentry.key(h.p.me, post.id), post)))
    await _brings(h, 9, lane=DM_SINCE, first=6)
    got = await h.p.inbox.take(timeout_sec=0.01)
    assert [e.post.id for e in got] == _ids(DM_SINCE, 5, 9)
    await h.p.inbox.ack(got[1:])
    assert watermark.read(me)[watermark.DM_LANE] == _mark(DM_SINCE, 8)
    await h.p.inbox.ack(got[:1])
    assert watermark.read(me)[watermark.DM_LANE] == _mark(DM_SINCE, 9)


# --- from before the session, and the stream's first post ------------------------------------------------------------

async def _starts_at(restarted: Any, seq: int) -> str:  # noqa: F811
    """A session that began just before the post `seq` and read nothing of the home until 8: its marks."""
    h = await restarted(opens=False)
    marks = watermark.read(h.p.me)
    watermark._write(h.p.me, marks | {watermark.BORN: watermark.Mark("-", int((BEGAN + seq) * 1000) + watermark.BORN_SLACK_MS)})
    await h.p.end()
    return str(h.p.me)


@lanes
async def test_a_range_without_a_start_brings_nothing_from_before_the_session(
        restarted: Any, lane: str) -> None:  # noqa: F811
    """A lane without a cursor whose first events are missing: its range begins at 1, the session at 6."""
    me = await _starts_at(restarted, 6)
    h = await restarted(opens=False)
    bus, port = h.p.bus, h.p.port
    bus.on_gap, bus.on_gap_over = port._gap_kept, port._gap_ended
    bus._gap_noted(lane, SimpleNamespace(login="", ack=SimpleNamespace(stream_seq=8, consumer_seq=8)))
    assert watermark.missing(me, lane) == ((1, 7),)
    watermark.advance(me, _key(lane), *_mark(lane, 8))
    await h.p.end()
    assert await _next(restarted, lane) == (_ids(lane, 6, 7), 8)
    assert await _next(restarted, lane) == ([], 8)


async def test_the_stream_s_first_post_alone_begins_no_replay(restarted: Any) -> None:  # noqa: F811
    """No login can start before it: what is missing after it comes, its own place stays for its copy."""
    me = await _marked(restarted, (1, 5))
    marks = {HOME: (8, 1)}
    assert latepost.rewind(marks, {}, me, marks) == ({HOME: (1, 1)}, {HOME: (8, 1)})
    assert latepost.Owed(lambda *a: watermark.gap_over(me, *a)).passed(HOME, 1, 8) is False
    assert watermark.missing(me, HOME) == ((1, 1),) and latepost.rewind(marks, {}, me, marks) == (marks, {})
    h = await restarted(copy(1, SIBLINGS_BOT, "post 1"), copy(4, SIBLINGS_BOT, "post 4"), opens=False)
    assert [e.post.id for e in await _opened(h)] == [mm(1)]
    await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
    assert watermark.missing(me, HOME) == ()


# --- nothing in it for the agent -------------------------------------------------------------------------------------

@pytest.mark.parametrize("what", ["nothing", "its own post", "not readable", "a system reply of a stranger"])
async def test_a_range_with_nothing_for_the_agent_ends_with_the_replay(restarted: Any, what: str) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5))
    h = await restarted(record=(), opens=False)
    seqs, kw = (4, 5, 6, 7, 8), {}  # type: ignore[var-annotated]
    if what == "nothing":
        seqs = (4, 6, 7, 8)
    elif what == "its own post":
        kw = {"sender": me}
    elif what == "not readable":
        kw = {"data": b"{"}
    else:
        kw = {"sender": STRANGER, "data": encode(Message("post", TEXT, props={f"{a2a.user_prefix()}system": True}))}
    await _brings(h, *seqs, **kw)
    assert await _opened(h) == [] and watermark.missing(me, HOME) == ()
    await h.p.end()
    assert await _next(restarted, HOME) == ([], 8)


async def test_one_the_gate_has_not_judged_yet_keeps_its_place(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5))
    h = await restarted(opens=False)

    async def later(*_a: Any) -> str:
        return foreignarrival.LATER
    monkeypatch.setattr(h.p.inbox._foreign, "_foreign", later)
    await _brings(h, 4, 5, 6, 7, 8)
    assert await _opened(h) == [] and watermark.missing(me, HOME) == ((5, 5),)
    await h.p.end()
    assert await _next(restarted, HOME) == (_ids(HOME, 5), 8)


# --- the bridge's copy of it -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("first", ["the copy", "the post"])
@pytest.mark.parametrize("ends", [False, True], ids=["collected", "the process ends"])
async def test_the_post_and_its_copy_come_as_one(restarted: Any, first: str, ends: bool) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5))
    h = await restarted(*(copy(n, SIBLINGS_BOT, f"post {n}") for n in (4, 5, 6)), opens=False)
    if first == "the copy":
        await _opened(h)
    await _brings(h, 4, 5, 6, 7, 8)
    got = await _opened(h)
    assert [(e.post.id, e.replayed) for e in got] == [(mm(5) if first == "the copy" else "n1:home:5", True)]
    assert watermark.missing(me, HOME) == ((5, 5),)
    if not ends:
        await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
        assert watermark.missing(me, HOME) == ()
    await h.p.end()
    assert await _next(restarted, HOME) == (_ids(HOME, 5) if ends else [], 8)


async def test_a_copy_read_before_the_post_was_queued_comes_not_beside_it(restarted: Any) -> None:  # noqa: F811
    await _marked(restarted, (5, 5))
    h = await restarted(copy(5, SIBLINGS_BOT, "post 5"), opens=False)
    (read,) = await h.p.port.channel_posts(WORK, since_ms=1)
    await _brings(h, 4, 5, 6, 7, 8)
    await _opened(h)
    await h.p.inbox._backfill_one(read, "O")
    assert [e.post.id for e in h.events()] == _ids(HOME, 5)


async def test_a_post_of_another_author_that_names_it_is_no_copy(restarted: Any) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5))
    h = await restarted(copy(5, "p" * 26, "mine"), opens=False)
    got = await _opened(h)
    assert [e.post.id for e in got] == [mm(5)] and not got[0].replayed
    await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
    assert watermark.missing(me, HOME) == ((5, 5),)


# --- in doubt --------------------------------------------------------------------------------------------------------

async def test_beside_a_line_nobody_can_read_a_range_counts_as_ever(restarted: Any) -> None:  # noqa: F811
    """What the other line may name comes as its copy, never as the whole replay."""
    me = await _marked(restarted, (5, 5))
    with watermark.path(me).open("a") as f:
        f.write("@gap.home.\n")
    h = await restarted(*(copy(n, SIBLINGS_BOT, f"post {n}") for n in (6, 7)), opens=False)
    await _brings(h, 4, 5, 6, 7, 8)
    got = await _opened(h)
    assert sorted(e.post.id for e in got) == [mm(6), mm(7), "n1:home:5"]
    await h.p.inbox.ack(await h.p.inbox.take(timeout_sec=0.01))
    assert watermark.noted(me, HOME) == () and watermark.missing(me, HOME) == watermark.ALL


async def test_a_replay_that_is_not_whole_adds_nothing_up_to_the_mark(restarted: Any) -> None:  # noqa: F811
    """What the agent had is not missing where the replay leaves it out."""
    me = await _marked(restarted, (5, 5))
    port = (await restarted(opens=False)).p.port
    port._rewound = {HOME: (8, int((BEGAN + 8) * 1000))}
    port._gap_kept(HOME, [(4, 6)])
    assert watermark.missing(me, HOME) == ((5, 5),)
    port._gap_kept(HOME, [(7, 12)])
    assert watermark.missing(me, HOME) == ((5, 5), (9, 12))


# --- where the next process starts -----------------------------------------------------------------------------------

@pytest.mark.parametrize("ranges, held, begins, upto", [
    ([(5, 5), (7, 7)], {}, 4, 8), ([(5, 5)], {HOME: (2, 1)}, 2, 8), ([(9, 20)], {}, 8, None), ([], {}, 8, None),
    ([(1, 3)], {}, 1, 8)], ids=["at the oldest", "at a held post before it", "past the mark", "none", "never at 0"])
def test_a_process_starts_at_the_oldest_range(ranges: Any, held: Any, begins: int, upto: int | None) -> None:
    me, now = "agent-7jdioaymoy77vybfzcvze3fc9", int(time.time() * 1000)
    for lane in (HOME, "lobby", DM_SINCE):
        watermark.gap(me, lane, ranges if lane != "lobby" else [], now)
    marks = dict.fromkeys((HOME, "lobby", DM_SINCE), (8, now))
    since, rewound = latepost.rewind(marks | held, dict.fromkeys(held, (8, now)), me, marks)
    assert since[HOME][0] == begins and rewound == ({HOME: (upto, now)} if upto else {})
    assert since["lobby"] == since[DM_SINCE] == (8, now)


async def test_the_people_before_the_last_position_stay_named(restarted: Any) -> None:  # noqa: F811
    """What is read again there for an open ask is handed to nobody (RT-6.65), so nothing missing comes."""
    port = (await restarted(opens=False)).p.port
    me = port._bus.name
    watermark.gap(me, "hu.home", [(5, 6), (9, 9)], int(time.time() * 1000))
    port._backlog_prior[me] = backlog.Marks({"home": 8})
    assert not port._gap_ended("hu.home", 3, 9) and watermark.missing(me, "hu.home") == ((5, 6),)
