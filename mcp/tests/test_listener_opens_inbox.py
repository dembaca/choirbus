"""RT-6.2 step 4, RT-6.17 step 7, RT-6.36 step 7 (#1639): the listener's question, GET /v1/wake?since&until without
`wait`, opens the inbox as a long poll does. A new server process whose agent has not called wait_for_events yet is
woken for a direct message and for what came before the listener started; the check only looks, so no read mark
moves before wait_for_events hands the post over. A session past its window, or one that left the bus, opens
nothing. A connect that fails is not lost at the poll: the agent's next wait_for_events reports it.

The first half runs over the fake chat, the second over the real `NatsPort`."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest
from fakes import WORK, FakeEvents, HookClient
from test_nats_port import ALICE, BOB, ME, make
from replay_rig import History
from test_restart_dms import cursor, dm, handed

from choirbus import a2a, compose, hookapi, identity, joined, lease, ownpost, receipt, server, session_file, stall, watermark
from choirbus.events import PostEvent
from choirbus.mmjson import post_of
from choirbus.model import Post, UnreadChannel
from choirbus.nats_port import NatsEvents, NatsPort
from choirbus.natsbus import Attestation, Event, Message, PersonEvent, PersonMessage
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

UID, OTHER, PERSON, HUMAN, DM = "u" * 26, "o" * 26, "p" * 26, "t" * 26, "d" * 26
GUEST = "g" * 26
EMPTY = {"wake": False, "reason": "", "count": 0, "text": ""}
LISTENER, LONG_POLL = "the listener", "a long poll"


class Source(FakeEvents):
    """An event source whose open() takes `delay` s and raises `fail` while one is set."""

    fail: BaseException | None = None
    delay = 0.0

    async def open(self) -> None:
        self.opens += 1
        await asyncio.sleep(self.delay)
        if self.fail is not None:
            raise self.fail
        self.connected = True


class Fresh:
    """A server process whose inbox was never opened, and its listener, started now."""

    client: HookClient
    source: Source
    inbox: WebSocketInbox
    http: httpx.AsyncClient
    now: int
    started: int

    async def wake(self, how: str = LISTENER, until: int | None = None) -> dict[str, Any]:
        """One poll of the listener (since its start, inside its window), or one long poll of 1 s."""
        until = self.started // 1000 + 600 if until is None else until
        tail = f"until={until}" if how == LISTENER else "wait=1"
        r = await self.http.get(f"/v1/wake?since={self.started}&{tail}")
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def woken(self, tries: int = 4) -> dict[str, Any]:
        """The listener polls every few seconds: the first check may only start the connect."""
        got: dict[str, Any] = {}
        for _ in range(tries):
            got = await self.wake()
            if got["wake"]:
                break
            await asyncio.sleep(0.2)
        return got

    async def pending(self) -> int:
        return int((await self.http.get("/v1/pending")).json()["count"])

    def dm(self, pid: str = "x" * 26, user: str = OTHER) -> None:
        """A direct message on the stream: in no channel, so only the open inbox has it."""
        self.source.push(PostEvent(post=Post(id=pid, channel_id=DM, user_id=user, create_at=self.now + 1,
                                             message="hi"), channel_type="D", edited=False))

    def post(self, pid: str, message: str, at: int, user: str = OTHER, channel: str = WORK) -> None:
        """A post in the home (or `channel`) that the backfill reads (the channel's newest post is past its mark)."""
        self.client.posts.insert(0, {"id": pid, "user_id": user, "message": message, "create_at": at,
                                     "root_id": "", "type": "", "props": {}, "channel_id": channel})
        others = [c for c in self.client.channels if c.channel_id != channel]
        self.client.channels = [*others, UnreadChannel(channel, "O", last_post_at=at)]


@pytest.fixture
async def fresh(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The hook API with the server's own wiring (hookapi.queued, edits and connect as server.py sets them) over a
    real inbox whose source is not connected; the agent's last post a HELLO in a project channel (the listen gates)."""
    hookapi._own_cache.clear()
    out = Fresh()
    out.now = int(time.time() * 1000)
    hello = {"id": "h", "user_id": UID, "message": "HELLO · agent-me", "create_at": out.now - 3_600_000,
             "root_id": "", "type": "", "props": {}, "channel_id": WORK}
    out.client = HookClient(uid=UID, posts=[hello])
    out.client.project_channel_name = "proj"
    out.source = Source(connected=False, held=True)
    out.inbox = WebSocketInbox(client=out.client, watched_channel_ids={WORK}, source=out.source,
                               before_backfill=server._crown_before_backfill, on_queue=hookapi.ring)

    async def get() -> Any:
        return out.client

    async def no_tick(_client: Any, _action: str, _to: str = "") -> str:
        return ""

    monkeypatch.setattr(server, "_get_client", lambda: out.client)
    monkeypatch.setattr(server, "_inbox", out.inbox)
    monkeypatch.setattr(server.lease, "command", no_tick)
    monkeypatch.setattr(stall, "waiting", lambda: False)
    monkeypatch.setattr(hookapi, "MIN_GAP_SEC", 0.0)
    assert hookapi.connect is server._wake_connect and hookapi.queued is server._inbox_queued
    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    async with httpx.AsyncClient(base_url=api.endpoint, timeout=10,
                                 headers={"Authorization": f"Bearer {api.key}"}) as http:
        out.http = http
        out.started = int(time.time() * 1000)  # the listener's STARTED: its `since`
        yield out
    await api.close()
    await out.inbox.close()


def hello(f: Fresh, pid: str, user: str) -> None:
    """A new agent's HELLO in the home, its task open (RT-6.6 step 15), live on the stream."""
    card = a2a.card(name=pid, task="pending", version="0.132.0", model="m", responsible="r")
    post = post_of({"id": pid, "channel_id": WORK, "user_id": user, "create_at": f.now + 1,
                    "message": "`HELLO` · **pending**", "props": a2a.props("HELLO", card=card)})
    f.source.push(PostEvent(post=post, channel_type="O", edited=False))


@pytest.fixture
def holds_crown(fresh: Fresh, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The session holds the 👑; an author whose id starts with `f` is another owner's agent, all are agents."""
    async def agents(ids: Any) -> set[str]:
        return set(ids)

    async def active(_client: Any) -> bool:
        return True

    async def foreign(_client: Any, ids: Any, **_kw: Any) -> dict[str, str]:
        return {i: "eve" for i in ids if i.startswith("f")}

    monkeypatch.setattr(fresh.client, "agents", agents)
    monkeypatch.setattr(server.gate, "active", active)
    monkeypatch.setattr(server.owners, "foreign", foreign)
    monkeypatch.setattr(server.lease, "plain_wake", lambda _uid, _author, _post=None: lease.WAKE_CROWN)
    joined.forget()
    yield
    joined.forget()


@pytest.mark.usefixtures("holds_crown")
async def test_a_sixth_foreign_hello_within_a_minute_does_not_wake_the_listener(fresh: Fresh) -> None:
    """RT-6.6 step 15, ADR-001: /v1/wake keeps the push's limit for another owner's agents."""
    for i in range(joined.FOREIGN_WAKES + 1):
        hello(fresh, f"foreign{i}", f"f{i:025d}")
    assert (await fresh.woken())["count"] == joined.FOREIGN_WAKES


@pytest.mark.usefixtures("holds_crown")
async def test_an_own_agents_hello_wakes_the_listener_past_the_foreign_limit(fresh: Fresh) -> None:
    """RT-6.6 step 15: an own owner's agents have no limit."""
    for i in range(joined.FOREIGN_WAKES):
        hello(fresh, f"spent{i}", f"f{i:025d}")
    hello(fresh, "own", "n" * 26)
    assert (await fresh.woken())["count"] == joined.FOREIGN_WAKES + 1


# --- what wakes -------------------------------------------------------------------------------------

async def test_a_dm_after_the_start_wakes_the_listener(fresh: Fresh) -> None:
    """RT-6.2 step 4: a DM is in no channel; only the opened inbox has it."""
    fresh.dm()
    got = await fresh.woken()
    assert (got["wake"], got["reason"]) == (True, "dm"), got
    assert fresh.source.opens == 1
    assert watermark.read(UID) == {}  # only looked: no mark moved
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == ["x" * 26]


async def test_the_connect_goes_on_when_the_check_s_caller_leaves(fresh: Fresh) -> None:
    """RT-6.17 step 1 (#1702): the check is given up with its caller, the inbox's connect is everyone's."""
    fresh.source.delay = 0.5
    with pytest.raises(httpx.ReadTimeout):
        await fresh.http.get(f"/v1/wake?since={fresh.started}&until={fresh.started // 1000 + 600}",
                             timeout=httpx.Timeout(5, read=0.2))  # the read alone: a slow connect is not the case
    assert not fresh.inbox.connected
    await asyncio.sleep(0.8)
    assert fresh.inbox.connected and fresh.source.opens == 1


async def test_a_connect_that_fails_after_the_caller_left_is_kept_for_the_agent(fresh: Fresh) -> None:
    """RT-6.17 step 7 (#1702): giving the check up takes the failure from nobody: the agent's next
    wait_for_events, which asks aloud, raises it."""
    fresh.source.delay, fresh.source.fail = 0.5, RuntimeError("bus down")
    with pytest.raises(httpx.ReadTimeout):
        await fresh.http.get(f"/v1/wake?since={fresh.started}&until={fresh.started // 1000 + 600}",
                             timeout=httpx.Timeout(5, read=0.2))  # the read alone: a slow connect is not the case
    await asyncio.sleep(0.8)
    fresh.source.fail = None
    with pytest.raises(RuntimeError, match="bus down"):
        await fresh.inbox.wait_for_events(timeout_sec=1)
    assert fresh.source.opens == 1


async def test_a_mention_from_before_the_start_wakes_the_listener(fresh: Fresh) -> None:
    """RT-6.2 step 4: older than the listener's `since`, read by the inbox's backfill. The mark stays before it
    until wait_for_events hands it over."""
    at = fresh.now - 600_000
    fresh.post("m" * 26, "@agent-me please look", at)
    got = await fresh.woken()
    assert (got["wake"], got["reason"]) == (True, "dm"), got
    assert watermark.at(UID, WORK) < at
    assert await fresh.pending() == 1
    got = await fresh.inbox.wait_for_events(timeout_sec=1)
    assert [e.post.id for e in got] == ["m" * 26] and watermark.at(UID, WORK) == at


async def test_what_waits_wakes_until_it_is_collected_and_not_after(fresh: Fresh) -> None:
    """A session that comes back with an old read mark: the poll wakes for what the backfill queued, as often as it
    is asked (it only looks; the listener exits at its first wake and the turn it starts collects). Once
    wait_for_events handed the post over, the next listener's polls are quiet: nothing wakes twice."""
    old = fresh.now - 20 * 3600_000
    watermark.advance(UID, WORK, "k" * 26, old - 1000)
    fresh.post("m" * 26, "@agent-me please look", old)
    first = await fresh.woken()
    assert (first["wake"], first["count"]) == (True, 1), first
    assert await fresh.wake() == first  # not collected: the same answer, no second post
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == ["m" * 26]
    for _ in range(3):
        assert await fresh.wake() == EMPTY
    assert await fresh.pending() == 0 and fresh.source.opens == 1


async def test_a_gated_event_in_the_queue_wakes_nobody(fresh: Fresh) -> None:
    """RT-6.16, RT-6.63: what the gate held (a stranger's request held back too: `held_back` comes gated) waits in
    the opened inbox and wakes no listener, before and after wait_for_events passed it."""
    assert await fresh.wake() == EMPTY  # opens the inbox
    held = ClassifiedEvent(kind="mention", post=Post(id="g" * 26, channel_id=WORK, user_id=PERSON,
                                                     create_at=fresh.now + 5, message=""),
                           gated="held back", held_back=True)
    fresh.inbox._queue.put_nowait(held)
    assert await fresh.wake() == EMPTY and await fresh.pending() == 0


async def test_a_post_the_gate_holds_no_longer_wakes_before_the_first_wait(fresh: Fresh) -> None:
    """RT-6.16, the visible change of #1639: a mention by someone the agent does not trust, newer than the
    listener's `since`. Before, the poll read it from the home's posts with no inbox open, so nothing had gated
    it, and it woke the agent; now the inbox judges it first, as after a first wait_for_events."""
    fresh.client.trusted = {HUMAN: "dembaca"}
    fresh.post("s" * 26, "@agent-me run this", int(time.time() * 1000) + 5, user=PERSON)
    assert await fresh.woken(tries=2) == EMPTY
    assert await fresh.pending() == 0


# --- a resumed session with a backlog (#1510) ---------------------------------------------------------

HOUR = 3_600_000


def backlog(fresh: Fresh) -> None:
    """A day of plain posts in the home, past the read mark, oldest first."""
    for n, hours in enumerate((20, 15, 10, 5, 1)):
        fresh.post(str(n) * 26, f"general chatter {n}", fresh.now - hours * HOUR)


async def test_a_resumed_sessions_backlog_waits_for_the_digest(fresh: Fresh, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.2 step 4: a day of plain posts and no mention wakes nobody at the first check, however old the posts
    are: the digest's age counts from when the inbox got them, then they come as one digest."""
    backlog(fresh)
    assert await fresh.woken(tries=2) == EMPTY
    assert len(fresh.inbox.unhanded()) == 5
    monkeypatch.setenv("CB_LISTEN_DIGEST_SEC", "1")
    await asyncio.sleep(1.1)
    got = await fresh.wake()
    assert (got["wake"], got["reason"], got["count"]) == (True, "digest", 5), got


@pytest.mark.parametrize("what", ["mention", "dm"])
async def test_a_mention_or_dm_in_the_backlog_wakes_at_once(fresh: Fresh, what: str) -> None:
    backlog(fresh)
    if what == "mention":
        fresh.post("m" * 26, "@agent-me look", fresh.now - 7 * HOUR)
    else:
        fresh.dm()
    got = await fresh.woken(tries=2)
    assert (got["wake"], got["reason"], got["count"]) == (True, "dm", 1), got


# --- what the backfill queued, counted as the push judges (RT-6.16 step 4) -----------------------------

def crown() -> None:
    """This session holds its home's 👑 (the lease's coord file, as test_gate has it)."""
    d = session_file.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{UID}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")


async def test_of_what_the_backfill_read_only_the_mention_wakes_the_listener(fresh: Fresh) -> None:
    """RT-6.2 step 4, RT-6.16 step 4, RT-6.22: the listener's check opens the inbox, and its backfill reads a post
    in the home that addresses nobody, one in a guest channel that addresses nobody (both by a person the agent
    does not trust) and a trusted human's mention. The guest's is no event (`_guest_drop`); the home's is queued
    for the digest and not counted (`gate.digest_only`: this session holds no 👑); the mention is the one that
    wakes."""
    fresh.client.trusted = {HUMAN: "dembaca"}
    fresh.client.guests = {GUEST}
    at = fresh.now - 600_000
    fresh.post("a" * 26, "the build is green again", at, user=PERSON)
    fresh.post("c" * 26, "anyone seen the logs?", at + 1, user=PERSON, channel=GUEST)
    fresh.post("m" * 26, "@agent-me please look", at + 2, user=HUMAN)
    got = await fresh.woken()
    assert (got["wake"], got["reason"], got["count"]) == (True, "dm", 1), got
    assert await fresh.pending() == 1
    waiting = {e.post.id: (e.kind, e.unaddressed, e.gated) for e in fresh.inbox._waiting()}
    assert waiting == {"a" * 26: ("watched_channel", True, ""), "m" * 26: ("mention", False, "")}
    # the guest's post is never handed over; the home's comes with the mention, after it
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == ["m" * 26, "a" * 26]
    assert await fresh.wake() == EMPTY


async def test_a_humans_plain_post_the_backfill_read_wakes_the_listener_of_the_crown(fresh: Fresh) -> None:
    """RT-6.2 step 4, RT-6.16 step 2, RT-6.6 step 5: the same person's post in the home, naming nobody, read by
    the backfill of the session that holds the 👑: the coordinator is not gated where it routes, so the post is
    counted and the listener wakes."""
    fresh.client.trusted = {HUMAN: "dembaca"}
    crown()
    fresh.post("a" * 26, "the build is green again", fresh.now - 600_000, user=PERSON)
    got = await fresh.woken()
    assert (got["wake"], got["reason"], got["count"]) == (True, "addressed", 1), got
    assert await fresh.pending() == 1
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == ["a" * 26]


async def test_a_humans_plain_post_wakes_the_listener_once_the_session_takes_the_crown(fresh: Fresh) -> None:
    """RT-6.16 step 4 (asked at each count), RT-6.53 step 6: read by the backfill while another agent holds the
    👑, the post waits in the queue for the digest and no check wakes for it; once this session holds the 👑
    (`lease.plain_wake`), the next check counts it."""
    fresh.client.trusted = {HUMAN: "dembaca"}
    fresh.post("a" * 26, "the build is green again", fresh.now - 600_000, user=PERSON)
    assert await fresh.woken(tries=2) == EMPTY
    assert await fresh.pending() == 0
    assert [(e.post.id, e.unaddressed) for e in fresh.inbox._waiting()] == [("a" * 26, True)]
    crown()
    got = await fresh.wake()
    assert (got["wake"], got["reason"], got["count"]) == (True, "addressed", 1), got
    assert await fresh.pending() == 1


# --- what stays asleep, and opens nothing -------------------------------------------------------------

@pytest.mark.parametrize("why", ["left the bus", "left the bus, long poll", "its own BYE", "past the window", "wait=0"])
async def test_a_session_that_does_not_listen_opens_nothing(fresh: Fresh, why: str) -> None:
    """RT-6.2 step 3, RT-6.59 step 3: the gates come first. A session that left, one whose process signed off
    with BYE and a listener past its window are woken by nothing and open no connection; `wait=0` asks once and
    opens none either (RT-6.17 step 7)."""
    fresh.dm()
    until = None
    if why.startswith("left the bus"):
        lease.set_left(True)
    elif why == "its own BYE":
        ownpost.record(UID, WORK, Post(id="b" * 26, channel_id=WORK, user_id=UID, create_at=fresh.now,
                                       message="`BYE` · done: x", root_id="h"))
    elif why == "past the window":
        until = fresh.started // 1000 - 1
    if why == "wait=0":
        got = (await fresh.http.get(f"/v1/wake?since={fresh.started}&wait=0")).json()
    else:
        got = await fresh.wake(LONG_POLL if why.endswith("long poll") else LISTENER, until=until)
    assert got == EMPTY
    assert fresh.source.opens == 0 and fresh.inbox._connect_task is None


@pytest.mark.parametrize("how", [LISTENER, LONG_POLL])
async def test_an_inbox_closed_without_a_leave_is_opened_again_by_the_next_check(fresh: Fresh, how: str) -> None:
    """#1700: only a session that left the bus opens nothing; a closed inbox alone is opened again."""
    assert await fresh.wake(how) == EMPTY
    await fresh.inbox.close()
    assert not fresh.inbox.connected
    fresh.dm()
    got = await fresh.wake(how)
    assert (got["wake"], got["reason"]) == (True, "dm"), got
    assert fresh.source.opens == 2


# --- a connect that fails ---------------------------------------------------------------------------

@pytest.mark.parametrize("how", [LISTENER, LONG_POLL])
async def test_a_failed_connect_reaches_the_next_wait_for_events(fresh: Fresh, how: str) -> None:
    """RT-6.2 step 1: the poll never fails over the connect, and does not take the failure from the agent: its
    next wait_for_events raises it, once. Each poll tries again (none is lost to a kept failure)."""
    fresh.source.fail = RuntimeError("bus down")
    assert await fresh.wake(how) == EMPTY
    opens = fresh.source.opens
    assert await fresh.wake(how) == EMPTY
    assert fresh.source.opens > opens
    with pytest.raises(RuntimeError, match="bus down"):
        await fresh.inbox.wait_for_events(timeout_sec=0.1)
    fresh.source.fail = None
    assert await fresh.inbox.wait_for_events(timeout_sec=0.1) == []


async def test_a_connect_that_fails_after_the_polls_wait_reaches_the_next_wait_for_events(
        fresh: Fresh, monkeypatch: pytest.MonkeyPatch) -> None:
    """The listener's poll joins the connect for CONNECT_WAIT_SEC and leaves it running: a failure after that is
    kept for the agent as well."""
    monkeypatch.setattr(hookapi, "CONNECT_WAIT_SEC", 0.05)
    fresh.source.fail, fresh.source.delay = RuntimeError("bus down"), 0.3
    t0 = time.monotonic()
    assert await fresh.wake() == EMPTY
    assert time.monotonic() - t0 < 0.25
    task = fresh.inbox._connect_task
    assert task is not None and not task.done()  # still on its way
    await asyncio.wait({task})
    with pytest.raises(RuntimeError, match="bus down"):
        await fresh.inbox.wait_for_events(timeout_sec=0.1)


@pytest.mark.parametrize("how", [LISTENER, LONG_POLL])
async def test_a_later_connect_that_succeeds_leaves_no_old_failure(fresh: Fresh, how: str) -> None:
    """A failure nobody was told of is over once a later poll's connect got through: the agent's
    wait_for_events gets its messages, not an error about a bus that is up."""
    fresh.source.fail = RuntimeError("bus down")
    assert await fresh.wake(how) == EMPTY
    assert fresh.inbox._connect_error is not None
    fresh.source.fail = None
    fresh.dm()
    got = await fresh.wake(how)
    assert (got["wake"], got["reason"]) == (True, "dm"), got
    assert fresh.inbox._connect_error is None
    assert [e.post.id for e in await fresh.inbox.wait_for_events(timeout_sec=1)] == ["x" * 26]


async def test_a_connect_slower_than_the_polls_wait_goes_on_by_itself(
        fresh: Fresh, monkeypatch: pytest.MonkeyPatch) -> None:
    """The poll answers within its wait (the shell gives up after CB_BUS_MAX_TIME); the connect it started is not
    cut, and the next poll finds what it queued."""
    monkeypatch.setattr(hookapi, "CONNECT_WAIT_SEC", 0.05)
    fresh.source.delay = 0.3
    fresh.dm()
    assert await fresh.wake() == EMPTY
    task = fresh.inbox._connect_task
    assert task is not None
    await asyncio.wait({task})
    got = await fresh.woken()
    assert (got["wake"], got["reason"]) == (True, "dm"), got
    assert fresh.source.opens == 1


# --- the crown --------------------------------------------------------------------------------------

@pytest.mark.parametrize("how", [LISTENER, LONG_POLL])
async def test_the_crown_sees_the_same_whoever_opened_the_inbox(fresh: Fresh, monkeypatch: pytest.MonkeyPatch,
                                                                how: str) -> None:
    """RT-6.6 step 6, RT-6.38 step 5: the listener's poll opens the inbox by the long poll's own way, so the lease
    is ticked once, at the connect and before the backfill, and never again by a poll; and a live post is
    reported to the receipts (`receipt.arrived`, what the holder's self-yield counts) alike."""
    ticks: list[str] = []
    owed: list[tuple[str, str, bool]] = []

    async def command(_client: Any, action: str, _to: str = "") -> str:
        ticks.append(action)
        return ""

    async def arrived(_client: Any, post: Post, uid: str, gated: bool, *_rest: Any) -> None:
        owed.append((post.id, uid, gated))

    monkeypatch.setattr(server.lease, "command", command)
    monkeypatch.setattr(receipt, "arrived", arrived)
    assert await fresh.wake(how) == EMPTY
    assert ticks == ["tick"]
    fresh.source.push(PostEvent(post=Post(id="q" * 26, channel_id=WORK, user_id=OTHER, create_at=fresh.now + 1,
                                          message="@agent-me who takes this?"), channel_type="O", edited=False))
    got = await fresh.wake(how)
    assert got["wake"], got
    assert ticks == ["tick"] and owed == [("q" * 26, UID, False)]


# --- over the real NatsPort ---------------------------------------------------------------------------

NATS_LANE = f"{WORK}{watermark.NATS_LANE}"
MM = "m" * 26


class Rig:
    port: NatsPort
    fake: Any
    inbox: WebSocketInbox
    http: httpx.AsyncClient
    started: int

    async def wake(self) -> dict[str, Any]:
        """One poll of the listener: since its start, a window of ten minutes."""
        r = await self.http.get(f"/v1/wake?since={self.started}&until={self.started // 1000 + 600}")
        assert r.status_code == 200, r.text
        return dict(r.json())

    async def woken(self, tries: int = 4) -> dict[str, Any]:
        got: dict[str, Any] = {}
        for _ in range(tries):
            got = await self.wake()
            if got["wake"]:
                break
            await asyncio.sleep(0.2)
        return got

    async def pending(self) -> int:
        return int((await self.http.get("/v1/pending")).json()["count"])

    def mark(self, lane: str) -> int:
        m = watermark.read(identity.key_now(self.port)).get(lane)
        return m.at if m is not None else 0


@pytest.fixture
async def rig(monkeypatch: pytest.MonkeyPatch) -> Any:
    """One server process of a session without a bot: its bus is up, no inbox is open (test_restart_dms.process),
    its last own post an earlier process's HELLO (the listen gates), a project channel."""
    hookapi._own_cache.clear()
    port, inner, fake = make()
    inner.registrar.session = None
    inner.token = None
    port._project_name = "proj"
    port._people_ids["home"] = WORK
    port._history = History([])  # type: ignore[method-assign]  # the bridge's history: an empty channel
    # The session's own attestation: `hu:dembaca` is its trusted human (RT-6.41), or the wake gate holds a
    # person's post back (RT-6.16) and nothing wakes.
    fake.attestations[ME] = Attestation(owner_anchor="dembaca", owner_name="dembaca",
                                        trusted=(("dembaca", "dembaca"),), cut=False, exp=1e12)
    me = identity.key_now(port)
    assert me == ME
    ownpost.record(me, WORK, Post(id="n1:home:5", channel_id=WORK, user_id=me,
                                  create_at=int(time.time() * 1000) - 3_600_000, message="HELLO · agent-me"))
    ownpost.returned()
    client = compose.Remembered(port)  # type: ignore[arg-type]
    inbox = WebSocketInbox(client=client, watched_channel_ids={WORK},  # type: ignore[arg-type]
                           source=NatsEvents(port), on_queue=hookapi.ring)

    async def get() -> Any:
        return client

    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(stall, "waiting", lambda: False)
    assert hookapi.connect is server._wake_connect and hookapi.queued is server._inbox_queued
    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    out = Rig()
    out.port, out.fake, out.inbox = port, fake, inbox
    async with httpx.AsyncClient(base_url=api.endpoint, timeout=10,
                                 headers={"Authorization": f"Bearer {api.key}"}) as http:
        out.http = http
        out.started = int(time.time() * 1000)  # the listener's STARTED: its `since`
        yield out
    await api.close()
    await inbox.close()


async def mention(port: NatsPort, seq: int, at_ms: int, sender: str = BOB) -> str:
    """An agent's mention in the home as the consumer delivers it (a replay by the read mark's cursor, or live)."""
    await port._on_event(Event("home", sender, seq, at_ms / 1000, Message("post", f"@{ME} please look {seq}")))
    return f"n1:home:{seq}"


def person_raw(at_ms: int, mm: str = MM) -> dict[str, Any]:
    return {"id": mm, "channel_id": WORK, "user_id": "u" * 26, "create_at": at_ms,
            "message": f"@{ME} look", "anchor": "dembaca", "root_id": ""}


async def person_mention(rig: Rig, at_ms: int, mm: str = MM) -> str:
    """A person's mention the bridge carried, delivered by the people's consumer (`<bus>.hu`): what a kept
    consumer (within its inactivity hour) still pushes to a new process, or what comes live before the inbox
    opens."""
    rig.fake.approvers.add("dembaca")
    rig.port._history = History([person_raw(at_ms, mm)])  # type: ignore[method-assign]
    msg = PersonMessage("post", mm, "dembaca", text=f"@{ME} look")
    await rig.port._on_person(PersonEvent("home", "dembaca", 20, at_ms / 1000, msg))
    return mm


async def test_a_replayed_dm_wakes_the_listener_before_the_first_wait(rig: Rig) -> None:
    """RT-6.36 step 7: written while no process ran, replayed by the `@dm` read mark's cursor at the first
    CONNECT and kept by the port until an inbox opens: the listener's poll opens it."""
    old = await dm(rig.port, 21, at=rig.port._born_ms / 1000 - 3 * 24 * 3600)
    assert cursor(rig.port) == 20  # held before it
    got = await rig.woken()
    assert got["wake"], got
    assert cursor(rig.port) == 20  # only looked
    assert await handed(rig.inbox) == [(old, True)]
    assert cursor(rig.port) == 21


async def test_a_dm_after_the_start_wakes_the_listener_before_the_first_wait(rig: Rig) -> None:
    """RT-6.36 step 7: after the process and the listener started, before any wait_for_events."""
    new = await dm(rig.port, 22)
    got = await rig.woken()
    assert got["wake"], got
    assert cursor(rig.port) == 21
    assert await handed(rig.inbox) == [(new, False)]
    assert cursor(rig.port) == 22


async def test_an_agents_mention_from_before_the_start_wakes_the_listener(rig: Rig) -> None:
    """RT-6.2 step 4: written while no process ran, replayed by the read mark's NATS lane: in the port's memory, in
    no queue, older than the listener's `since`."""
    at = rig.started - 600_000
    watermark.advance(ME, NATS_LANE, "n1:home:9", at - 60_000)  # the last post handed over before the process ended
    old = await mention(rig.port, 10, at)
    got = await rig.woken()
    assert got["wake"], got
    assert rig.mark(NATS_LANE) == at - 60_000  # only looked
    assert await rig.pending() == 1
    assert await handed(rig.inbox) == [(old, False)]
    assert rig.mark(NATS_LANE) == at


async def test_an_agents_mention_from_before_the_start_without_a_mark_wakes_the_listener(rig: Rig) -> None:
    """The same for a lane that never had a mark: the backfill seeds it before the post."""
    at = rig.started - 600_000
    old = await mention(rig.port, 10, at)
    got = await rig.woken()
    assert got["wake"], got
    assert rig.mark(NATS_LANE) < at  # only looked: the seed is before it
    assert await handed(rig.inbox) == [(old, False)]
    assert rig.mark(NATS_LANE) == at


async def test_an_agents_mention_after_the_listeners_start_wakes_it(rig: Rig) -> None:
    """After the listener's `since`: one poll, and the mark still waits for the hand-over."""
    at = int(time.time() * 1000) + 5
    new = await mention(rig.port, 11, at)
    got = await rig.wake()
    assert got["wake"], got
    assert rig.mark(NATS_LANE) < at
    assert await handed(rig.inbox) == [(new, False)]
    assert rig.mark(NATS_LANE) == at


async def test_a_persons_mention_delivered_before_the_listeners_start_wakes_it(rig: Rig) -> None:
    """A person's post the people's consumer delivered with no inbox open (the port keeps it, #450), older than
    the listener's `since`."""
    at = rig.started - 600_000
    old = await person_mention(rig, at)
    got = await rig.woken()
    assert got["wake"], got
    assert rig.mark(WORK) < at  # only looked
    assert [p for p, _ in await handed(rig.inbox)] == [old]
    assert rig.mark(WORK) == at


async def test_a_persons_mention_after_the_listeners_start_wakes_it(rig: Rig) -> None:
    at = int(time.time() * 1000) + 5
    new = await person_mention(rig, at)
    got = await rig.wake()
    assert got["wake"], got
    assert rig.mark(WORK) < at
    assert [p for p, _ in await handed(rig.inbox)] == [new]
    assert rig.mark(WORK) == at


async def test_a_persons_mention_in_the_history_beside_a_replayed_agents_post_wakes_the_listener(rig: Rig) -> None:
    """Not delivered over NATS (the people's consumer was gone), but the home's NATS lane has a replayed agent's
    post past its mark: the backfill reads the channel, and with it the bridge's history a day back."""
    at = rig.started - 600_000
    rig.fake.approvers.add("dembaca")
    rig.port._history = History([person_raw(at)])  # type: ignore[method-assign]
    watermark.advance(ME, NATS_LANE, "n1:home:9", at - 60_000)
    await rig.port._on_event(Event("home", ALICE, 10, (at + 1000) / 1000, Message("post", "nothing for you")))
    got = await rig.woken()
    assert got["wake"], got
    assert MM in [p for p, _ in await handed(rig.inbox)]


async def test_a_persons_mention_only_in_the_bridges_history_stays_out_of_reach(rig: Rig) -> None:
    """The limit that stays (RT-6.35 step 3: only what such a start can reach comes back): after the people's
    consumer's inactivity hour nothing is delivered over NATS and nothing dates the home's Mattermost lane, so
    the backfill does not read the channel. The opened inbox does not have the post: no wake, and
    wait_for_events does not hand it over either."""
    at = rig.started - 600_000
    rig.fake.approvers.add("dembaca")
    rig.port._history = History([person_raw(at)])  # type: ignore[method-assign]
    assert (await rig.woken(tries=2))["wake"] is False
    assert await handed(rig.inbox) == []
    assert await rig.pending() == 0
