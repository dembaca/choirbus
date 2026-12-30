"""RT-6.13, ADR-022's amendment of 2026-12-23 (#1380): the contract between the host, the bridge, the console and its
page about one permission prompt, as the shared vectors of tests/vectors/permission-prompt.json. The host's
wiring is held to it in test_permission_console.py. The small strict reader here is a test's own, and so are its twins in
services/bridge/internal/permission/contract_test.go and console/web/src/trust/promptVectors.test.ts: the three
prove that the languages read the same bytes alike. Whoever builds a side holds its product code to the same file.

What product code there is judges here too: the strict JSON reader, the digest and its border (`signedobj`), the
check of a signed verdict (`approvals.verify_verdict`), and today's readers, which drop what is new."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from types import MappingProxyType
from typing import Any

import prompt_route_vectors
import pytest

from choirbus import approvals, keystore, natsbus, signedobj, trust
from choirbus.signedobj import SignedObjectError, unb64u

ROOT = Path(__file__).resolve().parents[2]
FILE = ROOT / "tests" / "vectors" / "permission-prompt.json"
WRITE = os.environ.get("CB_WRITE_PROMPT_VECTORS") == "1"
if WRITE:
    FILE.write_text(json.dumps(prompt_route_vectors.build(), indent=1, ensure_ascii=False) + "\n")
VECTORS = json.loads(FILE.read_text())
Obj = dict[str, Any]

TOOL, REQUEST = re.compile(r"[A-Za-z0-9_.:-]{1,128}"), re.compile(r"[a-km-z]{5}")
ALLOW, ENDS = ("plain", "signed", "terminal"), ("allowed", "denied", "lapsed", "terminal")
HEX64 = re.compile(r"[0-9a-f]{64}")
LIFE = 1800


class Bad(Exception):
    def __init__(self, rule: str) -> None:
        super().__init__(rule)
        self.rule = rule


def need(ok: object, rule: str) -> None:
    if not ok:
        raise Bad(rule)


def raw_of(case: Obj) -> bytes:
    return bytes.fromhex(case["body_hex"]) if "body_hex" in case else case["body"].encode()


def rule_of(read: Callable[[], object]) -> str:
    try:
        read()
    except (Bad, SignedObjectError) as e:
        return e.rule
    return "ok"


def ids(case: Obj) -> str:
    return str(case.get("why") or case.get("when"))


# --- the reader ----------------------------------------------------------------------------------

def read_object(raw: bytes, bound: int) -> Obj:
    need(len(raw) <= bound, "body-size")
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Bad("utf8") from None
    obj = signedobj.loads(raw, bound)
    need(isinstance(obj, dict), "object")
    return dict(obj)


def keys(obj: Obj, required: str, optional: str = "") -> None:
    must = set(required.split())
    need(must <= set(obj) <= must | set(optional.split()), "keys")


def text(v: object, pattern: re.Pattern[str]) -> bool:
    return isinstance(v, str) and pattern.fullmatch(v) is not None


def number(v: object) -> int:
    if type(v) is not int or v < 0:
        raise Bad("number")
    return v


def data_of(v: object, rule: str) -> bytes:
    try:
        return unb64u(v)  # type: ignore[arg-type]
    except SignedObjectError:
        raise Bad(rule) from None


def salt_of(v: object) -> bytes:
    salt = data_of(v, "salt")
    need(len(salt) == signedobj.PROMPT_SALT_BYTES, "salt")
    return salt


def text_fault(obj: Obj) -> str | None:
    """Why the bridge takes a prompt with the new keys as `terminal` and drops its text, None for no reason."""
    given = [obj[k] for k in ("call", "description") if k in obj]
    if not given:
        return "offer" if obj["allow"] == "signed" else None
    if len(given) == 1:
        return "pair"
    empty = ("", "{}") if obj["allow"] == "signed" else ("",)
    return size_fault(given) or ("empty-call" if given[0] in empty else None)


def size_fault(given: list[Any]) -> str | None:
    if not all(isinstance(t, str) for t in given):
        return "type"
    try:
        size = sum(len(t.encode()) for t in given)
    except UnicodeEncodeError:
        return "encoding"
    return "text-size" if size > signedobj.PROMPT_MAX_BYTES else None


def read_prompt(raw: bytes) -> tuple[Obj, str | None]:
    """(what the bridge goes on with, why it dropped something)."""
    obj = read_object(raw, 64 * 1024)
    need(obj.get("op") == "prompt", "op")
    new = "tool salt allow" if {"tool", "salt", "allow", "call", "description"} & set(obj) else ""
    keys(obj, f"op channel id to name text {new}", "call description" if new else "")
    need(text(obj["channel"], natsbus.CHANNEL_RE), "channel")
    need(text(obj["id"], REQUEST), "id")
    need(text(obj["to"], natsbus.OWNER_RE), "to")
    need(isinstance(obj["name"], str) and obj["name"], "name")
    need(isinstance(obj["text"], str) and obj["text"].strip(), "text")
    if not new:
        return dict.fromkeys(("allow", "tool", "call", "description")), None
    salt_of(obj["salt"])
    need(obj["allow"] in ALLOW, "allow")
    fault = text_fault(obj)
    tool = obj["tool"] if text(obj["tool"], TOOL) else None
    got = {k: None if fault else obj.get(k) for k in ("call", "description")}
    dropped = fault or ("tool" if tool is None else None)
    return got | {"tool": tool, "allow": "terminal" if dropped else obj["allow"]}, dropped


def read_note(raw: bytes) -> tuple[bool, str | None]:
    obj = read_object(raw, 64 * 1024)
    keys(obj, "op channel id text", "close outcome")
    need(obj["op"] == "note", "op")
    need(text(obj["channel"], natsbus.CHANNEL_RE), "channel")
    need(text(obj["id"], REQUEST), "id")
    need(isinstance(obj["text"], str) and obj["text"].strip(), "text")
    close = obj.get("close", False)
    need(isinstance(close, bool), "close")
    if "outcome" in obj:
        need(obj["outcome"] in (*ENDS, "refused"), "outcome")
        need(close is (obj["outcome"] != "refused"), "outcome-close")
    return close, obj.get("outcome")


def read_subject(subject: str) -> tuple[str, str, str, int]:
    """(the owner's anchor, agent, request id, part)."""
    m = re.fullmatch(r"prompt\.([^.]+)\.([^.~]+)~([a-km-z]{5})~([12])", subject)
    if m is None:
        raise Bad("subject")
    need(natsbus.owner_of_token(m[1]) and natsbus.agent_ok(m[2]), "subject")
    return natsbus.owner_of_token(m[1]), m[2], m[3], int(m[4])


def read_text(obj: Obj, part: int) -> None:
    keys(obj, "v kind parts salt allow asked size call_size data iat exp", "tool last")
    salt_of(obj["salt"])
    need("tool" not in obj or text(obj["tool"], TOOL), "tool")
    need(obj["allow"] in ALLOW, "allow")
    for k in ("parts", "asked", "size", "call_size", "iat", "exp"):
        number(obj[k])
    size = obj["size"]
    need(size <= signedobj.PROMPT_MAX_BYTES, "text-size")
    need(obj["call_size"] <= size, "call-size")
    need(obj["call_size"] or not size, "empty-call")
    need(obj["parts"] == (1 if size <= 2048 else 2), "parts")
    need(part <= obj["parts"], "part")
    need(len(data_of(obj["data"], "data")) == (min(size, 2048) if part == 1 else size - 2048), "data-size")
    need(obj["allow"] == "terminal" or "tool" in obj, "offer")
    need(obj["allow"] != "signed" or size, "offer")
    need(obj.get("last", "refused") == "refused", "last")


def read_message(subject: str, raw: bytes) -> tuple[int, Obj]:
    part = read_subject(subject)[3]
    obj = read_object(raw, 4096)
    need(obj.get("v") == 1 and type(obj.get("v")) is int, "version")
    need(obj.get("kind") in ("text", "closed"), "kind")
    if obj["kind"] == "text":
        read_text(obj, part)
    else:
        keys(obj, "v kind closed iat exp", "outcome")
        need(obj.get("outcome", "allowed") in ENDS, "outcome")
        for k in ("closed", "iat", "exp"):
            number(obj[k])
    need(obj["iat"] < obj["exp"] <= obj["iat"] + LIFE, "times")
    return part, obj


def read_doubt(subject: str, raw: bytes) -> Obj:
    m = re.fullmatch(r"prompt\.([^.]+)\.([^.~]+)~([a-km-z]{5})~doubt", subject)
    need(m is not None and natsbus.owner_of_token(m[1]) and natsbus.agent_ok(m[2]), "subject")
    obj = read_object(raw, 4096)
    need(obj.get("v") == 1 and type(obj.get("v")) is int, "version")
    need(obj.get("kind") == "doubt", "kind")
    keys(obj, "v kind asked iat exp")
    for k in ("asked", "iat", "exp"):
        number(obj[k])
    need(obj["iat"] < obj["exp"] <= obj["iat"] + LIFE, "times")
    return obj


SAME = ("parts", "salt", "tool", "allow", "asked", "size", "call_size")


def newest(messages: list[Obj], now: int) -> dict[int, Obj]:
    """The newest message of each part that counts, in the stream's order."""
    held: dict[int, Obj] = {}
    for m in messages:
        try:
            part, obj = read_message(m["subject"], raw_of(m))
        except (Bad, SignedObjectError):
            continue
        if obj["exp"] > now and now - m["stored"] <= LIFE:
            held.pop(part, None)
            held[part] = obj
    return held


def join(messages: list[Obj], now: int) -> Obj:
    """What the messages of one prompt, in the stream's order, are together."""
    out = {"state": "none", "signable": False, "call": None, "description": None, "last": None, "outcome": None}
    held = newest(messages, now)
    ends = [o for o in held.values() if o["kind"] == "closed"]
    if ends:
        return out | {"state": "closed", "outcome": ends[-1].get("outcome")}
    if not held:
        return out
    return out | join_texts([held[n] for n in sorted(held)])


def agree(parts: list[Obj]) -> bool:
    """Whether these are all parts of one prompt."""
    return len(parts) == parts[0]["parts"] and len({tuple(p.get(k) for k in SAME) for p in parts}) == 1


def join_texts(parts: list[Obj]) -> Obj:
    first = parts[0]
    if not agree(parts):
        return {"state": "cut"}
    if not first["size"]:
        return {"state": "withheld"}
    try:
        call, description = signedobj.split_prompt(b"".join(unb64u(p["data"]) for p in parts), first["call_size"])
    except SignedObjectError:
        return {"state": "cut"}
    last = next((p["last"] for p in parts if "last" in p), None)
    return {"state": "whole", "signable": first["allow"] == "signed" and call != "{}", "call": call,
            "description": description, "last": last}


def read_verdict(raw: bytes) -> Obj:
    obj = read_object(raw, 8192)
    keys(obj, "v kind agent request behavior", "proof prompt_ref")
    need(obj["v"] == 1 and type(obj["v"]) is int, "version")
    need(obj["kind"] == "verdict", "kind")
    need(isinstance(obj["agent"], str) and natsbus.agent_ok(obj["agent"]), "agent")
    need(text(obj["request"], REQUEST), "request")
    need(obj["behavior"] in ("allow", "deny"), "behavior")
    allow = obj["behavior"] == "allow"
    need(("proof" in obj) is allow, "proof")
    need(not allow or data_of(obj["proof"], "proof"), "proof")
    need("prompt_ref" not in obj or (not allow and text(obj["prompt_ref"], HEX64)), "prompt-ref")
    return obj


def ref_of(salt: bytes) -> str:
    return hashlib.sha256(VECTORS["prompt_refs"]["prefix"].encode("ascii") + salt).hexdigest()


# --- C1 ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["requests"]["prompts"], ids=ids)
def test_a_prompts_request_is_taken_as_the_file_says(case: Obj) -> None:
    raw = raw_of(case)
    assert rule_of(lambda: read_prompt(raw)) == case["rule"]
    if case["rule"] != "ok":
        return
    taken, dropped = read_prompt(raw)
    assert (taken, dropped) == (case["taken"], case.get("dropped"))
    assert ("digest" in case) is (taken["call"] is not None)
    if "digest" in case:
        salt = unb64u(json.loads(raw)["salt"])
        assert signedobj.prompt_digest(salt, taken["call"], taken["description"]) == case["digest"]


@pytest.mark.parametrize("case", VECTORS["requests"]["notes"], ids=ids)
def test_a_note_is_taken_as_the_file_says(case: Obj) -> None:
    assert rule_of(lambda: read_note(raw_of(case))) == case["rule"]
    if case["rule"] == "ok":
        assert read_note(raw_of(case)) == (case["close"], case["outcome"])


# --- C2 ------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["messages"]["cases"], ids=ids)
def test_a_message_to_the_console_is_judged_by_its_rule(case: Obj) -> None:
    assert rule_of(lambda: read_message(case["subject"], raw_of(case))) == case["rule"]


@pytest.mark.parametrize("case", VECTORS["doubts"]["cases"], ids=ids)
def test_a_doubt_message_is_judged_by_its_rule(case: Obj) -> None:
    assert rule_of(lambda: read_doubt(case["subject"], raw_of(case))) == case["rule"]


@pytest.mark.parametrize("case", VECTORS["joined"]["cases"], ids=ids)
def test_the_messages_of_a_prompt_are_put_together_as_the_file_says(case: Obj) -> None:
    got = join(case["messages"], VECTORS["joined"]["now"])
    assert got == {k: case[k] for k in got}
    if got["call"] is not None:
        salt = unb64u(json.loads(case["messages"][0]["body"])["salt"])
        assert signedobj.prompt_digest(salt, got["call"], got["description"]) == case["digest"]


def test_the_largest_message_fits_the_streams_limit_with_room() -> None:
    largest = max(len(raw_of(c)) for c in VECTORS["messages"]["cases"] if c["rule"] == "ok")
    assert 3000 < largest < 3100  # the design says about 3,060


# --- C3 and a deny's prompt_ref --------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["verdicts"]["cases"], ids=ids)
def test_a_verdict_is_judged_by_its_rule_and_no_reader_of_today_takes_it(case: Obj) -> None:
    raw = raw_of(case)
    assert rule_of(lambda: read_verdict(raw)) == case["rule"]
    if case["rule"] == "ok":
        assert read_verdict(raw)["behavior"] == case["behavior"]
    with pytest.raises(natsbus.MessageError):  # a host without this design drops it, whatever it says
        natsbus.decode_console_answer(raw)


def test_an_allow_without_a_well_formed_proof_is_never_a_verdict() -> None:
    faults = [json.loads(c["body"]) for c in VECTORS["verdicts"]["cases"] if c["rule"] == "proof"]
    assert sum(o["behavior"] == "allow" for o in faults) >= 5
    for c in VECTORS["verdicts"]["cases"]:
        if c["rule"] == "ok" and c["behavior"] == "allow":
            assert unb64u(json.loads(c["body"])["proof"])


def test_the_name_of_a_prompt_is_the_hash_of_its_salt_and_no_prompts_digest() -> None:
    part = VECTORS["prompt_refs"]
    prefix = part["prefix"].encode("ascii")
    for c in part["cases"]:
        assert ref_of(unb64u(c["salt"])) == c["ref"]
    assert len(prefix) >= 20  # read as a prompt, the prefix's bytes 17 to 20 are a call of more than 4096 bytes
    assert int.from_bytes(prefix[16:20], "big") > signedobj.PROMPT_MAX_BYTES


@pytest.mark.parametrize("case", VECTORS["prompt_refs"]["denies"]["cases"], ids=ids)
def test_a_deny_counts_for_the_prompt_it_names_or_when_it_names_none(case: Obj) -> None:
    """From the owner alone, for this agent's open prompt, whatever `allow` offers."""
    mine = VECTORS["prompt_refs"]["denies"]
    own = ref_of(unb64u(mine["salt"]))

    def effect() -> str:
        try:
            got = read_verdict(raw_of(case))
        except Bad:
            return "dropped"
        assert got["behavior"] == "deny"
        same = (case["sender"], got["agent"], got["request"], got.get("prompt_ref", own))
        return "denied" if same == (mine["owner"], mine["agent"], mine["id"], own) else "ignored"

    assert effect() == case["effect"]


# --- one prompt all the way ------------------------------------------------------------------------

CHAINS = VECTORS["chains"]


def _judge(body: str, sender: str, request: str, tmp_path: Path) -> approvals.VerifiedVerdict:
    """The host's own check: its prompt from the request it sent, the proof from the verdict it got."""
    pins = CHAINS["pins"]
    pin = trust.Pin(pins["anchor"], "ann", tuple(pins["keys"]), CHAINS["now"] + 86400, CHAINS["now"] - 86400,
                    frozenset(pins["approves"]))
    state = trust.State(True, (pin,), pins["rp_id"], pins["origin"], MappingProxyType({}))
    asked, got = json.loads(request), read_verdict(body.encode())
    prompt = approvals.OpenPrompt(
        home=asked["channel"], agent=got["agent"], request=asked["id"], tool=asked["tool"], offered=asked["allow"] == "signed",
        to=asked["to"], owner=CHAINS["owner"],
        digest=signedobj.prompt_digest(unb64u(asked["salt"]), asked["call"], asked["description"]))
    nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
    return approvals.verify_verdict(unb64u(got["proof"]), prompt, sender, state, CHAINS["now"], nonces)


@pytest.mark.parametrize("chain", CHAINS["cases"], ids=ids)
def test_a_prompt_goes_all_the_way_and_the_host_takes_its_verdict(chain: Obj, tmp_path: Path) -> None:
    taken, dropped = read_prompt(chain["request"]["body"].encode())
    shown, row = join(chain["messages"], CHAINS["now"]), chain["row"]
    assert dropped is None and shown["signable"] and row["answerable"]
    for k in ("call", "description"):
        assert taken[k] == shown[k] == row[k]
    assert (taken["tool"], taken["allow"]) == (row["tool"], row["allow"])
    assert signedobj.prompt_digest(unb64u(row["salt"]), row["call"], row["description"]) == chain["digest"]

    post, verdict = json.loads(chain["post"]), json.loads(chain["verdict"]["body"])
    assert verdict == {"v": 1, "kind": "verdict"} | post
    envelope = approvals.parse_envelope(unb64u(post["proof"]), "signed-verdict")
    assert (envelope.raw.decode(), envelope.obj["digest"]) == (chain["signed"], chain["digest"])
    token = chain["verdict"]["subject"].split(".")[-1]
    got = _judge(chain["verdict"]["body"], natsbus.owner_of_token(token), chain["request"]["body"], tmp_path)
    assert (got.signer, got.request) == (CHAINS["owner"], row["id"])

    assert read_note(chain["note"].encode()) == (True, "allowed")
    after = join([*chain["messages"], *chain["closed"]], CHAINS["now"])
    assert (after["state"], after["outcome"], after["call"]) == ("closed", "allowed", None)
    assert [m["subject"] for m in chain["closed"]] == [m["subject"] for m in chain["messages"]]  # every part it wrote


@pytest.mark.parametrize("case", CHAINS["spoiled"], ids=ids)
def test_what_changed_on_the_way_is_refused_by_the_host(case: Obj, tmp_path: Path) -> None:
    with pytest.raises(SignedObjectError) as e:
        _judge(case["body"], case["sender"], CHAINS["cases"][0]["request"]["body"], tmp_path)
    assert e.value.rule == case["rule"]


# --- the table of outcomes -------------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["outcomes"]["cases"], ids=ids)
def test_a_cases_note_is_one_the_bridge_takes_and_only_a_signature_allows(case: Obj) -> None:
    if case["note"] is not None:
        read_note(json.dumps({"op": "note", "channel": "projekt-x", "id": "abcde", "text": "x"} | case["note"]).encode())
    if case["claude"] == "allow":  # a yes in the DM counts where the host pins no key, as today
        assert case["nonce"] == "spent" or case["when"] == "A yes in the DM on a host that pins no key"
    if case["claude"] is not None:
        assert case["note"] == {"close": True, "outcome": {"allow": "allowed", "deny": "denied"}[case["claude"]]}
    if case["page"]["state"] != "closed":
        assert case["page"]["outcome"] is None


def test_the_outcomes_are_the_rows_of_the_designs_point_9() -> None:
    adr = (ROOT / "docs" / "arc42" / "09-architecture-decisions.md").read_text()
    table = adr.split("9. **Once, for this prompt only.**")[1].split("\n10. ")[0]
    rows = [line.split("|")[1].strip() for line in table.splitlines() if line.lstrip().startswith("|")][2:]
    assert [c["when"] for c in VECTORS["outcomes"]["cases"] if c["row"]] == rows


# --- the file itself -------------------------------------------------------------------------------

def test_the_vectors_cover_every_rule_and_are_what_their_maker_makes() -> None:
    def rules(cases: list[Obj], key: str = "rule") -> set[str]:
        return {c[key] for c in cases if key in c}

    head = {"ok", "utf8", "json", "object", "duplicate-key", "keys"}
    prompts = VECTORS["requests"]["prompts"]
    assert rules(prompts) == head | {"op", "channel", "id", "to", "name", "text", "salt", "allow"}
    assert rules(prompts, "dropped") == {"pair", "offer", "empty-call", "text-size", "type", "encoding", "tool"}
    assert rules(VECTORS["requests"]["notes"]) == {
        "ok", "keys", "close", "outcome", "outcome-close", "op", "channel", "id", "text", "duplicate-key"}
    assert rules(VECTORS["messages"]["cases"]) == head | {
        "subject", "body-size", "version", "number", "kind", "salt", "tool", "allow", "text-size", "call-size", "empty-call",
        "parts", "part", "data", "data-size", "offer", "last", "times", "outcome"}
    assert rules(VECTORS["doubts"]["cases"]) == head | {"subject", "version", "kind", "number", "times"}
    assert rules(VECTORS["joined"]["cases"], "state") == {"whole", "withheld", "cut", "closed", "none"}
    assert rules(VECTORS["verdicts"]["cases"]) == head | {
        "body-size", "version", "number", "kind", "agent", "request", "behavior", "proof", "prompt-ref"}
    assert VECTORS == json.loads(json.dumps(prompt_route_vectors.build()))
