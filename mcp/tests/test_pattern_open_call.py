"""The open call and the counted `ACK` in an `ad-hoc` home (RT-6.62 steps 7 and 8, ADR-026 point 5, #807).

On the crown's fake bus of test_crown_nats.py (World) with the pattern records of test_pattern_crown.py: a person's
plain post, or a `TASK` naming nobody, wakes exactly one agent, marked `open_call`, the same one on every server
(presence start, then NATS name); the pass-on after 30 s without 👀 or counted `ACK`; the one answer when nobody is
left; an older host's crown ignored; a record that arrives after the start; an untrusted author answered once; the
counted `ACK` and `taken_by`, an older agent's judged by its attestation; decision b of #807 (an agent's question
for the coordinator answered "no coordinator", a person's `@crown-<home>` an ordinary call); `coordinator` unchanged.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World, claimant
from test_pattern_crown import T0, ad_hoc, alices_host, coordinator, w  # noqa: F401 — the fixtures
from test_pattern import OWN_ATT, rec
from unsigned_world import ALICE, BOB, signed

from choirbus import a2a, channel, departed, hookapi, lease, life, natsbus, opencall, pattern, receipt, server, tasks
from choirbus.model import BusNotFound, Mark, Post, Reaction, Thread

OWNER_POST = "hu:" + ALICE  # the home owner, a trusted human (dembaca-like)
NAME_F = "f" * 25           # an agent of another owner (bob), trusting only bob
NAME_O = "o" * 25           # an older host's agent of the owner (0.133.0), with its attestation


class Chat:
    """What the open call reads and writes of the chat: one thread, its reactions, the posts it sends."""

    work_channel_name = HOME

    def __init__(self, posts: tuple[Post, ...] = (), reactions: tuple[Reaction, ...] = ()) -> None:
        self.posts, self.reacts = posts, reactions
        self.sent: list[tuple[str, str]] = []

    async def reactions(self, post_id: str) -> list[Reaction]:
        return list(self.reacts)

    async def thread(self, post_id: str) -> Thread:
        return Thread(root_id=post_id, posts=self.posts)

    async def post(self, message: str, *, channel_id: str | None = None, root_id: str = "",
                   props: Any = None) -> Post:
        self.sent.append((message, root_id))
        return Post(id=f"n1:{HOME}:{900 + len(self.sent)}")

    async def usernames(self, ids: Any) -> dict[str, str]:
        return {i: ("dembaca" if i == OWNER_POST else i) for i in ids}

    async def trusted_humans(self) -> dict[str, str]:
        return {OWNER_POST: "dembaca"}


def _agents(world: World, since: dict[str, int | None], owners: dict[str, str] | None = None,
            idle: tuple[str, ...] = ()) -> None:
    """Home agents present with their presence start (`since`); all of ALICE unless `owners` says otherwise."""
    fake: Any = world.fake
    for name, at in since.items():
        fake.members.add((HOME, name))
        fake.presence[name] = "online"
        fake.owners[name] = (owners or {}).get(name, ALICE)
        fake.cards[name] = natsbus.PresenceCard(since=at, state="idle" if name in idle else "listening")


def _as(world: World, name: str) -> None:
    """Read the bus as the server of agent `name` (every server reads the same records)."""
    world.fake.name = name


def call(at_ms: int = 1_000_000, by: str = OWNER_POST, message: str = "please fix the build", **kw: Any) -> Post:
    return Post(id=f"n1:{HOME}:10", **{"channel_id": "work", **kw}, user_id=by, create_at=at_ms, message=message)


def at(post: Post, sec: float) -> float:
    """The monotonic time `sec` seconds after the post arrived here (noted at 0 on its first use)."""
    opencall.note(post, 0.0)
    return sec


def judged_as(world: World, name: str, post: Post) -> str:
    """How the post wakes agent `name`, judged on its own server: the call noted there on arrival."""
    _as(world, name)
    opencall.reset()
    opencall.note(post, 0.0)
    return lease.plain_wake(name, post.user_id, post)


@pytest.fixture
def three(w: World) -> World:  # noqa: F811 — the fixture of test_pattern_crown
    """agent-a (oldest), this agent, agent-b present in an `ad-hoc` home of the owner."""
    _agents(w, {NAME_A: 100, NAME_ME: 200, NAME_B: 300})
    ad_hoc()
    return w


def test_one_agent_is_woken_marked_open_call_the_same_on_every_server(three: World) -> None:
    """RT-6.62 step 7, #807: the owner's plain post wakes exactly the agent present longest; every server
    computes the same one, and its item is marked `open_call`, not `for_crown`."""
    post = call()
    woken = {name: judged_as(three, name, post) for name in (NAME_A, NAME_ME, NAME_B)}
    assert woken == {NAME_A: lease.WAKE_OPEN, NAME_ME: "", NAME_B: ""}
    item: dict[str, Any] = {}
    server._mark_crown(item, channel.CROWN, lease.WAKE_OPEN)
    assert item == {"open_call": True}


def test_the_order_breaks_a_tie_by_name_and_skips_the_sleeping(w: World) -> None:  # noqa: F811
    """RT-6.62 step 7: the same start orders by NATS name; a 💤 agent is passed over."""
    _agents(w, {NAME_B: 100, NAME_ME: 100, NAME_A: 100}, idle=(NAME_A,))
    ad_hoc()
    assert opencall.eligible(OWNER_POST) == [NAME_B, NAME_ME]


async def test_a_busy_agent_passes_the_call_on_after_30_seconds(three: World) -> None:
    """RT-6.62 step 7: agent-a shows no 👀 and no counted ACK within 30 s: this agent, next in the order, is
    woken then (its receipt owed once it goes to the model), not before."""
    post = call()
    chat = Chat(posts=(post,))
    assert judged_as(three, NAME_ME, post) == ""
    assert await opencall.step(chat, post, at(post, 10)) == opencall.WAITING
    assert lease.plain_wake(NAME_ME, post.user_id, post) == ""
    assert await opencall.step(chat, post, at(post, 31)) == opencall.PASSED
    assert lease.plain_wake(NAME_ME, post.user_id, post) == lease.WAKE_OPEN
    assert post.id not in receipt._owed
    opencall.hand_over(chat, post.id)  # type: ignore[arg-type]
    assert post.id in receipt._owed


@pytest.mark.parametrize("taken", ["eyes", "counted-ack"])
async def test_a_call_the_first_agent_has_is_not_passed_on(three: World, taken: str) -> None:
    """RT-6.62 step 7: agent-a's 👀, or its counted ACK, keeps the call with it."""
    post = call()
    ack = Post(id=f"n1:{HOME}:11", root_id=post.id, user_id=NAME_A, kind="ACK", message="ACK")
    chat = (Chat(posts=(post,), reactions=(Reaction(NAME_A, post.id, a2a.receipt_reaction(Mark.SEEN)),))
            if taken == "eyes" else Chat(posts=(post, ack)))
    assert await opencall.step(chat, post, at(post, 31)) == opencall.TAKEN
    assert lease.plain_wake(NAME_ME, post.user_id, post) == ""


async def test_all_busy_the_watch_answers_once_that_no_agent_took_it(three: World) -> None:
    """RT-6.62 step 7: after the last agent's 30 s the watch (the owner's first agent, agent-a) answers the thread
    once, naming the author; never before."""
    post = call()
    chat = Chat(posts=(post,))
    _as(three, NAME_A)
    assert await opencall.step(chat, post, at(post, 61)) == opencall.WAITING and chat.sent == []
    assert await opencall.step(chat, post, at(post, 91)) == opencall.NONE_LEFT
    await opencall.step(chat, post, at(post, 95))
    assert chat.sent == [(chat.sent[0][0], post.id)] and "dembaca" in chat.sent[0][0]
    assert chat.sent[0][0] == ("No agent has taken this post by dembaca yet; all are busy and see it when they are "
                               "free (RT-6.62).")


async def test_the_first_leaving_after_10_seconds_passes_the_call_at_once(three: World) -> None:
    """RT-6.62 step 7: agent-a, the first, leaves 10 s after the post without 👀: this agent, now first, is woken
    at its next look (its held posts re-judged), not left to the watch; agent-b's turn stays 30 s away."""
    post = call()
    chat = Chat(posts=(post,))
    rejudged: list[int] = []

    async def due() -> None:
        rejudged.append(1)

    opencall.on_due(due)
    try:
        assert judged_as(three, NAME_ME, post) == ""
        assert await opencall.step(chat, post, 0.0) == opencall.WAITING
        three.fake.presence[NAME_A] = "offline"
        assert await opencall.step(chat, post, 10.0) == opencall.PASSED
        assert opencall.wakes(post) and rejudged == [1] and chat.sent == []
        assert judged_as(three, NAME_B, post) == ""
        assert await opencall.step(chat, post, 10.0) == opencall.WAITING and not opencall.wakes(post)
    finally:
        opencall._on_due.remove(due)


async def test_a_look_without_the_bus_waits_for_the_next(three: World) -> None:
    """RT-6.62 step 7: a look while the bus is not synced (no order) neither ends the pass-on nor answers; the
    next one, with the bus back, passes the call on."""
    post = call()
    chat = Chat(posts=(post,))
    assert judged_as(three, NAME_ME, post) == ""
    three.fake.synced = False
    assert await opencall.step(chat, post, 31.0) == opencall.WAITING
    three.fake.synced = True
    assert await opencall.step(chat, post, 32.0) == opencall.PASSED


async def test_a_post_5_minutes_old_on_arrival_wakes_only_the_first(three: World) -> None:
    """RT-6.62 step 7: the pass-on counts from the post's arrival here, not from its `create_at`: a post 5 minutes
    old (an outage, a skewed clock) wakes the first agent only, the next 30 s after the arrival."""
    post = call(at_ms=int((time.time() - 300) * 1000))
    chat = Chat(posts=(post,))
    assert judged_as(three, NAME_A, post) == lease.WAKE_OPEN
    for name in (NAME_ME, NAME_B):
        assert judged_as(three, name, post) == ""
        assert await opencall.step(chat, post, 1.0) == opencall.WAITING and not opencall.wakes(post)
    _as(three, NAME_ME)
    assert await opencall.step(chat, post, 31.0) == opencall.PASSED


def test_a_post_that_never_arrived_here_as_a_call_wakes_nobody(three: World) -> None:
    """RT-6.62 step 7: an old post listed later (the hook API's list, a digest's re-judging once the first goes
    💤) is no call followed here: it wakes nobody, also the agent that is first now."""
    post = call()
    _as(three, NAME_A)
    three.fake.cards[NAME_A] = natsbus.PresenceCard(since=100, state="idle")
    _as(three, NAME_ME)
    assert opencall.eligible(OWNER_POST)[0] == NAME_ME
    assert lease.plain_wake(NAME_ME, post.user_id, post) == ""


async def test_a_raising_first_look_does_not_end_the_pass_on(three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: the first look's read times out; the looks go on and pass the call on in time."""
    monkeypatch.setattr(opencall, "WAIT_SEC", 0.3)
    post = call()
    chat = Chat(posts=(post,))
    reads: list[int] = []
    real = chat.reactions

    async def flaky(post_id: str) -> list[Reaction]:
        reads.append(1)
        if len(reads) == 1:
            raise TimeoutError("reactions timed out")
        return await real(post_id)

    chat.reactions = flaky  # type: ignore[method-assign]
    _as(three, NAME_ME)
    await opencall.judge(chat, post, {"work"})
    assert not opencall.wakes(post)
    await asyncio.sleep(0.6)
    assert opencall.wakes(post) and len(reads) > 1


async def test_the_looks_go_on_after_the_pass_to_the_watchs_answer(w: World,  # noqa: F811
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: the first agent is of another owner (bob, trusting the owner too); this agent, the owner's
    and the watch, gets its turn after 30 s and its server goes on looking: after its own 30 s it answers that no
    agent took it."""
    _agents(w, {NAME_F: 50, NAME_ME: 200}, owners={NAME_F: BOB})
    ad_hoc()
    _trusts_alice(w, NAME_F)
    monkeypatch.setattr(opencall, "WAIT_SEC", 0.3)
    post = call()
    chat = Chat(posts=(post,))
    _as(w, NAME_ME)
    assert opencall.eligible(OWNER_POST) == [NAME_F, NAME_ME] and opencall.watch() == NAME_ME
    await opencall.judge(chat, post, {"work"})
    await asyncio.sleep(0.9)
    assert opencall.wakes(post) and len(chat.sent) == 1 and chat.sent[0][0].startswith("No agent has taken")


def _trusts_alice(world: World, name: str) -> None:
    """Agent `name` of bob whose login record trusts alice too."""
    fake: Any = world.fake
    kept = fake.attestation_of

    def att(agent: str) -> natsbus.Attestation | None:
        if agent == name:
            return natsbus.Attestation(BOB, BOB, ((BOB, BOB), (ALICE, ALICE)), False, fake.server_now + 3600,
                                       home_owner=ALICE)
        return kept(agent)

    fake.attestation_of = att


@pytest.mark.parametrize("sign", ["eyes", "answer"])
async def test_only_a_counted_agent_s_eyes_or_post_take_the_call(three: World, sign: str) -> None:
    """RT-6.62 steps 7 and 8: the 👀 or a post of an agent whose circle does not trust the author takes nothing;
    an answer without `ACK` by a counted agent takes it."""
    _agents(three, {NAME_F: 50}, owners={NAME_F: BOB})
    post = call()
    foreign = (Chat(posts=(post,), reactions=(Reaction(NAME_F, post.id, a2a.receipt_reaction(Mark.SEEN)),))
               if sign == "eyes" else
               Chat(posts=(post, Post(id=f"n1:{HOME}:11", root_id=post.id, user_id=NAME_F, message="on it"))))
    assert not await opencall.taken(foreign, post)
    answer = Post(id=f"n1:{HOME}:12", root_id=post.id, user_id=NAME_A, kind="ANSWER", message="it is open")
    assert await opencall.taken(Chat(posts=(post, answer)), post)
    system = Post(id=f"n1:{HOME}:13", root_id=post.id, user_id=NAME_A, message="No agent took",
                  props={a2a.system_key(): True})
    assert not await opencall.taken(Chat(posts=(post, system)), post)


async def test_three_busy_agents_in_the_end_only_one_answers(three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7, #807: all three are in a turn; the call passes to this agent after 30 s and to agent-b after
    60 s, each held to its turn's end, not queued behind it. agent-a, the first, then answers: at the end of their
    turns neither this agent nor agent-b is handed the call."""
    post = call()
    ack = Post(id=f"n1:{HOME}:11", root_id=post.id, user_id=NAME_A, kind="ACK", message="ACK", create_at=2)
    event = SimpleNamespace(post=post)
    life.turn(True)
    for name, sec in ((NAME_ME, 31.0), (NAME_B, 61.0)):
        assert judged_as(three, name, post) == ""
        assert await opencall.step(Chat(posts=(post,)), post, sec) == opencall.PASSED
        assert opencall.wakes(post) and opencall.held(post.id)
        assert await server._open_wake(event, lease.WAKE_OPEN) == ""  # held while the turn runs
        monkeypatch.setattr(server, "_get_client", lambda: Chat(posts=(post, ack)))
        life.turn(False)
        assert opencall.passed_here()
        assert await server._open_wake(event, lease.WAKE_OPEN) == ""  # agent-a took it meanwhile
        assert not opencall.wakes(post)
        life.turn(True)
    life.turn(False)


async def test_the_hook_listener_does_not_wake_for_a_call_taken_meanwhile(three: World) -> None:
    """RT-6.62 step 7 on the turn hooks' wake (`/v1/wake`): a listed open call this agent's turn came for, that
    agent-a answered meanwhile, is dealt with: it waits for the digest."""
    post = call()
    answer = Post(id=f"n1:{HOME}:11", root_id=post.id, user_id=NAME_A, message="done", create_at=2)
    assert judged_as(three, NAME_ME, post) == ""
    assert await opencall.step(Chat(posts=(post,)), post, 31.0) == opencall.PASSED
    listed = [{"id": post.id, "user_id": OWNER_POST, "open_call": True}]
    assert await hookapi._dealt_with(Chat(posts=(post,)), listed, NAME_ME, False) == set()
    assert await hookapi._dealt_with(Chat(posts=(post, answer)), listed, NAME_ME, False) == {post.id}


async def test_a_turn_passed_on_is_handed_over_at_the_turns_end(three: World,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: the call passed on during this agent's turn; at the turn's end the held posts are judged
    again (the hand-over), and with nobody else's post or 👀 it is handed over; agent-b's 👀, behind this agent,
    keeps it now: a 👀 of a call passed on comes only at its hand-over, so agent-b has it."""
    post = call()
    chat = Chat(posts=(post,))
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    rejudged: list[int] = []

    async def crown_returned() -> None:
        rejudged.append(1)

    monkeypatch.setattr(server, "_crown_returned", crown_returned)
    assert judged_as(three, NAME_ME, post) == ""
    life.turn(True)
    assert await opencall.step(Chat(posts=(post,)), post, 31.0) == opencall.PASSED
    life.turn(False)  # the turn's end: life.on_take_up calls server._open_turn_end
    await asyncio.sleep(0)
    assert rejudged == [1]
    assert await server._open_wake(SimpleNamespace(post=post), lease.WAKE_OPEN) == lease.WAKE_OPEN
    chat.reacts = (Reaction(NAME_B, post.id, a2a.receipt_reaction(Mark.SEEN)),)
    assert await server._open_wake(SimpleNamespace(post=post), lease.WAKE_OPEN) == ""


def test_the_watch_is_the_first_owner_agent_whose_presence_says_ad_hoc(three: World,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7, question 3 of #807: agent-a, the owner's first, is an older host (no `pattern` in its
    presence); this agent's says `ad-hoc`: its server answers a call nobody took. While no presence says it yet,
    the first of the owner's agents as before."""
    assert opencall.watch() == NAME_A
    says = {200}  # the presence start of this agent's card (fake presences: opencall.speaks_adhoc reads them)
    monkeypatch.setattr(opencall, "speaks_adhoc", lambda card, att, home: card.since in says)
    assert opencall.watch() == NAME_ME
    says.add(100)
    assert opencall.watch() == NAME_A


def test_speaks_adhoc_reads_the_presence_s_pattern() -> None:
    """RT-6.62 step 10's presence field `pattern`, only `"ad-hoc"` or absent, read through natsbus.home_pattern:
    it counts only with a login record of the home's owner in this home; an older card without it says no."""
    own = natsbus.Attestation("alice", "alice", (), False, T0 + 900, home=HOME, home_owner="alice")
    card = natsbus.PresenceCard(pattern="ad-hoc")
    assert opencall.speaks_adhoc(card, own, HOME)
    assert not opencall.speaks_adhoc(natsbus.PresenceCard(since=1), own, HOME)
    assert not opencall.speaks_adhoc(card, None, HOME)
    assert not opencall.speaks_adhoc(card, own, "another-home")


NAME_GONE = "g" * 25  # an agent that has left the bus: no presence, not in the roster


def _reply(root: Post, by: str = OWNER_POST, message: str = "any news?") -> Post:
    return Post(id=f"n1:{HOME}:30", root_id=root.id, channel_id="work", user_id=by, create_at=1_000_500,
                message=message)


@pytest.mark.parametrize("starter", ["author-gone", "person-alone"])
async def test_a_persons_reply_nobody_awake_owns_is_an_open_call(three: World, starter: str) -> None:
    """RT-6.62 step 7, #807: the owner's reply in a thread whose agent author is gone, or in a thread the owner
    started with no agent in it, wakes no agent as its thread: it is an open call (the first agent, marked
    `open_call`); its pass-on counts only what came after the reply."""
    root = call(by=NAME_GONE if starter == "author-gone" else OWNER_POST, message="the build")
    reply = _reply(root)
    chat = Chat(posts=(root, reply))
    _as(three, NAME_A)
    await opencall.judge(chat, reply, {"work"})
    assert lease.plain_wake(NAME_A, reply.user_id, reply) == lease.WAKE_OPEN
    early = Post(id=f"n1:{HOME}:29", root_id=root.id, user_id=NAME_B, message="old", create_at=1_000_100)
    assert not await opencall.taken(Chat(posts=(root, early, reply)), reply)


async def test_a_persons_reply_in_an_awake_agents_thread_stays_that_agents(three: World) -> None:
    """RT-6.62 step 7: agent-b, awake, started the thread: the owner's reply is no open call (agent-b wakes for
    it as its thread, as today); nobody else is woken."""
    root = call(by=NAME_B, message="RESULT: built")
    reply = _reply(root)
    for name in (NAME_A, NAME_ME):
        _as(three, name)
        opencall.reset()
        await opencall.judge(Chat(posts=(root, reply)), reply, {"work"})
        assert lease.plain_wake(name, reply.user_id, reply) == ""


class _Unreadable(Chat):
    """A thread the host cannot read: its root is older than the session's NATS memory (NatsPort.thread)."""

    async def thread(self, post_id: str) -> Thread:
        raise BusNotFound("the thread's root is no longer in this session's NATS memory")


async def test_a_reply_in_a_thread_the_host_cannot_read_is_a_call_passed_on_to_the_end(three: World) -> None:
    """RT-6.62 step 7, #807: a person's reply whose thread cannot be read is, in doubt, a call: it wakes the first
    agent, after 30 s with nothing readable the second, and once none is left the watch answers once."""
    reply = _reply(call(by=NAME_B, message="RESULT: built"))
    chat = _Unreadable()
    _as(three, NAME_A)
    await opencall.judge(chat, reply, {"work"})
    assert lease.plain_wake(NAME_A, reply.user_id, reply) == lease.WAKE_OPEN
    _as(three, NAME_ME)
    opencall.reset()
    assert await opencall.step(chat, reply, at(reply, 31)) == opencall.PASSED
    assert lease.plain_wake(NAME_ME, reply.user_id, reply) == lease.WAKE_OPEN
    _as(three, NAME_A)
    opencall.reset()
    assert await opencall.step(chat, reply, at(reply, 91)) == opencall.NONE_LEFT
    assert [m for m, _root in chat.sent] == [opencall.BUSY.format(who="dembaca")]


class _Slow(Chat):
    """A thread the bridge gives slowly (a Mattermost thread of a NatsPort)."""

    async def thread(self, post_id: str) -> Thread:
        await asyncio.sleep(60)
        return await super().thread(post_id)


async def test_a_slow_thread_holds_the_inbox_at_most_the_read_bound_and_is_a_call(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: the inbox awaits the judging of a reply; a thread read that takes longer than READ_SEC (3 s)
    counts as unreadable, so the inbox moves on and the reply is a call (here with the bound at 0.2 s)."""
    from choirbus.websocket_inbox import ClassifiedEvent

    assert opencall.READ_SEC == 3.0
    monkeypatch.setattr(opencall, "READ_SEC", 0.2)
    root = call(by=NAME_B, message="RESULT: built")
    reply = _reply(root)
    inbox = _inbox(three, NAME_A, _Slow(posts=(root, reply)))
    started = time.monotonic()
    await asyncio.wait_for(inbox._classified(ClassifiedEvent(kind="watched_channel", post=reply), "O",
                                             "watched_channel"), 5)
    assert time.monotonic() - started < 2
    assert lease.plain_wake(NAME_A, reply.user_id, reply) == lease.WAKE_OPEN


async def test_a_post_naming_only_a_gone_agent_is_an_open_call(three: World) -> None:
    """RT-6.62 step 7, #807: the owner names only an agent that has left: by tasks.mentions no call, and with no
    crown nobody would get it. It is an open call; one naming an agent here is that agent's."""
    gone = call(message=f"@{NAME_GONE} please fix the build")
    assert opencall.is_call(gone)
    assert judged_as(three, NAME_A, gone) == lease.WAKE_OPEN
    here = call(message=f"@{NAME_B} please fix the build")
    assert not opencall.is_call(here)
    three.fake.synced = False  # the roster not readable: a named agent counts as here
    assert not opencall.is_call(gone)


def test_the_gone_name_does_not_keep_the_open_call_from_waking(three: World) -> None:
    """RT-6.62 step 7: the push judges such a call as naming no agent (server._as_judged); judged by its names alone
    it would be the gone agent's and wake nobody."""
    item = {"kind": "watched_channel", "from_trusted_human": True, channel.CHANNEL_ID: "work",
            "post": {"id": f"n1:{HOME}:10", "root_id": "", "message": f"@{NAME_GONE} please fix the build"}}
    assert channel.wake_reason(item, coordinator=True, in_my_thread=False) == ""
    judged = server._as_judged(item, lease.WAKE_OPEN)
    assert channel.wake_reason(judged, coordinator=True, in_my_thread=False) == channel.CROWN
    assert server._as_judged(item, lease.WAKE_CROWN) is item


async def test_the_watchs_server_tells_the_thread_the_named_agent_is_gone(three: World) -> None:
    """RT-6.21 in an `ad-hoc` home (no 👑 answers it): the server that answers a call nobody took tells the thread
    that the named agent is gone; the others do not."""
    for name, answers in ((NAME_A, True), (NAME_ME, False)):
        _as(three, name)
        assert await departed.answers(three.port, name, name) is answers  # type: ignore[arg-type]


async def test_all_gone_the_watch_answers_at_once(w: World) -> None:  # noqa: F811
    """RT-6.62 step 7, #807: nobody awake (the others gone, this agent 💤): a trusted human's post wakes nobody,
    and the watch (this agent's server) answers at once: never silently nobody."""
    _agents(w, {NAME_ME: 100}, idle=(NAME_ME,))
    ad_hoc()
    post = call()
    chat = Chat(posts=(post,))
    assert judged_as(w, NAME_ME, post) == ""
    assert await opencall.step(chat, post, at(post, 0)) == opencall.NONE_LEFT
    assert chat.sent == [("No agent is here for this post by dembaca (RT-6.62).", post.id)]


async def test_an_older_hosts_crown_does_not_stop_the_open_call(three: World) -> None:
    """RT-6.62 step 6's error row, #807: an older host of the owner (agent-b) still claims and holds the crown;
    the `ad-hoc` hosts ignore it: the open call still wakes one agent, and agent-b's host is not asked."""
    claimant(three.fake, NAME_B, 1, owner=ALICE)
    view = three.view()
    assert view is not None and view.holder == NAME_B
    post = call()
    assert judged_as(three, NAME_A, post) == lease.WAKE_OPEN


def test_a_record_after_the_start_turns_the_crown_into_the_open_call(w: World) -> None:  # noqa: F811
    """RT-6.62 step 5a's error row, #807: before the record, `coordinator` (nobody holds: nobody is woken by the
    open call); once it counts, the same post wakes the agent present longest."""
    _agents(w, {NAME_A: 100, NAME_ME: 200})
    post = call()
    assert judged_as(w, NAME_A, post) != lease.WAKE_OPEN
    ad_hoc()
    assert judged_as(w, NAME_A, post) == lease.WAKE_OPEN


async def test_an_untrusted_author_is_answered_once_and_wakes_nobody(three: World) -> None:
    """RT-6.62 step 7, ADR-026 point 5: a post by someone no agent trusts wakes no model; the watch answers its
    thread once with RT-6.16 step 4's line for no crown holder."""
    post = call(by="hu:stranger")
    chat = Chat(posts=(post,))
    _as(three, NAME_A)
    for _ in range(2):
        await opencall.judge(chat, post, {"work"})
        await opencall.drain()
    assert lease.plain_wake(NAME_A, post.user_id, post) == ""
    assert len(chat.sent) == 1
    assert chat.sent[0][0] == ("Not woken: hu:stranger is not on my trusted list, and no agent coordinates right "
                               "now. Ask dembaca.")
    _as(three, NAME_ME)  # not the watch: says nothing
    other = Chat(posts=(post,))
    await opencall.judge(other, post, {"work"})
    await opencall.drain()
    assert other.sent == []


def test_an_agents_task_naming_nobody_is_an_open_call(three: World) -> None:
    """RT-6.62 step 7: a peer agent's `TASK` that names nobody wakes one agent, never its author; one naming an
    agent, or a plain reply, is none."""
    task = call(by=NAME_A, message="TASK: fix the build", kind="TASK")
    assert opencall.eligible(NAME_A) == [NAME_ME, NAME_B]
    assert judged_as(three, NAME_ME, task) == lease.WAKE_OPEN
    named = call(by=NAME_A, message=f"TASK: @{NAME_B} fix it", kind="TASK")
    reply = Post(id=f"n1:{HOME}:12", root_id=task.id, user_id=OWNER_POST, message="and the docs")
    assert not opencall.is_call(named) and not opencall.is_call(reply)


async def _claimed(world: World, posts: tuple[Post, ...], uid: str) -> dict[str, Any]:
    server._my_tasks.discard(posts[0].id)
    return await server._claimed(Chat(posts=posts), posts[0].id, "RESULT: done", uid, {})


async def test_only_a_counted_ack_takes_the_call(three: World) -> None:
    """RT-6.62 step 8: an ACK by an agent of another owner that does not trust the author comes first: it takes
    nothing, so this agent's later RESULT takes the call; a counted ACK first gives `taken_by`."""
    _agents(three, {NAME_F: 50}, owners={NAME_F: BOB})
    root = call()
    foreign = Post(id=f"n1:{HOME}:11", root_id=root.id, user_id=NAME_F, kind="ACK", message="ACK", create_at=2)
    mine = Post(id=f"n1:{HOME}:13", root_id=root.id, user_id=NAME_ME, kind="RESULT", message="RESULT", create_at=4)
    counted = Post(id=f"n1:{HOME}:12", root_id=root.id, user_id=NAME_A, kind="ACK", message="ACK", create_at=3)
    assert (await _claimed(three, (root, foreign, counted, mine), NAME_ME))["taken_by"] == NAME_A
    assert "taken_by" not in await _claimed(three, (root, foreign, mine), NAME_ME)


async def test_without_ad_hoc_the_first_ack_by_anyone_takes_a_task(w: World) -> None:  # noqa: F811
    """RT-6.14 step 3 as before (`coordinator`): the first take by anyone, a foreign agent's too."""
    _agents(w, {NAME_ME: 100, NAME_F: 50}, owners={NAME_F: BOB})
    root = call(message="TASK: fix the build", kind="TASK")
    foreign = Post(id=f"n1:{HOME}:11", root_id=root.id, user_id=NAME_F, kind="ACK", message="ACK", create_at=2)
    mine = Post(id=f"n1:{HOME}:13", root_id=root.id, user_id=NAME_ME, kind="RESULT", message="RESULT", create_at=4)
    assert server._counted_acks((root,), root.id) == {}
    assert (await _claimed(w, (root, foreign, mine), NAME_ME))["taken_by"] == NAME_F


def test_an_older_agents_ack_is_judged_by_its_attestation(three: World) -> None:
    """RT-6.62 step 8, decision c of #807: an older host's agent has its attestation like any other; its ACK
    counts when its circle trusts the author, else not."""
    _agents(three, {NAME_O: 400})
    three.fake.cards[NAME_O] = natsbus.PresenceCard(since=400, release="v0.133.0 plugin")
    assert opencall.counted(NAME_O, OWNER_POST)
    three.fake.owners[NAME_O] = BOB
    assert not opencall.counted(NAME_O, OWNER_POST)


def test_tasks_build_counts_only_counted_takes() -> None:
    """RT-6.62 step 8 in tasks.build: an uncounted take leaves the task open, a counted one takes it; a person's
    plain post given as a call is taken like a TASK."""
    root = Post(id="r", user_id=OWNER_POST, message="please fix it", create_at=1)
    ack = Post(id="a", root_id="r", user_id="x", kind="ACK", message="ACK", create_at=2)
    rows = tasks.build([root, ack], {}, counted=lambda taker: taker == "y", calls={"r"})
    assert rows[0]["task"] == "r" and "agent" not in rows[0]
    rows = tasks.build([root, ack], {}, counted=lambda taker: taker == "x", calls={"r"})
    assert rows[0]["agent"] == "x"


async def test_an_agents_question_for_the_coordinator_is_answered_no_coordinator(three: World) -> None:
    """Decision b of #807: an older peer still routes a question to this withdrawn agent as its 👑: the server
    answers once in its thread "no coordinator … ask your human"; it is no task."""
    question = Post(id=f"n1:{HOME}:20", user_id=NAME_A, kind=a2a.ASK,
                    message=f"{a2a.symbol(Mark.QUESTION)} @{NAME_ME}")
    assert opencall.coordinator_question(question)
    chat = Chat()
    await opencall.no_coordinator(chat, question)
    await opencall.no_coordinator(chat, question)
    assert chat.sent == [(opencall.NO_COORDINATOR, question.id)] and "Ask your human" in chat.sent[0][0]
    ask_of_person = Post(id=f"n1:{HOME}:21", user_id=OWNER_POST, kind=a2a.ASK,
                         message=f"{a2a.symbol(Mark.QUESTION)} @{NAME_ME}")
    assert not opencall.coordinator_question(ask_of_person)


def test_a_persons_crown_alias_is_an_open_call(three: World) -> None:
    """Decision b of #807: the owner's `@crown-<home>` is a post to the crown, answered like any other plain post:
    the open call wakes one agent, never "ask your human"."""
    post = call(message=f"@crown-{HOME} what is open?")
    assert opencall.is_call(post) and not opencall.coordinator_question(post)
    assert judged_as(three, NAME_A, post) == lease.WAKE_OPEN


def test_coordinator_keeps_today_s_for_crown(w: World) -> None:  # noqa: F811
    """RT-6.62, #807: without `ad-hoc` the holder is woken as today (for_crown), and nobody by the open call."""
    _agents(w, {NAME_A: 100})
    claimant(w.fake, NAME_ME, 1, owner=ALICE)
    w.fake.members.add((HOME, NAME_ME))
    post = call()
    view = w.view()
    assert view is not None and view.holder == NAME_ME
    lease._save_coord(NAME_ME, 2_000_000_000, 0, 0, "work")
    assert lease.plain_wake(NAME_ME, post.user_id, post) in (lease.WAKE_CROWN, "")
    assert lease.plain_wake(NAME_ME, post.user_id, post) != lease.WAKE_OPEN
    _as(w, NAME_A)
    assert lease.plain_wake(NAME_A, post.user_id, post) != lease.WAKE_OPEN


# --- through the inbox (websocket_inbox.WebSocketInbox._classified), as a live and a backfilled post arrive ------------

def _inbox(world: World, name: str, chat: Chat) -> Any:
    from fakes import FakeEvents

    from choirbus.websocket_inbox import WebSocketInbox

    _as(world, name)
    inbox = WebSocketInbox(client=chat, watched_channel_ids={"work"}, source=FakeEvents(connected=False))
    inbox._bot_user_id, inbox._bot_username = name, name
    return inbox


@pytest.mark.parametrize("how", ["live", "backfilled", "stale"])
async def test_a_call_through_the_inbox_wakes_the_first_of_two(w: World, how: str) -> None:  # noqa: F811
    """RT-6.62 step 7 through the inbox, two agents: a live post and one the backfill reads back (not `stale`) are
    noted before they are queued, so the first agent's wake reads them; a `stale` one is no call."""
    from choirbus.websocket_inbox import ClassifiedEvent

    _agents(w, {NAME_A: 100, NAME_ME: 200})
    ad_hoc()
    post = call()
    woken = {}
    for name in (NAME_A, NAME_ME):
        opencall.reset()
        inbox = _inbox(w, name, Chat(posts=(post,)))
        event = ClassifiedEvent(kind="watched_channel", post=post, replayed=how != "live",
                                stale="off" if how == "stale" else "")
        await inbox._classified(event, "O", "watched_channel" if how == "live" else "")
        woken[name] = lease.plain_wake(name, post.user_id, post)
    assert woken == ({NAME_A: lease.WAKE_OPEN, NAME_ME: ""} if how != "stale" else {NAME_A: "", NAME_ME: ""})


# --- the one place a change of the pattern is acted on (lease.pattern_changed, wired by pattern.on_change) ---------

async def test_a_pattern_change_either_way_ticks_at_once_and_sends_the_presence(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 steps 6 and 11: a record that turns the home to `ad-hoc`, and a newer one back to `coordinator`,
    each make the next tick due at once (`_arm_why` 'pattern', not a heartbeat later) and send the presence once
    (it states the pattern); on the turn to `ad-hoc` the held posts are looked at again (on_pattern)."""
    sent: list[int] = []
    monkeypatch.setattr(w.port, "presence_soon", lambda: sent.append(1))
    turned: list[bool] = []
    monkeypatch.setattr(lease, "_on_pattern", [turned.append])
    lease.pattern_changed()  # the coordinator home as the host starts
    await w.tick()
    sent.clear()
    assert lease._arm_why(NAME_ME) == ""
    ad_hoc()
    assert sent == [1] and turned == [True]
    assert lease._arm_why(NAME_ME) == "pattern" and lease._nats_arm_due(NAME_ME)
    await w.tick()
    assert lease._arm_why(NAME_ME) == ""
    lease.pattern_changed()  # the same pattern offered again: nothing
    assert sent == [1]
    coordinator(60)
    assert not pattern.no_crown(T0 + 60)
    assert sent == [1, 1] and turned == [True, False]
    assert lease._arm_why(NAME_ME) == "pattern"


async def test_the_held_posts_are_judged_as_open_calls_when_ad_hoc_begins(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: a post that came while the home was still `coordinator` (or before the record) is held; when
    `ad-hoc` begins it is judged as an open call from then, and the held posts are re-judged."""
    from choirbus.websocket_inbox import ClassifiedEvent

    post = call()
    item = server._PushItem({"post": {"id": post.id}})
    item.event = ClassifiedEvent(kind="watched_channel", post=post)
    pusher = SimpleNamespace(held=[item])
    monkeypatch.setattr(server, "_pusher", pusher)
    monkeypatch.setattr(server, "_inbox", SimpleNamespace(watched_channel_ids={"work"}))
    monkeypatch.setattr(server, "_get_client", lambda: Chat(posts=(post,)))
    rejudged: list[int] = []

    async def crown_returned() -> None:
        rejudged.append(1)

    monkeypatch.setattr(server, "_crown_returned", crown_returned)
    _as(three, NAME_A)
    await server._adhoc_began()
    assert lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN and rejudged == [1]


async def test_a_switch_to_ad_hoc_from_the_carrier_rejudges_the_held_posts_and_ticks_at_once(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 steps 6 and 7 live: the `ad-hoc` record arrives through the trust consumer (NatsBus._on_trust_msg,
    which judges it in a thread) with the carrier already read. The change is told on the bus's loop: the held
    posts are judged as open calls (the real server._pattern_turned), the heartbeat's wait ends at once
    (crown_input), the presence goes out once."""
    from choirbus.websocket_inbox import ClassifiedEvent

    _agents(w, {NAME_A: 100, NAME_ME: 200, NAME_B: 300})
    _as(w, NAME_A)
    sent: list[int] = []
    monkeypatch.setattr(w.port, "presence_soon", lambda: sent.append(1))
    monkeypatch.setattr(lease, "_on_pattern", [server._pattern_turned])
    post = call()
    item = server._PushItem({"post": {"id": post.id}})
    item.event = ClassifiedEvent(kind="watched_channel", post=post)
    monkeypatch.setattr(server, "_pusher", SimpleNamespace(held=[item]))
    monkeypatch.setattr(server, "_inbox", SimpleNamespace(watched_channel_ids={"work"}))
    monkeypatch.setattr(server, "_get_client", lambda: Chat(posts=(post,)))
    rejudged: list[int] = []

    async def crown_returned() -> None:
        rejudged.append(1)

    monkeypatch.setattr(server, "_crown_returned", crown_returned)
    lease.pattern_changed()  # the coordinator home as the host starts
    await w.tick()
    sent.clear()
    lease._input_event().clear()
    reply = "$JS.ACK.TRUST.me_trust.1.2.2." + str(int(T0) * 10**9) + ".0"
    subject = "trust." + HOME + "." + ALICE.replace(".", "~")
    await natsbus.NatsBus._on_trust_msg(  # type: ignore[arg-type]
        SimpleNamespace(name="me", _later_login=False),
        SimpleNamespace(reply=reply, data=signed(rec("ad-hoc", 0)), subject=subject))
    assert pattern.no_crown(T0)
    assert lease._input_event().is_set() and sent == [1]
    await asyncio.gather(*list(server._background))
    assert rejudged == [1] and lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN


async def test_the_own_login_record_after_the_carriers_end_rejudges_the_held_posts_once(
        w: World, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """RT-6.62 steps 5a and 7 at the start: the trust carrier is read to its end with the `ad-hoc` record, while
    the session's own login record has not come yet (in doubt `coordinator`); a post is held. The own record comes
    on the presence feed, which tells the pattern nothing: the next tick does (lease._adhoc_tick), so the held
    post is judged as an open call, once; a second tick changes nothing."""
    from choirbus.websocket_inbox import ClassifiedEvent

    _agents(w, {NAME_A: 100, NAME_ME: 200, NAME_B: 300})
    _as(w, NAME_A)
    own: list[Any] = [None]
    pattern.bind(lambda: own[0])
    monkeypatch.setattr(lease, "_on_pattern", [server._pattern_turned])
    post = call()
    item = server._PushItem({"post": {"id": post.id}})
    item.event = ClassifiedEvent(kind="watched_channel", post=post)
    monkeypatch.setattr(server, "_pusher", SimpleNamespace(held=[item]))
    monkeypatch.setattr(server, "_inbox", SimpleNamespace(watched_channel_ids={"work"}))
    monkeypatch.setattr(server, "_get_client", lambda: Chat(posts=(post,)))
    rejudged: list[int] = []

    async def crown_returned() -> None:
        rejudged.append(1)

    monkeypatch.setattr(server, "_crown_returned", crown_returned)
    lease.pattern_changed()  # the start: no own record yet
    assert pattern.offer(signed(rec("ad-hoc", 0)), T0, sender=ALICE)
    pattern.carrier_moved()  # the carrier's last message: still `coordinator` without the own record
    assert not pattern.no_crown(T0)
    await w.tick()
    await asyncio.gather(*list(server._background))
    assert rejudged == []
    own[0] = OWN_ATT  # the own login record arrives (natsbus: no word to the pattern)
    await w.tick()
    await asyncio.gather(*list(server._background))
    assert rejudged == [1] and lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN
    await w.tick()
    await asyncio.gather(*list(server._background))
    assert rejudged == [1]


def test_wait_for_events_names_the_open_call_mark() -> None:
    """RT-6.62 step 7: wait_for_events' description lists `open_call` beside for_crown and for_circle, as the
    push's flags (channel._FLAGS) do."""
    text = Path(server.__file__).read_text()
    head = text[text.index("async def wait_for_events("):]
    assert "open_call (ad-hoc: take" in head[:head.index('"""', head.index('"""') + 3)]


def test_the_pass_on_re_judges_the_held_posts() -> None:
    """RT-6.62 step 7: server.py hands opencall the re-judging of its held posts (as lease.on_crown) and its
    turn's end (life.on_take_up), and pattern its change; without them a call passed on would wait for the digest."""
    assert server._crown_returned in opencall._on_due
    assert server._open_turn_end in life._taken
    assert lease.pattern_changed in pattern._on_change and server._pattern_turned in lease._on_pattern


async def test_through_the_inbox_three_agents_the_second_is_woken_after_the_wait(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7 through the inbox with three agents: on this agent's server (second in the order) a live call
    wakes it not at once but after the wait, by the looks the inbox started; agent-b's turn is not reached yet."""
    from choirbus.websocket_inbox import ClassifiedEvent

    monkeypatch.setattr(opencall, "WAIT_SEC", 0.3)
    post = call()
    inbox = _inbox(three, NAME_ME, Chat(posts=(post,)))
    await inbox._classified(ClassifiedEvent(kind="watched_channel", post=post), "O", "watched_channel")
    assert lease.plain_wake(NAME_ME, post.user_id, post) == ""
    await asyncio.sleep(0.45)
    assert lease.plain_wake(NAME_ME, post.user_id, post) == lease.WAKE_OPEN


async def test_the_push_wakes_the_agent_an_open_call_chose_marked_open_call(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7 in server._push_reason: the call noted for agent-a wakes it marked `open_call`; on this
    agent's server the same post stays held."""
    from choirbus.websocket_inbox import ClassifiedEvent

    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    home_id = next(iter(await lease.routes(three.port)))
    post = call(channel_id=home_id)

    async def reason(name: str) -> tuple[str, dict[str, Any]]:
        _as(three, name)
        opencall.reset()
        opencall.note(post)
        item = server._PushItem({"kind": "watched_channel", "from_trusted_human": True, channel.CHANNEL_ID: home_id,
                                 "post": {"id": post.id, "root_id": "", "message": post.message}})
        item.event = ClassifiedEvent(kind="watched_channel", post=post)
        monkeypatch.setattr(lease, "_user_id", _uid(name))
        return await server._push_reason(item, unsure=False), item

    why, item = await reason(NAME_A)
    assert why == channel.CROWN and item.get("open_call") and not item.get("for_crown")
    why, item = await reason(NAME_ME)
    assert why == "" and not item.get("open_call")


def _uid(name: str) -> Any:
    async def user_id(client: Any) -> str:
        return name

    return user_id


async def test_the_push_holds_a_call_passed_on_while_the_turn_runs_and_a_gone_name_wakes_all_the_same(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7 in server._push_reason, the path of every channel session: a call naming only a gone agent
    wakes the agent it chose (`_as_judged`: the gone name does not make it the named agent's); once the pass-on
    brought it during a turn, the push holds it to the turn's end (`_open_wake`, opencall.held)."""
    from choirbus.websocket_inbox import ClassifiedEvent

    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    home_id = next(iter(await lease.routes(three.port)))
    text = f"@{NAME_GONE} please fix the build"
    post = call(channel_id=home_id, message=text)
    _as(three, NAME_A)
    opencall.reset()
    opencall.note(post)
    monkeypatch.setattr(lease, "_user_id", _uid(NAME_A))

    def item() -> Any:
        got = server._PushItem({"kind": "watched_channel", "from_trusted_human": True, channel.CHANNEL_ID: home_id,
                                "post": {"id": post.id, "root_id": "", "message": text}})
        got.event = ClassifiedEvent(kind="watched_channel", post=post)
        return got

    assert await server._push_reason(item(), unsure=False) == channel.CROWN
    opencall._calls[post.id].passed = True
    monkeypatch.setattr(life, "in_turn", lambda: True)
    assert await server._push_reason(item(), unsure=False) == ""


class _Remembers(Chat):
    """A chat whose NATS memory still holds the originals of the bridge's copies (NatsPort.known_post)."""

    def __init__(self, posts: tuple[Post, ...], known: tuple[Post, ...], proof: str = "word") -> None:
        """`proof` of the copies' origin: the bridge's `word` in its history answer (ADR-046), the bot's `record`
        ("bridgebot" an agent's bot), or "" for none."""
        from test_foreigngate import proven

        super().__init__(posts=posts)
        self.known = {p.id: p for p in known}
        self.proof = proof
        if proof == "word":
            proven(self, *(p for p in posts if p.props), of=known)

    def agent_of_bot(self, uid: str) -> str:
        return "an-agent" if self.proof == "record" and uid == "bridgebot" else ""

    def known_post(self, post_id: str) -> Post | None:
        return self.known.get(post_id)


@pytest.mark.parametrize("memory, proof", [("known", "word"), ("known", "record"), ("after-restart", "word")])
async def test_a_bridge_copy_of_an_agents_post_counts_as_that_agent_where_known(
        three: World, memory: str, proof: str) -> None:
    """RT-6.62 step 7, #807: in a person's thread read through the bridge, agent-b's reply stands as the bridge's
    copy. Where the session knows its original (foreignview.original) the thread is agent-b's: the owner's reply is
    no call, and agent-b's copied ACK takes a call; after a restart the copy is nobody's (a known limit)."""
    root = Post(id="mmroot0000000000000000000a", channel_id="work", user_id=OWNER_POST, message="the build",
                create_at=999_000)
    original = Post(id=f"n1:{HOME}:20", root_id=root.id, channel_id="work", user_id=NAME_B, kind="ACK",
                    message="ACK", create_at=1_000_100)
    copy = Post(id="mmcopy0000000000000000000a", root_id=root.id, channel_id="work", user_id="bridgebot",
                message="ACK", create_at=1_000_100, props={f"{a2a.user_prefix()}nats_id": original.id})
    reply = _reply(root)
    chat = _Remembers((root, copy, reply), (original,) if memory == "known" else (), proof)
    _as(three, NAME_A)
    await opencall.judge(chat, reply, {"work"})
    assert (lease.plain_wake(NAME_A, reply.user_id, reply) == "") == (memory == "known")
    opencall.reset()
    late = Post(**{**vars(reply), "create_at": 1_000_000})
    assert await opencall.taken(chat, late) == (memory == "known")


async def test_a_copy_counts_for_an_open_call_only_when_its_origin_is_proven(three: World) -> None:
    """RT-6.62 step 7: a post that names agent-b's known ACK in its `nats_id`, with neither the bridge's word nor a
    bot's record for it, is nobody's sign. So it is with a bridge that names no copies (before 0.134.0) for a copy
    under the bridge's shared bot: the thread is not agent-b's and its ACK takes no call."""
    root = Post(id="mmroot0000000000000000000d", channel_id="work", user_id=OWNER_POST, message="the build",
                create_at=999_000)
    original = Post(id=f"n1:{HOME}:23", root_id=root.id, channel_id="work", user_id=NAME_B, kind="ACK",
                    message="ACK", create_at=1_000_100)
    copy = Post(id="mmcopy0000000000000000000d", root_id=root.id, channel_id="work", user_id="bridgebot",
                message="ACK", create_at=1_000_100, props={f"{a2a.user_prefix()}nats_id": original.id})
    reply = _reply(root)
    chat = _Remembers((root, copy, reply), (original,), proof="")
    _as(three, NAME_A)
    await opencall.judge(chat, reply, {"work"})
    assert lease.plain_wake(NAME_A, reply.user_id, reply) != ""
    opencall.reset()
    assert not await opencall.taken(chat, Post(**{**vars(reply), "create_at": 1_000_000}))
    server._my_tasks.discard(root.id)
    mine = Post(**{**vars(original), "user_id": NAME_ME})
    got = await server._claimed(_Remembers((root, copy), (mine,), proof=""), root.id, "RESULT: done", NAME_ME, {})
    assert "taken_by" not in got and root.id not in server._my_tasks
    got = await server._claimed(_Remembers((root, copy), (original,), proof=""), root.id, "RESULT: done", NAME_ME, {})
    assert "taken_by" not in got


@pytest.mark.parametrize("sign", ["eyes", "nothing"])
async def test_another_owners_older_agent_first_in_the_order_takes_by_its_eyes_or_passes_on(
        three: World, sign: str) -> None:
    """RT-6.62 step 7, #807: an agent of bob whose circle trusts alice, on an older host (its presence states no
    pattern), is first in the order: it is the call's first agent; its 👀 takes the call on the owner's servers,
    and without a sign the call passes on to agent-a after 30 s."""
    _agents(three, {NAME_F: 50}, owners={NAME_F: BOB})
    _trusts_alice(three, NAME_F)
    post = call()
    assert opencall.eligible(post.user_id)[0] == NAME_F
    eyes = (Reaction(NAME_F, post.id, a2a.receipt_reaction(Mark.SEEN)),) if sign == "eyes" else ()
    chat = Chat(posts=(post,), reactions=eyes)
    assert judged_as(three, NAME_A, post) == ""
    want = opencall.TAKEN if sign == "eyes" else opencall.PASSED
    assert await opencall.step(chat, post, at(post, 31)) == want
    assert (lease.plain_wake(NAME_A, post.user_id, post) == lease.WAKE_OPEN) == (sign == "nothing")


# --- the 👀 of a call passed on comes only at its hand-over to the model (RT-6.62 step 7, the second reader's 7, 8) --

class _Eyes(Chat):
    """The one chat every server reads: the 👀 a server's receipt gives lands on the call for all."""

    me = ""

    async def add_reaction(self, post_id: str, emoji: str) -> None:
        self.reacts = (*self.reacts, Reaction(self.me, post_id, emoji))


async def _passed_in_turn(world: World, name: str, chat: _Eyes, post: Post, monkeypatch: pytest.MonkeyPatch,
                          asleep: bool = False) -> None:
    """On `name`'s server (seeing itself 💤 where `asleep`): the call passed on to it while its turn runs."""
    _as(world, name)
    opencall.reset()
    receipt.reset()
    chat.me = name
    monkeypatch.setattr(receipt, "_client", chat)
    monkeypatch.setattr(receipt, "pushes", lambda: True)
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    cards: Any = world.fake.cards
    for agent, card in list(cards.items()):  # only this server sees its own agent 💤
        cards[agent] = natsbus.PresenceCard(since=card.since,
                                            state="idle" if asleep and agent == name else "listening")
    opencall.note(post, 0.0)
    call_ = opencall._calls[post.id]
    call_.due = call_.passed = True
    life.turn(True)


async def _settled() -> None:
    while receipt._tasks:
        await asyncio.gather(*list(receipt._tasks), return_exceptions=True)


async def _hand_over(post: Post) -> bool:
    """The turn has ended: whether the push hands the call to the model now; if so its turn begins (the take-up
    gives the 👀) and ends."""
    handed = bool(await server._open_wake(SimpleNamespace(post=post), lease.WAKE_OPEN))
    if handed:
        opencall.hand_over(server._get_client(), post.id)  # the push: it wakes the agent
        life.turn(True)
        await _settled()
    life.turn(False)
    return handed


@pytest.mark.parametrize("count", [3, 5])
async def test_busy_agents_whose_turns_end_back_to_front_answer_at_most_twice(
        w: World, monkeypatch: pytest.MonkeyPatch, count: int) -> None:  # noqa: F811
    """RT-6.62 step 7: every agent busy, the call passed to each in turn; their turns end from the last to the
    second. The first has it since its arrival; a later one's 👀 comes only at its hand-over, and any counted 👀
    ends the call for the others, so at most two answer."""
    names = [NAME_A, NAME_ME, NAME_B, "c" * 25, "d" * 25][:count]
    _agents(w, {name: 100 * (i + 1) for i, name in enumerate(names)})
    ad_hoc()
    post = call()
    chat = _Eyes(posts=(post,))
    assert opencall.eligible(post.user_id) == names
    answers = [names[0]]  # handed over at its arrival, its 👀 at its turn's end (after all of these)
    for name in names[:0:-1]:
        await _passed_in_turn(w, name, chat, post, monkeypatch)
        life.turn(False)
        await _settled()
        if await _hand_over(post):
            answers.append(name)
    assert len(answers) <= 2


async def test_two_turns_ending_together_one_seeing_itself_asleep_leave_the_call_with_one(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: this agent's and agent-b's turns end at once, the call passed to both; this agent's server
    already sees it 💤. Neither ends the call on the other's 👀 given at a turn's end: at least one answers."""
    post = call()
    chat = _Eyes(posts=(post,))
    for name, asleep in ((NAME_ME, True), (NAME_B, False)):  # both turns end before either hands over
        await _passed_in_turn(three, name, chat, post, monkeypatch, asleep=asleep)
        life.turn(False)
        await _settled()
    answers = []
    for name, asleep in ((NAME_ME, True), (NAME_B, False)):
        await _passed_in_turn(three, name, chat, post, monkeypatch, asleep=asleep)
        life.turn(False)
        await _settled()
        if await _hand_over(post):
            answers.append(name)
    assert answers


@pytest.mark.parametrize("word", ["yes", "no"])
async def test_a_persons_answer_under_a_gone_agents_ask_wakes_one_marked_answers_ask_of(
        three: World, monkeypatch: pytest.MonkeyPatch, word: str) -> None:
    """RT-6.62 step 7, #807: a written yes or no in the thread of an ask whose agent is gone is an open call; it
    wakes exactly one agent (agent-a), marked `open_call` and `answers_ask_of` with the gone agent: an answer to
    another agent's ask, which approves nothing for the one woken (it holds no such ask)."""
    from choirbus import asks
    from choirbus.websocket_inbox import ClassifiedEvent

    monkeypatch.setattr(server, "_get_client", lambda: three.port)
    home_id = next(iter(await lease.routes(three.port)))
    root = Post(id=f"n1:{HOME}:5", channel_id=home_id, user_id=NAME_GONE, kind=a2a.ASK,
                message="ASK: may I deploy?", create_at=999_000)
    reply = _reply(root, message=word)
    reply = Post(**{**vars(reply), "channel_id": home_id})
    woken = {}
    for name in (NAME_A, NAME_ME, NAME_B):
        _as(three, name)
        opencall.reset()
        await opencall.judge(Chat(posts=(root, reply)), reply, {home_id})
        item = server._PushItem({"kind": "watched_channel", "from_trusted_human": True, channel.CHANNEL_ID: home_id,
                                 "post": {"id": reply.id, "root_id": root.id, "message": word}})
        item.event = ClassifiedEvent(kind="watched_channel", post=reply)
        monkeypatch.setattr(lease, "_user_id", _uid(name))
        woken[name] = (await server._push_reason(item, unsure=False), item.get("open_call"),
                       item.get("answers_ask_of"))
    assert woken == {NAME_A: (channel.CROWN, True, NAME_GONE), NAME_ME: ("", None, None), NAME_B: ("", None, None)}
    assert root.id not in asks._read(NAME_A)[0]
    assert channel.notification({**item, "answers_ask_of": NAME_GONE})["meta"]["answers_ask_of"] == NAME_GONE


async def test_a_follow_up_goes_to_the_agent_that_marked_the_root_eyes(three: World) -> None:
    """RT-6.62 step 7, #807: this agent took the owner's root call with 👀 but has not posted yet; the owner's
    follow-up in that thread is an open call that goes to this agent first, not to agent-a, first in the order."""
    root = call(message="the build")
    reply = _reply(root)
    chat = Chat(posts=(root, reply), reactions=(Reaction(NAME_ME, root.id, a2a.receipt_reaction(Mark.SEEN)),))
    woken = {}
    for name in (NAME_A, NAME_ME):
        _as(three, name)
        opencall.reset()
        await opencall.judge(chat, reply, {"work"})
        woken[name] = lease.plain_wake(name, reply.user_id, reply)
    assert woken == {NAME_A: "", NAME_ME: lease.WAKE_OPEN}


def test_another_owners_card_saying_ad_hoc_does_not_empty_the_watch(three: World,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 7: only the owner's agents' presences choose the watch; bob's agent saying `ad-hoc` while none
    of the owner's does leaves the first of the owner's agents, not nobody."""
    _agents(three, {NAME_F: 50}, owners={NAME_F: BOB})
    monkeypatch.setattr(opencall, "speaks_adhoc", lambda card, att, home: card.since == 50)
    assert opencall.watch() == NAME_A


def test_a_bridge_copy_or_a_system_post_is_no_call(three: World) -> None:
    """RT-6.62 step 7: a bridge's copy of a post (its original is the call) and a system post wake nobody as a call;
    the owner's own plain post does."""
    assert opencall.is_call(call())
    copy = Post(**{**vars(call()), "id": "mmcopy0000000000000000000b",
                   "props": {f"{a2a.user_prefix()}nats_id": f"n1:{HOME}:10"}})
    system = call(props={a2a.system_key(): True})
    assert not opencall.is_call(copy) and not opencall.is_call(system)


def test_the_authors_own_ack_counts_nothing(three: World) -> None:
    """RT-6.62 step 8: an agent's `TASK` taken by its own author's `ACK` is not taken: only another counted agent's."""
    assert opencall.counted(NAME_B, OWNER_POST)
    assert not opencall.counted(NAME_B, NAME_B)


async def test_the_watchs_answer_is_not_repeated(three: World) -> None:
    """RT-6.62 step 7: the watch says once that no agent took the call, however many looks follow."""
    post = call()
    chat = Chat(posts=(post,))
    _as(three, NAME_A)
    assert await opencall.none_left(chat, post, True)
    assert not await opencall.none_left(chat, post, True)
    assert len(chat.sent) == 1


@pytest.mark.parametrize("proof", ["word", "record"])
@pytest.mark.parametrize("taker", [NAME_A, NAME_ME])
async def test_a_bridge_copy_of_a_counted_ack_takes_the_call_in_a_persons_thread(
        three: World, taker: str, proof: str) -> None:
    """RT-6.62 step 8 over the bridge: in a person's thread read through the bridge, an agent's `ACK` stands as the
    bridge's copy. Where the session knows its original (foreignview.original) the copy counts as that agent's
    take: another agent's gives `taken_by`, this agent's own makes the task its own."""
    root = Post(id="mmroot0000000000000000000b", channel_id="work", user_id=OWNER_POST, message="the build",
                create_at=999_000)
    original = Post(id=f"n1:{HOME}:21", root_id=root.id, channel_id="work", user_id=taker, kind="ACK",
                    message="ACK", create_at=1_000_100)
    copy = Post(id="mmcopy0000000000000000000b", root_id=root.id, channel_id="work", user_id="bridgebot",
                message="ACK", create_at=1_000_100, props={f"{a2a.user_prefix()}nats_id": original.id})
    server._my_tasks.discard(root.id)
    got = await server._claimed(_Remembers((root, copy), (original,), proof), root.id, "RESULT: done", NAME_ME, {})
    if taker == NAME_ME:
        assert "taken_by" not in got and root.id in server._my_tasks
    else:
        assert got["taken_by"] == NAME_A


async def test_with_a_coordinator_a_bridge_copy_is_read_as_before(w: World) -> None:  # noqa: F811
    """RT-6.14 step 3 unchanged in a home with a coordinator: the thread is read as it comes, a bridge's copy is
    not mapped to its original (only `ad-hoc` counts takes by their author, `_counted_acks`)."""
    _agents(w, {NAME_ME: 100, NAME_A: 50})
    root = Post(id="mmroot0000000000000000000c", channel_id="work", user_id=OWNER_POST, message="TASK: the build",
                kind="TASK", create_at=999_000)
    original = Post(id=f"n1:{HOME}:22", root_id=root.id, channel_id="work", user_id=NAME_A, kind="ACK",
                    message="ACK", create_at=1_000_100)
    copy = Post(id="mmcopy0000000000000000000c", root_id=root.id, channel_id="work", user_id="bridgebot",
                kind="ACK", message="ACK", create_at=1_000_100, props={f"{a2a.user_prefix()}nats_id": original.id})
    server._my_tasks.discard(root.id)
    chat = _Remembers((root, copy), (original,))
    names = await chat.usernames({root.user_id, copy.user_id})
    before = next(r for r in tasks.build((root, copy), names) if r["task"] == root.id)
    got = await server._claimed(chat, root.id, "RESULT: done", NAME_ME, {})
    assert got.get("taken_by") == before.get("agent") and got.get("taken_by") != NAME_A
