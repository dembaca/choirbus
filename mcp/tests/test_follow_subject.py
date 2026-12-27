"""RT-6.54 step 3: a follow record counts only from its signer's own subject of the trust carrier."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from choirbus import follow, unsigned

from test_follow import ALICE, BOB, HOME, _deliver, _keep, _now, _obj, _raw, world  # noqa: F401 — the pinned host
from test_pinning import NOW, OWN_PHONE, OWNER, _times

OWN_SUBJECT = "trust.projekt-x.hu~owner"
OTHERS = ("trust.projekt-x.ann~lee", "trust.projekt-x.-", "trust.projekt-x.Ann")   # another anchor's, and no anchor


@pytest.mark.parametrize("sender", [ALICE, BOB, ""])
def test_only_the_signers_own_subject_brings_a_follow(sender: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO", logger=follow.log.name):
        assert _keep(_obj(), sender=sender) is True          # a follow record: no other reader's
        assert _keep(_obj(), sender=sender) is True
    assert follow._kept == {} and _now()[0] is None
    said = [r for r in caplog.records if "own subject" in r.getMessage()]
    assert len(said) == 1 and said[0].getMessage().endswith(f"(from {sender or 'nobody'})")   # once per record
    _keep(_obj(), sender=OWNER)
    assert _now()[0] is not None


@pytest.mark.parametrize("sender", [ALICE, ""])
def test_a_record_from_elsewhere_replaces_none_and_lifts_no_suspension(sender: str) -> None:
    _keep(_obj())
    _keep(_obj(persons=[ALICE, BOB], **_times(NOW + 10)), sender=sender)
    assert _now()[0].persons == {ALICE}  # type: ignore[union-attr]
    _keep(_obj(persons=[], signer_key=OWN_PHONE.cred, **_times(NOW + 20)), OWN_PHONE)   # a key not pinned here
    assert _now()[1].startswith("suspended:")
    again = _obj(**_times(NOW + 30))
    _keep(again, sender=sender)
    assert _now()[1].startswith("suspended:")
    _keep(again)
    assert _now()[0] is not None


@pytest.mark.parametrize("subject", OTHERS)
def test_the_carriers_handler_keeps_a_follow_by_its_subject(subject: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Through `NatsBus._on_trust_msg`: the subject is the server's word on who published, the record its signer's."""
    monkeypatch.setattr(follow, "time", SimpleNamespace(time=lambda: float(NOW + 60)))
    raw = _raw(_obj())
    _deliver(raw, 1, subject=subject)
    assert follow._kept == {} and _now()[0] is None
    _deliver(raw, 2, subject=OWN_SUBJECT)
    assert set(follow._kept) == {HOME} and _now()[0] is not None


@pytest.mark.parametrize("subject", OTHERS)
def test_a_signed_record_from_elsewhere_says_nothing_about_this_hosts_owner(
        subject: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.64: "a signed one came" is said by the own login's subject alone."""
    monkeypatch.setattr(unsigned.ownerkeys, "_login", lambda: OWNER)
    _deliver(_raw(_obj()), 1, subject=subject)
    assert not unsigned.has_signed(unsigned.FOLLOW)
    _deliver(_raw(_obj()), 2, subject=OWN_SUBJECT)
    assert unsigned.has_signed(unsigned.FOLLOW)
