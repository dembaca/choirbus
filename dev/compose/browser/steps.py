"""What a person does at the console in a real browser (#1810): sign in through Keycloak's form, hold a passkey,
have a home. The stack's addresses, passwords and its own requests come from `smoke_common` and `approve`."""

from __future__ import annotations

import time
import urllib.error
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import approve
from playwright.sync_api import Error, Page
from scrub import place, scrub
from smoke_common import CONSOLE, ISSUER, console_browser, homes_act, homes_list

SCREENSHOTS = Path(__file__).resolve().parent / "screenshots"
KEYCLOAK_HOST = urlsplit(ISSUER).hostname
COOKIES_REFUSED = "KEYCLOAK'S SECURE COOKIES OVER HTTP WERE NOT KEPT"


class StepFailed(AssertionError):
    """A step that did not come to its end; the text holds no secret and no address with a query."""


# --- the stack ------------------------------------------------------------------------

def _login_answers() -> bool:
    """The console's `/login` leads to Keycloak's form (it answers 503 until it has the issuer's endpoints)."""
    try:
        status, url, _page = approve._Browser().go("GET", f"{CONSOLE}/login")  # noqa: SLF001 - the stack's own helper
    except (urllib.error.URLError, OSError):
        return False
    return status == 200 and url.startswith(ISSUER)


def wait_for_console(timeout: float = 120) -> None:
    """seed.sh ends with a restart of the console."""
    end = time.monotonic() + timeout
    while not _login_answers():
        if time.monotonic() > end:
            raise StepFailed(f"the console's /login did not lead to Keycloak within {timeout:.0f} s")
        time.sleep(2)


def make_home(user: str, name: str, timeout: float = 60) -> str:
    """A home of `user`'s own, by the request of the console's Manage page: only a person with a home has the
    box "Your Passkeys" there. In a session of its own, not the browser's."""
    session = console_browser(user)
    end = time.monotonic() + timeout
    while (status := homes_list(session)[0]) != 200:
        if time.monotonic() > end:
            raise StepFailed(f"GET /v1/homes still answers {user} with {status} after {timeout:.0f} s")
        time.sleep(2)
    status, body = homes_act(session, {"act": "create", "name": name, "bridges": ["mattermost"],
                                       "purpose": "browser test"})
    if status != 201:
        raise StepFailed(f"{user} could not make the home {name}: {status} {scrub(str(body)[:300])}")
    return name


# --- the browser -----------------------------------------------------------------------

def _keycloak_cookies(page: Page) -> list[str]:
    """The names of the cookies the browser holds of Keycloak, and whether each is Secure: never a value.
    All are read and picked by host here, since Playwright leaves Secure ones out for http://127.0.0.1."""
    return [f"{c['name']}{' (Secure)' if c['secure'] else ''}" for c in page.context.cookies()
            if c["domain"].lstrip(".") == KEYCLOAK_HOST]


def _login_trouble(page: Page, text: str) -> StepFailed:
    text = " ".join(scrub(text).split())[:300]
    if "cookie" in text.lower():
        return StepFailed(f"{COOKIES_REFUSED}: Keycloak says {text!r}; the browser holds {_keycloak_cookies(page)}")
    return StepFailed(f"Keycloak did not sign the person in: {text!r}, at {place(page.url)}")


def sign_in(page: Page, user: str) -> None:
    """`user` signs in at the console through Keycloak's form, as a person does."""
    page.goto(f"{CONSOLE}/login")
    name = page.locator("input[name=username]")
    try:
        name.wait_for()
    except Error:
        raise StepFailed(f"no login form of Keycloak: the browser is at {place(page.url)}") from None
    cookies = _keycloak_cookies(page)
    print(f"Keycloak's cookies in the browser: {', '.join(cookies) or 'none'}")
    if not cookies:
        raise StepFailed(f"{COOKIES_REFUSED}: the login page is open and the browser holds none")
    name.fill(user)
    try:
        page.locator("input[name=password]").fill(approve.password(user))
    except Error:
        raise StepFailed("the password field took no text") from None  # Playwright's own error quotes it
    page.locator("#kc-login").click()
    signed_in = page.get_by_title(f"signed in as {user}", exact=True)
    trouble = page.locator("#kc-error-message, [id^=input-error], .kc-feedback-text")
    try:
        signed_in.or_(trouble).first.wait_for(timeout=60_000)
    except Error:
        raise StepFailed(f"after the login form the browser is at {place(page.url)}, page {page.title()!r}, "
                         f"and nobody is signed in; it holds {_keycloak_cookies(page)}") from None
    if not signed_in.is_visible():
        raise _login_trouble(page, trouble.first.inner_text())


class Authenticator:
    """A virtual authenticator that holds the person (user verification) and answers by itself.

    It belongs to one page: a pop-up is a page of its own and needs one of its own, attached before the page asks
    for a passkey (`with page.expect_popup() as got: …; Authenticator(got.value)`). Two do not share their keys."""

    def __init__(self, page: Page) -> None:
        self._cdp = page.context.new_cdp_session(page)
        self._cdp.send("WebAuthn.enable")
        self._id = self._cdp.send("WebAuthn.addVirtualAuthenticator", {"options": {
            "protocol": "ctap2", "transport": "internal", "hasResidentKey": True, "hasUserVerification": True,
            "isUserVerified": True, "automaticPresenceSimulation": True}})["authenticatorId"]

    def relying_parties(self) -> list[str]:
        """For whom it holds a passkey, one entry each. The answer has the private keys too: they stay here."""
        got: dict[str, Any] = self._cdp.send("WebAuthn.getCredentials", {"authenticatorId": self._id})
        return [str(c.get("rpId")) for c in got["credentials"]]


def screenshot(page: Page, name: str) -> Path:
    """The whole page as screenshots/<name>.png, which everyone can download: only of the console, never of
    Keycloak's form or a page with a password field."""
    if not page.url.startswith(f"{CONSOLE}/") or page.locator("input[type=password]").count():
        raise StepFailed(f"no screenshot of {place(page.url)}")
    SCREENSHOTS.mkdir(exist_ok=True)
    path = SCREENSHOTS / f"{name}.png"
    page.screenshot(path=path, full_page=True, animations="disabled")
    return path
