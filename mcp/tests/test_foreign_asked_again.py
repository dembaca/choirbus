"""RT-6.63 step 7: an ask the server closes to ask anew says so in its thread, once, when the new ask is out."""
# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest
from test_follow import world  # noqa: F401 — the pinned host
from test_foreigngate import AGENT, gatehost  # noqa: F401
from test_foreigngate_release import quick  # noqa: F401
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401
from test_foreignslot import FIRST, SECOND, Case, _in_another_process, _until, case, fast  # noqa: F401

from choirbus import a2a, asks, foreignentry, foreignhold, foreignopenask, foreignsweep, tasks
from choirbus.foreignslot import Sent, Slots
from choirbus.model import Post

NOTE = (FIRST, f"Asked again: {SECOND}. Please answer there.")


def _notes(case: Case) -> list[tuple[str, str]]:
    """The notes that went out: the ask in whose thread each stands, and its text."""
    return [(kw["root_id"], text) for text, kw in case.client.sent if text.startswith("Asked again")]


def _earlier(case: Case) -> None:
    """The post held, its ask FIRST sent by an earlier process and open."""
    case.waiting()
    foreignhold.update(case.key, ask=FIRST, by="earlier", wants_ask=False, **foreignentry.as_read(case.old))
    case.sent(FIRST)
    case.asked.append(None)  # the first ask took the first id
    case.write.set()
    case.landed.set()


async def _soon(case: Case) -> None:
    """What was started has ended: the notes go out in tasks of their own."""
    for _ in range(3):
        await asyncio.gather(*case.g._tasks, return_exceptions=True)
        await asyncio.sleep(0)


def _sends(case: Case, send: Any) -> Any:
    """The server's own posts go through `send`; the real call."""
    real = case.client.post
    case.monkeypatch.setattr(case.client, "post", send)
    return real


# --- each way an ask is closed and asked anew --------------------------------------------------------------------

def test_a_new_process_says_so_in_the_earlier_asks_thread(case: Case) -> None:
    """Once, also with two connects at once and at a reconnect; an answer to the closed ask adds nothing."""
    _earlier(case)

    async def run() -> None:
        await asyncio.gather(case.g.connected(), case.g.connected())
        await case.g.connected()
        await _soon(case)
        assert case.held().ask == SECOND and _notes(case) == [NOTE]
        await case.once(FIRST)
        await _soon(case)
    asyncio.run(run())
    assert _notes(case) == [NOTE] and case.delivered() == [] and not case.held().answer


def test_an_edited_post_says_so_in_the_first_asks_thread(case: Case) -> None:
    async def run() -> None:
        await case.first_out()
        case.write.set()
        await case.judged
        assert _notes(case) == []
        await case.once(FIRST)
        await _soon(case)
    asyncio.run(run())
    assert case.held().ask == SECOND and _notes(case) == [NOTE]


def test_an_ask_whose_slot_is_gone_says_so_where_a_newer_one_is_out(case: Case) -> None:
    """The slot went to another process and back; the newer ask is out before the first one's write ends."""
    def takes_over() -> None:
        assert foreignopenask.clear_ask(case.key, foreignentry.RESERVED, wants_ask=True)
        foreignopenask.unreserve(case.key, case.reserve(case.new))

    async def run() -> None:
        await case.first_out()
        _in_another_process(case, takes_over)
        case.landed.set()  # the newer ask's write does not wait for the first one's
        await case.g.ask_waiting()
        assert case.held().ask == SECOND and _notes(case) == []
        case.write.set()
        await case.judged
        await _soon(case)
    asyncio.run(run())
    assert not asks.is_open(AGENT, FIRST) and _notes(case) == [NOTE]


# --- only once the new ask is out ----------------------------------------------------------------------------------

@pytest.mark.parametrize("why", ["no slot is free", "the ask does not go out"])
def test_the_note_waits_for_the_new_ask(case: Case, why: str) -> None:
    _earlier(case)
    case.monkeypatch.setattr(foreignsweep, "RETRY_SEC", 60.0)  # no timer: each try is made here

    async def down(*_a: Any) -> str:
        raise RuntimeError("no connection")

    async def run() -> None:
        with case.monkeypatch.context() as m:
            if why == "no slot is free":
                m.setattr(foreignopenask, "ASKS_MAX", 0)
            else:
                m.setattr(foreignsweep, "post_ask", down)
            await case.g.connected()
            await _soon(case)
            assert case.client.marked == [(FIRST, "white_check_mark")] and case.held().waits_for_slot
            assert _notes(case) == []
        await case.g.ask_waiting()
        await _soon(case)
    asyncio.run(run())
    assert case.held().ask == SECOND and _notes(case) == [NOTE]


@pytest.mark.parametrize("still_open", [True, False])
def test_no_note_names_an_ask_whose_slot_is_gone(case: Case, still_open: bool) -> None:
    """Another process took the new ask's slot before its write: that ask is closed, not pointed to."""
    _earlier(case)
    if still_open:
        case.sent(SECOND)
    case.monkeypatch.setattr(foreignopenask, "asked", lambda *_a: False)

    async def run() -> None:
        await case.g.connected()
        await _soon(case)
    asyncio.run(run())
    assert case.asked[1:] and _notes(case) == [] and not asks.is_open(AGENT, SECOND)


# --- no note where no new ask follows ------------------------------------------------------------------------------

@pytest.mark.parametrize("record", [{"level": "approved", "people": ("stranger",)}, {"level": "nobody", "people": ()}])
def test_an_ask_closed_for_good_gets_no_note(case: Case, record: dict[str, Any]) -> None:
    """The person is allowed by now, or the post is held quietly: the earlier ask is closed and none follows."""
    _earlier(case)
    _offer(_record(record["level"], people=record["people"], at=30))

    async def run() -> None:
        await case.g.connected()
        await _soon(case)
    asyncio.run(run())
    assert case.client.marked == [(FIRST, "white_check_mark")] and case.asked == [None] and _notes(case) == []


@pytest.mark.parametrize("ends", ["answered", "lapsed"])
def test_an_ask_answered_or_lapsed_gets_no_note(case: Case, ends: str) -> None:
    case.write.set()

    async def run() -> None:
        await case.g.inbox._classified(case.event, None)
        case.sent(FIRST)
        if ends == "answered":
            await case.once(FIRST)
        else:
            foreignhold.update(case.key, at=int(time.time()) - foreignentry.HELD_SEC - 5)
        await case.g.connected()
        await _soon(case)
    asyncio.run(run())
    assert len(case.asked) == 1 and _notes(case) == []


# --- the note itself -------------------------------------------------------------------------------------------------

def test_the_note_is_the_buss_own_line_for_no_agent(case: Case) -> None:
    """Marked as a system reply, which wakes no agent and answers nothing (RT-6.16 step 9, test_gate); it names nobody
    and carries nothing of the post."""
    _earlier(case)

    async def run() -> None:
        await case.g.connected()
        await _soon(case)
    asyncio.run(run())
    text, kw = next((t, k) for t, k in case.client.sent if k.get("root_id") == FIRST)
    assert a2a.system(Post(id="n", message=text, props=kw["props"])) and kw == {"root_id": FIRST, "props": kw["props"]}
    assert not tasks.mentions(text) and "stranger" not in text and case.old.message not in text


def test_a_note_that_cannot_be_posted_is_logged_and_the_new_ask_counts(
        case: Case, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    _earlier(case)

    async def refuses(text: str, **kw: Any) -> Any:
        if text.startswith("Asked again"):
            raise RuntimeError("no connection")
        return await real(text, **kw)
    real = _sends(case, refuses)

    async def run() -> None:
        await case.g.connected()
        await _soon(case)
        case.sent(SECOND)
        await case.once(SECOND)
    asyncio.run(run())
    assert f"no note on the ask {FIRST}: RuntimeError" in caplog.text
    assert case.delivered() == [case.old.message]


def test_a_slow_note_holds_up_nothing(case: Case) -> None:
    _earlier(case)

    async def run() -> None:
        go = asyncio.Event()

        async def slow(text: str, **kw: Any) -> Any:
            if text.startswith("Asked again"):
                await go.wait()
            return await real(text, **kw)
        real = _sends(case, slow)
        await asyncio.wait_for(case.g.connected(), 5.0)
        case.sent(SECOND)
        await case.once(SECOND)
        assert case.delivered() == [case.old.message] and _notes(case) == []
        go.set()
        await _soon(case)
    asyncio.run(run())
    assert _notes(case) == [NOTE]


def test_each_closed_ask_is_told_once_and_of_a_newer_ask_only() -> None:
    slots = Slots()

    def out(ask: str) -> None:
        slots.went_out("e", Sent(ask, 0, slots.take("e")))
    out("a")
    slots.replaced("e", "a")
    assert slots.due_notes("e") == ("", [])           # its own ask is no newer one
    slots.take("e")
    assert slots.due_notes("e") == ("", [])           # the next slot is taken, its ask not out yet
    out("b")
    assert slots.due_notes("other") == ("", [])
    assert slots.due_notes("e") == ("b", ["a"])
    slots.replaced("e", "a")
    assert slots.due_notes("e") == ("b", [])          # told already
    slots.replaced("e", "b")
    out("c")
    slots.replaced("e", "c")
    assert slots.due_notes("e") == ("", [])           # b and c both wait for the next one
    out("d")
    slots.take("e")
    assert slots.due_notes("e") == ("", [])           # d's slot is another's by now: the next ask is told of
    out("f")
    assert slots.due_notes("e") == ("f", ["b", "c"])
