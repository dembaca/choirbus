"""An answer to an open ask after the agent's session ended (#1547, RT-6.43 step 6 and 14, RT-6.65).

A host from 0.134.0 on publishes, at its clean `bye`, one last ask record with its own open asks under
24 h, in the live format with the usual `exp` of 30 min. The console keeps that record past its `exp`
only while the agent's last presence names such a release, until each ask is 24 h old; who may answer
comes from the agent's last attestation from before the end. The records and presences are the ones an
MCP server really publishes (`natsbus.encode_ask_record`, `encode_presence`)."""
from __future__ import annotations

import json
import time
from typing import Any

import pytest

from choirbus import foreignmark
from choirbus.signedobj import APPROVAL_LIFE, SKEW_SEC, b64u
from choirbus.natsbus import (OpenAsk, PresenceCard, agent_name, encode_ask_record,
                              encode_presence)

from console_server import foreign, prompt_answer
from console_server.answers import Request, card_sha256, decode_request
from console_server.fleet import Fleet
from console_server.nats_read import View, decode_record

NOW = time.time()
NKEY = "UDXU4RCSJNZOIQHZNWXHXORDPRTGNJAHAHFRGZNEEJCPQTT2M7NFCNF4"
A = agent_name("dion", NKEY)     # owner dion, trusts carol; home dev
GO = "n1:dev:2105"
OTHER = "n1:dev:2107"
ENDED = NOW - 3600               # the session ended an hour ago: past the record's 30 min
DAY = 24 * 3600                  # the login service's answer grace these tests assume (`answer_grace`)


def ack(seq: int, ts: float, pending: int = 0) -> str:
    return f"$JS.ACK.PRESENCE.console.{seq}.{seq}.{seq}.{int(ts * 1e9)}.{pending}"


def attestation(trusted: list[str], exp: float) -> bytes:
    return json.dumps({"v": 1, "agent": A, "home": "dev", "owner": {"anchor": "dion", "name": "dion"},
                       "trusted": [{"anchor": a, "name": a} for a in trusted],
                       "cut": False, "iat": 1, "exp": int(exp)}).encode()


def go_ask(mm: str = GO, **over: Any) -> OpenAsk:
    fields: dict[str, Any] = dict(mm=mm, kind="approval", human="dion", title="Merge #118?",
                                  asked=int(ENDED) - 600, decision="Merge PR 118 into main",
                                  answers=("go", "no-go"))
    fields.update(over)
    return OpenAsk(**fields)


class Feed:
    def __init__(self, fleet: Fleet) -> None:
        self.fleet, self.seq = fleet, 0

    def __call__(self, subject: str, data: bytes, at: float, pending: int = 0, anew: bool = False) -> bool:
        self.seq += 1
        return self.fleet.on_delivery(subject, data, ack(self.seq, at, pending), "PRESENCE", "console", anew)


def carded(f: Fleet, *asks: OpenAsk) -> None:
    """The full cards the console read from ASKCARDS: without one a classing release's yes is held (#1767)."""
    f.card_lookup = lambda home, agent, n: next(
        (a for a in asks if agent == A and a.mm == f"n1:{home}:{n}"), None)


def ended(release: str = "v0.134.0 unchecked", asks: list[OpenAsk] | None = None,
          presence: bool = True, grace: int = DAY) -> tuple[Fleet, Feed]:
    """A whose session ended an hour ago with a clean bye, its last record holding `asks`; another
    agent's presence now keeps the server's clock current. `grace`: the login's `answer_grace`."""
    f = Fleet()
    f.answer_grace = grace
    carded(f, *(asks if asks is not None else [go_ask()]))
    feed = Feed(f)
    feed(f"presence.attest.{A}.v1", attestation(["carol"], ENDED + 300), ENDED - 600)
    feed(f"presence.ask.dev.{A}", encode_ask_record(asks if asks is not None else [go_ask()],
                                                    int(ENDED), home="dev"), ENDED)
    if presence:
        feed(f"presence.dion.{A}", encode_presence("bye", "", "agent-a", PresenceCard(release=release)), ENDED)
    feed("presence.person.x.v1", b"{}", NOW)     # the login's own record: the server's time now
    return f, feed


def req(ask: str = GO, choice: str = "go", of: OpenAsk | None = None) -> Request:
    return decode_request(json.dumps({"ask": ask, "choice": choice,
                                      "card": card_sha256(of or go_ask(ask), of or go_ask(ask))}).encode())


class Reader:
    def __init__(self) -> None:
        self.anchor = "dion"
        self.refused = False
        self.sent: list[Request] = []
        self.answer_until: int | None = None

    def _capped(self) -> bool:
        return False

    async def answer(self, r: Request, name: str) -> str:
        if self.refused:
            return "refused"
        self.sent.append(r)
        return "sent"


def proof(exp: Any) -> str:
    """A signed approval's envelope as far as the console reads it: its `exp`."""
    return b64u(json.dumps({"object": b64u(json.dumps({"exp": exp}).encode())}).encode())


def view_of(fleet: Fleet) -> tuple[View, Reader]:
    view = View("presence")
    view.fleet = fleet
    reader = Reader()
    view.reader = reader  # type: ignore[assignment]
    return view, reader


# --- point 1: the window hangs on the release of the last presence ---------------------------------

def test_a_release_from_0_134_keeps_the_record_and_its_button_past_30_minutes() -> None:
    f, _ = ended()
    (row,) = f.asks("dion")
    assert row["id"] == GO and row["agent_gone"] is True and row["end"] == "open"
    assert row["card"]["console_answer"] is True


def test_an_older_release_or_no_presence_keeps_the_30_minutes_and_no_button() -> None:
    assert ended(release="v0.133.0 unchecked")[0].asks("dion") == []
    assert ended(presence=False)[0].asks("dion") == []
    # within the 30 min an older release shows the row, but no button
    f = Fleet()
    feed = Feed(f)
    feed(f"presence.attest.{A}.v1", attestation(["carol"], NOW + 300), NOW - 60)
    feed(f"presence.ask.dev.{A}", encode_ask_record([go_ask(asked=int(NOW) - 120)], int(NOW) - 60, home="dev"),
         NOW - 60)
    feed(f"presence.dion.{A}", encode_presence("bye", "", "agent-a", PresenceCard(release="v0.133.0 unchecked")), NOW)
    (row,) = f.asks("dion")
    assert row["agent_gone"] is True and row["card"]["console_answer"] is False


def test_each_ask_goes_when_it_is_24_hours_old() -> None:
    old = go_ask(OTHER, asked=int(NOW) - 24 * 3600 - 1)
    f, _ = ended(asks=[go_ask(), old])
    assert [r["id"] for r in f.asks("dion")] == [GO]
    f._see(ENDED - 600 + 24 * 3600 + 1)    # GO is 24 h old now
    assert f.asks("dion") == []


# --- point 2: which asks are open comes only from the host's last record ---------------------------

def test_a_settled_ask_from_the_card_book_does_not_come_back() -> None:
    f, _ = ended(release="v0.134.0 unchecked")
    book = {2105: go_ask(), 2107: go_ask(OTHER)}    # ASKCARDS still holds the settled ask 2107
    f.card_lookup = lambda home, agent, seq: book.get(seq)
    rows = f.asks("dion")
    assert [r["id"] for r in rows] == [GO]
    assert f.answer_target("dion", OTHER) is None


# --- point 3: a new session's record replaces the old one at once ----------------------------------

def test_a_new_sessions_presence_and_record_replace_the_kept_one() -> None:
    f, feed = ended()
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", PresenceCard(release="v0.134.0 unchecked")), NOW)
    assert f.asks("dion") == []    # running again: the kept record is past its exp
    feed(f"presence.ask.dev.{A}", encode_ask_record([go_ask(OTHER, asked=int(NOW))], int(NOW), home="dev"), NOW)
    assert [r["id"] for r in f.asks("dion")] == [OTHER]


# --- point 4: an ended agent never shows as running -------------------------------------------------

def test_an_ended_agent_alone_is_never_shown_running_while_the_replay_runs() -> None:
    f = Fleet()
    feed = Feed(f)
    card = PresenceCard(release="v0.134.0 unchecked", state="working")
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", card), NOW - 600, pending=1)
    assert f.state_of(A) == "offline"     # its stamp is the newest seen yet: not proof it runs
    feed("presence.person.x.v1", b"{}", NOW)  # the login's own record, the replay's end
    assert f.state_of(A) == "offline"
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", card), NOW)
    assert f.state_of(A) == "working"


# --- point 4a: a re-read after the first complete one shows no running agent as ended -------------

def test_a_re_read_after_the_first_sync_keeps_a_running_agent_running() -> None:
    f = Fleet()
    feed = Feed(f)
    live = go_ask(asked=int(NOW) - 120)
    carded(f, live)
    feed(f"presence.attest.{A}.v1", attestation(["carol"], NOW + 300), NOW - 60)
    feed(f"presence.ask.dev.{A}", encode_ask_record([live], int(NOW) - 60, home="dev"), NOW - 60)
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", PresenceCard(release="v0.133.0 unchecked")), NOW)
    feed("presence.person.x.v1", b"{}", NOW)          # the first complete read
    assert f.state_of(A) != "offline"
    feed.seq = 0                                      # the consumer begins anew (a renewal, a reconnect)
    feed(f"presence.ask.dev.{A}", encode_ask_record([live], int(NOW) - 60, home="dev"), NOW - 60, pending=3,
         anew=True)
    assert not f.synced
    assert f.state_of(A) != "offline"
    (row,) = f.asks("dion")
    assert row["agent_gone"] is False and row["card"]["console_answer"] is True
    assert view_of(f)[0].answer_check(req(of=live))[0] == "ok"   # never agent_gone for 0.133.0


# --- point 5: no answer right, no button --------------------------------------------------------------

async def test_a_refused_answer_to_an_ended_agent_keeps_the_buttons() -> None:
    f, _ = ended()
    view, reader = view_of(f)
    reader.refused = True                  # NATS refused this one send: its error shows on the button
    state, target = view.answer_check(req())
    assert state == "ok" and target is not None
    assert await view.answer_ask(req(), target, "dion", wait=0.05) == "refused"
    (row,) = view.asks()
    assert row["card"]["console_answer"] is True and "sent" not in row
    reader.refused = False                 # the next credential brings the right: the next send goes
    assert await view.answer_ask(req(), target, "dion", wait=0.05) == "sent"


def test_without_an_answer_grace_an_ended_agent_has_no_buttons() -> None:
    for missing in (False, True):
        f, _ = ended(grace=0)
        if missing:
            del f.answer_grace             # a login service before 0.134.0 names none: the default
        assert f.asks("dion") == []        # past the record's 30 min: gone as before
        assert view_of(f)[0].answer_check(req())[0] != "ok"


def test_an_answer_grace_of_an_hour_holds_the_buttons_an_hour_past_the_credential() -> None:
    f, _ = ended(grace=3600)
    f._see(ENDED + 300 + 3599)             # the last attestation's exp plus 59 min 59 s
    (row,) = f.asks("dion")
    assert row["card"]["console_answer"] is True
    assert view_of(f)[0].answer_check(req())[0] == "ok"
    f._see(ENDED + 300 + 3601)             # past the hour
    assert all(r.get("card", {}).get("console_answer") is not True for r in f.asks("dion"))
    assert view_of(f)[0].answer_check(req())[0] != "ok"


def test_the_record_takes_a_non_negative_answer_grace() -> None:
    base = {"v": 1, "name": "person-dion", "anchor": "dion", "iat": int(NOW) - 60, "exp": int(NOW) + 600}
    rec = decode_record(json.dumps(base).encode(), NOW)
    assert rec is not None and rec.answer_grace == 0
    rec = decode_record(json.dumps(base | {"answer_grace": 3600}).encode(), NOW)
    assert rec is not None and rec.answer_grace == 3600
    for bad in (-1, 1.5, True, "3600", None):
        assert decode_record(json.dumps(base | {"answer_grace": bad}).encode(), NOW) is None


def test_past_the_grace_no_one_may_answer() -> None:
    f, _ = ended()
    f._see(ENDED + 300 + DAY + 1)          # the grace past the agent's last credential
    assert f.answer_target("dion", GO) is None
    assert all(r.get("card", {}).get("console_answer") is not True for r in f.asks("dion"))


# --- point 6: who may answer comes from the last attestation -------------------------------------

def test_the_last_attestation_names_who_may_answer_until_a_newer_one() -> None:
    f, feed = ended()
    (row,) = f.asks("carol")
    assert row["may_answer"] is True and row["card"]["console_answer"] is True
    feed(f"presence.attest.{A}.v1", attestation([], ENDED + 300), ENDED - 300)  # a newer one: carol is out
    (row,) = f.asks("carol")
    assert row["may_answer"] is False and "card" not in row
    assert f.answer_target("carol", GO) is None


# --- point 7: "sent" in the server's memory per login --------------------------------------------

async def test_sent_survives_a_reload_and_not_a_restart() -> None:
    f, _ = ended()
    view, reader = view_of(f)
    _state, target = view.answer_check(req())
    assert target is not None
    assert await view.answer_ask(req(), target, "dion", wait=5) == "sent"   # no wait on an ended agent
    assert len(reader.sent) == 1
    assert view.asks()[0]["sent"] == "go"
    assert view.asks()[0]["sent"] == "go"          # a reload reads the same session again
    restarted, _r = view_of(ended()[0])     # a new server reads the stream anew
    (row,) = restarted.asks()
    assert "sent" not in row and row["card"]["console_answer"] is True   # may click again


async def test_sent_ends_with_the_card() -> None:
    f, feed = ended()
    view, _reader = view_of(f)
    _state, target = view.answer_check(req())
    assert target is not None
    await view.answer_ask(req(), target, "dion")
    feed(f"presence.ask.dev.{A}", encode_ask_record([], int(NOW), home="dev"), NOW)
    assert view.asks() == []
    assert view.sent_answers == {}


async def test_sent_is_void_once_the_agent_published_a_newer_record() -> None:
    """The agent restarts, the answer does not count there, the ask stays open, the agent ends again: the
    person may answer anew, also when nobody read the asks in between (the page closed)."""
    f, feed = ended()
    view, _reader = view_of(f)
    _state, target = view.answer_check(req())
    assert target is not None
    await view.answer_ask(req(), target, "dion")
    assert view.asks()[0]["sent"] == "go"
    card = PresenceCard(release="v0.134.0 unchecked")
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", card), NOW - 30)
    feed(f"presence.ask.dev.{A}", encode_ask_record([go_ask()], int(NOW) - 20, home="dev"), NOW - 20)
    feed(f"presence.dion.{A}", encode_presence("bye", "", "agent-a", card), NOW - 10)
    (row,) = view.asks()
    assert "sent" not in row and row["card"]["console_answer"] is True
    assert view.sent_answers == {}


@pytest.mark.parametrize("unanswerable", [
    go_ask(kind="question", answers=(), decision=""),
    go_ask(kind="question", answers=foreignmark.ANSWERS),
])
def test_an_ask_nobody_can_answer_keeps_the_old_duration(unanswerable: OpenAsk) -> None:
    f, _ = ended(asks=[unanswerable])
    assert f.asks("dion") == [] and f.open_ask(A, GO) is None
    both, _ = ended(asks=[unanswerable, go_ask(OTHER)])
    assert [r["id"] for r in both.asks("dion")] == [OTHER]


async def test_sent_ends_with_the_signed_approvals_exp() -> None:
    f, _ = ended()
    view, _reader = view_of(f)
    _state, target = view.answer_check(req())
    assert target is not None
    until = int(NOW) + 600
    await view.answer_ask(Request(GO, "dev", 2105, "go", req().card, proof(until)), target, "dion")
    assert view.asks()[0]["sent"] == "go"
    f._see(until - 1)
    assert view.asks()[0]["sent"] == "go"
    f._see(until)
    (row,) = view.asks()
    assert "sent" not in row and row["card"]["console_answer"] is True and view.sent_answers == {}


@pytest.mark.parametrize("exp", [float("nan"), float("inf"), 10**400, "soon", None])
async def test_an_exp_that_does_not_read_or_reaches_too_far_ends_with_an_approvals_longest_life(exp: Any) -> None:
    f, _ = ended()
    view, _reader = view_of(f)
    _state, target = view.answer_check(req())
    assert target is not None
    start = f.server_now
    assert await view.answer_ask(Request(GO, "dev", 2105, "go", req().card, proof(exp)), target, "dion") == "sent"
    assert view.sent_answers[GO].until <= f.server_now + APPROVAL_LIFE + SKEW_SEC
    assert view.sent_answers[GO].until >= start + APPROVAL_LIFE


@pytest.mark.parametrize("bad", ["!!", b64u(b"[" * 100_000), b64u(b'{"object": 3}'), b64u(b"[]")])
async def test_a_proof_that_does_not_parse_never_fails_an_answer_that_went_out(bad: str) -> None:
    f, _ = ended()
    view, _reader = view_of(f)
    _state, target = view.answer_check(req())
    assert target is not None
    assert await view.answer_ask(Request(GO, "dev", 2105, "go", req().card, bad), target, "dion") == "sent"
    assert view.sent_answers[GO].until <= f.server_now + APPROVAL_LIFE + SKEW_SEC


def test_a_cut_question_of_an_ended_agent_is_not_taken_for_free_text() -> None:
    """A record too large for its answers lists none and says `cut`: without the full card that is unknown,
    so the row stays; with the card its answers decide."""
    cut = go_ask(kind="question", answers=(), decision="", cut=True)
    f, _ = ended(asks=[cut])
    f.card_lookup = None
    (row,) = f.asks("dion")
    assert row["agent_gone"] is True and row["card"]["console_answer"] is False   # no card: cut
    carded(f, go_ask(kind="question", answers=("A1", "B1"), decision=""))
    (row,) = f.asks("dion")
    assert row["card"]["console_answer"] is True
    carded(f, go_ask(kind="question", answers=(), decision=""))   # the card says: free text
    assert f.asks("dion") == []


async def test_a_sent_ask_counts_as_waiting_on_nobody() -> None:
    f, _ = ended()
    view, _reader = view_of(f)
    assert f.cards("dion")[0]["asksForOperator"] == 1
    _state, target = view.answer_check(req())
    assert target is not None
    await view.answer_ask(req(), target, "dion")
    assert f.cards("dion")[0]["asksForOperator"] == 0
    glance = view.groups("home", "everyone")["glance"]["asks"]
    assert (glance["open"], glance["forYou"]) == (0, 0)


# --- point 8: the agent_gone refusal ----------------------------------------------------------------

def test_agent_gone_goes_within_the_window_and_stays_for_all_else() -> None:
    view, _ = view_of(ended()[0])
    assert view.answer_check(req())[0] == "ok"
    f = Fleet()
    feed = Feed(f)
    feed(f"presence.attest.{A}.v1", attestation(["carol"], NOW + 300), NOW - 60)
    feed(f"presence.ask.dev.{A}", encode_ask_record([go_ask(asked=int(NOW) - 120)], int(NOW) - 60, home="dev"),
         NOW - 60)
    feed(f"presence.dion.{A}", encode_presence("bye", "", "agent-a", PresenceCard(release="v0.133.0 unchecked")), NOW)
    assert view_of(f)[0].answer_check(req(of=go_ask(asked=int(NOW) - 120)))[0] == "agent_gone"


# --- point 9: free text stays refused offline --------------------------------------------------------

def test_an_ended_agents_question_without_answers_takes_no_answer() -> None:
    free = go_ask(kind="question", answers=(), decision="", asked=int(NOW) - 120)
    f = Fleet()
    f.answer_grace = DAY
    feed = Feed(f)
    feed(f"presence.attest.{A}.v1", attestation(["carol"], NOW + 300), NOW - 60)
    feed(f"presence.ask.dev.{A}", encode_ask_record([free], int(NOW) - 60, home="dev"), NOW - 60)
    feed(f"presence.dion.{A}", encode_presence("bye", "", "agent-a", PresenceCard(release="v0.134.0 unchecked")), NOW)
    (row,) = f.asks("dion")                 # within the record's 30 min: shown, no button
    assert row["card"]["console_answer"] is False
    assert view_of(f)[0].answer_check(req(of=free))[0] == "agent_gone"


# --- point 10: permission prompts stay refused offline -------------------------------------------

def test_a_permission_prompt_of_an_ended_agent_stays_refused() -> None:
    f, _ = ended()
    assert f.state_of(A) == "offline"
    assert prompt_answer.agent_refusal(f, A) == "agent_gone"
    assert prompt_answer.offers(f, "dion", A) is False


def test_a_bye_ends_the_running_state_at_once_also_for_an_agent_alone_that_still_waits() -> None:
    f = Fleet()
    feed = Feed(f)
    card = PresenceCard(release="v0.134.0 unchecked", state="working")
    ask = encode_ask_record([go_ask(asked=int(NOW) - 60)], int(NOW) - 30, home="dev")
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", card), NOW - 5)
    assert f.state_of(A) == "working"
    feed(f"presence.ask.dev.{A}", ask, NOW - 2)   # the record at the bye, before the bye itself
    feed(f"presence.dion.{A}", encode_presence("bye", "", "agent-a", card), NOW - 1)
    assert f.state_of(A) == "offline"
    assert [c["state"] for c in f.cards("dion")] == ["offline"]


def test_an_ended_agents_held_foreign_request_takes_no_answer() -> None:
    """ADR-045 and #1547: the host keeps none at its bye; a crash's last record may still list one."""
    held = go_ask(kind="question", answers=foreignmark.ANSWERS)
    assert foreign.is_marked(held)
    f, _ = ended(asks=[held])
    assert not f.reachable(A, held)
    assert f.asks("dion") == []


def test_an_ended_agents_yes_waits_for_the_asks_full_card() -> None:
    """#1767 holds for an ended agent too: the record names no class, only the card from ASKCARDS does."""
    f, _ = ended()
    f.card_lookup = None
    view, _reader = view_of(f)
    plain = Request(GO, "dev", 2105, "go", card_sha256(go_ask(), None))
    assert view.answer_check(plain)[0] == "class_unknown"
