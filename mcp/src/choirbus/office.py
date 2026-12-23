"""The text of an Office file, .docx, .xlsx and .pptx (RT-6.23 step 5): Word's and PowerPoint's here,
Excel's in `sheets`. Runs in the reader's own process only (`doctext`). What the file is, its content
types say, not its name."""

from __future__ import annotations

from . import sheets
from .docout import MACROS, OLD_BINARY, XLSB, Out, Refused
from .ooxml import OFF, Attrs, Each, Flow, Package, parse, root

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
    parse(package.read(main), Flow(out))
    for kind, part in package.named(main, "header", "footer", "footnotes", "endnotes", "comments"):
        out.where = f"the {kind}"
        out.head(f"--- {kind}")
        parse(package.read(part), Flow(out))


def _pptx(package: Package, out: Out) -> None:
    main = package.main()
    rels = package.rels(main)
    ids: list[str] = []

    def see(tag: str, attrs: Attrs) -> None:
        if tag == "sldId" and "r:id" in attrs:  # a section lists its slides too, without it
            ids.append(attrs["r:id"])

    parse(package.read(main), Each(see))
    for n, rid in enumerate(ids, 1):
        out.where = f"slide {n} of {len(ids)}"
        _slide(package, rels[rid][1], n, out)


def _slide(package: Package, part: str, n: int, out: Out) -> None:
    data = package.read(part)
    hidden = root(data).get("show") in OFF
    out.line(f"--- slide {n}" + (" (hidden)" if hidden else ""))
    parse(data, Flow(out))
    for kind, extra in package.named(part, "notesSlide", "comments"):
        out.head("notes:" if kind == "notesSlide" else "comments:")
        parse(package.read(extra), Flow(out))
        out.head("")  # nothing came: no heading for the next slide


def read(data: bytes, out: Out) -> None:
    """Write the file's text to `out`."""
    if data.startswith(OLE):
        raise Refused(_ole_reason(data))
    if not data.startswith(b"PK\x03\x04"):
        raise Refused("its bytes are neither a PDF nor an Office file")
    package = Package(data)
    kind = _kind(package.main_type())
    {"docx": _docx, "pptx": _pptx, "xlsx": sheets.read}[kind](package, out)
