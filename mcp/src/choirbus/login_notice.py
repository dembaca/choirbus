"""What the login tells the responsible human (RT-6.34, ADR-014 point 9, #154).

The approval reaches the human two ways, never a channel. Only the agent's own
human (the responsible human) can approve its login; anyone else's approval is
refused and revoked (`login.Login._accept`), so the texts tell the human to
approve only a login they just started themselves.

Every text gives the plain verification link and the code together: the human
opens the link, logs in and types the code shown at their own machine (the
owner's go of 2026-12-04). Never the complete link, which carries the code and
makes Keycloak skip its code page: the typed code is what stops a link someone
else sends (RISK-29).

* At this machine (`Shown`): the MCP server opens the plain verification link in the
  desktop's browser (only an https link on the issuer's scheme, host and port,
  without a shell, never a console browser that would take its stdio) and
  writes the address and the code to its stderr, which the harness keeps in
  its MCP log. Never the device code.
Since 0.118.0 that is the only way: no session has a bot, so there is no direct message and
no ask in the home (ADR-032, B2b-3). `settle_without_bot` still closes the login asks that a
session of 0.117.x with a bot left open under the same state key.

A theft notice of the login service (a copied session or host key) is told as one line in the
terminal of the agent that tells it (`theft_pending`, handed to the harness by the hook API).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TextIO
from urllib.parse import urlsplit

from . import asks
from .login import span_text

if TYPE_CHECKING:
    from .login import DeviceGrant

log = logging.getLogger(__name__)

STDERR_TEXT = (
    "choirbus: login approval for this agent: {opened}open {link}, log in as yourself and "
    "type the code {code} shown here. Only the agent's own human can approve its login; anyone else's approval is refused and revoked. So approve only a login you "
    "just started yourself: one started elsewhere would run in your name. Valid for {span}."
)
OPENED = "a browser was opened for it; otherwise "
STDERR_REFUSED = ("choirbus: login refused: the person who approved is not the responsible "
                  "human; the login was dropped.")
BROWSER_TIMEOUT_SEC = 10.0


def open_browser(url: str) -> bool:
    """Open `url` in the desktop's browser: an argument vector, no shell. False
    where there is no desktop browser; never a console one (lynx, w3m), which
    would take this stdio server's terminal. Never inside a corral sandbox (#1260, the owner's
    decision of 2026-12-21): its strict Mach lookup refuses `open` the services it needs, and no
    service is opened for it; the terminal line says to open the link."""
    from .keystore import under_corral

    if under_corral():
        return False
    if sys.platform == "win32":
        try:
            os.startfile(url)  # an https link the caller checked
        except OSError:
            return False
        return True
    if sys.platform == "darwin":
        argv = ["/usr/bin/open", url]
    else:
        exe = shutil.which("xdg-open")
        if not exe or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return False
        argv = [exe, url]
    try:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=BROWSER_TIMEOUT_SEC, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


class _Notifier(Protocol):
    async def start(self) -> None: ...

    async def waiting(self, grant: DeviceGrant) -> bool | None: ...

    async def settled(self, outcome: str) -> None: ...

    async def refused(self) -> None: ...


class Shown:
    """The approval at this machine: a browser, and the address and the code on
    stderr. Never the device code, which no DeviceGrant carries."""

    def __init__(self, issuer: str, *, opener: Callable[[str], bool] = open_browser,
                 err: TextIO | None = None) -> None:
        self._issuer = issuer
        self._opener = opener
        self._err = err

    def _browsable(self, link: str) -> bool:
        from .login import same_site
        try:
            parts = urlsplit(link)
        except ValueError:
            return False
        return (parts.scheme == "https" and not parts.username and not parts.password
                and same_site(self._issuer, link))

    def _say(self, text: str) -> None:
        print(text, file=self._err if self._err is not None else sys.stderr, flush=True)

    async def start(self) -> None:
        return None

    async def waiting(self, grant: DeviceGrant) -> bool:
        """The browser and stderr; whether a browser opened (#1260: the terminal line says
        so when none did, as under corral, whose sandbox refuses `open` on macOS)."""
        from .login import NotifyError
        link = grant.verification_uri  # the plain link: the person types the code there
        opened = False
        if self._browsable(link):
            try:
                opened = bool(await asyncio.to_thread(self._opener, link))
            except Exception as exc:  # noqa: BLE001 - no browser: the address on stderr
                log.info("login: no browser opened (%s)", type(exc).__name__)
        try:
            self._say(STDERR_TEXT.format(opened=OPENED if opened else "", link=link,
                                         code=grant.user_code, span=span_text(grant.expires_in)))
        except (OSError, ValueError):
            if not opened:
                raise NotifyError("neither a browser nor stderr showed the approval") from None
        return opened

    async def settled(self, outcome: str) -> None:
        return None

    async def refused(self) -> None:
        try:
            self._say(STDERR_REFUSED)
        except (OSError, ValueError):
            pass


ASK_TITLE = "A login approval waits in your direct messages"
NOTICE_SESSION = (
    "Login of your agent {agent}: its Keycloak session was used from two networks in turn, so the "
    "bus refuses it now. If that was not you, end the session in Keycloak (account page, Sessions, "
    "log out), then start a new login."
)
NOTICE_HOST_KEY = (
    "Login of your agent {agent}: its host key was used from two networks in turn, so a copy may be "
    "in use. The key is not refused (that would lock you out): rotate the host key: type "
    "`/choirbus:join rotate` in a session of the same console on that machine, in the same corral "
    "sandbox (or outside corral, as it ran); then restart that console's agents there "
    "and end the Keycloak session (account page, Sessions): a copy of the token could otherwise "
    "keep refreshing. Rotate every other console's key on that machine as well: the store keeps the "
    "old shared key for hosts before 0.131.0 and for a console that has no key of its own yet."
)


def settle_without_bot(key: str) -> int:
    """A session without a bot (identity.settle, RT-6.34): the login asks
    an earlier session with a bot left open under this session's key (copied with the kept
    state at the latch, RT-6.2 step 9) are resolved in the bus record only: no reaction and no
    Mattermost call, since this session has no token. Only asks
    titled ASK_TITLE; returns how many. Their Mattermost posts keep no done mark."""
    if not key:
        return 0
    heads = asks.titles(key)
    done = sum(1 for pid in asks.open_asks(key)
               if heads.get(pid) == ASK_TITLE and asks.resolve(key, pid))
    if done:
        log.info("login: %d open login ask(s) of an earlier session with a bot resolved in the "
                 "bus record (no bot now: no mark in Mattermost)", done)
    return done


def notice_text(agent: str, kind: str) -> str:
    """The theft notice to the responsible human (RT-6.34): what was used and what only they can do."""
    return (NOTICE_HOST_KEY if kind == "host_key" else NOTICE_SESSION).format(agent=agent)


# --- the theft notice as a terminal line (RT-6.34) ------------------------------------------
#
# The teller of a copied login key (NatsPort._on_notice) queues one line per record here, with a
# bot and without one; the hook API hands it to the harness (GET /v1/login, the turn-end
# answers), whose hook or plugin puts it in the human's terminal. A session start shows every
# record while it lives; a turn end shows each once per process (`theft_shown`). The line names
# the agent and what only the human can do, never the session id, the network, the key or a link.

THEFT_PREFIX = "Bus warning: "
THEFT_MAX = 16  # pending records kept, the newest
THEFT_KIND = "theft"  # session_file.STATE_KINDS: theft-<key>.env, beside the told mark (notice-)
_THEFT_KEY_RE = re.compile(r"[0-9a-f]{16}")


@dataclass(frozen=True)
class Theft:
    """One pending theft line: its opaque key (theft_key), the agent the record named, what was
    copied (`session` or `host_key`) and the record's lifetime in server time."""

    key: str
    agent: str
    kind: str
    iat: float
    exp: float

    def line(self) -> str:
        return THEFT_PREFIX + notice_text(self.agent or "the agent", self.kind)


_theft: dict[str, Theft] = {}
_theft_shown: set[str] = set()  # shown at a turn end of this process


def theft_key(kind: str, sid: str, iat: float) -> str:
    """The record's key (`kind:sid:iat`, hashed): what the harness hands back as shown, so no
    session id or host key reaches a hook."""
    return hashlib.sha256(f"{kind}:{sid}:{int(iat)}".encode()).hexdigest()[:16]


def _theft_file(state: str) -> Path:
    from .session_file import state_dir, state_key

    return state_dir() / f"{THEFT_KIND}-{state_key(state)}.env"


def _theft_live(now: float | None = None) -> list[Theft]:
    now = time.time() if now is None else now
    for key in [k for k, t in _theft.items() if t.exp <= now]:
        del _theft[key]
        _theft_shown.discard(key)
    return sorted(_theft.values(), key=lambda t: t.iat)


def _theft_save(state: str) -> None:
    from .session_file import key_ok, write_private

    if not key_ok(state):  # no key (no bot, no name yet): kept in memory only
        return
    text = "".join(f"{t.key}={t.kind} {t.agent or '-'} {int(t.iat)} {int(t.exp)}\n" for t in _theft_live())
    try:
        write_private(_theft_file(state), text)
    except OSError as exc:  # a restart shows it again only after the consumer's replay
        log.warning("login notice: the pending warning was not written: %s", type(exc).__name__)


# The longest life a kept record may claim: the login service's 24 h (NoticeLifetime) plus slack.
THEFT_LIFE_MAX_SEC = 24 * 3600 + 600


def theft_pending(agent: str, kind: str, key: str, iat: float, exp: float, *, state: str = "") -> bool:
    """Queue the terminal line of a copied login key (RT-6.34); False when that record is queued
    already or is expired. `state` is the session's state key (identity.self_key): the pending
    records are kept in `theft-<key>.env` until they expire, so a restarted server shows them."""
    if exp <= time.time() or key in _theft or not _THEFT_KEY_RE.fullmatch(key):
        return False
    if not 0 < exp - iat <= THEFT_LIFE_MAX_SEC:  # a record lives 24 h, as theft_load checks too
        return False
    _theft[key] = Theft(key=key, agent=agent, kind="host_key" if kind == "host_key" else "session",
                        iat=float(iat), exp=float(exp))
    while len(_theft) > THEFT_MAX:
        oldest = min(_theft.values(), key=lambda t: t.iat).key
        del _theft[oldest]
        _theft_shown.discard(oldest)
    _theft_save(state)
    return True




def theft_load(state: str) -> int:
    """The pending records a server before a restart kept under `state`; the live ones are
    queued again (shown at the next session start or turn end). The number queued."""
    from .natsbus import agent_ok
    from .session_file import key_ok

    if not key_ok(state):
        return 0
    try:
        text = _theft_file(state).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    added = 0
    for row in text.splitlines():
        key, _, rest = row.partition("=")
        parts = rest.split(" ")
        if len(parts) != 4 or parts[0] not in ("session", "host_key"):
            continue
        try:
            iat, exp = float(parts[2]), float(parts[3])
        except ValueError:
            continue
        if not 0 < exp - iat <= THEFT_LIFE_MAX_SEC:
            # The login service's record lives 24 h (theft.go NoticeLifetime): a row that claims
            # longer was not written from such a record, so a planted file cannot hold a false
            # alarm for ever (review of #362).
            continue
        agent = "" if parts[1] == "-" else parts[1]
        if agent and not agent_ok(agent):
            continue
        added += theft_pending(agent, parts[0], key, iat, exp)
    return added


def theft_now(*, start: bool = False) -> list[Theft]:
    """The lines to show now: at a session start every live record, at a turn end those not
    shown at a turn end of this process yet."""
    return [t for t in _theft_live() if start or t.key not in _theft_shown]


def theft_line(*, start: bool = False) -> str:
    """The lines to show now as one text, '' for none (shown already, or expired)."""
    return "\n".join(t.line() for t in theft_now(start=start))


def theft_shown(key: str) -> bool:
    """The harness put the record's line into its terminal: no second one at a turn end of this
    process. False for a key that names no pending record."""
    if key not in _theft:
        return False
    _theft_shown.add(key)
    return True


def theft_reset() -> None:
    """Forget every pending line (tests)."""
    _theft.clear()
    _theft_shown.clear()
