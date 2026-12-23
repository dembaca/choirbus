"""RT-6.23 step 5: what a person does not see in an Office file is in the text with a mark: Excel's
hidden rows and columns, Word's hidden text, hidden shapes."""

import pytest

from choirbus import office, sheets
from choirbus.docout import Out
from ooxmls import docx, line, pack, pptx, slide, xlsx

ROW = '<row r="{}" {}><c r="A{}"><v>1</v></c></row>'


def _read(parts) -> Out:
    out = Out()
    office.read(pack(parts), out)
    return out


def _text(parts) -> str:
    return _read(parts).text


def _columns(cols: str, before: str = "") -> str:
    """The line on hidden columns, with these <col> elements."""
    parts = xlsx(ROW.format(1, "", 1))
    parts["xl/sheet1.xml"] = str(parts["xl/sheet1.xml"]).replace("<sheetData>", f"{before}<cols>{cols}</cols><sheetData>")
    return _text(parts).removeprefix("--- sheet 1: S1").removesuffix("\n1: A=1").strip()


def _col(first: int, last: int, attrs: str = 'hidden="1"') -> str:
    return f'<col min="{first}" max="{last}" {attrs}/>'


@pytest.mark.parametrize("attrs, mark", [
    ('hidden="1"', " (hidden)"), ('hidden="true" outlineLevel="1"', " (hidden)"), ('ht="0" customHeight="1"', " (hidden)"),
    ('ht="15"', ""), ('hidden="0"', ""), ('collapsed="1"', "")])
def test_a_hidden_row_is_marked(attrs, mark):
    """By hand, by a filter or in a collapsed outline: Excel writes the same attribute."""
    assert _text(xlsx(ROW.format(4, attrs, 4) + ROW.format(5, "", 5))) == f"--- sheet 1: S1\n4{mark}: A=1\n5: A=1"


@pytest.mark.parametrize("cols, line_", [
    (_col(3, 3), "hidden columns: C"),
    (_col(1, 2, 'width="9"') + _col(3, 3) + _col(28, 16_384, 'hidden="true"'), "hidden columns: C, AB:XFD"),
    (_col(2, 2) + _col(3, 3) + _col(4, 9), "hidden columns: B:I"),
    (_col(2, 2, 'width="0" customWidth="1"'), "hidden columns: B"),
    (_col(2, 2, 'width="9.5"') + _col(3, 3, 'hidden="0"'), ""),
    (_col(5, 10 ** 30), "hidden columns: E:XFD"),
])
def test_the_hidden_columns_are_named_once_as_ranges(cols, line_):
    assert _columns(cols) == line_


@pytest.mark.parametrize("cols, line_", [
    (_col(1, 4, 'width="9"'), "hidden columns: all but A:D"), ("", "hidden columns: all")])
def test_columns_without_a_width_unless_named(cols, line_):
    """Excel hides the columns nobody uses this way, too."""
    assert _columns(cols, '<sheetFormatPr defaultColWidth="0"/>') == line_


def test_very_many_column_elements_stay_a_short_line(monkeypatch):
    kept = []
    named = sheets._Columns._named
    monkeypatch.setattr(sheets._Columns, "_named", lambda self, ranges: (kept.append(len(ranges)), named(self, ranges))[1])
    got = _columns("".join(_col(n, n) for n in range(1, 16_000, 2)))
    assert got.startswith("hidden columns: A, C, E, ") and got.endswith(" and more")
    assert got.count(",") == sheets.RANGES_MAX - 1 and kept == [sheets.RANGES_MAX + 1]


def test_a_cell_without_a_name_has_the_column_after_the_last():
    """Without the letters nobody could tell which cells the hidden columns are."""
    assert _text(xlsx('<row><c><v>1</v></c><c r="AA1"><v>2</v></c><c><v>3</v></c></row>')).endswith("1: A=1 | AA=2 | AB=3")


def _run(formatting: str, text: str) -> str:
    return f"<w:r><w:rPr>{formatting}</w:rPr><w:t>{text}</w:t></w:r>"


def test_hidden_text_in_word_is_marked():
    old = "<w:rPrChange><w:rPr><w:vanish/></w:rPr></w:rPrChange>"  # what a tracked change replaced
    got = _text(docx("<w:p><w:pPr><w:rPr><w:vanish/></w:rPr></w:pPr>" + _run("", "seen ") + _run("<w:vanish/>", "not seen")
                     + "<w:r><w:t> c</w:t></w:r>" + _run('<w:vanish w:val="0"/>', " a") + _run(old, " b") + "</w:p>"))
    assert got == "seen [hidden: not seen] c a b"


def _shape(text: str, attrs: str = "", inside: str = "") -> str:
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="x" {attrs}>{inside}</p:cNvPr></p:nvSpPr>'
            f"<p:txBody>{line(text)}<a:p/></p:txBody></p:sp>")


def test_a_hidden_shape_s_text_is_marked_and_the_next_one_s_is_not():
    assert _text(pptx(slide(_shape("a", 'hidden="1"') + _shape("b", 'hidden="0"')))) == "--- slide 1\n(hidden) a\nb"


def test_a_group_hides_its_shapes():
    group = '<p:grpSp><p:nvGrpSpPr><p:cNvPr id="1" name="g" hidden="1"/></p:nvGrpSpPr>'
    assert _text(pptx(slide(f"{group}{_shape('a')}</p:grpSp>{_shape('b')}"))) == "--- slide 1\n(hidden) a\nb"


CONTROL = '<a:extLst><a:ext><a14:compatExt xmlns:a14="a14" spid="1"/></a:ext></a:extLst>'


def test_a_form_control_s_copy_is_marked_as_one():
    """Excel hides the copy it keeps in the newer format, while the control itself is seen. Only the
    file says it is such a copy, so its text never goes without a mark."""
    got = _read(pptx(slide(_shape("Agree", 'hidden="1"', CONTROL) + _shape("b", "", CONTROL))))
    assert got.text == "--- slide 1\n(form control) Agree\nb"
    assert got.summary == "marked in the text: paragraphs of form controls (1)"


BREAK = "a</a:t></a:r><a:br/><a:r><a:t>b&#10;c&#8232;d"


def test_every_line_of_a_hidden_shape_is_marked():
    got = _read(pptx(slide(_shape(BREAK, 'hidden="1"') + _shape("seen"))))
    assert got.text == "--- slide 1\n(hidden) a\n(hidden) b\n(hidden) c\n(hidden) d\nseen"
    assert got.summary == "marked in the text: paragraphs of hidden shapes (1)"


def test_every_cell_of_a_hidden_table_is_marked():
    cells = "".join(f"<a:tc><a:txBody>{line(x)}</a:txBody></a:tc>" for x in ("x", BREAK))
    table = ('<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="1" name="t" hidden="1"/></p:nvGraphicFramePr>'
             f"<a:tbl><a:tr>{cells}</a:tr></a:tbl></p:graphicFrame>")
    assert _text(pptx(slide(table))) == "--- slide 1\n| (hidden) x | (hidden) a (hidden) b (hidden) c (hidden) d |"


def test_word_s_hidden_text_is_marked_on_every_line():
    got = _read(docx("<w:p>" + _run("<w:vanish/>", "a</w:t><w:br/><w:t>b&#10;c&#8232;d") + _run("", "e") + "</w:p>"))
    assert got.text == "[hidden: a]\n[hidden: b c d]e"
    assert got.summary == "marked in the text: hidden runs of text (2)"


def test_a_text_box_in_hidden_text_is_hidden_and_ends_no_mark():
    box = f"</w:t><w:pict><w:txbxContent><w:p>{_run('', 'box')}</w:p></w:txbxContent></w:pict><w:t>after"
    assert _text(docx(f"<w:p>{_run('<w:vanish/>', f'a{box}')}</w:p>")) == "[hidden: box]\n[hidden: a][hidden: after]"


def test_the_note_counts_hidden_rows_and_the_sheets_with_hidden_columns():
    sheet = '<worksheet><cols><col min="3" max="3" hidden="1"/></cols><sheetData>{}</sheetData></worksheet>'
    rows = ROW.format(1, 'hidden="1"', 1) + ROW.format(2, 'hidden="1"', 2)
    got = _read(xlsx("", "") | {"xl/sheet1.xml": sheet.format(rows), "xl/sheet2.xml": sheet.format("")})
    assert got.summary == "marked in the text: sheets with hidden columns (2), hidden rows (2)"
