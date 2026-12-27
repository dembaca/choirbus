"""RT-6.65 steps 1 and 4 with RT-6.11 step 3 (#1660): what a person says while the session is off on an ask that is
still open and was answered before the session ended. The ask, its answer and both processes are the real ones: the
tool posts the ask, the answer is handed over, the process ends, and the next one reads its open asks from the asks
file (`nats_port._backlog_of`) and gets from its people consumer what the stream holds past the start it asked for.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest
from test_person_mention_while_off import (
    HOUR_MS,
    MM_COPY,
    MM_REPLY,
    STALE,
    Proc,
    Threads,
    ask_copy,
    back,
    ended,
    first,
    now_ms,
    post_body,
    reaction_body,
)
from test_nats_port import ME

from choirbus import asks, backlog, nats_port, natsbus, server
from choirbus.nats_port import parse_post_id

PEOPLE, CONSOLE = "bus.hu.home.dembaca", "bus.ans.home.dembaca"
Row = tuple[int, float, str, bytes]  # stream sequence, stored at (epoch s), subject, body


class Stream:
    """What the people consumer of home holds, and one open ask in it."""

    def __init__(self, ask: str) -> None:
        got = parse_post_id(ask)
        assert got is not None
        self.ask, self.seq = ask, got[1]
        self.rows: list[Row] = []

    def says(self, how: str, ago: float) -> None:
        """A person says `how` on the ask, `ago` s ago."""
        n = self.seq + 1 + len(self.rows)
        subject, body = PEOPLE, reaction_body(self.seq, how)
        if how == "back":
            body = reaction_body(self.seq, "+1", "unreaction")
        elif how in ("reply", "mention"):
            text = f"@{ME} wait, what about the tests?" if how == "mention" else "wait, what about the tests?"
            body = post_body(MM_REPLY, text, root=self.seq, mm_root=MM_COPY)
        elif how.startswith("console"):
            (card,) = [a for a in server._open_asks() if a.mm == self.ask]
            choice = how.removeprefix("console ")
            subject, body = CONSOLE, json.dumps({"v": 1, "kind": "answer", "ask": self.seq, "choice": choice,
                                                 "card": natsbus.ask_card_sha256(card), "name": "dembaca"}).encode()
        self.rows.append((n, time.time() - ago, subject, body))

    async def deliver(self, p: Proc, after: int) -> list[int]:
        """The consumer of `p`, started after `after`: what it delivered."""
        rows = [r for r in self.rows if r[0] > after]
        for n, (seq, at, subject, body) in enumerate(rows, 1):
            await p.deliver(seq, body, age=time.time() - at, pending=len(rows) - n, subject=subject)
        return [r[0] for r in rows]


async def answered(monkeypatch: pytest.MonkeyPatch, path: Path, how: str, end: str = "bye") -> tuple[Stream, Threads]:
    """Process 1: asks with the tool, gets the answer `how`, and ends clean, or is killed (`end` crash). The ask is
    still open, and answered."""
    history = Threads([])
    p1 = await first(monkeypatch, path, history)
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42 into main", human="dembaca",
                                            answers=["go", "no-go"]))
    s = Stream(str(out["ask"]))
    file, began = asks._path(ME), time.time() - 3600  # all of it an hour ago
    file.write_text(re.sub(rf"(?m)^(ASK={re.escape(s.ask)}) \d+", rf"\1 {int(began)}", file.read_text()))
    p1.backlog.live_from, p1.port._born_ms = began, int(began * 1000)
    del p1.port._where[s.seq]  # its post is an hour old, too: the memory of the port does not hold it
    s.says(how, 1500)
    await s.deliver(p1, 0)
    (item,) = await p1.items()
    assert item["answer"] == "yes"
    await p1.end(end)
    ended(path)
    assert backlog.load_marks(path).clean is (end == "bye") and backlog.load_marks(path).seq == {"home": s.seq + 1}
    assert s.ask in asks.open_asks(ME) and asks.waiting(ME) == []
    history.posts.append(ask_copy(s.ask, now_ms() - HOUR_MS))
    return s, history


async def returns(monkeypatch: pytest.MonkeyPatch, path: Path, s: Stream, history: Threads,
                  whole: bool = True) -> tuple[Proc, list[dict[str, Any]]]:
    """Process 2 and what its agent gets."""
    p2 = await back(monkeypatch, path, history)
    await s.deliver(p2, p2.backlog.starts()["home"])
    if whole:
        await p2.verdict()
    else:
        b = p2.backlog
        b.cut = (b.cuts_id, frozenset({"home"}))
        b.login_at = time.time() - backlog.SETTLE_SEC - 1
        p2.bus._see(time.time())
        await p2.bus._backlog_tick()
    return p2, await p2.items()


GIVEN = ["+1", "console go"]


@pytest.mark.parametrize("given", GIVEN)
async def test_a_quiet_return_tells_nothing_and_needs_no_wait(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                                              given: str) -> None:
    path = tmp_path / "m.json"
    s, history = await answered(monkeypatch, path, given)
    p2, items = await returns(monkeypatch, path, s, history)
    assert items == [] and p2.backlog.settled.is_set() and p2.backlog.whole
    assert asks.waiting(ME) == [] and backlog.load_marks(path).seq == {"home": s.seq + 1}
    await p2.end()


@pytest.mark.parametrize(("given", "then"), [("+1", "back"), ("+1", "-1"), ("+1", "console no"),
                                             ("console go", "-1"), ("console go", "console no")])
async def test_what_ends_the_answer_while_the_session_is_off_reaches_the_agent(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, given: str, then: str) -> None:
    path = tmp_path / "m.json"
    s, history = await answered(monkeypatch, path, given)
    s.says(then, 600)
    p2, items = await returns(monkeypatch, path, s, history)
    (item,) = items
    if then == "back":
        assert item["withdrawn"] is True and "answer" not in item and [a[0] for a in asks.waiting(ME)] == [s.ask]
    else:
        assert item["answer"] == "no" and item["from_trusted_human"] is True and item.get("replayed") is True
    assert backlog.load_marks(path).seq == {"home": s.seq + 2}
    await p2.end()


@pytest.mark.parametrize("end", ["bye", "crash"])
@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize("how", ["reply", "mention"])
async def test_a_reply_in_the_asks_thread_goes_by_the_rules_of_an_open_ask(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str, whole: bool, end: str) -> None:
    """Answered or not, as long as the ask is open: under the ask, `replayed`, not `stale`; of a backlog that is not
    whole nothing on an open ask comes, a mention of the agent neither (RT-6.65 step 8)."""
    path = tmp_path / "m.json"
    s, history = await answered(monkeypatch, path, "+1", end)
    s.says(how, 600)
    p2, items = await returns(monkeypatch, path, s, history, whole)
    assert p2.backlog.whole is whole
    got = [(i["kind"], i["post"]["root_id"], i["replayed"], i["from_trusted_human"], STALE in i) for i in items]
    assert got == ([("mention" if how == "mention" else "watched_channel", s.ask, True, True, False)] if whole else [])
    assert asks.waiting(ME) == [], "a reply ends no answer"
    await p2.end()


@pytest.mark.parametrize("then", ["back", "-1", "console no"])
async def test_after_a_crash_too(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, then: str) -> None:
    path = tmp_path / "m.json"
    s, history = await answered(monkeypatch, path, "+1", "crash")
    s.says(then, 600)
    p2, items = await returns(monkeypatch, path, s, history)
    assert [i.get("withdrawn") or i.get("answer") for i in items] == [True if then == "back" else "no"]
    await p2.end()


def test_the_asks_a_backlog_is_read_for(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every open ask to a person under 24 h, answered or not; no question to the crown, no permission prompt, no
    closed ask, none older."""
    now = time.time()
    for n, (human, ago) in enumerate([("dembaca", 60), ("dembaca", 60), ("dembaca", 60), ("-", 60), ("dembaca", 25 * 3600)]):
        asks.add("bot9", f"n1:home:{40 + n}", human, f"n1:home:{40 + n}", at=now - ago)
    asks.answered("bot9", "n1:home:41")
    asks.resolve("bot9", "n1:home:42")
    asks.add("bot9", "n1:home:50", "crown", "n1:home:50", at=now - 60, question="dembaca")
    assert "n1:home:50" in asks.open_asks("bot9") and "n1:home:50" in asks.questions("bot9")
    assert [a[0] for a in asks.waiting("bot9")] == ["n1:home:40", "n1:home:44"]
    assert nats_port._open_ask_seqs("bot9", now) == {"home": [40, 41]}
