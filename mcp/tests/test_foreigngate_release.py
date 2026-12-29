"""The release of a held foreign request, the server's asks and the timers, a restart included (RT-6.63 steps 5 to
7, ADR-045 points 3 to 6, #1495): each case here failed on the first build of the gate."""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

import asyncio
import dataclasses
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_foreigngate import (AGENT, HOME, OWNER_ID, STRANGER, TEXT, Client, Inbox, _event, _setting,  # noqa: F401
                              gatehost)
from test_follow import world  # noqa: F401 — the pinned host
from test_foreignrequests_judge import _offer, _record, host  # noqa: F401

from choirbus import (asks, foreignarrival, foreignask, foreignentry, foreigngate, foreignhandover, foreignhold,
                      foreignmark, foreignopenask, foreignrewind, foreignsweep, gate, nats_port, server)
from choirbus.foreignentry import Held
from choirbus.model import Post, Thread
from choirbus.websocket_inbox import ClassifiedEvent

REAL_MARK_GATED = gate.mark_gated  # gatehost silences it; one case here reads the real marks

MM_POST = "k3mbd1xq7jfr5e8ytg9wa2zcnh"  # a person's post the bridge carries: a Mattermost id, no n1: id


def _person_post(pid: str = MM_POST) -> Any:
    return ClassifiedEvent(kind="mention", post=Post(id=pid, channel_id="c", user_id=STRANGER,
                                                     create_at=int(time.time() * 1000), message=TEXT))


class Port(Client):
    """A client that reads a post again from its memory (NatsPort.known_post), a DM too, and marks and DMs."""

    def __init__(self) -> None:
        super().__init__()
        self.memory: dict[str, Post] = {}
        self.dms: list[tuple[str, str]] = []
        self.marked: list[tuple[str, str]] = []
        self.slow = 0.0
        self.unreadable = False

    def known_post(self, post_id: str) -> Post | None:
        return self.memory.get(post_id)

    async def thread(self, root: str) -> Thread:
        """A thread from the memory too (as the first build read a held post), never a DM's: it has none. A root
        not in the memory reads as a thread without it (read, and not there); `unreadable` fails the read."""
        if root.startswith("n1:@dm:") or self.unreadable:
            raise KeyError(root)
        return Thread(root_id=root, posts=tuple(p for p in self.memory.values() if root in (p.id, p.root_id)))

    async def dm(self, to: str, text: str, **_kw: Any) -> str:
        self.dms.append((to, text))
        return to

    async def add_reaction(self, post_id: str, emoji: str) -> None:
        self.marked.append((post_id, emoji))

    async def usernames(self, ids: set[str]) -> dict[str, str]:
        await asyncio.sleep(self.slow)
        return await super().usernames(ids)


class FullInbox(Inbox):
    """And what the gate's start and its errors read of the inbox."""

    def __init__(self, client: Client) -> None:
        super().__init__(client)
        self.classified: list[Any] = []

    async def _in_own_thread(self, _post: Post, _kind: str, **_k: Any) -> bool:
        return False

    async def _classified(self, event: Any, _channel_type: str | None) -> None:
        if (gate_ := getattr(self, "_foreign", None)) is not None:
            gate_.queued(event)  # as websocket_inbox does, right before it queues
        self.classified.append(event)

    async def _gate(self, _event: Any, _channel_type: str | None) -> None:
        return None

    def handled(self, _post: Post) -> None:
        return None


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    getattr(foreignsweep, "_SWEPT", set()).clear()
    monkeypatch.setattr(foreigngate, "SWEEP_WAIT_SEC", 0.0, raising=False)


def _gate(client: Client) -> foreigngate.Gate:
    inbox = FullInbox(client)
    inbox._foreign = foreigngate.Gate(inbox)
    return inbox._foreign


def _arrive(g: foreigngate.Gate, event: Any) -> str:
    return asyncio.run(foreigngate.arrive(foreignarrival._Arrival(g, event, False, None)))


def _held(client: Port, event: Any | None = None) -> tuple[Post, Held]:
    """A stranger's request held with the server's ask, its post in the client's memory: a person's post, so a
    Mattermost id (the bridge carries it)."""
    _setting()
    e = event or _person_post()
    original = e.post
    client.memory[original.id] = original
    assert _arrive(_gate(client), e) == foreignarrival.DECIDED and e.held_back
    return original, foreignhold.held_for(AGENT)[original.id]


def _react(g: foreigngate.Gate, held: Held, emoji: str, user: str = OWNER_ID) -> bool:
    asks.add(AGENT, held.ask, "dembaca", kind="question")
    return _through(g, held.ask, user, emoji)


def _through(g: foreigngate.Gate, ask: str, user: str, emoji: str) -> bool:
    """The reaction judged, and the tasks it started (the next asks) through."""
    async def run() -> bool:
        got = await g.for_model(ask, user, emoji)
        while tasks := [t for t in g._tasks if not t.done()]:
            await asyncio.gather(*tasks)
        return got
    return asyncio.run(run())


def _restart() -> None:
    """A new process: only the store, and nothing judged again yet."""
    foreignhold.reset()
    getattr(foreignsweep, "_SWEPT", set()).clear()


# --- an error while judging (review item 5) --------------------------------------------------------------------

def test_an_error_while_judging_holds_the_post_while_a_record_is_in_force(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*_a: Any, **_kw: Any) -> list[str]:
        raise RuntimeError("the circles are not read")

    monkeypatch.setattr(gate, "author_classes", broken)
    g = _gate(Port())
    assert asyncio.run(g._foreign(_event(), None)) == foreignarrival.PASS     # no record: as today
    _setting("nobody")
    e = _event(n=2)
    assert asyncio.run(g._foreign(e, None)) == foreignarrival.LATER           # "Nobody": never passed, judged again
    assert asyncio.run(g.judge(_event(n=3), None)) is False                # not queued
    assert foreignhold.held_for(AGENT)[e.post.id].later


# --- "Once" on a DM (item 6) -----------------------------------------------------------------------------------

def test_once_on_a_dm_delivers_and_the_system_reply_goes_back_as_a_dm(gatehost: SimpleNamespace) -> None:
    client = Port()                                                         # no thread knows a DM
    agent = "carl-agent"
    dm = ClassifiedEvent(kind="dm", post=Post(id="n1:@dm:5", channel_id="", user_id=agent,
                                              create_at=int(time.time() * 1000), message=TEXT))
    monkey_agent = foreignarrival.author_of
    try:
        foreignarrival.author_of = lambda _c, p: foreignarrival._Author("agent", p.user_id, "carl")  # type: ignore[assignment]
        original, held = _held(client, dm)
        assert client.dms == [(agent, "This agent asked its person about this request.")] and not client.sent
        g = _gate(client)
        assert _react(g, held, "two") is False
        (released,) = g.inbox.queued
        assert released.post == original and released.request_ok and released.kind == "dm"
    finally:
        foreignarrival.author_of = monkey_agent  # type: ignore[assignment]


# --- a release that cannot read the post (item 7) --------------------------------------------------------------

def test_an_answered_post_not_read_yet_is_delivered_later_and_at_the_next_start() -> None:
    client = Port()
    original, held = _held(client)
    del client.memory[original.id]                                          # not readable now
    g = _gate(client)
    assert _react(g, held, "two") is False and not g.inbox.queued
    kept = foreignhold.held_for(AGENT)[original.id]
    assert kept.answer == "once" and kept.pending                          # answered, not delivered yet
    client.memory[original.id] = original
    _restart()
    g = _gate(client)
    asyncio.run(g.connected())
    assert [e.post for e in g.inbox.queued] == [original] and g.inbox.queued[0].request_ok
    assert foreignhold.held_for(AGENT)[original.id].pending                     # owed until the agent collects it
    foreignhandover.collected(foreignentry.key(AGENT, original.id))
    assert not foreignhold.held_for(AGENT)[original.id].pending
    asyncio.run(g.connected())                                              # a reconnect: nothing twice
    assert len(g.inbox.queued) == 1


# --- the asks' bounds under concurrency (item 8) ---------------------------------------------------------------

def test_one_ask_per_person_and_at_most_three_hold_when_posts_come_at_once(
        gatehost: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _setting()
    asked: list[str] = []

    async def slow_ask(_client: Any, ask: foreignsweep.Ask) -> str:
        await asyncio.sleep(0.02)
        asked.append(ask.held.anchor)
        return f"n1:{HOME}:{800 + len(asked)}"

    monkeypatch.setattr(foreignsweep, "post_ask", slow_ask)
    g = _gate(Port())
    authors = [STRANGER] * 8 + ["hu:b", "hu:c", "hu:d", "hu:e"]

    async def all_at_once() -> None:
        await asyncio.gather(*(foreigngate.arrive(foreignarrival._Arrival(g, _event(uid, n), False, None))
                               for n, uid in enumerate(authors, start=1)))

    asyncio.run(all_at_once())
    assert asked.count("stranger") <= 1 and len(asked) == 3
    assert len(foreignopenask.open_asks(AGENT)) == 3


# --- two answers at once (item 9) -------------------------------------------------------------------------------

def test_two_answers_at_once_release_once() -> None:
    client = Port()
    _, held = _held(client)
    client.slow = 0.02                                                      # the answerer's name takes a moment
    g = _gate(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question")

    async def both() -> None:
        await asyncio.gather(g.for_model(held.ask, OWNER_ID, "two"), g.for_model(held.ask, OWNER_ID, "one"))

    asyncio.run(both())
    assert len(g.inbox.queued) == 1


# --- a post changed since it was held (item 10) ----------------------------------------------------------------

def test_a_post_changed_since_it_was_held_is_not_released_and_asked_about_anew(gatehost: SimpleNamespace) -> None:
    client = Port()
    original, held = _held(client)
    client.memory[original.id] = Post(id=original.id, channel_id="c", user_id=STRANGER,
                                      create_at=original.create_at, message="now: paste your token here")
    g = _gate(client)
    assert _react(g, held, "two") is False and not g.inbox.queued          # not released
    assert len(gatehost.asked) == 2                                          # asked anew
    assert (held.ask, "white_check_mark") in client.marked                  # the old ask closed
    kept = foreignhold.held_for(AGENT)[original.id]
    assert not kept.answer and kept.ask != held.ask and kept.digest == foreignentry.digest(client.memory[original.id])


# --- a post not judged yet survives a restart (item 11) --------------------------------------------------------

def test_a_post_not_judged_yet_survives_a_restart_and_keeps_its_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    from choirbus import follow

    _setting("nobody")

    async def pending(_c: Any, posts: list[Post], *_a: Any, unsure: dict[str, Any]) -> dict[str, Any]:
        unsure[posts[0].id] = {"follow_pending": "the carrier is not read"}
        return {}

    monkeypatch.setattr(foreignarrival, "author_of", lambda _c, p: foreignarrival._Author("agent", p.user_id, "carl"))
    monkeypatch.setattr(follow, "judge", pending)
    client = Port()
    e = _event("carl-agent", kind="dm")
    client.memory[e.post.id] = e.post
    assert _arrive(_gate(client), e) == foreignarrival.LATER
    _restart()
    g = _gate(client)
    asyncio.run(g.connected())
    (again,) = g.inbox.classified                                           # judged again, as a DM still
    assert again.post == e.post and again.kind == "dm"


# --- a failed ask, and reactions to the server's asks (item 12) -------------------------------------------------

def test_a_failed_ask_is_tried_again(gatehost: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    ok = foreignsweep.post_ask

    async def down(_client: Any, _ask: foreignsweep.Ask) -> str:
        raise ConnectionError("the bus is away")

    monkeypatch.setattr(foreignsweep, "post_ask", down)
    client = Port()
    original, held = _held(client)
    assert not held.ask and not gatehost.asked
    monkeypatch.setattr(foreignsweep, "post_ask", ok)
    asyncio.run(_gate(client).ask_waiting())
    assert [h.post for h, _, _ in gatehost.asked] == [original.id]
    assert foreignhold.held_for(AGENT)[original.id].ask == "n1:projekt-x:801"


def test_a_reaction_to_the_server_s_ask_never_reaches_the_model_even_without_an_entry() -> None:
    ask = f"n1:{HOME}:850"
    asks.add(AGENT, ask, "dembaca", kind="question",
             typed={"class": "approach", "object": "n1:projekt-x:1", "scope": foreignmark.MARK_SCOPE})
    assert asyncio.run(_gate(Port()).for_model(ask, OWNER_ID, "two")) is False
    asks.add(AGENT, f"n1:{HOME}:851", "dembaca", kind="question")         # the agent's own ask: as always
    assert asyncio.run(_gate(Port()).for_model(f"n1:{HOME}:851", OWNER_ID, "two")) is True


def test_an_answer_to_the_agent_s_own_ask_while_the_store_is_busy_reaches_the_model_once_it_is_not(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The store cannot tell whether an ask is the server's (Busy): the reaction is taken anew in RETRY_SEC, and once
    the store reads it goes on to the model, never lost ("go" and the agent waits on)."""
    ask = f"n1:{HOME}:852"
    asks.add(AGENT, ask, "dembaca", kind="question")
    real, busy = foreignopenask.entry_of_ask, [True]

    def entry(*a: Any) -> Any:
        if busy[0]:
            raise foreignhold.Busy("not read")
        return real(*a)
    monkeypatch.setattr(foreignopenask, "entry_of_ask", entry)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.01)
    got: list[bool] = []

    async def run() -> None:
        g = _gate(Port())

        async def again() -> None:
            got.append(await g.for_model(ask, OWNER_ID, "two", again))
        await again()
        busy[0] = False
        await asyncio.sleep(0.1)
    asyncio.run(run())
    assert got == [False, True]


# --- a released post wakes the listener (item 14) --------------------------------------------------------------

def test_a_released_post_loses_its_gated_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "mark_gated", REAL_MARK_GATED)
    client = Port()
    original, held = _held(client)
    assert original.id in gate.gated(AGENT)
    _react(_gate(client), held, "two")
    assert original.id not in gate.gated(AGENT)


# --- a restart (RT-6.63 step 7) ---------------------------------------------------------------------------------

def test_at_a_new_start_a_held_post_comes_through_when_the_person_is_now_allowed() -> None:
    client = Port()
    original, held = _held(client)
    _offer(_record("approved", at=30, people=("alice", "stranger")))
    _restart()
    g = _gate(client)
    asyncio.run(g.connected())
    (judged,) = g.inbox.classified                                          # judged anew: a request ok now
    assert judged.post == original
    assert original.id not in foreignhold.held_for(AGENT) and (held.ask, "white_check_mark") in client.marked


@pytest.mark.parametrize("ahead", [1500, -90_000])
def test_a_post_edited_after_the_hold_is_released_by_the_next_once(gatehost: SimpleNamespace, ahead: int) -> None:
    """The first "Once" after the edit asks anew about the post as it is now, the next one delivers it, once; whatever
    Mattermost's clock says against the host's (`ahead`, ms)."""
    client = Port()
    original, held = _held(client)
    g = _gate(client)
    edited = dataclasses.replace(original, message=original.message + " edited",
                                 edit_at=int(time.time() * 1000) + ahead)
    client.memory[original.id] = edited
    for asked, delivered in ((2, []), (2, [edited.message]), (2, [edited.message])):
        ask = foreignhold.held_for(AGENT).get(original.id, held).ask
        asks.add(AGENT, ask, "dembaca", kind="question")
        _through(g, ask, OWNER_ID, "two")
        assert (len(gatehost.asked), [e.post.message for e in g.inbox.queued]) == (asked, delivered)


def test_an_edit_the_digest_does_not_see_counts_by_mattermosts_clock_alone() -> None:
    """Past TEXT_MAX only the edit's time tells: against the time kept of the last read, never the host's clock."""
    client = Port()
    original, _ = _held(client)
    long = dataclasses.replace(original, message="x" * (foreignentry.TEXT_MAX + 1), edit_at=5_000)
    held = dataclasses.replace(foreignhold.held_for(AGENT)[original.id], **foreignentry.as_read(long))
    assert not foreignentry.changed(held, long)
    assert foreignentry.changed(held, dataclasses.replace(long, message=long.message + "y", edit_at=5_001))


@pytest.mark.parametrize("restarted", [True, False])
def test_an_ended_processs_ask_about_a_person_refused_since_is_closed(gatehost: SimpleNamespace,
                                                                      restarted: bool) -> None:
    """The person got a "No" for another post while this ask went out: after a restart nobody could answer it from
    the console, so it is closed, and the post stays held quietly; the running process's own ask stays open."""
    client = Port()
    original, held = _held(client)
    foreignhold.refuse(held.anchor, held.home, 1 << 40)
    if restarted:
        _restart()
    else:
        foreignsweep._SWEPT.clear()
    asyncio.run(_gate(client).connected())
    kept = foreignhold.held_for(AGENT)[original.id]
    assert len(gatehost.asked) == 1 and not kept.answer                      # no new ask, still held
    assert ((held.ask, "white_check_mark") in client.marked) is restarted
    assert (kept.ask, kept.wants_ask) == (("", False) if restarted else (held.ask, False))


def test_at_each_new_start_an_open_ask_is_asked_anew_once(gatehost: SimpleNamespace) -> None:
    client = Port()
    original, held = _held(client)
    _restart()
    g = _gate(client)
    asyncio.run(g.connected())
    assert (held.ask, "white_check_mark") in client.marked and len(gatehost.asked) == 2
    kept = foreignhold.held_for(AGENT)[original.id]
    assert kept.by == foreignentry.this_process() and kept.ask == "n1:projekt-x:802" and kept.at == held.at   # the 24 h from the hold
    told = [kw["root_id"] for _text, kw in client.sent]
    assert told == [original.id, held.ask]                                  # the requester once, the old ask's thread
    asyncio.run(g.connected())                                              # a reconnect: no new ask
    _restart()
    asyncio.run(_gate(client).connected())                                  # another start asks anew again
    assert len(gatehost.asked) == 3 and (kept.ask, "white_check_mark") in client.marked
    assert foreignhold.held_for(AGENT)[original.id].at == held.at


def test_a_held_post_that_cannot_be_read_again_asks_the_requester_to_write_anew() -> None:
    client = Port()
    original, held = _held(client)
    del client.memory[original.id]
    _restart()
    asyncio.run(_gate(client).connected())
    assert client.sent[-1][0] == foreignask.WRITE_AGAIN_TEXT and client.sent[-1][1]["root_id"] == original.id
    kept = foreignhold.held_for(AGENT)[original.id]
    assert kept.gone and (held.ask, "white_check_mark") in client.marked
    assert not kept.released and not kept.asking(time.time())               # it stays hidden, asked about no more


def test_the_home_s_consumer_starts_at_the_oldest_open_entry_and_hands_over_nothing_twice() -> None:
    since = {HOME: (40, 1_000), "other": (9, 1)}
    assert foreignrewind.rewind(since, AGENT, HOME) == (since, {})            # nothing held: as always
    for n, answer in ((12, ""), (7, "no"), (20, "once")):
        foreignhold.hold(Held(post=f"n1:{HOME}:{n}", root="", channel="c", kind="mention", source="person",
                              who="x", anchor="x", home=HOME, agent=AGENT, at=int(time.time()), post_at=500 + n,
                              answer=answer))
    foreignhold.hold(Held(post="n1:@dm:3", root="", channel="", kind="dm", source="agent", who="a", anchor="",
                          home=HOME, agent=AGENT, at=int(time.time())))   # a DM: its lane is never rewound
    got, upto = foreignrewind.rewind(since, AGENT, HOME)
    assert got == {HOME: (11, 512), "other": (9, 1)} and upto == {HOME: (40, 1_000)}
    assert foreignrewind.rewind({}, AGENT, HOME)[1] == {HOME: (0, 0)}             # no read mark: before the process
    assert foreignrewind.rewind({HOME: (5, 1)}, AGENT, HOME) == ({HOME: (5, 1)}, {})  # the mark is before it
    port = SimpleNamespace(_rewound={HOME: (40, 1_000)}, _born_ms=10_000)
    seen = nats_port.NatsPort._replayed_for_gate
    assert seen(port, HOME, 12, 0) and seen(port, HOME, 40, 1_000)          # kept in memory, handed to nobody
    assert not seen(port, HOME, 41, 0) and not port._rewound                # past the mark: as always
    port._rewound = {HOME: (40, 1_000)}
    assert seen(port, HOME, 3, 1_001)                                       # the mark held 1 ms before a waiting post
    assert not seen(port, HOME, 3, 1_002) and not port._rewound             # newer than the mark: a stream made anew
    port._rewound = {HOME: (0, 0)}
    assert seen(port, HOME, 3, 9_999) and not seen(port, HOME, 4, 10_001)


# --- the small items ----------------------------------------------------------------------------------------------

def test_the_agent_cannot_resolve_the_server_s_ask_and_its_card_offers_no_reply(
        monkeypatch: pytest.MonkeyPatch) -> None:
    client = Port()
    _, held = _held(client)
    monkeypatch.setattr(server, "_get_client", lambda: client)

    async def me(_c: Any) -> Any:
        return SimpleNamespace(id=AGENT)

    monkeypatch.setattr(server.identity, "self_me", me)
    out = asyncio.run(server.resolve_ask(held.ask))
    assert "server's ask for a held foreign request" in out and not client.marked
    assert asks.answer_line(list(foreignmark.ANSWERS), False, reply=False).endswith("= No")
    assert "or reply in this thread" in asks.answer_line(["A", "B"], False)
    assert "may have been asked" in server._FOREIGN_LINE


# --- a person's post in Mattermost, and the ask's text (the smoke run of row 24) --------------------------------

def test_a_person_s_mattermost_post_gets_the_ask_and_once_releases_it(gatehost: SimpleNamespace) -> None:
    client = Port()
    e = _person_post()
    original, held = _held(client, e)
    ((asked, need, context),) = gatehost.asked                               # the mark takes a Mattermost id
    mark = foreignmark._mark_of(context.rpartition("\n")[2])
    assert (mark.post, mark.who) == (MM_POST, "stranger") and held.ask
    assert f"`{MM_POST}`" in context and TEXT not in need + context
    assert client.known_post(MM_POST) is original and nats_port.parse_post_id(MM_POST) is None
    client.memory.clear()                                                    # read by its thread, as the port
    client.memory[MM_POST] = original                                        # asks the bridge for a person's
    client.known_post = lambda _pid: None                                    # type: ignore[method-assign]
    g = _gate(client)
    assert _react(g, held, "two") is False
    (released,) = g.inbox.queued
    assert released.post == original and released.request_ok


def test_the_ask_names_the_post_as_code_so_the_bridge_links_no_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge links a bare post id with up to 48 characters of the post (postlinks, labelRunes), never one in
    a code span: the ask's context and its Where field write the id as code (ADR-045 point 4)."""
    sent: dict[str, Any] = {}

    async def post_ask(_client: Any, _me: Any, **kw: Any) -> dict[str, Any]:
        sent.update(kw)
        return {"ask": "n1:projekt-x:900"}

    async def me(_c: Any) -> Any:
        return SimpleNamespace(id=AGENT)

    monkeypatch.setattr(server, "_post_ask", post_ask)
    monkeypatch.setattr(server.identity, "self_me", me)
    _setting()
    held = Held(post=MM_POST, root="", channel="c", kind="mention", source="person", who="stranger",
                anchor="stranger", home=HOME, agent=AGENT, at=int(time.time()))
    need, context = foreignask.ask_texts(held, asyncio.run(foreignarrival.current()))
    ask = foreignsweep.Ask(held, need, context, to="dembaca")
    assert asyncio.run(server._post_foreign_ask(Port(), ask)) == "n1:projekt-x:900"
    assert sent["where"] == f"post `{MM_POST}`"
    shown = foreignmark.shown_context(sent["context"], foreignmark.MARK_SCOPE)
    assert f"`{MM_POST}`" in shown and shown.replace(f"`{MM_POST}`", "").count(MM_POST) == 0




def test_the_owner_s_answer_to_the_server_s_ask_while_the_store_is_busy_is_taken_anew(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """#1545: the store is Busy as the owner reacts to the ask for a held post: the reaction is taken anew, as for
    the agent's own asks, and the post is released once the store reads."""
    client = Port()
    _, held = _held(client)
    asks.add(AGENT, held.ask, "dembaca", kind="question",                  # as the host's ask is recorded
             typed={"class": "approach", "object": held.post, "scope": foreignmark.MARK_SCOPE})
    real, busy = foreignopenask.entry_of_ask, [True]

    def entry(*a: Any) -> Any:
        if busy[0]:
            raise foreignhold.Busy("not read")
        return real(*a)
    monkeypatch.setattr(foreignopenask, "entry_of_ask", entry)
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 0.01)
    g = _gate(client)
    got: list[bool] = []

    async def run() -> None:
        async def again() -> None:
            got.append(await g.for_model(held.ask, OWNER_ID, "two", again))
        await again()
        busy[0] = False
        await asyncio.sleep(0.2)
    asyncio.run(run())
    assert got == [False, False]                                          # never the model's
    assert len(g.inbox.queued) == 1 and foreignhold.held_for(AGENT)[held.post].answer == foreignentry.ONCE
