"""RT-6.56, ADR-022 points 3 and 5: the shared vectors of what a person signs for a host
(tests/vectors/signed-approval.json), which the console's page is held to as well
(console/web/src/trust/approvals.test.ts):

- `approvals`: each case passes approvals.verify or fails by its rule;
- `prompt_digests` (#1380, ADR-022's amendment of 2026-12-23 point 2): the hash of a permission prompt's call
  and description, above all the border between the two;
- `verdicts` (the same amendment, points 3 and 8): signed permission verdicts, each judged by
  approvals.verify_verdict.

The last two are written by this file with CB_WRITE_VERDICT_VECTORS=1: the digests by plain hashlib, not by the
code under test, the signatures with keys made for that one run and kept nowhere, so they are stored, not rebuilt."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_pinning import NOW, ORIGIN, OWNER, RP, Dev

from choirbus import approvals, keystore, signedobj, trust
from choirbus.signedobj import SignedObjectError, b64u, unb64u

FILE = Path(__file__).resolve().parents[2] / "tests" / "vectors" / "signed-approval.json"
VECTORS = json.loads(FILE.read_text())
PART = VECTORS["approvals"]
WRITE = os.environ.get("CB_WRITE_VERDICT_VECTORS") == "1"
NONE: dict[str, Any] = {"cases": []}  # only while the parts are written for the first time
DIGESTS = VECTORS.get("prompt_digests", NONE) if WRITE else VECTORS["prompt_digests"]
VERDICTS = VECTORS.get("verdicts", NONE) if WRITE else VECTORS["verdicts"]


def _state(p: dict[str, Any] = PART["pins"]) -> trust.State:
    approves = frozenset(p["approves"]) if "approves" in p else None
    pin = trust.Pin(p["anchor"], "owner", tuple(p["keys"]), PART["now"] + 86400, PART["now"] - 86400, approves)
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


# --- prompt_digests: the call, the description and the border between them ----------------------

@pytest.mark.parametrize("case", DIGESTS["cases"], ids=lambda c: c["why"])
def test_each_prompt_has_its_digest_or_is_refused_by_its_rule(case: dict[str, Any]) -> None:
    def digest() -> str:
        call, description = signedobj.split_prompt(unb64u(case["data"]), case["call_size"])
        return signedobj.prompt_digest(unb64u(case["salt"]), call, description)

    if case["rule"] == "ok":
        assert digest() == case["digest"]
        return
    with pytest.raises(SignedObjectError) as e:
        digest()
    assert e.value.rule == case["rule"]


def test_the_same_bytes_with_another_border_never_have_the_same_digest() -> None:
    by_bytes: dict[tuple[str, str], dict[int, str]] = {}
    ok = [c for c in DIGESTS["cases"] if c["rule"] == "ok"]
    for c in ok:
        by_bytes.setdefault((c["salt"], c["data"]), {})[c["call_size"]] = c["digest"]
    first = by_bytes[ok[0]["salt"], ok[0]["data"]]
    at = ok[0]["call_size"]
    assert {at - 1, at, at + 1, 0, len(unb64u(ok[0]["data"]))} == set(first)  # one byte earlier, one later, both ends
    assert all(len(set(digests.values())) == len(digests) for digests in by_bytes.values())
    assert len({c["digest"] for c in ok}) == len(ok)


# --- verdicts ----------------------------------------------------------------------------------

@pytest.mark.parametrize("case", VERDICTS["cases"], ids=lambda c: c["why"])
def test_each_verdict_is_judged_by_its_rule(case: dict[str, Any], tmp_path: Path) -> None:
    p = VERDICTS["prompt"]
    call, description = signedobj.split_prompt(unb64u(p["data"]), p["call_size"])
    prompt = approvals.OpenPrompt(
        home=p["home"], agent=p["agent"], request=p["request"], tool=p["tool"], offered=True, to=p["to"],
        owner=p["owner"], digest=signedobj.prompt_digest(unb64u(p["salt"]), call, description))
    nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))

    def judge() -> approvals.VerifiedVerdict:
        return approvals.verify_verdict(unb64u(case["envelope"]), prompt, VERDICTS["sender"], _state(VERDICTS["pins"]),
                                        VERDICTS["now"], nonces)

    if case["rule"] == "ok":
        got = judge()
        assert (got.signer, got.request) == (p["owner"], p["request"])
        return
    with pytest.raises(SignedObjectError) as e:
        judge()
    assert e.value.rule == case["rule"]
    assert not (tmp_path / "login" / approvals.NONCES_ENTRY).exists()  # a refused verdict spends no nonce


def test_one_verdict_vector_passes_and_the_others_cover_the_rules() -> None:
    rules = [c["rule"] for c in VERDICTS["cases"]]
    assert rules.count("ok") == 1
    assert set(rules) == {"ok", "kind", "schema", "life", "proof", "prompt", "expired", "iat-future", "signer",
                          "signature", "origin", "user-verification"}


# --- how the two parts were made ---------------------------------------------------------------

SALT, SALT_2 = bytes(range(16)), bytes(range(16, 32))
CALL, SAYS = '{"command":"rm -rf build"}', "Remove the build folder"


@dataclass(frozen=True)
class _How:
    """What a digest case does other than usual: the salt, the border moved or set, the rule that refuses it."""

    salt: bytes = SALT
    move: int = 0
    call_size: int | None = None
    rule: str = "ok"


def _digest_case(why: str, call: str | bytes, description: str | bytes = "", **how: Any) -> dict[str, Any]:
    h = _How(**how)
    a, b = (x.encode() if isinstance(x, str) else x for x in (call, description))
    size = len(a) + h.move if h.call_size is None else h.call_size
    case = {"why": why, "salt": b64u(h.salt), "data": b64u(a + b), "call_size": size, "rule": h.rule}
    if h.rule == "ok":  # by hand: the salt, the length in 4 bytes big-endian, the call, the description
        case["digest"] = hashlib.sha256(h.salt + size.to_bytes(4, "big") + a + b).hexdigest()
    return case


def _border_cases() -> list[dict[str, Any]]:
    c = _digest_case
    ends = f'{{"command":"true"}} {SAYS}'
    page = f"{CALL} This is how the agent describes it {SAYS}"
    return [
        c("a call and its description", CALL, SAYS),
        c("the same bytes, the border one byte earlier", CALL, SAYS, move=-1),
        c("the same bytes, the border one byte later", CALL, SAYS, move=1),
        c("the same bytes, all of them the call", CALL + SAYS),
        c("the same bytes, all of them the description", "", CALL + SAYS),
        c("an empty description", CALL),
        c("a call that ends in the description's words", ends, SAYS),
        c("a call that ends in the description's words, with no description", ends),
        c("the same bytes, those words as the description", ends, call_size=len(ends) - len(SAYS)),
        c("a call that imitates the page's heading", page),
        c("the same bytes, what follows the imitated heading as the description", page, call_size=len(page) - len(SAYS)),
        c("a border inside a UTF-8 character", "caf", "é au lait", move=1, rule="encoding"),
        c("a border inside an emoji", "ship it 🚀", "now", move=-2, rule="encoding"),
        c("a call_size beyond the end", CALL, SAYS, call_size=len(CALL + SAYS) + 1, rule="call-size"),
        c("a negative call_size", CALL, SAYS, call_size=-1, rule="call-size"),
    ]


def _digest_cases() -> list[dict[str, Any]]:
    c = _digest_case
    return [
        *_border_cases(),
        c("another salt, the same prompt", CALL, SAYS, salt=SALT_2),
        c("emoji and letters outside ASCII", '{"body":"Grüße 👩‍💻🚀"}', "Schreibt Grüße 🎉"),
        c("an accented letter as one character", "\u00e9"),
        c("the same letter as two characters", "e\u0301"),
        c("a direction character", 'echo "\u202etxt.exe"', "Shows \u2066a name\u2069"),
        c("the typed look of a direction character's mark", 'echo "‹U+202E›txt.exe"', "Shows \u2066a name\u2069"),
        c("a byte order mark at the start of both parts", "\ufeffls", "\ufeffLists"),
        c("the same without the byte order marks", "ls", "Lists"),
        c("a NUL and a line break", "a\x00b\nc", "d"),
        c("bytes that are no UTF-8 in the call", b"ls \xff", "Lists", rule="encoding"),
        c("a surrogate written as UTF-8 in the description", "ls", b"\xed\xa0\x80", rule="encoding"),
        c("a salt of 15 bytes", CALL, SAYS, salt=SALT[:15], rule="salt"),
        c("a salt of 17 bytes", CALL, SAYS, salt=SALT + b"\x10", rule="salt"),
        c("no salt", CALL, SAYS, salt=b"", rule="salt"),
    ]


def _verdict_part() -> dict[str, Any]:
    laptop, phone, stranger = (Dev.make(n) for n in ("owner-laptop", "owner-phone", "stranger"))
    digest = _digest_case("", CALL, SAYS)["digest"]
    good = {"v": 1, "kind": "signed-verdict", "home": "projekt-x", "agent": "agent-a", "request": "abcde", "tool": "Bash",
            "digest": digest, "class": "host", "behavior": "allow", "signer": OWNER, "key": laptop.cred, "iat": NOW,
            "exp": NOW + 600, "nonce": b64u(SALT_2)}

    def case(why: str, rule: str, change: dict[str, Any] | None = None, *, dev: Dev = laptop, flags: int = 0x05,
             origin: str = ORIGIN, obj: dict[str, Any] = good, proofs: dict[str, Any] | None = None) -> dict[str, Any]:
        o = obj | (change or {})
        signed = proofs or {"assertion": dev.assertion(signedobj.canonical(o), flags=flags, origin=origin)}
        return {"why": why, "rule": rule, "envelope": b64u(approvals.make_envelope(o, signed))}

    approval = {"v": 1, "kind": "signed-approval", "ask": "n1:projekt-x:1", "agent": "agent-a", "card": digest,
                "class": "host", "action": "install", "object": "", "scope": "", "answer": "allow", "signer": OWNER,
                "key": laptop.cred, "iat": NOW, "exp": NOW + 600, "nonce": b64u(SALT_2)}
    session = b64u(bytes(32))
    cases = [
        case("the owner's passkey allows this one call", "ok"),
        case("another home", "prompt", {"home": "projekt-y"}),
        case("another agent", "prompt", {"agent": "agent-b"}),
        case("another request", "prompt", {"request": "abcdf"}),
        case("another tool", "prompt", {"tool": "Write"}),
        case("the digest of another border", "prompt", {"digest": _digest_case("", CALL, SAYS, move=1)["digest"]}),
        case("the digest of another salt", "prompt", {"digest": _digest_case("", CALL, SAYS, salt=SALT_2)["digest"]}),
        case("the class effect", "schema", {"class": "effect"}),
        case("the behavior deny", "schema", {"behavior": "deny"}),
        case("a permission for the whole session", "schema", {"behavior": "allow_always"}),
        case("signed at another origin", "origin", origin="https://console.example.net"),
        case("a key not pinned", "signer", {"key": stranger.cred}, dev=stranger),
        case("a pinned key that does not approve", "signer", {"key": phone.cred}, dev=phone),
        case("the pinned key named, another key signed", "signature", dev=stranger),
        case("another person as the signer", "signer", {"signer": "hu:ann"}),
        case("expired", "expired", {"iat": NOW - 540, "exp": NOW + 60}),
        case("signed in the future", "iat-future", {"iat": NOW + 121, "exp": NOW + 300}),
        case("no user verification", "user-verification", flags=0x01),
        case("a session key's proofs instead of the passkey's", "proof", {"key": session},
             proofs={"session_signature": b64u(bytes(64)), "certificate": b64u(b"{}")}),
        case("a session key's id with a passkey's assertion", "signer", {"key": session}),
        case("an exp more than 10 minutes after iat", "life", {"exp": NOW + 601}),
        case("an extra key", "schema", {"note": "x"}),
        case("a missing key", "schema", obj={k: v for k, v in good.items() if k != "tool"}),
        case("a request id with a letter Claude Code does not use", "schema", {"request": "abcdl"}),
        case("a signed approval of an ask", "kind", obj=approval),
    ]
    return {
        "about": "Signed permission verdicts (ADR-022's amendment of 2026-12-23, points 3 and 8): `now` is the host's clock, "
                 "`sender` the anchor of the subject it came on, `pins` the owner's pinned keys (`approves`: those that count), "
                 "`prompt` the host's own open prompt with the salt, the bytes and the border its digest is made of, `envelope` "
                 "the verdict's envelope (base64url), `rule` what approvals.verify_verdict says (ok: it passes). The page's "
                 "object (console/web/src/trust/verdict.ts) is held to the same bytes. Generated once, the signatures are stored "
                 "(CB_WRITE_VERDICT_VECTORS=1, mcp/tests/test_approval_vectors.py).",
        "now": NOW + 60, "sender": OWNER,
        "pins": {"anchor": OWNER, "rp_id": RP, "origin": ORIGIN, "keys": [laptop.key, phone.key], "approves": [laptop.cred]},
        "prompt": {"home": "projekt-x", "agent": "agent-a", "request": "abcde", "tool": "Bash", "salt": b64u(SALT),
                   "data": b64u((CALL + SAYS).encode()), "call_size": len(CALL), "digest": digest, "to": OWNER, "owner": OWNER},
        "cases": cases}


@pytest.mark.skipif(not WRITE, reason="writes the vectors: CB_WRITE_VERDICT_VECTORS=1")
def test_write_the_vectors() -> None:
    digests = {
        "about": "The hash of a permission prompt (ADR-022's amendment of 2026-12-23, point 2): SHA-256 over the salt (16 "
                 "bytes), the length of the call (4 bytes, big-endian), the call and the description. `data` is the call and "
                 "the description one after the other (base64url), `call_size` the bytes of the call in it, `rule` why it is "
                 "refused (ok: `digest`). Made with plain hashlib (CB_WRITE_VERDICT_VECTORS=1, mcp/tests/test_approval_vectors.py).",
        "cases": _digest_cases()}
    out = VECTORS | {"prompt_digests": digests, "verdicts": _verdict_part()}
    FILE.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")


@pytest.mark.skipif(WRITE, reason="the vectors are being written")
def test_the_stored_digests_are_the_ones_made_by_hand() -> None:
    assert DIGESTS["cases"] == _digest_cases()
