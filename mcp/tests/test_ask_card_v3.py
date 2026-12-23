"""RT-6.11, ADR-021 and ADR-022 point 3, #1108: an ask's class and typed action, the card v3 that carries
them (`natsbus.ask_card_v3`), and the vectors the console's decoder is held to (`tests/vectors/ask-card-v3.json`)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import askclass, natsbus
from choirbus.askwords import Hit

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "ask-card-v3.json").read_text())


def _ask(src: dict[str, Any]) -> natsbus.OpenAsk:
    return natsbus.OpenAsk(**{"human": "-", **{k: tuple(v) if k == "answers" else v for k, v in src.items()}})


@pytest.mark.parametrize("case", VECTORS, ids=[c["why"] for c in VECTORS])
def test_the_vectors_every_implementation_shares(case: dict[str, Any]) -> None:
    ask = _ask(case["ask"])
    if not case["accepted"]:
        with pytest.raises(natsbus.NatsBusError):
            natsbus.ask_card_bytes_v3(ask)
        return
    raw = natsbus.ask_card_bytes_v3(ask)
    assert raw.decode() == case["card"]
    assert natsbus.ask_card_sha256_v3(ask) == case["sha256"] == hashlib.sha256(raw).hexdigest()
    card = json.loads(raw)
    assert card["v"] == 3 and len(card) == 14 and card["class"] == ask.cls and card["action"] == ask.action


def test_the_card_v3_is_the_card_v2_with_four_keys_and_v_3() -> None:
    a = _ask(VECTORS[0]["ask"])
    v2, v3 = natsbus.ask_card_v2(a), natsbus.ask_card_v3(a)
    assert {k: v for k, v in v3.items() if k not in ("class", "action", "object", "scope", "v")} \
        == {k: v for k, v in v2.items() if k != "v"} and v2["v"] == 2


def test_the_card_published_follows_the_class() -> None:
    classed, plain = _ask(VECTORS[0]["ask"]), _ask({**VECTORS[0]["ask"], "cls": "", "action": "", "object": "", "scope": ""})
    assert json.loads(natsbus.encode_ask_card(classed))["v"] == 3
    assert json.loads(natsbus.encode_ask_card(plain))["v"] == 2   # an ask of an older server stays unclassed


def test_the_lists_of_adr_021_point_3() -> None:
    assert askclass.CLASSES == ("approach", "effect", "host")
    assert askclass.ACTIONS["host"] == ("tool", "run", "sandbox", "secret", "login", "install", "trust", "permission", "settings")
    assert askclass.ACTIONS["effect"] == ("merge", "tag", "release", "publish", "deploy", "push", "delete", "write", "spend", "run")
    assert askclass.ACTIONS["approach"] == ()
    with pytest.raises(askclass.ClassError, match="merge, tag"):
        askclass.check("effect", "rm")
    with pytest.raises(askclass.ClassError, match="none"):
        askclass.check("approach", "merge")
    assert askclass.known("host", "tool") and not askclass.known("host", "") and not askclass.known("x", "")


def test_a_reader_that_does_not_know_a_class_treats_it_as_host_and_the_higher_class_counts() -> None:
    assert askclass.higher("approach", "effect") == "effect" and askclass.higher("host", "effect") == "host"
    assert askclass.higher("effect", "mystery") == "host"


def test_the_server_lifts_a_class_by_words_and_never_lowers_it() -> None:
    effect = askclass.Typed("effect", "write", "o/r#1", "one PR")
    assert askclass.lift(askclass.Typed("approach"), (Hit("merge", "merge"),), "merge it") == askclass.Typed("effect", "merge")
    assert askclass.lift(askclass.Typed("approach"), (), "wipe the secrets of the sandbox").cls == "host"
    assert askclass.lift(effect, (), "just a comment") == effect                      # nothing to lift
    assert askclass.lift(askclass.Typed("host", "trust"), (Hit("merge", "merge"),), "merge") == askclass.Typed("host", "trust")  # never lowered
    assert askclass.lift(effect, (Hit("install", "install"),), "install x") == askclass.Typed("host", "install", "o/r#1", "one PR")  # object and scope stay
    # words that turn up in ordinary asks lift nothing (ADR-021 point 2): "key", "trust", "settings"
    assert askclass.lift(askclass.Typed("approach"), (), "the release keys, a key question, trust and settings").cls == "approach"
