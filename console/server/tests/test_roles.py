"""The steering roles on the console (RT-6.70, #1643): the marks of the card's role symbols from the
owner's wishes, the holder's role record and the reviewer's `review`, and `POST /v1/fleet/wish` with
its checks and its one retry on a fresh credential."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from choirbus import roles
from choirbus.natsbus import PresenceCard, encode_claim, encode_presence

import test_answers
from test_answers import A, B, NOW, Feed, view_of
from console_server import auth, early, homes, roles_view, wishes
from console_server import trustsend
from console_server.fleet import Fleet
from console_server.nats_read import PersonReader

console = test_answers.console
PATH = "/v1/fleet/wish"
C = "c" * 25


def att(agent: str, owner: str = "dion", home_owner: str = "dion", home: str = "dev") -> tuple[str, bytes]:
    return f"presence.attest.{agent}.v1", json.dumps(
        {"v": 1, "agent": agent, "home": home, "home_owner": home_owner, "owner": {"anchor": owner, "name": owner},
         "trusted": [], "cut": False, "iat": 1, "exp": int(NOW + 900)}).encode()


def presence(agent: str, owner: str = "dion", release: str = "v0.134.0", state: str = "working",
             review: dict[str, Any] | None = None, pattern: str | None = None) -> tuple[str, bytes]:
    body = json.loads(encode_presence("online", "", agent[:5], PresenceCard(release=release, state=state,
                                                                            pattern=pattern)))
    if review is not None:
        body["review"] = review
    return f"presence.{owner}.{agent}", json.dumps(body).encode()


def wish(agent: str = A, role: str = "reviewer", want: str = "on", iat: int = int(NOW) - 60,
         anchor: str = "dion", term: int = 3600) -> tuple[str, bytes]:
    body = roles.Wish(role, want, iat, iat + term).to_json()
    return f"presence.wish.dev.{agent}.{role}.{anchor}", json.dumps(body).encode()


def record(writer: str = B, reviewers: tuple[roles.Reviewer, ...] = (),
           outcomes: tuple[roles.Outcome, ...] = ()) -> tuple[str, bytes]:
    body = roles.RoleRecord(reviewers, outcomes).to_json()
    return f"presence.role.dev.{writer}", json.dumps(body).encode()


def member(agent: str) -> tuple[str, bytes]:
    return f"presence.member.dev.{agent}", encode_claim()


def fleet(*rows: tuple[str, bytes], crown: str | None = B, **a: Any) -> tuple[Fleet, Feed]:
    """A, dion's agent, and B, dion's coordinator, in dion's home dev."""
    f = Fleet()
    feed = Feed(f)
    for row in (presence(A, **a), presence(B), att(A), att(B), member(A), member(B), *([] if crown is None else [
            (f"presence.crown.dev.{crown}", encode_claim())]), *rows):
        feed(*row)
    return f, feed


def marks(f: Fleet, agent: str = A, anchor: str = "dion") -> dict[str, Any]:
    got = next(c for c in f.cards(anchor) if c["name"] == agent)["roles"]
    assert isinstance(got, dict)
    return got


ACTIVE = roles.Reviewer(A, int(NOW) - 100, "active")
ENDING = roles.Reviewer(A, int(NOW) - 100, "ending", int(NOW) + 500)


def test_a_wished_role_is_dim_until_the_holder_lists_it_and_the_host_echoes_it() -> None:
    f, feed = fleet(wish())
    assert marks(f) == {"mine": True, "crown": None,
                        "reviewer": {"state": "wanted", "until": (int(NOW) + 3540) * 1000}}
    feed(*record(reviewers=(ACTIVE,), outcomes=(roles.Outcome(A, "reviewer", int(NOW) - 60, "done"),)))
    assert marks(f)["reviewer"] == {"state": "wanted"}                  # listed, not yet echoed
    feed(*presence(A, review={"state": "active"}))
    assert marks(f)["reviewer"] == {"state": "active"}
    feed(*wish(want="end", iat=int(NOW) - 5))                           # removal pending pulses
    assert marks(f)["reviewer"] == {"state": "ending", "until": (int(NOW) + 3595) * 1000}
    feed(*record(reviewers=(ACTIVE,), outcomes=(roles.Outcome(A, "reviewer", int(NOW) - 5, "declined", "busy"),)))
    assert marks(f)["reviewer"] == {"state": "active", "why": "declined", "note": "busy"}
    feed(*record(reviewers=(ENDING,)))
    feed(*presence(A, review={"state": "ending", "until": int(NOW) + 500}))
    assert marks(f)["reviewer"] == {"state": "ending", "until": (int(NOW) + 500) * 1000}


def test_a_consumer_made_anew_forgets_the_role_records() -> None:
    """The roles go with the claims: after the consumer is made anew only what the new consumer
    replays stands — a role record it may never re-deliver leaves no mark."""
    f, feed = fleet(wish())
    assert "until" in marks(f)["reviewer"]                 # the wish's own dim state
    feed(*record(reviewers=(ACTIVE,), outcomes=(roles.Outcome(A, "reviewer", int(NOW) - 60, "done"),)))
    assert marks(f)["reviewer"] == {"state": "wanted"}     # the record's outcome ends the dim until
    # the consumer is made anew and replays the wish, but not the record
    anew = f"$JS.ACK.PRESENCE.console.1.10.1.{int((NOW + 1) * 1e9)}.0"
    f.on_delivery(*wish(), anew, "PRESENCE", "console", anew=True)
    mark = marks(f)["reviewer"]
    assert mark["state"] == "wanted" and "until" in mark   # back to the wish's dim state: the record is gone


@pytest.mark.parametrize("card,why", [({"release": "v0.133.0"}, "old_host"), ({"state": "idle"}, "agent_idle"),
                                      ({}, "")])
def test_why_a_wanted_reviewer_waits(card: dict[str, Any], why: str) -> None:
    f, _ = fleet(wish(), **card)
    assert marks(f)["reviewer"].get("why", "") == why


def test_nobody_wears_the_crown() -> None:
    f, _ = fleet(wish(), wish(role="crown"), crown=None)
    assert marks(f)["reviewer"]["why"] == marks(f)["crown"]["why"] == "no_holder"


def test_an_off_symbol_says_declined_or_expired() -> None:
    f, feed = fleet()
    feed(*wish(iat=int(NOW) - 4000), at=NOW - 4000)     # published then, lapsed since
    assert marks(f)["reviewer"] == {"state": "off", "why": "expired"}
    feed(*wish())
    feed(*record(outcomes=(roles.Outcome(A, "reviewer", int(NOW) - 60, "declined", "no other agent free"),)))
    assert marks(f)["reviewer"] == {"state": "off", "why": "declined", "note": "no other agent free"}


def test_the_crown_symbol() -> None:
    f, feed = fleet(wish(role="crown"))
    assert marks(f)["crown"]["state"] == "wanted" and marks(f, B)["crown"] == {"state": "active"}
    feed(*wish(B, "crown", "end"))
    assert marks(f, B)["crown"]["state"] == "ending"


def test_without_a_coordinator_only_a_worn_crown_shows_and_the_host_alone_lights_a_reviewer() -> None:
    f, feed = fleet(wish(role="crown"), pattern="ad-hoc")
    assert marks(f)["crown"] is None and marks(f, B)["crown"] == {"state": "ending", "why": "no_coordinator"}
    feed(*wish(B, "crown", "end"))      # an open wish to end it: nobody takes the crown over either
    assert marks(f, B)["crown"] == {"state": "ending", "until": (int(NOW) - 60 + 3600) * 1000, "why": "no_coordinator"}
    feed(*presence(A, pattern="ad-hoc", review={"state": "active"}))
    assert marks(f)["reviewer"] == {"state": "active"}


def test_a_record_counts_from_the_holder_since_its_claim_else_the_newest_of_the_owners_agents() -> None:
    f, feed = fleet()
    feed(*presence(A, review={"state": "active"}))
    feed(*presence(C, "erin"))
    feed(*att(C, owner="erin"))
    feed(*member(C))
    feed(*record(C, reviewers=(ACTIVE,)))                  # another person's agent wrote it
    assert marks(f)["reviewer"] == {"state": "wanted"}
    feed(*record(A, reviewers=(ACTIVE,)))                  # an earlier holder of the owner's
    assert marks(f)["reviewer"] == {"state": "active"}
    feed(*record(B))                                       # the holder's own wins
    assert marks(f)["reviewer"] == {"state": "wanted"}


def test_another_persons_agent_or_anchor_gets_no_wish_and_no_button() -> None:
    f, feed = fleet(wish(anchor="erin"))
    assert marks(f)["reviewer"] is None and marks(f, anchor="erin")["mine"] is False
    feed(*att(A, owner="erin"))
    feed(*wish())
    assert marks(f)["reviewer"] is None and marks(f)["mine"] is False


def test_reviewers_is_what_a_counting_host_states_and_unknown_is_not_no() -> None:
    f, feed = fleet()

    def of(agent: str) -> Any:
        return next(c for c in f.cards("dion") if c["name"] == agent)["reviewers"]

    def states(value: object, owner: str = "dion") -> None:
        subject, data = presence(A, owner)
        feed(subject, json.dumps({**json.loads(data), "reviewers": value}).encode())

    assert of(A) is None                                   # an older host states nothing
    for stated, shown in (("designated", True), ("none", False), (None, None), (True, None), ("yes", None),
                          (["none"], None)):
        states(stated)
        assert of(A) is shown
    feed(*att(A, owner="erin"))
    states("designated", "erin")
    assert of(A) is None                                   # another owner's agent does not count


def says_reviewers(feed: Feed, value: str | None, **a: Any) -> None:
    subject, data = presence(A, **a)
    extra = {} if value is None else {"reviewers": value}
    feed(subject, json.dumps({**json.loads(data), **extra}).encode())


def test_without_a_coordinator_a_former_holders_record_does_not_count() -> None:
    ended = roles.Reviewer(A, int(NOW) - 100, "ending", int(NOW) + 900)
    f, feed = fleet(record(reviewers=(ended,)), crown=None)
    assert marks(f)["reviewer"]["state"] == "ending"
    subject, data = presence(A)
    feed(subject, json.dumps({**json.loads(data), "pattern": "ad-hoc"}).encode())
    assert marks(f)["reviewer"] is None


def test_a_new_wish_shows_over_an_ending_role_and_another_click_takes_it_back() -> None:
    ended = roles.Reviewer(A, int(NOW) - 100, "ending", int(NOW) + 900)
    f, feed = fleet(record(reviewers=(ended,)))
    feed(*wish(want="on", iat=int(NOW) - 30), at=NOW - 30)
    assert marks(f)["reviewer"]["state"] == "wanted"
    feed(*wish(want="end", iat=int(NOW) - 10), at=NOW - 10)
    assert marks(f)["reviewer"]["state"] == "ending"
    feed(*wish(want="on", iat=int(NOW) - 30), at=NOW - 30)               # an older wish after a newer one
    assert marks(f)["reviewer"]["state"] == "ending"


def test_the_crown_stays_as_ending_while_worn_without_a_coordinator() -> None:
    f, feed = fleet(crown=A)
    subject, data = presence(A)
    feed(subject, json.dumps({**json.loads(data), "pattern": "ad-hoc"}).encode())
    assert marks(f)["crown"] == {"state": "ending", "why": "no_coordinator"}


def lapsed_at(at: float) -> dict[str, Any]:
    """A lapsed mark seen off at `at`: the server time's monotonic floor (`Fleet.server_now`) may add a few ms
    between the feed and the sighting."""
    return {"state": "off", "why": "lapsed", "at": pytest.approx(int(at * 1000), abs=500)}


def test_designated_reviewers_no_leaves_no_wanted_or_declined_symbol_and_lapses_the_open_wish() -> None:
    """RT-6.70 step 8: "Designated Reviewers: No" takes no wish; Yes again does not bring the wish from before
    back as wanted: it shows as lapsed, a declined one as declined."""
    declined = roles.Outcome(A, "reviewer", int(NOW) - 60, "declined", "busy")
    for rows, after in (((wish(),), lapsed_at(NOW)),
                        ((wish(), record(outcomes=(declined,))), {"state": "off", "why": "declined", "note": "busy"})):
        f, feed = fleet(*rows)
        assert marks(f)["reviewer"] is not None
        says_reviewers(feed, "none")
        assert marks(f)["reviewer"] is None
        says_reviewers(feed, "designated")
        assert marks(f)["reviewer"] == after


def test_the_lapse_compares_the_wish_messages_server_time_never_its_iat() -> None:
    """RT-6.70 step 8: the card's "last seen off" is the console's server time; it is compared with the server's
    time of the wish message, so a console clock ahead or behind lapses neither too little nor too much."""
    f, feed = fleet()
    feed(*wish(iat=int(NOW) + 20), at=NOW - 30)            # the clicking console ran ahead
    marks(f)
    says_reviewers(feed, "none")
    marks(f)
    says_reviewers(feed, "designated")
    assert marks(f)["reviewer"] == lapsed_at(NOW)
    feed(*wish(iat=int(NOW) - 100), at=NOW + 10)            # written after the switch was off, its console behind
    assert marks(f)["reviewer"]["state"] == "wanted"


def test_the_lapsed_mark_names_the_first_sighting_off_and_a_wish_within_the_off_period_lapses() -> None:
    """RT-6.70 step 8: a wish at 10:00, "Reviewers: No" seen at 10:05 and again at 10:20, "Yes" at 10:30: the
    tooltip's time is 10:05, the off period's first sighting, not its last. A wish written at 10:10, within that
    off period, lapses too (off was seen after it) and names the last sighting."""
    subject, data = presence(A)
    off = json.dumps({**json.loads(data), "reviewers": "none"}).encode()
    for wish_at, at in ((NOW - 1800, NOW - 1500), (NOW - 1200, NOW - 600)):
        f = Fleet()
        feed = Feed(f)
        for row in (presence(A), presence(B), att(A), att(B), member(A), member(B),
                    (f"presence.crown.dev.{B}", encode_claim())):
            feed(*row, at=NOW - 1800)
        for seen in (NOW - 1800, NOW - 1500, NOW - 1200, NOW - 600):
            if seen == wish_at:
                feed(*wish(iat=int(wish_at)), at=wish_at)
            if seen != NOW - 1800:
                feed(subject, off, at=seen)
                marks(f)
        says_reviewers(feed, "designated")
        assert marks(f)["reviewer"] == lapsed_at(at)


def test_a_role_that_was_held_does_not_end_as_expired_and_a_lapsed_end_says_so() -> None:
    lapsed = wish(iat=int(NOW) - 4000, term=3600)
    done = record(outcomes=(roles.Outcome(A, "reviewer", int(NOW) - 4000, "done"),))
    f, feed = fleet()
    feed(*lapsed, at=NOW - 4000)
    assert marks(f)["reviewer"] == {"state": "off", "why": "expired"}
    feed(*done, at=NOW - 3000)
    feed(*record(), at=NOW - 2000)                                     # the outcome has dropped out
    assert marks(f)["reviewer"] is None

    active = {"review": {"state": "active"}}
    f, feed = fleet(record(reviewers=(ACTIVE,)))
    subject, data = presence(A)
    feed(subject, json.dumps({**json.loads(data), **active}).encode())
    feed(*wish(want="end", iat=int(NOW) - 4000, term=3600), at=NOW - 4000)
    assert marks(f)["reviewer"] == {"state": "active", "why": "expired"}


def test_a_record_from_before_the_claim_gives_way_and_a_gone_agent_loses_its_echo() -> None:
    f, feed = fleet()
    feed(*record(A, (ACTIVE,)), at=NOW - 500)                          # the owner's newest, not the holder's
    feed(*record(B), at=NOW - 900)
    feed("presence.crown.dev." + B, encode_claim())
    held = f._roles.record("dev", B, f.claim_times("dev")[B], "dion", {A: "dion", B: "dion"}, NOW)
    assert held is not None and [r.agent for r in held.reviewers] == [A]
    subject, data = presence(A)
    feed(subject, json.dumps({**json.loads(data), "review": {"state": "active"}}).encode())
    assert f._roles.review(A, NOW) is not None
    feed(*presence(A, state="offline"))                                # it left: no echo any more
    assert f._roles.review(A, NOW) is None


def test_an_unreadable_record_counts_as_absent_the_holders_too() -> None:
    f, feed = fleet()
    feed(*record(A, (ACTIVE,)), at=NOW - 500)
    feed("presence.role.dev." + B, b"{broken", at=NOW)                  # the holder's own
    held = f._roles.record("dev", B, f.claim_times("dev")[B], "dion", {A: "dion", B: "dion"}, NOW)
    assert held is not None and [r.agent for r in held.reviewers] == [A]
    assert f._roles.record("dev", B, NOW, "dion", {A: "erin", B: "dion"}, NOW) is None


def test_an_unreadable_record_costs_only_the_role_symbols_never_the_card_list(monkeypatch: Any) -> None:
    """RT-6.70: an unreadable role record counts as none; an error in the role part leaves the cards whole."""
    def unreadable(*_a: Any) -> roles.RoleRecord:
        raise RuntimeError("any error")

    monkeypatch.setattr(roles, "decode_role_record", unreadable)
    f, feed = fleet()
    feed(*record(B, (ACTIVE,)), at=NOW)
    cards = f.cards("dion")
    assert {c["name"] for c in cards} == {A, B}
    assert marks(f, A) == {"mine": False, "crown": None, "reviewer": None}


def test_the_role_history_is_per_agent_and_goes_with_the_agent_or_its_age() -> None:
    f, feed = fleet()
    feed(*record(reviewers=(ACTIVE,), outcomes=(roles.Outcome(A, "reviewer", 1, "done"),)))
    assert f._roles.history(A) == ({"reviewer": NOW}, {("reviewer", 1)})
    f._roles.prune(NOW + roles_view.KEPT_SEC - 1)
    assert f._roles.history(A) != ({}, set())
    f._roles.prune(NOW + roles_view.KEPT_SEC)
    assert f._roles.history(A) == ({}, set())
    assert not f._roles._held and not f._roles._answered
    f._roles.held(A, "crown", NOW)
    f._roles.forget(A)
    assert f._roles.history(A) == ({}, set())


def test_held_and_done_come_only_from_the_record_that_counts() -> None:
    """RT-6.70 step 11: a record of a writer that does not count (another person's agent, not the holder) notes no
    held role and no carried-out wish; the record that counts does."""
    C2 = "erin-pc-" + "q" * 8
    f, feed = fleet(att(C2, owner="erin"))
    feed(*record(C2, (ACTIVE,), (roles.Outcome(A, "reviewer", 1, "done"),)), at=NOW)
    assert f._roles.history(A) == ({}, set())
    feed(*record(B, (ACTIVE,), (roles.Outcome(A, "reviewer", 2, "done"),)), at=NOW + 1)
    assert f._roles.history(A) == ({"reviewer": NOW + 1}, {("reviewer", 2)})


def test_a_role_seen_active_is_held_and_one_seen_ending_is_not() -> None:
    lapsed = wish(iat=int(NOW) - 4000, term=3600)
    ending = roles.Reviewer(A, int(NOW) - 100, "ending", int(NOW) + 900)
    for seen, mark in (({"state": "active"}, None), ({"state": "ending", "until": int(NOW) + 900}, "expired")):
        f, feed = fleet()
        feed(*lapsed, at=NOW - 4000)
        subject, data = presence(A)
        feed(subject, json.dumps({**json.loads(data), "review": seen}).encode(), at=NOW + 1)
        feed(*presence(A), at=NOW + 2)                                  # the echo is gone again
        assert (marks(f)["reviewer"] or {}).get("why") == mark
    f, feed = fleet()
    feed(*lapsed, at=NOW - 4000)
    feed(*record(reviewers=(ending,)), at=NOW - 3000)
    assert "reviewer" not in f._roles.history(A)[0]


def test_a_delivery_a_day_later_prunes_the_role_history() -> None:
    f, feed = fleet()
    feed(*record(reviewers=(ACTIVE,)))
    feed(*presence(A), at=NOW + roles_view.KEPT_SEC - 100)              # A stays: only its age drops the history
    assert "reviewer" in f._roles.history(A)[0]
    feed(*presence(B), at=NOW + roles_view.KEPT_SEC + 1)
    assert f._roles.history(A) == ({}, set())


def test_a_wish_on_another_anchor_counts_for_nothing() -> None:
    f, feed = fleet(wish(anchor="erin"))
    assert marks(f)["reviewer"] is None and marks(f, anchor="erin")["mine"] is False


async def test_another_persons_agent_in_the_own_home_is_no_wish_of_mine(console: Any, monkeypatch: Any) -> None:
    f, feed = fleet()
    feed(*att(A, owner="erin"))
    view, _ = view_of(f)
    wired(monkeypatch, console, Reader())
    monkeypatch.setattr(console, "_view", lambda token: view)
    assert (await post(console, body()))[0] == 403


async def test_the_wishes_of_a_minute_are_bounded(console: Any, monkeypatch: Any) -> None:
    wired(monkeypatch, console, Reader())
    got = [(await post(console, body()))[0] for _ in range(trustsend.PER_MINUTE + 1)]
    assert got == [200] * trustsend.PER_MINUTE + [429]


def test_an_absent_reviewers_key_takes_no_symbol_away() -> None:
    f, feed = fleet(wish())
    says_reviewers(feed, None)
    assert marks(f)["reviewer"] is not None


# --- the route ------------------------------------------------------------------------------

def body(**over: str) -> dict[str, str]:
    return {"home": "dev", "agent": A, "role": "reviewer", "want": "on", **over}


class Reader:
    """A login's reader that records what it publishes; `outcomes` first, then `sent`. The retry is the
    real reader's (`PersonReader.send_wish`)."""

    member = False
    send_wish = PersonReader.send_wish

    def __init__(self, *outcomes: str, fresh: bool = True) -> None:
        self.anchor = "dion"
        self.settings = SimpleNamespace(presence_subject="presence")
        self.outcomes = list(outcomes)
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.renewed: list[tuple[str, str]] = []
        self.early = SimpleNamespace(standing=1, renew_for_wish=self.renew_for_wish)
        self.fresh = fresh

    async def renew_for_wish(self, home: str, agent: str, since: int) -> bool:
        self.renewed.append((home, agent))
        return self.fresh

    async def _send(self, subject: str, make: Any, what: str) -> str:
        self.sent.append((subject, json.loads(make())))
        return self.outcomes.pop(0) if self.outcomes else "sent"


def wired(monkeypatch: Any, console: Any, reader: Reader, owned: tuple[str, ...] = ("dev",),
          reviewers: str | None = None, **a: Any) -> None:
    f, feed = fleet(**a)
    if reviewers is not None:
        says_reviewers(feed, reviewers, **a)
    view, _other = view_of(f)
    view.reader = reader  # type: ignore[assignment]

    class Directory:
        async def list(self, access: str) -> homes.Answer:
            return homes.Answer(200, {"owned": [{"name": n} for n in owned]})

    async def as_person(headers: dict[str, str]) -> tuple[auth.Operator, str]:
        return auth.Operator(operator=True, username="dion", display="Dion", groups=(), sub="s-1"), "tok"

    monkeypatch.setattr(console, "_view", lambda token: view)
    monkeypatch.setattr(console, "_as_person", as_person)
    console.directory = Directory()


async def post(console: Any, doc: Any, **kw: Any) -> tuple[int, dict[str, Any]]:
    return await test_answers.post(console, doc, path=PATH, **kw)


@pytest.mark.parametrize("role,term", [("crown", 3600), ("reviewer", 28800)])
async def test_a_wish_is_published_on_the_agents_own_subject(console: Any, monkeypatch: Any,
                                                             role: str, term: int) -> None:
    reader = Reader()
    wired(monkeypatch, console, reader)
    status, doc = await post(console, body(role=role))
    assert status == 200 and doc["state"] == "sent"
    ((subject, sent),) = reader.sent
    assert subject == f"presence.wish.dev.{A}.{role}.dion"
    assert sent["until"] - sent["iat"] == term and doc["until"] == sent["until"] * 1000
    assert not isinstance(roles.decode_wish(json.dumps(sent).encode(), role, sent["iat"]), roles.Refused)


async def test_the_route_refuses_before_it_publishes(console: Any, monkeypatch: Any) -> None:
    reader = Reader()
    wired(monkeypatch, console, reader)
    assert (await post(console, body(), method="GET"))[0] == 405
    assert (await post(console, body(), origin="https://evil.example"))[0] == 403
    assert (await post(console, body(), ctype="text/plain"))[0] == 415
    assert (await post(console, b"{" + b" " * 600 + b"}"))[0] == 413
    for bad in (body(role="operator"), body(want="yes"), body(agent="a.b"), body(home="~dev"), {"home": "dev"}):
        assert (await post(console, bad))[0] == 400
    assert (await post(console, body(agent=C)))[0] == 404
    assert (await post(console, body(home="ops"))) == (403, {"state": "owner"})
    wired(monkeypatch, console, reader, owned=())
    assert (await post(console, body())) == (403, {"state": "owner"})
    wired(monkeypatch, console, reader, pattern="ad-hoc")
    assert (await post(console, body(role="crown"))) == (409, {"state": "no_coordinator"})
    wired(monkeypatch, console, reader, reviewers="none")
    assert (await post(console, body())) == (409, {"state": "no_reviewers"})
    assert reader.sent == []


async def test_an_end_wish_passes_whatever_the_switches_say(console: Any, monkeypatch: Any) -> None:
    """RT-6.70 step 1: only an `on` is refused by the switches; the owner can always withdraw."""
    reader = Reader()
    wired(monkeypatch, console, reader, pattern="ad-hoc")
    assert (await post(console, body(role="crown", want="end")))[0] == 200
    wired(monkeypatch, console, reader, reviewers="none")
    assert (await post(console, body(want="end")))[0] == 200
    assert [sent["want"] for _subject, sent in reader.sent] == ["end", "end"]


@pytest.mark.parametrize("outcomes,fresh,status,sends", [
    (("refused",), True, 200, 2), (("refused", "refused"), True, 403, 2),
    (("refused",), False, 403, 1), (("unavailable",), True, 503, 1)])
async def test_a_refused_wish_goes_out_once_more_on_a_fresh_credential(
        console: Any, monkeypatch: Any, outcomes: tuple[str, ...], fresh: bool, status: int, sends: int) -> None:
    reader = Reader(*outcomes, fresh=fresh)
    wired(monkeypatch, console, reader)
    assert (await post(console, body()))[0] == status
    assert len(reader.sent) == sends
    assert reader.renewed == ([("dev", A)] if outcomes[0] == "refused" else [])


async def test_a_login_without_a_reader_wishes_nothing(console: Any, monkeypatch: Any) -> None:
    f, _ = fleet()
    view, _other = view_of(f)
    view.reader = None
    assert await wishes.send(view, wishes.Request("dev", A, "crown", "on"),
                             roles.Wish("crown", "on", 1, 2)) == "unavailable"


async def test_a_wish_renews_once_per_agent_and_takes_no_answers_slot() -> None:
    limits = early.Limits()
    trigger = early.Trigger(limits, lambda: {"dev"})
    trigger.standing = trigger.dials = 2

    async def reconnect() -> None:
        await trigger.due.wait()
        trigger.ready(trigger.dialing())

    got, _ = await asyncio.gather(trigger.renew_for_wish("dev", A, 2), reconnect())
    assert got is True
    assert await trigger.renew_for_wish("dev", A, trigger.standing) is False     # that agent had its one
    for agent in (B, C):                                                        # the wishes' burst of 3
        got, _ = await asyncio.gather(trigger.renew_for_wish("dev", agent, trigger.standing), reconnect())
        assert got is True
    assert await trigger.renew_for_wish("dev", "d" * 25, trigger.standing) is False
    assert [limits.answer.reserve(0) for _ in range(early.BURST)] == [0] * early.BURST   # the answers' is whole
    assert not trigger._tried                                                   # an answer's renewal stays due
    trigger.scheduled()
    assert not trigger._wished


async def test_the_rate_bound_comes_before_the_login_service_is_asked(console: Any, monkeypatch: Any) -> None:
    wired(monkeypatch, console, Reader())
    asked: list[str] = []

    async def home_refused(headers: dict[str, str], home: str) -> None:
        asked.append(home)

    monkeypatch.setattr(console, "_home_refused", home_refused)
    monkeypatch.setattr(console.wish_bounds, "take", lambda who: False)
    assert (await post(console, body())) == (429, {"state": "rate"})
    assert asked == []


def waits(f: Fleet, role: str) -> dict[str, Any]:
    """The waiting mark of A's role without its `until`."""
    mark = dict(marks(f)[role])
    assert mark.pop("state") == "wanted" and mark.pop("until") > NOW * 1000
    return mark


def both_wished(holder: str | None, **a: Any) -> Fleet:
    """A wished as coordinator and as reviewer, while B, the holder, states the release `holder` (None: as it was)."""
    f, feed = fleet(wish(), wish(role="crown"), **a)
    if holder is not None:
        feed(*presence(B, release=holder))
    return f


def test_a_wish_says_when_the_holder_that_carries_it_out_must_be_updated_first() -> None:
    """RT-6.70 step 11: the coordinator assigns a reviewer (step 4) and hands the crown over (step 10); a host before
    0.134.0 reads no wish, so either wish waits for its update, and the card names that agent as its own card does."""
    f = both_wished("v0.133.0")
    told = {"why": "holder_old", "holder": f.shown_name(B), "needs": "0.134.0"}
    assert waits(f, "crown") == told and waits(f, "reviewer") == told
    assert waits(both_wished("v0.99.0"), "crown")["why"] == "holder_old"      # numbers, not text: 99 is before 134
    idle = both_wished("v0.133.0", state="idle")                              # an idle agent waits for the update first
    assert waits(idle, "crown")["why"] == waits(idle, "reviewer")["why"] == "holder_old"


@pytest.mark.parametrize("stated", ["", "v0.133", "v0.133.0-rc1", "v0.133.0 rc1", "dev", "v0.133.0.1"])
def test_a_holder_whose_release_is_not_known_is_never_called_too_old(stated: str) -> None:
    f = both_wished(stated)
    assert waits(f, "crown") == {} and waits(f, "reviewer") == {}
    assert next(c for c in f.cards("dion") if c["name"] == B)["version"] == ""      # the card states none either


def test_with_nobody_wearing_the_crown_the_wish_says_that_whatever_an_agent_states() -> None:
    f, feed = fleet(wish(), wish(role="crown"), crown=None)
    feed(*presence(B, release="v0.133.0"))
    assert waits(f, "crown") == waits(f, "reviewer") == {"why": "no_holder"}


@pytest.mark.parametrize("stated", [None, "v0.134.0", "v0.134.1", "v0.135.0", "v1.0.0"])
def test_a_holder_at_the_roles_release_or_later_is_plainly_waited_for(stated: str | None) -> None:
    f = both_wished(stated)
    assert waits(f, "crown") == {} and waits(f, "reviewer") == {}


def test_surely_old_compares_three_numbers_and_takes_anything_else_as_not_known() -> None:
    old = ["0.99.0", "v0.99.0", "0.133.9", "v0.133.0"]
    known_new = ["0.134.0", "v0.134.0", "0.135.0", "1.0.0", "10.0.0"]
    unknown = ["", "0.133", "0.133.0-rc1", "0.133.0rc1", "v0.133.0 unsigned", "x0.133.0", "0.133.0.1", "dev"]
    assert [roles_view.surely_old(v) for v in old] == [True] * len(old)
    assert [roles_view.surely_old(v) for v in known_new + unknown] == [False] * len(known_new + unknown)
    assert roles_view.NEEDS == "0.134.0" == ".".join(str(n) for n in roles_view.ROLES_RELEASE)


def test_a_wish_for_the_holder_itself_names_no_other_agent_to_update() -> None:
    """The holder is the wished agent: its own host is the one too old, which the reviewer's own reason says; its crown
    is worn, so that symbol waits for nothing."""
    f, feed = fleet(wish(B), wish(B, role="crown"))
    feed(*presence(B, release="v0.133.0"))
    reviewer = marks(f, B)["reviewer"]
    assert (reviewer["state"], reviewer["why"]) == ("wanted", "old_host") and "holder" not in reviewer
    assert marks(f, B)["crown"] == {"state": "active"}


def test_without_a_coordinator_a_reviewers_wish_waits_for_no_holder_however_old() -> None:
    """Step 7: the wished agent's own host takes the wish, so a crown still worn there by an old host holds nothing up."""
    f, feed = fleet(wish(), pattern="ad-hoc")
    feed(*presence(B, release="v0.133.0"))
    assert marks(f, B)["crown"] == {"state": "ending", "why": "no_coordinator"} and waits(f, "reviewer") == {}


def test_an_old_release_is_told_apart() -> None:
    assert [roles_view.old_host(v) for v in ("", "v0.133.9", "v0.134.0", "1.0.0")] == [True, True, False, False]



async def test_without_the_directory_api_no_card_offers_a_wish(console: Any, monkeypatch: Any) -> None:
    """RT-6.70 step 1: without CB_CONSOLE_DIRECTORY_API the wish route answers 501, so no symbol is `mine`."""
    wired(monkeypatch, console, Reader())
    console.directory = None
    monkeypatch.setattr(console, "_as_person", type(console)._as_person.__get__(console))
    assert (await post(console, body()))[0] == 501
    f, _ = fleet()
    assert marks(f)["mine"] is True
    f.wishes = False
    assert marks(f)["mine"] is False
