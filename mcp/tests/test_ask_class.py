"""The class of an ask (ADR-021, #1108; RT-6.11 step 1): what the agent declares, what the server lifts
it to by the floor's words and never lowers, what it refuses naming the list, and what the asks file
keeps for the card. Pure rules in askclass.resolve, then ask_human end to end."""
from __future__ import annotations

import json
from typing import Any

import pytest
from test_ask_human import ASK, BOT, _Client

from choirbus import asks, askclass, natsbus, server, stats, trust
from choirbus.askwords import Hit


def _r(declared: str = "", action: str = "", obj: str = "", scope: str = "", *, question: bool = False,
       word: str | None = None, pinned: bool = False, texts: tuple[str, ...] = ()) -> askclass.Typed | None:
    return askclass.resolve(declared, action, obj, scope, question=question, named=(Hit(word, word),) if word else (), pinned=pinned, texts=texts)


def test_an_effect_declaration_stands_with_its_action_object_and_scope() -> None:
    assert _r("effect", "merge", "o/r#1", "PR 1") == askclass.Typed("effect", "merge", "o/r#1", "PR 1")
    assert _r("host", "install") == askclass.Typed("host", "install")


def test_a_question_is_approach_and_an_approval_without_class_is_none_unless_the_host_pins() -> None:
    assert _r(question=True) == askclass.Typed("approach")
    assert _r() is None
    with pytest.raises(askclass.ClassError, match="names ask_class"):
        _r(pinned=True)


def test_the_floor_and_the_words_of_host_lift_and_never_lower() -> None:
    assert _r(question=True, word="merge") == askclass.Typed("effect", "merge")
    assert _r("approach", question=True, word="deploy") == askclass.Typed("effect", "deploy")
    assert _r("effect", "write", word="install") == askclass.Typed("host", "install")  # effect lifted to host
    assert _r("effect", "merge", word="push") == askclass.Typed("effect", "merge")     # not lowered, its own action
    assert _r("host", "settings", word="merge") == askclass.Typed("host", "settings")
    assert _r("effect", "merge", texts=("print the API key",)) == askclass.Typed("host", "secret")
    assert _r(question=True, texts=("which key format do you prefer?",)) == askclass.Typed("approach")


@pytest.mark.parametrize(("args", "text"), [
    (("effect", "install"), "not on the list of class effect"),
    (("host", "merge"), "not on the list of class host"),
    (("effect", ""), "not on the list of class effect"),
    (("approach", "merge"), "approach ask names none"),
    (("risky", "merge"), "ask_class is one of"),
    (("", "merge"), "need ask_class"),
    (("effect", "merge", "x" * 201), "at most 200"),
])
def test_what_it_refuses_names_the_list(args: tuple[str, ...], text: str) -> None:
    with pytest.raises(askclass.ClassError, match=text):
        _r(*args)


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    c = _Client()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(stats, "bot_id", lambda: BOT)
    for v in ("CB_RESPONSIBLE_HUMAN", "CB_AGENT_KIND"):
        monkeypatch.delenv(v, raising=False)
    return c


async def _ask(**kw: Any) -> dict[str, Any]:
    out = json.loads(await server.ask_human(**({"need": "Merge PR 118 into main?", "answers": ["go", "no-go"]} | kw)))
    assert isinstance(out, dict)
    return out


async def test_ask_human_keeps_the_class_in_the_asks_file_and_the_card_is_v3(client: _Client) -> None:
    out = await _ask(ask_class="effect", action="merge", object="o/r#118", scope="PR 118", human="dembaca")
    assert out["class"] == "effect" and out["action"] == "merge"
    (ask,) = server._open_asks()
    assert (ask.cls, ask.action, ask.object, ask.scope) == ("effect", "merge", "o/r#118", "PR 118")
    assert json.loads(natsbus.ask_card_bytes_v3(ask))["class"] == "effect"
    assert asks.typed_class(BOT, ASK) == "effect"


async def test_ask_human_lifts_a_question_with_effect_to_an_effect_approval(client: _Client) -> None:
    out = await _ask(need="Shall I delete the old branch?", kind="question", answers=[], human="dembaca")
    assert out["kind"] == "approval" and out["class"] == "effect" and out["action"] == "delete"


async def test_ask_human_gives_a_question_the_class_approach_and_refuses_a_bad_action(client: _Client) -> None:
    out = await _ask(need="Which name do you prefer for the helper?", kind="question", answers=[], human="dembaca")
    assert out["class"] == "approach" and out["kind"] == "question"
    bad = await _ask(ask_class="effect", action="install", human="dembaca")
    assert bad["posted"] is False and "merge, tag, release" in bad["hint"]


async def test_on_a_pinned_host_an_approval_without_a_class_is_refused(client: _Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(trust, "pinned", lambda: True)
    bad = await _ask(human="dembaca", need="Go on with the next step?")
    assert bad["posted"] is False and "ask_class" in bad["hint"]


async def test_an_ask_without_class_on_an_unpinned_host_is_unclassed_as_before(client: _Client) -> None:
    out = await _ask(need="Go on with the next step?", human="dembaca")
    assert "class" not in out
    (ask,) = server._open_asks()
    assert ask.cls == "" and json.loads(natsbus.ask_card_bytes_v2(ask))["v"] == 2


async def test_an_effect_ask_takes_only_go_no_go_or_no_answers(client: _Client, monkeypatch: pytest.MonkeyPatch) -> None:
    """The review of #1113: the signature-free refusal is the second answer, so it must be the no-go."""
    bad = await _ask(ask_class="effect", action="deploy", answers=["deploy to staging", "deploy to production"],
                     human="dembaca")
    assert bad["posted"] is False and "go', 'no-go'" in bad["hint"]
    monkeypatch.setattr(trust, "pinned", lambda: True)  # a lifted ask is held to it where keys are pinned
    lifted = await _ask(need="Shall I delete the branch?", kind="question", answers=["yes", "keep it"], human="dembaca")
    assert lifted["posted"] is False and "go', 'no-go'" in lifted["hint"]
    ok = await _ask(ask_class="effect", action="deploy", answers=["Go", "No-go"], human="dembaca")
    assert ok["class"] == "effect"


def test_approach_is_for_a_question_not_for_an_approval() -> None:
    with pytest.raises(askclass.ClassError, match="approach is for a question"):
        _r("approach", question=False)
    assert _r("approach", question=True) == askclass.Typed("approach")
    assert _r("approach", question=False, word="merge") == askclass.Typed("effect", "merge")  # lifted, not refused


def test_object_and_scope_are_normalised_as_the_card_shows_them() -> None:
    got = _r("effect", "merge", "o/r   #1\n", "PR  1")
    assert got == askclass.Typed("effect", "merge", "o/r #1", "PR 1")
