"""The bridge's headers on a person's post (RT-6.42 step 1, RT-6.13 step 7, RT-6.67 step 7, RT-6.11): `Cb-Edited`
on a post the catch-up read after it was edited, `Cb-Written` on a person's DM, `Cb-Prompt-Written` on the
answer to a prompt's request; Mattermost's times, never in the body. A host reads them only past the subject
check of `<bus>.hu`, where the bridge alone may publish; an edited post shows edited and approves nothing, and a
yes to a prompt counts only when Mattermost says it was written after the prompt."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ask_world import MM_COPY, _person, _world
from fakes import WORK, FakeChat
from test_nats_port import ME, make
from test_natsbus import T0, FakeMsg, _reply, _unit_bus, attested
from test_people_over_nats import MM1, _hu_reply

from choirbus import a2a, asks, channel, compose, natsbus, permission, promptrelay, remind, requests, server, slim, tasks
from choirbus.model import Post
from choirbus.nats_port import NatsEvents, NatsPort, _person_dm_post, parse_post_id
from choirbus.natsbus import (
    DM_SINCE,
    EDITED_HEADER,
    PROMPT_WRITTEN_HEADER,
    WRITTEN_HEADER,
    PersonEvent,
    PersonMessage,
    encode,
    header_ms,
)
from choirbus.websocket_inbox import WebSocketInbox

#: the skill an agent loads (skills/choirbus)
_SKILL_DIR = Path(server.__file__).resolve().parents[3] / "skills" / "choirbus"

TIMES = {EDITED_HEADER: "1700000001500", WRITTEN_HEADER: "1700000001000"}


def _post(**kw: Any) -> bytes:
    return json.dumps({"v": 1, "kind": "post", "text": "yes, go ahead", "name": "dembaca", "mm": MM1,
                       "files": 0} | kw).encode()


# --- the headers, read only where the bridge alone sends ---------------------------------------

def test_a_header_is_a_positive_decimal_or_nothing() -> None:
    """RT-6.42 step 1: a time is a positive decimal of at most 16 digits under the exact name; anything else is 0."""
    assert header_ms({EDITED_HEADER: "1500"}, EDITED_HEADER) == 1500
    assert header_ms({EDITED_HEADER: "9" * 16}, EDITED_HEADER) == int("9" * 16)
    for bad in ("0", "-1", "015", "1e3", " 15", "15 ", "9" * 17, "", "abc"):
        assert header_ms({EDITED_HEADER: bad}, EDITED_HEADER) == 0, bad
    assert header_ms({"cb-edited": "1500"}, EDITED_HEADER) == 0  # names are case-sensitive, as the bridge writes them
    assert header_ms(None, EDITED_HEADER) == 0 and header_ms({}, EDITED_HEADER) == 0


async def test_a_persons_post_on_hu_takes_the_bridges_times_a_reaction_none() -> None:
    """RT-6.42 step 1: `<bus>.hu.<home>.<anchor>` is the bridge's alone: its headers' times go onto the post."""
    people: list[PersonEvent] = []
    bus, _ = _unit_bus()
    attested(bus, T0)  # what people send waits for the session's own attestation (RT-6.42 step 9a)
    bus._on_person = people.append
    n = bus.name
    await bus._person_handler("home")(FakeMsg("bus.hu.home.dembaca", _hu_reply(n, "home", 10, 1), _post()))
    msg = FakeMsg("bus.hu.home.dembaca", _hu_reply(n, "home", 11, 2), _post(mm="b" * 26))
    msg.headers = TIMES  # type: ignore[attr-defined]
    await bus._person_handler("home")(msg)
    reaction = FakeMsg("bus.hu.home.dembaca", _hu_reply(n, "home", 12, 3),
                       json.dumps({"v": 1, "kind": "reaction", "emoji": "+1", "name": "dembaca", "mm": MM1}).encode())
    reaction.headers = TIMES  # type: ignore[attr-defined]
    await bus._person_handler("home")(reaction)
    assert [(e.message.edit_at, e.message.mm_at) for e in people] == [
        (0, 0), (1700000001500, 1700000001000), (0, 0)]


async def test_the_headers_on_an_answer_a_remark_or_an_agents_message_change_nothing() -> None:
    """RT-6.42 step 1, RT-6.11 step 8: the bridge's headers count on `<bus>.hu` alone. On a console answer
    (`<bus>.ans`, the same consumer), a remark (`<bus>.note`, the same), an agent's DM (`<bus>.dm`, the DM consumer) or an agent's
    post (`<bus>.ch`) they are never read: what is handed on is what is handed on without them."""
    bus, events = _unit_bus()
    attested(bus, T0)  # what people send waits for the session's own attestation (RT-6.42 step 9a)
    n = bus.name
    handed: list[Any] = []

    async def hand(d: Any, **_kw: Any) -> None:
        handed.append(d)
    bus._hand_person = hand  # type: ignore[method-assign]
    answer = json.dumps({"v": 1, "kind": "answer", "ask": 7, "choice": "go", "card": "a" * 64,
                         "name": "Ann"}).encode()
    for seq, (subject, data) in enumerate([("bus.ans.home.dembaca", answer), ("bus.note.home.dembaca", _post()),
                                           ("bus.hu.home.dembaca", _post())], start=20):
        msg = FakeMsg(subject, _hu_reply(n, "home", seq, seq - 19), data)
        msg.headers = TIMES  # type: ignore[attr-defined]
        await bus._person_handler("home")(msg)
    assert [(d.answer, d.remark, d.times) for d in handed] == [
        (True, False, (0, 0)), (False, True, (0, 0)), (False, False, (1700000001500, 1700000001000))]

    dm = encode(natsbus.Message("post", "yes, go ahead"))
    plain = FakeMsg(f"bus.dm.{n}.agent-x", _reply(bus, DM_SINCE, 30, 1), dm)
    await bus._handler(DM_SINCE)(plain)
    marked = FakeMsg(f"bus.dm.{n}.agent-x", _reply(bus, DM_SINCE, 31, 2), dm)
    marked.headers = TIMES  # type: ignore[attr-defined]
    await bus._handler(DM_SINCE)(marked)
    post = FakeMsg("bus.ch.home.agent-x", _reply(bus, "home", 40, 1), dm)
    post.headers = TIMES  # type: ignore[attr-defined]
    await bus._handler("home")(post)
    assert [e.message for e in events] == [events[0].message] * 3
    assert not any(hasattr(e.message, "edit_at") for e in events)


async def test_a_persons_dm_takes_the_bridges_times_on_the_dm_lane() -> None:
    """RT-6.67 step 7: `<bus>.hu.dm.<name>.<anchor>` is the bridge's alone, on the DM consumer: its times go onto
    the post."""
    got: list[PersonEvent] = []
    bus, _ = _unit_bus()
    attested(bus, T0)  # what people send waits for the session's own attestation (RT-6.42 step 9a)
    bus.on_person_dm = got.append
    msg = FakeMsg(f"bus.hu.dm.{bus.name}.dembaca", _reply(bus, DM_SINCE, 50, 1), _post())
    msg.headers = TIMES  # type: ignore[attr-defined]
    await bus._handler(DM_SINCE)(msg)
    (ev,) = got
    assert (ev.anchor, ev.message.edit_at, ev.message.mm_at) == ("dembaca", 1700000001500, 1700000001000)
    post = _person_dm_post(ev, "n1:@dm:50", "hu:dembaca")
    assert post.edit_at == 1700000001500 and post.raw["edit_at"] == 1700000001500


def test_a_held_post_keeps_its_times_for_a_replay() -> None:
    """RT-6.65: the delivery keeps its times, so a post read back or handed on later is still edited."""
    bus, _ = _unit_bus()
    ack = natsbus.parse_ack(_hu_reply(bus.name, "home", 60, 1), natsbus.BUS_STREAM, f"{bus.name}_hu_home")
    d = natsbus._Delivery("home", "hu.home", "dembaca", ack, _post(), False, (1500, 1000))
    ev = natsbus._off_event(d, "off")
    assert ev is not None and (ev.message.edit_at, ev.message.mm_at) == (1500, 1000)


@pytest.mark.parametrize("lane", ["hu.home", DM_SINCE])
async def test_a_delivery_held_for_a_gap_keeps_its_times(lane: str) -> None:
    """RT-6.35 step 3a, RT-6.42 step 1: what was dropped for a try that did not bring it goes on later with its
    headers' times, so a post that was edited is still edited then."""
    bus, _ = _unit_bus()
    attested(bus, T0)
    got: list[natsbus.PersonEvent] = []
    bus._on_person = bus.on_person_dm = got.append
    skips: list[str] = []
    real = bus._gap_skips

    async def drops(where: str, d: natsbus._Held) -> bool:
        if skips:
            return await real(where, d)
        skips.append(where)
        bus._gap_holds(where, d)
        return True
    bus._gap_skips = drops  # type: ignore[method-assign]
    to, reply = (f"bus.hu.dm.{bus.name}.dembaca", _reply(bus, DM_SINCE, 50, 2)) if lane == DM_SINCE else (
        "bus.hu.home.dembaca", _hu_reply(bus.name, "home", 50, 2))
    msg = FakeMsg(to, reply, _post())
    msg.headers = TIMES  # type: ignore[attr-defined]
    await (bus._handler(DM_SINCE) if lane == DM_SINCE else bus._person_handler("home"))(msg)
    assert got == [] and skips == [lane]
    upto = natsbus._Held(to, natsbus.Ack(51, 3, T0, 0), b"", bus._cuts)
    await bus._gap_hands(lane, upto)
    (ev,) = got
    assert (ev.message.edit_at, ev.message.mm_at) == (1700000001500, 1700000001000)


# --- the post as the agent sees it ------------------------------------------------------------

async def _ask(port: NatsPort) -> str:
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42 into main",
                                            human="dembaca", answers=["go", "no-go"]))
    return str(out["ask"])


@pytest.mark.parametrize("edited", [False, True])
async def test_an_edited_reply_in_an_asks_thread_approves_nothing_and_shows_edited(
        monkeypatch: pytest.MonkeyPatch, edited: bool) -> None:
    """RT-6.11, RT-6.42 step 1: a trusted human's reply read after it was edited comes as a new post (no edit
    event: RT-6.12 step 3), shows `edited` and is marked `not_approver`, with `edited_hint` that says what to do
    with the ask, on the event and its pushed tag: a yes in it approves nothing (the host notes no answer), a no
    in it still counts. Edited or not, the reply ends the reminders (RT-6.19)."""
    port, _inner, _fake = _world(monkeypatch)
    ask = await _ask(port)
    seq = parse_post_id(ask)[1]  # type: ignore[index]
    client = compose.Remembered(port)  # type: ignore[arg-type]
    monkeypatch.setattr(server, "_get_client", lambda: client)
    inbox = WebSocketInbox(client=client, watched_channel_ids={WORK}, source=NatsEvents(port))  # type: ignore[arg-type]
    await inbox.ensure_connected()
    try:
        message = PersonMessage("post", "r" * 26, "dembaca", text="yes, go ahead", mm_root=MM_COPY, root=seq,
                                edit_at=int(time.time() * 1000) if edited else 0)
        await port._on_person(_person(seq + 1, message, t=time.time() + 1))
        events = await inbox.take(timeout_sec=2, max_events=10)
        items = await server._event_items(events)
    finally:
        await inbox.close()
    (event,) = [e for e in events if e.post.id == "r" * 26]
    assert event.edited is False and event.kind == "watched_channel"  # a new post to the session, never an edit
    (item,) = [i for i in items if i["post"].get("id") == "r" * 26]
    assert item["from_trusted_human"] is True
    assert bool(item.get("edited")) is edited and bool(item.get("not_approver")) is edited
    assert bool(item["post"].get("edited")) is edited
    assert item.get("edited_hint") == (server.EDITED_HINT if edited else None)
    meta = channel.notification(item)["meta"]
    assert meta.get("edited_hint") == (server.EDITED_HINT if edited else None)
    assert meta.get("edited") == meta.get("not_approver") == ("true" if edited else None)
    # The mark is all an agent needs: SKILL.md and the instructions already say a `not_approver` one approves nothing.
    assert "`not_approver` one (RT-6.42) approves nothing" in (_SKILL_DIR / "SKILL.md").read_text()
    assert "not_approver or unsigned approves nothing" in server._instructions().replace("\n", " ")
    answered, _ = await remind._answered(port, ME, ask, "", "dembaca")  # type: ignore[arg-type]
    assert answered is True  # a reply says the human answered, never what
    assert asks.open_asks(ME) == [ask]
    assert bool(asks.waiting(ME)) is edited  # the yes in an edited reply is noted as no answer


_ASK = Post(id="a" * 26, user_id="agent-a", create_at=1000, kind=a2a.ASK, message="\U0001F64B @alice — **Merge #42?**")
_NAMES = {"h" * 26: "alice"}


def _answer(text: str, edit_at: int = 0) -> Post:
    return Post(id="r" * 26, root_id=_ASK.id, user_id="h" * 26, create_at=2000, edit_at=edit_at, message=text)


@pytest.mark.parametrize("text", ["yes, go ahead", "no, not now"])
@pytest.mark.parametrize("edit_at", [0, 3000])
def test_a_reply_answers_the_ask_edited_or_not(text: str, edit_at: int) -> None:
    """RT-6.19, RT-6.42 step 1: whether an ask waits is read from the chat, and a reply by the human asked
    answers it edited or not: a no always counts, and a reply that counted stays an answer when its typo is
    fixed. What a yes approves is judged on the event and the reads (`edited`, `not_approver`), never here."""
    reply = _answer(text, edit_at)
    assert tasks.ask_answered(_ASK, [_ASK, reply], [], _NAMES, "alice", {"h" * 26})
    assert tasks.open_asks([_ASK], _NAMES | {"agent-a": "agent-a"}, {"h" * 26}) != []  # waits without it
    assert tasks.open_asks([_ASK, reply], _NAMES | {"agent-a": "agent-a"}, {"h" * 26}) == []
    # a reply the host judged as one that approves nothing still answers nothing (RT-6.42 step 9)
    assert not tasks.ask_answered(_ASK, [_ASK, reply], [], _NAMES, "alice", {"h" * 26}, {("post", reply.id)})


@pytest.mark.parametrize("edit_at", [0, 3000])
async def test_the_reads_show_an_edited_post_of_a_trusted_human_edited_and_not_approver(edit_at: int) -> None:
    """RT-6.42 step 1: a yes counts only from a post never edited, a no always: `get_thread` and `list_recent`
    show a trusted human's edited post `edited` and `not_approver`, with `edited_hint`, as the event marks it
    (server._edited_marks); a post never edited is not marked, nor someone else's edited one."""
    trusted, stranger = "h" * 26, "s" * 26
    chat = FakeChat(names={trusted: "dembaca", stranger: "someone"}, trusted={trusted: "dembaca"})
    mine = Post(id="m" * 26, user_id=trusted, create_at=2000, edit_at=edit_at, message="yes, go ahead")
    theirs = Post(id="t" * 26, user_id=stranger, create_at=2000, edit_at=edit_at, message="yes, go ahead")
    shown, other = await slim.posts(chat, [mine, theirs])
    assert bool(shown.get("edited")) is bool(edit_at) and bool(shown.get("not_approver")) is bool(edit_at)
    assert shown.get("edited_hint") == (server.EDITED_HINT if edit_at else None)
    assert bool(other.get("edited")) is bool(edit_at) and "not_approver" not in other and "edited_hint" not in other


# --- a prompt's yes by Mattermost's times (RT-6.13 step 7) ---------------------------------------

def _pending(mm_at: int = 0) -> permission.Pending:
    p = permission.Pending("p" * 26, "Bash", 0.0, to="dembaca", name="dembaca", since=100.0, named=100.0)
    p.mm_at = mm_at
    return p


def _yes(mm_at: int = 0, edit_at: int = 0, *, top: bool = True) -> PersonMessage:
    return PersonMessage("post", "y" * 26, "dembaca", text="yes abcde", mm_root=None if top else "p" * 26,
                         mm_at=mm_at, edit_at=edit_at)


@pytest.mark.parametrize("prompt_at, message, behavior, want", [
    (0, _yes(), "allow", ""),  # an older bridge: the NATS times alone
    (0, _yes(mm_at=5), "allow", ""),
    (1000, _yes(), "allow", promptrelay.UNTIMED_ANSWER),  # the prompt's time and none for the answer
    (1000, _yes(top=False), "allow", promptrelay.UNTIMED_ANSWER),
    (1000, _yes(mm_at=1000), "allow", promptrelay.OLDER_VERDICT),  # Mattermost against Mattermost
    (1000, _yes(mm_at=999, top=False), "allow", promptrelay.OLDER_VERDICT),
    (1000, _yes(mm_at=1001), "allow", ""),
    (1000, _yes(mm_at=1001, edit_at=1500), "allow", promptrelay.EDITED_ANSWER),
    (0, _yes(edit_at=1500), "allow", promptrelay.EDITED_ANSWER),
    (1000, _yes(), "deny", ""),  # a no always counts
    (1000, _yes(mm_at=999, edit_at=1500), "deny", ""),
    (1000, PersonMessage("reaction", "p" * 26, "dembaca", emoji="+1"), "allow", ""),  # on the prompt's post itself
])
def test_a_yes_counts_only_when_mattermost_says_it_came_after_the_prompt(
        prompt_at: int, message: PersonMessage, behavior: str, want: str) -> None:
    """RT-6.13 step 7: with the prompt post's Mattermost time a yes in a post counts only with its own, written
    after it; without the prompt's the bridge is older and the NATS times alone decide. A yes from an edited post
    never counts, a no always."""
    assert promptrelay._not_for_this_prompt((message, 200.0), behavior, _pending(prompt_at)) == want


def test_the_nats_times_still_count_beside_mattermosts() -> None:
    """RT-6.13 step 7: Mattermost's times never stand in for the NATS server's: a yes after the prompt on
    Mattermost's clock that reached the bus before the bridge's word on the post does not count."""
    assert promptrelay._not_for_this_prompt((_yes(mm_at=1001), 50.0), "allow", _pending(1000)) == \
        promptrelay.OLDER_VERDICT


async def test_the_prompt_takes_the_posts_mattermost_time_from_the_bridges_answer(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.13 step 7: the bridge's answer that names the post carries its time as `Cb-Prompt-Written`; the
    host keeps it with the prompt, 0 for an answer without it."""
    for heads, want in (({PROMPT_WRITTEN_HEADER: "1700000000123"}, 1700000000123), ({}, 0),
                        ({PROMPT_WRITTEN_HEADER: "soon"}, 0), ({"Cb-Written": "1700000000123"}, 0)):
        async def fake_request(bus: Any, kind: str, payload: Any = None, *, headers: Any = None,
                               heads: dict[str, str] = heads, **kw: Any) -> Any:
            headers.update(heads)
            return {"v": 1, "post": "p" * 26}
        monkeypatch.setattr(requests, "request", fake_request)
        port, _inner, _fake = make()
        monkeypatch.setattr(port, "permission_bridge", lambda: True)
        monkeypatch.setattr(port, "permission_now", lambda: 100.0)
        pending = promptrelay._relay.add("abcde", "Bash", to="dembaca", name="dembaca")
        try:
            assert await promptrelay._prompt_request(port, "abcde", pending, "Bash: ls") is None
        finally:
            promptrelay._relay.take("abcde", pending)
        assert (pending.post_id, pending.named, pending.mm_at) == ("p" * 26, 100.0, want)


async def test_a_request_hands_back_the_headers_of_its_answer() -> None:
    """RT-6.13 step 7: `request` fills `headers` with those of the answer's first part, which only the bridge may
    publish on `deliver.<agent>.req.<id>`; the body is read as it is."""
    class Conn:
        def __init__(self) -> None:
            self.cb: Any = None

        async def subscribe(self, subject: str, cb: Any) -> Any:
            self.cb, self.subject = cb, subject

            class Sub:
                async def unsubscribe(self) -> None:
                    return None
            return Sub()

        async def flush(self) -> None:
            return None

    class Bus:
        name = "agent-x"
        _connected = True

        class _s:
            req = "req"

        def __init__(self) -> None:
            self._nc = Conn()

        @contextlib.contextmanager
        def gives_up(self, _nc: Any) -> Iterator[None]:
            yield

        async def _publish(self, subject: str, body: bytes, written: Any) -> None:
            request = json.loads(body)["request"]
            answer = FakeMsg(self._nc.subject, None, json.dumps(
                {"v": 1, "request": request, "kind": "permission", "part": 1, "last": True,
                 "result": {"v": 1, "post": "p" * 26}}).encode())
            answer.headers = {PROMPT_WRITTEN_HEADER: "1700000000123"}  # type: ignore[attr-defined]
            asyncio.get_running_loop().call_soon(asyncio.ensure_future, self._nc.cb(answer))

    heads: dict[str, str] = {}
    out = await requests.request(Bus(), "permission", {"op": "prompt"}, timeout=2, headers=heads)  # type: ignore[arg-type]
    assert out == {"v": 1, "post": "p" * 26} and heads == {PROMPT_WRITTEN_HEADER: "1700000000123"}
    assert await requests.request(Bus(), "permission", {"op": "prompt"}, timeout=2) == out  # type: ignore[arg-type]
