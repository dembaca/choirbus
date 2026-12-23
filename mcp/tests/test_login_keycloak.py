"""The device flow against a real Keycloak (RT-6.34): no fake of the flow. The test plays the
human by driving Keycloak's own HTML forms. Needs docker: skipped unless MM_TEST_KEYCLOAK=1 (keycloak.yml
sets it), and with it, no docker or a container that does not start is a failure, not a skip.

Image pinned exactly, realm from tests/keycloak/realm.json (public client `agent-bus`, the device
grant and, since ADR-040, the authorization code to a loopback redirect (PKCE optional at the client,
the host always sends S256), consent required, audience and group mappers; users alice and mallory, and nora without the realm
role offline_access (imported users get no default roles); client `agent-bus-noroles` without the
`roles` scope (#1317); device code
lifespan 10 s). Run: `uv run --directory mcp pytest -q -m keycloak`.
"""

import asyncio
import base64
import hashlib
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest

from choirbus import keystore, login

pytestmark = pytest.mark.keycloak

IMAGE = "quay.io/keycloak/keycloak:26.4.2"
REALM = Path(__file__).parent / "keycloak" / "realm.json"
PASSWORDS = {"alice": "alice-test-pw", "mallory": "mallory-test-pw", "nora": "nora-test-pw"}
CLIENT = "agent-bus"


def _docker_ok() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


@pytest.fixture(scope="module")
def issuer() -> Iterator[str]:
    # Only in their own workflow (keycloak.yml): a runner with docker would
    # otherwise start Keycloak in every test job too.
    if os.environ.get("MM_TEST_KEYCLOAK") != "1":
        pytest.skip("MM_TEST_KEYCLOAK=1 is not set (keycloak.yml sets it)")
    if not _docker_ok():
        pytest.fail("MM_TEST_KEYCLOAK=1 is set but docker is not available")
    name = f"mm-login-kc-{uuid.uuid4().hex[:8]}"
    run = subprocess.run(
        ["docker", "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::8080",
         "-e", "KC_BOOTSTRAP_ADMIN_USERNAME=admin", "-e", "KC_BOOTSTRAP_ADMIN_PASSWORD=admin-test-only",
         "-v", f"{REALM}:/opt/keycloak/data/import/realm.json:ro",
         IMAGE, "start-dev", "--import-realm"],
        capture_output=True, text=True, timeout=600)
    if run.returncode != 0:
        pytest.fail(f"keycloak container did not start: {run.stderr.strip()[:200]}")
    try:
        mapping = subprocess.run(["docker", "port", name, "8080/tcp"], capture_output=True, text=True,
                                 check=True).stdout.split()[0]
        url = f"http://127.0.0.1:{mapping.rsplit(':', 1)[1]}/realms/bus"
        deadline = time.time() + 240
        while True:
            try:
                if httpx.get(f"{url}/.well-known/openid-configuration", timeout=5).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.time() > deadline:
                logs = subprocess.run(["docker", "logs", "--tail", "30", name], capture_output=True, text=True)
                pytest.fail(f"keycloak did not come up:\n{logs.stdout[-1500:]}{logs.stderr[-1500:]}")
            time.sleep(2)
        yield url
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


class _Form(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.forms: list[dict] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self.forms.append({"action": html.unescape(a.get("action") or ""), "fields": {}, "buttons": {}})
        elif tag in ("input", "button") and self.forms and a.get("name"):
            kind = (a.get("type") or "text").lower()
            bucket = "buttons" if kind in ("submit", "button") or tag == "button" else "fields"
            self.forms[-1][bucket][a["name"]] = a.get("value") or ""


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


async def play_human(link: str, user: str, *, approve: bool = True, code: str = "",
                     browser: _Browser | None = None) -> None:
    """Open the approval link, type the code, log in and answer the consent page, as a person in a
    browser. The bus hands out only the plain link, where Keycloak asks for the code (RT-6.34).
    `browser`: one that keeps its cookies across approvals, as a person's browser does (#1315)."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        browser = _this_browser(browser, client)
        page = await browser.go("GET", link)
        typed = False
        for _ in range(8):
            parser = _Form()
            parser.feed(page.text)
            # What the simulated human sees, for the CI log: no secrets here,
            # the test realm's pages only.
            print(f"play_human[{user}]: {page.status_code} {page.url.path} forms="
                  f"{[(f['action'].split('?')[0], sorted(f['fields']), sorted(f['buttons'])) for f in parser.forms]}",
                  flush=True)
            if not parser.forms:
                if page.status_code >= 400:
                    body = page.text.split("<body", 1)[-1]
                    text = " ".join(re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", body,
                                           flags=re.S).split())
                    print(f"play_human[{user}]: cookies={sorted(browser.cookies)} text={text[:400]!r}", flush=True)
                return
            form = parser.forms[0]
            data = dict(form["fields"])
            if "device_user_code" in data:  # Keycloak's code page: the code the server showed
                assert code and not typed, "Keycloak asked for the code again: refused"
                data["device_user_code"], typed = code, True
            elif "username" in data or "password" in data:
                data["username"], data["password"] = user, PASSWORDS[user]
            elif form["buttons"]:
                want = "accept" if approve else "cancel"
                assert want in form["buttons"], f"no {want} button: {sorted(form['buttons'])}"
                data[want] = form["buttons"][want] or ("Yes" if approve else "No")
            page = await browser.go("POST", str(page.url.join(form["action"])), data=data)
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
            task = asyncio.create_task(play_human(grant.verification_uri, self.user, approve=self.approve,
                                                      code=grant.user_code, browser=self.browser))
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


def stored(store: keystore.KeyStore, issuer: str, human: str = "alice", client: str = CLIENT) -> str | None:
    """The refresh token stored for (issuer, client, human), or None."""
    raw = store.load(keystore.refresh_entry(issuer, client, human))
    return json.loads(raw)["token"] if raw else None


def make(issuer: str, store: keystore.KeyStore, human: str, who: Human, **kw) -> login.Login:
    client = kw.pop("client", CLIENT)
    return login.Login(login.Settings(issuer, client, kw.pop("nkey", "ephemeral")), store=store,
                       human=lambda: human, notifier=who, **kw)


async def test_first_approval_delivers_a_token_for_the_client(issuer):
    store, who = keystore.Ephemeral(), Human("alice")
    token = await make(issuer, store, "alice", who).access_token()
    claims = login.payload_of(token)
    assert claims["preferred_username"] == "alice"
    assert CLIENT in (claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]])
    # the test realm puts alice in the approvers and, since #860, the bus's member group
    # (CB_AUTH_MEMBER_GROUP); the refusal without it is the login service's, tested there
    assert claims["azp"] == CLIENT and sorted(claims["groups"]) == ["approvers", "members"]
    assert claims["iss"] == issuer and "offline_access" in claims["realm_access"]["roles"]
    assert who.events == ["waiting", "settled:approved"]
    assert stored(store, issuer)


class Recorder(httpx.AsyncHTTPTransport):
    """The real transport, noting every refresh token the host sends."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []
        self.revoked: list[str] = []
        self.issued: list[str] = []  # the refresh tokens Keycloak handed out

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        m = re.search(rb"(?:^|&)refresh_token=([^&]+)", request.content)
        if m:
            self.sent.append(m.group(1).decode())
        m = re.search(rb"(?:^|&)token=([^&]+)", request.content)
        if m and request.url.path.endswith("/revoke"):
            self.revoked.append(m.group(1).decode())
        resp = await super().handle_async_request(request)
        if request.url.path.endswith("/token") and resp.status_code == 200:
            await resp.aread()
            if token := resp.json().get("refresh_token"):
                self.issued.append(token)
        return resp


async def test_refresh_rotates_and_the_old_token_is_never_used_again(issuer):
    store, who, clock, rec = keystore.Ephemeral(), Human("alice"), [time.time()], Recorder()
    lg = make(issuer, store, "alice", who, now=lambda: clock[0], http=httpx.AsyncClient(transport=rec))
    first = await lg.access_token()
    r1 = stored(store, issuer)
    clock[0] += 290  # 10 s left in the host's view: a refresh
    second = await lg.access_token()
    r2 = stored(store, issuer)
    assert second != first and r1 and r2 and r1 != r2
    assert who.events == ["waiting", "settled:approved"]  # no second approval
    clock[0] += 290
    await lg.access_token()
    r3 = stored(store, issuer)
    assert r3 and r3 not in (r1, r2)
    assert rec.sent == [r1, r2]  # each one sent once, never again once replaced


async def test_the_access_token_names_the_login_and_a_refresh_keeps_it(issuer):
    """#628 (RT-6.43 step 2): the login service grants a person's answer right only within 600 s
    of the token's `auth_time`, which the console reads from the access token, and which a
    refresh must keep (a renewal is no new login). The realm's default scopes put it into the
    access token (Keycloak 25 and later: the `basic` scope); this client stands for the
    console's, whose standard flow writes the same claim."""
    store, who, clock = keystore.Ephemeral(), Human("alice"), [time.time()]
    lg = make(issuer, store, "alice", who, now=lambda: clock[0])
    first = login.payload_of(await lg.access_token())
    at = first.get("auth_time")
    assert type(at) is int and 0 < at <= time.time() + 5, first.keys()
    await asyncio.sleep(1.1)        # a refresh a second later would carry a newer time if it moved it
    clock[0] += 290                 # 10 s left in the host's view: a refresh
    second = login.payload_of(await lg.access_token())
    assert second["iat"] > first["iat"] and second.get("auth_time") == at
    assert who.events == ["waiting", "settled:approved"]  # a refresh, no second approval


async def test_two_logins_on_one_directory_both_get_a_token_after_one_approval(issuer, tmp_path):
    files, who, rec = keystore.HostFile(tmp_path / "login"), Human("alice"), Recorder()
    one = make(issuer, files, "alice", who, http=httpx.AsyncClient(transport=rec))
    two = make(issuer, keystore.HostFile(tmp_path / "login"), "alice", who, http=httpx.AsyncClient(transport=rec))
    first, second = await asyncio.gather(one.access_token(), two.access_token())
    for token in (first, second):
        assert login.payload_of(token)["preferred_username"] == "alice"
    assert who.events == ["waiting", "settled:approved"]  # one approval
    assert len(rec.sent) == 1  # the second refreshed with what the first stored, not with its own old one


async def test_a_refresh_token_is_never_sent_twice_across_two_logins(issuer, tmp_path):
    files, who, rec, clock = keystore.HostFile(tmp_path / "login"), Human("alice"), Recorder(), [time.time()]
    one = make(issuer, files, "alice", who, now=lambda: clock[0], http=httpx.AsyncClient(transport=rec))
    two = make(issuer, files, "alice", Human("alice", answer=False), now=lambda: clock[0],
               http=httpx.AsyncClient(transport=rec))
    await one.access_token()
    r1 = stored(files, issuer)
    clock[0] += 290
    await one.access_token()          # sends r1, stores r2
    r2 = stored(files, issuer)
    await two.access_token()          # a second Login on the same file: it sends r2, never r1
    clock[0] += 290
    await one.access_token()          # and the first goes on with what the second stored
    assert r1 and r2 and rec.sent[:2] == [r1, r2]
    assert len(rec.sent) == len(set(rec.sent)) == 3
    assert who.events == ["waiting", "settled:approved"]


async def test_a_stored_refresh_token_resumes_without_a_new_approval(issuer, tmp_path):
    files = keystore.HostFile(tmp_path / "login")
    await make(issuer, files, "alice", Human("alice")).access_token()
    assert stored(files, issuer)
    again = Human("alice", answer=False)
    token = await make(issuer, files, "alice", again).access_token()
    assert login.payload_of(token)["preferred_username"] == "alice"
    assert again.events == []


async def test_a_revoked_refresh_token_starts_a_new_approval(issuer):
    store = keystore.Ephemeral()
    store.save(keystore.refresh_entry(issuer, CLIENT, "alice"), json.dumps(
        {"issuer": issuer, "client_id": CLIENT, "human": "alice", "token": "not-a-token-keycloak-knows"}))
    who = Human("alice")
    await make(issuer, store, "alice", who).access_token()
    assert who.events == ["waiting", "settled:approved"]


async def test_a_denied_approval(issuer):
    store, who = keystore.Ephemeral(), Human("alice", approve=False)
    with pytest.raises(login.ApprovalDenied):
        await make(issuer, store, "alice", who).access_token()
    assert who.events == ["waiting", "settled:denied"]
    assert stored(store, issuer) is None


async def test_an_expired_code(issuer):
    store, who = keystore.Ephemeral(), Human("alice", answer=False)
    short = login.Login(login.Settings(issuer, "agent-bus-short", "ephemeral"), store=store,
                        human=lambda: "alice", notifier=who)
    with pytest.raises(login.ApprovalExpired):
        await short.access_token()  # this client's device codes live 5 s
    assert who.events == ["waiting", "settled:expired"]
    assert stored(store, issuer) is None


async def test_approval_by_another_user_is_refused_and_the_tokens_are_dropped(issuer, caplog):
    store, who = keystore.Ephemeral(), Human("mallory")
    lg = make(issuer, store, "alice", who)
    with pytest.raises(login.WrongHuman):
        await lg.access_token()
    assert who.events == ["waiting", "refused", "settled:refused"]
    assert stored(store, issuer) is None
    assert re.search(r"eyJ", caplog.text) is None


async def test_mallorys_refresh_token_is_dropped_not_revoked(issuer):
    """#1317: the refused token is never stored and not revoked; it stays valid at Keycloak until its
    offline session lapses (`test_the_lifetimes_a_dropped_refused_token_has`)."""
    store, who, rec = keystore.Ephemeral(), Human("mallory"), Recorder()
    lg = make(issuer, store, "alice", who, http=httpx.AsyncClient(transport=rec))
    with pytest.raises(login.WrongHuman):
        await lg.access_token()
    assert rec.revoked == [] and len(rec.issued) == 1 and stored(store, issuer) is None
    assert (await _refresh(issuer, rec.issued[0], CLIENT)).status_code == 200


# #1315: Keycloak revokes a refresh token by its session and client, not by the token, so a
# revocation ends every login of the client approved in the same browser session.

def _sid(token: str) -> str:
    """The Keycloak session a refresh token belongs to (its `sid`)."""
    part = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["sid"]


# Keycloak's standard browser flow, as a realm without ADR-040's override has it: the second approval
# in the same browser joins the first one's Keycloak session. (`agent-bus` here asks for the password
# every time, and each approval gets a session of its own.)
SSO = "agent-bus-sso"


async def _refresh(issuer: str, token: str, client_id: str = SSO) -> httpx.Response:
    async with httpx.AsyncClient() as client:
        meta = (await client.get(f"{issuer}/.well-known/openid-configuration")).json()
        return await client.post(meta["token_endpoint"], data={
            "grant_type": "refresh_token", "refresh_token": token, "client_id": client_id})


async def _revoke_at_keycloak(issuer: str, token: str, client_id: str) -> None:
    """What the host sent until 0.131.0 (rotate, #1315) and 0.132.0 (a refused token, #1317)."""
    async with httpx.AsyncClient() as client:
        meta = (await client.get(f"{issuer}/.well-known/openid-configuration")).json()
        resp = await client.post(meta["revocation_endpoint"], data={
            "token": token, "token_type_hint": "refresh_token", "client_id": client_id})
    assert resp.status_code == 200, resp.text


async def _two_stores_one_browser(issuer: str, tmp_path: Path, http: httpx.AsyncClient
                                  ) -> tuple[login.Login, str, str]:
    """Two stores (two consoles or machines) approved by alice in a browser signed in to the realm:
    one Keycloak session.
    The first store's login, its refresh token and the second's."""
    browser = _Browser(http)
    # The browser is signed in to the realm already (the console's login, here the standard flow's
    # client): each device approval in it joins that Keycloak session.
    redirect = "http://127.0.0.1:49152/callback"
    await _sign_in(browser, _authorize_url(issuer, redirect, _pkce()[1], "console", SSO), redirect, "alice")
    one, two = keystore.HostFile(tmp_path / "one"), keystore.HostFile(tmp_path / "two")
    first = make(issuer, one, "alice", Human("alice", browser=browser), nkey="host", client=SSO)
    await first.access_token()
    await make(issuer, two, "alice", Human("alice", browser=browser), nkey="host", client=SSO).access_token()
    mine, other = stored(one, issuer, client=SSO), stored(two, issuer, client=SSO)
    assert mine and other and _sid(mine) == _sid(other), "the two approvals made two Keycloak sessions"
    return first, mine, other


async def test_a_rotate_leaves_the_other_logins_of_the_browser_session(issuer, tmp_path, monkeypatch):
    """RT-6.34 step 10 (#1315, the owner's choice A): a rotate on one store revokes nothing, so the
    other store, approved in the same browser session, still refreshes."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")  # no earlier store to take over
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        first, _, other = await _two_stores_one_browser(issuer, tmp_path, http)
        assert await first.rotate() == login.ROTATED
        while first._rotate_tasks:
            await asyncio.gather(*first._rotate_tasks, return_exceptions=True)
    resp = await _refresh(issuer, other)
    assert resp.status_code == 200, resp.text


async def test_the_old_revocation_ended_the_other_logins_of_the_browser_session(issuer, tmp_path, monkeypatch):
    """The cause of #1315, against the real Keycloak: what the rotate did until 0.131.0, revoking
    its stored token, ends the other store's login too, though that token was never revoked."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        _, mine, other = await _two_stores_one_browser(issuer, tmp_path, http)
        await _revoke_at_keycloak(issuer, mine, SSO)
    resp = await _refresh(issuer, other)
    assert resp.status_code == 400 and resp.json()["error"] == "invalid_grant", resp.text


# #1378: what the console and docs/join.md tell a person after a suspected theft.
@pytest.mark.parametrize("path,ended", [
    ("sessions?current=true", False),  # Device activity, every session: before Keycloak 26.5 online ones only
    (f"applications/{SSO}/consent", True)])  # Applications, Remove access
async def test_remove_access_ends_all_the_agents_logins_signing_out_does_not(issuer, path, ended):
    """Two logins in one Keycloak session and one in a session of its own, then the account page's own
    call. From Keycloak 26.5 on a sign-out ends offline logins too: turn the first case with the pin."""
    account, redirect = "account-console", f"{issuer}/account/"
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, tokens = _Browser(http), []
        verifier, challenge = _pkce()
        url = _authorize_url(issuer, redirect, challenge, "a", account).replace("+offline_access", "")
        back, _ = await _sign_in(browser, url, redirect, "alice")
        page = (await _exchange(issuer, _code_of(back), redirect, verifier, client=account)).json()
        for where in (browser, browser, _Browser(http)):
            store = keystore.Ephemeral()
            await make(issuer, store, "alice", Human("alice", browser=where), client=SSO).access_token()
            tokens.append(stored(store, issuer, client=SSO))
        assert len({_sid(t) for t in tokens}) == 2
        done = await http.delete(f"{issuer}/account/{path}", headers={
            "Authorization": f"Bearer {page['access_token']}", "Accept": "application/json"})
        assert done.status_code == 204, done.text
    assert [(await _refresh(issuer, t)).status_code for t in tokens] == [400 if ended else 200] * 3


async def test_after_remove_access_only_a_sign_out_gives_the_next_approval_a_new_session(issuer):
    """#1378: the login service refuses a copied Keycloak session (`sid`) for 30 minutes (theft.Guard).
    In a browser still signed in, the next approval joins that same session; after the account
    page's sign-out it gets a new one, so the hint says to sign out before approving."""
    account, redirect = "account-console", f"{issuer}/account/"
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser = _Browser(http)
        verifier, challenge = _pkce()
        url = _authorize_url(issuer, redirect, challenge, "a", account).replace("+offline_access", "")
        back, _ = await _sign_in(browser, url, redirect, "alice")
        page = (await _exchange(issuer, _code_of(back), redirect, verifier, client=account)).json()

        async def approve() -> str:
            store = keystore.Ephemeral()
            await make(issuer, store, "alice", Human("alice", browser=browser)).access_token()
            return _sid(stored(store, issuer))

        copied = await approve()
        done = await http.delete(f"{issuer}/account/applications/{CLIENT}/consent", headers={
            "Authorization": f"Bearer {page['access_token']}", "Accept": "application/json"})
        assert done.status_code == 204, done.text
        assert await approve() == copied
        await browser.go("GET", f"{issuer}/protocol/openid-connect/logout?" + urlencode({
            "client_id": account, "post_logout_redirect_uri": redirect, "id_token_hint": page["id_token"]}))
        assert await approve() != copied


@pytest.mark.parametrize("nkey", ["ephemeral", "host"])
async def test_both_nkey_stores_with_a_real_login(issuer, tmp_path, nkey):
    files = keystore.HostFile(tmp_path / "login")
    lg = make(issuer, files, "alice", Human("alice"), nkey=nkey)
    await lg.access_token()
    public = lg.nkey().public_key
    again = make(issuer, files, "alice", Human("alice", answer=False), nkey=nkey)
    assert (again.nkey().public_key == public) is (nkey == "host")
    assert (files.load(keystore.nkey_seed_entry(issuer, CLIENT)) is not None) is (nkey == "host")
    assert stored(files, issuer)  # the refresh token persists either way


# The authorization code with PKCE to the host's loopback (ADR-040 points 5 and 6): the realm's
# client `agent-bus` takes a redirect to 127.0.0.1 on any port and no other host; its browser flow
# is overridden to ask for the password every time, so a Keycloak session in the browser (the
# console's) never hands a code to whoever starts a sign-in on this machine; and a code issued for
# a challenge is worth nothing without its verifier.


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def _authorize_url(issuer: str, redirect: str, challenge: str, state: str, client: str = CLIENT) -> str:
    query = {"client_id": client, "response_type": "code", "scope": "openid offline_access",
             "redirect_uri": redirect, "state": state}
    if challenge:
        query |= {"code_challenge": challenge, "code_challenge_method": "S256"}
    return f"{issuer}/protocol/openid-connect/auth?{urlencode(query)}"


def _fill(form: dict, user: str) -> dict:
    data = dict(form["fields"])
    if "username" in data or "password" in data:
        data["username"], data["password"] = user, PASSWORDS[user]
    elif "accept" in form["buttons"]:
        data["accept"] = form["buttons"]["accept"] or "Yes"
    return data


async def _sign_in(browser: _Browser, url: str, redirect: str, user: str) -> tuple[httpx.Response, int]:
    """Log in and consent as a person in a browser; the redirect to `redirect`, unfollowed, and how
    many forms the person was shown on the way (0: Keycloak sent the code without asking)."""
    page = await browser.go("GET", url, stop_at=redirect)
    for shown in range(6):
        if _redirect_of(page):
            return page, shown
        parser = _Form()
        parser.feed(page.text)
        assert parser.forms, f"Keycloak stopped on {page.status_code}"
        form = parser.forms[0]
        page = await browser.go("POST", str(page.url.join(form["action"])), data=_fill(form, user),
                                stop_at=redirect)
    raise AssertionError("Keycloak's forms did not end")


async def _exchange(issuer: str, code: str, redirect: str, verifier: str | None,
                    client: str = CLIENT) -> httpx.Response:
    form = {"grant_type": "authorization_code", "client_id": client, "code": code, "redirect_uri": redirect}
    if verifier is not None:
        form["code_verifier"] = verifier
    async with httpx.AsyncClient(timeout=30) as client_http:
        return await client_http.post(f"{issuer}/protocol/openid-connect/token", data=form)


def _code_of(back: httpx.Response) -> str:
    return parse_qs(urlsplit(back.headers["location"]).query)["code"][0]


@pytest.mark.parametrize("port", [49152, 61999])
async def test_the_loopback_redirect_takes_any_port_and_gives_the_token(issuer, port):
    redirect = f"http://127.0.0.1:{port}/callback"
    verifier, challenge = _pkce()
    state = secrets.token_urlsafe(16)
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        back, _ = await _sign_in(_Browser(http), _authorize_url(issuer, redirect, challenge, state),
                                 redirect, "alice")
    target = urlsplit(back.headers["location"])
    assert f"{target.scheme}://{target.netloc}{target.path}" == redirect
    assert parse_qs(target.query)["state"] == [state]
    ok = await _exchange(issuer, _code_of(back), redirect, verifier)
    assert ok.status_code == 200, ok.text
    tokens = ok.json()
    claims = login.payload_of(tokens["access_token"])
    assert claims["preferred_username"] == "alice" and claims["azp"] == CLIENT
    assert CLIENT in (claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]])
    assert sorted(claims["groups"]) == ["approvers", "members"]
    assert tokens["refresh_token"] and "offline_access" in tokens.get("scope", "").split()


@pytest.mark.parametrize("client,forms_again", [("agent-bus-sso", 0), (CLIENT, 1)])
async def test_a_second_sign_in_in_the_same_browser_asks_again_only_with_the_override(issuer, client,
                                                                                    forms_again):
    # The review's must-fix on #1281: with a Keycloak session in the browser (the console's, the
    # same realm) and the consent stored after the first join, the standard browser flow sends the
    # code at once, without any page, to whoever opened the URL with a loopback of their own and a
    # verifier of their own. `agent-bus-sso` has the bus's settings without the override and shows
    # that it happens; `agent-bus`, with the browser flow overridden to the password form, shows it
    # does not (ADR-040 point 6).
    redirect = "http://127.0.0.1:50003/callback"
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser = _Browser(http)
        _, first = await _sign_in(browser, _authorize_url(issuer, redirect, _pkce()[1], "a", client),
                                  redirect, "alice")
        assert first >= 1
        mallory_verifier, challenge = _pkce()
        back, shown = await _sign_in(browser, _authorize_url(issuer, redirect, challenge, "b", client),
                                     redirect, "alice")
    assert shown == forms_again
    if client != CLIENT:  # the silent code is real: it buys the person's offline token
        ok = await _exchange(issuer, _code_of(back), redirect, mallory_verifier, client=client)
        assert ok.status_code == 200 and ok.json()["refresh_token"]


async def test_a_sign_in_without_a_page_is_refused_by_the_override(issuer):
    # `prompt=none` asks Keycloak to sign in from the session alone; the overridden flow has no
    # cookie step, so even with alice's session in the browser the answer is login_required.
    redirect = "http://127.0.0.1:50005/callback"
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser = _Browser(http)
        await _sign_in(browser, _authorize_url(issuer, redirect, _pkce()[1], "a"), redirect, "alice")
        back = await browser.go("GET", _authorize_url(issuer, redirect, _pkce()[1], "b") + "&prompt=none",
                                stop_at=redirect)
    assert "error=login_required" in back.headers["location"] and "code=" not in back.headers["location"]


async def test_the_device_page_asks_for_the_password_again_with_a_session(issuer):
    # The device login's page runs the same overridden flow: a Keycloak session in the browser
    # never approves a device code by itself.
    redirect = "http://127.0.0.1:50006/callback"
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser = _Browser(http)
        await _sign_in(browser, _authorize_url(issuer, redirect, _pkce()[1], "a"), redirect, "alice")
        async with httpx.AsyncClient(timeout=30) as api:
            grant = (await api.post(f"{issuer}/protocol/openid-connect/auth/device",
                                    data={"client_id": CLIENT, "scope": "openid offline_access"})).json()
        page = await browser.go("GET", grant["verification_uri"])
        parser = _Form()
        parser.feed(page.text)
        form = parser.forms[0]
        data = dict(form["fields"]) | {"device_user_code": grant["user_code"]}
        page = await browser.go("POST", str(page.url.join(form["action"])), data=data)
    parser = _Form()
    parser.feed(page.text)
    assert parser.forms and "password" in parser.forms[0]["fields"], page.text[:300]


@pytest.mark.parametrize("verifier", [None, "another"])
async def test_a_code_without_its_verifier_buys_nothing_and_is_spent(issuer, verifier):
    # RFC 7636, for a code issued for a challenge (the host always sends one): whoever reads the
    # redirect gets no token without the verifier, which never leaves the MCP server; Keycloak
    # spends the code on the failed try, so the host's own exchange fails too and it starts over.
    redirect = "http://127.0.0.1:50002/callback"
    right, challenge = _pkce()
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        back, _ = await _sign_in(_Browser(http), _authorize_url(issuer, redirect, challenge, "s"),
                                 redirect, "alice")
    code = _code_of(back)
    wrong = _pkce()[0] if verifier == "another" else None
    assert (await _exchange(issuer, code, redirect, wrong)).status_code == 400
    assert (await _exchange(issuer, code, redirect, right)).status_code == 400


async def test_a_code_issued_without_a_challenge_needs_no_verifier(issuer):
    # PKCE is optional at the client (the device grant would demand it too): a code asked for
    # without a challenge is exchanged without a verifier. Only the host's own requests carry one;
    # the protection against a sign-in started by someone else is the password form above.
    redirect = "http://127.0.0.1:50004/callback"
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        back, _ = await _sign_in(_Browser(http), _authorize_url(issuer, redirect, "", "s"), redirect, "alice")
    assert (await _exchange(issuer, _code_of(back), redirect, None)).status_code == 200


@pytest.mark.parametrize("redirect", [
    "http://evil.example/callback",
    "http://127.0.0.1.evil.example/callback",
    "http://127.0.0.1@evil.example/callback",
    "https://127.0.0.1:8443/callback",
    "http://localhost:50000/callback",
    "http://[::1]:50000/callback",
])
async def test_a_redirect_to_any_other_host_is_refused(issuer, redirect):
    _, challenge = _pkce()
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as client:
        resp = await client.get(_authorize_url(issuer, redirect, challenge, "s"))
    # Keycloak shows its own error page and sends nobody to the redirect.
    assert resp.status_code == 400 and "location" not in resp.headers, (resp.status_code, resp.headers)
    assert "redirect_uri" in resp.text


async def test_the_device_login_stays_without_pkce(issuer):
    # A host before ADR-040 asks for its device code without PKCE. Keycloak 26 applies a client's
    # "PKCE required" to the device grant too and would refuse every such host (invalid_request),
    # so the client leaves PKCE optional and the host sends S256 itself (ADR-040 point 6).
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.post(f"{issuer}/protocol/openid-connect/auth/device",
                                 data={"client_id": CLIENT, "scope": "openid offline_access"})
    assert resp.status_code == 200 and resp.json()["device_code"], resp.text


# #1317: a refused token is dropped, no longer revoked. Each approver's browser is signed in to the
# realm first (the console's sign-in, the standard flow's client): only then do the device approvals
# in it join one Keycloak session, which the revocation used to end. A second browser, signed in too,
# is the contrast.

LOOPBACK = "http://127.0.0.1:49152/callback"


async def _signed_in_browser(issuer: str, http: httpx.AsyncClient, user: str, *, keep: bool = False
                             ) -> tuple[_Browser, str]:
    """A browser signed in to the realm as `user` (the console's sign-in, as in
    `_two_stores_one_browser`), and with `keep` the refresh token of an online sign-in of the same
    client in that browser session (no offline_access asked), else ""."""
    browser = _Browser(http)
    await _sign_in(browser, _authorize_url(issuer, LOOPBACK, _pkce()[1], "console", SSO), LOOPBACK, user)
    if not keep:
        return browser, ""
    verifier, challenge = _pkce()
    url = _authorize_url(issuer, LOOPBACK, challenge, "online", SSO).replace("+offline_access", "")
    back, _ = await _sign_in(browser, url, LOOPBACK, user)
    resp = await _exchange(issuer, _code_of(back), LOOPBACK, verifier, client=SSO)
    assert resp.status_code == 200, resp.text
    return browser, resp.json()["refresh_token"]


async def _own_logins(issuer: str, browser: _Browser, user: str, client: str, n: int = 2) -> list[str]:
    """`n` good logins of `user`'s own agents, approved in `browser`: their refresh tokens."""
    tokens = []
    for _ in range(n):
        store = keystore.Ephemeral()
        await make(issuer, store, user, Human(user, browser=browser), client=client).access_token()
        token = stored(store, issuer, human=user, client=client)
        assert token
        tokens.append(token)
    return tokens


async def _codes(issuer: str, tokens: list[str], client: str) -> list[int]:
    return [(await _refresh(issuer, t, client)).status_code for t in tokens]


@pytest.mark.parametrize("client", [CLIENT, SSO])
async def test_a_wrong_human_approval_leaves_the_approvers_other_logins_of_the_browser_session(issuer, client):
    """#1317 case a: alice approves, in her signed-in browser, a login that waits for mallory
    (`WrongHuman`). Nothing is revoked, so alice's own logins of that browser session keep refreshing,
    as does that of her other browser, and so does the dropped token. The revocation sent until
    0.132.0 ends the logins of that browser session, not the other one's."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        mine = await _own_logins(issuer, browser, "alice", client)
        other, _ = await _signed_in_browser(issuer, http, "alice")
        elsewhere = await _own_logins(issuer, other, "alice", client, 1)
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "mallory", Human("alice", browser=browser), client=client,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.WrongHuman):
            await lg.access_token()
    assert rec.revoked == [] and len(rec.issued) == 1
    refused = rec.issued[0]
    assert {_sid(t) for t in mine} == {_sid(refused)} != {_sid(elsewhere[0])}
    assert await _codes(issuer, mine + elsewhere + [refused], client) == [200, 200, 200, 200]
    await _revoke_at_keycloak(issuer, refused, client)
    assert await _codes(issuer, mine + elsewhere, client) == [400, 400, 200]


async def test_an_approver_without_the_role_gets_no_token_so_nothing_is_revoked(issuer):
    """#1317 case b, a person without the realm role: Keycloak itself issues no offline token to nora
    (`not_allowed`), so the host gets nothing to refuse or revoke (`NoRole` is never reached), and her
    sign-ins of the client in that browser session and in another one keep refreshing."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, console = await _signed_in_browser(issuer, http, "nora", keep=True)
        _, other_console = await _signed_in_browser(issuer, http, "nora", keep=True)
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "nora", Human("nora", browser=browser), client=SSO,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.LoginError, match="not_allowed") as refused:
            await lg.access_token()
    assert not isinstance(refused.value, login.NoRole)
    assert rec.revoked == []
    assert await _codes(issuer, [console, other_console], SSO) == [200, 200]


# A client whose tokens carry no realm roles (no `roles` scope): every token of it is refused with
# `NoRole`, so a person has no good login of it; what its revocation can reach is their logins of
# other clients in the same browser session.
NOROLES = "agent-bus-noroles"


async def test_a_no_role_approval_is_dropped_and_leaves_the_approvers_logins_of_the_browser_session(issuer):
    """#1317 case b, a token without the realm role: alice approves, in her signed-in browser, a login
    of a client without the `roles` scope (`NoRole`). Nothing is revoked; her own logins of
    `agent-bus-sso` in the same Keycloak session keep refreshing, as does that of her other browser.
    The revocation sent until 0.132.0 ended only its own client there."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        mine = await _own_logins(issuer, browser, "alice", SSO)
        other, _ = await _signed_in_browser(issuer, http, "alice")
        elsewhere = await _own_logins(issuer, other, "alice", SSO, 1)
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "alice", Human("alice", browser=browser), client=NOROLES,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.NoRole):
            await lg.access_token()
    assert rec.revoked == [] and len(rec.issued) == 1
    refused = rec.issued[0]
    assert {_sid(t) for t in mine} == {_sid(refused)} != {_sid(elsewhere[0])}
    assert await _codes(issuer, mine + elsewhere, SSO) == [200, 200, 200]
    assert (await _refresh(issuer, refused, NOROLES)).status_code == 200
    await _revoke_at_keycloak(issuer, refused, NOROLES)
    assert await _codes(issuer, mine + elsewhere, SSO) == [200, 200, 200]
    assert (await _refresh(issuer, refused, NOROLES)).status_code == 400


@pytest.mark.parametrize("after", ["held", "rotated"])
async def test_a_dialog_code_while_a_login_is_held_is_refused_and_revokes_nothing(issuer, tmp_path, monkeypatch,
                                                                                  after):
    """#1317 case c: the dialog's sign-in (`take_code`), in the same signed-in browser, while the
    login holds a token or after a rotate: refused, and nothing is revoked, so alice's other logins
    of that browser session, and of another one, keep refreshing."""
    monkeypatch.setenv("CORRAL_SANDBOX", "1")
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        rec = Recorder()
        first = make(issuer, keystore.HostFile(tmp_path / "one"), "alice", Human("alice", browser=browser),
                     nkey="host", client=SSO, http=httpx.AsyncClient(transport=rec))
        await first.access_token()
        mine = await _own_logins(issuer, browser, "alice", SSO)
        other, _ = await _signed_in_browser(issuer, http, "alice")
        elsewhere = await _own_logins(issuer, other, "alice", SSO, 1)
        if after == "rotated":
            assert await first.rotate() == login.ROTATED
            while first._rotate_tasks:
                await asyncio.gather(*first._rotate_tasks, return_exceptions=True)
        verifier, challenge = _pkce()
        back, _ = await _sign_in(browser, _authorize_url(issuer, LOOPBACK, challenge, "dialog", SSO), LOOPBACK,
                                 "alice")
        with pytest.raises(login.LoginError) as refused:
            await first.take_code(_code_of(back), LOOPBACK, verifier)
    assert str(refused.value) == (login.ROTATED_RESTART if after == "rotated" else "already signed in")
    assert rec.revoked == []
    assert len({_sid(t) for t in mine}) == 1
    assert await _codes(issuer, mine + elsewhere, SSO) == [200, 200, 200]


async def test_the_lifetimes_a_dropped_refused_token_has(issuer):
    """#1317: a refused refresh token is an offline one with no `exp`, so it lasts as long as its
    offline session: the realm's idle timeout (30 days here, no maximum); its access token 300 s."""
    async with httpx.AsyncClient(follow_redirects=False, timeout=30) as http:
        browser, _ = await _signed_in_browser(issuer, http, "alice")
        rec = Recorder()
        lg = make(issuer, keystore.Ephemeral(), "mallory", Human("alice", browser=browser), client=SSO,
                  http=httpx.AsyncClient(transport=rec))
        with pytest.raises(login.WrongHuman):
            await lg.access_token()
        base = issuer.rsplit("/realms/", 1)[0]
        admin = (await http.post(f"{base}/realms/master/protocol/openid-connect/token", data={
            "grant_type": "password", "client_id": "admin-cli", "username": "admin",
            "password": "admin-test-only"})).json()["access_token"]
        realm = (await http.get(f"{base}/admin/realms/bus", headers={"Authorization": f"Bearer {admin}"})).json()
    assert rec.revoked == []
    claims = login.payload_of(rec.issued[0])
    print(f"#1317 lifetimes: refresh typ={claims.get('typ')} exp={claims.get('exp')} "
          f"offlineSessionIdleTimeout={realm.get('offlineSessionIdleTimeout')} "
          f"offlineSessionMaxLifespanEnabled={realm.get('offlineSessionMaxLifespanEnabled')} "
          f"offlineSessionMaxLifespan={realm.get('offlineSessionMaxLifespan')} "
          f"accessTokenLifespan={realm.get('accessTokenLifespan')}", flush=True)
    assert claims.get("typ") == "Offline" and "exp" not in claims
    assert realm["offlineSessionIdleTimeout"] == 30 * 24 * 3600
    assert realm["offlineSessionMaxLifespanEnabled"] is False
    assert realm["accessTokenLifespan"] == 300
