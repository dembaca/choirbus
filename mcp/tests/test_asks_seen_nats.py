"""RT-6.11 steps 3 and 8 (#1653): the asks file's `SEEN` lines for an ask over NATS. "Handed over" is the
reaction's or console answer's key in `SEEN`; the inbox tells no such one again, in any process."""
from __future__ import annotations

import time

import pytest
from fakes import older_host_seen
from test_console_answer import ASK_ID
from test_nats_port import ME

from choirbus import asks
from choirbus.nats_port import person_id

OWNER = "dembaca"


def _key() -> str:
    return asks.seen_key(ASK_ID, person_id(OWNER), "+1") + "@900"


def test_a_seen_line_is_kept_for_a_nats_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 8, #1653: "handed over" is the answer's key in the asks file's SEEN. A NATS ask's id holds
    colons itself (`n1:<home>:<seq>`); the key is matched by the whole id, and goes with the ask."""
    for pid in (ASK_ID, "n1:home:7", "a" * 26):
        asks.add(ME, pid, OWNER, pid, title="t", answers=["go", "no-go"], at=time.time())
    key, chat = _key(), asks.seen_key("a" * 26, "u" * 26, "+1")
    older_host_seen(ME, key)
    older_host_seen(ME, chat)
    older_host_seen(ME, asks.seen_key("n1:home:78", person_id(OWNER), "+1"))  # no open ask: not kept
    assert asks.was_seen(ME, key) and asks.was_seen(ME, chat)
    asks.resolve(ME, "n1:home:7")  # the next write of the file
    assert asks._read(ME)[1] == {key, chat}
    assert asks.was_seen(ME, key)  # n1:home:7 is no prefix of n1:home:77
    asks.resolve(ME, ASK_ID)
    assert not asks.was_seen(ME, key) and asks.was_seen(ME, chat)
