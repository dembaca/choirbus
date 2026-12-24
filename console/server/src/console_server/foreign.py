"""The server's ask about a foreign request on the Asks page (ADR-045, RT-6.63 step 7, #1495).

The card marks it (``choirbus.foreignmark``): data, never proof. The mark's line carries a signed record
of several KiB and is never shown: every card a page reads goes through ``shown``. What the page needs to
answer is the row's ``foreign`` block, for the owner of the asked agent alone; who an agent's person is comes
from the login service's attestation, never from the card."""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from choirbus import foreignmark, foreignrecord, natsbus, signedobj
from choirbus.natsbus import Attestation, owner_token


def is_marked(ask: natsbus.OpenAsk) -> bool:
    """A full card by its scope; a record's wording, which carries no scope, by its kind and answers."""
    if ask.scope:
        return ask.scope == foreignmark.MARK_SCOPE
    return ask.kind == "question" and tuple(ask.answers) == foreignmark.ANSWERS


def shown(ask: natsbus.OpenAsk) -> natsbus.OpenAsk:
    """The ask as a page may read it: without the mark's line."""
    if not is_marked(ask):
        return ask
    # the scope is_marked stands for: a record's wording carries none
    return replace(ask, context=foreignmark.shown_context(ask.context, foreignmark.MARK_SCOPE))


def stated_iat(data: bytes) -> int:
    """``foreign_requests.iat`` of a presence body, 0 for none or anything else. The agent's word: a page only
    ever signs less for it."""
    try:
        said = json.loads(data)[foreignrecord.PRESENCE_KEY]["iat"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return 0
    return said if type(said) is int and 0 < said <= signedobj.INT_MAX else 0


def block(card: natsbus.OpenAsk, attested: Callable[[str], Attestation | None], me: str,
          known: int) -> dict[str, Any] | None:
    """The row's ``foreign`` for a full card, None where its mark cannot be read. An agent requester is named
    (``anchor``, ``name``) by its attestation; a person is looked up by the page. ``me``: the operator's anchor
    in subject form, never named as a requester."""
    try:
        mark = foreignmark.read_mark({
            "scope": card.scope, "kind": card.kind, "class": card.cls, "action": card.action,
            "answers": list(card.answers), "context": card.context, "object": card.object})
    except foreignmark.MarkError:
        return None
    if mark is None:
        return None
    got = {"from": mark.source, "who": mark.who, "home": mark.home, "post": mark.post, "iat": mark.iat,
           "record": signedobj.b64u(mark.record) if mark.record else "", "known": known,
           # the held request's own words and what was left of them out (step 6): a stranger's text, for this
           # block's one reader, the asked agent's owner
           "text": mark.text, "cut": mark.cut, "files": mark.files}
    att = attested(mark.who) if mark.source == "agent" else None
    if att and owner_token(att.owner_anchor) not in (natsbus.NO_OWNER, me):
        anchor = foreignmark.anchor(att.owner_anchor)
        if anchor and att.owner_name:
            got.update(anchor=anchor, name=att.owner_name)
    return got
