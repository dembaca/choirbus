"""RT-6.56, ADR-022 point 4, ADR-021 (#1047, #1108): a console answer that carries a signed approval, at the
asking host. On a host that pins keys, an `effect` ask is approved only by an answer whose approval the host
checks against its pinned keys; an unsigned yes approves nothing, a refusal needs no signature, an `approach`
ask takes the human's word as before, and a used approval approves no second time."""
from __future__ import annotations

import base64
import logging
import time
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import Any

import pytest
from test_approvals import OWN, SPKI, _cert, _facts, _obj, _raw_sig  # noqa: F401
from test_console_answer import ASK_ID, CARD, SEQ, World
from test_nats_port import ME
from test_pinning import _chat_approvals_obj

from choirbus import approvals, asks, follow, keystore, natsbus, pinning, server, signedobj, trust
from choirbus.nats_port import REPEAT
from choirbus.natsbus import AnswerEvent, ConsoleAnswer, MessageError, decode_console_answer
from choirbus.signedobj import b64u

OWNER = "dembaca"
_TRUST_REPLY = "$JS.ACK.TRUST.agent-a_trust.1.1.1.1800000000000000000.0"  # the last of a replay
TYPED = {"class": "effect", "action": "merge", "object": "o/r#118", "scope": "PR 118"}


def _pin(monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    pin = trust.Pin(OWNER, "owner", (OWN.key,), now + 86400, now - 86400, None)
    state = trust.State(True, (pin,), "console.example.org", "https://console.example.org", MappingProxyType({}))
    monkeypatch.setattr(trust, "load", lambda: state)


def _world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, typed: dict[str, str] | None = TYPED) -> World:
    _pin(monkeypatch)
    w = World(monkeypatch, answers=["go", "no-go"], ask=False)
    asks.add(ME, ASK_ID, OWNER, ASK_ID, title="Merge PR 118?", answers=["go", "no-go"], at=time.time(), card=CARD,
             typed=typed)
    w.port._nonces = approvals.NonceStore(keystore.HostFile(tmp_path / "login"))
    return w


def _approval(w: World, **kw: Any) -> tuple[str, bytes]:
    """The card hash and the envelope a console would send for the world's ask."""
    (ask,) = server._open_asks()
    card = natsbus.ask_card_sha256_v3(ask)
    now = int(time.time())
    f = approvals.AskFacts(id=ask.mm, agent=w.port.own_name(), home="home", card=card, cls=ask.cls,
                           action=ask.action, object=ask.object, scope=ask.scope, answers=("go", "no"))
    obj = _obj(f, approvals.key_id(SPKI), iat=now, exp=now + 300, answer=kw.pop("answer", "go"),
               nonce=kw.pop("nonce", b64u(bytes(range(16)))), signer=OWNER) | kw
    raw = signedobj.canonical(obj)
    cert = _cert(iat=now - 60, exp=now + 3600, homes=["home"], signer=kw.get("signer", OWNER))
    env = approvals.make_envelope(obj, {"session_signature": b64u(_raw_sig(raw)), "certificate": b64u(cert)})
    return card, env


async def _send(w: World, choice: str, card: str, proof: bytes = b"", seq: int = 900) -> None:
    await w.port._on_console_answer(AnswerEvent("home", OWNER, seq, w.when(), ConsoleAnswer(SEQ, choice, card, proof)))


def test_the_decoder_takes_a_proof_up_to_8_kib_and_nothing_else_over_1_kib() -> None:
    import json
    base = {"v": 1, "kind": "answer", "ask": 5, "choice": "go", "card": "a" * 64, "name": "Ann"}
    proof = b64u(b"x" * 5000)
    got = decode_console_answer(json.dumps(base | {"proof": proof}).encode())
    assert got.proof == b"x" * 5000
    with pytest.raises(MessageError):
        decode_console_answer(json.dumps(base | {"name": "A" * 64, "proof": b64u(b"x" * 7000)}).encode())
    with pytest.raises(MessageError):
        decode_console_answer(json.dumps(base | {"proof": "not base64!"}).encode())
    with pytest.raises(MessageError):
        decode_console_answer(json.dumps(base | {"proof": ""}).encode())
    with pytest.raises(MessageError):
        decode_console_answer(json.dumps(base | {"x": "y" * 2000}).encode())  # over 1 KiB, no proof


async def test_a_signed_effect_approval_approves_on_a_pinned_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w)
        r = await w.port._console_answer(AnswerEvent("home", OWNER, 900, time.time(), ConsoleAnswer(SEQ, "go", card, env)))
        assert r == ""
        ((e, item),) = await w.items()
        assert item["via"] == "console" and item["signed"] is True and "unsigned" not in item
        assert item["from_trusted_human"] is True and not item.get("not_approver") and server._ask_answer(e, item)
    finally:
        await w.inbox.close()


async def test_an_unsigned_yes_on_a_pinned_host_approves_nothing_but_a_refusal_stands(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        (ask,) = server._open_asks()
        card = natsbus.ask_card_sha256_v3(ask)
        await _send(w, "go", card)
        ((e, item),) = await w.items()
        assert item["unsigned"] is True and item["not_approver"] is True and not server._ask_answer(e, item)
        await _send(w, "no", card, seq=901)
        ((_e, item),) = await w.items()
        assert "unsigned" not in item and item["answer"] == "no"  # a refusal needs no signature
    finally:
        await w.inbox.close()


async def test_an_approach_ask_takes_an_unsigned_answer_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    w = _world(monkeypatch, tmp_path, {"class": "approach", "action": "", "object": "", "scope": ""})
    try:
        await w.inbox.ensure_connected()
        (ask,) = server._open_asks()
        await _send(w, "go", natsbus.ask_card_sha256_v3(ask))
        ((e, item),) = await w.items()
        assert "unsigned" not in item and server._ask_answer(e, item)
    finally:
        await w.inbox.close()


# #1881: a `card` or `signer` refusal of the answering person's own approval is told as a notice
# (test_a_refused_answer_is_told.py); what stays a log line is what a person's own signature can never fail — a claim
# for another answer, an approval that names another person as its signer, or none to make at all.
@pytest.mark.parametrize("what", ["wrong choice", "another signer", "approach"])
async def test_a_proof_that_does_not_hold_approves_nothing_and_is_dropped(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, what: str) -> None:
    w = _world(monkeypatch, tmp_path, {"class": "approach", "action": "", "object": "", "scope": ""} if what == "approach" else TYPED)
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w, **({"answer": "no-go"} if what == "wrong choice" else {})
                                | ({"signer": "mallory"} if what == "another signer" else {}))
        await _send(w, "no" if what == "wrong choice" else "go", card, env)
        assert await w.items(timeout=0.3) == []
        assert ASK_ID in [a[0] for a in asks.waiting(ME)]
    finally:
        await w.inbox.close()


async def test_a_chat_approvals_record_is_no_proof_and_loosens_no_ask_that_went_out_before_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1379: the owner's own well signed "no approval needs a signature", delivered on the trust carrier
    after the ask went out: an unsigned yes to it approves nothing (RT-6.11 step 12); nor does the record as an
    answer's proof."""
    follow.reset()
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        now = int(time.time())
        obj = _chat_approvals_obj(signer=OWNER, homes=[{"home": "home", "level": "none"}], iat=now, exp=now + 300,
                                  until=now + 86400)
        env = approvals.make_envelope(obj, {"assertion": OWN.assertion(signedobj.canonical(obj))})
        assert pinning.parse_envelope(env).kind == "chat-approvals"
        await natsbus.NatsBus._on_trust_msg(  # type: ignore[arg-type]
            SimpleNamespace(name="agent-a", _later_login=False),
            SimpleNamespace(reply=_TRUST_REPLY, data=env, subject=f"trust.home.{OWNER}"))
        assert follow._caught_up and follow._kept == {}           # the handler took the delivery, nothing is kept
        (ask,) = server._open_asks()
        card = natsbus.ask_card_sha256_v3(ask)
        await _send(w, "go", card, env)                           # as an answer's proof: refused, dropped
        assert await w.items(timeout=0.3) == []
        await _send(w, "go", card, seq=901)
        ((e, item),) = await w.items()
        assert item["unsigned"] is True and item["not_approver"] is True and not server._ask_answer(e, item)
        assert ASK_ID in [a[0] for a in asks.waiting(ME)]
    finally:
        await w.inbox.close()
        follow.reset()


async def test_a_used_approval_approves_no_second_time_and_no_other_ask(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w)
        await _send(w, "go", card, env)
        assert len(await w.items()) == 1
        await _send(w, "go", card, env, seq=901)
        assert await w.items(timeout=0.3) == []  # the same approval again: dropped, nonce used
    finally:
        await w.inbox.close()


async def test_on_a_host_that_pins_nobody_a_proof_is_ignored_and_the_answer_goes_on_as_before(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.56 step 6: nothing changes without a pin; the proof is not checked and the answer is not `signed`."""
    w = _world(monkeypatch, tmp_path)
    monkeypatch.setattr(trust, "load", lambda: trust.UNPINNED)
    monkeypatch.setattr(trust, "pinned", lambda: False)
    asks.resolve(ME, ASK_ID)  # the ask goes out on the host that pins nobody (#1397: not while it pinned)
    asks.add(ME, ASK_ID, OWNER, ASK_ID, title="Merge PR 118?", answers=["go", "no-go"], at=time.time(), card=CARD,
             typed=TYPED)
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w)
        await _send(w, "go", card, env)
        ((e, item),) = await w.items()
        assert "signed" not in item and "unsigned" not in item and server._ask_answer(e, item)
    finally:
        await w.inbox.close()


async def test_a_signed_yes_to_an_ask_sent_while_pinned_approves_nothing_once_the_pin_is_gone(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.52 step 8 (#1397): without a pin no signature is looked at, so a signed answer is an unsigned one,
    which such an ask does not take; the agent is told to ask anew, and the ask counts as unanswered."""
    w = _world(monkeypatch, tmp_path)
    monkeypatch.setattr(trust, "load", lambda: trust.UNPINNED)
    monkeypatch.setattr(trust, "pinned", lambda: False)
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w)
        await _send(w, "go", card, env)
        ((e, item),) = await w.items()
        assert item["not_approver"] is True and "signed" not in item and not server._ask_answer(e, item)
        assert item["unsigned_hint"] == server.WAS_PINNED_HINT
        assert asks.held_asks(ME) == {ASK_ID: True}
    finally:
        await w.inbox.close()


def test_the_asks_file_keeps_the_class_beside_the_card_and_an_older_reader_skips_it() -> None:
    from choirbus import asks as a
    blob = base64.b64encode(
        __import__("json").dumps({"context": "c", "full": "1", **TYPED}).encode()).decode()
    assert a.typed_of(blob) == TYPED and a.card_of(blob)["context"] == "c" and "class" not in a.card_of(blob)
    assert a.typed_of(base64.b64encode(b"{}").decode()) == {}


async def test_an_ask_made_before_the_host_pinned_keeps_free_answers_and_its_no_is_signed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The delta read of #1113: free alternatives made on an unpinned host, then the host pins: the second one
    ("deploy to production") picked by an unsigned no is no refusal and approves nothing."""
    w = World(monkeypatch, answers=["deploy to staging", "deploy to production"], ask=False)
    asks.add(ME, ASK_ID, OWNER, ASK_ID, title="Deploy?", answers=["deploy to staging", "deploy to production"],
             at=time.time(), card=CARD, typed={"class": "effect", "action": "deploy", "object": "", "scope": ""})
    _pin(monkeypatch)
    try:
        await w.inbox.ensure_connected()
        (ask,) = server._open_asks()
        await _send(w, "no", natsbus.ask_card_sha256_v3(ask))
        ((e, item),) = await w.items()
        assert item["unsigned"] is True and item["not_approver"] is True and not server._ask_answer(e, item)
    finally:
        await w.inbox.close()


class _Nonces:
    """The host's used nonces (approvals.NonceStore.claim), in memory: each nonce once."""

    def __init__(self) -> None:
        self.spent: list[str] = []

    def claim(self, nonce: str, exp: int, now: int, **_kw: Any) -> bool:
        if nonce in self.spent:
            return False
        self.spent.append(nonce)
        return True


async def _take(w: World, n: int) -> list[tuple[Any, dict[str, Any]]]:
    """At least `n` items, or what came within a few reads: a signed answer spends its nonce off
    the loop, so its event may come after the inbox's first read returned."""
    got: list[tuple[Any, dict[str, Any]]] = []
    for _ in range(5):
        got += await w.items()
        if len(got) >= n:
            break
    return got


def _signing(w: World, monkeypatch: pytest.MonkeyPatch) -> _Nonces:
    """A pinned host's proof check (RT-6.56) without a passkey: a proof whose bytes name its nonce
    passes approvals.verify; the nonces are kept in memory."""
    nonces = _Nonces()
    monkeypatch.setattr(w.port, "_verify_proof",
                        lambda ask, got, anchor, card, bound=None: ("", (got.proof.decode(), 2_000_000_000)))
    monkeypatch.setattr(w.port, "_nonces", nonces)
    return nonces


async def test_a_signed_console_go_after_an_unsigned_thumbs_up_is_told(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """#1168 (RT-6.11 step 8, RT-6.56): on a host that pins keys the chat's 👍 approved nothing
    (unsigned, RT-6.52); the person's signed go from the console is no repeat of it: told,
    `signed`, its nonce spent. A 👍 after it, and the same signed go sent again, are repeats,
    and the dropped one keeps its nonce."""
    caplog.set_level(logging.INFO)
    w = World(monkeypatch)
    nonces = _signing(w, monkeypatch)
    try:
        await w.inbox.ensure_connected()
        await w.chat("+1")
        await w.answer("go", proof=b"n-1")
        await w.chat("+1")
        await w.answer("go", proof=b"n-2")
        got = await _take(w, 2)
        assert [(i.get("via"), bool(i.get("signed"))) for _e, i in got] == [(None, False), ("console", True)]
        assert await w.items(timeout=0.3) == []
        assert nonces.spent == ["n-1"]
        assert caplog.text.count(f"dropped a console answer in ~home: {REPEAT}") == 1
    finally:
        await w.inbox.close()


async def test_a_signed_go_whose_nonce_was_used_is_dropped_and_leaves_the_earlier_answer(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """#1168 (RT-6.56): a signed go whose nonce the host spent before is dropped and taken back
    from the remembered answers, so the next signed go with a fresh nonce is told, not a repeat."""
    caplog.set_level(logging.INFO)
    w = World(monkeypatch)
    nonces = _signing(w, monkeypatch)
    nonces.spent.append("used")
    try:
        await w.inbox.ensure_connected()
        await w.chat("+1")
        await w.answer("go", proof=b"used")
        await w.answer("go", proof=b"fresh")
        got = await _take(w, 2)
        assert [(i.get("via"), bool(i.get("signed"))) for _e, i in got] == [(None, False), ("console", True)]
        assert "the signed approval was used before" in caplog.text
        assert nonces.spent == ["used", "fresh"]
    finally:
        await w.inbox.close()


async def test_a_held_ask_is_released_by_a_signed_go_and_closed_by_a_plain_no(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1293, RT-6.52 step 8: through _event_items an unsigned go leaves the ask held, a signed
    go releases it; on a second world a plain no (go / no-go, no signature) closes it."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        (ask,) = server._open_asks()
        await _send(w, "go", natsbus.ask_card_sha256_v3(ask))
        await w.items()
        assert ASK_ID in asks.held_asks(ME)
        card, env = _approval(w)
        await _send(w, "go", card, env, seq=901)
        await w.items()
        assert ASK_ID not in asks.held_asks(ME)
    finally:
        await w.inbox.close()


async def test_a_plain_no_over_the_console_ends_the_hold(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        (ask,) = server._open_asks()
        assert asks.held_asks(ME) == {ASK_ID: True}
        await _send(w, "no", natsbus.ask_card_sha256_v3(ask))
        await w.items()
        assert asks.held_asks(ME) == {}
    finally:
        await w.inbox.close()
