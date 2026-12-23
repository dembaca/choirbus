"""Small Office files made in the tests (RT-6.23 step 5), each part written by hand, so a test can
break any of them. The tests write a namespace short, `xmlns:w="w"` or none on a part's first element;
`pack` puts the real one in."""

import io
import re
import zipfile

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CONTENT = "application/vnd.openxmlformats-officedocument."
WORD = CONTENT + "wordprocessingml.document.main+xml"
EXCEL = CONTENT + "spreadsheetml.sheet.main+xml"
POWERPOINT = CONTENT + "presentationml.presentation.main+xml"


OPEN, STRICT = "http://schemas.openxmlformats.org/", "http://purl.oclc.org/ooxml/"
MS = "http://schemas.microsoft.com/office/"
SPACES = {"w": OPEN + "wordprocessingml/2006/main", "x": OPEN + "spreadsheetml/2006/main",
          "p": OPEN + "presentationml/2006/main", "a": OPEN + "drawingml/2006/main",
          "c": OPEN + "drawingml/2006/chart", "xdr": OPEN + "drawingml/2006/spreadsheetDrawing", "mc": OPEN + "markup-compatibility/2006",
          "wp": OPEN + "drawingml/2006/wordprocessingDrawing", "wps": MS + "word/2010/wordprocessingShape",
          "a14": MS + "drawing/2010/main", "x15": MS + "spreadsheetml/2010/11/main", "w16se": MS + "word/2015/wordml/symex",
          "q": "urn:nobody-s"}
_FIRST = {"Types": OPEN + "package/2006/content-types", "Relationships": OPEN + "package/2006/relationships",
          "ThreadedComments": MS + "spreadsheetml/2018/threadedcomments", "wsDr": SPACES["xdr"],
          **dict.fromkeys(("workbook", "worksheet", "sst", "styleSheet", "comments", "pivotTableDefinition",
                           "pivotCacheDefinition", "chartsheet"), SPACES["x"])}


def _spaced(xml: str) -> str:
    """The part with its real namespaces."""
    xml = re.sub(r'xmlns:(\w+)="(\w+)"', lambda m: f'xmlns:{m[1]}="{SPACES.get(m[2], m[2])}"', xml)
    first = re.search(r"<(\w+)([^>]*)", xml)
    space = _FIRST.get(first[1]) if first else None
    if space and "xmlns=" not in first[2]:
        xml = f'{xml[:first.end(1)]} xmlns="{space}"{xml[first.end(1):]}'
    return xml


def rels(*targets: tuple[str, str]) -> str:
    """A part's relationships, r1 to rn: (type, target)."""
    return "<Relationships>" + "".join(
        f'<Relationship Id="r{n}" Type="{REL}/{kind}" Target="{target}"/>'
        for n, (kind, target) in enumerate(targets, 1)) + "</Relationships>"


def pack(parts: dict[str, str | bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as z:
        for name, body in parts.items():
            z.writestr(name, _spaced(body) if isinstance(body, str) else body)
    return out.getvalue()


def office(main: str, content_type: str, parts: dict[str, str | bytes]) -> dict[str, str | bytes]:
    return {"[Content_Types].xml": f'<Types><Override PartName="/{main}" ContentType="{content_type}"/></Types>',
            "_rels/.rels": rels(("officeDocument", main)), **parts}


def p(text: str) -> str:
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


def document(body: str) -> str:
    return f'<w:document xmlns:w="w" xmlns:r="{REL}" xmlns:mc="mc"><w:body>{body}</w:body></w:document>'


def docx(body: str, content_type: str = WORD, **more: str | bytes) -> dict[str, str | bytes]:
    """A Word file's parts; more: header="..." and the like, each a part of that type."""
    parts: dict[str, str | bytes] = {"word/document.xml": document(body)}
    parts["word/_rels/document.xml.rels"] = rels(*((kind, f"{kind}.xml") for kind in more))
    parts |= {f"word/{kind}.xml": body for kind, body in more.items()}
    return office("word/document.xml", content_type, parts)


def xlsx(*sheets: str, strings: str = "", styles: str = "", states: tuple[str, ...] = ()) -> dict[str, str | bytes]:
    """An Excel file's parts; each sheet is its rows, named S1, S2, ...; states: visible, hidden, ..."""
    names = [("worksheet", f"sheet{n}.xml") for n in range(1, len(sheets) + 1)]
    extra = [("sharedStrings", "strings.xml"), ("styles", "styles.xml")]
    listed = "".join(f'<sheet name="S{n}" state="{(*states, *["visible"] * n)[n - 1]}" r:id="r{n}"/>'
                     for n in range(1, len(sheets) + 1))
    parts: dict[str, str | bytes] = {
        "xl/workbook.xml": f'<workbook xmlns:r="{REL}"><sheets>{listed}</sheets></workbook>',
        "xl/_rels/workbook.xml.rels": rels(*names, *extra),
        "xl/strings.xml": f"<sst>{strings}</sst>", "xl/styles.xml": f"<styleSheet>{styles}</styleSheet>"}
    parts |= {f"xl/sheet{n}.xml": f"<worksheet><sheetData>{rows}</sheetData></worksheet>"
              for n, rows in enumerate(sheets, 1)}
    return office("xl/workbook.xml", EXCEL, parts)


def slide(body: str, attrs: str = "") -> str:
    return f'<p:sld xmlns:p="p" xmlns:a="a" {attrs}>{body}</p:sld>'


def line(text: str) -> str:
    return f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p>"


def pptx(*slides: str, content_type: str = POWERPOINT, **more: str | bytes) -> dict[str, str | bytes]:
    """A PowerPoint file's parts, shown in the order given; more: parts of the first slide by type."""
    listed = "".join(f'<p:sldId id="{n + 255}" r:id="r{n}"/>' for n in range(1, len(slides) + 1))
    parts: dict[str, str | bytes] = {
        "ppt/presentation.xml": f'<p:presentation xmlns:p="p" xmlns:r="{REL}"><p:sldIdLst>{listed}'
                                '</p:sldIdLst><p:ext><p:sldId id="256"/></p:ext></p:presentation>',
        "ppt/_rels/presentation.xml.rels": rels(*(("slide", f"slide{n}.xml") for n in range(1, len(slides) + 1))),
        "ppt/_rels/slide1.xml.rels": rels(*((kind, f"{kind}.xml") for kind in more))}
    parts |= {f"ppt/slide{n}.xml": body for n, body in enumerate(slides, 1)}
    parts |= {f"ppt/{kind}.xml": body for kind, body in more.items()}
    return office("ppt/presentation.xml", content_type, parts)
