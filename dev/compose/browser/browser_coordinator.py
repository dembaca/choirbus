"""Who coordinates an own home: the switch "Designated Coordinator: Yes / No" (#807, RT-6.62) and "Accept tasks from" (#1383,
RT-6.26). carol signs both with her passkey in the browser, and her agent's host takes the records. Before that agent runs
the home says so and the switch cannot be saved (#1812).

One test and not several: a further one would need a login of carol's and an agent's start more, and there is room for
neither (README.md, conftest.py).

What this does not prove: what it looks like; that a task from the other home's coordinator then arrives as carol's; a
mandate's end by its date; the page's words when only one of its two steps goes through."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING

from playwright.sync_api import Page, expect
from smoke_common import BRIDGE, CONSOLE
from smoke_rows_console import bridge_signer
from steps import (
    NOT_SIGNED, REFILL_MS, Authenticator, add_passkey, coordination, coordinator_option, forget_signed_patterns, no_agent_note,
    open_home, passkey_listed, save_button, save_tasks_button, save_tasks_from, save_with_passkey, sign_in, tasks_from,
)

if TYPE_CHECKING:
    from agents import BusAgent

PERSON = "carol"
DEVICE = "coordinator test"
AGENTS_MS = 75_000  # the page reads the person's agents every 30 s, and one read may be refused with a 429 (#1883)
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


def _nothing_can_be_saved_yet(page: Page, home: str) -> None:
    """The home says that no agent of hers runs there, and the switch's pick cannot be signed for that reason."""
    expect(no_agent_note(page, home)).to_be_visible(timeout=AGENTS_MS)
    coordinator_option(page, home, False).click()
    expect(save_button(page, home)).to_be_disabled()
    expect(save_button(page, home)).to_have_attribute("title", re.compile("^No agent of yours runs here"))


def _tasks_from_another_home(page: Page, home: str, other: str, one: BusAgent, authenticator: Authenticator) -> None:
    """The host's word is `source`: "person" is carol's own signed record and nothing else. The login service's entry, which
    the page writes too and the bridge signs, would be "registrar", and counts nothing once the host pins her key. The host
    does take the other home's id from it, so both steps of the page have to be sound."""
    before = authenticator.signatures()
    page.wait_for_timeout(REFILL_MS)
    save_tasks_from(page, home, other)
    said = one.info_until("mandate", lambda m: m.get("source") == "person")
    assert said.get("role") == f"coordinator of ~{other}", "the host takes tasks from the home that was signed"

    page.wait_for_timeout(REFILL_MS)
    page.reload()
    open_home(page, home)
    passkey_listed(page, DEVICE)
    _stands(page, home, coordinator=True)
    expect(tasks_from(page, home)).to_have_value(other)
    expect(coordination(page, home).get_by_text(NOT_SIGNED)).to_have_count(0)
    said = one.info_until("mandate", lambda m: m.get("source") == "person")     # the load has not changed what counts
    assert said.get("role") == f"coordinator of ~{other}", "the host still takes tasks from the signed home after the load"

    page.wait_for_timeout(REFILL_MS)
    save_tasks_from(page, home, "")
    # not just none: the host names her own signed end as the reason
    one.info_until("mandate", lambda m: "role" not in m and str(m.get("why")).startswith("the owner ended the mandate"))
    expect(tasks_from(page, home)).to_have_value("")
    expect(save_tasks_button(page, home)).to_be_disabled()      # nothing is left to end
    assert authenticator.signatures() == before + 2, "the passkey signed once for the mandate and once for its end"


def test_who_coordinates_a_home(page: Page, home: Callable[[str], str], no_passkeys: Callable[[str], None],
                                agent: Callable[..., BusAgent]) -> None:
    here, other = home(PERSON), home(PERSON)
    no_passkeys(PERSON)
    authenticator = Authenticator(page)
    # signed at once after the login: ten minutes later the page would open a pop-up for a fresh one (freshLogin.ts)
    sign_in(page, PERSON)
    page.wait_for_timeout(REFILL_MS)    # a list of keys refused here is never read again (#1883)
    page.goto(f"{CONSOLE}/?view=homes")
    page.wait_for_timeout(REFILL_MS)    # two homes made and the key list emptied right before
    add_passkey(page, DEVICE)
    open_home(page, here)
    _stands(page, here, coordinator=True)
    _nothing_can_be_saved_yet(page, here)

    # its host may read the bridge's records, as one that a console sets up does: there it finds the other home's id
    one = agent(PERSON, here, CB_RECORD_SIGNERS=bridge_signer(), CB_RECORDS_URL=BRIDGE)
    one.pinned()
    expect(save_button(page, here)).to_be_enabled(timeout=AGENTS_MS)    # the page was not loaded again
    expect(no_agent_note(page, here)).to_have_count(0)
    _save(page, here, False, authenticator)
    # not only the page: the agent's host checked the signature against carol's key, and acts on the record
    said = one.info_until("pattern", lambda p: p.get("counts") is True)
    assert (said.get("pattern"), said.get("effect")) == ("ad-hoc", "no crown"), "the agent has no crown under the pattern that counts"

    page.reload()
    open_home(page, here)
    _stands(page, here, coordinator=False)

    # For five minutes the page trusts its own memory of what it signed. Without it the switch shows carol's own signed
    # record as it is read back from the bus (RT-6.70 step 8), and presses neither side while it cannot be read.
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
    _tasks_from_another_home(page, here, other, one, authenticator)     # it also loads the page again and looks at the switch
