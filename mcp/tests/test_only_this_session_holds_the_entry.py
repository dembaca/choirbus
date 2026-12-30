"""An entry the store never took lives in this session alone (`only_here`): a later process reads none of it, so a
post handed over for it is not brought back by the entry (`entry_owes`, RT-6.63 step 7, #1753)."""

from __future__ import annotations

from types import SimpleNamespace

from choirbus import foreignentry, foreignhold, foreignsweep

HOME, AGENT, ANCHOR = "harbor", "nats-bot-of-a", "alice"
WORD = foreignentry.key(AGENT, "p1")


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
        at=1_700_000_000,
    )


def test_an_entry_only_this_session_holds_is_not_brought_back() -> None:
    post = SimpleNamespace(id="p1")
    foreignhold._local.held[WORD] = _held()
    try:
        assert foreignhold.only_here(WORD) is True
        assert foreignsweep.entry_owes(WORD, post) is False
    finally:
        foreignhold._local.held.pop(WORD, None)


def test_an_entry_a_store_took_is_brought_back() -> None:
    post = SimpleNamespace(id="p1")
    assert foreignhold.only_here(WORD) is False
    assert foreignsweep.entry_owes(WORD, post) is True
