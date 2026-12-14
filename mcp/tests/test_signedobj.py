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


@pytest.mark.parametrize("case", VECTORS["code_key"], ids=lambda c: c["normalised"])
def test_the_code_key_derivation_vector(case: dict[str, Any]) -> None:
    assert case["argon2id"] == {"iterations": so.ARGON2_ITERATIONS, "memory_kib": so.ARGON2_MEMORY_KIB,
                                "lanes": so.ARGON2_LANES, "length": 32}
    assert so.normalise_code(case["code"], so.CODE_LEN) == case["normalised"]
    seed, public = so.derive_code_key(case["code"], so.unb64u(case["salt"]))
    assert (so.b64u(seed), so.b64u(public)) == (case["seed"], case["public"])


def test_the_code_key_needs_the_whole_code_and_a_salt_of_its_length() -> None:
    salt = bytes(16)
    for bad in ("ABC", "A" * 25 + "1", "A" * 27, ""):
        with pytest.raises(so.SignedObjectError):
            so.derive_code_key(bad, salt)
    with pytest.raises(so.SignedObjectError):
        so.derive_code_key("A" * 26, bytes(15))
    assert so.derive_code_key("a" * 26, salt) == so.derive_code_key("AAAA-AAAA-AAAA-AAAA-AAAA-AAAA-AA", salt)
    assert so.derive_code_key("A" * 26, salt) != so.derive_code_key("A" * 26, bytes(range(16)))


@pytest.mark.parametrize("case", VECTORS["ed25519"], ids=lambda c: c["why"])
def test_code_key_signature_vectors(case: dict[str, Any]) -> None:
    args = (so.unb64u(case["public"]), so.unb64u(case["message"]), so.unb64u(case["signature"]))
    if case["accepted"]:
        so.verify_ed25519(*args)
    else:
        with pytest.raises(so.SignedObjectError):
            so.verify_ed25519(*args)


@pytest.mark.parametrize("case", VECTORS["mac"], ids=lambda c: c["why"])
def test_owner_key_mac_vectors(case: dict[str, Any]) -> None:
    args = (case["code"], so.unb64u(case["message"]), so.unb64u(case["mac"]))
    if case["accepted"]:
        so.verify_owner_key_mac(*args)
    else:
        with pytest.raises(so.SignedObjectError):
            so.verify_owner_key_mac(*args)


def test_the_owner_key_code_is_sixteen_characters() -> None:
    with pytest.raises(so.SignedObjectError):
        so.owner_key_mac("A" * 26, b"x")


def _withdrawal(**kw: Any) -> dict[str, Any]:
    obj = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "withdrawal")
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
    obj = _withdrawal(**kw)
    if rule is None:
        so.check_window(obj, NOW)
        return
    with pytest.raises(so.SignedObjectError) as e:
        so.check_window(obj, NOW)
    assert e.value.rule == rule


def test_a_late_removal_still_applies_by_its_signed_times() -> None:
    """ADR-024 points 4 and 8: a removal that reaches a host offline for longer than its life,
    or an acceptance that comes late, is not refused for being old; only the future is."""
    for kind in ("removal", "withdrawal", "key-removed", "acceptance"):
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
    # an invitation's keys on a withdrawal, and a withdrawal's on an invitation, are both refused
    inv = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "invitation")
    with pytest.raises(so.SignedObjectError):
        so.encode(dict(inv, kind="withdrawal"))
    with pytest.raises(so.SignedObjectError):
        so.encode(dict(_withdrawal(), kind="invitation"))


def test_a_class_outside_adr_021_and_an_eight_key_pin_list_shape_are_refused() -> None:
    inv = next(json.loads(c["bytes"]) for c in VECTORS["objects"] if c["kind"] == "invitation")
    for bad in (dict(inv, classes=["root"]), dict(inv, classes=[]), dict(inv, classes=["host", "host"]),
                dict(inv, agents=["a"] * 2), dict(inv, until="soon"), dict(inv, **{"class": "effect"})):
        with pytest.raises(so.SignedObjectError):
            so.encode(bad)


def test_a_raw_number_is_not_read_as_a_boolean() -> None:
    with pytest.raises(so.SignedObjectError):
        so.encode(_withdrawal(iat=True))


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
    obj = _Flipping(_withdrawal())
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
