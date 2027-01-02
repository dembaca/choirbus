"""The fleet, read from the PRESENCE stream's deliveries (RT-6.37/6.38).

The reader mirrors ``natsbus.NatsBus._on_presence_msg`` — the subject
shapes, the ordering by the server's clock, the consumer-made-anew reset,
the freshness by the server's timestamps — minus everything an agent's
bus does (echoes, claims, publication). Everything pure here: the live
connection (``nats_read``) feeds it subjects, bodies and ack metadata.

What a NATS home carries today is less than a Mattermost card: presence
knows ``online``/``away`` and the agent's bot (its id and, since the
presence states it, its username: the name people and coordinator("who")
know the agent by), the crown claims and the memberships, the attestation
names the owner and the trusted humans. The presence also states the
HELLO card's harness, model, task, branch and the number of the agent's
open asks, and the time of its last post in its home (RT-6.37,
``natsbus.decode_presence_card``, bounded there; the time also by
``last_post_at``); self-stated like the name, they are shown as text and
decide nothing. An
older MCP server states none of them, and everything else on the card is
unknown too: never guessed as empty string, zero or "other", the app
shows ``n/a``.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Collection, Iterable, NamedTuple

from choirbus import askhint, askrefused, ids, natsbus, roles, release, usage
from choirbus.natsbus import (
    CHANNEL_RE, Attestation, agent_ok, decode_attestation,
    AskRecord, PresenceCard, card_block, card_text, decode_ask_record, decode_claim,
    crown_despite_adhoc, decode_presence, home_pattern,
    decode_presence_bot, decode_presence_card, decode_presence_name,
    owner_of_token, owner_token,
    parse_ack,
)

from . import answers, foreign, notices, remarks, roles_view

log = logging.getLogger(__name__)
# An ask older than this is shown as expired: a hint, a yes approves nothing then (RT-6.11);
# whether it does stays the asking server's check.
ASK_EXPIRED_SEC = 24 * 3600
# The last post's time the presence states (RT-6.37 step 6) is the agent's word and its
# clock: a time this far past the presence that states it is dropped (n/a), a nearer one
# is shown as that presence's time (a post cannot follow what states it).
LAST_POST_SKEW_SEC = 300
# The login service's theft notices (RT-6.34, the ADR-015 addition of 2026-11-29): each open
# record of the operator's own anchor, from the notices bucket, until its owner says "Seen"
# (the record comes back confirmed) or its exp (a copied one 30 days, a moved one a day).
NOTICE_MAX = 64  # records kept, the newest (the login service keeps 64 per owner)
# The card's state word for each state word a presence states (natsbus.CARD_STATES, since
# 0.105.0). `bus` is its own word, shown as "on the bus": a server that renews its presence
# while its session is in no turn, also one that never ran a turn (an OpenCode background
# service keeps such servers alive after its window closed). The agent's own claim, for
# display only (ADR-015 point 5).
SHOWN_STATE = {"working": "working", "bus": "bus", "listening": "listening", "idle": "idle"}


# The graph's person ids (#353): a keyed hash of the anchor token, the key made at the
# process's start and never stored or sent, so `/v1/graph` hands out no anchor (an
# owner's username) while one person keeps one id across answers.
_PERSON_KEY = secrets.token_bytes(32)


def person_id(token: str) -> str:
    """The opaque node id of the person behind an anchor token (`/v1/graph`, #353)."""
    return "person:" + hmac.new(_PERSON_KEY, token.encode(), hashlib.sha256).hexdigest()[:20]


def _announced(stated: natsbus.PresenceCard, crown: bool, home: str) -> dict[str, Any]:
    """The card's facts of the announce and the claims (#352): `role` coordinator for the home's
    crown holder by the claims (RT-6.38), else member; `capabilities` the last announce's names
    as its presence states them, the agent's own word like `task`; `helloPostId` its HELLO post
    in the home, a pointer for the drawer whose thread GET /v1/threads does not read yet (#796),
    and only when its channel is the agent's `home`, so a later thread view shows no other home's
    thread under this agent."""
    m = ids.NATS_POST.fullmatch(stated.hello or "")
    return {
        "role": "coordinator" if crown else "member",
        "capabilities": [c.strip() for c in (stated.capabilities or "").split(",") if c.strip()],
        "helloPostId": stated.hello if m and m["channel"] == home.removeprefix("~") else "",
    }


def last_post_at(stated: int | None, presence_at: float) -> int | None:
    """The card's ``lastPostAt`` in ms: the stated epoch seconds (bounded by
    ``natsbus.clean_card``), at most the presence's server time; None when not
    stated (an older MCP server, no post yet) or beyond the skew."""
    if stated is None or stated > presence_at + LAST_POST_SKEW_SEC:
        return None
    return int(min(float(stated), presence_at) * 1000)


def _untaken_since(stated: natsbus.PresenceCard, state: str, presence_at: float) -> int | None:
    """Since when the push waits of an agent shown as `silent`, ms, bounded as `lastPostAt`; None
    for every other state."""
    return last_post_at(stated.untaken, presence_at) if state == "silent" else None


def _pull_request(stated: natsbus.PresenceCard) -> dict[str, Any] | None:
    """The pull request the presence names (#201): its number, and the one link built here from
    the GitHub repository it states (both checked by ``natsbus.clean_card``), None without one."""
    if stated.pr is None:
        return None
    url = f"https://github.com/{stated.pr_repo}/pull/{stated.pr}" if stated.pr_repo else None
    return {"number": stated.pr, "url": url}


def _light_marks(stated: natsbus.PresenceCard, mine: bool) -> dict[str, Any]:
    """What the agent's light on the page goes by (#1644, RT-6.43 step 16): whether the agent is
    the operator's own or trusts them, and for such an agent the presence's ``last_post`` as
    stated. ``lastPostAt`` is no mark: while the stated time is ahead of the server's clock, its
    bound moves with every presence, without a post."""
    return {"ownOrTrusted": mine, "postMark": stated.last_post if mine else None}


def _posts(stated: natsbus.PresenceCard, mine: bool, state: str) -> dict[str, Any]:
    """The agent's posts of the last 24 hours and the last hour's curve (#1644, RT-6.43 step 17), for an own
    or trusted agent that is on the bus: an offline one's number would only grow older."""
    if not mine or state == "offline" or stated.posts is None:
        return {"posts24h": None, "postCurve": None}
    # posts without a curve: none in the last hour (RT-6.37 step 6)
    return {"posts24h": stated.posts, "postCurve": [int(digit, 36) for digit in stated.post_curve or "0" * 12]}


def _limits_text(stated: dict[str, Any]) -> str | None:
    """The 5-hour window and the cost as one line for the card (#473, ADR-015 point 8):
    ``5h 40%`` and ``$3.41`` from the usage the agent's presence states, `` · `` between
    them, None when it states neither (unknown, never 0). Self-stated by the agent, shown
    as text only."""
    parts: list[str] = []
    five = stated.get("limit_5h")
    if isinstance(five, dict) and isinstance(five.get("used"), (int, float)):
        parts.append(f"5h {int(five['used'])}%")
    cost = stated.get("cost_usd")
    if isinstance(cost, (int, float)) and cost > 0:
        parts.append(f"${cost:.2f}")
    return " · ".join(parts) or None


def _count_for(counts: dict[str, int] | None, agent: str) -> int | None:
    """An agent's count, 0 when it has none; None while the counts are unknown (no anchor)."""
    return None if counts is None else counts.get(agent, 0)


class Sent(NamedTuple):
    """An answer this login sent to an ended agent's ask (#1547)."""
    choice: str
    mark: tuple[int, float] | None    # the ask record it was sent for (Fleet.record_mark)
    until: float                      # a signed approval's `exp`; inf for none


@dataclass
class _RolePass:
    """What one `cards` reads once for all agents of a home (RT-6.70)."""
    anchor: str | None
    ad_hoc: set[str]
    off: set[str]
    records: dict[tuple[str, str], tuple[bool, roles.RoleRecord | None]] = field(default_factory=dict)


@dataclass
class Fleet:
    """The whole tenant as one read-only view over presence deliveries."""

    presence_subject: str = "presence"
    # A member's view (ADR-035 point 5): her reader delivers the presence of her sphere's agents
    # alone, but the memberships of her homes name every agent in them, a guest of another home
    # too; only an agent whose presence came is listed, so one outside her sphere is never shown
    # offline. An operator's reader delivers every presence, and every member is listed.
    presence_only: bool = False
    # A member's view: her anchor in subject form (the login service's word, View.anchor), so
    # that her own agents are known; None until it arrived, and in an operator's view.
    member_anchor: Callable[[], str | None] | None = None

    # agent -> (server time, status) of its last presence message
    _presence: dict[str, tuple[float, str]] = field(default_factory=dict)
    _presence_seq: dict[str, tuple[int, float]] = field(default_factory=dict)
    _owners: dict[str, str] = field(default_factory=dict)
    _bots: dict[str, str] = field(default_factory=dict)
    # agent -> the bot's username its presence states (a label, not an identity)
    _names: dict[str, str] = field(default_factory=dict)
    # agent -> the HELLO card's data its presence states (self-stated, bounded)
    _cards: dict[str, PresenceCard] = field(default_factory=dict)
    # agent -> the `foreign_requests.iat` its presence states (ADR-045), 0 for none
    _foreign_iat: dict[str, int] = field(default_factory=dict)
    # channel -> agent -> (stream sequence, server time) of its membership
    _members: dict[str, dict[str, tuple[int, float]]] = field(default_factory=dict)
    # channel -> agent -> stream sequence of its crown claim
    _claims: dict[str, dict[str, int]] = field(default_factory=dict)
    _claim_at: dict[tuple[str, str], float] = field(default_factory=dict)  # its place in the order
    _claim_seen: dict[tuple[str, str], float] = field(default_factory=dict)  # its newest renewal
    # #1573: (channel, agent) -> (server time, stream sequence) of its claim's withdrawal, kept 24 h
    _withdrawn: dict[tuple[str, str], tuple[float, int]] = field(default_factory=dict)
    # agent -> (stream sequence, server time, home, record) of its open asks (RT-6.43 step 6)
    _asks: dict[str, tuple[int, float, str, AskRecord]] = field(default_factory=dict)
    # #1265: the hint records, by agent: (stream seq, server time, exp, hints); a note, no state of an ask
    _hints: dict[str, tuple[int, float, float, list[askhint.AskHint]]] = field(default_factory=dict)
    # #1881: the answers a host refused as signed approvals, by agent: (stream seq, server time, exp,
    # notes) — a note for people, no state of an ask, as the hints
    _refused: dict[str, tuple[int, float, float, list[askrefused.Refused]]] = field(default_factory=dict)
    # agent -> Attestation (the login service's record, RT-6.41)
    _attests: dict[str, tuple[int, float, Attestation]] = field(default_factory=dict)
    # agent -> (stream sequence, server time, the machine's name, the owner token of the
    # record's subject) (#1623): which machine an agent runs on, as it states it. Kept when
    # the consumer is made anew — the replay re-delivers every record — and pruned with the
    # stream's day like a presence.
    _machines: dict[str, tuple[int, float, str, str]] = field(default_factory=dict)
    # notice key -> (the owner's anchor key of its subject, the open record) (RT-6.34)
    _notices: dict[str, tuple[str, notices.NoticeRecord]] = field(default_factory=dict)
    # RT-6.70: the owners' wishes, the holders' role records and the reviewers' `review`
    _roles: roles_view.RoleBook = field(default_factory=roles_view.RoleBook)
    # the open notices of before the view was last cleared, until each comes again
    _rebuilding: dict[str, tuple[str, notices.NoticeRecord]] = field(default_factory=dict)
    # notice keys a confirmed record or a delete was delivered for, the newest NOTICE_MAX
    _confirmed: dict[str, None] = field(default_factory=dict)
    count: Callable[[], None] | None = None   # the process-wide counter (#158, telemetry)
    wishes: bool = True   # the wish route can answer (CB_CONSOLE_DIRECTORY_API set): else no card is `mine`
    # (home, agent, ask seq) -> the full card read from ASKCARDS (#667), None without a book
    card_lookup: Callable[[str, str, int], natsbus.OpenAsk | None] | None = None
    _server_now: float = 0.0
    # the clocks beside each server stamp: (server time, monotonic time)
    # — the floor's elapsed time is monotonic, so a jump of the host's
    # wall clock neither revives dead agents nor kills live ones
    last_server_now_wall: tuple[float, float] | None = None
    synced: bool = False
    # monotonic stamps, or None before the first: the last jetstream
    # replay seen (a delivery with pending 0, or a consumer that answered
    # with nothing left to deliver), and the last delivery of any kind —
    # /healthz reads them; None says "never synced" and reads red
    last_sync_at: float | None = None
    last_delivery_at: float = 0.0
    # #1547: the login's own record's `answer_grace`, the seconds past an agent's credential its
    # person may still answer it; 0 (none named, a login service before 0.134.0): no answer to an
    # ended agent
    answer_grace: int = 0
    # #1547: the answers this login sent to ended agents' asks, by ask id
    sent_answers: dict[str, Sent] = field(default_factory=dict)

    @property
    def server_now(self) -> float:
        """The newest server timestamp this console has seen (never its own
        clock, which may be wrong — as NatsBus, every age is by this).

        The wall-clock floor (#108): with no deliveries at all — a killed
        lone agent, a silent stream — `server_now` would stand still and
        the dead stay "online" forever. The floor is the **monotonic**
        clock's distance since the newest delivery, added to that
        delivery's server time, and never below the raw stamp: a jump of
        the host's wall clock changes nothing (the elapsed time is
        monotonic), and the floor is only wrong by the drift of the two
        clocks since the last delivery — bounded by the delivery gap."""
        import time
        if self.last_server_now_wall is None:
            return self._server_now
        at, mono = self.last_server_now_wall
        return max(self._server_now, at + (time.monotonic() - mono))

    def _forget_claims_and_asks(self) -> None:
        """The consumer was made anew (here: the console reconnected) or a new login is in
        use (#1491): remembered claims may not be in the replay. Forget them; the asks
        too: the new consumer may no longer cover a channel the person
        lost, and its record would linger until it ran out (RT-6.43 step 6).
        The machine records stand (#1623): the replay re-delivers every one, and an
        agent that left no home behind still runs somewhere."""
        self._claims.clear()
        self._claim_at.clear()
        self._claim_seen.clear()
        self._asks.clear()
        self._hints.clear()
        self._refused.clear()
        self._roles.clear()
        self.synced = False

    def forget(self) -> None:
        """A new login is in use (#1491): what its consumers rebuild from the last records goes."""
        self._forget_claims_and_asks()
        self._forget_notices()

    def _forget_notices(self) -> None:
        """The notices are read anew: what was open stays confirmable until it comes again."""
        self._rebuilding.update(self._notices)
        self._notices.clear()
        while len(self._rebuilding) > NOTICE_MAX:
            del self._rebuilding[next(iter(self._rebuilding))]

    def on_delivery(self, subject: str, data: bytes, reply: str | None,
                    stream: str, consumer: str, anew: bool = False) -> bool:
        """One delivery of the presence consumer: ``True`` when something in
        the fleet changed. Anything without this consumer's JetStream
        metadata is dropped, as NatsBus drops it."""
        ack = parse_ack(reply, stream, consumer)
        if ack is None:
            return False
        self.last_delivery_at = time.monotonic()
        self._see(ack.time)
        if anew:   # the caller's Dedupe says so; a step back in the sequence alone does not (#1767)
            self._forget_claims_and_asks()
        if ack.pending == 0:
            self.synced = True
            self.last_sync_at = time.monotonic()
        try:
            return self._route(subject.split("."), data, ack)
        except Exception:
            # One unreadable message never ends the view (as NatsBus logs it);
            # a record outside the rules is dropped whole, counted, not shown.
            if self.count is not None:
                self.count()
            return False

    def _route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """One accepted delivery, routed by its subject: ``False`` where no route takes it."""
        if t[0] != self.presence_subject:
            return False
        if len(t) == 3:
            return self._presence_route(t, data, ack)
        if len(t) < 2:
            return False
        kind = t[1]
        if kind == "crown":
            return self._crown_route(t, data, ack)
        if kind == "member":
            return self._member_route(t, data, ack)
        if kind in ("ask", "askhint", "askrefused", "wish", "role"):
            return self._home_record_route(t, data, ack)
        if kind == "machine":
            return self._machine_route(t, data, ack)
        if kind == "attest":
            return self._attest_route(t, data, ack)
        return False

    def _presence_route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """``presence.<owner>.<agent>``: the agent's presence, where its name is well formed."""
        return self._take_presence(t[1], t[2], data, ack) if agent_ok(t[2]) else False

    def _crown_route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """``presence.crown.<home>.<agent>``: a claim to the home's crown."""
        if len(t) != 4 or not CHANNEL_RE.fullmatch(t[2]) or not agent_ok(t[3]):
            return False
        return self._on_claim(t[2], t[3], data, ack)

    def _member_route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """``presence.member.<home>.<agent>``: a member record of the home."""
        if len(t) != 4 or not CHANNEL_RE.fullmatch(t[2]) or not agent_ok(t[3]):
            return False
        return self._on_member(t[2], t[3], data, ack)

    def _on_member(self, home: str, agent: str, data: bytes, ack: Any) -> bool:
        """A member record, kept where it is newer than the one held."""
        decode_claim(data)
        members = self._members.setdefault(home, {})
        seq0, at0 = members.get(agent, (0, 0.0))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            members[agent] = (ack.stream_seq, ack.time)
            return True
        return False

    def _home_record_route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """A record of a home: ``presence.<ask|askhint|askrefused|wish|role>.<home>.<agent>``, a wish with
        its role and anchor besides."""
        if len(t) not in (4, 6) or not CHANNEL_RE.fullmatch(t[2]) or not agent_ok(t[3]):
            return False
        return self._on_home_record(t, data, ack)

    def _machine_route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """``presence.machine.<owner>.<agent>``: the machine an agent runs on."""
        if len(t) != 4 or not agent_ok(t[3]):
            return False
        return self._on_machine(t[2], t[3], data, ack)

    def _attest_route(self, t: list[str], data: bytes, ack: Any) -> bool:
        """``presence.attest.<agent>.v1``: the agent's attestation, version one only."""
        if len(t) != 4 or t[3] != "v1" or not agent_ok(t[2]):
            return False
        return self._on_attest(t[2], data, ack)

    def _on_attest(self, agent: str, data: bytes, ack: Any) -> bool:
        """An attestation, kept where it is newer than the one held."""
        att = decode_attestation(data, agent)
        seq0, at0, _old = self._attests.get(agent, (0, 0.0, att))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            self._attests[agent] = (ack.stream_seq, ack.time, att)
            return True
        return False

    def _on_home_record(self, t: list[str], data: bytes, ack: Any) -> bool:
        """A record of a home: an agent's asks or hints (`ask|askhint.<home>.<agent>`), a holder's role
        record (`role.<home>.<holder>`) or an owner's wish (`wish.<home>.<agent>.<role>.<anchor>`, RT-6.70)."""
        kind, at = t[1], (ack.time, ack.stream_seq)
        if len(t) == 6:
            return kind == "wish" and self._roles.on_wish(t[2], t[3], t[4], t[5], data, at)
        if kind == "role":
            if not self._roles.on_record(t[2], t[3], data, at):
                return False
            self._note_counting(t[2], t[3])
            return True
        return kind != "wish" and self._on_ask_record(kind, t[2], t[3], data, ack)

    def _note_counting(self, home: str, writer: str) -> None:
        """A role record came: what the record that counts now says was held and carried out is noted (`RoleBook.
        record`), never what a record that does not count says. Its owner is the home's owner as the writer's
        attestation states it, "" unknown (then only the holder's record can count)."""
        try:
            att = self._fresh_attestation(writer)
            owner = owner_token(att.home_owner) if att and att.home == home and att.home_owner else ""
            holder = self.holder_of(home) or ""
            writers = {a: owner_token(row[2].owner_anchor) for a, row in self._attests.items()}
            self._roles.record(home, holder, self.claim_times(home).get(holder, 0.0), owner, writers, self.server_now)
        except Exception as exc:  # noqa: BLE001 — an unreadable role record counts as none
            log.warning("roles: the role record of %s not noted (%s)", writer, type(exc).__name__)

    def ad_hoc_homes(self) -> set[str]:
        """The homes that an agent whose statement counts says have no coordinator (RT-6.62 step 10)."""
        return {self.home_of(a) for a in self.agents() if self._pattern_marks(a, None)["pattern"] == "ad-hoc"}

    def switched_off(self, home: str, role: str) -> str:
        """Why the home's switches take no `on` wish for `role` now (RT-6.70 step 1): `no_coordinator`,
        `no_reviewers`, or ""."""
        ad_hoc, off = self._home_switches()
        if role == "crown":
            return "no_coordinator" if home in ad_hoc else ""
        return "no_reviewers" if home in off else ""

    def _home_switches(self) -> tuple[set[str], set[str]]:
        """The homes without a coordinator, and those whose live agents state "Designated Reviewers: No"
        and none Yes, both from the statements that count."""
        ad_hoc: set[str] = set()
        said: dict[str, set[bool]] = {}
        for agent in self.agents():
            marks = self._pattern_marks(agent, None)
            if marks["pattern"] == "ad-hoc":
                ad_hoc.add(self.home_of(agent))
            if marks["reviewers"] is not None and self.state_of(agent) != "offline":
                said.setdefault(self.home_of(agent), set()).add(marks["reviewers"])
        return ad_hoc, {home for home, values in said.items() if values == {False}}

    def owns(self, agent: str, home: str, anchor: str | None) -> bool:
        """`agent` is `anchor`'s own, in a home its attestation says `anchor` owns (RT-6.70 step 1)."""
        att = self._fresh_attestation(agent)
        if att is None or att.home != home or not anchor or anchor == natsbus.NO_OWNER:
            return False
        return anchor == owner_token(att.owner_anchor) == owner_token(att.home_owner)

    def _home_owner(self, agent: str) -> str:
        """The owner of `agent`'s home as its attestation states it, a subject token; "" unknown."""
        att = self._fresh_attestation(agent)
        return owner_token(att.home_owner) if att and att.home == self.home_of(agent) and att.home_owner else ""

    def _counting(self, home: str, owner: str, once: _RolePass) -> tuple[bool, roles.RoleRecord | None]:
        """Whether someone wears the home's crown, and the role record that counts; read once per home.
        Without a coordinator no record counts, only what the reviewer's host states."""
        got = once.records.get((home, owner))
        if got is None:
            holder = self.holder_of(home) or ""
            writers = {a: owner_token(row[2].owner_anchor) for a, row in self._attests.items()}
            record = None if home in once.ad_hoc else self._roles.record(
                home, holder, self.claim_times(home).get(holder, 0.0), owner, writers, self.server_now)
            got = once.records[(home, owner)] = (bool(holder), record)
        return got

    def _facts(self, agent: str, home: str, owner: str, once: _RolePass) -> roles_view.Facts:
        stated = release.from_status(self._cards.get(agent, PresenceCard()).release or "")
        held, record = self._counting(home, owner, once)
        return roles_view.Facts(
            agent, self.server_now, self.state_of(agent), roles_view.old_host(stated.get("version", "")),
            home in once.ad_hoc, held, record, home in once.off, *self._roles.history(agent),
            switched=self._roles.switched_at(home))

    def _role_marks(self, agent: str, wears: bool, once: _RolePass) -> dict[str, Any]:
        """The card's role symbols (RT-6.70 step 11): `mine` says the reader may click them."""
        home, owner = self.home_of(agent), self._home_owner(agent)
        if not owner:
            return {"mine": False, "crown": {"state": "active"} if wears else None, "reviewer": None}
        if wears:
            self._roles.held(agent, "crown", self.server_now)
        facts = self._facts(agent, home, owner, once)
        att = self._fresh_attestation(agent)
        own = att is not None and owner_token(att.owner_anchor) == owner   # another's agent takes no wish
        wish = {r: self._roles.wish(home, agent, r, owner, facts.now) if own else None
                for r in ("crown", "reviewer")}
        facts = replace(facts, wished={r: self._roles.wish_written(home, agent, r, owner) for r in wish})
        review = self._roles.review(agent, facts.now) if own else None
        return {"mine": self.wishes and self.owns(agent, home, once.anchor),
                "crown": roles_view.crown_mark(facts, wears, wish["crown"]),
                "reviewer": roles_view.reviewer_mark(facts, review, wish["reviewer"])}

    def _take_presence(self, token: str, agent: str, data: bytes, ack: Any) -> bool:
        """One agent's presence (RT-6.37): its status, its bot, the card's data and its
        stated name, and the owner as the login service pinned it. False when an older
        message never overrides a newer one — ordered by the server's time, then the
        sequence (a PRESENCE stream made anew starts at 1). A record that does not decode
        is dropped before its number is noted, so it blocks no later one, as a bot record
        does (RT-6.44 step 3)."""
        seq, at = self._presence_seq.get(agent, (0, 0.0))
        if (ack.time, ack.stream_seq) <= (at, seq):
            return False
        presence = decode_presence(data)
        bot = decode_presence_bot(data)
        card = decode_presence_card(data)
        iat = foreign.stated_iat(data)  # never raises: 0 for anything it cannot read
        label = decode_presence_name(data)
        self._presence_seq[agent] = (ack.stream_seq, ack.time)
        self._presence[agent] = (ack.time, presence)
        if bot:
            self._bots[agent] = bot
        else:
            self._bots.pop(agent, None)
        self._cards[agent] = card
        self._foreign_iat[agent] = iat
        self._roles.on_presence(agent, data, ack.time)
        if label:
            self._names[agent] = label
        else:
            self._names.pop(agent, None)
        owner = owner_of_token(token)
        if owner:
            self._owners[agent] = owner
        else:
            self._owners.pop(agent, None)
        return True

    def _on_machine(self, token: str, agent: str, data: bytes, ack: Any) -> bool:
        """The machine record of an agent (#1623): which machine it runs on, as it states it.
        Display only — no right, filter or decision ever follows from the value. A body
        outside the rules is dropped whole and counted, as every record is; the record stands
        until a newer one, the stream's day or the agent's absence from the presence."""
        machine = natsbus.decode_machine(data)
        if machine is None:
            if self.count is not None:
                self.count()
            return False
        seq0, at0, _old, _tok = self._machines.get(agent, (0, 0.0, "", ""))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            self._machines[agent] = (ack.stream_seq, ack.time, machine, token)
            return True
        return False

    def _on_claim(self, channel: str, agent: str, data: bytes, ack: Any) -> bool:
        """A crown claim, as the hosts order it (natsbus.NatsBus._on_claim): a renewal keeps
        its place (natsbus.renewal_place, RT-6.38 step 1, #1416), any other claim counts when
        it is newer than the one in view and moves behind. A withdrawal drops it, and a claim
        from before a withdrawal counts for nothing (natsbus.withdrawn_before, #1573)."""
        key = (channel, agent)
        if natsbus.is_withdrawal(data):
            return self._on_withdrawal(key, ack)
        decode_claim(data)
        if natsbus.withdrawn_before(self._withdrawal_in_view(key), ack.time, ack.stream_seq,
                                    natsbus.decode_claim_since(data)):
            return False
        claims = self._claims.setdefault(channel, {})
        kept = self._claim_at.get(key, 0.0) if self._in_view(key, ack.time) else None
        place = natsbus.renewal_place(natsbus.decode_claim_since(data), ack.time, kept)
        if place is not None:
            if kept is None:
                claims[agent] = ack.stream_seq
            self._claim_at[key] = place
            self._claim_seen[key] = max(self._claim_seen.get(key, 0.0), ack.time)
            return True
        if (ack.time, ack.stream_seq) > (self._claim_at.get(key, 0.0), claims.get(agent, 0)):
            claims[agent] = ack.stream_seq
            self._claim_at[key] = ack.time
            return True
        return False

    def _on_withdrawal(self, key: tuple[str, str], ack: Any) -> bool:
        """A claim's withdrawal (RT-6.38 step 1, #1573), as NatsBus._on_withdrawal: the claim and
        its place are dropped, the withdrawal's (server time, sequence) kept 24 h; a claim newer
        than it stays."""
        mark, claims = (ack.time, ack.stream_seq), self._claims.get(key[0], {})
        if mark <= self._withdrawn.get(key, (0.0, 0)):
            return False
        if key[1] in claims and mark <= (max(self._claim_at.get(key, 0.0), self._claim_seen.get(key, 0.0)),
                                         claims[key[1]]):
            return False
        self._withdrawn[key] = mark
        self._forget_claim(key)
        return True

    def _in_view(self, key: tuple[str, str], at: float) -> bool:
        """Whether (channel, agent)'s claim is in view at server time `at`, as NatsBus._in_view:
        computed on each read, since this view prunes only at a delivery (#1687)."""
        seen = max(self._claim_at.get(key, 0.0), self._claim_seen.get(key, 0.0))
        return key[1] in self._claims.get(key[0], {}) and at - seen < natsbus.MAX_AGE_SEC

    def _live_claims(self, channel: str) -> dict[str, int]:
        """agent -> stream sequence of the channel's claims in view now."""
        now = self.server_now
        return {a: seq for a, seq in self._claims.get(channel, {}).items() if self._in_view((channel, a), now)}

    def _withdrawal_in_view(self, key: tuple[str, str]) -> tuple[float, int] | None:
        mark = self._withdrawn.get(key)
        return mark if mark is not None and self.server_now - mark[0] < natsbus.MAX_AGE_SEC else None

    def _forget_claim(self, key: tuple[str, str]) -> None:
        self._claims.get(key[0], {}).pop(key[1], None)
        self._claim_at.pop(key, None)
        self._claim_seen.pop(key, None)

    def _prune_day(self, edge: float) -> None:
        """The records kept for the stream's day alone, pruned past `edge`: the login
        service's attestations and, since #1623, the machine records — the console keeps a
        machine's frame with its offline mark, but never a record older than the stream
        holds."""
        self._attests = {a: row for a, row in self._attests.items() if row[1] >= edge}
        self._machines = {a: row for a, row in self._machines.items() if row[1] >= edge}

    def _prune_claims(self, edge: float) -> None:
        """Drop the claims whose newest claim or renewal is older than `edge`, as NatsBus._see,
        and the withdrawals older than it."""
        for key in [k for k, at in self._claim_at.items() if max(at, self._claim_seen.get(k, 0.0)) < edge]:
            self._forget_claim(key)
        self._claims = {ch: c for ch, c in self._claims.items() if c}
        self._withdrawn = {k: mark for k, mark in self._withdrawn.items() if mark[0] >= edge}

    def _see(self, at: float) -> None:
        """The newest server timestamp this console has seen; prunes like
        NatsBus: nothing older than the stream's 24 h max age stays.

        The floor re-anchors only when a delivery's stamp is genuinely
        newer: a replay after a reconnect re-delivers the same old stamps,
        and re-anchoring on them would revive a presence that the silent
        window had already aged out (Fable's replay probe)."""
        if at > self._server_now:
            self._server_now = at
            import time
            self.last_server_now_wall = (self._server_now, time.monotonic())
        edge = self.server_now - natsbus.MAX_AGE_SEC
        for agent, (at_p, _s) in list(self._presence.items()):
            if at_p < edge:
                del self._presence[agent]
                self._presence_seq.pop(agent, None)
                self._owners.pop(agent, None)
                self._bots.pop(agent, None)
                self._names.pop(agent, None)
                self._cards.pop(agent, None)
                self._foreign_iat.pop(agent, None)
                self._roles.forget(agent)
        self._roles.prune(self.server_now)
        self._prune_day(edge)
        self._prune_claims(edge)
        self._asks = {a: row for a, row in self._asks.items() if self._ask_exp(a, row) > self.server_now}
        self._prune_hints()
        self._prune_refused()
        self._notices = {k: row for k, row in self._notices.items()
                         if row[1].exp > self.server_now}
        for ch in list(self._members):
            self._members[ch] = {a: m for a, m in self._members[ch].items() if m[1] >= edge}
            if not self._members[ch]:
                del self._members[ch]

    # --- the view ----------------------------------------------------------------------

    def state_of(self, agent: str) -> str:
        """The state word for the card (ADR-015 point 5), the first that holds:
        `offline` at a bye or no fresh presence (PRESENCE_FRESH_SEC, 90 s);
        `waiting` while its fresh ask record holds an ask no trusted human answered
        yet (RT-6.43 step 6);
        `silent` (the page's "no response", #201) while its presence states `untaken`:
        a push waits that the agent did not take up; the card's own `silent` (no sign,
        with or without anything waiting) is not read; else the state word its presence states (RT-6.37
        step 6), `bus` as its own word; else, from an MCP server before 0.105.0
        that states none, the presence's own `online`/`away`: nothing is guessed.

        Display only: the state word is the agent's own claim, never used here for
        routing, trust or any decision."""
        seen = self._presence.get(agent)
        if seen is None or self._offline(agent):
            return "offline"
        card = self._cards.get(agent, PresenceCard())
        if self._waits_on_a_human(agent):
            return "waiting"
        if card.untaken:
            return "silent"
        return SHOWN_STATE.get(card.state or "", seen[1])

    def _offline(self, agent: str) -> bool:
        """No sign that it runs: no presence, a `bye`, one older than PRESENCE_FRESH_SEC, or
        any before the first complete read (#1547): until the consumer delivered all it holds,
        the newest stamp seen may be the agent's own last presence, so an ended agent alone would
        show as running; the read ends with the login's own record, stored at the connect. A later
        replay (a new consumer, a renewal) changes nothing: the server's clock runs on."""
        seen = self._presence.get(agent)
        return (seen is None or seen[1] == "bye" or self.last_sync_at is None
                or self.server_now - seen[0] >= natsbus.PRESENCE_FRESH_SEC)

    def left_of(self, agent: str) -> str | None:
        """#1623: why an agent that is offline is gone, None while it runs (and for an agent
        the view has no presence of at all before the first complete read, when even its
        running is unknown): `signed_off` when its presence said bye, `vanished` when one
        that never did went stale — a closed laptop, kill -9, a network cut — and `unknown`
        when nothing states a reason (a bye older than the stream's day is gone with it).
        Display only, for the graph's frames: `state` stays `offline`, and the word never
        drives a decision."""
        if not self._offline(agent):
            return None
        seen = self._presence.get(agent)
        if seen is None or self.last_sync_at is None:
            return "unknown"
        return "signed_off" if seen[1] == "bye" else "vanished"

    def away(self, agent: str) -> bool:
        """An ended agent whose last presence names a release that reads answers back after its
        session ended (#1547, answers.AWAY_RELEASE): its last ask record is kept, and answered,
        until each ask is 24 h old. An older release, or no presence at all (a console started
        after the stream dropped it), keeps the record's 30 min."""
        return self._offline(agent) and answers.release_away(self.release_of(agent))

    def _waits_on_a_human(self, agent: str) -> bool:
        """An ask of its fresh ask record that no trusted human answered yet (one past
        24 h too: the asks list shows it as still waiting, RT-6.11 step 5)."""
        row = self._asks.get(agent)
        return (row is not None and self._ask_exp(agent, row) > self.server_now
                and any(not ask.answered for ask in row[3].asks))

    def holder_of(self, channel: str) -> str | None:
        """The crown of a channel, by the NATS rule (RT-6.38): the lowest
        fresh claim in claim order, a member of the channel."""
        claims = self._live_claims(channel)
        return natsbus.crown_holder(claims, self._presence, self.server_now,
                                    at=self.claim_times(channel)) or None

    def claim_times(self, channel: str) -> dict[str, float]:
        return {a: self._claim_at.get((channel, a), 0.0) for a in self._live_claims(channel)}

    def is_member(self, channel: str, agent: str) -> bool:
        return agent in self._members.get(channel, {})

    def channels(self) -> list[str]:
        """Every channel of the tenant, by membership (a member subject is
        the login service's own mark, so no publishing judge)."""
        return sorted(self._members)

    def channels_of(self, agent: str) -> list[str]:
        """The channels its memberships name, sorted (every granted channel
        gets one, home and guest alike, RT-6.37)."""
        return sorted(ch for ch in self._members if agent in self._members[ch])

    def home_of(self, agent: str) -> str:
        """Its home channel, as the bus itself states it: the channel of its
        ask record's subject, `<presence>.ask.<home>.<name>` (RT-6.43 step 5),
        sent by this agent's own bus; else a channel it claimed the crown of,
        any claim of its own and not only the current holder's (the login
        service grants a claim in the home alone, RT-6.38); else the first
        channel it is a member of. "" without any of them — never guessed from
        a name. A statement that does not sit beside a membership is no home
        (a record can outlive a lost channel): the next step answers then.
        A member's view (``presence_only``) takes, as the last source, the home
        its own agent's fresh attestation names, the login service's grant: her
        reader delivers no membership, claim or ask of a home outside her own,
        and of that home the name alone is shown (ADR-035 point 5, #1149)."""
        row = self._asks.get(agent)
        if row is not None and row[2] and self.is_member(row[2], agent):
            return row[2]
        # A claim the agent is no member of any more is no home either: claims are
        # kept for the stream's day and the pruning takes only members, asks and
        # attestations (Fable's delta review).
        claimed = sorted(ch for ch in self._claims
                         if agent in self._live_claims(ch) and self.is_member(ch, agent))
        if claimed:
            return claimed[0]
        channels = self.channels_of(agent)
        if channels:
            return channels[0]
        return self._attested_home(agent) if self.presence_only else ""

    def _attested_home(self, agent: str) -> str:
        """The home a fresh attestation of her own agent names, or "": none stated, stale, her
        anchor not known yet, or another person's agent (one of her homes' agents that lost its
        membership names a home of someone else's, which is not hers to see)."""
        anchor = self.member_anchor() if self.member_anchor else None
        att = self._fresh_attestation(agent)
        if not anchor or not att or anchor != owner_token(att.owner_anchor):
            return ""
        return att.home if isinstance(att.home, str) else ""

    def guests_of(self, agent: str) -> list[str]:
        """The channels it is a member of beside its home: a guest is a
        channel an agent may visit, never claim (RT-6.16, ADR-016 point 4)."""
        home = self.home_of(agent)
        return [ch for ch in self.channels_of(agent) if ch != home]

    def agents(self) -> list[str]:
        """Every agent of the tenant, sorted: one seen in presence or in a membership; in a
        member's view (``presence_only``) one seen in presence alone."""
        if self.presence_only:
            return sorted(self._presence)
        return sorted(set(self._presence) | set(self._members_channels_agents()))

    def _members_channels_agents(self) -> list[str]:
        return [a for ch in self._members.values() for a in ch]

    def shown_name(self, agent: str) -> str:
        """The name a card shows: the bot's username the agent's presence states,
        the name coordinator("who") shows. The agent states it of itself, so it is
        a label, never the key (the key is the agent's name on the bus, the
        subject's last token). A username any other known card states too
        (offline ones included, while the stream keeps their presence, 24 h)
        is shown on neither, so no agent takes over the name of one that went
        away; an absent one is not shown either — the card shows the short
        bus name then. An agent may still state a name falsely that no other
        card holds: the owner beside it is the attested one."""
        label = self._names.get(agent, "")
        if label and not self._contested(agent, label):
            return label
        return short_name(agent)

    def _contested(self, agent: str, label: str) -> bool:
        """Another known card states `label` too, or `label` is another card's
        name on the bus, full or short (#199: stating another agent's bus name
        takes it over no more than stating its username)."""
        if any(other != agent and named == label for other, named in self._names.items()):
            return True
        return any(other != agent and label in (other, short_name(other))
                   for other in self.agents())

    def stated_name(self, agent: str) -> str:
        """The bot's username the agent's presence states, '' for none — shown
        even when another card states it too (#199), then marked as shared:
        the web shows it with the mark, never as a confirmed name."""
        return self._names.get(agent, "")

    def alias_of(self, agent: str) -> str:
        """The agent's readable name as the login service issued it (#522, ADR-018,
        RT-6.43 step 11): the `alias` of its fresh attest record, '' for none. The record's
        reader (`natsbus.decode_attestation`) keeps only the service's form (lower-case, a
        letter first, at most 32 characters, a hyphen in it: no control character, no
        markup, nothing longer) and drops a malformed one while the record stands. Shown
        beside the NATS name, never in its place as a key; one that another fresh record
        names too (never honestly) is shown for neither, as the MCP server resolves it."""
        record = self._fresh_attestation(agent)
        alias = record.alias if record else None
        if not alias:
            return ""
        if any(other != agent and (att := self._fresh_attestation(other)) is not None
               and att.alias == alias for other in self._attests):
            return ""
        return alias

    def name_shared(self, agent: str) -> bool:
        """True when another known card states the same username, or the
        username is another card's bus name: the name is not confirmed
        (`shown_name` gives the bus name then)."""
        label = self._names.get(agent, "")
        return bool(label) and self._contested(agent, label)

    # --- the wire (ADR-015 point 10, the app's contract) -------------------------------

    def cards(self, anchor: str | None = None) -> list[dict[str, Any]]:
        """One wire card per agent, unknown fields marked as unknown
        (``None`` or empty), never guessed as 0 (ADR-015 point 8). `anchor`:
        the operator's anchor in subject form (the login's own record); the
        last post's time goes only on the cards of own or trusted agents
        (``own_or_trusted``, the owner's decision of 2026-11-27, #201), null
        on every other card and on all of them without the anchor. `asksForOperator`: the
        agent's open asks whose `for_me` is true on the Asks page (`asks`, the one rule; #201),
        null without the anchor."""
        out = []
        mine = self.own_or_trusted(anchor)
        for_operator = self._asks_for_operator(anchor)
        crowns: dict[str, str] = {}
        for channel in self._claims:
            holder = self.holder_of(channel)
            if holder:
                crowns[holder] = channel
        ad_hoc, off = self._home_switches()
        self._roles.switched(ad_hoc, off, self.server_now)
        once = _RolePass(anchor, ad_hoc, off)
        for agent in self.agents():
            out.append(self._card_row(agent, mine=mine, anchor=anchor,
                                      crowns=crowns, for_operator=for_operator)
                       | {"roles": self._guarded_marks(agent, agent in crowns, once)})
        return out

    def _guarded_marks(self, agent: str, wears: bool, once: _RolePass) -> dict[str, Any]:
        """The card's role symbols; an error in them costs only this card's symbols, never the card list
        (an unreadable role record counts as none, RT-6.70)."""
        try:
            return self._role_marks(agent, wears, once)
        except Exception as exc:  # noqa: BLE001 — logged; the card goes out without its role symbols
            log.warning("roles: the role symbols of %s left out (%s)", agent, type(exc).__name__)
            return {"mine": False, "crown": {"state": "active"} if wears else None, "reviewer": None}

    def _asks_for_operator(self, anchor: str | None) -> dict[str, int] | None:
        """Per agent, its open asks the Asks page marks `for_me` for this anchor: the same rows
        and the same rule (`asks`), counted; None without the anchor (unknown, not 0)."""
        if not anchor:
            return None
        counts: dict[str, int] = {}
        for row in self.asks(anchor):
            if row["for_me"] is True and row["end"] == "open" and "sent" not in row:
                counts[row["by"]] = counts.get(row["by"], 0) + 1
        return counts

    def _card_row(self, agent: str, *, mine: set[str], anchor: str | None,
                  crowns: dict[str, str], for_operator: dict[str, int] | None = None) -> dict[str, Any]:
        """One agent's wire card (#473 split it out of `cards`, which the complexity
        ratchet keeps at 15): the card's data the presence states, unknown as null."""
        att = self._attests.get(agent)
        record = att[2] if att and att[2].exp > self.server_now else None
        presence = self._presence.get(agent, (0.0, "offline"))
        stated = self._cards.get(agent, PresenceCard())
        # the status text's numbers and version the presence states (RT-6.37 step 6);
        # unknown (None, "") when an older MCP server states none
        stated_usage = usage.from_status(stated.usage or "")
        stated_release = release.from_status(stated.release or "")
        return {
            "name": agent,
            "displayName": self.shown_name(agent),
            # #199: the stated name even when another card states it too,
            # marked; "" when the presence states none (an older MCP
            # server, a session without a Mattermost bot)
            "statedName": self.stated_name(agent),
            "nameShared": self.name_shared(agent),
            # the readable name of its attest record (#522, RT-6.43 step 11); "" for none
            "alias": self.alias_of(agent),
            "home": self.home_of(agent),
            # the channels beside the home (RT-6.16): the graph draws them apart
            "guests": self.guests_of(agent),
            "state": (state := self.state_of(agent)),
            "untakenSince": _untaken_since(stated, state, presence[0]),
            "crown": agent in crowns,
            # which machine the agent runs on (#1623, `_machine_of`): no key at all where
            # the viewer may not see it
            **self._machine_of(agent, anchor),
            # why an offline agent is gone (#1623): signed off, vanished without a bye, or
            # unknown; null while it runs — the graph's frames read it for grey and red
            "left": self.left_of(agent),
            # the HELLO card's data the presence states (RT-6.37); n/a when an
            # older MCP server states none
            "harness": stated.harness,
            "model": stated.model or "",
            "task": stated.task or "",
            **_announced(stated, agent in crowns, self.home_of(agent)),
            **self._pattern_marks(agent, crowns.get(agent)),
            "for": record.owner_name if record else self._owners.get(agent, ""),
            "autonomous": False,
            "trusts": [name for _anchor, name in record.trusted] if record else [],
            # the repository the agent's HELLO states (#473): the agent's own word, as
            # `task` and `branch` are, and read the same way for a session without a bot
            "project": stated.project or "",
            "branch": stated.branch,
            "pr": _pull_request(stated),
            # per-agent numbers: own or trusted agents only, as `lastPostAt` (#201);
            # a session without a Mattermost bot states them in its presence (RT-6.37
            # step 6), so the same text fills both kinds (#473)
            "ctx": stated_usage.get("ctx") if agent in mine else None,
            "limits": _limits_text(stated_usage) if agent in mine else None,
            "version": stated_release.get("version", ""),
            # unknown is null here, not 0: an older MCP server states no asks
            "openAsks": stated.asks,
            # the open asks the Asks page marks for_me (#201); null without the anchor
            "asksForOperator": _count_for(for_operator, agent),
            # when the agent's bus started, as its presence states it (`since`, #367,
            # RT-6.37 step 6), bounded by that presence's time as `lastPostAt` is; null
            # from an older MCP server, never the presence's own time (the newest one)
            "helloAt": last_post_at(stated.since, presence[0]),
            # the agent's last post in its home as its presence states it
            # (RT-6.37 step 6): a time only, for own or trusted agents only;
            # null for every other agent and from an older MCP server
            "lastPostAt": (last_post_at(stated.last_post, presence[0])
                           if agent in mine else None),
            **_light_marks(stated, agent in mine),
            **_posts(stated, agent in mine, state),
            # background work that outlives a turn, as the presence states it (#664): counts
            # only, null when none runs or an older MCP server states none
            "background": ({"subagents": stated.background[0], "jobs": stated.background[1]}
                           if stated.background else None),
        }

    def _pattern_marks(self, agent: str, crown: str | None) -> dict[str, Any]:
        """RT-6.62 step 10, for an agent on the bus: `pattern` "ad-hoc" as its presence states it for its
        home, else null; `patternCounts`: a statement of its would count at all (`home_pattern`'s condition: the
        home's owner is its owner), so its silence says `coordinator`; `crownDespiteAdHoc`: it holds that home's crown, an agent of its owner's, and states
        none while another there does (an older host). `reviewers`: what its presence states of "Designated
        Reviewers" (RT-6.70 step 8), only where it counts; null: nothing stated, which is not No."""
        home = self.home_of(agent)
        if self.state_of(agent) == "offline":
            return {"pattern": None, "patternCounts": False, "crownDespiteAdHoc": False, "reviewers": None}
        att = self._fresh_attestation(agent)
        shown = home_pattern(self._cards.get(agent, PresenceCard()), att, home)
        counts = bool(home_pattern(replace(PresenceCard(), pattern="ad-hoc"), att, home))
        despite = crown == home and crown_despite_adhoc(
            agent, [a for a in self._members.get(home, {}) if self.state_of(a) != "offline"],
            lambda a: self._cards.get(a, PresenceCard()), self._fresh_attestation, home)
        return {"pattern": shown or None, "patternCounts": counts, "crownDespiteAdHoc": despite,
                "reviewers": self._roles.designated(agent) if counts else None}

    def card(self, agent: str, anchor: str | None = None) -> dict[str, Any] | None:
        for card in self.cards(anchor):
            if card["name"] == agent:
                return card
        return None


    # --- the asks (RT-6.43 step 6; ADR-015 addition of 2026-11-25, points 8 to 11) --------

    def _on_ask_record(self, kind: str, home: str, agent: str, data: bytes, ack: Any) -> bool:
        """The ask record of an agent (RT-6.43 step 6), its ask hint record (RT-6.11 step 11) or its
        refused record (#1881, RT-6.56 step 5b)."""
        if kind == "askhint":
            return self._on_hint(agent, data, ack)
        if kind == "askrefused":
            return self._on_refused(agent, data, ack)
        try:
            # an ask over NATS (plan B piece 6) by its NATS post id, which must
            # name a post of this record's own home (#380)
            record = decode_ask_record(data, home=home)
        except Exception:
            # dropped whole (RT-6.43 step 6), the warning carries none of it
            if self.count is not None:
                self.count()
            log.warning("console: an ask record of %s dropped: not format v1 or past its bounds", agent)
            return False
        seq0, at0, _h, _r = self._asks.get(agent, (0, 0.0, "", record))
        if (ack.time, ack.stream_seq) > (at0, seq0):
            self._asks[agent] = (ack.stream_seq, ack.time, home, record)
            return True
        return False

    def _on_hint(self, agent: str, data: bytes, ack: Any) -> bool:
        """A hint record (#1265, RT-6.11 step 11): which asks of `agent` got an unsigned 👍/👎 its
        host dropped. A note for people: it changes no ask and approves nothing. Dropped whole
        when it is off the form, counted like any record outside the rules."""
        try:
            hints, _iat, exp = askhint.decode(data)
        except askhint.HintError:
            if self.count is not None:
                self.count()
            log.warning("console: an ask hint record of %s dropped: not format v1 or past its bounds", agent)
            return False
        seq0, at0, _exp0, _h = self._hints.get(agent, (0, 0.0, 0.0, []))
        if (ack.time, ack.stream_seq) <= (at0, seq0):
            return False
        # as the ask record: never later than ASK_VALID_SEC after the server stored it
        self._hints[agent] = (ack.stream_seq, ack.time, min(exp, ack.time + askhint.HINT_VALID_SEC), hints)
        return True

    def _prune_hints(self) -> None:
        self._hints = {a: row for a, row in self._hints.items() if row[2] > self.server_now}

    def _on_refused(self, agent: str, data: bytes, ack: Any) -> bool:
        """A refused record (#1881, RT-6.56 step 5b): which answers to the asks of `agent` its host
        refused as signed approvals, and the rule that refused each. A note for people: it changes no
        ask and approves nothing. Dropped whole when it is off the form, counted like any record
        outside the rules."""
        try:
            refused, _iat, exp = askrefused.decode(data)
        except askrefused.RefusedError:
            if self.count is not None:
                self.count()
            log.warning("console: a refused record of %s dropped: not format v1 or past its bounds", agent)
            return False
        seq0, at0, _exp0, _r = self._refused.get(agent, (0, 0.0, 0.0, []))
        if (ack.time, ack.stream_seq) <= (at0, seq0):
            return False
        # as the hint record: never later than its own validity after the server stored it
        self._refused[agent] = (ack.stream_seq, ack.time, min(exp, ack.time + askrefused.REFUSED_VALID_SEC), refused)
        return True

    def _prune_refused(self) -> None:
        self._refused = {a: row for a, row in self._refused.items() if row[2] > self.server_now}

    def _unsigned_reaction(self, agent: str, ask_id: str) -> dict[str, Any]:
        """`{"unsigned_reaction": {emoji, at in ms}}` for the unsigned 👍/👎 the asking host dropped on
        this ask, else `{}`: the key is only there where there is one."""
        row = self._hints.get(agent)
        if row is None or row[2] <= self.server_now:
            return {}
        return next(({"unsigned_reaction": {"emoji": h.emoji, "at": h.at * 1000}}
                     for h in row[3] if h.ask == ask_id), {})

    def _refusal(self, agent: str, ask_id: str, anchor: str | None, may_answer: bool) -> dict[str, Any]:
        """`{"refused": "<rule>", "refused_at": <seconds>}` for the note that the asking host refused this
        person's signed answer to this ask (#1881), else `{}`: only where a note names that ask and that person —
        their own anchor, as the login's record of their credential gives it, never a login name — and that person
        may answer the ask; the two keys go together. A rule the console does not know is passed on as the host
        stated it: the app shows nothing for it."""
        if not may_answer or not anchor:
            return {}
        row = self._refused.get(agent)
        if row is None or row[2] <= self.server_now:
            return {}
        return next(({"refused": n.rule, "refused_at": n.at}
                     for n in row[3] if n.ask == ask_id and n.who == anchor), {})

    @staticmethod
    def _live_exp(row: tuple[int, float, str, AskRecord]) -> float:
        """When a record runs out: its `exp`, but never later than ASK_VALID_SEC after the
        server stored it (the agent's own clock is not trusted)."""
        return min(row[3].exp, row[1] + natsbus.ASK_VALID_SEC)

    def _ask_exp(self, agent: str, row: tuple[int, float, str, AskRecord]) -> float:
        """`_live_exp`; for an agent `away` (#1547) the record stands until its newest ask is
        24 h old, by the asked time and at most by the time the server stored it."""
        live = self._live_exp(row)
        if not row[3].asks or not self.away(agent):
            return live
        newest = max(ask.asked for ask in row[3].asks)
        return max(live, min(float(newest), row[1]) + ASK_EXPIRED_SEC)

    def record_mark(self, agent: str) -> tuple[int, float] | None:
        """Which ask record of `agent` is held, by its stream sequence and server time; None for none."""
        row = self._asks.get(agent)
        return None if row is None else (row[0], row[1])

    def _shown_asks(self, agent: str, row: tuple[int, float, str, AskRecord]
                    ) -> tuple[natsbus.OpenAsk, ...]:
        """The record's asks; of a record kept past its live `exp` (#1547) only the open ones under 24 h
        that somebody can still answer here (not free text, not a held foreign request's, none without an
        `answer_grace` and a last attestation): only the host's last record says which asks are open,
        never ASKCARDS."""
        if self._live_exp(row) > self.server_now:
            return tuple(row[3].asks)
        now = self.server_now
        if self._answer_attestation(agent) is None:
            return ()
        return tuple(a for a in row[3].asks
                     if not a.answered and now - a.asked < ASK_EXPIRED_SEC and self.reachable(agent, a))

    def _fresh_attestation(self, agent: str) -> Attestation | None:
        att = self._attests.get(agent)
        return att[2] if att and att[2].exp > self.server_now else None

    def gets_remarks(self, agent: str) -> bool:
        """Whether a remark reaches `agent` now: the login service says its consumers carry them (#770)."""
        att = self._fresh_attestation(agent)
        return att is not None and att.remarks

    def _answer_attestation(self, agent: str) -> Attestation | None:
        """Who may answer `agent`'s asks: its fresh attestation; for an agent `away` (#1547) its
        last one from before the end, until a newer one comes and at most `answer_grace` past its
        `exp` (the login's own record's word). The host judges trust again when it reads the
        answer back (RT-6.65)."""
        att = self._fresh_attestation(agent)
        if att is not None or not self.away(agent):
            return att
        row = self._attests.get(agent)
        return row[2] if row and row[2].exp + self.answer_grace > self.server_now else None

    def _may_answer(self, agent: str, anchor: str | None) -> bool:
        """`anchor` is the owner or a trusted person by `_answer_attestation`."""
        att = self._answer_attestation(agent)
        if att is None or not anchor or anchor == natsbus.NO_OWNER:
            return False
        return anchor in {owner_token(a) for a in [att.owner_anchor, *(a for a, _n in att.trusted)]}

    def reachable(self, agent: str, ask: natsbus.OpenAsk) -> bool:
        """An answer to `ask` reaches `agent`: it runs, or it is `away` (#1547) and the ask takes
        a choice, never free text (answers.free_text; told by the full card where one is read: a `cut`
        record lists no answers, so without the card it is unknown, not free text), is no held foreign request's (ADR-045; the
        host keeps none at its bye), and the login's own record grants an `answer_grace` (none or
        0: no answer to an ended agent)."""
        if not self._offline(agent):
            return True
        if self.answer_grace <= 0 or not self.away(agent):
            return False
        whole = self.full_card(agent, ask)
        shown = ask if whole is None else whole
        unknown = whole is None and ask.cut
        return not foreign.is_marked(shown) and (unknown or not answers.free_text(shown))

    def own(self, anchor: str | None) -> set[str]:
        """The agents whose fresh attestation names `anchor` as owner: the "Mine" of the
        agents list (#283). Without the anchor, none."""
        if not anchor or anchor == natsbus.NO_OWNER:
            return set()
        out = set()
        for agent in self._attests:
            att = self._fresh_attestation(agent)
            if att and anchor == owner_token(att.owner_anchor):
                out.add(agent)
        return out

    def _machine_of(self, agent: str, anchor: str | None) -> dict[str, str | None]:
        """The card's machine fields (#1623): `machine`, the name the agent's record states,
        None without one (an older MCP server: unknown, never guessed) or once a newer record
        removed it, and `machineOwner`, the person id of the record's owner where an
        attestation proves it, else None. Display only. The last attestation counts, an
        expired one too, so the card keeps the machine of a group that failed: `own` (the "Mine"
        scope) asks for a fresh one, this does not. An operator's view shows every record; a member's view (``presence_only``) shows
        their own agents alone, strictly: the record's owner token and that attestation both
        name them, and any other agent's card gets neither key."""
        row = self._machines.get(agent)
        att = self._attests.get(agent)
        named = owner_token(att[2].owner_anchor) if att else natsbus.NO_OWNER
        if self.presence_only and (named == natsbus.NO_OWNER or named != anchor
                                   or (row is not None and row[3] != anchor)):
            return {}
        if row is None or not row[2]:
            return {"machine": None, "machineOwner": None}
        proven = row[3] == named != natsbus.NO_OWNER
        return {"machine": row[2], "machineOwner": person_id(named) if proven else None}

    def answer_homes(self, anchor: str | None) -> set[str]:
        """The homes the fresh attestations name of the agents that are ``anchor``'s or trust
        them (#1349): the login service's word alone, never a presence, claim or ask record."""
        return {self._answer_home(agent, anchor) for agent in self._attests} - {""}

    def delivered_home(self, subject: str, anchor: str | None) -> str:
        """``answer_homes``' word on one delivery: the home of the agent whose attestation
        `subject` is, "" for any other delivery or an agent that is nothing to ``anchor``."""
        t = subject.split(".")
        if len(t) != 4 or t[1] != "attest":
            return ""
        return self._answer_home(t[2], anchor)

    def _answer_home(self, agent: str, anchor: str | None) -> str:
        att = self._fresh_attestation(agent)
        if att is None:
            return ""
        people = {owner_token(a) for a in [att.owner_anchor, *(a for a, _n in att.trusted)]}
        return (att.home or "") if anchor in people - {natsbus.NO_OWNER} else ""

    def own_or_trusted(self, anchor: str | None) -> set[str]:
        """The agents whose fresh attestation (the login service's record, RT-6.41)
        names `anchor` — the operator's anchor in subject form, as `asks` takes it —
        as owner or trusted: the check of "may answer", and the only agents
        `/v1/agent-stats` gives a row (ADR-015 point 15, RT-6.43 step 8). Without
        the anchor, or for an agent without a fresh attestation, none: no row is
        the safe default."""
        if not anchor or anchor == natsbus.NO_OWNER:
            return set()
        out = set()
        for agent in self._attests:
            att = self._fresh_attestation(agent)
            people = [att.owner_anchor, *(a for a, _n in att.trusted)] if att else []
            if anchor in {owner_token(a) for a in people}:
                out.add(agent)
        return out

    def on_notice(self, subject: str, data: bytes, headers: dict[str, str] | None,
                  reply: str | None, consumer: str, anew: bool = False) -> bool:
        """One delivery of the login's notices consumer (RT-6.34): ``True`` when the open
        notices changed. ``$KV.BUS_NOTICES.<anchor key>.<key>``, read strictly
        (``notices.decode_record``); an open record is kept until its exp, a confirmed one,
        a delete (one dropped at the cap) or one past its exp is removed: "Seen" in one
        browser is gone in every browser of that owner. A record outside the rules is
        dropped, counted; one of another anchor is kept here and dropped by ``notices()``."""
        ack = parse_ack(reply, notices.STREAM, consumer)
        if ack is None:
            return False
        self.last_delivery_at = time.monotonic()
        self._see(ack.time)
        if anew:
            # the consumer made anew (a reconnect): it delivers every record again
            self._forget_notices()
        t = subject.split(".")
        op = (headers or {}).get("KV-Operation", "")
        try:
            _notice_subject(t)
            owner, key = t[2], t[3]
            if op in ("DEL", "PURGE"):
                return self._drop_notice(key, confirmed=True)
            if op:
                raise ValueError("an unknown operation")
            record = notices.decode_record(data, key)
        except ValueError:
            return self._notice_dropped()
        return self._keep_notice(key, owner, record)

    def _notice_dropped(self) -> bool:
        """A record outside the rules: counted, warned, and no change (RT-6.34)."""
        if self.count is not None:
            self.count()
        log.warning("console: a theft notice dropped: not a record of the notices bucket")
        return False

    def _keep_notice(self, key: str, owner: str, record: notices.NoticeRecord) -> bool:
        """An open record kept until its exp or its owner's word; over the cap the oldest
        ``iat`` goes (RT-6.34). ``True`` when the open notices changed."""
        if record.state != "open" or record.exp <= self.server_now:
            return self._drop_notice(key, confirmed=record.state != "open")
        self._confirmed.pop(key, None)
        self._rebuilding.pop(key, None)
        self._notices[key] = (owner, record)
        while len(self._notices) > NOTICE_MAX:
            del self._notices[min(self._notices, key=lambda k: self._notices[k][1].iat)]
        return True

    def _drop_notice(self, key: str, confirmed: bool) -> bool:
        """Remove a notice; `confirmed` when the server said so. True when an open one went."""
        if confirmed:
            self._confirmed[key] = None
            while len(self._confirmed) > NOTICE_MAX:
                del self._confirmed[next(iter(self._confirmed))]
        self._rebuilding.pop(key, None)
        return self._notices.pop(key, None) is not None

    def notice_confirmed(self, key: str) -> bool:
        """Whether a confirmed record or a delete for key was delivered."""
        return key in self._confirmed

    def _own_notices(self, anchor: str | None) -> dict[str, notices.NoticeRecord]:
        """The open notices of the operator's anchor (subject form); one of another anchor is
        dropped, counted: the login service's filter delivers none."""
        want = notices.anchor_key(anchor) if anchor else None
        if want is None:
            return {}
        now = self.server_now
        for key, (owner, _r) in list(self._notices.items()):
            if owner != want:
                del self._notices[key]
                if self.count is not None:
                    self.count()
                log.warning("console: a theft notice for another owner dropped")
        return {k: r for k, (_o, r) in self._notices.items() if r.exp > now}

    def notice_open(self, anchor: str | None, key: str) -> bool:
        """Whether key is an open notice of the operator's own anchor."""
        return key in self._own_notices(anchor)

    def open_notice_keys(self, anchor: str | None) -> list[str]:
        """The keys of the operator's open notices, oldest first (what "Seen all" confirms)."""
        own = self._own_notices(anchor)
        return [k for k, _r in sorted(own.items(), key=lambda kv: kv[1].iat)]

    def _rebuilding_keys(self, anchor: str | None) -> list[str]:
        want = notices.anchor_key(anchor) if anchor else None
        now = self.server_now
        return [k for k, (owner, r) in self._rebuilding.items() if owner == want and r.exp > now]

    def notice_confirmable(self, anchor: str | None, key: str) -> bool:
        """Whether key is an open notice of the operator's own anchor, or was one when the view
        was cleared and has not come again yet."""
        return self.notice_open(anchor, key) or key in self._rebuilding_keys(anchor)

    def confirmable_notice_keys(self, anchor: str | None) -> list[str]:
        """What "Seen all" confirms: those not read again yet, then the open ones."""
        return self._rebuilding_keys(anchor) + self.open_notice_keys(anchor)

    def notices(self, anchor: str | None) -> list[dict[str, Any]]:
        """The theft notices for the operator (RT-6.34, the ADR-015 addition of 2026-11-29),
        newest first: the open records of the operator's own anchor (subject form, from the
        login's own record; none before it came). Each row names its key (`id`, what "Seen"
        sends), the agent, what was used (`session`, `host_key`) and how (`copied`, `moved`),
        its times in ms and `state` `unconfirmed`; never the session id or the network."""
        own = self._own_notices(anchor)
        return [{"id": key, "agent": r.agent or None, "kind": r.kind, "verdict": r.verdict,
                 "at": r.iat * 1000, "exp": r.exp * 1000, "state": "unconfirmed"}
                for key, r in sorted(own.items(), key=lambda kv: -kv[1].iat)]

    def owner_of(self, agent: str) -> tuple[str, str]:
        """(the owner's anchor token, the owner's name): as the fresh attestation names
        them, else the presence subject's owner token with its name read back (RT-6.37
        step 1); NO_OWNER when neither names one."""
        record = self._fresh_attestation(agent)
        if record:
            # an attestation's anchor is in name form ("." kept), the login's own
            # record's in subject form ("." as "~"): the token is what both share
            return owner_token(record.owner_anchor), record.owner_name
        name = self._owners.get(agent, "")
        return owner_token(name), name

    def graph(self, anchor: str | None = None,
              allowed: Collection[str] | None = None) -> dict[str, Any]:
        """`/v1/graph` (#353, RT-6.43 step 12): the agents of the list's scope as a graph. Nodes: the agents
        of `allowed` (the scope's names, as `/v1/groups` takes them: Fleet.own,
        Fleet.own_or_trusted, None for everyone), their owners (as attested) and the channels
        they are members of; edges: each agent's owner (`trusts`), its home (`coordinates`)
        and its guest channels (`guest`). A person or channel without an agent of the scope
        is left out, so the graph never names more of another owner's agents than the list
        does.

        `anchor`: the operator's, from the login's own record (RT-6.43 step 2), never a
        value the browser sends. The person node it names is marked `you` (ADR-015
        point 7), matched by anchor, so two people of one name stay apart.

        Node ids carry their kind, so no two kinds can meet: `agent:<name>`,
        `channel:<name>` and `person:<opaque>` (`person_id`, a keyed hash of the
        anchor token: no owner's anchor leaves the server, the label is the name the
        cards show as `for`); an edge's id is `<kind>:<from>-><to>`, so a channel
        named `owner` is no edge's twin."""
        shown = [a for a in self.agents() if allowed is None or a in allowed]
        in_scope = set(shown)
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, str]] = []

        def edge(kind: str, src: str, dst: str) -> None:
            edges.append({"id": f"{kind}:{src}->{dst}", "from": src, "to": dst, "kind": kind})

        people = self._graph_people(shown, edge)
        me = anchor or ""
        self._graph_person_nodes(people, me, nodes)
        self._graph_channel_nodes(in_scope, nodes, edge)
        self._graph_agent_nodes(shown, nodes)
        return {"nodes": nodes, "edges": edges}

    def _graph_people(self, shown: list[str],
                      edge: Callable[[str, str, str], None]) -> dict[str, str]:
        """The shown agents' owners, as anchor token -> shown name, with each agent's
        `trusts` edge."""
        # anchor token -> the name it is shown under: the anchor is the identity
        # (RT-6.41), the name only labels the node, so two people of one name stay
        # two nodes. An owner without an attestation is the presence subject's
        # owner token, its name read back (RT-6.37 step 1).
        people: dict[str, str] = {}
        for agent in shown:
            token, name = self.owner_of(agent)
            if token != natsbus.NO_OWNER:
                people.setdefault(token, name)
                edge("trusts", f"agent:{agent}", person_id(token))
        return people

    def _graph_person_nodes(self, people: dict[str, str], me: str,
                            nodes: list[dict[str, Any]]) -> None:
        """The person nodes, the operator's own marked `you` (ADR-015 point 7), matched
        by anchor token."""
        for token, name in people.items():
            person: dict[str, Any] = {"id": person_id(token), "kind": "person", "label": name}
            if me and token == me:
                person["you"] = True
            nodes.append(person)

    def _graph_channel_nodes(self, in_scope: set[str], nodes: list[dict[str, Any]],
                             edge: Callable[[str, str, str], None]) -> None:
        """The channel nodes that hold an agent of the scope, and each member's
        `coordinates` (its home) or `guest` edge."""
        for channel in self.channels():
            members = [a for a in sorted(self._members.get(channel, {})) if a in in_scope]
            if not members:
                continue  # no agent of the scope there: the channel is not shown
            nodes.append({"id": f"channel:{channel}", "kind": "channel", "label": channel})
            for agent in members:
                edge("coordinates" if self.home_of(agent) == channel else "guest",
                     f"agent:{agent}", f"channel:{channel}")

    def _graph_agent_nodes(self, shown: list[str], nodes: list[dict[str, Any]]) -> None:
        """The agent nodes, each with its shown name, state and crown mark."""
        for agent in shown:
            node: dict[str, Any] = {"id": f"agent:{agent}", "kind": "agent",
                                    "label": self.shown_name(agent),
                                    "state": self.state_of(agent)}
            if any(self.holder_of(ch) == agent for ch in self._claims):
                node["crown"] = True
            nodes.append(node)

    def asks(self, anchor: str | None = None) -> list[dict[str, Any]]:
        """The open asks of every fresh record, as `/v1/asks` rows (the ADR's spellings).
        `anchor`: the operator's anchor in subject form, as the login's own record of the
        operator's NATS credential gives it (points 1 to 6 of the addition); never derived from a login name
        (point 4). Without it "for me" and "may answer" are None (n/a) and mark nothing. With
        it: "for me" when the asked human is that anchor, "may answer" when the asking
        agent's attestation names it as owner or trusted; `expired` after
        24 h without an answer (a hint: the asking server decides), `answered` at any age;
        `agent_gone` when its presence is not fresh.
        Read-only: no answer, no thread text. The title is plain text, control and direction
        characters stripped. An ask over NATS (plan B piece 6) is a row like any other, its
        `id` and `thread_id` its NATS post id `n1:<home>:<n>`, under the same rule (#380)."""
        me = anchor
        now = self.server_now
        rows: list[dict[str, Any]] = []
        for agent, row in sorted(self._asks.items()):
            rows.extend(self._ask_rows_of(agent, row, me, now))
        return self._ranked(rows)

    def _ask_rows_of(self, agent: str, row: tuple[int, float, str, AskRecord],
                     me: str | None, now: float) -> list[dict[str, Any]]:
        """The rows of one agent's ask record: none past its exp; each shown ask's row,
        with the answer card and the foreign block only where the operator may answer."""
        home = row[2]
        if self._ask_exp(agent, row) <= now:
            return []
        att = self._answer_attestation(agent)
        people = ([(att.owner_anchor, att.owner_name), *att.trusted] if att else [])
        names = {owner_token(anchor): named for anchor, named in people}
        gone = self.state_of(agent) == "offline"
        repo, owner = self._ask_group(agent, att)
        rows: list[dict[str, Any]] = []
        for ask in self._shown_asks(agent, row):
            rows.append(self._ask_row(agent, home, ask, names, me, gone, repo, owner))
            # The card only for the asked human and those the asking agent trusts (the
            # owner's decision of 2026-11-28, ADR-015): both need the operator's own
            # anchor named by the agent's attestation; everyone else, and every reader
            # before that anchor is known, gets the title alone and no `card` key.
            if rows[-1]["for_me"] is True or rows[-1]["may_answer"] is True:
                rows[-1]["card"] = self._answer_card(agent, home, ask, rows[-1])
                self._foreign(agent, ask, rows[-1], me)
                # #1881: after `_foreign`, which may take the answer right away (ADR-045): the note
                # goes only where the row's person may answer the ask
                rows[-1].update(self._refusal(agent, ask.mm, me, rows[-1]["may_answer"] is True))
        return rows

    def _ask_row(self, agent: str, home: str, ask: natsbus.OpenAsk, names: dict[str, str],
                 me: str | None, gone: bool, repo: str | None,
                 owner: str | None) -> dict[str, Any]:
        """One `/v1/asks` row (the ADR's spellings): the ask's id and kind, the asking
        agent's names and home, the human it asks as the attestation names them, its
        times and end word, and whether the operator's anchor is asked or may answer."""
        human = None if ask.human == natsbus.NO_OWNER else ask.human
        return {
            "id": ask.mm,
            "by": agent,
            "display_name": self.shown_name(agent),
            "alias": self.alias_of(agent),  # #522: "" for none
            "home": home,
            "repo": repo,
            "owner": owner,
            "kind": ask.kind,
            "human": names.get(human, human) if human else None,
            "need": card_text(ask.title, natsbus.ASK_TITLE_MAX) or "",
            "at": ask.asked * 1000,
            "end": ("answered" if ask.answered
                    else "expired" if self._too_late(ask) else "open"),
            # the anchor must also be one the asking agent's attestation names
            "for_me": (human == me and me in names) if me else None,
            "may_answer": (me in names) if me else None,
            "agent_gone": gone,
            "thread_id": ask.mm,
            **self._unsigned_reaction(agent, ask.mm),  # #1265: only where there is one
        }

    def _ranked(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The rows as the page lists them, "for me" first and then by age, each with its `sent`."""
        for row in rows:
            self._mark_sent(row)
        return sorted(rows, key=lambda r: (not r["for_me"], r["at"]))

    def remark_in_time(self, ask: natsbus.OpenAsk) -> bool:
        """Whether the age of `ask` lets it take a remark (remarks.EXPIRED_TAKES_REMARK)."""
        return remarks.EXPIRED_TAKES_REMARK or not self._too_late(ask)

    def _mark_sent(self, row: dict[str, Any]) -> None:
        """An ended agent's row (#1547): `sent` with the choice this login sent it. It holds for the record it
        was sent for alone (a newer one: the agent ran again and the ask stayed open) and, for a signed
        approval, until its `exp`; after either the person may answer anew."""
        sent = self.sent_answers.get(row["id"])
        if sent is None:
            return
        if sent.mark != self.record_mark(row["by"]) or self.server_now >= sent.until:
            del self.sent_answers[row["id"]]
        elif row["agent_gone"]:
            row["sent"] = sent.choice

    def _too_late(self, ask: natsbus.OpenAsk) -> bool:
        """Whether `ask` is past its 24 h, answered or not: no answer to it approves anything."""
        return self.server_now - ask.asked >= ASK_EXPIRED_SEC

    def _foreign(self, agent: str, ask: natsbus.OpenAsk, row: dict[str, Any], me: str | None) -> None:
        """The server's ask about a foreign request (ADR-045): the owner of the asked agent alone
        answers it here, with the row's `foreign` block."""
        whole = self.full_card(agent, ask)
        if not foreign.is_marked(ask if whole is None else whole):
            return
        own = self.own(me)
        if me is None or agent not in own:
            row["may_answer"] = False
            row["card"]["console_answer"] = False
            return
        known = max((self._foreign_iat.get(a, 0) for a in own), default=0)
        got = None if whole is None else foreign.block(whole, self._fresh_attestation, me, known)
        if got:
            row["foreign"] = got

    def _ask_group(self, agent: str, att: Attestation | None) -> tuple[str | None, str | None]:
        """What the Asks page groups an agent's asks by beside the home (#800): the repository
        its presence states (its own word, as on its card) and its attested owner; None for none."""
        repo = self._cards.get(agent, PresenceCard()).project or None
        return repo, (att.owner_name or None) if att else None

    def _answer_card(self, agent: str, home: str, ask: natsbus.OpenAsk,
                     row: dict[str, Any]) -> dict[str, Any]:
        """The card `/v1/asks` hands, with what a console answer needs (RT-6.43 step 14): the
        card's hash, `cut`, and whether the buttons may show — an ask over NATS, its whole
        wording in the record, open, of a reachable agent whose release reads answers. A
        hint for the page; the route checks it all again."""
        whole = self.full_card(agent, ask) if ask.mm.startswith(f"n1:{home}:") else None
        card = (_card(foreign.shown(ask)) if whole is None
                else _card(foreign.shown(whole), chosen=ask.chosen))
        card["sha256"] = answers.card_sha256(ask, whole)
        card["cut"] = ask.cut
        card.update(self._class_keys(agent, ask, whole))
        if whole is not None:
            card["full"] = True    # no key otherwise: the record's own wording, as before
            # the title too: the v2 hash covers the whole one, so the row shows the whole one
            row["need"] = card_text(whole.title, natsbus.ASK_CARD_TEXT_MAX) or row["need"]
        in_home = self.answers_in(agent, home)
        if not in_home:
            card["outside_home"] = True   # no key otherwise: the page says where to answer
        card["console_answer"] = (
            in_home and ask.mm.startswith(f"n1:{home}:") and (not ask.cut or whole is not None)
            and self.reachable(agent, ask)
            and not self._too_late(ask) and answers.release_answers(self.release_of(agent))
            and self.holders(ask.mm) == [agent])
        card["console_remark"] = self._takes_remark(agent, home, ask, whole, row["agent_gone"])
        return card

    def _takes_remark(self, agent: str, home: str, ask: natsbus.OpenAsk,
                      whole: natsbus.OpenAsk | None, gone: bool) -> bool:
        """Whether a console remark can reach `ask` (RT-6.43 step 14, ADR-031): as
        `console_answer`, without what only an answer needs (the whole wording, 24 h), and never
        on an ask the agent's server posted itself."""
        return (self.answers_in(agent, home) and ask.mm.startswith(f"n1:{home}:") and not gone
                and self.remark_in_time(ask)
                and self.gets_remarks(agent) and remarks.release_remarks(self.release_of(agent))
                and not remarks.host_ask(whole or ask) and self.holders(ask.mm) == [agent])

    def full_card(self, agent: str, ask: natsbus.OpenAsk) -> natsbus.OpenAsk | None:
        """The full card of `ask`, an ask of `agent`'s fresh record (#667): the card book's, when
        its mm, kind and asked are the record ask's and the agent's release takes v2 hashes;
        else None (the record's wording, the v1 hash)."""
        parts = ask.mm.split(":")
        if (self.card_lookup is None or len(parts) != 3 or parts[0] != "n1"
                or not parts[2].isascii() or not parts[2].isdigit() or len(parts[2]) > 18
                or not answers.release_full_cards(self.release_of(agent))):
            return None
        got = self.card_lookup(parts[1], agent, int(parts[2]))
        if got is None or (got.mm, got.kind, got.asked) != (ask.mm, ask.kind, ask.asked):
            return None
        return got

    def _class_keys(self, agent: str, ask: natsbus.OpenAsk,
                    whole: natsbus.OpenAsk | None) -> dict[str, Any]:
        """What a card says of the ask's class: of a classed ask (card v3, ADR-021) what a signed
        approval binds (RT-6.56 step 1), the asking session's NATS name included; `class_pending`
        while the class is not known (the page holds its yes back, #1767); else no key."""
        if whole is not None and whole.cls:
            return {"class": whole.cls, "action": whole.action, "object": whole.object,
                    "scope": whole.scope, "agent": agent}
        return {"class_pending": True} if self.class_pending(agent, ask, whole) else {}

    def class_pending(self, agent: str, ask: natsbus.OpenAsk,
                      whole: natsbus.OpenAsk | None) -> bool:
        """Whether `ask` may have a class the console does not know yet (#1767): no full card of it
        (`whole`) is read, and its agent's release classes its asks. The record carries no class,
        so only the card tells; a question is never of class `effect` or `host`. No time limit: an
        ask whose card never comes keeps its yes back until it ends."""
        return (whole is None and ask.kind != "question"
                and answers.release_classes(self.release_of(agent)))

    def answers_in(self, agent: str, home: str) -> bool:
        """Whether a console answer can reach `agent`'s ask filed in `home`: only in the home its
        fresh attestation states (RT-6.41), the one the login service's trust index lists for
        it and so the only one a person's credential may answer in (`indexTrust`, RT-6.43 step
        2). An ask the agent posted in the lobby or a guest channel is answered in the chat:
        NATS would refuse the answer (the lab of 2026-12-15, n1:ai-agent-bus-dev:22740)."""
        att = self._answer_attestation(agent)
        return att is not None and bool(att.home) and att.home == home

    def verdict_home(self, agent: str, anchor: str | None) -> str:
        """The home a console verdict to `agent`'s permission prompt goes to (#1380): the one its
        fresh attestation states, when that names `anchor` as its OWNER (a trusted person answers
        no prompt); else ""."""
        att = self._fresh_attestation(agent)
        if att is None or agent not in self.own(anchor):
            return ""
        return att.home or ""

    def _answerable_by(self, anchor: str, agent: str, asks: tuple[natsbus.OpenAsk, ...]
                       ) -> tuple[natsbus.OpenAsk, ...]:
        """Those of `asks` `anchor` may answer: the server's ask about a foreign request is its owner's
        alone (ADR-045)."""
        if agent in self.own(anchor):
            return asks
        return tuple(a for a in asks if not foreign.is_marked(a))

    def answer_target(self, anchor: str | None, ask_id: str
                      ) -> tuple[str, natsbus.OpenAsk] | None:
        """The ask a console answer names (RT-6.43 step 14): (the asking agent, its open ask)
        when `ask_id` is an open ask over NATS of a fresh record, filed in the ask's own home,
        that home the agent's attested one (answers_in), and the agent's fresh attestation
        names `anchor` (the operator's, from the login's
        own record) as owner or trusted: the "may answer" of `/v1/asks`. None for anything
        else, a stranger's look at another owner's ask included, so a refusal tells nothing
        `/v1/asks` does not."""
        if not anchor or anchor == natsbus.NO_OWNER:
            return None
        now = self.server_now
        for agent, row in self._asks.items():
            home = row[2]
            if not self._may_answer(agent, anchor) or self._ask_exp(agent, row) <= now:
                continue
            for ask in self._answerable_by(anchor, agent, self._shown_asks(agent, row)):
                if (ask.mm == ask_id and ask_id.startswith(f"n1:{home}:")
                        and self.answers_in(agent, home)):
                    return agent, ask
        return None

    def holders(self, ask_id: str) -> list[str]:
        """Every agent whose fresh record, filed in the ask's own home, lists `ask_id` (any
        reader's view, trusted or not). More than one: some record claims another agent's
        ask, so the console answers it from nowhere (a 409; the person answers in the chat):
        an agent could otherwise shadow an honest one's ask with its own wording (RT-6.43
        step 14). Only an agent that may file a record in that home (a member, by its
        presence right) can switch an ask's console answer off this way; the decoder already
        keeps a record to its own home's ids, and this checks the home again."""
        now = self.server_now
        return sorted(agent for agent, row in self._asks.items()
                      if ask_id.startswith(f"n1:{row[2]}:") and self._ask_exp(agent, row) > now
                      and any(a.mm == ask_id for a in self._shown_asks(agent, row)))

    def open_ask(self, agent: str, ask_id: str) -> natsbus.OpenAsk | None:
        """`agent`'s own fresh record's ask `ask_id`, None when it lists none."""
        row = self._asks.get(agent)
        if row is None or self._ask_exp(agent, row) <= self.server_now:
            return None
        return next((a for a in self._shown_asks(agent, row) if a.mm == ask_id), None)

    def release_of(self, agent: str) -> str:
        """The release version an agent's presence states, "" for none."""
        return release.from_status(self._cards.get(agent, PresenceCard()).release or "").get(
            "version", "")


def _notice_subject(t: list[str]) -> None:
    """The subject's shape or ValueError: ``$KV.<bucket>.<owner hex>.<key>`` (RT-6.34)."""
    if (len(t) != 4 or t[0] != "$KV" or t[1] != notices.BUCKET
            or not notices.HEX_RE.fullmatch(t[2]) or not notices.KEY_RE.fullmatch(t[3])):
        raise ValueError("not a notice's subject")


def _card(ask: natsbus.OpenAsk, chosen: str | None = None) -> dict[str, Any]:
    """An ask's card as `/v1/asks` hands it to whom it may see it: plain text, cleaned again
    (control and direction characters out; the texts keep their line breaks), "" for a part
    the ask has none of, `answers` in the order it was posted with ([] for none), `chosen`
    the one a trusted human's reaction picked (None for none or a reply)."""
    # a full card (chosen given: the record's) is cleaned with the whole-card bound, not the record's
    big = natsbus.ASK_CARD_TEXT_MAX
    lim = (natsbus.ASK_CONTEXT_MAX, natsbus.ASK_RECOMMENDATION_MAX, natsbus.ASK_WHERE_MAX,
           natsbus.ASK_DECISION_MAX) if chosen is None else (big, big, big, big)
    answers = [card_text(a, natsbus.ASK_ANSWER_MAX) or "" for a in ask.answers]
    chosen = card_text(ask.chosen if chosen is None else chosen, natsbus.ASK_ANSWER_MAX) or None
    return {
        "context": card_block(ask.context, lim[0]) or "",
        "recommendation": card_block(ask.recommendation, lim[1]) or "",
        "where": card_text(ask.where, lim[2]) or "",
        "decision": card_block(ask.decision, lim[3]) or "",
        "answers": answers,
        "chosen": chosen if chosen in answers else None,
    }


# The name prefixes the list strips (CB_CONSOLE_NAME_PREFIXES, #467): an installation's
# bot username prefixes, set once at the start (set_name_prefixes); none by default, so a
# name is shown whole. The longest first, so a specific prefix wins over a shorter one.
_name_prefixes: tuple[str, ...] = ()


def set_name_prefixes(prefixes: Iterable[str]) -> None:
    """The prefixes `short_name` strips, from the settings (#467)."""
    global _name_prefixes
    _name_prefixes = tuple(sorted({p for p in prefixes if p}, key=len, reverse=True))


def short_name(name: str) -> str:
    """The list's short name: the id the harnesses use, without the first
    configured prefix it starts with (`display_name` on the wire); a name that is
    only a prefix, or starts with none, is shown whole."""
    for prefix in _name_prefixes:
        if name.startswith(prefix) and len(name) > len(prefix):
            return name[len(prefix):]
    return name
