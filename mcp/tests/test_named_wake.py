"""RT-6.14 step 8 (#1698): an agent's post that names agents wakes only those; the others in its
thread get it in their digest. A BLOCKED post still wakes the thread's starter (RT-6.2 step 4,
RT-6.12 steps 3 and 7)."""

from __future__ import annotations

import asyncio

import pytest

from choirbus import a2a, channel, gate, hookapi, lease, receipt, server, tasks, turnend, unanswered
from choirbus.mmjson import post_of
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

from fakes import WORK, FakeChat

ME, PEER, NAMED, HUMAN = "m" * 26, "p" * 26, "n" * 26, "h" * 26
ROOT, PID = "r" * 26, "q" * 26


@pytest.fixture(autouse=True)
def _roster():
    tasks.note_agents({"agent-me": ME, "agent-peer": PEER, "agent-named": NAMED})
    yield
    tasks.note_agents({})


def _post(message, user=PEER, word="", to="", root=ROOT, pid=PID):
    props = {"a2a": a2a.annotate(message, to=to, kind=word)} if word or to else {}
    return post_of({"id": pid, "user_id": user, "root_id": root, "channel_id": WORK,
                    "message": message, "props": props, "create_at": 1_000})


def _item(post, cls=gate.AGENT, kind="watched_channel", **extra):
    """The item as the server builds it: the agent's marks from the whole post."""
    return {"kind": kind, "from_agent": cls in gate.AGENTS, "post": {"message": post.message},
            **server._agent_marks(cls, post), **({"to": post.to} if post.to == a2a.ALL else {}), **extra}


def _wakes(item, mine=True, my_root=False, coordinator=False):
    return channel.wakes(item, coordinator=coordinator, in_my_thread=mine, my_root=my_root)


@pytest.mark.parametrize("message", ["@agent-named rebase, please", "`@agent-named` owns the fix",
                                     "@Agent-Named. and @nobody-such"])
def test_a_post_that_names_an_agent_leaves_the_rest_of_the_thread_asleep(message):
    item = _item(_post(message))
    assert not _wakes(item)
    assert not _wakes(item, my_root=True)  # the starter too
    assert not _wakes(item, coordinator=True)


@pytest.mark.parametrize("where", ["guest", "lobby"])
def test_a_guest_channel_and_the_lobby_wake_the_thread_as_before(where):
    """No digest is kept there, so the reply would be lost."""
    item = _item(_post("@agent-named rebase")) | {where: True}
    assert _wakes(item)
    assert _wakes(item, my_root=True)


@pytest.mark.parametrize("message", ["main is green again", "@dembaca has merged it",
                                     "@agent-nmaed rebase, please",  # no agent by that name
                                     "@agent-peer is my own name", "mail ops@agent-named.example",
                                     "@agent-named and @channel: main is red"])
def test_a_post_naming_no_other_known_agent_wakes_the_thread_as_before(message):
    assert _wakes(_item(_post(message)))


def test_a_reply_to_the_starter_that_names_only_a_third_agent_does_not_wake_the_starter():
    """The risk the skill names ("name whom you answer"): an answer to the starter that only
    quotes another agent is that agent's; the starter reads it in the digest."""
    reply = _post("I see it like @agent-named")
    assert not _wakes(_item(reply), my_root=True)
    assert not _heard(reply, my_root=True)
    assert _heard(_post("@agent-me I see it like @agent-named"), my_root=True)


def test_the_named_agent_a_dm_to_all_and_a_person_are_as_before():
    named = _post("@agent-named rebase")
    assert _wakes(_item(named, kind="mention"), mine=False)
    assert _wakes(_item(named, kind="dm"), mine=False)
    assert _wakes(_item(_post("@agent-named holds main", to=a2a.ALL)))
    assert _wakes(_item(_post("@agent-named is right", user=HUMAN), cls=gate.TRUSTED))


@pytest.mark.parametrize("mark", [{"departed": "agent-named"}, {"not_here": "agent-named (~ops)"}])
def test_a_gone_or_absent_named_agent_wakes_the_one_that_answers(mark):
    """RT-6.21."""
    assert _wakes(_item(_post("@agent-named rebase"), **mark), mine=False)


def test_an_fyi_post_keeps_its_own_rule():
    item = _item(_post("RESULT @agent-named done", word="RESULT"))
    assert _wakes(item, my_root=True)
    assert not _wakes(item)


@pytest.mark.parametrize("word", ["BLOCKED", "NO", "CANCEL"])
def test_a_blocked_no_or_cancel_post_naming_another_still_wakes_the_starter(word):
    item = _item(_post(f"{word} @agent-named needs the key", word=word))
    assert _wakes(item, my_root=True)
    assert not _wakes(item)


@pytest.mark.parametrize("word", ["HANDOVER", "DELEGATE"])
def test_a_handover_or_delegate_naming_another_does_not_wake_the_starter(word):
    assert not _wakes(_item(_post(f"{word} @agent-named take it", word=word)), my_root=True)


def test_the_digest_still_carries_the_post():
    post = _post("@agent-named rebase, please")
    content = channel.digest([_item(post) | {"post": {"id": PID, "message": post.message}}], 0)
    assert "@agent-named rebase, please" in content["content"]


async def test_a_post_outside_the_home_is_counted_receipted_and_due_as_before(monkeypatch):
    """A guest channel or the lobby: the old rule on the counter, the receipt, /v1/posts and the
    answer due too."""
    there = "g" * 26
    post = _post("BLOCKED @agent-named", word="BLOCKED")
    post = post_of({"id": PID, "user_id": PEER, "root_id": ROOT, "channel_id": there, "message": post.message,
                    "props": {"a2a": a2a.annotate(post.message, kind="BLOCKED")}, "create_at": 1_000})
    client = Chat(_root(PEER), post)

    async def mine(item, uid, **_):
        return True

    assert await gate.left_to_named(client, post, ME) is False
    inbox = WebSocketInbox(client=client, in_my_thread=mine)
    inbox._bot_user_id = ME
    event = ClassifiedEvent(kind="watched_channel", post=post)
    event.for_named = await inbox._for_named(event)
    inbox._queue.put_nowait(event)
    assert sum(row.waiting for row in inbox.queued()) == 1
    await receipt.arrived(client, post, ME, False, True)
    receipt.delivered([PID])
    for _ in range(5):
        await asyncio.sleep(0)
    assert client.reacted == [PID]
    assert hookapi._slim(post, {PEER}, set(), set(), home=False)["names_others"] is False

    async def my_id(_client):
        return ME

    async def in_mine(item, uid):
        return True

    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_my_id", my_id)
    monkeypatch.setattr(server, "_in_my_thread", in_mine)
    item = _item(post, guest=True) | {"post": {"root_id": ROOT, "channel": "there", "author": "agent-peer"}}
    await server._note_unanswered([ClassifiedEvent(kind="watched_channel", post=post, guest=True)], [item])
    assert unanswered.read(ME)


async def test_a_home_that_cannot_be_read_leaves_nothing_to_the_named(monkeypatch):
    """No channel record yet, or a closed home: wake as before."""
    async def broken(_client):
        raise RuntimeError("no channel record")

    monkeypatch.setattr(lease, "home_id", broken)
    post = _post("@agent-named rebase")
    assert await gate.left_to_named(Chat(_root(ME), post), post, ME) is False


async def test_v1_posts_answers_without_a_channel_record_and_wakes_as_before(monkeypatch):
    async def broken(_client):
        raise RuntimeError("no channel record")

    post = _post("@agent-named rebase")
    client = Chat(_root(ME), post)
    status, body = await hookapi.posts(client, {}, {})
    assert [p["names_others"] for p in body["posts"] if p["id"] == PID] == [True]
    monkeypatch.setattr(lease, "home_id", broken)
    status, body = await hookapi.posts(client, {}, {})
    assert status == 200
    assert [p["names_others"] for p in body["posts"] if p["id"] == PID] == [False]


# --- the roster as it stands (over NATS) ----------------------------------------------------


class Source:
    """The NATS rows as lease reads them (NatsPort.roster_rows): an agent that said bye has none."""

    def __init__(self, *rows):
        self.rows = list(rows)

    def own_name(self):
        return ME

    def roster_rows(self, _home):
        return self.rows


def _row(uid, name, bot, status=""):
    return {"id": uid, "username": bot, "names": [uid, name], "reachable": True, "status": status}


def _roster_of(monkeypatch, *rows):
    monkeypatch.setattr(lease, "_nats_home", "agents")
    monkeypatch.setattr(lease, "_nats_source", Source(_row(ME, "agent-me", "cb-me"), *rows))
    tasks.note_agents({n: uid for uid, names in ((ME, ("agent-me", "cb-me")), (NAMED, ("agent-named", "cb-named")))
                       for n in names})


@pytest.mark.parametrize(("rows", "sleeps"), [
    ([_row(NAMED, "agent-named", "cb-named")], True),
    ([], False),  # its session ended: no row, though the last roster read still knows the name
    ([_row(NAMED, "agent-named", "cb-named", status="idle")], False),
    ([_row(NAMED, "agent-named", "cb-named") | {"silent": 1}], False),
])
def test_only_a_named_agent_that_is_awake_now_leaves_the_thread_asleep(rows, sleeps, monkeypatch):
    _roster_of(monkeypatch, *rows)
    assert _wakes(_item(_post("@agent-named rebase")), my_root=True) is not sleeps


async def test_a_roster_that_cannot_be_read_wakes_the_thread_and_keeps_the_post(monkeypatch):
    """In doubt wake, never silent: roster_rows raising loses no post."""
    _roster_of(monkeypatch, _row(NAMED, "agent-named", "cb-named"))

    def broken(_home):
        raise RuntimeError("no rows")

    monkeypatch.setattr(lease._nats_source, "roster_rows", broken)
    post = _post("@agent-named rebase")
    assert _wakes(_item(post))
    assert _heard(post)
    inbox = WebSocketInbox(client=Chat(_root(ME), post))
    inbox._bot_user_id = ME
    event = ClassifiedEvent(kind="watched_channel", post=post)
    event.for_named = await inbox._for_named(event)
    inbox._queue.put_nowait(event)
    assert sum(row.waiting for row in inbox.queued()) == 1


def test_the_listener_judges_anew_so_a_named_agent_gone_later_wakes_the_thread_late(monkeypatch):
    _roster_of(monkeypatch, _row(NAMED, "agent-named", "cb-named"))
    post = _post("@agent-named rebase")
    assert not _heard(post)
    lease._nats_source.rows.pop()
    assert _heard(post)


def test_a_post_naming_me_by_my_bridge_bot_is_not_one_for_others(monkeypatch):
    _roster_of(monkeypatch, _row(NAMED, "agent-named", "cb-named"))
    post = _post("@cb-me and @cb-named rebase")
    assert _wakes(_item(post))
    assert _heard(post)


# --- the listener (GET /v1/wake, RT-6.2 step 4) ---------------------------------------------


def _listed(post, agents=frozenset({PEER})):
    return hookapi._slim(post, set(agents), set(), set(), mine={post.id: (True, False)})


def _heard(post, **over):
    got = turnend.wake([_listed(post) | over], [], me=ME, username="agent-me", since_ms=0,
                       coordinator=False, digest_sec=10 ** 9, now=1)
    return got["wake"]


def test_the_listener_sleeps_over_a_thread_post_that_names_another():
    assert not _heard(_post("@agent-named rebase"))
    assert not _heard(_post("@agent-named rebase"), my_root=True)
    assert _heard(_post("main is green"))
    assert _heard(_post("@agent-me and @agent-named rebase"))
    assert _heard(_post("@agent-named rebase"), absent=True)
    for word in ("BLOCKED", "NO", "CANCEL"):
        waited = _post(f"{word} @agent-named", word=word)
        assert _heard(waited, my_root=True)
        assert not _heard(waited)
    # A person's post as before: anyone's names leave the thread awake.
    person = _post("@agent-named is right", user=HUMAN)
    assert _listed(person)["names_others"] is False


# --- the pending count, the receipt and the answer due --------------------------------------


class Chat(FakeChat):
    def __init__(self, *posts):
        super().__init__(uid=ME, username="agent-me", agents={ME, PEER, NAMED},
                         names={PEER: "agent-peer", ME: "agent-me"}, posts=posts)
        self.reacted: list[str] = []

    async def add_reaction(self, post_id, emoji):
        self.reacted.append(post_id)


def _root(user):
    return post_of({"id": ROOT, "user_id": user, "channel_id": WORK, "message": "the plan", "create_at": 1})


@pytest.mark.parametrize(("message", "word", "starter", "left"), [
    ("@agent-named rebase", "", ME, True),
    ("BLOCKED @agent-named", "BLOCKED", ME, False),
    ("BLOCKED @agent-named", "BLOCKED", PEER, True),
    ("NO, ask @agent-named", "NO", ME, False),
    ("CANCEL @agent-named", "CANCEL", ME, False),
    ("main is green", "", ME, False),
])
async def test_a_post_left_to_the_named_is_neither_counted_nor_receipted(message, word, starter, left,
                                                                         monkeypatch):
    post = _post(message, word=word)
    client = Chat(_root(starter), post)

    async def mine(item, uid, **_):
        return True

    inbox = WebSocketInbox(client=client, in_my_thread=mine)
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    inbox.watched_channel_ids = {WORK}
    event = ClassifiedEvent(kind="watched_channel", post=post)
    assert await inbox._for_named(event) is left
    event.for_named = left
    inbox._queue.put_nowait(event)
    assert sum(row.waiting for row in inbox.queued()) == (0 if left else 1)
    assert await inbox._receipted_here(event) is not left
    event.departed = "agent-named"  # RT-6.21: the answering server counts it again
    assert sum(row.waiting for row in inbox.queued()) == 1

    await receipt.arrived(client, post, ME, False, True)
    receipt.delivered([PID])
    for _ in range(5):
        await asyncio.sleep(0)
    assert client.reacted == ([] if left else [PID])


@pytest.mark.parametrize(("message", "word", "starter", "due"), [
    ("@agent-named TASK: rebase", "TASK", ME, False),
    ("BLOCKED @agent-named", "BLOCKED", ME, True),
    ("BLOCKED @agent-named", "BLOCKED", PEER, False),
])
async def test_an_answer_is_due_only_where_the_post_is_the_agents(message, word, starter, due, monkeypatch):
    """RT-6.2 step 2: a post read with the digest that is another's asks for no answer."""
    post = _post(message, word=word)
    client = Chat(_root(starter), post)

    async def my_id(_client):
        return ME

    async def mine(item, uid):
        return True

    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_my_id", my_id)
    monkeypatch.setattr(server, "_in_my_thread", mine)
    item = _item(post)
    item["post"] = {"root_id": ROOT, "channel": "agents", "author": "agent-peer"}
    await server._note_unanswered([ClassifiedEvent(kind="watched_channel", post=post)], [item])
    assert bool(unanswered.read(ME)) is due


DM_FROM, DM_ID = "alice" + "a" * 20, "n1:@dm:41"  # a NATS agent and its DM (test_receipt)


@pytest.mark.parametrize(("kind", "message", "user", "pid"), [
    ("mention", "@agent-me and @agent-named rebase", PEER, PID),
    ("dm", "ask @agent-named about it", DM_FROM, DM_ID),
])
async def test_a_mention_or_dm_that_names_another_too_is_counted_and_receipted(kind, message, user, pid):
    post = _post(message, user=user, pid=pid)
    client = Chat(_root(ME), post)
    inbox = WebSocketInbox(client=client)
    inbox._bot_user_id = ME
    event = ClassifiedEvent(kind=kind, post=post, channel_type="D" if kind == "dm" else None)
    event.for_named = await inbox._for_named(event)
    inbox._queue.put_nowait(event)
    assert sum(row.waiting for row in inbox.queued()) == 1

    await receipt.arrived(client, post, ME, False, False, kind, kind == "dm")
    receipt.delivered([pid])
    for _ in range(5):
        await asyncio.sleep(0)
    assert client.reacted == [pid]
