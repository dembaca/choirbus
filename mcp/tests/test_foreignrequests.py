"""Foreign requests per person (ADR-045, #1495): the record's bound at the carrier and the mark on the server's
ask, against the vectors the host and the console share (`tests/vectors/foreign-requests.json`)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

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
    m = fr.Mark(case["from"], case["who"], case["home"], case["post"], case["iat"],
                signedobj.unb64u(case["record"]) if case["record"] else b"")
    assert fr.mark_line(m) == case["line"]
    card = json.loads(case["card"])
    assert fr.read_mark(card) == m
    assert card["context"].endswith("\n" + case["line"])
    assert fr.MARK_PREFIX not in fr.shown_context(card["context"])
    if m.record:
        assert pinning.parse_envelope(m.record).kind == fr.KIND   # the record in force, for the page to build on


@pytest.mark.parametrize("case", MARKS["bad_marks"], ids=lambda c: c["why"])
def test_a_card_that_claims_the_mark_and_breaks_its_form_is_refused(case: dict[str, Any]) -> None:
    with pytest.raises(fr.MarkError):
        fr.read_mark(json.loads(case["card"]))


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
    sender = fr.Sender(case["from"], case["anchor"], case["member"], case["fyi"], case["refused"])
    assert fr.judge(setting, sender, case["owner"], public=case["public"]).verdict == case["verdict"]


def test_a_person_s_mark_takes_the_dots_only() -> None:
    with pytest.raises(fr.MarkError):
        fr.mark_line(fr.Mark("person", "bob~smith", "projekt-x", "n1:projekt-x:1"))
    assert "bob.smith" in fr.mark_line(fr.Mark("person", "bob.smith", "projekt-x", "n1:projekt-x:1"))
