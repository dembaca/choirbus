"""#1862, RT-6.14 step 3 (RT-6.19 step 2, RT-6.42 step 11): coordinator("tasks") and ("roster")
answer within a time budget, and read only their window (ADR-047).

The first call after a start read the home's whole window through the bridge (about a minute in a
busy home), so a harness with a 60 s limit per tool call got nothing. Now the read stops at its
deadline (history_cache.READ_BUDGET_SEC) as an error of TIME, says how far it read, and the next
call goes on at the cursor; a caller that joined a walk without a deadline (the stall check's)
leaves it at its own and the walk goes on. The whole answer, not only its walk, comes within the
budget. The window: a member reads the last 6 h, the crown holder 1 day, `days` up to 14; a floor
on this host only, the bridge request keeps its 14 days. Short real deadlines, no 40 s waits.
"""

import asyncio
import dataclasses
import json
import time
from typing import Any

import pytest
from fakes import WORK, FakeChat
from test_natsbus import Rig
from test_history_known_range import Chan, _at, _id, _ids, _keep

from choirbus import history_cache, server
from choirbus.history_cache import DONE, ERROR, TIME, Cache, Flights, Known, Reach, walk
from choirbus.mmjson import post_of
from bridge_rig import HOME, Bridge, _now, _post, _result, _setup


class SlowChan(Chan):
    """`Chan` whose every request takes `delay` seconds and honours the walk's `timeout`."""

    def __init__(self, n: int, size: int = 3, delay: float = 0.05) -> None:
        super().__init__(n, size)
        self.delay = delay
        self.timeouts: list[float | None] = []

    async def read(self, before: str, timeout: float | None = None) -> Any:  # type: ignore[override]
        self.timeouts.append(timeout)
        async with asyncio.timeout(timeout):
            await asyncio.sleep(self.delay)
            return await super().read(before)


def _soon(sec: float) -> float:
    return time.monotonic() + sec


# --- the walk -----------------------------------------------------------------------------------


async def test_a_cold_walk_stops_at_its_deadline_as_time_and_each_page_joins_the_range_at_once() -> None:
    """#1862: a cold cache, a slow bridge: the walk ends at its deadline as an error of TIME, the
    pages it read are the range (with the cursor below them), and each request had the time left."""
    ch, cache = SlowChan(60, delay=0.05), Cache()
    began = time.monotonic()
    got = await walk(ch.read, None, 0, 25, commit=_keep(cache), time_of=_at, deadline=_soon(0.18))
    assert time.monotonic() - began < 0.5
    assert got.ended == ERROR and got.reason == TIME and 0 < len(got.raws) < 60
    assert all(t is not None and t <= 0.18 for t in ch.timeouts)
    reach = got.reach(0)
    assert reach.partial and not reach.newest_failed
    note = reach.note()
    assert note is not None and note["kind"] == "partial" and "ran out of time" in note["text"]
    kept = cache.fresh("home")
    assert kept is not None and _ids(kept) == _ids(got) and kept.cursor == _id(59 - len(got.raws) + 1)


async def test_no_time_for_the_first_page_says_so_never_nothing_open() -> None:
    """#1862: a deadline already gone: not one page; the answer is partial, `newest_failed`, and
    its note says the list is not complete, never that nothing is open."""
    ch = SlowChan(10)
    got = await walk(ch.read, None, 0, 25, time_of=_at, deadline=_soon(-1))
    assert ch.asked == [] and got.raws == []
    reach = got.reach(0)
    assert reach.partial and reach.newest_failed
    note = reach.note()
    assert note is not None and "never a sign that nothing is open" in note["text"]


async def test_a_gap_page_never_joins_the_range() -> None:
    """#1862: a range is known; new posts came since. The fresh pages read before the deadline do
    not reach the range: the range stays as it was (a gap may lie between), the answer serves both,
    partial, reaching back only as far as the fresh pages."""
    ch, cache = SlowChan(9, delay=0.0), Cache()
    first = await walk(ch.read, None, 0, 25, commit=_keep(cache), time_of=_at)
    assert first.ended == DONE
    ch.add(9)  # three new pages before the range
    ch.delay = 0.08
    got = await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at,
                     deadline=_soon(0.12))
    kept = cache.fresh("home")
    assert kept is not None and _ids(kept) == list(range(8, -1, -1)) and kept.ended == DONE  # untouched
    assert got.ended == ERROR and got.reason == TIME and _ids(got)[:3] == [17, 16, 15]
    assert got.reach(0).back_to_ms == _at(ch.posts[15])


async def test_the_range_is_renewed_by_older_pages_but_starts_anew_after_30_min(monkeypatch) -> None:
    """#1862: a range read on over several calls (each cut) lives on: older pages renew its time;
    but only within RANGE_MAX_SEC of its first read, then it is read anew (changes in it are seen)."""
    clock = [1000.0]
    monkeypatch.setattr(history_cache, "_clock", lambda: clock[0])
    ch, cache = Chan(60), Cache()

    async def call(fail_at: int) -> Known:
        ch.fail_at, ch.asked = fail_at, []
        return await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at)

    await call(3)  # 2 pages, cut
    for minute in (8, 16, 24):
        clock[0] = 1000.0 + minute * 60
        assert cache.fresh("home") is not None, minute  # renewed by the last call's older pages
        await call(4)  # the newest page, then two older ones
        assert ch.asked[1] != ""  # it went on below the range
    clock[0] = 1000.0 + 29 * 60
    assert cache.fresh("home") is not None
    clock[0] = 1000.0 + 30 * 60
    assert cache.fresh("home") is None  # 30 min after its first read: read anew


# --- the shared walk ----------------------------------------------------------------------------


async def test_a_caller_leaving_at_its_deadline_never_cancels_the_walk() -> None:
    """#1862: a stall walk (no deadline) runs; a coordinator call joins it and leaves at its own
    deadline with what the walk read so far, partial; the walk goes on to its end for the stall
    caller, and the range holds it all. Leaving as the only waiter does not end it either."""
    ch, cache, flights = SlowChan(30, delay=0.04), Cache(), Flights()

    async def start(deadline: float | None = None) -> Known:
        return await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at,
                          deadline=deadline, progress=lambda k: flights.progress("home", k))

    stall = asyncio.create_task(flights.run("home", start))
    await asyncio.sleep(0.06)
    began = time.monotonic()
    coord = await flights.run("home", start, deadline=_soon(0.12))
    assert time.monotonic() - began < 0.3
    assert coord.ended == ERROR and coord.reason == TIME and 0 < len(coord.raws) < 30
    assert coord.reach(0).partial
    whole = await stall
    assert whole.ended == DONE and len(whole.raws) == 30
    kept = cache.fresh("home")
    assert kept is not None and kept.ended == DONE and len(kept.raws) == 30

    ch2, cache2, flights2 = SlowChan(30, delay=0.04), Cache(), Flights()

    async def start2() -> Known:
        return await walk(ch2.read, None, 0, 25, commit=_keep(cache2), time_of=_at,
                          progress=lambda k: flights2.progress("home", k))

    alone = await flights2.run("home", start2, deadline=_soon(0.1))
    assert alone.reason == TIME and flights2.running("home")  # left, the walk runs on
    while flights2.running("home"):
        await asyncio.sleep(0.02)
    kept2 = cache2.fresh("home")
    assert kept2 is not None and kept2.ended == DONE and len(kept2.raws) == 30


async def test_a_really_cancelled_last_waiter_still_ends_the_walk() -> None:
    """#1861's rule holds beside #1862's: a deadline caller left; the walk's own caller is then
    cancelled (the /clear hand-over's limit): as the last waiter it ends the walk, keeping what it
    read."""
    ch, cache, flights = SlowChan(60, delay=0.03), Cache(), Flights()

    async def start() -> Known:
        return await walk(ch.read, None, 0, 25, commit=_keep(cache), time_of=_at,
                          progress=lambda k: flights.progress("home", k))

    owner = asyncio.create_task(flights.run("home", start))
    await asyncio.sleep(0.01)
    left = await flights.run("home", start, deadline=_soon(0.05))
    assert left.reason == TIME and flights.running("home")
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await owner
    await asyncio.sleep(0.01)
    assert not flights.running("home")
    kept = cache.fresh("home")
    assert kept is not None and kept.ended == ERROR and 0 < len(kept.raws) < 60


# --- the port (a fake bridge on a real nats-server) ---------------------------------------------


def _pages_of(posts: list[dict[str, Any]], size: int, delay: float) -> Any:
    """The bridge's newest-first read of `posts` (newest first), `size` a page, each `delay` s."""

    async def answer(payload: dict[str, Any]) -> Any:
        await asyncio.sleep(delay)
        before = payload.get("before", "")
        at = 0 if not before else next(i for i, p in enumerate(posts) if p["id"] == before) + 1
        page = posts[at:at + size]
        out = _result(page, more=at + size < len(posts))
        if at + size < len(posts):
            out["before"] = page[-1]["id"]
        return out

    return answer


def _window(n: int) -> list[dict[str, Any]]:
    now = _now()
    return [_post(f"p{i:025d}", anchor="", create_at=now * 1000 - 1000 * (i + 1)) for i in range(n)]


async def test_a_cold_first_call_answers_by_its_deadline_and_the_next_goes_on_at_the_cursor(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862: the first call with an empty cache and a slow bridge answers by its deadline, cut
    (TIME, partial, how far it read); the next call reads the newest page and goes on at the
    cursor, not from the top again."""
    port, _inner = await _setup(rig, monkeypatch)
    posts = _window(40)
    try:
        async with Bridge(rig, _pages_of(posts, 4, 0.15)) as fake:
            began = time.monotonic()
            got, reach = await port.posts_after_reach(0, channel_id=WORK, deadline=_soon(0.8))
            assert time.monotonic() - began < 1.5
            assert reach is not None and reach.partial and reach.reason == TIME
            first = len(fake.asked)
            assert 0 < len(got) < 40
            got2, reach2 = await port.posts_after_reach(0, channel_id=WORK, deadline=_soon(5))
            asked = fake.asked[first:]
            assert asked[0].get("before", "") == "" and asked[1].get("before") == posts[len(got) - 1]["id"]  # the cursor
            assert reach2 is not None and not reach2.partial and len(got2) == 40
    finally:
        await port.stop()


async def test_a_stall_read_without_deadline_and_a_coordinator_read_that_joins_it(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862: the stall check's read (no deadline) runs; a coordinator read joins it and answers by
    its deadline, partial; the stall read completes, whole."""
    port, _inner = await _setup(rig, monkeypatch)
    posts = _window(24)
    try:
        async with Bridge(rig, _pages_of(posts, 4, 0.15)):
            stall = asyncio.create_task(port.posts_after_reach(0, channel_id=WORK))
            await asyncio.sleep(0.2)
            began = time.monotonic()
            got, reach = await port.posts_after_reach(0, channel_id=WORK, deadline=_soon(0.4))
            assert time.monotonic() - began < 0.9
            assert reach is not None and reach.partial and reach.reason == TIME and len(got) < 24
            whole, wreach = await stall
            assert wreach is not None and not wreach.partial and len(whole) == 24
    finally:
        await port.stop()


async def test_a_floored_read_beside_the_stall_walk_leaves_once_its_window_is_read(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862 review, ADR-047, RT-6.14 step 3: the stall check's floorless walk of 30 slow pages runs;
    a coordinator read with a floor in its second page joins it. It answers once the walk has read
    below its floor, the newest page read once more over that (it came after the walk began), with
    `window` and the posts of its window, long before its deadline; the stall walk reads on to its end."""
    port, _inner = await _setup(rig, monkeypatch)
    posts = _window(120)
    try:
        async with Bridge(rig, _pages_of(posts, 4, 0.1)) as fake:
            stall = asyncio.create_task(port.posts_after_reach(0, channel_id=WORK, max_pages=30))
            await asyncio.sleep(0.05)
            began = time.monotonic()
            floor = posts[5]["create_at"]
            got, reach = await port.posts_after_reach(0, channel_id=WORK, deadline=_soon(1.5), floor_ms=floor)
            took = time.monotonic() - began
            assert took < 0.8, took
            assert reach is not None and not reach.partial, reach
            assert dataclasses.replace(reach, floor_ms=floor).note()["kind"] == "window"  # as _windowed names it
            assert [p.create_at for p in got] == sorted(p["create_at"] for p in posts[:6])
            assert [a.get("before", "") for a in fake.asked].count("") == 2  # the newest page, once more
            whole, wreach = await stall
            assert wreach is not None and wreach.ended == DONE and len(whole) == 120
    finally:
        await port.stop()


async def test_a_floored_waiter_leaves_a_deeper_walk_it_started_after() -> None:
    """#1862: a floored caller whose walk began after it came (`seq`) takes the answer so far as soon
    as it reaches below the floor, ended at the cap, without `over`; the walk goes on."""
    ch, cache, flights = SlowChan(30, delay=0.04), Cache(), Flights()

    async def deep() -> Known:
        return await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at,
                          progress=lambda k: flights.progress("home", k))

    began = time.monotonic()
    got = await flights.run("home", deep, deadline=_soon(2), floor=FLOOR)
    assert time.monotonic() - began < 0.5 and got.ended == history_cache.CAP
    assert min(_at(r) for r in got.raws) < FLOOR and flights.running("home")
    while flights.running("home"):
        await asyncio.sleep(0.02)
    assert cache.fresh("home").ended == DONE


async def test_a_floored_waiter_never_takes_a_deeper_walk_whose_reacted_post_was_not_read_again() -> None:
    """#1862 review: a marked post's thread cannot be read again, and the deeper walk began after the
    floored caller came. Its answers so far below the range say how far they are sure (`reach_ms`),
    so the caller does not take one as its window at the cap: it waits for the walk's partial end."""
    ch, cache, flights = SlowChan(30, delay=0.04), Cache(), Flights()
    ch.fail_at = 3  # the first walk keeps posts 29 to 24 and stops there, the cursor below them
    await walk(ch.read, None, 0, 25, commit=_keep(cache), time_of=_at)
    ch.fail_at = None
    cache.touched("home", _id(25))

    async def no_thread(_mm: str, timeout: float | None = None) -> Any:
        raise TimeoutError("the bridge did not answer within 35 s")

    async def deep() -> Known:
        return await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at,
                          touched=cache.marks("home"), read_thread=no_thread,
                          progress=lambda k: flights.progress("home", k))

    got = await flights.run("home", deep, deadline=_soon(2), floor=FLOOR)
    assert got.ended == ERROR and got.reason == "a reacted post's thread was not read again"
    assert got.reach_ms == _at(ch.posts[25]) + 1 and not flights.running("home")


# --- the coordinator tool -----------------------------------------------------------------------

ME, LEIT, A, HUMAN = "m" * 26, "l" * 26, "a" * 26, "h" * 26
NAMES = {ME: "agent-me", LEIT: "agent-leit", A: "agent-a", HUMAN: "dembaca"}
NOW = 1_800_000_000_000
HOUR, DAY = 3_600_000, 86_400_000


def P(pid: str, uid: str, message: str, *, root: str = "", at: int = 0, **extra: Any) -> Any:
    """A post `at` ms after NOW (negative: before)."""
    return post_of({"id": pid, "user_id": uid, "message": message, "root_id": root,
                    "create_at": NOW + at, "type": "", "delete_at": 0, **extra})


@pytest.fixture
def chat(monkeypatch):
    def make(posts: list[Any], reach: Any = None, delay: float = 0.0) -> FakeChat:
        c = FakeChat(uid=ME, posts=posts, names=NAMES)
        c.deadlines = []  # type: ignore[attr-defined]
        c.floors = []  # type: ignore[attr-defined]

        async def posts_after_reach(since_ms, channel_id=None, deadline=None, floor_ms=None):
            c.deadlines.append(deadline)  # type: ignore[attr-defined]
            c.floors.append(floor_ms)  # type: ignore[attr-defined]
            if delay:
                await asyncio.sleep(delay if deadline is None else max(0.0, deadline - time.monotonic()))
            return await c.posts_after(since_ms), reach

        c.posts_after_reach = posts_after_reach  # type: ignore[attr-defined]
        monkeypatch.setattr(server, "_get_client", lambda: c)
        monkeypatch.setattr(server, "_inbox", None)
        monkeypatch.setattr(server, "_my_threads", set())
        monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
        monkeypatch.setattr(server.time, "time", lambda: NOW / 1000)

        async def my_id(_client):
            return ME
        monkeypatch.setattr(server, "_my_id", my_id)
        return c
    return make


async def test_no_page_in_time_says_so_and_answers_in_time(chat, monkeypatch) -> None:
    """#1862: the bridge does not answer before the budget: the call answers by then, and its
    `read` says not even the newest posts were read, never an empty "nothing open"."""
    monkeypatch.setattr(history_cache, "READ_BUDGET_SEC", 0.2)
    chat([], reach=Reach(NOW, ERROR, TIME, newest_failed=True), delay=5.0)
    began = time.monotonic()
    out = json.loads(await server.coordinator("tasks"))
    assert time.monotonic() - began < 1.0
    assert out["tasks"] == [] and "never a sign that nothing is open" in out["read"]["text"]


async def test_the_roster_answers_in_time_with_a_cold_cache_and_says_it_was_cut(chat, monkeypatch) -> None:
    """#1862: the roster reads with the same budget; with the read cut it answers with the cards
    it has and says so in `read`; a whole read carries no note."""
    monkeypatch.setattr(history_cache, "READ_BUDGET_SEC", 0.2)
    c = chat([], reach=Reach(NOW - HOUR, ERROR, TIME), delay=5.0)
    began = time.monotonic()
    out = json.loads(await server.coordinator("roster"))
    assert time.monotonic() - began < 1.0
    assert c.deadlines[0] is not None and out["read"]["kind"] == "partial" and "roster" in out
    chat([], reach=Reach(NOW - HOUR, DONE))
    assert "read" not in json.loads(await server.coordinator("roster"))


# --- the review of a9e8db511 -------------------------------------------------------------------


class _Kept:
    """A commit that keeps whatever it is given (kg43's probe): no cache rule between."""

    def __init__(self) -> None:
        self.k: Known | None = None

    def __call__(self, known: Known, _applied: Any) -> None:
        self.k = known


async def test_a_read_with_no_post_is_never_kept_so_later_calls_make_progress() -> None:
    """#1862 review (kg43's probe): a cold walk that got no page kept an empty range, which no page
    can meet: twelve later calls, each with time for five pages, gave the same 15 posts and kept
    none. An empty range is never committed and is no range."""
    ch, kept = SlowChan(60, delay=0.05), _Kept()
    await walk(ch.read, kept.k, 0, 25, commit=kept, time_of=_at, deadline=_soon(-1))
    assert kept.k is None
    got = None
    for _ in range(12):
        got = await walk(ch.read, kept.k, 0, 25, commit=kept, time_of=_at, deadline=_soon(0.28))
    assert got is not None and got.ended == DONE and len(got.raws) == 60


async def test_a_walk_that_starts_anew_keeps_the_old_range_until_its_first_fresh_page() -> None:
    """#1862 review, the deadline case of #1861's fix: a marked post is gone, so the walk starts anew;
    its deadline comes before the first fresh page: the old range stays."""
    ch, cache = SlowChan(9, delay=0.0), Cache()
    await walk(ch.read, None, 0, 25, commit=_keep(cache), time_of=_at)
    cache.touched("home", _id(4))
    ch.posts = [r for r in ch.posts if r["id"] != _id(4)]  # deleted: its thread no longer shows it
    ch.delay = 0.1
    old = cache.fresh("home")
    assert old is not None
    await walk(ch.read, old, 0, 25, commit=_keep(cache), time_of=_at, deadline=_soon(0.15),
               touched=cache.marks("home"), read_thread=ch.thread)
    kept = cache.fresh("home")
    assert kept is not None and _ids(kept) == _ids(old)


async def test_a_range_cut_one_page_before_the_cap_ends_at_the_cap_after_a_new_post() -> None:
    """#1862 review (kg43's probe): cap 5 pages, cut by time after 4, one new post: the page that
    meets the range spends the last page, nothing more is read below, and the range ends at the
    cap (`read_back_to`), never stuck at `error time`."""
    ch, kept = SlowChan(60, delay=0.05), _Kept()
    cut = await walk(ch.read, None, 0, 5, commit=kept, time_of=_at, deadline=_soon(0.23))
    assert cut.ended == ERROR and cut.reason == TIME and cut.span == 4
    ch.add()
    for _ in range(3):
        got = await walk(ch.read, kept.k, 0, 5, commit=kept, time_of=_at, deadline=_soon(5))
        assert got.ended == history_cache.CAP and not got.reach(0).partial


def test_the_time_note_promises_no_resume() -> None:
    """#1862 review: where the fresh pages did not meet the range the next call starts over, so the
    note says only to ask again."""
    note = Reach(1_700_000_000_000, ERROR, TIME).note()
    assert note is not None and note["text"].endswith("ask again") and "goes on" not in note["text"]


async def test_a_caller_without_deadline_never_takes_another_callers_cut() -> None:
    """#1862 review: a stall caller and a coordinator caller both wait on an older walk; the
    coordinator caller starts the next walk with its deadline, the stall caller joins it. That walk's
    end by time is not the stall caller's answer: it reads again, whole."""
    ch, cache, flights = SlowChan(30, delay=0.04), Cache(), Flights()
    gate = asyncio.Event()

    async def older() -> Known:
        await gate.wait()
        return Known([], DONE)

    async def mine(deadline: float | None = None) -> Known:
        return await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at,
                          deadline=deadline, progress=lambda k: flights.progress("home", k))

    first = asyncio.create_task(flights.run("home", older))
    await asyncio.sleep(0.01)
    coord_deadline = _soon(0.15)
    coord = asyncio.create_task(flights.run("home", lambda: mine(coord_deadline), deadline=coord_deadline))
    await asyncio.sleep(0.01)
    stall = asyncio.create_task(flights.run("home", mine))
    await asyncio.sleep(0.01)
    gate.set()
    got = await stall
    assert got.ended == DONE and len(got.raws) == 30, (got.ended, got.reason)
    assert (await coord).reach(0).partial
    await first


async def test_an_older_walk_taken_just_before_the_deadline_is_partial() -> None:
    """#1862 review: a walk begun before the caller came ends within the last 50 ms of its deadline:
    taken as the answer, it is partial (a post from just before the call may be missing)."""
    flights = Flights()
    gate = asyncio.Event()

    async def older() -> Known:
        await gate.wait()
        return Known([{"id": _id(1), "create_at": 1}], DONE, time_of=_at)

    first = asyncio.create_task(flights.run("home", older))
    await asyncio.sleep(0.01)
    late = asyncio.create_task(flights.run("home", older, deadline=_soon(0.04)))
    await asyncio.sleep(0.005)
    gate.set()
    got = await late
    assert got.reach(0).partial
    await first


async def test_busy_is_asked_again_within_the_deadline(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862 review: a read cut at its deadline still runs on the bridge, which answers the next one
    `busy`; the window walk's pages ask again shortly instead of ending partial at once, within the
    deadline and, for a caller without one (ASSIGNMENTS, the hand-over, the hooks' roster), for
    HISTORY_SEC at most. A thread read at delivery is not asked again: a person's post waits no longer."""
    from bridge_rig import Refused
    from choirbus import nats_port
    from choirbus.requests import RequestError

    monkeypatch.setattr(nats_port, "HISTORY_BUSY_RETRY_SEC", 0.05)
    port, _inner = await _setup(rig, monkeypatch)
    posts = _window(3)
    busy = [2]

    def answer(payload: dict[str, Any]) -> Any:
        if busy[0]:
            busy[0] -= 1
            return Refused("busy: a history read for this agent is already running, ask again")
        return _result(posts)

    try:
        async with Bridge(rig, answer) as fake:
            got, reach = await port.posts_after_reach(0, channel_id=WORK, deadline=_soon(3))
            assert reach is not None and not reach.partial and len(got) == 3 and len(fake.asked) == 3
            port._forget_known()
            busy[0], first = 2, len(fake.asked)
            got, reach = await port.posts_after_reach(0, channel_id=WORK)
            assert reach is not None and not reach.partial and len(got) == 3 and len(fake.asked) == first + 3
            busy[0], first = 1, len(fake.asked)
            with pytest.raises(RequestError, match="busy"):  # a thread read, as at delivery
                await port._history(HOME, thread="z" * 26)
            assert len(fake.asked) == first + 1
            busy[0], first = 1, len(fake.asked)
            with pytest.raises(RequestError, match="busy"):  # a thread read within a deadline neither (rugy)
                await port._history(HOME, thread="z" * 26, timeout=2.0)
            assert len(fake.asked) == first + 1
    finally:
        await port.stop()


async def test_one_new_post_per_call_does_not_count_as_a_page_each() -> None:
    """#1862 second review (a probe): a cap of 8 pages, one new post at each call and a page below
    that fails: each new post counted as a whole page, so the third call said `cap` with old pages
    still unread (6 pages read), and tasks were counted away. New posts count as full pages
    (`pages_held`)."""
    ch, kept = Chan(30), _Kept()
    ch.fail_at = 3
    await walk(ch.read, kept.k, 0, 8, commit=kept, time_of=_at)  # two pages, cut
    got = None
    for _ in range(3):
        ch.add()
        ch.fail_at, ch.asked = 3, []  # the newest page, one below, then a failure
        got = await walk(ch.read, kept.k, 0, 8, commit=kept, time_of=_at)
        assert got.ended != history_cache.CAP, (len(got.raws), kept.k and kept.k.pages_held)
    assert got is not None and kept.k is not None and kept.k.top_posts == 3 and kept.k.span == 5 and kept.k.pages_held == 6


@pytest.mark.parametrize("reach, tasks_note, roster_note", [
    (Reach(1_700_000_000_000, DONE), None, None),
    (Reach(1_700_000_000_000, DONE, floor_ms=1_700_000_000_000 + HOUR), "window", None),  # #1862, ADR-047
    (Reach(1_700_000_000_000, history_cache.CAP, floor_ms=1_700_000_000_000 + HOUR), "window", None),
    (Reach(1_700_000_000_000 + 2 * HOUR, history_cache.CAP, floor_ms=1_700_000_000_000 + HOUR), "read_back_to", None),
    (Reach(1_700_000_000_000, history_cache.CAP), "read_back_to", None),
    (Reach(1_700_000_000_000, ERROR, "the bridge did not answer within 35 s"), "partial", "partial"),
    (Reach(1_700_000_000_000, ERROR, TIME), "partial", "partial"),
    (Reach(1_700_000_000_000, ERROR, TIME, newest_failed=True), "partial", "partial"),
    (None, None, None),
])
def test_one_note_for_every_reader_of_the_window(reach, tasks_note, roster_note) -> None:
    """#1861 with #1862, RT-6.14 step 3: one way says a cut read. `_reach_note` is the `read` of
    every tool answer (the roster's only where the read was partial: at the page cap its newest
    cards are read), the deadline's text among them; `_cut_short`, for the table's line and the
    hand-over, holds exactly where the tasks' `read` stands, but for the coordinator's reading
    window (#1862, ADR-047), which is no cut (those readers have none)."""
    note = server._reach_note(reach)
    assert (note["read"]["kind"] if note else None) == tasks_note
    roster = server._reach_note(reach, partial_only=True)
    assert (roster["read"]["kind"] if roster else None) == roster_note
    assert server._cut_short([reach]) is (tasks_note not in (None, "window"))
    if reach is not None and reach.reason == TIME:
        assert "ran out of time" in note["read"]["text"] and "ask again" in note["read"]["text"]


# --- the reading window (#1862, ADR-047) --------------------------------------------------------

FLOOR = 1_000_000 + 20 * 1000  # `Chan`'s post 20


async def test_a_floor_ends_the_walk_at_the_cap_and_a_deeper_call_reads_on() -> None:
    """#1862, ADR-047, RT-6.14 step 3: a cold walk with a floor stops at the first page that reaches
    below it, as `cap` with the cursor below (the reach covers the window: its note is `window`); a
    call with the same floor reads nothing below; a deeper call (the stall check's, RT-6.19 step 2:
    no floor) reads on below the range to the window's end."""
    ch, cache = Chan(30), Cache()
    got = await walk(ch.read, None, 0, 25, commit=_keep(cache), time_of=_at, floor=FLOOR)
    assert got.ended == history_cache.CAP and _ids(got) == list(range(29, 17, -1)) and got.cursor == _id(18)
    assert dataclasses.replace(got.reach(0), floor_ms=FLOOR).note()["kind"] == "window"
    ch.asked = []
    again = await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at, floor=FLOOR)
    assert ch.asked == [""] and again.ended == history_cache.CAP  # the newest page only
    whole = await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at)
    assert whole.ended == DONE and _ids(whole) == list(range(29, -1, -1))


async def test_the_deadline_still_ends_a_walk_with_a_floor() -> None:
    """#1862: the floor lies deep, the bridge is slow: the deadline ends the walk first, as TIME."""
    ch = SlowChan(60, delay=0.05)
    got = await walk(ch.read, None, 0, 25, time_of=_at, deadline=_soon(0.12), floor=1_000_000 + 1000)
    assert got.ended == ERROR and got.reason == TIME


async def test_the_stall_check_never_takes_a_walk_cut_at_a_coordinator_floor() -> None:
    """#1862, ADR-047, RT-6.19 step 2: a coordinator walk with a floor runs; the stall check (no
    floor) joins it. That walk's end at the floor is not the stall check's answer: it reads on, whole."""
    ch, cache, flights = SlowChan(30, delay=0.02), Cache(), Flights()

    async def mine(floor: int | None = None) -> Known:
        return await walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache), time_of=_at, floor=floor,
                          progress=lambda k: flights.progress("home", k))

    coord = asyncio.create_task(flights.run("home", lambda: mine(FLOOR), floor=FLOOR))
    await asyncio.sleep(0.01)
    stall = await flights.run("home", mine)
    assert stall.ended == DONE and len(stall.raws) == 30
    assert (await coord).ended == history_cache.CAP
    # a member's read (a higher floor) takes a deeper walk's answer as it is
    member = await flights.run("home", lambda: mine(FLOOR + 5000), floor=FLOOR + 5000)
    assert member.ended == DONE


@pytest.mark.parametrize("crown, days, back", [
    (False, None, 6 * HOUR), (True, None, DAY), (False, 3, 3 * DAY), (True, 2, 2 * DAY),
    (False, 0, DAY), (False, 40, 14 * DAY)])
async def test_the_window_by_role_and_days(chat, monkeypatch, crown, days, back) -> None:
    """#1862, ADR-047, RT-6.14 step 3: a member reads the last 6 h, the crown holder 1 day, `days`
    the last n for anyone (1 to 14); the bridge request keeps its 14 days (`since`), the floor is
    local. A post before the floor is no task; the note names the window and the next `days`."""
    c = chat([P("old", LEIT, "TASK · seven hours ago · @agent-a", at=-7 * HOUR),
              P("new", LEIT, "TASK · fresh · @agent-a", at=-HOUR)], reach=Reach(NOW - 14 * DAY, DONE))
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: crown)
    out = json.loads(await server.coordinator("tasks", days=days))
    assert c.floors == [NOW - back]
    assert {r["task"] for r in out["tasks"]} == ({"new"} if back < 7 * HOUR else {"old", "new"})
    text = out["read"]["text"]
    assert out["read"]["kind"] == "window"
    assert ("whole 14-day window" in text) if back == 14 * DAY else ("older: days=" in text)
    if back == 6 * HOUR:
        assert text.startswith("read the last 6 h") and text.endswith("older: days=1")
    if back < 14 * DAY:  # #1862 review: what is quiet for longer is not listed, said
        assert "; open tasks and asks quiet for longer are not listed; older: days=" in text


async def test_days_is_for_the_reads_only(chat) -> None:
    """#1862: `days` with another action is refused."""
    chat([])
    assert "days" in json.loads(await server.coordinator("who", days=3))["refused"]


async def test_an_old_root_with_a_fresh_reply_stays_with_its_root_read_back(chat, monkeypatch) -> None:
    """#1862, ADR-047, RT-6.14 step 3: a TASK from 3 days ago, taken then, with a reply an hour ago.
    `tasks.build` drops a reply without its root, so the root comes from what the read holds, or,
    where it holds none, from the thread (at most ROOTS_MAX); a root not read is counted."""
    thread = [P("t", LEIT, "TASK · old · @agent-a", at=-3 * DAY), P("t1", A, "ACK · on it", root="t", at=-3 * DAY + 1),
              P("t2", A, "PROGRESS · still on it", root="t", at=-HOUR)]
    from choirbus import tasks
    assert tasks.build(thread[2:], NAMES, now_ms=NOW) == []  # today: no root, no task
    c = chat(thread, reach=Reach(NOW - 14 * DAY, DONE))
    out = json.loads(await server.coordinator("tasks"))
    assert [(r["task"], r.get("agent")) for r in out["tasks"]] == [("t", "agent-a")] and "roots_missing" not in out

    async def only_new(since_ms, channel_id=None, deadline=None, floor_ms=None):
        return [p for p in await c.posts_after(since_ms) if p.create_at >= floor_ms], Reach(NOW - 14 * DAY, DONE)

    c.posts_after_reach = only_new  # type: ignore[attr-defined]
    out = json.loads(await server.coordinator("tasks"))
    assert [(r["task"], r.get("agent")) for r in out["tasks"]] == [("t", "agent-a")] and "roots_missing" not in out

    async def broken(_root):
        raise TimeoutError("the bridge did not answer")

    c.thread = broken  # type: ignore[method-assign]
    out = json.loads(await server.coordinator("tasks"))
    assert out["tasks"] == [] and out["roots_missing"] == 1


async def test_an_agent_whose_hello_is_older_than_the_window_keeps_its_card(chat, monkeypatch) -> None:
    """#1862, ADR-047, RT-6.14 step 4: the roster's rows come from the leases; an agent's HELLO from
    3 days ago, which the read holds, still gives its row task, role and skills (nothing read for it)."""
    from choirbus import a2a
    from choirbus.model import RosterEntry

    card = a2a.card(name="agent-a", task="docs", version="0.31.0", capabilities="gh push", model="m")
    chat([P("h", A, "HELLO @agent-a", props={"agent_card": card}, at=-3 * DAY)], reach=Reach(NOW - 14 * DAY, DONE))

    async def rows(_client):
        return [RosterEntry("agent-a", "working")]

    monkeypatch.setattr(server.lease, "roster", rows)
    [row] = json.loads(await server.coordinator("roster"))["roster"]
    assert (row["task"], row["role"], row["skills"]) == ("docs", "member", ["gh push"])


@pytest.mark.parametrize("hello_at, note", [(-3 * DAY, True), (-HOUR, False)])
async def test_a_roster_says_why_a_card_is_empty_where_the_read_stopped_at_the_floor(
        chat, monkeypatch, hello_at, note) -> None:
    """#1862 review, ADR-047, RT-6.14 step 4: a member's roster (6 h) whose read stopped at the floor:
    an agent whose HELLO is 3 days old and not held has an empty role and skills, and the answer says
    why in one line through `read`; one whose HELLO lies in the window has its card and no line."""
    from choirbus import a2a
    from choirbus.model import RosterEntry

    card = a2a.card(name="agent-a", task="docs", version="0.31.0", capabilities="gh push", model="m")
    held = [P("h", A, "HELLO @agent-a", props={"agent_card": card}, at=hello_at)] if not note else []
    chat(held, reach=Reach(NOW - 6 * HOUR - 1000, history_cache.CAP))

    async def rows(_client):
        return [RosterEntry("agent-a", "working")]

    monkeypatch.setattr(server.lease, "roster", rows)
    out = json.loads(await server.coordinator("roster"))
    [row] = out["roster"]
    assert ("role" in row) is not note
    if note:
        assert out["read"] == {"kind": "window", "text": "role and skills are empty where an agent's "
                               "HELLO is older than 6 h; older: days=1"}
    else:
        assert "read" not in out
    # the overview's roster rows take the same path: only a row with an empty role gets the line
    floored = Reach(NOW - 6 * HOUR - 1000, history_cache.CAP, floor_ms=NOW - 6 * HOUR)
    assert server._reach_note(floored, partial_only=True, rows=[{"agent": "agent-a", "role": "member"}]) == {}
    assert server._reach_note(floored, partial_only=True, rows=[{"agent": "agent-a"}])["read"]["kind"] == "window"


@pytest.mark.parametrize("action", ["tasks", "roster"])
async def test_the_whole_answer_comes_within_the_budget(chat, monkeypatch, action) -> None:
    """#1862 (rugy's review): the deadline bounds the whole answer, not only its walk: with the
    lookups after the read slow (the names, the roster), the answer still comes by the budget and
    says it is not complete, never that nothing is open."""
    monkeypatch.setattr(history_cache, "READ_BUDGET_SEC", 0.3)
    c = chat([P("new", LEIT, "TASK · fresh · @agent-a", at=-HOUR)], reach=Reach(NOW - 14 * DAY, DONE))

    async def slow(*_a, **_kw):
        await asyncio.sleep(5)
        return {}

    c.usernames = slow  # type: ignore[method-assign]
    monkeypatch.setattr(server.lease, "roster", slow)
    began = time.monotonic()
    out = json.loads(await server.coordinator(action))
    assert time.monotonic() - began < 1.0
    assert out["read"]["kind"] == "partial" and "never a sign that nothing is open" in out["read"]["text"]
    assert out.get("tasks", out.get("roster")) == []


async def test_the_bridge_request_keeps_since_and_the_floor_stays_local(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862, ADR-047, RT-6.42 step 11: a read with a floor asks the bridge with the same `since` as
    one without (nothing changes on the wire), stops at the first page below the floor and answers
    the posts from it on; the read without a floor afterwards goes on below and has all 40."""
    port, _inner = await _setup(rig, monkeypatch)
    posts = _window(40)
    try:
        async with Bridge(rig, _pages_of(posts, 4, 0.0)) as fake:
            floor = posts[9]["create_at"]
            got, reach = await port.posts_after_reach(0, channel_id=WORK, floor_ms=floor)
            floored = fake.asked[:]
            assert len(floored) == 3 and reach is not None and reach.ended == history_cache.CAP
            assert len(got) == 10 and all(p.create_at >= floor for p in got)
            whole, wreach = await port.posts_after_reach(0, channel_id=WORK)
            assert wreach is not None and wreach.ended == DONE and len(whole) == 40
            fortnight = time.time() * 1000 - 14 * 86_400_000  # tasks.WINDOW_DAYS: the bridge's bound
            assert all(abs(a["since"] - fortnight) < 60_000 for a in fake.asked)
    finally:
        await port.stop()


# --- rugy's review of 070b7998d ------------------------------------------------------------------


async def test_an_older_bridges_forward_walk_says_when_it_was_cut(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862 review, RT-6.14 step 3: an older bridge reads the window oldest first. Its walk to the
    page cap with posts left, and a failed page, are `partial` through the one note (never a whole
    or an empty window); a walk to the end is the whole window. A failed page, or a slow walk past the
    caller's deadline, says the bridge is too old, never "ask again" (#1862 review: every repeat
    would fail alike)."""
    from bridge_rig import P2, Refused

    port, _inner = await _setup(rig, monkeypatch)
    mode = ["endless"]

    async def older(payload: dict[str, Any]) -> Any:
        if "newest" in payload:
            return 'the history read\'s payload: json: unknown field "newest"'
        if mode[0] == "slow":
            await asyncio.sleep(0.3)
        if mode[0] == "fails":
            return Refused("the bridge's Mattermost did not answer")
        at = payload["since"] + 1
        return _result([_post(P2, anchor="", create_at=at)], more=mode[0] in ("endless", "slow"), next_ms=at + 1)

    try:
        async with Bridge(rig, older):
            got, reach = await port.posts_after_reach(0, channel_id=WORK, max_pages=3)
            assert reach is not None and reach.partial and reach.reason == history_cache.FORWARD
            assert "older bridge" in server._reach_note(reach)["read"]["text"] and server._cut_short([reach])
            mode[0] = "fails"
            got, reach = await port.posts_after_reach(0, channel_id=WORK, max_pages=3)
            assert got == [] and reach is not None and reach.partial and server._cut_short([reach])
            too_old = "the bridge is older than 0.107.0 and reads forward: this answer is not complete; update the bridge"
            assert server._reach_note(reach)["read"]["text"] == too_old
            mode[0] = "slow"
            began = time.monotonic()
            got, reach = await port.posts_after_reach(0, channel_id=WORK, max_pages=25, deadline=_soon(0.5))
            assert time.monotonic() - began < 1.0
            assert got == [] and reach is not None and reach.partial
            assert server._reach_note(reach)["read"]["text"] == too_old
            mode[0] = "whole"
            got, reach = await port.posts_after_reach(0, channel_id=WORK, max_pages=3)
            assert reach is not None and reach.ended == DONE and not server._cut_short([reach])
    finally:
        await port.stop()


async def test_a_walk_without_a_deadline_is_bounded_all_the_same(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862 review: the stall check's, ASSIGNMENTS' and the hand-over's walks have no caller's
    deadline; with slow (or busy) pages they still end by WALK_MAX_SEC, partial as TIME, and the
    next call goes on at the cursor."""
    monkeypatch.setattr(history_cache, "WALK_MAX_SEC", 0.5)
    port, _inner = await _setup(rig, monkeypatch)
    try:
        async with Bridge(rig, _pages_of(_window(40), 4, 0.15)):
            began = time.monotonic()
            got, reach = await port.posts_after_reach(0, channel_id=WORK)
            assert time.monotonic() - began < 1.2
            assert reach is not None and reach.partial and reach.reason == TIME and 0 < len(got) < 40
    finally:
        await port.stop()


async def test_the_whole_answer_through_the_real_port_comes_within_the_budget(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1862 review, end to end: coordinator("tasks") on the real port, slow pages from the bridge
    and a slow lookup after the read (the names): the answer comes within READ_BUDGET_SEC and a small
    margin, and says it is not complete."""
    monkeypatch.setattr(history_cache, "READ_BUDGET_SEC", 1.0)
    port, _inner = await _setup(rig, monkeypatch)
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(server, "_inbox", None)
    monkeypatch.setattr(server, "_my_threads", set())

    async def slow(*_a: Any, **_kw: Any) -> dict[str, str]:
        await asyncio.sleep(10)
        return {}

    try:
        async with Bridge(rig, _pages_of(_window(40), 4, 0.2)):
            monkeypatch.setattr(port, "usernames", slow)
            began = time.monotonic()
            out = json.loads(await server.coordinator("tasks"))
            assert time.monotonic() - began < 1.5, out
            assert out["read"]["kind"] == "partial", out
    finally:
        await port.stop()
