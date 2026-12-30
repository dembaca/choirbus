"""What of an error's text may be shown (#1810): Playwright's call log quotes what was typed into a field and
the addresses a page went through, with their codes. Standard library only."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

_QUERY = re.compile(r"(https?://[^\s\"'?#<>]*)[?#][^\s\"'<>]*")
_TYPED = re.compile(r"\b(fill|type|press_sequentially|insert_text)\([^\n]*")


def place(url: str) -> str:
    """An address without its query and fragment, where a login's code and state stand."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"


def scrub(text: str) -> str:
    return _TYPED.sub(r"\1(…)", _QUERY.sub(r"\1?…", text))
