"""Open asks of this bot: posts made with ask_human that wait for an answer (RT-6.11).

A human answers an ask by replying in its thread or with a reaction (👍/✅ yes,
👎/❌ no). Mattermost raises no unread counter for a reaction, so the turn hooks
and the listener would never notice one; this file tells them which posts to
look at. It lives next to the other per-bot state, asks-<uid>.env:

    ASK=<post_id> <epoch> <human> <root_id>  an open ask, whom it asks (- for
                                             nobody), the thread it is in
    SEEN=<post_id>:<user_id>:<emoji>   a reaction already handed to the agent, kept
                                       while its ask is open; <post_id> is the ask's
                                       whole id, a NATS one `n1:<channel>:<seq>` too,
                                       and a console answer's key ends `@<its seq>`;
                                       with the notice of a signed approval that ran out
                                       (RT-6.56 step 5a) also the reaction the reads show
                                       for that answer, ending `@t<its time in ms>`;
                                       it decides for a remark (an emoji that answers
                                       nothing) and where no time orders two reactions
    LAST=<post_id> <user_id> <ms> <0|1> <0|1> <ms> <answer>  that person's last word on
                                       the open ask that reached the agent: its time
                                       (a no told behind another answer: that one's + 1 ms),
                                       signed or not, from the console or not, the time
                                       of the person's last other answer (0: none), and
                                       yes, no, `choice <n>` or `withdrawn` (the person took
                                       their answer back); what is told after it
                                       goes by it (is_news); never the notice of a signed
                                       approval that ran out (RT-6.56 step 5a), which is no
                                       answer: SEEN alone; kept while the ask is open;
                                       a host before 0.133.0 skips the line and drops it
                                       when it writes the file
    COUNTED=<post_id> <user_id> …      the same fields: that person's answer that counted when
                                       it was handed over (trusted, an approver, signed where
                                       wanted, within 24 h) and stands: not taken back, no
                                       other answer of theirs since (RT-6.11 step 3)
    ANSWERED=<post_id>                 a trusted human answered it (RT-6.9): the
                                       wait is counted once, whatever comes next
    CHOSEN=<post_id> <answer>          the answer a trusted human's reaction picked,
                                       for the record on NATS (RT-6.43); kept like TITLE
    CARD=<post_id> <base64 of json>    the ask's context, recommendation, decision and
                                       where as posted, for the record on NATS (RT-6.43);
                                       kept like TITLE; never the text of a held foreign
                                       request (RT-6.63 step 6): that stays in the process
    TITLE=<post_id> <headline>         the ask's bold title: its links show it
                                       (RT-6.15 step 2); the TITLE, ANSWERS, KIND,
                                       CHOSEN, QUESTION and CARD lines of an open
                                       ask are kept, of the others those among the
                                       newest TITLES of their kind
    ANSWERS=<post_id> <base64 of json>  the answers as posted, by position: a
                                       reaction's choice or yes/no names one
                                       (RT-6.11); kept like TITLE
    QUESTION=<post_id> <human> <0|1>   a question to the home's 👑 (RT-6.25): the
                                       human asked if it does not answer in time
                                       (- once settled), whether it blocks; kept
                                       like TITLE, so an answer is known as advice
    KIND=<post_id> question            the ask's kind when ask_human made it a
                                       question (none: an approval), for the
                                       record on NATS (RT-6.43); kept like TITLE
    PINNED=<post_id>                   the host pinned keys when the ask went out: an
                                       unsigned yes never approves it, also after the
                                       pin is gone (#1397); kept while the ask is open
    SEEN=<post_id>:lapsed              the ask lapsed (RT-6.11): no answer to it counts, an earlier or a later one;
                                       a SEEN line, so a host that knows no such mark keeps it;
                                       `<post_id>:lapse-told` once the agent was told
    UNSIGNED=<post_id> <class> <level> <iat>  the ask went out needing no signature: its approval class,
                                       the level and the number of the signed setting that said so
                                       (waiver.py, RT-6.11 step 12); without the line an unsigned yes
                                       approves nothing on a host that pins keys; kept while it is open
    QUEUED=<target> <base64 of json>   an ask to <target> that waits behind an
                                       open one (RT-6.11 step 2): every field of
                                       ask_human on one line, posted when the
                                       open one is answered or resolved

The background listener (cli/choirbus-listen.sh) wakes the agent for any
reaction on an open ask that is news after the person's last word (is_news).
resolve() drops the ask and its SEEN and LAST lines. A yes approves only within APPROVAL_SEC of the ask: a later answer is
handed to the agent as expired. Asks older than MAX_AGE_SEC are forgotten.
"""

from __future__ import annotations

import base64
import contextlib
import fcntl
import functools
import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from . import a2a, askrefused, session_file, trust
from .model import MAX_CHOICES, Answer

log = logging.getLogger(__name__)
P = ParamSpec("P")
T = TypeVar("T")

MAX_AGE_SEC = 7 * 86400
# A yes approves only this long after the ask (RT-6.11): a day later the
# situation it names may have changed. Kept until MAX_AGE_SEC to say so.
APPROVAL_SEC = 86400
# An answer counts only for an ask that was put before it (RT-6.11 step 5): one whose time lies more than this
# before the ask approves nothing. The margin is for two clocks that differ (the NATS server's, Mattermost's).
BEFORE_ASK_SEC = 600
# RT-6.11 step 3: a no not told yet is told though its time is up to this many ms before its
# person's last other answer. The two times may come from two clocks (the NATS server's, and
# Mattermost's for a reaction read from the bridge's history), and a withdrawal must not be lost.
NO_SLACK_MS = 5000
# Lines of asks no longer open kept per kind (_kept_lines): an IDLE right after resolve_ask still
# links `ask <id>` by its headline (RT-6.15 step 2). Not a bound on the open asks.
TITLES = 50
# A person's last word once they took their answer back (RT-6.11 step 3): equal to no answer.
WITHDRAWN = "withdrawn"
# The lines of the answers that counted when they were handed over (takenback.counted).
COUNTED = "COUNTED"
# The SEEN marks of an ask that lapsed (RT-6.11), and that its agent was told so. Neither can be a reaction's key:
# that one goes on with the person and the emoji.
LAPSED, LAPSE_TOLD = "lapsed", "lapse-told"
LAPSED_HINT = ("no earlier answer to this ask holds for sure any more, and no later one counts: close it with "
               "resolve_ask, then ask again; if you already acted on an earlier yes, undo nothing, but base nothing "
               "further on it (RT-6.11)")
# The posts `lapse` was called for in this process, by asks file, with the time: what holds while the file cannot
# say it, and what every write of this process puts back; and those the agent was told of.
_lapsing: dict[tuple[Path, str], float] = {}
_lapse_told: set[tuple[Path, str]] = set()
# The queued asks taken out and given back (`unclaim`) that the file does not hold yet, by asks file.
_returned: dict[Path, list[dict[str, Any]]] = {}
# Asks that wait behind an open ask to the same target, per target (RT-6.11).
QUEUE_MAX = 5
# Called after every write of the file in this process: the MCP server sets it, so the
# record of its open asks on NATS goes out at once (RT-6.43 step 5). Never raises here.
on_change: Callable[[], None] | None = None


def answer_of(emoji: str) -> str | None:
    """yes / no for the agreed reaction, None for anything else (a remark only)."""
    answer = a2a.answer_of(emoji)
    return answer.value if answer else None


def choice_of(emoji: str) -> int | None:
    """The 1-based alternative a choice reaction picks, None for anything else."""
    return a2a.choice_of(emoji)


def is_answer(emoji: str) -> bool:
    """An emoji that answers an ask: yes, no or a choice; a remark answers nothing."""
    return answer_of(emoji) is not None or choice_of(emoji) is not None


def clean_answer(text: str) -> str:
    """One answer as plain text: no leading emoji mark, one line."""
    return " ".join(a2a.clean_answer_mark(str(text)).split())


def normalize_answers(answers: list[str] | str | None) -> list[str]:
    """The answers of a queued ask as a list of plain texts (RT-6.11 step 1). A
    list is cleaned entry by entry, empty ones dropped; a `str`, as an ask queued
    before 0.71.15 stored it, is free text: no answers."""
    if not isinstance(answers, list):
        return []
    return [c for c in (clean_answer(x) for x in answers) if c]


def valid_answers(answers: list[str]) -> bool:
    """None or two to four of them; anything else is no choice."""
    return len(answers) in (0, 2, 3, 4)


def marks(count: int) -> list[str]:
    """The emojis the server gives `count` answers by position: 👍 (the go) and
    👎 for two, the keycaps for three or four."""
    return a2a.answer_marks(count)


def answer_line(answers: list[str], decision: bool, *, reply: bool = True) -> str:
    """The `Answer` field's text: every answer with its own emoji, by position,
    none twice; none given, 👍 yes (to the decision) and 👎 no. `reply` False: no "or reply in this
    thread", for a card whose keycap alone counts (the server's ask of RT-6.63 step 6)."""
    alts = answers if 2 <= len(answers) <= MAX_CHOICES else []
    if alts:
        parts = [f"{m} = {a}" for m, a in zip(marks(len(alts)), alts, strict=True)]
    else:
        yes, no = a2a.answer_symbol(Answer.YES), a2a.answer_symbol(Answer.NO)
        parts = [f"{yes} = yes to the decision" if decision else f"{yes} = yes", f"{no} = no"]
    return " · ".join(parts) + (" · or reply in this thread" if reply else "")


def _path(uid: str) -> Path:
    return session_file.state_dir() / f"asks-{session_file.state_key(uid)}.env"


class Unread(OSError):
    """The asks file cannot be read; `why` the failure's type alone."""

    def __init__(self, why: str) -> None:
        super().__init__(f"the asks file cannot be read ({why})")


# (path, lines) of the one read the running thread works on (`one_read`)
_reading = threading.local()


@contextlib.contextmanager
def one_read(uid: str) -> Iterator[None]:
    """What the block reads of the asks file is one read of it, and what `_write` makes of it. Raises Unread where the
    file cannot be read: it holds nobody knows what, so nothing is judged by it and it is never written. One that is
    not there holds no ask. No await in the block."""
    before, path = getattr(_reading, "held", None), _path(uid)
    if before is not None and before[0] == path:
        yield
        return
    lines: list[str] = []
    try:
        with contextlib.suppress(FileNotFoundError):
            lines = path.read_text().splitlines()
    except (OSError, UnicodeError) as exc:
        raise Unread(type(exc).__name__) from None
    _reading.held = (path, lines)
    try:
        yield
    finally:
        _reading.held = before


def _whole_read(change: Callable[P, T]) -> Callable[P, T]:
    """A function (`uid` first) that reads the file and then writes it: `one_read`."""
    @functools.wraps(change)
    def changed(*a: P.args, **kw: P.kwargs) -> T:
        with one_read(str(a[0])):
            return change(*a, **kw)
    return changed


def _text(uid: str) -> list[str]:
    """The file's lines; none where it cannot be read, but in a block of `one_read`."""
    held, path = getattr(_reading, "held", None), _path(uid)
    if held is not None and held[0] == path:
        return list(held[1])
    try:
        return path.read_text().splitlines()
    except (OSError, UnicodeError):
        return []


def _read(uid: str) -> tuple[dict[str, float], set[str]]:
    asks, seen, _ = _read_all(uid)
    return asks, seen


def _read_all(uid: str) -> tuple[dict[str, float], set[str], dict[str, str]]:
    """Open asks with their time, the SEEN keys, and "<human> <root_id>" per ask."""
    asks: dict[str, float] = {}
    whom: dict[str, str] = {}
    seen: set[str] = set()
    now = time.time()
    for line in _text(uid):
        key, _, val = line.partition("=")
        if key == "ASK":
            parts = val.split()
            pid = parts[0] if parts else ""
            try:
                when = float(parts[1])
            except (IndexError, ValueError):
                when = now
            if pid and now - when < MAX_AGE_SEC:
                asks[pid] = when
                if len(parts) > 2:
                    whom[pid] = " ".join(parts[2:4])
        elif key == "SEEN" and val:
            seen.add(val)
    return asks, seen, whom


def _lines(uid: str, key: str) -> list[str]:
    return [v for k, _, v in (line.partition("=") for line in _text(uid)) if k == key and v]


def _read_answered(uid: str) -> set[str]:
    return set(_lines(uid, "ANSWERED")) - lapsed_asks(uid)


def lapsed_asks(uid: str) -> set[str]:
    """The open asks that lapsed (RT-6.11)."""
    asks, seen, whom = _read_all(uid)
    return _lapsed_of(uid, asks, seen, whom)


def _lapsed_of(uid: str, asks: dict[str, float], seen: set[str], whom: dict[str, str]) -> set[str]:
    """Those of `asks` that lapsed: by their mark in `seen`, or by this process's word (_lapsing) on the ask itself or
    on the thread it was posted in before."""
    path = _path(uid)
    return {pid for pid, at in asks.items()
            if f"{pid}:{LAPSED}" in seen or (path, pid) in _lapsing
            or at <= _lapsing.get((path, whom.get(pid, "").partition(" ")[2]), -1.0)}


def _lapse_marks(gone: set[str]) -> set[str]:
    return {f"{pid}:{LAPSED}" for pid in gone}


def lapsed(uid: str, post_id: str) -> bool:
    """Whether that ask lapsed; in the process that said so also once it is closed."""
    return (_path(uid), post_id) in _lapsing or post_id in lapsed_asks(uid)


def over(uid: str, post_id: str) -> str:
    """Why no yes to an ask counts that is `expired`."""
    return LAPSED if lapsed(uid, post_id) else "is more than 24 h old"


def readable(uid: str) -> bool:
    """Whether the asks file can be read; one that is not there holds no ask."""
    try:
        must_read(uid)
    except (OSError, UnicodeError):
        return False
    return True


def must_read(uid: str) -> None:
    """Raises where the asks file cannot be read (OSError, UnicodeError): nobody knows then whether an ask is open."""
    with contextlib.suppress(FileNotFoundError):  # holds no ask
        _path(uid).read_text()


def lapse(uid: str, post_id: str, now: float) -> bool:
    """The asks open at `now` that are the post `post_id`, or in its thread, lapse (RT-6.11, RT-6.65 step 4): from now
    on in this process, whatever the file says. Whether the file says so too; else the caller tries again."""
    _lapsing[(_path(uid), post_id)] = max(now, _lapsing.get((_path(uid), post_id), 0.0))
    try:
        with one_read(uid):
            asks, seen, whom = _read_all(uid)
            marks = _lapse_marks(_lapsed_of(uid, asks, seen, whom))
            if marks <= seen:
                return True
            _write(uid, asks, seen, whom)
    except OSError:
        return False
    return marks <= _read(uid)[1]


def lapses_untold(uid: str) -> list[tuple[str, bool]]:
    """The lapsed asks the agent was not told of, oldest first, each with True, without the server's ask for `/clear`
    (RT-6.68); while the file cannot be read, the posts `lapse` was called for, each with False: nobody knows whether
    an ask is open there."""
    path = _path(uid)
    if not readable(uid):
        return [(pid, False) for (where, pid) in _lapsing if where == path and (path, pid) not in _lapse_told]
    asks, seen, whom = _read_all(uid)
    return [(pid, True) for pid in sorted(_lapsed_of(uid, asks, seen, whom), key=lambda p: asks[p])
            if f"{pid}:{LAPSE_TOLD}" not in seen and (path, pid) not in _lapse_told and not is_reset(uid, pid)]


def lapse_told(uid: str, post_id: str) -> None:
    """The agent was told that the ask lapsed: once per ask, also after a restart."""
    _lapse_told.add((_path(uid), post_id))
    with contextlib.suppress(OSError), one_read(uid):  # this process knows it all the same
        asks, seen = _read(uid)
        if post_id in asks:
            _write(uid, asks, seen | {f"{post_id}:{LAPSE_TOLD}"})


def _read_pinned(uid: str) -> set[str]:
    """The asks that went out while the host pinned keys (#1397). A file of a host before 0.132.0 names none."""
    return {v.strip() for v in _lines(uid, "PINNED")}


def _pinned_lines(uid: str, new: str, asks: dict[str, float]) -> list[str]:
    """The PINNED lines of the open `asks`, `new` ('' for none) among them: every one, never cut to the
    newest TITLES, since a lost one would let an unsigned yes approve (#1397)."""
    return [f"PINNED={p}" for p in sorted(_read_pinned(uid) | {new}) if p in asks]


def _kept_lines(key: str, values: dict[str, str], asks: dict[str, float]) -> list[str]:
    """The `key` lines of `values`, in order: that of every open ask of `asks`, however many newer ones there are,
    and of the others those among the newest TITLES. An ask stays open MAX_AGE_SEC at most, which bounds the open
    ones."""
    newest = set(list(values)[-TITLES:])
    return [f"{key}={p} {v}" for p, v in values.items() if p in asks or p in newest]


def unsigned_enough(uid: str) -> dict[str, str]:
    """The asks that went out needing no signature (RT-6.11 step 12): post id -> what waiver.kept wrote. A file
    of a host before 0.132.0, and one it wrote since, names none."""
    return {pid: rest for pid, _, rest in (v.partition(" ") for v in _lines(uid, "UNSIGNED"))}


def _unsigned_lines(uid: str, new: dict[str, str] | None, asks: dict[str, float]) -> list[str]:
    """The UNSIGNED lines of the open `asks`, those of `new` with a value among them; an ask in `new` without
    one loses the line it had (a number used again after a stream reset)."""
    return [f"UNSIGNED={p} {v}" for p, v in (unsigned_enough(uid) | (new or {})).items() if v and p in asks]


def titles(uid: str) -> dict[str, str]:
    """The headline of each open ask that has one, and of the others among the
    newest TITLES (RT-6.11 step 1, RT-6.15 step 2), oldest first."""
    out = {}
    for v in _lines(uid, "TITLE"):
        pid, _, title = v.partition(" ")
        if title.strip():
            out[pid] = title.strip()
    return out


def answers_of(uid: str, post_id: str) -> list[str]:
    """The answers an ask was posted with, in order (RT-6.11); empty when it
    had none or is forgotten."""
    for v in reversed(_lines(uid, "ANSWERS")):
        pid, _, blob = v.partition(" ")
        if pid == post_id:
            return _decoded(blob)
    return []


def _decoded(blob: str) -> list[str]:
    try:
        data = json.loads(base64.b64decode(blob))
    except (ValueError, TypeError):
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


def _all_answers(uid: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for v in _lines(uid, "ANSWERS"):
        pid, _, blob = v.partition(" ")
        out.pop(pid, None)
        out[pid] = blob
    return out


def kinds(uid: str) -> dict[str, str]:
    """The asks ask_human made questions (RT-6.43): post id -> "question"."""
    out: dict[str, str] = {}
    for v in _lines(uid, "KIND"):
        pid, _, kind = v.partition(" ")
        out.pop(pid, None)
        out[pid] = kind.strip()
    return out


def chosen_answers(uid: str) -> dict[str, str]:
    """The answer a trusted human's reaction picked, per ask (the record on NATS); none of a lapsed one."""
    out: dict[str, str] = {}
    gone = lapsed_asks(uid)
    for v in _lines(uid, "CHOSEN"):
        pid, _, word = v.partition(" ")
        if word.strip() and pid not in gone:
            out.pop(pid, None)
            out[pid] = word.strip()
    return out


CARD_PARTS = ("context", "recommendation", "decision", "where")
CARD_PART_MAX = 16_000  # characters of one part kept in the file: the full card's bound (#667 part 2)


def _all_cards(uid: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for v in _lines(uid, "CARD"):
        pid, _, blob = v.partition(" ")
        out.pop(pid, None)
        out[pid] = blob
    return out


# The CARD line's mark that its parts are the ask's whole wording, written by 0.113.0 and later
# (#667 part 2's review): an entry of an earlier release kept each part cut at 2000 characters, so
# its full card is none. A reader before 0.113.0 reads CARD_PARTS alone and skips it.
FULL_MARK = "full"


# The contexts of the server's asks for held foreign requests that carry the request's text, by the ask's id: in this
# process alone, since the agent's shell can read the file (RT-6.63 step 6). Another process, or this session's next,
# finds the CARD line without FULL_MARK, so it publishes no full card and takes no hash from the shortened one.
_whole: dict[str, str] = {}
WHOLE_MAX = 16  # at most three such asks are open per agent (foreignopenask.ASKS_MAX)


def _kept_card(post_id: str, parts: dict[str, str]) -> dict[str, str]:
    """The CARD line's fields: `parts` and FULL_MARK, or for an ask whose mark carries a held request's text the parts
    without it, unmarked, the whole context kept in `_whole`."""
    if parts.get("scope") == FOREIGN_SCOPE and (whole := parts.get("context", "")):
        from . import foreignmark  # late: a hook reads this module without the signatures' library

        stored = foreignmark.stored_context(whole)
        if stored != whole:
            _whole[post_id] = whole
            while len(_whole) > WHOLE_MAX:
                _whole.pop(next(iter(_whole)))
            return parts | {"context": stored}
    return parts | {FULL_MARK: "1"}


def card_full(blob: str) -> bool:
    """Whether a CARD line holds the ask's whole wording (FULL_MARK)."""
    try:
        data = json.loads(base64.b64decode(blob))
    except (ValueError, TypeError):
        return False
    return isinstance(data, dict) and data.get(FULL_MARK) == "1"


TYPED_KEYS = ("class", "action", "object", "scope")  # ADR-021: beside CARD_PARTS in the CARD line


def typed_of(blob: str) -> dict[str, str]:
    """An ask's class and typed action from its CARD line ({} for an unclassed ask, one of a
    server before 0.125.0). A reader before 0.125.0 reads CARD_PARTS alone and skips these."""
    try:
        data = json.loads(base64.b64decode(blob))
    except (ValueError, TypeError):
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("class"), str) or not data["class"]:
        return {}
    return {k: v if isinstance(v := data.get(k), str) else "" for k in TYPED_KEYS}


def go_no_go(uid: str, post_id: str) -> bool:
    """Whether an ask's stored answers are exactly go and no-go, so that its second answer (👎) is a
    plain refusal (ADR-021 point 4); an ask with other alternatives is not."""
    return go_no_go_of(answers_of(uid, post_id))


def go_no_go_of(answers: list[str]) -> bool:
    return [a.strip().lower() for a in answers] == ["go", "no-go"]


def typed_class(uid: str, post_id: str) -> str:
    """The class (ADR-021) of an open ask of this bot, '' for an unclassed one."""
    return typed_of(_all_cards(uid).get(post_id, "")).get("class", "")


def card_of(blob: str) -> dict[str, str]:
    """An ask's card parts from its CARD line (CARD_PARTS, '' for a missing one); all ''
    for a line that is no card."""
    try:
        data = json.loads(base64.b64decode(blob))
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict):
        data = {}
    return {k: v if isinstance(v := data.get(k), str) else "" for k in CARD_PARTS}


def card(uid: str, post_id: str) -> dict[str, str]:
    """The card parts an ask was posted with (CARD_PARTS), all '' when none are kept."""
    return card_of(_all_cards(uid).get(post_id, ""))


def signed_decision(uid: str, post_id: str) -> str:
    """The decision of this bot's own ask as its full card carries it, and so as an approval
    signs it (natsbus.card_block, #1692): what the agent reads and runs, never the post's form.
    '' when the file does not keep the ask's whole wording."""
    blob = _all_cards(uid).get(post_id, "")
    if not (card_full(blob) or post_id in _whole):
        return ""
    from . import natsbus  # late: a hook reads this module without the NATS client

    return natsbus.card_block(card_of(blob)["decision"], natsbus._UNBOUNDED) or ""


def questions(uid: str) -> dict[str, str]:
    """The questions to the 👑 (RT-6.25) the file keeps, open or not: "<human> <0|1>"
    each, oldest first."""
    out = {}
    for v in _lines(uid, "QUESTION"):
        pid, _, rest = v.partition(" ")
        out[pid] = " ".join(rest.split())
    return out


@_whole_read
def _write(uid: str, asks: dict[str, float], seen: set[str],
           whom: dict[str, str] | None = None, done: set[str] | None = None,
           title: dict[str, str] | None = None, question: dict[str, str] | None = None,
           answers: dict[str, str] | None = None,
           queue: list[dict[str, Any]] | None = None, kind: dict[str, str] | None = None,
           chosen: dict[str, str] | None = None, card: dict[str, str] | None = None,
           pinned: str = "", unsigned: dict[str, str] | None = None,
           last: dict[tuple[str, str], Word] | None = None,
           counted: dict[tuple[str, str], Word] | None = None) -> None:
    """The file written whole. Raises Unread, and writes nothing, where it cannot be read: what is kept of the other
    asks would be lost."""
    if whom is None:
        whom = _read_all(uid)[2]
    if done is None:
        done = _read_answered(uid)
    heads = titles(uid)
    for pid, head in (title or {}).items():
        heads.pop(pid, None)
        heads[pid] = head
    ans = _all_answers(uid)
    for pid, blob in (answers or {}).items():
        ans.pop(pid, None)
        ans[pid] = blob
    ks = kinds(uid)
    for pid, val in (kind or {}).items():
        ks.pop(pid, None)
        ks[pid] = val
    picks = chosen_answers(uid)
    for pid, val in (chosen or {}).items():
        picks.pop(pid, None)
        picks[pid] = val  # "": taken back (takenback.reopened); chosen_answers skips it, the next write drops it
    cards = _all_cards(uid)
    for pid, blob in (card or {}).items():
        cards.pop(pid, None)
        cards[pid] = blob
    qs = questions(uid)
    for pid, val in (question or {}).items():
        qs.pop(pid, None)
        qs[pid] = val
    seen = _of_open_asks(seen, asks) | _lapse_marks(_lapsed_of(uid, asks, seen, whom))  # RT-6.11: in every write
    lines = [f"ASK={pid} {int(at)} {whom[pid]}".rstrip() if pid in whom
             else f"ASK={pid} {int(at)}" for pid, at in asks.items()]
    lines += [f"SEEN={s}" for s in sorted(seen)]
    lines += [f"ANSWERED={p}" for p in sorted(done) if p in asks]
    lines += _pinned_lines(uid, pinned, asks) + _unsigned_lines(uid, unsigned, asks)
    lines += _word_lines(uid, "LAST", last, asks) + _word_lines(uid, COUNTED, counted, asks)
    for name, values in (("TITLE", heads), ("ANSWERS", ans), ("QUESTION", qs), ("KIND", ks), ("CHOSEN", picks),
                         ("CARD", cards)):
        lines += _kept_lines(name, values, asks)
    lines += [f"QUEUED={e['target']} " + base64.b64encode(json.dumps(e).encode()).decode()
              for e in (queued(uid) if queue is None else queue)]
    path = _path(uid)
    if not lines:
        path.unlink(missing_ok=True)
    else:
        session_file.write_private(path, "\n".join(lines) + "\n")
    _reading.held = (path, lines)
    _returned.pop(path, None)  # the queue written holds them (`queued`)
    if on_change is not None:
        try:
            on_change()
        except Exception:  # noqa: BLE001 — a record on NATS never fails a write here
            pass


def open_asks(uid: str) -> list[str]:
    return list(_read(uid)[0])


def waiting(uid: str) -> list[tuple[str, float, str, str]]:
    """Asks to a human no trusted human has answered yet (RT-6.19): post id,
    when, the human, the thread root ('' for a top-level ask). A permission
    prompt names no human here and is left out, and so is a question to the
    👑 (RT-6.25: its server asks the human after the wait instead), and the server's ask for
    `/clear`, which gets no reminder (RT-6.68)."""
    done = _read_answered(uid)
    return [a for a in open_to_people(uid) if a[0] not in done and not is_reset(uid, a[0])]


def open_to_people(uid: str) -> list[tuple[str, float, str, str]]:
    """The open asks to a human as `waiting` gives them, and those answered already: until the ask is closed
    the person may still take the answer back or change it (RT-6.11 step 3). A lapsed one waits for no answer."""
    asks, seen, whom = _read_all(uid)
    routed = questions(uid).keys() | _lapsed_of(uid, asks, seen, whom)
    out = []
    for pid, at in asks.items():
        human, _, root = whom.get(pid, "").partition(" ")
        if human and human != "-" and pid not in routed:
            out.append((pid, at, human, root))
    return out


def is_open(uid: str, post_id: str) -> bool:
    return post_id in _read(uid)[0]


def _card_parts(card: dict[str, str] | None, typed: dict[str, str] | None) -> dict[str, str]:
    """The CARD line's parts: CARD_PARTS cut to their bound, the empty ones left out, then the class
    and typed action (TYPED_KEYS) of a classed ask."""
    parts = {k: v[:CARD_PART_MAX] for k, v in (card or {}).items() if k in CARD_PARTS and v.strip()}
    if typed and typed.get("class"):
        parts |= {k: typed.get(k, "")[:CARD_PART_MAX] for k in TYPED_KEYS}
    return parts


@_whole_read
def add(uid: str, post_id: str, human: str = "", root_id: str = "", title: str = "",
        *, question: str = "", blocking: bool = False,
        answers: list[str] | None = None, kind: str = "", at: float = 0,
        card: dict[str, str] | None = None, typed: dict[str, str] | None = None,
        pinned: bool = False, unsigned: str = "") -> None:
    """An open ask to `human`; with question, a question to the 👑 `human`
    that falls back to the human `question` names (RT-6.25). kind: ask_human's
    (`question` is kept, an approval needs no line); at: the post's server time
    (default now); card: its context, recommendation, decision and where as
    posted (CARD_PARTS, the empty ones left out), for the record on NATS; typed: its class
    and typed action (TYPED_KEYS, ADR-021), kept in the CARD line; pinned: whether the host pinned
    keys as the ask went out (PINNED, #1397), noted too when it pins them now; unsigned: that it
    needs no signature (waiver.kept, UNSIGNED), "" for an ask that does."""
    # cut here already, so the file stays small; the record cuts to its own bounds
    parts = _card_parts(card, typed)
    asks, seen, whom = _read_all(uid)
    asks[post_id] = at or time.time()
    if human or root_id:
        whom[post_id] = f"{human.lower() or '-'} {root_id}".rstrip()
    _write(uid, asks, seen, whom, title={post_id: " ".join(title.split())} if title.strip() else None,
           question={post_id: f"{question.lower()} {int(blocking)}"} if question else None,
           answers={post_id: base64.b64encode(json.dumps(answers).encode()).decode()}
           if answers else None,
           kind={post_id: "question"} if kind == "question" else None,
           # UTF-8 before base64, not \u escapes (#667 part 2): a 16 000-character part in CJK
           # would be some 96 KB escaped; every reader since 0.103.0 json-loads the decoded bytes
           # FULL_MARK: written by a release that keeps the whole wording (#667 part 2)
           card={post_id: base64.b64encode(json.dumps(_kept_card(post_id, parts), ensure_ascii=False)
                                           .encode()).decode()}
           if parts else None,
           pinned=post_id if pinned or trust.pinned() else "", unsigned={post_id: unsigned})


def records(uid: str) -> list[tuple[str, int, str, str, str, bool, dict[str, Any]]]:
    """The open asks to someone, for the record on NATS (RT-6.43 step 5), oldest first: post
    id, when (seconds), the asked name ('' for none), the title, the kind (`approval` or
    `question`), whether a trusted human answered it, and its card: CARD_PARTS ('' for a
    missing one), `answers` as posted and `chosen`, the one a reaction picked ('' for none
    or a reply). A permission prompt, which names no one here, is left out."""
    asks, _, whom = _read_all(uid)
    done = _read_answered(uid)
    heads = titles(uid)
    ks = kinds(uid)
    picks = chosen_answers(uid)
    cards = _all_cards(uid)
    out = []
    for pid, at in sorted(asks.items(), key=lambda kv: kv[1]):
        if pid not in whom:
            continue
        human = whom[pid].split(" ")[0]
        card: dict[str, Any] = card_of(cards.get(pid, "")) | typed_of(cards.get(pid, ""))
        # whole: a card this release wrote, or none at all (the ask had no parts to cut)
        card |= {"answers": answers_of(uid, pid), "chosen": picks.get(pid, ""),
                 "full": pid not in cards or card_full(cards[pid])}
        if pid in _whole:
            card |= {"context": _whole[pid], "full": True}
        out.append((pid, int(at), "" if human == "-" else human, heads.get(pid, ""),
                    ks.get(pid) or "approval", pid in done, card))
    return out


def questions_open(uid: str) -> list[tuple[str, float, str, str]]:
    """Open questions to the 👑 not yet settled nor lapsed (RT-6.25 step 6): post id,
    when, the 👑, the human to ask if it does not answer."""
    asks, seen, whom = _read_all(uid)
    waits = asks.keys() - _lapsed_of(uid, asks, seen, whom)
    out = []
    for pid, val in questions(uid).items():
        human = val.split(" ")[0] if val else "-"
        if pid in waits and human != "-":
            out.append((pid, asks[pid], whom.get(pid, "").split(" ")[0], human))
    return out


@_whole_read
def question_settled(uid: str, post_id: str) -> None:
    """The 👑 or a trusted human answered: no human is asked for it."""
    asks, seen = _read(uid)
    blocking = questions(uid).get(post_id, "- 0").split(" ")[-1]
    _write(uid, asks, seen, question={post_id: f"- {blocking}"})


FOREIGN_SCOPE = "foreign_request/1"  # foreignmark.MARK_SCOPE: the server's ask for a held foreign request
RESET_SCOPE = "context_reset/1"  # the server's ask for `/clear` (RT-6.68)
RESET_TITLE = 'Please type /clear in my terminal, then "continue".'  # its title, all a record says of it
SERVER_SCOPES = (FOREIGN_SCOPE, RESET_SCOPE)  # asks the server posts on its own: in no queue of the agent's


def is_foreign(uid: str, post_id: str) -> bool:
    """Whether `post_id` is the server's ask for a held foreign request (RT-6.63 step 6), by its card's scope:
    its answers are the server's, never the agent's (they never reach the model, `resolve_ask` refuses it)."""
    return typed_of(_all_cards(uid).get(post_id, "")).get("scope") == FOREIGN_SCOPE


def is_reset(uid: str, post_id: str) -> bool:
    """Whether `post_id` is the server's ask for `/clear` (RT-6.68): no answer to it approves anything."""
    return typed_of(_all_cards(uid).get(post_id, "")).get("scope") == RESET_SCOPE


def has_card(uid: str, post_id: str) -> bool:
    """Whether this session holds the card of the ask `post_id`, so knows what it asks."""
    return post_id in _all_cards(uid)


def is_server(uid: str, post_id: str) -> bool:
    """An ask the server posted on its own (RT-6.63, RT-6.68), not one the agent asked."""
    return typed_of(_all_cards(uid).get(post_id, "")).get("scope") in SERVER_SCOPES


def agent_asks(uid: str) -> list[str]:
    """The open asks without the server's ask for `/clear` (RT-6.68): its answers wake nobody."""
    return [pid for pid in open_asks(uid) if not is_reset(uid, pid)]


def open_to(uid: str, human: str) -> list[str]:
    """Open asks of this bot to that human: one at a time (RT-6.11). The server's own asks (held foreign requests,
    `/clear`) stand apart (RT-6.63 step 6, RT-6.68): they hold no ask of the agent back."""
    asks, _, whom = _read_all(uid)
    to = [pid for pid in asks if whom.get(pid, "").split(" ")[0] == human.lower()]
    if not to:
        return to
    cards = _all_cards(uid)
    return [pid for pid in to if typed_of(cards.get(pid, "")).get("scope") not in SERVER_SCOPES]


def expired(uid: str, post_id: str, at: float = 0, *, thread: bool = False) -> bool:
    """An answer given at `at` (default now) to that open ask — with thread, to
    the asks in the thread with that root — comes too late to approve (RT-6.11): 24 h after it, or it lapsed.
    Nor does an answer whose own time `at` lies more than BEFORE_ASK_SEC before the ask: an answer counts only for
    an ask that was put before it. Without a time (`at` 0) it is judged by now alone."""
    if (_path(uid), post_id) in _lapsing and not readable(uid):
        return True
    asks, seen, whom = _read_all(uid)
    when = at or time.time()
    gone = _lapsed_of(uid, asks, seen, whom)
    hits = [pid in gone or when - t >= APPROVAL_SEC or _before(at, t)
            for pid, t in asks.items() if _meant(whom, pid, post_id, thread)]
    return bool(hits) and all(hits)


def _before(at: float, asked: float) -> bool:
    """Whether an answer of the time `at` was given before the ask of `asked` was put, the clocks' margin left out;
    no for an answer without a time."""
    return bool(at) and asked - at > BEFORE_ASK_SEC


def _meant(whom: Mapping[str, str], pid: str, post_id: str, thread: bool) -> bool:
    """Whether the open ask `pid` is the post `post_id` or, with `thread`, in the thread with that root."""
    return pid == post_id or (thread and whom.get(pid, "").split(" ")[1:] == [post_id])


def approval_open(uid: str, post_id: str, *, thread: bool = False) -> bool:
    """Whether `post_id` is an open ask of this bot that asks for an approval (not a question,
    RT-6.25), or, with thread, whether the thread with that root holds one: the asks an
    unsigned answer approves nothing of on a pinned host (ADR-022 point 5, RT-6.52)."""
    asks, _, whom = _read_all(uid)
    ks = kinds(uid)
    cards = _all_cards(uid)
    return any(_approval(pid, ks, cards)
               for pid in asks
               if pid in whom and (pid == post_id or (thread and whom[pid].split(" ")[1:] == [post_id])))


def holds(uid: str, ask: str, person: str, ended: Collection[str], *, ends: bool) -> bool:
    """RT-6.65 step 4: whether the agent holds an answer of `person` on the open ask that is none of `ended`: by their
    last word that reached it, without one by the SEEN keys of their answers. An ask answered with no word of theirs
    standing was answered by a reply, of theirs for all the file says; for an answer in its place (not one that
    `ends` it) only where no reaction of anyone's counted."""
    last = last_words(uid).get((ask, person))
    if last is not None and last.answer != WITHDRAWN:
        return last.answer not in ended
    if last is None and _heard(uid, ask, person) - set(ended):
        return True
    return ask in _read_answered(uid) and (ends or ask not in {pid for pid, _ in last_words(uid, COUNTED)})


def held_by(uid: str, ask: str, told: Mapping[str, str]) -> dict[str, bool]:
    """RT-6.65 step 4: the people whose answer to the open ask the agent holds, no refusal and not taken back, each with
    whether it counted: by the last word this process `told` of them, else as `holds` knows it. "" for one given as a
    reply, which names nobody."""
    none = {WITHDRAWN, *noes(uid, ask)}
    said = _said_on(uid, ask) | {who: {a} for who, a in told.items()}
    counted = {who for pid, who in last_words(uid, COUNTED) if pid == ask}
    out = {who: who in counted for who, answers in said.items() if answers - none}
    return out | ({"": True} if ask in _read_answered(uid) and not counted else {})


def _said_on(uid: str, ask: str) -> dict[str, set[str]]:
    """What the people said on the ask as the file knows it: each one's last word, without one their `_heard`."""
    start = f"{ask}:"
    said = {who: {w.answer} for (pid, who), w in last_words(uid).items() if pid == ask}
    seen = {s.removeprefix(start).rpartition(":")[0] for s in _read(uid)[1] if s.startswith(start)}
    return said | {who: _heard(uid, ask, who) for who in seen - said.keys()}


def _heard(uid: str, ask: str, person: str) -> set[str]:
    """The answers of `person` to `ask` whose SEEN keys say that they reached the agent. A notice's own key
    (`@notice<seq>`) and a read's (`@t<ms>`) say only that a notice or a thumb was handed over (#1881, RT-6.56 steps
    5a and 5b), never that the agent holds an answer: a refused signature is no answer, and a later no ends nothing
    of it."""
    start = seen_key(ask, person, "")
    words = (word_of(s.removeprefix(start).partition("@")[0], 1) for s in _read(uid)[1]
             if s.startswith(start) and not _no_answer_key(s, start))
    return {w.answer for w in words if w is not None}


def _no_answer_key(key: str, start: str) -> bool:
    """Whether the SEEN `key` of the ask and person of `start` is no answer the agent holds (#1881): a notice's
    `@notice<seq>` or a read's `@t<ms>`, where a console answer's own key is `@<seq>`, all digits."""
    tail = key.removeprefix(start).partition("@")[2]
    return tail.startswith("notice") or (tail.startswith("t") and tail[1:].isdigit())


def in_thread(uid: str, root: str) -> list[str]:
    """The open asks to someone in the thread with that root: the ask itself, and before 0.56.0 others too."""
    asks, _, whom = _read_all(uid)
    return [pid for pid in asks if pid in whom and root in (pid, *whom[pid].split(" ")[1:])]


def open_on(uid: str, post_id: str, now: float) -> bool:
    """Whether an ask that is open, under 24 h (APPROVAL_SEC) at `now` and not lapsed is the post `post_id` or in its
    thread; so it is said, too, where the file cannot be read, until `lapse` was called for the post."""
    if not readable(uid):
        return (_path(uid), post_id) not in _lapsing
    asks, seen, whom = _read_all(uid)
    gone = _lapsed_of(uid, asks, seen, whom)
    return any(now - at < APPROVAL_SEC and pid not in gone and post_id in (pid, *whom.get(pid, "").split(" ")[1:])
               for pid, at in asks.items())


def wants_signature(uid: str, post_id: str, *, thread: bool = False) -> bool:
    """Whether an unsigned yes to that open ask approves nothing: the host pins keys now, or it did when
    the ask went out (sent_pinned)."""
    return trust.pinned() or sent_pinned(uid, post_id, thread=thread)


def approval_or_gone(uid: str, post_id: str) -> bool:
    """approval_open, also for an ask this session holds no longer (#1596): the file keeps the
    kind and the card (its class) of the newest TITLES asks past resolve. One it says nothing
    about is taken for an approval."""
    if not _approval(post_id, kinds(uid), _all_cards(uid)):
        return False
    return post_id not in _read_all(uid)[0] or approval_open(uid, post_id)


def sent_pinned(uid: str, post_id: str, *, thread: bool = False) -> bool:
    """Whether the open ask `post_id`, or, with thread, one in the thread with that root, went out while
    the host pinned keys (#1397): an unsigned yes to it approves nothing, whatever the host pins now."""
    asks, _, whom = _read_all(uid)
    return any(pid == post_id or (thread and whom.get(pid, "").split(" ")[1:] == [post_id])
               for pid in _read_pinned(uid) if pid in asks)


def held_asks(uid: str) -> dict[str, bool]:
    """The asks this session holds open (#1293, RT-6.52): on a pinned host its open asks for
    an approval that no answer it counted has settled, else those of them that went out while it
    pinned (#1397). Its own file is the authority there:
    the chat shows a trusted human's 👍, but an unsigned one approves nothing and is never
    noted as the answer, so the chat alone would close the ask. Post id -> whether a plain 👎
    in the chat still closes it: a refusal needs no signature (ADR-021 point 4) on an ask with
    no answers of its own or exactly go / no-go. An ask an answer was taken back on (RT-6.11 step 3,
    _reopened) is held too, by nothing the chat shows: a reaction that stands there from before is no
    answer any more, a new one counts once it is handed over. None without a bot id (`uid` "").

    Also every open ask of the server's for a held foreign request (is_foreign): only an answer
    that counts closes it, with the server's ✅ (RT-6.63 step 7), never the chat alone. And every lapsed one: no
    answer closes it."""
    if not uid:
        return {}
    asks, _, whom = _read_all(uid)
    foreign = {pid: False for pid in asks if is_foreign(uid, pid)}
    back = dict.fromkeys(_reopened(uid, asks) | lapsed_asks(uid), False)
    if not trust.pinned():
        then = _read_pinned(uid)
        asks = {pid: at for pid, at in asks.items() if pid in then}
    done, ks, cards, stored = _read_answered(uid), kinds(uid), _all_cards(uid), _all_answers(uid)
    approvals = {pid: _plain_no(_decoded(stored.get(pid, ""))) for pid in asks
                 if pid in whom and pid not in done and _approval(pid, ks, cards)}
    return foreign | approvals | back


def _reopened(uid: str, asks: Iterable[str]) -> set[str]:
    """Those of the open `asks` that wait for an answer and on which a person's last word is that they
    took theirs back (RT-6.11 step 3)."""
    back = {ask for (ask, _), w in last_words(uid).items() if w.answer == WITHDRAWN}
    return back.intersection(asks) - _read_answered(uid)


def refuses(uid: str, post_id: str) -> bool:
    """Whether a no to that ask is a refusal; of exactly two answers other than go and no-go it picks the second."""
    answers = answers_of(uid, post_id)
    return len(answers) != 2 or go_no_go_of(answers)


def _servers_own(uid: str, post_id: str) -> bool:
    """`is_foreign`, and of an ask whose card is gone from the file whether a held request's entry names it. While the
    store cannot tell it is taken as the agent's: its third answer may be a go."""
    if typed_of(_all_cards(uid).get(post_id, "")):
        return is_foreign(uid, post_id)
    from . import foreignhold, foreignopenask  # late: a hook reads this module without the signatures' library
    try:
        return foreignopenask.entry_of_ask(uid, post_id) is not None
    except foreignhold.Busy:
        return False


def noes(uid: str, post_id: str) -> frozenset[str]:
    """The words that are a no to that ask: 👎 where it `refuses`; 3️⃣ too on the server's own for a held request, 2️⃣
    where the ask offers go and no-go, nothing, or the file does not say what."""
    if not refuses(uid, post_id):
        return frozenset()
    if _servers_own(uid, post_id):
        return frozenset({"no", "choice 3"})
    return frozenset({"no", "choice 2"} if len(answers_of(uid, post_id)) in (0, 2) else {"no"})


def _plain_no(answers: list[str]) -> bool:
    return not answers or go_no_go_of(answers)


def _approval(pid: str, ks: dict[str, str], cards: dict[str, str]) -> bool:
    """An ask for an approval: no question (RT-6.25), no class `approach`."""
    return ks.get(pid) != "question" and typed_of(cards.get(pid, "")).get("class") != "approach"


def takes_remark_answer(uid: str, post_id: str) -> bool:
    """Whether a console remark ends the wait of `post_id` (RT-6.11 step 14): a question ask of class
    approach or none. An ask for an approval stays open, and so does every ask where the file cannot be read: the kind
    and the card come from one read (`one_read`)."""
    if not uid:
        return False
    try:
        with one_read(uid):
            if kinds(uid).get(post_id) != "question":
                return False
            return typed_of(_all_cards(uid).get(post_id, "")).get("class", "") in ("", "approach")
    except Unread:
        return False


@_whole_read
def answered(uid: str, post_id: str, at: float = 0, *, thread: bool = False,
             chosen: str = "") -> tuple[str, int] | None:
    """A trusted human's answer at `at` (default now) to an ask_human ask: with
    thread, to the asks in the thread with that root. Returns the ask and how
    many seconds it waited, once per ask (RT-6.9); None for a later answer, and
    for a post that is no ask of an agent to a human (a permission prompt, RT-6.13).
    chosen: the answer a reaction picked, kept for the record on NATS. A lapsed ask is answered by nothing."""
    asks, seen, whom = _read_all(uid)
    done = _read_answered(uid)
    word = {} if not chosen.strip() else {"": " ".join(chosen.split())}
    every = sorted((asks[pid], pid) for pid in asks.keys() - _lapsed_of(uid, asks, seen, whom)
                   if pid in whom
                   and (pid == post_id or (thread and whom[pid].split(" ")[1:] == [post_id])))
    hits = [h for h in every if h[1] not in done]
    if not hits:
        # an ask answered before: a later reaction changes the chosen word (the last wins)
        if word and every:
            _write(uid, asks, seen, whom, done, chosen={every[0][1]: word[""]})
        return None
    t, pid = hits[0]
    _write(uid, asks, seen, whom, done | {pid}, chosen={pid: word[""]} if word else None)
    return pid, max(0, round((at or time.time()) - t))


def seen_key(post_id: str, user_id: str, emoji: str) -> str:
    return f"{post_id}:{user_id}:{emoji}"


def notice_key(post_id: str, user_id: str, emoji: str, seq: int) -> str:
    """The SEEN key of the notice of a refused console answer (RT-6.56 step 5b, #1881): its own, apart from the
    answer's `@{seq}`, since the refusal may pass — its keys counted again, its `iat-future` gone — and a later read
    then tells the answer, which counts: it must not look seen. The notice still comes once: this key is one message
    of the stream. An `expired` notice (step 5a) keeps the answer's own key: no time brings that signature back."""
    return f"{seen_key(post_id, user_id, emoji)}@notice{seq}"


def read_key(post_id: str, user_id: str, emoji: str, at_ms: int) -> str:
    """The SEEN key of the reaction the reads show for a console answer whose notice was handed
    over (RT-6.56 step 5a): the plain key and the reaction's time. With the time, so a later 👍
    of that person is another reaction and is told; it starts with the ask's id, as every key
    the file keeps does (_of_open_ask)."""
    return f"{seen_key(post_id, user_id, emoji)}@t{at_ms}"


def _of_open_ask(key: str, asks: Iterable[str]) -> bool:
    """Whether a SEEN key is an open ask's (RT-6.11 step 3): it starts with the ask's id and
    the `:` before the person. The key is never split: a NATS ask's id `n1:<channel>:<seq>`
    holds colons itself, as may the person's id, and the `:` after the id keeps `n1:home:10`
    from taking the keys of `n1:home:104`."""
    return any(key.startswith(f"{pid}:") for pid in asks)


def _of_open_asks(seen: set[str], asks: Iterable[str]) -> set[str]:
    """The SEEN keys the file keeps: those of the open asks."""
    open_ids = list(asks)
    return {s for s in seen if _of_open_ask(s, open_ids)}


def was_seen(uid: str, key: str) -> bool:
    return key in _read(uid)[1]


@dataclass(frozen=True)
class Word:
    """What a person said to an ask with a reaction or a console answer (RT-6.11 step 3):
    yes, no, `choice <n>` or WITHDRAWN, its time in ms, whether it was a signed approval (RT-6.56) and
    whether it came from the operator console (step 8). As a person's last word it also keeps
    `since`, the time of their last other answer before it (0: none), see `after`."""

    answer: str
    at: int
    signed: bool = False
    via: bool = False
    since: int = 0


def word_of(emoji: str, at_ms: int, signed: bool = False, via: bool = False) -> Word | None:
    """The word a reaction says; None for a remark (an emoji that answers nothing) and for a
    reaction without a time: those are told once by their SEEN key."""
    if at_ms <= 0:
        return None
    if (answer := answer_of(emoji)) is None:
        choice = choice_of(emoji)
        if choice is None:
            return None
        answer = f"choice {choice}"
    return Word(answer, at_ms, signed, via)


def is_news(last: Word | None, word: Word | None, key_seen: bool) -> bool:
    """Whether a reaction is told after its person's `last` word on that ask (RT-6.11 step 3).
    Older than the last word: known, so a replayed reaction never comes after a newer one;
    but for a signed answer behind an unsigned last word of its answer (_signed_behind), and
    for a no not told yet (its key) that is at most NO_SLACK_MS older than a last word of
    another answer and newer than the person's last other answer before that (`last.since`):
    the two times may come from two clocks, and a withdrawal must not be lost. A yes and a
    choice get no such slack.
    Newer and another answer: told, whatever its SEEN key says, so the person's last word
    always arrives (#1651). Newer and the same answer: told when it is signed and the last one
    was not (#1168), and when it is a console answer, whose repeats the port drops itself,
    knowing who approves (step 8); a chat reaction after a console answer is its repeat; chat
    after chat stays as without a console, told once by its key (👍, then ✅). Of the same
    time: the same answer is that answer again (a second copy, the console answer the reads
    show as a reaction); another one is told once by its key, as a remark and a reaction
    without a time or without a last word are (`word` or `last` None)."""
    if word is None or last is None:
        return not key_seen
    if word.at < last.at:
        if _takes_back(last, word):
            return not key_seen and last.at - word.at <= NO_SLACK_MS
        return _signed_behind(last, word, key_seen)
    same = word.answer == last.answer
    if same and word.signed and not last.signed:
        return True
    if word.at == last.at:
        return not same and not key_seen
    if not same or word.via:
        return True
    return not last.via and not key_seen


def _takes_back(last: Word, word: Word) -> bool:
    """Whether `word` is a no that takes back `last`, another answer (a yes or a choice): the
    person said no other word since it (`last.since`). A no up to that time is one that was told
    before `last`, also under another key: a console no the reads show as a 👎."""
    return word.answer == Answer.NO.value and last.answer != word.answer and word.at > last.since


def no_behind(last: Word | None, word: Word | None, key_seen: bool) -> int:
    """By how many ms a no not told yet is older than its person's last other answer when that is
    more than NO_SLACK_MS, so is_news drops it; 0 for anything else. The inbox logs it: clocks
    that run further apart than the slack lose a withdrawal (RT-6.11 step 3)."""
    if last is None or word is None or key_seen or not _takes_back(last, word):
        return 0
    behind = last.at - word.at
    return behind if behind > NO_SLACK_MS else 0


def _signed_behind(last: Word, word: Word, key_seen: bool) -> bool:
    """Whether the older `word` is the signed answer behind the person's unsigned `last` word
    (RT-6.11 step 3, RT-6.56): a go signed in the console and a 👍 in the chat after it, which
    was read first and approves nothing where keys are pinned. The same answer, signed where
    the last word is not, not told yet (its key), and the person said nothing else since it
    (`last.since`): a go taken back with a 👎 before the 👍 does not count again."""
    fits = word.signed and not last.signed and word.answer == last.answer
    return fits and not key_seen and word.at > last.since


def notice_news(last: Word | None, word: Word | None, key_seen: bool) -> bool:
    """Whether the notice of a signed approval that ran out before it was read (RT-6.56 step 5a) is told after
    its person's `last` word on that ask. `word` is the expired answer as given, with its time. The notice is no
    answer of the person and never their last word; it is told once by its SEEN key, and not at all where it
    would be wrong: the agent has that person's signed answer, the same one (it would say that nothing is
    approved), or another answer of theirs that is later than it (a 👎 after the go: the go is taken back). An
    unsigned last word of the same answer, older or later, does not hide it: that one approved nothing and asked
    for the signature."""
    if key_seen:
        return False
    if last is None or word is None:
        return True
    if last.answer == word.answer:
        return not last.signed
    return last.at <= word.at


def after(last: Word | None, word: Word) -> Word:
    """The person's last word once `word` was told after `last` (RT-6.11 step 3). A later word,
    or one of the same time, stands, with the time of the person's last other answer: `last`'s
    own time when it said something else. An older word is told in two cases only (is_news).
    As the signed answer behind an unsigned last word of its answer it signs that one and moves
    no time. As a no behind another answer (NO_SLACK_MS) it stands, one ms after that answer: the
    answer it took back, under either clock's time, stays older than it and is never told again,
    and a later yes is newer."""
    if last is None:
        return word
    same = word.answer == last.answer
    if word.at < last.at:
        if _takes_back(last, word):
            return dataclasses.replace(word, at=last.at + 1, since=last.at)
        return dataclasses.replace(last, signed=last.signed or (same and word.signed))
    return dataclasses.replace(word, since=last.since if same else last.at)


WORDS = frozenset({"yes", "no", WITHDRAWN, *(f"choice {n}" for n in range(1, 5))})  # what a `Word` says


def last_words(uid: str, line: str = "LAST") -> dict[tuple[str, str], Word]:
    """(ask, person) -> that person's last word on the ask that reached the agent (LAST); with COUNTED the
    answer of theirs that counted when it was handed over (takenback.counted), none on a lapsed ask. A line whose
    word is none of `WORDS` (a damaged one, a later version's) says nothing (#1793)."""
    out: dict[tuple[str, str], Word] = {}
    gone = lapsed_asks(uid) if line == COUNTED else set()
    for v in _lines(uid, line):
        parts = v.split(" ", 6)
        if len(parts) == 7 and parts[0] not in gone and parts[2].isdigit() and parts[5].isdigit() and parts[6] in WORDS:
            out[(parts[0], parts[1])] = Word(parts[6], int(parts[2]), parts[3] == "1", parts[4] == "1",
                                             int(parts[5]))
    return out


def _word_lines(uid: str, line: str, new: dict[tuple[str, str], Word] | None, asks: Iterable[str]) -> list[str]:
    """The LAST or COUNTED lines of the open `asks`: the file's, or `new` in their place."""
    open_ids = set(asks)
    words = last_words(uid, line) if new is None else new
    return [f"{line}={ask} {who} {w.at} {int(w.signed)} {int(w.via)} {w.since} {w.answer}"
            for (ask, who), w in sorted(words.items()) if ask in open_ids]


@_whole_read
def handed(uid: str, key: str, ask: str, person: str, word: Word | None, also: str = "") -> None:
    """A reaction reached the agent (RT-6.11 step 3): its SEEN key, and what its word makes
    the person's last one on that open ask (after), in one write. A withdrawal has no key (""): its
    word says it all. `also`: a second SEEN key (a notice's read_key)."""
    asks, seen = _read(uid)
    if ask not in asks:
        return
    words = last_words(uid)
    if word is not None:
        words[(ask, person)] = after(words.get((ask, person)), word)
    _write(uid, asks, seen | {key} | ({also} if also else set()), last=words)


def resolve(uid: str, post_id: str) -> bool:
    """Closes that open ask; whether it did. One in a file that cannot be read stays as it is. A note of a refused
    answer to it goes with it (#1881, RT-6.56 step 5b)."""
    try:
        with one_read(uid):
            asks, seen = _read(uid)
            if asks.pop(post_id, None) is not None:
                _write(uid, asks, seen)
                _whole.pop(post_id, None)
                askrefused.BOOK.drop(post_id)  # #1881: the ask is closed, so no note of a refused answer stays
                return True
            _whole.pop(post_id, None)
    except Unread:
        log.warning("an ask is not closed: the asks file cannot be read")
    return False


def queued(uid: str, target: str = "") -> list[dict[str, Any]]:
    """Asks waiting behind an open ask (RT-6.11 step 2), oldest first: the
    fields of ask_human and `target`, whom it goes to; of that target only,
    when given. A line that does not read, or older than MAX_AGE_SEC, is gone."""
    out = [e for e in _returned.get(_path(uid), ()) if not target or e["target"] == target.lower()]
    now = time.time()
    for v in _lines(uid, "QUEUED"):
        entry = _queued_entry(v, now)
        if entry is not None and (not target or entry["target"] == target.lower()):
            out.append(entry)
    return out


def _queued_entry(line: str, now: float) -> dict[str, Any] | None:
    """The waiting ask of a QUEUED line, None for one that does not read or is older than MAX_AGE_SEC."""
    who, _, blob = line.partition(" ")
    try:
        entry = json.loads(base64.b64decode(blob))
    except ValueError:
        return None
    good = (isinstance(entry, dict) and entry.get("target") == who
            and now - float(entry.get("at", now)) < MAX_AGE_SEC)
    return entry if good else None


@contextlib.contextmanager
def _queue_lock(uid: str) -> Any:
    """An exclusive advisory lock around a change of the queue, so two servers of
    one bot do not both take the same entry. A state dir that cannot be written
    locks nothing."""
    fd = -1
    try:
        fd = os.open(session_file.state_dir() / f"asks-{session_file.lock_key(uid)}.lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        pass
    try:
        yield
    finally:
        if fd >= 0:
            os.close(fd)


def enqueue(uid: str, target: str, fields: dict[str, Any]) -> tuple[int, str]:
    """Queue an ask to `target` behind its open one: its place in that queue
    and its id (`q-…`, what resolve_ask takes to withdraw it). The caller
    checks QUEUE_MAX."""
    entry = {**fields, "target": target.lower(), "at": time.time(), "id": f"q-{uuid.uuid4().hex[:8]}"}
    with _queue_lock(uid), one_read(uid):  # read under the lock, never before it
        everything = queued(uid) + [entry]
        asks, seen = _read(uid)
        _write(uid, asks, seen, queue=everything)
    return len([e for e in everything if e["target"] == entry["target"]]), entry["id"]


def claim(uid: str, qid: str) -> dict[str, Any] | None:
    """Take the entry `qid` out of the queue (it is posted, or withdrawn): the
    entry, or None when it is gone, so only one caller gets it."""
    with _queue_lock(uid), one_read(uid):  # read under the lock, never before it
        everything = queued(uid)
        hit = next((e for e in everything if e.get("id") == qid), None)
        if hit is not None:
            everything.remove(hit)
            asks, seen = _read(uid)
            _write(uid, asks, seen, queue=everything)
        return hit


def unclaim(uid: str, entry: dict[str, Any]) -> None:
    """Put a claimed entry back in front: it was not posted. While the file does not take it, this process keeps it, and
    its next write puts it there."""
    _returned.setdefault(_path(uid), []).insert(0, entry)
    with contextlib.suppress(OSError), _queue_lock(uid), one_read(uid):
        _write(uid, *_read(uid))


def queued_targets(uid: str) -> list[str]:
    return sorted({e["target"] for e in queued(uid)})


def whom_of(uid: str, post_id: str) -> tuple[str, str]:
    """The human an open ask goes to and the thread it is in ('' for none)."""
    human, _, root = _read_all(uid)[2].get(post_id, "").partition(" ")
    return ("" if human == "-" else human), root


def blocking(uid: str, human: str) -> list[str]:
    """Open asks to that human no trusted human answered (as the agent saw it):
    they hold the queue back. Answered but not yet resolved ones do not."""
    done = _read_answered(uid)
    return [p for p in open_to(uid, human) if p not in done]
