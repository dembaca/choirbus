"""RT-6.11 step 3, RT-6.65 step 4: a withdrawal whose hand-over fails in the inbox is tried again, and once it is given up
its ask lapses, so the answer it may end holds no more. What comes after it waits, and arrives."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from test_backlog_stuck import MESSAGE, SECRET
from test_backlog_tried_again import ALWAYS, YES, _post, _words, fails
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body, _comes

from choirbus import asklapse, asks, backlog, natsbus, websocket_inbox
from choirbus.natsbus import NatsBus


class Heard:
    """A session whose agent heard the yes of 60."""

    def __init__(self, w: World, bus: NatsBus, path: Path) -> None:
        self.w, self.bus, self.path = w, bus, path

    async def told(self, timeout: float = 0.3) -> list[dict[str, Any]]:
        got = await self.w.items(timeout=timeout)
        await self.w.inbox.ack([e for e, _i in got])
        assert MESSAGE not in json.dumps([i for _e, i in got])
        return [i for _e, i in got]

    def breaks(self, point: str, times: int, after: bool = False) -> None:
        setattr(self.w.inbox, point, _afails(getattr(self.w.inbox, point), times)
                if asyncio.iscoroutinefunction(getattr(self.w.inbox, point))
                else fails(getattr(self.w.inbox, point), times, after=after))


def _shut(_uid: str) -> None:
    raise PermissionError(13, "no")


def _afails(call: Any, times: int) -> Any:
    gate = fails(lambda *_a, **_kw: None, times)

    async def wrapped(*a: Any, **kw: Any) -> Any:
        gate()
        return await call(*a, **kw)
    return wrapped


@pytest.fixture
async def heard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncIterator[Heard]:
    monkeypatch.setattr(websocket_inbox, "TRY_AGAIN_SEC", 0.01, raising=False)
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    monkeypatch.setattr(asklapse, "inbox", lambda: w.inbox)
    await w.inbox.ensure_connected()
    bus.bears_on_ask, bus.lapse_ask = w.port._bears_on_ask, w.port._lapse_ask
    w.port.on_ask_lapsed = lambda: asklapse.tell(ME)
    h = Heard(w, bus, path)
    await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
    assert [i["answer"] for i in await h.told()] == [YES]
    yield h
    await w.inbox.close()


POINTS = ["_note_back", "_last_word", "_drop_unheard", "_gate_reaction"]


@pytest.mark.parametrize("point", POINTS)
async def test_a_withdrawal_that_fails_once_is_told_once_and_before_what_came_later(heard: Heard, point: str) -> None:
    heard.breaks(point, 1)
    await _comes(heard.w, heard.bus, 61, 2, _back_body(SEQ), 8)
    await _comes(heard.w, heard.bus, 62, 3, _post(), 7)
    got = [*await heard.told(), *await heard.told()]
    assert [i.get("withdrawn", False) for i in got] == [True, False] and got[1]["post"]["id"] == "p" * 26
    assert _words() == {"dembaca": asks.WITHDRAWN} and not asks.lapsed(ME, ASK_ID)
    assert backlog.load_marks(heard.path).seq == {"home": 62}


@pytest.mark.parametrize("point", POINTS)
async def test_the_ask_lapses_once_its_withdrawal_is_given_up(heard: Heard, point: str,
                                                              caplog: pytest.LogCaptureFixture) -> None:
    heard.breaks(point, ALWAYS)
    await _comes(heard.w, heard.bus, 61, 2, _back_body(SEQ), 8)
    await _comes(heard.w, heard.bus, 62, 3, _post(), 7)
    got = [*await heard.told(), *await heard.told()]
    assert sorted(i["kind"] for i in got) == ["ask_lapsed", "mention"]
    assert asks.lapsed(ME, ASK_ID) and backlog.load_marks(heard.path).seq == {"home": 62}
    assert "KeyError" in caplog.text and MESSAGE not in caplog.text and SECRET not in caplog.text


async def test_the_position_stays_before_it_while_the_lapse_is_not_written(heard: Heard,
                                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """The next process reads the withdrawal again."""
    monkeypatch.setattr(asks, "must_read", _shut)
    monkeypatch.setattr(natsbus, "BACKLOG_TICK_SEC", 0.01)
    monkeypatch.setattr(natsbus, "ASK_LAPSES_SEC", 0.1)
    await _comes(heard.w, heard.bus, 61, 2, _back_body(SEQ), 8)
    await _comes(heard.w, heard.bus, 62, 3, _post(), 7)
    got = [*await heard.told(), *await heard.told()]
    assert sorted(i["kind"] for i in got) == ["ask_lapsed", "mention"]
    assert asks.lapsed(ME, ASK_ID) or not asks.open_on(ME, ASK_ID, 0.0)
    assert backlog.load_marks(heard.path).seq == {"home": 60}
