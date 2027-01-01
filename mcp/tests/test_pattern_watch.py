"""The watch of an `ad-hoc` home, which wakes no model (RT-6.62 step 9, ADR-026 point 5, #807).

On the crown's fake bus of test_crown_nats.py (World) with the pattern records of test_pattern_crown.py: exactly
one server watches (the first of the owner's agents in the open call's order, opencall.watch), the next once it
leaves; it names open tasks and every trusted person's open call nobody took (no counted 👀, no counted `ACK`),
also one that came `replayed` and was never followed as a call here, not an untrusted one; it reminds in the
item's thread with RT-6.19 step 4's backoff, as a system reply with no live mention, never twice for one item and
period, and wakes no session; in `coordinator`, and after the switch back, nothing watches.
"""
from __future__ import annotations

import time
from typing import Any

import pytest
from test_foreigngate import proven
from test_crown_nats import HOME, NAME_A, NAME_B, NAME_ME, World
from test_pattern_crown import ad_hoc, alices_host, coordinator, w  # noqa: F401 — the fixtures
from test_pattern import rec
from test_pattern_open_call import NAME_F, OWNER_POST, _agents, _as
from test_pinning import DAY
from test_pinning import NOW as SIGNED
from unsigned_world import ALICE, BOB, signed

from choirbus import a2a, lease, opencall, pattern, stall
from choirbus.mmjson import post_of
from choirbus.model import Mark, Me, Post, Reaction, RosterEntry, Thread

NOW = time.time()


def at_min(ago: float) -> int:
    return int((NOW - ago * 60) * 1000)


class Chat:
    """What the stall check reads of the home and what the watch posts (test_stall.py's client, with NATS names)."""

    token = "t"
    session = None
    channel_name = project_channel_name = ""

    def __init__(self, *posts: Post) -> None:
        self.posts = list(posts)
        self.sent: list[dict[str, Any]] = []

    async def posts_after(self, since_ms: int, channel_id: str | None = None) -> list[Post]:
        return sorted(self.posts, key=lambda p: p.create_at)

    async def usernames(self, ids: Any) -> dict[str, str]:
        return {i: ("dembaca" if i == OWNER_POST else i) for i in ids}

    async def unapproved(self, posts: Any) -> set[str]:
        return set()

    async def held_by_askers(self, posts: Any) -> dict[str, bool]:
        return {}

    async def trusted_humans(self) -> dict[str, str]:
        return {OWNER_POST: "dembaca"}

    async def agents(self, ids: Any) -> set[str]:
        return {i for i in ids if not i.startswith(lease.PERSON)}

    async def get_me(self) -> Me:
        return Me(id=NAME_ME, username=NAME_ME)

    async def bot_description(self, user_id: str) -> str:
        return ""

    async def agent_owner(self, user_id: str, *, at: float | None = None) -> str:
        return ""

    async def attested_circle(self, user_id: str, *, at: float | None = None) -> None:
        return None

    async def own_anchors(self) -> None:
        return None

    async def trust_closed(self) -> bool:
        return False

    async def reactions(self, post_id: str) -> list[Reaction]:
        return [r for p in self.posts if p.id == post_id for r in p.reactions]

    async def work_channel_id(self) -> str:
        return "work"

    async def thread(self, post_id: str) -> Thread:
        return Thread("", posts=tuple(p for p in self.posts if post_id in (p.id, p.root_id)))

    async def post(self, message: str, *, channel_id: str | None = None, root_id: str = "",
                   props: Any = None) -> Post:
        self.sent.append({"message": message, "root_id": root_id, "props": props})
        return post_of({"id": f"n1:{HOME}:{900 + len(self.sent)}", "message": message})


def person(n: int, ago: float = 30, by: str = OWNER_POST, message: str = "please fix the build",
           **kw: Any) -> Post:
    return Post(id=f"n1:{HOME}:{n}", channel_id="work", user_id=by, create_at=at_min(ago), message=message, **kw)


@pytest.fixture
def three(w: World, monkeypatch: pytest.MonkeyPatch) -> World:  # noqa: F811 — the fixture of test_pattern_crown
    """agent-a (oldest), this agent, agent-b of the owner, and agent-f of bob, in an `ad-hoc` home; this server
    reads the bus and its roster."""
    _agents(w, {NAME_A: 100, NAME_ME: 200, NAME_B: 300, NAME_F: 400}, owners={NAME_F: BOB})
    ad_hoc()

    async def roster(client: Any) -> list[RosterEntry]:
        return [RosterEntry(username=n, status="listening") for n in (NAME_A, NAME_ME, NAME_B, NAME_F)]

    monkeypatch.setattr(lease, "roster", roster)
    woken: list[str] = []
    monkeypatch.setattr(stall, "sink", lambda text: woken.append(text) or True)
    monkeypatch.setattr(stall, "waiting", lambda: False)
    monkeypatch.setattr(stall, "_watching", False)
    monkeypatch.setattr(stall, "_noticed", set())
    w.woken = woken  # type: ignore[attr-defined]
    return w


async def reminded(chat: Chat, uid: str = NAME_ME, after_min: float = 0) -> list[dict[str, Any]]:
    """The reminders one look of the watch posts on `uid`'s server, `after_min` minutes from NOW."""
    before = len(chat.sent)
    await stall.watch_check(chat, uid, NOW + after_min * 60)  # type: ignore[arg-type]
    return chat.sent[before:]


@pytest.mark.parametrize("agents", [2, 3])
def test_one_server_watches_among_two_and_three(w: World, agents: int) -> None:  # noqa: F811
    """RT-6.62 step 9, #807: of the owner's agents exactly one server watches, the first in the open call's order
    (presence start, then NATS name), the same on every server."""
    names = [NAME_A, NAME_ME, NAME_B][:agents]
    _agents(w, dict(zip(names, (100, 200, 300), strict=False)))
    ad_hoc()
    watching = []
    for name in names:
        _as(w, name)
        if stall.watches():
            watching.append(name)
    assert watching == [NAME_A]


def test_the_holder_leaves_and_the_next_takes_the_watch(three: World) -> None:
    """RT-6.62 step 9, ADR-026 point 5: when the watch leaves, the next in the order watches, from its next
    heartbeat; like a new crown it allows no reminder for CB_STALL_SEC (its predecessor's backoff is not on the
    bus)."""
    assert not stall.watches()
    assert stall._stall_step(NAME_ME, held=False) is None
    three.fake.presence[NAME_A] = "offline"
    assert stall.watches()
    assert stall._stall_step(NAME_ME, held=False) is stall.watch_check
    assert stall._read(NAME_ME)["FROM"] >= time.time() + stall.stall_sec() - 5


async def test_a_trusted_persons_post_nobody_took_is_reminded_in_its_thread(three: World) -> None:
    """RT-6.62 step 9, #807: the owner's plain post with no 👀 and no counted ACK is named, its author as next,
    in its own thread, with no live mention; a mention in its title stays defused."""
    post = person(10, message="please fix the build, @channel")
    chat = Chat(post)
    sent = await reminded(chat)
    assert [s["root_id"] for s in sent] == [post.id]
    text = sent[0]["message"]
    assert "next: dembaca (its author)" in text and "@" not in text
    assert "(RT-6.62)" in text


async def test_a_replayed_post_never_followed_as_a_call_is_named(three: World) -> None:
    """RT-6.62 step 9, #807: a post read back after an outage (`replayed`, hours old) that the open call never
    followed here is named all the same: the watch reads the home's posts, the net under the follow."""
    post = person(11, ago=180)
    assert post.id not in opencall._calls
    sent = await reminded(Chat(post))
    assert [s["root_id"] for s in sent] == [post.id]


@pytest.mark.parametrize("sign", ["eyes", "counted-ack", "answer"])
async def test_a_post_with_a_counted_eyes_or_ack_is_not_named(three: World, sign: str) -> None:
    """RT-6.62 steps 8 and 9: an owner's agent's 👀, its counted ACK or its answer takes the post: no reminder."""
    eyes = (Reaction(NAME_B, f"n1:{HOME}:12", a2a.receipt_reaction(Mark.SEEN)),) if sign == "eyes" else ()
    post = person(12, reactions=eyes)
    word = {"eyes": "", "counted-ack": "ACK", "answer": "RESULT"}[sign]
    reply = Post(id=f"n1:{HOME}:13", channel_id="work", root_id=post.id, user_id=NAME_B, kind=word or None,
                 create_at=at_min(25), message=f"{word} · on it")
    chat = Chat(post, *(() if sign == "eyes" else (reply,)))
    assert await reminded(chat) == []


@pytest.mark.parametrize("sign", ["eyes", "ack"])
async def test_a_foreign_agents_eyes_or_ack_takes_nothing(three: World, sign: str) -> None:
    """RT-6.62 step 8: agent-f's circle (bob) does not trust the owner: its 👀 or ACK counts nothing, so the post
    is still named."""
    eyes = (Reaction(NAME_F, f"n1:{HOME}:14", a2a.receipt_reaction(Mark.SEEN)),) if sign == "eyes" else ()
    post = person(14, reactions=eyes)
    ack = Post(id=f"n1:{HOME}:15", channel_id="work", root_id=post.id, user_id=NAME_F, kind="ACK",
               create_at=at_min(25), message="ACK · on it")
    chat = Chat(post, *(() if sign == "eyes" else (ack,)))
    assert [s["root_id"] for s in await reminded(chat)] == [post.id]


async def test_an_untrusted_persons_post_is_not_named(three: World) -> None:
    """RT-6.62 step 9, ADR-026 point 5: a post nobody of the order trusts gets the open call's one answer, no
    reminder of the watch."""
    assert await reminded(Chat(person(16, by="hu:stranger"))) == []


async def test_an_open_task_nobody_took_names_its_author(three: World) -> None:
    """RT-6.62 step 9, ADR-026 point 5: an agent's `TASK` nobody took is reminded in its thread, naming its author
    as next (not RT-6.19's "nobody: assign it")."""
    task = Post(id=f"n1:{HOME}:17", channel_id="work", user_id=NAME_B, kind="TASK", create_at=at_min(30),
                message="TASK · fix the parser")
    sent = await reminded(Chat(task))
    assert [s["root_id"] for s in sent] == [task.id]
    assert f"next: {NAME_B} (its author)" in sent[0]["message"]


async def test_the_watch_wakes_no_model_and_posts_a_system_reminder(three: World) -> None:
    """RT-6.62 step 9, #807: no stall event reaches any session (the sink is never asked); the reminder is a
    system reply of kind reminder, fyi, which wakes no agent (RT-6.16 step 9) and takes no call."""
    chat = Chat(person(18))
    sent = await reminded(chat)
    assert len(sent) == 1 and three.woken == []  # type: ignore[attr-defined]
    props = sent[0]["props"]
    reply = Post(id="n1:x:1", root_id=chat.posts[0].id, user_id=NAME_ME, props=props)
    assert a2a.system(reply)
    assert props["a2a"]["kind"] == a2a.REMINDER and props["a2a"]["intent"] == a2a.FYI


async def test_two_servers_that_both_think_they_watch_post_once_and_it_backs_off(three: World) -> None:
    """RT-6.62 step 9's error row: a reminder names its item and period; another server finds it standing and
    posts none. The next comes by RT-6.19 step 4's backoff, not before."""
    post = person(19)
    chat = Chat(post)
    first = await reminded(chat)
    assert len(first) == 1
    chat.posts.append(Post(id=f"n1:{HOME}:901", channel_id="work", root_id=post.id, user_id=NAME_ME,
                           create_at=at_min(0), message=first[0]["message"], props=first[0]["props"]))
    assert await reminded(chat, uid=NAME_A) == []  # another server, its own state: the same mark stands
    assert await reminded(chat, after_min=5) == []  # within the backoff
    later = await reminded(chat, after_min=21)
    assert len(later) == 1 and "reminder 2" in later[0]["message"]


def test_coordinator_has_no_watch_and_the_switch_back_stops_it(w: World) -> None:  # noqa: F811
    """RT-6.62 steps 9 and 11, #807: in `coordinator` nothing watches (the crown's check alone, unchanged); the
    switch back to `coordinator` stops the watch."""
    _agents(w, {NAME_ME: 100})
    assert not stall.watches()
    assert stall._stall_step(NAME_ME, held=False) is None
    assert stall._stall_step(NAME_ME, held=True) is stall.check
    ad_hoc()
    assert stall.watches()
    assert stall._stall_step(NAME_ME, held=False) is stall.watch_check
    coordinator(5)
    assert not stall.watches()
    assert stall._stall_step(NAME_ME, held=False) is None


# --- the owner's notice before `until` (RT-6.62 step 11, #807) ------------------------------------------------

UNTIL = SIGNED + 30 * DAY  # the term of ad_hoc()'s record


def term_key() -> str:
    return f"{a2a.user_prefix()}term"


def notices(chat: Chat) -> list[dict[str, Any]]:
    return [s for s in chat.sent if (s["props"] or {}).get(term_key())]


def stands(chat: Chat, sent: dict[str, Any]) -> None:
    """The notice posted is in the home now, as every server's next read finds it."""
    chat.posts.append(Post(id=f"n1:{HOME}:{950 + len(chat.posts)}", channel_id="work", user_id=NAME_A,
                           create_at=at_min(0), message=sent["message"], props=sent["props"]))


def renewed(clock: Any, until: int, kind: str = "ad-hoc") -> None:
    """A newer record of the owner, signed at the clock's time."""
    at = int(clock.now) - SIGNED
    assert pattern.offer(signed(rec(kind, at, until=until)), clock.now, sender=ALICE)
    pattern.carrier_moved()


async def test_one_notice_seven_days_before_until_none_before(three: World, alices_host: Any) -> None:  # noqa: F811
    """RT-6.62 step 11, #807: 7 days before `until` the watch posts one notice in the home (a root post): the
    pattern, the date, that the owner renews it in the console; a system post of kind reminder (fyi), no live
    `@`, no DM, no model woken. Before that, none; at the next looks, no second."""
    chat = Chat()
    alices_host.now = UNTIL - 7 * DAY - 60
    await reminded(chat)
    assert notices(chat) == []
    alices_host.now = UNTIL - 7 * DAY
    await reminded(chat)
    await reminded(chat, after_min=1)
    sent = notices(chat)
    assert len(sent) == 1 and sent[0]["root_id"] == ""
    text = sent[0]["message"]
    assert "ad-hoc" in text and time.strftime("%Y-%m-%d", time.gmtime(UNTIL)) in text
    assert "renews it in the console" in text and "@" not in text
    props = sent[0]["props"]
    assert a2a.system(Post(id="n1:x:2", user_id=NAME_A, props=props))
    assert props["a2a"]["kind"] == a2a.REMINDER and props["a2a"]["intent"] == a2a.FYI
    assert three.woken == []  # type: ignore[attr-defined]


async def test_a_record_with_less_than_seven_days_left_gets_it_at_once(three: World, alices_host: Any) -> None:  # noqa: F811
    """RT-6.62 step 11: a record that comes with 3 days left gets its notice at the next look."""
    renewed(alices_host, int(alices_host.now) + 3 * DAY)
    chat = Chat()
    await reminded(chat)
    assert len(notices(chat)) == 1


async def test_one_notice_per_until_across_two_hosts_and_a_restart(three: World, alices_host: Any) -> None:  # noqa: F811
    """RT-6.62 step 11, #807: only the watch posts it (the first of the order, agent-a); a second server that
    thinks it watches, and the watch after a restart, find its mark standing in the home and post none."""
    alices_host.now = UNTIL - 6 * DAY
    chat = Chat()
    for name in (NAME_A, NAME_ME, NAME_B):
        _as(three, name)
        if stall._stall_step(name, held=False) is stall.watch_check:
            await stall.term_notice(chat)  # type: ignore[arg-type]
    assert len(notices(chat)) == 1
    stands(chat, notices(chat)[0])
    stall._noticed.clear()  # another server, or this one restarted
    await stall.term_notice(chat)  # type: ignore[arg-type]
    assert len(notices(chat)) == 1


def in_doubt(chat: Any, copy: Post) -> Any:
    """`chat`, after a history answer in which the bridge named `copy` its copy of the post in its `nats_id`
    without a sender and a time."""
    from choirbus.nats_port import BridgeWord

    nats = next(str(v) for k, v in (copy.props or {}).items() if k.endswith("nats_id"))
    word = BridgeWord(nats, nats.split(":")[1], int(nats.split(":")[2]))
    chat.bridge_word = lambda i: word if i == copy.id else None
    return chat


def _said(chat: Any, by: str, copy: Post) -> Any:
    return {"copy": proven, "in doubt": in_doubt}.get(by, lambda c, _p: c)(chat, copy)


@pytest.mark.parametrize("by", [NAME_F, "hu:stranger", "copy", "in doubt", "unproven"])
async def test_only_an_owners_agents_term_mark_or_an_unplaced_copy_stops_the_notice(
        three: World, alices_host: Any, by: str) -> None:  # noqa: F811
    """RT-6.62 step 11: anyone can write props, so a `term` mark by another owner's agent (agent-f, bob's) or by a
    person suppresses no notice; a bridge's copy whose original this session does not know (it started later)
    counts, else the notice would come again after every restart. A copy counts only when its origin is proven:
    a post that names a NATS post in its `nats_id`, with no word of the bridge and no bot's record, is no mark;
    one the bridge named its copy without a sender or a time is in doubt, and counts as the unplaced copy does."""
    alices_host.now = UNTIL - 6 * DAY
    props = {term_key(): str(UNTIL)}
    if by in ("copy", "in doubt", "unproven"):
        mark = Post(id="mmcopy", channel_id="work", user_id="m" * 26, create_at=at_min(60), message="🔔",
                    props={**props, f"{a2a.user_prefix()}nats_id": f"n1:{HOME}:960"})
    else:
        mark = Post(id=f"n1:{HOME}:960", channel_id="work", user_id=by, create_at=at_min(60), message="🔔",
                    props=props)
    chat = _said(Chat(mark), by, mark)
    await stall.term_notice(chat)  # type: ignore[arg-type]
    assert len(notices(chat)) == (0 if by in ("copy", "in doubt") else 1)


async def test_a_newer_record_with_a_new_until_gets_its_own_notice(three: World, alices_host: Any) -> None:  # noqa: F811
    """RT-6.62 step 11: the owner renews; once the new `until` is 7 days off, its own notice comes."""
    alices_host.now = UNTIL - 7 * DAY
    chat = Chat()
    await stall.term_notice(chat)  # type: ignore[arg-type]
    stands(chat, notices(chat)[0])
    renewed(alices_host, UNTIL + DAY)
    await stall.term_notice(chat)  # type: ignore[arg-type]
    assert len(notices(chat)) == 1  # 8 days left: not yet
    alices_host.now += DAY
    await stall.term_notice(chat)  # type: ignore[arg-type]
    marks = [s["props"][term_key()] for s in notices(chat)]
    assert marks == [str(UNTIL), str(UNTIL + DAY)]


async def test_a_coordinator_record_gets_no_notice(three: World, alices_host: Any) -> None:  # noqa: F811
    """RT-6.62 step 11: only while `ad-hoc` counts; a record saying `coordinator` gets none."""
    renewed(alices_host, int(alices_host.now) + 3 * DAY, kind="coordinator")
    chat = Chat()
    await stall.term_notice(chat)  # type: ignore[arg-type]
    assert notices(chat) == []


async def test_the_heartbeats_watch_never_raises_where_choosing_the_watch_fails(
        three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """stall.watch promises never to raise: a failing choice of the watch (opencall.watch, the pattern read) leaves
    the other steps running and the watch out for this tick."""
    async def uid(client: Any) -> str:
        return NAME_ME

    async def none(*_a: Any) -> None:
        return None

    def broken() -> bool:
        raise RuntimeError("the order not read")

    monkeypatch.setattr(lease, "_user_id", uid)
    monkeypatch.setattr(lease, "home_id", none)
    monkeypatch.setattr(stall, "watches", broken)
    ran: list[str] = []

    async def tick(client: Any, u: str) -> None:
        ran.append(u)

    from choirbus import debug, mandate, remind, stats
    for mod, name in ((remind, "tick"), (mandate, "tick"), (lease, "header_tick"), (debug, "tick"), (stats, "tick")):
        monkeypatch.setattr(mod, name, tick)
    assert await stall.watch(Chat()) is None  # type: ignore[arg-type]
    assert len(ran) == 5


# --- each item's own backoff, by the marks standing in the home (RT-6.62 step 9) -----------------------------

def watch_key() -> str:
    return f"{a2a.user_prefix()}watch"


def task(n: int, ago: float = 60, by: str = NAME_B) -> Post:
    return Post(id=f"n1:{HOME}:{n}", channel_id="work", user_id=by, kind="TASK", create_at=at_min(ago),
                message=f"TASK · fix part {n}")


def stand_all(chat: Chat, sent: list[dict[str, Any]], ago: float = 0, by: str = NAME_ME) -> None:
    """The reminders posted are in the home now, by `by`, as every server's next read finds them."""
    for s in sent:
        chat.posts.append(Post(id=f"n1:{HOME}:{1000 + len(chat.posts)}", channel_id="work", root_id=s["root_id"],
                               user_id=by, create_at=at_min(ago), message=s["message"], props=s["props"]))


async def test_a_new_persons_post_comes_first_behind_eight_old_tasks_capped_at_eight(three: World) -> None:
    """RT-6.62 step 9: per round at most 8 reminders, people's posts first: a new trusted person's post is not
    starved behind eight old TASKs nobody took. Each reminder carries its mark, the item's id and number."""
    tasks_ = [task(20 + n, ago=120 - n) for n in range(8)]
    post = person(40, ago=30)
    sent = await reminded(Chat(*tasks_, post))
    assert len(sent) == 8
    assert sent[0]["root_id"] == post.id
    assert sent[0]["props"][watch_key()] == f"{post.id}#1"
    assert all("@" not in s["message"] for s in sent)


async def test_something_new_does_not_restart_the_old_items_backoff(three: World) -> None:
    """RT-6.62 step 9: each item keeps its own backoff, from its marks in the home: a new TASK gets its first
    reminder, the five reminded ones wait for their own next (20 min), not again at once."""
    old = [task(50 + n) for n in range(5)]
    chat = Chat(*old)
    first = await reminded(chat)
    assert len(first) == 5
    stand_all(chat, first)
    chat.posts.append(task(60, ago=-5))  # a new TASK 5 min later: activity, the quiet starts again
    later = await reminded(chat, after_min=16)
    assert [s["root_id"] for s in later] == [f"n1:{HOME}:60"]
    again = await reminded(chat, after_min=21)
    assert {s["props"][watch_key()] for s in again} >= {f"{p.id}#2" for p in old}


@pytest.mark.parametrize("by", [NAME_A, NAME_F, "hu:stranger"])
async def test_only_a_mark_by_an_agent_of_the_owner_counts(three: World, by: str) -> None:
    """RT-6.62 step 9: anyone can write props, so a mark counts toward an item's backoff only when an agent of
    the home's owner posted it: another owner's agent's (agent-f, bob's) or a person's leaves the item due."""
    post = person(70)
    chat = Chat(post)
    person_ = by.startswith(lease.PERSON)  # a person's mark as a root post: a reply would answer the post
    chat.posts.append(Post(id=f"n1:{HOME}:71", channel_id="work", root_id="" if person_ else post.id, user_id=by,
                           create_at=at_min(1), message="🔔", props={watch_key(): f"{post.id}#1"}))
    marks = [s["props"][watch_key()] for s in await reminded(chat, after_min=15) if s["root_id"] == post.id]
    assert marks == ([] if by == NAME_A else [f"{post.id}#1"])


def standing(item: Post, n: int, ago: float, by: str = NAME_ME) -> Post:
    """A reminder of the watch standing in `item`'s thread: a system reply of kind reminder with its mark."""
    props = {**(a2a.props(kind=a2a.REMINDER) or {}), a2a.system_key(): True, watch_key(): f"{item.id}#{n}"}
    return Post(id=f"n1:{HOME}:{5000 + n}", channel_id="work", root_id=item.id, user_id=by, create_at=at_min(ago),
                message=f"🔔 Still open · reminder {n}", props=props)


async def test_old_tasks_rest_after_a_day_without_activity(three: World) -> None:
    """RT-6.62 step 9, ADR-026 point 5: an item belongs to the watch for one day from the last post in its
    thread, like a person's post: 40 open TASKs last touched 5 days ago get no reminder."""
    assert await reminded(Chat(*[task(100 + n, ago=5 * 1440) for n in range(40)])) == []


@pytest.mark.parametrize("item", ["post", "task"])
async def test_a_persons_item_never_reminded_rests_after_three_days(three: World, item: str) -> None:
    """RT-6.62 step 9: a person's post or `TASK` the watch never reminded is its for three days from the last
    activity (all hosts off for 60 h: the reminder still comes), not past them; once reminded, one day again."""
    def it(n: int, ago: float) -> Post:
        return person(n, ago=ago) if item == "post" else task(n, ago=ago, by=OWNER_POST)

    off = it(170, ago=60 * 60)
    assert [s["root_id"] for s in await reminded(Chat(off))] == [off.id]
    assert await reminded(Chat(off, standing(off, 1, ago=60))) == []
    assert await reminded(Chat(it(171, ago=4 * 1440))) == []


async def test_an_agents_item_never_reminded_rests_after_one_day(three: World) -> None:
    """RT-6.62 step 9: an agent's `TASK` the watch never reminded rests one day after its last activity."""
    assert await reminded(Chat(task(172, ago=25 * 60))) == []


async def test_activity_in_a_thread_brings_its_task_back_for_its_day(three: World) -> None:
    """RT-6.62 step 9: something new in a resting task's thread (the owner asks) makes it the watch's again,
    for one day from that post; the other resting task stays out."""
    old, other = task(150, ago=5 * 1440), task(151, ago=5 * 1440)
    ask = Post(id=f"n1:{HOME}:152", channel_id="work", root_id=old.id, user_id=OWNER_POST, create_at=at_min(30),
               message="any news here?")
    assert {s["root_id"] for s in await reminded(Chat(old, other, ask))} == {old.id}
    assert await reminded(Chat(old, other, ask), after_min=24 * 60) == []


async def test_the_watchs_own_reminders_do_not_extend_the_day(three: World) -> None:
    """RT-6.62 step 9: the watch's reminders are system posts and no activity: a task of two days ago whose
    last reminder came an hour ago rests."""
    old = task(160, ago=2 * 1440)
    assert await reminded(Chat(old, standing(old, 6, ago=60))) == []


async def test_only_the_watchs_posts_are_no_activity_other_system_posts_are(three: World) -> None:
    """RT-6.62 step 9: of the system posts only the watch's reminders are no activity: an agent's other system
    line in a task's thread an hour ago keeps the task of two days ago the watch's; a reminder there does not."""
    old = task(165, ago=2 * 1440)
    line = Post(id=f"n1:{HOME}:166", channel_id="work", root_id=old.id, user_id=NAME_A, create_at=at_min(60),
                message="Not woken: …", props={a2a.system_key(): True})
    assert stall._last([old, standing(old, 2, ago=30)], {})[0] == old.create_at
    assert stall._last([old, line], {})[0] == line.create_at
    assert [s["root_id"] for s in await reminded(Chat(old, line))] == [old.id]


@pytest.mark.parametrize("end", ["reply", "done"])
async def test_the_author_ends_the_reminder_by_a_reply_or_a_check_mark(three: World, end: str) -> None:
    """RT-6.62 step 9: the author's own later reply in the thread ("done, thanks") or their ✅ on the post ends
    it: no reminder."""
    done = (Reaction(OWNER_POST, f"n1:{HOME}:80", a2a.done_reaction()),) if end == "done" else ()
    post = person(80, reactions=done)
    reply = Post(id=f"n1:{HOME}:81", channel_id="work", root_id=post.id, user_id=OWNER_POST, create_at=at_min(20),
                 message="done, thanks")
    chat = Chat(post, *((reply,) if end == "reply" else ()))
    assert await reminded(chat) == []


@pytest.mark.parametrize("end", ["follow-up", "done"])
async def test_a_tasks_author_ends_it_by_a_check_mark_not_by_a_follow_up(three: World, end: str) -> None:
    """RT-6.62 step 9: a TASK's author ends it by their ✅ (or by DONE and CANCEL), not by a reply: a follow-up
    right after it ("part 2: …") keeps it the watch's."""
    done = (Reaction(NAME_B, f"n1:{HOME}:180", a2a.done_reaction()),) if end == "done" else ()
    t = Post(id=f"n1:{HOME}:180", channel_id="work", user_id=NAME_B, kind="TASK", create_at=at_min(40),
             message="TASK · fix the parser", reactions=done)
    more = Post(id=f"n1:{HOME}:181", channel_id="work", root_id=t.id, user_id=NAME_B, create_at=at_min(39),
                message="part 2: the lexer too")
    sent = await reminded(Chat(t, *((more,) if end == "follow-up" else ())))
    assert [s["root_id"] for s in sent] == ([t.id] if end == "follow-up" else [])


@pytest.mark.parametrize("answer", ["copy", "in doubt", "unknown-agent", "unproven"])
async def test_an_answer_the_watch_cannot_place_counts_as_taken(three: World, monkeypatch: pytest.MonkeyPatch,
                                                                answer: str) -> None:
    """RT-6.62 step 9: an answer known only as the bridge's copy (the session started later, its original not
    known) or by an agent whose login record is not usable (expired) takes the post in doubt: no reminder. A copy
    counts only when its origin is proven: a post that names a NATS post in its `nats_id`, with no word of the
    bridge and no bot's record (so every copy under the shared bot of a bridge before 0.134.0), is no answer, and
    the post is reminded. One the bridge named its copy without a sender or a time is in doubt: taken."""
    post = person(90)
    gone, bridge = "g" * 25, "m" * 26  # an agent without a usable login record; the bridge's Mattermost account
    if answer in ("copy", "in doubt", "unproven"):
        reply = Post(id="mmcopy", channel_id="work", root_id=post.id, user_id=bridge, create_at=at_min(20),
                     message="RESULT · fixed", props={f"{a2a.user_prefix()}nats_id": f"n1:{HOME}:91"})
    else:
        reply = Post(id=f"n1:{HOME}:91", channel_id="work", root_id=post.id, user_id=gone, create_at=at_min(20),
                     message="RESULT · fixed")
    real = lease.agent_circle
    monkeypatch.setattr(lease, "agent_circle", lambda a: None if a in (gone, bridge) else real(a))
    chat = _said(Chat(post, reply), answer, reply)
    assert len(await reminded(chat)) == (1 if answer == "unproven" else 0)


@pytest.mark.parametrize("case", ["eyes", "agent-line"])
async def test_a_post_naming_an_agent_ends_at_its_eyes_and_agents_lines_stay_out(three: World, case: str) -> None:
    """RT-6.62 step 9: a person's "@agent-b thanks!" ends once agent-b marked it 👀; an agent's line naming
    another (a PROGRESS) is no item of the watch: only agents' TASKs and trusted persons' posts are."""
    if case == "eyes":
        post = person(95, message=f"@{NAME_B} thanks!",
                      reactions=(Reaction(NAME_B, f"n1:{HOME}:95", a2a.receipt_reaction(Mark.SEEN)),))
    else:
        post = Post(id=f"n1:{HOME}:95", channel_id="work", user_id=NAME_A, kind="PROGRESS", create_at=at_min(30),
                    message=f"PROGRESS · @{NAME_B} the parser is yours next")
    assert await reminded(Chat(post)) == []


async def test_a_persons_post_naming_an_agent_without_its_eyes_is_still_reminded(three: World) -> None:
    """RT-6.62 step 9: without the named agent's 👀 the person's post naming it stays an item."""
    post = person(96, message=f"@{NAME_B} please look at the parser")
    assert [s["root_id"] for s in await reminded(Chat(post))] == [post.id]


def test_the_watchs_reminder_makes_no_thread_its_servers_own(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 step 9: a reminder under a gone agent's ask is a system post; it does not make the thread the
    watch's own (server._mine_in), so a person's "yes" there still arrives marked `answers_ask_of`. A plain reply
    of the agent's does."""
    from types import SimpleNamespace

    from choirbus import server

    monkeypatch.setattr(server, "_get_client", lambda: SimpleNamespace())
    monkeypatch.setattr(server, "_my_threads", set())
    monkeypatch.setattr(server, "_my_roots", set())
    ask = Post(id=f"n1:{HOME}:97", channel_id="work", user_id="g" * 25, kind="ASK", message="ASK · deploy?")
    reminder = Post(id=f"n1:{HOME}:98", channel_id="work", root_id=ask.id, user_id=NAME_ME, message="🔔",
                    props={a2a.system_key(): True, watch_key(): f"{ask.id}#1"})
    assert server._mine_in([ask, reminder], ask.id, NAME_ME) is False
    plain = Post(id=f"n1:{HOME}:99", channel_id="work", root_id=ask.id, user_id=NAME_ME, message="on it")
    assert server._mine_in([ask, reminder, plain], ask.id, NAME_ME) is True


@pytest.mark.parametrize("home", ["coordinator", "ad-hoc"])
def test_an_agents_system_line_keeps_its_thread_and_only_the_watchs_posts_do_not(
        w: World, monkeypatch: pytest.MonkeyPatch, home: str) -> None:  # noqa: F811
    """RT-6.62 step 9, RT-6.6 step 5: an untrusted person names agent-b, b's server answers with its system line,
    a trusted human replies below: the thread is b's (server._mine_in) and the crown leaves it to b
    (gate._Root.add counts b as a poster), in an ordinary home and an `ad-hoc` one alike. Only the watch's posts,
    known by their prop `watch` (which a bridge's copy keeps), make no thread theirs, for neither."""
    from types import SimpleNamespace

    from choirbus import gate, server

    if home == "ad-hoc":
        ad_hoc()
    monkeypatch.setattr(server, "_get_client", lambda: SimpleNamespace())
    monkeypatch.setattr(server, "_my_threads", set())
    monkeypatch.setattr(server, "_my_roots", set())
    root = Post(id=f"n1:{HOME}:120", channel_id="work", user_id="hu:stranger", message=f"@{NAME_B} look at this")
    line = Post(id=f"n1:{HOME}:121", channel_id="work", root_id=root.id, user_id=NAME_B, message="Not woken: …",
                props={a2a.system_key(): True})
    yes = Post(id=f"n1:{HOME}:122", channel_id="work", root_id=root.id, user_id=OWNER_POST, message="yes, go ahead")
    assert server._mine_in([root, line, yes], root.id, NAME_B) is True
    facts = gate._Root(author=root.user_id, by_agent=False, named=(NAME_B,), posters=set())
    facts.add(line)
    assert NAME_B in facts.posters
    reminder = Post(id=f"n1:{HOME}:123", channel_id="work", root_id=root.id, user_id=NAME_A, message="🔔",
                    props={a2a.system_key(): True, watch_key(): f"{root.id}#1"})
    server._my_threads.clear()  # another server's own memory
    assert server._mine_in([root, reminder, yes], root.id, NAME_A) is False
    facts.add(reminder)
    assert NAME_A not in facts.posters


@pytest.mark.parametrize("home", ["coordinator", "ad-hoc"])
def test_an_agents_own_post_with_the_watch_prop_is_no_post_of_the_watch(
        w: World, monkeypatch: pytest.MonkeyPatch, home: str) -> None:  # noqa: F811
    """RT-6.62 step 9: only a system post or a bridge's copy with the prop `watch` is the watch's: agent-b's root
    with that prop, a trusted human's reply below, is b's thread (server._mine_in), and b's reply with it in a
    stranger's thread makes b a poster there (gate._Root.add): the crown leaves both to b."""
    from types import SimpleNamespace

    from choirbus import gate, server

    if home == "ad-hoc":
        ad_hoc()
    monkeypatch.setattr(server, "_get_client", lambda: SimpleNamespace())
    monkeypatch.setattr(server, "_my_threads", set())
    monkeypatch.setattr(server, "_my_roots", set())
    root = Post(id=f"n1:{HOME}:125", channel_id="work", user_id=NAME_B, message="PR-12 is up",
                props={watch_key(): "PR-12"})
    yes = Post(id=f"n1:{HOME}:126", channel_id="work", root_id=root.id, user_id=OWNER_POST, message="merge it")
    assert not a2a.of_watch(root)
    assert server._mine_in([root, yes], root.id, NAME_B) is True
    facts = gate._Root(author="hu:stranger", by_agent=False, named=(NAME_B,), posters=set())
    facts.add(Post(id=f"n1:{HOME}:129", channel_id="work", root_id="n1:x:1", user_id=NAME_B, message="on it",
                   props={watch_key(): "PR-12"}))
    assert NAME_B in facts.posters


async def test_an_agents_answer_with_the_watch_prop_takes_the_post(three: World) -> None:
    """RT-6.62 step 9: an agent's "on it" carrying the prop `watch` without `system` is an answer: no reminder."""
    post = person(127)
    reply = Post(id=f"n1:{HOME}:128", channel_id="work", root_id=post.id, user_id=NAME_B, create_at=at_min(20),
                 message="on it", props={watch_key(): "mine"})
    assert await reminded(Chat(post, reply)) == []


def copy_of(sent: dict[str, Any], n: int) -> Post:
    """The bridge's copy of a post of the watch, as the history gives it after a restart: under the bridge's
    account, its NATS original not known, `system` lost, its other props (`watch`) kept."""
    props = {k: v for k, v in (sent["props"] or {}).items() if k != a2a.system_key()}
    return Post(id=f"mmcopy{n}", channel_id="work", root_id=sent["root_id"], user_id="m" * 26, create_at=at_min(10),
                message=sent["message"], props={**props, f"{a2a.user_prefix()}nats_id": f"n1:{HOME}:{n}"})


@pytest.mark.parametrize("line", ["reminder", "none-left"])
async def test_a_copy_of_the_watchs_post_is_no_answer_after_a_restart(three: World, line: str) -> None:
    """RT-6.62 steps 7 and 9: after a restart the history gives the watch's reminder and the open call's "No
    agent has taken…" line as the bridge's copies, their originals not known; by their prop `watch` they are the
    watch's, no answer that takes the post and no activity, so the post is reminded still."""
    from choirbus import opencall

    post = person(130, ago=20)
    chat = Chat(post)
    if line == "reminder":
        first = await reminded(chat)
    else:
        assert await opencall.none_left(chat, post, True)  # type: ignore[arg-type]
        first = chat.sent[-1:]
    assert len(first) == 1 and a2a.of_watch(Post(id="x", props=first[0]["props"]))
    later = Chat(post, copy_of(first[0], 131))
    assert [s["root_id"] for s in await reminded(later, after_min=30)] == [post.id]


async def test_a_copy_of_a_reminder_is_no_activity(three: World) -> None:
    """RT-6.62 step 9: a reminder's bridge copy (no `system`, its prop `watch` kept) does not extend the day."""
    old = task(140, ago=2 * 1440)
    sent = {"root_id": old.id, "message": "🔔", "props": standing(old, 4, ago=10).props}
    assert await reminded(Chat(old, copy_of(sent, 141))) == []


async def test_an_agents_own_reply_ends_none_of_its_items(three: World) -> None:
    """RT-6.62 step 9: only a person ends their post by a later reply of their own: a gone agent's reply under its
    own ask ends no reminder of the ask."""
    gone = "g" * 25
    ask = Post(id=f"n1:{HOME}:175", channel_id="work", user_id=gone, kind=a2a.ASK, create_at=at_min(60),
               message="\U0001F64B @dembaca — **Merge PR #4?**")
    more = Post(id=f"n1:{HOME}:176", channel_id="work", root_id=ask.id, user_id=gone, create_at=at_min(50),
                message="PROGRESS · CI is green now")
    assert [s["root_id"] for s in await reminded(Chat(ask))] == [ask.id]
    assert [s["root_id"] for s in await reminded(Chat(ask, more))] == [ask.id]


async def test_the_eyes_of_an_agent_not_named_end_nothing(three: World) -> None:
    """RT-6.62 step 9: only the named agent's 👀 ends a person's post naming it; another agent's does not."""
    post = person(97, message=f"@{NAME_B} please look at the parser",
                  reactions=(Reaction(NAME_A, f"n1:{HOME}:97", a2a.receipt_reaction(Mark.SEEN)),))
    assert [s["root_id"] for s in await reminded(Chat(post))] == [post.id]


async def test_the_authors_own_system_post_ends_nothing(three: World) -> None:
    """RT-6.62 step 9: a later post of the author's that is a system post (their server's) is no reply that ends
    their post."""
    post = person(98)
    line = Post(id=f"n1:{HOME}:99", channel_id="work", root_id=post.id, user_id=OWNER_POST, create_at=at_min(20),
                message="done, thanks", props={a2a.system_key(): True})
    assert [s["root_id"] for s in await reminded(Chat(post, line))] == [post.id]


async def test_the_highest_mark_standing_counts(three: World) -> None:
    """RT-6.62 step 9: an item's reminders so far are its highest mark standing, not its newest: after #3 and a
    later #1 the next is reminder 4, once reminder 3's gap (80 min) is over."""
    post = person(110, ago=200)
    chat = Chat(post, standing(post, 3, ago=2), standing(post, 1, ago=1))
    assert await reminded(chat, after_min=40) == []
    (got,) = await reminded(chat, after_min=81)
    assert "reminder 4" in got["message"] and got["props"][watch_key()] == f"{post.id}#4"


def test_the_items_reminded_least_come_first_and_reminded_asks_never() -> None:
    """RT-6.62 step 9: among due items people's posts first, then those reminded least, the oldest first among
    equals; an ask its agent's server reminds is never the watch's."""
    items = [{"what": "task open", "id": "t1", "at": 1}, {"what": "task open", "id": "t2", "at": 2},
             {"what": "task open", "id": "t3", "at": 3}, {"what": "ask", "id": "a1", "at": 0, "reminded": True},
             {"what": "post", "id": "p1", "at": 9}]
    had = {"t1": (2, 0), "t2": (1, 0), "t3": (1, 0)}
    assert [i["id"] for i in stall._due_items(items, had, NOW)] == ["p1", "t2", "t3", "t1"]


async def test_taking_the_crown_starts_its_backoff_over(three: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.19: a server that takes the crown allows no wake for CB_STALL_SEC (the predecessor's backoff is not
    on the bus): stall.watch saves FROM as it sees the crown come."""
    async def uid(client: Any) -> str:
        return NAME_ME

    async def none(*_a: Any) -> None:
        return None

    monkeypatch.setattr(lease, "_user_id", uid)
    monkeypatch.setattr(lease, "home_id", none)
    monkeypatch.setattr(lease, "crown_held", lambda u: True)
    monkeypatch.setattr(stall, "_held", False)
    monkeypatch.setattr(stall, "_stall_step", lambda u, held: None)
    from choirbus import debug, mandate, remind, stats
    for mod, name in ((remind, "tick"), (mandate, "tick"), (lease, "header_tick"), (debug, "tick"), (stats, "tick")):
        monkeypatch.setattr(mod, name, none)
    stall._save(NAME_ME, FROM=0)
    await stall.watch(Chat())  # type: ignore[arg-type]
    assert stall._read(NAME_ME)["FROM"] >= time.time() + stall.stall_sec() - 5


@pytest.mark.parametrize("kind,what", [("coordinator", "Designated reviewers of this home end"),
                                       ("ad-hoc", "Pattern ad-hoc and designated reviewers of this home end")])
async def test_designated_reviewers_get_their_notice_before_they_end(three: World, alices_host: Any,  # noqa: F811
                                                                     kind: str, what: str) -> None:
    """RT-6.70 step 8, RT-6.62 step 11 (#1643): "Designated Reviewers: Yes" ends with its record after at most 90
    days; seven days before, the same notice as for `ad-hoc`, saying what ends, without an `@`."""
    at = int(alices_host.now) - SIGNED
    until = int(alices_host.now) + 3 * DAY
    assert pattern.offer(signed(rec(kind, at, until=until, reviewers="designated")), alices_host.now, sender=ALICE)
    pattern.carrier_moved()
    assert pattern.notice_due() is not None
    chat = Chat()
    await stall.term_notice(chat)  # type: ignore[arg-type]
    (sent,) = notices(chat)
    assert sent["message"].startswith(f"🔔 {what} {time.strftime('%Y-%m-%d', time.gmtime(until))} (UTC)")
    assert "@" not in sent["message"]
