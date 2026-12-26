"""Whose answer to an open ask was taken back (RT-6.11 step 3, #1660): beside another person's answer the ask waits
again only when that one never counted, and only a trusted person who may approve opens it."""

from __future__ import annotations

import pytest
from test_ask_reaction_once import (
    DEMBACA,
    MM_ASK,
    Proc,
    _a_new_stream,  # noqa: F401 — autouse: each test its own stream times
    last_word,
    process,
)
from test_nats_port import ME
from test_withdrawn_answer import BACK, CAROL, OTHER_ASK, back, said, trust, waits, world

from choirbus import asks, compose, server, takenback


async def test_the_other_persons_answer_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two trusted people said yes: one takes theirs back, which is told; the ask stays answered by the
    other. The second one's withdrawal opens it again."""
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    await p.thumb(ask, seq=600)
    await p.thumb(ask, seq=601, anchor="carol")
    assert said(await p.reactions()) == [("+1", "yes")] * 2
    await p.thumb(ask, seq=602, kind="unreaction", anchor="carol")
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and "open again" not in item["withdrawn_hint"] and not waits(ask)
    await back(p, ask, 603)
    (item,) = await p.reactions()
    assert "open again" in item["withdrawn_hint"] and waits(ask)
    await p.inbox.close()


async def test_beside_another_persons_no_the_withdrawn_go_is_no_longer_the_chosen_answer(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 3: carol's 👎, then dembaca's 👍, then the 👍 taken back: the ask stays answered by carol's no,
    which its record names again."""
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    await p.thumb(ask, "-1", seq=59, anchor="carol")
    await p.thumb(ask, "+1", seq=60)
    assert said(await p.reactions()) == [("-1", "no"), ("+1", "yes")] and asks.chosen_answers(ME)[ask] == "go"
    await back(p, ask, 61)
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == server.WITHDRAWN_OTHER_HINT
    assert not waits(ask) and asks.chosen_answers(ME)[ask] == "no-go"


def approvers(monkeypatch: pytest.MonkeyPatch, p: Proc, **known: bool | None) -> None:
    """Who may approve from now on, by anchor; None: not known just now. Anyone else may."""
    async def may(user: str) -> bool | None:
        return known.get(user.removeprefix("hu:"), True)

    monkeypatch.setattr(p.port, "may_approve", may)
    monkeypatch.setattr(compose.Remembered, "may_approve", lambda self, user: may(user), raising=False)


@pytest.mark.parametrize(("then", "now", "stands"), [
    (False, True, False),   # no approver when it was handed over: it never counted, whatever holds now
    (True, None, True),     # it counted, and nobody can say just now whether they still may
    (True, False, False),   # it counted, but they may approve no more
])
async def test_only_an_answer_that_counted_when_it_was_handed_over_stands(
        monkeypatch: pytest.MonkeyPatch, then: bool, now: bool | None, stands: bool) -> None:
    """RT-6.11 step 3: carol's 👍, then dembaca's, then dembaca takes theirs back: the ask stays answered only by
    an answer of carol's that approved something when the agent got it."""
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    approvers(monkeypatch, p, carol=then)
    await p.thumb(ask, seq=60, anchor="carol")
    assert ("not_approver" in (await p.reactions())[0]) is not then
    approvers(monkeypatch, p, carol=now)
    await p.thumb(ask, seq=61)
    assert said(await p.reactions()) == [("+1", "yes")] and not waits(ask)
    await back(p, ask, 62)
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == (server.WITHDRAWN_OTHER_HINT if stands else server.WITHDRAWN_HINT)
    assert waits(ask) is not stands
    await p.inbox.close()


async def test_an_expired_answer_of_another_person_does_not_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    real = asks.expired
    monkeypatch.setattr(asks, "expired", lambda *a, **kw: True)
    await p.thumb(ask, seq=60, anchor="carol")
    assert (await p.reactions())[0]["expired"] is True
    monkeypatch.setattr(asks, "expired", real)
    await p.thumb(ask, seq=61)
    await p.reactions()
    await back(p, ask, 62)
    (item,) = await p.reactions()
    assert item["withdrawn_hint"] == server.WITHDRAWN_HINT and waits(ask)
    await p.inbox.close()


async def test_a_yes_beside_another_persons_withdrawn_no_is_the_chosen_answer_again(
        monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    trust(p, "carol")
    await p.thumb(ask, "+1", seq=60, anchor="carol")
    await p.thumb(ask, "-1", seq=61)
    assert len(await p.reactions()) == 2 and asks.chosen_answers(ME)[ask] == "no-go"
    await back(p, ask, 62, "-1")
    assert (await p.reactions())[0]["withdrawn_hint"] == server.WITHDRAWN_OTHER_HINT
    assert not waits(ask) and asks.chosen_answers(ME)[ask] == "go"
    await p.inbox.close()


@pytest.mark.parametrize("emoji", ["+1", "-1"])
async def test_an_answer_heard_before_the_last_words_were_kept_can_be_taken_back(monkeypatch: pytest.MonkeyPatch,
                                                                                 emoji: str) -> None:
    """RT-6.11 step 3: the ask is open since before 0.133.0: only the SEEN key says the answer reached the agent."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, emoji, seq=60)
    await p.reactions()
    await p.inbox.close()
    path = asks._path(ME)
    path.write_text("".join(x for x in path.read_text().splitlines(True) if not x.startswith(("LAST=", "COUNTED="))))
    assert last_word(ask) is None and not waits(ask)
    p2 = process(monkeypatch)
    await p2.inbox.ensure_connected()
    await back(p2, ask, 61, emoji)
    assert said(await p2.reactions()) == [(emoji, BACK)] and waits(ask)
    await p2.inbox.close()


async def test_what_was_taken_back_on_a_settled_ask_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    p, ask = await world(monkeypatch)
    asks.add(ME, OTHER_ASK, "dembaca")
    p.inbox._note_back(asks.seen_key(OTHER_ASK, DEMBACA, "+1"), 5)
    p.inbox._note_back(asks.seen_key(ask, DEMBACA, "+1"), 6)
    assert len(p.inbox._taken_back) == 2
    asks.resolve(ME, OTHER_ASK)
    p.inbox._note_back(asks.seen_key(ask, DEMBACA, "-1"), 7)
    assert set(p.inbox._taken_back) == {asks.seen_key(ask, DEMBACA, "+1"), asks.seen_key(ask, DEMBACA, "-1")}
    await p.inbox.close()


def test_a_counted_answer_is_kept_until_another_word_of_its_person() -> None:
    """takenback.counted: an older or a same uncounted one changes nothing, another answer ends it."""
    asks.add(ME, MM_ASK, "dembaca")

    def kept() -> list[tuple[str, int]]:
        return [(w.answer, w.at) for w in asks.last_words(ME, asks.COUNTED).values()]

    for word, counts, want in [(asks.Word("yes", 10), True, [("yes", 10)]),
                               (asks.Word("no", 5), True, [("yes", 10)]),
                               (asks.Word("yes", 12), False, [("yes", 10)]),
                               (asks.Word("no", 14), False, []),
                               (asks.Word("no", 16), True, [("no", 16)])]:
        takenback.counted(ME, (MM_ASK, DEMBACA), word, counts)
        assert kept() == want
    had, others = takenback.standing(ME, MM_ASK, CAROL)
    assert not had and others.keys() == {DEMBACA}
    assert takenback.standing(ME, MM_ASK, DEMBACA) == (True, {}) and kept() == []


async def test_an_untrusted_persons_withdrawal_opens_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """It goes the way their reaction went (RT-6.16): information, gated where people are trusted, no approval
    of anyone else taken back."""
    p, ask = await world(monkeypatch)
    await p.thumb(ask, seq=600)
    await p.thumb(ask, seq=601, anchor="mallory")
    first = await p.reactions()
    assert sorted(i["from_trusted_human"] for i in first) == [False, True]
    await p.thumb(ask, seq=602, kind="unreaction", anchor="mallory")
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and item["from_trusted_human"] is False
    assert bool(item.get("gated")) is any(i.get("gated") for i in first)
    assert "open again" not in item["withdrawn_hint"] and not waits(ask)
    await p.inbox.close()


@pytest.mark.parametrize("counted", [True, False])
async def test_a_person_who_may_not_approve_now_opens_the_ask_only_with_an_answer_that_counted(
        monkeypatch: pytest.MonkeyPatch, counted: bool) -> None:
    """RT-6.11 step 3: judged at the hand-over, never again: a counted 👍 taken back opens the ask, whatever holds
    now; one that never counted opens nothing (here the ask is answered by hand)."""
    p, ask = await world(monkeypatch)
    approvers(monkeypatch, p, dembaca=counted)
    await p.thumb(ask, seq=600)
    await p.reactions()
    asks.answered(ME, ask)
    approvers(monkeypatch, p, dembaca=False)
    await back(p, ask, 601)
    (item,) = await p.reactions()
    assert item["withdrawn"] is True and item["not_approver"] is True and waits(ask) is counted
    assert item["withdrawn_hint"] == (server.WITHDRAWN_HINT if counted else server.WITHDRAWN_OTHER_HINT)
    await p.inbox.close()
