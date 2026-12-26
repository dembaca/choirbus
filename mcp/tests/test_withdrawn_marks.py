"""RT-6.65 step 5 with RT-6.11 step 3 (#1660): an answer that leaves the session's hands because its person took it
back, and the withdrawal itself, hold the durable people position no longer than any event handed over or dropped."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from test_console_answer import SEQ, World
from test_nats_port import ME
from test_two_people_marks import _reaction_body, _wired

from choirbus import asks, backlog
from choirbus.natsbus import NatsBus


def _back_body(ref: int, emoji: str = "+1") -> bytes:
    return json.dumps(json.loads(_reaction_body(ref, emoji)) | {"kind": "unreaction"}).encode()


async def _comes(w: World, bus: NatsBus, sseq: int, cseq: int, body: bytes, minutes: int,
                 pending: int = 0) -> None:
    """A person's event of home at the stream's time `minutes` ago, `pending` more behind it, read by the inbox."""
    ns = int((time.time() - minutes * 60) * 1e9)
    reply = f"$JS.ACK.BUS.{bus.name}_hu_home.1.{sseq}.{cseq}.{ns}.{pending}"
    await bus._on_person_deliver("home", "bus.hu.home.dembaca", reply, body)
    await asyncio.sleep(0.05)


async def test_an_answer_that_goes_with_its_withdrawal_holds_no_position(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
        assert backlog.load_marks(path).seq.get("home", 0) < 60  # it waits in the queue
        await _comes(w, bus, 61, 2, _back_body(SEQ), 8)
        assert await w.inbox.take(timeout_sec=0.2) == []
        assert backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w.inbox.close()


async def test_a_withdrawal_holds_the_position_until_it_is_handed_over(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
        await w.inbox.ack(await w.inbox.take(timeout_sec=1))
        assert backlog.load_marks(path).seq == {"home": 60}
        await _comes(w, bus, 61, 2, _back_body(SEQ), 8)
        assert backlog.load_marks(path).seq == {"home": 60}
        events = await w.inbox.take(timeout_sec=1)
        assert [(e.raw or {}).get("withdrawn") for e in events] == [True]
        await w.inbox.ack(events)
        assert backlog.load_marks(path).seq == {"home": 61}
    finally:
        await w.inbox.close()


async def test_an_answer_given_back_after_its_withdrawal_holds_no_position(monkeypatch: pytest.MonkeyPatch,
                                                                           tmp_path: Path) -> None:
    """The push of the 👍 fails after the agent heard the withdrawal: dropped in `nack`, and the position moves on."""
    path = tmp_path / "m.json"
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 9)
        yes = await w.inbox.take(timeout_sec=1)
        await _comes(w, bus, 61, 2, _back_body(SEQ), 8)
        back = await w.inbox.take(timeout_sec=1)
        assert len(yes) == len(back) == 1
        await w.inbox.ack(back)
        assert backlog.load_marks(path).seq.get("home", 0) < 60
        w.inbox.nack(yes)
        assert await w.inbox.take(timeout_sec=0.2) == []
        assert backlog.load_marks(path).seq == {"home": 61}
        assert {x.answer for x in asks.last_words(ME).values()} == {asks.WITHDRAWN}
    finally:
        await w.inbox.close()
