"""Whom a bot's profile says it trusts and answers to (RT-6.8).

The registrar writes the trusted names a registration carries into the bot's
description (``trusts @a, @b``), but not necessarily all of them: it caps the
list and keeps human accounts only, so the profile can under-report whom the
agent trusts.

The same description names the bot's owner (``for @owner``): whose agent it
is, which ADR-001 compares with whom this session trusts (owners.py). Nothing
beyond ``for @…``, ``trusts @…`` and ``unbound`` is read; a ``+N`` in the trusted
list says the registrar cut it (ADR-003, WP3). A bot registered with the shared
secret is ``unbound``: no ``for @``, and its ``claims @…`` is unchecked and names
nobody's owner.
"""

from __future__ import annotations

import re


_CUT = re.compile(r"\+\d+")


def _trusts(description: str | None) -> str:
    m = re.search(r"trusts @([^·]*)", description or "")
    return m[1] if m else ""


def listed(description: str | None) -> set[str]:
    """The names after ``trusts @`` in a bot's description; a ``+N`` that
    marks a cut list names nobody."""
    names = re.split(r"[,\s]+@?", _CUT.sub(" ", _trusts(description)))
    return {n.lower() for n in names if re.fullmatch(r"[\w.-]+", n)}


def cut(description: str | None) -> bool:
    """The registrar wrote only part of the trusted list, marked ``+N`` (WP3)."""
    return _CUT.search(_trusts(description)) is not None


# A chat username as an owner (the registrar's, Mattermost's): lower-case
# letters, digits, ".", "-", "_". Anything else names no owner.
_USERNAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def owner(description: str | None) -> str:
    """The owner after ``for @`` in a bot's description, lower case; '' without
    one, and '' for anything that is no username (a NUL, a control character)."""
    m = re.search(r"(?:^|·)\s*for @([^\s·,]+)", description or "")
    name = m[1].lower() if m else ""
    return name if _USERNAME.fullmatch(name) else ""


def unbound(description: str | None) -> bool:
    """The registrar registered the bot with the shared secret (WP3): it is
    owned by the registrar's own account and bound to no human."""
    return re.search(r"(?:^|·)\s*unbound\s*(?:·|$)", description or "") is not None


def by_registrar(description: str | None) -> bool:
    """The registrar wrote the description (``via agent-registrar``)."""
    return "via agent-registrar" in (description or "")

