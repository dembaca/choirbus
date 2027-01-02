"""The console's NATS side: one connection per logged-in operator (RT-6.43
steps 1 to 4, the console decision's addition of 2026-11-25 to ADR-015,
points 1 and 5 to 7). No static account any more. It reads, and writes two
things only: the owner's "Seen" on their own theft notice (RT-6.34), and the
person's answer to an agent's open ask (RT-6.43 step 14, #285).

At a login the server makes a key pair for that login, kept in memory
only, and connects with the operator's Keycloak access token, bare, as the
connect token; the key signs the server's nonce. The login service issues
the person's credential and makes the login's consumers. The console never
derives the person's name: it subscribes by the login alone —
``deliver.person.<login>.presence``, ``.stats``, ``.notices`` and the others below, ``<login>``
the login's whole public key in lower case — and learns its NATS name and
anchor from the login's own record, which the service writes at each issue on
``<presence>.person.<login>.v1`` (``{"v":1,"name","anchor","iat","exp",
"answer_until"}``) and only this login's presence consumer delivers, with the
rest. Its ``exp`` is that credential's end, ``answer_until`` the end of its
answer right (0: none; the login service grants it only within 10 minutes of a
Keycloak login and caps the credential there, #628). No inbox, no JetStream API; the two
publishes are ``notice.confirm.<anchor>.<login>`` (``confirm``) and
``<bus>.ans.<home>.<anchor>`` (``answer``), the only subjects the credential
allows, with the anchor from that own record.

Every ``RENEW_SEC`` (10 minutes), or 5 minutes before the credential's
``exp`` when that comes sooner, the reader refreshes the access token with
the refresh token of the operator's ordinary Keycloak session and connects
again with the same key: the consumers keep their position. A gap in a
consumer's delivery numbers, also one of a connection that was dead before a
renewal, makes the reader sign in once more with a new key (``relogin``, #1491).
A credential
capped at the login's window is renewed at its ``exp`` instead (``_renew_after``). The new
connection subscribes while the old one still stands, then the old one
is drained (``early.retire``) and closes; a delivery seen on both is dropped the second time, so no repeat
reads as a consumer made anew. A refresh the realm refuses, a refreshed
token without the operators' group or of another ``sub``, ends the
session. A connect the login service refuses (not an operator, unknown to
the directory, too many logins; NATS says the same when the service is
down) is retried with fresh tokens and backoff until the current
credential's ``exp``, at the first login for 15 minutes, an operator's and a
member's alike, and there only while a page of the session is open; then the
reading ends, its key and tokens wiped, its reason shown to the browser.

Connection rules as the mcp package's transport (``natsbus``): ``tls://``
anywhere, ``nats://`` only to a loopback host, TLS first on the connection.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import math
import os
import re
import secrets
import ssl
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from typing import Any, NamedTuple, Protocol, TypeVar
from urllib.parse import urlsplit

import httpx
import nkeys  # type: ignore[import-untyped]
from nats.aio.client import Client as NatsClient
from nats.errors import Error as NatsError

import hmac

from choirbus import natsbus, signedobj
from choirbus.natsbus import NO_OWNER
from choirbus.natsbus import connect_reason as _connect_reason

from . import answers, askcards, config, early, goals, groups, notices, owntrust, prompt_answer, prompts, reading, relogin, service_health, threads, trustsend, verdicts
from .auth import AuthError, Refused, Tokens
from .fleet import ASK_EXPIRED_SEC, Fleet, Sent
from .stats_view import StatsBook

T = TypeVar("T")

# nats-py's own words for what happened (its errors are "nats: <words>", never a value of
# ours): the log's NATS warnings said only a type name, "NATS UnexpectedEOF" (#1195).
_NATS_WORDS = re.compile(r"nats: [ -~]{1,160}")
# A closed or stale connection that nats-py takes up again itself.
_RECONNECTS = ("UnexpectedEOF", "StaleConnectionError")


def connect_reason(exc: BaseException) -> str:
    """natsbus.connect_reason, with nats-py's own words where that is only a type name, and a
    note where nats-py connects again by itself (#1195)."""
    reason = _connect_reason(exc)
    words = str(exc).strip()
    if type(exc) is NatsError and reason.startswith("nats: "):
        # The server's words, redacted by natsbus (#1447); the console's own guard looks at
        # the text as it came.
        return f"Error: {reason}" if _NATS_WORDS.fullmatch(words) else "Error"
    if reason != type(exc).__name__ or not _NATS_WORDS.fullmatch(words):
        return reason
    if reason in _RECONNECTS:
        return f"{reason}: {words}; connecting again"
    return f"{reason}: {words}"


log = logging.getLogger("console.nats")

RENEW_SEC = 600.0          # the credential lives 15 minutes; renewed every 10
RENEW_BEFORE_SEC = 300.0   # ... or this long before its record's exp
RENEW_MIN_SEC = 60.0       # never sooner after a connect (a skewed clock must not hammer)
DENIALS_MAX = 64           # publish refusals NATS reported, kept to tell an answer's own
ANSWER_FLUSHES = 5         # flushes until an answer has left nats-py's pending buffer
BACKOFF_MAX_SEC = 60.0
CONNECT_TIMEOUT_SEC = 5.0
SEND_IDLE_SEC = 5.0        # a send-only connection closes this long after its last send
SEND_CONN_MAX_SEC = 40.0   # and is never used this long after its connect: the credential lasts 60 s
REACH_TIMEOUT_SEC = 3.0
PERSON = "person"          # deliver.person.<login>.… (the login service's contract)
# The kind a member's reader names in the NATS connect option `name` (ADR-035 point 1): with it
# the login service issues a member who is no operator a reader cut to their sphere, without it
# the send-only credential; an operator gets the operator's reader whatever it names
# (callout.MemberReadKind).
MEMBER_READ_KIND = "person-read"
RECORD_MAX = 4096
RECORD_WAIT_SEC = 30.0     # no own record this long after a connect: say so
CREDENTIAL_SEC = 900.0     # a person's credential, when no record told its exp
RECORD_LEEWAY_SEC = 60.0   # an own record's iat may lie this far ahead
RECORD_SPAN_MAX_SEC = 1200.0   # exp at most 20 minutes after iat
CONFIRM_LOOK_SEC = 0.25    # "Seen": how often the wait looks again without a wake
SEEN_ALL_BURST = 10        # "Seen all": the login service takes 10 of an owner's confirmations at once,
SEEN_ALL_GAP_SEC = 1.1     # then 1 a second (RT-6.34); the rest of the list goes at this gap
REPLACE_WAIT_SEC = 20.0    # a reader that replaces another has its own record by then, or the old one stays
CONFIRM_WAIT_SEC = 5.0     # "Seen": how long the route waits for the confirmed record

# the state of a reading whose connect NATS refused until the end (``PersonReader._retry_until``)
REFUSED = ("refused: the bus refused this login (not an operator or member, unknown to the directory,"
           " too many logins, or the login service is down); log out and in again")

# nats-py's text of the server's -ERR, lower-cased (#628)
_PUB_DENIED = re.compile(r'permissions violation for publish to "([^"]*)"')
# A subscription the credential does not hold: the callout denies deliver.person.<login>.goals,
# .askcards, .prompts and .trust unless the login service made the login's consumer (RT-6.46 step 4,
# #667, RT-6.43, #1595), which it does not without the stream or an anchor (#1109)
_OPTIONAL_DENIED = re.compile(r'permissions violation for subscription to "deliver\.person\.[^."]+\.(goals|askcards|prompts|trust)"')


class Ended(Exception):
    """The session's reading ends; its text is the state the browser sees."""


class NoConnection(Exception):
    """A read or a request of a login whose connection is not live (ADR-015's amendment
    of 2026-12-11: the page says the read could not run, never that it was empty)."""


Renew = Callable[[str], Awaitable[Tokens]]   # the refresh token → fresh tokens


def tls_context(settings: config.Settings) -> ssl.SSLContext | None:
    """The verifying context for a tls:// URL; None for loopback nats://."""
    if settings.nats_url.startswith("nats://"):
        return None
    return ssl.create_default_context(cafile=settings.nats_ca_file or None)


def tls_options(settings: config.Settings) -> dict[str, Any]:
    """nats-py's TLS arguments for the console's connections: none for loopback
    ``nats://``; for ``tls://`` the verifying context with the handshake first,
    and with ``CB_CONSOLE_NATS_TLS_NAME`` the name the certificate is checked
    against (and sent as SNI) in place of the URL's host."""
    tls = tls_context(settings)
    if tls is None:
        return {}
    kw: dict[str, Any] = {"tls": tls, "tls_handshake_first": True}
    if settings.nats_tls_name:
        kw["tls_hostname"] = settings.nats_tls_name
    return kw


async def reachable(settings: config.Settings,
                    timeout: float = REACH_TIMEOUT_SEC) -> bool:
    """Readiness: the NATS server answers on its port — for ``tls://`` a
    finished, verified TLS handshake (the server speaks TLS first; against
    CB_CONSOLE_NATS_TLS_NAME where set, else the URL's host), for
    loopback ``nats://`` a TCP connect. No credential is needed or sent."""
    parts = urlsplit(settings.nats_url)
    host, port = parts.hostname, parts.port or 4222
    if not host:
        return False
    ctx = tls_context(settings)
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(
                host, port, ssl=ctx,
                server_hostname=(settings.nats_tls_name or host) if ctx else None),
            timeout)
    except (OSError, asyncio.TimeoutError, ssl.SSLError):
        return False
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), 1.0)
    except (OSError, asyncio.TimeoutError, ssl.SSLError):
        pass
    return True


def login_of(public_key: str) -> str:
    """A login's token in subjects: its whole public key in lower case (56
    characters), as the login service's ``callout.loginOf``."""
    return public_key.lower()


def new_key() -> Any:
    """A login's own key pair, in memory only."""
    return nkeys.from_seed(nkeys.encode_seed(os.urandom(32), nkeys.PREFIX_BYTE_USER))


def _int(value: object) -> bool:
    return type(value) is int          # not a bool, not a float


class OwnRecord(NamedTuple):
    """The login's own record, decoded."""
    name: str
    anchor: str            # its subject form
    exp: int               # the credential's end (Unix seconds)
    answer_until: int | None   # the answer right's end; 0 none; None: the record names none
    iat: int               # the credential's issue (Unix seconds)
    answer_grace: int = 0  # #1547: seconds past an agent's credential its person may answer; 0 none


_RECORD_KEYS = frozenset({"v", "name", "anchor", "iat", "exp"})
_RECORD_OPTIONAL = frozenset({"answer_until", "answer_grace"})
GRACE_MAX_SEC = 7 * 86400      # answer_grace at most 7 days (#1547)


def _names_ok(name: object, anchor: object) -> bool:
    return (isinstance(name, str) and isinstance(anchor, str)
            and 0 < len(name) <= 128 and 0 < len(anchor) <= 128
            and all(c.isprintable() and c not in ". *>" for c in name + anchor))


def _until_ok(doc: dict[str, Any], iat: int, exp: int) -> bool:
    """``answer_until`` (#628): absent (a login service before 0.111.0), 0 (no answer
    right), or an integer after ``iat`` and not after ``exp`` (the right ends with the
    credential at the latest)."""
    if "answer_until" not in doc:
        return True
    until = doc["answer_until"]
    return _int(until) and (until == 0 or iat < until <= exp)


def _times_ok(iat: object, exp: object, at: float) -> bool:
    """``iat`` not ahead (a minute's leeway), ``exp`` still ahead and at most 20 minutes
    after ``iat``, both integers."""
    return (_int(iat) and _int(exp) and iat <= at + RECORD_LEEWAY_SEC  # type: ignore[operator]
            and exp > at and iat < exp <= iat + RECORD_SPAN_MAX_SEC)  # type: ignore[operator]


def _grace_ok(doc: dict[str, Any]) -> bool:
    """``answer_grace`` (#1547): absent (a login service before 0.134.0) or an integer
    from 0 to ``GRACE_MAX_SEC``. Accepted from 0.133.0 and not used yet."""
    if "answer_grace" not in doc:
        return True
    grace = doc["answer_grace"]
    return _int(grace) and 0 <= grace <= GRACE_MAX_SEC


def decode_record(data: bytes, now: float | None = None) -> OwnRecord | None:
    """The login's own record (``callout.PersonRecord``): name, anchor (its
    subject form), ``exp``, the credential's end, and ``answer_until``, the
    end of its answer right (RT-6.43 step 2, #628). Strict: exactly the five
    fields, or those and ``answer_until`` or ``answer_grace``, ``v`` the integer 1,
    ``iat`` not ahead (a minute's leeway), ``exp`` still ahead and at most 20 minutes
    after ``iat``, ``answer_until`` 0 or within ``iat`` and ``exp``, ``answer_grace``
    an integer from 0 to 7 days (#1547), 0 when absent; anything else is None and dropped."""
    if len(data) > RECORD_MAX:
        return None
    try:
        doc = json.loads(data)
    except ValueError:
        return None
    if not isinstance(doc, dict) or set(doc) - _RECORD_OPTIONAL != _RECORD_KEYS:
        return None
    v, name, anchor = doc["v"], doc["name"], doc["anchor"]
    iat, exp, until = doc["iat"], doc["exp"], doc.get("answer_until")
    at = time.time() if now is None else now
    if not (_int(v) and v == 1 and _names_ok(name, anchor) and _times_ok(iat, exp, at)
            and _until_ok(doc, iat, exp) and _grace_ok(doc)):
        return None
    return OwnRecord(name, anchor, exp, until, iat, doc.get("answer_grace", 0))


def _signed_until(proof: str, now: float) -> float:
    """When "sent" ends for an answer (#1547): without a proof never; with a signed approval at its `exp`,
    past which the host takes it for no approval (RT-6.56 step 5a), and at the latest the longest life an
    approval has from `now` (the server's time), which also stands for an `exp` that does not read. Never
    raises: the proof is the page's own bytes."""
    if not proof:
        return float("inf")
    latest = now + signedobj.APPROVAL_LIFE + signedobj.SKEW_SEC
    try:
        env = json.loads(signedobj.unb64u(proof))
        exp = float(json.loads(signedobj.unb64u(env["object"]))["exp"])
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return latest
    return latest if math.isnan(exp) else min(exp, latest)


class View:
    """What one session shows: its own fleet, fed by its own reader (or by
    nobody, without NATS), and one wake per live fleet stream.

    ``count`` is #158's process-wide event counter (telemetry.Telemetry,
    a callable taking the event's name): called where a connect, a renewal
    or a refused record happens, never read out of the view, so no
    session's end drops a series."""

    def __init__(self, presence_subject: str, stats_subject: str = "stats",
                 count: "Callable[[str], None] | None" = None) -> None:
        self.count = count if count is not None else (lambda _name: None)
        self._seen_all: asyncio.Task[None] | None = None   # the paced rest of "Seen all"
        self._seen_all_busy = False   # a "Seen all" request is sending its burst or waiting
        self._closed = False          # the session ended: no paced task starts any more
        self.fleet = Fleet(presence_subject=presence_subject,
                           count=lambda: self.count("fleet_record_refused"))
        self.stats = StatsBook(stats_subject=stats_subject,
                               count=lambda: self.count("stats_line_refused"))
        # the goal records of the homes in view (#326, RT-6.43 step 13)
        self.goal_book = goals.GoalBook()
        # the full ask cards of the asks in the records (#667 part 2, RT-6.43 steps 6 and 14)
        self.card_book = askcards.CardBook()
        self.prompt_book = prompts.PromptBook()
        # the status records of the login service and the bridge (ADR-044, an operator's reader)
        self.services = service_health.ServiceBook(presence_subject)
        self.fleet.card_lookup = self.card_book.card
        self.wakes: set[asyncio.Event] = set()
        self._pages = 0               # the session's open pages, by their fleet streams
        self.reader: PersonReader | None = None
        # a person outside the operators group sends over no reader (the login service's send-only
        # credential subscribes to nothing, RT-6.52 step 10a; a member's reader reads, ADR-035): one key
        # per session to send with, and
        # the anchor the login service's `GET /v1/homes` answered (never a request's, never the login name)
        self.sender: SendOnly | None = None
        self.sender_anchor: str | None = None
        # the homes that login service listed for them as (owned, member): a send for any other home is
        # refused before a connection is made, so a person with no right cannot make the login service
        # refuse the console's address over and over; when the directory was last asked (monotonic)
        self.sender_homes: tuple[frozenset[str], frozenset[str]] | None = None
        self.directory_read_at: float | None = None
        self.directory_down = False       # the login service did not answer its last read: a send is 503, not "no right"
        # the homes of the person's trust right as the login service last listed them (`trust_homes` of its
        # `GET /v1/my-agents`, #1902), the agents' homes among them; None while the session read no list
        self.trust_homes: frozenset[str] | None = None
        # the session's tokens (auth.Keys): the reader's renewals and the calls to
        # the login service as the person (RT-6.50); dropped with the session
        self.keys: Any = None
        # a reader that is to replace this session's, until it reads (RT-6.52 step 10d, #1595)
        self._next: PersonReader | None = None
        self._replaced = owntrust.Replaced()
        self._replacing = False       # set before the first await, so two retries at once start one reader
        self.stats_lines = 0          # STATS deliveries read; the book keeps the valid ones

    def fire(self) -> None:
        for wake in list(self.wakes):
            wake.set()

    def page_opened(self) -> None:
        self._page(1)

    def page_closed(self) -> None:
        self._page(-1)

    def _page(self, more: int) -> None:
        self._pages += more
        if self.reader is not None:
            self.reader.page_open(self._pages > 0)

    def second_reader(self) -> bool:
        """"Try again" is filling the session's books with a reader beside the one in use."""
        return self._next is not None

    def close(self) -> None:
        """The session ended: the reader stops and drops key and tokens."""
        self._closed = True
        if self._seen_all is not None:
            self._seen_all.cancel()
        for reader in (self.reader, self._next):
            if reader is not None:
                reader.stop()
        if self.sender is not None:
            self.sender.wipe()
        if self.keys is not None:
            self.keys.drop()
            self.keys = None

    def anchor(self) -> str | None:
        """The operator's anchor from the login's own record (RT-6.43 step 2), the only
        source of it: never the login name and never a value the browser sends. None until
        that record arrived."""
        if self.reader is None:
            return self.sender_anchor
        if getattr(self.reader, "member", False):
            # a member's anchor: her reader's own record, else the login service's `GET /v1/homes`
            # answer (both the login service's word, never the browser's)
            return self.reader.anchor or self.sender_anchor
        return self.reader.anchor

    def asks(self, *, operator: bool = False) -> list[dict[str, Any]]:
        """The open asks this session's consumers delivered (RT-6.43 step 6): "for me" and
        "may answer" compare the operator's anchor from the login's own record, never the
        login name; n/a until that record came. `operator`: the session's person is in the
        operators group, which a remark needs (`remarks.may_write`)."""
        rows = self.fleet.asks(self.anchor(), operator=operator)
        if self.fleet.synced:
            shown = {row["id"] for row in rows}
            self.fleet.sent_answers = {k: v for k, v in self.fleet.sent_answers.items() if k in shown}
        return rows

    @property
    def sent_answers(self) -> dict[str, Sent]:
        """The answers this login sent to ended agents' asks (#1547), in this server's memory alone."""
        return self.fleet.sent_answers

    def notices(self) -> list[dict[str, Any]]:
        """`/v1/notices`: the login service's theft notices about the operator's own anchor
        (RT-6.34, the ADR-015 addition), by the anchor of the login's own record; none before
        it came."""
        return self.fleet.notices(self.anchor())

    async def confirm_notice(self, key: str, wait: float | None = None) -> str:
        """The owner's "Seen" on one of their notices (RT-6.34), also on one the view is just
        reading anew: `unknown` when key is no
        open notice of the operator's own anchor (another login's included: nothing is
        sent), `unavailable` with no live connection, else the confirmation is published and
        `confirmed` once a confirmed record or a delete of it came on this login's own
        consumer, or `sent` after `wait` seconds (CONFIRM_WAIT_SEC) without it (the login service
        answers nothing)."""
        wait = CONFIRM_WAIT_SEC if wait is None else wait
        anchor = self.anchor()
        if not self.fleet.notice_confirmable(anchor, key):
            return "unknown"
        if self.reader is None or not await self.reader.confirm(key):
            return "unavailable"
        return await self._until_confirmed([key], wait)

    async def confirm_all_notices(self, wait: float | None = None) -> tuple[str, int]:
        """The owner's "Seen all" (RT-6.34): the confirmation of every open notice of the
        operator's own anchor in this session's view, one `confirm` each, oldest first (the
        keys are the view's own, never the request's, taken at the call). The login service
        takes an owner's confirmations at 1 a second, 10 at once, shared by every login and
        "Seen" of that owner, and logs and drops the rest unanswered: so the first
        SEEN_ALL_BURST go out at once, the others one every SEEN_ALL_GAP_SEC in a task of this
        view, and that task sends once more, paced, what is still open after the run (one
        dropped by the shared rate). (`none`, 0) when nothing is open; (`unavailable`, n) when
        the connection fails on the n-th; for up to SEEN_ALL_BURST notices (`confirmed`, n)
        once every record came back or (`sent`, n) after `wait` seconds (CONFIRM_WAIT_SEC); for
        more (`sent`, n) at once. A call while the task runs sends nothing (`sent`)."""
        wait = CONFIRM_WAIT_SEC if wait is None else wait
        anchor = self.anchor()
        keys = self.fleet.confirmable_notice_keys(anchor)
        if not keys:
            return "none", 0
        if self._seen_all_running():
            return "sent", len(keys)
        self._seen_all_busy = True   # taken before the first await: a second tab's call sends nothing
        try:
            return await self._confirm_all(anchor, keys, wait)
        finally:
            self._seen_all_busy = False

    def _seen_all_running(self) -> bool:
        """A "Seen all" request is in its burst or wait, or its paced task still runs."""
        task = self._seen_all
        return self._seen_all_busy or (task is not None and not task.done())

    async def _confirm_all(self, anchor: str | None, keys: list[str], wait: float) -> tuple[str, int]:
        """The burst of "Seen all", then the paced task or the wait (confirm_all_notices)."""
        sent = await self._send_burst(keys[:SEEN_ALL_BURST])
        if sent < min(len(keys), SEEN_ALL_BURST):
            return "unavailable", sent
        if len(keys) > SEEN_ALL_BURST:
            self._paced(anchor, keys, keys[SEEN_ALL_BURST:], CONFIRM_WAIT_SEC)
            return "sent", len(keys)
        state = await self._until_confirmed(keys, wait)
        if state == "sent":
            self._paced(anchor, keys, [], 0.0)
        return state, len(keys)

    async def _send_burst(self, keys: list[str]) -> int:
        """Confirm `keys` at once; how many the connection took before the first it did not."""
        for sent, key in enumerate(keys):
            if self.reader is None or not await self.reader.confirm(key):
                return sent
        return len(keys)

    def _paced(self, anchor: str | None, keys: list[str], rest: list[str], settle: float) -> None:
        if self._closed:   # the session ended during the burst
            return
        self._seen_all = asyncio.get_running_loop().create_task(
            self._confirm_paced(anchor, keys, rest, settle))

    async def _confirm_paced(self, anchor: str | None, keys: list[str], rest: list[str],
                             settle: float) -> None:
        """The rest of "Seen all", then, after `settle` seconds for the records to come back,
        once more what of `keys` is still open: the rate is the owner's, so another login's or a
        "Seen"'s confirmation may have taken a slot and one of ours went unanswered."""
        if not await self._send_paced(anchor, rest):
            return
        if settle:
            await self._until_confirmed(keys, settle)
        await self._send_paced(anchor, [k for k in keys if not self.fleet.notice_confirmed(k)])

    async def _send_paced(self, anchor: str | None, keys: list[str]) -> bool:
        """One confirmation per SEEN_ALL_GAP_SEC, a key already confirmed or expired skipped (it would spend a
        slot of the owner's rate for nothing); False at the first one the connection does not
        take (the next "Seen all" starts again from the open list)."""
        for key in keys:
            await asyncio.sleep(SEEN_ALL_GAP_SEC)
            if self.fleet.notice_confirmed(key) or not self.fleet.notice_confirmable(anchor, key):
                continue
            if self.reader is None or not await self.reader.confirm(key):
                return False
        return True

    async def _until_confirmed(self, keys: list[str], wait: float) -> str:
        """`confirmed` once every one of keys is, `sent` after `wait` seconds."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        wake = asyncio.Event()
        self.wakes.add(wake)
        try:
            while not all(self.fleet.notice_confirmed(k) for k in keys):
                left = deadline - loop.time()
                if left <= 0:
                    return "sent"
                wake.clear()
                try:
                    # a confirmation of a notice not in the view (being rebuilt) wakes nobody
                    await asyncio.wait_for(wake.wait(), min(left, CONFIRM_LOOK_SEC))
                except asyncio.TimeoutError:
                    pass
            return "confirmed"
        finally:
            self.wakes.discard(wake)

    def answer_check(self, req: answers.Request
                     ) -> tuple[str, tuple[str, natsbus.OpenAsk] | None]:
        """Whether this login may answer `req` now (RT-6.43 step 14), from this session's own
        reading: ("ok", (the asking agent, its ask)), or a refusal: `unknown` (no open ask
        over NATS of an agent that names the operator's anchor as owner or trusted),
        `ambiguous` (another agent's record lists the same id), `expired` (24 h, by the
        stream's time), `cut` (the record does not carry the whole wording, and no full card of
        the ask was read, #667), `agent_gone`,
        `agent_release` (its release reads no console answer), `choice` (not one the ask
        offers), `card` (the wording changed since the browser showed it), `proof` (a proof
        for an ask that takes none: not a classed ask, card v3, which only a server on 0.125.0
        or later writes, RT-6.56; an older host would drop the whole answer, so the page sends
        none) or `class_unknown` (no proof on a yes while the ask's card, which alone states
        its class, is not read yet, #1767; a refusal needs none)."""
        target = self.fleet.answer_target(self.anchor(), req.ask)
        if target is None:
            return "unknown", None
        agent, ask = target
        if self.fleet.holders(req.ask) != [agent]:
            return "ambiguous", None   # another record claims the same ask id
        if self.fleet.server_now - ask.asked >= ASK_EXPIRED_SEC:
            return "expired", None
        whole = self.fleet.full_card(agent, ask)
        if ask.cut and whole is None:
            return "cut", None
        if not self.fleet.reachable(agent, ask):
            return "agent_gone", None
        if not answers.release_answers(self.fleet.release_of(agent)):
            return "agent_release", None
        shown = ask if whole is None else whole
        if req.choice not in answers.choices(shown.answers):
            return "choice", None
        want = answers.card_sha256(ask, whole)
        if not hmac.compare_digest(want, req.card):
            return "card", None
        if refused := self._proof_rule(req, agent, ask, whole):
            return refused, None
        return "ok", (agent, shown)   # the wording the person saw: `chosen` is told by its answers

    def _proof_rule(self, req: answers.Request, agent: str, ask: natsbus.OpenAsk,
                    whole: natsbus.OpenAsk | None) -> str:
        """Why `req`'s proof, or its lack, refuses it: `proof`, `class_unknown` or ""."""
        shown = ask if whole is None else whole
        if req.proof:
            # a card v3 comes from a server on 0.125.0 or later only, one that takes a proof
            return "" if shown.cls else "proof"
        if (self.fleet.class_pending(agent, ask, whole)
                and not answers.refusal(shown.answers, req.choice)):
            return "class_unknown"
        return ""

    def answer_right(self, now: float | None = None) -> bool:
        """Whether this login's credential still carries its answer right (RT-6.43 step 2,
        #628): False from its own record's ``answer_until`` on (0: none at all). True with no
        reader or no word on it (no record yet, or one from a login service before
        0.111.0): the publish tells then."""
        r = self.reader
        until = None if r is None else r.answer_until
        return until is None or (time.time() if now is None else now) < until

    def answer_renewing(self, now: float | None = None) -> bool:
        """The answer right ended with a credential the fresh-login window cut short (it
        carried the trust right, #1167), whose renewal at its ``exp`` is still
        to come: from a login service on 0.127.0 or later the renewed one answers again, so
        an answer meanwhile is "try again" (503), not a fresh login. One from an older login
        service carries no answer right, and the next try says so."""
        r = self.reader
        if r is None:
            return False
        # a member's reader whose right ended with its credential (#1341): its renewal reads the
        # right again, so an answer meanwhile is "try again"; one with none (0) is no renewal's
        ended = r._capped() or (bool(getattr(r, "member", False)) and bool(r.answer_until))
        return ended and not self.answer_right(now)

    async def answer_ask(self, req: answers.Request, target: tuple[str, natsbus.OpenAsk],
                         name: str, wait: float | None = None) -> str:
        """Publish the operator's answer to the asking agent's ask `target` (checked by
        answer_check) and wait up to `wait` seconds (answers.CONFIRM_WAIT_SEC) for that
        agent's own record to show it: `confirmed` (answered, its `chosen` the answer this
        choice stands for), `sent` (no sign in time, or none possible: an ask without
        answers of its own, whose record names no `chosen`, so a 👎 would look the same; the
        agent's server decides whether it counts, never the console), `refused` (NATS refused
        the publish: this credential has no answer right in that home, #628) or `unavailable`
        (no live connection or no own record, or a refusal that cannot be told apart:
        nothing counts as sent)."""
        wait = answers.CONFIRM_WAIT_SEC if wait is None else wait
        agent, ask = target
        want = answers.chosen_text(ask.answers, req.choice)

        def shown() -> bool:
            now = self.fleet.open_ask(agent, req.ask)
            return now is not None and now.answered and now.chosen == want

        before = shown()
        mark = self.fleet.record_mark(agent)   # the record the person answered, not one that lands meanwhile
        until = _signed_until(req.proof, self.fleet.server_now)   # read before the answer is out
        if self.reader is None:
            return "unavailable"
        out = await self.reader.answer(req, name)
        if self.fleet.state_of(agent) == "offline":
            # an ended agent's record shows nothing before its host runs again (#1547): `sent` at
            # once, kept for the page; a refusal shows on the button, which stays
            if out == "sent":
                self.fleet.sent_answers[req.ask] = Sent(req.choice, mark, until)
            return out
        if out != "sent":
            return out   # refused (403 login_stale) or unavailable: nothing reached the agent
        if before or not want:
            return "sent"   # shown already, or the record cannot tell this answer apart
        return "confirmed" if await self._until(lambda: shown() or None, wait) else "sent"

    async def _until(self, shown: Callable[[], T | None], wait: float) -> T | None:
        """`shown`'s first word that is not None, asked at every delivery, for up to `wait` s."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        wake = asyncio.Event()
        self.wakes.add(wake)
        try:
            while (got := shown()) is None:
                left = deadline - loop.time()
                if left <= 0:
                    break
                wake.clear()
                try:
                    await asyncio.wait_for(wake.wait(), left)
                except asyncio.TimeoutError:
                    pass
            return got
        finally:
            self.wakes.discard(wake)

    def _prompt_token(self) -> str:
        """The login's anchor as the prompts' subjects name it, "" without one: the own record's
        is already in subject form ("." as "~"), taken as it is, as Fleet.own takes it."""
        anchor = self.anchor()
        return anchor if anchor and anchor != NO_OWNER else ""

    def verdict_check(self, req: verdicts.Request) -> tuple[str, verdicts.Request | None]:
        """``prompt_answer.check`` over this session's own reading (#1380)."""
        return prompt_answer.check(self.fleet, self.prompt_book, self._prompt_token(), req)

    async def answer_prompt(self, req: verdicts.Request, wait: float | None = None
                            ) -> tuple[str, str | None]:
        """Publish the verdict `req` (checked by verdict_check) and wait up to `wait` seconds
        (answers.CONFIRM_WAIT_SEC) for the prompt's messages: (`confirmed`, the outcome) once it
        closed; (`rejected`, None) when a newer message says the host refused the signature;
        (`sent`, None) when neither came; (`refused`, None) when NATS refused the publish and
        (`unavailable`, None) when nothing reached the bus, as `answer_ask`."""
        wait = answers.CONFIRM_WAIT_SEC if wait is None else wait
        said = prompt_answer.watch(self.fleet, self.prompt_book, self._prompt_token(), req)
        if self.reader is None:
            return "unavailable", None
        out = await self.reader.send_answer(req.home, lambda: verdicts.body(req), "the verdict")
        if out != "sent":
            return out, None
        return await self._until(said, wait) or ("sent", None)

    async def trust_send(self, req: trustsend.Request, access: str = "") -> str:
        """Hand a signed object to this login's reader (`PersonReader.trust_send`) or, for a person
        outside the operators group, send it over the send-only connection (`SendOnly.send`, with the
        login's access token): `sent`, `refused` or `unavailable`; `unavailable` without either."""
        if self.reader is not None and not getattr(self.reader, "member", False):
            return await self.reader.trust_send(req)
        # a member's reader publishes her "Seen" alone (ADR-035): her objects go as before
        anchor = self.sender_anchor or ""
        if self.sender is None or not access or not notices.TOKEN_RE.fullmatch(anchor):
            return "unavailable"
        return await self.sender.send(access, req, anchor)

    def own_trust(self) -> dict[str, Any]:
        """`GET /v1/trust/own`: what this session's own reader got of the person's signed settings."""
        return owntrust.answer(self.reader, reading.reads(self.reader), self._replacing)

    async def own_trust_retry(self) -> str:
        """"Try again" on the Manage page: `waiting` waits anew for a heartbeat; where some came and name more records
        than this reader got, only a new login's consumer reads from the start again, and where all came but the login's
        own record, only a new login gets one: `replaced`, or `failed` with the reader kept; `later` once REPLACE_MAX readers were replaced in REPLACE_WINDOW_SEC."""
        old = self.reader
        if old is None or self._replacing or old.own_trust.state_for(old.anchor) != "unreadable":
            return "waiting"                      # nothing failed (yet): what runs goes on
        nobodys = old.own_trust.state() == "complete"
        if not (old.own_trust.gap or nobodys):
            old.own_trust.wait_again()
            return "waiting"
        if not self._replaced.allowed():
            return "later"
        self._replacing = True
        try:
            return "replaced" if await self._replace(old) else "failed"
        finally:
            self._replacing = False

    async def _replace(self, old: PersonReader) -> bool:
        """A second reader of the same person beside `old`, with a key of its own; it takes `old`'s place only once its
        own record came, so the page always has one that reads. Both feed the session's books meanwhile, which order
        what comes by the stream's own time and sequence. One that does not get there is stopped, and its end never
        ends the session. No access token, whether refused or because nothing was reached (`OSError`, `TimeoutError`
        too), is no login tried and uses up none of the limit."""
        try:
            access = await self.keys.access()
        except (AuthError, httpx.HTTPError, OSError, TimeoutError) as exc:   # refused, or not reached: no login was tried
            log.warning("console: no access token to read a person's settings anew (%s)", type(exc).__name__)
            self._replaced.not_used()
            return False
        if self._closed or self.reader is not old:   # the session or its reader ended during the wait
            self._replaced.not_used()
            return False
        new = old.successor(access)
        self._next = new
        new.start()
        try:
            reads = await new.issued(REPLACE_WAIT_SEC)
            if not reads or self._closed or self.reader is not old:
                return False
            await old.sent_out()
            if self._closed or not new.running:      # the session or the new login ended during the wait
                return False
            self.reader, self._next = new, None
            new.take_over(old)
            old.stop()
            self.fire()
            return True
        finally:
            if self._next is new:                    # also cancelled: the old one stays
                self._next = None
                new.stop()

    def agent_stats(self) -> list[dict[str, Any]]:
        """`/v1/agent-stats`: the per-agent rows of this session's STATS lines, only of
        the agents whose attestation names the operator's anchor as owner or trusted
        (ADR-015 point 15, RT-6.43 step 8); none until the login's own record gave the
        anchor. The aggregate reports (`/v1/stats`) stay over every agent."""
        return self.stats.agent_rows(self.fleet.own_or_trusted(self.anchor()))

    def groups(self, by: str, scope: str) -> dict[str, Any]:
        """`/v1/groups` (#283): the agents list's groups and the panel's numbers, counted
        here from this session's fleet. The operator's own and trusted agents come from
        the anchor of the login's own record; without it nothing is "mine" and no number
        of a single agent is summed."""
        anchor = self.anchor()
        return groups.groups(self.fleet.cards(anchor), self.fleet.asks(anchor),
                             self.agent_stats(), by=by, scope=scope,
                             own=self.fleet.own(anchor),
                             own_or_trusted=self.fleet.own_or_trusted(anchor))

    def graph(self, scope: str) -> dict[str, Any]:
        """`/v1/graph` (#353): the graph beside the agents list, over the agents of the
        same scope as `/v1/groups` (groups.scope_agents) and only their people and
        channels; the operator's own node is marked from the login's own record."""
        anchor = self.anchor()
        allowed = groups.scope_agents(scope, self.fleet.own(anchor),
                                      self.fleet.own_or_trusted(anchor))
        return self.fleet.graph(anchor, allowed)

    def prompts(self) -> dict[str, Any]:
        """`/v1/prompts` (RT-6.43, the permission prompts): the prompts of the operator's own
        agents the bridge relayed as DMs to this operator, from this login's own prompts consumer,
        those of the record and of the text messages; an agent whose fresh attestation does not
        name this operator as its owner shows none."""
        token = self._prompt_token()
        own = self.fleet.own(token)      # only agents whose FRESH attestation names this anchor
        return {"prompts": prompts.rows(
            self.prompt_book, token=token, now=self.fleet.server_now,
            owner_of=lambda a: token if a in own else "", # the page signs the row's home: the one the answer goes to, where there is one
            home_of=lambda a: self.fleet.verdict_home(a, token) or self.fleet.home_of(a),
            # to show only; the id stands beside it, and is what is signed
            name_of=lambda a: self.fleet.alias_of(a) or self.fleet.shown_name(a),
            offers=lambda a: prompt_answer.offers(self.fleet, token, a)),
            "state": self.bus()["state"], "reads": reading.reads(self.reader)}

    def goals(self, by: str, scope: str) -> dict[str, Any]:
        """`/v1/goals` (#326, RT-6.43 step 13): the goal records of the homes this login may
        see — the channels its presence consumer delivers (Fleet.channels), the login
        service's rule for the person — over the homes of the agents list's scopes
        (groups.scope_agents): "mine" the homes of the operator's own agents, "trusting"
        those of the agents that name it, "everyone" every home in view."""
        anchor = self.anchor()
        own, trusted = self.fleet.own(anchor), self.fleet.own_or_trusted(anchor)
        scope_homes: dict[str, set[str] | None] = {}
        for s in groups.SCOPES:
            allowed = groups.scope_agents(s, own, trusted)
            scope_homes[s] = (None if allowed is None
                              else {h for a in allowed if (h := self.fleet.home_of(a))})
        owners = {}
        for agent in self.fleet.agents():
            token, owner = self.fleet.owner_of(agent)
            if token != NO_OWNER:
                owners[agent] = (token, owner)
        return goals.answer(self.goal_book, visible=set(self.fleet.channels()),
                            scope_homes=scope_homes, by=by, scope=scope, anchor=anchor,
                            owners=owners, name=self.fleet.shown_name, alias=self.fleet.alias_of,
                            now=self.fleet.server_now, reading=reading.unread_state(self.reader, self.bus()["state"]))

    def bus(self) -> dict[str, Any]:
        """What the browser sees of this session's reading (``/v1/me``)."""
        r = self.reader
        if r is None:
            return {"state": "off", "name": None, "anchor": None, "until": None}
        return {"state": r.state, "name": r.name, "anchor": r.anchor,
                "until": r.credential_exp}


class Conn(Protocol):
    """What the reader uses of a NATS client (a seam for the tests)."""
    @property
    def is_closed(self) -> bool: ...

    async def subscribe(self, subject: str, *args: Any, **kwargs: Any) -> Any: ...
    async def publish(self, subject: str, payload: bytes = b"", *args: Any, **kwargs: Any) -> None: ...
    async def flush(self, *args: Any, **kwargs: Any) -> None: ...
    async def drain(self) -> None: ...
    async def close(self) -> None: ...

    @property
    def pending_data_size(self) -> int: ...


class _Publisher:
    """What a connection with a login's own key needs: the key, its dial, and the reading of what
    NATS refused of a publish (a publish has no ack: the server's -ERR is the only word on it, #628).
    A person's reader (``PersonReader``) and a send-only sender (``SendOnly``) share it."""

    def __init__(self, settings: config.Settings) -> None:
        self.settings = settings
        # the NATS connect option `name`: MEMBER_READ_KIND for a member's reader, else none
        self.connect_name: str | None = None
        self._key: Any = new_key()
        self.public_key: str = self._key.public_key.decode()
        # publishes NATS refused, as (sequence, connection, subject): an answer's own is told by them
        self._denials: deque[tuple[int, int | None, str]] = deque(maxlen=DENIALS_MAX)
        self._optional_said: set[str] = set()
        self._denial_seq = 0
        # one answer at a time: no other answer's refusal is read as this one's
        self._answering = asyncio.Lock()
        self._nc: Conn | None = None     # the connection in use
        self._closing: set[asyncio.Task[None]] = set()

    # --- the seam: one connection with this login's key -------------------------

    async def dial(self, access: str, lost: Callable[[], Awaitable[None]],
                   at: relogin.Login | None = None) -> Conn:
        """A connection with this login's key, or with that of `at`, a login not yet in use."""
        key, public_key = (self._key, self.public_key) if at is None else (at.key, at.public_key)
        nc = NatsClient()
        # nats-py has no argument for the public key with a signature
        # callback; this is the attribute its own seed path sets (as natsbus)
        nc._public_nkey = public_key

        def sign(nonce: str) -> bytes:
            return base64.b64encode(key.sign(nonce.encode()))

        async def error(exc: Exception) -> None:
            self._note_error(str(exc), nc)
            if not self._optional_denied(str(exc), nc):
                log.warning("console: NATS %s", connect_reason(exc))

        kw: dict[str, Any] = {}
        if self.connect_name:
            kw["name"] = self.connect_name
        kw.update(tls_options(self.settings))
        try:
            await asyncio.wait_for(
                nc.connect([self.settings.nats_url], token=access,
                           signature_cb=sign, allow_reconnect=False,
                           connect_timeout=int(CONNECT_TIMEOUT_SEC),
                           error_cb=error, disconnected_cb=lost,
                           closed_cb=lost, **kw),
                CONNECT_TIMEOUT_SEC * 2)
        except BaseException:
            try:
                await asyncio.wait_for(asyncio.shield(nc.close()), 2)
            except Exception:  # noqa: BLE001 - a half-open client goes either way
                pass
            raise
        return nc

    def _optional_denied(self, text: str, conn: object) -> bool:
        """The server's refusal of a subscription to a deliver subject this login holds no consumer
        for (goals, askcards, prompts, trust; #1109): expected where the login service made none (its
        stream is off, or the login has no anchor), so one info line a kind, not a NATS error at
        each login; the reading goes on without that part. True when `text` is such a refusal."""
        m = _OPTIONAL_DENIED.search(text.lower())
        if m is None:
            return False
        self._told_no(m.group(1), conn)
        if m.group(1) not in self._optional_said:
            self._optional_said.add(m.group(1))
            log.info("console: no %s consumer for this login (the login service made none): not shown",
                     m.group(1))
        return True

    def _told_no(self, what: str, conn: object) -> None:
        """NATS refused the subscription to `what`: only a reader has one."""

    def _note_error(self, text: str, conn: object = None) -> None:
        """A publish NATS refused (its -ERR, which nats-py hands to the error callback
        before the flush's PONG, #628): kept with a sequence number, the subject "" when
        the text names none it can be read from; `conn` the connection it came on, since during
        a renewal's overlap a late refusal of the old one must not be read as the new one's."""
        low = text.lower()
        if "permissions violation" not in low or "publish" not in low:
            return
        m = _PUB_DENIED.search(low)
        self._denial_seq += 1
        self._denials.append((self._denial_seq, None if conn is None else id(conn),
                              m.group(1) if m else ""))

    def _refusal(self, mark: int, subject: str, conn: object) -> str:
        """What NATS said of the publishes on `conn` since `mark`: "refused" (this subject),
        "unclear" (a refusal whose subject cannot be read, or more than were kept), or ""."""
        if self._denial_seq - mark > DENIALS_MAX:
            return "unclear"
        seen = [s for n, c, s in self._denials if n > mark and c in (None, id(conn))]
        # nats-py lower-cases the server's -ERR text, so the subject is compared lower-cased
        if subject.lower() in seen:
            return "refused"
        return "unclear" if "" in seen else ""

    async def _publish(self, nc: Conn, subject: str, body: Callable[[], bytes],
                       who: str, what: str) -> str:
        """Publish `what` on `nc` and hear what NATS says of it (there is no ack): ``sent``;
        ``refused`` when NATS refused that subject; ``unavailable`` when the publish or a flush
        failed, data was still pending, or a refusal cannot be told apart. The caller holds
        ``_answering``."""
        mark = self._denial_seq
        try:
            with self._round_trip(nc):
                await nc.publish(subject, body())
                left = await self._flush_out(nc)
        except Exception as exc:  # noqa: BLE001 - the connection went; the caller says so
            log.warning("console: %s: %s was not sent (%s)", who, what, connect_reason(exc))
            return "unavailable"
        said = "unclear" if left else self._refusal(mark, subject, nc)
        if said:
            log.warning("console: %s: NATS refused %s on %s (%s)", who, what, subject, said)
            return "refused" if said == "refused" else "unavailable"
        return "sent"

    @staticmethod
    async def _flush_out(nc: Conn) -> bool:
        """Flush until nats-py's pending buffer is empty (at most ANSWER_FLUSHES times), then
        once more; True when data is still pending. nats-py writes a flush's PING straight
        to the socket, ahead of publishes still pending, so a PONG can come before the
        server read the answer; the last PING goes out after it, and the server's -ERR
        for it comes before that PONG (#628)."""
        for _ in range(ANSWER_FLUSHES):
            await nc.flush(timeout=2)
            if nc.pending_data_size == 0:
                break
        await nc.flush(timeout=2)
        return nc.pending_data_size > 0

    @contextlib.contextmanager
    def _round_trip(self, nc: Conn) -> Iterator[None]:
        """Around the flushes of a send on the connection in use: one that ran out or was cancelled gives `nc` up.
        nats-py keeps its PONG's cancelled future in the queue, and the late PONG then ends the read loop of a
        connection that still looks up."""
        try:
            yield
        except (TimeoutError, asyncio.CancelledError):
            self._give_up(nc)
            raise

    def _give_up(self, nc: Conn) -> None:
        """No send uses `nc` again; one that replaced it meanwhile stays."""
        if self._nc is nc:
            self._nc = None
        self._close_soon(nc)

    def _close_soon(self, nc: Conn) -> None:
        task = asyncio.get_running_loop().create_task(self._close(nc))
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    @staticmethod
    async def _close(nc: Conn) -> None:
        try:
            await asyncio.wait_for(asyncio.shield(nc.close()), 2)
        except BaseException:  # noqa: BLE001 - closing is best effort
            pass


class SendOnly(_Publisher):
    """The console's send for a person outside the operators group (RT-6.52 step 10a, ADR-024
    amendment of 2026-12-13): the login service gives them a credential that publishes exactly their
    own trust subject in the homes of their agents and subscribes to nothing, so this key has no record and no
    inbox (a member's reading is a ``PersonReader`` of its own beside it, ADR-035). One key and at most one
    connection per console session, never another's. The connection is kept for the homes of one signature
    (#1603, ADR-024's amendment): one credential for all of them, closed SEND_IDLE_SEC after the last send,
    never used SEND_CONN_MAX_SEC after its connect, and at once by ``wipe``. A core publish has no ack, so as
    for ``PersonReader.trust_send`` NATS's refusal is told by the -ERR it reports before the flush returns."""

    def __init__(self, settings: config.Settings) -> None:
        super().__init__(settings)
        self._until = 0.0                # monotonic: no publish on `_nc` from then on
        self._reopened = False           # a refusal has already bought `_nc` or its successor a new connect
        self._timer: asyncio.TimerHandle | None = None

    def wipe(self) -> None:
        if self._key is not None:    # first: the erasing never depends on the close
            self._key.wipe()
            self._key = None
        self._drop()

    async def send(self, access: str, req: trustsend.Request, anchor: str) -> str:
        """``sent``; ``refused`` when the bus refused the connect (no right any more: no agent of theirs, a
        stale login, the stream off, the per-person bucket) or the publish; ``unavailable`` when no
        connection came, a publish or flush failed, or a refusal cannot be told apart.

        A kept connection that fails or is refused is replaced once and the envelope goes out again (the
        host takes a record once): refused, because a home may have joined since its connect; that only
        once until the connection closes, so homes without a right do not each take a credential."""
        if self._key is None:
            return "unavailable"
        subject = trustsend.subject(self.settings.trust_subject, req, anchor)
        async with self._answering:
            self._disarm()
            try:
                return await self._send_on(access, subject, req.envelope)
            finally:
                self._arm()

    async def _send_on(self, access: str, subject: str, envelope: bytes) -> str:
        said, nc = "", self._usable()
        if nc is not None:
            said = await self._publish(nc, subject, lambda: envelope, "trust send", "the object")
            final = ("sent", "refused") if self._reopened else ("sent",)
            if said in final:
                return said
        return await self._send_anew(access, subject, envelope, refused=said == "refused")

    async def _send_anew(self, access: str, subject: str, envelope: bytes, *, refused: bool) -> str:
        """Publish on a new connection; `refused`: the kept one refused this publish."""
        self._reopened = refused
        if not refused:
            self._drop()             # a refusing connection stays until a new one stands
        failed = await self._open(access)
        if failed or self._nc is None:
            return failed or "unavailable"
        said = await self._publish(self._nc, subject, lambda: envelope, "trust send", "the object")
        if said == "unavailable":
            self._drop()             # what NATS may still say of it is never read as the next one's
        return said

    def _usable(self) -> Conn | None:
        """The kept connection, unless it is gone or past its age."""
        nc = self._nc
        if nc is None or nc.is_closed:
            return None
        return nc if time.monotonic() < self._until else None

    async def _open(self, access: str) -> str:
        """A new connection in `_nc`, the one before closed; else why not (`refused`, `unavailable`)."""

        async def lost() -> None:
            return None

        until = time.monotonic() + SEND_CONN_MAX_SEC    # from before the connect: the credential is younger
        try:
            nc = await self.dial(access, lost)
        except Exception as exc:  # noqa: BLE001 - told apart below
            log.warning("console: trust send: no connection (%s)", connect_reason(exc))
            return "refused" if "authorization" in str(exc).lower() else "unavailable"
        self._drop()
        self._nc, self._until = nc, until
        if self._key is None:        # wiped while it connected
            self._drop()
            return "unavailable"
        return ""

    def _arm(self) -> None:
        if self._nc is not None:
            left = min(SEND_IDLE_SEC, self._until - time.monotonic())
            self._timer = asyncio.get_running_loop().call_later(max(0.0, left), self._drop)

    def _disarm(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _drop(self) -> None:
        """Close the kept connection now, without waiting for it. Outside the loop nothing can be
        awaited: it stays for the armed timer, which closes it once the loop runs again."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._disarm()
        nc, self._nc = self._nc, None
        if nc is not None:
            self._close_soon(nc)


class PersonReader(_Publisher):
    """One person's login on the bus: its key, its tokens, its
    connection, renewed every ``renew_sec`` until the session ends. An operator's
    reads every agent; a member's (``member``, ADR-035) names MEMBER_READ_KIND at the
    connect and reads what the login service cut to her sphere, with no stats."""

    def __init__(self, settings: config.Settings, tokens: Tokens, renew: Renew,
                 view: View, until: float, on_end: Callable[[], None],
                 renew_sec: float = RENEW_SEC, member: bool = False,
                 early_limits: early.Limits | None = None, person: str = "") -> None:
        super().__init__(settings)
        self.member = member
        self.connect_name = MEMBER_READ_KIND if member else None
        self.view = view
        self.until = until                      # the session's end, wall clock
        self.renew_sec = renew_sec
        self._renew = renew
        self._on_end = on_end
        self._tokens: Tokens | None = tokens
        self._use(relogin.Login(self._key, self.public_key, PERSON, settings.presence_subject,
                                settings.trust_subject))
        self._next: relogin.Login | None = None  # a login being signed in, not yet in use (#1491)
        # the login's reads run one at a time (#796): the login service makes one consumer
        # per login, so a second read's would delete the first's mid-delivery
        self.read_lock = asyncio.Lock()
        # the chat link requests waiting for their answer, by request id
        self._req_answers: dict[str, asyncio.Future[bytes]] = {}
        self.name: str | None = None            # from the login's own record
        self.anchor: str | None = None
        self.credential_exp: int | None = None  # the record's exp (Unix seconds)
        # the record's answer_until (#628): 0 no answer right, None the record names none
        self.answer_until: int | None = None
        self.credential_iat: int | None = None   # the record's iat: a credential shorter than a full life is capped
        self._record = asyncio.Event()
        self._issued = asyncio.Event()          # the current connection's own record came
        # renewals before their time, for a home the credential misses (#1349); the limits are
        # the process's, shared by all sessions
        self.early = early.Trigger(early_limits or early.Limits(),
                                   lambda: view.fleet.answer_homes(self.anchor))
        self.state = "connecting"
        self.connects = 0
        self._ended: asyncio.Future[None] | None = None   # the end of the connection in `_nc`
        self._pace = reading.Pace(BACKOFF_MAX_SEC)
        self._page_open = asyncio.Event()       # cleared when the session's last page closed
        self._page_open.set()                   # until the first one opens: a login is on its way to it
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self._askcards_logged = False
        self._prompts_logged = False
        self._hurry = asyncio.Event()           # a new login is due: no wait for a record
        self._renew_at = 0.0                    # when the connection in use renews (Unix seconds)
        limits = self.early.limits
        # `person`: who logged in, for the cap over their sessions; without one, this session alone
        self.relogin = relogin.Relogin(limits.relogin, limits.persons, person or self.public_key,
                                       self._relogin_due, lambda: self._at.gap)
        self._gap_check: asyncio.TimerHandle | None = None
        self._retiring = False                  # a renewal's two connections are both read
        self._started = time.time()
        self.failing = reading.Failing()
        self._trial = False                     # beside a reader it is to replace: one connect, no second try

    def _relogin_due(self) -> None:
        self._hurry.set()
        self.early.due.set()

    def _use(self, at: relogin.Login) -> None:
        """`at` is the login in use: its key and the subjects named after it."""
        self._at = at
        self._key, self.public_key, self.login = at.key, at.public_key, at.login
        self.deliver_presence, self.deliver_stats = at.deliver_presence, at.deliver_stats
        self.deliver_goals, self.deliver_askcards = at.deliver_goals, at.deliver_askcards
        self.deliver_prompts, self.deliver_notices = at.deliver_prompts, at.deliver_notices
        self.deliver_req, self.deliver_trust = at.deliver_req, at.deliver_trust
        self.own_trust = at.own_trust
        self.record_subject = at.record_subject

    # --- the lifecycle -----------------------------------------------------------

    def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="console-login")

    def successor(self, access: str) -> PersonReader:
        """A reader for the same person and session with a key of its own (`View._replace`). Its end ends no session
        before `take_over`."""
        new = PersonReader(self.settings, Tokens(access, ""), self._renew, self.view, until=self.until,
                           on_end=lambda: None, renew_sec=self.renew_sec, member=self.member,
                           early_limits=self.early.limits, person=self.relogin.person)
        new._trial = True
        return new

    async def issued(self, wait: float) -> bool:
        """Whether this reader's own record came within `wait` seconds; False as soon as its reading ends."""
        assert self._task is not None
        record: asyncio.Future[Any] = asyncio.ensure_future(self._record.wait())
        either: set[asyncio.Future[Any]] = {record, self._task}
        try:
            await asyncio.wait(either, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
        finally:
            record.cancel()
        return self._record.is_set() and self.running

    async def sent_out(self) -> None:
        """Waits, for IN_FLIGHT_SEC at most, until a send under way on this reader has its answer."""
        with contextlib.suppress(asyncio.TimeoutError):
            async with asyncio.timeout(early.IN_FLIGHT_SEC):
                async with self._answering:
                    pass

    def take_over(self, old: PersonReader) -> None:
        self._on_end, self._trial = old._on_end, False

    def stop(self) -> None:
        """Logout or the session's end: close and drop key and tokens."""
        self._stopped = True
        self.early.stop()
        self._wipe()
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def aclose(self) -> None:
        self.stop()
        if self._task is not None:
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def holds_secrets(self) -> bool:
        return self._key is not None or self._tokens is not None

    def page_open(self, is_open: bool) -> None:
        """Whether a page of this session is open: its fleet stream (``View.page_opened``)."""
        if is_open:
            self._page_open.set()
        else:
            self._page_open.clear()

    def _wipe(self) -> None:
        self._tokens = None
        self.relogin.clear()
        if self._gap_check is not None:
            self._gap_check.cancel()
        if self._next is not None:
            self._next.wipe()
        if self._key is not None:
            self._at.wipe()
            self._key = None

    async def _run(self) -> None:
        ended, ends_session = False, False
        try:
            await self._loop()
        except Ended as exc:
            ended = True
            self.state = str(exc)
            ends_session = self.state.startswith("ended")
            log.info("console: login %.10s… reading ends: %s", self.login, exc)
        finally:
            # the wipe first: a cancel during the close cannot skip it
            self.early.stop()
            self._wipe()
            if not ended:
                self.state = "ended"
            nc, self._nc = self._nc, None
            try:
                if nc is not None and not nc.is_closed:
                    await asyncio.wait_for(asyncio.shield(nc.close()), 2)
            except BaseException:  # noqa: BLE001 - closing is best effort
                pass
            finally:
                if ends_session and not self._stopped:
                    self._on_end()

    async def _loop(self) -> None:
        assert self._tokens is not None
        access: str | None = self._tokens.access   # the login's own, fresh
        backoff = 1.0
        refused = False                            # the last connect, by NATS
        held: tuple[asyncio.Future[None], float, int] | None = None   # ``_hold``'s, of the connection in use
        while True:
            if refused:
                await self._for_a_page()
            if time.time() >= self.until:
                raise Ended("ended: the console session ran out")
            for_new_key = self.relogin.due         # this connect is wanted for the new login
            if access is None:
                # every connect after the first takes a fresh access token
                access = await self._fresh(backoff)
                if access is None:
                    backoff = min(backoff * 2, BACKOFF_MAX_SEC)
                    continue
            anew = self._take_new_login()
            if self._no_connect_due(for_new_key, anew, held):
                access = None
                self.early.due.clear()             # set for the new login, which does not come
                self._hurry.clear()
                await self._stay(held, False)
                continue
            closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

            async def lost(closed: "asyncio.Future[None]" = closed) -> None:
                if not closed.done():
                    closed.set_result(None)

            issued = self._issued.is_set()
            self._issued.clear()
            self._hurry.clear()
            self._next = self._new_login() if anew else None
            dial = self.early.dialing()
            dialed = time.time()
            refused = False
            try:
                nc = await self._connect(access, lost)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                access = None
                if self._next is not None:
                    self._keep_login(exc)
                    await self._stay(held, issued)
                else:
                    refused = self._connect_failed(exc)
                    log.warning("console: login %.10s… cannot connect (%s); retrying in %.0f s",
                                self.login, connect_reason(exc), backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, BACKOFF_MAX_SEC)
                continue
            access = None
            if self._next is not None:
                if not await self._change_login(nc, closed):
                    await self._stay(held, issued)
                    continue
            elif not await self._renew_connection(nc, closed):
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_MAX_SEC)
                continue
            backoff = 1.0
            self.failing.passed()
            self.connects += 1
            self.view.count("bus_connect")
            self.state = "reading" if self._record.is_set() else "waiting: for the login's own record"
            held = closed, dialed, dial
            await self._hold(*held)

    def _no_connect_due(self, for_new_key: bool, anew: bool,
                        held: "tuple[asyncio.Future[None], float, int] | None") -> bool:
        """A connect wanted for a new login that does not come after all, while the connection in use stands
        and neither its renewal's time has come nor is an early one owed."""
        if not for_new_key or anew or held is None or held[0].done():
            return False
        return time.time() < self._renew_at and not self.early.owed()

    async def _stay(self, held: "tuple[asyncio.Future[None], float, int] | None", issued: bool) -> None:
        """No new login came: stay on the connection in use, with no other connect. One that is gone is
        taken again at once. ``_hold`` may tell ``early.ready`` of the same connection again, without effect."""
        if held is None or held[0].done():
            return
        if issued:
            self._issued.set()                     # its record came; the failed connect cleared that
        if self.early.owed():                      # asked for, and the failed connect was to bring it
            self.early.due.set()
        await self._hold(*held)

    async def _connect(self, access: str, lost: Callable[[], Awaitable[None]]) -> Conn:
        """One connect: with the key in use, or with the new login's."""
        if self._next is None:
            return await self.dial(access, lost)
        return await self.dial(access, lost, self._next)

    def _connect_failed(self, exc: Exception) -> bool:
        """Note a failed connect in the state; whether NATS refused it."""
        self.failing.failed()
        if self._trial:   # a refusal costs the console's address with the login service: never repeated
            raise Ended("refused: no second login beside the first") from None
        if "authorization" not in str(exc).lower():
            self.state = "waiting: the bus is unreachable"
            return False
        # NATS says the same for a refusal (no operator, no anchor, too many
        # logins) and for a login service that is down or slow: retried until
        # _retry_until, then the reading ends and its secrets go
        if time.time() >= self._retry_until():
            raise Ended(REFUSED) from None
        self.state = "waiting: the bus refused the connect; retrying"
        return True

    async def _for_a_page(self) -> None:
        """A first login the bus refused is tried again only while a page of the session is open: with the
        last one closed no try leaves until one opens again, and at ``_retry_until`` the reading ends as after
        a refusal, so key and tokens stay no longer. A login that has read before goes on without a page."""
        if self.credential_exp is not None or self._page_open.is_set():
            return
        end = self._retry_until()
        try:
            await asyncio.wait_for(self._page_open.wait(), max(0.0, min(end, self.until) - time.time()))
        except asyncio.TimeoutError:
            if end < self.until:                   # else the session itself ran out, which _loop says
                raise Ended(REFUSED) from None

    async def _renew_connection(self, nc: Conn, closed: "asyncio.Future[None]") -> bool:
        """Read the login in use on `nc` and retire the connection before; False when the
        subscribe failed (`nc` is closed, the one before stays)."""
        old, self._nc, self._ended = self._nc, nc, closed
        self._retiring = True
        try:
            # overlap: the new subscriptions stand before the old
            # connection closes; repeats are dropped by the login's dedupes
            await self._subscribe(nc)
        except asyncio.CancelledError:
            await early.close(old)
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("console: login %.10s…: subscribe failed (%s)",
                        self.login, connect_reason(exc))
            self.failing.failed()
            self._nc = old
            self._retiring = False
            await nc.close()
            return False
        await early.retire(old, self._answering)
        self._retiring = False
        self._look_for_gap(self._at)   # only now: the old connection has handed on all it had
        return True

    # --- a new login after missing deliveries (#1491) -----------------------------

    def _take_new_login(self) -> bool:
        """Whether this connect is the new login's. None while a second reader fills the page: the new login
        would forget what that one was delivered; it stays due."""
        return not self.view.second_reader() and self.relogin.take()

    def _new_login(self) -> relogin.Login:
        key = new_key()
        at = relogin.Login(key, key.public_key.decode(), PERSON, self.settings.presence_subject,
                           self.settings.trust_subject)
        at.held = []
        return at

    def _keep_login(self, exc: Exception) -> None:
        """The new login did not come: its key goes, the one in use stays; tried again later."""
        log.warning("console: login %.10s…: no new login (%s); the one in use goes on",
                    self.login, connect_reason(exc))
        if "authorization" in str(exc).lower():
            self.relogin.refused()
        if self._next is not None:
            self._next.wipe()
            self._next = None
        self.relogin.want()

    async def _change_login(self, nc: Conn, closed: "asyncio.Future[None]") -> bool:
        """Subscribe as the new login on `nc`, then use both; False when the subscribe failed."""
        at = self._next
        assert at is not None
        try:
            await self._subscribe(nc, at)
            # a read under way ends first: the consumer it reads is named after the login in use
            async with self.read_lock:
                if self.view.second_reader():
                    raise RuntimeError("a second reader is filling the page")
                old, self._nc, self._ended = self._nc, nc, closed
                before = self._at
                self._switch(at)
        except asyncio.CancelledError:
            await early.close(nc)
            raise
        except Exception as exc:  # noqa: BLE001
            await early.close(nc)
            self._keep_login(exc)
            return False
        try:
            await early.retire(old, self._answering)
        finally:
            before.wipe()
        return True

    def _switch(self, at: relogin.Login) -> None:
        """Use `at`: forget what its consumers deliver again, then read what they have sent."""
        self._use(at)
        self._next = None
        self.relogin.clear()
        if self._gap_check is not None:       # it was armed for the login before
            self._gap_check.cancel()
            self._gap_check = None
        self.view.fleet.forget()
        self._record.clear()
        held, at.held = at.held or [], None
        for read, msg in held:
            try:
                read(msg)
            except Exception:  # noqa: BLE001 - as in a callback: one delivery never ends the reading
                log.exception("console: login %.10s…: a delivery could not be read", self.login)
        self.view.fire()

    def _delivered(self, at: relogin.Login, read: Callable[[Any], None], msg: Any) -> None:
        if at.held is not None:        # not yet in use
            at.held.append((read, msg))
        elif at is self._at:           # else: of a replaced login
            read(msg)
            if at.gap:
                self._look_again(at)

    def _look_again(self, at: relogin.Login) -> None:
        """A gap on a running connection: what fills it may be on its way."""
        if self._gap_check is None and not self.relogin.wanted:
            self._gap_check = asyncio.get_running_loop().call_later(
                relogin.GAP_SETTLE_SEC, self._look_for_gap, at)

    def _look_for_gap(self, at: relogin.Login) -> None:
        if self._gap_check is not None:
            self._gap_check.cancel()
            self._gap_check = None
        # while two connections are read, the renewal looks once the old one is retired
        if at is self._at and not self._retiring and not self._trial and self._tokens is not None and at.gap:
            if not self.relogin.wanted:
                log.warning("console: login %.10s…: deliveries are missing; signing in again",
                            self.login)
            self.relogin.want()

    async def _hold(self, closed: "asyncio.Future[None]", dialed: float, dial: int) -> None:
        """Hold one connection until its renewal, early or in its time, or its end. When it renews comes from
        this connection's own record (``_renew_after``), awaited up to RECORD_WAIT_SEC;
        without it, every ``renew_sec``."""
        wait = max(0.0, min(self.renew_sec, self.until - dialed))
        if not self._issued.is_set():
            issued: asyncio.Future[Any] = asyncio.ensure_future(self._issued.wait())
            # a new login that is due does not wait for the record
            hurry: asyncio.Future[Any] = asyncio.ensure_future(self._hurry.wait())
            either: set[asyncio.Future[Any]] = {issued, closed, hurry}
            try:
                await asyncio.wait(either, timeout=min(RECORD_WAIT_SEC, wait),
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                issued.cancel()
                hurry.cancel()
            if self.credential_exp is None and self.member and not closed.done() \
                    and not self._hurry.is_set() and wait >= RECORD_WAIT_SEC:
                # a login service before 0.125.0 issues a member the send-only credential: no
                # record, and every subscribe refused. The reading ends here, before a renewal
                # every minute would spend her send bucket (ADR-035, the console's part)
                raise Ended("refused: the login service issued no member's reader"
                            " (one before 0.125.0?); the Manage page works as before")
            # not said when a due new login ended the wait: the time has not passed
            if not self._record.is_set() and not closed.done() and not self._hurry.is_set():
                self.state = ("waiting: no record from the login service"
                              f" after {RECORD_WAIT_SEC:.0f} s")
        if self._issued.is_set():
            wait = min(wait, self._renew_after(dialed))
            self.early.ready(dial)
        self._renew_at = dialed + wait
        # from the connect, as _renew_after counts: a capped credential renews at its exp
        rest = max(0.0, wait - (time.time() - dialed))
        if await self.early.hold(closed, rest):
            self.state = "waiting: reconnecting"
            log.info("console: login %.10s…: connection ended; again", self.login)
            await asyncio.sleep(self._pace.wait())

    def _give_up(self, nc: Conn) -> None:
        """The connection in use given up is a lost one: ``_hold`` ends and ``_loop`` connects again, at a
        ``reading.Pace``. Not left to nats-py's callback: its close may hang on a line that takes nothing."""
        if self._nc is nc:
            self._end_hold()
        super()._give_up(nc)

    def _end_hold(self) -> None:
        if self._ended is not None and not self._ended.done():
            self._pace.given_up()
            self._ended.set_result(None)

    def _capped(self) -> bool:
        """The last record's credential ends with its answer right and was cut short of a
        full life (CREDENTIAL_SEC after its ``iat``): capped at the end of the login's window
        (#628; since 0.127.0 only a credential with the trust right is, #1167, while an
        answer right alone ends with an uncut credential, which renews as usual). A record
        whose ``iat`` is not known counts as capped when the right ends with it."""
        exp, until, iat = self.credential_exp, self.answer_until, self.credential_iat
        cut = iat is None or exp is None or exp - iat < CREDENTIAL_SEC
        return exp is not None and bool(until) and exp <= (until or 0) and cut

    def _retry_until(self) -> float:
        """Until when a connect NATS refuses is retried: the current credential's ``exp``,
        which an ordinary renewal comes RENEW_BEFORE_SEC ahead of; a capped credential
        renews at its ``exp`` (#628), so it gets that margin after it, as a login service
        restarted at that moment, or a credential issued in the window's last second and
        expired on arrival, must not end the reading; with no record, CREDENTIAL_SEC after
        the reader's start, a member's as an operator's (#1818)."""
        exp = self.credential_exp
        if exp is None:
            return self._started + CREDENTIAL_SEC
        return exp + RENEW_BEFORE_SEC if self._capped() else float(exp)

    def _renew_after(self, dialed: float) -> float:
        """Seconds after the connect at `dialed` until this credential's renewal, by its
        own record: RENEW_BEFORE_SEC before its ``exp``, never sooner than RENEW_MIN_SEC.
        A credential whose answer right ends with it (capped at the end of the login's
        window, #628) is renewed at its end, not before: a renewal inside the window
        gets the same end again, and every minute until then would be a loop; the one at
        its end gets a credential without the right, for the usual 15 minutes."""
        exp = self.credential_exp
        if exp is None:
            return self.renew_sec
        end = exp if self._capped() else exp - RENEW_BEFORE_SEC
        return max(RENEW_MIN_SEC, end - dialed)

    async def _fresh(self, backoff: float) -> str | None:
        """A fresh access token, or None after a passing failure (waited
        out). The realm's refusal and a missing group end the session."""
        assert self._tokens is not None
        try:
            self._tokens = await self._renew(self._tokens.refresh)
            self.view.count("credential_renewal")
            return self._tokens.access
        except asyncio.CancelledError:
            raise
        except Refused as exc:
            raise Ended(f"ended: the renewal was refused ({exc})") from None
        except Exception as exc:  # noqa: BLE001 - the realm or the network, passing
            self.view.count("credential_renewal_failure")
            self.state = "waiting: the renewal is failing"
            self.failing.failed()
            log.warning("console: login %.10s…: renewal failed (%s); retrying in %.0f s",
                        self.login, type(exc).__name__, backoff)
            await asyncio.sleep(backoff)
            return None

    def _told_no(self, what: str, conn: object) -> None:
        if what == "trust":
            for at in (self._next, self._at):    # each counts it only for its own connection
                if at is not None:
                    at.own_trust.deny(id(conn))

    async def _subscribe(self, nc: Conn, at: relogin.Login | None = None) -> None:
        view, settings = self.view, self.settings
        at = at or self._at
        login = at.login
        conn = id(nc)    # tells the two connections of a renewal's overlap apart (Dedupe)
        at.join(conn)    # before the first subscription: what it gets follows what was read

        def bound(read: Callable[[Any], None]) -> Callable[[Any], Awaitable[None]]:
            async def cb(msg: Any) -> None:
                self._delivered(at, read, msg)
            return cb

        def presence(msg: Any) -> None:
            # the consumers' names are the login service's: the first seen
            # on this login's own deliver subject is pinned
            consumer = at.presence.take(msg.reply, conn)
            if not consumer:
                return
            if msg.subject == at.record_subject:
                record = decode_record(msg.data)
                if record is None:
                    log.warning("console: login %.10s…: an unreadable own record", login)
                else:
                    self.name, self.anchor, self.credential_exp, self.answer_until, self.credential_iat, \
                        view.fleet.answer_grace = record
                    self.early.issued(record.iat, record.exp)
                    self._record.set()
                    self._issued.set()
                    if self.state.startswith("waiting: no record") or \
                            self.state.startswith("waiting: for the login"):
                        self.state = "reading"
                    view.fire()
            if view.fleet.on_delivery(msg.subject, msg.data, msg.reply,
                                      settings.presence_stream, consumer, at.presence.anew):
                view.fire()
            view.services.on_delivery(msg.subject, msg.data, msg.reply,
                                      settings.presence_stream, consumer)
            self.early.delivered(view.fleet.delivered_home(msg.subject, self.anchor))

        def stats(msg: Any) -> None:
            consumer = at.stats.take(msg.reply, conn)
            if consumer:
                view.stats_lines += 1
                # decoded strictly; a line outside the rules is dropped (steps 7 and 8)
                view.stats.on_delivery(msg.subject, msg.data, msg.reply,
                                       settings.stats_stream, consumer)

        def goal_records(msg: Any) -> None:
            consumer = at.goals.take(msg.reply, conn)
            # decoded strictly; a record outside the bridge's bounds is dropped (#326)
            if consumer:
                view.goal_book.on_delivery(msg.subject, msg.data, msg.reply, consumer)

        def ask_cards(msg: Any) -> None:
            consumer = at.askcards.take(msg.reply, conn)
            # decoded strictly; a card outside the rules is dropped (#667)
            if consumer and view.card_book.on_delivery(msg.subject, msg.data, msg.reply,
                                                       consumer):
                view.fire()

        def prompt_records(msg: Any) -> None:
            consumer = at.prompts.take(msg.reply, conn)
            # decoded strictly; a record outside the bridge's bounds is dropped whole
            if consumer and view.prompt_book.on_delivery(msg.subject, msg.data, msg.reply,
                                                         consumer):
                view.fire()

        def notice(msg: Any) -> None:
            # the theft notices of the own anchor (RT-6.34), from the notices bucket
            consumer = at.notices.take(msg.reply, conn)
            if consumer and view.fleet.on_notice(msg.subject, msg.data, msg.headers,
                                                 msg.reply, consumer, at.notices.anew):
                view.fire()

        async def req_answer(msg: Any) -> None:
            # an answer to one of the console's requests (#796): the subject's last token
            # is the request id, and the answer is the waiter's alone
            rid = msg.subject.rsplit(".", 1)[-1]
            waiter = self._req_answers.get(rid)
            if waiter is not None and not waiter.done():
                waiter.set_result(msg.data)

        def trust_record(msg: Any) -> None:
            # raw: the page judges it; a heartbeat has no reply and is read too
            at.own_trust.take(msg.subject, msg.data, msg.headers, msg.reply, conn)

        await nc.subscribe(at.deliver_presence, cb=bound(presence))
        if not self.member:
            # a member's reader has no stats consumer and its subscribe right denies the subject
            await nc.subscribe(at.deliver_stats, cb=bound(stats))
        await nc.subscribe(at.deliver_goals, cb=bound(goal_records))
        try:
            await nc.subscribe(at.deliver_askcards, cb=bound(ask_cards))
        except Exception as exc:   # a login service before the ask cards: the records alone
            if not self._askcards_logged:
                self._askcards_logged = True
                log.warning("console: no ask cards subscription (%s): the records' wording", exc)
        try:
            await nc.subscribe(at.deliver_prompts, cb=bound(prompt_records))
        except Exception as exc:   # a login service before the prompt records: none are shown
            if not self._prompts_logged:
                self._prompts_logged = True
                log.warning("console: no prompts subscription (%s): no permission prompts shown", exc)
        try:
            await nc.subscribe(at.deliver_req, cb=req_answer)
        except Exception as exc:   # a login service before the requests: none are answered
            log.warning("console: no request answers subscription (%s)", exc)
        await nc.subscribe(at.deliver_notices, cb=bound(notice))
        # silent with a login service before 0.134.0, refused by one that could not make the consumer
        await nc.subscribe(at.deliver_trust, cb=bound(trust_record))
        await nc.flush()

    async def confirm(self, key: str) -> bool:
        """Publish the owner's "Seen" on notice key (RT-6.34): ``{"v":1,"key":…}`` on
        ``notice.confirm.<anchor>.<login>``, the anchor from the login's own record, never
        from the browser; False with no live connection or no record yet. Under ``_answering``, so a
        renewal waits for it; the login named is the one of the connection it goes out on."""
        async with self._answering:
            nc = self._nc
            subject = notices.confirm_subject(self.anchor or "", self.login)
            if (nc is None or nc.is_closed or subject is None
                    or not notices.KEY_RE.fullmatch(key)):
                return False
            try:
                with self._round_trip(nc):
                    await nc.publish(subject, json.dumps({"v": 1, "key": key}).encode())
                    await nc.flush(timeout=2)
            except Exception as exc:  # noqa: BLE001 - the connection went; the caller says so
                log.warning("console: login %.10s…: the confirmation was not sent (%s)",
                            self.login, connect_reason(exc))
                return False
            return True

    async def trust_send(self, req: trustsend.Request) -> str:
        """Publish a signed object on the trust carrier (RT-6.52 step 6) under the person's own
        credential: ``<trust>.<home>.<anchor>``, the anchor from the login's own record, never from the browser. Answers as
        ``answer`` does: ``sent``; ``refused`` when NATS refused the publish (no right in that
        home, or the 10 minutes after the login are over); ``unavailable`` with no live
        connection or no record, a failed publish or flush, or a refusal that cannot be told
        apart. There is no ack: whether the host takes the object is its own word."""
        anchor = self.anchor or ""
        if anchor == NO_OWNER or not notices.TOKEN_RE.fullmatch(anchor):
            return "unavailable"
        subject = trustsend.subject(self.settings.trust_subject, req, anchor)
        return await self._send(subject, lambda: req.envelope, "the trust object")

    async def _send(self, subject: str, body: Callable[[], bytes], what: str) -> str:
        """``_publish`` on the connection in use, one send at a time per login."""
        async with self._answering:
            nc = self._nc   # read here: a renewal may have replaced it while this one waited
            if nc is None or nc.is_closed:
                return "unavailable"
            return await self._publish(nc, subject, body, f"login {self.login[:10]}…", what)

    async def send_wish(self, home: str, agent: str, subject: str, body: Callable[[], bytes]) -> str:
        """Publish a role wish (RT-6.70), with ``answer``'s outcomes; a refused one goes out once more
        when a fresh credential stands (``early.Trigger.renew_for_wish``)."""
        since = self.early.standing
        out = await self._send(subject, body, "the wish")
        if out == "refused" and await self.early.renew_for_wish(home, agent, since):
            out = await self._send(subject, body, "the wish")
        return out

    async def answer(self, req: answers.Request, name: str) -> str:
        """Publish the operator's answer (RT-6.43 step 14, RT-6.11 step 8) on
        ``<bus>.ans.<home>.<anchor>``, the anchor from the login's own record, never from the
        browser, the home the ask's own; the body checked with the MCP server's decoder.
        ``sent``; ``refused`` when NATS refused that publish (the credential has no answer
        right there: a stale login, #628, or a trust newer than the credential), told by the
        refusal NATS reports before the flush returns; ``unavailable`` with no live
        connection or no record yet, when the publish or flush fails, when the answer is
        still pending after the flushes, or when a refusal came that cannot be told apart.
        One answer at a time per login. Only ``sent`` may have reached an agent.

        A refused answer goes out once more when an early renewal brings a newer credential
        (#1349, ``early.Trigger.renew_for``): only then, since NATS delivered nothing of a publish it
        refused; after any other outcome the first may have arrived."""
        return await self.send_answer(req.home, lambda: answers.body(req, name), "the answer")

    async def send_answer(self, home: str, body: Callable[[], bytes], what: str) -> str:
        """Publish an answer or a verdict (#1380) on ``<bus>.ans.<home>.<anchor>``, with
        ``answer``'s outcomes."""
        anchor = self.anchor or ""
        if anchor == NO_OWNER or not notices.TOKEN_RE.fullmatch(anchor):
            return "unavailable"
        subject = f"{self.settings.bus_subject}.ans.{home}.{anchor}"
        since = self.early.standing
        out = await self._send(subject, body, what)
        if out == "refused" and await self.early.renew_for(home, since):
            out = await self._send(subject, body, what)
        return out

    # --- the console's reads of a home's posts (#796) -----------------------------

    async def run_read(self, deliver: str, collect: Any, wait: float) -> None:
        """One read's deliveries (ADR-015's amendment of 2026-12-11, point 2): subscribe
        the read's deliver subject on the connection in use, hand each delivery to
        ``collect.take`` until the read is done — the count, a bound or ``wait`` seconds —
        then leave the subject again: a read never outlives its page. The consumer is the
        login service's, which it deletes after ten seconds whatever this does; a renewal
        that replaced the connection meanwhile ends the read at ``wait`` with what came.
        A delivery the collector refuses is its own word; an error here says the read
        could not run (no connection, a subscribe refused)."""
        nc = self._nc
        if nc is None or nc.is_closed:
            raise NoConnection(self.login)
        done = asyncio.Event()
        sub = await self._read_sub(nc, deliver, collect, done)
        try:
            await self._read_wait(nc, collect, done, wait)
        finally:
            try:
                await sub.unsubscribe()
            except Exception:  # noqa: BLE001 - the connection may already be gone
                pass

    async def _read_sub(self, nc: Conn, deliver: str, collect: Any,
                        done: asyncio.Event) -> Any:
        """The read's subscription: each delivery goes to the collector, and the read's
        end wakes the wait. No subscription — or a connection gone with it — is
        ``NoConnection``: the read cannot run."""
        async def delivery(msg: Any) -> None:
            try:
                collect.take(msg.subject, msg.data, msg.reply)
            except Exception:  # noqa: BLE001 - a bad delivery never fails the read
                log.warning("console: login %.10s…: a read's delivery was not taken", self.login)
                return
            if collect.done:
                done.set()

        try:
            return await nc.subscribe(deliver, cb=delivery)
        except Exception:  # noqa: BLE001 - no subscription: the read cannot run
            raise NoConnection(self.login) from None

    async def _read_wait(self, nc: Conn, collect: Any, done: asyncio.Event,
                         wait: float) -> None:
        """The read's wait: the subscription made, its first flush says the connection
        answers — gone is ``NoConnection`` — and the read ends with the collector's own
        word or when ``wait`` seconds pass, whichever comes first."""
        try:
            await nc.flush()
        except Exception:  # noqa: BLE001 - the connection is gone: the read cannot run
            raise NoConnection(self.login) from None
        if not collect.done:
            try:
                await asyncio.wait_for(done.wait(), wait)
            except asyncio.TimeoutError:
                pass

    def _link_ready(self, anchor: str, post_ids: list[str]) -> Conn | None:
        """The connection to ask the bridge on, or None when no link is asked: no ids
        or too many, an anchor that is not the person's own, no connection in use."""
        if not post_ids or len(post_ids) > 16:
            return None
        if anchor == NO_OWNER or not notices.TOKEN_RE.fullmatch(anchor):
            return None
        nc = self._nc
        if nc is None or nc.is_closed:
            return None
        return nc

    async def chat_links(self, post_ids: list[str], wait: float = 5.0) -> dict[str, str] | None:
        """The chat's https links of the posts named (#796): one request to the bridge on
        ``<req>.chatlinks.<anchor>.<login>`` — the asker is the person's login under the
        anchor the login's own record states, which the credential's right fixes, and the
        bridge checks against the home's owner and members — with the answer on
        ``deliver.person.<login>.req.<request id>``, which the login's wildcard
        subscription takes. The reply is set before the publish, so an answer that
        outruns the flush is kept; the publish is not checked (a bridge without the site
        answers nothing): a request without an answer in ``wait`` seconds is None, and
        the page shows no link. The payload and the answer are read strictly."""
        anchor = self.anchor or ""
        nc = self._link_ready(anchor, post_ids)
        if nc is None:
            return None
        rid = secrets.token_hex(8)
        reply = f"deliver.{PERSON}.{self.login}.req.{rid}"
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[bytes] = loop.create_future()
        self._req_answers[rid] = waiter
        try:
            # the bridge's scaffold wants the request's envelope (requests.go, `Request`),
            # not the payload alone, and its answer carries the links in `result`
            await nc.publish(f"{self.settings.req_subject}.chatlinks.{anchor}.{self.login}",
                             threads.chat_link_body(rid, post_ids), reply=reply)
            await nc.flush()
            body = await asyncio.wait_for(asyncio.shield(waiter), wait)
        except Exception:  # noqa: BLE001 - no answer in time is no link
            return None
        finally:
            self._req_answers.pop(rid, None)
        links = threads.chat_link_links(rid, body)
        if links is None:
            log.warning("console: login %.10s…: a chat link answer was dropped", self.login)
        return links
