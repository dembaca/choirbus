"""RT-6.52 steps 1a and 10b, #1379: a `chat-approvals` record (which approvals need a signature) on the trust
carrier. Only its format is built: the host drops it, and the follow records beside it count as before."""
from __future__ import annotations

import time

import pytest
from test_follow import BOB, HOME, _deliver, _now, _obj, _raw, world  # noqa: F401 — the pinned host, for every test here
from test_pinning import DAY, NOW, OWN_PHONE, OWNER, _chat_approvals_obj, _times

from choirbus import follow, trust


def test_a_chat_approvals_record_is_dropped_and_leaves_pins_and_follow_alone(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.52 step 10b, #1379: no host acts on a `chat-approvals` yet. A well signed one, a newer one, one
    signed by a key this host does not know (which suspends the home for a `follow`) and one of a later
    release's kind are dropped with a debug line each; a follow record before and after them counts."""
    monkeypatch.setattr(follow.time, "time", lambda: float(NOW + 60))
    before = trust.load()
    chats = [_raw(_chat_approvals_obj()), _raw(_chat_approvals_obj(default="later", **_times(NOW + 20))),
             _raw(_chat_approvals_obj(OWN_PHONE, **_times(NOW + 30)), OWN_PHONE),
             _raw(_chat_approvals_obj() | {"kind": "of-a-later-release"})]
    assert [follow.offer(raw, NOW + 60, sender=OWNER) for raw in chats] == [False] * 4
    subject = "trust.projekt-x.hu~owner"
    with caplog.at_level("DEBUG"):
        _deliver(_raw(_obj()), 1, pending=5, subject=subject)
        for seq, raw in enumerate(chats, start=2):
            _deliver(raw, seq, pending=6 - seq, subject=subject)
            assert set(follow._kept) == {HOME} and follow._suspended == {}
        assert _now()[0] is None                               # one more is to come
        _deliver(_raw(_obj(persons=[BOB], **_times(NOW + 10))), 6, subject=subject)
    assert _now()[0].persons == {BOB}  # type: ignore[union-attr]
    assert trust.load() == before
    dropped = [r for r in caplog.records if "no follow record dropped" in r.getMessage()]
    assert len(dropped) == 4 and not [r for r in caplog.records if r.levelno >= 30]


def test_a_chat_approvals_record_that_comes_last_ends_the_replay() -> None:
    """The carrier has caught up with the last record, of whatever kind: the follow before it counts."""
    _deliver(_raw(_obj(until=int(time.time()) + DAY, **_times(int(time.time()) - 60))), 1, pending=1)
    assert _now(now=int(time.time()))[0] is None
    _deliver(_raw(_chat_approvals_obj()), 2)
    assert _now(now=int(time.time()))[0] is not None
