#!/usr/bin/env python3
"""Prints a log of the local stack only when no secret can be found in it (#1810).

    logcheck.py <compose directory> <what it is> <file> [--tail <lines>]

The browser test runs on a public runner, whose job log everyone can read. So nothing the stack, its seed or
the tests say goes there directly: `run.sh` writes it to a file and this prints the file, or, when anything in
it matches, one line that says that it was withheld and which kinds of match there were, never the match.

What counts as a match:

- a value of the stack's own: every password of `.env`, every key, token and password under `secrets/`, whole,
  in base64 or any 12 characters of it in a row (`own_secrets`);
- the form of a secret made while the stack runs, which stands in no file (`PATTERNS`): a JWT, a bearer or
  cookie header, NATS credentials and nkey seeds, private keys, `code=`, `state=` and the like in an address, a
  device login's code, a Mattermost token and any other long random word.

It fails closed: a missing `.env` or `secrets/`, an unreadable file or one that is not UTF-8 throughout, a secret too short to look for or any
error withholds the text. The line that takes the text's place names the kinds, the file the first match comes from
(two parts and the file name, each only of plain characters) and the smoke row line before it - never the value, its
line or its length, and the line itself is checked before it is printed. Exit 0 when the text was printed, 3 when it
was withheld. Standard library only.
"""

from __future__ import annotations

import base64
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

WITHHELD = 3
WINDOW = 12     # so many characters of a secret in a row are a match
SHORTEST = 8    # a shorter secret cannot be told from an ordinary word: nothing is printed

# What `.env` holds beside passwords (seed.sh), by name; every other line's value is a secret.
ENV_OPEN = re.compile(r"DEV_PORT_\w+|DEV_AUTHD_PORT|DEV_STACK|COMPOSE_\w+|CB_AUTH_BRIDGE_NKEY")
# What `secrets/` holds beside secrets: certificates, the seed's profile, the tools it builds.
FILES_OPEN = {"ca.pem", "server.pem", "gateway.pem", "ca.srl", "profile"}
DIRS_OPEN = {".bin"}
# What the withheld line may name as the place of a match: a part of a path made of plain characters only.
SAFE = re.compile(r"[A-Za-z0-9._-]{1,32}")
# A row of the smoke test says where it stands: exactly `row <n> start`, then `row <n> <seconds> s`. Nothing else
# of the row's own line goes into a message, and nothing else of it is read here.
ROW_MARK = re.compile(r"row \d+ (?:start|\d+ s)")


class Unsure(Exception):
    """The check cannot be made: nothing is printed. The text names no value."""


ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_NAMES = r"code|state|session_state|session_code|code_id|tab_id|execution|user_code|device_code|client_data|id_token_hint"
_SECRET_NAMES = r"(?:access_|refresh_|id_)?token|password|passwd|client_secret|secret|code_verifier|cookie"
PATTERNS: dict[str, re.Pattern[str]] = {
    "a JWT": re.compile(r"\beyJ[\w-]{8,}"),
    "an authorization header": re.compile(r"(?i)\b(?:bearer|basic)\s+[\w.~+/=-]{8,}|\bauthorization\b\W{1,4}\w"),
    "a cookie header": re.compile(r"(?i)\b(?:set-)?cookie['\"]?:\s*\S+="),
    "NATS credentials": re.compile(r"(?i)BEGIN (?:NATS USER JWT|USER NKEY SEED)"),
    "an nkey seed": re.compile(r"\bS[ANUCOXP][A-Z2-7]{40,}"),
    "a private key": re.compile(r"(?i)BEGIN [A-Z ]*PRIVATE KEY"),
    "a login's code or state": re.compile(rf"(?i)\b(?:{_NAMES})=[^\s&\"']{{6,}}|type the code \S"),
    # as a device login shows it, XXXX-XXXX; with a letter in it, so that no pair of years or numbers is one;
    # also behind a line's end that is written out, as in a quoted text
    "a device login's code": re.compile(r"(?:(?<![A-Za-z0-9-])|(?<=\\[nrt]))(?=[0-9-]*[A-Z])[A-Z0-9]{4}-[A-Z0-9]{4}(?![A-Za-z0-9-])"),
    "a named secret": re.compile(rf"(?i)\b(?:{_SECRET_NAMES})\\?[\"']?\s?[=:]\s?\\?[\"']?[^\s\"'\\,;)]{{8,}}"),
    "a password in an address": re.compile(r"://[^\s/:@]+:[^\s/@]+@"),
    "a word in the form of a Mattermost token":
        re.compile(r"(?<![A-Za-z0-9])(?=[a-z]*[0-9])(?=[0-9]*[a-z])[a-z0-9]{26}(?![A-Za-z0-9])"),
    "a long random word":
        re.compile(r"(?<![\w-])(?=[\w-]*[a-z])(?=[\w-]*[A-Z])(?=[\w-]*[0-9])[A-Za-z0-9_-]{22,}"),
    "a long hexadecimal word": re.compile(r"(?<!sha256:)(?<![0-9A-Za-z])[0-9a-f]{32,}(?![0-9A-Za-z])"),
}


# --- the stack's own secrets ------------------------------------------------------

def _env_values(env: Path) -> Iterator[str]:
    for line in env.read_text().splitlines():
        name, eq, value = line.partition("=")
        if eq and value and not name.startswith("#") and not ENV_OPEN.fullmatch(name):
            yield value


def _json_values(node: Any) -> Iterator[str]:
    """The passwords and secrets of the realm (`secrets/realm.json`)."""
    if isinstance(node, list):
        for item in node:
            yield from _json_values(item)
    elif isinstance(node, dict):
        for key, value in node.items():
            if isinstance(value, str) and key in ("secret", "secretData", "credentialData"):
                yield value
            elif key == "credentials" and isinstance(value, list):
                yield from (str(c["value"]) for c in value if isinstance(c, dict) and c.get("value"))
            else:
                yield from _json_values(value)


def _file_values(path: Path) -> Iterator[str]:
    text = path.read_text()
    if path.suffix == ".json":
        yield from _json_values(json.loads(text))
        return
    for line in text.splitlines():
        line = line.strip()
        # the last line of a PEM body can be a few characters: the lines before it stand for the key
        if line and not line.startswith("-----") and not (path.suffix == ".pem" and len(line) < WINDOW):
            yield line


def _named(path: Path) -> str:
    """Where a value stands, as the withheld line may say it: the path below the compose folder, two parts and the
    file name, and every part only when it is made of plain characters - a name of other characters says nothing
    about the cause and could say something of its own."""
    parts = path.parts
    kept = parts if len(parts) <= 3 else (parts[0], parts[1], parts[-1])
    return "/".join(part if SAFE.fullmatch(part) else "?" for part in kept)


def own_secrets(compose: Path) -> dict[str, str]:
    """Every secret value of the stack in `compose`, and where it stands (`.env` or its path in `secrets/`)."""
    env, secrets = compose / ".env", compose / "secrets"
    if not env.is_file() or not secrets.is_dir():
        raise Unsure("the stack's .env or secrets/ is not there")
    values = {value: ".env" for value in _env_values(env)}
    for path in sorted(secrets.rglob("*")):
        inside = path.relative_to(secrets)
        if path.is_file() and inside.parts[0] not in DIRS_OPEN and str(inside) not in FILES_OPEN:
            name = _named(Path("secrets") / inside)
            for value in _file_values(path):
                values.setdefault(value, name)
    if not values:
        raise Unsure("no secret was found to compare with")
    if any(len(value) < SHORTEST for value in values):
        raise Unsure("a secret is too short to look for")
    return values


def _in_base64(value: str) -> Iterator[str]:
    """How `value` reads inside a longer text in base64, at each of the three places it can start."""
    raw = value.encode()
    for lead in range(3):
        whole = raw[(3 - lead) % 3:]
        whole = whole[:len(whole) - len(whole) % 3]
        yield base64.b64encode(whole).decode()


def _windows(values: dict[str, str]) -> dict[int, dict[str, str]]:
    """The pieces to look for, by length, each with the place its value stands."""
    pieces: dict[int, dict[str, str]] = {}
    for value, place in values.items():
        for form in (value, *_in_base64(value)):
            size = min(WINDOW, len(form))
            if size >= SHORTEST:
                for i in range(len(form) - size + 1):
                    pieces.setdefault(size, {}).setdefault(form[i:i + size], place)
    return pieces


# --- the check ---------------------------------------------------------------------

def _readings(text: str) -> list[str]:
    """The text as it stands, and with the escapes undone that JSON and an address put into a value."""
    plain = ANSI.sub("", text)
    undone = plain.replace("\\u0026", "&").replace("\\u003d", "=").replace("\\/", "/")
    undone = re.sub(r"%([0-9A-Fa-f]{2})", lambda m: chr(int(m[1], 16)), undone)
    return [text, plain, undone]


def _place(text: str, values: dict[str, str]) -> tuple[str | None, str]:
    """Where the first value of the stack stands in `text`, and the row line before it: no match, nothing.

    The first one in the text, by its place, not by the length of the piece that matched: a shorter piece further
    down must not stand for an earlier match. The row is read from a line of exactly the two forms a smoke row
    prints about itself; of anything else in the text nothing is returned, so that the message can name the place
    without naming what stands there.
    """
    pieces = _windows(values)
    for reading in _readings(text):
        for i in range(len(reading)):
            for size, wanted in pieces.items():
                place = wanted.get(reading[i:i + size])
                if place is not None:
                    return place, _row_before(reading, i)
    return None, ""


def _row_before(reading: str, at: int) -> str:
    """The last line before `at` that is exactly a row's own: `row <n> start` or `row <n> <seconds> s`."""
    last = ""
    for line in reading[:at].splitlines():
        if ROW_MARK.fullmatch(line.strip()):
            last = line.strip()
    return last


def found(text: str, values: dict[str, str]) -> list[str]:
    """The kinds of secret in `text`, never the match itself; empty when there is none."""
    place, _row = _place(text, values)
    readings = _readings(text)
    return ["a secret of this stack"] * (place is not None) + [
        kind for kind, pattern in PATTERNS.items() if any(pattern.search(r) for r in readings)]


def withheld(what: str, kinds: list[str], text: str, values: dict[str, str]) -> str:
    """The line that stands in for a text with a secret in it: the kinds, then the place and the row, never a value.

    The line is checked itself, as anything that reaches the log is: a name it carries that is also a value of the
    stack turns the place back into nothing.
    """
    place, row = _place(text, values)
    at = ", ".join(part for part in (place or "", row) if part)
    said = f"[{what}: withheld, it has {', '.join(kinds)}{f' ({at})' if at else ''}]"
    return said if not found(said, values) else f"[{what}: withheld, it has {', '.join(kinds)}]"


def _tail(argv: list[str]) -> tuple[list[str], int | None]:
    if len(argv) >= 2 and argv[-2] == "--tail":
        return argv[:-2], int(argv[-1])
    return argv, None


def main(argv: list[str]) -> int:
    args, tail = _tail(argv)
    if len(args) != 3:
        print("usage: logcheck.py <compose directory> <what it is> <file> [--tail <lines>]", file=sys.stderr)
        return 2
    compose, what, file = Path(args[0]), args[1], Path(args[2])
    try:
        text = file.read_text(encoding="utf-8")     # what cannot be read cannot be checked
        values = own_secrets(compose)
        kinds = found(text, values)
    except Unsure as why:
        print(f"[{what}: withheld, it could not be checked for secrets: {why}]")
        return WITHHELD
    except Exception as exc:  # noqa: BLE001 - whatever went wrong, its text may quote the file
        print(f"[{what}: withheld, the check for secrets failed: {type(exc).__name__}]")
        return WITHHELD
    if kinds:
        print(withheld(what, kinds, text, values))
        return WITHHELD
    lines = ANSI.sub("", text).splitlines()
    shown = lines if tail is None else lines[-tail:] if tail else []
    print(f"--- {what} ({len(shown)} of {len(lines)} lines)")
    # a line of the log is no command to the runner (`::add-mask::`, `::error::`)
    print("\n".join(line.replace("::", ": :") for line in shown))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
