"""The server's ask about a foreign request on the Asks page (RT-6.63 step 7, ADR-045): who gets the `foreign`
block and the buttons, who the requester is (the login service's word), and that the mark's line, with its signed
record, is in no card a page reads."""
from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

from choirbus import foreignmark, signedobj
from choirbus.natsbus import OpenAsk, PresenceCard, encode_ask_record, encode_presence

from console_server import answers, foreign
from console_server.answers import Request
from test_answers import A, B, NOW, Feed, attestation, view_of
from console_server.fleet import Fleet

ASK = "n1:dev:2106"
RECORD = b'{"the":"signed record"}'
MARKED = f"presence.attest.{B}.v1"


def marked(source: str = "agent", who: str = B, iat: int = 7, **over: Any) -> OpenAsk:
    line = foreignmark.mark_line(foreignmark.Mark(
        source, who, "dev", "n1:dev:2100", iat, RECORD if iat else b""))
    fields: dict[str, Any] = dict(
        mm=ASK, kind="question", human="dion", title="A request from bot", asked=int(NOW) - 30,
        context=f"Someone of another circle asks one of your agents.\n\n{line}", decision="Let it answer?",
        where="~dev", answers=foreignmark.ANSWERS, cls="approach", object="n1:dev:2100",
        scope=foreignmark.MARK_SCOPE)
    fields.update(over)
    return OpenAsk(**fields)


def fleet_with(card: OpenAsk | None, state: str | None = None) -> tuple[Fleet, Feed]:
    f = Fleet()
    f.card_lookup = lambda home, agent, seq: card if (home, agent, seq) == ("dev", A, 2106) else None
    feed = Feed(f)
    feed(f"presence.dion.{A}", encode_presence("online", "", "agent-a", PresenceCard(release="v0.132.0")))
    if state is not None:
        body = json.loads(encode_presence("online", "", "agent-a", PresenceCard(release="v0.132.0")))
        feed(f"presence.dion.{A}", json.dumps({**body, "foreign_requests": {"iat": int(state)}}).encode())
    feed(f"presence.attest.{A}.v1", attestation(A, "dion", ["carol"]))
    feed(MARKED, attestation(B, "erin.x", [], home="ops"))
    # the record's own wording: no class or scope, the context as the host wrote it
    record = replace(card or marked(), cls="", action="", object="", scope="")
    feed(f"presence.ask.dev.{A}", encode_ask_record([record], int(NOW), home="dev"))
    return f, feed


def row_for(f: Fleet, anchor: str) -> dict[str, Any]:
    return next(r for r in f.asks(anchor) if r["id"] == ASK)


def test_the_owner_gets_the_block_with_the_person_the_attestation_names() -> None:
    f, _ = fleet_with(marked(), state="9")
    got = row_for(f, "dion")["foreign"]
    assert got == {"from": "agent", "who": B, "home": "dev", "post": "n1:dev:2100", "iat": 7,
                   "record": signedobj.b64u(RECORD), "known": 9, "anchor": "erin.x", "name": "erin.x"}


def test_the_mark_is_in_no_card_and_the_hash_is_still_the_whole_one() -> None:
    for card in (marked(), None):
        f, _ = fleet_with(card)
        row = row_for(f, "dion")
        shown = json.dumps(row["card"])
        assert "foreign_request:" not in shown and signedobj.b64u(RECORD) not in shown
        assert row["card"]["context"] == "Someone of another circle asks one of your agents."
        record = replace(marked(), cls="", action="", object="", scope="")
        assert row["card"]["sha256"] == answers.card_sha256(record, card)
    f, _ = fleet_with(None)
    assert "foreign" not in row_for(f, "dion")   # no full card: nothing to sign from


def test_no_name_for_a_person_an_unattested_agent_or_the_owner_themselves() -> None:
    for card in (marked("person", "erin.x"), marked(who="nobody-1"), marked(who=A)):
        f, _ = fleet_with(card)
        got = row_for(f, "dion")["foreign"]
        assert "anchor" not in got and "name" not in got


def test_a_trusted_person_gets_no_button_and_cannot_send_one() -> None:
    f, _ = fleet_with(marked())
    row = row_for(f, "carol")
    assert "foreign" not in row and row["may_answer"] is False and row["card"]["console_answer"] is False
    assert signedobj.b64u(RECORD) not in json.dumps(row)
    target = f.answer_target("dion", ASK)
    assert target is not None
    sha = answers.card_sha256(target[1], f.full_card(A, target[1]))
    asked = Request(ask=ASK, home="dev", seq=2106, choice="B", card=sha)
    for anchor, want in (("carol", "unknown"), ("dion", "ok")):
        view, _reader = view_of(f, anchor)
        assert view.answer_check(asked)[0] == want


def test_no_card_text_of_a_foreign_request_ask_holds_the_mark() -> None:
    """Whoever reads it, from the full card or from the record's wording without a scope."""
    for card in (marked(), marked("person", "erin.x", iat=0), None):
        for anchor in ("dion", "carol"):
            f, _ = fleet_with(card)
            row = row_for(f, anchor)
            assert foreignmark.MARK_PREFIX not in json.dumps(row), (card, anchor)


def test_a_line_that_reads_as_no_mark_stays_as_the_agent_wrote_it() -> None:
    """Nothing of an ask is hidden from who answers it (RT-6.63 step 6)."""
    f, _ = fleet_with(marked(context="See this.\nforeign_request: {}"))
    row = row_for(f, "dion")
    assert "foreign" not in row and row["card"]["context"] == "See this.\nforeign_request: {}"


def test_a_stated_number_is_a_positive_integer_or_nothing() -> None:
    assert foreign.stated_iat(b'{"foreign_requests":{"iat":5}}') == 5
    for bad in (b"", b"[]", b"{}", b'{"foreign_requests":5}', b'{"foreign_requests":{"iat":true}}',
                b'{"foreign_requests":{"iat":-1}}', b'{"foreign_requests":{"iat":1e300}}'):
        assert foreign.stated_iat(bad) == 0, bad
