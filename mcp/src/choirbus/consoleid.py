"""Which console an environment names (#1335): scheme, host and port, nothing else.

The endpoint file records it (hookapi) and the start stage counter keys by it (startstage);
cli/choirbus-lib.sh (cb_console_id, cb_own_console) normalises with the same expression, so
both sides compare the same text. Only this address is ever stored, never a join URL's path,
query or user. The standard library only: startstage imports it before the other modules.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

SHOWN_MAX = 260
_BLANKS = " \t\n\r\f\v"  # [[:space:]] of the shell in the C locale
_URL = re.compile(r"([Hh][Tt][Tt][Pp][Ss]?)://([^/?#]*@)?(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.-]+)"
                  r"(:[0-9]{0,5})?([/?#].*)?", re.DOTALL)


def console_id(url: str) -> str:
    """`scheme://host:port` in lower case, the scheme's default port where none is given;
    "" for anything that is no http(s) URL with a host."""
    found = _URL.fullmatch(url.strip(_BLANKS))
    if not found:
        return ""
    scheme = found[1].lower()
    port = int((found[4] or "")[1:] or (443 if scheme == "https" else 80))
    return f"{scheme}://{found[3].lower()}:{port}"


def shown(value: str) -> str:
    """A console as a note shows it: only a normalised URL of at most SHOWN_MAX characters."""
    if not value:
        return "set by hand"
    return value if len(value) <= SHOWN_MAX and console_id(value) == value else "unreadable"


def _stated(value: str) -> str:
    """An environment value, "" for a blank one or an unexpanded ${VAR}."""
    value = value.strip(_BLANKS)
    unexpanded = value.startswith("${") and value.endswith("}")
    return "" if unexpanded else value


def own(environ: Mapping[str, str] | None = None) -> str:
    """The console this environment names: CB_JOIN_URL, else CB_SETTINGS_URL; "" for none.
    An empty value and an unexpanded ${VAR} count as unset, as config.env reads them."""
    env = os.environ if environ is None else environ
    for name in ("CB_JOIN_URL", "CB_SETTINGS_URL"):
        if value := _stated(env.get(name, "")):
            return console_id(value)
    return ""
