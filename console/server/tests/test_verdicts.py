"""#1380, RT-6.13 (ADR-015 "the console's route for a permission prompt's answer"): the bridge's
text messages read and put together as tests/vectors/permission-prompt.json says, the page's rows,
and `POST /v1/prompts/answer` with its checks, its bounds and its log."""
from __future__ import annotations

import json
import logging
import subprocess
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from choirbus import signedobj
from older_hosts import require_tag

from console_server import answers, verdicts
from console_server.nats_read import View
from console_server.prompts import PromptBook, Refused, decode_doubt, decode_text, rows
from test_answers import A, B, NOW, Reader, console, fleet_of, post, view_of  # noqa: F401 - a fixture

ROOT = Path(__file__).resolve().parents[3]
VECTORS = json.loads((ROOT / "tests" / "vectors" / "permission-prompt.json").read_text())
CONSUMER = "person-dion_u" + "a" * 55 + "_prompts"
PATH = "/v1/prompts/answer"
SALT = signedobj.b64u(bytes(range(16)))
REF = verdicts.prompt_ref(SALT)
PROOF = signedobj.b64u(b'{"v":1,"sig":"not judged here"}')
CALL, SAYS = '{"command":"rm -rf build"}', "Remove the build folder"
RID = "abcde"


def ack(seq: int, at: float = NOW) -> str:
    return f"$JS.ACK.PROMPTS.{CONSUMER}.1.{seq}.{seq}.{int(at * 1e9)}.0"


def texts(call: str = CALL, says: str = SAYS, **more: Any) -> list[dict[str, Any]]:
    """The bridge's message or two messages for one prompt."""
    data = (call + says).encode()
    head = {"v": 1, "kind": "text", "parts": 1 if len(data) <= 2048 else 2, "salt": SALT,
            "tool": "Bash", "allow": "signed", "asked": int(NOW) - 60, "size": len(data),
            "call_size": len(call.encode()), "iat": int(NOW), "exp": int(NOW) + 1800, **more}
    return [{**head, "data": signedobj.b64u(data[i:i + 2048])} for i in range(0, max(len(data), 1), 2048)]


def closed(outcome: str | None = "allowed") -> dict[str, Any]:
    out = {"v": 1, "kind": "closed", "closed": int(NOW), "iat": int(NOW), "exp": int(NOW) + 1800}
    return out if outcome is None else {**out, "outcome": outcome}


def record(*ids: str, state: str = "open") -> bytes:
    prompts = [{"id": i, "text": "Bash: rm‮", "asked": int(NOW) - 60, "state": state} for i in ids]
    return json.dumps({"v": 1, "prompts": prompts, "iat": int(NOW), "exp": int(NOW) + 1800}).encode()


class Bridge:
    """What the bridge publishes, as this login's prompts consumer delivers it."""

    def __init__(self, view: View, agent: str = A) -> None:
        self.view, self.agent, self.seq, self.at = view, agent, 0, NOW

    def put(self, subject: str, data: bytes) -> bool:
        self.seq += 1
        taken = self.view.prompt_book.on_delivery(subject, data, ack(self.seq, self.at), CONSUMER)
        self.view.fire()
        return taken

    def record(self, *ids: str, state: str = "open") -> None:
        assert self.put(f"prompt.dion.{self.agent}", record(*ids, state=state))

    def doubt(self, asked: int = int(NOW) - 60, rid: str = RID, **over: Any) -> None:
        message = {"v": 1, "kind": "doubt", "asked": asked, "iat": int(NOW), "exp": int(NOW) + 1800, **over}
        assert self.put(f"prompt.dion.{self.agent}~{rid}~doubt", json.dumps(message).encode())

    def text(self, *messages: dict[str, Any], rid: str = RID, first: int = 1) -> None:
        for part, message in enumerate(messages, first):
            assert self.put(f"prompt.dion.{self.agent}~{rid}~{part}", json.dumps(message).encode())


class Verdicts(Reader):
    """The reader's seam for verdicts: the bodies published."""

    def __init__(self, view: View) -> None:
        super().__init__(view)
        self.state, self.name, self.credential_exp = "reading", "dion", 0
        self.bodies: list[tuple[str, bytes]] = []

    async def send_answer(self, home: str, body: Callable[[], bytes], what: str) -> str:
        if self.refused:
            return "refused"
        if not self.ok:
            return "unavailable"
        self.bodies.append((home, body()))
        if self.on_send is not None:
            self.on_send()
        return "sent"


def setup(release: str = "v0.132.0", state: str = "online",
          anchor: str = "dion") -> tuple[View, Verdicts, Bridge]:
    fleet, _feed = fleet_of(release=release, state=state)
    view, _ = view_of(fleet, anchor)
    view.anchor = lambda: anchor                 # type: ignore[method-assign]
    view.reader = reader = Verdicts(view)
    return view, reader, Bridge(view)


def yes(**over: Any) -> dict[str, Any]:
    return {"agent": A, "request": RID, "behavior": "allow", "proof": PROOF, **over}


def no(**over: Any) -> dict[str, Any]:
    return {"agent": A, "request": RID, "behavior": "deny", "prompt_ref": REF, **over}


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(answers, "CONFIRM_WAIT_SEC", 0.05)


# --- the messages, as the shared vectors say ----------------------------------------------------

def raw_of(case: dict[str, Any]) -> bytes:
    return bytes.fromhex(case["body_hex"]) if "body_hex" in case else case["body"].encode()


@pytest.mark.parametrize("case", VECTORS["messages"]["cases"], ids=lambda c: c["why"])
def test_a_message_is_taken_or_refused_as_the_vectors_say(case: dict[str, Any]) -> None:
    if case["rule"] == "ok":
        assert decode_text(case["subject"], raw_of(case))[1] == json.loads(raw_of(case))
    else:
        with pytest.raises(Refused):
            decode_text(case["subject"], raw_of(case))


@pytest.mark.parametrize("case", VECTORS["joined"]["cases"], ids=lambda c: c["why"])
def test_the_messages_of_a_prompt_are_put_together_as_the_vectors_say(case: dict[str, Any]) -> None:
    book, now = PromptBook(), VECTORS["joined"]["now"]
    for seq, m in enumerate(case["messages"], 1):
        book.on_delivery(m["subject"], raw_of(m), ack(seq, m["stored"]), CONSUMER)
    got = book.joined("ann~k", "agent-a", RID, now)
    if got is None:
        assert case["state"] == "none"
        return
    assert (got.state, got.signable, got.call, got.description, got.last, got.outcome) == tuple(
        case[k] for k in ("state", "signable", "call", "description", "last", "outcome"))


@pytest.mark.parametrize("chain", VECTORS["chains"]["cases"], ids=lambda c: c["why"])
def test_a_chains_messages_row_post_and_verdict(chain: dict[str, Any]) -> None:
    book, now = PromptBook(), VECTORS["chains"]["now"]
    for seq, m in enumerate(chain["messages"], 1):
        assert book.on_delivery(m["subject"], m["body"].encode(), ack(seq, m["stored"]), CONSUMER)
    [row] = rows(book, token="ann~k", now=now, owner_of=lambda a: "ann~k",
                 home_of=lambda a: "projekt-x", name_of=lambda a: a, offers=lambda a: True)
    assert {k: row[k] for k in chain["row"]} == chain["row"]
    req = verdicts.decode_request(chain["post"].encode())
    assert verdicts.body(req).decode() == chain["verdict"]["body"]


def test_the_name_of_a_prompt_in_a_no() -> None:
    for case in VECTORS["prompt_refs"]["cases"]:
        assert verdicts.prompt_ref(case["salt"]) == case["ref"]


def test_the_book_of_texts_is_bounded_oldest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from console_server import prompts
    monkeypatch.setattr(prompts, "TEXTS_MAX", 2)
    view, _reader, bridge = setup()
    for rid in ("aaaaa", "bbbbb", "ccccc"):
        bridge.text(*texts(), rid=rid)
    assert view.prompt_book.texts_of("dion") == {(A, "bbbbb"), (A, "ccccc")}


def test_after_a_nats_restart_the_sequence_starts_again_and_the_newer_time_wins() -> None:
    """The stream is memory: its messages are ordered by (time, sequence)."""
    view, _reader, bridge = setup()
    bridge.seq, bridge.at = 40, NOW - 10
    bridge.record("aaaaa")
    bridge.text(*texts(), rid=RID)
    bridge.text(closed("denied"), rid="bbbbb", first=2)
    bridge.seq, bridge.at = 0, NOW                          # the restart
    bridge.record("aaaaa", state="answered")
    bridge.text(closed("allowed"), rid=RID)
    bridge.text(closed("allowed"), rid="bbbbb")
    got = {r["id"]: r for r in view.prompts()["prompts"]}
    assert (got[RID]["state"], got[RID]["answerable"], got[RID]["call"]) == ("closed", False, None)
    assert (got["aaaaa"]["state"], got["bbbbb"]["outcome"]) == ("answered", "allowed")
    bridge.seq, bridge.at = 60, NOW - 5                     # an older delivery, sequence or not
    assert not bridge.put(f"prompt.dion.{A}~{RID}~1", json.dumps(texts()[0]).encode())


async def test_a_refusal_after_a_nats_restart_is_heard(console, monkeypatch) -> None:  # noqa: F811
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.seq, bridge.at = 40, NOW - 10
    bridge.text(*texts())

    def restarted() -> None:
        bridge.seq, bridge.at = 0, NOW
        bridge.text(*texts(last="refused"))

    reader.on_send = restarted
    assert await post(console, yes(), path=PATH) == (200, {"state": "refused"})


async def test_the_rows_home_is_the_one_the_answer_goes_to(console, monkeypatch, quick) -> None:  # noqa: F811
    """The page signs the row's home."""
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    monkeypatch.setattr(view.fleet, "home_of", lambda agent: "elsewhere")
    bridge.text(*texts())
    [row] = view.prompts()["prompts"]
    assert (await post(console, yes(), path=PATH))[0] == 202
    assert [home for home, _ in reader.bodies] == [row["home"]] == [view.fleet.verdict_home(A, "dion")]
    assert row["home"] not in ("", "elsewhere")


# --- the rows ------------------------------------------------------------------------------------

ROW_KEYS = {"agent", "name", "home", "id", "text", "cut", "asked", "state", "closed", "where",
            "tool", "allow", "salt", "call", "description", "answerable", "last", "outcome", "doubt"}


def test_the_rows_are_the_union_of_record_and_texts_each_once() -> None:
    view, _reader, bridge = setup()
    bridge.record("aaaaa", "bbbbb", state="answered")   # aaaaa: the record's word alone
    bridge.text(*texts(), rid="bbbbb")                  # the text says open, whatever the record says
    bridge.text(*texts(), rid="ccccc")                  # one the record does not list
    got = {r["id"]: r for r in view.prompts()["prompts"]}
    assert set(got) == {"aaaaa", "bbbbb", "ccccc"} and all(set(r) == ROW_KEYS for r in got.values())
    a, b, c = got["aaaaa"], got["bbbbb"], got["ccccc"]
    assert (a["state"], a["allow"], a["call"], a["answerable"]) == ("answered", None, None, False)
    assert a["text"] == "Bash: rm‹U+202E›"
    assert (b["state"], b["call"], b["description"], b["salt"], b["answerable"]) == (
        "open", CALL, SAYS, SALT, True)
    assert (c["text"], c["cut"], c["asked"], c["state"]) == ("", False, int(NOW) - 60, "open")


# --- the doubt message (#1696) -------------------------------------------------------------------

@pytest.mark.parametrize("case", VECTORS["doubts"]["cases"], ids=lambda c: c["why"])
def test_a_doubt_message_is_taken_or_refused_as_the_vectors_say(case: dict[str, Any]) -> None:
    if case["rule"] == "ok":
        assert decode_doubt(case["subject"], raw_of(case))[1] == json.loads(raw_of(case))
        with pytest.raises(Refused):                    # the reader of a console without it: refused
            decode_text(case["subject"], raw_of(case))
    else:
        with pytest.raises(Refused):
            decode_doubt(case["subject"], raw_of(case))


def _doubts_of(view: View) -> dict[str, bool]:
    return {r["id"]: r["doubt"] for r in view.prompts()["prompts"]}


def test_a_doubt_marks_its_prompt_and_no_other_and_changes_nothing_else() -> None:
    view, _reader, bridge = setup()
    bridge.record("aaaaa", "bbbbb")
    bridge.text(*texts(), rid="bbbbb")
    bridge.text(*texts(), rid="ccccc")                  # one the record does not list
    before = {r["id"]: r for r in view.prompts()["prompts"]}
    assert not any(r["doubt"] for r in before.values())
    for rid in ("aaaaa", "bbbbb", "ddddd"):             # ddddd: a doubt alone is no row
        bridge.doubt(rid=rid)
    after = {r["id"]: r for r in view.prompts()["prompts"]}
    assert after == {rid: {**row, "doubt": rid != "ccccc"} for rid, row in before.items()}
    bridge.doubt(rid="ccccc")
    assert _doubts_of(view) == {"aaaaa": True, "bbbbb": True, "ccccc": True}


@pytest.mark.parametrize("doubt_first", [False, True], ids=["closed-then-doubt", "doubt-then-closed"])
@pytest.mark.parametrize("by", ["messages", "record", "record-answered-under-open-texts", "messages-under-open-record"])
def test_a_closed_prompt_wins_over_doubt_in_either_order(doubt_first: bool, by: str) -> None:
    view, _reader, bridge = setup()
    if by == "messages-under-open-record":
        bridge.record(RID)
    if by == "record-answered-under-open-texts":
        bridge.text(*texts())

    def end() -> None:
        if by.startswith("record"):
            bridge.record(RID, state="answered")
        else:
            bridge.text(closed("terminal"))

    steps = [bridge.doubt, end] if doubt_first else [end, bridge.doubt]
    for step in steps:
        step()
    assert _doubts_of(view) == {RID: False}


def test_the_same_id_asked_again_is_not_in_doubt() -> None:
    view, _reader, bridge = setup()
    bridge.doubt(asked=int(NOW) - 600)                  # of an earlier asking with this id
    bridge.text(*texts())
    assert _doubts_of(view) == {RID: False}
    bridge.record(RID)
    assert _doubts_of(view) == {RID: False}
    bridge.doubt()
    assert _doubts_of(view) == {RID: True}
    bridge.text(*texts(asked=int(NOW) - 5))             # asked again: the text shown is the new one
    assert _doubts_of(view) == {RID: False}


@pytest.mark.parametrize("over", [{"exp": int(NOW)}, {"iat": int(NOW) - 1801, "exp": int(NOW) - 1}],
                         ids=["bad-times", "expired"])
def test_a_broken_or_expired_doubt_leaves_record_and_texts_standing(over: dict[str, Any]) -> None:
    view, _reader, bridge = setup()
    bridge.record(RID)
    bridge.text(*texts())
    before = view.prompts()["prompts"]
    message = {"v": 1, "kind": "doubt", "asked": int(NOW) - 60, "iat": int(NOW), "exp": int(NOW) + 1800, **over}
    bridge.put(f"prompt.dion.{A}~{RID}~doubt", json.dumps(message).encode())
    assert not bridge.put(f"prompt.dion.{A}~{RID}~doubt", b"{")
    assert view.prompts()["prompts"] == before and before[0]["doubt"] is False


def test_a_broken_doubt_leaves_the_one_held() -> None:
    view, _reader, bridge = setup()
    bridge.text(*texts())
    bridge.doubt()
    assert not bridge.put(f"prompt.dion.{A}~{RID}~doubt", b"{")
    assert _doubts_of(view) == {RID: True}


def test_the_text_is_passed_on_unchanged() -> None:
    view, _reader, bridge = setup()
    bridge.text(*texts('{"command":"a‮\\u0007\t"}', "x‮\x07"))
    [row] = view.prompts()["prompts"]
    assert (row["call"], row["description"]) == ('{"command":"a‮\\u0007\t"}', "x‮\x07")


@pytest.mark.parametrize("case", [
    (texts("{" + '"a":"' + "x" * 2100 + '"}')[:1], {"state": "open", "call": None, "salt": None}),   # cut
    (texts("", "", allow="plain"), {"state": "open", "call": None, "allow": "plain"}),             # no text
    (texts(allow="plain"), {"state": "open", "call": CALL, "allow": "plain"}),
    (texts(allow="terminal"), {"state": "open", "call": CALL, "allow": "terminal"}),
    (texts("{}"), {"state": "open", "call": "{}", "allow": "signed"}),
    ([closed("lapsed")], {"state": "closed", "outcome": "lapsed", "closed": int(NOW), "call": None}),
    ([closed(None)], {"state": "closed", "outcome": None, "tool": None}),
], ids=["cut", "withheld", "plain", "terminal", "empty-call", "closed", "closed-without-outcome"])
async def test_a_row_without_a_button_and_its_refusal(console, monkeypatch, case) -> None:  # noqa: F811
    messages, want = case
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.record(RID)
    bridge.text(*messages)
    [row] = view.prompts()["prompts"]
    assert set(row) == ROW_KEYS and not row["answerable"]
    assert {k: row[k] for k in want} == want
    expect = (404, "unknown") if want["state"] == "closed" else (409, "not_offered")
    for body in (yes(), no()):
        status, doc = await post(console, body, path=PATH)
        assert (status, doc["state"]) == expect, body["behavior"]
    assert reader.bodies == []


@pytest.mark.parametrize("over, state", [
    ({"state": "bye"}, "agent_gone"), ({"release": "v0.131.0"}, "agent_release")])
async def test_an_agent_that_takes_no_verdict(console, monkeypatch, over, state) -> None:  # noqa: F811
    view, reader, bridge = setup(**over)
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    assert not view.prompts()["prompts"][0]["answerable"]
    status, doc = await post(console, yes(), path=PATH)
    assert (status, doc) == (409, {"state": state})
    assert reader.bodies == []


def test_only_the_attested_owner_sees_and_answers() -> None:
    """A trusted person (carol) answers no prompt, and another owner's agent shows nothing."""
    view, _reader, bridge = setup(anchor="carol")
    assert bridge.put(f"prompt.carol.{A}~{RID}~1", json.dumps(texts()[0]).encode())
    assert bridge.put(f"prompt.carol.{B}~{RID}~1", json.dumps(texts()[0]).encode())
    assert view.prompts()["prompts"] == []
    assert view.verdict_check(verdicts.Request(A, RID, "allow", PROOF)) == ("unknown", None)


# --- the route -----------------------------------------------------------------------------------

async def test_an_allow_without_a_signature_is_never_published(console, monkeypatch, quick) -> None:  # noqa: F811
    """The part's own rule: nothing without a proof reaches the bus as an allow."""
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    without = {"agent": A, "request": RID, "behavior": "allow"}
    for body in (without, {**without, "prompt_ref": REF}, {**without, "proof": None},
                 {**without, "proof": ""}, {**without, "Proof": PROOF}):
        status, _doc = await post(console, body, path=PATH)
        assert status in (400, 409), body
    assert reader.bodies == []
    with pytest.raises(verdicts.Proof):
        verdicts.body(verdicts.Request(A, RID, "allow", home="dev"))


BAD = [
    ("allow without proof", {"agent": A, "request": RID, "behavior": "allow"}, 409, "proof"),
    ("... before its other faults", {"agent": "a.b", "behavior": "allow"}, 409, "proof"),
    ("deny with a proof", no(proof=PROOF), 409, "proof"),
    ("deny with a proof and no prompt_ref", {"agent": A, "request": RID, "behavior": "deny",
                                            "proof": PROOF}, 409, "proof"),
    ("proof null", yes(proof=None), 400, "body"),
    ("deny with proof null: the key is there", no(proof=None), 409, "proof"),
    ("allow with prompt_ref", yes(prompt_ref=REF), 400, "body"),
    ("deny without prompt_ref", {"agent": A, "request": RID, "behavior": "deny"}, 400, "body"),
    ("proof with padding", yes(proof=PROOF + "=="), 400, "body"),
    ("proof too long", yes(proof="A" * 7684), 400, "body"),
    ("unknown key", yes(home="dev"), 400, "body"),
    ("agent", yes(agent="a.b"), 400, "body"),
    ("request", yes(request="abcdl"), 400, "body"),
    ("behavior", yes(behavior="Allow"), 400, "body"),
    ("prompt_ref in capitals", no(prompt_ref=REF.upper()), 400, "body"),
    ("key twice", b'{"agent":"a","agent":"a"}', 400, "body"),
    ("key twice, deeper", b'{"agent":{"a":1,"a":1},"behavior":"deny"}', 400, "body"),
    ("not JSON", b"nope", 400, "body"),
    ("a no over 512 bytes", no(agent="a" * 500), 413, "body"),
]


@pytest.mark.parametrize("case", BAD, ids=[c[0] for c in BAD])
async def test_a_bad_post(console, monkeypatch, case) -> None:  # noqa: F811
    _why, body, status, state = case
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    got, doc = await post(console, body, path=PATH)
    assert (got, doc["state"]) == (status, state) and reader.bodies == []


async def test_the_page_alone_may_post(console, monkeypatch) -> None:  # noqa: F811
    assert (await post(console, yes(), path=PATH, method="GET"))[0] == 405
    assert (await post(console, yes(), path=PATH, origin="https://evil.example"))[0] == 403
    assert (await post(console, yes(), path=PATH, ctype="text/plain"))[0] == 415
    assert (await post(console, yes(proof="A" * 8200), path=PATH))[0] == 413   # the listener's own cap


async def test_a_good_allow_goes_out_as_it_came(console, monkeypatch, quick, caplog) -> None:  # noqa: F811
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    caplog.set_level(logging.INFO, logger="console")
    long_proof = "A" * 7680
    assert await post(console, yes(proof=long_proof), path=PATH) == (202, {"state": "sent"})
    [(home, body)] = reader.bodies
    assert home == "dev" and json.loads(body) == {"v": 1, "kind": "verdict", **yes(proof=long_proof)}
    line = [r.getMessage() for r in caplog.records if "console verdict" in r.getMessage()]
    assert line == [f"console verdict: home dev agent {A} request {RID} allow by dion: sent"]
    for secret in (long_proof, SALT, "rm -rf", SAYS):
        assert secret not in caplog.text


@pytest.mark.parametrize("answer, outcome", [(yes(), "allowed"), (no(), "denied"), (no(), None)])
async def test_a_verdict_is_confirmed_once_the_prompt_closes(console, monkeypatch,  # noqa: F811
                                                             answer, outcome) -> None:
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    reader.on_send = lambda: bridge.text(closed(outcome))
    assert await post(console, answer, path=PATH) == (200, {"state": "confirmed", "outcome": outcome})


async def test_a_refused_signature_and_the_next_gesture(console, monkeypatch) -> None:  # noqa: F811
    """`refused` once a newer message says so; the same body again gets that result and publishes
    nothing; a new proof goes at once; a no never waits for a yes."""
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    reader.on_send = lambda: bridge.text(*texts(last="refused"))
    for _ in range(2):
        assert await post(console, yes(), path=PATH) == (200, {"state": "refused"})
    assert len(reader.bodies) == 1
    again = yes(proof=signedobj.b64u(b"another gesture"))
    assert await post(console, again, path=PATH) == (200, {"state": "refused"})
    monkeypatch.setattr(answers, "CONFIRM_WAIT_SEC", 0.05)
    reader.on_send = None
    assert await post(console, no(), path=PATH) == (202, {"state": "sent"})
    assert len(reader.bodies) == 3


async def test_the_bounds(console, monkeypatch, quick) -> None:  # noqa: F811
    """Six a minute for each behavior; a no once in ten seconds for a prompt; a repeat is
    answered before the prompt is looked at."""
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    ids = ["aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff", "ggggg"]
    for rid in ids:
        bridge.text(*texts(), rid=rid)
    got = [(await post(console, yes(request=rid), path=PATH))[0] for rid in ids]
    assert got == [202] * 6 + [429]
    assert (await post(console, no(request="aaaaa"), path=PATH))[0] == 202
    other = verdicts.prompt_ref(signedobj.b64u(bytes(16)))
    bridge.text(*texts(salt=signedobj.b64u(bytes(16))), rid="aaaaa")     # a new prompt, the same id
    assert (await post(console, no(request="aaaaa", prompt_ref=other), path=PATH))[0] == 202
    bridge.text(closed(), rid="aaaaa")
    assert await post(console, no(request="aaaaa"), path=PATH) == (202, {"state": "sent"})   # the repeat
    assert len(reader.bodies) == 8


async def test_an_old_no_and_a_prompt_that_is_not_there(console, monkeypatch) -> None:  # noqa: F811
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    for body in (no(prompt_ref="0" * 64), no(request="bbbbb"), yes(agent=B)):
        assert await post(console, body, path=PATH) == (404, {"state": "unknown"})
    assert reader.bodies == []
    assert 'choirbus_console_answers_refused_total{reason="unknown"} 3' in console.telemetry.render()


async def test_nothing_sent_and_no_right(console, monkeypatch) -> None:  # noqa: F811
    view, reader, bridge = setup()
    monkeypatch.setattr(console, "_view", lambda token: view)
    bridge.text(*texts())
    reader.ok = False
    assert await post(console, yes(), path=PATH) == (503, {"state": "unavailable"})
    reader.ok, reader.answer_until = True, 0
    status, doc = await post(console, yes(), path=PATH)
    assert (status, doc["state"]) == (403, "login_stale") and reader.bodies == []


# --- the console before this one ----------------------------------------------------------------

def test_the_0_131_0_consoles_reader_keeps_its_records_beside_text_messages() -> None:
    """Its prompts.py drops the `~` subjects and reads the records as before."""
    tag = "v0.131.0"
    shown = subprocess.run(["git", "show", f"{tag}:console/server/src/console_server/prompts.py"],
                           cwd=ROOT, capture_output=True, text=True)
    if shown.returncode:
        require_tag(tag)  # in CI a missing tag fails (#1897)
        pytest.skip(f"no {tag} tag in this checkout")
    old = types.ModuleType("prompts_0_131_0")
    exec(compile(shown.stdout, "v0.131.0:prompts.py", "exec"), old.__dict__)  # noqa: S102
    book = old.PromptBook()
    assert book.on_delivery("prompt.dion.agent1", record(RID), ack(1), CONSUMER)
    assert not book.on_delivery(f"prompt.dion.agent1~{RID}~1", json.dumps(texts()[0]).encode(),
                                ack(2), CONSUMER)
    assert not book.on_delivery("prompt.dion.agent1~bbbbb~1", json.dumps(closed()).encode(),
                                ack(3), CONSUMER)
    [row] = old.rows(book, token="dion", now=NOW, owner_of=lambda a: "dion", home_of=str, name_of=str)
    assert (row["id"], row["state"]) == (RID, "open")
