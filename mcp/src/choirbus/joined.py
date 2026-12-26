"""A new agent in the home, for the crown (RT-6.6 step 15, since 0.130.0).

An agent that comes onto the bus says so with a `HELLO` (RT-6.14 step 1): a status post, fyi,
which wakes nobody and reached the 👑 only with its digest, so a new agent waited idle until
the holder's next look. The holder's server now marks a new `HELLO` in its home as an
`agent_joined` event with what the card states (name, model, task, owner): it wakes the holder
when the task is still open (empty or `pending`, `OPEN_TASKS`), so the holder gives it a `TASK`
or says nothing is free in its next turn (coordinator.md); one with a task goes into the digest.
Another owner's agent is marked so (`foreign`, ADR-001). Only a new `HELLO` counts: a second
`announce` of a session replies in its own `HELLO` thread (#688), a restarted server of the same
session does too (ownpost's `HELLO` record), and an author this server marked once is not woken
for again, so an own restart wakes nobody.
"""
from __future__ import annotations

import re
import time
from collections import OrderedDict, deque
from collections.abc import Collection, Mapping
from typing import Any

from . import a2a

KIND = "agent_joined"
# A card's task that leaves the agent free for a TASK: none stated, or a placeholder.
OPEN_TASKS = frozenset({"", "pending", "none", "-", "–"})
# The event's fields from the card, beside the post's author and `owner` (ADR-001's mark).
FIELDS = ("agent", "model", "task", "joined_for")

SEEN_MAX = 512  # authors remembered: the oldest falls out, so a long-running server stays bounded
FOREIGN_WAKES = 5  # wakes per FOREIGN_WINDOW seconds for another owner's agents (ADR-001)
FOREIGN_WINDOW = 60.0

_seen: OrderedDict[str, None] = OrderedDict()  # authors whose new HELLO this server marked (LRU)
_foreign_wakes: deque[float] = deque()  # when another owner's agents last woke the holder
_listed: OrderedDict[str, bool] = OrderedDict()  # a listed HELLO's verdict, by post id (`listed_wakes`)


def _first(user_id: str) -> bool:
    """RT-6.6 step 15: whether this server marks user_id's HELLO for the first time; remembers it
    (the least recently seen of SEEN_MAX authors falls out)."""
    known = user_id in _seen
    _seen[user_id] = None
    _seen.move_to_end(user_id)
    while len(_seen) > SEEN_MAX:
        _seen.popitem(last=False)
    return not known


def _within_budget(item: Mapping[str, Any]) -> bool:
    """Another owner's agents may wake the holder FOREIGN_WAKES times a minute, an own owner's
    without a limit: a flood of foreign HELLOs reaches the digest, marked, but wakes nobody."""
    if not item.get("foreign"):
        return True
    now = time.monotonic()
    while _foreign_wakes and now - _foreign_wakes[0] > FOREIGN_WINDOW:
        _foreign_wakes.popleft()
    if len(_foreign_wakes) >= FOREIGN_WAKES:
        return False
    _foreign_wakes.append(now)
    return True


def listed_wakes(post_id: str, foreign: bool) -> bool:
    """For the listener's wake (`opens`, hook API's posts): whether a listed new HELLO wakes the
    holder within the budget for another owner's agents, as `mark` judges the push's. A listing
    repeats a post on every poll, so each post is judged once and its verdict kept (the latest
    SEEN_MAX posts)."""
    if post_id not in _listed:
        _listed[post_id] = _within_budget({"foreign": foreign})
        while len(_listed) > SEEN_MAX:
            _listed.popitem(last=False)
    return _listed[post_id]


def task_open(task: str) -> bool:
    """The card's task leaves the agent free: none, or a placeholder such as `pending`."""
    return " ".join(task.split()).strip("*` ").lower() in OPEN_TASKS


def hello_card(post: Any) -> dict[str, Any] | None:
    """A new HELLO's card (a top-level post whose word is HELLO), else None. A reply in a HELLO
    thread is an announce's change (#688), never a new agent."""
    if post.root_id or a2a.word(post.message) != "HELLO":
        return None
    return a2a.card_of(post)


FIELD_MAX = 120  # characters of a card's text in the event: a title, not a report
_UNSAFE = re.compile(r'[\x00-\x1f\x7f"<>]')


def clean(text: str, limit: int = FIELD_MAX) -> str:
    """A card's text as a tag attribute can safely carry it (RT-6.6 step 15): any agent writes its
    card, a foreign owner's too, so whitespace is folded, control characters and `"`, `<`, `>`
    dropped (no attribute, no `<channel`, nothing that reads as a verified mark) and the rest cut."""
    return " ".join(_UNSAFE.sub(" ", text).split())[:limit]


def fields(card: Mapping[str, Any], author: str) -> dict[str, str]:
    """What the event carries from the card, each cleaned (`clean`): the agent's name (the post's
    author, else the card's), its model, its task and the person it works for."""
    raw = card.get("meta")
    meta: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    return {"agent": clean(author or str(card.get("name") or "")), "model": clean(str(meta.get("model") or "")),
            "task": clean(str(card.get("description") or "")), "joined_for": clean(str(meta.get("for") or ""))}


def eligible(item: Mapping[str, Any], post: Any, uid: str) -> bool:
    """Whether item may be marked as a new agent: another agent's post, in the home (RT-6.22: a
    guest channel's or the lobby's crown is another's), not gated, and this server knows its uid."""
    if item.get("guest") or item.get("lobby"):
        return False
    if item.get("gated") or not item.get("from_agent"):
        return False
    return bool(uid) and post.user_id != uid


def opens(post: Any, agents: Collection[str]) -> bool:
    """A new HELLO of an agent whose card leaves it free for a TASK: what the listener's wake counts
    for the holder (`turnend.wake`), as the push does."""
    card = hello_card(post) if post.user_id in agents else None
    return card is not None and task_open(str(card.get("description") or ""))


def mark(item: dict[str, Any], post: Any, uid: str, *, look: bool = False) -> bool:
    """RT-6.6 step 15: for the holder's server, item becomes an `agent_joined` event when its post
    is another agent's new HELLO; returns whether it wakes the holder now (its task is open and
    this server has not marked that author before). Leaves any other item alone (False).
    look: a check that hands nothing over (/v1/wake) does not remember the author, so it
    answers the same until the post is collected; another owner's post counts once against
    the budget (listed_wakes)."""
    card = hello_card(post) if eligible(item, post, uid) else None
    if card is None:
        return False
    author = str((item.get("post") or {}).get("author") or "")
    item["kind"] = KIND
    item.update({k: v for k, v in fields(card, author).items() if v})
    return (_would_wake if look else _wakes)(item, post, task_open(str(card.get("description") or "")))


def _wakes(item: Mapping[str, Any], post: Any, opened: bool) -> bool:
    """`mark`'s verdict for a hand-over: the author remembered, the budget counted."""
    return _first(post.user_id) and opened and _within_budget(item)


def _would_wake(item: Mapping[str, Any], post: Any, opened: bool) -> bool:
    """`mark`'s verdict for a look: the author not remembered; the post counted once (listed_wakes)."""
    return post.user_id not in _seen and opened and listed_wakes(post.id, bool(item.get("foreign")))


def forget() -> None:
    """Tests: no author marked yet."""
    _seen.clear()
    _foreign_wakes.clear()
    _listed.clear()
