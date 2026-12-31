"""No yes before the ask's full card is there (#1767, #1771), then a signed yes that the agent takes (RT-6.56).

The first half checks the page only. That a card is late cannot be brought about in the stack at will, so the test
puts `class_pending` into the console's own answer to `GET /v1/asks`, as `fleet._class_keys` would (the asks come by
that request alone; the event stream carries no ask). That the server says so when a card is missing, and refuses an
unsigned yes, is tested in console/server. From the moment the real answer is let through nothing is made up."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from playwright.sync_api import Page, Route, expect
from smoke_common import CONSOLE
from steps import (
    Authenticator, add_passkey, answer_button, send_answer, show_view, sign_in, terminal_line, unfold_ask,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "carol"
ASKS = "**/v1/asks"
CLASS_KEYS = ("class", "action", "object", "scope", "agent")    # what a full card adds
NEXT_READ_MS = 75_000   # the page reads the asks every 30 s, and one read may be refused with a 429 (#1883)


def _without_class(route: Route) -> None:
    """The server's own answer, each classed ask as before its full card came."""
    answer = route.fetch()
    rows = answer.json()
    for row in rows:
        card = row.get("card") or {}
        if "class" in card:
            for key in CLASS_KEYS:
                card.pop(key, None)
            card["class_pending"] = True
    route.fulfill(response=answer, json=rows)


def test_a_yes_waits_for_the_full_card_and_is_then_signed(page: Page, home: Callable[[str], str],
                                                          no_passkeys: Callable[[str], None],
                                                          agent: Callable[[str, str], BusAgent]) -> None:
    here = home(PERSON)
    no_passkeys(PERSON)
    one = agent(PERSON, here)
    authenticator = Authenticator(page)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=homes")
    add_passkey(page, "card test")
    one.pinned()

    page.route(ASKS, _without_class)
    ask, need = one.ask_to_merge(3)
    show_view(page, "asks")
    item = unfold_ask(page, need)
    go, no_go = answer_button(item, "go"), answer_button(item, "no-go")
    expect(go).to_be_disabled()
    expect(no_go).to_be_enabled()
    # no time enables it: after 30 s, and at least one more read, the page only says where to answer
    expect(terminal_line(item)).to_be_visible(timeout=NEXT_READ_MS)
    expect(go).to_be_disabled()
    expect(no_go).to_be_enabled()

    page.unroute(ASKS)
    expect(go).to_be_enabled(timeout=NEXT_READ_MS)
    expect(terminal_line(item)).to_have_count(0)

    before = authenticator.signatures()
    send_answer(item, "go")
    assert authenticator.signatures() == before + 1, "the passkey signed once, for the session key's certificate"
    got = one.answer_to(ask)
    # `signed`: the agent's host checked the signature against carol's key
    assert got.get("answer") == "yes", "the agent got the go"
    assert got.get("signed") is True, "the host found the answer signed"
    assert got.get("from_trusted_human") is True, "the host counts the answer as a trusted human's"
    assert not got.get("unsigned"), "the answer is not marked unsigned"
    assert not got.get("not_approver"), "the answer is not marked as from someone who may not approve"
