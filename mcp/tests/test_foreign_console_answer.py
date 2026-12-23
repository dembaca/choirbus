"""A person's console answer to another session's ask (RT-6.11 step 8, #1405): kept for that
session's reads alone, as the post's `foreign_console_answers`. It wakes nothing and answers nothing
there; the asking session's own check is unchanged."""

from __future__ import annotations

import dataclasses
import json
import time
from typing import Any

import pytest
from fakes import WORK
from test_console_answer import ASK_ID, CARD, SEQ, World, _body
from test_nats_port import ALICE, ME
from test_natsbus import Rig, _api, _consumer_specs, until
from test_planb_piece1 import _record

from choirbus import a2a, asks, foreign_answers, server, slim, stats, tasks
from choirbus.events import ReactionEvent
from choirbus.nats_port import NatsEvents, NatsPort, ask_wire, person_id
from choirbus.natsbus import (
    AnswerEvent,
    ConsoleAnswer,
    Event,
    Message,
    NatsSettings,
    ask_card_sha256,
    decode_ask_record,
    encode_ask_record,
)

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
        return post.get("foreign_console_answers", [])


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
    assert row == {"by": row["by"], "choice": "yes", "at": row["at"], "trusted_human": True, "checked": "sender",
                   "not_checked": ["card"]}
    assert "dembaca" in row["by"]
    got = json.loads(await server.list_recent())
    (post,) = [p for p in got if p["id"] == THEIRS_ID]
    assert post["foreign_console_answers"] == [row]  # beside ask_card, which says what was approved
    assert "foreign_console_answers" not in post.get("ask_card", {})
    assert not {"answer", "chosen", "from_trusted_human"} & set(post.get("ask_card", {}))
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
    assert row["not_checked"] == ["card", "signature"] and "signed" not in row


async def test_an_ask_edited_after_the_answer_shows_no_choice(w: Foreign) -> None:
    await w.theirs()
    await w.console("go")
    mem = w.port._posts["home"]
    mem[THEIRS] = dataclasses.replace(mem[THEIRS], edit_at=int((T + 200) * 1000))
    (row,) = await w.rows()
    assert "choice" not in row


async def test_a_reaction_of_the_same_person_marks_the_row(w: Foreign) -> None:
    """RT-6.11 step 8: a console go and a 👎 in the chat stand in no known order: said so. A
    remark, or another person's reaction, marks nothing."""
    await w.theirs()
    await w.console("go")
    w.port._keep_reaction("home", THEIRS, "eyes", person_id("dembaca"), int(T * 1000))
    w.port._keep_reaction("home", THEIRS, "-1", person_id("mallory"), int(T * 1000))
    (row,) = await w.rows()
    assert "also_reacted" not in row
    w.port._keep_reaction("home", THEIRS, "-1", person_id("dembaca"), int((T + 200) * 1000))
    (row,) = await w.rows()
    assert row["also_reacted"] is True


async def test_a_reaction_by_the_bound_chat_account_marks_the_row_too(w: Foreign) -> None:
    w.fake.accounts["m" * 26] = "dembaca"
    await w.theirs()
    await w.console("go")
    w.port._keep_reaction("home", THEIRS, "-1", "m" * 26, int(T * 1000))
    (row,) = await w.rows()
    assert row["also_reacted"] is True


async def test_the_choice_is_cut_as_it_is_stored(w: Foreign) -> None:
    await w.theirs(["ü" * 5000, "no-go"])
    await w.console("go")
    (held,) = w.port._foreign._held.values()
    assert len(held.choice.encode()) <= foreign_answers.CHOICE_MAX + 3
    (row,) = await w.rows()
    assert row["choice"] == held.choice and len(json.dumps(row, ensure_ascii=False).encode()) < 500


async def test_more_than_four_answers_state_the_total(w: Foreign) -> None:
    await w.theirs()
    for n in range(5):
        await w.console("go", anchor=f"person{n}")
    got = json.loads(await server.get_thread(THEIRS_ID))["posts"]
    assert len(got[0]["foreign_console_answers"]) == 4 and got[0]["foreign_console_answers_total"] == 5
    await w.console("go", anchor="dembaca")
    (first, *_) = await w.rows()
    assert first["trusted_human"] is True


def test_on_overflow_the_untrusted_go_first() -> None:
    store = foreign_answers.ForeignAnswers()

    def put(n: int, trusted: bool) -> None:
        store.keep(f"n1:home:{n}", foreign_answers.ForeignAnswer("hu:a", "yes", n, False, trusted))
    put(0, True)
    put(1, False)
    for n in range(2, foreign_answers.MAX_KEPT):
        put(n, True)
    put(foreign_answers.MAX_KEPT, True)
    assert store.of("n1:home:0") and not store.of("n1:home:1")
    put(foreign_answers.MAX_KEPT + 1, True)
    assert not store.of("n1:home:0")  # no untrusted one left: the oldest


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


async def test_against_a_real_server_the_asker_is_told_and_another_session_reads_it(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two sessions on one nats-server: alice asks, bob reads the ask. One console answer reaches
    both people consumers: alice gets the reaction as before, bob only the row, and no event."""
    alice, bob = await _session(rig, "alice"), await _session(rig, "bob")
    monkeypatch.setattr(stats, "bot_id", lambda: rig.names["alice"])
    alice[0].ask_source = server._open_asks
    bob[0].ask_source = lambda: []
    try:
        prefix = alice[0]._s.props_prefix
        fields = [{"title": "Answer", "value": "👍 = go · 👎 = no-go"}]
        note = {f"{prefix}a2a_kind": a2a.ASK, f"{prefix}a2a_v": 1}
        wire = note | ask_wire({"attachments": [{"fields": fields}]}, "@dembaca merge it?", prefix)
        bus = alice[0]._live()
        assert bus is not None
        await bus.post("home", "@dembaca merge it?", None, wire)  # past the port's wait for the bridge
        await until(lambda: bool(bob[0]._posts.get("home")), what="alice's ask at bob")
        ((seq, sent),) = bob[0]._posts["home"].items()
        await until(lambda: seq in alice[0]._posts.get("home", {}), what="alice's own ask")
        asks.add(rig.names["alice"], sent.id, "dembaca", sent.id, title="Merge?", answers=["go", "no-go"], card=CARD)
        (shown,) = decode_ask_record(encode_ask_record(alice[0]._asks(), int(time.time()), home="home"),
                                     home="home").asks
        await rig.admin.publish("bus.ans.home.dembaca", _body(ask=seq, card=ask_card_sha256(shown)))
        await rig.admin.flush()
        await until(lambda: any(isinstance(e, ReactionEvent) for e in _queued(alice[1])), what="alice's reaction")
        await until(lambda: bool(bob[0]._foreign.of(sent.id)), what="bob's row")
        read = await slim.post(bob[0], bob[0]._posts["home"][seq])
        (row,) = read["foreign_console_answers"]
        assert row["choice"] == "go" and row["not_checked"] == ["card"]
        assert not [e for e in _queued(bob[1]) if isinstance(e, ReactionEvent)]
        assert not bob[0]._reacts and not alice[0]._foreign.of(sent.id)
    finally:
        for port, q in (alice, bob):
            await q.close()
            await port.stop()


def _queued(q: NatsEvents) -> list[Any]:
    assert q._queue is not None
    return list(q._queue._queue)  # type: ignore[attr-defined]


async def _session(rig: Rig, who: str) -> tuple[NatsPort, NatsEvents]:
    """A session of `who` on the rig's home, with the login service's consumers."""
    name = rig.names[who]
    for stream, cname, cfg in _consumer_specs(name, ["home"], {}):
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{cname}", {"stream_name": stream, "config": cfg})
    hu = {"durable_name": f"{name}_hu_home", "deliver_subject": f"deliver.{name}.hu.home", "ack_policy": "none",
          "deliver_policy": "new", "filter_subjects": ["bus.hu.home.*", "bus.ans.home.*"],
          "metadata": {"agent": name}}
    await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.BUS.{name}_hu_home", {"stream_name": "BUS", "config": hu})
    port = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                    bus_options={"heartbeat_sec": 0.2})
    q = NatsEvents(port)
    await _record(rig, who, {"home": WORK})
    await port.start(rig.logins[who], owner=who)
    await q.open()
    return port, q
