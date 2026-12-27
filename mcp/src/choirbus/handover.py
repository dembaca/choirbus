"""One try to hand a person's event on, one of the backlog or live (RT-6.65 step 4): what the port remembers on the
way (a key taken, an answer noted) is named with its way back (`undo`), and a callback that fails (`failed`) or is
cancelled gives it all back, so the next try is no repeat of this one. Once the event is queued for the agent
(`told`) nothing is given back any more: it is handed on, whatever fails after it.

A try is its task's own; outside one, `undo`, `told` and `failed` do nothing."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterator
from typing import Any

_tries: dict[asyncio.Task[Any], list[Callable[[], object]]] = {}


class Failed(Exception):
    """The callback of this try raised `error`, and what it had remembered is taken back."""

    def __init__(self, error: Exception) -> None:
        super().__init__(type(error).__name__)
        self.error = error


def _mine() -> asyncio.Task[Any] | None:
    """The running task when it is in a try, else None."""
    try:
        task = asyncio.current_task()
    except RuntimeError:  # no loop runs here
        return None
    return task if task in _tries else None


@contextlib.contextmanager
def trying() -> Iterator[None]:
    """The running task hands one event on. A cancel takes back what it had remembered: the next connection brings
    the event again."""
    task = asyncio.current_task()
    assert task is not None
    _tries[task] = []
    try:
        yield
    except asyncio.CancelledError:
        _take_back(task)
        raise
    finally:
        _tries.pop(task, None)


def undo(step: Callable[[], object]) -> None:
    """`step` takes back what was just remembered, should this try fail."""
    if (task := _mine()) is not None:
        _tries[task].append(step)


def told() -> None:
    """The event is queued for the agent: the try is over, and nothing of it is taken back."""
    if (task := _mine()) is not None:
        del _tries[task]


def _take_back(task: asyncio.Task[Any]) -> None:
    """Everything the try remembered, the newest first; nothing once the event is `told`."""
    for step in reversed(_tries.pop(task, [])):
        step()


def failed(error: Exception) -> None:
    """The callback raised `error`: within a try everything it remembered is taken back and `Failed` is raised. It
    returns where the event was `told` before: that one is handed on."""
    if (task := _mine()) is None:
        return
    _take_back(task)
    raise Failed(error) from error
