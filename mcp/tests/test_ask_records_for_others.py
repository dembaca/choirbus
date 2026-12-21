"""#1295, RT-6.52 step 8: another agent's ask held open by its own fresh ask record. The MCP
server reads the ask records of its granted channels (`<presence>.ask.<ch>.<agent>`, strict as
the console's reader, fresh by the server's clock within ASK_VALID_SEC of storing), and an ask
post its own agent's record states unanswered stays open in `tasks` and the stall check; a
record naming another agent's post counts for nothing, a stale one lets the chat decide."""
from __future__ import annotations

import json
from typing import Any

import pytest
from test_natsbus import T0, FakeMsg, _presence_reply, _unit_bus

from choirbus import a2a, natsbus, tasks
from choirbus.model import Post
from choirbus.nats_port import held_in_records
from choirbus.natsbus import ASK_VALID_SEC, AskRecord, OpenAsk, encode_ask_record

A, B = "a" * 25, "b" * 25  # two agents' NATS names
ASK_A, ASK_B = "q" * 26, "r" * 26  # their asks' Mattermost ids
HUMAN = "h" * 26


def _record(*asks: OpenAsk, iat: int = int(T0)) -> bytes:
    return encode_ask_record(asks, iat, home="home")


def _open(mm: str, **kw: Any) -> OpenAsk:
    return OpenAsk(**{"mm": mm, "kind": "approval", "human": "dembaca", "title": "Merge #44?",
                      "asked": int(T0) - 60} | kw)


async def _bus() -> tuple[Any, Any]:
    bus, _ = _unit_bus()
    bus._connected, bus._nc = True, object()  # type: ignore[assignment]  # a live connection

    async def presence(subject: str, seq: int, t: float, data: bytes) -> None:
        await bus._on_presence_msg(FakeMsg(subject, _presence_reply(bus, seq, seq, t), data))

    await presence(f"presence.-.{bus.name}", 1, T0, b'{"v":1,"status":"online"}')  # its own echo
    return bus, presence


@pytest.mark.asyncio
async def test_an_ask_record_is_read_strictly_and_counts_while_fresh() -> None:
    bus, presence = await _bus()
    await presence(f"presence.ask.home.{B}", 2, T0 + 1, _record(_open(ASK_B)))
    assert [a.mm for a in bus.ask_records()[B].asks] == [ASK_B]
    await presence(f"presence.ask.home.{B}", 3, T0 + 2, b"not a record")  # dropped, erases nothing
    assert B in bus.ask_records()
    await presence(f"presence.ask.home.{B}", 2, T0 + 1, _record())  # an older one never overrides
    assert [a.mm for a in bus.ask_records()[B].asks] == [ASK_B]
    # its exp, but never later than ASK_VALID_SEC after the server stored it
    await presence(f"presence.-.{bus.name}", 4, T0 + 1 + ASK_VALID_SEC, b'{"v":1,"status":"online"}')
    assert bus.ask_records() == {}


@pytest.mark.asyncio
async def test_no_record_is_fresh_while_the_servers_clock_stands_still() -> None:
    bus, presence = await _bus()
    await presence(f"presence.ask.home.{B}", 2, T0 + 1, _record(_open(ASK_B)))
    bus._connected = False
    assert bus.ask_records() == {}


def _post(pid: str, by: str, thumbs: bool = True) -> Post:
    return Post(id=pid, channel_id="c" * 26, root_id="", user_id=by, create_at=int(T0 * 1000),
                message="\U0001F64B @dembaca — **Merge #44?**", kind=a2a.ASK,
                reactions=(tasks.Reaction(user_id=HUMAN, post_id=pid, emoji_name="+1"),) if thumbs else ())


def test_only_the_asking_agents_record_holds_its_ask() -> None:
    """#1295: B's record naming A's post holds nothing, nor opens or closes it; A's own does."""
    posts = [_post(ASK_A, A), _post(ASK_B, B)]
    records = {B: AskRecord(asks=(_open(ASK_A), _open(ASK_B)), more=0, iat=1, exp=2)}
    assert held_in_records(posts, records, lambda p: p.user_id) == {ASK_B: True}
    records[A] = AskRecord(asks=(_open(ASK_A, answered=True),), more=0, iat=1, exp=2)
    assert held_in_records(posts, records, lambda p: p.user_id) == {ASK_B: True}  # answered: the chat decides


@pytest.mark.parametrize("ask,held", [
    (_open(ASK_B), {ASK_B: True}),                                         # no answers: a 👎 refuses
    (_open(ASK_B, answers=("go", "no-go")), {ASK_B: True}),
    (_open(ASK_B, answers=("rebase", "merge")), {ASK_B: False}),           # 👎 picks an alternative
    (_open(ASK_B, cut=True), {ASK_B: False}),                              # answers shed: not known
    (_open(ASK_B, kind="question"), {}),                                   # words answer a question
])
def test_what_a_record_holds(ask: OpenAsk, held: dict[str, bool]) -> None:
    records = {B: AskRecord(asks=(ask,), more=0, iat=1, exp=2)}
    assert held_in_records([_post(ASK_B, B)], records, lambda p: p.user_id) == held


def test_a_held_ask_of_another_agent_stays_in_the_open_asks() -> None:
    """The crown's view (#1295): the 👍 shows in the chat, the asker's record states it open."""
    names = {B: "agent-b", HUMAN: "dembaca"}
    posts = [_post(ASK_B, B)]
    assert tasks.open_asks(posts, names, {HUMAN}) == []  # the chat alone: answered
    held = held_in_records(posts, {B: AskRecord(asks=(_open(ASK_B),), more=0, iat=1, exp=2)},
                           lambda p: p.user_id)
    assert [a["ask"] for a in tasks.open_asks(posts, names, {HUMAN}, held=held)] == [ASK_B]


def test_the_record_carries_only_what_the_asks_post_shows() -> None:
    """8.3's ground for the read right (#1295): every key of a record is the ask's own post's
    (its id, kind, asked human, headline, card and answers) or its state; nothing more."""
    body = json.loads(_record(_open(ASK_B, context="why", decision="merge #44", answers=("go", "no-go"))))
    assert set(body) == {"v", "asks", "more", "iat", "exp"}
    assert set(body["asks"][0]) <= natsbus._ASK_KEYS | natsbus._ASK_CARD_KEYS
