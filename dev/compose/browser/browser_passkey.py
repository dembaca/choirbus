"""carol signs in at the console through Keycloak's form and adds her first passkey ("Your Passkeys", RT-6.55
step 4), in headless Chromium with a virtual authenticator (#1810).

carol and not dana: dana's hosts belong to the smoke's rows 22 to 24 (seed.sh). The stack is thrown away after."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from playwright.sync_api import Page
from smoke_common import CONSOLE
from steps import Authenticator, add_passkey, sign_in

PERSON = "carol"


def test_a_person_adds_a_passkey(page: Page, home: Callable[[str], str], no_passkeys: Callable[[str], None],
                                 screenshot: Callable[[Page, str], Path]) -> None:
    home(PERSON)
    no_passkeys(PERSON)
    authenticator = Authenticator(page)
    sign_in(page, PERSON)

    page.goto(f"{CONSOLE}/?view=homes")
    add_passkey(page, "browser test")

    assert authenticator.relying_parties() == ["localhost"]
    screenshot(page, "passkey-added")
    # ON PURPOSE, reverted by the next commit: what does the public log show of a failure?
    page.get_by_role("button", name="Remove a passkey that is not there", exact=True).wait_for(timeout=5_000)
