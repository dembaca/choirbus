"""The bus's read watermark (RT-6.2 in docs/arc42/06-runtime-view.md): per
channel, the newest post this bot has handled. What came after it is what
may still wait; Mattermost's unread counters decide nothing.

Handled means handed to the agent (wait_for_events, the channel push), gated
(RT-6.16), or the bot's own. A channel without a line reads back a day at most, and
never before the session began: ``@born``, when its first server started (born()), so
nothing older is unread for a new session.

``read-<key>.env`` in the private state directory, 0600, one line per lane:
``<lane> <post_id> <create_at>``. The key is the session's state key
(session_file.state_key: its NATS name, else the bot id), which the next server of
the session (``claude --continue``, the workspace's next server, RT-6.10) takes
over (RT-6.2 step 9) and goes on from; it goes with the host's state directory
(RT-6.18).

A mark only moves forward, except for hold(): a post that reaches the inbox
behind the mark (it was on its way while the bot posted) pulls it back, so it
counts as pending until it is handed over. Not behind the moment the channel last came
or went (restart(), RT-6.10 step 8): nothing from before it is new again.

A home over NATS (RT-6.36) has two lanes, two marks (lane()): its NATS posts, the
only ones a session is handed since 0.118.0 (ADR-032: no session has a Mattermost
account), under ``<channel_id>:nats``, and under the bare channel id the lane of
the Mattermost posts, which older versions moved: the bridge's copies and the
people's posts there, which the port drops (RT-6.36 step 4), so unread.py passes
that mark itself. Direct messages between agents have their own lane, ``@dm``
(RT-6.36 step 7). Each post carries its own server's time, and the clocks of two
lanes are never compared: a NATS post handled with a time ahead of Mattermost's
never moves past a post of the other lane that comes later.

Beside a home's NATS lane, ``@first.<channel_id>`` keeps the first NATS post the
session got there (first(), #1807): from it up to that lane's mark every post
came to the session, so after a restart the bridge's copies of them are known as had
(RT-6.36 step 4). It is kept once, and dropped when the lane starts anew (restart()):
the consumer of a lane that came starts at its next post, nothing before it came.

``@gap.<lane>.<low> n1:<lane>:<high> <time>``: the stream sequences of a lane (a channel's name, `hu.` + name for its
people, `@dm`) of which posts may be missing (gap(), RT-6.35 step 3a), each for the 14 days the stream keeps a post, one
joined of several from the youngest on. gap() leaves at most GAPS_MAX a lane; what the agent collects may split one until the
rest is collected too (latepost.Owed). None of them counts as had (missing()). A line nobody can read may be one of these: it
stays as ``@gap``, and nothing counts as had by the marks; so it is with a file that cannot be read.

``@dmreply`` (reply_from(), #1770) names the stream sequence of the oldest person's direct
message the session carried within 24 h of its newest one, with that newest one's time: the
next server reads the DM lane again from there, so a reply can still answer them (RT-6.67
step 11). An older version's server drops the line when it writes the marks.
"""

from __future__ import annotations

import logging
import re
import sys
import time
from collections.abc import Iterable
from pathlib import Path
from typing import NamedTuple

from . import session_file
from .ids import NATS_DM, NATS_POST

log = logging.getLogger(__name__)

_ID = re.compile(r"[a-z0-9]{1,64}")
NATS_LANE = ":nats"
# The lane of the agent-to-agent direct messages (RT-6.36 step 7): a DM has no channel, so
# its mark is keyed on this word, which no channel name can look like (`CHANNEL_RE` allows
# only [a-z0-9_-], never a leading '@').
DM_LANE = "@dm"
# When the session began: a line beside the marks, no lane (born).
BORN = "@born"
# The first post that came over a home's NATS lane, `@first.<channel id>` (first, #1807).
FIRST = "@first."
# Where the next server process reads the DM lane again so a reply can still answer a person's DM (RT-6.67
# step 11, #1770): the stream sequence of the oldest one this process carried within 24 h, with the newest's time
# (reply_from). A sequence and a time, never a text, a name or a Mattermost id.
REPLY_FROM = "@dmreply"
BORN_SLACK_MS = 60_000  # this host's clock against a post's server's: just before the start counts as after
# Where posts of a lane may be missing, `@gap.<lane>.<low>`; alone: a line that cannot be read (read).
GAP = "@gap"
GAPS_MAX = 32  # ranges per lane; beyond it the two nearest become one, and what lies between them counts as missing too
GAP_KEEP_MS = 14 * 86_400_000  # the BUS stream's history
ALL = ((0, sys.maxsize),)  # `missing` where it cannot be told
_KEY = re.compile(r"@dmreply|@dm|@born|@gap|@first\.[a-z0-9]{1,64}|[a-z0-9]{1,64}(?::nats)?")
_GAP_KEY = re.compile(r"@gap\.(@dm|(?:hu\.)?[a-z0-9_-]+)\.([0-9]{1,19})")
_GAP_END = re.compile(r"n1:(@dm|(?:hu\.)?[a-z0-9_-]+):([0-9]{1,19})")
# Where a lane started anew in this process, by the marks' file and the lane (restart).
_restarted: dict[tuple[Path, str], int] = {}
# Where a lane's mark stops for the rest of this process, alike (pin).
_pinned: dict[tuple[Path, str], Mark] = {}
# What is not in the marks' file, by the file: the gap lines a write that failed left out, all lines while the file cannot
# be read. Every read has them, so the next write brings them.
_unwritten: dict[Path, dict[str, Mark]] = {}


def lane(channel_id: str, post_id: str) -> str:
    """The mark a post moves: its channel's, for a post that came over NATS the
    channel's NATS lane, and for a direct message (which has no channel) the DM
    lane (RT-6.36 step 7)."""
    if NATS_DM.fullmatch(post_id or ""):
        return DM_LANE
    return f"{channel_id}{NATS_LANE}" if channel_id and NATS_POST.fullmatch(post_id or "") else channel_id


class Mark(NamedTuple):
    post_id: str
    at: int


class Gap(NamedTuple):
    lane: str
    low: int
    high: int
    at: int  # when it was noted, ms


def path(uid: str) -> Path:
    return session_file.state_dir() / f"read-{session_file.state_key(uid)}.env"


def read(uid: str) -> dict[str, Mark]:
    if not uid:
        return {}
    marks, lines = {}, _lines_in(path(uid))
    for parts in filter(None, map(str.split, [GAP] if lines is None else lines)):
        mark = _mark_of(parts)
        marks[GAP if mark is None else parts[0]] = mark or Mark("-", int(time.time() * 1000))
    marks |= _left_out(uid, marks)
    old = int(time.time() * 1000) - GAP_KEEP_MS
    return {k: m for k, m in marks.items() if not k.startswith(GAP) or m.at > old}


def _left_out(uid: str, marks: dict[str, Mark]) -> dict[str, Mark]:
    """What the file does not have yet (`_unwritten`), beside the `marks` it has: of what is kept once, its own line stays."""
    own = _unwritten.get(path(uid), {})
    return _not_seen(own, marks) | {k: m for k, m in own.items() if not (k in marks and k.startswith((BORN, FIRST)))}


def _not_seen(own: dict[str, Mark], marks: dict[str, Mark]) -> dict[str, Mark]:
    """The file could not be read when the first post of a home came to this process, so no login asked for what follows the
    mark that is in it: what lies between the two may be missing."""
    out: dict[str, Mark] = {}
    for key, mark in own.items():
        was = marks.get(f"{key.removeprefix(FIRST)}{NATS_LANE}") if key.startswith(FIRST) else None
        low, high = NATS_POST.fullmatch(was.post_id) if was else None, NATS_POST.fullmatch(mark.post_id)
        if low and high and low["channel"] == high["channel"] and int(low["seq"]) + 1 < int(high["seq"]):
            out |= _lines([Gap(low["channel"], int(low["seq"]) + 1, int(high["seq"]) - 1, int(time.time() * 1000))])
    return out


def _lines_in(file: Path) -> list[str] | None:
    """None for a file that is there and cannot be read: any line may be in it."""
    try:
        return file.read_text(encoding="utf-8", errors="replace").splitlines()
    except FileNotFoundError:
        return []
    except OSError:
        return None


def _mark_of(parts: list[str]) -> Mark | None:
    """What a line says; None for one that cannot be read, a range without a time in ms too: it would end at once."""
    if len(parts) != 3 or not parts[2].isdecimal():
        return None
    key, mark = parts[0], Mark(parts[1], int(parts[2]))
    if key.startswith(GAP) and mark.at < 10**12:
        return None
    return mark if _KEY.fullmatch(key) or _gap_of(key, mark) else None


def _gap_of(key: str, mark: Mark) -> Gap | None:
    """The range a line `@gap.<lane>.<low>` names; None for any other line, or one that contradicts itself."""
    k, end = _GAP_KEY.fullmatch(key), _GAP_END.fullmatch(mark.post_id)
    if k is None or end is None or k[1] != end[1] or int(k[2]) > int(end[2]):
        return None
    return Gap(k[1], int(k[2]), int(end[2]), mark.at)


def gaps(marks: dict[str, Mark]) -> list[Gap]:
    """The ranges of `marks` of which posts may be missing, by lane and place."""
    return sorted(g for k, m in marks.items() if (g := _gap_of(k, m)) is not None)


def _of_lane(marks: dict[str, Mark], lane: str) -> dict[str, Gap]:
    """The lane's ranges in `marks` by their line's key."""
    return {k: g for k, m in marks.items() if (g := _gap_of(k, m)) is not None and g.lane == lane}


def missing(uid: str, lane: str) -> tuple[tuple[int, int], ...]:
    """The stream sequences of `lane` that count not as had (RT-6.36 step 4), ends included; ALL where a line cannot
    be read."""
    marks = read(uid)
    return ALL if GAP in marks else ranges_in(marks, lane)


def noted(uid: str, lane: str) -> tuple[tuple[int, int], ...]:
    """The ranges of `lane` whose lines can be read, whatever another line may say: what a replay hands on (RT-6.63 step 7)."""
    return ranges_in(read(uid), lane)


def ranges_in(marks: dict[str, Mark], lane: str) -> tuple[tuple[int, int], ...]:
    """`noted` of marks read already."""
    return tuple((g.low, g.high) for g in sorted(_of_lane(marks, lane).values()))


def before_start(marks: dict[str, Mark], at: int) -> bool:
    """A post created at `at` (ms) is from before the session began (born), so not for it; False where no start is kept."""
    return BORN in marks and at < marks[BORN].at - BORN_SLACK_MS


def within(ranges: Iterable[tuple[int, int]], seq: int) -> bool:
    return any(low <= seq <= high for low, high in ranges)


def gap(uid: str, lane: str, ranges: Iterable[tuple[int, int]], at: int) -> None:
    """Posts of `lane` may be missing in `ranges` (RT-6.35 step 3a), noted at `at` (ms). Called before a later post is
    handed on, so that no mark passes them first. Ranges that touch become one, and beyond GAPS_MAX the two nearest."""
    if not uid:
        return
    marks = read(uid)
    was = _of_lane(marks, lane)
    kept = _fewest([*was.values(), *(Gap(lane, low, high, at) for low, high in ranges)])
    _write(uid, {k: m for k, m in marks.items() if k not in was} | _lines(kept))


def _fewest(ranges: Iterable[Gap]) -> list[Gap]:
    """The ranges of one lane as gap() leaves them."""
    kept: list[Gap] = []
    for g in sorted(ranges):
        if kept and g.low <= kept[-1].high + 1:
            kept[-1:] = [_joined(kept[-1], g)]
        else:
            kept.append(g)
    while len(kept) > GAPS_MAX:
        i = min(range(len(kept) - 1), key=lambda i: kept[i + 1].low - kept[i].high)
        kept[i:i + 2] = [_joined(kept[i], kept[i + 1])]
    return kept


def _lines(ranges: Iterable[Gap]) -> dict[str, Mark]:
    return {f"{GAP}.{g.lane}.{g.low}": Mark(f"n1:{g.lane}:{g.high}", g.at) for g in ranges}


def _joined(a: Gap, b: Gap) -> Gap:
    return Gap(a.lane, min(a.low, b.low), max(a.high, b.high), max(a.at, b.at))


def gap_over(uid: str, lane: str, after: int, upto: int) -> bool:
    """Nothing of `lane` is missing after `after` up to `upto`: so much of its ranges ends. Whether something past
    `upto` is left."""
    marks = read(uid)
    was = _of_lane(marks, lane)
    cut = {k: g for k, g in was.items() if max(g.low, after + 1) <= min(g.high, upto)}
    if cut:
        left = [part for g in cut.values() for part in _outside(g, after, upto)]
        _write(uid, {k: m for k, m in marks.items() if k not in cut} | _lines(left))
    return any(g.high > upto for g in was.values())


def _outside(g: Gap, after: int, upto: int) -> list[Gap]:
    """What is left of `g` up to `after` and past `upto`."""
    parts = g._replace(high=min(g.high, after)), g._replace(low=max(g.low, upto + 1))
    return [p for p in parts if p.low <= p.high]


def at(uid: str, channel_id: str) -> int:
    """The create_at of the channel's newest handled post, 0 for none."""
    mark = read(uid).get(channel_id)
    return mark.at if mark else 0


def born(uid: str, started: int) -> None:
    """The session began at `started` (ms), kept once: a later server of it goes on from the first
    one's start. Called once the kept state is under the session's key."""
    marks = read(uid)
    if uid and not _settled(marks, started):
        _write(uid, {**marks, BORN: Mark("-", started)})


def _settled(marks: dict[str, Mark], started: int) -> bool:
    """No start is to be written: one is kept, or a mark is older than it, so an older version's
    session. The connection is up before born(), so this server's own marks may be there already."""
    if BORN in marks:
        return True
    return any(m.at < started - BORN_SLACK_MS for k, m in marks.items() if not k.startswith(GAP))


def _write(uid: str, marks: dict[str, Mark]) -> None:
    """A file that cannot be read now is left as it is, with the lines in it: this process goes by its own marks, and the
    next write that can brings them."""
    if _lines_in(path(uid)) is None:
        _unwritten[path(uid)] = {k: m for k, m in marks.items() if k != GAP}
        return
    text = "".join(f"{cid} {m.post_id or '-'} {m.at}\n" for cid, m in sorted(marks.items()))
    try:
        session_file.write_private(path(uid), text)
        _unwritten.pop(path(uid), None)
    except OSError as exc:  # the mark stays behind: posts count once more, none is lost
        _unwritten[path(uid)] = {k: m for k, m in marks.items() if k.startswith(GAP)}
        log.info("read watermark not written: %s", exc)


def _stored(post_id: str) -> bool:
    """What a mark keeps as its post id: a Mattermost id, a NATS post's
    `n1:<channel>:<seq>` or a direct message's `n1:@dm:<seq>` (RT-6.36: the next
    server derives its `since` from it, #213)."""
    return bool(_ID.fullmatch(post_id or "") or NATS_POST.fullmatch(post_id or "")
                or NATS_DM.fullmatch(post_id or ""))


def advance(uid: str, channel_id: str, post_id: str, created: int) -> bool:
    """Move the channel's mark to this post, if it is newer than the mark."""
    if not (uid and channel_id and _KEY.fullmatch(channel_id) and created > 0):
        return False
    post_id, created = _up_to_pin(uid, channel_id, Mark(post_id, created))
    marks = read(uid)
    if created <= marks.get(channel_id, Mark("", 0)).at:
        return False
    marks[channel_id] = Mark(post_id if _stored(post_id) else "-", created)
    _write(uid, marks)
    return True


def restart(uid: str, channel_id: str, created: int, name: str = "") -> None:
    """The channel came or went at `created` (RT-6.10 step 8, #1423): the mark moves there, and no
    post from before it, still on its way to the inbox, holds it back. `name`: of its lanes nothing is missing."""
    for lane in (name, f"hu.{name}") if name else ():
        gap_over(uid, lane, -1, sys.maxsize)
    _restarted[path(uid), channel_id] = created
    advance(uid, channel_id, "", created)
    if channel_id.endswith(NATS_LANE):  # #1807: nothing before the new start came
        marks = read(uid)
        if marks.pop(f"{FIRST}{channel_id.removesuffix(NATS_LANE)}", None) is not None:
            _write(uid, marks)


def first(uid: str, channel_id: str, post_id: str, created: int) -> None:
    """The NATS post `post_id` is the first that came over the home's NATS lane (#1807), kept once:
    a later one, or a later server's, changes nothing."""
    key = f"{FIRST}{channel_id}"
    if not (uid and _KEY.fullmatch(key) and NATS_POST.fullmatch(post_id or "") and created > 0):
        return
    marks = read(uid)
    if key not in marks:
        marks[key] = Mark(post_id, created)
        _write(uid, marks)


def _seq_at(mark: Mark | None, channel: str) -> int | None:
    """The stream sequence of the post of `channel` that a line names; None for no line and for another channel's."""
    got = NATS_POST.fullmatch(mark.post_id) if mark is not None else None
    return int(got.group("seq")) if got is not None and got.group("channel") == channel else None


def began(uid: str, channel_id: str, channel: str) -> int | None:
    """The stream sequence of the first NATS post of the home that came to the session (first()); None while it is
    not on disk or names another channel."""
    return _seq_at(read(uid).get(f"{FIRST}{channel_id}"), channel)


def reply_from(uid: str, post_id: str, newest: int) -> None:
    """The person's direct messages a reply may still answer begin at `post_id` (`n1:@dm:<seq>`), the newest of
    them at `newest` (ms; RT-6.67 step 11, #1770). Written only when it changed, and never for an older newest: a
    replay of old DMs that a process does not see to its end leaves the mark of what came later."""
    if not (uid and NATS_DM.fullmatch(post_id or "") and newest > 0):
        return
    marks = read(uid)
    if newest < marks.get(REPLY_FROM, Mark("", 0)).at:
        return
    if marks.get(REPLY_FROM) != (mark := Mark(post_id, newest)):
        marks[REPLY_FROM] = mark
        _write(uid, marks)


def handed(uid: str, channel_id: str, channel: str) -> tuple[int, int] | None:
    """The stream sequences of the home's NATS posts that came to the session (#1807): from the
    first (first()) up to its NATS lane's mark, both on disk; None while either is missing or
    names another channel."""
    marks = read(uid)
    low, high = (_seq_at(marks.get(k), channel) for k in (f"{FIRST}{channel_id}", f"{channel_id}{NATS_LANE}"))
    return (low, high) if low is not None and high is not None and low <= high else None


def pin(uid: str, post_id: str, created: int) -> bool:
    """The direct message `post_id` is left to the next server (RT-6.36 step 7): in this process the DM lane's
    mark goes up to it and no further. False when an earlier one is left already."""
    dm, key = NATS_DM.fullmatch(post_id), (path(uid), DM_LANE)
    if dm is None or key in _pinned:
        return False
    _pinned[key] = Mark(f"n1:{DM_LANE}:{int(dm.group('seq')) - 1}", created - 1)
    return True


def _up_to_pin(uid: str, channel_id: str, mark: Mark) -> Mark:
    stop = _pinned.get((path(uid), channel_id), mark)
    return stop if mark.at > stop.at else mark


def hold(uid: str, channel_id: str, created: int, post_id: str = "") -> None:
    """A post created at `created` waits unhandled: keep the mark before it. A NATS
    post keeps the sequence one before its own, `n1:<channel>:<seq-1>`, since the
    next server derives its `since` from the mark (#213): a held post then asks for
    itself again, not for the channel's whole absence. A channel without a mark gets
    one at its first NATS post (the same sequence before it), so a session killed
    before its first hand-over still leaves a cursor for the next server (#224); a
    NATS post of stream sequence 1 has none - no mark can name sequence 0 - and a
    Mattermost lane stays without a mark until its first hand-over."""
    if created <= _restarted.get((path(uid), channel_id), 0):
        return
    marks = read(uid)
    mark = marks.get(channel_id)
    parsed = NATS_POST.fullmatch(post_id or "")
    dms = NATS_DM.fullmatch(post_id or "")
    if mark is not None and mark.at < created:
        return
    if parsed is None and dms is None:
        if mark is None:
            return  # nothing to keep for a Mattermost lane before its first hand-over
        marks[channel_id] = Mark("-", created - 1)
    else:
        seq = int(parsed.group("seq")) if parsed else int(dms.group("seq"))  # type: ignore[union-attr]
        name = parsed.group("channel") if parsed else DM_LANE
        if seq <= 1:
            if mark is None:
                return  # no sequence before the stream's first message
            marks[channel_id] = Mark("-", created - 1)
        else:
            marks[channel_id] = Mark(f"n1:{name}:{seq - 1}", created - 1)
    _write(uid, marks)


def remove(uid: str) -> None:
    """Forget the marks: under the state key and under the bot id (the copy, RT-6.2 step 9)."""
    if uid:
        _unwritten.pop(path(uid), None)
        path(uid).unlink(missing_ok=True)
        (session_file.state_dir() / f"read-{uid}.env").unlink(missing_ok=True)
