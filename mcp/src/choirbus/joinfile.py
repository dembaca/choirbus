"""The join URL and the host's settings directory (ADR-028 points 1 and 2, ADR-038; RT-6.51).

From 0.130.0 (ADR-038) the join is the environment's ``CB_JOIN_URL`` alone: no command at the
host writes a join file or the mark "fingerprint required", and the server reads neither. The
settings directory, ``~/.config/choirbus/`` of the home the user database names (``pwd``, not
``$HOME``), is named only to tell that an older host's ``join.json`` is still there
(``hostjoin``), which earns a notice.

The join URL: ``https://<console address>/join[/<home>][?owner=<username>]``. The console's
address is everything before ``/join`` (scheme, host, port and any path prefix); the home is
one segment; ``?owner=`` names the expected owner and decides nothing by itself. No user, no
fragment (a fingerprint never comes with the URL), no other query.
"""
from __future__ import annotations

import os
import pwd
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import SplitResult, parse_qsl, urlsplit

from .served import Refused

DIR_PARTS = (".config", "choirbus")
FILE = "join.json"
ENV = "CB_JOIN_URL"
# a home's name, as the channel directory and NATS take it (natsbus.CHANNEL_RE)
HOME_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
# a login's username as the trusted list and the login's check compare it: no blank, comma
# or other mark, no leading @ (the trusted list strips one)
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]{0,254}")
_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")
# the console's host as the person reads it and as it is fetched, the same: ASCII labels of
# letters, digits and hyphens (an internationalised name in its xn-- form), or an IP literal
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"{_LABEL}(?:\.{_LABEL})*|\[[0-9A-Fa-f:.]+\]")


def _home() -> str:
    """The home the user database names for this process's user (not $HOME)."""
    return pwd.getpwuid(os.getuid()).pw_dir


def directory() -> Path:
    """The host's settings directory; NoHome when the user database names none."""
    try:
        home = _home()
    except KeyError:
        raise NoHome("the user database names no home for this user") from None
    return Path(home, *DIR_PARTS)


class NoHome(OSError):
    """The user database names no home (a container's uid without a passwd entry). Never a
    FileNotFoundError: a path that cannot be looked for is not an absent one (the
    cross-review of #733)."""


def file_path() -> Path:
    return directory() / FILE


# --- the join URL ---------------------------------------------------------------------------

@dataclass(frozen=True)
class JoinURL:
    """A join URL as read: the console's address before /join, the home, the owner hint."""

    url: str          # as given, trimmed
    console: str      # https://<host lowercased>[:<port>][/<prefix>]
    home: str = ""
    owner: str = ""   # ?owner=: pre-fills the expected owner at the terminal, decides nothing


def owner_name(text: str) -> str:
    """A username as the person types or the URL gives it; Refused when it is none."""
    name = text.strip()
    if not OWNER_RE.fullmatch(name):
        raise Refused("the owner is a login username: letters, digits, dot, underscore, "
                      "hyphen or @, starting with a letter or digit")
    return name


def _path(path: str) -> tuple[str, str]:
    """(the path prefix before /join, the home) or Refused."""
    segments = path.split("/")[1:] if path.startswith("/") else []
    if segments and segments[-1] == "join":
        prefix, home = segments[:-1], ""
    elif len(segments) >= 2 and segments[-2] == "join" and segments[-1]:
        prefix, home = segments[:-2], segments[-1]
        if not HOME_RE.fullmatch(home):
            raise Refused("the home after /join is a home's name: lower-case letters, digits, "
                          "hyphen and underscore, at most 64")
    else:
        raise Refused("the path ends in /join or /join/<home>")
    if not all(_SEGMENT.fullmatch(s) and s not in (".", "..") for s in prefix):
        raise Refused("the console's path before /join holds an empty or odd segment")
    return "".join(f"/{s}" for s in prefix), home


def _text(raw: str) -> str:
    """The URL's text: trimmed, no fragment, ASCII and printable only."""
    text = raw.strip()
    if "#" in text:
        raise Refused("a join URL carries no fragment: a fingerprint never comes with it")
    if any(c.isspace() or c == "\\" or not c.isprintable() for c in text):
        raise Refused("a join URL holds no blank, backslash or control character")
    if not text.isascii():
        # what the person reads must be what is fetched: a look-alike letter or a full-width
        # dot would show one console and fetch another (the build's cross-review)
        raise Refused("a join URL is ASCII: an internationalised host name in its xn-- form")
    return text


def _netloc(parts: SplitResult) -> str:
    """The host and port as fetched: https, a host name or IP literal, no user, no empty port."""
    if parts.scheme != "https" or not parts.hostname:
        raise Refused("a join URL is https:// with a host")
    if "@" in parts.netloc:
        raise Refused("a join URL takes no user")
    host = parts.netloc.rsplit(":", 1)[0] if not parts.netloc.endswith("]") else parts.netloc
    if not _HOST.fullmatch(host) or parts.netloc.endswith(":"):
        raise Refused("a join URL's host is a name of letters, digits, dots and hyphens, or an "
                      "IP literal, with no trailing dot and no empty port")
    return parts.netloc.lower()


def _owner_hint(query: str) -> str:
    """?owner=<username> alone, or nothing."""
    if not query:
        return ""
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise Refused("a join URL's query is ?owner=<username> alone") from None
    if [k for k, _ in pairs] != ["owner"]:
        raise Refused("a join URL's query is ?owner=<username> alone")
    return owner_name(pairs[0][1])


def parse_url(raw: str) -> JoinURL:
    """A join URL, or Refused with why (never its value)."""
    text = _text(raw)
    try:
        parts = urlsplit(text)
        _ = parts.port
    except ValueError:
        raise Refused("a join URL is a URL: https://<console>/join[/<home>]") from None
    netloc = _netloc(parts)
    if "%" in parts.path:
        raise Refused("a join URL's path takes no percent sign")
    prefix, home = _path(parts.path)
    return JoinURL(text, f"https://{netloc}{prefix}", home, _owner_hint(parts.query))
