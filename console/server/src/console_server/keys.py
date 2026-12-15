"""A person's own passkeys on the Manage page (RT-6.55 step 4, ADR-024's amendment of 2026-12-15).

The browser makes the passkeys and signs; this module only passes a change on to the login
service as that person, with the access token of their own login, and reads the list back:

- ``GET /v1/keys`` is the login service's ``GET /v1/me/keys``;
- ``POST /v1/keys/act`` is one of two acts, ``put`` (``{"act":"put","envelope":<base64url of
  the envelope's canonical bytes>}``) or ``remove`` (``{"act":"remove","credential_id":…}``),
  sent as ``PUT /v1/me/keys`` and ``DELETE /v1/me/keys/{credential_id}``.

A fixed table, never a path passed on: the credential id is checked against base64url and its
bound before it enters a path. The login service decides (a console token, a login of ten
minutes, the signatures, the bounds); its status and its JSON go back as they come, and its
503 (no relying party set) too; its 401 and other 5xx are the Directory's 502.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

REQUEST_MAX = 16 * 1024            # an act's JSON: an envelope is at most 8 KiB, as base64url about 11 KiB
CREDENTIAL_MAX = 340               # the login service's bound for a credential id (255 bytes, base64url)
B64U = re.compile(r"[A-Za-z0-9_-]+")
ACTS = ("put", "remove")


class BadAct(ValueError):
    """The browser's request is not one the table takes: 400 with why."""


@dataclass(frozen=True)
class Request:
    act: str
    envelope: str = ""
    credential_id: str = ""


def decode(raw: bytes) -> Request:
    """The browser's act, checked: JSON object, a known act, exactly its field, base64url."""
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise BadAct("the body is no JSON") from None
    if not isinstance(doc, dict):
        raise BadAct("the body is no JSON object")
    act = doc.pop("act", None)
    if act == "put":
        field, limit = "envelope", REQUEST_MAX
    elif act == "remove":
        field, limit = "credential_id", CREDENTIAL_MAX
    else:
        raise BadAct("act: one of " + ", ".join(ACTS))
    if set(doc) != {field}:
        raise BadAct(f"{act} takes {field} and nothing else")
    value: Any = doc[field]
    if not isinstance(value, str) or not value or len(value) > limit or not B64U.fullmatch(value):
        raise BadAct(f"{field}: base64url of at most {limit} characters")
    return Request(act, **{field: value})
