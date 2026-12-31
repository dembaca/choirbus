"""RT-6.70 (#1643, ADR-026's amendment of 2026-12-30): every case of tests/vectors/roles.json through
choirbus.roles, the readers of the owner's role wish, the crown holder's role record and the reviewer's
presence key `review`, and which role record counts (`pick`); the console's page is held to the same
cases."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from choirbus import roles

VECTORS = json.loads((Path(__file__).parents[2] / "tests/vectors/roles.json").read_text(encoding="utf-8"))


def _raw(case: dict[str, Any]) -> bytes:
    if "raw" in case:
        return str(case["raw"]).encode("utf-8")
    return json.dumps(case["body"], ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _check(got: object, case: dict[str, Any]) -> None:
    if "refused" in case:
        assert got == roles.Refused(case["refused"]), case["why"]
    else:
        assert not isinstance(got, roles.Refused), (case["why"], got)
        assert got.to_json() == case["out"], case["why"]  # type: ignore[attr-defined]


@pytest.mark.parametrize("case", VECTORS["wish"], ids=lambda c: c["why"])
def test_wish(case: dict[str, Any]) -> None:
    _check(roles.decode_wish(_raw(case), case["subject_role"], case["now"]), case)


@pytest.mark.parametrize("case", VECTORS["role_record"], ids=lambda c: c["why"])
def test_role_record(case: dict[str, Any]) -> None:
    _check(roles.decode_role_record(_raw(case), case["now"], case["written"]), case)


@pytest.mark.parametrize("case", VECTORS["review"], ids=lambda c: c["why"])
def test_review(case: dict[str, Any]) -> None:
    _check(roles.decode_review(case["value"], case["now"], case["written"]), case)


def _candidate(entry: dict[str, Any]) -> roles.RoleCandidate:
    return roles.RoleCandidate(agent=entry["agent"], raw=_raw(entry), written=entry["written"], owner=entry["owner"])


@pytest.mark.parametrize("case", VECTORS["pick"], ids=lambda c: c["why"])
def test_pick(case: dict[str, Any]) -> None:
    got = roles.pick_record([_candidate(e) for e in case["records"]], case["holder"], case["since"], case["owner"],
                            case["now"])
    assert (None if got is None else got.to_json()) == case["out"], case["why"]


def test_every_reason_has_a_case() -> None:
    """Each reason code the decoders give is reached by at least one case."""
    seen = {c["refused"] for part in ("wish", "role_record", "review") for c in VECTORS[part] if "refused" in c}
    assert seen == {"size", "json", "shape", "key", "v", "type", "subject", "role", "want", "state", "outcome", "term",
                    "future", "lapsed", "until", "count", "duplicate", "agent", "why"}


def test_constants() -> None:
    assert (roles.CROWN_WISH_SEC, roles.REVIEWER_WISH_SEC, roles.ENDING_MAX_SEC) == (3600, 28800, 28800)
    assert (roles.MAX_REVIEWERS, roles.AUTO_REVIEWERS) == (8, 3)
    assert (roles.MAX_ROLE_RECORD_BYTES, roles.MAX_WHY, roles.MAX_WHY_BYTES) == (3840, 120, 240)
