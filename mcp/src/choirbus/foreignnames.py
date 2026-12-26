"""RT-6.63 step 4: the agent's own readable name while this process has not read it.

Its own attestation states it. Not read (a process just started, an outage that let it run out), a post that
@-names somebody may name this agent: it is not passed as one that names nobody. It waits at most
foreignrecord.WAIT_SEC and is judged as one that names the agent afterwards. An attestation that is read and
states no readable name means there is none: nothing waits for it. The verdicts foreigngate asks for here: the
post that may name the agent, and a bridge's copy.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from . import a2a, foreigngate as fg, foreignrecord, foreignterm, identity, unread
from .foreignrecord import AS_TODAY, Setting

if TYPE_CHECKING:
    from .foreignhold import Held

_UNREAD: dict[str, foreignterm.Term] = {}  # agent -> how long its own attestation is not read, this process


def names_it(client: Any, me: str, message: str) -> bool:
    """The text names the agent by a name read now (a post classified before the names were read is judged so)."""
    return unread.names_me(message, me, me, identity.own_names(client)) or _prefixed(client, message)


def by_bot_name(client: Any, message: str) -> bool:
    """The text names the agent as the bridge's bot of it, without the bridge's record of that bot (#1610):
    `@<prefix><name>` by a prefix a bridge's signal named; with none named, any mention that ends in `-<name>`."""
    return _prefixed(client, message) or _ends_in_name(client, message)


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
    """Only for holding a request back: it makes no mention, so it wakes nobody."""
    names = _bases(client)
    if not names or _prefixes(client):
        return False
    tails = "|".join(map(re.escape, sorted(names)))
    return re.search(rf"(?<![\w-])@[\w.-]*-(?:{tails})(?![\w-])", a2a.visible(message), re.I) is not None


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


def addressed(a: fg._Arrival) -> bool:
    """A mention, a DM or a reply in its own thread; a mention also by a name read since the post was classified.
    With no bot prefix known, a name's tail counts here alone (_ends_in_name): the post's kind stays."""
    if a.event.kind not in fg.ADDRESSED and names_it(a.client, a.me, a.event.post.message):
        a.event.kind = "mention"
    if a.event.kind in fg.ADDRESSED or a.mine:
        return True
    return _ends_in_name(a.client, a.event.post.message)


def unsure(a: fg._Arrival, v: fg._Verdict) -> fg._Verdict:
    """A post that may name the agent by a name not read: what the setting lets through anyway goes on as today,
    the rest waits, and past the term is judged as one that names it."""
    if v.got == AS_TODAY:
        return v
    if v.got in fg.SHOWN:
        return fg._Verdict(fg.PASS, v.author)
    return fg._Verdict(fg.LATER) if waits(a.me) else v


def copy_of(a: fg._Arrival) -> str:
    from . import foreignview  # late: it reads this module

    return foreignview.mirrored(a.client, a.event.post)


async def copy_verdict(a: fg._Arrival) -> fg._Verdict:
    """A bridge's copy whose author the setting cannot map (foreignview.mirrored), its NATS post not kept: SKIP
    while a record is in force for one addressed to the agent; else as today. While the agent's readable name is
    not read, one that may name it waits, and past the term is skipped."""
    named = addressed(a)
    if not named and not may_name_it(a.client, a.me, a.event.post.message):
        return fg._Verdict(fg.PASS)
    setting = await fg.current()
    if _as_today(setting):
        return fg._Verdict(fg.PASS, setting=setting)
    if named:
        return fg._Verdict(fg.SKIP)
    if not await fg._in_scope(a):
        # the owner's own message, or no gate: without a read attestation no agent counts as the owner's
        return fg._Verdict(fg.PASS)
    return fg._Verdict(fg.LATER if waits(a.me) else fg.SKIP)


def _as_today(setting: Setting) -> bool:
    return setting.level == AS_TODAY and not setting.wait


def note_today(kept: Held | None, v: fg._Verdict) -> None:
    """A log line for a post that waited and goes on by today's rule."""
    if kept is None or v.setting is None:
        return
    if AS_TODAY in (v.got, v.setting.level):
        fg.log.info("foreign request %s waited and goes on by today's rule: %s", kept.post, v.setting.why)
