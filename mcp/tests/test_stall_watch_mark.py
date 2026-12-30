"""RT-6.62 step 9: a watch mark's number (props `<prefix>watch`, `<item>#<n>`) counts only as a short run of
decimal digits; anything else (a superscript digit, a long number) is no mark, and the watch's look goes on."""

from __future__ import annotations

from typing import Any

import pytest

from choirbus import a2a, stall
from choirbus.model import Post


def _mark(n: str) -> Post:
    return Post(id="n1:home:7", channel_id="home", user_id="a" * 25, create_at=5_000,
                props={f"{a2a.user_prefix()}watch": f"n1:home:3#{n}"})


@pytest.mark.parametrize("n", ["²", "١", "1234", ""])
def test_a_mark_whose_number_is_no_short_decimal_counts_nothing(monkeypatch: pytest.MonkeyPatch, n: str) -> None:
    monkeypatch.setattr(stall, "_marker", lambda *_a, **_k: True)
    client: Any = None
    assert stall._reminders(client, [_mark(n)]) == {}


def test_a_mark_with_a_short_decimal_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stall, "_marker", lambda *_a, **_k: True)
    client: Any = None
    assert stall._reminders(client, [_mark("12")]) == {"n1:home:3": (12, 5_000)}
