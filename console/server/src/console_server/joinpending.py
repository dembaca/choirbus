"""``POST /join/v1/pending``: a host tells its console that a login waits (ADR-040 point 3,
RT-6.51 step 12), and the owner sees it on the Asks page (``GET /v1/join-pending``).

Public, without a login, as ``/settings/v1`` is. An entry holds *no link and no code*: the
link the owner follows is the console's own (``CB_LOGIN_ISSUER`` + ``/device``), the code
they type always comes from their own terminal. A stranger who posts in someone's name gets
at most a row with a wrong host name and cannot make the person sign in his device. So
everything here is bounded, in memory, seen by the owner alone, and acts on nothing:

- one route, ``POST``, JSON of at most ``REQUEST_MAX`` bytes, every key exact, no duplicate;
- at most ``PER_OWNER`` open entries per owner, ``PER_NET`` per source network (a /24, for
  IPv6 a /64), ``POSTS_PER_MIN`` posts a minute per source network, bad ones counted too;
- an entry ends when its host ends it, ``TTL_SEC`` after its last renewal, or at the
  console's restart; the entry id is 128 random bits and only renews or ends it;
- the answer never says whether an owner exists, and ending an unknown id answers as ending
  a known one.

Pure here (the store and the decoder); the app wires the two routes.
"""
from __future__ import annotations

import ipaddress
import json
import re
import secrets
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

PATH = "/join/v1/pending"
LIST_PATH = "/v1/join-pending"
VERSION = 1
REQUEST_MAX = 1024
RENEW_SEC = 120
TTL_SEC = 600
PER_OWNER = 3
PER_NET = 10
POSTS_PER_MIN = 30
NETS_MAX = 4096                 # source networks whose post times are kept
POSTS_PER_MIN_ALL = 300         # posts a minute from all networks together (the served settings' global bound)
OPEN_MAX = 1000                 # open entries in all; past it a create is a 429
HARNESSES = ("claude-code", "opencode", "pi", "codex", "cursor", "vibe", "other")
TEXT_MAX = 64                   # the longest host or project text (_TEXT)
_OWNER = re.compile(r"[a-z0-9][a-z0-9._@-]{0,63}")      # a username as Keycloak keeps it: lowercase
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_ID = re.compile(r"[0-9a-f]{32}")
_TEXT = re.compile(r".{1,64}")       # 1 to TEXT_MAX characters; _matching also wants them printable
_CREATE = frozenset({"v", "owner", "home", "host", "project", "harness"})
_RENEW = frozenset({"v", "id"})
_END = frozenset({"v", "id", "end"})


class BadRequest(ValueError):
    """The body is no request; ``field`` names the key (or ``body``), never the value."""

    def __init__(self, field: str) -> None:
        super().__init__(field)
        self.field = field


@dataclass(frozen=True)
class Create:
    owner: str
    home: str
    host: str
    project: str
    harness: str


@dataclass(frozen=True)
class Renew:
    id: str


@dataclass(frozen=True)
class End:
    id: str


Request = Create | Renew | End


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _matching(doc: dict[str, Any], key: str, rule: re.Pattern[str]) -> str:
    value = doc[key]
    if not isinstance(value, str) or not rule.fullmatch(value):
        raise BadRequest(key)
    if not value.isprintable():
        # no control, bidi or zero-width character, no lone surrogate: a host name that only
        # looks like the person's own is what the page's note asks them to compare
        raise BadRequest(key)
    return value


def _create(doc: dict[str, Any]) -> Create:
    harness = doc["harness"]
    if harness not in HARNESSES:
        raise BadRequest("harness")
    return Create(owner=_matching(doc, "owner", _OWNER), home=_matching(doc, "home", _HOME),
                  host=_matching(doc, "host", _TEXT), project=_matching(doc, "project", _TEXT), harness=harness)


def _object(raw: bytes) -> dict[str, Any]:
    """The body as one JSON object without a duplicate key; ``BadRequest("body")`` otherwise."""
    if len(raw) > REQUEST_MAX:
        raise BadRequest("body")
    try:
        doc = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates)
    except (UnicodeDecodeError, ValueError):
        raise BadRequest("body") from None
    if not isinstance(doc, dict) or frozenset(doc) not in (_CREATE, _RENEW, _END):
        raise BadRequest("body")
    return doc


def _renew(doc: dict[str, Any]) -> Request:
    entry_id = _matching(doc, "id", _ID)
    if "end" not in doc:
        return Renew(entry_id)
    if doc["end"] is not True:
        raise BadRequest("end")
    return End(entry_id)


def decode(raw: bytes) -> Request:
    """Strict: a JSON object whose keys are exactly one of the three forms (create, renew,
    end), ``v`` 1; ``BadRequest`` names the first key that is wrong."""
    doc = _object(raw)
    if type(doc["v"]) is not int or doc["v"] != VERSION:
        raise BadRequest("v")
    return _create(doc) if "owner" in doc else _renew(doc)


class Limit(Exception):
    """A bound is reached; ``wait`` is the seconds until it could pass (Retry-After)."""

    def __init__(self, wait: float) -> None:
        super().__init__("limit")
        self.wait = wait


def net_of(source: str) -> str:
    """The source network an entry counts under: the /24 of an IPv4 address, the /64 of an
    IPv6 one; ``unknown`` when the address is none."""
    try:
        ip = ipaddress.ip_address(source)
    except ValueError:
        return "unknown"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    bits = 24 if ip.version == 4 else 64
    return str(ipaddress.ip_network((ip, bits), strict=False))


@dataclass
class Entry:
    id: str
    key: str                    # the page's row key: random, apart from the id, which renews and ends
    owner: str
    what: Create
    source: str
    net: str
    born: float
    seen: float

    def shown(self) -> dict[str, Any]:
        """What the owner's page gets: no id (it renews and ends the entry), times in ms."""
        return {"key": self.key, "home": self.what.home, "host": self.what.host,
                "project": self.what.project, "harness": self.what.harness,
                "source": self.source, "at": int(self.born * 1000)}


@dataclass
class Entries:
    """The open entries, in memory only. ``now`` is a seam for tests."""

    now: Callable[[], float] = time.time
    open: dict[str, Entry] = field(default_factory=dict)
    posts: dict[str, deque[float]] = field(default_factory=dict)
    all_posts: deque[float] = field(default_factory=deque)

    def _expire(self) -> None:
        cutoff = self.now() - TTL_SEC
        for key in [k for k, e in self.open.items() if e.seen <= cutoff]:
            del self.open[key]

    @staticmethod
    def _recent(times: deque[float], now: float) -> deque[float]:
        while times and now - times[0] >= 60.0:
            times.popleft()
        return times

    def _make_room(self, now: float) -> None:
        """Past NETS_MAX the networks quiet for a minute go; the global bound keeps the rest
        far below it, so a rotation of networks never resets a counter that still counts."""
        for key in [k for k, t in self.posts.items() if not self._recent(t, now)]:
            del self.posts[key]

    def admit(self, net: str) -> float:
        """Count one post of ``net``; 0 when it may pass, else the seconds to wait. All
        networks together are bound too (POSTS_PER_MIN_ALL), apart from the served settings'."""
        now = self.now()
        if net not in self.posts and len(self.posts) >= NETS_MAX:
            self._make_room(now)
        every = self._recent(self.all_posts, now)
        seen = self._recent(self.posts.setdefault(net, deque()), now)
        for times, cap in ((every, POSTS_PER_MIN_ALL), (seen, POSTS_PER_MIN)):
            if len(times) >= cap:
                return max(1.0, 60.0 - (now - times[0]))
        every.append(now)
        seen.append(now)
        return 0.0

    def _wait(self, held: list[Entry]) -> float:
        """The seconds until the oldest of ``held`` runs out unless it is renewed."""
        return max(1.0, min(e.seen for e in held) + TTL_SEC - self.now())

    def create(self, what: Create, source: str) -> Entry:
        """A new entry; ``Limit`` at PER_OWNER open entries of the owner or PER_NET of the network."""
        self._expire()
        net = net_of(source)
        if len(self.open) >= OPEN_MAX:
            raise Limit(self._wait(list(self.open.values())))
        for held, cap in (([e for e in self.open.values() if e.owner == what.owner], PER_OWNER),
                          ([e for e in self.open.values() if e.net == net], PER_NET)):
            if len(held) >= cap:
                raise Limit(self._wait(held))
        now = self.now()
        entry = Entry(secrets.token_hex(16), secrets.token_hex(8), what.owner, what, source, net, now, now)
        self.open[entry.id] = entry
        return entry

    def renew(self, entry_id: str) -> bool:
        """False when the entry is gone (ended or run out)."""
        self._expire()
        entry = self.open.get(entry_id)
        if entry is None:
            return False
        entry.seen = self.now()
        return True

    def end(self, entry_id: str) -> None:
        self.open.pop(entry_id, None)

    def of(self, owner: str) -> list[dict[str, Any]]:
        """The owner's open entries, oldest first. Nobody else's."""
        self._expire()
        mine = sorted((e for e in self.open.values() if e.owner == owner), key=lambda e: e.born)
        return [e.shown() for e in mine]


@dataclass(frozen=True)
class Reply:
    status: int
    doc: dict[str, Any]
    retry_after: float = 0.0


def _create_reply(entries: Entries, what: Create, source: str) -> Reply:
    try:
        entry = entries.create(what, source)
    except Limit as limit:
        return Reply(429, {"error": "limit"}, limit.wait)
    return Reply(200, {"id": entry.id, "renew_sec": RENEW_SEC, "ttl_sec": TTL_SEC})


def _apply(entries: Entries, req: Request, source: str) -> Reply:
    if isinstance(req, Create):
        return _create_reply(entries, req, source)
    if isinstance(req, End):
        entries.end(req.id)
        return Reply(200, {})
    return Reply(200, {"ttl_sec": TTL_SEC}) if entries.renew(req.id) else Reply(410, {"error": "gone"})


def answer(entries: Entries, raw: bytes, source: str) -> Reply:
    """The route's whole answer for one post: the rate bound first (a bad body counts),
    then the decoder, then the store. 400 names the key, 429 the wait, 410 an entry that is gone."""
    wait = entries.admit(net_of(source))
    if wait:
        return Reply(429, {"error": "limit"}, wait)
    try:
        req = decode(raw)
    except BadRequest as exc:
        return Reply(400, {"error": "bad_request", "field": exc.field})
    return _apply(entries, req, source)


def agent_logins(issuer: str, client_id: str) -> dict[str, str] | None:
    """Where a person ends all their agents' logins (#1378): the Applications page of their Keycloak
    account and the agents' client id there, from the console's own served settings, never from
    an entry; None unless both are served."""
    if not issuer or not client_id:
        return None
    return {"page": issuer + "/account/applications", "client_id": client_id}
