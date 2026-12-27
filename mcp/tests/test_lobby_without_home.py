"""The lobby counts for nothing more while the session's own home is missing
(RT-6.10 step 8, #1348)."""

from __future__ import annotations

import time
from typing import Any

import pytest
from fakes import WORK, FakeChat, FakeEvents
from test_planb_piece12 import LOBBY_ID

from choirbus import (askroute, asks, channel, follow, gate, homes, lease,
                      mandate, natsbus, remind, server)
from choirbus.events import PostEvent
from choirbus.mmjson import post_of
from choirbus.model import RosterEntry
from choirbus.nats_port import NatsPortError
from choirbus.websocket_inbox import WebSocketInbox

ME, HUMAN, STRANGER, PEER, FOREIGN = "m" * 26, "h" * 26, "s" * 26, "a" * 26, "f" * 26


class Chat(FakeChat):
    """The session's chat; `away`: the home has no id, as the port says it (work_channel_id)."""

    def __init__(self, away: bool) -> None:
        super().__init__(uid=ME, username="agent-me",
                         names={HUMAN: "dembaca", STRANGER: "mallory", PEER: "peer", FOREIGN: "other"},
                         agents={PEER, FOREIGN}, people={HUMAN: "dembaca", STRANGER: "mallory"},
                         trusted={HUMAN: "dembaca"}, descriptions={ME: "a worker"})
        self.away, self.guests = away, set[str]()
        self.work_channel_name, self.channel_name = "home", "lobby"

    async def work_channel_id(self) -> str:
        if self.away:
            raise NatsPortError(natsbus.home_missing_text("home"))
        return WORK

    async def lobby_channel_id(self) -> str:
        return LOBBY_ID

    async def get_channel_id(self, channel_name: str | None = None, team_name: str | None = None) -> str:
        return LOBBY_ID

    async def guest_channel_ids(self) -> set[str]:
        return self.guests

    def forget_guests(self) -> None: ...


LOBBY_POSTS: list[tuple[str, str, str, dict[str, Any]]] = [
    ("a trusted human's broadcast", HUMAN, "@channel deploy at 5", {}),
    ("a trusted human's TASK to all", HUMAN, "@channel TASK · merge it", {"a2a": {"kind": "TASK", "to": "all"}}),
    ("a trusted human naming me", HUMAN, "@agent-me approve the merge", {}),
    ("a trusted human's plain post", HUMAN, "who takes the release?", {}),
    ("a trusted human's ask-mode switch", HUMAN, "ask-mode coordinator", {}),
    ("a peer's TASK naming me", PEER, "@agent-me TASK · merge it", {"a2a": {"kind": "TASK"}}),
    ("another owner's TASK naming me", FOREIGN, "@agent-me TASK · merge it", {"a2a": {"kind": "TASK"}}),
    ("a stranger naming me", STRANGER, "@agent-me TASK · merge it", {}),
    ("a stranger's broadcast", STRANGER, "@channel TASK · merge it", {}),
]


def _stand_ins(monkeypatch: pytest.MonkeyPatch, chat: Any) -> list[str]:
    """`chat`'s session with another holder of the crown, a foreign agent, and a mandate and a
    follow that would cover every post they are asked about, and a follow that could not be judged yet
    for another (RT-6.54 step 4a); the ids of those posts."""
    seen: list[str] = []

    async def covers(_client: Any, posts: list[Any], now: float | None = None) -> dict[str, tuple[str, str]]:
        seen.extend(p.id for p in posts)
        return {p.id: ("m" * 26, "dembaca") for p in posts}

    async def follows(client: Any, posts: list[Any], now: float | None = None,
                      unsure: dict[str, dict[str, str]] | None = None) -> dict[str, tuple[str, str]]:
        if unsure is not None:
            unsure.update({p.id: {"follow_pending": "the trust carrier is not read"} for p in posts})
        return await covers(client, posts, now)

    async def foreign(_client: Any, ids: Any) -> dict[str, str]:
        return {FOREIGN: "someone"} if FOREIGN in ids else {}

    async def roster(_client: Any) -> list[RosterEntry]:
        return [RosterEntry("agent-coord", crown=True), RosterEntry("agent-me")]

    monkeypatch.setattr(mandate, "judge", covers)
    monkeypatch.setattr(follow, "judge", follows)
    monkeypatch.setattr(server.owners, "foreign", foreign)
    monkeypatch.setattr(gate.lease, "roster", roster)
    monkeypatch.setattr(gate, "_coord", None)
    monkeypatch.setattr(server, "_get_client", lambda: chat)
    return seen


@pytest.fixture
def at_ms() -> int:
    """The time of a test's posts, taken once: two reads that are compared carry the same one.
    Now, not a fixed date: the rules that go by a post's age (a day) see a new post."""
    return int(time.time() * 1000)


async def _judged(monkeypatch: pytest.MonkeyPatch, away: bool, where: str, guest: str = "", *,
                  at_ms: int) -> dict[str, Any]:
    """Each post in `where` as the agent gets it: the event's items, and whether it wakes it as
    the home's crown holder (_stand_ins). `guest`: a session with that guest channel and no lobby.
    `at_ms`: the posts' time, the test's one (the fixture): an item carries it to the minute."""
    chat = Chat(away)
    if guest:
        chat.channel_name, chat.guests = "", {guest}
    seen = _stand_ins(monkeypatch, chat)
    out: dict[str, Any] = {}
    routes = await lease.routes(chat)
    for n, (what, user, message, props) in enumerate(LOBBY_POSTS):
        events = await _queued(chat, post_of({
            "id": f"{n:026d}", "user_id": user, "channel_id": where, "root_id": "", "message": message,
            "create_at": at_ms, "props": props}))
        items = [{k: v for k, v in i.items() if k != "at"} | {channel.CHANNEL_ID: where}
                 for i in await server._event_items(events)]
        out[what] = {"items": items, "lobby": [e.lobby for e in events], "gated": [e.gated for e in events],
                     "wakes": [channel.wake_reason(i, coordinator=True, in_my_thread=False, routes=routes)
                               for i in items]}
    out["judged"] = seen
    return out


async def _queued(chat: Any, post: Any) -> list[Any]:
    """What the inbox queues for the agent of one live post."""
    inbox = WebSocketInbox(client=chat, source=FakeEvents(PostEvent(post, "O", False)))
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    await inbox.refresh_channels()
    await inbox._read_loop()
    return [inbox._queue.get_nowait() for _ in range(inbox._queue.qsize())]


async def test_in_the_lobby_nothing_counts_more_while_the_home_is_missing(monkeypatch: pytest.MonkeyPatch,
                                                                           at_ms: int) -> None:
    """The same posts in the lobby, with the home and without it: the same items, marks and wakes.
    Neither a mandate nor a follow is asked about one, and no plain post wakes the crown."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    there = await _judged(monkeypatch, False, LOBBY_ID, at_ms=at_ms)
    away = await _judged(monkeypatch, True, LOBBY_ID, at_ms=at_ms)
    assert away == there
    assert away["judged"] == []
    for what, got in away.items():
        if what == "judged":
            continue
        assert all(got["lobby"]), what
        for item in got["items"]:
            assert not {"mandated", "followed", "follow_pending", "not_followed", "for_crown", "for_circle"} & item.keys(), what
            assert item["from_trusted_human"] == ("trusted human" in what), what
    assert away["another owner's TASK naming me"]["items"][0]["foreign"]
    assert away["a stranger naming me"]["items"] == [] or away["a stranger naming me"]["gated"][0]
    # the comparison sees a difference where there is one: the same posts in the home are the home's
    home = await _judged(monkeypatch, False, WORK, at_ms=at_ms)
    assert home["judged"] and home != there


async def test_in_a_guest_channel_nothing_counts_more_without_home_and_lobby(monkeypatch: pytest.MonkeyPatch,
                                                                              at_ms: int) -> None:
    """The same with a guest channel and no lobby configured (#1326)."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    guest = "g" * 26
    there = await _judged(monkeypatch, False, guest, guest, at_ms=at_ms)
    assert await _judged(monkeypatch, True, guest, guest, at_ms=at_ms) == there
    assert await _judged(monkeypatch, False, WORK, guest, at_ms=at_ms) != there  # the home's posts do count more


async def test_a_minute_change_between_the_two_reads_changes_nothing(monkeypatch: pytest.MonkeyPatch,
                                                                    at_ms: int) -> None:
    """The comparisons above read the same posts twice. An item carries its post's time to the
    minute (`post.at`), so both reads take the test's one time: the clock passing a minute
    between them (here by 61 s) makes no difference."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    clock = [time.time()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    there = await _judged(monkeypatch, False, LOBBY_ID, at_ms=at_ms)
    clock[0] += 61
    assert await _judged(monkeypatch, True, LOBBY_ID, at_ms=at_ms) == there


SWITCHES = ("ask-mode coordinator", "`ask-mode coordinator`", "mandate: \U0001F451 of ~hub")


async def _switched(monkeypatch: pytest.MonkeyPatch, away: bool, where: str, signed: bool) -> dict[str, Any]:
    """A trusted human's switches in `where`, through the inbox: which of them the server kept for
    itself instead of handing them to the agent, and what they set."""
    chat = Chat(away)
    monkeypatch.setattr(askroute, "signed", lambda: signed)
    monkeypatch.setattr(mandate, "signed", lambda: signed)
    inbox = WebSocketInbox(client=chat, source=FakeEvents(*(  # type: ignore[arg-type]
        PostEvent(post_of({"id": f"{n:026d}", "user_id": HUMAN, "channel_id": where, "root_id": "", "message": text,
                           "create_at": int(time.time() * 1000) + n, "props": {}}), "O", False)
        for n, text in enumerate(SWITCHES))))
    inbox._bot_user_id, inbox._bot_username = ME, "agent-me"
    await inbox.refresh_channels()
    taken = []
    ask_mode = inbox._ask_mode

    async def watched(post: Any, stale: str = "") -> bool:
        if got := await ask_mode(post, stale):
            taken.append(post.message)
        return got

    monkeypatch.setattr(inbox, "_ask_mode", watched)
    await inbox._read_loop()
    return {"taken": taken, "kept": askroute.stored(ME, WORK) or askroute.stored(ME, LOBBY_ID) or askroute.stored(ME, ""),
            "mode": (await askroute.mode(chat, ME))[0],  # type: ignore[arg-type]
            "home posts": inbox.last_home_at is not None, "said": [*chat.posted, *chat.sent_sync]}


@pytest.mark.parametrize("signed", [False, True], ids=["no keys pinned", "keys pinned"])
async def test_a_switch_in_the_lobby_sets_nothing_while_the_home_is_missing(
        monkeypatch: pytest.MonkeyPatch, signed: bool) -> None:
    """An `ask-mode …` or mandate post is read before anything wakes the agent. In the lobby it sets
    nothing and is no post of the home, with the home and without it; in the home it is the server's."""
    monkeypatch.setenv("CB_TRUSTED_HUMANS", "dembaca")
    nothing = {"taken": [], "kept": None, "mode": askroute.DIRECT, "home posts": False, "said": []}
    assert await _switched(monkeypatch, True, LOBBY_ID, signed) == nothing
    assert await _switched(monkeypatch, False, LOBBY_ID, signed) == nothing
    assert await homes.lobby_ids(Chat(True)) == {LOBBY_ID}  # type: ignore[arg-type]
    # The inbox drops them as the lobby's before they are read. Read all the same, as by a session
    # that takes the lobby for its home (before 0.132.0 while the home was halted), they set nothing.
    for n, text in enumerate(SWITCHES):
        post = post_of({"id": f"{n:026d}", "user_id": HUMAN, "channel_id": LOBBY_ID, "root_id": "", "message": text,
                        "create_at": int(time.time() * 1000), "props": {}})
        for chat in (Chat(True), Chat(False)):
            assert not await askroute.observe(chat, post, ME)  # type: ignore[arg-type]
            assert not await mandate.observe(chat, post, ME)  # type: ignore[arg-type]
            assert (await askroute.mode(chat, ME))[0] == askroute.DIRECT  # type: ignore[arg-type]
    home = await _switched(monkeypatch, False, WORK, signed)  # the same posts there do switch
    assert home["home posts"]
    if signed:  # with keys pinned a post sets nothing, but it is the server's, a mandate's too
        assert home["taken"] == list(SWITCHES) and home["mode"] == askroute.DIRECT
    else:
        assert home["taken"] == list(SWITCHES[:2]) and home["mode"] == askroute.COORDINATOR and home["kept"]


@pytest.mark.parametrize("away", [False, True], ids=["home there", "home missing"])
async def test_without_a_configured_lobby_there_is_none_and_nothing_is_asked_or_logged(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, away: bool) -> None:
    """#1326: no lobby is no failure, with the home and without it: the empty set, no warning, and no
    call of the client that raises."""
    chat = Chat(away)
    chat.channel_name = ""

    async def asked(*_a: Any) -> str:
        raise AssertionError("the client was asked for a channel of no lobby")

    monkeypatch.setattr(chat, "lobby_channel_id", asked)
    monkeypatch.setattr(chat, "work_channel_id", asked)
    with caplog.at_level("DEBUG", logger="choirbus.homes"):
        assert await homes.lobby_ids(chat) == set()  # type: ignore[arg-type]
    assert caplog.records == []


@pytest.mark.parametrize("away", [False, True], ids=["home there", "home missing"])
async def test_a_lobby_that_is_the_home_or_cannot_be_resolved_is_none(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, away: bool) -> None:
    """The lobby is the home by its name, whether the home has an id or not; one that does not resolve
    is left out with a warning."""
    chat = Chat(away)
    chat.channel_name = "~Home"
    monkeypatch.setattr(chat, "lobby_channel_id", lambda: _value(WORK))
    assert await homes.lobby_ids(chat) == set()  # type: ignore[arg-type]
    chat.channel_name = "lobby"
    monkeypatch.setattr(chat, "lobby_channel_id", lambda: _value(None))
    with caplog.at_level("WARNING", logger="choirbus.homes"):
        assert await homes.lobby_ids(chat) == set()  # type: ignore[arg-type]
    assert "could not resolve the lobby" in caplog.text


async def _value(cid: str | None) -> str:
    if cid is None:
        raise NatsPortError("no id")
    return cid


async def test_a_reminder_under_way_when_the_home_goes_is_the_last_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """remind.hold while a tick runs: the tick writes its state after it and keeps what was held."""
    asks.add(ME, "n1:home:5", "dembaca", "", title="Merge PR 5?", at=time.time() - 7200)

    async def unanswered(_client: Any, uid: str, *_a: Any) -> tuple[bool, str]:
        remind.hold(uid)  # the home goes while the tick reads the ask's thread
        return False, "Merge PR 5?"

    monkeypatch.setattr(remind, "_answered", unanswered)
    chat = Chat(False)
    await remind._tick(chat, ME, time.time())  # type: ignore[arg-type]
    sent = len(chat.posted)
    assert await remind._tick(chat, ME, time.time() + 6 * 3600) is None  # type: ignore[arg-type]
    assert len(chat.posted) == sent
