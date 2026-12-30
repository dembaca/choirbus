"""#1547, RT-6.43 step 5: at a clean bye the host's ask record keeps its own open asks under 24 h
for the console, in the live record's format; the empty ask state record stays. Answers to them
are read back by the next session (RT-6.65)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

from choirbus import askstate, asks, login_notice, server, stats, takenback
from choirbus.natsbus import ASK_VALID_SEC, OpenAsk, decode_ask_record, encode_ask_record
from test_console_records import UID, _bus_with_capture, _Nc

NOW = 1764061800


def _stopped(bye: list[OpenAsk] | None) -> list[tuple[str, bytes]]:
    """What a bus with a live ask and the given asks for its bye sends at its stop."""
    bus, _ = _bus_with_capture()
    nc = _Nc()
    bus._nc, bus._connected = nc, True  # type: ignore[assignment]
    bus.ask_source = lambda: [OpenAsk("n1:home:7", "approval", "dembaca", "live", NOW - 60)]
    if bye is not None:
        bus.bye_ask_source = lambda: bye
    asyncio.run(bus.stop())
    return nc.sent


def test_at_a_clean_bye_the_record_holds_the_asks_kept_for_the_console() -> None:
    """The record has the live record's format and exp (an older console decodes it), the asked
    human mapped to the anchor; then the empty ask state record and the presence's bye."""
    kept = [OpenAsk("n1:home:7", "approval", "carol", "Merge PR 118?", NOW - 60,
                    decision="Merge PR 118 into main", answers=("go", "no-go"))]
    sent = _stopped(kept)
    subjects = [s for s, _ in sent]
    assert subjects[0].startswith("presence.ask.home.") and subjects[1].startswith("presence.askstate.home.")
    assert json.loads(sent[2][1])["status"] == "bye"
    rec = decode_ask_record(sent[0][1], home="home")
    assert [(a.mm, a.human, a.decision, a.answers) for a in rec.asks] == [
        ("n1:home:7", "carol~x", "Merge PR 118 into main", ("go", "no-go"))]
    assert rec.exp == rec.iat + ASK_VALID_SEC  # what the decoder demands of every record
    expected = encode_ask_record([OpenAsk(**{**kept[0].__dict__, "human": "carol~x"})], rec.iat, home="home")
    assert sent[0][1] == expected  # the live record's format, byte for byte
    assert askstate.decode(sent[1][1], "home")[0] == []  # the empty state record stays


def test_a_bye_without_kept_asks_or_a_failing_source_sends_the_empty_list() -> None:
    assert decode_ask_record(_stopped([])[0][1], home="home").asks == ()
    assert decode_ask_record(_stopped(None)[0][1], home="home").asks == ()

    def broken() -> list[OpenAsk]:
        raise OSError("the asks file")
    bus, _ = _bus_with_capture()
    nc = _Nc()
    bus._nc, bus._connected = nc, True  # type: ignore[assignment]
    bus.ask_source = lambda: []
    bus.bye_ask_source = broken
    asyncio.run(bus.stop())
    assert decode_ask_record(nc.sent[0][1], home="home").asks == ()


def test_a_crash_publishes_nothing_new() -> None:
    """Only stop() reads the bye's asks: the live checks never do, and a stop without a
    connection (a lost one) sends nothing; the last live record runs out by its exp."""
    calls: list[int] = []

    def bye() -> list[OpenAsk]:
        calls.append(1)
        return [OpenAsk("n1:home:7", "approval", "dembaca", "t", NOW)]
    bus, sent = _bus_with_capture()
    bus.ask_source = lambda: [OpenAsk("n1:home:7", "approval", "dembaca", "t", NOW)]
    bus.bye_ask_source = bye
    asyncio.run(bus.publish_asks())
    assert calls == [] and len(sent) == 1
    nc = _Nc()
    bus._nc, bus._connected = nc, False  # type: ignore[assignment]
    asyncio.run(bus.stop())
    assert calls == [] and nc.sent == []


def _file(monkeypatch: Any) -> int:
    """The asks file of one session: kept, answered, old, resolved, a login approval, a held
    foreign request's ask, the server's ask for `/clear` and a permission prompt."""
    monkeypatch.setattr(stats, "_uid", UID)
    now = int(time.time())
    asks.add(UID, "n1:home:1", "dembaca", "n1:home:1", title="kept", at=now - 600)
    asks.add(UID, "n1:home:2", "dembaca", "n1:home:2", title="answered", at=now - 500)
    asks.answered(UID, "n1:home:2", now - 400)
    asks.add(UID, "n1:home:3", "dembaca", "n1:home:3", title="old", at=now - asks.APPROVAL_SEC - 5)
    asks.add(UID, "n1:home:4", "dembaca", "n1:home:4", title="resolved", at=now - 300)
    asks.resolve(UID, "n1:home:4")
    asks.add(UID, "n1:home:5", "dembaca", "n1:home:5", title=login_notice.ASK_TITLE, at=now - 200)
    asks.add(UID, "n1:home:6", "dembaca", "n1:home:6", title="A request from mallory", at=now - 100,
             typed={"class": "approach", "scope": asks.FOREIGN_SCOPE})
    asks.add(UID, "n1:home:7", "dembaca", "n1:home:7", title="Please type /clear", at=now - 50,
             typed={"class": "approach", "scope": asks.RESET_SCOPE})
    asks.add(UID, "n1:home:8")  # a permission prompt
    return now


def test_the_bye_keeps_only_own_open_asks_under_24_hours(monkeypatch) -> None:
    """No answered, resolved or older ask; no login approval, neither of the server's own asks (a held foreign
    request's, the one for `/clear`, RT-6.68) and no permission prompt: nobody receives their answer once the session ended."""
    _file(monkeypatch)
    assert {a.mm for a in server._open_asks()} >= {"n1:home:2", "n1:home:3", "n1:home:5", "n1:home:6", "n1:home:7"}
    assert [a.mm for a in server._bye_asks()] == ["n1:home:1"]


def test_the_bye_leaves_out_a_lapsed_ask_also_an_answered_one(monkeypatch) -> None:
    """No answer to a lapsed ask counts (RT-6.11), so no record keeps it for the console to take one."""
    now = _file(monkeypatch)
    asks.add(UID, "n1:home:9", "dembaca", "n1:home:9", title="answered, then lapsed", at=now - 40)
    asks.answered(UID, "n1:home:9", now - 30)
    asks.add(UID, "n1:home:10", "dembaca", "n1:home:10", title="lapsed", at=now - 20)
    for pid in ("n1:home:9", "n1:home:10"):
        assert asks.lapse(UID, pid, time.time())
    assert [a.mm for a in server._bye_asks()] == ["n1:home:1"]


def test_the_bye_keeps_an_ask_whose_answer_was_taken_back(monkeypatch) -> None:
    """The ask waits for an answer again (RT-6.11 step 3)."""
    _file(monkeypatch)
    takenback.reopened(UID, "n1:home:2")
    assert [a.mm for a in server._bye_asks()] == ["n1:home:1", "n1:home:2"]


def test_the_bye_keeps_nothing_while_the_asks_file_cannot_be_read(monkeypatch) -> None:
    _file(monkeypatch)
    asks._path(UID).write_bytes(b"\xff")
    assert server._bye_asks() == []


def test_wire_nats_hands_the_bye_asks_to_the_port(monkeypatch) -> None:
    from choirbus import askhint
    for obj, name in ((asks, "on_change"), (askhint.BOOK, "on_change"), (stats, "nats_publish")):
        monkeypatch.setattr(obj, name, getattr(obj, name))  # wire_nats sets them: restored after

    class Port:
        def asks_changed(self) -> None:
            pass

        async def publish_stats(self, body: bytes) -> None:
            pass
    port: Any = Port()
    server.wire_nats(port)
    assert port.bye_ask_source is server._bye_asks
