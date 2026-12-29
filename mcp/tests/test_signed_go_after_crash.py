"""RT-6.56 step 5, RT-6.11 step 8, RT-6.65 (#1653): a signed go whose process ended between the nonce and the
hand-over. The nonce is spent before the answer reaches the inbox; the next process gets the answer again (its
durable people position stayed before it) and must tell it, once: the nonce is kept with the one answer that spent
it (`approvals.Binding`, the login store's `approval_bindings`), and only that answer passes once more. Any other
session, ask, person, stream sequence or server time, a key no longer pinned, an answer that itself came after the
approval's end, one that was handed over, and an entry that does not decode stay refused; `approval_nonces` keeps
the form older hosts read."""
from __future__ import annotations

import dataclasses
import json
import time
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_approvals import _effect, _facts
from test_console_answer import ASK_ID, SEQ, World
from test_natsbus import attested
from test_pinning import NOW, ORIGIN, OWN, OWN_PHONE, RP
from test_pinning import OWNER as SIGNER
from test_signed_approval_answer import OWNER, _approval, _world

from choirbus import approvals, asks, keystore, signedobj, trust
from choirbus.approvals import Binding, NonceStore
from choirbus.nats_port import person_id
from choirbus.natsbus import AnswerEvent, ConsoleAnswer
from choirbus.signedobj import b64u
from test_nats_port import ME

ANSWER_SEQ = 900
NONCE = b64u(bytes(range(16)))
BOUND = Binding("agent-a", "n1:projekt-x:4711", OWNER, ANSWER_SEQ, NOW * 1000)


def _next(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    """The next process of the same session: a new port and inbox over the same asks file and login store."""
    w = World(monkeypatch, answers=["go", "no-go"], ask=False)
    w.port._nonces = NonceStore(keystore.HostFile(tmp_path / "login"))
    return w


async def _deliver(w: World, card: str, env: bytes, at: float, *, seq: int = ANSWER_SEQ, anchor: str = OWNER) -> str:
    """The console answer as the stream delivers it: the same sequence and server time each time it comes."""
    return await w.port._console_answer(AnswerEvent("home", anchor, seq, at, ConsoleAnswer(SEQ, "go", card, env)))


async def _crashed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, hand_over: bool = False,
                   **kw: Any) -> tuple[str, bytes, float]:
    """Process 1: the signed go comes, its nonce is spent, the event is in the inbox; then the process ends,
    before the hand-over unless `hand_over`. The card hash, the envelope and the answer's server time."""
    w = _world(monkeypatch, tmp_path)
    at = time.time()
    try:
        await w.inbox.ensure_connected()
        card, env = _approval(w, **kw)
        assert await _deliver(w, card, env, at) == ""
        events = await w.inbox.take(timeout_sec=1, max_events=10)
        assert [e.kind for e in events] == ["reaction"]
        if hand_over:
            await w.inbox.ack(events)
    finally:
        await w.inbox.close()
    return card, env, at


def _key() -> str:
    return asks.seen_key(ASK_ID, person_id(OWNER), "+1") + f"@{ANSWER_SEQ}"


async def test_a_signed_go_spent_before_a_crash_is_told_once_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1653: process 1 ends between the nonce and the hand-over. Process 2 gets the answer again and tells the
    go, `via: console` and `signed`; handed over there, a third delivery (process 3) tells nothing."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    assert not asks.was_seen(ME, _key())
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((e, item),) = await w2.items()
        assert item["via"] == "console" and item["signed"] is True and "unsigned" not in item
        assert item["from_trusted_human"] is True and not item.get("not_approver")
        assert await _deliver(w2, card, env, at) != ""  # again in this process: not a second time
        assert await w2.items(timeout=0.3) == []
        await w2.inbox.ack([e])
    finally:
        await w2.inbox.close()
    assert asks.was_seen(ME, _key())  # RT-6.11 step 8: `<ask id>:<person>:<emoji>@<its stream sequence>`
    w3 = _next(monkeypatch, tmp_path)
    try:
        await w3.inbox.ensure_connected()
        await _deliver(w3, card, env, at)
        assert await w3.items(timeout=0.3) == []
    finally:
        await w3.inbox.close()


async def test_a_signed_go_that_was_handed_over_is_not_told_again(monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    """#1653, RT-6.65 step 5: process 1 handed the go over (its key is in SEEN) and ended before the durable
    position said so: the answer comes again and is told no second time."""
    card, env, at = await _crashed(monkeypatch, tmp_path, hand_over=True)
    assert asks.was_seen(ME, _key())
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        await _deliver(w2, card, env, at)
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()


@pytest.mark.parametrize("what", ["sequence", "server time", "person"])
async def test_the_same_approval_in_another_answer_stays_used_before(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, what: str) -> None:
    """RT-6.56 step 5: the approval of the crashed answer, under another stream sequence, another server time
    or another person's subject, approves nothing in the next process."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        kw: dict[str, Any] = {"sequence": {"seq": ANSWER_SEQ + 1}, "server time": {}, "person": {"anchor": "mallory"}}[what]
        why = await _deliver(w2, card, env, at + 1 if what == "server time" else at, **kw)
        assert why == ("the signed approval is another person's" if what == "person"
                       else "the signed approval was used before")
        assert await w2.items(timeout=0.3) == []
        assert await _deliver(w2, card, env, at) == ""  # the refused copy took nothing from the answer itself
    finally:
        await w2.inbox.close()


async def test_another_session_of_the_host_does_not_take_the_crashed_answer(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.56 step 5: the sessions of one host share the store; the binding names the session."""
    await _crashed(monkeypatch, tmp_path)
    kept = json.loads((tmp_path / "login" / approvals.BINDINGS_ENTRY).read_text())
    (record,) = kept.values()
    other = Binding("someone-else", record["ask"], record["person"], record["seq"], record["at"])
    store = NonceStore(keystore.HostFile(tmp_path / "login"))
    now = int(time.time())
    assert store.claim(NONCE, record["exp"], now, binding=other) is False
    assert store.claim(NONCE, record["exp"], now, binding=dataclasses.replace(other, agent=record["agent"])) is True


async def test_a_key_no_longer_pinned_refuses_the_crashed_answer(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    """#1653: the signature is checked anew against today's pins: the person's key went meanwhile."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    w2 = _next(monkeypatch, tmp_path)
    now = int(time.time())
    pin = trust.Pin(OWNER, "owner", (OWN_PHONE.key,), now + 86400, now - 86400, None)
    state = trust.State(True, (pin,), "console.example.org", "https://console.example.org", MappingProxyType({}))
    monkeypatch.setattr(trust, "load", lambda: state)
    try:
        await w2.inbox.ensure_connected()
        assert (await _deliver(w2, card, env, at)).startswith("the signed approval was refused (")
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()


async def test_after_the_approvals_end_the_crashed_answer_counts_by_its_own_server_time(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1653: process 2 starts after the approval's `exp`. The answer came inside the validity (its server time):
    told. Once the used nonce is forgotten (`exp` plus the skew) nothing is known of it: it approves nothing and
    comes as the notice of an approval that ran out (#1656, RT-6.56 step 5a), `expired` and never `signed`."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 300 + signedobj.SKEW_SEC // 2)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == ""
        ((_e, item),) = await w2.items()
        assert item["via"] == "console" and item["signed"] is True
    finally:
        await w2.inbox.close()
    monkeypatch.setattr(time, "time", lambda: real() + 300 + signedobj.SKEW_SEC + 5)
    w3 = _next(monkeypatch, tmp_path)
    try:
        await w3.inbox.ensure_connected()
        assert await _deliver(w3, card, env, at) == ""
        ((_e, item),) = await w3.items()
        assert item["expired"] is True and item["expired_hint"] and "signed" not in item
    finally:
        await w3.inbox.close()


async def test_an_answer_that_itself_came_after_the_approvals_end_stays_expired(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1653: a binding whose answer's server time lies after the approval's `exp` lifts nothing: the approval
    is held against that time, not against the time it was first seen."""
    w = _world(monkeypatch, tmp_path)
    card, env = _approval(w)
    exp = int(time.time()) + 300
    late = float(exp + 10)
    bound = Binding(w.port.own_name(), ASK_ID, OWNER, ANSWER_SEQ, int(late * 1000))
    assert w.port._nonces.claim(NONCE, exp, int(time.time()), binding=bound) is True
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + 300 + signedobj.SKEW_SEC // 2)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert w2.port._nonces.bound(NONCE, bound, int(time.time())) is True
        assert await _deliver(w2, card, env, late) == "the signed approval was refused (expired)"
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()


@pytest.mark.parametrize("text", [
    "not json", "[]", '{"x": 1}',
    json.dumps({NONCE: {"agent": "agent-a", "ask": ASK_ID, "person": OWNER, "seq": ANSWER_SEQ, "at": 1}}),  # no exp
    json.dumps({NONCE: {"agent": "agent-a", "ask": ASK_ID, "person": OWNER, "seq": True, "at": 1, "exp": 2}}),
    json.dumps({NONCE: {"agent": "", "ask": ASK_ID, "person": OWNER, "seq": 1, "at": 1, "exp": 2}}),
    json.dumps({NONCE: {"agent": "agent-a", "ask": ASK_ID, "person": OWNER, "seq": 1, "at": 1, "exp": 2, "x": 1}}),
])
async def test_a_binding_entry_that_does_not_decode_refuses_only_the_answer_that_comes_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                            text: str) -> None:
    """#1653: with `approval_bindings` garbled the crashed answer stays used before. A new approval is taken all
    the same (`approval_nonces` alone says what was used): spent without a binding, the entry left as it is, and
    its repeat is used before."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    path = tmp_path / "login" / approvals.BINDINGS_ENTRY
    path.write_text(text)
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == "the signed approval was used before"
        assert await w2.items(timeout=0.3) == []
    finally:
        await w2.inbox.close()
    other, now = b64u(bytes(16)), int(time.time())
    assert _store(tmp_path).claim(other, now + 300, now, binding=BOUND) is True
    assert path.read_text() == text  # a later version's entry, say: never overwritten
    assert other in json.loads((tmp_path / "login" / approvals.NONCES_ENTRY).read_text())
    assert _store(tmp_path).claim(other, now + 300, now + 1, binding=BOUND) is False


async def test_a_missing_binding_leaves_the_nonce_used_before(monkeypatch: pytest.MonkeyPatch,
                                                              tmp_path: Path) -> None:
    """#1653: a nonce spent without a binding (an older host's, a permission verdict's, a removed entry) never
    passes again."""
    card, env, at = await _crashed(monkeypatch, tmp_path)
    (tmp_path / "login" / approvals.BINDINGS_ENTRY).unlink()
    w2 = _next(monkeypatch, tmp_path)
    try:
        await w2.inbox.ensure_connected()
        assert await _deliver(w2, card, env, at) == "the signed approval was used before"
    finally:
        await w2.inbox.close()


def _older_load(text: str) -> dict[str, int]:
    """`NonceStore._load` of the hosts 0.125.0 to 0.132.0, which share the login store with this one."""
    data = json.loads(text)
    if not isinstance(data, dict) or not all(isinstance(v, int) for v in data.values()):
        raise ValueError("approval_nonces does not decode")
    return {str(k): int(v) for k, v in data.items()}


async def test_an_older_host_still_reads_the_used_nonces(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1653: the binding is an entry of its own. `approval_nonces` stays nonce to `exp`, integers only, so an
    older session of the host (it refuses every signed approval when the entry holds anything else) reads it,
    finds the nonce used and may prune and rewrite it."""
    await _crashed(monkeypatch, tmp_path)
    login = tmp_path / "login"
    used = _older_load((login / approvals.NONCES_ENTRY).read_text())
    assert list(used) == [NONCE] and all(type(v) is int for v in used.values())
    (record,) = json.loads((login / approvals.BINDINGS_ENTRY).read_text()).values()
    assert set(record) == {"agent", "ask", "person", "seq", "at", "exp"} and record["exp"] == used[NONCE]
    assert (record["ask"], record["person"], record["seq"]) == (ASK_ID, OWNER, ANSWER_SEQ)


# --- the store itself (approvals.NonceStore) ----------------------------------------------------

def _store(tmp_path: Path) -> NonceStore:
    return NonceStore(keystore.HostFile(tmp_path / "login"))  # a new object: a new process


@pytest.mark.parametrize("change", [{"agent": "agent-b"}, {"ask": "n1:projekt-x:4712"}, {"person": "ann"},
                                    {"seq": ANSWER_SEQ + 1}, {"at": NOW * 1000 + 1}])
def test_a_used_nonce_passes_once_more_only_for_its_own_answer(tmp_path: Path, change: dict[str, Any]) -> None:
    """RT-6.56 step 5: one approval approves one ask once. The binding must match in every field; the same
    process lets no nonce pass twice; another `exp` is another approval."""
    first = _store(tmp_path)
    assert first.claim(NONCE, NOW + 300, NOW, binding=BOUND) is True
    assert first.claim(NONCE, NOW + 300, NOW, binding=BOUND) is False  # the process that spent it
    other = dataclasses.replace(BOUND, **change)
    nxt = _store(tmp_path)
    assert nxt.bound(NONCE, other, NOW + 5) is False and nxt.claim(NONCE, NOW + 300, NOW + 5, binding=other) is False
    assert nxt.claim(NONCE, NOW + 301, NOW + 5, binding=BOUND) is False
    assert nxt.claim(NONCE, NOW + 300, NOW + 5) is False  # without a binding (a permission verdict's claim)
    assert nxt.bound(NONCE, BOUND, NOW + 5) is True and nxt.claim(NONCE, NOW + 300, NOW + 5, binding=BOUND) is True
    assert nxt.claim(NONCE, NOW + 300, NOW + 6, binding=BOUND) is False  # once more, not twice


def test_a_nonce_spent_without_a_binding_never_passes_again(tmp_path: Path) -> None:
    """A permission verdict's nonce (RT-6.13 step 11) and an answer that names no session have no binding."""
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW) is True
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW + 1, binding=BOUND) is False
    other = b64u(bytes(16))
    nameless = dataclasses.replace(BOUND, agent="")
    assert _store(tmp_path).claim(other, NOW + 300, NOW, binding=nameless) is True
    assert _store(tmp_path).claim(other, NOW + 300, NOW + 1, binding=nameless) is False
    assert not (tmp_path / "login" / approvals.BINDINGS_ENTRY).exists()


def test_bindings_go_with_their_nonces_and_a_full_entry_keeps_no_more(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """#1653: a binding is kept until its approval's `exp` plus the skew, as the nonce. With the entry full a new
    approval is still taken, without a binding: told now, and its answer comes no second time."""
    monkeypatch.setattr(approvals, "BINDINGS_MAX", 2)
    store, path = _store(tmp_path), tmp_path / "login" / approvals.BINDINGS_ENTRY
    assert store.claim("a", NOW + 100, NOW, binding=BOUND) and store.claim("b", NOW + 300, NOW, binding=BOUND)
    assert store.claim("c", NOW + 300, NOW, binding=BOUND) is True  # full: spent, not bound
    assert "c" in json.loads((tmp_path / "login" / approvals.NONCES_ENTRY).read_text())
    assert sorted(json.loads(path.read_text())) == ["a", "b"]
    assert _store(tmp_path).claim("c", NOW + 300, NOW + 1, binding=BOUND) is False
    assert _store(tmp_path).claim("b", NOW + 300, NOW + 1, binding=BOUND) is True
    assert store.claim("d", NOW + 300, NOW + 100 + signedobj.SKEW_SEC, binding=BOUND) is True  # a's time is over
    assert sorted(json.loads(path.read_text())) == ["b", "d"]


def test_a_binding_that_cannot_be_written_refuses_no_approval(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1653: the nonce is spent first and the binding after it; a binding that is not written leaves the approval
    taken and its repeat used before."""
    real = keystore.HostFile.save

    def save(self: keystore.HostFile, name: str, value: str) -> None:
        if name == approvals.BINDINGS_ENTRY:
            raise keystore.KeyStoreError("no room")
        real(self, name, value)
    monkeypatch.setattr(keystore.HostFile, "save", save)
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW, binding=BOUND) is True
    monkeypatch.undo()
    assert not (tmp_path / "login" / approvals.BINDINGS_ENTRY).exists()
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW + 1, binding=BOUND) is False


def test_an_approval_whose_time_is_over_is_never_claimed(tmp_path: Path) -> None:
    """A nonce is forgotten at `exp` plus the skew; a claim that comes then (the approval ran out between
    `bound` and `claim`) is refused, with a binding or without, never taken as new."""
    over = NOW + 300 + signedobj.SKEW_SEC
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW, binding=BOUND) is True
    nxt = _store(tmp_path)
    assert nxt.bound(NONCE, BOUND, over - 1) is True and nxt.bound(NONCE, BOUND, over) is False
    assert nxt.claim(NONCE, NOW + 300, over, binding=BOUND) is False and nxt.claim(NONCE, NOW + 300, over) is False
    assert _store(tmp_path).claim(b64u(bytes(16)), NOW + 300, over) is False
    assert _store(tmp_path).claim(NONCE, NOW + 300, over - 1, binding=BOUND) is True


def test_a_lock_that_cannot_be_had_refuses_the_crashed_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl
    import os
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW, binding=BOUND) is True
    monkeypatch.setattr(approvals, "LOCK_SEC", 0.05)
    fd = os.open(tmp_path / "login" / "approval_nonces.lock", os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        nxt = _store(tmp_path)
        assert nxt.bound(NONCE, BOUND, NOW + 1) is False and nxt.claim(NONCE, NOW + 300, NOW + 1, binding=BOUND) is False
    finally:
        os.close(fd)
    assert _store(tmp_path).claim(NONCE, NOW + 300, NOW + 1, binding=BOUND) is True


def test_valid_at_moves_only_the_times_never_the_pin_or_the_signature() -> None:
    """approvals.verify with `valid_at`: the approval's and the certificate's times are held against it; the pin
    is today's, so a key that left the list or a pin that ran out refuses as ever."""
    state = trust.State(True, (trust.Pin(SIGNER, "owner", (OWN.key,), NOW + 86400, NOW - 86400, None),), RP, ORIGIN,
                        MappingProxyType({}))
    raw, later = _effect(), NOW + 300 + 30
    with pytest.raises(signedobj.SignedObjectError) as e:
        approvals.verify(raw, _facts(), state, later)
    assert e.value.rule == "expired"
    assert approvals.verify(raw, _facts(), state, later, valid_at=NOW + 10).nonce == approvals.nonce_of(raw)
    with pytest.raises(signedobj.SignedObjectError) as e:
        approvals.verify(raw, _facts(), state, later, valid_at=NOW + 300)  # the answer came at the end: too late
    assert e.value.rule == "expired"
    gone = trust.State(True, (trust.Pin(SIGNER, "owner", (OWN_PHONE.key,), NOW + 86400, NOW - 86400, None),), RP,
                       ORIGIN, MappingProxyType({}))
    ran_out = trust.State(True, (trust.Pin(SIGNER, "owner", (OWN.key,), later - 1, NOW - 86400, None),), RP, ORIGIN,
                          MappingProxyType({}))
    for bad in (gone, ran_out):
        with pytest.raises(signedobj.SignedObjectError):
            approvals.verify(raw, _facts(), bad, later, valid_at=NOW + 10)


async def test_the_bus_reads_the_crashed_signed_go_back_and_the_next_process_tells_it(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1653 with RT-6.65 step 7, through the bus and its backlog: process 1 takes the signed go 60 (the nonce is
    spent, the durable people position stays at 59) and dies before the hand-over. Process 2 reads 60 back, the same
    stream sequence and server time, and tells it: `via: console`, `signed` and, as RT-6.65 step 5 says of an answer
    read back, `replayed`. It dies after the delivery and before the acknowledgement (nothing in SEEN): process 3
    tells it once more, `replayed` again, so the agent does not take it for a new go. Handed over there, process 4
    reads it back (process 3 died before the marks file was written) and tells nothing."""
    from test_two_people_marks import _reaction_body

    from choirbus import backlog

    path, ns = tmp_path / "m.json", int((time.time() - 30) * 1e9)

    def reply(bus: Any, sseq: int, cseq: int, pending: int = 0) -> str:
        return _reply(bus, ns, sseq, cseq, pending)

    def process(first: bool) -> tuple[World, Any]:
        return _process(monkeypatch, tmp_path, first)

    body = _signed_go(monkeypatch, tmp_path)
    w, bus = process(True)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply(bus, 59, 1), _reaction_body(SEQ + 400, "eyes"))
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", reply(bus, 60, 2), body)
        events = await w.inbox.take(timeout_sec=1, max_events=10)
        assert [(e.kind, e.raw.get("signed")) for e in events] == [("reaction", True)]
        assert backlog.load_marks(path).seq == {"home": 59}  # 60 has not reached the agent
    finally:
        await w.inbox.close()
    for dies, told in (("before the acknowledgement", True), ("before the marks file", True), ("", False)):
        w, bus = process(False)
        try:
            await w.inbox.ensure_connected()
            await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", reply(bus, 60, 1), body)
            await bus._backlog_tick()
            got = await w.items(timeout=1.0 if told else 0.3)
            # read back: `replayed` on the item the agent sees, so a go it may have seen before is not taken for new
            assert [(i.get("via"), i.get("signed"), i.get("replayed"), i.get("from_trusted_human")) for _e, i in got] == (
                [("console", True, True, True)] if told else []), dies
            if dies == "before the marks file":
                monkeypatch.setattr(backlog, "save_marks", lambda p, m: None)
                await w.inbox.ack([e for e, _i in got])
                monkeypatch.undo()
                _pin_again(monkeypatch)
        finally:
            await w.inbox.close()


def _reply(bus: Any, ns: int, sseq: int, cseq: int, pending: int = 0) -> str:
    """The reply subject of the bus's people consumer of home: the same server time each time a sequence comes."""
    return f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{ns + sseq}.{pending}"


def _process(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, first: bool) -> tuple[World, Any]:
    """A process over the bus and its backlog (marks file `m.json`), the login store shared; one after the `first`
    finds the ask open and its backlog whole."""
    from test_two_people_marks import _wired

    w, bus, b = _wired(monkeypatch, tmp_path / "m.json", None if first else {"home": [SEQ]}, ask=False)
    w.port._nonces = NonceStore(keystore.HostFile(tmp_path / "login"))
    if not first:
        attested(bus)
        bus._presence_read = True
        b.cuts_id = "a" * 32
        b.cut = (b.cuts_id, frozenset())
    return w, bus


def _signed_go(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> bytes:
    """The pin, the classed ask and the console answer `go` to it with a real signed approval, as the stream holds
    it."""
    seed = _world(monkeypatch, tmp_path)
    card, env = _approval(seed)
    return json.dumps({"v": 1, "kind": "answer", "ask": SEQ, "choice": "go", "card": card, "name": "Ann",
                       "proof": b64u(env)}).encode()


async def test_a_signed_go_waiting_when_a_no_was_handed_over_does_not_come_at_the_restart(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """#1653 with RT-6.65 steps 4 and 7, through the bus and its backlog: process 1 takes the person's signed go 60
    (the nonce is spent and bound to that answer) and their 👎 61 on the same ask; the 👎 is handed over, the go is
    not, and the process dies: the durable people position stays at 59, 61 is `done`. Process 2 reads both back.
    The 👎 is the person's last word, so the go does not come: the port never gets it, although its binding would
    let the nonce pass once more; the cursor and the durable position pass both."""
    from test_two_people_marks import _reaction_body

    from choirbus import backlog

    path, ns = tmp_path / "m.json", int((time.time() - 30) * 1e9)
    body, no = _signed_go(monkeypatch, tmp_path), _reaction_body(SEQ, "-1")
    w, bus = _process(monkeypatch, tmp_path, True)
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", "bus.hu.home.dembaca", _reply(bus, ns, 59, 1), _reaction_body(SEQ + 400, "eyes"))
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", _reply(bus, ns, 60, 2), body)
        await bus._on_person_deliver("home", f"bus.hu.home.{OWNER}", _reply(bus, ns, 61, 3), no)
        go, down = await w.inbox.take(timeout_sec=1, max_events=10)
        assert (go.raw.get("signed"), go.raw.get("via"), down.raw.get("emoji")) == (True, "console", "-1")
        await w.inbox.ack([down])  # the 👎 reached the agent, the go did not
        marks = backlog.load_marks(path)
        assert marks.seq == {"home": 59} and marks.done == {"home": [61]}
    finally:
        await w.inbox.close()
    (record,) = json.loads((tmp_path / "login" / approvals.BINDINGS_ENTRY).read_text()).values()
    assert (record["ask"], record["person"], record["seq"]) == (ASK_ID, OWNER, 60)  # the go could pass once more
    w, bus = _process(monkeypatch, tmp_path, False)
    answers: list[AnswerEvent] = []
    passed = bus.on_answer
    bus.on_answer = lambda a: (answers.append(a), passed(a))[1]
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", _reply(bus, ns, 60, 1, 1), body)
        await bus._on_person_deliver("home", f"bus.hu.home.{OWNER}", _reply(bus, ns, 61, 2), no)
        await bus._backlog_tick()
        assert await w.items(timeout=0.5) == []
        assert answers == [], "the go went on past the person's no"
        assert bus._last_seq["hu.home"] == 61 and backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w.inbox.close()


def _pin_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """monkeypatch.undo took the pin with it: the host pins the owner's key as before."""
    from test_signed_approval_answer import _pin
    _pin(monkeypatch)
