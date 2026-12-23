"""RT-6.23 step 5: a broken part of an Office file costs that part, and the note counts it."""

import pytest

from choirbus import office
from choirbus.docout import Out, Refused
from ooxmls import document, docx, line, p, pack, pptx, rels, slide, xlsx

ONE = '<row r="1"><c r="A1"><v>1</v></c></row>'
CUT = "<x"  # XML that ends in the middle
BESIDE = "of the headers, notes, comments and drawings could not be read in full"


def _read(parts) -> Out:
    out = Out()
    office.read(pack(parts), out)
    return out


def _without(parts, name: str):
    return {k: v for k, v in parts.items() if k != name}


THREE = pptx(slide(line("a")), slide(line("b")), slide(line("c")))
RELS = "ppt/_rels/presentation.xml.rels"


@pytest.mark.parametrize("parts, middle", [
    (_without(THREE, "ppt/slide2.xml"), ""),
    (THREE | {RELS: str(THREE[RELS]).replace('Id="r2"', 'Id="r9"')}, ""),
    (THREE | {"ppt/slide2.xml": slide(line("b"))[:-8]}, "b\n"),
], ids=["no part", "no relationship", "XML that ends"])
def test_one_broken_slide(parts, middle):
    got = _read(parts)
    assert got.text == f"--- slide 1\na\n--- slide 2\n{middle}--- slide 3\nc"
    assert got.summary == "1 of 3 slides could not be read in full"


@pytest.mark.parametrize("body", [None, "<worksheet><sheetData>" + ONE])
def test_one_broken_sheet(body):
    parts = _without(xlsx(ONE, ONE), "xl/sheet1.xml") | ({"xl/sheet1.xml": body} if body else {})
    got = _read(parts)
    assert got.text.endswith("--- sheet 2: S2\n1: A=1")
    assert got.summary == "1 of 2 sheets could not be read in full"


def test_a_broken_sheet_keeps_its_comments():
    parts = xlsx("") | {"xl/sheet1.xml": CUT, "xl/_rels/sheet1.xml.rels": rels(("comments", "c.xml")),
                        "xl/c.xml": '<comments><comment ref="A1"><text><t>c</t></text></comment></comments>'}
    assert _read(parts).text == "--- sheet 1: S1\ncomments:\nA1: c"


@pytest.mark.parametrize("name", ["xl/strings.xml", "xl/styles.xml"])
def test_broken_texts_or_formats_of_the_cells(name):
    got = _read(xlsx(ONE) | {name: CUT})
    assert got.text.endswith("1: A=1")
    assert got.summary == "1 of the lists of texts and formats the cells need could not be read in full"


@pytest.mark.parametrize("parts", [
    docx(p("x"), header=CUT), docx(p("x"), comments=CUT), docx(p("x")) | {"word/_rels/document.xml.rels": CUT},
], ids=["a header", "comments", "the list of them"])
def test_a_broken_part_beside_word_s_text(parts):
    got = _read(parts)
    assert (got.text, got.summary) == ("x", f"1 {BESIDE}")


@pytest.mark.parametrize("kind", ["comments", "drawing", "pivotTable"])
def test_a_broken_part_beside_the_cells(kind):
    parts = xlsx(ONE, ONE) | {"xl/_rels/sheet1.xml.rels": rels((kind, "x.xml")), "xl/x.xml": CUT,
                              "xl/_rels/x.xml.rels": CUT}
    got = _read(parts)
    assert (got.text, got.summary) == ("--- sheet 1: S1\n1: A=1\n--- sheet 2: S2\n1: A=1", f"1 {BESIDE}")


def test_broken_notes_of_a_slide():
    got = _read(pptx(slide(line("a")), slide(line("b")), notesSlide=CUT))
    assert (got.text, got.summary) == ("--- slide 1\na\n--- slide 2\nb", f"1 {BESIDE}")


@pytest.mark.parametrize("missing, count", [(("header",), 1), (("header", "comments"), 2)])
def test_a_part_the_file_names_and_does_not_have_is_counted(missing, count):
    parts = docx(p("x"), header="", comments="", footer='<w:ftr xmlns:w="w"/>')
    for kind in ("header", "comments"):
        parts[f"word/{kind}.xml"] = '<w:x xmlns:w="w"/>'
    for kind in missing:
        del parts[f"word/{kind}.xml"]
    assert _read(parts).summary == f"{count} {BESIDE}"


@pytest.mark.parametrize("name", ["xl/styles.xml", "xl/strings.xml"])
def test_missing_formats_or_texts_of_the_cells_are_counted(name):
    """Without the styles a date shows as its number."""
    got = _read(_without(xlsx(ONE), name))
    assert got.summary == "1 of the lists of texts and formats the cells need could not be read in full"


def test_a_missing_part_beside_the_cells_is_counted():
    parts = xlsx(ONE) | {"xl/_rels/sheet1.xml.rels": rels(("drawing", "no.xml"), ("pivotTable", "no.xml"))}
    assert _read(parts).summary == f"2 {BESIDE}"


def test_word_s_text_ends_where_it_breaks_and_the_header_follows():
    got = _read(docx("", header=f'<w:hdr xmlns:w="w">{p("top")}</w:hdr>') | {"word/document.xml": document(p("a"))[:-9]})
    assert got.text == "a\n--- header\ntop" and got.summary == "the main text ends where the file is broken"


def test_a_file_without_a_readable_word_is_refused():
    with pytest.raises(Refused, match="broken or not a valid file"):
        _read(docx("") | {"word/document.xml": CUT})


NINES = "9" * 5_000  # more digits than Python turns into a number


@pytest.mark.parametrize("cell, shown", [
    ('<c r="A1" s="1"><v>2958465.9999999</v></c>', "2958465.9999999"), ('<c r="A1" s="1"><v>soon</v></c>', "soon"),
    ('<c r="A1" s="x"><v>5</v></c>', "5"), ('<c r="A1" s="-1"><v>5</v></c>', "5"), (f'<c r="A1" s="{NINES}"><v>5</v></c>', "5"),
    ('<c r="A1" t="s"><v>x</v></c>', "?"), ('<c r="A1" t="s"><v>-1</v></c>', "?"), (f'<c r="A1" t="s"><v>{NINES}</v></c>', "?")])
def test_a_bad_value_costs_its_cell_only(cell, shown):
    styles = '<cellXfs><xf numFmtId="x"/><xf numFmtId="14"/></cellXfs>'
    got = _read(xlsx(f'<row r="1">{cell}<c r="B1"><v>2</v></c></row>', strings="<si><t>s</t></si>", styles=styles))
    assert got.text.endswith(f"1: A={shown} | B=2") and "could not" not in got.summary


@pytest.mark.parametrize("before", [
    '<cols><col min="x" max="2" hidden="1"/><col hidden="1"/><col min="3" max="2" hidden="1"/></cols>',
    '<cols><col min="1" max="2" width="wide"/></cols>', '<sheetFormatPr defaultColWidth="x"/>',
    f'<cols><col min="1" max="{NINES}" hidden="1"/></cols>'])
def test_a_bad_size_or_number_hides_no_column(before):
    parts = xlsx('<row r="x" ht="tall"><c r="A1"><v>1</v></c></row>')
    parts["xl/sheet1.xml"] = str(parts["xl/sheet1.xml"]).replace("<sheetData>", before + "<sheetData>")
    got = _read(parts)
    assert (got.text, got.summary) == ("--- sheet 1: S1\n1: A=1", "")


@pytest.mark.parametrize("bad, why", [
    ("<!DOCTYPE x>" + slide(line("b")), "its XML has a DTD"), (slide("<a>" * 300 + "</a>" * 300), "nested too deep")])
def test_a_refusal_for_safety_still_refuses_the_whole_file(bad, why):
    with pytest.raises(Refused, match=why):
        _read(pptx(slide(line("a")), bad))
    with pytest.raises(Refused, match=why):
        _read(pptx(slide(line("a")), notesSlide=bad))
