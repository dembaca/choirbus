"""What the sessions of one store tell each other about a device approval, beside the lock and the
`wait_` mark (#1310, RT-6.34 step 10): who holds it (`who_`), how many expired unanswered
(`tries_`), whether this process's host key was rotated since it loaded it, and the texts for it.

Every value read here is only text from a file of the store: cleaned, capped and checked before it
is shown. None holds a link, a code or a session id.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from . import keystore

log = logging.getLogger(__name__)

# After this many expired approvals in a row on one store none starts by itself; only the person's
# /choirbus:join asks for one. A login that works resets it; time does not.
EXPIRED_MAX = 3
HELD_TEXT = ("Another session on this machine is logging in and may be waiting for your approval: "
             "check its window. This agent retries by itself.")
CAPPED_TEXT = (f"{EXPIRED_MAX} or more login approvals on this machine expired unanswered: no new "
               "approval starts by itself. /choirbus:join requests one.")
IDLE_TEXT = "no NATS login is under way; the next reconnect starts one, or /choirbus:join again"


@dataclass(frozen=True)
class Who:
    """The session whose approval waits. `listed`: the console accepted its "join pending" row."""

    until: float
    project: str
    harness: str
    listed: bool = False


def capped_cooling(seconds: int) -> str:
    return f"{CAPPED_TEXT[:-1]} in {seconds} s."


def waiting_text(who: Who | None) -> str:
    """The line about another session's approval; without a readable `who_` the general one."""
    if who is None:
        return HELD_TEXT
    where = ", ".join(part for part in (who.project, who.harness) if part)
    listed = ' Listed in the console under "Waiting to join".' if who.listed else ""
    return (f"Login approval waiting in another session ({where}) until "
            f"{time.strftime('%H:%M', time.localtime(who.until))}.{listed} Approve it with the code "
            "that session shows; this agent then logs in by itself.")


def here(until: float) -> Who:
    """This process as the holder of an approval that ends at `until`."""
    from . import natsbus, stats

    try:
        project = natsbus.project_word()
    except OSError:
        project = ""
    return Who(until, project, stats.harness())


def save_who(store: keystore.KeyStore, entry: str, who: Who) -> None:
    value = {"until": who.until, "project": who.project, "harness": who.harness, "listed": who.listed}
    try:
        store.save(entry, json.dumps(value))
    except (keystore.KeyStoreError, OSError) as exc:
        log.warning("login: the approval's holder was not stored (%s)", type(exc).__name__)


def mark_listed(store: keystore.KeyStore, entry: str, who: Who) -> None:
    save_who(store, entry, replace(who, listed=True))


def load_who(store: keystore.KeyStore, entry: str, until: float, latest: float) -> Who | None:
    """The holder, only when it names the same end as the `wait_` mark (`until`, the mark's own
    value); shown with an end no later than `latest`."""
    from .pendingpost import HARNESSES, clean

    try:
        data = json.loads(store.load(entry) or "null")
    except (keystore.KeyStoreError, OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("until") != until:
        return None
    project, harness = data.get("project"), data.get("harness")
    project = clean(project) if isinstance(project, str) and project else ""
    return Who(min(until, latest), project, harness if harness in HARNESSES else "other",
               data.get("listed") is True)


def expired(store: keystore.KeyStore, entry: str) -> int:
    """How many approvals expired since the last login that worked."""
    try:
        raw = store.load(entry) or ""
    except (keystore.KeyStoreError, OSError):
        return 0
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 4 else 0


def count_expired(store: keystore.KeyStore, entry: str) -> int:
    """One more; the caller holds the entry's lock."""
    count = min(expired(store, entry) + 1, 9999)
    try:
        store.save(entry, str(count))
    except (keystore.KeyStoreError, OSError) as exc:
        log.warning("login: the expired approval was not counted (%s)", type(exc).__name__)
    return count


class SeedMark:
    """The host key this process loaded, as a digest: `rotated()` says whether the store holds
    another one or a rotate's mark by now. A key that never reached the store (a failed load or
    save) is never called rotated."""

    def __init__(self, store: keystore.KeyStore, entry: str, seed: str) -> None:
        self._load: Callable[[], str | None] = lambda: store.load(entry)
        self._digest = _digest(seed)
        self._stored = self._now() == self._digest

    def _now(self) -> str:
        try:
            value = self._load()
        except (keystore.KeyStoreError, OSError):
            return ""
        return _digest(value) if value else ""

    def rotated(self) -> bool:
        return self._stored and self._now() not in ("", self._digest)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
