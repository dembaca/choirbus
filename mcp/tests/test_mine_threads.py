"""RT-6.2 step 4, RT-6.14 step 8 (#1858): the threads the agent posted in are kept over a restart in
mine-<key>.env. It decides only about waking."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from choirbus import a2a, compose, hookapi, lease, ownpost, server, session_file, statuspost
from choirbus.mmjson import post_of
from choirbus.model import Post

from test_listener_opens_inbox import EMPTY, LONG_POLL, OTHER, UID, Fresh
import test_named_wake_queue as named

fresh, here, unreadable = named.fresh, named.here, named.unreadable
R = "r" * 26
RESULT = "RESULT the build is green"
WATCH = {a2a.watch_key(): "item", a2a.system_key(): True}


def restarted() -> None:
    ownpost._mine.clear()


def kept(uid: str = UID) -> list[str]:
    p = ownpost.mine_path(uid)
    return p.read_text().splitlines() if p.exists() else []


def post(pid: str, root: str = "", user: str = UID, **props: Any) -> Post:
    return Post(id=pid, user_id=user, channel_id="c", root_id=root, message="x", create_at=1, props=props)


async def test_a_result_wakes_the_starter_of_an_unread_thread_after_a_restart(fresh: Fresh, unreadable: None) -> None:
    ownpost.keep_thread(UID, R, True)
    restarted()
    named.arrive(fresh, RESULT, props=named.said(RESULT, "RESULT"))
    got = await fresh.woken(tries=2)
    assert (got["wake"], got["reason"]) == (True, "addressed"), got
    assert await fresh.wake(LONG_POLL) == got
    assert await named.pushes(fresh)


async def test_a_result_does_not_wake_who_only_wrote_in_an_unread_thread(fresh: Fresh, unreadable: None) -> None:
    ownpost.keep_thread(UID, R, False)
    restarted()
    named.arrive(fresh, RESULT, props=named.said(RESULT, "RESULT"))
    assert await fresh.woken(tries=2) == EMPTY
    assert not await named.pushes(fresh)


@pytest.mark.parametrize(("known", "wakes"), [(True, True), (False, False)])
async def test_for_a_question_having_written_there_is_enough(fresh: Fresh, unreadable: None,
                                                             known: bool, wakes: bool) -> None:
    """Judged without doubt (the re-check of held posts): only the file says the thread is this agent's."""
    if known:
        ownpost.keep_thread(UID, R, False)
    item = {"kind": "watched_channel", "post": {"id": named.PID, "root_id": R, "message": "who has the key?"}}
    assert await server._push_addressed(item, unsure=False) is wakes


async def test_a_blocked_post_still_wakes_who_is_only_known_to_have_written(fresh: Fresh, unreadable: None) -> None:
    """It may have started the thread before the file was kept."""
    ownpost.keep_thread(UID, R, False)
    item = {"kind": "watched_channel", "from_agent": True, "names_others": True, "starter_too": True,
            "post": {"id": named.PID, "root_id": R, "message": "BLOCKED @agent-named"}}
    assert await server._push_addressed(item)


async def test_the_file_lets_nothing_through(fresh: Fresh, unreadable: None) -> None:
    """The answer due (RT-6.2 step 2) still asks the thread itself."""
    ownpost.keep_thread(UID, R, True)
    item = {"post": {"id": named.PID, "root_id": R}}
    assert await server._in_my_thread(item, UID) is None
    assert not await server._due_in_thread(fresh.client, item, post(named.PID, R, user=OTHER), UID)


async def test_the_wait_for_events_marks_know_the_remembered_thread(fresh: Fresh, here: named.Here,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    async def not_read_as_mine(_item: Any, _uid: str) -> bool:
        return False

    monkeypatch.setattr(server, "_in_my_thread", not_read_as_mine)
    event = SimpleNamespace(post=post(named.PID, R, user=OTHER))
    item = {"kind": "watched_channel", "post": {"id": named.PID, "root_id": R, "message": "who has it?"}}
    await server._mark_returned(event, item, UID, lease.WAKE_CROWN, None)
    assert item["for_crown"]
    ownpost.keep_thread(UID, R, False)
    await server._mark_returned(event, item, UID, lease.WAKE_CROWN, None)
    assert "for_crown" not in item


async def listed(fresh: Fresh, pid: str) -> dict[str, Any]:
    """The post as /v1/posts hands it to the listener."""
    _code, body, *_ = await hookapi.posts(fresh.client, {"since": "1"}, {})
    [got] = [p for p in body["posts"] if p["id"] == pid]
    return got


@pytest.mark.parametrize(("started", "marks"), [(True, (True, True)), (False, (True, False)), (None, (False, False))])
async def test_the_listed_posts_carry_what_is_remembered(fresh: Fresh, unreadable: None,
                                                         monkeypatch: pytest.MonkeyPatch,
                                                         started: bool | None, marks: tuple[bool, bool]) -> None:
    async def lost(_client: Any, _root: str, _uid: str) -> None:
        return None

    monkeypatch.setattr(hookapi.gate, "in_thread", lost)
    if started is not None:
        ownpost.keep_thread(UID, R, started)
    named.arrive(fresh, RESULT, props=named.said(RESULT, "RESULT"))
    got = await listed(fresh, named.PID)
    assert (got["my_thread"], got["my_root"]) == marks


@pytest.mark.parametrize("started", [True, False])
async def test_a_remembered_thread_does_not_make_an_ack_answer_an_own_handover(
        fresh: Fresh, unreadable: None, monkeypatch: pytest.MonkeyPatch, started: bool) -> None:
    """RT-6.14 step 8: unread, the thread stays "not known" for an ACK, at the push and for the listener."""
    async def lost(_client: Any, _root: str, _uid: str) -> None:
        return None

    monkeypatch.setattr(hookapi.gate, "in_thread", lost)
    ownpost.keep_thread(UID, R, started)
    named.arrive(fresh, "ACK taken", props=named.said("ACK taken", "ACK"))
    assert (await listed(fresh, named.PID))["status"] == statuspost.ACK
    event = SimpleNamespace(post=post_of(fresh.client.posts[0]), channel_type="")
    monkeypatch.setattr(server, "_my_id", lambda _client: _done(UID))
    await server._ack_settled(event)
    assert event.status == statuspost.ACK


async def _done(value: str) -> str:
    return value


@pytest.mark.parametrize("path", ["push", "wait_for_events"])
async def test_a_thread_remembered_as_started_is_not_read(fresh: Fresh, here: named.Here,
                                                         monkeypatch: pytest.MonkeyPatch, path: str) -> None:
    reads: list[str] = []

    async def counted(item: Any, _uid: str) -> bool:
        reads.append(item["post"]["root_id"])
        return True

    monkeypatch.setattr(server, "_in_my_thread", counted)
    ownpost.keep_thread(UID, R, True)
    item = {"kind": "watched_channel", "post": {"id": named.PID, "root_id": R, "message": "who has it?"}}
    if path == "push":
        assert await server._push_addressed(item)
    else:
        event = SimpleNamespace(post=post(named.PID, R, user=OTHER))
        await server._mark_returned(event, item, UID, lease.WAKE_CROWN, None)
        assert "for_crown" not in item
    assert reads == []


async def test_an_own_post_is_remembered_as_started_or_written(fresh: Fresh) -> None:
    await compose._remember(fresh.client, UID, "c", post("p1"))
    await compose._remember(fresh.client, UID, "c", post("p2", "other"))
    assert kept() == ["p1 started", "other wrote"]
    await compose._remember(fresh.client, UID, "c", post("p3", "p1"))  # a later reply takes nothing back
    assert ownpost.remembered(UID, "p1") == ownpost.STARTED


async def test_a_post_of_the_watch_makes_no_thread_its_own(fresh: Fresh) -> None:
    await compose._remember(fresh.client, UID, "c", post("p1", **WATCH))
    assert kept() == []


def test_a_thread_read_that_shows_own_posts_is_remembered(fresh: Fresh, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_my_threads", set())
    monkeypatch.setattr(server, "_my_roots", set())
    monkeypatch.setattr(server, "_get_client", lambda: fresh.client)
    assert server._mine_in([post("s", user=UID)], "s", UID)
    assert server._mine_in([post("w", user=OTHER), post("p", "w")], "w", UID)
    assert server._mine_in([post("x", user=OTHER), post("q", "x", **WATCH)], "x", UID) is False
    assert kept() == ["s started", "w wrote"]


def test_it_is_written_only_when_something_changes_and_read_once(fresh: Fresh,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    writes: list[str] = []
    real = session_file.write_private

    def write(p: Any, text: str) -> None:
        writes.append(text)
        real(p, text)

    monkeypatch.setattr(session_file, "write_private", write)
    for started in (False, False, True, False, True):
        ownpost.keep_thread(UID, "a", started)
    assert writes == ["a wrote\n", "a started\n"]
    ownpost.mine_path(UID).write_text("b started\n")
    assert (ownpost.remembered(UID, "a"), ownpost.remembered(UID, "b")) == (ownpost.STARTED, "")


def test_the_200_most_recently_used_are_kept(fresh: Fresh) -> None:
    for n in range(ownpost.MINE_MAX):
        ownpost.keep_thread(UID, f"t{n}", False)
    assert ownpost.remembered(UID, "t0")  # used: now the newest
    ownpost.keep_thread(UID, "new", False)
    assert len(kept()) == ownpost.MINE_MAX
    assert ownpost.remembered(UID, "t0") and not ownpost.remembered(UID, "t1")


def test_the_hello_thread_of_the_record_is_known_from_the_start(fresh: Fresh) -> None:
    session_file.write_private(ownpost.path(UID), "CHANNEL=c\nHELLO=hello1\n")
    restarted()
    assert ownpost.remembered(UID, "hello1") == ownpost.STARTED


def test_a_new_hello_does_not_hide_the_one_before(fresh: Fresh) -> None:
    session_file.write_private(ownpost.path(UID), "CHANNEL=c\nHELLO=hello1\n")
    restarted()
    ownpost.keep_own(UID, post("hello2"))
    assert kept() == ["hello1 started", "hello2 started"]


def test_forgetting_the_bot_forgets_its_threads(fresh: Fresh) -> None:
    ownpost.keep_thread(UID, "a", True)
    ownpost.remove(UID)
    assert not ownpost.mine_path(UID).exists() and ownpost.remembered(UID, "a") == ""
