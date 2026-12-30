"""RT-6.65 (#1645): a person's mention, or reply in the agent's thread, from while the agent's session was off arrives
once when it returns, marked `replayed` and `stale`, whatever its age up to the stream's 14 days (older not at all):
never `from_trusted_human`, with a hint that says to ask the person first whether it still holds. Only an answer to
an open ask keeps its own rules. By the people's consumer a plain home post, a remark and a verdict on a permission
prompt never come back; what the bridge's history still holds past the read mark comes whatever its kind (the crown
holder's plain posts). An old approval never comes alive, a `stale` post switches nothing in the server either, and
the same message reaches the agent once whether the people's consumer (the durable mark) or the bridge's history
brings it.

Each process of the session is a new `NatsPort`, inbox, `NatsBus` and `Backlog` over the test's one state directory
and marks file (`process`). The login service's restart of the people's consumer at the hello's `@hu.<channel>` is
modelled by `Proc.deliver`: the events past the durable mark, numbered from consumer sequence 1."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from fakes import WORK
from test_nats_port import ALICE, ME
from test_natsbus import FakeLogin, _unit_bus, attested
from test_replay_after_outage import History
from ask_world import HUMAN
from test_ask_over_nats import MM_COPY, MM_REPLY, P, _world

from choirbus import asks, backlog, channel, comeback, compose, identity, nats_port, natsbus, server, stats, watermark
from choirbus.backlog import Backlog
from choirbus.nats_port import NatsEvents, NatsPort, parse_post_id
from choirbus.natsbus import Event, Message, NatsBus, NatsSettings
from choirbus.websocket_inbox import WebSocketInbox

NATS_LANE = f"{WORK}{watermark.NATS_LANE}"
MM = "m" * 26
HOUR, DAY = 3600.0, 86400.0
HOUR_MS = 3_600_000
# The mark of a person's post from while the session was off: the flag, and the text beside it that says why and
# tells the agent to ask the person before it acts (comeback.HINTS; as `unsigned` and `unsigned_hint`).
STALE, STALE_HINT = "stale", "stale_hint"


def asks_first(item: Mapping[str, Any], why: str = "") -> None:
    """The item is a person's post from while the session was off: `replayed` and `stale`, never
    `from_trusted_human` and naming no trusted human, with the hint of `why` (comeback.AWAY where none is named);
    and no gate holds it back from its agent."""
    assert item.get("replayed") is True and item["from_trusted_human"] is False, item
    assert "trusted_human" not in item and not item.get("gated"), item
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[why or comeback.AWAY], item


class Threads(History):
    """The bridge's history that also answers a thread's read: the root and its replies, or `not_found`."""

    async def __call__(self, channel: str, *, since: int | None = None, thread: str = "",
                       limit: int = 200) -> tuple[Mapping[str, Any], list[Any]]:
        if not thread:
            return await super().__call__(channel, since=since, limit=limit)
        self.asked.append({"channel": channel, "thread": thread})
        if self.hold is not None:
            await self.hold.wait()
        got = [p for p in self.posts if thread in (p["id"], p.get("root_id"))]
        if not any(p["id"] == thread for p in got):
            raise nats_port._HistoryError("not_found")
        return {"v": 1, "channel": channel, "posts": got, "thread": thread}, got

    def threads_read(self) -> list[str]:
        return [a["thread"] for a in self.asked if a.get("thread")]


# The bridge's bots, as its copies carry them: a Mattermost bot's id, never an agent's NATS name. The bridge's bot
# records name the session's own (MY_BOT) and another agent's (OTHER_BOT); nothing names NO_BOT.
BOT_PREFIX, OTHER = "bb-", "other-agent"
MY_BOT, OTHER_BOT, NO_BOT = "w" * 26, "o" * 26, "u" * 26


def bot_records(fake: Any) -> None:
    """The bridge's signal names its bot prefix, and its bot records the two agents' bots (RT-6.44 step 3)."""
    fake.prefixes["home"] = BOT_PREFIX
    for agent, bot in ((ME, MY_BOT), (OTHER, OTHER_BOT)):
        fake.records_by_bot_id[bot] = natsbus.BotRecord(agent, bot, f"{BOT_PREFIX}{agent}", "c" * 26, 1e12)


def copy_raw(mm: str, nats_id: str, at_ms: int, kind: str = "", by: str = MY_BOT) -> dict[str, Any]:
    """The bridge's copy of the NATS post `nats_id`, as its history answers it: under the agent's own bot (its
    Mattermost bot's id, as a real copy carries it)."""
    props = {f"{P}nats_id": nats_id} | ({f"{P}a2a_kind": kind} if kind else {})
    return {"id": mm, "channel_id": WORK, "user_id": by, "root_id": "", "type": "", "message": "a post",
            "create_at": at_ms, "anchor": "", "bot": True, "props": props}


def now_ms() -> int:
    return int(time.time() * 1000)


def post_body(mm: str = MM, text: str = f"@{ME} please look", **more: Any) -> bytes:
    return json.dumps({"v": 1, "kind": "post", "text": text, "name": "dembaca", "mm": mm, **more}).encode()


def reaction_body(ref: int, emoji: str = "+1", kind: str = "reaction") -> bytes:
    return json.dumps({"v": 1, "name": "dembaca", "kind": kind, "mm": "q" * 26, "emoji": emoji, "ref": ref}).encode()


def person_raw(at_ms: int, mm: str = MM, text: str = f"@{ME} please look", root: str = "") -> dict[str, Any]:
    """A person's post as the bridge's history answers it."""
    return {"id": mm, "channel_id": WORK, "user_id": HUMAN, "create_at": at_ms, "message": text,
            "anchor": "dembaca", "root_id": root}


class Proc:
    port: NatsPort
    fake: Any
    client: Any
    inbox: WebSocketInbox
    bus: NatsBus
    backlog: Backlog
    _cseq: int = 0

    async def deliver(self, sseq: int, body: bytes, *, age: float = 600.0, pending: int = 0,
                      subject: str = "bus.hu.home.dembaca", headers: Mapping[str, str] | None = None) -> None:
        """One delivery of this process's people consumer of home: stream sequence `sseq`, stored `age` s ago,
        with the bridge's `headers` (Cb-Edited: its catch-up read the post after it was edited, RT-6.42 step 1)."""
        self._cseq += 1
        reply = (f"$JS.ACK.BUS.{self.bus.name}_hu_home.1.{sseq}.{self._cseq}."
                 f"{int((time.time() - age) * 1e9)}.{pending}")
        await self.bus._on_person_deliver("home", subject, reply, body, headers)

    async def verdict(self) -> None:
        """The backlog's verdict (RT-6.65 step 4), the record of this login read."""
        b = self.backlog
        if b.cuts_id:
            b.cut = (b.cuts_id, frozenset())
        self.bus._see(time.time())  # the server's now, as a presence or any other delivery tells it
        await self.bus._backlog_tick()

    async def items(self, sec: float = 0.4) -> list[dict[str, Any]]:
        """What wait_for_events hands to the agent until nothing comes, as the tool's items."""
        out: list[dict[str, Any]] = []
        while got := await self.inbox.wait_for_events(timeout_sec=sec, max_events=10):
            out += await server._event_items(got)
        return out

    async def end(self, how: str = "bye") -> None:
        """The process ends: with a clean `bye`, or killed (the marks file as the last hand-over left it)."""
        if how == "bye":
            await self.bus.stop()  # not connected: the durable mark written all the same
            self.backlog.bye()
        await self.inbox.close()


def process(monkeypatch: pytest.MonkeyPatch, path: Path, history: History | None = None,
            guests: tuple[str, ...] = (), skew: float = 0.0) -> Proc:
    """One server process of the session (no bot, ADR-032): its port and inbox, its bus and its backlog wired as
    nats_port does (`_backlog_of`, `use_bus`), the first login done."""
    port, _inner, fake = _world(monkeypatch)
    bot_records(fake)
    port._people_ids["home"] = WORK
    port._history = history if history is not None else Threads([])  # type: ignore[method-assign]
    stats.set_user(ME)
    port.ask_source = server._open_asks  # server.wire_nats
    client = compose.Remembered(port)  # type: ignore[arg-type]
    inbox = WebSocketInbox(client=client, watched_channel_ids={WORK},  # type: ignore[arg-type]
                           source=NatsEvents(port))
    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_inbox", inbox)
    assert identity.key_now(port) == ME
    bus, _ = _unit_bus(guests=guests) if guests else _unit_bus()
    now = time.time()
    b = Backlog(path, nats_port._open_ask_seqs(ME, now), now)
    bus.backlog = fake.backlog = b
    bus._on_person = port._on_person
    bus.on_people_off = port._on_people_off
    bus.on_answer = port._on_console_answer
    attested(bus)
    bus._presence_read = True
    # the echo of its own presence came back: the server's clock is known, `skew` s ahead of the host's
    bus._echo = (now + skew, time.monotonic(), now, now)
    b.next_cuts(now)
    b.logged_in(now)
    p = Proc()
    p.port, p.fake, p.client, p.inbox, p.bus, p.backlog = port, fake, client, inbox, bus, b
    return p


async def first(monkeypatch: pytest.MonkeyPatch, path: Path, history: History | None = None) -> Proc:
    """Process 1: a person's post 40 of twenty minutes ago handed over (the durable mark at 40, the home's read mark
    at that post), nothing else."""
    p = process(monkeypatch, path, history)
    await p.inbox.ensure_connected()
    await p.deliver(40, post_body("a" * 26, "the first one"), age=1200)
    await p.verdict()
    assert [i["post"]["id"] for i in await p.items()] == ["a" * 26]
    assert backlog.load_marks(path).seq == {"home": 40}
    return p


def old_crash(path: Path) -> None:
    """The last sign of life two hours ago, no `bye`: the consumer's inactivity hour is over, it is gone."""
    m = backlog.load_marks(path)
    m.at, m.clean = time.time() - 2 * HOUR, False
    backlog.save_marks(path, m)


def ended(path: Path, ago: float = 1200.0) -> None:
    """The previous process's last sign of life `ago` s back, a `bye` or none as it was: what the bridge's history
    holds from after it is from while the session was off (`NatsPort._floor_ms`)."""
    m = backlog.load_marks(path)
    m.at = time.time() - ago
    backlog.save_marks(path, m)


async def away(monkeypatch: pytest.MonkeyPatch, path: Path, how: str, history: History | None = None) -> None:
    """Process 1 ran and ended: `bye` (the login service deletes its consumers at once), `gone` (killed, more than
    the consumer's hour ago) or `crash` (killed just now: the consumer still runs)."""
    p1 = await first(monkeypatch, path, history)
    await p1.end("bye" if how == "bye" else "kill")
    if how == "gone":
        old_crash(path)


async def back(monkeypatch: pytest.MonkeyPatch, path: Path, history: History | None = None) -> Proc:
    """The next process, its inbox open."""
    p = process(monkeypatch, path, history)
    await p.inbox.ensure_connected()
    return p


def lean(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: v for k, v in i.items() if k != "post"} | {"id": i["post"]["id"]} for i in items]


# --- the mention comes back, once --------------------------------------------------------------------

@pytest.mark.parametrize("how", ["bye", "gone"])
async def test_a_persons_mention_from_while_the_session_was_off_arrives_once_replayed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str) -> None:
    """RT-6.65 (#1645): after a clean exit (the consumers deleted at once) and after more than the consumer's hour
    (it is gone): the next process's hello starts the people after the durable mark 40, the mention 41 comes with
    `replayed` and, though only ten minutes old, `stale`: the agent asks first. A second restart brings nothing
    again."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, how)
    p2 = process(monkeypatch, path)
    assert p2.backlog.starts() == {"home": 40} and not p2.backlog.fresh
    await p2.inbox.ensure_connected()
    await p2.deliver(41, post_body())
    await p2.verdict()
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
    asks_first(items[0])
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()

    p3 = process(monkeypatch, path)
    assert p3.backlog.starts() == {"home": 41}
    await p3.inbox.ensure_connected()
    await p3.deliver(41, post_body())  # a start by time repeats it: no part of the backlog
    await p3.verdict()
    assert await p3.items() == []
    await p3.end()


@pytest.mark.parametrize(("age", "comes"), [
    (300.0, True),
    (23 * HOUR, True),
    (25 * HOUR, True),
    (13 * DAY, True),
    (15 * DAY, False),
])
async def test_a_mention_read_back_is_never_trusted_whatever_its_age(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                    age: float, comes: bool) -> None:
    """RT-6.65 (#1645): no age makes a mention from while the session was off an instruction. Five minutes old or
    thirteen days, it comes `replayed` and `stale`, never `from_trusted_human`, with the hint to ask the person
    first; past 14 days (by now minus the event's server time, `Item.at`) it is not delivered. The durable mark
    passes it either way. It still wakes the agent it names, a worker with the gate on (RT-6.16) too: only the
    item is marked down."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = await back(monkeypatch, path)
    assert await server.gate.active(p2.client)
    await p2.deliver(41, post_body(), age=age)
    await p2.verdict()
    items = await p2.items()
    if not comes:
        assert items == []
    else:
        assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
        (item,) = items
        asks_first(item)
        assert "ask" in item[STALE_HINT].lower()
        assert await server._push_addressed(dict(item), unsure=False) is True, "it wakes the agent it names"
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()


# --- which kinds come back ---------------------------------------------------------------------------

async def _own_post(p: Proc) -> int:
    post = await p.client.post("status: the build is green", channel_id=WORK)
    await server._posted(p.client, post)
    got = parse_post_id(post.id)
    assert got is not None
    return got[1]


async def test_a_reply_in_the_agents_own_thread_comes_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645): a person's reply under a post of the agent itself (the bridge's `root`: that post's stream
    sequence), written while the session was off, comes back as a mention does, `stale`; it names nobody."""
    path = tmp_path / "m.json"
    p1 = await first(monkeypatch, path)
    own = await _own_post(p1)
    await p1.end()
    p2 = await back(monkeypatch, path)
    await p2.deliver(own + 1, post_body(MM_REPLY, "and the tests?", root=own, mm_root=MM_COPY))
    await p2.verdict()
    items = await p2.items()
    assert [i["id"] for i in lean(items)] == [MM_REPLY], lean(items)
    asks_first(items[0])
    # the mark holds no wake back: a reply in the agent's thread wakes it, stale or not (RT-6.12 step 3)
    assert channel.wake_reason(items[0], coordinator=False, in_my_thread=True) == channel.ADDRESSED
    await p2.end()


async def test_what_is_not_for_the_agent_does_not_come_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 4 (#1645): after a clean end a plain home post, a reply in a thread that is not the agent's, a
    remark (a reaction on no ask), a withdrawal, a console answer to no open ask and a verdict on a permission
    prompt do not come back; the durable mark passes them all."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = await back(monkeypatch, path, Threads([person_raw(now_ms() - HOUR_MS, "e" * 26, "who is in for lunch?")]))
    verdict = {"v": 1, "kind": "verdict", "agent": p2.bus.name, "request": "abcde", "behavior": "deny"}
    answer = {"v": 1, "kind": "answer", "ask": 33, "choice": "go", "card": "0" * 64, "name": "dembaca"}
    rows: list[tuple[bytes, str]] = [
        (post_body("b" * 26, "lunch at twelve?"), "bus.hu.home.dembaca"),
        (post_body("d" * 26, "me too", mm_root="e" * 26), "bus.hu.home.dembaca"),
        (reaction_body(33, "eyes"), "bus.hu.home.dembaca"),
        (reaction_body(33, "eyes", "unreaction"), "bus.hu.home.dembaca"),
        (reaction_body(33, "+1"), "bus.hu.home.dembaca"),  # a 👍 on a post that is no open ask
        (json.dumps(answer).encode(), "bus.ans.home.dembaca"),
        (json.dumps(verdict).encode(), "bus.ans.home.dembaca"),
    ]
    for n, (body, subject) in enumerate(rows):
        await p2.deliver(41 + n, body, pending=len(rows) - 1 - n, subject=subject)
    await p2.verdict()
    assert lean(await p2.items()) == []
    assert backlog.load_marks(path).seq == {"home": 40 + len(rows)}
    await p2.end()


@pytest.mark.parametrize("how", ["bye", "gone", "crash"])
async def test_a_verdict_on_a_permission_prompt_never_comes_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                 how: str) -> None:
    """RT-6.65 (#1645), RT-6.13: a console verdict from while the session was off reaches no permission relay of the
    next process: after a clean end, after the consumer's hour and after a crash of a moment ago alike."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, how)
    p2 = await back(monkeypatch, path)
    got: list[Any] = []
    p2.bus.on_verdict = got.append
    verdict = {"v": 1, "kind": "verdict", "agent": p2.bus.name, "request": "abcde", "behavior": "deny"}
    await p2.deliver(41, json.dumps(verdict).encode(), subject="bus.ans.home.dembaca")
    await p2.verdict()
    assert got == [] and await p2.items() == []
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()


# --- an old approval does not come alive ------------------------------------------------------------

ASK_SEQ = 30
ASK = f"n1:home:{ASK_SEQ}"


async def test_a_reply_to_an_ask_older_than_24_h_approves_nothing(monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    """RT-6.65 (#1645), RT-6.11 step 5: the ask is 25 h old when the session returns; the person's "go ahead" in
    its thread, written while it was off, is not lost and approves nothing: it arrives `replayed` and `expired`
    (or without `from_trusted_human`), and the ask is not answered by it."""
    path = tmp_path / "m.json"
    p1 = await first(monkeypatch, path)
    asks.add(ME, ASK, "dembaca", ASK, title="Merge #42?", at=time.time() - 25 * HOUR, answers=["go", "no-go"])
    await p1.end()
    p2 = await back(monkeypatch, path)
    assert p2.backlog.starts() == {"home": 40}  # no open ask under 24 h: the durable mark alone
    await p2.deliver(41, post_body(MM_REPLY, "go ahead", root=ASK_SEQ, mm_root=MM_COPY), age=HOUR)
    await p2.verdict()
    items = await p2.items()
    assert [i["id"] for i in lean(items)] == [MM_REPLY], lean(items)
    (item,) = items
    assert item["post"]["root_id"] == ASK and item.get("replayed") is True
    assert item.get("expired") is True or item["from_trusted_human"] is False
    assert asks.chosen_answers(ME).get(ASK, "") == ""
    await p2.end()


async def test_a_thumbs_up_on_an_ask_older_than_24_h_does_not_come_back(monkeypatch: pytest.MonkeyPatch,
                                                                        tmp_path: Path) -> None:
    """RT-6.65 step 4 (#1645): a 👍 from while the session was off on an ask past its 24 h is no answer to an open
    ask: after a clean end it is not handed on, and approves nothing."""
    path = tmp_path / "m.json"
    p1 = await first(monkeypatch, path)
    asks.add(ME, ASK, "dembaca", ASK, title="Merge #42?", at=time.time() - 25 * HOUR, answers=["go", "no-go"])
    await p1.end()
    p2 = await back(monkeypatch, path)
    await p2.deliver(41, reaction_body(ASK_SEQ), age=HOUR)
    await p2.verdict()
    items = await p2.items()
    assert not [i for i in items if i.get("answer") and not i.get("expired") and i["from_trusted_human"]], lean(items)
    assert asks.chosen_answers(ME).get(ASK, "") == ""
    await p2.end()


# --- an answer to an open ask keeps its own rules ------------------------------------------------------

@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("path_", ["the consumer", "the history"])
async def test_a_reply_to_an_open_ask_from_while_the_session_was_off_keeps_its_rules(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, path_: str, edited: bool) -> None:
    """RT-6.65 steps 5 and 8 (#1645), RT-6.11: "always ask first" is not for an answer to an ask that is still
    open. The session asked an hour ago and ended; the person's "go ahead" in the ask's thread, written while it
    was off, comes `replayed` under the ask and as the usual rules judge it: `from_trusted_human`, not `stale`,
    not `expired`. By the people's consumer, and by the bridge's history.

    RT-6.42 step 1: a yes counts only from a post never edited, a no always. The person edited the reply while the
    session was off, and the bridge read it only after the edit: by the consumer with its Cb-Edited header, by the
    history with its edit_at. It reaches the agent all the same, `edited` and `not_approver`, with `edited_hint`;
    the ask stays open and its yes is noted as no answer."""
    path = tmp_path / "m.json"
    history = Threads([])
    p1 = await first(monkeypatch, path, history)
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42 into main", human="dembaca",
                                            answers=["go", "no-go"]))
    ask = str(out["ask"])
    await p1.end()
    ended(path)
    got = parse_post_id(ask)
    assert got is not None and ask in asks.open_asks(ME)
    history.posts.append(ask_copy(ask, now_ms() - HOUR_MS))
    if path_ == "the consumer":
        p2 = await back(monkeypatch, path, history)
        edit = {natsbus.EDITED_HEADER: str(now_ms() - 300_000)} if edited else None
        await p2.deliver(got[1] + 1, post_body(MM_REPLY, "go ahead", root=got[1], mm_root=MM_COPY), headers=edit)
        await p2.verdict()
    else:
        raw = person_raw(now_ms() - 600_000, MM_REPLY, "go ahead", root=MM_COPY)
        history.posts.append(raw | ({"edit_at": now_ms() - 300_000} if edited else {}))
        p2 = process(monkeypatch, path, history)
        await _history_read(p2)
    (item,) = [i for i in await p2.items() if i["post"]["id"] == MM_REPLY]
    assert item.get("replayed") is True and item["post"]["root_id"] == ask
    assert item["from_trusted_human"] is True and item.get("trusted_human")
    assert STALE not in item and STALE_HINT not in item and "expired" not in item
    assert bool(item["post"].get("edited")) is edited and bool(item.get("edited")) is edited
    assert bool(item.get("not_approver")) is edited
    assert item.get("edited_hint") == (server.EDITED_HINT if edited else None)
    assert channel.notification(item)["meta"].get("edited_hint") == (server.EDITED_HINT if edited else None)
    assert ask in asks.open_asks(ME) and bool(asks.waiting(ME)) is edited
    await p2.end()


# --- the verdicts and their hints ----------------------------------------------------------------------

async def _no_read(_channel: str, _root: str) -> comeback.Thread:
    raise AssertionError("no thread is read here")


@pytest.mark.parametrize(("entry", "verdict"), [
    (comeback.Entry("p", 300.0, True), comeback.Verdict(True, comeback.AWAY)),
    (comeback.Entry("p", 13 * DAY, True), comeback.Verdict(True, comeback.AWAY)),
    (comeback.Entry("p", 15 * DAY, True), comeback.DROP),
    (comeback.Entry("p", 300.0, False), comeback.DROP),                                # a plain post of the consumer
    (comeback.Entry("p", 300.0, False, plain=True), comeback.Verdict(True, comeback.AWAY)),  # the history's, or today's
    (comeback.Entry("p", 15 * DAY, False, plain=True), comeback.DROP),
    (comeback.Entry("p", 300.0, False, reply=True, local=comeback.Thread(comeback.MINE)),
     comeback.Verdict(True, comeback.AWAY)),
    (comeback.Entry("p", 300.0, False, reply=True, local=comeback.Thread(comeback.NOT_MINE)), comeback.DROP),
    (comeback.Entry("p", 300.0, True, reply=True, local=comeback.Thread(comeback.NOT_MINE)),
     comeback.Verdict(True, comeback.AWAY)),
    (comeback.Entry("p", 300.0, True, reply=True, local=comeback.Thread(comeback.OVER)),
     comeback.Verdict(True, comeback.UNMATCHED)),
    (comeback.Entry("p", 300.0, False, reply=True, local=comeback.Thread(comeback.CLOSED_ASK)),
     comeback.Verdict(True, comeback.ASK)),
    (comeback.Entry("p", 300.0, False, reply=True), comeback.Verdict(True, comeback.UNMATCHED)),  # nothing to read by
    # an answer to an open ask is not this rule's: the usual ones judge it, at any age the stream holds
    (comeback.Entry("p", 300.0, False, reply=True, local=comeback.Thread(comeback.OPEN_ASK, "n1:home:30")),
     comeback.Verdict(True, "", "n1:home:30")),
    (comeback.Entry("p", 2 * DAY, False, reply=True, local=comeback.Thread(comeback.OPEN_ASK, "n1:home:30")),
     comeback.Verdict(True, "", "n1:home:30")),
    (comeback.Entry("p", 300.0, True, cut=True, reply=True, local=comeback.Thread(comeback.OPEN_ASK, "n1:home:30")),
     comeback.Verdict(True, comeback.UNSURE, "n1:home:30")),
])
async def test_the_verdict_on_a_post_from_while_the_session_was_off(entry: comeback.Entry,
                                                                    verdict: comeback.Verdict) -> None:
    """RT-6.65 step 8 (#1645): what comes is `stale`, whatever its age, with the reason for its hint; only a reply
    in the thread of an open ask comes without, and nothing past 14 days."""
    assert await comeback.judge([entry], comeback.Reads(_no_read)) == {"p": verdict}


def test_the_hint_of_a_post_from_while_the_session_was_off_says_to_ask_first() -> None:
    """RT-6.65 step 8 (#1645): the hint the agent reads with a `stale` post: written while this session was off,
    no instruction and no approval, a plain question may be answered, and before acting the agent asks the person
    whether it still holds. Every reason has a hint, and each says to ask the person before acting."""
    hint = comeback.HINTS[comeback.AWAY].lower()
    for words in ("while this session was off", "no instruction", "no approval", "plain question",
                  "before you act on it", "ask the person", "still holds"):
        assert words in hint, words
    assert set(comeback.HINTS) == {comeback.AWAY, comeback.UNMATCHED, comeback.ASK, comeback.UNJUDGED,
                                   comeback.UNSURE}
    assert all("ask the person" in h.lower() and "while this session was off" in h.lower()
               for h in comeback.HINTS.values())
    assert server._stale_marks(nats_port.PostEvent(post=nats_port.Post(id=MM), channel_type=None, edited=False,
                                                   stale=comeback.AWAY)) == {
        "stale": True, "stale_hint": comeback.HINTS[comeback.AWAY]}


# --- changed channels, a new agent --------------------------------------------------------------------

async def test_the_position_of_a_channel_no_longer_served_is_not_kept(tmp_path: Path) -> None:
    """RT-6.65 step 1 (#1645): process 1 served home and the guest channel ops; process 2 serves home alone. Its
    hello names no start for ops, and the kept position of ops goes: a later process that serves ops again starts
    its people there with new messages, never with the posts of the time in between."""
    path = tmp_path / "m.json"
    b1 = Backlog(path, {})
    b1.handled("home", 40)
    b1.handled("ops", 12)
    b1.bye()

    def bus_of(guests: tuple[str, ...]) -> NatsBus:
        bus = NatsBus(NatsSettings(servers=("nats://127.0.0.1:1",), home="home", guests=guests), FakeLogin(),
                      "alice", lambda e: None)
        bus.backlog = Backlog(path, {})
        bus.backlog.serves(bus.channels)  # as nats_port._backlog_of does
        return bus

    bus2 = bus_of(())
    assert bus2._backlog_cuts()
    since = bus2._hello_since()
    assert since[natsbus.HU_SINCE + "home"] == (40, 0) and natsbus.HU_SINCE + "ops" not in since
    assert bus2._backlog_task is not None
    bus2._backlog_task.cancel()
    await bus2.stop()
    assert bus2.backlog is not None
    bus2.backlog.bye()
    assert backlog.load_marks(path).seq == {"home": 40}

    bus3 = bus_of(("ops",))
    bus3._backlog_cuts()
    assert natsbus.HU_SINCE + "ops" not in bus3._hello_since()
    if bus3._backlog_task is not None:
        bus3._backlog_task.cancel()


async def test_a_brand_new_agent_gets_nothing_old(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645), RT-6.42 step 9: no marks file and no read mark: the first hello names no start for the
    people, and the home's posts of people from before this process, a mention among them, do not reach the agent
    by the bridge's history either when an agent's post makes the backfill read the home."""
    path = tmp_path / "m.json"
    at = now_ms() - 2 * 3_600_000
    history = History([person_raw(at, MM), person_raw(at + 1000, "b" * 26, "lunch at twelve?")])
    p = process(monkeypatch, path, history)
    assert p.backlog.starts() == {} and p.bus._backlog_since() == {}
    assert not [k for k in p.bus._hello_since() if k.startswith(natsbus.HU_SINCE)]
    await p.port._on_event(Event("home", ALICE, 10, time.time(), Message("post", "nothing for you")))
    items = await p.items()
    assert [i["id"] for i in lean(items) if i["id"] in (MM, "b" * 26)] == [], lean(items)
    await p.end()


async def test_the_own_dm_mark_is_no_trace_of_an_earlier_process(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645) with RT-6.36 step 7 (#1640): the first post a new process hands over sets its `@dm`
    read mark. That mark is this process's own: a new agent with no trace of an earlier one still gets no
    person's post from before its start, at the first read of the home and at the one a reconnect makes."""
    at = now_ms() - 2 * 3_600_000
    history = History([person_raw(at, MM), person_raw(at + 1000, "b" * 26, "lunch at twelve?")])
    p = process(monkeypatch, tmp_path / "m.json", history)
    assert not watermark.read(ME)
    await _history_read(p)
    assert watermark.DM_LANE in watermark.read(ME), "the process's own mark is written"
    old = [i["id"] for i in lean(await p.items()) if i["id"] in (MM, "b" * 26)]
    await p.inbox._backfill()  # the read of the home, as a reconnect makes it
    old += [i["id"] for i in lean(await p.items()) if i["id"] in (MM, "b" * 26)]
    assert old == [] and p.port._floor_ms() == p.port._born_ms
    await p.end()


async def test_the_sessions_start_is_no_trace_of_an_earlier_process(monkeypatch: pytest.MonkeyPatch,
                                                                   tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645) with #1670: the session's start (`@born`) in the read marks' file is no read mark. A
    new agent whose server wrote it before the port asked what an earlier process left still gets no person's
    post from before its start."""
    at = now_ms() - 2 * 3_600_000
    history = History([person_raw(at, MM), person_raw(at + 1000, "b" * 26, "lunch at twelve?")])
    watermark.born(ME, now_ms())
    assert set(watermark.read(ME)) == {watermark.BORN}
    p = process(monkeypatch, tmp_path / "m.json", history)
    await _history_read(p)
    old = [i["id"] for i in lean(await p.items()) if i["id"] in (MM, "b" * 26)]
    assert old == [] and p.port._floor_ms() == watermark.at(ME, watermark.BORN)
    await p.end()


async def test_the_sessions_start_alone_keeps_what_came_since_it(monkeypatch: pytest.MonkeyPatch,
                                                                 tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645) with #1670: a session started again of which only its start (`@born`) is kept gets
    the mention written since that start, and none from before it."""
    born = now_ms() - 2 * 3_600_000
    history = History([person_raw(born - 1000, "b" * 26), person_raw(born + 1000, MM)])
    watermark.born(ME, born)
    p = process(monkeypatch, tmp_path / "m.json", history)
    await _history_read(p)
    assert [i["id"] for i in lean(await p.items()) if i["id"] in (MM, "b" * 26)] == [MM]
    await p.end()


# --- the bridge's history as the second path ---------------------------------------------------------

async def _history_read(p: Proc) -> None:
    """An agent's post past the NATS lane's mark makes the backfill read the home, and with it the bridge's
    history of people's posts, a day back."""
    await p.port._on_event(Event("home", ALICE, 90, time.time(), Message("post", "nothing for you")))


async def test_a_persons_post_from_before_the_process_read_from_the_history_is_replayed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645): the people's consumer brings nothing (its position was cut), the bridge's history holds the
    mention from ten minutes before this process: it arrives `replayed` and `stale`, as the consumer's."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    history.posts.append(person_raw(now_ms() - 600_000))
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    got = [i for i in await p2.items() if i["post"]["id"] == MM]
    assert len(got) == 1 and got[0]["kind"] == "mention"
    asks_first(got[0])
    await p2.end()


async def test_a_persons_post_of_this_process_read_from_the_history_is_not_replayed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645): written after this process began and read by the backfill before the consumer brought it:
    a live post, no `replayed`."""
    path = tmp_path / "m.json"
    history = History([])
    await away(monkeypatch, path, "bye", history)
    p2 = process(monkeypatch, path, history)
    history.posts.append(person_raw(now_ms() + 5))
    await _history_read(p2)
    got = [i for i in await p2.items() if i["post"]["id"] == MM]
    assert len(got) == 1 and "replayed" not in got[0] and got[0]["from_trusted_human"] is True
    await p2.end()


@pytest.mark.parametrize("order", ["history first", "consumer first"])
async def test_the_same_mention_by_both_paths_in_one_process_arrives_once(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, order: str) -> None:
    """RT-6.65 (#1645): the mention from while the session was off stands in the bridge's history and comes from the
    people's consumer: one item, `replayed`, whichever path is first."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    history.posts.append(person_raw(now_ms() - 600_000))
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    first_items: list[dict[str, Any]] = []
    if order == "history first":
        first_items = await p2.items()  # the inbox opens: the backfill reads the history
    await p2.deliver(41, post_body())
    await p2.verdict()
    got = [i for i in first_items + await p2.items() if i["post"]["id"] == MM]
    assert len(got) == 1, lean(got)
    assert got[0].get("replayed") is True
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()


@pytest.mark.parametrize("how", ["bye", "crash"])
async def test_a_mention_the_history_handed_over_does_not_come_again_from_the_consumer_in_the_next_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str) -> None:
    """RT-6.65 (#1645): process 2 hands the mention over from the bridge's history and ends before the people's
    consumer delivered it (the durable mark still before it); process 3's consumer starts after that mark and
    brings it: handed over already, it does not reach the agent twice."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, how, history)
    ended(path)
    history.posts.append(person_raw(now_ms() - 600_000))
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    assert [i["post"]["id"] for i in await p2.items() if i["post"]["id"] == MM] == [MM]
    assert backlog.load_marks(path).seq == {"home": 40}
    await p2.end("bye" if how == "bye" else "kill")

    p3 = await back(monkeypatch, path, history)
    assert p3.backlog.starts() == {"home": 40}
    await p3.deliver(41, post_body())
    await p3.verdict()
    again = [i for i in await p3.items() if i["post"]["id"] == MM]
    assert again == [], lean(again)
    await p3.end()


async def test_a_mention_the_consumer_handed_over_does_not_come_again_from_the_history_in_the_next_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645): process 2 hands the mention over from the people's consumer; process 3's backfill reads the
    bridge's history, which holds it under Mattermost's own time, two seconds past the NATS server's (Mattermost's
    clock ahead), so past the read mark the hand-over left: the read brings it, and only the marks file's `told`
    keeps it from reaching the agent twice (at the very same time the read mark alone would)."""
    ahead_ms = 2000
    path = tmp_path / "m.json"
    history = History([])
    await away(monkeypatch, path, "crash", history)  # a crash of a moment ago: this head reads the post back
    p2 = await back(monkeypatch, path, history)
    stored = time.time() - 600
    await p2.deliver(41, post_body(), age=time.time() - stored)
    await p2.verdict()
    assert [i["post"]["id"] for i in await p2.items()] == [MM]
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()

    history.posts.append(person_raw(int(stored * 1000) + ahead_ms))
    p3 = process(monkeypatch, path, history)
    asked: list[list[str]] = []
    real = p3.inbox._queues

    async def queues(post: Any, channel_type: str) -> bool:
        asked.append([post.id, str(post.id in p3.inbox._seen_ids)])
        return await real(post, channel_type)

    monkeypatch.setattr(p3.inbox, "_queues", queues)
    await p3.port._on_event(Event("home", ALICE, 91, time.time(), Message("post", "nothing for you")))
    again = [i for i in await p3.items() if i["post"]["id"] == MM]
    assert again == [], lean(again)
    assert [MM, "True"] in asked, f"the read brought it past the read mark, and `told` names it: {asked}"
    await p3.end()


# --- a late reply whose ask cannot be matched ------------------------------------------------------

async def _old_ask(p: Proc) -> str:
    """An ask of this session to dembaca, 25 h old by its record."""
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42 into main", human="dembaca",
                                            answers=["go", "no-go"]))
    ask = str(out["ask"])
    asks.resolve(ME, ask)
    asks.add(ME, ask, "dembaca", ask, title="Merge #42?", at=time.time() - 25 * HOUR, answers=["go", "no-go"])
    return ask


def ask_copy(ask: str, at_ms: int) -> dict[str, Any]:
    return copy_raw(MM_COPY, ask, at_ms, "ask") | {"message": "ask: Merge #42?"}


class Window(Threads):
    """A bridge whose channel read no longer reaches `out` (a copy past its pages), while the thread's read does."""

    out: tuple[str, ...] = ()

    async def __call__(self, channel: str, *, since: int | None = None, thread: str = "",
                       limit: int = 200) -> tuple[Mapping[str, Any], list[Any]]:
        last, got = await super().__call__(channel, since=since, thread=thread, limit=limit)
        if thread:
            return last, got
        kept = [p for p in got if p["id"] not in self.out]
        return {**last, "posts": kept}, kept


async def _late_reply(monkeypatch: pytest.MonkeyPatch, path: Path, history: History) -> tuple[Proc, str]:
    """Process 1 asked 25 h ago and ended; the person's "go ahead" in the ask's thread is ten minutes old and
    stands in the bridge's history with the ask's copy. Returns process 2, its history read, and the ask."""
    p1 = await first(monkeypatch, path, history)
    ask = await _old_ask(p1)
    await p1.end()
    ended(path)
    at = now_ms() - 600_000
    history.posts += [ask_copy(ask, at - 25 * HOUR_MS), person_raw(at, MM_REPLY, "go ahead", root=MM_COPY)]
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    return p2, ask


@pytest.mark.parametrize("window", ["in the read", "past the read"])
async def test_a_late_reply_in_an_old_asks_thread_read_from_the_history_is_expired(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, window: str) -> None:
    """RT-6.65 step 8 (#1645), RT-6.11 step 5: a person's reply from before this process in the thread of an ask
    of the session's older than 24 h comes `replayed` and `expired`, under the ask, and answers nothing: where the
    channel's read holds the ask's copy, and where it no longer does (the thread is read once, and its root is the
    ask's copy)."""
    history = Window([])
    history.out = (MM_COPY,) if window == "past the read" else ()
    p2, ask = await _late_reply(monkeypatch, tmp_path / "m.json", history)
    got = [i for i in await p2.items() if i["post"]["id"] == MM_REPLY]
    assert len(got) == 1, "the reply is not lost"
    (item,) = got
    assert item.get("replayed") is True and item.get("expired") is True and item["post"]["root_id"] == ask
    assert STALE not in item
    assert history.threads_read() == ([MM_COPY] if window == "past the read" else [])
    assert asks.chosen_answers(ME).get(ask, "") == ""  # the ask's wait ends as with any expired answer: no choice
    await p2.end()


async def test_a_late_reply_whose_thread_cannot_be_read_is_not_trusted(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the channel's read no longer holds the ask's copy and the read of the thread fails
    (this bridge answers none): the reply arrives without `from_trusted_human`, `replayed` and `stale`, with the
    hint to ask again; it is not lost and answers no ask."""
    history = Window([])
    history.out = (MM_COPY,)
    monkeypatch.setattr(Threads, "__call__", History.__call__)  # a thread's read is answered as a channel's: no root
    p2, ask = await _late_reply(monkeypatch, tmp_path / "m.json", history)
    got = [i for i in await p2.items() if i["post"]["id"] == MM_REPLY]
    assert len(got) == 1, "the reply is not lost"
    (item,) = got
    assert item["from_trusted_human"] is False and item.get("replayed") is True and "trusted_human" not in item
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.UNMATCHED]
    assert "ask" in item[STALE_HINT].lower() and "expired" not in item
    assert ask not in asks._read_answered(ME) and asks.chosen_answers(ME).get(ask, "") == ""
    await p2.end()


@pytest.mark.parametrize("last", ["the ask", "a later post"])
async def test_a_late_reply_in_the_thread_of_an_ask_no_longer_open_is_stale_and_expired(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, last: str) -> None:
    """RT-6.65 step 8 (#1645): the ask was closed (resolve_ask) before the session went off; the person's reply
    in its thread, read back by the people's consumer, comes without `from_trusted_human`, `stale` and `expired`:
    where the ask is the session's last post (its kept record says an ask, its asks file no longer holds it: no
    read), and where it is not (the thread is read once: an ask under the session's own bot)."""
    path = tmp_path / "m.json"
    history = Threads([])
    p1 = await first(monkeypatch, path, history)
    ask = await _old_ask(p1)
    asks.resolve(ME, ask)
    if last == "a later post":
        await _own_post(p1)
    await p1.end()
    got = parse_post_id(ask)
    assert got is not None
    history.posts.append(ask_copy(ask, now_ms() - 25 * HOUR_MS))
    p2 = await back(monkeypatch, path, history)
    await p2.deliver(got[1] + 1, post_body(MM_REPLY, "go ahead", root=got[1], mm_root=MM_COPY), age=HOUR)
    await p2.verdict()
    (item,) = await p2.items()
    assert item["post"]["id"] == MM_REPLY and item.get("replayed") is True
    assert item["from_trusted_human"] is False and item.get("expired") is True
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.ASK]
    assert history.threads_read() == ([MM_COPY] if last == "a later post" else [])
    await p2.end()


async def _closed_ask_reply(monkeypatch: pytest.MonkeyPatch, path: Path, history: Threads,
                            keep: str) -> tuple[Proc, Proc, str]:
    """Process 1 asked, closed the ask (resolve_ask) and posted once more (the ask is not its last post), then
    ended; `keep` names what still knows the ask's thread. Returns both processes (the second's inbox open,
    nothing delivered yet) and the ask."""
    p1 = await first(monkeypatch, path, history)
    ask = await _old_ask(p1)
    asks.resolve(ME, ask)
    await _own_post(p1)
    if keep == "guest":
        server.ownpost.record_guest(ME, "home", p1.port.known_post(ask))  # the kept guest threads name its root
    await p1.end()
    history.posts.append(ask_copy(ask, now_ms() - 25 * HOUR_MS))
    return p1, await back(monkeypatch, path, history), ask


async def _reply_to(p: Proc, ask: str) -> dict[str, Any]:
    got = parse_post_id(ask)
    assert got is not None
    await p.deliver(got[1] + 5, post_body(MM_REPLY, "go ahead", root=got[1], mm_root=MM_COPY), age=HOUR)
    await p.verdict()
    (item,) = await p.items()
    assert item["post"]["id"] == MM_REPLY and item.get("replayed") is True
    return item


async def test_a_reply_under_a_closed_ask_in_a_kept_guest_thread_is_not_trusted(monkeypatch: pytest.MonkeyPatch,
                                                                                tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645, review finding 1): the ask no longer open is the root of a thread the session's
    kept guest threads name, whose list does not keep the root's kind. The thread is read once: an ask under
    the session's own bot that its asks file no longer holds, so the "go ahead" comes without
    `from_trusted_human`, `stale` and `expired`, never as the reply in a thread of the agent's."""
    history = Threads([])
    _p1, p2, ask = await _closed_ask_reply(monkeypatch, tmp_path / "m.json", history, "guest")
    assert ask in server.ownpost.guest_threads(ME) and p2.port.known_post(ask) is None
    item = await _reply_to(p2, ask)
    assert item["from_trusted_human"] is False and item.get("expired") is True
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.ASK]
    assert history.threads_read() == [MM_COPY], "read once, against the cap"
    await p2.end()


async def test_a_reply_in_a_kept_guest_thread_that_is_no_ask_is_the_agents(monkeypatch: pytest.MonkeyPatch,
                                                                           tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): a guest thread the session took part in whose root is another agent's post, no
    ask: read once, and the reply there comes back as in any thread of the agent's (`stale`, written while the
    session was off; not as one in a thread that was not matched)."""
    path = tmp_path / "m.json"
    history = Threads([copy_raw(MM_COPY, "n1:home:7", now_ms() - 2 * HOUR_MS, by=OTHER_BOT)])
    p1 = await first(monkeypatch, path, history)
    server.ownpost.record_guest(ME, "home", nats_port.Post(id="n1:home:7", message="DONE"))
    await p1.end()
    p2 = await back(monkeypatch, path, history)
    await p2.deliver(41, post_body(MM_REPLY, "fine by me", root=7, mm_root=MM_COPY))
    await p2.verdict()
    (item,) = await p2.items()
    assert item["post"]["id"] == MM_REPLY
    asks_first(item)
    assert history.threads_read() == [MM_COPY]
    await p2.end()


async def test_a_reply_under_a_closed_ask_the_memory_holds_is_not_trusted(monkeypatch: pytest.MonkeyPatch,
                                                                          tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645, review finding 1): the session's memory holds its own ask again (read back, as
    after a rewind for the foreign gate) while its asks file no longer does: the reply in its thread is in the
    thread of a closed ask, `stale` and `expired`, not in "a post of the agent's", and needs no read."""
    history = Threads([])
    p1, p2, ask = await _closed_ask_reply(monkeypatch, tmp_path / "m.json", history, "memory")
    got = parse_post_id(ask)
    assert got is not None
    own = p1.port.known_post(ask)
    assert own is not None and own.user_id == ME and own.kind == server.a2a.ASK
    p2.port._posts.setdefault("home", nats_port.OrderedDict())[got[1]] = p1.port._posts["home"][got[1]]
    assert ask not in asks.open_asks(ME) and p2.port.known_post(ask) is not None
    item = await _reply_to(p2, ask)
    assert item["from_trusted_human"] is False and item.get("expired") is True
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.ASK]
    assert history.threads_read() == []
    await p2.end()


@pytest.mark.parametrize("path_", ["the consumer", "the history"])
async def test_a_reply_under_a_copy_whose_sender_nothing_names_is_not_trusted(monkeypatch: pytest.MonkeyPatch,
                                                                              tmp_path: Path, path_: str) -> None:
    """RT-6.65 step 8 (#1645, review finding): the ask no longer open is not the session's last post, and the
    bot its copy stands under is one no record names (the bridge's record of the session's bot is gone): the
    thread is read once, and whose it is stays unknown. The "go ahead" there is neither dropped as a reply in
    somebody else's thread (the consumer's path) nor trusted as one (the history's): it comes `replayed` and
    `stale`, with the hint of a thread not matched, and approves nothing."""
    history = Threads([])
    p1, p2, ask = await _closed_ask_reply(monkeypatch, tmp_path / "m.json", history, "none")
    (copy,) = [p for p in history.posts if p["id"] == MM_COPY]
    copy["user_id"] = NO_BOT
    if path_ == "the consumer":
        item = await _reply_to(p2, ask)
    else:
        history.posts.append(person_raw(now_ms() - 600_000, MM_REPLY, "go ahead", root=MM_COPY))
        await _history_read(p2)
        await p2.inbox._backfill()
        (item,) = [i for i in await p2.items() if i["post"]["id"] == MM_REPLY]
    assert item.get("replayed") is True and item["from_trusted_human"] is False
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.UNMATCHED]
    assert history.threads_read() == [MM_COPY], "read once"
    assert asks.chosen_answers(ME).get(ask, "") == ""
    await p2.end()


# --- a crash after a part of the backlog was handed over (review finding) --------------------------

async def _killed_before_the_second(monkeypatch: pytest.MonkeyPatch, path: Path, seq: int, second: bytes,
                                    age: float, history: History | None = None) -> Proc:
    """The session was off for three days. Process 2 hands the mention at `seq` over (the durable position moves
    there, and what lies past it counts as today after a crash of its own); the post `second` after it still
    waits in its queue when it is killed. Returns process 3, started within the consumer's hour, which gets
    `second` again."""
    ended(path, ago=3 * DAY + HOUR)
    p2 = await back(monkeypatch, path, history)
    await p2.deliver(seq, post_body("b" * 26), age=3 * DAY, pending=1)
    await p2.deliver(seq + 1, second, age=age)
    await p2.verdict()
    got = await p2.inbox.wait_for_events(timeout_sec=0.4, max_events=1)
    assert [e.post.id for e in got] == ["b" * 26]
    m = backlog.load_marks(path)
    assert m.seq == {"home": seq} and m.today["home"] <= seq + 1 and not m.clean  # `second` counts as today
    await p2.end("kill")
    p3 = await back(monkeypatch, path, history)
    assert p3.backlog.fresh and p3.backlog.starts() == {"home": seq}
    await p3.deliver(seq + 1, second, age=age)
    await p3.verdict()
    return p3


async def test_an_old_mention_left_waiting_at_a_crash_comes_back_stale(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645, review finding): two mentions of three days ago. Process 2 hands the first over
    and is killed while the second waits; process 3 starts within the hour, where what lies past the position
    counts as today. The second is still one from while the session was off: `replayed` and `stale`, never
    `from_trusted_human`."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p3 = await _killed_before_the_second(monkeypatch, path, 41, post_body(), 3 * DAY)
    (item,) = await p3.items()
    assert item["post"]["id"] == MM
    asks_first(item)
    assert backlog.load_marks(path).seq == {"home": 42}
    await p3.end()


async def test_a_yes_under_a_closed_ask_left_waiting_at_a_crash_comes_back_stale(monkeypatch: pytest.MonkeyPatch,
                                                                                tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645, review finding): as above, the second post a "yes" of an hour ago in the thread of
    an ask of the session's no longer open: after the crash it is still judged by its thread, `stale` and
    `expired`, and approves nothing."""
    path = tmp_path / "m.json"
    history = Threads([])
    p1 = await first(monkeypatch, path, history)
    ask = await _old_ask(p1)
    asks.resolve(ME, ask)
    await p1.end()
    got = parse_post_id(ask)
    assert got is not None
    history.posts.append(ask_copy(ask, now_ms() - 25 * HOUR_MS))
    seq = max(41, got[1] + 1)
    yes = post_body(MM_REPLY, "yes", root=got[1], mm_root=MM_COPY)
    p3 = await _killed_before_the_second(monkeypatch, path, seq, yes, HOUR, history)
    (item,) = await p3.items()
    assert item["post"]["id"] == MM_REPLY and item.get("replayed") is True
    assert item["from_trusted_human"] is False and item.get("expired") is True
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.ASK]
    assert asks.chosen_answers(ME).get(ask, "") == ""
    await p3.end()


async def test_a_plain_post_left_waiting_at_a_crash_still_comes_back(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    """RT-6.65 steps 4 and 8, RT-6.6 step 5: the crash rule stays for what comes. A plain home post (no mention)
    that the process got live and had not handed over when it was killed goes on in the next one, started within
    the hour, whatever its kind; but not as it would have today: thirty seconds old, it is `replayed` and `stale`
    like every post from before this process. It still wakes the crown holder, marked `for_crown`."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = await back(monkeypatch, path)
    await p2.verdict()
    await p2.deliver(41, post_body(MM, "lunch at twelve?"), age=1.0)
    m = backlog.load_marks(path)
    assert m.seq == {"home": 40} and m.today == {"home": 41}
    await p2.end("kill")
    monkeypatch.setattr(server.lease, "plain_wake", lambda uid, author: server.lease.WAKE_CROWN)
    p3 = await back(monkeypatch, path)
    assert p3.backlog.fresh
    await p3.deliver(41, post_body(MM, "lunch at twelve?"), age=30.0)
    await p3.verdict()
    assert p3.backlog.off("home", 41) == backlog.TODAY
    (item,) = await _crown_items(p3)
    assert item["post"]["id"] == MM and item["kind"] == "watched_channel"
    asks_first(item)
    assert item.get("for_crown") is True, lean([item])
    assert await server._push_addressed(dict(item), unsure=False) is True, "it wakes the crown holder"
    await p3.end()


# --- a verdict that cannot be had on the consumer's path (review point c) ---------------------------

async def test_a_post_of_the_consumer_that_cannot_be_judged_comes_once_stale(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the verdict on a mention the people's consumer reads back cannot be had (the
    session's own names are not to be had). It is not lost to the retry (the port took its key before it asked):
    it comes at once, `replayed` and `stale` with the hint of its own (comeback.UNJUDGED), and once."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = await back(monkeypatch, path)
    calls = await _unjudged(monkeypatch, p2)
    await p2.deliver(41, post_body())
    await p2.verdict()
    items = await p2.items()
    assert calls, "the verdict was asked for"
    assert [i["post"]["id"] for i in items] == [MM], lean(items)
    (item,) = items
    assert item.get("replayed") is True and item["from_trusted_human"] is False and "trusted_human" not in item
    assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.UNJUDGED]
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.deliver(41, post_body())  # a repeat
    assert await p2.items() == []
    await p2.end()


# --- what the server does with a trusted author's post on its own (review finding 2) -----------------

@pytest.mark.parametrize("age", [600.0, 10 * DAY])
async def test_an_ask_mode_post_read_back_stale_switches_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                 age: float) -> None:
    """RT-6.65 step 8 (#1645, review finding 2), RT-6.25 step 2: a trusted human's `ask-mode coordinator` post
    that names the agent, written while the session was off. Ten minutes old or ten days, it comes back `stale`
    and switches nothing: the home's mode stays, and the post reaches the agent as data, without
    `from_trusted_human`."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    if age > DAY:
        ended(path, ago=age + HOUR)
    p2 = await back(monkeypatch, path)
    before = await server.askroute.mode(p2.client, ME)
    await p2.deliver(41, post_body(MM, f"ask-mode coordinator\n@{ME} from now on"), age=age)
    await p2.verdict()
    items = await p2.items()
    assert await server.askroute.mode(p2.client, ME) == before and before[0] == "direct"
    (item,) = items
    assert item["post"]["id"] == MM
    asks_first(item)
    await p2.end()


async def test_a_stale_post_is_shown_to_neither_the_ask_mode_nor_the_mandate(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645, review finding 2): the inbox asks neither `askroute.observe` nor `mandate.observe`
    about a post the people's consumer read back `stale`, two days old or ten minutes; a live one, written once
    the session is back, is shown to both as before."""
    import choirbus.websocket_inbox as wi

    seen: list[str] = []

    async def observe(_client: Any, post: Any, _uid: str) -> bool:
        seen.append(post.id)
        return False

    monkeypatch.setattr(wi.askroute, "observe", observe)
    monkeypatch.setattr(wi.mandate, "observe", observe)
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    ended(path, ago=3 * DAY)
    p2 = await back(monkeypatch, path)
    await p2.deliver(41, post_body(MM), age=2 * DAY, pending=1)   # two days old
    await p2.deliver(42, post_body("c" * 26), age=600.0)          # and one of ten minutes ago
    await p2.verdict()
    await p2.deliver(43, post_body("d" * 26), age=0.0)            # live: written now
    items = {i["post"]["id"]: i for i in await p2.items()}
    asks_first(items[MM])
    asks_first(items["c" * 26])
    assert items["d" * 26]["from_trusted_human"] is True and STALE not in items["d" * 26]
    assert "replayed" not in items["d" * 26]
    assert MM not in seen and "c" * 26 not in seen and seen.count("d" * 26) == 2, seen
    await p2.end()


@pytest.mark.parametrize("judged", [True, False])
async def test_a_stale_post_of_the_history_is_shown_to_neither_the_ask_mode_nor_the_mandate(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, judged: bool) -> None:
    """RT-6.65 step 8 (#1645, review finding 2), RT-6.25 step 2: the bridge's history brings a trusted human's
    `ask-mode coordinator` post of ten minutes ago (its read reaches a day back, so only a post that young). It
    comes `stale`, where the port judges it (comeback.AWAY) and where it cannot (comeback.UNJUDGED): the backfill
    shows it to neither `askroute.observe` nor `mandate.observe`, the home's mode stays, and the post reaches the
    agent as data."""
    import choirbus.websocket_inbox as wi

    seen: list[str] = []
    real = wi.askroute.observe

    async def observe(client: Any, post: Any, uid: str) -> bool:
        seen.append(post.id)
        return await real(client, post, uid)

    monkeypatch.setattr(wi.askroute, "observe", observe)
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    history.posts.append(person_raw(now_ms() - 600_000, "b" * 26, f"ask-mode coordinator\n@{ME} from now on"))
    p2 = process(monkeypatch, path, history)
    if not judged:
        await _unjudged(monkeypatch, p2)
    before = await server.askroute.mode(p2.client, ME)
    await _history_read(p2)
    items = [i for i in await p2.items() if i["post"]["id"] == "b" * 26]
    (item,) = items
    asks_first(item, comeback.AWAY if judged else comeback.UNJUDGED)
    assert "b" * 26 not in seen, "a stale post is shown to no observer"
    assert await server.askroute.mode(p2.client, ME) == before and before[0] == "direct"
    await p2.end()


# --- whose thread a reply hangs in ---------------------------------------------------------------------

async def _two_own_posts(p: Proc) -> int:
    """Two posts of the agent: the first is no longer its last one, so no kept list names it."""
    own = await _own_post(p)
    await _own_post(p)
    return own


async def test_a_reply_under_an_own_post_no_kept_list_names_is_matched_by_the_threads_read(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the reply hangs under a post of the agent that is neither its last post, its
    HELLO, a taken task thread nor a guest thread: the thread is read once from the bridge, its root is the copy
    of a NATS post under the session's own bot, and the reply comes back as one in the agent's thread (`stale`
    as written while the session was off, not as unmatched)."""
    path = tmp_path / "m.json"
    history = Threads([])
    p1 = await first(monkeypatch, path, history)
    own = await _two_own_posts(p1)
    await p1.end()
    history.posts.append(copy_raw(MM_COPY, f"n1:home:{own}", now_ms() - 2 * HOUR_MS))
    p2 = await back(monkeypatch, path, history)
    await p2.deliver(own + 5, post_body(MM_REPLY, "and the tests?", root=own, mm_root=MM_COPY), pending=1)
    await p2.deliver(own + 6, post_body("s" * 26, "one more thing", root=own, mm_root=MM_COPY))
    await p2.verdict()
    items = await p2.items()
    assert [i["id"] for i in lean(items)] == [MM_REPLY, "s" * 26], lean(items)
    for i in items:
        asks_first(i)
    assert history.threads_read() == [MM_COPY], "one read per thread"
    await p2.end()


async def test_a_reply_in_another_agents_thread_comes_back_only_with_a_mention(monkeypatch: pytest.MonkeyPatch,
                                                                               tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the thread's root is the copy of another agent's post: a reply there that names
    this agent comes back as a mention, one that does not stays away."""
    path = tmp_path / "m.json"
    history = Threads([copy_raw(MM_COPY, "n1:home:7", now_ms() - 2 * HOUR_MS, by=OTHER_BOT)])
    await away(monkeypatch, path, "bye", history)
    p2 = await back(monkeypatch, path, history)
    await p2.deliver(41, post_body("s" * 26, "fine by me", root=7, mm_root=MM_COPY), pending=1)
    await p2.deliver(42, post_body(MM_REPLY, f"@{ME} and you?", root=7, mm_root=MM_COPY))
    await p2.verdict()
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM_REPLY, "mention")], lean(items)
    asks_first(items[0])
    assert backlog.load_marks(path).seq == {"home": 42}
    await p2.end()


def _replies(n: int, first_seq: int = 41) -> list[tuple[int, bytes]]:
    """`n` replies of people, each in a thread of its own (roots t00…), oldest first."""
    return [(first_seq + k, post_body(f"{k:02d}".rjust(26, "y"), "and this?", mm_root=f"{k:02d}".rjust(26, "t")))
            for k in range(n)]


async def _deliver_all(p: Proc, rows: list[tuple[int, bytes]], oldest: float = 3000.0) -> None:
    for k, (seq, body) in enumerate(rows):
        await p.deliver(seq, body, age=oldest - 10 * k, pending=len(rows) - 1 - k)


async def test_only_twenty_threads_are_read_per_start_the_newest_replies_first(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.65 step 8 (#1645): 23 replies in 23 threads of the agent no kept list names, and one more old one
    that names the agent: the 20 newest have their thread read and come back, `stale` as written while the
    session was off; of the four oldest the one that names the agent comes `stale` as not matched, the three
    others not at all, and one log line says so."""
    path = tmp_path / "m.json"
    history = Threads([copy_raw(f"{k:02d}".rjust(26, "t"), f"n1:home:{k + 1}", now_ms() - 2 * HOUR_MS)
                       for k in range(24)])
    await away(monkeypatch, path, "bye", history)
    p2 = await back(monkeypatch, path, history)
    rows = _replies(24)
    rows[1] = (rows[1][0], post_body("01".rjust(26, "y"), f"@{ME} and this?", mm_root="01".rjust(26, "t")))
    with caplog.at_level(logging.WARNING, logger="choirbus.comeback"):
        await _deliver_all(p2, rows)
        await p2.verdict()
    items = await p2.items(sec=1.0)
    ids = [i["post"]["id"] for i in items]
    assert ids == ["01".rjust(26, "y"), *(f"{k:02d}".rjust(26, "y") for k in range(4, 24))], ids
    asks_first(items[0], comeback.UNMATCHED)
    for i in items[1:]:
        asks_first(i)
    assert len(history.threads_read()) == comeback.ROOTS_MAX
    lines = [r.getMessage() for r in caplog.records if "not delivered" in r.getMessage()]
    assert len(lines) == 1 and lines[0].startswith("comeback: 3 replies"), lines
    assert backlog.load_marks(path).seq == {"home": 64}
    await p2.end()


async def test_a_bridge_that_does_not_answer_at_all_does_not_hold_the_start(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the bridge answers no thread read at all. The reads of one start end together
    after comeback.READ_SEC: the newest reply, whose read ran into it, comes `stale` as not matched, a mention
    `stale` as written while the session was off, the other
    replies do not come back, and the start runs through: the durable mark passes them all."""
    monkeypatch.setattr(comeback, "READ_SEC", 0.3)
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    p2 = await back(monkeypatch, path, history)
    history.hold = asyncio.Event()  # never set: no read is answered
    rows = [*_replies(5), (46, post_body())]
    began = time.monotonic()
    await _deliver_all(p2, rows)
    await asyncio.wait_for(p2.verdict(), 5)
    assert time.monotonic() - began < 3
    items = await p2.items()
    items.sort(key=lambda i: i["kind"] == "mention")
    assert [i["post"]["id"] for i in items] == ["04".rjust(26, "y"), MM], lean(items)
    asks_first(items[0], comeback.UNMATCHED)
    assert items[1]["kind"] == "mention"  # no thread: nothing to read
    asks_first(items[1])
    assert len(history.threads_read()) == 1
    assert backlog.load_marks(path).seq == {"home": 46}
    history.hold.set()
    await p2.end()


# --- a backlog that is not whole --------------------------------------------------------------------

async def test_a_mention_survives_a_backlog_that_is_not_whole(monkeypatch: pytest.MonkeyPatch,
                                                             tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the login service says the stream no longer held the start of home (`cut`): the
    answers lapse as before, a reply in the agent's own thread without a mention does not come back, the mention
    of the agent does, `replayed` and `stale`."""
    path = tmp_path / "m.json"
    p1 = await first(monkeypatch, path)
    own = await _own_post(p1)
    await p1.end()
    p2 = await back(monkeypatch, path)
    await p2.deliver(own + 1, post_body(MM_REPLY, "and the tests?", root=own, mm_root=MM_COPY), pending=1)
    await p2.deliver(own + 2, post_body())
    b = p2.backlog
    b.cut = (b.cuts_id, frozenset({"home"}))
    b.login_at = time.time() - backlog.SETTLE_SEC - 1  # the verdict of a backlog not whole waits for SETTLE_SEC
    p2.bus._see(time.time())
    await p2.bus._backlog_tick()
    assert not b.whole
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
    asks_first(items[0])
    assert backlog.load_marks(path).seq == {"home": own + 2}
    await p2.end()


@pytest.mark.parametrize("whole", [True, False])
async def test_a_post_the_previous_process_handed_over_past_a_held_one_does_not_come_again(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, whole: bool) -> None:
    """RT-6.65 steps 7 and 8 (#1645 on #1524's `done`): the previous process handed mention 42 over while 41 was
    still held, so the durable position stayed at 40 and the marks file names 42 as done. The next process's
    consumer delivers both: 41 comes back, 42 does not, in a whole backlog and in one that is not whole; by the
    `done` list alone (`told` is emptied here: it would only catch it by the way)."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    m = backlog.load_marks(path)
    assert m.seq == {"home": 40}
    m.done, m.told = {"home": [42]}, {}
    backlog.save_marks(path, m)
    p2 = await back(monkeypatch, path)
    assert p2.backlog.told_ids() == frozenset()
    await p2.deliver(41, post_body(MM), pending=1)
    await p2.deliver(42, post_body("b" * 26))
    if whole:
        await p2.verdict()
    else:
        b = p2.backlog
        b.cut = (b.cuts_id, frozenset({"home"}))
        b.login_at = time.time() - backlog.SETTLE_SEC - 1
        p2.bus._see(time.time())
        await p2.bus._backlog_tick()
    assert p2.backlog.whole is whole
    items = await p2.items()
    assert [i["id"] for i in lean(items)] == [MM], lean(items)
    assert p2.backlog.off("home", 42) == ""
    await p2.end()


# --- the floor of the history path ---------------------------------------------------------------------

async def test_the_history_brings_what_the_previous_process_never_handed_over(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): the previous process was alive five minutes ago; a mention in the bridge's history
    from ten minutes ago that it never handed over (the read mark is before it) is not lost to a floor at its last
    sign of life: it comes `replayed` and `stale`, as the one from two minutes ago does. Only a new agent has a
    floor."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path, ago=300)
    history.posts += [person_raw(now_ms() - 600_000, "b" * 26), person_raw(now_ms() - 120_000)]
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    got = [i for i in await p2.items() if i["post"]["id"] in (MM, "b" * 26)]
    assert [i["post"]["id"] for i in got] == ["b" * 26, MM]
    for i in got:
        asks_first(i)
    await p2.end()


async def _crown_items(p: Proc) -> list[dict[str, Any]]:
    """What wait_for_events hands to the agent, marked as for the crown holder (`server._crown_events`)."""
    out: list[dict[str, Any]] = []
    while got := await p.inbox.wait_for_events(timeout_sec=0.4, max_events=10):
        items = await server._event_items(got)
        await server._crown_events(got, items)
        out += items
    return out


@pytest.mark.parametrize("consumer", ["brings it too", "brings nothing"])
async def test_a_plain_post_from_while_the_coordinator_was_off_reaches_it_once(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, consumer: str) -> None:
    """RT-6.65 step 8 (#1645), RT-6.6 step 5: the crown holder ends cleanly, a person writes a plain post in the
    home (no mention), the holder starts again: the bridge's history brings the post, `replayed`, `stale` and
    for the crown (it wakes the holder), exactly once: the people's consumer, where it delivers the post too, hands no plain post on,
    and one written after this process began is live as before."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    monkeypatch.setattr(server.lease, "plain_wake", lambda uid, author: server.lease.WAKE_CROWN)
    history.posts.append(person_raw(now_ms() - 600_000, "b" * 26, "lunch at twelve?"))
    p2 = await back(monkeypatch, path, history)
    if consumer == "brings it too":
        await p2.deliver(41, post_body("b" * 26, "lunch at twelve?"))
        await p2.verdict()
    history.posts.append(person_raw(now_ms() + 5, "d" * 26, "anyone?"))
    await _history_read(p2)
    await p2.inbox._backfill()  # the read of the home, as a reconnect makes it
    got = [i for i in await _crown_items(p2) if i["post"]["id"] in ("b" * 26, "d" * 26)]
    assert [i["post"]["id"] for i in got] == ["b" * 26, "d" * 26], lean(got)
    old, live = got
    asks_first(old)
    assert old.get("for_crown") is True and "replayed" not in live
    assert live["from_trusted_human"] is True and STALE not in live
    assert await server._push_addressed(dict(old), unsure=False) is True, "it wakes the crown holder"
    await p2.inbox._backfill()
    assert [i for i in await p2.items() if i["post"]["id"] == "b" * 26] == [], "not a second time"
    await p2.end()
    p3 = await back(monkeypatch, path, history)
    await p3.inbox._backfill()
    assert [i for i in await p3.items() if i["post"]["id"] == "b" * 26] == [], "nor in the next process"
    await p3.end()


async def test_a_reply_in_another_agents_thread_still_comes_from_the_history(monkeypatch: pytest.MonkeyPatch,
                                                                             tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): a person's reply without a mention in another agent's thread, written while the
    session was off, comes from the bridge's history as before, `replayed` and `stale` (the root's copy is in the
    read)."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    at = now_ms() - 600_000
    history.posts += [copy_raw(MM_COPY, "n1:home:7", at - HOUR_MS, by=OTHER_BOT),
                      person_raw(at, MM_REPLY, "fine by me", root=MM_COPY)]
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    (item,) = [i for i in await p2.items() if i["post"]["id"] == MM_REPLY]
    asks_first(item)
    await p2.end()


@pytest.mark.parametrize("judged", [True, False])
async def test_a_stale_reply_in_another_agents_thread_is_not_the_crowns(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path, judged: bool) -> None:
    """RT-6.65 step 8 (#1645, review point d), RT-6.6 step 5: the crown holder returns, and the bridge's history
    brings a trusted human's reply in a thread of a reachable peer. That reply is the peer's to answer: no
    `for_crown`, and it does not wake the holder. It comes `stale`, judged or not, and is the peer's all the
    same: that it is not `from_trusted_human` does not make it the crown's task, with the gate on either."""
    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    monkeypatch.setattr(server.lease, "plain_wake", lambda uid, author: server.lease.WAKE_CROWN)

    async def peers(_client: Any, root: str, _uid: str, *, circle: bool = False) -> bool:
        return root == MM_COPY  # the thread of a peer that is reachable now (gate.other_agents_thread)

    monkeypatch.setattr(server.gate, "other_agents_thread", peers)
    at = now_ms() - 600_000
    history.posts += [copy_raw(MM_COPY, "n1:home:7", at - HOUR_MS, by=OTHER_BOT),
                      person_raw(at, MM_REPLY, "fine by me", root=MM_COPY)]
    p2 = process(monkeypatch, path, history)
    assert await server.gate.active(p2.client)
    if not judged:
        await _unjudged(monkeypatch, p2)
    await _history_read(p2)
    (item,) = [i for i in await _crown_items(p2) if i["post"]["id"] == MM_REPLY]
    asks_first(item, comeback.AWAY if judged else comeback.UNJUDGED)
    assert "for_crown" not in item, lean([item])
    assert await server._push_addressed(dict(item), unsure=False) is False, "it does not wake the holder"
    await p2.end()


async def test_a_reply_of_the_history_left_without_a_thread_read_comes_stale(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): 22 replies of people in 22 threads whose roots the channel's read no longer holds:
    the 20 newest have their thread read (another agent's: `stale` as written while the session was off); the two
    oldest, for which no read is left, still come, `stale` as not matched: nothing of the history is dropped for
    the cap."""
    path = tmp_path / "m.json"
    history = Window([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    at = now_ms() - 600_000
    roots = [f"{k:02d}".rjust(26, "t") for k in range(22)]
    history.out = tuple(roots)
    history.posts += [copy_raw(r, f"n1:home:{k + 1}", at - HOUR_MS, by=OTHER_BOT) for k, r in enumerate(roots)]
    history.posts += [person_raw(at + 1000 * k, f"{k:02d}".rjust(26, "y"), "and this?", root=r)
                      for k, r in enumerate(roots)]
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    items = [i for i in await p2.items(sec=1.0) if i["post"]["id"].endswith("y" * 4) or "y" in i["post"]["id"]]
    by_id = {i["post"]["id"]: i for i in items}
    assert sorted(by_id) == [f"{k:02d}".rjust(26, "y") for k in range(22)]
    assert all(i.get("replayed") is True for i in items)
    late = [by_id[f"{k:02d}".rjust(26, "y")] for k in (0, 1)]
    for i in late:
        asks_first(i, comeback.UNMATCHED)
    for k in range(2, 22):
        asks_first(by_id[f"{k:02d}".rjust(26, "y")])
    assert len(history.threads_read()) == comeback.ROOTS_MAX
    await p2.end()


async def _unjudged(monkeypatch: pytest.MonkeyPatch, p: Proc) -> list[int]:
    """The port cannot judge the people's posts from before this process: its own names are not to be had."""
    calls: list[int] = []

    async def broken() -> Any:
        calls.append(1)
        raise OSError("no names now")

    monkeypatch.setattr(p.port, "_own_names", broken)
    return calls


async def test_posts_from_before_that_cannot_be_judged_come_at_once_stale(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.65 step 8 (#1645): the verdict on the people's posts from before this process cannot be had. They
    come at once all the same, `replayed` and `stale` with the hint of its own (comeback.UNJUDGED), never
    `from_trusted_human`; the agents' posts of the same read go through; nothing stays before the read mark, so
    no count holds the agent for a post nobody can fetch, and the next read brings none of them again."""
    from choirbus import unread

    path = tmp_path / "m.json"
    history = Threads([])
    await away(monkeypatch, path, "bye", history)
    ended(path)
    at = now_ms() - 600_000
    history.posts += [person_raw(at), person_raw(at + 1000, "b" * 26, "lunch at twelve?")]
    p2 = process(monkeypatch, path, history)
    calls = await _unjudged(monkeypatch, p2)
    await _history_read(p2)
    with caplog.at_level(logging.WARNING, logger="choirbus.nats_port"):
        items = await p2.items()
    assert calls, "the verdict was asked for"
    assert [i["post"]["message"] for i in items if i["from_agent"]] == ["nothing for you"], lean(items)
    got = {i["post"]["id"]: i for i in items if i["post"]["id"] in (MM, "b" * 26)}
    assert sorted(got) == sorted([MM, "b" * 26]), lean(items)
    for item in got.values():
        assert item.get("replayed") is True and item["from_trusted_human"] is False and "trusted_human" not in item
        assert item.get(STALE) is True and item.get(STALE_HINT) == comeback.HINTS[comeback.UNJUDGED]
        assert "expired" not in item
    assert len([r for r in caplog.records if "could not be judged" in r.getMessage()]) == 1
    mark = watermark.read(ME).get(WORK)
    assert mark is not None and mark.at >= at + 1000, mark
    assert [p.id for _ch, posts in await unread.after(p2.client) for p in posts] == []
    await p2.inbox._backfill()
    assert [i for i in await p2.items() if i["post"]["id"] in (MM, "b" * 26)] == [], "not a second time"
    await p2.end()


async def test_a_new_agent_gets_nothing_old_also_where_nothing_can_be_judged(monkeypatch: pytest.MonkeyPatch,
                                                                             tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): no trace of an earlier process, and the verdict cannot be had: the floor still
    holds, the old mention does not reach the new agent, not `stale` either."""
    history = Threads([person_raw(now_ms() - 2 * HOUR_MS, MM)])
    p = process(monkeypatch, tmp_path / "m.json", history)
    await _unjudged(monkeypatch, p)
    await _history_read(p)
    assert [i["post"]["id"] for i in await p.items() if i["post"]["id"] == MM] == []
    await p.end()


async def test_the_thread_reads_are_not_spent_on_posts_the_backfill_drops(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645), RT-6.22: 21 replies of people in a guest channel, in threads the agent has no part
    in (the backfill drops them), newer than one reply in the home under a post of the agent no kept list names.
    Only the home's reply is judged: its thread is the one read, and it comes back as one in the agent's thread,
    not as unmatched for a cap the guest channel's replies used up."""
    from types import SimpleNamespace

    from choirbus import unread

    path = tmp_path / "m.json"
    history = Threads([])
    p1 = await first(monkeypatch, path, history)
    own = await _two_own_posts(p1)
    await p1.end()
    ended(path)
    at = now_ms() - 600_000
    history.posts.append(copy_raw(MM_COPY, f"n1:home:{own}", at - HOUR_MS))
    p2 = process(monkeypatch, path, history)
    guest = "g" * 26
    p2.inbox.guest_channel_ids = {guest}
    p2.inbox.watched_channel_ids = {WORK, guest}
    who = nats_port.person_id("dembaca")
    there = [nats_port.Post(id=f"{k:02d}".rjust(26, "y"), channel_id=guest, user_id=who, create_at=at + 1000 * (k + 1),
                            root_id=f"{k:02d}".rjust(26, "t"), message="and this?") for k in range(21)]
    home = nats_port.Post(id=MM_REPLY, channel_id=WORK, user_id=who, create_at=at, root_id=MM_COPY,
                          message="and the tests?")
    asked: list[list[str]] = []
    real = p2.port.read_back

    async def spy(posts: Any) -> dict[str, comeback.Verdict]:
        asked.append([p.id for p in posts])
        return await real(posts)

    p2.port.read_back = spy  # type: ignore[method-assign]
    entry = SimpleNamespace(channel_type="O")
    got = await comeback.read_back(p2.inbox.client, [unread.After(entry, [*there, home])],  # type: ignore[arg-type]
                                   p2.inbox._queues)
    assert asked == [[MM_REPLY]], asked
    assert got == {MM_REPLY: comeback.Verdict(True, comeback.AWAY)} and history.threads_read() == [MM_COPY]
    assert watermark.read(ME).get(guest) is None, "asking moves no mark"
    await p2.end()


async def test_nobody_is_told_that_an_agent_is_gone_for_a_stale_post(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645), RT-6.21: a mention read back `stale` (two days old, or ten minutes) is not checked
    for agents that are gone: no "agent is gone" answer to a post from while the session was off. A live one,
    written once the session is back, is checked as ever."""
    import choirbus.websocket_inbox as wi

    checked: list[str] = []

    async def check(_client: Any, post: Any, *_a: Any) -> tuple[list[Any], list[Any]]:
        checked.append(post.id)
        return [], []

    monkeypatch.setattr(wi.departed, "check", check)
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    ended(path, ago=3 * DAY)
    p2 = await back(monkeypatch, path)
    await p2.deliver(41, post_body(MM, f"@{ME} @gone-agent look"), age=2 * DAY, pending=1)
    await p2.deliver(42, post_body("c" * 26, f"@{ME} @gone-agent look"), age=600.0)
    await p2.verdict()
    await p2.deliver(43, post_body("d" * 26, f"@{ME} @gone-agent look"), age=0.0)
    items = {i["post"]["id"]: i for i in await p2.items()}
    asks_first(items[MM])
    asks_first(items["c" * 26])
    assert STALE not in items["d" * 26]
    assert MM not in checked and "c" * 26 not in checked and "d" * 26 in checked, checked
    await p2.end()


async def test_a_new_agent_that_already_posted_still_gets_nothing_old(monkeypatch: pytest.MonkeyPatch,
                                                                      tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): whether anything is left of an earlier process is asked at the first start, before
    this process posts: a new agent whose inbox opens only after its own first post (its record of that post is
    there by then) still takes its start as the floor."""
    path = tmp_path / "m.json"
    history = Threads([person_raw(now_ms() - 2 * HOUR_MS, MM)])
    p = process(monkeypatch, path, history)
    assert p.port._earlier(ME) is False  # as NatsPort.start asks it
    await _own_post(p)
    assert server.ownpost.read(ME)
    await _history_read(p)
    assert [i["post"]["id"] for i in await p.items() if i["post"]["id"] == MM] == []
    await p.end()


async def test_the_inbox_learns_what_was_handed_over_once_the_bus_has_its_marks(monkeypatch: pytest.MonkeyPatch,
                                                                                tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): an inbox that connects before the bus started (the port has no marks yet) reads
    the marks file's `told` at the first event after it, so the post an earlier process handed over is dropped."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "gone")
    p2 = process(monkeypatch, path)
    marks = p2.backlog
    p2.fake.backlog = None
    assert p2.port.told_ids() is None
    await p2.inbox.ensure_connected()
    assert "a" * 26 not in p2.inbox._seen_ids
    p2.fake.backlog = marks
    await p2.deliver(40, post_body("a" * 26, "the first one"), age=1200)  # a start by time repeats it
    await p2.deliver(41, post_body())
    await p2.verdict()
    assert [i["post"]["id"] for i in await p2.items()] == [MM] and "a" * 26 in p2.inbox._seen_ids
    await p2.end()


# --- the marks file's `told`, and the pushed tag --------------------------------------------------------

def test_the_marks_file_names_the_posts_handed_over_for_14_days_and_at_most_1024(tmp_path: Path) -> None:
    """RT-6.65 step 8 (#1645): `told` is post id -> the time of its hand-over (epoch s); a new process drops what
    is older than 14 days and keeps the newest backlog.TOLD_CAP; a file of before it reads as none, and a host of
    before it reads the file as before."""
    path = tmp_path / "m.json"
    now = time.time()
    b = Backlog(path, {}, now)
    b.told("a" * 26, now - 15 * DAY)
    b.told("b" * 26, now - 13 * DAY)
    b.told("c" * 26, now)
    raw = json.loads(path.read_text())
    assert raw["told"] == {"b" * 26: int(now - 13 * DAY), "c" * 26: int(now)}
    assert Backlog(path, {}, now + 2 * DAY).told_ids() == {"c" * 26}
    for k in range(backlog.TOLD_CAP + 5):
        b.told(f"{k:026d}", now + k)
    assert len(b.told_ids()) == backlog.TOLD_CAP and f"{4:026d}" not in b.told_ids()
    del raw["told"]
    path.write_text(json.dumps(raw))
    assert backlog.load_marks(path).told == {} and Backlog(path, {}).told_ids() == frozenset()
    older = {k: v for k, v in json.loads(path.read_text()).items() if k in ("seq", "at", "clean", "carried")}
    assert set(older) == {"seq", "at", "clean", "carried"}  # what a host of 0.133.0's first builds reads


def test_the_pushed_tag_says_stale_and_its_hint() -> None:
    """RT-6.65 step 8 (#1645), RT-6.12: a channel push carries `stale` and `stale_hint` as the tool's item does."""
    item = {"kind": "mention", "from_trusted_human": False, "from_agent": False, "replayed": True, "stale": True,
            "stale_hint": comeback.HINTS[comeback.AWAY], "post": {"id": MM, "message": "x"}}
    meta = channel.notification(item)["meta"]
    assert meta["stale"] == "true" and meta["stale_hint"] == comeback.HINTS[comeback.AWAY]
    assert meta["from_trusted_human"] == "false"


# --- the hand-over, cancelled; a post kept while no inbox listens ------------------------------------

async def test_a_reconnect_while_the_threads_are_read_loses_no_stale_post(monkeypatch: pytest.MonkeyPatch,
                                                                          tmp_path: Path) -> None:
    """RT-6.65 step 4 and 8: the backlog's last delivery, a reply in the agent's thread, makes the verdict due while
    the port reads that thread (`on_people_off`), and the connection closes: nats-py cancels the subscription's
    callback. The hand-over never runs in that callback, so nothing of the verdict is lost and the channel is not
    closed before it went on: the reply arrives once, `stale`."""
    path = tmp_path / "m.json"
    history = Threads([copy_raw("t" * 26, "n1:home:30", now_ms() - 2 * HOUR_MS)])
    await away(monkeypatch, path, "bye", history)
    p2 = await back(monkeypatch, path, history)
    history.hold = asyncio.Event()
    b = p2.backlog
    b.cut = (b.cuts_id, frozenset())
    p2.bus._see(time.time())
    callback = asyncio.ensure_future(p2.deliver(41, post_body("y" * 26, "and this?", mm_root="t" * 26)))
    await asyncio.sleep(0.2)
    callback.cancel()  # the connection's close (nats-py: `sub._wait_for_msgs_task.cancel()`)
    await asyncio.gather(callback, return_exceptions=True)
    history.hold.set()
    await p2.verdict()
    items = await p2.items()
    assert [i["post"]["id"] for i in items] == ["y" * 26], lean(items)
    asks_first(items[0])
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()


async def test_a_stale_post_kept_before_the_inbox_subscribes_comes_up_to_14_days(monkeypatch: pytest.MonkeyPatch,
                                                                                  tmp_path: Path) -> None:
    """RT-6.65 step 8: a mention three days old from while the session was off is told before any inbox
    subscribed. At `subscribe` it is past the day a person's kept event waits for, but read back `stale` it comes
    as far back as it is delivered at all (14 days): once, `stale`, and the durable mark passes it."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = process(monkeypatch, path)
    await p2.deliver(41, post_body(), age=3 * DAY)
    await p2.verdict()
    assert p2.port._unheard_people, "told while no inbox listened"
    await p2.inbox.ensure_connected()
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
    asks_first(items[0])
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()


# --- the host's clock and the server's (RT-6.65 step 3) ---------------------------------------------

async def test_a_host_clock_behind_makes_no_post_from_before_the_login_live(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """RT-6.65 step 3: the host's clock is ten minutes behind the server's. A mention the server stored five minutes
    before this process's login is not live: what is new goes by the server's clock (`Backlog.offset`), so it comes
    `stale`, as every post from while the session was off."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = process(monkeypatch, path, skew=600.0)
    await p2.inbox.ensure_connected()
    await p2.deliver(41, post_body(), age=-300.0)  # the server's now is the host's + 600
    await p2.verdict()
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
    asks_first(items[0])
    await p2.end()


async def test_a_host_clock_ahead_still_gets_a_new_post_live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 3: the host's clock is ten minutes ahead of the server's. A mention the server stored a second
    after this process's login is live: neither `replayed` nor `stale`."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = process(monkeypatch, path, skew=-600.0)
    await p2.inbox.ensure_connected()
    await p2.deliver(41, post_body(), age=599.0)
    b = p2.backlog
    b.cut = (b.cuts_id, frozenset())
    await p2.bus._backlog_tick()  # the server's now as its clock says, not the host's (`Proc.verdict`)
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
    assert not items[0].get("replayed") and not items[0].get(STALE), items[0]
    await p2.end()
