"""RT-6.23 step 5: files that Word, Excel, PowerPoint and LibreOffice wrote (testdata/office), read in
the reader's own process, and what get_file asks the bridge for."""

from pathlib import Path

import pytest

from choirbus import documents, natsfiles
from test_get_document import FILE_ID, Bridge, _answer

DATA = Path(__file__).parent / "testdata" / "office"
LIBREOFFICE_DOCX = """Bericht für März
First paragraph with a note[note 2] and a comment.
Text in a box
before the box  after the box
| Item | Price |
| Bolt | 3.50 |
Last paragraph
--- header
The header
--- footer
The footer
--- footnotes
[note 2] \tThe footnote
--- comments
carol: The comment"""
WHOLE = {
    "libreoffice.docx": LIBREOFFICE_DOCX,
    "libreoffice.xlsx": "--- sheet 1: Prices\n1: A=Item | B=Price | C=Date\n2: A=Bolt | B=3.5 | C=2026-12-23\n"
                        "3: A=Double | B=7 | C=1\n--- sheet 2 (hidden): Secret\n1: A=in a hidden sheet",
    "libreoffice.pptx": "--- slide 1\nFirst slide\nA point\nnotes:\nSay hello\n--- slide 2 (hidden)\n"
                        "Slide nobody sees\n--- slide 3\nLast slide",
    "word.docx": "| Pole 1 | Pole 2 |\n|  |  |\n| slove[note 1] |  |\n--- footnotes\n[note 1]  snoska",
    "excel.xlsx": "--- sheet 1 (hidden): Sheet1\n1: A=Sheet1A1\n--- sheet 2: Sheet2\n1: A=Sheet2A1",
    "powerpoint.pptx": "--- slide 1\nnotes:\nNotes\n1\n--- slide 2",
}


HIDDEN = {"libreoffice.xlsx": "hidden: sheets 2", "libreoffice.pptx": "hidden: slides 2", "excel.xlsx": "hidden: sheets 1"}


@pytest.mark.parametrize("name", sorted(WHOLE))
async def test_a_real_file_s_text(name):
    assert await documents.read((DATA / name).read_bytes()) == {"text": WHOLE[name], "note": HIDDEN.get(name, "")}


async def test_a_real_pdf_s_text():
    got = await documents.read((DATA / "libreoffice.pdf").read_bytes())
    assert got == {"text": "--- page 1\nBericht für März\nA PDF that LibreOffice wrote.", "note": ""}


@pytest.mark.parametrize("name, why", [("libreoffice.xls", "old binary Office file"), ("libreoffice.xlsm", "macro")])
async def test_a_real_file_that_is_not_read(name, why):
    assert why in (await documents.read((DATA / name).read_bytes()))["refused"]


async def test_get_file_asks_for_an_office_file_s_bytes(monkeypatch):
    data = (DATA / "word.docx").read_bytes()
    named = {"name": "a.docx", "extension": "docx", "mime_type": ""}
    bridge = Bridge(_answer(**named), _answer(data, **named))
    monkeypatch.setattr(natsfiles, "request", bridge)
    got = await natsfiles.fetch(object(), FILE_ID, "home")
    assert got.document == data and len(bridge.asked) == 2
    await documents.show(got, True)  # Claude Code too gets an Office file as text
    assert got.pdf == b"" and got.meta["text"].startswith("| Pole 1")


@pytest.mark.parametrize("extension", ["doc", "xls", "ppt", "docm", "xlsm", "pptm", "xlsb"])
async def test_a_type_that_is_never_read_is_not_asked_for(monkeypatch, extension):
    bridge = Bridge(_answer(name=f"a.{extension}", extension=extension, mime_type="application/x"))
    monkeypatch.setattr(natsfiles, "request", bridge)
    got = await natsfiles.fetch(object(), FILE_ID, "home")
    assert len(bridge.asked) == 1
    assert "saved as" in got.meta["note"] or "saved without macros" in got.meta["note"]
