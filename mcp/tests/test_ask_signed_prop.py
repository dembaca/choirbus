"""#1312 (RT-6.11 step 7): an ask that only a signed answer releases says so on the wire. The server
sets `ask_signed` for a classed ask (effect or host) on a host that pins keys; `ask_wire` carries it
as the flat prop `<prefix>ask_signed` = "1", for the bridge's console line; no caller may claim it."""
from __future__ import annotations

from typing import Any

import pytest
from test_ask_class import _ask, client  # noqa: F401 - the fixture
from test_ask_human import _Client

from choirbus import a2a, nats_port, trust


def test_ask_wire_carries_the_word_only_when_it_is_true() -> None:
    assert nats_port.ask_wire({"ask_signed": True}, "🙋 @dembaca", "x_")["x_ask_signed"] == "1"
    for props in ({}, {"ask_signed": False}, {"ask_signed": "1"}, None):
        assert "x_ask_signed" not in nats_port.ask_wire(props, "🙋 @dembaca", "x_")


def test_a_reader_gets_no_stray_prop_back() -> None:
    wire = {"x_a2a_kind": "ask", "x_ask_card": "[]", "x_ask_signed": "1"}
    assert "x_ask_signed" not in nats_port.read_props(wire, "x_", asks=True)


def test_no_caller_may_claim_the_word() -> None:
    _, why = a2a.user_props({"x_ask_signed": "1"})
    assert "ask_signed" in why


def _signed(c: _Client) -> Any:
    return c.posted[-1]["props"].get("ask_signed")


@pytest.mark.parametrize(("cls", "action"), [("effect", "merge"), ("host", "install")])
async def test_a_classed_ask_on_a_pinned_host_carries_it(client: _Client, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                         cls: str, action: str) -> None:
    monkeypatch.setattr(trust, "pinned", lambda: True)
    out = await _ask(ask_class=cls, action=action, human="dembaca")
    assert out.get("posted", True) is not False
    assert _signed(client) is True


@pytest.mark.parametrize(("pinned", "kw"), [
    (False, {"ask_class": "effect", "action": "merge"}),                     # no keys: an unsigned yes approves
    (True, {"need": "Which name do you prefer?", "kind": "question", "answers": []}),  # approach
])
async def test_no_other_ask_carries_it(client: _Client, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                       pinned: bool, kw: dict[str, Any]) -> None:
    monkeypatch.setattr(trust, "pinned", lambda: pinned)
    await _ask(human="dembaca", **kw)
    assert "ask_signed" not in client.posted[-1]["props"]
