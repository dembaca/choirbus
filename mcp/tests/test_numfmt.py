"""RT-6.23 step 5: a stored number as its Excel format shows it: a date, a time, a duration, or the
number, with a word when the format adds a sign the text lacks."""

import pytest

from choirbus import numfmt, office
from choirbus.docout import Full, Out
from ooxmls import pack, xlsx


@pytest.mark.parametrize("code, value, shown", [
    ("[h]:mm", "1.5", "36:00:00"), ("[HH]:mm:ss", "0.0625", "1:30:00"), ("[mm]:ss", "1", "24:00:00"),
    ("[s]", "-1.5", "-36:00:00"), ("[$-F400][hhh]:mm", "100", "2400:00:00"), ("[h]:mm;-[h]:mm", "-0.5", "-12:00:00"),
    ("[Magenta]0.00", "1.5", "1.5"), ("[Red]0;[Blue]-0", "-3", "-3"), ("[DBNum1][$-804]General", "3", "3"),
    ("General", "46379", "46379"), ("0.00E+00", "46379", "46379"), ("@", "46379", "46379"), ("", "46379", "46379"),
    ('0 "days"', "3", "3"), ("0\\d", "3", "3"), ("_d0*h", "3", "3"), ('0"unclosed dmy', "3", "3"),
    ("d.m.yy", "46379", "2026-12-23"), ("[$-407]d. mmm yyyy", "46379.5", "2026-12-23 12:00:00"),
    ('yyyy"年"m"月"', "46379", "2026-12-23"), ("mmmm", "46379", "2026-12-23"), ("[Magenta]D/M", "46379", "2026-12-23"),
    ("h:mm", "0.25", "06:00:00"), ("h:mm AM/PM", "46379.75", "18:00:00"), ("mm:ss.0", "0.0625", "01:30:00"),
])
def test_what_a_format_shows(code, value, shown):
    assert numfmt.show(value, code, False)[0] == shown


@pytest.mark.parametrize("code, value, shown", [
    ('d.m.yyyy;-0;"none"', "46379", "2026-12-23"), ('d.m.yyyy;-0;"none"', "-2", "-2"), ("0;d.m.yyyy", "46379", "46379"),
    ("[<1]h:mm;0.00", "0.5", "12:00:00"), ("[<1]h:mm;0.00", "46379", "46379"), ("[>=1][h]:mm;0", "2", "48:00:00"),
    ('0.0;"a;b"0;d.m.yy', "-5", "-5"), ("0;[h]:mm", "-0.5", "-12:00:00"), ("0;0;h:mm", "0", "00:00:00"),
    ("h:mm;0", "0", "00:00:00"),
])
def test_the_section_for_the_number_decides(code, value, shown):
    assert numfmt.show(value, code, False)[0] == shown


@pytest.mark.parametrize("value, since_1904, shown", [
    ("1", False, "1900-01-01"), ("59", False, "1900-02-28"), ("61", False, "1900-03-01"),
    ("0", True, "00:00:00"), ("366", True, "1905-01-01"), ("2958465", False, "9999-12-31")])
def test_a_day_number(value, since_1904, shown):
    assert numfmt.show(value, "d.m.y", since_1904) == (shown, False)


@pytest.mark.parametrize("code, value", [
    *((code, value) for code in ("d.m.y", "h:mm", "[h]:mm") for value in ("9e99", "nan", "inf", "x", "-9e99")),
    ("d.m.y", "2958465.9999999"), ("h:mm", "2958465.9999999"), ("d.m.y", "-1"), ("d.m.y", "2958466")])
def test_what_a_format_cannot_show_stays_as_stored(code, value):
    """The second before the year 10000 rounds into it, which Python has no date for."""
    assert numfmt.show(value, code, False) == (value, False)


@pytest.mark.parametrize("number, value, shown", [
    (14, "46379", "2026-12-23"), (22, "46379.5", "2026-12-23 12:00:00"), (20, "0.5", "12:00:00"),
    (45, "0.5", "12:00:00"), (46, "1.5", "36:00:00"), (31, "46379", "2026-12-23"), (57, "46379", "2026-12-23"),
    (79, "1.5", "36:00:00"), (1, "3", "3"), (11, "3", "3"), (49, "3", "3")])
def test_the_formats_named_by_number_only(number, value, shown):
    assert numfmt.show(value, numfmt.code_of(number, {}), False)[0] == shown


@pytest.mark.parametrize("code, lacks", [
    ("0%", True), ("0.00\\%", True), ('"$"#,##0', True), ("[$EUR-407] 0", True), ("0 €", True), ('0.0 "kg"', True),
    ("0\\°", True), ("0.0,,", True), ("#,##0.00", False), ("[$-407]0", False), ("0.00E+00", False), ("[Red]0", False),
    ("_€0", False), ("\\-0\\ ", False), ("# ?/?", False), ("General", False)])
def test_a_sign_or_unit_the_number_lacks(code, lacks):
    assert numfmt.show("0.25", code, False) == ("0.25", lacks)


STYLES = '<numFmts><numFmt numFmtId="170" formatCode="[h]:mm"/></numFmts><cellXfs><xf/><xf numFmtId="9"/><xf numFmtId="170"/></cellXfs>'


def _read(cells: str, limit: int = 1_000) -> Out:
    out = Out(limit)
    try:
        office.read(pack(xlsx(f'<row r="1">{cells}</row>', styles=STYLES)), out)
    except Full:
        pass
    return out


def _cell(ref: str, value: str, attrs: str) -> str:
    return f'<c r="{ref}" {attrs}><v>{value}</v></c>'


def test_the_note_says_once_that_numbers_lack_their_unit():
    got = _read(_cell("A1", "0.25", 's="1"') + _cell("B1", "0.5", 's="1"') + _cell("C1", "1.5", 's="2"'))
    assert got.text.endswith("1: A=0.25 | B=0.5 | C=36:00:00")
    assert got.summary == ("numbers stand as stored, without the percent sign, currency or unit of their format "
                           "(25% is 0.25)")


@pytest.mark.parametrize("cells", [
    _cell("A1", "0.25", 's="0"'), _cell("A1", "0.25", 's="77"'), _cell("A1", "0.25", 's="x"'),
    '<c r="A1" s="1" t="str"><v>text</v></c>', '<c r="A1" s="1"/>'])
def test_no_such_note_without_such_a_number(cells):
    assert _read(cells).summary == ""


@pytest.mark.parametrize("limit, there", [(80, False), (86, False), (87, True), (200, True)])
def test_the_note_comes_only_when_the_cut_text_reaches_the_number(limit, there):
    cells = _cell("A1", "x" * 60, 't="str"') + _cell("B1", "0.25", 's="1"')
    got = _read(cells, limit)
    assert ("stored" in got.summary, "B=0" in got.text) == (there, there)
