"""RT-6.65 step 8 (#1645) with RT-6.59: a person's mention of the agent, or reply in the agent's thread, written
while the session was off the bus by `/choirbus:leave` (`session_end`; the MCP server's process keeps running) and
read after `/choirbus:join` in the SAME process. Expected as for a process that ended: it arrives once, `replayed`
and `stale` (never `from_trusted_human`: the agent asks first), and not again at a later restart.

What is real here: `server.session_end` (the inbox closed and forgotten, `NatsPort.stop`, the left mark),
`server.rejoin` (its gate and task), the same `NatsPort` before and after (its keys, its `_born_ms`, its
`_backlog_prior`), `nats_port._backlog_of` for the rejoin's backlog (the marks file by `backlog.marks_path`, patched
to the test's file), a new inbox as `server._get_inbox` makes one after a leave, `unread.after` and the inbox's
backfill.

What is modelled (`leave`, `join`): `server._nats_start` is replaced by what `NatsPort.start` does to the port at a
start (a new bus, a new backlog from `_backlog_of`, the thread reads and the floor of the start forgotten), since
the real one needs a login and a NATS server; the port's bus is the test world's fake, used again after the leave
(it holds the records, and its sequence goes on as the stream's); the bus that evaluates the backlog is a unit
`NatsBus` beside it, as in test_person_mention_while_off (`process`); a connected bus's `bye` at its stop is
`Backlog.bye` called by hand; the login service is `consumer`: it starts the people's consumer after the hello's
`@hu.home` where the backlog names one, and without one makes it anew at the stream's next message
(services/auth/internal/consumers/restart.go `startOf`), so nothing from the leave comes. The process's start is
set 18 minutes back (`_born_ms`, the backlog's `live_from`), so the posts' times stand in the session's life. The
login's renewal (`renewal`) is the bridge's signal taken away and given back between two looks at it, which is
what a look during the reconnect sees; whether a real renewal's reconnect is seen by a look is not modelled."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from fakes import WORK
from test_nats_port import ALICE, ME
from test_natsbus import _unit_bus
from test_person_mention_while_off import (
    MM,
    MY_BOT,
    STALE,
    Proc,
    Threads,
    _own_post,
    asks_first,
    away,
    copy_raw,
    lean,
    now_ms,
    person_raw,
    post_body,
    process,
)
from test_ask_over_nats import MM_COPY, MM_REPLY

from choirbus import backlog, lease, nats_port, server
from choirbus.nats_port import NatsEvents
from choirbus.natsbus import Event, Message
from choirbus.websocket_inbox import WebSocketInbox

BEFORE = "b" * 26                       # the person's mention handed over before the leave
BORN, PRE, OFF = 18 * 60.0, 15 * 60.0, 10 * 60.0  # s ago: the process began, the post before the leave, the one during it
Row = tuple[int, bytes, float]          # the people's stream of home: sequence, body, stored so many s ago


async def up(monkeypatch: pytest.MonkeyPatch, path: Path, history: Threads, earlier: bool) -> tuple[Proc, list[Row]]:
    """The session's one process, on the bus: begun 18 minutes ago, a person's mention 41 of 15 minutes ago handed
    over (the durable mark at 41, the read mark at that post). `earlier`: a process before it left its marks (a
    position at 40); else the agent is new, and its first start found no marks file."""
    monkeypatch.setattr(backlog, "marks_path", lambda key: path)
    monkeypatch.setattr(server, "_nats_task", None)
    if earlier:
        await away(monkeypatch, path, "bye", history)
    p = process(monkeypatch, path, history)
    p.port._backlog_prior.setdefault(ME, p.backlog.prior)  # nats_port._backlog_of at the first start
    p.port._earlier(ME)                                     # NatsPort.start: what an earlier process left
    p.port._born_ms = now_ms() - int(BORN * 1000)
    p.backlog.live_from = time.time() - BORN
    assert p.backlog.starts() == ({"home": 40} if earlier else {})
    await p.inbox.ensure_connected()
    stream: list[Row] = [(41, post_body(BEFORE, f"@{ME} before the leave"), PRE)]
    history.posts.append(person_raw(now_ms() - int(PRE * 1000), BEFORE, f"@{ME} before the leave"))
    await p.deliver(*stream[0][:2], age=PRE)
    await p.verdict()
    got = await p.items()
    assert [i["id"] for i in lean(got)] == [BEFORE], lean(got)
    assert backlog.load_marks(path).seq == {"home": 41}
    return p, stream


async def leave(monkeypatch: pytest.MonkeyPatch, p: Proc) -> None:
    """`/choirbus:leave`: the real `session_end`; the unit bus stops with it, as a connected one says bye."""
    monkeypatch.setattr(server, "_client", p.client)
    assert json.loads(await server.session_end())["ok"] is True
    assert server._inbox is None and p.port._bus is None and p.port.left and lease.has_left()
    await p.bus.stop()
    p.backlog.bye()  # NatsBus.stop of a connected bus (`_backlog_bye`)
    assert backlog.load_marks(p.backlog.path).clean is True


async def join(monkeypatch: pytest.MonkeyPatch, p: Proc, history: Threads) -> Proc:
    """`/choirbus:join` in the same process: the real `rejoin`, whose start does to the same port what
    `NatsPort.start` does; then a new inbox (`server._get_inbox` after a leave)."""
    port, q = p.port, Proc()

    async def start() -> None:
        bus, _ = _unit_bus()
        b = nats_port._backlog_of(ME, port._backlog_prior, None)
        assert b is not None
        port._back_reads, port._back_floor = None, None
        port.use_bus(p.fake)
        bus.backlog = p.fake.backlog = b
        bus._on_person = port._on_person  # type: ignore[method-assign]
        bus.on_people_off = port._on_people_off
        bus.on_answer = port._on_console_answer
        bus.attestation_known = lambda agent: True  # type: ignore[method-assign]
        bus._presence_read = True
        now = time.time()
        b.next_cuts(now)
        b.logged_in(now)
        q.bus, q.backlog = bus, b

    monkeypatch.setattr(server, "_nats_start", start)
    assert await server.rejoin() is True
    assert server._nats_task is not None
    await server._nats_task
    assert not port.left and not lease.has_left() and port._bus is p.fake
    inbox = WebSocketInbox(client=p.client, watched_channel_ids={WORK}, source=NatsEvents(port))
    monkeypatch.setattr(server, "_inbox", inbox)
    q.port, q.fake, q.client, q.inbox = port, p.fake, p.client, inbox
    return q


async def consumer(q: Proc, stream: list[Row]) -> list[int]:
    """The login service after a login of `q`: the people's consumer of home starts after the hello's `@hu.home`
    and delivers what the stream holds past it; a hello without one gets a consumer made anew at the stream's
    next message, which delivers nothing of `stream`. Returns the sequences delivered."""
    start = q.backlog.starts().get("home")
    rows = [r for r in stream if start is not None and r[0] > start]
    for n, (seq, body, age) in enumerate(rows):
        await q.deliver(seq, body, age=age, pending=len(rows) - n - 1)
    await q.verdict()
    return [r[0] for r in rows]


def written_during_the_leave(history: Threads, stream: list[Row], seq: int, mm: str = MM,
                             text: str = f"@{ME} please look", **body: Any) -> None:
    """A person's post of ten minutes ago: in the stream, and in the bridge's history."""
    stream.append((seq, post_body(mm, text, **body), OFF))
    history.posts.append(person_raw(now_ms() - int(OFF * 1000), mm, text, root=str(body.get("mm_root", ""))))


def only(items: list[dict[str, Any]], mm: str) -> list[dict[str, Any]]:
    return [i for i in items if i["post"]["id"] == mm]


async def later_restart(monkeypatch: pytest.MonkeyPatch, path: Path, history: Threads, stream: list[Row],
                        mm: str) -> None:
    """The next process of the session, after a clean end: `mm` does not come again by either path."""
    p3 = process(monkeypatch, path, history)
    await p3.port._on_event(Event("home", ALICE, 190, time.time(), Message("post", "nothing for you")))
    await p3.inbox.ensure_connected()
    await consumer(p3, stream)
    again = only(await p3.items(), mm)
    assert again == [], lean(again)
    await p3.end()


def as_a_post_from_while_off(got: list[dict[str, Any]]) -> None:
    assert len(got) == 1, f"once: {lean(got)}"
    asks_first(got[0])


# --- the people's consumer ------------------------------------------------------------------------------

@pytest.mark.parametrize("earlier", [True, False], ids=["a process before left marks", "a new agent"])
async def test_a_mention_written_during_a_leave_arrives_once_replayed_after_the_join(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: bool) -> None:
    """RT-6.65 step 8 with RT-6.59: session up, `/choirbus:leave`, a person names the agent in its home,
    `/choirbus:join` in the same process, nothing else new in the home: the mention reaches the agent once,
    `replayed` and `stale` (ten minutes old: the agent still asks first), the mention handed over before the leave
    not again; and not at a later restart."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, earlier)
    await leave(monkeypatch, p)
    written_during_the_leave(history, stream, 42)
    q = await join(monkeypatch, p, history)
    await q.inbox.ensure_connected()
    delivered = await consumer(q, stream)
    items = await q.items()
    assert only(items, BEFORE) == [], "handed over before the leave: not again"
    got = only(items, MM)
    assert got, (f"the mention written during the leave did not arrive: the hello's people start "
                 f"{q.backlog.starts()}, the consumer delivered {delivered}, the history was asked "
                 f"{[a for a in history.asked if not a.get('thread')]}")
    as_a_post_from_while_off(got)
    await q.end()
    await later_restart(monkeypatch, path, history, stream, MM)


@pytest.mark.parametrize("earlier", [True, False], ids=["a process before left marks", "a new agent"])
async def test_a_reply_in_the_agents_thread_written_during_a_leave_arrives_once_replayed_after_the_join(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: bool) -> None:
    """The same for a person's reply under a post of the agent itself, which names nobody."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, earlier)
    own = await _own_post(p)
    history.posts.append(copy_raw(MM_COPY, f"n1:home:{own}", now_ms() - int(PRE * 1000) + 1000, by=MY_BOT))
    await leave(monkeypatch, p)
    written_during_the_leave(history, stream, own + 1, MM_REPLY, "and the tests?", root=own, mm_root=MM_COPY)
    q = await join(monkeypatch, p, history)
    await q.inbox.ensure_connected()
    delivered = await consumer(q, stream)
    items = await q.items()
    got = only(items, MM_REPLY)
    assert got, (f"the reply written during the leave did not arrive: the hello's people start "
                 f"{q.backlog.starts()}, the consumer delivered {delivered}")
    as_a_post_from_while_off(got)
    await q.end()
    await later_restart(monkeypatch, path, history, stream, MM_REPLY)


# --- the bridge's history -------------------------------------------------------------------------------

@pytest.mark.parametrize("earlier", [True, False], ids=["a process before left marks", "a new agent"])
async def test_the_bridges_history_brings_a_mention_written_during_a_leave_replayed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: bool) -> None:
    """The second path: after the join an agent's post arrives before the inbox opens, so its backfill reads the
    home and with it the bridge's history, which holds the mention written during the leave; the people's
    consumer comes after it. One item, `replayed`, whichever path brought it; not again at a later restart."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, earlier)
    await leave(monkeypatch, p)
    written_during_the_leave(history, stream, 42)
    q = await join(monkeypatch, p, history)
    await q.port._on_event(Event("home", ALICE, 90, time.time(), Message("post", "nothing for you")))
    by_history = await q.items()  # the inbox opens: the backfill
    assert [a for a in history.asked if not a.get("thread")], "the backfill read the home's history"
    await consumer(q, stream)
    items = by_history + await q.items()
    assert only(items, BEFORE) == [], "handed over before the leave: not again"
    got = only(items, MM)
    assert got, f"the mention did not arrive from the history either: {lean(items)}"
    as_a_post_from_while_off(got)
    await q.end()
    await later_restart(monkeypatch, path, history, stream, MM)


async def test_the_history_is_not_read_at_the_join_when_nothing_else_is_new_in_the_home(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The backfill's trigger stays as it was: it reads a home only when a lane's newest post is past its read
    mark, and the Mattermost lane is dated by the newest person's post the people's consumer delivered
    (`NatsPort.member_channels`). So at the join the history is not asked; the people's consumer, started after
    the position the leave saved, brings the mention."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, False)
    await leave(monkeypatch, p)
    written_during_the_leave(history, stream, 42)
    before = len(history.asked)
    q = await join(monkeypatch, p, history)
    await q.inbox.ensure_connected()
    assert history.asked[before:] == []
    assert q.backlog.starts() == {"home": 41} and await consumer(q, stream) == [42]
    as_a_post_from_while_off(only(await q.items(), MM))
    await q.end()


@pytest.mark.parametrize("keys", ["held", "forgotten"])
async def test_the_rejoin_starts_after_the_position_the_leave_saved(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, keys: str) -> None:
    """RT-6.65 step 8 with RT-6.59: the rejoin's backlog reads the marks the leave saved (position 41, a clean
    `bye`), not the marks the process's first start found (40): the hello starts the people after 41, the mention
    41 handed over before the leave is not delivered again, and nothing but the one written during the leave is
    judged as from while the session was off; whether or not the port still holds its keys (PEOPLE_KEY_SEC)."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, True)
    assert p.backlog.prior.seq == {"home": 40}
    await leave(monkeypatch, p)
    assert p.port._backlog_prior == {}
    written_during_the_leave(history, stream, 42)
    if keys == "forgotten":
        p.port._keys._at.clear()
    q = await join(monkeypatch, p, history)
    assert q.backlog.prior.seq == {"home": 41} and q.backlog.prior.clean and not q.backlog.fresh
    assert q.backlog.starts() == {"home": 41}
    await q.inbox.ensure_connected()
    assert await consumer(q, stream) == [42]
    assert q.backlog.off("home", 42) == backlog.OFF
    items = await q.items()
    assert [i["id"] for i in lean(items)] == [MM], lean(items)
    await q.end()


async def test_a_start_tried_again_after_the_join_reads_no_crash_of_its_own(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65: the rejoin's first try found the marks of the leave (a clean `bye`) and wrote its own as running;
    a second try of that start (`NatsPort.start`'s retry) judges against what the first one found, not against
    its own running marks as a crash of a moment ago. So does a retry of the process's first start."""
    path, history = tmp_path / "m.json", Threads([])
    p, _stream = await up(monkeypatch, path, history, True)
    first_try = p.port._backlog_prior[ME]
    again = nats_port._backlog_of(ME, p.port._backlog_prior, None)
    assert again is not None and again.prior is first_try and not again.fresh
    await leave(monkeypatch, p)
    q = await join(monkeypatch, p, history)
    on_disk = backlog.load_marks(path)
    assert on_disk.clean is False and on_disk.fresh_crash(time.time()), "the rejoin's own marks: running"
    retry = nats_port._backlog_of(ME, q.port._backlog_prior, None)
    assert retry is not None and retry.prior is q.backlog.prior
    assert retry.prior.clean and not retry.fresh and retry.starts() == {"home": 41}
    await q.end()


# --- a session that got no person's post before it went (the lab's case) ----------------------------------

async def hello_only(monkeypatch: pytest.MonkeyPatch, path: Path, history: Threads) -> tuple[Proc, int]:
    """A brand-new session (no marks file, no read mark) whose only post handed over is its own HELLO, which
    comes back from the stream as every agent's post does; returns its stream sequence."""
    monkeypatch.setattr(backlog, "marks_path", lambda key: path)
    monkeypatch.setattr(server, "_nats_task", None)
    p = process(monkeypatch, path, history)
    p.port._backlog_prior.setdefault(ME, p.backlog.prior)  # nats_port._backlog_of at the first start
    p.port._earlier(ME)                                     # NatsPort.start: nothing left of an earlier process
    assert p.backlog.starts() == {} and p.backlog.prior.at == 0
    await p.inbox.ensure_connected()
    own = await _own_post(p)
    await p.items()
    return p, own


async def test_step0_a_new_session_with_only_its_hello_gets_the_mention_written_during_its_leave(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The lab's round: a new session posts its HELLO and gets no person's post, `/choirbus:leave`, a person names
    it, `/choirbus:join` in the same process: once, `replayed`. The HELLO is the first post this process handed
    over, so it gives the people's position (people's and agents' posts share the stream)."""
    path, history = tmp_path / "m.json", Threads([])
    p, own = await hello_only(monkeypatch, path, history)
    await leave(monkeypatch, p)
    stream: list[Row] = []
    written_during_the_leave(history, stream, own + 1)
    q = await join(monkeypatch, p, history)
    await q.inbox.ensure_connected()
    delivered = await consumer(q, stream)
    got = only(await q.items(), MM)
    assert got, (f"the mention did not arrive: the marks' positions {backlog.load_marks(path).seq}, the hello's "
                 f"people start {q.backlog.starts()}, the consumer delivered {delivered}")
    as_a_post_from_while_off(got)
    await q.end()
    await later_restart(monkeypatch, path, history, stream, MM)


async def test_step0_b_a_new_session_with_only_its_hello_gets_the_mention_written_before_its_next_process(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The same over a restart: the process ends cleanly, a person names the agent, the next process starts."""
    path, history = tmp_path / "m.json", Threads([])
    p, own = await hello_only(monkeypatch, path, history)
    await p.end()
    stream: list[Row] = []
    written_during_the_leave(history, stream, own + 1)
    p2 = process(monkeypatch, path, history)
    await p2.inbox.ensure_connected()
    delivered = await consumer(p2, stream)
    got = only(await p2.items(), MM)
    assert got, (f"the mention did not arrive: the marks' positions {backlog.load_marks(path).seq}, the hello's "
                 f"people start {p2.backlog.starts()}, the consumer delivered {delivered}")
    as_a_post_from_while_off(got)
    await p2.end()
    await later_restart(monkeypatch, path, history, stream, MM)


# --- what the leave's marks count as handed over (#1667: the bus may be left before the inbox closes) ------

QUEUED = "q" * 26


@pytest.mark.parametrize("history_holds_it", [True, False])
async def test_a_post_still_in_the_inboxs_queue_at_the_leave_comes_once_after_the_join(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, history_holds_it: bool) -> None:
    """RT-6.65 steps 7 and 8: a person's mention the people's consumer delivered and the inbox queued, never
    handed to the agent, when the session leaves. The marks the `bye` saves do not count it: the position stays
    before it (its pin), no `done` and no `told` name it. After the join it reaches the agent once, by the
    people's consumer or by the bridge's history, `stale` as every post from before the join."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, False)
    stream.append((42, post_body(QUEUED, f"@{ME} still in the queue"), PRE - 60))
    if history_holds_it:
        history.posts.append(person_raw(now_ms() - int((PRE - 60) * 1000), QUEUED, f"@{ME} still in the queue"))
    await p.deliver(42, stream[-1][1], age=PRE - 60)
    await p.verdict()
    await asyncio.sleep(0.05)  # the inbox's reader queued it; nobody waited for it
    await leave(monkeypatch, p)
    kept = backlog.load_marks(path)
    assert kept.seq == {"home": 41} and kept.done == {} and QUEUED not in kept.told and kept.clean
    q = await join(monkeypatch, p, history)
    assert q.backlog.starts() == {"home": 41}
    await q.inbox.ensure_connected()
    first_items = await q.items()  # the backfill, where the history holds it
    assert await consumer(q, stream) == [42]
    got = only(first_items + await q.items(), QUEUED)
    assert len(got) == 1, f"once: {lean(got)}"
    asks_first(got[0])
    await q.end()
    await later_restart(monkeypatch, path, history, stream, QUEUED)


# --- the login's renewal after the join (RT-6.42 step 12: the gap's replay) ------------------------------

async def renewal(q: Proc) -> None:
    """The bus renews its connection (every natsbus.RENEW_SEC, 14 minutes): while it reconnects no signal of the
    bridge is fresh (`NatsBus.people_switched` of a bus not connected), a look at the signals in that moment
    (`_watch_people`, every PEOPLE_CHECK_SEC) takes the home's people as not heard, and the next look, the
    signal fresh again, replays the gap through the bridge's history from the last people event before it
    (`NatsPort._hear`, `_start_replay`, `_replay`)."""
    q.fake.switched.discard("home")
    await q.port.check_people()
    q.fake.switched.add("home")
    await q.port.check_people()
    await asyncio.gather(*q.port._catching_up)


async def test_a_mention_the_join_handed_over_does_not_come_again_at_the_logins_renewal(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Exactly once over both paths: the people's consumer brings the mention written during the leave at the
    join; fourteen minutes later the renewal's replay reads the bridge's history from before the leave, which
    holds it: the port's keys and its replay memory drop it."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, False)
    await leave(monkeypatch, p)
    written_during_the_leave(history, stream, 42)
    q = await join(monkeypatch, p, history)
    await q.inbox.ensure_connected()
    assert await consumer(q, stream) == [42]
    as_a_post_from_while_off(only(await q.items(), MM))
    before = len(history.asked)
    await renewal(q)
    read = [a for a in history.asked[before:] if not a.get("thread")]
    assert read and read[0]["since"] <= history.posts[-1]["create_at"], f"the replay read past the mention: {read}"
    again = await q.items()
    assert again == [], lean(again)
    await q.end()
    await later_restart(monkeypatch, path, history, stream, MM)


async def test_the_renewals_replay_brings_a_mention_the_consumer_did_not(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The lab's round before this fix, and the second net after it: the people's consumer brings nothing at the
    join (here: it is not run, as a consumer made anew at the stream's next message delivers nothing), the
    backfill does not read the home; the renewal's replay reads the bridge's history from the last people event
    before the leave and hands the mention over, late, once, `replayed` and, written before the join, `stale` as
    by the other two paths. Not again from the consumer after it."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, False)
    await leave(monkeypatch, p)
    written_during_the_leave(history, stream, 42)
    q = await join(monkeypatch, p, history)
    await q.inbox.ensure_connected()
    assert await q.items() == [], "nothing at the join"
    await renewal(q)
    late = await q.items()
    assert only(late, BEFORE) == [], "handed over before the leave: not again"
    as_a_post_from_while_off(only(late, MM))
    assert await consumer(q, stream) == [42]
    again = await q.items()
    assert again == [], lean(again)
    await q.end()
    await later_restart(monkeypatch, path, history, stream, MM)


# --- what a leave is not: a reconnect, a start tried again, a new agent's licence to read old posts --------

async def test_an_outages_replay_while_the_session_runs_stays_trusted(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.42 step 12, RT-6.65 step 8: "always ask first" is for what was written while the session was off. A
    mention written while it ran, which only the replay after a short outage brings (no leave, no restart), comes
    `replayed` and trusted as before, not `stale`."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, True)
    written_during_the_leave(history, stream, 42)  # no leave here: written while the session was on
    await renewal(p)
    got = only(await p.items(), MM)
    assert len(got) == 1, lean(got)
    assert got[0].get("replayed") is True and got[0]["from_trusted_human"] is True and STALE not in got[0]
    await p.end()



async def test_a_reconnect_without_a_leave_marks_no_live_post_as_replayed(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 8: only `/choirbus:join` after a leave sets the time before which the history's posts count
    as from while the session was off (`NatsPort.rejoined`). A renewal of the login, and an inbox that connects
    again, do not: a person's post written ten minutes ago, in this process's life, which the backfill reads from
    the bridge's history, is a live post, with no `replayed`."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, True)
    born = p.port._born_ms
    await renewal(p)
    await p.inbox.close()  # the stream ended (a reconnect): the next wait opens an inbox again
    inbox = WebSocketInbox(client=p.client, watched_channel_ids={WORK}, source=NatsEvents(p.port))
    monkeypatch.setattr(server, "_inbox", inbox)
    p.inbox = inbox
    assert p.port._rejoined_ms == 0 and p.port._back_since_ms() == born and p.port._backlog_prior != {}
    written_during_the_leave(history, stream, 42)  # no leave here: written while the session was on
    await p.port._on_event(Event("home", ALICE, 90, time.time(), Message("post", "nothing for you")))
    got = only(await p.items(), MM)
    assert len(got) == 1 and "replayed" not in got[0] and got[0]["from_trusted_human"] is True, lean(got)
    await p.end()


async def test_a_stop_that_is_no_leave_keeps_what_the_first_start_found(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A stop without a leave (the server's exit, a start that failed) resets nothing: the marks the first start
    found, the keys and the floor stay."""
    path, history = tmp_path / "m.json", Threads([])
    p, _stream = await up(monkeypatch, path, history, True)
    prior, keys = dict(p.port._backlog_prior), p.port._keys
    assert not p.port.left
    await p.port.stop()
    assert p.port._backlog_prior == prior and p.port._keys is keys and p.port._floor_first is None
    await p.inbox.close()


def test_the_first_post_handed_over_gives_the_position_and_never_moves_one(tmp_path: Path) -> None:
    """RT-6.65 step 1: `Backlog.begin` sets a channel's people position where the file holds none, with the
    post's server time as its stamp; a position that is there stays, whether the post is before or after it; so
    does the place of a channel whose people's events this process already holds, passed or pinned."""
    path = tmp_path / "m.json"
    b = backlog.Backlog(path, {})
    b.begin("home", 0, 100.0)
    assert backlog.load_marks(path).seq == {}
    b.begin("home", 101, 100.0)
    kept = backlog.load_marks(path)
    assert kept.seq == {"home": 101} and kept.stamp == {"home": 100.0} and kept.today == {}
    b.begin("home", 90, 50.0)
    b.begin("home", 150, 200.0)
    assert backlog.load_marks(path).seq == {"home": 101}, "never back, never forward"
    assert backlog.Backlog(path, {}).starts() == {"home": 101}

    pinned = backlog.Backlog(tmp_path / "pinned.json", {})
    pin = pinned.pin("guest", 50)  # a person's event on its way to the agent
    pinned.begin("guest", 60, 100.0)
    assert "guest" not in pinned.marks.seq, "not past an event still pinned"
    pinned.handled("guest", 50)
    pinned.begin("guest", 60, 100.0)
    assert pinned.marks.seq.get("guest", 0) < 50
    backlog.let_go(pin)
    assert pinned.marks.seq == {"guest": 50}

    asked = backlog.Backlog(tmp_path / "asked.json", {"home": [30]})  # an open ask: its backlog is held
    assert asked.holds("home")
    asked.begin("home", 60, 100.0)
    assert "home" not in asked.marks.seq, "not past a backlog still held"


async def test_a_post_from_before_this_process_gives_no_position(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 1: an agent's post the read mark replays, written before this process began, says nothing
    of where this session's people begin; a direct message has no channel. The first post of the process's own
    life does, the agent's own included."""
    path = tmp_path / "m.json"
    p = process(monkeypatch, path, Threads([]))
    await p.inbox.ensure_connected()
    await p.port._on_event(Event("home", ALICE, 70, time.time() - 3600, Message("post", "an hour ago")))
    await p.port._on_event(Event("@dm", ALICE, 71, time.time(), Message("post", "a direct message")))
    assert backlog.load_marks(path).seq == {}
    own = await _own_post(p)
    assert backlog.load_marks(path).seq == {"home": own}
    await p.port._on_event(Event("home", ALICE, own + 7, time.time(), Message("post", "later")))
    assert backlog.load_marks(path).seq == {"home": own}
    await p.items()
    await p.end()


async def test_a_new_agent_gets_nothing_from_before_its_first_start_after_a_join_either(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 step 8, RT-6.42 step 9: a brand-new agent's rejoin reads marks of its own, and is still a new
    agent for what the bridge's history holds from before its first start (no read mark of people's posts keeps
    it out): a mention of 25 minutes ago (the process began 18 minutes ago) reaches it by neither path, the one
    written during the leave does."""
    path, history = tmp_path / "m.json", Threads([])
    old = "o" * 26
    history.posts.append(person_raw(now_ms() - 25 * 60_000, old, f"@{ME} from before you were"))
    p, own = await hello_only(monkeypatch, path, history)
    p.port._born_ms = now_ms() - int(BORN * 1000)
    await leave(monkeypatch, p)
    stream: list[Row] = []
    written_during_the_leave(history, stream, own + 1)
    q = await join(monkeypatch, p, history)
    assert q.backlog.prior.at > 0, "the rejoin's marks are its own"
    await q.port._on_event(Event("home", ALICE, own + 5, time.time(), Message("post", "nothing for you")))
    items = await q.items()  # the backfill reads the home's history, a day back
    assert [a for a in history.asked if not a.get("thread")], "the backfill read the home's history"
    assert await consumer(q, stream) == [own + 1]
    items += await q.items()
    assert only(items, old) == [], lean(items)
    as_a_post_from_while_off(only(items, MM))
    await q.end()


async def test_a_leave_whose_bye_failed_counts_as_a_crash_of_a_moment_ago(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """RT-6.65 (the crash rule) with RT-6.59: the bus was not connected at the leave, so no `bye` was said and the
    marks stay as running. The rejoin reads them as a crash of a moment ago: what came past the first event this
    process got live counts as today, a plain post too, each marked `replayed` and `stale`; the mention comes
    once."""
    path, history = tmp_path / "m.json", Threads([])
    p, stream = await up(monkeypatch, path, history, False)
    monkeypatch.setattr(server, "_client", p.client)
    assert json.loads(await server.session_end())["ok"] is True
    await p.bus.stop()  # not connected: the marks written, no `bye`
    assert backlog.load_marks(path).clean is False
    written_during_the_leave(history, stream, 42)
    plain = "p" * 26
    written_during_the_leave(history, stream, 43, plain, "lunch at twelve?")
    q = await join(monkeypatch, p, history)
    assert q.backlog.fresh and q.backlog.starts() == {"home": 41}
    await q.inbox.ensure_connected()
    assert await consumer(q, stream) == [42, 43]
    assert q.backlog.off("home", 43) == backlog.TODAY
    items = await q.items()
    assert only(items, BEFORE) == []
    as_a_post_from_while_off(only(items, MM))
    assert all(i.get("replayed") is True for i in only(items, plain)), lean(items)
    await q.end()
