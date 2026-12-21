"""#1295, RT-6.52 step 8: another agent's ask held open by its own fresh ask state record. The
asking MCP server publishes `<presence>.askstate.<home>.<name>` beside its ask record (ids and
flags only, no title, no card); the others read it for their granted channels (strict, fresh by
the server's clock within STATE_VALID_SEC of storing), and on a pinned host an ask post its own
agent's record states unanswered stays open in `tasks` and the stall check; a record naming
another agent's post counts for nothing, a stale one lets the chat decide."""
from __future__ import annotations

import json
from typing import Any

import pytest
from test_natsbus import T0, FakeMsg, _presence_reply, _unit_bus

from choirbus import a2a, asks, askstate, server, tasks, trust
from choirbus.askstate import STATE_VALID_SEC, AskState
from choirbus.model import Post
from choirbus.nats_port import held_in_records
from choirbus.natsbus import OpenAsk

A, B = "a" * 25, "b" * 25  # two agents' NATS names
ASK_A, ASK_B = "q" * 26, "r" * 26  # their asks' Mattermost ids
HUMAN = "h" * 26


def _state(mm: str, **kw: Any) -> AskState:
    return AskState(**{"mm": mm, "kind": "approval", "answered": False, "cut": False, "plain_no": True} | kw)


def _record(*states: AskState, iat: int = int(T0)) -> bytes:
    return askstate.encode(list(states), iat)


async def _bus() -> tuple[Any, Any]:
    bus, _ = _unit_bus()
    bus._connected, bus._nc = True, object()  # type: ignore[assignment]  # a live connection

    async def presence(subject: str, seq: int, t: float, data: bytes) -> None:
        await bus._on_presence_msg(FakeMsg(subject, _presence_reply(bus, seq, seq, t), data))

    await presence(f"presence.-.{bus.name}", 1, T0, b'{"v":1,"status":"online"}')  # its own echo
    return bus, presence


@pytest.mark.asyncio
async def test_an_ask_state_record_is_read_strictly_and_counts_while_fresh() -> None:
    bus, presence = await _bus()
    await presence(f"presence.askstate.home.{B}", 2, T0 + 1, _record(_state(ASK_B)))
    assert [a.mm for a in bus.ask_states()[B]] == [ASK_B]
    await presence(f"presence.askstate.home.{B}", 3, T0 + 2, b"not a record")  # dropped, erases nothing
    assert B in bus.ask_states()
    await presence(f"presence.askstate.home.{B}", 2, T0 + 1, _record())  # an older one never overrides
    assert [a.mm for a in bus.ask_states()[B]] == [ASK_B]
    # the ask record itself is not this: it is no state and is passed over
    await presence(f"presence.ask.home.{B}", 4, T0 + 3, b"{}")
    assert [a.mm for a in bus.ask_states()[B]] == [ASK_B]
    # its exp, but never later than STATE_VALID_SEC after the server stored it
    await presence(f"presence.-.{bus.name}", 5, T0 + 1 + STATE_VALID_SEC, b'{"v":1,"status":"online"}')
    assert bus.ask_states() == {}


@pytest.mark.asyncio
async def test_no_record_is_fresh_while_the_servers_clock_stands_still() -> None:
    bus, presence = await _bus()
    await presence(f"presence.askstate.home.{B}", 2, T0 + 1, _record(_state(ASK_B)))
    bus._connected = False
    assert bus.ask_states() == {}


def test_the_decoder_is_strict() -> None:
    good = json.loads(_record(_state(ASK_B)))
    assert askstate.decode(json.dumps(good).encode(), "home")[0] == [_state(ASK_B)]
    assert askstate.decode(_record(_state("n1:home:7")), "home")[0][0].mm == "n1:home:7"
    bad = [good | {"x": 1}, good | {"exp": good["iat"] + STATE_VALID_SEC + 1},
           good | {"asks": [good["asks"][0] | {"title": "Merge"}]},       # no card or title key
           good | {"asks": [good["asks"][0] | {"answered": 1}]},
           good | {"asks": [good["asks"][0] | {"kind": "other"}]},
           good | {"asks": [good["asks"][0], good["asks"][0]]}]
    for b in bad:
        with pytest.raises(askstate.StateError):
            askstate.decode(json.dumps(b).encode(), "home")
    with pytest.raises(askstate.StateError):  # a NATS id of another home
        askstate.decode(_record(_state("n1:other:7")), "home")


def test_the_record_carries_ids_and_flags_only() -> None:
    """8.3's ground for the read right (#1295): no title, no card, no answers; written out, not
    taken from the decoder's own sets, so a new key is judged here first."""
    body = json.loads(_record(_state(ASK_B)))
    assert set(body) == {"v", "asks", "iat", "exp"}
    assert set(body["asks"][0]) == {"mm", "kind", "answered", "cut", "plain_no"}


@pytest.mark.asyncio
async def test_the_asker_publishes_its_states_beside_its_ask_record() -> None:
    """The ask record and the state record go out together; plain_no from the whole answers."""
    bus, _ = _unit_bus()
    sent: list[tuple[str, bytes]] = []

    async def publish(subject: str, body: bytes) -> None:
        sent.append((subject, body))

    bus._publish = publish  # type: ignore[method-assign]
    bus.ask_source = lambda: [
        OpenAsk(mm=ASK_A, kind="approval", human="dembaca", title="Merge?", asked=1, context="secret"),
        OpenAsk(mm=ASK_B, kind="approval", human="dembaca", title="Pick", asked=2,
                answers=("rebase", "merge"), answered=True, full=False)]
    assert await bus.publish_asks()
    subjects = [s.split(".")[1] for s, _ in sent]
    assert subjects == ["ask", "askstate"]
    states, _iat, _exp = askstate.decode(sent[1][1], bus._channel(bus._s.home))
    assert states == [_state(ASK_A), _state(ASK_B, answered=True, cut=True, plain_no=False)]
    assert b"secret" not in sent[1][1] and b"Merge" not in sent[1][1]


def _post(pid: str, by: str, thumbs: bool = True) -> Post:
    return Post(id=pid, channel_id="c" * 26, root_id="", user_id=by, create_at=int(T0 * 1000),
                message="\U0001F64B @dembaca — **Merge #44?**", kind=a2a.ASK,
                reactions=(tasks.Reaction(user_id=HUMAN, post_id=pid, emoji_name="+1"),) if thumbs else ())


def test_only_the_asking_agents_record_holds_its_ask() -> None:
    """#1295: B's record naming A's post holds nothing, nor opens or closes it; A's own does."""
    posts = [_post(ASK_A, A), _post(ASK_B, B)]
    states = {B: [_state(ASK_A), _state(ASK_B)]}
    assert held_in_records(posts, states, lambda p: p.user_id) == {ASK_B: True}
    states[A] = [_state(ASK_A, answered=True)]
    assert held_in_records(posts, states, lambda p: p.user_id) == {ASK_B: True}  # answered: the chat decides


@pytest.mark.parametrize("state,held", [
    (_state(ASK_B), {ASK_B: True}),                       # a plain 👎 refuses it
    (_state(ASK_B, plain_no=False), {ASK_B: False}),      # 👎 picks an alternative
    (_state(ASK_B, kind="question"), {}),                 # words answer a question
])
def test_what_a_record_holds(state: AskState, held: dict[str, bool]) -> None:
    assert held_in_records([_post(ASK_B, B)], {B: [state]}, lambda p: p.user_id) == held


def test_a_held_ask_of_another_agent_stays_in_the_open_asks() -> None:
    """The crown's view (#1295): the 👍 shows in the chat, the asker's record states it open."""
    names = {B: "agent-b", HUMAN: "dembaca"}
    posts = [_post(ASK_B, B)]
    assert tasks.open_asks(posts, names, {HUMAN}) == []  # the chat alone: answered
    held = held_in_records(posts, {B: [_state(ASK_B)]}, lambda p: p.user_id)
    assert [a["ask"] for a in tasks.open_asks(posts, names, {HUMAN}, held=held)] == [ASK_B]


class _Bus:
    def __init__(self, states: dict[str, list[AskState]]) -> None:
        self.states = states

    def ask_states(self) -> dict[str, list[AskState]]:
        return self.states


@pytest.mark.asyncio
async def test_the_port_holds_by_the_askers_record_only_on_a_pinned_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """NatsPort.held_by_askers: an agent's post maps to its own name's record; a host that
    pins no keys holds nothing (its asker's `answered` may lag the chat, the chat decides)."""
    from test_nats_port import make
    port, _inner, _fake = make()
    port._bus = _Bus({B: [_state(ASK_B)]})  # type: ignore[assignment]
    monkeypatch.setattr(trust, "pinned", lambda: True)
    assert await port.held_by_askers([_post(ASK_B, B), _post(ASK_A, A)]) == {ASK_B: True}
    monkeypatch.setattr(trust, "pinned", lambda: False)
    assert await port.held_by_askers([_post(ASK_B, B)]) == {}


@pytest.mark.asyncio
async def test_the_sessions_own_file_wins_over_its_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """server._held: this session's own ask file (asks.held_asks) wins over what any record says."""
    class Client:
        async def held_by_askers(self, posts: Any) -> dict[str, bool]:
            return {ASK_A: True, ASK_B: True}

    monkeypatch.setattr(asks, "held_asks", lambda uid: {ASK_A: False})
    assert await server._held(Client(), [], "me") == {ASK_A: False, ASK_B: True}


@pytest.mark.asyncio
async def test_a_refused_state_record_never_fails_the_ask_record(monkeypatch: pytest.MonkeyPatch) -> None:
    """A login service before 0.131.0 grants no askstate subject: the ask record still goes out,
    and the state record is not tried again before CARD_RETRY_SEC."""
    from choirbus import natsbus
    bus, _ = _unit_bus()
    sent: list[str] = []

    async def publish(subject: str, body: bytes) -> None:
        sent.append(subject.split(".")[1])
        if subject.split(".")[1] == "askstate":
            raise natsbus.PublishRefused("publish refused by the server: no permission for it")

    clock = [1000.0]
    monkeypatch.setattr(natsbus.time, "monotonic", lambda: clock[0])
    bus._publish = publish  # type: ignore[method-assign]
    bus.ask_source = lambda: [OpenAsk(mm=ASK_A, kind="approval", human="dembaca", title="Merge?", asked=1)]
    assert await bus.publish_asks()
    assert sent == ["ask", "askstate"]
    bus.ask_source = lambda: []
    assert await bus.publish_asks()
    assert sent == ["ask", "askstate", "ask"]  # held back
    clock[0] += natsbus.CARD_RETRY_SEC + 1
    bus.ask_source = lambda: [OpenAsk(mm=ASK_B, kind="approval", human="dembaca", title="Tag?", asked=2)]
    assert await bus.publish_asks()
    assert sent[-1] == "askstate"


def test_the_largest_state_record_fits_the_stream() -> None:
    """STATE_MAX asks with the longest NATS ids of a 64-letter home stay within the record's bound."""
    home = "h" * 64
    states = [_state(f"n1:{home}:{10**17 + i}", kind="question", answered=False) for i in range(askstate.STATE_MAX)]
    body = askstate.encode(states, int(T0))
    assert len(body) <= askstate.STATE_RECORD_MAX
    assert len(askstate.decode(body, home)[0]) == askstate.STATE_MAX


@pytest.mark.asyncio
async def test_a_failed_state_publish_that_is_no_refusal_is_tried_at_the_next_publish() -> None:
    """A timeout or lost connection is no reason to wait ten minutes: the next publish tries again."""
    from choirbus import natsbus
    bus, _ = _unit_bus()
    sent: list[str] = []
    fail = [True]

    async def publish(subject: str, body: bytes) -> None:
        sent.append(subject.split(".")[1])
        if subject.split(".")[1] == "askstate" and fail[0]:
            raise natsbus.NatsBusError("the connection stopped answering; the post may have arrived")

    bus._publish = publish  # type: ignore[method-assign]
    bus.ask_source = lambda: [OpenAsk(mm=ASK_A, kind="approval", human="dembaca", title="Merge?", asked=1)]
    assert await bus.publish_asks()
    fail[0] = False
    bus.ask_source = lambda: []
    assert await bus.publish_asks()
    assert sent == ["ask", "askstate", "ask", "askstate"]
