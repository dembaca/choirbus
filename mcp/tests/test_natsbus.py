"""The NATS transport (natsbus.py, ADR-014 point 16): unit tests, and tests against a real
nats-server 2.15.3 (CB_NATS_SERVER=<path>, or on PATH). The server tests are skipped unless
CB_TEST_NATS=1; with it, a missing binary is a failure, not a skip (CI sets it).
"""

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import shutil
import socket
import ssl
import struct
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from bus_testrig import natsproc
import nats
import nkeys
import pytest
from nats.aio.client import Client as NatsClient
from nats.errors import AuthorizationError

from choirbus import a2a, natsbus, reconnect
from choirbus.login import LoginError, NKey
from choirbus.natsbus import (
    Event,
    GapTracker,
    Message,
    CARD_ASKS_MAX,
    CARD_BRANCH_MAX,
    CARD_EPOCH_MAX,
    CARD_EPOCH_MIN,
    CARD_MODEL_MAX,
    CARD_PROJECT_MAX,
    CARD_TASK_MAX,
    MessageError,
    NatsBus,
    Notice,
    NameMismatch,
    NatsSettings,
    PresenceCard,
    agent_name,
    build_hello,
    card_asks,
    card_branch,
    card_epoch,
    card_harness,
    card_text,
    crown_candidates,
    decode_machine,
    decode_notice,
    crown_holder,
    decode,
    decode_attestation,
    decode_presence,
    decode_presence_bot,
    decode_presence_card,
    decode_presence_name,
    encode,
    encode_claim,
    encode_machine,
    encode_presence,
    link_tag,
    machine_subject,
    owner_of_token,
    owner_token,
    parse_ack,
)

# The same vector as services/auth/internal/callout/name_test.go.
VECTOR_NKEY = "UDXU4RCSJNZOIQHZNWXHXORDPRTGNJAHAHFRGZNEEJCPQTT2M7NLCNF4"
VECTOR_NAME = "7jdioaymoy77vybfzcvze3fc4"  # 25 characters, no prefix (#274)


# --- unit: the name -------------------------------------------------------------------------

def test_agent_name_vector() -> None:
    assert agent_name("alice", VECTOR_NKEY, prefix="") == VECTOR_NAME
    assert agent_name("alice", VECTOR_NKEY) == VECTOR_NAME  # no prefix by default (#274)
    assert agent_name("alice", VECTOR_NKEY, prefix="agent-") == "agent-" + VECTOR_NAME
    assert agent_name("alice", VECTOR_NKEY, prefix="x-") == "x-" + VECTOR_NAME
    assert len(VECTOR_NAME) == natsbus.NAME_HASH_LEN == 25  # never a Mattermost id's 26
    assert agent_name("Alice", VECTOR_NKEY) != VECTOR_NAME  # the owner is not normalised, as in Go
    # A session part (#163, RT-6.36): two sessions of one owner on one shared key are two
    # names; the login service's vector is the same.
    assert agent_name("alice", VECTOR_NKEY, prefix="", session="abcdefghijklmnopqrstuvwxyz") \
        == "eadecaajdhhzsahypvqfemgyp"


class _RecordingWaits:
    """A wait iterator that records how often it was pulled, without sleeping."""

    def __init__(self, cap: float) -> None:
        self.cap = cap
        self.pulls = 0

    def __iter__(self) -> "_RecordingWaits":
        return self

    def __next__(self) -> float:
        self.pulls += 1
        return 0.0


def test_a_login_failure_backs_off_slower_than_a_server_that_is_away(monkeypatch) -> None:
    """#222 review, #1819 (RT-6.36 step 2): while the server does not answer, a reconnect takes
    reconnect.Schedule's waits; a login failure may need a human or a restarted login service and
    keeps the slower growth to 30 s."""
    made: list[_RecordingWaits] = []
    server_pulls: list[float] = []

    def fake_waits(jitter: Any = None, *, cap: float = natsbus.LOGIN_RECONNECT_MAX_SEC) -> Any:
        waits = _RecordingWaits(cap)
        made.append(waits)
        return waits

    def fake_wait(self: Any, now: float) -> float:
        server_pulls.append(now)
        return 0.0

    monkeypatch.setattr(natsbus, "reconnect_waits", fake_waits)
    monkeypatch.setattr(reconnect.Schedule, "wait", fake_wait)

    async def run(exc: Exception) -> tuple[int, int]:
        made.clear()
        server_pulls.clear()
        bus = natsbus.NatsBus.__new__(natsbus.NatsBus)
        bus._stopping = False
        bus._wake = asyncio.Event()
        bus._planned = False
        bus._close_chosen = False
        bus._lost = False
        bus._stood = False
        bus._looks_until = 0.0
        bus._gap_task = None
        bus._ready = asyncio.Event()
        bus._send_lock = asyncio.Lock()
        bus._reconnect = reconnect.Schedule()
        bus._up_at = bus._dial_at = 0.0
        bus._renew_task = None
        bus.too_large = False
        calls = []

        async def fake_open() -> None:
            calls.append(1)
            if len(calls) >= 2:  # two failures say which wait it took; then stop
                bus._stopping = True
            raise exc

        async def fake_close() -> None:
            return

        bus._open = fake_open  # type: ignore[method-assign]
        bus._close_old = fake_close  # type: ignore[method-assign]
        bus._wake.set()
        await asyncio.wait_for(bus._supervise(), 5)
        return len(server_pulls), sum(w.pulls for w in made if w.cap == natsbus.LOGIN_RECONNECT_MAX_SEC)

    cases = ((ConnectionError("the server is down"), False),
             (natsbus.LoginError("the login failed"), True),
             (AuthorizationError(), True),  # the auth callout refused the credential
             (nats.errors.Error("nats: 'Authorization Violation'"), True))  # the handshake
    for exc, login_expected in cases:
        server, login = asyncio.run(run(exc))
        # The first attempt after a drop waits on the jittered server schedule; a login
        # failure then takes the slower one.
        assert server >= 1, (exc, server, login)
        assert (login >= 1) is login_expected, (exc, server, login)
        assert server == (1 if login_expected else 3), (exc, server, login)


def test_the_login_failure_wait_doubles_to_thirty_seconds() -> None:
    """#222: after a failed login the wait starts at a second and doubles to 30 s, each stretched
    by 0.5 to 1.0; a server that is away takes reconnect.Schedule's waits (#1819, test_reconnect)."""
    waits = natsbus.reconnect_waits(jitter=lambda: 1.0)
    assert [next(waits) for _ in range(7)] == [1.0, 2.0, 4.0, 8.0, 16.0, 30.0, 30.0]
    # The jitter only stretches a wait below the cap.
    stretched = natsbus.reconnect_waits(jitter=lambda: 0.5)
    assert [next(stretched) for _ in range(3)] == [0.5, 1.0, 2.0]


# --- unit: message format v1 ----------------------------------------------------------------

def test_roundtrip_post_reaction_unreaction() -> None:
    post = Message("post", "héllo", root=7, props={"x_a": "b", "x_n": 3, "x_ok": True})
    assert decode(encode(post)) == post
    assert json.loads(encode(post)) == {"v": 1, "kind": "post", "text": "héllo", "root": 7, "ref": None,
                                        "emoji": None, "props": {"x_a": "b", "x_n": 3, "x_ok": True}}
    for kind in ("reaction", "unreaction"):
        r = Message(kind, ref=12, emoji="thumbsup")
        assert decode(encode(r)) == r
        assert json.loads(encode(r))["text"] == ""


@pytest.mark.parametrize("body", [
    b"", b"[]", b"null", b"not json", b'{"kind":"post","text":"x"}',  # no version
    b'{"v":2,"kind":"post","text":"x"}', b'{"v":"1","kind":"post","text":"x"}',
    b'{"v":true,"kind":"post","text":"x"}', b'{"v":1.0,"kind":"nope","text":"x"}',
    b'{"v":1,"kind":"post","text":5}', b'{"v":1,"kind":"post","text":"x","root":"3"}',
    b'{"v":1,"kind":"post","text":"x","root":0}', b'{"v":1,"kind":"post","text":"x","root":true}',
    b'{"v":1,"kind":"post","text":"x","props":[]}', b'{"v":1,"kind":"post","text":"x","props":{"a":[1]}}',
    b'{"v":1,"kind":"post","text":"x","props":{"a":null}}',
    b'{"v":1,"kind":"post","text":"x","emoji":"x"}',
    b'{"v":1,"kind":"reaction","text":"","emoji":"x"}',  # no ref
    b'{"v":1,"kind":"reaction","text":"","ref":3}',  # no emoji
    b'{"v":1,"kind":"reaction","text":"hi","ref":3,"emoji":"x"}',
    b'{"v":1,"kind":"unreaction","text":"","ref":"3","emoji":"x"}',
    b'{"v":1,"kind":"post","text":"' + b"a" * natsbus.MAX_BODY + b'"}',  # too big
])
def test_decode_rejects(body: bytes) -> None:
    with pytest.raises(MessageError):
        decode(body)


def test_decode_error_holds_no_content() -> None:
    with pytest.raises(MessageError) as ei:
        decode(b'{"v":1,"kind":"post","text":"SECRET-CONTENT","root":"x"}')
    assert "SECRET-CONTENT" not in str(ei.value)


def test_a_message_get_answer_is_no_attestation() -> None:
    """The server checks a request's reply subject against no publish permission, so an
    answer can land on presence.attest.* (RT-6.36 step 1, #90). With direct get off, what
    arrives is the message-get answer: JSON with the key's value base64 inside. The strict
    decoder refuses it, so the route writes noise, never a forged attestation."""
    value = b'{"agent":"victim","owner":{"anchor":"alice"},"trusted":[],"cut":false,"iat":1,"exp":2}'
    answer = (b'{"message":{"subject":"$KV.BUS_BRIDGE.k1","seq":1,"data":"' +
              base64.b64encode(value) + b'"}}')
    with pytest.raises(MessageError):
        decode_attestation(answer, "victim")
    # the value on its own is no attestation either: it is not v1 (no "v": 1)
    with pytest.raises(MessageError):
        decode_attestation(value, "victim")


def test_encode_rejects_too_big_and_malformed() -> None:
    with pytest.raises(MessageError):
        encode(Message("post", "a" * natsbus.MAX_BODY))
    with pytest.raises(MessageError):
        encode(Message("reaction", ref=None, emoji="x"))
    with pytest.raises(MessageError):
        encode(Message("post", "x", props={"a": [1]}))  # type: ignore[dict-item]
    assert len(encode(Message("post", "a" * (natsbus.MAX_BODY - 100)))) <= natsbus.MAX_BODY


def test_sender_in_body_is_ignored() -> None:
    m = decode(b'{"v":1,"kind":"post","text":"x","sender":"alice","from":"alice","user":"alice"}')
    assert m == Message("post", "x")
    assert not hasattr(m, "sender")


def test_the_owner_token_of_a_presence_subject() -> None:
    """RT-6.37: the owner rides in the presence subject `<presence>.<owner>.<name>`, as Go's
    ownerToken writes it: "." as "~" (no subject token holds "."; no username holds "~")."""
    for owner, token in (("alice", "alice"), ("andreas.dembach", "andreas~dembach"), ("a_b-c", "a_b-c"),
                         ("a.b.", "a~b~")):
        assert owner_token(owner) == token and owner_of_token(token) == owner
    assert owner_token("a.b") != owner_token("a_b")  # two owners never become one
    assert owner_of_token("-") == "" and owner_of_token("a.b") == "" and owner_of_token("") == ""


@pytest.mark.parametrize("owner", ["Alice", "ALICE", "alice ", " alice", "al\nice", "alice\n", "äl", ""])
def test_an_owner_counts_only_in_the_one_form_the_bus_compares(owner: str) -> None:
    """RT-6.37: one namespace. The owner is compared with Mattermost usernames
    (CB_TRUSTED_HUMANS, the owners of Mattermost bots), which are lower case; nothing is
    normalised, so an owner in any other form gets the token "-" and is no owner: two
    owners never become one."""
    assert owner_token(owner) == "-"
    assert owner_of_token(owner) == ""


def test_presence_and_claim_bodies() -> None:
    for s in ("online", "away", "bye"):
        assert decode_presence(encode_presence(s)) == s
    assert encode_claim() == b'{"v":1}'
    for bad in (b'{"v":1}', b'{"v":1,"status":"gone"}', b'{"v":2,"status":"online"}', b"[]"):
        with pytest.raises(MessageError):
            decode_presence(bad)
    with pytest.raises(MessageError):
        encode_presence("gone")


BOT = "a1b2c3d4e5f6g7h8i9j0k1l2m3"


def test_presence_names_its_bot() -> None:
    """RT-6.37: the presence body may carry the Mattermost bot's id; a bad one never drops the status."""
    assert encode_presence("online") == b'{"v":1,"status":"online"}'  # no key without a bot
    body = encode_presence("away", BOT)
    assert decode_presence(body) == "away" and decode_presence_bot(body) == BOT
    assert decode_presence_bot(encode_presence("online")) == ""
    for bad in ("short", BOT.upper(), BOT + "x", " " + BOT, 7, None, [BOT], ""):
        raw = json.dumps({"v": 1, "status": "online", "bot": bad}).encode()
        assert decode_presence(raw) == "online" and decode_presence_bot(raw) == ""
    assert decode_presence_bot(b"junk") == ""


def test_the_machine_record_subject_and_body() -> None:
    """#1623: the record that states on which machine an agent runs, beside the presence, the
    owner token pinned the same way; a body the console cannot show whole states nothing."""
    assert machine_subject("presence", "andreas.dembach", "agent-x") == "presence.machine.andreas~dembach.agent-x"
    assert machine_subject("presence", "", "agent-x") == "presence.machine.-.agent-x"
    body = encode_machine("Kubernetes · choirbus")
    assert decode_machine(body) == "Kubernetes · choirbus"
    assert decode_machine(encode_machine("x" * 80)) == "x" * 80
    assert decode_machine(encode_machine(None)) == ""  # the record that removes a name
    assert decode_machine(encode_machine("Küche")) == "Küche"  # any alphabet, as name_of states it
    for bad in (b"junk", b"[]", b'{"v":2,"machine":"m"}', b'{"v":1}', b'{"v":1,"machine":""}',
                b'{"v":1,"machine":"a\\tb"}', b'{"v":1,"machine":7}',
                json.dumps({"v": 1, "machine": "x" * 81}).encode()):
        assert decode_machine(bad) is None, bad


def test_a_machine_name_that_does_not_fit_is_never_sent() -> None:
    with pytest.raises(MessageError):
        encode_machine("x" * 3841)


def test_presence_states_its_bots_username() -> None:
    """ADR-015 (the operator console's card name): the presence may carry the bot's
    username beside its id; a bad one is ignored and never drops the status."""
    body = encode_presence("online", BOT, "agent-himalia-nats-pilo-772844")
    assert json.loads(body) == {"v": 1, "status": "online", "bot": BOT,
                                "name": "agent-himalia-nats-pilo-772844"}
    assert decode_presence_name(body) == "agent-himalia-nats-pilo-772844"
    assert decode_presence_name(encode_presence("online", BOT)) == ""
    for bad in ("Agent-X", "-x", "a" * 65, "a b", 7, None, ["a"], ""):
        raw = json.dumps({"v": 1, "status": "online", "name": bad}).encode()
        assert decode_presence(raw) == "online" and decode_presence_name(raw) == ""
    assert decode_presence_name(b"junk") == ""


def test_link_tag_is_the_start_of_the_hash_part() -> None:
    name = "abcdefghijklmnopqrstuvwxy"  # 25 characters, no prefix (#274)
    assert link_tag(name) == "abcdefghijklmnop" and link_tag(VECTOR_NAME) == VECTOR_NAME[:16]
    assert link_tag("agent-" + name) == "abcdefghijklmnop"  # a configured prefix
    assert link_tag("agent-short") == "" and link_tag("") == ""
    assert link_tag("a" * 24) == "" and link_tag("a" * 25) == "a" * 16


def test_a_bus_names_no_bot_in_its_presence() -> None:
    """#902: no session has a Mattermost bot (ADR-032): nothing links one, the presence names none."""
    bus, _ = _unit_bus()
    assert bus._bot == "" and not hasattr(bus, "link_bot")
    assert decode_presence_bot(bus._presence_body("online")) == ""


# --- unit: JetStream metadata, gaps, crown, CONNECT --------------------------------------------

def test_parse_ack() -> None:
    a = parse_ack("$JS.ACK.BUS.c1.1.17.5.1795388483779185000.0")
    assert a is not None and (a.stream_seq, a.consumer_seq) == (17, 5)
    assert a.time == pytest.approx(1795388483.779185)
    b = parse_ack("$JS.ACK._.HASH.BUS.c1.1.18.6.1795388483779185000.2.tok")
    assert b is not None and (b.stream_seq, b.consumer_seq) == (18, 6)
    assert (a.pending, b.pending) == (0, 2)
    c = parse_ack("$JS.ACK.PRESENCE.c1.1.18.6.1795388483779185000.41")
    assert c is not None and c.pending == 41
    d = parse_ack("$JS.ACK.dom.HASH.PRESENCE.c1.1.18.6.1795388483779185000.7")  # domain form, 11 tokens
    assert d is not None and d.pending == 7 and d.stream_seq == 18
    for bad in ("$JS.ACK.BUS.c1.1.17.5.1795388483779185000.x", "$JS.ACK.BUS.c1.1.17.5.1795388483779185000.-1"):
        assert parse_ack(bad) is None
    for bad in (None, "", "reply", "$JS.ACK.BUS.c1", "$JS.ACK.BUS.c1.1.x.5.1.0", "_INBOX.a.b",
                "$JS.ACK.BUS.c1.1.0.5.1795388483779185000.0"):
        assert parse_ack(bad) is None


def test_gap_tracker() -> None:
    g = GapTracker()
    assert not g.observe("a", 5)  # the first one is the baseline
    assert not g.observe("a", 6)
    assert g.observe("a", 8)  # 7 is lost
    assert not g.observe("a", 9)
    assert not g.observe("b", 1)  # the subjects are independent
    g.reset()
    assert not g.observe("a", 40)


def _settings(**kw: Any) -> NatsSettings:
    base: dict[str, Any] = {"servers": ("nats://127.0.0.1:1",), "home": "home"}
    base.update(kw)
    return NatsSettings(**base)


class FakeLogin:
    def __init__(self, hook: Callable[[int], Awaitable[None]] | None = None) -> None:
        self.calls = 0
        self.hook = hook
        self.kp = nkeys.from_seed(nkeys.encode_seed(os.urandom(32), nkeys.PREFIX_BYTE_USER))

    async def access_token(self) -> str:
        self.calls += 1
        if self.hook:
            await self.hook(self.calls)
        return f"tok-{self.calls}"

    def nkey(self) -> NKey:
        kp = self.kp
        return NKey(public_key=bytes(kp.public_key).decode(), sign=lambda n: bytes(kp.sign(n)))


_BUS_KW = ("gap_reconnect_sec", "renew_sec", "on_fatal", "heartbeat_sec", "send_wait_sec", "since", "on_since")


def _unit_bus(**kw: Any) -> tuple[NatsBus, list[Event]]:
    events: list[Event] = []
    bus_kw = {k: kw.pop(k) for k in _BUS_KW if k in kw}
    bus = NatsBus(_settings(**kw), FakeLogin(), "alice", events.append, **bus_kw)
    return bus, events


def _reply(bus: NatsBus, where: str, sseq: int, cseq: int, t: float | None = None) -> str:
    """The JetStream reply subject of the bus's own consumer for `where`."""
    consumer = f"{bus.name}_dm" if where == "@dm" else f"{bus.name}_ch_{where}"
    return f"$JS.ACK.BUS.{consumer}.1.{sseq}.{cseq}.{int((time.time() if t is None else t) * 1e9)}.0"


def _seqs(since: Mapping[str, tuple[int, int]]) -> dict[str, int]:
    """A cursor's sequences, as the hello and the login service read them (#213)."""
    return {key: pair[0] for key, pair in since.items()}


def _presence_reply(bus: NatsBus, sseq: int, cseq: int, t: float) -> str:
    return f"$JS.ACK.PRESENCE.{bus.name}_presence.1.{sseq}.{cseq}.{int(t * 1e9)}.0"


class FakeMsg:
    def __init__(self, subject: str, reply: str | None, data: bytes) -> None:
        self.subject, self.reply, self.data = subject, reply, data


def test_the_claim_order_is_the_server_time_then_the_sequence() -> None:
    """RT-6.38 step 1 (H2): a stream made anew restarts its sequence, so the sequence alone is
    no order between agents: A's old claim (seq 500) stays before C's new one (seq 100)."""
    now = 1000.0
    pres = {"a": (now - 10, "online"), "c": (now - 10, "online")}
    claims, at = {"a": 500, "c": 100}, {"a": now - 5000, "c": now - 100}
    assert crown_candidates(claims, pres, now, None, 90.0, at) == ["a", "c"]
    assert crown_candidates(claims, pres, now) == ["c", "a"]  # by the sequence alone, the old rule
    at = {"a": now - 100, "c": now - 100}  # the same time: the sequence decides
    assert crown_candidates(claims, pres, now, None, 90.0, at) == ["c", "a"]


async def test_a_claim_older_than_the_consumer_made_anew_is_forgotten_and_claimed_again() -> None:
    """RT-6.38 step 1 (H2): when the presence consumer starts over (its delivery number
    falls back), remembered claims are gone from the stream: this agent's own is missing
    and the tick claims again."""
    bus, _ = _unit_bus()
    await _claim(bus, bus.name, "home", 500, T0 - 1000)
    await _claim(bus, "agent-b", "home", 501, T0 - 900)
    assert bus.claimed("home", bus.name)
    await bus._on_presence_msg(FakeMsg("presence.member.home.agent-b", _presence_reply(bus, 600, 1, T0),
                                       encode_claim()))  # delivery number 1 again: made anew
    assert not bus.claimed("home", bus.name) and not bus.claimed("home", "agent-b")
    await _claim(bus, "agent-c", "home", 601, T0)
    assert bus.claimed("home", "agent-c") and bus.claim_info("home").get(bus.name) is None


async def test_the_echo_of_the_own_presence_is_timed_by_the_monotonic_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 2 (H3): the age of the last own presence delivered, never server time."""
    mono = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    bus, _ = _unit_bus()
    mono[0] += 80
    assert bus.own_echo_age() == 80
    await _presence(bus, "agent-other", 1, T0)
    assert bus.own_echo_age() == 80  # somebody else's presence is no echo of ours
    await _presence(bus, bus.name, 2, T0 + 1)
    assert bus.own_echo_age() == 0
    mono[0] += 30
    assert bus.own_echo_age() == 30


async def test_the_own_echo_proof_age_is_the_larger_of_the_monotonic_and_the_wall_age(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 2 (#539, ADR-007 amendment 2 point 1): the crown's bound counts the echo's age
    as the larger of its monotonic and its wall-clock age, so a sleep (the monotonic clock stopped)
    counts; a wall clock set back past the echo gives infinity: expired, it keeps nothing."""
    mono, wall = [100.0], [5_000.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    monkeypatch.setattr(time, "time", lambda: wall[0])
    bus, _ = _unit_bus()
    await _presence(bus, bus.name, 1, T0)
    assert bus.own_echo_proof_age() == 0
    mono[0] += 30
    wall[0] += 30
    assert bus.own_echo_proof_age() == 30
    wall[0] += 600  # a sleep: the wall clock ran on, the monotonic one stood still
    assert bus.own_echo_age() == 30 and bus.own_echo_proof_age() == 630
    mono[0] += 1000  # a wall clock set back by less than the monotonic age: the monotonic age
    wall[0] -= 600
    assert bus.own_echo_proof_age() == 1030
    wall[0] -= 100  # set back past the echo: a negative wall age
    assert bus.own_echo_proof_age() == float("inf")


async def test_a_missing_own_echo_triggers_one_reconnect(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 2: no echo of the own presence past OWN_ECHO_SEC while connected: one
    reconnect, not more within the gap interval; a normal echo: none."""
    mono = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    bus, _ = _unit_bus()
    bus._connected = True
    mono[0] += natsbus.OWN_ECHO_SEC - 1
    bus._check_own_echo()
    assert not bus._wake.is_set()  # still within the window
    await _presence(bus, bus.name, 1, T0)  # the echo comes
    mono[0] += natsbus.OWN_ECHO_SEC - 1
    bus._check_own_echo()
    assert not bus._wake.is_set()
    mono[0] += 2  # now missing past the window
    bus._check_own_echo()
    assert bus._wake.is_set()
    bus._wake.clear()
    mono[0] += 5
    bus._check_own_echo()  # the same outage: no second reconnect
    assert not bus._wake.is_set()
    bus._connected = False
    mono[0] += 1000
    bus._check_own_echo()  # not connected: the supervisor is at it already
    assert not bus._wake.is_set()


async def test_an_echo_a_reconnect_does_not_bring_back_backs_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.38 step 2: when the echo stays away after reconnects, the wait doubles up to the
    credential renewal (no reconnect in every window); a real echo resets it; a refused
    presence subject (another release of the login service) reconnects never."""
    mono = [100.0]
    monkeypatch.setattr(time, "monotonic", lambda: mono[0])
    bus, _ = _unit_bus()
    bus._connected = True
    times: list[float] = []
    for _ in range(int(20 * 60 / 5)):  # 20 minutes, a beat every 5 s
        mono[0] += 5
        bus._check_own_echo()
        if bus._wake.is_set():
            bus._wake.clear()
            times.append(mono[0])
            bus._own_echo = mono[0]  # _open of the reconnect gives a new window, no echo comes
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert 2 <= len(times) <= 5, times
    assert all(b > a for a, b in zip(gaps, gaps[1:], strict=False)), gaps  # each wait longer than the last
    assert max(gaps) <= natsbus.RENEW_SEC + 5
    await _presence(bus, bus.name, 1, T0)  # a real echo: the next outage starts afresh
    assert bus._echo_backoff == 0.0
    bus._denied = [bus._presence_subject]
    mono[0] += 10_000
    bus._check_own_echo()
    assert not bus._wake.is_set()  # refused: a reconnect cures nothing


async def test_the_heartbeat_checks_the_own_echo() -> None:
    """RT-6.38 step 2: the heartbeat loop asks for the reconnect when the echo is missing."""
    bus, _ = _unit_bus(heartbeat_sec=0.01)
    bus._connected = True
    bus._own_echo = time.monotonic() - natsbus.OWN_ECHO_SEC - 1
    task = asyncio.create_task(bus._heartbeat())
    try:
        await asyncio.wait_for(bus._wake.wait(), 2)
    finally:
        task.cancel()


async def test_an_early_presence_asked_while_disconnected_goes_out_on_the_reconnect(monkeypatch) -> None:
    """#699: presence_soon while the bus is not connected is kept, not consumed: once the bus is
    back, the presence goes out within PRESENCE_RETRY_SEC, not at the next heartbeat (an hour
    here). Before, the pass cleared the request and sent nothing."""
    monkeypatch.setattr(natsbus, "PRESENCE_RETRY_SEC", 0.05)
    bus, _ = _unit_bus(heartbeat_sec=3600)
    sent: list[str] = []

    class Nc:
        async def publish(self, subject: str, data: bytes, headers: dict[str, str] | None = None) -> None:
            if ".machine." not in subject:  # #1623: the machine record's own task
                sent.append(subject)  # the own presence carries the id of its sending (RT-6.13 step 7)

    bus._nc = Nc()  # type: ignore[assignment]
    bus._connected = False
    bus._own_echo = time.monotonic()
    bus._loop = asyncio.get_running_loop()
    task = asyncio.create_task(bus._heartbeat())
    try:
        bus.presence_soon()
        await asyncio.sleep(0.2)
        assert sent == []  # not connected: nothing out, and the request kept
        bus._connected = True
        for _ in range(40):
            if sent:
                break
            await asyncio.sleep(0.05)
        assert sent == [bus._presence_subject]
    finally:
        task.cancel()


def test_the_gap_between_early_presences_grows_with_the_agents_on_the_bus() -> None:
    """#1644, RT-6.37 step 1: 2 s up to 20 agents, linear above, at most the heartbeat's 30 s; so all agents
    together send at most ten early presences a second up to 300 agents."""
    gap = natsbus.presence_gap
    assert [gap(n) for n in (0, 1, 10, 20, 21, 50, 100, 300, 1000)] == [2, 2, 2, 2, 2.1, 5, 10, 30, 30]
    assert max(n / gap(n) for n in range(1, 301)) <= 10.0001


async def test_the_agents_counted_for_the_gap_are_those_on_the_bus() -> None:
    bus, _ = _unit_bus()
    await _presence(bus, "agent-old", 1, T0)
    late = T0 + natsbus.PRESENCE_FRESH_SEC
    for i, status in enumerate(("online", "away", "bye"), 2):
        await _presence(bus, f"agent-{status}", i, late, status=status)
    assert bus._agents_here() == 2


@pytest.mark.parametrize("gap, heartbeat, most", [(0.3, 30.0, 0.29), (0.3, 0.4, 0.29)])
async def test_two_posts_in_a_row_send_two_presences_and_the_gap_delays_no_heartbeat(
        monkeypatch: pytest.MonkeyPatch, gap: float, heartbeat: float, most: float) -> None:
    """#1644, RT-6.37 step 1: the first post's presence goes out at once, the second's after the gap; the
    heartbeat after them comes a heartbeat after the last presence, the gap not added to it. The gap is the
    one for the agents on the bus."""
    counted: list[int] = []
    monkeypatch.setattr(natsbus, "presence_gap", lambda agents: counted.append(agents) or gap)
    bus, _ = _unit_bus(heartbeat_sec=heartbeat)
    for i, status in enumerate(("online", "away", "online", "bye"), 1):
        await _presence(bus, f"agent-{i}", i, T0, status=status)
    sent: list[float] = []

    class Nc:
        async def publish(self, subject: str, data: bytes, headers: dict[str, str] | None = None) -> None:
            if ".machine." not in subject:  # #1623: the machine record is no presence
                sent.append(time.monotonic())

    bus._nc = Nc()  # type: ignore[assignment]
    bus._connected = True
    bus._own_echo = time.monotonic()
    bus._loop = asyncio.get_running_loop()
    task = asyncio.create_task(bus._heartbeat())
    try:
        start = time.monotonic()
        bus.presence_soon()
        await asyncio.sleep(0.1)
        assert len(sent) == 1 and sent[0] - start < 0.1
        bus.presence_soon()
        bus.presence_soon()
        await asyncio.sleep(gap + 0.1)
        assert len(sent) == 2 and sent[1] - sent[0] >= most
        assert counted == [3, 3]
        if heartbeat < 1:
            await asyncio.sleep(heartbeat)
            assert len(sent) == 3 and heartbeat - 0.05 <= sent[2] - sent[1] < gap + heartbeat - 0.05
    finally:
        task.cancel()


async def test_forgetting_the_claims_unsyncs_until_the_replay_is_read() -> None:
    """RT-6.38 step 1: after the consumer is made anew the view is not synced until a
    delivery with pending 0, so a tick in the replay window does not claim."""
    bus, _ = _unit_bus()
    await _claim(bus, bus.name, "home", 500, T0 - 1000)
    assert bus.synced  # pending 0
    replay = _presence_reply(bus, 600, 1, T0)[:-1] + "3"  # delivery number 1 again, 3 still pending
    await bus._on_presence_msg(FakeMsg("presence.member.home.agent-b", replay, encode_claim()))
    assert not bus.synced and not bus.claimed("home", bus.name)
    await bus._on_presence_msg(FakeMsg("presence.member.home.agent-b", _presence_reply(bus, 603, 4, T0),
                                       encode_claim()))
    assert bus.synced


def test_crown_rule() -> None:
    now = 1000.0
    pres = {"a": (now - 10, "online"), "b": (now - 10, "online"), "c": (now - 10, "online")}
    assert crown_holder({}, pres, now) is None
    assert crown_holder({"b": 20, "a": 30, "c": 10}, pres, now) == "c"  # the lowest sequence
    assert crown_holder({"b": 20, "a": 30}, {**pres, "b": (now - 89, "online")}, now) == "b"  # fresh
    assert crown_holder({"b": 20, "a": 30}, {**pres, "b": (now - 90, "online")}, now) == "a"  # stale
    assert crown_holder({"b": 20, "a": 30}, {**pres, "b": (now - 1, "bye")}, now) == "a"  # signed off
    assert crown_holder({"b": 20, "a": 30}, {"a": pres["a"]}, now) == "a"  # no presence at all
    assert crown_holder({"b": 20}, {"b": (now - 100, "away")}, now) is None
    assert crown_holder({"b": 20, "a": 30}, {**pres, "b": (now - 10, "away")}, now) == "b"  # away is alive
    # A renewed claim is a new, higher sequence: the crown moves back.
    assert crown_holder({"b": 20, "a": 30}, pres, now) == "b"
    assert crown_holder({"b": 40, "a": 30}, pres, now) == "a"


def test_hello_json() -> None:
    h = json.loads(build_hello("T", "home", ("g1", "g2"), True, {"home": 5, "g1": 0, "other": 9}))
    assert h == {"token": "T", "home": "home", "guests": ["g1", "g2"], "lobby": True,
                 "since": {"home": 5, "other": 9}}
    assert json.loads(build_hello("T", "home", (), False, {})) == {"token": "T", "home": "home"}
    # #428: the lobby's channel crosses too, so the login service can name a mismatch with its
    # CB_AUTH_LOBBY instead of granting nothing in silence.
    assert json.loads(build_hello("T", "home", (), False, {}, remarks=True))["remarks"] is True  # RT-6.11 step 14
    h = json.loads(build_hello("T", "home", (), True, {}, lobby_name="agents"))
    assert h["lobby"] is True and h["lobby_name"] == "agents"
    assert "lobby_name" not in json.loads(build_hello("T", "home", (), False, {}, lobby_name="agents"))


async def test_unit_deliver_drops_and_gap(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    bus, events = _unit_bus()
    bus.name  # noqa: B018
    ok = encode(Message("post", "SECRET-TEXT"))
    subj = "bus.ch.home.agent-x"
    await bus._on_deliver("home", subj, None, ok)  # no JetStream metadata
    await bus._on_deliver("home", subj, _reply(bus, "home", 10, 1), b"SECRET-TEXT not json")  # malformed
    await bus._on_deliver("home", "bus.ch.other.agent-x", _reply(bus, "home", 11, 2), ok)  # wrong channel
    await bus._on_deliver("home", "bus.ch.home.a.b", _reply(bus, "home", 11, 3), ok)  # too many tokens
    assert events == []
    assert "SECRET-TEXT" not in caplog.text
    await bus._on_deliver("home", subj, _reply(bus, "home", 12, 4), ok)
    assert [(e.where, e.sender, e.stream_seq) for e in events] == [("home", "agent-x", 12)]
    await bus._on_deliver("home", subj, _reply(bus, "home", 12, 5), ok)  # a repeat of 12: dropped
    assert len(events) == 1 and _seqs(bus.since()) == {"home": 12}
    # consumer sequence 5 -> 7: a gap. The message is dropped, `since` stays, a reconnect is asked for.
    assert not bus._wake.is_set()
    await bus._on_deliver("home", subj, _reply(bus, "home", 14, 7), ok)
    assert len(events) == 1 and _seqs(bus.since()) == {"home": 12} and bus._wake.is_set()
    await bus._on_deliver("home", subj, _reply(bus, "home", 15, 8), ok)  # still dropped until the reconnect
    assert len(events) == 1
    # A second gap within the interval: no second reconnect now, but the channel stays
    # stale and a reconnect is scheduled for when the interval is over (never lost for good).
    bus._wake.clear()
    await bus._on_deliver("home", subj, _reply(bus, "home", 20, 12), ok)
    assert not bus._wake.is_set() and len(events) == 1 and _seqs(bus.since()) == {"home": 12}
    assert "home" in bus._stale and bus._gap_task is not None and not bus._gap_task.done()
    bus._gap_task.cancel()


async def test_gap_within_the_limit_reconnects_when_the_wait_is_over() -> None:
    bus, events = _unit_bus(gap_reconnect_sec=0.2)
    ok = encode(Message("post", "x"))
    subj = "bus.ch.home.agent-x"
    await bus._on_deliver("home", subj, _reply(bus, "home", 1, 1), ok)
    await bus._on_deliver("home", subj, _reply(bus, "home", 3, 3), ok)  # gap: reconnect now
    assert bus._wake.is_set()
    bus._wake.clear()
    await bus._on_deliver("home", subj, _reply(bus, "home", 5, 5), ok)  # gap within 0.2 s: held back
    assert not bus._wake.is_set() and "home" in bus._stale and len(events) == 1
    await asyncio.wait_for(bus._wake.wait(), 2)  # the wait is over: the reconnect is asked for
    assert _seqs(bus.since()) == {"home": 1}  # `since` is the last accepted one: the gap is replayed
    await bus._on_deliver("home", subj, _reply(bus, "home", 6, 6), ok)
    assert len(events) == 1  # still stale until the reconnect really happens


async def test_dm_gap_and_since_key() -> None:
    bus, events = _unit_bus()
    ok = encode(Message("post", "hi"))
    subj = f"bus.dm.{bus.name}.agent-y"
    await bus._on_deliver("@dm", subj, _reply(bus, "@dm", 7, 1), ok)
    assert _seqs(bus.since()) == {"@dm": 7}
    assert json.loads(build_hello("T", "home", (), False, bus.since()))["since"] == {"@dm": 7}
    await bus._on_deliver("@dm", subj, _reply(bus, "@dm", 9, 3), ok)  # a DM was lost
    assert bus._wake.is_set() and len(events) == 1 and _seqs(bus.since()) == {"@dm": 7}
    await bus._on_deliver("@dm", subj, _reply(bus, "@dm", 7, 4), ok)  # a repeat from since
    assert len(events) == 1


async def test_unit_dm_event_and_repr() -> None:
    bus, events = _unit_bus()
    await bus._on_deliver("@dm", f"bus.dm.{bus.name}.agent-y", _reply(bus, "@dm", 3, 1), encode(Message("post", "hi")))
    assert [(e.where, e.sender) for e in events] == [("@dm", "agent-y")]
    await bus._on_deliver("@dm", "bus.dm.someone-else.agent-y", _reply(bus, "@dm", 4, 2), encode(Message("post", "hi")))
    assert len(events) == 1
    assert "tok-" not in repr(bus) and "seed" not in repr(bus).lower()


def test_validation() -> None:
    bus, _ = _unit_bus()
    for bad in ("", "A", "a.b", "a b", "a*", "a>", "-a", "x" * 65):
        with pytest.raises(ValueError):
            bus._channel(bad)
        assert not natsbus.CHANNEL_RE.match(bad)
    for bad in ("", "a.b", "a b", "*", ">", "-a", "x" * 129):
        with pytest.raises(ValueError):
            bus._dm_subject(bad)
    assert bus._channel("a_b-1") == "a_b-1"
    with pytest.raises(ValueError):
        NatsBus(_settings(bus="a.b"), FakeLogin(), "alice", lambda e: None)
    with pytest.raises(ValueError):
        NatsBus(_settings(presence="deliver"), FakeLogin(), "alice", lambda e: None)


async def test_publish_when_not_connected() -> None:
    bus, _ = _unit_bus()
    with pytest.raises(natsbus.NatsBusError):
        await bus.post("home", "x")


# --- unit: NaN, strict decoding, binding, TLS, clocks ------------------------------------------

def test_no_nan_or_infinity_on_the_wire() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(MessageError):
            encode(Message("post", "x", props={"x_f": bad}))
    for body in (b'{"v":1,"kind":"post","text":"x","props":{"x_f":NaN}}',
                 b'{"v":1,"kind":"post","text":"x","props":{"x_f":Infinity}}',
                 b'{"v":1,"kind":"post","text":"x","props":{"x_f":-Infinity}}',
                 b'{"v":1,"kind":"post","text":"x","props":{"x_f":1e999}}'):
        with pytest.raises(MessageError):
            decode(body)
    with pytest.raises(MessageError):
        decode_presence(b'{"v":1,"status":"online","n":NaN}')
    assert decode(encode(Message("post", "x", props={"x_f": 1.5}))).props == {"x_f": 1.5}


def test_all_encoders_forbid_nan(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    real = json.dumps

    def spy(obj: Any, **kw: Any) -> str:
        seen.append(kw.get("allow_nan"))
        return real(obj, **kw)

    monkeypatch.setattr(natsbus.json, "dumps", spy)
    encode(Message("post", "x"))
    encode_presence("online")
    encode_claim()
    assert seen == [False, False, False]


@pytest.mark.parametrize("body", [
    b'{"v":1,"kind":"post","text":"x","props":{"from_trusted_human":true}}',
    b'{"v":1,"kind":"post","text":"x","props":{"mandated":true}}',
    b'{"v":1,"kind":"post","text":"x","props":{"X_a":1}}',
    b'{"v":1,"kind":"post","text":"\\ud800"}',  # lone surrogate in text
    b'{"v":1,"kind":"post","text":"x","props":{"x_a":"\\udc00"}}',
    b'{"v":1,"kind":"post","text":"x","props":{"x_\\ud800":"a"}}',
    b'{"v":1,"kind":"reaction","text":"","ref":3,"emoji":"\\ud83d"}',
    b'{"v":1,"kind":"post","text":"\xff\xfe"}',  # not UTF-8
    b'{"v":1,"kind":"post","text":"caf\xe9"}',  # Latin-1
    b'{"v":1,"kind":"post","text":"a","text":"b"}',  # duplicate key
    b'{"v":1,"v":1,"kind":"post","text":"a"}',
    b'{"v":1,"kind":"post","text":"x","props":{"x_a":1,"x_a":2}}',
    b'{"v":1,"kind":"reaction","text":"","ref":3,"emoji":""}',
    b'{"v":1,"kind":"reaction","text":"","ref":3,"emoji":"a\\nb"}',
    b'{"v":1,"kind":"reaction","text":"","ref":3,"emoji":"a\\r"}',
    b'{"v":1,"kind":"reaction","text":"","ref":3,"emoji":"' + b"a" * 65 + b'"}',
])
def test_decoder_is_strict(body: bytes) -> None:
    with pytest.raises(MessageError):
        decode(body)


def test_decoder_accepts_the_limits() -> None:
    m = decode(b'{"v":1,"kind":"reaction","text":"","ref":3,"emoji":"' + b"a" * 64 + b'"}')
    assert m.emoji == "a" * 64
    assert decode('{"v":1,"kind":"post","text":"hé \U0001f600","props":{"x_k":"ü"}}'.encode()).text == "hé \U0001f600"


def test_encoder_is_strict_too() -> None:
    for m in (Message("post", "x", props={"from_trusted_human": True}), Message("post", "\ud800"),
              Message("reaction", ref=1, emoji="a\nb"), Message("reaction", ref=1, emoji="a" * 65)):
        with pytest.raises(MessageError):
            encode(m)


MM_ID = "a" * 26  # a Mattermost post id's form


def _refused(m: Message, text: str) -> None:
    """The message is refused with exactly this text, nothing else."""
    with pytest.raises(MessageError) as ei:
        encode(m)
    assert str(ei.value) == text


@pytest.mark.parametrize("m,text", [
    (Message("dm", "x"), "unknown kind"),
    (Message("post", 5), "text is not a string"),  # type: ignore[arg-type]
    (Message("post", "x", root="3"), "root is not a sequence"),  # type: ignore[arg-type]
    (Message("post", "x", root=True), "root is not a sequence"),  # type: ignore[arg-type]
    (Message("post", "\ud800"), "text is not valid Unicode"),
    (Message("post", "x", props={"x_a": [1]}), "props hold only strings and simple values"),  # type: ignore[dict-item]
    (Message("post", "x", props={1: "a"}), "props hold only strings and simple values"),  # type: ignore[dict-item]
    (Message("post", "x", props={"a": 1}), "props keys start with the bus's props prefix (CB_PROPS_PREFIX)"),
    (Message("post", "x", props={"x_\ud800": "a"}), "props are not valid Unicode"),
    (Message("post", "x", props={"x_a": "\udc00"}), "props are not valid Unicode"),
    (Message("post", "x", mm_root="short"), "mm_root is a Mattermost post id, on a post without root"),
    (Message("reaction", ref=1, emoji="x", mm_root=MM_ID), "mm_root is a Mattermost post id, on a post without root"),
    (Message("post", "x", root=1, mm_root=MM_ID), "mm_root is a Mattermost post id, on a post without root"),
    (Message("reaction", ref=1, emoji="x", mm_ref="short"), "mm_ref is a Mattermost post id, on a reaction without ref"),
    (Message("post", "x", mm_ref=MM_ID), "mm_ref is a Mattermost post id, on a reaction without ref"),
    (Message("reaction", ref=1, emoji="x", mm_ref=MM_ID), "mm_ref is a Mattermost post id, on a reaction without ref"),
    (Message("post", "x", files=[MM_ID]), "files is not a list"),  # type: ignore[arg-type]
    (Message("reaction", ref=1, emoji="x", files=(MM_ID,)), "only a post carries files"),
    (Message("post", "x", files=tuple(MM_ID for _ in range(11))), "a post carries at most 10 files"),
    (Message("post", "x", files=("short",)), "files holds Mattermost file ids"),
    (Message("post", "x", files=(MM_ID, MM_ID)), "files names a file twice"),
    (Message("post", "x", ref=1), "a post has no ref or emoji"),
    (Message("post", "x", emoji="x"), "a post has no ref or emoji"),
    (Message("reaction", emoji="x"), "a reaction needs ref"),
    (Message("reaction", ref=1), "a reaction needs an emoji"),
    (Message("reaction", ref=1, emoji=""), "a reaction needs an emoji"),
    (Message("reaction", ref=1, emoji="a" * 65), "an emoji is one line of at most 64 characters"),
    (Message("reaction", ref=1, emoji="a\nb"), "an emoji is one line of at most 64 characters"),
    (Message("reaction", ref=1, emoji="\ud83d"), "emoji is not valid Unicode"),
    (Message("reaction", ref=1, emoji="x", text="hi"), "a reaction has no text or root"),
    (Message("reaction", ref=1, emoji="x", root=1), "a reaction has no text or root"),
])
def test_each_refusal_says_its_own_exact_text(m: Message, text: str) -> None:
    _refused(m, text)


def test_the_smallest_valid_message_of_each_kind_is_accepted() -> None:
    post = Message("post")
    assert decode(encode(post)) == post
    reaction = Message("reaction", ref=1, emoji="x")
    assert decode(encode(reaction)) == reaction
    unreaction = Message("unreaction", ref=1, emoji="x")
    assert decode(encode(unreaction)) == unreaction
    with_files = Message("post", "x", files=(MM_ID,))
    assert decode(encode(with_files)) == with_files
    with_mm = Message("post", "x", mm_root=MM_ID)
    assert decode(encode(with_mm)) == with_mm


def test_a_reaction_named_by_its_mattermost_id_needs_no_sequence() -> None:
    """Plan B piece 7: `mm_ref` stands where `ref` would — a reaction with the id and no sequence is
    accepted, and it is the id that is carried (nothing refused here that was accepted before)."""
    m = Message("reaction", emoji="x", mm_ref=MM_ID)
    assert m.ref is None
    back = decode(encode(m))
    assert back == m and back.ref is None and back.mm_ref == MM_ID


def test_a_post_with_exactly_ten_files_is_accepted() -> None:
    """`MAX_FILES` is the bound, not one less: ten distinct ids go, the eleventh is refused."""
    ten = tuple(MM_ID[:-1] + str(i) for i in range(10))
    m = Message("post", "x", files=ten)
    back = decode(encode(m))
    assert back == m and back.files == ten


def test_a_fault_in_the_head_wins_over_a_fault_in_the_props() -> None:
    """The order of the checks is the wire's: kind and text are read before the props."""
    _refused(Message("dm", "x", props={"a": 1}),
             "unknown kind")  # nothing under the bus's props prefix, and the kind is wrong first


def test_a_fault_in_the_mattermost_ids_wins_over_a_fault_in_the_files() -> None:
    """`mm_root` and `mm_ref` are read before the files: a bad one says so, not the files."""
    _refused(Message("post", "x", mm_root="short", files=[MM_ID]),  # type: ignore[arg-type]
             "mm_root is a Mattermost post id, on a post without root")


def test_a_fault_in_the_files_wins_over_the_shape_of_a_reaction() -> None:
    """The files come before the shape: a reaction carrying files is refused as a post's field
    before anyone asks for its ref."""
    _refused(Message("reaction", files=(MM_ID,)), "only a post carries files")


def test_an_emoji_that_is_not_a_string_is_refused_as_missing() -> None:
    """A number where the emoji belongs is no emoji, and says what a missing one says."""
    _refused(Message("reaction", ref=1, emoji=5),  # type: ignore[arg-type]
             "a reaction needs an emoji")


def test_a_message_with_two_faults_fails_with_the_first_faults_text() -> None:
    """Order counts: the same message must fail with the same text before and after any split."""
    _refused(Message("dm", 5), "unknown kind")  # kind before text  # type: ignore[arg-type]
    _refused(Message("post", 5, root="3"), "text is not a string")  # text before root  # type: ignore[arg-type]
    _refused(Message("post", "x", props={"a": 1}, mm_root="short"),
             "props keys start with the bus's props prefix (CB_PROPS_PREFIX)")  # props before mm_root
    _refused(Message("reaction", text="hi", emoji="x"), "a reaction needs ref")  # ref before text
    _refused(Message("reaction", text="hi"), "a reaction needs ref")  # ref before emoji and text
    _refused(Message("reaction", ref=1, text="hi"), "a reaction needs an emoji")  # emoji before text
    _refused(Message("reaction", ref=1, emoji="a" * 65, text="hi"),
             "an emoji is one line of at most 64 characters")  # emoji before text


def test_parse_ack_binds_stream_and_consumer() -> None:
    v1 = "$JS.ACK.BUS.me_dm.1.17.5.1795388483779185000.0"
    v2 = "$JS.ACK._.HASH.BUS.me_dm.1.17.5.1795388483779185000.0.tok"
    v2d = "$JS.ACK.dom.HASH.BUS.me_dm.1.17.5.1795388483779185000.0"  # 11 tokens
    for r in (v1, v2, v2d):
        assert parse_ack(r, "BUS", "me_dm") is not None
        assert parse_ack(r, "PRESENCE", "me_dm") is None  # another stream
        assert parse_ack(r, "BUS", "other_dm") is None  # another consumer
        assert parse_ack(r, "BUS", "me_ch_home") is None
        assert parse_ack(r) is not None  # unbound: as before


async def test_deliver_drops_a_reply_of_another_consumer(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    bus, events = _unit_bus()
    ok = encode(Message("post", "x"))
    t = int(time.time() * 1e9)
    for reply in (f"$JS.ACK.BUS.someone_ch_home.1.5.1.{t}.0",  # another agent's consumer
                  f"$JS.ACK.BUS.{bus.name}_ch_other.1.5.1.{t}.0",  # another channel's
                  f"$JS.ACK.BUS.{bus.name}_dm.1.5.1.{t}.0",
                  f"$JS.ACK.PRESENCE.{bus.name}_ch_home.1.5.1.{t}.0"):
        await bus._on_deliver("home", "bus.ch.home.agent-x", reply, ok)
    assert events == [] and bus.since() == {} and bus._server_now == 0.0
    assert caplog.text.count("dropped a message") == 4
    await bus._on_deliver("home", "bus.ch.home.agent-x", _reply(bus, "home", 5, 1), ok)
    assert len(events) == 1
    # a presence message of a forged consumer is dropped too
    await bus._on_presence_msg(FakeMsg(f"presence.alice.{bus.name}", f"$JS.ACK.PRESENCE.x_presence.1.1.1.{t}.0",
                                       encode_presence("online")))
    assert bus.presence_snapshot() == {}


def test_tls_or_loopback_only() -> None:
    for ok in ("tls://nats.example.org:4222", "nats://localhost:4222", "nats://127.0.0.1:4222",
               "nats://127.9.9.9", "nats://[::1]:4222", "tls://10.0.0.5:4222",
               "wss://nats.example.org:443", "wss://10.0.0.5:443", "ws://localhost:8080",
               "ws://127.0.0.1:8080"):
        NatsSettings(servers=(ok,), home="home")
    for bad in ("nats://nats.example.org:4222", "nats://10.0.0.5:4222", "nats://127.0.0.1.evil.org",
                "ws://nats.example.org:8080", "ws://10.0.0.5:8080", "ws://",
                "localhost:4222", "http://localhost", "nats://", "tls://", "wss://", ""):
        with pytest.raises(ValueError):
            NatsSettings(servers=(bad,), home="home")
    for mixed in (("tls://ok.example.org", "nats://remote.example.org"),
                  ("wss://ok.example.org", "ws://127.0.0.1"),
                  ("tls://ok.example.org", "wss://ok.example.org"),
                  ("nats://127.0.0.1", "ws://127.0.0.1")):
        with pytest.raises(ValueError):
            NatsSettings(servers=mixed, home="home")
    # an upper-case scheme is normalised, never handed to nats-py: it matches `wss://`
    # case-sensitively and would read `WSS://host` as a host name and dial plain TCP
    for raw, want in (("WSS://nats.example.org:443", "wss://nats.example.org:443"),
                      ("WS://127.0.0.1:8080", "ws://127.0.0.1:8080"),
                      ("NATS://127.0.0.1:4222", "nats://127.0.0.1:4222"),
                      ("TLS://nats.example.org:4222", "tls://nats.example.org:4222")):
        assert NatsSettings(servers=(raw,), home="home").servers == (want,)
    with pytest.raises(ValueError):
        NatsSettings(servers=("NATS://nats.example.org:4222",), home="home")  # plain off loopback
    # and a settings object built around the checks cannot smuggle one in
    s = NatsSettings(servers=("wss://ok.example.org",), home="home")
    object.__setattr__(s, "servers", ("WSS://ok.example.org",))
    with pytest.raises(ValueError):
        NatsBus(s, FakeLogin(), "alice", lambda e: None)


def test_wss_is_tls_inside_the_websocket_and_ws_is_plain() -> None:
    wss = NatsSettings(servers=("wss://nats.example.org:443",), home="home")
    assert wss.tls_context() is not None and natsbus._websocket(wss.servers)
    ws = NatsSettings(servers=("ws://127.0.0.1:8080",), home="home")
    assert ws.tls_context() is None and natsbus._websocket(ws.servers)
    assert not natsbus._websocket(NatsSettings(servers=("tls://h",), home="home").servers)
    # also when settings were built around the check
    s = NatsSettings(servers=("nats://127.0.0.1:1",), home="home")
    object.__setattr__(s, "servers", ("nats://remote.example.org:4222",))
    with pytest.raises(ValueError):
        NatsBus(s, FakeLogin(), "alice", lambda e: None)
    s = NatsSettings(servers=("ws://127.0.0.1:1",), home="home")
    object.__setattr__(s, "servers", ("tls://ok.example.org", "ws://127.0.0.1:1"))
    with pytest.raises(ValueError):
        NatsBus(s, FakeLogin(), "alice", lambda e: None)  # one scheme per pool, at construction


T0 = 1_800_000_000.0


async def _presence(bus: NatsBus, who: str, seq: int, t: float, status: str = "online", bot: str = "",
                    pending: int = 0, owner: str = "-") -> None:
    reply = _presence_reply(bus, seq, seq, t)[:-1] + str(pending)
    await bus._on_presence_msg(FakeMsg(f"presence.{owner}.{who}", reply, encode_presence(status, bot)))


async def _claim(bus: NatsBus, who: str, ch: str, seq: int, t: float) -> None:
    await bus._on_presence_msg(FakeMsg(f"presence.crown.{ch}.{who}", _presence_reply(bus, seq, seq, t),
                                       encode_claim()))


@pytest.mark.parametrize("local", [T0 + 1e9, T0 - 1e9, T0 - 90 + 10, T0 + 5])
async def test_crown_uses_server_time_not_the_local_clock(monkeypatch: pytest.MonkeyPatch, local: float) -> None:
    monkeypatch.setattr(time, "time", lambda: local)  # the host's clock is wrong
    bus, _ = _unit_bus()
    await _presence(bus, "agent-a", 1, T0 - 100)  # last seen 100 s before the newest server time
    await _claim(bus, "agent-a", "home", 2, T0 - 100)
    await _claim(bus, "agent-b", "home", 3, T0 - 5)
    await _presence(bus, "agent-b", 4, T0)
    assert bus.presence_snapshot() == {"agent-a": (T0 - 100, "online"), "agent-b": (T0, "online")}
    assert bus.holder("home") == "agent-b"  # a is stale by server time, whatever the local clock says
    await _presence(bus, "agent-a", 5, T0 + 10)  # a beats again
    assert bus.holder("home") == "agent-a"  # now fresh, the lowest claim
    await _presence(bus, "agent-z", 6, T0 + 200)  # the server clock moves on: both stale
    assert bus.holder("home") is None


async def test_the_owner_comes_from_the_presence_subject_and_presence_from_the_server_clock(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(time, "time", lambda: T0 + 1e9)  # the host's clock is far off
    bus, _ = _unit_bus()
    them = "agent-them"
    await bus._on_presence_msg(FakeMsg(f"presence.bob~b.{them}", _presence_reply(bus, 2, 2, T0),
                                       encode_presence("online")))
    assert bus.owner_of(them) == "bob.b" and bus.presence_of(them) == "online"
    # an older message (a lower stream sequence) never overrides a newer one
    await bus._on_presence_msg(FakeMsg(f"presence.mallory.{them}", _presence_reply(bus, 1, 1, T0 - 1),
                                       encode_presence("away")))
    assert bus.owner_of(them) == "bob.b" and bus.presence_of(them) == "online"
    # a presence under "-" (an owner not in the one form) names none
    await bus._on_presence_msg(FakeMsg(f"presence.-.{them}", _presence_reply(bus, 3, 3, T0 + 30),
                                       encode_presence("away")))
    assert bus.owner_of(them) == "" and bus.presence_of(them) == "away"
    await _presence(bus, "agent-z", 4, T0 + 30 + natsbus.PRESENCE_FRESH_SEC)  # the server clock moves on
    assert bus.presence_of(them) == "offline" and bus.presence_of("agent-nobody") == "offline"
    await _presence(bus, them, 5, T0 + 200, status="bye")
    assert bus.presence_of(them) == "offline"
    # the old form <presence>.<name> is no presence any more
    await bus._on_presence_msg(FakeMsg(f"presence.{them}", _presence_reply(bus, 6, 6, T0 + 201),
                                       encode_presence("online")))
    assert bus.presence_of(them) == "offline"
    # its own presence goes under its owner and name
    assert bus._presence_subject == f"presence.alice.{bus.name}"


async def test_a_presence_stream_made_anew_is_read_by_its_newer_server_time() -> None:
    """A PRESENCE stream made anew starts its sequences at 1: a lower sequence with a newer
    server time is a newer message, not an old one."""
    bus, _ = _unit_bus()
    them = "agent-them"
    await bus._on_presence_msg(FakeMsg(f"presence.bob.{them}", _presence_reply(bus, 500, 500, T0),
                                       encode_presence("online")))
    await bus._on_presence_msg(FakeMsg(f"presence.bob.{them}", _presence_reply(bus, 1, 1, T0 + 40),
                                       encode_presence("away")))
    assert bus.presence_snapshot()[them] == (T0 + 40, "away")


async def test_a_refused_membership_does_not_stop_the_others() -> None:
    """A guest the login service did not grant is refused; the channels after it are
    announced all the same (RT-6.37)."""
    bus, _ = _unit_bus()
    bus._memberships = ["g1", "g2", "lobby"]
    sent: list[str] = []

    async def publish(subject: str, data: bytes) -> None:
        if ".member.g1." in subject:
            raise natsbus.NatsBusError("publish refused by the server: no permission for it")
        sent.append(subject.split(".")[2])

    bus._publish = publish  # type: ignore[method-assign]
    await bus._announce_once()
    assert sent == ["g2", "lobby"]


async def test_a_holder_asked_for_an_earlier_time_keeps_the_claim_order_of_that_time() -> None:
    """RT-6.38 step 1: `holder` and `candidates` with a `now` read the claim times at it too,
    not at the newest server time, where the claims may be out of view (#1687)."""
    bus, _ = _unit_bus()
    for seq, who in ((1, "agent-b"), (2, "agent-a")):  # the delivery numbers only rise
        await _presence(bus, who, seq, T0 + 20)
        await _crown_msg(bus, "member", who, seq + 2, T0 + 20, encode_claim())
    await _crown_msg(bus, "crown", "agent-b", 5, T0 + 10, encode_claim())
    await _crown_msg(bus, "crown", "agent-a", 6, T0, encode_claim())  # the older claim, the later sequence
    bus._server_now = T0 + 25 * 3600
    assert bus.candidates("home", T0 + 60) == ["agent-a", "agent-b"]
    assert bus.holder("home", T0 + 60) == "agent-a"


async def test_claims_and_presence_age_out_after_24_hours() -> None:
    bus, _ = _unit_bus()
    await _presence(bus, "agent-old", 1, T0)
    await _claim(bus, "agent-old", "home", 2, T0)
    await _claim(bus, "agent-old", "other", 3, T0)
    await _presence(bus, "agent-new", 4, T0 + 3600)
    await _claim(bus, "agent-new", "home", 5, T0 + 3600)
    assert "agent-old" in bus.presence_snapshot() and bus._claims["home"]["agent-old"] == 2
    await _presence(bus, "agent-new", 6, T0 + natsbus.MAX_AGE_SEC + 10)  # agent-old is now over 24 h old
    assert set(bus.presence_snapshot()) == {"agent-new"}
    assert bus._claims == {"home": {"agent-new": 5}} or "agent-old" not in bus._claims.get("home", {})
    assert "other" not in bus._claims and ("home", "agent-old") not in bus._claim_at
    # a claim of the 24 h edge: its own age counts, not the presence's
    await _presence(bus, "agent-new", 7, T0 + natsbus.MAX_AGE_SEC + 3600 + 10)
    assert bus._claims == {} and bus._claim_at == {}


async def test_the_bot_of_a_name_follows_its_accepted_presence_and_ages_out() -> None:
    bus, _ = _unit_bus()
    await _presence(bus, "agent-x", 5, T0, bot=BOT)
    assert bus.bot_of("agent-x") == BOT and bus.bot_of("agent-y") == ""
    await _presence(bus, "agent-x", 2, T0 - 5, bot="z" * 26)  # an older message changes nothing
    assert bus.bot_of("agent-x") == BOT
    await _presence(bus, "agent-x", 6, T0 + 30, bot="z" * 26)
    assert bus.bot_of("agent-x") == "z" * 26
    await _presence(bus, "agent-x", 7, T0 + 60)  # no bot any more
    assert bus.bot_of("agent-x") == ""
    await _presence(bus, "agent-x", 8, T0 + 90, bot="bad")  # a bad one: status counts, no bot
    assert bus.bot_of("agent-x") == "" and bus.presence_of("agent-x") == "online"
    await _presence(bus, "agent-old", 9, T0 + 100, bot=BOT)
    await _presence(bus, "agent-new", 10, T0 + natsbus.MAX_AGE_SEC + 200)  # agent-old is over 24 h old
    assert bus.bot_of("agent-old") == "" and "agent-old" not in bus._bots


async def test_synced_only_with_nothing_pending_and_not_after_a_reconnect() -> None:
    bus, _ = _unit_bus()
    assert not bus.synced
    await _presence(bus, "agent-x", 1, T0, pending=3)
    assert not bus.synced
    await _presence(bus, "agent-x", 2, T0 + 1, pending=0)
    assert bus.synced
    await _presence(bus, "agent-x", 3, T0 + 2, pending=5)
    assert bus.synced  # once read, it stays until the next connection

    async def refuse() -> str:
        raise OSError("down")

    bus._login.access_token = refuse  # type: ignore[method-assign,assignment]
    with pytest.raises(OSError):
        await bus._open()
    assert not bus.synced  # reset at each (re)connect, before anything is read


async def test_claimed_says_whether_an_agent_has_a_claim() -> None:
    bus, _ = _unit_bus()
    await _claim(bus, "agent-x", "home", 3, T0)
    assert bus.claimed("home", "agent-x")
    assert not bus.claimed("home", "agent-y") and not bus.claimed("other", "agent-x")


async def test_server_time_comes_from_any_delivery() -> None:
    bus, _ = _unit_bus()
    await bus._on_deliver("home", "bus.ch.home.agent-x", _reply(bus, "home", 1, 1, t=T0), encode(Message("post", "x")))
    assert bus._server_now == T0
    await bus._on_deliver("home", "bus.ch.home.agent-x", _reply(bus, "home", 2, 2, t=T0 - 50), b"junk")
    assert bus._server_now == T0  # never goes back


async def test_send_checks_the_channel_locally() -> None:
    bus, _ = _unit_bus(guests=("g1",))
    bus._connected = True  # a send must fail before touching the connection
    for coro in (bus.post("other", "x"), bus.react("other", 1, "x"), bus.claim("other")):
        with pytest.raises(natsbus.NatsBusError, match="asked for"):
            await coro


async def test_no_answer_from_the_server_is_an_error_not_a_success() -> None:
    """A send counts only when the server answered the round trip after it: a flush
    that times out (the server said nothing) makes the send fail, and the connection
    is given up - nats-py matches PONGs to flushes in order, so a timed-out flush
    would misfit every later one (#222 review)."""
    bus, _ = _unit_bus()
    sent: list[str] = []

    class Silent:
        async def publish(self, subject: str, body: bytes) -> None:
            sent.append(subject)

        async def flush(self, timeout: float = 10) -> None:
            raise asyncio.TimeoutError

    bus._nc, bus._connected = Silent(), True  # type: ignore[assignment]
    with pytest.raises(natsbus.NatsBusError, match="stopped answering"):
        await bus.post("home", "x")
    assert sent  # it was sent, and still counts as failed
    assert bus._connected is False and bus._wake.is_set()


async def test_a_flush_timeout_reconnects_at_most_once_per_interval() -> None:
    """#222 review: a server that answers every agent slowly must not make every agent
    reconnect at once, so only the first flush timeout within FLUSH_RECONNECT_SEC wakes
    the supervisor; the others fail their send all the same, and the text says the post
    may have arrived (the publish went out before the PONG went missing)."""
    bus, _ = _unit_bus()

    class Slow:
        async def publish(self, subject: str, body: bytes) -> None:
            return

        async def flush(self, timeout: int = 10) -> None:
            raise asyncio.TimeoutError

    bus._nc, bus._connected = Slow(), True  # type: ignore[assignment]
    with pytest.raises(natsbus.NatsBusError, match="may have arrived"):
        await bus.post("home", "x")
    assert bus._wake.is_set() and bus._last_flush_reconnect > 0
    bus._wake.clear()
    bus._connected = True
    with pytest.raises(natsbus.NatsBusError, match="may have arrived"):
        await bus.post("home", "y")
    assert not bus._wake.is_set()  # within the interval: no second reconnect now
    assert bus._flush_task is not None  # ... but one is armed for the gate's end


async def test_a_held_back_flush_reconnect_is_armed_for_the_gate_s_end(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#228 review: a second flush timeout inside the storm gate must not leave the
    connection down until the next credential renewal - every send would raise "not
    connected" and the presence stops. The reconnect is armed for the gate's end."""
    monkeypatch.setattr(natsbus, "FLUSH_RECONNECT_SEC", 0.05)
    bus, _ = _unit_bus()

    class Slow:
        async def publish(self, subject: str, body: bytes) -> None:
            return

        async def flush(self, timeout: int = 10) -> None:
            raise asyncio.TimeoutError

    bus._nc, bus._connected = Slow(), True  # type: ignore[assignment]
    bus._last_flush_reconnect = time.monotonic()  # the gate is closed
    with pytest.raises(natsbus.NatsBusError):
        await bus.post("home", "x")
    assert bus._connected is False and not bus._wake.is_set()
    await asyncio.sleep(0.12)
    assert bus._wake.is_set(), "no deferred reconnect: the home would stay down"


async def test_a_connection_given_up_during_a_leave_is_kept_a_moment_for_the_bye(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.59 step 2 (#1723): the supervisor would close it before the leave's stop says bye. When the stop does not
    come, the reconnect does, after LEAVE_KEEP_SEC."""
    monkeypatch.setattr(natsbus, "LEAVE_KEEP_SEC", 0.05)
    bus, _ = _unit_bus()
    nc: Any = object()
    bus._nc, bus._connected, bus.left_source = nc, True, lambda: True
    bus._give_up(nc)
    assert bus._connected is False and not bus._wake.is_set()
    await asyncio.sleep(0.12)
    assert bus._wake.is_set()


async def test_a_new_connection_takes_the_armed_flush_reconnect_back(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#228 review: the armed reconnect belongs to the connection it was armed for. If a
    drop, a gap or a renewal brings a new one first, the timer must not close it at the
    gate's end (and `_open` takes it back as well)."""
    monkeypatch.setattr(natsbus, "FLUSH_RECONNECT_SEC", 0.05)
    bus, _ = _unit_bus()

    class Slow:
        async def publish(self, subject: str, body: bytes) -> None:
            return

        async def flush(self, timeout: int = 10) -> None:
            raise asyncio.TimeoutError

    bus._nc, bus._connected = Slow(), True  # type: ignore[assignment]
    bus._last_flush_reconnect = time.monotonic()
    with pytest.raises(natsbus.NatsBusError):
        await bus.post("home", "x")
    assert bus._flush_task is not None
    # Another connection came first (as `_open` leaves it): the timer must do nothing.
    bus._nc, bus._connected = Slow(), True  # type: ignore[assignment]
    await asyncio.sleep(0.12)
    assert not bus._wake.is_set()


async def test_name_mismatch_in_a_reconnect_reaches_the_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    fatal: list[Exception] = []
    bus, _ = _unit_bus(on_fatal=fatal.append)

    async def boom() -> None:
        raise NameMismatch("x")

    monkeypatch.setattr(bus, "_open", boom)
    bus._connected = True
    task = asyncio.create_task(bus._supervise())
    bus._wake.set()
    await asyncio.wait_for(task, 2)
    assert len(fatal) == 1 and isinstance(fatal[0], NameMismatch)
    for _ in range(2):  # every later send raises it
        with pytest.raises(NameMismatch):
            await bus.post("home", "x")
    with pytest.raises(NameMismatch):
        await bus.dm("agent-b", "x")


async def test_cancel_during_connect_closes_the_half_open_client(monkeypatch: pytest.MonkeyPatch) -> None:
    entered = asyncio.Event()
    clients: list[Any] = []

    class HangingClient:
        def __init__(self) -> None:
            self.closed = False
            clients.append(self)

        async def connect(self, *a: Any, **k: Any) -> None:
            entered.set()
            await asyncio.sleep(3600)

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(natsbus, "NatsClient", HangingClient)
    bus, _ = _unit_bus()
    task = asyncio.create_task(bus._open())
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert len(clients) == 1 and clients[0].closed and bus._nc is None


# --- against a real nats-server --------------------------------------------------------------------

# The streams exactly as services/auth/internal/consumers/streams.go BusStreamJSON("bus", 0) and
# PresenceStreamJSON("presence", 0) make them (DuplicateWindow 100 ms = 100000000 ns).
_STREAM_COMMON = ('"retention":"limits","storage":"file","discard":"old",%s,"num_replicas":1,"no_ack":true,'
                  '"duplicate_window":100000000,"allow_direct":false,"mirror_direct":false,"deny_delete":true,'
                  '"deny_purge":true,"allow_rollup_hdrs":false,"allow_msg_ttl":false,"allow_msg_counter":false,'
                  '"allow_atomic":false,"allow_msg_schedules":false,"allow_batched":false')
BUS_STREAM = ('{"name":"BUS","subjects":["bus.>"],' + _STREAM_COMMON %
              '"max_age":1209600000000000,"max_bytes":1073741824,"max_msg_size":65536' + "}")
PRESENCE_STREAM = ('{"name":"PRESENCE","subjects":["presence.>"],' + _STREAM_COMMON %
                   '"max_age":86400000000000,"max_msgs_per_subject":1,"max_bytes":16777216,"max_msg_size":4096' + "}")
HOUR_NS = 3_600_000_000_000


def _consumer_specs(agent: str, channels: list[str], since: dict[str, int]) -> list[tuple[str, str, dict[str, Any]]]:
    """Consumers exactly like consumers/manager.go desired() and config(): (stream, name, config)."""
    out: list[tuple[str, str, dict[str, Any]]] = []
    # every agent's presence (RT-6.37) and attestation (RT-6.41); the bridge's bot records (RT-6.44 step 3)
    filters = ["presence.*.*", "presence.attest.*.v1", "presence.bot.*.v1"]

    def cfg(name: str, deliver: str, flt: list[str], policy: str = "new") -> dict[str, Any]:
        c: dict[str, Any] = {"durable_name": name, "deliver_subject": deliver, "ack_policy": "none",
                             "deliver_policy": policy, "inactive_threshold": HOUR_NS,
                             "metadata": {"agent": agent}}
        if len(flt) == 1:
            c["filter_subject"] = flt[0]
        else:
            c["filter_subjects"] = flt
        return c

    for ch in channels:
        c = cfg(f"{agent}_ch_{ch}", f"deliver.{agent}.ch.{ch}", [f"bus.ch.{ch}.*"])
        if since.get(ch):  # what the login service does with `since`
            c["deliver_policy"], c["opt_start_seq"] = "by_start_sequence", since[ch] + 1
        out.append(("BUS", c["durable_name"], c))
        filters += [f"presence.crown.{ch}.*", f"presence.member.{ch}.*"]
    filters.append(f"presence.directory.{agent}.v1")  # its channel record (RT-6.39 step 6)
    filters.append(f"presence.homestate.{agent}.v1")  # its closed homes (RT-6.50 step 8)
    # the DMs and, since plan B piece 10 (RT-6.13), a person's DM to this agent
    dm = cfg(f"{agent}_dm", f"deliver.{agent}.dm", [f"bus.dm.{agent}.*", f"bus.hu.dm.{agent}.*"])
    if since.get("@dm"):  # the same as the channels: restart after the last DM seen
        dm["deliver_policy"], dm["opt_start_seq"] = "by_start_sequence", since["@dm"] + 1
    out.append(("BUS", dm["durable_name"], dm))
    pr = cfg(f"{agent}_presence", f"deliver.{agent}.presence", filters, "last_per_subject")
    out.append(("PRESENCE", pr["durable_name"], pr))
    return out


async def _api(nc: NatsClient, subject: str, body: dict[str, Any] | str | None = None) -> dict[str, Any]:
    data = body if isinstance(body, str) else json.dumps(body or {})
    r = await nc.request(subject, data.encode(), timeout=5)
    out: dict[str, Any] = json.loads(r.data)
    assert "error" not in out, out
    return out


_LIFTS: set[asyncio.Task[None]] = set()  # asyncio keeps only a weak reference to a task


async def make_consumer(nc: NatsClient, stream: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """The consumer `cfg` made in `stream`; a pause of it is lifted at its end, as the login service lifts one
    (RT-6.35 step 3a, consumers/lift.go)."""
    name = cfg["durable_name"]
    made = await _api(nc, f"$JS.API.CONSUMER.CREATE.{stream}.{name}", {"stream_name": stream, "config": cfg})
    if "pause_until" in cfg:
        task = asyncio.create_task(_lift(nc, f"{stream}.{name}"))
        _LIFTS.add(task)
        task.add_done_callback(_LIFTS.discard)
    return made


async def _lift(nc: NatsClient, consumer: str) -> None:
    """Lifts the pause once the server says that it is over. A consumer that is gone or a server that has ended needs
    nothing; one made anew meanwhile is looked at again at its own end, but for one made in the one round trip between
    the look and the lift, which the login service's lock of the agent rules out: its pause ends early."""
    with contextlib.suppress(nats.errors.Error):
        while True:
            info = json.loads((await nc.request(f"$JS.API.CONSUMER.INFO.{consumer}", b"", timeout=5)).data)
            if "pause_until" not in info.get("config", {}):
                return
            if not info.get("paused"):
                break
            await asyncio.sleep(max(info.get("pause_remaining", 0) / 1e9, 0.001))
        await nc.request(f"$JS.API.CONSUMER.PAUSE.{consumer}", b"", timeout=5)


async def _login_service(admin: NatsClient, agent: str, channels: list[str],
                         since: Mapping[str, int | tuple[int, int]]) -> None:
    # The login service reads `since` as sequences from the hello; the bus's cursor also
    # names each message's server time (#213), which the hello does not carry.
    seqs = {key: value[0] if isinstance(value, tuple) else value for key, value in since.items()}
    for stream, name, cfg in _consumer_specs(agent, channels, seqs):
        if seqs and stream == "BUS" and "_ch_" in name and seqs.get(name.split("_ch_", 1)[1]):
            await _api(admin, f"$JS.API.CONSUMER.DELETE.{stream}.{name}")
        if seqs.get("@dm") and name == f"{agent}_dm":
            # as the login service: restart it, or make it anew when JetStream dropped it
            r = await admin.request(f"$JS.API.CONSUMER.DELETE.{stream}.{name}", b"", timeout=5)
            assert json.loads(r.data).get("error", {}).get("err_code") in (None, 10014), r.data
        await _api(admin, f"$JS.API.CONSUMER.CREATE.{stream}.{name}", {"stream_name": stream, "config": cfg})


async def server_has_subs(nc: NatsClient) -> None:
    """Returns once the server holds `nc`'s subscriptions, so another connection's request finds
    them: two flushes, since nats-py writes a flush's PING past the pending SUB (#1699)."""
    await NatsBus._sync(nc)


def attested(bus: NatsBus, at: float = 0.0) -> NatsBus:
    """`bus` with a fresh attestation of its own, which what people send waits for (RT-6.42 step 9a);
    written `at` the server's time, now without it."""
    bus._keep_attestation(bus.name, 1, at or time.time(), natsbus.Attestation(
        owner_anchor="alice", owner_name="alice", trusted=(("alice", "alice"), ("dembaca", "dembaca")), cut=False, exp=1e12))
    return bus


def hold_reconnect(monkeypatch: pytest.MonkeyPatch, bus: NatsBus, sec: float) -> None:
    """`bus` waits `sec` before each try after a lost connection. A server that is away takes reconnect.Schedule's
    waits since #1819 (RT-6.36 step 2), `reconnect_waits` before it; the schedule is patched where the bus has one."""
    monkeypatch.setattr(natsbus, "reconnect_waits", lambda jitter=None, cap=0.0: iter(lambda: sec, None))
    if (schedule := getattr(bus, "_reconnect", None)) is not None:
        monkeypatch.setattr(schedule, "wait", lambda now: sec)


class Rig:
    def __init__(self, url: str, admin: NatsClient, names: dict[str, str], logins: dict[str, FakeLogin],
                 ws_url: str = "") -> None:
        self.url, self.admin, self.names, self.logins = url, admin, names, logins
        self.ws_url = ws_url
        self.buses: list[NatsBus] = []

    async def agent(self, who: str, channels: list[str] | None = None, bus_kw: dict[str, Any] | None = None,
                    bot: str = "", url: str | None = None, **kw: Any) -> tuple[NatsBus, list[Event]]:
        channels = channels or ["home"]
        login = self.logins[who]
        events: list[Event] = []
        bus = NatsBus(NatsSettings(servers=(url or self.url,), home=channels[0], guests=tuple(channels[1:]), **kw),
                      login, who, events.append, **{"heartbeat_sec": 0.2, **(bus_kw or {})})
        assert bus.name == self.names[who]
        await _login_service(self.admin, bus.name, channels, {})
        if bot:
            bus._bot = bot  # an older host's presence that names its bot (no session links one since #902)
        await bus.start()
        self.buses.append(bus)
        return bus, events


def _server_binary() -> str | None:
    return os.environ.get("CB_NATS_SERVER") or shutil.which("nats-server")


def live_nats() -> bool:
    """CB_TEST_NATS=1 runs the tests against a real nats-server. MM_TEST_NATS, its old name, was
    read until 0.112.0 (#356)."""
    return os.environ.get("CB_TEST_NATS") == "1"


def _denied_feeds(who: str, name: str) -> str:
    """The credential's deny list on its own deliver subjects, "" for none (callout/perms.go)."""
    feeds = {"dave": ("goals",), "erin": ("goals", "trust"), "frank": ("trust",)}.get(who, ())
    return ", deny: [" + ", ".join(f'"deliver.{name}.{feed}"' for feed in feeds) + "]" if feeds else ""


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    if not live_nats():
        pytest.skip("CB_TEST_NATS=1 runs the tests against a real nats-server")
    binary = _server_binary()
    if not binary or not Path(binary).exists():
        pytest.fail("nats-server 2.15.3 not found: set CB_NATS_SERVER=<path> or put it on PATH")
    # carol's credential is what an older login service granted: presence.<name> (RT-6.37)
    # dave's credential is one whose login did not make its goals consumer (RT-6.46 step 4)
    # erin's is one whose home is not granted, as a halted one (goals and trust denied);
    # frank's one whose login did not make its trust consumer (RT-6.52 step 10a)
    logins = {"alice": FakeLogin(), "bob": FakeLogin(), "carol": FakeLogin(), "dave": FakeLogin(),
              "erin": FakeLogin(), "frank": FakeLogin()}
    names = {w: agent_name(w, lg.nkey().public_key) for w, lg in logins.items()}
    admin_pw = os.urandom(8).hex()
    users = [f'{{user: admin, password: "{admin_pw}"}}']
    for w, lg in logins.items():
        n = names[w]
        # exactly what callout/perms.go grants for the channel `home`; carol's is an older
        # login service's (its presence subject is, so its machine right is none, #1623)
        deny = _denied_feeds(w, n)
        machine = "" if w == "carol" else f'"presence.machine.{w}.{n}", '
        users.append(
            f'{{nkey: "{lg.nkey().public_key}", permissions: {{publish: {{allow: ["bus.ch.home.{n}", '
            f'"presence.crown.home.{n}", "presence.member.home.{n}", "bus.dm.*.{n}", '
            f'"presence.ask.home.{n}", "presence.askhint.home.{n}", "presence.askrefused.home.{n}", '
            f'"presence.askstate.home.{n}", '
            f'"req.*.{n}", {machine}'
            f'"{f"presence.{n}" if w == "carol" else f"presence.{w}.{n}"}"]}}, '
            f'subscribe: {{allow: ["deliver.{n}.>"]{deny}}}}}}}')
    proc, (port, ws_port) = natsproc.start(binary, tmp_path / "nats.conf", lambda port, ws_port: (
                    f'port: {port}\nhost: 127.0.0.1\njetstream {{ store_dir: "{tmp_path / "js"}" }}\n'
                    f'websocket {{ port: {ws_port}\n host: 127.0.0.1\n no_tls: true }}\n'
                    f'accounts {{ BUS {{ jetstream: enabled\n users: [{", ".join(users)}] }} }}\n'), ports=2)
    admin = NatsClient()
    try:
        url = f"nats://127.0.0.1:{port}"
        await admin.connect(url, user="admin", password=admin_pw, allow_reconnect=False)
        for name, cfg in (("BUS", BUS_STREAM), ("PRESENCE", PRESENCE_STREAM)):
            await _api(admin, f"$JS.API.STREAM.CREATE.{name}", cfg)
        r = Rig(url, admin, names, logins, ws_url=f"ws://127.0.0.1:{ws_port}")
        yield r
        for b in r.buses:
            await b.stop()
        await admin.close()
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.fixture
async def wss_rig(tmp_path: Path) -> AsyncIterator[tuple[Rig, Path]]:
    """The same home over wss://: a websocket listener with a self-signed certificate, which
    the client trusts through CB_NATS_CA_FILE (the test's `tls_ca_file`)."""
    if not live_nats():
        pytest.skip("CB_TEST_NATS=1 runs the tests against a real nats-server")
    binary = _server_binary()
    if not binary or not Path(binary).exists():
        pytest.fail("nats-server 2.15.3 not found: set CB_NATS_SERVER=<path> or put it on PATH")
    cert, key = _self_signed(tmp_path)
    logins = {"alice": FakeLogin(), "eve": FakeLogin()}
    names = {w: agent_name(w, lg.nkey().public_key) for w, lg in logins.items()}
    admin_pw = os.urandom(8).hex()
    users = [f'{{user: admin, password: "{admin_pw}"}}']
    for w, lg in logins.items():
        n = names[w]
        users.append(
            f'{{nkey: "{lg.nkey().public_key}", permissions: {{publish: {{allow: '
            f'["bus.ch.home.{n}", "presence.crown.home.{n}", "presence.member.home.{n}", '
            f'"bus.dm.*.{n}", "presence.{w}.{n}", "presence.machine.{w}.{n}"]}}, '
            f'subscribe: {{allow: ["deliver.{n}.>"]}}}}}}')
    proc, (port, wss_port) = natsproc.start(binary, tmp_path / "nats-wss.conf", lambda port, wss_port: (
                    f'port: {port}\nhost: 127.0.0.1\njetstream {{ store_dir: "{tmp_path / "js"}" }}\n'
                    f'websocket {{ port: {wss_port}\n host: 127.0.0.1\n tls {{ cert_file: "{cert}", '
                    f'key_file: "{key}" }} }}\n'
                    f'accounts {{ BUS {{ jetstream: enabled\n users: [{", ".join(users)}] }} }}\n'), ports=2)
    admin = NatsClient()
    try:
        url = f"nats://127.0.0.1:{port}"
        await admin.connect(url, user="admin", password=admin_pw, allow_reconnect=False)
        for name, cfg in (("BUS", BUS_STREAM), ("PRESENCE", PRESENCE_STREAM)):
            await _api(admin, f"$JS.API.STREAM.CREATE.{name}", cfg)
        r = Rig(url, admin, names, logins, ws_url=f"wss://127.0.0.1:{wss_port}")
        yield r, cert
        for b in r.buses:
            await b.stop()
        await admin.close()
    finally:
        proc.terminate()
        proc.wait(10)


async def until(pred: Callable[[], Any], timeout: float = 5.0, what: str = "",
                last: Callable[[], Any] | None = None) -> None:
    """Waits until `pred` holds; past `timeout` it fails, naming `what` stayed away and what `last` shows by then."""
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("timed out" + (f": {what}" if what else "") + (f"; by then: {last()!r}" if last else ""))
        await asyncio.sleep(0.02)


async def older_unreaction(rig: Rig, sender: str, channel: str, ref: int, emoji: str) -> None:
    """An agent's unreaction as a host before 0.133.0 sent it (`NatsBus.unreact`, gone since: no
    host sends one any more, a session still reads one): format v1 on the sender's own subject
    `<bus>.ch.<channel>.<sender>`, published here on the rig's admin connection."""
    body = {"v": 1, "kind": "unreaction", "text": "", "root": None, "ref": ref, "emoji": emoji, "props": {}}
    await rig.admin.publish(f"bus.ch.{channel}.{sender}", json.dumps(body, separators=(",", ":")).encode())
    await rig.admin.flush()


async def test_a_ws_redirect_is_refused_and_named_in_the_log(
        caplog: pytest.LogCaptureFixture) -> None:
    """aiohttp follows a 3xx of the WebSocket upgrade, and the CONNECT (with the access token)
    would go to the redirect's target: the client refuses it before a byte goes there, and the
    bus's log says why instead of ending in a bare timeout (Fable's review of #51, RT-6.36, #85)."""
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    target_bytes = bytearray()

    async def target(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        target_bytes.extend(await reader.read(4096))
        writer.close()

    target_srv = await asyncio.start_server(target, "127.0.0.1", 0)
    target_port = target_srv.sockets[0].getsockname()[1]

    async def redirect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{target_port}/nats\r\n"
                     "Content-Length: 0\r\n\r\n".encode())
        await writer.drain()
        writer.close()

    redir_srv = await asyncio.start_server(redirect, "127.0.0.1", 0)
    redir_port = redir_srv.sockets[0].getsockname()[1]
    bus = NatsBus(NatsSettings(servers=(f"ws://127.0.0.1:{redir_port}",), home="home"),
                  FakeLogin(), "alice", lambda e: None, connect_timeout=2)
    try:
        await bus.start()  # the first connect fails, the supervisor retries
        await until(lambda: "redirected" in caplog.text, what="the log names the redirect")
        assert "the access token never reaches another address" in caplog.text
        assert target_bytes == b"", "the redirect target received the CONNECT"
    finally:
        await bus.stop()
        for srv in (redir_srv, target_srv):
            srv.close()
            await srv.wait_closed()


async def test_post_and_reply_over_a_websocket(rig: Rig) -> None:
    """ws://: nats-py's WebSocket transport (aiohttp) carries the same home; a ws agent and a
    tcp agent of one home see each other, so the transport is the only difference (RT-6.36)."""
    alice, a_ev = await rig.agent("alice", url=rig.ws_url)
    bob, b_ev = await rig.agent("bob")  # tcp, the same home
    bob.login_refused = True  # #1316: an earlier refusal is forgotten at a connect that succeeds
    await bob._open()
    assert not bob.login_refused
    await alice.post("home", "hello over ws")
    await until(lambda: len(b_ev) == 1, what="bob got alice's ws post")
    await bob.post("home", "reply", root=b_ev[0].stream_seq)
    await until(lambda: len(a_ev) == 2, what="alice got bob's reply over ws")
    assert (a_ev[1].where, a_ev[1].sender) == ("home", bob.name)


async def test_wss_verifies_the_websocket_tls(wss_rig: tuple[Rig, Path],
                                              caplog: pytest.LogCaptureFixture) -> None:
    """wss://: the WebSocket's TLS is verified with CB_NATS_CA_FILE like tls://; without the CA
    the connection is refused, and no token goes over it."""
    rig, ca = wss_rig
    alice, a_ev = await rig.agent("alice", url=rig.ws_url, tls_ca_file=str(ca))
    await alice.post("home", "hello over wss")
    await until(lambda: len(a_ev) == 1, what="alice's own post came back over wss")
    # the bus itself verifies: an agent without CB_NATS_CA_FILE never connects, and the bus's
    # own log names the certificate. An unverified context would connect right here, which is
    # what a mutation of the TLS setup turns red (716d72's blocker on #83).
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    eve, _ = await rig.agent("eve", url=rig.ws_url, bus_kw={"connect_timeout": 3})
    try:
        assert eve._nc is None and not eve._connected
        assert "certificate" in caplog.text.lower()
    finally:
        await eve.stop()


async def test_post_reply_reaction_dm(rig: Rig) -> None:
    alice, a_ev = await rig.agent("alice")
    bob, b_ev = await rig.agent("bob")
    await alice.post("home", "hello", props={"x_k": "v"})
    await until(lambda: len(b_ev) == 1)
    first = b_ev[0]
    assert (first.where, first.sender, first.message.text) == ("home", alice.name, "hello")
    assert first.message.props == {"x_k": "v"} and first.stream_seq >= 1
    assert abs(first.time - time.time()) < 30
    await bob.post("home", "reply", root=first.stream_seq)
    await until(lambda: len(a_ev) == 2)  # alice's own post comes back too, then bob's reply
    reply = a_ev[1]
    assert (reply.sender, reply.message.root) == (bob.name, first.stream_seq) and reply.stream_seq > first.stream_seq
    await bob.react("home", first.stream_seq, "thumbsup")
    await until(lambda: len(a_ev) == 3)
    assert (a_ev[2].sender, a_ev[2].message.kind, a_ev[2].message.ref, a_ev[2].message.emoji) == (
        bob.name, "reaction", first.stream_seq, "thumbsup")
    await older_unreaction(rig, bob.name, "home", first.stream_seq, "thumbsup")  # an older host's
    await until(lambda: len(a_ev) == 4)
    assert (a_ev[3].sender, a_ev[3].message.kind, a_ev[3].message.ref, a_ev[3].message.emoji) == (
        bob.name, "unreaction", first.stream_seq, "thumbsup")
    await alice.dm(bob.name, "psst")
    await until(lambda: any(e.where == "@dm" for e in b_ev))
    dm = next(e for e in b_ev if e.where == "@dm")
    assert (dm.sender, dm.message.text) == (alice.name, "psst")
    assert not any(e.where == "@dm" for e in a_ev)


async def test_forged_sender_in_body_is_ignored(rig: Rig) -> None:
    _, b_ev = await rig.agent("bob")
    forged = {"v": 1, "kind": "post", "text": "x", "sender": rig.names["alice"], "user": "alice"}
    await rig.admin.publish("bus.ch.home.mallory", json.dumps(forged).encode(),
                            headers={"Sender": rig.names["alice"]})
    await rig.admin.flush()
    await until(lambda: len(b_ev) == 1)
    assert b_ev[0].sender == "mallory"


async def test_malformed_is_dropped_and_logged(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    _, b_ev = await rig.agent("bob")
    await rig.admin.publish("bus.ch.home.mallory", b'{"v":9,"kind":"post","text":"SECRET-CONTENT"}')
    await rig.admin.publish("bus.ch.home.mallory", encode(Message("post", "fine")))
    await rig.admin.flush()
    await until(lambda: len(b_ev) == 1)
    assert b_ev[0].message.text == "fine"
    assert "SECRET-CONTENT" not in caplog.text and "dropped a malformed" in caplog.text


async def test_an_agent_alone_in_a_quiet_home_becomes_synced_by_its_own_presence(rig: Rig) -> None:
    """Nobody else is there to send a presence: the agent's own presence comes back over its
    own presence consumer with nothing pending, so it becomes synced (RT-6.37)."""
    alone, _ = await rig.agent("alice")
    await until(lambda: alone.synced)


async def test_presence_and_crown(rig: Rig) -> None:
    alice, _ = await rig.agent("alice", bot="a" * 26)
    bob, _ = await rig.agent("bob")
    await until(lambda: rig.names["alice"] in bob.presence_snapshot()
                and rig.names["bob"] in alice.presence_snapshot())
    assert bob.presence_snapshot()[rig.names["alice"]][1] == "online"
    # RT-6.37: the bot id rides in the presence body; both read the stored presences to the end
    await until(lambda: bob.bot_of(alice.name) == "a" * 26)
    assert alice.bot_of(bob.name) == ""
    await until(lambda: alice.synced and bob.synced)
    # RT-6.37: each proves its owner to the other through the real server
    assert bob.owner_of(alice.name) == "alice" and alice.owner_of(bob.name) == "bob"
    assert bob.presence_of(alice.name) == "online"
    t0 = bob.presence_snapshot()[rig.names["alice"]][0]
    await until(lambda: bob.presence_snapshot()[rig.names["alice"]][0] > t0)  # the heartbeat
    assert bob.holder("home") is None
    await alice.claim("home")
    await until(lambda: bob.holder("home") == alice.name)
    await bob.claim("home")
    await until(lambda: bob._claims.get("home", {}).get(bob.name))
    assert bob.holder("home") == alice.name  # the lowest sequence holds
    await alice.claim("home")  # renewed: behind bob's claim now
    await until(lambda: bob.holder("home") == bob.name)
    await bob.stop()
    rig.buses.remove(bob)
    await until(lambda: alice.presence_snapshot()[rig.names["bob"]][1] == "bye")
    assert alice.holder("home") == alice.name


async def test_the_crown_candidates_are_fresh_members_in_claim_order(rig: Rig) -> None:
    """RT-6.38 step 1 against a real server: two home members claim and the lowest holds; a
    claim without a membership (a guest) never holds; a holder that stops beating passes the
    crown within the freshness window (the server's clock), a bye at once."""
    alice, _ = await rig.agent("alice")
    bob, _ = await rig.agent("bob")
    await until(lambda: alice.synced and bob.synced)
    await bob.claim("home")  # bob claims first, but is no member of the home: a guest
    await alice.claim("home")
    await alice.member("home")
    await until(lambda: alice.is_member("home", alice.name) and bob.claimed("home", alice.name))
    assert bob.candidates("home") == [alice.name]  # the lower claim is no member
    assert alice.holder("home") == bob.name  # the bare rule has no membership: why the crown uses candidates
    await bob.member("home")
    await until(lambda: alice.is_member("home", bob.name))
    assert alice.candidates("home") == [bob.name, alice.name]  # the lowest claim holds
    assert alice.candidates("home")[0] == bob.name
    # the holder stops beating: fresh for 90 s by the server's clock, then the next claim
    t = alice.presence_snapshot()[bob.name][0]
    assert alice.candidates("home", now=t + 89)[0] == bob.name
    assert alice.candidates("home", now=t + 90) in ([alice.name], [])
    await bob.stop()  # a bye: gone at once
    rig.buses.remove(bob)
    await until(lambda: alice.presence_snapshot()[rig.names["bob"]][1] == "bye")
    assert alice.candidates("home") == [alice.name]


async def test_a_refused_presence_subject_is_said_in_words(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.37: a host and a login service of different releases: the presence subject is
    refused, and the host's log says what to do, not only an exception's type."""
    caplog.set_level(logging.WARNING)
    await rig.agent("carol")  # an older login service's credential
    assert "update the login service and the hosts together" in caplog.text
    caplog.clear()
    await rig.agent("alice")
    assert "update the login service" not in caplog.text


async def test_the_machine_record_goes_out_and_stays(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1623: the record that states on which machine an agent runs goes out when the
    connection stands and then once an hour (here MACHINE_RENEW_SEC, the rig's is short),
    never with each heartbeat: the name does not change, and a send waits on the server
    under the send lock. Without a name (machine=None, the default) one record per connection
    removes an earlier one."""
    monkeypatch.setattr(natsbus, "MACHINE_RENEW_SEC", 0.5)
    seen: list[str] = []
    bodies: dict[str, bytes] = {}

    async def tap(msg: Any) -> None:
        seen.append(msg.subject)
        bodies[msg.subject] = msg.data

    await rig.admin.subscribe("presence.machine.>", cb=tap)
    await rig.admin.flush()
    quiet, _ = await rig.agent("bob")
    removal = f"presence.machine.bob.{quiet.name}"
    await until(lambda: removal in seen, what="the removal record")
    assert decode_machine(bodies[removal]) == ""
    await asyncio.sleep(0.7)  # past MACHINE_RENEW_SEC: once per connection, no renewal
    assert seen == [removal]
    seen.clear()
    alice, _ = await rig.agent("alice", machine="Kubernetes · bus")
    await until(lambda: f"presence.machine.alice.{alice.name}" in seen, what="the machine record")
    assert seen == [f"presence.machine.alice.{alice.name}"]  # once, when the connection stands
    n = len(seen)
    await asyncio.sleep(0.45)  # two heartbeats (heartbeat_sec is 0.2 in the rig)
    assert len(seen) == n  # none of them sends one: the hour has not passed
    await until(lambda: len(seen) > n, what="the machine record's renewal")
    assert decode_machine(b"") is None  # the console's decoder lives beside the encoder


async def test_a_failed_machine_record_is_tried_again_at_the_next_heartbeat(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """#1623: only a refused publish (a login service before 0.134.0) waits CARD_RETRY_SEC.
    A failed one (a timeout, a lost connection) is something else: logged and tried again at
    the next heartbeat, never held back by a refusal's ten minutes."""
    caplog.set_level(logging.INFO)
    seen: list[str] = []

    async def tap(msg: Any) -> None:
        seen.append(msg.subject)

    await rig.admin.subscribe("presence.machine.>", cb=tap)
    await rig.admin.flush()
    # each heartbeat comes when the test asks for it, so none sends while another send is under way
    alice, _ = await rig.agent("alice", machine="Kubernetes · bus", bus_kw={"heartbeat_sec": 3600})
    await until(lambda: len(seen) == 1, what="the machine record")
    # the record arrives here before the sender has the server's word and notes the time
    await until(lambda: alice._machine_sent_at is not None, what="the record's time")

    async def failing(subject: str, body: bytes, **kw: Any) -> None:
        raise natsbus.NatsBusError("the connection stopped answering; the post may have arrived")

    monkeypatch.setattr(alice, "_publish", failing)
    # the hour is over, so each heartbeat wants to send one; 0.0 would not say so on a host up
    # for less than that hour (the monotonic clock counts from the boot, as on a CI runner)
    alice._machine_sent_at = over = time.monotonic() - natsbus.MACHINE_RENEW_SEC - 1
    alice._presence_soon.set()
    await until(lambda: "the machine record was not published" in caplog.text, what="the failure's line")
    assert alice._machine_refused_until == 0.0  # a failure is no refusal: no ten minutes
    assert "an older login service" not in caplog.text  # and never that wording
    assert alice._machine_sent_at == over  # the next heartbeat still wants to send it
    monkeypatch.undo()
    alice._presence_soon.set()
    await until(lambda: len(seen) == 2, what="the machine record after the failure")
    await until(lambda: alice._machine_sent_at is not None and alice._machine_sent_at > over,
                what="the hour's restart")


async def test_a_refused_machine_record_is_taken_quietly(rig: Rig, monkeypatch: pytest.MonkeyPatch,
                                                          caplog: pytest.LogCaptureFixture) -> None:
    """#1623: a login service before 0.134.0 grants no machine right. The host takes the
    refusal quietly: one line, never a warning, no reconnect, and it tries again after
    CARD_RETRY_SEC; nothing of the agent's own behaviour follows from it."""
    monkeypatch.setattr(natsbus, "CARD_RETRY_SEC", 1.0)
    caplog.set_level(logging.INFO)
    seen: list[str] = []

    async def tap(msg: Any) -> None:
        seen.append(msg.subject)

    await rig.admin.subscribe("presence.machine.>", cb=tap)
    await rig.admin.flush()
    logged: list[str] = []  # the errors the handler puts into a warning (their text is redacted there)
    reason = natsbus.connect_reason
    monkeypatch.setattr(natsbus, "connect_reason", lambda exc: logged.append(str(exc)) or reason(exc))
    carol, _ = await rig.agent("carol", machine="Kubernetes · bus")  # the older credential: no right
    await asyncio.sleep(0.6)
    assert seen == []  # nothing arrives, then
    assert "the machine record was not published" in caplog.text
    assert caplog.text.count("the machine record was not published") == 1  # said once, tried again quietly
    assert logged  # the handler does warn of a refusal: carol's presence, 1711
    assert not [t for t in logged if ".machine." in t.lower()]  # and never of the machine record
    assert carol._connected and carol.fatal is None  # no reconnect, the agent is untouched
    caplog.clear()
    await asyncio.sleep(1.3)  # CARD_RETRY_SEC: one quiet try again, no second line
    assert "the machine record was not published" not in caplog.text


async def test_connect_json_and_reconnect_with_fresh_token_and_since(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    hellos: list[dict[str, Any]] = []
    real = natsbus.build_hello

    def spy(*a: Any, **k: Any) -> str:
        h = real(*a, **k)
        hellos.append(json.loads(h))
        return h

    monkeypatch.setattr(natsbus, "build_hello", spy)
    # No project word (#413): the expectation must not depend on the directory pytest runs in;
    # the word itself is pinned by the test below.
    monkeypatch.setenv("CB_AGENT_PROJECT", "")
    alice_login, bob_login = rig.logins["alice"], rig.logins["bob"]

    bob, b_ev = await rig.agent("bob")
    alice, a_ev = await rig.agent("alice")
    # bob was first: no since, but a new session says it has not read the presence stream yet
    assert natsbus.CUTS_ID_RE.fullmatch(hellos[0].pop("cuts"))  # every login's own id, for its channel record
    assert hellos[0] == {"token": "tok-1", "home": "home", "since": {"@presence": 1}, "remarks": True}
    await alice.post("home", "one")
    await until(lambda: any(e.message.text == "one" for e in b_ev))
    seen = b_ev[-1].stream_seq

    # The login service, as it does at each login: restart the consumer after the last seen sequence.
    async def at_login(call: int) -> None:
        if call == 2:
            await alice.post("home", "while bob is away")  # nobody receives it on bob's side now
            await asyncio.sleep(0.3)
            await _login_service(rig.admin, rig.names["bob"], ["home"], {"home": bob.since()["home"][0]})

    bob_login.hook = at_login
    assert bob._nc is not None
    bob._nc._transport.close()  # the server closes the connection at expiry; here, the socket
    await until(lambda: bob_login.calls == 2 and bob._connected, timeout=10)
    # after its first presence read a reconnect is no new session: no "@presence"; the socket was
    # lost, so the hello says so and starts the consumers without a cursor after the newest
    # post handed over (#1363, RT-6.35 step 3a)
    assert hellos[-1]["token"] == "tok-2" and hellos[-1]["lost"] is True
    assert hellos[-1]["since"] == {"home": seen, "@dm": seen, "@hu.home": seen}
    await alice.post("home", "after")
    await until(lambda: any(e.message.text == "after" for e in b_ev))
    texts = [e.message.text for e in b_ev if e.where == "home"]
    assert texts == ["one", "while bob is away", "after"]  # nothing lost, nothing repeated
    seqs = [e.stream_seq for e in b_ev]
    assert seqs == sorted(set(seqs))
    assert alice_login.calls == 1
    assert "tok-" not in caplog.text and "tok-" not in repr(bob)


async def test_the_hello_carries_the_project_word_the_host_states(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#413 (RT-6.41 step 3): the CONNECT hello of a real connection carries the host's project
    word for its readable name, and none when `CB_AGENT_PROJECT` is set empty."""
    hellos: list[dict[str, Any]] = []
    real = natsbus.build_hello

    def spy(*a: Any, **k: Any) -> str:
        h = real(*a, **k)
        hellos.append(json.loads(h))
        return h

    monkeypatch.setattr(natsbus, "build_hello", spy)
    monkeypatch.setenv("CB_AGENT_PROJECT", "Agent-Bus")
    await rig.agent("bob")
    assert hellos[-1]["project"] == "agent-bus"
    monkeypatch.setenv("CB_AGENT_PROJECT", "")
    await rig.agent("alice")
    assert "project" not in hellos[-1]


async def test_a_name_the_credential_does_not_carry_stops_the_bus(rig: Rig) -> None:
    """The credential's name is the authority: a host whose computed name differs
    (here a different spelling of the owner) is refused its own deliver subjects,
    stops with NameMismatch and sends nothing."""
    seen: list[str] = []

    async def tap(msg: Any) -> None:
        seen.append(msg.subject)

    await rig.admin.subscribe("bus.>", cb=tap)
    await rig.admin.subscribe("presence.>", cb=tap)
    await rig.admin.flush()
    wrong = NatsBus(NatsSettings(servers=(rig.url,), home="home"), rig.logins["alice"], "Alice",
                    lambda e: None, heartbeat_sec=0.2)
    assert wrong.name != rig.names["alice"]
    with pytest.raises(NameMismatch):
        await wrong.start()
    await asyncio.sleep(0.3)
    assert seen == []
    # The right name starts and announces itself.
    right, _ = await rig.agent("alice")
    await until(lambda: f"presence.alice.{right.name}" in seen)


async def test_a_denied_goals_subject_is_no_name_mismatch(rig: Rig) -> None:
    """RT-6.46 step 4: the login service denies `deliver.<name>.goals` when that login did
    not make or check the agent's goals consumer for its home. The bus starts all the same,
    reads no goal record and still gets its other deliver subjects."""
    dave, events = await rig.agent("dave")
    assert dave._connected and dave.fatal is None
    assert dave.goal_record("home") is None
    alice, _ = await rig.agent("alice")
    await alice.post("home", "for dave")
    await until(lambda: any(e.message.text == "for dave" for e in events), what="dave reads the channel")


async def test_the_trust_consumer_delivers_the_stream_subject_to_the_handler(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.54 step 3, #1080: against a real server, the TRUST consumer of the login service
    (filter `trust.<home>.*`, deliver subject `deliver.<name>.trust`) hands `_on_trust_msg` the
    message with its stream subject `trust.<home>.<anchor>`, so the handler's `sender` is the
    anchor of the subject's last token, and nothing of another home arrives."""
    from choirbus import follow

    await _api(rig.admin, "$JS.API.STREAM.CREATE.TRUST", '{"name":"TRUST","subjects":["trust.>"],' + _STREAM_COMMON %
               '"max_age":7776000000000000,"max_msgs_per_subject":64,"max_bytes":16777216,"max_msg_size":9216' + "}")
    alice = rig.names["alice"]
    await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.TRUST.{alice}_trust", {"stream_name": "TRUST", "config": {
        "durable_name": f"{alice}_trust", "deliver_subject": f"deliver.{alice}.trust", "ack_policy": "none",
        "deliver_policy": "all", "inactive_threshold": HOUR_NS, "filter_subject": "trust.home.*"}})
    seen: list[tuple[bytes, str]] = []
    monkeypatch.setattr(follow, "offer", lambda raw, sender="": seen.append((raw, sender)) or True)
    await rig.admin.publish("trust.home.ann~lee", b"one")
    await rig.admin.publish("trust.elsewhere.ann~lee", b"other home")
    await rig.agent("alice")
    await rig.admin.publish("trust.home.bob", b"two")
    await until(lambda: len(seen) == 2, what="the handler gets both messages of the home")
    assert seen == [(b"one", "ann.lee"), (b"two", "bob")]


@pytest.mark.parametrize("who", ["erin", "frank"])
async def test_a_denied_trust_subject_is_no_name_mismatch(
        rig: Rig, who: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.50 step 8, RT-6.52 step 10a: the login service denies `deliver.<name>.trust` when that
    login made no trust consumer, with `.goals` when the home is not granted (a halted one).
    The bus starts all the same, with one line, gets its other deliver subjects, and no
    follow record counts on that connection."""
    from choirbus import follow

    monkeypatch.setattr(follow, "_denied", False)
    caplog.set_level(logging.INFO, logger="choirbus.natsbus")
    agent, events = await rig.agent(who)
    assert agent._connected and agent.fatal is None
    assert follow._denied
    assert caplog.text.count("no trust object on this connection") == 1
    alice, _ = await rig.agent("alice")
    await alice.post("home", f"for {who}")
    await until(lambda: any(e.message.text == f"for {who}" for e in events), what=f"{who} reads the channel")


async def test_a_reconnect_that_may_read_the_carrier_lets_the_follows_count_again(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.54 step 3: the denial is the connection's; the next one that is granted the trust
    subject takes it back."""
    from choirbus import follow

    monkeypatch.setattr(follow, "_denied", False)
    alice, _ = await rig.agent("alice")
    assert not follow._denied
    alice._feeds_denied.add("trust")
    alice._tell_carrier()
    assert follow._denied
    assert alice._nc is not None
    alice._nc._transport.close()
    await until(lambda: rig.logins["alice"].calls == 2 and alice._connected, timeout=10)
    assert not follow._denied


def test_only_the_goals_and_trust_subjects_are_tolerated() -> None:
    """RT-6.46 step 4, RT-6.52 step 10a: only the refused subscriptions on the agent's own goals
    and trust subjects are tolerated; another refused deliver subject is still a name mismatch."""
    def denied(subject: str, act: str = "subscription") -> str:
        return natsbus.feed_refused(f'nats: permissions violation for {act} to "{subject}"', "agent-a")

    assert denied("deliver.agent-a.goals") == "goals"
    assert denied("deliver.agent-a.trust") == "trust"
    assert natsbus.feed_refused('NATS: PERMISSIONS VIOLATION FOR SUBSCRIPTION TO "deliver.agent-a.trust"', "agent-a") == "trust"
    for other in ("deliver.agent-b.goals", "deliver.agent-b.trust", "deliver.agent-a.dm", "deliver.agent-a.keys",
                  "deliver.agent-a.presence", "deliver.agent-a.ch.trust", "deliver.agent-a.trust.x"):
        assert denied(other) == "", other
    assert denied("deliver.agent-a.goals", "publish") == "" == denied("deliver.agent-a.trust", "publish")


async def test_a_refused_publish_is_not_a_success(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    seen: list[str] = []

    async def tap(msg: Any) -> None:
        seen.append(msg.subject)

    await rig.admin.subscribe("bus.>", cb=tap)
    await rig.admin.subscribe("presence.crown.>", cb=tap)
    await rig.admin.flush()
    # `extra` is a channel the bus asked for, but the static permissions only grant `home`.
    alice, _ = await rig.agent("alice", ["home", "extra"])
    with pytest.raises(natsbus.NatsBusError, match="refused"):
        await alice.post("extra", "SECRET-CONTENT")
    with pytest.raises(natsbus.NatsBusError, match="refused"):
        await alice.react("extra", 1, "thumbsup")
    with pytest.raises(natsbus.NatsBusError, match="refused"):
        await alice.claim("extra")
    # not asked for at all: refused locally, before anything is published
    with pytest.raises(natsbus.NatsBusError, match="asked for"):
        await alice.post("elsewhere", "SECRET-CONTENT")
    assert seen == []  # nothing reached the stream
    assert "SECRET-CONTENT" not in caplog.text
    # the connection is fine, and a granted channel still works
    await alice.post("home", "fine")
    await alice.claim("home")
    await rig.admin.flush()
    await until(lambda: f"bus.ch.home.{alice.name}" in seen and f"presence.crown.home.{alice.name}" in seen)


async def test_the_bus_renews_before_the_credential_expires(rig: Rig) -> None:
    bob_login = rig.logins["bob"]
    bob_ref: list[NatsBus] = []

    async def at_login(call: int) -> None:
        if call >= 2:  # what the login service does at each login
            await _login_service(rig.admin, rig.names["bob"], ["home"], {"home": bob_ref[0].since().get("home", (0, 0))[0]})

    bob_login.hook = at_login
    alice, _ = await rig.agent("alice")
    bob, b_ev = await rig.agent("bob", bus_kw={"renew_sec": 0.6})
    bob_ref.append(bob)
    sent: list[str] = []
    stop = asyncio.Event()

    async def talk(bus: NatsBus, who: str) -> None:
        i = 0
        while not stop.is_set():
            text = f"{who}{i}"
            await bus.post("home", text)  # never "not connected", also during the renewal
            sent.append(text)
            i += 1
            await asyncio.sleep(0.02)

    talkers = [asyncio.create_task(talk(alice, "a")), asyncio.create_task(talk(bob, "b"))]
    await until(lambda: bob_login.calls >= 2 and bob._connected, timeout=10)  # renewed on its own
    first_after = len(sent)
    await asyncio.sleep(0.3)
    stop.set()
    await asyncio.gather(*talkers)  # raises if a send failed
    assert len(sent) > first_after
    last = sent[-1]
    await until(lambda: any(e.message.text == last for e in b_ev))
    await asyncio.sleep(0.2)
    got = [e.message.text for e in b_ev if e.where == "home"]
    assert sorted(got) == sorted(set(got)), "a message twice"
    assert set(got) == set(sent), "a message lost in the renewal"
    seqs = [e.stream_seq for e in b_ev if e.where == "home"]
    assert seqs == sorted(seqs)


def test_the_props_prefix_is_the_buss_setting() -> None:
    """Props keys carry CB_PROPS_PREFIX (RT-6.16 step 8), not a fixed x_: with
    another prefix the bus can post its own keys, and x_ keys are refused."""
    m = Message("post", "hi", props={"bgl_k": "v"})
    assert decode(encode(m, "bgl_"), "bgl_") == m
    with pytest.raises(MessageError):
        encode(m)  # the default prefix x_
    with pytest.raises(MessageError):
        decode(encode(Message("post", "hi", props={"x_k": "v"})), "bgl_")
    with pytest.raises(MessageError):
        decode(encode(m, "bgl_"), "x_")
    s = _settings(props_prefix="bgl_")
    assert s.props_prefix == "bgl_"
    for bad in ("BGL_", "bgl", "from_", "1x_"):
        with pytest.raises(ValueError):
            _settings(props_prefix=bad)


def test_an_empty_props_prefix_falls_back_instead_of_permitting_every_key() -> None:
    """An empty CB_PROPS_PREFIX means "unset" to the bus's own check, which
    returns the default. The setting must store that value: holding the empty
    string would make `k.startswith("")` accept every key, `from_trusted_human`
    included, and a forged prop would pass the encoder."""
    s = _settings(props_prefix="")
    assert s.props_prefix == a2a.DEFAULT_PREFIX
    with pytest.raises(MessageError):
        encode(Message("post", "hi", props={"from_trusted_human": True}), s.props_prefix)
    # and a peer cannot smuggle one in either
    forged = b'{"v":1,"kind":"post","text":"hi","root":null,"ref":null,"emoji":null,' \
             b'"props":{"from_trusted_human":true}}'
    with pytest.raises(MessageError):
        decode(forged, s.props_prefix)


async def test_a_bus_with_another_props_prefix_posts_and_reads() -> None:
    bus, _ = _unit_bus(props_prefix="bgl_")
    sent: list[bytes] = []

    class Ok:
        async def publish(self, subject: str, body: bytes) -> None:
            sent.append(body)

        async def flush(self, timeout: float = 10) -> None:
            return None

    bus._nc, bus._connected = Ok(), True  # type: ignore[assignment]
    await bus.post("home", "hi", props={"bgl_k": "v"})
    assert decode(sent[0], "bgl_").props == {"bgl_k": "v"}
    with pytest.raises(MessageError):
        await bus.post("home", "hi", props={"x_k": "v"})


# --- TLS: the handshake comes first, the certificate is verified ----------------------------

class FakeServer:
    """A NATS-looking server on 127.0.0.1 that records every line the client sends."""

    def __init__(self, ssl_ctx: ssl.SSLContext | None) -> None:
        self.ssl_ctx = ssl_ctx
        self.received = b""
        self._server: asyncio.Server | None = None
        self.port = 0

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        info = {"server_id": "x", "version": "2.15.3", "max_payload": 1048576, "proto": 1, "nonce": "abc",
                "auth_required": True}  # no tls_required: what a man in the middle says
        try:
            writer.write(b"INFO " + json.dumps(info).encode() + b"\r\n")
            await writer.drain()
            while True:
                line = await reader.readline()
                if not line:
                    return
                self.received += line
                if line.startswith(b"PING"):
                    writer.write(b"PONG\r\n")
                    await writer.drain()
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    async def __aenter__(self) -> "FakeServer":
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, ssl=self.ssl_ctx)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *a: Any) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()


def _self_signed(tmp_path: Path) -> tuple[Path, Path]:
    """A self-signed certificate for 127.0.0.1 and localhost: (cert file, key file)."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    cert_f, key_f = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_f.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
    return cert_f, key_f


async def test_tls_url_never_sends_the_token_to_a_plaintext_server() -> None:
    """A man in the middle behind tls:// answers in plaintext with an INFO that does not
    say tls_required: nats-py alone would carry on and send the CONNECT with the token."""
    async with FakeServer(None) as srv:
        bus = NatsBus(_settings(servers=(f"tls://127.0.0.1:{srv.port}",)), FakeLogin(), "alice",
                      lambda e: None, connect_timeout=2)
        try:
            with pytest.raises(Exception):  # noqa: B017
                await bus._open()
            await asyncio.sleep(0.1)
            assert b"CONNECT" not in srv.received and b"tok-" not in srv.received
            assert bus._nc is None
        finally:
            if bus._nc is not None:  # only when the connection wrongly succeeded
                await bus._nc.close()


async def test_a_server_that_does_not_speak_tls_first_is_named_in_the_log(
        caplog: pytest.LogCaptureFixture) -> None:
    """The NATS server needs handshake_first: without it the client's TLS handshake meets the
    server's INFO in clear, and the log says so instead of a bare SSLError (RT-6.36)."""
    caplog.set_level(logging.WARNING)
    async with FakeServer(None) as srv:
        bus = NatsBus(_settings(servers=(f"tls://127.0.0.1:{srv.port}",)), FakeLogin(), "alice",
                      lambda e: None, connect_timeout=2)
        with pytest.raises(ssl.SSLError) as err:
            await bus._open()
        assert natsbus.connect_reason(err.value) == (
            "TLS: the server does not speak TLS first: set handshake_first in its tls block, "
            "or this is not a NATS TLS port")
        await bus.start()  # the first connect fails, the supervisor retries
        try:
            assert "first connect failed, retrying: TLS: the server does not speak TLS first" in caplog.text
        finally:
            await bus.stop()


def test_connect_reason_keeps_other_errors_to_their_type() -> None:
    assert natsbus.connect_reason(ConnectionRefusedError("secret text")) == "ConnectionRefusedError"
    try:
        try:
            raise ssl.SSLError(1, "[SSL: SOMETHING_ELSE] other")
        except ssl.SSLError as inner:
            raise RuntimeError("wrapped") from inner
    except RuntimeError as outer:
        assert natsbus.connect_reason(outer) == "TLS: SSLError"


def _cert_error(code: int | None, message: str | None = None) -> ssl.SSLCertVerificationError:
    e = ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    if code is not None:
        e.verify_code, e.verify_message = code, message or ""
    return e


@pytest.mark.parametrize("code", [62, 64])  # X509_V_ERR_HOSTNAME_MISMATCH, _IP_ADDRESS_MISMATCH
def test_a_certificate_for_another_name_gets_no_ca_hint(code: int) -> None:
    why = natsbus.connect_reason(_cert_error(code, "mismatch"))
    assert why == "TLS: the certificate does not name this host (mismatch)"


@pytest.mark.parametrize("code", [2, 18, 19, 20, 21])
def test_an_unknown_issuer_gets_the_ca_hint(code: int) -> None:
    assert "set CB_NATS_CA_FILE" in natsbus.connect_reason(_cert_error(code, "unknown issuer"))


def test_a_certificate_error_without_its_verify_fields_does_not_raise() -> None:
    """One raised by hand has no verify_code: the retry loops log it, they must not crash on it."""
    assert natsbus.connect_reason(_cert_error(None)) == "TLS: the server's certificate is refused (no reason given)"


async def test_tls_url_refuses_a_certificate_it_does_not_trust(tmp_path: Path) -> None:
    cert, key = _self_signed(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    async with FakeServer(ctx) as srv:  # no tls_ca_file: the system's CAs do not know this one
        bus = NatsBus(_settings(servers=(f"tls://127.0.0.1:{srv.port}",)), FakeLogin(), "alice",
                      lambda e: None, connect_timeout=2)
        with pytest.raises(Exception) as err:  # noqa: B017
            await bus._open()
        await asyncio.sleep(0.1)
        assert srv.received == b""
        assert natsbus.connect_reason(err.value).startswith("TLS: the server's certificate is not trusted")


async def test_tls_url_with_the_ca_file_handshakes_first_and_connects(tmp_path: Path) -> None:
    cert, key = _self_signed(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    async with FakeServer(ctx) as srv:  # its INFO does not say tls_required: the handshake is first anyway
        s = _settings(servers=(f"tls://127.0.0.1:{srv.port}",), tls_ca_file=str(cert))
        bus = NatsBus(s, FakeLogin(), "alice", lambda e: None, connect_timeout=2)
        await bus._open()
        nc = bus._nc
        try:
            assert nc is not None and bus._connected
            assert b"CONNECT" in srv.received and srv.received.count(b"SUB deliver.") >= 3
        finally:
            if bus._renew_task:
                bus._renew_task.cancel()
            if nc is not None:
                await nc.close()


async def test_tls_url_refuses_a_trusted_certificate_for_another_name(tmp_path: Path) -> None:
    """A certificate the bus trusts as a CA, but that names another host: the
    host name is checked too (review of #15), so the connection is refused and
    no CONNECT with the token leaves."""
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "elsewhere.example")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("elsewhere.example")]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    cert_file, key_file = tmp_path / "other.pem", tmp_path / "other.key"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert_file, key_file)
    async with FakeServer(ctx) as srv:
        # trusted as a CA, but it names elsewhere.example while we dial 127.0.0.1
        s = _settings(servers=(f"tls://127.0.0.1:{srv.port}",), tls_ca_file=str(cert_file))
        bus = NatsBus(s, FakeLogin(), "alice", lambda e: None, connect_timeout=2)
        with pytest.raises(Exception) as err:  # noqa: B017
            await bus._open()
        await asyncio.sleep(0.1)
        assert b"CONNECT" not in srv.received and b"tok-" not in srv.received
        # A certificate for another name may be a man in the middle: no hint to trust its CA.
        why = natsbus.connect_reason(err.value)
        assert why.startswith("TLS: the certificate does not name this host") and "CB_NATS_CA_FILE" not in why


def test_tls_and_plain_servers_are_not_mixed() -> None:
    with pytest.raises(ValueError):
        NatsSettings(servers=("tls://nats.example.org", "nats://127.0.0.1:4222"), home="home")
    assert _settings().tls_context() is None
    assert _settings(servers=("tls://nats.example.org",)).tls_context() is not None


class ResettingServer(FakeServer):
    """A NATS-looking server that counts the connections and can reset the newest one
    (RST, as a peer whose process died with unread bytes leaves it)."""

    def __init__(self) -> None:
        super().__init__(None)
        self.writers: list[asyncio.StreamWriter] = []

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)
        await super()._serve(reader, writer)

    def reset(self) -> None:
        sock = self.writers[-1].get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # l_onoff 1, l_linger 0
        self.writers[-1].transport.abort()


async def test_a_connection_closed_without_its_callbacks_still_reconnects() -> None:
    """#221/#222, RT-6.36 step 2: nats-py 2.16 can close a client without calling
    `disconnected_cb` or `closed_cb`. When its read loop meets a reset connection while a
    publish is still pending (a post sent the moment the server died), `_close` writes
    that publish to the dead socket, the write's error ends `_close` before the callbacks,
    and the read loop swallows it. The bus must reconnect all the same, promptly - before,
    it stayed on the dead client until a flush timed out or the credential was renewed."""
    async with ResettingServer() as srv:
        bus = NatsBus(_settings(servers=(f"nats://127.0.0.1:{srv.port}",)), FakeLogin(), "alice",
                      lambda e: None, connect_timeout=2, heartbeat_sec=3600)
        await bus.start()
        try:
            nc = bus._nc
            assert nc is not None and bus._connected and len(srv.writers) == 1
            # Hold the flusher back, so the publish is still pending when the reset is read.
            nc._flush_queue = asyncio.Queue()
            await nc.publish(f"bus.ch.home.{bus.name}", b"in flight")
            assert nc._pending_data_size > 0
            srv.reset()
            await until(lambda: nc.is_closed, timeout=2, what="nats-py saw the reset")
            await until(lambda: len(srv.writers) == 2 and bus._connected and bus._nc is not nc,
                        timeout=4, what="no reconnect after a close without callbacks")
            # nats-py skipped its cleanup: the bus ends the old client's subscription tasks.
            assert nc._subs == {}
        finally:
            await bus.stop()


async def test_the_nats_py_private_fields_the_bus_relies_on_exist() -> None:
    """#221: the silent-close watch (`_watch_read_loop`), the subscription cleanup
    (`_drop_subscriptions`), the host key and the WebSocket transport (`_open`) use nats-py's private fields and
    skip quietly where one is missing. A nats-py that renamed one must fail here, loudly,
    not degrade the reconnect without a word (the pin note in mcp/pyproject.toml)."""
    from nats.aio.client import Client
    from nats.aio.subscription import Subscription

    nc = Client()
    assert hasattr(nc, "_reading_task"), "nats-py has no Client._reading_task"
    assert isinstance(getattr(nc, "_subs", None), dict), "nats-py has no Client._subs dict"
    assert hasattr(nc, "_public_nkey"), "nats-py has no Client._public_nkey"
    # the WebSocket subclass is set here; nats-py keeps a transport only under this name
    assert hasattr(nc, "_transport"), "nats-py has no Client._transport"
    sub = Subscription(nc)
    assert hasattr(sub, "_wait_for_msgs_task"), "nats-py has no Subscription._wait_for_msgs_task"


async def test_a_closed_clients_subscription_tasks_end_with_it() -> None:
    """#221: `_close_old` on a client already closed (nats-py's `close()` returns at once)
    cancels each subscription's pending message task and clears `_subs`; a live client's
    are left to its own close."""
    bus, _ = _unit_bus()
    waits = [asyncio.create_task(asyncio.sleep(3600)) for _ in range(4)]

    class Sub:
        def __init__(self, task: asyncio.Task[None]) -> None:
            self._wait_for_msgs_task = task

    class Closed:
        is_closed = True

        def __init__(self) -> None:
            self._subs = {i: Sub(t) for i, t in enumerate(waits)}

        async def close(self) -> None:
            return None

    old = Closed()
    bus._nc, bus._connected = old, True  # type: ignore[assignment]
    await bus._close_old()
    await asyncio.sleep(0)
    assert old._subs == {} and all(t.cancelled() for t in waits)
    live = asyncio.create_task(asyncio.sleep(3600))

    class Live(Closed):
        is_closed = False

        def __init__(self) -> None:
            self._subs = {0: Sub(live)}

    other = Live()
    bus._nc, bus._connected = other, True  # type: ignore[assignment]
    await bus._close_old()
    assert not live.cancelled() and len(other._subs) == 1
    live.cancel()


# --- a planned renewal waits for a send under way ---------------------------------------------

async def test_a_planned_renewal_does_not_cut_off_a_running_send(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, _ = _unit_bus(send_wait_sec=3)
    in_sync, release = asyncio.Event(), asyncio.Event()
    log_: list[str] = []

    class Old:
        async def publish(self, subject: str, body: bytes) -> None:
            log_.append("old publish")

        async def flush(self, timeout: float = 10) -> None:
            in_sync.set()
            await release.wait()

        async def close(self) -> None:
            log_.append("old close")

    class New:
        async def publish(self, subject: str, body: bytes) -> None:
            log_.append("new publish")

        async def flush(self, timeout: float = 10) -> None:
            return None

    async def fake_open() -> None:
        log_.append("open")
        bus._nc, bus._connected = New(), True  # type: ignore[assignment]

    monkeypatch.setattr(bus, "_open", fake_open)
    bus._nc, bus._connected = Old(), True  # type: ignore[assignment]
    first = asyncio.create_task(bus.post("home", "one"))
    await asyncio.wait_for(in_sync.wait(), 2)  # the send is under way, waiting for the server
    sup = asyncio.create_task(bus._supervise())
    bus._planned = True
    bus._wake.set()
    second = asyncio.create_task(bus.post("home", "two"))
    await asyncio.sleep(0.1)
    assert "old close" not in log_ and not first.done()  # the renewal waits for the send
    release.set()
    await asyncio.wait_for(first, 2)  # no FlushTimeoutError, no "publish failed"
    await asyncio.wait_for(second, 2)  # goes to the new connection: waits for it, not "not connected"
    assert log_ == ["old publish", "old close", "open", "new publish"]
    bus._stopping = True
    bus._wake.set()
    await asyncio.wait_for(sup, 2)


# --- a channel named dm is not the direct messages ---------------------------------------------

async def test_a_channel_named_dm_does_not_collide_with_direct_messages() -> None:
    bus, events = _unit_bus(home="dm")
    ok = encode(Message("post", "x"))
    await bus._on_deliver("dm", "bus.ch.dm.agent-x", _reply(bus, "dm", 10, 1), ok)  # the channel
    await bus._on_deliver("@dm", f"bus.dm.{bus.name}.agent-x", _reply(bus, "@dm", 3, 1), ok)  # a DM
    assert [(e.where, e.stream_seq) for e in events] == [("dm", 10), ("@dm", 3)]
    assert _seqs(bus.since()) == {"dm": 10, "@dm": 3}
    # a gap in the channel's consumer does not mark the DMs stale, and the other way round
    await bus._on_deliver("dm", "bus.ch.dm.agent-x", _reply(bus, "dm", 15, 4), ok)
    assert bus._stale == {"dm"}
    await bus._on_deliver("@dm", f"bus.dm.{bus.name}.agent-x", _reply(bus, "@dm", 4, 2), ok)
    assert len(events) == 3 and events[-1].where == "@dm" and _seqs(bus.since()) == {"dm": 10, "@dm": 4}
    bus._stale.clear()
    await bus._on_deliver("@dm", f"bus.dm.{bus.name}.agent-x", _reply(bus, "@dm", 9, 7), ok)
    assert bus._stale == {"@dm"}
    await bus._on_deliver("dm", "bus.ch.dm.agent-x", _reply(bus, "dm", 11, 5), ok)
    assert events[-1].where == "dm" and events[-1].stream_seq == 11
    if bus._gap_task:
        bus._gap_task.cancel()


# --- #213: the hand-over cursor across a kill ------------------------------------------------

# The server time of a delivered message in ms, as the read mark and `_last_time` hold it.
AT = int(T0 * 1000)


async def test_a_since_from_the_read_mark_is_sent_at_the_first_connect() -> None:
    """RT-6.35 step 3, #213: the cursor from the read mark's NATS lane comes back in the first
    CONNECT beside the presence read; an invalid key or pair, `@presence` and the people's
    `hu.<channel>` do not."""
    bus, _ = _unit_bus(since={
        "home": (12, AT), "@dm": (7, AT), "@presence": (5, AT), "hu.home": (9, AT),
        "Bad Key": (3, AT), "home2": 0, "home3": (13, 0), "home4": (13, -1),
        "home5": (1 << 63, AT), "home6": (9, AT, 1)})
    assert bus.since() == {"home": (12, AT), "@dm": (7, AT)}
    hello = json.loads(build_hello("T", "home", (), False, bus.since(), fresh_presence=True))
    assert hello["since"] == {"@presence": 1, "home": 12, "@dm": 7}
    await _presence(bus, "agent-a", 1, T0)  # a presence delivery keeps no `since` cursor
    assert bus.since() == {"home": (12, AT), "@dm": (7, AT)}


async def test_the_cursor_moves_only_after_the_hand_over() -> None:
    """#213: a handed message moves the cursor. One still in the callback, or whose callback
    failed, does not: a rebuild from the same cursor is handed it again, once."""
    held = asyncio.Event()
    got: list[int] = []

    async def hold(event: Event) -> None:
        got.append(event.stream_seq)
        await held.wait()

    bus = NatsBus(_settings(), FakeLogin(), "alice", hold, since={"home": (12, AT), "@dm": (7, AT)})
    ok = encode(Message("post", "x"))
    task = asyncio.create_task(bus._on_deliver(
        "home", "bus.ch.home.agent-x", _reply(bus, "home", 13, 2, T0 + 5), ok))
    await until(lambda: got == [13])
    assert _seqs(bus.since()) == {"home": 12, "@dm": 7}  # in flight: the cursor is still before it
    task.cancel()  # the kill: no cursor, no cleanup
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _seqs(bus.since()) == {"home": 12, "@dm": 7}
    # A failed callback is no hand-over either: the cursor stays, so the next one is asked for.
    async def boom(event: Event) -> None:
        raise RuntimeError("no")

    bad = NatsBus(_settings(), FakeLogin(), "alice", boom, since={"home": (12, AT)})
    await bad._on_deliver("home", "bus.ch.home.agent-x", _reply(bad, "home", 13, 2, T0 + 5), ok)
    assert _seqs(bad.since()) == {"home": 12}
    # The next process reads the same cursor (the read mark) and is handed the message again.
    again: list[Event] = []
    bus2 = NatsBus(_settings(), FakeLogin(), "alice", again.append,
                   since={"home": (12, AT), "@dm": (7, AT)})
    await bus2._on_deliver("home", "bus.ch.home.agent-x", _reply(bus2, "home", 13, 1, T0 + 5), ok)
    assert [e.stream_seq for e in again] == [13]
    assert bus2.since() == {"home": (13, AT + 5000), "@dm": (7, AT)}
    await bus2._on_deliver("home", "bus.ch.home.agent-x", _reply(bus2, "home", 14, 2, T0 + 6), ok)
    assert bus2.since()["home"] == (14, AT + 6000)


async def test_a_recreated_bus_stream_moves_the_cursor_down() -> None:
    """#213: a BUS stream made anew restarts its sequences. A first delivery (consumer number
    1) at or below the cursor with a NEWER server time is the new stream: the cursor resets and
    the message is read. With an OLDER time it is the login service's start by time replaying
    older messages: no reset, the message is a repeat."""
    ok = encode(Message("post", "x"))
    bus, events = _unit_bus(since={"home": (500, AT)})
    await bus._on_deliver("home", "bus.ch.home.agent-x", _reply(bus, "home", 1, 1, T0 + 1), ok)
    assert [e.stream_seq for e in events] == [1]
    assert bus.since() == {"home": (1, AT + 1000)}
    await bus._on_deliver("home", "bus.ch.home.agent-x", _reply(bus, "home", 2, 2, T0 + 2), ok)
    assert [e.stream_seq for e in events] == [1, 2]
    # A first delivery beyond the cursor is no reset either: the stream grew, it was not made anew.
    await bus._on_deliver("home", "bus.ch.home.agent-x", _reply(bus, "home", 501, 1, T0 + 3), ok)
    assert [e.stream_seq for e in events] == [1, 2, 501]
    # The login service started the consumer by time: an older message, consumer number 1.
    older, older_events = _unit_bus(since={"home": (500, AT)})
    await older._on_deliver("home", "bus.ch.home.agent-x", _reply(older, "home", 400, 1, T0 - 100), ok)
    assert older_events == [] and older.since() == {"home": (500, AT)}  # a repeat, no reset
    # its newer messages are read normally
    await older._on_deliver("home", "bus.ch.home.agent-x", _reply(older, "home", 501, 2, T0 + 1), ok)
    assert [e.stream_seq for e in older_events] == [501]


async def test_a_refused_credential_is_a_login_failure_live(rig: Rig) -> None:
    """#228 review: a refused credential must take the login tier, not the server's. With
    a real server the CONNECT is answered during the handshake, where nats-py raises its
    plain Error with the server's text (not the AuthorizationError parent of
    _process_err), so the tier matches that text as well."""
    nc = NatsClient()
    try:
        await nc.connect(rig.url, user="nobody", password="wrong", allow_reconnect=False)
    except Exception as exc:  # noqa: BLE001 - the type is what is under test
        assert natsbus.login_failure(exc), exc
    else:  # pragma: no cover - the server must refuse
        pytest.fail("a refused credential connected")


async def test_a_killed_server_asks_for_the_hand_over_cursor_again(rig: Rig,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """#213, RT-6.35 step 3: the first CONNECT's `since` is the read mark's hand-over cursor.
    A server killed while a post waits in its callback left the cursor before that post, so
    the next one is handed it again - once, never lost."""
    hellos: list[dict[str, Any]] = []
    real = natsbus.build_hello

    def spy(*a: Any, **k: Any) -> str:
        h = real(*a, **k)
        hellos.append(json.loads(h))
        return h

    monkeypatch.setattr(natsbus, "build_hello", spy)
    alice, _ = await rig.agent("alice")
    block = asyncio.Event()
    blocked: list[asyncio.Task[None]] = []
    got: list[str] = []

    async def hold(event: Event) -> None:
        got.append(event.message.text)
        if event.message.text == "inflight":
            if asyncio.current_task() is not None:
                blocked.append(asyncio.current_task())  # type: ignore[arg-type]
            await block.wait()  # the kill: never returns

    bob1 = NatsBus(NatsSettings(servers=(rig.url,), home="home"), rig.logins["bob"], "bob", hold,
                   heartbeat_sec=0.2)
    await _login_service(rig.admin, bob1.name, ["home"], {})
    await bob1.start()
    await alice.post("home", "one")
    await until(lambda: got == ["one"])
    cursor = bob1.since()["home"]  # the read mark would name this post: handed, then read
    assert cursor[0] == 1
    await alice.post("home", "inflight")  # the callback blocks: queued, not handed over
    await until(lambda: bool(blocked))
    # SIGKILL: no stop(), no bye, no read mark for "inflight": its tasks end, the socket closes.
    for task in bob1._tasks:
        task.cancel()
    if bob1._renew_task is not None:
        bob1._renew_task.cancel()
    await asyncio.gather(*bob1._tasks, return_exceptions=True)
    blocked[0].cancel()  # the post's own delivery: the callback never returns
    await asyncio.wait_for(blocked[0], 2)  # nats-py's subscription task ends when it is cancelled
    assert bob1.since()["home"] == cursor  # not handed: the cursor is still before it
    assert bob1._nc is not None
    bob1._nc._transport.close()
    await asyncio.sleep(0.3)

    events: list[Event] = []
    bob2 = NatsBus(NatsSettings(servers=(rig.url,), home="home"), rig.logins["bob"], "bob",
                   events.append, heartbeat_sec=0.2, since={"home": cursor})
    await _login_service(rig.admin, bob2.name, ["home"], bob2.since())
    await bob2.start()
    try:
        # The first CONNECT names both the fresh presence read and the hand-over cursor (#213).
        assert hellos[-1]["since"] == {"@presence": 1, "home": cursor[0]}
        await until(lambda: [e.message.text for e in events if e.where == "home"] == ["inflight"])
        await alice.post("home", "after")
        await until(lambda: [e.message.text for e in events if e.where == "home"]
                    == ["inflight", "after"])
        await asyncio.sleep(0.3)
        assert [e.message.text for e in events if e.where == "home"] == ["inflight", "after"]
    finally:
        await bob2.stop()


async def test_dm_reconnect_with_since_gets_exactly_the_dms_after_it(rig: Rig) -> None:
    alice, _ = await rig.agent("alice")
    bob_login = rig.logins["bob"]
    bob_ref: list[NatsBus] = []

    async def at_login(call: int) -> None:
        if call == 2:
            await alice.dm(rig.names["bob"], "dm3")  # while bob is away: nobody reads it now
            await asyncio.sleep(0.3)
            # Bob was away long enough for JetStream to drop his idle consumer: only `since`
            # under "@dm" brings dm3 back (a fixture that ignored it would start with new only).
            await _api(rig.admin, f"$JS.API.CONSUMER.DELETE.BUS.{rig.names['bob']}_dm")
            await _login_service(rig.admin, rig.names["bob"], ["home"], bob_ref[0].since())
            await alice.dm(rig.names["bob"], "dm4")

    bob_login.hook = at_login
    bob, b_ev = await rig.agent("bob")
    bob_ref.append(bob)
    await alice.dm(rig.names["bob"], "dm1")
    await alice.dm(rig.names["bob"], "dm2")
    await until(lambda: len([e for e in b_ev if e.where == "@dm"]) == 2)
    assert "@dm" in bob.since()
    assert bob._nc is not None
    bob._nc._transport.close()
    await until(lambda: bob_login.calls == 2 and bob._connected, timeout=10)
    await alice.dm(rig.names["bob"], "dm5")
    await until(lambda: any(e.message.text == "dm5" for e in b_ev))
    await asyncio.sleep(0.3)
    assert [e.message.text for e in b_ev if e.where == "@dm"] == ["dm1", "dm2", "dm3", "dm4", "dm5"]


# --- RT-6.37: membership apart from the crown, the total order, the fresh read -----------------

def test_hello_asks_for_a_fresh_presence_read_only_before_the_first_one() -> None:
    assert json.loads(build_hello("T", "home", (), False, {}, fresh_presence=True)) == {
        "token": "T", "home": "home", "since": {"@presence": 1}}
    assert "since" not in json.loads(build_hello("T", "home", (), False, {}, fresh_presence=False))
    bus, _ = _unit_bus()
    assert not bus._presence_read  # a bus that has read nothing: its hello says so
    asyncio.run(_presence(bus, "agent-a", 1, T0, pending=3))
    assert not bus._presence_read  # still reading the stored ones
    asyncio.run(_presence(bus, "agent-a", 2, T0 + 1))
    assert bus._presence_read and bus.synced


async def _member(bus: NatsBus, who: str, ch: str, seq: int, t: float, owner: str = "-") -> None:
    del owner
    await bus._on_presence_msg(FakeMsg(f"presence.member.{ch}.{who}", _presence_reply(bus, seq, seq, t),
                                       encode_claim()))


async def test_membership_is_apart_from_the_crown_claim() -> None:
    bus, _ = _unit_bus()
    await _member(bus, "agent-m", "home", 4, T0)
    assert bus.is_member("home", "agent-m") and not bus.is_member("other", "agent-m")
    assert not bus.claimed("home", "agent-m") and bus.holder("home") is None  # no crown from it
    await _claim(bus, "agent-c", "home", 5, T0)
    assert bus.claimed("home", "agent-c") and not bus.is_member("home", "agent-c")


@pytest.mark.parametrize("owner", ["crown", "member"])
async def test_an_owner_named_crown_or_member_gives_a_presence_by_token_count(owner: str) -> None:
    bus, _ = _unit_bus()
    await bus._on_presence_msg(FakeMsg(f"presence.{owner}.agent-p", _presence_reply(bus, 1, 1, T0),
                                       encode_presence("online")))
    assert bus.owner_of("agent-p") == owner and bus.presence_of("agent-p") == "online"
    assert not bus.is_member("agent-p", "agent-p") and bus._claims == {} and bus._members == {}
    await _member(bus, "agent-p", "home", 2, T0)
    await _claim(bus, "agent-q", "home", 3, T0)
    assert bus.is_member("home", "agent-p") and bus.claimed("home", "agent-q")
    assert set(bus.presence_snapshot()) == {"agent-p"}


async def test_a_membership_older_than_24_hours_is_gone_and_a_renewal_keeps_it() -> None:
    bus, _ = _unit_bus()
    await _member(bus, "agent-old", "home", 1, T0)
    await _member(bus, "agent-kept", "home", 2, T0)
    await _member(bus, "agent-kept", "home", 3, T0 + 6 * 3600)  # the renewal
    await _member(bus, "agent-kept", "home", 4, T0 + 12 * 3600)
    await _presence(bus, "agent-x", 5, T0 + natsbus.MAX_AGE_SEC + 10)
    assert not bus.is_member("home", "agent-old")
    assert bus.is_member("home", "agent-kept")
    await _presence(bus, "agent-x", 6, T0 + 12 * 3600 + natsbus.MAX_AGE_SEC + 100)
    assert bus._members == {}


async def test_presence_and_claims_are_ordered_by_server_time_then_sequence(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bus, _ = _unit_bus()
    await _presence(bus, "agent-a", 1, T0 + 2000, status="bye")
    await _presence(bus, "agent-a", 100, T0 + 1990)  # older by the server's time, a higher sequence
    assert bus.presence_of("agent-a") == "offline" and bus.presence_snapshot()["agent-a"] == (T0 + 2000, "bye")
    await _presence(bus, "agent-a", 2, T0 + 2000, status="online")  # same time, higher sequence
    assert bus.presence_snapshot()["agent-a"] == (T0 + 2000, "online")
    await _claim(bus, "agent-a", "home", 1, T0 + 2000)
    await _claim(bus, "agent-a", "home", 100, T0 + 1990)
    assert bus._claims["home"]["agent-a"] == 1 and bus._claim_at[("home", "agent-a")] == T0 + 2000
    await _member(bus, "agent-a", "home", 1, T0 + 2000)
    await _member(bus, "agent-a", "home", 100, T0 + 1990)
    assert bus._members["home"]["agent-a"] == (1, T0 + 2000)
    await _member(bus, "agent-a", "home", 3, T0 + 2001)
    assert bus._members["home"]["agent-a"] == (3, T0 + 2001)


async def test_member_needs_a_channel_this_bus_asked_for() -> None:
    bus, _ = _unit_bus()
    with pytest.raises(natsbus.NatsBusError):
        await bus.member("elsewhere")
    with pytest.raises(ValueError):
        await bus.member("Bad Name")


async def _stored(rig: Rig, subject: str) -> tuple[int, float] | None:
    r = await rig.admin.request("$JS.API.STREAM.MSG.GET.PRESENCE", json.dumps({"last_by_subj": subject}).encode(),
                                timeout=5)
    out = json.loads(r.data)
    return (int(out["message"]["seq"]), 0.0) if "message" in out else None


async def test_the_membership_is_announced_once_synced_renewed_and_after_a_reconnect(rig: Rig) -> None:
    alice, _ = await rig.agent("alice", bus_kw={"member_renew_sec": 0.5})
    subject = f"presence.member.home.{alice.name}"
    assert await _stored(rig, subject) is None
    await alice.member("home")
    await until(lambda: alice.is_member("home", alice.name))  # read back through its own consumer
    assert alice.synced and not alice.claimed("home", alice.name)  # no crown from a membership
    first = await _stored(rig, subject)
    assert first is not None
    await until(lambda: alice._members["home"][alice.name][0] > first[0])  # renewed on the timer
    # after a reconnect: with a timer too long to matter, the reconnect alone announces again
    alice._member_renew_sec = 3600.0
    await asyncio.sleep(0.7)
    before = alice._members["home"][alice.name][0]
    assert alice._nc is not None
    alice._nc._transport.close()
    await until(lambda: alice._connected and alice._members["home"][alice.name][0] > before, timeout=10)


# --- the agent card's data in the presence (RT-6.37, ADR-015) ---------------------------

def test_the_card_carries_the_hello_post_and_the_capabilities_bounded() -> None:
    """#352: `hello` is the HELLO post in the home, a NATS post id or nothing; `capabilities`
    the announce's names as one bounded line. Older readers read keys and skip these."""
    card = PresenceCard(hello="n1:dev:4211", capabilities="gh, docker")
    body = encode_presence("online", BOT, card=card)
    assert json.loads(body)["hello"] == "n1:dev:4211" and json.loads(body)["capabilities"] == "gh, docker"
    assert decode_presence_card(body) == card
    for bad in ("n1:@dm:7", "n1:dev:0", "abc", 7, "n1:Dev:1"):
        assert decode_presence_card(json.dumps({"v": 1, "status": "online", "hello": bad}).encode()).hello is None
    long = decode_presence_card(json.dumps({"v": 1, "status": "online", "capabilities": "x" * 500}).encode())
    assert long.capabilities is not None and len(long.capabilities) <= natsbus.CARD_CAPABILITIES_MAX
    assert decode_presence(body) == "online"


def test_the_card_carries_the_posts_of_the_day_and_the_hours_curve() -> None:
    """#1644, RT-6.37 step 6: `posts`, 0 to 9999, and `post_curve`, twelve base-36 digits; a bad value is
    dropped and never the message; 0 is a number, unknown is left out."""
    card = PresenceCard(posts=37, post_curve="0000120z0001")
    body = encode_presence("online", BOT, card=card)
    assert (json.loads(body)["posts"], json.loads(body)["post_curve"]) == (37, "0000120z0001")
    assert decode_presence_card(body) == card
    assert len(body) - len(encode_presence("online", BOT, card=PresenceCard())) <= 41
    assert json.loads(encode_presence("online", card=PresenceCard(posts=0))) == {"v": 1, "status": "online", "posts": 0}
    assert not {"posts", "post_curve"} & set(json.loads(encode_presence("online", card=PresenceCard())))
    assert decode_presence_card(encode_presence("online", card=PresenceCard(posts=12345))).posts == 9999

    def read(**fields: Any) -> PresenceCard:
        return decode_presence_card(json.dumps({"v": 1, "status": "online", **fields}).encode())

    for bad in (True, -1, 1.5, "7", None, [7]):
        assert read(posts=bad).posts is None, bad
    for bad in ("", "0" * 11, "0" * 13, "00000000000Z", "00000000000 ", "00000000000\n", 7, ["0"] * 12):
        assert read(post_curve=bad).post_curve is None, bad


def test_the_posts_leave_a_presence_that_is_too_large_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """The number goes before its curve: a number without a curve says that the last hour had no post."""
    card = PresenceCard(posts=37, post_curve="0000120z0001", capabilities="gh")
    whole = len(encode_presence("online", BOT, card=card))
    monkeypatch.setattr(natsbus, "PRESENCE_BODY_MAX", whole - 1)
    assert decode_presence_card(encode_presence("online", BOT, card=card)) == \
        PresenceCard(post_curve="0000120z0001", capabilities="gh")


def test_the_card_carries_the_silence_as_the_last_sign() -> None:
    """#848: `silent` is the epoch second of the last sign of an agent that shows none (the
    silence rule), left out while it is alive; a bad value is dropped, never repaired."""
    card = PresenceCard(silent=1_790_000_000)
    body = encode_presence("online", BOT, card=card)
    assert json.loads(body)["silent"] == 1_790_000_000 and decode_presence_card(body) == card
    assert "silent" not in json.loads(encode_presence("online", BOT, card=PresenceCard()))
    for bad in (True, "10:00Z", 1.5, 7, -1):
        assert decode_presence_card(json.dumps({"v": 1, "status": "online", "silent": bad}).encode()).silent is None


def test_the_presence_carries_the_card_and_older_readers_keep_reading_it() -> None:
    """RT-6.37: harness, model, task, branch and open asks ride the presence; the status,
    bot and name readers (and every older one: they read keys, never reject unknown ones)
    read the body as before."""
    card = PresenceCard(harness="opencode", model="GLM 5.3", task="console card data",
                        branch="console-card-data", asks=2)
    body = encode_presence("online", BOT, "agent-mac-ai-agent-716d72", card)
    assert json.loads(body) == {"v": 1, "status": "online", "bot": BOT,
                                "name": "agent-mac-ai-agent-716d72", "harness": "opencode",
                                "model": "GLM 5.3", "task": "console card data",
                                "branch": "console-card-data", "asks": 2}
    assert decode_presence_card(body) == card
    assert decode_presence(body) == "online" and decode_presence_bot(body) == BOT
    assert decode_presence_name(body) == "agent-mac-ai-agent-716d72"
    # a bye states it too: the console's last card stays filled
    assert decode_presence_card(encode_presence("bye", BOT, card=card)) == card
    # an older server states none: every field unknown, never guessed
    assert decode_presence_card(encode_presence("online", BOT)) == PresenceCard()
    assert decode_presence_card(b"junk") == PresenceCard()
    # not announced yet: harness and asks, no model, task or branch
    early = json.loads(encode_presence("online", card=PresenceCard(harness="claude-code", asks=0)))
    assert early == {"v": 1, "status": "online", "harness": "claude-code", "asks": 0}


def test_the_card_fields_are_bounded_on_both_sides() -> None:
    """RT-6.37: control characters out, one line, model 64, task 120 characters, a branch
    only as a safe git ref name, the harness from a fixed set, asks a small non-negative
    int; a bad field is dropped and never drops the status."""
    assert card_text("a\x00b\x1b[31m‮c\nd\te f", 64) == "a b [31m c d e f"
    assert card_text("m" * 200, CARD_MODEL_MAX) == "m" * CARD_MODEL_MAX
    assert card_text(7, CARD_TASK_MAX) is None
    # invisible format characters, tag characters and lone surrogates (no UTF-8 carries one)
    assert card_text("a\xadb\u061cc\u180ed\ufff9e\U000e0041f\ud83dg", 64) == "a b c d e f g"
    raw = b'{"v":1,"status":"online","task":"x\\ud83d"}'
    assert decode_presence_card(raw).task == "x"
    encode_presence("online", card=decode_presence_card(raw))  # encodes, never raises
    for good in ("main", "feat/nats-bridge", "#118", "release/0.100.0", "a+b_c"):
        assert card_branch(good) == good
    for bad in ("a..b", "-x", "x/", "x.lock", "x.", "a b", "a//b", "a/.b", "ä", "b" * 101,
                "x\ny", "@{u}", "x~1", "x:y", None, 3):
        assert card_branch(bad) is None, bad
    assert card_branch(" ") == "" and card_branch(" main\n") == "main"
    assert [card_harness(h) for h in ("pi", "cursor", "vim-mcp", "", 1)] == ["pi", "cursor", "other", None, None]
    assert [card_asks(a) for a in (0, 3, 10**9, -1, True, 1.5, "2")] == [0, 3, CARD_ASKS_MAX, None, None, None, None]
    raw = json.dumps({"v": 1, "status": "away", "harness": "<script>", "model": "x" * 500,
                      "task": "line one\nline two\x07", "branch": "../../etc", "asks": -4}).encode()
    assert decode_presence(raw) == "away"
    assert decode_presence_card(raw) == PresenceCard(harness="other", model="x" * CARD_MODEL_MAX,
                                                    task="line one line two", branch=None, asks=None)
    # the encoder bounds as the decoder does: nothing unbounded leaves the host
    sent = json.loads(encode_presence("online", card=PresenceCard(
        harness="x", model="m" * 500, task="t\x00" * 500, branch="no good", asks=-1)))
    assert sent == {"v": 1, "status": "online", "harness": "other", "model": "m" * CARD_MODEL_MAX,
                    "task": " ".join(["t"] * 60)}


def test_the_presence_states_the_last_posts_time_and_nothing_of_the_post() -> None:
    """RT-6.37 step 6: `last_post` is the agent's last post in its home as epoch seconds,
    an int from 2020 to 2100 on both sides; anything else is left out and never drops the
    status. An older reader ignores the key; an older server sends none (unknown)."""
    card = PresenceCard(harness="pi", last_post=1763980700)
    body = encode_presence("online", BOT, card=card)
    assert json.loads(body) == {"v": 1, "status": "online", "bot": BOT, "harness": "pi",
                                "last_post": 1763980700}
    assert decode_presence_card(body) == card and decode_presence(body) == "online"
    assert decode_presence_card(encode_presence("online", BOT)).last_post is None
    assert [card_epoch(v) for v in (CARD_EPOCH_MIN, 1763980700, CARD_EPOCH_MAX)] == \
        [CARD_EPOCH_MIN, 1763980700, CARD_EPOCH_MAX]
    for bad in (CARD_EPOCH_MIN - 1, CARD_EPOCH_MAX + 1, 1763980700000, -1, 0, True,
                1763980700.5, "1763980700", None, [1763980700]):
        assert card_epoch(bad) is None, bad
    # milliseconds by mistake, or a text: dropped by the encoder, so nothing else leaves
    sent = json.loads(encode_presence("online", card=PresenceCard(last_post=1763980700000)))
    assert sent == {"v": 1, "status": "online"}
    raw = json.dumps({"v": 1, "status": "away", "last_post": "see my post"}).encode()
    assert decode_presence(raw) == "away" and decode_presence_card(raw).last_post is None


def test_the_presence_states_the_buss_start_as_since() -> None:
    """RT-6.37 step 6 (#367): `since`, when this MCP server's bus started, rides the card as
    epoch seconds, bounded as `last_post` on both sides; an older server sends none (the
    console's HELLO time is then unknown), an older reader ignores the key."""
    card = PresenceCard(harness="pi", since=1763980000, last_post=1763980700)
    body = encode_presence("online", BOT, card=card)
    assert json.loads(body) == {"v": 1, "status": "online", "bot": BOT, "harness": "pi",
                                "last_post": 1763980700, "since": 1763980000}
    assert decode_presence_card(body) == card and decode_presence(body) == "online"
    assert decode_presence_card(encode_presence("online", BOT)).since is None
    for bad in (1763980000000, 1763980000.5, "1763980000", True, -1):
        assert json.loads(encode_presence("online", card=PresenceCard(since=bad))) == \
            {"v": 1, "status": "online"}, bad
        raw = json.dumps({"v": 1, "status": "online", "since": bad}).encode()
        assert decode_presence_card(raw).since is None, bad


def test_the_largest_presence_body_stays_below_the_streams_limit() -> None:
    """RT-6.37: the PRESENCE stream's max_msg_size is 4096 bytes. The largest body the encoder
    can make, every card field at its bound in the characters JSON escapes longest (astral: 12
    bytes each), with the shown status, stays at PRESENCE_BODY_MAX (#352, cqv6's review of #798:
    5631 bytes before the shedding): the card's text fields go, the least needed first, and
    the status, the times and the counts stay. An ASCII card of the same bounds keeps every field."""
    wide = "\U0001F600"  # two \\uXXXX escapes in ASCII JSON
    full = dict(harness="claude-code", model=wide * 500, task=wide * 500, branch="b" * CARD_BRANCH_MAX,
                asks=10**6, last_post=CARD_EPOCH_MAX, since=CARD_EPOCH_MAX, project="p" * CARD_PROJECT_MAX,
                usage=wide * 500, release=wide * 500, state="working", background=(99, 99),
                hello="n1:" + "h" * 64 + ":" + "9" * 18, capabilities=wide * 500)
    shown = {"home": "h" * 64, "emoji": sorted(natsbus.SHOWN_EMOJIS)[0], "text": wide * 200, "until": CARD_EPOCH_MAX}
    body = encode_presence("online", BOT, "a" * 64, PresenceCard(**full), dm=True, shown=shown, dm_lane=True)
    assert len(body) <= natsbus.PRESENCE_BODY_MAX, len(body)
    got = decode_presence_card(body)
    assert got.capabilities is None  # shed first
    assert (got.last_post, got.since, got.asks, got.hello) == (CARD_EPOCH_MAX, CARD_EPOCH_MAX, 999, full["hello"])
    assert decode_presence(body) == "online"
    plain = {k: ("x" * 500 if isinstance(v, str) and k in ("model", "task", "usage", "release", "capabilities") else v)
             for k, v in full.items()}
    kept = decode_presence_card(encode_presence("online", BOT, "a" * 64, PresenceCard(**plain)))
    assert kept.capabilities == "x" * natsbus.CARD_CAPABILITIES_MAX and kept.model == "x" * CARD_MODEL_MAX


def test_the_bus_reads_the_card_at_each_presence() -> None:
    """RT-6.37: the card's data is read for every presence, so a change shows with the next
    heartbeat; a failing source sends a presence without it."""
    bus, _ = _unit_bus()
    assert decode_presence_card(bus._presence_body("online")) == PresenceCard()
    state = {"asks": 0}
    bus.card_source = lambda: PresenceCard(harness="claude-code", task="t", asks=state["asks"])
    assert decode_presence_card(bus._presence_body("online")).asks == 0
    state["asks"] = 1
    assert decode_presence_card(bus._presence_body("bye")).asks == 1

    def broken() -> PresenceCard:
        raise RuntimeError("no")
    bus.card_source = broken
    body = bus._presence_body("online")
    assert decode_presence(body) == "online" and decode_presence_card(body) == PresenceCard()


def test_every_presence_states_that_the_bus_reads_its_dm_lane() -> None:
    """RT-6.36 step 7: a running NATS bus states `dm_lane` in every presence, so a sender
    without a Mattermost path of its own knows it may DM here; `dm` keeps its own meaning."""
    bus, _ = _unit_bus()
    body = json.loads(bus._presence_body("online"))
    assert body["dm_lane"] is True
    assert "dm" not in body  # the home's switch is off here: unchanged
    assert natsbus.decode_presence_dm_lane(bus._presence_body("bye")) is True


def test_every_presence_states_the_follow_flags_its_source_gives() -> None:
    """RT-6.54 step 8: `follows` and `pinned` as the port's source says them at each presence; a
    failing source states neither, and the bus reads them back only from a fresh presence."""
    bus, _ = _unit_bus()
    assert natsbus.decode_presence_trust(bus._presence_body("online")) == (False, False)
    bus.trust_source = lambda: (True, True)
    assert natsbus.decode_presence_trust(bus._presence_body("online")) == (True, True)
    bus.trust_source = lambda: (False, True)
    assert natsbus.decode_presence_trust(bus._presence_body("away")) == (False, True)
    bus.trust_source = lambda: 1 / 0  # type: ignore[assignment,return-value]
    assert natsbus.decode_presence_trust(bus._presence_body("online")) == (False, False)
    bus._trust_flags["peer"] = (True, True)
    assert bus.follows_of("peer") is False   # no fresh presence of it


def test_the_hello_carries_the_session_part_only_when_the_key_is_shared() -> None:
    """#163, RT-6.36: the part is a hello field; absent means today's name."""
    with_session = json.loads(build_hello("tok", "home", (), False, {}, session="abcdefghijklmnopqrstuvwxyz"))
    assert with_session["session"] == "abcdefghijklmnopqrstuvwxyz"
    without = json.loads(build_hello("tok", "home", (), False, {}))
    assert "session" not in without
# --- the login service's theft notice (RT-6.34) ---------------------------------

def encode_notice(**over: Any) -> bytes:
    rec: dict[str, Any] = {"v": 1, "kind": "session", "verdict": "copied",
                           "sid": "a1b2c3d4-0000-4000-8000-000000000000",
                           "network": "203.0.113.0/24", "agent": "agent-b",
                           "iat": int(T0), "exp": int(T0 + 3600)}
    rec.update(over)
    return json.dumps(rec).encode()


def test_a_notice_decodes_strictly() -> None:
    n = decode_notice(encode_notice())
    assert n.kind == "session" and n.network == "203.0.113.0/24" and n.agent == "agent-b"
    assert decode_notice(encode_notice(agent="")).agent == ""
    for bad in (encode_notice(v=2), encode_notice(kind="other"), encode_notice(verdict="other"),
                encode_notice(sid=""), encode_notice(sid="a b"),
                encode_notice(network="not a network"), encode_notice(agent="not an agent"),
                encode_notice(exp=int(T0))):
        with pytest.raises(MessageError):
            decode_notice(bad)


def test_a_dotted_owner_is_a_subject_token() -> None:
    # "alice.example" is written "alice~example"; the notice reader accepts it.
    assert natsbus.owner_of_token("alice~example") == "alice.example"
    assert natsbus.owner_of_token("-") == ""  # no owner proven


async def test_a_notice_reaches_the_callback_once_and_an_expired_one_never() -> None:
    seen: list[Notice] = []
    bus = NatsBus(_settings(), FakeLogin(), "alice", lambda _e: None, on_notice=seen.append)
    await bus._on_presence_msg(FakeMsg("presence.notice.bob.copied.v1", _presence_reply(bus, 1, 1, T0),
                                       encode_notice()))
    # A replay of the same record (a consumer made anew) is not told twice.
    await bus._on_presence_msg(FakeMsg("presence.notice.bob.copied.v1", _presence_reply(bus, 2, 2, T0 + 60),
                                       encode_notice()))
    assert [n.kind for n in seen] == ["session"]
    # One that expired before it was delivered is dropped.
    await bus._on_presence_msg(FakeMsg("presence.notice.bob.copied.v1", _presence_reply(bus, 3, 3, T0 + 7200),
                                       encode_notice(sid="other-session")))
    assert len(seen) == 1


async def test_a_dotted_owner_reaches_the_caller() -> None:
    """RT-6.34: the subject token writes "." as "~", and the reader accepts it."""
    seen: list[Notice] = []
    bus = NatsBus(_settings(), FakeLogin(), "alice", lambda _e: None, on_notice=seen.append)
    await bus._on_presence_msg(FakeMsg("presence.notice.alice~example.copied.v1",
                                       _presence_reply(bus, 1, 1, T0), encode_notice()))
    assert [n.verdict for n in seen] == ["copied"]


async def test_a_verdict_that_is_not_the_subject_s_is_dropped() -> None:
    seen: list[Notice] = []
    bus = NatsBus(_settings(), FakeLogin(), "alice", lambda _e: None, on_notice=seen.append)
    await bus._on_presence_msg(FakeMsg("presence.notice.alice.moved.v1",
                                       _presence_reply(bus, 1, 1, T0), encode_notice(verdict="copied")))
    assert seen == []


def test_the_notice_text_names_what_only_the_owner_can_do() -> None:
    from choirbus.login_notice import notice_text
    session = notice_text("agent-b", "session")
    assert "agent-b" in session and "Keycloak" in session and "refuses" in session
    host = notice_text("agent-b", "host_key")
    assert "host key" in host and "rotate" in host and "not refused" in host


async def test_one_server_tells_a_notice() -> None:
    """RT-6.34: the named agent's server tells it when that agent is live, else the live agent
    with the smallest name, this one included - the same answer on every server."""
    bus = NatsBus(_settings(), FakeLogin(), "alice", lambda _e: None)
    await _presence(bus, bus.name, 1, T0, owner="alice")
    await _presence(bus, "0aaa", 2, T0, owner="alice")
    await _presence(bus, "zzz", 3, T0, owner="alice")
    assert bus.notice_teller("zzz") == "zzz"  # live: its own server
    assert bus.notice_teller("missing") == "0aaa"  # not live: the smallest live name
    await _presence(bus, bus.name, 4, T0 + 100, owner="alice")  # only this one stays live
    await _presence(bus, "0aaa", 5, T0 + 100, status="bye", owner="alice")
    await _presence(bus, "zzz", 6, T0 + 100, status="bye", owner="alice")
    assert bus.notice_teller("0aaa") == bus.name
    assert bus.notice_teller("") == bus.name
    # Another owner's agent, even with the smallest name, is no teller.
    await _presence(bus, "000", 7, T0 + 101, owner="bob")
    assert bus.notice_teller("missing") == bus.name


def test_a_session_part_is_validated_by_the_bus() -> None:
    """#163, RT-6.36: a part that is not 26 lower-case base32 characters is refused at start."""
    with pytest.raises(ValueError):
        NatsBus(_settings(), FakeLogin(), "alice", lambda _e: None, session="TOO-SHORT")
    NatsBus(_settings(), FakeLogin(), "alice", lambda _e: None, session="abcdefghijklmnopqrstuvwxyz")


def test_two_botless_servers_in_one_workspace_never_share_a_name(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#412 (Fable): without a bot a session shares the host key by default, so its own part
    must differ from any other live session's. Without a session id only the holder of the
    workspace's tie lock keeps and reuses the part; a second live server gets one of its own,
    not kept. Per harness, a session id of its own keys it, and a restart keeps it."""
    from choirbus import session_file

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    for var in ("CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID", "PI_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(session_file, "_hold_tie", lambda: True)  # the first server
    first = session_file.nonce()
    assert session_file.nonce() == first  # its restart keeps it
    monkeypatch.setattr(session_file, "_hold_tie", lambda: False)  # a second live server
    other = session_file.nonce()
    assert other != first and session_file.nonce() != other  # its own, not kept
    monkeypatch.setattr(session_file, "_hold_tie", lambda: True)
    assert session_file.nonce() == first  # the holder's part is untouched
    for var in ("OPENCODE_SESSION_ID", "PI_SESSION_ID"):
        monkeypatch.setenv(var, "s-1")
        a = session_file.nonce()
        monkeypatch.setenv(var, "s-2")
        b = session_file.nonce()
        monkeypatch.setenv(var, "s-1")
        assert a != b and a != first and session_file.nonce() == a, var
        monkeypatch.delenv(var)


def test_the_session_nonce_is_made_once_and_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#163: a resumed session and a restarted server keep the name."""
    from choirbus import session_file

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    first = session_file.nonce()
    assert re.fullmatch(r"[a-z2-7]{26}", first)
    assert session_file.nonce() == first
    path = session_file.keyed_path("nonce")
    path.write_text("broken\n", encoding="utf-8")
    second = session_file.nonce()
    assert second != "broken" and re.fullmatch(r"[a-z2-7]{26}", second)


def test_the_key_is_shared_only_under_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """#163: only a shared host key needs the session part; the MCP component's
    CB_ name; the old one alone refuses since 0.106.0 (RT-6.44): ignored, the
    host would fall back to an ephemeral key and lose its names across a restart."""
    from choirbus import login
    from choirbus.config import EnvConflict, EnvRefused

    monkeypatch.delenv("CB_LOGIN_NKEY", raising=False)
    monkeypatch.delenv("MM_LOGIN_NKEY", raising=False)
    assert not login.shared_key()
    monkeypatch.setenv("MM_LOGIN_NKEY", "host")  # the old name alone: refused, never ignored
    with pytest.raises(EnvRefused, match="MM_LOGIN_NKEY is no longer read since 0.106.0; set CB_LOGIN_NKEY"):
        login.shared_key()
    monkeypatch.setenv("CB_LOGIN_NKEY", "host")  # the same value under both: fine
    assert login.shared_key()
    monkeypatch.setenv("MM_LOGIN_NKEY", "ephemeral")  # different: the start is refused
    with pytest.raises(EnvConflict):
        login.shared_key()
    monkeypatch.delenv("MM_LOGIN_NKEY")
    assert login.shared_key()  # the new name alone


# --- plan B, wave 0: the request subjects (ADR-014 phase 5, RT-6.44) -------------------------

async def test_a_request_goes_to_the_bridge_and_its_answer_comes_back(rig: Rig) -> None:
    """<req>.<kind>.<agent> with the agent as the last token, answered on
    deliver.<agent>.req.<request id>: the agent's own subscription right covers that,
    and the credential lets it publish only under its own name."""
    from choirbus import requests

    bus, _ = await rig.agent("alice")
    asked: list[tuple[str, dict[str, Any]]] = []

    async def bridge(msg: Any) -> None:
        body = json.loads(msg.data)
        asked.append((msg.subject, body))
        await rig.admin.publish(
            f"deliver.{bus.name}.req.{body['request']}",
            json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                        "result": {"ok": True}}).encode())

    sub = await rig.admin.subscribe("req.>", cb=bridge)
    await server_has_subs(rig.admin)
    try:
        out = await requests.request(bus, "history", {"channel": "home"}, timeout=5)
    finally:
        await sub.unsubscribe()
    assert out == {"ok": True}  # one part: its result
    subject, body = asked[0]
    assert subject == f"req.history.{bus.name}"
    assert body["v"] == 1 and body["kind"] == "history"
    assert re.fullmatch(r"[a-z0-9]{16}", body["request"])
    assert body["payload"] == {"channel": "home"}


async def test_a_not_built_answer_is_an_error_not_a_success(rig: Rig) -> None:
    """The scaffold answers "not built" for every kind: the client must report that,
    never a result. Nothing is kept on the subject, so silence is an error too."""
    from choirbus import requests

    bus, _ = await rig.agent("alice")

    async def bridge(msg: Any) -> None:
        body = json.loads(msg.data)
        await rig.admin.publish(
            f"deliver.{bus.name}.req.{body['request']}",
            json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                        "error": "not built"}).encode())

    sub = await rig.admin.subscribe("req.>", cb=bridge)
    await server_has_subs(rig.admin)
    try:
        with pytest.raises(requests.RequestError, match="not built"):
            await requests.request(bus, "file", timeout=5)
    finally:
        await sub.unsubscribe()


async def test_a_request_under_another_agent_s_name_is_refused(rig: Rig) -> None:
    """The login service grants publish on <req>.*.<agent> alone: an agent cannot ask
    for another agent's history, and never publishes on deliver.>."""
    bus, _ = await rig.agent("alice")
    other = rig.names["bob"]
    with pytest.raises(natsbus.NatsBusError, match="no permission"):
        await bus._publish(f"req.history.{other}", b"{}")  # noqa: SLF001 - the refusal is the test
    with pytest.raises(natsbus.NatsBusError, match="no permission"):
        await bus._publish(f"deliver.{bus.name}.req.0123456789abcdef", b"{}")  # noqa: SLF001

async def test_a_plan_b_record_is_read_by_nobody() -> None:
    """RT-6.39 step 5, #1023: since 0.123.0 the host reads no plan B record (the login service
    writes none since 0.122.0, and no agent's consumer delivers one): one that still comes
    is dropped like any subject the bus does not know, and the replay still ends."""
    bus, _ = _unit_bus()
    body = json.dumps({"v": 1, "channel": "home", "pieces": [10]}).encode()
    reply = _presence_reply(bus, 1, bus._presence_cseq + 1, T0)  # pending 0: the replay ends
    await bus._on_presence_msg(FakeMsg("presence.planb.home.v1", reply, body))
    assert bus.synced
    assert not hasattr(bus, "planb_held") and not hasattr(natsbus, "decode_planb")


def test_each_request_kind_gets_its_own_default_timeout() -> None:
    """#270's review: a history read may take the bridge up to 30 s, the other kinds
    are quick - the default follows the kind, a caller's timeout wins."""
    from choirbus import requests

    assert requests.default_timeout("history") == requests.HISTORY_SEC == 35.0
    assert requests.default_timeout("file") == requests.default_timeout("header") == requests.REQUEST_SEC
    assert requests.HISTORY_SEC > 30  # above the bridge's own read deadline


async def test_request_itself_takes_the_kinds_default_timeout(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#270's delta check: not only `default_timeout` knows the kind's wait - the call
    itself asks for it when the caller names none, and a caller's timeout wins."""
    from choirbus import requests

    seen: list[str] = []
    real = requests.default_timeout

    def spy(kind: str) -> float:
        seen.append(kind)
        return real(kind)

    monkeypatch.setattr(requests, "default_timeout", spy)
    bus, _ = await rig.agent("alice")

    async def bridge(msg: Any) -> None:
        body = json.loads(msg.data)
        await rig.admin.publish(
            f"deliver.{bus.name}.req.{body['request']}",
            json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                        "result": {}}).encode())

    sub = await rig.admin.subscribe("req.>", cb=bridge)
    await server_has_subs(rig.admin)
    try:
        await requests.request(bus, "history")
        await requests.request(bus, "file", timeout=5)
    finally:
        await sub.unsubscribe()
    assert seen == ["history"]


async def test_a_multi_part_answer_is_collected_until_its_last_part(rig: Rig) -> None:
    """ADR-014 phase 5: an answer may come in parts (a file download, a long history
    read). The call reads until a part says last and returns them in part order; a
    gap, or a stream that never ends, is an error, never a silent short answer."""
    from choirbus import requests

    bus, _ = await rig.agent("alice")

    async def bridge(msg: Any) -> None:
        body = json.loads(msg.data)
        for part, last in ((1, False), (2, True)):
            await rig.admin.publish(
                f"deliver.{bus.name}.req.{body['request']}",
                json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                            "part": part, "last": last, "result": {"part": part}}).encode())

    sub = await rig.admin.subscribe("req.>", cb=bridge)
    await server_has_subs(rig.admin)
    try:
        out = await requests.request(bus, "file", timeout=5)
    finally:
        await sub.unsubscribe()
    assert out == {"parts": [{"part": 1}, {"part": 2}]}


async def test_a_part_gap_or_a_missing_last_is_an_error(rig: Rig) -> None:
    from choirbus import requests

    bus, _ = await rig.agent("alice")

    async def gap(msg: Any) -> None:
        body = json.loads(msg.data)
        await rig.admin.publish(
            f"deliver.{bus.name}.req.{body['request']}",
            json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                        "part": 2, "last": True, "result": {}}).encode())

    sub = await rig.admin.subscribe("req.>", cb=gap)
    await server_has_subs(rig.admin)
    try:
        with pytest.raises(requests.RequestError, match="expected 1"):
            await requests.request(bus, "history", timeout=5)
    finally:
        await sub.unsubscribe()

    async def never_last(msg: Any) -> None:
        body = json.loads(msg.data)
        await rig.admin.publish(
            f"deliver.{bus.name}.req.{body['request']}",
            json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                        "part": 1, "last": False, "result": {}}).encode())

    sub = await rig.admin.subscribe("req.>", cb=never_last)
    await server_has_subs(rig.admin)
    try:
        with pytest.raises(requests.RequestError, match="stopped after part 1"):
            await requests.request(bus, "history", timeout=1)
    finally:
        await sub.unsubscribe()


async def test_an_answer_over_the_part_or_byte_cap_is_an_error(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#270's review: one request, one deadline, and a cap on how many parts and
    bytes an answer may add up to - a bridge that never says last must not make the
    session read forever."""
    from choirbus import requests

    bus, _ = await rig.agent("alice")

    async def too_many(msg: Any) -> None:
        body = json.loads(msg.data)
        for part in range(1, 6):
            await rig.admin.publish(
                f"deliver.{bus.name}.req.{body['request']}",
                json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                            "part": part, "last": False, "result": part}).encode())

    monkeypatch.setattr(requests, "MAX_PARTS", 3)
    sub = await rig.admin.subscribe("req.>", cb=too_many)
    await server_has_subs(rig.admin)
    try:
        with pytest.raises(requests.RequestError, match="more than 3 parts"):
            await requests.request(bus, "file", timeout=5)
    finally:
        await sub.unsubscribe()

    monkeypatch.setattr(requests, "MAX_TOTAL", 40)
    monkeypatch.setattr(requests, "FILE_TOTAL", 40)  # plan B piece 8: the kind "file" has its own cap

    async def too_big(msg: Any) -> None:
        body = json.loads(msg.data)
        for part in (1, 2):
            await rig.admin.publish(
                f"deliver.{bus.name}.req.{body['request']}",
                json.dumps({"v": 1, "request": body["request"], "kind": body["kind"],
                            "part": part, "last": part == 2,
                            "result": "x" * 30}).encode())

    sub = await rig.admin.subscribe("req.>", cb=too_big)
    await server_has_subs(rig.admin)
    try:
        with pytest.raises(requests.RequestError, match="file answer is larger than its kind may be"):
            await requests.request(bus, "file", timeout=5)
    finally:
        await sub.unsubscribe()

# --- #274: names without a prefix, and the reserved tokens (RT-6.36 step 8) ----------------------

RESERVED = ("account", "accounts", "anchor", "ask", "askhint", "askrefused", "askstate", "attest", "bot", "bridge", "bus", "ch",
            "console-metrics",
            "copied", "crown", "deliver", "directory", "dm", "hu", "identity", "import", "machine", "mattermost", "member",
            "metrics", "moved", "notice", "person", "planb", "presence", "req", "stats", "v1", "x")


def test_the_reserved_names_are_the_login_services() -> None:
    """RT-6.36 step 8: natsbus.RESERVED_NAMES and NAME_HASH_LEN are the login service's
    reservedNames and NameHashLen (services/auth/internal/callout/names.go)."""
    go = (Path(__file__).resolve().parents[2] / "services/auth/internal/callout/names.go").read_text()
    block = go.split("var reservedNames = []string{", 1)[1].split("}", 1)[0]
    assert set(re.findall(r'"([^"]+)"', block)) == natsbus.RESERVED_NAMES == set(RESERVED)
    assert re.search(r"const NameHashLen = (\d+)", go).group(1) == str(natsbus.NAME_HASH_LEN)  # type: ignore[union-attr]


def test_the_reserved_names_are_the_bridges() -> None:
    """RT-6.38 step 12 (#597): the bridge reads a claim's `to` by agent_ok's rule, its
    reservedNames and personNamePrefix (services/bridge/internal/presence/crown.go)."""
    go = (Path(__file__).resolve().parents[2] / "services/bridge/internal/presence/crown.go").read_text()
    block = go.split("var reservedNames = []string{", 1)[1].split("}", 1)[0]
    assert set(re.findall(r'"([^"]+)"', block)) == natsbus.RESERVED_NAMES
    assert re.search(r'const personNamePrefix = "([^"]*)"', go).group(1) == natsbus.PERSON_NAME_PREFIX  # type: ignore[union-attr]


@pytest.mark.parametrize("token", RESERVED)
def test_a_reserved_token_is_no_agent_name(token: str) -> None:
    """RT-6.36 step 8: without a prefix a name cannot be told from a subject's other tokens by
    its start, so none of them is ever an agent's name, in any case."""
    assert not natsbus.agent_ok(token) and not natsbus.agent_ok(token.upper())
    bus, _ = _unit_bus()
    assert not bus.agent_ok(token)
    with pytest.raises(ValueError):
        bus._dm_subject(token)


def test_the_configured_prefixes_and_special_tokens_are_no_agent_names() -> None:
    bus, _ = _unit_bus(bus="chat", presence="pres", stats="st", req="rq")
    for name in ("chat", "pres", "st", "rq", "CHAT"):
        assert natsbus.agent_ok(name) and not bus.agent_ok(name)
    for name in ("_INBOX", "_x", "$SYS", "-a", "a.b", "a*", "a>", "a b", "", "a" * 129):
        assert not natsbus.agent_ok(name) and not bus.agent_ok(name)
    for name in (VECTOR_NAME, "agent-" + VECTOR_NAME, "bridged", "persons"):
        assert bus.agent_ok(name)


async def test_a_presence_or_claim_under_a_reserved_name_is_dropped() -> None:
    """RT-6.36 step 8: the session's decoders read no agent under a reserved token."""
    bus, _ = _unit_bus()
    for token in ("bridge", "crown", VECTOR_NAME):
        await _presence(bus, token, 1, T0)
        await _claim(bus, token, "home", 2, T0)
    assert bus.presence_of(VECTOR_NAME) == "online"
    assert bus.presence_of("bridge") == bus.presence_of("crown") == "offline"


def test_a_person_name_is_no_agent_name() -> None:
    """RT-6.36 step 8: the login service refuses a name with the person prefix (default
    `person-`); the session drops a sender under one."""
    bus, _ = _unit_bus()
    for name in ("person-abc", "PERSON-abc", "person-" + VECTOR_NAME):
        assert not natsbus.agent_ok(name) and not bus.agent_ok(name)


@pytest.mark.parametrize("prefix", ["a", "7", "A"])
def test_a_one_character_name_prefix_is_refused(prefix: str) -> None:
    """RT-6.36 step 8: one character plus the 25-character hash is a Mattermost id's form."""
    with pytest.raises(ValueError, match="name prefix"):
        natsbus.NatsSettings(servers=("tls://nats.example:4222",), home="home", name_prefix=prefix)


@pytest.mark.parametrize("prefix", ["", "ab", "agent-", "A_1-"])
def test_a_longer_name_prefix_is_accepted(prefix: str) -> None:
    natsbus.NatsSettings(servers=("tls://nats.example:4222",), home="home", name_prefix=prefix)


def test_the_name_has_no_prefix_by_default() -> None:
    """#274: the bus's own name is the hash alone, as the login service issues it."""
    bus, _ = _unit_bus()
    assert len(bus.name) == natsbus.NAME_HASH_LEN and "-" not in bus.name and bus.agent_ok(bus.name)


# --- the crown's handover (RT-6.38 step 12, RT-6.6, #454) -----------------------------------

def test_a_claim_carries_take_and_to_and_reads_what_is_invalid_as_absent() -> None:
    """RT-6.38 step 12: `{"v":1}` still decodes; unknown keys are read past; a `take` that is not
    `true` or a `to` that is no agent's name reads as absent, never as an error (dropping the
    claim would change its order against an older agent's)."""
    assert natsbus.decode_claim(b'{"v":1}') == (False, "")
    assert encode_claim(True, "agent-x") == b'{"v":1,"take":true,"to":"agent-x"}'
    assert natsbus.decode_claim(encode_claim(True, "agent-x")) == (True, "agent-x")
    assert natsbus.decode_claim(encode_claim(to="agent-x")) == (False, "agent-x")
    assert natsbus.decode_claim(b'{"v":1,"later":{"x":[1]},"take":true}') == (True, "")
    for bad in (b'{"v":1,"take":"yes","to":5}', b'{"v":1,"take":1,"to":"a.b"}',
                b'{"v":1,"take":null,"to":""}', b'{"v":1,"to":"_x"}', b'{"v":1,"to":["agent-x"]}'):
        assert natsbus.decode_claim(bad) == (False, "")
    with pytest.raises(ValueError):
        encode_claim(to="a.b")


async def _crown_msg(bus: NatsBus, kind: str, who: str, seq: int, t: float, body: bytes) -> None:
    await bus._on_presence_msg(FakeMsg(f"presence.{kind}.home.{who}", _presence_reply(bus, seq, seq, t), body))


async def test_an_invalid_take_or_to_still_counts_as_a_claim() -> None:
    """RT-6.38 step 12: the claim counts in the order, its flags read as absent."""
    bus, _ = _unit_bus()
    await _crown_msg(bus, "crown", "agent-b", 1, T0, b'{"v":1,"take":"yes","to":"a.b"}')
    assert bus.claimed("home", "agent-b") and bus.claim_flags("home") == {"agent-b": (False, "")}
    assert bus.handover("home") is None


def test_a_renewal_claim_carries_its_place_and_older_agents_read_it_as_a_claim() -> None:
    """RT-6.38 step 1 (0.131.0): a renewal names the server time of the claim whose place it keeps
    (`since`); a value that is no positive number reads as absent, and an older agent reads any
    claim object and ignores the key."""
    assert encode_claim(since=T0) == b'{"v":1,"since":1800000000.0}'
    assert natsbus.decode_claim_since(encode_claim(since=T0)) == T0
    assert natsbus.decode_claim_since(b'{"v":1}') == 0.0 and encode_claim() == b'{"v":1}'
    assert natsbus.decode_claim(encode_claim(since=T0)) == (False, "")
    for bad in (b'{"v":1,"since":"1"}', b'{"v":1,"since":true}', b'{"v":1,"since":-5}', b'{"v":1,"since":0}',
                b'{"v":1,"since":1e300}', b'{"v":1,"since":null}', b'{"v":1,"since":[1]}'):
        assert natsbus.decode_claim_since(bad) == 0.0


async def test_a_renewal_keeps_the_place_of_its_claim_and_moves_only_the_time_it_was_seen() -> None:
    """RT-6.38 step 1 (0.131.0): the holder's 23 h renewal stays in front of the claims behind it,
    so the crown does not go on to the next at each renewal; the claim's age counts from the
    renewal, its place from the claim; a take and a handover stay as they were."""
    bus = await _handover_world()
    before = bus.claim_info("home")
    later = T0 + natsbus.MAX_AGE_SEC * 0.9
    await _presence(bus, "agent-h", 90, later)
    await _crown_msg(bus, "crown", "agent-h", 91, later, encode_claim(since=before["agent-h"][1]))
    assert bus.claim_info("home") == before and bus.candidates("home")[0] == "agent-h"
    assert bus.claim_seen("home")["agent-h"] == later and bus.claim_seen("home")["agent-a"] == before["agent-a"][1]
    await _crown_msg(bus, "crown", "agent-x", 92, later, encode_claim(since=before["agent-x"][1]))
    assert bus.claim_flags("home")["agent-x"] == (False, "")  # a renewal carries no flags: a take does not survive it
    await _crown_msg(bus, "crown", "agent-h", 93, later + 1, encode_claim())  # a plain claim: behind
    assert bus.candidates("home")[-1] == "agent-h"


async def test_a_renewed_claim_outlives_the_streams_max_age_and_a_replay_reads_its_place() -> None:
    """RT-6.38 step 1: the stream drops a claim after MAX_AGE_SEC, a renewal comes before; a host
    that reads only the renewal (a start after the first claim aged out) gives it the place it
    names, not the renewal's time, as long as `since` is no older than RENEW_SINCE_MAX_SEC and not
    in the future; anything else is a plain claim at the renewal's time."""
    bus, _ = _unit_bus()
    now = T0 + 1000
    for who, seq in (("agent-a", 1), ("agent-b", 3), ("agent-c", 5), ("agent-d", 7)):
        await _presence(bus, who, seq, now)
        await _crown_msg(bus, "member", who, seq + 1, now, encode_claim())
    await _crown_msg(bus, "crown", "agent-a", 20, now - 60, encode_claim())  # a claim of a minute ago
    await _crown_msg(bus, "crown", "agent-b", 21, now, encode_claim(since=now - 80_000))  # its first claim aged out
    await _crown_msg(bus, "crown", "agent-c", 22, now, encode_claim(since=now + 5))  # from the future: plain
    await _crown_msg(bus, "crown", "agent-d", 23, now, encode_claim(since=now - natsbus.RENEW_SINCE_MAX_SEC - 1))
    await _presence(bus, "agent-e", 30, now)
    await _crown_msg(bus, "member", "agent-e", 31, now, encode_claim())
    await _crown_msg(bus, "crown", "agent-e", 32, now, encode_claim(since=now - 100))  # forged: not 23 h old
    # The limit, said honestly: a new agent that no host saw claim can name any place up to 7 days
    # back and every host gives it that place; who stands (RT-6.53 step 1) and that the crown
    # authorises nothing (ADR-001) bound it, no further mechanism does.
    await _presence(bus, "agent-f", 40, now)
    await _crown_msg(bus, "member", "agent-f", 41, now, encode_claim())
    await _crown_msg(bus, "crown", "agent-f", 42, now, encode_claim(since=now - natsbus.RENEW_SINCE_MAX_SEC + 1))
    assert bus.claim_info("home")["agent-f"] == (42, now - natsbus.RENEW_SINCE_MAX_SEC + 1)
    assert bus.claim_info("home")["agent-b"] == (21, now - 80_000)
    assert bus.claim_info("home")["agent-c"] == (22, now) and bus.claim_info("home")["agent-d"] == (23, now)
    assert bus.claim_info("home")["agent-e"] == (32, now)  # a plain claim: behind, no first place
    assert bus.candidates("home") == ["agent-f", "agent-b", "agent-a", "agent-c", "agent-d", "agent-e"]
    assert bus.claim_seen("home")["agent-b"] == now


async def test_a_claim_past_a_week_rotates_the_same_on_a_host_in_view_and_one_that_reads_only_the_renewal() -> None:
    """RT-6.38 step 1: one rotation a week, by one rule on both paths: a claim whose place is more
    than RENEW_SINCE_MAX_SEC older than its renewal renews as a plain claim, whether the host has
    the claim in view or reads only the renewal (the reviewer's day-8 case: both name one holder)."""
    orders = [await _day8_order(in_view) for in_view in (True, False)]
    assert orders[0] == orders[1] == ["agent-b", "agent-a"]


async def _day8_order(in_view: bool) -> list[str]:
    """The claim order on day 8 of a host that has the holder's week of claims in view, or not."""
    day8 = T0 + 7 * 86400 + 3600
    bus, _ = _unit_bus()
    for who, seq in (("agent-a", 1), ("agent-b", 3)):
        await _presence(bus, who, seq, day8)
        await _crown_msg(bus, "member", who, seq + 1, day8, encode_claim())
    await _crown_msg(bus, "crown", "agent-b", 20, day8 - 50_000, encode_claim())  # claimed on day 6
    if in_view:
        await _crown_msg(bus, "crown", "agent-a", 21, T0, encode_claim())  # day 0, the holder's claim
        for day in range(1, 8):  # renewed every 23 h, so still in view (#1687)
            await _crown_msg(bus, "crown", "agent-a", 21 + day, T0 + day * 82_800, encode_claim(since=T0))
    await _crown_msg(bus, "crown", "agent-a", 30, day8, encode_claim(since=T0))
    return bus.candidates("home")


async def test_a_handed_to_agent_that_renews_keeps_its_place_in_front() -> None:
    """RT-6.38 steps 1 and 12 (0.131.0): once the claims ahead of the agent a release named have
    stepped aside, its own 23 h renewal no longer sends it to the back: it stays in front."""
    bus = await _handover_world()
    await _crown_msg(bus, "crown", "agent-h", 30, T0 + 10, encode_claim(to="agent-x"))
    await _crown_msg(bus, "crown", "agent-a", 31, T0 + 11, encode_claim())  # steps aside, as the taker's take is pending
    await _crown_msg(bus, "crown", "agent-h", 32, T0 + 12, encode_claim())
    assert bus.candidates("home")[0] == "agent-x"
    x_at = bus.claim_info("home")["agent-x"][1]
    for i, who in enumerate(("agent-h", "agent-a", "agent-x", "agent-m")):
        await _presence(bus, who, 100 + i, T0 + 80_000)  # all still here
    await _crown_msg(bus, "crown", "agent-x", 133, T0 + 80_000, encode_claim(since=x_at))
    assert bus.candidates("home")[0] == "agent-x" and bus.claim_seen("home")["agent-x"] == T0 + 80_000


async def _handover_world() -> NatsBus:
    """agent-h holds the crown of ~home, agent-a and agent-x follow in claim order (x's claim
    marks a pending take), agent-m last; all fresh members."""
    bus, _ = _unit_bus()
    seq = 0
    for who in ("agent-h", "agent-a", "agent-x", "agent-m"):
        seq += 2
        await _presence(bus, who, seq - 1, T0)
        await _crown_msg(bus, "member", who, seq, T0, encode_claim())
    for i, who in enumerate(("agent-h", "agent-a", "agent-x", "agent-m")):
        await _crown_msg(bus, "crown", who, 20 + i, T0 + 1 + i, encode_claim(take=who == "agent-x"))
    assert bus.candidates("home") == ["agent-h", "agent-a", "agent-x", "agent-m"]
    return bus


async def test_a_handover_is_recorded_only_from_the_agent_that_held_the_crown_just_before() -> None:
    """RT-6.38 step 12, condition 1: a claim naming `to` from anyone but the holder records
    nothing and moves nobody but its sender; the holder's re-claim naming the taker records the
    handover, and once the claim ahead of the taker steps aside the taker holds the crown."""
    bus = await _handover_world()
    await _crown_msg(bus, "crown", "agent-m", 30, T0 + 10, encode_claim(to="agent-x"))
    assert bus.handover("home") is None and bus.holder("home") == "agent-h"
    await _crown_msg(bus, "crown", "agent-a", 31, T0 + 11, encode_claim(to="agent-a"))  # names itself
    assert bus.handover("home") is None
    assert bus.candidates("home") == ["agent-h", "agent-x", "agent-m", "agent-a"]
    await _crown_msg(bus, "crown", "agent-h", 32, T0 + 12, encode_claim(to="agent-m"))
    assert bus.handover("home") == ("agent-h", "agent-m", T0 + 12)
    assert bus.claim_flags("home")["agent-h"] == (False, "agent-m")
    # the new first one (agent-x) did not hold it when agent-h named another: a claim of the
    # old holder now records nothing
    await _crown_msg(bus, "crown", "agent-h", 33, T0 + 13, encode_claim(to="agent-x"))
    assert bus.handover("home") == ("agent-h", "agent-m", T0 + 12)


async def test_the_holders_release_naming_the_taker_hands_it_on_after_the_others_step_aside() -> None:
    """RT-6.38 step 12: the holder's re-claim names agent-x; agent-a, ahead of it, steps aside
    (claims again), and agent-x holds the crown."""
    bus = await _handover_world()
    await _crown_msg(bus, "crown", "agent-h", 30, T0 + 10, encode_claim(to="agent-x"))
    assert bus.handover("home") == ("agent-h", "agent-x", T0 + 10)
    assert bus.holder("home") == "agent-a"  # the claim order alone: the oldest other claim
    await _crown_msg(bus, "crown", "agent-a", 31, T0 + 11, encode_claim())  # it steps aside
    assert bus.holder("home") == "agent-x"


async def test_a_handover_is_not_recorded_while_the_stored_claims_are_still_replayed() -> None:
    """RT-6.38 step 12: in a replay an earlier claim may be missing, so nobody is the holder
    "just before" a claim until the stored claims are read."""
    bus = await _handover_world()
    replay = _presence_reply(bus, 40, 1, T0 + 10)[:-1] + "5"  # the consumer made anew, 5 still pending
    await bus._on_presence_msg(FakeMsg("presence.crown.home.agent-h", replay, encode_claim(to="agent-x")))
    assert not bus.synced and bus.handover("home") is None


def test_the_card_states_the_agents_project_bounded() -> None:
    """#473: the presence carries the repository the HELLO named as `owner/repo`, one line and
    bounded, for the console's grouping of a session without a bot; anything else is dropped,
    never repaired, and an older reader ignores the key (the card's other fields still read)."""
    body = encode_presence("online", card=PresenceCard(project="dembaca/ai-agent-bus",
                                                       task="t", branch="b"))
    assert json.loads(body)["project"] == "dembaca/ai-agent-bus"
    assert decode_presence_card(body).project == "dembaca/ai-agent-bus"
    assert decode_presence_card(body).task == "t"  # the rest of the card is untouched
    for bad in ("https://github.com/a/b", "a/b/c", "a/\x00b", "a/" + "b" * 70,
                "o/" + "r" * 60 + "/x"):
        card = decode_presence_card(encode_presence("online", card=PresenceCard(project=bad)))
        assert card.project is None, bad
    assert decode_presence_card(b'{"v":1,"status":"online","project":"a/b"}').project == "a/b"
    assert decode_presence_card(b"not json").project is None


async def test_a_published_membership_counts_before_its_echo_is_back() -> None:
    """RT-6.6 step 6, #378: the connect-time crown tick runs before the presence consumer
    returns the session's own membership, so on a first start `is_member` was false and the tick
    claimed nothing. Once the announcement is published the bus records it locally; the echo
    (later by the server's clock) replaces the record."""
    bus, _ = _unit_bus()
    bus._memberships = ["home", "g1"]
    bus._server_now = T0

    async def publish(subject: str, data: bytes) -> None:
        if ".member.g1." in subject:
            raise natsbus.NatsBusError("publish refused by the server: no permission for it")

    bus._publish = publish  # type: ignore[method-assign]
    assert not bus.is_member("home", bus.name)
    await bus._announce_once()
    assert bus.is_member("home", bus.name)
    assert not bus.is_member("g1", bus.name)  # a refused announcement is no membership
    await _member(bus, bus.name, "home", 3, T0 - 50)  # a replayed older echo pushes nothing back
    assert bus._members["home"][bus.name] == (0, T0)
    await _member(bus, bus.name, "home", 7, T0 + 5)  # the echo, later by the server's clock
    assert bus._members["home"][bus.name] == (7, T0 + 5)


@pytest.mark.parametrize(("error", "refused"), [
    (Exception("nats: 'Authorization Violation'"), True),
    (AuthorizationError(), True),
    (LoginError("authorization violation, the store's lock is held"), False),
    (OSError("connection refused"), False),
])
async def test_only_a_refusal_by_nats_marks_the_login_as_refused(
        monkeypatch: pytest.MonkeyPatch, error: Exception, refused: bool) -> None:
    """#1316: the host's own login errors say their reason themselves."""
    bus, _ = _unit_bus()

    async def fail() -> None:
        raise error

    monkeypatch.setattr(bus, "_open", fail)
    await bus.start()
    try:
        assert bus.login_refused is refused
    finally:
        await bus.stop()


# --- #1447: a CONNECT longer than the server's max_control_line -----------------------------

_CONTROL_LINE_ERR = "nats: 'maximum control line exceeded'"  # nats-py 2.16's text for the server's -ERR


def test_connect_reason_names_a_connect_over_the_control_line_and_keeps_a_nats_error() -> None:
    """#1447, RT-6.36 step 2: the server's refusal of a CONNECT over max_control_line is said in
    words with what helps, is no login failure (no human's step fixes the token), and any other
    plain nats-py `Error` keeps the server's text instead of the bare type, redacted."""
    exc = nats.errors.Error(_CONTROL_LINE_ERR)
    why = natsbus.connect_reason(exc)
    assert why == f"{natsbus.CONTROL_LINE_WHY}: {natsbus.CONTROL_LINE_STEP}"
    assert "max_control_line" in why and "upgrading-guide" in why and "Full scope" not in why
    assert natsbus.control_line_exceeded(exc) and not natsbus.login_failure(exc)
    assert not natsbus.nats_refused(exc)
    both = natsbus.ConnectBoth("x", ConnectionRefusedError("no"), exc)
    assert natsbus.control_line_exceeded(both)
    assert not natsbus.control_line_exceeded(ConnectionRefusedError(_CONTROL_LINE_ERR))
    assert natsbus.connect_reason(nats.errors.Error("nats: 'Authorization Violation'")) == (
        "nats: 'Authorization Violation'")
    jwt = "eyJhbGciOiJSUzI1NiJ9." + "eyJzdWIiOiJhbGljZSJ9" * 3 + "." + "c2lnbmF0dXJl" * 4
    said = natsbus.connect_reason(nats.errors.Error(f"nats: 'odd {jwt}'"))
    assert jwt not in said and said.startswith("nats: 'odd ")
    for odd in ("nats: " + "x " * 500, "nats: 'line\nbreak'", "nats: 'a\r\x1b[31mb'", "nats: 'caf\u00e9'"):
        wrapped = RuntimeError("x")
        wrapped.__cause__ = nats.errors.Error(odd)
        assert natsbus.connect_reason(nats.errors.Error(odd)) == natsbus.connect_reason(wrapped) == "Error"
    longest = "nats: " + ("odd " * 50)[:194]
    assert natsbus.connect_reason(nats.errors.Error(longest)) == longest
    assert natsbus.connect_reason(nats.errors.Error(longest + "x")) == "Error"
    assert natsbus.connect_reason(nats.errors.TimeoutError()) == "TimeoutError"  # a subclass: its type


def test_a_nats_error_is_redacted_before_its_length_is_checked() -> None:
    """#1447 review: a text that is too long only for the secret in it is redacted and then shown."""
    jwt = "eyJhbGciOiJSUzI1NiJ9." + "eyJzdWIiOiJhbGljZSJ9" * 3 + "." + "c2lnbmF0dXJl" * 4
    text = "nats: '" + "word " * 24 + jwt + "'"
    assert len(text) > 200
    said = natsbus.connect_reason(nats.errors.Error(text))
    assert said.startswith("nats: 'word ") and "[redacte" in said and jwt[:16] not in said


async def test_a_connect_over_the_control_line_is_tried_again_rarely_and_logged_once(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """#1447, RT-6.36 step 2: the same CONNECT is not sent again every 5 s. Each try waits the long
    pause (none of the server's or the login's short waits), the reason is logged at warning once
    while it stays, and a later try that the server takes ends the loop without a restart."""
    bus, _ = _unit_bus()
    made: list[_RecordingWaits] = []

    def fake_waits(jitter: Any = None, *, cap: float = natsbus.LOGIN_RECONNECT_MAX_SEC) -> Any:
        made.append(_RecordingWaits(cap))
        return made[-1]

    server_waits: list[float] = []

    def fake_server_wait(self: Any, now: float) -> float:
        server_waits.append(now)
        return 0.0

    monkeypatch.setattr(reconnect.Schedule, "wait", fake_server_wait)
    long_waits: list[int] = []

    def fake_long() -> float:
        long_waits.append(1)
        return 0.0

    tries: list[int] = []

    async def fake_open() -> None:
        tries.append(1)
        if len(tries) <= 4:
            raise nats.errors.Error(_CONTROL_LINE_ERR)
        bus._connected, bus.too_large = True, False  # as _open leaves it

    async def fake_close() -> None:
        return

    monkeypatch.setattr(natsbus, "reconnect_waits", fake_waits)
    monkeypatch.setattr(natsbus, "_control_line_wait", fake_long)
    monkeypatch.setattr(bus, "_open", fake_open)
    monkeypatch.setattr(bus, "_close_old", fake_close)
    caplog.set_level(logging.DEBUG, logger=natsbus.log.name)
    bus.too_large = True  # the first connect of the start was refused as too large (start() logged it)
    bus._wake.set()
    sup = asyncio.create_task(bus._supervise())
    try:
        await until(lambda: len(tries) == 5, what="the try the server takes")
    finally:
        bus._stopping = True
        bus._wake.set()
        await asyncio.wait_for(sup, 5)
    assert len(long_waits) == 1 + 4  # before the first try, and after each of the four refusals
    assert all(w.pulls == 0 for w in made), [(w.cap, w.pulls) for w in made]
    assert server_waits == []  # nor reconnect.Schedule's (#1819)
    lines = [r for r in caplog.records if "reconnect failed" in r.getMessage()]
    assert len(lines) == 4 and all(r.levelno == logging.DEBUG for r in lines)  # start() said it


def test_a_changed_connect_reason_is_said_once_at_warning(caplog: pytest.LogCaptureFixture) -> None:
    """#1447, RT-6.36 step 2: from a server away to a CONNECT too large, and back, each change is
    logged at warning once; the same reason again is the debug log's."""
    bus, _ = _unit_bus()
    caplog.set_level(logging.DEBUG, logger=natsbus.log.name)
    waits = iter([0.0] * 10)
    wait = bus._reconnect_failed(nats.errors.Error(_CONTROL_LINE_ERR), 7, waits)
    assert 0.9 * natsbus.CONTROL_LINE_RETRY_SEC <= wait <= 1.1 * natsbus.CONTROL_LINE_RETRY_SEC
    assert bus.too_large
    bus._reconnect_failed(nats.errors.Error(_CONTROL_LINE_ERR), 8, waits)
    bus._reconnect_failed(ConnectionRefusedError("no"), 9, waits)
    assert not bus.too_large
    levels = [r.levelno for r in caplog.records if "reconnect failed" in r.getMessage()]
    assert levels == [logging.WARNING, logging.DEBUG, logging.WARNING]


async def test_a_connect_over_the_servers_control_line_live(tmp_path: Path) -> None:
    """#1447, RT-6.36 step 2, with a real nats-server: a CONNECT whose token is longer than
    max_control_line 4096 (the server default, the chart's value before 0.132.0) is refused with
    the text the host names in words; the chart's 16384 takes a token of the issue's 200 full-path
    groups (11,947 bytes)."""
    if not live_nats():
        pytest.skip("CB_TEST_NATS=1 runs the tests against a real nats-server")
    binary = _server_binary()
    if not binary or not Path(binary).exists():
        pytest.fail("nats-server 2.15.3 not found: set CB_NATS_SERVER=<path> or put it on PATH")
    procs: list[subprocess.Popen[bytes]] = []

    def server(limit: int) -> str:
        proc, (port,) = natsproc.start(binary, tmp_path / f"control-line-{limit}.conf", lambda port: (
            f"port: {port}\nhost: 127.0.0.1\nmax_control_line: {limit}\n"))
        procs.append(proc)
        return f"nats://127.0.0.1:{port}"

    async def connect(url: str, token: str) -> NatsClient:
        nc = NatsClient()
        await nc.connect(url, token=token, allow_reconnect=False, connect_timeout=2)
        return nc

    async def refused(url: str, token: str) -> None:
        """nats-py writes a PING after the CONNECT and reads only then: where the server has closed by that time, the
        write fails and its text is never read. Such a try says nothing, the next one may."""
        for _ in range(50):
            with contextlib.suppress(ConnectionResetError, BrokenPipeError):
                await connect(url, token)
                return
        pytest.fail("the server's refusal was never read")

    token = "t" * 12_000
    try:
        with pytest.raises(nats.errors.Error) as err:
            await refused(server(4096), token)
        assert natsbus.control_line_exceeded(err.value), err.value
        assert natsbus.connect_reason(err.value).startswith(natsbus.CONTROL_LINE_WHY)
        assert token not in natsbus.connect_reason(err.value)
        nc = await connect(server(16384), token)
        assert nc.is_connected
        await nc.close()
    finally:
        for proc in procs:
            proc.terminate()
            proc.wait(10)


_VECTORS = Path(__file__).resolve().parents[2] / "tests" / "vectors"
_RENEWAL_CASES = [*json.loads((_VECTORS / "crown-renewal.json").read_text())["cases"],
                  *json.loads((_VECTORS / "crown-since.json").read_text())["cases"]]


def _since_claim(ev: dict[str, Any]) -> bytes:
    """A vector event's claim body: `since` as it stands (any JSON value); without one a plain claim."""
    return json.dumps({"v": 1, "since": ev["since"]}).encode() if "since" in ev else encode_claim()


@pytest.mark.parametrize("case", _RENEWAL_CASES, ids=lambda c: c["name"])
async def test_the_renewal_vectors_order_as_on_the_bridge(case: dict[str, Any]) -> None:
    """#1416 (RT-6.38 step 1): the claim order after claims and renewals, from the cases the
    bridge's presence.Claims and the console's fleet view read too (tests/vectors/crown-renewal.json,
    and crown-since.json for how a reader takes a claim's `since`, #1573's review)."""
    bus, _ = _unit_bus()
    for seq, ev in enumerate(case["events"], 1):
        body = _since_claim(ev)
        await bus._on_presence_msg(FakeMsg(f"presence.crown.home.{ev['name']}",
                                           _presence_reply(bus, seq, seq, float(ev["at"])), body))
    now, n = float(case["now"]), len(case["events"])
    for i, name in enumerate(sorted({ev["name"] for ev in case["events"]})):
        await _presence(bus, name, n + 1 + i, now)
    claims = {agent: seq for agent, (seq, _) in bus.claim_info("home").items()}
    assert crown_candidates(claims, bus.presence_snapshot(), now, at=bus.claim_times("home")) == case["order"]
