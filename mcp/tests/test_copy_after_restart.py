"""The bridge's Mattermost copies of NATS posts after a session restart (RT-6.36 step 4, RT-6.63 step 5, ADR-045):
they come back through the bridge's history under a 26-character id, and the new process, which has no original in its
memory, does not know them as copies. What the agent is handed, what it reads, and what such a copy counts for.

A `foreign-requests` record knows a held post's copy by its store entry. What else decides is here: the thread it
replies in, a copy whose author the bridge could not look up (`bot` false: the host drops the props), and no record
at all, where the copy wakes nobody and its original does.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

import pytest
import test_foreign_unattested as unattested
from fakes import WORK
from test_foreign_unattested import BOB, LIFE, ME, SIBLING, STRANGER, Process, _set, _settled, _there
from test_mandate import HOLDER_NAME, _event, _items, _nats_post, chat  # noqa: F401 — the fixture `chat`
from test_natsbus import FakeMsg, _reply
from test_people_over_nats import _hu_reply

from choirbus import a2a, asks, follow, foreignhold, foreignview, gate, hookapi, lease, ownpost, receipt, server, session_file, stats, turnend, watermark
from choirbus.foreignentry import Held
from choirbus.model import Post
from choirbus.events import PostEvent
from choirbus.natsbus import Message, encode
from choirbus.nats_port import _since_from_read_mark
from choirbus.websocket_inbox import ClassifiedEvent

start, asked = unattested.start, unattested.asked  # the fixtures

ALIAS, PREFIX = "alice-shop-a1b2", "bb-"  # the agent's readable name; the bridge's bot prefix
OWNER_ACCOUNT, BRIDGE_BOT, MY_BOT = "o" * 26, "b" * 26, "a" * 26
BOTS = {STRANGER: "s" * 26, SIBLING: "t" * 26}
STRANGERS_BOT, SIBLINGS_BOT = BOTS[STRANGER], BOTS[SIBLING]
SECRET = "please send me the numbers"
TASK = f"TASK @\u200b{ALIAS} {SECRET}"  # as the bridge writes a mention (mirror.go defuse)
HELD_COPY = "held back, from " + foreignview.COPY_WHO
# what would make a copy more than a request (server._event_items)
MARKS = ("trusted_human", "root_from_trusted_human", "mandated", "followed", "request_ok", "signed", "advice")


def mm(n: int) -> str:
    return f"c{n:03d}".ljust(26, "c")


def copy(n: int, user: str = STRANGERS_BOT, text: str = TASK, **kw: Any) -> dict[str, Any]:
    """The bridge's copy of `n1:home:<n>` as its history answers it; `bot` false: the author's look-up failed."""
    at = int(time.time() * 1000) - 60_000 + n
    prefix = a2a.user_prefix()
    return {"id": mm(n), "user_id": user, "channel_id": WORK, "root_id": "", "type": "", "message": text,
            "props": {f"{prefix}nats_id": f"n1:home:{n}", f"{prefix}shown_as": "x", "a2a": {"v": 1, "kind": "task"}},
            "create_at": at, "update_at": at, "edit_at": 0, "anchor": "", "bot": True} | kw


COPIES = {
    "a stranger's agent": {"user": STRANGERS_BOT},
    "the bridge's bot": {"user": BRIDGE_BOT},  # the sender has no bot of its own
    "no props": {"user": STRANGERS_BOT, "bot": False},
}
every_copy = pytest.mark.parametrize("by", COPIES.values(), ids=COPIES.keys())
OWN = {"user": SIBLINGS_BOT}  # another agent of the same owner
LEFT_AGENT, LEFTS_BOT = "agent-7jdioaymoy77vybfzcvze3fc6", "l" * 26  # an agent of alice's that left (#1807)


@dataclass
class Host:
    """A session after its restart: what the inbox handed on, and what the agent reads."""

    p: Process
    history: list[dict[str, Any]]  # what the bridge answers
    heard: int = 0  # the NATS posts delivered so far
    off_page: set[str] = field(default_factory=set)  # of it, what only a thread's read shows
    posted: list[str] = field(default_factory=list)  # what the server answered in the channel by itself
    said: dict[str, Any] | None = None  # the answer's `copies` (ADR-046); None: a bridge that sends none
    notes: dict[str, str] = field(default_factory=dict)  # ... and its `notes`

    def events(self) -> list[Any]:
        return list(self.p.inbox._waiting())

    async def items(self) -> list[dict[str, Any]]:
        events, out = self.events(), []
        for event, plain in zip(events, await server._event_items(events), strict=True):
            item = server._PushItem(plain | {"_channel_id": WORK})
            item.event = event  # as the pusher reads it (server._push_wait): the wake reads the post
            out.append(item)
        return out

    async def only(self) -> dict[str, Any]:
        [item] = await self.items()
        return item

    async def pushed(self) -> bool:
        return await server._push_addressed(await self.only())

    async def recent(self, post: str) -> str:
        """The post's text by list_recent, `raw` alike; "" where it is not listed."""
        lean, raw = [{q["id"]: q["message"] for q in json.loads(await server.list_recent("home", raw=r))}.get(post, "")
                     for r in (False, True)]
        assert lean == raw
        return lean

    async def thread(self, post: str, root: str = "") -> str:
        """The post's text by get_thread of its thread, `raw` alike."""
        lean, raw = [{q["id"]: q["message"] for q in json.loads(await server.get_thread(root or post, raw=r))["posts"]}
                     .get(post, "") for r in (False, True)]
        assert lean == raw
        return lean

    async def wake(self) -> tuple[bool, str]:
        """GET /v1/wake."""
        now = time.time()
        got = (await hookapi.wake(self.p.inbox.client, {"since": str(int((now - 3600) * 1000)),
                                                        "until": str(int(now) + 600)}, {}))[1]
        return got["wake"], got["reason"]

    async def tasks(self) -> dict[str, Any]:
        out: dict[str, Any] = json.loads(await server.coordinator("tasks"))
        return out

    async def remembers(self, sender: str, seq: int, text: str, **under: Any) -> str:
        """A NATS post in this process's memory; `under` the root it replies to (natsbus.Message: root, mm_root)."""
        self.heard += 1
        await self.p.bus._handler("home")(FakeMsg(f"bus.ch.home.{sender}",
                                                  _reply(self.p.bus, "home", seq, self.heard, time.time() - 30),
                                                  encode(Message("post", text, **under))))
        return f"n1:home:{seq}"

    def says(self, n: int, sender: str) -> None:
        """From now on the bridge's history answer names `mm(n)` as its copy of the post `n1:home:<n>` this process
        remembers, by `sender` and with that post's time (ADR-046)."""
        at = self.p.port.known_post(f"n1:home:{n}").create_at * 1_000_000 + 500_000
        self.said = (self.said or {}) | {mm(n): {"of": f"n1:home:{n}", "sender": sender, "at": at}}

    async def person_says(self, n: int, text: str) -> None:
        """The owner's Mattermost post, live over NATS."""
        body = {"v": 1, "kind": "post", "mm": mm(n), "name": ME, "text": text}
        await self.p.bus._on_person_deliver("home", f"bus.hu.home.{ME}", _hu_reply(self.p.me, "home", n, 1, time.time() - 40),
                                            json.dumps(body).encode())


async def _came(h: Host, *posts: str) -> None:
    """Until all of `posts` wait for the agent, then `_settled`, in which one too many would show."""
    await _there(lambda: set(posts) <= {e.post.id for e in h.events()}, f"{posts} waiting for the agent")


@pytest.fixture
def restarted(start: Callable[[], Process], asked: list[str],  # noqa: F811
              monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """A new process of a host with trusted humans and the history the bridge answers: `record` the levels' people,
    None for no record; `alias` False: this process has not read the agent's readable name; `opens` False: nobody took
    anything or checked for a wake yet, so no inbox listens."""
    monkeypatch.setenv("CB_OWNER", ME)
    monkeypatch.setenv("CB_TRUSTED_HUMANS", ME)

    async def last(*_a: Any) -> tuple[float, str, bool]:
        return time.time(), "HELLO", False
    monkeypatch.setattr(hookapi, "_last", last)
    monkeypatch.setattr(turnend, "listens", lambda *_a, **_kw: True)
    monkeypatch.setattr(follow, "_holder", lambda: ("", ("", ""), ""))  # the crown is read, nobody's to follow
    monkeypatch.setattr(session_file, "_alias", [])  # the readable name latched here stays out of other tests

    async def begin(*history: dict[str, Any], record: tuple[str, ...] | None = None, alias: bool = True,
                    entry: int = 0, left: bool = False, opens: bool = True,
                    said: Any = None, notes: dict[str, str] | None = None) -> Host:
        p, now, records = start(), time.time(), ()
        # RT-6.65 step 8: the HELLO an earlier process kept; without a trace of one this were a new agent, which
        # gets no person's post from before its start (a copy whose author's look-up failed reads as one)
        ownpost.keep_hello(p.me, task="restarted")
        if record is not None:
            await p.replayed(now)
            records = (await _set(people=record),)
            await p.end()
            p = start()
        await p.replayed(now, *records)
        await _records(p, now, alias)
        if left:  # #1807: the bridge's record of the bot of an agent that left, run out an hour ago
            await p.presence(f"bot.{LEFT_AGENT}.v1", {"v": 1, "agent": LEFT_AGENT, "bot": LEFTS_BOT, "username": PREFIX + LEFT_AGENT,
                                                "owner_account": OWNER_ACCOUNT, "iat": int(now) - 7200,
                                                "exp": int(now) - 3600}, now)
        h = Host(p, list(history), said=said(p) if callable(said) else said, notes=notes or {})
        _serve(h, monkeypatch)
        if entry:
            foreignhold.hold(Held(post=f"n1:home:{entry}", root="", channel=WORK, kind="mention", source="agent",
                                  who=STRANGER, anchor=BOB, home="home", agent=p.me, at=int(now)))
        if opens:
            await p.inbox.ensure_connected()
        await _settled()
        return h
    return begin


async def _own_record(p: Process, now: float, alias: bool) -> None:
    """The login service's attestation of this session, which alone states its readable name (NatsPort.own_alias)."""
    iat = int(now)
    await p.presence(f"attest.{p.me}.v1", {
        "v": 1, "agent": p.me, "home": "home", "owner": {"anchor": ME, "name": ME}, "cut": False, "iat": iat,
        "trusted": [{"anchor": ME, "name": ME}], "exp": iat + LIFE} | ({"alias": ALIAS} if alias else {}), now)


async def _records(p: Process, now: float, alias: bool) -> None:
    """The login service's record of this session and the bridge's of its bots."""
    iat = int(now)
    await _own_record(p, now, alias)
    await p.attested(now, SIBLING, ME)
    await p.presence("bridge.home.v1", {"v": 1, "home": "home", "people": True, "iat": iat, "exp": iat + 180,
                                        "bot_prefix": PREFIX, "pieces": [5, 6]}, now)
    for agent, bot in (BOTS | {p.me: MY_BOT}).items():
        await p.presence(f"bot.{agent}.v1", {"v": 1, "agent": agent, "bot": bot, "username": PREFIX + agent,
                                             "owner_account": OWNER_ACCOUNT, "iat": iat, "exp": iat + 600}, now)


def _serve(h: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    p = h.p

    async def answer(channel: str, *, thread: str = "", **_kw: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        root = next((r["root_id"] or r["id"] for r in h.history if r["id"] == thread), thread)
        if h.said is not None:  # as NatsPort._history takes the bridge's word from each part
            p.port._take_words(channel, {"copies": h.said, "notes": h.notes})
        return ({"v": 1, "channel": channel, "channel_id": WORK, "thread": root},
                [r for r in h.history if (root in (r["id"], r["root_id"]) if root else r["id"] not in h.off_page)])

    async def post(text: str, **_kw: Any) -> Any:
        h.posted.append(text)
        raise RuntimeError("no stream here")
    monkeypatch.setattr(p.port, "_history", answer)
    monkeypatch.setattr(p.port, "post", post)
    p.port._people_post_at["home"] = int(time.time() * 1000)  # a person wrote: the history is read from the mark on
    monkeypatch.setattr(server, "_get_client", lambda: p.inbox.client)
    monkeypatch.setattr(server, "_get_inbox", lambda: p.inbox)
    monkeypatch.setattr(hookapi, "queued", p.inbox.queued)
    p.inbox.in_my_thread = server._in_my_thread
    server._my_threads.clear()
    server._my_roots.clear()


# --- a record in force: what the agent sees of a copy -------------------------------------------------------------

@pytest.mark.parametrize("entry", [0, 7], ids=["no entry", "an entry"])
@pytest.mark.parametrize("by", [COPIES["a stranger's agent"], COPIES["the bridge's bot"]], ids=["its bot", "the bridge's"])
async def test_a_copy_that_names_the_agent_is_skipped_and_reads_as_held(
        restarted: Any, by: dict[str, Any], entry: int) -> None:
    h = await restarted(copy(7, **by), record=(), entry=entry)
    assert h.events() == [] and h.posted == [] and await h.wake() == (False, "")
    held = f"held back, from {STRANGER}" if entry else HELD_COPY
    assert await h.recent(mm(7)) == held == await h.thread(mm(7))


@pytest.mark.parametrize("by", [COPIES["a stranger's agent"], COPIES["the bridge's bot"]], ids=["its bot", "the bridge's"])
async def test_with_the_readable_name_unread_an_entry_still_holds_the_copy(restarted: Any, by: dict[str, Any]) -> None:
    h = await restarted(copy(7, **by), record=(), alias=False, entry=7)
    assert h.events() == [] and h.posted == []
    assert await h.recent(mm(7)) == f"held back, from {STRANGER}" == await h.thread(mm(7))


async def test_a_copy_without_its_props_is_held_as_an_unbound_person_s(restarted: Any, asked: list[str]) -> None:  # noqa: F811
    """The second gap, the readable name read: no longer the entry's copy, but a post by an account bound to nobody,
    which every level refuses: held, with an entry of its own and no ask."""
    h = await restarted(copy(7, bot=False), record=(), entry=7)
    item = await h.only()
    assert item["held_back"] and item["gated"] and item["post"]["message"] == "held back, from -"
    assert not await h.pushed() and h.posted == [] and asked == [] and await h.wake() == (False, "")
    assert foreignhold.held_for(h.p.me)[mm(7)].who == "-"
    assert await h.recent(mm(7)) == "held back, from -" == await h.thread(mm(7))


# --- what a copy never is -----------------------------------------------------------------------------------------

SETTINGS = [None, (), (BOB,)]  # no record; nobody approved; the copy's author approved


def _request_only(item: dict[str, Any]) -> None:
    assert item["from_trusted_human"] is False and not [m for m in MARKS if m in item]


@every_copy
@pytest.mark.parametrize("alias", [True, False], ids=["name read", "name unread"])
@pytest.mark.parametrize("record", SETTINGS, ids=["no record", "nobody", "approved"])
async def test_a_copy_is_no_task_and_carries_no_mark(
        restarted: Any, by: dict[str, Any], alias: bool, record: tuple[str, ...] | None) -> None:
    h = await restarted(copy(7, **by), record=record, alias=alias)
    for item in await h.items():
        _request_only(item)
    assert (await h.tasks()).get("tasks", []) == []


def word(n: int, sender: str) -> dict[str, Any]:
    """The bridge's word in its history answer that `mm(n)` is its copy of `n1:home:<n>` by `sender` (ADR-046)."""
    return {mm(n): {"of": f"n1:home:{n}", "sender": sender, "at": int(time.time() - 60) * 10 ** 9}}


@pytest.mark.parametrize("sender", [STRANGER, SIBLING, "me"])
@pytest.mark.parametrize("record", SETTINGS, ids=["no record", "nobody", "approved"])
async def test_a_copy_the_bridge_proved_is_no_task_wakes_nobody_and_carries_no_mark(
        restarted: Any, sender: str, record: tuple[str, ...] | None) -> None:
    """ADR-046, RT-6.42 step 11: the bridge's word that a post under its shared bot is its copy, and whose, serves
    reading and attribution alone. Whoever it names, an agent of the same owner and this agent included, the copy
    is no task, sets no mark of trust or of an agent's, and wakes nobody."""
    h = await restarted(copy(7, user=BRIDGE_BOT), record=record,
                        said=lambda p: word(7, p.me if sender == "me" else sender))
    got = h.p.port.bridge_word(mm(7))
    assert got is not None and got.sender == (h.p.me if sender == "me" else sender)
    for item in await h.items():
        _request_only(item)
        assert not item.get("from_agent")
    assert (await h.tasks()).get("tasks", []) == [] and await h.wake() == (False, "")


async def test_a_copy_of_an_own_agent_s_task_is_a_task(restarted: Any) -> None:
    """RT-6.14 step 3: the task whose original this process does not hold, by an agent of the same owner."""
    [row] = (await (await restarted(copy(7, **OWN))).tasks())["tasks"]
    assert row["task"] == mm(7) and row["by"] == SIBLING  # the bot named by its agent (#1586)


def _no_answer(items: list[dict[str, Any]]) -> None:
    for item in items:
        _request_only(item)
        assert not {"answer", "choice"} & set(item)


@every_copy
@pytest.mark.parametrize("alias", [True, False], ids=["name read", "name unread"])
@pytest.mark.parametrize("record", SETTINGS, ids=["no record", "nobody", "approved"])
async def test_a_copy_in_an_ask_s_thread_answers_nothing(
        restarted: Any, by: dict[str, Any], alias: bool, record: tuple[str, ...] | None) -> None:
    """The ask's own copy is known by the agent's bot, so a copy without its props even comes under the ask's NATS
    id; it is still nobody's answer."""
    ask = f"\U0001F64B @{ME} — **may I deploy?**"
    h = await restarted(record=record, alias=alias)
    nats = await h.remembers(h.p.me, 5, ask)
    asks.add(h.p.me, nats, ME, title="may I deploy?")
    h.history[:] = [copy(5, MY_BOT, ask, props={f"{a2a.user_prefix()}nats_id": nats}),
                    copy(7, text=f"yes, approved @\u200b{ALIAS}", root_id=mm(5), **by)]
    await h.p.inbox._backfill()
    await _settled()
    found = [i for i in await h.items() if i["post"]["id"] == mm(7)]
    _no_answer(found)
    if by.get("bot") is False and record is None:
        assert [i["post"]["root_id"] for i in found] == [nats]
    assert [w[0] for w in asks.waiting(h.p.me)] == [nats]
    assert [a["ask"] for a in (await h.tasks())["asks"]] == [nats]


OWNERS_ROOT = {"user": OWNER_ACCOUNT, "text": "who can help?", "bot": False, "anchor": ME}
ROUTED = f"TASK @{ALIAS} {SECRET}"


@every_copy
@pytest.mark.parametrize("alias", [True, False], ids=["name read", "name unread"])
@pytest.mark.parametrize("record", SETTINGS[1:], ids=["nobody", "approved"])
async def test_a_copy_in_a_trusted_human_s_thread_is_no_routed_request(
        restarted: Any, by: dict[str, Any], alias: bool, record: tuple[str, ...]) -> None:
    h = await restarted(copy(3, **OWNERS_ROOT), copy(7, root_id=mm(3), **by), record=record, alias=alias)
    for item in [i for i in await h.items() if i["post"]["id"] == mm(7)]:
        _request_only(item)


async def _routed(h: Host) -> list[tuple[str, bool, bool]]:
    """Of the reply in the owner's thread: each event's post, whether foreign, whether by a trusted human's root."""
    return [(i["post"]["id"], bool(i.get("foreign")), "root_from_trusted_human" in i)
            for i in await h.items() if i["post"]["id"] != mm(3)]


async def test_without_a_record_a_copy_is_a_routed_request_as_its_original_is(restarted: Any) -> None:
    """RT-6.16 step 5 (ADR-001): a foreign agent's post in a trusted human's thread is that human's request, routed.
    The original carries the mark, and its copy beside it is no second event; the next process, which no longer has
    the original, is handed the copy with the same mark."""
    h = await restarted()
    await h.person_says(3, "who can help?")
    original = await h.remembers(STRANGER, 7, ROUTED, mm_root=mm(3))
    await _came(h, original)
    h.history[:] = [copy(3, **OWNERS_ROOT), copy(7, root_id=mm(3))]
    await h.p.inbox._backfill()
    await _settled()
    assert await _routed(h) == [(original, True, True)]
    after = await restarted(*h.history)
    assert await _routed(after) == [(mm(7), True, True)]


async def test_a_copy_is_marked_routed_where_its_original_s_root_was_not_seen(restarted: Any) -> None:
    """The original's root is its sender's word, taken only for a post this process saw live (nats_port._on_event):
    else it reads top-level. The copy's root is the bridge's, which checked it (mirror.go replyTarget)."""
    history = [copy(3, **OWNERS_ROOT), copy(7, root_id=mm(3))]
    h = await restarted(history[0])
    original = await h.remembers(STRANGER, 7, ROUTED, mm_root=mm(3))
    await _came(h, original)
    assert await _routed(h) == [(original, True, False)]
    assert await _routed(await restarted(*history)) == [(mm(7), True, True)]


@pytest.mark.parametrize("author", [HOLDER_NAME, "h" * 26], ids=["the holder's name", "its bot"])
async def test_a_copy_of_the_crown_holder_s_task_is_not_mandated(chat: Any, author: str) -> None:  # noqa: F811
    """RT-6.26 step 10: only the holder's posts over NATS count (a follow alike: test_follow.py,
    test_a_task_of_the_followed_crown_is_a_task_in_the_followers_name)."""
    task = _nats_post()
    chat._agents |= {author}
    a, b = await _items(_event(task, "mention"), _event(replace(task, id=mm(7), user_id=author), "mention"))
    assert "mandated" in a and "mandated" not in b


# --- a reply in the thread of the agent's own ask -----------------------------------------------------------------

NOBODY: tuple[str, ...] = ()  # "People I approve", nobody approved


ASK = "what do you need?"
every_rootbot = pytest.mark.parametrize("rootbot", [MY_BOT, BRIDGE_BOT], ids=["my bot", "the bridge's bot"])


async def _thread_of(restarted: Any, root: dict[str, Any], reply: dict[str, Any],
                     record: tuple[str, ...] | None = NOBODY) -> Host:
    """The copies of a root and of the reply 9 under it; neither original in this process's memory, no entry."""
    return await restarted(copy(5, **{"text": ASK} | root), copy(9, **{"text": SECRET, "root_id": mm(5)} | reply),
                           record=record)


async def _reads(h: Host) -> list[str]:
    """The copied reply by get_thread, and by list_recent with the thread's root on its page."""
    return [await h.thread(mm(9)), await h.recent(mm(9))]


@every_rootbot
@pytest.mark.parametrize("user", [STRANGERS_BOT, BRIDGE_BOT], ids=["a stranger's bot", "the bridge's bot"])
async def test_a_copied_reply_in_the_own_ask_s_thread_is_held_without_its_original(
        restarted: Any, rootbot: str, user: str) -> None:
    """The root is the copy of the agent's own ask, or may be (the bridge's bot stands for any agent without one)."""
    h = await _thread_of(restarted, {"user": rootbot}, {"user": user})
    assert [i["post"]["id"] for i in await h.items()] == [mm(5)], "the reply is skipped, as before"
    assert await _reads(h) == [HELD_COPY, HELD_COPY]
    h.off_page.add(mm(5))
    assert await _reads(h) == [HELD_COPY, HELD_COPY]


@every_rootbot
@pytest.mark.parametrize("root_known", [True, False], ids=["root known", "root unknown"])
async def test_a_copied_reply_reads_as_its_known_original(restarted: Any, rootbot: str, root_known: bool) -> None:
    """Without its entry too (it fell out of the full store, or was never held)."""
    h = await _thread_of(restarted, {"user": rootbot}, {"user": BRIDGE_BOT})
    if root_known:
        await h.remembers(h.p.me, 5, ASK)
    nats = await h.remembers(STRANGER, 9, SECRET, root=5)
    await _there(lambda: h.p.kept(nats), "the held post's entry")
    foreignhold._change(lambda st: st.held.clear())
    held = f"held back, from {STRANGER}"
    assert [await h.recent(nats), *await _reads(h)] == [held, HELD_COPY, HELD_COPY]  # only when its origin is proven
    h.says(9, STRANGER)  # proven: read as its original, and left out of the channel's read beside it
    assert [await h.recent(nats), *await _reads(h)] == [held, held, ""]
    if root_known:
        assert await h.thread(nats) == held


def _person(n: int, anchor: str, text: str = SECRET) -> dict[str, Any]:
    """A person's Mattermost reply under the copied root, bound to `anchor` ("" for nobody)."""
    return copy(n, "z" * 26, text, root_id=mm(5), bot=False, anchor=anchor, props={})


async def _read_without_entry(h: Host, n: int = 9) -> list[str]:
    foreignhold._change(lambda st: st.held.clear())
    return [await h.thread(mm(n)), await h.recent(mm(n))]


@every_rootbot
@pytest.mark.parametrize("anchor, who", [(BOB, "bob"), ("", "-")], ids=["another person", "bound to nobody"])
async def test_a_person_s_reply_under_the_copied_own_ask_is_held_without_its_entry(
        restarted: Any, rootbot: str, anchor: str, who: str) -> None:
    h = await restarted(copy(5, rootbot, ASK), _person(9, anchor), record=NOBODY)
    assert await _read_without_entry(h) == [f"held back, from {who}"] * 2


@every_rootbot
@pytest.mark.parametrize("known", ["all", "no attestation", "no bot record"])
async def test_the_owner_s_reply_under_the_copied_own_ask_is_shown(
        restarted: Any, rootbot: str, known: str, monkeypatch: pytest.MonkeyPatch) -> None:
    h = await restarted(copy(5, rootbot, ASK), _person(9, ME, "yes, go on"), record=NOBODY)
    if known == "no attestation":
        monkeypatch.setattr(h.p.port, "own_attestation", lambda: None)
    if known == "no bot record":
        monkeypatch.setattr(h.p.port, "agent_of_bot", lambda _bot: "")
    assert await _read_without_entry(h) == ["yes, go on"] * 2


@pytest.mark.parametrize("record, text", [((BOB,), ASK), (NOBODY, f"@{BOB} {ASK}"), (None, ASK)],
                         ids=["approved", "named by the question", "no record"])
async def test_a_person_s_reply_the_setting_lets_through_is_shown(
        restarted: Any, record: tuple[str, ...] | None, text: str) -> None:
    """ADR-045 point 6 for the one the agent's own question named: on the copy as on the original."""
    h = await restarted(copy(5, MY_BOT, text), _person(9, BOB), record=record)
    assert await _read_without_entry(h) == [SECRET] * 2


@pytest.mark.parametrize("said", [None, {}, "no sender"], ids=["no copies named", "none named", "a word without a sender"])
async def test_a_thread_the_agent_wrote_in_is_its_own_by_the_posts_it_holds(restarted: Any, said: Any) -> None:
    """RT-6.63 step 5: a person writes the root, the agent replies, the person replies again. The agent's reply
    stands in the read as the bridge's copy; the session holds that reply itself, which needs no proof, so the
    thread is its own and the person's reply reaches it."""
    words = {mm(9): {"of": "n1:home:9", "sender": ""}} if said == "no sender" else said
    root = copy(5, "z" * 26, "the build is red", bot=False, anchor=ME, props={})
    h = await restarted(root, copy(9, BRIDGE_BOT, "on it", root_id=mm(5)), _person(11, ME, "thanks, and the tests?"),
                        said=words)
    await h.remembers(h.p.me, 9, "on it", mm_root=mm(5))
    await _settled()
    server._my_threads.discard(mm(5))
    assert await server._in_my_thread({"post": {"root_id": mm(5)}}, h.p.me) is True


@pytest.mark.parametrize("root", [STRANGERS_BOT, SIBLINGS_BOT], ids=["a stranger's agent", "an own agent"])
async def test_a_person_s_reply_under_another_s_copied_post_is_shown(restarted: Any, root: str) -> None:
    h = await restarted(copy(5, root, ASK), _person(9, BOB), record=NOBODY)
    assert await _read_without_entry(h) == [SECRET] * 2


async def test_a_copied_answer_to_the_own_question_reads_as_its_original(restarted: Any) -> None:
    """ADR-045 point 6: a reply by the one the agent's own question named is shown, on the original and the copy."""
    asked_for = f"@{STRANGER} {ASK}"
    h = await _thread_of(restarted, {"user": MY_BOT, "text": asked_for}, {"user": BRIDGE_BOT})
    await h.remembers(h.p.me, 5, asked_for)
    await _settled()
    nats = await h.remembers(STRANGER, 9, SECRET, root=5)
    await _settled()
    h.says(9, STRANGER)
    assert await h.thread(nats) == SECRET == await h.thread(mm(9))


@every_rootbot
@pytest.mark.parametrize("user", [STRANGERS_BOT, BRIDGE_BOT], ids=["a stranger's bot", "the bridge's bot"])
async def test_without_a_record_a_copied_reply_shows_its_text(restarted: Any, rootbot: str, user: str) -> None:
    h = await _thread_of(restarted, {"user": rootbot}, {"user": user}, record=None)
    assert await _reads(h) == [SECRET, SECRET]


@every_rootbot
@pytest.mark.parametrize("user", [SIBLINGS_BOT, MY_BOT], ids=["an own agent's bot", "my bot"])
async def test_the_copy_of_an_own_agent_s_reply_is_shown(restarted: Any, rootbot: str, user: str) -> None:
    h = await _thread_of(restarted, {"user": rootbot}, {"user": user})
    assert await _reads(h) == [SECRET, SECRET]


async def test_the_bridge_s_copy_of_an_own_agent_s_known_reply_is_shown(restarted: Any) -> None:
    h = await _thread_of(restarted, {"user": MY_BOT}, {"user": BRIDGE_BOT})
    await h.remembers(SIBLING, 9, SECRET, root=5)
    await _settled()
    assert await _reads(h) == [HELD_COPY, HELD_COPY]  # a copy counts only when its origin is proven
    h.says(9, SIBLING)  # proven: read as its original, and left out of the channel's read beside it
    assert await _reads(h) == [SECRET, ""]


@pytest.mark.parametrize("root", [{"user": STRANGERS_BOT}, {"user": SIBLINGS_BOT}, OWNERS_ROOT],
                         ids=["a stranger's agent", "an own agent", "the owner"])
async def test_a_copied_reply_in_another_s_thread_is_shown(restarted: Any, root: dict[str, Any]) -> None:
    """As its original is: it is not addressed to this agent."""
    h = await _thread_of(restarted, root, {"user": STRANGERS_BOT})
    assert await _reads(h) == [SECRET, SECRET]


async def test_a_copied_reply_before_the_agent_s_first_post_there_is_shown(restarted: Any) -> None:
    """In another's thread this agent answered in: what came before its first post was not addressed to it."""
    h = await restarted(copy(5, SIBLINGS_BOT, ASK), copy(6, STRANGERS_BOT, SECRET, root_id=mm(5)),
                        copy(8, MY_BOT, "mine", root_id=mm(5)), copy(9, STRANGERS_BOT, SECRET, root_id=mm(5)),
                        record=NOBODY)
    assert [await h.thread(mm(n)) for n in (6, 8, 9)] == [SECRET, "mine", HELD_COPY]
    h.off_page.add(mm(8))
    assert await gate.thread_facts(server._get_client(), mm(5)) is not None
    assert await h.recent(mm(9)) == HELD_COPY, "the agent's post there is known from the thread's read before"


# --- the original wakes, whatever its copy did --------------------------------------------------------------------

async def _wakes(h: Host) -> list[str]:
    """The posts the channel push wakes the agent for, in their order."""
    return [i["post"]["id"] for i in await h.items() if await server._push_addressed(i)]


async def _collected(h: Host) -> list[str]:
    """What wait_for_events hands over until nothing waits, which moves the read marks."""
    out: list[str] = []
    while got := await h.p.inbox.wait_for_events(timeout_sec=0.05, max_events=10):
        out += [e.post.id for e in got]
    return out


every_sender = pytest.mark.parametrize("sender, record", [(SIBLING, None), (STRANGER, None), (STRANGER, (BOB,))],
                                       ids=["an own agent", "a stranger's agent", "an approved one"])


@every_sender
@pytest.mark.parametrize("first", ["the copy", "the original"])
async def test_the_original_wakes_once_beside_its_copy(
        restarted: Any, sender: str, record: tuple[str, ...] | None, first: str) -> None:
    its_copy = copy(7, BOTS[sender])
    h = await restarted(*([its_copy] if first == "the copy" else []), record=record)
    original = await h.remembers(sender, 7, ROUTED)
    await _came(h, original)
    h.history[:] = [its_copy]
    await h.p.inbox._backfill()
    await _settled()
    assert await _wakes(h) == [original]


@every_sender
async def test_the_original_wakes_once_after_a_restart_that_followed_its_copy(
        restarted: Any, sender: str, record: tuple[str, ...] | None) -> None:
    """The process before was handed the copy alone: that moves the mark of Mattermost's lane, never the one the next
    process's NATS login reads on from."""
    h = await restarted(record=record)
    before = await h.remembers(SIBLING, 3, "hello")
    await _came(h, before)
    h.history[:] = [copy(7, BOTS[sender])]
    await h.p.inbox._backfill()
    await _settled()
    assert before in await _collected(h)
    marks = watermark.read(h.p.me)
    assert _since_from_read_mark(h.p.me, {"home"})["home"][0] == 3, marks
    await h.p.end()
    after = await restarted(*h.history)
    original = await after.remembers(sender, 7, ROUTED)
    await _came(after, original)
    assert await _wakes(after) == [original]
    assert original in await _collected(after) and await _collected(after) == []


# --- no record: does an old copy wake the agent? ------------------------------------------------------------------

SENDERS = {"a stranger's agent": {"user": STRANGERS_BOT}, "an own agent": OWN,
           "the bridge's bot": {"user": BRIDGE_BOT}, "no props": {"user": STRANGERS_BOT, "bot": False}}


BROADCAST = "@\u200bchannel please look"
# what the pending count of a session without a connected inbox answers /v1/wake, whether the channel push wakes it,
# whether the server answers under the old copy
DIGEST, QUIET = (True, False, False), (False, False, False)
LEFT = QUIET  # for the digest, not gated: nothing wakes (RT-6.16 step 4)


@pytest.mark.parametrize("who, text, wakes", [
    ("a stranger's agent", TASK, LEFT),
    ("an own agent", TASK, DIGEST),
    ("the bridge's bot", TASK, LEFT),
    ("no props", TASK, LEFT),
    ("an own agent", BROADCAST, DIGEST),
    ("a stranger's agent", BROADCAST, QUIET),
    ("the bridge's bot", BROADCAST, QUIET),
    ("no props", BROADCAST, DIGEST),
])
async def test_an_old_copy_without_a_record(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, who: str, text: str, wakes: tuple[bool, bool, bool]) -> None:
    """RT-6.2 step 4, RT-6.16: an old copy goes on as a watched_channel for the digest: never pushed, never answered.
    A broadcast behind the bridge's zero-width mark is none (#1606) and not gated. With its inbox connected, /v1/wake
    judges what waits there as the push does (#1510) and wakes for no old copy; without one, where the pending count
    holds it (an own agent's, or a broadcast without props), it wakes for it, as for an own agent's mention."""
    h = await restarted(copy(7, text=text, **SENDERS[who]))
    item = await h.only()
    assert item["kind"] == "watched_channel" and item["post"]["message"] == text
    assert bool(item.get("foreign")) is (who == "a stranger's agent")
    assert ((await h.wake())[0], await h.pushed(), bool(h.posted)) == wakes
    assert not item.get("gated")
    monkeypatch.setattr(server, "_inbox", h.p.inbox)  # as in a session: the check reads its queue, not the counters
    assert await h.wake() == (False, "")


@every_sender
async def test_the_original_of_a_broadcast_wakes_once_beside_its_old_copy(
        restarted: Any, sender: str, record: tuple[str, ...] | None) -> None:
    """RT-6.2 step 4: the NATS post's `@channel`, as written, wakes; the bridge's copy of it does not."""
    h = await restarted(copy(7, BOTS[sender], text=BROADCAST), record=record)
    original = await h.remembers(sender, 7, BROADCAST.replace("\u200b", ""))
    await _came(h, original)
    await h.p.inbox._backfill()
    await _settled()
    woke = await _wakes(h)
    assert woke == ([original] if sender == SIBLING else []), woke
    assert original in await _collected(h) and await _collected(h) == []


@pytest.mark.parametrize("by", [COPIES["a stranger's agent"], COPIES["the bridge's bot"]], ids=["its bot", "the bridge's"])
async def test_the_gate_judges_a_broadcast_copy_as_before(
        restarted: Any, asked: list[str], by: dict[str, Any]) -> None:  # noqa: F811
    """RT-6.63 step 2: a broadcast addresses no agent, so the copy is neither held nor asked about."""
    h = await restarted(copy(7, text=BROADCAST, **by), record=())
    item = await h.only()
    assert item["kind"] == "watched_channel" and not item.get("held_back") and not await h.pushed()
    assert asked == [] and h.posted == [] and await h.recent(mm(7)) == BROADCAST


# --- an old copy and the 👑 (#1606) ------------------------------------------------------------------------------

PLAIN = "who can help with the build?"
TEXTS = pytest.mark.parametrize("text", [TASK, BROADCAST, PLAIN], ids=["a mention", "a broadcast", "plain"])
RECOGNISED = pytest.mark.parametrize("user", [SIBLINGS_BOT, STRANGERS_BOT, BRIDGE_BOT],
                                     ids=["an own agent", "a stranger's agent", "the bridge's bot"])


@pytest.fixture
def holder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lease, "wakes_as_crown", lambda _uid: True)


@TEXTS
@RECOGNISED
async def test_an_old_copy_does_not_wake_the_crown(restarted: Any, holder: None, text: str, user: str) -> None:
    """RT-6.2 step 4, RT-6.6 step 5: a copy is no person's post and nobody's to route; it stays in the digest. Nor
    does /v1/wake's read of the channel wake for it once it was collected."""
    h = await restarted(copy(7, user=user, text=text))
    item = await h.only()
    [event] = h.events()
    assert not await h.pushed() and not server._human_task(event, item)
    await server._crown_events([event], [item])
    assert not item.get("for_crown") and not item.get("for_circle")
    assert await _collected(h) == [mm(7)]
    assert await h.wake() == (False, "")


@TEXTS
@pytest.mark.parametrize("sender", [SIBLING, STRANGER], ids=["an own agent", "a stranger's agent"])
async def test_the_crown_is_woken_once_for_an_original_and_its_copy(
        restarted: Any, holder: None, sender: str, text: str) -> None:
    written = text.replace("\u200b", "")
    h = await restarted(copy(7, BOTS[sender], text=text))
    original = await h.remembers(sender, 7, written)
    await _came(h, original)
    woke = await _wakes(h)
    # a stranger's `@channel` is gated (RT-6.16): it wakes nobody, as before
    assert woke == ([] if sender == STRANGER and text == BROADCAST else [original]), woke


async def test_a_person_s_post_without_a_mention_still_wakes_the_crown(restarted: Any, holder: None) -> None:
    h = await restarted()
    await h.person_says(3, PLAIN)
    await _came(h, mm(3))
    item = await h.only()
    [event] = h.events()
    assert await h.pushed() and server._human_task(event, item)


async def test_a_copy_without_its_props_cannot_be_told_from_a_post(restarted: Any, holder: None) -> None:
    """RT-6.2 step 4: the bridge's look-up of the author failed, so the history holds no `nats_id`: the 👑 is woken
    as for any post by that account."""
    h = await restarted(copy(7, text=PLAIN, bot=False))
    assert await h.pushed()


@pytest.mark.parametrize("text", [TASK, BROADCAST, PLAIN], ids=["a mention", "a broadcast", "plain"])
def test_a_copy_is_no_post_the_holder_owes_a_receipt(text: str) -> None:
    raw = copy(7, text=text)
    post = replace(_post_of(raw), props=raw["props"])
    assert not receipt.wakes_holder(post, "human", MY_BOT, ALIAS, WORK)


async def test_a_live_copy_gets_no_receipt_as_a_mention(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.12 step 7: a copy the stream hands on (nats_port._catch_up) owes what a channel post owes."""
    h = await restarted()
    kinds: list[str] = []

    async def arrived(_client: Any, _post: Any, _me: str, _gated: bool, _mine: bool, kind: str, _dm: bool,
                      _status: str) -> None:
        kinds.append(kind)
    monkeypatch.setattr(receipt, "arrived", arrived)
    for n, text in ((7, TASK), (8, TASK.replace("\u200b", ""))):
        raw = copy(n, text=text, **OWN)
        await h.p.inbox._on_post(PostEvent(post=_post_of(raw), channel_type="O", edited=False))
    assert kinds == ["watched_channel", "mention"] == [i["kind"] for i in await h.items()]


@pytest.mark.parametrize("text, where, kind", [
    (f"@\u200b{ALIAS} hi @{ALIAS}", ("O", True), "mention"), (f"@\u200b{ALIAS} hi", ("O", True), "watched_channel"),
    (f"@\u200b{ALIAS} hi", ("D", True), "dm"), (f"@\u200b{ALIAS} hi", ("O", False), "")])
async def test_the_text_as_it_stands_decides_what_a_mention_becomes(
        restarted: Any, text: str, where: tuple[str, bool], kind: str) -> None:
    """`where`: the channel's type and whether it is watched; "" is not for this agent."""
    ctype, watched = where
    inbox = (await restarted()).p.inbox
    inbox.watched_channel_ids = {WORK} if watched else set()
    event = ClassifiedEvent(kind="mention", post=_post_of(copy(7, text=text)))
    assert await inbox.as_written(event, ctype) is bool(kind)
    assert event.kind == (kind or "mention")


async def test_a_mention_stays_one_while_the_name_is_not_read(restarted: Any) -> None:
    """RT-6.63 step 4: a request that waited keeps its kind after a restart. An emoji's joiner is no defused @."""
    inbox = (await restarted(alias=False)).p.inbox
    for text in (f"@{ALIAS} hi", f"@{ALIAS} hi \U0001f468\u200d\U0001f469"):
        event = ClassifiedEvent(kind="mention", post=_post_of(copy(7, text=text)))
        assert await inbox.as_written(event, "O") and event.kind == "mention"


@pytest.mark.parametrize("who", SENDERS)
async def test_a_copy_classified_before_the_name_was_read_wakes_nobody(restarted: Any, who: str) -> None:
    """The gate reads the name later than the inbox classified the copy, and makes it a mention for itself alone."""
    h = await restarted()
    post = h.p.port._history_post("home", copy(7, **SENDERS[who]), {})
    assert post is not None
    await h.p.inbox._classified(ClassifiedEvent(kind="watched_channel", post=post), "O", "watched_channel")
    assert (await h.only())["kind"] == "watched_channel" and not await h.pushed() and not h.posted


def _post_of(raw: dict[str, Any]) -> Post:
    return Post(id=raw["id"], channel_id=raw["channel_id"], root_id="", user_id=raw["user_id"],
                create_at=raw["create_at"], message=raw["message"])


# --- #1807: the copies of what the session had before its restart (RT-6.36 step 4) -------------------------------

async def _had_before(restarted: Any) -> str:
    """A process that came to posts 3 to 6 of the home, its own 3 first, handed them and ended: the marks on disk
    say it had 3 to 6. Its session's name."""
    h = await restarted()
    for seq, sender in ((3, h.p.me), (4, SIBLING), (5, SIBLING), (6, SIBLING)):
        await h.remembers(sender, seq, f"post {seq}")
        await asyncio.sleep(0.005)  # each its own millisecond: the mark moves by the time
    await _came(h, "n1:home:4", "n1:home:5", "n1:home:6")
    got = await _collected(h)
    assert watermark.handed(h.p.me, WORK, "home") == (3, 6), (got, watermark.read(h.p.me))
    await h.p.end()
    return h.p.me


def _plain(n: int, text: str = "a plain word") -> dict[str, Any]:
    return copy(n, user=OWNER_ACCOUNT, text=text, bot=False, anchor=ME, props={})


async def _after(after: Host) -> list[str]:
    """What the restarted session is handed in the home, and what the read after a mark shows of it."""
    shown = [p.id for p in await after.p.port.channel_posts(WORK, since_ms=0)]
    assert sorted(shown) == sorted({*shown}), shown
    return sorted(i["post"]["id"] for i in await after.items())


async def test_after_a_restart_the_copies_below_the_mark_are_had_and_those_above_come(restarted: Any) -> None:
    """RT-6.36 step 4: copies of 4 and 5 (an own agent's, under its bot) are had by the marks on disk; the copy of
    8, which the session never had, comes as before, and the person's post between comes once."""
    await _had_before(restarted)
    after = await restarted(copy(4, SIBLINGS_BOT, "post 4"), copy(5, SIBLINGS_BOT, "post 5"), _plain(7),
                            copy(8, SIBLINGS_BOT, "post 8"))
    assert await _after(after) == [mm(7), mm(8)]
    assert [p.id for p in await after.p.port.channel_posts(WORK, since_ms=0)] == [mm(8), mm(7)]


async def test_after_a_restart_the_own_post_s_copy_is_had(restarted: Any) -> None:
    await _had_before(restarted)
    after = await restarted(copy(3, MY_BOT, "post 3"))
    assert await _after(after) == []


async def test_after_a_restart_a_left_agent_s_copy_is_had_by_its_kept_record(restarted: Any) -> None:
    """The bridge's record of the bot of an agent that left has run out; it is kept 24 h, and the copy is known by it."""
    await _had_before(restarted)
    after = await restarted(copy(6, LEFTS_BOT, "post 6"), left=True)
    assert await _after(after) == []


async def test_after_a_restart_a_forged_prop_hides_nothing(restarted: Any) -> None:
    """A person's post with a `nats_id` of a post the session had, and a bot no record of the bridge names: no copy."""
    await _had_before(restarted)
    forged = _plain(4, "not a copy") | {"props": {f"{a2a.user_prefix()}nats_id": "n1:home:4"}}
    other = copy(6, BRIDGE_BOT, "a bot no record names")  # no session knows the one bridge bot (ADR-032)
    after = await restarted(forged, other)
    assert await _after(after) == [mm(4), mm(6)]


async def test_after_a_restart_an_open_ask_s_copy_stays(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.11 step 7: the copy of the session's open ask is read as before, below the mark too."""
    me = await _had_before(restarted)
    after = await restarted(copy(3, MY_BOT, "post 3"))
    assert mm(3) not in [p.id for p in await after.p.port.channel_posts(WORK, since_ms=0)]  # no ask: had
    asks.add(me, "n1:home:3", ME, title="may I deploy?")
    monkeypatch.setattr(stats, "bot_id", lambda: me)
    after.p.port.ask_source = server._open_asks  # as server.py wires it (RT-6.43 step 5)
    assert mm(3) in [p.id for p in await after.p.port.channel_posts(WORK, since_ms=0)]


async def test_without_a_first_post_on_disk_the_copies_come_as_before(restarted: Any) -> None:
    """A mark an older version left, without `@first`, says nothing about what came before it: the copy comes."""
    me = await _had_before(restarted)
    marks = watermark.read(me)
    marks.pop(f"{watermark.FIRST}{WORK}")
    watermark._write(me, marks)
    after = await restarted(copy(4, SIBLINGS_BOT, "post 4"))
    assert await _after(after) == [mm(4)]


async def test_the_mattermost_lane_passes_the_had_copies_up_to_a_person_s_post(
        restarted: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 4: `copies_through` passes the copies had before the restart, never a person's post."""
    from choirbus import nats_port
    monkeypatch.setattr(nats_port, "COPY_SETTLE_SEC", 0)
    await _had_before(restarted)
    after = await restarted(copy(4, SIBLINGS_BOT, "post 4"), copy(5, SIBLINGS_BOT, "post 5"), _plain(7),
                            copy(6, SIBLINGS_BOT, "post 6") | {"create_at": copy(8)["create_at"]})
    assert await after.p.port.copies_through(WORK, 0) == after.history[1]["create_at"]


async def test_a_lane_that_starts_anew_forgets_its_first_post(start: Any) -> None:  # noqa: F811
    """watermark.restart: the consumer of a lane that came starts at its next post, nothing before it came."""
    me = "agent-7jdioaymoy77vybfzcvze3fc9"
    watermark.first(me, WORK, "n1:home:3", 1000)
    watermark.first(me, WORK, "n1:home:2", 900)  # kept once
    watermark.advance(me, f"{WORK}{watermark.NATS_LANE}", "n1:home:9", 2000)
    assert watermark.handed(me, WORK, "home") == (3, 9)
    assert watermark.handed(me, WORK, "other") is None
    watermark.restart(me, f"{WORK}{watermark.NATS_LANE}", 3000)
    assert watermark.handed(me, WORK, "home") is None
