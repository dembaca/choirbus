"""The text of an Office file, .docx, .xlsx and .pptx (RT-6.23 step 5): Word's and PowerPoint's here,
Excel's in `sheets`. Runs in the reader's own process only (`doctext`). What the file is, its content
types say, not its name."""

from __future__ import annotations

from functools import partial

from . import sheets
from .docout import MACROS, OLD_BINARY, XLSB, Out, Refused
from .officexml import OFF, Attrs, Each, parse
from .ooxml import Flow, Package, add_part, tried

OLE = bytes.fromhex("d0cf11e0a1b11ae1")


def _ole_reason(data: bytes) -> str:
    """An OLE container: a protected Office file, or one of the formats before 2007."""
    if "EncryptedPackage".encode("utf-16-le") in data:
        return "password protected"
    return OLD_BINARY


_NOT_READ = {"sheet.binary": XLSB, "macroenabled": MACROS}  # in this order: an .xlsb's type says both
_KINDS = {"wordprocessingml": "docx", "spreadsheetml": "xlsx", "presentationml": "pptx"}


def _named(content_type: str, words: dict[str, str]) -> str:
    """What the first of these words in the content type stands for, else nothing."""
    return next((what for word, what in words.items() if word in content_type), "")


def _kind(content_type: str) -> str:
    """docx, xlsx or pptx by the main part's content type; refuses what is not read."""
    if why := _named(content_type, _NOT_READ):
        raise Refused(why)
    if kind := _named(content_type, _KINDS):
        return kind
    raise Refused("no Word, Excel or PowerPoint file")


def _docx(package: Package, out: Out) -> None:
    main = package.main()
    if not tried(partial(_text, package, main, out)):
        out.broken = True
        out.note("the main text ends where the file is broken")
    for kind, part in package.beside(main, out, "header", "footer", "footnotes", "endnotes", "comments"):
        out.where = f"the {kind}"
        add_part(package, part, f"--- {kind}", Flow(out))


def _slides(package: Package) -> list[str]:
    """The slides' parts in the order shown, "" for one that no relationship names."""
    main = package.main()
    rels = package.rels(main)
    ids: list[str] = []

    def see(tag: str, attrs: Attrs) -> None:
        if tag == "sldId" and "r:id" in attrs:  # a section lists its slides too, without it
            ids.append(attrs["r:id"])

    parse(package.read(main), Each(see))
    return [rels.get(rid, ("", ""))[1] for rid in ids]


def _hidden(package: Package, slides: list[str]) -> set[str]:
    """Which slides are hidden, by a look at the beginning of each."""
    found: set[str] = set()

    def look(part: str) -> None:
        if package.root(part).get("show") in OFF:
            found.add(part)

    for part in dict.fromkeys(slides):
        tried(partial(look, part))
    return found


def _pptx(package: Package, out: Out) -> None:
    slides = _slides(package)
    hidden = _hidden(package, slides)
    out.hidden("slides", [n for n, part in enumerate(slides, 1) if part in hidden])
    for n, part in enumerate(slides, 1):
        out.where = f"slide {n} of {len(slides)}"
        out.line(f"--- slide {n}" + (" (hidden)" if part in hidden else ""))
        if not tried(partial(_text, package, part, out)):
            out.lost("slides", len(slides))
        for kind, extra in package.beside(part, out, "notesSlide", "comments"):
            add_part(package, extra, "notes:" if kind == "notesSlide" else "comments:", Flow(out))


def _text(package: Package, part: str, out: Out) -> None:
    parse(package.read(part), Flow(out))


def read(data: bytes, out: Out) -> None:
    """Write the file's text to `out`."""
    if data.startswith(OLE):
        raise Refused(_ole_reason(data))
    if not data.startswith(b"PK\x03\x04"):
        raise Refused("its bytes are neither a PDF nor an Office file")
    package = Package(data)
    kind = _kind(package.main_type())
    {"docx": _docx, "pptx": _pptx, "xlsx": sheets.read}[kind](package, out)
    if out.broken and not out.text.strip():
        raise Refused("broken or not a valid file")
