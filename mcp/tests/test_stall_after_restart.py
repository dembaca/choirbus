"""RT-6.19 step 2, #1851: the stall check after a session restart. The new process has no original of the older posts;
the bridge's history gives it their Mattermost copies: by the agent's bot, under a 26-character id, the bus's note flat
in the props. The check has to say what it said before the restart."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import test_foreign_unattested as unattested
from test_copy_after_restart import ALIAS, BOTS, ME, MY_BOT, OWNER_ACCOUNT, SIBLING, SIBLINGS_BOT, STRANGER, copy, mm, restarted  # noqa: F401
from test_natsbus import FakeMsg, _reply

from choirbus import a2a, asks, askstate, lease, stall, tasks
from choirbus.mmjson import post_of
from choirbus.natsbus import Message, encode, encode_claim

start, asked = unattested.start, unattested.asked  # the fixtures

T0 = time.time() - 3000
ACTION, FYI = a2a.ACTION, a2a.FYI
Row = tuple[int, str, str, str, str]  # sequence, sender ("me": this session), kind, intent, text
ROOT: Row = (2, "me", "", ACTION, "a thread of an agent")
TASK: Row = (2, "me", "task", ACTION, f"TASK @{SIBLING} build it")
TAKEN: Row = (3, SIBLING, "ack", FYI, "ACK on it")


@pytest.fixture(autouse=True)
def _names_forgotten() -> Iterator[None]:
    """The agent names a roster read leaves in the module stay out of the next test, here and in the next file."""
    yield
    tasks.note_agents({})


def _note(kind: str, intent: str) -> dict[str, Any]:
    pre = f"{a2a.user_prefix()}a2a_"
    return {f"{pre}v": 1, f"{pre}intent": intent} | ({f"{pre}kind": kind} if kind else {})


async def _original(h: Any, row: Row, **under: Any) -> None:
    """The post over NATS; `under` the root it replies to."""
    seq, sender, kind, intent, text = row
    sender = h.p.me if sender == "me" else sender
    h.heard += 1
    await h.p.bus._handler("home")(FakeMsg(f"bus.ch.home.{sender}", _reply(h.p.bus, "home", seq, h.heard, T0 + 60 * seq),
                                           encode(Message("post", text.replace("@me", f"@{h.p.me}"), props=_note(kind, intent), **under))))
    await asyncio.sleep(0.002)


def _copied(me: str, row: Row, root: str) -> dict[str, Any]:
    """The post as the bridge copies it (mirror.go)."""
    seq, sender, kind, intent, text = row
    pre, at = a2a.user_prefix(), int((T0 + 60 * seq) * 1000) + 300
    return copy(seq, (BOTS | {"me": MY_BOT})[sender], text.replace("@me", f"@{me}").replace("@", "@\u200b"),
                root_id=root, create_at=at, update_at=at,
                props=_note(kind, intent) | {f"{pre}nats_id": f"n1:home:{seq}", f"{pre}shown_as": "x"})


def _person_root() -> dict[str, Any]:
    at = int(T0 * 1000)
    return copy(1, user=OWNER_ACCOUNT, text="who looks after the build?", bot=False, anchor=ME, props={}, create_at=at, update_at=at)


async def _after(restarted: Callable[..., Any], *rows: Row, person: bool = False) -> Any:  # noqa: F811
    """A new process whose read holds the rows as copies only: in a person's thread, else under the first row."""
    tasks.note_agents({})  # a new process
    h = await restarted()
    h.history[:] = [_person_root()] * person + [
        _copied(h.p.me, r, mm(1) if person else "" if r is rows[0] else mm(rows[0][0])) for r in rows]
    return h


async def _look(h: Any, *here: str) -> stall._Look:
    """What the check sees with this session and `here` (else both others) on the roster."""
    now = time.time()
    h.p.bus._nc, h.p.bus._synced = object(), True
    await h.p.presence(f"account.mattermost.{OWNER_ACCOUNT}.v1", {
        "v": 1, "account": OWNER_ACCOUNT, "anchor": ME, "name": ME, "approver": True, "iat": int(now), "exp": int(now) + 600}, now)
    for who in (h.p.me, *(here or (SIBLING, STRANGER))):
        await h.p.presence(f"member.home.{who}", encode_claim(), now)
    lease.use_nats("home", h.p.port)
    got = await stall._look(h.p.inbox.client, h.p.me, now)
    assert got is not None
    return got


def _found(look: stall._Look) -> list[tuple[str, str, str]]:
    return [(i["what"], i["id"], i["next"]) for i in look.found]


OPEN = ("post", "n1:home:6", STRANGER)
SETTLED: list[Row] = [(3, SIBLING, "result", FYI, "RESULT @me the build is green"), (4, "me", "ack", FYI, f"ACK @{SIBLING} thanks"),
                      (5, "me", "", ACTION, f"@{SIBLING} please check the log"),
                      (6, "me", "", ACTION, f"@{STRANGER} and the second log?"),
                      (7, SIBLING, "result", FYI, "RESULT @me checked")]


@pytest.mark.parametrize("person", [True, False], ids=["a person's root", "an agent's root"])
async def test_what_is_really_open_stays_after_a_restart_and_nothing_else_comes(restarted: Any, person: bool) -> None:  # noqa: F811
    """The question nobody answered, by its NATS id: the same list as before the restart, so the backoff goes on."""
    rows = SETTLED if person else [ROOT, *SETTLED]
    h = await restarted()
    h.history[:] = [_person_root()] * person
    for r in rows:
        await _original(h, r, **({"mm_root": mm(1)} if person else {} if r is ROOT else {"root": 2}))
    before = await _look(h)
    await h.p.end()
    after = await _look(await _after(restarted, *rows, person=person))
    assert _found(before) == _found(after) == [OPEN]
    assert stall._list_key(before.found) == stall._list_key(after.found)


@pytest.mark.parametrize("rows", [[TASK], [TASK, TAKEN]], ids=["not taken", "taken"])
async def test_a_task_really_open_stays_after_a_restart(restarted: Any, rows: list[Row]) -> None:  # noqa: F811
    [(what, post, _next)] = _found(await _look(await _after(restarted, *rows)))
    assert (what, post) == ("task active" if len(rows) > 1 else "task open", "n1:home:2")


async def test_a_copy_s_author_and_whom_it_names_are_read_as_the_task_rows_read_them(restarted: Any) -> None:  # noqa: F811
    """Point 1: the author by the NATS name, not the bot's; a mention by the readable name names its agent."""
    h = await _after(restarted, (3, SIBLING, "", ACTION, f"@{ALIAS} which port?"), person=True)
    look = await _look(h)
    assert _found(look) == [("post", "n1:home:3", h.p.me)]
    assert look.found[0]["last"].startswith(f"{SIBLING} ")


@pytest.mark.parametrize("listed", [True, False])
async def test_a_copy_s_fyi_counts_by_an_agent_s_bot_alone(restarted: Any, listed: bool) -> None:  # noqa: F811
    """Point 2: anyone can write props, so the flat note of an account the bridge lists as no agent's bot is not read,
    nor is its post taken for the copy of the NATS post it names."""
    if listed:
        assert _found(await _look(await _after(restarted, (3, SIBLING, "result", FYI, "RESULT @me done"), person=True))) == []
    p = post_of(_copied("agent-x", (3, SIBLING, "result", FYI, "RESULT @me done"), ""))
    [got] = tasks.one_thread([p], {SIBLINGS_BOT: SIBLING} if listed else {})
    assert (got.intent, tasks.originals([p], {SIBLINGS_BOT: SIBLING} if listed else {})) == (
        (FYI, {p.id: "n1:home:3"}) if listed else (None, {}))


async def test_an_answer_over_nats_after_the_restart_answers_the_copied_question(restarted: Any) -> None:  # noqa: F811
    """Point 3: the copied thread and the NATS thread are one."""
    h = await _after(restarted, ROOT, (3, "me", "", ACTION, f"@{SIBLING} look?"))
    assert _found(await _look(h)) == [("post", "n1:home:3", SIBLING)]
    await _original(h, (9, SIBLING, "result", FYI, "RESULT looked"), root=2)
    assert _found(await _look(h)) == []


def test_a_copy_beside_its_original_counts_once() -> None:
    """Point 3: the original stands, else the oldest copy; a reply to any of them hangs under the one that does."""
    bots = {MY_BOT: "agent-x", SIBLINGS_BOT: SIBLING}
    first, again = (post_of(_copied("agent-x", ROOT, "") | {"id": i, "create_at": at}) for i, at in ((mm(2), 5), (mm(8), 6)))
    reply = post_of(_copied("agent-x", TAKEN, mm(8)))
    nats = post_of({"id": "n1:home:2", "user_id": "agent-x", "message": "a thread of an agent", "create_at": 4})
    live = post_of({"id": "n1:home:9", "user_id": SIBLING, "root_id": "n1:home:2", "message": "DONE", "create_at": 9})
    assert [(p.id, p.root_id) for p in tasks.one_thread([again, first, reply, live], bots)] == [
        (mm(2), ""), (mm(3), mm(2)), ("n1:home:9", mm(2))]
    assert [(p.id, p.root_id) for p in tasks.one_thread([nats, first, again, reply, live], bots)] == [
        ("n1:home:2", ""), (mm(3), "n1:home:2"), ("n1:home:9", "n1:home:2")]


@pytest.mark.parametrize("live", [True, False], ids=["said after the restart", "said before it, now off the roster"])
async def test_a_waiting_assignee_is_no_stall(restarted: Any, live: bool) -> None:  # noqa: F811
    """Point 4: WAITING in the copied task's thread, over NATS or as a copy by an agent that is no longer there."""
    waiting: Row = (4, SIBLING, "waiting", FYI, "WAITING for the night run")
    h = await _after(restarted, TASK, TAKEN, *([] if live else [waiting]))
    if live:
        await _original(h, waiting, root=2)
    assert _found(await _look(h, STRANGER)) == []


async def test_the_crown_holder_s_own_copies_are_no_activity_of_others(restarted: Any) -> None:  # noqa: F811
    """Point 4: its nudge, read back as a copy, starts no new quiet period and only pushes the next wake out; a
    copied reminder is no activity either."""
    h = await _after(restarted, (3, SIBLING, "", ACTION, "a word"), (4, "me", "", ACTION, f"@{SIBLING} my nudge"),
                     (5, SIBLING, a2a.REMINDER, FYI, "\u23F0 still open"), person=True)
    look = await _look(h)
    assert look.quiet == int((T0 + 180) * 1000) + 300
    assert look.nxt == pytest.approx(T0 + 240 + 0.3 + stall.stall_sec(), abs=0.01)


# --- open asks: the original is gone, the copy tells what it asked ---------------------------------------------------

CARD = [{"title": "Which port?", "text": "the card's text"}]
QUESTION: Row = (3, SIBLING, a2a.ASK, a2a.REPLY, "\u2753 @me")
PLEASE: Row = (3, SIBLING, a2a.ASK, a2a.REPLY, f"\U0001F64B @{ME}")
WORKS: Row = (4, "me", "task", ACTION, f"TASK @{SIBLING} build it")
ITS_ACK: Row = (5, SIBLING, "ack", FYI, "ACK on it")


def _as_sent(row: Row) -> Row:
    """An ask goes out over NATS with its card's title in its text; any other row as it is."""
    if row[2] != a2a.ASK:
        return row
    return (*row[:4], f"{row[4]} \u2014 **{CARD[0]['title']}**")


async def _asked_before(restarted: Any, *rows: Row) -> tuple[stall._Look, Any]:  # noqa: F811
    """The check with the ask (the first row, with its card) over NATS, and the process after it with its copy."""
    h = await restarted()
    under = {ITS_ACK: 4}  # the rows that are replies, and their thread's root
    for r in rows:
        await _original(h, _as_sent(r), **({"root": under[r]} if r in under else {}))
    before = await _look(h)
    await h.p.end()
    h = await _after(restarted, *rows)
    for raw, r in zip(h.history, rows, strict=True):
        raw["root_id"] = mm(under[r]) if r in under else ""
    h.history[0]["props"]["attachments"] = CARD
    return before, h


def _shown(look: stall._Look) -> list[dict[str, Any]]:
    """The items without their last activity's time: a copy is written a moment after its original."""
    return [{k: v for k, v in i.items() if k not in ("at", "last")} for i in look.found]


async def _states(h: Any, *open_asks: int) -> None:
    """The asker's own record of its open asks (RT-6.52 step 8)."""
    now = time.time()
    await h.p.presence(f"askstate.home.{SIBLING}", askstate.encode(
        [askstate.AskState(f"n1:home:{n}", "question", False, False, True) for n in open_asks], int(now)), now)


@pytest.mark.parametrize("rows", [[QUESTION], [PLEASE], [PLEASE, WORKS, ITS_ACK]],
                         ids=["to the crown", "to a human", "to a human, with the asker's task"])
@pytest.mark.parametrize("record", [True, False], ids=["the asker's record", "no record"])
async def test_an_open_ask_stays_as_it_was(restarted: Any, rows: list[Row], record: bool) -> None:  # noqa: F811
    """RT-6.25 step 7, RT-6.11: its id, its question, who is next, and what it says of the asker's task."""
    before, h = await _asked_before(restarted, *rows)
    if record:
        await _states(h, 3)
    after = await _look(h)
    assert _shown(after) == _shown(before) and len(before.found) == len(rows) - (ITS_ACK in rows)
    assert before.found[0]["what"] == ("question" if rows == [QUESTION] else "ask")
    assert before.found[0]["title"] == CARD[0]["title"]


@pytest.mark.parametrize("row", [QUESTION, PLEASE], ids=["to the crown", "to a human"])
@pytest.mark.parametrize("still", [True, False], ids=["open", "closed"])
async def test_an_ask_of_this_session_goes_by_its_own_file(restarted: Any, row: Row, still: bool) -> None:  # noqa: F811
    """A question it asked the crown before it took the crown itself is in the file as well (RT-6.25 step 3)."""
    before, h = await _asked_before(restarted, (3, "me", *row[2:]))
    if still:
        asks.add(h.p.me, "n1:home:3", "me" if row is QUESTION else ME, question=ME if row is QUESTION else "", title="Which port?")
    after = await _look(h)
    assert _shown(after) == (_shown(before) if still else []) and len(before.found) == 1


@pytest.mark.parametrize("row", [QUESTION, PLEASE], ids=["to the crown", "to a human"])
@pytest.mark.parametrize("closed", ["a person's yes", "a reply", "the asker's record lacks it"])
async def test_a_closed_ask_does_not_come_back(restarted: Any, row: Row, closed: str) -> None:  # noqa: F811
    """#730: an agent's check mark is not in the bridge's history, so the asker's own record says what it closed."""
    _before, h = await _asked_before(restarted, row)
    at = int((T0 + 400) * 1000)
    if closed == "a person's yes":
        h.history[0]["metadata"] = {"reactions": [{"user_id": OWNER_ACCOUNT, "emoji_name": "+1", "create_at": at, "anchor": ME}]}
    elif closed == "a reply":
        h.history.append(copy(9, user=OWNER_ACCOUNT, text="4222", bot=False, anchor=ME, props={}, root_id=mm(3), create_at=at, update_at=at))
    else:
        await _states(h)
    assert _found(await _look(h)) == []


@pytest.mark.parametrize("record", [True, False], ids=["the asker's record", "no record"])
async def test_a_day_old_ask_stays_only_by_its_asker_s_record(restarted: Any, record: bool) -> None:  # noqa: F811
    """Without the record nobody can say whether it was closed, and it would be listed for the 14 days of the read."""
    _before, h = await _asked_before(restarted, PLEASE)
    h.history[0]["create_at"] = int((time.time() - 90_000) * 1000)
    if record:
        await _states(h, 3)
    assert [f[:2] for f in _found(await _look(h))] == ([("ask expired", "n1:home:3")] if record else [])


async def test_an_answer_that_approves_nothing_closes_no_copied_ask(restarted: Any) -> None:  # noqa: F811
    """RT-6.42 step 9: the same judgement as on the original, whichever id the reaction was judged under."""
    _before, h = await _asked_before(restarted, PLEASE)
    h.history[0]["metadata"] = {"reactions": [{"user_id": OWNER_ACCOUNT, "emoji_name": "+1", "create_at": int((T0 + 400) * 1000), "anchor": ME}]}
    client = h.p.inbox.client

    async def unapproved(posts: Any) -> set[tuple[str, ...]]:
        return {("reaction", p.id, r.emoji_name, r.user_id) for p in posts for r in p.reactions}
    with pytest.MonkeyPatch.context() as m:
        m.setattr(client, "unapproved", unapproved)
        assert [f[:2] for f in _found(await _look(h))] == [("ask", "n1:home:3")]


# --- a copy written late ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("person", [True, False], ids=["a person's root", "an agent's root"])
async def test_a_late_copy_of_an_older_post_answers_no_newer_question(restarted: Any, person: bool) -> None:  # noqa: F811
    """The stream's order counts, not when the bridge wrote the copy."""
    late: Row = (3, SIBLING, "ack", FYI, "ACK on it")
    h = await _after(restarted, *([late] if person else [ROOT, late]), person=person)
    h.history[1]["create_at"] = h.history[1]["update_at"] = int((T0 + 60 * 7) * 1000)
    await _original(h, (5, "me", "", ACTION, f"@{SIBLING} and this?"), **({"mm_root": mm(1)} if person else {"root": 2}))
    assert _found(await _look(h)) == [("post", "n1:home:5", SIBLING)]


async def test_a_stream_that_counts_from_one_again_makes_no_question_old(restarted: Any) -> None:  # noqa: F811
    """A copy from before the stream was made anew has a higher number than today's posts: no copy orders another."""
    h = await _after(restarted, (60000, SIBLING, "", ACTION, "a word of the old stream"), (5, "me", "", ACTION, f"@{SIBLING} look?"),
                     person=True)
    h.history[1]["create_at"] = int((time.time() - 3 * 86400) * 1000)
    assert _found(await _look(h)) == [("post", "n1:home:5", SIBLING)]


async def test_a_late_waiting_hides_no_task_that_went_on(restarted: Any) -> None:  # noqa: F811
    waiting: Row = (4, SIBLING, "waiting", FYI, "WAITING for the night run")
    h = await _after(restarted, TASK, TAKEN, waiting)
    h.history[2]["create_at"] = int((T0 + 60 * 9) * 1000)
    await _original(h, (6, SIBLING, "progress", FYI, "PROGRESS goes on"), root=2)
    assert [f[:2] for f in _found(await _look(h))] == [("task active", "n1:home:2")]


# --- whose bot an account is -----------------------------------------------------------------------------------------

def test_the_roster_s_bot_is_an_agent_s_where_the_records_are_not_read() -> None:
    """RT-6.14 step 3: by the bridge's bot records, else by the bot the roster shows, whatever else that bot wrote."""
    names = {SIBLINGS_BOT: "bb-sibling", MY_BOT: "bb-me", OWNER_ACCOUNT: ME}
    of_copy = post_of(_copied("agent-x", TAKEN, ""))
    plain = post_of({"id": mm(9), "user_id": SIBLINGS_BOT, "message": "no copy", "create_at": 9})
    claims = post_of(_copied("agent-x", TAKEN, "") | {"id": mm(8), "user_id": OWNER_ACCOUNT})
    tasks.note_agents({}, bots={"bb-sibling": SIBLING})
    assert tasks.copiers([of_copy, plain, claims], names) == {SIBLINGS_BOT: SIBLING}
    assert tasks.copiers([of_copy], names, {MY_BOT: "agent-x"}) == {SIBLINGS_BOT: SIBLING}
    tasks.note_agents({})
    assert tasks.copiers([of_copy], names) == {}
    assert tasks.copiers([of_copy], names, {SIBLINGS_BOT: "agent-y"}) == {SIBLINGS_BOT: "agent-y"}


def test_a_check_without_an_own_name_counts_every_post_as_another_s() -> None:
    p = post_of({"id": mm(1), "user_id": "", "message": "hello", "create_at": 5})
    assert stall.quiet_since([p], ["agent"], "", {MY_BOT: ""}) == (5, 0)


def test_a_post_that_names_its_own_author_waits_for_nobody() -> None:
    agents = {SIBLING: SIBLING, STRANGER: STRANGER}
    text = f"@{SIBLING} here, and @{STRANGER}?"
    assert stall._addressed(text, agents, SIBLING) == [STRANGER]
    assert stall._addressed(text, agents, "") == [SIBLING, STRANGER]
