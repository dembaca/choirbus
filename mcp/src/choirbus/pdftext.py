"""A PDF's text through pypdf (RT-6.23 step 5), page by page. Runs in the reader's own process
only (`doctext`): pypdf is imported here and nowhere else, so the server never loads it."""

from __future__ import annotations

import io
import time
from typing import Any

from pypdf import PasswordType, PdfReader

from .docout import Out, Refused

PAGES_MAX = 500
# Past this the pages read so far are the answer; the server ends the process later (20 s).
READ_SEC = 12.0
LOCKED = "password protected"


def _open(data: bytes) -> PdfReader:
    reader = PdfReader(io.BytesIO(data), strict=False)
    # Many PDFs are encrypted with an empty password, only to carry rights: those open.
    if reader.is_encrypted and reader.decrypt("") == PasswordType.NOT_DECRYPTED:
        raise Refused(LOCKED)
    return reader


def _text(page: Any) -> str | None:
    """One page's text, None when it is broken: the others may be fine."""
    try:
        return str(page.extract_text()).strip()
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - see above
        return None


def read(data: bytes, out: Out) -> None:
    """Write the pages' text to `out`, each after a line with its number."""
    pages = _open(data).pages
    count = len(pages)
    until = time.monotonic() + READ_SEC
    blank = broken = 0
    for n, page in enumerate(pages, 1):
        out.where = f"page {n} of {count}"
        if n > PAGES_MAX or time.monotonic() > until:
            out.note(f"stopped before {out.where}")
            break
        text = _text(page)
        if text:
            out.line(f"--- page {n}\n{text}")
        broken += text is None
        blank += text == ""
    if blank:
        out.note(f"{blank} of {count} pages have no text (scans or pictures, not shown)")
    if broken:
        out.note(f"{broken} of {count} pages could not be read")
