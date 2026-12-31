"""One person in two browsers (#1595, RT-6.52 step 1f): the Manage page reads the person's own signed settings back
from the bus, and says so where it cannot trust or read them.

How the passkey gets into the second browser: a virtual authenticator belongs to one page, so the test copies the
passkeys over (`Authenticator.share_with`), as a password manager that syncs them does. A further passkey of the second
browser's own would need a signature of the first one there, which that browser could not give either.

What this does not prove: a person's touch or their Cancel (the authenticator refuses in their place, and the page gets
the same error), the page's words in the seconds before it has read a newer setting, and a read that fails for a reason
of the console's or the bus's own.

bob, since the login service holds eight logins of a person at once and carol's other tests need most of hers
(`CB_AUTH_PERSON_MAX_LOGINS`; an ended one counts for 15 minutes more).
Either test may find a setting that the other signed with a passkey that is gone since (`foreign_ready`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from playwright.sync_api import Page, expect
from smoke_common import CONSOLE
from steps import (
    REFILL_MS, Authenticator, add_passkey, click_sign, count_sent, default_settings, fail_own_reading, foreign_level,
    foreign_level_of, foreign_ready, home_row, open_home, passkey_listed, remove_passkey, setting_says, sign_in,
    sign_picked, sign_removed, start_over, try_again,
)

if TYPE_CHECKING:
    from agents import BusAgent
    from playwright.sync_api import BrowserContext

PERSON = "bob"
DEVICE = "synced passkey"
NEXT_DEVICE = "next passkey"
LEVELS = ("Nobody", "People I approve", "Home members")
READ_MS = 75_000    # the page reads the settings every 30 s, and one read may be refused with a 429 (#1883)
REMOVED = "Passkey removed"
UNREAD = "Could not be read"
CANCELLED = "The gesture was cancelled."
DROPPED = "Approvals set in the other browser are dropped."


def _manage(page: Page) -> None:
    """The Manage page of the person, signed in now. Two page loads at once would use up what the login service takes."""
    sign_in(page, PERSON)
    page.wait_for_timeout(REFILL_MS)
    page.goto(f"{CONSOLE}/?view=homes")
    foreign_level(page, "Nobody").wait_for(timeout=60_000)      # the box waits for the person's anchor


def _stands(page: Page, level: str, timeout: float = 15_000) -> None:
    """The level for all homes is in force on the page, which knows it as the newest."""
    expect(foreign_level(page, level)).to_have_attribute("aria-pressed", "true", timeout=timeout)
    expect(foreign_level(page, level)).to_be_enabled()
    expect(start_over(page)).to_have_count(0)


def _locked(page: Page) -> None:
    """No level is shown as chosen, none can be picked, and nothing can be signed."""
    for level in LEVELS:
        expect(foreign_level(page, level)).to_be_disabled()
        expect(foreign_level(page, level)).to_have_attribute("aria-pressed", "false")
    for name in ("Sign", "Renew"):
        expect(default_settings(page).get_by_role("button", name=name, exact=True)).to_have_count(0)


def test_a_setting_signed_in_one_browser_is_read_and_changed_in_the_other(
        page: Page, new_context: Callable[..., BrowserContext], home: Callable[[str], str],
        no_passkeys: Callable[[str], None], agent: Callable[[str, str], BusAgent],
        agents_only_in: Callable[[str], None]) -> None:
    """The second browser's first reads fail by the test's own hand (`fail_own_reading`): "Could not be read" and
    "Try again" are proven of the page alone. What it shows after that came over the bus."""
    here = home(PERSON)
    agents_only_in(here)
    no_passkeys(PERSON)
    one = agent(PERSON, here)
    passkey = Authenticator(page)
    _manage(page)
    add_passkey(page, DEVICE)
    one.pinned()
    asks = foreign_ready(page)
    foreign_level(page, "Nobody").click()
    sign_picked(page, default_settings(page), asks)
    one.info_until("foreign_requests", lambda f: f.get("level") == "nobody")

    # a browser that never kept a setting: while it cannot read, it shows none and signs none
    second = new_context().new_page()
    second_passkey = Authenticator(second)
    passkey.share_with(second_passkey)
    fail_own_reading(second)
    _manage(second)
    passkey_listed(second, DEVICE)
    expect(setting_says(second, UNREAD)).to_be_visible(timeout=15_000)
    _locked(second)
    try_again(second).click()
    _stands(second, "Nobody", timeout=READ_MS)
    expect(setting_says(second, UNREAD)).to_have_count(0)

    # the second browser gives one home a level of its own, in the same record
    open_home(second, here)
    foreign_level_of(second, here).select_option("approved")
    before = second_passkey.signatures()
    sign_picked(second, home_row(second, here))
    assert second_passkey.signatures() == before + 1, "the passkey signed once in the second browser"
    changed = one.info_until("foreign_requests", lambda f: f.get("level") == "approved")

    # the first one, not loaded again, takes the newer record for its own
    open_home(page, here)
    expect(foreign_level_of(page, here)).to_have_value("approved", timeout=READ_MS)
    _stands(page, "Nobody")

    # and builds the next one on it: from its own older record the home would now get the new default
    foreign_level(page, "Home members").click()
    sign_picked(page, default_settings(page), asks=True)
    _stands(page, "Home members")
    said = one.info_until("foreign_requests", lambda f: str(f.get("until", "")) > str(changed.get("until", "")))
    assert said.get("level") == "approved", "the home keeps the level that the second browser gave it"


@pytest.mark.timeout(150)       # so that it may still begin after the others (conftest.py)
def test_after_the_passkey_is_gone_only_start_over_signs_anew(
        page: Page, new_context: Callable[..., BrowserContext], home: Callable[[str], str],
        no_passkeys: Callable[[str], None], agent: Callable[[str, str], BusAgent],
        agents_only_in: Callable[[str], None]) -> None:
    """A gesture that fails first, then a passkey replaced by another as a person does it: the new one is signed in by
    the old one, then the old one is removed, with nothing signed again before it (that way is in
    `browser_removing_a_passkey.py`). The newest setting on the bus is then one whose signature nobody can check any
    more. The first browser still has it and may sign it anew, the second one never had it."""
    here = home(PERSON)
    agents_only_in(here)
    no_passkeys(PERSON)
    one = agent(PERSON, here)
    passkey = Authenticator(page)
    sent = count_sent(page)
    _manage(page)
    add_passkey(page, DEVICE)
    one.pinned()
    asks = foreign_ready(page)

    foreign_level(page, "Nobody").click()
    before = passkey.signatures()
    passkey.refuse()
    click_sign(page, default_settings(page), asks)
    expect(setting_says(page, CANCELLED)).to_be_visible(timeout=30_000)
    assert passkey.signatures() == before, "the passkey signed nothing"
    assert sent() == 0, "the page sent nothing"
    assert one.info("foreign_requests").get("level") == "as-today", "the agent's host knows no setting"
    passkey.refuse(False)
    sign_picked(page, default_settings(page), asks)     # what was picked is still picked
    assert passkey.signatures() == before + 1, "the passkey signed once"
    assert sent() >= 1, "the page sent the setting where the test counts: so the 0 above says something"
    _stands(page, "Nobody")
    expect(setting_says(page, CANCELLED)).to_have_count(0)
    one.info_until("foreign_requests", lambda f: f.get("level") == "nobody")

    page.wait_for_timeout(REFILL_MS)
    add_passkey(page, NEXT_DEVICE)
    # the host must have seen both keys: it takes the new one for signatures by the word of the old one
    one.info_until("trust", lambda t: any(NEXT_DEVICE in pin.get("keys", []) for pin in t.get("pins", [])))
    page.wait_for_timeout(REFILL_MS)
    remove_passkey(page, DEVICE)
    expect(setting_says(page, REMOVED)).to_be_visible(timeout=READ_MS)
    _locked(page)
    expect(sign_removed(page)).to_be_enabled()
    expect(start_over(page)).to_have_count(0)

    # the same in a browser that never had a copy
    second = new_context().new_page()
    second_passkey = Authenticator(second)
    passkey.share_with(second_passkey)
    _manage(second)
    passkey_listed(second, NEXT_DEVICE)
    expect(setting_says(second, REMOVED)).to_be_visible(timeout=READ_MS)
    _locked(second)
    expect(sign_removed(second)).to_have_count(0)
    start_over(second).click()
    for level in LEVELS:
        expect(foreign_level(second, level)).to_have_attribute("aria-pressed", "false")
    foreign_level(second, "People I approve").click()
    before = second_passkey.signatures()
    sign_picked(second, default_settings(second), asks=True, says=DROPPED)
    assert second_passkey.signatures() == before + 1, "the passkey signed once in the second browser"
    _stands(second, "People I approve")
    expect(setting_says(second, REMOVED)).to_have_count(0)
    one.info_until("foreign_requests", lambda f: f.get("level") == "approved")
