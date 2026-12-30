"""TEMPORARY (#1810): fails on purpose, to see what the public log and the artifact then hold."""

from __future__ import annotations

from collections.abc import Callable

import approve
from playwright.sync_api import BrowserContext, Page
from smoke_common import CONSOLE
from steps import sign_in


def test_fails_on_the_console(page: Page) -> None:
    sign_in(page, "carol")
    page.get_by_role("button", name="there is no such button").click(timeout=3_000)


def test_fails_on_keycloak_s_form(new_context: Callable[..., BrowserContext]) -> None:
    page = new_context().new_page()
    page.goto(f"{CONSOLE}/login")
    page.locator("input[name=password]").fill(approve.password("carol"))
    page.locator("#there-is-no-such-field").fill(approve.password("carol"), timeout=3_000)
