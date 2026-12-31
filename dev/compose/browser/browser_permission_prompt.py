"""A person's permission prompt at the console (#1810, #1380, RT-6.13): the host of their agent opens one, the person
answers it on their page, and the host gets the answer back over its own session.

The host is the test's own, played as Claude Code plays it: it sends the MCP notification a real host sends
(`notifications/claude/channel/permission_request`, `agents.py`'s `asks`), so the whole way is real — the MCP server
relays it to the bridge, the bridge puts it on the bus, the console reads it there and the page shows it. Nothing is
made up in the page, and no prompt is written onto the bus by hand.

"Allowed" is the console's own word for an answer the host took, not one that merely went out ("Sent; it applies
unless the terminal answered first."), and the host's own verdict says the same from the other side. A yes carries the
person's passkey and signs once; a no carries none.

What this does not prove: what a prompt looks like in the person's direct messages, a prompt for a subagent's call, an
answer that loses the race with the terminal, and a login older than the proof's own window.

frank: the person the roles come with, and the one with logins to spare — the login service holds eight of a person at
once, bob stands at seven of his with the pictures, the two browsers and the sign-in settings, and alice must have no
passkey of her own for `browser_sign_settings.py`. He is seeded by the branch the roles came in on, not by `c8e30ffd9`.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING

from playwright.sync_api import Page, expect
from smoke_common import CONSOLE
from steps import (
    REFILL_MS, Authenticator, add_passkey, prompt_button, prompt_row, show_view, sign_in,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "frank"
DEVICE = "prompt passkey"
# The row's own words after a click (console/web/src/ui/promptSaid.ts): capitalised, no full stop, and the chip
# "allowed" below them must not match. Hence the status role and the whole text.
ALLOWED = re.compile(r"^Allowed$")
DENIED = re.compile(r"^Denied$")
PROMPT_SEC = 90         # the prompt goes over the bus and through the bridge before the page reads it
ANSWER_MS = 90_000      # and the answer's way back the same way: the host's verdict, then the page's own word


def _rid() -> str:
    """A request id as Claude Code makes them: five letters, and never an `l`."""
    return "".join(secrets.choice("abcdefghijkmnopqrstuvwxyz") for _ in range(5))


def test_the_person_answers_a_permission_prompt_and_the_host_hears_it(
        page: Page, home: Callable[[str], str], no_passkeys: Callable[[str], None],
        agent: Callable[..., BusAgent]) -> None:
    here = home(PERSON)
    no_passkeys(PERSON)
    one = agent(PERSON, here, host=True)
    passkey = Authenticator(page)
    sign_in(page, PERSON)
    page.wait_for_timeout(REFILL_MS)        # the login service takes few requests of one person in a short time (#1883)
    page.goto(f"{CONSOLE}/?view=homes")     # where a passkey is added: the answer's yes is signed with it
    page.wait_for_timeout(REFILL_MS)
    add_passkey(page, DEVICE)
    one.pinned()
    show_view(page, "asks")

    # a yes: the host opens a prompt, the person allows it, and both sides see the answer
    says = "Look at the working tree"
    rid = one.asks(_rid(), says, "git status --short")
    item = prompt_row(page, says)
    item.wait_for(timeout=PROMPT_SEC * 1000)
    expect(prompt_button(item, "Allow")).to_be_enabled()
    expect(prompt_button(item, "Deny")).to_be_enabled()
    before = passkey.signatures()
    prompt_button(item, "Allow").click()
    # the row's word first: the signature is counted once the page says the host took the answer, since the passkey's
    # own counter moves inside the gesture
    expect(item.get_by_role("status").filter(has_text=ALLOWED)).to_be_visible(timeout=ANSWER_MS)
    assert passkey.signatures() == before + 1, "the passkey signed once for the allow"
    one.verdict(rid, "allow")       # what the host itself got, and not only what the page says

    # a no: no passkey is asked for, and the host's verdict is a no too
    says_no = "Read the notes beside the branch"
    rid_no = one.asks(_rid(), says_no, "cat notes.md")
    other = prompt_row(page, says_no)
    other.wait_for(timeout=PROMPT_SEC * 1000)
    before = passkey.signatures()
    prompt_button(other, "Deny").click()
    expect(other.get_by_role("status").filter(has_text=DENIED)).to_be_visible(timeout=ANSWER_MS)
    assert passkey.signatures() == before, "a no needs no signature"
    one.verdict(rid_no, "deny")
