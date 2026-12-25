"""#1614 (RT-6.6 step 5): a person's post an agent has dealt with is not handed on as for_crown,
held for the digest, returned by wait_for_events or asked for by the background listener."""

import dataclasses
import time

import pytest
import test_crown_after_sleep as after_sleep
from fakes import WORK
from test_crown_after_sleep import AGENT, HUMAN, P1, Home, _crowned, _human_post, _item, _peer

from choirbus import a2a, channel, hookapi, lease, server
from choirbus.mmjson import post_of
from choirbus.model import Reaction
from choirbus.websocket_inbox import ClassifiedEvent


home = after_sleep.home  # the fixture: a home whose crown has lapsed


@pytest.fixture(autouse=True)
def _nothing_dealt_with_yet(monkeypatch):
    monkeypatch.setattr(hookapi, "_dealt", {})  # these tests reuse post ids


def _worker(home: Home) -> None:
    """AGENT as a reachable peer of the home, known by its agent name."""
    _peer(home)
    home.names[AGENT] = "agent-other"


def _in_thread(home: Home, uid: str, message: str, after: int = 1000) -> None:
    at = home.posts[-1].create_at + after
    home.posts.append(post_of({"id": "r" * 26, "root_id": P1, "user_id": uid, "channel_id": WORK,
                               "message": message, "create_at": at}))


async def _recheck(home: Home) -> int:
    """The held person's post, looked at again as the crown comes: the pushes it made."""
    item = _item("deploy now?")
    server._pusher.held.append(item)
    _crowned()
    await lease._crown_came()
    assert server._pusher.held == ([] if server._pusher.connection.sent else [item])  # nothing is lost
    return len(server._pusher.connection.sent)


async def test_a_post_an_agent_answered_is_not_handed_to_the_new_holder(home):
    """RT-6.6 step 5, #1614: what a holder has answered in the thread (a reply under its crown)
    stays for the digest when the crown moves."""
    _worker(home)
    _human_post(home)
    _in_thread(home, AGENT, a2a.with_crown("deploying"))
    assert await _recheck(home) == 0


async def test_a_post_an_agent_ticked_off_is_not_handed_to_the_new_holder(home):
    _worker(home)
    _human_post(home)
    home.reacts[P1] = [Reaction(user_id=AGENT, post_id=P1, emoji_name="white_check_mark")]
    home.posts = [dataclasses.replace(home.posts[0], reactions=tuple(home.reacts[P1]))]
    assert await _recheck(home) == 0


@pytest.mark.parametrize("case", ["seen", "the author's own follow-up", "a person's reply", "no thread read"])
async def test_a_post_nobody_is_known_to_have_worked_on_is_handed_over(home, monkeypatch, case):
    """#1614: in doubt once too often. A 👀 says the post arrived, not that it was dealt with."""
    _worker(home)
    _human_post(home)
    if case == "seen":
        home.posts = [dataclasses.replace(
            home.posts[0], reactions=(Reaction(user_id=AGENT, post_id=P1, emoji_name="eyes"),))]
    elif case == "the author's own follow-up":
        _in_thread(home, HUMAN, "please")
    elif case == "a person's reply":
        _in_thread(home, "z" * 26, "me too")
    else:
        async def broken(post_id):
            raise RuntimeError("bus not reachable")

        _in_thread(home, AGENT, a2a.with_crown("deploying"))
        monkeypatch.setattr(home, "thread", broken)
    assert await _recheck(home) == 1


@pytest.mark.parametrize("reply", ["`PROGRESS` half done", "one risk: the lab is not backed up"])
async def test_a_reply_without_the_crown_does_not_count_as_dealt_with(home, reply):
    """#1614: a member's status line or remark under a person's post answers nothing."""
    _worker(home)
    _human_post(home)
    _in_thread(home, AGENT, reply)
    assert await _recheck(home) == 1


async def test_a_reply_under_a_longer_thread_counts_only_after_the_person_s_latest_post(home):
    """#1614: the holder's earlier reply does not cover what the person wrote after it."""
    _worker(home)
    _human_post(home)
    first = home.posts[0]
    home.posts = [post_of({"id": "q" * 26, "user_id": HUMAN, "channel_id": WORK, "message": "status?",
                           "create_at": first.create_at - 2000}),
                  post_of({"id": "s" * 26, "root_id": "q" * 26, "user_id": AGENT, "channel_id": WORK,
                           "message": a2a.with_crown("green"), "create_at": first.create_at - 1000}),
                  dataclasses.replace(first, root_id="q" * 26)]
    home.posts.append(post_of({"id": "t" * 26, "root_id": "q" * 26, "user_id": AGENT, "channel_id": WORK,
                               "message": "`PROGRESS` deploying", "create_at": first.create_at + 1000}))
    item = _item("deploy now?")
    item["post"]["root_id"] = "q" * 26
    assert not await server._worked_on(item)


def _answered(home: Home, reply: str) -> list[ClassifiedEvent]:
    _worker(home)
    _human_post(home)
    _in_thread(home, AGENT, reply)
    _crowned()
    return [ClassifiedEvent(kind="watched_channel", post=home.posts[0])]


@pytest.mark.parametrize("reply,marked", [(a2a.with_crown("deploying"), False), ("`PROGRESS` half done", True)])
async def test_wait_for_events_hands_over_a_dealt_with_post_without_for_crown(home, reply, marked):
    """#1614: the listener's sessions read by wait_for_events; the post still comes, unmarked."""
    events = _answered(home, reply)
    items = await server._event_items(events, False)
    await server._crown_events(events, items)
    assert [i["post"]["id"] for i in items] == [P1]
    assert bool(items[0].get("for_crown")) is marked


@pytest.mark.parametrize("emoji,wakes", [("white_check_mark", False), ("eyes", True)])
async def test_a_dealt_with_post_wakes_no_listener_but_stays_for_its_digest(home, monkeypatch, emoji, wakes):
    """RT-6.2 step 4, #1614: GET /v1/wake, the background listener's question."""
    _worker(home)
    _human_post(home)
    home.posts = [dataclasses.replace(
        home.posts[0], reactions=(Reaction(user_id=AGENT, post_id=P1, emoji_name=emoji),))]
    _crowned()

    async def last(*_args):
        return 1, "`IDLE`", 1

    monkeypatch.setattr(hookapi, "_last", last)
    monkeypatch.setattr(hookapi, "_listens", lambda *_args: True)
    now = int(time.time())
    query = {"since": "0", "until": str(now + 60)}
    _, got = await hookapi.wake(home, query, {})
    assert (got["reason"] == "addressed") is wakes
    monkeypatch.setattr(channel, "digest_sec", lambda: 0.0)
    _, got = await hookapi.wake(home, query, {})
    assert got["wake"]  # never lost: the digest still counts it


@pytest.mark.parametrize("raw", [False, True])
async def test_wait_for_events_takes_every_kind_of_item(home, raw):
    """#1614: the marks are read for items of every kind and form, with and without a post id."""
    _worker(home)
    _human_post(home)
    _crowned()
    kinds = ["watched_channel", "mention", "dm", "reaction", "stall", "crown_moved"]
    events = [ClassifiedEvent(kind=k, post=home.posts[0]) for k in kinds]
    items = await server._event_items(events, raw)
    items += [{"kind": "catching_up", "count": 0}, {"kind": "more_pending", "count": 2}, {"kind": "digest"}]
    await server._crown_events(events, items)
    assert items[0]["for_crown"] is True
    assert not any("for_crown" in i for i in items[1:])
    for item in items:
        assert not await server._worked_on(item)


@pytest.fixture
def listener(home, monkeypatch):
    """GET /v1/wake twice for the holder, and the thread reads it made."""
    async def last(*_args):
        return 1, "`IDLE`", 1

    monkeypatch.setattr(hookapi, "_last", last)
    monkeypatch.setattr(hookapi, "_listens", lambda *_args: True)
    reads: list[str] = []
    real = home.thread

    async def thread(post_id):
        reads.append(post_id)
        return await real(post_id)

    monkeypatch.setattr(home, "thread", thread)
    _worker(home)
    _crowned()

    async def twice() -> list[str]:
        query = {"since": "0", "until": str(int(time.time()) + 60)}
        for _ in range(2):
            await hookapi.wake(home, query, {})
        return reads

    return twice


async def test_the_listener_reads_a_dealt_with_post_s_thread_once(home, listener):
    """#1614: what was once dealt with is remembered; the listener asks every few seconds."""
    _human_post(home)
    home.posts = [dataclasses.replace(
        home.posts[0], reactions=(Reaction(user_id=AGENT, post_id=P1, emoji_name="white_check_mark"),))]
    assert await listener() == [P1]


@pytest.mark.parametrize("message,intent", [("@agent-other please", ""), ("`PROGRESS` half done", "fyi")])
async def test_the_listener_reads_no_thread_for_a_post_that_would_not_wake_as_addressed(
        home, listener, message, intent):
    """#1614: one that names an agent, or an agent's fyi status, never wakes by the plain rule."""
    home.posts = [post_of({"id": P1, "user_id": AGENT, "channel_id": WORK, "message": message,
                           "create_at": int(time.time() * 1000),
                           "props": {"a2a": {"intent": intent}} if intent else {}})]
    assert await listener() == []
