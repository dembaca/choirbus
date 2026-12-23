"""A person's console answer to another session's ask (RT-6.11 step 8, #1405): kept for that
session's reads alone, as `ask_card.foreign_console_answers`. It wakes nothing and answers nothing
there; the asking session's own check is unchanged."""

from __future__ import annotations

import dataclasses
import json
import time
from typing import Any

import pytest
from test_console_answer import ASK_ID, SEQ, World
from test_nats_port import ALICE, ME

from choirbus import a2a, asks, foreign_answers, server, tasks
from choirbus.nats_port import person_id
from choirbus.natsbus import AnswerEvent, ConsoleAnswer, Event, Message

THEIRS = 90
T = float(int(time.time()) - 600)
THEIRS_ID = f"n1:home:{THEIRS}"


class Foreign(World):
    """A session that did not ask: ALICE's ask THEIRS stands in its memory."""

    async def theirs(self, answers: list[str] | None = None, **other: Any) -> None:
        """ALICE's ask THEIRS; `other` sets its seq, sender, kind or time."""
        seq, sender, kind, at = ({"seq": THEIRS, "sender": ALICE, "kind": a2a.ASK, "at": T} | other).values()
        note = {f"{self.port._s.props_prefix}a2a_kind": kind, f"{self.port._s.props_prefix}a2a_v": 1}
        props: dict[str, Any] = dict(note)
        if answers:
            fields = [{"title": "Answer", "value": " · ".join(f"{m} = {a}" for m, a in zip(("👍", "👎"), answers, strict=False))}]
            props[f"{self.port._s.props_prefix}ask_card"] = json.dumps([{"fields": fields}])
        await self.port._on_event(Event(
            "home", sender, seq, at, Message("post", "merge it?", props=props)))

    async def console(self, choice: str = "go", **other: Any) -> None:
        """A person's console answer to THEIRS; `other` sets its anchor, seq, time or proof."""
        anchor, seq, at, proof = ({"anchor": "dembaca", "seq": THEIRS, "at": T + 100, "proof": b""} | other).values()
        self._seq += 1
        await self.port._on_console_answer(AnswerEvent(
            "home", anchor, self._seq, at, ConsoleAnswer(seq, choice, "a" * 64, proof)))

    async def rows(self, pid: str = THEIRS_ID) -> list[dict[str, Any]]:
        got = json.loads(await server.get_thread(pid))["posts"]
        (post,) = [p for p in got if p["id"] == pid]
        return post.get("ask_card", {}).get("foreign_console_answers", [])


@pytest.fixture
async def w(monkeypatch: pytest.MonkeyPatch) -> Any:
    w = Foreign(monkeypatch, ask=False)
    await w.inbox.ensure_connected()
    yield w
    await w.inbox.close()


async def test_another_session_reads_the_answer_at_the_ask(w: Foreign) -> None:
    """RT-6.11 step 8: get_thread and list_recent show who answered what, never `answer`,
    `chosen` or `from_trusted_human`."""
    await w.theirs()
    await w.console("go")
    (row,) = await w.rows()
    assert row == {"by": row["by"], "choice": "yes", "at": row["at"], "trusted_human": True, "checked": "sender"}
    assert "dembaca" in row["by"]
    got = json.loads(await server.list_recent())
    (post,) = [p for p in got if p["id"] == THEIRS_ID]
    assert post["ask_card"]["foreign_console_answers"] == [row]
    assert not {"answer", "chosen", "from_trusted_human"} & set(post["ask_card"])
    assert "reactions" not in post


async def test_it_wakes_nothing_and_answers_nothing(w: Foreign) -> None:
    """RT-6.11 step 8: no event, no unread change, the ask stays open for open_asks and the stall
    check, which read the posts' reactions."""
    await w.theirs()
    await w.items(timeout=0.3)  # the ask's own delivery
    await w.console("go")
    assert await w.items(timeout=0.3) == []
    posts = await w.port.channel_posts((await w.port._people_map())["home"])
    (post,) = [p for p in posts if p.id == THEIRS_ID]
    assert post.reactions == () and not w.port._reacts
    (found,) = tasks.open_asks(posts, {person_id("dembaca"): "dembaca"}, {person_id("dembaca"): "dembaca"},
                              set(), await w.port.unapproved(posts))
    assert found["ask"] == THEIRS_ID
    assert asks.chosen_answers(ME) == {}


@pytest.mark.parametrize("choice,shown", [("go", "go"), ("no", "no-go"), ("A", None)])
async def test_the_choice_is_the_asks_answer_or_none(w: Foreign, choice: str, shown: str | None) -> None:
    await w.theirs(["go", "no-go"])
    await w.console(choice)
    (row,) = await w.rows()
    assert row.get("choice") == shown


async def test_a_later_answer_replaces_the_earlier_one(w: Foreign) -> None:
    await w.theirs()
    await w.console("go", at=T + 100)
    await w.console("no", at=T + 200)
    await w.console("go", at=T + 150)  # an older one delivered again
    (row,) = await w.rows()
    assert row["choice"] == "no"


async def test_an_untrusted_person_is_shown_as_such(w: Foreign) -> None:
    await w.theirs()
    await w.console("go", anchor="mallory")
    (row,) = await w.rows()
    assert row["trusted_human"] is False


async def test_a_signature_is_noted_and_not_checked(w: Foreign) -> None:
    await w.theirs()
    await w.console("go", proof=b"not a signature")
    (row,) = await w.rows()
    assert row["signature"] == "present, not checked here" and "signed" not in row


async def test_an_ask_edited_after_the_answer_shows_no_choice(w: Foreign) -> None:
    await w.theirs()
    await w.console("go")
    mem = w.port._posts["home"]
    mem[THEIRS] = dataclasses.replace(mem[THEIRS], edit_at=int((T + 200) * 1000))
    (row,) = await w.rows()
    assert "choice" not in row


@pytest.mark.parametrize("case", ["not an ask", "my own post", "answer before the post", "no such post"])
async def test_nothing_is_kept_for_these(w: Foreign, case: str) -> None:
    await w.theirs(kind="result" if case == "not an ask" else a2a.ASK,
                   sender=ME if case == "my own post" else ALICE)
    await w.console("go", seq=THEIRS + 1 if case == "no such post" else THEIRS,
                    at=T - 1000 if case == "answer before the post" else T + 100)
    assert not w.port._foreign._held


async def test_the_askers_own_resolved_ask_keeps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The asker's path is unchanged: a reaction for its open ask, nothing kept beside it."""
    w = Foreign(monkeypatch)
    try:
        await w.inbox.ensure_connected()
        await w.theirs(seq=SEQ, sender=ME, at=time.time())
        await w.answer("go")
        assert not w.port._foreign._held and w.port._reacts[SEQ]
        asks.resolve(ME, ASK_ID)
        await w.answer("go", card="a" * 64)
        assert not w.port._foreign._held
    finally:
        await w.inbox.close()


def test_the_store_is_bounded_the_oldest_dropped() -> None:
    store = foreign_answers.ForeignAnswers()
    for i in range(foreign_answers.MAX_KEPT + 3):
        store.keep(f"n1:home:{i}", foreign_answers.ForeignAnswer("hu:a", "yes", i, False))
    assert len(store._held) == foreign_answers.MAX_KEPT
    assert not store.of("n1:home:2") and store.of("n1:home:3")


@pytest.mark.parametrize("choice,answers,text", [
    ("go", [], "yes"), ("no", [], "no"), ("C", ["x", "y", "z"], "z"), ("D", ["x", "y", "z"], ""),
    ("go", ["x", "y", "z"], ""), ("A", [], ""), ("", ["x", "y", "z"], "")])
def test_choice_text(choice: str, answers: list[str], text: str) -> None:
    assert foreign_answers.choice_text(choice, answers) == text
