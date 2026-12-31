"""The known range of a channel's task window (RT-6.14 step 3, RT-6.42 step 11, #1861).

`NatsPort.posts_after` reads a channel's 14-day window from the bridge newest first, one
Mattermost page per request (#457). This module keeps, per channel, the bridge's raw answers
of the contiguous range from the newest post down to where the last walk ended (done, the page
cap, an error), for HISTORY_CACHE_SEC: never a mapped post and never a verdict, so the port maps
and judges every raw again at each call. The next call reads the newest page fresh, walks back
only until a page holds a post of the known range, and goes on below the range where the last
walk ended early (an error, or the cap below the size bound). One walk per channel runs at a
time; callers that come meanwhile share it (`Flights`). A caller with a deadline (#1862: the
coordinator's READ_BUDGET_SEC) stops its own walk there, ending it as an error of TIME, and leaves
a walk it joined there, answering with what that walk read so far; the walk goes on for the
others. Each page joins the range as soon as it is read, where it connects without a gap.

The coordinator reads a window by role (#1862, ADR-047): a lower limit, `floor`, on this host only.
The bridge request keeps the 14-day `since`; a walk stops once a page reaches below the floor (ended
as `cap`, as at the page cap), a deeper call reads on below it, and the answer holds the posts from
the floor on with what the range holds of their threads and the authors' cards (`floored`), and a
few roots read back (`roots_back`). A caller with a lower floor (the stall check has none) never
takes the answer of a walk cut at another caller's floor.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from . import a2a
from .ids import _ID

log = logging.getLogger(__name__)

HISTORY_CACHE_SEC = 600.0  # how long a known range is used, counted from the walk that read its oldest part
PAGE_POSTS = 200  # the posts of one full Mattermost page on the bridge (nats_port.HISTORY_LIMIT)
CACHE_POSTS = 25 * PAGE_POSTS  # the raw posts one channel's range keeps at most (today's page cap times a page)
CACHE_CHANNELS = 32  # the channels with a range at most, the least recently walked dropped first
DIRTY_MAX = 10  # live-touched posts one call reads again by their threads; more drop the range
DONE, CAP, ERROR = "done", "cap", "error"
WINDOW = "window"  # a note's kind: the coordinator's reading window, no cut (#1862, ADR-047)
ROOTS_MAX = 10  # threads one windowed read fetches for replies whose root lies below its floor (#1862)
TIME = "time"  # an error's reason: the caller's deadline came before the read was through (#1862)
READ_BUDGET_SEC = 40.0  # the time a coordinator answer may take, all of it (#1862), as list_recent's
WALK_SHARE = 0.75  # the share of it the walk may spend: the rest builds the answer (names, trust, asks)
LATE = "late"  # an error's reason: the read was through, the answer built from it was not (#1862)
FORWARD = "forward"  # an error's reason: an older bridge's oldest-first walk stopped with posts left (#1862)
OLD_BRIDGE = "old_bridge"  # an error's reason: an older bridge's forward walk failed or ran out of time (#1862)
WALK_MAX_SEC = 120.0  # the bound of a walk whose caller has no deadline (the stall check, ASSIGNMENTS, #1862)
RANGE_MAX_SEC = 1800.0  # a range is renewed by older pages only this long after its first read (#1862)
_clock = time.monotonic  # the walks' clock (a test sets it)
_SLACK = 0.05  # a timer may fire this early: a request that failed this close to the deadline ran out of time

Raw = Mapping[str, Any]
_NONE: Mapping[str, int] = MappingProxyType({})
# A page or thread read: called with `timeout` (the seconds left) only when the walk has a deadline.
ReadPage = Callable[..., Awaitable[tuple[Mapping[str, Any] | None, list[Any]]]]
ReadThread = Callable[..., Awaitable[tuple[Mapping[str, Any] | None, list[Any]]]]


async def posts_with_reach(client: Any, since_ms: int, channel_id: str | None = None,
                           deadline: float | None = None,
                           floor_ms: int | None = None) -> tuple[list[Any], Reach | None]:
    """A chat's task window read (`posts_after`) with how far this very read reached (#1861): the
    port's `posts_after_reach` where it has one, else no reach (a whole read as far as is known).
    `deadline` (monotonic, #1862) is passed on only when given: the stall check and the inbox read
    without one. `floor_ms` (#1862, ADR-047), the coordinator's alone: the read stops below it, the
    answer is `floored` with its missing roots read back (`roots_back`), and the reach names the
    window; a chat that keeps no reach reads its window whole, as before."""
    read = getattr(client, "posts_after_reach", None)
    if read is not None:
        kw: dict[str, Any] = {"channel_id": channel_id} if channel_id else {}
        if deadline is not None:
            kw["deadline"] = deadline
        if floor_ms is not None:
            kw["floor_ms"] = floor_ms
        posts, reach = await read(since_ms, **kw)
        if floor_ms is not None:
            return await _windowed(client, list(posts), reach, since_ms, floor_ms, deadline)
        return list(posts), reach
    posts = await (client.posts_after(since_ms, channel_id=channel_id) if channel_id
                   else client.posts_after(since_ms))
    return list(posts), None


async def _windowed(client: Any, posts: list[Any], reach: Reach | None, since_ms: int, floor_ms: int,
                    deadline: float | None) -> tuple[list[Any], Reach | None]:
    """A windowed read's answer (#1862): `floored`, its missing roots read back, the reach with the
    floor and how many roots are still missing."""
    got, missing = await roots_back(client, floored(posts, floor_ms), since_ms, deadline)
    return got, (dataclasses.replace(reach, floor_ms=floor_ms, roots_missing=missing) if reach is not None else None)


def floored(posts: Sequence[Any], floor_ms: int | None) -> list[Any]:
    """The posts from `floor_ms` on (#1862, ADR-047), with what the read holds below it of their
    threads (a root read before, the stall check's whole window) and each author's newest card (a
    HELLO: the roster's role and skills); nothing is read for them. None: all."""
    if floor_ms is None:
        return list(posts)
    live = _live_roots(posts, floor_ms)
    cards = _newest_cards(posts, floor_ms)
    keep = {p.id for p in cards.values()}
    return [p for p in posts if p.create_at >= floor_ms or (p.root_id or p.id) in live or p.id in keep]


def _live_roots(posts: Sequence[Any], floor_ms: int) -> set[str]:
    """The threads the window holds: a post from the floor on keeps its root below it."""
    return {p.root_id or p.id for p in posts if p.create_at >= floor_ms}


def _newest_cards(posts: Sequence[Any], floor_ms: int) -> dict[str, Any]:
    """Each author's newest card below the floor (a HELLO: the roster's role and skills); the
    read holds them, nothing is read for them."""
    cards: dict[str, Any] = {}
    for p in posts:
        if p.create_at < floor_ms and _card(p) and p.create_at >= getattr(cards.get(p.user_id), "create_at", -1):
            cards[p.user_id] = p
    return cards


def _card(p: Any) -> bool:
    """Whether `p` carries its author's card (a2a.card_of: the props' card, or a HELLO's text)."""
    return p.kind == "HELLO" or a2a.card_of(p) is not None


async def roots_back(client: Any, posts: Sequence[Any], since_ms: int,
                     deadline: float | None = None) -> tuple[list[Any], int]:
    """The replies of `posts` whose root is not among them (below the floor and not held): their
    threads read (`client.thread`), newest reply first, at most ROOTS_MAX and within `deadline`
    (#1862); with how many roots are still missing (a failed read, past the limit or the deadline,
    or a root older than the 14-day window, which no read of the window holds)."""
    have = {p.id for p in posts}
    want = _missing_roots(posts, have)
    out = list(posts)
    for root in want[:ROOTS_MAX]:
        if _out_of_time(deadline):
            break
        await _take_root_replies(client, root, deadline, since_ms, have, out)
    if len(out) > len(posts):
        out.sort(key=lambda p: p.create_at)
    return out, sum(1 for r in want if r not in have)


def _missing_roots(posts: Sequence[Any], have: set[Any]) -> list[Any]:
    """The root ids of `posts` not among them, newest post first, each id once."""
    return list(dict.fromkeys(p.root_id for p in sorted(posts, key=lambda p: p.create_at, reverse=True)
                              if p.root_id and p.root_id not in have))


async def _take_root_replies(client: Any, root: Any, deadline: float | None, since_ms: int,
                             have: set[Any], out: list[Any]) -> None:
    """The replies of `root`'s thread that are new and not older than `since_ms`, added to `out`."""
    for p in await _thread_of(client, root, deadline):
        if p.id not in have and p.create_at >= since_ms:
            have.add(p.id)
            out.append(p)


async def _thread_of(client: Any, root: str, deadline: float | None) -> Sequence[Any]:
    """The posts of `root`'s thread, read within `deadline`; none where the read fails or lacks the root."""
    try:
        async with asyncio.timeout(_left(deadline)):
            got = await client.thread(root)
    except Exception as exc:  # noqa: BLE001 — counted as missing
        log.info("history: a root below the window was not read (%s)", _why(exc))
        return ()
    return got.posts if got.has_root() else ()


class NoNewest(Exception):
    """The bridge is older and refuses the newest read: the caller walks forward instead."""


@dataclasses.dataclass(frozen=True)
class Reach:
    """How far back a window read reaches and why it ended: `done` (the whole window), `cap`
    (the page cap or the size bound: the normal case of a busy home) or `error` (a failed or
    timed-out request: partial, `reason` says why)."""

    back_to_ms: int
    ended: str
    reason: str = ""
    newest_failed: bool = False  # not even the newest page was read: nothing is known to be current
    floor_ms: int | None = None  # the coordinator's reading window (#1862, ADR-047): the answer starts here
    roots_missing: int = 0  # replies in the window whose root was not read (`roots_back`)

    @property
    def partial(self) -> bool:
        return self.ended == ERROR

    def note(self) -> dict[str, str] | None:
        """The line a tool answer carries for it: `partial` on an error, `window` for a read that
        covers its reading window (#1862: no cut), `read_back_to` at the cap."""
        when = _utc(self.back_to_ms)
        if self.ended == ERROR:
            return {"kind": "partial", "text": self._partial(when)}
        if self.floor_ms is not None and (self.ended == DONE or self.back_to_ms <= self.floor_ms):
            return {"kind": WINDOW, "text": _window_text(self.floor_ms, self.floor_ms <= self.back_to_ms)}
        if self.ended == CAP:
            return {"kind": "read_back_to", "text": f"people's posts read back to {when}; "
                    "older ones of the 14-day window are left out"}
        return None


    def cards_note(self) -> dict[str, str] | None:
        """The roster's `window` line (#1862, ADR-047), where the read stopped at the reading window's
        floor: an agent whose HELLO is older and not held has an empty role and skills; else None."""
        if self.floor_ms is None or self.ended != CAP or self.back_to_ms > self.floor_ms:
            return None
        span, older = _span(self.floor_ms)
        return {"kind": WINDOW, "text": f"role and skills are empty where an agent's HELLO is older than {span}{older}"}

    def _partial(self, when: str) -> str:
        """The text of a partial read's note, by its reason."""
        if self.reason == LATE:
            return _LATE_TEXT
        if self.reason == FORWARD:
            return _FORWARD_TEXT
        if self.reason == OLD_BRIDGE:
            return _OLD_BRIDGE_TEXT
        if self.reason == TIME:
            return _TIME_NEWEST if self.newest_failed else (
                f"the read ran out of time: people's posts reach back to {when} only; ask again")
        return f"the bridge's history read failed ({self.reason}): people's posts reach back to {when} only; ask again"


def _utc(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ms / 1000))


def _window_text(floor_ms: int, whole: bool) -> str:
    """The `window` note (#1862): the span read, that what is quiet for longer is not listed, and
    the next `days` that reads further back."""
    if whole:
        return "read the whole 14-day window"
    span, older = _span(floor_ms)
    return (f"read the last {span} (back to {_utc(floor_ms)}); open tasks and asks quiet for longer "
            f"are not listed{older}")


def _span(floor_ms: int) -> tuple[str, str]:
    """A reading window's span from now back to `floor_ms` (#1862), and "; older: days=n" with the
    next `days` that reads further ("" where none does)."""
    hours = max(1, round((time.time() * 1000 - floor_ms) / 3_600_000))
    span = f"{hours} h" if hours < 24 else "1 day" if hours < 48 else f"{round(hours / 24)} days"
    nxt = next((d for d in (1, 3, 7, 14) if d * 24 > hours), None)
    return span, f"; older: days={nxt}" if nxt else ""


def late() -> Reach:
    """The reach of an answer whose building ran past READ_BUDGET_SEC after the read (#1862)."""
    return Reach(int(time.time() * 1000), ERROR, LATE, newest_failed=True)


_FORWARD_TEXT = ("an older bridge reads the window oldest first and stopped at its page cap: the newest "
                 "people's posts may be missing; ask again after the bridge is updated")
_OLD_BRIDGE_TEXT = ("the bridge is older than 0.107.0 and reads forward: this answer is not complete; "
                    "update the bridge")
_LATE_TEXT = ("the answer ran out of time after the read: it is not complete and may be empty for that "
              "alone, never a sign that nothing is open; ask again")
_TIME_NEWEST = ("the read ran out of time before even the newest posts were read: this answer is not "
                "complete and may be empty for that alone, never a sign that nothing is open; ask again")


@dataclasses.dataclass
class Known:
    """A channel's contiguous range: raws newest first, how its walk ended, the cursor below it
    (a Mattermost post id; '' for none) and when its oldest part was read (monotonic)."""

    raws: list[Raw]
    ended: str
    reason: str = ""
    cursor: str = ""
    at: float = 0.0
    since: int = 0  # never compared: every caller asks for the same 14-day window (the bridge's bound);
    # a caller with an earlier `since` would be told `done` with older posts missing
    span: int = 0  # the pages that added raws to the range: below it only while fewer than the cap
    # An answer (never a kept range) whose newest pages failed before they met the range: what is
    # contiguous from now reaches back to this time only, though the older range is served too.
    reach_ms: int | None = None
    # New posts the fresh pages added on top of the range over the calls since (#1862): they count
    # as full pages (`pages_held`), never one page per call that brought one.
    top_posts: int = 0
    first: float = 0.0  # when the range's newest part was first read cold (monotonic): RANGE_MAX_SEC counts from it
    # a raw's time, as the port (the adapter, which alone reads a post's fields) gives it
    time_of: Callable[[Raw], int] = dataclasses.field(default=lambda _r: 0, repr=False, compare=False)

    @property
    def pages_held(self) -> int:
        """The pages the range spans for the page cap: those read below, and the new posts on top
        in full pages."""
        return self.span + -(-self.top_posts // PAGE_POSTS)

    @property
    def ids(self) -> set[str]:
        return {i for r in self.raws if (i := _rid(r))}

    def low_ms(self, since: int) -> int:
        """How far back the range reaches for a window from `since`."""
        if self.ended == DONE:
            return since
        times = [self.time_of(r) for r in self.raws]
        return max(since, min(times)) if times else int(time.time() * 1000)

    def reach(self, since: int) -> Reach:
        if self.reach_ms is not None:
            return Reach(max(since, self.reach_ms), self.ended, self.reason, newest_failed=not self.span)
        return Reach(self.low_ms(since), self.ended, self.reason, newest_failed=self.ended == ERROR and not self.raws)


def _rid(raw: Any) -> str:
    pid = raw.get("id") if isinstance(raw, Mapping) else None
    return pid if isinstance(pid, str) and pid else ""


class Cache:
    """The ranges by channel (the bus token), with a generation per channel so a walk that
    began before a drop never writes its range back, and the posts touched live since."""

    def __init__(self) -> None:
        self._by: OrderedDict[str, Known] = OrderedDict()
        self._gen: dict[str, int] = {}
        self._all = 0
        # the live marks: per channel each touched post's count of changes, so a change that comes
        # after a walk's snapshot is never forgotten by that walk's commit
        self._dirty: dict[str, dict[str, int]] = {}

    def gen(self, ch: str) -> tuple[int, int]:
        return self._all, self._gen.get(ch, 0)

    def fresh(self, ch: str, now: float | None = None) -> Known | None:
        known = self._by.get(ch)
        if known is None or not known.raws:
            return None
        now = _clock() if now is None else now
        if now - known.at >= HISTORY_CACHE_SEC or (known.first and now - known.first >= RANGE_MAX_SEC):
            self._by.pop(ch, None)
            self._dirty.pop(ch, None)
            return None
        return known

    def put(self, ch: str, known: Known, gen: tuple[int, int], applied: Mapping[str, int] = _NONE) -> None:
        """Keep `known` as the range of `ch`, and forget the live marks it read fresh (`applied`, the
        snapshot the walk took): each only while its count is still the snapshot's."""
        if gen != self.gen(ch):
            return  # dropped while the walk ran: what it read is not kept
        if not known.raws:
            return  # a range with no post connects to nothing: the one there (or none) stays
        if applied and (left := self._dirty.get(ch)) is not None:
            for mm, count in applied.items():
                if left.get(mm) == count:
                    del left[mm]
            if not left:
                del self._dirty[ch]
        self._by[ch] = known
        self._by.move_to_end(ch)
        while len(self._by) > CACHE_CHANNELS:
            old, _ = self._by.popitem(last=False)
            self._dirty.pop(old, None)

    def drop(self, channels: Iterable[str] | None = None) -> None:
        """Forget the ranges of `channels`, all without: a closed home, a lost channel, a reconnect."""
        if channels is None:
            self._all += 1
            self._by.clear()
            self._dirty.clear()
            return
        for ch in channels:
            self._gen[ch] = self._gen.get(ch, 0) + 1
            self._by.pop(ch, None)
            self._dirty.pop(ch, None)

    def touched(self, ch: str, mm_id: str) -> None:
        """A person's reaction came or went live on the Mattermost post `mm_id`: the next walk
        reads that post's thread again. Kept whatever the range holds now (a walk may be running,
        and a walk that fails keeps the mark); past DIRTY_MAX the range is dropped instead, and a
        walk running now keeps nothing."""
        if not mm_id:
            return
        marks = self._dirty.setdefault(ch, {})
        marks[mm_id] = marks.get(mm_id, 0) + 1
        if len(marks) > DIRTY_MAX:
            self.drop([ch])

    def marks(self, ch: str) -> Mapping[str, int]:
        """A snapshot of the live marks of `ch`; a commit that read them fresh forgets them (`put`)."""
        return MappingProxyType(dict(self._dirty.get(ch, {})))


@dataclasses.dataclass
class _Pages:
    raws: list[Raw]
    ended: str = DONE
    reason: str = ""
    cursor: str = ""
    used: int = 0
    span: int = 0
    joined: bool = False


def _why(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text[:160]


def _left(deadline: float | None) -> float | None:
    """The seconds left before `deadline` (monotonic), None without one."""
    return None if deadline is None else deadline - _clock()


def _out_of_time(deadline: float | None) -> bool:
    return deadline is not None and _clock() >= deadline - _SLACK


OnPage = Callable[[_Pages, str], None]


def _no_page(_got: _Pages, _nxt: str) -> None:
    return None


async def _pages(read: ReadPage, before: str, budget: int, stop: set[str], seen: set[str],
                 deadline: float | None = None, on_page: OnPage = _no_page,
                 floor: Callable[[list[Any]], bool] = lambda _page: False) -> _Pages:
    """Pages from `before` back, at most `budget`, until a page holds an id of `stop` (joined),
    the window's end, an error, the cap, a page that `floor` says reaches below the reading window
    (the cap too, #1862) or `deadline` (an error of TIME, #1862: each request gets the time left).
    What it read before an error is kept; `on_page` gets the pages read so far and the next cursor
    after each page the walk goes on from."""
    out = _Pages([])
    nxt: str | None = before

    async def loop() -> _Pages:
        nonlocal before, nxt
        while nxt is not None:
            before = nxt
            if out.used >= budget:
                out.ended, out.cursor = CAP, before
                return out
            if (left := _left(deadline)) is not None and left <= 0:
                out.ended, out.reason, out.cursor = ERROR, TIME, before
                return out
            nxt, page = await _take_page(out, read, before, left, stop, seen)
            if nxt is not None and floor(page):
                out.ended, out.cursor = CAP, nxt  # below the reading window: a deeper call goes on here
                return out
            if nxt is not None:
                on_page(out, nxt)
        return out

    try:
        return await loop()
    except NoNewest:
        raise
    except asyncio.CancelledError:
        out.ended, out.reason, out.cursor = ERROR, "the read was cancelled", before
        raise _Cancelled(out) from None
    except Exception as exc:  # noqa: BLE001 — what was read stands, the rest is owed
        out.ended, out.reason, out.cursor = ERROR, TIME if _out_of_time(deadline) else _why(exc), before
        return out


async def _take_page(out: _Pages, read: ReadPage, before: str, left: float | None,
                     stop: set[str], seen: set[str]) -> tuple[str | None, list[Any]]:
    """One page read and taken into `out` (_step, with the span it added); returns the next
    cursor and the page, for the floor check."""
    last, page = await (read(before) if left is None else read(before, timeout=left))
    out.used += 1
    had = len(out.raws)
    nxt = _step(out, last, page, before, stop, seen)
    out.span += len(out.raws) > had
    return nxt, page


def _step(out: _Pages, last: Mapping[str, Any] | None, page: list[Any], before: str,
          stop: set[str], seen: set[str]) -> str | None:
    """One page taken into `out`: the next page's cursor, None where the walk ends here. No page
    at all — None where the page's result should be — and a page that says `more` while naming no
    cursor to go on from are errors, each with a reason of its own, not a quiet end that would say
    the window was read; the cursor of both is the page that was asked for, so that what is kept of
    the error is a range a later call can go on from."""
    if last is None:
        out.ended, out.reason, out.cursor = ERROR, "the bridge said no page", before
        return None
    _take_raws(out, page, seen)
    if _joined(page, stop):
        out.joined = True
        return None
    if last.get("more") is not True:
        return None
    nxt = last.get("before")
    if not isinstance(nxt, str) or not _ID.fullmatch(nxt) or nxt == before:
        out.ended, out.reason, out.cursor = ERROR, "the bridge said more but named no cursor", before
        return None
    return nxt


def _take_raws(out: _Pages, page: list[Any], seen: set[str]) -> None:
    """The page's unseen posts appended to `out` and marked seen."""
    for raw in page:
        if (pid := _rid(raw)) and pid not in seen:
            seen.add(pid)
            out.raws.append(raw)


def _joined(page: list[Any], stop: set[str]) -> bool:
    """Whether the page holds a post of `stop`: the walk reached a thread it was reading."""
    return bool(stop) and any(_rid(raw) in stop for raw in page)


class _Cancelled(Exception):
    """A walk's pages up to its cancellation, carried out so the walk keeps them."""

    def __init__(self, got: _Pages) -> None:
        super().__init__("cancelled")
        self.got = got


async def _refresh(raws: list[Raw], touched: set[str], read_thread: ReadThread,
                   deadline: float | None = None) -> tuple[list[Raw] | None, set[str]]:
    """The range with each live-touched post read again by its thread (a reaction came or went),
    and the marked posts whose thread could not be read (a failed request: the range and their
    marks stay, the next call reads them again). None when a marked post is missing from its
    thread (deleted, or past the thread's limit: not told apart): the range is read anew. Past
    `deadline` the threads left are unread, as after a failed request (#1862)."""
    by_id = {_rid(r): i for i, r in enumerate(raws)}
    out = list(raws)
    left = {pid for pid in touched if pid in by_id}
    while left:
        pid = left.pop()
        if (rest := _left(deadline)) is not None and rest <= 0:
            return out, {pid, *left}
        fresh = await _thread_fresh(read_thread, pid, rest)
        if fresh is None:
            return out, {pid, *left}
        if pid not in fresh:
            return None, set()
        _apply_fresh(out, by_id, fresh, left)
    return out, set()


def _apply_fresh(out: list[Raw], by_id: dict[str, int], fresh: dict[str, Raw],
                 left: set[str]) -> None:
    """The thread's raws into the range: each held post replaced in place, its mark forgotten."""
    for i, raw in fresh.items():
        if i in by_id:
            out[by_id[i]] = raw
            left.discard(i)


async def _thread_fresh(read_thread: ReadThread, pid: str,
                        rest: float | None) -> dict[str, Raw] | None:
    """One marked post's thread read again within the time left; None where the read fails
    (the range and its marks stay, the next call reads it again). Cancellation passes on."""
    try:
        _last, got = await (read_thread(pid) if rest is None else read_thread(pid, timeout=rest))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — the range and the marks stay, partial
        log.info("history: a touched post's thread was not read (%s): read again next time", _why(exc))
        return None
    return {i: r for r in got if (i := _rid(r))}


def _merge(top: Sequence[Raw], below: Sequence[Raw], time_of: Callable[[Raw], int]) -> list[Raw]:
    """The fresh pages, then the range below them. A raw of the range newer than the fresh
    pages' oldest millisecond that they do not show is gone (deleted meanwhile) and is left out;
    one of that very millisecond stays, since a run of one millisecond may go on below."""
    ids = {_rid(r) for r in top}
    times = [time_of(r) for r in top]
    floor = min(times) if times else None
    return [*top, *(r for r in below if _rid(r) not in ids and (floor is None or time_of(r) <= floor))]


Commit = Callable[[Known, Mapping[str, int]], None]


def _new_posts(top: _Pages, old: Known) -> int:
    """The posts the fresh pages added that the range lacked (#1862: counted, so that one new post
    per call does not count as a page each)."""
    ids = old.ids
    return sum(1 for r in top.raws if _rid(r) not in ids)


Progress = Callable[[Known], None]


def _no_progress(_k: Known) -> None:
    return None


async def walk(read: ReadPage, old: Known | None, since: int, pages: int, *,
               touched: Mapping[str, int] = _NONE,
               read_thread: ReadThread | None = None,
               commit: Commit = lambda _k, _a: None,
               time_of: Callable[[Raw], int],
               deadline: float | None = None,
               progress: Progress = _no_progress,
               floor: int | None = None) -> Known:
    """One walk (RT-6.14 step 3, #1861): the newest page fresh, back until the known range
    `old`, then below it where `old` ended early. `commit` gets the range to keep (after each page
    that connects to it without a gap, #1862, and on a cancellation, with the pages read) and the
    live marks it read fresh; a walk that keeps nothing leaves the marks for the next. `progress`
    gets, before the first page and after each, the answer if the walk ended there (an error of
    TIME), for a caller that leaves at its deadline (`Flights`). Past `deadline` (monotonic) the walk
    ends as an error of TIME. `floor` (ms, #1862, ADR-047): a cold walk, and the walk below the
    range, stop at the cap once a page reaches below it, a range already below it is not read on.
    The answer is returned. `time_of` is a raw's time, read by the port. Raises NoNewest."""
    now = _clock()
    old = old if old is not None and old.raws else None  # an empty range is no range
    progress(_unread(old, time_of))
    top = await _top_pages(read, old, since, pages, now, touched, commit, progress, time_of, deadline, floor)
    gap = _gap_answer(old, top, time_of)
    if gap is not None:
        return gap
    if old is None or not top.joined:
        return _cold_answer(top, now, since, touched, commit, time_of)
    below, unread = await _touched_again(old, top, touched, read_thread, deadline)
    if below is None:
        return await walk(read, None, since, pages, touched=touched, commit=commit, time_of=time_of,
                          deadline=deadline, progress=progress, floor=floor)
    applied = {mm: n for mm, n in touched.items() if mm not in unread}  # the unread stay owed
    known = Known(_merge(top.raws, below, time_of), old.ended, old.reason, old.cursor, old.at, old.since,
                  old.span, top_posts=old.top_posts + _new_posts(top, old), first=old.first, time_of=time_of)
    # The page that met the range joins it now (#1862); the marks are forgotten only by the last
    # commit: one that changed again during the walk would come back with the count it had.
    commit(known, _NONE)
    budget = min(max(0, pages) - top.used, max(0, pages) - known.pages_held)
    known = _bounded(await _below(read, known, since, budget, lambda k: commit(k, applied), deadline,
                                  lambda k: progress(_stale(k, unread)), lambda k: commit(k, _NONE), floor))
    commit(known, applied)
    return _stale(known, unread)


async def _top_pages(read: ReadPage, old: Known | None, since: int, pages: int, now: float,
                     touched: Mapping[str, int], commit: Commit, progress: Progress,
                     time_of: Callable[[Raw], int], deadline: float | None,
                     floor: int | None) -> _Pages:
    """The newest pages fresh, back until the range `old`; a cancellation commits the cold pages
    read so far and passes the cancellation on."""
    seen: set[str] = set()
    try:
        return await _pages(read, "", max(0, pages), old.ids if old is not None else set(), seen, deadline,
                            _top_page(old, since, now, touched, commit, progress, time_of),
                            _under(None if old is not None else floor, time_of))
    except _Cancelled as c:
        if old is None:
            _put(commit, _bounded(Known(c.got.raws, ERROR, c.got.reason, c.got.cursor, now, since, c.got.span,
                                        first=now, time_of=time_of)), touched)
        raise asyncio.CancelledError from None


def _gap_answer(old: Known | None, top: _Pages, time_of: Callable[[Raw], int]) -> Known | None:
    """The answer when the fresh pages `top` did not meet the range `old`: both, partial, never
    kept; None where they met it or no range exists."""
    if old is not None and not top.joined and top.ended == ERROR:
        # The newest pages failed before they met the range: the range stays as it was (its marks
        # too), the answer is both and partial, reaching back only as far as the fresh pages do.
        return _gap(top, old, time_of)
    return None


def _cold_answer(top: _Pages, now: float, since: int, touched: Mapping[str, int],
                 commit: Commit, time_of: Callable[[Raw], int]) -> Known:
    """The answer of a walk that met no range: the fresh pages are the range, kept at once with
    the cursor below them — never one that ended as an error without a cursor: its cursor is ''
    (the newest page was the one asked for), `_below_done` calls a kept range with that cursor
    done, and no later call would ever read below it; the next call reads from the top instead."""
    known = _bounded(Known(top.raws, top.ended, top.reason, top.cursor, now, since, top.span,
                           first=now, time_of=time_of))
    if top.ended != ERROR or top.cursor:
        _put(commit, known, touched)  # all read fresh: no mark is owed
    return known


def _under(floor: int | None, time_of: Callable[[Raw], int]) -> Callable[[list[Any]], bool]:
    """Whether a page reaches below `floor` (#1862): a post older than it; never without one."""
    return lambda page: floor is not None and any(time_of(r) < floor for r in page)


def _put(commit: Commit, known: Known, applied: Mapping[str, int]) -> None:
    """`commit`, but never of a range with no post: it would connect to nothing, so no later walk
    could go on from it (the first page failed: the next call would meet an empty range forever);
    the range there stays, its marks too, also when a walk starts anew, until its first fresh page."""
    if known.raws:
        commit(known, applied)


def _unread(old: Known | None, time_of: Callable[[Raw], int]) -> Known:
    """The answer before any page is read (#1862): the range as it was, but nothing known to be
    current (not even the newest page: `newest_failed`)."""
    if old is None:
        return Known([], ERROR, TIME, time_of=time_of)
    return Known(list(old.raws), ERROR, TIME, old.cursor, old.at, old.since, 0,
                 reach_ms=int(time.time() * 1000), first=old.first, time_of=time_of)


def _gap(top: _Pages, old: Known, time_of: Callable[[Raw], int]) -> Known:
    """The answer when the fresh pages `top` did not meet the range `old`: both, partial, reaching
    back only as far as the fresh pages do; never kept (a gap may lie between them)."""
    reach = min((time_of(r) for r in top.raws), default=int(time.time() * 1000))
    return Known(_merge(top.raws, old.raws, time_of), ERROR, top.reason or TIME, old.cursor, old.at, old.since,
                 top.span, reach_ms=reach, first=old.first, time_of=time_of)


def _top_page(old: Known | None, since: int, now: float, touched: Mapping[str, int], commit: Commit,
              progress: Progress, time_of: Callable[[Raw], int]) -> OnPage:
    """After each fresh page (#1862): with no range, the pages read so far are the range from the
    newest post down, kept at once with the cursor below them; with a range they have not met yet,
    only the answer moves on (the range is not touched: a gap may lie between them)."""

    def page(got: _Pages, nxt: str) -> None:
        if old is not None:
            progress(_gap(got, old, time_of))
            return
        known = _bounded(Known(list(got.raws), ERROR, TIME, nxt, now, since, got.span, first=now, time_of=time_of))
        _put(commit, known, _NONE)  # the marks: forgotten only by the walk's last commit
        progress(known)

    return page


async def _touched_again(old: Known, top: _Pages, touched: Mapping[str, int],
                         read_thread: ReadThread | None,
                         deadline: float | None = None) -> tuple[list[Raw] | None, set[str]]:
    """`_refresh` of the range below the fresh pages: the marked posts they do not hold."""
    if not touched or read_thread is None:
        return old.raws, set()
    return await _refresh(old.raws, set(touched) - {_rid(r) for r in top.raws}, read_thread, deadline)


def _stale(known: Known, unread: set[str]) -> Known:
    """The answer when a marked post's thread could not be read: partial (a reaction on it may be
    stale), reaching back to just after the newest such post; the range kept is `known` itself."""
    times = [known.time_of(r) for r in known.raws if _rid(r) in unread]
    if not times:
        return known
    return dataclasses.replace(known, ended=ERROR, reason="a reacted post's thread was not read again",
                               reach_ms=max(times) + 1)


def _older(known: Known, got: _Pages, ended: str, reason: str, cursor: str) -> Known:
    """`known` with the older pages `got` below it. They renew its time (`at`, #1862) only within
    RANGE_MAX_SEC of its first read: so a range read on over several calls lives on, and one
    older than that is read anew (changed or deleted posts in it are seen)."""
    now = _clock()
    renew = got.raws and (not known.first or now - known.first < RANGE_MAX_SEC)
    return _bounded(dataclasses.replace(known, raws=[*known.raws, *got.raws], ended=ended, reason=reason,
                                        cursor=cursor, span=known.span + got.span,
                                        at=now if renew else known.at))


async def _below(read: ReadPage, known: Known, since: int, budget: int,
                 commit: Callable[[Known], None], deadline: float | None = None,
                 progress: Progress = _no_progress,
                 keep: Callable[[Known], None] = _no_progress,
                 floor: int | None = None) -> Known:
    """Go on below the range where its walk ended early, within the page budget left and down to
    `floor` (#1862, ADR-047); each page joins the range as soon as it is read (#1862, `keep`, which
    forgets no mark; `commit`, on a cancellation, does)."""
    if _below_done(known, since):
        return known
    if budget <= 0 or len(known.raws) >= CACHE_POSTS or (floor is not None and known.low_ms(since) < floor):
        # The page cap, the size bound or the reading window's floor: nothing more is read below, so
        # an earlier cut (time, an error) no longer stands for what is missing; the range ends at the
        # cap (#1862).
        return dataclasses.replace(known, ended=CAP, reason="") if known.ended == ERROR else known
    progress(dataclasses.replace(known, ended=ERROR, reason=TIME))

    def page(got: _Pages, nxt: str) -> None:
        part = _older(known, got, ERROR, TIME, nxt)
        keep(part)
        progress(part)

    try:
        more = await _pages(read, known.cursor, budget, set(), known.ids, deadline, page,
                            _under(floor, known.time_of))
    except _Cancelled as c:
        commit(_older(known, c.got, ERROR, c.got.reason, c.got.cursor))
        raise asyncio.CancelledError from None
    return _older(known, more, more.ended, more.reason, more.cursor)


def _below_done(known: Known, since: int) -> bool:
    """Whether nothing below the range can change it: the walk is done, there is no cursor to
    go on from, or the range already reaches back to `since`."""
    return known.ended == DONE or not known.cursor or known.low_ms(since) <= since


def _bounded(known: Known) -> Known:
    """At most CACHE_POSTS raws: past them the range ends at the cap, its cursor the oldest kept."""
    if len(known.raws) <= CACHE_POSTS:
        return known
    raws = known.raws[:CACHE_POSTS]
    return dataclasses.replace(known, raws=raws, ended=CAP, reason="", cursor=_rid(raws[-1]))


@dataclasses.dataclass
class _Flight:
    task: asyncio.Task[Known]
    seq: int
    waiters: int = 0
    last: Known | None = None  # the walk's answer so far (`progress`), for a waiter that leaves at its deadline
    deadline: float | None = None  # the deadline of the caller that started it
    floor: int | None = None  # the reading window's floor of the caller that started it (#1862)
    # set and replaced at each `progress`: wakes a waiter with a floor that may leave early (#1862)
    moved: asyncio.Event = dataclasses.field(default_factory=asyncio.Event)


Over = Callable[[Known], Coroutine[Any, Any, Known]]


class Flights:
    """One running walk per channel, shared (#1861): a caller that comes while one runs awaits
    it; one that joined a walk begun before it came reads the newest page itself afterwards (a
    post that arrived after that walk's first page is not missed). A waiter cancelled leaves the
    walk to the others; with no waiter left it ends, keeping what it read. A waiter whose deadline
    comes first (#1862) leaves with the walk's answer so far, an error of TIME, and the walk goes
    on (to the end, for the others and the range): leaving it never cancels it. A waiter with a
    floor (#1862, ADR-047) leaves as soon as the walk's answer so far reaches below it without a
    gap (a deeper walk, the stall check's, goes on for the others): its window is read; one that
    joined a walk begun before it came reads the newest page over that answer first (`over`)."""

    def __init__(self) -> None:
        self._by: dict[str, _Flight] = {}
        self._seq = 0

    def running(self, ch: str) -> bool:
        return ch in self._by

    def progress(self, ch: str, known: Known) -> None:
        """The running walk's answer so far (the walk's `progress`)."""
        if (flight := self._by.get(ch)) is not None:
            flight.last = known
            moved, flight.moved = flight.moved, asyncio.Event()
            moved.set()

    async def run(self, ch: str, start: Callable[[], Coroutine[Any, Any, Known]], *,
                  deadline: float | None = None, floor: int | None = None, over: Over | None = None) -> Known:
        """The walk's answer for this caller. `over` (with a floor): reads the newest page over the
        answer so far of a walk begun before this caller came, keeping nothing (#1862)."""
        came = self._seq
        while True:
            flight = self._flight_or_start(ch, start, deadline, floor)
            got, left = await self._join(flight, deadline, _early(floor, flight.seq > came, over))
            if left == WINDOW and got is not None:
                return await _window_answer(got, flight, came, over)
            if left:
                return flight.last or Known([], ERROR, TIME)
            if got is None or _cut_for_another(got, flight, deadline, floor):
                continue  # ended for another reason, or by another caller's deadline: read again
            older = _older_answer(got, flight, came, deadline)
            if older is not None:
                return older
            # A walk begun before this caller came: the newest page is read once more (start or
            # join the next).

    def _flight_or_start(self, ch: str, start: Callable[[], Coroutine[Any, Any, Known]],
                         deadline: float | None, floor: int | None) -> _Flight:
        """The running walk of `ch`, or a new one: a walk that ended before its done callback ran
        is never joined (awaiting a done task does not yield, so the callback would never run and
        this loop would spin)."""
        flight = self._by.get(ch)
        if flight is None or flight.task.done():
            flight = self._start(ch, start, deadline, floor)
        return flight

    def _start(self, ch: str, start: Callable[[], Coroutine[Any, Any, Known]],
               deadline: float | None = None, floor: int | None = None) -> _Flight:
        self._seq += 1
        task = asyncio.get_running_loop().create_task(start())
        flight = _Flight(task, self._seq, deadline=deadline, floor=floor)
        self._by[ch] = flight

        def done(t: asyncio.Task[Known], _ch: str = ch, _f: _Flight = flight) -> None:
            if self._by.get(_ch) is _f:
                del self._by[_ch]
            if not t.cancelled():
                t.exception()  # retrieved: a waiter that left never leaves it unseen

        task.add_done_callback(done)
        return flight

    async def _join(self, flight: _Flight, deadline: float | None,
                    floor: int | None = None) -> tuple[Known | None, str]:
        """The walk's answer, and whether this waiter left it: at its deadline (TIME), or with its
        window read below `floor` (WINDOW, the answer so far as at the cap). Only a waiter that is
        really cancelled ends the walk, and only as the last one: one that leaves at its deadline
        leaves it running, also as the last (its pages go on into the range)."""
        flight.waiters += 1
        try:
            return await (_await(flight, deadline) if floor is None else _await_window(flight, deadline, floor))
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if flight.task.cancelled() and (me is None or not me.cancelling()):
                return None, ""  # the walk ended without this caller asking: read again
            if flight.waiters <= 1 and not flight.task.done():
                flight.task.cancel()  # the last waiter, cancelled: the walk ends, keeping what it read
            raise
        finally:
            flight.waiters -= 1


async def _window_answer(got: Known, flight: _Flight, came: int, over: Over | None) -> Known:
    """The windowed answer of a waiter that left with WINDOW: the walk's own where it began after
    this caller came, else the newest page read over it (`over`, keeping nothing)."""
    return got if flight.seq > came or over is None else await over(got)


def _older_answer(got: Known, flight: _Flight, came: int, deadline: float | None) -> Known | None:
    """The answer of a walk begun before this caller came: the walk's own once it is fresh for
    this caller, partial (`_unsure`) at the caller's own deadline, else None — read again."""
    if flight.seq > came:
        return got
    if _out_of_time(deadline):
        return _unsure(got)
    return None


def _early(floor: int | None, fresh: bool, over: Over | None) -> int | None:
    """The floor at which a waiter may leave a walk early (#1862): its own, where the walk began after
    it came (`fresh`) or `over` reads the newest page for it; else None (it waits for the walk)."""
    return floor if fresh or over is not None else None


def _cut_for_another(got: Known, flight: _Flight, deadline: float | None, floor: int | None = None) -> bool:
    """A walk cut by the deadline of the caller that started it (#1862) is no answer for one whose
    own deadline is not past, nor for one without (the stall check, ASSIGNMENTS, the hand-over, the
    hooks' roster): those read again, whole or cut by their own. Alike a walk that ended at the cap
    under a floor above the caller's own (#1862, ADR-047; the stall check has none): it reads on."""
    if got.ended == CAP and flight.floor is not None and (floor is None or floor < flight.floor):
        return True
    return (got.ended == ERROR and got.reason == TIME and flight.deadline != deadline
            and not _out_of_time(deadline))


def _unsure(got: Known) -> Known:
    """A walk begun before the caller came, taken as the answer at its deadline (#1862): a post from
    just before the call may be missing, so it is partial, nothing known to be current from now."""
    return dataclasses.replace(got, ended=ERROR, reason=TIME, reach_ms=int(time.time() * 1000))


async def _await(flight: _Flight, deadline: float | None) -> tuple[Known | None, str]:
    """The shared walk awaited, until `deadline` at most: (None, TIME) for a waiter that leaves
    there; the walk is not touched (wait_for cancels only its shield)."""
    left = _left(deadline)
    if left is None:
        return await asyncio.shield(flight.task), ""
    try:
        return await asyncio.wait_for(asyncio.shield(flight.task), max(0.0, left)), ""
    except TimeoutError:
        if flight.task.done() and not flight.task.cancelled():
            return flight.task.result(), ""  # it ended as the time ran out: its own error raises
        return None, TIME


async def _await_window(flight: _Flight, deadline: float | None, floor: int) -> tuple[Known | None, str]:
    """`_await` for a waiter with a floor (#1862): it also leaves, with WINDOW, once the walk's
    answer so far reaches below `floor` without a gap, as the walk's own stop at the floor would
    answer (`cap`); the walk goes on. Neither leave touches the walk (asyncio.wait cancels nothing)."""
    while not flight.task.done():
        moved = flight.moved
        if (got := _window_read(flight.last, floor)) is not None:
            return got, WINDOW
        left = _left(deadline)
        if left is not None and left <= 0:
            return None, TIME
        woke = asyncio.ensure_future(moved.wait())
        try:
            await asyncio.wait({flight.task, woke}, timeout=left, return_when=asyncio.FIRST_COMPLETED)
        finally:
            woke.cancel()
    return flight.task.result(), ""  # its own error, or its cancellation, raises


def _window_read(last: Known | None, floor: int) -> Known | None:
    """The walk's answer so far as a floored caller's (#1862): where it holds a post below `floor`
    and has no gap from the newest page down (`reach_ms`: an unread or unmet range), ended at the
    cap as a walk with that floor would; else None."""
    if last is None or last.reach_ms is not None or not any(last.time_of(r) < floor for r in last.raws):
        return None
    return dataclasses.replace(last, ended=CAP, reason="") if last.ended == ERROR else last
