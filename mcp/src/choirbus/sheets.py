"""An Excel file's cells as text (RT-6.23 step 5): one line per row, `2: A=Bolt | B=3.5`, with the
values the file stores; no formula is computed. What a person does not see is marked (hidden sheets,
rows and columns); what they see and the text does not hold is named in the note. Part of `ooxml`."""

from __future__ import annotations

import re
import sys
from functools import partial

from . import numfmt
from .docout import Out, one_line
from .officexml import ON, Attrs, Each, Xml, parse, real, whole
from .ooxml import BESIDE, Flow, Package, add_part, tried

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
UNITS = "numbers stand as stored, without the percent sign, currency or unit of their format (25% is 0.25)"


class _Strings(Xml):
    """The strings the cells share, without their phonetic readings."""

    def __init__(self, out: Out) -> None:
        self._out = out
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

    def unknown(self) -> None:
        self._out.unknown()


class _Styles(Xml):
    """The number format of each cell style."""

    def __init__(self) -> None:
        self.formats: list[str] = []
        self._custom: dict[int, str] = {}
        self._in = False

    def start(self, tag: str, attrs: Attrs) -> None:
        number = whole(attrs.get("numFmtId"), 0)
        if tag == "numFmt":
            self._custom[number] = attrs.get("formatCode", "")[:numfmt.CODE_MAX]
        elif tag == "cellXfs":
            self._in = True
        elif tag == "xf" and self._in:
            self.formats.append(numfmt.code_of(number, self._custom))

    def end(self, tag: str) -> None:
        if tag == "cellXfs":
            self._in = False


def _tell(package: Package, part: str, to: Xml) -> None:
    parse(package.read(part), to)


class _Book:
    """What every sheet needs: the shared strings, the styles' formats, the first day."""

    def __init__(self, package: Package, main: str, out: Out) -> None:
        strings, styles = _Strings(out), _Styles()
        readers = {"sharedStrings": strings, "styles": styles}
        for kind, part in package.named(main, *readers):
            if not tried(partial(_tell, package, part, readers[kind])):
                out.lost("of the lists of texts and formats the cells need")
        self.strings, self.formats = strings.all, styles.formats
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
    return attrs.get("hidden") in ON or real(attrs.get(size), 1) == 0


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
        self._others_hidden |= real(attrs.get("defaultColWidth"), 1) == 0

    def add(self, attrs: Attrs) -> None:
        ranges = self._hidden if _hidden(attrs, "width") else self._seen
        first, last = whole(attrs.get("min"), 0), whole(attrs.get("max"), 0)
        if not 0 < first <= last:  # broken, or the place of a control, which has a <col> too
            return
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
        self._number = 0  # the row's
        self._mark = ""
        self._unit_at = sys.maxsize  # where in the row's line the first number without its unit is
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
            self._write()

    def unknown(self) -> None:
        self._out.unknown()

    def _format(self, attrs: Attrs) -> None:
        self._columns.default(attrs)

    def _column(self, attrs: Attrs) -> None:
        self._columns.add(attrs)

    def _rows(self, _: Attrs) -> None:
        if line := self._columns.line():
            self._out.marked("sheets with hidden columns")
            self._out.line(line)

    def _row_start(self, attrs: Attrs) -> None:
        self._row, self._size, self._at = [], 0, 0
        self._unit_at = sys.maxsize
        self._number = whole(attrs.get("r"), self._number + 1)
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
            self._out.line(one_line(f"input message at {attrs.get('sqref', '?')[:60]}: {said}"))

    _STARTS = {"sheetFormatPr": _format, "col": _column, "sheetData": _rows, "row": _row_start,
               "c": _cell_start, "dataValidation": _validation}

    def _header(self, tag: str) -> None:
        raw = self._got.pop(tag, "")
        if "&G" in raw:
            self._out.miss("images")
        if text := _HEADER_CODES.sub(" ", raw).strip():
            self._out.line(f"{_HEADERS[tag]}: {one_line(text)}")

    def _line(self, *more: str) -> str:
        return f"{self._number}{self._mark}: " + " | ".join((*self._row, *more))

    def _write(self) -> None:
        if self._mark:
            self._out.marked("hidden rows")
        if self._unit_at < self._out.left:  # else the text is cut before it
            self._out.note(UNITS)
        self._out.line(self._line())

    def _add(self, value: str) -> None:
        if not value:
            return
        self._row.append(one_line(f"{_letters(self._at)}={value}"))
        self._size += len(value)
        if self._size > self._out.left:  # one long string, named by many cells of a row
            self._write()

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
        at, strings = whole(value, -1), self._book.strings
        if 0 <= at < len(strings):
            return strings[at]
        self._out.note("a cell shown as ? names a text the file does not hold")
        return "?"

    def _bool(self, value: str) -> str:
        return "TRUE" if value == "1" else "FALSE"

    def _figure(self, value: str) -> str:
        style, formats = whole(self._cell.get("s"), 0), self._book.formats
        code = formats[style] if 0 <= style < len(formats) else ""
        shown, lacks = numfmt.show(value, code, self._book.since_1904)
        if lacks and self._unit_at == sys.maxsize:
            self._unit_at = len(self._line(f"{_letters(self._at)}="))
        return shown

    _KINDS = {"s": _shared, "b": _bool, "n": _figure}


class _Comments(Flow):
    """A sheet's comments, a line each, after the cell it stands at."""

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "comment":
            super().start("p", attrs)
            self._add(f"{one_line(attrs.get('ref', ''))}: ")
        elif tag == "t":
            super().start(tag, attrs)

    def end(self, tag: str) -> None:
        if tag in ("comment", "t"):
            super().end("p" if tag == "comment" else tag)


def read(package: Package, out: Out) -> None:
    main = package.main()
    rels, book = package.rels(main), _Book(package, main, out)
    hidden = [n for n, sheet in enumerate(book.sheets, 1) if sheet.get("state", "visible") != "visible"]
    out.hidden("sheets", hidden)
    marks = dict.fromkeys(hidden, " (hidden)")
    for n, sheet in enumerate(book.sheets, 1):
        out.where = f"sheet {n} of {len(book.sheets)}"
        # the mark before the name, which is the file's: it may say (hidden) itself
        out.line(f"--- sheet {n}{marks.get(n, '')}: {one_line(sheet.get('name', ''))}")
        kind, part = rels.get(sheet.get("r:id", ""), ("", ""))
        if kind not in _SHEETS:
            out.miss("macro sheets" if kind in _MACRO_SHEETS else "sheets of an unknown kind")
            continue
        if not tried(partial(_tell, package, part, _Sheet(book, out))):
            out.lost("sheets", len(book.sheets))
        _written(package, part, out)
        _not_shown(package, part, out)


# What stands beside a sheet's cells: its heading in the text, and what reads it.
_BESIDE: dict[str, tuple[str, type[Flow]]] = {
    "comments": ("comments:", _Comments), "threadedComment": ("comments:", Flow), "drawing": ("text boxes:", Flow)}


def _written(package: Package, part: str, out: Out) -> None:
    """The comments and text boxes of a sheet."""
    beside = package.beside(part, out, *_BESIDE)
    # a thread stands among the comments too, for an older Excel
    twice = "threadedComment" if "comments" in dict(beside) else ""
    for kind, extra in beside:
        if kind != twice:
            add_part(package, extra, _BESIDE[kind][0], _BESIDE[kind][1](out))


def _not_shown(package: Package, part: str, out: Out) -> None:
    """Name what a person sees on the sheet and no part read above holds."""
    for kind, extra in package.beside(part, out, *_SEEN):
        if not tried(partial(_look, package, kind, extra, out)):
            out.lost(BESIDE)


def _controls(package: Package, drawing: str) -> bool:
    return bool(_CONTROL.search(package.read(drawing)))


def _refreshed(package: Package, pivot: str) -> bool:
    """Whether Excel fills this pivot table anew on opening; the cells may be old then, or empty."""
    package.root(pivot)  # one that is missing names no cache, and is told by this
    return any(package.root(cache).get("refreshOnLoad") in ON
               for _, cache in package.named(pivot, "pivotCacheDefinition"))


# What a person may see on the sheet and no part read above holds.
_SEEN = {"vmlDrawing": (_controls, "form controls"),
         "pivotTable": (_refreshed, "what a pivot table computes when the file is opened")}


def _look(package: Package, kind: str, part: str, out: Out) -> None:
    there, what = _SEEN[kind]
    if there(package, part):
        out.miss(what)
