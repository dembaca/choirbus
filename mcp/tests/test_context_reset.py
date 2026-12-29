"""RT-6.68 (#208): a session that has run long is asked for its handoff, then its person for `/clear`;
no answer to that ask approves anything."""

# ruff: noqa: F811 — the fixture of test_ask_queue, imported, is taken by name
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_ask_queue import BOT, HUMAN, WORK, _ask, bus  # noqa: F401

from choirbus import a2a, asks, background, contextreset, foreigngate, hookapi, nats_port, server, slim, tasks, usage
from choirbus.mmjson import post_of
from choirbus.websocket_inbox import ClassifiedEvent

STRANGER = "s" * 26
HOUR = 3600


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _compact(n: int = 2) -> None:
    for _ in range(n):
        contextreset.compacted(BOT)


# --- when it is due -----------------------------------------------------------------------

def test_two_compactions_or_sixty_percent_and_only_in_a_pause():
    """RT-6.68 step 1: an unknown context is not 0 and not due; a busy or unknown pause is none."""
    assert contextreset.due(BOT, None, True) == ""
    assert contextreset.due(BOT, 59.9, True) == ""
    assert contextreset.due(BOT, 60, True) == "context at 60 %"
    _compact(1)
    assert contextreset.due(BOT, None, True) == ""
    _compact(1)
    assert "2 compactions" in contextreset.due(BOT, None, True)
    assert contextreset.due(BOT, 90, False) == ""
    assert contextreset.path(BOT).exists()  # kept per name, so a restarted server has it


def test_quiet_needs_a_fresh_report_of_nothing():
    background.clear()
    assert not background.quiet()  # unknown is busy
    background.record((0, 0))
    assert background.quiet()
    background.record((0, 1))
    assert not background.quiet()
    background.record((0, 0), now=0.0)
    assert not background.quiet()  # an old report
    background.clear()


def test_the_handoff_comes_first_and_once_per_context():
    """RT-6.68 steps 2 and 3: the ask waits for an IDLE after the request; not for a RESULT."""
    _compact()
    contextreset.posted(BOT, "before", "IDLE · earlier", 1)
    assert contextreset.step(BOT, None, True, now=10 * HOUR)[0] == "prepare"
    assert contextreset.step(BOT, None, True, now=10 * HOUR) == ("", "")
    contextreset.posted(BOT, "r", "RESULT · built", 2)
    assert contextreset.step(BOT, None, True) == ("", "")
    contextreset.posted(BOT, "i", "IDLE · done: x", 3)
    assert contextreset.step(BOT, None, False) == ("", "")  # something runs
    assert contextreset.step(BOT, None, True)[0] == "ask"
    assert contextreset.step(BOT, None, True) == ("", "")
    assert contextreset.handoff(BOT)["id"] == "i"


def test_a_clear_starts_anew_and_four_hours_lie_between_requests():
    _compact()
    assert contextreset.step(BOT, None, True, now=10 * HOUR)[0] == "prepare"
    contextreset.done(BOT)
    _compact()
    assert contextreset.due(BOT, None, True, now=14 * HOUR - 1) == ""
    assert contextreset.due(BOT, None, True, now=14 * HOUR) != ""
    contextreset.done(BOT)
    assert contextreset.due(BOT, None, True, now=100 * HOUR) == ""  # the count starts anew


# --- the ask ------------------------------------------------------------------------------

def _until_asking() -> None:
    _compact()
    contextreset.step(BOT, None, True)
    contextreset.posted(BOT, "i", "IDLE · x", 1)
    assert contextreset.step(BOT, None, True)[0] == "ask"


async def _reset_ask() -> str:
    _until_asking()
    await contextreset.request(BOT, "2 compactions since the last /clear")
    (ask,) = [a for a in asks.open_asks(BOT) if asks.is_reset(BOT, a)]
    return ask


async def test_the_ask_is_the_servers_own(bus):
    """RT-6.68 step 3: posted past the queue, no reminder, not the crown's open ask, no open ask of the list."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()  # posted although an ask to that person is open
    posted = bus.posted[-1]
    assert "/clear" in posted["props"]["attachments"][0]["title"] and "@dembaca" in posted["message"]
    assert asks.open_to(BOT, "dembaca") == [first["ask"]]
    assert [a[0] for a in asks.waiting(BOT)] == [first["ask"]]
    assert asks.agent_asks(BOT) == [first["ask"]]
    assert [pid for pid, *_ in hookapi.own_asks(BOT)] == [first["ask"]]
    card = post_of({"id": ask, "user_id": BOT, "message": posted["message"], "create_at": 1,
                    "props": posted["props"]})
    assert a2a.is_context_reset(card.props)
    wire = nats_port.wire_props(posted["props"], "x_")
    assert a2a.is_context_reset(nats_port.read_props(wire, "x_"))
    assert [r["ask"] for r in tasks.open_asks([card], {BOT: "agent-worker"})] == []


async def test_nothing_is_posted_without_a_person_and_the_next_turn_end_tries(bus, monkeypatch):
    bus.trusted = {}
    _until_asking()
    await contextreset.request(BOT, "why")
    assert bus.posted == []
    assert contextreset.step(BOT, None, True)[0] == "ask"


# --- SECURITY: an answer approves nothing --------------------------------------------------

def _event(kind: str, root: str, message: str, raw: dict[str, Any] | None = None) -> ClassifiedEvent:
    return ClassifiedEvent(kind=kind, raw=raw, post=post_of(
        {"id": "r" * 26, "user_id": HUMAN, "channel_id": WORK, "message": message, "root_id": root,
         "create_at": int(time.time() * 1000)}))


@pytest.mark.parametrize("said", ["yes", "go", "\U0001F44D"])
async def test_a_reply_approves_nothing_and_answers_no_other_ask(bus, said):
    """RT-6.68: a trusted human's yes in the ask's thread is not_approver and counts for no ask."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()
    (item,) = await server._event_items([_event("watched_channel", ask, said)])
    assert item["from_trusted_human"] is True and item["not_approver"] is True
    assert "unsigned" not in item and "signature_waived" not in item
    assert asks._read_answered(BOT) == set()
    assert [a[0] for a in asks.waiting(BOT)] == [first["ask"]]
    assert server._may_approve(BOT, ask, "trusted_human", {}) is False
    assert not asks.approval_open(BOT, ask, thread=True)
    assert ask not in asks.held_asks(BOT)


@pytest.mark.parametrize("via", [{}, {"via": "console"}])
async def test_no_reaction_reaches_the_model_and_only_a_trusted_no_closes(bus, via):
    """RT-6.68: 👍, the console's answer too, changes nothing; only a trusted human's 👎 closes."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()
    gate = foreigngate.Gate(SimpleNamespace(_bot_user_id=BOT, client=bus))
    for person, emoji in ((HUMAN, "+1"), (HUMAN, "white_check_mark"), (STRANGER, "-1")):
        assert await gate.for_model(ask, person, emoji) is False
        assert asks.is_open(BOT, ask)
    assert asks._read_answered(BOT) == set() and asks.is_open(BOT, first["ask"])
    assert await gate.for_model(ask, HUMAN, "-1") is False
    assert not asks.is_open(BOT, ask) and (ask, a2a.done_reaction()) in bus.reacted
    assert asks.is_open(BOT, first["ask"])


async def test_the_card_of_the_answer_says_it_approves_nothing(bus):
    ask = await _reset_ask()
    card = post_of({"id": ask, "user_id": BOT, "message": "x", "create_at": 1, "props": bus.posted[-1]["props"]})
    facts: dict[str, Any] = {}
    slim._card_caveats(card, type("R", (), {"emoji_name": "+1", "user_id": HUMAN, "create_at": 2})(), set(), facts)
    assert facts["answer_not_approver"] is True


# --- the /clear ---------------------------------------------------------------------------

async def test_the_clear_closes_the_ask_and_brings_asks_and_handoff_back(bus, monkeypatch):
    """RT-6.68 step 5 and RT-6.60 step 6: every agent, not only the crown, gets its open and queued
    asks and its handoff back, also a handoff older than the latest posts."""
    first = await _ask(need="Merge #61?")
    await _ask(need="Archive #60?")  # queued behind it
    ask = await _reset_ask()
    contextreset.posted(BOT, "h1", "IDLE · done: the parser, next: tests", 1)

    async def key(_client):
        return BOT

    async def own(_client):
        return " LATEST"

    monkeypatch.setattr(server.identity, "self_key", key)
    monkeypatch.setattr(hookapi, "own_latest", own)
    monkeypatch.setattr(hookapi, "_uid", key)
    usage.record({"ctx": 70})
    await server._context_cleared(bus)
    text = await server._after_clear(bus, "")
    await asyncio.sleep(0)
    assert not asks.is_open(BOT, ask) and (ask, a2a.done_reaction()) in bus.reacted
    assert usage.ctx() is None and contextreset.due(BOT, None, True, now=10**10) == ""
    assert first["ask"] in text and "Merge #61?" in text and "Archive #60?" in text
    assert "LATEST" in text and "IDLE h1" in text and "next: tests" in text
    assert ask not in text
    crowned = await server._after_clear(bus, "crown note")
    assert first["ask"] not in crowned and "Archive #60?" in crowned  # the crown's note lists the open ones


# --- the route ----------------------------------------------------------------------------

async def test_only_claude_codes_compactions_count_and_only_it_is_asked(bus, monkeypatch):
    async def uid(_client):
        return BOT

    async def posts(_client, _query, _body):
        return 200, {"posts": []}

    monkeypatch.setattr(hookapi, "_uid", uid)
    monkeypatch.setattr(hookapi, "posts", posts)
    for runtime in ("", "opencode", "pi"):
        await hookapi.handoff(bus, {"runtime": runtime}, {})
    assert contextreset.due(BOT, None, True) == ""
    for _ in range(2):
        await hookapi.handoff(bus, {"runtime": "claude-code"}, {})
    assert contextreset.due(BOT, None, True) != ""
    monkeypatch.setattr(server, "_client_kind", "codex")
    background.record((0, 0))
    assert json.loads(json.dumps((await hookapi.context_reset(bus, {}, {}))[1])) == {"action": "none"}
    background.clear()



async def test_a_clear_while_the_ask_goes_out_closes_it(bus, monkeypatch):
    _until_asking()
    real = contextreset.sink

    async def cleared(why):
        ask = await real(why)
        contextreset.done(BOT)
        return ask

    monkeypatch.setattr(contextreset, "sink", cleared)
    await contextreset.request(BOT, "why")
    assert bus.posted and asks.open_asks(BOT) == []


@pytest.mark.parametrize(("came", "cleared"), [("clear", 1), ("resume", 0)])
async def test_the_handover_tells_of_a_clear_only(monkeypatch, came, cleared):
    """RT-6.68 step 5: a resume is no new context."""
    seen: list[object] = []

    async def client():
        return object()

    async def done(c):
        seen.append(c)

    async def state(_client):
        return "", None

    async def none(*_a):
        return ""

    monkeypatch.setattr(server, "_bus_client", client)
    monkeypatch.setattr(server, "_context_cleared", done)
    monkeypatch.setattr(server, "_rebind_state", state)
    monkeypatch.setattr(server, "_after_clear", none)
    monkeypatch.setattr(server.lease, "hello_line", none)
    await server._rebind_handover(came, at_prompt=False)
    assert len(seen) == cleared
