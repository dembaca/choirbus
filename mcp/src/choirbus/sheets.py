"""An Excel file's cells as text (RT-6.23 step 5): one line per row, `2: A=Bolt | B=3.5`, with the
values the file stores; no formula is computed. What a person does not see is marked (hidden sheets,
rows and columns); what they see and the text does not hold is named in the note. Part of `ooxml`."""

from __future__ import annotations

import datetime
import re

from .docout import Out
from .ooxml import ON, Attrs, Each, Flow, Package, Xml, parse, root

# The built-in number formats that show a date or a time.
_DATES = {*range(14, 23), *range(45, 48)}
# What in a custom format is no date letter: quoted and escaped text, colours, locales, fillers.
_NO_LETTERS = re.compile(r'"[^"]*"|\\.|\[(?!h|m|s)[^\]]*\]|[_*].', re.I)
_DATE_LETTER = re.compile("[dmyhs]", re.I)
# A page header's codes: &L, &"Arial,Bold", &12, &KFF0000
_HEADER_CODES = re.compile(r'&"[^"]*"|&K[0-9A-Fa-f]{6}|&\d+|&[A-Za-z]')
_HEADERS = {"oddHeader": "header", "oddFooter": "footer",
            "firstHeader": "header of the first page", "firstFooter": "footer of the first page",
            "evenHeader": "header of even pages", "evenFooter": "footer of even pages"}
_ITEMS = ("si", "sstItem")  # a shared string, today and in the betas of Excel 2007
_LEFT_OUT = {"control": "form controls", "oleObject": "embedded objects", "picture": "images"}
_SHEETS = ("worksheet", "chartsheet", "dialogsheet")
_MACRO_SHEETS = ("xlMacrosheet", "xlIntlMacrosheet")
# In the old drawing format: a shape that is no comment's box.
_CONTROL = re.compile(rb"""ObjectType=["'](?!Note)""")
COLUMN_MAX = 16_384
RANGES_MAX = 30  # hidden column ranges named for one sheet


class _Strings(Xml):
    """The strings the cells share, without their phonetic readings."""

    def __init__(self) -> None:
        self.all: list[str] = []
        self._now: list[str] = []
        self._on = self._phonetic = False

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag in _ITEMS:
            self._now = []
        self._on = tag == "t"
        self._phonetic |= tag == "rPh"

    def end(self, tag: str) -> None:
        if tag in _ITEMS:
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
            self.since_1904 = attrs.get("date1904") in ON


def _hidden(attrs: Attrs, size: str) -> bool:
    """Whether a row or column is not seen: hidden by hand, by a filter or in a collapsed outline,
    which all set `hidden`, or without a height or width."""
    return attrs.get("hidden") in ON or float(attrs.get(size, 1)) == 0


def _letters(column: int) -> str:
    """A column's name: 28 is AB."""
    name, column = "", min(column, COLUMN_MAX)
    while column > 0:
        column, rest = divmod(column - 1, 26)
        name = chr(65 + rest) + name
    return name


def _number(letters: str) -> int:
    """A column's number by its name, 0 for what is none."""
    number = 0
    for letter in letters[:3].upper():
        number = number * 26 + ord(letter) - 64
    return number


def _range(first: int, last: int) -> str:
    return _letters(first) if first == last else f"{_letters(first)}:{_letters(last)}"


class _Columns:
    """The hidden columns of a sheet, as ranges and never one by one."""

    def __init__(self) -> None:
        self._hidden: list[tuple[int, int]] = []
        self._seen: list[tuple[int, int]] = []
        self._others_hidden = False

    def default(self, attrs: Attrs) -> None:
        self._others_hidden = float(attrs.get("defaultColWidth", 1)) == 0

    def add(self, attrs: Attrs) -> None:
        ranges = self._hidden if _hidden(attrs, "width") else self._seen
        first, last = int(attrs["min"]), int(attrs["max"])
        if ranges and ranges[-1][1] + 1 == first:
            ranges[-1] = (ranges[-1][0], last)
        elif len(ranges) <= RANGES_MAX:  # one more than is named, to know there is more
            ranges.append((first, last))

    def line(self) -> str:
        """`hidden columns: C, F:XFD`, or nothing."""
        if self._others_hidden:
            return "hidden columns: all" + (f" but {self._named(self._seen)}" if self._seen else "")
        return f"hidden columns: {self._named(self._hidden)}" if self._hidden else ""

    def _named(self, ranges: list[tuple[int, int]]) -> str:
        more = " and more" if len(ranges) > RANGES_MAX else ""
        return ", ".join(_range(*x) for x in ranges[:RANGES_MAX]) + more


class _Sheet(Xml):
    """Writes the rows that hold something."""

    _TEXTS = {"v", "f", "t", *_HEADERS}

    def __init__(self, book: _Book, out: Out) -> None:
        self._book, self._out = book, out
        self._columns = _Columns()
        self._row: list[str] = []
        self._name = "0"
        self._mark = ""
        self._size = 0
        self._at = 0  # the cell's column
        self._cell: Attrs = {}
        self._got: dict[str, str] = {}
        self._now: list[str] | None = None

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag in self._TEXTS:
            self._now = []
        elif tag in self._STARTS:
            self._STARTS[tag](self, attrs)
        elif tag in _LEFT_OUT:
            self._out.miss(_LEFT_OUT[tag])

    def text(self, data: str) -> None:
        if self._now is not None:
            self._now.append(data)

    def end(self, tag: str) -> None:
        if self._now is not None and tag in self._TEXTS:
            self._got[tag] = self._got.get(tag, "") + "".join(self._now)
            self._now = None
        if tag in _HEADERS:
            self._header(tag)
        elif tag == "c":
            self._add(self._value())
        elif tag == "row" and self._row:
            self._out.line(self._line())

    def _format(self, attrs: Attrs) -> None:
        self._columns.default(attrs)

    def _column(self, attrs: Attrs) -> None:
        if "min" in attrs:  # a control's place has a <col> too
            self._columns.add(attrs)

    def _rows(self, _: Attrs) -> None:
        if line := self._columns.line():
            self._out.line(line)

    def _row_start(self, attrs: Attrs) -> None:
        self._row, self._size, self._at = [], 0, 0
        self._name = attrs.get("r") or str(int(self._name) + 1)
        self._mark = " (hidden)" if _hidden(attrs, "ht") else ""

    def _cell_start(self, attrs: Attrs) -> None:
        self._cell, self._got = attrs, {}
        name = re.match("[A-Za-z]+", attrs.get("r", ""))
        self._at = _number(name[0]) if name else self._at + 1  # some writers name no cell
        if "vm" in attrs and attrs.get("t") == "e":  # the cell holds an error in place of what it shows
            self._out.miss("pictures and linked values in cells")

    def _validation(self, attrs: Attrs) -> None:
        """What Excel shows beside the cell once it is chosen."""
        said = " ".join(attrs[k] for k in ("promptTitle", "prompt") if attrs.get(k))
        if said:
            self._out.line(f"input message at {attrs.get('sqref', '?')[:60]}: {said}".replace("\n", " "))

    _STARTS = {"sheetFormatPr": _format, "col": _column, "sheetData": _rows, "row": _row_start,
               "c": _cell_start, "dataValidation": _validation}

    def _header(self, tag: str) -> None:
        raw = self._got.pop(tag, "")
        if "&G" in raw:
            self._out.miss("images")
        if text := _HEADER_CODES.sub(" ", raw).strip():
            self._out.line(f"{_HEADERS[tag]}: {text}")

    def _line(self) -> str:
        return f"{self._name}{self._mark}: " + " | ".join(self._row)

    def _add(self, value: str) -> None:
        if not value:
            return
        self._row.append(f"{_letters(self._at)}={value}".replace("\n", " "))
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
        if 0 <= at < len(strings):
            return strings[at]
        self._out.note("a cell shown as ? names a text the file does not hold")
        return "?"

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
        if kind in _SHEETS:
            _sheet(package, part, book, out)
        else:
            out.miss("macro sheets" if kind in _MACRO_SHEETS else "sheets of an unknown kind")


# What stands beside a sheet's cells: its heading in the text, and what reads it.
_BESIDE: dict[str, tuple[str, type[Flow]]] = {
    "comments": ("comments:", _Comments), "threadedComment": ("comments:", Flow), "drawing": ("text boxes:", Flow)}


def _sheet(package: Package, part: str, book: _Book, out: Out) -> None:
    parse(package.read(part), _Sheet(book, out))
    beside = package.named(part, *_BESIDE)
    # a thread stands among the comments too, for an older Excel
    twice = "threadedComment" if "comments" in dict(beside) else ""
    for kind, extra in beside:
        if kind != twice:
            out.head(_BESIDE[kind][0])
            parse(package.read(extra), _BESIDE[kind][1](out))
            out.head("")  # nothing came: no heading for the next sheet's name
    _not_shown(package, part, out)


def _not_shown(package: Package, part: str, out: Out) -> None:
    """Name what a person sees on the sheet and no part read above holds."""
    if any(_CONTROL.search(package.read(name)) for _, name in package.named(part, "vmlDrawing")):
        out.miss("form controls")
    if any(_refreshed(package, name) for _, name in package.named(part, "pivotTable")):
        out.miss("what a pivot table computes when the file is opened")


def _refreshed(package: Package, pivot: str) -> bool:
    """Whether Excel fills this pivot table anew on opening; the cells may be old then, or empty."""
    return any(root(package.read(cache)).get("refreshOnLoad") in ON
               for _, cache in package.named(pivot, "pivotCacheDefinition"))
