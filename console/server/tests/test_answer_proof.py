"""A classed ask's card (v3, ADR-021) and a console answer with a signed approval's `proof`
(RT-6.56, ADR-022 point 4): the console's strict card decoder against the shared vectors
(`tests/vectors/ask-card-v3.json`), the v3 hash and the typed action on `/v1/asks`, and the
request's `proof`, which goes out only to an agent on 0.125.0 or later for a classed ask, in a
body the MCP server's own decoder takes."""
from __future__ import annotations

import base64
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import natsbus
from choirbus.natsbus import OpenAsk, ask_card_bytes_v2, ask_card_bytes_v3, ask_card_sha256_v3

from console_server import answers, askcards
from console_server.answers import BadRequest, decode_request
from test_answers import A, GO_ASK, console, go_ask, post, view_of  # noqa: F401 - console: the fixture
from test_askcards import Feed, row_of, setup, subject

VECTORS = json.loads((Path(__file__).resolve().parents[3] / "tests" / "vectors" / "ask-card-v3.json").read_text())
ACCEPTED = [v for v in VECTORS if v["accepted"]]


def vector_ask(v: dict[str, Any]) -> OpenAsk:
    return OpenAsk(**{**v["ask"], "answers": tuple(v["ask"]["answers"]), "human": natsbus.NO_OWNER})


@pytest.mark.parametrize("v", ACCEPTED, ids=[v["why"] for v in ACCEPTED])
def test_the_console_takes_each_accepted_card_v3_as_the_agent_wrote_it(v: dict[str, Any]) -> None:
    home, seq = v["ask"]["mm"].split(":")[1:]
    data = v["card"].encode()
    got_home, agent, got_seq, ask = askcards.decode_card(subject(seq=int(seq), home=home), data)
    assert (got_home, agent, got_seq) == (home, A, int(seq))
    want = {"action": "", "object": "", "scope": "", **v["ask"]}
    assert (ask.cls, ask.action, ask.object, ask.scope) == (
        want["cls"], want["action"], natsbus.card_text(want["object"], 200) or "",
        natsbus.card_text(want["scope"], 200) or "")
    assert ask_card_sha256_v3(ask) == v["sha256"]      # the console hashes what the agent hashed


def _card(**over: Any) -> bytes:
    obj = json.loads(ACCEPTED[0]["card"])
    obj.update(over)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _mm_subject() -> str:
    return subject(seq=4711, home="projekt-x")


@pytest.mark.parametrize(("data", "rule"), [
    (_card(v=2), "not v 3"),
    (_card(**{"class": "admin"}), "none of ADR-021's"),
    (_card(action="install"), "none of ADR-021's"),               # a host action on an effect ask
    (_card(**{"class": "approach"}), "none of ADR-021's"),       # approach names no action
    (_card(object="x" * 201), "object is no text"),
    (_card(scope=7), "scope is no text"),
    (_card(object=" o/r#12"), "not what the agent's own card encodes to"),   # not normalised
    (json.dumps({k: v for k, v in json.loads(ACCEPTED[0]["card"]).items() if k != "scope"},
                sort_keys=True, separators=(",", ":")).encode(), "not the ten keys"),
])
def test_the_decoder_refuses_a_card_v3_outside_the_rules(data: bytes, rule: str) -> None:
    with pytest.raises(askcards.Refused, match=rule):
        askcards.decode_card(_mm_subject(), data)


def test_a_card_v2_still_reads_as_unclassed() -> None:
    _h, _a, _s, ask = askcards.decode_card(subject(), ask_card_bytes_v2(go_ask()))
    assert ask.cls == "" and ask.action == ""


# --- /v1/asks and the answer check -----------------------------------------------------------

def classed(**over: Any) -> OpenAsk:
    return dataclasses.replace(go_ask(**over), cls="effect", action="merge", object="o/r#118",
                               scope="PR 118")


def setup_v3(release: str = "v0.125.0", card: OpenAsk | None = None) -> Any:
    fleet, book = setup(release=release, record=go_ask())
    assert Feed(book)(subject(), ask_card_bytes_v3(card or classed()))
    return fleet


def test_a_classed_ask_shows_its_typed_action_and_the_v3_hash() -> None:
    c = row_of(setup_v3())["card"]
    assert c["sha256"] == ask_card_sha256_v3(classed())
    assert (c["class"], c["action"], c["object"], c["scope"], c["agent"]) == (
        "effect", "merge", "o/r#118", "PR 118", A)
    assert c["console_answer"] is True


def test_an_unclassed_ask_shows_no_class() -> None:
    fleet, _ = setup(release="v0.125.0", record=go_ask(), card=go_ask())
    assert "class" not in row_of(fleet)["card"] and "agent" not in row_of(fleet)["card"]


PROOF = base64.urlsafe_b64encode(b'{"v":1,"kind":"envelope"}').decode().rstrip("=")


def req_of(proof: str | None = PROOF, card: str | None = None, **over: Any) -> answers.Request:
    body: dict[str, Any] = {"ask": GO_ASK, "choice": "go",
                            "card": card or ask_card_sha256_v3(classed()), **over}
    if proof is not None:
        body["proof"] = proof
    return decode_request(json.dumps(body).encode())


def test_answer_check_takes_the_v3_hash_and_a_proof_for_a_classed_ask_on_0_125_0() -> None:
    view, _ = view_of(setup_v3())
    assert view.answer_check(req_of(proof=None))[0] == "ok"
    state, target = view.answer_check(req_of())
    assert state == "ok" and target is not None and target[1].cls == "effect"


def test_a_proof_never_goes_to_an_agent_before_0_125_0() -> None:
    """A host before 0.125.0 writes no card v3 and drops a body with `proof` (not format v1), so
    even a plain yes would be lost: the console refuses the proof (`proof`), and the same answer
    without one goes."""
    fleet, _ = setup(release="v0.124.0", record=go_ask(), card=go_ask())
    view, _ = view_of(fleet)
    card = natsbus.ask_card_sha256_v2(go_ask())
    assert view.answer_check(req_of(card=card))[0] == "proof"
    assert view.answer_check(req_of(proof=None, card=card))[0] == "ok"


async def test_a_signed_answer_is_no_repeat_of_an_earlier_try() -> None:
    """The read of #1115: a yes without a proof, then the same yes with one, or a second proof after
    the host dropped the first, is a new answer (its own publish), not the first try's result; the
    same proof again is a repeat. The per-minute bound still holds."""
    bounds = answers.Bounds()
    plain, signed = req_of(proof=None), req_of()
    other = req_of(proof=PROOF + "x")
    first = bounds.take("dion", plain, now=0.0)
    assert first is not None
    first.set_result(answers.Result(202, {"state": "sent"}))
    assert bounds.repeat("dion", plain, now=1.0) is first
    assert bounds.repeat("dion", signed, now=1.0) is None
    assert bounds.take("dion", signed, now=1.0) is not None
    assert bounds.repeat("dion", signed, now=2.0) is not None          # the same proof: a repeat
    assert bounds.take("dion", other, now=2.0) is not None              # a new proof: its own try
    assert bounds.take("dion", plain, now=3.0) is None                  # one plain answer per 10 s
    for i in range(3):
        assert bounds.take("dion", req_of(proof=PROOF + "y" * (i + 1)), now=4.0) is not None
    assert bounds.take("dion", req_of(proof=PROOF + "z"), now=5.0) is None   # six a minute


def test_a_proof_for_an_unclassed_ask_is_refused_and_the_plain_answer_goes() -> None:
    fleet, _ = setup(release="v0.125.0", record=go_ask(), card=go_ask())
    view, _ = view_of(fleet)
    card = natsbus.ask_card_sha256_v2(go_ask())
    assert view.answer_check(req_of(card=card))[0] == "proof"
    assert view.answer_check(req_of(proof=None, card=card))[0] == "ok"


def test_the_body_carries_the_proof_and_the_agents_decoder_takes_it() -> None:
    r = req_of()
    out = answers.body(r, "Dion")
    got = natsbus.decode_console_answer(out)
    assert got.proof == b'{"v":1,"kind":"envelope"}' and got.card == r.card
    assert b'"proof"' not in answers.body(req_of(proof=None), "Dion")


def test_the_largest_proof_with_the_largest_name_fits_the_agents_bound() -> None:
    big = "A" * answers.PROOF_CHARS_MAX
    r = decode_request(json.dumps({"ask": "n1:dev:" + "9" * 18, "choice": "go", "card": "0" * 64,
                                   "proof": big}).encode())
    out = answers.body(r, "\U0001f600" * natsbus.ANSWER_NAME_MAX)
    assert len(out) <= natsbus.ANSWER_PROOF_MAX
    natsbus.decode_console_answer(out)


@pytest.mark.parametrize(("proof", "why"), [
    ("", "proof"), ("a+b", "proof"), ("a=", "proof"), (7, "proof"),
    ("A" * (answers.PROOF_CHARS_MAX + 1), "proof|bound"),
])
def test_a_proof_outside_its_form_is_a_bad_request(proof: Any, why: str) -> None:
    with pytest.raises(BadRequest, match=why):
        req_of(proof=proof)


def test_a_body_without_a_proof_keeps_its_512_bytes() -> None:
    with pytest.raises(BadRequest, match="512"):
        decode_request(json.dumps({"ask": GO_ASK, "choice": "go", "card": "0" * 64}).encode()
                       + b" " * 600)


# --- the class is not known until the card is read (#1767, RT-6.56) ---------------------------

def plain(choice: str = "go", card: str | None = None) -> answers.Request:
    """A yes (or no) without a proof, over the record's hash unless another is given."""
    return req_of(proof=None, choice=choice, card=card or natsbus.ask_card_sha256(go_ask()))


def test_with_only_the_short_record_no_unsigned_yes_goes_and_the_card_ends_the_wait() -> None:
    """Just after posting, and after a new login whose card store starts empty: the record is there,
    the card is not. The row says so, a yes without a proof is refused, a "no" goes; once the card is
    there, the class is known."""
    fleet, book = setup(release="v0.125.0", record=go_ask())
    view, _ = view_of(fleet)
    c = row_of(fleet)["card"]
    assert c["class_pending"] is True and "class" not in c and c["console_answer"] is True
    assert view.answer_check(plain())[0] == "class_unknown"
    assert view.answer_check(plain("no"))[0] == "ok"

    assert Feed(book)(subject(), ask_card_bytes_v3(classed()))
    c = row_of(fleet)["card"]
    assert "class_pending" not in c and c["class"] == "effect"
    assert view.answer_check(plain())[0] == "card"   # the page reads the ask again, then signs
    assert view.answer_check(req_of())[0] == "ok"


async def test_the_route_answers_class_unknown_with_409(console: Any, monkeypatch: Any) -> None:  # noqa: F811
    """The route's refusal is counted by its reason like every other; the plain no goes out."""
    fleet, _ = setup(release="v0.125.0", record=go_ask())
    view, reader = view_of(fleet)
    monkeypatch.setattr(console, "_view", lambda token: view)
    monkeypatch.setattr(answers, "CONFIRM_WAIT_SEC", 0.05)
    body = {"ask": GO_ASK, "choice": "go", "card": natsbus.ask_card_sha256(go_ask())}
    assert await post(console, body) == (409, {"state": "class_unknown"})
    assert reader.sent == []
    assert 'answers_refused_total{reason="class_unknown"} 1' in "\n".join(console.telemetry.render())
    assert (await post(console, {**body, "choice": "no"}))[0] == 202 and len(reader.sent) == 1


@pytest.mark.parametrize("release", ["v0.124.0", "v0.112.0"])
def test_an_older_host_has_no_class_to_wait_for_even_without_cards(release: str) -> None:
    """0.124.0 classes no ask; 0.112.0 publishes no card at all: neither waits."""
    fleet, _ = setup(release=release, record=go_ask())
    view, _ = view_of(fleet)
    assert "class_pending" not in row_of(fleet)["card"]
    assert view.answer_check(plain())[0] == "ok"


def test_a_card_without_a_class_ends_the_wait() -> None:
    fleet, _ = setup(release="v0.125.0", record=go_ask(), card=go_ask())
    view, _ = view_of(fleet)
    assert "class_pending" not in row_of(fleet)["card"]
    assert view.answer_check(plain(card=natsbus.ask_card_sha256_v2(go_ask())))[0] == "ok"


def test_a_question_waits_for_no_class() -> None:
    ask = go_ask(kind="question")
    fleet, _ = setup(release="v0.125.0", record=ask)
    view, _ = view_of(fleet)
    assert "class_pending" not in row_of(fleet)["card"]
    assert view.answer_check(plain(card=natsbus.ask_card_sha256(ask)))[0] == "ok"


@pytest.mark.parametrize(("given", "choice", "want"), [
    ((), "no", True), (("Go", " no-go"), "no", True), (("go", "no-go"), "go", False),
    (("Merge", "Wait"), "no", False), (("a", "b", "c"), "A", False),
])
def test_only_the_plain_no_of_a_go_no_go_ask_is_a_refusal(
        given: tuple[str, ...], choice: str, want: bool) -> None:
    assert answers.refusal(given, choice) is want

