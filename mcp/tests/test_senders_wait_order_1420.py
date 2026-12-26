"""#1420 (RT-6.63): what a wait for an unread sender holds back. The inbox reads posts one at a
time, so the posts behind a waiting one wait with it, whoever sent them; their order stays."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from test_foreign_unattested import STRANGER, Process, asked, start  # noqa: F401 — fixtures
from test_natsbus import until

from choirbus import nats_port

UNREAD = "agent-" + "z" * 26  # no record of it is ever read; STRANGER's are
WAIT = 1.0


async def test_a_post_waiting_for_its_sender_holds_the_posts_behind_it_in_their_order(
        start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(nats_port, "SENDER_WAIT_SEC", WAIT)
    p, now = start(), time.time()
    await p.replayed(now)  # this session's attestation and STRANGER's
    monkeypatch.setattr(p.bus, "synced_for", lambda: None)  # presence not read through
    await p.inbox.ensure_connected()

    began = time.monotonic()
    posts = [await p.dm(seq, now + seq, sender) for seq, sender in ((1, UNREAD), (2, STRANGER), (3, UNREAD), (4, STRANGER))]
    await until(lambda: bool(p.reached()), timeout=10, what="a post")
    first = time.monotonic() - began
    await until(lambda: len(p.reached()) == 4, timeout=10, what="all four posts")

    assert p.reached() == posts  # per sender and overall: the order they came in
    assert first >= WAIT * 0.9  # STRANGER's post, its sender known, did not get ahead of the unread sender


async def test_many_unread_senders_in_a_row_hold_the_inbox_for_one_wait_not_one_each(
        start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(nats_port, "SENDER_WAIT_SEC", WAIT)
    p, now = start(), time.time()
    await p.replayed(now)
    monkeypatch.setattr(p.bus, "synced_for", lambda: None)
    await p.inbox.ensure_connected()

    began = time.monotonic()
    posts = [await p.dm(seq, now + seq, "agent-" + letter * 26) for seq, letter in enumerate("cdefgh", 1)]
    await until(lambda: len(p.reached()) == len(posts), timeout=len(posts) * WAIT + 5, what="all posts")
    took = time.monotonic() - began

    assert p.reached() == posts
    assert WAIT * 0.9 <= took < WAIT * 2  # one wait each would be six
