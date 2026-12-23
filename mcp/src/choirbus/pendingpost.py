"""The waiting device login announced to the console (ADR-040 point 3.2, RT-6.51 step 12).

While a device approval waits, the host posts a *join pending* to the console of its join URL:
owner, home, host, project and harness, **never a link and never a code** (the console builds its
own "Sign in" link, and the code always comes from the person's terminal). It renews the entry at
the console's `renew_sec` and ends it when the approval is settled. Only after the served
settings were checked (the login starts behind that gate, RT-6.48 step 11). The console's route:
one path, `POST`, a JSON body of exact keys, at most 1 KiB (console_server.joinpending):

- create `{"v":1,"owner","home","host","project","harness"}` -> 200 `{"id","renew_sec","ttl_sec"}`
- renew `{"v":1,"id"}` -> 200, or 410 when the entry is gone (made again, once)
- end `{"v":1,"id","end":true}` -> 200

A console without the route answers 404: this process asks no more. A 429 at the creation waits
its `Retry-After` (at most 10 minutes) and tries once more. A renewal answered 410 makes the entry
again (without that wait); a renewal that fails or gets another answer is logged, and the next one
comes at its time. A creation refused otherwise ends the announcement for this approval. The end
is sent in the background: the login never waits for any of it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from . import release

log = logging.getLogger(__name__)

PATH = "/join/v1/pending"
TIMEOUT_SEC = 5.0
ANSWER_MAX = 4096
RENEW_DEFAULT_SEC = 120
RENEW_MIN_SEC = 30
RETRY_MAX_SEC = 600
HARNESSES = ("claude-code", "opencode", "pi", "codex", "cursor", "vibe", "other")
# As the console takes them (console_server.joinpending): else it answers 400.
_OWNER = re.compile(r"[a-z0-9][a-z0-9._@-]{0,63}")
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")

# The announcements still ending after their approval was settled: held until done, the login
# never waits for them.
_ending: set[asyncio.Task[None]] = set()

# A console that answered 404: no route there, nothing more asked in this process.
_no_route: set[str] = set()

Post = Callable[[str, dict[str, Any]], Awaitable[tuple[int, dict[str, Any], float]]]


def clean(value: str) -> str:
    """A host or project name as the console takes it: printable, at most 64 characters."""
    cleaned = "".join(ch for ch in value if ch.isprintable()).strip()[:64]
    return cleaned or "?"


@dataclass(frozen=True)
class Waiting:
    """What the console's entry names: whose login waits, for which home, from where."""

    owner: str
    home: str
    project: str = ""
    harness: str = "other"
    host: str = ""


def body(who: Waiting) -> dict[str, Any] | None:
    """The create body, or None when the owner or the home would be refused (no announcement)."""
    owner, home = who.owner.strip().lower(), who.home.strip().lstrip("~").lower()
    if not _OWNER.fullmatch(owner) or not _HOME.fullmatch(home):
        return None
    return {"v": 1, "owner": owner, "home": home, "host": clean(who.host or socket.gethostname().split(".")[0]),
            "project": clean(who.project), "harness": who.harness if who.harness in HARNESSES else "other"}


def _post_sync(url: str, payload: dict[str, Any], environ: Mapping[str, str]) -> tuple[int, dict[str, Any], float]:
    proxy, verify = release.network(url, environ)
    with httpx.Client(timeout=TIMEOUT_SEC, follow_redirects=False, trust_env=False, proxy=proxy,
                      verify=verify) as http:
        resp = http.post(url, json=payload, headers={"Accept": "application/json"})
        raw = resp.content[:ANSWER_MAX]
    try:
        answer = json.loads(raw) if raw else {}
    except ValueError:
        answer = {}
    try:
        retry = float(resp.headers.get("retry-after", "0"))
    except ValueError:
        retry = 0.0
    return resp.status_code, answer if isinstance(answer, dict) else {}, retry


def poster(environ: Mapping[str, str]) -> Post:
    async def post(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any], float]:
        return await asyncio.to_thread(_post_sync, url, payload, environ)
    return post


class Announcer:
    """One waiting approval's entry at the console: `run` creates and renews it until cancelled,
    then ends it, best effort."""

    def __init__(self, console: str, create: dict[str, Any], post: Post,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        # Called once the console accepted the row (#1310); set before `run`.
        self.accepted: Callable[[], Awaitable[None]] | None = None
        self._console = console.rstrip("/")
        self._url = self._console + PATH
        self._create = create
        self._post = post
        self._sleep = sleep
        self._id = ""
        # The create request under way: an approval settled meanwhile still ends its entry.
        self._creating: asyncio.Future[tuple[int, dict[str, Any], float]] | None = None

    async def run(self) -> None:
        try:
            await self._announce()
        except asyncio.CancelledError:
            await self._end()
            raise
        except Exception as exc:  # noqa: BLE001 - the login never waits for the console's row
            log.info("join pending: not announced (%s)", type(exc).__name__)

    async def _announce(self) -> None:
        renew = await self._open()
        if renew and self.accepted is not None:
            await self.accepted()
        while renew:
            await self._sleep(renew)
            try:
                status, _, _ = await self._post(self._url, {"v": 1, "id": self._id})
            except Exception as exc:  # noqa: BLE001 - one failed renewal ends nothing; the next may pass
                log.info("join pending: the renewal failed (%s)", type(exc).__name__)
                continue
            if status == 410:  # gone (expired, or ended by the console): made again, once
                renew = await self._open(again=True)
            elif status != 200:
                log.info("join pending: the renewal got HTTP %s", status)

    async def _open(self, again: bool = False) -> float:
        """Create the entry; the renewal interval, 0 when there is none to renew. An entry the
        console answered 410 for is gone: its id is dropped first, so an end while the new create
        runs goes to the new entry (`_late_id`), never to the old one."""
        self._id = ""
        if self._console in _no_route:
            return 0
        status, answer = await self._create_once(wait=not again)
        if status == 404:
            _no_route.add(self._console)
            log.info("join pending: the console has no %s; not asked again", PATH)
            return 0
        entry = _entry_id(status, answer)
        if not entry:
            log.info("join pending: not created (HTTP %s)", status)
            return 0
        self._id = entry
        renew = answer.get("renew_sec")
        return float(max(RENEW_MIN_SEC, renew if isinstance(renew, int) else RENEW_DEFAULT_SEC))

    async def _create_once(self, wait: bool) -> tuple[int, dict[str, Any]]:
        """The create request; with `wait`, a 429 waits its Retry-After and asks once more."""
        status, answer, retry = await self._send_create()
        if status == 429 and wait:
            await self._sleep(min(max(retry, 1.0), RETRY_MAX_SEC))
            status, answer, _ = await self._send_create()
        return status, answer

    async def _send_create(self) -> tuple[int, dict[str, Any], float]:
        """One create request, shielded: a cancel (the approval settled) leaves it running, so
        `_end` can still learn its id."""
        self._creating = asyncio.ensure_future(self._post(self._url, self._create))
        return await asyncio.shield(self._creating)

    async def _late_id(self) -> str:
        """The id of a create that was still under way when the approval was settled, '' when it
        made none or does not answer in time."""
        if self._creating is None:
            return ""
        try:
            status, answer, _ = await asyncio.wait_for(asyncio.shield(self._creating), TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - no id, no end: the console lets it expire
            log.info("join pending: the create did not answer (%s)", type(exc).__name__)
            return ""
        return _entry_id(status, answer)

    async def _end(self) -> None:
        if not self._id:
            self._id = await self._late_id()
        if not self._id:
            return
        try:
            await asyncio.wait_for(self._post(self._url, {"v": 1, "id": self._id, "end": True}), TIMEOUT_SEC)
        except Exception as exc:  # noqa: BLE001 - the console lets it expire on its own
            log.info("join pending: not ended (%s)", type(exc).__name__)


def _entry_id(status: int, answer: dict[str, Any]) -> str:
    """The new entry's id from a create answer, '' when it is none."""
    entry = answer.get("id") if status == 200 else None
    return entry if isinstance(entry, str) and re.fullmatch(r"[0-9a-f]{32}", entry) else ""


def stop() -> None:
    """The server stops: the ends still being sent are given up (the console lets them expire)."""
    for task in list(_ending):
        task.cancel()


def create_body(environ: Mapping[str, str]) -> tuple[str, dict[str, Any]] | None:
    """(the console, the create body) for this session, or None: no usable join URL, no home,
    no owner (the URL's `?owner=`, else the responsible human)."""
    from . import config, hostjoin, natsbus, owners, stats
    url = hostjoin.state().url
    if url is None or not url.console.startswith("https://"):
        return None
    homes = [h.strip().lstrip("~") for h in config.env(hostjoin.HOME, environ=environ).split(",") if h.strip()]
    home = homes[0] if homes else url.home
    created = body(Waiting(url.owner or owners.responsible_human(), home, natsbus.project_word(), stats.harness()))
    return (url.console, created) if created else None


class Announced:
    """A login notifier (login.Notifier) that shows the approval as `inner` does and, while it
    waits, announces it to the console (RT-6.51 step 12)."""

    def __init__(self, inner: Any, environ: Mapping[str, str], post: Post | None = None) -> None:
        self._inner = inner
        self._environ = environ
        self._post = post or poster(environ)
        self._task: asyncio.Task[None] | None = None
        self._accepted: Callable[[], Awaitable[None]] | None = None

    def on_listed(self, accepted: Callable[[], Awaitable[None]]) -> None:
        """Called once the console accepts the next approval's row (#1310)."""
        self._accepted = accepted

    async def start(self) -> None:
        await self._inner.start()

    async def waiting(self, grant: Any) -> None:
        await self._inner.waiting(grant)
        if self._task is None or self._task.done():
            try:
                made = create_body(self._environ)
            except Exception as exc:  # noqa: BLE001 - the login never fails for the console's row
                log.info("join pending: no body (%s)", type(exc).__name__)
                made = None
            if made:
                announcer = Announcer(made[0], made[1], self._post)
                announcer.accepted = self._accepted
                self._task = asyncio.create_task(announcer.run())

    async def _stop(self) -> None:
        """Cancel the announcement: its end is sent in the background, the login goes on at once."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            _ending.add(task)
            task.add_done_callback(_ending.discard)

    async def settled(self, outcome: str) -> None:
        await self._stop()
        await self._inner.settled(outcome)

    async def refused(self) -> None:
        await self._inner.refused()
