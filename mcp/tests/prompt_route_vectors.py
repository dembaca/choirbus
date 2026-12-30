"""The part `route` of tests/vectors/permission-prompt.json (#1380, ADR-015's amendment of 2026-12-23): what the console's
server tells its page about a permission prompt, and what it answers to the page's POST. `build` gives the whole file.

No test and no reader, as prompt_vectors.py; test_permission_route_vectors.py and
console/web/src/trust/promptVectors.test.ts read it."""
from __future__ import annotations

import json
from typing import Any

import prompt_vectors as pv
from prompt_vectors import AGENT, CALL, DENY, FILE_CALL, GONE, HOME, ID, SALT, SALT_2, SAYS, Obj, changed, dump, stored
from test_pinning import NOW

from choirbus.signedobj import b64u

TEXT = "🔒 **Permission for `Bash`?** · id `abcde`"
WHERE = "answer in the DM or the terminal; it may already be answered there"
POST_BYTES, NO_BYTES, PROOF_CHARS = 8192, 512, 7680
CHAIN = pv.build()["chains"]["cases"][0]
PROOF = json.loads(CHAIN["post"])["proof"]


# --- rows ----------------------------------------------------------------------------------------

AGENT_FACTS = {"name": "agent a", "home": HOME, "reachable": True, "release": "0.132.0", "mine": True}
EMPTY = {"agent": AGENT, "name": "agent a", "home": HOME, "id": ID, "text": TEXT, "cut": False, "asked": NOW, "state": "open",
         "closed": 0, "where": WHERE, "tool": None, "allow": None, "salt": None, "call": None, "description": None,
         "answerable": False, "doubt": False, "last": None, "outcome": None}
WHOLE = {"tool": "Bash", "allow": "signed", "salt": b64u(SALT), "call": CALL, "description": SAYS}
LONG = {"tool": "Bash", "allow": "signed", "salt": b64u(SALT), "call": pv.LONG, "description": pv.LONG_SAYS}
END = {"state": "closed", "closed": NOW + 60}
SIGNED = "whole and signed: the buttons"


def record(**more: Any) -> str:
    """The bridge's record of today with this one prompt."""
    prompt = {"id": ID, "text": TEXT, "asked": NOW, "state": "open"} | more
    return dump({"v": 1, "prompts": [prompt], "iat": NOW, "exp": NOW + 1800})


def _row(why: str, messages: list[Obj], row: Obj | None, **more: Any) -> Obj:
    """`rec`: the record's body, None: it does not list the prompt, left out: it lists it as open. `agent`: what differs."""
    return {"why": why, "agent": AGENT_FACTS | more.get("agent", {}), "record": more.get("rec", record()), "messages": messages,
            "row": None if row is None else EMPTY | row}


def _open_rows() -> list[Obj]:
    r, t = _row, pv.texts
    short, long = [stored(t()[0])], [stored(b, n + 1) for n, b in enumerate(t(pv.LONG, pv.LONG_SAYS))]
    other = [long[0], stored(changed(json.loads(long[1]["body"]), {"allow": "terminal"}), 2)]
    marks = '{"command":"echo \u202etxt"}'
    return [
        r(SIGNED, short, WHOLE | {"answerable": True}),
        r("the same in two messages", long, LONG | {"answerable": True}),
        r("the record does not list it", short, WHOLE | {"answerable": True, "text": "", "cut": False}, rec=None),
        r("the record says answered after an unsigned yes, the text message counts", short, WHOLE | {"answerable": True},
          rec=record(state="answered")),
        r("the record's text is cut, the whole one is beside it", short, WHOLE | {"answerable": True, "cut": True}, rec=record(cut=True)),
        r("after a refused signature", [stored(t(last="refused")[0])], WHOLE | {"answerable": True, "last": "refused"}),
        r("a direction character: a mark in the record's text, itself in the call", [stored(t(marks)[0])],
          WHOLE | {"answerable": True, "text": "x ‹U+202E›y", "call": marks}, rec=record(text="x \u202ey")),
        r("cut: the second message is missing", long[:1], {"tool": "Bash", "allow": "signed"}),
        r("cut: the halves differ in allow", other, {"tool": "Bash"}),
        r("without the text", [stored(t(None, allow="terminal")[0])], {"tool": "Bash", "allow": "terminal"}),
        r("without the text, on a host that pins no key", [stored(t(None, allow="plain")[0])], {"tool": "Bash", "allow": "plain"}),
        r("plain", [stored(t(allow="plain")[0])], WHOLE | {"allow": "plain"}),
        r("terminal", [stored(t(FILE_CALL, allow="terminal", tool="Write")[0])],
          WHOLE | {"allow": "terminal", "tool": "Write", "call": FILE_CALL}),
        r("terminal, no tool: its name is outside the form", [stored(t(allow="terminal", tool=GONE)[0])],
          WHOLE | {"allow": "terminal", "tool": None}),
        r("signed, but the call has no arguments", [stored(t("{}")[0])], WHOLE | {"call": "{}"}),
        r("the agent's release is older", short, WHOLE, agent={"release": "0.131.0"}),
        r("the agent states no release", short, WHOLE, agent={"release": None}),
        r("the agent is not reachable", short, WHOLE, agent={"reachable": False}),
        r("the agent's attestation names another owner: no row", short, None, agent={"mine": False}),
    ]


def _closed_rows() -> list[Obj]:
    r = _row
    answered = record(state="answered", closed=NOW + 60)
    end = pv.closed
    return [
        *(r(f"closed: {o}", [stored(end(o), at=NOW + 60)], END | {"outcome": o}, rec=answered)
          for o in ("allowed", "denied", "lapsed", "terminal")),
        r("closed without an outcome", [stored(end(None), at=NOW + 60)], END, rec=answered),
        r("closed, the record not yet written again", [stored(end(), at=NOW + 60)], END | {"outcome": "allowed"}),
        r("closed, and the record does not list it: asked is the time it closed", [stored(end(), at=NOW + 60)],
          END | {"outcome": "allowed", "asked": NOW + 60, "text": ""}, rec=None),
        r("the record does not list it and the text message ran out: no row", [stored(pv.texts()[0], at=NOW - 1800)], None, rec=None),
        r("the record alone: open", [], {}),
        r("the record alone: answered", [], {"state": "answered", "closed": NOW + 60}, rec=answered),
        r("the record alone: expired", [], {"state": "expired", "closed": NOW + 60}, rec=record(state="expired", closed=NOW + 60)),
    ]


# --- the page's POST --------------------------------------------------------------------------------

YES = {"agent": AGENT, "request": ID, "behavior": "allow", "proof": PROOF}
NO = {"agent": AGENT, "request": ID, "behavior": "deny", "prompt_ref": DENY["prompt_ref"]}
NEW_PROOF = b64u(b"another gesture")
GIVEN = {"same_origin": True, "session": "operator", "content_type": "application/json", "row": SIGNED, "right": "held",
         "publish": "sent", "earlier": [], "then": None}
LOGIN = {"login": "/login?fresh=1"}


def _end(end: str, more: Obj) -> Obj:
    """`end`: the status and the state, if there is one; `more` stands beside the state."""
    status, _, state = end.partition(" ")
    return {"status": int(status), "answer": {"state": state} | more if state else None}


def _post(why: str, body: Obj | str, end: str, **more: Any) -> Obj:
    """`given`: what differs from GIVEN; `publishes` True: the body goes out; the rest stands beside the state."""
    text = body if isinstance(body, str) else dump(body)
    given, publishes = more.pop("given", {}), more.pop("publishes", False)
    out = dump({"v": 1, "kind": "verdict"} | json.loads(text)) if publishes else None
    return {"why": why, "given": given, "body": text, **_end(end, more), "publishes": out}


def _went(ago: int, body: Obj, end: str = "202 sent", **more: Any) -> Obj:
    return {"ago": ago, "body": dump(body), **_end(end, more)}


def _good_posts() -> list[Obj]:
    p = _post
    sent = {"publishes": True}
    done = {"then": {"closed": "allowed"}}
    return [
        p("an allow, and the prompt closes", YES, "200 confirmed", given=done, outcome="allowed", **sent),
        p("a deny, and the prompt closes", NO, "200 confirmed", given={"then": {"closed": "denied"}}, outcome="denied", **sent),
        p("an allow, but another's no came first", YES, "200 confirmed", given={"then": {"closed": "denied"}}, outcome="denied", **sent),
        p("the prompt closes without an outcome", YES, "200 confirmed", given={"then": {"closed": None}}, outcome=None, **sent),
        p("the host refuses the signature", YES, "200 refused", given={"then": {"last": "refused"}}, **sent),
        p("nothing comes in 5 seconds", YES, "202 sent", **sent),
        p("a character set beside the media type", NO, "202 sent", given={"content_type": "application/json; charset=utf-8"}, **sent),
        p("a deny of exactly 512 bytes", dump(NO).ljust(NO_BYTES), "202 sent", **sent),
        p("a proof of 7680 characters", YES | {"proof": "A" * PROOF_CHARS}, "202 sent", **sent),
    ]


def _forms() -> list[Obj]:
    def bad(why: str, change: Obj, base: Obj = YES, end: str = "400 body") -> Obj:
        return _post(why, changed(base, change), end)

    yes, no, spaces = dump(YES), dump(NO), " " * 600
    proof = {"end": "409 proof"}
    return [
        bad("an allow without the key proof", {"proof": GONE}, **proof),
        bad("the same with an unknown key: proof is asked first", {"proof": GONE, "home": HOME}, **proof),
        bad("the same with a prompt_ref", {"proof": GONE, "prompt_ref": NO["prompt_ref"]}, **proof),
        _post("the same in more than 512 bytes", dump(changed(YES, {"proof": GONE})) + spaces, "409 proof"),
        bad("a deny with a proof", {"proof": PROOF}, NO, **proof),
        bad("a deny with null as the proof: the key is there", {"proof": None}, NO, **proof),
        bad("an allow with null as the proof", {"proof": None}),
        bad("an empty proof", {"proof": ""}),
        bad("a proof with padding", {"proof": "eyJ2IjoxfQ=="}),
        bad("a proof whose trailing bits are not zero", {"proof": "eyJ2IjoxfR"}),
        bad("a proof of 7684 characters", {"proof": "A" * (PROOF_CHARS + 4)}),
        bad("an allow with a prompt_ref", {"prompt_ref": NO["prompt_ref"]}),
        bad("a deny without a prompt_ref", {"prompt_ref": GONE}, NO),
        bad("null as the prompt_ref", {"prompt_ref": None}, NO),
        bad("a prompt_ref in capitals", {"prompt_ref": NO["prompt_ref"].upper()}, NO),
        bad("the salt instead of the prompt_ref", {"prompt_ref": GONE, "salt": b64u(SALT)}, NO),
        bad("an unknown key", {"home": HOME}),
        bad("a known key in another case", {"agent": GONE, "Agent": AGENT}),
        bad("no request", {"request": GONE}),
        bad("no behavior", {"behavior": GONE}),
        bad("an unknown behavior", {"behavior": "allow_always"}),
        bad("an agent's name with a dot", {"agent": "agent.a"}),
        bad("an id with a letter Claude Code does not use", {"request": "abcdl"}),
        _post("behavior twice", no[:-1] + ',"behavior":"allow"}', "400 body"),
        _post("a key twice in an object as the proof", yes.replace(f'"{PROOF}"', '{"a":"x","a":"y"}'), "400 body"),
        _post("no JSON", "deny", "400 body"),
        _post("an array around the object", f"[{no}]", "400 body"),
        _post("a deny of 513 bytes", no.ljust(NO_BYTES + 1), "413 body"),
        _post("8193 bytes", yes.ljust(POST_BYTES + 1), "413 body"),
    ]


def _refused_posts() -> list[Obj]:
    p = _post

    def at(why: str, row: str | None, end: str, body: Obj = YES) -> Obj:
        return p(why, body, end, given={"row": row})

    return [
        p("not the page's own fetch", YES, "403 cross_site", given={"same_origin": False}),
        p("no session", YES, "401", given={"session": "none"}),
        p("a session that may answer nothing", YES, "403 not_operator", given={"session": "outsider"}),
        p("another media type", YES, "415 media_type", given={"content_type": "text/plain"}),
        at("no prompt with this id", None, "404 unknown"),
        at("another owner's agent", "the agent's attestation names another owner: no row", "404 unknown"),
        at("the prompt is closed", "closed: allowed", "404 unknown"),
        p("a deny that names another prompt with the same id", NO | {"prompt_ref": pv.prompt_ref(SALT_2)}, "404 unknown"),
        p("a deny that names another prompt, on a cut one", NO | {"prompt_ref": pv.prompt_ref(SALT_2)}, "404 unknown",
          given={"row": "cut: the second message is missing"}),
        p("a deny that names another prompt, on one without the text", NO | {"prompt_ref": pv.prompt_ref(SALT_2)}, "404 unknown",
          given={"row": "without the text"}),
        at("a deny that names the cut prompt", "cut: the second message is missing", "409 not_offered", NO),
        at("the text is cut", "cut: the second message is missing", "409 not_offered"),
        at("without the text", "without the text", "409 not_offered"),
        at("the record alone", "the record alone: open", "409 not_offered"),
        at("plain", "plain", "409 not_offered"),
        at("terminal", "terminal", "409 not_offered"),
        at("a deny on a terminal prompt: it goes in the DM", "terminal", "409 not_offered", NO),
        at("a call without arguments", "signed, but the call has no arguments", "409 not_offered"),
        at("the agent is not reachable", "the agent is not reachable", "409 agent_gone"),
        at("the agent's release is older", "the agent's release is older", "409 agent_release"),
        at("the agent states no release", "the agent states no release", "409 agent_release"),
        p("the login's answer right ended", YES, "403 login_stale", given={"right": "ended"}, **LOGIN),
        p("no answer right in that home", YES, "403 no_right", given={"right": "none"}),
        p("NATS refuses the publish while the right holds", YES, "403 no_right", given={"publish": "refused"}, **LOGIN),
        p("no connection", YES, "503 unavailable", given={"publish": "unavailable"}),
    ]


def _again() -> list[Obj]:
    """What an earlier POST of the same person changes: repeats and the two limits."""
    p = _post
    refused = _went(2, YES, "200 refused")
    six = [_went(20 + n, YES | {"request": rid}) for n, rid in enumerate(("aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff"))]
    sent = {"publishes": True}
    return [
        p("the same allow again: the first result", YES, "202 sent", given={"earlier": [_went(30, YES)]}),
        p("the same after refused: the first result", YES, "200 refused", given={"earlier": [refused]}),
        p("the same, the prompt gone by now", YES, "200 confirmed", given={"earlier": [_went(30, YES, "200 confirmed", outcome="allowed")],
          "row": "closed: allowed"}, outcome="allowed"),
        p("the same, the text no longer whole", YES, "202 sent", given={"earlier": [_went(30, YES)], "row": "cut: the second message is missing"}),
        p("the same, the minute full", YES, "202 sent", given={"earlier": [_went(5, YES), *six[:5]]}),
        p("the same deny again: the first result", NO, "202 sent", given={"earlier": [_went(30, NO)]}),
        p("the same after 61 seconds goes out", YES, "202 sent", given={"earlier": [_went(61, YES)]}, **sent),
        p("the same after unavailable is no repeat, but waits ten seconds", YES, "429 rate", given={"earlier": [_went(9, YES, "503 unavailable")]}),
        p("the same ten seconds after unavailable goes out", YES, "202 sent", given={"earlier": [_went(10, YES, "503 unavailable")]}, **sent),
        p("a deny nine seconds after unavailable", NO, "429 rate", given={"earlier": [_went(9, NO, "503 unavailable")]}),
        p("a new gesture right after unavailable goes out", YES | {"proof": NEW_PROOF}, "202 sent",
          given={"earlier": [_went(2, YES, "503 unavailable")]}, **sent),
        p("a new gesture right after refused goes out", YES | {"proof": NEW_PROOF}, "202 sent", given={"earlier": [refused]}, **sent),
        p("a deny right after an allow goes out", NO, "202 sent", given={"earlier": [_went(1, YES)]}, **sent),
        p("the seventh allow in a minute", YES, "429 rate", given={"earlier": six}),
        p("the seventh, one of the six unavailable: it counts", YES, "429 rate",
          given={"earlier": [*six[:5], _went(40, YES | {"request": "fffff"}, "503 unavailable")]}),
        p("the sixth allow in a minute goes out", YES, "202 sent", given={"earlier": six[:5]}, **sent),
        p("a deny after six allows goes out", NO, "202 sent", given={"earlier": six}, **sent),
        p("a closed prompt and a full minute: unknown comes first", YES, "404 unknown", given={"earlier": six, "row": "closed: allowed"}),
    ]


def build() -> Obj:
    return pv.build() | {"route": {
        "about": "C4, the console's server and its page. `rows`: `GET /v1/prompts`, one prompt each: `record` the bridge's record (null: it "
                 "does not list the prompt), `messages` as in `joined`, `agent` what the console knows of it (`mine`: its attestation names "
                 "this person as the owner), `row` as the page gets it (null: none). `posts`: `POST /v1/prompts/answer`, `body` as sent; "
                 "`given` what differs from `default`: `session` none, outsider or operator, `row` the `why` of the row in `rows` that the "
                 "request names (null: no such prompt), `right` held, ended or none, `publish` sent, refused or unavailable, `earlier` this "
                 "person's POSTs before that came as far as the limits (`ago` seconds) with their answers, `then` what the bridge writes within 5 seconds. "
                 "`status` and `answer` (null: no state; `why` may stand beside `body`), `publishes` the body that goes to the host.",
        "now": NOW + 60, "default": GIVEN, "rows": [*_open_rows(), *_closed_rows()],
        "posts": [*_good_posts(), *_forms(), *_refused_posts(), *_again()]}}
