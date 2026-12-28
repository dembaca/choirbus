"""How often the agent posted in its home: the last 24 hours and the curve of the last hour, for the console
(RT-6.37 step 6, #1644). Kept across a restart of the session's server in ``posts-<key>.env`` in the state
directory (session_file.state_key), times and numbers only, no text and no id:

    SINCE=<epoch s>        every post since then is counted; 0: every post of the session
    AT=<create_at ms>      its latest own post, counted or not: ``last-<key>.env`` names no later one,
                           else a post was missed and the count starts anew
    TOTAL=<n>              the sum of the lines below
    <epoch s> <n>          the posts of the five minutes that begin then

What is stated is right or not stated: a count that starts anew is stated once it is a day old.
The count lives in this process; the file is written by a thread of its own after the post, so no
disk holds a post back, and a file that is missing, broken or cannot be written costs the count only.
Two live servers under one NATS name (session_file.latch refuses the second) share both files: each sees
the other's posts in ``last-<key>.env`` and starts anew, so neither states a part of them as the whole."""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import a2a, session_file
from .model import Post

log = logging.getLogger("choirbus.postcount")

BUCKET_SEC = 300
DAY_SEC = 24 * 3600
CURVE_BUCKETS = 12
# A clock nobody sets that runs on while the host sleeps, as the wall clock does: time.monotonic() stands
# still then, on Linux and macOS, and a lid that was closed would look like a clock set forward.
_STEADY = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"  # one a bucket of the curve; the last is "35 or more"
_READ_MAX = 64 * 1024  # a day's file is about 4 KB
# What is no post of the counter: an ask in any form, and the lines the server writes on its own.
NOT_COUNTED = (*a2a.SERVER_OWN, a2a.ASK, a2a.PERMISSION, a2a.ASK_LINK, a2a.ASK_MODE, a2a.MANDATE)


@dataclass
class _Count:
    path: Path
    channel: str
    since: int
    at: int = 0
    buckets: dict[int, int] = field(default_factory=dict)
    newest: str = ""  # the id of the latest own post, in memory only
    ahead: float = 0.0  # the wall clock less the steady one, in memory only


_kept: _Count | None = None
# One thread, so the newest text is written last; the interpreter waits for it at its exit.
_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="postcount")


def path(uid: str) -> Path:
    return session_file.state_dir() / f"posts-{session_file.state_key(uid)}.env"


def note(uid: str, channel: str, post: Post, last: Mapping[str, str]) -> None:
    """Count the own post `post` in the home `channel`; `last` is ``last-<key>.env`` as it was before this
    post. Never raises, and never waits for a disk but to read the small file once."""
    try:
        t = int(time.time())
        count = _count(uid, channel, last, t)
        if post.id == count.newest:
            return  # the goodbye at the exit is remembered twice
        count.newest, count.at = post.id, max(count.at, post.create_at)
        if post.kind not in NOT_COUNTED:
            start = t - t % BUCKET_SEC
            count.buckets[start] = count.buckets.get(start, 0) + 1
        _save(count, t)
    except Exception as exc:  # noqa: BLE001 — a number for the console, never a reason to fail a post
        log.info("own post not counted: %s", type(exc).__name__)


def stated(uid: str, channel: str, last: Mapping[str, str]) -> tuple[int, str | None] | None:
    """(posts of the last 24 hours, the last hour's curve or None without a post in it); None while they are
    not known for sure."""
    if not uid or not channel:
        return None
    t = int(time.time())
    count = _count(uid, channel, last, t)
    if count.since and t - count.since < DAY_SEC:
        return None
    _prune(count, t)
    ends = t - t % BUCKET_SEC
    hour = [0] * CURVE_BUCKETS
    for start, n in count.buckets.items():
        age = max(0, ends - start) // BUCKET_SEC  # a clock set back: its posts are the newest
        if age < CURVE_BUCKETS:
            hour[-1 - age] += n
    curve = "".join(_DIGITS[min(n, 35)] for n in hour) if any(hour) else None
    return sum(count.buckets.values()), curve


def flush(timeout: float = 0.5) -> None:
    """Wait, no longer than `timeout`, until what was counted is in the file: before the process leaves with
    os._exit, or the count of another home is read. Never raises."""
    try:
        _writer.submit(int).result(timeout)
    except Exception as exc:  # noqa: BLE001 — a slow disk: the next server finds a post missed
        log.info("the posts of the last day may not be kept: %s", type(exc).__name__)


def _count(uid: str, channel: str, last: Mapping[str, str], now: int) -> _Count:
    global _kept
    p, ahead = path(uid), now - time.clock_gettime(_STEADY)
    if _kept is None or (_kept.path, _kept.channel) != (p, channel):
        if _kept is not None:
            flush()
        _kept = _load(p, channel, last, now)
    elif why := _spoilt(_kept, last, ahead):
        log.info("the posts of the last day start anew: %s", why)
        _kept = _anew(p, channel, last, now)
    else:
        _kept.ahead = ahead
        return _kept
    _kept.ahead = ahead
    if _kept.since == now:
        _save(_kept, now)  # its day begins now, also for the server after this one
    return _kept


def _spoilt(count: _Count, last: Mapping[str, str], ahead: float) -> str:
    """Why the running count is no longer right, "" while it is."""
    if last.get("CHANNEL") == count.channel and last.get("AT", "").isdecimal() and int(last["AT"]) > count.at:
        return "another server of this session posted"
    # smaller steps stay within what a count in parts of five minutes says; a larger one makes posts too old or new
    return "the host's clock was set" if abs(ahead - count.ahead) > BUCKET_SEC else ""


def _load(p: Path, channel: str, last: Mapping[str, str], now: int) -> _Count:
    """The count an earlier server of this session left, else a new one: from the session's first post when
    it has none yet (no file and no post remembered), from now when there may be posts nobody counted."""
    try:
        with p.open("rb") as fh:
            count = _parse(p, channel, fh.read(_READ_MAX).decode("ascii"), now)
        if last.get("CHANNEL") == channel and int(last["AT"]) <= count.at:
            return count
        log.info("the posts of the last day start anew: the file misses some")
    except FileNotFoundError:
        if not last.get("ID"):
            return _Count(p, channel, since=0)
    except (OSError, ValueError, KeyError) as exc:
        log.info("the posts of the last day start anew: %s", type(exc).__name__)
    return _anew(p, channel, last, now)


def _anew(p: Path, channel: str, last: Mapping[str, str], now: int) -> _Count:
    known = last.get("AT", "")  # the posts up to here are the ones nobody counted
    return _Count(p, channel, since=now, at=int(known) if known.isdecimal() else 0)


def _parse(p: Path, channel: str, text: str, now: int) -> _Count:
    since, at, total, *rows = text.splitlines()
    head = [int(line.removeprefix(key)) for key, line in (("SINCE=", since), ("AT=", at), ("TOTAL=", total))]
    buckets = {int(start): int(n) for start, n in (row.split(" ") for row in rows)}
    if not _consistent(head, buckets, now + BUCKET_SEC):
        raise ValueError("no count")
    return _Count(p, channel, since=head[0], at=head[1], buckets=buckets)


def _consistent(head: list[int], buckets: Mapping[int, int], soon: int) -> bool:
    """The total is the buckets' sum, SINCE is not ahead of `soon`, and every bucket is whole."""
    if sum(buckets.values()) != head[2] or not 0 <= head[0] <= soon:
        return False
    return not any(_bad_bucket(start, n, soon) for start, n in buckets.items())


def _bad_bucket(start: int, n: int, soon: int) -> bool:
    return bool(start % BUCKET_SEC) or start > soon or n < 1


def _prune(count: _Count, now: int) -> None:
    edge = now - DAY_SEC
    for start in [s for s in count.buckets if s <= edge]:
        del count.buckets[start]


def _save(count: _Count, now: int) -> None:
    _prune(count, now)
    rows = "".join(f"{start} {n}\n" for start, n in sorted(count.buckets.items()))
    text = f"SINCE={count.since}\nAT={count.at}\nTOTAL={sum(count.buckets.values())}\n{rows}"
    try:
        _writer.submit(_write, count.path, text)
    except RuntimeError:  # the interpreter ends (the goodbye of an exit handler): no thread starts any more
        _write(count.path, text)


def _write(p: Path, text: str) -> None:
    try:
        session_file.write_private(p, text)
    except Exception as exc:  # noqa: BLE001 — a full disk, a directory gone: the count of this process stands
        log.info("the posts of the last day were not kept: %s", type(exc).__name__)
        try:  # an empty file needs no space, and says to the next server that posts were missed
            os.close(os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600))
        except OSError:
            pass
