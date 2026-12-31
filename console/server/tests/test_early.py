"""#1349 (RT-6.43 steps 4 and 14): a person's credential renewed early, when an agent of theirs
or one that trusts them is in a home the credential does not have, and as a safety net when an
answer finds its right missing or refused. The live halves are test_nats_live.py's."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from choirbus.natsbus import PresenceCard, encode_presence

from console_server import app, auth, config, early
from console_server.app import Console
from console_server.fleet import Fleet
from console_server.nats_read import PersonReader, View
from test_answers import SETTINGS, A, B, Feed, body_of, fleet_of, post, view_of
from test_member_answers import member_console

SPACING = early.SESSION_SEC   # as shipped, before any test shortens it


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(early, "SETTLE_SEC", 0.0)
    monkeypatch.setattr(early, "SESSION_SEC", 0.0)


def attest(feed: Feed, agent: str, people: list[str], home: str) -> None:
    """The login service's attestation: the owner first, then whom the agent trusts."""
    owner, *trusted = people
    feed(f"presence.attest.{agent}.v1", json.dumps(
        {"v": 1, "agent": agent, "home": home, "owner": {"anchor": owner, "name": owner},
         "trusted": [{"anchor": a, "name": a} for a in trusted], "cut": False,
         "iat": int(time.time()), "exp": 10**12}).encode())


async def settle(seconds: float = 0.05) -> None:
    await asyncio.sleep(seconds)


def open_limits() -> early.Limits:
    return early.Limits(early.Limit(gap=0.0), early.Limit(gap=0.0))


def trigger_of(fleet: Fleet, anchor: str, limits: early.Limits | None = None) -> early.Trigger:
    return early.Trigger(limits or open_limits(), lambda: fleet.answer_homes(anchor))


def delivered(t: early.Trigger, fleet: Fleet, agent: str, anchor: str) -> None:
    """As the reader hands an attestation's delivery on."""
    t.delivered(fleet.delivered_home(f"presence.attest.{agent}.v1", anchor))


def renewed(t: early.Trigger, iat: int) -> None:
    """A renewal as the reader tells it: the connect, the new login's record, standing."""
    dial = t.dialing()
    t.issued(iat, iat + 900)
    t.ready(dial)


# --- the trigger ------------------------------------------------------------------------------

def test_only_the_attestation_names_a_home_and_only_to_its_owner_and_the_trusted() -> None:
    """An agent's presence, ask record, claims and membership name no home for a renewal; an
    attestation names it to the owner and whom it trusts, and to nobody else."""
    f = Fleet()
    feed = Feed(f)
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a",
                                               PresenceCard(release="v0.111.0")))
    feed(f"presence.member.newhome.{A}", b'{"v": 1}')
    feed(f"presence.crown.newhome.{A}", b'{"v": 1}')
    assert f.answer_homes("dion") == set()
    attest(feed, A, ["dion", "carol"], "dev")
    attest(feed, B, ["erin"], "ops")
    assert f.answer_homes("dion") == {"dev"} and f.answer_homes("carol") == {"dev"}
    assert f.answer_homes("mallory") == set() == f.answer_homes(None)


async def test_a_new_home_renews_once_and_a_second_person_gets_nothing(quick) -> None:
    """A home the credential misses asks for one renewal. A renewal that did not bring it (the
    record came, the home is known and counts as covered) asks for no further one, nor does the
    same record replayed. A person with no relation to the agent is never asked."""
    f = Fleet()
    feed = Feed(f)
    attest(feed, A, ["dion"], "dev")
    dion, mallory = trigger_of(f, "dion"), trigger_of(f, "mallory")
    for t, anchor in ((dion, "dion"), (mallory, "mallory")):
        renewed(t, 100)
        delivered(t, f, A, anchor)
    await settle()
    assert not dion.due.is_set()                 # known when the record came
    attest(feed, B, ["dion"], "newhome")
    for t, anchor in ((dion, "dion"), (mallory, "mallory")):
        delivered(t, f, B, anchor)
    await settle()
    assert dion.due.is_set() and not mallory.due.is_set()
    renewed(dion, 200)
    for _ in range(3):
        dion.issued(200, 1100)
        delivered(dion, f, B, "dion")
        attest(feed, B, ["dion"], "newhome")       # the agent's next credential
    await settle()
    assert not dion.due.is_set() and dion.missing() == set()


async def test_a_replayed_record_covers_nothing_new(quick) -> None:
    """A consumer made anew replays the login's record: the home that came meanwhile is still
    missing from the credential."""
    f = Fleet()
    feed = Feed(f)
    t = trigger_of(f, "dion")
    renewed(t, 100)
    attest(feed, A, ["dion"], "newhome")
    t.issued(100, 1000)
    delivered(t, f, A, "dion")
    await settle()
    assert t.due.is_set()


async def test_a_home_tried_stays_tried_until_a_scheduled_renewal(quick) -> None:
    homes = {"newhome"}
    t = early.Trigger(open_limits(), lambda: set(homes))
    homes.clear()
    renewed(t, 100)
    homes.add("newhome")
    t.delivered("newhome")
    await settle()
    assert t.due.is_set()
    t.dialing()                  # the renewal's connect failed: no record, not standing
    t.delivered("newhome")
    await settle()
    assert not t.due.is_set() and t.missing() == set()
    t.scheduled()
    assert t.missing() == {"newhome"}


async def test_one_sessions_home_triggered_renewals_are_spaced(quick, monkeypatch) -> None:
    """A second new home soon after a renewal waits until SESSION_SEC (30 s) after it."""
    assert SPACING == 30.0
    monkeypatch.setattr(early, "SESSION_SEC", 0.4)
    homes: set[str] = set()
    t = early.Trigger(open_limits(), lambda: set(homes))
    renewed(t, 100)
    homes.add("one")
    t.delivered("one")
    await asyncio.wait_for(t.due.wait(), 0.2)     # the first one does not wait
    first = time.monotonic()
    renewed(t, 200)
    homes.add("two")
    t.delivered("two")
    await settle(0.2)
    assert not t.due.is_set()
    await asyncio.wait_for(t.due.wait(), 1)
    assert time.monotonic() - first >= 0.39


# --- the limit across sessions ----------------------------------------------------------------

def test_fifty_sessions_leave_the_login_limit_to_the_logins() -> None:
    """An agent that trusts 50 people makes their sessions renew at once, all from the console's
    one address, and then all answer. The login service takes 1 login a second, 30 at once, per
    address (callout/limit.go): with both limits used up, a login every 2 s beside them and the
    50 sessions' scheduled renewals never find the bucket empty."""
    limits = early.Limits()
    at = 1000.0
    logins = [at + 2 * n for n in range(100)] + [at + 12 * n for n in range(50)]
    for limit in (limits.home, limits.answer):
        waits = [limit.reserve(now=at) for _ in range(50)]
        assert waits[:early.BURST] == [0.0] * early.BURST
        assert waits[early.BURST:] == [early.GAP_SEC * n for n in range(1, 51 - early.BURST)]
        logins += [at + w for w in waits]
    bucket, last, lowest = 30.0, at, 30.0
    for t in sorted(logins):
        bucket, last = min(30.0, bucket + (t - last)) - 1, t
        lowest = min(lowest, bucket)
    assert lowest >= 1


def test_a_slot_not_within_the_wait_is_not_taken() -> None:
    limit = early.Limit(gap=10.0, burst=1)
    assert limit.reserve(5.0, now=0.0) == 0.0
    assert limit.reserve(5.0, now=0.0) is None
    assert limit.reserve(5.0, now=5.0) == 5.0     # the refusal took nothing


async def test_fifty_sessions_renew_spread_in_time(quick) -> None:
    f = Fleet()
    feed = Feed(f)
    limits = early.Limits(early.Limit(gap=0.01, burst=5))
    triggers = [trigger_of(f, "dion", limits) for _ in range(50)]
    for t in triggers:
        renewed(t, 100)
    attest(feed, A, ["erin", "dion"], "newhome")
    started = time.monotonic()
    for t in triggers:
        delivered(t, f, A, "dion")
    fired: list[float] = []

    async def one(t: early.Trigger) -> None:
        await t.due.wait()
        fired.append(time.monotonic() - started)

    await asyncio.wait_for(asyncio.gather(*(one(t) for t in triggers)), 5)
    fired.sort()
    assert fired[-1] >= 0.44                       # 45 slots after the first five, 0.01 s apart
    assert all(n < 5 + at / 0.01 + 1 for n, at in enumerate(fired))


# --- the safety net: one renewal, one resend --------------------------------------------------

def reader_with(homes: set[str], outcomes: list[str], brings: bool = True) -> tuple[PersonReader, list[str]]:
    """A reader whose publishes are `outcomes` in turn, and whose renewal (when asked for)
    stands at once, unless `brings` is False."""
    settings = config.Settings(public_url="http://127.0.0.1:8747", login_off=True,
                               nats_url="nats://127.0.0.1:1")

    async def renew(refresh: str) -> auth.Tokens:
        return auth.Tokens("a", refresh)

    r = PersonReader(settings, auth.Tokens("a", "r"), renew, View("presence"),
                     until=time.time() + 3600, on_end=lambda: None,
                     early_limits=open_limits())
    r.early = early.Trigger(r.early.limits, lambda: homes)
    r.anchor = "dion"
    r._task = asyncio.get_running_loop().create_future()  # type: ignore[assignment]  # running
    published: list[str] = []

    async def send(subject: str, body, what: str) -> str:
        published.append(subject.split(".")[2])
        return outcomes.pop(0)

    async def renewals() -> None:
        while brings:
            await r.early.due.wait()
            renewed(r.early, int(time.time()) + len(published))

    r._send = send  # type: ignore[method-assign]
    r._renewals = asyncio.create_task(renewals())  # type: ignore[attr-defined]
    return r, published


def an_answer(home: str = "newhome"):
    from console_server import answers
    return answers.decode_request(json.dumps({"ask": f"n1:{home}:7", "choice": "go",
                                              "card": "c" * 64}).encode())


async def test_a_refused_answer_goes_out_once_more_after_one_renewal(quick) -> None:
    r, published = reader_with({"newhome"}, ["refused", "sent"])
    assert await r.answer(an_answer(), "Dion") == "sent"
    assert published == ["newhome", "newhome"] and r.early.standing == 1


@pytest.mark.parametrize("first", ["sent", "unavailable"])
async def test_an_answer_that_may_have_arrived_is_never_sent_again(quick, first) -> None:
    """Only NATS' refusal says nothing was delivered: a timeout or an unclear outcome asks for
    no renewal and no second publish."""
    r, published = reader_with({"newhome"}, [first])
    assert await r.answer(an_answer(), "Dion") == first
    assert published == ["newhome"] and r.early.dials == 0 and not r.early.due.is_set()


async def test_a_home_that_stays_refused_renews_no_second_time(quick) -> None:
    r, published = reader_with({"newhome"}, ["refused"] * 3)
    assert await r.answer(an_answer(), "Dion") == "refused"
    assert await r.answer(an_answer(), "Dion") == "refused"
    assert len(published) == 3 and r.early.dials == 1


async def test_a_refusal_in_a_home_no_attestation_names_renews_nothing(quick) -> None:
    """The ask id's home is the asking agent's own claim."""
    r, published = reader_with({"dev"}, ["refused"])
    assert await r.answer(an_answer(), "Dion") == "refused"
    assert published == ["newhome"] and r.early.dials == 0


async def test_a_renewal_that_does_not_come_in_time_leaves_todays_code(quick, monkeypatch) -> None:
    monkeypatch.setattr(early, "ANSWER_WAIT_SEC", 0.05)
    r, published = reader_with({"newhome"}, ["refused"], brings=False)
    assert await r.answer(an_answer(), "Dion") == "refused"
    assert published == ["newhome"] and r.early.due.is_set()


async def test_the_replaced_connection_waits_for_a_send_but_not_long(quick, monkeypatch) -> None:
    """A renewal's old connection closes after what is being sent over it, and after
    IN_FLIGHT_SEC anyway, so a right that was taken away does not last."""
    monkeypatch.setattr(early, "IN_FLIGHT_SEC", 0.2)
    r, _ = reader_with(set(), [])
    closed: list[float] = []

    class Old(Conn):
        async def close(self) -> None:
            closed.append(time.monotonic())

    async def send(seconds: float) -> float:
        async with r._answering:
            await asyncio.sleep(seconds)
            return time.monotonic()

    for held, least, at_most in ((0.05, 0.04, 0.18), (1.0, 0.19, 0.6)):
        sending = asyncio.create_task(send(held))
        await settle(0.0)
        start = time.monotonic()
        await early.retire(Old(), r._answering)
        assert least <= closed[-1] - start < at_most
        sending.cancel()


@pytest.mark.parametrize("logout", [False, True])
async def test_a_replaced_connection_that_never_drains_is_closed(quick, monkeypatch, logout) -> None:
    """A callback that hangs (#1453): closed after DRAIN_SEC, or at once at a logout."""
    monkeypatch.setattr(early, "DRAIN_SEC", 30.0 if logout else 0.1)

    class Stuck(Conn):
        async def drain(self) -> None:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:    # as nats-py's drain does
                pass

    old = Stuck()
    retiring = asyncio.create_task(early.retire(old, asyncio.Lock()))
    await settle()
    if logout:
        retiring.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(retiring, 1)
    else:
        await asyncio.wait_for(retiring, 1)
    assert old.is_closed


# --- the route ---------------------------------------------------------------------------------

@pytest.fixture
async def console() -> Console:
    c = Console(SETTINGS)
    await c.start()
    try:
        yield c
    finally:
        await c.stop()


async def test_a_member_without_the_right_is_renewed_and_answers_once(console, monkeypatch) -> None:
    """answer_until 0 (no home yet at the issue): the route asks for one renewal, the new record
    names the right, the answer goes out once; the same answer meanwhile gets the same result."""
    f, _feed = fleet_of()
    view, reader = view_of(f)
    member_console(console, monkeypatch, view, reader)
    reader.answer_until = 0
    asked: list[str] = []

    class Trigger:
        standing = 0

        def pending(self, home: str) -> bool:
            return False

        async def renew_for(self, home: str, since: int) -> bool:
            asked.append(home)
            await settle()
            reader.answer_until = int(time.time()) + 60
            return True

    reader.early = Trigger()  # type: ignore[attr-defined]
    first, second = await asyncio.gather(post(console, body_of()), post(console, body_of()))
    assert first[0] == second[0] == 202 and len(reader.sent) == 1
    assert asked and set(asked) == {"dev"}


async def test_a_logout_while_the_replaced_connection_waits_still_closes_it(quick) -> None:
    r, _ = reader_with(set(), [])
    old = Conn()
    async with r._answering:
        retiring = asyncio.create_task(early.retire(old, r._answering))
        await settle()
        assert not old.is_closed
        retiring.cancel()
        with pytest.raises(asyncio.CancelledError):
            await retiring
    assert old.is_closed


class Conn:
    def __init__(self) -> None:
        self.is_closed = False

    async def drain(self) -> None:
        await self.close()

    async def close(self) -> None:
        self.is_closed = True


@pytest.mark.parametrize("logout", [False, True])
async def test_a_renewal_of_the_reader_closes_the_old_connection_after_a_send(quick, logout) -> None:
    """The reader's own loop: an early renewal connects anew, then closes the old connection
    once what is being sent is out, and at a logout meanwhile too."""
    r, _ = reader_with(set(), [])
    r._task = None
    conns: list[Conn] = []

    async def dial(access: str, lost) -> Conn:
        conns.append(Conn())
        return conns[-1]

    async def subscribe(nc) -> None:
        r._issued.set()

    r.dial, r._subscribe = dial, subscribe  # type: ignore[method-assign,assignment]
    r.start()
    await settle()
    assert len(conns) == 1
    async with r._answering:
        r.early.due.set()
        await settle()
        assert len(conns) == 2 and not conns[0].is_closed
        if logout:
            await r.aclose()
            assert conns[0].is_closed and conns[1].is_closed
    await settle()
    assert conns[0].is_closed and conns[1].is_closed is logout
    await r.aclose()


async def test_the_wait_for_a_connections_end_or_its_renewal() -> None:
    t = early.Trigger(open_limits(), set)
    t._tried["newhome"] = 1
    closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    t.due.set()
    assert not await asyncio.wait_for(t.hold(closed, 10), 1)     # an early renewal
    assert t._tried                                              # not a scheduled one
    t.dialing()
    assert not await asyncio.wait_for(t.hold(closed, 0.01), 1)   # the time ran out
    assert not t._tried
    closed.set_result(None)
    assert await asyncio.wait_for(t.hold(closed, 10), 1)


def test_a_delivery_looks_at_its_own_attestation_alone() -> None:
    """What a delivery costs does not grow with the number of agents: the home it names is
    read from that attestation, and the whole fleet only once a renewal is due."""
    f = Fleet()
    feed = Feed(f)
    attest(feed, A, ["erin", "dion"], "dev")
    assert f.delivered_home(f"presence.attest.{A}.v1", "dion") == "dev"
    assert f.delivered_home(f"presence.attest.{A}.v1", "mallory") == ""
    assert f.delivered_home(f"presence.dion.{A}", "dion") == ""
    asked: list[int] = []
    t = early.Trigger(open_limits(), lambda: asked.append(1) or set())
    renewed(t, 100)
    asked.clear()
    t.delivered("")
    assert not asked and t._task is None


async def test_the_safety_net_has_its_own_limit(quick) -> None:
    """The home-triggered renewals' queue does not lock the safety net, and its own limit
    holds it."""
    r, published = reader_with({"newhome"}, ["refused", "sent"])
    r.early.limits.home = early.Limit(gap=1000.0, burst=1)
    r.early.limits.home.reserve()
    assert await r.answer(an_answer(), "Dion") == "sent"

    r, published = reader_with({"newhome"}, ["refused"])
    r.early.limits.answer = early.Limit(gap=1000.0, burst=1)
    r.early.limits.answer.reserve()
    assert await r.answer(an_answer(), "Dion") == "refused"
    assert published == ["newhome"] and r.early.dials == 0


async def test_all_sessions_of_the_console_share_the_limits() -> None:
    c = Console(config.Settings(public_url="http://127.0.0.1:8747", login_off=True,
                                nats_url="nats://127.0.0.1:1"))
    await c.start()
    try:
        for n in range(2):
            c._open_session(auth.Operator(username=f"u{n}", display="U", groups=(), sub=f"s{n}",
                                          auth_time=time.time()), auth.Tokens("a", "r"))
        one, two = [v.reader.early for v in c.sessions.views()]  # type: ignore[union-attr]
        assert one.limits is two.limits is c.early_limits
    finally:
        await c.stop()


@pytest.mark.parametrize("until", [0, None])
async def test_an_answer_whose_renewal_is_still_to_come_is_try_again(console, monkeypatch, until) -> None:
    """The renewal did not come within the answer's wait: 503 `unavailable`, not a new login,
    both before the publish (the record names no right) and after NATS refused it."""
    f, _feed = fleet_of()
    view, reader = view_of(f)
    member_console(console, monkeypatch, view, reader)
    reader.answer_until = until if until == 0 else int(time.time()) + 60
    reader.refused = until is None

    class Pending:
        standing = 0

        def pending(self, home: str) -> bool:
            return True

        async def renew_for(self, home: str, since: int) -> bool:
            return False

    reader.early = Pending()  # type: ignore[attr-defined]
    assert await post(console, body_of()) == (503, {"state": "unavailable"})
    assert reader.sent == []


async def test_pending_is_told_from_brought_nothing() -> None:
    t = early.Trigger(open_limits(), lambda: {"newhome"})
    assert t.pending("newhome") and not t.pending("other")    # not asked for yet
    t._tried["newhome"] = 1
    assert t.pending("newhome")                               # on its way
    renewed(t, 100)
    assert not t.pending("newhome")                           # came, and brought nothing


async def test_the_ask_is_checked_again_after_the_wait(console, monkeypatch) -> None:
    """The ask goes while the credential is renewed: nothing is published."""
    f, _feed = fleet_of()
    view, reader = view_of(f)
    member_console(console, monkeypatch, view, reader)
    reader.answer_until = 0

    class Trigger:
        standing = 0

        def pending(self, home: str) -> bool:
            return False

        async def renew_for(self, home: str, since: int) -> bool:
            view.fleet = Fleet()
            reader.answer_until = int(time.time()) + 60
            return True

    reader.early = Trigger()  # type: ignore[attr-defined]
    assert (await post(console, body_of()))[0] == 404
    assert reader.sent == []


async def test_a_second_wish_for_a_fresh_agent_waits_for_the_renewal_the_first_asked_for() -> None:
    """RT-6.70: two clicks in quick succession (crown, then reviewer) for an agent that started after the connect:
    the second waits for the credential the first asked for instead of being refused at once."""
    trig = early.Trigger(early.Limits(wish=early.Limit(gap=0.0)), lambda: {"dev"})
    first = asyncio.create_task(trig.renew_for_wish("dev", "a", 0))
    await settle()
    second = asyncio.create_task(trig.renew_for_wish("dev", "a", 0))
    await settle()
    assert not second.done() and trig.due.is_set()
    trig.ready(trig.dialing())
    assert await first and await second
    assert await trig.renew_for_wish("dev", "a", trig.standing) is False   # that renewal came: no second one


# --- the trust right of a home of the person's own agents (#1812) ----------------------------

def trust_view_of(t: early.Trigger, member: bool = False) -> Any:
    """A view whose reader is an operator's, with `t` as its early-renewal trigger (#1812)."""
    return SimpleNamespace(reader=SimpleNamespace(member=member, early=t))


async def test_a_home_of_their_agents_gets_one_renewal_of_the_trust_right() -> None:
    """#1812: ``renew_right`` renews for a home the caller names, no attested answer home
    needed; one per home until the next scheduled one, whatever came of it: no loop."""
    t = trigger_of(Fleet(), "dion")
    assert t.credential_iat is None
    renewed(t, 100)
    assert t.credential_iat == 100
    done = asyncio.ensure_future(t.renew_right("dev"))
    await settle()
    renewed(t, 200)
    assert await done is True
    assert await t.renew_right("dev") is False          # its renewal came, whatever it brought
    t.scheduled()
    done = asyncio.ensure_future(t.renew_right("dev"))
    await settle()
    renewed(t, 300)
    assert await done is True
    assert await early.renew_for_right(SimpleNamespace(), "dev") is False   # no trigger: nothing asked


async def test_the_trust_right_s_renewal_has_a_list_of_its_own() -> None:
    """#1812: what the answer right tried for a home does not count for the trust right: a
    home whose answer renewal came and brought nothing still gets its one renewal here."""
    t = trigger_of(Fleet(), "dion")
    renewed(t, 100)
    t._tried["dev"] = t.standing                        # the answer right's renewal stood already
    done = asyncio.ensure_future(t.renew_right("dev"))
    await settle()
    assert not done.done()                              # asked for, not refused at once
    renewed(t, 200)
    assert await done is True
    assert t._tried == {"dev": 1} and list(t._tried_right) == ["dev"]


async def test_the_trust_state_asks_for_the_first_home_not_tried(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1812: a home whose renewal brought nothing does not stand before the others: the next
    ask renews for the first home not tried yet, and a session where every one had its
    renewal asks for none."""
    monkeypatch.setattr(early, "ANSWER_WAIT_SEC", 0.05)
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    rows = [{"home": "dev", "last_login": 300}]
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 250))   # came, brought nothing
    got = await app._trust_state(trust_view_of(t), rows, person)
    assert got is not None and got["covered"] == []
    rows = [{"home": "dev", "last_login": 300}, {"home": "ops", "last_login": 350}]
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(trust_view_of(t), rows, person)
    assert got is not None and got["covered"] == ["dev", "ops"]           # asked for ops, the untried one
    assert list(t._tried_right) == ["dev", "ops"]
    dials = t.dials
    got = await app._trust_state(trust_view_of(t), [*rows, {"home": "dev", "last_login": 300}], person)
    assert t.dials == dials and t.right_untried({"dev", "ops"}) is None  # nothing more is asked


async def test_the_trust_state_covers_by_the_login_service_s_own_clock() -> None:
    """#1812 (``app._trust_state``): a home is covered where an agent of the person's held a
    credential already when the session's credential was issued (`last_login`, the login
    service's own clock, which read the trust index at the issue); a home that appeared after
    it is covered once the renewal lands."""
    person = auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat",
                           auth_time=time.time())
    rows = [{"home": "dev", "last_login": 100}, {"home": "ops", "last_login": 300}]
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    got = await app._trust_state(trust_view_of(t), rows, person)
    assert got["covered"] == ["dev"] and 0 < got["left"] <= 600
    # the home that appeared after the issue: the renewal the state asks for covers it
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(trust_view_of(t), rows, person)
    assert got["covered"] == ["dev", "ops"]


async def test_the_trust_state_without_a_renewal_or_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1812: a home whose renewal does not come stays uncovered, and none is asked for once
    the login's window is over (a renewal cannot bring the trust right); a session that sends
    per signature, a member's or a send-only one, covers every agent home."""
    monkeypatch.setattr(early, "ANSWER_WAIT_SEC", 0.05)
    person = auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat",
                           auth_time=time.time())
    rows = [{"home": "dev", "last_login": 100}, {"home": "ops", "last_login": 300}]
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    got = await app._trust_state(trust_view_of(t), rows, person)
    assert got["covered"] == ["dev"]        # ops was asked for and no renewal came within the wait
    stale = auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat",
                          auth_time=time.time() - 10_000)
    got = await app._trust_state(trust_view_of(t), rows, stale)
    assert got["left"] == 0 and got["covered"] == ["dev"]   # the window is over: none asked
    got = await app._trust_state(trust_view_of(t, member=True), rows, stale)
    assert got["covered"] == ["dev", "ops"]                  # a member sends per signature
    got = await app._trust_state(SimpleNamespace(reader=None), rows, person)
    assert got["covered"] == ["dev", "ops"]                 # so does a session without a reader


async def test_no_trust_state_before_the_session_s_own_record_came() -> None:
    """#1812: right after the login the reader has no record of its credential yet: the answer
    carries no `trust` then (an empty `covered` would keep every Save off), and nothing is
    renewed for it."""
    t = trigger_of(Fleet(), "dion")
    rows = [{"home": "dev", "last_login": 100}]
    assert await app._trust_state(trust_view_of(t), rows, _fresh_person()) is None
    assert t.dials == 0 and not t._tried_right and not t.right_homes
    renewed(t, 200)
    got = await app._trust_state(trust_view_of(t), rows, _fresh_person())
    assert got is not None and got["covered"] == ["dev"]


async def test_no_renewal_is_asked_for_once_the_window_is_over() -> None:
    """#1812: past the login's ten minutes a renewed credential carries no trust right, so the
    state asks for none; within them it does."""
    stale = auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat",
                          auth_time=time.time() - 10_000)
    rows = [{"home": "ops", "last_login": 300}]
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    got = await app._trust_state(trust_view_of(t), rows, stale)
    assert got == {"left": 0, "covered": []}
    assert not t._tried_right and t.right_untried({"ops"}) == "ops"   # nothing was asked
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(trust_view_of(t), rows, _fresh_person())
    assert got is not None and got["covered"] == ["ops"] and list(t._tried_right) == ["ops"]


async def test_an_agent_s_credential_of_the_same_second_counts_as_covered() -> None:
    """#1812: `last_login` equal to the issue of the console's credential is covered: the login
    service read the trust index at the issue, and its clock has whole seconds."""
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    rows = [{"home": "dev", "last_login": 200}]
    got = await app._trust_state(trust_view_of(t), rows, _fresh_person())
    assert got is not None and got["covered"] == ["dev"]
    assert not t._tried_right                                           # and no renewal was needed


def _fresh_person() -> auth.Operator:
    """A person whose login's trust window just began (#1812)."""
    return auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat",
                         auth_time=time.time())


async def test_a_home_once_covered_stays_it_while_the_agent_renews() -> None:
    """#1812: `last_login` names the issue of the agent's *current* credential, renewed at
    least every 15 minutes — a home the session once saw covered stays it while the login
    service lists it, and the console renews for it no more, however often the agent does."""
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    # the agent renewed after the console's credential: one renewal brings the right
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(trust_view_of(t), [{"home": "dev", "last_login": 250}], person)
    assert got["covered"] == ["dev"]
    assert t._tried_right == {"dev": 2}                  # that one renewal, nothing more since
    # the agent renews twice more: still covered, and no renewal of the console's is asked for
    got = await app._trust_state(trust_view_of(t), [{"home": "dev", "last_login": 260}], person)
    assert got["covered"] == ["dev"]
    got = await app._trust_state(trust_view_of(t), [{"home": "dev", "last_login": 270}], person)
    assert got["covered"] == ["dev"] and t._tried_right == {"dev": 2}


async def test_one_renewal_covers_two_homes_that_came_at_once() -> None:
    """#1812: two homes new in the list at once share the one renewal: the newer credential
    read the trust index after both agents held theirs."""
    person = _fresh_person()
    rows = [{"home": "dev", "last_login": 100},
            {"home": "ops", "last_login": 300}, {"home": "lab", "last_login": 350}]
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(trust_view_of(t), rows, person)
    assert got["covered"] == ["dev", "lab", "ops"]
    assert list(t._tried_right) == ["lab"]        # one renewal for both of them


async def test_a_home_that_left_and_returns_is_checked_anew(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#1812: a home that leaves the list drops from the session's memory; when it returns,
    with a new agent, its right is checked anew — a renewal asked for."""
    monkeypatch.setattr(early, "ANSWER_WAIT_SEC", 0.05)
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    got = await app._trust_state(trust_view_of(t), [{"home": "dev", "last_login": 100}], person)
    assert got["covered"] == ["dev"]
    got = await app._trust_state(trust_view_of(t), [{"home": "ops", "last_login": 500}], person)
    assert got["covered"] == []                   # dev left: the memory forgets it
    got = await app._trust_state(trust_view_of(t),
                                 [{"home": "ops", "last_login": 500},
                                  {"home": "dev", "last_login": 600}], person)
    assert got["covered"] == []                   # dev is back with a new agent: checked anew
    assert "dev" in t._tried_right                      # its renewal was asked for


async def test_the_memory_survives_a_slower_ask_of_the_same_session() -> None:
    """#1812: two asks of one session that overlap (two tabs) — the slower holds the older list and
    waits for its renewal; it must not delete from the memory what the faster asked for in the
    meantime, and its answer names the homes of its own list only."""
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    older = [{"home": "dev", "last_login": 100}, {"home": "lab", "last_login": 300}]
    newer = [{"home": "ops", "last_login": 100}]
    slow = asyncio.ensure_future(app._trust_state(trust_view_of(t), older, person))
    await settle()
    assert "lab" in t._tried_right                      # the slower ask waits for the renewal of "lab"
    got = await app._trust_state(trust_view_of(t), newer, person)
    assert got["covered"] == ["ops"]              # the faster ask covers "ops" meanwhile
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await slow
    assert got["covered"] == ["dev", "lab"]       # its own list, cut with it
    assert t.right_homes == {"dev", "lab", "ops"}  # nothing deleted, only added


# --- the trust right of an open home without an agent (#1902) ---------------------------------

def waiting_view_of(t: early.Trigger | None, listed: Any, heard: bool = True, member: bool = False) -> Any:
    """A view that read the person's open homes, with a reader whose consumer of their own records
    was heard (a login service from 0.134.0) or not."""
    reader = SimpleNamespace(member=member, early=t, own_trust=SimpleNamespace(heard=heard))
    return SimpleNamespace(reader=reader, open_homes=None if listed is None else frozenset(listed))


async def test_the_trust_state_names_the_open_homes_without_an_agent() -> None:
    """#1902 (RT-6.52 step 10a, 1b): from 0.134.0 the login's credential also writes the open homes
    the person owns or belongs to, with no agent of theirs there: `waits` names them and `covered`
    holds those the session's credential has. The homes the session saw first count as covered;
    one that comes later is covered by the one early renewal the state asks for; one that left
    the list (halted, retired, left) is in neither any more."""
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    rows = [{"home": "dev", "last_login": 100}]
    got = await app._trust_state(waiting_view_of(t, {"dev", "lab", "ops"}), rows, person)
    assert got["covered"] == ["dev", "lab", "ops"] and got["waits"] == ["lab", "ops"]
    assert t.dials == 1                                   # no renewal was asked for
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(waiting_view_of(t, {"dev", "lab", "new", "ops"}), rows, person)
    assert got["covered"] == ["dev", "lab", "new", "ops"] and got["waits"] == ["lab", "new", "ops"]
    assert list(t._tried_right) == ["new"]
    got = await app._trust_state(waiting_view_of(t, {"dev", "new"}), rows, person)
    assert got["covered"] == ["dev", "new"] and got["waits"] == ["new"]


async def test_a_later_open_home_is_not_covered_before_its_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1902: the credential names the homes of its issue, so a home that came since is written
    only by a newer one; none is asked for once the login's window is over, and the page's
    fresh login brings one then."""
    monkeypatch.setattr(early, "ANSWER_WAIT_SEC", 0.05)
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    await app._trust_state(waiting_view_of(t, {"lab"}), [], _fresh_person())
    got = await app._trust_state(waiting_view_of(t, {"lab", "new"}), [], _fresh_person())
    assert got["covered"] == ["lab"] and got["waits"] == ["lab", "new"]    # asked for, did not come
    stale = auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat",
                          auth_time=time.time() - 10_000)
    dials = t.dials
    got = await app._trust_state(waiting_view_of(t, {"lab", "new", "newer"}), [], stale)
    assert got == {"left": 0, "covered": ["lab"], "waits": ["lab", "new", "newer"]} and t.dials == dials
    renewed(t, 500)                                       # the scheduled one
    got = await app._trust_state(waiting_view_of(t, {"lab", "new", "newer"}), [], _fresh_person())
    assert got["covered"] == ["lab", "new", "newer"]


async def test_an_older_login_service_gives_no_home_without_an_agent() -> None:
    """#1902: a login service before 0.134.0 refuses the publish in a home without an agent, and
    it makes no consumer of the person's own records either: where the reader never heard that
    one, or the person's homes were not read, the state is the one of #1812, agent homes only."""
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    rows = [{"home": "dev", "last_login": 100}]
    got = await app._trust_state(waiting_view_of(t, {"dev", "lab"}, heard=False), rows, person)
    assert got == {"left": got["left"], "covered": ["dev"]}
    got = await app._trust_state(waiting_view_of(t, None), rows, person)
    assert got == {"left": got["left"], "covered": ["dev"]}
    got = await app._trust_state(trust_view_of(t), rows, person)           # a reader without the consumer's word
    assert got == {"left": got["left"], "covered": ["dev"]}


async def test_the_open_homes_are_bounded_as_the_login_service_bounds_them() -> None:
    """#1902: 64 homes at most (`directory.TrustHomesMax`), the agents' homes first and never cut,
    then the others by name while there is room."""
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    listed = {f"h{n:02d}" for n in range(70)}
    rows = [{"home": "zz-a", "last_login": 100}, {"home": "zz-b", "last_login": 100}]
    got = await app._trust_state(waiting_view_of(t, listed), rows, person)
    assert got["waits"] == [f"h{n:02d}" for n in range(62)]
    assert got["covered"] == [*got["waits"], "zz-a", "zz-b"]
    many = [{"home": f"a{n:02d}", "last_login": 100} for n in range(64)]
    got = await app._trust_state(waiting_view_of(t, listed), many, person)
    assert "waits" not in got and len(got["covered"]) == 64


async def test_a_session_that_sends_per_signature_covers_every_waiting_home() -> None:
    """#1902: a member's credential is made at the send, so it names every home the login service
    gives then; a session without a reader cannot tell the login service's release."""
    person = _fresh_person()
    got = await app._trust_state(waiting_view_of(None, {"lab"}, member=True), [{"home": "dev"}], person)
    assert got["covered"] == ["dev", "lab"] and got["waits"] == ["lab"]
    got = await app._trust_state(SimpleNamespace(reader=None, open_homes=frozenset({"lab"})), [{"home": "dev"}], person)
    assert got == {"left": got["left"], "covered": ["dev"]}


def test_the_open_homes_of_the_login_service_s_list() -> None:
    """#1902: open is neither halted nor retired, of the homes the person owns and of those they
    belong to; an answer that is no list names none."""
    doc = {"owned": [{"name": "dev"}, {"name": "old", "retired": {"by": "s"}}, {"name": "stop", "halt": {"why": "x"}}, "junk"],
           "member": [{"name": "team", "state": "active"}, {"name": "paused", "state": "halted"},
                      {"name": "gone", "state": "retired"}, {"name": 7}],
           "offered": [{"name": "offer"}]}
    assert app._open_homes(doc) == frozenset({"dev", "team"})
    assert app._open_homes({"owned": "x"}) == frozenset() and app._open_homes(None) is None


def test_the_consumer_of_the_own_records_is_heard_from_its_first_heartbeat() -> None:
    """#1902: the login service makes that consumer from 0.134.0, the release that also gives the
    trust right in an open home without an agent."""
    from console_server import owntrust
    own = owntrust.OwnTrust("trust", now=0.0)
    own.join(1, now=0.0)
    assert own.heard is False
    own.take("deliver", b"", {"Status": "100", "Nats-Last-Consumer": "0"}, None, 1, now=1.0)
    assert own.heard is True



async def test_a_list_not_known_yet_is_no_empty_one() -> None:
    """#1902: before the person's homes are read, or the consumer of their own records is heard,
    nothing is known of the open homes: the first list that is known is the session's first, so
    its homes count as older than the credential and no renewal is asked for them."""
    person = _fresh_person()
    for unknown in (lambda t: waiting_view_of(t, None), lambda t: waiting_view_of(t, {"dev", "lab"}, heard=False)):
        t = trigger_of(Fleet(), "dion")
        renewed(t, 200)
        rows = [{"home": "dev", "last_login": 100}]
        got = await app._trust_state(unknown(t), rows, person)
        assert got == {"left": got["left"], "covered": ["dev"]}
        got = await app._trust_state(waiting_view_of(t, {"dev", "lab", "ops"}), rows, person)
        assert got["covered"] == ["dev", "lab", "ops"] and got["waits"] == ["lab", "ops"]
        assert t.dials == 1 and not t._tried_right        # no renewal was asked for


async def test_a_failed_read_of_the_homes_forgets_no_home_seen() -> None:
    """#1902: an answer of `GET /v1/homes` that is none drops the session's list until the next
    read; the homes seen before it are no later ones after it, and one known to be empty stays a
    first list: a home that comes after it waits for its renewal."""
    person = _fresh_person()
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    await app._trust_state(waiting_view_of(t, {"lab"}), [], person)
    got = await app._trust_state(waiting_view_of(t, None), [], person)
    assert got == {"left": got["left"], "covered": []}
    got = await app._trust_state(waiting_view_of(t, {"lab"}), [], person)
    assert got["covered"] == ["lab"] and t.dials == 1 and not t._tried_right
    t = trigger_of(Fleet(), "dion")
    renewed(t, 200)
    got = await app._trust_state(waiting_view_of(t, set()), [], person)    # known, and empty
    assert got == {"left": got["left"], "covered": []}
    asyncio.get_running_loop().call_later(0.0, lambda: renewed(t, 400))
    got = await app._trust_state(waiting_view_of(t, {"new"}), [], person)
    assert got["covered"] == ["new"] and list(t._tried_right) == ["new"]


async def test_a_list_unknown_for_a_while_keeps_the_waiting_homes_covered() -> None:
    """#1902: a home whose agent ended stays covered as a waiting one by the session's memory
    alone. A state made while the list is unknown names no waiting home, and takes none from
    that memory: the home is covered again with the next known list, without a renewal."""
    person = _fresh_person()
    for unknown in (lambda t: waiting_view_of(t, None), lambda t: waiting_view_of(t, {"dev", "lab"}, heard=False)):
        t = trigger_of(Fleet(), "dion")
        renewed(t, 200)
        await app._trust_state(waiting_view_of(t, {"dev", "lab"}), [{"home": "dev", "last_login": 100}], person)
        got = await app._trust_state(waiting_view_of(t, {"dev", "lab"}), [], person)   # the agent ended
        assert got["covered"] == ["dev", "lab"] and got["waits"] == ["dev", "lab"]
        got = await app._trust_state(unknown(t), [], person)
        assert got == {"left": got["left"], "covered": []}
        got = await app._trust_state(waiting_view_of(t, {"dev", "lab"}), [], person)
        assert got["covered"] == ["dev", "lab"] and got["waits"] == ["dev", "lab"]
        assert t.dials == 1 and not t._tried_right        # no renewal was asked for
        # a home that left a known list is forgotten as before
        got = await app._trust_state(waiting_view_of(t, {"lab"}), [], person)
        assert got["covered"] == ["lab"] and t.right_homes == {"lab"}
