"""One try to hand an entry of the people's backlog on (RT-6.65 step 4): what the port remembers on the way (a key
taken, an answer noted) is named with its way back (`undo`), and a callback that fails gives it all back
(`failed`), so the next try is no repeat of this one.

A try is its task's own: a live delivery handed on meanwhile, in a task of its own, has none, and there `undo` and
`failed` do nothing."""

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
    """The running task hands one entry on."""
    task = asyncio.current_task()
    assert task is not None
    _tries[task] = []
    try:
        yield
    finally:
        del _tries[task]


def undo(step: Callable[[], object]) -> None:
    """`step` takes back what was just remembered, should this try fail."""
    if (task := _mine()) is not None:
        _tries[task].append(step)


def failed(error: Exception) -> None:
    """The callback raised `error`: within a try everything it remembered is taken back, the newest first, and
    `Failed` is raised; a live delivery goes on as before."""
    if (task := _mine()) is None:
        return
    for step in reversed(_tries[task]):
        step()
    raise Failed(error) from error
