"""The Agents page grouped by version (#1409, RT-6.43 step 11): oldest first by number, the
agents that state none on top, and the note on groups behind the verified pinned release."""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from console_server import groups
from console_server.app import Console


def _card(name: str, version: str) -> dict[str, Any]:
    return {"name": name, "version": version, "state": "idle", "home": "~a", "guests": []}


def _answer(by: str = "version") -> dict[str, Any]:
    cards = [_card("e", "0.131.0"), _card("a", "0.99.0"), _card("b", ""),
             _card("c", "0.131.0-dev"), _card("d", "0.130.0"), _card("f", "0.132.0")]
    # an ask for the operator does not move a group out of the version order
    asks = [{"by": "f", "end": "open", "for_me": True}]
    return groups.groups(cards, asks, [], by=by, scope="everyone", own=[], own_or_trusted=[])


def test_oldest_first_by_number_unknown_on_top() -> None:
    got = _answer()["groups"]
    assert [g["label"] for g in got] == [
        "Version unknown", "v0.99.0", "v0.130.0", "v0.131.0-dev", "v0.131.0", "v0.132.0"]
    assert got[0]["agents"] == ["b"]


def test_older_groups_name_the_pinned_release() -> None:
    answer = _answer()
    groups.note_older(answer, "v0.131.0")
    assert {g["key"]: g.get("olderThan") for g in answer["groups"]} == {
        "": None, "0.99.0": "v0.131.0", "0.130.0": "v0.131.0", "0.131.0-dev": "v0.131.0",
        "0.131.0": None, "0.132.0": None}


@pytest.mark.parametrize("by,release", [("version", None), ("home", "v0.131.0")])
def test_no_note_without_a_pin_or_in_another_grouping(by: str, release: str | None) -> None:
    answer = _answer(by)
    groups.note_older(answer, release)
    assert not any("olderThan" in g for g in answer["groups"])


@pytest.mark.parametrize("verified", [True, False])
def test_the_route_notes_only_a_verified_pin(verified: bool) -> None:
    console = SimpleNamespace(pin=SimpleNamespace(verified=verified, tag="v0.131.0"))
    view = SimpleNamespace(groups=lambda by, scope: _answer(by))
    got = Console._listed(console, view, "/v1/groups", "version", "everyone")  # type: ignore[arg-type]
    assert ("olderThan" in json.dumps(got)) is verified
