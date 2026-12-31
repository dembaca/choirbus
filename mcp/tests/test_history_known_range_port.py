"""#1861, RT-6.14 step 3 (RT-6.42 step 11): the task window's known range in `NatsPort`, with a
fake bridge on a real nats-server (CB_TEST_NATS=1, the rig of test_natsbus.py).

The cached raws are mapped and judged again at every call (a record that ran out between two
calls approves nothing on the second); a person's reaction that comes live reads its post's
thread again at the next call; a reconnect, a lost channel and a closed home drop the range;
`posts_after_reach` says how far that very read reached, and `coordinator("tasks")` and the stall check
follow it (test_stall.py, test_history_known_range.py for the walk itself).
"""

import asyncio
import contextlib
from typing import Any

import pytest
from fakes import WORK
from test_natsbus import Rig

from choirbus import natsbus
from choirbus.natsbus import PersonEvent, PersonMessage
from bridge_rig import ALICE, Bridge, HOME, _account, _now, _post, _result, _setup

NEW = "n" * 26
OLD = "o" * 26
TOUCH = "x" * 26


def _two_pages(new: dict[str, Any], old: dict[str, Any]) -> Any:
    def answer(payload: dict[str, Any]) -> Any:
        if "thread" in payload:
            return _result([old], thread=payload["thread"])
        if payload.get("before") == NEW:
            return _result([old])
        out = _result([new], more=True)
        out["before"] = NEW
        return out
    return answer


async def test_a_record_that_ran_out_between_two_calls_approves_nothing_on_the_second(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861: nothing judged is cached: the second call reads one page and takes the older post
    from the range, judged again by its record, which ran out meanwhile."""
    port, _inner = await _setup(rig, monkeypatch)
    monkeypatch.setattr(port, "_piece4", lambda: False)  # the record decides, not the trusted anchor alone
    now = _now()
    record = _account("trusted", ALICE, approver=True, name="Tina", iat=now, exp=now + 2)
    new = _post(NEW, anchor="", create_at=now * 1000 - 1000)
    old = _post(OLD, anchor="trusted", account=record, create_at=now * 1000 - 5000)
    try:
        async with Bridge(rig, _two_pages(new, old)) as fake:
            first, reach = await port.posts_after_reach(0, channel_id=WORK)
            assert {p.id for p in first} >= {NEW, OLD} and len(fake.asked) == 2
            assert ("post", OLD) not in await port.unapproved(first)
            assert reach is not None and reach.ended == "done" and reach.note() is None
            await asyncio.sleep(2.2)  # the record's exp passes
            second = await port.posts_after(0, channel_id=WORK)
            assert len(fake.asked) == 3 and fake.asked[2].get("before", "") == ""  # the newest page only
            assert OLD in {p.id for p in second}
            assert ("post", OLD) in await port.unapproved(second)
    finally:
        await port.stop()


async def test_a_live_reaction_reads_its_posts_thread_again(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861: a person's reaction that comes live on a post of the range marks it; the next call
    reads that post's thread (one request) instead of the whole window."""
    port, _inner = await _setup(rig, monkeypatch)
    now = _now()
    new = _post(NEW, anchor="", create_at=now * 1000 - 1000)
    old = _post(TOUCH, anchor="", create_at=now * 1000 - 5000)
    try:
        async with Bridge(rig, _two_pages(new, old)) as fake:
            await port.posts_after(0, channel_id=WORK)
            ev = PersonEvent(where=HOME, anchor="trusted", stream_seq=1, time=float(now),
                             message=PersonMessage(kind="reaction", mm=TOUCH, name="Tina", emoji="eyes"))
            with contextlib.suppress(Exception):  # what follows the mark is not this test's
                port._on_person_reaction(ev, WORK)
            await port.posts_after(0, channel_id=WORK)
            assert [q.get("thread", "") for q in fake.asked[2:]] == ["", TOUCH]
    finally:
        await port.stop()


async def test_a_reconnect_a_lost_channel_and_a_closed_home_drop_the_range(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861: after each the next call walks the whole window again."""
    port, _inner = await _setup(rig, monkeypatch)
    now = _now()
    new = _post(NEW, anchor="", create_at=now * 1000 - 1000)
    old = _post(OLD, anchor="", create_at=now * 1000 - 5000)

    async def home_closed() -> str:
        return natsbus.HOME_CLOSED

    drops = (
        lambda: port._on_synced(),  # the presence replay read again after a reconnect
        lambda: port._others_changed({HOME: WORK}, {}),  # the channel went
        None,  # the home closed (last: its stand-in stays)
    )
    try:
        async with Bridge(rig, _two_pages(new, old)) as fake:
            for drop in drops:
                await port.posts_after(0, channel_id=WORK)
                asked = len(fake.asked)
                await port.posts_after(0, channel_id=WORK)
                assert len(fake.asked) == asked + 1  # the range holds: one page
                if drop is None:
                    port._home_was = natsbus.HOME_GRANTED
                    monkeypatch.setattr(port, "_home_worked_off", home_closed)
                    await port._home_moved()
                else:
                    drop()
                assert port._known.fresh(HOME) is None
                await port.posts_after(0, channel_id=WORK)
                assert len(fake.asked) == asked + 3  # the whole window again
    finally:
        await port.stop()


async def test_a_failed_page_keeps_what_was_read_and_says_partial(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861: before, any failed page read nothing and the caller was not told; now the first
    page stands and `posts_after_reach` says partial with its reason."""
    port, _inner = await _setup(rig, monkeypatch)
    now = _now()
    new = _post(NEW, anchor="", create_at=now * 1000 - 1000)

    def answer(payload: dict[str, Any]) -> Any:
        if payload.get("before") == NEW:
            return "mattermost: 502 bad gateway"  # a failure (a `busy` is asked again since #1862)
        out = _result([new], more=True)
        out["before"] = NEW
        return out

    try:
        async with Bridge(rig, answer):
            got, reach = await port.posts_after_reach(0, channel_id=WORK)
            assert NEW in {p.id for p in got}
            assert reach is not None and reach.partial and "502" in reach.reason
            assert reach.back_to_ms == now * 1000 - 1000
            note = reach.note()
            assert note is not None and note["kind"] == "partial"
    finally:
        await port.stop()


async def test_two_callers_at_once_each_get_their_own_reach(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861 (a review's probe): A's walk fails at its second page; B came while it ran, so it reads
    again afterwards and gets the whole window. A's answer still says partial: the reach comes with
    the posts of the same read, never from the channel's last one."""
    port, _inner = await _setup(rig, monkeypatch)
    now = _now()
    new = _post(NEW, anchor="", create_at=now * 1000 - 1000)
    old = _post(OLD, anchor="", create_at=now * 1000 - 5000)
    fails = [1]

    def answer(payload: dict[str, Any]) -> Any:
        if payload.get("before") == NEW:
            if fails:
                fails.pop()
                return "mattermost: 502 bad gateway"  # a failure (a `busy` is asked again since #1862)
            return _result([old])
        out = _result([new], more=True)
        out["before"] = NEW
        return out

    out: dict[str, Any] = {}

    async def caller(name: str) -> None:
        got, reach = await port.posts_after_reach(0, channel_id=WORK)
        out[name] = ({p.id for p in got}, reach)

    try:
        async with Bridge(rig, answer):
            first = asyncio.create_task(caller("A"))
            await asyncio.sleep(0)
            await asyncio.gather(first, caller("B"))
        assert OLD not in out["A"][0] and out["A"][1].partial
        assert OLD in out["B"][0] and not out["B"][1].partial
    finally:
        await port.stop()


async def test_a_marked_post_deleted_meanwhile_is_read_anew(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1861, RT-6.42 step 11 (a review's probe): the bridge answers a deleted post's thread with an error
    ("the thread is not in ~home"), never with an empty thread. The marked post then counts as missing,
    the range is read anew, and the deleted post is gone at the next call, without `partial`."""
    port, _inner = await _setup(rig, monkeypatch)
    now = _now()
    new = _post(NEW, anchor="", create_at=now * 1000 - 1000)
    old = _post(OLD, anchor="", create_at=now * 1000 - 5000)
    gone = [False]

    def answer(payload: dict[str, Any]) -> Any:
        if "thread" in payload:
            return "the thread is not in ~home"
        if payload.get("before") == NEW:
            return _result([] if gone[0] else [old])
        out = _result([new], more=True)
        out["before"] = NEW
        return out

    try:
        async with Bridge(rig, answer):
            first, _reach = await port.posts_after_reach(0, channel_id=WORK)
            assert OLD in {p.id for p in first}
            gone[0] = True
            port._known.touched(HOME, OLD)
            got, reach = await port.posts_after_reach(0, channel_id=WORK)
            assert OLD not in {p.id for p in got}
            assert reach is None or not reach.partial
            assert OLD not in port._known.marks(HOME)
    finally:
        await port.stop()
