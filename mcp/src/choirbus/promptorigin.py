"""Whose permission prompt it is: the main conversation's, or a subagent's (RT-6.13 step 5, #1680).

A new prompt of the person proves that the main conversation waits at no dialog any more, but a
background subagent may still wait at its own. Claude Code's request to the channel (tool, description,
preview) does not say who asks. Its PermissionRequest hook does: `agent_id` is in its input only for a
subagent or a teammate. The hook names the tool, never the request's id, so the two are brought together
by tool and time. Only a prompt that is surely the main conversation's counts as that: with too few
reports, a subagent's one for the same tool nearby, or none at all, it is in doubt and stays open.

In memory only: a tool's name, who asked, when.
"""
from __future__ import annotations

import time
from collections import Counter, deque

NEAR_SEC = 10  # a prompt's request and its hook come within milliseconds; the relay may add seconds
KEPT = 500
NAME_MAX = 200

RELAYED, MAIN, SUBAGENT = "relayed", "main", "subagent"

_seen: deque[tuple[str, str, float]] = deque(maxlen=KEPT)


def _keep(tool: str, what: str) -> None:
    _seen.append((tool[:NAME_MAX], what, time.time()))


def relayed(tool: str) -> None:
    """Claude Code sent the channel a request for this tool."""
    _keep(tool, RELAYED)


def asked(tool: str, *, subagent: bool) -> None:
    """The PermissionRequest hook ran for this tool."""
    _keep(tool, SUBAGENT if subagent else MAIN)


def of_main(tool: str, at: float) -> bool:
    """Whether the prompt for `tool` asked at `at` is surely the main conversation's: every request for
    the tool around then has a report of its own, and none of them is a subagent's."""
    near = Counter(what for name, what, when in _seen if name == tool[:NAME_MAX] and abs(when - at) <= NEAR_SEC)
    return not near[SUBAGENT] and near[MAIN] >= near[RELAYED] > 0


def forget() -> None:
    """All of it, as in a new process."""
    _seen.clear()
