"""The known range of a channel's task window (RT-6.14 step 3, RT-6.42 step 11, #1861).

`NatsPort.posts_after` reads a channel's 14-day window from the bridge newest first, one
Mattermost page per request (#457). This module keeps, per channel, the bridge's raw answers
of the contiguous range from the newest post down to where the last walk ended (done, the page
cap, an error), for HISTORY_CACHE_SEC: never a mapped post and never a verdict, so the port maps
and judges every raw again at each call. The next call reads the newest page fresh, walks back
only until a page holds a post of the known range, and goes on below the range where the last
walk ended early (an error, or the cap below the size bound). One walk per channel runs at a
time; callers that come meanwhile share it (`Flights`).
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

from .ids import _ID

log = logging.getLogger(__name__)

HISTORY_CACHE_SEC = 600.0  # how long a known range is used, counted from the walk that read its oldest part
CACHE_POSTS = 25 * 200  # the raw posts one channel's range keeps at most (today's page cap times a page)
CACHE_CHANNELS = 32  # the channels with a range at most, the least recently walked dropped first
DIRTY_MAX = 10  # live-touched posts one call reads again by their threads; more drop the range
DONE, CAP, ERROR = "done", "cap", "error"

Raw = Mapping[str, Any]
_NONE: Mapping[str, int] = MappingProxyType({})
ReadPage = Callable[[str], Awaitable[tuple[Mapping[str, Any] | None, list[Any]]]]
ReadThread = Callable[[str], Awaitable[tuple[Mapping[str, Any] | None, list[Any]]]]


async def posts_with_reach(client: Any, since_ms: int, channel_id: str | None = None) -> tuple[list[Any], Reach | None]:
    """A chat's task window read (`posts_after`) with how far this very read reached (#1861): the
    port's `posts_after_reach` where it has one, else no reach (a whole read as far as is known)."""
    read = getattr(client, "posts_after_reach", None)
    if read is not None:
        posts, reach = await (read(since_ms, channel_id=channel_id) if channel_id else read(since_ms))
        return list(posts), reach
    posts = await (client.posts_after(since_ms, channel_id=channel_id) if channel_id
                   else client.posts_after(since_ms))
    return list(posts), None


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

    @property
    def partial(self) -> bool:
        return self.ended == ERROR

    def note(self) -> dict[str, str] | None:
        """The line a tool answer carries for it: `partial` on an error, `read_back_to` at the cap."""
        when = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(self.back_to_ms / 1000))
        if self.ended == ERROR:
            return {"kind": "partial", "text": f"the bridge's history read failed ({self.reason}): "
                    f"people's posts reach back to {when} only; ask again"}
        if self.ended == CAP:
            return {"kind": "read_back_to", "text": f"people's posts read back to {when}; "
                    "older ones of the 14-day window are left out"}
        return None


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
    # a raw's time, as the port (the adapter, which alone reads a post's fields) gives it
    time_of: Callable[[Raw], int] = dataclasses.field(default=lambda _r: 0, repr=False, compare=False)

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
        if (time.monotonic() if now is None else now) - known.at >= HISTORY_CACHE_SEC:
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


async def _pages(read: ReadPage, before: str, budget: int, stop: set[str], seen: set[str]) -> _Pages:
    """Pages from `before` back, at most `budget`, until a page holds an id of `stop` (joined),
    the window's end, an error or the cap. What it read before an error is kept."""
    out = _Pages([])
    nxt: str | None = before
    try:
        while nxt is not None:
            before = nxt
            if out.used >= budget:
                out.ended, out.cursor = CAP, before
                return out
            last, page = await read(before)
            out.used += 1
            had = len(out.raws)
            nxt = _step(out, last, page, before, stop, seen)
            out.span += len(out.raws) > had
        return out
    except NoNewest:
        raise
    except asyncio.CancelledError:
        out.ended, out.reason, out.cursor = ERROR, "the read was cancelled", before
        raise _Cancelled(out) from None
    except Exception as exc:  # noqa: BLE001 — what was read stands, the rest is owed
        out.ended, out.reason, out.cursor = ERROR, _why(exc), before
        return out


def _step(out: _Pages, last: Mapping[str, Any] | None, page: list[Any], before: str,
          stop: set[str], seen: set[str]) -> str | None:
    """One page taken into `out`: the next page's cursor, None where the walk ends here."""
    if last is None:
        return None
    for raw in page:
        if (pid := _rid(raw)) and pid not in seen:
            seen.add(pid)
            out.raws.append(raw)
    if stop and any(_rid(raw) in stop for raw in page):
        out.joined = True
        return None
    if last.get("more") is not True:
        return None
    nxt = last.get("before")
    if not isinstance(nxt, str) or not _ID.fullmatch(nxt) or nxt == before:
        out.ended, out.reason = ERROR, "the bridge said more but named no cursor"
        return None
    return nxt


class _Cancelled(Exception):
    """A walk's pages up to its cancellation, carried out so the walk keeps them."""

    def __init__(self, got: _Pages) -> None:
        super().__init__("cancelled")
        self.got = got


async def _refresh(raws: list[Raw], touched: set[str],
                   read_thread: ReadThread) -> tuple[list[Raw] | None, set[str]]:
    """The range with each live-touched post read again by its thread (a reaction came or went),
    and the marked posts whose thread could not be read (a failed request: the range and their
    marks stay, the next call reads them again). None when a marked post is missing from its
    thread (deleted, or past the thread's limit: not told apart): the range is read anew."""
    by_id = {_rid(r): i for i, r in enumerate(raws)}
    out = list(raws)
    left = {pid for pid in touched if pid in by_id}
    while left:
        pid = left.pop()
        try:
            _last, got = await read_thread(pid)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — the range and the marks stay, partial
            log.info("history: a touched post's thread was not read (%s): read again next time", _why(exc))
            return out, {pid, *left}
        fresh = {i: r for r in got if (i := _rid(r))}
        if pid not in fresh:
            return None, set()
        for i, raw in fresh.items():
            if i in by_id:
                out[by_id[i]] = raw
                left.discard(i)
    return out, set()


def _merge(top: Sequence[Raw], below: Sequence[Raw], time_of: Callable[[Raw], int]) -> list[Raw]:
    """The fresh pages, then the range below them. A raw of the range newer than the fresh
    pages' oldest millisecond that they do not show is gone (deleted meanwhile) and is left out;
    one of that very millisecond stays, since a run of one millisecond may go on below."""
    ids = {_rid(r) for r in top}
    times = [time_of(r) for r in top]
    floor = min(times) if times else None
    return [*top, *(r for r in below if _rid(r) not in ids and (floor is None or time_of(r) <= floor))]


Commit = Callable[[Known, Mapping[str, int]], None]


def _new_span(top: _Pages, old: Known) -> int:
    """The fresh pages that added posts the range lacked: the page that met the range counts
    only when nothing before it did (it then holds the new posts)."""
    ids = old.ids
    if not any(_rid(r) not in ids for r in top.raws):
        return 0
    return max(1, top.span - 1)


async def walk(read: ReadPage, old: Known | None, since: int, pages: int, *,
               touched: Mapping[str, int] = _NONE,
               read_thread: ReadThread | None = None,
               commit: Commit = lambda _k, _a: None,
               time_of: Callable[[Raw], int]) -> Known:
    """One walk (RT-6.14 step 3, #1861): the newest page fresh, back until the known range
    `old`, then below it where `old` ended early. `commit` gets the range to keep (also on a
    cancellation, with the pages read) and the live marks it read fresh; a walk that keeps
    nothing leaves the marks for the next. The answer is returned. `time_of` is a raw's time, read
    by the port. Raises NoNewest."""
    now = time.monotonic()
    seen: set[str] = set()
    old = old if old is not None and old.raws else None  # an empty range is no range
    try:
        top = await _pages(read, "", max(0, pages), old.ids if old is not None else set(), seen)
    except _Cancelled as c:
        if old is None:
            _put(commit, _bounded(Known(c.got.raws, ERROR, c.got.reason, c.got.cursor, now, since, c.got.span,
                                        time_of=time_of)), touched)
        raise asyncio.CancelledError from None
    if old is not None and not top.joined and top.ended == ERROR:
        # The newest pages failed before they met the range: the range stays as it was (its marks
        # too), the answer is both and partial, reaching back only as far as the fresh pages do.
        reach = min((time_of(r) for r in top.raws), default=int(time.time() * 1000))
        return Known(_merge(top.raws, old.raws, time_of), ERROR, top.reason, old.cursor, old.at, old.since,
                     top.span, reach_ms=reach, time_of=time_of)
    if old is None or not top.joined:
        known = _bounded(Known(top.raws, top.ended, top.reason, top.cursor, now, since, top.span,
                               time_of=time_of))
        _put(commit, known, touched)  # all read fresh: no mark is owed
        return known
    below, unread = await _touched_again(old, top, touched, read_thread)
    if below is None:
        return await walk(read, None, since, pages, touched=touched, commit=commit, time_of=time_of)
    applied = {mm: n for mm, n in touched.items() if mm not in unread}  # the unread stay owed
    known = Known(_merge(top.raws, below, time_of), old.ended, old.reason, old.cursor, old.at, old.since,
                  old.span + _new_span(top, old), time_of=time_of)
    budget = min(max(0, pages) - top.used, max(0, pages) - known.span)
    known = _bounded(await _below(read, known, since, budget, lambda k: commit(k, applied)))
    commit(known, applied)
    return _stale(known, unread)


def _put(commit: Commit, known: Known, applied: Mapping[str, int]) -> None:
    """`commit`, but never of a range with no post: it would connect to nothing, so no later walk
    could go on from it (the first page failed: the next call would meet an empty range forever);
    the range there stays, its marks too, also when a walk starts anew, until its first fresh page."""
    if known.raws:
        commit(known, applied)


async def _touched_again(old: Known, top: _Pages, touched: Mapping[str, int],
                         read_thread: ReadThread | None) -> tuple[list[Raw] | None, set[str]]:
    """`_refresh` of the range below the fresh pages: the marked posts they do not hold."""
    if not touched or read_thread is None:
        return old.raws, set()
    return await _refresh(old.raws, set(touched) - {_rid(r) for r in top.raws}, read_thread)


def _stale(known: Known, unread: set[str]) -> Known:
    """The answer when a marked post's thread could not be read: partial (a reaction on it may be
    stale), reaching back to just after the newest such post; the range kept is `known` itself."""
    times = [known.time_of(r) for r in known.raws if _rid(r) in unread]
    if not times:
        return known
    return dataclasses.replace(known, ended=ERROR, reason="a reacted post's thread was not read again",
                               reach_ms=max(times) + 1)


async def _below(read: ReadPage, known: Known, since: int, budget: int,
                 commit: Callable[[Known], None]) -> Known:
    """Go on below the range where its walk ended early, within the page budget left."""
    if (known.ended == DONE or not known.cursor or budget <= 0 or len(known.raws) >= CACHE_POSTS
            or known.low_ms(since) <= since):
        return known
    seen = known.ids
    try:
        more = await _pages(read, known.cursor, budget, set(), seen)
    except _Cancelled as c:
        commit(_bounded(dataclasses.replace(known, raws=[*known.raws, *c.got.raws], ended=ERROR,
                                            reason=c.got.reason, cursor=c.got.cursor,
                                            span=known.span + c.got.span)))
        raise asyncio.CancelledError from None
    return dataclasses.replace(known, raws=[*known.raws, *more.raws], ended=more.ended,
                               reason=more.reason, cursor=more.cursor, span=known.span + more.span)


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


class Flights:
    """One running walk per channel, shared (#1861): a caller that comes while one runs awaits
    it; one that joined a walk begun before it came reads the newest page itself afterwards (a
    post that arrived after that walk's first page is not missed). A waiter cancelled leaves the
    walk to the others; with no waiter left it ends, keeping what it read."""

    def __init__(self) -> None:
        self._by: dict[str, _Flight] = {}
        self._seq = 0

    def running(self, ch: str) -> bool:
        return ch in self._by

    async def run(self, ch: str, start: Callable[[], Coroutine[Any, Any, Known]]) -> Known:
        came = self._seq
        while True:
            flight = self._by.get(ch)
            if flight is None or flight.task.done():
                # A walk that ended before its done callback ran is never joined: awaiting a done task
                # does not yield, so the callback would never run and this loop would spin.
                flight = self._start(ch, start)
            got = await self._join(flight)
            if got is not None and flight.seq > came:
                return got
            # A walk begun before this caller came, or one that ended for another reason: the
            # newest page is read once more (start or join the next).

    def _start(self, ch: str, start: Callable[[], Coroutine[Any, Any, Known]]) -> _Flight:
        self._seq += 1
        task = asyncio.get_running_loop().create_task(start())
        flight = _Flight(task, self._seq)
        self._by[ch] = flight

        def done(t: asyncio.Task[Known], _ch: str = ch, _f: _Flight = flight) -> None:
            if self._by.get(_ch) is _f:
                del self._by[_ch]
            if not t.cancelled():
                t.exception()  # retrieved: a waiter that left never leaves it unseen

        task.add_done_callback(done)
        return flight

    async def _join(self, flight: _Flight) -> Known | None:
        flight.waiters += 1
        try:
            return await asyncio.shield(flight.task)
        except asyncio.CancelledError:
            me = asyncio.current_task()
            if flight.task.cancelled() and (me is None or not me.cancelling()):
                return None  # the walk ended without this caller asking: read again
            raise
        finally:
            flight.waiters -= 1
            if flight.waiters <= 0 and not flight.task.done():
                flight.task.cancel()
