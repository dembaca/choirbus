"""Closing a home with the console open (#1803, RT-6.50 step 8): the asks of the other homes go on. Before the fix the
login's reader of the ask cards went with the closed home, and until the login's next credential no card came: the
page then rightly held every yes back (#1771)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from playwright.sync_api import Page, expect
from smoke_common import CONSOLE, authd_log
from steps import (
    Authenticator, add_passkey, answer_button, home_row, is_retired, remove_home, show_view, sign_in, terminal_line,
    unfold_ask,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "carol"

# How long "go" may take from the moment the agent has asked. The page reads the asks when the agent's record
# changes and else every 30 s, and the record may arrive just before the card: then the next read has it. So a
# sound console needs up to 30 s and a little; without the card the wait lasts until the login's next credential,
# which comes ten minutes after the last one (RENEW_SEC in nats_read.py). The test also checks that none came.
GO_WITHIN_SEC = 45
SWEEP_SEC = 12      # the login service ends the closed home's readers in the background, within 10 s


def _credentials_of(person: str, since: str) -> int:
    """How many credentials the login service gave `person`'s console logins since then. The log's lines are
    counted here and shown nowhere."""
    count = 0
    for line in authd_log(since).splitlines():
        try:
            said = json.loads(line)
        except ValueError:
            continue
        count += (said.get("event") == "issued" and said.get("path") == "person-member"
                  and str(said.get("person", "")).startswith(f"person-{person}"))
    return count


def test_an_ask_can_be_answered_after_another_home_was_closed(page: Page, home: Callable[[str], str],
                                                              no_passkeys: Callable[[str], None],
                                                              agent: Callable[[str, str], BusAgent]) -> None:
    began = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    closing, staying = home(PERSON), home(PERSON)
    no_passkeys(PERSON)
    # Before the sign-in: the login's one reader then names both homes from its start, and no early renewal for a
    # new home (early.py) makes it anew meanwhile.
    one = agent(PERSON, staying)
    Authenticator(page)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=homes")
    add_passkey(page, "closing test")
    one.pinned()
    assert _credentials_of(PERSON, began) > 0, "the login service's log names the credentials it gives"
    page.evaluate("window.sameLoad = true")

    # both homes open: the cards come
    ask, need = one.ask_to_merge(1)
    show_view(page, "asks")
    expect(answer_button(unfold_ask(page, need), "go")).to_be_enabled(timeout=GO_WITHIN_SEC * 1000)
    one.call("resolve_ask", post_id=ask)

    show_view(page, "homes")
    expect(home_row(page, staying)).to_be_visible()
    remove_home(page, closing)
    closed = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert is_retired(PERSON, closing)
    page.wait_for_timeout(SWEEP_SEC * 1000)

    show_view(page, "asks")
    ask, need = one.ask_to_merge(2)
    asked = time.monotonic()
    item = unfold_ask(page, need)
    go = answer_button(item, "go")
    expect(go).to_be_enabled(timeout=max(1.0, GO_WITHIN_SEC - (time.monotonic() - asked)) * 1000)
    print(f"after the other home was closed, go was enabled {time.monotonic() - asked:.1f} s after the ask")
    expect(terminal_line(item)).to_have_count(0)
    assert _credentials_of(PERSON, closed) == 0, "no new credential meanwhile: it would have brought the card too"
    assert page.evaluate("window.sameLoad") is True, "the page was not loaded again"
