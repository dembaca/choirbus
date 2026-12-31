"""What of an error's text may be shown (#1810): Playwright's call log quotes what was typed into a field and
the addresses a page went through, with their codes. Standard library only."""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

_QUERY = re.compile(r"(https?://[^\s\"'?#<>]*)[?#][^\s\"'<>]*")
_TYPED = re.compile(r"\b(fill|type|press_sequentially|insert_text)\([^\n]*")

# a person's, a chat's or a key's id, and a post's on the bus; the homes that a test makes keep their names
_IDENT = re.compile(r"\bn1:[\w-]+:\d+|(?!browser-(?:first-)?\d+\b)(?<![A-Za-z0-9_+/=-])[A-Za-z0-9_+/=-]{20,}")
_STATE = re.compile(r"[a-z_]{1,20}")


def place(url: str) -> str:
    """An address without its query and fragment, where a login's code and state stand."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc.rpartition('@')[2]}{parts.path}"


def scrub(text: str) -> str:
    return _TYPED.sub(r"\1(…)", _QUERY.sub(r"\1?…", text))


def no_ids(text: str) -> str:
    """What an agent's host says of itself, for a failure's message: `scrub`, and no id."""
    return _IDENT.sub("(id)", scrub(text))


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


MADE_HERE = "browser-"      # how the name of every home begins that a test makes (conftest.py); no home of the seed does


def made_here(home: str) -> bool:
    return home.startswith(MADE_HERE)


def home_of(body: str | bytes | None) -> str:
    """The home a request to `/v1/trust/send` was for; "" when it names none."""
    return _field(body, "home")


def homes_sent_to(bodies: list[str | None]) -> str:
    """For how many homes these requests were, and how many of those the tests made: numbers, never the names."""
    homes = {home_of(body) for body in bodies}
    return f"{len(bodies)} requests for {len(homes)} different homes, {len([h for h in homes if made_here(h)])} of them " \
           "made by these tests (expected with `refused`: homes without an agent of the person)"
