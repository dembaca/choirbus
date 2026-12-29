"""A post as it arrives (RT-6.63 step 2): who wrote it, whether the setting may judge it, and the words of a verdict."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import a2a, foreignask, foreignrecord, foreignrequests as fr, gate
from .foreignask import PERSON
from .foreignrecord import AS_TODAY, Setting
from .natsbus import is_nats_user

if TYPE_CHECKING:
    from .foreigngate import Gate

log = logging.getLogger("choirbus.foreigngate")  # the gate's logger: its lines keep their name
current = foreignrecord.current  # the setting in force; the tests set their own
PASS, DECIDED, LATER = "", "decided", "later"  # what `arrive` says
TOLD = "told"  # held, its ask not answered, and the agent told already: like SKIP, but its position waits (RT-6.65)
OLD = "old"  # the text before an edit that had its turn: the post is the edit's
SKIP = "skip"  # a bridge's copy of a NATS post kept or held: never delivered (no second delivery, no text)
ADDRESSED = ("mention", "dm")


@dataclass(frozen=True)
class _Author:
    source: str  # fr.AGENT or fr.PERSON
    who: str     # an agent's name, a person's anchor as the subject named it
    anchor: str  # the anchor the setting judges, "" when it cannot be read


def author_of(client: Any, post: Any) -> _Author | None:
    """The author as the host knows it, never from the text; None for one this setting never judges (a Mattermost
    account, a webhook)."""
    uid = str(post.user_id or "")
    if post.from_webhook or not uid:
        return None
    if uid.startswith(PERSON):
        who = uid[len(PERSON):]
        return _Author(fr.PERSON, who, who)
    if is_nats_user(uid):
        owner_of = getattr(client, "owner_of", None)
        return _Author(fr.AGENT, uid, str(owner_of(uid) or "") if callable(owner_of) else "")
    return None


def _system_here(event: Any, me: str) -> bool:
    """A system reply (the prop) in the home, to an agent."""
    if not a2a.system(event.post):
        return False
    return not any((event.guest, event.lobby, not me, event.kind == "reaction"))


async def _stranger(client: Any, post: Any) -> bool:
    """By someone of another circle, the gate on; in doubt (a record is in force) yes."""
    try:
        return await gate.active(client) and (await foreignask.strangers(client, [post]))[0]
    except Exception as exc:  # noqa: BLE001 — a record is in force: in doubt hidden
        log.info("foreign requests: a system reply's author not read: %s", type(exc).__name__)
        return True


def _undecided(v: Any) -> bool:
    """Judged again later: a follow not settled, a hold while the carrier is not read, or a setting in doubt, which
    frees nothing (`_frees`): the ask or slot of an earlier process is looked at once it can be read again."""
    if v.got == LATER:
        return True
    return v.setting is not None and (_waits(v.got, v.setting) or (v.got == PASS and not v.setting.sure))


async def _no_record() -> bool:
    """Whether no record is in force (today's rule); in doubt (it cannot be read), one is."""
    try:
        setting = await current()
    except Exception:  # noqa: BLE001 — in doubt: held
        return False
    return setting.level == AS_TODAY and not setting.wait


def judged_here(event: Any, me: str) -> bool:
    """A post the setting may judge: in the home (no guest channel, no lobby), not a system reply."""
    return not any((event.guest, event.lobby, not me, event.kind == "reaction", a2a.system(event.post)))


@dataclass(frozen=True)
class _Arrival:
    gate: Gate
    event: Any
    mine: bool  # a reply in the agent's own thread
    channel_type: str | None

    @property
    def client(self) -> Any:
        return self.gate.client

    @property
    def me(self) -> str:
        return self.gate.me


def _passes(v: _Verdict) -> bool:
    return v.got in (PASS, AS_TODAY, fr.OUTSIDE, fr.REQUEST_OK)


def _frees(v: _Verdict) -> bool:
    """A verdict sure enough to free a held post (RT-6.63 step 7): a request ok now, outside the setting, or
    today's rule by a setting that is sure (no record, or one that lapsed); never in doubt."""
    if v.got in (fr.REQUEST_OK, fr.OUTSIDE):
        return True
    if v.got == PASS and v.setting is None:
        return v.author is not None  # not addressed to the agent (`verdict`)
    return v.got == PASS and v.setting is not None and v.setting.sure


@dataclass(frozen=True)
class _Verdict:
    got: str  # PASS, LATER or a verdict of foreignrequests.judge
    author: _Author | None = None
    setting: Setting | None = None


async def _in_scope(a: _Arrival) -> bool:
    """The gate on, and by someone of another circle; the caller saw that it is addressed to the agent, or may be.
    Not whether the host pins: `current` says as today where no record counts, and an unsigned one counts on a host
    without a pin (RT-6.64)."""
    return await gate.active(a.client) and (await foreignask.strangers(a.client, [a.event.post]))[0]


# --- the judgement the inbox and the read paths share (foreignview) -----------------------------------------------

SHOWN = (AS_TODAY, fr.OUTSIDE, fr.REQUEST_OK)  # the verdicts whose post the agent reads as it is


async def in_force() -> Setting:
    """The setting in force now (foreignrecord.current), for the read paths."""
    return await current()


def _waits(got: str, setting: Setting) -> bool:
    """Judged again later: a follow not settled, or a hold while the carrier is not read."""
    return got == LATER or (setting.wait and got == fr.HOLD)
