"""What of an error's text may be shown (#1810): Playwright's call log quotes what was typed into a field and
the addresses a page went through, with their codes. Standard library only."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

_QUERY = re.compile(r"(https?://[^\s\"'?#<>]*)[?#][^\s\"'<>]*")
_TYPED = re.compile(r"\b(fill|type|press_sequentially|insert_text)\([^\n]*")

_STATE = re.compile(r"[a-z_]{1,20}")


def place(url: str) -> str:
    """An address without its query and fragment, where a login's code and state stand."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"


def scrub(text: str) -> str:
    return _TYPED.sub(r"\1(…)", _QUERY.sub(r"\1?…", text))


def _field(body: str | bytes | None, name: str) -> str:
    """One text field of a JSON object; "" for anything else."""
    try:
        doc = json.loads(body or "")
    except ValueError:
        return ""
    value = doc.get(name) if isinstance(doc, dict) else None
    return value if isinstance(value, str) else ""


def state_word(body: str | bytes | None) -> str:
    """The plain word a refusal gives as its `state`, never anything else of the body."""
    word = _field(body, "state")
    return word if _STATE.fullmatch(word) else "no plain word"


def homes_sent_to(bodies: list[str | None]) -> str:
    """For how many homes these requests were, and how many of those the tests made: numbers, never the names. The page
    sends a setting to every home of the person, and passes over a `refused` where no agent of theirs runs
    (console/web/src/ui/approvalsSign.ts); the tests' agents run only in homes the tests made."""
    homes = {_field(body, "home") for body in bodies}
    ours = [home for home in homes if home.startswith("browser-")]
    return f"{len(bodies)} requests for {len(homes)} different homes, {len(ours)} of them made by these tests " \
           "(expected with `refused`: homes without an agent of the person)"
