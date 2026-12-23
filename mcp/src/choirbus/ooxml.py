"""The parts of an Office file and their running text (RT-6.23 step 5), with the standard library
alone. Runs in the reader's own process only (`doctext`).

The file is a zip of XML parts and comes from anyone. So: the entries are counted before the zip's
list is built, the bytes while they are unpacked, never as a header says; nothing is written to disk
and a name in the archive is only looked up in its list; an XML part with a DTD is refused, so there
is no entity to expand or load; no macro and no formula runs, no link is followed."""

from __future__ import annotations

import io
import posixpath
import struct
import zipfile
from collections.abc import Callable
from xml.parsers import expat

from .docout import Full, Missing, Out, Refused, one_line

ENTRIES_MAX = 5_000
DIRECTORY_MAX = 2 * 1024 * 1024  # the bytes of the zip's own list
PART_MAX = 64 * 1024 * 1024  # unpacked bytes really read: one part,
TOTAL_MAX = 128 * 1024 * 1024  # and all parts together
DEPTH_MAX = 256  # nested XML elements
ROOT_MAX = 8 * 1024  # bytes in which a part's first element is looked for before all are read
BESIDE = "of the headers, notes, comments and drawings"

ENTRIES = "a zip with too many entries"
Attrs = dict[str, str]
ON, OFF = ("1", "true", "on"), ("0", "false", "off")


# --- XML -------------------------------------------------------------------------------------


class Xml:
    """What a part's elements are told to, by their local names; this one ignores them."""

    def start(self, tag: str, attrs: Attrs) -> None: ...

    def end(self, tag: str) -> None: ...

    def text(self, data: str) -> None: ...


def _attrs(raw: Attrs) -> Attrs:
    """Attributes by their local names, a relationship's as `r:<name>`."""
    out = {}
    for name, value in raw.items():
        space, _, local = name.rpartition("}")
        out[("r:" if "relationships" in space else "") + local] = value
    return out


def parse(data: bytes, to: Xml, final: bool = True) -> None:
    """Tell one XML part to `to`, or its beginning when these are not its final bytes. A DTD is refused as it
    begins, before any entity is declared."""
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    depth = 0

    def dtd(*_: object) -> None:
        raise Refused("its XML has a DTD")

    def start(tag: str, raw: Attrs) -> None:
        nonlocal depth
        depth += 1
        if depth > DEPTH_MAX:
            raise Refused("its XML is nested too deep")
        to.start(tag.rpartition("}")[2], _attrs(raw))

    def end(tag: str) -> None:
        nonlocal depth
        depth -= 1
        to.end(tag.rpartition("}")[2])

    parser.StartDoctypeDeclHandler = dtd
    parser.StartElementHandler, parser.EndElementHandler = start, end
    parser.CharacterDataHandler = to.text
    parser.Parse(data, final)


class Each(Xml):
    """Calls back at each element's start: enough for the parts that only list things."""

    def __init__(self, see: Callable[[str, Attrs], None]) -> None:
        self._see = see

    def start(self, tag: str, attrs: Attrs) -> None:
        self._see(tag, attrs)


class _Found(Exception):
    """The first element is there: no need to read on."""


class _Root(Xml):
    """The first element's attributes."""

    def __init__(self) -> None:
        self.attrs: Attrs | None = None

    def start(self, tag: str, attrs: Attrs) -> None:
        self.attrs = attrs
        raise _Found


def _root(data: bytes, final: bool) -> Attrs | None:
    """The attributes of a part's first element, None when it does not come in these bytes."""
    first = _Root()
    try:
        parse(data, first, final)
    except _Found:
        pass
    return first.attrs


def whole(text: str | None, other: int) -> int:
    """A number the file states, `other` when it is none."""
    try:
        return int(text or "")
    except ValueError:
        return other


def real(text: str | None, other: float) -> float:
    try:
        return float(text or "")
    except ValueError:
        return other


def tried(read: Callable[[], None]) -> bool:
    """Whether this part of the file could be read; a broken one costs the file no more than itself.
    A limit or a refusal for safety ends the reading of the whole file, as ever."""
    try:
        read()
    except Missing:
        return False
    except (Refused, Full, MemoryError):
        raise
    except Exception:  # noqa: BLE001 - a broken part breaks its parser in any way
        return False
    return True


# --- the zip ---------------------------------------------------------------------------------


def _check_directory(data: bytes) -> None:
    """The size of the zip's list, from its end record: `ZipFile` builds the whole list at once."""
    at = data.rfind(b"PK\x05\x06", max(0, len(data) - 65_557))
    if at < 0 or len(data) < at + 22:
        raise Refused("a broken zip")
    entries, size = struct.unpack("<HL", data[at + 10:at + 16])
    # A second, 64-bit end record would overrule these numbers; no file of 8 MB needs one.
    second = data[max(0, at - 20):at].startswith(b"PK\x06\x07")
    if any((entries > ENTRIES_MAX, size > DIRECTORY_MAX, second)):
        raise Refused(ENTRIES)


def _key(name: str) -> str:
    """A part's name as it is looked up: the case does not count, and some writers use `\\`."""
    return name.replace("\\", "/").lower()


class Package:
    """The parts of an Office file."""

    def __init__(self, data: bytes) -> None:
        _check_directory(data)
        self._zip = zipfile.ZipFile(io.BytesIO(data))
        # The end record's number is only the file's word; its size is what `ZipFile` has read, no more.
        if len(self._zip.infolist()) > ENTRIES_MAX:
            raise Refused(ENTRIES)
        self._parts = {_key(i.filename): i for i in self._zip.infolist()}
        self._unpacked = 0

    def __contains__(self, name: str) -> bool:
        return _key(name) in self._parts

    def _entry(self, name: str) -> zipfile.ZipInfo:
        part = self._parts.get(_key(name))
        if part is None:
            raise Missing("an Office file with a part missing")
        # only these two unpack in bounded steps, and the format allows no other
        if part.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise Refused("a zip with a compression no Office file has")
        return part

    def _count(self, size: int, part: int) -> None:
        """Count bytes really unpacked, of one part so far and in all."""
        self._unpacked += size
        if part > PART_MAX or self._unpacked > TOTAL_MAX:
            raise Refused("it unpacks to too much")

    def read(self, name: str) -> bytes:
        """One part, unpacked in steps and counted, whatever its header says."""
        out = bytearray()
        with self._zip.open(self._entry(name)) as f:
            while chunk := f.read(65_536):
                out += chunk
                self._count(len(chunk), len(out))
        return bytes(out)

    def root(self, name: str) -> Attrs:
        """The attributes of a part's first element; the part is not unpacked further than it needs."""
        with self._zip.open(self._entry(name)) as f:
            data = f.read(ROOT_MAX)
        self._count(len(data), len(data))
        found = _root(data, False)
        if found is None:
            found = _root(self.read(name), True)
        return found or {}

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """The parts this one names, by id: (type, name in the zip). External ones are left out."""
        folder, base = posixpath.split(part)
        name = f"{folder}/_rels/{base}.rels".lstrip("/")
        out: dict[str, tuple[str, str]] = {}

        def see(tag: str, attrs: Attrs) -> None:
            if tag == "Relationship" and attrs.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, attrs.get("Target", "")))
                out[attrs.get("Id", "")] = (attrs.get("Type", "").rsplit("/", 1)[-1], target.lstrip("/"))

        if name in self:
            parse(self.read(name), Each(see))
        return out

    def named(self, part: str, *kinds: str) -> list[tuple[str, str]]:
        """The parts of these types this one names and the zip has, each once."""
        return [x for x in dict.fromkeys(self.rels(part).values()) if x[0] in kinds and x[1] in self]

    def beside(self, part: str, out: Out, *kinds: str) -> list[tuple[str, str]]:
        """The same, for parts the text can do without: a broken list is counted, no more."""
        found: list[tuple[str, str]] = []
        if not tried(lambda: found.extend(self.named(part, *kinds))):
            out.lost(BESIDE)
        return found

    def main(self) -> str:
        for _, target in self.named("", "officeDocument"):
            return target
        raise Refused("no Word, Excel or PowerPoint file")

    def main_type(self) -> str:
        """The main part's content type, lower case: what the file is."""
        main = _key(self.main())
        by_name: Attrs = {}
        by_extension: Attrs = {}

        def see(tag: str, attrs: Attrs) -> None:
            kind = attrs.get("ContentType", "").lower()
            if tag == "Override":
                by_name[attrs.get("PartName", "").lower().lstrip("/")] = kind
            elif tag == "Default":
                by_extension[attrs.get("Extension", "").lower()] = kind

        parse(self.read("[Content_Types].xml"), Each(see))
        return by_name.get(main) or by_extension.get(main.rpartition(".")[2], "")


# --- running text: Word's and PowerPoint's share the elements' names -------------------------------

_SKIP = {"Fallback", "del", "moveFrom", "pPr", "rPr"}  # a copy, what is deleted, formatting
_LEFT_OUT = {"blip": "images", "imagedata": "images", "chart": "charts", "relIds": "diagrams",
             "OLEObject": "embedded objects", "oleObj": "embedded objects",
             "slicer": "slicers", "timeslicer": "slicers", "contentPart": "ink"}
_SHAPES = ("sp", "wsp", "grpSp", "graphicFrame", "cxnSp", "pic", "anchor", "inline")
_SIGNS = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}


def _note_mark(attrs: Attrs) -> str:
    return f"[note {one_line(attrs.get('id', ''))}]"


class Flow(Xml):
    """Writes paragraphs and tables as lines. Each paragraph has its own buffer, so one inside
    another (a text box anchored in it) becomes a line of its own. What a person does not see, a
    hidden run or shape, is marked."""

    def __init__(self, out: Out) -> None:
        self.out = out
        self._skip = 0
        self._on = False
        self._vanish = False  # the run is hidden text
        self._shapes: list[bool] = []  # the shapes around, hidden or not
        self._mark = ""  # what the next paragraph begins with
        self._paragraphs: list[list[str]] = []
        self._cells: list[list[str]] = []
        self._rows: list[list[str]] = []

    def start(self, tag: str, attrs: Attrs) -> None:
        if self._skip or tag in _SKIP:
            self._skipped(tag, attrs)
            return
        if tag in _LEFT_OUT:
            self.out.miss(_LEFT_OUT[tag])
        self._add(_SIGNS.get(tag, ""))
        if tag in self._STARTS:
            self._STARTS[tag](self, attrs)

    def _skipped(self, tag: str, attrs: Attrs) -> None:
        if tag == "vanish" and self._skip == 1:  # the run's own formatting, not an older one kept in it
            self._vanish = attrs.get("val") not in OFF
        self._skip += 1

    def end(self, tag: str) -> None:
        if self._skip:
            self._skip -= 1
        elif tag in self._ENDS:
            self._ENDS[tag](self)

    def text(self, data: str) -> None:
        if self._on and not self._skip:
            self._add(data)

    def _add(self, text: str) -> None:
        if text and self._paragraphs:
            self._paragraphs[-1].append(text)

    def _emit(self, text: str) -> None:
        if self._cells:
            self._cells[-1].append(text)
        elif text.strip():
            self.out.line(text.strip("\n"))

    def _paragraph(self, _: Attrs) -> None:
        self._paragraphs.append([self._mark])
        self._mark = ""

    def _paragraph_end(self) -> None:
        text = "".join(self._paragraphs.pop())
        if text.strip() and self._in_hidden():
            text = f"(hidden) {text}"
        self._emit(text)

    def _shape(self, _: Attrs) -> None:
        self._shapes.append(self._in_hidden())  # a group's shapes are hidden with it

    def _shape_end(self) -> None:
        self._shapes.pop()

    def _shape_named(self, attrs: Attrs) -> None:
        if self._shapes and attrs.get("hidden") in ON:
            self._shapes[-1] = True

    def _control(self, _: Attrs) -> None:
        """The shape is a form control's copy: hidden itself, while the control is seen."""
        if self._shapes:
            self._shapes[-1] = False

    def _in_hidden(self) -> bool:
        return bool(self._shapes) and self._shapes[-1]

    def _new_run(self, _: Attrs) -> None:
        self._vanish = False

    def _run(self, _: Attrs) -> None:
        self._on = True
        self._add("[hidden: " if self._vanish else "")

    def _run_end(self) -> None:
        self._on = False
        self._add("]" if self._vanish else "")

    def _comment(self, attrs: Attrs) -> None:  # PowerPoint's <text>: a paragraph and its run in one
        self._paragraph(attrs)
        self._run(attrs)

    def _comment_end(self) -> None:
        self._run_end()
        self._paragraph_end()

    def _row(self, _: Attrs) -> None:
        self._rows.append([])

    def _row_end(self) -> None:
        self._emit("| " + " | ".join(self._rows.pop()) + " |")

    def _cell(self, _: Attrs) -> None:
        self._cells.append([])

    def _cell_end(self) -> None:
        text = " / ".join(x for x in self._cells.pop() if x.strip())
        if self._rows:
            self._rows[-1].append(one_line(text))

    def _reference(self, attrs: Attrs) -> None:
        self._add(_note_mark(attrs))

    def _note(self, attrs: Attrs) -> None:
        if attrs.get("type", "normal") == "normal":  # the others are the lines between text and notes
            self._mark = f"{_note_mark(attrs)} "

    def _author(self, attrs: Attrs) -> None:
        self._mark = f"{one_line(attrs.get('author', ''))}: "

    _STARTS = {**dict.fromkeys(_SHAPES, _shape), "cNvPr": _shape_named, "docPr": _shape_named,
               "compatExt": _control,
               "r": _new_run, "p": _paragraph, "t": _run, "text": _comment, "tr": _row, "tc": _cell,
               "footnoteReference": _reference, "endnoteReference": _reference,
               "footnote": _note, "endnote": _note, "comment": _author}
    _ENDS = {**dict.fromkeys(_SHAPES, _shape_end),
             "p": _paragraph_end, "t": _run_end, "text": _comment_end, "tr": _row_end, "tc": _cell_end}


def add_part(package: Package, part: str, heading: str, to: Flow) -> None:
    """Write a part that stands beside the text, a header or comments, under its heading."""
    out = to.out
    out.head(heading)
    if not tried(lambda: parse(package.read(part), to)):
        out.lost(BESIDE)
    out.head("")  # nothing came: no heading for what follows
