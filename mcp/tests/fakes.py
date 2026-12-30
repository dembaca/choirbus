"""The tests' stand-ins for the chat port (port.ChatPort, arc42 §5.1) and the
registrar session the fake bus still carries (no registration port exists since 0.118.0).

FakeChat answers from what a test hands it and records what is posted. It is
a typed subset of the port, not a Mattermost emulator: it has only the members
the port has, each with the port's signature (test_adapter_boundary checks
both, and mypy checks this file). A member the port gains is added here, with
the port's signature; what is no port member (the adapter's own attributes)
goes into a subclass in the test. FakeRegistrar does the same for the
registration port, FakeEvents for the inbox's event source (events.py);
frames() reads Mattermost WebSocket messages into events for it, and
read_frames() hands them to an inbox as its reader does. FakeBus is a
compose.BusClient: FakeChat and a FakeRegistrar on one object.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from choirbus import attest, owners, profile, session_file
from choirbus.mmjson import post_of, reaction_of, read_links, with_links
from choirbus.events import ChatEvent, MembershipEvent, PostEvent, ReactionEvent
from choirbus.foreign_answers import ForeignAnswer
from choirbus.ids import mm_name
from choirbus.model import (Channel, ChannelUser, FileInfo, Me, NotFound, Post, Reaction,
                                           Thread, UnreadChannel)
from choirbus.session_file import SessionInfo

if TYPE_CHECKING:
    from choirbus.compose import BusClient
    from choirbus.events import EventSource
    from choirbus.port import AttestedCircle, ChatPort
    from choirbus.websocket_inbox import WebSocketInbox

BOT = "u" * 26
WORK = "c" * 26


# Mattermost's WebSocket frames as events, for the tests that feed an inbox (the server reads no
# Mattermost frame any more since ADR-032; this is the reader the tests kept).
# Events that change the bot's channels (RT-6.22): the inbox reads its
# watched and guest channels again when they name the bot.
MEMBERSHIP = ("user_added", "user_removed")

# RT-6.12 step 3: Mattermost sends an edit as post_edited (same id, edit_at set).
EDITED = "post_edited"

def event_of(raw: str | bytes, permalink_base: str) -> ChatEvent | None:
    """One WebSocket frame as the inbox reads it: a post (posted,
    post_edited), a reaction (reaction_added) or a membership change
    (user_added, user_removed). None for any other frame, bad JSON, and a
    post or reaction that is no JSON object. permalink_base: the bus's
    permalinks in a post become bare ids (RT-6.15)."""
    try:
        msg = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if msg.get("event") == "reaction_added":
        return _reaction(msg)
    if msg.get("event") in MEMBERSHIP:
        data, where = msg.get("data") or {}, msg.get("broadcast") or {}
        named = (data.get("user_id"), where.get("user_id"))
        return MembershipEvent(user_ids=tuple(u for u in named if isinstance(u, str) and u),
                               name=str(msg.get("event")))
    if msg.get("event") in ("posted", EDITED):
        return _post(msg, permalink_base)
    return None


def _post(msg: dict[str, Any], permalink_base: str) -> PostEvent | None:
    """A posted or post_edited frame; its post comes as JSON text or as an object."""
    data = msg.get("data") or {}
    post_raw = data.get("post")
    if isinstance(post_raw, str):
        try:
            found = json.loads(post_raw)
        except json.JSONDecodeError:
            return None
    elif isinstance(post_raw, dict):
        found = post_raw
    else:
        return None
    if not isinstance(found, dict) or not found:
        return None
    # RT-6.15: the bus's permalinks as bare ids, odd links written out.
    post = post_of(read_links(found, permalink_base))
    return PostEvent(post=post, channel_type=data.get("channel_type"),
                     edited=msg.get("event") == EDITED)


def _reaction(msg: dict[str, Any]) -> ReactionEvent | None:
    """A reaction_added frame: its reaction as JSON text or an object, its
    channel from the broadcast."""
    raw = (msg.get("data") or {}).get("reaction")
    try:
        reaction = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except json.JSONDecodeError:
        return None
    cid = (msg.get("broadcast") or {}).get("channel_id", "")
    if not isinstance(reaction, dict):
        return None
    return ReactionEvent(reaction=reaction_of(reaction), channel_id=str(cid or ""))


# The chat the status of the running test is shown on (see conftest: _show_by_bridge).
ACTIVE: FakeChat | None = None


async def member_rows(client: ChatPort, name: str) -> list[dict[str, Any]]:
    """A test double for the NATS roster of the home (NatsPort.roster_rows), for tests with only
    the chat fake: conftest and hook_rig swap lease._rows for it while no NATS home is registered.
    The server reads no Mattermost roster (#1548); this builds the home's rows from the fake's
    members and their statuses, as the bridge shows each agent's presence, with the keys lease
    reads; not all of roster_rows' (no nats, names, guest or status), the crown by the 👑 emoji and
    not the view's holder, oldest first. Only the home has one, whichever channel is asked about,
    as over NATS; a member counts by the registrar's prefix, the fake's way to tell its agents from
    its people. It is to shrink (#1550): tests that pin the emoji crown or the order pin it."""
    from choirbus import session_file
    from datetime import datetime, timezone

    if not _is_home(client, name):
        return []
    prefix = session_file.agent_prefix()
    users = sorted((u for u in await client.channel_users(await client.work_channel_id())
                    if u.username.startswith(prefix) and not u.deleted), key=lambda u: u.create_at)
    if not users:
        return []
    status = await client.presences([u.id for u in users])
    now = datetime.now(timezone.utc)
    return [_member_row(u, status.get(u.id) or "offline", now) for u in users]


def _is_home(client: ChatPort, name: str) -> bool:
    """Whether `name` is the client's home, with or without its `~`, in any case."""
    home = str(client.work_channel_name or "").lstrip("~").lower()
    return bool(name) and name.lstrip("~").lower() == home


def _member_row(u: Any, presence: str, now: Any) -> dict[str, Any]:
    """One member's roster row for member_rows, from its custom status and presence."""
    from choirbus import a2a, lease
    from choirbus.model import StatusMark

    custom = u.custom_status
    emoji = str(custom.get("emoji") or "")
    on = lease.live(custom, now)
    reachable = presence != "offline" and on and emoji != a2a.status_emoji(StatusMark.IDLE)
    until = lease._at(custom.get("expires_at")) if custom.get("duration") else None
    text = str(custom.get("text") or "")
    return {"id": u.id, "username": u.username, "create_at": u.create_at, "presence": presence,
            "emoji": emoji, "text": text, "home": lease.home_of(text), "live": on,
            "until_ms": int(until.timestamp() * 1000) if until else 0, "reachable": reachable,
            "crown": reachable and emoji == a2a.status_emoji(StatusMark.COORDINATOR)}


def rows_without_nats_home(real: Any, *, needs_active: bool = False) -> Any:
    """lease._rows for a test or the hook rig: member_rows while no NATS home is registered (and,
    with needs_active, a chat fake is shown on), else the real one. The roster is NATS's alone
    (#1548); without a NATS home the chat fake's members stand for it."""
    from choirbus import lease

    def chat_only() -> bool:
        if needs_active and ACTIVE is None:
            return False
        return lease._nats_source is None and not lease._nats_home

    async def rows(client: ChatPort, channel_id: str, name: str = "") -> list[dict[str, Any]]:
        if chat_only():
            return await member_rows(client, name)
        got: list[dict[str, Any]] = await real(client, channel_id, name)
        return got

    return rows
# lease.status_mirrored as it is (conftest swaps it for tests that have only the chat fake).
REAL_MIRRORED: Any = None


class FakeChat:
    """A ChatPort for tests: a bot, its work channel, posts, people, reactions.

    posts: Post or post JSON, newest first, as channel_posts returns them;
    posts_after returns them all. post_id: the id a post of the bot gets.
    reactions: post id -> Reaction or reaction JSON. names: user id ->
    username; agents: the user ids that are agents; trusted: user id ->
    username of the trusted humans; descriptions: user id -> bot description
    (missing: not readable, ADR-003); native_owners: user id -> username of
    the bot's native owner (missing: not readable, WP3); attestations: user
    id -> the attestation its account carries (RT-6.24); channel: every
    channel's name. props: the own account's props.
    members, presence: the accounts in every channel with their custom
    status, and who is online (the lease's roster); status: the own custom
    status written last; header: the channel header. bots: the bot accounts
    by lower-case username (RT-6.21), in the channel or not. people: user
    id -> username of the accounts that are people, not bots (human_id,
    humans_among); none by default, so a mention stays as written.
    dms: the DM channels, direct_channel_with adds its own;
    missing_channels: ids get_channel reports NotFound for; viewed: the
    channels marked read; sent_sync: what post_sync and post_by_name_sync
    sent. No lobby of its own (it is the home), no channel names, no
    permalink base: links stay as written.
    """

    token: str | None = "t"
    session: SessionInfo | None = None
    work_channel_name = "agents"
    channel_name = ""
    project_channel_name = ""
    permalink_base = ""
    trusted_source = ""

    def __init__(self, *, uid: str = BOT, username: str = "agent-me", created: int = 0,
                 posts: Iterable[Post | Mapping[str, Any]] = (),
                 reactions: Mapping[str, Iterable[Reaction | Mapping[str, Any]]] | None = None,
                 names: Mapping[str, str] | None = None, agents: Collection[str] = (),
                 trusted: Mapping[str, str] | None = None,
                 descriptions: Mapping[str, str] | None = None,
                 native_owners: Mapping[str, str] | None = None,
                 attestations: Mapping[str, str] | None = None,
                 people: Mapping[str, str] | None = None, channel: str = "agents",
                 channels: Iterable[UnreadChannel] = (), post_id: str = "new") -> None:
        global ACTIVE
        ACTIVE = self
        self.me = Me(id=uid, username=username, raw={"id": uid, "username": username})
        self.created = created
        # As given; a test may change them, they are read as Post and Reaction.
        self.posts: list[Post | Mapping[str, Any]] = list(posts)
        self.reacts: dict[str, list[Reaction | Mapping[str, Any]]] = {
            pid: list(rs) for pid, rs in (reactions or {}).items()}
        self.names = dict(names or {})
        self._agents = set(agents)
        self.trusted = dict(trusted or {})
        self.descriptions = dict(descriptions or {})
        self.native_owners = dict(native_owners or {})
        self.attestations = dict(attestations or {})
        self.people = dict(people or {})
        self.props: dict[str, str] = {}
        self.channel = channel
        self.channels = list(channels)
        self.post_id = post_id
        self.members: list[ChannelUser] = []
        self.presence: dict[str, str] = {}
        self.bots: dict[str, ChannelUser] = {}
        self.status: dict[str, str] | None = None
        self.header = ""
        self.emojis: set[str] = set()  # the custom emoji the chat has (RT-6.6 step 7)
        self.emoji_asked: list[str] = []
        self.dms: set[str] = set()
        self.missing_channels: set[str] = set()
        self.viewed: list[str] = []
        self.sent_sync: list[dict[str, Any]] = []
        self.guest_join_failures: dict[str, str] = {}
        self.posted: list[dict[str, Any]] = []
        self.calls: list[tuple[str, int | None, int | None]] = []
        # RT-6.23: file id -> its info, and its content and preview.
        self.files: dict[str, FileInfo] = {}
        self.contents: dict[tuple[str, bool], bytes] = {}
        # RT-6.33: the files uploaded, and the ids the next uploads get.
        self.uploads: list[dict[str, Any]] = []
        self.upload_ids: list[str] = []
        # RT-6.25 step 8: the registrar's ask-mode record per home, and each read.
        self.mode_records: dict[str, str | BaseException] = {}
        self.fetched: list[str] = []
        self.mandate_records: dict[str, str | BaseException] = {}
        self.guests: set[str] = set()   # guest_channel_ids (RT-6.22)
        self.fetched_mandates: list[str] = []
        # RT-6.26 step 10: the bridge's crown record per home (or what it raises), each read.
        self.crown_records: dict[str, str | BaseException] = {}
        self.fetched_crowns: list[str] = []
        # RT-6.31: the registrar's debug record per home (or what it raises), each read.
        self.debug_records: dict[str, str | BaseException] = {}
        self.fetched_debug: list[str] = []
        # RT-6.26: the home's pinned posts (or an exception they raise), how
        # often they were read; channel ids by name besides the work channel.
        self.pinned: list[Post | Mapping[str, Any]] | BaseException = []
        self.pinned_reads = 0
        self.channel_ids: dict[str, str] = {}

    def _posts(self) -> list[Post]:
        return [p if isinstance(p, Post) else post_of(p) for p in self.posts]

    async def get_me(self) -> Me:
        return self.me

    async def account_created(self) -> int:
        return self.created

    async def work_channel_id(self) -> str:
        return WORK

    async def join_channel(self, channel_name: str) -> str:
        """Any channel is the work channel; a name not in `channel` is missing."""
        if channel_name != self.channel:
            raise LookupError(f"no channel {channel_name}")
        return WORK

    async def get_channel_id(self, channel_name: str | None = None,
                             team_name: str | None = None) -> str:
        """`channel` (or no name) is the work channel, else `channel_ids`;
        any other name is missing."""
        if not channel_name or channel_name == self.channel:
            return WORK
        if channel_name in self.channel_ids:
            return self.channel_ids[channel_name]
        raise NotFound(f"no channel {channel_name}")

    async def lobby_channel_id(self) -> str:
        """The home: the lobby is no channel of its own."""
        return await self.work_channel_id()

    def forget_guests(self) -> None:
        """Nothing kept: guest_channel_ids reads `guests` each time."""

    async def get_channel(self, channel_id: str) -> Channel:
        """Ids in `dms` are DMs; every other channel is open and named `channel`,
        except one in `missing_channels`, which is not there (NotFound)."""
        if channel_id in self.missing_channels:
            raise NotFound(f"no channel {channel_id}")
        return Channel(id=channel_id, name=self.channel, type="D" if channel_id in self.dms else "O")

    async def post_channel_id(self, post_id: str) -> str:
        """The channel of a post in `posts`, else the work channel."""
        return next((p.channel_id for p in self._posts() if p.id == post_id and p.channel_id), WORK)

    async def usernames(self, user_ids: set[str]) -> dict[str, str]:
        return {i: self.names[i] for i in user_ids if i in self.names}

    async def bot_agents(self, user_ids: set[str]) -> dict[str, str]:
        """`bot_records`: bot id -> the agent's NATS name, as the bridge's records give it."""
        records = getattr(self, "bot_records", {})
        return {i: records[i] for i in user_ids if i in records}

    async def username(self, user_id: str) -> str:
        """From `names`; raises KeyError for anyone else."""
        return self.names[user_id]

    async def agents(self, user_ids: set[str]) -> set[str]:
        return set(user_ids) & self._agents

    def _people(self) -> dict[str, str]:
        """lower-case username -> user id of `people`."""
        return {n.lower(): i for i, n in self.people.items()}

    async def human_id(self, username: str) -> str | None:
        return self._people().get(username.strip().lstrip("@").lower())

    async def humans_among(self, names: set[str]) -> set[str]:
        people = self._people()
        return {n for n in names if n.lower() in people}

    async def direct_channel_with(self, user_id: str) -> str:
        """A DM id made from the user id, added to `dms`."""
        cid = f"dm{user_id}"[:26]
        self.dms.add(cid)
        return cid

    async def direct_channel_with_bot(self, username: str) -> str:
        """The DM with a bot in `bots` or an agent in `names`; ValueError for
        a person or an unknown name, InvalidId for an invalid one."""
        name = mm_name(username.strip().lstrip("@").lower(), "user")
        if name in self.bots:
            return await self.direct_channel_with(self.bots[name].id)
        agent = next((i for i, n in self.names.items() if n.lower() == name and i in self._agents), None)
        if agent:
            return await self.direct_channel_with(agent)
        if name in self._people():
            raise ValueError(f"{name} is a person: ask people with ask_human")
        raise ValueError(f"no user {name}")

    async def trusted_humans(self) -> dict[str, str]:
        return dict(self.trusted)

    async def bot_description(self, user_id: str) -> str | None:
        return self.descriptions.get(user_id)

    async def agent_owner(self, user_id: str, *, at: float | None = None) -> str | None:
        """The old adapter's rule (decide, below, once owners.decide) on `native_owners`, `descriptions`
        and a valid attestation in `attestations` (RT-6.24)."""
        claim = await owners.attested(cast("ChatPort", self), user_id)
        return decide(self.native_owners.get(user_id), self.descriptions.get(user_id),
                             user_id, claim)

    async def attested_circle(self, user_id: str, *, at: float | None = None) -> AttestedCircle | None:
        return None

    async def agent_anchor(self, user_id: str) -> str | None:
        return None  # nothing is relayed to a session with a Mattermost bot (RT-6.47)

    async def own_anchors(self) -> frozenset[str] | None:
        return None

    async def trust_closed(self) -> bool:
        return False

    async def may_approve(self, user_id: str) -> bool | None:
        return None

    async def unapproved(self, posts: Sequence[Post]) -> set[tuple[str, ...]]:
        return set()

    def foreign_console_answers(self, post: Post) -> Sequence[ForeignAnswer]:
        return []

    async def held_by_askers(self, posts: Sequence[Post]) -> dict[str, bool]:
        return dict(getattr(self, "held_records", {}))

    async def asks_waiting(self) -> dict[str, set[str]]:
        return {}

    async def bot_accounts(self, user_ids: set[str]) -> set[str]:
        return set(user_ids) & (self._agents | {u.id for u in self.bots.values()})

    async def agent_attestation(self, user_id: str) -> str | None:
        """`attestations`; '' for a bot with a readable description and none."""
        if user_id in self.attestations:
            return self.attestations[user_id]
        return "" if user_id in self.descriptions else None

    async def attestation_record(self, bot_id: str) -> str | None:
        """`attestations[bot_id]` (RT-6.24 step 5), None for a bot without one."""
        return self.attestations.get(bot_id) or None

    async def member_channels(self) -> list[UnreadChannel]:
        return list(self.channels)

    async def view_channel(self, channel_id: str) -> None:
        self.viewed.append(channel_id)

    async def channel_users(self, channel_id: str) -> list[ChannelUser]:
        return list(self.members)

    async def bots_named(self, usernames: set[str]) -> dict[str, ChannelUser]:
        return {n.lower(): self.bots[n.lower()] for n in usernames if n.lower() in self.bots}

    async def is_member(self, channel_id: str, user_id: str) -> bool:
        """Every channel has the accounts in `members`."""
        return any(m.id == user_id for m in self.members)

    async def presences(self, user_ids: list[str]) -> dict[str, str]:
        return {i: self.presence[i] for i in user_ids if i in self.presence}

    def _shown_by_the_bridge(self, shown: dict[str, Any] | None) -> None:
        """The status this server states for its presence (plan B piece 9, lease._show_by_bridge):
        the bridge shows it as the status here, the crown by the claims (RT-6.38), and on the own
        member row."""
        if shown is None:
            self.status = None
            self.members = [ChannelUser(m.id, m.username, m.create_at, custom_status={})
                            if m.id == self.me.id else m for m in self.members]
            return
        crowned = bool(shown.get("crown"))
        self.status = {"emoji": "crown" if crowned else shown["emoji"],
                       "text": f"coordinator · {shown['text']}" if crowned else shown["text"],
                       "duration": "date_and_time",
                       "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(shown["until"])))}
        self.members = [ChannelUser(m.id, m.username, m.create_at, custom_status=self.status)
                        if m.id == self.me.id else m for m in self.members]

    async def guest_channel_ids(self) -> set[str]:
        return set(self.guests)

    async def mandate_record(self, channel_id: str) -> str | None:
        """`mandate_records[channel_id]` (RT-6.26 step 8): a JWS, or an exception
        it raises; None (404) for a home without one. Counted in `fetched_mandates`."""
        self.fetched_mandates.append(channel_id)
        got = self.mandate_records.get(channel_id)
        if isinstance(got, BaseException):
            raise got
        return got

    async def crown_record(self, channel_id: str) -> str | None:
        """`crown_records[channel_id]` (RT-6.26 step 10): a JWS, or an exception it
        raises; None (404) for a home without one. Counted in `fetched_crowns`."""
        self.fetched_crowns.append(channel_id)
        got = self.crown_records.get(channel_id)
        if isinstance(got, BaseException):
            raise got
        return got

    async def debug_record(self, channel_id: str) -> str | None:
        """`debug_records[channel_id]` (RT-6.31 step 2): a JWS, or an exception
        it raises; None (the exact 404) for a home without one. Counted in `fetched_debug`."""
        self.fetched_debug.append(channel_id)
        got = self.debug_records.get(channel_id)
        if isinstance(got, BaseException):
            raise got
        return got

    async def ask_mode_record(self, channel_id: str) -> str | None:
        """`mode_records[channel_id]` (RT-6.25 step 8): a JWS, or an exception
        it raises; None (404) for a home without one. Counted in `fetched`."""
        self.fetched.append(channel_id)
        got = self.mode_records.get(channel_id)
        if isinstance(got, BaseException):
            raise got
        return got

    async def post(self, message: str, *, channel_id: str | None = None,
                   root_id: str | None = None, props: dict[str, Any] | None = None,
                   file_ids: Sequence[str] = ()) -> Post:
        """Records the post (file_ids only when given); it comes back with the id post_id."""
        self.posted.append({"message": message, "channel_id": channel_id,
                            "root_id": root_id, "props": props}
                           | ({"file_ids": list(file_ids)} if file_ids else {}))
        return post_of({"id": self.post_id, "message": message, "user_id": self.me.id,
                        "channel_id": channel_id or WORK, "root_id": root_id or "",
                        "file_ids": list(file_ids)})

    def post_sync(self, message: str, *, channel_id: str, root_id: str = "",
                  props: dict[str, Any] | None = None, timeout: float = 5.0) -> Post:
        """Records the post in `sent_sync`; it comes back with the id post_id."""
        self.sent_sync.append({"message": message, "channel_id": channel_id,
                               "root_id": root_id, "props": props})
        return post_of({"id": self.post_id, "message": message, "user_id": self.me.id,
                        "channel_id": channel_id, "root_id": root_id})

    def post_by_name_sync(self, channel_name: str, message: str, *, join: str = "") -> bool:
        """Records the post in `sent_sync`; a name not in `channel` is missing."""
        self.sent_sync.append({"message": message, "channel_name": channel_name, "join": join})
        return channel_name == self.channel

    async def upload_file(self, channel_id: str, name: str, data: bytes) -> FileInfo:
        """Records the upload in `uploads`; the file gets the next id of `upload_ids`."""
        fid = self.upload_ids.pop(0) if self.upload_ids else f"{len(self.uploads):0>26}"
        self.uploads.append({"channel_id": channel_id, "name": name, "size": len(data), "id": fid})
        return FileInfo(id=fid, name=name, extension=name.rpartition(".")[2], size=len(data))

    def remarks_of(self, root: str) -> list[Post]:
        return []

    async def thread(self, post_id: str) -> Thread:
        return Thread(post_id, posts=tuple(p for p in self._posts() if post_id in (p.id, p.root_id)))

    async def channel_posts(self, channel_id: str, *, per_page: int | None = None,
                            since_ms: int | None = None) -> list[Post]:
        self.calls.append(("posts", per_page, since_ms))
        if since_ms is not None:
            # Mattermost's `since`: created, edited or with a reaction since (a reaction
            # moves the post's update_at).
            return [p for p in self._posts() if p.create_at >= since_ms or p.edit_at >= since_ms
                    or any(r.create_at >= since_ms for r in p.reactions)]
        return self._posts()[:per_page]

    async def list_recent(self, *, channel_id: str | None = None, per_page: int = 20,
                          since_ms: int | None = None) -> list[Post]:
        """The newest `per_page` posts (or those since `since_ms`), oldest first."""
        posts = self._posts()
        posts = [p for p in posts if p.create_at >= since_ms] if since_ms is not None else posts[:per_page]
        return sorted(posts, key=lambda p: p.create_at)

    async def copies_through(self, channel_id: str, since_ms: int) -> int:
        return 0  # no NATS home (RT-6.36 step 4)

    async def posts_after(self, since_ms: int, *, channel_id: str | None = None,
                          max_pages: int = 25) -> list[Post]:
        """All posts: the test hands only what came after."""
        return self._posts()

    def with_links(self, post: Post) -> Post:
        """As the adapter reads a post's links, with this fake's permalink base."""
        return with_links(post, self.permalink_base)

    async def file_info(self, file_id: str) -> FileInfo:
        return self.files[file_id]

    async def file_bytes(self, file_id: str, *, preview: bool = False, limit: int) -> bytes:
        """The content handed in self.contents[(id, preview)], cut at limit + 1."""
        self.calls.append(("preview" if preview else "file", limit, None))
        return self.contents[(file_id, preview)][:limit + 1]

    async def reactions(self, post_id: str) -> list[Reaction]:
        return [r if isinstance(r, Reaction) else reaction_of(r) for r in self.reacts.get(post_id, [])]

    async def add_reaction(self, post_id: str, emoji: str) -> None:
        """The bot's reaction, kept in `reacts` (reactions reads it back)."""
        self.reacts.setdefault(post_id, []).append(
            Reaction(user_id=self.me.id, post_id=post_id, emoji_name=emoji))


class HookClient(FakeChat):
    """FakeChat as the hook API's tests name it: no channel names, so the
    work channel is the one watched."""


class FakeRegistrar:
    """A RegistrationPort for tests: the registrar session without a registrar.

    info: the bot session_start registers; setup: what finish_session_setup
    reports. calls: what was asked of it, in order.
    Its public methods are the port's, each with the port's signature.
    Unlike the adapter, session_end never raises (the adapter does without a
    name and a bot).
    """

    def __init__(self, *, info: SessionInfo | None = None,
                 setup: Mapping[str, Any] | None = None) -> None:
        self.info = info or SessionInfo(url="https://mm.example", name="agent-x",
                                        username="agent-agent-x", user_id=BOT)
        self.setup = dict(setup or {})
        self.session: SessionInfo | None = None
        self.reused = False
        self.reaped: list[str] = []
        self.profile_warning = ""
        self.session_file_status: dict[str, Any] = {}
        self.calls: list[str] = []

    @property
    def bot_id(self) -> str:
        return self.session.user_id if self.session else ""

    async def session_start(self, name: str, display_name: str | None = None, *,
                            unique: bool = True) -> SessionInfo:
        """Registers `info`, or returns the bot it has (reused)."""
        self.calls.append(f"session_start {name}")
        self.reused = self.session is not None
        if self.session is None:
            self.session = self.info
            self.session_file_status = {"path": "", "written": True}
        return self.session

    async def finish_session_setup(self) -> dict[str, Any]:
        self.calls.append("finish_session_setup")
        return dict(self.setup)

    async def session_end(self, name: str | None = None) -> None:
        self.calls.append(f"session_end {name or ''}".rstrip())
        self.session = None

    def shutdown_sync(self) -> str:
        self.calls.append("shutdown_sync")
        if self.session is None:
            return "no session"
        name, self.session = self.session.name, None
        return f"unregistered {name}"


class FakeBus(FakeChat):
    """A compose.BusClient for tests: FakeChat's chat and a FakeRegistrar's
    registrar session on one object, as the entry points hold them. The
    registration members go to `registrar`, whose bot the chat speaks as.

    Unlike FakeChat, the bot's posts are kept: each gets a new id and a later
    create_at and goes first into `posts` (as channel_posts reads them); one
    sent with post() is kept; the bus's own bookkeeping is the server's, not
    the fake's (#255: compose.Remembered wraps whichever port it was handed).
    """

    def __init__(self, registrar: FakeRegistrar | None = None, **chat: Any) -> None:
        self.registrar = registrar or FakeRegistrar()
        info = self.registrar.info
        super().__init__(uid=info.user_id, username=info.username, **chat)
        self.clock = int(time.time() * 1000)  # within the day the bus reads back (unread.DAY_MS)
        self.serial = 0

    async def member_channels(self) -> list[UnreadChannel]:
        """The work channel, its newest post the newest in `posts`; then `channels`."""
        newest = max((p.create_at for p in self._posts() if p.channel_id == WORK), default=0)
        return [UnreadChannel(WORK, "O", last_post_at=newest, name=self.channel), *self.channels]

    # --- the registration port: the registrar's -----------------------------
    @property
    def session(self) -> SessionInfo | None:  # type: ignore[override]
        return self.registrar.session

    @property
    def bot_id(self) -> str:
        return self.registrar.bot_id

    @property
    def reused(self) -> bool:
        return self.registrar.reused

    @property
    def reaped(self) -> list[str]:
        return self.registrar.reaped

    @property
    def profile_warning(self) -> str:
        return self.registrar.profile_warning

    @property
    def session_file_status(self) -> dict[str, Any]:
        return self.registrar.session_file_status

    async def session_start(self, name: str, display_name: str | None = None, *,
                            unique: bool = True) -> SessionInfo:
        return await self.registrar.session_start(name, display_name, unique=unique)

    async def finish_session_setup(self) -> dict[str, Any]:
        return await self.registrar.finish_session_setup()

    async def session_end(self, name: str | None = None) -> None:
        await self.registrar.session_end(name)

    def shutdown_sync(self) -> str:
        return self.registrar.shutdown_sync()

    # --- the bot's posts, kept -----------------------------------------------
    def _kept(self, message: str, channel_id: str, root_id: str,
              props: Mapping[str, Any] | None, file_ids: Sequence[str] = ()) -> Post:
        self.serial += 1
        self.clock += 1_000
        post = post_of({"id": f"{self.serial:0>26}", "message": message, "user_id": self.me.id,
                        "channel_id": channel_id, "root_id": root_id, "create_at": self.clock,
                        "props": dict(props or {}), "file_ids": list(file_ids)})
        self.posts.insert(0, post)
        return post

    async def post(self, message: str, *, channel_id: str | None = None,
                   root_id: str | None = None, props: dict[str, Any] | None = None,
                   file_ids: Sequence[str] = ()) -> Post:
        """Recorded in `posted` as by FakeChat, and kept: the bus's own-post
        bookkeeping is the server's (compose.Remembered), not the fake's."""
        await super().post(message, channel_id=channel_id, root_id=root_id, props=props,
                           file_ids=file_ids)
        return self._kept(message, channel_id or WORK, root_id or "", props, file_ids)

    def post_sync(self, message: str, *, channel_id: str, root_id: str = "",
                  props: dict[str, Any] | None = None, timeout: float = 5.0) -> Post:
        """Recorded in `sent_sync` as by FakeChat, and kept; the bus records
        nothing for a synchronous post (post_sync's own contract)."""
        super().post_sync(message, channel_id=channel_id, root_id=root_id, props=props,
                          timeout=timeout)
        return self._kept(message, channel_id, root_id, props)

    def arrive(self, post: Mapping[str, Any]) -> PostEvent:
        """Someone else's post in the work channel (unless it names another):
        kept in `posts`, and its event for FakeEvents to deliver."""
        self.clock += 1_000
        got = post_of({"channel_id": WORK, "root_id": "", "create_at": self.clock, "props": {}}
                      | dict(post))
        self.posts.insert(0, got)
        return PostEvent(post=got, channel_type="O", edited=False)


class FakeEvents:
    """An event source (events.EventSource) for tests: connected as handed in
    (connected by default, so the inbox reads as connected without dialling),
    connected again by open(). Its stream gives `pending`, then ends, or
    raises `error`; its end, and aclose(), leave it not connected, as a
    real source's do. held: the stream does not end when `pending` runs
    out but waits for push(), as an open socket does, until close().
    opens: how often open() ran; closed: close() ran;
    typed: each typing indicator sent, as {channel_id, parent_id}."""

    def __init__(self, *events: ChatEvent, connected: bool = True,
                 error: BaseException | None = None, held: bool = False) -> None:
        self.pending: list[ChatEvent] = list(events)
        self.connected = connected
        self.error = error
        self.held = held
        self.more = asyncio.Event()
        self.opens = 0
        self.closed = False
        self.typed: list[dict[str, str]] = []

    def push(self, *events: ChatEvent) -> None:
        """Events arriving on the open stream."""
        self.pending.extend(events)
        self.more.set()

    async def open(self) -> None:
        self.opens += 1
        self.connected = True

    def events(self) -> _FakeStream:
        return _FakeStream(self)

    async def typing(self, channel_id: str, parent_id: str) -> None:
        self.typed.append({"channel_id": channel_id, "parent_id": parent_id})

    async def close(self) -> None:
        self.closed = True
        self.connected = False
        self.more.set()


class _FakeStream:
    def __init__(self, source: FakeEvents) -> None:
        self._source = source

    def __aiter__(self) -> _FakeStream:
        return self

    async def __anext__(self) -> ChatEvent:
        while self._source.held and self._source.connected and not self._source.pending:
            self._source.more.clear()
            await self._source.more.wait()
        if self._source.pending:
            return self._source.pending.pop(0)
        self._source.connected = False
        if self._source.error is not None:
            raise self._source.error
        raise StopAsyncIteration

    async def aclose(self) -> None:
        self._source.connected = False


def frames(*messages: str | Mapping[str, Any], permalink_base: str = "") -> list[ChatEvent]:
    """Mattermost WebSocket messages (JSON text or objects) as the adapter's
    event source reads them (mattermost_ws.event_of); those it ignores left out."""
    found = (event_of(m if isinstance(m, str) else json.dumps(m), permalink_base) for m in messages)
    return [e for e in found if e is not None]


async def read_frames(inbox: WebSocketInbox, *messages: str | Mapping[str, Any],
                      permalink_base: str = "") -> None:
    """The inbox's reader takes these Mattermost WebSocket messages, one by one."""
    for event in frames(*messages, permalink_base=permalink_base):
        await inbox._on_event(event)


if TYPE_CHECKING:
    def _fake_chat_is_a_port(fake: FakeChat) -> ChatPort:
        """mypy checks that the fakes satisfy their ports, structurally."""
        return fake

    def _fake_events_is_a_source(fake: FakeEvents) -> EventSource:
        return fake

    def _fake_bus_is_a_bus_client(fake: FakeBus) -> BusClient:
        """What the entry points hold (compose.BusClient): both ports, one object."""
        return fake


class NatsStub:
    """A client of a NATS home: no Mattermost bots, a port that says where a NATS name is."""

    def __init__(self, where: Mapping[str, str | None]) -> None:
        self.where = where

    async def bots_named(self, names: Any) -> dict[str, Any]:
        return {}

    async def is_member(self, channel_id: str, user_id: str) -> bool:
        return False

    async def whereabouts(self, channel_id: str, name: str) -> str | None:
        return self.where.get(name)


log = logging.getLogger(__name__)


# The rule that combined a bot's native owner and its description, from the Mattermost adapter's
# days (owners.decide, removed in 0.118.0: no production caller was left); the double keeps it.
def decide(native: str | None, description: str | None, user_id: str = "",
           claim: attest.Claim | None = None) -> str | None:
    """The agent's owner, lower case, from its native owner (`native`: the
    username the chat system keeps as the bot's owner; None when unreadable or
    not a human) and its description (ADR-003, WP3); '' for none, None when
    neither can be read.

    The registrar's own account is never a human owner: it owns every bot it
    did not bind, so an ``unbound`` description, and one the registrar wrote
    without ``for @``, name no owner whatever `native` says. A native owner
    that disagrees with ``for @`` makes no owner either (foreign), logged.

    A valid attestation (`claim`, RT-6.24 step 5) replaces the description.
    ``via: enrollment`` names the owner the registrar checked: it stands,
    whatever `native` says. ``via: secret`` is only the caller's claim and
    never makes an agent more trusted than without it: its owner counts only
    where a readable native owner agrees; else no owner (foreign)."""
    if claim is not None:
        owner = claim.responsible
        if claim.via == attest.ENROLLMENT or not owner:
            return owner
        # via secret: only a readable native owner that agrees makes it count.
        if native is None or owner != native.lower():
            log.info("agent %s: its attestation (via secret) claims @%s, native owner %s: "
                     "no owner (foreign)", user_id, owner, f"@{native.lower()}" if native else "unread")
            return ""
        return owner
    if native is None and description is None:
        return None
    claimed = profile.owner(description)
    if native is None or profile.unbound(description):
        return claimed
    native = native.lower()
    if claimed and claimed != native:
        log.warning("agent %s: native owner @%s but description for @%s: foreign",
                    user_id, native, claimed)
        return ""
    if not claimed and profile.by_registrar(description):
        return ""  # the registrar's account owns it
    return native


def older_host_seen(uid: str, key: str) -> None:
    """The asks file's line `SEEN=<key>` as a host before 0.133.0 wrote it (`asks.mark_seen`, gone
    since; this host writes its SEEN keys with the person's last word, `asks.handed`), added to the
    file as it stands: `asks.was_seen` reads it at once, and the next write of the file
    (`asks._write`) keeps it while its ask is open and drops it otherwise (RT-6.11 step 3)."""
    path = session_file.state_dir() / f"asks-{session_file.state_key(uid)}.env"
    try:
        text = path.read_text()
    except FileNotFoundError:
        text = ""
    path.write_text(f"{text}SEEN={key}\n")
