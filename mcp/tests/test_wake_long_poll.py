"""RT-6.17 step 7 (ADR-009 phase 1): GET /v1/wake?wait=S is a long poll. It
answers at once when something wakes the agent by the rules it has without
wait (RT-6.2 step 4), empty at the end of S (a hard deadline), never for a
gated post or past a BYE; a second request replaces the first, which answers
reason "replaced" and gives up its check and heavy slot; a client that goes
and the server's exit end it; the session's checks keep MIN_GAP_SEC apart;
without wait it answers as before; S is capped at 55."""

import asyncio
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

import httpx
import pytest

from choirbus import codexwake, gate, hookapi, life, ownpost, server, session_file, stall, unread
from choirbus.model import Post, Thread, UnreadChannel
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

from fakes import WORK, HookClient

UID = "u" * 26
OTHER = "o" * 26
EMPTY = {"wake": False, "reason": "", "count": 0, "text": ""}
REPLACED = {**EMPTY, "reason": "replaced"}


def post(pid, message, user=OTHER, at=1000):
    return {"id": pid, "user_id": user, "message": message, "create_at": at,
            "root_id": "", "type": "", "props": {}}


@pytest.fixture
async def bus(monkeypatch):
    """A hook API whose agent said HELLO in its project channel; rows are the
    unread counts (RT-6.2 step 1), checks when each wake check started, and
    holds["last"] / holds["own"] an Event a check waits for at its first /
    a late step (unread counted by then)."""
    hookapi._own_cache.clear()
    rows, checks, holds = [], [], {}

    def queued():
        # what waits in the inbox's queue per channel (hookapi.queued, #812): the count of a session over NATS
        return [unread.Pending(UnreadChannel(cid), n, []) for cid, n in rows]

    last, own = hookapi._last, hookapi._own_posts

    async def counted_last(client, query, body):
        checks.append(time.monotonic())
        if holds.get("last") is not None:
            await holds["last"].wait()
        return await last(client, query, body)

    async def held_own(client, uid, body):
        if holds.get("own") is not None:
            await holds["own"].wait()
        return await own(client, uid, body)

    monkeypatch.setattr(hookapi, "queued", queued)
    monkeypatch.setattr(hookapi, "_last", counted_last)
    monkeypatch.setattr(hookapi, "_own_posts", held_own)
    monkeypatch.setattr(hookapi, "MIN_GAP_SEC", 0.0)
    monkeypatch.setattr(stall, "waiting", lambda: False)
    now = int(time.time() * 1000)
    hello = post("h", "HELLO · agent-me", user=UID, at=now - 60_000)
    client = HookClient(uid=UID, posts=[hello])
    client.project_channel_name = "proj"

    async def get():
        return client

    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    http = httpx.AsyncClient(base_url=api.endpoint, timeout=30,
                             headers={"Authorization": f"Bearer {api.key}"})
    yield SimpleNamespace(api=api, http=http, client=client, rows=rows, checks=checks,
                          holds=holds, hello=hello, now=now, q=f"since={now - 30_000}")
    for h in holds.values():
        h.set()
    await http.aclose()
    await api.close()


async def until(cond, sec=3.0):
    for _ in range(int(sec * 100)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("never came")


async def waiting(bus, task, checks=1):
    """Until the long poll has checked `checks` times in all and waits."""
    await until(lambda: len(bus.checks) >= checks and bus.api._poll is not None)
    await asyncio.sleep(0.05)
    assert not task.done()


def free_slots(bus):
    return bus.api._heavy._value


async def test_a_wake_during_the_wait_answers_at_once(bus, monkeypatch):
    """RT-6.17 step 7: a DM that arrives while the request waits answers it
    at once, as /v1/wake without wait would; the inbox rings when it queues,
    so a stall event for the 👑 (RT-6.19) does the same."""
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, task)
    t0 = time.monotonic()
    bus.rows[:] = [("dm", 1)]
    hookapi.ring()
    got = (await asyncio.wait_for(task, 5)).json()
    assert got["wake"] is True and got["reason"] == "dm" and "wait_for_events" in got["text"]
    assert time.monotonic() - t0 < 2
    bus.rows.clear()
    inbox = WebSocketInbox(client=bus.client, on_queue=hookapi.ring)
    monkeypatch.setattr(stall, "waiting", lambda: inbox.waits(stall.KIND))
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, task, checks=len(bus.checks) + 1)
    inbox.notify(stall.KIND, "the bus has stalled")
    got = (await asyncio.wait_for(task, 5)).json()
    assert got["reason"] == "stall"
    assert inbox.waits(stall.KIND)  # only looked: the event waits for wait_for_events


async def test_codex_waits_for_a_claimable_event_despite_digest_and_reaction_counts(bus, monkeypatch):
    digest = {"create_at": bus.now - 1000, "queued_at": 1}

    async def judge_waiting():
        return [], [digest]

    monkeypatch.setattr(hookapi, "judge_waiting", judge_waiting)
    regular = await bus.http.get(f"/v1/wake?{bus.q}&wait=5")
    assert regular.json()["reason"] == "digest"

    async def ask_reactions(*_):
        return 200, {"fresh": 1}

    async def wake_items(events):
        items = [server._PushItem({"kind": event.kind}) for event in events]
        for item, event in zip(items, events, strict=True):
            item.event = event
        return items

    async def addressed(item, *, look):
        assert look
        return item["kind"] == "mention"

    monkeypatch.setattr(hookapi, "ask_reactions", ask_reactions)
    monkeypatch.setattr(server, "_wake_items", wake_items)
    monkeypatch.setattr(server, "_push_addressed", addressed)
    inbox = WebSocketInbox(client=bus.client, on_queue=hookapi.ring)
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_codex_listener", codexwake.Listener())
    inbox._announce(ClassifiedEvent("watched_channel", Post(id="digest", message="digest")))
    claimed = ClassifiedEvent("mention", Post(id="claimed", message="claimed"))
    inbox._out.append(claimed)
    checks = len(bus.checks)
    task = asyncio.create_task(bus.api.codex_wake(bus.now - 30_000, server._codex_waiting))
    await waiting(bus, task, checks=checks + 1)
    assert len(bus.checks) == checks + 1
    mention = ClassifiedEvent("mention", Post(id="addressed", message="addressed"))
    inbox._announce(mention)
    assert await asyncio.wait_for(task, 5) == [server._codex_event(mention)]
    assert server._codex_event(mention) in server._codex_available()
    assert server._codex_event(claimed) not in server._codex_available()
    assert (await bus.http.get(f"/v1/wake?{bus.q}&wait=5")).json()["reason"] == "reaction"


async def test_nothing_within_the_wait_answers_empty_at_its_end(bus, monkeypatch):
    """RT-6.17 step 7: nothing wakes the agent, so the answer is empty once
    `wait` is over; without a ring it checks again every RECHECK_SEC (an
    inbox not connected before the first wait_for_events rings nothing)."""
    t0 = time.monotonic()
    got = await bus.http.get(f"/v1/wake?{bus.q}&wait=1")
    assert got.status_code == 200 and got.json() == EMPTY
    assert 0.9 <= time.monotonic() - t0 < 3
    monkeypatch.setattr(hookapi, "RECHECK_SEC", 0.2)
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, task, checks=len(bus.checks) + 1)
    bus.rows[:] = [("dm", 2)]
    assert (await asyncio.wait_for(task, 3)).json()["count"] == 2


async def test_a_gated_post_or_a_bye_does_not_end_the_wait(bus, monkeypatch):
    """RT-6.17 step 7 with RT-6.16: a post that names the agent but was gated
    rings, is checked and wakes nobody; the next one, not gated, wakes it at
    once. Past a BYE a DM wakes nobody; once the agent posts again it does.
    The waits are long: only the rings end them, never the deadline."""
    d = session_file.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"gate-{UID}.env").write_text(f"GATED=n {int(time.time())}\n")
    gated = post("n", "@agent-me. please look", at=bus.now - 1000)
    bus.client.posts = [gated, bus.hello]
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, task)
    hookapi.ring()
    await waiting(bus, task, checks=2)
    bus.client.posts = [post("m", "@agent-me. and this", at=bus.now - 500), gated, bus.hello]
    hookapi.ring()
    assert (await asyncio.wait_for(task, 3)).json()["reason"] == "addressed"
    monkeypatch.setattr(ownpost, "_here", "b")  # this process's own (RT-6.2 step 3)
    bus.client.posts = [post("b", "BYE · done", user=UID, at=bus.now - 1000)]
    bus.rows[:] = [("dm", 1)]
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    seen = len(bus.checks)
    await waiting(bus, task, checks=seen + 1)
    hookapi.ring()
    await waiting(bus, task, checks=seen + 2)
    bus.client.posts = [post("b2", "HELLO · back", user=UID, at=bus.now - 500)]
    hookapi.ring()
    assert (await asyncio.wait_for(task, 3)).json()["reason"] == "dm"


async def test_a_ring_during_a_running_check_is_not_lost(bus):
    """RT-6.17 step 7: a DM queued while a check runs, past the point where it
    counted, rings; the poll checks again when that check ends."""
    bus.holds["own"] = asyncio.Event()
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await until(lambda: len(bus.checks) == 1)
    await asyncio.sleep(0.05)  # the check counted nothing and waits in its last steps
    bus.rows[:] = [("dm", 1)]
    hookapi.ring()
    bus.holds["own"].set()
    assert (await asyncio.wait_for(task, 3)).json()["reason"] == "dm"
    assert len(bus.checks) == 2


async def test_checks_of_a_session_keep_their_gap(bus, monkeypatch):
    """RT-6.17 step 7: rings within MIN_GAP_SEC of the end of the session's
    last check make one check, once the gap is over; a new request of the
    session keeps the gap too."""
    monkeypatch.setattr(hookapi, "MIN_GAP_SEC", 0.5)
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, task)
    for _ in range(5):
        hookapi.ring()
        await asyncio.sleep(0.02)
    await until(lambda: len(bus.checks) == 2)
    assert bus.checks[1] - bus.checks[0] >= 0.45
    await asyncio.sleep(0.7)
    assert len(bus.checks) == 2 and not task.done()
    bus.rows[:] = [("dm", 1)]
    hookapi.ring()
    assert (await asyncio.wait_for(task, 3)).json()["reason"] == "dm"
    got = (await bus.http.get(f"/v1/wake?{bus.q}&wait=30")).json()
    assert got["reason"] == "dm" and bus.checks[-1] - bus.checks[-2] >= 0.45


async def test_a_second_request_replaces_the_first(bus):
    """RT-6.17 step 7: one waiting request per session; the older one answers
    at once, reason replaced, so a plugin that restarts leaks none and a
    second poller can tell it lost and back off."""
    first = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, first)
    t0 = time.monotonic()
    second = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=1"))
    assert (await asyncio.wait_for(first, 2)).json() == REPLACED
    assert time.monotonic() - t0 < 1 and not second.done()
    assert (await asyncio.wait_for(second, 3)).json() == EMPTY
    assert bus.api._poll is None and not hookapi._bells


async def test_a_replaced_request_gives_up_its_check_and_slot(bus):
    """RT-6.17 steps 1 and 7: two pollers of one session never hold both
    heavy slots; the replaced one's running check is cancelled."""
    bus.holds["last"] = asyncio.Event()  # every check hangs, holding its slot
    a = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await until(lambda: len(bus.checks) == 1)
    assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS - 1
    b = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    assert (await asyncio.wait_for(a, 2)).json() == REPLACED
    await until(lambda: len(bus.checks) == 2)
    assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS - 1
    assert (await bus.http.get("/v1/pending")).status_code == 200  # a slot is free
    c = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    assert (await asyncio.wait_for(b, 2)).json() == REPLACED
    await until(lambda: len(bus.checks) == 3)
    assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS - 1
    bus.rows[:] = [("dm", 1)]
    bus.holds["last"].set()
    assert (await asyncio.wait_for(c, 3)).json()["reason"] == "dm"
    assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS


async def test_wait_is_a_hard_deadline(bus):
    """RT-6.17 step 7: a check that outlasts `wait` is given up and the
    answer is empty at the end, never the route timeout's 502."""
    bus.holds["last"] = asyncio.Event()
    t0 = time.monotonic()
    got = await bus.http.get(f"/v1/wake?{bus.q}&wait=1")
    assert got.status_code == 200 and got.json() == EMPTY
    assert time.monotonic() - t0 < 2.5
    assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS


async def test_without_wait_it_answers_as_before(bus):
    """RT-6.17 step 3: without wait, since and until are needed and the answer
    comes at once (the OpenCode plugin's timer, RT-6.20); a long poll may
    leave until out (no listen window) and gets a 400 for a bad wait;
    wait=0 asks once."""
    until_s = int(time.time()) + 600
    assert (await bus.http.get(f"/v1/wake?{bus.q}")).status_code == 400
    t0 = time.monotonic()
    assert (await bus.http.get(f"/v1/wake?{bus.q}&until={until_s}")).json() == EMPTY
    bus.rows[:] = [("dm", 1)]
    assert (await bus.http.get(f"/v1/wake?{bus.q}&until={until_s}")).json()["reason"] == "dm"
    assert (await bus.http.get(f"/v1/wake?{bus.q}&until={int(time.time()) - 1}")).json() == EMPTY
    assert time.monotonic() - t0 < 2 and bus.api._poll is None
    assert (await bus.http.get(f"/v1/wake?{bus.q}&wait=0")).json()["reason"] == "dm"
    assert (await bus.http.get(f"/v1/wake?{bus.q}&until={until_s}&wait=5")).json()["reason"] == "dm"
    for bad in ("wait=x", "wait=-1", f"{bus.q}&wait=1.5", f"{bus.q}&wait=x", "wait=5",
                f"{bus.q}&until=x&wait=5"):
        assert (await bus.http.get(f"/v1/wake?{bad}")).status_code == 400


async def test_wait_is_capped_at_55_seconds(bus, monkeypatch):
    """RT-6.17 step 7: a longer wait is held MAX_WAIT_SEC (55) at most."""
    assert hookapi.MAX_WAIT_SEC == 55
    assert hookapi.wait_sec({"wait": "600"}) == 55 and hookapi.wait_sec({"wait": "3"}) == 3
    monkeypatch.setattr(hookapi, "MAX_WAIT_SEC", 1)
    t0 = time.monotonic()
    assert (await bus.http.get(f"/v1/wake?{bus.q}&wait=600")).json() == EMPTY
    assert time.monotonic() - t0 < 3


async def test_a_client_that_goes_or_the_servers_exit_ends_the_wait(bus):
    """RT-6.17 step 7: a client that closes its connection ends its wait; the
    server's exit answers a waiting request empty (not replaced)."""
    url = urlsplit(bus.api.endpoint)
    reader, writer = await asyncio.open_connection(url.hostname, url.port)
    writer.write(f"GET /v1/wake?{bus.q}&wait=30 HTTP/1.1\r\nHost: x\r\n"
                 f"Authorization: Bearer {bus.api.key}\r\n\r\n".encode())
    await writer.drain()
    await until(lambda: bus.api._poll is not None and bus.checks)
    writer.close()
    await until(lambda: bus.api._poll is None and not hookapi._bells)
    task = asyncio.create_task(bus.http.get(f"/v1/wake?{bus.q}&wait=30"))
    await waiting(bus, task, checks=len(bus.checks) + 1)
    await bus.api.close()
    assert (await asyncio.wait_for(task, 3)).json() == EMPTY


async def test_a_long_poll_opens_the_inbox_before_it_checks(bus, monkeypatch):
    """RT-6.17 step 7 (ADR-009 phase 2): the first long poll connects the
    inbox's socket, so a post rings the wait from then on; a connect that
    fails does not stop the check, and wait=0 connects nothing. Without wait
    the check opens it too, after its gates, and waits at most CONNECT_WAIT_SEC
    (RT-6.2 step 4, #1639; tests/test_listener_opens_inbox.py)."""
    order = []

    async def connect(wait=None):
        order.append("connect" if wait is None else f"connect {wait}")

    orig = hookapi._last

    async def noting_last(client, query, body):
        order.append("check")
        return await orig(client, query, body)

    monkeypatch.setattr(hookapi, "connect", connect)
    monkeypatch.setattr(hookapi, "_last", noting_last)
    got = (await bus.http.get(f"/v1/wake?{bus.q}&wait=1")).json()
    assert got["wake"] is False and order[:2] == ["connect", "check"]

    async def broken(wait=None):
        raise RuntimeError("no token")

    monkeypatch.setattr(hookapi, "connect", broken)
    bus.rows[:] = [("dm", 1)]
    got = (await bus.http.get(f"/v1/wake?{bus.q}&wait=5")).json()
    assert got["wake"] is True and got["reason"] == "dm"  # looked all the same

    order.clear()
    monkeypatch.setattr(hookapi, "connect", connect)
    await bus.http.get(f"/v1/wake?{bus.q}&wait=0")
    assert order == ["check"]

    order.clear()
    await bus.http.get(f"/v1/wake?{bus.q}&until={int(time.time()) + 600}")
    assert order == ["check", f"connect {hookapi.CONNECT_WAIT_SEC}"]


BYE = "`BYE` · session ended without sign-off"


def left_by_an_earlier_process(message=BYE):
    """last-<key>.env as the server process before this one left it: this one posted nothing."""
    f = ownpost.path(UID)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"CHANNEL={WORK}\nID=n1:home:7\nAT=1000\nMSG={message}\nHELLO=n1:home:3\nDIRTY=0\n")


def posted_here(message, pid="n1:home:9"):
    """The agent's own post by this server process, as compose records it."""
    ownpost.record(UID, WORK, Post(id=pid, channel_id=WORK, user_id=UID, create_at=2000, message=message, root_id="n1:home:3"))


async def woken(bus, how="until"):
    """The listener's question (until) or the long poll's (wait), once."""
    query = f"until={int(time.time()) + 600}" if how == "until" else "wait=1"
    return (await bus.http.get(f"/v1/wake?{bus.q}&{query}")).json()


@pytest.mark.parametrize("how", ["until", "wait"])
@pytest.mark.parametrize("what", ["dm", "addressed"])
async def test_the_bye_of_an_earlier_process_leaves_a_resumed_session_reachable(bus, how, what):
    """RT-6.2 step 3: `claude --resume` starts a new server for the same session, whose latest post is the BYE of the one
    before: a DM and a mention wake it before the agent posts anything, and its turn end opens a listen window."""
    left_by_an_earlier_process()
    assert (await woken(bus, how)) == EMPTY
    if what == "dm":
        bus.rows[:] = [("dm", 1)]
    else:
        bus.client.posts = [post("m", "@agent-me. please look", at=bus.now - 1000), bus.hello]
    got = await woken(bus, how)
    assert got["wake"] is True and got["reason"] == what
    bus.rows.clear()
    assert (await bus.http.get("/v1/last-post")).json()["back"] is True
    assert (await bus.http.get("/v1/turn-end?signoff_asked=1")).json()["listen_until"] > time.time()


async def test_a_bye_posted_by_this_process_still_ends_the_window(bus):
    """RT-6.2 step 3: also with an earlier process's BYE before it; a post after it opens the window again."""
    left_by_an_earlier_process()
    posted_here("`BYE` · done: x")
    bus.rows[:] = [("dm", 1)]
    assert await woken(bus) == EMPTY and await woken(bus, "wait") == EMPTY
    bus.rows.clear()
    assert "back" not in (await bus.http.get("/v1/last-post")).json()
    assert "listen_until" not in (await bus.http.get("/v1/turn-end?signoff_asked=1")).json()
    posted_here("PROGRESS · more", "n1:home:10")
    bus.rows[:] = [("dm", 1)]
    assert (await woken(bus))["reason"] == "dm"


async def test_a_session_that_left_is_not_back_by_an_earlier_process_bye(bus):
    """RT-6.59 (#1608): after `/choirbus:leave` with an earlier process's BYE as the latest post, nothing says `back`
    and the turn end opens no listen window: no listener would be woken by anything."""
    from choirbus import lease

    left_by_an_earlier_process()
    lease.set_left(True)
    assert "back" not in (await bus.http.get("/v1/last-post")).json()
    assert "listen_until" not in (await bus.http.get("/v1/turn-end?signoff_asked=1")).json()


@pytest.mark.parametrize("last", ["the BYE of the leave", "an earlier process's BYE", "no BYE"])
async def test_after_a_leave_nothing_wakes_until_the_join(bus, monkeypatch, last):
    """RT-6.59 steps 3 and 4: whatever the agent's latest post is, a session that left is woken by nothing;
    `/choirbus:join` brings it back, before the agent posts again."""
    async def start():
        return None

    monkeypatch.setattr(server, "_nats_start", start)
    monkeypatch.setattr(server, "_nats_task", None)
    monkeypatch.setattr(server, "_client", None)
    left_by_an_earlier_process()
    if last != "an earlier process's BYE":
        posted_here("`BYE` · done: x" if last == "the BYE of the leave" else "`IDLE` · done: x")
    await server._leave_bus()
    bus.rows[:] = [("dm", 1)]
    assert await woken(bus) == EMPTY and await woken(bus, "wait") == EMPTY
    assert await server.rejoin() is True
    assert (await woken(bus))["reason"] == "dm"


# --- a check without wait whose caller leaves (#1702) ---

async def asked(bus, line, body=b""):
    """A raw request, so that its caller can leave: (reader, writer)."""
    url = urlsplit(bus.api.endpoint)
    reader, writer = await asyncio.open_connection(url.hostname, url.port)
    writer.write(f"{line} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {bus.api.key}\r\n"
                 f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    await writer.drain()
    return reader, writer


async def test_a_check_ends_when_its_caller_leaves(bus):
    """RT-6.17 step 1: the listener's check is given up with its slot once the listener is gone, so checks nobody
    waits for never fill both slots."""
    bus.holds["last"] = asyncio.Event()  # every check hangs, holding its slot
    for n, how in enumerate((f"until={int(time.time()) + 600}", "wait=0", f"until={int(time.time()) + 600}")):
        _, writer = await asked(bus, f"GET /v1/wake?{bus.q}&{how}")
        await until(lambda n=n: len(bus.checks) == n + 1)
        assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS - 1
        writer.close()
        await until(lambda: free_slots(bus) == hookapi.MAX_HEAVY_RUNS, sec=2)
    assert bus.api._open == 0


async def test_a_post_goes_through_though_its_caller_leaves(bus, monkeypatch):
    """RT-6.17 step 1: only the check is given up. What writes ends as it began."""
    go, begun, done = asyncio.Event(), [], []
    real = hookapi._ROUTES[("POST", "/v1/post")]

    async def slow(client, query, body):
        begun.append(body)
        await go.wait()
        done.append(body)
        return 200, {}

    monkeypatch.setitem(hookapi._ROUTES, ("POST", "/v1/post"), slow)
    monkeypatch.setattr(hookapi, "_HEAVY_ROUTES", hookapi._HEAVY_ROUTES | {slow})
    assert real in hookapi._HEAVY_ROUTES
    _, writer = await asked(bus, "POST /v1/post", b'{"message": "RESULT"}')
    await until(lambda: begun)
    writer.close()
    await asyncio.sleep(0.2)
    assert free_slots(bus) == hookapi.MAX_HEAVY_RUNS - 1  # still at it
    go.set()
    await until(lambda: done)
    await until(lambda: free_slots(bus) == hookapi.MAX_HEAVY_RUNS)


@pytest.mark.parametrize("how", ["until=9999999999", "wait=5"])
@pytest.mark.parametrize("there", [True, False])
async def test_a_wake_nobody_took_is_not_noted_as_pushed(bus, monkeypatch, how, there):
    """RT-6.17 step 4: a wake waits to be taken up only when its caller was there for the answer."""
    monkeypatch.setattr(life, "_turn", False)
    monkeypatch.setattr(life, "_untaken", 0.0)
    reader = asyncio.StreamReader()

    async def wakes(*_args):
        if not there:
            reader.feed_eof()  # the caller leaves as the answer is ready
            await asyncio.sleep(0)
        return 200, {**EMPTY, "wake": True, "reason": "dm"}

    monkeypatch.setattr(hookapi, "wake", wakes)
    query = dict(p.split("=") for p in f"{bus.q}&{how}".split("&"))
    await asyncio.wait_for(bus.api._wake(bus.client, query, {}, reader), 3)
    assert bool(life._untaken) is there


async def test_a_slow_thread_outlives_the_check_that_asked(bus, monkeypatch):
    """RT-6.2 step 4: the read of a thread goes on when the check is given up, holding no slot; the next check
    has it and wakes. No thread is read twice at once."""
    monkeypatch.setattr(gate, "_roots", {})
    monkeypatch.setattr(gate, "_failed", {})
    root, go, reads = "r" * 26, asyncio.Event(), []
    # this agent's own reply lies outside what the request reads: only the thread tells
    bus.client.posts.insert(0, {**post("a", "after lunch", at=bus.now), "root_id": root})

    async def thread(post_id):
        reads.append(post_id)
        await go.wait()
        return Thread(root, posts=(Post(id=root, user_id=OTHER, message="x"),
                                   Post(id="m", root_id=root, user_id=UID, message="on it")))

    monkeypatch.setattr(bus.client, "thread", thread)
    line = f"GET /v1/wake?{bus.q}&until={int(time.time()) + 600}"
    for _ in range(2):
        _, writer = await asked(bus, line)
        await until(lambda: reads and free_slots(bus) < hookapi.MAX_HEAVY_RUNS)
        await asyncio.sleep(0.05)
        writer.close()
        await until(lambda: free_slots(bus) == hookapi.MAX_HEAVY_RUNS, sec=2)
    go.set()
    await asyncio.sleep(0.05)
    got = (await bus.http.get(line.removeprefix("GET "))).json()
    assert (got["wake"], got["reason"]) == (True, "addressed"), got
    assert reads == [root]
