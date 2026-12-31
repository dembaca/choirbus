"""Closing a home with the console open (#1803, RT-6.50 step 8): the asks of the other homes go on. Before the fix the
login's reader of the ask cards went with the closed home, and until the login's next credential no card came: the
page then rightly held every yes back (#1771)."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from playwright.sync_api import Page, expect
from smoke_common import CONSOLE
from steps import (
    Authenticator, add_passkey, answer_button, home_row, is_retired, logins_since, new_logins, new_session, remove_home,
    show_view, sign_in, terminal_line, unfold_ask,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "carol"

# How long "go" may take from the moment the agent has asked. The page reads the asks when the agent's record
# changes and else every 30 s, and the record may arrive just before the card: then the next read has it. So a
# sound console needs up to 30 s and a little; without the card the wait lasts until the login's next credential,
# which comes ten minutes after the last one (RENEW_SEC in nats_read.py). The test also checks that none came.
GO_WITHIN_SEC = 45
EVER = "2000-01-01T00:00:00Z"
SWEEP_SEC = 12      # the login service ends the closed home's readers in the background, within 10 s


def test_an_ask_can_be_answered_after_another_home_was_closed(page: Page, home: Callable[[str], str],
                                                              no_passkeys: Callable[[str], None],
                                                              agent: Callable[[str, str], BusAgent]) -> None:
    new_session(PERSON)     # it asks below whether the home is closed, and must not log in anew for that
    closing, staying = home(PERSON), home(PERSON)
    no_passkeys(PERSON)
    # Before the sign-in: the login's one reader then names both homes from its start, and no early renewal for a
    # new home (early.py) makes it anew meanwhile.
    one = agent(PERSON, staying)
    others = logins_since(EVER, PERSON)     # carol's logins that are not this page's
    Authenticator(page)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=homes")
    add_passkey(page, "closing test")
    one.pinned()
    came = new_logins(EVER, PERSON, others)
    assert came > 0, "the login service's log names the credentials it gives"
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
    assert is_retired(PERSON, closing), "the login service says that the home is retired"
    page.wait_for_timeout(SWEEP_SEC * 1000)

    show_view(page, "asks")
    ask, need = one.ask_to_merge(2)
    asked = time.monotonic()
    item = unfold_ask(page, need)
    go = answer_button(item, "go")
    expect(go).to_be_enabled(timeout=max(1.0, GO_WITHIN_SEC - (time.monotonic() - asked)) * 1000)
    took = time.monotonic() - asked
    print(f"after the other home was closed, go was enabled {took:.1f} s after the ask")
    # the wait above is never under a second, also once unfolding the ask has used up the time
    assert took <= GO_WITHIN_SEC, "go was offered later than GO_WITHIN_SEC after the ask"
    expect(terminal_line(item)).to_have_count(0)
    came = new_logins(closed, PERSON, others)
    assert came == 0, "no new credential meanwhile: it would have brought the card too"
    assert page.evaluate("window.sameLoad") is True, "the page was not loaded again"
