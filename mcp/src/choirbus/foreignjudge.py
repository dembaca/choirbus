"""What the person's setting says of a post (RT-6.63 steps 2 to 5), for the inbox and the read paths alike."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from . import (a2a, foreignarrival, foreignask, foreignentry, foreignhold, foreignnames, foreignrecord, foreignrequests as fr,
               foreignterm, gate)
from .foreignarrival import LATER, PASS, _Arrival, _Author, _Verdict
from .foreignask import PERSON, judged_owner, public
from .foreignmark import anchor
from .foreignrecord import AS_TODAY, Setting
from .port import ChatPort

log = logging.getLogger("choirbus.foreigngate")  # the gate's logger: its lines keep their name


async def verdict(a: _Arrival) -> _Verdict:
    """What the setting says of the post now, nothing done yet."""
    author = foreignarrival.author_of(a.client, a.event.post)
    if author is None:
        return _Verdict(PASS)
    unsure = False
    if not foreignnames.addressed(a):
        if not foreignnames.may_name_it(a.client, a.me, a.event.post.message):
            return _Verdict(PASS, author)  # not addressed (its thread read now): sure, it frees a held reply
        unsure = True
    if not await foreignarrival._in_scope(a):
        return _Verdict(PASS)
    setting = await foreignarrival.current()
    if setting.level == AS_TODAY and not setting.wait:
        return _Verdict(PASS, author, setting)  # without a record, and in doubt: today's rule, with no wait
    item = Item(a.event.post, author, dm=a.event.kind == "dm")
    got = (await verdicts(judging(a.client, a.me, setting), [item]))[item.post.id]
    log.info("foreign requests: post %s judged %s", a.event.post.id, got)
    if unsure:
        return foreignnames.unsure(a, _Verdict(got, author, setting))
    return foreignnames.tail(a, _Verdict(got, author, setting))


_READ = object()  # answers_own_question: read the thread's facts (gate.thread_facts)


@dataclass(frozen=True)
class Item:
    """A post the setting judges: in scope (addressed to the agent, by someone of another circle, in the home), no
    kept entry. `facts`: the thread's facts the read already has (foreignview), None for none known; _READ: read
    them."""

    post: Any
    author: _Author
    dm: bool
    facts: Any = _READ


@dataclass
class Judging:
    """One judging pass: the setting in force, this host's owner, whether the home is public, and per author what
    the setting reads of them (`_senders`), so a page of posts costs one look-up per author."""

    client: Any
    me: str
    setting: Setting
    owner: str
    public: bool
    owner_waits: bool = False
    nos_lost: int = 0  # foreignhold.nos_lost, read once per judgement
    _senders: dict[tuple[str, str, str], tuple[bool, int]] = field(default_factory=dict)

    def sender(self, author: _Author, post: Any, outside: str) -> fr.Sender:
        key = (author.source, author.who, author.anchor)
        if key not in self._senders:
            self._senders[key] = (_member(self.client, self.setting.home, author),
                                  foreignhold.refused_iat(anchor(author.anchor), self.setting.home))
        member, refused = self._senders[key]
        who = author.anchor or ("" if author.source == fr.AGENT else author.who)
        return fr.Sender(author.source, who, member=member, fyi=post.intent == a2a.FYI, refused_iat=refused,
                         outside=outside, nos_lost=self.nos_lost)


def judging(client: Any, me: str, setting: Setting) -> Judging:
    return Judging(client, me, setting, judged_owner(client, setting), public(client), _owner_waits(client, me, setting),
                   foreignhold.nos_lost())


_OWNER_UNREAD: dict[str, foreignterm.Term] = {}  # agent -> how long its own owner is not read, this process


def _owner_waits(client: Any, me: str, setting: Setting) -> bool:
    """This agent's own owner is not read while a record is known: its posts wait (no ask) and are judged again
    once the attestation and the owner's key list are read, for at most foreignrecord.WAIT_SEC, under "Nobody"
    without end (RT-6.63 step 4)."""
    if not foreignask.owner_unread(client) or (setting.level == foreignrecord.AS_TODAY and not setting.wait):
        _OWNER_UNREAD.pop(me, None)
        return False
    waited = _OWNER_UNREAD.setdefault(me, foreignterm.Term()).waited()
    return setting.level == foreignrecord.NOBODY or waited < foreignrecord.WAIT_SEC


async def verdicts(j: Judging, items: list[Item]) -> dict[str, str]:
    """Post id -> verdict for each item, the inbox's and the read paths' alike (RT-6.63 steps 2 to 5): tasks first
    (a followed or mandated post of an agent; LATER for a follow not settled), then an answer to the agent's own
    question, then the setting; a hold while the carrier is not read is LATER."""
    tasks = await tasks_of(j.client, [i.post for i in items if i.author.source == fr.AGENT])
    out: dict[str, str] = {}
    for i in items:
        outside = tasks.get(i.post.id) or await _answer_why(j, i)
        out[i.post.id] = LATER if outside == LATER else _verdict(j, i, outside)
    return out


def _verdict(j: Judging, i: Item, outside: str) -> str:
    got = fr.judge(j.setting, j.sender(i.author, i.post, outside), j.owner, public=j.public,
                   owner_waits=j.owner_waits).verdict
    return LATER if (j.setting.wait and got == fr.HOLD) or got == fr.WAIT else got


async def _answer_why(j: Judging, i: Item) -> str:
    if await answers_own_question(j.client, j.me, i):
        return "an answer to the agent's own question"
    return ""


async def tasks_of(client: ChatPort, posts: list[Any]) -> dict[str, str]:
    """Post id -> why it is a task (the home's mandate, a followed crown), LATER for one whose follow is not
    settled or that the home's mandate covers once the home's pattern is read (a mandate counts only then,
    RT-6.62 step 6); one batch for all `posts` (agents' posts)."""
    if not posts:
        return {}
    from . import follow, mandate  # late: they import the crown's view

    unread = await mandate.unread_pattern(client, posts)  # first: before the mandate's own judgement
    out = dict.fromkeys(await mandate.judge(client, posts), "a task by the home's mandate")
    rest = [p for p in posts if p.id not in out]
    unsure: dict[str, dict[str, str]] = {}
    out.update(dict.fromkeys(await follow.judge(client, rest, unsure=unsure) if rest else {},
                             "a task of a followed crown"))
    out.update({p.id: LATER for p in rest if p.id not in out and "follow_pending" in unsure.get(p.id, {})})
    out.update({pid: LATER for pid in unread if pid not in out})
    return out


async def answers_own_question(client: ChatPort, me: str, i: Item) -> bool:
    """ADR-045 point 6: a DM from the one the agent's own last DM went to, within HELD_SEC of it; or a reply in a
    thread the agent started that named its author, within HELD_SEC of the agent's own last post there. The
    thread's facts: the item's, where the caller has them (None: unknown, no answer)."""
    post, facts = i.post, i.facts
    if i.dm:
        return foreignhold.dm_answered(me, post.user_id, post.create_at / 1000)
    if not post.root_id:
        return False
    if facts is _READ:
        facts = await gate.thread_facts(client, post.root_id, (me,))
    if facts is None or facts.author != me:
        return False
    if post.create_at - facts.last.get(me, 0) > foreignentry.HELD_SEC * 1000:
        return False
    if post.user_id.startswith(PERSON):
        # a person by the root's person mentions alone, by the id (`hu:<anchor>`), never by a name shown: `hu:alice`
        # is never the agent `alice` the root named, so no person's reply passes a "Nobody" or a kept "No" so
        return post.user_id[len(PERSON):].lower() in {n.lower() for n in facts.people}
    names = {n.lower() for n in facts.named}
    who = (await gate.author_name(client, post)).lower().lstrip("@")
    return bool(names & {who, post.user_id.lower()})


def _member(client: Any, home: str, author: _Author) -> bool:
    """An agent that announced itself in the home (natsbus.is_member); a person never, until the bridge says."""
    announced = getattr(client, "announced", None)
    return author.source == fr.AGENT and callable(announced) and bool(announced(home, author.who))
