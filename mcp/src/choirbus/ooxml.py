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

from .docout import Full, Missing, Out, Refused, one_line
from .officexml import OFF, ON, Attrs, Each, Xml, parse, root

ENTRIES_MAX = 5_000
DIRECTORY_MAX = 2 * 1024 * 1024  # the bytes of the zip's own list
PART_MAX = 64 * 1024 * 1024  # unpacked bytes really read: one part,
TOTAL_MAX = 128 * 1024 * 1024  # and all parts together
ROOT_MAX = 8 * 1024  # bytes in which a part's first element is looked for before all are read
BESIDE = "of the headers, notes, comments and drawings"

ENTRIES = "a zip with too many entries"
# A relationship's type: the usual or strict base and a name, and the few of Microsoft's own that are read.
_TYPES = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships", "http://purl.oclc.org/ooxml/officeDocument/relationships")
_MS_TYPES = {f"http://schemas.microsoft.com/office/{x}" for x in (
    "2017/10/relationships/threadedComment", "2018/10/relationships/comments",
    "2006/relationships/xlMacrosheet", "2006/relationships/xlIntlMacrosheet")}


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


def _kind(link: str) -> str:
    """What a relationship's type names, "" for a type no Office program knows."""
    base, _, kind = link.rpartition("/")
    return kind if base in _TYPES or link in _MS_TYPES else ""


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
        if len(self._parts) < len(self._zip.infolist()):  # which one a person sees is the program's choice
            raise Refused("a zip that holds a part twice")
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
        found = root(data, False)
        if found is None:
            found = root(self.read(name), True)
        return found or {}

    def rels(self, part: str) -> dict[str, tuple[str, str]]:
        """The parts this one names, by id: (type, name in the zip). External ones are left out."""
        folder, base = posixpath.split(part)
        name = f"{folder}/_rels/{base}.rels".lstrip("/")
        out: dict[str, tuple[str, str]] = {}

        def see(tag: str, attrs: Attrs) -> None:
            if tag == "Relationship" and attrs.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, attrs.get("Target", "")))
                out[attrs.get("Id", "")] = (_kind(attrs.get("Type", "")), target.lstrip("/"))

        if name in self:
            parse(self.read(name), Each(see))
        return out

    def named(self, part: str, *kinds: str) -> list[tuple[str, str]]:
        """The parts of these types this one names, each once; the zip may lack one."""
        return [x for x in dict.fromkeys(self.rels(part).values()) if x[0] in kinds]

    def beside(self, part: str, out: Out, *kinds: str) -> list[tuple[str, str]]:
        """The same, for parts the text can do without: a broken list is counted, no more."""
        found: list[tuple[str, str]] = []
        if not tried(lambda: found.extend(self.named(part, *kinds))):
            out.lost(BESIDE)
        return found

    def main(self) -> str:
        found = self.named("", "officeDocument")
        if len(found) > 1:
            raise Refused("a file with two main parts")
        if not found:
            raise Refused("no Word, Excel or PowerPoint file")
        return found[0][1]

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

_SKIP = {"del", "moveFrom", "pPr", "rPr"}  # what is deleted, formatting
SYMBOLS = "symbols"  # characters named by a number in a font: arrows, ticked boxes
_LEFT_OUT = {"blip": "images", "imagedata": "images", "chart": "charts", "relIds": "diagrams",
             "OLEObject": "embedded objects", "oleObj": "embedded objects",
             "slicer": "slicers", "timeslicer": "slicers", "contentPart": "ink", "symEx": SYMBOLS}
_SHAPES = ("sp", "wsp", "grpSp", "graphicFrame", "cxnSp", "pic", "anchor", "inline")
_SIGNS = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}


HIDDEN, CONTROL = "hidden", "form control"
_COUNTED = {HIDDEN: "paragraphs of hidden shapes", CONTROL: "paragraphs of form controls"}


def _note_mark(attrs: Attrs) -> str:
    return f"[note {one_line(attrs.get('id', ''))}]"


class Flow(Xml):
    """Writes paragraphs and tables as lines. Each paragraph has its own buffer, so one inside
    another (a text box anchored in it) becomes a line of its own. What a person does not see, a
    hidden run or shape, is marked on each of its lines and counted for the note. What was found
    hidden stays so: nothing later in the file takes a mark back."""

    def __init__(self, out: Out) -> None:
        self.out = out
        self._skip = 0
        self._on = False
        self._runs: list[bool] = []  # the runs around, hidden text or not
        self._shapes: list[str] = []  # the shapes around: the mark of each, "" for one that is seen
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
            self._vanish(attrs)
        self._skip += 1

    def end(self, tag: str) -> None:
        if self._skip:
            self._skip -= 1
        elif tag in self._ENDS:
            self._ENDS[tag](self)

    def text(self, data: str) -> None:
        if self._on and not self._skip:
            self._add(one_line(data) if self._in_hidden_run() else data)

    def unknown(self) -> None:
        if not self._skip:
            self.out.unknown()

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
        mark = self._shape_mark()
        self._emit(self._marked(mark, text) if mark and text.strip() else text)

    def _marked(self, mark: str, text: str) -> str:
        self.out.marked(_COUNTED[mark])
        return "\n".join(f"({mark}) {x}" for x in text.splitlines() if x.strip())

    def _shape(self, _: Attrs) -> None:
        self._shapes.append(self._shape_mark())  # a group's shapes are hidden with it

    def _shape_end(self) -> None:
        self._shapes.pop()

    def _shape_named(self, attrs: Attrs) -> None:
        if self._shapes and attrs.get("hidden") in ON:
            self._shapes[-1] = HIDDEN

    def _control(self, _: Attrs) -> None:
        """The shape is a form control's copy, by its own word: hidden itself, while the control is seen."""
        if self._shape_mark():
            self._shapes[-1] = CONTROL

    def _shape_mark(self) -> str:
        return self._shapes[-1] if self._shapes else ""

    def _new_run(self, _: Attrs) -> None:
        self._runs.append(self._in_hidden_run())  # a text box in a hidden run is hidden with it

    def _run_over(self) -> None:
        self._runs.pop()

    def _vanish(self, attrs: Attrs) -> None:
        if self._runs and attrs.get("val") not in OFF:
            self._runs[-1] = True

    def _in_hidden_run(self) -> bool:
        return bool(self._runs) and self._runs[-1]

    def _run(self, _: Attrs) -> None:
        self._on = True
        if self._in_hidden_run():
            self.out.marked("hidden runs of text")
            self._add("[hidden: ")

    def _run_end(self) -> None:
        self._on = False
        self._add("]" if self._in_hidden_run() else "")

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

    def _symbol(self, attrs: Attrs) -> None:
        if attrs.get("char"):  # Word's; DrawingML has a <sym> too, a mere font
            self.out.miss(SYMBOLS)

    def _reference(self, attrs: Attrs) -> None:
        self._add(_note_mark(attrs))

    def _note(self, attrs: Attrs) -> None:
        if attrs.get("type", "normal") == "normal":  # the others are the lines between text and notes
            self._mark = f"{_note_mark(attrs)} "

    def _author(self, attrs: Attrs) -> None:
        self._mark = f"{one_line(attrs.get('author', ''))}: "

    _STARTS = {**dict.fromkeys(_SHAPES, _shape), "cNvPr": _shape_named, "docPr": _shape_named,
               "compatExt": _control, "sym": _symbol,
               "r": _new_run, "p": _paragraph, "t": _run, "text": _comment, "tr": _row, "tc": _cell,
               "footnoteReference": _reference, "endnoteReference": _reference,
               "footnote": _note, "endnote": _note, "comment": _author}
    _ENDS = {**dict.fromkeys(_SHAPES, _shape_end),
             "p": _paragraph_end, "r": _run_over, "t": _run_end, "text": _comment_end, "tr": _row_end, "tc": _cell_end}


def add_part(package: Package, part: str, heading: str, to: Flow) -> None:
    """Write a part that stands beside the text, a header or comments, under its heading."""
    out = to.out
    out.head(heading)
    if not tried(lambda: parse(package.read(part), to)):
        out.lost(BESIDE)
    out.head("")  # nothing came: no heading for what follows
