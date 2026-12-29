"""RT-6.63 step 4: the agent's own readable name while this process has not read it.

Its own attestation states it. Not read (a process just started, an outage that let it run out), a post that
@-names somebody may name this agent: it is not passed as one that names nobody. It waits at most
foreignrecord.WAIT_SEC and is judged as one that names the agent afterwards. An attestation that is read and
states no readable name means there is none: nothing waits for it. The verdicts foreigngate asks for here: the
post that may name the agent, and a bridge's copy.

The Mattermost bot name while no bridge's bot prefix is read (#1610): `@<any legal prefix><name>` may name the
agent. Such a post waits at most foreignrecord.WAIT_SEC for the prefix and is judged by it once it is read; past
the term it is held back as one that names the agent and wakes nobody (`by_tail`).
"""
from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

from . import a2a, foreignarrival, foreignentry, foreignrecord, foreignsweep, foreignterm, identity, unread
from .foreignrecord import AS_TODAY, Setting
from .natsbus import BOT_PREFIX_RE

if TYPE_CHECKING:
    from . import foreigngate as fg
    from .foreignentry import Held

log = logging.getLogger("choirbus.foreigngate")  # the gate's logger: its lines keep their name

_UNREAD: dict[str, foreignterm.Term] = {}  # agent -> how long its own attestation is not read, this process
_NO_PREFIX: dict[str, foreignterm.Term] = {}  # agent -> how long no bridge's bot prefix is read, this process
_HELD_BY_TAIL: dict[str, dict[str, float]] = {}  # agent -> its posts held by their tail past the term, and when
_PREFIX_READ = " prefix"  # Gate.once_in's key of the timer that waits for a prefix (no post id has a space)


def names_it(client: Any, me: str, message: str) -> bool:
    """The text names the agent by a name read now (a post classified before the names were read is judged so)."""
    return unread.names_me(message, me, me, identity.own_names(client)) or _prefixed(client, message)


def by_bot_name(client: Any, me: str, message: str) -> bool:
    """The text names the agent as the bridge's bot of it, without the bridge's record of that bot (#1610):
    `@<prefix><name>` by a prefix a bridge's signal named; with none named, by any legal prefix (`by_tail`)."""
    return _prefixed(client, message) or by_tail(client, me, message)


def _bases(client: Any) -> set[str]:
    """The agent's NATS name and the readable name its attestation states."""
    alias = getattr(client, "own_alias", None)
    return {identity.nats_name(client), str(alias()) if callable(alias) else ""} - {""}


def _prefixes(client: Any) -> frozenset[str]:
    got = getattr(client, "bot_prefixes", None)
    return frozenset(got()) if callable(got) else frozenset()


def _prefixed(client: Any, message: str) -> bool:
    forms = [prefix + name for prefix in _prefixes(client) for name in _bases(client)]
    return unread.names_me(message, "", "", forms)


def _ends_in_name(client: Any, message: str) -> bool:
    """A mention `@<prefix><name>` by any prefix a bridge may have (natsbus.BOT_PREFIX_RE, with or without a
    hyphen at its end), never the bare name. Only for holding a request back: it makes no mention."""
    names = _bases(client)
    if not names:
        return False
    tails = "|".join(map(re.escape, sorted(names, key=len, reverse=True)))
    handle = rf"(?<![\w-])@{BOT_PREFIX_RE.pattern}(?:{tails})(?![\w-])"
    return re.search(handle, a2a.visible(message), re.I) is not None


def _no_prefix(client: Any, me: str) -> bool:
    """No bridge's bot prefix is read; once one is, the term for it is forgotten."""
    if _prefixes(client):
        _NO_PREFIX.pop(me, None)
        return False
    return True


def prefix_waits(me: str) -> bool:
    """Within the term such a post waits for the prefix."""
    return _NO_PREFIX.setdefault(me, foreignterm.Term()).waited() < foreignrecord.WAIT_SEC


def by_tail(client: Any, me: str, message: str) -> bool:
    """With no bot prefix read, `@<any legal prefix><name>` counts as addressed for the hold-back alone: the post's
    kind stays, so it wakes nobody. Within the term it waits (`tail`). The one place that says what holds past the
    term: it stays addressed, so held back."""
    return _no_prefix(client, me) and _ends_in_name(client, message)


def may_name_it(client: Any, me: str, message: str) -> bool:
    """The text @-names somebody while the agent's own readable name is not read."""
    own = getattr(client, "own_attestation", None)
    if callable(own) and own() is not None:
        _UNREAD.pop(me, None)
        return False
    return "@" in message


def waits(me: str) -> bool:
    """Within the term such a post waits."""
    return _UNREAD.setdefault(me, foreignterm.Term()).waited() < foreignrecord.WAIT_SEC


def addressed(a: foreignarrival._Arrival) -> bool:
    """A mention, a DM or a reply in its own thread; a mention also by a name read since the post was classified.
    With no bot prefix known, a name's tail counts here alone (`by_tail`): the post's kind stays."""
    _no_prefix(a.client, a.me)  # read meanwhile: nothing waits for it any more
    if a.event.kind not in foreignarrival.ADDRESSED and names_it(a.client, a.me, a.event.post.message):
        a.event.kind = "mention"
    if a.event.kind in foreignarrival.ADDRESSED or a.mine:
        return True
    return by_tail(a.client, a.me, a.event.post.message)


def tail(a: foreignarrival._Arrival, v: foreignarrival._Verdict) -> foreignarrival._Verdict:
    """A post addressed by its tail alone while no bot prefix is read: what the setting lets through as today goes
    on; the rest waits for the prefix, a request ok too, which is then a mention that wakes or names nobody. Past
    the term it is judged as addressed, and one held then is judged again once a prefix is read (`_watch`)."""
    if v.got == AS_TODAY or a.event.kind in foreignarrival.ADDRESSED or a.mine:
        return v
    if not by_tail(a.client, a.me, a.event.post.message):
        return foreignarrival._Verdict(foreignarrival.LATER)  # the tail counted (`addressed`) and a prefix was read since: judged by it
    if prefix_waits(a.me):
        return foreignarrival._Verdict(foreignarrival.LATER)
    if v.got not in foreignarrival.SHOWN:
        _watch(a.gate, a.event.post.id)
    return v


def _watch(g: fg.Gate, post: str) -> None:
    """A post held by its tail past the term: judged again by the prefix once one is read, while it may still come
    through (foreignentry.HELD_SEC). The timer reads no store. At most foreignsweep.UNKEPT_MAX such posts per agent: past it
    the oldest is judged again no more and stays held, as the entry in the store says."""
    held = _HELD_BY_TAIL.setdefault(g.me, {})
    held.pop(post, None)  # noted again: the newest
    held[post] = time.time()
    while len(held) > foreignsweep.UNKEPT_MAX:
        del held[next(iter(held))]
    g.once_in(_PREFIX_READ, foreignsweep.RETRY_SEC, lambda: _prefix_read(g))


def watch_on(g: fg.Gate) -> None:
    """A session begins: the posts an earlier one of the agent watched (`_watch`) are its own now."""
    if _HELD_BY_TAIL.get(g.me):
        g.once_in(_PREFIX_READ, foreignsweep.RETRY_SEC, lambda: _prefix_read(g))


async def _prefix_read(g: fg.Gate) -> None:
    """`_watch`'s timer: nothing while no prefix is read; then each such post is judged again, once."""
    held, now = _HELD_BY_TAIL.get(g.me, {}), time.time()
    for post in [p for p, at in held.items() if now - at >= foreignentry.HELD_SEC]:
        del held[post]
    if not held:
        _HELD_BY_TAIL.pop(g.me, None)
    elif not _prefixes(g.client):
        g.once_in(_PREFIX_READ, foreignsweep.RETRY_SEC, lambda: _prefix_read(g))
    else:
        for post in _HELD_BY_TAIL.pop(g.me):
            await g.safely(post)  # as a new process judges a held entry again: freed, or held on


def kind_now(client: Any, me: str, kind: str, message: str) -> str:
    """The kind a kept post is handed over with: a mention where a name read since names the agent."""
    return "mention" if kind not in foreignarrival.ADDRESSED and names_it(client, me, message) else kind


def unsure(a: foreignarrival._Arrival, v: foreignarrival._Verdict) -> foreignarrival._Verdict:
    """A post that may name the agent by a name not read: what the setting lets through anyway goes on as today,
    the rest waits, and past the term is judged as one that names it."""
    if v.got == AS_TODAY:
        return v
    if v.got in foreignarrival.SHOWN:
        return foreignarrival._Verdict(foreignarrival.PASS, v.author)
    return foreignarrival._Verdict(foreignarrival.LATER) if waits(a.me) else v


def copy_of(a: foreignarrival._Arrival) -> str:
    from . import foreignview  # late: it reads this module

    return foreignview.mirrored(a.client, a.event.post)


async def copy_verdict(a: foreignarrival._Arrival) -> foreignarrival._Verdict:
    """A bridge's copy whose author the setting cannot map (foreignview.mirrored), its NATS post not kept: SKIP
    while a record is in force for one addressed to the agent; else as today. While the agent's readable name is
    not read, one that may name it waits, and past the term is skipped."""
    named = addressed(a)
    if not named and not may_name_it(a.client, a.me, a.event.post.message):
        return foreignarrival._Verdict(foreignarrival.PASS)
    setting = await foreignarrival.current()
    if _as_today(setting):
        return foreignarrival._Verdict(foreignarrival.PASS, setting=setting)
    if named:
        return foreignarrival._Verdict(foreignarrival.SKIP)
    if not await foreignarrival._in_scope(a):
        # the owner's own message, or no gate: without a read attestation no agent counts as the owner's
        return foreignarrival._Verdict(foreignarrival.PASS)
    return foreignarrival._Verdict(foreignarrival.LATER if waits(a.me) else foreignarrival.SKIP)


def _as_today(setting: Setting) -> bool:
    return setting.level == AS_TODAY and not setting.wait


def note_today(kept: Held | None, v: foreignarrival._Verdict) -> None:
    """A log line for a post that waited and goes on by today's rule."""
    if kept is None or v.setting is None:
        return
    if AS_TODAY in (v.got, v.setting.level):
        log.info("foreign request %s waited and goes on by today's rule: %s", kept.post, v.setting.why)
