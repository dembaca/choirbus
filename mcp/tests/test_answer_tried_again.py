"""RT-6.11 step 3, RT-6.65 step 4: a person's reaction or console answer whose hand-over fails in the inbox is tried again,
and once it is given up its ask lapses, so no answer it may have ended stands. A remark is dropped; the inbox reads on."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from test_asks_not_read import _unread
from test_backlog_stuck import MESSAGE
from test_backlog_tried_again import ALWAYS, YES, _post, _words, fails
from test_console_answer import ASK_ID, SEQ
from test_nats_port import ME
from test_two_people_marks import _reaction_body
from test_withdrawal_tried_again import Heard, heard  # noqa: F401 — the fixture
from test_withdrawn_marks import _back_body, _comes, _console, _go

from choirbus import asks, backlog, natsbus, websocket_inbox
from choirbus.events import ReactionEvent
from choirbus.model import Reaction

POINTS = ["_last_word", "_gate_reaction", "_put_reaction", "for_model"]
SAID = {"no": "no", "console no": "no", "one": "choice 1"}


def _body(h: Heard, what: str, seq: int = 61) -> Callable[[], Coroutine[Any, Any, None]]:
    """The person says `what` at `seq`; the console's card is read now."""
    n, minutes = seq - 59, 68 - seq
    if what == "console no":
        body = json.dumps(json.loads(_go(h.w)) | {"choice": "no"}).encode()
        return lambda: _console(h.w, h.bus, seq, n, body, minutes=minutes)
    body = _back_body(SEQ) if what == "back" else _reaction_body(
        SEQ, {"no": "-1", "yes": "white_check_mark"}.get(what, what))
    return lambda: _comes(h.w, h.bus, seq, n, body, minutes)


async def _says(h: Heard, what: str, seq: int = 61) -> None:
    await _body(h, what, seq)()


def _breaks(h: Heard, point: str, times: int) -> None:
    if point == "for_model":
        gate, real = fails(lambda: None, times), h.w.inbox._foreign.for_model

        async def for_model(*a: Any, **kw: Any) -> bool:
            gate()
            return await real(*a, **kw)
        h.w.inbox._foreign.for_model = for_model  # type: ignore[method-assign]
    else:
        h.breaks(point, times)


async def _later(h: Heard, seq: int = 62) -> list[dict[str, Any]]:
    """What the agent hears once a post has come after it all."""
    await _comes(h.w, h.bus, seq, seq - 59, _post(), 68 - seq)
    got: list[dict[str, Any]] = []
    for _ in range(10):
        got += await h.told()
        if any(i["kind"] == "mention" for i in got):
            return [*got, *await h.told()]
    return got


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("what", list(SAID))
async def test_an_answer_that_fails_once_is_told_once_and_before_what_came_later(
        heard: Heard, what: str, point: str) -> None:  # noqa: F811
    _breaks(heard, point, 1)
    await _says(heard, what)
    got = await _later(heard)
    assert [i["kind"] for i in got] == ["reaction", "mention"]
    assert _words() == {"dembaca": SAID[what]} and not asks.lapsed(ME, ASK_ID)
    assert backlog.load_marks(heard.path).seq == {"home": 62}


@pytest.mark.parametrize("point", POINTS)
@pytest.mark.parametrize("what", list(SAID))
async def test_the_ask_lapses_once_an_answer_is_given_up(heard: Heard, what: str, point: str,  # noqa: F811
                                                         caplog: pytest.LogCaptureFixture) -> None:
    _breaks(heard, point, ALWAYS)
    await _says(heard, what)
    got = await _later(heard)
    assert sorted(i["kind"] for i in got) == ["ask_lapsed", "mention"]
    assert asks.lapsed(ME, ASK_ID) and backlog.load_marks(heard.path).seq == {"home": 62}
    assert MESSAGE not in caplog.text


@pytest.mark.parametrize("what", [*SAID, "back"])
@pytest.mark.parametrize("again", [True, False])
async def test_an_answer_waits_for_an_asks_file_that_cannot_be_read(
        heard: Heard, monkeypatch: pytest.MonkeyPatch, what: str, again: bool) -> None:  # noqa: F811
    """On the people's lane; where it stays so, the ask lapses and the position stays before the answer."""
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.01)
    monkeypatch.setattr(natsbus, "ASK_LAPSES_SEC", 60.0 if again else 0.1)
    came = _body(heard, what)
    with monkeypatch.context() as m:
        _unread(m, 10 ** 6)
        lane = asyncio.ensure_future(came())
        await asyncio.wait({lane}, timeout=0.3)
        assert lane.done() is not again
    await asyncio.wait_for(lane, 5)
    got = await _later(heard)
    if again:
        assert [i["kind"] for i in got] == ["reaction", "mention"] and not asks.lapsed(ME, ASK_ID)
        assert _words() == {"dembaca": SAID.get(what, asks.WITHDRAWN)}
    else:
        assert "reaction" not in [i["kind"] for i in got] and asks.lapsed(ME, ASK_ID)
        assert backlog.load_marks(heard.path).seq == {"home": 60}


@pytest.mark.parametrize("withdrawn", [True, False])
@pytest.mark.parametrize("again", [True, False])
async def test_the_inbox_waits_for_an_asks_file_that_cannot_be_read(
        heard: Heard, monkeypatch: pytest.MonkeyPatch, withdrawn: bool, again: bool) -> None:  # noqa: F811
    monkeypatch.setattr(websocket_inbox, "TRIES", 10 ** 6 if again else 5)
    b = heard.bus.backlog
    assert b is not None
    event = ReactionEvent(Reaction("hu:dembaca", ASK_ID, "+1" if withdrawn else "-1", int(time.time() * 1000)), "c",
                          withdrawn=withdrawn, mark=b.pin("home", 61))
    with monkeypatch.context() as m:
        _unread(m, 10 ** 6)
        read = asyncio.ensure_future(heard.w.inbox._on_event(event))
        await asyncio.wait({read}, timeout=0.3)
        assert read.done() is not again
    await asyncio.wait_for(read, 5)
    assert asks.lapsed(ME, ASK_ID) is not again and event.mark.held is not again
    assert ("reaction" in [i["kind"] for i in await heard.told()]) is again


@pytest.mark.parametrize(("times", "told"), [(1, ["reaction", "mention"]), (ALWAYS, ["ask_lapsed", "mention"])])
async def test_a_yes_that_fails_is_tried_again_or_lapses(heard: Heard, times: int, told: list[str]) -> None:  # noqa: F811
    await _says(heard, "no")
    assert [i["answer"] for i in await heard.told()] == ["no"]
    _breaks(heard, "_gate_reaction", times)
    await _says(heard, "yes", 62)
    assert sorted(i["kind"] for i in await _later(heard, 63)) == sorted(told)
    assert asks.lapsed(ME, ASK_ID) is (times != 1)


async def test_a_remark_that_fails_is_dropped_and_the_inbox_reads_on(heard: Heard,  # noqa: F811
                                                                     caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)
    _breaks(heard, "_gate_reaction", ALWAYS)
    await _says(heard, "eyes")
    assert [i["kind"] for i in await _later(heard)] == ["mention"]
    assert _words() == {"dembaca": YES} and not asks.lapsed(ME, ASK_ID)
    assert "a remark was not handed on (KeyError)" in caplog.text and MESSAGE not in caplog.text


async def test_a_first_answer_that_fails_is_tried_again(heard: Heard, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """The person has no last word yet: it is told by its key."""
    heard.w.inbox._words.clear()
    monkeypatch.setattr(asks, "last_words", lambda *_a: {})
    _breaks(heard, "_gate_reaction", 1)
    await _says(heard, "no")
    assert [i["kind"] for i in await _later(heard)] == ["reaction", "mention"]


@pytest.mark.parametrize("what", ["no", "back"])
async def test_what_is_queued_already_is_not_tried_again(heard: Heard, what: str) -> None:  # noqa: F811
    heard.w.inbox.on_queue = fails(lambda: None, 1)
    await _says(heard, what)
    assert [i["kind"] for i in await _later(heard)] == ["reaction", "mention"]
    assert not asks.lapsed(ME, ASK_ID)


async def test_an_answer_taken_anew_by_the_gate_is_tried_again_too(heard: Heard) -> None:  # noqa: F811
    """RT-6.63 step 7: the store was busy at first."""
    kept: list[backlog.Retry] = []
    real = heard.w.inbox._foreign.for_model

    async def busy(ask: str, user: str, emoji: str, again: backlog.Retry, *, notice: bool = False) -> bool:
        kept.append(again)
        again.wait()
        return False

    heard.w.inbox._foreign.for_model = busy  # type: ignore[method-assign,assignment]
    await _says(heard, "no")
    assert await heard.told() == [] and len(kept) == 1
    heard.w.inbox._foreign.for_model = real  # type: ignore[method-assign]
    _breaks(heard, "_gate_reaction", 1)
    await kept[0]()
    assert [i["answer"] for i in await heard.told()] == ["no"]


async def test_the_reads_answers_are_tried_again_too(heard: Heard) -> None:  # noqa: F811
    """RT-6.2 step 1: the reactions the backfill reads after a reconnect."""
    found = Reaction("hu:dembaca", ASK_ID, "-1", 2 ** 41)

    async def reactions(_pid: str) -> list[Reaction]:
        return [found]

    heard.w.inbox.client.reactions = reactions  # type: ignore[method-assign,assignment]
    _breaks(heard, "_gate_reaction", 1)
    await heard.w.inbox._backfill()
    assert [i["answer"] for i in await heard.told()] == ["no"]
