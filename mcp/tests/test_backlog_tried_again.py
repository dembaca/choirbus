"""RT-6.65 step 4: an entry of the people's backlog whose hand-over fails is tried again at the next tick, whole: what
the failed try had remembered (a key taken, a nonce spent) is no repeat for the next one. After 5 failures in a row it
is skipped and `bus_info` says so, but for one on an ask of the session's that is open and under 24 h: it may change
an answer, so it stays in front and `bus_info` says to act on none there. A live delivery whose callback fails is as
before."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_backlog_stuck import FIRST, MESSAGE, SECOND, SECRET, THIRD, Stuck, stuck
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ME
from test_signed_approval_answer import OWNER
from test_signed_go_after_crash import _process, _reply, _signed_go
from test_two_people_marks import _reaction_body, _wired
from test_withdrawn_marks import _back_body, _comes, _console, _go, _off

from choirbus import asks, backlog, handover, lease, natsbus, server
from choirbus.natsbus import AnswerEvent, NatsBus

__all__ = ["stuck"]  # the fixture
SKIPPED = "were skipped"
YES, WITHDRAWN = "yes", asks.WITHDRAWN


def fails(call: Callable[..., Any], times: int, when: Callable[..., bool] = lambda *_a, **_kw: True,
          after: bool = False) -> Callable[..., Any]:
    """`call`, which raises the first `times` times that `when` holds; `after` it did its work, else instead."""
    left = [times]

    def wrapped(*a: Any, **kw: Any) -> Any:
        broken = left[0] > 0 and when(*a, **kw)
        if broken:
            left[0] -= 1
            if not after:
                raise KeyError(f"{MESSAGE}: {SECRET}")
        got = call(*a, **kw)
        if broken:
            raise KeyError(f"{MESSAGE}: {SECRET}")
        return got
    return wrapped


ALWAYS = 10**6


def at(seq: int) -> Callable[..., bool]:
    return lambda ev, *_a, **_kw: ev.stream_seq == seq


async def said(s: Stuck) -> str:
    """bus_info's warning, with nothing of the post or the error's message in any field."""
    s.p.fake.backlog_skipped = s.p.bus.backlog_skipped
    out = await server.bus_info()
    assert SECRET not in out and MESSAGE not in out and FIRST not in out, out
    return str(json.loads(out).get("warning", ""))


# --- tried again ---------------------------------------------------------------------------------

async def test_an_entry_whose_callback_fails_once_arrives_at_the_next_tick(stuck: Stuck) -> None:
    stuck.p.bus._on_person = fails(stuck.p.bus._on_person, 1, at(41))
    await stuck.ticks(1)
    assert await stuck.arrived() == [] and stuck.p.backlog.marks.seq == {"home": 40}
    await stuck.ticks(1)
    assert await stuck.arrived() == [FIRST, SECOND, THIRD]
    assert stuck.p.backlog.marks.seq == {"home": 43} and SKIPPED not in await said(stuck)


@pytest.mark.parametrize("point", ["_judge", "_pin", "_tell_person"])
async def test_a_post_whose_callback_fails_after_its_key_was_taken_is_no_repeat(stuck: Stuck, point: str) -> None:
    port = stuck.p.port
    after = point != "_tell_person"  # what was told is told
    setattr(port, point, fails(getattr(port, point), 1, after=after))
    await stuck.ticks(1)
    assert await stuck.arrived() == []
    await stuck.ticks(1)
    assert await stuck.arrived() == [FIRST, SECOND, THIRD] and stuck.task.done()
    assert await stuck.arrived() == []


@pytest.mark.parametrize("point", ["_new_answer", "_judge", "_pin", "_tell_person"])
@pytest.mark.parametrize("kind", ["+1", "console", "back"])
async def test_an_answer_whose_callback_fails_part_way_arrives_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                    kind: str, point: str) -> None:
    """Each of the port's steps fails once, after it did its work: the answer or the withdrawal is told once and
    counts once."""
    path = tmp_path / "m.json"
    w, bus = await _heard(monkeypatch, path, ["+1"] if kind == "back" else [])
    calls: list[int] = []
    inner = getattr(w.port, point)
    wrapped = fails(inner, 1, after=point != "_tell_person")
    setattr(w.port, point, lambda *a, **kw: (calls.append(1), wrapped(*a, **kw))[1])
    try:
        if kind == "console":
            await _console(w, bus, 62, 1, _go(w), minutes=9)
        else:
            await _comes(w, bus, 62, 1, (_back_body if kind == "back" else _reaction_body)(SEQ), 9)
        if not await _tick(bus):
            assert await w.items(timeout=0.1) == []
            assert await _tick(bus)
        ((e, item),) = await w.items(timeout=0.3)
        assert item.get("withdrawn", False) is (kind == "back")
        await w.inbox.ack([e])
        assert await w.items(timeout=0.1) == []
        assert _words() == {"dembaca": WITHDRAWN if kind == "back" else YES}
        assert backlog.load_marks(path).seq == {"home": 62}
        assert calls or (point, kind) in {("_new_answer", "back"), ("_judge", "back"), ("_judge", "console")}
    finally:
        await w.inbox.close()


async def test_a_signed_go_that_fails_after_its_nonce_was_spent_counts_once(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    """The nonce passes again for the next try of this very answer alone; the same approval in another entry of the
    stream is refused before and after it."""
    ns, body = int((time.time() - 30) * 1e9), _signed_go(monkeypatch, tmp_path)
    (tmp_path / "m.json").write_text(json.dumps({"seq": {"home": 59}, "at": time.time() - 900, "clean": True}))
    w, bus = _process(monkeypatch, tmp_path, False)
    tell = w.port._tell_person
    w.port._tell_person = fails(tell, 1)  # type: ignore[method-assign]
    try:
        await w.inbox.ensure_connected()
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", _reply(bus, ns, 60, 1), body)
        assert not await _tick(bus) and w.port._claimed is not None
        assert await w.port._console_answer(AnswerEvent(
            "home", OWNER, 70, time.time(), natsbus.decode_console_answer(body))) == "the signed approval was used before"
        assert w.port._claimed is not None, "the same approval in another answer meanwhile passes nothing"
        assert await _tick(bus) and w.port._claimed is None
        ((e, item),) = await w.items(timeout=0.5)
        assert item["signed"] is True and item["via"] == "console" and item["answer"] == YES
        await w.inbox.ack([e])
        await bus._on_person_deliver("home", f"bus.ans.home.{OWNER}", _reply(bus, ns, 61, 2), body)
        assert await w.items(timeout=0.3) == []
    finally:
        await w.inbox.close()


# --- skipped -------------------------------------------------------------------------------------

async def test_an_entry_whose_callback_always_fails_is_skipped_and_named(stuck: Stuck,
                                                                         caplog: pytest.LogCaptureFixture) -> None:
    before = int(time.time())
    stuck.p.bus._on_person = fails(stuck.p.bus._on_person, ALWAYS, at(41))
    await stuck.ticks(4)
    assert await stuck.arrived() == [] and SKIPPED not in await said(stuck)
    await stuck.ticks(1)
    assert await stuck.arrived() == [SECOND, THIRD] and stuck.task.done()
    line = await said(stuck)
    assert line.count(SKIPPED) == 1 and "1 of the posts" in line and "~home" in line and "(KeyError)" in line, line
    assert "tell your human" in line and "dembaca" not in line and "what people wrote" not in line, line
    times = [time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) for t in range(before, int(time.time()) + 1)]
    assert any(f"since {t}" in line for t in times), line
    assert stuck.p.backlog.marks.seq == {"home": 43}, "the durable position passes it"
    logged = [r.getMessage() for r in caplog.records if "is skipped" in r.getMessage()]
    assert len(logged) == 1 and "KeyError" in logged[0] and MESSAGE not in caplog.text and SECRET not in caplog.text


async def test_the_line_counts_what_was_skipped_and_names_the_newest_error(stuck: Stuck) -> None:
    one = fails(stuck.p.bus._on_person, ALWAYS, at(41))

    async def two(ev: Any) -> None:
        if ev.stream_seq == 42:
            raise LookupError(MESSAGE)
        await one(ev)
    stuck.p.bus._on_person = two
    await stuck.ticks(9)
    assert await stuck.arrived() == [THIRD]
    line = await said(stuck)
    assert "2 of the posts" in line and "(LookupError)" in line and "KeyError" not in line, line


# --- on an open ask, and not ---------------------------------------------------------------------

def _words() -> dict[str, str]:
    """The last word on the ask by person, an anchor."""
    return {who.removeprefix(lease.PERSON): x.answer for (_ask, who), x in asks.last_words(ME).items()}


def _waits() -> bool:
    return ASK_ID in [a[0] for a in asks.waiting(ME)]


async def _tick(bus: NatsBus) -> bool:
    """One tick as the wait task runs it; whether it went through."""
    try:
        await bus._backlog_tick()
    except Exception as exc:
        bus._backlog_failed(type(exc).__name__)
        return False
    bus._backlog_fails = None
    await asyncio.sleep(0.05)
    return True


async def _heard(monkeypatch: pytest.MonkeyPatch, path: Path, given: list[str]) -> tuple[World, NatsBus]:
    """The next process of a session whose first one heard the answers `given` on its open ask, from 60 on."""
    w, bus, _b = _wired(monkeypatch, path)
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 59, 1, _reaction_body(SEQ + 400, "eyes"), 21)
        for n, what in enumerate(given):
            if what == "console":
                await _console(w, bus, 60 + n, 2 + n, _go(w), minutes=20)
            else:
                await _comes(w, bus, 60 + n, 2 + n, _reaction_body(SEQ, what), 20)
        if given:
            await w.inbox.ack([e for e, _i in await w.items()])
            assert _words() == {"dembaca": YES} and not _waits()
    finally:
        await w.inbox.close()
    w2, bus2, _b2 = _off(monkeypatch, path)
    bus2.bears_on_ask = w2.port._bears_on_ask
    await w2.inbox.ensure_connected()
    return w2, bus2


def _post(root: int | None = None, mm: str = "p") -> bytes:
    body = {"v": 1, "kind": "post", "text": f"@{ME} look", "name": "dembaca", "mm": mm * 26}
    return json.dumps(body | ({} if root is None else {"root": root})).encode()


def _breaks(bus: NatsBus, seq: int, times: int = ALWAYS) -> None:
    """Every hand-over of the entry `seq` fails."""
    bus._on_person = fails(bus._on_person, times, at(seq))
    assert bus.on_answer is not None
    bus.on_answer = fails(bus.on_answer, times, at(seq))


THEN = {"back": _back_body(SEQ), "-1": _reaction_body(SEQ, "-1"), "reply": _post(SEQ), "eyes": _reaction_body(SEQ, "eyes")}


@pytest.mark.parametrize("entry", [*THEN, "console"])
async def test_an_entry_on_an_open_ask_is_never_skipped_and_named(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                  entry: str) -> None:
    """The ask is answered and open: the entry may end that answer, so it stays in front, what is behind it waits, and
    bus_info says to act on no answer there. It arrives once its hand-over goes through."""
    path = tmp_path / "m.json"
    w, bus = await _heard(monkeypatch, path, ["+1"])
    person, answer = bus._on_person, bus.on_answer
    _breaks(bus, 62)
    w.fake.backlog_stuck, w.fake.backlog_skipped = bus.backlog_stuck, bus.backlog_skipped
    lease.use_nats("home", w.port)
    try:
        if entry == "console":
            await _console(w, bus, 62, 1, _go(w), minutes=9, pending=1)
        else:
            await _comes(w, bus, 62, 1, THEN[entry], 9, 1)
        await _comes(w, bus, 63, 2, _post(mm="b"), 8)
        assert [await _tick(bus) for _ in range(4)] == [False] * 4 and lease.backlog_notes() == []
        assert [await _tick(bus) for _ in range(8)] == [False] * 8
        (line,) = lease.backlog_notes()
        assert "on an open ask of yours" in line and "do not act on an answer" in line and "~home" in line, line
        assert "(KeyError)" in line and MESSAGE not in line and SKIPPED not in line, line
        assert await w.items(timeout=0.2) == [] and backlog.load_marks(path).seq == {"home": 60}
        bus._on_person, bus.on_answer = person, answer
        assert await _tick(bus) and lease.backlog_notes() == []
        got = [e for e, _i in await w.items(timeout=0.3)]
        await w.inbox.ack(got)
        assert len(got) == 2 and backlog.load_marks(path).seq == {"home": 63}
    finally:
        lease.use_nats("", None)
        await w.inbox.close()


@pytest.mark.parametrize("ends", ["closed", "24 h"])
async def test_an_entry_on_an_ask_that_ends_meanwhile_is_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                 ends: str) -> None:
    """The same process: the ask is resolved, or gets 24 h old, while the entry on it is tried."""
    path = tmp_path / "m.json"
    w, bus = await _heard(monkeypatch, path, ["+1"])
    _breaks(bus, 62)
    try:
        await _comes(w, bus, 62, 1, _back_body(SEQ), 9, 1)
        await _comes(w, bus, 63, 2, _post(mm="b"), 8)
        assert [await _tick(bus) for _ in range(7)] == [False] * 7
        if ends == "closed":
            assert asks.resolve(ME, ASK_ID)
        else:
            file, old = asks._path(ME), int(time.time()) - asks.APPROVAL_SEC - 1
            file.write_text(re.sub(rf"(?m)^(ASK={re.escape(ASK_ID)}) \d+", rf"\1 {old}", file.read_text()))
        before = asks._path(ME).read_text()
        assert await _tick(bus)
        ((e, item),) = await w.items(timeout=0.3)
        assert item["kind"] == "mention" and asks._path(ME).read_text() == before
        await w.inbox.ack([e])
        assert [s.number for s in bus.backlog_skipped()] == [1] and backlog.load_marks(path).seq == {"home": 63}
    finally:
        await w.inbox.close()


@pytest.mark.parametrize("ref", [None, SEQ + 400])
async def test_a_skipped_entry_changes_no_answer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                 ref: int | None) -> None:
    """A post on nothing, and a reply under another agent's post: the answer on the own ask stands, and an answer
    behind the entry arrives."""
    path = tmp_path / "m.json"
    w, bus = await _heard(monkeypatch, path, ["+1"])
    _breaks(bus, 62)
    try:
        await _comes(w, bus, 62, 1, _post(ref), 9, 1)
        await _comes(w, bus, 63, 2, _reaction_body(SEQ, "-1"), 8)
        assert [await _tick(bus) for _ in range(5)] == [False] * 4 + [True]
        assert _words() == {"dembaca": YES}
        ((e, item),) = await w.items(timeout=0.3)
        assert item["answer"] == "no" and "withdrawn" not in item
        await w.inbox.ack([e])
        assert [s.number for s in bus.backlog_skipped()] == [1] and backlog.load_marks(path).seq == {"home": 63}
    finally:
        await w.inbox.close()


async def test_an_asks_file_that_cannot_be_read_skips_nothing_on_a_post(monkeypatch: pytest.MonkeyPatch,
                                                                        tmp_path: Path) -> None:
    w, bus = await _heard(monkeypatch, tmp_path / "m.json", [])
    try:
        assert not w.port._bears_on_ask("home", backlog.Item(62, "dembaca", backlog.REACTION, SEQ + 400, "+1"))
        asks._path(ME).write_bytes(b"\xff\xfe")
        assert w.port._bears_on_ask("home", backlog.Item(62, "dembaca", backlog.REACTION, SEQ + 400, "+1"))
        assert not w.port._bears_on_ask("home", backlog.Item(62, "dembaca", backlog.POST))
    finally:
        await w.inbox.close()


# --- live ----------------------------------------------------------------------------------------

async def test_a_live_delivery_whose_callback_fails_is_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                                 caplog: pytest.LogCaptureFixture) -> None:
    """Logged once by its type, not handed, and what it remembered stays remembered; the next one arrives."""
    w, bus, _b = _wired(monkeypatch, tmp_path / "m.json")
    w.port._tell_person = fails(w.port._tell_person, 1)  # type: ignore[method-assign]
    try:
        await w.inbox.ensure_connected()
        await _comes(w, bus, 60, 1, _reaction_body(SEQ), 0)
        assert "person callback failed: KeyError" in caplog.text and bus._last_seq.get("hu.home", 0) < 60
        assert not handover._tries
        await _comes(w, bus, 61, 2, _reaction_body(SEQ, "-1"), 0)
        ((_e, item),) = await w.items(timeout=0.3)
        assert item["answer"] == "no"
    finally:
        await w.inbox.close()
