"""RT-6.63 step 4: a request that @-names the agent before the agent's own readable name is read (its attestation
is not read yet). It waits, at most 15 minutes, and then is asked about or shown held back, never passed as a post
that names nobody; an attestation that states no readable name has nothing to wait for."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import pytest
import test_foreign_unattested as unattested
from fakes import WORK
from test_foreign_unattested import LIFE, ME, SIBLING, STRANGER, Process, _set, _settled
from test_natsbus import FakeMsg, _reply

from choirbus import a2a, foreignhold, foreignnames, foreignrecord, foreignsweep, foreignview, hookapi, server, session_file, turnend
from choirbus.natsbus import DM_SINCE, Message, encode, encode_presence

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


def copy(n: int, user: str = STRANGERS_BOT, text: str = TASK) -> dict[str, Any]:
    """The bridge's copy of `n1:home:<n>` as its history answers it."""
    at = int(time.time() * 1000) - 60_000 + n
    prefix = a2a.user_prefix()
    return {"id": mm(n), "user_id": user, "channel_id": WORK, "root_id": "", "type": "", "message": text,
            "props": {f"{prefix}nats_id": f"n1:home:{n}", f"{prefix}shown_as": "x", "a2a": {"v": 1, "kind": "task"}},
            "create_at": at, "update_at": at, "edit_at": 0, "anchor": "", "bot": True}


@dataclass
class Host:
    """A session after its restart: what the inbox handed on, and what the agent reads."""

    p: Process
    history: list[dict[str, Any]]  # what the bridge answers
    heard: int = 0  # the NATS posts delivered so far
    off_page: set[str] = field(default_factory=set)  # of it, what only a thread's read shows
    posted: list[str] = field(default_factory=list)  # what the server answered in the channel by itself

    def events(self) -> list[Any]:
        return list(self.p.inbox._waiting())

    async def items(self) -> list[dict[str, Any]]:
        return [{**i, "_channel_id": WORK} for i in await server._event_items(self.events())]

    async def only(self) -> dict[str, Any]:
        [item] = await self.items()
        return item

    async def recent(self, post: str) -> str:
        """The post's text by list_recent, `raw` alike; "" where it is not listed."""
        lean, raw = [{q["id"]: q["message"] for q in json.loads(await server.list_recent("home", raw=r))}.get(post, "")
                     for r in (False, True)]
        assert lean == raw
        return lean

    async def wake(self) -> tuple[bool, str]:
        """GET /v1/wake."""
        now = time.time()
        got = (await hookapi.wake(self.p.inbox.client, {"since": str(int((now - 3600) * 1000)),
                                                        "until": str(int(now) + 600)}, {}))[1]
        return got["wake"], got["reason"]

    async def remembers(self, sender: str, seq: int, text: str, root: int | None = None) -> str:
        """A NATS post in this process's memory."""
        self.heard += 1
        await self.p.bus._handler("home")(FakeMsg(f"bus.ch.home.{sender}",
                                                  _reply(self.p.bus, "home", seq, self.heard, time.time() - 30),
                                                  encode(Message("post", text, root=root))))
        return f"n1:home:{seq}"


@pytest.fixture
def restarted(start: Callable[[], Process], asked: list[str],  # noqa: F811
              monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """A new process of a host with trusted humans and the history the bridge answers: `record` the levels' people,
    None for no record; `alias` False: this process has not read the agent's readable name."""
    monkeypatch.setenv("CB_OWNER", ME)
    monkeypatch.setenv("CB_TRUSTED_HUMANS", ME)

    async def last(*_a: Any) -> tuple[float, str, bool]:
        return time.time(), "HELLO", False
    monkeypatch.setattr(hookapi, "_last", last)
    monkeypatch.setattr(turnend, "listens", lambda *_a, **_kw: True)
    monkeypatch.setattr(session_file, "_alias", [])  # the readable name latched here stays out of other tests

    async def begin(*history: dict[str, Any], record: tuple[str, ...] | None = None, alias: bool = True,
                    attested: bool = True, down: str = "", sender: str = STRANGER, level: str = "approved") -> Host:
        p, now, records = start(), time.time(), ()
        if record is not None:
            await p.replayed(now)
            records = (await _set(level, people=record),)
            await p.end()
            p = start()
        await _replayed(p, now, records, attested)
        await _records(p, now, alias if attested else None)
        h = Host(p, list(history))
        _serve(h, monkeypatch)
        if down:
            await h.remembers(sender, 7, down)
        await p.inbox.ensure_connected()
        await _settled()
        return h
    return begin


async def _replayed(p: Process, now: float, records: tuple[bytes, ...], attested: bool) -> None:
    """Process.replayed; `attested` False: without this session's own attestation, which comes later."""
    if attested:
        return await p.replayed(now, *records)
    own = p.attested

    async def others(at: float, agent: str = "", owner: str = ME) -> None:
        if agent:
            await own(at, agent, owner)
    p.attested = others  # type: ignore[method-assign]
    try:
        await p.replayed(now, *records)
    finally:
        p.attested = own  # type: ignore[method-assign]


async def _own_record(p: Process, now: float, alias: bool = True) -> None:
    """The login service's attestation of this session, which alone states its readable name (NatsPort.own_alias)."""
    iat = int(now)
    await p.presence(f"{ME}.{p.me}", encode_presence("online"), now)  # the presence that backs the record's home
    await p.presence(f"attest.{p.me}.v1", {
        "v": 1, "agent": p.me, "home": "home", "owner": {"anchor": ME, "name": ME}, "cut": False, "iat": iat,
        "trusted": [{"anchor": ME, "name": ME}], "exp": iat + LIFE} | ({"alias": ALIAS} if alias else {}), now)


async def _records(p: Process, now: float, alias: bool | None) -> None:
    """The login service's record of this session (`alias` None: not yet) and the bridge's of its bots."""
    iat = int(now)
    if alias is not None:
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


# --- the request -------------------------------------------------------------------------------------------------

ORIGINAL = f"@{ALIAS} {SECRET}"
UNREAD = {"attested": False}
WAYS = [("original", "backfill"), ("original", "live"), ("copy", "backfill")]
ways = pytest.mark.parametrize("at", WAYS, ids=[f"{w}-{h}" for w, h in WAYS])  # what came, and which way


@pytest.fixture(autouse=True)
def fresh_term(start: Callable[[], Process], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """No retry timer: the sweep these tests call is the one that judges again."""
    monkeypatch.setattr(foreignsweep, "RETRY_SEC", 60.0)
    foreignnames._UNREAD.clear()
    foreignsweep._SWEEPING.clear()


async def _comes(restarted: Any, at: tuple[str, str], **kw: Any) -> Host:
    """A post that @-names the agent, new to this host, at the level "People I approve" with nobody approved: the
    original or its copy, by the backfill or live (`at`). `text` and `sender` of the post; the rest is `restarted`'s."""
    (what, way), text, sender = at, kw.pop("text", ORIGINAL), kw.pop("sender", STRANGER)
    bot = BOTS[sender]
    history = [copy(7, bot, text.replace("@", "@\u200b"))] if what == "copy" else []
    if way == "backfill":
        return await restarted(*history, record=(), down=text if what == "original" else "", sender=sender, **kw)
    h = await restarted(record=(), **kw)
    await h.remembers(sender, 7, text)
    await _settled()
    return h


async def _judged_again(h: Host, *, names_read: bool) -> None:
    if names_read:
        await _own_record(h.p, time.time())
        await _settled()
    for _ in range(2):  # the sweep twice: nothing is delivered or asked a second time
        await h.p.inbox._foreign.sweep()
        await _settled()


def _pid(what: str) -> str:
    return "n1:home:7" if what == "original" else mm(7)


@ways
async def test_the_request_waits_while_the_readable_name_is_unread(
        restarted: Any, asked: list[str], at: tuple[str, str]) -> None:  # noqa: F811
    h = await _comes(restarted, at, **UNREAD)
    assert not [i for i in await h.items() if SECRET in i["post"]["message"]]
    assert SECRET not in await h.recent(_pid(at[0])) and asked == []


@ways
async def test_the_waiting_request_is_judged_once_the_name_is_read(
        restarted: Any, asked: list[str], at: tuple[str, str]) -> None:  # noqa: F811
    """The original is held and asked about, once; the copy is skipped and reads as held back."""
    h = await _comes(restarted, at, **UNREAD)
    await _judged_again(h, names_read=True)
    items = await h.items()
    assert not [i for i in items if SECRET in i["post"]["message"] or i.get("request_ok")]
    assert SECRET not in await h.recent(_pid(at[0]))
    if at[0] == "original":
        assert [i["held_back"] for i in items] == [True] and len(asked) == 1
    else:
        await _skipped(h, items, asked)


async def _skipped(h: Host, items: list[dict[str, Any]], asked: list[str]) -> None:
    """The copy: nothing queued or asked, held back on a read, nothing left waiting."""
    assert items == [] and asked == [] and (await h.recent(mm(7))).startswith("held back")
    assert not [e for e in foreignhold.held_for(h.p.me).values() if e.later]


@ways
async def test_the_wait_ends_with_the_term_of_the_setting_in_doubt(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
        at: tuple[str, str]) -> None:
    """The attestation stays unread past the 15 minutes: as for a post that names the agent by its NATS name
    (RT-6.63 step 4), the setting in doubt ends as today's rule. Delivered once, nothing is dropped."""
    h = await _comes(restarted, at, **UNREAD)
    monkeypatch.setattr(foreignrecord, "WAIT_SEC", 0)
    with caplog.at_level("INFO", logger="choirbus.foreigngate"):
        await _judged_again(h, names_read=False)
    [item] = await h.items()
    assert SECRET in item["post"]["message"] and item["foreign"]
    assert "waited and goes on by today's rule" in caplog.text


async def test_a_nobody_read_here_holds_back_past_the_term(
        restarted: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    """A running process that read "Nobody" and then lost its attestation: no limit, never delivered."""
    h = await restarted(record=(), level="nobody")
    assert (await foreignrecord.current()).level == "nobody"
    h.p.bus._attest.pop(h.p.me)
    await h.remembers(STRANGER, 7, ORIGINAL)
    await _settled()
    monkeypatch.setattr(foreignrecord, "WAIT_SEC", 0)
    await _judged_again(h, names_read=False)
    assert not [i for i in await h.items() if SECRET in i["post"]["message"]] and asked == []
    assert (await h.recent("n1:home:7")).startswith("held back")


@ways
async def test_without_a_readable_name_nothing_waits(
        restarted: Any, asked: list[str], at: tuple[str, str]) -> None:  # noqa: F811
    """An attestation that was read and states no readable name is not told apart from an agent that has none, so
    nothing waits for one: the post names nobody here and goes on as today."""
    h = await _comes(restarted, at, alias=False)
    [item] = await h.items()
    assert item["kind"] == "watched_channel" and SECRET in item["post"]["message"] and asked == []
    assert foreignhold.held_for(h.p.me) == {} and foreignnames._UNREAD == {}


@pytest.mark.parametrize("way", ["backfill", "live"])
async def test_a_waiting_post_that_names_another_is_delivered_once(
        restarted: Any, asked: list[str], way: str) -> None:  # noqa: F811
    h = await _comes(restarted, ("original", way), text=f"@somebody-else-0000 {SECRET}", **UNREAD)
    assert h.events() == []
    await _judged_again(h, names_read=True)
    assert [SECRET in i["post"]["message"] for i in await h.items()] == [True]
    assert asked == []


@pytest.mark.parametrize("way", ["backfill", "live"])
async def test_an_own_agent_s_post_does_not_wait(restarted: Any, asked: list[str], way: str) -> None:  # noqa: F811
    """The owner's key list and the circles read, only the readable name not: none of another circle, no wait."""
    h = await _comes(restarted, ("original", way), sender=SIBLING, alias=False)
    assert [SECRET in i["post"]["message"] for i in await h.items()] == [True] and asked == []


@pytest.mark.parametrize("way", ["backfill", "live"])
async def test_an_own_agent_s_post_waits_while_the_attestation_is_unread(
        restarted: Any, asked: list[str], way: str) -> None:  # noqa: F811
    """No agent is known to be of the owner's circle then: the post waits, and arrives once, with no ask."""
    h = await _comes(restarted, ("original", way), text=f"@somebody-else-0000 {SECRET}", sender=SIBLING, **UNREAD)
    assert h.events() == []
    await _judged_again(h, names_read=True)
    assert [SECRET in i["post"]["message"] for i in await h.items()] == [True]
    assert asked == []


@pytest.mark.parametrize("attested", [True, False], ids=["read", "unread"])
async def test_a_dm_of_an_agent_outside_the_home_is_asked_about_once(
        restarted: Any, asked: list[str], attested: bool) -> None:  # noqa: F811
    """A DM names the agent by its nature: no name is waited for. Its own attestation unread, it waits as any
    addressed post does (the owner is not read), then is asked about."""
    h = await restarted(record=(), attested=attested)
    await h.p.bus._handler(DM_SINCE)(FakeMsg(
        f"bus.dm.{h.p.me}.{STRANGER}", _reply(h.p.bus, DM_SINCE, 3, 1, time.time() - 30),
        encode(Message("post", SECRET))))
    await _settled()
    await _judged_again(h, names_read=not attested)
    items = await h.items()
    assert [(i["kind"], i["held_back"]) for i in items] == [("dm", True)] and len(asked) == 1
