"""RT-6.23 step 5: what a person sees in Excel is in the text, or the note names it."""

import pytest

from choirbus import office
from choirbus.docout import Out
from ooxmls import REL, pack, rels, xlsx

ONE = '<row r="1"><c r="A1"><v>1</v></c></row>'


def _read(parts) -> Out:
    out = Out()
    office.read(pack(parts), out)
    return out


def _with(after: str = "", *beside: tuple[str, str, str], cells: str = ONE) -> Out:
    """A sheet with elements after its cells, and parts beside it: (type, name, content)."""
    parts = xlsx(cells)
    parts["xl/sheet1.xml"] = str(parts["xl/sheet1.xml"]).replace("</worksheet>", after + "</worksheet>")
    parts["xl/_rels/sheet1.xml.rels"] = rels(*((kind, name) for kind, name, _ in beside))
    return _read(parts | {f"xl/{name}": body for _, name, body in beside})


def test_a_text_the_file_does_not_hold_is_explained():
    got = _with(cells='<row r="1"><c r="A1" t="s"><v>7</v></c></row>')
    assert got.text.endswith("1: A=?")
    assert got.summary == "a cell shown as ? names a text the file does not hold"


def test_the_beta_s_shared_strings_are_read():
    """Excel 2007's betas called the element sstItem."""
    got = _read(xlsx('<row r="1"><c r="A1" t="s"><v>0</v></c></row>', strings="<sstItem><t>Lorem</t></sstItem>"))
    assert got.text.endswith("1: A=Lorem") and got.summary == ""


def test_strings_no_cell_names_are_no_part_of_the_text():
    """Leftovers of deleted cells: Excel shows them nowhere."""
    got = _read(xlsx(ONE, strings="<si><t>left over</t></si>"))
    assert got.text == "--- sheet 1: S1\n1: A=1" and got.summary == ""


def test_the_headers_of_the_first_and_of_even_pages():
    got = _with("<headerFooter><evenHeader>&amp;Ceven</evenHeader><firstFooter>first</firstFooter>"
                "<oddHeader>&amp;L&amp;G</oddHeader></headerFooter>")
    assert got.text.endswith("1: A=1\nheader of even pages: even\nfooter of the first page: first")
    assert got.summary == "not shown: images"


def test_the_message_beside_a_chosen_cell():
    got = _with('<dataValidations><dataValidation sqref="C6" promptTitle="Count" prompt="A whole number"/>'
                '<dataValidation sqref="C7" error="wrong"/></dataValidations>')
    assert got.text.endswith("1: A=1\ninput message at C6: Count A whole number")


VML = '<xml><x:ClientData ObjectType="{}"/><br></xml>'  # not closed: Excel writes it so


@pytest.mark.parametrize("after, beside, note", [
    ('<controls><control name="Box"><from><col>1</col><row>2</row></from></control></controls>', (), "form controls"),
    ("", (("vmlDrawing", "a.vml", VML.format("Button")),), "form controls"),
    ("", (("vmlDrawing", "a.vml", VML.format("Note")),), ""),
    ("<oleObjects><oleObject/></oleObjects>", (), "embedded objects"),
    ("<picture/>", (), "images"),
    ("", (("drawing", "d.xml", "<wsDr><slicer/></wsDr>"),), "slicers"),
])
def test_what_the_text_cannot_hold_is_named(after, beside, note):
    got = _with(after, *beside)
    assert got.summary == (f"not shown: {note}" if note else "") and got.text.endswith("1: A=1")


def test_an_error_kept_in_place_of_a_picture():
    got = _with(cells='<row r="1"><c r="A1" t="e" vm="1"><v>#VALUE!</v></c></row>')
    assert got.summary == "not shown: pictures and linked values in cells"


@pytest.mark.parametrize("on_opening, note", [
    ("1", "not shown: what a pivot table computes when the file is opened"), ("0", "")])
def test_a_pivot_table_filled_on_opening(on_opening, note):
    """Google Sheets writes its cells empty: Excel computes them."""
    parts = xlsx(ONE)
    parts["xl/_rels/sheet1.xml.rels"] = rels(("pivotTable", "pivot.xml"))
    parts["xl/pivot.xml"] = "<pivotTableDefinition/>"
    parts["xl/_rels/pivot.xml.rels"] = rels(("pivotCacheDefinition", "cache.xml"))
    parts["xl/cache.xml"] = f'<pivotCacheDefinition refreshOnLoad="{on_opening}"/>'
    assert _read(parts).summary == note


THREAD = "<ThreadedComments><threadedComment ref='A1'><text>why 1?</text></threadedComment></ThreadedComments>"
LEGACY = "<comments><commentList><comment ref='A1'><text><t>why 1?</t></text></comment></commentList></comments>"


def test_a_thread_of_comments_is_read_once():
    thread, legacy = ("threadedComment", "t.xml", THREAD), ("comments", "c.xml", LEGACY)
    assert _with("", thread).text.endswith("1: A=1\ncomments:\nwhy 1?")
    assert _with("", thread, legacy).text.endswith("1: A=1\ncomments:\nA1: why 1?")


@pytest.mark.parametrize("kind, note", [
    ("chartsheet", "charts"), ("xlMacrosheet", "macro sheets"), ("other", "sheets of an unknown kind")])
def test_a_sheet_that_is_no_table_of_cells(kind, note):
    parts = xlsx("")
    parts["xl/_rels/workbook.xml.rels"] = rels((kind, "sheet1.xml"))
    parts["xl/sheet1.xml"] = '<chartsheet><headerFooter><oddHeader>Top</oddHeader></headerFooter></chartsheet>'
    parts["xl/_rels/sheet1.xml.rels"] = rels(("drawing", "d.xml"))
    parts["xl/d.xml"] = f'<wsDr xmlns:r="{REL}" xmlns:c="c"><c:chart r:id="r1"/></wsDr>'
    got = _read(parts)
    assert got.summary == f"not shown: {note}"
    assert got.text == "--- sheet 1: S1" + ("\nheader: Top" if kind == "chartsheet" else "")


def test_a_drawing_without_text_leaves_no_heading_for_the_next_sheet():
    parts = xlsx(ONE, ONE)
    parts["xl/_rels/sheet1.xml.rels"] = rels(("drawing", "d.xml"))
    parts["xl/d.xml"] = '<wsDr xmlns:a="a"><a:blip/></wsDr>'
    assert _read(parts).text == "--- sheet 1: S1\n1: A=1\n--- sheet 2: S2\n1: A=1"
