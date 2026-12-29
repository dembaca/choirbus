"""The crown of a home over NATS (RT-6.38, ADR-014 point 16, lease.py, nats_port.py).

Unit tests on the fake bus of test_nats_port.py and a fake chat: the claims and their
candidates, the view and when it is unknown, the mirror without the receipt marker, no
Mattermost election in the home, `coordinator` (who, take, release, tick, the self-yield),
the roster through a proven link, a home without its NATS side, an ambiguous link tag, and
a guest home's roster without an election (#902).
"""

import asyncio
import dataclasses
import json
import logging
import time
from pathlib import Path
from typing import Any

import pytest
from fakes import BOT, WORK, FakeBus
from test_nats_port import ME as NAME_ME_SHORT  # noqa: F401 — the module's own name, unused here
from test_nats_port import FakeNats, make

from choirbus import (a2a, compose, crownlog, debug, identity, lease, natsbus, owners, receipt, server, stats, turnend,
                      unanswered, usage)
from choirbus.buserror import BusRuntimeError
from choirbus.model import ChannelUser, Mark, Post, Reaction, StatusMark
from choirbus.nats_port import NatsPort

HOME = "home"
HUMAN = "h" * 26
NAME_ME = "u" * 25   # this session's NATS name (its bot is BOT)
NAME_A = "a" * 25
NAME_B = "b" * 25
BOT_A, BOT_B, BOT_C = "1" * 26, "2" * 26, "3" * 26
TAG = {n: n[-26:][:16] for n in (NAME_ME, NAME_A, NAME_B)}
CROWN = a2a.status_emoji(StatusMark.COORDINATOR)
PREFIX = "mm-"  # the bridge's bot prefix in the home: a linked agent's bot is PREFIX + its NATS name
ACCOUNT = "acct-"  # + an owner anchor: the one Mattermost account bound to it (NatsPort.owned_link)
OWNER = "alice"  # the owner of a name the test gives none (World.attest_all)


def _until(sec: int = 600) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + sec))


def bot(inner: FakeBus, uid: str, name: str, created: int, *, crown: bool = False, tag: str = "",
        marked: bool = False, state: str = "working", home: str = HOME, expires: int = 600) -> None:
    """A bot of the home with its status as a member of the chat fake (no roster reads it: the
    roster comes from NATS alone, #1548)."""
    head = "coordinator · " if crown else ""
    text = (f"{head}{state}" + (f" · {lease.RECEIPT_MARK}" if marked else "")
            + (f" · ⇄{tag}" if tag else "") + f" · ~{home}")
    emoji = CROWN if crown else a2a.status_emoji(StatusMark.WORKING)
    status = {"emoji": emoji, "text": text, "duration": "date_and_time", "expires_at": _until(expires)}
    inner.members = [m for m in inner.members if m.id != uid] + [
        ChannelUser(uid, name, created, custom_status=status)]
    inner.presence[uid] = "online"


def claimant(fake: FakeNats, name: str, seq: int, *, member: bool = True, owner: str = "",
             bot_id: str = "", at: float | None = None) -> None:
    """A NATS name that is fresh, claimed the home's crown at `seq`, and (member) announced it."""
    fake.presence[name] = "online"
    fake.claims.setdefault(HOME, {})[name] = (seq, fake.server_now if at is None else at)
    if member:
        fake.members.add((HOME, name))
    if owner:
        fake.owners[name] = owner
    if bot_id:
        fake.bots[name] = bot_id


def _fill_in(fake: FakeNats) -> None:
    """What the NATS path reads of the bus now that every plan B piece is on (ADR-032) and the
    FakeNats does not have: the roster's members (piece 2), the channel record (piece 1), and
    nothing of the rest. Set only where the fake lacks it."""
    async def wait_channel_ids(timeout: float) -> dict[str, str]:
        return {HOME: WORK}

    async def publish_stats(body: bytes) -> None:
        return None

    shims: dict[str, Any] = {
        "member_names": lambda ch: sorted(n for c, n in fake.members if c == ch),
        "presence_soon": lambda: None,
        "channel_ids": lambda: {HOME: WORK},
        "wait_channel_ids": wait_channel_ids,
        "card_of": lambda agent: natsbus.PresenceCard(release="v0.131.0 plugin"),  # a renewal keeps its place (RT-6.38 step 1)
        "closed_homes": lambda: (),
        "bridge_pieces": lambda ch: frozenset(),
        "bot_record": lambda agent: natsbus.BotRecord(
            agent, fake.bots[agent], PREFIX + agent, ACCOUNT + fake.anchor_of(agent), fake.server_now + 3600)
            if fake.bots.get(agent) else None,
        "bot_records": dict,
        "asks_changed": lambda: None,
        "goal_record": lambda home: None,
        "notice_teller": lambda agent: agent,
        "publish_stats": publish_stats,
        "accounts_of": lambda anchor: [ACCOUNT + anchor] if anchor else [],
        "account_person": lambda account: None,
    }
    for name, shim in shims.items():
        if not hasattr(fake, name) or name in ("bot_record", "accounts_of"):  # the bridge's records of fake.bots
            setattr(fake, name, shim)
    fake.prefixes.setdefault(HOME, PREFIX)


class World:
    def __init__(self) -> None:
        self.port, self.inner, fake = make()
        assert fake is not None
        self.fake: FakeNats = fake
        fake.name = NAME_ME
        fake.server_now = 1_000_000.0
        self.inner.registrar.session = None  # no bot is registered (ADR-032): the key is the NATS name
        self.inner.token = None
        self.inner.channel = HOME
        bot(self.inner, BOT, "agent-me", 1000, tag=TAG[NAME_ME])
        lease.use_nats(HOME, self.port)
        stats.set_user(NAME_ME)  # the counters' and the crown log's key (identity.settle sets it)
        _fill_in(fake)

    def attest_all(self) -> None:
        """Plan B piece 4 is always on (ADR-032): the crown reads every claimant's login record.
        A name without a record of its own gets one that follows fake.owners (the anchor is the
        owner's name, trusting itself); a name without an owner is OWNER's."""
        fake = self.fake
        kept_att, kept_anchor = fake.attestation_of, fake.anchor_of

        def anchor_of(agent: str) -> str:
            return kept_anchor(agent) if agent in fake.attestations else (fake.owners.get(agent) or OWNER)

        def attestation_of(agent: str) -> natsbus.Attestation | None:
            if agent in fake.attestations:
                return kept_att(agent)
            o = anchor_of(agent)
            return natsbus.Attestation(o, o, ((o, o),), False, fake.server_now + 3600, home_owner=o)

        fake.anchor_of = anchor_of  # type: ignore[method-assign]
        fake.attestation_of = attestation_of  # type: ignore[method-assign]

    async def tick(self) -> str:
        return await lease.command(self.port, "tick")  # type: ignore[arg-type]

    async def prime(self) -> None:
        await self.port.prime()

    def view(self) -> lease.CrownView | None:
        return self.port.crown_view(HOME)

    def last_status(self) -> dict[str, str] | None:
        return self.inner.status


@pytest.fixture
async def w() -> World:
    world = World()
    world.attest_all()
    await world.prime()
    claimant(world.fake, NAME_ME, 5, bot_id=BOT)
    return world


# --- 1. candidates and claims ----------------------------------------------------------------------

async def test_a_member_claims_once_synced_and_again_at_23_hours_by_the_servers_clock(w: World) -> None:
    """RT-6.38 step 1: no claim before the bus is synced and the session is a member of its
    home; then once; again when its own claim is older than 23 h by the server's time."""
    w.fake.claims.clear()
    w.fake.synced = False
    w.fake.members.add((HOME, NAME_ME))
    await w.tick()
    assert w.fake.claimed_homes == []  # not synced
    w.fake.synced = True
    w.fake.members.discard((HOME, NAME_ME))
    await w.tick()
    assert w.fake.claimed_homes == []  # not a member of its home yet
    w.fake.members.add((HOME, NAME_ME))
    await w.tick()
    assert w.fake.claimed_homes == [HOME]
    seq0, at0 = w.fake.claims[HOME][NAME_ME]
    await w.tick()
    assert w.fake.claimed_homes == [HOME]  # a young claim stays
    w.fake.server_now += lease.CLAIM_RENEW_SEC - 10
    await w.tick()
    assert w.fake.claimed_homes == [HOME]
    w.fake.server_now += 20
    await w.tick()
    assert w.fake.claimed_homes == [HOME, HOME]  # older than 23 h: renewed
    # the local clock never counts: a claim is aged by the server's time only; the renewal keeps
    # the claim's place (RT-6.38 step 1, 0.131.0) and moves only the time it was seen
    seq, at = w.fake.claims[HOME][NAME_ME]
    assert (seq, at) == (seq0, at0) and w.fake.renewals == [at0]
    assert w.fake.claim_seen(HOME)[NAME_ME] == w.fake.server_now
    await w.tick()
    assert w.fake.claimed_homes == [HOME, HOME]  # the renewal made the claim young again


async def test_the_renewal_keeps_the_holders_place_and_a_yield_moves_it_behind(w: World) -> None:
    """RT-6.38 step 1 (0.131.0): the holder's 23 h renewal does not hand the crown to the next
    claim, it keeps its place in front of agent-a; a plain claim (a yield, a release) moves it
    behind. Before, every renewal rotated the crown and a release cascaded down the order."""
    await _two(w, me_first=True)
    await w.tick()
    assert w.view().holder == NAME_ME  # type: ignore[union-attr]
    w.fake.server_now += lease.CLAIM_RENEW_SEC + 1
    w.fake.presence[NAME_ME] = w.fake.presence[NAME_A] = "online"
    await w.tick()
    await w.tick()
    assert w.fake.renewals and w.view().holder == NAME_ME and lease.crown_held(NAME_ME)  # type: ignore[union-attr]
    assert w.view().candidates[:2] == (NAME_ME, NAME_A)  # type: ignore[union-attr]
    await lease._claim_again(w.port, HOME)  # type: ignore[arg-type]
    assert w.view().holder == NAME_A  # type: ignore[union-attr]


async def test_the_holder_is_the_lowest_claim_among_fresh_member_standing_peers(w: World) -> None:
    """RT-6.38 step 1: fresh presence, a member of the channel, a standing peer."""
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    for n in (NAME_ME, NAME_A, NAME_B):
        w.fake.owners[n] = "alice"
    w.inner.descriptions = {BOT: "for @alice · trusts @alice"}
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_B, 20, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="alice", member=False)  # a guest: never holds
    view = w.view()
    assert view is not None and view.holder == NAME_B and view.candidates == (NAME_B, NAME_ME)
    w.fake.members.add((HOME, NAME_A))
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    w.fake.presence[NAME_A] = "offline"  # no fresh presence
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    w.fake.presence[NAME_A] = "online"
    w.fake.claims[HOME].pop(NAME_A)  # no claim
    assert w.view().holder == NAME_B  # type: ignore[union-attr]


async def test_a_foreign_owner_holds_and_stops_nobody(w: World) -> None:
    """RT-6.53 steps 1 and 2 (ADR-030 points 1 and 2): an agent of another owner circle no
    longer stops the crown; the first claim holds for every server, and to this session it is
    the foreign holder (before ADR-030 nobody stood)."""
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="carol")  # another owner circle
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.candidates == (NAME_A, NAME_ME)
    assert view.holder_is == lease.HOLDER_FOREIGN and view.holder_owner == "carol" and view.why == ""


async def test_sessions_with_different_trust_see_one_holder(w: World) -> None:
    """RT-6.53 step 1 (ADR-030 point 1): no server's own trust enters who holds; only what the
    holder is for the session does (step 2)."""
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="carol")
    seen = []
    for mine, trusted in (("alice", "alice"), ("carol", "carol")):
        w.fake.owners[NAME_ME] = mine  # this session's own login record follows its owner
        w.inner.trusted = {HUMAN: trusted} if trusted else {}
        await w.prime()
        view = w.view()
        assert view is not None
        seen.append((view.holder, view.holder_is))
    assert seen == [(NAME_A, lease.HOLDER_FOREIGN), (NAME_A, lease.HOLDER_PEER)]


def test_the_holder_rule_by_itself() -> None:
    """RT-6.53 step 1: lease.holder_order. Passed over without a record, owners before
    owner-less claimants, claim order otherwise; `leads` (ADR-030's part C) comes first."""
    def o(owner: str) -> owners.Owner:
        return owners.Owner(owner=owner, trusts=frozenset({owner} if owner else set()), cut=False, by_anchor=True,
                            home_owner=owner)
    circles: dict[str, owners.Owner | None] = {"a": o(""), "b": None, "c": o("carol"), "d": o("alice")}
    got = lease.holder_order(["a", "b", "c", "d"], circles)
    assert got.ids == ["c", "d"] and got.passed == ("b",)
    assert lease.holder_order(["a", "b"], circles).ids == ["a"]  # nobody with an owner: the readable stand
    assert lease.holder_order(["b"], circles).ids == []
    assert lease.holder_order(["a", "b", "c", "d"], circles, leads=frozenset({"alice"})).ids == ["d", "c"]
    # ADR-030 part C (second amendment): by anchor only the home owner's claimants stand
    def of(owner: str, home_owner: str) -> owners.Owner:
        return owners.Owner(owner=owner, trusts=frozenset({owner}), cut=False, by_anchor=True, home_owner=home_owner)
    foreign_first = {"f": of("carol", "alice"), "g": of("alice", "alice"), "h": of("alice", "")}
    assert lease.holder_order(["f", "g"], foreign_first).ids == ["g"]  # the foreign claimant first never holds
    assert lease.holder_order(["f"], foreign_first).ids == []  # no owner's agent: no crown
    assert lease.holder_order(["h", "g"], foreign_first).ids == ["g"]  # a record stating no home owner never stands
    assert lease.holder_order(["h"], foreign_first).ids == []  # and where none does, nobody holds
    assert lease.holder_is("", "me", None, {"x"}, None) == ""
    assert lease.holder_is("me", "me", o("x"), {"x"}, frozenset({"x"})) == lease.HOLDER_SELF
    assert lease.holder_is("c", "me", o("x"), {"x"}, None) == lease.HOLDER_FOREIGN  # own anchors unread
    assert lease.holder_is("c", "me", o("carol"), set(), None) == lease.HOLDER_SPLIT_OFF  # no trusted humans
    assert lease.holder_is("c", "me", o("carol"), owners.NOBODY, frozenset({"x"})) == lease.HOLDER_FOREIGN  # in doubt


@pytest.mark.parametrize("why", ["unreadable", "no-account"])
async def test_trusted_humans_not_resolved_keep_another_owners_holder_foreign(
        w: World, monkeypatch: pytest.MonkeyPatch, why: str) -> None:
    """ADR-016, RT-6.38: MM_TRUSTED_HUMANS names alice, but the lookup resolves nobody
    (a 503, or a typo's 404): prime takes the configured names, never "none". The older claim
    of another owner holds for every server (RT-6.53 step 1), and to this session it is a
    foreign holder, never a peer (step 2)."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "alice")
    w.inner.trusted = {}
    if why == "unreadable":
        async def down() -> dict[str, str]:
            raise RuntimeError("503")
        monkeypatch.setattr(w.inner, "trusted_humans", down)
    await w.prime()
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="carol")
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.holder_is == lease.HOLDER_FOREIGN


async def test_trusted_humans_configured_by_id_alone_keep_another_owners_holder_foreign(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-016, RT-6.38: only MM_TRUSTED_HUMAN_USER_IDS is set and nothing resolves:
    prime is in doubt, never "none", so the holder of another owner is a foreign holder here
    (RT-6.53 step 2), never a peer and never "the owner split is off"."""
    monkeypatch.delenv("CB_TRUSTED_HUMANS", raising=False)
    monkeypatch.setenv("CB_MM_TRUSTED_HUMAN_USER_IDS", HUMAN)
    w.inner.trusted = {}
    await w.prime()
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="carol")
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.holder_is == lease.HOLDER_FOREIGN


PEERS = "alice"


# --- 2. crown_held: the file lease AND the NATS view ---------------------------------------------------

def _file_crown(sec: int = 600) -> None:
    lease._save_coord(NAME_ME, int(time.time()) + sec, 0, 0, WORK)


async def test_crown_held_is_the_file_lease_and_the_nats_view(w: World) -> None:
    """RT-6.38 step 2: the signature is kept; in a NATS home the view must say mine too."""
    claimant(w.fake, NAME_ME, 5)
    await lease.home_id(w.port)  # type: ignore[arg-type]
    assert w.view() is not None and w.view().mine  # type: ignore[union-attr]
    assert not lease.crown_held(NAME_ME)  # no file lease
    _file_crown()
    assert lease.crown_held(NAME_ME) and lease.crown_held(NAME_ME, WORK)
    claimant(w.fake, NAME_A, 1)  # another claim is lower: the view says not mine
    assert not lease.crown_held(NAME_ME)
    w.fake.claims[HOME].pop(NAME_A)
    assert lease.crown_held(NAME_ME)
    # another channel's id is no NATS home: only the file lease, as before
    assert not lease.crown_held(NAME_ME, "x" * 26)


@pytest.mark.parametrize("break_it", ["detached", "fatal", "disconnected", "unsynced", "names"])
async def test_an_unknown_view_is_neither_free_nor_mine(w: World, break_it: str) -> None:
    """RT-6.38 step 2: the view counts only with the bus attached, not fatal, connected and
    synced (and the trusted humans read); otherwise it is unknown, and a live file lease
    does not make the crown mine."""
    _file_crown()
    assert lease.crown_held(NAME_ME)
    if break_it == "detached":
        w.port._bus = None
    elif break_it == "fatal":
        w.port.fail("the credential names another agent")
    elif break_it == "disconnected":
        w.fake.connected = False
    elif break_it == "unsynced":
        w.fake.synced = False
    else:
        w.port._names = None
    assert w.port.crown_view(HOME) is None
    assert not lease.crown_held(NAME_ME)
    # and a tick decides nothing then: no claim, no yield, the lease runs out by itself
    claims = list(w.fake.claimed_homes)
    answer = await lease.command(w.port, "take")  # type: ignore[arg-type]
    if break_it == "detached":  # nothing beats without a bus: the answer says so, never an empty one
        assert answer == "pending: the NATS crown cannot be read now (no bus is attached to this session)"
    elif break_it not in ("fatal", "names"):  # (a command reads the trusted humans again)
        assert answer == "pending: the NATS crown cannot be read now"
    await w.tick()
    assert w.fake.claimed_homes == claims
    assert lease.crown_until(NAME_ME) > time.time()  # not dropped, not extended past its end


# --- 3. the mirror -------------------------------------------------------------------------------------

async def test_the_holder_mirrors_the_crown_without_the_receipt_marker(w: World) -> None:
    """RT-6.38 step 3: the crown lease (local time), extended by the beat while the view says
    mine; nobody claims it by receipts."""
    w.fake.members.add((HOME, NAME_ME))
    claimant(w.fake, NAME_ME, 5)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    assert abs(lease.crown_until(NAME_ME) - (time.time() + lease.crown_lease_sec())) < 5
    # the beat extends the mirror while the view says mine, and only then
    lease._save_coord(NAME_ME, int(time.time()) + 20, 0, 0, WORK)
    await lease.set_status(w.port, "renew")  # type: ignore[arg-type]
    assert lease.crown_until(NAME_ME) > time.time() + lease.crown_lease_sec() - 5
    claimant(w.fake, NAME_A, 1)  # another holds it now
    await lease.set_status(w.port, "renew")  # type: ignore[arg-type]
    assert lease.crown_until(NAME_ME) == 0


async def test_a_mirror_that_cannot_be_confirmed_runs_out_instead_of_being_extended(w: World) -> None:
    w.fake.members.add((HOME, NAME_ME))
    await w.tick()
    first = lease.crown_until(NAME_ME)
    assert first > 0
    w.fake.synced = False  # unknown
    lease._save_coord(NAME_ME, int(time.time()) + 30, 0, 0, WORK)
    end = lease.crown_until(NAME_ME)
    await lease.set_status(w.port, "renew")  # type: ignore[arg-type]
    assert lease.crown_until(NAME_ME) == end  # not extended


# --- 4. no Mattermost election ---------------------------------------------------------------------------

async def test_no_election_in_a_nats_home(w: World) -> None:
    """RT-6.38 step 4: no election: the tick of an agent with no claim does not elect itself."""
    bot(w.inner, BOT_A, "agent-a", 500, crown=True, marked=True, tag=TAG[NAME_A])  # an older marked 👑
    # the tick of an agent with no claim and no 👑 anywhere does not elect itself either
    w.inner.members = [m for m in w.inner.members if m.id != BOT_A]
    w.fake.claims.clear()
    w.fake.members.discard((HOME, NAME_ME))
    await w.tick()
    assert not lease.crown_held(NAME_ME) and lease.crown_until(NAME_ME) == 0


# --- 5. who, take, release, tick -------------------------------------------------------------------------

async def _two(w: World, *, me_first: bool) -> None:
    """This agent and agent-a both claimed; whoever has the lower sequence holds it."""
    w.fake.members.add((HOME, NAME_ME))
    w.inner.descriptions = {BOT: "for @alice · trusts @alice", BOT_A: "for @alice · trusts @alice"}
    claimant(w.fake, NAME_ME, 5 if me_first else 9, bot_id=BOT, owner="alice")
    claimant(w.fake, NAME_A, 9 if me_first else 5, bot_id=BOT_A, owner="alice")
    bot(w.inner, BOT_A, "agent-a", 2000, tag=TAG[NAME_A])
    bot(w.inner, BOT, "agent-me", 1000, tag=TAG[NAME_ME])


async def test_who_names_the_bot_linked_to_the_nats_holder(w: World) -> None:
    await _two(w, me_first=False)
    assert await lease.command(w.port, "who") == PREFIX + NAME_A  # type: ignore[arg-type]
    w.fake.bots.pop(NAME_A)  # no bridge bot: the NATS name
    assert await lease.command(w.port, "who") == NAME_A  # type: ignore[arg-type]
    w.fake.synced = False  # unknown
    assert await lease.command(w.port, "who") == ""  # type: ignore[arg-type]


async def test_take_is_taken_for_the_holder_and_pending_for_everyone_else(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await _two(w, me_first=False)
    out = await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert out.startswith(f"pending: @{PREFIX}{NAME_A} holds the crown over NATS") and "your take is marked" in out
    # RT-6.38 step 12: the take is marked on its own claim (it moves behind), once while pending
    assert not lease.crown_held(NAME_ME) and w.fake.claim_marks == [(True, "")]
    assert w.view().take_pending  # type: ignore[union-attr]
    await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert w.fake.claim_marks == [(True, "")]
    w.fake.server_now += natsbus.TAKE_PENDING_SEC  # a stale mark is marked again
    w.fake.presence[NAME_A] = "online"
    await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert w.fake.claim_marks == [(True, ""), (True, "")]
    w.fake.presence[NAME_A] = "offline"  # the holder is gone: the claim order hands it on
    assert await lease.command(w.port, "take") == "taken"  # type: ignore[arg-type]
    assert lease.crown_held(NAME_ME)
    log = crownlog.log_path()
    assert log is not None and [json.loads(ln)["way"] for ln in log.read_text().splitlines()] == ["nats"]


# --- #243: take names the case, the crown debug category shows the view -----------------------------

async def test_take_says_a_holder_without_a_linked_bot_by_its_nats_name(w: World) -> None:
    """RT-6.38 step 4: the holder has no bridge bot: its NATS name."""
    await _two(w, me_first=False)
    w.fake.bots.pop(NAME_A)
    out = await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert out.startswith(f"pending: @{NAME_A} holds the crown over NATS;")


def _no_record(w: World, *names: str) -> None:
    """The login records of `names` have expired (a failed renewal, an outage of the login service)."""
    for n in names:
        o = w.fake.owners.get(n) or OWNER
        w.fake.attestations[n] = natsbus.Attestation(o, o, ((o, o),), False, w.fake.server_now - 1)


async def test_take_says_nobody_stands_with_the_reason(w: World) -> None:
    """RT-6.38 step 4, RT-6.53 step 1: members claim, but no claimant has a usable login record:
    nobody stands, and `take` names the claimants passed over."""
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="alice")
    _no_record(w, NAME_ME, NAME_A)
    out = await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert out == ("no holder: nobody stands (no claimant has a usable login record (missing, expired, or "
                   f"not its presence's owner): {NAME_A}, {NAME_ME})")
    view = w.view()
    assert view is not None and view.claimants == (NAME_A, NAME_ME) and view.why in out


async def test_a_newcomer_of_another_owner_cannot_take_ahead_of_the_order(w: World) -> None:
    """RT-6.53 (ADR-030's test per right): this session claims after a foreign holder: `take`
    only marks its take and answers pending, the claim order decides; it never jumps the order.
    And the other way round, a newcomer of another owner claiming last stands behind it."""
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="carol")
    out = await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert out.startswith(f"pending: @{NAME_A} holds the crown over NATS") and not lease.crown_held(NAME_ME)
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    # Many agents of another owner claiming later queue behind the holder, whoever they are.
    for i, n in enumerate((NAME_B, "c" * 25, "d" * 25)):
        claimant(w.fake, n, 40 + i, owner="dave")
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.candidates[0] == NAME_A
    assert set(view.candidates[1:]) == {NAME_ME, NAME_B, "c" * 25, "d" * 25}


async def test_who_and_roster_name_a_foreign_holder(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 2 (ADR-030 point 2): an agent of another owner circle holds the home's crown
    (the lab's bgl-infra, n1:ai-agent-bus-dev:13551, had none before); `who` and `roster` name it,
    its owner and what it is for this agent: a foreign holder whose TASKs are requests."""
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    claimant(w.fake, NAME_ME, 30, owner="alice")
    claimant(w.fake, NAME_A, 10, owner="carol")
    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    assert lease.no_coordinator(HOME) == ""
    assert lease.crown_of(HOME) == {"crown_owner": "carol", "crown_is": lease.HOLDER_TEXT[lease.HOLDER_FOREIGN],
                                    "my_owner_wakes": "you"}  # RT-6.53 step 6: alice is not in carol's circle
    who = json.loads(await server.coordinator("who"))
    assert who["result"] == NAME_A and "no_coordinator" not in who
    assert who["crown_owner"] == "carol" and who["crown_is"].startswith("another person's agent:")
    assert "requests" in who["crown_is"] and "your questions go to your human" in who["crown_is"]
    roster = json.loads(await server.coordinator("roster"))
    assert roster["crown_owner"] == "carol" and roster["crown_is"] == who["crown_is"]


async def test_a_question_never_goes_to_a_foreign_holder(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 2, RT-6.25 step 5 (ADR-030's test per right): with a holder of another owner
    circle a question in ask mode coordinator goes to the own human at once, never to it."""
    from choirbus import askroute
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    await _two(w, me_first=False)

    async def holder_of(_client: Any, _channel: str) -> str:  # the roster's 👑, as who finds it
        return PREFIX + NAME_A
    monkeypatch.setattr(lease, "coordinator_of", holder_of)
    w.inner.descriptions[BOT_A] = "for @carol · trusts @carol"
    w.fake.owners[NAME_A] = "carol"
    assert w.view().holder_is == lease.HOLDER_FOREIGN  # type: ignore[union-attr]
    holder, why = await askroute.coordinator(w.port, "agent-me")  # type: ignore[arg-type]
    assert holder == "" and why == f"the home's 👑 {PREFIX + NAME_A} is not a peer of this session: asked the human at once"


async def test_who_and_roster_say_nothing_more_while_a_peer_holds_the_crown(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 4, RT-6.53 step 2: with a holder the answers carry no `no_coordinator`, but its
    owner and that it is a peer; a home that does not run over NATS has none of it."""
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    await _two(w, me_first=False)
    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    who = json.loads(await server.coordinator("who"))
    assert who["result"] == PREFIX + NAME_A and "no_coordinator" not in who
    assert who["crown_owner"] == "alice" and who["crown_is"] == lease.HOLDER_TEXT[lease.HOLDER_PEER]
    view = w.view()
    assert view is not None and view.passed == ()
    assert lease.no_coordinator(HOME) == "" and lease.no_coordinator("elsewhere") == ""
    assert lease.crown_of("elsewhere") == {}


async def test_who_says_when_the_crown_cannot_be_read(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 4: an unknown view (the bus not synced) is no holder and no free crown: `who`
    says it cannot be read now rather than nothing."""
    await _two(w, me_first=False)
    w.fake.synced = False
    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    who = json.loads(await server.coordinator("who"))
    assert who["result"] == "(no coordinator)"
    assert who["no_coordinator"].startswith("the NATS crown cannot be read now")


async def test_take_says_no_claim_when_the_session_is_no_member_yet(w: World) -> None:
    """RT-6.38 step 4: no membership announced, no claim at the tick."""
    w.fake.members.discard((HOME, NAME_ME))
    w.fake.claims.get(HOME, {}).pop(NAME_ME, None)
    out = await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert out.startswith("no claim: this session is not a member of the home yet")
    view = w.view()
    assert view is not None and not view.member and view.holder == ""
    assert view.why == "no claimant has a fresh presence and a membership of the home"


def _crown_debug_on(on: bool = True) -> None:
    debug.reset()
    if on:
        now = time.time()
        debug._states["home-id"] = debug.State(categories=("crown",), until_ms=int((now + 600) * 1000),
                                               exp=int(now + 600), at=now)


async def test_the_crown_debug_category_logs_the_view_at_each_tick(
        w: World, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.31, RT-6.38 step 9: claimants in order, members, standing, holder, why nobody stands."""
    await _two(w, me_first=False)
    _crown_debug_on()
    try:
        with caplog.at_level(logging.INFO):
            await w.tick()
        lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("crown view:")]
        assert len(lines) == 1
        assert f"claimants in order {NAME_A}, {NAME_ME}" in lines[0]
        assert f"members {NAME_A}, {NAME_ME}" in lines[0] or f"members {NAME_ME}, {NAME_A}" in lines[0]
        assert f"standing {NAME_A}, {NAME_ME}" in lines[0] and f"holder {NAME_A}" in lines[0]
        assert "nobody stands" not in lines[0]
        w.inner.trusted = {HUMAN: "alice"}
        await w.prime()
        claimant(w.fake, NAME_A, 3, owner="carol")
        _no_record(w, NAME_ME)
        caplog.clear()
        with caplog.at_level(logging.INFO):
            await w.tick()
        line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("crown view:"))
        assert f"standing {NAME_A}; holder {NAME_A} (foreign); passed over {NAME_ME}" in line
        assert "nobody stands" not in line
    finally:
        debug.reset()


async def test_without_the_crown_category_nothing_is_logged_and_the_event_lines_skip_it(
        w: World, caplog: pytest.LogCaptureFixture) -> None:
    await _two(w, me_first=False)
    _crown_debug_on(False)
    with caplog.at_level(logging.INFO):
        await w.tick()
    assert not [r for r in caplog.records if r.getMessage().startswith("crown view:")]
    state = debug.State(categories=("crown", "props"))
    assert "crown" not in debug.attachment(state, None, False, call="x", props_out=None)
    _crown_debug_on()
    assert debug.category_on("crown") and not debug.category_on("wake")
    debug.reset()


async def test_release_claims_again_and_moves_behind(w: World) -> None:
    await _two(w, me_first=True)
    _file_crown()
    assert lease.crown_held(NAME_ME)
    assert await lease.command(w.port, "release") == "released"  # type: ignore[arg-type]
    assert w.fake.claimed_homes == [HOME]
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    assert not lease.crown_held(NAME_ME) and lease.crown_until(NAME_ME) == 0  # the mirror ended with it
    # a lone holder: the claim is renewed, nobody else is fresh, the crown stays
    w.fake.presence[NAME_A] = "offline"
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert out == "released; no other fresh claim here, the crown stays with you"
    assert w.view().holder == NAME_ME  # type: ignore[union-attr]


async def test_a_holder_that_hangs_but_still_beats_yields_once_to_a_linked_reachable_member(w: World) -> None:
    """RT-6.38 step 4: the self-yield replaces the receipt takeover for a holder that is not
    reachable (silent or idle) while another linked reachable member stands."""
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type] — 💤: not reachable
    claims = len(w.fake.claimed_homes)
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1  # it claimed again: moved behind
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1  # once
    assert not lease.crown_held(NAME_ME)


async def test_on_plan_b_piece_2_the_holder_knows_its_own_row_by_its_nats_name(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.37 step 6, RT-6.38 steps 4-5: the roster of NATS ids its rows by NATS name, so the
    own row is the one of this session's NATS name, not of its bot id: the holder takes (the
    mirror is armed), keeps it at a beat while reachable, and yields once when idle; its own
    usage and its own crown are its own (no foreign coordinator)."""
    monkeypatch.setenv("CB_PLANB_TEST", "2")
    f = w.fake
    monkeypatch.setattr(f, "member_names", lambda ch: sorted(n for c, n in f.members if c == ch), raising=False)
    monkeypatch.setattr(f, "card_of", lambda n: natsbus.PresenceCard(), raising=False)
    monkeypatch.setattr(f, "bot_record", lambda n: None, raising=False)
    await _two(w, me_first=True)
    assert lease.nats_roster_on(HOME) and lease.roster_self(w.port, NAME_ME) == NAME_ME  # type: ignore[arg-type]
    rows = await lease._rows(w.port, WORK, HOME)  # type: ignore[arg-type]
    assert sorted(r["id"] for r in rows) == sorted([NAME_ME, NAME_A])
    assert [r["id"] for r in rows if lease.is_me(r, NAME_ME)] == [NAME_ME]
    await w.tick()
    assert w.view().holder == NAME_ME and lease.crown_held(NAME_ME)  # type: ignore[union-attr]  # taken, mirrored
    claims = len(f.claimed_homes)
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert len(f.claimed_homes) == claims  # reachable: it keeps the crown
    monkeypatch.setattr(usage, "own", lambda: {"ctx": 7.0})
    assert await server._usage_of(w.port, await lease.roster(w.port)) == {NAME_ME: {"ctx": 7.0}}  # type: ignore[arg-type]
    assert await server._foreign_coordinator(w.port, NAME_ME) == ""  # type: ignore[arg-type]
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type] — 💤: not reachable
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert len(f.claimed_homes) == claims + 1 and w.view().holder == NAME_A  # type: ignore[union-attr]
    await lease.nats_beat(w.port)  # type: ignore[arg-type]
    assert len(f.claimed_homes) == claims + 1  # once


def _reactions_of_inner(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reactions of a post as the fake chat holds them: they stand in for the read of the
    home's NATS history (plan B piece 5), which the fake bus has none of."""
    monkeypatch.setattr(w.port, "reactions", w.inner.reactions)


async def test_a_holder_whose_post_gets_no_receipt_yields_within_the_wait_plus_a_beat(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5, RT-6.6 step 10: a fresh, reachable holder with no 👀 or ⏳ on a post that
    needs it for 45 s claims again, once: the next candidate holds. A receipt ends the wait."""
    from types import SimpleNamespace

    from choirbus import life
    from choirbus.mmjson import post_of
    now = [time.time()]
    monkeypatch.setattr(receipt, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.delenv("CB_ACK_WAIT_SEC", raising=False)
    receipt.reset()
    _reactions_of_inner(w, monkeypatch)
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    life.turn(False)
    await identity.self_me(w.port)
    for pid in ("p" * 26, "q" * 26):
        await receipt.arrived(w.port, post_of({"id": pid, "message": "please look", "user_id": HUMAN,  # type: ignore[arg-type]
                                               "channel_id": WORK, "create_at": 1}), NAME_ME, False)
    assert set(receipt._owed) == {"p" * 26, "q" * 26}
    w.inner.reacts["q" * 26] = [Reaction(user_id=NAME_ME, post_id="q" * 26,  # type: ignore[attr-defined]
                                         emoji_name=a2a.receipt_reaction(Mark.WAITS))]
    claims = len(w.fake.claimed_homes)
    now[0] += 44
    await w.tick()
    assert len(w.fake.claimed_homes) == claims and w.view().holder == NAME_ME  # type: ignore[union-attr]
    now[0] += 3  # 47 s: past the wait, and this is the beat after
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1  # the yield: a new claim
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    assert not lease.crown_held(NAME_ME)
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1  # once


async def test_an_unreachable_holder_with_nobody_else_keeps_its_place(w: World) -> None:
    w.fake.members.add((HOME, NAME_ME))
    claimant(w.fake, NAME_ME, 5, bot_id=BOT)
    await w.tick()
    await lease.set_status(w.port, "idle")  # type: ignore[arg-type]
    before = len(w.fake.claimed_homes)
    await w.tick()
    assert len(w.fake.claimed_homes) == before  # nobody to yield to
    assert w.view().holder == NAME_ME  # type: ignore[union-attr]


async def test_the_tick_arms_a_crown_that_just_passed_to_this_agent(w: World) -> None:
    await _two(w, me_first=False)
    await w.tick()
    assert not lease.crown_held(NAME_ME)
    w.fake.presence[NAME_A] = "offline"
    assert lease._nats_arm_due(NAME_ME)
    await w.tick()
    assert lease.crown_held(NAME_ME) and not lease._nats_arm_due(NAME_ME)


# --- 5. the roster, who and coordinator_of through a proven link ------------------------------------------

async def _roster_world(w: World, *, owner_of_bot: str = "alice") -> None:
    w.inner.trusted = {HUMAN: "alice"}
    await w.prime()
    for n in (NAME_ME, NAME_A):
        w.fake.owners[n] = "alice"
    w.inner.descriptions = {BOT: "for @alice · trusts @alice", BOT_A: f"for @{owner_of_bot} · trusts @{owner_of_bot}",
                            BOT_C: "for @alice · trusts @alice"}
    claimant(w.fake, NAME_ME, 9, owner="alice", bot_id=BOT)
    claimant(w.fake, NAME_A, 5, owner="alice", bot_id=BOT_A)  # the lowest claim holds
    bot(w.inner, BOT, "agent-me", 1000, tag=TAG[NAME_ME])
    bot(w.inner, BOT_A, "agent-a", 2000, crown=True, tag=TAG[NAME_A])


async def test_a_crown_counts_in_the_roster_only_through_a_proven_link(w: World) -> None:
    """RT-6.38 step 5: the roster's crown is the NATS holder, shown by its bridge bot when the
    link is proven (fresh, the bot's owner account bound to the name's owner), else by its name."""
    await _roster_world(w)
    rows = await lease.roster(w.port)  # type: ignore[arg-type]
    assert [(r.username, r.crown, r.coordinator) for r in rows] == [
        (PREFIX + NAME_A, True, True), (PREFIX + NAME_ME, False, False)]
    assert await lease.coordinator_of(w.port, WORK) == PREFIX + NAME_A  # type: ignore[arg-type]
    assert lease.crown_in(rows) == PREFIX + NAME_A
    # a Mattermost-only agent's 👑 is not the home's crown
    bot(w.inner, BOT_C, "agent-c", 3000, crown=True)
    assert await lease.coordinator_of(w.port, WORK) == PREFIX + NAME_A  # type: ignore[arg-type]
    w.fake.bots.pop(NAME_A)  # no bridge bot: the holder by its NATS name
    assert await lease.coordinator_of(w.port, WORK) == NAME_A  # type: ignore[arg-type]


async def test_an_echo_of_the_own_presence_older_than_75_seconds_makes_the_view_unknown(w: World) -> None:
    """RT-6.38 step 2 (H3): a half-open connection delivers nothing; the view is unknown when
    the own presence (published every 30 s) has not come back for more than 75 s (monotonic)."""
    _file_crown()
    w.fake.echo_age = 75.0
    assert w.view() is not None and lease.crown_held(NAME_ME)
    w.fake.echo_age = 75.5
    assert w.view() is None and not lease.crown_held(NAME_ME)
    end = lease.crown_until(NAME_ME)
    await lease.set_status(w.port, "renew")  # type: ignore[arg-type]
    assert lease.crown_until(NAME_ME) == end  # the mirror is not extended
    w.fake.echo_age = 1.0
    assert w.view() is not None and w.view().mine  # type: ignore[union-attr]


async def test_the_holder_yields_within_the_wait_plus_one_crown_beat_through_the_heartbeat(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5 (M4): the holder's checks run on every crown beat, not only at the tick
    (MM_HEARTBEAT_SEC, 300 s): no receipt for 45 s, the yield comes at the next beat."""
    import asyncio
    from types import SimpleNamespace

    from choirbus import life
    from choirbus.mmjson import post_of
    now = [time.time()]
    monkeypatch.setattr(receipt, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.delenv("CB_ACK_WAIT_SEC", raising=False)
    monkeypatch.setenv("CB_CROWN_BEAT_SEC", "15")
    receipt.reset()
    _reactions_of_inner(w, monkeypatch)
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    life.turn(False)
    await identity.self_me(w.port)
    await receipt.arrived(w.port, post_of({"id": "p" * 26, "message": "please look", "user_id": HUMAN,  # type: ignore[arg-type]
                                           "channel_id": WORK, "create_at": 1}), NAME_ME, False)
    assert set(receipt._owed) == {"p" * 26}
    start, claims0 = now[0], len(w.fake.claimed_homes)
    yielded_at: list[float] = []

    async def pause(sec: float) -> None:
        if len(w.fake.claimed_homes) > claims0 and not yielded_at:
            yielded_at.append(now[0] - start)
        if now[0] - start >= 120:
            raise asyncio.CancelledError
        now[0] += sec
        await asyncio.sleep(0)

    async def get_client() -> Any:
        return w.port

    monkeypatch.setattr(lease, "_pause", pause)
    with pytest.raises(asyncio.CancelledError):
        await lease.heartbeat(get_client)
    assert yielded_at and 45 <= yielded_at[0] <= 45 + 15 + 1
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    assert len(w.fake.claimed_homes) == claims0 + 1  # once


async def test_a_new_hold_forgets_the_posts_of_an_earlier_one(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5: an old receipt._owed entry cannot trigger a late yield in a new hold."""
    receipt._owed["o" * 26] = (False, 1.0)
    receipt._crown_owed.add("o" * 26)
    lease._nats_hold = False
    lease._nats_hold_track(lease.CrownView(me=NAME_ME, holder=NAME_ME))
    assert not receipt._owed and lease._nats_hold
    receipt._owed["o" * 26] = (False, 1.0)
    receipt._crown_owed.add("o" * 26)
    lease._nats_hold_track(lease.CrownView(me=NAME_ME, holder=NAME_ME))  # still the same hold
    assert receipt._owed
    lease._nats_hold_track(lease.CrownView(me=NAME_ME, holder=NAME_A))
    assert not lease._nats_hold


async def test_release_by_a_non_holder_says_so_and_claims_nothing(w: World) -> None:
    await _two(w, me_first=False)
    assert await lease.command(w.port, "release") == "not held by you: nothing to release"  # type: ignore[arg-type]
    assert w.fake.claimed_homes == []
    # a holder that is no member publishes no claim either
    w.fake.members.discard((HOME, NAME_ME))
    assert w.view() is not None and not w.view().member  # type: ignore[union-attr]
    w.fake.claims[HOME][NAME_A] = (50, w.fake.server_now)
    assert await lease.command(w.port, "release") == "not held by you: nothing to release"  # type: ignore[arg-type]
    assert w.fake.claimed_homes == []


async def test_who_takes_the_bridges_bot_record_on_its_word(w: World) -> None:
    """ADR-032 point 4: the bridge alone binds an account to a person, so its record's owner
    account is not checked against a login service record; a record of a gone bot links none."""
    await _two(w, me_first=False)
    assert await lease.command(w.port, "who") == PREFIX + NAME_A  # type: ignore[arg-type]
    w.fake.bot_record = lambda agent: natsbus.BotRecord(  # type: ignore[attr-defined]
        agent, BOT_A, PREFIX + agent, ACCOUNT + "carol", w.fake.server_now + 3600)
    assert await lease.command(w.port, "who") == PREFIX + NAME_A  # type: ignore[arg-type]
    w.fake.bot_record = lambda agent: natsbus.BotRecord(  # type: ignore[attr-defined]
        agent, None, None, None, w.fake.server_now + 3600)
    assert await lease.command(w.port, "who") == NAME_A  # type: ignore[arg-type]


# --- 6. no NATS side ----------------------------------------------------------------------------------------

async def test_a_nats_home_without_a_nats_side_has_no_crown_and_no_election(
        caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.38 step 6: named in MM_NATS_HOMES, but no port: no crown, no election, and no roster
    (it comes from NATS alone, #1548); loud."""
    inner = make(bus=False)[1]
    bot(inner, BOT, "agent-me", 1000)
    with caplog.at_level(logging.WARNING):
        lease.use_nats(HOME, None, "MM_NATS_URL is not set")
        lease.use_nats(HOME, None, "MM_NATS_URL is not set")
    assert [r for r in caplog.records if "no crown and no Mattermost election" in r.getMessage()].__len__() == 1
    await lease.command(inner, "tick")  # type: ignore[arg-type]
    assert not lease.crown_held(NAME_ME)
    assert (inner.status or {}).get("emoji") != CROWN  # the Mattermost election would have crowned it
    _file_crown()
    assert not lease.crown_held(NAME_ME)
    assert "not reachable" in await lease.command(inner, "take")  # type: ignore[arg-type]
    assert lease.crown_hint(HOME) == "crown over NATS not reachable"
    assert lease.crown_hint("elsewhere") == ""
    assert "MM_NATS_URL is not set" in lease.nats_notes()[0]
    assert await lease.roster(inner) == []  # type: ignore[arg-type]


async def test_a_fatal_port_is_the_same_as_none(w: World, caplog: pytest.LogCaptureFixture) -> None:
    _file_crown()
    assert lease.crown_held(NAME_ME)
    with caplog.at_level(logging.WARNING):
        w.port.fail("the credential names another agent")
        assert not lease.crown_held(NAME_ME)
        assert not lease.crown_held(NAME_ME)
    assert [r for r in caplog.records if "no crown and no Mattermost election" in r.getMessage()].__len__() == 1
    assert lease.crown_hint(HOME) == "crown over NATS not reachable"
    assert any("not reachable" in n for n in lease.nats_notes())


async def test_compose_registers_a_home_it_could_not_build_a_port_for(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("CB_MM_CHAT_URL", "https://chat.example")
    monkeypatch.setenv("CB_AGENT_LOBBY", "agents")
    monkeypatch.setenv("CB_NATS_HOMES", "agents")
    monkeypatch.setenv("CB_NATS_URL", "tls://nats.example:4222")  # no login
    with caplog.at_level(logging.ERROR), pytest.raises(BusRuntimeError, match="login"):
        compose.client_from_env()
    assert lease.is_nats_home("agents") and lease.nats_state().kind == "down"
    assert lease.crown_hint("agents") == "crown over NATS not reachable"
    monkeypatch.setenv("CB_LOGIN_ISSUER", "https://kc.example/realms/x")
    monkeypatch.setenv("CB_LOGIN_CLIENT_ID", "bus")
    client = compose.client_from_env()
    port = compose.nats_port_of(client)
    assert isinstance(port, NatsPort) and lease.is_nats_home("agents")
    assert lease.nats_state().kind == "unknown"  # a port that is not up yet: not readable, not down
    monkeypatch.delenv("CB_NATS_HOMES")  # #1326: read by nothing, the port is still built
    assert isinstance(compose.nats_port_of(compose.client_from_env()), NatsPort)
    monkeypatch.delenv("CB_AGENT_LOBBY")  # no home and no lobby: no channel to run on
    monkeypatch.delenv("CB_AGENT_HOMES", raising=False)
    with pytest.raises(BusRuntimeError, match="has no home"):
        compose.client_from_env()
    assert not lease.is_nats_home("agents")


async def test_bus_info_says_so_when_the_crown_is_not_reachable(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(compose, "has_nats_side", lambda client: True)  # on the bus (ADR-032)
    inner = make(bus=False)[1]
    lease.use_nats(HOME, None, "no login")

    async def none(client: Any) -> list[Any]:
        return []
    monkeypatch.setattr(server, "_get_client", lambda: inner)
    monkeypatch.setattr(server, "_guest_names", none)
    monkeypatch.setattr(server, "_own_channels", none)
    inner.trusted_source = "x"
    out = json.loads(await server.bus_info())
    assert "runs its crown over NATS" in out["warning"] and "no Mattermost election" in out["warning"]


# --- 7. an ambiguous link tag ----------------------------------------------------------------------------------

def natsbus_tag(name: str) -> str:
    from choirbus import natsbus
    return natsbus.link_tag(name)


# --- the bare minimum that must not change ---------------------------------------------------------------------

async def test_a_roster_outside_the_own_nats_home_names_no_coordinator_without_a_crown(w: World) -> None:
    """#902: the Mattermost election is gone, and #1548: so is the Mattermost roster. A roster read
    outside this session's NATS home (a guest home: `coordinator` across the own channels, the
    stall check) has no rows, so it names no coordinator, not the oldest reachable agent and not
    an agent whose status there shows a 👑; the home's own roster still comes from NATS."""
    await _roster_world(w)
    bot(w.inner, BOT_C, "agent-c", 3000, crown=True, home="guest-x")
    assert await lease.roster_in(w.port, WORK, "guest-x") == []  # type: ignore[arg-type]
    assert await lease.coordinator_of(w.port, WORK) == PREFIX + NAME_A  # type: ignore[arg-type]
    assert await lease.roster_in(w.port, WORK, HOME)  # type: ignore[arg-type]


async def test_a_nats_sender_is_shown_by_its_proven_bot_but_stays_the_author(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#66, RT-6.36 step 8: `shown_as` names the bot of a link proven afresh on every read by
    the one test of a link (lease._linked_owned, owner included), on the post and on its
    reactions; agents DM by it, so nothing is cached. `author`, which decisions read, stays
    the NATS name."""
    from choirbus import slim
    from choirbus.model import Post

    await _roster_world(w)
    post = Post(id="n1:home:7", channel_id=WORK, user_id=NAME_A, message="hi",
                reactions=(Reaction(user_id=NAME_A, post_id="n1:home:7", emoji_name="eyes"),))

    async def one(p: Post = post) -> dict[str, Any]:
        return (await slim.posts(w.port, [p]))[0]  # type: ignore[arg-type]

    got = await one()
    assert got["author"] == NAME_A and got["shown_as"] == PREFIX + NAME_A
    assert got["reactions"][0]["author"] == NAME_A and got["reactions"][0]["shown_as"] == PREFIX + NAME_A
    # a reaction alone brings its NATS sender in: the post's author is a Mattermost bot
    by_bot = Post(id="p" * 26, channel_id=WORK, user_id=BOT, message="hi",
                  reactions=(Reaction(user_id=NAME_A, post_id="p" * 26, emoji_name="eyes"),))
    got = await one(by_bot)
    assert "shown_as" not in got and got["reactions"][0]["shown_as"] == PREFIX + NAME_A
    # only the names asked for
    assert await lease.shown_as(w.port, {NAME_B}) == {}  # type: ignore[arg-type]
    assert await lease.shown_as(w.port, {NAME_A}) == {NAME_A: PREFIX + NAME_A}  # type: ignore[arg-type]
    # proven afresh on every read: the record of a gone bot shows nothing
    kept = w.fake.bot_record  # type: ignore[attr-defined]
    w.fake.bot_record = lambda agent: natsbus.BotRecord(  # type: ignore[attr-defined]
        agent, None, None, None, w.fake.server_now + 3600)
    assert "shown_as" not in await one()
    w.fake.bot_record = kept  # type: ignore[attr-defined]
    assert (await one())["shown_as"] == PREFIX + NAME_A
    w.port.fail("the credential names another agent")  # the NATS side is lost
    assert "shown_as" not in await one()

async def test_a_silent_holder_yields_only_after_its_last_crown_lease(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5, RT-6.6 step 6 (#64): a silent holder keeps the crown one crown lease
    from the moment it turned silent; only after it does its own server yield."""
    from choirbus import life
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    life.turn(False)
    monkeypatch.setattr(life, "_sign", time.time() - 900 - 100)
    claims = len(w.fake.claimed_homes)
    await w.tick()
    assert len(w.fake.claimed_homes) == claims and w.view().holder == NAME_ME  # type: ignore[union-attr]
    monkeypatch.setattr(life, "_sign", time.time() - 900 - 151)
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1
    assert w.view().holder == NAME_A  # type: ignore[union-attr]


async def test_a_silent_holder_in_its_last_lease_does_not_yield_over_a_missing_receipt(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 5, RT-6.6 step 6 (#64): a post without 👀 or ⏳ for 45 s does not make a
    holder yield while it is silent within its last crown lease; past that lease it yields."""
    from types import SimpleNamespace

    from choirbus import life
    from choirbus.mmjson import post_of
    now = [time.time()]
    monkeypatch.setattr(receipt, "time", SimpleNamespace(time=lambda: now[0]))
    monkeypatch.delenv("CB_ACK_WAIT_SEC", raising=False)
    receipt.reset()
    _reactions_of_inner(w, monkeypatch)
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    life.turn(False)
    await identity.self_me(w.port)
    pid = "p" * 26
    await receipt.arrived(w.port, post_of({"id": pid, "message": "please look", "user_id": HUMAN,  # type: ignore[arg-type]
                                           "channel_id": WORK, "create_at": 1}), NAME_ME, False)
    assert set(receipt._owed) == {pid}
    monkeypatch.setattr(life, "_sign", time.time() - 900 - 100)  # silent 100 s: in its last lease
    claims = len(w.fake.claimed_homes)
    now[0] += 46
    await w.tick()
    assert len(w.fake.claimed_homes) == claims and w.view().holder == NAME_ME  # type: ignore[union-attr]
    assert set(receipt._owed) == {pid}  # not judged while in the lease
    monkeypatch.setattr(life, "_sign", time.time() - 900 - 151)  # past it
    await w.tick()
    assert len(w.fake.claimed_homes) == claims + 1
    assert w.view().holder == NAME_A  # type: ignore[union-attr]


# --- the handover reaches the agent it names (RT-6.38 step 12, RT-6.6, #454) ---------------------------

async def _three(w: World, seqs: dict[str, int]) -> None:
    """This agent, agent-a and agent-b claimed at `seqs`; all of alice, linked by their bots."""
    w.inner.descriptions = {b: "for @alice · trusts @alice" for b in (BOT, BOT_A, BOT_B)}
    for name, bot_id, user, created in ((NAME_ME, BOT, "agent-me", 1000), (NAME_A, BOT_A, "agent-a", 2000),
                                        (NAME_B, BOT_B, "agent-b", 3000)):
        claimant(w.fake, name, seqs[name], bot_id=bot_id, owner="alice")
        bot(w.inner, bot_id, user, created, tag=TAG[name])


def _take(w: World, name: str, seq: int, at: float | None = None) -> None:
    """`name`'s claim marks a pending take (RT-6.38 step 12): it moved behind."""
    w.fake.claims[HOME][name] = (seq, w.fake.server_now if at is None else at)
    w.fake.flags.setdefault(HOME, {})[name] = (True, "")


async def test_the_holders_handover_names_the_taker_in_its_release(w: World) -> None:
    """RT-6.38 step 12, RT-6.6: the holder's HANDOVER naming one agent (by its bot) is remembered;
    its release names that agent's NATS name, which records the handover (the holder was first);
    the claim ahead of the taker steps aside, and the taker holds the crown."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    assert lease.crown_held(NAME_ME)
    assert await lease.note_handover(w.port, [PREFIX + NAME_B], "") == NAME_B  # type: ignore[arg-type]
    _take(w, NAME_B, 20)  # agent-b ACKed and called take
    out = await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert out.startswith(f"released, handed to {PREFIX}{NAME_B}")
    assert w.fake.claim_marks[-1] == (False, NAME_B)
    assert w.view().handover == (NAME_ME, NAME_B, w.fake.server_now)  # type: ignore[union-attr]
    assert w.view().holder == NAME_B  # type: ignore[union-attr] — the taker holds from the release (#588)
    w.fake.name = NAME_A  # as agent-a sees it: it stands ahead of the taker
    view = w.view()
    assert view is not None and lease._step_aside_due(view) and view.holder == NAME_B
    assert view.candidates[0] == NAME_A  # the claim order alone would name agent-a
    w.fake.claims[HOME][NAME_A] = (21, w.fake.server_now)  # its step-aside claim
    assert w.view().holder == NAME_B  # type: ignore[union-attr]


async def test_a_handover_names_nobody_but_one_agent_and_only_from_the_holder(w: World) -> None:
    """RT-6.38 step 12, condition 1: two agents, none, an unknown one or this agent itself are
    remembered as nobody (an earlier one is forgotten); a session that does not hold the crown
    remembers nothing, and its release would be refused anyway."""
    await _three(w, {NAME_ME: 5, NAME_A: 6, NAME_B: 7})
    await w.tick()
    note = lease.note_handover
    assert await note(w.port, [PREFIX + NAME_B], "") == NAME_B  # type: ignore[arg-type]
    for names in ([PREFIX + NAME_A, PREFIX + NAME_B], [], ["agent-zz"], [PREFIX + NAME_ME]):
        assert await note(w.port, names, "") == ""  # type: ignore[arg-type]
        assert lease._handover_target(NAME_ME) is None
    assert await note(w.port, [PREFIX + NAME_B], "elsewhere") == ""  # type: ignore[arg-type] — not the home
    await lease.command(w.port, "release")  # type: ignore[arg-type]
    assert w.fake.claim_marks[-1] == (False, "")  # no taker named
    assert w.view().holder == NAME_A  # type: ignore[union-attr]
    assert await note(w.port, [PREFIX + NAME_B], "") == ""  # type: ignore[arg-type] — no longer the holder


async def _handed_to_b(w: World, *, age: float = 0.0, take_at: float | None = None) -> None:
    """agent-a released naming agent-b; this agent's claim is first, agent-b's (a pending take)
    next, agent-a's last; the handover was recorded `age` seconds ago."""
    await _three(w, {NAME_ME: 5, NAME_A: 9, NAME_B: 8})
    _take(w, NAME_B, 8, take_at)
    w.fake.handovers[HOME] = (NAME_A, NAME_B, w.fake.server_now - age)
    if take_at is not None:  # this agent's claim stays ahead of the take, as it was before it
        w.fake.claims[HOME][NAME_ME] = (5, min(take_at, w.fake.server_now - age) - 100)


async def test_an_agent_ahead_of_the_taker_steps_aside_without_arming_its_mirror(w: World) -> None:
    """RT-6.38 step 12: this agent stands first, but a handover names agent-b, whose take is
    pending: agent-b holds the view from the release on (#588); the tick claims again (behind
    agent-b) and never arms the 👑 mirror."""
    await _handed_to_b(w)
    view = w.view()
    assert view is not None and view.holder == NAME_B and view.candidates[0] == NAME_ME
    assert lease._nats_arm_due(NAME_ME)  # tick now
    await w.tick()
    assert w.fake.claim_marks == [(False, "")]
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    assert not lease.crown_held(NAME_ME) and lease.crown_until(NAME_ME) == 0
    assert w.last_status() is None or w.last_status().get("emoji") != CROWN  # type: ignore[union-attr]


async def test_a_take_while_a_handover_to_another_counts_is_pending_and_names_the_taker(w: World) -> None:
    """RT-6.6, RT-6.38 step 12 (#588): this agent stands first in the claim order, but a handover to
    agent-b counts; its take answers pending, naming agent-b as the agent the crown is being handed
    to, marks its take and sets no 👑."""
    await _handed_to_b(w)
    out = await lease.command(w.port, "take")  # type: ignore[arg-type]
    assert out.startswith(f"pending: the crown is being handed to @{PREFIX}{NAME_B} over NATS; "), out
    assert "your take is marked" in out and w.fake.claim_marks == [(True, "")]
    assert w.view().holder == NAME_B  # type: ignore[union-attr]
    assert not lease.crown_held(NAME_ME) and lease.crown_until(NAME_ME) == 0
    assert w.last_status() is None or w.last_status().get("emoji") != CROWN  # type: ignore[union-attr]


async def test_a_take_after_a_release_naming_this_agent_is_taken(w: World) -> None:
    """RT-6.6, RT-6.38 step 12 (#588): agent-a's release named this agent before its take was
    marked; the take marks it, the handover counts at once, and the take answers taken."""
    await _three(w, {NAME_A: 5, NAME_B: 6, NAME_ME: 7})
    await w.tick()
    w.fake.handovers[HOME] = (NAME_A, NAME_ME, w.fake.server_now)
    w.fake.claims[HOME][NAME_A] = (9, w.fake.server_now)  # its release moved it behind
    assert w.view().holder == NAME_B and w.view().handover is None  # type: ignore[union-attr]
    assert await lease.command(w.port, "take") == "taken"  # type: ignore[arg-type]
    assert w.fake.claim_marks[-1] == (True, "") and w.view().holder == NAME_ME  # type: ignore[union-attr]
    assert lease.crown_held(NAME_ME)


@pytest.mark.parametrize(("age", "take_age", "holds"), [(-1, -1, True), (0, 0, False), (0, -1, True),
                                                      (-1, 0, True)])
async def test_the_taker_holds_the_view_for_two_crown_beats_of_the_later_claim(
        w: World, age: int, take_age: int, holds: bool) -> None:
    """RT-6.38 step 12 (#588, #593): the view names the taker while the later of the release claim and
    the taker's take claim is younger than 2 × CB_CROWN_BEAT_SEC; from then on the claim order, while
    the handover still makes this agent, ahead of the taker, step aside."""
    bound = 2 * lease.crown_beat_sec()
    await _handed_to_b(w, age=bound + age, take_at=w.fake.server_now - bound - take_age)
    view = w.view()
    assert view is not None and view.handover is not None and lease._step_aside_due(view)
    assert view.holder == (NAME_B if holds else NAME_ME)


async def test_a_releaser_that_left_after_its_release_keeps_its_handover_within_the_bound(w: World) -> None:
    """RT-6.38 step 12 (#593): `release(to=)` and then `session_end`: the releaser's bye after its
    release claim ends nothing within two crown beats, since it stood when it released (a peer, the
    bus recorded the handover from the first of the fresh members): the taker holds, the claims ahead
    of it step aside."""
    await _handed_to_b(w)
    w.fake.presence[NAME_A] = "offline"
    view = w.view()
    assert view is not None and view.handover is not None and view.holder == NAME_B
    assert NAME_A not in view.candidates and lease._step_aside_due(view)


async def test_an_agent_steps_aside_only_once_per_handover(w: World) -> None:
    """RT-6.38 step 12: once stepped aside, an agent never does it again for the same handover,
    even when the taker's claim falls behind it once more: the taker holds while the handover
    counts (#588), the claim order decides once it no longer does."""
    await _handed_to_b(w)
    await w.tick()
    w.fake.claims[HOME][NAME_A] = (w.fake.seq + 60, w.fake.server_now)  # the old holder stays last
    _take(w, NAME_B, w.fake.seq + 50)  # agent-b marks its take again: behind this agent once more
    view = w.view()
    assert view is not None and view.handover is not None and view.holder == NAME_B
    assert view.candidates[0] == NAME_ME
    await w.tick()
    assert w.fake.claim_marks == [(False, "")]
    w.fake.handovers[HOME] = (NAME_A, NAME_B, w.fake.server_now - natsbus.HANDOVER_SEC - 1)  # too old
    assert w.view().holder == NAME_ME  # type: ignore[union-attr] — the claim order decides
    await w.tick()
    assert w.fake.claim_marks == [(False, "")]


@pytest.mark.parametrize("case", ["no take", "stale take", "old handover", "taker gone", "no handover",
                                  "holder left, past the bound", "holder left, no record"])
async def test_without_a_handover_that_counts_the_claim_order_decides(w: World, case: str) -> None:
    """RT-6.38 step 12, condition 2: without a pending take of the named agent (none, or older than
    TAKE_PENDING_SEC), with a handover older than HANDOVER_SEC, a taker that is no candidate or
    no handover at all, or a holder that recorded it but does not stand (#478's read: a peer by its
    login record, as any holder): gone after its release once two crown beats passed (#593), or gone
    and without a usable login record (RT-6.53 step 1), nobody steps aside: the first claim holds
    the crown as before. A releaser of another owner still stands (RT-6.53 step 4)."""
    if case == "stale take":
        await _three(w, {NAME_ME: 5, NAME_A: 9, NAME_B: 8})
        w.fake.claims[HOME][NAME_ME] = (5, w.fake.server_now - natsbus.TAKE_PENDING_SEC - 100)
        _take(w, NAME_B, 8, w.fake.server_now - natsbus.TAKE_PENDING_SEC)
        # past the bound: before it, agent-b, with no claim since the release, holds the view (#618)
        w.fake.handovers[HOME] = (NAME_A, NAME_B, w.fake.server_now - 2 * lease.crown_beat_sec())
    elif case == "holder left, past the bound":
        bound = 2 * lease.crown_beat_sec()
        await _handed_to_b(w, age=bound, take_at=w.fake.server_now - bound)
    else:
        await _handed_to_b(w, age=natsbus.HANDOVER_SEC if case == "old handover" else 0.0)
    if case == "no take":
        w.fake.flags[HOME][NAME_B] = (False, "")
    elif case == "taker gone":
        w.fake.presence[NAME_B] = "offline"
    elif case == "no handover":
        w.fake.handovers.clear()
    elif case.startswith("holder left"):
        w.fake.presence[NAME_A] = "offline"
        if case.endswith("no record"):  # its login record lapsed: passed over (RT-6.53 step 1)
            _no_record(w, NAME_A)
    view = w.view()
    assert view is not None and view.handover is None and not lease._step_aside_due(view)
    await w.tick()
    assert w.fake.claim_marks == []
    assert w.view().holder == NAME_ME and lease.crown_held(NAME_ME)  # type: ignore[union-attr]


async def test_a_handover_post_gives_the_agents_it_mentions_to_the_crown(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 12: a HANDOVER this session posts hands the agents it @-mentions and its
    channel to lease.note_handover; other words, and a home on Mattermost, hand nothing."""
    seen: list[tuple[list[str], str]] = []

    async def note(client: Any, names: Any, channel_id: str) -> str:
        seen.append((list(names), channel_id))
        return ""

    monkeypatch.setattr(lease, "note_handover", note)
    post = Post(id="p" * 26, channel_id=WORK, user_id=BOT, message="x")
    await server._handover_named(w.port, "HANDOVER @agent-b: the merge queue, the hourly check", post)  # type: ignore[arg-type]
    await server._handover_named(w.port, "TASK @agent-b: something", post)  # type: ignore[arg-type]
    assert seen == [(["agent-b"], WORK)]
    lease.use_nats("", None)
    await server._handover_named(w.port, "HANDOVER @agent-b: all", post)  # type: ignore[arg-type]
    assert len(seen) == 1


async def test_a_release_naming_a_taker_before_its_take_gives_it_the_view_for_two_beats(w: World) -> None:
    """#618 (RT-6.38 step 12, RT-6.6): agent-a released naming agent-b, which has made no claim since
    (its take has not landed): every view names agent-b, never the claim order's first (this agent),
    which neither arms its 👑 nor steps aside (no handover counts yet: a taker that never takes must
    not end up first by the claim order). Past two crown beats the claim order decides again."""
    await _three(w, {NAME_ME: 5, NAME_A: 9, NAME_B: 8})
    w.fake.claims[HOME][NAME_B] = (8, w.fake.server_now - 60)  # its last claim, before the release
    w.fake.handovers[HOME] = (NAME_A, NAME_B, w.fake.server_now - 1)
    view = w.view()
    assert view is not None and view.holder == NAME_B and view.awaited == NAME_B
    assert view.handover is None and not view.mine and not view.held and not lease._step_aside_due(view)
    before = dict(w.fake.claims[HOME])
    await w.tick()
    assert not lease.crown_held(NAME_ME) and w.fake.claims[HOME][NAME_ME] == before[NAME_ME]
    # a claim of agent-b since the release (its take) ends the wait: the handover counts then
    _take(w, NAME_B, 8, w.fake.server_now)
    view = w.view()
    assert view is not None and view.awaited == "" and view.handover is not None and view.holder == NAME_B
    # a taker that never takes: past two crown beats from the release the claim order decides
    w.fake.claims[HOME][NAME_B] = (8, w.fake.server_now - 60)
    w.fake.claims[HOME][NAME_ME] = (5, w.fake.server_now - 100)  # first by the claim order
    w.fake.flags[HOME][NAME_B] = (False, "")
    w.fake.handovers[HOME] = (NAME_A, NAME_B, w.fake.server_now - 2 * lease.crown_beat_sec())
    view = w.view()
    assert view is not None and view.awaited == "" and view.holder == NAME_ME


async def test_the_awaited_taker_wears_no_crown_until_its_take(w: World) -> None:
    """#618: on the taker's own server the view names it while its take has not landed, but `held`
    is false, so its tick arms no 👑 mirror; its take claims (marked take) and is then taken."""
    await _three(w, {NAME_ME: 8, NAME_A: 9, NAME_B: 5})
    w.fake.claims[HOME][NAME_ME] = (8, w.fake.server_now - 60)
    w.fake.handovers[HOME] = (NAME_A, NAME_ME, w.fake.server_now - 1)
    view = w.view()
    assert view is not None and view.holder == NAME_ME and view.mine and not view.held
    await w.tick()
    assert not lease.crown_held(NAME_ME)
    # a3k7's finding: for those two beats no server holds the crown, so a person's plain post,
    # which wakes only the 👑 (RT-6.6 step 5), wakes the awaited taker: without the 👑 or a duty
    assert lease.wakes_as_crown(NAME_ME)


async def test_a_plain_post_in_the_awaited_window_wakes_the_taker_alone(w: World) -> None:
    """#618 (a3k7's finding): while a release's taker is awaited, the server of an agent that is
    not the taker is not woken as the 👑 (another holds the view), the taker's is (above); past the
    window the claim order's first holds and is woken as before."""
    await _three(w, {NAME_ME: 5, NAME_A: 9, NAME_B: 8})
    w.fake.claims[HOME][NAME_B] = (8, w.fake.server_now - 60)
    w.fake.handovers[HOME] = (NAME_A, NAME_B, w.fake.server_now - 1)
    view = w.view()
    assert view is not None and view.awaited == NAME_B
    await w.tick()
    assert not lease.wakes_as_crown(NAME_ME)


def _released_to_me(w: World, releaser: str, seq: int) -> None:
    """`releaser` claims again behind every other claim, naming this agent (`release(to=)`)."""
    w.fake.claims[HOME][releaser] = (seq, w.fake.server_now)
    w.fake.handovers[HOME] = (releaser, NAME_ME, w.fake.server_now)


@pytest.mark.parametrize("seen_leaving", [False, True], ids=["the move unseen", "seen moving to a third"])
async def test_a_holder_the_claims_moved_takes_back_a_release_naming_it(w: World, seen_leaving: bool) -> None:
    """#1589 (RT-6.38 step 12 (e)): the claim order moved the crown from this agent (the 23 h
    renewal) and a later holder's release names it. Its server saw no move, or saw it to another
    agent than the releaser: it marks its take all the same, and wears the 👑 again. Before, it
    stayed the awaited taker, without a 👑, until the agent called take itself."""
    await _three(w, {NAME_ME: 5, NAME_A: 8, NAME_B: 9})
    w.fake.members.update({(HOME, NAME_ME), (HOME, NAME_A), (HOME, NAME_B)})
    await w.tick()
    assert lease.crown_held(NAME_ME)
    w.fake.server_now += 600
    for name, seq in ((NAME_B, 9), (NAME_A, 8)):
        w.fake.claims[HOME][name] = (seq, w.fake.server_now - 100)
    w.fake.claims[HOME][NAME_ME] = (10, w.fake.server_now - 60)  # the renewal: behind both
    if seen_leaving:
        w.fake.claims[HOME][NAME_B] = (7, w.fake.server_now - 100)
        await w.tick()
        assert not lease.crown_held(NAME_ME)
    _released_to_me(w, NAME_A, 11)
    view = w.view()
    assert view is not None and view.holder == NAME_ME and view.awaited == NAME_ME
    assert lease.wakes_as_crown(NAME_ME)  # a person's plain post reaches it meanwhile (#618)
    await w.tick()  # the take
    assert w.fake.flags[HOME][NAME_ME][0]
    assert lease._nats_arm_due(NAME_ME)  # the heartbeat ticks at once: the view holds by the take
    await w.tick()
    assert lease.crown_held(NAME_ME)
    assert await lease.crown_here(w.port, NAME_ME)  # type: ignore[arg-type]


@pytest.mark.parametrize("how", ["released it itself", "released it, the echo late", "held it too long ago", "never held it"])
async def test_a_release_naming_an_agent_that_gave_the_crown_up_marks_no_take(w: World, how: str,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """#1589: only a crown the claims moved is taken back: after its own release, long after it
    held it, or without having held it, a release naming this agent leaves the take to the agent."""
    await _three(w, {NAME_ME: 5 if how != "never held it" else 9, NAME_A: 8, NAME_B: 7})
    w.fake.members.update({(HOME, NAME_ME), (HOME, NAME_A), (HOME, NAME_B)})
    await w.tick()
    if how == "released it itself":
        assert (await lease.command(w.port, "release")).startswith("released")  # type: ignore[arg-type]
    if how == "released it, the echo late":  # past CLAIM_ECHO_SEC the view still names this agent
        real_claim = w.fake.claim

        async def unheard(*args: Any, **kwargs: Any) -> None:
            return None
        monkeypatch.setattr(w.fake, "claim", unheard)
        assert (await lease.command(w.port, "release")).startswith("released")  # type: ignore[arg-type]
        monkeypatch.setattr(w.fake, "claim", real_claim)
        await w.tick()
    if how == "held it too long ago":
        real = time.monotonic
        monkeypatch.setattr(time, "monotonic", lambda: real() + lease.HANDOVER_KEEP_SEC + 1)
    w.fake.server_now += 600
    w.fake.claims[HOME][NAME_B] = (7, w.fake.server_now - 100)
    w.fake.claims[HOME][NAME_ME] = (10, w.fake.server_now - 60)
    _released_to_me(w, NAME_A, 11)
    view = w.view()
    assert view is not None and view.awaited == NAME_ME
    before = w.fake.claims[HOME][NAME_ME]
    await w.tick()
    assert not lease.crown_held(NAME_ME) and w.fake.claims[HOME][NAME_ME] == before


_VECTORS = Path(__file__).resolve().parents[2] / "tests" / "vectors" / "crown-handover.json"


@pytest.mark.parametrize("case", json.loads(_VECTORS.read_text())["cases"], ids=lambda c: c["name"])
def test_the_handover_vectors_hold_as_on_the_bridge(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """#618: the holder after a release naming a taker, from the cases the bridge's
    presence.Claims.taker reads too (tests/vectors/crown-handover.json), so both decide alike."""
    from choirbus.nats_port import _awaited_of, _handover_of, _view_holder

    monkeypatch.setattr(lease, "crown_beat_sec", lambda: float(case["beat"]))
    last: dict[str, tuple[float, bool]] = {}
    got = None
    for ev in case["events"]:
        if ev.get("to"):
            got = (ev["name"], ev["to"], float(ev["at"]))
        last[ev["name"]] = (float(ev["at"]), bool(ev.get("take")))
    assert got is not None
    now, standing = float(case["now"]), ["b", "c", "a"]

    def pending(a: str) -> bool:
        at, take = last.get(a, (0.0, False))
        return take and now - at < natsbus.TAKE_PENDING_SEC

    within = now - max(got[2], last.get(got[1], (0.0, False))[0]) < 2 * lease.crown_beat_sec()
    handover, _ = _handover_of(got, now, "me", standing, pending)
    awaited = "" if handover is not None else _awaited_of(got, now, standing, within,
                                                          lambda a: last.get(a, (0.0, False))[0])
    assert _view_holder(standing, handover, within, awaited) == case["holder"]


def test_a_handover_is_spent_once_its_taker_took_and_claimed_plainly() -> None:
    """#618 (the read of #604): the taker's take after the handover marks it taken; a plain claim
    of the taker after that (its own release) ends it, so a take again does not jump the claim order
    by it; a plain claim before the take (a renewal), another agent's claim, or one not after the
    handover change nothing."""
    import types

    bus: Any = types.SimpleNamespace(_handovers={HOME: ("a", "b", 100.0)}, _handover_taken=set())
    spend = natsbus.NatsBus._spend_handover
    spend(bus, HOME, "b", False, 101.0)  # a renewal before the take
    spend(bus, HOME, "c", True, 102.0)  # another agent
    spend(bus, HOME, "b", True, 100.0)  # not after the handover
    assert bus._handovers[HOME] == ("a", "b", 100.0) and not bus._handover_taken
    spend(bus, HOME, "b", True, 105.0)
    assert HOME in bus._handover_taken and HOME in bus._handovers
    spend(bus, HOME, "b", False, 110.0)  # its release after the take
    assert HOME not in bus._handovers and not bus._handover_taken


async def test_a_crown_that_returns_after_a_nats_release_writes_gained(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#618, side point (a): a release over NATS writes `lost release` as the Mattermost path does;
    before, the log still held the crown, so one that came back before the beat noted it lapsed
    wrote no `gained`."""
    await _two(w, me_first=True)
    await w.tick()
    assert lease.crown_held(NAME_ME)
    assert await lease.command(w.port, "release") == "released"  # type: ignore[arg-type]
    w.fake.presence[NAME_A] = "offline"  # the other leaves: the crown comes back by the claim order
    lease._save_coord(NAME_ME, 0, 0, 0)  # the release's yield is over
    await w.tick()
    assert lease.crown_held(NAME_ME)
    log = crownlog.log_path()
    assert log is not None
    got = [(json.loads(ln)["event"], json.loads(ln)["way"]) for ln in log.read_text().splitlines()]
    assert got[-2:] == [("lost", "release"), ("gained", "nats")], got


# --- RT-6.53 step 6 (ADR-030 point 5, part B): whom a person's plain post wakes ------------------

def _circle(w: World, name: str, owner: str, *trusted: str) -> None:
    """`name`'s login record: its owner anchor and its trusted anchors (names alike)."""
    w.fake.owners[name] = owner
    w.fake.attestations[name] = natsbus.Attestation(owner, owner, ((owner, owner), *((t, t) for t in trusted)),
                                                    False, w.fake.server_now + 3600)


def test_whom_a_plain_post_wakes_by_itself() -> None:
    """RT-6.53 step 6: lease.plain_post_wakes. The holder where its list holds the person; else the
    first standing candidate in claim order whose list does; else the holder. An agent's post, an
    id without an anchor and a view without a holder: the holder, as before."""
    view = lease.CrownView(me="me", holder="a", candidates=("a", "me", "b"), claimants=("a", "me", "b"),
                           circles=(("a", frozenset({"carol", "dave"})), ("me", frozenset({"alice", "bob"})),
                                    ("b", frozenset({"erin", "bob", "frank"}))))
    wakes = {who: lease.plain_post_wakes(view, who) for who in
             ("hu:carol", "hu:dave", "hu:bob", "hu:frank", "hu:zed", "hu:", "b", "carol")}
    assert wakes == {"hu:carol": "a", "hu:dave": "a", "hu:bob": "me", "hu:frank": "b", "hu:zed": "a",
                     "hu:": "a", "b": "a", "carol": "a"}
    # nobody claims: nobody wakes, the starting point of RT-6.62 (ADR-026, proposed), which its open call changes
    assert lease.plain_post_wakes(lease.CrownView(me="me"), "hu:bob") == ""
    # no holder (only a foreign owner's agents, ADR-030 part C): the first claimant of the circle
    nobody = lease.CrownView(me="me", claimants=("x", "me"), circles=(("x", frozenset({"carol"})),
                                                                       ("me", frozenset({"bob"}))))
    assert lease.plain_post_wakes(nobody, "hu:bob") == "me" and lease.plain_post_wakes(nobody, "hu:zed") == ""
    # the holder outside the standing candidates (a handover's taker, #588) is read by its own circle
    taker = lease.CrownView(me="me", holder="t", candidates=("me",),
                            circles=(("me", frozenset({"bob"})), ("t", frozenset({"bob"}))))
    assert lease.plain_post_wakes(taker, "hu:bob") == "t"
    assert lease.my_owner_wakes(lease.CrownView(me="me", holder="a", candidates=("a", "me"),
                                                claimants=("a", "me"), circles=view.circles, my_anchor="alice")) == "you"
    assert lease.my_owner_wakes(lease.CrownView(me="me", holder="a", claimants=("a", "me"),
                                                circles=view.circles, my_anchor="dave")) == "a"
    assert lease.my_owner_wakes(lease.CrownView(me="me", holder="a")) == ""  # no own record
    from choirbus import nats_port
    assert lease.PERSON == nats_port.PERSON


async def _person_post(w: World, monkeypatch: pytest.MonkeyPatch, author: str,
                       text: str = "deploy now?") -> tuple[list[Any], list[dict[str, Any]], bool]:
    """A plain post by `author` in the home, as wait_for_events marks it and as the push decides
    it: (events, items marked by _crown_events, whether the push wakes this agent)."""
    from choirbus.mmjson import post_of
    from choirbus.websocket_inbox import ClassifiedEvent

    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    post = post_of({"id": "p" * 26, "user_id": author, "channel_id": WORK, "message": text,
                    "create_at": int(time.time() * 1000)})
    events = [ClassifiedEvent(kind="watched_channel", post=post)]
    items = await server._event_items(events)
    pushed = server._PushItem(dict(items[0]))
    pushed.event = events[0]
    pushed[server.channel.CHANNEL_ID] = WORK
    await server._crown_events(events, items)
    return events, items, await server._push_addressed(pushed)


async def test_a_plain_post_of_the_holders_circle_wakes_the_holder(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 6 (ADR-030 point 5): this session holds the crown; a person its list holds wakes
    it, marked for_crown, as before; a person only agent-a's list holds wakes agent-a, not the
    holder (it gets the post with its digest); a person nobody's list holds and an agent's plain
    post wake the holder (RT-6.16 step 5: no task from the former)."""
    claimant(w.fake, NAME_ME, 5)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice", "bob")
    _circle(w, NAME_A, "carol", "dave")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    _file_crown()
    view = w.view()
    assert view is not None and view.holder == NAME_ME and lease.crown_held(NAME_ME)
    assert dict(view.circles) == {NAME_ME: frozenset({"alice", "bob"}), NAME_A: frozenset({"carol", "dave"})}
    _, items, woke = await _person_post(w, monkeypatch, "hu:bob")
    assert woke and items[0].get("for_crown") is True and "for_circle" not in items[0]
    events, items, woke = await _person_post(w, monkeypatch, "hu:dave")
    assert not woke and "for_crown" not in items[0] and "for_circle" not in items[0]
    assert lease.plain_wake(NAME_ME, "hu:dave") == ""
    # agent-a's to receipt: the holder owes none, so it never yields over it (RT-6.38 step 5)
    assert await receipt._owes(w.port, events[0].post, NAME_ME, "agent-me", "trusted", False, "") == ""  # type: ignore[arg-type]
    _, items, woke = await _person_post(w, monkeypatch, "hu:zed")  # nobody's: the holder's
    assert woke and items[0].get("for_crown") is True
    assert lease.plain_wake(NAME_ME, NAME_A) == lease.WAKE_CROWN  # an agent's post: the holder, as before


async def test_a_plain_post_of_a_later_claimants_circle_wakes_it_for_circle(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 6 (ADR-030 point 5): agent-a of carol holds the crown; this session of alice
    stands second. bob, in this session's list and not in the holder's, wakes this session, marked
    for_circle and never for_crown; carol's own post and a person nobody's list holds do not wake
    it (the holder's); `who` says a post of alice wakes this session (my_owner_wakes)."""
    claimant(w.fake, NAME_ME, 20)
    claimant(w.fake, NAME_A, 10)
    claimant(w.fake, NAME_B, 30)
    _circle(w, NAME_ME, "alice", "bob")
    _circle(w, NAME_A, "carol", "dave")
    _circle(w, NAME_B, "erin", "bob", "frank")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.candidates == (NAME_A, NAME_ME, NAME_B)
    events, items, woke = await _person_post(w, monkeypatch, "hu:bob")
    assert woke and items[0].get("for_circle") is True and "for_crown" not in items[0]
    # its receipt is owed as an addressee's, never as the holder's (no self-yield over it)
    assert await receipt._owes(w.port, events[0].post, NAME_ME, "agent-me", "trusted", False, "") == receipt.ADDRESSED  # type: ignore[arg-type]
    assert server.channel.notification(items[0])["meta"]["for_circle"] == "true"
    for author in ("hu:carol", "hu:frank", "hu:zed"):  # the holder's, agent-b's, the holder's
        _, items, woke = await _person_post(w, monkeypatch, author)
        assert not woke and "for_circle" not in items[0] and "for_crown" not in items[0], author
    assert lease.plain_wake(NAME_ME, NAME_B) == ""  # an agent's post: the holder's, as before
    assert lease.my_owner_wakes(view) == "you"
    who = json.loads(await server.coordinator("who"))
    assert who["result"] == NAME_A and who["my_owner_wakes"] == "you"
    _circle(w, NAME_ME, "alice")  # bob leaves this session's list: agent-b is bob's first agent now
    assert lease.plain_post_wakes(w.view(), "hu:bob") == NAME_B  # type: ignore[arg-type]


async def test_a_plain_post_wakes_the_persons_own_agent_in_another_persons_home(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 steps 1 and 6 (ADR-030 part C, second amendment), through NatsPort and holder_order:
    in carol's home only carol's agent holds; alice's agent (this session) is a claimant whose
    list holds alice's person, so alice's plain post wakes it for_circle, not the holder's agent;
    and where no agent of the home's owner is there, nobody holds and it is woken all the same."""
    claimant(w.fake, NAME_ME, 20)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice")
    _circle(w, NAME_A, "carol")
    for n in (NAME_ME, NAME_A):
        w.fake.attestations[n] = dataclasses.replace(w.fake.attestations[n], home_owner="carol")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.candidates == (NAME_A,)
    assert view.claimants == (NAME_A, NAME_ME)
    _, items, woke = await _person_post(w, monkeypatch, "hu:alice")
    assert woke and items[0].get("for_circle") is True and "for_crown" not in items[0]
    # carol's agent is gone: nobody holds, and alice's post still reaches alice's agent
    w.fake.presence[NAME_A] = "offline"
    view = w.view()
    assert view is not None and view.holder == "" and "home owner's agent" in view.why
    _, items, woke = await _person_post(w, monkeypatch, "hu:alice")
    assert woke and items[0].get("for_circle") is True
    # a record that states no home owner (an older login service): nobody holds, the wake stays
    w.fake.presence[NAME_A] = "online"
    for n in (NAME_ME, NAME_A):
        w.fake.attestations[n] = dataclasses.replace(w.fake.attestations[n], home_owner="")
    w.fake.attestation_of = lambda agent: w.fake.attestations.get(agent)  # type: ignore[method-assign]
    view = w.view()
    assert view is not None and view.holder == "" and "no home owner is stated" in view.why
    _, items, woke = await _person_post(w, monkeypatch, "hu:alice")
    assert woke and items[0].get("for_circle") is True


async def test_a_claimant_whose_record_states_another_home_does_not_stand(w: World) -> None:
    """RT-6.53 step 1 (ADR-030 part C): the record's home owner counts only for the home the record
    states. A claim lasts 24 h: an agent that claimed here and then logged in for its own home (same
    NATS name) has a record whose home_owner is its own owner's, which says nothing of this home."""
    claimant(w.fake, NAME_ME, 20)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "carol")
    _circle(w, NAME_A, "mallory")  # claimed first, now states its own home, owned by itself
    w.fake.attestations[NAME_ME] = dataclasses.replace(w.fake.attestations[NAME_ME], home_owner="carol")
    w.fake.attestations[NAME_A] = dataclasses.replace(w.fake.attestations[NAME_A], home_owner="mallory")
    w.fake.homes[NAME_A] = "elsewhere"
    await lease.home_id(w.port)  # type: ignore[arg-type]
    view = w.view()
    # carol's agent states this home but the home's owner is read from each record for its own home:
    # here both owners are their own home's, so only the one whose record states this home stands
    assert view is not None and view.candidates == (NAME_ME,) and view.holder == NAME_ME
    w.fake.homes.pop(NAME_A)
    view = w.view()
    assert view is not None and view.holder == NAME_A  # the same record, stated for this home: stands


async def test_the_turn_hooks_wake_follows_the_circle_rule(w: World) -> None:
    """RT-6.53 step 6, #1057: `/v1/wake` (turnend.wake, the turn hooks of a session without the
    push) decides a person's plain post as the push does (lease.plain_wake): agent-a of carol holds
    the crown, this session of alice stands second. bob, in this session's list, wakes it (the
    first agent of his circle); carol's post is the holder's, so it only goes into this session's
    digest; a person nobody's list holds is the holder's too."""
    claimant(w.fake, NAME_ME, 20)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice", "bob")
    _circle(w, NAME_A, "carol", "dave")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    view = w.view()
    assert view is not None and view.holder == NAME_A and view.me == NAME_ME
    assert lease.plain_wakes_listener("hu:bob", holds=False) is True  # the first of bob's circle
    assert lease.plain_wakes_listener("hu:carol", holds=False) is False  # the holder's
    assert lease.plain_wakes_listener("hu:zed", holds=False) is False  # nobody's: the holder's
    assert lease.plain_wakes_listener(NAME_A, holds=False) is False  # an agent's post: the crown's rule
    assert lease.plain_wakes_listener(NAME_A, holds=True) is True
    # the same through the listener's rules: the post wakes at once for bob only
    now = int(time.time() * 1000)

    def plain(author: str) -> dict[str, Any]:
        return {"id": "p1", "user_id": author, "create_at": now - 1000, "message": "what is next?"}

    def woken(author: str, holds: bool = False) -> dict[str, Any]:
        return turnend.wake([plain(author)], [], me=NAME_ME, username="agent-me", since_ms=now - 5000,
                            coordinator=holds, digest_sec=1800,
                            plain=lambda p: lease.plain_wakes_listener(str(p["user_id"]), holds))

    assert woken("hu:bob")["wake"] is True and woken("hu:bob")["reason"] == "addressed"
    assert woken("hu:carol")["wake"] is False
    # this session holding the crown (a view without a holder of another circle): its own people
    assert turnend.wake([plain("hu:zed")], [], me=NAME_ME, username="agent-me", since_ms=now - 5000,
                        coordinator=True, digest_sec=1800)["reason"] == "addressed"  # no `plain`: as before


async def test_a_change_of_the_circles_rechecks_the_held_posts(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 6: a login record that arrives moves a person's plain post to this session; the
    next tick sees the circles change and re-checks the held posts as on a crown move."""
    claimant(w.fake, NAME_ME, 20)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice")
    _circle(w, NAME_A, "carol")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    came: list[bool] = []

    async def crown_came() -> None:
        came.append(True)

    monkeypatch.setattr(lease, "_crown_came", crown_came)
    monkeypatch.setattr(lease, "_circles_seen", None)
    await w.tick()
    await w.tick()
    assert came == []  # nothing changed
    _circle(w, NAME_ME, "alice", "bob")
    await w.tick()
    assert came == [True]


def _post_by(author: str, pid: str) -> Any:
    from choirbus.mmjson import post_of
    return post_of({"id": pid * 26, "user_id": author, "channel_id": WORK, "message": "deploy now?",
                    "create_at": int(time.time() * 1000)})


async def test_the_circles_agent_types_and_owes_an_answer_for_its_post(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 6: for a post its circle takes (for_circle), the second claimant shows typing
    in its home (RT-6.5), the delivery counts for its sign-off (RT-6.2 step 2) and the post waits
    for its answer (unanswered)."""
    from choirbus import ownpost, unanswered

    claimant(w.fake, NAME_ME, 20)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice", "bob")
    _circle(w, NAME_A, "carol")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    events, items, woke = await _person_post(w, monkeypatch, "hu:bob")
    assert woke and items[0].get("for_circle") is True
    assert await server._plain_post_mine(w.port, NAME_ME, events[0])  # type: ignore[arg-type]
    delivered: list[str] = []
    waiting: list[str] = []
    monkeypatch.setattr(ownpost, "delivered", lambda uid, _events: delivered.append(uid))
    monkeypatch.setattr(unanswered, "add", lambda uid, post, **k: waiting.append(post.id))
    await server._note_delivered(events, items)
    await server._note_unanswered(events, items)
    assert delivered == [NAME_ME] and waiting == [events[0].post.id]


async def test_the_holder_neither_types_nor_yields_over_another_circles_post(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 6, RT-6.38 step 5: this session holds; a post agent-a's circle takes shows no
    typing here and is owed no receipt, so the silent holder's self-yield never fires over it; a
    post of its own circle is owed as the crown's, as before."""
    from choirbus import life

    claimant(w.fake, NAME_ME, 5)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice", "bob")
    _circle(w, NAME_A, "carol", "dave")
    await lease.home_id(w.port)  # type: ignore[arg-type]
    _file_crown()
    events, _, woke = await _person_post(w, monkeypatch, "hu:dave")
    assert not woke and not await server._plain_post_mine(w.port, NAME_ME, events[0])  # type: ignore[arg-type]
    theirs, mine = _post_by("hu:dave", "q"), _post_by("hu:bob", "r")
    await receipt.arrived(w.port, theirs, NAME_ME, False)  # type: ignore[arg-type]
    await receipt.arrived(w.port, mine, NAME_ME, False)  # type: ignore[arg-type]
    assert theirs.id not in receipt._owed and theirs.id not in receipt._crown_owed
    assert mine.id in receipt._crown_owed  # the contrast: the holder's own circle, as before
    receipt._owed.pop(mine.id)
    receipt._crown_owed.discard(mine.id)
    monkeypatch.setattr(life, "ack_wait_sec", lambda: 0)
    assert not await receipt.silent_holder(w.port, NAME_ME)  # type: ignore[arg-type]


async def test_a_renewal_that_keeps_its_place_goes_out_only_to_a_fleet_that_reads_it(w: World) -> None:
    """RT-6.38 step 1 (0.131.0): a host before 0.131.0 reads a renewal as a plain claim and moves
    the holder behind, so with one such claimant in the order (a card without a version counts as
    one) the renewal is a plain claim, as before; and past RENEW_SINCE_MAX_SEC (one rotation a
    week) it is plain for every host."""
    await _two(w, me_first=True)
    await w.tick()
    w.fake.presence[NAME_ME] = w.fake.presence[NAME_A] = "online"
    w.fake.cards[NAME_A] = natsbus.PresenceCard(release="v0.130.0 plugin")
    w.fake.server_now += lease.CLAIM_RENEW_SEC + 1
    await w.tick()
    assert w.fake.renewals == [] and len(w.fake.claimed_homes) == 1  # a plain claim: behind, the crown moves on
    await _two(w, me_first=True)  # again in front, the fleet current
    w.fake.cards.clear()
    w.fake.server_now += natsbus.RENEW_SINCE_MAX_SEC + 1
    w.fake.presence[NAME_ME] = w.fake.presence[NAME_A] = "online"
    await w.tick()
    assert w.fake.renewals == [] and len(w.fake.claimed_homes) == 2  # a week old: plain, the same on every host


async def test_an_older_agent_whose_presence_lapsed_still_holds_the_renewal_back(w: World) -> None:
    """RT-6.38 step 1: the check reads every claim the stream still keeps (24 h),
    not only the fresh presences: an agent on 0.130.0 that hung for a minute reads a renewal as
    a plain claim when it is back, and would hold the crown in its own view."""
    await _two(w, me_first=True)
    await w.tick()
    w.fake.members.add((HOME, NAME_B))
    w.fake.claims[HOME][NAME_B] = (7, w.fake.server_now)
    w.fake.presence.pop(NAME_B, None)  # no fresh presence: not a candidate now
    w.fake.cards[NAME_B] = natsbus.PresenceCard(release="v0.130.0 plugin")
    w.fake.presence[NAME_ME] = w.fake.presence[NAME_A] = "online"
    w.fake.server_now += lease.CLAIM_RENEW_SEC + 1
    await w.tick()
    assert w.fake.renewals == [] and len(w.fake.claimed_homes) == 1


async def test_who_holds_the_renewal_back_is_named_in_the_log_and_in_bus_info(
        w: World, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 1 (#1588): each agent that makes the renewal plain, with the version its card
    states or "none", in the log at the renewal and in bus_info as renewal_held_by; none, no field."""
    await _two(w, me_first=True)
    await w.tick()
    w.fake.cards.clear()
    w.fake.cards[NAME_ME] = w.fake.cards[NAME_A] = natsbus.PresenceCard(release="v0.131.0 plugin")
    assert lease.renewal_held() == {}
    w.fake.members.add((HOME, NAME_B))
    w.fake.claims[HOME][NAME_B] = (7, w.fake.server_now)
    w.fake.cards[NAME_A] = natsbus.PresenceCard(release="v0.130.0 plugin")
    w.fake.cards[NAME_B] = natsbus.PresenceCard()  # a card without a version
    held = {"renewal_held_by": [{"agent": a, "version": v} for a, v in sorted(
        [(NAME_A, "0.130.0"), (NAME_B, "none")])]}
    assert lease.renewal_held() == held

    async def none(client: Any) -> list[Any]:
        return []
    monkeypatch.setattr(compose, "has_nats_side", lambda client: True)  # on the bus (ADR-032)
    monkeypatch.setattr(server, "_get_client", lambda: w.inner)
    monkeypatch.setattr(server, "_guest_names", none)
    monkeypatch.setattr(server, "_own_channels", none)
    w.inner.trusted_source = "x"
    assert json.loads(await server.bus_info())["renewal_held_by"] == held["renewal_held_by"]
    w.fake.presence[NAME_ME] = w.fake.presence[NAME_A] = "online"
    w.fake.server_now += lease.CLAIM_RENEW_SEC + 1
    with caplog.at_level(logging.WARNING, "choirbus.nats_port"):
        await w.tick()
    assert w.fake.renewals == []
    assert f"{NAME_A} (version 0.130.0)" in caplog.text and f"{NAME_B} (version none)" in caplog.text
    w.fake.synced = False
    assert lease.renewal_held() == {}


# --- a post during the credential renewal (#1577) ---------------------------------------------------

async def test_the_holders_post_during_a_credential_renewal_waits_for_the_view_and_keeps_the_crown(
        w: World) -> None:
    """RT-6.38 step 2, RT-6.6 step 5 (#1577): every 14 min the bus closes its connection and opens
    a new one; until the presences are read again the view is unknown. A holder in a turn that
    posts just then waits for the view and posts with the 👑."""
    _file_crown()
    await lease.home_id(w.port)  # type: ignore[arg-type]
    assert lease.crown_held(NAME_ME)
    w.fake.connected = w.fake.synced = False  # NatsBus._close_old, then _open
    assert not lease.crown_held(NAME_ME)

    async def renewed() -> None:
        await asyncio.sleep(0.3)
        w.fake.connected = w.fake.synced = True

    back = asyncio.create_task(renewed())
    assert await lease.crown_here(w.port, NAME_ME)  # type: ignore[arg-type]
    await back


@pytest.mark.parametrize("then", ["stays unknown", "another holds it"])
async def test_a_post_never_shows_the_crown_in_doubt(
        w: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, then: str) -> None:
    """RT-6.6 step 5 (#1577): the wait is bounded; a view that stays unknown, or comes back with
    another holder, leaves the post plain, and the log says when the view stayed unknown."""
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 0.3, raising=False)
    _file_crown()
    await lease.home_id(w.port)  # type: ignore[arg-type]
    w.fake.synced = False
    if then == "another holds it":
        claimant(w.fake, NAME_A, 1)

    async def read() -> None:
        await asyncio.sleep(0.1)
        w.fake.synced = then == "another holds it"

    back = asyncio.create_task(read())
    assert not await lease.crown_here(w.port, NAME_ME)  # type: ignore[arg-type]
    await back
    assert ("judged without the crown" in caplog.text) is (then == "stays unknown")


@pytest.mark.parametrize("lost", ["another claim comes first", "its own release"])
async def test_a_post_shortly_after_the_crown_was_lost_carries_no_crown(
        w: World, monkeypatch: pytest.MonkeyPatch, lost: str) -> None:
    """RT-6.6 step 5 (#666): the crown is gone by the claims while the local lease still runs, before the
    next tick: the post has no 👑 in its text and none in its props."""
    from choirbus.mmjson import post_of

    sent: list[tuple[str, dict[str, Any]]] = []

    async def post(message: str, **kw: Any) -> Post:
        sent.append((message, kw.get("props") or {}))
        return post_of({"id": "p" * 26, "message": message, "user_id": NAME_ME, "channel_id": WORK, "create_at": 1})

    monkeypatch.setattr(w.port, "post", post)
    await _two(w, me_first=True)
    await w.tick()
    await server.post_as_bot(w.port, "STATUS · merging")  # type: ignore[arg-type]
    if lost == "another claim comes first":
        claimant(w.fake, NAME_A, 1, bot_id=BOT_A, owner="alice")
    else:
        w.fake.claims[HOME][NAME_ME] = (99, w.fake.server_now)  # moved behind, as its release does
    assert lease.crown_until(NAME_ME) > time.time()  # the local lease has not run out
    await server.post_as_bot(w.port, "STATUS · merged")  # type: ignore[arg-type]
    (before, crowned), (after, plain) = sent
    crown = a2a.symbol(Mark.CROWN)
    assert before.startswith(crown) and crowned["a2a"]["crown"]
    assert crown not in after and "crown" not in plain.get("a2a", {})


async def test_a_session_without_a_crown_mirror_does_not_wait(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only a holder's post waits for an unknown view (#1577)."""
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 30.0, raising=False)
    w.fake.synced = False
    assert not await asyncio.wait_for(lease.crown_here(w.port, NAME_ME), 1)  # type: ignore[arg-type]


async def test_bus_info_does_not_wait_for_an_unknown_view(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """A diagnosis answers at once, also on a broken connection (#1577)."""
    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    _file_crown()
    await lease.home_id(w.port)  # type: ignore[arg-type]
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 30.0)
    w.fake.connected = w.fake.synced = False
    out = await asyncio.wait_for(server.bus_info(), 5)
    assert json.loads(out)["crown"] is False


# --- what is judged during the renewal: a person's plain post and @crown-<home> (#1577) --------------

def _renewing(w: World) -> "asyncio.Task[None]":
    """The connection is being renewed now; the view is back after a moment."""
    w.fake.connected = w.fake.synced = False

    async def renewed() -> None:
        await asyncio.sleep(0.3)
        w.fake.connected = w.fake.synced = True

    return asyncio.create_task(renewed())


async def _holder_and_peer(w: World, *, me_first: bool = True) -> None:
    claimant(w.fake, NAME_ME, 5 if me_first else 20)
    claimant(w.fake, NAME_A, 10)
    _circle(w, NAME_ME, "alice", "bob")
    _circle(w, NAME_A, "carol")
    await lease.home_id(w.port)  # type: ignore[arg-type]


@pytest.mark.parametrize("path", ["push", "wait_for_events"])
async def test_a_persons_post_during_the_holders_renewal_is_still_for_crown(
        w: World, monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    """RT-6.6 step 5 (#1577): a holder in a turn judges a person's plain post once the view is back,
    not while the connection is renewed: the push wakes it and wait_for_events marks it."""
    await _holder_and_peer(w)
    _file_crown()
    events, items, _ = await _person_post(w, monkeypatch, "hu:bob")
    pushed = server._PushItem({k: v for k, v in items[0].items() if k != "for_crown"})
    pushed.event = events[0]
    pushed[server.channel.CHANNEL_ID] = WORK
    back = _renewing(w)
    if path == "push":
        assert await server._push_addressed(pushed)
        assert pushed.get("for_crown") is True
    else:
        item = dict(pushed)
        await server._view_before_judging(events)
        await server._crown_events(events, [item])
        assert item.get("for_crown") is True
    await back


async def test_a_persons_post_of_a_peers_circle_waits_too_and_wakes_it(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.53 step 6 (#1577): a session that is not the holder waits as well: the view alone says
    that a person's post is for it (for_circle)."""
    await _holder_and_peer(w, me_first=False)
    events, items, _ = await _person_post(w, monkeypatch, "hu:bob")
    pushed = server._PushItem({k: v for k, v in items[0].items() if k != "for_circle"})
    pushed.event = events[0]
    pushed[server.channel.CHANNEL_ID] = WORK
    back = _renewing(w)
    assert await server._push_addressed(pushed) and pushed.get("for_circle") is True
    await back


async def test_the_listeners_look_does_not_wait_for_an_unknown_view(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.2 step 4 (#1577): /v1/wake consumes nothing and is asked again at the next poll, so its look
    judges at once while the connection is renewed."""
    await _holder_and_peer(w)
    _file_crown()
    events, items, _ = await _person_post(w, monkeypatch, "hu:bob")
    pushed = server._PushItem({k: v for k, v in items[0].items() if k != "for_crown"})
    pushed.event = events[0]
    pushed[server.channel.CHANNEL_ID] = WORK
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 30.0)
    w.fake.connected = w.fake.synced = False
    assert not await asyncio.wait_for(server._push_addressed(pushed, look=True), 5)


async def test_crown_alias_during_the_senders_renewal_names_the_holder(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.6 step 5 (#1577): @crown-<home> written while the sender's connection is renewed waits
    for the view and names the holder, not plain words."""
    await _holder_and_peer(w, me_first=False)
    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    back = _renewing(w)
    text, note = await server._crown_alias(w.port, f"@crown-{w.port.work_channel_name} please look")
    assert "@crown-" not in text and text.startswith("@"), note
    await back


async def test_a_view_that_stays_unknown_holds_up_one_post_only(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """After a wait that ran out, the next posts are judged at once until the view is known (#1577)."""
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 0.3)
    w.fake.synced = False
    await lease.view_back(NAME_ME, anyone=True)
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 30.0)
    await asyncio.wait_for(lease.view_back(NAME_ME, anyone=True), 1)
    w.fake.synced = True
    await lease.view_back(NAME_ME, anyone=True)
    assert not lease._view_gave_up


async def test_a_view_seen_again_ends_the_give_up(w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.6 step 5 (#1577): a wait that ran out is over once anything saw the view again, also
    where no later call had to wait: the next renewal is waited for."""
    await _holder_and_peer(w)
    _file_crown()
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 0.3)
    w.fake.synced = False
    await lease.view_back(NAME_ME, anyone=True)
    w.fake.synced = True
    assert lease.crown_held(NAME_ME)  # a tick's look at the view, no wait
    monkeypatch.setattr(lease, "VIEW_WAIT_SEC", 30.0)
    back = _renewing(w)
    assert await lease.coordinates_in(w.port, NAME_ME, WORK)  # type: ignore[arg-type]
    await back


async def test_the_holders_inbox_does_not_gate_as_a_worker_during_the_renewal(w: World) -> None:
    """RT-6.16 step 2, RT-6.6 step 5 (#1577): the holder is never gated where it routes, also for a
    post that arrives while its connection is renewed."""
    await _holder_and_peer(w)
    _file_crown()
    back = _renewing(w)
    assert await lease.coordinates_in(w.port, NAME_ME, WORK)  # type: ignore[arg-type]
    await back


async def _inbox_with_a_persons_post(w: World, monkeypatch: pytest.MonkeyPatch,
                                     kind: str = "watched_channel") -> tuple[Any, list[str]]:
    """The holder's own inbox (server._get_inbox) with a person's plain post queued, and the posts
    it handed over."""
    from choirbus.mmjson import post_of
    from choirbus.websocket_inbox import ClassifiedEvent

    await _holder_and_peer(w)
    _file_crown()
    monkeypatch.setattr(server, "_get_client", lambda: w.port)
    monkeypatch.setattr(server, "_inbox", None)
    inbox = server._get_inbox()

    async def connected(**_: Any) -> bool:
        return True

    monkeypatch.setattr(inbox, "ensure_connected", connected)
    handed: list[str] = []
    monkeypatch.setattr(inbox, "handled", lambda post: handed.append(post.id))
    post = post_of({"id": "p" * 26, "user_id": "hu:bob", "channel_id": WORK, "message": "deploy now?",
                    "create_at": int(time.time() * 1000)})
    inbox._queue.put_nowait(ClassifiedEvent(kind=kind, post=post))
    return inbox, handed


async def test_a_wait_for_events_cancelled_while_it_waits_for_the_view_loses_nothing(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.2, RT-6.6 step 5 (#1577): Esc during the wait for the view: the post was not handed
    over, and the next call gets it, marked for_crown."""
    inbox, handed = await _inbox_with_a_persons_post(w, monkeypatch)
    w.fake.synced = False  # the renewal

    call = asyncio.create_task(server.wait_for_events(timeout_sec=1))
    await asyncio.sleep(0.3)
    assert not call.done() and inbox._queue.empty()  # taken, and waiting for the view
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert not handed and inbox._queue.qsize() == 1 and not inbox._out

    w.fake.synced = True
    out = json.loads(await server.wait_for_events(timeout_sec=1))
    assert [(i["post"]["message"], i.get("for_crown")) for i in out if "post" in i] == [("deploy now?", True)]
    assert handed == ["p" * 26]


async def test_a_failing_wait_before_the_hand_over_does_not_keep_the_events_back(
        w: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.2 (#1577): an error while waiting for the view is logged and the post is handed over;
    put back, it would fail every later call."""
    inbox, handed = await _inbox_with_a_persons_post(w, monkeypatch)

    async def broken(_uid: str, *, anyone: bool = False, **_: Any) -> None:
        if anyone:  # the wait before the hand-over; coordinates_in waits for a holder only
            raise RuntimeError("no NATS name")

    monkeypatch.setattr(lease, "view_back", broken)
    out = json.loads(await server.wait_for_events(timeout_sec=1))
    assert [i["post"]["message"] for i in out if "post" in i] == ["deploy now?"]
    assert handed == ["p" * 26] and not inbox._out and "no NATS name" in caplog.text


# --- what a cancelled wait_for_events leaves behind: nothing (#1582) --------------------------------

def _booked(monkeypatch: pytest.MonkeyPatch, inbox: Any) -> dict[str, list[Any]]:
    """What a hand-over books: the 👀, the post to answer, the typing shown and ended."""
    seen: dict[str, list[Any]] = {"eyes": [], "to_answer": [], "typing": [], "stopped": []}
    monkeypatch.setattr(receipt, "delivered", lambda ids: seen["eyes"].extend(ids))
    monkeypatch.setattr(unanswered, "add", lambda uid, post, **_: seen["to_answer"].append(post.id))
    monkeypatch.setattr(inbox, "start_typing", lambda cid, root="": seen["typing"].append(root))
    monkeypatch.setattr(inbox, "stop_typing", lambda: seen["stopped"].append(True))
    return seen


@pytest.mark.parametrize("kind", ["watched_channel", "mention"])  # typing: by the result, or by the hand-over
@pytest.mark.parametrize("at", ["_event_items", "_typing_for_task", "_crown_events", "_note_unanswered",
                                "_note_delivered"])
async def test_a_wait_for_events_cancelled_while_the_result_is_built_books_nothing(
        w: World, monkeypatch: pytest.MonkeyPatch, at: str, kind: str) -> None:
    """RT-6.2 step 2 (#1582): Esc while the result is built, at each step that waits: nothing is
    handed over, no 👀, no typing left; the next call returns the post once and books it once."""
    inbox, handed = await _inbox_with_a_persons_post(w, monkeypatch, kind)
    seen = _booked(monkeypatch, inbox)
    real = getattr(server, at)
    reached = asyncio.Event()

    async def hang(*a: Any, **kw: Any) -> Any:
        reached.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(server, at, hang)
    call = asyncio.create_task(server.wait_for_events(timeout_sec=1))
    await asyncio.wait_for(reached.wait(), 5)
    stops = len(seen["stopped"])
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    assert not handed and not seen["eyes"] and inbox._queue.qsize() == 1 and not inbox._out
    assert len(seen["stopped"]) == stops + 1
    if at != "_note_delivered":  # the step after the post to answer is written
        assert not seen["to_answer"]

    monkeypatch.setattr(server, at, real)
    for key in seen:
        seen[key].clear()
    out = json.loads(await server.wait_for_events(timeout_sec=1))
    assert [i["post"]["message"] for i in out if "post" in i] == ["deploy now?"]
    assert handed == seen["eyes"] == seen["to_answer"] == ["p" * 26]
    assert seen["typing"] == ["p" * 26] and inbox._queue.empty() and not inbox._out


async def test_a_wait_for_events_that_fails_while_building_hands_the_events_over(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.2 (#1582): an error is no cancel: put back, the post would fail every later call."""
    inbox, handed = await _inbox_with_a_persons_post(w, monkeypatch)

    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("no authors")

    monkeypatch.setattr(server, "_event_items", broken)
    with pytest.raises(RuntimeError):
        await server.wait_for_events(timeout_sec=1)
    assert handed == ["p" * 26] and inbox._queue.empty() and not inbox._out
