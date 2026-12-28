"""Foreign requests per person (ADR-045, #1495): the record's bound at the carrier and the mark on the server's
ask, against the vectors the host and the console share (`tests/vectors/foreign-requests.json`)."""
from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from choirbus import foreignask, foreignentry
from choirbus import foreignrequests as fr
from choirbus import natsbus, pinning, signedobj

ROOT = Path(__file__).resolve().parents[2] / "tests" / "vectors"
MARKS = json.loads((ROOT / "foreign-requests.json").read_text())


def _biggest() -> dict[str, Any]:
    """A record as large as the schema lets a real one be: 16 homes of 64 characters with a level of 16
    letters, 32 anchors of 64, a signer of 64 and a credential id of 256 bytes."""
    homes = [{"home": f"h{i:02d}" + "x" * 61, "level": "a" * 16,
              "people": [f"p{2 * i + j:02d}" + "x" * 61 for j in range(2)]} for i in range(16)]
    obj = {"v": 1, "kind": fr.KIND, "signer": "s" * 64, "signer_key": signedobj.b64u(bytes(256)),
           "default": "a" * 16, "homes": homes, "until": 1800000000 + 30 * 86400,
           "iat": 1800000000, "exp": 1800000600, "nonce": signedobj.b64u(bytes(16))}
    signedobj.encode(obj)
    return obj


def test_the_largest_record_and_its_passkey_proof_stay_under_the_carriers_message_bound() -> None:
    # an RS256 signature, authenticator data with room for extensions, clientDataJSON with an origin of 256
    proof = {"authenticator_data": signedobj.b64u(bytes(128)), "signature": signedobj.b64u(bytes(256)),
             "client_data_json": signedobj.b64u(json.dumps({"type": "webauthn.get", "challenge": "c" * 43,
                                                            "origin": "https://" + "o" * 248,
                                                            "crossOrigin": False}).encode())}
    env = pinning.make_envelope(_biggest(), {"assertion": proof})
    assert len(env) <= natsbus.TRUST_MAX_BYTES
    assert pinning.parse_envelope(env).kind == fr.KIND


def test_a_record_over_its_byte_bound_is_refused() -> None:
    obj = {**_biggest(), "signer": "s" * 128, "signer_key": signedobj.b64u(bytes(1024))}
    with pytest.raises(signedobj.SignedObjectError, match="bytes"):
        signedobj.encode(obj)


@pytest.mark.parametrize("case", MARKS["marks"], ids=lambda c: c["why"])
def test_the_mark_vectors(case: dict[str, Any]) -> None:
    bare = fr.Mark(case["from"], case["who"], case["home"], case["post"], case["iat"],
                   signedobj.unb64u(case["record"]) if case["record"] else b"")
    given = case.get("given", {"text": case["text"], "times": 1})
    m = fr.with_text(bare, given["text"] * given["times"], case["files"])
    assert (m.text, m.cut, m.files) == (case["text"], case["cut"], case["files"])
    assert fr.mark_line(m) == case["line"]
    card = json.loads(case["card"])
    assert fr.read_mark(card) == m
    assert card["context"].endswith("\n" + case["line"])
    assert fr.MARK_PREFIX not in fr.shown_context(card["context"], card["scope"])
    assert fr.shown_context(card["context"]) == card["context"]  # without the mark's scope: whole (RT-6.63)
    if m.record:
        assert pinning.parse_envelope(m.record).kind == fr.KIND   # the record in force, for the page to build on


@pytest.mark.parametrize("case", MARKS["bad_marks"], ids=lambda c: c["why"])
def test_a_card_that_claims_the_mark_and_breaks_its_form_is_refused(case: dict[str, Any]) -> None:
    with pytest.raises(fr.MarkError, match=re.escape(case["error"])):   # each for its own reason
        fr.read_mark(json.loads(case["card"]))


def test_the_vectors_name_the_sizes() -> None:
    assert MARKS["sizes"] == {"text_max": fr.TEXT_MAX, "line_max": fr.MARK_MAX, "counted_in": "Unicode code points"}
    assert any(len(c["text"]) == fr.TEXT_MAX and len(c["text"].encode("utf-16-le")) // 2 > fr.TEXT_MAX and not c["cut"]
               for c in MARKS["marks"])


def _longest_ask(record: bytes, text: str) -> natsbus.OpenAsk:
    """The host's ask with every name at its bound, as server._post_foreign_ask builds it."""
    held = foreignentry.Held(post=f"n1:{'h' * 64}:{'9' * 18}", root="", channel="h" * 64, kind="mention", source="agent",
                             who="a" * 128, anchor="o" * 64, home="h" * 64, agent="b" * 26, at=1)
    need, context = foreignask.ask_texts(held, fr.Setting(iat=signedobj.INT_MAX, record=record))
    shown = context.rpartition("\n")[0]
    m = fr.Mark("agent", held.who, held.home, held.post, signedobj.INT_MAX, record)
    return natsbus.OpenAsk(mm=f"n1:{'h' * 64}:{'9' * 18}", kind="question", human="-", title=need, asked=2**40,
                           context=shown + "\n" + fr.mark_line(fr.with_text(m, text, 10)), where=f"post `{held.post}`",
                           answers=fr.ANSWERS, cls="approach", object=held.post, scope=fr.MARK_SCOPE)


@pytest.mark.parametrize("char", ["a", "ü", "語", "😀", "\n", '"'])
@pytest.mark.parametrize("record", [b"\xff" * natsbus.TRUST_MAX_BYTES, b"x"], ids=["largest record", "small record"])
def test_every_text_beside_every_record_gives_a_card_the_host_can_send(record: bytes, char: str) -> None:
    ask = _longest_ask(record, char * 20_000)
    assert natsbus.ask_card_text_len(ask) <= natsbus.ASK_CARD_TEXT_MAX       # what the console's reader takes
    body = natsbus.encode_ask_card(ask)                                      # raises over ASK_CARD_MAX_BYTES
    m = fr.read_mark(json.loads(body))
    assert m is not None and m.record == record and m.cut
    assert set(m.text) == {char} and 600 < len(m.text) <= fr.TEXT_MAX
    assert fr.MARK_PREFIX not in natsbus.clean_ask(ask).context              # the largest mark is a mark to it too


def test_a_text_is_cut_only_when_something_is_left_out() -> None:
    bare = fr.Mark("agent", "ann", "projekt-x", "n1:projekt-x:1")
    assert not fr.with_text(bare, "a" * fr.TEXT_MAX, 0).cut
    assert fr.with_text(bare, "a" * (fr.TEXT_MAX + 1), 0).cut
    assert fr.with_text(bare, "", 0) == bare


def test_half_a_surrogate_pair_becomes_the_replacement_character() -> None:
    bare = fr.Mark("agent", "ann", "projekt-x", "n1:projekt-x:1")
    m = fr.with_text(bare, "a\ud83d\ude00b\ud800", 0)
    assert (m.text, m.cut) == ("a😀b\ufffd", False)
    with pytest.raises(fr.MarkError, match="UTF-8"):
        fr.mark_line(replace(bare, text="\ud800"))


def test_a_direct_message_takes_no_text_and_no_files() -> None:
    dm = fr.Mark("agent", "ann", "projekt-x", "n1:@dm:1")
    assert fr.with_text(dm, "between us", 3) == dm
    for broken in (replace(dm, text="between us"), replace(dm, files=3)):
        with pytest.raises(fr.MarkError, match="direct message"):
            fr.mark_line(broken)


def test_neither_the_marks_repr_nor_an_error_shows_the_text() -> None:
    m = fr.with_text(fr.Mark("agent", "ann", "projekt-x", "n1:projekt-x:1"), "drawn-marker-7f3a", 0)
    assert "drawn-marker" not in repr(m)
    with pytest.raises(fr.MarkError) as err:
        fr.mark_line(replace(m, text="drawn-marker-7f3a" * 400))
    assert "drawn-marker" not in str(err.value)


def test_a_card_without_the_mark_has_none() -> None:
    card = json.loads(MARKS["marks"][0]["card"])
    assert fr.read_mark({**card, "scope": ""}) is None


def test_the_answers_and_their_ids_are_fixed_in_their_order() -> None:
    assert MARKS["answers"] == list(fr.ANSWERS) == ["Yes, and here", "Once", "No"]
    assert MARKS["answer_ids"] == list(fr.ANSWER_IDS) == ["yes_here", "once", "no"]


def test_the_marks_line_survives_the_cards_normalisation() -> None:
    for case in MARKS["marks"]:
        assert natsbus.card_block(case["line"], 10**6) == case["line"]


@pytest.mark.parametrize("case", MARKS["anchors"], ids=lambda c: c["why"])
def test_one_spelling_of_an_anchor(case: dict[str, Any]) -> None:
    assert fr.anchor(case["given"]) == case["anchor"]


@pytest.mark.parametrize("case", MARKS["judgements"], ids=lambda c: c["why"])
def test_the_judgement_vectors(case: dict[str, Any]) -> None:
    setting = fr.Setting(wait=True) if case["level"] == "wait" else fr.Setting(case["level"], tuple(case["people"]))
    setting = replace(setting, iat=case["iat"])
    sender = fr.Sender(case["from"], case["anchor"], case["member"], case["fyi"], case["refused_iat"])
    got = fr.judge(setting, sender, case["owner"], public=case["public"], owner_waits=case.get("owner_waits", False))
    assert got.verdict == case["verdict"]


def test_a_person_s_mark_takes_the_dots_only() -> None:
    with pytest.raises(fr.MarkError):
        fr.mark_line(fr.Mark("person", "bob~smith", "projekt-x", "n1:projekt-x:1"))
    assert "bob.smith" in fr.mark_line(fr.Mark("person", "bob.smith", "projekt-x", "n1:projekt-x:1"))


@pytest.mark.parametrize("case", MARKS["approve_here"], ids=lambda c: c["why"])
def test_yes_and_here_builds_on_the_cards_record(case: dict[str, Any]) -> None:
    got = fr.approve_here(case["record"], case["home"], case["person"], case["now"])
    assert got == {k: case[k] for k in ("default", "homes", "until", "iat")}
    assert got["until"] - got["iat"] == fr.RENEW_SEC == 30 * 86400        # as "Renew"
    assert got["iat"] > case["record"]["iat"]
    kept = {e["home"]: e for e in case["record"]["homes"]}
    for e in got["homes"]:
        if e["home"] != case["home"]:
            assert e == kept[e["home"]]                                     # every other entry unchanged
    entry = next(e for e in got["homes"] if e["home"] == case["home"])
    assert entry["level"] == kept.get(case["home"], {"level": case["record"]["default"]})["level"]


@pytest.mark.parametrize("case", MARKS["approve_here_refused"], ids=lambda c: c["why"])
def test_yes_and_here_refused_where_the_record_is_full(case: dict[str, Any]) -> None:
    with pytest.raises(fr.ApproveError):
        fr.approve_here(case["record"], case["home"], case["person"], case["now"])


@pytest.mark.parametrize("case", MARKS["yes_here_offered"], ids=lambda c: c["why"])
def test_yes_and_here_only_on_the_newest_record(case: dict[str, Any]) -> None:
    assert fr.yes_here_offered(fr.read_mark(json.loads(case["card"])), case["known_iat"]) is case["offered"]


@pytest.mark.parametrize("case", MARKS["answered"], ids=lambda c: c["why"])
def test_what_an_answer_does(case: dict[str, Any]) -> None:
    m = fr.read_mark(json.loads(case["card"]))
    assert m is not None
    in_force = fr.Setting("approved", tuple(case["people"]), home=case["in_force_home"], iat=case["in_force_iat"])
    assert fr.answered(case["index"], m, in_force, case["requester"]) == case["does"]


def test_the_marks_line_stays_out_of_the_ask_record_and_the_post() -> None:
    from choirbus import server

    case = MARKS["marks"][1]
    card = json.loads(case["card"])
    ask = natsbus.OpenAsk(mm=card["mm"], kind="question", human="-", title=card["title"], asked=card["asked"],
                          context=card["context"], decision=card["decision"], answers=tuple(card["answers"]),
                          cls="approach", object=card["object"], scope=card["scope"])
    assert fr.MARK_PREFIX not in natsbus.clean_ask(ask).context              # the record on NATS
    assert fr.MARK_PREFIX not in natsbus.ask_card_bytes(ask).decode()         # the v1 card a reader hashes
    assert fr.MARK_PREFIX in natsbus.ask_card_bytes_v3(ask).decode()          # the full card the console reads
    assert natsbus.card_cut(ask)                                              # so a console answers from the full card
    assert fr.shown_context(card["context"], fr.MARK_SCOPE) == "Someone of another circle asks one of your agents."
    assert fr.shown_context(case["line"], fr.MARK_SCOPE) == ""
    src = Path(server.__file__).read_text()
    assert '("Context", foreignmark.shown_context(context, scope))' in src       # the post's Context field


def test_only_a_marked_card_loses_a_line_that_reads_as_a_mark() -> None:
    """RT-6.63 step 6: an agent's own context line with the prefix, or one that is no valid mark, stays shown."""
    own = "Context of my own.\nforeign_request: not a mark"
    assert fr.shown_context(own) == own
    assert fr.shown_context(own, fr.MARK_SCOPE) == own            # the scope, but no mark: whole
    line = MARKS["marks"][0]["line"]
    assert fr.shown_context("mine\n" + line) == "mine\n" + line   # a mark without the card's scope: whole
    assert fr.shown_context("mine\n" + line, fr.MARK_SCOPE) == "mine"
