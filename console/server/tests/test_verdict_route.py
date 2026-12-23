"""#1380: the part `route` of tests/vectors/permission-prompt.json against this server: each row of
`GET /v1/prompts`, and each POST through the real route with a real fleet and prompt book."""
from __future__ import annotations

import dataclasses
import json
import time
from typing import Any

import pytest

from choirbus.natsbus import PresenceCard, encode_presence

from console_server import answers, auth, verdicts
from console_server.fleet import Fleet
from console_server.nats_read import View
from console_server.prompts import PromptBook, rows
from test_answers import Feed, console, post  # noqa: F401 - a fixture
from test_verdicts import CONSUMER, PATH, VECTORS, Verdicts, ack

ROUTE = VECTORS["route"]
NOW = ROUTE["now"]
ROWS = {c["why"]: c for c in ROUTE["rows"]}
TOKEN, AGENT, RID = "ann~k", "agent-a", "abcde"
WHO = auth.Operator(operator=True, username="ann.k", display="Ann", groups=(), sub="s-1",
                    auth_time=time.time())


def deliver(book: PromptBook, case: dict[str, Any], seq: int = 0) -> int:
    """The case's record and messages, as this login's consumer delivers them."""
    if case.get("record") is not None:
        seq += 1
        assert book.on_delivery(f"prompt.{TOKEN}.{AGENT}", case["record"].encode(), ack(seq, NOW), CONSUMER)
    for m in case.get("messages", []):
        seq += 1
        book.on_delivery(m["subject"], m["body"].encode(), ack(seq, m["stored"]), CONSUMER)
    return seq


@pytest.mark.parametrize("case", ROUTE["rows"], ids=lambda c: c["why"])
def test_a_row_of_the_vectors(case: dict[str, Any]) -> None:
    agent, book = case["agent"], PromptBook()
    deliver(book, case)
    got = rows(book, token=TOKEN, now=NOW, owner_of=lambda a: TOKEN if agent["mine"] else "",
               home_of=lambda a: agent["home"], name_of=lambda a: agent["name"],
               offers=lambda a: agent["reachable"] and answers.release_verdicts(agent["release"] or ""))
    assert got == ([] if case["row"] is None else [case["row"]])


def fleet_for(agent: dict[str, Any]) -> Fleet:
    fleet = Fleet()
    feed = Feed(fleet)
    card = PresenceCard(release=f"v{agent['release']}" if agent["release"] else "")
    owner = "ann.k" if agent["mine"] else "bob"
    attest = {"v": 1, "agent": AGENT, "home": agent["home"], "owner": {"anchor": owner, "name": owner},
              "trusted": [], "cut": False, "iat": 1, "exp": NOW + 900}
    state = "online" if agent["reachable"] else "bye"
    feed(f"presence.{owner.replace('.', '~')}.{AGENT}", encode_presence(state, "", AGENT, card), NOW)
    feed(f"presence.attest.{AGENT}.v1", json.dumps(attest).encode(), NOW)
    return fleet


def session(given: dict[str, Any]) -> tuple[View, Verdicts, int]:
    """The login as the case describes it, and the prompt book's last sequence."""
    case = ROWS.get(given["row"]) or {}
    view = View("presence")
    view.fleet = fleet_for(case.get("agent") or ROUTE["rows"][0]["agent"])
    view.anchor = lambda: TOKEN                  # type: ignore[method-assign]
    view.reader = reader = Verdicts(view)
    reader.ok = given["publish"] != "unavailable"
    reader.refused = given["publish"] == "refused"
    # "none": a member's login whose record names no answer right; "ended": an operator's, over
    reader.member = given["right"] == "none"      # type: ignore[attr-defined]
    reader.answer_until = None if given["right"] == "held" else 0
    return view, reader, deliver(view.prompt_book, case)


def earlier(console: Any, given: dict[str, Any]) -> None:  # noqa: F811
    """This person's POSTs before, oldest first, as far as the limits keep them."""
    for e in sorted(given["earlier"], key=lambda e: -e["ago"]):
        req = verdicts.decode_request(e["body"].encode())
        bounds = console.verdict_bounds[req.behavior]
        slot = bounds.take(WHO.sub, req, time.monotonic() - e["ago"])
        assert slot is not None
        slot.set_result(answers.Result(e["status"], e["answer"]))
        if e["status"] == 503:
            bounds.forget(WHO.sub, req)


def then(view: View, reader: Verdicts, given: dict[str, Any], seq: int) -> None:
    """What the bridge writes once the verdict is out."""
    said = given["then"] or {}

    def write() -> None:
        if "closed" in said:
            body: dict[str, Any] = {"v": 1, "kind": "closed", "closed": NOW, "iat": NOW, "exp": NOW + 1800}
            if said["closed"] is not None:
                body["outcome"] = said["closed"]
        else:
            body = json.loads(ROWS[given["row"]]["messages"][0]["body"]) | said
        view.prompt_book.on_delivery(f"prompt.{TOKEN}.{AGENT}~{RID}~1", json.dumps(body).encode(),
                                     ack(seq + 1, NOW), CONSUMER)
        view.fire()

    if said:
        reader.on_send = write


@pytest.mark.parametrize("case", ROUTE["posts"], ids=lambda c: c["why"])
async def test_a_post_of_the_vectors(console, monkeypatch, case) -> None:  # noqa: F811
    given = ROUTE["default"] | case["given"]
    view, reader, seq = session(given)
    people = {"none": None, "operator": WHO, "outsider": dataclasses.replace(WHO, operator=False)}
    operator = people[given["session"]]
    monkeypatch.setattr(console, "_operator", lambda headers: operator)
    monkeypatch.setattr(console, "_member_view", lambda headers: False)
    monkeypatch.setattr(console, "_view", lambda token: view)
    monkeypatch.setattr(answers, "CONFIRM_WAIT_SEC", 0.05)
    earlier(console, given)
    then(view, reader, given, seq)
    status, doc = await post(console, case["body"].encode(), path=PATH, ctype=given["content_type"],
                             **({} if given["same_origin"] else {"origin": "https://evil.example"}))
    check_answer(case, status, doc)
    sent = [json.loads(body) for _home, body in reader.bodies]
    assert sent == ([json.loads(case["publishes"])] if case["publishes"] else [])


def check_answer(case: dict[str, Any], status: int, doc: dict[str, Any]) -> None:
    """The status, and the answer where the vectors give one; a 400 may say `why` beside it."""
    if len(case["body"].encode()) > verdicts.ALLOW_MAX:
        assert status == case["status"]      # the listener's own cap, ahead of the route: no state
        return
    assert status == case["status"]
    if case["answer"] is not None:
        doc.pop("why", None)
        assert doc == case["answer"]
