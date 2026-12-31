"""The switch "Coordinator / No coordinator" of an own home (#807, RT-6.62): carol signs it with her passkey in the
browser, and her agent's host takes the record. What it looks like is not tested here."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from playwright.sync_api import Page, expect
from smoke_common import CONSOLE
from steps import (
    REFILL_MS, Authenticator, add_passkey, coordinator_option, forget_signed_patterns, open_home, passkey_listed, save_button,
    save_with_passkey, sign_in,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "carol"
DEVICE = "coordinator test"
STATED_MS = 90_000  # an agent states its home's pattern with its presence, about once a minute


def _stands(page: Page, home: str, coordinator: bool, timeout: float = 15_000) -> None:
    """The switch shows this side, and there is nothing to save: it is what stands, not a pick."""
    expect(coordinator_option(page, home, coordinator)).to_have_attribute("aria-pressed", "true", timeout=timeout)
    expect(coordinator_option(page, home, not coordinator)).to_have_attribute("aria-pressed", "false")
    expect(save_button(page, home)).to_have_count(0)


def _save(page: Page, home: str, coordinator: bool, authenticator: Authenticator) -> None:
    passkey_listed(page, DEVICE)
    before = authenticator.signatures()
    coordinator_option(page, home, coordinator).click()
    save_with_passkey(page, home)
    _stands(page, home, coordinator)
    assert authenticator.signatures() == before + 1, "the passkey signed once"


def test_a_home_without_a_coordinator_and_back(page: Page, home: Callable[[str], str],
                                               no_passkeys: Callable[[str], None],
                                               agent: Callable[[str, str], BusAgent]) -> None:
    here = home(PERSON)
    no_passkeys(PERSON)
    one = agent(PERSON, here)
    authenticator = Authenticator(page)
    # signed at once after the login: ten minutes later the page would open a pop-up for a fresh one (freshLogin.ts)
    sign_in(page, PERSON)
    page.goto(f"{CONSOLE}/?view=homes")
    add_passkey(page, DEVICE)
    one.pinned()

    open_home(page, here)
    _stands(page, here, coordinator=True)
    _save(page, here, False, authenticator)
    # not only the page: the agent's host checked the signature against carol's key, and acts on the record
    said = one.info_until("pattern", lambda p: p.get("counts") is True)
    assert (said.get("pattern"), said.get("effect")) == ("ad-hoc", "no crown"), "the agent has no crown under the pattern that counts"

    page.reload()
    open_home(page, here)
    _stands(page, here, coordinator=False)

    # For five minutes the page trusts its own memory of what it signed. Without it the switch can only show what
    # the home's agent states over the bus.
    forget_signed_patterns(page)
    # A second load right after the first gets a 429 for the key list, which the page does not read again: nothing on
    # it can be signed then.
    page.wait_for_timeout(REFILL_MS)
    page.reload()
    open_home(page, here)
    _stands(page, here, coordinator=False, timeout=STATED_MS)

    _save(page, here, True, authenticator)
    said = one.info_until("pattern", lambda p: p.get("counts") is True and p.get("pattern") == "coordinator")
    assert said.get("effect") == "none", "the pattern with a coordinator changes nothing for the agent"
    page.reload()
    open_home(page, here)
    _stands(page, here, coordinator=True)
