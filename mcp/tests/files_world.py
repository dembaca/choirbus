"""The world of plan B piece 8: files over the bridge request, scripted."""

from typing import Any

import pytest
from reply_world import _world

from choirbus import attach
from choirbus.requests import RequestError


FILE_ID = "f" * 26


class Script:
    """The bridge's answers, in order (an Exception is raised, as `request` does);
    every request is recorded."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[tuple[str, dict[str, Any]]] = []
        self.timeouts: list[float | None] = []

    async def __call__(self, bus: Any, kind: str, payload: dict[str, Any] | None = None,
                       *, timeout: float | None = None, prefix: str | None = None) -> Any:
        self.asked.append((kind, dict(payload or {})))
        self.timeouts.append(timeout)
        if not self.answers:
            raise RequestError("the bridge did not answer")
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _copied(*ids: str, post_id: str = "c" * 26) -> dict[str, Any]:
    return {"post_id": post_id, "attached": list(ids), "refused": [], "pending": False}


def _world8(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    port, inner, fake = _world(monkeypatch)
    attach._pending.clear()
    return port, inner, fake
