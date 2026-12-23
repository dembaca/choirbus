"""A person in a browser, for the Keycloak tests (`test_login_keycloak.py`): just enough of a browser for
Keycloak's own forms, and a notifier whose human answers the approval there (RT-6.34)."""

import asyncio
import html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

import httpx

from choirbus import login

# The test realm's users (tests/keycloak/realm.json); nora has no realm role offline_access (#1317).
PASSWORDS = {"alice": "alice-test-pw", "mallory": "mallory-test-pw", "nora": "nora-test-pw"}


class _Form(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.forms.append({"action": html.unescape(a.get("action") or ""), "fields": {}, "buttons": {}})
            return
        bucket = _bucket(tag, a)
        if bucket and self.forms:
            self.forms[-1][bucket][a["name"]] = a.get("value") or ""


def _bucket(tag: str, attrs: dict) -> str:
    """Where a form's named control goes: "buttons", "fields", or "" for anything else."""
    if tag not in ("input", "button") or not attrs.get("name"):
        return ""
    kind = "submit" if tag == "button" else (attrs.get("type") or "text").lower()
    return "buttons" if kind in ("submit", "button") else "fields"


class _Browser:
    """Just enough of a browser for Keycloak's forms: it follows redirects and
    keeps every cookie it is given, whatever its Secure, SameSite or domain
    attributes (Keycloak 26 marks its session cookies Secure, and the test
    realm runs on plain http on loopback, where Python's cookie jar would drop
    them and Keycloak would answer "Restart login cookie not found")."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.cookies: dict[str, str] = {}

    async def step(self, method: str, url: str, data: dict | None = None) -> httpx.Response:
        """One request, its cookies kept; no redirect followed."""
        # A browser's Accept: Keycloak answers a POST to /device as a client's device request
        # (invalid_client) unless HTML is asked for, as on its code page's form.
        headers = {"Accept": "text/html"}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        resp = await self.client.request(method, url, data=data, headers=headers)
        for raw in resp.headers.get_list("set-cookie"):
            name, _, rest = raw.partition("=")
            value = rest.split(";", 1)[0]
            if value and "max-age=0" not in raw.lower():
                self.cookies[name.strip()] = value
            else:
                self.cookies.pop(name.strip(), None)
        return resp

    async def go(self, method: str, url: str, data: dict | None = None, *,
                 stop_at: str = "") -> httpx.Response:
        """Follow redirects, but return the one whose target starts with `stop_at` unfollowed:
        the loopback redirect of the authorization code (ADR-040), where no listener runs."""
        for _ in range(10):
            resp = await self.step(method, url, data)
            target = _redirect_of(resp)
            if _stops(target, stop_at):
                return resp
            url = target
            method, data = ("GET", None) if resp.status_code in (301, 302, 303) else (method, data)
        raise AssertionError("too many redirects")


def _stops(target: str, stop_at: str) -> bool:
    """No redirect, or the one to leave unfollowed."""
    return not target or bool(stop_at) and target.startswith(stop_at)


def _redirect_of(resp: httpx.Response) -> str:
    if resp.status_code in (301, 302, 303, 307, 308) and "location" in resp.headers:
        return str(resp.url.join(resp.headers["location"]))
    return ""


def _this_browser(shared: _Browser | None, client: httpx.AsyncClient) -> _Browser:
    """The person's browser of several approvals (#1315), else a fresh one for this approval."""
    return shared if shared is not None else _Browser(client)


@dataclass
class Person:
    """Who answers Keycloak's forms: the user, whether they approve, and the code their machine showed."""
    user: str
    approve: bool = True
    code: str = ""
    typed: bool = False

    def answer(self, form: dict) -> dict:
        """The form filled in as this person would."""
        data = dict(form["fields"])
        if "device_user_code" in data:  # Keycloak's code page: the code the server showed
            assert self.code and not self.typed, "Keycloak asked for the code again: refused"
            data["device_user_code"], self.typed = self.code, True
        elif "username" in data or "password" in data:
            data["username"], data["password"] = self.user, PASSWORDS[self.user]
        elif form["buttons"]:
            data.update(self._press(form["buttons"]))
        return data

    def _press(self, buttons: dict) -> dict:
        """The consent page's answer: accept, or cancel to deny."""
        want = "accept" if self.approve else "cancel"
        assert want in buttons, f"no {want} button: {sorted(buttons)}"
        return {want: buttons[want] or ("Yes" if self.approve else "No")}


def _show(user: str, page: httpx.Response, forms: list[dict]) -> None:
    """What the simulated human sees, for the CI log: no secrets here, the test realm's pages only."""
    print(f"play_human[{user}]: {page.status_code} {page.url.path} forms="
          f"{[(f['action'].split('?')[0], sorted(f['fields']), sorted(f['buttons'])) for f in forms]}",
          flush=True)


def _show_error(user: str, page: httpx.Response, browser: _Browser) -> None:
    """A page with no form that is an error: its text and the cookies, for the CI log."""
    if page.status_code < 400:
        return
    body = page.text.split("<body", 1)[-1]
    text = " ".join(re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", body, flags=re.S).split())
    print(f"play_human[{user}]: cookies={sorted(browser.cookies)} text={text[:400]!r}", flush=True)


async def play_human(link: str, person: Person, browser: _Browser | None = None) -> None:
    """Open the approval link, type the code, log in and answer the consent page, as a person in a
    browser. The bus hands out only the plain link, where Keycloak asks for the code (RT-6.34).
    `browser`: one that keeps its cookies across approvals, as a person's browser does (#1315)."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        browser = _this_browser(browser, client)
        page = await browser.go("GET", link)
        for _ in range(8):
            parser = _Form()
            parser.feed(page.text)
            _show(person.user, page, parser.forms)
            if not parser.forms:
                _show_error(person.user, page, browser)
                return
            form = parser.forms[0]
            page = await browser.go("POST", str(page.url.join(form["action"])), data=person.answer(form))
        raise AssertionError("Keycloak's forms did not end")


class Human:
    """A notifier whose human opens the link at once, in the background."""

    def __init__(self, user: str, *, approve: bool = True, answer: bool = True,
                 browser: _Browser | None = None) -> None:
        self.user, self.approve, self.answer, self.browser = user, approve, answer, browser
        self.events: list[str] = []
        self.links: list[str] = []
        self._tasks: list[asyncio.Task] = []

    async def waiting(self, grant: login.DeviceGrant) -> None:
        self.events.append("waiting")
        self.links.append(grant.verification_uri)
        if self.answer:
            person = Person(self.user, approve=self.approve, code=grant.user_code)
            task = asyncio.create_task(play_human(grant.verification_uri, person, self.browser))
            # A failure in the forms shows in the log at once, not only as an
            # expired code later.
            task.add_done_callback(lambda t: t.cancelled() or t.exception() is None
                                   or print(f"play_human failed: {t.exception()!r}", flush=True))
            self._tasks.append(task)

    async def settled(self, outcome: str) -> None:
        self.events.append(f"settled:{outcome}")
        for t in self._tasks:
            await t

    async def refused(self) -> None:
        self.events.append("refused")
