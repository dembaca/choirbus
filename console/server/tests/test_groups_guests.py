"""A guest member on the agents list's home grouping (RT-6.43 step 11): an agent that
visits a channel beside its home is listed under that channel too, never counted there."""
from __future__ import annotations

from typing import Any

from console_server import groups


def _card(name: str, home: str, guests: list[str], state: str = "listening") -> dict[str, Any]:
    return {"name": name, "home": home, "guests": guests, "state": state, "project": "",
            "for": "dion"}


def _by_home(cards: list[dict[str, Any]], by: str = "home") -> dict[str, dict[str, Any]]:
    doc = groups.groups(cards, [], [], by=by, scope="everyone", own=set(), own_or_trusted=set())
    return {g["key"]: g for g in doc["groups"]}


def test_a_guest_is_listed_under_each_guest_channel_and_counted_only_at_home() -> None:
    cards = [_card("a", "~web", ["~ops", "~pay"]), _card("b", "~ops", []),
             _card("c", "~web", [], "working")]
    g = _by_home(cards)
    assert g["~web"]["agents"] == ["a", "c"] and g["~web"]["guests"] == []
    assert g["~ops"]["agents"] == ["b"] and g["~ops"]["guests"] == ["a"]
    assert g["~ops"]["total"] == 1 and g["~web"]["total"] == 2 and g["~web"]["working"] == 1
    # a channel no agent calls home still shows its guest, with no agents of its own
    assert g["~pay"]["agents"] == [] and g["~pay"]["guests"] == ["a"] and g["~pay"]["total"] == 0
    assert g["~pay"]["reachable"] == 0


def test_the_other_groupings_and_the_scope_leave_guests_out() -> None:
    cards = [_card("a", "~web", ["~ops"]), _card("b", "~ops", [])]
    for by in ("repo", "owner", "status", "none"):
        assert all("guests" not in g for g in _by_home(cards, by).values()), by
    doc = groups.groups(cards, [], [], by="home", scope="mine", own={"b"}, own_or_trusted={"b"})
    # a is out of the scope: it is no guest of ~ops there
    assert [(g["key"], g["guests"]) for g in doc["groups"]] == [("~ops", [])]
    assert doc["glance"]["flock"]["total"] == 2
