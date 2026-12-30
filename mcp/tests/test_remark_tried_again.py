"""RT-6.11 step 14, RT-6.65 step 4: a console remark whose hand-over fails is tried again as a person's event is, live
and from the backlog: it arrives exactly once and before what came after it. One that always fails is skipped and named,
nothing of it stays behind, and its ask lapses. A remark is never an answer; an ask lapses through it only when the
agent does not get to read it: while it waits over 30 s (RT-6.42 step 9a), or when its handover is given up."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import pytest
from test_ask_lapses import Session, heard, short
from test_asks_not_read import _unread
from test_backlog_tried_again import ALWAYS, SKIPPED, YES, _post, _tick, _words, fails
from test_console_answer import ASK_ID
from test_console_remark import TEXT, _body
from test_nats_port import ME
from test_natsbus import until

from choirbus import asks, backlog, events, lease, natsbus, websocket_inbox
from choirbus.model import Post
from choirbus.nats_port import person_id
from choirbus.questions import Question

__all__ = ["heard", "short"]  # the fixtures


async def _comes(s: Session, n: int) -> None:
    """dembaca's remark on the open ask as entry `n`, and a post of theirs right after it."""
    s.bus.on_remark = s.w.port._on_console_remark
    if s.lane is not None:
        s.lane.comes(n, _body(), kind=natsbus.REMARK_TOKEN)
    else:
        s._cseq += 1
        ns = int((time.time() - 9 * 60) * 1e9)
        await s.bus._on_person_deliver("home", f"bus.{natsbus.REMARK_TOKEN}.home.dembaca",
                                       f"$JS.ACK.BUS.{s.bus.name}_hu_home.1.{n}.{s._cseq}.{ns}.1", _body())
    await s.comes(n + 1, _post(mm="s"))


async def _first_try(s: Session, n: int) -> None:
    """The first try of entry `n` is over, whatever came of it."""
    if s.lane is None:
        await _tick(s.bus)
        return
    await until(lambda: "hu.home" in s.bus._live_tries and s.bus._live_tries["hu.home"].times > 0
                or s.bus._last_seq.get("hu.home", 0) >= n, what="the first try")


async def _arrives_once(s: Session, n: int) -> None:
    await s.passed(n + 1)
    items = await s.told()
    assert [i["kind"] for i in items] == ["remark", "mention"] and items[0]["post"]["message"] == TEXT, items
    assert [p.id for p in s.w.port.remarks_of(ASK_ID)] == [f"n1:home:{n}"]
    question = s.w.port.questions.of(ASK_ID)
    assert question is not None and question.remark == f"n1:home:{n}"
    assert backlog.load_marks(s.path).seq == {"home": n + 1}
    assert lease.backlog_notes() == [] and not asks.lapsed(ME, ASK_ID) and _words() == {"dembaca": YES}


def _of(n: int) -> Callable[..., bool]:
    """A call of the port that is about the remark `n`."""
    return lambda *a, **_kw: any(n in (getattr(x, "stream_seq", 0), x) or getattr(getattr(x, "post", None), "id", "")
                                 == f"n1:home:{n}" for x in a)


@pytest.mark.parametrize("point", ["_on_console_remark", "_pin", "_tell_person"])
async def test_a_remark_whose_hand_over_fails_once_arrives_exactly_once(heard: Session, point: str) -> None:
    port, n = heard.w.port, heard.first
    setattr(port, point, fails(getattr(port, point), 1, _of(n), after=point == "_pin"))
    await _comes(heard, n)
    await _first_try(heard, n)
    await _arrives_once(heard, n)


async def test_one_that_fails_after_it_was_queued_is_queued_once(heard: Session) -> None:
    port, n, queued = heard.w.port, heard.first, list[Any]()
    tell = port._tell
    port._tell = lambda item: (queued.append(item), tell(item))[1]  # type: ignore[method-assign]
    port._tell_person = fails(port._tell_person, 1, _of(n), after=True)  # type: ignore[method-assign]
    await _comes(heard, n)
    await _arrives_once(heard, n)
    assert len(queued) == 2


async def test_with_an_asks_file_that_can_be_read_only_at_a_later_try_it_arrives_exactly_once(
        heard: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    n = heard.first
    with monkeypatch.context() as m:
        _unread(m, ALWAYS)
        await _comes(heard, n)
        await _first_try(heard, n)
        assert heard.bus._last_seq.get("hu.home", 0) < n, "nobody knows yet whether it is on an open ask"
    await _arrives_once(heard, n)


@pytest.mark.parametrize("before", [None, Question("mallory", to_agent=True)], ids=["no post before", "a post before"])
async def test_one_that_always_fails_is_skipped_leaves_nothing_and_its_ask_lapses(heard: Session,
                                                                                 before: Question | None) -> None:
    """The agent's next reply in the thread answers whom it would have answered without the remark."""
    port, n = heard.w.port, heard.first
    if before is not None:
        port.questions.arrived(Post(id="r" * 26, channel_id="c", root_id=ASK_ID, user_id=person_id("mallory"),
                                    create_at=1, message="and mine?"), before)
    port._tell_person = fails(port._tell_person, ALWAYS, _of(n))  # type: ignore[method-assign]
    await _comes(heard, n)
    await heard.passed(n + 1)
    items = await heard.told()
    assert sorted(i["kind"] for i in items) == ["ask_lapsed", "mention"]
    assert [i["ask"] for i in items if i["kind"] == "ask_lapsed"] == [ASK_ID]
    assert port.remarks_of(ASK_ID) == [] and port.questions.of(ASK_ID) is before
    notes = lease.backlog_notes()
    assert len(notes) == 2 and f"your ask {ASK_ID} lapsed" in notes[0] and SKIPPED in notes[1], notes
    assert asks.lapsed(ME, ASK_ID) and asks.answered(ME, ASK_ID, chosen="yes") is None
    assert backlog.load_marks(heard.path).seq == {"home": n + 1}


# --- in the inbox -----------------------------------------------------------------------------------

@pytest.fixture
def soon(monkeypatch: pytest.MonkeyPatch) -> None:
    assert websocket_inbox.TRIES == 5
    monkeypatch.setattr(websocket_inbox, "TRY_AGAIN_SEC", 0.01)


def _event(mark: backlog.Pin | None = None) -> events.RemarkEvent:
    post = Post(id="n1:home:90", channel_id="c", root_id=ASK_ID, user_id=person_id("dembaca"), create_at=1, message=TEXT)
    return events.RemarkEvent(post, "c", mark=mark)


@pytest.mark.parametrize("point", ["_put", "_queue_now"])
@pytest.mark.parametrize("times", [1, 4])
async def test_one_the_inbox_fails_to_queue_is_tried_again_and_arrives_once(heard: Session, soon: None, point: str,
                                                                            times: int) -> None:
    ib, n = heard.w.inbox, heard.first
    setattr(ib, point, fails(getattr(ib, point), times, _of(n)))
    await _comes(heard, n)
    await _arrives_once(heard, n)


async def test_one_the_inbox_always_fails_to_queue_is_given_up_and_its_ask_lapses(heard: Session, soon: None) -> None:
    ib, n = heard.w.inbox, heard.first
    ib._put = fails(ib._put, ALWAYS, _of(n))  # type: ignore[method-assign]
    await _comes(heard, n)
    await heard.passed(n + 1)
    await until(lambda: asks.lapsed(ME, ASK_ID), what="the lapse")
    items = [*await heard.told(), *await heard.told()]
    assert sorted(i["kind"] for i in items) == ["ask_lapsed", "mention"], items
    assert asks.answered(ME, ASK_ID, chosen="yes") is None
    assert backlog.load_marks(heard.path).seq == {"home": n + 1}


async def test_one_cut_off_on_its_way_to_the_queue_keeps_its_place_and_is_taken_when_it_comes_again(
        heard: Session, soon: None) -> None:
    ib, let_go = heard.w.inbox, list[backlog.Pin]()

    class Owner:
        def _unpin(self, p: backlog.Pin) -> None:
            let_go.append(p)

    mark, real, begun = backlog.Pin(Owner(), "home", 90), ib._put, asyncio.Event()

    async def waits(_e: Any) -> None:
        begun.set()
        await asyncio.Event().wait()

    ib._put = waits  # type: ignore[method-assign]
    task = asyncio.create_task(ib._on_remark(_event(mark)))
    await begun.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    backlog.let_go(mark)
    assert let_go == [] and not asks.lapsed(ME, ASK_ID)
    ib._put = real  # type: ignore[method-assign]
    await ib._on_remark(_event(mark))
    assert [i["kind"] for i in await heard.told()] == ["remark"]
    assert let_go == [mark]


@pytest.mark.parametrize("first_fails", [False, True])
async def test_the_same_one_coming_meanwhile_arrives_once(heard: Session, monkeypatch: pytest.MonkeyPatch,
                                                          first_fails: bool) -> None:
    """While the first is on its way to the queue, or waits for its next try."""
    monkeypatch.setattr(websocket_inbox, "TRY_AGAIN_SEC", 0.1)
    ib, real, begun, go, calls = heard.w.inbox, heard.w.inbox._put, asyncio.Event(), asyncio.Event(), list[int]()

    async def slow(e: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            begun.set()
            if first_fails:
                raise KeyError("x")
            await go.wait()
        await real(e)

    ib._put = slow  # type: ignore[method-assign]
    task = asyncio.create_task(ib._on_remark(_event()))
    await begun.wait()
    await asyncio.sleep(0)
    await ib._on_remark(_event())
    go.set()
    await task
    assert [i["kind"] for i in await heard.told()] == ["remark"]
    assert not asks.lapsed(ME, ASK_ID)
