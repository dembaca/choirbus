"""RT-6.56, ADR-022 points 3 and 5: the shared vectors of signed approvals (the `approvals` part of
tests/vectors/signed-approval.json), which the console's page is held to as well
(console/web/src/trust/approvals.test.ts): each case passes approvals.verify or fails by its rule."""
from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

from choirbus import approvals, trust
from choirbus.signedobj import SignedObjectError, unb64u

PART = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "signed-approval.json").read_text())["approvals"]


def _state() -> trust.State:
    p = PART["pins"]
    pin = trust.Pin(p["anchor"], "owner", tuple(p["keys"]), PART["now"] + 86400, PART["now"] - 86400, None)
    return trust.State(True, (pin,), p["rp_id"], p["origin"], MappingProxyType({}))


@pytest.mark.parametrize("case", PART["cases"], ids=lambda c: c["why"])
def test_each_vector_is_judged_by_its_rule(case: dict[str, Any]) -> None:
    f = case["facts"]
    facts = approvals.AskFacts(**(f | {"answers": tuple(f["answers"])}))
    raw = unb64u(case["envelope"])
    if case["rule"] == "ok":
        got = approvals.verify(raw, facts, _state(), PART["now"])
        assert (got.signer, got.answer, got.cls) == (PART["pins"]["anchor"], "go", f["cls"])
        return
    with pytest.raises(SignedObjectError) as e:
        approvals.verify(raw, facts, _state(), PART["now"])
    assert e.value.rule == case["rule"]


def test_the_vectors_cover_both_classes_passing() -> None:
    assert {c["facts"]["cls"] for c in PART["cases"] if c["rule"] == "ok"} == {"effect", "host"}
