"""An entry the store never took lives in this session alone (`only_here`): a later process reads none of it, so a
post handed over for it is not brought back by the entry (`entry_owes`, RT-6.63 step 7, #1753)."""

# ruff: noqa: F811 — the fixtures are imported by name

from __future__ import annotations

import dataclasses
import time
from types import SimpleNamespace

from test_foreigngate import gatehost  # noqa: F401 — the store under tmp_path, which took the entry
from test_foreignrequests_judge import host  # noqa: F401 — what the gate host is built on
from test_follow import world  # noqa: F401 — the pinned host they both stand on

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


def test_an_entry_a_store_took_is_brought_back(gatehost: object) -> None:  # noqa: F811
    """An entry the store holds is no session's own: the post it hands over is brought back, so the entry is held
    first — otherwise `only_here` would answer False for an empty session and say nothing."""
    post = SimpleNamespace(id="p1")
    at = int(time.time())  # a held entry lapses after HELD_SEC: this one is being handed over now
    assert foreignhold.hold(dataclasses.replace(_held(), at=at)) is True
    assert foreignhold.load().held[WORD].post == "p1"
    assert foreignhold.only_here(WORD) is False
    assert foreignsweep.entry_owes(WORD, post) is True
