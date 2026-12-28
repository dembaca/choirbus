"""RT-6.14 step 2 (#1787): the server puts `ANSWER` before an agent's first answer to a person's last post in
a thread, and leaves its intent out where the coordinator is to read it too."""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fakes import WORK
from test_nats_port import ALICE, BOB, ME, OTHER, FakeNats, arrive
from test_people_over_nats import _make

from choirbus import a2a, channel, gate, hookapi, lease, owners, questions, server, tasks, turnend
from choirbus.mmjson import post_of
from choirbus.model import Post
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Message, PersonEvent, PersonMessage

FYI = {"x_a2a_v": 1, "x_a2a_kind": "answer", "x_a2a_intent": "fyi"}
TO_CROWN = {"x_a2a_v": 1, "x_a2a_kind": "answer"}
PLAIN: dict[str, Any] = {}
NAMES = {ME: ME, "me-readable": ME, ALICE: ALICE, "alice-readable": ALICE, BOB: BOB}
Q = "q" * 26  # a person's top-level post
R = "r" * 26  # a person's later reply


class World:
    """One agent's server over a fake bus; `awake`: the home's roster, every name of an awake agent."""

    def __init__(self, port: NatsPort, fake: FakeNats) -> None:
        self.port, self.fake = port, fake
        self.awake = dict(NAMES)
        self.crown = False
        self.seq = 500

    async def person(self, text: str, mm: str = Q, *, root: int | None = None, mm_root: str = "",
                     where: str = "home", **over: Any) -> None:
        self.seq += 1
        await self.port._on_person(PersonEvent(where, "dembaca", self.seq, over.pop("at", time.time()), PersonMessage(
            "post", mm, "dembaca", text=text, mm_root=mm_root or None, root=root), **over))

    async def agent(self, name: str, seq: int, text: str, *, root: int | None = None, mm_root: str = "",
                    where: str = "home") -> None:
        await arrive(self.port, where, name, seq, Message("post", text, root=root, mm_root=mm_root or None))

    async def reply(self, text: str, root: str = Q, **kw: Any) -> tuple[str, dict[str, Any]]:
        """What went onto the bus: its text and its props `<prefix>a2a_*`."""
        out = await server.reply_as_bot(None, root, text, **kw)
        assert "refused" not in out, out
        return self.last()

    def last(self) -> tuple[str, dict[str, Any]]:
        sent = [s for s in self.fake.sent if s[0] in ("post", "post_mm")][-1]
        return sent[2], {k: v for k, v in (sent[4] or {}).items() if k.startswith("x_a2a_") and k != "x_a2a_crown"}


def _coordinator_wakes(sent: tuple[str, dict[str, Any]]) -> tuple[bool, bool]:
    """What the coordinator's host makes of the post as it was sent: the push, the listener."""
    text, props = sent
    post = post_of({"id": "z" * 26, "user_id": ME, "root_id": Q, "channel_id": WORK, "message": text, "create_at": 1_000,
                    "props": {"a2a": {k.removeprefix("x_a2a_"): v for k, v in props.items()}}})
    item = {"kind": "watched_channel", "post": {"message": text, "root_id": Q}, **server._agent_marks(gate.AGENT, post)}
    row = hookapi._slim(post, {ME}, set(), set())
    heard = turnend.wake([row], [], me=ALICE, username=ALICE, since_ms=0, coordinator=True, digest_sec=10 ** 9, now=1)
    return bool(channel.wake_reason(item, coordinator=True, in_my_thread=False)), heard["wake"]


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[World]:
    port, _, fake = _make()
    port._s = dataclasses.replace(port._s, guests=("other",))
    fake.switched.update({"home", "other"})
    fake.channel_ids = lambda: {"home": WORK, "other": OTHER}  # type: ignore[attr-defined]
    w = World(port, fake)
    monkeypatch.setattr(server, "_get_client", lambda: port)
    monkeypatch.setattr(server, "_inbox", None)
    monkeypatch.setattr(tasks, "live_roster", lambda: (ME, w.awake))
    monkeypatch.setattr(lease, "crown_held", lambda *_a, **_k: w.crown)

    async def here(*_a: Any, **_k: Any) -> bool:
        return w.crown

    async def foreign(_client: Any, ids: Any, **_k: Any) -> dict[str, str]:
        return {i: "someone" for i in ids if i == BOB}

    monkeypatch.setattr(lease, "crown_here", here)
    monkeypatch.setattr(owners, "foreign", foreign)

    async def trusted() -> dict[str, str]:
        return {"hu:dembaca": "dembaca"}

    monkeypatch.setattr(port, "trusted_humans", trusted)
    tasks.note_agents(NAMES)
    yield w
    tasks.note_agents({})


async def test_the_first_reply_gets_the_word_and_a_further_one_is_plain(world: World) -> None:
    await world.person("where are we?")
    assert await world.reply("half done") == ("`ANSWER` · half done", TO_CROWN)
    assert await world.reply("and the docs too") == ("and the docs too", PLAIN)
    await world.person("and now?", R, mm_root=Q)
    assert await world.reply("done") == ("`ANSWER` · done", TO_CROWN)


@pytest.mark.parametrize(("text", "awake", "props"), [
    ("@me-readable where are we?", True, FYI),
    ("@alice-readable where are we?", True, FYI),
    ("@alice-readable where are we?", False, TO_CROWN),  # for one gone somebody else answers (RT-6.21)
    ("where are we?", True, TO_CROWN),
])
async def test_it_is_fyi_only_where_the_person_named_an_agent_awake_then(world: World, text: str, awake: bool,
                                                                         props: dict[str, Any]) -> None:
    if not awake:
        del world.awake["alice-readable"], world.awake[ALICE]
    await world.person(text)
    world.awake = {} if awake else dict(NAMES)  # fixed as the question arrived
    assert await world.reply("half done") == ("`ANSWER` · half done", props)


@pytest.mark.parametrize(("starter", "props"), [
    (ALICE, FYI), (ME, FYI),
    (BOB, TO_CROWN),  # a foreign agent's thread is the coordinator's (RT-6.6 step 5)
])
async def test_a_question_in_an_awake_agents_thread_is_fyi(world: World, starter: str, props: dict[str, Any]) -> None:
    await world.agent(starter, 30, "`RESULT` · built")
    await world.person("really?", R, root=30, mm_root="m" * 26)
    assert await world.reply("yes", "n1:home:30") == ("`ANSWER` · yes", props)


async def test_a_question_in_a_sleeping_agents_thread_wakes_the_coordinator_too(world: World) -> None:
    del world.awake["alice-readable"], world.awake[ALICE]
    await world.agent(ALICE, 30, "`RESULT` · built")
    await world.person("really?", R, root=30, mm_root="m" * 26)
    assert await world.reply("yes", "n1:home:30") == ("`ANSWER` · yes", TO_CROWN)


@pytest.mark.parametrize("answered", [True, False])
async def test_a_persons_thread_is_the_named_agents_once_it_has_posted_there(world: World, answered: bool) -> None:
    await world.person("@alice-readable can you look?")
    if answered:
        await world.agent(ALICE, 31, "on it", mm_root=Q)
    await world.person("and?", R, mm_root=Q)
    assert (await world.reply("not mine"))[1] == (FYI if answered else TO_CROWN)


@pytest.mark.parametrize("answered", [True, False])
async def test_a_forwarded_thread_is_the_agents_it_went_to_once_it_has_posted_there(world: World,
                                                                                    answered: bool) -> None:
    await world.person("who can look?")
    await world.agent(ME, 31, "@alice-readable can", mm_root=Q)
    if answered:
        await world.agent(ALICE, 32, "looking", mm_root=Q)
    await world.person("and?", R, mm_root=Q)
    assert (await world.reply("not mine"))[1] == (FYI if answered else TO_CROWN)


async def test_the_coordinators_own_answer_is_fyi(world: World) -> None:
    await world.person("where are we?")
    world.crown = True
    assert await world.reply("half done") == ("👑 `ANSWER` · half done", FYI)


@pytest.mark.parametrize(("text", "kw", "sent"), [
    ("built", {"kind": "RESULT"}, "`RESULT` · built"),
    ("DONE · merged", {}, "`DONE` · merged"),
    ("PR #12 is up", {}, "PR #12 is up"),
    ("🙋 ask n1:home:9", {}, "🙋 ask n1:home:9"),
])
async def test_a_word_the_agent_chose_stays_and_uses_the_answer_up(world: World, text: str, kw: dict[str, Any],
                                                                   sent: str) -> None:
    await world.person("where are we?")
    assert (await world.reply(text, **kw))[0] == sent
    assert (await world.reply("more"))[0] == "more"


@pytest.mark.parametrize("word", ["ACK", "PROGRESS", "WAITING"])
async def test_a_word_for_work_uses_no_answer_up(world: World, word: str) -> None:
    await world.person("where are we?")
    await world.reply("on it", kind=word)
    assert (await world.reply("half done"))[0] == "`ANSWER` · half done"


async def test_a_reply_that_names_another_agent_stays_plain(world: World) -> None:
    await world.person("where are we?")
    assert await world.reply("@alice-readable can you say?") == ("@alice-readable can you say?", PLAIN)
    assert (await world.reply(f"I am @{ME}, half done"))[0] == f"`ANSWER` · I am @{ME}, half done"
    await world.person("and now?", R, mm_root=Q)
    assert await world.reply("half done, ask @alice-readable") == ("half done, ask @alice-readable", PLAIN)
    assert (await world.reply("more"))[0] == "more"  # that one was the answer, as the card has it


@pytest.mark.parametrize("kw", [{}, {"kind": "ANSWER"}])
@pytest.mark.parametrize("name", [ME, "me-readable"])
async def test_an_answer_with_the_agents_own_name_wakes_the_coordinator(
        world: World, monkeypatch: pytest.MonkeyPatch, name: str, kw: dict[str, Any]) -> None:
    """RT-6.14 step 8: the author's own name names no agent, whoever set the word."""
    monkeypatch.setattr(world.port, "own_alias", lambda: "me-readable")
    await world.person("who can look?")
    sent = await world.reply(f"I'm @{name}, not mine", **kw)
    assert sent == (f"`ANSWER` · I'm @{name}, not mine", TO_CROWN)
    assert _coordinator_wakes(sent) == (True, True)


async def test_an_answer_that_names_another_agent_too_is_that_agents(world: World) -> None:
    await world.person("who can look?")
    sent = await world.reply(f"I'm @{ME}, ask @alice-readable", kind="ANSWER")
    assert sent[1] == TO_CROWN and _coordinator_wakes(sent) == (False, False)


@pytest.mark.parametrize(("trusts", "closed", "props"), [
    ({"hu:dembaca": "dembaca"}, False, FYI),
    ({"hu:alice": "alice"}, False, TO_CROWN),
    ({}, True, TO_CROWN),  # trust closed: nobody is trusted
    ({}, False, FYI),  # the gate is off: the question reaches the agent
])
@pytest.mark.parametrize("in_thread", [False, True])
async def test_a_person_this_session_does_not_trust_asked_no_agent(
        world: World, monkeypatch: pytest.MonkeyPatch, trusts: dict[str, str], closed: bool, props: dict[str, Any],
        in_thread: bool) -> None:
    """RT-6.16: the gate holds that question back from the agent, so the coordinator reads the answer too."""
    async def trusted() -> dict[str, str]:
        return trusts

    async def is_closed() -> bool:
        return closed

    monkeypatch.setattr(owners, "configured", lambda: False)
    monkeypatch.setattr(world.port, "trusted_humans", trusted)
    monkeypatch.setattr(world.port, "trust_closed", is_closed)
    if in_thread:
        await world.agent(ME, 30, "`RESULT` · built")
        await world.person("really?", R, root=30, mm_root="m" * 26)
    else:
        await world.person("@me-readable where are we?")
    sent = await world.reply("half done", "n1:home:30" if in_thread else Q)
    assert sent == ("`ANSWER` · half done", props)
    assert _coordinator_wakes(sent) == ((props == TO_CROWN,) * 2)


async def test_for_all_agents_and_a_thread_without_a_known_question_stay_plain(world: World) -> None:
    await world.person("where are we?")
    assert (await world.reply("all: stop", to="all"))[0] == "all: stop"
    await world.agent(ALICE, 40, "the plan")
    assert await world.reply("fine", "n1:home:40") == ("fine", PLAIN)


async def test_the_word_passed_as_kind_is_taken(world: World) -> None:
    await world.person("@me-readable where are we?")
    assert await world.reply("half done", kind="answer") == ("`ANSWER` · half done", FYI)
    await world.agent(ALICE, 40, "the plan")
    assert await world.reply("fine", "n1:home:40", kind="ANSWER") == ("`ANSWER` · fine", TO_CROWN)
    assert (await world.reply("fine, @alice-readable", "n1:home:40", kind="ANSWER"))[1] == TO_CROWN


async def test_a_reply_by_post_message_gets_it_and_a_top_level_post_none(world: World) -> None:
    await world.person("where are we?")
    await server.post_as_bot(None, "a new plan")
    assert world.last() == ("a new plan", PLAIN)
    await server.post_as_bot(None, "half done", root_id=Q)
    assert world.last() == ("`ANSWER` · half done", TO_CROWN)


@pytest.mark.parametrize(("over", "sent"), [
    ({"off": "off"}, ("half done", PLAIN)),  # from while the session was off: not seen arriving
    ({"replayed": True}, ("`ANSWER` · half done", TO_CROWN)),  # late: who was awake then is not known
])
async def test_a_question_that_did_not_arrive_live(world: World, over: dict[str, Any],
                                                   sent: tuple[str, dict[str, Any]]) -> None:
    await world.person("@me-readable where are we?", **over)
    assert await world.reply("half done") == sent


async def test_in_another_channel_only_this_agent_counts_as_named(world: World) -> None:
    """The roster is the home's: whether an agent of it is in a guest channel is not known here."""
    await world.person("@alice-readable where are we?", where="other")
    assert (await world.reply("not mine", channel_id=OTHER))[1] == TO_CROWN | {"x_a2a_home": "home"}
    await world.person("@me-readable where are we?", R, mm_root=Q, where="other")
    assert (await world.reply("half done", channel_id=OTHER))[1] == FYI | {"x_a2a_home": "home"}


async def test_a_roster_that_cannot_be_read_leaves_it_to_the_coordinator(world: World,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> Any:
        raise RuntimeError("no roster")

    monkeypatch.setattr(tasks, "live_roster", broken)
    await world.person("@me-readable where are we?")
    assert await world.reply("half done") == ("`ANSWER` · half done", TO_CROWN)


async def test_a_reply_that_was_not_sent_uses_nothing_up(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    await world.person("where are we?")

    async def fails(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("no bus")

    with monkeypatch.context() as m:
        m.setattr(world.fake, "post_mm", fails)
        with pytest.raises(Exception, match="no bus"):
            await server.reply_as_bot(None, Q, "half done")
    assert (await world.reply("half done"))[0] == "`ANSWER` · half done"


def _post(pid: str, root: str = "") -> Post:
    return Post(id=pid, root_id=root, channel_id=WORK, user_id="hu:dembaca", message="?")


def test_the_memory_is_bounded_and_drops_the_oldest_question() -> None:
    kept = questions.Questions(most=2)
    ask: Callable[[], questions.Question] = lambda: questions.Question("dembaca", False)  # noqa: E731
    for pid in ("a", "b"):
        kept.arrived(_post(pid), ask())
    kept.arrived(_post("a2", "a"), ask())  # a new question in `a`: `b` is the oldest now
    kept.arrived(_post("c"), ask())
    assert [kept.of(i) is not None for i in ("a", "b", "c")] == [True, False, True]
    assert kept.root("a") == _post("a")


def test_the_answers_intent_is_left_out_only_when_asked() -> None:
    assert a2a.annotate("ANSWER · yes") == {"v": 1, "kind": "answer", "intent": "fyi"}
    assert a2a.annotate("ANSWER · yes", to_crown=True) == {"v": 1, "kind": "answer"}
    assert a2a.annotate("RESULT · yes", to_crown=True) == a2a.annotate("RESULT · yes")
    assert a2a.status("ANSWER") is None and a2a.state("ANSWER") is None


def test_an_answer_moves_no_task() -> None:
    """RT-6.14 step 3."""
    root = Post(id="t", channel_id=WORK, user_id=ALICE, message="TASK · x", kind="TASK", create_at=1)
    said = Post(id="1", root_id="t", channel_id=WORK, user_id=ME, message="`ANSWER` · y", kind="ANSWER", create_at=2)
    row = tasks.build([root, said], {ALICE: ALICE, ME: ME}, now_ms=3)[0]
    assert (row["status"], row.get("agent")) == ("open", None)
