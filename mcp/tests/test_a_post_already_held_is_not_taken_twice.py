"""A post the store already holds as decided is not taken a second time (RT-6.63 step 5, #1753): the second
`hold` of the same post answers True too — its ask may go out — and the store keeps one entry, not two. Reached
through `hold` alone, so a refactoring of the store's write keeps it as the witness that the answer did not change."""

# ruff: noqa: F811 - the fixtures are imported by name

from __future__ import annotations

import dataclasses
import time

from test_foreigngate import HOME, gatehost  # noqa: F401 — the pinned host, its store under tmp_path
from test_foreignrequests_judge import host  # noqa: F401 — what the gate host is built on
from test_follow import world  # noqa: F401 — the pinned host they both stand on

from choirbus import foreignentry, foreignhandover, foreignhold

AGENT, ANCHOR = "nats-bot-of-a", "alice"


def _held() -> foreignentry.Held:
    return foreignentry.Held(
        post="p1",
        root="",
        channel="c1",
        kind="mention",
        source="person",
        who=ANCHOR,
        anchor=ANCHOR,
        home=HOME,
        agent=AGENT,
        at=int(time.time()),
        post_at=512,
    )


def test_a_post_already_held_as_decided_is_taken_once(gatehost: object) -> None:  # noqa: F811
    """The second `hold` answers True — its ask may go out — and replaces nothing: the entry it had stays. Another
    `Held` for the same post is what makes that visible: with the identical one, a `hold` that wrote anyway would
    keep the same entry and nothing would show."""
    first = _held()
    assert foreignhold.hold(first) is True
    second = dataclasses.replace(first, who="bob", wants_ask=True)
    assert foreignhold.hold(second) is True
    kept = foreignhold.held_for(AGENT)
    assert list(kept) == ["p1"] and kept["p1"] == first


def test_an_entry_handed_on_is_taken_again_only_by_its_own_hand_on(
    gatehost: object,
) -> None:  # noqa: F811
    held = _held()
    assert foreignhold.wait(held) is True
    assert foreignhandover.settle(held.key, later=True) and foreignhandover.out_for(
        AGENT
    )
    assert foreignhold.load().held[held.key].out is True
    assert foreignhold.hold(held) is False
    assert foreignhold.hold(held, handed_on=True) is True
