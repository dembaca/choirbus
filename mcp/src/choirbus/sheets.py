"""An Excel file's cells as text (RT-6.23 step 5): one line per row, `2: A=Bolt | B=3.5`, with the
values the file stores; no formula is computed. Part of `ooxml`."""

from __future__ import annotations

import datetime
import re

from .docout import Out
from .ooxml import Attrs, Each, Flow, Package, Xml, parse

# The built-in number formats that show a date or a time.
_DATES = {*range(14, 23), *range(45, 48)}
# What in a custom format is no date letter: quoted and escaped text, colours, locales, fillers.
_NO_LETTERS = re.compile(r'"[^"]*"|\\.|\[(?!h|m|s)[^\]]*\]|[_*].', re.I)
_DATE_LETTER = re.compile("[dmyhs]", re.I)
# A page header's codes: &L, &"Arial,Bold", &12, &KFF0000
_HEADER_CODES = re.compile(r'&"[^"]*"|&K[0-9A-Fa-f]{6}|&\d+|&[A-Za-z]')
_HEADERS = ("oddHeader", "oddFooter")


class _Strings(Xml):
    """The strings the cells share, without their phonetic readings."""

    def __init__(self) -> None:
        self.all: list[str] = []
        self._now: list[str] = []
        self._on = self._phonetic = False

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "si":
            self._now = []
        self._on = tag == "t"
        self._phonetic |= tag == "rPh"

    def end(self, tag: str) -> None:
        if tag == "si":
            self.all.append("".join(self._now))
        self._on = False
        self._phonetic &= tag != "rPh"

    def text(self, data: str) -> None:
        if self._on and not self._phonetic:
            self._now.append(data)


class _Styles(Xml):
    """Which cell styles show a date."""

    def __init__(self) -> None:
        self.dates: set[int] = set()
        self._custom: dict[int, str] = {}
        self._count = 0
        self._in = False

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "numFmt":
            self._custom[int(attrs["numFmtId"])] = attrs.get("formatCode", "")[:255]
        elif tag == "cellXfs":
            self._in = True
        elif tag == "xf" and self._in:
            self._style(int(attrs.get("numFmtId", 0)))

    def end(self, tag: str) -> None:
        if tag == "cellXfs":
            self._in = False

    def _style(self, number: int) -> None:
        code = _NO_LETTERS.sub("", self._custom.get(number, ""))
        if number in _DATES or _DATE_LETTER.search(code):
            self.dates.add(self._count)
        self._count += 1


def _date(value: str, since_1904: bool) -> str:
    """A stored day number as the date or time it shows."""
    days = float(value)
    if not 0 <= days < 2_958_466:  # up to the year 9999
        return value
    # Excel counts a 29 February 1900 that never was
    first = datetime.datetime(1904, 1, 1) if since_1904 else datetime.datetime(1899, 12, 30 if days >= 60 else 31)
    at = first + datetime.timedelta(seconds=round(days * 86_400))
    if days < 1:
        return at.time().isoformat()
    return at.date().isoformat() if days == int(days) else at.isoformat(" ")


class _Book:
    """What every sheet needs: the shared strings, the styles with a date, the first day."""

    def __init__(self, package: Package, main: str) -> None:
        strings, styles = _Strings(), _Styles()
        readers = {"sharedStrings": strings, "styles": styles}
        for kind, part in package.named(main, *readers):
            parse(package.read(part), readers[kind])
        self.strings, self.dates = strings.all, styles.dates
        self.sheets: list[Attrs] = []
        self.since_1904 = False
        parse(package.read(main), Each(self._see))

    def _see(self, tag: str, attrs: Attrs) -> None:
        if tag == "sheet":
            self.sheets.append(attrs)
        elif tag == "workbookPr":
            self.since_1904 = attrs.get("date1904") in ("1", "true")


class _Sheet(Xml):
    """Writes the rows that hold something."""

    _TEXTS = {"v", "f", "t", *_HEADERS}

    def __init__(self, book: _Book, out: Out) -> None:
        self._book, self._out = book, out
        self._row: list[str] = []
        self._name = "0"
        self._size = 0
        self._cell: Attrs = {}
        self._got: dict[str, str] = {}
        self._now: list[str] | None = None

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "row":
            self._row, self._size = [], 0
            self._name = attrs.get("r") or str(int(self._name) + 1)
        elif tag == "c":
            self._cell, self._got = attrs, {}
        elif tag in self._TEXTS:
            self._now = []

    def text(self, data: str) -> None:
        if self._now is not None:
            self._now.append(data)

    def end(self, tag: str) -> None:
        if self._now is not None and tag in self._TEXTS:
            self._got[tag] = self._got.get(tag, "") + "".join(self._now)
            self._now = None
        if tag in _HEADERS:
            self._header(tag[3:].lower(), _HEADER_CODES.sub(" ", self._got.pop(tag, "")).strip())
        elif tag == "c":
            self._add(self._value())
        elif tag == "row" and self._row:
            self._out.line(self._line())

    def _header(self, which: str, text: str) -> None:
        if text:
            self._out.line(f"{which}: {text}")

    def _line(self) -> str:
        return f"{self._name}: " + " | ".join(self._row)

    def _add(self, value: str) -> None:
        if not value:
            return
        column = re.sub(r"\d", "", self._cell.get("r", ""))
        self._row.append(f"{column}={value}".replace("\n", " "))
        self._size += len(value)
        if self._size > self._out.left:  # one long string, named by many cells of a row
            self._out.line(self._line())

    def _value(self) -> str:
        """The cell as it shows, its stored value first; a formula only where there is none."""
        value, kind = self._got.get("v", ""), self._cell.get("t", "n")
        if kind == "inlineStr":
            return self._got.get("t", "")
        if value and kind in self._KINDS:
            return self._KINDS[kind](self, value)
        if not value and self._got.get("f"):
            return f"={self._got['f']} (no stored value)"
        return value

    def _shared(self, value: str) -> str:
        at, strings = int(value), self._book.strings
        return strings[at] if 0 <= at < len(strings) else "?"

    def _bool(self, value: str) -> str:
        return "TRUE" if value == "1" else "FALSE"

    def _number(self, value: str) -> str:
        return _date(value, self._book.since_1904) if int(self._cell.get("s", 0)) in self._book.dates else value

    _KINDS = {"s": _shared, "b": _bool, "n": _number}


class _Comments(Flow):
    """A sheet's comments, a line each, after the cell it stands at."""

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "comment":
            super().start("p", attrs)
            self._add(f"{attrs.get('ref', '')}: ")
        elif tag == "t":
            super().start(tag, attrs)

    def end(self, tag: str) -> None:
        if tag in ("comment", "t"):
            super().end("p" if tag == "comment" else tag)


def read(package: Package, out: Out) -> None:
    main = package.main()
    book, rels = _Book(package, main), package.rels(main)
    for n, sheet in enumerate(book.sheets, 1):
        out.where = f"sheet {n} of {len(book.sheets)}"
        hidden = " (hidden)" if sheet.get("state", "visible") != "visible" else ""
        out.line(f"--- sheet {sheet.get('name', '')}{hidden}")
        kind, part = rels.get(sheet.get("r:id", ""), ("", ""))
        if kind == "worksheet":
            _sheet(package, part, book, out)
        else:
            out.miss("charts")


def _sheet(package: Package, part: str, book: _Book, out: Out) -> None:
    parse(package.read(part), _Sheet(book, out))
    for kind, extra in package.named(part, "comments", "drawing"):
        out.head("comments:" if kind == "comments" else "text boxes:")
        parse(package.read(extra), (_Comments if kind == "comments" else Flow)(out))
