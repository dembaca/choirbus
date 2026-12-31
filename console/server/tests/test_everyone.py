"""Every person logs in to the console (the owner's decision, ask n1:ai-agent-bus-dev:12489):
the pages for their own homes are open under the bus's own login rule, which the login
service checks on each call (RT-6.50 step 1); today's views, their reads of the bus and
the person's NATS reader stay with the operators group (RT-6.43). The join URL's page
(ADR-028, RT-6.51) and the Homes page's calls to the login service as the person
(``homes``), with one refresh chain per login (``auth.Keys``).
"""
from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import logging
import time
import unittest.mock as mock
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from choirbus import joinfile
from console_server import app, auth, homes, join, nats_read, served
from console_server.app import Console
from console_server.nats_read import PersonReader
from test_http import _open_stream, get
from test_person import SETTINGS, Dialer, logged_in, record, until

SITE = "http://127.0.0.1:8747"
HTTPS = dataclasses.replace(SETTINGS, public_url="https://console.example/bus",
                            directory_api="https://authd.example:8443")


def access(exp_in: float = 300.0, sub: str = "sub-pat") -> str:
    def part(doc: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(doc).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'RS256'})}.{part({'exp': time.time() + exp_in, 'sub': sub})}.sig"


PAT = auth.Operator(username="pat", display="Pat", groups=("staff",), sub="sub-pat")


async def person_login(c: Console, who: auth.Operator = PAT,
                       first: str | None = None, dialer: Dialer | None = None) -> str:
    """A login of a person outside the operators group; returns the session cookie. Its
    member's reader (ADR-035) connects through `dialer` (a fresh one by default)."""
    dialer = dialer or Dialer()
    async def fake_exchange(*a: Any, **k: Any) -> auth.Tokens:
        return auth.Tokens(first or access(), "pat-refresh")

    async def fake_verify(*a: Any, **k: Any) -> auth.Operator:
        return who
    status, headers, _b = await get(c, "/login")
    state = parse_qs(urlsplit(headers["location"]).query)["state"][0]  # type: ignore[arg-type]
    flow = next(v for v in headers["__set-cookie__"]  # type: ignore[attr-defined]
                if v.startswith("choirbus_flow_")).split(";")[0]
    with mock.patch.object(auth, "exchange", fake_exchange), \
            mock.patch.object(auth, "verify", fake_verify), \
            mock.patch.object(PersonReader, "dial", lambda self, *a: dialer(self, *a)):
        status, headers, _b = await get(c, f"/callback?code=x&state={state}", cookie=flow)
        assert status == 303
        cookie = next(v for v in headers["__set-cookie__"]  # type: ignore[attr-defined]
                      if v.startswith("choirbus_session=")).split(";")[0]
        view = c.sessions.view(cookie.split("=", 1)[1])
        if view.reader is not None:
            await until(lambda: view.reader.connects >= 1 or view.reader.state != "connecting")
    return cookie


async def started(settings: Any) -> Console:
    c = Console(settings)
    c.endpoints = auth.Endpoints(issuer=settings.issuer,
                                 authorization="http://127.0.0.1:8747/kc/auth",
                                 token="http://127.0.0.1:8747/kc/token",
                                 jwks="http://127.0.0.1:8747/kc/certs")

    async def discover(issuer: str) -> auth.Endpoints:
        return c.endpoints  # type: ignore[return-value]
    await c.start(discover=discover)
    return c


@pytest.fixture
async def console():
    c = await started(SETTINGS)
    try:
        yield c
    finally:
        await c.stop()


@pytest.fixture
async def secure():
    c = await started(HTTPS)
    try:
        yield c
    finally:
        await c.stop()


async def post(c: Console, path: str, body: Any, cookie: str = "",
               origin: str = SITE, ctype: str = "application/json") -> tuple[int, Any]:
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    reader, writer = await asyncio.open_connection("127.0.0.1", c._http.bound_port)  # type: ignore[union-attr]
    head = (f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(raw)}\r\nOrigin: {origin}\r\nSec-Fetch-Site: same-origin\r\n")
    if cookie:
        head += f"Cookie: {cookie}\r\n"
    writer.write(head.encode() + b"\r\n" + raw)
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    top, _sep, rest = data.partition(b"\r\n\r\n")
    return int(top.split()[1]), (json.loads(rest) if rest else None)


# --- the login: everyone in, the operators group for today's views ------------------------

async def test_a_person_outside_the_group_logs_in_with_a_members_reader(console: Console) -> None:
    """ADR-035 points 1 and 5: a member's session reads with a reader of her own, which names
    the kind person-read at the connect and subscribes to no stats; it opens the fleet, asks,
    prompts, notices with their "Seen", goals, groups and the graph, and nothing else of today's views."""
    dialer = Dialer()
    cookie = await person_login(console, dialer=dialer)
    view = console.sessions.views()[0]
    reader = view.reader
    assert reader is not None and reader.member and view.keys is not None
    assert reader.connect_name == "person-read" and view.fleet.presence_only
    assert view.sender is not None       # the send-only credential's key stays, one connection a send
    conn = dialer.conns[0]
    assert reader.deliver_stats not in conn.subs
    assert set(conn.subs) == {reader.deliver_presence, reader.deliver_goals, reader.deliver_askcards,
                              reader.deliver_prompts, reader.deliver_trust, reader.deliver_notices,
                              reader.deliver_req}   # #796: the request answers' wildcard
    await conn.subs[reader.deliver_presence](record(reader, 1))
    status, _h, body = await get(console, "/v1/me", cookie=cookie)
    me = json.loads(body)
    assert status == 200 and me["operator"] is False and me["username"] == "pat"
    assert me["member_view"] is True
    assert me["homes"] is False        # no CB_CONSOLE_DIRECTORY_API in these settings
    for path in ("/v1/asks", "/v1/prompts", "/v1/notices", "/v1/groups?by=none&scope=everyone",
                 "/v1/goals", "/v1/graph?scope=everyone"):
        status, _h, _b = await get(console, path, cookie=cookie)
        assert status == 200, path
    # the stats, the metrics and the services stay the operators'; a member's thread
    # read is the login service's to check at every read (#796), and this console names
    # no login service: 501, not the operators' refusal
    for path in ("/v1/stats", "/v1/agent-stats", "/v1/services", "/metrics"):
        status, _h, body = await get(console, path, cookie=cookie)
        assert status == 403, path
        assert json.loads(body) == {"error": "the operators group's view"}, path
    status, _h, body = await get(console, "/v1/threads/x", cookie=cookie)
    assert status == 501 and "off" in json.loads(body)["error"]
    # #1341: her session may answer (an empty body: 400, nothing sent), her credential decides
    # where; this one's record names none; the "Seen" is hers (an unknown key: 404, nothing sent)
    assert me["member_answers"] == "none"
    status, doc = await post(console, "/v1/asks/answer", {}, cookie)
    assert status == 400 and doc["state"] == "body"
    status, _doc = await post(console, "/v1/notices/confirm?id=" + "k" * 16, {}, cookie)
    assert status in (400, 404)
    assert conn.published == []
    # the logout drops the session's tokens
    await get(console, "/logout", cookie=cookie, method="POST", origin=SITE)
    assert view.keys is None


async def test_an_operator_keeps_the_views_and_one_refresh_chain(console: Console) -> None:
    dialer = Dialer()
    cookie = await logged_in(console, dialer)
    view = console.sessions.views()[0]
    assert view.reader is not None and view.keys is not None
    status, _h, body = await get(console, "/v1/me", cookie=cookie)
    assert json.loads(body)["operator"] is True
    # RT-6.52: the login's own anchor when its record is there, never the login name
    assert "anchor" not in json.loads(body) or json.loads(body)["anchor"] == view.anchor()
    status, _h, _b = await get(console, "/v1/groups?by=none", cookie=cookie)
    assert status == 200
    # the reader's renewal goes through the session's one holder of the tokens
    seen: list[str] = []

    async def renew(sub: str, refresh: str, in_group: bool = True) -> auth.Tokens:
        seen.append(refresh)
        assert in_group
        return auth.Tokens(access(), f"r{len(seen)}")
    console._renew = renew  # type: ignore[method-assign]
    await view.keys.refresh()                     # e.g. the proxy, first
    tokens = await view.reader._renew("login-refresh")   # the reader with its stale one
    assert seen == ["login-refresh", "r1"] and tokens.refresh == "r2"


async def test_a_renewal_outside_the_group_ends_an_operators_session(console: Console) -> None:
    calls: list[bool] = []

    async def refresh(*a: Any, **k: Any) -> auth.Tokens:
        return auth.Tokens(access(), "r")

    async def verify(*a: Any, **k: Any) -> auth.Operator:
        return PAT
    console.endpoints = console.endpoints  # discovered in the fixture
    with mock.patch.object(auth, "refresh", refresh), mock.patch.object(auth, "verify", verify):
        with pytest.raises(auth.Refused, match="no longer in the operators group"):
            await console._renew("sub-pat", "x", True)
        calls.append(True)
        tokens = await console._renew("sub-pat", "x", False)   # a person's session: fine
    assert tokens.refresh == "r" and calls


# --- auth.Keys: one holder, renewed before a call, gone at the end -------------------------

async def test_keys_renew_near_the_expiry_and_end_on_a_refusal() -> None:
    renewals: list[str] = []

    async def renew(refresh: str) -> auth.Tokens:
        renewals.append(refresh)
        if refresh == "refused":
            raise auth.Refused("token endpoint refused the refresh")
        return auth.Tokens(access(), "refused" if len(renewals) == 2 else "next")
    fresh = access()
    keys = auth.Keys(auth.Tokens(fresh, "first"), renew)
    assert await keys.access() == fresh and renewals == []
    keys = auth.Keys(auth.Tokens(access(exp_in=10), "first"), renew)   # within the margin
    assert await keys.access() != fresh and renewals == ["first"]
    await keys.refresh()
    with pytest.raises(auth.Refused):
        await keys.refresh()                     # the realm refuses: the tokens go
    with pytest.raises(auth.Refused):
        await keys.access()
    keys = auth.Keys(auth.Tokens("not.a.jwt", "x"), renew)
    keys.drop()
    with pytest.raises(auth.Refused, match="session ended"):
        await keys.access()


# --- the join URL's page (ADR-028, RT-6.51) ------------------------------------------------

async def test_the_join_page_is_public_plain_and_names_no_fingerprint(secure: Console) -> None:
    status, headers, body = await get(secure, "/join/payments-dev?owner=alice")
    assert status == 200 and str(headers["content-type"]).startswith("text/html")
    assert b"<script" not in body
    text = body.decode()
    url = "https://console.example/bus/join/payments-dev?owner=alice"
    assert "export CB_JOIN_URL=&#x27;" + url + "&#x27;" in text and "choirbus join" not in text
    assert "export CB_RESPONSIBLE_HUMAN=&#x27;alice&#x27;" in text and "/choirbus:join" in text
    assert "_choirbus.console.example" in text and "fingerprint" in text
    assert "v=cb1" not in text and "fp=" not in text
    # the URL it shows is one the host's parser takes, as made
    got = joinfile.parse_url(url)
    assert (got.console, got.home, got.owner) == ("https://console.example/bus",
                                                   "payments-dev", "alice")
    status, _h, body = await get(secure, "/join")
    assert status == 200 and b"default home" in body


async def test_the_join_page_says_where_the_second_line_is_needed(secure: Console) -> None:
    """#1370, RT-6.51 steps 5 and 11: a block for each line, the owner's under the list of where
    the host needs it (hostjoin.keeps_code_out); none where the URL names no owner."""
    text = (await get(secure, "/join/dev?owner=alice"))[2].decode()
    enough, _, needed = text.partition("<strong>Set this line too</strong>")
    needed, _, after = needed.partition(
        "<pre><code>export CB_RESPONSIBLE_HUMAN=&#x27;alice&#x27;</code></pre>")
    assert "/join/dev?owner=alice&#x27;</code></pre>" in enough
    assert "enough in Claude Code on your own machine, and in OpenCode and pi" in enough
    for where in ("Cursor", "Codex", "Vibe", "any cloud session", "<code>opencode run</code>",
                  "OpenCode desktop app", "pi in print or RPC mode"):
        assert where in needed, where
    assert "without the second line the session stays off the bus" in after
    body = (await get(secure, "/join"))[2]
    assert b"CB_RESPONSIBLE_HUMAN" not in body and b"Set this line too" not in body


async def test_the_join_page_refuses_what_the_host_would(secure: Console) -> None:
    for path in ("/join/Bad_Home", "/join/a%2Fb", "/join/x?owner=-bad", "/join/" + "a" * 65):
        status, _h, body = await get(secure, path)
        assert status == 400, path
        assert b"not a join URL" in body and b"Bad_Home" not in body
    status, _h, _b = await get(secure, "/join/")
    assert status == 404


async def test_the_join_page_shares_the_served_settings_rate_bound(secure: Console) -> None:
    secure.bound = served.Bound(global_per_min=2)
    statuses = [(await get(secure, "/join"))[0], (await get(secure, "/settings/v1"))[0],
                (await get(secure, "/join/dev"))[0]]
    assert statuses == [200, 200, 429]


def test_join_urls_are_the_hosts_and_the_environment_lines() -> None:
    made = join.make("https://console.example/bus/", "dev", "alice")
    assert made.url == "https://console.example/bus/join/dev?owner=alice"
    assert made.record == "_choirbus.console.example"
    assert join.command(made) == ["export CB_JOIN_URL='" + made.url + "'",
                                  "export CB_RESPONSIBLE_HUMAN='alice'"]     # ADR-038 point 1;
    # both, whatever the harness: older web bundles show them as they are (#1370)
    assert join.command(join.make("https://console.example/bus/")) == [
        "export CB_JOIN_URL='https://console.example/bus/join'"]          # no owner, no line
    assert join.make("https://10.0.0.1").record == ""                     # an IP: no record
    with pytest.raises(joinfile.Refused):
        join.make("http://127.0.0.1:8747")                                # https only


# --- the Homes page's calls: as the person, a fixed table ----------------------------------

class Authd:
    """The login service's person routes as a mock transport."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, str, bytes]] = []
        self.answers: dict[tuple[str, str], tuple[int, Any, dict[str, str]]] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append((request.method, request.url.path,
                           request.headers.get("authorization", ""),
                           request.headers.get("if-match", ""), request.content))
        status, doc, headers = self.answers.get((request.method, request.url.path),
                                                (200, {}, {}))
        return httpx.Response(status, json=doc, headers=headers)


async def homes_login(c: Console) -> tuple[str, Authd]:
    authd = Authd()
    c.directory = homes.Directory(c.settings, transport=httpx.MockTransport(authd))
    return await person_login(c), authd


async def test_the_homes_list_is_the_persons_own_with_add_agents(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    authd.answers[("GET", "/v1/homes")] = (200, {
        "owned": [{"name": "dev", "owner": "sub-pat", "members": ["sub-pat"]},
                  {"name": "old", "owner": "sub-pat", "retired": {"by": "sub-pat"}}],
        "offered": [], "member": [{"name": "team", "owner": "sub-eve", "state": "active"},
                                  {"name": "paused", "owner": "sub-eve", "state": "halted"},
                                  {"name": "gone", "owner": "sub-eve", "state": "retired"}],
        "names": {"sub-pat": "pat", "sub-eve": "eve"}}, {})
    status, _h, body = await get(secure, "/v1/homes", cookie=cookie)
    doc = json.loads(body)
    assert status == 200 and doc["names"] == {"sub-pat": "pat", "sub-eve": "eve"}
    # #927: the homes she belongs to pass as the login service answers
    assert [h["name"] for h in doc["member"]] == ["team", "paused", "gone"]
    # they get a join too, a retired one none; ?owner= is who joins (pat), never the home's owner (eve)
    assert sorted(doc["join"]) == ["dev", "paused", "team"]
    assert doc["join"]["team"]["url"] == "https://console.example/bus/join/team?owner=pat"
    lines = "\n".join(doc["join"]["team"]["commands"]).replace("'", "")
    assert "export CB_RESPONSIBLE_HUMAN=pat" in lines and "eve" not in lines
    assert doc["join"]["dev"]["url"] == "https://console.example/bus/join/dev?owner=pat"
    assert doc["join"]["dev"]["record"] == "_choirbus.console.example"
    assert "old" not in doc["join"]                       # a retired home adds no agents
    method, path, bearer, _m, _b = authd.calls[0]
    assert (method, path) == ("GET", "/v1/homes") and bearer.startswith("Bearer ")
    status, _h, body = await get(secure, "/v1/me", cookie=cookie)
    me = json.loads(body)
    assert me["homes"] is True and me["join"]["owner"] == "pat"
    # #799: this console pins no verified release and serves no marketplace: both null, the name
    assert me["join"]["release"] is None and me["join"]["marketplace"] is None
    assert me["join"]["marketplace_name"] == "choirbus"
    assert "fingerprint" not in json.dumps(me)


async def test_a_person_reads_her_own_agents_as_the_login_service_lists_them(secure: Console) -> None:
    """#927 (RT-6.50 step 10): the console passes the login service's list for her token, cut to
    name, home and last credential; nothing she sent chooses whose agents they are."""
    cookie, authd = await homes_login(secure)
    authd.answers[("GET", "/v1/my-agents")] = (200, {"agents": [
        {"name": "agent-a", "home": "dev", "last_login": 1790000000, "owner": "pat.k", "trusted": ["x.k"],
         "alias": "pat-bus-ab12", "follows": False, "pinned": True,
         "approvals": {"level": "host", "until": 1790500000, "iat": 1790000000, "asks": ["n1:dev:7"]},
         "foreign_requests": {"iat": 1790000001, "later": 1}},
        {"name": "agent-b", "alias": "Not A Name!", "follows": "yes", "pinned": True},
        {"name": "agent-c", "alias": 7, "pinned": True, "approvals": {"level": "later"}},
        {"home": "dev"}, "junk"]}, {})
    status, _h, body = await get(secure, "/v1/my-agents?owner=someone-else", cookie=cookie)
    assert status == 200
    # an alias of the login service's form passes (0.121.0); one that is not, or absent, is left out;
    # #1812: the member's credential is made per send, so it covers every agent home, and a token
    # without an auth_time has no window left
    assert json.loads(body)["trust"] == {"left": 0, "covered": ["dev"]}
    assert json.loads(body) == {"agents": [
        # RT-6.54 step 8: the two follow flags pass as two booleans, both or neither
        {"name": "agent-a", "home": "dev", "last_login": 1790000000, "alias": "pat-bus-ab12",
         "follows": False, "pinned": True,
         "approvals": {"level": "host", "until": 1790500000, "iat": 1790000000, "asks": ["n1:dev:7"]},  # RT-6.52 step 13
         "foreign_requests": {"iat": 1790000001}},  # RT-6.52 step 13, #1495
        {"name": "agent-b", "home": "", "last_login": 0}, {"name": "agent-c", "home": "", "last_login": 0}],
        "trust": {"left": 0, "covered": ["dev"]}}
    # #1902: nothing else is asked of the login service for the trust state
    assert [c[1] for c in authd.calls].count("/v1/homes") == 0
    method, path, bearer, _m, _b = authd.calls[-1]
    assert (method, path) == ("GET", "/v1/my-agents") and bearer.startswith("Bearer ")
    assert "someone-else" not in repr(authd.calls)  # no query reaches the login service
    authd.answers[("GET", "/v1/my-agents")] = (403, {"error": "no"}, {})
    status, _h, body = await get(secure, "/v1/my-agents", cookie=cookie)
    assert status == 403 and json.loads(body) == {"error": "no"}


async def test_my_agents_takes_the_homes_of_the_trust_right_from_the_login_service(secure: Console) -> None:
    """#1902 (RT-6.52 step 1b, RT-6.50 step 4): the trust state names the open homes without an agent
    of hers from the login service's own `trust_homes`, in its four cases, and asks nothing else for
    it; the field itself is not passed on. This session sends per signature (a member's), so it
    covers every home the list names."""
    cookie, authd = await homes_login(secure)
    agents = [{"name": "agent-a", "home": "dev", "last_login": 5}]

    async def trust(**more: Any) -> Any:
        authd.answers[("GET", "/v1/my-agents")] = (200, {"agents": agents, **more}, {})
        status, _h, body = await get(secure, "/v1/my-agents", cookie=cookie)
        doc = json.loads(body)
        assert status == 200 and sorted(doc) == ["agents", "trust"]        # `trust_homes` stays here
        return doc["trust"]
    left = {"left": 0}
    assert await trust() == {**left, "covered": ["dev"]}                   # absent: before 0.134.0
    assert await trust(trust_homes=None) == {**left, "covered": ["dev"], "waits_known": False}   # null, none kept
    assert await trust(trust_homes="dev") == {**left, "covered": ["dev"], "waits_known": False}  # no list
    assert await trust(trust_homes=[]) == {**left, "covered": ["dev"]}     # read, and empty
    assert await trust(trust_homes=None) == {**left, "covered": ["dev"]}   # null: the empty one is kept
    # a list: the agents' homes first, which do not wait
    assert await trust(trust_homes=["dev", "lab", 7, "team"]) == {**left, "covered": ["dev", "lab", "team"], "waits": ["lab", "team"]}
    agents[:] = [{"name": "agent-b", "home": "lab", "last_login": 6}]
    # null: the kept list, less the homes of the agents of now
    assert await trust(trust_homes=None) == {**left, "covered": ["dev", "lab", "team"], "waits": ["dev", "team"]}
    assert await trust(trust_homes={"lab": 1}) == {**left, "covered": ["lab"], "waits_known": False}
    assert await trust() == {**left, "covered": ["lab"]}                   # an older login service again: nothing waits
    assert {c[1] for c in authd.calls} == {"/v1/my-agents"}                # `GET /v1/homes` is never asked for it


@pytest.mark.parametrize("said, want", [
    ({"level": "all"}, True), ({"level": "all", "iat": 7}, True), ({"level": "none", "until": 9, "iat": 2**53 - 1}, True),
    (None, False), (True, False), ("host", False), ([], False), ({}, False), ({"iat": 7}, False),
    ({"level": "later", "until": 9, "iat": 7}, False), ({"level": ["all"]}, False), ({"level": True}, False),
    ({"level": "host"}, False), ({"level": "host", "iat": 7}, False), ({"level": "all", "until": 9}, False),
    ({"level": "all", "iat": True}, False), ({"level": "all", "iat": "7"}, False), ({"level": "all", "iat": None}, False),
    ({"level": "all", "iat": 7.0}, False), ({"level": "all", "iat": 0}, False), ({"level": "all", "iat": 2**53}, False),
    ({"level": "host", "until": True, "iat": 7}, False), ({"level": "host", "until": -9, "iat": 7}, False)])
def test_the_level_an_agent_states_passes_only_whole(said: object, want: bool) -> None:
    """RT-6.52 step 13: a statement with one malformed part is left out, never repaired."""
    assert app._approvals_field({"approvals": said}) == ({"approvals": said} if want else {})


@pytest.mark.parametrize("said, want", [
    ({"iat": 1}, True), ({"iat": 2**53 - 1}, True), (None, False), (True, False), (7, False), ([7], False), ({}, False),
    ({"iat": None}, False), ({"iat": True}, False), ({"iat": "7"}, False), ({"iat": 7.0}, False), ({"iat": 0}, False),
    ({"iat": -7}, False), ({"iat": 2**53}, False)])
def test_the_number_of_the_foreign_requests_record_passes_only_whole(said: object, want: bool) -> None:
    """RT-6.52 step 13, #1495: only a number of a signed object's form passes."""
    assert app._foreign_requests_field({"foreign_requests": said}) == ({"foreign_requests": said} if want else {})


@pytest.mark.parametrize(("asks", "want"), [
    (["n1:home:1", "n1:my-home_2:20"], True), ([f"n1:{'h' * 64}:{10**17 + n}" for n in range(16)], True),
    ([f"n1:home:{n}" for n in range(1, 18)], False), (["n1:home:1", "n1:home:1"], False), ([], False), (None, False),
    ("n1:home:1", False), ({"n1:home:1": 1}, False), (["n1:home:1", 7], False), ([["n1:home:1"]], False), ([{}], False),
    (["n1:home:0"], False), (["n1:@dm:1"], False), (["n1:Home:1"], False), (["n1:home:1\n"], False), ([" n1:home:1"], False),
    (["n1:home:1234567890123456789"], False), (["<b>n1:home:1</b>"], False)])
def test_a_malformed_list_of_asks_costs_only_itself(asks: object, want: bool) -> None:
    """RT-6.52 step 13: the level and the number beside it protect a page that is behind, so they stay."""
    level = {"level": "host", "until": 9, "iat": 7}
    assert app._approvals_field({"approvals": {**level, "asks": asks}}) == {"approvals": {**level, **({"asks": asks} if want else {})}}


async def test_an_older_login_service_without_the_route_is_no_outage(secure: Console) -> None:
    """#927: a login service before 0.119.0 answers the unknown route 404 in plain text; the
    console passes a 404 on (the page shows no list and no banner), not a 502."""
    cookie, _authd = await homes_login(secure)
    secure.directory = homes.Directory(secure.settings, transport=httpx.MockTransport(
        lambda request: httpx.Response(404, text="404 page not found\n")))
    status, _h, body = await get(secure, "/v1/my-agents", cookie=cookie)
    assert status == 404 and json.loads(body) == {"error": "not found"}


async def test_my_agents_needs_a_login(secure: Console) -> None:
    status, _h, _b = await get(secure, "/v1/my-agents")
    assert status == 401


async def test_each_act_goes_to_its_one_route(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    site = "https://console.example"
    cases = [({"act": "create", "name": "dev", "bridges": ["mattermost"]},
              ("POST", "/v1/homes"), {"name": "dev", "bridges": ["mattermost"]}),
             ({"act": "bridges", "home": "dev", "bridges": []},
              ("PUT", "/v1/homes/dev/bridges"), {"bridges": []}),
             ({"act": "halt", "home": "dev", "why": "spam"}, ("POST", "/v1/homes/dev/halt"),
              {"why": "spam"}),
             ({"act": "lift", "home": "dev"}, ("DELETE", "/v1/homes/dev/halt"), None),
             ({"act": "retire", "home": "dev"}, ("POST", "/v1/homes/dev/retire"), None),
             ({"act": "handover", "home": "dev", "to": "bob"},
              ("POST", "/v1/homes/dev/handover"), {"to": "bob"}),
             ({"act": "withdraw", "home": "dev"}, ("DELETE", "/v1/homes/dev/handover"), None),
             ({"act": "accept", "home": "dev"}, ("POST", "/v1/homes/dev/accept"), None),
             ({"act": "decline", "home": "dev"}, ("DELETE", "/v1/homes/dev/offer"), None),
             ({"act": "agents", "home": "dev", "mandate": {"home": "ops"}},
              ("PUT", "/v1/homes/dev/agents"), {"mandate": {"home": "ops"}}),
             ({"act": "agents", "home": "dev", "mandate": None, "debug": None},
              ("PUT", "/v1/homes/dev/agents"), {"mandate": None, "debug": None}),
             ({"act": "agents", "home": "dev", "mandate": {"home": "ops", "until": "2027-02-28",
                                                          "note": "n" * 200}},
              ("PUT", "/v1/homes/dev/agents"),
              {"mandate": {"home": "ops", "until": "2027-02-28", "note": "n" * 200}}),
             ({"act": "agents", "home": "dev",
               "debug": {"categories": ["crown", "wake"], "for_sec": 60}},
              ("PUT", "/v1/homes/dev/agents"),
              {"debug": {"categories": ["crown", "wake"], "for_sec": 60}}),
             # a home's purpose (#771): at the create, and set or cleared on its own route
             ({"act": "create", "name": "dev", "purpose": "the lab's notes"},
              ("POST", "/v1/homes"), {"name": "dev", "purpose": "the lab's notes"}),
             ({"act": "purpose", "home": "dev", "purpose": "p" * 200},
              ("PUT", "/v1/homes/dev/purpose"), {"purpose": "p" * 200}),
             ({"act": "purpose", "home": "dev", "purpose": ""},
              ("PUT", "/v1/homes/dev/purpose"), {"purpose": ""}),
             # the login service's rule: only control characters are refused, not a
             # no-break space or a joiner, which isprintable() would refuse
             ({"act": "purpose", "home": "dev", "purpose": "a\u00a0b\u200dc"},
              ("PUT", "/v1/homes/dev/purpose"), {"purpose": "a\u00a0b\u200dc"})]
    for body, route, sent in cases:
        authd.calls.clear()
        status, _doc = await post(secure, "/v1/homes/act", body, cookie, origin=site)
        assert status == 200, body
        assert [(m, p) for m, p, *_r in authd.calls] == [route], body
        content = authd.calls[0][4]
        assert (json.loads(content) if content else None) == sent, body
        secure._act_rate.clear()
    # members: the revision first, the change over it
    authd.calls.clear()
    authd.answers[("GET", "/v1/directory/channels/dev")] = (200, {"name": "dev"}, {"ETag": '"7"'})
    status, _doc = await post(secure, "/v1/homes/act",
                              {"act": "members", "home": "dev", "add_names": ["bob"]},
                              cookie, origin=site)
    assert status == 200
    assert [(m, p, im) for m, p, _a, im, _b in authd.calls] == [
        ("GET", "/v1/directory/channels/dev", ""),
        ("PATCH", "/v1/directory/channels/dev/members", '"7"')]
    # a member without a resolved name leaves by id, over the same route and revision
    authd.calls.clear()
    status, _doc = await post(secure, "/v1/homes/act",
                              {"act": "members", "home": "dev", "remove": ["f:ldap-1:gone"]},
                              cookie, origin=site)
    assert status == 200
    assert json.loads(authd.calls[1][4]) == {"remove": ["f:ldap-1:gone"]}
    # only the owner keeps members: the login service's refusal comes through
    authd.answers[("PATCH", "/v1/directory/channels/dev/members")] = (
        403, {"error": "only the channel's owner keeps its members"}, {})
    status, doc = await post(secure, "/v1/homes/act",
                             {"act": "members", "home": "dev", "remove": ["sub-mal"]},
                             cookie, origin=site)
    assert (status, doc) == (403, {"error": "only the channel's owner keeps its members"})


async def test_an_act_is_checked_before_it_leaves(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    site = "https://console.example"
    for body in ({"act": "offer", "home": "dev", "to": "bob"},         # an administrator's
                 {"act": "halt", "home": "../admin/homes/dev"},
                 {"act": "halt", "home": "dev", "owner": "sub-mal"},     # no owner from a body
                 {"act": "create", "home": "dev", "name": "dev"},
                 {"act": "handover", "home": "dev"},
                 {"act": "handover", "home": "dev", "to": "a b"},
                 {"act": "members", "home": "dev"},
                 {"act": "members", "home": "dev", "remove": []},
                 {"act": "members", "home": "dev", "remove": "sub-mal"},
                 {"act": "members", "home": "dev", "remove": ["a b"]},
                 {"act": "members", "home": "dev", "remove": ["x" * 256]},
                 {"act": "members", "home": "dev", "add": ["sub-mal"]},       # no adding by id
                 {"act": "halt", "home": "dev", "why": "x" * 201},
                 {"act": "purpose", "home": "dev"},
                 {"act": "purpose", "home": "dev", "purpose": None},
                 {"act": "purpose", "home": "dev", "purpose": "x" * 201},
                 {"act": "purpose", "home": "dev", "purpose": "two\nlines"},
                 {"act": "create", "name": "dev", "purpose": "\tx"},
                 {"act": "agents", "home": "dev"},
                 {"act": "agents", "home": "dev", "ask_mode": "coordinator"},          # not the console's to set (#1867)
                 {"act": "agents", "home": "dev", "ask_mode": None},
                 {"act": "agents", "home": "dev", "owner": "x", "ask_mode": "direct"},
                 {"act": "agents", "home": "dev", "mandate": {}},
                 {"act": "agents", "home": "dev", "mandate": {"home": "Bad"}},
                 {"act": "agents", "home": "dev", "mandate": {"home": "ops", "by": "x"}},
                 {"act": "agents", "home": "dev", "mandate": {"home": "ops", "until": "2027-02-30"}},
                 {"act": "agents", "home": "dev", "mandate": {"home": "ops", "until": "tomorrow"}},
                 {"act": "agents", "home": "dev", "mandate": {"home": "ops", "note": "n" * 201}},
                 {"act": "agents", "home": "dev", "mandate": {"home": "ops", "note": "a\nb"}},
                 {"act": "agents", "home": "dev", "debug": {}},
                 {"act": "agents", "home": "dev", "debug": {"categories": []}},
                 {"act": "agents", "home": "dev", "debug": {"categories": ["wake", "wake"]}},
                 {"act": "agents", "home": "dev", "debug": {"categories": ["x"]}},
                 {"act": "agents", "home": "dev", "debug": {"categories": ["wake"], "for_sec": 59}},
                 {"act": "agents", "home": "dev", "debug": {"categories": ["wake"], "for_sec": 86401}},
                 {"act": "agents", "home": "dev", "debug": {"categories": ["wake"], "for_sec": True}},
                 {"act": "agents", "home": "dev", "debug": {"categories": ["wake"], "for_sec": "60"}},
                 [1, 2], "act"):
        status, doc = await post(secure, "/v1/homes/act", body, cookie, origin=site)
        assert status == 400, body
    assert authd.calls == []
    status, _doc = await post(secure, "/v1/homes/act", {"act": "retire", "home": "dev"},
                              cookie, origin="https://evil.example")
    assert status == 403
    status, _doc = await post(secure, "/v1/homes/act", b"x" * 5000, cookie, origin=site)
    assert status == 413
    status, _doc = await post(secure, "/v1/homes/act", {"act": "retire", "home": "dev"},
                              "", origin=site)
    assert status == 401
    status, _h, _b = await get(secure, "/v1/homes/act", cookie=cookie)
    assert status == 405
    assert authd.calls == []


async def test_the_login_services_word_passes_through(secure: Console,
                                                      caplog: pytest.LogCaptureFixture) -> None:
    cookie, authd = await homes_login(secure)
    site = "https://console.example"
    # #1195: a 400 reaches the page with its reason, and the log names it too
    why = "bridges: this installation binds no home to a chat (CB_AUTH_HOMES_BRIDGES is unset)"
    authd.answers[("POST", "/v1/homes")] = (400, {"error": why + "\n"}, {})
    with caplog.at_level(logging.INFO, logger="console"):
        status, doc = await post(secure, "/v1/homes/act",
                                 {"act": "create", "name": "dev", "bridges": ["mattermost"]},
                                 cookie, origin=site)
    assert status == 400 and doc["error"].startswith(why)
    assert "console homes: create dev by " in caplog.text and f": 400 ({why}?)" in caplog.text
    authd.answers[("POST", "/v1/homes")] = (403, {"error": "not under the bus's login rule:"
                                                   " the directory does not know you yet"}, {})
    status, doc = await post(secure, "/v1/homes/act", {"act": "create", "name": "dev"},
                             cookie, origin=site)
    assert status == 403 and "login rule" in doc["error"]
    authd.answers[("POST", "/v1/homes")] = (503, {"error": "x"}, {})
    status, doc = await post(secure, "/v1/homes/act", {"act": "create", "name": "dev"},
                             cookie, origin=site)
    assert status == 502 and doc == {"error": "the login service did not answer"}


async def test_acts_are_bounded_per_person(secure: Console) -> None:
    cookie, _authd = await homes_login(secure)
    site = "https://console.example"
    got = [(await post(secure, "/v1/homes/act", {"act": "lift", "home": "dev"}, cookie,
                       origin=site))[0] for _ in range(12)]
    assert got[:10] == [200] * 10 and got[10:] == [429, 429]


async def test_a_refused_renewal_ends_the_session(secure: Console) -> None:
    cookie, authd = await homes_login(secure)

    async def refused(sub: str, refresh: str, in_group: bool = True) -> auth.Tokens:
        raise auth.Refused("token endpoint refused the refresh")
    secure._renew = refused  # type: ignore[method-assign]
    view = secure.sessions.views()[0]
    view.keys._tokens = auth.Tokens(access(exp_in=5), "r")   # due for a renewal
    status, _h, _b = await get(secure, "/v1/homes", cookie=cookie)
    assert status == 401 and authd.calls == []
    assert secure.sessions.views() == []


async def test_the_homes_page_is_off_without_the_login_services_address(console: Console) -> None:
    cookie = await person_login(console)
    status, _h, body = await get(console, "/v1/homes", cookie=cookie)
    assert status == 501 and b"CB_CONSOLE_DIRECTORY_API" in body


# --- the review's points: config, the login service's 401, one renewal at a time ------------

def test_the_directory_address_is_checked_at_the_start(monkeypatch: pytest.MonkeyPatch) -> None:
    from console_server import config
    monkeypatch.setenv("CB_CONSOLE_PUBLIC_URL", "http://127.0.0.1:9999")
    monkeypatch.setenv("CB_CONSOLE_LOGIN_OFF", "1")
    monkeypatch.setenv("CB_CONSOLE_NATS_URL", "nats://127.0.0.1:4222")
    for good in ("https://authd.example:8443", "https://authd.example/", "http://127.0.0.1:8443"):
        monkeypatch.setenv("CB_CONSOLE_DIRECTORY_API", good)
        assert config.find().directory_api == good.rstrip("/")
    for bad in ("http://authd.example:8443", "https://authd.example/v1", "https://u@authd.example",
                "https://authd.example?x=1", "https://authd.example#f", "ftp://authd.example"):
        monkeypatch.setenv("CB_CONSOLE_DIRECTORY_API", bad)
        with pytest.raises(config.ConfigError, match="CB_CONSOLE_DIRECTORY_API"):
            config.find()
    monkeypatch.delenv("CB_CONSOLE_DIRECTORY_API")
    monkeypatch.setenv("CB_CONSOLE_DIRECTORY_CA_FILE", "/ca.pem")
    with pytest.raises(config.ConfigError, match="CB_CONSOLE_DIRECTORY_CA_FILE without"):
        config.find()


async def test_the_login_services_401_is_no_logout(secure: Console) -> None:
    """Its 401 refuses the console's token there (its client not configured, a clock skew):
    the browser gets 502, never a 401 that would send it round the login in a loop."""
    cookie, authd = await homes_login(secure)
    authd.answers[("GET", "/v1/homes")] = (401, {"error": "token refused: token for another client"}, {})
    status, _h, body = await get(secure, "/v1/homes", cookie=cookie)
    assert status == 502 and json.loads(body) == {"error": "the login service did not answer"}
    assert secure.sessions.views() != []                     # the session stays


async def test_keys_renew_once_for_two_calls_at_the_expiry() -> None:
    renewals: list[str] = []
    gate = asyncio.Event()

    async def renew(refresh: str) -> auth.Tokens:
        renewals.append(refresh)
        await gate.wait()
        return auth.Tokens(access(), "next")
    keys = auth.Keys(auth.Tokens(access(exp_in=5), "first"), renew)
    calls = [asyncio.create_task(keys.access()) for _ in range(2)]
    await asyncio.sleep(0.01)
    gate.set()
    first, second = await asyncio.gather(*calls)
    assert first == second and renewals == ["first"]


# --- a person's own passkeys (RT-6.55 step 4) ---------------------------------------------------


async def test_the_keys_page_reads_and_changes_over_the_login_service(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    site = "https://console.example"
    authd.answers[("GET", "/v1/me/keys")] = (200, {"rp_id": "console.example", "keys": [], "removed": []}, {})
    status, _h, body = await get(secure, "/v1/keys", cookie=cookie)
    assert status == 200 and json.loads(body)["keys"] == []
    cases = [({"act": "put", "envelope": "AAA-_"}, ("PUT", "/v1/me/keys"), {"envelope": "AAA-_"}),
             ({"act": "remove", "credential_id": "Y3JlZA"}, ("DELETE", "/v1/me/keys/Y3JlZA"), None)]
    for body_in, route, sent in cases:
        authd.calls.clear()
        status, _doc = await post(secure, "/v1/keys/act", body_in, cookie, origin=site)
        assert status == 200, body_in
        assert [(m, p) for m, p, *_r in authd.calls] == [route]
        content = authd.calls[0][4]
        assert (json.loads(content) if content else None) == sent
        secure._act_rate.clear()


async def test_a_key_act_is_checked_before_it_leaves(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    site = "https://console.example"
    for body in ({"act": "put"}, {"act": "put", "envelope": ""}, {"act": "put", "envelope": "a b"},
                 {"act": "put", "envelope": "x" * 16385}, {"act": "put", "envelope": "AA", "extra": 1},
                 {"act": "remove", "credential_id": "../admin"}, {"act": "remove", "credential_id": "a" * 341},
                 {"act": "remove", "envelope": "AA"}, {"act": "wipe"}, [1], "put"):
        status, _doc = await post(secure, "/v1/keys/act", body, cookie, origin=site)
        assert status in (400, 413), body
    status, _doc = await post(secure, "/v1/keys/act", {"act": "remove", "credential_id": "AA"},
                              cookie, origin="https://evil.example")
    assert status == 403
    status, _doc = await post(secure, "/v1/keys/act", {"act": "remove", "credential_id": "AA"}, "", origin=site)
    assert status == 401
    status, _h, _b = await get(secure, "/v1/keys")
    assert status == 401
    assert authd.calls == []


async def test_the_login_services_word_on_keys_passes_through(secure: Console) -> None:
    cookie, authd = await homes_login(secure)
    site = "https://console.example"
    authd.answers[("PUT", "/v1/me/keys")] = (503, {"error": "registering keys is off"}, {})
    status, doc = await post(secure, "/v1/keys/act", {"act": "put", "envelope": "AA"}, cookie, origin=site)
    assert status == 503 and "off" in doc["error"]
    secure._act_rate.clear()
    authd.answers[("PUT", "/v1/me/keys")] = (403, {"error": "sign in again"}, {})
    status, doc = await post(secure, "/v1/keys/act", {"act": "put", "envelope": "AA"}, cookie, origin=site)
    assert status == 403
    secure._act_rate.clear()
    authd.answers[("DELETE", "/v1/me/keys/AA")] = (500, {}, {})
    status, _doc = await post(secure, "/v1/keys/act", {"act": "remove", "credential_id": "AA"}, cookie, origin=site)
    assert status == 502


async def test_key_acts_are_bounded_per_person_with_the_home_acts(secure: Console) -> None:
    cookie, _authd = await homes_login(secure)
    site = "https://console.example"
    codes = []
    for _ in range(11):
        status, _doc = await post(secure, "/v1/keys/act", {"act": "remove", "credential_id": "AA"}, cookie, origin=site)
        codes.append(status)
    assert codes[-1] == 429 and 429 not in codes[:10]


async def test_an_older_login_service_has_no_keys_route(secure: Console) -> None:
    cookie, _authd = await homes_login(secure)
    secure.directory = homes.Directory(secure.settings, transport=httpx.MockTransport(
        lambda request: httpx.Response(404, text="404 page not found\n")))
    status, _h, body = await get(secure, "/v1/keys", cookie=cookie)
    assert status == 404 and json.loads(body) == {"error": "not found"}


async def test_a_person_outside_the_group_without_nats_reads_nothing() -> None:
    """ADR-035 point 5: the fleet stream opens to a member's session through its reader alone;
    a person outside the group without one (no NATS set) gets 403, as before."""
    c = await started(dataclasses.replace(SETTINGS, nats_url=""))
    try:
        cookie = await person_login(c)
        assert c.sessions.views()[0].reader is None
        for path in ("/v1/fleet", "/v1/asks", "/v1/groups", "/v1/goals", "/v1/notices", "/v1/prompts",
                     "/v1/graph"):
            status, _h, body = await get(c, path, cookie=cookie)
            assert status == 403, path
    finally:
        await c.stop()


async def test_a_closed_tab_ends_a_refused_members_tries_and_a_logout_her_reader(console: Console) -> None:
    """RT-6.43 steps 4 and 9 (#1818), over HTTP: the fleet stream is the page. Its end holds the
    tries of a login the bus refuses, a new one takes them up, the logout ends them for good."""
    dialer = Dialer(*["authz"] * 500)
    with mock.patch.object(nats_read, "BACKOFF_MAX_SEC", 0.02), \
            mock.patch.object(auth, "refresh", mock.AsyncMock(return_value=auth.Tokens("x", "y"))), \
            mock.patch.object(auth, "verify", mock.AsyncMock(return_value=PAT)), \
            mock.patch.object(PersonReader, "dial", lambda self, *a: dialer(self, *a)):
        cookie = await person_login(console, dialer=dialer)
        r = console.sessions.views()[0].reader
        status, tab = await _open_stream(console, cookie)
        assert status == 200
        await until(lambda: len(dialer.tokens) >= 3)
        tab.close()
        await until(lambda: not r._page_open.is_set())
        await asyncio.sleep(0.05)                   # a try under way at that moment
        seen = len(dialer.tokens)
        await asyncio.sleep(0.3)
        assert len(dialer.tokens) == seen and r.running
        _status, tab = await _open_stream(console, cookie)
        await until(lambda: len(dialer.tokens) >= seen + 2)
        status, _h, _b = await get(console, "/logout", cookie=cookie, method="POST")
        assert status in (200, 303) and not r.holds_secrets
        await until(lambda: not r.running)
        seen = len(dialer.tokens)
        await asyncio.sleep(0.2)
        assert len(dialer.tokens) == seen
        tab.close()


async def test_a_members_groups_carry_no_stats_rows(console: Console) -> None:
    """A member's reader subscribes to no STATS delivery: her groups answer, without stats, and
    the per-agent stats stay the operators'."""
    dialer = Dialer()
    cookie = await person_login(console, dialer=dialer)
    view = console.sessions.views()[0]
    await dialer.conns[0].subs[view.reader.deliver_presence](record(view.reader, 1))
    assert not any(subject.endswith(".stats") for subject in dialer.conns[0].subs)
    assert view.agent_stats() == []
    status, _h, body = await get(console, "/v1/groups?by=none&scope=everyone", cookie=cookie)
    assert status == 200 and json.loads(body)
    status, _h, _b = await get(console, "/v1/agent-stats", cookie=cookie)
    assert status == 403
