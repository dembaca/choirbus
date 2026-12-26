"""A reaction to an open ask reaches the agent once, and the person's last word always does
(RT-6.11 steps 3 and 4, #1651), also over a restart of the server process.

What is told goes by the person's last word on the ask (asks.is_news): its answer, its time,
signed or not. Older than it: known, but for a no up to 5 s older that takes back another answer
(the two clocks). Newer and another answer: told. Newer and the same: a
repeat, unless signed after unsigned. What reached the agent is in the asks file (`LAST`), what
only waited in a queue is not. The `SEEN` line (`<ask id>:<person>:<emoji>`, a console answer's
with `@<its stream sequence>`) is still written, and decides for a remark and where no time
orders two reactions; the ask's id is taken whole there: a NATS ask's, `n1:<channel>:<seq>`,
holds colons itself, and a key cut at its first colon named `n1`, no open ask.

The processes of a test share the test's state directory (the asks file, the read marks) under one
state key; each is a new NatsPort (its own memory) with a new inbox. A message of the stream keeps
its time however often it is delivered (`_when`).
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
from choirbus.events import ReactionEvent
from choirbus.model import Post, Reaction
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


_SENT: dict[tuple[Any, ...], float] = {}


@pytest.fixture(autouse=True)
def _a_new_stream() -> None:
    _SENT.clear()


def _when(*message: Any, at: float | None = None) -> float:
    """The stream's time of a message: given once, later than every message before it, and the
    same whenever the message is delivered again (a replay, a kept consumer)."""
    if message not in _SENT:
        _SENT[message] = max(time.time(), max(_SENT.values(), default=0) + 0.002) if at is None else at
    return _SENT[message]


def last_word(ask: str, who: str = DEMBACA) -> asks.Word | None:
    return asks.last_words(ME).get((ask, who))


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


def _w(answer: str, at: int = 2000, signed: bool = False, via: bool = False) -> asks.Word:
    return asks.Word(answer, at, signed, via)


YES, NO, GO = _w("yes"), _w("no"), _w("yes", via=True)


@pytest.mark.parametrize("last, word, key_seen, told", [
    (None, YES, False, True),  # the first word
    (None, YES, True, False),  # a file of a host before 0.133.0: its SEEN line stands
    (NO, _w("yes", 1999), False, False),  # older: a replayed 👍 never comes after the 👎
    (YES, _w("yes", 1999), False, False),
    (NO, _w("yes", 1999, via=True), False, False),  # ... a replayed console answer neither
    (NO, _w("choice 2", 1999), False, False),
    # a no up to NO_SLACK_MS older than a last other answer, not told yet: the two clocks, a withdrawal
    (YES, _w("no", 1999), False, True),
    (GO, _w("no", 1999, via=True), False, True),
    (_w("choice 2"), _w("no", 1999), False, True),
    (_w("yes", signed=True, via=True), _w("no", 1999), False, True),
    (YES, _w("no", 1999), True, False),  # ... told already: a replayed 👎 never comes after the 👍
    (_w("yes", 7000), _w("no", 2000), False, True),  # ... 5 000 ms older: still told
    (_w("yes", 7001), _w("no", 2000), False, False),  # ... 5 001 ms: older, known
    (NO, _w("no", 1999), False, False),  # ... the last word is a no already (❌ behind 👎)
    (asks.Word("yes", 2000, since=1999), _w("no", 1999), False, False),  # ... the no told before the yes, another key
    (asks.Word("yes", 2000, since=1998), _w("no", 1999), False, True),  # ... a no after the one told before the yes
    (asks.Word("no", 2001, since=2000), _w("yes", 1999, True, True), False, False),  # no signed go behind a told no
    (YES, _w("no", 2001), True, True),  # newer, another answer: told, whatever SEEN says (#1651)
    (GO, _w("no", 2001), True, True),
    (YES, _w("yes", 2001), False, True),  # chat after chat, the same answer: as without a console, by the key (✅)
    (YES, _w("yes", 2001), True, False),  # ... 👍 taken back and given again
    (GO, _w("yes", 2001), False, False),  # a 👍 in the chat after a console go: its repeat
    (YES, _w("yes", 2001, via=True), True, True),  # a console answer: the port drops its repeats itself
    (GO, _w("yes", 2001, via=True), False, True),
    (YES, _w("yes", 2001, True, True), True, True),  # signed after unsigned (#1168)
    (_w("yes", signed=True, via=True), _w("yes", 2001), False, False),  # unsigned chat after signed
    (_w("yes", signed=True, via=True), _w("no", 2001), False, True),  # a no needs no signature
    (YES, YES, False, False),  # the same time, the same answer: a second copy
    (GO, YES, False, False),  # ... the console answer the reads show as a reaction
    (YES, GO, False, False),  # ... the console answer behind its read
    (YES, _w("yes", signed=True, via=True), False, True),  # ... but the signed one behind its unsigned read
    (YES, NO, False, True),  # the same time, another answer: no order, told once by its key
    (YES, NO, True, False),
    # an older signed word behind an unsigned last word of its answer (the chat's 👍 read first)
    (_w("yes", 2005), _w("yes", 2000, True, True), False, True),
    (_w("yes", 2005), _w("yes", 2000, True, True), True, False),  # ... told already
    (asks.Word("yes", 2005, since=2003), _w("yes", 2000, True, True), False, False),  # ... a 👎 came after it
    (asks.Word("yes", 2005, since=1990), _w("yes", 2000, True, True), False, True),  # ... a 👎 before it
    (_w("yes", 2005, True), _w("yes", 2000, True, True), False, False),  # ... the last word is signed
    (_w("no", 2005), _w("yes", 2000, True, True), False, False),  # ... another answer stands
    (_w("yes", 2005), _w("yes", 2000, via=True), False, False),  # ... unsigned: a replay
    (YES, None, False, True),  # a remark (👀), a reaction without a time: by the key
    (YES, None, True, False),
])
def test_what_is_told_goes_by_the_persons_last_word(last: asks.Word | None, word: asks.Word | None,
                                                    key_seen: bool, told: bool) -> None:
    """RT-6.11 step 3: asks.is_news, the one rule of the inbox and of the listener's question."""
    assert asks.is_news(last, word, key_seen) is told


def test_the_last_word_after_one_is_told() -> None:
    """asks.after, the file's and the inbox's one step: a later word stands, with the time of the
    person's last other answer; an older signed word only signs the standing one."""
    assert asks.after(None, YES) == YES
    no = asks.after(YES, _w("no", 2003))
    assert no == asks.Word("no", 2003, since=2000)
    yes = asks.after(no, _w("yes", 2005))
    assert yes == asks.Word("yes", 2005, since=2003)
    assert asks.after(yes, _w("yes", 2007, via=True)) == asks.Word("yes", 2007, via=True, since=2003)
    assert asks.after(yes, _w("yes", 2004, True, True)) == asks.Word("yes", 2005, signed=True, since=2003)
    assert asks.after(no, _w("yes", 2002)) == no  # an older yes changes nothing
    assert asks.after(YES, _w("yes", 2000, True, True)) == _w("yes", 2000, True, True)  # of one time: the signed one


def test_a_no_told_behind_another_answer_is_the_last_word_just_after_it() -> None:
    """RT-6.11 step 3, the two clocks: a no told though its time is before the person's last other
    answer (asks.NO_SLACK_MS) stands, one ms after that answer. The answer it withdrew, with its
    own time or the other clock's smaller one, is older and never told again, nor is the no; a
    signed go before it signs nothing; a new yes later is told and knows the no as the last other
    answer."""
    assert asks.NO_SLACK_MS == 5000
    go = _w("yes", 2000, True, True)
    no = asks.after(go, _w("no", 1000))
    assert no == asks.Word("no", 2001, since=2000)
    assert asks.after(_w("choice 2"), _w("no", 1000, via=True)) == asks.Word("no", 2001, via=True, since=2000)
    for again in (go, YES, _w("yes", 900), _w("yes", 1500, True, True), _w("no", 1000), _w("no", 1700)):
        assert not asks.is_news(no, again, True) and not asks.is_news(no, again, False), again
        assert asks.after(no, again) == no
    assert not asks.is_news(no, _w("no", 2500), True)  # its second copy with the other clock's time: by its key
    assert asks.is_news(no, _w("yes", 2500), True)
    yes = asks.after(no, _w("yes", 2500))
    assert yes == asks.Word("yes", 2500, since=2001)
    assert not asks.is_news(yes, go, False)  # the signed go the no took back is not behind the new 👍


@pytest.mark.parametrize("last, word, key_seen, behind", [
    (_w("yes", 7001), _w("no", 2000), False, 5001),
    (_w("choice 1", 90_000), _w("no", 2000, via=True), False, 88_000),
    (_w("yes", 7000), _w("no", 2000), False, 0),  # told
    (_w("yes", 7001), _w("no", 2000), True, 0),  # told before
    (_w("no", 7001), _w("no", 2000), False, 0),  # no other answer
    (_w("no", 7001), _w("yes", 2000), False, 0),  # no no
    (asks.Word("yes", 7001, since=2000), _w("no", 2000), False, 0),  # the no told before the yes
    (YES, _w("no", 2001), False, 0),  # newer
    (None, NO, False, 0),
    (YES, None, False, 0),
])
def test_how_far_a_dropped_no_is_behind(last: asks.Word | None, word: asks.Word | None, key_seen: bool,
                                        behind: int) -> None:
    """RT-6.11 step 3: asks.no_behind, what the inbox logs for a no it drops as too old."""
    assert asks.no_behind(last, word, key_seen) == behind
    assert not (behind and asks.is_news(last, word, key_seen))


def test_the_word_of_a_reaction() -> None:
    """Yes, no or the alternative a keycap picks; none for a remark and for a reaction without a time."""
    assert asks.word_of("+1", 5) == asks.Word("yes", 5) == asks.word_of("white_check_mark", 5)
    assert asks.word_of("-1", 5, True, True) == asks.Word("no", 5, True, True)
    assert asks.word_of("two", 5) == asks.Word("choice 2", 5)
    assert asks.word_of("eyes", 5) is None and asks.word_of("+1", 0) is None


@pytest.mark.parametrize("ask", [MM_ASK, "n1:home:104"])
def test_the_last_word_is_kept_with_the_ask_and_goes_with_it(ask: str) -> None:
    """RT-6.11 step 3: `LAST=<ask> <person> <ms> <signed> <console> <answer>` per ask and person, written
    with the SEEN key at the hand-over, kept by every later write of the file, never set back to
    an older word, gone with the ask. An older host reads past the line (it knows ASK and SEEN
    by name, v0.120.0 and v0.130.0 `_read_all`); when it writes the file the line is gone, and
    this host tells by the SEEN keys again."""
    other = "n1:home:10"
    asks.add(ME, ask, "dembaca", ask, title="Merge #42?")
    asks.add(ME, other, "dembaca", other, title="ten")
    key = asks.seen_key(ask, DEMBACA, "-1")
    asks.handed(ME, key, ask, DEMBACA, asks.Word("no", 1000))
    asks.handed(ME, asks.seen_key(ask, HUMAN, "two"), ask, HUMAN, asks.Word("choice 2", 1001, True, True))
    asks.handed(ME, asks.seen_key(ask, DEMBACA, "eyes"), ask, DEMBACA, None)  # a remark: SEEN alone
    asks.handed(ME, asks.seen_key(ask, DEMBACA, "+1"), ask, DEMBACA, asks.Word("yes", 999))  # an older word
    asks.handed(ME, asks.seen_key("n1:home:9", DEMBACA, "+1"), "n1:home:9", DEMBACA, YES)  # no open ask
    want = {(ask, DEMBACA): asks.Word("no", 1000), (ask, HUMAN): asks.Word("choice 2", 1001, True, True)}
    assert asks.last_words(ME) == want
    text = (session_file.state_dir() / f"asks-{session_file.state_key(ME)}.env").read_text()
    assert f"LAST={ask} {DEMBACA} 1000 0 0 0 no\n" in text and f"LAST={ask} {HUMAN} 1001 1 1 0 choice 2\n" in text
    assert len(seen_lines()) == 4
    asks.handed(ME, asks.seen_key(ask, DEMBACA, "+1"), ask, DEMBACA, asks.Word("yes", 1002))
    assert f"LAST={ask} {DEMBACA} 1002 0 0 1000 yes\n" in (
        session_file.state_dir() / f"asks-{session_file.state_key(ME)}.env").read_text()
    asks.handed(ME, key, ask, DEMBACA, asks.Word("no", 1003))
    want[(ask, DEMBACA)] = asks.Word("no", 1003, since=1002)
    asks.add(ME, "n1:home:900", "dembaca", "n1:home:900")
    assert asks.answered(ME, ask) is not None
    asks.mark_seen(ME, asks.seen_key(other, DEMBACA, "+1"))
    assert asks.last_words(ME) == want and asks.open_asks(ME) == [ask, other, "n1:home:900"]
    assert asks.resolve(ME, other)  # the ask whose id begins this one's takes nothing along
    assert asks.last_words(ME) == want
    assert asks.resolve(ME, ask)
    assert asks.last_words(ME) == {} and seen_lines() == []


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

    async def thumb(self, ask: str, emoji: str = "+1", *, anchor: str = "dembaca", seq: int = 0,
                    kind: str = "reaction") -> None:
        """The bridge's event of a person's reaction on the ask's copy (RT-6.42 step 7), as the
        people's consumer delivers it: the first time, or once more to a later process (the
        same `seq`: the same message, with its time)."""
        ref = parse_post_id(ask)[1]  # type: ignore[index]
        seq = seq or ref + 1
        await self.port._on_person(_person(seq, PersonMessage(kind, MM_COPY, anchor, emoji=emoji, ref=ref),
                                           t=_when("hu", seq), anchor=anchor))

    async def console(self, ask: str, choice: str, seq: int, at: float | None = None) -> None:
        """A person's answer from the operator console (RT-6.11 step 8), with the card's hash a
        console computes from the session's record, as the people's consumer delivers it."""
        body = encode_ask_record(self.port._asks(), int(time.time()), home="home")
        (shown,) = [a for a in decode_ask_record(body, home="home").asks if a.mm == ask]
        n = parse_post_id(ask)[1]  # type: ignore[index]
        await self.port._on_console_answer(AnswerEvent("home", "dembaca", seq, _when("ans", seq, at=at),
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
    assert last_word(ask) == asks.Word("yes", int(_when("ans", 700) * 1000), via=True)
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
    assert last_word(ask) == asks.Word("yes", int(_when("ans", 700) * 1000), via=True)
    await p2.inbox.close()


async def test_a_console_answer_that_comes_after_its_read_was_handed_over_is_no_second_answer(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The read first and already handed over, as a plain 👍 (the pusher took it before the
    reader had the answer): the unsigned console answer behind it is that answer, of the same
    time, not a second one, and the next process, delivered the answer again, knows it by the
    person's last word."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    own = p1.port._posts["home"][seq]
    plain = asks.seen_key(ask, DEMBACA, "+1")
    await p1.inbox.ensure_connected()
    at = time.time()  # the answer's time: the port keeps its reaction for the reads with it
    p1.port._keep_reaction("home", seq, "+1", DEMBACA, int(at * 1000))  # in the reads, the source still holds it
    await p1.inbox._backfill()
    (item,) = await p1.reactions()
    assert "via" not in item and item["answer"] == "yes"
    await p1.console(ask, "go", 700, at=at)
    assert await p1.reactions() == []
    assert seen_lines() == [plain] and last_word(ask) == asks.Word("yes", int(at * 1000))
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


@pytest.mark.parametrize("read, choices", [("-1", ["go", "no"]), ("+1", ["go", "no", "go"])],
                         ids=["a 👎 read, then go, no-go", "a 👍 read, then go, no-go, go"])
async def test_a_changed_console_answer_after_a_read_reaction_of_its_emoji_is_told(
        monkeypatch: pytest.MonkeyPatch, read: str, choices: list[str]) -> None:
    """RT-6.11 steps 3 and 8: a read reaction and a console answer are the same answer only with
    the same person, emoji and time (the port gives the reaction it keeps the answer's time). A
    reaction the backfill read and handed over hides no later console answer of its emoji: the
    person's change back to it, a final no included, reaches the agent, each in its order."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    await p.inbox.ensure_connected()
    p.port._keep_reaction("home", seq, read, DEMBACA, now_ms() - 5000)  # given while nobody listened
    await p.inbox._backfill()
    (item,) = await p.reactions()
    assert "via" not in item and item["emoji"] == read
    got = []
    for n, choice in enumerate(choices):
        await p.console(ask, choice, 700 + n)
        got += [(i.get("via"), i["answer"]) for i in await p.reactions()]
    assert got == [("console", "yes" if c == "go" else "no") for c in choices]
    await p.inbox.close()


async def test_the_same_console_answer_again_under_a_later_sequence_is_told_after_its_read_stood_for_the_first(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The read stood for the answer `@700` (taken before the reader had it); the person's no
    and their go again, `@702`, are answers of their own: another time, told."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    await p.inbox.ensure_connected()
    at = time.time()
    p.port._keep_reaction("home", seq, "+1", DEMBACA, int(at * 1000))  # the reads show @700 before the reader has it
    await p.inbox._backfill()
    assert [i.get("via") for i in await p.reactions()] == [None]
    await p.console(ask, "go", 700, at=at)
    assert await p.reactions() == []  # the read stood for it
    await p.console(ask, "no", 701)
    await p.console(ask, "go", 702)
    assert [(i.get("via"), i["answer"]) for i in await p.reactions()] == [("console", "no"), ("console", "yes")]
    await p.inbox._backfill()
    assert await p.reactions() == []
    await p.inbox.close()


async def test_a_new_answer_of_an_emoji_handed_over_before_is_told_by_the_next_process(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Across processes: the last word that reached the agent is the go `@700`. The next process
    is delivered it again and the person's later answers (no `@701`, go `@702`) and then reads
    the ask's reactions: the no and the go `@702` are told as the console's, once, and the read
    of it is no second one."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    own = p1.port._posts["home"][seq]
    await p1.inbox.ensure_connected()
    await p1.console(ask, "go", 700)
    assert len(await p1.reactions()) == 1
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.port._on_event(Event("home", ME, seq, own.create_at / 1000, Message("post", own.message)))
    await p2.console(ask, "go", 700)
    await p2.console(ask, "no", 701)
    await p2.console(ask, "go", 702)
    await p2.inbox.ensure_connected()
    assert [(i.get("via"), i["answer"]) for i in await p2.reactions()] == [("console", "no"), ("console", "yes")]
    await p2.inbox._backfill()
    assert await p2.reactions() == []
    await p2.inbox.close()


async def test_the_next_process_knows_a_read_by_the_last_word_and_tells_a_later_other_answer(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Across processes: the next process reads the handed-over console answer as a reaction
    before it is delivered anything, and knows it (the last word's answer and time). The person's
    👍 given again later is that answer again, a repeat; their 👎 after it is told."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    own = p1.port._posts["home"][seq]
    at = time.time() - 60
    await p1.inbox.ensure_connected()
    await p1.console(ask, "go", 700, at=at)
    assert len(await p1.reactions()) == 1
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.port._on_event(Event("home", ME, seq, own.create_at / 1000, Message("post", own.message)))
    p2.port._keep_reaction("home", seq, "+1", DEMBACA, int(at * 1000))  # the reads alone, no event yet
    await p2.inbox.ensure_connected()
    assert await p2.reactions() == []
    p2.port._keep_reaction("home", seq, "+1", DEMBACA, int(at * 1000) + 30_000)  # given again, later
    await p2.inbox._backfill()
    assert await p2.reactions() == []
    p2.port._keep_reaction("home", seq, "-1", DEMBACA, int(at * 1000) + 40_000)
    await p2.inbox._backfill()
    (item,) = await p2.reactions()
    assert item["answer"] == "no" and "via" not in item
    await p2.inbox.close()


# --- the person's last word (#1651) --------------------------------------------------------------

async def no_yes_no(p: Proc, ask: str, upto: int = 603) -> None:
    """The bridge's events of a person who reacts 👎, then 👍, then takes the 👎 back and gives it
    again (Mattermost holds an emoji of a person once): the messages 600 to 603, up to `upto`."""
    for seq, emoji, kind in ((600, "-1", "reaction"), (601, "+1", "reaction"), (602, "-1", "unreaction"),
                             (603, "-1", "reaction")):
        if seq <= upto:
            await p.thumb(ask, emoji, seq=seq, kind=kind)


async def test_a_no_after_a_yes_after_a_no_arrives_and_the_record_ends_on_it(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#1651, RT-6.11 step 3: 👎, then 👍, then 👎 again in the chat, each collected in its turn.
    The last 👎 has the key of the first, which is SEEN; it is the person's last word and is
    told, and the recorded answer (`CHOSEN`) follows it."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    got = []
    for upto in (600, 601, 603):
        await no_yes_no(p, ask, upto)  # what came before comes again with it: known
        got += [i["answer"] for i in await p.reactions()]
    assert got == ["no", "yes", "no"]
    assert asks.chosen_answers(ME)[ask] == "no-go"
    assert last_word(ask) == asks.Word("no", int(_when("hu", 603) * 1000), since=int(_when("hu", 601) * 1000))
    await p.inbox.close()


async def test_three_reactions_before_one_hand_over_end_on_the_last(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1651: 👎 and 👍 still wait in the queue when the 👎 comes again. It stands at the end:
    the agent ends on the no, and so does the record."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await no_yes_no(p, ask)
    await p.queued(3)
    assert [i["answer"] for i in await p.reactions()] == ["no", "yes", "no"]
    assert asks.chosen_answers(ME)[ask] == "no-go"
    assert last_word(ask) == asks.Word("no", int(_when("hu", 603) * 1000), since=int(_when("hu", 601) * 1000))
    await p.inbox.close()


async def test_the_last_word_arrives_in_the_next_process_and_older_reactions_never_after_it(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#1651 over a restart: process 1 hands over 👎 and 👍. Process 2 is delivered both again
    (older than the last word: known) and the person's new 👎, which is told, though its key
    is SEEN since process 1. Process 3, delivered all three again, tells none: the replayed 👍
    is older than the last word and never comes after it."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    await p1.inbox.ensure_connected()
    await no_yes_no(p1, ask, 601)
    assert [i["answer"] for i in await p1.reactions()] == ["no", "yes"]
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await no_yes_no(p2, ask)
    assert [i["answer"] for i in await p2.reactions()] == ["no"]
    assert asks.chosen_answers(ME)[ask] == "no-go"
    await p2.inbox.close()

    p3 = process(monkeypatch)
    await p3.inbox.ensure_connected()
    await no_yes_no(p3, ask)
    assert await p3.reactions() == []
    assert asks.chosen_answers(ME)[ask] == "no-go"
    await p3.inbox.close()


async def test_what_only_waited_in_the_queue_is_told_by_the_next_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: the last word is recorded at the hand-over. A 👍 that process 1 queued and
    never handed to the agent is no last word: the next process, delivered it again, tells it."""
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    await p1.inbox.ensure_connected()
    await p1.thumb(ask, seq=600)
    await p1.queued()
    assert last_word(ask) is None and seen_lines() == []
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await p2.thumb(ask, seq=600)
    assert [i["answer"] for i in await p2.reactions()] == ["yes"]
    assert last_word(ask) == asks.Word("yes", int(_when("hu", 600) * 1000))
    await p2.inbox.close()


async def test_a_remark_displaces_no_answer_and_a_removed_emoji_changes_nothing(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: an emoji that answers nothing (👀) is told once, by its key, and is no
    last word: the 👍 before it stands. A removed emoji is not told and clears nothing, as
    before; the same emoji given again is that answer again."""
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.thumb(ask, seq=600)
    await p.thumb(ask, "eyes", seq=601)
    got = await p.reactions()
    assert [(i["emoji"], i["answer"]) for i in got] == [("+1", "yes"), ("eyes", None)]
    yes = asks.Word("yes", int(_when("hu", 600) * 1000))
    assert last_word(ask) == yes and asks.chosen_answers(ME)[ask] == "go"
    await p.thumb(ask, seq=600)  # the 👍 again, the 👀 again: known
    await p.thumb(ask, "eyes", seq=601)
    await p.thumb(ask, "eyes", seq=602, kind="unreaction")
    await p.thumb(ask, "eyes", seq=603)  # a remark is told once by its key, as before
    await p.thumb(ask, seq=604, kind="unreaction")
    await p.thumb(ask, seq=605)  # given again: the same answer, a repeat
    assert await p.reactions() == []
    assert last_word(ask) == yes
    await p.thumb(ask, "-1", seq=606)
    assert [i["answer"] for i in await p.reactions()] == ["no"]
    await p.inbox.close()


# --- a no whose time is before the yes it takes back (the two clocks) ------------------------------

async def test_a_thumbs_down_one_second_before_the_console_go_it_takes_back_arrives(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.11 step 3: a go from the console, then a 👎 in the chat whose time is one second
    smaller (the clock stepped back): the agent gets the no, and it is the last word. The go
    delivered again and read again is told no more, nor the 👎; a new 👍 later is told."""
    caplog.set_level("INFO", logger="choirbus.websocket_inbox")
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    go = time.time()
    await p.console(ask, "go", 700, at=go)
    assert [(i.get("via"), i["answer"]) for i in await p.reactions()] == [("console", "yes")]
    _when("hu", 601, at=go - 1)
    await p.thumb(ask, "-1", seq=601)
    (item,) = await p.reactions()
    assert item["answer"] == "no" and "via" not in item and item["from_trusted_human"] is True
    assert last_word(ask) == asks.Word("no", int(go * 1000) + 1, since=int(go * 1000))
    assert asks.chosen_answers(ME)[ask] == "no-go"
    await p.console(ask, "go", 700)
    await p.thumb(ask, "-1", seq=601)
    await p.inbox._backfill()  # the reads show both, the 👎 before the go
    assert await p.reactions() == []
    await p.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await p2.console(ask, "go", 700)
    await p2.thumb(ask, "-1", seq=601)
    assert await p2.reactions() == []
    _when("hu", 602, at=go + 2)
    await p2.thumb(ask, seq=602)
    assert [i["answer"] for i in await p2.reactions()] == ["yes"]
    assert last_word(ask) == asks.Word("yes", int((go + 2) * 1000), since=int(go * 1000) + 1)
    assert "older" not in caplog.text
    await p2.inbox.close()


async def test_a_thumbs_down_more_than_five_seconds_before_the_go_is_dropped_and_logged(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.11 step 3: a 👎 not told yet whose time is more than asks.NO_SLACK_MS before the
    person's go stays known (a replay), and the inbox logs it with the ask, so clocks that run
    apart are found. One within the slack is told and one told before is known: neither is logged."""
    caplog.set_level("INFO", logger="choirbus.websocket_inbox")
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    go = time.time()
    await p.console(ask, "go", 700, at=go)
    assert len(await p.reactions()) == 1
    _when("hu", 601, at=go - 5.25)
    await p.thumb(ask, "-1", seq=601)
    assert await p.reactions() == []
    (line,) = [r.getMessage() for r in caplog.records if "older" in r.getMessage()]
    assert line == (f"a no on ask {ask} not told: 5250 ms older than its person's last other answer, "
                    "more than the 5000 ms a no may be")
    assert "dembaca" not in line
    caplog.clear()
    _when("hu", 602, at=go - 4)
    await p.thumb(ask, "x", seq=602)  # ❌ within the slack: told
    assert [i["answer"] for i in await p.reactions()] == ["no"]
    await p.thumb(ask, "x", seq=602)  # ... and known
    await p.inbox._backfill()  # the 👎 is read again: a no after the told no, no other answer
    assert await p.reactions() == []
    assert "older" not in caplog.text
    await p.inbox.close()


async def test_a_thumbs_down_read_from_the_history_with_mattermosts_smaller_time_takes_back_the_console_go(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3, the two clocks, one way: a go from the console comes live with the NATS
    server's time and is handed over. The 👎 the person gives after it reaches the next process
    only through the bridge's history (RT-6.35 step 3), with Mattermost's time, 1.5 s smaller:
    the agent gets the no. The process after it, delivered the go and reading the 👎 again,
    tells neither."""
    history = History([])
    p1 = await first(monkeypatch, history)
    time.sleep(0.02)
    before = now_ms() - 5
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    no_at = now_ms() + 50
    await p1.console(ask, "go", 700, at=(no_at + 1500) / 1000)
    assert [(i.get("via"), i["answer"]) for i in await p1.reactions()] == [("console", "yes")]
    down = {"emoji_name": "-1", "create_at": no_at, "anchor": "dembaca", "user_id": HUMAN}
    history.posts += [{"id": "m" * 26, "channel_id": WORK, "user_id": HUMAN, "create_at": before,
                       "message": "a remark", "anchor": "dembaca", "root_id": ""},
                      copy_raw(ask, no_at - 40, [down])]
    assert await ownpost.bye(p1.client, ME) == "BYE posted"
    await p1.inbox.close()

    time.sleep(0.02)
    p2 = process(monkeypatch, history)
    assert seq in await replay(p1, p2)
    (item,) = await p2.reactions()
    assert item["ask"] == ask and item["answer"] == "no" and "via" not in item
    assert last_word(ask) == asks.Word("no", no_at + 1501, since=no_at + 1500)
    assert asks.chosen_answers(ME)[ask] == "no-go"
    await p2.inbox.close()

    time.sleep(0.02)
    p3 = process(monkeypatch, history)
    await p3.console(ask, "go", 700)
    assert seq in await replay(p1, p3)
    assert await p3.reactions() == []
    assert last_word(ask) == asks.Word("no", no_at + 1501, since=no_at + 1500)
    await p3.inbox.close()


async def test_a_console_no_with_the_servers_smaller_time_takes_back_the_thumbs_up_read_from_the_history(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3, the two clocks, the other way: the 👍 in the chat is read from the bridge's
    history, with Mattermost's time, and handed over. The person's no from the console comes
    live with the NATS server's time, 1.5 s smaller: the agent gets the no. The process after
    it, reading the 👍 again and delivered the no again, tells neither."""
    history = History([])
    p1 = await first(monkeypatch, history)
    time.sleep(0.02)
    before = now_ms() - 5
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    at = now_ms() + 50
    thumb = {"emoji_name": "+1", "create_at": at, "anchor": "dembaca", "user_id": HUMAN}
    history.posts += [{"id": "m" * 26, "channel_id": WORK, "user_id": HUMAN, "create_at": before,
                       "message": "a remark", "anchor": "dembaca", "root_id": ""},
                      copy_raw(ask, at - 40, [thumb])]
    assert await ownpost.bye(p1.client, ME) == "BYE posted"
    await p1.inbox.close()

    time.sleep(0.02)
    p2 = process(monkeypatch, history)
    assert seq in await replay(p1, p2)
    assert [i["answer"] for i in await p2.reactions()] == ["yes"]
    assert last_word(ask) == asks.Word("yes", at)
    await p2.console(ask, "no", 701, at=(at - 1500) / 1000)
    (item,) = await p2.reactions()
    assert item["answer"] == "no" and item["via"] == "console"
    assert last_word(ask) == asks.Word("no", at + 1, via=True, since=at)
    assert asks.chosen_answers(ME)[ask] == "no-go"
    await p2.inbox.close()

    time.sleep(0.02)
    p3 = process(monkeypatch, history)
    assert seq in await replay(p1, p3)
    await p3.console(ask, "no", 701)
    assert await p3.reactions() == []
    assert last_word(ask) == asks.Word("no", at + 1, via=True, since=at)
    await p3.inbox.close()


# --- a signed go behind a later 👍 of the chat (RT-6.56) ------------------------------------------

async def _read(p: Proc, ask: str, *reads: tuple[str, int]) -> list[str]:
    """The reads show these reactions of the person (emoji, time in ms), and the backfill reads
    them before the reader has anything: the answers told."""
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    for emoji, ms in reads:
        p.port._keep_reaction("home", seq, emoji, DEMBACA, ms)
    await p.inbox._backfill()
    return [i["answer"] for i in await p.reactions()]


async def _signed_go(p: Proc, ask: str, ms: int, seq: int = 900) -> list[dict[str, Any]]:
    """The port's event of a signed go from the console (its approval checked, RT-6.56), as the
    reader takes it from the source; what reaches the agent of it."""
    await p.inbox._on_reaction(ReactionEvent(Reaction(user_id=DEMBACA, post_id=ask, emoji_name="+1", create_at=ms),
                                             WORK, via="console", answer_seq=seq, signed=True))
    return [{k: i.get(k) for k in ("via", "signed", "answer")} for i in await p.reactions()]


GO_SIGNED = {"via": "console", "signed": True, "answer": "yes"}


@pytest.mark.parametrize("between", [False, True], ids=["nothing between", "a 👎 between"])
async def test_a_signed_go_older_than_the_chats_thumbs_up_that_was_read_first_arrives(
        monkeypatch: pytest.MonkeyPatch, between: bool) -> None:
    """RT-6.11 step 3: the person signs a go in the console and reacts 👍 in the chat five seconds
    later, while the inbox is closed. The backfill reads the 👍 first and tells it, unsigned. The
    signed go is older than that last word, but it is the same answer, signed where the last one
    is not, not told yet, and the person said nothing else since: it is told, once. With a 👎
    between the go and the 👍 the go was taken back and does not count again."""
    t = now_ms() - 60_000
    p = process(monkeypatch)
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    reads = [("-1", t + 3000)] * between + [("+1", t + 5000)]
    assert await _read(p, ask, *reads) == ["no"] * between + ["yes"]
    assert await _signed_go(p, ask, t) == ([] if between else [GO_SIGNED])
    assert await _signed_go(p, ask, t) == []  # no second time
    assert await _read(p, ask) == []
    word = last_word(ask)
    assert word is not None and (word.at, word.signed) == (t + 5000, not between)
    await p.inbox.close()


async def test_a_signed_go_behind_a_thumbs_up_that_still_waits_is_told_after_it(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The same within the process's queue: the read 👍 still waits when the signed go comes. The
    inbox's own memory of the last word goes by the rule of the file: the go is told, once."""
    t = now_ms() - 60_000
    p = process(monkeypatch)
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    await p.inbox.ensure_connected()
    p.port._keep_reaction("home", seq, "+1", DEMBACA, t + 5000)
    await p.inbox._backfill()
    await p.queued()
    await p.inbox._on_reaction(ReactionEvent(Reaction(user_id=DEMBACA, post_id=ask, emoji_name="+1", create_at=t),
                                             WORK, via="console", answer_seq=900, signed=True))
    assert await _signed_go(p, ask, t) == [{"via": None, "signed": None, "answer": "yes"}, GO_SIGNED]
    assert await _signed_go(p, ask, t) == []
    await p.inbox.close()


@pytest.mark.parametrize("between", [False, True], ids=["nothing between", "a 👎 between"])
async def test_the_next_process_tells_the_older_signed_go_once(monkeypatch: pytest.MonkeyPatch, between: bool) -> None:
    """The same over a restart: process 1 hands over the chat's 👍 (and the 👎 before it). The
    next one is delivered the signed go and tells it by the file's last word, which keeps the
    time of the person's last other answer; the one after it tells it no more."""
    t = now_ms() - 60_000
    p1 = process(monkeypatch)
    ask = await ask_over_nats()
    await p1.inbox.ensure_connected()
    reads = [("-1", t + 3000)] * between + [("+1", t + 5000)]
    assert await _read(p1, ask, *reads) == ["no"] * between + ["yes"]
    await p1.inbox.close()

    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    assert await _signed_go(p2, ask, t) == ([] if between else [GO_SIGNED])
    await p2.inbox.close()

    p3 = process(monkeypatch)
    await p3.inbox.ensure_connected()
    assert await _signed_go(p3, ask, t) == []
    await p3.inbox.close()


class _Chat(FakeChat):
    def __init__(self) -> None:
        super().__init__(uid=ME, username="agent-me", trusted={HUMAN: "dembaca"}, names={HUMAN: "dembaca"},
                         channel="proj-vtpm", post_id=MM_ASK)


def _mm_inbox(client: _Chat) -> WebSocketInbox:
    inbox = WebSocketInbox(client=client, watched_channel_ids={"c1"}, source=FakeEvents())  # type: ignore[arg-type]
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    return inbox


def _reaction_frame(emoji: str, user: str = HUMAN, at: int = 1) -> dict[str, Any]:
    return {"event": "reaction_added", "broadcast": {"channel_id": "c1"},
            "data": {"reaction": json.dumps({"user_id": user, "post_id": MM_ASK, "emoji_name": emoji,
                                             "create_at": at})}}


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
    await read_frames(two, _reaction_frame("-1"))  # of the same time: no order, told once by its key
    (e,) = await two.wait_for_events(timeout_sec=1)
    assert e.raw["emoji"] == "-1"
    await read_frames(two, _reaction_frame("+1"), _reaction_frame("-1"))
    assert await two.wait_for_events(timeout_sec=0.3) == []
    # #1651 with times: 👍 again, then 👎 again, each later than the last word
    await read_frames(two, _reaction_frame("+1", at=5), _reaction_frame("-1", at=6), _reaction_frame("+1", at=4))
    assert [e.raw["emoji"] for e in await two.wait_for_events(timeout_sec=1)] == ["+1", "-1"]
    assert asks.last_words(ME) == {(MM_ASK, HUMAN): asks.Word("no", 6, since=5)}
    assert asks.resolve(ME, MM_ASK) and seen_lines() == [] and asks.last_words(ME) == {}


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
    time.sleep(0.02)  # the remark comes after p1's own posts, on a fast machine too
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


async def test_a_later_other_answer_counts_for_the_listener_also_with_nothing_in_the_queue(
        listener: tuple[Proc, httpx.AsyncClient, int]) -> None:
    """RT-6.11 step 4: `/v1/ask-reactions` goes by the last word that reached the agent and the
    times the reads show: the person's no after the go that was handed over is new for the
    listener, also while nothing of it waits in the inbox's queue (here: emptied, as with no
    inbox open); their go again after it is new once the no was handed over."""
    p, http, _started = listener
    ask = await ask_over_nats()
    await p.inbox.ensure_connected()
    await p.console(ask, "go", 700)
    assert len(await p.reactions()) == 1 and await _fresh(http) == 0
    await p.console(ask, "no", 701)
    await p.console(ask, "go", 702)
    await p.queued(2)
    kept = [p.inbox._queue.get_nowait() for _ in range(2)]  # out of the queue, not handed over
    assert await _fresh(http) == 1  # the no; the reads' 👍 is, by its answer, the go handed over
    p.inbox._put_front(kept[:1])
    assert [i["answer"] for i in await p.reactions()] == ["no"]
    assert await _fresh(http) == 1  # now the go again
    p.inbox._put_front(kept[1:])
    assert [i["answer"] for i in await p.reactions()] == ["yes"]
    assert await _fresh(http) == 0


async def test_the_last_word_counts_for_the_listener_though_its_key_is_seen(
        listener: tuple[Proc, httpx.AsyncClient, int]) -> None:
    """#1651, RT-6.11 step 4: 👎 and 👍 were handed over; the person's 👎 again is in the reads
    with its new time. `/v1/ask-reactions` counts it, though its key is SEEN; a remark (👀)
    counts once, by its key."""
    p, http, _started = listener
    ask = await ask_over_nats()
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    await p.inbox.ensure_connected()
    await p.thumb(ask, "-1", seq=600)
    await p.thumb(ask, "+1", seq=601)
    assert len(await p.reactions()) == 2 and await _fresh(http) == 0
    p.port._keep_reaction("home", seq, "-1", DEMBACA, int(_when("hu", 601) * 1000) + 500)  # in the reads alone
    assert await _fresh(http) == 1
    p.port._keep_reaction("home", seq, "eyes", DEMBACA, int(_when("hu", 601) * 1000) + 600)
    assert await _fresh(http) == 2
    await p.inbox._backfill()
    assert [i["emoji"] for i in await p.reactions()] == ["-1", "eyes"]
    assert await _fresh(http) == 0
