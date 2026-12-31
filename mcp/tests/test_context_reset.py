"""RT-6.68 (#208): a session that has run long is asked for its handoff, then its person for `/clear`;
no answer to that ask approves anything."""

# ruff: noqa: F811 — the fixture of test_ask_queue, imported, is taken by name
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_ask_queue import BOT, HUMAN, WORK, _ask, bus  # noqa: F401

from choirbus import (a2a, asks, background, compose, contextreset, denials, foreigngate, gate, homeaccess, hookapi, lease,
                      nats_port, ownpost, server, session_file, slim, tasks, turnend, usage, websocket_inbox)
from choirbus.mmjson import post_of
from choirbus.symbols import Answer
from choirbus.websocket_inbox import ClassifiedEvent

STRANGER = "s" * 26
HOUR = 3600


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))


def _compact(n: int = 2) -> None:
    for _ in range(n):
        contextreset.compacted(BOT)


# --- when it is due -----------------------------------------------------------------------

def test_two_compactions_or_sixty_percent_and_only_in_a_pause():
    """RT-6.68 step 1: an unknown context is not 0 and not due; a busy or unknown pause is none."""
    assert contextreset.due(BOT, None, True) == ""
    assert contextreset.due(BOT, 59.9, True) == ""
    assert contextreset.due(BOT, 60, True) == "context at 60 %"
    _compact(1)
    assert contextreset.due(BOT, None, True) == ""
    _compact(1)
    assert "2 compactions" in contextreset.due(BOT, None, True)
    assert contextreset.due(BOT, 90, False) == ""
    assert contextreset.path(BOT).exists()  # kept per name, so a restarted server has it


def test_quiet_needs_a_fresh_report_of_nothing():
    background.clear()
    assert not background.quiet()  # unknown is busy
    background.record((0, 0))
    assert background.quiet()
    background.record((0, 1))
    assert not background.quiet()
    background.record((0, 0), now=0.0)
    assert not background.quiet()  # an old report
    background.clear()


def test_the_handoff_comes_first_and_once_per_context():
    """RT-6.68 steps 2 and 3: the ask waits for an IDLE after the request; not for a RESULT."""
    _compact()
    contextreset.posted(BOT, "before", "IDLE · earlier", 1)
    assert contextreset.step(BOT, None, True, now=10 * HOUR)[0] == "prepare"
    assert contextreset.step(BOT, None, True, now=10 * HOUR) == ("", "")
    contextreset.posted(BOT, "r", "RESULT · built", 2)
    assert contextreset.step(BOT, None, True) == ("", "")
    contextreset.posted(BOT, "i", "IDLE · done: x", 3)
    assert contextreset.step(BOT, None, False) == ("", "")  # something runs
    assert contextreset.step(BOT, None, True)[0] == "ask"
    assert contextreset.step(BOT, None, True) == ("", "")
    assert contextreset.handoff(BOT)["id"] == "i"


def test_a_clear_starts_anew_and_four_hours_lie_between_requests():
    _compact()
    assert contextreset.step(BOT, None, True, now=10 * HOUR)[0] == "prepare"
    contextreset.done(BOT)
    _compact()
    assert contextreset.due(BOT, None, True, now=14 * HOUR - 1) == ""
    assert contextreset.due(BOT, None, True, now=14 * HOUR) != ""
    contextreset.done(BOT)
    assert contextreset.due(BOT, None, True, now=100 * HOUR) == ""  # the count starts anew


# --- the ask ------------------------------------------------------------------------------

def _until_asking() -> None:
    _compact()
    contextreset.step(BOT, None, True)
    contextreset.posted(BOT, "i", "IDLE · x", 1)
    assert contextreset.step(BOT, None, True)[0] == "ask"


async def _reset_ask() -> str:
    _until_asking()
    await contextreset.request(BOT, "2 compactions since the last /clear")
    (ask,) = [a for a in asks.open_asks(BOT) if asks.is_reset(BOT, a)]
    return ask


async def test_the_ask_is_the_servers_own(bus):
    """RT-6.68 step 3: posted past the queue, no reminder, not the crown's open ask, no open ask of the list."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()  # posted although an ask to that person is open
    posted = bus.posted[-1]
    assert "/clear" in posted["props"]["attachments"][0]["title"] and "@dembaca" in posted["message"]
    assert asks.open_to(BOT, "dembaca") == [first["ask"]]
    assert [a[0] for a in asks.waiting(BOT)] == [first["ask"]]
    assert asks.agent_asks(BOT) == [first["ask"]]
    assert [pid for pid, *_ in hookapi.own_asks(BOT)] == [first["ask"]]
    assert asks.titles(BOT)[ask] == asks.RESET_TITLE  # the console knows it by this where it has no full card
    card = post_of({"id": ask, "user_id": BOT, "message": posted["message"], "create_at": 1,
                    "props": posted["props"]})
    assert a2a.is_context_reset(card.props)
    wire = nats_port.wire_props(posted["props"], "x_")
    assert a2a.is_context_reset(nats_port.read_props(wire, "x_"))
    assert [r["ask"] for r in tasks.open_asks([card], {BOT: "agent-worker"})] == []


async def test_nothing_is_posted_without_a_person_and_the_next_turn_end_tries(bus, monkeypatch):
    bus.trusted = {}
    _until_asking()
    await contextreset.request(BOT, "why")
    assert bus.posted == []
    assert contextreset.step(BOT, None, True)[0] == "ask"


# --- SECURITY: an answer approves nothing --------------------------------------------------

def _event(kind: str, root: str, message: str, raw: dict[str, Any] | None = None) -> ClassifiedEvent:
    return ClassifiedEvent(kind=kind, raw=raw, post=post_of(
        {"id": "r" * 26, "user_id": HUMAN, "channel_id": WORK, "message": message, "root_id": root,
         "create_at": int(time.time() * 1000)}))


@pytest.mark.parametrize("said", ["yes", "go", "\U0001F44D"])
async def test_a_reply_approves_nothing_and_answers_no_other_ask(bus, said):
    """RT-6.68: a trusted human's yes in the ask's thread is not_approver and counts for no ask."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()
    (item,) = await server._event_items([_event("watched_channel", ask, said)])
    assert item["from_trusted_human"] is True and item["not_approver"] is True
    assert "unsigned" not in item and "signature_waived" not in item
    assert asks._read_answered(BOT) == set()
    assert [a[0] for a in asks.waiting(BOT)] == [first["ask"]]
    assert server._may_approve(BOT, ask, gate.TRUSTED, {}) is False
    assert not asks.approval_open(BOT, ask, thread=True)
    assert ask not in asks.held_asks(BOT)


@pytest.mark.parametrize("via", [{}, {"via": "console"}])
async def test_no_reaction_reaches_the_model_and_only_a_trusted_no_closes(bus, via):
    """RT-6.68: 👍, the console's answer too, changes nothing; only a trusted human's 👎 closes."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()
    reader = _gate(bus)
    for person, emoji in ((HUMAN, "+1"), (HUMAN, "white_check_mark"), (STRANGER, "-1")):
        assert await reader.for_model(ask, person, emoji) is False
        assert asks.is_open(BOT, ask)
    assert asks._read_answered(BOT) == set() and asks.is_open(BOT, first["ask"])
    assert await reader.for_model(ask, HUMAN, "-1") is False
    assert not asks.is_open(BOT, ask) and (ask, a2a.done_reaction()) in bus.reacted
    assert asks.is_open(BOT, first["ask"])


def _gate(bus) -> foreigngate.Gate:
    return foreigngate.Gate(SimpleNamespace(_bot_user_id=BOT, client=bus))


@pytest.mark.parametrize("fails", ["add_reaction", "trusted_humans"])
async def test_a_failing_no_never_ends_the_reader_and_leaves_the_ask_open(bus, monkeypatch, fails):
    """RT-6.68 step 4: a later 👎 or the /clear still closes it with its ✅."""
    ask = await _reset_ask()

    async def down(*_a):
        raise RuntimeError("down")

    with monkeypatch.context() as patch:
        patch.setattr(bus, fails, down)
        assert await _gate(bus).for_model(ask, HUMAN, "-1") is False
    assert asks.is_open(BOT, ask)
    await _gate(bus).for_model(ask, HUMAN, "-1")
    assert not asks.is_open(BOT, ask) and (ask, a2a.done_reaction()) in bus.reacted


async def test_a_reaction_on_it_is_no_news_and_no_withdrawal(bus, monkeypatch):
    """RT-6.68 step 4: neither the Stop hook's count of new reactions nor a taken-back answer sees it."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()

    async def uid(_client):
        return BOT

    async def reactions(pid):
        return [SimpleNamespace(user_id=HUMAN, emoji_name="+1", create_at=5)] if pid == ask else []

    monkeypatch.setattr(hookapi, "_uid", uid)
    monkeypatch.setattr(bus, "reactions", reactions)
    assert (await hookapi.ask_reactions(bus, {}, {}))[1] == {"fresh": 0}
    inbox = SimpleNamespace(_bot_user_id=BOT)
    assert websocket_inbox.WebSocketInbox._own_open_ask(inbox, first["ask"]) is True
    assert websocket_inbox.WebSocketInbox._own_open_ask(inbox, ask) is False


async def test_the_servers_ask_counts_as_no_ask_of_the_agent(bus, monkeypatch):
    """RT-6.68 step 3: not in the status line's count, nor in the line after a home came back."""
    first = await _ask(need="Merge #61?")
    await _reset_ask()
    assert homeaccess.open_titles(BOT) == ["Merge #61?"] and first
    monkeypatch.setattr(server.identity, "nats_name", lambda _client: BOT)
    bus.work_channel_name = "proj"
    monkeypatch.setattr(server, "_status_conn", lambda _client: ("online", None))
    monkeypatch.setattr(server.lease, "nats_agents_here", lambda _home: 1)
    assert (await server._status_fields())["asks"] == 1


async def test_it_undoes_no_idle_of_the_agent(bus, monkeypatch):
    """RT-6.68 step 3: the server's post is not the agent's own, so the sign-off stands."""

    class _Port:
        def __getattr__(self, name):
            return getattr(bus, name)

        async def post(self, message, *, channel_id=None, root_id=None, props=None, file_ids=()):
            return await bus.post(message, channel_id=channel_id, root_id=root_id, props=props)

    me = await server.identity.self_me(bus)

    async def self_me(_client):
        return me

    monkeypatch.setattr(server.identity, "self_me", self_me)
    monkeypatch.setattr(compose.identity, "key_now", lambda _port: BOT)
    client = compose.Remembered(_Port())
    monkeypatch.setattr(server, "_get_client", lambda: client)
    await client.post("IDLE · done: x")
    before = ownpost.read(BOT)
    assert ownpost.signed_off(before["MSG"], before)
    await _reset_ask()
    assert ownpost.read(BOT) == before


# --- a restart, a failing post, a state folder that cannot be written ----------------------

def _restart(monkeypatch) -> None:
    monkeypatch.setattr(contextreset, "_PENDING", "pending:the next process")


def test_a_restart_before_the_post_asks_again(monkeypatch):
    _until_asking()
    assert contextreset.step(BOT, None, True) == ("", "")
    _restart(monkeypatch)
    assert contextreset.step(BOT, None, True)[0] == "ask"


@pytest.mark.parametrize("turn_end_first", [True, False])
async def test_a_restart_after_the_post_asks_once_and_the_clear_closes_it(bus, monkeypatch, turn_end_first):
    _until_asking()
    ask = await server._post_reset_ask("why")  # out, and the process ended before it noted it
    _restart(monkeypatch)
    if turn_end_first:
        assert contextreset.step(BOT, None, True) == ("", "")
    assert contextreset.done(BOT) == [ask]
    assert asks.open_asks(BOT) == []


async def test_a_post_that_fails_after_the_ask_is_out_asks_no_second_time(bus, monkeypatch):
    _until_asking()
    real = contextreset.sink

    async def fails(why):
        await real(why)
        raise RuntimeError("the link")

    monkeypatch.setattr(contextreset, "sink", fails)
    await contextreset.request(BOT, "why")
    assert contextreset.step(BOT, None, True) == ("", "")
    assert len(bus.posted) == 1


def _unwritable(monkeypatch) -> None:
    def refused(*_a, **_kw):
        raise PermissionError("read-only")

    monkeypatch.setattr(session_file, "write_private", refused)


def test_nothing_is_asked_while_the_state_cannot_be_written(monkeypatch):
    """RT-6.68: else the Stop hook would hold the agent at every stop."""
    with monkeypatch.context() as patch:
        _unwritable(patch)
        assert contextreset.step(BOT, 70, True) == ("", "")
    assert contextreset.step(BOT, 70, True)[0] == "prepare"
    contextreset.posted(BOT, "i", "IDLE · x", 1)
    _unwritable(monkeypatch)
    assert contextreset.step(BOT, None, True) == ("", "")


async def test_a_queued_ask_is_not_spent_by_another_ask_going_out_meanwhile(bus, monkeypatch):
    """RT-6.11 step 2 with RT-6.68: the queued entry's post fails while the server's ask is added."""
    first = await _ask(need="Merge #61?")
    await _ask(need="Archive #60?")
    real = bus.post

    async def refused(*_a, **_kw):
        asks.add(BOT, "o" * 26, "dembaca", title="another")
        raise RuntimeError("refused")

    monkeypatch.setattr(bus, "post", refused)
    await server.resolve_ask(first["ask"])
    assert [e["need"] for e in asks.queued(BOT)] == ["Archive #60?"]
    monkeypatch.setattr(bus, "post", real)


async def test_the_card_of_the_answer_says_it_approves_nothing(bus):
    ask = await _reset_ask()
    card = post_of({"id": ask, "user_id": BOT, "message": "x", "create_at": 1, "props": bus.posted[-1]["props"]})
    facts: dict[str, Any] = {}
    slim._card_caveats(card, type("R", (), {"emoji_name": "+1", "user_id": HUMAN, "create_at": 2})(), set(), facts)
    assert facts["answer_not_approver"] is True


# --- no answer to the server's ask approves anything ---------------------------------------

async def test_no_answer_approves_anything_after_fifty_newer_asks(bus):
    """RT-6.68 with RT-6.11: the server's ask stays open and keeps its mark however many newer asks there are."""
    ask = await _reset_ask()
    for i in range(51):
        asks.add(BOT, f"n1:proj:{i}", "dembaca", f"n1:proj:{i}", title="t", card={"context": "c"})
        asks.resolve(BOT, f"n1:proj:{i}")
    assert asks.open_asks(BOT) == [ask] and asks.is_reset(BOT, ask)
    assert await _gate(bus).for_model(ask, HUMAN, "+1") is False
    (item,) = await server._event_items([_event("watched_channel", ask, "yes, go")])
    assert item["not_approver"] is True


async def test_no_answer_approves_anything_read_by_get_thread(bus):
    """RT-6.68 step 4: a reply under the server's ask is not_approver there too, as the event and the card say;
    a reply under an ask of the agent's own is not, and the agent's own reply is not marked."""
    first = await _ask(need="Merge #61?")
    ask = await _reset_ask()
    under = _event("watched_channel", ask, "yes, go").post
    own = post_of({"id": "o" * 26, "user_id": BOT, "channel_id": WORK, "message": "seen", "root_id": ask,
                   "create_at": 2})
    other = post_of({"id": "q" * 26, "user_id": HUMAN, "channel_id": WORK, "message": "yes",
                     "root_id": first["ask"], "create_at": 3})
    got, mine, theirs = await slim.posts(bus, [under, own, other])
    assert got["not_approver"] is True
    assert "not_approver" not in mine and "not_approver" not in theirs


async def test_a_reply_under_a_closed_ask_after_fifty_newer_approves_nothing(bus, monkeypatch):
    """RT-6.68 step 4: the card of a closed ask is pruned; the mark on the thread's root still says whose it is."""
    post = bus.post

    async def over_nats(message, **kw):
        await post(message, **kw)
        bus.posts[-1]["id"] = "n1:proj:900"  # the server's ask is a NATS post
        return post_of(bus.posts[-1])

    monkeypatch.setattr(bus, "post", over_nats)
    ask = await _reset_ask()
    assert ask == "n1:proj:900"
    bus.posts[-1]["props"] = bus.posted[-1]["props"]  # as a bus keeps them
    contextreset.done(BOT)
    for i in range(51):
        asks.add(BOT, f"n1:proj:{i}", "dembaca", f"n1:proj:{i}", title="t", card={"context": "c"})
        asks.resolve(BOT, f"n1:proj:{i}")
    assert not asks.is_reset(BOT, ask)
    (item,) = await server._event_items([_event("watched_channel", ask, "yes, go")])
    assert item["not_approver"] is True


async def test_a_reply_under_a_mattermost_root_reads_no_thread(bus, monkeypatch):
    """RT-6.68 step 4: the server's ask is a NATS post, so a person's post never waits for the bridge's thread."""
    read = []

    async def thread(root):
        read.append(root)
        raise RuntimeError("the bridge does not answer")

    monkeypatch.setattr(bus, "thread", thread)
    (item,) = await server._event_items([_event("mention", "q" * 26, "stop")])
    assert read == [] and "not_approver" not in item


@pytest.mark.parametrize("held", [False, True], ids=["no card", "own ask"])
async def test_a_thread_that_cannot_be_read_leaves_the_reply_as_it_is(bus, monkeypatch, held):
    """RT-6.68 step 4: a root this session does not know (a thread from before a restart) marks nothing;
    with a card showing another scope the thread is not read at all."""
    read = []

    async def thread(root):
        read.append(root)
        raise RuntimeError("the bridge does not answer")

    monkeypatch.setattr(bus, "thread", thread)
    root = "n1:proj:900"
    if held:
        asks.add(BOT, root, "dembaca", root, title="Merge #61?", card={"context": "c"})
    (item,) = await server._event_items([_event("watched_channel", root, "yes, go")])
    assert "not_approver" not in item
    assert bool(read) is not held


def test_asks_no_answer_counts_for_are_named_apart():
    """RT-6.68: after `/clear` and in the crown's note only an ask an answer still counts for is not
    to be asked again; a lapsed one and one older than 24 h are to be asked again."""
    now = time.time()
    for n, (title, at) in enumerate([("valid ask", now - 600), ("old ask", now - asks.APPROVAL_SEC - 5),
                                     ("lapsed ask", now - 500), ("replied ask", now - asks.APPROVAL_SEC - 5)], 1):
        asks.add(BOT, f"n1:proj:{n}", "dembaca", f"n1:proj:{n}", title=title, at=at)
    assert asks.lapse(BOT, "n1:proj:3", now)
    assert asks.answered(BOT, "n1:proj:4", now - asks.APPROVAL_SEC)
    for note in (hookapi.asks_back(BOT, listed=False), turnend.crown_note("held", hookapi.own_asks(BOT))):
        valid, _, over = note.partition("No answer to these counts")
        assert "valid ask" in valid and "old ask" not in valid and "lapsed ask" not in valid
        assert "old ask" in over and "lapsed ask" in over and "ask again" in over and "valid ask" not in over
        assert "replied ask" in valid and "replied ask" not in over


async def test_another_agent_reading_the_thread_sees_the_reply_approves_nothing(bus, monkeypatch):
    """RT-6.68 step 4: it holds no card of the ask; only an agent's root makes the mark count."""
    await _reset_ask()
    posted = bus.posted[-1]
    reply = _event("watched_channel", "a" * 26, "yes, go").post

    async def other(_client):
        return "z" * 26

    monkeypatch.setattr(slim, "_own_id", other)
    for author, marked in ((BOT, True), (HUMAN, False)):
        root = post_of({"id": "a" * 26, "user_id": author, "channel_id": WORK, "message": posted["message"],
                        "create_at": 1, "props": posted["props"]})
        got = (await slim.posts(bus, [root, reply]))[1]
        assert got.get("not_approver", False) is marked, author


async def test_the_card_offers_only_what_does_something(bus):
    """RT-6.68 step 3: no "yes" and no "reply in this thread" on the server's ask."""
    await _reset_ask()
    fields = {f["title"]: f["value"] for f in bus.posted[-1]["props"]["attachments"][0]["fields"]}
    assert fields["Answer"] == f"{a2a.answer_symbol(Answer.NO)} in the chat = not again in this context · type /clear in my terminal"
    assert a2a.ask_answers(fields["Answer"]) == []


async def test_the_servers_ask_is_no_ask_after_a_refusal(bus):
    """RT-6.68 step 3 with #1100: after an auto-mode denial the hint on ask_human stands."""
    ms = int((time.time() - 30) * 1000)
    await _reset_ask()
    assert not denials.asked_since(BOT, ms)
    await _ask(need="Merge #61?")
    assert denials.asked_since(BOT, ms)


async def test_a_state_with_nulls_still_counts():
    """RT-6.68 step 1: a `null` in the state file takes nothing down, the compaction hand-over least."""
    session_file.write_private(contextreset.path(BOT), '{"compactions": null, "last": null}')
    assert contextreset.due(BOT, None, True) == ""
    _compact()
    assert "2 compactions" in contextreset.due(BOT, None, True)


# --- the /clear ---------------------------------------------------------------------------

async def test_the_clear_closes_the_ask_and_brings_asks_and_handoff_back(bus, monkeypatch):
    """RT-6.68 step 5 and RT-6.60 step 6: every agent, not only the crown, gets its open and queued
    asks and its handoff back, also a handoff older than the latest posts."""
    first = await _ask(need="Merge #61?")
    await _ask(need="Archive #60?")  # queued behind it
    ask = await _reset_ask()
    contextreset.posted(BOT, "h1", "IDLE · done: the parser, next: tests", 1)

    async def key(_client):
        return BOT

    async def own(_client):
        return " LATEST"

    monkeypatch.setattr(server.identity, "self_key", key)
    monkeypatch.setattr(hookapi, "own_latest", own)
    monkeypatch.setattr(hookapi, "_uid", key)
    usage.record({"ctx": 70})
    await server._context_cleared(bus)
    text = await server._rebind_asks(bus, listed=False) + await server._rebind_posts(bus, 3)
    await asyncio.sleep(0)
    assert not asks.is_open(BOT, ask) and (ask, a2a.done_reaction()) in bus.reacted
    assert usage.ctx() is None and contextreset.due(BOT, None, True, now=10**10) == ""
    assert first["ask"] in text and "Merge #61?" in text and "Archive #60?" in text
    assert "LATEST" in text and "IDLE h1" in text and "next: tests" in text
    assert ask not in text
    crowned = await server._rebind_asks(bus, listed=True)
    assert first["ask"] not in crowned and "Archive #60?" in crowned  # the crown's note lists the open ones


@pytest.mark.parametrize(("came", "at_prompt"), [("clear", False), ("resume", True)])
async def test_tasks_that_never_come_leave_the_rest(bus, monkeypatch, came, at_prompt):
    """RT-6.60 step 6 with RT-6.68: what is local, the own posts, the last IDLE and the HELLO line do not
    wait for the open TASKs."""
    contextreset.posted(BOT, "h1", "IDLE · done: the parser, next: tests", 1)
    ownpost.record(BOT, WORK, post_of({"id": "r" * 26, "user_id": BOT, "channel_id": WORK,
                                       "message": "HELLO · agent-worker", "create_at": 1}))
    lines: list[str] = []

    async def client():
        return bus

    async def key(_client):
        return BOT

    async def me(_client):
        return SimpleNamespace(id=BOT, username="agent-worker")

    async def own(_client):
        return " LATEST"

    async def work(_client):
        return [], {}

    async def never(*_a):
        await asyncio.Event().wait()

    async def line(_client, text):
        lines.append(text)

    monkeypatch.setattr(server, "_bus_client", client)
    monkeypatch.setattr(server.identity, "self_key", key)
    monkeypatch.setattr(server.identity, "self_me", me)
    monkeypatch.setattr(hookapi, "_uid", key)
    monkeypatch.setattr(hookapi, "own_latest", own)
    monkeypatch.setattr(lease, "crown_word", lambda uid: "held")
    monkeypatch.setattr(server.lease, "hello_line", line)
    monkeypatch.setattr(server, "_work_posts", work)
    monkeypatch.setattr(server, "_tasks", never)
    monkeypatch.setattr(server, "REBIND_PROMPT_SEC" if at_prompt else "REBIND_CLEAR_SEC", 0.3)
    out = await asyncio.wait_for(server._rebind_handover(came, at_prompt=at_prompt), 3)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert f"your HELLO thread {'r' * 26}" in text and "You hold the crown" in text
    assert "LATEST" in text and "IDLE h1" in text and "could not be read" in text
    what = "context cleared" if came == "clear" else "conversation resumed"
    assert lines == [f"{what} · open TASKs not read"]


@pytest.mark.parametrize("client", [False, True])
async def test_a_clear_off_the_bus_is_noted(bus, monkeypatch, client):
    """RT-6.68 step 5: without a bus client, or a name from it, the ask closes and the count starts anew,
    under the kept key."""
    monkeypatch.setattr(session_file, "_nats_name", (BOT, "proj"))
    ask = await _reset_ask()

    async def none():
        return None

    async def no_name(_client):
        raise RuntimeError("no NATS name yet")

    monkeypatch.setattr(server.identity, "self_key", no_name)
    if client:
        await server._context_cleared(bus)
    else:
        monkeypatch.setattr(server, "_bus_client", none)
        assert await server._rebind_handover("clear", at_prompt=False) == {}
    assert not asks.is_open(BOT, ask) and contextreset._read(BOT).keys() <= {"last", "handoff"}


def test_a_session_that_ends_takes_its_context_state_along():
    """RT-6.68: context-<key>.json goes with the session's other records."""
    _compact()
    ownpost.remove(BOT)
    assert not contextreset.path(BOT).exists()


# --- the route ----------------------------------------------------------------------------

async def test_only_claude_codes_compactions_count_and_only_it_is_asked(bus, monkeypatch):
    async def uid(_client):
        return BOT

    async def posts(_client, _query, _body):
        return 200, {"posts": []}

    monkeypatch.setattr(hookapi, "_uid", uid)
    monkeypatch.setattr(hookapi, "posts", posts)
    for runtime in ("", "opencode", "pi"):
        await hookapi.handoff(bus, {"runtime": runtime}, {})
    assert contextreset.due(BOT, None, True) == ""
    for _ in range(2):
        await hookapi.handoff(bus, {"runtime": "claude-code"}, {})
    assert contextreset.due(BOT, None, True) != ""
    background.record((0, 0))

    async def action(kind: str) -> str:
        monkeypatch.setattr(server, "_client_kind", kind)
        return (await hookapi.context_reset(bus, {}, {}))[1]["action"]

    assert await action(server.CLAUDE_CODE) == "none"  # not announced
    ownpost.record(BOT, WORK, post_of({"id": "h" * 26, "user_id": BOT, "channel_id": WORK,
                                       "message": "HELLO · agent-worker", "create_at": 1}))
    assert await action("codex") == "none"
    lease.set_left(True)
    try:
        assert await action(server.CLAUDE_CODE) == "none"  # it left
    finally:
        lease.set_left(False)
    monkeypatch.setattr(lease, "home_away", lambda: "not granted")
    assert await action(server.CLAUDE_CODE) == "none"  # away: no IDLE can be posted, and it is not used up
    monkeypatch.setattr(lease, "home_away", lambda: "")
    assert not ownpost.read(BOT).get("IDLE_ASKED")
    assert await action(server.CLAUDE_CODE) == "prepare"
    assert ownpost.read(BOT).get("IDLE_ASKED")  # the handoff is the IDLE: no second request
    background.clear()



@pytest.mark.parametrize("recorded", [True, False])
async def test_a_clear_while_the_ask_goes_out_closes_it_with_its_mark(bus, monkeypatch, recorded):
    """RT-6.68 step 5: before the ask is recorded as open, the server's `done` cannot see it."""
    _until_asking()
    real_sink, real_post = contextreset.sink, bus.post

    async def cleared(why):
        ask = await real_sink(why)
        for pid in contextreset.done(BOT):
            await bus.add_reaction(pid, a2a.done_reaction())
        return ask

    async def post(*args, **kwargs):
        got = await real_post(*args, **kwargs)
        contextreset.done(BOT)
        return got

    if recorded:
        monkeypatch.setattr(contextreset, "sink", cleared)
    else:
        monkeypatch.setattr(bus, "post", post)
    await contextreset.request(BOT, "why")
    assert bus.posted and asks.open_asks(BOT) == []
    assert [e for _, e in bus.reacted] == [a2a.done_reaction()]


@pytest.mark.parametrize(("came", "cleared"), [("clear", 1), ("resume", 0)])
async def test_the_handover_tells_of_a_clear_only(monkeypatch, came, cleared):
    """RT-6.68 step 5: a resume is no new context."""
    seen: list[object] = []

    async def client():
        return object()

    async def done(c):
        seen.append(c)

    async def none(*_a, **_kw):
        return ""

    monkeypatch.setattr(server, "_bus_client", client)
    monkeypatch.setattr(server, "_context_cleared", done)
    for read in ("_rebind_hello", "_rebind_asks", "_rebind_posts"):
        monkeypatch.setattr(server, read, none)

    async def no_tasks(*_a, **_kw):
        return None, False  # not read (#1861: and not cut short)

    monkeypatch.setattr(server, "_rebind_tasks", no_tasks)
    monkeypatch.setattr(server.lease, "hello_line", none)
    await server._rebind_handover(came, at_prompt=False)
    assert len(seen) == cleared
