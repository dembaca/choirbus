"""The trial run (#1810): carol signs in at the console through Keycloak's form and adds her first passkey
("Your Passkeys", RT-6.55 step 4), in headless Chromium with a virtual authenticator.

carol and not dana: dana's hosts belong to the smoke's rows 22 to 24 (seed.sh). The stack is thrown away after."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Error, Page
from smoke_common import CONSOLE
from steps import Authenticator, StepFailed, sign_in

PERSON = "carol"
DEVICE = "browser test"


def test_a_person_adds_a_passkey(page: Page, home: Callable[[str], str],
                                 screenshot: Callable[[Page, str], Path]) -> None:
    home(PERSON)
    authenticator = Authenticator(page)
    sign_in(page, PERSON)

    page.goto(f"{CONSOLE}/?view=homes")
    keys = page.get_by_role("region", name="Your Passkeys", exact=True)
    # the box waits for the person's anchor, which `/v1/me` may state only at its next read, 30 s later
    keys.wait_for(timeout=90_000)
    keys.get_by_role("button", name="Add passkey", exact=True).click()
    keys.get_by_label("Device name").fill(DEVICE)
    keys.get_by_role("button", name="Add passkey", exact=True).click()
    try:
        keys.get_by_role("button", name=f"Remove {DEVICE}", exact=True).wait_for()
    except Error:
        said = keys.get_by_role("status").all_inner_texts()
        raise StepFailed(f"the passkey is not on the list; the page says {said}") from None

    assert authenticator.relying_parties() == ["localhost"]
    screenshot(page, "passkey-added")
