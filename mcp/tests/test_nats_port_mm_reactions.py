"""RT-6.62 steps 7 and 9 (#807): an agent's 👀 on a person's post (a Mattermost id) reaches the other agents'
reads. It comes over NATS (plan B piece 7, RT-6.42 step 13); the bridge's history leaves out every bot's reaction
(#845), so the port keeps what came, per channel, and `reactions`, `thread` and `posts_after` show it beside the
history's. The real NatsPort; only the bridge's history is faked."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from fakes import WORK
from reply_world import HUMAN, PERSON_POST, _world
from test_natsbus import _reply, _unit_bus

from test_crown_nats import NAME_A, NAME_ME
from test_pattern_open_call import OWNER_POST, at, judged_as, three  # noqa: F401 — the fixture
from test_pattern_crown import alices_host, w  # noqa: F401 — the fixtures; alice's host is autouse in this module too
from unsigned_world import ALICE

from choirbus import a2a, lease, nats_port, opencall
from choirbus.model import Mark
from choirbus.nats_port import NatsPort
from choirbus.natsbus import Event, Message

OTHER = "b" * 25  # another agent of the home
EYES = "eyes"


def _row(**kw: Any) -> dict[str, Any]:
    return {"id": PERSON_POST, "channel_id": WORK, "user_id": HUMAN, "root_id": "", "message": "anyone free?",
            "create_at": int(time.time() * 1000) - 5000, "anchor": "dembaca",
            "metadata": {"reactions": []}} | kw


def _serve(port: NatsPort, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> None:
    async def history(channel: str, *, thread: str = "", **_kw: Any) -> Any:
        return ({"v": 1, "channel": channel, "channel_id": WORK, "thread": thread or ""},
                [r for r in rows if not thread or thread in (r["id"], r["root_id"])])
    monkeypatch.setattr(port, "_history", history)
    monkeypatch.setattr(port, "_piece5", lambda ch: ch == "home")
    port._note_mm(PERSON_POST, "home")


async def _react(port: NatsPort, kind: str = "reaction", *, by: str = OTHER, ch: str = "home",
                 post: str = PERSON_POST, emoji: str = EYES) -> None:
    await port._on_event(Event(ch, by, 900, time.time(), Message(kind, emoji=emoji, mm_ref=post)))


def _eyes(reactions: Any) -> set[str]:
    return {r.user_id for r in reactions if r.emoji_name == EYES}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> NatsPort:
    port, _inner, _fake = _world(monkeypatch)
    _serve(port, monkeypatch, [_row()])
    port._saw_mm(PERSON_POST, "home")
    monkeypatch.setattr(opencall, "counted", lambda taker, author: taker == OTHER)
    return port


async def test_another_agents_eyes_on_a_persons_post_take_the_open_call(world: NatsPort) -> None:
    """RT-6.62 step 7: the first agent's 👀 shows in every read, so the next agent's server finds the call taken."""
    post = (await world.thread(PERSON_POST)).posts[0]
    assert not await opencall.taken(world, post)
    await _react(world)
    assert _eyes(await world.reactions(PERSON_POST)) == {OTHER}
    assert _eyes((await world.thread(PERSON_POST)).posts[0].reactions) == {OTHER}
    (got,) = [p for p in await world.posts_after(0) if p.id == PERSON_POST]
    assert _eyes(got.reactions) == {OTHER}  # what the watch (stall.watch_check) reads
    assert await opencall.taken(world, post)


async def test_an_unreaction_takes_it_back_by_its_own_sender_only(world: NatsPort) -> None:
    post = (await world.thread(PERSON_POST)).posts[0]
    await _react(world)
    await _react(world, "unreaction", by="c" * 25)  # another sender's removal removes nothing of OTHER's
    assert await opencall.taken(world, post)
    await _react(world, "unreaction")
    assert _eyes(await world.reactions(PERSON_POST)) == set()
    assert not await opencall.taken(world, post)
    assert world._mm_reacts == {}


async def test_no_duplicate_beside_the_historys_own(world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reaction the history carries too (a person's, or one a newer bridge names) is shown once."""
    _serve(world, monkeypatch, [_row(metadata={"reactions": [
        {"emoji_name": EYES, "create_at": 1, "user_id": HUMAN, "anchor": "dembaca"}]})])
    await _react(world)
    await _react(world)  # a repeat
    got = await world.reactions(PERSON_POST)
    assert sorted(r.user_id for r in got) == sorted(["hu:dembaca", OTHER])


async def test_a_reaction_before_its_post_is_kept_for_that_channel_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """The 👀 may come before the person's post (two paths): kept, not told, and read only in its own channel."""
    port, _inner, _fake = _world(monkeypatch)
    _serve(port, monkeypatch, [_row()])
    await _react(port)  # the session has not seen the post yet
    assert OTHER not in port._mm_reactors.get("home", set())  # not told as live
    assert _eyes(await port.reactions(PERSON_POST)) == {OTHER}
    assert port._with_kept_mm("guest", PERSON_POST, ()) == []  # another channel's read shows none
    await _react(port, ch="lobby", post="g" * 26)  # a channel without the piece: nothing kept
    assert ("lobby", "g" * 26) not in port._mm_reacts


async def test_the_sender_is_the_subjects_never_the_bodys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The NATS bus names the sender by the subject's last token; a body that claims another sender changes
    nothing."""
    bus, events = _unit_bus()
    port, _inner, _fake = _world(monkeypatch)
    body = json.dumps({"v": 1, "kind": "reaction", "text": "", "root": None, "ref": None, "emoji": EYES,
                       "props": {}, "mm_ref": PERSON_POST, "sender": "mallory", "from": "mallory"}).encode()
    await bus._on_deliver("home", f"bus.ch.home.{OTHER}", _reply(bus, "home", 7, 1), body)
    for ev in events:
        await port._on_event(ev)
    assert [e.sender for e in events] == [OTHER]
    assert {uid for (_e, uid) in port._mm_reacts.get(("home", PERSON_POST), {})} <= {OTHER}
    assert all("mallory" not in uid for b in port._mm_reacts.values() for (_e, uid) in b)


async def test_the_keep_is_bounded_by_posts_and_age(world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    old = time.time() - nats_port.MM_REACTS_SEC - 60
    await world._on_event(Event("home", OTHER, 901, old, Message("reaction", emoji=EYES, mm_ref=PERSON_POST)))
    assert _eyes(await world.reactions(PERSON_POST)) == set()  # past its day: not read
    await _react(world, post="f" * 26)
    assert ("home", PERSON_POST) not in world._mm_reacts  # and dropped at the next keep
    monkeypatch.setattr(nats_port, "MM_REACTS_MAX", 3)
    for i in range(5):
        await _react(world, post=chr(ord("a") + i) * 26)
    assert [mm for _ch, mm in world._mm_reacts] == [c * 26 for c in "cde"]  # the oldest went first


async def test_one_sender_cannot_push_out_anothers_eyes(world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """The keep is bounded per sender too: one agent's reactions on many made-up posts push out its own oldest,
    never another agent's 👀."""
    monkeypatch.setattr(nats_port, "MM_REACTS_MAX", 5)
    monkeypatch.setattr(nats_port, "MM_REACTS_PER_SENDER", 2, raising=False)
    await _react(world)
    flood = "c" * 25
    for i in range(10):
        await _react(world, by=flood, post=chr(ord("f") + i) * 26)
    assert _eyes(await world.reactions(PERSON_POST)) == {OTHER}
    assert [mm for _ch, mm in world._mm_reacts if mm != PERSON_POST] == ["n" * 26, "o" * 26]


async def test_a_senders_overflow_drops_only_its_own_reactions_on_a_shared_post(
        world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """Past MM_REACTS_PER_SENDER posts a sender loses only its own reactions on its least recently touched post:
    another agent's 👀 on that post stays."""
    monkeypatch.setattr(nats_port, "MM_REACTS_PER_SENDER", 2, raising=False)
    flood = "c" * 25
    await _react(world, by=flood)
    await _react(world)
    for post in ("f" * 26, "g" * 26):
        await _react(world, by=flood, post=post)
    assert world._mm_reacts[("home", PERSON_POST)].keys() == {(EYES, OTHER)}
    assert _eyes(await world.reactions(PERSON_POST)) == {OTHER}


async def test_a_post_keeps_at_most_max_reactions_and_a_kept_one_is_renewed(
        world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """At most MAX_REACTIONS distinct (emoji, sender) per post: a further sender's is not kept; a sender already
    kept is renewed."""
    monkeypatch.setattr(nats_port, "MAX_REACTIONS", 2)
    for by in (OTHER, "c" * 25, "d" * 25):
        await _react(world, by=by)
    assert _eyes(await world.reactions(PERSON_POST)) == {OTHER, "c" * 25}
    before = world._mm_reacts[("home", PERSON_POST)][(EYES, OTHER)]
    await world._on_event(Event("home", OTHER, 902, time.time() + 5, Message("reaction", emoji=EYES,
                                                                              mm_ref=PERSON_POST)))
    assert world._mm_reacts[("home", PERSON_POST)][(EYES, OTHER)] > before


async def test_each_read_shows_a_kept_reaction_once(world: NatsPort) -> None:
    """The reads merge the kept reactions with what they read: each shows an agent's 👀 once, also where the
    read already has it."""
    await _react(world)
    await _react(world)
    (listed,) = [p for p in await world.posts_after(0) if p.id == PERSON_POST]
    for got in (await world.reactions(PERSON_POST), (await world.thread(PERSON_POST)).posts[0].reactions,
                listed.reactions):
        assert [r.user_id for r in got if r.emoji_name == EYES] == [OTHER]
    from choirbus.model import Reaction
    read = [Reaction(OTHER, PERSON_POST, EYES, create_at=1)]
    assert [r.user_id for r in world._with_kept_mm("home", PERSON_POST, read)] == [OTHER]


async def test_a_kept_reaction_past_its_day_is_not_read(world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """The age bound holds at the read too, not only at the next keep."""
    await _react(world)
    later = time.time() + nats_port.MM_REACTS_SEC + 60
    monkeypatch.setattr(nats_port.time, "time", lambda: later)
    assert ("home", PERSON_POST) in world._mm_reacts  # no keep since: still held
    assert world._with_kept_mm("home", PERSON_POST, ()) == []


async def test_an_unreadable_history_still_shows_the_kept_reactions(world: NatsPort,
                                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed history read gives no reactions of the bridge's, but the kept agents' ones still."""
    await _react(world)

    async def broken(*_a: Any, **_kw: Any) -> Any:
        raise RuntimeError("the bridge did not answer")
    monkeypatch.setattr(world, "_history", broken)
    assert _eyes(await world._history_reactions("home", PERSON_POST)) == {OTHER}


async def test_a_post_touched_again_is_kept_longest(world: NatsPort, monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond MM_REACTS_MAX the least recently touched post goes first: one reacted on again moves to the end."""
    monkeypatch.setattr(nats_port, "MM_REACTS_MAX", 3)
    for c in "abc":
        await _react(world, post=c * 26)
    await _react(world, by="c" * 25, post="a" * 26)
    await _react(world, post="d" * 26)
    assert [mm for _ch, mm in world._mm_reacts] == [c * 26 for c in "cad"]


# --- the open call itself (RT-6.62 step 7): the first agent's 👀 over NATS keeps the call with it ------------------

@pytest.mark.parametrize("sign", ["eyes", "nothing"])
async def test_the_first_agents_eyes_keep_a_persons_call_from_the_second(
        three: Any, monkeypatch: pytest.MonkeyPatch, sign: str) -> None:  # noqa: F811 — the fixture
    """agent-a, first in the order, marks the owner's post (a Mattermost id) 👀 over NATS: at this agent's server,
    next in the order, the look after 30 s finds it taken through the real NatsPort's reads (no pass-on, no
    wake); without the 👀 this agent is due."""
    port, _inner, _fake = _world(monkeypatch)
    _serve(port, monkeypatch, [_row(anchor=ALICE)])
    port._saw_mm(PERSON_POST, "home")
    post = (await port.thread(PERSON_POST)).posts[0]
    assert post.user_id == OWNER_POST
    if sign == "eyes":
        await _react(port, by=NAME_A, emoji=a2a.receipt_reaction(Mark.SEEN))
    assert judged_as(three, NAME_ME, post) == ""
    want = opencall.TAKEN if sign == "eyes" else opencall.PASSED
    assert await opencall.step(port, post, at(post, 31)) == want
    assert (lease.plain_wake(NAME_ME, post.user_id, post) == lease.WAKE_OPEN) == (sign == "nothing")
