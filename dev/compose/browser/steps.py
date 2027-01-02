"""What a person does at the console in a real browser (#1810): sign in through Keycloak's form, hold a passkey,
have a home, and find things on its pages. The stack's addresses, passwords and its own requests come from
`smoke_common` and `approve`; the agents are in `agents.py`.

Every selector of a console page stands here, by role and label: when a page changes, only this file does."""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.error
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import approve
import logcheck
import pictures
from playwright.sync_api import BrowserContext, Error, Locator, Page, expect
from scrub import home_of, place, scrub
from smoke_common import (
    CONSOLE, HERE, ISSUER, PROJECT, _owned, authd_log, console_browser, console_fetch, homes_act, homes_list,
)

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


def service(act: str, name: str) -> None:
    """One service of the stack by `docker compose` in the folder the stack was seeded from: `stop` and `start` a
    service of the stack, in its project, as run.sh laid it out (`COMPOSE_FILE` is in the environment there). A stopped
    service keeps its containers and its volumes: `start` brings the same one back, with its stream's data."""
    done = subprocess.run(["docker", "compose", "-p", PROJECT, act, name], cwd=HERE,
                          capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise StepFailed(f"docker compose {act} {name}: {scrub(done.stderr)[-300:]}")


# The login service takes ten requests of a person at once and then two a second, whoever sends them: the page, the
# test's own session, reads and acts alike. After this pause a click on the page is not refused with a 429. The way
# round #1883 (the page does not try again): take it out with that.
REFILL_MS = 6_000
SESSION_SEC = 300   # young enough to make and remove keys (10 minutes) and never renewed within a test
_sessions: dict[str, tuple[float, Any]] = {}


def person_session(user: str) -> Any:
    """A console session of `user`'s own beside the browser's, for what a test prepares and clears away. Shared by
    the tests: the login service holds eight logins of a person at once (`CB_AUTH_PERSON_MAX_LOGINS`). The console
    itself ends a person's oldest session at a new login once there are too many, and so may have ended this one."""
    made, session = _sessions.get(user, (0.0, None))
    if (session is None or time.monotonic() - made > SESSION_SEC
            or console_fetch(session, "GET", "/v1/me")[0] == 401):
        session = console_browser(user)
        _sessions[user] = (time.monotonic(), session)
    return session


def new_session(user: str) -> None:
    """`person_session` made anew now, so that it needs no new login before the test ends."""
    _sessions.pop(user, None)
    person_session(user)


def logins_in(log: str, person: str) -> list[str]:
    """For each credential the login service gave a console login of `person`'s, as its log says, which login it was.
    To compare and to count, never to show."""
    found = []
    for line in log.splitlines():
        try:
            said = json.loads(line)
        except ValueError:
            continue
        if (isinstance(said, dict) and said.get("event") == "issued" and said.get("path") == "person-member"
                and str(said.get("person", "")).startswith(f"person-{person}")):
            found.append(str(said.get("login")))
    return found


def logins_since(since: str, person: str) -> set[str]:
    """`logins_in` of the login service's log from then on."""
    return set(logins_in(authd_log(since), person))


def new_logins(since: str, person: str, known: set[str]) -> int:
    """How many of them are not among the known ones: a number, so that a test's `assert` holds neither the log nor a
    login's id."""
    return len(logins_since(since, person) - known)


def _act(what: str, act: Callable[[], tuple[int, Any]], good: int, timeout: float = 30) -> Any:
    """One act of a person's by the page's own request; again while the answer is 429: the login service takes few
    acts of one person in a short time, and here a test follows a test at once (#1883). Its answer's body."""
    end = time.monotonic() + timeout
    while (got := act())[0] == 429 and time.monotonic() < end:
        time.sleep(2)
    if got[0] != good:
        raise StepFailed(f"{what}: {got[0]} {scrub(str(got[1])[:300])}")
    return got[1]


def make_home(user: str, name: str, timeout: float = 60) -> str:
    """A home of `user`'s own with its Mattermost channel, by the request of the console's Manage page: only a
    person with a home has the box "Your Passkeys" there. Not in the browser's session."""
    session = person_session(user)
    end = time.monotonic() + timeout
    while (status := homes_list(session)[0]) != 200:
        if time.monotonic() > end:
            raise StepFailed(f"GET /v1/homes still answers {user} with {status} after {timeout:.0f} s")
        time.sleep(2)
    _act(f"{user} makes the home {name}", lambda: homes_act(session, {
        "act": "create", "name": name, "bridges": ["mattermost"], "purpose": "browser test"}), 201)
    while not (_owned(session, name).get("chat_ids") or {}).get("mattermost"):
        if time.monotonic() > end:
            raise StepFailed(f"the bridge made no Mattermost channel for {name} within {timeout:.0f} s")
        time.sleep(1)
    return name


def add_member(owner: str, home: str, person: str) -> None:
    """`owner` adds `person` to their home. The directory knows a person by name after a first login."""
    person_session(person)
    _act(f"{owner} adds {person} to {home}", lambda: homes_act(person_session(owner), {
        "act": "members", "home": home, "add_names": [person]}), 200)


def drop_member(owner: str, home: str, person: str) -> None:
    """`owner` takes `person` out of their home again."""
    _act(f"{owner} takes {person} out of {home}", lambda: homes_act(person_session(owner), {
        "act": "members", "home": home, "remove_names": [person]}), 200)


def is_retired(user: str, home: str) -> bool:
    """Whether the login service says that `user`'s home is retired."""
    said = _act(f"{user} reads their homes", partial(homes_list, person_session(user)), 200)
    owned = said.get("owned", []) if isinstance(said, dict) else []
    found = [h for h in owned if h.get("name") == home]
    if not found:
        raise StepFailed(f"the login service does not list {home} among {user}'s homes, not even as retired")
    return bool(found[0].get("retired"))


def drop_passkeys(user: str) -> None:
    """Takes every passkey off `user`'s list, so that the next one is a first key again: a virtual authenticator
    and its keys are gone with their page."""
    session = person_session(user)
    # the read costs as much as an act, and the page read the same list a moment ago
    body = _act(f"{user} reads their passkeys", partial(console_fetch, session, "GET", "/v1/keys"), 200)
    if not isinstance(body, dict):
        raise StepFailed(f"GET /v1/keys answers {user} with no object")
    for key in body.get("keys", []):
        gone = {"act": "remove", "credential_id": key["credential_id"]}
        _act(f"{user} removes a passkey", partial(console_fetch, session, "POST", "/v1/keys/act", gone), 200)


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

    def signatures(self) -> int:
        """How often its passkeys signed so far, by their own counters."""
        got: dict[str, Any] = self._cdp.send("WebAuthn.getCredentials", {"authenticatorId": self._id})
        return sum(int(c.get("signCount", 0)) for c in got["credentials"])

    def refuse(self, refuses: bool = True) -> None:
        """From now on the person is not verified, and the page's question for a passkey fails with the error it also
        gets when a person cancels (`NotAllowedError`: WebAuthn does not tell the two apart); `refuse(False)` ends it."""
        self._cdp.send("WebAuthn.setUserVerified", {"authenticatorId": self._id, "isUserVerified": not refuses})

    def share_with(self, other: Authenticator) -> None:
        """Puts its passkeys into another browser's too, as a password manager that syncs them does. Their private keys
        pass through here: none is returned or kept, and no error may quote one."""
        try:
            got: dict[str, Any] = self._cdp.send("WebAuthn.getCredentials", {"authenticatorId": self._id})
            for passkey in got["credentials"]:
                other._cdp.send("WebAuthn.addCredential", {"authenticatorId": other._id, "credential": passkey})
        except Exception as exc:  # noqa: BLE001 - its text may quote what was sent
            raise StepFailed(f"the passkeys did not get into the other browser ({type(exc).__name__})") from None


# --- the pages, by role and label ---------------------------------------------------------

VIEWS = {"agents": "Agents", "asks": "Asks", "progress": "Progress", "homes": "Manage", "stats": "Stats"}


def show_view(page: Page, view: str) -> None:
    """The view by its button in the top bar: the page is not loaded again."""
    label = VIEWS[view]
    page.get_by_role("navigation", name="Views").get_by_role("button", name=re.compile(rf"^{label}\b")).click()
    view_heading(page, view).wait_for()


def view_heading(page: Page, view: str) -> Locator:
    return page.get_by_role("heading", name=VIEWS[view], exact=True, level=1)


# What the page says when it reads nothing (`console/web/src/ui/BusReading.tsx`): one notice for the whole app, after
# ten seconds without a read, and gone by itself once there is one again.
NOT_READING = "The console cannot read the bus right now."


def bus_notice(page: Page) -> Locator:
    """The notice that the console cannot read the bus, on whatever view is open."""
    return page.get_by_role("alert").filter(has_text=NOT_READING)


def add_passkey(page: Page, device: str) -> None:
    """"Add passkey" in the box "Your Passkeys" of the Manage page, which must be open."""
    keys = page.get_by_role("region", name="Your Passkeys", exact=True)
    # the box waits for the person's anchor, which `/v1/me` may state only at its next read, 30 s later
    keys.wait_for(timeout=90_000)
    keys.get_by_role("button", name="Add passkey", exact=True).click()
    keys.get_by_label("Device name").fill(device)
    keys.get_by_role("button", name="Add passkey", exact=True).click()
    try:
        keys.get_by_role("button", name=f"Remove {device}", exact=True).wait_for()
    except Error:
        said = keys.get_by_role("status").all_inner_texts()
        raise StepFailed(f"the passkey is not on the list; the page says {said}") from None


def passkey_listed(page: Page, device: str) -> None:
    """The Manage page has read the person's key list: before that nothing on it can be signed."""
    keys = page.get_by_role("region", name="Your Passkeys", exact=True)
    try:
        keys.get_by_role("button", name=f"Remove {device}", exact=True).wait_for()
    except Error:
        said = keys.get_by_role("status").all_inner_texts()
        raise StepFailed(f"the page does not list the passkey {device!r}; it says {said}") from None


# --- the dialog before a passkey is removed (#1768, RemoveKeyDialog.tsx)

# "Remove only" where a setting could be signed again first or its home takes no record, "Remove" where none ends,
# "Remove anyway" where no passkey is left that counts for approvals. The last depends on the person's past: a key that
# came onto an emptied list never counts.
REMOVE_ONLY = re.compile(r"^Remove( only| anyway)?$")
READING_SETTINGS = "Reading your settings…"


def passkey_badge(page: Page, device: str) -> Locator:
    """The "Remove" of a listed passkey."""
    return page.get_by_role("region", name="Your Passkeys", exact=True) \
        .get_by_role("button", name=f"Remove {device}", exact=True)


def removal_dialog(page: Page, device: str) -> Locator:
    """Its name ends with "Last passkey" where that is so."""
    return page.get_by_role("alertdialog", name=re.compile(rf"^Remove “{re.escape(device)}”\?"))


def removal_button(dialog: Locator, name: str | re.Pattern[str]) -> Locator:
    return dialog.get_by_role("button", name=name, exact=True)


def sign_and_remove(dialog: Locator, other: str) -> Locator:
    """The button that signs with the other passkey first."""
    return removal_button(dialog, f"Sign with “{other}” & remove")


def open_removal(page: Page, device: str) -> Locator:
    """The dialog, once it has read the person's settings. It opens with the focus on "Cancel", so that Enter removes
    nothing."""
    passkey_badge(page, device).click()
    dialog = removal_dialog(page, device)
    dialog.wait_for()
    expect(removal_button(dialog, "Cancel")).to_be_focused()
    expect(dialog.get_by_text(READING_SETTINGS, exact=True)).to_have_count(0, timeout=30_000)
    return dialog


def removal_row(dialog: Locator, home: str, now: str) -> Locator:
    """The cells of a setting's row: the home, what holds now, what holds without the passkey."""
    return dialog.get_by_role("row").filter(has_text=home).filter(has_text=now).get_by_role("cell")


def removal_ended(page: Page, dialog: Locator, timeout: float = 45_000) -> None:
    """The dialog closed by itself, which it does once the passkey is off the list."""
    try:
        dialog.wait_for(state="detached", timeout=timeout)
    except Error:
        said = [*dialog.get_by_role("status").all_inner_texts(), *default_settings(page).get_by_role("status").all_inner_texts()]
        raise StepFailed(f"the passkey was not removed; the page says {scrub(str(said))[:400]}") from None


def remove_passkey(page: Page, device: str) -> None:
    """"Remove" on the passkey's badge, and in the console's dialog the way that signs nothing: the settings that this
    passkey signed end with it."""
    dialog = open_removal(page, device)
    removal_button(dialog, REMOVE_ONLY).click()
    removal_ended(page, dialog)
    passkey_badge(page, device).wait_for(state="detached")


def sign_removed(page: Page) -> Locator:
    """Beside "Passkey removed", where this browser still has the foreign requests' setting: signs it anew."""
    return default_settings(page).get_by_role("button", name=f"Sign: {FOREIGN}", exact=True)


def box_says(page: Page) -> list[str]:
    """Every status in the box of the default settings, "Your Passkeys" in it included."""
    return default_settings(page).get_by_role("status").all_inner_texts()


# Looks on and passes the page's own call on as it is: the browser and its authenticator do the rest. `fetches`: what
# the page asked of the console between the click and the passkey; `all`: since it was loaded.
_WATCH_GESTURES = """() => {
    const asked = [], get = CredentialsContainer.prototype.get, fetched = window.fetch
    let clicked = null, fetches = 0, all = 0
    addEventListener('click', (e) => { if (e.isTrusted) { clicked = performance.now(); fetches = 0 } }, true)
    window.fetch = function (...how) { fetches += 1; all += 1; return fetched.apply(this, how) }
    CredentialsContainer.prototype.get = function (...how) {
        asked.push({ active: navigator.userActivation.isActive, fetches, all,
                     ms: clicked === null ? null : Math.round(performance.now() - clicked) })
        return get.apply(this, how)
    }
    Object.defineProperty(window, 'browserTestGestures', { value: asked })
}"""


def watch_gestures(page: Page) -> Callable[[], list[dict[str, Any]]]:
    """From the page's next load on: each time it asks for a passkey, whether the browser holds the person as active
    then (`navigator.userActivation`), how long after their last click and after how many requests. A page loaded anew
    begins with none."""
    page.add_init_script(f"({_WATCH_GESTURES})()")
    return lambda: page.evaluate("window.browserTestGestures")


SIGN_LOCK = "cb.sign."      # how the name of the lock begins that signing and removing take (trust/alone.ts)


def wait_for_sign_locks(page: Page, held: int, waiting: int, timeout: float = 10) -> None:
    """Until the browser itself says, for all its pages, that so many hold the lock and so many wait for it."""
    end = time.monotonic() + timeout
    while (got := page.evaluate("""async (name) => {
            const all = await navigator.locks.query(), of = (l) => l.filter((one) => one.name.startsWith(name)).length
            return [of(all.held), of(all.pending)] }""", SIGN_LOCK)) != [held, waiting]:
        if time.monotonic() > end:
            raise StepFailed(f"of the browser's lock for signing {got[0]} pages hold one and {got[1]} wait, not {held} and {waiting}")
        page.wait_for_timeout(100)


def home_row(page: Page, home: str) -> Locator:
    """The row of an own home on the Manage page; a retired one's is folded away, so not visible."""
    return page.get_by_role("listitem", name=f"Home {home}", exact=True)


def open_home(page: Page, home: str) -> Locator:
    """The home's row with its forms open."""
    row = home_row(page, home)
    edit = row.get_by_role("button", name=f"Edit {home}", exact=True)
    edit.wait_for()
    if edit.get_attribute("aria-expanded") != "true":
        edit.click()
    coordinator_switch(page, home).wait_for()
    for label in (COORDINATOR_SWITCH, REVIEWERS_SWITCH):
        expect(coordination(page, home).get_by_text(label, exact=True)).to_be_visible()
    return row


def remove_home(page: Page, home: str) -> None:
    """"Remove" on the home's row, and yes to the browser's own question (`window.confirm`), which Playwright
    would answer with no. Opening the page has used up most of what the login service takes at once."""
    asked: list[str] = []

    def yes(dialog: Any) -> None:
        asked.append(dialog.type)
        dialog.accept()

    page.once("dialog", yes)
    page.wait_for_timeout(REFILL_MS)
    row = home_row(page, home)
    row.get_by_role("button", name=f"Remove {home}", exact=True).click()
    try:
        row.wait_for(state="hidden")
    except Error:
        said = [*row.get_by_role("status").all_inner_texts(), *page.get_by_role("alert").all_inner_texts()]
        raise StepFailed(f"{home} is still listed after Remove; the page says {scrub(str(said))[:300]}") from None
    if asked != ["confirm"]:
        raise StepFailed(f"removing a home asked {asked}, not one question")


# The words of the steering roles (RT-6.70, #1643), all here: PatternSwitch.tsx's two switches with their groups and what
# they say after a passkey was removed, removal.ts's words for what ends and what comes instead, and roles.ts's and
# RoleMarks.tsx's for a role on an agent's card and in the list.
COORDINATOR_SWITCH, REVIEWERS_SWITCH = "Designated Coordinator", "Designated Reviewers"
YES, NO = "Yes", "No"
NO_COORDINATOR, A_COORDINATOR = "No coordinator", "Coordinator"
WITH_REVIEWERS, NO_REVIEWERS = "Designated Reviewers", "No designated reviewers"
COORDINATOR, REVIEWER = "Coordinator", "Reviewer"               # the buttons of the card, by their role
WEARS_CROWN, REVIEWS = "Coordinator of", "Reviewer in"          # a role that is held: the tooltip and the symbol's name, before the home


def coordinator_switch(page: Page, home: str) -> Locator:
    return page.get_by_role("group", name=f"Coordinator of {home}", exact=True)


def reviewers_switch(page: Page, home: str) -> Locator:
    return page.get_by_role("group", name=f"Reviewers of {home}", exact=True)


def coordinator_option(page: Page, home: str, coordinator: bool) -> Locator:
    """One side of "Designated Coordinator"."""
    return coordinator_switch(page, home).get_by_role("button", name=YES if coordinator else NO, exact=True)


def reviewers_option(page: Page, home: str, reviewers: bool) -> Locator:
    """One side of "Designated Reviewers"."""
    return reviewers_switch(page, home).get_by_role("button", name=YES if reviewers else NO, exact=True)


def sign_ended_pattern(page: Page, home: str, ended: str) -> Locator:
    """"Sign" beside the switches, where the passkey that signed them was removed; `ended`: what they said."""
    return coordination(page, home).get_by_role("button", name=f"Sign: {ended} in {home}", exact=True)


def ended_pattern(page: Page, home: str, ended: str) -> Locator:
    """The words beside that button."""
    return coordination(page, home).get_by_text(f"{ended}: passkey removed", exact=True)


def role_button(page: Page, role: str) -> Locator:
    """A role on the open card of an agent of one's own, in a home of one's own, whatever its state: its words say what
    a click makes ("Make reviewer") or what the role does now ("Reviewer", "Reviewer · pending", "Reviewer · ending"), its
    tooltip the rest."""
    words = re.compile(rf"^(Make {role.lower()}|{role}( · (pending|ending))?)$")
    return page.get_by_role("complementary", name="Detail").get_by_role("button", name=words)


def role_symbol(page: Page, name: str, says: str) -> Locator:
    """A held role's symbol in the list, in the row of the agent of that name on the bus: `says` and the home."""
    return agent_row(page, name).get_by_role("img", name=re.compile(rf"^{re.escape(says)} ~?\S+$"))


def crown_pill(page: Page, home: str) -> Locator:
    """What the open card of the coordinator says to everyone but its owner."""
    return page.get_by_role("complementary", name="Detail").get_by_text(re.compile(rf"^\s*coordinator of ~?{re.escape(home)}$"))


def save_button(page: Page, home: str) -> Locator:
    return home_row(page, home).get_by_role("button", name="Save with passkey", exact=True)


def save_with_passkey(page: Page, home: str) -> None:
    """Signs what the two switches show, one record for both; the button goes once the record is sent, else the page says why not."""
    save_button(page, home).click()
    try:
        save_button(page, home).wait_for(state="detached")
    except Error:
        said = coordination(page, home).get_by_role("status").all_inner_texts()
        raise StepFailed(f"the switch was not saved; the page says {scrub(str(said))[:300]}") from None


def coordination(page: Page, home: str) -> Locator:
    return page.get_by_role("region", name=f"Coordination Settings of {home}", exact=True)


def no_agent_note(page: Page, home: str) -> Locator:
    """What an open home says where none of the person's own agents runs in it (#1812)."""
    return home_row(page, home).get_by_role("note", name=f"No agent of yours in {home}", exact=True)


def tasks_from(page: Page, home: str) -> Locator:
    """"Accept tasks from" of an own home whose row is open: its value is the other home's name, "" for the home itself."""
    return coordination(page, home).get_by_label(f"Whose coordinator gives tasks in {home}", exact=True)


def save_tasks_button(page: Page, home: str) -> Locator:
    return coordination(page, home).get_by_role("button", name=f"Save the mandate of {home} with the passkey", exact=True)


def save_tasks_from(page: Page, home: str, other: str) -> None:
    """Picks whose coordinator gives tasks in `home`, "" for its own, which ends the mandate, and signs that. The page sends
    the signed record first and then the same choice to the login service: it says "Sent." only when both went through."""
    tasks_from(page, home).select_option(other)
    save_tasks_button(page, home).click()
    question = page.get_by_role("dialog", name="After signing", exact=True)
    expect(question).to_contain_text(f"of {other} until " if other else "This home's coordinator")
    question.get_by_role("button", name="Sign", exact=True).click()
    said = coordination(page, home).get_by_role("status")
    try:
        said.filter(has_text=re.compile(r"^Sent\. The hosts that pin your key ")).wait_for()
    except Error:
        raise StepFailed(f"whose tasks are accepted was not saved; the page says {scrub(str(said.all_inner_texts()))[:300]}") from None


NOT_SIGNED = re.compile(r"\bnot signed\b")     # beside each setting that went out without a signature (RT-6.64)


def default_settings(page: Page) -> Locator:
    """The box of the settings for all homes on the Manage page."""
    return page.get_by_role("region", name="Default Settings", exact=True)


FOREIGN = "Accept foreign requests from"
OWN_READING = "/v1/trust/own"       # the page's read of the person's own signed settings; its "Try again" adds /retry


def foreign_level(page: Page, level: str) -> Locator:
    """A level of "Accept foreign requests from" for all homes: "Nobody", "People I approve", "Home members"."""
    return default_settings(page).get_by_role("group", name=FOREIGN, exact=True).get_by_role("button", name=level, exact=True)


def foreign_level_of(page: Page, home: str) -> Locator:
    """The choice of the same for one own home, whose row must be open: "" (Default), "nobody", "approved", "members"."""
    return home_row(page, home).get_by_label(f"{FOREIGN} in {home}", exact=True)


def setting_says(page: Page, text: str) -> Locator:
    """What the box of the default settings says of a setting's state, or of a signing."""
    return default_settings(page).get_by_role("status").filter(has_text=re.compile(rf"^{re.escape(text)}$"))


def start_over(page: Page) -> Locator:
    """The way out where the page knows of a newer foreign requests' setting and cannot show it."""
    return default_settings(page).get_by_role("button", name=f"Start over: {FOREIGN}", exact=True)


def foreign_ready(page: Page) -> bool:
    """Waits until a level can be picked. Where a test before signed the person's setting with a passkey that is gone
    since, the page says "Passkey removed": then this starts over. Whether it did: the signature is asked about then."""
    open_level = default_settings(page).get_by_role("group", name=FOREIGN, exact=True) \
        .get_by_role("button", name="Nobody", exact=True, disabled=False)
    left = start_over(page)
    open_level.or_(left).first.wait_for(timeout=60_000)
    if not left.is_visible():
        return False
    left.click()
    return True


def click_sign(page: Page, where: Locator, asks: bool, says: str = "") -> None:
    """"Sign" in the box or in a home's row. `asks`: a question with a "Sign" of its own comes before the passkey's,
    which it does where people or "Home members" are let in or something is lost; `says`: a line it must have."""
    where.get_by_role("button", name="Sign", exact=True).first.click()
    if not asks:
        return
    question = page.get_by_role("alertdialog", name="Sign 1 setting", exact=True)
    if says:
        question.get_by_text(says, exact=True).wait_for()
    question.get_by_role("button", name="Sign", exact=True).click()


def sign_picked(page: Page, where: Locator, asks: bool = False, says: str = "") -> None:
    """The same to its end: "Sign" goes once the record is sent, else the page says why not."""
    click_sign(page, where, asks, says)
    try:
        where.get_by_role("button", name="Sign", exact=True).first.wait_for(state="detached")
    except Error:
        said = where.get_by_role("status").all_inner_texts()
        raise StepFailed(f"the setting was not signed; the page says {scrub(str(said))[:300]}") from None


SENDING = "/v1/trust/send"


def _count(of: Page | BrowserContext, path: str, counts: Callable[[Any], bool] = lambda _request: True) -> Callable[[], int]:
    found: list[None] = []

    def asked(request: Any) -> None:
        if request.method == "POST" and urlsplit(request.url).path == path and counts(request):
            found.append(None)

    of.on("request", asked)
    return lambda: len(found)


def count_sent(page: Page) -> Callable[[], int]:
    """How many signed settings the page has sent since, to whatever home."""
    return _count(page, SENDING)


def _removes(request: Any) -> bool:
    try:
        return json.loads(request.post_data or "").get("act") == "remove"
    except (ValueError, AttributeError):
        return False


def count_removals(of: Page | BrowserContext) -> Callable[[], int]:
    """How often the page, or any page of the browser, has asked since to remove a passkey."""
    return _count(of, "/v1/keys/act", _removes)


def refuse_one_send(page: Page, home: str) -> Callable[[], int]:
    """The page's next send to `home` gets the refusal the console gives where the bus refuses one, and never reaches the
    console. It proves the page alone. How often it did: 0 or 1."""
    refused: list[None] = []

    def asked(route: Any) -> None:
        if refused or home_of(route.request.post_data) != home:
            route.continue_()
            return
        refused.append(None)
        route.fulfill(status=403, json={"state": "refused"})

    page.route(f"**{SENDING}", asked)
    return lambda: len(refused)


def hold_sends(page: Page) -> Callable[[], int]:
    """The page's sends wait on their way to the console until the answer is called, which lets them and all later ones
    go on as they are; how many waited. The page gives a send up after 15 s."""
    held: list[Any] = []
    let_go: list[None] = []

    def asked(route: Any) -> None:
        if let_go:
            route.continue_()
        else:
            held.append(route)

    def release() -> int:
        let_go.append(None)
        for route in held:
            route.continue_()
        return len(held)

    page.route(f"**{SENDING}", asked)
    return release


def fail_own_reading(page: Page) -> None:
    """Each read of the person's own settings gets no answer in this page, as with a network that fails, until its
    "Try again" is clicked. The console and the bus are sound: only the page is tested so."""
    failing = [True]

    def asked(request: Any) -> None:
        if urlsplit(request.url).path == f"{OWN_READING}/retry":
            failing.clear()

    page.on("request", asked)
    page.route(f"**{OWN_READING}", lambda route: route.abort() if failing else route.continue_())


def try_again(page: Page) -> Locator:
    """Where neither of the two settings could be read: one button for both."""
    return default_settings(page).get_by_role("button", name="Try again: Default Settings", exact=True)


def others_home(page: Page, home: str, owner: str) -> Locator:
    """The row of another person's home the person belongs to."""
    return page.get_by_role("listitem", name=f"Home {home} of {owner}", exact=True)


def save_foreign_unsigned(page: Page, level: str) -> None:
    """The level picked and saved by a person who never had a passkey: "Save", not "Sign"."""
    foreign_level(page, level).click()
    save = default_settings(page).get_by_role("button", name="Save", exact=True)
    save.click()
    try:
        save.wait_for(state="detached")
    except Error:
        said = default_settings(page).get_by_role("status").all_inner_texts()
        raise StepFailed(f"the level was not saved; the page says {scrub(str(said))[:300]}") from None


def save_follow_unsigned(page: Page, home: str, owner: str) -> None:
    """"Accept tasks from" of another person's home set to its coordinator, without a passkey."""
    row = others_home(page, home, owner)
    row.get_by_role("button", name=f"Edit {home}", exact=True).click()
    row.get_by_label(f"Accept tasks from in {home}", exact=True).select_option("on")
    row.get_by_role("button", name=f"Save for {home}", exact=True).click()
    try:
        row.get_by_text(NOT_SIGNED).first.wait_for()
    except Error:
        said = [*row.get_by_role("status").all_inner_texts(), *row.get_by_role("alert").all_inner_texts()]
        raise StepFailed(f"the follow was not saved; the page says {scrub(str(said))[:300]}") from None


def later(page: Page) -> None:
    """The dialog "Sign N settings" dismissed at "Later": nothing is signed, the settings stay due, and the box's own
    "Sign" opens the same rows again. The dialog is the one tab's: another tab of the same person knows nothing of it
    (`useSignAll.ts`, whose `later` only clears this tab's state)."""
    dialog = page.get_by_role("dialog", name=re.compile(r"^Sign \d+ setting"))
    dialog.get_by_role("button", name="Later", exact=True).click()
    dialog.wait_for(state="detached")


def sign_settings(page: Page, count: int) -> None:
    """The dialog "Sign N settings", which opens by itself after the first passkey, signed to its end."""
    page.get_by_role("dialog", name=f"Sign {count} settings", exact=True) \
        .get_by_role("button", name="Sign", exact=True).click()
    done = page.get_by_role("dialog", name=f"{count} settings signed", exact=True)
    try:
        done.wait_for()
    except Error:
        said = page.get_by_role("dialog").all_inner_texts()
        raise StepFailed(f"the settings were not all signed; the dialog says {scrub(str(said))[:400]}") from None
    done.get_by_role("button", name="Done", exact=True).click()
    page.get_by_role("dialog").wait_for(state="detached")


def ask_item(page: Page, need: str) -> Locator:
    """An ask on the Asks page, by the question it asks."""
    return page.get_by_role("region", name="Asks", exact=True).get_by_role("listitem").filter(has_text=need)


def unfold_ask(page: Page, need: str, timeout: float = 45_000) -> Locator:
    """The ask with its answer box open. The page reads the asks when a card changes, else every 30 s."""
    item = ask_item(page, need)
    item.wait_for(timeout=timeout)
    row = item.get_by_role("button", name=re.compile(re.escape(need)))
    if row.get_attribute("aria-expanded") != "true":
        row.get_by_text(need, exact=True).click()
    return item


def answer_button(item: Locator, answer: str) -> Locator:
    return item.get_by_role("button", name=answer, exact=True)


def send_answer(item: Locator, answer: str) -> None:
    """The answer picked and sent, and the page's word that it went out: "the agent took it" where the agent showed
    it within 5 s, else "Sent as …". What the agent made of it only the agent says (`BusAgent.answer_to`)."""
    answer_button(item, answer).click()
    item.get_by_role("group", name="Send the answer").get_by_role("button", name="Send", exact=True).click()
    done = item.get_by_text(re.compile(r"Answered: the agent took it\.|Sent as "))
    refused = item.get_by_role("alert")
    done.or_(refused).first.wait_for()
    if not done.is_visible():
        raise StepFailed(f"the answer did not go out: {scrub(refused.first.inner_text())[:300]}")


def terminal_line(item: Locator) -> Locator:
    """What the page says once an ask's class has not come for 30 s."""
    return item.get_by_text("answer at the agent's terminal")


# The console's own route for a permission prompt's answer (#1380): one section for the person's prompts, each row
# named by the tool, the agent and the request's id. A test finds a row by what the prompt says instead, since that is
# the one word of it the test wrote itself.
PROMPTS = "Permission prompts"


def prompt_row(page: Page, says: str) -> Locator:
    """One permission prompt on the Asks page, by the description the asking host gave it."""
    return page.get_by_role("region", name=PROMPTS, exact=True).get_by_role("listitem").filter(has_text=says)


def prompt_button(item: Locator, name: str) -> Locator:
    """"Allow" or "Deny" on a prompt's row."""
    return item.get_by_role("button", name=name, exact=True)


def show_asks(page: Page, state: str) -> None:
    """The Asks page's filter: "Open", "Answered" or "All"."""
    page.get_by_role("group", name="Show the asks").get_by_role("button", name=state, exact=True).click()


def show_range(page: Page, label: str) -> None:
    """The Stats page's time range, as its button says it, and that it is the one in force."""
    button = page.get_by_role("group", name="Time range").get_by_role("button", name=label, exact=True)
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")


def asks_card(page: Page, window: str) -> Locator:
    """The row of the Stats page's card "Asks to humans" for this range ("7 d", "24 h"). The server's answer names the
    range: without that answer, or with the one for another range, it is not there."""
    return page.get_by_role("region", name="Asks to humans", exact=True).get_by_text(window, exact=True)


def agent_row(page: Page, name: str) -> Locator:
    """An agent in the list by its name on the bus, which only the tooltip of its button has. The first of its
    rows: under "All homes" it also stands, as a guest, in each other home it is in."""
    return page.get_by_role("region", name="Agents", exact=True).locator(f"[data-agent='{name}']").first


def agent_title(page: Page, name: str) -> Locator:
    """The heading of the open card of this agent: its name on the bus is the heading's tooltip."""
    return page.get_by_role("complementary", name="Detail").get_by_role("heading", level=1) \
        .and_(page.get_by_title(name, exact=True))


MADE_UP_JOIN = "https://console.example/your-home"


def made_up_join(page: Page) -> None:
    """From the page's next load on, "Add agent" shows this made-up address in the place of the console's join links, for
    the default home and for each of the person's own: a picture may show no such link (`pictures.LOGIN_LINK`), and the
    local stack's console, on plain http, may have none to give. All else of the two answers stays the console's."""
    entry = {"url": MADE_UP_JOIN, "record": None, "commands": []}

    def me(route: Any) -> None:
        answer = route.fetch()
        said = answer.json() if answer.ok else None
        if not isinstance(said, dict):
            return route.fulfill(response=answer)
        plain = {"base": MADE_UP_JOIN, "owner": "", "release": None, "marketplace_name": "", "marketplace": None}
        return route.fulfill(response=answer, json={**said, "join": plain | entry})

    def homes(route: Any) -> None:
        answer = route.fetch()
        said = answer.json() if answer.ok else None
        if not isinstance(said, dict):
            return route.fulfill(response=answer)
        names = [h.get("name") for h in said.get("owned", []) if not h.get("retired")]
        return route.fulfill(response=answer, json={**said, "join": dict.fromkeys(names, entry)})

    page.route("**/v1/me", me)
    page.route("**/v1/homes", homes)


def show_add_agent(page: Page, home: str, harness: str) -> Locator:
    """The drawer "Add an agent", opened on the Agents page, with this home and this harness's tab."""
    page.get_by_role("button", name="Add agent", exact=True).first.click()
    drawer = page.get_by_role("dialog", name="Add an agent", exact=True)
    # it draws itself anew once it has read the homes, and a tab picked before that is lost
    where = drawer.get_by_role("combobox")
    where.locator("option", has_text=home).wait_for(state="attached")
    where.select_option(home)
    tab = drawer.get_by_role("tab", name=harness, exact=True)
    tab.click()
    expect(tab).to_have_attribute("aria-selected", "true")
    return drawer


def goal(page: Page, title: str) -> Locator:
    return page.get_by_role("region", name=title, exact=True)


def forget_signed_patterns(page: Page) -> None:
    """Takes away what this browser kept of the patterns it signed (patternStore.ts), so that the switch can only
    show what the home's agents state. Kept under another name, they would still be there: that is a failure."""
    gone = page.evaluate("""() => {
        const kept = Object.keys(localStorage).filter((k) => k.startsWith('cb.trust.pattern.'))
        kept.forEach((k) => localStorage.removeItem(k))
        return kept.length }""")
    if not gone:
        raise StepFailed("the browser kept no signed pattern under the name the test knows")


def _seen(page: Page) -> list[str]:
    """What a picture of the page could show as text: its title, its text and what stands in the fields it shows. The
    Manage page of a person with a passkey has their pin line, public keys in base64, in a box that is folded: it is in
    no picture, but looks like a JWT."""
    return [page.title(), page.locator("body").inner_text(timeout=5_000), *page.evaluate(
        "[...document.querySelectorAll('input, textarea, select')].filter((e) => e.checkVisibility())"
        ".flatMap((e) => [e.value, e.placeholder ?? ''])")]


def _picture(page: Page, name: str, **how: Any) -> str | None:
    """The page as screenshots/<name>.png, which everyone can download; or why there is none (`pictures.why_not`), in
    words that name no match. It is looked at before and after: it may change while the picture is taken."""
    def refused() -> str | None:
        if page.locator("input[type=password]").count():
            return "it has a password field"
        return pictures.why_not(page.url, CONSOLE, _seen(page), secrets, len(page.frames))

    try:
        secrets = logcheck.own_secrets(Path(__file__).resolve().parent.parent)
        if why := refused():
            return why
        taken = page.screenshot(animations="disabled", **how)
        if why := refused():
            return why
    except Exception as exc:  # noqa: BLE001 - in doubt no picture, and the error's text may quote the page
        return f"it could not be looked at ({type(exc).__name__})"
    SCREENSHOTS.mkdir(exist_ok=True)
    (SCREENSHOTS / f"{name}.png").write_bytes(taken)
    return None


def show_theme(page: Page, theme: str) -> None:
    """The system's theme is `theme` from now on, and the page follows it: a pick of the top bar that this browser keeps
    would beat the system's (theme.ts)."""
    page.emulate_media(color_scheme=theme)
    page.wait_for_timeout(300)
    if (shown := page.evaluate("getComputedStyle(document.documentElement).colorScheme")) != theme:
        raise StepFailed(f"the page is not shown in the {theme} theme but in {shown!r}")


def screenshot(page: Page, name: str) -> Path:
    """The whole page as screenshots/<name>.png. A page that may not be shown fails the test."""
    if why := _picture(page, name, full_page=True):
        raise StepFailed(f"no picture {name}: {why}")
    return SCREENSHOTS / f"{name}.png"


def picture_of_failure(page: Page, name: str) -> str:
    """The page as it stood when a test failed, or a line that says why there is no picture of it."""
    why = _picture(page, name, timeout=10_000)
    return f"no picture of the page: {why}" if why else f"picture of the page: {name}.png"
