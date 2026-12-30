"""One held foreign request (RT-6.63 step 5): its record, whether its post changed since, and what the agent
reads instead of it; and what this process did with entries, in memory alone."""
from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from . import a2a
from .model import Post

HELD_SEC = 24 * 3600     # the ask of a held post lapses (ADR-045 point 3); the post stays held
RESERVED = "-"           # an ask's slot taken under the lock, its post not out yet (`reserve_ask`)
TEXT_MAX = 16_000        # the bridge cuts a person's live post here (inbound MaxText, runes); its history does not
# What an answer did to the held post: ONCE and YES_HERE released it, NO keeps it held.
ONCE, YES_HERE, NO = "once", "yes_here", "no"
RELEASED = (ONCE, YES_HERE)


@dataclass(frozen=True)
class Held:
    """A held post: `post` its id, `root` its thread's root ("" for a root), `channel` and `kind` (mention, dm,
    watched_channel) as the inbox classified it, `source` agent or person, `who` the requester as shown (an agent's
    name or a person's anchor), `anchor` the anchor the setting judges, `home` and `agent` (this session's bot id),
    `at` epoch s; `ask` the server's ask ("" for none), `iat` the record's number on its card, `answer` ""
    until one came (ONCE, YES_HERE, NO)."""

    post: str
    root: str
    channel: str
    kind: str
    source: str
    who: str
    anchor: str
    home: str
    agent: str
    at: int
    ask: str = ""
    iat: int = 0
    answer: str = ""
    # What release, the asks and the timers keep (RT-6.63 steps 5 to 7); an older entry reads each as its default.
    digest: str = ""         # the post as it was held or asked about last (`as_read`): one changed since is not released
    edit_at: int = 0         # ... and its edit time then, ms
    post_at: int = 0         # the post's create_at, ms: where the home's consumer starts after a restart
    fyi: bool = False        # the post's kind was an fyi one, for judging it again after a restart
    wants_ask: bool = False  # the server asks about it once a slot is free (`reserve_ask`)
    pending: bool = False    # answered "Once" or "Yes, and here", not handed to the agent yet
    by: str = ""             # the process that asked (this_process): only an earlier process's ask is asked anew
    told: bool = False       # the requester got the system reply that the agent asked its person
    later: bool = False      # not judged yet (the carrier or a follow not settled): judged again
    gone: bool = False       # the post could not be read again: the requester was asked to write anew
    out: bool = False        # judged again and handed on the inbox's way, not collected yet: a new process hands
                             # it on again (at least once across restarts, exactly once within one process)
    # The fields a later release wrote that this one does not know, kept as they are when it writes the entry.
    extra: tuple[tuple[str, Any], ...] = field(default=(), compare=False, repr=False)

    @property
    def released(self) -> bool:
        return self.answer in RELEASED

    def lapsed(self, now: float) -> bool:
        """Its ask lapsed unanswered (HELD_SEC): an answer releases nothing now; the post stays held."""
        return not self.answer and now - self.at >= HELD_SEC

    def asking(self, now: float) -> bool:
        """The server's ask for it is open (or its slot reserved, RESERVED): asked, not answered, not lapsed, its
        post still readable."""
        return bool(self.ask) and not self.answer and not self.gone and not self.lapsed(now)

    @property
    def reserved_here(self) -> bool:
        """This process holds the slot of its ask, which is not out yet (`reserve_ask`)."""
        return self.ask == RESERVED and self.by == _process

    def person(self) -> str:
        return self.anchor or self.who

    def askable(self, now: float) -> bool:
        """No ask out or reserved, no answer, readable, judged, not lapsed: the server may ask about it."""
        return not (self.ask or self.answer or self.gone or self.later) and not self.lapsed(now)

    @property
    def unsettled(self) -> bool:
        """Still to be handed over or decided: not judged yet, released and not handed over, or not answered; its
        post readable."""
        return not self.gone and (self.later or self.pending or not self.answer)

    @property
    def key(self) -> str:
        """Its key in the store: one entry per agent and post, so two agents of one owner named in one post each
        keep their own (`key`)."""
        return key(self.agent, self.post)

    @property
    def waits_for_slot(self) -> bool:
        """Held, judged, unanswered and readable, and waiting for an ask's slot (`reserve_ask`)."""
        return self.wants_ask and not (self.ask or self.answer or self.gone or self.later)

    def waits_for(self, ask: str) -> bool:
        """`ask` is its ask, and no answer is set yet."""
        return self.ask == ask and not self.answer

    @property
    def closed(self) -> bool:
        """Nothing is left to do for it: its post gone, or answered and handed over (a "No" too)."""
        return self.gone or (bool(self.answer) and not self.pending)

    @property
    def asked_about(self) -> bool:
        """The server asked about it, or told the requester so."""
        return self.told or self.ask not in ("", RESERVED)

    def reaskable(self, now: float) -> bool:
        """Its ask is open, an earlier process sent it (`by`), and this one never asked about it: only the process
        that asked knows the text on the card, so an answer to it counts there alone (RT-6.63 step 7). Of two
        processes alive at once each takes an ask over at most once, never back."""
        return self.asking(now) and self.by != _process and self.key not in _asked_here

    def waits_as(self, later: bool) -> bool:
        """Still held unanswered (`later` False) or not judged yet (`later` True), its post readable."""
        return self.later == later and not self.answer and not self.gone and not self.out

    def takeable(self, digest_now: str) -> bool:
        """Released, not handed over, readable and unchanged (`digest_now` its digest as read now)."""
        if self.gone or not self.pending:
            return False
        if not self.released:
            return False
        return not self.digest or self.digest == digest_now

    def releasable(self, now: float) -> bool:
        """It may still come through: released and not handed over, or not answered (or not judged yet) within
        HELD_SEC of the hold; an older one is never released (`rewind` starts at no other)."""
        if self.gone:
            return False
        return self.pending or ((self.later or not self.answer) and now - self.at < HELD_SEC)


_process = secrets.token_hex(8)  # this process, as an ask's `by` names it
_asked_here: set[str] = set()  # the entries this process asked about (`reserve_ask`)
_handed: set[str] = set()  # the released posts this process handed to its agent (`take`), not collected yet maybe
_settled: set[str] = set()  # the entries marked `out` whose post this process put in its agent's queue (`queued`)


def key(agent: str, post: str) -> str:
    """The store's key of the entry of `post` for `agent` (no agent name or post id has a space)."""
    return f"{agent} {post}"


def this_process() -> str:
    return _process


def digest(post: Post) -> str:
    """What a release compares: the post's thread, text and files as it was held (RT-6.63 step 7: "Once"
    releases exactly that post). An agent's text whole; a person's up to TEXT_MAX: the live copy of a person's
    longer post is cut there, the bridge's history gives it whole, and both read alike (`changed` reads its edit
    time too)."""
    text = post.message or ""
    parts = (post.root_id or "", text if _by_agent(post) else text[:TEXT_MAX], *sorted(f.id for f in post.files))
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]


def as_read(post: Post) -> dict[str, Any]:
    """What an entry keeps of the post as it is read now, for `changed`."""
    return {"digest": digest(post), "edit_at": int(post.edit_at or 0)}


def older(kept: Held, post: Any) -> bool:
    """`post` is the text before the edit that the entry keeps."""
    return int(post.edit_at or 0) < kept.edit_at


def changed(h: Held, post: Post) -> bool:
    """The post is no longer the one held or asked about last: its digest differs, or a person's post was edited
    since (an edit past TEXT_MAX changes no digest), by the chat's own times alone, never against the host's clock.
    An entry without a digest (an older one) compares nothing."""
    if not h.digest:
        return False
    if digest(post) != h.digest:
        return True
    return not _by_agent(post) and (post.edit_at or 0) > h.edit_at


def _by_agent(post: Post) -> bool:
    from .natsbus import is_nats_user  # late: natsbus is heavy, and a host reads the store without it

    return is_nats_user(str(post.user_id or ""))


# --- what the agent reads instead (foreignview decides when) -----------------------------------------------------------------------------

def held_text(who: str, word: str = "") -> str:
    return f"{word} · held back, from {who}" if word else f"held back, from {who}"


class WordKept(str):
    """Who, for a post blanked with its fixed status word kept (an fyi one: ACK, DONE…), never its text: a reply
    perhaps not addressed to the agent at all (foreignview; the crown's task rows read the word)."""


def status_word(kind: str | None, who: str) -> str:
    """The post's fyi bus word where `who` keeps it (WordKept), else ""."""
    return kind if isinstance(who, WordKept) and kind and a2a.intent(kind) == a2a.FYI else ""


def blank(post: Post, who: Held | str) -> Post:
    """The post as the addressed agent reads it while it is held: who sent it, no text, no files, nothing else (its
    fyi status word where `who` keeps it)."""
    name = who.who if isinstance(who, Held) else who
    word = status_word(post.kind, name)
    text = held_text(name, word)
    raw = blank_raw({k: getattr(post, k) for k in _RAW_KEPT}, text)
    return Post(id=post.id, channel_id=post.channel_id, root_id=post.root_id, user_id=post.user_id,
                create_at=post.create_at, edit_at=post.edit_at, message=text, kind=word or None,
                raw=MappingProxyType(raw))


_RAW_KEPT = ("id", "channel_id", "root_id", "user_id", "create_at")


def blank_raw(item: Mapping[str, Any], text: str) -> dict[str, Any]:
    """A raw post (JSON) as the addressed agent reads it while it is held: `text` is held_text's."""
    return {k: item.get(k) for k in _RAW_KEPT} | {"message": text, "held_back": True}
