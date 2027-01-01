"""When a page may be in a picture that everyone can download (#1810). Standard library only, no browser: the tests
of this need neither."""

from __future__ import annotations

import re
from collections.abc import Iterable

import logcheck

# An address that signs somebody or something in, and a code a person types: more than logcheck looks for.
LOGIN_LINK = re.compile(r"(?i)\b(?:https?|nats|tls|wss?)://\S*(?:login|device|auth|join|token|code)")
CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")


def why_not(url: str, console: str, seen: Iterable[str], secrets: dict[str, str], frames: int = 1) -> str | None:
    """Why there is no picture of the page at `url` with the texts `seen` (what it shows, its fields' values, its
    title); None where there may be one. In doubt there is none. The words name no match."""
    if not url.startswith(f"{console}/"):
        return "it is not a page of the console"
    if frames != 1:
        return "it has a page of another in it"
    text = "\n".join((url, *seen))
    if kinds := logcheck.found(text, secrets):
        return f"it has {', '.join(kinds)}"
    if LOGIN_LINK.search(text) or CODE.search(text):
        return "it may show a login link or a code"
    return None
