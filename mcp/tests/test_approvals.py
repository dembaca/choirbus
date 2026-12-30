"""RT-6.56, ADR-022 points 3 to 5, #1047: a signed approval at the asking host. A software passkey signs as a
browser's would and a P-256 key stands for the session key; what the host refuses is each rule of point 5."""
from __future__ import annotations

import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from test_pinning import ANN_PC, NOW, ORIGIN, OWN, OWN_PHONE, OWNER, RP, Dev

from choirbus import approvals, keystore, signedobj, trust
from choirbus.signedobj import SignedObjectError as Refused
from choirbus.signedobj import b64u

SESSION = ec.generate_private_key(ec.SECP256R1())
SPKI = SESSION.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
CARD = hashlib.sha256(b"the card").hexdigest()
HOME = "projekt-x"


def _facts(cls: str = "effect", action: str = "merge", **kw: Any) -> approvals.AskFacts:
    base = dict(id=f"n1:{HOME}:4711", agent="agent-a", home=HOME, card=CARD, cls=cls, action=action,
                object="o/r#12", scope="PR 12", answers=("go", "no-go"))
    return approvals.AskFacts(**(base | kw))


def _obj(f: approvals.AskFacts, key: str, **kw: Any) -> dict[str, Any]:
    return {"v": 1, "kind": "signed-approval", "ask": f.id, "agent": f.agent, "card": f.card, "class": f.cls,
            "action": f.action, "object": f.object, "scope": f.scope, "answer": "go", "signer": OWNER, "key": key,
            "iat": NOW, "exp": NOW + 300, "nonce": b64u(bytes(range(16)))} | kw


def _cert(dev: Dev = OWN, **kw: Any) -> bytes:
    obj = {"v": 1, "kind": "session-key", "pub": b64u(SPKI), "signer": OWNER, "iat": NOW - 3600, "exp": NOW + 4 * 3600,
           "classes": ["effect"], "homes": [HOME], "nonce": b64u(bytes(16))} | kw
    return approvals.make_envelope(obj, {"assertion": dev.assertion(signedobj.canonical(obj))})


def _raw_sig(data: bytes) -> bytes:
    r, s = decode_dss_signature(SESSION.sign(data, ec.ECDSA(hashes.SHA256())))
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _effect(f: approvals.AskFacts | None = None, *, cert: bytes | None = None, sign: Any = None, **kw: Any) -> bytes:
    f = f or _facts()
    obj = _obj(f, kw.pop("key", approvals.key_id(SPKI)), **kw)
    raw = signedobj.canonical(obj)
    sig = (sign or _raw_sig)(raw)
    return approvals.make_envelope(obj, {"session_signature": b64u(sig), "certificate": b64u(cert or _cert())})


def _host(f: approvals.AskFacts | None = None, dev: Dev = OWN, **kw: Any) -> bytes:
    f = f or _facts("host", "install")
    obj = _obj(f, dev.cred, **kw)
    return approvals.make_envelope(obj, {"assertion": dev.assertion(signedobj.canonical(obj))})


def _state(*keys: Dev, approves: frozenset[str] | None = None, until: int = NOW + 60 * 86400) -> trust.State:
    pin = trust.Pin(OWNER, "owner", tuple(d.key for d in (keys or (OWN,))), until, NOW - 86400, approves)
    return trust.State(True, (pin,), RP, ORIGIN, MappingProxyType({}))


def _rule(raw: bytes, f: approvals.AskFacts, state: trust.State | None = None, now: int = NOW + 60, **kw: Any) -> str:
    with pytest.raises(Refused) as e:
        approvals.verify(raw, f, state or _state(), now, **kw)
    return e.value.rule


def test_an_effect_approval_signed_with_the_session_key_and_a_certificate_passes() -> None:
    got = approvals.verify(_effect(), _facts(), _state(), NOW + 60)
    assert (got.signer, got.answer, got.cls, got.ask) == (OWNER, "go", "effect", "n1:projekt-x:4711")


def test_a_host_approval_signed_by_a_fresh_passkey_gesture_passes_and_names_its_credential() -> None:
    f = _facts("host", "install")
    assert approvals.verify(_host(f), f, _state(), NOW + 60).cls == "host"
    f2 = _facts("host", "install")
    assert _rule(_host(f2, OWN_PHONE), f2, _state(OWN)) == "signer"                  # a key the host did not pin
    assert _rule(_host(f2), f2, _state(OWN, approves=frozenset())) == "signer"       # a pinned key that does not approve


def test_the_approval_binds_the_ask_the_card_and_the_typed_action() -> None:
    raw = _effect()
    for other in (_facts(card=hashlib.sha256(b"other").hexdigest()), _facts(action="push"), _facts(object="o/r#13"),
                  _facts(scope="PR 13")):
        assert _rule(raw, other) == "card"
    # #1881: another ask or another agent is a rule of its own, so a host tells people only of a card that moved
    for elsewhere in (_facts(id="n1:projekt-x:4712"), _facts(agent="agent-b")):
        assert _rule(raw, elsewhere) == "other-ask"
    assert _rule(raw, _facts(open=False)) == "ask" and _rule(raw, _facts(own=False)) == "ask"
    assert _rule(raw, _facts(answers=("yes", "no"))) == "answer"
    assert _rule(raw, _facts(cls="host", action="install")) == "card"                # a class cannot be changed


def test_the_time_is_the_hosts_own_and_a_future_iat_stretches_nothing() -> None:
    assert _rule(_effect(iat=NOW + 200, exp=NOW + 500), _facts(), now=NOW) == "iat-future"
    assert _rule(_effect(), _facts(), now=NOW + 301) == "expired"
    assert _rule(_effect(iat=NOW, exp=NOW + 601), _facts()) == "life"
    approvals.verify(_effect(iat=NOW + 50, exp=NOW + 650), _facts(), _state(), NOW + 10)  # within the skew: ok


def test_a_signer_that_is_not_pinned_or_whose_pin_ended_approves_nothing() -> None:
    assert _rule(_effect(signer="hu:ann"), _facts()) == "signer"
    assert _rule(_effect(), _facts(), _state(until=NOW + 10)) == "signer"
    assert _rule(_effect(), _facts(), trust.UNPINNED) == "not-pinned"


def test_a_certificate_is_the_signers_covers_the_class_and_home_and_lives_at_most_the_pinned_life() -> None:
    assert _rule(_effect(cert=_cert(signer="hu:ann")), _facts()) == "certificate"
    assert _rule(_effect(cert=_cert(homes=["other"])), _facts()) == "certificate"
    assert _rule(_effect(cert=_cert(exp=NOW + 30)), _facts(), now=NOW + 60) == "expired"
    assert _rule(_effect(cert=_cert(iat=NOW + 100, exp=NOW + 100 + 8 * 3600)), _facts(), now=NOW) == "iat-future"
    assert _rule(_effect(cert=_cert(exp=NOW + 2 * 3600)), _facts(), session_life=3600) == "life"
    with pytest.raises(Refused):                                                       # a certificate for a host class
        _cert(classes=["host"])
        approvals.verify(_effect(cert=_cert(classes=["host"])), _facts(), _state(), NOW + 60)


def test_the_certificate_is_certified_by_a_pinned_key_that_approves_and_by_the_asking_gesture() -> None:
    assert _rule(_effect(cert=_cert(ANN_PC)), _facts()) in ("signature", "client-data", "challenge", "origin", "rp-id")
    f = _facts()
    assert approvals.verify(_effect(f, cert=_cert(OWN_PHONE)), f, _state(OWN, OWN_PHONE), NOW + 60).cls == "effect"
    assert _rule(_effect(f, cert=_cert(OWN_PHONE)), f, _state(OWN, OWN_PHONE, approves=frozenset({OWN.cred}))) in (
        "signature", "challenge")                                                      # a key that does not approve certifies nothing


def test_the_session_keys_signature_is_a_raw_r_s_over_the_approvals_bytes() -> None:
    other = ec.generate_private_key(ec.SECP256R1())

    def wrong(data: bytes) -> bytes:
        r, s = decode_dss_signature(other.sign(data, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")

    assert _rule(_effect(sign=wrong), _facts()) == "session-signature"
    assert _rule(_effect(sign=lambda d: SESSION.sign(d, ec.ECDSA(hashes.SHA256()))), _facts()) == "session-signature"  # DER
    assert _rule(_effect(key="AAAA"), _facts()) in ("certificate", "key")                 # another key id than the certificate's


def test_the_envelope_carries_exactly_the_proofs_of_its_class() -> None:
    f = _facts("host", "install")
    obj = _obj(f, OWN.cred)
    raw = signedobj.canonical(obj)
    both = approvals.make_envelope(obj, {"assertion": OWN.assertion(raw), "session_signature": "AA"})
    assert _rule(both, f) == "proof"
    wrong_class = approvals.make_envelope(_obj(_facts(), approvals.key_id(SPKI)), {"assertion": OWN.assertion(raw)})
    assert _rule(wrong_class, _facts()) == "proof"
    assert _rule(b'{"v":1}', f) in ("envelope", "json", "not-canonical", "kind")


def test_an_approach_ask_and_an_action_off_the_list_are_no_signed_approval() -> None:
    for cls, action in (("approach", ""), ("effect", "install"), ("host", "merge")):
        with pytest.raises(Refused):
            signedobj.check_approval_object({**_obj(_facts(), "k"), "class": cls, "action": action})


def test_one_approval_approves_one_ask_once_across_restarts(tmp_path: Path) -> None:
    store = keystore.HostFile(tmp_path / "login")
    a, b = approvals.NonceStore(store), approvals.NonceStore(store)                   # a restart is a new object
    nonce = b64u(bytes(range(16)))
    assert a.claim(nonce, NOW + 300, NOW) is True
    assert b.claim(nonce, NOW + 300, NOW + 5) is False                                 # replayed
    assert b.claim(b64u(bytes(16)), NOW + 300, NOW + 5) is True
    later = NOW + 300 + signedobj.SKEW_SEC + 1
    assert a.claim(nonce, NOW + 300, later) is False                                   # its own time is over (#1653)
    assert a.claim(nonce, later + 300, later) is True                                  # forgotten after exp plus the skew
    (tmp_path / "login" / "approval_nonces").write_text("not json")
    assert a.claim("x", NOW + 300, NOW) is False                                       # fail closed


def test_the_session_key_certificate_life_is_at_most_eight_hours() -> None:
    with pytest.raises(Refused) as e:
        signedobj.check_approval_object({"v": 1, "kind": "session-key", "pub": b64u(SPKI), "signer": OWNER, "iat": NOW,
                                         "exp": NOW + 8 * 3600 + 1, "classes": ["effect"], "homes": [HOME],
                                         "nonce": b64u(bytes(16))})
    assert e.value.rule == "life"


def test_two_sessions_of_one_host_never_both_spend_a_nonce(tmp_path: Path) -> None:
    """The review of #1113: the sessions of a host share one store; the claim is under a file lock."""
    import threading
    store = keystore.HostFile(tmp_path / "login")
    results: list[bool] = []

    def claim() -> None:
        results.append(approvals.NonceStore(store).claim("same", NOW + 300, NOW))

    threads = [threading.Thread(target=claim) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(True) == 1 and results.count(False) == 7
