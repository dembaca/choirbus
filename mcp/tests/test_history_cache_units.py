"""The units of `history_cache` the split of #1892 must not break (#1861, #1862, ADR-047).

The known range's walk is read in `test_history_known_range.py`; these rows are the pieces a
split turns into helpers, each read on its own: the reading window's floor (`floored`,
`roots_back`), the page walk (`_pages`, `_step`), the live marks (`_refresh`), the pages below a
range that ended early (`_below`) and the line an answer carries for a read that stopped early
(`Reach.note`, `Reach.cards_note`, `late`). The rule under all of them: a read that stops early
says so, and what it read before it stands.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

import pytest

from choirbus import history_cache
from choirbus.history_cache import CAP, DONE, ERROR, TIME, Known, Reach, _Cancelled  # noqa: PLC2701


def _id(i: int) -> str:
    return f"{i:026d}"


def _raw(i: int, **extra: Any) -> dict[str, Any]:
    return {"id": _id(i), "create_at": 1_000_000 + i * 1000, "message": f"post {i}", **extra}


@dataclass
class Post:
    """A post as the port hands it to `floored`: fields, a root and an author."""

    id: str
    create_at: int
    user_id: str = "alice"
    root_id: str = ""
    kind: str = "DEFAULT"
    props: dict[str, Any] = None  # type: ignore[assignment]
    message: str = "a post"

    def __post_init__(self) -> None:
        self.props = {} if self.props is None else self.props


def _at(raw: Any) -> int:
    return int(raw["create_at"])


# --- the reading window's floor: `floored` and `roots_back` ------------------------------

def test_the_floor_keeps_a_thread_root_below_it_and_the_newest_card_of_each_author() -> None:
    """`floored` (#1862, ADR-047): the posts from the floor on; below it only what they need —
    the root of a reply inside the window (a thread read before), and per author the newest post
    that carries their card (a HELLO: the roster's role and skills). Never anything else."""
    floor = 1_000_000 + 5_000
    old_root = Post(_id(1), 999_000, root_id="")
    reply = Post(_id(2), floor, root_id=_id(1))                    # its root is below the floor
    own_thread = Post(_id(3), floor + 10, root_id=None)            # a root of its own: kept
    hello_new = Post(_id(4), 999_500, user_id="bob", kind="HELLO")
    hello_old = Post(_id(5), 998_000, user_id="bob", kind="HELLO")  # an older card: out
    carded = Post(_id(6), 999_900, user_id="carol", props={"agent_card": {"name": "carol"}})
    plain_below = Post(_id(7), 999_000, user_id="dave")             # no thread, no card: out
    got = history_cache.floored(
        [old_root, reply, own_thread, hello_new, hello_old, carded, plain_below], floor)
    assert [p.id for p in got] == [_id(1), _id(2), _id(3), _id(4), _id(6)]
    assert [p.id for p in history_cache.floored([old_root, plain_below], None)] == [_id(1), _id(7)]


def test_a_root_below_the_window_is_read_back_or_counted_missing() -> None:
    """`roots_back` (#1862): the replies whose root is not among the posts get their thread read,
    newest reply first, and the answer says how many roots stay missing — a failed read, a thread
    that does not hold the root, a root past `ROOTS_MAX`, and every root after the deadline.
    Nothing counts twice, and the posts come back by time."""
    replies = [Post(_id(10), 2000, root_id=_id(90)), Post(_id(11), 3000, root_id=_id(91)),
               Post(_id(12), 4000, root_id=_id(92)), Post(_id(13), 5000, root_id=_id(92))]

    class Thread:
        """A thread as the port reads it: its posts, and whether it holds the root."""

        def __init__(self, posts: list[Any]) -> None:
            self.posts = posts

        def has_root(self) -> bool:
            return bool(self.posts)

    class Threads:
        def __init__(self, fail: set[str] | None = None, empty: set[str] | None = None) -> None:
            self.asked: list[str] = []
            self.fail = fail or set()
            self.empty = empty or set()

        async def thread(self, root: str) -> Any:
            self.asked.append(root)
            if root in self.fail:
                raise TimeoutError("the bridge did not answer")
            if root in self.empty:
                return Thread([])
            return Thread([Post(root, 900)])

    client = Threads(fail={_id(90)}, empty={_id(91)})
    got, missing = asyncio.run(history_cache.roots_back(client, replies, 0))
    assert client.asked == [_id(92), _id(91), _id(90)]       # newest reply's root first, distinct
    assert [r.id for r in got] == [_id(92), _id(10), _id(11), _id(12), _id(13)]   # 92 only: 90 failed, 91 has no root
    assert missing == 2                                       # the failed one and the empty one

    class Stuck(Threads):
        async def thread(self, root: str) -> Any:
            self.asked.append(root)
            return Thread([])

    stuck = Stuck()
    _got, missing = asyncio.run(
        history_cache.roots_back(stuck, replies, 0, deadline=time.monotonic() - 1))
    assert stuck.asked == [] and missing == 3                 # out of time: none read, all missing
    many = [Post(_id(i), 2000 + i, root_id=_id(500 + i)) for i in range(history_cache.ROOTS_MAX + 3)]
    never = Stuck()
    _got, missing = asyncio.run(history_cache.roots_back(never, many, 0))
    assert len(never.asked) == history_cache.ROOTS_MAX
    assert missing == len(many)                               # past the cap they stay missing


def test_roots_back_takes_no_reply_older_than_since_ms() -> None:
    """`roots_back` (#1862): a thread read back for a root below the floor contributes only its
    posts from `since_ms` on — the window's bound — never an older reply, though the thread
    holds it."""
    since = 5_000
    reply_new = Post(_id(10), 6_000, root_id=_id(90))
    reply_old = Post(_id(11), 4_000, root_id=_id(90))       # in the thread, older than since_ms

    class Thread:
        def __init__(self, posts: list[Any]) -> None:
            self.posts = posts

        def has_root(self) -> bool:
            return bool(self.posts)

    class Threads:
        async def thread(self, root: str) -> Any:
            return Thread([Post(root, 5_500), reply_new, reply_old])

    got, missing = asyncio.run(history_cache.roots_back(Threads(), [reply_new], since))
    assert [p.id for p in got] == [_id(90), _id(10)]         # the root and the new reply, by time
    assert _id(11) not in {p.id for p in got}                 # the older reply is not taken
    assert missing == 0                                       # the root was read and is from since on


# --- the page walk: `_pages` and `_step` --------------------------------------------------

def _channel(n: int, size: int = 2) -> Any:
    """A newest-first read of `n` posts in pages of `size`, counting the requests."""
    raws = [_raw(i) for i in range(n)]
    asked: list[str] = []

    async def read(before: str, timeout: float | None = None) -> tuple[dict[str, Any] | None, list[Any]]:
        asked.append(before)
        newest = sorted(raws, key=lambda r: -r["create_at"])
        at = 0 if not before else next(i for i, r in enumerate(newest) if r["id"] == before) + 1
        page = newest[at:at + size]
        more = at + size < len(newest)
        return ({"more": True, "before": page[-1]["id"]} if more else {}), page

    read.asked = asked  # type: ignore[attr-defined]
    return read


def test_the_page_cap_stops_before_the_request_it_would_have_made() -> None:
    """`_pages` (#1862): at the page budget the walk stops as `cap`, naming the cursor of the page
    that was not read — no request is made for it — and everything read stands."""
    read = _channel(10)
    got = asyncio.run(history_cache._pages(read, "", 2, set(), set()))
    assert len(read.asked) == 2 and got.used == 2
    assert (got.ended, got.span) == (CAP, 2)
    assert got.cursor == _id(6) and got.raws[-1]["id"] == _id(6)   # the page that was not read
    assert [r["id"] for r in got.raws] == [_id(9), _id(8), _id(7), _id(6)]


def test_a_page_below_the_reading_window_ends_at_the_cap_with_the_cursor_a_deeper_call_goes_on_from() -> None:
    """`_pages` (#1862, ADR-047): a page that reaches below the floor ends the walk as `cap` at
    the cursor of the next page — a deeper call reads on from there — and that page is not
    announced to `on_page`, whose caller would walk into the reading window's cut."""
    pages: list[str] = []

    def on_page(_got: Any, nxt: str) -> None:
        pages.append(nxt)

    read = _channel(10)
    floor = _at(_raw(5)) + 1                                   # the third page reaches below it
    got = asyncio.run(history_cache._pages(read, "", 25, set(), set(), on_page=on_page,
                                           floor=lambda page: any(_at(r) < floor for r in page)))
    assert got.ended == CAP and got.cursor == _id(4)             # the page below the window's start
    assert pages == [_id(8), _id(6)] and len(read.asked) == 3    # announced up to the page reached


def test_a_walk_out_of_time_or_cancelled_keeps_what_it_read_and_says_why() -> None:
    """`_pages` (#1862): the deadline ends the walk as an error of TIME without a request, a
    cancellation carries the pages read so far out to the caller, and a failed request keeps
    them too, with the bridge's own reason."""
    late = _channel(10)
    got = asyncio.run(history_cache._pages(late, "", 25, set(), set(),
                                           deadline=time.monotonic() - 1))
    assert (got.ended, got.reason) == (ERROR, TIME) and late.asked == [] and got.raws == []

    def read(before: str, timeout: float | None = None) -> Any:
        read.calls += 1                                          # type: ignore[attr-defined]
        if read.calls > 1:                                       # type: ignore[attr-defined]
            raise asyncio.CancelledError
        return _one_page(before)

    read.calls = 0                                               # type: ignore[attr-defined]
    with pytest.raises(_Cancelled) as cancelled:
        asyncio.run(history_cache._pages(read, "", 25, set(), set()))
    assert [r["id"] for r in cancelled.value.got.raws] == [_id(9), _id(8)]

    def failing(before: str, timeout: float | None = None) -> Any:
        failing.calls += 1                                       # type: ignore[attr-defined]
        if failing.calls > 1:                                    # type: ignore[attr-defined]
            raise TimeoutError("the bridge did not answer within 35 s")
        return _one_page(before)

    failing.calls = 0                                            # type: ignore[attr-defined]
    got = asyncio.run(history_cache._pages(failing, "", 25, set(), set()))
    assert (got.ended, got.reason) == (ERROR, "the bridge did not answer within 35 s")
    assert [r["id"] for r in got.raws] == [_id(9), _id(8)] and got.used == 1   # the failed one not counted


def _one_page(before: str) -> Any:
    """Two posts of the newest page, the cursor below them."""

    async def answer() -> tuple[dict[str, Any] | None, list[Any]]:
        return {"more": True, "before": _id(7)}, [_raw(9), _raw(8)]

    return answer()


def test_the_bridge_saying_more_with_no_cursor_is_an_error_not_a_silent_end() -> None:
    """`_step`: a page that says `more` but names no cursor, or the cursor it was asked for, ends
    the walk as an error — never as a quiet end at the cap, which would say the window is read —
    and the cursor of that error is the page that was asked for."""
    out = history_cache._Pages([])
    assert history_cache._step(out, {"more": True}, [_raw(1)], _id(9), set(), set()) is None
    assert (out.ended, out.reason, out.cursor) == (ERROR, "the bridge said more but named no cursor", _id(9))
    for bad in ({"more": True, "before": _id(9)}, {"more": True, "before": 7}):
        out = history_cache._Pages([])
        assert history_cache._step(out, bad, [_raw(1)], _id(9), set(), set()) is None
        assert (out.ended, out.cursor) == (ERROR, _id(9))
    out = history_cache._Pages([])
    assert history_cache._step(out, {"more": False}, [_raw(1)], "", set(), set()) is None
    assert (out.ended, out.raws) == (history_cache.DONE, [_raw(1)])   # the window's end, no error


def test_a_later_page_saying_more_with_no_cursor_ends_the_walk_on_the_page_it_asked_for() -> None:
    """`_pages`, `_step`: a page saying `more` but naming no cursor the walk could go on from ends
    the walk as an error with what was read before it kept; its cursor is the page that was asked
    for, so a range kept of it is one a later call can go on from. That page is asked once — the
    step that ends the walk ends it, never the same page again and again within it."""
    asked: list[str] = []

    async def read(before: str, timeout: float | None = None) -> Any:
        asked.append(before)
        if not before:
            return {"more": True, "before": _id(7)}, [_raw(9), _raw(8)]
        return {"more": True}, [_raw(6), _raw(5)]

    got = asyncio.run(history_cache._pages(read, "", 25, set(), set()))
    assert (got.ended, got.reason) == (ERROR, "the bridge said more but named no cursor")
    assert [r["id"] for r in got.raws] == [_id(9), _id(8), _id(6), _id(5)]   # what was read stands
    assert got.cursor == _id(7)                                # the page that was asked for
    assert (asked, got.used) == (["", _id(7)], 2)              # asked once, not over again


def test_no_page_on_the_first_read_is_an_error_not_a_quiet_empty() -> None:
    """`_step`: a read that answers no page at all — None where the page's result should be —
    ends the walk as an error with a reason of its own, never as a quiet `done`, which would say
    the window was read; on the first page there is nothing read yet to keep."""

    async def read(before: str, timeout: float | None = None) -> Any:
        return None, []

    got = asyncio.run(history_cache._pages(read, "", 25, set(), set()))
    assert (got.ended, got.reason) == (ERROR, "the bridge said no page")
    assert got.raws == [] and got.cursor == ""


def test_no_page_on_a_later_read_keeps_the_pages_read_and_goes_on_from_the_page_asked_for() -> None:
    """`_step`: a later read that answers no page ends the walk as an error with a reason of its
    own; the pages read before it stay, and the cursor is the page that was asked for, so the
    next call goes on there."""
    asked: list[str] = []

    async def read(before: str, timeout: float | None = None) -> Any:
        asked.append(before)
        if len(asked) > 1:
            return None, []
        return {"more": True, "before": _id(7)}, [_raw(9), _raw(8)]

    got = asyncio.run(history_cache._pages(read, "", 25, set(), set()))
    assert (got.ended, got.reason) == (ERROR, "the bridge said no page")
    assert [r["id"] for r in got.raws] == [_id(9), _id(8)]     # the pages read before stay
    assert got.cursor == _id(7)                                # the page that was asked for
    assert asked == ["", _id(7)]


def test_a_last_page_below_the_floor_ends_the_walk_as_done_not_cap() -> None:
    """`_pages` (#1862, ADR-047): the floor cuts a walk that would go on — a page that reaches
    below it ends the walk at the cap with the next cursor. The LAST page lies below the floor
    too, but there is nothing to go on to: the window's end was reached, and the walk ends as
    `done`, not `cap`."""
    read = _channel(4, 2)                                     # pages [3,2], [1,0]; the last holds no more
    floor = _at(_raw(1)) + 1                                  # only the last page lies below it
    got = asyncio.run(history_cache._pages(read, "", 25, set(), set(),
                                           floor=lambda page: any(_at(r) < floor for r in page)))
    assert got.ended == DONE and [r["id"] for r in got.raws] == [_id(3), _id(2), _id(1), _id(0)]


# --- the live marks: `_refresh` -----------------------------------------------------------

def test_a_touched_post_left_unread_by_the_deadline_stays_owed_and_a_gone_one_reads_the_range_anew() -> None:
    """`_refresh` (#1862): past the deadline the threads left are unread and their marks stay owed
    for the next call; a marked post missing from its own thread (deleted, or past the thread's
    limit) reads the whole range anew — `None`, never a range short of a post."""
    raws = [_raw(1), _raw(2)]
    asked: list[str] = []

    async def read_thread(pid: str, timeout: float | None = None) -> Any:
        asked.append(pid)
        return {}, [dict(r) for r in raws if r["id"] == pid]

    out, unread = asyncio.run(history_cache._refresh(raws, {_id(1), _id(2)}, read_thread,
                                                    deadline=time.monotonic() - 1))
    assert asked == [] and unread == {_id(1), _id(2)}          # nothing read, both owed
    assert out == raws

    gone, marks = asyncio.run(history_cache._refresh([_raw(1), _raw(3)], {_id(3)}, read_thread))
    assert (gone, marks) == (None, set())


def test_a_marked_posts_thread_is_read_with_the_time_left_as_its_timeout() -> None:
    """`_refresh`, `_thread_fresh` (#1862): with a deadline, a marked post's thread is read with
    `timeout` set to the time left — never without it, which could read past the deadline."""
    raws = [_raw(1)]
    asked: list[dict[str, Any]] = []

    async def read_thread(pid: str, **kw: Any) -> Any:
        asked.append(kw)
        return {}, [dict(r) for r in raws if r["id"] == pid]

    out, unread = asyncio.run(history_cache._refresh(raws, {_id(1)}, read_thread,
                                                     deadline=time.monotonic() + 30))
    assert unread == set() and out == raws
    assert len(asked) == 1 and set(asked[0]) == {"timeout"}   # read with the time left…
    assert 0 < asked[0]["timeout"] <= 30                      # …never past the deadline


# --- the pages below a range that ended early: `_below` ----------------------------------

def test_a_range_that_can_read_no_further_ends_at_the_cap_and_stops_saying_partial() -> None:
    """`_below` (#1862): with no budget left, no cursor to go on from, the size bound or the
    reading window's floor reached, nothing more is read below — and an earlier error no longer
    stands for what is missing, so the range says `cap` and not `partial`."""
    known = Known([_raw(2), _raw(1)], ERROR, TIME, _id(1), 0.0, 0, 1, time_of=_at)

    def commit(_k: Known) -> None:
        raise AssertionError("nothing is read: no commit")

    for budget, floor in ((0, None), (25, _at(_raw(1)) + 1)):
        got = asyncio.run(history_cache._below(_channel(4), known, 0, budget, commit,
                                              floor=floor))
        assert (got.ended, got.reason) == (CAP, "") and got.raws == known.raws
    done = Known([_raw(1)], DONE, "", "", 0.0, 0, 1, time_of=_at)
    assert asyncio.run(history_cache._below(_channel(4), done, 0, 25, commit)) is done


# --- the line an answer carries for a read that stopped early -----------------------------

def test_every_early_stop_says_so_in_the_line_the_tool_answer_carries() -> None:
    """`Reach.note` and `Reach.cards_note` (#1862): an error is `partial` with the text of its
    reason — the answer built too late, the newest page never read, the bridge's own failure —
    and a read that stopped at the reading window's floor is `window`, the roster's line saying
    an older HELLO leaves a role and its skills empty."""
    late = history_cache.late()
    assert (late.ended, late.newest_failed) == (ERROR, True)
    assert late.note() == {"kind": "partial", "text": history_cache._LATE_TEXT}

    newest_failed = Reach(0, ERROR, TIME, newest_failed=True)
    assert newest_failed.note() == {"kind": "partial", "text": history_cache._TIME_NEWEST}
    assert newest_failed.note()["text"] != Reach(0, ERROR, TIME).note()["text"]

    failed = Reach(1_700_000_000_000, ERROR, "the bridge said 500")
    assert failed.note()["text"].startswith("the bridge's history read failed (the bridge said 500)")
    assert "reach back to 2023-11-14 22:13 UTC only" in failed.note()["text"]

    floor = 1_700_000_000_000
    whole = Reach(floor, DONE, floor_ms=floor)
    assert whole.note() == {"kind": "window", "text": "read the whole 14-day window"}
    assert whole.cards_note() is None                          # the whole window: every card read
    cut = Reach(floor - 1, DONE, floor_ms=floor)
    assert cut.note()["kind"] == "window"
    assert cut.note()["text"].startswith("read the last ")
    assert "open tasks and asks quiet for longer are not listed" in cut.note()["text"]
    assert cut.cards_note() is None                            # the whole window: every card read
    assert Reach(floor + 1, CAP, floor_ms=floor).cards_note() is None   # above the floor: cards read
    at_floor = Reach(floor, CAP, floor_ms=floor)
    assert at_floor.note() == {"kind": "window", "text": "read the whole 14-day window"}
    assert at_floor.cards_note() is not None
    assert "role and skills are empty where an agent's HELLO is older than" in at_floor.cards_note()["text"]
    cap = Reach(1_700_000_000_000, CAP)
    assert cap.note()["kind"] == "read_back_to" and cap.cards_note() is None


# --- the walk over a range kept from before: `walk` and `_gap_answer` --------------------

def test_a_later_page_answering_no_page_over_a_kept_range_leaves_its_posts_in_the_answer() -> None:
    """`walk`, `_gap_answer` (#1862): a fresh page saying `more` and then a later read answering
    no page at all, over a range the cache kept from before — the older posts stay in the answer
    and it says partial; the walk neither ends as `done` nor keeps the fresh pages alone, which
    would drop the posts below them, a gap possibly lying between."""
    old = Known([_raw(2), _raw(1)], ERROR, TIME, _id(1), 0.0, 0, 1, time_of=_at)
    kept: list[Known] = []
    asked: list[str] = []

    async def read(before: str, timeout: float | None = None) -> Any:
        asked.append(before)
        if not before:
            return {"more": True, "before": _id(6)}, [_raw(9), _raw(8)]
        return None, []

    def commit(known: Known, _applied: Any) -> None:
        kept.append(known)

    got = asyncio.run(history_cache.walk(read, old, 0, 25, commit=commit, time_of=_at))
    assert asked == ["", _id(6)]                               # the page that answered no page: once
    assert (got.ended, got.reason) == (ERROR, "the bridge said no page")
    assert [r["id"] for r in got.raws] == [_id(9), _id(8), _id(2), _id(1)]   # the older posts stay
    assert got.reach(0).partial                                # and the answer says it is not whole
    assert not kept                                            # never kept: a gap may lie between


def test_a_page_saying_more_with_no_cursor_below_a_kept_range_leaves_the_cursor_a_call_goes_on_from() -> None:
    """`walk`, `_below` (#1862): a walk that goes on below a range kept from before and meets a
    page saying `more` but naming no cursor ends as an error with the pages read kept — and its
    cursor is the page just asked for, never none: a range whose cursor is '' is one `_below_done`
    calls done, so nothing below it would ever be read again."""
    old = Known([_raw(4), _raw(3)], ERROR, TIME, _id(3), 0.0, 0, 1, time_of=_at)
    kept: list[Known] = []
    asked: list[str] = []

    async def read(before: str, timeout: float | None = None) -> Any:
        asked.append(before)
        if not before:
            return {"more": True, "before": _id(4)}, [_raw(9), _raw(4)]
        return {"more": True}, [_raw(2), _raw(1)]

    def commit(known: Known, _applied: Any) -> None:
        kept.append(known)

    got = asyncio.run(history_cache.walk(read, old, 0, 25, commit=commit, time_of=_at))
    assert asked == ["", _id(3)]                               # the fresh page, then the range's cursor
    assert (got.ended, got.reason) == (ERROR, "the bridge said more but named no cursor")
    assert [r["id"] for r in got.raws] == [_id(9), _id(4), _id(3), _id(2), _id(1)]
    assert got.cursor == _id(3)                                # the page just asked for
    assert not history_cache._below_done(got, 0)               # a call can go on below the range
    assert kept and kept[-1].cursor == _id(3)                  # and the range kept says where


def test_a_cap_reached_before_the_fresh_pages_meet_the_range_keeps_the_fresh_pages() -> None:
    """`walk`, `_gap_answer` (#1861): the page cap reached before the fresh pages meet the kept
    range is no gap answer — the fresh pages are contiguous from the newest, so they are the
    range kept and the answer, at the cap with the cursor of the page not read; the gap answer
    (both, partial, never kept) is for an error ended walk only."""
    old = Known([_raw(2), _raw(1)], ERROR, TIME, _id(1), 0.0, 0, 1, time_of=_at)
    kept: list[Known] = []

    def commit(known: Known, _applied: Any) -> None:
        kept.append(known)

    got = asyncio.run(history_cache.walk(_channel(10, 2), old, 0, 2, commit=commit, time_of=_at))
    assert (got.ended, got.cursor) == (CAP, _id(6))           # the page the budget did not read
    assert [r["id"] for r in got.raws] == [_id(9), _id(8), _id(7), _id(6)]
    assert _id(2) not in {r["id"] for r in got.raws}           # the unmet range is not in the answer
    assert kept and [r["id"] for r in kept[-1].raws] == [_id(9), _id(8), _id(7), _id(6)]


def test_the_floor_does_not_stop_the_fresh_pages_before_they_meet_the_range() -> None:
    """`walk`, `_top_pages` (#1862, ADR-047): with a kept range, the reading window's floor does
    not cut the fresh pages — they walk on until they meet the range, however far below the
    floor the pages on the way lie; the floor cuts only a cold walk and the read below."""
    old = Known([_raw(2), _raw(1)], ERROR, TIME, _id(1), 0.0, 0, 1, time_of=_at)
    asked: list[str] = []
    base = _channel(10, 2)

    async def read(before: str, timeout: float | None = None) -> Any:
        asked.append(before)
        return await base(before, timeout)

    floor = _at(_raw(5)) + 1                  # the third fresh page already lies below it
    got = asyncio.run(history_cache.walk(read, old, 0, 25, commit=lambda _k, _a: None,
                                         time_of=_at, floor=floor))
    assert asked == ["", _id(8), _id(6), _id(4)]               # on to the page that holds the range
    assert [r["id"] for r in got.raws] == [_id(i) for i in range(9, 0, -1)]
    assert (got.ended, got.cursor) == (CAP, _id(1))            # the read below stops at the floor


def test_a_walk_cancelled_above_a_kept_range_commits_nothing() -> None:
    """`walk`, `_top_pages` (#1861): a cancellation while the fresh pages are read above a kept
    range commits nothing — the range stays as it was; only a cold walk keeps the pages it read
    before the cancellation."""
    old = Known([_raw(2), _raw(1)], ERROR, TIME, _id(1), 0.0, 0, 1, time_of=_at)
    kept: list[Known] = []
    calls = 0

    def commit(known: Known, _applied: Any) -> None:
        kept.append(known)

    async def read(before: str, timeout: float | None = None) -> Any:
        nonlocal calls
        calls += 1
        if calls > 1:
            raise asyncio.CancelledError
        return {"more": True, "before": _id(8)}, [_raw(9), _raw(8)]

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(history_cache.walk(read, old, 0, 25, commit=commit, time_of=_at))
    assert kept == []                                          # the range stays as it was


# --- the cold walk's answer and what it keeps: `walk` and `_cold_answer` -----------------

def test_a_cold_range_that_ended_as_an_error_without_a_cursor_is_not_kept() -> None:
    """`walk`, `_cold_answer` (#1861): a cold walk whose first page says `more` but names no
    cursor ends as an error whose cursor is '' — the newest page was the one asked for — and
    `_below_done` calls a kept range with that cursor done, so no later call would ever read
    below it and the older posts would stay out until the range expires. Such a range is not
    kept: the answer still says partial with what it read, and the next call reads from the top
    and gets the whole window."""
    base = _channel(12, 3)                                   # 12 posts, pages of 3
    first = True
    asked: list[str] = []

    async def read(before: str, timeout: float | None = None) -> Any:
        nonlocal first
        asked.append(before)
        last, page = await base(before, timeout)
        if first:                                            # the very first answer only
            first = False
            return {"more": True}, page                      # says more, names no cursor
        return last, page

    kept: list[Known] = []

    def commit(known: Known, _applied: Any) -> None:
        kept.append(known)

    one = asyncio.run(history_cache.walk(read, None, 0, 25, commit=commit, time_of=_at))
    assert (one.ended, one.reason) == (ERROR, "the bridge said more but named no cursor")
    assert [r["id"] for r in one.raws] == [_id(11), _id(10), _id(9)]   # partial, with what it read
    assert one.reach(0).partial
    assert asked == [""] and not kept                        # nothing kept: no cursor to go on from

    asked.clear()
    two = asyncio.run(history_cache.walk(read, kept[-1] if kept else None, 0, 25,
                                        commit=commit, time_of=_at))
    assert [r["id"] for r in two.raws] == [_id(i) for i in range(11, -1, -1)]   # all 12
    assert two.ended == DONE
    assert asked == ["", _id(9), _id(6), _id(3)]             # from the top, page by page


def test_a_cold_range_that_ended_as_an_error_with_a_cursor_is_kept() -> None:
    """`_cold_answer` (#1861): a cold walk that ends as an error below its first page has a
    cursor to go on from, so the range is kept with it."""
    base = _channel(12, 3)                                   # 12 posts, pages of 3

    async def read(before: str, timeout: float | None = None) -> Any:
        return (None, []) if before else await base(before, timeout)  # no page below the first

    kept: list[Known] = []
    got = asyncio.run(history_cache.walk(read, None, 0, 25,
                                         commit=lambda known, _applied: kept.append(known), time_of=_at))
    assert (got.ended, got.cursor) == (ERROR, _id(9))
    assert kept and kept[-1] is got


# --- the shared walk: `Flights.run` ------------------------------------------------------

def test_a_walk_ended_by_another_callers_cancellation_is_no_answer() -> None:
    """`Flights.run` (#1861, #1862): a walk that a cancelled caller ended is no answer for the
    one still waiting — it never gets `None` and never an empty answer, it reads again."""
    calls: list[int] = []
    gate = asyncio.Event()
    started = asyncio.Event()

    async def start() -> Known:
        calls.append(len(calls) + 1)
        if len(calls) == 1:
            started.set()
            await gate.wait()                                  # ended from outside, not by its own read
        return Known([_raw(1)], DONE, time_of=_at)

    async def scenario() -> Any:
        flights = history_cache.Flights()
        waiter = asyncio.create_task(flights.run("home", start, deadline=time.monotonic() + 5))
        await started.wait()
        flights._by["home"].task.cancel()                       # the last other waiter went away
        return await asyncio.wait_for(waiter, 5)

    got = asyncio.run(scenario())
    assert (got.ended, [r["id"] for r in got.raws]) == (DONE, [_id(1)])
    assert len(calls) == 2                                     # the joiner walked again


def test_a_waiter_that_leaves_before_the_first_page_says_partial_never_a_quiet_empty() -> None:
    """`Flights.run` (#1862): a waiter whose deadline comes before the walk read anything gets an
    empty answer that says it — `partial`, the newest pages never read — so that nothing is open
    is never read out of a read that did not happen."""
    gate = asyncio.Event()

    async def start() -> Known:
        await gate.wait()                                      # the walk reads nothing in time
        return Known([], DONE)

    async def scenario() -> Any:
        return await history_cache.Flights().run("home", start, deadline=time.monotonic() + 0.05)

    got = asyncio.run(scenario())
    assert got.raws == []
    assert (got.ended, got.reason) == (ERROR, TIME)
    note = got.reach(0)
    assert note.partial and note.newest_failed
    assert note.note() == {"kind": "partial", "text": history_cache._TIME_NEWEST}
