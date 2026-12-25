"""The server's ask for a held foreign request, from its fixed template (ADR-045 point 4, RT-6.63 step 6), and
the server's fixed system replies to the requester: never the request's text, which stands only in the mark on the
ask's full card; and who gets the ask."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Any

from . import approvallevel, foreignrequests as fr, gate, ownerkeys, trust
from .foreignhold import Held
from .foreignmark import ANSWERS, Mark, anchor, mark_line, with_text
from .foreignrecord import Setting
from .ids import dm_seq
from .model import Post

PERSON = "hu:"  # nats_port.PERSON: the author id of a person over NATS
ASKED_TEXT = "This agent asked its person about this request."
WRITE_AGAIN_TEXT = "This agent could not read your request again after a restart: please write it again."
ONCE_TEXT = "Released once."  # after "Yes, and here" that counted as "Once" (Mattermost, no newer record)
ONCE_MANAGE_TEXT = "Released once. To approve this person for good: Manage {url}"
NO_SESSION_TEXT = "An answer given while no session runs may be lost; the agent then asks anew."


def showable(held: Held, post: Post, watched: Collection[str]) -> Post | None:
    """The held post where the ask's full card, which others of the home can read, may carry its text: one in a
    channel the agent watches (`homes.watched_channel_ids`: never a DM or a group). None for a DM, whatever lane it
    came by, and wherever the channel is not known to be such a one."""
    if held.kind == "dm" or dm_seq(held.post) is not None:
        return None
    return post if post.channel_id in watched else None


def ask_texts(held: Held, setting: Setting, shown: Post | None = None, name: str = "") -> tuple[str, str]:
    """The ask's need and context from the fixed template: who asks and the held post, never its text (ADR-045
    point 4, also as a link's label); the context's last line the mark (foreignmark.mark_line), which alone carries
    the text of `shown` (`showable`), for the console. A person by `name` (as the host's records show them) with
    their id, "Name (id)": only the id is checked."""
    who = f"the agent {held.who} of {held.anchor or 'an unknown owner'}" if held.source == fr.AGENT else \
        _named(held.who, name)
    need = f"May I answer a request from {who}?"
    iat = setting.iat if setting.record else 0
    mark = Mark(held.source, requester(held), held.home, held.post, iat, setting.record)
    if shown is not None:
        mark = with_text(mark, shown.message or "", len(shown.files))
    # the post's id as code: the bridge links a bare id with the start of its text (postlinks), never one in code
    context = (f"Held back: post `{held.post}` in {held.home}. I do not see its text before your answer.\n"
               f"{ANSWERS[0]}: this post and later ones of theirs here. {ANSWERS[1]}: this post only. "
               f"{ANSWERS[2]}: none, for 30 days.\n{NO_SESSION_TEXT}\n{mark_line(mark)}")
    return need, context


def _named(who: str, name: str) -> str:
    name = " ".join(name.split())
    return f"{name} ({who})" if name and name.lower() != who.lower() else who


def requester(held: Held) -> str:
    return held.who if held.source == fr.AGENT else held.anchor


def owner(client: Any) -> tuple[str, str]:
    """(anchor, username) of the ask's recipient, the only person whose answer counts (ADR-045 point 4): on a host
    that pins, the pinned owner where this agent's attestation names them; on a host without pins, the owner the
    attestation names. ("", "") where it cannot be read: then no ask goes out and nobody answers."""
    state = trust.load()
    att = _attestation(client)
    attested, name = anchor(getattr(att, "owner_anchor", "")), str(getattr(att, "owner_name", ""))
    if not state.pinned:
        return (attested, name) if attested and name else ("", "")
    pinned = anchor(approvallevel._owner(state))
    return (pinned, name) if pinned and attested == pinned else ("", "")


def judged_owner(client: Any, setting: Setting) -> str:
    """The anchor whose agents and setting a judgement goes by: `owner`'s; under an unsigned setting (RT-6.64) the
    attested one also while the host's pins are closed (every passkey removed, the key list not read yet), so that
    the setting holds there. No ask goes out then and no answer counts: `owner` alone says who may."""
    return owner(client)[0] or (_attested(client) if setting.unsigned else "")


def owner_unread(client: Any) -> bool:
    """This agent's attestation, the owner it names or that owner's key list is not read now (not: it names another
    owner than the pinned one, or none of the listed keys counts)."""
    return not _attested(client) or trust.load().unread


def _attested(client: Any) -> str:
    return anchor(getattr(_attestation(client), "owner_anchor", "") or "")


async def gate_on(client: Any) -> bool:
    """The gate is on (RT-6.16), also while the attestation or the owner's key list is not read: nobody is trusted
    then, which on a host that names no trusted humans itself reads as a gate that is off."""
    return trust.load().unread or await gate.active(client)


async def strangers(client: Any, posts: Sequence[Post]) -> list[bool]:
    """Per post, whether someone of another circle wrote it: whom the setting judges, for the push and every read
    path alike. While the attestation or the owner's key list is not read nobody is trusted, so nobody is known to be
    of this circle but the owner, whose own messages go on as today."""
    if trust.load().unread:
        me = anchor(ownerkeys.own_login())
        return [not _by_person(p, me) for p in posts]
    return [c in (gate.OTHER, gate.FOREIGN) for c in await gate.author_classes(client, posts)]


def _by_person(post: Post, who: str) -> bool:
    """A person's own post, by the anchor the bridge publishes it under (never an agent's, by its owner's); nobody's
    for an empty `who`. It says who wrote it and no more: that they count for anything, their keys say."""
    uid = str(post.user_id or "")
    if post.from_webhook or not uid.startswith(PERSON):
        return False
    return bool(who) and anchor(uid.removeprefix(PERSON)) == who


def _attestation(client: Any) -> Any:
    """This agent's own attestation by the login service, None without one."""
    own = getattr(client, "own_attestation", None)
    return own() if callable(own) else None


def public(client: Any) -> bool:
    """Whether this agent's home is public by its own attestation's `home_public`; missing or broken: public, so
    "Home members" reads as "People I approve" (RT-6.63 step 4)."""
    return getattr(_attestation(client), "home_public", True) is not False
