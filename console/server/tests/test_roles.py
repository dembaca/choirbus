"""The steering roles on the console (RT-6.70, #1643): the marks of the card's role symbols from the
owner's wishes, the holder's role record and the reviewer's `review`, and `POST /v1/fleet/wish` with
its checks and its one retry on a fresh credential."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from choirbus import roles
from choirbus.natsbus import PresenceCard, encode_claim, encode_presence

import test_answers
from test_answers import A, B, NOW, Feed, view_of
from console_server import auth, early, homes, roles_view, wishes
from console_server.fleet import Fleet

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
    assert marks(f)["crown"] is None and marks(f, B)["crown"] == {"state": "ending"}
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
    for stated, shown in ((True, True), (False, False), ("yes", None)):
        states(stated)
        assert of(A) is shown
    feed(*att(A, owner="erin"))
    states(True, "erin")
    assert of(A) is None                                   # another owner's agent does not count


# --- the route ------------------------------------------------------------------------------

def body(**over: str) -> dict[str, str]:
    return {"home": "dev", "agent": A, "role": "reviewer", "want": "on", **over}


class Reader:
    """A login's reader that records what it publishes; `outcomes` first, then `sent`."""

    member = False

    def __init__(self, *outcomes: str, fresh: bool = True) -> None:
        self.anchor = "dion"
        self.settings = SimpleNamespace(presence_subject="presence")
        self.outcomes = list(outcomes)
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.renewed: list[tuple[str, bool]] = []
        self.early = SimpleNamespace(standing=1, renew_for=self.renew_for)
        self.fresh = fresh

    async def renew_for(self, home: str, since: int, again: bool = False) -> bool:
        self.renewed.append((home, again))
        return self.fresh

    async def _send(self, subject: str, make: Any, what: str) -> str:
        self.sent.append((subject, json.loads(make())))
        return self.outcomes.pop(0) if self.outcomes else "sent"


def wired(monkeypatch: Any, console: Any, reader: Reader, owned: tuple[str, ...] = ("dev",),
          **a: Any) -> None:
    f, _ = fleet(**a)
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
    assert reader.sent == []


@pytest.mark.parametrize("outcomes,fresh,status,sends", [
    (("refused",), True, 200, 2), (("refused", "refused"), True, 403, 2),
    (("refused",), False, 403, 1), (("unavailable",), True, 503, 1)])
async def test_a_refused_wish_goes_out_once_more_on_a_fresh_credential(
        console: Any, monkeypatch: Any, outcomes: tuple[str, ...], fresh: bool, status: int, sends: int) -> None:
    reader = Reader(*outcomes, fresh=fresh)
    wired(monkeypatch, console, reader)
    assert (await post(console, body()))[0] == status
    assert len(reader.sent) == sends
    assert reader.renewed == ([("dev", True)] if outcomes[0] == "refused" else [])


async def test_a_login_without_a_reader_wishes_nothing(console: Any, monkeypatch: Any) -> None:
    f, _ = fleet()
    view, _other = view_of(f)
    view.reader = None
    assert await wishes.send(view, wishes.Request("dev", A, "crown", "on"),
                             roles.Wish("crown", "on", 1, 2)) == "unavailable"


async def test_a_renewal_that_stood_is_asked_for_again_only_for_a_wish() -> None:
    trigger = early.Trigger(early.Limits(), lambda: {"dev"})
    trigger.standing = trigger.dials = 2
    trigger._tried["dev"] = 2
    assert await trigger.renew_for("dev", 2) is False
    asked = trigger.renew_for("dev", 2, again=True)

    async def reconnect() -> None:
        await trigger.due.wait()
        trigger.ready(trigger.dialing())

    import asyncio
    got, _ = await asyncio.gather(asked, reconnect())
    assert got is True


def test_an_old_release_is_told_apart() -> None:
    assert [roles_view.old_host(v) for v in ("", "v0.133.9", "v0.134.0", "1.0.0")] == [True, True, False, False]

