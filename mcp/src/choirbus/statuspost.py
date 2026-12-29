"""An agent's pure status post and what becomes of its wake (#1843, RT-6.6 step 5, RT-6.14 step 8): the one rule
`channel.wake_reason`, the listener's look at the listed posts (turnend.py), the turn end's count
(WebSocketInbox.queued) and the receipt (receipt.py) share.

- An `ACK` wakes nobody: it goes into the digest. Only the one that answers this agent's own `HANDOVER` wakes it.
- `PROGRESS`, `IDLE` and `DONE` that would wake the 👑's holder reach it in a bundle, at most BUNDLE_SEC after the
  first of them; a direct message wakes at once.
- One that asks something, a question mark in its running text, is no pure status post and wakes as any other.

Only in the own home: a guest channel and the lobby have no digest to carry what does not wake (RT-6.22)."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from . import a2a, mdcode
from .ids import dm_seq

if TYPE_CHECKING:
    from .model import Post
    from .port import ChatPort

log = logging.getLogger(__name__)

# How long the holder's bundle waits for more, from its first post (the owner's decision of 2026-12-29).
BUNDLE_SEC = 120.0

ACK = "ACK"
BUNDLED = ("PROGRESS", "IDLE", "DONE")
# Instead of the word: the `ACK` that answers this agent's own HANDOVER, or may (its thread cannot be read).
TAKES = "TAKES"

# What `later` says: the post goes into the digest, or into the holder's bundle.
DIGEST, BUNDLE = "digest", "bundle"

# Where a delivered item carries what `of` found; nothing shows it to the agent.
MARK = "_status"

_QUOTE = re.compile(r"^[ \t]*>.*$", re.M)
# A Markdown link with its label, and a bare address up to its last character that is no punctuation.
_LINK = re.compile(r"!?\[[^\[\]\n]{0,500}\]\([^()\n]{0,2000}\)|(?:https?://|www\.)\S*[^\s?!.,;:)]", re.I)
_ASKS = re.compile("[?\uff1f]")


def asks(text: str) -> bool:
    """A question mark in the running text: none in code, a quoted line or a link counts. What may not be code
    (mdcode) counts as text: the post wakes once too often rather than not at all."""
    out, end = [], 0
    for start, stop in mdcode.code_ranges(text):
        out.append(text[end:start])
        end = stop
    running = " ".join([*out, text[end:]])
    return bool(_ASKS.search(_LINK.sub(" ", _QUOTE.sub(" ", running))))


def word(post: Post) -> str:
    """The bus word of a pure status post, "" for any other. The caller knows whether an agent wrote it."""
    got = _word(post)
    return got if got in (ACK, *BUNDLED) and not asks(post.message) else ""


def _word(post: Post) -> str:
    return (post.kind or a2a.word(post.message) or "").upper()


async def of(client: ChatPort, post: Post, uid: str) -> str:
    """`word` for an agent's post as `uid` gets it: TAKES for the `ACK` its own HANDOVER waits for."""
    got = word(post)
    if got != ACK or not post.root_id or dm_seq(post.id) is not None:  # a HANDOVER stands in a channel
        return got
    return TAKES if await _own_handover(client, post, uid) else got


async def _own_handover(client: ChatPort, post: Post, uid: str) -> bool:
    """`uid` posted a HANDOVER in the post's thread, by the thread itself: a restart forgets nothing. True too
    where that cannot be told."""
    from . import foreignview, threadread  # late: they reach the modules that import this one

    try:
        posts = (await threadread.read(client, post.root_id)).posts
    except Exception as exc:  # noqa: BLE001 — unsure: it wakes
        log.info("the thread of an ACK was not read: %s", type(exc).__name__)
        return True
    for p in posts:
        got = foreignview.original(client, p, posts) if _word(p) == "HANDOVER" else p
        if got is None or (got.user_id == uid and _word(p) == "HANDOVER"):  # None: a copy of an unknown author's
            return True
    return False


def later(status: str, *, holder: bool, dm: bool = False) -> str:
    """Where a pure status post (`of`) goes instead of waking: DIGEST, BUNDLE for one that would wake the 👑's
    `holder`, "" where it wakes as any other post."""
    if status == ACK:
        return DIGEST
    return BUNDLE if holder and not dm and status in BUNDLED else ""
