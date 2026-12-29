"""RT-6.2 step 2: a bus post that reached the agent and needs an answer waits
for one in its thread; the turn end blocks once for it (unanswered.py)."""

from __future__ import annotations

import time

import pytest

from choirbus import a2a, server, turnend, unanswered
from choirbus.mmjson import post_of
from choirbus.websocket_inbox import ClassifiedEvent


UID, WORK, DM, OTHER = "u" * 26, "w" * 26, "d" * 26, "o" * 26
ROOT, MINE = "r" * 26, "m" * 26


def ev(kind, pid="x", root="", gated="", channel=WORK, props=None, type_=""):
    return ClassifiedEvent(kind=kind, gated=gated, post=post_of({
        "id": pid.ljust(26, "0"), "user_id": OTHER, "root_id": root, "channel_id": channel,
        "message": "can you check?", "type": type_, "props": props or {}}))


def item(kind, **extra):
    return {"kind": kind, "post": {"channel": "home", "author": "dembaca"}, **extra}


@pytest.fixture
def delivered(monkeypatch):
    """server._note_unanswered with the bot's id and its threads (MINE) known."""
    async def my_id(_client):
        return UID

    async def in_my_thread(it, uid):
        return (it.get("post") or {}).get("root_id") == MINE

    monkeypatch.setattr(server, "_get_client", lambda: None)
    monkeypatch.setattr(server, "_my_id", my_id)
    monkeypatch.setattr(server, "_in_my_thread", in_my_thread)

    async def deliver(pairs):
        await server._note_unanswered([e for e, _ in pairs], [i for _, i in pairs])
        return [r.post_id[:1] for r in unanswered.read(UID)]
    return deliver


@pytest.mark.asyncio
async def test_what_needs_an_answer(delivered):
    """RT-6.2 step 2: a mention, a DM, a post for the crown holder and a reply
    in the agent's thread wait for an answer, from a human or an agent; an fyi
    post (an agent's ACK, RESULT …), a gated post, a reaction, an expired
    answer, the 👑's advice, a system post, a reminder and the server's own
    event do not."""
    mine = item("watched_channel")
    mine["post"]["root_id"] = MINE
    elsewhere = item("watched_channel")
    elsewhere["post"]["root_id"] = ROOT
    assert await delivered([
        (ev("mention", "a"), item("mention")),
        (ev("dm", "b", channel=DM), item("dm")),
        (ev("watched_channel", "c"), item("watched_channel", for_crown=True)),
        (ev("watched_channel", "d", root=MINE), mine),
        (ev("watched_channel", "e", root=ROOT), elsewhere),
        (ev("mention", "f"), item("mention", from_agent=True, intent="fyi")),
        (ev("mention", "g", gated="not trusted"), item("mention", gated="not trusted")),
        (ev("reaction", "h"), item("reaction")),
        (ev("mention", "i"), item("mention", expired=True)),
        (ev("mention", "j"), item("mention", advice=ROOT)),
        (ev("mention", "k", type_="system_join_channel"), item("mention")),
        (ev("mention", "l", props=a2a.props(kind=a2a.REMINDER)), item("mention")),
        (ev("stall", "n"), item("stall")),
    ]) == ["a", "b", "c", "d"]
    rows = unanswered.read(UID)
    assert (rows[1].channel, rows[1].dm) == ("DM", True)
    assert (rows[3].root_id, rows[3].channel, rows[3].author) == (MINE, "home", "dembaca")
    assert rows[0].root_id == rows[0].post_id  # a root post: answered under itself


@pytest.mark.asyncio
async def test_an_agents_post_counts_only_when_it_wants_an_answer(delivered):
    """RT-6.2 step 2: agent A asks B; B's ACK or RESULT in A's thread is fyi,
    so A owes no answer and the two never block each other in a loop. An
    agent's plain reply in A's thread ("thanks") owes none either; one whose
    word asks for something (BLOCKED, TASK …), a mention or a DM does. A
    human's plain reply there does too."""
    def in_mine(pid, word="", **extra):
        props = {"a2a": a2a.annotate(word)} if word else None
        it = item("watched_channel", **extra)
        it["post"]["root_id"] = MINE
        return ev("watched_channel", pid, root=MINE, props=props), it

    for word in ("ACK", "RESULT", "DONE"):
        assert await delivered([in_mine("a", word, from_agent=True, intent="fyi")]) == []
    assert await delivered([in_mine("b", from_agent=True)]) == []  # a plain "thanks"
    assert await delivered([in_mine("c", "BLOCKED", from_agent=True)]) == ["c"]
    assert await delivered([in_mine("t", "TASK", from_agent=True)]) == ["c", "t"]
    assert await delivered([(ev("mention", "m"), item("mention", from_agent=True))]) == ["c", "t", "m"]
    assert await delivered([(ev("dm", "n", channel=DM), item("dm", from_agent=True))]) == ["c", "t", "m", "n"]
    assert await delivered([in_mine("h")]) == ["c", "t", "m", "n", "h"]


def test_capped_aged_and_kept_across_a_restart(monkeypatch):
    """RT-6.2 step 2: at most MAX, the newest kept; none older than
    MAX_AGE_SEC; the file in the state directory is read again, so a
    restarted server of the same bot keeps them."""
    now = int(time.time())
    for n in range(unanswered.MAX + 3):
        unanswered.add(UID, post_of({"id": f"p{n:02d}".ljust(26, "0"), "channel_id": WORK}),
                       channel="home", author="a", dm=False, now=now - 100 + n)
    rows = unanswered.read(UID)
    assert len(rows) == unanswered.MAX and rows[0].post_id.startswith("p03")
    assert unanswered.path(UID).parent == unanswered.session_file.state_dir()
    # p03 … p12 came at now-97 … now-88: a day after now-92, p08 … p12 are left.
    aged = unanswered.read(UID, now=now - 92 + unanswered.MAX_AGE_SEC)
    assert [r.post_id[:3] for r in aged] == ["p08", "p09", "p10", "p11", "p12"]
    assert unanswered.read(UID, now=now + unanswered.MAX_AGE_SEC + 1) == []


def test_due_until_the_caller_reminds():
    """RT-6.2 step 2: reading the due posts marks nothing; once the caller
    blocked for one (remind), it stays open but blocks no further turn end."""
    unanswered.add(UID, post_of({"id": "a" * 26, "root_id": ROOT, "channel_id": WORK}),
                   channel="home", author="dembaca", dm=False)
    row = {"post_id": "a" * 26, "root_id": ROOT, "channel": "home", "author": "dembaca"}
    assert unanswered.due(UID) == [row] and unanswered.due(UID) == [row]
    assert unanswered.remind(UID, ["b" * 26]) == 0 and unanswered.due(UID) == [row]
    assert unanswered.remind(UID, ["a" * 26]) == 1 and unanswered.due(UID) == []
    assert unanswered.remind(UID, ["a" * 26]) == 0
    assert [r.reminded for r in unanswered.read(UID)] == [True]












def test_the_words_match_the_stop_hook():
    """RT-6.20: the agent reads the same words in every harness."""
    import re
    from pathlib import Path

    hook = (Path(server.__file__).resolve().parents[3] / "hooks" / "stop-inbox-check.sh").read_text()
    said = "".join(re.findall(r'^\s*answer_reason\+?="([^"]*)"$', hook, re.M)).replace("${UNANSWERED}", "~x post r by a")
    assert said == turnend.answer([{"channel": "x", "post_id": "r", "root_id": "r", "author": "a"}])["reason"]


@pytest.mark.parametrize(("author", "to"), [("a" * 26, True), ("hu:alice", False)], ids=["an agent", "a person"])
def test_an_agents_direct_message_is_answered_with_post_message(author, to):
    """RT-6.2 step 2, #1860: it has no thread, so reply_in_thread is refused; a person's takes it (RT-6.67)."""
    unanswered.add(UID, server.Post(id="n1:@dm:5", user_id=author, message="please"), channel="", author="x", dm=True)
    [row] = unanswered.due(UID)
    assert row.get("to") == ("x" if to else None)
    where = turnend.answer([row])["reason"].split(". Answer it there")[0].split(": ", 1)[1]
    assert where == "DM post n1:@dm:5 by x" + (", no thread: post_message(to=x)" if to else "")


def test_the_reason_names_the_post_that_waits_and_its_thread():
    """RT-6.2 step 2, #1860: a newer post in a thread answered before is named itself, with the thread to answer in;
    a root is named once."""
    newer = {"channel": "x", "post_id": "p", "root_id": "r", "author": "a"}
    got = turnend.answer([newer, {**newer, "post_id": "r"}, {**newer, "channel": "DM", "post_id": "d", "root_id": "d"}])
    assert ": ~x post p by a, thread r; ~x post r by a; DM post d by a. Answer it there" in got["reason"]
    assert got["posts"] == ["p", "r", "d"]


@pytest.mark.asyncio
async def test_only_a_pushed_post_waits(delivered, monkeypatch):
    """RT-6.2 step 2, RT-6.12 step 3: a post the channel push held for the
    digest (or dropped) reached nobody yet and waits for no answer; one it
    pushed does."""
    from choirbus import channel

    class Inbox:
        async def ack(self, events, typing=False):
            pass

        def start_typing(self, *a):
            pass

    async def nothing(*a):
        pass

    monkeypatch.setattr(server, "_get_inbox", lambda: Inbox())
    monkeypatch.setattr(server, "_note_delivered", nothing)
    for pid in ("a", "b"):
        e = ev("mention", pid)
        it = server._PushItem(item("mention"))
        it.event, it.batch = e, server._Batch([e])
        if pid == "b":
            it[channel.PUSHED] = True
        await server._push_delivered(it)
    assert [r.post_id[:1] for r in unanswered.read(UID)] == ["b"]


@pytest.mark.asyncio
async def test_resolving_the_ask_settles_its_thread(monkeypatch):
    """RT-6.2 step 2, RT-6.11: resolve_ask answers the ask's thread, with or
    without a note: a human's text answer there is settled by resolving."""
    from fakes import FakeChat

    class Chat(FakeChat):
        async def add_reaction(self, post_id, emoji):
            pass

    chat = Chat(uid=UID)
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    for ask, note in (("a" * 26, ""), ("b" * 26, "merged, thanks")):
        unanswered.add(UID, post_of({"id": "h" * 26, "root_id": ask, "channel_id": WORK}),
                       channel="home", author="dembaca", dm=False)
        await server.resolve_ask(ask, note)
        assert unanswered.read(UID) == []


@pytest.mark.asyncio
async def test_a_held_post_pushed_when_the_crown_returns_waits(delivered):
    """RT-6.2 step 2, RT-6.12 step 3: a post held for the digest and pushed
    once the crown came back (Pusher.recheck) waits for an answer like one
    pushed at once."""
    e = ev("watched_channel", "c")
    it = server._PushItem(item("watched_channel", for_crown=True))
    it.event, it.batch = e, server._Batch([e])
    await server._pushed_later(it)
    assert [r.post_id[:1] for r in unanswered.read(UID)] == ["c"]


@pytest.mark.asyncio
async def test_raw_deliveries_get_names(delivered, monkeypatch):
    """RT-6.2 step 2: wait_for_events(raw=true) hands over the full post,
    without names: the reason still names channel and author."""
    from fakes import FakeChat

    chat = FakeChat(uid=UID, names={OTHER: "dembaca"})
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    await delivered([(ev("mention", "a"), {"kind": "mention", "post": {"id": "a", "user_id": OTHER}})])
    assert unanswered.read(UID)[0].author == "dembaca"
