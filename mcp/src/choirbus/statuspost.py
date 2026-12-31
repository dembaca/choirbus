"""An agent's pure status post and what becomes of its wake (#1843, RT-6.6 step 5, RT-6.14 step 8): the one rule
`channel.wake_reason`, the listener's look at the listed posts (turnend.py), the turn end's count
(WebSocketInbox.queued) and the receipt (receipt.py) share.

- An `ACK` wakes nobody: it goes into the digest. Only the one that answers this agent's own `HANDOVER` wakes it:
  in its thread, or anywhere by the agent it named while the handover is open.
- `PROGRESS`, `IDLE` and `DONE` that would wake the 👑's holder reach it in a bundle, at most BUNDLE_SEC after the
  first of them; a direct message wakes at once.
- One that asks something, a question mark in its running text, is no pure status post and wakes as any other.

Only in the own home: a guest channel and the lobby have no digest to carry what does not wake (RT-6.22)."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from . import a2a, mdcode
from .ids import dm_seq

if TYPE_CHECKING:
    from .model import Post
    from .port import ChatPort

log = logging.getLogger(__name__)

# How long the holder's bundle waits for more, from its first post (the owner's decision of 2026-12-29).
BUNDLE_SEC = 120.0

# So long the thread of an `ACK` is waited for; then the `ACK` wakes.
READ_SEC = 2.0

ACK = "ACK"
BUNDLED = ("PROGRESS", "IDLE", "DONE")
# Instead of the word: the `ACK` that answers this agent's own HANDOVER, or may (its thread cannot be read).
TAKES = "TAKES"

# What `later` says: the post goes into the digest, or into the holder's bundle.
DIGEST, BUNDLE = "digest", "bundle"

# Where a delivered item carries what `of` found; nothing shows it to the agent.
MARK = "_status"

_QUOTE = re.compile(r"^[ \t]*>.*$", re.M)
# A Markdown link with its label, and a bare address up to its last character that is no punctuation;
# a full-width question mark ends it, no address holds one.
_LINK = re.compile(r"!?\[[^\[\]\n]{0,500}\]\([^()\n]{0,2000}\)|(?:https?://|www\.)[^\s\uff1f]*[^\s\uff1f?!.,;:)]", re.I)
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
    """The bus word of a pure status post, "" for any other, also where the text starts with another word than
    its props say, or with none. The caller knows whether an agent wrote it."""
    got = _word(post)
    pure = got in (ACK, *BUNDLED) and a2a.word(post.message) == got and not asks(post.message)
    return got if pure else ""


def _word(post: Post) -> str:
    return (post.kind or a2a.word(post.message) or "").upper()


def known(post: Post) -> str:
    """`word` for an agent's post as far as no thread is read: TAKES for the `ACK` of the agent this one's open
    HANDOVER named, wherever it stands, a direct message too."""
    from . import lease  # late: it reaches the modules that import this one

    got = word(post)
    return TAKES if got == ACK and lease.handing_to(post.user_id) else got


def by_thread(post: Post) -> bool:
    """The thread may still say that this `ACK` answers the own HANDOVER (`of`)."""
    return known(post) == ACK and bool(post.root_id) and dm_seq(post.id) is None  # a HANDOVER stands in a channel


async def of(client: ChatPort, post: Post, uid: str, *, mine: bool | None = None) -> str:
    """`known`, and for an `ACK` in a thread what the thread says: at most READ_SEC, so nobody who must not wait
    asks it. `mine`: `uid` posted in the thread, or not (then it is not read); None: not known."""
    if mine is False or not by_thread(post):
        return known(post)
    return TAKES if await _own_handover(client, post, uid, bool(mine)) else ACK


async def _own_handover(client: ChatPort, post: Post, uid: str, mine: bool) -> bool:
    """`uid` posted a HANDOVER in the post's thread, by the thread itself: a restart forgets nothing. Where the
    thread cannot be read in time: it is `uid`'s own, or the post names `uid`. For a HANDOVER of an unknown author:
    the thread concerns `uid`."""
    from . import threadread  # late: it reaches the modules that import this one

    posts: Sequence[Post] = ()
    try:
        async with asyncio.timeout(READ_SEC):
            posts = (await threadread.read(client, post.root_id)).posts
    except Exception as exc:  # noqa: BLE001 — unsure: it wakes whom it may be for
        log.info("the thread of an ACK was not read: %s", type(exc).__name__)
    if not posts:  # nats_port._history_thread: a failed read is a thread without posts, not an exception
        return mine or _in_own_root(post, uid) or await _concerns(client, [post], uid)
    return await _handed(client, posts, post, uid)


def _in_own_root(post: Post, uid: str) -> bool:
    """The post's thread starts with `uid`'s latest own post in the home or its HELLO, by the kept record."""
    from . import ownpost  # late, as above

    kept = ownpost.read(uid)
    return post.root_id in (kept.get("ID"), kept.get("HELLO"))


async def _handed(client: ChatPort, posts: Sequence[Post], ack: Post, uid: str) -> bool:
    """`_own_handover` by the thread's posts."""
    from . import foreignview  # late, as above

    read = [(p, foreignview.for_watch(client, p, posts)) for p in posts]
    known = [(p, got) for p, (counts, got) in read if counts]  # a copy counts only when its origin is proven
    handed = [got for p, got in known if _word(p) == "HANDOVER"]
    if any(got is not None and got.user_id == uid for got in handed):
        return True
    return None in handed and await _concerns(client, [got or p for p, got in known] + [ack], uid)


async def _concerns(client: ChatPort, posts: Sequence[Post], uid: str) -> bool:
    """`uid` wrote one of `posts` (its latest own post is known by its id behind a bridge's copy too), or one
    names it."""
    from . import foreignview, identity, ownpost, unread  # late, as above

    me, own = await identity.self_name(client), identity.own_names(client)
    last = ownpost.read(uid).get("ID")
    return any(p.user_id == uid or (last and foreignview.mirrored(client, p) == last)
               or unread.names_me(p.message, uid, me, own) for p in posts)


def later(status: str, *, holder: bool, dm: bool = False) -> str:
    """Where a pure status post (`of`) goes instead of waking: DIGEST, BUNDLE for one that would wake the 👑's
    `holder`, "" where it wakes as any other post."""
    if status == ACK:
        return DIGEST
    return BUNDLE if holder and not dm and status in BUNDLED else ""
