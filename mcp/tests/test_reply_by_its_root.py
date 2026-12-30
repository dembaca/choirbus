"""RT-6.65 steps 4 and 8: a reply that knows its thread only by the Mattermost root and does not name the agent, from a
backlog that is not whole. Its thread is read, within the limits of the reads; in the thread of an open ask of the
session's it comes `stale` and its ask lapses as by a reply that names the ask, in any other it does not come."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from test_backlog_tried_again import _tick
from test_console_answer import ASK_ID, SEQ
from test_nats_port import ME
from test_reply_unsure import READ_BACK, Begin, _items, _stale, begin  # noqa: F401 — the fixture

from choirbus import asks, comeback

ROOT = "r" * 26


async def _by_root(s: Any, monkeypatch: pytest.MonkeyPatch, thread: comeback.Thread, root: int | None = None) -> list[str]:
    """The reply 61, through the bus and the port: what is read for it."""
    read: list[str] = []

    async def back(_ch: str, mm_root: str) -> comeback.Thread:
        read.append(mm_root)
        if thread.what == comeback.UNREAD:
            raise OSError
        return thread

    monkeypatch.setattr(s.w.port, "_back_thread", back)
    s.w.fake.lapses_unsure, s.bus.on_people_off = s.bus.lapses_unsure, s.w.port._on_people_off
    body = {"v": 1, "kind": "post", "text": "stop", "name": "dembaca", "mm": "s" * 26, "mm_root": ROOT}
    ns = int((time.time() - READ_BACK * 60) * 1e9)
    reply = f"$JS.ACK.BUS.{s.bus.name}_hu_home.1.61.1.{ns}.1"
    await s.bus._on_person_deliver("home", "bus.hu.home.dembaca", reply,
                                   json.dumps(body | ({} if root is None else {"root": root})).encode())
    assert await _tick(s.bus)
    await asyncio.sleep(0.05)
    return read


async def test_in_the_thread_of_an_open_ask_it_comes_stale_and_the_ask_lapses(begin: Begin,  # noqa: F811
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    s = await begin(["+1"])
    assert await _by_root(s, monkeypatch, comeback.Thread(comeback.OPEN_ASK, ASK_ID)) == [ROOT]
    lapsed, reply = await _items(s)
    assert lapsed["kind"] == "ask_lapsed" and _stale(reply) and asks.lapsed(ME, ASK_ID)


@pytest.mark.parametrize("what", [comeback.MINE, comeback.CLOSED_ASK, comeback.NOT_MINE, comeback.UNREAD])
async def test_in_any_other_thread_or_one_not_read_it_does_not_come(begin: Begin, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                                    what: str) -> None:
    s = await begin(["+1"])
    assert await _by_root(s, monkeypatch, comeback.Thread(what)) == [ROOT]
    assert await _items(s) == [] and not asks.lapsed(ME, ASK_ID)


async def test_no_thread_is_read_without_an_open_ask_in_the_channel(begin: Begin,  # noqa: F811
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    s = await begin(["+1"])
    asks.resolve(ME, ASK_ID)
    assert await _by_root(s, monkeypatch, comeback.Thread(comeback.NOT_MINE)) == []
    assert await _items(s) == []


async def test_nor_for_a_reply_that_names_the_post_it_hangs_under(begin: Begin,  # noqa: F811
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    s = await begin(["+1"])
    assert await _by_root(s, monkeypatch, comeback.Thread(comeback.NOT_MINE), root=SEQ + 7) == []
    assert await _items(s) == [] and not asks.lapsed(ME, ASK_ID)


async def test_past_the_limit_of_the_reads_it_does_not_come_and_the_others_are_read_first() -> None:
    read: list[str] = []

    async def reads(_ch: str, root: str) -> comeback.Thread:
        read.append(root)
        return comeback.Thread(comeback.OPEN_ASK, ASK_ID)

    plain = [comeback.Entry(f"p{n}", float(n), False, cut=True, reply=True, mm_root=f"p{n}") for n in range(3)]
    named = comeback.Entry("named", 99.0, True, cut=True, reply=True, mm_root="named")
    got = await comeback.judge([*plain, named], comeback.Reads(reads, roots=2))
    assert read == ["named", "p0"]
    assert [got[p].keep for p in ("named", "p0", "p1", "p2")] == [True, True, False, False]
