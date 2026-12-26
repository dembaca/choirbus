"""ADR-022's amendment of 2026-12-23, points 2, 3, 8 and 9 (#1380): a signed permission verdict at the host, beside
the shared vectors (test_approval_vectors.py): what a vector cannot hold, which is the host's own record of the
prompt, the pins, the order of the checks, the nonce and the border to the signed approval of an ask (RT-6.56)."""
from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_pinning import ANN, ANN_PC, NOW, ORIGIN, OWN, OWN_PHONE, OWNER, RP, Dev

from choirbus import approvals, keystore, signedobj, trust
from choirbus.signedobj import SignedObjectError as Refused
from choirbus.signedobj import b64u

SALT = bytes(range(16))
DIGEST = signedobj.prompt_digest(SALT, "ls", "Lists the files")
PROMPT = approvals.OpenPrompt(home="projekt-x", agent="agent-a", request="abcde", tool="Bash", digest=DIGEST, offered=True,
                              to=OWNER, owner=OWNER)
GOOD = {"v": 1, "kind": "signed-verdict", "home": "projekt-x", "agent": "agent-a", "request": "abcde", "tool": "Bash",
        "digest": DIGEST, "class": "host", "behavior": "allow", "signer": OWNER, "key": OWN.cred, "iat": NOW,
        "exp": NOW + 600, "nonce": b64u(SALT)}
APPROVAL = {"v": 1, "kind": "signed-approval", "ask": "n1:projekt-x:1", "agent": "agent-a", "card": DIGEST, "class": "host",
            "action": "install", "object": "", "scope": "", "answer": "allow", "signer": OWNER, "key": OWN.cred, "iat": NOW,
            "exp": NOW + 600, "nonce": b64u(SALT)}
ASK = approvals.AskFacts(id="n1:projekt-x:1", agent="agent-a", home="projekt-x", card=DIGEST, cls="host", action="install",
                         object="", scope="", answers=("allow",))


def _signed(obj: dict[str, Any], dev: Dev = OWN, **how: Any) -> bytes:
    return approvals.make_envelope(obj, {"assertion": dev.assertion(signedobj.canonical(obj), **how)})


def _state(*keys: Dev, approves: frozenset[str] | None = None, until: int = NOW + 86400) -> trust.State:
    pin = trust.Pin(OWNER, "owner", tuple(d.key for d in (keys or (OWN,))), until, NOW - 86400, approves)
    return trust.State(True, (pin,), RP, ORIGIN, MappingProxyType({}))


Judge = Callable[..., approvals.VerifiedVerdict]


@pytest.fixture
def judge(tmp_path: Path) -> Judge:
    """verify_verdict with a store of the test's own; every argument can be another."""
    def run(raw: bytes | None = None, prompt: approvals.OpenPrompt | None = PROMPT, *, sender: str = OWNER,
            state: trust.State | None = None, now: int = NOW + 60) -> approvals.VerifiedVerdict:
        nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))  # a new object each time, as after a restart
        return approvals.verify_verdict(raw or _signed(GOOD), prompt, sender, state or _state(), now, nonces)
    return run


def _rule(fn: Callable[..., Any], *args: Any, **kw: Any) -> str:
    with pytest.raises(Refused) as e:
        fn(*args, **kw)
    return e.value.rule


# --- the prompt ----------------------------------------------------------------------------------

def test_a_verdict_counts_only_for_a_prompt_open_here_whole_and_offered(judge: Judge) -> None:
    assert _rule(judge, prompt=None) == "prompt"
    assert _rule(judge, prompt=replace(PROMPT, offered=False)) == "not-offered"
    assert judge() == approvals.VerifiedVerdict(OWNER, "abcde", OWN.cred)  # and the refused ones spent nothing


@pytest.mark.parametrize("other", [{"home": "projekt-y"}, {"agent": "agent-b"}, {"request": "abcdf"}, {"tool": "Write"},
                                   {"digest": signedobj.prompt_digest(SALT, "lsL", "ists the files")}, {"digest": ""}],
                         ids=lambda o: next(iter(o)))
def test_each_field_is_the_hosts_own(judge: Judge, other: dict[str, str]) -> None:
    assert _rule(judge, prompt=replace(PROMPT, **other)) == "prompt"


# --- the signer ----------------------------------------------------------------------------------

def test_the_signer_is_the_sender_the_attested_owner_and_the_person_asked_in_one(judge: Judge) -> None:
    assert _rule(judge, sender=ANN) == "signer"
    assert _rule(judge, prompt=replace(PROMPT, owner=ANN)) == "signer"
    assert _rule(judge, prompt=replace(PROMPT, to=ANN)) == "signer"
    for nobody in ("", OWNER.upper()):  # no attested owner; another spelling is another anchor
        assert _rule(judge, prompt=replace(PROMPT, owner=nobody)) == "signer"
    # another person's verdict on their own subject for their own prompt: this host pinned them never
    theirs = _signed(GOOD | {"signer": ANN, "key": ANN_PC.cred}, ANN_PC)
    assert _rule(judge, theirs, replace(PROMPT, owner=ANN, to=ANN), sender=ANN) == "signer"


def test_the_pin_is_usable_and_live(judge: Judge) -> None:
    assert _rule(judge, state=trust.UNPINNED) == "not-pinned"
    assert _rule(judge, state=replace(_state(), problem="the key list is not read yet")) == "not-pinned"
    assert _rule(judge, state=_state(until=NOW + 60)) == "signer"


# --- the assertion -------------------------------------------------------------------------------

def test_the_key_is_a_pinned_one_that_approves_and_signed_these_bytes(judge: Judge) -> None:
    both, first = (OWN, OWN_PHONE), frozenset({OWN.cred})
    phone = _signed(GOOD | {"key": OWN_PHONE.cred}, OWN_PHONE)
    assert _rule(judge, phone) == "signer"  # not pinned
    assert _rule(judge, phone, state=_state(*both, approves=first)) == "signer"  # pinned, does not approve
    assert _rule(judge, _signed(GOOD, OWN_PHONE), state=_state(*both)) == "signature"  # names the other pinned key
    other = {"assertion": OWN.assertion(signedobj.canonical(GOOD | {"request": "zzzzz"}))}
    assert _rule(judge, approvals.make_envelope(GOOD, other)) == "challenge"  # a gesture for another prompt
    assert _rule(judge, _signed(GOOD, origin="https://console.example.net")) == "origin"
    assert _rule(judge, _signed(GOOD, flags=0x04)) == "presence"
    assert _rule(judge, _signed(GOOD, flags=0x01)) == "user-verification"
    assert judge(phone, state=_state(*both)).key == OWN_PHONE.cred


# --- the format and the time ---------------------------------------------------------------------

@pytest.mark.parametrize("key", sorted(GOOD))
def test_every_key_is_needed(judge: Judge, key: str) -> None:
    assert _rule(judge, _signed({k: v for k, v in GOOD.items() if k != key})) in ("schema", "version", "kind")


@pytest.mark.parametrize(("change", "rule"), [
    ({"v": 2}, "version"), ({"class": "effect"}, "schema"), ({"behavior": "deny"}, "schema"),
    ({"request": "ABCDE"}, "schema"), ({"request": "abcde\n"}, "schema"), ({"tool": "Bаsh"}, "schema"),  # a Cyrillic letter
    ({"tool": ""}, "schema"), ({"tool": "x" * 129}, "schema"), ({"digest": DIGEST.upper()}, "schema"),
    ({"nonce": b64u(bytes(15))}, "schema"), ({"exp": NOW}, "life"), ({"exp": NOW + 601}, "life")])
def test_a_value_the_kind_does_not_have_is_refused(judge: Judge, change: dict[str, Any], rule: str) -> None:
    assert _rule(judge, _signed(GOOD | change)) == rule


def test_the_time_is_the_hosts_own_with_a_minute_of_skew_for_iat_alone(judge: Judge) -> None:
    assert _rule(judge, now=NOW - 61) == "iat-future"
    assert _rule(judge, now=NOW + 600) == "expired"
    assert judge(now=NOW - 60).request == "abcde"
    assert judge(_signed(GOOD | {"nonce": b64u(bytes(16))}), now=NOW + 599).request == "abcde"


# --- once ----------------------------------------------------------------------------------------

def test_a_verdict_counts_once_across_restarts_and_shares_its_nonces_with_the_approvals(judge: Judge, tmp_path: Path) -> None:
    judge()
    assert _rule(judge) == "nonce"
    store = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
    assert store.claim(str(GOOD["nonce"]), NOW + 600, NOW + 60) is False  # nor for an approval of an ask
    spent = b64u(bytes(16))
    assert store.claim(spent, NOW + 600, NOW + 60) is True
    assert _rule(judge, _signed(GOOD | {"nonce": spent})) == "nonce"  # nor the other way round


def test_a_store_that_cannot_be_read_refuses(judge: Judge, tmp_path: Path) -> None:
    judge()
    (tmp_path / "login" / approvals.NONCES_ENTRY).write_text("not json")
    assert _rule(judge, _signed(GOOD | {"nonce": b64u(bytes(16))})) == "nonce"


def test_the_checks_run_in_the_order_of_point_8(judge: Judge) -> None:
    """Everything is wrong at once; each step puts the check named before right, and the next one speaks."""
    judge()  # its nonce is spent
    obj = GOOD | {"iat": NOW - 700, "exp": NOW - 200, "note": "x"}
    prompt, sender, how = replace(PROMPT, tool="Write", offered=False), ANN, {"origin": "https://console.example.net"}
    state = trust.UNPINNED
    seen = [_rule(judge, _signed(obj, **how), prompt, sender=sender, state=state)]
    del obj["note"]
    seen.append(_rule(judge, _signed(obj, **how), prompt, sender=sender, state=state))
    prompt = replace(prompt, tool="Bash")
    seen.append(_rule(judge, _signed(obj, **how), prompt, sender=sender, state=state))
    prompt = PROMPT
    seen.append(_rule(judge, _signed(obj, **how), prompt, sender=sender, state=state))
    seen.append(_rule(judge, _signed(GOOD, **how), prompt, sender=sender, state=state))
    seen.append(_rule(judge, _signed(GOOD, **how), prompt, state=state))
    seen.append(_rule(judge, _signed(GOOD, **how), prompt))
    seen.append(_rule(judge, _signed(GOOD), prompt))
    assert seen == ["schema", "prompt", "not-offered", "expired", "signer", "not-pinned", "origin", "nonce"]


# --- a verdict is no approval, an approval no verdict --------------------------------------------

def test_a_verdict_never_passes_as_the_approval_of_an_ask() -> None:
    assert approvals.verify(_signed(APPROVAL), ASK, _state(), NOW + 60).answer == "allow"  # the same key, class and times
    assert _rule(approvals.verify, _signed(GOOD), ASK, _state(), NOW + 60) == "kind"
    renamed = approvals.make_envelope(GOOD | {"kind": "signed-approval"}, {"assertion": OWN.assertion(signedobj.canonical(GOOD))})
    assert _rule(approvals.verify, renamed, ASK, _state(), NOW + 60) == "schema"
    # an approval that carries the gesture made for a verdict
    lent = approvals.make_envelope(APPROVAL, {"assertion": OWN.assertion(signedobj.canonical(GOOD))})
    assert _rule(approvals.verify, lent, ASK, _state(), NOW + 60) == "challenge"


def test_an_approval_never_passes_as_a_verdict(judge: Judge) -> None:
    assert _rule(judge, _signed(APPROVAL)) == "kind"
    renamed = approvals.make_envelope(APPROVAL | {"kind": "signed-verdict"}, {"assertion": OWN.assertion(signedobj.canonical(APPROVAL))})
    assert _rule(judge, renamed) == "schema"
    lent = approvals.make_envelope(GOOD, {"assertion": OWN.assertion(signedobj.canonical(APPROVAL))})
    assert _rule(judge, lent) == "challenge"


def test_a_verdict_is_no_certificate_and_no_object_of_the_trust_inbox() -> None:
    assert _rule(approvals.parse_envelope, _signed(GOOD), "session-key") == "kind"
    assert _rule(signedobj.parse, signedobj.canonical(GOOD)) == "kind"


# --- the digest ----------------------------------------------------------------------------------

def test_the_digest_is_over_the_salt_the_calls_length_the_call_and_the_description() -> None:
    assert DIGEST == hashlib.sha256(SALT + b"\x00\x00\x00\x02" + b"ls" + b"Lists the files").hexdigest()


def test_a_prompt_of_more_than_4096_bytes_or_without_a_utf_8_form_has_no_digest() -> None:
    whole = "é" * 1024  # 2048 bytes
    assert len(signedobj.prompt_digest(SALT, whole, whole)) == 64
    assert _rule(signedobj.prompt_digest, SALT, whole, whole + "x") == "size"
    assert _rule(signedobj.prompt_digest, SALT, "ls \ud800", "") == "encoding"
    assert _rule(signedobj.prompt_digest, SALT, "", "\udc00") == "encoding"
    assert _rule(signedobj.prompt_digest, b64u(SALT), "ls", "") == "salt"  # the text of a salt is not the salt


def test_a_border_is_a_whole_number_inside_the_bytes() -> None:
    assert signedobj.split_prompt(b"ab", 0) == ("", "ab") and signedobj.split_prompt(b"ab", 2) == ("ab", "")
    for size in (True, 1.0, "1", None, -1, 3):
        assert _rule(signedobj.split_prompt, b"ab", size) == "call-size"
