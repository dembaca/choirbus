"""The signed objects' encoding and signature checks (RT-6.52, ADR-022 point 3, ADR-024), against
the vectors the Python, Go and TypeScript implementations share (`tests/vectors/signed-approval.json`),
and the rules a vector cannot hold: the time window, the kinds and the reader's fail-closed."""
from __future__ import annotations

import json
from pathlib import Path
from collections.abc import Iterator, Mapping
from typing import Any

import pytest

from choirbus import signedobj as so

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "tests" / "vectors" / "signed-approval.json").read_text())


def _rule(case: dict[str, Any]) -> str | None:
    return None if case["rule"] == "ok" else case["rule"]


@pytest.mark.parametrize("case", VECTORS["base64url"], ids=lambda c: c["text"] or "empty")
def test_base64url_vectors(case: dict[str, Any]) -> None:
    if case["accepted"]:
        assert so.unb64u(case["text"]) == bytes.fromhex(case["hex"])
        assert so.b64u(bytes.fromhex(case["hex"])) == case["text"]
    else:
        with pytest.raises(so.SignedObjectError):
            so.unb64u(case["text"])


@pytest.mark.parametrize("case", VECTORS["canonical"], ids=lambda c: c["why"])
def test_canonical_vectors(case: dict[str, Any]) -> None:
    if case["accepted"]:
        assert so.canonical(case["value"]).decode() == case["bytes"]
    else:
        with pytest.raises(so.SignedObjectError):
            so.canonical(case["value"])


@pytest.mark.parametrize("case", VECTORS["objects"], ids=lambda c: c["why"])
def test_object_vectors_parse_and_reencode_to_the_same_bytes(case: dict[str, Any]) -> None:
    raw = case["bytes"].encode()
    kind, obj = so.parse(raw)
    assert kind == case["kind"] == obj["kind"]
    assert so.encode(obj) == raw
    assert so.digest(raw) == case["digest"]


@pytest.mark.parametrize("case", VECTORS["bad_objects"], ids=lambda c: c["why"])
def test_bad_object_vectors_are_refused_with_their_rule(case: dict[str, Any]) -> None:
    with pytest.raises(so.SignedObjectError) as e:
        so.parse(case["raw"].encode())
    assert e.value.rule == case["rule"]


@pytest.mark.parametrize("case", VECTORS["approval_levels"], ids=lambda c: c["why"])
def test_the_level_a_chat_approvals_record_gives_a_home(case: dict[str, Any]) -> None:
    """ADR-025's amendment of 2026-12-23, points 1 and 2 (#1379)."""
    kind, obj = so.parse(case["bytes"].encode())
    assert kind == "chat-approvals"
    assert so.chat_approval_level(obj, case["home"]) == case["level"]


def test_the_vectors_give_every_level_and_the_strictest_is_first() -> None:
    assert {c["level"] for c in VECTORS["approval_levels"]} == set(so.APPROVAL_LEVELS)
    assert so.APPROVAL_LEVELS[0] == "all"


@pytest.mark.parametrize("case", VECTORS["foreign_levels"], ids=lambda c: c["why"])
def test_the_level_and_the_people_a_foreign_requests_record_gives_a_home(case: dict[str, Any]) -> None:
    """ADR-045 points 1 and 2 (#1495)."""
    kind, obj = so.parse(case["bytes"].encode())
    assert kind == "foreign-requests"
    assert so.foreign_request_level(obj, case["home"]) == (case["level"], tuple(case["people"]))


def test_the_foreign_levels_vectors_give_every_level() -> None:
    assert set(so.FOREIGN_LEVELS) <= {c["level"] for c in VECTORS["foreign_levels"]}
    assert so.FOREIGN_LEVELS == ("nobody", "approved", "members")


def test_a_chat_approvals_is_no_approval_and_no_certificate() -> None:
    """Its bytes pass no reader of a signed approval (RT-6.56), which has kinds of its own."""
    for case in (c for c in VECTORS["objects"] if c["kind"] == "chat-approvals"):
        with pytest.raises(so.SignedObjectError) as e:
            so.parse_approval(case["bytes"].encode())
        assert e.value.rule == "kind"
    assert not set(so.KINDS) & set(so.APPROVAL_SCHEMAS)


def test_a_pattern_names_exactly_the_patterns_and_partners_adr_026_gives() -> None:
    """ADR-026 point 3 (#807): `coordinator` or `ad-hoc`, the partner `allowed` or `none`, by value; the vectors hold
    each, and one with a pattern a later release may add is refused whole."""
    assert so.PATTERNS == ("coordinator", "ad-hoc") and so.PARTNERS == ("allowed", "none")
    good = [json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "pattern"]
    assert {o["pattern"] for o in good} == set(so.PATTERNS) and {o["partners"] for o in good} == set(so.PARTNERS)
    assert max(o["until"] - o["iat"] for o in good) == so.TERM_MAX
    assert set(so.SCHEMAS["pattern"]) == {"signer", "signer_key", "home", "pattern", "partners", "until", "iat", "exp",
                                          "nonce"}


def test_a_pattern_may_designate_reviewers_and_says_nothing_else_there() -> None:
    """RT-6.70 step 8 (#1643, ADR-026's amendment of 2026-12-30, point 3): `reviewers` is optional, its one value
    `designated`; absent is none. The vectors hold a record with it and records without it."""
    assert so.REVIEWERS == ("designated",) and set(so.OPTIONAL) == {"pattern"}
    assert set(so.OPTIONAL["pattern"]) == {"reviewers"}
    good = [json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "pattern"]
    assert {o.get("reviewers", "") for o in good} == {"", "designated"}
    refused = [json.loads(c["raw"])["reviewers"] for c in VECTORS["bad_objects"] if '"reviewers"' in c["raw"]]
    assert all(r in refused for r in ("yes", True, "none", None, "Designated", ["designated"]))


@pytest.mark.parametrize("case", VECTORS["pattern_ties"], ids=lambda c: c["why"])
def test_of_two_patterns_of_one_second_the_vectors_name_the_one_kept(case: dict[str, Any]) -> None:
    """RT-6.70 step 8: of the same second reviewers none goes before `designated`, after the pattern and the partner
    (pattern._newer, the host's one order); the digest decides only last."""
    from types import SimpleNamespace

    from choirbus import pattern

    first, second = (SimpleNamespace(obj=so.parse(case[k].encode())[1], digest=so.digest(case[k].encode()))
                     for k in ("first", "second"))
    assert first.obj["iat"] == second.obj["iat"]
    winner = first if case["wins"] == "first" else second
    loser = second if winner is first else first
    assert pattern._newer(winner, loser) and not pattern._newer(loser, winner)  # type: ignore[arg-type]


def test_a_pattern_never_comes_unsigned() -> None:
    """Only the passkey sets a pattern (ADR-026 point 2): RT-6.64's unsigned form refuses the kind."""
    from choirbus import pinning, unsigned

    obj = json.loads(next(c["bytes"] for c in VECTORS["objects"] if c["kind"] == "pattern"))
    assert so.check_object(obj) == "pattern"  # signed, it is a kind of its own
    obj["signer_key"] = ""
    with pytest.raises(so.SignedObjectError) as e:
        unsigned.parse(pinning.make_envelope(obj, {}))
    assert e.value.rule == "kind"


def test_a_mandate_names_the_home_the_coordinator_the_end_and_the_note() -> None:
    """ADR-025's amendment of 2026-12-30 (#1383): `home` is the home itself (as the carrier's
    subject names it), `coordinator` the name of the home whose crown gives the tasks — never a
    person — or '' for the end ("this home's coordinator", as a follow that names nobody ends
    the follow), never the home's own coordinator, and an end with no note."""
    assert set(so.SCHEMAS["mandate"]) == {"signer", "signer_key", "home", "coordinator", "until", "note",
                                          "iat", "exp", "nonce"}
    good = [json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "mandate"]
    assert {not o["coordinator"] for o in good} == {True, False}  # a mandate and its end
    assert max(o["until"] - o["iat"] for o in good) == so.MANDATE_TERM
    assert not next(o for o in good if not o["coordinator"])["note"]


def test_every_kind_has_a_vector_and_every_vector_a_kind() -> None:
    assert {c["kind"] for c in VECTORS["objects"]} == set(so.KINDS) == set(so.SCHEMAS) == set(so.LIFE)


@pytest.mark.parametrize("case", VECTORS["assertions"], ids=lambda c: c["why"])
def test_assertion_vectors(case: dict[str, Any]) -> None:
    def run() -> None:
        so.verify_assertion(
            public=so.unb64u(case["public"]), alg=case["alg"],
            authenticator_data=so.unb64u(case["authenticator_data"]),
            client_data_json=so.unb64u(case["client_data_json"]),
            signature=so.unb64u(case["signature"]), challenge_bytes=so.unb64u(case["challenge_bytes"]),
            rp_id=case["rp_id"], origin=case["origin"])
    if case["rule"] == "ok":
        run()
        return
    with pytest.raises(so.SignedObjectError) as e:
        run()
    assert e.value.rule == case["rule"]


def test_the_vectors_cover_each_algorithm_and_the_refusals_the_review_named() -> None:
    algs = {c["alg"] for c in VECTORS["assertions"] if c["rule"] == "ok"}
    rules = {c["rule"] for c in VECTORS["assertions"]}
    assert algs == set(so.ALGS)
    assert {"client-type", "cross-origin", "origin", "rp-id", "challenge", "presence", "user-verification",
            "signature", "key", "auth-data"} <= rules
    assert any(c["why"] == "an RSA key below 2048 bits" and c["rule"] == "key" for c in VECTORS["assertions"])


def _removal(**kw: Any) -> dict[str, Any]:
    obj = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "key-removed")
    obj.update(kw)
    return obj


NOW = 1_800_000_300


@pytest.mark.parametrize(("kw", "rule"), [
    ({}, None),
    ({"iat": NOW + 60, "exp": NOW + 600}, None),  # the skew is allowed
    ({"iat": NOW + 61, "exp": NOW + 100}, "iat-future"),
    ({"exp": NOW}, "expired"),
    ({"exp": NOW - 1}, "expired"),
    # a future iat (within the skew) cannot stretch the life beyond now + life + skew
    ({"iat": NOW + 60, "exp": NOW + 60 + 7 * 24 * 3600}, None),
])
def test_the_live_window_by_the_hosts_own_clock(kw: dict[str, Any], rule: str | None) -> None:
    obj = _removal(**kw)
    if rule is None:
        so.check_window(obj, NOW)
        return
    with pytest.raises(so.SignedObjectError) as e:
        so.check_window(obj, NOW)
    assert e.value.rule == rule


def test_a_late_removal_still_applies_by_its_signed_times() -> None:
    """ADR-024 points 4 and 8: a key removal, or a key added, that reaches a host offline for longer
    than its life is not refused for being old; only the future is."""
    for kind in ("key-removed", "key-added"):
        obj = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == kind)
        so.check_signed_times(obj, obj["exp"] + 90 * 24 * 3600)
        so.check_signed_times(obj, obj["iat"])
        with pytest.raises(so.SignedObjectError) as e:
            so.check_signed_times(obj, obj["iat"] - so.SKEW_SEC - 1)
        assert e.value.rule == "iat-future"
        with pytest.raises(so.SignedObjectError):
            so.check_window(obj, obj["exp"] + 1)  # the live window is not the arrival gate


def test_the_owner_key_lives_ten_minutes_at_most() -> None:
    obj = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "owner-key")
    so.check_window(obj, obj["iat"] + 1)
    with pytest.raises(so.SignedObjectError):
        so.encode(dict(obj, exp=obj["iat"] + 601))


def test_an_object_of_another_kind_does_not_fit_a_kind_s_keys() -> None:
    # a key removal's keys on a key-added, and a key-added's on a key removal, are both refused
    added = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "key-added")
    with pytest.raises(so.SignedObjectError):
        so.encode(dict(added, kind="key-removed"))
    with pytest.raises(so.SignedObjectError):
        so.encode(dict(_removal(), kind="key-added"))


_OLD_KIND_WHY = "no kind since 0.123.0"


def test_the_five_kinds_that_left_with_0_123_0_are_refused_as_unknown() -> None:
    cases = [c for c in VECTORS["bad_objects"] if c["why"].endswith(_OLD_KIND_WHY)]
    assert {json.loads(c["raw"])["kind"] for c in cases} == {
        "invitation", "acceptance", "renewal", "removal", "withdrawal"}
    for c in cases:
        with pytest.raises(so.SignedObjectError) as e:
            so.parse(c["raw"].encode())
        assert e.value.rule == "kind", c["why"]
    # the person's own key (ADR-024), the follow record (ADR-030, RT-6.54) and which approvals need a
    # signature (#1379), whose foreign requests the agents answer (ADR-045, #1495), a home owner's organisation
    # pattern (ADR-026, #807), whose crown's tasks a home accepts (ADR-025's amendment, #1383): nothing that invites
    assert set(so.KINDS) == {"owner-key", "key-added", "key-removed", "follow", "chat-approvals", "foreign-requests",
                             "pattern", "mandate"}


def test_a_raw_number_is_not_read_as_a_boolean() -> None:
    with pytest.raises(so.SignedObjectError):
        so.encode(_removal(iat=True))


class _Flipping(Mapping[str, Any]):
    """A mapping (not a dict) whose `signer` is one value on its first read and another after;
    every read of it, by key or by `items()`, goes through `__getitem__`."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data
        self.reads = 0

    def __getitem__(self, key: str) -> Any:
        if key == "signer":
            self.reads += 1
            return "hu:ann" if self.reads == 1 else "hu:eve"
        return self._data[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)


def test_encode_reads_the_mapping_once() -> None:
    # `signer` is a valid name on its first read and another after: the bytes must carry the
    # value that was checked (the first), never a second read (the console's encode, #1008).
    obj = _Flipping(_removal())
    out = so.encode(obj)
    assert b'"signer":"hu:ann"' in out
    assert b"hu:eve" not in out
    assert obj.reads == 1


def test_the_keys_are_checked_from_the_pairs_that_are_written() -> None:
    # a mapping whose key set changes between two reads: the first read has only strings, a
    # second would carry an int key; one read means the pairs checked are the pairs written
    class Keys(Mapping[Any, Any]):
        calls = 0

        def __getitem__(self, key: Any) -> Any:
            return 1

        def __iter__(self) -> Iterator[Any]:
            type(self).calls += 1
            return iter(["a"] if type(self).calls == 1 else [1])

        def __len__(self) -> int:
            return 1

    assert so.canonical(Keys()) == b'{"a":1}'
    assert Keys.calls == 1


def test_nothing_in_the_module_reads_a_clock_a_file_or_the_network() -> None:
    src = (Path(so.__file__)).read_text()
    for word in ("import time", "datetime", "open(", "os.environ", "socket", "httpx", "Path("):
        assert word not in src, word
