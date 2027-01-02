"""The console's dialog before a passkey is removed (#1768, RT-6.55 step 5), with real passkeys of a virtual authenticator,
the browser's own locks and a real agent whose host judges what was signed.

What this does not prove:
- That a browser would refuse a passkey prompt that comes too late. Chromium asks for no click before
  `navigator.credentials.get`, Safari does. So the test reads what the browser holds of the person's click at that moment
  (`watch_gestures`), and that the page asked nothing of the console in between.
- Why the bus would refuse a setting. The login service tells the page the person's agents and the homes of a send's
  right from the same records that the right comes from, so in this stack the page knows of a home without the right before
  it sends there. The refusal in the first part is therefore made up in the browser: that part proves the page alone.
- That a setting signed again waits in a home without an agent until one comes (#1902): the dialog offers it, and the
  person here takes "Remove only".
- What the page that waited does once the lock is its own: it is closed before that.
- A person's touch or their Cancel, a login older than ten minutes, the last passkey, and the other kinds of settings
  ("Require Signed Approvals", "Accept tasks from").

One test and not several: once a person's key list was emptied, no key they add counts for approvals any more, and the
dialog then has other ways out. So dana must never have had a passkey before, she belongs to this file, and it runs once per
stack, as `browser_sign_settings.py` does for alice."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import pytest
from playwright.sync_api import Locator, Page, expect
from smoke_common import CONSOLE, HOME_CH
from steps import (
    A_COORDINATOR, NO_COORDINATOR, REFILL_MS, REMOVE_ONLY, Authenticator, add_passkey, box_says, coordinator_option,
    count_removals, count_sent, default_settings, ended_pattern, foreign_level, foreign_ready, hold_sends, open_home,
    open_removal, passkey_badge, passkey_listed, refuse_one_send, removal_button, removal_ended, removal_row,
    reviewers_option, save_with_passkey, setting_says, sign_and_remove, sign_ended_pattern, sign_in, sign_picked,
    sign_removed, wait_for_sign_locks, watch_gestures,
)

if TYPE_CHECKING:
    from agents import BusAgent

Gestures = Callable[[], list[dict[str, Any]]]

PERSON = "dana"
FIRST, SECOND, THIRD = "first phone", "second phone", "third phone"
LEVEL = "People I approve"      # not "Nobody", which a host may keep to also without its record
WITHOUT = "Anyone, without asking you"
READ_MS = 75_000    # the page reads the settings every 30 s, and one read may be refused with a 429 (#1883)
AT_ONCE_MS = 1000   # from the click to the question for the passkey; nothing but a digest lies between


def _manage(page: Page) -> None:
    page.wait_for_timeout(REFILL_MS)
    page.goto(f"{CONSOLE}/?view=homes")
    foreign_level(page, LEVEL).wait_for(timeout=60_000)     # the box waits for the person's anchor


def _knows_key(one: BusAgent, device: str) -> None:
    """The agent's host pins it. A further key counts there by the word of the one before, so that one must not go first."""
    one.info_until("trust", lambda t: any(device in pin.get("keys", []) for pin in t.get("pins", [])))


def _asked_at_once(gestures: Gestures, before: int) -> None:
    """One question for a passkey since then, and it came with the person's click."""
    assert len(gestures()) == before + 1, "the page asked for the passkey once"
    last = gestures()[-1]
    assert last["active"] is True, "the browser takes the question for the passkey as the person's own act"
    assert last["all"] > 0, "what the page asks of the console is counted at all"
    assert last["fetches"] == 0, "the page asked nothing of the console between the click and the passkey"
    assert last["ms"] is not None and last["ms"] < AT_ONCE_MS, "the passkey was asked for right after the click"


def _shows_what_ends(dialog: Locator, here: str) -> None:
    expect(removal_row(dialog, here, LEVEL)).to_have_text([here, LEVEL, WITHOUT])


def _a_refused_send_keeps_the_passkey(page: Page, passkey: Authenticator, here: str) -> None:
    """The refusal is the test's own: this part proves the page alone."""
    page.wait_for_timeout(REFILL_MS)
    dialog = open_removal(page, FIRST)
    _shows_what_ends(dialog, here)
    before, refused, removals = passkey.signatures(), refuse_one_send(page, here), count_removals(page)
    sign_and_remove(dialog, SECOND).click()
    expect(dialog.get_by_role("status", name="Signatures")).to_contain_text("not signed (The bus refused it", timeout=30_000)
    expect(removal_button(dialog, "Try again")).to_be_enabled()
    assert refused() == 1, "the send was refused"
    assert passkey.signatures() == before + 1, "the passkey that stays signed once"
    assert removals() == 0, "the page asked for no removal after a refused send"
    removal_button(dialog, "Cancel").click()
    dialog.wait_for(state="detached")
    expect(passkey_badge(page, FIRST)).to_be_visible()


def _signed_again_then_removed(page: Page, passkey: Authenticator, gestures: Gestures, here: str) -> None:
    """The main path, while a second page of the same person wants to remove the same passkey. The first one's send is held
    on its way, so that the second one comes in the middle: it must wait, or it would remove the passkey before the
    setting is signed anew."""
    other = page.context.new_page()
    _manage(other)
    passkey_listed(other, FIRST)
    page.wait_for_timeout(REFILL_MS)
    dialog, others = open_removal(page, FIRST), open_removal(other, FIRST)
    _shows_what_ends(dialog, here)
    _shows_what_ends(others, here)
    page.wait_for_timeout(REFILL_MS)

    before, asked = passkey.signatures(), len(gestures())
    removals, others_removals = count_removals(page), count_removals(other)
    release = hold_sends(page)
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/v1/trust/send"), timeout=30_000):
        sign_and_remove(dialog, SECOND).click()
    wait_for_sign_locks(other, held=1, waiting=0)
    removal_button(others, REMOVE_ONLY).click()
    wait_for_sign_locks(other, held=1, waiting=1)
    page.wait_for_timeout(REFILL_MS)    # the page reads everything anew after this; and the second one has time to go wrong
    assert (removals(), others_removals()) == (0, 0), "no page removes the passkey while the other one signs"
    # The one that waits would come next and remove it. It goes, so that the page that signed has to do that itself.
    other.close()
    wait_for_sign_locks(page, held=1, waiting=0)
    assert release() == 1, "one setting was on its way"
    removal_ended(page, dialog)
    assert removals() == 1, "the page that signed removed the passkey, once"
    assert others_removals() == 0, "the page that waited removed nothing"
    assert passkey.signatures() == before + 1, "the passkey that stays signed once"
    _asked_at_once(gestures, asked)
    wait_for_sign_locks(page, held=0, waiting=0)


def _host_counts_the_new_signature(one: BusAgent, until: object) -> None:
    """Without it the host would name the setting as ended with the removed passkey, and fall back to today's rule."""
    def none_ended(trust: dict[str, Any]) -> bool:
        gone = (trust.get("keys") or {}).get("removed") or []
        return len(gone) == 1 and gone[0].get("stopped_counting") == []

    # The key list and the setting reach the host on two ways, so the list may come first. An empty one is no "not looked
    # yet": the host notes a setting's record before it counts it (natsbus._take_trust_object), it counted the old one
    # above, and names it here until the new one has come.
    one.info_until("trust", none_ended)
    said = one.info_until("foreign_requests", lambda f: f.get("level") == "approved")
    assert said.get("until") == until, "the setting signed anew ends when the old one would have"


def _the_switches_say_what_ended(page: Page, here: str) -> None:
    """In the home's row: its record ended with the passkey. Nothing can be read back, so neither side is pressed,
    and it can be signed anew only once an agent of hers runs there. "Remove" stands outside the row, so that click
    closed it (RT-6.50 step 10): it is opened again."""
    page.wait_for_timeout(REFILL_MS)
    open_home(page, here)
    expect(ended_pattern(page, here, NO_COORDINATOR)).to_be_visible(timeout=READ_MS)
    expect(sign_ended_pattern(page, here, NO_COORDINATOR)).to_be_disabled(timeout=READ_MS)
    for option in (coordinator_option, reviewers_option):
        for side in (True, False):
            expect(option(page, here, side)).to_have_attribute("aria-pressed", "false")


def _only_removal_is_left(page: Page, passkey: Authenticator, gestures: Gestures, here: str) -> None:
    """No agent of the person's runs in any home of theirs. The switch cannot be signed again then, and the dialog says so
    before a click. The foreign requests' setting can: it waits in an open home for an agent (#1902), so the dialog offers
    to sign it. The person takes "Remove only" all the same, and after it the page speaks of no signature."""
    page.wait_for_timeout(REFILL_MS)
    dialog = open_removal(page, SECOND)
    _shows_what_ends(dialog, here)
    expect(removal_row(dialog, here, NO_COORDINATOR)).to_have_text([here, NO_COORDINATOR, A_COORDINATOR])
    expect(dialog.get_by_text(f"No agent of yours runs in {here}: not signed again.", exact=True)).to_be_visible()
    expect(dialog.get_by_text("No agent of yours runs in any home")).to_have_count(0)
    expect(dialog.get_by_text("1 signature", exact=True)).to_be_visible()     # the foreign requests' alone
    expect(dialog.get_by_role("button")).to_have_text(["Cancel", "Remove only", f"Sign with “{THIRD}” & remove"])
    page.wait_for_timeout(REFILL_MS)

    before, asked, sent, removals = passkey.signatures(), len(gestures()), count_sent(page), count_removals(page)
    removal_button(dialog, "Remove only").click()
    removal_ended(page, dialog)
    passkey_badge(page, SECOND).wait_for(state="detached")
    expect(setting_says(page, "Key removed.")).to_be_visible()
    expect(setting_says(page, "Passkey removed")).to_be_visible(timeout=READ_MS)
    expect(sign_removed(page)).to_be_visible()
    expect(foreign_level(page, LEVEL)).to_have_attribute("aria-pressed", "false")
    assert [text for text in box_says(page) if re.search(r"\bsigned\b", text, re.IGNORECASE)] == [], \
        "the page speaks of no signature"
    expect(page.get_by_role("dialog").or_(page.get_by_role("alertdialog"))).to_have_count(0)
    assert (passkey.signatures(), len(gestures()), sent()) == (before, asked, 0), "nothing was signed or sent"
    assert removals() == 1, "the page removed the passkey, and by a request that the zeros above would have counted"
    _the_switches_say_what_ended(page, here)


@pytest.mark.timeout(240)
def test_what_a_passkey_signed_is_signed_again_before_it_goes(
        page: Page, home: Callable[[str], str], no_passkeys: Callable[[str], None],
        agent: Callable[[str, str], BusAgent], one_refusal_in: Callable[[str], None]) -> None:
    here = home(PERSON)
    no_passkeys(PERSON)
    one = agent(PERSON, here)
    passkey, gestures = Authenticator(page), watch_gestures(page)
    sign_in(page, PERSON)
    _manage(page)
    add_passkey(page, FIRST)
    one.pinned()
    asks = foreign_ready(page)
    foreign_level(page, LEVEL).click()
    sign_picked(page, default_settings(page), asks)
    until = one.info_until("foreign_requests", lambda f: f.get("level") == "approved").get("until")
    assert until, "the setting has an end"
    page.wait_for_timeout(REFILL_MS)
    add_passkey(page, SECOND)       # signed in by the first one
    _knows_key(one, SECOND)

    one_refusal_in(here)
    _a_refused_send_keeps_the_passkey(page, passkey, here)
    _signed_again_then_removed(page, passkey, gestures, here)
    _host_counts_the_new_signature(one, until)

    # loaded anew: what the page shows now came from the console and the bus
    _manage(page)
    passkey_listed(page, SECOND)
    expect(passkey_badge(page, FIRST)).to_have_count(0)
    expect(foreign_level(page, LEVEL)).to_have_attribute("aria-pressed", "true", timeout=READ_MS)

    page.wait_for_timeout(REFILL_MS)
    add_passkey(page, THIRD)
    _knows_key(one, THIRD)
    open_home(page, here)
    coordinator_option(page, here, coordinator=False).click()
    save_with_passkey(page, here)
    one.info_until("pattern", lambda p: p.get("counts") is True and p.get("pattern") == "ad-hoc")
    one.move(HOME_CH)       # a public home of the seed's, not one of dana's
    _only_removal_is_left(page, passkey, gestures, here)
