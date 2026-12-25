"""A reaction to an open ask is handed to the agent once, also by the next server process
(RT-6.11 step 3: "A delivered reaction is recorded as `SEEN`", and step 4 for the listener).

What remembers it across processes is the SEEN line of the asks file, `<ask id>:<person>:<emoji>`,
a console answer's with `@<its stream sequence>` behind it (step 8). The ask's id is taken whole:
a NATS ask's, `n1:<channel>:<seq>`, holds colons itself, and a key cut at its first colon named
`n1`, no open ask, so no SEEN line was ever written for a NATS ask.

The processes of a test share the test's state directory (the asks file, the read marks) under one
state key; each is a new NatsPort (its own memory) with a new inbox.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fakes import WORK, FakeChat, FakeEvents, read_frames
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ALICE, ME
from test_planb_gate5_replay import History
from test_planb_piece6 import HUMAN, MM_COPY, P, _att, _person, _world
from test_signed_approval_answer import _approval as signed_approval
from test_signed_approval_answer import _send as signed_send
from test_signed_approval_answer import _world as signed_world

from choirbus import asks, compose, hookapi, identity, ownpost, server, session_file, stall, stats, watermark
from choirbus.model import Post
from choirbus.nats_port import NatsEvents, NatsPort, _since_from_read_mark, parse_post_id, person_id
from choirbus.natsbus import (
    AnswerEvent,
    ConsoleAnswer,
    Event,
    Message,
    PersonMessage,
    ask_card_sha256,
    decode_ask_record,
    encode_ask_record,
)
from choirbus.websocket_inbox import WebSocketInbox

NATS_LANE = f"{WORK}{watermark.NATS_LANE}"
def now_ms() -> int:
    return int(time.time() * 1000)


MM_ASK = "a" * 26  # an ask with a Mattermost post id
DEMBACA = person_id("dembaca")  # `hu:dembaca`: a person's id over NATS holds a colon too


def seen_lines(uid: str = ME) -> list[str]:
    """The SEEN keys as the file holds them, in its own form `SEEN=<key>` (older hosts read it)."""
    try:
        lines = (session_file.state_dir() / f"asks-{session_file.state_key(uid)}.env").read_text().splitlines()
    except OSError:
        return []
    return sorted(line.removeprefix("SEEN=") for line in lines if line.startswith("SEEN="))


# --- the asks file (asks.mark_seen, asks.was_seen, asks._write) ---------------------------------------

@pytest.mark.parametrize("ask", [MM_ASK, "n1:home:104", "n1:proj-vtpm:7"])
@pytest.mark.parametrize("who", [HUMAN, DEMBACA])
@pytest.mark.parametrize("tail", ["", "@512"])
def test_a_seen_key_of_an_open_ask_is_kept_until_the_ask_is_resolved(ask: str, who: str, tail: str) -> None:
    """RT-6.11 step 3, for both forms of an ask's id, a person's id of either form and a console
    answer's key: written, read back, kept by every later write of the file, gone with the ask."""
    key = asks.seen_key(ask, who, "+1") + tail
    asks.add(ME, ask, "dembaca", ask, title="Merge #42?")
    assert not asks.was_seen(ME, key)
    asks.mark_seen(ME, key)
    assert asks.was_seen(ME, key) and seen_lines() == [key]
    # every other writer of the file reads the keys and writes them back (asks._write)
    asks.add(ME, "n1:home:900", "dembaca", "n1:home:900", title="another ask")
    assert asks.answered(ME, ask) is not None
    asks.mark_seen(ME, key)  # again: one line
    assert asks.was_seen(ME, key) and seen_lines() == [key]
    assert asks.resolve(ME, ask)
    assert not asks.was_seen(ME, key) and seen_lines() == []  # no line outlives its ask
    assert asks.open_asks(ME) == ["n1:home:900"]


def test_an_asks_id_that_begins_another_takes_none_of_its_keys() -> None:
    """RT-6.11 step 3: `n1:home:10` is open; the key of `n1:home:104` starts with its id, but
    not with its id and the `:` before the person: it is no key of an open ask."""
    short, long = "n1:home:10", "n1:home:104"
    theirs = asks.seen_key(long, DEMBACA, "+1")
    asks.add(ME, short, "dembaca", short, title="ten")
    asks.mark_seen(ME, theirs)
    assert not asks.was_seen(ME, theirs) and seen_lines() == []
    # both open: each ask's keys go with that ask alone, whichever is resolved first
    asks.add(ME, long, "dembaca", long, title="a hundred and four")
    mine = asks.seen_key(short, DEMBACA, "+1")
    asks.mark_seen(ME, theirs)
    asks.mark_seen(ME, mine)
    assert seen_lines() == sorted([mine, theirs])
    assert asks.resolve(ME, long)
    assert seen_lines() == [mine] and asks.was_seen(ME, mine) and not asks.was_seen(ME, theirs)
    asks.add(ME, long, "dembaca", long, title="a hundred and four")
    asks.mark_seen(ME, theirs)
    assert asks.resolve(ME, short)
    assert seen_lines() == [theirs]


def test_a_key_of_no_open_ask_is_not_written_and_a_stale_line_goes_at_the_next_write() -> None:
    """As before for a Mattermost id: a reaction on a post that is no open ask leaves no line,
    and a line whose ask is gone (an older file) is dropped when the file is next written."""
    asks.add(ME, MM_ASK, "dembaca", MM_ASK)
    for key in (asks.seen_key("o" * 26, HUMAN, "+1"), asks.seen_key("n1:home:5", DEMBACA, "+1"), "n1", MM_ASK, ""):
        asks.mark_seen(ME, key)
        assert seen_lines() == []
    path = session_file.state_dir() / f"asks-{session_file.state_key(ME)}.env"
    kept, stale = asks.seen_key(MM_ASK, HUMAN, "+1"), asks.seen_key("n1:home:5", DEMBACA, "+1")
    path.write_text(path.read_text() + f"SEEN={stale}\nSEEN={kept}\n")
    assert asks.was_seen(ME, kept)
    asks.add(ME, "n1:home:6", "dembaca", "n1:home:6")
    assert seen_lines() == [kept]


def test_the_listeners_question_takes_a_console_answer_as_its_reaction() -> None:
    """RT-6.11 steps 4 and 8: the reads show a console answer as the person's reaction, its SEEN
    key ends `@<seq>`; `was_handed` finds it under the reaction's key, and no other key."""
    ask = "n1:home:104"
    asks.add(ME, ask, "dembaca", ask)
    go = asks.seen_key(ask, DEMBACA, "+1")
    assert not asks.was_handed(ME, go)
    asks.mark_seen(ME, f"{go}@512")
    assert asks.was_handed(ME, go) and not asks.was_seen(ME, go)
    assert not asks.was_handed(ME, asks.seen_key(ask, DEMBACA, "-1"))
    assert not asks.was_handed(ME, asks.seen_key(ask, DEMBACA, "+"))  # a key is no prefix of another
    assert not asks.was_handed(ME, asks.seen_key(ask, person_id("erin"), "+1"))
    asks.mark_seen(ME, asks.seen_key(ask, person_id("erin"), "+1"))
    assert asks.was_handed(ME, asks.seen_key(ask, person_id("erin"), "+1"))


# --- processes over one state directory, the real NatsPort ------------------------------------------

class Proc:
    port: NatsPort
    fake: Any
    client: Any
    inbox: WebSocketInbox

    async def items(self, sec: float = 0.4) -> list[dict[str, Any]]:
        """What wait_for_events hands to the agent until nothing comes, as the tool's items."""
        out: list[dict[str, Any]] = []
        while got := await self.inbox.wait_for_events(timeout_sec=sec, max_events=10):
            out += await server._event_items(got)
        return out

    async def reactions(self) -> list[dict[str, Any]]:
        return [i for i in await self.items() if i["kind"] == "reaction"]

    async def queued(self, n: int = 1) -> None:
        """The reader took what the source held: `n` events wait in the inbox's queue."""
        for _ in range(200):
            if self.inbox._queue.qsize() >= n:
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"{self.inbox._queue.qsize()} event(s) queued, not {n}")

    async def thumb(self, ask: str, emoji: str = "+1", *, anchor: str = "dembaca", seq: int = 0) -> None:
        """The bridge's event of a person's reaction on the ask's copy (RT-6.42 step 7), as the
        people's consumer delivers it: the first time, or once more to a later process."""
        ref = parse_post_id(ask)[1]  # type: ignore[index]
        await self.port._on_person(_person(seq or ref + 1, PersonMessage("reaction", MM_COPY, anchor, emoji=emoji,
                                                                         ref=ref), anchor=anchor))

    async def console(self, ask: str, choice: str, seq: int) -> None:
        """A person's answer from the operator console (RT-6.11 step 8), with the card's hash a
        console computes from the session's record, as the people's consumer delivers it."""
        body = encode_ask_record(self.port._asks(), int(time.time()), home="home")
        (shown,) = [a for a in decode_ask_record(body, home="home").asks if a.mm == ask]
        n = parse_post_id(ask)[1]  # type: ignore[index]
        await self.port._on_console_answer(AnswerEvent("home", "dembaca", seq, time.time(),
                                                       ConsoleAnswer(n, choice, ask_card_sha256(shown))))


def process(monkeypatch: pytest.MonkeyPatch, history: History | None = None) -> Proc:
    """One server process of the session (no bot, ADR-032): its bus up, its inbox not yet open,
    server.py's wiring of the open asks."""
    port, _inner, fake = _world(monkeypatch)
    port._people_ids["home"] = WORK
    port._history = history or History([])  # type: ignore[method-assign]
    stats.set_user(ME)
    port.ask_source = server._open_asks  # server.wire_nats
    client = compose.Remembered(port)  # type: ignore[arg-type]
    inbox = WebSocketInbox(client=client, watched_channel_ids={WORK},  # type: ignore[arg-type]
                           source=NatsEvents(port))
    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_inbox", inbox)
    p = Proc()
    p.port, p.fake, p.client, p.inbox = port, fake, client, inbox
    assert identity.key_now(port) == ME
    return p


async def ask_over_nats() -> str:
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42 into main",
                                            human="dembaca", answers=["go", "no-go"]))
    assert parse_post_id(str(out["ask"])) is not None, out
    return str(out["ask"])


async def test_a_thumbs_up_on_a_nats_ask_is_not_handed_over_again_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: handed over in process 1 and recorded, so the same event delivered to
    process 2 (the people's consumer, kept or replayed) reaches the agent no second time."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    key = asks.seen_key(ask, DEMBACA, "+1")
    await p1.inbox.ensure_connected()
    await p1.thumb(ask)
    (item,) = await p1.reactions()
    assert item["ask"] == ask and item["answer"] == "yes" and item["from_trusted_human"] is True
    assert asks.was_seen(ME, key) and seen_lines() == [key]
    await p1.thumb(ask)  # the same process: its own memory, as before
    assert await p1.reactions() == []
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await p2.thumb(ask)
    assert await p2.reactions() == []
    assert ask in asks.open_asks(ME) and seen_lines() == [key]
    await p2.inbox.close()


async def test_a_changed_answer_and_a_second_persons_arrive_and_resolve_ask_drops_their_lines(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: SEEN names the person and the emoji, so the same person's 👎 after their
    👍 and another person's 👍 are other reactions and are handed over, each once; resolve_ask
    takes the ask's lines out of the file."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    await p1.inbox.ensure_connected()
    await p1.thumb(ask)
    assert [i["answer"] for i in await p1.reactions()] == ["yes"]
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await p2.thumb(ask)  # known
    await p2.thumb(ask, "-1", seq=600)  # the same person changes their answer
    await p2.thumb(ask, anchor="erin", seq=601)  # a second person
    got = await p2.reactions()
    # a reaction's event carries its SEEN key as its id
    assert [(i["post"]["id"], i["answer"]) for i in got] == [
        (asks.seen_key(ask, DEMBACA, "-1"), "no"), (asks.seen_key(ask, person_id("erin"), "+1"), "yes")]
    assert got[0]["from_trusted_human"] is True and not got[1].get("from_trusted_human")
    keys = sorted(asks.seen_key(ask, who, emoji) for who, emoji in
                  ((DEMBACA, "+1"), (DEMBACA, "-1"), (person_id("erin"), "+1")))
    assert seen_lines() == keys
    await p2.inbox.close()

    p3 = process(monkeypatch)
    await p3.inbox.ensure_connected()
    await p3.thumb(ask)
    await p3.thumb(ask, "-1", seq=600)
    await p3.thumb(ask, anchor="erin", seq=601)
    assert await p3.reactions() == []
    out = json.loads(await server.resolve_ask(ask, note="merged"))
    assert out.get("resolved") == ask or "error" not in out, out
    assert ask not in asks.open_asks(ME) and seen_lines() == []
    await p3.inbox.close()


async def test_a_console_answer_is_not_handed_over_again_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 8: a console answer is keyed by its stream sequence (`…@<seq>`); the same
    message delivered to the next process is known, a later one (the person's change back to an
    earlier answer, another sequence) is told."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    await p1.inbox.ensure_connected()
    await p1.console(ask, "go", 700)
    (item,) = await p1.reactions()
    assert item["via"] == "console" and item["answer"] == "yes" and item["from_trusted_human"] is True
    key = f"{asks.seen_key(ask, DEMBACA, '+1')}@700"
    assert asks.was_seen(ME, key) and seen_lines() == [key]
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await p2.console(ask, "go", 700)
    assert await p2.reactions() == []
    await p2.console(ask, "no", 701)
    await p2.console(ask, "go", 702)
    assert [(i["via"], i["answer"]) for i in await p2.reactions()] == [("console", "no"), ("console", "yes")]
    assert asks.resolve(ME, ask) and seen_lines() == []
    await p2.inbox.close()


# --- a console answer the reads show as its person's reaction (the backfill's read) ----------------

async def test_a_console_answer_handed_over_is_not_read_again_as_a_thumbs_up_at_a_reconnect(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 steps 3 and 8: the port keeps a console answer for the reads as its person's
    reaction, with no `via` and no sequence. The backfill of a reconnect reads the open asks'
    reactions: the answer handed over under `…@<seq>` is no new 👍."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.console(ask, "go", 700)
    (item,) = await p.reactions()
    assert item["via"] == "console"
    assert [r.emoji_name for r in await p.port.reactions(ask)] == ["+1"]  # what the backfill reads
    await p.inbox._backfill()  # the source came back
    assert await p.reactions() == []
    assert seen_lines() == [f"{asks.seen_key(ask, DEMBACA, '+1')}@700"]
    await p.inbox.close()


async def test_a_console_answer_still_in_the_queue_is_not_read_again_as_a_thumbs_up_at_a_reconnect(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The same before the agent collected it: one event, the console's, not a second plain 👍."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.console(ask, "go", 700)
    await p.queued()
    await p.inbox._backfill()
    (item,) = await p.reactions()
    assert item["via"] == "console" and item["answer"] == "yes"
    await p.inbox._backfill()
    assert await p.reactions() == []
    await p.inbox.close()


@pytest.mark.parametrize("collected", [True, False], ids=["handed over by process 1", "never collected"])
async def test_a_replayed_console_answer_is_not_read_again_as_a_thumbs_up_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch, collected: bool) -> None:
    """The next process: the ask and the console answer are replayed into its port before its
    inbox opens, and only then the backfill reads the ask's reactions. Handed over before, the
    answer comes no more; never collected, it comes once, as the console's: where the read was
    queued before the reader took the answer from the source, the answer takes its place."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    own = p1.port._posts["home"][seq]
    await p1.inbox.ensure_connected()
    await p1.console(ask, "go", 700)
    if collected:
        assert len(await p1.reactions()) == 1
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.port._on_event(Event("home", ME, seq, own.create_at / 1000, Message("post", own.message)))
    await p2.console(ask, "go", 700)
    assert [r.emoji_name for r in await p2.port.reactions(ask)] == ["+1"]
    await p2.inbox.ensure_connected()
    got = await p2.reactions()
    assert [(i.get("via"), i["answer"]) for i in got] == ([] if collected else [("console", "yes")])
    await p2.inbox._backfill()
    assert await p2.reactions() == []
    assert seen_lines() == [f"{asks.seen_key(ask, DEMBACA, '+1')}@700"]
    await p2.inbox.close()


async def test_a_console_answer_that_comes_after_its_read_was_handed_over_is_no_second_answer(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The read first and already handed over, as a plain 👍 (the pusher took it before the
    reader had the answer): the unsigned console answer behind it is that answer, not a second
    one, and both keys are SEEN, so the next process, delivered the answer again, knows it."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    own = p1.port._posts["home"][seq]
    plain = asks.seen_key(ask, DEMBACA, "+1")
    await p1.inbox.ensure_connected()
    p1.port._keep_reaction("home", seq, "+1", DEMBACA, now_ms())  # the reads show it, the source still holds it
    await p1.inbox._backfill()
    (item,) = await p1.reactions()
    assert "via" not in item and item["answer"] == "yes"
    await p1.console(ask, "go", 700)
    assert await p1.reactions() == []
    assert seen_lines() == [plain, f"{plain}@700"]
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.port._on_event(Event("home", ME, seq, own.create_at / 1000, Message("post", own.message)))
    await p2.console(ask, "go", 700)
    await p2.inbox.ensure_connected()
    assert await p2.reactions() == []
    await p2.inbox.close()


async def test_a_thumbs_up_given_while_nobody_listened_is_still_read_by_the_backfill(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The chat's own 👍 keeps its way: read from the ask's reactions at the backfill, once; and
    a console answer of another emoji or person hides none."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.console(ask, "no", 700)
    assert [i["answer"] for i in await p.reactions()] == ["no"]
    ref = parse_post_id(ask)[1]  # type: ignore[index]
    p.port._keep_reaction("home", ref, "+1", person_id("erin"), now_ms())  # in the reads, never told
    await p.inbox._backfill()
    got = await p.reactions()
    assert [i["post"]["id"] for i in got] == [asks.seen_key(ask, person_id("erin"), "+1")]
    await p.inbox._backfill()
    assert await p.reactions() == []
    await p.inbox.close()


class _Chat(FakeChat):
    def __init__(self) -> None:
        super().__init__(uid=ME, username="agent-me", trusted={HUMAN: "dembaca"}, names={HUMAN: "dembaca"},
                         channel="proj-vtpm", post_id=MM_ASK)


def _mm_inbox(client: _Chat) -> WebSocketInbox:
    inbox = WebSocketInbox(client=client, watched_channel_ids={"c1"}, source=FakeEvents())  # type: ignore[arg-type]
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    return inbox


def _reaction_frame(emoji: str, user: str = HUMAN) -> dict[str, Any]:
    return {"event": "reaction_added", "broadcast": {"channel_id": "c1"},
            "data": {"reaction": json.dumps({"user_id": user, "post_id": MM_ASK, "emoji_name": emoji,
                                             "create_at": 1})}}


async def test_a_thumbs_up_on_an_ask_with_a_mattermost_id_is_not_handed_over_again_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3, the regression: an ask whose id holds no colon was recorded before and is
    still; a second inbox over the same state hands the reaction over no second time, a 👎 once."""
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    client = _Chat()
    monkeypatch.setattr(server, "_get_client", lambda: client)
    asks.add(ME, MM_ASK)
    one = _mm_inbox(client)
    await read_frames(one, _reaction_frame("+1"))
    (e,) = await one.wait_for_events(timeout_sec=1)
    assert e.kind == "reaction" and seen_lines() == [asks.seen_key(MM_ASK, HUMAN, "+1")]

    two = _mm_inbox(client)
    await read_frames(two, _reaction_frame("+1"))
    assert await two.wait_for_events(timeout_sec=0.3) == []
    await read_frames(two, _reaction_frame("-1"))
    (e,) = await two.wait_for_events(timeout_sec=1)
    assert e.raw["emoji"] == "-1"
    assert asks.resolve(ME, MM_ASK) and seen_lines() == []


# --- the lab's path: the ask replayed past the read mark, the 👍 in the bridge's history -----------

async def first(monkeypatch: pytest.MonkeyPatch, history: History) -> Proc:
    """Process 1: announced (a HELLO), an agent's mention handed over, three own posts."""
    p = process(monkeypatch, history)
    ownpost.record(ME, WORK, Post(id="n1:home:5", channel_id=WORK, user_id=ME,
                                  create_at=now_ms() - 3_600_000, message="HELLO · agent-me"))
    await p.inbox.ensure_connected()
    await p.port._on_event(Event("home", ALICE, 50, time.time() - 60, Message("post", f"@{ME} please look")))
    assert [i["post"]["id"] for i in await p.items()] == ["n1:home:50"]
    for n in range(3):
        post = await p.client.post(f"status {n}", channel_id=WORK)
        await server._posted(p.client, post)  # as post_message does
    return p


async def replay(old: Proc, new: Proc) -> list[int]:
    """The channel consumer made anew after the read mark's cursor (RT-6.35 step 3): process 1's
    home posts past it, into the new process's port."""
    since = _since_from_read_mark(ME, {"home"}).get("home", (0, 0))[0]
    assert since, "no cursor: the consumer would start at the stream's next message"
    seqs = []
    for seq, post in sorted(old.port._posts["home"].items()):
        if seq > since:
            sender = ME if post.user_id == ME else ALICE
            await new.port._on_event(Event("home", sender, seq, post.create_at / 1000, Message("post", post.message)))
            seqs.append(seq)
    return seqs


def copy_raw(ask: str, at_ms: int, reactions: list[dict[str, Any]]) -> dict[str, Any]:
    """The bridge's copy of the ask in Mattermost as its history answers it, with its reactions."""
    return {"id": MM_COPY, "channel_id": WORK, "user_id": ME, "root_id": "", "type": "",
            "message": "ask: Merge #42?", "create_at": at_ms, "anchor": "", "bot": True,
            "props": {f"{P}nats_id": ask, f"{P}a2a_kind": "ask"}, "metadata": {"reactions": reactions}}


async def test_a_thumbs_up_read_from_the_history_at_the_start_comes_once_however_often_the_ask_is_replayed(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3 on the path of a restart (RT-6.35 step 3): `ask_human` moves no read mark,
    so the open ask lies past it and every new process replays it and reads the bridge's history,
    which shows the 👍 on the ask's copy. The process that first reads it hands it over; the one
    after it does not (it came again as `answer: yes`, `from_trusted_human`, not `expired`)."""
    history = History([])
    p1 = await first(monkeypatch, history)
    before = now_ms() - 5
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    at = now_ms() + 50
    thumb = {"emoji_name": "+1", "create_at": at, "anchor": "dembaca", "user_id": HUMAN}
    # an older person's post of the day stands before the ask: the ask stays past the mark
    history.posts += [{"id": "m" * 26, "channel_id": WORK, "user_id": HUMAN, "create_at": before,
                       "message": "a remark", "anchor": "dembaca", "root_id": ""},
                      copy_raw(ask, at - 40, [thumb])]
    assert await ownpost.bye(p1.client, ME) == "BYE posted"
    await p1.inbox.close()

    time.sleep(0.02)
    p2 = process(monkeypatch, history)
    assert seq in await replay(p1, p2)
    (item,) = await p2.reactions()
    assert item["ask"] == ask and item["answer"] == "yes" and item["from_trusted_human"] is True
    assert asks.was_seen(ME, asks.seen_key(ask, DEMBACA, "+1"))
    await p2.inbox.close()

    time.sleep(0.02)
    p3 = process(monkeypatch, history)
    assert seq in await replay(p1, p3)  # the ask is replayed again ...
    assert await p3.reactions() == []  # ... and its 👍 is known
    assert ask in asks.open_asks(ME)
    await p3.inbox.close()


# --- the listener's question (GET /v1/ask-reactions, GET /v1/wake) ---------------------------------

@pytest.fixture
async def listener(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[tuple[Proc, httpx.AsyncClient, int]]:
    """A process with its hook API, as the background listener asks it: its last own post a
    HELLO in a project channel (the listen gates), a listen window of ten minutes."""
    hookapi._own_cache.clear()
    p = process(monkeypatch)
    p.port._project_name = "proj"
    p.fake.attestations[ME] = _att()
    ownpost.record(ME, WORK, Post(id="n1:home:5", channel_id=WORK, user_id=ME,
                                  create_at=now_ms() - 3_600_000, message="HELLO · agent-me"))
    monkeypatch.setattr(stall, "waiting", lambda: False)

    async def get() -> Any:
        return p.client

    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    async with httpx.AsyncClient(base_url=api.endpoint, timeout=10,
                                 headers={"Authorization": f"Bearer {api.key}"}) as http:
        yield p, http, now_ms()
    await api.close()
    await p.inbox.close()


async def _fresh(http: httpx.AsyncClient) -> int:
    r = await http.get("/v1/ask-reactions")
    assert r.status_code == 200, r.text
    return int(r.json()["fresh"])


async def _wake(http: httpx.AsyncClient, started: int) -> dict[str, Any]:
    r = await http.get(f"/v1/wake?since={started}&until={started // 1000 + 600}")
    assert r.status_code == 200, r.text
    return dict(r.json())


@pytest.mark.parametrize("how", ["a 👍 in the chat", "a go from the console"])
async def test_a_reaction_handed_over_wakes_the_listener_no_more(
        listener: tuple[Proc, httpx.AsyncClient, int], how: str) -> None:
    """RT-6.11 step 4: the listener asks about the open asks every poll and wakes for a reaction
    that is not SEEN. One on a NATS ask was never SEEN, so `/v1/ask-reactions` counted it and
    `/v1/wake` said `reaction` at every poll until the ask was resolved; and a console answer's
    key (`…@<seq>`) is not the key of the reaction the reads show it as."""
    p, http, started = listener
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    assert await _fresh(http) == 0
    if how.startswith("a go"):
        await p.console(ask, "go", 700)
    else:
        await p.thumb(ask)
    assert [r.user_id for r in await p.port.reactions(ask)] == [DEMBACA]
    assert await _fresh(http) == 1  # not handed over yet: the listener wakes the agent for it
    assert (await _wake(http, started))["wake"]
    (item,) = await p.reactions()  # the agent collects it
    assert item["answer"] == "yes"
    assert await _fresh(http) == 0
    assert not (await _wake(http, started))["wake"]
    # the same person's 👎 after it is a new one
    await p.thumb(ask, "-1", seq=601)
    assert await _fresh(http) == 1
    assert [i["answer"] for i in await p.reactions()] == ["no"] and await _fresh(http) == 0


# --- a signed console answer (RT-6.56) beside the chat's 👍 -----------------------------------------

async def _signed_world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    """A host that pins keys with an open `effect` ask (test_signed_approval_answer), the ask's
    own post in the port's memory, so the reads show its reactions, and the listen gates open."""
    hookapi._own_cache.clear()
    w = signed_world(monkeypatch, tmp_path)
    (ask,) = server._open_asks()
    await w.port._on_event(Event("home", ME, SEQ, ask.asked, Message("post", "ask: Merge PR 118?")))
    w.port._project_name = "proj"
    ownpost.record(ME, WORK, Post(id="n1:home:5", channel_id=WORK, user_id=ME,
                                  create_at=now_ms() - 3_600_000, message="HELLO · agent-me"))
    monkeypatch.setattr(server, "_inbox", w.inbox)
    monkeypatch.setattr(stall, "waiting", lambda: False)
    return w


async def _handed(w: World) -> list[dict[str, Any]]:
    """What wait_for_events hands to the agent (World.items only takes), the reactions."""
    out: list[dict[str, Any]] = []
    while got := await w.inbox.wait_for_events(timeout_sec=0.4, max_events=10):
        out += await server._event_items(got)
    return [i for i in out if i["kind"] == "reaction"]


@contextlib.asynccontextmanager
async def _hooks(client: Any) -> AsyncIterator[httpx.AsyncClient]:
    async def get() -> Any:
        return client

    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    try:
        async with httpx.AsyncClient(base_url=api.endpoint, timeout=10,
                                     headers={"Authorization": f"Bearer {api.key}"}) as http:
            yield http
    finally:
        await api.close()


async def test_a_signed_go_from_the_console_after_an_unsigned_thumbs_up_arrives_and_wakes_the_listener(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.11 step 8, #1168: on a host that pins keys the chat's 👍 approved nothing; the same
    person's signed go from the console is the answer that approves. It is told (`via`,
    `signed`) although its reaction's key is SEEN, and it wakes the listener by the inbox's
    count, while `/v1/ask-reactions` has nothing new for it; a reconnect's read brings no 👍."""
    w = await _signed_world(monkeypatch, tmp_path)
    started = now_ms()
    try:
        async with _hooks(server._get_client()) as http:
            await w.inbox.ensure_connected()
            await w.chat("+1")
            (item,) = await _handed(w)
            assert "via" not in item and item["unsigned"] is True and not item.get("signed")
            assert seen_lines() == [asks.seen_key(ASK_ID, DEMBACA, "+1")]
            assert await _fresh(http) == 0 and not (await _wake(http, started))["wake"]

            card, env = signed_approval(w)
            await signed_send(w, "go", card, env)
            for _ in range(200):
                if w.inbox._queue.qsize():
                    break
                await asyncio.sleep(0.005)
            assert await _fresh(http) == 0  # the reads show the same person's 👍, which is SEEN
            woke = await _wake(http, started)
            assert woke["wake"] and woke["count"] == 1, woke  # the inbox's queue wakes it
            (item,) = await _handed(w)
            assert item["via"] == "console" and item["signed"] is True and "unsigned" not in item
            assert not (await _wake(http, started))["wake"]
            await w.inbox._backfill()  # a reconnect: the reads' 👍 is no new answer
            assert await _handed(w) == []
    finally:
        await w.inbox.close()


async def test_a_signed_go_handed_over_is_not_read_again_as_an_unsigned_thumbs_up(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.11 steps 3 and 8: the reads keep a signed console answer as a plain 👍. Read at a
    reconnect it would reach the agent as an unsigned approval; it is the answer handed over."""
    w = await _signed_world(monkeypatch, tmp_path)
    try:
        await w.inbox.ensure_connected()
        card, env = signed_approval(w)
        await signed_send(w, "go", card, env)
        (item,) = await _handed(w)
        assert item["via"] == "console" and item["signed"] is True
        assert [r.emoji_name for r in await w.port.reactions(ASK_ID)] == ["+1"]
        await w.inbox._backfill()
        assert await _handed(w) == []
    finally:
        await w.inbox.close()


async def test_a_thumbs_up_in_the_chat_after_a_console_go_is_dropped_as_its_repeat(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 8, the reverse: a console go handed over, then the same person's 👍 in the
    chat. The port drops it as the same answer again (`_chat_answer_new`), as before; a
    reconnect's read brings none either, and a 👎 in the chat is a changed answer."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.console(ask, "go", 700)
    assert [i.get("via") for i in await p.reactions()] == ["console"]
    await p.thumb(ask, seq=601)
    assert await p.reactions() == []
    await p.inbox._backfill()
    assert await p.reactions() == []
    await p.thumb(ask, "-1", seq=602)
    (item,) = await p.reactions()
    assert "via" not in item and item["answer"] == "no"
    await p.inbox.close()
