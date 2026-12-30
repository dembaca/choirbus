"""RT-6.14 step 8 (#1787): what the hosts of 0.130.0 to 0.132.0 make of an `ANSWER`. Without the fyi intent it is
a plain reply to them: their coordinator wakes, and so do the others in the thread; with it, an fyi post.

Each host's own `a2a`, `channel` and `tasks`, loaded from the release tag (older_hosts.py), read what today's
server sends. Without the tags PROVEN stands in, the digest of what is sent: a tag's code never changes, so the
proof holds while that does.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest
from older_hosts import check_proven, older

from choirbus import a2a, channel, tasks

TEST = "mcp/tests/test_answer_older_hosts.py"
TODAY = {"a2a": a2a, "channel": channel, "tasks": tasks}
PROVEN = {"the ANSWERs sent": "9333d21803ef2810082477bbe3066acc5061ccfad6470e422bd79e812637dcd5"}


def _sent(text: str, to_crown: bool) -> dict[str, Any]:
    message = a2a.styled(a2a.lead(text, a2a.ANSWER))
    return {"message": message, "root_id": "r" * 26, "props": {"a2a": a2a.annotate(message, to_crown=to_crown)}}


SENT = {"to crown": _sent("half done", True), "fyi": _sent("half done", False),
        "own name": _sent("I'm @agent-peer, not mine", True)}


def _digests() -> dict[str, str]:
    return {"the ANSWERs sent": hashlib.sha256(json.dumps(SENT, sort_keys=True).encode()).hexdigest()}


# coordinator, in the thread -> why it wakes
@pytest.mark.parametrize(("what", "crown", "thread"), [
    ("to crown", "crown", "addressed"),
    ("fyi", "", ""),
    # they count any agent's name, its author's too, as in a plain reply: their coordinator does not wake
    ("own name", "", "addressed"),
])
@pytest.mark.parametrize("host", ["v0.130.0", "v0.131.0", "v0.132.0"])
def test_an_older_host_reads_an_answer_as_a_plain_reply_or_an_fyi(host: str, what: str, crown: str, thread: str,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = older(host, TODAY, PROVEN, _digests, monkeypatch, TEST)
    monkeypatch.setattr(mods["tasks"], "_known", frozenset({"agent-peer", "agent-other"}))
    post = SENT[what]
    assert mods["a2a"].kind_of(post) == "ANSWER"
    intent = mods["a2a"].intent_of(post)
    assert intent == ("fyi" if what == "fyi" else None)
    # their item: no mark of today's (answers_person, names_itself)
    item = {"kind": "watched_channel", "from_agent": True, "post": post} | ({"intent": intent} if intent else {})
    wake = mods["channel"].wake_reason
    assert wake(item, coordinator=True, in_my_thread=False) == crown
    assert wake(item, coordinator=False, in_my_thread=True) == thread
    plain = {"kind": "watched_channel", "from_agent": True, "post": post | {"message": "I'm @agent-peer, not mine"}}
    if what == "own name":
        assert wake(plain, coordinator=True, in_my_thread=False) == crown
    check_proven(from_tag, _digests, PROVEN)
