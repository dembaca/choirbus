"""Small Office files made in the tests (RT-6.23 step 5), each part written by hand, so a test can
break any of them."""

import io
import zipfile

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CONTENT = "application/vnd.openxmlformats-officedocument."
WORD = CONTENT + "wordprocessingml.document.main+xml"
EXCEL = CONTENT + "spreadsheetml.sheet.main+xml"
POWERPOINT = CONTENT + "presentationml.presentation.main+xml"


def rels(*targets: tuple[str, str]) -> str:
    """A part's relationships, r1 to rn: (type, target)."""
    return "<Relationships>" + "".join(
        f'<Relationship Id="r{n}" Type="{REL}/{kind}" Target="{target}"/>'
        for n, (kind, target) in enumerate(targets, 1)) + "</Relationships>"


def pack(parts: dict[str, str | bytes], method: int = zipfile.ZIP_DEFLATED) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", method) as z:
        for name, body in parts.items():
            z.writestr(name, body)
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
