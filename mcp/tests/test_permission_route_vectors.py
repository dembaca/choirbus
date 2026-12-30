"""RT-6.43 step 15, ADR-015's amendment of 2026-12-23 (#1380): the console's route for a permission prompt's answer, as the
part `route` of tests/vectors/permission-prompt.json. Not built: the small server here is a test's own, written from the
table in the ADR, and proves that the table and the vectors say one thing. The console's server is held to the same
file when it is built."""
from __future__ import annotations

import json
import unicodedata
from typing import Any

import pytest
import test_permission_prompt_vectors as contract
from test_permission_prompt_vectors import HEX64, REQUEST, Bad, Obj, data_of, ids, need, text

from choirbus import natsbus
from choirbus.signedobj import SignedObjectError, unb64u

ROUTE = contract.VECTORS["route"]
ROWS = {c["why"]: c for c in ROUTE["rows"]}
STATUS = {"cross_site": 403, "not_operator": 403, "media_type": 415, "proof": 409, "unknown": 404, "not_offered": 409,
          "agent_gone": 409, "agent_release": 409, "login_stale": 403, "no_right": 403, "rate": 429, "unavailable": 503}
TODAY = ("agent", "name", "home", "id", "text", "cut", "asked", "state", "closed", "where")


# --- the rows ------------------------------------------------------------------------------------

def visible(line: str) -> str:
    return "".join(f"‹U+{ord(c):04X}›" if unicodedata.category(c) == "Cf" else c for c in line)


def listed(case: Obj) -> Obj:
    return {} if case["record"] is None else json.loads(case["record"])["prompts"][0]


def told(case: Obj) -> Obj:
    """`tool` and `allow` of an open prompt: what its messages say alike."""
    held = [json.loads(m["body"]) for m in case["messages"]]
    alike = {k: {m.get(k) for m in held} for k in ("tool", "allow", "salt")}
    return {k: next(iter(v)) if len(v) == 1 else None for k, v in alike.items()}


def new_enough(release: str | None) -> bool:
    return release is not None and tuple(map(int, release.split("."))) >= (0, 132, 0)


def row_of(case: Obj) -> Obj | None:
    agent, rec = case["agent"], listed(case)
    joined = contract.join(case["messages"], ROUTE["now"])
    ended, alone = joined["state"] == "closed", joined["state"] == "none"
    nowhere = alone and not rec
    if nowhere or not agent["mine"]:
        return None
    says = told(case) if not ended else dict.fromkeys(("tool", "allow", "salt"))
    first = json.loads(case["messages"][0]["body"]) if case["messages"] else {}
    closed = first["closed"] if ended else rec.get("closed", 0)
    return {
        "agent": "agent-a", "name": agent["name"], "home": agent["home"], "id": "abcde", "text": visible(rec.get("text", "")),
        "cut": rec.get("cut", False), "asked": rec.get("asked", first.get("asked", closed)),
        "state": "closed" if ended else rec["state"] if alone else "open", "closed": closed,
        "where": "answer in the DM or the terminal; it may already be answered there", "tool": says["tool"], "allow": says["allow"],
        "salt": says["salt"] if joined["state"] == "whole" else None, "call": joined["call"], "description": joined["description"],
        "answerable": joined["signable"] and agent["reachable"] and new_enough(agent["release"]),
        "doubt": False, "last": joined["last"], "outcome": joined["outcome"]}


@pytest.mark.parametrize("case", ROUTE["rows"], ids=ids)
def test_a_row_is_what_the_record_and_the_messages_say(case: Obj) -> None:
    assert row_of(case) == case["row"]
    if case["row"] is not None:
        assert set(TODAY) < set(case["row"])


# --- the POST ------------------------------------------------------------------------------------

class Refusal(Exception):
    def __init__(self, status: int, state: str | None) -> None:
        super().__init__(state)
        self.status, self.state = status, state


def stop(when: object, state: str) -> None:
    if when:
        raise Refusal(STATUS[state], state)


def bounded(raw: bytes, bound: int) -> None:
    if len(raw) > bound:
        raise Refusal(413, "body")


def read_yes(obj: Obj) -> None:
    contract.keys(obj, "agent request behavior proof")
    need(data_of(obj["proof"], "proof"), "proof")
    need(len(obj["proof"]) <= 7680, "proof")


def read_no(obj: Obj) -> None:
    contract.keys(obj, "agent request behavior prompt_ref")
    need(text(obj["prompt_ref"], HEX64), "prompt-ref")


def read_form(raw: bytes) -> Obj:
    obj = contract.read_object(raw, 8192)
    behavior = obj.get("behavior")
    need(behavior in ("allow", "deny"), "behavior")
    stop(("proof" in obj) != (behavior == "allow"), "proof")
    if behavior == "allow":
        read_yes(obj)
    else:
        bounded(raw, 512)
        read_no(obj)
    need(isinstance(obj["agent"], str) and natsbus.agent_ok(obj["agent"]), "agent")
    need(text(obj["request"], REQUEST), "request")
    return obj


def read_post(raw: bytes) -> Obj:
    bounded(raw, 8192)
    try:
        return read_form(raw)
    except (Bad, SignedObjectError):
        raise Refusal(400, "body") from None


def enter(given: Obj) -> None:
    stop(not given["same_origin"], "cross_site")
    if given["session"] == "none":
        raise Refusal(401, None)
    stop(given["session"] == "outsider", "not_operator")
    stop(given["content_type"].split(";")[0] != "application/json", "media_type")


def named(given: Obj, req: Obj) -> Obj:
    """The case whose open prompt the request names."""
    case: Obj = ROWS.get(given["row"]) or {}
    row = case.get("row") or {"state": None}
    if row["state"] != "open":
        raise Refusal(404, "unknown")
    salts = {json.loads(m["body"]).get("salt") for m in case["messages"]} - {None}   # whole or not
    names = {contract.ref_of(unb64u(s)) for s in salts}
    stop(names and "prompt_ref" in req and req["prompt_ref"] not in names, "unknown")
    return case


def offered(given: Obj, req: Obj) -> None:
    """Whether the prompt the request names can be answered here."""
    case = named(given, req)
    row = case["row"]
    stop(row["call"] in (None, "{}") or row["allow"] != "signed", "not_offered")
    stop(not case["agent"]["reachable"], "agent_gone")
    stop(not new_enough(case["agent"]["release"]), "agent_release")


def counted(given: Obj, req: Obj) -> None:
    """The two limits, each for one behavior; a try that reached nobody has taken its place too, as for an ask."""
    went = [(e["ago"], json.loads(e["body"])) for e in given["earlier"]]
    same = [(ago, e) for ago, e in went if e["behavior"] == req["behavior"]]
    stop(sum(ago <= 60 for ago, _ in same) >= 6, "rate")
    keys = ("proof",) if req["behavior"] == "allow" else ("agent", "request", "prompt_ref")
    stop(any(ago < 10 and all(e.get(k) == req.get(k) for k in keys) for ago, e in same), "rate")


def first_result(given: Obj, req: Obj) -> Obj | None:
    """The same answer within a minute; a try that reached nobody is none."""
    same = [e for e in given["earlier"] if e["ago"] <= 60 and json.loads(e["body"]) == req]
    return next((e for e in same if e["status"] != 503), None)


def answer(given: Obj, raw: bytes) -> tuple[int, Obj | None, Obj | None]:
    """(status, the answer, what is published)."""
    enter(given)
    req = read_post(raw)
    first = first_result(given, req)
    if first is not None:
        return first["status"], first["answer"], None
    offered(given, req)
    stop(given["right"] == "ended", "login_stale")
    stop(given["right"] == "none", "no_right")
    counted(given, req)
    stop(given["publish"] == "refused", "no_right")
    stop(given["publish"] == "unavailable", "unavailable")
    out = {"v": 1, "kind": "verdict"} | req
    then: Any = given["then"] or {}
    if "closed" in then:
        return 200, {"state": "confirmed", "outcome": then["closed"]}, out
    return (200, {"state": "refused"}, out) if then else (202, {"state": "sent"}, out)


@pytest.mark.parametrize("case", ROUTE["posts"], ids=ids)
def test_a_post_is_answered_as_the_table_says(case: Obj) -> None:
    try:
        status, got, out = answer(ROUTE["default"] | case["given"], case["body"].encode())
    except Refusal as e:
        # a login with no right in that home at all gets no way to a new one
        stale = e.state in ("login_stale", "no_right") and case["given"].get("right") != "none"
        login = {"login": "/login?fresh=1"} if stale else {}
        status, got, out = e.status, None if e.state is None else {"state": e.state} | login, None
    assert (status, got) == (case["status"], case["answer"])
    assert out == (case["publishes"] and json.loads(case["publishes"]))
    if out is not None:  # what goes out is a verdict the host reads
        assert contract.read_verdict(case["publishes"].encode()) == out


def test_the_posts_cover_every_state_and_no_unsigned_allow_goes_out() -> None:
    states = {(c["status"], (c["answer"] or {}).get("state")) for c in ROUTE["posts"]}
    assert states == {(s, k) for k, s in STATUS.items()} | {
        (401, None), (400, "body"), (413, "body"), (200, "confirmed"), (200, "refused"), (202, "sent")}
    for c in ROUTE["posts"]:
        if c["publishes"] is not None:
            sent = json.loads(c["publishes"])
            assert sent["behavior"] == "deny" or unb64u(sent["proof"])
