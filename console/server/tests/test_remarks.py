"""A person's free text on an agent's open ask from the console (RT-6.43 step 14, RT-6.11 step 14,
ADR-031 point 7, #770): `POST /v1/asks/remark`, its checks, bounds and log, the body the MCP
server decodes, and, against a real nats-server (CB_TEST_NATS=1), `sent` on the BUS stream as the
login service makes it. A remark approves nothing: no body of one is an answer or a verdict."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import replace
from typing import Any

import pytest

from choirbus import asks, login_notice
from choirbus.natsbus import (MessageError, decode_console_answer, decode_console_remark,
                              decode_console_verdict)

import test_nats_live as live
import test_answers
from test_answers import ABC_ASK, B_ASK, GO_ASK, abc_ask, fleet_of, go_ask, view_of

from console_server import answers, auth, remark_send, remarks

console = test_answers.console
PATH = "/v1/asks/remark"
APPROVING = ("go", "yes", "APPROVE", "👍", "yes abcde", "Merge PR 118 into main")


async def post(console: Any, body: Any, **kw: Any) -> tuple[int, dict[str, Any]]:
    return await test_answers.post(console, body, path=PATH, **kw)


def remark(text: str = "By date, please.", ask: str = GO_ASK) -> dict[str, Any]:
    return {"ask": ask, "text": text}


def decoded(text: str = "go", ask: str = GO_ASK) -> remarks.Request:
    return remarks.decode_request(json.dumps(remark(text, ask)).encode())


def view_with(monkeypatch: Any, console: Any, **fleet: Any) -> tuple[Any, list[tuple[remarks.Request, str]], list[str]]:
    """A view over `fleet_of(**fleet)` whose reader takes remarks: (view, what went out, outcomes
    to give, "sent" once they are used up)."""
    f, _feed = fleet_of(**{"release": "v0.134.0", **fleet})
    view, _reader = view_of(f)
    sent: list[tuple[remarks.Request, str]] = []
    outcomes: list[str] = []

    async def take(_view: Any, req: remarks.Request, name: str) -> str:
        out = outcomes.pop(0) if outcomes else "sent"
        if out == "sent":
            sent.append((req, name))
        return out

    monkeypatch.setattr(remark_send, "send", take)
    monkeypatch.setattr(console, "_view", lambda token: view)
    return view, sent, outcomes


def test_a_request_is_decoded_strictly() -> None:
    req = decoded("a\r\nb\rc\u2028d\te\u200bf\u200d\u202eg\x00\x1b\ud800\U000e0041h")
    assert req.text == "a\nb\nc\nd efgh" and (req.home, req.seq) == ("dev", 2105)
    assert decode_console_remark(remarks.body(req, "Dion")).text == req.text
    assert decoded("ä" * 1500).text == "ä" * 1500            # 3000 bytes
    for bad in ({"ask": GO_ASK}, {**remark(), "card": "0" * 64}, remark("", GO_ASK),
                remark(" \n\u200b"), remark("ä" * 1501), remark("x", "a" * 26), {**remark(), "text": 1},
                ["x"]):
        with pytest.raises(answers.BadRequest):
            remarks.decode_request(json.dumps(bad).encode())
    with pytest.raises(answers.BadRequest):
        remarks.decode_request(b'{"ask":"n1:dev:1","text":"a","text":"b"}')
    with pytest.raises(answers.TooBig):
        remarks.decode_request(b" " * (remarks.REQUEST_MAX + 1))


@pytest.mark.parametrize("text", APPROVING)
def test_a_remark_is_no_answer_and_no_verdict(text: str) -> None:
    """Whatever it says: the host's decoders of an answer and a verdict refuse the body, and the
    remark's own decoder gives a text and an ask alone, no choice and no card."""
    body = remarks.body(decoded(text), "Dion")
    for other in (decode_console_answer, decode_console_verdict):
        with pytest.raises(MessageError):
            other(body)
    assert set(json.loads(body)) == {"v", "kind", "ask", "text", "name"}


async def test_the_route_refuses_before_it_publishes(console: Any, monkeypatch: Any) -> None:
    _view, sent, _out = view_with(monkeypatch, console)
    assert (await post(console, remark(), method="GET"))[0] == 405
    assert (await post(console, remark(), origin="https://evil.example"))[0] == 403
    assert (await post(console, remark(), site="cross-site"))[0] == 403
    assert (await post(console, remark(), ctype="text/plain"))[0] == 415
    assert (await post(console, b"{" + b" " * 11_000 + b"}"))[0] == 413
    assert (await post(console, remark("x" * 3001)))[0] == 400
    assert (await post(console, remark(ask=B_ASK))) == (404, {"state": "unknown"})
    monkeypatch.setattr(console, "_operator", lambda headers: auth.Operator(
        operator=False, username="eve", display="Eve", groups=(), sub="s-2"))
    assert (await post(console, remark()))[0] == 403
    assert sent == []
    assert 'choirbus_console_answers_refused_total{reason="unknown"} 1' in console.telemetry.render()


@pytest.mark.parametrize("fleet,state", [
    ({"release": "v0.133.0"}, "agent_release"),
    ({"remarks": False}, "agent_release"),   # logged in before its consumers carried remarks
    ({"state": "bye"}, "agent_gone"),
    ({"asks_a": [go_ask(title=login_notice.ASK_TITLE)]}, "unknown"),   # the server's own ask
])
async def test_an_agent_that_takes_none(console: Any, monkeypatch: Any, fleet: dict[str, Any],
                                        state: str) -> None:
    view, sent, _out = view_with(monkeypatch, console, **fleet)
    assert (await post(console, remark()))[1] == {"state": state} and sent == []
    cards = [row["card"] for row in view.asks(operator=True) if row["id"] == GO_ASK]
    assert [c["console_remark"] for c in cards] == [False]


@pytest.mark.parametrize("full_card", [False, True], ids=["the record alone", "by the full card's scope"])
async def test_the_servers_ask_for_clear_takes_none(console: Any, monkeypatch: Any, full_card: bool) -> None:
    """RT-6.68: a record carries no scope, so there the server's title says it; a full card says it by its scope."""
    ask = go_ask(kind="question", answers=(), title="Merge #118?" if full_card else
                 'Please type /clear in my terminal, then "continue".')
    view, sent, _out = view_with(monkeypatch, console, asks_a=[ask])
    if full_card:
        whole = replace(ask, cls="approach", scope=asks.RESET_SCOPE)
        view.fleet.card_lookup = lambda home, agent, seq: whole
    assert (await post(console, remark()))[1] == {"state": "unknown"} and sent == []
    assert [row["card"]["console_remark"] for row in view.asks(operator=True) if row["id"] == GO_ASK] == [False]


async def test_an_old_ask_takes_a_remark_though_no_answer(console: Any, monkeypatch: Any) -> None:
    """24 h and a cut wording bound an approval alone (ADR-031 point 1)."""
    old = go_ask(asked=go_ask().asked - 90_000, cut=True)
    view, sent, _out = view_with(monkeypatch, console, asks_a=[old, abc_ask()])
    row = next(r for r in view.asks(operator=True) if r["id"] == GO_ASK)
    assert (row["card"]["console_answer"], row["card"]["console_remark"]) == (False, True)
    assert row["end"] == "expired"
    assert (await post(console, remark()))[0] == 200 and len(sent) == 1


async def test_the_rule_for_an_expired_ask_stands_in_one_place(console: Any, monkeypatch: Any) -> None:
    """remarks.EXPIRED_TAKES_REMARK off: the card has no field and the route says `expired`; an ask
    within its 24 h takes remarks as before."""
    monkeypatch.setattr(remarks, "EXPIRED_TAKES_REMARK", False)
    old = go_ask(asked=go_ask().asked - 90_000)
    view, sent, _out = view_with(monkeypatch, console, asks_a=[old, abc_ask()])
    assert {r["id"]: r["card"]["console_remark"] for r in view.asks(operator=True) if "card" in r} == {GO_ASK: False, ABC_ASK: True}
    assert await post(console, remark()) == (410, {"state": "expired"}) and sent == []
    assert (await post(console, remark(ask=ABC_ASK)))[0] == 200


async def test_an_ask_its_agent_ended_takes_none(console: Any, monkeypatch: Any) -> None:
    """The agent's record no longer lists it: no card, no field, and the route knows no such ask."""
    view, sent, _out = view_with(monkeypatch, console, asks_a=[abc_ask()])
    assert GO_ASK not in [r["id"] for r in view.asks(operator=True)]
    assert await post(console, remark()) == (404, {"state": "unknown"}) and sent == []


async def test_a_remark_goes_out_once_and_is_bounded(console: Any, monkeypatch: Any,
                                                     caplog: Any) -> None:
    """200 `sent`; the same text again within a minute publishes nothing; another text on that
    ask within 10 s 429; the seventh in a minute 429; the log names the length, never the text."""
    many = [go_ask(mm=f"n1:dev:{i}", title=f"Ask {i}") for i in range(3000, 3007)]
    _view, sent, _out = view_with(monkeypatch, console, asks_a=many)
    caplog.set_level(logging.INFO, logger="console")
    first = remark("secret words", "n1:dev:3000")
    assert await post(console, first) == (200, {"state": "sent"})
    assert await post(console, first) == (200, {"state": "sent"}) and len(sent) == 1
    assert (await post(console, remark("other", "n1:dev:3000")))[0] == 429
    for i in range(3001, 3006):
        assert (await post(console, remark(ask=f"n1:dev:{i}")))[0] == 200
    assert (await post(console, remark(ask="n1:dev:3006")))[0] == 429 and len(sent) == 6
    line = [r.getMessage() for r in caplog.records if "console remark" in r.getMessage()]
    assert line[0] == "console remark: home dev ask n1:dev:3000 (12 bytes) by dion"
    assert "secret words" not in caplog.text


async def test_thirty_an_hour() -> None:
    bounds = remarks.Bounds()
    for i in range(remarks.PER_HOUR):
        assert bounds.take("s", decoded(ask=f"n1:dev:{i + 1}"), now=i * 61.0) is not None
    at = remarks.PER_HOUR * 61.0
    assert bounds.take("s", decoded(ask="n1:dev:99"), now=at) is None
    assert bounds.take("t", decoded(ask="n1:dev:99"), now=at) is not None
    assert bounds.take("s", decoded(ask="n1:dev:99"), now=remarks.HOUR_SEC + 1) is not None


async def test_a_refused_remark_is_not_counted_within_the_hour(console: Any, monkeypatch: Any) -> None:
    """One NATS refused leaves the thirty as they were; one whose outcome is unclear counts."""
    monkeypatch.setattr(answers, "PER_ASK_SEC", 0.0)
    monkeypatch.setattr(remarks, "PER_HOUR", 2)
    _view, sent, out = view_with(monkeypatch, console)
    out.extend(["refused", "refused", "unavailable"])
    got = [(await post(console, remark(f"text {n}")))[0] for n in range(5)]
    assert got == [403, 403, 503, 200, 429] and len(sent) == 1


async def test_a_refused_remark_gives_back_its_own_place_alone(monkeypatch: Any) -> None:
    """Two go out side by side and the first is refused: the second still counts for its hour."""
    monkeypatch.setattr(remarks, "PER_HOUR", 2)
    bounds = remarks.Bounds()
    first = bounds.take("s", decoded(ask="n1:dev:1"), now=0.0)
    assert first is not None and bounds.take("s", decoded(ask="n1:dev:2"), now=100.0) is not None
    bounds.refused("s", first)
    assert bounds.take("s", decoded(ask="n1:dev:3"), now=200.0) is not None
    assert bounds.take("s", decoded(ask="n1:dev:4"), now=remarks.HOUR_SEC + 50) is None


async def test_refused_remarks_count_within_the_minute(console: Any, monkeypatch: Any) -> None:
    """Seven tries, each refused by NATS: six times 403, then 429."""
    monkeypatch.setattr(answers, "PER_ASK_SEC", 0.0)
    _view, sent, out = view_with(monkeypatch, console)
    out.extend(["refused"] * 7)
    got = [(await post(console, remark(f"text {n}")))[0] for n in range(7)]
    assert got == [403] * 6 + [429] and sent == []


async def test_a_member_may_send_none(console: Any, monkeypatch: Any) -> None:
    """The console refuses a member itself, before any publish."""
    _view, sent, _out = view_with(monkeypatch, console)
    monkeypatch.setattr(console, "_member_view", lambda headers: True)
    monkeypatch.setattr(console, "_operator", lambda headers: auth.Operator(
        operator=False, username="eve", display="Eve", groups=(), sub="s-2"))
    assert (await post(console, remark())) == (403, {"state": "not_operator"}) and sent == []


@pytest.mark.parametrize("operator,status", [(True, 200), (False, 403)], ids=["an operator", "a member"])
async def test_a_card_names_a_remark_only_for_whom_the_route_lets_through(console: Any, monkeypatch: Any,
                                                                         operator: bool, status: int) -> None:
    """With the same answer right, a member's card in `/v1/asks` takes an answer and no remark."""
    view, sent, _out = view_with(monkeypatch, console)
    view.reader.member, view.reader.answer_until = not operator, time.time() + 600
    monkeypatch.setattr(console, "_member_view", lambda headers: not operator)
    monkeypatch.setattr(console, "_operator", lambda headers: auth.Operator(
        operator=operator, username="dion", display="Dion", groups=(), sub="s-1"))
    code, rows = await test_answers.post(console, b"", method="GET", path="/v1/asks")
    card = next(r["card"] for r in rows if r["id"] == GO_ASK)
    assert code == 200 and card["console_answer"] is True
    assert card["console_remark"] is operator
    assert (await post(console, remark()))[0] == status and len(sent) == int(operator)


async def test_the_card_and_the_route_ask_one_check(console: Any, monkeypatch: Any) -> None:
    """What `remarks.check` refuses has no field on the card and no way through the route."""
    view, sent, _out = view_with(monkeypatch, console)
    monkeypatch.setattr(remarks, "check", lambda *_a: ("agent_gone", None))
    _code, rows = await test_answers.post(console, b"", method="GET", path="/v1/asks")
    assert [r["card"]["console_remark"] for r in rows if "card" in r] == [False, False]
    assert (await post(console, remark()))[1] == {"state": "agent_gone"} and sent == []


@pytest.mark.parametrize("case", [("unavailable", 503, "unavailable"), ("refused", 403, "no_right")])
async def test_nothing_sent_is_never_sent(console: Any, monkeypatch: Any,
                                                  case: tuple[str, int, str]) -> None:
    outcome, status, state = case
    monkeypatch.setattr(answers, "PER_ASK_SEC", 0.0)
    _view, sent, out = view_with(monkeypatch, console)
    out.append(outcome)
    got = await post(console, remark())
    assert (got[0], got[1]["state"]) == (status, state) and sent == []
    assert (await post(console, remark()))[0] == 200 and len(sent) == 1   # no repeat of a failure


# --- against a real nats-server -------------------------------------------------------------

# the BUS stream as the login service makes it (consumers.BusStreamJSON, streams.go): no_ack, so
# nothing ever acknowledges a publish
BUS_STREAM = {"name": "BUS", "subjects": ["bus.>"], "retention": "limits", "storage": "file",
              "discard": "old", "max_age": 30 * 24 * 3600 * 1_000_000_000, "max_bytes": 1 << 26,
              "max_msg_size": 65536, "num_replicas": 1, "no_ack": True,
              "duplicate_window": 100 * 1_000_000, "allow_direct": False, "mirror_direct": False,
              "deny_delete": True, "deny_purge": True, "allow_rollup_hdrs": False}


def remark_user(public_key: str, grant: str, anchor: str = "dion") -> str:
    """`live.person_user` with the remark right in home dev (callout.personPermissions)."""
    return ('{ nkey: "%s", permissions: { publish: { allow: ["bus.note.dev.%s"] },'
            ' subscribe: { allow: ["%s"] } } }' % (public_key, anchor, grant))


@pytest.fixture
def remark_right(monkeypatch: Any) -> None:
    monkeypatch.setattr(live, "person_user", remark_user)


@live.pytestmark
async def test_sent_on_the_real_stream(remark_right: None, rig: Any) -> None:
    """With the stream as the login service makes it (no_ack): the remark reaches
    `bus.note.<home>.<anchor>`, is stored and is `sent`; a home without the right is `refused`."""
    admin, r = rig["admin"], rig["good"]
    await live.make_consumers(admin, r)
    await live.publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await live.until(lambda: r.anchor == "dion", what="the own record")
    got: list[str] = []

    async def seen(msg: Any) -> None:
        got.append(msg.subject)

    await admin.subscribe("bus.>", cb=seen)
    reply = await admin.request("$JS.API.STREAM.CREATE.BUS", json.dumps(BUS_STREAM).encode(),
                                timeout=5.0)
    assert not json.loads(reply.data).get("error"), reply.data

    assert await remark_send.send(r.view, decoded("APPROVE"), "Dion") == "sent"
    stored = await admin.request("$JS.API.STREAM.MSG.GET.BUS", b'{"last_by_subj":"bus.>"}',
                                 timeout=5.0)
    assert json.loads(stored.data)["message"]["subject"] == "bus.note.dev.dion"
    assert await remark_send.send(r.view, decoded(ask="n1:ops:7"), "Dion") == "refused"
    await asyncio.sleep(0.1)
    assert got == ["bus.note.dev.dion"]     # nothing on bus.ans, nothing refused arrives


@live.pytestmark
async def test_an_older_login_service_refuses_it(monkeypatch: Any, rig: Any) -> None:
    """Without the publish right the remark is `refused`, never `sent`."""
    admin, r = rig["admin"], rig["good"]
    await live.make_consumers(admin, r)
    await live.publish_record(admin, r)
    r.renew_sec = 600.0
    r.start()
    await live.until(lambda: r.anchor == "dion", what="the own record")
    got: list[str] = []

    async def seen(msg: Any) -> None:
        got.append(msg.subject)

    await admin.subscribe("bus.>", cb=seen)
    assert await remark_send.send(r.view, decoded("not before Monday"), "Dion") == "refused"
    await asyncio.sleep(0.1)
    assert got == []


rig = live.rig
