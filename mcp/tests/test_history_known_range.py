"""#1861, RT-6.14 step 3 (RT-6.42 step 11): the task window's known range (`history_cache`).

`posts_after` reads a channel's 14-day window newest first, one page per request. The raws of
the contiguous range from the newest post down are kept for HISTORY_CACHE_SEC: the next call
reads the newest page fresh and walks back only until it meets the range, and goes on below it
where the last walk ended early. What was read before a failed page stands; the answer says how
far back it reaches (`partial` on an error, `read back to` at the cap). One walk per channel
runs at a time, shared by the callers that come meanwhile.

Request counts per call, a window of 10 pages (before: every call walked the whole window, 10
requests each; a cap of 25 pages made 25 each, ~55 s measured):

=========================  ======  =====
call                       before  after
=========================  ======  =====
first                      10      10
second, nothing new        10      1
second, one new page       10      2
=========================  ======  =====
"""

import asyncio
import time
import subprocess
import sys
from typing import Any

import pytest

from choirbus import history_cache
from choirbus.history_cache import CAP, DONE, ERROR, Cache, Flights, Known, NoNewest, walk


def _id(i: int) -> str:
    return f"{i:026d}"


def _raw(i: int, **extra: Any) -> dict[str, Any]:
    return {"id": _id(i), "create_at": 1_000_000 + i * 1000, "message": f"post {i}", **extra}


class Chan:
    """A channel on the bridge's newest read: pages of `size` newest first, `before` the cursor."""

    def __init__(self, n: int, size: int = 3) -> None:
        self.posts = [_raw(i) for i in range(n)]
        self.size = size
        self.asked: list[str] = []
        self.fail_at: int | None = None  # the request number (1-based) that fails
        self.gate: asyncio.Event | None = None  # each request waits on it while set
        self.threads: list[str] = []
        self.hold_from: int | None = None  # requests from this number on wait on `hold`
        self.hold = asyncio.Event()

    def add(self, k: int = 1) -> None:
        n = len(self.posts)
        self.posts += [_raw(i) for i in range(n, n + k)]

    async def read(self, before: str) -> tuple[dict[str, Any] | None, list[Any]]:
        self.asked.append(before)
        if self.gate is not None:
            await self.gate.wait()
        if self.hold_from is not None and len(self.asked) >= self.hold_from:
            await self.hold.wait()
        if self.fail_at is not None and len(self.asked) == self.fail_at:
            raise TimeoutError("the bridge did not answer within 35 s")
        newest = sorted(self.posts, key=lambda r: -r["create_at"])
        at = 0 if not before else next(i for i, r in enumerate(newest) if r["id"] == before) + 1
        page = [dict(r) for r in newest[at:at + self.size]]
        more = at + self.size < len(newest)
        return ({"more": True, "before": page[-1]["id"]} if more else {}), page

    async def thread(self, mm: str) -> tuple[dict[str, Any] | None, list[Any]]:
        self.threads.append(mm)
        return {}, [dict(r) for r in self.posts if r["id"] == mm]


def _at(raw: Any) -> int:
    return int(raw["create_at"])


def _walk(*args: Any, **kwargs: Any) -> Any:
    """`walk` with the time the port reads off a raw (the adapter's part)."""
    return walk(*args, time_of=_at, **kwargs)


def _keep(cache: Cache, ch: str = "home") -> Any:
    """The port's commit: the range kept, the live marks it read fresh forgotten."""
    return lambda known, applied: cache.put(ch, known, cache.gen(ch), applied)


def _ids(known: Known) -> list[int]:
    return [int(r["id"]) for r in known.raws]


async def test_a_failed_page_keeps_the_pages_before_it_and_the_next_call_goes_on_below() -> None:
    """#1861: page 3 raises: pages 1 and 2 stand, the read is partial with the reason and the
    time it reached; the next call reads the newest page, meets the range and goes on from its
    lower bound."""
    ch, cache = Chan(10), Cache()
    ch.fail_at = 3
    got = await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    assert _ids(got) == [9, 8, 7, 6, 5, 4] and got.ended == ERROR and "35 s" in got.reason
    reach = got.reach(0)
    assert reach.partial and reach.back_to_ms == _raw(4)["create_at"]
    note = reach.note()
    assert note is not None and note["kind"] == "partial" and "35 s" in note["text"]
    ch.fail_at, ch.asked = None, []
    again = await _walk(ch.read, cache.fresh("home"), 0, 25,
                       commit=_keep(cache))
    assert ch.asked[0] == "" and ch.asked[1] == _id(4)  # the newest page, then below the range
    assert _ids(again) == list(range(9, -1, -1)) and again.ended == DONE
    assert again.reach(0).note() is None


async def test_the_page_cap_says_read_back_to_and_is_not_partial() -> None:
    """#1861: the cap is the normal case of a busy home: `read back to <time>`, not partial; and
    the next call does not walk on below a range that holds the cap's pages already."""
    ch, cache = Chan(30), Cache()
    got = await _walk(ch.read, None, 0, 3, commit=_keep(cache))
    assert got.ended == CAP and len(ch.asked) == 3
    reach = got.reach(0)
    note = reach.note()
    assert not reach.partial and note is not None and note["kind"] == "read_back_to"
    assert "read back to" in note["text"]
    ch.asked = []
    await _walk(ch.read, cache.fresh("home"), 0, 3, commit=_keep(cache))
    assert ch.asked == [""]


async def test_a_second_call_reads_one_page_when_nothing_is_new_and_two_for_a_new_page() -> None:
    """#1861: the request counts of this module's table: 10, then 1, then 2."""
    ch, cache = Chan(30), Cache()

    keep = _keep(cache)

    first = await _walk(ch.read, None, 0, 25, commit=keep)
    assert len(ch.asked) == 10 and first.ended == DONE
    ch.asked = []
    second = await _walk(ch.read, cache.fresh("home"), 0, 25, commit=keep)
    assert ch.asked == [""] and _ids(second) == _ids(first)
    ch.add(3)
    ch.asked = []
    third = await _walk(ch.read, cache.fresh("home"), 0, 25, commit=keep)
    assert len(ch.asked) == 2 and _ids(third)[:4] == [32, 31, 30, 29] and len(third.raws) == 33


async def test_the_range_lives_ten_minutes_and_is_bounded() -> None:
    """#1861: HISTORY_CACHE_SEC from the walk that read its oldest part; CACHE_CHANNELS ranges at
    most; a range past CACHE_POSTS ends at the cap."""
    cache = Cache()
    cache.put("home", Known([_raw(1)], DONE, at=100.0), cache.gen("home"))
    assert cache.fresh("home", now=100.0 + history_cache.HISTORY_CACHE_SEC - 1) is not None
    assert cache.fresh("home", now=100.0 + history_cache.HISTORY_CACHE_SEC) is None
    for i in range(history_cache.CACHE_CHANNELS + 1):
        cache.put(f"c{i}", Known([_raw(i)], DONE, at=1e12), cache.gen(f"c{i}"))
    assert cache.fresh("c0", now=1e12) is None and cache.fresh("c1", now=1e12) is not None
    big = history_cache._bounded(Known([_raw(i) for i in range(history_cache.CACHE_POSTS + 5)], DONE))
    assert len(big.raws) == history_cache.CACHE_POSTS and big.ended == CAP


async def test_a_drop_and_a_walk_that_began_before_it() -> None:
    """#1861: a closed home, a lost channel, a reconnect drop the ranges; a walk begun before the
    drop never writes its range back."""
    cache = Cache()
    gen = cache.gen("home")
    cache.drop(["home"])
    cache.put("home", Known([_raw(1)], DONE, at=1e12), gen)
    assert cache.fresh("home", now=1e12) is None
    cache.put("home", Known([_raw(1)], DONE, at=1e12), cache.gen("home"))
    gen = cache.gen("home")
    cache.drop()
    assert cache.fresh("home", now=1e12) is None
    cache.put("home", Known([_raw(1)], DONE, at=1e12), gen)
    assert cache.fresh("home", now=1e12) is None


async def test_a_post_touched_live_is_read_again_by_its_thread() -> None:
    """#1861: a person's reaction came or went live on a post of the range: the next call reads
    that post's thread and takes its fresh raw; a post the thread no longer has drops the range."""
    ch, cache = Chan(10), Cache()

    keep = _keep(cache)

    await _walk(ch.read, None, 0, 25, commit=keep)
    ch.posts[1] = _raw(1, metadata={"reactions": [{"emoji_name": "white_check_mark", "create_at": 5}]})
    cache.touched("home", _id(1))
    cache.touched("home", _id(99))  # not in the range: nothing to read, the mark is forgotten too
    ch.asked = []
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                     read_thread=ch.thread, commit=keep)
    assert ch.threads == [_id(1)] and ch.asked == [""] and not cache.marks("home")
    assert next(r for r in got.raws if r["id"] == _id(1))["metadata"]["reactions"][0]["create_at"] == 5
    del ch.posts[2]  # deleted meanwhile: the thread read does not show it
    cache.touched("home", _id(2))
    ch.asked = []
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                     read_thread=ch.thread, commit=keep)
    assert len(ch.asked) == 4 and _id(2) not in {r["id"] for r in got.raws}  # read anew


async def test_an_older_bridge_raises_no_newest() -> None:
    async def refuse(_before: str) -> Any:
        raise NoNewest('unknown field "newest"')

    with pytest.raises(NoNewest):
        await _walk(refuse, None, 0, 25)


async def test_two_calls_at_once_make_one_walk_and_the_joiner_reads_the_newest_page() -> None:
    """#1861: a caller that comes while a walk runs awaits it instead of a whole walk of its own;
    afterwards it reads the newest page itself, so a post that came during the walk is seen."""
    ch, cache, flights = Chan(10), Cache(), Flights()
    ch.hold_from = 2  # the first page answers, the rest wait

    async def start() -> Known:
        return await _walk(ch.read, cache.fresh("home"), 0, 25,
                          commit=_keep(cache))

    first = asyncio.create_task(flights.run("home", start))
    await asyncio.sleep(0)
    second = asyncio.create_task(flights.run("home", start))
    await asyncio.sleep(0.01)
    assert ch.asked == ["", _id(7)]  # one walk running, the second caller waits on it
    ch.add()  # arrives during the shared walk, after its newest page
    ch.hold.set()
    a, b = await asyncio.gather(first, second)
    assert ch.asked[:4] == ["", _id(7), _id(4), _id(1)]
    assert ch.asked[4:] == [""]  # the joiner's own newest page, one request
    assert 10 not in _ids(a) and _ids(b)[0] == 10
    assert not flights.running("home")


async def test_a_cancelled_waiter_leaves_the_walk_to_the_others_and_the_last_one_ends_it() -> None:
    """#1861: the /clear hand-over's 3 s limit cancels its read: the walk goes on for the other
    caller; with no caller left it ends, and what it read before stands."""
    ch, cache, flights = Chan(10), Cache(), Flights()
    ch.gate = asyncio.Event()

    async def start() -> Known:
        return await _walk(ch.read, cache.fresh("home"), 0, 25,
                          commit=_keep(cache))

    first = asyncio.create_task(flights.run("home", start))
    await asyncio.sleep(0)
    second = asyncio.create_task(flights.run("home", start))
    await asyncio.sleep(0.01)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert flights.running("home")
    ch.gate.set()
    got = await second
    assert got.ended == DONE and len(got.raws) == 10

    ch2, cache2, flights2 = Chan(10), Cache(), Flights()
    ch2.hold_from = 2  # the first page answers, the second waits

    async def start2() -> Known:
        return await _walk(ch2.read, None, 0, 25, commit=_keep(cache2))

    only = asyncio.create_task(flights2.run("home", start2))
    await asyncio.sleep(0.01)
    only.cancel()
    with pytest.raises(asyncio.CancelledError):
        await only
    await asyncio.sleep(0.01)
    assert not flights2.running("home")  # no waiter left: the walk ended, no task leaks
    left = cache2.fresh("home")
    assert left is not None and left.ended == ERROR and _ids(left) == [9, 8, 7] and len(ch2.asked) == 2
    assert left.cursor == _id(7)  # the next call goes on there


def _check(reactions: list[str]) -> dict[str, Any]:
    return {"metadata": {"reactions": [{"emoji_name": e, "create_at": 5} for e in reactions]}}


@pytest.mark.parametrize("before, after", [(["white_check_mark"], []), ([], ["white_check_mark"])])
async def test_a_reaction_that_comes_or_goes_during_a_running_walk_is_read_at_the_next(
        before: list[str], after: list[str]) -> None:
    """#1861: the mark of a reaction taken off (or put on) while a walk runs outlives that walk,
    which took the marks before it began; the next call reads the post's thread and serves it
    as it is now, never the stale raw (a withdrawn ✅ would answer an ask)."""
    ch, cache = Chan(10), Cache()
    ch.posts[1] = _raw(1, **_check(before))
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    ch.hold_from, ch.asked = 1, []
    running = asyncio.create_task(_walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                                       read_thread=ch.thread, commit=_keep(cache)))
    await asyncio.sleep(0.01)
    ch.posts[1] = _raw(1, **_check(after))  # the person's reaction changes while the walk runs
    cache.touched("home", _id(1))
    ch.hold.set()
    await running
    assert set(cache.marks("home")) == {_id(1)}  # the walk that ran read it before: the mark stays
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                     read_thread=ch.thread, commit=_keep(cache))
    shown = next(r for r in got.raws if r["id"] == _id(1)).get("metadata", {}).get("reactions", [])
    assert [r["emoji_name"] for r in shown] == after and not cache.marks("home")


async def test_a_mark_outlives_a_newest_page_that_timed_out() -> None:
    """#1861: a walk that keeps nothing (its newest page timed out) leaves the marks; the answer
    serves the range but reaches back only to now (`newest_failed`), and the next walk reads the
    marked post's thread."""
    ch, cache = Chan(10), Cache()
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    ch.posts[1] = _raw(1, **_check(["x"]))
    cache.touched("home", _id(1))
    ch.fail_at, ch.asked = 1, []
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                     read_thread=ch.thread, commit=_keep(cache))
    reach = got.reach(0)
    assert reach.partial and reach.newest_failed and reach.back_to_ms > _raw(9)["create_at"]
    assert len(got.raws) == 10 and set(cache.marks("home")) == {_id(1)} and ch.threads == []
    ch.fail_at, ch.asked = None, []
    await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
               read_thread=ch.thread, commit=_keep(cache))
    assert ch.threads == [_id(1)] and not cache.marks("home")


async def test_a_failed_deep_page_with_a_range_reaches_back_only_as_far_as_the_fresh_pages() -> None:
    """#1861: the newest page answers, the next fails before they meet the range: the old range
    is served too, but the reach is the fresh pages' oldest post."""
    ch, cache = Chan(10), Cache()
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    ch.add(6)  # two fresh pages before the range
    ch.fail_at, ch.asked = 2, []
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache))
    reach = got.reach(0)
    assert reach.partial and not reach.newest_failed and reach.back_to_ms == _raw(13)["create_at"]
    assert _id(0) in {r["id"] for r in got.raws}


async def test_a_post_deleted_inside_the_newest_pages_is_gone_at_the_next_call() -> None:
    """#1861: a post of the range newer than the fresh pages' oldest one that they no longer
    show was deleted (two minutes ago, say): left out; one of that very millisecond stays."""
    ch, cache = Chan(10), Cache()
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    del ch.posts[8]  # inside the newest page
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, commit=_keep(cache))
    assert _id(8) not in {r["id"] for r in got.raws} and len(got.raws) == 9
    twin = {**_raw(5), "id": _id(50)}  # one millisecond with the page's oldest post
    merged = history_cache._merge([_raw(9), _raw(5)], [twin, _raw(4)], _at)
    assert [r["id"] for r in merged] == [_id(9), _id(5), _id(50), _id(4)]


async def test_marks_past_the_bound_drop_the_range_and_a_running_walk_keeps_nothing() -> None:
    cache = Cache()
    cache.put("home", Known([_raw(1)], DONE, at=1e12), cache.gen("home"))
    gen = cache.gen("home")
    for i in range(history_cache.DIRTY_MAX + 1):
        cache.touched("home", _id(100 + i))
    assert cache.fresh("home", now=1e12) is None and not cache.marks("home")
    cache.put("home", Known([_raw(1)], DONE, at=1e12), gen)
    assert cache.fresh("home", now=1e12) is None


async def test_an_empty_page_counts_no_span_so_the_walk_goes_on_below() -> None:
    """#1861: only pages that added posts count against the range's pages."""
    ch, cache = Chan(10), Cache()
    ch.fail_at = 2
    first = await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    assert first.span == 1 and first.ended == ERROR
    ch.fail_at = None
    again = await _walk(ch.read, cache.fresh("home"), 0, 2, commit=_keep(cache))
    assert again.span == 2 and len(again.raws) == 6  # the newest page (nothing new) is no span


async def test_a_second_change_on_a_marked_post_during_the_walk_below_is_read_at_the_next() -> None:
    """#1861: the walk read the marked post's thread, then the person's ✅ on it is taken off again
    while the walk goes on below the range: that walk's commit forgets only the change it read
    (the marks count changes per post), and the next call reads the thread once more."""
    ch, cache = Chan(10), Cache()
    ch.posts[5] = _raw(5, **_check(["white_check_mark"]))
    ch.fail_at = 3  # the range ends at a failed deep page: the next walk goes on below it
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    ch.fail_at, ch.asked = None, []
    ch.posts[5] = _raw(5, **_check(["white_check_mark", "eyes"]))
    cache.touched("home", _id(5))
    ch.hold_from = 2  # the newest page answers; the walk below the range waits
    running = asyncio.create_task(_walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                                       read_thread=ch.thread, commit=_keep(cache)))
    await asyncio.sleep(0.01)
    assert ch.threads == [_id(5)] and ch.asked == ["", _id(4)]  # the thread read, then below
    ch.posts[5] = _raw(5, **_check(["eyes"]))  # the ✅ taken off again, during the walk below
    cache.touched("home", _id(5))
    ch.hold.set()
    await running
    assert set(cache.marks("home")) == {_id(5)}  # the second change is still owed
    got = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                     read_thread=ch.thread, commit=_keep(cache))
    shown = next(r for r in got.raws if r["id"] == _id(5))["metadata"]["reactions"]
    assert [r["emoji_name"] for r in shown] == ["eyes"] and not cache.marks("home")


_SPIN = """
import asyncio
from choirbus.history_cache import DONE, Flights, Known


async def scenario():
    flights, gate = Flights(), asyncio.Event()

    async def start():
        await gate.wait()
        return Known([], DONE)

    first = asyncio.create_task(flights.run("c", start))
    await asyncio.sleep(0.01)

    async def late():
        await gate.wait()  # woken in the pass in which the walk ends
        return await flights.run("c", start)

    second = asyncio.create_task(late())
    await asyncio.sleep(0.01)
    gate.set()
    await asyncio.gather(first, second)
    print("ok")


asyncio.run(scenario())
"""


def test_a_caller_that_comes_as_the_walk_ends_does_not_spin() -> None:
    """#1861 (a review's probe): a caller that comes in the very loop pass in which the shared walk
    ended, before its done callback ran, starts a walk of its own instead of awaiting the done task
    over and over (that never yields, so the callback never ran and the server froze). Run in a
    process of its own with a time limit, which ends it, so a regression fails here instead of
    hanging the suite."""
    try:
        got = subprocess.run([sys.executable, "-c", _SPIN], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        pytest.fail("Flights.run spins on a walk that ended before its done callback ran")
    assert got.returncode == 0 and got.stdout.strip() == "ok", got.stderr


async def test_a_failed_thread_read_keeps_the_range_and_the_mark_and_says_partial() -> None:
    """#1861 (a review's probe): a marked post's thread read fails (and the bridge stays slow): the
    range and the mark stay, the answer is partial (a reaction on that post may be stale), and the
    next call reads the thread again; nothing is read anew and nothing is lost."""
    ch, cache = Chan(9), Cache()
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    cache.touched("home", _id(1))

    async def slow(_mm: str) -> Any:
        ch.fail_at = len(ch.asked) + 1  # the next page fails too
        raise TimeoutError("slow")

    got = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                      read_thread=slow, commit=_keep(cache))
    kept = cache.fresh("home")
    assert len(got.raws) == 9 and kept is not None and len(kept.raws) == 9 and kept.ended == DONE
    assert set(cache.marks("home")) == {_id(1)}
    reach = got.reach(0)
    assert reach.partial and "thread" in reach.reason and reach.back_to_ms == _raw(1)["create_at"] + 1
    ch.fail_at, ch.asked = None, []
    again = await _walk(ch.read, cache.fresh("home"), 0, 25, touched=cache.marks("home"),
                        read_thread=ch.thread, commit=_keep(cache))
    assert ch.threads == [_id(1)] and not cache.marks("home") and again.reach(0).note() is None


class _Kept:
    """A commit that keeps whatever it is given: no cache rule between."""

    def __init__(self) -> None:
        self.k: Known | None = None

    def __call__(self, known: Known, _applied: Any) -> None:
        self.k = known


async def test_a_failed_first_page_keeps_no_empty_range_and_the_next_call_reads_on() -> None:
    """#1861 (a review's probe): the first page fails, so the walk read no post; an empty range kept
    would meet no page any more, and every later call that failed deeper kept nothing. A range
    with no post is never kept and an empty one is no range: the next call keeps its pages and
    the one after goes on below them."""
    ch, kept = Chan(10), _Kept()
    ch.fail_at = 1
    first = await _walk(ch.read, kept.k, 0, 25, commit=kept)
    assert first.ended == ERROR and kept.k is None
    ch.fail_at, ch.asked = 3, []
    second = await _walk(ch.read, kept.k, 0, 25, commit=kept)
    assert second.ended == ERROR and kept.k is not None and _ids(kept.k) == [9, 8, 7, 6, 5, 4]
    ch.fail_at, ch.asked = None, []
    third = await _walk(ch.read, kept.k, 0, 25, commit=kept)
    assert ch.asked[1] == _id(4) and third.ended == DONE and len(third.raws) == 10
    assert Cache().fresh("home") is None
    cache = Cache()
    cache.put("home", Known([], ERROR, "x", at=time.monotonic()), cache.gen("home"))
    assert cache.fresh("home") is None


async def test_a_walk_that_starts_anew_keeps_the_old_range_until_its_first_fresh_page() -> None:
    """#1861: a marked post is gone, so the walk starts anew; its first page fails: the old range
    stays (it was dropped for an empty one), its mark too."""
    ch, cache = Chan(9), Cache()
    await _walk(ch.read, None, 0, 25, commit=_keep(cache))
    cache.touched("home", _id(4))
    ch.posts = [r for r in ch.posts if r["id"] != _id(4)]  # deleted: its thread no longer shows it
    old = cache.fresh("home")
    assert old is not None
    ch.fail_at, ch.asked = 2, []  # the newest page meets the range, the fresh walk's first page fails
    await _walk(ch.read, old, 0, 25, commit=_keep(cache), touched=cache.marks("home"), read_thread=ch.thread)
    kept = cache.fresh("home")
    assert kept is not None and _ids(kept) == _ids(old) and set(cache.marks("home")) == {_id(4)}
