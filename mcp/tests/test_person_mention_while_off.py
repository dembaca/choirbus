"""RT-6.65 (#1645): a person's mention, or reply in the agent's thread, from while the agent's session was off arrives
once when it returns, marked `replayed`; up to 24 h old it keeps `from_trusted_human`, older (up to the stream's
14 days) it comes without it and with a hint to ask again, older still not at all. A plain home post, a remark and a
verdict on a permission prompt never come back, an old approval never comes alive, and the same message reaches the
agent once whether the people's consumer (the durable mark) or the bridge's history brings it.

Each process of the session is a new `NatsPort`, inbox, `NatsBus` and `Backlog` over the test's one state directory
and marks file (`process`). The login service's restart of the people's consumer at the hello's `@hu.<channel>` is
modelled by `Proc.deliver`: the events past the durable mark, numbered from consumer sequence 1."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fakes import WORK
from test_nats_port import ALICE, ME
from test_natsbus import FakeLogin, _unit_bus
from test_planb_gate5_replay import History
from test_planb_piece6 import HUMAN, MM_COPY, MM_REPLY, P, _world

from choirbus import asks, backlog, compose, identity, natsbus, server, stats, watermark
from choirbus.backlog import Backlog
from choirbus.nats_port import NatsEvents, NatsPort, parse_post_id
from choirbus.natsbus import Event, Message, NatsBus, NatsSettings
from choirbus.websocket_inbox import WebSocketInbox

NATS_LANE = f"{WORK}{watermark.NATS_LANE}"
MM = "m" * 26
HOUR, DAY = 3600.0, 86400.0
# The proposed mark of a replayed person's post too old to be trusted (older than 24 h, or one whose ask cannot be
# matched): the flag, and the text beside it that tells the agent to ask again before it acts (as `unsigned` and
# `unsigned_hint`). Not built yet; the names are the coordinator's to settle.
STALE, STALE_HINT = "stale", "stale_hint"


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
                      subject: str = "bus.hu.home.dembaca") -> None:
        """One delivery of this process's people consumer of home: stream sequence `sseq`, stored `age` s ago."""
        self._cseq += 1
        reply = (f"$JS.ACK.BUS.{self.bus.name}_hu_home.1.{sseq}.{self._cseq}."
                 f"{int((time.time() - age) * 1e9)}.{pending}")
        await self.bus._on_person_deliver("home", subject, reply, body)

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
            guests: tuple[str, ...] = ()) -> Proc:
    """One server process of the session (no bot, ADR-032): its port and inbox, its bus and its backlog wired as
    nats_port does (`_backlog_of`, `use_bus`), the first login done."""
    port, _inner, fake = _world(monkeypatch)
    port._people_ids["home"] = WORK
    port._history = history if history is not None else History([])  # type: ignore[method-assign]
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
    seqs: dict[str, list[int]] = {}
    for pid, at, _human, _root in asks.waiting(ME):  # nats_port._open_ask_seqs
        got = parse_post_id(pid)
        if got and now - at < backlog.WINDOW_SEC:
            seqs.setdefault(got[0], []).append(got[1])
    b = Backlog(path, seqs, now)
    bus.backlog = fake.backlog = b
    bus._on_person = port._on_person
    bus.on_answer = port._on_console_answer
    bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
    bus._presence_read = True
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
    `replayed` and, ten minutes old, with `from_trusted_human`. A second restart brings nothing again."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, how)
    p2 = process(monkeypatch, path)
    assert p2.backlog.starts() == {"home": 40} and not p2.backlog.fresh
    await p2.inbox.ensure_connected()
    await p2.deliver(41, post_body())
    await p2.verdict()
    items = await p2.items()
    assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
    assert items[0].get("replayed") is True and items[0]["from_trusted_human"] is True
    assert STALE not in items[0] and not items[0].get("gated")
    assert backlog.load_marks(path).seq == {"home": 41}
    await p2.end()

    p3 = process(monkeypatch, path)
    assert p3.backlog.starts() == {"home": 41}
    await p3.inbox.ensure_connected()
    await p3.deliver(41, post_body())  # a start by time repeats it: no part of the backlog
    await p3.verdict()
    assert await p3.items() == []
    await p3.end()


@pytest.mark.parametrize(("age", "trusted", "comes"), [
    (23 * HOUR, True, True),
    (25 * HOUR, False, True),
    (13 * DAY, False, True),
    (15 * DAY, False, False),
])
async def test_the_age_steps_of_a_mention_read_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, age: float,
                                                    trusted: bool, comes: bool) -> None:
    """RT-6.65 (#1645): by now minus the event's server time (`Item.at`): up to 24 h `replayed` and
    `from_trusted_human`; past 24 h and up to 14 days `replayed`, never `from_trusted_human`, with the hint to ask
    again; past 14 days not delivered. The durable mark passes it either way."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = await back(monkeypatch, path)
    await p2.deliver(41, post_body(), age=age)
    await p2.verdict()
    items = await p2.items()
    if not comes:
        assert items == []
    else:
        assert [(i["id"], i["kind"]) for i in lean(items)] == [(MM, "mention")], lean(items)
        (item,) = items
        assert item.get("replayed") is True and item["from_trusted_human"] is trusted
        assert not item.get("gated")  # it still wakes its agent: the agent asks, it does not act
        if trusted:
            assert STALE not in item and STALE_HINT not in item
        else:
            assert item.get(STALE) is True and "ask" in str(item.get(STALE_HINT, "")).lower()
            assert "trusted_human" not in item  # no name of a trusted human on an item that is not one's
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
    sequence), written while the session was off, comes back as a mention does; it names nobody."""
    path = tmp_path / "m.json"
    p1 = await first(monkeypatch, path)
    own = await _own_post(p1)
    await p1.end()
    p2 = await back(monkeypatch, path)
    await p2.deliver(own + 1, post_body(MM_REPLY, "and the tests?", root=own, mm_root=MM_COPY))
    await p2.verdict()
    items = await p2.items()
    assert [i["id"] for i in lean(items)] == [MM_REPLY], lean(items)
    assert items[0].get("replayed") is True and items[0]["from_trusted_human"] is True
    await p2.end()


async def test_what_is_not_for_the_agent_does_not_come_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 4 (#1645): after a clean end a plain home post, a reply in a thread that is not the agent's, a
    remark (a reaction on no ask), a withdrawal, a console answer to no open ask and a verdict on a permission
    prompt do not come back; the durable mark passes them all."""
    path = tmp_path / "m.json"
    await away(monkeypatch, path, "bye")
    p2 = await back(monkeypatch, path)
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


# --- the bridge's history as the second path ---------------------------------------------------------

async def _history_read(p: Proc) -> None:
    """An agent's post past the NATS lane's mark makes the backfill read the home, and with it the bridge's
    history of people's posts, a day back."""
    await p.port._on_event(Event("home", ALICE, 90, time.time(), Message("post", "nothing for you")))


async def test_a_persons_post_from_before_the_process_read_from_the_history_is_replayed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645): the people's consumer brings nothing (its position was cut), the bridge's history holds the
    mention from ten minutes before this process: it arrives with `replayed`, and `from_trusted_human`."""
    path = tmp_path / "m.json"
    history = History([])
    await away(monkeypatch, path, "bye", history)
    history.posts.append(person_raw(now_ms() - 600_000))
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    got = [i for i in await p2.items() if i["post"]["id"] == MM]
    assert len(got) == 1 and got[0]["kind"] == "mention" and got[0]["from_trusted_human"] is True
    assert got[0].get("replayed") is True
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
    history = History([])
    await away(monkeypatch, path, "bye", history)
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
    history = History([])
    await away(monkeypatch, path, how, history)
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


@pytest.mark.parametrize("ahead_ms", [0, 2000])
async def test_a_mention_the_consumer_handed_over_does_not_come_again_from_the_history_in_the_next_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ahead_ms: int) -> None:
    """RT-6.65 (#1645): process 2 hands the mention over from the people's consumer; process 3's backfill reads the
    bridge's history, which holds it under Mattermost's own time (`ahead_ms`: Mattermost's clock ahead of the NATS
    server's): handed over already, it does not reach the agent twice."""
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
    await p3.port._on_event(Event("home", ALICE, 91, time.time(), Message("post", "nothing for you")))
    again = [i for i in await p3.items() if i["post"]["id"] == MM]
    assert again == [], lean(again)
    await p3.end()


# --- a late reply whose ask cannot be matched ------------------------------------------------------

async def test_a_reply_from_before_the_process_under_an_ask_copy_that_cannot_be_matched_is_not_trusted(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (#1645), RT-6.11 step 5: a person's post from before this process that hangs in the thread of an
    ask's copy the history read cannot match to the ask arrives without `from_trusted_human`, `replayed`, with the
    hint to ask again before acting; it is not lost and answers no ask."""
    path = tmp_path / "m.json"
    history = History([])
    p1 = await first(monkeypatch, path, history)
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42 into main", human="dembaca",
                                            answers=["go", "no-go"]))
    ask = str(out["ask"])
    asks.resolve(ME, ask)
    asks.add(ME, ask, "dembaca", ask, title="Merge #42?", at=time.time() - 25 * HOUR, answers=["go", "no-go"])
    await p1.end()
    at = now_ms() - 600_000
    copy = {"id": MM_COPY, "channel_id": WORK, "user_id": ME, "root_id": "", "type": "", "message": "ask: Merge #42?",
            "create_at": at - 25 * 3_600_000, "anchor": "", "bot": True,
            "props": {f"{P}nats_id": ask, f"{P}a2a_kind": "ask"}}  # older than the read's day: not in its answer
    history.posts += [copy, person_raw(at, MM_REPLY, "go ahead", root=MM_COPY)]
    p2 = process(monkeypatch, path, history)
    await _history_read(p2)
    got = [i for i in await p2.items() if i["post"]["id"] == MM_REPLY]
    assert len(got) == 1, "the reply is not lost"
    (item,) = got
    assert item["from_trusted_human"] is False and item.get("replayed") is True
    assert item.get(STALE) is True and "ask" in str(item.get(STALE_HINT, "")).lower()
    assert "expired" not in item or item["expired"] is True
    assert ask not in asks._read_answered(ME) and asks.chosen_answers(ME).get(ask, "") == ""
    await p2.end()
