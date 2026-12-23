"""RT-6.23 step 5: an Excel file's cells as text."""

import pytest

from choirbus import office, sheets
from choirbus.docout import Full, Out
from ooxmls import pack, rels, xlsx


STRING = 't="s"'


def _read(parts, limit: int = 10_000) -> Out:
    out = Out(limit)
    office.read(pack(parts), out)
    return out


def _cell(ref: str, value: str, attrs: str = "") -> str:
    return f'<c r="{ref}" {attrs}><v>{value}</v></c>'


def test_rows_with_their_columns_and_values():
    row = _cell("A2", "0", 't="s"') + _cell("C2", "3.5") + _cell("D2", "1", 't="b"') + _cell("E2", "#N/A", 't="e"')
    got = _read(xlsx(f'<row r="2">{row}</row><row r="3"/>',
                     strings="<si><r><t>Bo</t></r><r><t>lt</t></r><rPh><t>phonetic</t></rPh></si>"))
    assert got.text == "--- sheet S1\n2: A=Bolt | C=3.5 | D=TRUE | E=#N/A"


def test_a_formula_shows_its_stored_value_and_itself_only_without_one():
    got = _read(xlsx('<row r="1"><c r="A1"><f>B1*2</f><v>7</v></c><c r="B1"><f>NOW()</f></c>'
                     '<c r="C1" t="inlineStr"><is><t>in line</t></is></c></row>'))
    assert got.text.endswith("1: A=7 | B==NOW() (no stored value) | C=in line")


def test_hidden_sheets_are_marked():
    got = _read(xlsx("", "", "", states=("visible", "hidden", "veryHidden")))
    assert got.text == "--- sheet S1\n--- sheet S2 (hidden)\n--- sheet S3 (hidden)"


def test_dates_show_as_dates_by_their_format():
    styles = ('<numFmts><numFmt numFmtId="170" formatCode="[$-407]d. mmm yyyy"/>'
              '<numFmt numFmtId="171" formatCode="0.00 &quot;days&quot;"/></numFmts>'
              '<cellStyleXfs><xf numFmtId="14"/></cellStyleXfs>'
              '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="170"/><xf numFmtId="171"/></cellXfs>')
    cells = "".join(_cell(f"{c}1", v, f's="{s}"') for c, v, s in (
        ("A", "46379", 0), ("B", "46379", 1), ("C", "46379.5", 2), ("D", "46379", 3), ("E", "0.25", 1)))
    assert _read(xlsx(f'<row r="1">{cells}</row>', styles=styles)).text.endswith(
        "1: A=46379 | B=2026-12-23 | C=2026-12-23 12:00:00 | D=46379 | E=06:00:00")


@pytest.mark.parametrize("value, since_1904, shown", [
    ("1", False, "1900-01-01"), ("59", False, "1900-02-28"), ("61", False, "1900-03-01"),
    ("0", True, "00:00:00"), ("366", True, "1905-01-01"), ("-1", False, "-1"), ("9e99", False, "9e99")])
def test_a_day_number(value, since_1904, shown):
    assert sheets._date(value, since_1904) == shown


def test_page_headers_comments_text_boxes_and_charts():
    parts = xlsx('<row r="1"><c r="A1"><v>1</v></c></row>')
    parts["xl/sheet1.xml"] = str(parts["xl/sheet1.xml"]).replace(
        "</worksheet>", "<headerFooter><oddHeader>&amp;L&amp;\"Arial,Bold\"&amp;12Top&amp;P</oddHeader>"
        "<oddFooter>&amp;A</oddFooter></headerFooter></worksheet>")
    parts["xl/_rels/sheet1.xml.rels"] = rels(("comments", "comments1.xml"), ("drawing", "drawing1.xml"))
    parts["xl/comments1.xml"] = '<comments><commentList><comment ref="A1"><text><r><t>look </t></r><r><t>here</t></r>' \
                                "</text></comment></commentList></comments>"
    parts["xl/drawing1.xml"] = "<wsDr><sp><txBody><p><r><t>boxed</t></r></p></txBody></sp><chart/><blip/></wsDr>"
    got = _read(parts)
    assert got.text == "--- sheet S1\n1: A=1\nheader: Top\ncomments:\nA1: look here\ntext boxes:\nboxed"
    assert got.summary == "not shown: charts, images"


def test_a_long_string_named_by_many_cells_ends_at_the_limit(monkeypatch):
    """One shared string and three thousand cells of one row that name it: the row is not put
    together first, 2.7 MB here and gigabytes in a worse file."""
    lines, write = [], Out.line
    monkeypatch.setattr(Out, "line", lambda out, text: (lines.append(len(text)), write(out, text)))
    cells = _cell("A1", "0", 't="s"') * 3_000
    out = Out(1_000)
    with pytest.raises(Full):
        office.read(pack(xlsx(f'<row r="1">{cells}</row>', strings=f"<si><t>{'A' * 900}</t></si>")), out)
    assert len(out.text) <= 1_000 and max(lines) < 2_000


def test_a_cell_that_names_no_string_shows_so():
    assert _read(xlsx(f'<row r="1">{_cell("A1", "7", STRING)}</row>')).text.endswith("A=?")
