"""Plan B piece 10 (#244, ADR-014 phase 5, RT-6.13 step 7): permission prompts by DM to the
responsible human over the bridge.

Plan B is the only plan (ADR-032): piece 10 is on, and the session sends the prompt to the bridge as a request
(`<req>.permission.<agent>`, op `prompt`), makes no Mattermost call for it, and takes the
verdict only from what the bridge carries on `<bus>.hu.dm.<agent>.<anchor>`: from the very
person the prompt went to, one of the session's attested trusted anchors who approves, within
the prompt's 24 h. Without a bridge whose fresh signal names piece 10 the prompt stays in the
terminal. Against a real nats-server
(CB_TEST_NATS=1) the request goes out and a person's answer comes back on the DM consumer.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import threading
import time
from typing import Any

import pytest
from fakes import WORK
from test_nats_port import ME
from test_natsbus import FakeLogin, FakeMsg, Rig, _api, _consumer_specs, _presence_reply, _reply, _unit_bus, until
from test_planb_piece1 import _record
from test_planb_piece6 import _att
from test_planb_piece7 import Carrier, _world

from choirbus import (
    channel,
    compose,
    lease,
    natsbus,
    ownerkeys,
    permission,
    requests,
    server,
    session_file,
    stats,
    trust,
)
from choirbus.nats_port import NatsPort, NatsPortError
from choirbus.natsbus import Attestation, NatsSettings, PersonMessage, encode_presence

REQUEST = {"request_id": "abcde", "tool_name": "Bash",
           "description": "Comment on PROJ-1", "input_preview": '{"command": "jira comment PROJ-1"}'}
PROMPT = "p" * 26  # the prompt post the bridge made
ASKED = 4_000_000_000.0  # the bus's server time when a prompt is added (`fake.server_now`)
FRESH, OLD = ASKED + 5, ASKED - 5  # a person's event after it and before it, by the server's time
ANSWER = "r" * 26  # the person's answer post


class _Conn:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        self.sent.append((method, params))


_REAL_NOTE = permission.note  # the fixture below stubs `permission.note`; the log tests put it back


class World:
    def __init__(self, port: NatsPort, inner: Any, fake: Carrier, conn: _Conn) -> None:
        self.port, self.inner, self.fake, self.conn = port, inner, fake, conn
        self.requests: list[dict[str, Any]] = []
        self.notes: list[tuple[str, str, str]] = []
        self.refuse = ""

    def ops(self, op: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["op"] == op]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    port, inner, fake = _world(monkeypatch)
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    monkeypatch.setattr(server, "_relay", permission.Relay())
    pusher = channel.Pusher()
    conn = _Conn()
    pusher.connection = conn  # type: ignore[assignment]
    monkeypatch.setattr(server, "_pusher", pusher)
    fake.server_now = ASKED
    w = World(port, inner, fake, conn)

    async def request(bus: Any, kind: str, payload: dict[str, Any] | None = None, **kw: Any) -> Any:
        assert kind == "permission" and bus is fake
        w.requests.append(dict(payload or {}))
        if w.refuse:
            raise requests.RequestError(w.refuse, refused=True)  # the bridge's own word
        return {"v": 1, "post": PROMPT} if payload and payload["op"] == "prompt" else {"v": 1, "posted": True}

    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(permission, "note", lambda step, rid, tool="", reason="": w.notes.append((step, rid, reason)))
    server.wire_nats(port)
    return w


def _verdicts(w: World) -> list[dict[str, Any]]:
    return [p for m, p in w.conn.sent if m == permission.VERDICT]


async def _answer(anchor: str, message: PersonMessage, at: float = FRESH) -> None:
    """A person's direct message at the relay, newer than any prompt of these tests unless `at` says so."""
    await server._permission_answer(anchor, message, at)


async def _prompted(w: World) -> None:
    await server._permission_request(REQUEST)
    assert server._relay.get("abcde") is not None


# --- the switch and the prompt ------------------------------------------------------------------

def test_the_bridge_takes_permission_requests() -> None:
    assert "permission" in requests.KINDS


async def test_on_the_prompt_goes_to_the_bridge_and_mattermost_is_not_called(world: World) -> None:
    """RT-6.13 step 7: one request, op prompt, to the responsible human's anchor and attested
    name, the prompt text as on Mattermost; the open prompt remembers whom it went to."""
    await _prompted(world)
    (req,) = world.ops("prompt")
    assert req == {"op": "prompt", "channel": "home", "id": "abcde", "to": "dembaca", "name": "dembaca",
                   "text": permission.prompt(REQUEST)}
    pending = server._relay.get("abcde")
    assert pending is not None and pending.post_id == PROMPT and pending.to == "dembaca"
    assert world.inner.mm_calls == []
    assert ("dm posted", "abcde", "over the bridge") in world.notes


async def test_a_path_on_a_dead_mount_delays_the_prompt_by_the_deadline_alone(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 2: the look at the path hangs; the DM goes out, every value but the path as its size."""
    release = threading.Event()
    monkeypatch.setattr(permission, "_checks", threading.BoundedSemaphore(1))
    monkeypatch.setattr(permission, "_resolved", lambda path: str(release.wait(30)))
    monkeypatch.setattr(permission, "CHECK_SEC", 0.1)
    try:
        await asyncio.wait_for(server._permission_request(REQUEST | {
            "tool_name": "mcp__fs__write", "input_preview": '{"path": "/mnt/dead/a", "mode": "add"}'}), 5)
    finally:
        release.set()
    (req,) = world.ops("prompt")
    assert '{"path": "/mnt/dead/a", "mode": "‹3 chars›"}' in req["text"]


async def test_on_without_the_bridges_signal_for_piece_10_the_prompt_stays_in_the_terminal(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: no fresh signal naming piece 10, nothing goes out, never Mattermost; bus_info
    says so (lease.nats_notes)."""
    world.fake.pieces = frozenset({7})
    await server._permission_request(REQUEST)
    assert world.requests == [] and world.inner.mm_calls == [] and server._relay.get("abcde") is None
    assert ("not relayed", "abcde", "no bridge for piece 10") in world.notes
    assert world.port.permission_unrelayed() is True
    monkeypatch.setattr(lease, "_nats_source", world.port)
    monkeypatch.setattr(lease, "_nats_home", "home")
    monkeypatch.setattr(lease, "nats_state", lambda: lease.NatsState("ok", None, ""))
    assert any("plan B piece 10" in n and "terminal" in n for n in lease.nats_notes())


async def test_on_a_responsible_human_who_is_not_attested_keeps_the_terminal(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CB_RESPONSIBLE_HUMAN", "someone-else")
    await server._permission_request(REQUEST)
    assert world.requests == [] and world.inner.mm_calls == []
    assert ("not relayed", "abcde", "responsible human not attested") in world.notes


async def test_on_without_a_fresh_own_attestation_nothing_goes_out(world: World) -> None:
    world.fake.attestations.clear()
    await server._permission_request(REQUEST)
    assert world.requests == [] and ("not relayed", "abcde", "responsible human not attested") in world.notes


async def test_on_the_named_responsible_human_is_asked(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.fake.attestations[ME] = Attestation(
        owner_anchor="dembaca", owner_name="dembaca", trusted=(("dembaca", "dembaca"), ("kim.x", "kim")),
        cut=False, exp=1e12)
    monkeypatch.setenv("CB_RESPONSIBLE_HUMAN", "@Kim")
    await server._permission_request(REQUEST)
    assert [(r["to"], r["name"]) for r in world.ops("prompt")] == [("kim.x", "kim")]


async def test_on_a_refused_prompt_is_logged_and_the_terminal_stays(world: World) -> None:
    world.refuse = "no single Mattermost account is bound to that person"
    await server._permission_request(REQUEST)
    assert server._relay.get("abcde") is None and world.inner.mm_calls == []
    assert ("posting failed", "abcde", "RequestError") in world.notes


# --- on a host that pins keys (ADR-022 point 2: a refusal needs no signature, #1382) ----------------

def _pin(monkeypatch: pytest.MonkeyPatch, anchor: str = "dembaca", problem: str = "") -> None:
    """Pins the host as the owner's key list does (RT-6.55): the anchor alone, no name."""
    pins = () if problem else (trust.Pin(anchor, "", (), 4_000_000_000, 1),)
    state = trust.State(True, pins, problem=problem)
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: state)


NO = PersonMessage("post", ANSWER, "dembaca", text="no abcde")
YES = PersonMessage("post", ANSWER, "dembaca", text="yes abcde")
DOWN = PersonMessage("reaction", PROMPT, "dembaca", emoji="-1")
UP = PersonMessage("reaction", PROMPT, "dembaca", emoji="+1")
UNSIGNED = "an unsigned verdict approves nothing on a host that pins keys (RT-6.52)"


@pytest.mark.parametrize("answer", [NO, DOWN])
async def test_on_a_pinned_host_a_refusal_needs_no_signature(
        world: World, monkeypatch: pytest.MonkeyPatch, answer: PersonMessage) -> None:
    """RT-6.13 step 10: `no <id>` and 👎 from the person the prompt went to deny and close it."""
    _pin(monkeypatch)
    await _prompted(world)
    await _answer("dembaca", answer)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "deny"}]
    (note,) = world.ops("note")
    assert note["close"] is True and "denied by dembaca" in note["text"]
    assert server._relay.get("abcde") is None
    assert ("verdict sent", "abcde", "deny by dembaca") in world.notes


@pytest.mark.parametrize("answer", [YES, UP])
async def test_on_a_pinned_host_an_unsigned_yes_gets_a_line_and_the_prompt_stays_open(
        world: World, monkeypatch: pytest.MonkeyPatch, answer: PersonMessage) -> None:
    """RT-6.13 step 10: nothing goes to Claude Code, the line does not close the prompt (op `note`
    with close false), and a refusal after it still counts."""
    _pin(monkeypatch)
    await _prompted(world)
    await _answer("dembaca", answer)
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None
    (note,) = world.ops("note")
    assert note["id"] == "abcde" and note["close"] is False
    assert "does not count" in note["text"] and "`no abcde` as a new message" in note["text"]
    assert "applies unless the terminal answered first" in note["text"] and "open" not in note["text"]
    assert ("verdict refused", "abcde", UNSIGNED) in world.notes
    await _answer("dembaca", NO)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "deny"}]


async def test_on_a_pinned_host_a_line_that_fails_leaves_the_prompt_open_and_a_later_yes_tries_again(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin(monkeypatch)
    await _prompted(world)
    world.refuse = "mattermost is down"
    await _answer("dembaca", YES)
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None
    world.refuse = ""
    await _answer("dembaca", UP)
    assert len(world.ops("note")) == 2  # the failed one and the one that went out
    await _answer("dembaca", YES)
    assert len(world.ops("note")) == 2 and _verdicts(world) == []


async def test_on_a_pinned_host_the_line_comes_once_per_prompt_also_for_two_answers_at_once(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 10: the second yes comes while the bridge has not answered the first one's line."""
    _pin(monkeypatch)
    await _prompted(world)
    asked, answered = asyncio.Event(), asyncio.Event()
    lines: list[str] = []

    async def slow(rid: str, text: str, *, close: bool) -> None:
        lines.append(text)
        asked.set()
        await answered.wait()

    monkeypatch.setattr(world.port, "permission_note", slow)
    first = asyncio.create_task(_answer("dembaca", UP))
    await asyncio.wait_for(asked.wait(), 5)
    await asyncio.wait_for(_answer("dembaca", YES), 5)  # waits for no bridge
    answered.set()
    await first
    await _answer("dembaca", YES)
    assert lines == [permission.unsigned_yes("abcde")]
    assert world.notes.count(("verdict refused", "abcde", UNSIGNED)) == 3 and _verdicts(world) == []


@pytest.mark.parametrize("case", [
    ("kim.x", "no abcde", None, "not the responsible human"),
    (natsbus.UNBOUND, "no abcde", None, "not the responsible human"),
    ("dembaca", "no abcde", "q" * 26, "not under the prompt"),
    ("dembaca", "yes abcde", "q" * 26, "not under the prompt"),
])
async def test_on_a_pinned_host_a_refusal_keeps_the_checks_of_who_and_where(
        world: World, monkeypatch: pytest.MonkeyPatch, case: tuple[str, str, str | None, str]) -> None:
    anchor, text, root, reason = case
    _pin(monkeypatch)
    await _prompted(world)
    await _answer(anchor, PersonMessage("post", ANSWER, "x", text=text, mm_root=root))
    assert _verdicts(world) == [] and world.ops("note") == [] and server._relay.get("abcde") is not None
    assert ("verdict refused", "abcde", reason) in world.notes


async def test_on_a_pinned_host_a_refusal_keeps_the_open_id_and_the_24_h(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _pin(monkeypatch)
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="no fghij"))
    await _answer("dembaca", DOWN)  # no open prompt has this post
    await _prompted(world)
    real = time.time
    monkeypatch.setattr(permission.time, "time", lambda: real() + permission.MAX_AGE_SEC + 1)
    await _answer("dembaca", NO)
    assert _verdicts(world) == []
    assert [n["id"] for n in world.ops("note")] == ["fghij", "abcde"]
    assert all("No open permission prompt" in n["text"] for n in world.ops("note"))


@pytest.mark.parametrize("answer", [NO, YES])
@pytest.mark.parametrize("case", ["another pinned", "pins unreadable", "no attestation"])
async def test_on_a_pinned_host_a_verdict_needs_a_trusted_anchor(
        world: World, monkeypatch: pytest.MonkeyPatch, case: str, answer: PersonMessage) -> None:
    """The prompt went out while the person counted; at the answer the pins no longer name them, or
    nothing says who they are: no deny either, and no line."""
    await _prompted(world)
    _pin(monkeypatch, "kim.x" if case == "another pinned" else "dembaca",
         problem="not read yet" if case == "pins unreadable" else "")
    if case == "no attestation":
        world.fake.attestations.clear()
    await _answer("dembaca", answer)
    assert _verdicts(world) == [] and world.ops("note") == [] and server._relay.get("abcde") is not None
    assert ("verdict refused", "abcde", "not a trusted approver") in world.notes


async def test_pinning_is_judged_when_the_answer_comes(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 10: a prompt asked before the host pinned takes no unsigned yes after it."""
    await _prompted(world)
    assert "Reply `yes abcde` or `no abcde`" in world.ops("prompt")[0]["text"]
    _pin(monkeypatch)
    await _answer("dembaca", YES)
    assert _verdicts(world) == [] and [n["close"] for n in world.ops("note")] == [False]


async def test_on_a_pinned_host_the_prompt_goes_out_and_invites_no_yes(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 steps 2 and 10: a key list pins the owner's anchor without a name, so the DM's `name`
    is the owner's attested one, which the bridge compares; CB_RESPONSIBLE_HUMAN names them too."""
    _pin(monkeypatch)
    monkeypatch.setenv("CB_RESPONSIBLE_HUMAN", "@Dembaca")
    await _prompted(world)
    (req,) = world.ops("prompt")
    assert (req["to"], req["name"]) == ("dembaca", "dembaca")
    assert req["text"] == permission.prompt(REQUEST, pinned=True)


@pytest.mark.parametrize("answer", [YES, UP])
async def test_a_prompt_sent_while_the_host_pinned_takes_no_unsigned_yes_after_the_pin_is_gone(
        world: World, monkeypatch: pytest.MonkeyPatch, answer: PersonMessage) -> None:
    """RT-6.13 step 10 (#1397): the person's names count again, the prompt keeps what the host pinned
    when it went out; the line says so, and a no still denies it."""
    with monkeypatch.context() as pinned:
        _pin(pinned)
        await _prompted(world)
    assert not trust.pinned() and world.port.permission_approves("dembaca")
    await _answer("dembaca", answer)
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None
    (note,) = world.ops("note")
    assert note["close"] is False and "pinned keys when it sent this prompt" in note["text"]
    assert ("verdict refused", "abcde", UNSIGNED) in world.notes
    await _answer("dembaca", NO)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "deny"}]


async def test_a_pin_that_goes_while_the_prompt_is_on_its_way_still_counts_for_it(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1397: judged before the request to the bridge, not after its answer."""
    state = [trust.State(True, (trust.Pin("dembaca", "", (), 4_000_000_000, 1),))]
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: state[0])
    real = world.port.permission_prompt

    async def unpins(*a: Any, **kw: Any) -> str:
        post = await real(*a, **kw)
        state[0] = trust.UNPINNED
        return post

    monkeypatch.setattr(world.port, "permission_prompt", unpins)
    await _prompted(world)
    await _answer("dembaca", YES)
    assert _verdicts(world) == []


async def test_the_pin_is_read_after_the_look_at_the_file_system(
        world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1397, #1393: the credential check may take a second; a host that pins meanwhile invites no yes."""
    state = [trust.UNPINNED]
    monkeypatch.setattr(ownerkeys, "overlay", lambda base, now=None: state[0])

    async def pins(params: Any) -> bool:
        state[0] = trust.State(True, (trust.Pin("dembaca", "", (), 4_000_000_000, 1),))
        return False

    monkeypatch.setattr(permission, "credential_prompt", pins)
    await _prompted(world)
    assert world.ops("prompt")[0]["text"] == permission.prompt(REQUEST, pinned=True)


# --- the verdict --------------------------------------------------------------------------------

async def test_on_a_yes_from_the_responsible_human_is_the_verdict(world: World) -> None:
    """RT-6.13 step 7: the verdict goes to Claude Code, the line under the prompt to the bridge."""
    await _prompted(world)
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="Yes abcde"))
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "allow"}]
    (note,) = world.ops("note")
    assert note["id"] == "abcde" and note["close"] is True and "allowed by dembaca" in note["text"]
    assert server._relay.get("abcde") is None and world.inner.mm_calls == []


@pytest.mark.parametrize("emoji,behavior", [("+1", "allow"), ("white_check_mark", "allow"),
                                            ("-1", "deny"), ("x", "deny")])
async def test_on_a_reaction_on_the_prompt_is_the_verdict(world: World, emoji: str, behavior: str) -> None:
    await _prompted(world)
    await _answer("dembaca", PersonMessage("reaction", PROMPT, "dembaca", emoji=emoji))
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": behavior}]


async def test_on_another_emoji_or_an_unreaction_approves_nothing(world: World) -> None:
    await _prompted(world)
    await _answer("dembaca", PersonMessage("reaction", PROMPT, "dembaca", emoji="eyes"))
    await _answer("dembaca", PersonMessage("unreaction", PROMPT, "dembaca", emoji="+1"))
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="sure, go"))
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None


@pytest.mark.parametrize("anchor", ["kim.x", natsbus.UNBOUND, "mallory"])
async def test_on_anyone_but_the_responsible_human_approves_nothing(world: World, anchor: str) -> None:
    """RT-6.13 step 7: another trusted human, an unbound account and a stranger: no verdict."""
    world.fake.attestations[ME] = Attestation(
        owner_anchor="dembaca", owner_name="dembaca", trusted=(("dembaca", "dembaca"), ("kim.x", "kim")),
        cut=False, exp=1e12)
    world.fake.approvers.add("kim.x")
    await _prompted(world)
    await _answer(anchor, PersonMessage("post", ANSWER, "x", text="yes abcde"))
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None
    assert ("verdict refused", "abcde", "not the responsible human") in world.notes


async def test_on_a_responsible_human_who_no_longer_approves_approves_nothing(world: World) -> None:
    """RT-6.42 step 9's rule with piece 4: with the session's attestation gone, nobody approves
    (fail closed)."""
    await _prompted(world)
    world.fake.attestations.clear()
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes abcde"))
    assert _verdicts(world) == []
    assert world.notes.count(("verdict refused", "abcde", "not a trusted approver")) == 1


async def test_on_with_piece_4_the_attested_anchor_alone_approves(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.fake.approvers.clear()
    await _prompted(world)
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="no abcde"))
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "deny"}]


async def test_on_an_id_that_is_not_open_gets_the_line_and_no_verdict(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: never sent, answered, or more than 24 h old."""
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes fghij"))
    await _prompted(world)
    real = time.time
    monkeypatch.setattr(permission.time, "time", lambda: real() + permission.MAX_AGE_SEC + 1)
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes abcde"))
    assert _verdicts(world) == []
    assert [n["id"] for n in world.ops("note")] == ["fghij", "abcde"]
    assert all("No open permission prompt" in n["text"] for n in world.ops("note"))


async def test_on_a_yes_read_on_mattermost_never_answers_a_prompt_the_bridge_dmed(world: World) -> None:
    """RT-6.13 step 7: only the lane carries its verdict, from the person it went to."""
    await _prompted(world)
    item = {"kind": "dm", "from_trusted_human": True, "trusted_human": "dembaca",
            "post": {"id": ANSWER, "author": "dembaca", "message": "yes abcde"}}
    assert await server._push_intercept(item) is False
    assert await server._push_intercept({"kind": "reaction", "from_trusted_human": True, "ask": PROMPT,
                                         "answer": "yes", "post": {"id": PROMPT}}) is False
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None


async def test_on_the_turns_end_closes_the_prompt_through_the_bridge(world: World) -> None:
    """RT-6.13 step 5 with piece 10: the line goes to the bridge, Mattermost is not called."""
    await _prompted(world)
    await server.permissions_obsolete(world.port)
    (note,) = world.ops("note")
    assert note["close"] is True and "Answered in the terminal" in note["text"]
    assert server._relay.get("abcde") is None and world.inner.mm_calls == []


async def test_on_a_failed_line_does_not_undo_the_verdict(world: World) -> None:
    await _prompted(world)
    world.refuse = "no open prompt"
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes abcde"))
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "allow"}]


async def test_the_port_hands_the_lane_to_the_relay_while_the_switch_is_on(world: World) -> None:
    got: list[Any] = []

    async def keep(anchor: str, m: PersonMessage, at: float) -> None:
        got.append((anchor, m.text, at))
    world.port.on_permission = keep
    await world.port._on_person_dm(natsbus.PersonEvent(natsbus.DM_SINCE, "dembaca", 1, FRESH,
                                                       PersonMessage("post", ANSWER, "dembaca", text="yes abcde")))
    assert got == [("dembaca", "yes abcde", FRESH)]  # with the server's time of it (RT-6.13 step 7)


def test_the_compose_helper_finds_the_port(world: World) -> None:
    assert compose.nats_port_of(world.port) is world.port


# --- a verdict counts only for a prompt that was asked before it (RT-6.13 step 7) ------------------

REPLY_YES = PersonMessage("post", ANSWER, "dembaca", text="yes abcde", mm_root=PROMPT)
REPLY_NO = PersonMessage("post", ANSWER, "dembaca", text="no abcde", mm_root=PROMPT)
EVERY_FORM = [(YES, "allow"), (NO, "deny"), (REPLY_YES, "allow"), (REPLY_NO, "deny"), (UP, "allow"), (DOWN, "deny")]
FORMS = ["yes", "no", "yes in the thread", "no in the thread", "thumbs up", "thumbs down"]


async def _hears(w: World, message: PersonMessage, at: float = FRESH, anchor: str = "dembaca") -> None:
    """A person's direct message as the bus hands it to the port, with the server's time of it."""
    await w.port._on_person_dm(natsbus.PersonEvent(natsbus.DM_SINCE, anchor, 1, at, message))


@pytest.mark.parametrize(("answer", "behavior"), EVERY_FORM, ids=FORMS)
@pytest.mark.parametrize("at", [OLD, ASKED], ids=["before the prompt", "at its very time"])
async def test_an_answer_older_than_the_prompt_counts_for_nothing_and_the_prompt_stays_open(
        world: World, answer: PersonMessage, behavior: str, at: float) -> None:
    """RT-6.13 step 7: Claude Code's ids come again, so an id alone says not which prompt an answer was
    for. Neither a yes nor a no counts; one sent after the prompt still does."""
    await _prompted(world)
    await _hears(world, answer, at)
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None
    assert ("verdict refused", "abcde", "older than the prompt") in world.notes
    await _hears(world, answer, FRESH)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": behavior}]


async def test_a_yes_older_than_the_prompt_gets_one_line_and_a_no_none(world: World) -> None:
    """RT-6.13 step 7: the person is told once why their yes did not count; the line closes nothing."""
    await _prompted(world)
    await _hears(world, NO, OLD)
    assert world.ops("note") == []
    await _hears(world, YES, OLD)
    await _hears(world, UP, OLD)
    (note,) = world.ops("note")
    assert note["id"] == "abcde" and note["close"] is False
    assert note["text"] == permission.older_yes("abcde") and "before this prompt was asked" in note["text"]


@pytest.mark.parametrize(("answer", "behavior"), EVERY_FORM, ids=FORMS)
async def test_an_answer_newer_than_the_prompt_counts_in_every_form(
        world: World, answer: PersonMessage, behavior: str) -> None:
    await _prompted(world)
    await _hears(world, answer)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": behavior}]


@pytest.mark.parametrize("ahead", [6 * 3600.0, -6 * 3600.0], ids=["the host clock runs ahead", "runs behind"])
@pytest.mark.parametrize(("at", "told"), [(OLD, []), (FRESH, [{"request_id": "abcde", "behavior": "allow"}])],
                         ids=["an older yes", "a newer yes"])
async def test_the_hosts_clock_decides_nothing_about_an_answers_age(
        world: World, monkeypatch: pytest.MonkeyPatch, ahead: float, at: float, told: list[Any]) -> None:
    """RT-6.13 step 7: the prompt's time and the answer's are both the bus's server time."""
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + ahead)
    await _prompted(world)
    await _hears(world, YES, at)
    assert _verdicts(world) == told


async def test_without_a_server_time_for_the_prompt_a_yes_does_not_count_and_a_no_does(world: World) -> None:
    """RT-6.13 step 7: in doubt a yes does not count, and the person is told; a no denies."""
    world.fake.server_now = 0.0
    await _prompted(world)
    await _hears(world, YES)
    assert _verdicts(world) == [] and ("verdict refused", "abcde", "the prompt's time is not known") in world.notes
    (note,) = world.ops("note")
    assert note["close"] is False and note["text"] == permission.untimed_yes("abcde")
    await _hears(world, NO)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "deny"}]


@pytest.mark.parametrize("answer", [YES, NO, UP, DOWN], ids=["yes", "no", "thumbs up", "thumbs down"])
async def test_an_older_answer_to_the_hosts_own_open_prompt_closes_nothing_at_the_bridge(
        world: World, answer: PersonMessage) -> None:
    """RT-6.13 step 7: an answer that is older than the open prompt of its id is not that prompt's, so no
    line with a closing effect goes to the bridge for it: a yes gets the line that leaves it open, a no
    the relay log alone."""
    await _prompted(world)
    await _hears(world, answer, OLD)
    assert [n for n in world.ops("note") if n["close"] is not False] == []
    assert server._relay.get("abcde") is not None and _verdicts(world) == []


@pytest.mark.parametrize("answer", [YES, NO], ids=["yes", "no"])
async def test_an_answer_to_an_id_that_is_not_open_gets_the_line_whatever_its_age(
        world: World, answer: PersonMessage) -> None:
    """RT-6.13 step 7: also one from before this process: where the bridge still holds a prompt under
    the id, the person learns that their answer reached nobody, and the id is free again."""
    await _hears(world, answer, 1_000.0)
    await _hears(world, answer, FRESH)
    assert [(n["id"], n["close"]) for n in world.ops("note")] == [("abcde", True)] * 2
    assert all("No open permission prompt" in n["text"] for n in world.ops("note"))


@pytest.mark.parametrize("answer", [YES, REPLY_YES, UP], ids=["yes", "yes in the thread", "thumbs up"])
async def test_a_prompt_asked_while_the_servers_time_is_not_known_takes_no_yes_and_a_no(
        world: World, answer: PersonMessage) -> None:
    """RT-6.13 step 7: the bus has only stamps of messages delivered again (after a start or a new
    connection), or none for too long (after the machine slept): `server_now` is an old time then, and
    an answer stamped after it may still be older than the prompt. So a yes does not count, a no denies."""
    world.fake.server_now, world.fake.clock_known = OLD - 3600, False
    await _prompted(world)
    await _hears(world, answer, OLD)  # between the stamp the bus holds and the real now
    await _hears(world, answer, FRESH)
    assert _verdicts(world) == [] and server._relay.get("abcde") is not None
    assert world.notes.count(("verdict refused", "abcde", "the prompt's time is not known")) == 2
    (note,) = world.ops("note")
    assert note["close"] is False and note["text"] == permission.untimed_yes("abcde")
    await _hears(world, NO)
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "deny"}]


# --- the bus's clock for a prompt (RT-6.13 step 7) ---------------------------------------------------

NOW = 1_800_000_000.0  # the server's time in these tests


class _Clocks:
    """The host's two clocks, set by hand: `mono` stands still while the machine sleeps, `wall` does not."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mono, self.wall = 500.0, 1_000_000.0  # a wall clock that is plainly wrong
        monkeypatch.setattr(natsbus.time, "monotonic", lambda: self.mono)
        monkeypatch.setattr(natsbus.time, "time", lambda: self.wall)

    def pass_(self, sec: float) -> None:
        self.mono += sec
        self.wall += sec


async def _presence_at(bus: Any, seq: int, t: float, pending: int = 0, who: str = "agent-b") -> None:
    reply = _presence_reply(bus, seq, seq, t)[:-1] + str(pending)
    await bus._on_presence_msg(FakeMsg(f"presence.-.{who}", reply, encode_presence("online")))


async def _live(bus: Any, t: float = NOW) -> None:
    """The stored presences are read, then one comes that was published on this connection's watch."""
    await _presence_at(bus, 1, t - 86_400.0)
    await _presence_at(bus, 2, t)


async def test_unit_the_clock_is_not_known_while_the_bus_has_only_stamps_delivered_again(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: stored presences and a stored direct message move `server_now`, and say nothing
    of the present; the first presence after the stored ones were read does."""
    clocks, (bus, _) = _Clocks(monkeypatch), _unit_bus()
    assert bus.server_clock() == 0.0
    await _presence_at(bus, 1, NOW - 7200.0, pending=2)
    await _presence_at(bus, 2, NOW - 3600.0, pending=1)
    body = json.dumps({"v": 1, "kind": "post", "text": "yes abcde", "name": "x", "mm": ANSWER, "files": 0}).encode()
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.kim~x", _reply(bus, "@dm", 5, 1, NOW - 600.0), body)
    assert bus.server_now == NOW - 600.0 and bus.server_clock() == 0.0
    await _presence_at(bus, 3, NOW - 1800.0)  # the last stored one: nothing is pending behind it
    assert bus.server_clock() == 0.0
    await _presence_at(bus, 4, NOW)
    assert bus.server_clock() == NOW
    clocks.pass_(12.25)
    assert bus.server_clock() == NOW + 12.25  # carried on by the monotonic clock, not rounded


async def test_unit_the_clock_is_never_behind_a_stamp_the_bus_has_seen(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: whatever was delivered is not newer than a time taken after it."""
    _Clocks(monkeypatch)
    bus, _ = _unit_bus()
    await _live(bus)
    body = json.dumps({"v": 1, "kind": "post", "text": "yes abcde", "name": "x", "mm": ANSWER, "files": 0}).encode()
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.kim~x", _reply(bus, "@dm", 5, 1, NOW + 0.5), body)
    assert bus.server_clock() == NOW + 0.5


async def test_unit_a_new_connection_knows_the_clock_only_from_its_own_fresh_stamp(
        monkeypatch: pytest.MonkeyPatch) -> None:
    _Clocks(monkeypatch)

    async def no_login(calls: int) -> None:
        raise RuntimeError("no login in this test")

    bus = natsbus.NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(no_login),
                          "alice", lambda e: None)
    await _live(bus)
    assert bus.server_clock() == NOW
    with pytest.raises(RuntimeError):
        await bus._open()  # it gets no further than the login; what the old connection knew is gone
    assert bus.server_clock() == 0.0 and bus.server_now == NOW


async def test_unit_after_a_sleep_the_clock_is_not_known_or_runs_on_by_the_wall_clock(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: the monotonic clock stands still while the machine sleeps. More than 90 s by the
    wall clock without a stamp: not known. Less: the larger of the two clocks' spans carries it on."""
    clocks, (bus, _) = _Clocks(monkeypatch), _unit_bus()
    await _live(bus)
    clocks.wall += 60.0
    assert bus.server_clock() == NOW + 60.0
    clocks.wall += 30.5
    assert bus.server_clock() == 0.0
    await _presence_at(bus, 3, NOW + 91.0)  # the next stamp after the wake
    assert bus.server_clock() == NOW + 91.0


@pytest.mark.parametrize("jump", [6 * 3600.0, -6 * 3600.0, 60.0, -60.0, 0.0])
async def test_unit_a_wrong_host_clock_never_sets_the_servers_time_back(
        monkeypatch: pytest.MonkeyPatch, jump: float) -> None:
    """RT-6.13 step 7: the wall clock is wrong from the start here, and jumps on top. The time is then
    not known, or it is no earlier than the stamp carried on by the monotonic clock: an older answer
    never becomes a newer one by the host's clock."""
    clocks, (bus, _) = _Clocks(monkeypatch), _unit_bus()
    await _live(bus)
    clocks.pass_(5.0)
    clocks.wall += jump
    assert bus.server_clock() == 0.0 or bus.server_clock() >= NOW + 5.0
    assert (bus.server_clock() == 0.0) is (abs(jump) > 90 or jump < 0)


# --- the bus: the lane on the DM consumer ------------------------------------------------------

async def test_unit_a_persons_dm_on_the_dm_consumer_reaches_the_callback_strictly() -> None:
    """RT-6.13 step 7: `<bus>.hu.dm.<name>.<anchor>` on `<name>_dm`, the person the subject's last
    token; another agent's lane, a malformed body and a repeat are dropped; the cursor passes it."""
    bus, events = _unit_bus()
    got: list[natsbus.PersonEvent] = []
    bus.on_person_dm = got.append
    body = json.dumps({"v": 1, "kind": "post", "text": "yes abcde", "name": "dembaca", "mm": ANSWER,
                       "files": 0}).encode()
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.kim~x", _reply(bus, "@dm", 5, 1), body)
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.kim~x", _reply(bus, "@dm", 5, 2), body)  # a repeat
    await bus._on_deliver("@dm", "bus.hu.dm.other-agent.kim~x", _reply(bus, "@dm", 6, 3), body)
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.kim~x", _reply(bus, "@dm", 7, 4),
                          body.replace(b'"files"', b'"props":{},"files"'))
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.Bad", _reply(bus, "@dm", 8, 5), body)
    assert [(e.anchor, e.message.text, e.stream_seq) for e in got] == [("kim.x", "yes abcde", 5)]
    assert events == []
    assert bus._last_seq["@dm"] == 7


async def test_unit_a_persons_dm_carries_the_servers_time_and_moves_the_buss_clock_first() -> None:
    """RT-6.13 step 7: the event's time is the server's stamp, and the bus's `server_now` has taken it
    in when the callback runs. So a prompt added after a direct message was delivered is never older than
    that message, whatever the host's clock says."""
    bus, _ = _unit_bus()
    seen: list[tuple[float, float]] = []
    bus.on_person_dm = lambda ev: seen.append((ev.time, bus.server_now))
    body = json.dumps({"v": 1, "kind": "post", "text": "yes abcde", "name": "dembaca", "mm": ANSWER,
                       "files": 0}).encode()
    await bus._on_deliver("@dm", f"bus.hu.dm.{bus.name}.kim~x", _reply(bus, "@dm", 5, 1, 1_000.0), body)
    assert seen == [(1_000.0, 1_000.0)]


# --- against a real server -------------------------------------------------------------------

async def test_against_a_real_server_the_prompt_goes_out_and_the_answer_comes_back(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: the prompt goes on `req.permission.<agent>`, the bridge answers it, and the
    person's `yes <id>` it publishes on `bus.hu.dm.<agent>.<anchor>` arrives on the agent's DM
    consumer and becomes the verdict; no Mattermost call."""
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    monkeypatch.delenv("CB_RESPONSIBLE_HUMAN", raising=False)
    name = rig.names["alice"]
    for stream, cname, cfg in _consumer_specs(name, ["home"], {}):
        if cname.endswith("_presence"):  # the bridge's signal and the attestation, as manager.go adds them
            cfg = cfg | {"filter_subjects": [*cfg["filter_subjects"], "presence.bridge.home.v1"]}
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{cname}", {"stream_name": stream, "config": cfg})
    from test_planb_piece6 import Recording
    from fakes import FakeRegistrar
    inner = Recording(FakeRegistrar())
    inner.registrar.session = inner.registrar.info
    inner.work_channel_name = "home"
    port = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                    bus_options={"heartbeat_sec": 0.2})
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(server, "_relay", permission.Relay())
    pusher = channel.Pusher()
    conn = _Conn()
    pusher.connection = conn  # type: ignore[assignment]
    monkeypatch.setattr(server, "_pusher", pusher)
    server.wire_nats(port)
    asked: list[dict[str, Any]] = []

    async def bridge(msg: Any) -> None:
        body = json.loads(msg.data)
        asked.append(body)
        result = {"v": 1, "post": PROMPT} if body["payload"]["op"] == "prompt" else {"v": 1, "posted": True}
        await rig.admin.publish(f"deliver.{name}.req.{body['request']}", json.dumps(
            {"v": 1, "request": body["request"], "kind": body["kind"], "part": 1, "last": True,
             "result": result}).encode())
    sub = await rig.admin.subscribe(f"req.permission.{name}", cb=bridge)
    await rig.admin.flush()  # the server holds it before another connection sends
    await _record(rig, "alice", {"home": WORK})  # the credential's channel record (piece 1)
    await port.start(rig.logins["alice"], owner="alice")
    try:
        bus = port._bus
        assert bus is not None
        # the owner is the login's own person (#1397: another one would close the host)
        att = dataclasses.replace(_att(), owner_anchor="alice", owner_name="alice")
        monkeypatch.setattr(bus, "attestation_of", lambda agent: att)
        await server._permission_request(REQUEST)  # no bridge signal yet: the terminal stays
        assert asked == [] and server._relay.get("abcde") is None
        now = int(time.time())
        await rig.admin.publish("presence.bridge.home.v1", json.dumps(
            {"v": 1, "home": "home", "people": True, "iat": now, "exp": now + 180, "pieces": [10]}).encode())
        await rig.admin.flush()
        await until(lambda: 10 in bus.bridge_pieces("home"), what="the bridge's signal naming piece 10")
        await server._permission_request(REQUEST)
        assert [a["payload"]["op"] for a in asked] == ["prompt"] and server._relay.get("abcde") is not None
        await rig.admin.publish(f"bus.hu.dm.{name}.dembaca", json.dumps(
            {"v": 1, "kind": "post", "text": "yes abcde", "name": "dembaca", "mm": ANSWER, "files": 0}).encode())
        await rig.admin.flush()
        await until(lambda: bool(conn.sent), what="the verdict from the lane")
        assert conn.sent == [(permission.VERDICT, {"request_id": "abcde", "behavior": "allow"})]
        await until(lambda: len(asked) == 2, what="the line under the prompt")
        assert asked[1]["payload"]["op"] == "note" and asked[1]["payload"]["close"] is True
        assert inner.mm_calls == []
    finally:
        await sub.unsubscribe()
        await port.stop()
    await asyncio.sleep(0)


def test_a_bridge_answer_without_a_post_id_is_refused(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    async def request(bus: Any, kind: str, payload: dict[str, Any] | None = None, **kw: Any) -> Any:
        return {"v": 1, "post": "not-an-id"}
    monkeypatch.setattr(requests, "request", request)
    with pytest.raises(NatsPortError, match="names no Mattermost post"):
        asyncio.run(world.port.permission_prompt("abcde", "dembaca", "dembaca", "text"))


# --- the review's fixes ---------------------------------------------------------------------

async def test_on_a_reply_outside_the_prompts_thread_approves_nothing(world: World) -> None:
    """RT-6.13 step 7: a reply counts only in the prompt's own thread."""
    await _prompted(world)
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes abcde",
                                                             mm_root="z" * 26))
    assert _verdicts(world) == [] and ("verdict refused", "abcde", "not under the prompt") in world.notes
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes abcde",
                                                             mm_root=PROMPT))
    assert _verdicts(world) == [{"request_id": "abcde", "behavior": "allow"}]


# --- the relay log over NATS (RT-6.13 step 6) ---------------------------------------------------

def _log_lines() -> list[dict[str, Any]]:
    path = permission.log_path()
    assert path is not None
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def real_log(world: World, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> World:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    session_file.state_dir().mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(permission, "note", _REAL_NOTE)
    monkeypatch.setattr(stats, "_uid", ME)  # the log's key (identity.settle sets it)
    return world


async def test_the_relay_over_nats_leaves_one_line_per_step_in_the_real_log(real_log: World) -> None:
    """RT-6.13 step 6: every step of the NATS relay is a JSON line (time, id, tool, step, reason);
    none holds the description, the preview or any of the tool's input."""
    w = real_log
    secret = REQUEST | {"description": "DESCRIPTION-TEXT",
                        "input_preview": '{"command": "curl https://internal.example/TOKEN-IN-COMMAND"}'}
    await server._permission_request(secret)  # request received, dm posted
    w.refuse = "no single Mattermost account is bound to that person"
    await server._permission_request(secret | {"request_id": "fghij"})  # request received, posting failed
    w.refuse = ""
    await _answer("mallory", PersonMessage("post", ANSWER, "mallory", text="yes abcde"))
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="yes zzzzz"))
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="hello"))
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="Yes abcde"))
    await server._permission_request(secret | {"request_id": "klmno"})
    await server.permissions_obsolete(w.port)  # closed at turn end
    write = {"request_id": "pqrst", "tool_name": "Write", "description": "DESCRIPTION-TEXT",
             "input_preview": '{"file_path": "/r/.env", "content": "PW=x"}'}
    await server._permission_request(write)  # the Write tool's path and content stay out too
    rows = [(r["step"], r["id"], r["reason"]) for r in _log_lines()]
    assert rows == [
        ("request received", "abcde", ""), ("dm posted", "abcde", "over the bridge"),
        ("request received", "fghij", ""), ("posting failed", "fghij", "RequestError"),
        ("verdict refused", "abcde", "not the responsible human"),
        ("unknown id", "zzzzz", "allow for an id that is not open"),
        ("not a verdict", "", "a direct message that is no yes or no with an id"),
        ("verdict sent", "abcde", "allow by dembaca"),
        ("request received", "klmno", ""), ("dm posted", "klmno", "over the bridge"),
        ("closed at turn end", "klmno", "answered in the terminal"),
        ("request received", "pqrst", ""), ("dm posted", "pqrst", "over the bridge"),
    ]
    lines = _log_lines()
    assert {r["tool"] for r in lines} <= {"Bash", "Write", ""} and all(r["t"].endswith("Z") for r in lines)
    text = permission.log_path().read_text()  # type: ignore[union-attr]
    for hidden in ("DESCRIPTION-TEXT", "internal.example", "TOKEN-IN-COMMAND", "curl", "/r/.env", "PW=x"):
        assert hidden not in text


async def test_a_verdict_with_no_connection_is_logged_and_an_unwritable_log_breaks_nothing(
        real_log: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 6: `, no connection` when Claude Code's channel is gone; a log that cannot be
    written is a warning, never a failed relay."""
    w = real_log
    await _prompted(w)
    w.conn.sent.clear()
    server._pusher.connection = None
    await _answer("dembaca", PersonMessage("post", ANSWER, "dembaca", text="no abcde"))
    assert _log_lines()[-1]["reason"] == "deny by dembaca, no connection"

    def broken(*a: Any, **k: Any) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(session_file, "append_private", broken)
    await server._permission_request(REQUEST | {"request_id": "pqrst"})
    assert server._relay.get("pqrst") is not None  # the prompt went out all the same
