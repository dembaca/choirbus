"""The judgement of a foreign post's sender by the person's setting, and what an answer to the host's ask does
(ADR-045 points 4 to 6, #1495). `foreigngate` acts on a verdict (RT-6.63).

The format is `foreignmark.py`'s, the record in force `foreignrecord.py`'s; their names stand here as well.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from .foreignmark import (  # noqa: F401 — the names of the format, here as well
    ANSWER_IDS, ANSWERS, FROM, MARK_MAX, MARK_PREFIX, MARK_SCOPE, MARK_V, RENEW_SEC, TEXT_MAX, ApproveError, Mark,
    MarkError, anchor, approve_here, mark_line, read_mark, shown_context, with_text, yes_here_offered)
from .foreignrecord import (  # noqa: F401
    APPROVED, AS_TODAY, KIND, MEMBERS, NOBODY, PRESENCE_KEY, Setting, current, info, offer, reset)

UNBOUND = "-"  # natsbus.UNBOUND: the sender of an account bound to nobody


AGENT, PERSON = FROM
# What a verdict says; the next step acts on it (ADR-045 points 3 and 4).
OUTSIDE = "outside"        # the setting does not apply: own agents, tasks, answers to the agent's own questions
REFUSE = "refuse"          # an account bound to nobody: never a request, never asked about
HOLD = "hold"              # held back, no ask
HOLD_ASK = "hold-ask"      # held back, the host asks its owner once
WAIT = "wait"              # held back, no ask, judged again: an owner that cannot be read now (RT-6.63 step 4)
REQUEST_OK = "request-ok"  # wakes the agent, marked `request_ok`: an answer, information only
VERDICTS = (AS_TODAY, OUTSIDE, REFUSE, HOLD, HOLD_ASK, REQUEST_OK)


@dataclass(frozen=True)
class Sender:
    """A foreign post's author as the host knows it, never from the post's text. `source` AGENT or PERSON; `anchor`
    a person's anchor as the bridge's subject names it (UNBOUND for an account bound to nobody), for an agent its
    attested owner's, "" when that cannot be read; in either spelling (`anchor` makes it one); `member`: an agent
    that announced itself in this home (`natsbus.is_member`), always False for a person until the bridge marks
    members; `fyi`: a kind such as ACK or RESULT; `refused_iat`: for a "No" kept for this person and home, the
    number of the record in force as it was given (at least the card's `iat`), 0 for none: only a record with a
    higher number that names them wins over it, numbers compared as `answered` does; `outside`: why the setting
    does not apply to the post, "" when it does (a followed or mandated task, an answer to the agent's own
    question, a post without a mention for the crown or a circle, a guest channel or the lobby): the caller's;
    `nos_lost`: for "No"s the host kept and lost, the number a record must be above (foreignhold.nos_lost), 0 for
    none: until such a record is in force, neither "approved here" nor "an agent of the home" releases, the post is
    asked about."""

    source: str
    anchor: str
    member: bool = False
    fyi: bool = False
    refused_iat: int = 0
    outside: str = ""
    nos_lost: int = 0  # foreignhold.nos_lost: since then the "No"s kept are lost, 0 where none were


@dataclass(frozen=True)
class Verdict:
    verdict: str
    why: str


@dataclass(frozen=True)
class _Case:
    setting: Setting
    sender: Sender
    owner: str
    public: bool
    owner_waits: bool = False


Rule = Callable[[_Case], "Verdict | None"]


def judge(setting: Setting, sender: Sender, owner: str, *, public: bool = False,
          owner_waits: bool = False) -> Verdict:
    """Which verdict `setting` gives a post of `sender` to an agent of `owner` (this host's owner's anchor, ""
    when it cannot be read), ADR-045 points 1 and 6: the first of RULES that speaks. `public`: the home is
    public, where "Home members" reads as "People I approve". `owner_waits`: the owner is not read because this
    agent's attestation or the owner's key list is not read now, while a record is known (not because it names
    another owner)."""
    if sender.anchor == UNBOUND:
        return Verdict(REFUSE, "an account bound to nobody")
    case = _Case(setting, replace(sender, anchor=anchor(sender.anchor)), anchor(owner), public, owner_waits)
    return next(v for rule in RULES if (v := rule(case)) is not None)


def _outside(c: _Case) -> Verdict | None:
    return Verdict(OUTSIDE, c.sender.outside) if c.sender.outside else None


def _no_owner(c: _Case) -> Verdict | None:
    """No owner read: held and judged again while the attestation or key list is not read and a record is known, else as
    today (an attestation that names another owner than the pinned one; no record)."""
    if c.owner:
        return None
    if c.owner_waits:
        return Verdict(WAIT, "this host's owner cannot be read now")
    return Verdict(AS_TODAY, "this host's owner cannot be read")


def _own(c: _Case) -> Verdict | None:
    return Verdict(OUTSIDE, "one of the owner's own agents") if c.sender.anchor == c.owner else None


def _waiting(c: _Case) -> Verdict | None:
    return Verdict(HOLD, c.setting.why) if c.setting.wait else None


def _today(c: _Case) -> Verdict | None:
    return Verdict(AS_TODAY, c.setting.why or "no setting") if c.setting.level == AS_TODAY else None


def _unknown_author(c: _Case) -> Verdict | None:
    """An agent whose owner cannot be read while a record applies: held and judged again until it can be read
    (its entry lapses after HELD_SEC), never as today: one of the owner's own agents is delayed, never let through
    as a stranger nor lost before then."""
    return None if c.sender.anchor else Verdict(WAIT, "the agent's owner cannot be read now")


def _nobody(c: _Case) -> Verdict | None:
    return Verdict(HOLD, "Nobody") if c.setting.level == NOBODY else None


def _approved(c: _Case) -> Verdict | None:
    """Approved here, and by a record newer than a "No" kept for them."""
    named = c.sender.anchor in {anchor(p) for p in c.setting.people}
    return Verdict(REQUEST_OK, "approved here") if named and _after_no(c) and _nos_known(c) else None


def _after_no(c: _Case) -> bool:
    """No "No" is kept, or the record in force is newer than the one in force when it was given."""
    return not c.sender.refused_iat or c.setting.iat > c.sender.refused_iat


def _nos_known(c: _Case) -> bool:
    """No "No" the host kept is lost, or the record in force was signed after they were."""
    return not c.sender.nos_lost or c.setting.iat > c.sender.nos_lost


def _refused(c: _Case) -> Verdict | None:
    return Verdict(HOLD, "a No is kept for this person and home") if c.sender.refused_iat else None


def _member(c: _Case) -> Verdict | None:
    """At "Home members", outside a public home, an agent of the home."""
    members = c.setting.level == MEMBERS and not c.public and _nos_known(c)
    return Verdict(REQUEST_OK, "an agent of the home") if members and _agent_here(c.sender) else None


def _agent_here(s: Sender) -> bool:
    return s.source == AGENT and s.member


def _fyi(c: _Case) -> Verdict | None:
    return Verdict(HOLD, "an fyi kind of someone not approved raises no ask") if c.sender.fyi else None


def _ask(_c: _Case) -> Verdict:
    return Verdict(HOLD_ASK, "not approved here")


RULES: tuple[Rule, ...] = (_outside, _no_owner, _own, _waiting, _today, _unknown_author, _nobody, _approved,
                           _refused, _member, _fyi, _ask)


def answered(index: int, m: Mark, in_force: Setting, requester: str) -> str:
    """What an answer to the ask with mark `m` does, by its position (ANSWER_IDS) and the record in force at the
    host when it came: "no", "once", "yes_here", or "" (releases nothing). "Yes, and here" counts as such only
    with a record whose number is above the card's `iat` (by number, not by the clock) that names `requester`
    (the person, or the agent's attested owner; any spelling) in the card's home; a newer record without them
    releases nothing; without a newer record, from an older console or Mattermost, it counts as "Once"."""
    if index not in (1, 2):
        return _yes_here(m, in_force, requester) if index == 0 else ""
    return ANSWER_IDS[index]


def _yes_here(m: Mark, in_force: Setting, requester: str) -> str:
    if in_force.iat <= m.iat or in_force.home != m.home:
        return "once"
    return "yes_here" if anchor(requester) in {anchor(p) for p in in_force.people} else ""

