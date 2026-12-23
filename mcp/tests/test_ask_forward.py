"""RT-6.25 step 6, #1357: what the forwarded question carries from the original."""
import pytest

from choirbus import asks, natsbus, server, trust
from choirbus.websocket_inbox import WebSocketInbox

from test_ask_route import BOT, _Client, _fields, clean  # noqa: F401 — clean is autouse here too


async def _forward(monkeypatch, c, **card):
    """A question kept with `card` as its parts, forwarded to the human: the new ask's id."""
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server, "_inbox", WebSocketInbox(client=c))
    q = "q" * 26
    asks.add(BOT, q, "agent-coord", q, title="Which order?", question="dembaca", kind="question",
             card=card, typed={"class": "approach"})
    c.post_id = "f" * 26
    return await server._ask_fallback(c, q, "dembaca", "agent-coord")


@pytest.mark.asyncio
async def test_the_forwarded_question_carries_the_texts_and_approves_nothing(monkeypatch):
    """RT-6.25 step 6, #1357: the question's context, recommendation and decision come along;
    actions named in them lift neither class nor kind."""
    monkeypatch.setattr(trust, "pinned", lambda: True)
    c = _Client()
    aid = await _forward(monkeypatch, c, context="Merge, push and deploy wait; delete the old one.",
                         recommendation="Merge now, then push, deploy and delete the branch.",
                         decision="Take the tests first.")
    fields = _fields(c.posted[0])
    assert fields["Context"].startswith("Asked the")
    assert fields["Context"].endswith("Merge, push and deploy wait; delete the old one.")
    assert fields["Recommendation"] == "Merge now, then push, deploy and delete the branch."
    assert fields["Decision"] == "Take the tests first."
    assert fields["Answer"] == asks.answer_line([], True)
    assert asks.kinds(BOT).get(aid) == "question" and asks.typed_class(BOT, aid) == "approach"
    assert not asks.approval_open(BOT, aid) and asks.held_asks(BOT) == {}
    assert asks.card(BOT, aid)["recommendation"] == fields["Recommendation"]


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["Merge the PR.", "Read the API key from the file."])
async def test_a_decision_naming_an_action_is_not_forwarded(monkeypatch, decision):
    """RT-6.25 step 6, #1357: such a decision (kept by an older floor) is left out."""
    c = _Client()
    await _forward(monkeypatch, c, decision=decision, recommendation="Do it.")
    fields = _fields(c.posted[0])
    assert "Decision" not in fields and fields["Recommendation"] == "Do it."


@pytest.mark.asyncio
@pytest.mark.parametrize("big, kept", [("context", "r"), ("recommendation", "")])
async def test_carried_texts_that_do_not_fit_the_card_are_left_out(monkeypatch, big, kept):
    """RT-6.25 step 6, #1357: the note and `where` must not push the ask over its full card."""
    c = _Client()
    card = {"context": "c", "recommendation": "r"} | {big: "x" * natsbus.ASK_CARD_TEXT_MAX}
    await _forward(monkeypatch, c, **card)
    fields = _fields(c.posted[0])
    assert fields["Context"].startswith("Asked the") and "xxx" not in fields["Context"]
    assert fields.get("Recommendation", "") == kept


@pytest.mark.asyncio
async def test_mentions_in_the_carried_texts_are_turned_plain(monkeypatch):
    """RT-6.25 step 6, #1357, RT-6.11: a person named with @ in a carried text is not pinged twice."""
    c = _Client(people={"h" * 26: "dembaca", "o" * 26: "visitor"})
    await _forward(monkeypatch, c, context="@dembaca and @visitor asked.",
                   recommendation="Let @visitor pick.", decision="@visitor picks.")
    fields = _fields(c.posted[0])
    assert fields["Context"].endswith("dembaca and visitor asked.") and "@" not in fields["Context"]
    assert fields["Recommendation"] == "Let visitor pick."
    assert fields["Decision"] == "visitor picks."
