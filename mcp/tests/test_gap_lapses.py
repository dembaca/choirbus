"""RT-6.65 step 4, RT-6.11: where it is certain that people's events of a channel are missing, the asks there that the
agent holds an answer to lapse at the verdict; where that is not known, or nothing is missing, none does."""

from __future__ import annotations

import os
import time
from typing import Any

import pytest
from test_answer_unsure import CHOICES, NOW, THREE, Session, _position
from test_backlog_tried_again import _breaks, _tick
from test_console_answer import ASK_ID, SEQ
from test_nats_port import ME
from test_reply_unsure import READ_BACK, SECOND, Begin, _gap, _items, begin  # noqa: F401 — the fixture

from choirbus import asks, backlog, nats_port

ELSEWHERE = nats_port.post_id("lobby", 5)
KINDS = pytest.mark.parametrize(("given", "answers"), [
    ("+1", None), ("reply", None), ("+1", ["go", "no-go"]), ("-1", ["keep it", "delete it"]), (THREE, CHOICES),
    ("four", [*CHOICES, "ask"]),
], ids=["yes", "yes as a reply", "go", "the second of two", "three", "four"])


async def _judged(s: Session) -> list[str]:
    """What the agent is told once the 30 s are over."""
    s.backlog.login_at -= backlog.SETTLE_SEC + 5
    assert await _tick(s.bus)
    return await s.told()


def _record(s: Session, *cut: str) -> None:
    """The record of this login arrives."""
    s.backlog.cut = (s.backlog._login_id, frozenset(cut))
    s.bus._late_gaps()


# --- a certain gap ----------------------------------------------------------------------------------

@KINDS
@pytest.mark.parametrize("how", ["missed", "cut"])
@pytest.mark.parametrize("comes", [NOW, READ_BACK], ids=["live", "read back"])
async def test_a_certain_gap_lapses_the_ask_the_agent_holds_an_answer_to(  # noqa: PLR0913
        begin: Begin, given: str, answers: list[str] | None, how: str, comes: float) -> None:  # noqa: F811
    s = await begin([given], answers)
    _gap(s, how)
    await s.comes(62, "eyes", comes)
    assert "ask_lapsed" in await _judged(s)
    assert asks.lapsed(ME, ASK_ID) and ASK_ID not in asks._read_answered(ME) and _position(s) == {"home": 62}


@KINDS
async def test_so_does_one_with_nothing_read_back_at_all(begin: Begin, given: str,  # noqa: F811
                                                         answers: list[str] | None) -> None:
    s = await begin([given], answers)
    _gap(s, "cut")
    assert await _judged(s) == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)


async def test_it_lapses_before_anything_of_the_verdict_goes_on_and_stays_so_after_the_next_login(
        begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    _gap(s, "missed")
    await s.comes(62, "reply")
    _breaks(s.bus, 62)
    s.backlog.login_at -= backlog.SETTLE_SEC + 5
    assert not await _tick(s.bus)
    assert asks.lapsed(ME, ASK_ID)
    s.bus._backlog_waits()
    s.bus._on_person = s.w.port._on_person
    s.logs_in(whole=True)
    await s.comes(62, "reply")
    assert await _tick(s.bus)
    assert asks.lapsed(ME, ASK_ID) and ASK_ID not in asks._read_answered(ME)


@pytest.mark.parametrize("given", [[], ["-1"], ["two"], ["+1", "back +1"]],
                         ids=["no answer", "a no", "a no-go by keycap", "taken back"])
@pytest.mark.parametrize("how", ["missed", "cut"])
async def test_an_ask_without_an_answer_that_stands_waits_on(begin: Begin, given: list[str], how: str) -> None:  # noqa: F811
    s = await begin(given)
    _gap(s, how)
    await s.comes(65, "eyes", READ_BACK)
    assert await _judged(s) == []
    assert asks.is_open(ME, ASK_ID) and not asks.lapsed(ME, ASK_ID)


async def test_only_the_asks_of_that_channel_lapse(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    asks.add(ME, ELSEWHERE, "dembaca", ELSEWHERE, title="And that?", at=time.time() - 3600)
    asks.answered(ME, ELSEWHERE, chosen="yes")
    _gap(s, "cut")
    assert await _judged(s) == ["ask_lapsed"]
    assert asks.lapsed_asks(ME) == {ASK_ID} and ELSEWHERE in asks._read_answered(ME)


async def test_and_of_that_channel_those_with_an_answer_alone(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    asks.add(ME, SECOND, "dembaca", SECOND, title="And that?", at=time.time() - 3600)
    _gap(s, "cut")
    assert await _judged(s) == ["ask_lapsed"] and asks.lapsed_asks(ME) == {ASK_ID}


@pytest.mark.parametrize("readable", [True, False])
async def test_the_answer_of_somebody_who_may_not_approve_is_none(begin: Begin, readable: bool) -> None:  # noqa: F811
    """While the attestation cannot be read nobody is ruled out."""
    s = await begin([])
    asks.handed(ME, asks.seen_key(ASK_ID, "hu:mallory", "+1"), ASK_ID, "hu:mallory",
                asks.Word("yes", int(time.time() * 1000) - 60000))
    if not readable:
        del s.w.fake.attestations[ME]
    _gap(s, "cut")
    assert await _judged(s) == ([] if readable else ["ask_lapsed"])


async def test_the_servers_own_ask_for_a_held_request_stays(begin: Begin, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    s = await begin(["+1"])
    monkeypatch.setattr(asks, "is_foreign", lambda _uid, pid: pid == ASK_ID)
    _gap(s, "cut")
    await _judged(s)
    assert not asks.lapsed(ME, ASK_ID)


async def test_an_ask_known_only_with_the_name_lapses_too(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    s.backlog._chans["home"].asks = frozenset()
    _gap(s, "missed")
    await s.comes(62, "eyes", READ_BACK)
    s.backlog.knows({"home": [SEQ]})
    assert await _judged(s) == ["ask_lapsed"]


async def test_a_reply_on_its_way_to_the_agent_is_an_answer_it_holds(begin: Begin) -> None:  # noqa: F811
    s = await begin([])
    s.logs_in(whole=True)
    await s.comes(61, "reply")
    assert await _tick(s.bus)
    port = s.w.port
    assert port._answered_asks("home") == [SEQ]
    assert await s.told() == ["mention"]
    asks._write(ME, *asks._read(ME), whom=asks._read_all(ME)[2], done=set())
    assert port._answered_asks("home") == []  # handed over: the asks file says what it was


async def test_so_is_none_of_somebody_who_may_not_approve(begin: Begin) -> None:  # noqa: F811
    s = await begin([])
    s.w.port._replies_out["p"] = (ASK_ID, "hu:mallory")
    assert s.w.port._answered_asks("home") == []


# --- the lapse is written before the position moves ---------------------------------------------------

async def test_the_position_stays_while_the_lapse_is_not_written(begin: Begin, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    s = await begin(["+1"])
    before = _position(s)
    _gap(s, "missed")
    await s.comes(62, "eyes", READ_BACK)
    real = asks._write

    def fails(*_a: Any, **_k: Any) -> None:
        raise OSError

    monkeypatch.setattr(asks, "_write", fails)
    s.backlog.login_at -= backlog.SETTLE_SEC + 5
    assert await _tick(s.bus)
    s.bus._lapses_again()
    assert _position(s) == before and asks.lapsed(ME, ASK_ID)
    monkeypatch.setattr(asks, "_write", real)
    s.bus._lapses_again()
    assert _position(s) == {"home": 62} and not s.bus._lapses
    asks._lapsing.clear()
    assert asks.lapsed(ME, ASK_ID)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
async def test_and_while_nobody_can_tell_which_asks_are_answered(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    before, file = _position(s), asks._path(ME)
    _gap(s, "cut")
    await s.comes(62, "eyes", READ_BACK)
    file.chmod(0)
    try:
        s.backlog.login_at -= backlog.SETTLE_SEC + 5
        assert await _tick(s.bus)
        s.bus._lapses_again()
        assert _position(s) == before
    finally:
        file.chmod(0o600)
    s.bus._lapses_again()
    assert asks.lapsed(ME, ASK_ID) and _position(s) == {"home": 62} and not s.bus._lapses


# --- what is not known is not certain -------------------------------------------------------------------

@pytest.mark.parametrize("number", [0, 1])
async def test_without_the_record_of_this_login_nothing_is_certain(begin: Begin, caplog: pytest.LogCaptureFixture,  # noqa: F811
                                                                   number: int) -> None:
    """An older login service writes none, and may keep the consumer with its numbers. The log says so."""
    caplog.set_level("INFO")
    s = await begin(["+1"])
    s.number = number
    await s.comes(62, "eyes", READ_BACK)
    assert await _judged(s) == [] and not asks.lapsed(ME, ASK_ID) and not s.backlog.whole
    assert ("the asks answered there stay" in caplog.text) is (number > 0)


@pytest.mark.parametrize("how", ["missed", "cut"])
async def test_a_record_of_another_login_says_nothing(begin: Begin, how: str) -> None:  # noqa: F811
    s = await begin(["+1"])
    _gap(s, how)
    s.backlog.cut = ("another", frozenset({"home"}))
    await s.comes(62, "eyes", READ_BACK)
    assert await _judged(s) == [] and not asks.lapsed(ME, ASK_ID)


async def test_nor_does_a_start_the_login_service_ignores(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    s.backlog._chans["home"].start = 0
    _gap(s, "missed")
    await s.comes(62, "eyes", READ_BACK)
    assert await _judged(s) == [] and not asks.lapsed(ME, ASK_ID)


async def test_more_to_come_is_no_gap(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    s.logs_in(whole=True)
    await s.comes(62, "eyes", READ_BACK, pending=1)
    assert await _judged(s) == [] and not asks.lapsed(ME, ASK_ID)


# --- a gap that is certain only after the verdict ---------------------------------------------------------

@pytest.mark.parametrize("how", ["missed", "cut"])
async def test_a_record_that_comes_after_the_verdict_lapses_what_was_answered_at_it(begin: Begin, how: str) -> None:  # noqa: F811
    s = await begin(["+1"])
    if how == "missed":
        s.number = 1
    await s.comes(62, "eyes", READ_BACK)
    assert await _judged(s) == []
    _record(s, *(["home"] if how == "cut" else []))
    assert await s.told() == ["ask_lapsed"] and asks.lapsed(ME, ASK_ID)
    asks._lapsing.clear()
    _record(s, "home")
    assert not s.bus._lapses


async def test_so_does_a_first_delivery_after_it(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    s.logs_in(whole=True)
    assert await _judged(s) == []
    s.number = 1
    await s.comes(62, "eyes")
    assert "ask_lapsed" in await s.told()


async def test_an_ask_answered_since_the_verdict_keeps_its_answer(begin: Begin) -> None:  # noqa: F811
    s = await begin([])
    assert await _judged(s) == []
    await s.comes(62, "+1")
    assert await s.told() == ["yes"]
    _record(s, "home")
    assert await s.told() == [] and ASK_ID in asks._read_answered(ME)


async def test_a_record_that_names_nothing_lapses_nothing(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    await s.comes(62, "eyes", READ_BACK)
    assert await _judged(s) == []
    _record(s)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)


# --- each login anew ----------------------------------------------------------------------------------------

async def test_a_later_login_that_reads_all_of_it_ends_the_gap(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    _gap(s, "missed")
    await s.comes(62, "eyes", READ_BACK)
    s.bus._backlog_waits()
    s.logs_in(whole=True)
    await s.comes(61, "eyes", READ_BACK, pending=1)
    await s.comes(62, "eyes", READ_BACK)
    assert await _tick(s.bus) and s.backlog.whole
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID)


async def test_not_one_whose_hello_does_not_name_the_start(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    _gap(s, "missed")
    await s.comes(62, "eyes", READ_BACK)
    s.bus._backlog_waits()
    cuts = s.backlog.next_cuts(time.time())
    s.backlog.logged_in(time.time(), [])
    s.backlog.cut = (cuts, frozenset())
    s.number = 0
    await s.comes(62, "eyes", READ_BACK)
    assert await _judged(s) == [] and not s.backlog.whole


async def test_nor_where_a_verdict_went_on_while_nobody_knew(begin: Begin) -> None:  # noqa: F811
    """What was handed on is not read again, so the later login does not make up for it."""
    s = await begin(["+1"])
    s.number = 1
    await s.comes(62, "eyes")
    await s.comes(63, "reply")
    _breaks(s.bus, 63)
    s.backlog.login_at -= backlog.SETTLE_SEC + 5
    assert not await _tick(s.bus)
    assert not asks.lapsed(ME, ASK_ID)
    s.bus._backlog_waits()
    s.bus._on_person = s.w.port._on_person
    s.logs_in(whole=True)
    await s.comes(61, "-1", pending=2)
    await s.comes(63, "reply")
    assert "ask_lapsed" in await _judged(s)


def test_the_hello_names_the_channels_it_reads_from_the_start() -> None:
    """A channel handed on already goes by the bus's cursor and is no part of it."""
    b = backlog.Backlog(backlog.Kept(backlog.Path(os.devnull)), {"home": [SEQ], "lobby": [SEQ]})
    b.next_cuts(1.0)
    b._chans["lobby"].done = b._chans["lobby"].judged = True
    b.logged_in(1.0, ["home", "lobby"])
    b.cut = (b.cuts_id, frozenset({"home", "lobby"}))
    assert (b.gap("home"), b.gap("lobby"), b.gap("elsewhere")) == (True, False, False)


# --- nothing is missing ---------------------------------------------------------------------------------------

@KINDS
async def test_a_whole_backlog_lapses_nothing(begin: Begin, given: str, answers: list[str] | None) -> None:  # noqa: F811
    s = await begin([given], answers)
    s.logs_in(whole=True)
    await s.comes(62, "eyes", READ_BACK)
    assert await _tick(s.bus)
    assert await s.told() == [] and not asks.lapsed(ME, ASK_ID) and ASK_ID in asks._read_answered(ME)


async def test_nor_does_a_start_with_nothing_to_read(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    s.logs_in(whole=True)
    assert await _judged(s) == [] and not asks.lapsed(ME, ASK_ID)


async def _live_reply(s: Session, whole: bool) -> dict[str, Any]:
    await s.comes(61, "reply")
    s.bus._backlog_waits()
    s.logs_in(whole=whole)
    await s.comes(61, "reply")
    assert await _tick(s.bus)
    return next(i for i in await _items(s) if i["kind"] == "mention")


async def test_a_live_reply_after_a_short_loss_is_stale_only_where_the_backlog_is_not_whole(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    item = await _live_reply(s, whole=True)
    assert "stale" not in item and item["from_trusted_human"] and not asks.lapsed(ME, ASK_ID)


async def test_a_live_post_on_no_ask_after_a_short_loss_is_never(begin: Begin) -> None:  # noqa: F811
    s = await begin(["+1"])
    asks.resolve(ME, ASK_ID)
    s.backlog._chans["home"].asks = frozenset()
    item = await _live_reply(s, whole=False)
    assert "stale" not in item and item["from_trusted_human"]


async def test_nor_is_a_reply_after_a_loss_once_the_backlog_is_settled(begin: Begin) -> None:  # noqa: F811
    """Whatever the consumer's number where the login's hello named no start: it goes on from the bus's cursor."""
    s = await begin(["+1"])
    s.logs_in(whole=True)
    await s.comes(61, "eyes", READ_BACK)
    assert await _tick(s.bus) and s.backlog.settled.is_set()
    await s.told()
    s.bus._backlog_waits()
    s.logs_in()
    s.number = 4
    await s.comes(62, "reply")
    (item,) = await _items(s)
    assert "stale" not in item and item["from_trusted_human"] and not asks.lapsed(ME, ASK_ID)
