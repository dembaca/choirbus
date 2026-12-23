"""RT-6.23 step 5: a PDF's text, read by pypdf; whole ones, broken ones, protected ones."""

import io
import time

import pytest
from pypdf import PdfReader, PdfWriter

from choirbus import documents, pdftext
from choirbus.docout import CHARS_MAX, Full, Out
from pdfs import BROKEN, GREEDY, WHOLE, pages, pdf


def _locked(user: str, algorithm: str) -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(WHOLE)))
    writer.encrypt(user, "the owner's", algorithm=algorithm)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


async def test_the_pages_text_with_their_numbers():
    got = await documents.read(pages("Hello", "World"))
    assert got == {"text": "--- page 1\nHello\n--- page 2\nWorld", "note": ""}


async def test_pages_without_text_are_said():
    got = await documents.read(pages("Hello", "", ""))
    assert got["text"] == "--- page 1\nHello"
    assert got["note"] == "2 of 3 pages have no text (scans or pictures, not shown)"


async def test_the_text_is_cut_at_its_limit_and_the_note_names_the_page():
    got = await documents.read(pages(*["x" * 9_990] * 6))
    assert len(got["text"]) <= CHARS_MAX and got["text"].count("--- page") == 4
    assert got["note"] == f"cut after {len(got['text'])} characters, in page 4 of 6"


def test_no_more_than_the_page_limit_is_read(monkeypatch):
    monkeypatch.setattr(pdftext, "PAGES_MAX", 2)
    out = Out()
    pdftext.read(pages("a", "b", "c"), out)
    assert "c" not in out.text and out.notes == ["stopped before page 3 of 3"]


def test_the_pages_read_in_time_are_the_answer(monkeypatch):
    monkeypatch.setattr(pdftext, "READ_SEC", 0.05)
    monkeypatch.setattr(pdftext, "_text", lambda page: time.sleep(0.03) or "x")
    out = Out()
    pdftext.read(pages(*"abcdefgh"), out)
    assert out.text.startswith("--- page 1") and out.notes[0].startswith("stopped before page ")


def test_a_broken_page_leaves_the_others(monkeypatch):
    texts = iter(["a", None, "c"])
    monkeypatch.setattr(pdftext, "_text", lambda page: next(texts))
    out = Out()
    pdftext.read(pages("a", "b", "c"), out)
    assert out.text == "--- page 1\na\n--- page 3\nc" and out.notes == ["1 of 3 pages could not be read"]


@pytest.mark.parametrize("name", sorted(BROKEN))
async def test_a_broken_pdf_gives_no_text_and_no_error(name):
    began = time.monotonic()
    got = await documents.read(BROKEN[name])
    assert not got.get("text")
    assert got.get("refused", "").startswith("broken or not a valid file") or got["note"].startswith("1 of ")
    assert time.monotonic() - began < documents.READ_SEC


async def test_a_pdf_that_needs_too_much_memory_is_refused():
    assert await documents.read(GREEDY) == {"refused": "it needs more memory than reading a file may take"}


@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-128", "AES-256"])
async def test_an_encrypted_pdf_opens_with_an_empty_password_only(algorithm):
    assert (await documents.read(_locked("", algorithm)))["text"] == "--- page 1\none"
    assert await documents.read(_locked("secret", algorithm)) == {"refused": "password protected"}


async def test_the_content_decides_not_the_name():
    assert await documents.read(b"MZ\x00\x00") == {"refused": "its bytes are neither a PDF nor an Office file"}


async def test_the_text_is_one_every_client_takes():
    """No NUL and no half of a surrogate pair leaves the reader."""
    out = Out()
    out.line("a\x00b\ud800c")
    assert out.text == "ab?c"


def test_a_line_over_the_limit_is_cut_and_ends_the_reading():
    out = Out(5)
    with pytest.raises(Full):
        out.line("123456789")
    assert out.text == "12345"


async def test_a_page_may_show_operators_in_plenty():
    got = await documents.read(pdf(b"BT /F1 9 Tf " + b"(a) Tj T* " * 3_000_000 + b"ET"))
    assert not got.get("text")
