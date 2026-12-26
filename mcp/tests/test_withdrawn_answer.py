"""A person takes back the reaction that answered an open ask (RT-6.11 step 3, #1660): the agent is told
(`withdrawn`, never an answer), the ask waits again, and no older yes comes back. What only waited in the
queue goes with its answer, and what did not reach the agent, answers nothing or belongs to no open ask of
the session is told to nobody. A withdrawal only ever takes an approval away.

The world is test_ask_reaction_once's: processes over one state directory, the real NatsPort, the bridge's
events with the stream's time (`_when`).
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fakes import WORK
from test_ask_reaction_once import (
    DEMBACA,
    MM_ASK,
    Proc,
    _a_new_stream,  # noqa: F401 — autouse: each test its own stream times
    _fresh,
    _handed,
    _read,
    _signed_go,
    _signed_world,
    _wake,
    _when,
    ask_over_nats,
    last_word,
    listener,  # noqa: F401 — a fixture
    now_ms,
    process,
    seen_lines,
)
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_planb_piece6 import MM_COPY
from test_signed_approval_answer import _approval as signed_approval
from test_signed_approval_answer import _send as signed_send

from choirbus import askhint, asks, channel, compose, remind, server, takenback
from choirbus.events import ReactionEvent
from choirbus.model import Reaction
from choirbus.nats_port import person_id
from choirbus.natsbus import PersonEvent, PersonMessage

CAROL = person_id("carol")
NEVER = ("answer", "choice", "chosen", "signed", "unsigned", "signature_waived")
BACK = "withdrawn"
OTHER_ASK = "c" * 26


def said(items: list[dict[str, Any]]) -> list[tuple[str, Any]]:
    """What the agent hears of each reaction: its emoji, and its answer or that it was taken back."""
    return [(i["emoji"], BACK if i.get("withdrawn") else i["answer"]) for i in items]


def answer_marks(item: dict[str, Any]) -> list[str]:
    """What of an answer an item or a tag carries: nothing for a withdrawal."""
    return [k for k in NEVER if k in item]


async def back(p: Proc, ask: str, seq: int, emoji: str = "+1") -> None:
    """The bridge's event of dembaca taking their reaction off the ask's copy (RT-6.42)."""
    await p.thumb(ask, emoji, seq=seq, kind="unreaction")


async def read(p: Proc, ask: str, seq: int, emoji: str = "+1") -> None:
    """The reader took the withdrawal `seq` from the source, before anything else reads the queue."""
    at = int(_when("hu", seq) * 1000)
    for _ in range(200):
        if p.inbox._taken_back.get(asks.seen_key(ask, DEMBACA, emoji)) == at:
            return
        await asyncio.sleep(0.005)
    raise AssertionError("the withdrawal was not read")


async def world(monkeypatch: pytest.MonkeyPatch) -> tuple[Proc, str]:
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    return p, ask


def waits(ask: str) -> bool:
    """The ask waits for its human: the reminders, the queue behind it and its record say so."""
    (row,) = [r for r in asks.records(ME) if r[0] == ask]
    listed = ask in [pid for pid, *_ in asks.waiting(ME)]
    assert listed is not row[5] and listed is (ask in asks.blocking(ME, "dembaca"))
    assert not (listed and row[6]["chosen"])
    return listed


def trust(p: Proc, *anchors: str) -> None:
    """The session's attestation names these people as trusted, each with a fresh approver record."""
    p.fake.attestations[ME] = dataclasses.replace(
        p.fake.attestations[ME], trusted=tuple((a, a) for a in ("dembaca", *anchors)))
    p.fake.approvers.update(anchors)


@pytest.mark.parametrize("stopped", ["before", "in this tick"])
async def test_a_reminder_that_goes_on_during_a_tick_stays_on(monkeypatch: pytest.MonkeyPatch, stopped: str) -> None:
    """RT-6.11 step 3: the 👍 is taken back while the reminders' tick waits for the bus, which knew the ask as
    answered or has just read the 👍: the tick's end does not stop the ask's reminders again."""
    p, ask = await world(monkeypatch)
    asks.add(ME, OTHER_ASK, "dembaca")
    remind._write(ME, {}, {ask} if stopped == "before" else set())

    async def read(client: Any, uid: str, pid: str, root: str, human: str) -> tuple[bool, str]:
        remind.resume(ME, ask)
        return True, ""

    monkeypatch.setattr(remind, "_answered", read)
    await remind._tick(p.client, ME, time.time() + 3600)
    assert remind._read(ME)[1] == {OTHER_ASK}  # found answered in this tick, and not resumed
    await p.inbox.close()


# --- told ---------------------------------------------------------------------------------------

async def test_a_thumbs_up_taken_back_is_told_and_the_ask_waits_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: 👍 handed over, then taken back: an event that carries no answer in any form, wakes the
    agent by push as a reaction does, and approves nothing; the ask's answered mark and chosen answer go."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    await back(p, ask, 601)
    (event,) = await p.inbox.wait_for_events(timeout_sec=1)
    (item,) = await server._event_items([event])
    assert (item["withdrawn"], item["ask"], item["emoji"]) == (True, ask, "+1")
    assert item["from_trusted_human"] is True and "open again" in item["withdrawn_hint"]
    assert answer_marks(item) == [] and not server._ask_answer(event, item) and waits(ask)
    word = last_word(ask)
    assert word is not None and (word.answer, word.at) == (BACK, int(_when("hu", 601) * 1000))
    await p.inbox.close()


def test_a_withdrawal_is_pushed_as_one_and_wakes_the_agent() -> None:
    """RT-6.12 step 3: the channel tag says `withdrawn` with its hint, and its text is no bare 👍."""
    item = {"kind": "reaction", "from_trusted_human": True, "ask": MM_ASK, "emoji": "+1", "withdrawn": True,
            "withdrawn_hint": server.WITHDRAWN_HINT, "post": {"message": "took back :+1:"}}
    assert channel.wake_reason(item, in_my_thread=False, coordinator=False) == channel.ADDRESSED
    pushed = channel.notification(item)
    assert pushed["meta"]["withdrawn"] == "true" and pushed["meta"]["withdrawn_hint"] == server.WITHDRAWN_HINT
    assert pushed["content"] == "took back :+1:" and answer_marks(pushed["meta"]) == []


@pytest.mark.parametrize("emoji", ["white_check_mark", "-1", "x"])
async def test_every_answer_emoji_can_be_taken_back(monkeypatch: pytest.MonkeyPatch, emoji: str) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, emoji, seq=600)
    await back(p, ask, 601, emoji)
    await read(p, ask, 601, emoji)  # neither is heard; given again and heard, then taken back: told
    await p.thumb(ask, emoji, seq=602)
    assert len(await p.reactions()) == 1 and not waits(ask)
    await back(p, ask, 603, emoji)
    assert said(await p.reactions()) == [(emoji, BACK)] and waits(ask)
    await p.inbox.close()


async def test_a_keycap_taken_back_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    p = process(monkeypatch)
    out = json.loads(await server.ask_human(need="Which colour do you prefer?", human="dembaca",
                                            kind="question", answers=["red", "green", "blue"]))
    ask = str(out["ask"])
    await p.inbox.ensure_connected()
    await p.thumb(ask, "two", seq=600)
    (item,) = await p.reactions()
    assert item["chosen"] == "green" and asks.chosen_answers(ME)[ask] == "green"
    await back(p, ask, 601, "two")
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and answer_marks(item) == [] and waits(ask)
    await p.inbox.close()


async def test_the_next_process_tells_a_withdrawal_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """Over a restart: process 1 handed the 👍 over, process 2 hears it is taken back, process 3, delivered
    both again, tells neither: the withdrawal is the person's last word in the file."""
    p1, ask = await world(monkeypatch)
    await p1.thumb(ask, seq=600)
    assert said(await p1.reactions()) == [("+1", "yes")]
    await p1.inbox.close()
    for want in ([("+1", BACK)], []):
        p = process(monkeypatch)
        await p.inbox.ensure_connected()
        await p.thumb(ask, seq=600)
        await back(p, ask, 601)
        assert said(await p.reactions()) == want and waits(ask)
        await p.inbox.close()


async def test_a_withdrawal_that_only_waited_in_a_queue_is_told_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch) -> None:
    p1, ask = await world(monkeypatch)
    await p1.thumb(ask, seq=600)
    assert said(await p1.reactions()) == [("+1", "yes")]
    await back(p1, ask, 601)
    await p1.queued()
    word = last_word(ask)
    assert word is not None and word.answer == "yes"  # recorded at the hand-over, not before
    await p1.inbox.close()
    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await back(p2, ask, 601)
    assert said(await p2.reactions()) == [("+1", BACK)]
    await p2.inbox.close()


async def test_the_same_thumbs_up_given_again_is_told_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its key is SEEN since the first; the withdrawal between is the person's last word, so it is news."""
    p, ask = await world(monkeypatch)
    got = []
    for seq in (600, 602):
        await p.thumb(ask, seq=seq)
        got += said(await p.reactions())
        assert asks.seen_key(ask, DEMBACA, "+1") in seen_lines() and not waits(ask)
        await back(p, ask, seq + 1)
        got += said(await p.reactions())
        assert waits(ask)
    await p.thumb(ask, seq=604)
    got += said(await p.reactions())
    assert got == [("+1", "yes"), ("+1", BACK)] * 2 + [("+1", "yes")] and not waits(ask)
    assert asks.chosen_answers(ME)[ask] == "go"
    await p.inbox.close()


async def test_a_console_go_after_the_withdrawn_thumbs_up_is_no_repeat(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 8: the port drops a console go after a 👍 as its repeat; not once the 👍 is taken back."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.reactions()
    await back(p, ask, 601)
    await p.reactions()
    await p.console(ask, "go", 700)
    (item,) = await p.reactions()
    assert item["via"] == "console" and item["answer"] == "yes" and not waits(ask)
    await p.inbox.close()


async def test_an_older_yes_does_not_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """👍, 👎, the 👎 taken back: the 👍 still stands in the chat, but the person's last word is that they
    took their answer back. No read brings the 👍 back, and the reminders do not take it for an answer."""
    p, ask = await world(monkeypatch)
    got = []
    for seq, emoji, kind in ((600, "+1", "reaction"), (601, "-1", "reaction"), (602, "-1", "unreaction")):
        await p.thumb(ask, emoji, seq=seq, kind=kind)
        got += said(await p.reactions())
    assert got == [("+1", "yes"), ("-1", "no"), ("-1", BACK)] and waits(ask)
    assert await _read(p, ask, ("+1", int(_when("hu", 600) * 1000))) == []
    assert asks.held_asks(ME) == {ask: False}
    assert (await remind._answered(p.client, ME, ask, "", "dembaca"))[0] is False
    await p.thumb(ask, "+1", seq=600)  # delivered again
    assert await p.reactions() == [] and waits(ask)
    await p.thumb(ask, "white_check_mark", seq=603)
    assert said(await p.reactions()) == [("white_check_mark", "yes")]
    assert not waits(ask) and asks.held_asks(ME) == {}
    await p.inbox.close()


async def test_an_older_signed_go_that_comes_later_does_not_come_back(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await back(p, ask, 601)
    await read(p, ask, 601)
    await p.thumb(ask, seq=602)
    await p.reactions()
    await back(p, ask, 603)
    assert said(await p.reactions()) == [("+1", BACK)]
    assert await _signed_go(p, ask, int(_when("hu", 600) * 1000) - 5000) == [] and waits(ask)
    await p.thumb(ask, seq=604)
    assert said(await p.reactions()) == [("+1", "yes")]
    assert await _signed_go(p, ask, int(_when("hu", 600) * 1000) - 5000) == []  # behind the withdrawal too
    await p.inbox.close()


async def test_a_superseded_answer_taken_back_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """👎, then 👍, then the 👎 goes: the person's last word is the 👍, and it stands."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, "-1", seq=600)
    await p.thumb(ask, "+1", seq=601)
    assert said(await p.reactions()) == [("-1", "no"), ("+1", "yes")]
    await back(p, ask, 602, "-1")
    assert await p.reactions() == [] and not waits(ask) and asks.chosen_answers(ME)[ask] == "go"
    await p.inbox.close()


# --- another answer of the same word stands -----------------------------------------------------

async def test_a_check_mark_beside_the_thumbs_up_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    """While the ✅ stands the 👍's withdrawal is told to nobody; the ✅ taken back too is told."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, "+1", seq=600)
    await p.thumb(ask, "white_check_mark", seq=601)
    assert said(await p.reactions()) == [("+1", "yes"), ("white_check_mark", "yes")]
    await back(p, ask, 602, "+1")
    assert await p.reactions() == [] and not waits(ask)
    await back(p, ask, 603, "white_check_mark")
    assert said(await p.reactions()) == [("white_check_mark", BACK)] and waits(ask)
    await p.inbox.close()


async def test_a_thumbs_up_from_before_a_no_does_not_stand_for_the_check_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    """👍, 👎, ✅, the ✅ taken back: the 👍 is older than the 👎, so nothing of the yes stands."""
    p, ask = await world(monkeypatch)
    for seq, emoji in ((600, "+1"), (601, "-1"), (602, "white_check_mark")):
        await p.thumb(ask, emoji, seq=seq)
    assert len(await p.reactions()) == 3
    await back(p, ask, 603, "white_check_mark")
    assert said(await p.reactions()) == [("white_check_mark", BACK)] and waits(ask)
    await p.inbox.close()


@pytest.mark.parametrize("first", ["the console", "the chat"])
async def test_a_console_go_stands_when_the_chats_thumbs_up_is_taken_back(
        monkeypatch: pytest.MonkeyPatch, first: str) -> None:
    """RT-6.11 step 8: whichever came first, the second is its repeat and told to nobody; the 👍 taken back
    takes nothing of the console's go, neither the answer nor the reaction the reads show for it."""
    p, ask = await world(monkeypatch)
    if first == "the console":
        await p.console(ask, "go", 700)
        await p.thumb(ask, seq=701)
    else:
        await p.thumb(ask, seq=700)
        await p.console(ask, "go", 701)
    assert [i["answer"] for i in await p.reactions()] == ["yes"]
    await back(p, ask, 702)
    assert await p.reactions() == [] and not waits(ask)
    assert [r.emoji_name for r in await p.port.reactions(ask)] == ["+1"]
    await p.inbox.close()


async def test_the_next_process_knows_the_console_go_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    p1, ask = await world(monkeypatch)
    await p1.console(ask, "go", 700)
    await p1.thumb(ask, seq=701)
    await p1.reactions()
    await p1.inbox.close()
    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await back(p2, ask, 702)
    assert await p2.reactions() == [] and not waits(ask)
    await p2.inbox.close()


async def test_after_a_restart_an_unsure_withdrawal_is_told(monkeypatch: pytest.MonkeyPatch) -> None:
    """The 👍 reached the agent, the console's go after it was dropped as its repeat: the next process does
    not know of it. It tells the withdrawal: the safe side is that the approval is gone."""
    p1, ask = await world(monkeypatch)
    await p1.thumb(ask, seq=700)
    await p1.console(ask, "go", 701)
    await p1.reactions()
    await p1.inbox.close()
    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await back(p2, ask, 702)
    assert said(await p2.reactions()) == [("+1", BACK)] and waits(ask)
    await p2.inbox.close()


def _event(ask: str, seq: int, **kw: Any) -> ReactionEvent:
    """What the port tells the inbox of message `seq`, a 👍 or a go: `via`, `signed`, `withdrawn`, `replayed`."""
    at = int(_when("hu", seq) * 1000)
    return ReactionEvent(Reaction(user_id=DEMBACA, post_id=ask, emoji_name="+1", create_at=at), WORK,
                         answer_seq=seq if kw.get("via") else 0, **kw)


@pytest.mark.parametrize("signed", [False, True], ids=["unsigned", "signed"])
@pytest.mark.parametrize("heard", [False, True], ids=["the go queued", "the go heard"])
async def test_a_console_go_between_the_thumbs_up_and_its_withdrawal_stands(
        monkeypatch: pytest.MonkeyPatch, heard: bool, signed: bool) -> None:
    """👍 at 60 heard, the console's go at 61, the 👍 taken back at 62: the go stands, whether the agent has
    it already or it still waits in the inbox's queue; it is told, the withdrawal is not."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=60)
    assert said(await p.reactions()) == [("+1", "yes")]
    await p.inbox._on_reaction(_event(ask, 61, via="console", signed=signed))
    got = await p.reactions() if heard else []
    await p.inbox._on_reaction(_event(ask, 62, withdrawn=True))
    got += await p.reactions()
    assert [(i["via"], i.get("withdrawn"), i.get("signed", False)) for i in got] == [("console", None, signed)]
    word = last_word(ask)
    assert word is not None and (word.answer, word.via) == ("yes", True)
    assert not waits(ask) and asks.chosen_answers(ME)[ask] == "go"
    await p.inbox.close()


@pytest.mark.parametrize("through", ["the port", "the inbox"])
async def test_the_next_process_tells_the_go_and_not_the_withdrawal_after_it(
        monkeypatch: pytest.MonkeyPatch, through: str) -> None:
    """The same over a restart: the 👍 reached the agent before, the go (61) and the withdrawal (62) are
    delivered to the next process one right after the other, replayed: only the go is told."""
    p1, ask = await world(monkeypatch)
    await p1.thumb(ask, seq=60)
    assert said(await p1.reactions()) == [("+1", "yes")]
    await p1.inbox.close()
    p = process(monkeypatch)
    await p.inbox.ensure_connected()
    if through == "the port":
        at = _when("hu", 61)
        await p.console(ask, "go", 61, at=at)
        ref = int(ask.rsplit(":", 1)[1])
        taken = PersonMessage("unreaction", MM_COPY, "dembaca", emoji="+1", ref=ref)
        await p.port._on_person(PersonEvent("home", "dembaca", 62, _when("hu", 62), taken, replayed=True))
    else:
        await p.inbox._on_reaction(_event(ask, 61, via="console", replayed=True))
        await p.inbox._on_reaction(_event(ask, 62, withdrawn=True, replayed=True))
    assert [(i["via"], i["answer"]) for i in await p.reactions()] == [("console", "yes")]
    assert not waits(ask)
    await p.inbox.close()


# --- the answer had not reached the agent -------------------------------------------------------

async def test_a_queued_thumbs_up_goes_with_its_withdrawal(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: nothing took the 👍 yet: the agent hears neither, and the same 👍 given again is told.
    A reminder stopped by the 👍 the chat showed goes on."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.queued()
    remind._write(ME, {}, {ask})
    await back(p, ask, 601)
    await read(p, ask, 601)
    assert await p.reactions() == [] and last_word(ask) is None and seen_lines() == [] and waits(ask)
    assert remind._read(ME)[1] == set()
    await p.thumb(ask, seq=602)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    await p.inbox.close()


async def test_a_queued_yes_after_a_heard_no_goes_and_the_no_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, "-1", seq=600)
    assert said(await p.reactions()) == [("-1", "no")]
    await p.thumb(ask, "+1", seq=601)
    await p.queued()
    await back(p, ask, 602, "+1")
    await read(p, ask, 602)
    assert await p.reactions() == [] and not waits(ask) and asks.chosen_answers(ME)[ask] == "no-go"
    await p.inbox.close()


@pytest.mark.parametrize("heard", [False, True], ids=["the yes queued too", "the yes heard"])
async def test_a_queued_no_after_a_yes_does_not_vanish(monkeypatch: pytest.MonkeyPatch, heard: bool) -> None:
    """A withdrawal only ever takes an approval away: dropping the 👎 with it would leave the older yes
    standing, which the 👎 had taken back. The agent hears both and ends without an answer."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, "+1", seq=600)
    got = said(await p.reactions()) if heard else []
    await p.thumb(ask, "-1", seq=601)
    await back(p, ask, 602, "-1")
    got += said(await p.reactions())
    assert got == [("+1", "yes"), ("-1", "no"), ("-1", BACK)] and waits(ask)
    await p.inbox.close()


async def test_a_taken_but_unacknowledged_thumbs_up_is_followed_by_the_withdrawal(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The pusher took the 👍 (`_out`): it counts as reaching the agent. Given back, the order holds: the
    answer, then the withdrawal."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    taken = await p.inbox.take(timeout_sec=1)
    assert len(taken) == 1
    await back(p, ask, 601)
    await p.queued()
    p.inbox.nack(taken)
    assert said(await p.reactions()) == [("+1", "yes"), ("+1", BACK)] and waits(ask)
    await p.inbox.close()


async def test_a_thumbs_up_given_back_after_its_withdrawal_was_heard_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """The withdrawal went out by wait_for_events while the push of the 👍 was on its way; the push fails and
    gives the 👍 back: it never comes after its withdrawal."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    taken = await p.inbox.take(timeout_sec=1)
    await back(p, ask, 601)
    assert said(await p.reactions()) == [("+1", BACK)]
    p.inbox.nack(taken)
    assert await p.reactions() == [] and waits(ask)
    await p.inbox.close()


async def test_a_waiting_call_that_already_has_the_thumbs_up_hears_the_withdrawal(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Both come in one go while wait_for_events waits: whether its read had the 👍 already or not, the
    agent never ends on a yes the person took back."""
    p, ask = await world(monkeypatch)
    waiting = asyncio.create_task(p.reactions())
    await asyncio.sleep(0.05)
    await p.thumb(ask, seq=600)
    await back(p, ask, 601)
    assert said(await waiting) in ([], [("+1", "yes"), ("+1", BACK)]) and waits(ask)
    await p.inbox.close()


async def test_a_taken_back_thumbs_up_that_is_read_late_is_not_told(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 👍 that never got to the queue (the store was busy, foreigngate._anew) and is taken anew after its
    withdrawal: known as taken back; the same 👍 given after it is told."""
    p, ask = await world(monkeypatch)
    await back(p, ask, 601)
    assert await p.reactions() == []
    at = int(_when("hu", 601) * 1000)
    assert await _read(p, ask, ("+1", at - 10)) == []
    assert await _read(p, ask, ("+1", at + 10)) == ["yes"]
    await p.inbox.close()


# --- told to nobody -----------------------------------------------------------------------------

async def test_a_redelivered_withdrawal_is_told_once(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.reactions()
    got = []
    for _ in range(2):
        await back(p, ask, 601)
        got += said(await p.reactions())
        p.port._keys.drop(("unreaction", "c" * 26, "+1", "dembaca"))
        p.port._keys._at.clear()  # its key forgotten: the same message once more
    assert got == [("+1", BACK)]
    await p.thumb(ask, seq=602)
    await p.reactions()
    p.port._keys._at.clear()
    await back(p, ask, 601)  # the old one again, after the new 👍: older than it
    assert await p.reactions() == [] and not waits(ask)
    await p.inbox.close()


@pytest.mark.parametrize("heard", ["the thumbs up", "the withdrawal too", "nothing"])
async def test_a_second_withdrawal_without_a_reaction_between_changes_nothing(
        monkeypatch: pytest.MonkeyPatch, heard: str) -> None:
    """👍 60, taken back 61, taken back 62 (the backlog hands the port both): told once at most, whatever the
    agent had heard as the second one came, and the last word stays the first withdrawal's."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=60)
    got = [] if heard == "nothing" else said(await p.reactions())
    await p.queued(int(heard == "nothing"))
    await back(p, ask, 61)
    await read(p, ask, 61)
    if heard == "the withdrawal too":
        got += said(await p.reactions())
    p.port._keys._at.clear()  # the port's key of the first one does not hold the second back
    await back(p, ask, 62)
    await read(p, ask, 62)
    got += said(await p.reactions())
    assert got == ([] if heard == "nothing" else [("+1", "yes"), ("+1", BACK)]) and waits(ask)
    word = last_word(ask)
    assert (word and (word.answer, word.at)) == (
        None if heard == "nothing" else (BACK, int(_when("hu", 61) * 1000)))
    await p.thumb(ask, seq=63)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    await p.inbox.close()


async def test_a_remark_taken_back_is_told_to_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.thumb(ask, "eyes", seq=601)
    await p.reactions()
    await back(p, ask, 602, "eyes")
    assert await p.reactions() == [] and not waits(ask)
    await p.inbox.close()


async def test_a_withdrawal_on_a_resolved_ask_or_no_ask_is_told_to_nobody(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.reactions()
    assert asks.resolve(ME, ask)
    await back(p, ask, 601)
    await back(p, "n1:home:4711", 602)  # no ask of this session
    assert await p.reactions() == [] and asks.last_words(ME) == {}
    await p.inbox.close()


async def test_the_servers_own_ask_for_a_held_request_hears_no_withdrawal(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.63 step 7: its answers are the server's, and a withdrawal decides nothing there."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.reactions()
    monkeypatch.setattr(asks, "is_foreign", lambda uid, pid: pid == ask)
    await back(p, ask, 601)
    assert await p.reactions() == [] and not waits(ask)
    await p.inbox.close()


# --- whose withdrawal it is ----------------------------------------------------------------------

async def test_the_other_persons_answer_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two trusted people said yes: one takes theirs back, which is told; the ask stays answered by the
    other. The second one's withdrawal opens it again."""
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    await p.thumb(ask, seq=600)
    await p.thumb(ask, seq=601, anchor="carol")
    assert said(await p.reactions()) == [("+1", "yes")] * 2
    await p.thumb(ask, seq=602, kind="unreaction", anchor="carol")
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and "open again" not in item["withdrawn_hint"] and not waits(ask)
    await back(p, ask, 603)
    (item,) = await p.reactions()
    assert "open again" in item["withdrawn_hint"] and waits(ask)
    await p.inbox.close()


async def test_beside_another_persons_no_the_withdrawn_go_is_no_longer_the_chosen_answer(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: carol's 👎, then dembaca's 👍, then the 👍 taken back: the ask stays answered by carol's no,
    which its record names again."""
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    await p.thumb(ask, "-1", seq=59, anchor="carol")
    await p.thumb(ask, "+1", seq=60)
    assert said(await p.reactions()) == [("-1", "no"), ("+1", "yes")] and asks.chosen_answers(ME)[ask] == "go"
    await back(p, ask, 61)
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == server.WITHDRAWN_OTHER_HINT
    assert not waits(ask) and asks.chosen_answers(ME)[ask] == "no-go"


def approvers(monkeypatch: pytest.MonkeyPatch, p: Proc, **known: bool | None) -> None:
    """Who may approve from now on, by anchor; None: not known just now. Anyone else may."""
    async def may(user: str) -> bool | None:
        return known.get(user.removeprefix("hu:"), True)

    monkeypatch.setattr(p.port, "may_approve", may)
    monkeypatch.setattr(compose.Remembered, "may_approve", lambda self, user: may(user), raising=False)


@pytest.mark.parametrize(("then", "now", "stands"), [
    (False, True, False),   # no approver when it was handed over: it never counted, whatever holds now
    (True, None, True),     # it counted, and nobody can say just now whether they still may
    (True, False, False),   # it counted, but they may approve no more
])
async def test_only_an_answer_that_counted_when_it_was_handed_over_stands(
        monkeypatch: pytest.MonkeyPatch, then: bool, now: bool | None, stands: bool) -> None:
    """RT-6.11 step 3: carol's 👍, then dembaca's, then dembaca takes theirs back: the ask stays answered only by
    an answer of carol's that approved something when the agent got it."""
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    approvers(monkeypatch, p, carol=then)
    await p.thumb(ask, seq=60, anchor="carol")
    assert ("not_approver" in (await p.reactions())[0]) is not then
    approvers(monkeypatch, p, carol=now)
    await p.thumb(ask, seq=61)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    await back(p, ask, 62)
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == (server.WITHDRAWN_OTHER_HINT if stands else server.WITHDRAWN_HINT)
    assert waits(ask) is not stands
    await p.inbox.close()


async def test_an_expired_answer_of_another_person_does_not_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    real = asks.expired
    monkeypatch.setattr(asks, "expired", lambda *a, **kw: True)
    await p.thumb(ask, seq=60, anchor="carol")
    assert (await p.reactions())[0]["expired"] is True
    monkeypatch.setattr(asks, "expired", real)
    await p.thumb(ask, seq=61)
    await p.reactions()
    await back(p, ask, 62)
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == server.WITHDRAWN_HINT and waits(ask)
    await p.inbox.close()


async def test_a_yes_beside_another_persons_withdrawn_no_is_the_chosen_answer_again(
        monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    await p.thumb(ask, "+1", seq=60, anchor="carol")
    await p.thumb(ask, "-1", seq=61)
    assert len(await p.reactions()) == 2 and asks.chosen_answers(ME)[ask] == "no-go"
    await back(p, ask, 62, "-1")
    assert (await p.reactions())[0]["withdrawn_hint"] == server.WITHDRAWN_OTHER_HINT
    assert not waits(ask) and asks.chosen_answers(ME)[ask] == "go"
    await p.inbox.close()


@pytest.mark.parametrize("emoji", ["+1", "-1"])
async def test_an_answer_heard_before_the_last_words_were_kept_can_be_taken_back(monkeypatch: pytest.MonkeyPatch,
                                                                                 emoji: str) -> None:
    """RT-6.11 step 3: the ask is open since before 0.133.0: only the SEEN key says the answer reached the agent."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, emoji, seq=60)
    await p.reactions()
    await p.inbox.close()
    path = asks._path(ME)
    path.write_text("".join(x for x in path.read_text().splitlines(True) if not x.startswith(("LAST=", "COUNTED="))))
    assert last_word(ask) is None and not waits(ask)
    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await back(p2, ask, 61, emoji)
    assert said(await p2.reactions()) == [(emoji, BACK)] and waits(ask)
    await p2.inbox.close()


async def test_what_was_taken_back_on_a_settled_ask_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    asks.add(ME, OTHER_ASK, "dembaca")
    p.inbox._note_back(asks.seen_key(OTHER_ASK, DEMBACA, "+1"), 5)
    p.inbox._note_back(asks.seen_key(ask, DEMBACA, "+1"), 6)
    assert len(p.inbox._taken_back) == 2
    asks.resolve(ME, OTHER_ASK)
    p.inbox._note_back(asks.seen_key(ask, DEMBACA, "-1"), 7)
    assert set(p.inbox._taken_back) == {asks.seen_key(ask, DEMBACA, "+1"), asks.seen_key(ask, DEMBACA, "-1")}
    await p.inbox.close()


def test_a_counted_answer_is_kept_until_another_word_of_its_person() -> None:
    """takenback.counted: an older or a same uncounted one changes nothing, another answer ends it."""
    asks.add(ME, MM_ASK, "dembaca")

    def kept() -> list[tuple[str, int]]:
        return [(w.answer, w.at) for w in asks.last_words(ME, asks.COUNTED).values()]

    for word, counts, want in [(asks.Word("yes", 10), True, [("yes", 10)]),
                               (asks.Word("no", 5), True, [("yes", 10)]),
                               (asks.Word("yes", 12), False, [("yes", 10)]),
                               (asks.Word("no", 14), False, []),
                               (asks.Word("no", 16), True, [("no", 16)])]:
        takenback.counted(ME, MM_ASK, DEMBACA, word, counts)
        assert kept() == want
    assert takenback.standing(ME, MM_ASK, CAROL).keys() == {DEMBACA}
    assert takenback.standing(ME, MM_ASK, DEMBACA) == {} and kept() == []


async def test_an_untrusted_persons_withdrawal_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """It goes the way their reaction went (RT-6.16): information, gated where people are trusted, no approval
    of anyone else taken back."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.thumb(ask, seq=601, anchor="mallory")
    first = await p.reactions()
    assert sorted(i["from_trusted_human"] for i in first) == [False, True]
    await p.thumb(ask, seq=602, kind="unreaction", anchor="mallory")
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and item["from_trusted_human"] is False
    assert bool(item.get("gated")) is any(i.get("gated") for i in first)
    assert "open again" not in item["withdrawn_hint"] and not waits(ask)
    await p.inbox.close()


async def test_a_person_without_an_approver_record_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.reactions()

    async def no(_user: str) -> bool:
        return False

    monkeypatch.setattr(p.port, "may_approve", no)
    monkeypatch.setattr(compose.Remembered, "may_approve", lambda self, user: no(user), raising=False)
    await back(p, ask, 601)
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and item["not_approver"] is True and not waits(ask)
    await p.inbox.close()


# --- the listener's paths -------------------------------------------------------------------------

async def test_a_withdrawal_wakes_the_listener_until_it_is_handed_over(
        listener: tuple[Proc, httpx.AsyncClient, int]) -> None:  # noqa: F811
    """RT-6.11 step 4, RT-6.2 step 4: the inbox's queue counts it (`/v1/wake`); the reads show nothing."""
    p, http, started = listener
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.thumb(ask, seq=600)
    await p.reactions()
    assert not (await _wake(http, started))["wake"]
    await back(p, ask, 601)
    await p.queued()
    woke = await _wake(http, started)
    assert woke["wake"] and woke["count"] == 1, woke
    assert said(await p.reactions()) == [("+1", BACK)]
    assert await _fresh(http) == 0 and not (await _wake(http, started))["wake"]


# --- a host that pins keys (RT-6.52, RT-6.56) -----------------------------------------------------

async def _chat_back(w: World, emoji: str = "+1") -> None:
    w._seq += 1
    await w.port._on_person(PersonEvent("home", "dembaca", w._seq, time.time(),
                                        PersonMessage("unreaction", "q" * 26, "dembaca", emoji=emoji, ref=SEQ)))


async def test_an_unsigned_thumbs_up_taken_back_on_a_pinned_host(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The 👍 approved nothing; taken back it is told, carries no `unsigned`, and the note that asks the
    person to sign in the console (RT-6.11 step 11) goes. A signed go after it counts."""
    w = await _signed_world(monkeypatch, tmp_path)
    askhint.BOOK.clear()
    try:
        await w.inbox.ensure_connected()
        await w.chat("+1")
        (item,) = await _handed(w)
        assert item["unsigned"] is True and [h.ask for h in askhint.BOOK.items()] == [ASK_ID]
        await _chat_back(w)
        (item,) = await _handed(w)
        assert item["withdrawn"] is True and answer_marks(item) == []
        assert askhint.BOOK.items() == [] and waits(ASK_ID)
        card, env = signed_approval(w)
        await signed_send(w, "go", card, env)
        (item,) = await _handed(w)
        assert item["signed"] is True and not waits(ASK_ID)
    finally:
        askhint.BOOK.clear()
        await w.inbox.close()


async def test_a_signed_go_stays_when_the_chats_thumbs_up_is_taken_back(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """👍 in the chat, the signed go in the console, the 👍 taken back: the signed go stands."""
    w = await _signed_world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        await w.chat("+1")
        card, env = signed_approval(w)
        await signed_send(w, "go", card, env)
        assert [i.get("signed") for i in await _handed(w)] == [None, True]
        await _chat_back(w)
        assert await _handed(w) == [] and ASK_ID not in [a[0] for a in asks.waiting(ME)]
        word = last_word(ASK_ID)
        assert word is not None and word.signed and word.via
    finally:
        await w.inbox.close()


# --- the asks file --------------------------------------------------------------------------------

def test_the_file_keeps_a_withdrawal_as_the_last_word() -> None:
    """`LAST=<ask> <person> <ms> 0 0 <since> withdrawn`: read back whole, news for any later answer, known for
    an older one, a signed one included."""
    asks.add(ME, MM_ASK, "dembaca", MM_ASK)
    asks.handed(ME, "k", MM_ASK, DEMBACA, asks.Word("yes", 1000))
    asks.handed(ME, "", MM_ASK, DEMBACA, asks.Word("withdrawn", 2000))
    last = last_word(MM_ASK)
    assert last == asks.Word("withdrawn", 2000, since=1000)
    assert asks.is_news(last, asks.Word("yes", 3000), True)
    assert not asks.is_news(last, asks.Word("yes", 1500, signed=True, via=True), False)
    assert not asks.is_news(last, asks.Word("withdrawn", 2000), True)


def test_an_ask_reopened_loses_its_answer_and_no_other_does() -> None:
    other = "b" * 26
    for ask in (MM_ASK, other):
        asks.add(ME, ask, "dembaca", ask, answers=["go", "no-go"], at=now_ms() / 1000)
        assert asks.answered(ME, ask, chosen="go") is not None
    takenback.reopened(ME, MM_ASK)
    takenback.reopened(ME, "c" * 26)  # no open ask: nothing
    assert waits(MM_ASK) and not waits(other) and asks.chosen_answers(ME) == {other: "go"}
    assert asks.answered(ME, MM_ASK, chosen="no-go") is not None and asks.chosen_answers(ME)[MM_ASK] == "no-go"
