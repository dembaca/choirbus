"""RT-6.56 step 5a, RT-6.65, RT-6.11 (#1656): a signed go read more than its 10 minutes after the signature.
The session was away; its next process reads the console answer back and the approval has run out. It approves
nothing, and the agent is told so, once per answer: the item is `expired` with an `expired_hint`, never `signed`,
the ask stays open and unanswered and the used nonces are not touched. Only an approval that holds in everything
but the time (held against the answer's own server time, with today's pins and keys) is told; a forged, garbled,
other-ask, other-person or unpinned one, and an answer that itself came after the approval's end, stay a log line."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_pinning import OWN_PHONE
from test_signed_approval_answer import OWNER, _approval, _world
from test_signed_go_after_crash import ANSWER_SEQ, _crashed, _deliver, _key, _next

from test_natsbus import attested

from choirbus import approvals, asks, channel, server, signedobj, trust
from choirbus.events import ReactionEvent
from choirbus.nats_port import REPEAT, person_id
from choirbus.model import Reaction
from choirbus.natsbus import AnswerEvent, ConsoleAnswer, Event, Message
from choirbus.signedobj import b64u, unb64u

AWAY = 11 * 60  # the session returns 11 minutes after the signature; an approval lives 5 here, 10 at most
REFUSED = "the signed approval was refused (expired)"


def _later(monkeypatch: pytest.MonkeyPatch, sec: float = AWAY) -> None:
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + sec)


async def _signed_while_away(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **kw: Any) -> tuple[str, bytes, float]:
    """The session asked and went away; the person signs the go on the console. The card hash, the envelope and
    the answer's server time, one second after the signature. No process of the session saw it."""
    w = _world(monkeypatch, tmp_path)
    try:
        card, env = _approval(w, **kw)
    finally:
        await w.inbox.close()
    return card, env, time.time() + 1


def _store_files(tmp_path: Path) -> dict[str, bytes]:
    login = tmp_path / "login"
    return {p.name: p.read_bytes() for p in sorted(login.iterdir()) if not p.name.endswith(".lock")} if login.exists() else {}


def _is_the_notice(e: Any, item: dict[str, Any]) -> None:
    """The item the agent sees: data, `expired` with its hint, no approval in any reading."""
    assert item["kind"] == "reaction" and item["via"] == "console" and item["ask"] == ASK_ID
    assert item["expired"] is True and item["expired_hint"] == server.EXPIRED_SIGNED_HINT
    assert "resolve_ask" in item["expired_hint"] and "ask again" in item["expired_hint"]
    _approves_nothing(e, item)


def _approves_nothing(e: Any, item: dict[str, Any]) -> None:
    """Never `signed`, `unsigned` or waived, no answer to the ask, and pushed as it is."""
    assert not {"signed", "unsigned", "unsigned_hint", "signature_waived"} & set(item)
    assert not server._ask_answer(e, item)
    meta = channel.notification(item)["meta"]
    assert meta["expired"] == "true" and meta["expired_hint"] == server.EXPIRED_SIGNED_HINT and "signed" not in meta


def _ask_still_open() -> None:
    assert ASK_ID in [a[0] for a in asks.waiting(ME)]  # not answered: it waits as before
    assert ASK_ID not in asks.chosen_answers(ME) and asks.is_open(ME, ASK_ID)
    (record,) = [a for a in server._open_asks() if a.mm == ASK_ID]
    assert not record.answered and not record.chosen


async def test_a_signed_go_read_11_minutes_after_its_signature_is_told_once_as_expired(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1656: the next process reads the go back 11 minutes after the signature. The agent is told, once: the item
    is `expired` with its hint, approves nothing, the ask stays open and unanswered, no nonce is spent. A second
    copy in the same process is a repeat; handed over, a second and a third process tell nothing more."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        assert item["answer"] == "yes" and item["chosen"] == "go"  # what the person answered, as data
        _ask_still_open()
        assert w2.port._reacts == {}  # not kept for the reads as a reaction on the ask
        assert await _deliver(w2, card, env, at) == REPEAT  # again in this process: not a second time
        assert await _deliver(w2, card, env, at, seq=ANSWER_SEQ + 1) == REPEAT  # the console's resend
        assert await w2.items(timeout=0.3) == []
        await w2.inbox.ack([e])
    finally:
        await w2.inbox.close()
    assert asks.was_seen(ME, _key())  # RT-6.11 step 8: `<ask id>:<person>:<emoji>@<its stream sequence>`
    assert _store_files(tmp_path) == {}  # the used nonces: not written at all
    for _ in range(2):
        w = _next(monkeypatch, tmp_path)
        try:
            await w.inbox.ensure_connected()
            await _deliver(w, card, env, at)
            assert await w.items(timeout=0.3) == []
        finally:
            await w.inbox.close()
    _ask_still_open()
    assert _store_files(tmp_path) == {}


async def test_the_notice_not_handed_over_is_told_again_by_the_next_process(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.65 step 5: a process that ended before the hand-over left nothing in SEEN; the next one tells it."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    for _ in range(2):
        w = _next(monkeypatch, tmp_path)
        try:
            await w.inbox.ensure_connected()
            assert await _deliver(w, card, env, at) == ""
            ((e, item),) = await w.items()
            _is_the_notice(e, item)
        finally:
            await w.inbox.close()
    assert not asks.was_seen(ME, _key())


async def test_after_a_crash_whose_nonce_is_forgotten_the_go_comes_as_expired_once(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1656 with #1653: process 1 spent the nonce and ended before the hand-over. The next one starts after `exp`
    plus the skew: the nonce and its binding are forgotten, so nothing lets the go pass. It comes as the notice,
    once, and the notice writes nothing to the store."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    before = _store_files(tmp_path)
    assert approvals.NONCES_ENTRY in before and approvals.BINDINGS_ENTRY in before
    _later(monkeypatch, 300 + signedobj.SKEW_SEC + 5)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        _ask_still_open()
        await w2.inbox.ack([e])
    finally:
        await w2.inbox.close()
    w3 = _next(monkeypatch, tmp_path)
    try:
        await w3.inbox.ensure_connected()
        await _deliver(w3, card, env, at)
        assert await w3.items(timeout=0.3) == []
    finally:
        await w3.inbox.close()
    assert _store_files(tmp_path) == before


async def test_within_its_time_a_go_signed_while_away_approves_as_before(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path) -> None:
    """Unchanged: read back 4 minutes after the signature the go approves, `signed`, and spends its nonce."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch, 240)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        assert item["signed"] is True and "expired" not in item and "expired_hint" not in item
        assert item["from_trusted_human"] is True and server._ask_answer(e, item)
        assert asks.chosen_answers(ME)[ASK_ID] == "go"
    finally:
        await w2.inbox.close()
    assert approvals.NONCES_ENTRY in _store_files(tmp_path)


def _other_signature(env: bytes) -> bytes:
    """The envelope with one bit of the session key's signature turned."""
    outer = json.loads(env)
    sig = bytearray(unb64u(outer["proofs"]["session_signature"]))
    sig[5] ^= 1
    return approvals.make_envelope(json.loads(unb64u(outer["object"])),
                                   outer["proofs"] | {"session_signature": b64u(bytes(sig))})


@pytest.mark.parametrize("what", ["bad signature", "other ask", "other person's subject", "another signer",
                                  "key not pinned today", "garbled", "the answer itself came late", "other choice"])
async def test_a_proof_that_fails_for_more_than_its_time_stays_a_log_line(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, what: str, caplog: pytest.LogCaptureFixture) -> None:
    """#1656: only an approval that holds in everything but the time is told. Past its time and wrong in anything
    else, the answer is dropped with a log line, as before: nothing reaches the agent, nothing is written."""
    kw: dict[str, Any] = {"other ask": {"ask": f"n1:home:{SEQ + 1}"}, "another signer": {"signer": "mallory"}}.get(what, {})
    card, env, at = await _signed_while_away(monkeypatch, tmp_path, **kw)
    if what == "bad signature":
        env = _other_signature(env)
    if what == "garbled":
        env = env[:-9]
    if what == "the answer itself came late":
        at = time.time() + 300 + 10  # held back on its way: in the stream only after the approval's end
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    if what == "key not pinned today":
        now = int(time.time())
        pin = trust.Pin(OWNER, "owner", (OWN_PHONE.key,), now + 86400, now - 86400, None)
        state = trust.State(True, (pin,), "console.example.org", "https://console.example.org", MappingProxyType({}))
        monkeypatch.setattr(trust, "load", lambda: state)
    anchor = "mallory" if what == "other person's subject" else OWNER
    choice = "no" if what == "other choice" else "go"
    try:
        await w2.inbox.ensure_connected()
        ev = AnswerEvent("home", anchor, ANSWER_SEQ, at, ConsoleAnswer(SEQ, choice, card, env))
        why = await w2.port._console_answer(ev)
        assert why.startswith("the signed approval was refused (") or why == "the signed approval is another person's"
        with caplog.at_level(logging.WARNING, logger="choirbus.nats_port"):
            await w2.port._on_console_answer(ev)
        assert any("dropped a console answer" in r.getMessage() for r in caplog.records)
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    _ask_still_open()
    assert _store_files(tmp_path) == {} and not asks.was_seen(ME, _key())


async def test_a_go_that_was_handed_over_and_comes_again_expired_is_not_told(monkeypatch: pytest.MonkeyPatch,
                                                                             tmp_path: Path) -> None:
    """#1656, RT-6.65 step 5: process 1 handed the real go over (its key is in SEEN). The answer comes again
    after the nonce is forgotten: no notice after the go, and the ask stays answered as the go left it."""
    card, env, at = await _crashed(monkeypatch, tmp_path, hand_over=True)
    assert asks.was_seen(ME, _key())
    before = _store_files(tmp_path)
    _later(monkeypatch, 300 + signedobj.SKEW_SEC + 5)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        await _deliver(w2, card, env, at)
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    assert _store_files(tmp_path) == before


async def test_a_real_signed_go_after_the_notice_still_approves(monkeypatch: pytest.MonkeyPatch,
                                                                tmp_path: Path) -> None:
    """The notice remembers no signed answer and spends no nonce: the person signs anew for the ask still open,
    and that go approves (RT-6.56), in the same process."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        card2, env2 = _approval(w2, nonce=b64u(bytes(range(1, 17))))
        assert await _deliver(w2, card2, env2, time.time(), seq=ANSWER_SEQ + 5) == ""
        ((e2, go),) = await w2.items()
        assert go["signed"] is True and "expired" not in go and server._ask_answer(e2, go)
    finally:
        await w2.inbox.close()


async def test_the_bus_reads_a_go_signed_while_away_back_after_11_minutes_and_tells_it_once_as_expired(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1656 with RT-6.65 step 7, through the bus and its backlog. The session's process ended with its durable
    people position at 59; the person signs the go 60 while no process runs. 11 minutes after the signature the next
    process reads 60 back, by its own server time: the agent gets the notice, `expired` and `replayed`. That process
    dies before the acknowledgement: the next one tells it once more. Handed over there, a third reads it back and
    tells nothing. The ask stays open throughout and no nonce is spent."""
    from test_two_people_marks import _reaction_body, _wired

    from choirbus import keystore
    from choirbus.approvals import NonceStore
    from choirbus.natsbus import NatsBus

    path, signed_at = tmp_path / "m.json", time.time()
    ns = int((signed_at - 60) * 1e9)

    def reply(bus: NatsBus, sseq: int, cseq: int, at_ns: int) -> str:
        return f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{at_ns}.0"

    def process(first: bool) -> tuple[World, NatsBus]:
        w, bus, b = _wired(monkeypatch, path, None if first else {"home": [SEQ]}, ask=False)
        w.port._nonces = NonceStore(keystore.HostFile(tmp_path / "login"))
        if not first:
            attested(bus)
            bus._presence_read = True
            b.cuts_id = "a" * 32
            b.cut = (b.cuts_id, frozenset())
        return w, bus

    seed = _world(monkeypatch, tmp_path)  # the pin, the classed ask and its approval, signed now
    card, env = _approval(seed)
    body = json.dumps({"v": 1, "kind": "answer", "ask": SEQ, "choice": "go", "card": card, "name": "Ann",
                       "proof": b64u(env)}).encode()
    w, bus = process(True)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply(bus, 59, 1, ns), _reaction_body(SEQ + 400, "eyes"))
        assert await w.inbox.take(timeout_sec=0.3, max_events=10) == []
    finally:
        await w.inbox.close()  # the session is away; the go 60 comes into the stream one second after its signature
    answer_ns = int((signed_at + 1) * 1e9)
    _later(monkeypatch)
    for dies, told in (("before the acknowledgement", True), ("", True), ("", False)):
        w, bus = process(False)
        try:
            await w.inbox.ensure_connected()
            await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", reply(bus, 60, 1, answer_ns), body)
            await bus._backlog_tick()
            got = await w.items(timeout=1.0 if told else 0.3)
            assert [(i.get("via"), i.get("expired"), i.get("replayed"), i.get("signed")) for _e, i in got] == (
                [("console", True, True, None)] if told else []), dies
            for e, item in got:
                _is_the_notice(e, item)
            if not dies:
                await w.inbox.ack([e for e, _i in got])
        finally:
            await w.inbox.close()
    _ask_still_open()
    assert _store_files(tmp_path) == {}


async def test_a_go_signed_anew_while_the_session_is_still_away_counts_beside_the_one_that_ran_out(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1547: the console frees the buttons of an ended agent at the signature's `exp`, so a person may sign the
    go again before the session is back. The next process reads both: the fresh one approves."""
    from test_two_people_marks import _reaction_body, _wired

    from choirbus import keystore
    from choirbus.approvals import NonceStore

    path, signed_at = tmp_path / "m.json", time.time()

    def body(card: str, env: bytes) -> bytes:
        return json.dumps({"v": 1, "kind": "answer", "ask": SEQ, "choice": "go", "card": card, "name": "Ann",
                           "proof": b64u(env)}).encode()

    seed = _world(monkeypatch, tmp_path)
    old = body(*_approval(seed))
    w, bus, _b = _wired(monkeypatch, path, None, ask=False)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca",
                                     f"$JS.ACK.BUS.{bus.name}_hu_home.1.59.1.{int((signed_at - 60) * 1e9)}.0",
                                     _reaction_body(SEQ + 400, "eyes"))
        assert await w.inbox.take(timeout_sec=0.3, max_events=10) == []
    finally:
        await w.inbox.close()
    _later(monkeypatch)  # the person signs again 11 minutes later, the session still away
    new = body(*_approval(seed, nonce=b64u(bytes(range(1, 17)))))
    later = time.time()
    w, bus, b = _wired(monkeypatch, path, {"home": [SEQ]}, ask=False)
    w.port._nonces = NonceStore(keystore.HostFile(tmp_path / "login"))
    attested(bus)
    bus._presence_read = True
    b.cuts_id = "a" * 32
    b.cut = (b.cuts_id, frozenset())
    try:
        await w.inbox.ensure_connected()
        for seq, at, data in ((60, signed_at + 1, old), (61, later + 1, new)):
            await bus._on_person_deliver(
                "home", f"bus.ans.home.{OWNER}",
                f"$JS.ACK.BUS.{bus.name}_hu_home.1.{seq}.{seq - 59}.{int(at * 1e9)}.{61 - seq}", data)
        await bus._backlog_tick()
        ((e, go),) = await w.items()
        assert go["signed"] is True and "expired" not in go and server._ask_answer(e, go)
        assert asks.chosen_answers(ME)[ASK_ID] == "go"
    finally:
        await w.inbox.close()


# --- the notice and a person's other answers (the review of #1657) --------------------------------

@pytest.mark.parametrize("thumb_first", [False, True])
async def test_an_unsigned_thumb_before_it_does_not_hide_the_notice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                    thumb_first: bool) -> None:
    """The person gives 👍 in the chat (told as `unsigned`: sign it), the laptop sleeps, the person signs on the
    console, and the same process reads the go after its 10 minutes: the notice comes all the same. The 👍 is no
    signed answer and its hand-over (`SEEN`, without a stream sequence) covers no console answer."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        if thumb_first:
            await w.chat("+1", anchor=OWNER)
            ((e, thumb),) = await w.items()
            assert thumb["unsigned"] is True and "expired" not in thumb
            await w.inbox.ack([e])
        card, env = _approval(w)
        at = time.time() + 1
        _later(monkeypatch)
        assert await _deliver(w, card, env, at) == ""
        ((e, item),) = await w.items(timeout=0.5)
        _is_the_notice(e, item)
        assert await _deliver(w, card, env, at, seq=ANSWER_SEQ + 1) == REPEAT  # still once per answer
        assert await w.items(timeout=0.3) == []
    finally:
        await w.inbox.close()
    _ask_still_open()


@pytest.mark.parametrize("way", ["chat", "console"])
async def test_an_unsigned_thumb_after_the_notice_arrives_as_unsigned(monkeypatch: pytest.MonkeyPatch,
                                                                      tmp_path: Path, way: str) -> None:
    """A notice approves nothing and is no answer of the person: their unsigned yes after it, in the chat or on
    the console, is told as ever, `unsigned` with its hint, not dropped as a repeat of the notice."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        await w2.inbox.ack([e])
        if way == "chat":
            await w2.chat("+1", anchor=OWNER)
        else:
            plain = AnswerEvent("home", OWNER, ANSWER_SEQ + 3, time.time(), ConsoleAnswer(SEQ, "go", card))
            assert await w2.port._console_answer(plain) == ""
        ((e2, thumb),) = await w2.items()
        assert thumb["unsigned"] is True and thumb["unsigned_hint"] and "expired" not in thumb
        assert not server._ask_answer(e2, thumb)
        assert await _deliver(w2, card, env, at, seq=ANSWER_SEQ + 4) == REPEAT  # the notice: still told once
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    _ask_still_open()


async def test_a_go_signed_anew_after_the_notice_approves_in_a_new_process(monkeypatch: pytest.MonkeyPatch,
                                                                           tmp_path: Path) -> None:
    """The notice was handed over and its process ended. The person signs anew for the ask still open: the next
    process takes that go, `signed`, and the old answer coming again there tells nothing."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        await w2.inbox.ack([e])
    finally:
        await w2.inbox.close()
    w3 = _next(monkeypatch, tmp_path)
    try:
        await w3.inbox.ensure_connected()
        await _deliver(w3, card, env, at)  # read back once more: handed over, not told
        assert await w3.items(timeout=0.3) == []
        card2, env2 = _approval(w3, nonce=b64u(bytes(range(1, 17))))
        assert await _deliver(w3, card2, env2, time.time(), seq=ANSWER_SEQ + 5) == ""
        ((e2, go),) = await w3.items()
        assert go["signed"] is True and "expired" not in go and "expired_hint" not in go
        assert go["from_trusted_human"] is True and server._ask_answer(e2, go)
        assert asks.chosen_answers(ME)[ASK_ID] == "go"
    finally:
        await w3.inbox.close()


async def test_after_a_signed_go_the_agent_has_the_same_approval_again_expired_is_no_notice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The agent got the real signed go and has not resolved the ask yet. The console's resend of the same
    approval, under another stream sequence, is read after `exp`: no notice, which would say that nothing is
    approved and to ask again. The go stays the ask's answer."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w)
        at = time.time()
        assert await _deliver(w, card, env, at) == ""
        ((e, go),) = await w.items()
        assert go["signed"] is True and server._ask_answer(e, go)
        await w.inbox.ack([e])
        _later(monkeypatch)
        assert await _deliver(w, card, env, at + 1, seq=ANSWER_SEQ + 1) == REPEAT
        assert await w.items(timeout=0.3) == []
        assert w.port._ran_out == {}  # no notice remembered either
    finally:
        await w.inbox.close()
    assert asks.chosen_answers(ME)[ASK_ID] == "go"


async def test_a_second_signature_that_also_runs_out_gives_no_second_notice(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.56 step 5a: after the notice the person signs anew for the same open ask, a new approval with a new
    nonce, and that one runs out before it is read too. The same process tells no second notice: the agent was
    told to ask again. The ask stays open and no nonce is spent."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        await w2.inbox.ack([e])
        card2, env2 = _approval(w2, nonce=b64u(bytes(range(1, 17))))  # signed anew, now
        again = time.time() + 1
        _later(monkeypatch)  # and read 11 minutes after that
        assert await _deliver(w2, card2, env2, again, seq=ANSWER_SEQ + 7) == REPEAT
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    _ask_still_open()
    assert _store_files(tmp_path) == {}


async def test_a_go_that_ran_out_waiting_when_a_no_was_handed_over_gives_no_notice_at_the_restart(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1656 with RT-6.65 steps 4 and 7, through the bus and its backlog, with a real signed approval. The person
    signs the go 60 and gives 👎 61 on the same ask; process 1 reads both 11 minutes after the signature: the go
    has run out and waits as the notice, the 👎 is handed over, and the process dies (the durable people position
    stays at 59, 61 is `done`). Process 2 reads both back. The 👎 is the person's last word (`backlog._last_word`),
    so the go does not reach the port: neither a go nor an `expired` notice comes, and the cursor and the durable
    position pass both. The ask stays open and no nonce is spent."""
    from test_signed_go_after_crash import _process, _signed_go
    from test_two_people_marks import _reaction_body

    from choirbus import backlog

    path, signed_at = tmp_path / "m.json", time.time()
    ns, go_ns = int((signed_at - 60) * 1e9), int((signed_at + 1) * 1e9)

    def reply(bus: Any, sseq: int, cseq: int, at_ns: int, pending: int = 0) -> str:
        return f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{at_ns}.{pending}"

    body, no = _signed_go(monkeypatch, tmp_path), _reaction_body(SEQ, "-1")
    _later(monkeypatch)
    w, bus = _process(monkeypatch, tmp_path, True)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply(bus, 59, 1, ns), _reaction_body(SEQ + 400, "eyes"))
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", reply(bus, 60, 2, go_ns), body)
        await bus._on_person_deliver("home", f"bus.hu.home.{OWNER}", reply(bus, 61, 3, go_ns + 10**9), no)
        notice, down = await w.inbox.take(timeout_sec=1, max_events=10)
        assert (notice.raw.get("expired"), notice.raw.get("via"), notice.raw.get("signed")) == (True, "console", None)
        assert down.raw.get("emoji") == "-1"
        await w.inbox.ack([down])  # the 👎 reached the agent, the notice did not
        marks = backlog.load_marks(path)
        assert marks.seq == {"home": 59} and marks.done == {"home": [61]}
    finally:
        await w.inbox.close()
    assert not asks.was_seen(ME, _key().replace(f"@{ANSWER_SEQ}", "@60"))  # the notice was not handed over
    w, bus = _process(monkeypatch, tmp_path, False)
    answers: list[AnswerEvent] = []
    passed = bus.on_answer
    bus.on_answer = lambda a: (answers.append(a), passed(a))[1]
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", reply(bus, 60, 1, go_ns, 1), body)
        await bus._on_person_deliver("home", f"bus.hu.home.{OWNER}", reply(bus, 61, 2, go_ns + 10**9), no)
        await bus._backlog_tick()
        got = await w.items(timeout=0.5)
        assert [(i.get("kind"), i.get("expired"), i.get("signed"), i.get("emoji")) for _e, i in got] == []
        assert answers == [], "the go that ran out went on past the person's no"
        assert bus._last_seq["hu.home"] == 61 and backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w.inbox.close()
    assert _store_files(tmp_path) == {}


# --- the notice is never the person's last word (#1657 with #1650) ---------------------------------

def _asks_file() -> str:
    return asks._path(ME).read_text()


async def _notice_handed_over(w: World, card: str, env: bytes, at: float) -> None:
    assert await _deliver(w, card, env, at) == ""
    ((e, item),) = await w.items()
    _is_the_notice(e, item)
    await w.inbox.ack([e])


async def test_the_notice_is_not_the_persons_last_word_in_the_inbox_or_in_the_asks_file(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.56 step 5a with RT-6.11 step 3: the notice is no answer of the person. Queued, it leaves what the
    inbox remembers as their last word (`_words`) untouched; handed over, the asks file gets its `SEEN` key, so it
    comes once across processes, and no `LAST` line."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        assert w2.inbox._words == {}
        ((e, item),) = await w2.items()
        _is_the_notice(e, item)
        await w2.inbox.ack([e])
        assert w2.inbox._words == {}
    finally:
        await w2.inbox.close()
    assert f"SEEN={_key()}\n" in _asks_file() and "LAST=" not in _asks_file()
    assert asks.last_words(ME) == {}


@pytest.mark.parametrize("process", ["the same", "a new"])
async def test_a_notice_older_than_a_no_that_was_handed_over_is_not_told(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path, process: str) -> None:
    """The person signed the go and took it back with 👎; the 👎 reached the agent. The go, read after its 10
    minutes by that process or the next, is older than the person's last word: no notice, which would ask the
    agent to ask again for what the person refused. The 👎 stays their last word, the notice is not handed over."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w = _next(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        await w.chat("-1", anchor=OWNER)
        ((e, no),) = await w.items()
        assert no["answer"] == "no"
        await w.inbox.ack([e])
        if process == "a new":
            await w.inbox.close()
            w = _next(monkeypatch, tmp_path)
            await w.inbox.ensure_connected()
        await _deliver(w, card, env, at)
        assert await w.items(timeout=0.3) == []
    finally:
        await w.inbox.close()
    assert [(w.answer, w.signed) for w in asks.last_words(ME).values()] == [("no", False)]
    assert not asks.was_seen(ME, _key())


async def test_a_no_before_the_signed_go_does_not_hide_the_notice(monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    """The person said 👎, which the agent got, then changed their mind and signed the go, read after its 10
    minutes: the go is the later word, so the notice is told. The 👎 stays the last word that reached the agent."""
    w = _world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        await w.chat("-1", anchor=OWNER)
        ((e, no),) = await w.items()
        await w.inbox.ack([e])
        card, env = _approval(w)
        at = time.time() + 1
        _later(monkeypatch)
        await _notice_handed_over(w, card, env, at)
    finally:
        await w.inbox.close()
    assert [w.answer for w in asks.last_words(ME).values()] == ["no"]


async def test_a_signed_go_that_was_handed_over_gives_no_notice_for_its_resend_in_a_new_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Process 1 handed the signed go over: it is the person's last word in the asks file, `signed`. The console
    sends the same approval again under another stream sequence, and the next process reads that after `exp`: no
    notice, which would say that nothing is approved and to ask again for what the agent has (as
    `NatsPort._has_signed` says within one process). The go stays the person's last word."""
    card, env, at = await _crashed(monkeypatch, tmp_path, hand_over=True)
    assert [(w.answer, w.signed) for w in asks.last_words(ME).values()] == [("yes", True)]
    before = _asks_file()
    _later(monkeypatch, 300 + signedobj.SKEW_SEC + 5)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        await _deliver(w2, card, env, at + 1, seq=ANSWER_SEQ + 1)
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    assert _asks_file() == before  # nothing handed over: the go stays the last word, signed


@pytest.mark.parametrize("process", ["the same", "a new"])
async def test_an_unsigned_thumb_handed_over_after_the_signature_does_not_hide_the_notice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, process: str) -> None:
    """The person signed the go while the session was away and gave 👍 in the chat after it. The session reads
    the 👍 first (`unsigned`: it approves nothing) and hands it over, then the go, after its 10 minutes, in that
    process or the next: the notice comes, although the 👍 is the later word. The agent would otherwise wait for a
    signature the person already gave. The 👍 stays the last word, unsigned."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w = _next(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        await w.chat("+1", anchor=OWNER)
        ((e, thumb),) = await w.items()
        assert thumb["unsigned"] is True
        await w.inbox.ack([e])
        if process == "a new":
            await w.inbox.close()
            w = _next(monkeypatch, tmp_path)
            await w.inbox.ensure_connected()
        await _notice_handed_over(w, card, env, at)
    finally:
        await w.inbox.close()
    assert [(w.answer, w.signed, w.via) for w in asks.last_words(ME).values()] == [("yes", False, False)]
    _ask_still_open()


@pytest.mark.parametrize(("last", "seen", "told"), [
    (None, False, True),
    (None, True, False),  # handed over: once across processes
    (asks.Word("yes", 500), False, True),  # an unsigned yes before it
    (asks.Word("yes", 5000), False, True),  # and after it
    (asks.Word("yes", 5000), True, False),
    (asks.Word("yes", 500, signed=True, via=True), False, False),  # the agent has that signed answer
    (asks.Word("yes", 5000, signed=True, via=True), False, False),
    (asks.Word("no", 500), False, True),  # a no before the go
    (asks.Word("no", 5000), False, False),  # the go taken back
    (asks.Word("choice 2", 5000), False, False),
])
def test_the_notice_after_a_persons_last_word(last: asks.Word | None, seen: bool, told: bool) -> None:
    """RT-6.56 step 5a (asks.notice_news): the notice of an expired signed yes of time 1000."""
    assert asks.notice_news(last, asks.word_of("+1", 1000, False, True), seen) is told
    assert asks.notice_news(last, None, seen) is (not seen)  # without a time: by its key


async def _reads_show(w: World, at_ms: int) -> None:
    """The reads show the owner's 👍 of time `at_ms` on the ask (the source holds it), and a backfill reads it."""
    (ask,) = [a for a in server._open_asks() if a.mm == ASK_ID]
    if SEQ not in w.port._where:
        await w.port._on_event(Event("home", ME, SEQ, ask.asked, Message("post", "Merge PR 118?")))  # the ask's post
    w.port._keep_reaction("home", SEQ, "+1", person_id(OWNER), at_ms)
    assert [r.create_at for r in await w.port.reactions(ASK_ID)] == [at_ms]
    await w.inbox._backfill()


async def _the_notice(w: World) -> tuple[Any, dict[str, Any]]:
    for _ in range(100):  # the port tells the inbox in a task of its own
        if any((e.raw or {}).get("expired") for e in w.inbox._waiting()):
            break
        await asyncio.sleep(0.01)
    ((e, item),) = await w.items()
    _is_the_notice(e, item)
    return e, item


async def test_the_reads_plain_thumb_of_the_expired_go_leaves_only_the_notice(monkeypatch: pytest.MonkeyPatch,
                                                                              tmp_path: Path) -> None:
    """RT-6.56 step 5a with RT-6.11 steps 3 and 8: the reads show a console answer as a plain 👍 of the answer's
    time, and the backfill may read it before the reader has the answer. The next process reads that 👍 first, then
    the answer itself, after its 10 minutes: it is one answer, so one item reaches the agent, the notice. The 👍
    that waited in the queue is not handed over beside it as an unsigned approval, and it is no word of the
    person's: the asks file gets the notice's `SEEN` key, the read's key with its time, and no `LAST` line. After
    a restart the 👍 of that time does not come again; a 👍 of a later time is the person's own and is told."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    ms = int(at * 1000)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        await _reads_show(w2, ms)
        assert w2.inbox.waits("reaction")  # the plain 👍, not handed over yet
        assert await _deliver(w2, card, env, at) == ""
        e, item = await _the_notice(w2)
        assert item["answer"] == "yes"
        await w2.inbox.ack([e])
        assert await w2.items(timeout=0.3) == []
        assert w2.inbox._words == {}
        await w2.inbox._backfill()  # a reconnect: the reads' 👍 is still that answer
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    read = asks.read_key(ASK_ID, person_id(OWNER), "+1", ms)
    assert read.startswith(f"{ASK_ID}:") and read.endswith(f"@t{ms}")
    assert f"SEEN={_key()}\n" in _asks_file() and f"SEEN={read}\n" in _asks_file() and "LAST=" not in _asks_file()
    _ask_still_open()
    w3 = _next(monkeypatch, tmp_path)
    try:
        await w3.inbox.ensure_connected()
        await _reads_show(w3, ms)  # the same 👍 again: it was told as the notice
        assert await w3.items(timeout=0.3) == []
        await _reads_show(w3, ms + 5000)  # the person's 👍 after it
        ((_e, thumb),) = await w3.items()
        assert thumb["answer"] == "yes" and thumb["unsigned"] is True and "via" not in thumb and "expired" not in thumb
    finally:
        await w3.inbox.close()


async def test_the_notice_first_and_its_read_after_it_is_one_item_too(monkeypatch: pytest.MonkeyPatch,
                                                                      tmp_path: Path) -> None:
    """The other order in one process: the notice waits in the queue, not handed over, and a reconnect's backfill
    reads the 👍 of that answer. Nothing is added beside the notice."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        for _ in range(100):
            if w2.inbox.waits("reaction"):
                break
            await asyncio.sleep(0.01)
        await _reads_show(w2, int(at * 1000))
        await _the_notice(w2)
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()


async def test_a_no_that_waits_stays_the_last_word_when_the_thumb_leaves_for_its_notice(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.11 step 3 with RT-6.56 step 5a: a 👎 waits in the queue, then the reads' 👍 of the signed go after it
    and the notice, which takes the 👍 out. The person's last word here is counted anew from what still waits:
    the 👎. A yes older than the 👎 that comes late is not told after it (with the asks file alone, which holds
    no word yet, it would be)."""
    card, env, at = await _signed_while_away(monkeypatch, tmp_path)
    ms, owner = int(at * 1000), person_id(OWNER)
    _later(monkeypatch)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        await w2.inbox._queue_reaction(ReactionEvent(
            Reaction(user_id=owner, post_id=ASK_ID, emoji_name="-1", create_at=ms - 60_000), ""))
        await _reads_show(w2, ms)
        assert w2.inbox._words[(ASK_ID, owner)] == asks.Word("yes", ms, since=ms - 60_000)
        assert await _deliver(w2, card, env, at) == ""
        for _ in range(100):
            if any((e.raw or {}).get("expired") for e in w2.inbox._waiting()):
                break
            await asyncio.sleep(0.01)
        assert w2.inbox._words[(ASK_ID, owner)] == asks.Word("no", ms - 60_000)
        await w2.inbox._queue_reaction(ReactionEvent(
            Reaction(user_id=owner, post_id=ASK_ID, emoji_name="white_check_mark", create_at=ms - 90_000), ""))
        got = await w2.items()
        assert [i["answer"] for _e, i in got if "expired" not in i] == ["no"]
        assert [i.get("expired") for _e, i in got] == [None, True]
    finally:
        await w2.inbox.close()
