"""A post the store already holds as decided is not taken a second time (RT-6.63 step 5, #1753): the write answers
True, so the ask may go out; an entry handed on (`out`) is taken again only by its own hand-on (`handed_on`)."""

from __future__ import annotations

from typing import Any

from choirbus import foreignentry, foreignform, foreignhold

HOME, AGENT, ANCHOR = "harbor", "nats-bot-of-a", "alice"


def _held(**kw: Any) -> foreignentry.Held:
    base: dict[str, Any] = {
        "post": "p1",
        "root": "",
        "channel": "c1",
        "kind": "mention",
        "source": "person",
        "who": ANCHOR,
        "anchor": ANCHOR,
        "home": HOME,
        "agent": AGENT,
        "at": 1_700_000_000,
    }
    return foreignentry.Held(**{**base, **kw})


def test_a_post_already_held_as_decided_is_not_taken_twice() -> None:
    state, held = foreignform._State({}, {}), _held()
    state.held[held.key] = held
    assert foreignhold._take(state, held, False) is True


def test_an_entry_handed_on_is_taken_again_only_by_its_own_hand_on() -> None:
    state, held = foreignform._State({}, {}), _held(out=True)
    state.held[held.key] = held
    assert foreignhold._take(state, held, False) is False
    assert foreignhold._take(state, held, True) is True
