"""What an Excel number format makes of a stored number (RT-6.23 step 5): a date, a time, a duration,
or the number itself, which may lack the format's percent sign, currency or unit. Part of `sheets`.

A format is up to four sections split by `;`, for positive, negative, zero and text, or by a condition
such as `[<1]`. Letters in quotes, after a backslash or in brackets are no date letters: `[Magenta]` is
a colour, `[$-407]` a locale. Only `[h]`, `[mm]`, `[s]` and their like mean something, time gone by."""

from __future__ import annotations

import datetime
import itertools
import operator
import re
import unicodedata
from functools import lru_cache

CODE_MAX = 255  # characters; Excel takes no longer format
_DAY = 86_400
_LAST_DAY = 2_958_466  # the first of January 10000
# The formats a file names by number only. 27 to 58 are East Asian dates and times, 71 to 81 Thai ones.
_BUILT_IN = {
    **dict.fromkeys((9, 10, 67, 68), "0%"), **dict.fromkeys((5, 6, 7, 8, 42, 44), "$0"),
    **dict.fromkeys((14, 15, 16, 17, 22, *range(27, 37), *range(50, 59), *range(71, 78), 81), "d.m.y"),
    **dict.fromkeys((18, 19, 20, 21, 45, 47, 78, 80), "h:mm:ss"), 46: "[h]:mm:ss", 79: "[h]:mm:ss"}

_TOKENS = re.compile(r'"[^"]*"?|\\.?|[_*].?|\[[^\]]*\]?|;|[^"\\_*\[;]+', re.S)
_ELAPSED = re.compile(r"\[(h+|m+|s+)\]", re.I)
_CONDITION = re.compile(r"\[(<=|>=|<>|<|>|=)\s*(-?[\d.]+)\]")
_COMPARE = {"<": operator.lt, ">": operator.gt, "=": operator.eq, "<=": operator.le, ">=": operator.ge,
            "<>": operator.ne}
# The first that is there decides: an m beside an h or s is minutes, alone it is a month.
_LETTERS = [(re.compile("[dy]", re.I), "date"), (re.compile("[hs]", re.I), "time"), (re.compile("m", re.I), "date")]
# A gap as wide as a character or filled with one, a colour, a condition, a locale [$-407]: no currency
_SILENT = re.compile(r"[_*]|\[(?!\$[^\]-])")
# A quoted or escaped letter, a percent or degree sign, and a comma after the digits: 0.0,, shows millions
_UNIT = re.compile(r'^"[^"]*[^\W\d_]|^\\[^\W\d_]|[%°]|[0#?],+(?![0#?,])')
Section = tuple[str, ...]


def code_of(number: int, custom: dict[int, str]) -> str:
    """The format with this number, "" for a plain one."""
    return custom.get(number, _BUILT_IN.get(number, ""))[:CODE_MAX]


@lru_cache(1024)
def _sections(code: str) -> tuple[Section, ...]:
    out: list[list[str]] = [[]]
    for token in _TOKENS.findall(code):
        if token == ";":
            out.append([])
        else:
            out[-1].append(token)
    return tuple(tuple(x) for x in out)


def _holds(section: Section, number: float) -> bool:
    """Whether the section's condition holds; one without a condition takes the rest."""
    found = [m for m in map(_CONDITION.fullmatch, section) if m]
    return all(_COMPARE[m[1]](number, float(m[2])) for m in found)


def _by_sign(sections: tuple[Section, ...], number: float) -> Section:
    at = 2 if number == 0 else int(number < 0)
    return sections[at if at < len(sections) else 0]


def _section(code: str, number: float) -> Section:
    """The section that shows this number."""
    sections = _sections(code)
    if not any(map(_CONDITION.fullmatch, itertools.chain(*sections))):
        return _by_sign(sections, number)
    return next((s for s in sections if _holds(s, number)), ())


@lru_cache(1024)
def _kind(section: Section) -> str:
    """elapsed, time, date, unit (the number lacks something) or plain."""
    if any(map(_ELAPSED.fullmatch, section)):
        return "elapsed"
    bare = "".join(t for t in section if t[0] not in '"\\_*[')
    shown = (kind for letters, kind in _LETTERS if letters.search(bare))
    return next(shown, "unit" if any(map(_says, (*section, bare))) else "plain")


def _says(piece: str) -> bool:
    """Whether this piece of a number's format shows a sign or a word beside the number, or a part of it."""
    if _SILENT.match(piece):
        return False
    return bool(_UNIT.search(piece)) or any(unicodedata.category(c) == "Sc" for c in piece)  # $ in [$EUR]


def _moment(days: float, since_1904: bool) -> datetime.datetime:
    if not 0 <= days < _LAST_DAY:
        raise ValueError(days)
    # Excel counts a 29 February 1900 that never was
    first = datetime.datetime(1904, 1, 1) if since_1904 else datetime.datetime(1899, 12, 30 if days >= 60 else 31)
    return first + datetime.timedelta(seconds=round(days * _DAY))


def _date(days: float, since_1904: bool) -> str:
    at = _moment(days, since_1904)
    if days < 1:
        return at.time().isoformat()
    return at.date().isoformat() if days == int(days) else at.isoformat(" ")


def _time(days: float, since_1904: bool) -> str:
    return _moment(days, since_1904).time().isoformat()


def _elapsed(days: float, _: bool) -> str:
    """Hours, minutes and seconds, however many hours."""
    if abs(days) >= _LAST_DAY:
        raise ValueError(days)
    seconds = round(abs(days) * _DAY)
    return f"{'-' if days < 0 else ''}{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


_SHOW = {"date": _date, "time": _time, "elapsed": _elapsed}


def show(value: str, code: str, since_1904: bool) -> tuple[str, bool]:
    """The stored value as it reads with this format, and whether it lacks a sign or unit the format
    shows. What the format cannot show, a day after the year 9999 say, stays as stored."""
    try:
        number = float(value)
        kind = _kind(_section(code, number))
        return (_SHOW[kind](number, since_1904), False) if kind in _SHOW else (value, kind == "unit")
    except (ValueError, OverflowError):
        return value, False
