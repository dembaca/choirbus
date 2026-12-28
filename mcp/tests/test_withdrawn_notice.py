"""RT-6.11 step 3 with RT-6.56 step 5a (#1660, #1656): the notice of a signed approval that ran out beside an answer
that was taken back. The notice is no word of its person: it neither ends their answer nor stands for one, and a
withdrawal before or after it is told as if the notice had never come."""

from __future__ import annotations

from pathlib import Path

import pytest
from fakes import WORK
from test_ask_reaction_once import (
    DEMBACA,
    Proc,
    _a_new_stream,  # noqa: F401 — autouse: each test its own stream times
    _when,
    last_word,
)
from test_nats_port import ME
from test_withdrawn_answer import back, said, trust, waits, world
from waiver_world import GO, OWNER, ROUTINE, Host

from choirbus import asks, remind, server
from choirbus.events import ReactionEvent
from choirbus.model import Reaction
from choirbus.nats_port import person_id


def _go(ask: str, seq: int, anchor: str) -> Reaction:
    """The go of a console answer as the reads show it: a plain 👍 of the answer's time."""
    return Reaction(user_id=person_id(anchor), post_id=ask, emoji_name="+1", create_at=int(_when("hu", seq) * 1000))


def _ran_out(p: Proc, ask: str, seq: int, anchor: str = "dembaca") -> None:
    """The port tells the inbox of `anchor`'s signed go that ran out before it was read (NatsPort._run_out)."""
    p.port._tell_person(ReactionEvent(_go(ask, seq, anchor), WORK, via="console", answer_seq=seq, expired=True))


async def _hears_the_notice(p: Proc) -> None:
    (item,) = await p.reactions()
    assert item["expired"] is True and item["expired_hint"] == server.EXPIRED_SIGNED_HINT


async def _hears_it_is_open(p: Proc, ask: str) -> None:
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == server.WITHDRAWN_HINT and waits(ask)
    assert last_word(ask).answer == asks.WITHDRAWN and ask not in asks.chosen_answers(ME)  # type: ignore[union-attr]


async def test_an_answer_heard_before_the_notice_is_taken_back_as_ever(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=60)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    _ran_out(p, ask, 61)
    await _hears_the_notice(p)
    assert not waits(ask)  # the answer that counted stands
    await back(p, ask, 62)
    await _hears_it_is_open(p, ask)
    await p.inbox.close()


async def test_a_waived_answer_before_the_notice_is_taken_back_as_ever(monkeypatch: pytest.MonkeyPatch,
                                                                       tmp_path: Path) -> None:
    """The same on a host with pinned keys whose owner's setting lets an unsigned 👍 do (RT-6.11 step 12)."""
    h = Host(monkeypatch, tmp_path)
    h.setting("most")
    await h.inbox.ensure_connected()
    ask = await h.ask(**ROUTINE, answers=GO)
    assert (await h.react(ask))["signature_waived"] and ask not in [a[0] for a in asks.waiting(ME)]
    at = int(h.when() * 1000)
    h.port._tell_person(ReactionEvent(Reaction(person_id(OWNER), ask, "+1", at), WORK, via="console",
                                      answer_seq=h._seq + 1, expired=True))
    assert (await h.item())["expired_hint"] == server.EXPIRED_SIGNED_HINT
    h.port._tell_person(ReactionEvent(Reaction(person_id(OWNER), ask, "+1", at + 1000), WORK, withdrawn=True))
    assert (await h.item())["withdrawn_hint"] == server.WITHDRAWN_HINT
    assert ask in [a[0] for a in asks.waiting(ME)]
    await h.inbox.close()


async def test_another_persons_notice_stands_for_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    _ran_out(p, ask, 60, "carol")
    await _hears_the_notice(p)
    assert waits(ask)
    await p.thumb(ask, seq=61)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    await back(p, ask, 62)
    await _hears_it_is_open(p, ask)
    await p.inbox.close()


async def test_a_notice_after_the_withdrawal_leaves_the_ask_open(monkeypatch: pytest.MonkeyPatch) -> None:
    """The withdrawal stays the last word, the reminders go on, and a 👍 the reads show ends the wait no more."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=60)
    await p.reactions()
    await back(p, ask, 61)
    await _hears_it_is_open(p, ask)
    taken = last_word(ask)
    _ran_out(p, ask, 62)
    await _hears_the_notice(p)
    assert last_word(ask) == taken and waits(ask)

    async def shown(post: str) -> list[Reaction]:
        return [_go(ask, 60, "dembaca"), _go(ask, 62, "dembaca")]

    monkeypatch.setattr(p.client, "reactions", shown)
    assert not (await remind._answered(p.client, ME, ask, "", "dembaca"))[0]
    assert ask not in remind._read(ME)[1]
    await p.inbox.close()


async def test_a_notice_older_than_the_withdrawal_is_not_told(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=60)
    await p.reactions()
    assert _when("hu", 61) < _when("hu", 62)
    await back(p, ask, 62)
    await _hears_it_is_open(p, ask)
    _ran_out(p, ask, 61)
    assert await p.reactions() == [] and waits(ask)
    await p.inbox.close()


async def test_the_reads_reaction_of_a_notice_is_no_other_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reads show the go that ran out as a 👍 beside the ✅ that counted: the ✅ taken back is told all the same."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, "white_check_mark", seq=60)
    assert said(await p.reactions()) == [("white_check_mark", "yes")]
    _ran_out(p, ask, 61)
    await _hears_the_notice(p)

    async def shown(post: str) -> list[Reaction]:
        return [_go(ask, 61, "dembaca")]

    monkeypatch.setattr(p.client, "reactions", shown)
    assert _go(ask, 61, "dembaca").user_id == DEMBACA
    await back(p, ask, 62, "white_check_mark")
    await _hears_it_is_open(p, ask)
    await p.inbox.close()
