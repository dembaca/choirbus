"""RT-6.23 step 5: text of an element the format does not know is not told, since an Office program
ignores it; the note counts such elements, for a newer program may show them."""

import pytest

from choirbus import office
from choirbus.docout import Out
from ooxmls import SPACES, docx, line, p, pack, pptx, rels, slide, xlsx

Q = 'xmlns:q="q"'
ROW = '<row r="1"><c r="A1"><v>1</v></c></row>'
TEXT = f"<q:x {Q}><q:y>one</q:y><q:y>two</q:y></q:x>"


def _read(parts) -> Out:
    out = Out()
    office.read(pack(parts), out)
    return out


def _note(count: int) -> str:
    return f"not shown: text in unknown elements ({count})" if count else ""


@pytest.mark.parametrize("body, count", [
    (TEXT, 1), (TEXT * 3, 3), (f"<q:x {Q}/>", 0), (f"<q:x {Q}> \n <q:y/></q:x>", 0), (f"<q:x {Q}>{p('in it')}</q:x>", 1),
    (f"<w:p><w:del>{TEXT}</w:del></w:p>", 0), (f"<q:x {Q}>a</q:x><q:x {Q}/>", 1)])
def test_the_outermost_unknown_element_with_text_is_counted(body, count):
    got = _read(docx(p("x") + body))
    assert (got.text, got.summary) == ("x", _note(count))


def test_the_text_a_document_wants_shown_all_the_same_is_counted():
    """mc:ProcessContent names an unknown element whose content a person does see."""
    body = f'<w:body mc:Ignorable="q" mc:ProcessContent="q:x" {Q}><q:x>{p("seen")}</q:x>'
    parts = docx(p("x"))
    assert _read(parts | {"word/document.xml": str(parts["word/document.xml"]).replace("<w:body>", body)}).summary == _note(1)


@pytest.mark.parametrize("parts", [
    xlsx(ROW + TEXT), xlsx(ROW, strings=f"<si><t>a</t>{TEXT}</si>"), pptx(slide(line("a") + TEXT)),
    docx(p("x"), header=f'<w:hdr xmlns:w="w">{TEXT}</w:hdr>'),
    xlsx(ROW) | {"xl/_rels/sheet1.xml.rels": rels(("comments", "c.xml")), "xl/c.xml": f"<comments>{TEXT}</comments>"},
], ids=["cells", "the cells' texts", "a slide", "a header", "comments"])
def test_it_is_counted_in_every_part_text_comes_from(parts):
    assert _read(parts).summary == _note(1)


SYMBOL = '<w:sym w:font="Wingdings" w:char="F0FE"/>'
EMOJI = '<w16se:symEx xmlns:w16se="w16se" w16se:font="Segoe UI Emoji" w16se:char="1F60A"/>'


@pytest.mark.parametrize("run, note", [
    (SYMBOL, "not shown: symbols"), (SYMBOL * 2, "not shown: symbols"), (EMOJI, "not shown: symbols"),
    (f'<mc:AlternateContent xmlns:w16se="w16se"><mc:Choice Requires="w16se">{EMOJI}</mc:Choice></mc:AlternateContent>', _note(1)),
    (f"<w:rPr>{SYMBOL}</w:rPr>", ""), ('<a:sym xmlns:a="a" typeface="Wingdings"/>', "")],
    ids=["a symbol", "two", "an emoji", "an emoji without its fallback", "formatting", "a font"])
def test_a_character_named_by_its_number_is_noted(run, note):
    """An arrow or a ticked box in a form: without the note an agent would miss just the tick."""
    got = _read(docx(f"<w:p><w:r><w:t>Yes</w:t></w:r><w:r>{run}</w:r></w:p>"))
    assert (got.text, got.summary) == ("Yes", note)


def test_a_part_that_only_lists_things_counts_none():
    parts = xlsx(ROW, styles=TEXT)
    parts["xl/workbook.xml"] = str(parts["xl/workbook.xml"]).replace("<sheets>", f"{TEXT}<sheets>")
    assert _read(parts).summary == ""


def _either(first: str, *others: str) -> str:
    return (f'<mc:AlternateContent xmlns:wps="{SPACES["wps"]}" {Q}><mc:Choice Requires="{first}">{p("new")}</mc:Choice>'
            f'{"".join(others)}</mc:AlternateContent>')


FALLBACK = f"<mc:Fallback>{p('old')}</mc:Fallback>"


@pytest.mark.parametrize("body, text, count", [
    (_either("wps", FALLBACK), "new", 0), (_either("q", FALLBACK), "old", 0), (_either("q"), "", 1),
    (_either("q", "<mc:Fallback/>"), "", 0), (_either("q", f'<mc:Choice Requires="q">{p("b")}</mc:Choice>'), "", 1),
    (_either("wps", FALLBACK) + TEXT, "new", 1), (_either("wps", f"<mc:other>{p('b')}</mc:other>"), "new", 1)])
def test_an_alternative_not_chosen_is_not_counted(body, text, count):
    """But alternatives of which none is told are: their text stands nowhere."""
    got = _read(docx(body + p("x")))
    assert (got.text, got.summary) == (f"{text}\nx".strip(), _note(count))
