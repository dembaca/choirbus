"""A person's console answer to another session's ask, kept for the reads alone (RT-6.11 step 8,
#1405). It answers nothing here: no event, no wake, nothing the open asks, the stall check or the
reminders read; the asking session's own check is the only one that counts. In memory only, lost
with the session.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass

MAX_KEPT = 512  # answers held; on overflow an untrusted person's goes first, then the oldest
CHOICE_MAX = 200  # bytes of an answer's text, cut as it is stored


@dataclass(frozen=True)
class ForeignAnswer:
    """What a person answered: `choice` as text ("" for one the ask does not offer), `at` the
    stream's time in ms, `signed` that a signature came with it, which is not checked here,
    `trusted` that this session's human trusted the person as it came, `also_reacted` (set as it
    is read) that the person has answered at the ask by a reaction too, in an unknown order."""

    user_id: str
    choice: str
    at: int
    signed: bool
    trusted: bool = False
    also_reacted: bool = False


def choice_text(choice: str, answers: Sequence[str]) -> str:
    """What a console answer's `choice` says on an ask offering `answers`, "" for one it does not
    offer: go or no for none or two, A to D for three or four, by position (as the chat's marks)."""
    if choice in ("go", "no"):
        return _short(_go_or_no(choice == "no", answers))
    i = "ABCD".find(choice) if len(choice) == 1 else -1
    return _short(answers[i]) if len(answers) in (3, 4) and 0 <= i < len(answers) else ""


def _short(text: str) -> str:
    """`text` in at most CHOICE_MAX bytes and a mark: an ask's answers are the asker's, of any size."""
    raw = text.encode(errors="replace")
    return text if len(raw) <= CHOICE_MAX else raw[:CHOICE_MAX].decode(errors="ignore") + "…"


def _go_or_no(no: bool, answers: Sequence[str]) -> str:
    if not answers:
        return "no" if no else "yes"
    return answers[no] if len(answers) == 2 else ""


class ForeignAnswers:
    """The latest answer of each person to each ask (by post id), at most MAX_KEPT."""

    def __init__(self) -> None:
        self._held: OrderedDict[tuple[str, str], ForeignAnswer] = OrderedDict()

    def keep(self, post_id: str, got: ForeignAnswer) -> None:
        key = (post_id, got.user_id)
        held = self._held.get(key)
        if held is not None and held.at > got.at:
            return  # an older answer delivered again
        self._held[key] = got
        self._held.move_to_end(key)
        while len(self._held) > MAX_KEPT:
            del self._held[self._first_to_go()]

    def _first_to_go(self) -> tuple[str, str]:
        return next((k for k, a in self._held.items() if not a.trusted), next(iter(self._held)))

    def of(self, post_id: str) -> list[ForeignAnswer]:
        return [a for (pid, _), a in self._held.items() if pid == post_id]
