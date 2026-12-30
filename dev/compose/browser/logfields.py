#!/usr/bin/env python3
"""Cuts a service's JSON log down to a few fields a public job log may show (#1810).

    logfields.py <service> <file> <new file>

Those logs carry ids in the form of tokens in nearly every line, so `logcheck.py` withholds them whole. What is left
here says when something happened, how bad it was and, for the login service alone, which of its fixed events it was.
Nothing else is taken over, whatever its name: `msg`, `error`, `reason` and `url` are free text. A field that does not
have its expected form is dropped, a line that is not a JSON object too, and only their number is told.

`logcheck.py` checks the new file as it does every other; this takes nothing off its rules. Standard library only."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping
from pathlib import Path

_TIME = {"time": re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d{1,9})?(?: ?Z| ?[+-]\d\d:?\d\d)?")}
_LEVEL = {"level": re.compile(r"(?i)debug|info|warn|warning|error|fatal|panic")}
# The login service's events are words written in its code (`"event", "issued"`): no digits, no names, no addresses.
_EVENT = {"event": re.compile(r"[A-Za-z][a-z]*(?:[ ,;'-]{1,2}[A-Za-z][a-z']*){0,15}")}

# Field by field and service by service. The bridge and Mattermost say in `msg` what happened, in free text, so
# they show only when and how bad. Keycloak and the console log plain text here: none of their lines is JSON.
FIELDS: Mapping[str, Mapping[str, re.Pattern[str]]] = {
    "authd": {**_TIME, **_LEVEL, **_EVENT},
    "bridge": {**_TIME, **_LEVEL},
    "console": {**_TIME, **_LEVEL},
    "keycloak": {**_TIME, **_LEVEL},
    "mattermost": {**_TIME, **_LEVEL},
}
ALSO = {"time": "timestamp"}    # Mattermost's name for it


def _value(record: Mapping[str, object], name: str, form: re.Pattern[str]) -> str | None:
    value = record.get(name, record.get(ALSO.get(name, name)))
    return value if isinstance(value, str) and form.fullmatch(value) else None


def fields_of(service: str, line: str) -> str | None:
    """The line's allowed fields as `name=value`; None where nothing of it may be shown."""
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None
    kept = [(name, _value(record, name, form)) for name, form in FIELDS[service].items()]
    return " ".join(f"{name}={value}" for name, value in kept if value is not None) or None


def cut(service: str, text: str) -> str:
    lines = text.splitlines()
    kept = [short for line in lines if (short := fields_of(service, line)) is not None]
    return "\n".join([*kept, f"({len(lines) - len(kept)} of {len(lines)} lines dropped: no JSON, or no field to show)"]) + "\n"


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] not in FIELDS:
        print(f"usage: logfields.py <{'|'.join(FIELDS)}> <file> <new file>", file=sys.stderr)
        return 2
    Path(argv[2]).write_text(cut(argv[0], Path(argv[1]).read_text(errors="replace")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
