"""The wake events of steering roles (RT-6.70 steps 4 and 6, #1643, ADR-026's amendment of 2026-12-30).

- `role`, to the reviewer's agent when its host's echo changes state (reviewhost.py): `active`, `ending` (with
  its `until`) or `ended`; fields `state` and, while ending, `until`. Only a change of the state wakes: a new
  `since` of an already active role (the holder's `on` again) does not.
- `role_wish`, to the crown holder once per wish of the owner it has not answered (roleholder.py): fields `agent`,
  `role`, `want`, `until`. It answers with `coordinator("reviewer", …)` or `coordinator("decline", …)`.

Both are the server's own events, information beside a task: a role releases and approves nothing (point 6).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

log = logging.getLogger(__name__)

KIND = "role"
WISH = "role_wish"
KINDS = (KIND, WISH)

# Set by server.py: the event for this agent, `(kind, text, fields)`.
sink: Callable[[str, str, dict[str, Any]], None] = lambda kind, text, fields: None  # noqa: E731


def _none_waits() -> bool:
    return False


# Set by server.py: whether one of these events waits in the inbox, uncollected (the hooks' counts, RT-6.2).
waiting: Callable[[], bool] = _none_waits

_TEXTS = {
    "active": "You review in this home now (RT-6.70): review what the coordinator gives you; never your own work; "
              "your word approves nothing.",
    "ending": "Your reviewer role is ending (RT-6.70, until {until}): finish the review in hand, take no new one.",
    "ended": "Your reviewer role ended (RT-6.70): take no new review.",
}


def _hhmm(epoch: int | None) -> str:
    return time.strftime("%H:%MZ", time.gmtime(epoch)) if epoch else "-"


def _send(kind: str, text: str, fields: dict[str, Any]) -> None:
    try:
        sink(kind, text, {**fields, "intent": "fyi"})
    except Exception as exc:  # noqa: BLE001 — the event out of reach, nothing else breaks
        log.info("roles: the %s event not delivered (%s)", kind, type(exc).__name__)


def role(state: str, until: int | None = None) -> None:
    """The reviewer's host's echo changed (step 6): `active`, `ending` with its `until`, or `ended`."""
    if state not in _TEXTS:
        return
    _send(KIND, _TEXTS[state].format(until=_hhmm(until)),
          {"state": state, **({"until": until} if state == "ending" and until else {})})


def wish(agent: str, role_: str, want: str, until: int) -> None:
    """The owner's new wish for the holder (step 4): it decides; the wish moves no role by itself."""
    what = {("reviewer", "on"): "to review", ("reviewer", "end"): "to stop reviewing",
            ("crown", "on"): "to coordinate", ("crown", "end"): "to stop coordinating"}.get((role_, want), "")
    if role_ == "crown":
        how = ("hand over (HANDOVER, then release(to=…), coordinator.md) or "
               f'coordinator("decline", agent="{agent}", why=…)')
    else:
        how = (f'coordinator("reviewer", agent="{agent}", state="{want}") or '
               f'coordinator("decline", agent="{agent}", why=…)')
    _send(WISH, f"The home's owner wishes {agent} {what} (until {_hhmm(until)}, RT-6.70). You decide: {how}.",
          {"agent": agent, "role": role_, "want": want, "until": until})
