"""RT-6.23 step 5: what a person does not see in an Office file is in the text with a mark: Excel's
hidden rows and columns, Word's hidden text, hidden shapes."""

import pytest

from choirbus import office, sheets
from choirbus.docout import Out
from ooxmls import docx, line, pack, pptx, slide, xlsx

ROW = '<row r="{}" {}><c r="A{}"><v>1</v></c></row>'


def _text(parts) -> str:
    out = Out()
    office.read(pack(parts), out)
    return out.text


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


def test_a_form_control_s_copy_is_not_called_hidden():
    """Excel hides the copy it keeps in the newer format; the control itself is seen."""
    copy = _shape("Agree", 'hidden="1"', '<a:extLst><a:ext><a14:compatExt xmlns:a14="a14" spid="1"/></a:ext></a:extLst>')
    assert _text(pptx(slide(copy))) == "--- slide 1\nAgree"
