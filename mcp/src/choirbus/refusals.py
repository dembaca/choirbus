"""The bridge's report that a post or reaction of this agent was not written to Mattermost
(RT-6.47 step 13, RT-6.42 step 13; #1354): `<bus>.relay.dm.<agent>.<bridge bot id>` with `v` 2.

The text is built here from a fixed list of reason codes, never from the bridge's or
Mattermost's words. The report is the server's own event, which wakes nobody: at most one per
post, many merged into one, and none for a post whose refusal the agent already saw in a tool
result. While the `copy` op is asked about a post its report is held."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import session_file

log = logging.getLogger(__name__)

KIND = "mirror_refused"
MAX_LINES = 20
# A refusal the port's tool result will carry: how long its report waits for the server to say
# it showed it, before it goes out all the same (a post the server made itself).
SHOW_GRACE_SEC = 2.0
KEPT = 500  # post ids the state file keeps as shown

GENERAL = "the bridge could not write it there"
REASONS = {
    "refused": "Mattermost refused it",
    "not_found": "what it goes to was not found there",
    "too_large": "it is too large",
    "target_unreadable": "the post it names could not be read",
    "target_other_channel": "the post it names is in another channel",
    "target_deleted": "the post it names was deleted",
    "target_not_ordinary": "the post it names is a system post",
    "target_webhook": "the post it names is a webhook's",
    "target_bot": "the post it names is another bot's",
}

_WHAT = re.compile("post|reaction")
_WHY = re.compile(r"(?s).{0,64}")  # a code of REASONS, or one this host does not know
_HOME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_EMOJI = re.compile(r"[a-z0-9_+-]{1,64}")
_TARGET = re.compile(r"n1:[a-z0-9][a-z0-9_-]{0,63}:[0-9]{1,19}|[a-z0-9]{26}")


@dataclass(frozen=True)
class Refusal:
    home: str
    seq: int
    what: str  # "post" or "reaction"
    why: str  # a code of REASONS, or one this host does not know
    emoji: str = ""
    target: str = ""

    @property
    def post_id(self) -> str:
        return f"n1:{self.home}:{self.seq}"


def _matches(rx: re.Pattern[str], value: Any) -> bool:
    return isinstance(value, str) and rx.fullmatch(value) is not None


def parse(obj: Mapping[str, Any]) -> Refusal:
    """The report's body, strict; anything else raises ValueError, whose text never holds it."""
    if obj.get("kind") != KIND:
        raise ValueError("not a refusal report")
    what, why = _field(obj, "what", _WHAT), _field(obj, "why", _WHY)
    home, seq = _post_named(obj)
    if what == "post":
        return Refusal(home, seq, what, why)
    emoji = _field(obj, "emoji", _EMOJI)
    return Refusal(home, seq, what, why, emoji, _field(obj, "target", _TARGET))


def _field(obj: Mapping[str, Any], key: str, rx: re.Pattern[str]) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or rx.fullmatch(value) is None:
        raise ValueError(f"the report's {key} is out of form")
    return value


def _post_named(obj: Mapping[str, Any]) -> tuple[str, int]:
    """The post the report is about: its home and stream sequence."""
    seq = obj.get("seq")
    if type(seq) is not int or not 0 < seq < 1 << 63:
        raise ValueError("the report names no post")
    return _field(obj, "home", _HOME), seq


def line(r: Refusal) -> str:
    reason = REASONS.get(r.why, GENERAL)
    if r.what == "post":
        return (f"Mattermost did not take your post {r.post_id}: {reason}. "
                "It is on the bus; do not post it again.")
    return (f"Mattermost did not take your reaction change :{r.emoji}: on {r.target} ({r.post_id}): "
            f"{reason}. It is on the bus; do not send it again.")


def render(lines: Iterable[str]) -> str:
    """One event's text: MAX_LINES lines, the rest as a number."""
    all_lines = list(lines)
    more = len(all_lines) - MAX_LINES
    rest = [f"And {more} more refused posts or reactions, not listed."] if more > 0 else []
    return "\n".join(all_lines[:MAX_LINES] + rest)


class Reports:
    """What this process knows of the reports: held, queued and shown posts. The shown ones are
    kept in the state dir, so a report delivered again after a restart is not said twice."""

    def __init__(self) -> None:
        # set by the server: queue a line, take a post's line back
        self.sink: Callable[[str, str], None] | None = None
        self.unsink: Callable[[str], None] | None = None
        self._held: dict[str, Refusal | None] = {}
        self._queued: set[str] = set()
        self._shown: dict[str, None] = {}
        self._path: Path | None = None

    def keyed(self, key: str) -> None:
        """The session's state key (RT-6.2 step 9): reads what was shown before."""
        key = session_file.state_key(key)
        self._path = session_file.state_dir() / f"refused-{key}.env" if session_file.key_ok(key) else None
        try:
            kept = self._path.read_text().split() if self._path else []
        except OSError:
            kept = []
        self._shown = dict.fromkeys(kept[-KEPT:]) | self._shown

    def report(self, r: Refusal) -> None:
        if r.post_id in self._held:
            self._held[r.post_id] = r
        else:
            self._emit(r)

    def hold(self, post_id: str) -> None:
        self._held.setdefault(post_id, None)

    def release(self, post_id: str, refused: bool) -> None:
        """The copy op answered. `refused`: the tool result will say so; the server has
        SHOW_GRACE_SEC to call `shown`."""
        if refused:
            asyncio.get_running_loop().call_later(SHOW_GRACE_SEC, self._let_go, post_id)
        else:
            self._let_go(post_id)

    def _let_go(self, post_id: str) -> None:
        if (r := self._held.pop(post_id, None)) is not None:
            self._emit(r)

    def _emit(self, r: Refusal) -> None:
        said = r.post_id in self._shown or r.post_id in self._queued
        if said or self.sink is None:
            return
        self._queued.add(r.post_id)
        self.sink(r.post_id, line(r))

    def shown(self, post_id: str) -> None:
        """A tool result told the agent: its report is not said."""
        if not post_id:
            return
        self._held.pop(post_id, None)
        if self.unsink is not None:
            self.unsink(post_id)
        self.handed([post_id])

    def handed(self, post_ids: Iterable[str]) -> None:
        """These posts' refusals reached the agent."""
        self._shown |= dict.fromkeys(post_ids)
        self._shown = dict.fromkeys(list(self._shown)[-KEPT:])
        if self._path is None:
            return
        try:
            session_file.write_private(self._path, "".join(f"{i}\n" for i in self._shown))
        except OSError as exc:  # said once more after a restart, never lost
            log.info("refusals shown not written: %s", exc)


reports = Reports()
