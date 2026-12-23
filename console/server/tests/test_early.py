"""#1349 (RT-6.43 steps 4 and 14): a person's credential renewed early, when an agent of theirs
or one that trusts them is in a home the credential does not have, and as a safety net when an
answer finds its right missing or refused. The live halves are test_nats_live.py's."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from choirbus.natsbus import PresenceCard, encode_presence

from console_server import auth, config, early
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


def trigger_of(fleet: Fleet, anchor: str, limit: early.Limit | None = None) -> early.Trigger:
    return early.Trigger(limit or early.Limit(gap=0.0), lambda: fleet.answer_homes(anchor))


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
    for t in (dion, mallory):
        renewed(t, 100)
        t.homes_changed()
    await settle()
    assert not dion.due.is_set()                 # known when the record came
    attest(feed, B, ["dion"], "newhome")
    for t in (dion, mallory):
        t.homes_changed()
    await settle()
    assert dion.due.is_set() and not mallory.due.is_set()
    renewed(dion, 200)
    for _ in range(3):
        dion.issued(200, 1100)
        dion.homes_changed()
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
    t.homes_changed()
    await settle()
    assert t.due.is_set()


async def test_a_home_tried_stays_tried_until_a_scheduled_renewal(quick) -> None:
    homes = {"newhome"}
    t = early.Trigger(early.Limit(gap=0.0), lambda: set(homes))
    homes.clear()
    renewed(t, 100)
    homes.add("newhome")
    t.homes_changed()
    await settle()
    assert t.due.is_set()
    t.dialing()                  # the renewal's connect failed: no record, not standing
    t.homes_changed()
    await settle()
    assert not t.due.is_set() and t.missing() == set()
    t.scheduled()
    assert t.missing() == {"newhome"}


async def test_one_sessions_home_triggered_renewals_are_spaced(quick, monkeypatch) -> None:
    """A second new home soon after a renewal waits until SESSION_SEC (30 s) after it."""
    assert SPACING == 30.0
    monkeypatch.setattr(early, "SESSION_SEC", 0.4)
    homes: set[str] = set()
    t = early.Trigger(early.Limit(gap=0.0), lambda: set(homes))
    renewed(t, 100)
    homes.add("one")
    t.homes_changed()
    await asyncio.wait_for(t.due.wait(), 0.2)     # the first one does not wait
    first = time.monotonic()
    renewed(t, 200)
    homes.add("two")
    t.homes_changed()
    await settle(0.2)
    assert not t.due.is_set()
    await asyncio.wait_for(t.due.wait(), 1)
    assert time.monotonic() - first >= 0.39


# --- the limit across sessions ----------------------------------------------------------------

def test_fifty_sessions_leave_the_login_limit_to_the_logins() -> None:
    """An agent that trusts 50 people makes their sessions renew at once, all from the console's
    one address. The login service takes 1 login a second, 30 at once, per address
    (callout/limit.go): with the early renewals spread, a login every 2 s beside them and the
    50 sessions' scheduled renewals never find the bucket empty, and keep over half its burst."""
    limit = early.Limit()
    at = 1000.0
    waits = [limit.reserve(now=at) for _ in range(50)]
    assert waits[:early.BURST] == [0.0] * early.BURST
    assert waits[early.BURST:] == [early.GAP_SEC * n for n in range(1, 51 - early.BURST)]
    logins = [at + w for w in waits] + [at + 2 * n for n in range(100)] + [at + 12 * n for n in range(50)]
    bucket, last, lowest = 30.0, at, 30.0
    for t in sorted(logins):
        bucket, last = min(30.0, bucket + (t - last)) - 1, t
        lowest = min(lowest, bucket)
    assert lowest >= 15


def test_a_slot_not_within_the_wait_is_not_taken() -> None:
    limit = early.Limit(gap=10.0, burst=1)
    assert limit.reserve(5.0, now=0.0) == 0.0
    assert limit.reserve(5.0, now=0.0) is None
    assert limit.reserve(5.0, now=5.0) == 5.0     # the refusal took nothing


async def test_fifty_sessions_renew_spread_in_time(quick) -> None:
    f = Fleet()
    feed = Feed(f)
    limit = early.Limit(gap=0.01, burst=5)
    triggers = [trigger_of(f, "dion", limit) for _ in range(50)]
    for t in triggers:
        renewed(t, 100)
    attest(feed, A, ["erin", "dion"], "newhome")
    started = time.monotonic()
    for t in triggers:
        t.homes_changed()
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
                     early_limit=early.Limit(gap=0.0))
    r.early = early.Trigger(r.early.limit, lambda: homes)
    r._task = asyncio.get_running_loop().create_future()  # type: ignore[assignment]  # running
    published: list[str] = []

    async def publish_once(req, name: str) -> str:
        published.append(req.home)
        return outcomes.pop(0)

    async def renewals() -> None:
        while brings:
            await r.early.due.wait()
            renewed(r.early, int(time.time()) + len(published))

    r._answer_once = publish_once  # type: ignore[method-assign]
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

    class Old:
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

        async def renew_for(self, home: str, since: int) -> bool:
            asked.append(home)
            await settle()
            reader.answer_until = int(time.time()) + 60
            return True

    reader.early = Trigger()  # type: ignore[attr-defined]
    first, second = await asyncio.gather(post(console, body_of()), post(console, body_of()))
    assert first[0] == second[0] == 202 and len(reader.sent) == 1
    assert asked and set(asked) == {"dev"}
