"""RT-6.14 step 8 (#1787): whom an agent's `ANSWER` to a person wakes. Fyi, it is an fyi post; without its
intent it wakes the thread's starter and the coordinator, not the others in the thread, on every path: the
push, the listener, the pending count and the receipt."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import pytest
import test_crown_after_sleep as after_sleep
from fakes import WORK
from test_crown_after_sleep import AGENT, OTHER, Home, _crowned, _peer
from test_named_wake import ME, NAMED, PEER, PID, ROOT, Chat, _root

from choirbus import a2a, channel, debug, gate, hookapi, lease, receipt, server, tasks, turnend, unanswered
from choirbus.mmjson import post_of
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

home = after_sleep.home  # the fixture: a home whose crown has lapsed
HUMAN = "h" * 26


@pytest.fixture(autouse=True)
def _roster(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(hookapi, "_dealt", {})  # these tests reuse post ids
    tasks.note_agents({"agent-me": ME, "agent-peer": PEER, "agent-named": NAMED})
    yield
    tasks.note_agents({})


def _answer(text: str = "half done", *, to_crown: bool = True, user: str = PEER, root: str = ROOT) -> Post:
    message = a2a.styled(a2a.lead(text, a2a.ANSWER))
    return post_of({"id": PID, "user_id": user, "root_id": root, "channel_id": WORK, "message": message,
                    "props": {"a2a": a2a.annotate(message, to_crown=to_crown)}, "create_at": 1_000})


def _item(post: Post, **extra: Any) -> dict[str, Any]:
    agent = post.user_id != HUMAN
    return {"kind": "watched_channel", "from_agent": agent, "post": {"message": post.message, "root_id": post.root_id},
            **server._agent_marks(gate.AGENT if agent else gate.TRUSTED, post), **extra}


WHO = {  # in_my_thread, my_root, coordinator -> why it wakes: without the intent, fyi
    "the starter": (True, True, False, "addressed", "addressed"),
    "another in the thread": (True, False, False, "", ""),
    "the coordinator": (False, False, True, "crown", ""),
    "the coordinator, who posted there": (True, False, True, "crown", ""),
    "the coordinator, who started it": (True, True, True, "addressed", "addressed"),
    "nobody of it": (False, False, False, "", ""),
}


@pytest.mark.parametrize("who", list(WHO))
@pytest.mark.parametrize("to_crown", [True, False])
def test_whom_an_answer_wakes(who: str, to_crown: bool) -> None:
    mine, my_root, coordinator, crown, fyi = WHO[who]
    post = _answer(to_crown=to_crown)
    why = channel.wake_reason(_item(post), coordinator=coordinator, in_my_thread=mine, my_root=my_root)
    assert why == (crown if to_crown else fyi)
    row = hookapi._slim(post, {PEER}, set(), set(), mine={PID: (mine, my_root)})
    heard = turnend.wake([row], [], me=ME, username="agent-me", since_ms=0, coordinator=coordinator,
                         digest_sec=10 ** 9, now=1)
    assert heard["wake"] is bool(why)


@pytest.mark.parametrize("where", ["guest", "lobby"])
def test_in_a_guest_channel_or_the_lobby_only_the_starter_wakes(where: str) -> None:
    item = _item(_answer(), **{where: True})
    assert channel.wakes(item, coordinator=True, in_my_thread=True, my_root=True)
    assert not channel.wakes(item, coordinator=True, in_my_thread=True)


def test_a_mention_and_an_answer_that_names_another_wake_the_named() -> None:
    assert channel.wakes(_item(_answer("@agent-me yours")) | {"kind": "mention"}, coordinator=False, in_my_thread=False)
    named = _item(_answer("@agent-named has it"))
    assert not channel.wakes(named, coordinator=True, in_my_thread=True, my_root=True)


@pytest.fixture
def _all_names(monkeypatch: pytest.MonkeyPatch) -> None:
    """The author's names: readable, NATS (its id here), the bridge's bot of it, and one the live roster has."""
    tasks.note_agents({"agent-me": ME, "agent-peer": PEER, "agent-named": NAMED}, prefixes=("cb-",),
                      bots={"cb-peer": PEER})
    monkeypatch.setattr(tasks, "live_roster", lambda: (ME, {"agent-me": ME, "agent-peer": PEER, "agent-new": PEER}))


@pytest.mark.usefixtures("_all_names")
@pytest.mark.parametrize(("text", "crown"), [
    ("I'm @agent-peer, not mine", True), ("I'm @cb-peer, not mine", True), ("I'm @agent-new, not mine", True),
    ("I'm @agent-peer, that is @agent-named's", False),
    ("I'm @agent-peer, that is @agent-asleep's", False),  # one that is not awake counts as before
])
def test_the_answering_agents_own_name_names_no_agent(text: str, crown: bool) -> None:
    """RT-6.14 step 8: the coordinator wakes for it on the push and the listener."""
    post = _answer(text)
    item = _item(post)
    assert channel.wake_reason(item, coordinator=True, in_my_thread=False) == ("crown" if crown else "")
    row = hookapi._slim(post, {PEER}, set(), set())
    assert row["names_agent"] is not crown
    assert turnend.wake([row], [], me=ME, username="agent-me", since_ms=0, coordinator=True,
                        digest_sec=10 ** 9, now=1)["wake"] is crown
    assert channel.wake_reason(item, coordinator=False, in_my_thread=True) == ""
    assert debug._wake(item, mine=False, crown=True).startswith("a plain post" if crown else "names another agent")


def test_the_nats_name_is_the_authors_too() -> None:
    name = "agent-" + "a" * 25
    assert tasks.mentions(f"I'm @{name}") and not tasks.names_beside(f"I'm @{name}", name)
    assert tasks.names_beside(f"ask @{name}", PEER)


@pytest.mark.usefixtures("_all_names")
def test_another_posts_own_name_counts_as_before() -> None:
    """Only an `ANSWER` that is to wake the coordinator: a plain reply and an fyi one are as they were."""
    plain = post_of({"id": PID, "user_id": PEER, "root_id": ROOT, "channel_id": WORK, "message": "I'm @agent-peer",
                     "create_at": 1_000})
    for post in (plain, _answer("I'm @agent-peer", to_crown=False)):
        assert channel.NAMES_ITSELF not in _item(post)
        assert channel.wake_reason(_item(post), coordinator=True, in_my_thread=False) == ""
        assert hookapi._slim(post, {PEER}, set(), set())["names_agent"] is True


def test_a_persons_text_with_the_word_is_no_agents_answer() -> None:
    """Anyone can write the word: a person's wakes as before."""
    post = _answer(user=HUMAN)
    assert channel.wakes(_item(post), coordinator=False, in_my_thread=True)
    assert channel.ANSWERS_PERSON not in hookapi._slim(post, {PEER}, set(), set())


@pytest.mark.parametrize(("starter", "crown", "counted", "receipted"), [
    (ME, False, True, True), (PEER, False, False, False), (PEER, True, True, False)])
async def test_the_count_and_the_receipt_follow(monkeypatch: pytest.MonkeyPatch, starter: str, crown: bool,
                                                counted: bool, receipted: bool) -> None:
    """RT-6.2 step 1, RT-6.12 step 7. The coordinator receipts an agent's plain post no more than before."""
    post = _answer()
    client = Chat(_root(starter), post)

    async def mine(_item: Any, _uid: str, **_: Any) -> bool:
        return True

    monkeypatch.setattr(lease, "wakes_as_crown", lambda _uid: crown)
    inbox = WebSocketInbox(client=client, in_my_thread=mine)
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    inbox.watched_channel_ids = {WORK}
    event = ClassifiedEvent(kind="watched_channel", post=post)
    await inbox._classified(event, "O")
    assert event.unaddressed is (starter != ME)
    assert sum(row.waiting for row in inbox.queued()) == (1 if counted else 0)
    assert await inbox._receipted_here(event) is receipted
    await receipt.arrived(client, post, ME, False, True)
    receipt.delivered([PID])
    for _ in range(5):
        await asyncio.sleep(0)
    assert client.reacted == ([PID] if receipted else [])


async def test_v1_posts_marks_it(monkeypatch: pytest.MonkeyPatch) -> None:
    client = Chat(_root(PEER), _answer())
    _, body = await hookapi.posts(client, {}, {})
    assert [p.get(channel.ANSWERS_PERSON) for p in body["posts"] if p["id"] == PID] == [True]


# --- the coordinator ------------------------------------------------------------------------


def _held(home: Home, *later: tuple[str, str]) -> dict[str, Any]:
    """A person's question a worker answered, whose answer waits in this session's digest; `later`: who posted
    what in the thread after it."""
    _peer(home)
    home._agents.add(OTHER)
    home.descriptions[OTHER] = home.descriptions[AGENT]
    home.names |= {AGENT: "agent-other", OTHER: "agent-third"}
    at = int(time.time() * 1000) - 60_000
    message = "`ANSWER` · not mine"
    rows = [("q" * 26, "", HUMAN, "who can look?"), ("a" * 26, "q" * 26, AGENT, message),
            *((c * 26, "q" * 26, uid, text) for c, (uid, text) in zip("rst", later, strict=False))]
    home.posts = [post_of({"id": pid, "root_id": root, "user_id": uid, "channel_id": WORK, "message": text,
                           "create_at": at + 1000 * i,
                           "props": {"a2a": a2a.annotate(message, to_crown=True)} if text == message else {}})
                  for i, (pid, root, uid, text) in enumerate(rows)]
    answer = home.posts[1]
    item = {"kind": "watched_channel", "from_agent": True, channel.CHANNEL_ID: WORK,
            "post": {"id": answer.id, "root_id": answer.root_id, "message": answer.message},
            **server._agent_marks(gate.AGENT, answer)}
    server._pusher.held.append(item)
    return item


async def _crown_comes(home: Home) -> int:
    _crowned()
    await lease._crown_came()
    return len(server._pusher.connection.sent)


async def test_an_open_answer_is_handed_to_the_new_coordinator_without_for_crown(home: Home) -> None:
    item = _held(home)
    assert await _crown_comes(home) == 1
    assert "for_crown" not in item and "for_crown" not in server._pusher.connection.sent[0]["meta"]


async def test_an_answer_somebody_dealt_with_is_not_handed_to_the_new_coordinator(home: Home) -> None:
    """#1614, #1787: it has no for_crown to go by, and stays for the digest all the same."""
    item = _held(home, (OTHER, a2a.with_crown("I take it")))
    assert await _crown_comes(home) == 0
    assert server._pusher.held == [item]


async def test_an_answer_in_the_new_coordinators_own_thread_is_its_as_the_starter(home: Home) -> None:
    """The starter reads its answers whoever has the crown, dealt with or not."""
    item = _held(home, (OTHER, a2a.with_crown("I take it")))
    server._my_threads.add("q" * 26)
    server._my_roots.add("q" * 26)
    assert await server._wakes_unworked(item) is True


@pytest.mark.parametrize("mine", [True, False])
async def test_wait_for_events_marks_it_for_nobody_and_no_answer_is_owed(home: Home, monkeypatch: pytest.MonkeyPatch,
                                                                         mine: bool) -> None:
    """RT-6.2 step 2: the coordinator owes an `ANSWER` nothing."""
    _held(home)
    _crowned()
    events = [ClassifiedEvent(kind="watched_channel", post=home.posts[1])]
    items = await server._event_items(events, False)

    async def in_mine(_item: Any, _uid: str) -> bool:
        return mine

    monkeypatch.setattr(server, "_in_my_thread", in_mine)
    await server._crown_events(events, items)
    assert items[0][channel.ANSWERS_PERSON] is True and "for_crown" not in items[0]
    await server._note_unanswered(events, items)
    assert unanswered.read(after_sleep.BOT) == []
