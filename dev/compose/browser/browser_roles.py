"""The steering roles in the console (#1643, RT-6.70): the home's owner, frank, wishes by a click on an agent's card that it
review or coordinate, and signs whether the home has designated reviewers at all.

Two agents of his run in his home, scripted and without a model. A wish moves no role by itself where the home has a
coordinator: its host hands the wish to the agent (`role_wish`), and that one answers with a tool call. So the test acts
for the coordinator, with the calls its own event names; what the hosts do on their own from there on is the thing tested.

What this does not prove: that a model answers a wish; "No coordinator", where the reviewer's own host takes a wish without
anybody's call; a wish declined, lapsed or run out; the 8 hours until a role that ends is gone; more than one reviewer; an
agent of another person in the home; how the symbols look.

frank belongs to this test (seed.sh): the other people are near the login service's bound of logins, or must never have had
a passkey before."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

import pytest
from agents import coordinator_and_other
from playwright.sync_api import Locator, Page, expect
from smoke_common import CONSOLE
from steps import (
    COORDINATOR, NO_REVIEWERS, REFILL_MS, REVIEWER, REVIEWS, WEARS_CROWN, WITH_REVIEWERS, Authenticator, add_passkey,
    agent_row, agent_title, coordinator_switch, crown_pill, forget_signed_patterns, home_row, open_home, open_removal,
    others_home, passkey_listed, removal_button, removal_row, reviewers_option, reviewers_switch, role_button, role_symbol,
    save_button, save_with_passkey, sign_in,
)

if TYPE_CHECKING:
    from agents import BusAgent
    from playwright.sync_api import BrowserContext

PERSON = "frank"
MEMBER = "dana"
DEVICE = "roles test"
READ_MS = 75_000    # the page reads the settings and the agents every 30 s, and one read may be refused with a 429 (#1883)
STATED_MS = 90_000  # an agent states its home's switches with its presence, about once a minute


def _manage(page: Page, home: str) -> None:
    page.wait_for_timeout(REFILL_MS)
    page.goto(f"{CONSOLE}/?view=homes")
    open_home(page, home)
    passkey_listed(page, DEVICE)


def _card(page: Page, one: BusAgent) -> None:
    page.wait_for_timeout(REFILL_MS)
    page.goto(f"{CONSOLE}/?view=agents&agent={one.ident}")
    agent_title(page, one.ident).wait_for()


def _card_by_the_hosts_word(page: Page, one: BusAgent) -> None:
    """For five minutes the page trusts its own memory of what it signed. Without it a card's buttons can only follow what
    the home's agents state over the bus, which is also what the console's server goes by when a wish comes."""
    forget_signed_patterns(page)
    _card(page, one)


CLICK_MAKES = {REVIEWER: r"Click: .+ becomes reviewer( when .+ assigns it)?", COORDINATOR: r"Click: .+ becomes coordinator when .+ hands over"}
# a wish waits for the coordinator, or says why it cannot be carried out yet; either way until when, and how to take it back
WAITS = {REVIEWER: r"Waiting( for .+ to assign it|: [^,]+)?, until [^.]+\. Click to cancel",
         COORDINATOR: r"Waiting( for .+ to hand over|: [^,]+)?, until [^.]+\. Click to cancel"}
HELD = {REVIEWER: rf"{REVIEWS} ~?\S+\. Click to end the role", COORDINATOR: rf"{WEARS_CROWN} ~?\S+\. Click to end the role"}
REVIEW_ENDS = r"Finishes the review in hand, until .+"


def _says(button: Locator, words: str, tooltip: str, pressed: bool) -> None:
    """`words`: the button's own; `tooltip`: a pattern for the whole of it."""
    expect(button).to_have_text(re.compile(rf"^\s*{re.escape(words)}\s*$"), timeout=READ_MS)
    expect(button).to_have_attribute("title", re.compile(rf"^{tooltip}$"))
    expect(button).to_have_attribute("aria-pressed", "true" if pressed else "false")


def _save_reviewers(page: Page, home: str, reviewers: bool, passkey: Authenticator, pair: tuple[BusAgent, BusAgent]) -> None:
    """"Designated Reviewers" signed: one signature, and each agent's host checked it and says the same."""
    expect(reviewers_option(page, home, not reviewers)).to_have_attribute("aria-pressed", "true", timeout=READ_MS)
    before = passkey.signatures()
    reviewers_option(page, home, reviewers).click()
    expect(save_button(page, home)).to_be_enabled(timeout=READ_MS)
    save_with_passkey(page, home)
    expect(reviewers_option(page, home, reviewers)).to_have_attribute("aria-pressed", "true")
    assert passkey.signatures() == before + 1, "the passkey signed once"
    state = "designated" if reviewers else "none"
    for one in pair:
        said = one.info_until("pattern", lambda p: p.get("counts") is True and p.get("reviewers") == state)
        assert said.get("pattern") == "coordinator", "the switch that was not touched was signed as it stood"


def _removing_the_passkey_would_end_them(page: Page, home: str) -> None:
    page.wait_for_timeout(REFILL_MS)
    dialog = open_removal(page, DEVICE)
    expect(removal_row(dialog, home, WITH_REVIEWERS)).to_have_text([home, WITH_REVIEWERS, NO_REVIEWERS])
    removal_button(dialog, "Cancel").click()
    dialog.wait_for(state="detached")


def _told_of(holder: BusAgent, other: BusAgent, role: str, want: str) -> None:
    """The coordinator's host hands it the owner's wish, once."""
    holder.event("role_wish", lambda e: (e.get("agent"), e.get("role"), e.get("want")) == (other.ident, role, want))


def _assigns(holder: BusAgent, other: BusAgent, state: str) -> None:
    said = holder.call("coordinator", action="reviewer", agent=other.ident, state=state)
    assert isinstance(said, dict) and said.get("result") == "recorded", "the coordinator's role record is on the bus"


def _reviewer(page: Page, holder: BusAgent, other: BusAgent, look: Callable[[], None]) -> None:
    """Wanted, then active once the coordinator lists it, and ended by another click. `look`: while it is active."""
    button = role_button(page, REVIEWER)
    _says(button, "Make reviewer", CLICK_MAKES[REVIEWER], pressed=False)
    button.click()
    _told_of(holder, other, "reviewer", "on")           # the wish has left the page and reached the coordinator
    _card(page, other)      # loaded anew: until the card says otherwise, the page shows its own click
    _says(button, "Reviewer · pending", WAITS[REVIEWER], pressed=True)      # the wish alone made nobody a reviewer
    _assigns(holder, other, "on")
    other.event("role", lambda e: e.get("state") == "active")       # its host took the role from the record
    _says(button, REVIEWER, HELD[REVIEWER], pressed=True)
    look()

    page.wait_for_timeout(REFILL_MS)
    button.click()
    _told_of(holder, other, "reviewer", "end")
    _assigns(holder, other, "end")
    other.event("role", lambda e: e.get("state") == "ending")
    _card(page, other)      # loaded anew: until the card says otherwise, the page shows "ending" from its own click
    _says(button, "Reviewer · ending", REVIEW_ENDS, pressed=False)


def _coordinator(page: Page, holder: BusAgent, other: BusAgent) -> None:
    """The crown moves by the coordinator's own hand: the other's take, then the release to it (coordinator.md)."""
    button = role_button(page, COORDINATOR)
    _says(button, "Make coordinator", CLICK_MAKES[COORDINATOR], pressed=False)
    page.wait_for_timeout(REFILL_MS)
    button.click()
    _told_of(holder, other, "crown", "on")
    _card(page, other)      # loaded anew, as for the reviewer's wish
    _says(button, "Coordinator · pending", WAITS[COORDINATOR], pressed=True)
    assert not other.wears_crown(), "the wish alone moved no crown"
    other.call("coordinator", action="take")
    said = holder.call("coordinator", action="release", to=other.ident)
    assert isinstance(said, dict) and str(said.get("result")).startswith("released, handed to "), "the crown was handed over"
    assert coordinator_and_other((holder, other))[0] is other, "the crown is the second agent's"
    _says(button, COORDINATOR, HELD[COORDINATOR], pressed=True)
    expect(role_symbol(page, other.ident, WEARS_CROWN)).to_be_visible()
    expect(role_symbol(page, holder.ident, WEARS_CROWN)).to_have_count(0)
    # who coordinates does not review: the role that was ending is off, not only on its way
    _says(role_button(page, REVIEWER), "Make reviewer", CLICK_MAKES[REVIEWER], pressed=False)


def _everyones_rows(page: Page, home: str) -> None:
    """The list starts on "Mine", which holds no agent of another person, and under "Everyone" the groups start folded.
    The open card goes first: it lies over the right of the page."""
    page.get_by_role("complementary", name="Detail").get_by_role("button", name="Close the detail", exact=True).click()
    page.get_by_role("group", name="Scope", exact=True).get_by_role("button", name="Everyone", exact=True).click()
    head = page.get_by_role("region", name="Agents", exact=True).get_by_role("button") \
        .filter(has=page.get_by_title(re.compile(rf"^~?{re.escape(home)}$")))
    head.wait_for(timeout=READ_MS)
    if head.get_attribute("aria-expanded") != "true":
        head.click()


def _member_only_sees(page: Page, home: str, holder: BusAgent, other: BusAgent) -> None:
    """Of another person's home: who coordinates and who reviews, and nothing to click or to switch."""
    sign_in(page, MEMBER)
    _card(page, other)
    # in the open card, beside its name
    expect(page.get_by_role("complementary", name="Detail").get_by_role("img", name=re.compile(rf"^{REVIEWS} ~?\S+$"))) \
        .to_be_visible(timeout=READ_MS)
    for role in (COORDINATOR, REVIEWER):
        expect(role_button(page, role)).to_have_count(0)
    _everyones_rows(page, home)
    expect(role_symbol(page, other.ident, REVIEWS)).to_be_visible(timeout=READ_MS)
    expect(role_symbol(page, holder.ident, WEARS_CROWN)).to_be_visible()
    agent_row(page, holder.ident).click()
    agent_title(page, holder.ident).wait_for()
    expect(crown_pill(page, home)).to_be_visible()
    for role in (COORDINATOR, REVIEWER):
        expect(role_button(page, role)).to_have_count(0)
    page.wait_for_timeout(REFILL_MS)
    page.goto(f"{CONSOLE}/?view=homes")
    others_home(page, home, PERSON).wait_for(timeout=READ_MS)
    expect(home_row(page, home)).to_have_count(0)       # the row with "Edit" and the two switches is the owner's
    expect(coordinator_switch(page, home).or_(reviewers_switch(page, home))).to_have_count(0)


@pytest.mark.timeout(300)
def test_the_owner_wishes_who_reviews_and_who_coordinates(
        page: Page, new_context: Callable[..., BrowserContext], home: Callable[[str], str],
        no_passkeys: Callable[[str], None], agent_pair: Callable[[str, str], tuple[BusAgent, BusAgent]],
        member: Callable[[str, str, str], None]) -> None:
    here = home(PERSON)
    no_passkeys(PERSON)
    pair = agent_pair(PERSON, here)
    member(PERSON, here, MEMBER)
    passkey = Authenticator(page)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=homes")
    page.wait_for_timeout(REFILL_MS)
    add_passkey(page, DEVICE)
    for one in pair:
        one.pinned()
    holder, other = coordinator_and_other(pair)

    open_home(page, here)
    _save_reviewers(page, here, True, passkey, pair)
    _removing_the_passkey_would_end_them(page, here)
    _card_by_the_hosts_word(page, other)
    role_button(page, REVIEWER).wait_for(timeout=STATED_MS)

    _reviewer(page, holder, other, look=lambda: _member_only_sees(new_context().new_page(), here, holder, other))
    _coordinator(page, holder, other)

    _manage(page, here)
    _save_reviewers(page, here, False, passkey, pair)       # "Yes" stood there read back from the bus
    _card_by_the_hosts_word(page, other)
    role_button(page, COORDINATOR).wait_for(timeout=READ_MS)    # the card has read its home
    expect(role_button(page, REVIEWER)).to_have_count(0, timeout=STATED_MS)
