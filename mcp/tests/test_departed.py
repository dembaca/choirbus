"""RT-6.21: a mention of a departed agent, or of a live one not in the
channel, is answered once, by the coordinator's server."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest

from fakes import WORK, FakeChat, FakeEvents
from choirbus import channel, departed, gate, server, session_file
from choirbus.mmjson import post_of
from choirbus.model import ChannelUser
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox, classify_post

ME, OLD, IDLE, WORKER, HUMAN = "m" * 26, "o" * 26, "i" * 26, "w" * 26, "h" * 26
FAR, BOB = "x" * 26, "y" * 26
PROJ, HELLO, BYE, LAST = "p" * 26, "e" * 26, "b" * 26, "l" * 26
BASE = "https://chat.example/team/pl/"
MEMBERS = "member:"  # a membership read of one account
NAMED = "named"  # the lookup of bots by name


def _status(emoji, minutes, text=""):
    at = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return {"customStatus": json.dumps({"emoji": emoji, "text": text, "duration": "date_and_time",
                                        "expires_at": at.isoformat()})}


class _Chat(FakeChat):
    """The chat of these tests: the roster of the home (users: members; others: accounts outside
    the channel, bots or a person) as the port gives it. calls: each by-name read and each
    membership read, the costs RT-6.21 counts."""

    permalink_base = BASE
    work_channel_name = "proj"
    project_channel_name = "proj"

    def __init__(self, users: dict[str, dict], others: dict[str, dict]) -> None:
        super().__init__(uid=ME, username="agent-me",
                         names={ME: "agent-me", OLD: "agent-old", IDLE: "agent-idle", WORKER: "agent-w"})
        self.users, self.others = users, others
        self.reads: list[str] = []
        self.fail = False

    @staticmethod
    def _user(u: dict) -> ChannelUser:
        status = json.loads(u["props"].get("customStatus") or "{}") if u.get("props") else {}
        return ChannelUser(id=u["id"], username=u["username"], create_at=u["create_at"], custom_status=status)

    async def work_channel_id(self) -> str:
        return PROJ

    async def channel_users(self, channel_id: str) -> list[ChannelUser]:
        return [self._user(u) for u in self.users.values()]

    async def presences(self, user_ids: list[str]) -> dict[str, str]:
        return {i: "online" for i in user_ids}

    async def bots_named(self, usernames: set[str]) -> dict[str, ChannelUser]:
        self.reads.append(NAMED)
        every = [*self.users.values(), *self.others.values()]
        return {u["username"]: self._user(u) for u in every
                if u["username"] in usernames and u.get("is_bot", u["id"] != BOB)}

    async def is_member(self, channel_id: str, user_id: str) -> bool:
        self.reads.append(MEMBERS + user_id)
        return user_id in self.users

    async def whereabouts(self, channel_id: str, name: str) -> str | None:
        return getattr(self, "where", {}).get(name)

    async def post(self, message, *, channel_id=None, root_id=None, props=None, file_ids=()):
        if self.fail:
            raise RuntimeError("down")
        return await super().post(message, channel_id=channel_id, root_id=root_id, props=props,
                                  file_ids=file_ids)


class Bus:
    """The inbox of agent-me against a fake chat: agent-old said BYE
    and has no status left,
    agent-idle is 💤 on a live lease, agent-w works. Not in the channel:
    agent-far, live with its home ~team-b, and agent-bob, a person."""

    def __init__(self, monkeypatch):
        self.users = {
            ME: {"id": ME, "username": "agent-me", "create_at": 3, "props": _status("crown", 10)},
            OLD: {"id": OLD, "username": "agent-old", "create_at": 1, "props": {}},
            IDLE: {"id": IDLE, "username": "agent-idle", "create_at": 2, "props": _status("zzz", 10)},
            WORKER: {"id": WORKER, "username": "agent-w", "create_at": 4, "props": _status("hammer_and_wrench", 10)},
        }
        self.others = {
            FAR: {"id": FAR, "username": "agent-far", "create_at": 5, "is_bot": True,
                  "props": _status("hammer_and_wrench", 10, "on #12 · ~team-b")},
            BOB: {"id": BOB, "username": "agent-bob", "create_at": 6, "props": {}},
        }
        self.client = _Chat(self.users, self.others)
        now = int(time.time() * 1000)
        self.client.posts = [  # newest first
            {"id": LAST, "user_id": IDLE, "root_id": "", "channel_id": PROJ, "message": "IDLE · waiting", "create_at": now - 5000},
            {"id": BYE, "user_id": OLD, "root_id": HELLO, "channel_id": PROJ, "message": "BYE · done, PR #9 open", "create_at": now - 60_000},
            {"id": HELLO, "user_id": OLD, "root_id": "", "channel_id": PROJ, "message": "HELLO @agent-old\ntask: x", "create_at": now - 600_000},
        ]
        self.posts = self.client.posts
        monkeypatch.setattr(gate, "_coord", None)
        self.events = FakeEvents(connected=False)
        self.inbox = WebSocketInbox(client=self.client, watched_channel_ids={PROJ},
                                    source=self.events)
        self.inbox._bot_user_id, self.inbox._bot_username = ME, "agent-me"

    @property
    def posted(self):
        return self.client.posted

    @property
    def calls(self):
        return self.client.reads

    @property
    def fail(self):
        return self.client.fail

    @fail.setter
    def fail(self, value):
        self.client.fail = value

    async def arrive(self, pid, message, *, user=HUMAN, root="", props=None):
        post = post_of({"id": pid, "user_id": user, "channel_id": PROJ, "root_id": root,
                        "message": message, "props": props or {}})
        kind = classify_post(post, bot_user_id=ME, bot_username="agent-me", channel_type="O",
                             watched_channel_ids={PROJ})
        event = ClassifiedEvent(kind=kind, post=post)
        await self.inbox._departed(event)
        await asyncio.gather(*list(self.inbox._gate_tasks))
        return event


def _crown(uid=ME):
    d = session_file.state_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"coord-{uid}.env").write_text(f"CROWN_UNTIL={int(time.time()) + 600}\n")


@pytest.fixture
def bus(monkeypatch):
    b = Bus(monkeypatch)
    monkeypatch.setattr(server, "_get_client", lambda: b.client)
    return b


def test_mentions_are_the_bus_agents_but_me():
    """RT-6.21: only names with the registrar's prefix, each once, not my own."""
    assert departed.mentioned("@agent-old, @agent-me and @dembaca: ask @Agent-Old. @agent-x.", "agent-me") == [
        "agent-old", "agent-x"]


@pytest.mark.asyncio
async def test_bye_is_answered_once_by_the_coordinator_and_wakes_it(bus):
    """RT-6.21 steps 2–4: the 👑's server says since when and links the BYE,
    once per thread and agent; the event wakes the coordinator, even when it
    is an agent's fyi post."""
    _crown()
    e = await bus.arrive("q" * 26, "ACK @agent-old over to you", user=WORKER, props={"a2a": {"intent": "fyi"}})
    assert e.departed == "agent-old"
    [reply] = bus.posted
    assert reply["root_id"] == "q" * 26 and reply["message"].startswith("\U0001F451 agent-old is gone since ")
    assert f"(BYE), see its handoff: {BASE}{BYE}. I route this instead." in reply["message"]
    [item] = await server._event_items([e])
    assert item["departed"] == "agent-old"
    assert channel.wakes(item | {"intent": "fyi"}, coordinator=True, in_my_thread=False)
    assert channel.notification(item)["meta"]["departed"] == "agent-old"
    await bus.arrive("r" * 26, "@agent-old again?", root="q" * 26)
    assert len(bus.posted) == 1  # that thread knows
    await bus.arrive("s" * 26, "@agent-old?")
    assert len(bus.posted) == 2


@pytest.mark.asyncio
async def test_a_lease_that_ran_out_links_the_last_post(bus):
    """RT-6.21 step 3: no live status: gone since the lease's end."""
    _crown()
    bus.users[IDLE]["props"] = _status("zzz", -30)
    await bus.arrive("q" * 26, "@agent-idle status?")
    [reply] = bus.posted
    assert "agent-idle is gone since " in reply["message"]
    assert f"(its lease ran out), see its last post: {BASE}{LAST}." in reply["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["agent-idle", "agent-w"])
async def test_idle_and_listening_agents_are_not_departed(bus, name):
    """RT-6.21 step 3: 💤 idle on a live lease is not gone; nor is a working agent."""
    _crown()
    e = await bus.arrive("q" * 26, f"@{name} status?")
    assert not e.departed and bus.posted == []


@pytest.mark.asyncio
async def test_a_bye_with_a_live_lease_is_not_departed(bus):
    """RT-6.21 step 3: BYE may mean "task finished": a live lease keeps it here."""
    _crown()
    bus.users[OLD]["props"] = _status("ear", 10)
    e = await bus.arrive("q" * 26, "@agent-old status?")
    assert not e.departed and bus.posted == []


@pytest.mark.asyncio
async def test_only_a_bye_in_the_newest_hello_thread_is_the_handoff(bus):
    """RT-6.21 step 3: gone after a new HELLO: its last post, not the old BYE."""
    _crown()
    bus.posts.insert(0, {"id": "f" * 26, "user_id": OLD, "root_id": "", "message": "HELLO @agent-old",
                         "create_at": int(time.time() * 1000)})
    e = await bus.arrive("q" * 26, "@agent-old status?")
    assert e.departed == "agent-old"
    assert f"(its lease ran out), see its last post: {BASE}{'f' * 26}." in bus.posted[0]["message"]


@pytest.mark.asyncio
async def test_gone_from_the_channel_counts_unknown_names_do_not(bus):
    """RT-6.21 step 3: removed from the work channel with its HELLO still there
    is gone; a name the bus never saw gets no answer."""
    _crown()
    del bus.users[OLD]
    bus.posts.pop(1)  # no BYE: the lease decides, and there is none
    await bus.arrive("q" * 26, "@agent-old and @agent-nobody?")
    [reply] = bus.posted
    assert reply["message"].startswith("\U0001F451 agent-old is gone since ") and "nobody" not in reply["message"]
    assert f"its last post: {BASE}{HELLO}." in reply["message"]


@pytest.mark.asyncio
async def test_only_the_coordinator_answers(bus):
    """RT-6.21 step 2: with a live 👑 elsewhere a worker's server stays out."""
    bus.users[ME]["props"] = _status("hammer_and_wrench", 10)
    bus.users[WORKER]["props"] = _status("crown", 10)
    e = await bus.arrive("q" * 26, "@agent-old?")
    assert not e.departed and bus.posted == []


@pytest.mark.asyncio
@pytest.mark.parametrize("oldest,answers", [(True, False), (False, False)])
async def test_without_a_crown_nobody_answers(bus, oldest, answers):
    """RT-6.21 step 2, #902: no 👑 anywhere: nobody answers, also not the oldest reachable
    agent's server (the roster marks a coordinator only by a crown; no election names one)."""
    bus.users[ME]["props"] = _status("hammer_and_wrench", 10)
    bus.users[OLD]["props"] = {}  # gone: no live status, not reachable
    bus.users[ME]["create_at"] = 1 if oldest else 9
    e = await bus.arrive("q" * 26, "@agent-old?")
    assert bool(e.departed) is answers and len(bus.posted) == int(answers)
    if answers:
        assert bus.posted[0]["message"].startswith("agent-old is gone")


@pytest.mark.asyncio
async def test_a_failed_answer_is_tried_again(bus):
    """RT-6.21 error handling: not posted, not remembered; the wake-up stands."""
    _crown()
    bus.fail = True
    e = await bus.arrive("q" * 26, "@agent-old?")
    assert e.departed == "agent-old" and bus.posted == []
    bus.fail = False
    await bus.arrive("r" * 26, "@agent-old?", root="q" * 26)
    assert len(bus.posted) == 1


# --- not here: a live agent that is no member of the channel ----------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["agent-w", "agent-idle"])
async def test_a_member_gets_no_answer_and_costs_no_read(bus, name):
    """RT-6.21 step 3: a name in the channel's roster is here: no lookup by
    name, no membership read, no answer."""
    _crown()
    e = await bus.arrive("q" * 26, f"@{name} status?")
    assert not e.not_here and not e.departed and bus.posted == []
    assert NAMED not in bus.calls and not any(c.startswith(MEMBERS) for c in bus.calls)


@pytest.mark.asyncio
async def test_a_person_not_in_the_channel_is_left_to_mattermost(bus):
    """RT-6.21 step 3: a person outside the channel, even with the agents'
    prefix, gets no answer; a name without the prefix is not even read."""
    _crown()
    e = await bus.arrive("q" * 26, "@agent-bob and @dembaca, see this")
    assert not e.not_here and not e.departed and bus.posted == []
    assert not any(c.startswith(MEMBERS) for c in bus.calls)


@pytest.mark.asyncio
async def test_an_outgoing_task_names_who_is_not_reachable(bus):
    got, unknown = await departed.unreachable(
        bus.client, "TASK for @agent-old, @agent-idle, @agent-w, @agent-far, @agent-nobody, @agent-me, @dembaca",
        "agent-me", PROJ)
    assert got[0].startswith("agent-old (gone since ") and "BYE" in got[0]
    # a live bot of another home (agent-far) is no longer known: no session reads a Mattermost bot
    assert got[1:] == ["agent-idle (idle, until its human resumes)"]
    # #402: a name no agent has is no unreachable agent, but an unknown name
    assert unknown == ["agent-far (no agent of this bus by that name that I can see)",
                       "agent-nobody (no agent of this bus by that name that I can see)"]


@pytest.mark.asyncio
async def test_an_outgoing_task_names_a_silent_agent(bus):
    """RT-6.14 step 10, RT-6.6 step 1: a 💤 whose text says `silent` has a
    session that shows no sign of life (ADR-007 amendment step 1)."""
    bus.users[IDLE]["props"] = _status("zzz", 10, "silent · no sign since 14:05Z · ~proj")
    got = (await departed.unreachable(bus.client, "TASK for @agent-idle", "agent-me", PROJ))[0]
    assert got == ["agent-idle (silent, its session shows no sign of life)"]


@pytest.mark.asyncio
async def test_an_offline_agent_and_one_with_no_mention_or_only_reachable_ones(bus, monkeypatch):
    async def offline(ids):
        return {i: ("offline" if i == WORKER else "online") for i in ids}
    monkeypatch.setattr(bus.client, "presences", offline)
    assert (await departed.unreachable(bus.client, "TASK @agent-w", "agent-me", PROJ))[0] == ["agent-w (offline)"]
    monkeypatch.undo()
    assert (await departed.unreachable(bus.client, "TASK for nobody", "agent-me", PROJ))[0] == []
    assert (await departed.unreachable(bus.client, "TASK @agent-w", "agent-me", PROJ))[0] == []


@pytest.mark.asyncio
async def test_unreadable_agents_give_no_warning(bus):
    bus.fail = False
    async def broken(channel_id):
        raise RuntimeError("down")
    bus.client.channel_users = broken
    assert (await departed.unreachable(bus.client, "TASK @agent-old", "agent-me", PROJ))[0] == []


@pytest.fixture
def posting(bus):
    """The bus, as a tool's post reads it besides the roster."""
    return bus


@pytest.mark.asyncio
@pytest.mark.parametrize("word, warned", [("TASK", True), ("DELEGATE", True), ("ACK", False), ("RESULT", False),
                                          ("IDLE", False), ("", False)])
async def test_only_a_task_or_delegate_is_checked_and_it_is_posted_anyway(posting, word, warned):
    bus = posting
    out = await server.post_as_bot(bus.client, f"{word} @agent-idle please look".strip(), kind="")
    assert bus.posted, "the post goes out in every case"
    assert ("not_reachable" in out) == warned
    if warned:
        assert out["not_reachable"] == ["agent-idle (idle, until its human resumes)"]
        assert out["warning"].startswith(f"this {word} names agents the roster does not show as reachable")


@pytest.mark.asyncio
async def test_a_reply_checks_the_channel_of_its_thread_and_a_dm_not_at_all(posting):
    bus = posting
    out = await server.reply_as_bot(bus.client, HELLO, "TASK @agent-old go")
    assert [n.split(" ")[0] for n in out["not_reachable"]] == ["agent-old"]
    out = await server.post_as_bot(bus.client, "TASK @agent-old go", to="agent-w")
    assert "not_reachable" not in out


GUEST = "g" * 26


@pytest.mark.asyncio
async def test_a_channel_that_is_not_the_home_is_checked_against_the_homes_roster(bus):
    """RT-6.14 step 10: a guest channel or the lobby has no roster of its own here (#1548): the
    home's agents count, whatever that channel's members are."""
    everyone = await bus.client.channel_users(PROJ)
    only_w = [u for u in everyone if u.username == "agent-w"]

    async def users(channel_id):
        return only_w if channel_id == GUEST else everyone
    bus.client.channel_users = users

    async def member(channel_id, user_id):
        return channel_id != GUEST
    bus.client.is_member = member
    assert (await departed.unreachable(bus.client, "TASK @agent-w @agent-idle", "agent-me", GUEST))[0] == [
        "agent-idle (idle, until its human resumes)"]


@pytest.mark.asyncio
async def test_a_member_beyond_the_first_page_of_a_big_channel_is_reachable(bus):
    """A channel of more than 200 accounts lists a page: a live member the page lacks is no absent one."""
    everyone = await bus.client.channel_users(PROJ)

    async def page(channel_id):
        return [u for u in everyone if u.username != "agent-w"]
    bus.client.channel_users = page

    async def member(channel_id, user_id):
        return True
    bus.client.is_member = member
    assert (await departed.unreachable(bus.client, "TASK @agent-w", "agent-me", PROJ))[0] == []


from fakes import NatsStub  # noqa: E402,F401


async def test_a_nats_name_here_counts_as_present_and_one_elsewhere_is_not_here():
    """RT-6.37: where a NATS name is comes from the claims, not from a Mattermost bot."""
    a, b, c, d = "a" * 25, "b" * 25, "c" * 25, "d" * 25
    client = NatsStub({a: "here", b: "elsewhere", c: "gone", d: None})
    assert await departed._present(client, WORK, [a, b, c, d]) == [a]
    assert await departed.elsewhere(client, WORK, [a, b, c, d]) == [departed.Elsewhere(b, "")]
    assert departed.not_here(await departed.elsewhere(client, WORK, [b])) == b


async def test_a_client_without_whereabouts_leaves_a_nats_name_alone():
    name = "a" * 25

    class Plain(NatsStub):
        whereabouts = None

    assert await departed._present(Plain({}), WORK, [name]) == []
    assert await departed.elsewhere(Plain({}), WORK, [name]) == []


NATS_FAR = "agent-" + "b" * 25  # a NATS name (no Mattermost account), fresh in another home


@pytest.mark.asyncio
async def test_a_nats_agent_elsewhere_is_told_once_per_thread(bus):
    """RT-6.21 step 4 on the NATS side: a NATS name that is fresh but no member of this home is
    told once per thread, with the event's `not_here`; a later mention in the thread adds no
    second answer, a new thread does."""
    _crown()
    bus.client.where = {NATS_FAR: "elsewhere"}
    e = await bus.arrive("q" * 26, f"@{NATS_FAR} wäre das")
    assert e.not_here.startswith(NATS_FAR) and not e.departed
    [reply] = bus.posted
    assert reply["root_id"] == "q" * 26 and f"{NATS_FAR} is not in ~proj" in reply["message"]
    e = await bus.arrive("r" * 26, f"@{NATS_FAR} again?", root="q" * 26)
    assert e.not_here and len(bus.posted) == 1
    await bus.arrive("s" * 26, f"@{NATS_FAR}?")
    assert len(bus.posted) == 2


@pytest.mark.asyncio
async def test_a_post_that_names_an_absent_agent_gets_the_no_agent_mark(bus):
    """#893 (RT-6.21): the answering server marks the post (the ghost) besides the note, also one
    in a thread told before; a server that does not answer sets none; a failed mark never raises."""
    reacted = []

    async def add_reaction(post_id, emoji):
        reacted.append((post_id, emoji))
    bus.client.add_reaction = add_reaction
    _crown()
    await bus.arrive("q" * 26, "@agent-old over to you")
    await bus.arrive("r" * 26, "@agent-old again?", root="q" * 26)
    assert reacted == [("q" * 26, "ghost"), ("r" * 26, "ghost")] and len(bus.posted) == 1
    reacted.clear()
    await bus.arrive("s" * 26, "no one named here")
    assert reacted == []

    async def refuse(post_id, emoji):
        raise OSError("no")
    bus.client.add_reaction = refuse
    await bus.arrive("t" * 26, "@agent-old?")


@pytest.mark.asyncio
async def test_a_server_that_does_not_answer_sets_no_mark(bus):
    """#893: with a live 👑 elsewhere the worker's server stays out and marks nothing."""
    reacted = []

    async def add_reaction(post_id, emoji):
        reacted.append((post_id, emoji))
    bus.client.add_reaction = add_reaction
    bus.users[ME]["props"] = _status("hammer_and_wrench", 10)
    bus.users[WORKER]["props"] = _status("crown", 10)
    await bus.arrive("q" * 26, "@agent-old?")
    assert reacted == []


@pytest.mark.asyncio
async def test_no_mark_when_a_present_agent_is_named_too(bus):
    """#893 review: a post that names an absent agent and one that is here is receipted by the
    present one's server, so the 👻 would say nobody will: the answering server sets none."""
    reacted = []

    async def add_reaction(post_id, emoji):
        reacted.append((post_id, emoji))
    bus.client.add_reaction = add_reaction
    bus.users[IDLE]["props"] = _status("hammer_and_wrench", 10)  # agent-idle is here and working
    _crown()
    await bus.arrive("q" * 26, "@agent-old and @agent-idle, over to you")
    assert reacted == []
    await bus.arrive("r" * 26, "@agent-old alone")
    assert reacted == [("r" * 26, "ghost")]


@pytest.mark.asyncio
async def test_no_mark_on_a_gated_post(bus):
    """#893 review, RT-6.16: a post the server gates (it wakes nobody) is looked at the same, but
    the answering server sets no 👻 reaction on it; the same post ungated gets one."""
    reacted = []

    async def add_reaction(post_id, emoji):
        reacted.append((post_id, emoji))
    bus.client.add_reaction = add_reaction
    _crown()
    e = await bus.arrive("q" * 26, "@agent-old over to you")
    await asyncio.sleep(0)
    assert reacted == [("q" * 26, "ghost")]
    reacted.clear()
    e.gated = "untrusted"
    await bus.inbox._departed(e)
    await asyncio.sleep(0)
    assert reacted == []


@pytest.mark.asyncio
async def test_a_broadcast_counts_as_receipted_here_only_in_the_home(bus):
    """#893, follow-up of the #917 review: `_receipted_here` (no 👻 where this server receipts anyway)
    counts `@channel` only in the home, as `receipt._names_me` does; in the lobby or a guest channel
    nobody receipts it."""
    e = await bus.arrive("q" * 26, "@channel standup now")
    assert await bus.inbox._receipted_here(e)
    e.lobby = True
    assert not await bus.inbox._receipted_here(e)
    e.lobby, e.guest = False, True
    assert not await bus.inbox._receipted_here(e)


# --- the gaps of `gone`: branches no existing row turns red without -------------------

from typing import Any  # noqa: E402

from choirbus import lease  # noqa: E402


class _GoneChat:
    """A minimal client for direct `gone` calls: posts as raw dicts, presences as a map
    (or a raise) — answered only with what the map gives, every read recorded."""

    work_channel_name = "proj"

    def __init__(self, posts=(), presence=None, presence_raises=False):
        self._posts = list(posts)
        self._presence = presence or {}
        self._presence_raises = presence_raises
        self.reads: list[str] = []

    async def work_channel_id(self) -> str:
        return PROJ

    async def channel_posts(self, channel_id: str, *, per_page: int | None = None) -> list[Any]:
        self.reads.append("posts")
        return [post_of(p) for p in self._posts]

    async def presences(self, user_ids: list[str]) -> dict[str, str]:
        self.reads.append("presences")
        if self._presence_raises:
            raise RuntimeError("down")
        return {i: self._presence[i] for i in user_ids if i in self._presence}


def _gpost(pid: str, uid: str, message: str, *, root: str = "", at: int = 0, **extra: Any) -> dict:
    return {"id": pid, "user_id": uid, "channel_id": PROJ, "root_id": root,
            "message": message, "create_at": at, **extra}


@pytest.mark.asyncio
async def test_gone_tells_nobody_as_gone_while_the_bus_cannot_be_read(monkeypatch):
    """With the NATS side unreadable `gone` returns [] without reading the channel — the old
    row's fake would have returned [] anyway, so this row spies on the reads."""
    monkeypatch.setattr(lease, "nats_unreadable", lambda name: True)
    client = _GoneChat([_gpost(HELLO, OLD, "HELLO @agent-old", at=1)])
    assert await departed.gone(client, ["agent-old"]) == []
    assert client.reads == []                     # not even the channel's posts are read


@pytest.mark.asyncio
async def test_gone_with_rows_supplied_never_reads_the_members_again(monkeypatch):
    """Rows read already are used as they are; a second read of the members would change
    nothing today, so this row makes the second read refuse."""
    async def refuse(client, channel_id):
        raise AssertionError("members read again")
    monkeypatch.setattr(departed, "_members", refuse)
    rows = {"agent-w": {"id": WORKER, "live": True}}
    assert await departed.gone(_GoneChat([]), ["agent-w"], rows) == []   # live: here
    with pytest.raises(AssertionError):
        await departed.gone(_GoneChat([]), ["agent-w"])                   # the spy bites


@pytest.mark.asyncio
async def test_gone_links_the_bye_of_the_hello_thread_not_the_newest_own_post():
    """Typed, deleted and reply posts are neither the HELLO nor the last post, and the last
    post is the newest of the HELLO's thread, not simply the newest own post — with any of
    those filters out, the departure would link the wrong post or miss the BYE."""
    uid = "z" * 26
    bye_id, outside_id = "b" * 26, "n" * 26
    posts = [
        _gpost("d" * 26, uid, "HELLO @agent-z", at=100, delete_at=1),          # deleted
        _gpost("t" * 26, uid, "HELLO @agent-z", at=90, type="system_header"),  # typed
        _gpost("r" * 26, uid, "HELLO @agent-z", root="q" * 26, at=80),         # a reply
        _gpost(outside_id, uid, "working on y", root="q" * 26, at=70),         # newest own, other thread
        _gpost(bye_id, uid, "BYE · done", root=HELLO, at=60),                  # the BYE in the thread
        _gpost(HELLO, uid, "HELLO @agent-z", at=50),                           # the HELLO
    ]
    (d,) = await departed.gone(_GoneChat(posts), ["agent-z"], {})
    assert (d.bye, d.post_id, d.since_ms) == (True, bye_id, 60)


@pytest.mark.asyncio
async def test_gone_skips_the_author_read_when_every_name_has_a_row(monkeypatch):
    """With every name in `rows` the author map is not read; with a name outside it, it is."""
    async def refuse(client, posts):
        raise AssertionError("authors read")
    monkeypatch.setattr(departed, "_authors", refuse)
    rows = {"agent-w": {"id": WORKER, "live": True}}
    assert await departed.gone(_GoneChat([]), ["agent-w"], rows) == []
    with pytest.raises(AssertionError):
        await departed.gone(_GoneChat([]), ["agent-nobody"], rows)


@pytest.mark.asyncio
async def test_gone_of_no_names_is_no_departure():
    """No names, no departures — with and without rows supplied."""
    assert await departed.gone(_GoneChat([]), []) == []
    assert await departed.gone(_GoneChat([]), [], {}) == []


@pytest.mark.asyncio
async def test_gone_with_an_empty_row_uses_the_hello_and_the_own_posts():
    """An empty row {} gives no uid (the HELLO names the agent) yet counts as a row: no NATS
    presence read — the uid is a NATS id, so without the row the presence would be read — and
    `since` comes from the own posts."""
    uid = "agent-" + "z" * 25                     # a NATS id: no Mattermost id, presence would ask
    posts = [_gpost(LAST, uid, "working on x", at=70), _gpost(HELLO, uid, "HELLO @agent-z", at=50)]
    client = _GoneChat(posts)
    (d,) = await departed.gone(client, ["agent-z"], {"agent-z": {}})
    assert (d.since_ms, d.bye, d.post_id) == (70, False, LAST)
    assert "presences" not in client.reads        # a row, though empty, skips the presence read


@pytest.mark.asyncio
async def test_gone_reads_the_presence_only_for_a_rowless_nats_uid():
    """A rowless uid that is no Mattermost id asks the NATS presence: online or away is here,
    offline or unanswered is gone — the fake answers only what it was given, so the unanswered
    case exercises `_here`'s default — a failed read tells nobody as gone."""
    uid = "n1:home:9"                              # no Mattermost id: the presence decides
    posts = [_gpost(HELLO, uid, "HELLO @agent-z", at=50)]

    async def gone_with(presence, raises=False):
        return await departed.gone(_GoneChat(posts, presence=presence, presence_raises=raises),
                                   ["agent-z"], {})

    assert await gone_with({uid: "online"}) == []   # fresh: here
    assert await gone_with({uid: "away"}) == []     # fresh: here
    (d,) = await gone_with({uid: "offline"})
    assert (d.bye, d.post_id) == (False, HELLO)     # offline: gone, linking the HELLO
    (d,) = await gone_with({})                      # unanswered: the default is offline
    assert d.post_id == HELLO
    assert await gone_with({}, raises=True) == []   # unreadable: nobody is told as gone


@pytest.mark.asyncio
async def test_gone_since_is_the_lease_end_not_the_newest_own_post():
    """With a row, `since` is the lease's end (until_ms), not the newest own post's time."""
    row = {"id": WORKER, "live": False, "until_ms": 4242}
    posts = [_gpost(LAST, WORKER, "working on x", at=70), _gpost(HELLO, WORKER, "HELLO @agent-w", at=50)]
    (d,) = await departed.gone(_GoneChat(posts), ["agent-w"], {"agent-w": row})
    assert d.since_ms == 4242                      # not 70
    assert (d.bye, d.post_id) == (False, LAST)


@pytest.mark.asyncio
async def test_gone_with_a_known_uid_and_no_own_posts_has_no_since_and_no_link():
    """A row names the uid but the channel holds no post of it: since 0, no post id."""
    row = {"id": WORKER, "live": False, "until_ms": 0}
    (d,) = await departed.gone(_GoneChat([]), ["agent-w"], {"agent-w": row})
    assert (d.since_ms, d.bye, d.post_id) == (0, False, "")


@pytest.mark.asyncio
async def test_gone_reads_the_hello_authors_when_only_some_names_have_no_row(monkeypatch):
    """The author map is read when ANY name has no row, not only when ALL have none: one name
    rowless beside one with a row still gets its HELLO found, and the read happens."""
    calls = []

    async def spy(client, posts):
        calls.append(len(posts))
        return {}
    monkeypatch.setattr(departed, "_authors", spy)
    rows = {"agent-w": {"id": WORKER, "live": True}}
    posts = [_gpost(HELLO, OLD, "HELLO @agent-old", at=50)]
    (d,) = await departed.gone(_GoneChat(posts), ["agent-w", "agent-old"], rows)
    assert calls == [1]                       # read for the rowless name, not only when all are
    assert (d.post_id, d.bye, d.since_ms) == (HELLO, False, 50)


@pytest.mark.asyncio
async def test_gone_finds_the_hello_by_the_rows_uid_not_by_name():
    """With a row, the HELLO is the one by the row's uid, not the first that names the agent:
    a newer HELLO by another author that names the agent must not win the trace."""
    uid, other = "x" * 26, "y" * 26
    bye_id, hello_id, stranger_id = "b" * 26, "e" * 26, "s" * 26
    posts = [
        _gpost(stranger_id, other, "HELLO @agent-z", at=90),   # newer, names the agent, wrong author
        _gpost(bye_id, uid, "BYE · done", root=hello_id, at=60),
        _gpost(hello_id, uid, "HELLO @agent-z", at=50),         # the row's uid's HELLO
    ]
    (d,) = await departed.gone(_GoneChat(posts), ["agent-z"], {"agent-z": {"id": uid, "live": False}})
    assert (d.bye, d.post_id, d.since_ms) == (True, bye_id, 60)


# --- the gaps of `unreachable`: branches no existing row turns red without ------------

@pytest.mark.asyncio
async def test_unreachable_of_no_mention_reads_no_roster(monkeypatch):
    """No name mentioned, no roster read — the fall-through would give the same ([], []), so
    this row spies on the read."""
    calls = []

    async def spy(client, channel_id):
        calls.append(channel_id)
        return {}
    monkeypatch.setattr(departed, "_members", spy)
    client = _GoneChat([])
    assert await departed.unreachable(client, "just a note, no names", "agent-me", PROJ) == ([], [])
    assert calls == []
    await departed.unreachable(client, "TASK @agent-w", "agent-me", PROJ)
    assert calls == [PROJ]                       # the spy bites when a name is mentioned


@pytest.mark.asyncio
async def test_unreachable_never_names_me_or_my_own_names(monkeypatch):
    """A message naming me or my own names yields no warning, even when the roster knows no
    such agent — without the exclusion they would land in the unknown list."""
    async def no_rows(client, channel_id):
        return {}
    monkeypatch.setattr(departed, "_members", no_rows)
    client = _GoneChat([])
    assert await departed.unreachable(client, "TASK @agent-me", "agent-me", PROJ) == ([], [])
    assert await departed.unreachable(client, "TASK @agent-own", "agent-me", PROJ,
                                     own=("agent-own",)) == ([], [])


@pytest.mark.asyncio
async def test_unreachable_clears_the_names_present_after_all(monkeypatch):
    """A name the roster page lacks but that is present after all is not warned about — the
    clearing is what the big-channel row could not see (its bot stub is empty)."""
    async def no_rows(client, channel_id):
        return {}
    seen = []

    async def present(client, channel_id, names):
        seen.append(list(names))
        return list(names)
    monkeypatch.setattr(departed, "_members", no_rows)
    monkeypatch.setattr(departed, "_present", present)
    got, unknown = await departed.unreachable(_GoneChat([]), "TASK @agent-w @agent-x", "agent-me", PROJ)
    assert (got, unknown) == ([], [])
    assert seen == [["agent-w", "agent-x"]]      # only the absent names are asked


@pytest.mark.asyncio
async def test_unreachable_with_every_name_reachable_calls_no_gone_and_no_elsewhere(monkeypatch):
    """Nothing bad: the walk ends before `gone` or `elsewhere` — the fall-through would give
    the same ([], []), so this row spies on the calls."""
    async def rows(client, channel_id):
        return {"agent-w": {"reachable": True}}
    async def gone_spy(*args, **kwargs):
        raise AssertionError("gone called")
    async def elsewhere_spy(*args, **kwargs):
        raise AssertionError("elsewhere called")
    monkeypatch.setattr(departed, "_members", rows)
    monkeypatch.setattr(departed, "gone", gone_spy)
    monkeypatch.setattr(departed, "elsewhere", elsewhere_spy)
    assert await departed.unreachable(_GoneChat([]), "TASK @agent-w", "agent-me", PROJ) == ([], [])


@pytest.mark.asyncio
async def test_unreachable_checks_the_gone_of_an_absent_name_with_a_hello(bus, monkeypatch):
    """An absent name (no row) whose HELLO the channel still holds is checked for gone —
    without it, it would be only an unknown name."""
    async def no_rows(client, channel_id):
        return {}
    monkeypatch.setattr(departed, "_members", no_rows)
    got, unknown = await departed.unreachable(bus.client, "TASK @agent-old", "agent-me", PROJ)
    assert got[0].startswith("agent-old (gone since ") and "BYE" in got[0]
    assert unknown == []


@pytest.mark.asyncio
async def test_unreachable_calls_gone_only_in_the_work_channel_with_names_left(monkeypatch):
    """`gone` is called only in the work channel and only with names left; a guest channel or
    an all-idle set never calls it — and a lease-bad name with no departure renders through
    the dict arm."""
    calls = []

    async def gone_spy(client, names, rows=None):
        calls.append(list(names))
        return []

    async def elsewhere_spy(client, channel_id, names):
        return []

    def rows_of(row):
        async def rows(client, channel_id):
            return {"agent-w": row, "agent-idle": row}
        return rows

    monkeypatch.setattr(departed, "gone", gone_spy)
    monkeypatch.setattr(departed, "elsewhere", elsewhere_spy)
    lease_row = {"reachable": False, "live": False}
    monkeypatch.setattr(departed, "_members", rows_of(lease_row))
    got, _ = await departed.unreachable(_GoneChat([]), "TASK @agent-w", "agent-me", PROJ)
    assert calls == [["agent-w"]]
    assert got == ["agent-w (its lease ran out)"]     # the dict arm, no departure

    calls.clear()
    got, _ = await departed.unreachable(_GoneChat([]), "TASK @agent-w", "agent-me", GUEST)
    assert calls == []                                # not the work channel: no gone read
    assert got == ["agent-w (its lease ran out)"]

    idle_row = {"reachable": False, "live": True, "emoji": "zzz", "text": ""}
    monkeypatch.setattr(departed, "_members", rows_of(idle_row))
    calls.clear()
    got, _ = await departed.unreachable(_GoneChat([]), "TASK @agent-idle", "agent-me", PROJ)
    assert calls == []                                # nothing left for gone: all idle
    assert got == ["agent-idle (idle, until its human resumes)"]


@pytest.mark.asyncio
async def test_unreachable_renders_the_elsewhere_names_and_filters_the_call(monkeypatch):
    """The names neither in the rows nor in the departures go to `elsewhere`, and their answer
    renders as live in ~home or in another channel; a departure with since 0 and no BYE renders
    without a since and with the lease text."""
    asked = []

    async def no_rows(client, channel_id):
        return {}

    async def gone_spy(client, names, rows=None):
        return [departed.Departure(names[0], 0, False, "")]

    async def elsewhere_spy(client, channel_id, names):
        asked.append(list(names))
        return [departed.Elsewhere(n, "team-b" if n == "agent-far" else "") for n in names]

    monkeypatch.setattr(departed, "_members", no_rows)
    monkeypatch.setattr(departed, "gone", gone_spy)
    monkeypatch.setattr(departed, "elsewhere", elsewhere_spy)
    got, unknown = await departed.unreachable(
        _GoneChat([]), "TASK @agent-old @agent-far @agent-near", "agent-me", PROJ)
    assert asked == [["agent-far", "agent-near"]]   # agent-old is in the departures: not asked
    assert got == ["agent-old (gone, its lease ran out)",
                   "agent-far (live in ~team-b, not in this channel)",
                   "agent-near (live in another channel, not in this channel)"]
    assert unknown == []


@pytest.mark.asyncio
async def test_unreachable_says_silent_for_a_reachable_row_with_silent_text(monkeypatch):
    """The silent arm for a reachable row (a silent holder in its last crown lease) through
    `unreachable` — the existing silent row takes the idle-text arm."""
    async def rows(client, channel_id):
        return {"agent-w": {"reachable": True, "text": "silent · no sign since 14:05Z"}}
    monkeypatch.setattr(departed, "_members", rows)
    got, unknown = await departed.unreachable(_GoneChat([]), "TASK @agent-w", "agent-me", PROJ)
    assert got == ["agent-w (silent, its session shows no sign of life)"]
    assert unknown == []


def test_did_you_mean_finds_a_close_name_without_a_nats_tail():
    """The fuzzy arm — a non-NATS typo close to a roster key (the existing positive rows all
    use the NATS-tail return)."""
    rows = {"agent-worker": {"id": WORKER, "username": "agent-worker"}}
    assert departed.did_you_mean("agent-workr", rows) == "agent-worker"
    assert departed.did_you_mean("agent-zzzzzz", rows) == ""


@pytest.mark.asyncio
async def test_unreachable_treats_a_non_string_whereabouts_as_not_here(monkeypatch):
    """A whereabouts answer that is no string reads as None: a NATS-form name stays absent
    and lands in the unknown list, not in a warning (a name no NATS form never asks)."""
    name = "agent-" + "x" * 25                     # a NATS name: the whereabouts is asked

    class OddChat(_GoneChat):
        async def whereabouts(self, channel_id, asked):
            return 42

    async def no_rows(client, channel_id):
        return {}
    monkeypatch.setattr(departed, "_members", no_rows)
    got, unknown = await departed.unreachable(OddChat([]), f"TASK @{name}", "agent-me", PROJ)
    assert got == []
    assert unknown == [f"{name} (no agent of this bus by that name that I can see)"]


@pytest.mark.asyncio
async def test_unreachable_asks_present_only_about_the_absent_names(monkeypatch):
    """`_present` is asked about the absent names only: a name the roster shows reachable is
    not asked about — asking about every named name would read more than the answer needs."""
    seen = []

    async def present(client, channel_id, names):
        seen.append(list(names))
        return []

    async def rows(client, channel_id):
        return {"agent-worker": {"id": WORKER, "username": "agent-worker", "reachable": True}}
    monkeypatch.setattr(departed, "_members", rows)
    monkeypatch.setattr(departed, "_present", present)
    got, unknown = await departed.unreachable(
        _GoneChat([]), "TASK @agent-worker @agent-zzzzzz", "agent-me", PROJ)
    assert seen == [["agent-zzzzzz"]]          # only the absent name is asked about
    assert got == []
    assert unknown == ["agent-zzzzzz (no agent of this bus by that name that I can see)"]


@pytest.mark.asyncio
async def test_unreachable_asks_elsewhere_only_about_names_without_a_row(monkeypatch):
    """`elsewhere` is asked about the bad names no row names (and none found gone): a name
    with a row — here one whose lease ran out — is not asked about."""
    seen = []

    async def elsewhere_spy(client, channel_id, names):
        seen.append(list(names))
        return []

    async def gone_spy(client, names, rows=None):
        return []

    async def rows(client, channel_id):
        return {"agent-w": {"id": WORKER, "username": "agent-w",
                            "reachable": False, "live": False}}
    monkeypatch.setattr(departed, "_members", rows)
    monkeypatch.setattr(departed, "gone", gone_spy)
    monkeypatch.setattr(departed, "elsewhere", elsewhere_spy)
    got, unknown = await departed.unreachable(
        _GoneChat([]), "TASK @agent-w @agent-zzzzzz", "agent-me", PROJ)
    assert seen == [["agent-zzzzzz"]]          # agent-w has a row: not asked about
    assert got == ["agent-w (its lease ran out)"]
    assert unknown == ["agent-zzzzzz (no agent of this bus by that name that I can see)"]


@pytest.mark.asyncio
async def test_unreachable_did_you_mean_never_suggests_the_sender(monkeypatch):
    """The unknown name's hint never suggests the sender: a row of the sender close to the
    named name is excluded (`me` in `_render`), so there is no 'did you mean' at all here."""

    async def rows(client, channel_id):
        return {"agent-me": {"id": ME, "username": "agent-me", "reachable": True}}
    monkeypatch.setattr(departed, "_members", rows)
    got, unknown = await departed.unreachable(_GoneChat([]), "TASK @agent-mr", "agent-me", PROJ)
    assert got == []
    assert unknown == ["agent-mr (no agent of this bus by that name that I can see)"]
