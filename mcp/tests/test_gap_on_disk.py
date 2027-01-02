"""RT-6.35 step 3a, RT-6.36 step 4: where posts of a lane may be missing is kept beside the read marks. After a restart
too, the bridge's copy of such a post counts not as had, and bus_info names the lane for a day."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import test_copy_after_restart as copies
from fakes import WORK
from test_copy_after_restart import MY_BOT, SIBLING, SIBLINGS_BOT, Host, _after, _collected, _plain, copy, mm, restarted  # noqa: F401
from test_first_event_gap import _logs_in
from test_foreign_unattested import STRANGER, TEXT, _settled, asked, start, until  # noqa: F401 — the fixtures
from test_natsbus import FakeMsg, _reply

from choirbus import lease, nats_port, session_file, watermark
from choirbus.natsbus import DM_SINCE, Message, encode
from choirbus.watermark import ALL, GAP, NATS_LANE

UID = "agent-7jdioaymoy77vybfzcvze3fc9"
MARK = f"{WORK}{NATS_LANE}"


def _now() -> int:
    return int(time.time() * 1000)


def _add(*ranges: tuple[int, int], lane: str = "home", at: int = 0) -> None:
    watermark.gap(UID, lane, ranges, at or _now())


# --- the lines --------------------------------------------------------------------------------------------------------

def test_a_line_per_range_beside_the_marks() -> None:
    at = _now()
    watermark.first(UID, WORK, "n1:home:3", 1000)
    for lane in ("home", "hu.home", DM_SINCE):
        _add((6, 7), (9, 9), lane=lane, at=at)
        assert watermark.missing(UID, lane) == ((6, 7), (9, 9))
    assert f"@gap.hu.home.6 n1:hu.home:7 {at}\n" in watermark.path(UID).read_text()
    assert watermark.missing(UID, "other") == () and len(watermark.read(UID)) == 7


def test_a_settle_of_an_older_post_writes_no_mark() -> None:
    """#1879: a settle can come after the join moved the mark on, from an inbox that was closed meanwhile. The mark
    has one door and it refuses anything not newer, so that late one changes nothing and the newer post stays
    read."""
    assert watermark.advance(UID, MARK, "n1:home:12", 5000) is True
    assert watermark.advance(UID, MARK, "n1:home:9", 4000) is False
    assert watermark.at(UID, MARK) == 5000


WRITERS: dict[str, Callable[[], Any]] = {
    "advance": lambda: watermark.advance(UID, MARK, "n1:home:12", 5000),
    "hold": lambda: watermark.hold(UID, MARK, 1500, "n1:home:4"),
    "first": lambda: watermark.first(UID, "o" * 26, "n1:other:2", 1000),
    "born": lambda: watermark.born(UID, _now()),
    "restart of another": lambda: watermark.restart(UID, f"{'o' * 26}{NATS_LANE}", _now(), "other"),
    "a range of another lane": lambda: _add((2, 3), lane="other"),
}


@pytest.mark.parametrize("damaged", [False, True])
@pytest.mark.parametrize("write", WRITERS.values(), ids=WRITERS)
def test_every_write_keeps_them(write: Callable[[], Any], damaged: bool) -> None:
    watermark.advance(UID, MARK, "n1:home:9", _now() - 1000 if write is WRITERS["born"] else 2000)
    _add((6, 7))
    if damaged:
        with watermark.path(UID).open("a") as f:
            f.write("@gap.home.x n1:home:8\n")
    was = watermark.path(UID).read_text()
    write()
    assert watermark.path(UID).read_text() != was
    assert watermark.missing(UID, "home") == (ALL if damaged else ((6, 7),))


@pytest.mark.parametrize("ranges, kept", [
    ([(6, 7), (8, 9)], [(6, 9)]), ([(6, 9), (7, 8)], [(6, 9)]), ([(6, 7), (7, 12)], [(6, 12)]),
    ([(n, n) for n in range(10, 330, 10)], [(n, n) for n in range(10, 330, 10)]),
    ([(n, n) for n in (*range(10, 330, 10), 45)], [*((n, n) for n in (10, 20, 30)), (40, 45), *((n, n) for n in range(50, 330, 10))]),
    ([(n, n) for n in (*range(10, 330, 10), 45, 77)],
     [*((n, n) for n in (10, 20, 30)), (40, 45), (50, 50), (60, 60), (70, 70), (77, 80), *((n, n) for n in range(90, 330, 10))])])
def test_ranges_that_touch_or_are_too_many_become_one(ranges: list[tuple[int, int]], kept: list[tuple[int, int]]) -> None:
    for r in ranges:
        _add(r)
    assert list(watermark.missing(UID, "home")) == kept


def test_what_is_over_ends_its_ranges_alone() -> None:
    _add((6, 7), (9, 10), (14, 15))
    _add((9, 10), lane="hu.home")
    assert watermark.gap_over(UID, "home", 7, 12) and watermark.missing(UID, "home") == ((6, 7), (14, 15))
    assert watermark.gap_over(UID, "home", 5, 14) and watermark.missing(UID, "home") == ((15, 15),)
    assert not watermark.gap_over(UID, "home", 5, 15) and watermark.missing(UID, "home") == ()
    assert watermark.missing(UID, "hu.home") == ((9, 10),)


@pytest.mark.parametrize("after, upto, left", [(3, 7, ((2, 3), (8, 9))), (3, 9, ((2, 3),)), (1, 5, ((6, 9),)), (3, 30, ((2, 3),)),
                                               (0, 1, ((2, 9),)), (9, 12, ((2, 9),))])
def test_a_range_ends_as_far_as_the_lane_was_read(after: int, upto: int, left: Any) -> None:
    at = _now() - 5000
    _add((2, 9), at=at)
    assert watermark.gap_over(UID, "home", after, upto) == (upto < 9) and watermark.missing(UID, "home") == left
    assert {g.at for g in watermark.gaps(watermark.read(UID))} == {at}


def test_a_channel_that_starts_anew_has_none() -> None:
    for lane in ("home", "hu.home", "other"):
        _add((6, 7), lane=lane)
    watermark.restart(UID, MARK, _now(), "home")
    assert [g.lane for g in watermark.gaps(watermark.read(UID))] == ["other"]


def test_none_is_older_than_what_the_stream_keeps() -> None:
    _add((6, 7), at=_now() - watermark.GAP_KEEP_MS - 1000)
    _add((9, 9), at=_now() - watermark.GAP_KEEP_MS + 60_000)
    assert watermark.missing(UID, "home") == ((9, 9),)


def _full(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """No file can be written, until what this returns is called."""
    real = session_file.write_private

    def full(*_a: Any) -> None:
        raise OSError("no space left")
    monkeypatch.setattr(session_file, "write_private", full)
    return lambda: monkeypatch.setattr(session_file, "write_private", real)


def test_a_write_that_failed_is_made_up_by_the_next(monkeypatch: pytest.MonkeyPatch) -> None:
    """No mark passes a range that is not on disk."""
    watermark.advance(UID, MARK, "n1:home:5", 1000)
    room = _full(monkeypatch)
    _add((6, 7))
    assert watermark.missing(UID, "home") == ((6, 7),)
    room()
    watermark.advance(UID, MARK, "n1:home:8", 2000)
    assert "@gap.home.6 n1:home:7" in watermark.path(UID).read_text() and not watermark._unwritten


def test_so_it_is_where_there_is_no_file_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    room = _full(monkeypatch)
    _add((6, 7))
    assert watermark.missing(UID, "home") == ((6, 7),)
    room()
    watermark.advance(UID, MARK, "n1:home:8", 2000)
    watermark._unwritten.clear()  # the next process
    assert watermark.missing(UID, "home") == ((6, 7),) and MARK in watermark.read(UID)


@pytest.fixture
def unreadable(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The marks' file is there and cannot be read, until what this returns is called."""
    real, broken = Path.read_text, [True]

    def read_text(self: Path, *a: Any, **kw: Any) -> str:
        if broken[0] and self == watermark.path(UID):
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "read_text", read_text)
    return lambda: broken.__setitem__(0, False)


def test_a_file_that_cannot_be_read_keeps_its_marks(request: pytest.FixtureRequest) -> None:
    watermark.advance(UID, MARK, "n1:home:9", 2000)
    _add((2, 3))
    readable = request.getfixturevalue("unreadable")
    _add((6, 7))
    assert watermark.missing(UID, "home") == ALL  # what else is in it is not known
    readable()
    assert watermark.read(UID)[MARK] == watermark.Mark("n1:home:9", 2000)
    assert watermark.missing(UID, "home") == ((2, 3), (6, 7))
    watermark.advance(UID, MARK, "n1:home:10", 3000)
    watermark._unwritten.clear()  # the next process
    assert watermark.missing(UID, "home") == ((2, 3), (6, 7)) and GAP not in watermark.read(UID)


@pytest.mark.parametrize("write", [
    lambda: watermark.advance(UID, "other:nats", "n1:other:4", 3000),
    lambda: watermark.hold(UID, "other:nats", 3000, "n1:other:4"),
    lambda: watermark.gap_over(UID, "home", 5, 7),
    lambda: watermark.first(UID, "other", "n1:other:4", 3000),
    lambda: watermark.born(UID, _now()),
], ids=["advance", "hold", "gap_over", "first", "born"])
def test_so_does_every_other_write(request: pytest.FixtureRequest, write: Callable[[], Any]) -> None:
    """The other lanes' marks, the ranges, and what is kept once: the session's start and a lane's first post."""
    watermark.born(UID, 500)
    watermark.first(UID, "home", "n1:home:1", 600)
    watermark.advance(UID, MARK, "n1:home:9", 2000)
    _add((2, 3))
    kept = watermark.path(UID).read_text().splitlines()
    readable = request.getfixturevalue("unreadable")
    _add((6, 7))
    write()
    readable()
    assert watermark.path(UID).read_text().splitlines() == kept
    watermark.advance(UID, "last:nats", "n1:last:1", 4000)
    watermark._unwritten.clear()  # the next process
    assert {*kept} <= {*watermark.path(UID).read_text().splitlines()}


@pytest.mark.parametrize(("first", "missing"), [(15, ((10, 14),)), (11, ((10, 10),)), (10, ()), (4, ())])
def test_what_lies_between_its_mark_and_the_first_post_of_a_process_that_could_not_read_it_may_be_missing(
        request: pytest.FixtureRequest, first: int, missing: tuple[tuple[int, int], ...]) -> None:
    """No login of that process asked for what follows the mark."""
    watermark.advance(UID, MARK, "n1:home:9", 2000)
    readable = request.getfixturevalue("unreadable")
    watermark.first(UID, WORK, f"n1:home:{first}", 3000)
    watermark.advance(UID, MARK, f"n1:home:{first}", 3000)
    readable()
    assert watermark.missing(UID, "home") == missing
    watermark.advance(UID, MARK, "n1:home:16", 4000)
    watermark._unwritten.clear()  # the next process
    assert watermark.missing(UID, "home") == missing and watermark.read(UID)[MARK].post_id == "n1:home:16"


def test_what_was_written_meanwhile_counts_in_this_process(request: pytest.FixtureRequest) -> None:
    watermark.advance(UID, MARK, "n1:home:9", 2000)
    readable = request.getfixturevalue("unreadable")
    watermark.advance(UID, MARK, "n1:home:10", 3000)
    assert watermark.at(UID, MARK) == 3000 and not watermark.advance(UID, MARK, "n1:home:10", 3000)
    readable()
    assert watermark.at(UID, MARK) == 3000


@pytest.mark.parametrize("line", ["@gap.home.6 n1:other:7 {now}", "@gap.home.9 n1:home:7 {now}", "@gap.home.6 n1:home:7",
                                  "@gap.home.6 n1:home:7 soon", "@gap.home.6-7 n1:home:7 {now}", "@gone.home.6 n1:home:7 {now}",
                                  "@gap.home.6 n1:home:7 1795", "@gap.home.6 n1:home:\udcff {now}"])
def test_a_line_nobody_can_read_makes_nothing_count(line: str) -> None:
    watermark.advance(UID, MARK, "n1:home:9", 2000)
    with watermark.path(UID).open("ab") as f:
        f.write(line.format(now=_now()).encode(errors="surrogateescape") + b"\n")
    assert watermark.missing(UID, "home") == ALL == ((0, sys.maxsize),)
    watermark.advance(UID, MARK, "n1:home:10", 3000)
    assert watermark.missing(UID, "home") == ALL and GAP in watermark.path(UID).read_text()


# --- after a restart ----------------------------------------------------------------------------------------------------

async def _process_with_a_gap(restarted: Any, *lines: str) -> str:  # noqa: F811
    """A process that got 3, 4, 6 and 8 of the home; 5 and 7 did not come, and one new try each did not bring them."""
    h: Host = await restarted()
    bus, port = h.p.bus, h.p.port
    bus._gap_sec, bus.on_gap, bus.on_gap_over = 0, port._gap_kept, port._gap_ended
    for seq, n, sender in ((3, 1, h.p.me), (4, 2, SIBLING), (6, 4, SIBLING), (6, 2, SIBLING), (8, 4, SIBLING), (8, 2, SIBLING)):
        if n == 2 and seq > 4:
            _logs_in(bus)
        h.heard = n - 1
        await h.remembers(sender, seq, f"post {seq}")
        await copies.asyncio.sleep(0.005)
    await _settled()
    await _collected(h)
    me = h.p.me
    assert watermark.handed(me, WORK, "home") == (3, 8) and watermark.missing(me, "home") == ((5, 5), (7, 7))
    h.history[:] = [copy(n, SIBLINGS_BOT, f"post {n}") for n in (4, 5, 6, 7, 8)]
    shown = [p.id for p in await port.channel_posts(WORK, since_ms=0) if p.id in {mm(n) for n in range(10)}]
    assert sorted(shown) == [mm(5), mm(7)]  # in the same process
    await h.p.end()
    if lines:
        with watermark.path(me).open("a") as f:
            f.write("\n".join(lines) + "\n")
    return me


ROWS = [copy(3, MY_BOT, "post 3"), *(copy(n, SIBLINGS_BOT, f"post {n}") for n in (4, 5, 6, 7, 8))]


async def test_the_copy_of_a_post_that_may_be_missing_comes_and_no_other(restarted: Any) -> None:  # noqa: F811
    await _process_with_a_gap(restarted)
    assert await _after(await restarted(*ROWS)) == [mm(5), mm(7)]


async def test_a_line_that_cannot_be_read_brings_every_copy(restarted: Any) -> None:  # noqa: F811
    await _process_with_a_gap(restarted, "@gap.home.")
    assert await _after(await restarted(*ROWS)) == [mm(n) for n in range(3, 9)]


async def test_so_does_a_file_that_cannot(restarted: Any) -> None:  # noqa: F811
    me = await _process_with_a_gap(restarted)
    watermark.path(me).unlink()
    watermark.path(me).mkdir()
    after = await restarted(*ROWS)
    shown = [p.id for p in await after.p.port.channel_posts(WORK, since_ms=0)]
    assert sorted(shown) == [mm(n) for n in range(3, 9)]


async def test_the_mattermost_lane_stops_before_such_a_copy(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(nats_port, "COPY_SETTLE_SEC", 0)
    await _process_with_a_gap(restarted)
    after = await restarted(*ROWS)
    assert await after.p.port.copies_through(WORK, 0) == ROWS[1]["create_at"]


async def test_the_highest_number_says_nothing_of_one(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """A copy whose sender is known without its post: at or below the highest number it counts as had, but in a range."""
    await _process_with_a_gap(restarted)
    after = await restarted(*ROWS)
    port = after.p.port
    port._highest["home"] = 9

    async def number(post: Any) -> int | None:
        return next((n for n in range(3, 9) if post.id == mm(n)), None)

    monkeypatch.setattr(port, "_copy_of", number)
    assert [p.id for p in await port.channel_posts(WORK)] == [mm(7), mm(5)]


async def test_a_replay_hands_on_what_was_missing(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.63 step 7: what the consumer brings again for a held post is handed to nobody, but what the agent never had."""
    await _process_with_a_gap(restarted)
    after = await restarted(_plain(9))
    after.p.port._rewound = {"home": (8, int(time.time() * 1000))}
    for seq in range(4, 9):
        await after.remembers(SIBLING, seq, f"post {seq}")
    await _settled()
    assert [i["post"]["id"] for i in await after.items() if i["post"]["id"] != mm(9)] == ["n1:home:5", "n1:home:7"]


async def _replays(h: Host, upto: int, sender: str = SIBLING, text: str = "post {}") -> list[str]:
    """The home's consumer starts at 4 for a post still held (foreignrewind.rewind) and brings 4 to 8, each with its
    own time; what waits for the agent then."""
    bus, port = h.p.bus, h.p.port
    bus.on_gap, bus.on_gap_over, port._rewound = port._gap_kept, port._gap_ended, {"home": (upto, int((BEGAN + upto) * 1000) if upto else 0)}
    bus._last_seq["home"] = 3
    _logs_in(bus)
    for n, seq in enumerate(range(4, 9), 1):
        await bus._handler("home")(FakeMsg(f"bus.ch.home.{sender if seq == 5 else SIBLING}",
                                           _reply(bus, "home", seq, n, BEGAN + seq), encode(Message("post", text.format(seq)))))
    await _settled()
    return [e.post.id for e in h.events() if e.post.id.startswith("n1:home:")]


BEGAN = time.time() - 3600


async def _marked(restarted: Any, *ranges: tuple[int, int]) -> str:  # noqa: F811
    """A session that ended with its mark at 8 and these ranges."""
    h = await restarted()
    watermark.first(h.p.me, WORK, "n1:home:3", int((BEGAN + 3) * 1000))
    watermark.advance(h.p.me, MARK, "n1:home:8", int((BEGAN + 8) * 1000))
    watermark.gap(h.p.me, "home", ranges, _now())
    await h.p.end()
    return str(h.p.me)


@pytest.mark.parametrize("ranges, came, left", [
    ([(5, 5), (7, 7)], [5, 7], ()), ([(2, 5)], [4, 5], ((2, 3),)), ([(7, 20)], [7, 8], ((9, 20),))],
    ids=["two", "from before the start", "past the mark"])
async def test_a_second_replay_hands_it_on_no_more(
        restarted: Any, ranges: list[tuple[int, int]], came: list[int], left: Any) -> None:  # noqa: F811
    me = await _marked(restarted, *ranges)
    h = await restarted()
    assert await _replays(h, 8) == [f"n1:home:{n}" for n in came]
    await _collected(h)
    assert watermark.missing(me, "home") == left
    assert watermark.read(me)[MARK] == watermark.Mark("n1:home:8", int((BEGAN + 8) * 1000))  # where it was
    await h.p.end()
    assert await _replays(await restarted(), 8) == []


async def test_a_strangers_post_among_them_is_held_as_any(restarted: Any, asked: list[str]) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5))
    h, text = await restarted(record=()), f"@{me} {TEXT} {{}}"
    assert await _replays(h, 8, STRANGER, text) == ["n1:home:5"]
    (event,) = [e for e in h.events() if e.post.id == "n1:home:5"]
    assert event.held_back and TEXT not in event.post.message and h.p.reached() == []
    await until(lambda: len(asked) == 1, what="the ask")
    assert h.p.kept("n1:home:5").ask == asked[0] and watermark.missing(me, "home") == ()
    await h.p.end()
    again = await restarted()
    assert await _replays(again, 8, STRANGER, text) == [] == again.p.reached()
    assert again.p.kept("n1:home:5") is not None


# --- what bus_info says ---------------------------------------------------------------------------------------------------

async def test_the_note_comes_back_for_a_day(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    me = await _process_with_a_gap(restarted)
    watermark.gap(me, "hu.home", [(2, 2)], _now())
    port = (await restarted()).p.port
    monkeypatch.setattr(lease, "_nats_source", SimpleNamespace(gaps_left=port.gaps_left))
    notes = lease.backlog_notes()
    assert [n.split(" may be")[0] for n in notes] == ["posts agents wrote in ~home", "posts people wrote in ~home"]
    now = time.time()
    monkeypatch.setattr(nats_port.time, "time", lambda: now + nats_port.GAP_NOTE_SEC + 60)
    assert lease.backlog_notes() == [] and watermark.missing(me, "home") == ((5, 5), (7, 7))


async def test_it_names_the_older_time_and_ends_once_the_lane_is_read_again_whole(restarted: Any) -> None:  # noqa: F811
    me = await _process_with_a_gap(restarted)
    h = await restarted()
    bus, port = h.p.bus, h.p.port
    bus.on_gap, bus.on_gap_over = port._gap_kept, port._gap_ended
    first = port.gaps_left()["home"]
    bus._gaps_left["home"] = first + 50
    assert port.gaps_left() == {"home": first}
    bus._gaps_left.clear()
    bus._last_seq["home"] = 4  # a read mark pulled back
    _logs_in(bus)
    for n, seq in enumerate((5, 6, 7, 8)):
        assert list(port.gaps_left()) == (["home"] if n < 3 else [])
        h.heard = n
        await h.remembers(SIBLING, seq, f"post {seq}")
    assert watermark.missing(me, "home") == ()


def test_an_earlier_process_is_known_by_its_marks_as_before() -> None:
    """The ranges alone are no trace of one, as the first post is none (RT-6.65 step 8)."""
    _add((6, 7))
    port = SimpleNamespace(_was_here=None)
    assert not nats_port.NatsPort._earlier(port, UID)  # type: ignore[arg-type]
    assert not watermark._settled(watermark.read(UID), _now() + 10 * watermark.BORN_SLACK_MS)
