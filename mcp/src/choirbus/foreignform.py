"""The held requests as the login store keeps them (RT-6.63 step 5): written, read back, and kept within bounds."""
from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import MISSING, dataclass, field, fields
from typing import Any

from . import foreignentry
from .foreignentry import NO, Held

FORM = 1
NO_SEC = 30 * 86400      # a "No" holds for that person and home (ADR-045 point 4)
ENTRY_SEC = NO_SEC       # a held entry is kept at most so long; past it the read paths judge the post anew
HELD_MAX = 256           # entries kept; see _fit for which go first
NOS_MAX = 256
BYTES_MAX = 48 * 1024    # the whole entry, below the 65,536 characters HostFile.load reads


@dataclass
class _State:
    held: dict[str, Held]
    nos: dict[str, tuple[int, int]]  # "<anchor> <home>" -> (at, the record's number then, never 0)
    dms: dict[str, int] = field(default_factory=dict)  # "<agent> <recipient>" -> its own last DM to them, epoch s
    damaged: bool = False  # read from an entry a "No" of which could not be read: the mark LOST is owed


class Undecodable(ValueError):
    """The entry is no JSON object of this form: it is set aside and started anew (_change_stored)."""


def _decode(text: str | None) -> _State:
    """The entry as it was written: a broken held entry, "No" or DM time is skipped alone, an unknown field kept."""
    if not text:
        return _State({}, {})
    try:
        doc = json.loads(text)
    except ValueError:
        raise Undecodable("no JSON") from None
    if not isinstance(doc, dict) or doc.get("form") != FORM:
        raise Undecodable("another form")
    raw = doc.get("nos")
    nos = _pairs(raw, _no_of)
    damaged = raw is not None and (not isinstance(raw, dict) or len(nos) < len(raw))  # a "No" not read: lost
    return _State(_held_of(doc.get("held")), nos, _pairs(doc.get("dms"), _time_of), damaged)


_FIELDS = {f.name: f.type for f in fields(Held) if f.name != "extra"}
_REQUIRED = {f.name for f in fields(Held) if f.default is MISSING and f.default_factory is MISSING}


def _held_of(items: Any) -> dict[str, Held]:
    got = (_held_one(h) for h in (items if isinstance(items, list) else ()))
    return {h.key: h for h in got if h is not None}


def _held_one(raw: Any) -> Held | None:
    """One held entry, None when it is broken: not an object, a field this release needs missing or of another
    type, no post id."""
    if not isinstance(raw, dict) or not _REQUIRED <= raw.keys():
        return None
    known = {k: v for k, v in raw.items() if k in _FIELDS}
    if not all(_typed(v, _FIELDS[k]) for k, v in known.items()) or not known["post"]:
        return None
    return Held(**known, extra=tuple(sorted((str(k), v) for k, v in raw.items() if k not in _FIELDS)))


def _typed(value: Any, kind: Any) -> bool:
    if kind in ("bool", bool):
        return type(value) is bool
    return type(value) is int if kind in ("int", int) else isinstance(value, str)


def _pairs(items: Any, one: Any) -> dict[str, Any]:
    """The items of a mapping that read well (`one` returns None for one that does not)."""
    if not isinstance(items, dict):
        return {}
    return {k: v for k, v in ((str(k), one(raw)) for k, raw in items.items()) if v is not None}


def _no_of(raw: Any) -> tuple[int, int] | None:
    ok = isinstance(raw, list) and len(raw) == 2 and all(type(v) is int for v in raw)
    return (raw[0], raw[1]) if ok else None


def _time_of(raw: Any) -> int | None:
    return raw if type(raw) is int else None


# The fields release, the asks and the timers keep: written only where they differ from their default, so an entry
# that needs none takes no more room than before (BYTES_MAX).
_SPARSE = ("digest", "edit_at", "post_at", "fyi", "wants_ask", "pending", "told", "later", "gone", "by", "out")


def _entry_json(h: Held) -> dict[str, Any]:
    return {**dict(h.extra), **{k: getattr(h, k) for k in _FIELDS if k not in _SPARSE or getattr(h, k)}}


def _dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _encode(state: _State) -> str:
    return _dumps({"form": FORM, "held": [_entry_json(h) for h in state.held.values()],
                   "nos": {k: list(v) for k, v in state.nos.items()}, "dms": state.dms})


def _tier(h: Held, now: float) -> int:
    """Which go first when the entry is full: 0 an entry with no ask, 1 one answered (or its ask lapsed), 2 one
    with an open ask or a "No"."""
    if h.answer == NO or h.asking(now):
        return 2
    return 1 if h.ask or h.answer or h.out else 0


def _held_order(held: Mapping[str, Held], now: float) -> list[Held]:
    """The order in which held entries go: by tier, the oldest first."""
    return sorted(held.values(), key=lambda h: (_tier(h, now), h.at))


def _later(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """Of two marks LOST the later time and the higher number, each by itself."""
    return max(a[0], b[0]), max(a[1], b[1])


def _mark_lost(nos: dict[str, tuple[int, int]], at: int, iat: int) -> None:
    """The mark LOST for a "No" of `at`, given under the record's number `iat`: it lapses by `at`, and a record
    with a number above both ends it. Of a mark there already the later time and the higher number stay."""
    nos[LOST] = _later(nos.get(LOST, (0, 0)), (at, max(at, iat)))


def _mark_dropped(nos: dict[str, tuple[int, int]], dropped: list[tuple[int, int]], now: float) -> None:
    """The mark for the "No"s dropped for want of room that had not lapsed: a record signed after them counts, and
    the mark lapses when the newest of them would have."""
    for at, iat in dropped:
        if now - at < NO_SEC:
            _mark_lost(nos, at, iat)


def _pruned_nos(kept: Mapping[str, tuple[int, int]], now: float) -> dict[str, tuple[int, int]]:
    """The "No"s that did not lapse, the newest NOS_MAX of them beside the mark LOST, which stands for the others."""
    nos = {k: v for k, v in kept.items() if now - v[0] < NO_SEC}
    lost = {LOST: nos.pop(LOST)} if LOST in nos else {}
    by_age = sorted(nos.items(), key=lambda kv: kv[1][0])
    nos = lost | dict(by_age[-NOS_MAX:])
    _mark_dropped(nos, [no for _k, no in by_age[:-NOS_MAX]], now)
    return nos


def _pruned(state: _State, now: float) -> _State:
    """Without what lapsed, and within the bounds."""
    kept = {p: h for p, h in state.held.items() if now - h.at < ENTRY_SEC}
    held = {h.key: h for h in sorted(_held_order(kept, now)[-HELD_MAX:], key=lambda h: h.at)}
    dms = dict(sorted(((k, v) for k, v in state.dms.items() if now - v < foreignentry.HELD_SEC), key=lambda kv: kv[1])[-NOS_MAX:])
    return _State(held, _pruned_nos(state.nos, now), dms)


def _drops(state: _State, now: float) -> Iterator[tuple[dict[str, Any], str, int]]:
    """What may go when the entry is full, in order, each with about the bytes it takes: held entries with no ask,
    answered ones, the DM times, held entries with an open ask or a "No", the "No"s; never the mark LOST."""
    order = _held_order(state.held, now)
    for h in (h for h in order if _tier(h, now) < 2):
        yield state.held, h.key, len(_dumps(_entry_json(h))) + 1
    for k, v in sorted(state.dms.items(), key=lambda kv: kv[1]):
        yield state.dms, k, len(_dumps(k)) + len(_dumps(v)) + 2
    for h in (h for h in order if _tier(h, now) == 2):
        yield state.held, h.key, len(_dumps(_entry_json(h))) + 1
    for k in sorted(state.nos.keys() - {LOST}, key=lambda k: (state.nos[k][0], k)):
        yield state.nos, k, len(_dumps(k)) + len(_dumps(list(state.nos[k]))) + 2


def _fit(state: _State, now: float) -> None:
    """Within BYTES_MAX (ASCII: characters are bytes), the mark for a dropped "No" included, dropping in _drops'
    order."""
    while (over := len(_encode(state)) - BYTES_MAX) > 0:
        gone, nos = 0, []
        for bucket, key, size in list(_drops(state, now)):
            if gone >= over:
                break
            value = bucket.pop(key)
            if bucket is state.nos:
                nos.append(value)
            gone += size
        if not gone:
            return
        _mark_dropped(state.nos, nos, now)


LOST = "*"  # the key in `nos` of the mark that the "No"s kept were lost (`nos_lost`); no "<anchor> <home>"
