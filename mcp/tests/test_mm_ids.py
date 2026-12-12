"""Ids and names an agent or a hook passes are checked before they reach a path or a record's URL
(#81): a bad one is refused."""

from __future__ import annotations


import pytest

from choirbus.ids import InvalidId, mm_id, mm_name

ME = "m" * 26
BAD = ["../users/me", "abc", "%2e%2e", "a" * 12 + "/" + "b" * 13, "A" * 26, "a" * 25 + "\n", ""]


def test_ids_and_names():
    assert mm_id("a1" * 13, "post") == "a1" * 13
    for bad in BAD:
        with pytest.raises(InvalidId, match="invalid post id"):
            mm_id(bad, "post")
    for good in ("ai-agents", "agents-stats", "agent.x_1", f"{ME}__{'n' * 26}", "Town-Square"):
        assert mm_name(good, "channel") == good
    for bad in ("..", "a/b", "a..b", "a?b", "a#b", "a%2f", "a b", "-x", "", "x" * 65):
        with pytest.raises(InvalidId, match="invalid channel name"):
            mm_name(bad, "channel")


