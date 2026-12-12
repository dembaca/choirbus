"""Mattermost's JSON shapes as the bus's model (arc42 §5.1): a post, a file, a reaction, a channel,
a user as the bridge's people events and the history reads carry them, read into the `model`
types, and the bus's permalinks and links read into them (RT-6.15). Pure functions: no request,
no state. They were the first half of the Mattermost adapter (`client.py`), which went with the
bot in 0.118.0 (ADR-032); the port's one mapping of Mattermost's JSON is `NatsPort.with_links`."""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, NamedTuple

from . import a2a, links
from .model import Channel, ChannelUser, FileInfo, Me, Post, Reaction


def from_webhook(post: Mapping[str, Any]) -> bool:
    """Anyone with a hook's URL posts as the account that made the hook."""
    return str((post.get("props") or {}).get("from_webhook", "")) == "true"


def _int(value: object) -> int:
    if isinstance(value, int | float):
        return int(value)
    try:
        return int(str(value or 0))
    except ValueError:
        return 0


def post_of(raw: Mapping[str, Any]) -> Post:
    """The bus's Post from Mattermost's post JSON (arc42 §5.1): the adapter
    reads the keys and props here, nobody else."""
    props = raw.get("props")
    props = MappingProxyType(dict(props)) if isinstance(props, Mapping) else MappingProxyType({})
    meta = raw.get("metadata")
    reactions = meta.get("reactions") if isinstance(meta, Mapping) else None
    return Post(
        id=str(raw.get("id") or ""),
        channel_id=str(raw.get("channel_id") or ""),
        root_id=str(raw.get("root_id") or ""),
        user_id=str(raw.get("user_id") or ""),
        create_at=_int(raw.get("create_at")),
        edit_at=_int(raw.get("edit_at")),
        delete_at=_int(raw.get("delete_at")),
        message=str(raw.get("message") or ""),
        type=str(raw.get("type") or ""),
        reply_count=_int(raw.get("reply_count")),
        from_webhook=from_webhook(raw),
        kind=a2a.kind_of(raw),
        intent=a2a.intent_of(raw),
        to=a2a.ALL if a2a.to_all(raw) else "",
        pr=a2a.pr_of(raw),
        branch=a2a.branch_of(raw),
        crowned=a2a.crowned(raw),
        title=ask_title(raw) if a2a.kind_of(raw) == a2a.ASK else "",
        reactions=tuple(reaction_of(r) for r in reactions or () if isinstance(r, Mapping)),
        files=files_of(raw),
        props=props,
        raw=MappingProxyType(dict(raw)),
    )


def file_of(raw: Mapping[str, Any]) -> FileInfo:
    """The bus's FileInfo from Mattermost's file info JSON (RT-6.23)."""
    return FileInfo(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or ""),
        extension=str(raw.get("extension") or "").lower().lstrip("."),
        size=_int(raw.get("size")),
        mime_type=str(raw.get("mime_type") or ""),
        width=_int(raw.get("width")),
        height=_int(raw.get("height")),
        has_preview_image=bool(raw.get("has_preview_image")),
        post_id=str(raw.get("post_id") or ""),
        user_id=str(raw.get("user_id") or ""),
    )


def files_of(raw: Mapping[str, Any]) -> tuple[FileInfo, ...]:
    """A post's attachments (RT-6.23): metadata.files where Mattermost sends
    them, else bare ids from file_ids (a WebSocket post may come without)."""
    meta = raw.get("metadata")
    rows = meta.get("files") if isinstance(meta, Mapping) else None
    if isinstance(rows, list) and rows:
        return tuple(file_of(r) for r in rows if isinstance(r, Mapping))
    ids = raw.get("file_ids")
    return tuple(FileInfo(id=str(i)) for i in ids if i) if isinstance(ids, list) else ()


def reaction_of(raw: Mapping[str, Any]) -> Reaction:
    """The bus's Reaction from Mattermost's reaction JSON."""
    return Reaction(user_id=str(raw.get("user_id") or ""), post_id=str(raw.get("post_id") or ""),
                    emoji_name=str(raw.get("emoji_name") or ""), create_at=_int(raw.get("create_at")))


def me_of(raw: Mapping[str, Any]) -> Me:
    """The bus's Me from users/me."""
    return Me(id=str(raw.get("id") or ""), username=str(raw.get("username") or ""),
              raw=MappingProxyType(dict(raw)))


def channel_of(raw: Mapping[str, Any]) -> Channel:
    """The bus's Channel from Mattermost's channel JSON."""
    return Channel(id=str(raw.get("id") or ""), name=str(raw.get("name") or ""),
                   type=str(raw.get("type") or ""), raw=MappingProxyType(dict(raw)))


def _custom_status(user: Mapping[str, Any]) -> dict[str, Any]:
    """The custom status a user JSON carries in its props, {} without one."""
    props = user.get("props")
    raw = props.get("customStatus") if isinstance(props, Mapping) else None
    if not isinstance(raw, str) or not raw:
        return {}
    try:
        value = json.loads(raw)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def channel_user_of(raw: Mapping[str, Any]) -> ChannelUser:
    """The bus's ChannelUser from Mattermost's user JSON. Deleted unless
    delete_at is 0, as the roster has always read it."""
    return ChannelUser(id=str(raw.get("id") or ""), username=str(raw.get("username") or ""),
                       create_at=_int(raw.get("create_at")), deleted=raw.get("delete_at") != 0,
                       custom_status=MappingProxyType(_custom_status(raw)))


def with_links(post: Post, post_url: str) -> Post:
    """The post with the bus's permalinks as bare ids and odd links written
    out (RT-6.15), as the client's read calls give it.

    The post is read again from its JSON (the port makes a post from a bare Post and has its
    kind, title, reply count and files read that way), and what the port attached beside the
    JSON stays: its reactions (a history read's), its reply count (a NATS post's) and its
    files (a person's, from a thread read), each when the post has one, else the JSON's; the
    new reading cannot know what the port attached (#503).

    A reaction that comes back from the JSON carries Mattermost's own user id, as any
    Mattermost read gives it, never the bus's `hu:<anchor>` name of a person over NATS; the
    trusted humans of a session over NATS (plan B piece 4: the login service's attested
    anchors) are named by `hu:<anchor>`, so such a reaction is shown but is never read as a
    trusted human's (test_with_links_keeps_what_the_port_attached_beside_the_json)."""
    out = post_of(read_links(dict(post.raw), post_url))
    return dataclasses.replace(out, reactions=post.reactions or out.reactions, files=post.files or out.files,
                               reply_count=post.reply_count or out.reply_count)


def read_links(post: dict[str, Any], post_url: str) -> dict[str, Any]:
    """links.read_post on a post's JSON, its attachments' text included (RT-6.15)."""
    post = links.read_post(post, post_url)
    if isinstance(post.get("props"), Mapping):
        post["props"] = attachment_texts(post["props"], lambda s: links.read(s, post_url=post_url))
    return post


# RT-6.15 step 2: another agent's ask is read for its headline, at most
# ASK_READS requests per post; a definite answer is remembered for the
# process (the newest ASK_HEADS), an error that may pass is not.
ASK_READS = 5
ASK_HEADS = 500
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)
_AT = re.compile(r"@(?=[a-z0-9])", re.I)


def ask_title(post: Mapping[str, Any]) -> str:
    """An ask's question as its post holds it: the title of its card (since
    0.71.27), else the first bold text of an older one (`🙋 @<human> — **<need>**`),
    whitespace collapsed (RT-6.11 step 1)."""
    props = post.get("props")
    cards = props.get("attachments") if isinstance(props, Mapping) else None
    card = cards[0] if isinstance(cards, list) and cards else None
    if isinstance(card, Mapping) and isinstance(card.get("title"), str) and card["title"].strip():
        return " ".join(card["title"].split())
    bold = _BOLD.search(str(post.get("message") or ""))
    return " ".join(bold[1].split()) if bold else ""


def ask_headline(post: Mapping[str, Any]) -> str:
    """An ask post's headline, its question (ask_title); '' for a post that is
    no ask: props a2a kind `ask`, or `🙋 @` at the start after an optional 👑
    (RT-6.15 step 2). Its @ dropped (`@dembaca` → `dembaca`, `@channel` →
    `channel`): it comes from someone else's post and goes into ours after its
    mentions were checked (RT-6.11 step 1)."""
    props = post.get("props")
    note = props.get("a2a") if isinstance(props, Mapping) else None
    asked = (isinstance(note, Mapping) and note.get("kind") == a2a.ASK) \
        or a2a.head(str(post.get("message") or "")).ask_at
    return _AT.sub("", ask_title(post)).strip() if asked else ""


def attachment_texts(props: Mapping[str, Any], edit: Callable[[str], str]) -> dict[str, Any]:
    """props with `edit` applied to what a human reads in its message
    attachments: title (an ask's question, since 0.71.27), pretext, text and
    the fields' values (RT-6.15). Field titles and the fallback are the
    server's own plain text."""
    out = dict(props)
    cards = out.get("attachments")
    if not isinstance(cards, list):
        return out
    out["attachments"] = links.card_texts(cards, edit)
    return out


class Account(NamedTuple):
    """What the client keeps of an account: its name, whether it is a bot and
    whether it was deleted (`delete_at`). Kept apart: a deleted bot is still no
    human owner (`_native_owner`), but no live agent either (`agents`)."""
    username: str
    bot: bool
    deleted: bool


def _account_of(user: Mapping[str, Any]) -> Account:
    return Account(str(user.get("username") or ""), user.get("is_bot") is True,
                   bool(user.get("delete_at")))


def dm_partner(channel: Channel, me: str) -> str:
    """The other account of a DM (Mattermost names it `<id>__<id>`), '' for
    any other channel or a DM with oneself."""
    if channel.type != "D":
        return ""
    a, sep, b = channel.name.partition("__")
    return (b if a == me else a if b == me else "") if sep and a != b else ""
