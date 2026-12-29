"""A person's direct message to an agent, the host's part (RT-6.67 steps 9 to 11 and 13).

The bridge carries a person's post in the DM with the agent's own bot on `<bus>.hu.dm.<agent>.<anchor>`, the
lane the answers to a permission prompt come on (RT-6.13 step 7). The relay alone takes what is a prompt's
answer (`for_relay`, and a reply under a post of one of its prompts, which the port asks it); everything else is
the agent's event: kind `dm`, no channel, its id a direct message's (`n1:@dm:<stream sequence>`), its author the
person (`hu:<anchor>`), marked `task_only` in the post itself (`TASK_ONLY`, `task_only`), so every later reading
of the post says it too: a task at most, never an approval, whoever wrote it.

The agent answers with `reply_in_thread` on that post: a request to the bridge on `<req>.persondm.<agent>`
(`payload`), only while the bridge's signal names `PIECE`, never while that sender's direct message is held back
(RT-6.63, `held`) and never later than `REPLY_SEC` after the person's last carried one. A request the bridge
answers with `retry`, or not at all, goes again under the same request id (`Resends`: after `retry` with the
growing pauses of `BUSY_PAUSES`, the last one again, until `SEND_BY`; after no answer `RETRY_MORE` times
`RETRY_SEC` apart), so the last answer is due within `BUSY_FOR_SEC` of the first send. What this
process carried is kept in memory (`Lane`), with no text, name or Mattermost id on disk: the marks file keeps
only where the posts a reply may still answer begin, a stream sequence (`watermark.reply_from`, #1770). A new
process's first login starts the DM lane there (`rewind`), and the posts up to the `@dm` read mark come again
handed to nobody: they fill the `Lane` and the memory, so a reply and `get_thread` answer them as before the
restart, held-back senders still refused (RT-6.63). One older than REPLY_SEC at the start, or past the memory's
bound, takes no reply, and the refusal says that the person can write again. The relay's line that no prompt is
open goes into the DM the same way, once per person in `NO_PROMPT_SEC` (`Lane.tell`).
"""

from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from . import foreignhold, permission, watermark
from .foreignmark import anchor as _anchor
from .ids import _ID, dm_seq
from .natsbus import DM_SINCE, PersonMessage
from .requests import REQUEST_SEC

PIECE = 15  # the bridge's signal names it while it takes the `reply` op (RT-6.67 step 11)
KIND = "persondm"  # the request's kind: `<req>.persondm.<agent>`
REPLY_SEC = 24 * 3600  # a reply goes out so long after the person's last carried direct message
MARK_SEC = 14 * 86400  # the BUS stream's history: an older `@dm` mark names a start the stream no longer holds
TASK_ONLY = "task_only"  # the key in a post's raw form, and on the event's item
CARRIED_MAX = 256  # the direct messages, and the people, this process remembers for a reply
FILES_MAX = 1024
NO_PROMPT_SEC = 600  # the relay's "no open permission prompt" line goes into a person's DM this often at most
WHOLE_SENTENCE = "To tell the agent something, write it as a whole sentence."  # what that line adds (step 9)
RETRY_MORE = 2  # so often the host sends a reply again, under the same request id, after the bridge's silence
RETRY_SEC = 2.0  # (or a send that never got onto the connection), this far apart (RT-6.67 step 11)
# After the bridge's `retry` (busy, or not ready after its start: it waits about 35 s for its old consumers to go,
# then reads the attestations, #1816) the pauses before each send again of the same request id, the last one
# repeated. Every pause, after silence too, is clipped to what is left until SEND_BY after the first send, and
# none shorter than MIN_PAUSE is taken: sends at 0, 2, 5, 10, 18, 30, 45 and 50 s at most, and the last one's
# answer (requests.REQUEST_SEC) is due by BUSY_FOR_SEC, so one tool call stays below a minute (Mistral Vibe's
# budget for a program is 60 s). Eight sends stay inside the bridge's 18 attempts a minute per agent, which
# count every resend (`allowAttempt`); its 6 replies a minute count a request id once (`allowReply` skips an id
# already counted), and its 15 minutes' memory of an id outlasts the resends.
BUSY_PAUSES = (2.0, 3.0, 5.0, 8.0, 12.0, 15.0)
BUSY_FOR_SEC = 55.0
SEND_BY = BUSY_FOR_SEC - REQUEST_SEC
MIN_PAUSE = 1.0

MARK_NOTE = ("your read mark for direct messages is older than the bus's 14 days of history: a direct message "
             "sent to you before then while this session was off may be lost, and nothing says which (RT-6.67 "
             "step 13)")


def _clock() -> float:
    """The clock of `Resends` (the tests' seam)."""
    return time.monotonic()


async def _sleep(sec: float) -> None:
    """The pause of `Resends.wait` (the tests' seam)."""
    await asyncio.sleep(sec)


class Resends:
    """When one reply's request goes again under its request id (RT-6.67 step 11): after the bridge's `retry` the
    next of BUSY_PAUSES (the last one again), after any other doubt RETRY_SEC, at most RETRY_MORE times; each
    pause clipped to what is left until SEND_BY after the first send, none below MIN_PAUSE; `once`: never."""

    def __init__(self, once: bool = False) -> None:
        self._once, self._began, self._busy, self._silent = once, _clock(), 0, 0

    def pause(self, busy: bool) -> float | None:
        """The pause before the next send after one that ended so (`busy`: the bridge's `retry`); None: no more."""
        if self._once:
            return None
        if busy:
            wait = BUSY_PAUSES[min(self._busy, len(BUSY_PAUSES) - 1)]
            self._busy += 1
        else:
            self._silent += 1
            if self._silent > RETRY_MORE:
                return None
            wait = RETRY_SEC
        left = self._began + SEND_BY - _clock()
        return min(wait, left) if left >= MIN_PAUSE else None

    async def wait(self, sec: float) -> None:
        await _sleep(sec)


@dataclass(frozen=True)
class Carried:
    """A person's direct message this process handed on: who wrote it, its Mattermost post and its thread's root
    there ("" for a post of its own), and the server's time of it (ms)."""

    anchor: str
    mm: str
    root: str
    at: int


class Lane:
    """What this process carried, bounded: the posts by their stream sequence, each person's last one, the
    files those posts named, and when each person last got the relay's line that no prompt is open."""

    def __init__(self, most: int = CARRIED_MAX) -> None:
        self._most = most
        self._posts: OrderedDict[int, Carried] = OrderedDict()
        self._last: OrderedDict[str, int] = OrderedDict()
        self._files: OrderedDict[str, None] = OrderedDict()
        self._told: OrderedDict[str, int] = OrderedDict()
        self._relayed: OrderedDict[str, int] = OrderedDict()

    def carried(self, seq: int, dm: Carried, files: tuple[str, ...] = ()) -> None:
        self._posts[seq] = dm
        self._last[dm.anchor] = max(self._last.pop(dm.anchor, 0), dm.at)
        self._files.update(dict.fromkeys(files))
        _bound(self._posts, self._most)
        _bound(self._last, self._most)
        _bound(self._files, FILES_MAX)

    def of(self, seq: int | None) -> Carried | None:
        return self._posts.get(seq) if seq is not None else None

    def reply_start(self, now_ms: int) -> int | None:
        """The stream sequence of the oldest carried post no older than REPLY_SEC at `now_ms`, None for none."""
        return min((seq for seq, dm in self._posts.items() if now_ms - dm.at <= REPLY_SEC * 1000), default=None)

    def last(self, anchor: str) -> int:
        """The server's time (ms) of the person's last carried direct message, 0 for none known."""
        return self._last.get(anchor, 0)

    def has_file(self, file_id: str) -> bool:
        return file_id in self._files

    def relayed(self, mm: str, seq: int) -> None:
        """A post of the lane that went to the permission relay, by its Mattermost id: its stream sequence."""
        self._relayed[mm] = seq
        _bound(self._relayed, self._most)

    def relayed_seq(self, mm: str) -> int | None:
        return self._relayed.get(mm)

    def tell(self, anchor: str, now_ms: int) -> bool:
        """Claims the relay's "no open permission prompt" line for this person (RT-6.67 step 9): False when
        they got one within NO_PROMPT_SEC, since each counts against the bridge's replies a minute."""
        last = self._told.get(anchor)
        if last is not None and 0 <= now_ms - last < NO_PROMPT_SEC * 1000:
            return False
        self._told.pop(anchor, None)
        self._told[anchor] = now_ms
        _bound(self._told, self._most)
        return True


def _bound(kept: OrderedDict[Any, Any], most: int) -> None:
    while len(kept) > most:
        kept.popitem(last=False)


def for_relay(message: PersonMessage) -> bool:
    """What on the lane is the permission relay's by its form alone (RT-6.67 step 9): a reaction or its removal,
    and a verdict-shaped text (`yes <id>`, `no <id>`), whether or not a prompt of that id is open: `yes <id>` for
    an unknown id is no `dm`. A reply under a prompt's post the relay claims itself (`promptrelay.claims`)."""
    return message.kind != "post" or permission.parse(message.text) is not None


def task_only(post: Any) -> bool:
    """Whether the post is a person's direct message (RT-6.67 step 10): it approves nothing, switches nothing and
    is never `mandated` or `followed`. Read from the post as the port made it, so a post read again says it too."""
    raw = getattr(post, "raw", None)
    return raw is not None and raw.get(TASK_ONLY) is True


def held(agent: str, anchor: str) -> bool:
    """Whether a direct message of this person to `agent` is held back now (RT-6.63): an entry of theirs that no
    answer released, a "No" and one not judged yet included. It reads the store, whose lock may wait: called in a
    thread. Raises what the store raises (`foreignhold.Busy`): in doubt nothing is sent."""
    who = _anchor(anchor) or anchor
    return any(h.kind == "dm" and not h.released and (_anchor(h.person()) or h.person()) == who
               for h in foreignhold.held_for(agent).values())


def rewind(since: dict[str, tuple[int, int]], key: str,
           now: float | None = None) -> tuple[dict[str, tuple[int, int]], tuple[int, int] | None]:
    """Where a new process's DM consumer starts (RT-6.67 step 11, #1770): at the oldest person's direct message
    a reply may still answer (`watermark.reply_from`), when the `@dm` read mark in `since` lies past it and the
    newest of them is within REPLY_SEC. Returns the cursors and the read mark (its sequence and its post's server
    time), up to which the replay is handed to nobody; None: no rewind (no such post, or no read mark: nothing is
    known handed)."""
    mark = watermark.read(key).get(watermark.REPLY_FROM) if key else None
    seq = dm_seq(mark.post_id) if mark is not None else None
    at = time.time() if now is None else now
    if mark is None or seq is None or at * 1000 - mark.at > REPLY_SEC * 1000:
        return since, None
    read = since.get(DM_SINCE, (0, 0))
    if seq <= 1 or read[0] < seq:
        return since, None  # nothing handed there yet: the consumer reads it anyway
    return {**since, DM_SINCE: (seq - 1, mark.at)}, read


def too_late(last_ms: int, now_ms: int) -> bool:
    """No carried direct message of the person is known, or the last one is older than REPLY_SEC."""
    return not last_ms or now_ms - last_ms > REPLY_SEC * 1000


def payload(dm: Carried, text: str) -> dict[str, str]:
    """The `reply` request: to the person, in the thread of the post answered (its root there, else itself)."""
    return {"op": "reply", "to": dm.anchor, "text": text, "root": dm.root or dm.mm}


def sent_id(result: Any) -> str:
    """The Mattermost id of the post the bridge made, "" where its answer names none."""
    post = result.get("post") if isinstance(result, dict) else None
    return post if isinstance(post, str) and _ID.fullmatch(post) else ""


def mark_note(key: str, now: float | None = None) -> str:
    """`bus_info.warning`'s line once the session's `@dm` mark is older than the stream's history (RT-6.67 step
    13): the login service starts the DM consumer at the mark and records no cut for it, so a gap there shows
    nowhere else. "" without a mark, and for a younger one."""
    mark = watermark.read(key).get(watermark.DM_LANE) if key else None
    if mark is None or mark.at <= 0:
        return ""
    at = time.time() if now is None else now
    return MARK_NOTE if at * 1000 - mark.at > MARK_SEC * 1000 else ""
