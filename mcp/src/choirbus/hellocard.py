"""What the session's card states, kept current (#688, RT-6.14 step 1, RT-6.37 step 6).

`announce` states model, task, branch and project; the presence of a NATS home carries them,
and the roster reads them from the agent's newest card. Two things keep it current:

- a second `announce` replies in the agent's HELLO thread with the new card instead of opening
  another HELLO (server.announce);
- where the harness reports the model per turn (Claude Code's status line, the OpenCode
  plugin's assistant messages), the report's `model` updates the card by itself, and one line in
  the HELLO thread notes the switch: only when the model really changed, at most one line a
  minute (LINE_EVERY), so a status line refreshed every few seconds never posts per refresh.
"""
from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any

MODEL_CHARS = 80  # a model's name as a report gives it ("Opus 5.5", "anthropic/claude-opus-5-5")
LINE_EVERY = 60.0  # the least time between two model lines in the HELLO thread
# What a reported model may hold: a plain name, never a mention or Markdown (7jy3's read of #707).
_PLAIN = re.compile(r"[A-Za-z0-9 ·./:_()-]+")

# The card's data, shared with server.announce (server._hello is this dict).
CARD: dict[str, str] = {}
_last_line = 0.0


def model_of(body: Mapping[str, Any]) -> str:
    """The model a report names, one printable line of at most MODEL_CHARS; '' for none."""
    raw = body.get("model") if isinstance(body, Mapping) else None
    if not isinstance(raw, str):
        return ""
    text = " ".join(raw.split())
    if not text or len(text) > MODEL_CHARS or not _PLAIN.fullmatch(text):
        return ""
    return text


def reported(model: str, now: float | None = None) -> tuple[bool, str | None]:
    """A reported model: (whether the card changed, the line to post or None). The last report is
    kept apart from the announced model (`reported`), since a harness names a model in its own
    form ("Opus 5.5") and an announce in another ("Claude Code · Opus 5.5"): only a report that
    differs from an earlier report is a switch. The card takes it then, with a line
    `model: <old> → <new>` when none went out within LINE_EVERY. The first report changes the
    card only where no announce named a model."""
    global _last_line
    if not model or CARD.get("reported") == model:
        return False, None
    before = CARD.get("reported", "")
    CARD["reported"] = model
    if not before:
        if CARD.get("model"):
            return False, None
        CARD["model"] = model
        return True, None
    CARD["model"] = model
    at = time.monotonic() if now is None else now
    if at - _last_line < LINE_EVERY:
        return True, None
    _last_line = at
    return True, f"model: {before} → {model}"


# RT-6.14 step 1: a card without a task, as the turn end reads it. Once a server process.
NO_TASK = frozenset({"", "-", "–", "pending", "none", "tbd"})
CARD_REMINDER = ("Your card on the bus shows no task: call announce(project, task, model, capabilities, "
                 "branch) with what you work on in one line, so the console and the roster show it; an "
                 "ACK to a TASK sets it by itself. Asked once.")
_card_reminded = False
_LEADING_NAMES = re.compile(r"^(?:\s*@[\w.-]+[\s,·:–-]*)+")


def has_task(card: Mapping[str, str]) -> bool:
    """The card states a task: not empty, not a placeholder such as `pending`."""
    return (card.get("task") or "").strip().strip("*_`").lower() not in NO_TASK


def card_reminder(card: Mapping[str, str]) -> str:
    """The turn end's one reminder to announce (RT-6.14 step 1): '' once given or with a task."""
    return "" if _card_reminded or has_task(card) else CARD_REMINDER


def card_reminded() -> None:
    """The turn end gave the reminder: never again in this process."""
    global _card_reminded
    _card_reminded = True


def task_of(title: str) -> str:
    """A TASK's head line as the card's task (RT-6.14 step 1): the title tasks.title made,
    without the names it addresses and Markdown's `**` and backticks, one line."""
    text = _LEADING_NAMES.sub("", title or "").replace("**", "").replace("`", "")
    return " ".join(text.split())


def changes(stated: Mapping[str, str]) -> list[str]:
    """What a new announce changes against the card, as `<field>: <old> → <new>` (or `<field>:
    <new>` where the card stated none), in a fixed order; [] when nothing changed."""
    out = []
    for name in ("task", "model", "branch", "project", "capabilities", "pr"):
        new, old = stated.get(name, ""), CARD.get(name, "")
        if name == "pr":
            new, old = (f"#{new}" if new else "–"), (f"#{old}" if old else "")
            if new == "–" and not old:
                continue
        if new != old:
            out.append(f"{name}: {old} → {new}" if old else f"{name}: {new}")
    return out
