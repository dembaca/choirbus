"""Settings made without a passkey, then signed with the first one through "Sign N settings" (#1595, RT-6.64).

"Later" in that dialog (#1810): it holds for the one tab. The two settings stay due behind it, a second tab of the same
person neither shows the dialog by itself nor has them signed, and its own "Sign" opens the same two rows.


What this does not prove: a gesture cancelled or refused on the way ("Continue", "Try again"), the pop-up of a login
older than ten minutes, a setting's end, and what a followed task or a held request then does. The virtual authenticator
answers by itself, so nothing here is about a person's touch."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from playwright.sync_api import Page, expect
from smoke_common import CONSOLE
from steps import (
    NOT_SIGNED, REFILL_MS, Authenticator, add_member, add_passkey, default_settings, foreign_level, later, others_home,
    passkey_listed, save_follow_unsigned, save_foreign_unsigned, sign_in, sign_settings,
)

if TYPE_CHECKING:
    from agents import BusAgent

# Unsigned settings are only for a person who never had a passkey, a removed one included. So alice gets one here for
# the first time in the stack's life, no other test may give her one, and this test runs once per stack.
PERSON = "alice"
OWNER = "bob"
DEVICE = "first passkey"
COUNTS_UNSIGNED = "not signed: no passkey yet"      # the host's words on a record that counts without a signature


def test_the_first_passkey_signs_the_unsigned_settings(page: Page, home: Callable[[str], str],
                                                       agent: Callable[[str, str], BusAgent]) -> None:
    here = home(OWNER)
    add_member(OWNER, here, PERSON)
    one = agent(PERSON, here)       # alice's agent in bob's home: both settings are about it
    authenticator = Authenticator(page)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=homes")
    foreign_level(page, "Nobody").wait_for(timeout=90_000)
    page.wait_for_timeout(REFILL_MS)

    save_foreign_unsigned(page, "Nobody")
    page.wait_for_timeout(REFILL_MS)
    save_follow_unsigned(page, here, OWNER)
    assert authenticator.relying_parties() == [], "there is no passkey that could have signed"
    expect(default_settings(page).get_by_text(NOT_SIGNED).first).to_be_visible()
    # the host takes both without a signature, and says so
    said = one.info_until("foreign_requests", lambda f: f.get("level") == "nobody")
    assert said.get("unsigned") == COUNTS_UNSIGNED, "the host takes the setting for who may ask unsigned, and says so"
    said = one.info_until("follow", lambda f: f.get("home") == here)
    assert said.get("unsigned") == COUNTS_UNSIGNED, "the host takes the setting for the followed home unsigned, and says so"

    page.wait_for_timeout(REFILL_MS)
    add_passkey(page, DEVICE)
    # "Later" is this tab's alone: the dialog comes after the first passkey, a no in it signs nothing, and the two
    # settings stay due behind it
    page.get_by_role("dialog", name="Sign 2 settings", exact=True).wait_for(timeout=60_000)
    before = authenticator.signatures()
    later(page)
    assert authenticator.signatures() == before, "the passkey signed nothing after Later"
    expect(page.get_by_text(NOT_SIGNED).first).to_be_visible()

    # a second tab of hers: no dialog comes by itself, the settings are still due there, and its own "Sign" opens them
    page.wait_for_timeout(REFILL_MS)    # the login service takes few requests of one person in a short time (#1883)
    again = page.context.new_page()     # a second tab of the same browser: no second login, and no new cookie
    again.goto(f"{CONSOLE}/?view=homes")
    foreign_level(again, "Nobody").wait_for(timeout=90_000)
    again.wait_for_timeout(2_000)       # "never by itself on a later visit" (useSignAll.ts)
    expect(again.get_by_role("dialog")).to_have_count(0)
    # the box says that a setting is unsigned, and its own "Sign" opens the rows the page has read: two of them, which
    # is what "Later" left behind in this tab. The dialog's name is the count — a page that read one setting of the two
    # says "Sign 1 setting", and that is the whole point of this tab
    expect(again.get_by_text(NOT_SIGNED).first).to_be_visible()
    default_settings(again).get_by_role("button", name="Sign", exact=True).click()
    expect(again.get_by_role("dialog", name="Sign 2 settings", exact=True)).to_be_visible(timeout=30_000)
    later(again)
    again.close()       # the tab goes: what it deferred goes with it

    # and the first tab signs them, from its own box: Later left nothing signed and nothing closed
    page.wait_for_timeout(REFILL_MS)
    default_settings(page).get_by_role("button", name="Sign", exact=True).click()
    page.wait_for_timeout(REFILL_MS)
    sign_settings(page, 2)
    assert authenticator.signatures() == before + 2, "the passkey signed once for each setting"

    # the host pins the key and then takes the signed records: an unsigned one counts no more, or says that it is one
    one.pinned()
    said = one.info_until("foreign_requests", lambda f: f.get("level") == "nobody" and "unsigned" not in f)
    assert said.get("until"), "the signed setting has an end"
    one.info_until("follow", lambda f: f.get("home") == here and "unsigned" not in f)

    page.wait_for_timeout(REFILL_MS)
    page.reload()
    passkey_listed(page, DEVICE)
    expect(foreign_level(page, "Nobody")).to_have_attribute("aria-pressed", "true")
    expect(others_home(page, here, OWNER)).to_be_visible()
    expect(page.get_by_text(NOT_SIGNED)).to_have_count(0)
    expect(default_settings(page).get_by_role("button", name="Sign", exact=True)).to_have_count(0)
