"""The console service: everything wired — settings, the NATS reader, the
fleet view, the Keycloak login, the HTTP side and the built browser app.

Read-only (ADR-015 stage 1): the only endpoints that answer with state
are reads; ``/v1/asks`` lists the open asks of the agents' ask records
and ``/v1/stats`` the two stage-1 reports from their STATS lines: shown,
never answered.
Each logged-in operator reads the bus with a NATS connection of their own
(RT-6.43): the fleet a session shows is what that person's consumers
deliver, and there is no reader before a login.

The reviews' edges, held here as invariants: the login refuses when the
operators group is unset (fail closed), a stream ends with its session
(logout and expiry), at most four login states per browser, each single-use
with an expiry (#526), and the
events are the app's own three: ``snapshot``, one ``card`` per change,
one ``drop`` per gone agent.
"""
from __future__ import annotations

import asyncio
import hmac
import html
import logging
import os
import re
import secrets
import time
from collections import deque

import httpx
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple, TypeVar
from urllib.parse import quote, unquote, urlsplit

from choirbus import approvallevel, ids, pinning, signedobj
from choirbus.natsbus import NO_OWNER, OpenAsk
from choirbus.served import Refused

from . import (answers, askcards, auth, early, keys, prompts, remark_send, remarks, wishes, build, config, fleet, groups, homes, httpd, join, joinpending, marketplace, notices, owntrust, pin,
               served, service_health, stats_view, telemetry, threads, trustsend, verdicts)
from .metrics_service import MetricsService
from .auth import Endpoints
from .fleet import Fleet
from .nats_read import NoConnection, PersonReader, SendOnly, View, reachable, tls_context

log = logging.getLogger("console")

LOGGED_OUT_LOCALLY = ("Logged out of the console. The Keycloak session is still"
                      " open: close the browser to end it.")
COOKIE = "choirbus_session"        # the session (8 h default)
# One login's binding to the browser (#526): a cookie per login, named by the
# first 8 characters of its state (a label only, never the proof: its value is
# compared whole), sent to /callback alone, so two tabs never overwrite each
# other's. The labels of the browser's open logins, oldest first, are listed in
# FLOW_LIST, which /login reads to keep at most FLOWS_PER_BROWSER of them.
FLOW_PREFIX = "choirbus_flow_"
FLOW_LIST = "choirbus_logins"
FLOWS_PER_BROWSER = 4              # a fifth login drops the browser's oldest
GUARD_COOKIE = "choirbus_restart"  # a callback restarted the login: no second
GUARD_SEC = 60                     # restart within this, the error page instead
STATE_TTL = 1800.0                 # a login state lives 30 minutes, as long as
                                   # Keycloak's login form (#526)
STATE_RATE_MAX = 16                # new states per minute; past that /login
STATE_RATE_SEC = 60.0              # answers 429 without creating one
# every state the rate allows within one state's life fits (16 a minute for 30
# minutes): a flood meets the 429 before it could evict a genuine state; the
# cap drops the oldest, never all (RISK-24)
STATE_MAX = STATE_RATE_MAX * int(STATE_TTL / STATE_RATE_SEC)
STREAMS_PER_OPERATOR = 4            # every further stream answers 429
SESSIONS_PER_OPERATOR = 4           # a fifth login closes the oldest (the
                                    # login service allows 8 per person)
REACH_CACHE_SEC = 5.0               # /healthz asks NATS at most this often
# What changes state, and so takes POST only: the logout, the owner's "Seen"
# on a theft notice (RT-6.34) and a person's answer to an agent's ask (RT-6.43
# step 14), the console's two writes to the bus, and a person's act on their
# own homes, which the login service makes (RT-6.50)
HOMES_PATH = "/v1/homes"
MY_AGENTS_PATH = "/v1/my-agents"
HOMES_ACT_PATH = "/v1/homes/act"
KEYS_PATH = "/v1/keys"                # a person's own passkeys (RT-6.55 step 4)
KEYS_ACT_PATH = "/v1/keys/act"
POST_PATHS = ("/logout", "/v1/notices/confirm", "/v1/notices/confirm-all", "/v1/asks/answer", HOMES_ACT_PATH,
              KEYS_ACT_PATH, trustsend.PATH, owntrust.RETRY_PATH, joinpending.PATH, verdicts.PATH,
              remarks.PATH, wishes.PATH)
T = TypeVar("T")
# a refusal's status before the publish, else 409
_REFUSAL_STATUS = {"unknown": 404, "expired": 410, "unavailable": 503}
ANSWER_PATH = "/v1/asks/answer"
SERVICES_PATH = "/v1/services"      # the service tiles of the Stats page (ADR-044)
DIRECTORY_EVERY_SEC = 60.0          # a send-only person: the login service is asked for their anchor and homes this seldom
HOMES_ACT_BURST = 10                # acts per person within the window (the login
HOMES_ACT_WINDOW_SEC = 10.0         # service's own bound is 2/s, burst 10)
FRESH_LOGIN = "/login?fresh=1"      # login_stale's way out: Keycloak asks for the password
CONFIRM_BURST = 5                   # "Seen" per session within the window
CONFIRM_WINDOW_SEC = 5.0
CONFIRM_SESSIONS_MAX = 1024         # sessions whose "Seen" times are kept
LINK_BURST = 5                      # chat-link requests per session within the window
LINK_WINDOW_SEC = 5.0               # (each waits up to the bridge's answer)
LINK_RUNNING_MAX = 2                # chat-link reads running at once per session
STATIC_TYPES = {".html": "text/html; charset=utf-8",
                ".js": "text/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png", ".ico": "image/x-icon",
                ".woff2": "font/woff2", ".json": "application/json"}

class _UnderWay:
    """The login-service reads a session has under way (#1883): a second caller of the same session and the same
    route joins the first one's answer, so one load of the Manage page spends one request where it spent two. Never
    across sessions, and never across an act: any act on this console server ends the sharing, so a read begun before
    it is not joined after it, nor one begun while it runs. An error, or a caller that goes away, does not take the
    callers that joined with it."""

    def __init__(self) -> None:
        self._calls: dict[tuple[str, str], tuple[int, asyncio.Task[homes.Answer]]] = {}
        self._act = 0  # one count for the console server: an act ends the sharing, wherever it happens

    def act(self) -> None:
        """An act goes out, or is over: what is read after it is read anew, never a read begun before it."""
        self._act += 1

    async def call(self, session: str, route: str,
                   make: Callable[[], Awaitable[homes.Answer]]) -> homes.Answer:
        """`make`, or the answer of that session's call of `route` still under way (`asyncio.shield`: a caller that
        is cancelled leaves the call to the others)."""
        gen, key = self._act, (session, route)
        if (got := self._calls.get(key)) is not None and got[0] == gen:
            return await asyncio.shield(got[1])
        task: asyncio.Task[homes.Answer] = asyncio.ensure_future(make())
        self._calls[key] = (gen, task)
        task.add_done_callback(lambda _t: self._forget(key, task))
        return await asyncio.shield(task)

    def _forget(self, key: tuple[str, str], task: asyncio.Task[homes.Answer]) -> None:
        if (got := self._calls.get(key)) is not None and got[1] is task:
            del self._calls[key]


def _from_login(doc: Any, answer: "homes.Answer") -> "httpd.Response":
    """The login service's answer passed on, with the one header a page may use: `Retry-After`, for a 429 whose body
    names a wait in whole seconds, 1 to 5 digits (#1883). No other header of the login service's answer goes on, and
    a header it sends with another status is its own business."""
    named = re.fullmatch(r"[0-9]{1,5}", answer.retry_after) if answer.status == 429 else None
    extra = (("Retry-After", named.group()),) if named else ()
    return httpd.Response.json(doc, answer.status, API_HEADERS + extra)


API_HEADERS = (("Cache-Control", "no-store"),
               ("X-Content-Type-Options", "nosniff"),
               ("Referrer-Policy", "no-referrer"),
               ("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"))
# the pages: same-origin, not no-referrer. Under no-referrer a browser sends
# `Origin: null` with the page's own logout POST, which /logout refuses as
# cross-site (RT-6.43 step 9); same-origin still sends no referrer to any
# other site
STATIC_HEADERS = (("X-Content-Type-Options", "nosniff"),
                  ("Referrer-Policy", "same-origin"),
                  ("Content-Security-Policy",
                   "default-src 'self'; script-src 'self';"
                   " img-src 'self' data:; font-src 'self' data:; base-uri 'none';"
                   " frame-ancestors 'none'"))
# No `wasm-unsafe-eval` since 0.123.0: the one WebAssembly module of the Manage page (Argon2id
# for an invitation's code key) left with the invitation of other persons (RT-6.52)
# #182: Vite's hashed files never change under their name; the rest
# (index.html, the fallback, the favicon) is revalidated on each load
CACHE_HASHED = (("Cache-Control", "public, max-age=31536000, immutable"),)
CACHE_REVALIDATE = (("Cache-Control", "no-cache"),)


# An agent's readable name as the login service forms it (ADR-018): the console shows what fits.
ALIAS_FORM = re.compile(r"[a-z][a-z0-9._-]{1,31}")


def _alias_field(alias: object) -> dict[str, str]:
    """`{"alias": a}` for a readable name of the login service's form, else nothing."""
    return {"alias": alias} if isinstance(alias, str) and ALIAS_FORM.fullmatch(alias) else {}


def _follow_fields(row: Mapping[str, object]) -> dict[str, bool]:
    """A `my-agents` row's `follows` and `pinned` (RT-6.54 step 8), both or neither: what the
    agent's presence states, only as two literal booleans."""
    follows, pinned = row.get("follows"), row.get("pinned")
    if isinstance(follows, bool) and isinstance(pinned, bool):
        return {"follows": follows, "pinned": pinned}
    return {}


def _approvals_field(row: Mapping[str, object]) -> dict[str, dict[str, object]]:
    """A `my-agents` row's `approvals` (RT-6.52 step 13), the level of signed approvals the agent's
    presence states: whole and of the login service's form, else nothing; only `asks` costs no more
    than itself, since the level and the number protect a page that is behind. A key it does not know
    is left out. The agent's own word, for display only."""
    said = row.get("approvals")
    if not isinstance(said, dict) or said.get("level") not in signedobj.APPROVAL_LEVELS:
        return {}
    numbers = {key: said[key] for key in ("until", "iat") if key in said}
    if not all(map(_is_number, numbers.values())):
        return {}
    # a record in force has an end and a number; without one the level is `all`
    whole = "iat" in numbers if "until" in numbers else said["level"] == "all"
    return {"approvals": {"level": said["level"], **numbers, **_waived_asks(said.get("asks"))}} if whole else {}


def _foreign_requests_field(row: Mapping[str, object]) -> dict[str, dict[str, object]]:
    """A `my-agents` row's `foreign_requests` (RT-6.52 step 13, #1495), the number of the record in force at the
    agent's host: only `iat`, of a signed object's form, else nothing. The agent's own word."""
    said = row.get("foreign_requests")
    if not isinstance(said, dict) or not _is_number(said.get("iat")):
        return {}
    return {"foreign_requests": {"iat": said["iat"]}}


def _waived_asks(said: object) -> dict[str, object]:
    """`approvals.asks`, the open asks for which an unsigned approval is enough: at most ASKS_MAX ids of a
    post on the bus, none twice, else none of them."""
    if not isinstance(said, list) or not 0 < len(said) <= approvallevel.ASKS_MAX:
        return {}
    whole = all(isinstance(i, str) and ids.NATS_POST.fullmatch(i) for i in said) and len(set(said)) == len(said)
    return {"asks": said} if whole else {}


def _is_number(n: object) -> bool:
    """A whole number as a signed object holds it, no boolean."""
    return type(n) is int and 1 <= n <= signedobj.INT_MAX


def _anchor_field(view: View) -> dict[str, str]:
    """`/v1/me`'s `anchor`: the login's own record's, left out until it arrived."""
    anchor = view.anchor()
    return {"anchor": anchor} if anchor else {}


def _renewing(view: View | None, home: str) -> bool:
    """A renewal that may bring the answer right in `home` is still to come: of a credential
    the fresh-login window cut (#1167, View.answer_renewing), or an early one (#1349)."""
    if view is None:
        return False
    return view.answer_renewing() or early.renewal_pending(view.reader, home)


def _refusal(answer: homes.Answer) -> str:
    """The login service's reason of a refused act for the log (#1195): its `error`, printable
    and at most 200 characters; nothing for a success or an answer without one."""
    why = answer.doc.get("error") if answer.status >= 400 and isinstance(answer.doc, dict) else None
    if not isinstance(why, str) or not why:
        return ""
    return " (" + "".join(c if c.isprintable() else "?" for c in why[:200]) + ")"

class Console:
    def __init__(self, settings: config.Settings):
        self.settings = settings
        fleet.set_name_prefixes(settings.name_prefixes)  # the list's short names (#467)
        # the stand-in view: login off (tests and the mock) and sessions made
        # without one; nothing feeds it — every login has a view of its own
        self.telemetry = telemetry.Telemetry()   # the console's /metrics counters
        self.build = build.read(settings.web_dir)   # #182: from the image build
        self.telemetry.build = self.build
        self.standin = View(settings.presence_subject, settings.stats_subject,
                            count=self.telemetry.note_event)
        self.standin.fleet.wishes = bool(settings.directory_api)   # the wish route needs it (RT-6.70 step 1)
        # the unattended metrics page (#158): the console's own reading on
        # the service nkey, and the scrape token that gates it; both or
        # neither, the settings check pairs them
        self.service = View(settings.presence_subject, settings.stats_subject,
                             count=self.telemetry.note_event)
        self.metrics = MetricsService(settings, self.service) if settings.metrics_nkey_file else None
        self._metrics_http: httpd.Httpd | None = None
        self.sessions = auth.Sessions()
        self.keyring = auth.Keyring()
        self.endpoints: auth.Endpoints | None = None
        self._pending: dict[str, _Login] = {}  # state → its login (#526)
        self._state_rate: deque[float] = deque()  # when states were made
        self._confirm_rate: dict[str, deque[float]] = {}  # session → its "Seen" times (RT-6.34)
        self._link_rate: dict[str, deque[float]] = {}  # session → its chat-link times (#796)
        self._link_running: dict[str, int] = {}  # session → its chat-link reads running (#796)
        self._http: httpd.Httpd | None = None
        self._discovery: asyncio.Task | None = None  # type: ignore[type-arg]
        self._streams: dict[str, int] = {}  # session token → open streams
        self._reach: tuple[float, bool] | None = None  # (when asked, answer)
        # the service tiles on the Stats page (ADR-044)
        self.nats_check = service_health.NatsCheck()
        self.started = int(time.time())
        # the served settings (RT-6.48): the pin checked once, here at the
        # start (a changed pin is a changed configuration, so a restart), the
        # answer built once, and the endpoint's own rate bound
        self.pin = pin.load(settings.pin_tag, settings.pin_commit,
                            settings.pin_tag_file, settings.release_signers_file)
        self.telemetry.pin = self.pin
        self._served = served.body(settings, self.pin)
        # Claude Code's marketplace from the same pin object, so the two cannot
        # differ, under the same rate bound (ADR-015, the addition of 2026-12-06)
        self._market = marketplace.answer(settings.marketplace_name,
                                          settings.marketplace_repo, self.pin)
        self.bound = served.Bound.of(settings.trusted_proxies)
        self._own: dict[str, Callable[[dict[str, str], dict[str, str]],
                                      Awaitable[httpd.Response]]] = {
            "/v1/notices/confirm": self._confirm_notice,
            "/v1/notices/confirm-all": self._confirm_all_notices, ANSWER_PATH: self._answer,
            trustsend.PATH: self._trust_send, owntrust.PATH: self._own_trust,
            owntrust.RETRY_PATH: self._own_trust_retry, verdicts.PATH: self._verdict,
            remarks.PATH: self._remark, wishes.PATH: self._wish,
            served.PATH: self._settings, marketplace.MARKETPLACE_PATH: self._marketplace,
            HOMES_PATH: self._homes_list, HOMES_ACT_PATH: self._homes_act,
            MY_AGENTS_PATH: self._my_agents, KEYS_PATH: self._keys_list, KEYS_ACT_PATH: self._keys_act,
            joinpending.PATH: self._join_pending, joinpending.LIST_PATH: self._join_pending_list,
            SERVICES_PATH: self._services}
        self.answer_bounds = answers.Bounds()  # RT-6.43 step 14: per person
        self.remark_bounds = remarks.Bounds()  # #770: per person, apart from the answers'
        # #1380: per person and behavior, so a no never waits for a yes
        self.verdict_bounds = {b: answers.Bounds() for b in verdicts.BEHAVIORS}
        self.early_limits = early.Limits()  # early renewals of all sessions (#1349)
        self.trust_bounds = trustsend.Bounds()  # RT-6.52 step 6: per person
        self.wish_bounds = trustsend.Bounds()  # RT-6.70: per person
        self.join_pending = joinpending.Entries()  # RT-6.51 step 12: the logins that wait, in memory only
        # the Manage page's calls to the login service as the person (RT-6.50); off
        # without its address
        self.directory = homes.Directory(settings) if settings.directory_api else None
        self._under_way = _UnderWay()  # fewer requests of the person's limit: one under-way read serves both callers
        self._act_rate: dict[str, deque[float]] = {}  # person → their acts' times

    @property
    def fleet(self) -> Fleet:
        """The stand-in view's fleet (login off; tests)."""
        return self.standin.fleet

    @fleet.setter
    def fleet(self, value: Fleet) -> None:
        self.standin.fleet = value

    # --- the fleet's wake: every stream has its own event -----------------------------

    def fire(self) -> None:
        """The stand-in fleet changed: wake its streams, none may steal it."""
        self.standin.fire()

    def _listed(self, view: View, path: str, by: str, scope: str) -> dict[str, Any]:
        """`/v1/goals`, or `/v1/groups` with the verified pin's note on older versions."""
        if path == "/v1/goals":
            return view.goals(by, scope)
        answer = view.groups(by, scope)
        groups.note_older(answer, self.pin.tag if self.pin.verified else None)
        return answer

    def _view(self, token: str | None) -> View:
        view = self.sessions.view(token)
        return view if isinstance(view, View) else self.standin

    # --- foreign dependencies ----------------------------------------------------------

    async def start(self, discover: Callable[[str], Awaitable[Endpoints]] | None = None) -> None:
        """The HTTP side comes up first (health, the web app); the issuer's
        endpoints are then discovered, and kept for — Keycloak down at the
        start, or for a while, leaves /login a 503, never a dead console.
        ``discover`` is a seam for tests."""
        if not self.settings.login_off:
            finder = discover or auth.discover
            self._discovery = asyncio.create_task(self._discover_loop(finder),
                                                 name="console-discovery")
        self._http = httpd.Httpd(handler=self.handle,
                                 post_limits={trustsend.PATH: trustsend.REQUEST_MAX,
                                              joinpending.PATH: joinpending.REQUEST_MAX,
                                              # an answer with a signed approval (RT-6.56)
                                              ANSWER_PATH: answers.REQUEST_PROOF_MAX,
                                              verdicts.PATH: verdicts.ALLOW_MAX,
                                              remarks.PATH: remarks.REQUEST_MAX,
                                              wishes.PATH: wishes.REQUEST_MAX},
                                 host=self.settings.listen_host,
                                 port=self.settings.listen_port)
        await self._http.start()
        if self.metrics is not None:
            # the unattended page's listener of its own: loopback by
            # default, the token page alone on it (#158). The token is read
            # here once, at the start — never lazily on a request path.
            try:
                self._scrape_token_value = Path(
                    self.settings.metrics_token_file).read_text().strip()
            except OSError:
                self._scrape_token_value = ""
                log.warning("console: the metrics scrape token is not"
                            " readable; the token path stays closed")
            host = self.settings.metrics_listen_host
            if host not in ("127.0.0.1", "::1", "localhost") and tls_context(self.settings) is None:
                log.warning("console: the metrics listener is on %s without"
                            " TLS; a non-loopback listener belongs behind"
                            " TLS", host)
            self._metrics_http = httpd.Httpd(handler=self.handle_metrics,
                                             host=host,
                                             port=self.settings.metrics_listen_port)
            await self._metrics_http.start()
            self.metrics.start()

    async def _discover_loop(self, finder: Callable[[str], Awaitable[Endpoints]]) -> None:
        while True:
            try:
                self.endpoints = await finder(self.settings.issuer)
                log.info("console: the issuer's endpoints are in")
                if not self.endpoints.end_session:
                    log.warning("console: the issuer names no end-session endpoint;"
                                " a logout leaves the Keycloak session open"
                                " (RT-6.43 step 9)")
                return
            except (auth.AuthError, httpx.HTTPError, OSError, TimeoutError) as exc:
                log.warning("console: %s; /login answers 503; retrying", exc)
                await asyncio.sleep(5.0)

    @property
    def _scrape_token(self) -> str:
        """#158: the unattended page's scrape token, read once at start; ''
        while it is off, unreadable or empty (nobody scrapes with a secret
        the operator never set)."""
        if not hasattr(self, "_scrape_token_value"):
            # start() reads it; without it the path stays closed: no secret
            # is read on a request path
            self._scrape_token_value = ""
        return self._scrape_token_value

    async def handle_metrics(self, path: str, query: dict[str, str],
                             headers: dict[str, str]) -> httpd.Response:
        """The unattended page's listener (#158): only ``GET /metrics`` with
        the scrape token answers — the service reading, aggregates only.
        Without or with a wrong token: 401, plain, no operator session here;
        any other path: 404. The operator's own page stays on the main
        listener, behind the login."""
        if path != "/metrics" or headers.get(":method", "GET") != "GET":
            self.telemetry.note(telemetry.route_bucket(path), headers.get(":method", "GET"), 404)
            return httpd.Response(status=404, body=b"not found",
                                  content_type="text/plain")
        # the token in bytes (a non-ASCII Authorization cannot raise), the
        # status counted once per answer, at it
        auth = headers.get("authorization", "").encode("utf-8", "replace")
        want = ("Bearer " + self._scrape_token).encode("utf-8", "replace")
        if not secrets.compare_digest(auth, want):
            self.telemetry.note(telemetry.route_bucket(path), "GET", 401)
            return httpd.Response(status=401, body=b"unauthorized",
                                  content_type="text/plain")
        self.telemetry.note(telemetry.route_bucket(path), "GET", 200)
        self.telemetry.ready = await self._ready()
        return httpd.Response(status=200,
                              body=telemetry.render(
                                  self.telemetry, self.sessions.count(),
                                  sum(self._streams.values()),
                                  [], self.service,
                                  live=bool(self.metrics and
                                             self.metrics.last_delivery > 0)).encode(),
                              content_type="text/plain; version=0.0.4; charset=utf-8",
                              headers=API_HEADERS)

    async def stop(self) -> None:
        if self._http is not None:
            await self._http.stop()
        if self.metrics is not None:
            await self.metrics.stop()
        if self._metrics_http is not None:
            await self._metrics_http.stop()
            self._metrics_http = None
        for view in self.sessions.views():
            if isinstance(view, View) and view.reader is not None:
                await view.reader.aclose()  # key and tokens dropped
        for task in (self._discovery,):
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    # --- the web side -------------------------------------------------------------------

    def base(self) -> str:
        return self.settings.public_url.rstrip("/")

    def _cookie(self, name: str, token: str, max_age: int, path: str = "/") -> str:
        bits = [f"{name}={token}", f"Path={path}", "HttpOnly", "SameSite=Lax"]
        if config.secure_cookie(self.settings):
            bits.append("Secure")
        bits.append(f"Max-Age={max_age}")
        return "; ".join(bits)

    def _cookie_value(self, headers: dict[str, str], name: str) -> str | None:
        for part in headers.get("cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return None

    def _operator(self, headers: dict[str, str]) -> auth.Operator | None:
        if self.settings.login_off:
            # tests and the mock's seam only, loopback by config: the
            # operator is a stand-in, never a logged-in person
            # (signed in "now": it holds no NATS credential, so it answers nothing)
            return auth.Operator(username="nobody", display="nobody (login off)",
                                 groups=(), auth_time=time.time(), operator=True)
        return self.sessions.get(self._cookie_value(headers, COOKIE))

    def _not_operator(self, headers: dict[str, str]) -> httpd.Response | None:
        """None for a session in the operators group; else the refusal: 401 without a
        session, 403 for a person outside the group. Today's views and every read or
        write of the bus they make stay the operators' ("Administration" until that tab
        is designed; the owner's decision, ask n1:ai-agent-bus-dev:12489); everyone
        else has the pages for their own homes (RT-6.50)."""
        person = self._operator(headers)
        if person is None:
            return _unauthorized()
        if not person.operator:
            return _not_in_group()
        return None

    def _not_reader(self, headers: dict[str, str]) -> httpd.Response | None:
        """None for an operator's session or a member's session with a reader of her own
        (ADR-035 point 5); else the refusal as ``_not_operator``. The routes it opens read only
        what the session's own reader delivers, so a member's shows her sphere alone: what
        NATS lets her reader read is the first line, this gate the second. The scope is the
        session's own (its reader was made a member's at the login), never the browser's."""
        person = self._operator(headers)
        if person is None:
            return _unauthorized()
        if person.operator or self._member_view(headers):
            return None
        return _not_in_group()

    def _list_gate(self, path: str, headers: dict[str, str]) -> httpd.Response | None:
        """The read-only lists: the stats the operators' alone, the rest a reader's too."""
        if path in ("/v1/stats", "/v1/agent-stats"):
            return self._not_operator(headers)
        return self._not_reader(headers)

    def _member_view(self, headers: dict[str, str]) -> bool:
        """The session reads as a member (ADR-035): its reader is a member's."""
        token = self._session_token(headers)
        return token is not None and _member_reader(self._view(token))

    def _session_token(self, headers: dict[str, str]) -> str | None:
        return self._cookie_value(headers, COOKIE)

    async def _confirm_notice(self, query: dict[str, str],
                              headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/notices/confirm?id=<key>`: the owner's "Seen" on one of their theft
        notices (RT-6.34, the console's one write). The page's own fetch only: its Origin
        must be the console's and Fetch Metadata same-origin (the cookie is SameSite=Lax as
        well); a session; the id a notice key; at most CONFIRM_BURST in CONFIRM_WINDOW_SEC per
        session. The key must be an open notice of the operator's own anchor in this
        session's view, else 404 and nothing is sent; the anchor comes from the login's own
        record, never from the request. 200 `confirmed` when the record came back confirmed,
        202 `sent` when the login service has not written it yet."""
        own = urlsplit(self.settings.public_url)
        if headers.get("origin", "") != f"{own.scheme}://{own.netloc}" or \
                headers.get("sec-fetch-site", "same-origin") != "same-origin":
            return httpd.Response.text("cross-site confirmation", 403)
        # a member's "Seen" too (ADR-035 point 5): her reader publishes her own confirmation alone
        if refused := self._not_reader(headers):
            return refused
        key = query.get("id", "")
        if not notices.KEY_RE.fullmatch(key):
            return httpd.Response.text("id: a notice's key", 400)
        token = self._session_token(headers) or ""
        if not self._confirm_allowed(token):
            return httpd.Response.text("too many confirmations", 429)
        state = await self._view(token).confirm_notice(key)
        if state == "unknown":
            return httpd.Response.json({"state": "unknown"}, status=404, headers=API_HEADERS)
        if state == "unavailable":
            return httpd.Response.json({"state": "unavailable"}, status=503, headers=API_HEADERS)
        return httpd.Response.json({"state": state}, status=200 if state == "confirmed" else 202,
                                   headers=API_HEADERS)

    async def _confirm_all_notices(self, query: dict[str, str],
                                   headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/notices/confirm-all`: the owner's "Seen all" (RT-6.34): every open notice
        of the operator's own anchor in this session's view, confirmed one by one with the
        existing publish. No id comes from the request: the keys are the view's own. The
        page's own fetch only, as `/v1/notices/confirm`, and one slot of that route's burst
        per call. 200 `confirmed` (with `n`) when every record came back confirmed, 202
        `sent` when the login service has not written them all yet, 200 `none` when nothing
        is open, 503 `unavailable` when the connection fails."""
        if not self._same_origin(headers):
            return httpd.Response.text("cross-site confirmation", 403)
        if refused := self._not_reader(headers):
            return refused
        token = self._session_token(headers) or ""
        if not self._confirm_allowed(token):
            return httpd.Response.text("too many confirmations", 429)
        state, n = await self._view(token).confirm_all_notices()
        if state == "unavailable":
            return httpd.Response.json({"state": state, "n": n}, status=503, headers=API_HEADERS)
        return httpd.Response.json({"state": state, "n": n},
                                   status=202 if state == "sent" else 200, headers=API_HEADERS)

    def _same_origin(self, headers: dict[str, str]) -> bool:
        """The page's own fetch: Origin the console's own, Fetch Metadata same-origin (an
        older browser that sends none passes on the Origin alone)."""
        own = urlsplit(self.settings.public_url)
        return (headers.get("origin", "") == f"{own.scheme}://{own.netloc}"
                and headers.get("sec-fetch-site", "same-origin") == "same-origin")

    def _answer_refused(self, reason: str, status: int,
                        extra: dict[str, Any] | None = None) -> httpd.Response:
        self.telemetry.note_answer_refused(reason)
        return httpd.Response.json({"state": reason, **(extra or {})}, status=status,
                                   headers=API_HEADERS)

    def _answer_request(self, raw: bytes) -> answers.Request | httpd.Response:
        """The browser's answer request, or its refusal: 413 over its bound (512 bytes, or
        answers.REQUEST_PROOF_MAX with a `proof`, RT-6.56), 400 off the rules."""
        if len(raw) > answers.REQUEST_PROOF_MAX:
            return self._answer_refused("body", 413)
        try:
            return answers.decode_request(raw)
        except answers.TooBig:
            return self._answer_refused("body", 413)
        except answers.BadRequest as exc:
            return self._answer_refused("body", 400, {"why": str(exc)})

    async def _answer(self, query: dict[str, str],
                      headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/asks/answer` (RT-6.43 step 14, #285): the operator's answer to an agent's
        open ask over NATS, published under that person's own NATS credential on
        `<bus>.ans.<home>.<anchor>`. The page's own fetch only (403), a session (401), JSON
        of at most 512 bytes (415, 413, 400); no fresh Keycloak login since 0.127.0 (#1167, the
        owner's decision of 2026-12-16: a 👍 in the chat asks for none, a passkey signs what
        needs more, RT-6.56); the ask an open ask over NATS of an
        agent that names the operator as owner or trusted (404), within 24 h (410), its
        whole wording in the record, its agent reachable and on a release that reads
        answers, the choice one it offers and the card hash the one the browser showed
        (409); the login's credential still carrying its answer right, by its own record's
        `answer_until` (403 `login_stale`: the right ends with the credential, which the
        console renews; a login service before 0.127.0 grants it only from a login of the
        last 10 minutes, #628); six answers a
        minute per person, one per ten seconds per person and ask (429).
        The same answer again within a minute returns the first result and publishes
        nothing. 200 `confirmed` when the agent's ask record shows it within 5 s, else 202
        `sent`: whether it approves is the asking agent's server's decision, never the
        console's. A publish NATS refuses is never `sent`: 403 `login_stale` once the
        credential's answer right ended, 403 `no_right` while it holds (#1088, `_answer_not_sent`), or 503 when the
        refusal cannot be told apart. One INFO line names home, ask, choice and anchor; never the card, a
        token, a cookie or a key."""
        if not self._same_origin(headers):
            return self._answer_refused("cross_site", 403)
        operator = self._answerer(headers)
        if isinstance(operator, httpd.Response):
            return operator
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return self._answer_refused("media_type", 415)
        req = self._answer_request(headers.get(":body", "").encode("latin-1"))
        if isinstance(req, httpd.Response):
            return req
        who = operator.sub or operator.username
        repeated = await self._repeated(who, req)
        if repeated is not None:
            return httpd.Response.json(repeated.doc, status=repeated.status, headers=API_HEADERS)
        view = self._view(self._session_token(headers))
        target = await self._answerable(view, who, req)
        if isinstance(target, httpd.Response):
            return target
        slot = self.answer_bounds.take(who, req)
        if slot is None:
            return self._answer_refused("rate", 429)
        try:
            sent = await view.answer_ask(req, target, answers.display_name(operator.display,
                                                                           operator.username))
        except BaseException:
            self.answer_bounds.forget(who, req)
            slot.cancel()
            raise
        if sent in ("unavailable", "refused"):
            return self._answer_not_sent(who, req, slot, sent, view)
        log.info("console answer: home %s ask %s choice %s by %s: %s", req.home, req.ask,
                 req.choice, view.anchor(), sent)
        result = answers.Result(200 if sent == "confirmed" else 202, {"state": sent})
        slot.set_result(result)
        return httpd.Response.json(result.doc, status=result.status, headers=API_HEADERS)

    async def _answerable(self, view: View, who: str, req: answers.Request
                          ) -> "tuple[str, OpenAsk] | httpd.Response":
        """The ask this session may answer now (``View.answer_check``), or the refusal. A
        credential without the answer right is renewed early once (#1349, RT-6.43 step 14):
        what was checked before that wait is checked again, and a repeat that was published
        meanwhile is answered with its result. A renewal still to come is 503 `unavailable`,
        try again: no login would help."""
        return await self._with_right(view, lambda: view.answer_check(req), lambda _t: req.home,
                                      lambda: self._repeated(who, req))

    async def _with_right(self, view: View, check: "Callable[[], tuple[str, T | None]]",
                          home_of: "Callable[[T], str]",
                          repeated: "Callable[[], Awaitable[answers.Result | None]]"
                          ) -> "T | httpd.Response":
        """``check``'s target once the login's credential carries its answer right, or the refusal
        (``_answerable``): for an ask and for a permission prompt."""
        state, target = check()
        if target is None:
            return self._answer_refused(state, _REFUSAL_STATUS.get(state, 409))
        if view.answer_right():
            return target
        home = home_of(target)
        if await early.renew_for_answer(view.reader, home):
            first = await repeated()
            if first is not None:
                return httpd.Response.json(first.doc, status=first.status, headers=API_HEADERS)
            state, target = check()
        if target is None:
            return self._answer_refused(state, _REFUSAL_STATUS.get(state, 409))
        if view.answer_right():
            return target
        if early.renewal_pending(view.reader, home):
            return self._answer_refused("unavailable", 503)
        return self._answer_refused(*answers.without_right(view, FRESH_LOGIN))

    def _remark_request(self, headers: dict[str, str]
                        ) -> "tuple[auth.Operator, remarks.Request] | httpd.Response":
        """(who posts, the request) of a remark POST, or the refusal of the login or the shape:
        403 `not_operator` for a member too, who has no right to one; 413 over its bound, 400 off
        the rules."""
        if not self._same_origin(headers):
            return self._answer_refused("cross_site", 403)
        operator = self._answerer(headers)
        if isinstance(operator, httpd.Response):
            return operator
        if not operator.operator:
            return self._answer_refused("not_operator", 403)
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return self._answer_refused("media_type", 415)
        try:
            return operator, remarks.decode_request(headers.get(":body", "").encode("latin-1"))
        except answers.TooBig:
            return self._answer_refused("body", 413)
        except answers.BadRequest as exc:
            return self._answer_refused("body", 400, {"why": str(exc)})

    async def _remark(self, query: dict[str, str],
                      headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/asks/remark` (RT-6.43 step 14, ADR-031 point 7, #770): the operator's free
        text on an agent's open ask, published under that person's own NATS credential on
        `<bus>.note.<home>.<anchor>`. The checks of `_answer`, in its order, without what only an
        answer has (24 h, the card, the choice); its own bounds (remarks.Bounds). 200 `sent` only
        when NATS refused nothing by the flush, as an answer. It approves nothing."""
        got = self._remark_request(headers)
        if isinstance(got, httpd.Response):
            return got
        operator, req = got
        who = operator.sub or operator.username
        repeated = await self._repeated(who, req, self.remark_bounds)
        if repeated is not None:
            return httpd.Response.json(repeated.doc, status=repeated.status, headers=API_HEADERS)
        view = self._view(self._session_token(headers))
        target = await self._with_right(view, lambda: remarks.check(view.fleet, view.anchor(), req),
                                        lambda _a: req.home,
                                        lambda: self._repeated(who, req, self.remark_bounds))
        if isinstance(target, httpd.Response):
            return target
        slot = self.remark_bounds.take(who, req)
        if slot is None:
            return self._answer_refused("rate", 429)
        return await self._send_remark(view, who, req, slot,
                                       answers.display_name(operator.display, operator.username))

    async def _send_remark(self, view: View, who: str, req: remarks.Request,
                           slot: "asyncio.Future[answers.Result]", name: str) -> httpd.Response:
        """The publish of a checked remark and what came of it. One INFO line names home, ask, the
        text's length and the anchor, never the text."""
        try:
            sent = await remark_send.send(view, req, name)
        except BaseException:
            self.remark_bounds.forget(who, req)
            slot.cancel()
            raise
        if sent == "refused":
            self.remark_bounds.refused(who, slot)
        if sent != "sent":
            return self._answer_not_sent(who, req, slot, sent, view, self.remark_bounds)
        log.info("console remark: home %s ask %s (%d bytes) by %s", req.home, req.ask,
                 len(req.text.encode("utf-8")), view.anchor())
        result = answers.Result(200, {"state": "sent"})
        slot.set_result(result)
        return httpd.Response.json(result.doc, status=result.status, headers=API_HEADERS)

    def _verdict_request(self, raw: bytes) -> verdicts.Request | httpd.Response:
        """The browser's verdict request, or its refusal: 409 `proof`, 413 or 400."""
        try:
            return verdicts.decode_request(raw)
        except verdicts.Proof:
            return self._answer_refused("proof", 409)
        except verdicts.TooBig:
            return self._answer_refused("body", 413)
        except verdicts.BadRequest as exc:
            return self._answer_refused("body", 400, {"why": str(exc)})

    async def _verdict(self, query: dict[str, str],
                       headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/prompts/answer` (#1380): the answer of an agent's owner to its permission
        prompt, published under that person's own NATS credential on `<bus>.ans.<home>.<anchor>`.
        The checks and states, in their order, are ADR-015's table "the console's route for a
        permission prompt's answer"; a repeat within a minute is answered right after the login
        and the shape; the rights and the login are those of `_answer`. The server passes a
        proof on unread: whether an allow counts is the asking host's check. An allow without a
        proof publishes nothing. One INFO line names home, agent, request, behavior and anchor;
        never the proof, the salt, the call or the description."""
        posted = self._verdict_posted(headers)
        if isinstance(posted, httpd.Response):
            return posted
        who, req = posted
        bounds = self.verdict_bounds[req.behavior]
        repeated = await self._repeated(who, req, bounds)
        if repeated is not None:
            return httpd.Response.json(repeated.doc, status=repeated.status, headers=API_HEADERS)
        view = self._view(self._session_token(headers))
        target = await self._with_right(view, lambda: view.verdict_check(req), lambda t: t.home,
                                        lambda: self._repeated(who, req, bounds))
        if isinstance(target, httpd.Response):
            return target
        slot = bounds.take(who, target)
        if slot is None:
            return self._answer_refused("rate", 429)
        return await self._send_verdict(view, who, target, bounds, slot)

    def _verdict_posted(self, headers: dict[str, str]
                        ) -> "tuple[str, verdicts.Request] | httpd.Response":
        """(who posts, the request) of a verdict POST, or the refusal of the login or the shape."""
        if not self._same_origin(headers):
            return self._answer_refused("cross_site", 403)
        operator = self._answerer(headers)
        if isinstance(operator, httpd.Response):
            return operator
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return self._answer_refused("media_type", 415)
        req = self._verdict_request(headers.get(":body", "").encode("latin-1"))
        if isinstance(req, httpd.Response):
            return req
        return operator.sub or operator.username, req

    async def _send_verdict(self, view: View, who: str, req: verdicts.Request,
                            bounds: answers.Bounds, slot: "asyncio.Future[answers.Result]"
                            ) -> httpd.Response:
        """The publish of a checked verdict and what came of it."""
        try:
            sent, outcome = await view.answer_prompt(req)
        except BaseException:
            bounds.forget(who, req)
            slot.cancel()
            raise
        if sent in ("unavailable", "refused"):
            return self._answer_not_sent(who, req, slot, sent, view, bounds)
        log.info("console verdict: home %s agent %s request %s %s by %s: %s", req.home, req.agent,
                 req.request, req.behavior, view.anchor(), sent)
        doc: dict[str, Any] = {"state": "refused" if sent == "rejected" else sent}
        if sent == "confirmed":
            doc["outcome"] = outcome
        result = answers.Result(202 if sent == "sent" else 200, doc)
        slot.set_result(result)
        return httpd.Response.json(result.doc, status=result.status, headers=API_HEADERS)

    def _trust_refused(self, state: str, status: int) -> httpd.Response:
        return httpd.Response.json({"state": state}, status=status, headers=API_HEADERS)

    async def _outsider_access(self, headers: dict[str, str], view: View,
                               req: trustsend.Request) -> str | httpd.Response:
        """A person outside the operators group sends never over a reader (a member's reads only,
        ADR-035): their sends go over the send-only connection
        with the login's access token (RT-6.52 step 10a: how such a person pins their own key), and
        only for a home the login service lists for them. The access token, or the refusal: 403 `refused` for a home not listed (no connection
        is made, so the login service is not asked to refuse, and charge, the console's address), 503
        when the login service did not answer (its silence is no "no right")."""
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        access = got[1]
        await self._read_directory(view, access)
        if await self._may_send_home(view, access, req):
            return access
        return (self._trust_refused("unavailable", 503) if view.directory_down
                else self._trust_refused("refused", 403))

    async def _unsigned_refused(self, headers: dict[str, str], view: View,
                                record: pinning.Checked) -> httpd.Response | None:
        """Why a record without a signature is not sent (RT-6.64 step 1a), None when it may: 403 `signer` for
        another name than the login's own anchor, 503 `keys_unread` when the login service's key list of the
        person could not be read, 403 `passkey` when it lists a key or a removed one. Read anew for each send:
        a passkey made a moment ago, in this tab or another, ends it."""
        if record.obj["signer"] != view.anchor():
            return self._trust_refused("signer", 403)
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got if got.status == 401 else self._trust_refused("keys_unread", 503)
        assert self.directory is not None
        try:
            answer = await self.directory.keys_list(got[1])
        except homes.Unreachable as exc:
            log.warning("console trust: the key list: %s", exc)
            return self._trust_refused("keys_unread", 503)
        if answer.status != 200:
            return self._trust_refused("keys_unread", 503)
        return None if trustsend.never_a_key(answer.doc) else self._trust_refused("passkey", 403)

    async def _pattern_refused(self, headers: dict[str, str], view: View,
                               req: trustsend.Request) -> httpd.Response | None:
        """Why a `pattern` record is not sent, None when it may or the envelope is no such record. Only the
        home's owner switches it: 403 `owner` unless the record names this home and the login's own anchor as
        signer, and the login service's `GET /v1/homes`, asked anew for each send, lists the home as the
        person's own and not retired. Membership and the operators group are no right here. 503 when the
        login service gives no list."""
        record = trustsend.pattern_record(req.envelope)
        if record is None:
            return None
        if record.get("home") != req.home or record.get("signer") != view.anchor():
            return self._trust_refused("owner", 403)
        return await self._home_refused(headers, req.home)

    async def _home_refused(self, headers: dict[str, str], home: str) -> httpd.Response | None:
        """None when the login service's `GET /v1/homes`, asked anew, lists `home` as the person's own and
        not retired; else 403 `owner`, or 503 when it gives no list."""
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        assert self.directory is not None
        try:
            answer = await self.directory.list(got[1])
        except homes.Unreachable as exc:
            log.warning("console: the homes: %s", exc)
            return self._trust_refused("unavailable", 503)
        if answer.status != 200 or not isinstance(answer.doc, dict):
            return self._trust_refused("unavailable", 503)
        if home not in _live_homes(answer.doc.get("owned")):
            return self._trust_refused("owner", 403)
        return None

    def _wish_asked(self, headers: dict[str, str]
                    ) -> tuple[auth.Operator, wishes.Request] | httpd.Response:
        """Who wishes, and what: the page's own fetch, a session, a body as it must be; or the refusal."""
        if not self._same_origin(headers):
            return self._trust_refused("cross_site", 403)
        person = self._operator(headers)
        if person is None:
            return _unauthorized()
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return self._trust_refused("media_type", 415)
        raw = headers.get(":body", "").encode("latin-1")
        if len(raw) > wishes.REQUEST_MAX:
            return self._trust_refused("body", 413)
        try:
            return person, wishes.decode_request(raw)
        except wishes.BadRequest as exc:
            return httpd.Response.json({"state": "body", "why": str(exc)}, status=400, headers=API_HEADERS)

    async def _wish(self, query: dict[str, str], headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/fleet/wish` (RT-6.70 step 1, #1643): the home owner's unsigned wish that one of their
        own agents coordinate or review, published under their own NATS credential. No fresh login is asked:
        the right does not depend on it, and a wish grants nothing. 404 `unknown` for an agent not in view,
        403 `owner` unless the login owns both the agent and the home (the attestation, then `/v1/homes`),
        409 `no_coordinator` for a crown `on` in a home without one (an `end` passes), 409 `no_reviewers` for a
        reviewer `on` while the home's hosts state "Designated Reviewers: No", 429 `rate`; NATS refusing also the
        second publish on a fresh credential is 403 `refused`."""
        asked = self._wish_asked(headers)
        if isinstance(asked, httpd.Response):
            return asked
        person, req = asked
        view = self._view(self._session_token(headers))
        if req.agent not in view.fleet.agents():
            return self._trust_refused("unknown", 404)
        if not view.fleet.owns(req.agent, req.home, view.anchor()):
            return self._trust_refused("owner", 403)
        if not self.wish_bounds.take(person.sub or person.username):    # before the login service is asked
            return self._trust_refused("rate", 429)
        if no := await self._home_refused(headers, req.home):
            return no
        if switched := view.fleet.switched_off(req.home, req.role) if req.want == "on" else "":
            return self._trust_refused(switched, 409)
        return await self._send_wish(view, req)

    async def _send_wish(self, view: View, req: wishes.Request) -> httpd.Response:
        wish = req.wish(int(time.time()))
        sent = await wishes.send(view, req, wish)
        if sent != "sent":
            return self._trust_refused(sent, 403 if sent == "refused" else 503)
        log.info("console wish: home %s agent %s %s %s by %s", req.home, req.agent, req.role, req.want,
                 view.anchor())
        return httpd.Response.json({"state": "sent", "until": wish.until * 1000}, headers=API_HEADERS)

    async def _trust_send(self, query: dict[str, str],
                          headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/trust/send` (RT-6.52 step 6, ADR-024, #817 slice 5): a person's own
        object, published as it came under that person's own NATS credential on
        `<trust>.<home>.<anchor>`: the person's follow record for that home (RT-6.54; from 0.130.0 a
        host reads no other object there, ADR-038). The page's own fetch only (403), a session (401), JSON of at most 16.5 KiB (415, 413,
        400), an envelope of at most 8 KiB (413, nothing published), a Keycloak login of at
        most 10 minutes (403 `login_stale`, with the path of a fresh login: the carrier right
        lasts that long), sixty sends a minute per person (429). The anchor is the login's
        own record's, never the body's; the console judges no signed envelope and answers only
        `{"sent": true}`, with no NATS ack: whether the host takes the object is the host's
        word (its `bus_info`). A publish NATS refuses is 403 `login_stale` once the login's window is
        over (the carrier right ended with it: a fresh login settles that), within it 403
        `refused` (no right in that home: a login would not help); no connection or a refusal that
        cannot be told apart 503. A person outside the operators group never sends over a reader: their send
        goes over the send-only connection of the login's access token (the login service's send-only
        credential, `SendOnly.send`, one connection for the homes of a signature), under the anchor the
        login service's `GET /v1/homes` answered;
        none known is 503. One INFO line names home and anchor; never the envelope. An envelope without
        a signature goes only where `_unsigned_refused` finds nothing against it (RT-6.64)."""
        asked = self._trust_asked(headers)
        if isinstance(asked, httpd.Response):
            return asked
        person, req, record = asked
        view = self._view(self._session_token(headers))
        if record is not None and (no := await self._unsigned_refused(headers, view, record)):
            return no
        access = "" if person.operator else await self._outsider_access(headers, view, req)
        if isinstance(access, httpd.Response):
            return access
        if no := await self._pattern_refused(headers, view, req):
            return no
        sent = await view.trust_send(req, access)
        if sent == "sent":
            log.info("console trust: home %s by %s: sent", req.home, view.anchor())
        return self._trust_answer(sent, person)

    async def _own_trust(self, query: dict[str, str], headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/trust/own` (RT-6.52 step 10d, #1595): the signed settings of the session's own person as this
        session's reader got them from the trust stream, `{"state","records":[{"home","envelope"}]}`, the envelope as
        base64url. Nothing of the request says whose; the server judges and logs none."""
        if self._operator(headers) is None:
            return _unauthorized()
        return httpd.Response.json(self._view(self._session_token(headers)).own_trust(), headers=API_HEADERS)

    async def _own_trust_retry(self, query: dict[str, str], headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/trust/own/retry`: "Try again" where the settings could not be read (`View.own_trust_retry`).
        The page's own fetch only (403), a session (401)."""
        if not self._same_origin(headers):
            return httpd.Response.json({"error": "cross-site request"}, 403, API_HEADERS)
        if self._operator(headers) is None:
            return _unauthorized()
        did = await self._view(self._session_token(headers)).own_trust_retry()
        return httpd.Response.json({"did": did}, headers=API_HEADERS)

    def _trust_asked(self, headers: dict[str, str]
                     ) -> tuple[auth.Operator, trustsend.Request, pinning.Checked | None] | httpd.Response:
        """Who sends, and what: the page's own fetch, a session, a body as it must be, a fresh login, a send
        left in this minute; or the refusal."""
        if not self._same_origin(headers):
            return self._trust_refused("cross_site", 403)
        person = self._operator(headers)
        if person is None:
            return _unauthorized()
        asked = self._trust_request(headers)
        if isinstance(asked, httpd.Response):
            return asked
        if not answers.login_fresh(person.auth_time):
            return httpd.Response.json({"state": "login_stale", "login": FRESH_LOGIN},
                                       status=403, headers=API_HEADERS)
        if not self.trust_bounds.take(person.sub or person.username):
            return self._trust_refused("rate", 429)
        return (person, *asked)

    def _trust_request(self, headers: dict[str, str]
                       ) -> tuple[trustsend.Request, pinning.Checked | None] | httpd.Response:
        """The body's request, and its record where that has no signature; or the refusal."""
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return self._trust_refused("media_type", 415)
        try:
            req = trustsend.decode_request(headers.get(":body", "").encode("latin-1"))
            return req, trustsend.unsigned_record(req.envelope)
        except trustsend.TooLarge:
            return self._trust_refused("body", 413)
        except trustsend.BadRequest as exc:
            return httpd.Response.json({"state": "body", "why": str(exc)}, status=400,
                                       headers=API_HEADERS)

    def _trust_answer(self, sent: str, person: auth.Operator) -> httpd.Response:
        """The answer to what became of the publish."""
        if sent == "refused":
            # NATS says no. Past the login's window the carrier right ended with it: a fresh
            # login settles that. Within it the person has no right in that home: a login
            # would send them round in circles
            if not answers.login_fresh(person.auth_time):
                return httpd.Response.json({"state": "login_stale", "login": FRESH_LOGIN},
                                           status=403, headers=API_HEADERS)
            return self._trust_refused("refused", 403)
        if sent != "sent":
            return self._trust_refused("unavailable", 503)
        return httpd.Response.json({"sent": True}, status=200, headers=API_HEADERS)

    def _answerer(self, headers: dict[str, str]) -> auth.Operator | httpd.Response:
        """The session's person who may answer, or the refusal: 401 without a session,
        403 `not_operator` for a session that is neither in the operators group nor a member's
        with a reader of her own (RT-6.43 step 1; a member since 0.131.0, #1341: which ask and
        which choice stay `answer_check`'s, the right her own credential's)."""
        operator = self._operator(headers)
        if operator is None:
            self.telemetry.note_answer_refused("no_session")
            return _unauthorized()
        if not operator.operator and not self._member_view(headers):
            return self._answer_refused("not_operator", 403)
        return operator

    def _answer_not_sent(self, who: str, req: "answers.Request | verdicts.Request | remarks.Request",
                         slot: "asyncio.Future[answers.Result]", sent: str,
                         view: View | None = None,
                         bounds: answers.Bounds | None = None) -> httpd.Response:
        """Nothing reached the agent: never 202 `sent` (#628). NATS refused the publish: once
        the credential's answer right ended (its own record's `answer_until` passed; no
        fresh-login window since 0.127.0, #1167) 403 `login_stale` with the path of a fresh login;
        while it holds 403 `no_right` (#1088): the credential has no answer right in that home (a
        halted or retired home, an ask outside the agent's attested home: answer in the
        chat), or the agent trusted the person only after this credential was issued, which
        a fresh login settles, so the path of one comes along, but no stale gate. No
        connection, a refusal that cannot be told apart, or one while a credential the
        fresh-login window cut is being renewed (#1167, `View.answer_renewing`), or an early
        renewal is still to come (#1349), 503. The next try is no repeat."""
        (bounds or self.answer_bounds).forget(who, req)
        if sent == "refused" and _renewing(view, req.home):
            sent = "unavailable"
        stale = view is None or not view.answer_right()
        if sent == "refused" and not stale:
            log.warning("console answer: NATS refused the answer in home %s while the credential"
                        " holds its answer right: no answer right there", req.home)
            slot.set_result(answers.Result(403, {"state": "no_right", "login": FRESH_LOGIN}))
            return self._answer_refused("no_right", 403, {"login": FRESH_LOGIN})
        if sent == "refused":
            slot.set_result(answers.Result(403, {"state": "login_stale", "login": FRESH_LOGIN}))
            return self._answer_refused("login_stale", 403, {"login": FRESH_LOGIN})
        slot.set_result(answers.Result(503, {"state": sent}))
        return self._answer_refused("unavailable", 503)

    async def _repeated(self, who: str, req: answers.Bounded,
                        bounds: answers.Bounds | None = None) -> answers.Result | None:
        """The first try's result for the same answer within a minute; None when there is
        none, also when that first try was cancelled (its request ended without an answer),
        so this one goes on as a new try rather than dropping its connection."""
        first = (bounds or self.answer_bounds).repeat(who, req)
        if first is None:
            return None
        try:
            return await asyncio.shield(first)
        except asyncio.CancelledError:
            if first.cancelled():
                return None
            raise

    # --- a person's own homes (RT-6.50): the login service decides, as the person ---------

    async def _as_person(self, headers: dict[str, str]
                         ) -> tuple[auth.Operator, str] | httpd.Response:
        """The session's person and a fresh access token of their own login, or the
        refusal: 501 with the page off, 401 without a session (or once its tokens are
        refused: the session ends), 502 when the realm cannot renew them."""
        if self.directory is None:
            return httpd.Response.json({"error": "the Manage page is off: the console has no"
                                        " CB_CONSOLE_DIRECTORY_API"}, 501, API_HEADERS)
        person = self._operator(headers)
        token = self._session_token(headers)
        view = self.sessions.view(token) if token else None
        keys = getattr(view, "keys", None)
        if person is None or keys is None:
            return _unauthorized()
        try:
            return person, await keys.access()
        except auth.Refused:
            assert token is not None
            self.sessions.drop(token)
            return _unauthorized()
        except (auth.AuthError, httpx.HTTPError, OSError, TimeoutError) as exc:
            log.warning("console homes: the login's tokens could not be renewed: %s",
                        type(exc).__name__)
            return httpd.Response.json({"error": "the login server did not answer"}, 502,
                                       API_HEADERS)

    async def _read_directory(self, view: View, access: str) -> None:
        """Ask the login service's `GET /v1/homes` for a person outside the operators group (their
        send-only key has no login record; a member's reader may bring one, ADR-035): their anchor and their owned and member homes, kept in the session's
        view (RT-6.52 step 10a). At most once in DIRECTORY_EVERY_SEC, an unanswered or empty try
        included, so neither `/v1/me` nor a send hammers it."""
        if self.directory is None or _operator_reader(view):
            return
        now = time.monotonic()
        if view.directory_read_at is not None and now - view.directory_read_at < DIRECTORY_EVERY_SEC:
            return
        view.directory_read_at = now
        try:
            answer = await self.directory.list(access)
        except homes.Unreachable:
            view.sender_homes = None      # no answer, no homes: a stale list must not outlive the login service's word
            view.directory_down = True
            return
        view.directory_down = False
        self._keep_directory(view, answer)

    async def _learn_anchor_of(self, operator: auth.Operator, view: View) -> None:
        """`/v1/me` for a person outside the operators group: no login record, so the anchor is the
        login service's own answer, asked until it is known (not more often than DIRECTORY_EVERY_SEC)."""
        if operator.operator or view.sender_anchor is not None or view.keys is None:
            return
        try:
            await self._read_directory(view, await view.keys.access())
        except (auth.AuthError, httpx.HTTPError, OSError, TimeoutError):
            pass

    @staticmethod
    def _keep_directory(view: View, answer: homes.Answer) -> None:
        """The anchor (a subject token, never `-`) and the owned and member home names of the login
        service's answer; nothing of a reader's session; an answer that is not a 200 clears the homes."""
        doc = answer.doc
        if _operator_reader(view):
            return
        view.directory_read_at = time.monotonic()
        if answer.status != 200 or not isinstance(doc, dict):
            # the login service refused or said something else: the homes it listed before are no longer its word
            # (a braked or removed person's `/v1/homes` may still answer 200, but not a refusal), so none are kept
            view.sender_homes = None
            return
        anchor = doc.get("anchor")
        if isinstance(anchor, str) and notices.TOKEN_RE.fullmatch(anchor) and anchor != NO_OWNER:
            view.sender_anchor = anchor

        def names(key: str) -> frozenset[str]:
            rows = doc.get(key)
            return frozenset(r["name"] for r in rows if isinstance(r, dict) and isinstance(r.get("name"), str)
                             ) if isinstance(rows, list) else frozenset()

        view.sender_homes = (names("owned"), names("member"))

    # --- the console's reads of a home's posts (#796, ADR-015's amendment) -----------------

    async def _reads(self, headers: dict[str, str]
                     ) -> tuple[threads.Reads, str] | httpd.Response:
        """The session's reads of a home's posts and the person's own access token, or
        the refusal: a reader's session (an operator's or a member's, ADR-035), the login
        service's address (a read is its route the page asks, the bounds its own) and a
        live reader of the session's own. The member's right the service checks at every
        read; its refusal is the page's lock."""
        if refused := self._not_reader(headers):
            return refused
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        person, access = got
        view = self._view(self._session_token(headers))
        if view.reader is None:
            return httpd.Response.json({"error": "the session reads no bus"}, 503,
                                       API_HEADERS)
        assert self.directory is not None      # _as_person answers 501 without it
        return (threads.Reads(self.settings, self.directory, view.reader,
                              person.sub), access)

    async def _read_answer(self, run) -> httpd.Response:
        """One read's answer as the page's response: the login service's statuses as
        they come — its 403 the lock, its 429 the page's "again later" — and 502/503 when
        neither it nor the reader could be reached."""
        try:
            answer = await run
        except homes.Unreachable:
            return httpd.Response.json({"error": "the login service did not answer"}, 502,
                                       API_HEADERS)
        except (NoConnection, threads.Refused):
            return httpd.Response.json({"error": "the read could not run"}, 503, API_HEADERS)
        return httpd.Response.json(answer.doc, answer.status, API_HEADERS)

    async def _read_route(self, path: str, query: dict[str, str],
                          headers: dict[str, str]) -> httpd.Response:
        """One of the four read routes of a home's posts (#796): a thread's page, an
        agent's latest posts, the posts behind the ids an ask names, or the chat's link
        of one post."""
        if path.startswith("/v1/threads/"):
            return await self._thread_page(path, query, headers)
        if path.startswith("/v1/latest/"):
            return await self._latest_list(path, headers)
        if path.startswith("/v1/chat-link/"):
            return await self._chat_link(path, headers)
        return await self._ask_posts(query, headers)

    async def _thread_page(self, path: str, query: dict[str, str],
                           headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/threads/<id>[?next=<cursor>]`: one page of the thread whose root the
        id names (`n1:<home>:<seq>`, a Mattermost id the thread's own 404); the root and its
        replies alone, at most fifty posts a page, ending with the next page's cursor or
        None. 404 for a root the stream no longer holds."""
        got = await self._reads(headers)
        if isinstance(got, httpd.Response):
            return got
        reads, access = got
        root_id = unquote(path.removeprefix("/v1/threads/"))
        if not root_id or "/" in root_id:
            return httpd.Response.text("the thread is named by one post's id", 400)
        return await self._read_answer(reads.thread(access, root_id, query.get("next")))

    async def _latest_list(self, path: str, headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/latest/<home>/<agent>`: the agent's ten latest posts in its home, one
        read whose search the login service makes itself."""
        got = await self._reads(headers)
        if isinstance(got, httpd.Response):
            return got
        reads, access = got
        named = unquote(path.removeprefix("/v1/latest/")).split("/")
        if len(named) != 2 or not named[0] or not named[1]:
            return httpd.Response.text("the latest posts are named by a home and an agent", 400)
        return await self._read_answer(reads.latest(access, named[0], named[1]))

    async def _chat_link(self, path: str, headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/chat-link/<id>`: the chat's absolute https link of the post the id
        names, the bridge's answer to the session's own request; null without one — no
        bridge, no copy of the post, no answer in time. Never an error: the page's
        button is simply not there; but one session's requests are bounded the
        confirmations' way — behind the session's own check, so a request without a
        login consumes none of it — past the bound the answer is 429, and at most two
        of its link reads run at once: each holds the reader's wait for the bridge's
        answer, and a page's own burst must not run many together."""
        got = await self._reads(headers)
        if isinstance(got, httpd.Response):
            return got
        reads, _access = got
        token = self._session_token(headers) or ""
        if not self._link_allowed(token) or not self._link_enter(token):
            return httpd.Response.json({"error": "too many requests"}, 429, API_HEADERS)
        try:
            post_id = unquote(path.removeprefix("/v1/chat-link/"))
            if not post_id or "/" in post_id:
                return httpd.Response.text("the chat link is named by one post's id", 400)
            return httpd.Response.json(
                {"link": (await reads.chat_link(post_id) or {}).get(post_id)}, headers=API_HEADERS)
        finally:
            self._link_leave(token)

    async def _ask_posts(self, query: dict[str, str], headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/posts?ids=<id>,…`: the posts behind the ids an ask names, their
        author and time alone, in one read per home (at most sixteen ids in all)."""
        got = await self._reads(headers)
        if isinstance(got, httpd.Response):
            return got
        reads, access = got
        named = [post_id for post_id in query.get("ids", "").split(",") if post_id]
        return await self._read_answer(reads.ask_ids(access, named))

    async def _may_send_home(self, view: View, access: str, req: trustsend.Request) -> bool:
        """Only for a home the login service lists as the person's own or as one they belong to (their
        agents may run in either): any other is refused before a connection is made (the review of #985
        and #987). It is a coarse filter of the console's; the login service grants the subject only for
        a home of the person's own agents. The list is read again, at most once in DIRECTORY_EVERY_SEC, before a home is called unknown."""
        def listed() -> bool:
            if view.sender_homes is None:
                return False
            owned, member = view.sender_homes
            return req.home in owned or req.home in member

        if listed():
            return True
        await self._read_directory(view, access)
        return listed()

    async def _homes_list(self, query: dict[str, str],
                          headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/homes` (RT-6.50 step 4): the person's own homes, those offered to
        them and their people's names, as the login service answers; each own home that
        is not retired with its "Add agent" join URL and commands (ADR-028 point 6)."""
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        person, access = got
        assert self.directory is not None
        directory = self.directory
        try:
            answer = await self._under_way.call(self._session_token(headers) or "", "homes",
                                                lambda: directory.list(access))
        except homes.Unreachable as exc:
            log.warning("console homes: %s", exc)
            return httpd.Response.json({"error": "the login service did not answer"}, 502,
                                       API_HEADERS)
        doc = answer.doc
        view = self._view(self._session_token(headers))
        self._keep_directory(view, answer)
        if answer.status == 200 and isinstance(doc, dict):
            doc["join"] = self._home_joins((doc.get("owned"), doc.get("member")), person.username)
        return _from_login(doc, answer)

    async def _my_agents(self, query: dict[str, str],
                         headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/my-agents` (RT-6.50 step 10, #927): the person's own agents that hold a
        credential now, as the login service lists them for her token: only name, readable name
        (`alias`, from 0.121.0, left out when it has none or is not of an alias's form), home,
        last credential and, from its presence, the two follow flags (RT-6.54 step 8) and the
        level of signed approvals (RT-6.52 step 13) and the number of the foreign-requests record
        (#1495) of each, whatever else the answer holds. The login service's `trust_homes` (#1902)
        is read for the trust state (`_trust_homes`) and not passed on: the page gets `trust`. The
        page is open to a person outside the operators group; the filter is the login service's, never a parameter."""
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        _person, access = got
        assert self.directory is not None
        try:
            answer = await self.directory.my_agents(access)
        except homes.Unreachable as exc:
            log.warning("console my agents: %s", exc)
            return httpd.Response.json({"error": "the login service did not answer"}, 502,
                                       API_HEADERS)
        doc: Any = answer.doc
        view = self._view(self._session_token(headers))
        if answer.status == 200:
            rows = doc.get("agents") if isinstance(doc, dict) else None
            kept = [
                {"name": r["name"], "home": r.get("home", ""), "last_login": r.get("last_login", 0),
                 **_alias_field(r.get("alias")), **_follow_fields(r), **_approvals_field(r),
                 **_foreign_requests_field(r)}
                for r in (rows if isinstance(rows, list) else [])
                if isinstance(r, dict) and isinstance(r.get("name"), str)]
            trust = await _trust_state(view, kept, _person, _trust_homes(view, doc))
            doc = {"agents": kept, **({"trust": trust} if trust is not None else {})}
        return _from_login(doc, answer)

    def _home_joins(self, lists: tuple[Any, ...], username: str) -> dict[str, Any]:
        """The join URL and commands of each home of the person's own and of each they are
        a member of (ADR-028 point 6, RT-6.50 step 11), none for a retired one. ?owner= is
        always the person who joins, never the home's owner; a home or username the host's
        parser refuses has none. Never a fingerprint (RT-6.48 step 2). It grants nothing:
        the login service checks at the login who may join."""
        out: dict[str, Any] = {}
        for name in (n for rows in lists for n in _live_homes(rows)):
            try:
                made = self._join(name, username)
            except Refused:
                try:
                    made = self._join(name)
                except Refused:
                    continue
            out[name] = {"url": made.url, "record": made.record or None,
                         "commands": self._join_commands(made)}
        return out

    async def _homes_act(self, query: dict[str, str],
                         headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/homes/act` (RT-6.50 steps 2, 5 and 6): one act of ``homes.ACTS`` on the
        person's own home, sent to the login service as that person. The page's own fetch
        only (403), JSON of at most 4 KiB (415, 413, 400), at most HOMES_ACT_BURST acts in
        HOMES_ACT_WINDOW_SEC per person (429); the login service's status and answer as
        they come, its failure 502. One INFO line names the act, the home and the person,
        never a token."""
        if not self._same_origin(headers):
            return httpd.Response.json({"error": "cross-site request"}, 403, API_HEADERS)
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return httpd.Response.json({"error": "JSON only"}, 415, API_HEADERS)
        raw = headers.get(":body", "").encode("latin-1")
        if len(raw) > homes.REQUEST_MAX:
            return httpd.Response.json({"error": "body too large"}, 413, API_HEADERS)
        try:
            req = homes.decode(raw)
        except homes.BadAct as exc:
            return httpd.Response.json({"error": str(exc)}, 400, API_HEADERS)
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        person, access = got
        if not self._act_allowed(person.sub or person.username):
            return httpd.Response.json({"error": "too many requests"}, 429, API_HEADERS)
        assert self.directory is not None
        self._under_way.act()  # a read begun before it is not joined after it
        try:
            answer = await self.directory.act(access, req)
        except homes.Unreachable as exc:
            log.warning("console homes: %s %s: %s", req.act, req.home, exc)
            return httpd.Response.json({"error": "the login service did not answer"}, 502,
                                       API_HEADERS)
        finally:
            self._under_way.act()  # nor is one begun during it: the login service may have done the act anyway
        log.info("console homes: %s %s by %s: %d%s", req.act, req.home, person.username,
                 answer.status, _refusal(answer))
        return _from_login(answer.doc, answer)

    async def _join_pending(self, query: dict[str, str],
                            headers: dict[str, str]) -> httpd.Response:
        """`POST /join/v1/pending` (ADR-040 point 3, RT-6.51 step 12): a host announces,
        renews or ends a login that waits. Public, no login: an entry carries no link and no
        code, so a stranger's gets at most a row with a wrong host name, shown to the owner it
        names and to nobody else. JSON only (415); the rate bound, the entry bounds, the 400
        and the 410 are ``joinpending.answer``'s. Nothing is sent to NATS or to any host."""
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return httpd.Response.json({"error": "JSON only"}, 415, API_HEADERS)
        source = served.source_of(headers.get(":peer", ""), headers.get("x-forwarded-for", ""),
                                  self.bound.proxies)
        reply = joinpending.answer(self.join_pending, headers.get(":body", "").encode("latin-1"),
                                   source)
        extra = (("Retry-After", served.retry_after(reply.retry_after)),) if reply.retry_after else ()
        return httpd.Response.json(reply.doc, reply.status, API_HEADERS + extra)

    async def _join_pending_list(self, query: dict[str, str],
                                 headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/join-pending` (ADR-040 point 3.3): the logins that wait for the person
        in the session, and where "Sign in" goes: the console's own ``CB_LOGIN_ISSUER`` +
        ``/device``, never anything a host sent; null when none is served. ``agent_logins``:
        where the person ends all their agents' logins (#1378, ``joinpending.agent_logins``)."""
        person = self._operator(headers)
        if person is None:
            return _unauthorized()
        served_now = dict(self.settings.served)
        issuer = served_now.get("CB_LOGIN_ISSUER", "").rstrip("/")
        return httpd.Response.json(
            {"entries": self.join_pending.of(person.username),
             "sign_in": issuer + "/device" if issuer else None,
             "agent_logins": joinpending.agent_logins(
                 issuer, served_now.get("CB_LOGIN_CLIENT_ID", ""))}, 200, API_HEADERS)

    async def _keys_list(self, query: dict[str, str],
                         headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/keys` (RT-6.55 step 4): the person's own key list, as the login service
        answers it for their token (keys, removed ids, relying party id and origin)."""
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        _person, access = got
        assert self.directory is not None
        directory = self.directory
        try:
            answer = await self._under_way.call(self._session_token(headers) or "", "keys",
                                                lambda: directory.keys_list(access))
        except homes.Unreachable as exc:
            log.warning("console keys: %s", exc)
            return httpd.Response.json({"error": "the login service did not answer"}, 502,
                                       API_HEADERS)
        return _from_login(answer.doc, answer)

    async def _keys_act(self, query: dict[str, str],
                        headers: dict[str, str]) -> httpd.Response:
        """`POST /v1/keys/act` (RT-6.55 step 4): register a key (`put`, an envelope the page
        signed) or remove one, sent to the login service as the person. The page's own fetch
        only (403), JSON of at most KEYS.REQUEST_MAX bytes (415, 413, 400), at most
        HOMES_ACT_BURST acts per person in HOMES_ACT_WINDOW_SEC (429); the login service's status
        and answer as they come. One INFO line names the act and the person, never a token or
        an envelope."""
        if not self._same_origin(headers):
            return httpd.Response.json({"error": "cross-site request"}, 403, API_HEADERS)
        if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            return httpd.Response.json({"error": "JSON only"}, 415, API_HEADERS)
        raw = headers.get(":body", "").encode("latin-1")
        if len(raw) > keys.REQUEST_MAX:
            return httpd.Response.json({"error": "body too large"}, 413, API_HEADERS)
        try:
            req = keys.decode(raw)
        except keys.BadAct as exc:
            return httpd.Response.json({"error": str(exc)}, 400, API_HEADERS)
        got = await self._as_person(headers)
        if isinstance(got, httpd.Response):
            return got
        person, access = got
        if not self._act_allowed(person.sub or person.username):
            return httpd.Response.json({"error": "too many requests"}, 429, API_HEADERS)
        assert self.directory is not None
        self._under_way.act()  # a read begun before it is not joined after it
        try:
            answer = await self.directory.keys_act(access, req)
        except homes.Unreachable as exc:
            log.warning("console keys: %s: %s", req.act, exc)
            return httpd.Response.json({"error": "the login service did not answer"}, 502,
                                       API_HEADERS)
        finally:
            self._under_way.act()  # nor is one begun during it: the login service may have done the act anyway
        log.info("console keys: %s by %s: %d", req.act, person.username, answer.status)
        return _from_login(answer.doc, answer)

    def _act_allowed(self, who: str) -> bool:
        now = time.monotonic()
        if who not in self._act_rate and len(self._act_rate) >= CONFIRM_SESSIONS_MAX:
            self._act_rate.clear()
        seen = self._act_rate.setdefault(who, deque())
        while seen and now - seen[0] > HOMES_ACT_WINDOW_SEC:
            seen.popleft()
        if len(seen) >= HOMES_ACT_BURST:
            return False
        seen.append(now)
        return True

    def _confirm_allowed(self, token: str) -> bool:
        now = time.monotonic()
        if token not in self._confirm_rate and len(self._confirm_rate) >= CONFIRM_SESSIONS_MAX:
            self._confirm_rate.clear()
        seen = self._confirm_rate.setdefault(token, deque())
        while seen and now - seen[0] > CONFIRM_WINDOW_SEC:
            seen.popleft()
        if len(seen) >= CONFIRM_BURST:
            return False
        seen.append(now)
        return True

    def _link_allowed(self, token: str) -> bool:
        """One session's chat-link requests, bounded the confirmations' way: each holds
        the reader's wait for the bridge's answer, so a page's own bursts stay fine and
        a loop cannot hold them all."""
        now = time.monotonic()
        if token not in self._link_rate and len(self._link_rate) >= CONFIRM_SESSIONS_MAX:
            self._link_rate.clear()
        seen = self._link_rate.setdefault(token, deque())
        while seen and now - seen[0] > LINK_WINDOW_SEC:
            seen.popleft()
        if len(seen) >= LINK_BURST:
            return False
        seen.append(now)
        return True

    def _link_enter(self, token: str) -> bool:
        """One more of the session's chat-link reads running, or False past two: each
        holds the reader's wait for the bridge's answer, so the bound of requests does
        not stop many from running together. `_link_leave` gives the place back."""
        running = self._link_running.get(token, 0)
        if running >= LINK_RUNNING_MAX:
            return False
        self._link_running[token] = running + 1
        return True

    def _link_leave(self, token: str) -> None:
        running = self._link_running.get(token, 1) - 1
        if running > 0:
            self._link_running[token] = running
        else:
            self._link_running.pop(token, None)

    def _data_of(self, path: str) -> Path | None:
        """A file of the built app inside web_dir, or None. No traversal."""
        if not self.settings.web_dir:
            return None
        root = Path(self.settings.web_dir).resolve()
        rel = path.lstrip("/").split("?")[0]
        if rel == "favicon.svg" or rel.startswith("assets/"):
            want = (root / rel).resolve()
            # an assets/ path stays inside assets/: `assets/../build.json`
            # must not reach the rest of the built app (#182)
            inside = root / "assets" if rel.startswith("assets/") else root
            if want.is_file() and inside in want.parents:
                return want
        return None

    def _static(self, path: str) -> httpd.Response:
        if not self.settings.web_dir:
            return httpd.Response.text("Choirbus console: no built web app set"
                                       " (CB_CONSOLE_WEB_DIR)", 404)
        root = Path(self.settings.web_dir).resolve()
        if path in ("/", ""):
            file = root / "index.html"
        else:
            file = self._data_of(path) or (root / "index.html")
        if not file.is_file():
            return httpd.Response.text("no built web app", 404)
        body = file.read_bytes()
        kind = STATIC_TYPES.get(file.suffix, "application/octet-stream")
        cache = (CACHE_HASHED if (root / "assets") in file.parents
                 else CACHE_REVALIDATE)
        return httpd.Response(status=200, body=body, content_type=kind,
                               headers=STATIC_HEADERS + cache)

    # --- the fleet stream ----------------------------------------------------------------

    def _stream(self, token: str | None) -> httpd.Response | httpd.SSE:
        """One fleet stream over SSE: the first event is a snapshot; every
        change after it is one ``card`` event per changed or new agent and
        one ``drop`` per gone agent — the app's three event shapes, and
        each stream diffs against what it sent itself. The stream ends
        with its session (logout, expiry) and counts against its cap."""
        if not self.settings.login_off:
            person = self.sessions.get(token)
            if person is None:
                return _unauthorized()
            if not person.operator and not _member_reader(self._view(token)):
                # a member's session streams its own fleet (ADR-035 point 5)
                return _not_in_group()
        open_now = self._streams.get(token or "-", 0)
        if token and open_now >= STREAMS_PER_OPERATOR:
            return httpd.Response.json({"error": "too many fleet streams"}, 429,
                                        API_HEADERS)
        view = self._view(token)
        wake = asyncio.Event()
        view.wakes.add(wake)
        view.page_opened()     # a refused first login is tried again only while a page is open
        if token:
            self._streams[token] = open_now + 1

        def done() -> None:
            view.wakes.discard(wake)
            view.page_closed()
            if token:
                left = self._streams.get(token, 1) - 1
                if left > 0:
                    self._streams[token] = left
                else:
                    self._streams.pop(token, None)

        sent: dict[str, dict[str, Any]] = {}

        def next_events() -> list[dict[str, Any]]:
            # the anchor decides which cards carry the last post (#201): a card
            # changes, and is sent again, when the login's own record arrives
            cards: dict[str, dict[str, Any]] = {
                c["name"]: c for c in view.fleet.cards(view.anchor())}
            if not view.fleet.synced or not sent:
                sent.clear()
                sent.update(cards)
                return [{"type": "snapshot", "cards": list(cards.values())}]
            out: list[dict[str, Any]] = [{"type": "card", "card": cards[name]}
                                    for name in sorted(cards)
                                    if cards[name] != sent.get(name)]
            out += [{"type": "drop", "name": name}
                    for name in sorted(sent) if name not in cards]
            sent.clear()
            sent.update(cards)
            return out

        first = next_events()
        return httpd.SSE(first=first[0], changes=wake, snapshot=next_events,
                         alive=(None if not token
                                else lambda: self.sessions.get(token) is not None),
                         teardown=done,
                         beat=next_events)  # the same diff, on the beat

    # --- routing ---------------------------------------------------------------------------

    async def handle(self, path: str, query: dict[str, str],
                     headers: dict[str, str]) -> httpd.Response | httpd.SSE:
        home = join.route(path) if headers.get(":method", "GET") == "GET" else None
        # a join URL's page (ADR-028, RT-6.51 step 11): public, under the served
        # settings' rate bound; GET only, a POST there meets _route's 405
        answer = (self._join_page(home, query, headers) if home is not None
                  else await self._route(path, query, headers))
        # the console's own observation (#158): every answered request, by its
        # bucketed route, its method (the logout posts) and its status; an
        # SSE counts as the 200 its stream answers
        self.telemetry.note(telemetry.route_bucket(path, self.settings.health_path),
                            headers.get(":method", "GET"),
                            getattr(answer, "status", 200))
        return answer

    @staticmethod
    async def _read_payload(view: Any, path: str, span: str) -> Any:
        """The body of one of the operator's read-only lists (RT-6.43 steps 6, 8 and 15)."""
        if path == "/v1/stats":
            return await view.stats.reports_async(span)
        reads = {"/v1/asks": view.asks, "/v1/prompts": view.prompts, "/v1/notices": view.notices}
        return reads.get(path, view.agent_stats)()

    async def _route(self, path: str, query: dict[str, str],
                     headers: dict[str, str]) -> httpd.Response | httpd.SSE:
        s = self.settings
        if (headers.get(":method", "GET") == "POST") != (path in POST_PATHS):
            # the logout and the owner's "Seen" alone change state and take POST
            # only, so no cross-site link or <img> can end a session or confirm a
            # notice (RT-6.43 step 9, RT-6.34)
            return httpd.Response(status=405, body=b"method not allowed",
                                  content_type="text/plain",
                                  headers=(("Allow", "POST" if path in POST_PATHS
                                            else "GET"),))
        if path in self._own:
            # the routes with a handler of their own: the owner's "Seen" on a
            # theft notice (RT-6.34) and the served settings (RT-6.48)
            return await self._own[path](query, headers)
        if path == s.health_path:
            # readiness: the settings held at the start, and the NATS server
            # answers (a TLS handshake for tls://). There is no reader before
            # a login (RT-6.43), so no fleet to wait for: each operator's
            # connection is that session's, renewed and retried on its own.
            # The pin's state is named, never the reason's detail (RT-6.48);
            # a pin that does not verify makes the console no less ready
            if not await self._ready():
                return httpd.Response.text("the NATS server does not answer\n"
                                           + self._health(), 503)
            return httpd.Response.text("ok\n" + self._health())
        if path == "/livez":
            # liveness: the process serves; every reader retries on its own
            return httpd.Response.text("ok")
        if path in ("/login", "/callback"):
            if s.login_off:
                return httpd.Response.text("login off", 400)
            if self.endpoints is None:
                return httpd.Response.text("the issuer's endpoints are not"
                                           " in yet", 503)
            return await self._login(path, query, headers)
        if path == "/v1/me":
            if self._operator(headers) is None:
                return _unauthorized()
            operator = self._operator(headers)
            assert operator is not None
            view = self._view(self._session_token(headers))
            await self._learn_anchor_of(operator, view)
            return httpd.Response.json(
                {"username": operator.username, "display_name": operator.display,
                 "groups": list(operator.groups),
                 # the session's own reading (RT-6.43): "reading", "waiting: …",
                 # "refused: …", "ended…" — the reason a fleet stays empty
                 "bus": view.bus(), "build": self.build.as_json(),
                 # how long this login may still send its keys (the trust right's
                 # fresh-login window, RT-6.52 step 10a; answering an ask needs none
                 # since 0.127.0, #1167), and the way to a fresh one: the page's hint
                 "login_fresh_sec": answers.login_fresh_sec(operator.auth_time),
                 "fresh_login": FRESH_LOGIN,
                 # in the operators group: today's views ("Administration" until that
                 # tab is designed, ask n1:ai-agent-bus-dev:12489); else the Manage page
                 # alone. A hint for the page; every route checks again
                 "operator": operator.operator,
                 # a member who is no operator reads her own sphere (ADR-035 point 5): the
                 # Agents, Asks and Progress views, answers where her own credential may (#1341), no Stats, no Administration
                 "member_view": self._member_view(headers),
                 # whether this login's credential may answer asks here (#1341): "yes" while
                 # its own record's answer_until holds, else "none" (no home where she may
                 # answer yet, or a login service before 0.131.0); the next renewal reads the
                 # right again
                 "member_answers": answers.member_answers(view),
                 # the person's anchor from the login's own record (never the login name): what
                 # the Manage page's signed objects name; absent until that record arrived
                 **_anchor_field(view),
                 # the Manage page (RT-6.50): on when the login service's address is set
                 "homes": bool(s.directory_api),
                 # "Add agent" (ADR-028 point 6, #799): the join URL's form for this person,
                 # with their username as ?owner= and the TXT record's name; never a
                 # fingerprint (RT-6.48 step 2)
                 "join": self._join_info(operator.username)},
                headers=API_HEADERS)
        if path == "/v1/fleet":
            return self._stream(self._session_token(headers))
        if path in ("/v1/asks", "/v1/prompts", "/v1/notices", "/v1/stats", "/v1/agent-stats"):
            # a member's session reads its asks, prompts and notices (ADR-035 point 5); the
            # stats stay the operators' (her reader reads no STATS either)
            if refused := self._list_gate(path, headers):
                return refused
            # RT-6.43 steps 6 and 8, #201: read-only, from the agents' own records
            # as this session's own consumers deliver them; "for me" by the
            # operator's anchor; the per-agent rows only of own or trusted agents,
            # the aggregate reports over every agent (ADR-015 point 15)
            view = self._view(self._session_token(headers))
            span = query.get("range", stats_view.DEFAULT_RANGE)
            if path == "/v1/stats" and span not in stats_view.RANGES:
                return httpd.Response.text("range: one of " + ", ".join(stats_view.RANGES), 400)
            # the year's counting runs in a worker thread (100k lines take seconds)
            # /v1/notices: the theft notices about the operator's own anchor only (RT-6.34)
            payload = await self._read_payload(view, path, span)
            return httpd.Response.json(payload, headers=API_HEADERS)
        if path in ("/v1/groups", "/v1/goals"):
            if refused := self._not_reader(headers):
                return refused
            # #283: the agents list's groups and "At a glance", counted here; #326, RT-6.43
            # step 13: the goal records of the homes this login may see, as its own goals
            # consumer delivers them: read-only, nothing computed here
            view = self._view(self._session_token(headers))
            listed = self._listed(view, path, query.get("by", "home"), query.get("scope", "mine"))
            return httpd.Response.json(listed, headers=API_HEADERS)
        if path == "/v1/graph":
            # a reader's too (#1337): built from the session's own fleet, like the list beside it
            if refused := self._not_reader(headers):
                return refused
            # #353: the graph beside the list, over the list's scope only; the
            # operator's own person node is marked from the login's own record
            # (RT-6.43 step 2), never from anything the browser sends
            view = self._view(self._session_token(headers))
            return httpd.Response.json(view.graph(query.get("scope", "mine")),
                                       headers=API_HEADERS)
        if path == "/metrics":
            # #158: who may scrape — the operator that is logged in, the same
            # right /v1/* needs; no anonymous scrape, no token of its own and no
            # new NATS right (the owner's go settled it the service variant).
            # The agent numbers are this session's own reading, the same data
            # /v1/stats shows it (RT-6.43); console metrics are the process's.
            # The unattended variant serves on its own listener only
            # (handle_metrics): a token-gated page has no place on the
            # operators' network, the owner's ask said loopback.
            if refused := self._not_operator(headers):
                return refused
            readers = [v.reader for v in self.sessions.views()
                       if v.reader is not None]
            self.telemetry.ready = await self._ready()
            return httpd.Response(status=200,
                                  body=telemetry.render(
                                      self.telemetry, self.sessions.count(),
                                      sum(self._streams.values()), readers,
                                      self._view(self._session_token(headers))).encode(),
                                  content_type="text/plain; version=0.0.4; charset=utf-8",
                                  headers=API_HEADERS)
        if (path.startswith(("/v1/threads/", "/v1/latest/", "/v1/chat-link/"))
                or path == "/v1/posts"):
            # the reads of a home's posts (#796): the session's own read under the login
            # service's bounds; the member's right is the service's to check at every
            # read, and its refusal is the page's lock
            return await self._read_route(path, query, headers)
        if path == "/logout":
            own = urlsplit(s.public_url)
            want = f"{own.scheme}://{own.netloc}"
            origin = headers.get("origin", "")
            if origin and origin != want:
                return httpd.Response.text("cross-site logout", 403)
            # a cross-site <img> or navigation sends no Origin; Fetch
            # Metadata names the site anyway (absent: as old as the header)
            fetch_site = headers.get("sec-fetch-site", "")
            if fetch_site and fetch_site not in ("same-origin", "same-site", "none"):
                return httpd.Response.text("cross-site logout", 403)
            token = self._session_token(headers)
            # the server ends it, not only the cookie
            hint = self.sessions.drop(token) if token else ""
            # RT-6.43 step 9: then the realm's own session (RP-initiated
            # logout), so /login does not slip back in through Keycloak's
            # single sign-on; the stored ID token is the hint, expired or not;
            # with no live session (a restart) the realm asks to confirm
            if s.login_off:
                response = httpd.Response.see("/")
            else:
                target = ""
                if self.endpoints is None:
                    log.warning("console logout: the issuer's endpoints are not"
                                " in yet; the Keycloak session stays open")
                else:
                    target = auth.logout_url(self.endpoints, s.client_id,
                                             f"{self.base()}/", hint)
                    if not target:
                        log.warning("console logout: the issuer names no"
                                    " end-session endpoint; the Keycloak"
                                    " session stays open")
                # without the realm's logout, a page that starts no login:
                # /login would come straight back in through the open session
                response = (httpd.Response.see(target) if target
                            else httpd.Response.text(LOGGED_OUT_LOCALLY))
            # the hint travels in the Location URL: kept out of caches and
            # of the next page's Referer (it still reaches the browser's
            # history and the access logs of Keycloak and its proxy)
            response.headers = response.headers + (
                ("Set-Cookie", f"{COOKIE}=; Path=/; Max-Age=0"),
                ("Cache-Control", "no-store"),
                ("Referrer-Policy", "no-referrer"))
            return response
        # the browser app
        operator = self._operator(headers)
        if path == "/" and operator is None:
            return httpd.Response.see("/login")
        data = self._data_of(path)
        if data is not None or path in ("/", "") or path.startswith("/assets/"):
            return self._static(path)
        return httpd.Response.text("not found", 404)

    async def _settings(self, query: dict[str, str], headers: dict[str, str]) -> httpd.Response:
        """RT-6.48: the served settings, public and from memory, under the
        endpoint's own rate bound; no CORS header, so no other site's page
        reads them in a browser."""
        if refused := self._too_many(headers):
            return refused
        return httpd.Response(status=200, body=self._served,
                              content_type="application/json", headers=API_HEADERS)

    async def _marketplace(self, query: dict[str, str], headers: dict[str, str]) -> httpd.Response:
        """Claude Code's marketplace from the verified pin, public and from
        memory, under the served settings' rate bound, no CORS header; no
        repository set: not found, as any unknown path."""
        if self._market is None:
            return httpd.Response.text("not found", 404)
        if refused := self._too_many(headers):
            return refused
        m = self._market
        return httpd.Response(status=m.status, body=m.body, content_type=m.content_type,
                              headers=API_HEADERS)

    def _join(self, home: str = "", owner: str = "") -> join.Join:
        """This console's join URL for a home and an owner hint (join.make)."""
        return join.make(self.settings.public_url, home, owner)

    def _join_commands(self, made: join.Join) -> list[str]:
        """The environment lines that set a join URL (ADR-038 point 1)."""
        return join.command(made)

    def _join_info(self, username: str) -> dict[str, Any] | None:
        """What "Add agent" needs for this person (ADR-028 point 6): the join URL of the
        console's default home with ?owner=, the TXT record's name and the commands; the
        page puts a home's name in with the same form. None when the console's address
        or the username cannot make a join URL the host takes (an http console in a
        test, a username outside the login's form): the page then says so."""
        try:
            made = self._join("", username)
        except Refused:
            try:
                made = self._join()
            except Refused:
                return None
        site = self.settings.public_url.strip().rstrip("/")
        market = self._market
        return {"base": site + join.PATH,
                "owner": made.owner, "record": made.record or None,
                "url": made.url, "commands": self._join_commands(made),
                # #799: the Agents page's "Add agent" names the release this console pinned
                # and verified, and its marketplace where it serves one (null otherwise)
                "release": self.pin.tag if self.pin.verified else None,
                "marketplace_name": self.settings.marketplace_name,
                "marketplace": (site + marketplace.MARKETPLACE_PATH
                                if market is not None and market.status == 200 else None)}

    def _join_page(self, home: str, query: dict[str, str],
                   headers: dict[str, str]) -> httpd.Response:
        """`GET /join[/<home>][?owner=]` (ADR-028 point 1, RT-6.51 step 1): what a join
        URL is and the command that uses it; public, under the served settings' rate
        bound, plain HTML without a script, never a fingerprint (RT-6.48 step 2). A home
        or owner of another form than the host's parser takes is 400 with the parser's
        reason, a fixed text that never names the value (RT-6.51 step 1)."""
        if refused := self._too_many(headers):
            return refused
        try:
            made = self._join(home, query.get("owner", ""))
        except Refused as exc:
            return httpd.Response.json({"error": f"not a join URL: {exc}"}, 400, API_HEADERS)
        return httpd.Response(status=200, body=join.page(made, self._join_commands(made)),
                              content_type="text/html; charset=utf-8", headers=API_HEADERS)

    def _too_many(self, headers: dict[str, str]) -> httpd.Response | None:
        """The 429 of the served settings' rate bound, one bucket for the three
        public paths (/settings/v1, the marketplace, /join); None when the request
        may pass."""
        wait = self.bound.admit(headers.get(":peer", ""), headers.get("x-forwarded-for", ""))
        if wait:
            return httpd.Response.json({"error": "too many requests"}, 429,
                                       API_HEADERS + (("Retry-After", served.retry_after(wait)),))
        return None

    def _health(self) -> str:
        """The health answer's lines after its first: the pin's and the
        marketplace's state, never a reason's detail."""
        return self.pin.health() + "\n" + marketplace.health(self._market)

    # --- the login flow -------------------------------------------------------------------

    async def _login(self, path: str, query: dict[str, str],
                     headers: dict[str, str]) -> httpd.Response:
        assert self.endpoints is not None
        if path == "/login":
            return self._start_login(query, headers)
        return await self._callback(query, headers)

    def _start_login(self, query: dict[str, str],
                     headers: dict[str, str]) -> httpd.Response:
        """A fresh state and PKCE verifier, kept here (the verifier never
        leaves the server), and the browser's cookie for this login alone.
        ``restarted=1`` (a callback's restart) only makes the login stricter:
        its failed callback shows the page, never a second restart."""
        assert self.endpoints is not None
        now = time.time()
        while self._state_rate and now - self._state_rate[0] > STATE_RATE_SEC:
            self._state_rate.popleft()
        if len(self._state_rate) >= STATE_RATE_MAX:
            # a flood gets a 429, never the power to evict a genuine
            # login state by filling the table (RISK-24)
            return httpd.Response.text("too many logins; wait a minute", 429)
        self._state_rate.append(now)
        # fresh=1: the realm asks for the password again, for an answer that needs a
        # login of at most 10 minutes (RT-6.43 step 14)
        url, state, verifier = auth.login_url(self.endpoints, self.settings.client_id,
                                              f"{self.base()}/callback",
                                              fresh=query.get("fresh") == "1")
        browser, labels = self._flow_list(headers)
        browser = browser or secrets.token_urlsafe(16)
        held = [x for x in labels if x != state[:8]] + [state[:8]]
        dropped, held = held[:-FLOWS_PER_BROWSER], held[-FLOWS_PER_BROWSER:]
        self._make_room(now, browser)
        login = _Login(verifier, now + STATE_TTL, _b64u_cookie(), browser,
                       query.get("restarted") == "1", auth.return_path(query.get("back")))
        self._pending[state] = login
        response = httpd.Response.see(url)
        response.headers = response.headers + (
            ("Set-Cookie", self._cookie(FLOW_PREFIX + state[:8], login.flow,
                                        int(STATE_TTL), "/callback")),
            *(("Set-Cookie", self._cookie(FLOW_PREFIX + label, "", 0, "/callback"))
              for label in dropped),
            ("Set-Cookie", self._cookie(FLOW_LIST, ".".join([browser, *held]),
                                        int(STATE_TTL))),)
        return response

    def _make_room(self, now: float, browser: str) -> None:
        """Expired states go; this browser keeps at most FLOWS_PER_BROWSER - 1
        beside the new one, found by its own random id in the server's rows
        (never by a label the client names); the whole table at most
        STATE_MAX - 1, the oldest first."""
        self._pending = {k: row for k, row in self._pending.items() if row.until > now}
        mine = sorted((k for k, row in self._pending.items() if row.browser == browser),
                      key=lambda k: self._pending[k].until)
        for key in mine[:max(0, len(mine) + 1 - FLOWS_PER_BROWSER)]:
            del self._pending[key]
        while len(self._pending) >= STATE_MAX:
            oldest = min(self._pending, key=lambda k: self._pending[k].until)
            del self._pending[oldest]

    def _flow_list(self, headers: dict[str, str]) -> tuple[str | None, list[str]]:
        """FLOW_LIST: the browser's random id, then the labels of its open
        logins, oldest first; anything else in it is dropped."""
        browser, *rest = (self._cookie_value(headers, FLOW_LIST) or "").split(".")
        labels: list[str] = []
        for label in rest[-2 * FLOWS_PER_BROWSER:]:
            if _LABEL.fullmatch(label) and label not in labels:
                labels.append(label)
        return (browser if _BROWSER.fullmatch(browser) else None), labels

    def _flow_done(self, headers: dict[str, str], label: str | None
                   ) -> tuple[tuple[str, str], ...]:
        """The callback ends its own login in the browser, on success and on
        failure alike: its cookie expires and its label leaves the list."""
        if label is None:
            return ()
        browser, labels = self._flow_list(headers)
        held = [x for x in labels if x != label]
        listed = (self._cookie(FLOW_LIST, ".".join([browser, *held]), int(STATE_TTL))
                  if browser and held else self._cookie(FLOW_LIST, "", 0))
        return (("Set-Cookie", self._cookie(FLOW_PREFIX + label, "", 0, "/callback")),
                ("Set-Cookie", listed))

    def _guard(self, on: bool) -> tuple[str, str]:
        return ("Set-Cookie", self._cookie(GUARD_COOKIE, "1" if on else "",
                                           GUARD_SEC if on else 0, "/callback"))

    async def _callback(self, query: dict[str, str],
                        headers: dict[str, str]) -> httpd.Response:
        """Keycloak's answer (RT-6.43 step 1). The state is single-use, gone at
        this first read. What a fresh login fixes (an unknown or expired state,
        a missing or foreign flow cookie, no code) restarts the login once;
        what it cannot fix shows the error page. Never logs the code, the
        state, the verifier or a token."""
        state = query.get("state", "")
        label = state[:8] if _LABEL.fullmatch(state[:8]) else None
        row = self._pending.pop(state, None)
        done = self._flow_done(headers, label)
        if "error" in query:
            word = query["error"] if _ERROR_WORD.fullmatch(query["error"]) else "an unknown error"
            log.warning("console login: Keycloak answered %s", word)
            return self._error_page(400, f"Keycloak did not complete the login ({word}).", done)
        got = self._cookie_value(headers, FLOW_PREFIX + label) if label else None
        if row is None or row.until < time.time():
            reason = "an unknown or expired login state"
        elif not query.get("code"):
            reason = "a callback without a code"
        elif not got or not hmac.compare_digest(got.encode(), row.flow.encode()):
            # a login of ours has its flow cookie; without it, it is not this
            # browser's: a fresh login of its own person, never this code
            reason = "no matching flow cookie"
        else:
            return await self._finish(query["code"], row.verifier, headers, done, row.back)
        return self._restart(reason, row, headers, done)

    def _restart(self, reason: str, row: _Login | None, headers: dict[str, str],
                 done: tuple[tuple[str, str], ...]) -> httpd.Response:
        """Once per login started: a fresh /login (new state, new verifier),
        never the old code. The control is the server's own mark: the restart
        starts a login marked restarted, whose failed callback shows the page,
        so even a browser without cookies restarts once. The guard cookie
        covers what the server cannot see, a state it no longer holds."""
        if (row is not None and row.restarted) or self._cookie_value(headers, GUARD_COOKIE):
            log.warning("console login: %s, again after a restart: the error page", reason)
            return self._error_page(400, "The login could not be completed.", done)
        log.warning("console login: %s: starting the login once more", reason)
        # #793: the restart keeps where the login started from, while the server still holds it
        back = auth.return_path(row.back if row is not None else None)
        response = httpd.Response.see("/login?restarted=1" + (f"&back={quote(back, safe='')}" if back != "/" else ""))
        response.headers = response.headers + (*done, self._guard(True))
        return response

    def _error_page(self, status: int, what: str,
                    done: tuple[tuple[str, str], ...]) -> httpd.Response:
        """Plain HTML, no script: what happened and a link to a fresh login."""
        body = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                "<title>Console login</title></head><body>"
                "<h1>The login did not complete</h1>"
                f"<p>{html.escape(what)}</p>"
                "<p><a href=\"/login\">Sign in again</a></p></body></html>")
        return httpd.Response(status=status, body=body.encode(),
                              content_type="text/html; charset=utf-8",
                              headers=API_HEADERS + (*done, self._guard(False)))

    async def _finish(self, code: str, verifier: str, headers: dict[str, str],
                      done: tuple[tuple[str, str], ...], back: str = "/") -> httpd.Response:
        """The code for tokens, the tokens for an operator, the operator for a
        session. None of these failures restarts: a fresh login would not fix
        them, or (a refused code) would only loop."""
        assert self.endpoints is not None
        s = self.settings
        try:
            tokens = await auth.exchange(self.endpoints, s.client_id,
                                         f"{self.base()}/callback", code, verifier)
        except auth.Refused as exc:
            # a stale or used code: nothing about the person
            log.warning("console login: the code was refused: %s", exc)
            return self._error_page(400, "The login expired or was already used.", done)
        except (auth.AuthError, httpx.HTTPError, OSError, TimeoutError) as exc:
            return self._fault(exc, done)
        try:
            operator = await auth.verify(s, self.endpoints, self.keyring, tokens.access)
        except auth.Refused as exc:
            # the token itself (issuer, client, expiry, no username or sub): no group
            # refuses anyone any more (ask n1:ai-agent-bus-dev:12489)
            log.warning("console login refused: %s", exc)
            return self._error_page(403, "The console could not accept this login's token."
                                    " Ask the console's operator to check its Keycloak"
                                    " client, then sign in again.", done)
        except (auth.AuthError, httpx.HTTPError, OSError, TimeoutError) as exc:
            return self._fault(exc, done)
        presented = self._session_token(headers)
        if presented:
            # a login from a browser that still holds a session ends that one
            self.sessions.drop(presented)
        token = self._open_session(operator, tokens)
        # #793: back to the page and the ask the login started from, a path of the web app only,
        # kept with the state at /login and checked again here, never read from this callback
        response = httpd.Response.see(auth.return_path(back))
        response.headers = response.headers + (
            ("Set-Cookie", self._cookie(COOKIE, token, int(s.session_sec))),
            *done, self._guard(False))
        log.info("console login: %s", operator.username)
        if operator.auth_time <= 0:
            # Without it no login is ever fresh, and the person would loop through the
            # password prompt on every key they send (RT-6.52 step 10a, console/server/README.md).
            log.warning("console login: %s: the access token carries no auth_time, so this person"
                        " cannot send keys from the console; give the console's client the"
                        " realm's \"basic\" client scope", operator.username)
        return response

    def _fault(self, exc: Exception, done: tuple[tuple[str, str], ...]
               ) -> httpd.Response:
        # discovery, token endpoint, jwks, transport: the server's fault,
        # not the person's
        log.warning("console login failed: %s: %s", type(exc).__name__, exc)
        return self._error_page(502, "The console could not reach the login server."
                                " Try again in a moment.", done)


    # --- the operator's own connection (RT-6.43) ---------------------------------------

    def _open_session(self, operator: auth.Operator, tokens: auth.Tokens) -> str:
        """A session with a view of its own and the login's tokens held once
        (``auth.Keys``: the reader's renewals and the calls to the login service
        as the person, RT-6.50); for an operator, with NATS set, a reader that
        connects as this person with a key pair made for this login. A person
        outside the operators group gets a member's reader (``member``, ADR-035): it names
        MEMBER_READ_KIND and reads what the login service cut to their sphere, the fleet
        listing only the agents whose presence came; and a `SendOnly` key: the objects of
        their own key go over the send-only credential, one connection a signature (RT-6.52
        step 10a), with the anchor and homes from the login service's `GET /v1/homes` as
        before. A login service before 0.125.0 issues the member's reader the send-only
        credential, with no own record: the reader ends its reading when no record came
        within RECORD_WAIT_SEC (``PersonReader._hold``), so it renews no credential every
        minute; a refused member's reader is retried as long as an operator's. Sends go over the
        send-only key either way (``View.trust_send``)."""
        s = self.settings
        view = View(s.presence_subject, s.stats_subject,
                    count=self.telemetry.note_event)
        view.fleet.wishes = bool(s.directory_api)   # without it the wish route answers 501: no card offers one
        sub, in_group = operator.sub, operator.operator

        async def renew(refresh: str) -> auth.Tokens:
            return await self._renew(sub, refresh, in_group)

        view.keys = auth.Keys(tokens, renew)
        if s.nats_url and not in_group:
            view.sender = SendOnly(s)       # the send-only credential: one key, one connection a signature
        if s.nats_url:
            view.fleet.presence_only = not in_group
            view.fleet.member_anchor = None if in_group else view.anchor
            view.reader = PersonReader(s, tokens, view.keys.refresh, view,
                                       until=time.time() + s.session_sec,
                                       on_end=lambda: self.sessions.end(view),
                                       member=not in_group, early_limits=self.early_limits,
                                       person=operator.sub or operator.username)
        token = self.sessions.issue(operator, s.session_sec, view,
                                    per_person=SESSIONS_PER_OPERATOR,
                                    id_token=tokens.id_token)
        if view.reader is not None:
            view.reader.start()
        return token

    async def _renew(self, sub: str, refresh: str, in_group: bool = True) -> auth.Tokens:
        """Fresh tokens for a login's renewal, verified as at the login: the
        realm's refusal, a token of another ``sub`` or, for a session that
        logged in as an operator, a token no longer in the operators' group is
        ``auth.Refused`` and ends the session (RT-6.43 step 4); so is, for a member's
        session, a token now in the operators group (ADR-035 point 6): the next login
        gets the operator's reader and views. The member group is the login service's
        check at each issue, so a renewal of a member's reader never yields more."""
        if self.endpoints is None:
            raise auth.AuthError("the issuer's endpoints are not in")
        tokens = await auth.refresh(self.endpoints, self.settings.client_id, refresh)
        operator = await auth.verify(self.settings, self.endpoints, self.keyring,
                                     tokens.access)
        if operator.sub != sub:
            raise auth.Refused("the refreshed token names another person")
        if in_group and not operator.operator:
            raise auth.Refused("the refreshed token is no longer in the operators group")
        if not in_group and operator.operator:
            raise auth.Refused("the refreshed token is in the operators group now; log in again")
        return tokens

    async def _ready(self) -> bool:
        """The check behind the readiness path: the NATS server answers, where one is set."""
        return not self.settings.nats_url or await self._nats_reachable()

    async def _nats_reachable(self) -> bool:
        now = time.monotonic()
        if self._reach is None or now - self._reach[0] > REACH_CACHE_SEC:
            self._reach = (now, await reachable(self.settings))
            self.nats_check.saw(self._reach[1], time.monotonic() - now)
        return self._reach[1]

    async def _services(self, query: dict[str, str],
                        headers: dict[str, str]) -> httpd.Response:
        """`GET /v1/services` (RT-6.66, ADR-044): the four tiles of the Stats page and the
        link to Grafana; operators only."""
        if refused := self._not_operator(headers):
            return refused
        view = self._view(self._session_token(headers))
        if self.settings.nats_url:
            await self._nats_reachable()
        seen = view.fleet
        agents = sum(c["state"] not in ("offline", "silent") for c in seen.cards(view.anchor())) if seen.synced else None
        age = time.monotonic() - seen.last_delivery_at if seen.last_delivery_at else None
        tiles = [view.services.tile("auth", seen.server_now, reading=not seen.synced),
                 service_health.nats_tile(self.nats_check, agents),
                 view.services.tile("bridge", seen.server_now, reading=not seen.synced),
                 service_health.console_tile(self.pin.status, self.started, age)]
        return httpd.Response.json({"services": tiles, "grafana": self.settings.grafana_url or None},
                                   headers=API_HEADERS)


_LABEL = re.compile(r"[A-Za-z0-9_-]{8}")      # a state's first 8 characters
_BROWSER = re.compile(r"[A-Za-z0-9_-]{22}")   # FLOW_LIST's random browser id


class _Login(NamedTuple):
    """A login started at /login and not yet called back (#526)."""
    verifier: str      # PKCE: never leaves the server
    until: float
    flow: str          # the flow cookie's value, compared whole
    browser: str       # FLOW_LIST's random id: the browser's own logins
    restarted: bool    # started by a restart: its failure shows the page
    back: str = "/"    # the web app's address to return to (#793, auth.return_path)
_ERROR_WORD = re.compile(r"[a-z_]{1,40}")     # Keycloak's error=, else not logged


def _live_homes(rows: Any) -> list[str]:
    """The names of the homes in one list of `GET /v1/homes` that are not retired: an own home
    says so with `retired`, one the person is a member of with its `state`."""
    return [r["name"] for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and isinstance(r.get("name"), str)
            and not r.get("retired") and r.get("state") != "retired"]


class TrustHomes(NamedTuple):
    """What one answer of the login service's `GET /v1/my-agents` says of the homes of the person's
    trust right (#1902). `listed`: the homes, None where the answer names none; `unknown`: the
    login service has the list but this console does not know it, which an answer without the
    field (a login service before 0.134.0, where nothing waits) is not."""
    listed: frozenset[str] | None = None
    unknown: bool = False


# an answer without the field: a login service before 0.134.0
NO_TRUST_HOMES = TrustHomes()


def _trust_homes(view: Any, doc: Any) -> TrustHomes:
    """The login service's `trust_homes` in its answer to `GET /v1/my-agents` (#1902, RT-6.50 step
    4): the homes a credential of the person names for the trust right, their agents' included;
    it works that list out, this console never does. Four cases. No such key: a login service
    before 0.134.0, no list, and none is kept for it. A list: kept for the session
    (`View.trust_homes`), only its strings. null: the login service could not read it just now,
    so the list the session read last stands, and with none yet nothing is known. Anything else
    is not known either, whatever was kept. The list is no right: `covered` is what the session's
    credential names."""
    if not isinstance(doc, dict) or "trust_homes" not in doc:
        return NO_TRUST_HOMES
    said = doc["trust_homes"]
    if isinstance(said, list):
        view.trust_homes = frozenset(h for h in said if isinstance(h, str) and h)
    elif said is not None:
        return TrustHomes(unknown=True)
    kept: frozenset[str] | None = view.trust_homes
    return TrustHomes(kept, unknown=kept is None)


def _b64u_cookie() -> str:
    import base64
    return base64.urlsafe_b64encode(secrets.token_bytes(24)).rstrip(b"=").decode()


def _member_reader(view: Any) -> bool:
    """The view's reader is a member's (ADR-035)."""
    reader = getattr(view, "reader", None)
    return reader is not None and bool(getattr(reader, "member", False))


def _operator_reader(view: Any) -> bool:
    """The view's reader is an operator's: a member's session asks the directory for its
    anchor and homes as a session without a reader did (RT-6.52 step 10a)."""
    reader = getattr(view, "reader", None)
    return reader is not None and not getattr(reader, "member", False)


def _trust_covered(homes: set[str], rows: list[dict[str, Any]], at: int) -> set[str]:
    """A home is covered at `at` where one of its rows held a credential already then (#1812):
    the login service's own clock read the trust index at the issue."""
    return {h for h in homes
            if any(r.get("home") == h and r.get("last_login", 0) <= at for r in rows)}


def _trust_trigger(view: Any) -> tuple[Any, Any]:
    """The session's reader and its early-renewal trigger, or (reader, None) where it has none (#1812)."""
    reader = getattr(view, "reader", None)
    trigger = getattr(reader, "early", None) if _operator_reader(view) else None
    return reader, trigger


async def _trust_state(view: Any, rows: list[dict[str, Any]], person: "auth.Operator",
                       trust_homes: TrustHomes = NO_TRUST_HOMES) -> dict[str, Any] | None:
    """`GET /v1/my-agents`'s `trust` (#1812): the seconds left of the login's trust window
    (RT-6.52 step 10a) and the homes of the person's own agents that the session's credential
    may write. A home is covered where one of its rows held a credential already when the
    credential was issued (`last_login`, the login service's own clock: it read the trust
    index at the issue) — but `last_login` names the issue of each agent's *current*
    credential, renewed at least every 15 minutes, so a home once covered stays it for the
    session while the login service lists it (`early.Trigger.right_homes`); the comparison
    decides only for a home new in the list. Such a home gets one early renewal, once per
    home whatever came of it (early's own bookkeeping: no loop, also not when the right
    stays away); a session that sends per signature, a member's or a send-only one, has its
    credential made at the send, so it covers every agent home. None right after the login,
    while the session's own record has not come: nothing is known of its credential yet, and
    the page gates nothing then. Nobody is granted a right: NATS still refuses the publish.

    From 0.134.0 also `waits` (#1902), left out while empty: the open homes without an agent of
    theirs where the login service gives the right as well, by its own list (`trust_homes`, less
    the homes of these rows), whatever the credential of this moment holds; `covered` has those
    of them it does hold (`early.Trigger.open_covered`), and one that is not gets its one early
    renewal like an agent's home. `waits_known: false`, only where the login service has such a
    list and this console does not know it: the page then cannot tell a home that waits from one
    that takes nothing. With a login service before 0.134.0 neither field is there."""
    homes = {r.get("home", "") for r in rows} - {""}
    # None, not an empty set: nothing is known of them, which the session's memory of the homes it
    # saw must not take for a list without any
    known = None if trust_homes.listed is None else set(trust_homes.listed) - homes
    waits = known or set()
    left = answers.login_fresh_sec(person.auth_time)
    reader, trigger = _trust_trigger(view)

    def state(covered: set[str]) -> dict[str, Any]:
        return {"left": left, "covered": sorted(covered), **({"waits": sorted(waits)} if waits else {}),
                **({"waits_known": False} if trust_homes.unknown else {})}

    if trigger is None:
        return state(homes | waits)

    def open_covered() -> set[str]:
        # only a list that is known counts as seen: the first one's homes are older than the credential
        return trigger.open_covered(known) if known is not None else set()

    listed = homes | waits
    # a home that left this list drops from the memory, before any wait; while the open homes are
    # not known, those of the last known list stay in it, unnamed in this answer
    trigger.right_homes &= listed if known is not None else listed | trigger.open_seen
    got = set(trigger.right_homes)
    iat = trigger.credential_iat
    if iat is None:
        return None
    got |= _trust_covered(homes, rows, iat) | open_covered()
    # the first home not tried yet: one that had its renewal must not stand before the others
    ask = trigger.right_untried(listed - got) if left > 0 else None
    if ask is not None and await early.renew_for_right(reader, ask):
        got |= _trust_covered(homes, rows, trigger.credential_iat or iat) | open_covered()
    # only added, never replaced: a slower ask of the same session (two tabs) holds an older list
    # and must not delete what a faster one asked for in the meantime
    trigger.right_homes |= got
    return state(trigger.right_homes & listed)


def _unauthorized() -> httpd.Response:
    return httpd.Response.json({"error": "login required"}, 401,
                               API_HEADERS)


def _not_in_group() -> httpd.Response:
    """A logged-in person outside the operators group on one of today's views."""
    return httpd.Response.json({"error": "the operators group's view"}, 403, API_HEADERS)


async def serve(settings: config.Settings) -> None:
    console = Console(settings)
    logging.basicConfig(level=logging.INFO)
    askcards.warn_prefix(os.environ)
    prompts.warn_prefix(os.environ)
    await console.start()
    log.info("console: http://%s:%d %s", settings.listen_host,
             console._http.bound_port if console._http else settings.listen_port,
             f"(web: {settings.web_dir or 'off'})")
    try:
        await asyncio.Event().wait()
    finally:
        await console.stop()
