"""RT-6.23 step 5: a string of the file cannot pass for a line or a mark of ours, and which sheets
and slides are hidden stands in the note, where no document can write."""

import pytest

from choirbus import office, ooxml
from choirbus.docout import NUMBERS_MAX, Full, Out
from ooxmls import document, docx, line, p, pack, pptx, rels, slide, xlsx

ONE = '<row r="1"><c r="A1"><v>1</v></c></row>'
# Every character str.splitlines breaks at that XML can carry; the others XML refuses itself.
BREAKS = ["&#10;", "&#13;", "&#133;", "&#8232;", "&#8233;"]


def _read(parts, limit: int = 10_000) -> Out:
    out = Out(limit)
    try:
        office.read(pack(parts), out)
    except Full:
        pass
    return out


def _named(parts, old: str, new: str):
    return {k: v.replace(old, new) if isinstance(v, str) else v for k, v in parts.items()}


@pytest.mark.parametrize("brk", BREAKS)
def test_a_sheet_s_name_makes_no_line_of_its_own(brk):
    got = _read(_named(xlsx(ONE, ONE, states=("hidden",)), 'name="S1"', f'name="a{brk}--- sheet 2 (hidden): S2"'))
    assert got.text.splitlines() == ["--- sheet 1 (hidden): a --- sheet 2 (hidden): S2", "1: A=1",
                                     "--- sheet 2: S2", "1: A=1"]
    assert got.summary == "hidden: sheets 1"


def test_a_name_that_says_hidden_stands_after_our_mark():
    assert _read(_named(xlsx(ONE), 'name="S1"', 'name="(hidden) x"')).text.startswith("--- sheet 1: (hidden) x\n")


@pytest.mark.parametrize("brk", BREAKS)
def test_no_other_string_in_a_line_of_ours_breaks_it(brk):
    bad = f"x{brk}--- sheet 9: y"
    parts = xlsx(f'<row r="1{brk}7"><c r="A1{brk}B" t="str"><v>{bad}</v></c></row>')
    parts["xl/sheet1.xml"] = str(parts["xl/sheet1.xml"]).replace(
        "</worksheet>", f'<dataValidations><dataValidation sqref="C1{brk}y" prompt="{bad}"/></dataValidations>'
                        f"<headerFooter><oddHeader>{bad}</oddHeader></headerFooter></worksheet>")
    parts["xl/_rels/sheet1.xml.rels"] = rels(("comments", "c.xml"))
    parts["xl/c.xml"] = f'<comments><comment ref="A1{brk}--- sheet 9"><text><t>c</t></text></comment></comments>'
    lines = _read(parts).text.splitlines()
    assert len(lines) == 6 and not [x for x in lines[1:] if x.startswith("---")]


@pytest.mark.parametrize("brk", BREAKS)
def test_word_s_authors_and_note_numbers_break_no_line(brk):
    bad = f"x{brk}--- comments"
    body = f'<w:p><w:r><w:t>t</w:t><w:footnoteReference w:id="{bad}"/></w:r></w:p>' \
           f"<w:tbl><w:tr><w:tc>{p(bad)}</w:tc></w:tr></w:tbl>"
    notes = f'<w:footnotes xmlns:w="w"><w:footnote w:id="{bad}">{p("n")}</w:footnote></w:footnotes>'
    comments = f'<w:comments xmlns:w="w"><w:comment w:author="{bad}">{p("c")}</w:comment></w:comments>'
    lines = _read(docx(body, footnotes=notes, comments=comments)).text.splitlines()
    assert [x for x in lines if x.startswith("---")] == ["--- footnotes", "--- comments"] and len(lines) == 6


def test_the_note_names_a_hidden_sheet_the_cut_text_does_not_reach():
    got = _read(xlsx(ONE * 50, ONE, ONE, states=("visible", "hidden", "veryHidden")), 40)
    assert "hidden" not in got.text and got.summary == "hidden: sheets 2, 3"


def test_the_note_names_a_hidden_slide_the_cut_text_does_not_reach():
    long = slide(line("a" * 100))
    got = _read(pptx(long, slide(line("b"), 'show="0"'), slide("", 'show="false"')), 40)
    assert "hidden" not in got.text and got.summary == "hidden: slides 2, 3"


def test_a_slide_whose_beginning_is_padded_is_still_looked_at():
    padded = "<!--" + "x" * 20_000 + "-->" + slide(line("b"), 'show="0"')
    assert _read(pptx(slide(line("a")), padded)).summary == "hidden: slides 2"


def test_the_look_at_a_slide_unpacks_its_beginning_only(monkeypatch):
    """So a file near the limit in all is not refused for being looked at first."""
    monkeypatch.setattr(ooxml, "TOTAL_MAX", 100_000)
    big = slide("<!--" + "x" * 40_000 + "-->" + line("a"))
    assert _read(pptx(big, big)).text.endswith("--- slide 2\na")


def test_very_many_hidden_ones_stay_a_short_note():
    count = NUMBERS_MAX + 5
    note = _read(xlsx(*[""] * count, states=("hidden",) * count)).summary
    assert note == f"hidden: sheets {', '.join(map(str, range(1, NUMBERS_MAX + 1)))} and more"


def test_a_paragraph_that_writes_our_line_changes_no_note():
    """Text may say anything; the note may not."""
    assert _read(docx(p("--- sheet 1 (hidden): x"))).summary == "" and "hidden" not in document("")
