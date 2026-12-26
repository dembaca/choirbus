"""RT-6.23 step 5: the text of a Word and a PowerPoint file, and what the type is told by."""

import pytest

from choirbus import office
from choirbus.docout import Out, Refused
from ooxmls import CONTENT, docx, line, p, pack, pptx, slide

NOTES = '<w:footnotes xmlns:w="w"><w:footnote w:id="0" w:type="separator"><w:p/></w:footnote>' \
        f'<w:footnote w:id="2">{p("a note")}</w:footnote></w:footnotes>'


def _read(parts) -> Out:
    out = Out()
    office.read(pack(parts), out)
    return out


def test_paragraphs_tables_and_signs():
    cells = "".join(f"<w:tc>{p(x)}</w:tc>" for x in ("a", "b"))
    got = _read(docx(p("one") + f"<w:tbl><w:tr>{cells}</w:tr></w:tbl>"
                     "<w:p><w:pPr><w:tabs><w:tab/></w:tabs></w:pPr><w:r><w:t>x</w:t><w:tab/><w:t>y</w:t></w:r></w:p>"))
    assert got.text == "one\n| a | b |\nx\ty"


def test_a_text_box_does_not_run_into_the_paragraph_around_it():
    box = f"<w:txbxContent>{p('in the box')}</w:txbxContent>"
    got = _read(docx("<w:p><w:r><w:t>before </w:t></w:r><w:r><mc:AlternateContent>"
                     f'<mc:Choice xmlns:wps="wps" Requires="wps">{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback>'
                     "</mc:AlternateContent></w:r>"
                     "<w:r><w:t>after</w:t></w:r></w:p>"))
    assert got.text == "in the box\nbefore after"


def test_deleted_text_is_left_out_and_inserted_text_is_not():
    got = _read(docx("<w:p><w:del><w:r><w:t>gone</w:t></w:r></w:del><w:ins><w:r><w:t>new</w:t></w:r></w:ins></w:p>"))
    assert got.text == "new"


def test_headers_footers_notes_and_comments_follow_the_text():
    part = '<w:x xmlns:w="w">{}</w:x>'
    got = _read(docx('<w:p><w:r><w:t>text</w:t><w:footnoteReference w:id="2"/></w:r></w:p>',
                     header=part.format(p("the header")), footer=part.format("<w:p/>"), footnotes=NOTES,
                     comments=part.format(f'<w:comment w:author="carol">{p("a comment")}</w:comment>')))
    assert got.text == ("text[note 2]\n--- header\nthe header\n--- footnotes\n[note 2] a note\n"
                        "--- comments\ncarol: a comment")


def test_what_the_text_cannot_hold_is_said_once():
    draw = '<w:drawing xmlns:a="a" xmlns:c="c">{}</w:drawing>'
    drawings = draw.format("<a:blip/>") + draw.format("<a:blip/><c:chart/>")
    got = _read(docx(p("x") + f"<w:p>{drawings}</w:p>"))
    assert got.text == "x" and got.summary == "not shown: images, charts"


def test_slides_in_the_order_shown_with_notes_comments_and_hidden_ones_marked():
    got = _read(pptx(slide(line("first")), slide(line("nobody sees this"), 'show="0"'), slide(line("last")),
                     notesSlide=slide(line("say hello")),
                     comments='<p:cmLst xmlns:p="p"><p:cm><p:text>nice</p:text></p:cm></p:cmLst>'))
    assert got.text == ("--- slide 1\nfirst\nnotes:\nsay hello\ncomments:\nnice\n"
                        "--- slide 2 (hidden)\nnobody sees this\n--- slide 3\nlast")


@pytest.mark.parametrize("content_type, why", [
    ("application/vnd.ms-word.document.macroEnabled.main+xml", "macro-enabled"),
    ("application/vnd.ms-word.template.macroEnabledTemplate.main+xml", "macro-enabled"),
    ("application/vnd.ms-excel.sheet.macroEnabled.main+xml", "macro-enabled"),
    ("application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml", "macro-enabled"),
    ("application/vnd.ms-excel.sheet.binary.macroEnabled.main", "binary Excel file"),
    ("application/vnd.ms-visio.drawing.main+xml", "no Word, Excel or PowerPoint file"),
    ("", "no Word, Excel or PowerPoint file"),
])
def test_the_content_type_decides_not_the_name(content_type, why):
    """A macro-enabled file renamed to .docx is still one."""
    with pytest.raises(Refused, match=why):
        _read(docx(p("x"), content_type))


@pytest.mark.parametrize("name", ["template.main+xml", "document.main+xml"])
def test_a_template_reads_as_its_document(name):
    assert _read(docx(p("x"), CONTENT + "wordprocessingml." + name)).text == "x"


def test_the_type_may_stand_for_the_extension_and_names_may_be_written_as_windows_does():
    parts = docx(p("x"))
    parts["[Content_Types].xml"] = f'<Types><Default Extension="XML" ContentType="{CONTENT}wordprocessingml.x"/></Types>'
    assert _read({k.replace("/", "\\").upper(): v for k, v in parts.items()}).text == "x"


@pytest.mark.parametrize("data, why", [
    (office.OLE + bytes(600), "old binary Office file"),
    (office.OLE + "EncryptedPackage".encode("utf-16-le"), "password protected"),
    (b"\x7fELF", "neither a PDF nor an Office file"),
    (b"", "neither a PDF nor an Office file"),
    (pack({"a.txt": "x"}), "no Word, Excel or PowerPoint file"),
], ids=["old-office", "encrypted", "elf", "empty", "plain-zip"])  # a zip holds its time: not an id
def test_other_content_is_refused_with_its_reason(data, why):
    with pytest.raises(Refused, match=why):
        office.read(data, Out())


def test_notes_without_text_leave_no_heading_for_the_next_slide():
    assert _read(pptx(slide(line("a")), slide(line("b")), notesSlide=slide(""))).text == "--- slide 1\na\n--- slide 2\nb"
