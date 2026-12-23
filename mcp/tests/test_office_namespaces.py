"""RT-6.23 step 5: an Office program ignores a namespace it does not know, so nothing in one switches
off a mark or stands for something of the format's own."""

import pytest

from choirbus import office
from choirbus.docout import Out, Refused
from ooxmls import REL, SPACES, STRICT, docx, line, p, pack, pptx, slide, xlsx

ROW = '<row r="1"><c r="A1"><v>1</v></c></row>'
Q = 'xmlns:q="q"'


def _read(parts) -> Out:
    out = Out()
    office.read(pack(parts), out)
    return out


def _in(parts, name: str, *swaps: tuple[str, str]):
    body = str(parts[name])
    for old, new in swaps:
        assert old in body
        body = body.replace(old, new)
    return parts | {name: body}


@pytest.mark.parametrize("state", [
    f'state="hidden" {Q} q:state="visible"', f'{Q} q:state="visible" state="hidden"',
    'state="hidden" xmlns:x="x" x:state="visible"', 'state="hidden" xmlns:w="w" w:state="visible"'])
def test_a_sheet_stays_hidden_beside_another_state(state):
    got = _read(_in(xlsx(ROW, ROW), "xl/workbook.xml", ('state="visible" r:id="r2"', f'{state} r:id="r2"')))
    assert "--- sheet 2 (hidden): S2" in got.text and got.summary == "hidden: sheets 2"


@pytest.mark.parametrize("attrs", [f'show="0" {Q} q:show="1"', f'{Q} q:show="1" show="0"', 'show="0" p:show="1"'])
def test_a_slide_stays_hidden_beside_another_show(attrs):
    assert _read(pptx(slide(line("a"), attrs))).summary == "hidden: slides 1"


@pytest.mark.parametrize("attrs", [f'hidden="1" {Q} q:hidden="0"', 'ht="0" xmlns:x="x" x:ht="15" x:hidden="0"'])
def test_a_row_stays_hidden(attrs):
    assert "1 (hidden): A=1" in _read(xlsx(ROW.replace('r="1">', f'r="1" {attrs}>', 1))).text


def _run(formatting: str) -> str:
    return f"<w:p><w:r><w:rPr>{formatting}</w:rPr><w:t>x</w:t></w:r></w:p>"


@pytest.mark.parametrize("formatting", [
    f'<w:vanish {Q} q:val="0"/>', '<w:vanish val="0"/>', '<w:vanish w:val="1" val="0"/>', '<w:vanish val="0" w:val="1"/>',
    f'<w:vanish/><q:vanish {Q} q:val="0"/>', f'<w:vanish/><q:vanish {Q} val="0"/>', '<w:vanish/><w:vanish w:val="0"/>',
    '<w:vanish/><p:vanish xmlns:p="p" w:val="0"/>', f'<w:vanish/></w:rPr><q:r {Q}/><w:rPr>'])
def test_word_s_hidden_text_stays_hidden(formatting):
    """Word's own attributes are the qualified ones."""
    assert _read(docx(_run(formatting))).text == "[hidden: x]"


def test_strict_word_s_hidden_text_is_marked_too():
    strict = STRICT + "wordprocessingml/main"
    parts = docx(_run("<w:vanish/>") + _run('<w:vanish w:val="0"/>'))
    assert _read(_in(parts, "word/document.xml", ('xmlns:w="w"', f'xmlns:w="{strict}"'))).text == "[hidden: x]\nx"


@pytest.mark.parametrize("more", [
    f'<q:cNvPr {Q} hidden="0"/>', '<p:cNvPr id="3" hidden="0"/>', f'<q:compatExt {Q}/>', f'<q:sp {Q}><q:cNvPr/></q:sp>'])
def test_a_shape_stays_hidden(more):
    shape = f'<p:sp><p:nvSpPr><p:cNvPr id="2" {Q} q:hidden="0" hidden="1"/>{more}</p:nvSpPr>{line("a")}</p:sp>'
    assert _read(pptx(slide(shape))).text == "--- slide 1\n(hidden) a"


@pytest.mark.parametrize("foreign", [
    f'<q:row {Q} r="9"><c r="A9"><v>9</v></c></q:row>', f"<q:x {Q}>{ROW}</q:x>", f'<w:row xmlns:w="w">{ROW}</w:row>',
    f'<s:x xmlns:s="{STRICT}spreadsheetml/main">{ROW}</s:x>'])
def test_a_foreign_element_is_passed_over_with_all_it_holds(foreign):
    assert _read(xlsx(foreign + ROW)).text == "--- sheet 1: S1\n1: A=1"


def test_a_foreign_sheet_is_no_sheet():
    got = _read(_in(xlsx(ROW), "xl/workbook.xml", ("<sheets>", f'<sheets><q:sheet {Q} name="no" r:id="r1"/>')))
    assert got.text == "--- sheet 1: S1\n1: A=1"


def test_of_two_relationships_the_format_s_own_counts():
    other = f'{STRICT}officeDocument/relationships'
    got = _read(_in(xlsx(ROW, ""), "xl/workbook.xml", ('r:id="r1"', f'r:id="r1" xmlns:s="{other}" s:id="r2"')))
    assert "1: A=1" in got.text


def test_a_part_of_an_unknown_namespace_is_not_read_and_counted():
    got = _read(docx(p("x"), header=f"<q:hdr {Q}>{p('no')}</q:hdr>".replace("<w:p>", '<w:p xmlns:w="w">')))
    assert got.text == "x" and "1 of the headers" in got.summary


@pytest.mark.parametrize("date1904, day", [("1", "1904-01-02"), ("0", "1900-01-01")])
def test_excel_s_extension_of_the_same_name_leaves_the_first_day_alone(date1904, day):
    """<x15:workbookPr> stands in most files of a newer Excel, without the attribute."""
    own = f'<workbookPr date1904="{date1904}"/><x15:workbookPr xmlns:x15="x15" chartTrackingRefBase="1"/><sheets>'
    parts = xlsx('<row r="1"><c r="A1" s="0"><v>1</v></c></row>', styles='<cellXfs><xf numFmtId="14"/></cellXfs>')
    assert _read(_in(parts, "xl/workbook.xml", ("<sheets>", own))).text.endswith(f"A={day}")


def _either(needs: str, declared: str = "") -> str:
    return (f'<mc:AlternateContent {declared}><mc:Choice Requires="{needs}">{p("new")}</mc:Choice>'
            f'<mc:Choice Requires="{needs}">{p("second")}</mc:Choice><mc:Fallback>{p("old")}</mc:Fallback></mc:AlternateContent>')


@pytest.mark.parametrize("needs, told", [
    ("wps", "new"), ("wps w", "new"), ("q", "old"), ("wps q", "old"), ("", "old"), ("undeclared", "old"), ("xdr", "old")])
def test_of_alternatives_the_one_a_person_sees_is_told(needs, told):
    """Word shows the fallback of a choice that needs what it does not know."""
    declared = f'xmlns:wps="{SPACES["wps"]}" xmlns:xdr="{SPACES["xdr"]}" {Q}'
    assert _read(docx(_either(needs, declared) + p("after"))).text == f"{told}\nafter"


def test_alternatives_inside_a_choice_leave_the_ones_around_it_alone():
    inside = f'<mc:AlternateContent><mc:Choice {Q} Requires="q">{p("no")}</mc:Choice></mc:AlternateContent>'
    around = _either("wps", f'xmlns:wps="{SPACES["wps"]}"').replace(p("new"), p("new") + inside)
    assert _read(docx(around)).text == "new"


def test_an_emoji_as_word_writes_it_is_in_the_text():
    """The choice names the character by number; the character itself stands in the fallback."""
    emoji = ('<w:r><w:rPr><mc:AlternateContent><mc:Choice Requires="w16se"/><mc:Fallback>'
             '<w:rFonts w:ascii="Segoe UI Emoji"/></mc:Fallback></mc:AlternateContent></w:rPr><mc:AlternateContent>'
             '<mc:Choice Requires="w16se"><w16se:symEx w16se:font="Segoe UI Emoji" w16se:char="1F60A"/></mc:Choice>'
             "<mc:Fallback><w:t>\U0001f60a</w:t></mc:Fallback></mc:AlternateContent></w:r>")
    body = f'<w:p xmlns:w16se="w16se"><w:r><w:t>Status: </w:t></w:r>{emoji}<w:r><w:t> done</w:t></w:r></w:p>'
    got = _read(docx(body))
    assert (got.text, got.summary) == ("Status: \U0001f60a done", "")


def test_a_namespace_that_begins_like_the_one_of_alternatives_is_unknown():
    like = SPACES["mc"] + "x"
    parts = _in(docx(_either("q", Q) + p("after")), "word/document.xml", ('xmlns:mc="mc"', f'xmlns:mc="{like}"'))
    assert _read(parts).text == "after"


def test_a_slide_inside_alternatives_is_not_read_and_counted():
    """Nobody could tell whether it is hidden: a part's first element says that."""
    hidden = slide(line("a"), 'show="0"').replace("<p:sld", "<mc:AlternateContent><mc:Fallback><p:sld", 1)
    parts = pptx(slide(line("b")), hidden.replace("Content>", 'Content xmlns:mc="mc">', 1) + "</mc:Fallback></mc:AlternateContent>")
    got = _read(parts)
    assert got.text.endswith("--- slide 2") and got.summary == "1 of 2 slides could not be read in full"


def _with_first_rel(kind: str):
    parts = docx(p("seen"))
    first = f'<Relationship Id="x" Type="{kind}" Target="other.xml"/>'
    return _in(parts, "_rels/.rels", ("<Relationships>", f"<Relationships>{first}")) | {
        "other.xml": str(parts["word/document.xml"]).replace("seen", "not seen")}


def test_a_relationship_of_an_unknown_type_names_no_main_part():
    assert _read(_with_first_rel("urn:nobody-s/officeDocument")).text == "seen"


def test_two_main_parts_are_refused():
    with pytest.raises(Refused, match="two main parts"):
        _read(_with_first_rel(f"{REL}/officeDocument"))
