"""#1862, RT-6.14 step 3 (RT-6.19 step 2, RT-6.42 step 11): coordinator("tasks"), ("all_tasks") and
("roster") answer within a time budget, and the task list stays short.

The first call after a start read the home's whole window through the bridge (about a minute in a
busy home), so a harness with a 60 s limit per tool call got nothing. Now the read stops at its
deadline (history_cache.READ_BUDGET_SEC) as an error of TIME, says how far it read, and the next
call goes on at the cursor; a caller that joined a walk without a deadline (the stall check's)
leaves it at its own and the walk goes on. Tasks without movement for 24 h (done) or 3 days (the
rest) are counted in `older`, not listed; `coordinator("all_tasks")` lists them all.
Short real deadlines, no 40 s waits.
"""

import asyncio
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
from bridge_rig import Bridge, _now, _post, _result, _setup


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

        async def posts_after_reach(since_ms, channel_id=None, deadline=None):
            c.deadlines.append(deadline)  # type: ignore[attr-defined]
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


def _old_and_new() -> list[Any]:
    return [
        P("quiet4d", LEIT, "TASK · old and quiet · @agent-a", at=-5 * DAY),
        P("q1", A, "ACK · on it", root="quiet4d", at=-4 * DAY),
        P("moved", LEIT, "TASK · old but moved · @agent-a", at=-6 * DAY),
        P("m1", HUMAN, "how is it going?", root="moved", at=-2 * DAY),  # movement by anyone
        P("blocked", LEIT, "TASK · old and blocked · @agent-a", at=-6 * DAY),
        P("b1", A, "ACK · on it", root="blocked", at=-6 * DAY + 1),
        P("b2", A, "BLOCKED · on the bridge", root="blocked", at=-5 * DAY),
        P("asked", LEIT, "TASK · old with an open ask · @agent-a", at=-6 * DAY),
        P("a1", A, "ACK · on it", root="asked", at=-6 * DAY + 1),
        P("a2", A, "\U0001F64B @dembaca — **Merge #57?**", root="asked", at=-5 * DAY),
        P("review", LEIT, "TASK · in review, 2 days · @agent-a", at=-3 * DAY),
        P("r1", A, "ACK · on it", root="review", at=-3 * DAY + 1),
        P("r2", A, "REVIEW · PR #57", root="review", at=-2 * DAY),
        P("fresh", LEIT, "TASK · new · @agent-a", at=-HOUR),
    ]


async def test_old_tasks_are_counted_the_exceptions_kept_and_all_tasks_lists_everything(chat) -> None:
    """#1862: three days without movement: counted in `older`, not listed; a reply by anyone moves
    a task; `blocked` and a task with an open ask in its thread stay; `review` counts by 3 days
    too; the asks stay a list of their own. `all_tasks` lists every task; the stall's
    `tasks.build` is not cut."""
    c = chat(_old_and_new(), reach=Reach(0, DONE))
    out = json.loads(await server.coordinator("tasks"))
    assert {r["task"] for r in out["tasks"]} == {"moved", "blocked", "asked", "review", "fresh"}
    assert out["older"] == {"count": 1, "done_quiet_h": 24, "others_quiet_days": 3,
                            "all": 'coordinator("all_tasks")'}
    assert [a["ask"] for a in out["asks"]] == ["a2"]
    every = json.loads(await server.coordinator("all_tasks"))
    assert {r["task"] for r in every["tasks"]} == {r["task"] for r in out["tasks"]} | {"quiet4d"}
    assert "older" not in every
    assert all(d is not None for d in c.deadlines)  # both read with the budget
    from choirbus import tasks
    assert "quiet4d" in {r["task"] for r in tasks.build(_old_and_new(), NAMES, now_ms=NOW)}


async def test_a_partial_read_counts_no_task_away(chat) -> None:
    """#1862: what moved a task may lie unread: after a partial read every task is listed."""
    chat(_old_and_new(), reach=Reach(NOW - 7 * DAY, ERROR, TIME))
    out = json.loads(await server.coordinator("tasks"))
    assert "quiet4d" in {r["task"] for r in out["tasks"]} and "older" not in out
    assert out["read"]["kind"] == "partial"


def test_done_is_counted_after_24_hours_and_mandated_and_followed_stay() -> None:
    """#1862: `done` without movement for 24 h is counted; any other status after 3 days; never a
    `mandated` or `followed` task."""
    rows = [{"task": "d23", "status": "done"}, {"task": "d25", "status": "done"},
            {"task": "o2", "status": "active"}, {"task": "o4", "status": "active"},
            {"task": "man", "status": "open", "mandated": "x"}, {"task": "fol", "status": "open", "followed": "y"}]
    moved = {"d23": NOW - 23 * HOUR, "d25": NOW - 25 * HOUR, "o2": NOW - 2 * DAY, "o4": NOW - 4 * DAY,
             "man": NOW - 9 * DAY, "fol": NOW - 9 * DAY}
    keep, older = server._short_tasks(rows, moved, [], [], Reach(0, DONE), now_ms=NOW)
    assert [r["task"] for r in keep] == ["d23", "o2", "man", "fol"] and older["older"]["count"] == 2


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
