"""Chat events: what the inbox reads live from its chat (arc42 §5.2).

The WebSocket inbox (websocket_inbox.py) takes its live events from an
EventSource and reads no wire format: nats_port.NatsEvents gives it the posts
and reactions of the NATS homes (no session has a Mattermost socket since
0.118.0, ADR-032), chosen in compose.event_source. The events carry bus types (model.py) and
nothing of the wire: the tools asked for raw=true show the post's own JSON
(Post.raw), never the event that brought it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, TypeAlias

from .model import Post, Reaction


@dataclass(frozen=True)
class PostEvent:
    """A post, new or edited (RT-6.12 step 3), its links read as the bus
    reads them (RT-6.15). channel_type: D, G, O or P where the event names
    it, else None (the inbox reads the channel)."""

    post: Post
    channel_type: str | None
    edited: bool
    # RT-6.42 step 12: read back through the bridge's history after an outage, not live
    replayed: bool = False
    # RT-6.65 step 8: a person's post from while the session was off, never trusted as an instruction, and why
    # (comeback.AWAY, UNMATCHED, ASK, UNSURE or UNJUDGED); "" for every other post, a whole backlog's reply on an open ask too
    stale: str = ""
    # RT-6.65: a person's event over NATS, a backlog.Pin the inbox lets go once handed over or dropped; RT-6.35 step 3a:
    # an agent's post that was missing, a latepost.Late alike
    mark: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ReactionEvent:
    """A reaction added to a post; channel_id is "" when the event names none. `via` is
    "console" for a person's answer from the operator console (RT-6.11 step 8), else ""."""

    reaction: Reaction
    channel_id: str
    replayed: bool = False  # RT-6.42 step 12: read back after an outage, not live
    via: str = ""  # RT-6.11 step 8: "console" for an answer from the operator console
    # RT-6.11 step 8: a console answer's stream sequence, which keys its seen check, so a change
    # back to an earlier answer (no, go, no) is told; a true repeat NatsPort already dropped
    answer_seq: int = 0
    # RT-6.56: a console answer whose signed approval this server checked against the pinned keys
    # (approvals.verify). Set only by the port's own check, never read from a message.
    signed: bool = False
    # RT-6.11 step 3: a person took this reaction off again; create_at is when. No answer.
    withdrawn: bool = False
    # ms; of a withdrawal read back (RT-6.65 step 4): when the answer it takes back, never told, was given, and
    # when the person's latest one never told that said something else was (0: none)
    unheard: tuple[int, int] = (0, 0)
    # RT-6.56 step 5a (#1656): a console answer whose signed approval holds in everything but the time: it ran out
    # before this process read it. A notice that approves nothing; set only by the port's own check, never `signed`.
    expired: bool = False
    # RT-6.56 step 5b (#1881): the same for an approval this host refused — the rule of approvals.verify that refused
    # it (`card`, `iat-future`, `not-pinned`, `signer`, `certificate`). A notice that approves nothing; set only by the
    # port's own check, never `signed`.
    refused: str = ""
    # RT-6.65: a person's event over NATS, a backlog.Pin the inbox lets go once handed over or dropped
    mark: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class RemarkEvent:
    """A person's remark from the operator console in the thread of an own open ask, its sender
    trusted (RT-6.11 step 14, ADR-031). Never a post or a reply: no command, approval or answer by words."""

    post: Post
    channel_id: str
    replayed: bool = False  # read back after a restart, not live
    stale: str = ""  # read back from a backlog that was not whole: why it is `stale` (comeback.AWAY)
    # RT-6.65: a backlog.Pin, as of PostEvent.mark
    mark: Any = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class MembershipEvent:
    """Someone was added to a channel or removed from one (RT-6.22): the
    user ids the event names, and its name (for the log)."""

    user_ids: tuple[str, ...]
    name: str


ChatEvent: TypeAlias = PostEvent | ReactionEvent | RemarkEvent | MembershipEvent


class EventStream(Protocol):
    """One connection's events, in the order they came. It ends when the
    connection closes (the iteration stops) or drops (it raises), and when
    the reader stops reading it (aclose): the source then reads as not
    connected and drops the connection that stream was opened on, so the next
    read connects again; a source that still held it closes it, best effort
    and time-bounded. A cancelled read leaves the source as it is: close()
    owns the connection then."""

    def __aiter__(self) -> EventStream: ...

    async def __anext__(self) -> ChatEvent: ...

    async def aclose(self) -> None: ...


class EventSource(Protocol):
    """Where the inbox's live events come from: the inbox opens it, reads its
    stream until the connection ends, opens it again on its next read, and
    shows the bot typing through it (RT-6.5)."""

    @property
    def connected(self) -> bool:
        """Whether a connection is open, so an event now reaches the inbox:
        from the dial's return, the handshake included, until the stream
        ends or close() runs."""
        ...

    async def open(self) -> None:
        """Connect and authenticate as the bot; raises when either fails.
        The inbox closes the source after a failed or cancelled open."""
        ...

    def events(self) -> EventStream:
        """The open connection's events, until it ends."""
        ...

    async def typing(self, channel_id: str, parent_id: str) -> None:
        """Show the bot typing in the channel, in thread parent_id ("" for the
        channel view), for a few seconds; raises when it cannot."""
        ...

    async def close(self) -> None:
        """Close the connection; afterwards the source reads as not connected."""
        ...
