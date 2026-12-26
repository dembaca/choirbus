"""RT-6.52 step 10c (#1603): the console may publish one signed record a second time when its connection failed
under the first. The host takes it once: the same bytes again change nothing."""
from __future__ import annotations

import pytest
from test_follow import NOW, OWNER, _deliver, _now, _obj, _raw, world  # noqa: F401 — the pinned host
from test_pinning import _chat_approvals_obj, _times

from choirbus import approvallevel, follow, foreignrecord, natsbus


def _foreign() -> dict:
    return {"v": 1, "kind": "foreign-requests", "signer": OWNER, "signer_key": _chat_approvals_obj()["signer_key"],
            "default": "none", "homes": [], "until": NOW + 3600, **_times()}


def _state() -> tuple:
    return ({k: repr(v) for k, v in follow._kept.items()}, {k: set(v) for k, v in approvallevel._kept.items()},
            {k: set(v) for k, v in foreignrecord._kept.items()}, _now()[0])


def test_a_record_delivered_twice_changes_nothing(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(follow.time, "time", lambda: float(NOW + 60))
    monkeypatch.setattr(natsbus, "owner_of_token", lambda _t: OWNER)  # the pinned owner published them
    subject = "trust.projekt-x.owner"
    records = [_raw(_obj()), _raw(_chat_approvals_obj()), _raw(_foreign())]
    for seq, raw in enumerate(records, start=1):
        _deliver(raw, seq, subject=subject)
    once = _state()
    assert all(once[:3]) and once[3] is not None           # all three were taken
    caplog.clear()
    with caplog.at_level("INFO"):
        for seq, raw in enumerate(records, start=4):
            _deliver(raw, seq, subject=subject)
    assert _state() == once and caplog.records == []
