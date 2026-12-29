"""RT-6.36 step 4, RT-6.11 step 7: the bridge's copy of the session's own ask after the session returned. Of an ask that
is answered or closed it does not come again; of one still open it comes once, whatever comes first at the return, the
ask itself over NATS or the bridge's history."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import pytest
from fakes import WORK
from test_copy_after_restart import (  # noqa: F401 — the fixtures of `restarted`
    ASK,
    BRIDGE_BOT,
    MY_BOT,
    SIBLINGS_BOT,
    STRANGERS_BOT,
    Host,
    _collected,
    _plain,
    asked,
    copy,
    mm,
    restarted,
    start,
)
from test_foreign_unattested import ME, SIBLING, _settled
from test_leave_rejoin_live import HOME
from test_lost_posts import _person
from test_missing_post_restart import Home, home, rig  # noqa: F401 — the fixtures

from choirbus import asks, backlog, identity, mmjson, nats_port, server, stats, watermark

NEW = "PERSON one more thing"
LANE = f"{WORK}{watermark.NATS_LANE}"


# --- each process a real one, nats-server and the consumers real --------------------------------------------------

async def _asks(home: Home) -> tuple[Any, int]:  # noqa: F811
    """A session that asked dembaca, and the ask's place; its copy is in the bridge's history."""
    await home.bob.post(HOME, "before the session")  # so the ask is not the stream's first post, which no start can lie before
    one = await home.session()
    await one("start")
    await one("poll", sec=0.2)
    seq: int = (await one("ask", need=ASK))["seq"]
    home.mirror("alice", seq, ASK)
    return one, seq


async def _writes(home: Home, seq: int, text: str) -> None:  # noqa: F811
    """dembaca writes in the ask's thread, under its copy: over NATS and in the bridge's history."""
    root = f"mm{seq:d}".ljust(26, "x")
    mm = "w" * 26
    home.rows.append({"id": mm, "user_id": "h" * 26, "channel_id": WORK, "root_id": root, "type": "", "message": text,
                      "props": {}, "create_at": int(time.time() * 1000), "update_at": 0, "edit_at": 0,
                      "anchor": "dembaca", "bot": False})
    await _person(home.rig, HOME, {"kind": "post", "mm": mm, "text": text, "root": seq, "mm_root": root})


@pytest.mark.parametrize("closed", [False, True], ids=["answered", "answered and closed"])
async def test_the_copy_of_an_answered_ask_does_not_come_again(home: Home, closed: bool) -> None:  # noqa: F811
    one, seq = await _asks(home)
    await _person(home.rig, HOME, {"kind": "reaction", "mm": home.rows[-1]["id"], "emoji": "+1", "ref": seq})
    assert (await one("answer"))["answers"] == ["yes"]
    if closed:
        await one("resolve", seq=seq)
    await one("quit")
    await _writes(home, seq, NEW)
    two = await home.session()
    await two("start")
    got = (await two("poll", sec=15, text=NEW))["events"] + (await two("poll", sec=1.5))["events"]
    assert [e["id"] for e in got] == ["w" * 26], await two("marks")
    await two("quit")


# --- one process after the return, the order set by the test ------------------------------------------------------

@pytest.fixture
def returned(restarted: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """A session that returned, nothing collected yet and no inbox open: what the earlier process left is the session's
    ask 3, `state` open, answered, closed or unread, and the first post of the lane, `first`; `mark` the lane's read
    mark, 0 for none."""
    async def begin(*history: dict[str, Any], state: str = "open", first: int = 3, mark: int = 0) -> Host:
        h = await restarted(opens=False)
        me = h.p.me
        monkeypatch.setattr(stats, "bot_id", lambda: me)
        h.p.port.ask_source = server._open_asks  # as server.py wires it (RT-6.43 step 5)
        if state != "closed":
            asks.add(me, "n1:home:3", ME, title="may I deploy?")
        if state == "answered":
            assert asks.answered(me, "n1:home:3")
        if state == "unread":
            asks._path(me).chmod(0)
        if first:
            watermark.first(me, WORK, f"n1:home:{first}", 1000)
        if mark:
            watermark.advance(me, LANE, f"n1:home:{mark}", 2000)
        assert identity.key_now(h.p.port) == me
        h.history[:] = history
        return h
    return begin


async def _again(h: Host) -> list[str]:
    """What the agent gets, and once more after the history was read again."""
    got = await _collected(h)
    await h.p.inbox._backfill()
    await _settled()
    return got + await _collected(h)


async def _open(h: Host) -> None:
    await h.p.inbox.ensure_connected()
    await _settled()


ORDERS = ["the history", "the ask", "a later post"]
every_order = pytest.mark.parametrize("before", ORDERS, ids=[f"{o} first" for o in ORDERS])
not_root = pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
every_mark = pytest.mark.parametrize("mark", [0, 6], ids=["no mark", "a mark"])


async def _comes(h: Host, before: str) -> list[str]:
    if before == "the ask":
        await h.remembers(h.p.me, 3, ASK)
    if before != "the history":
        await h.remembers(SIBLING, 8, "later")
    await _open(h)
    got = await _again(h)
    if before == "the history":
        await h.remembers(h.p.me, 3, ASK)
        await h.remembers(SIBLING, 8, "later")
        await _settled()
        got += await _again(h)
    return sorted(got)


@every_mark
@every_order
async def test_the_copy_of_an_open_ask_comes_once_in_any_order(returned: Any, before: str, mark: int) -> None:
    h = await returned(copy(3, MY_BOT, ASK), _plain(7), mark=mark)
    assert await _comes(h, before) == [mm(3), mm(7), "n1:home:8"]


@every_mark
@every_order
@pytest.mark.parametrize("state", ["answered", "closed"])
async def test_the_copy_of_an_ask_that_waits_no_more_does_not_come(
        returned: Any, state: str, before: str, mark: int) -> None:
    h = await returned(copy(3, MY_BOT, ASK), _plain(7), state=state, mark=mark)
    assert await _comes(h, before) == [mm(7), "n1:home:8"]


async def test_the_copy_comes_once_over_two_returns(returned: Any) -> None:
    """The process that was handed it and ended leaves nothing of it to the next one."""
    rows = [copy(3, MY_BOT, ASK), _plain(7)]
    h = await returned(*rows)
    await h.remembers(h.p.me, 3, ASK)
    await _open(h)
    assert await _again(h) == [mm(3), mm(7)]
    await h.p.end()
    after = await returned(*rows)
    await _open(after)
    assert await _again(after) == []


@pytest.mark.parametrize("state, passes", [("answered", True), ("closed", True), ("open", False)])
async def test_the_read_mark_passes_the_copy_of_an_ask_that_waits_no_more(
        returned: Any, monkeypatch: pytest.MonkeyPatch, state: str, passes: bool) -> None:
    monkeypatch.setattr(nats_port, "COPY_SETTLE_SEC", 0)
    h = await returned(copy(3, MY_BOT, ASK), _plain(7), state=state)
    assert await h.p.port.copies_through(WORK, 0) == (h.history[0]["create_at"] if passes else 0)


@every_mark
@pytest.mark.parametrize("before", ORDERS[:2], ids=[f"{o} first" for o in ORDERS[:2]])
@not_root
async def test_where_the_asks_cannot_be_read_the_copy_comes(returned: Any, before: str, mark: int) -> None:
    h = await returned(copy(3, MY_BOT, ASK), state="unread", mark=mark)
    assert not asks.readable(h.p.me) and server._open_asks() == []
    if before == "the ask":
        await h.remembers(h.p.me, 3, ASK)
    await _open(h)
    assert await _collected(h) == [mm(3)]


@pytest.mark.parametrize("why", [pytest.param("unread", marks=not_root), "no name"])
@pytest.mark.parametrize("user", [SIBLINGS_BOT, STRANGERS_BOT], ids=["an own agent's bot", "a stranger's agent's bot"])
async def test_the_doubt_is_about_the_session_s_own_copies_alone(
        returned: Any, monkeypatch: pytest.MonkeyPatch, user: str, why: str) -> None:
    """What another agent posted and the marks cover is had, whatever the asks file holds."""
    h = await returned(copy(4, user, "TASK done long ago"), copy(5, MY_BOT, ASK), state="unread" if why == "unread" else "open", mark=6)
    if why == "no name":
        h.p.port.asks_known = backlog.AsksKnown()
    await _open(h)
    assert await _collected(h) == [mm(5)]


async def test_a_session_that_lost_its_name_does_not_know_its_asks(returned: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The asks are read under the name `server._open_asks` goes by: without one it has none, open or not."""
    h = await returned(copy(3, MY_BOT, ASK))
    h.p.port.asks_known = backlog.AsksKnown()
    h.p.port.asks_known.set()
    assert h.p.port._open_ask("home", 3) is True
    monkeypatch.setattr(stats, "bot_id", lambda: "")
    assert server._open_asks() == [] and h.p.port._open_ask("home", 3) is None
    await _open(h)
    assert await _collected(h) == [mm(3)]


@not_root
async def test_nothing_is_approved_by_asks_that_cannot_be_read(returned: Any) -> None:
    h = await returned(state="unread")
    assert h.p.port._open_ask("home", 3) is None and not h.p.port._own_open_ask("home", 3)
    assert not await h.p.port._bridge_author("home", 3, MY_BOT)


@pytest.mark.parametrize("state, comes", [("open", [mm(3)]), ("closed", [])], ids=["open", "closed"])
async def test_until_the_session_has_its_name_nobody_knows_its_asks(
        returned: Any, monkeypatch: pytest.MonkeyPatch, state: str, comes: list[str]) -> None:
    """The copy comes meanwhile; with the name the asks are read (server._settle_name)."""
    h = await returned(copy(3, MY_BOT, ASK), state=state)
    port, me = h.p.port, h.p.me
    port.asks_known = backlog.AsksKnown()  # as the server starts it
    monkeypatch.setattr(stats, "bot_id", lambda: "")
    missing = port._missing("home")
    post = mmjson.post_of(h.history[0])
    assert await port._own_had(post, "home", missing) is False
    monkeypatch.setattr(stats, "bot_id", lambda: me)
    monkeypatch.setattr(identity, "settle", lambda _client: None)
    server._settle_name(None, port)
    assert port._open_ask("home", 3) is (state == "open")
    await _open(h)
    assert await _collected(h) == comes


@pytest.mark.parametrize("user", [SIBLINGS_BOT, BRIDGE_BOT], ids=["an own agent's bot", "a bot no record names"])
async def test_a_copy_by_another_author_comes(returned: Any, user: str) -> None:
    """The text and the props are those of the own ask's copy; the account that posted it is not the session's bot."""
    h = await returned(copy(3, user, ASK), state="closed")
    await _open(h)
    assert await _collected(h) == [mm(3)]


async def test_a_person_s_post_with_the_props_of_the_copy_comes(returned: Any) -> None:
    h = await returned(_plain(3, ASK) | {"props": copy(3)["props"]}, state="closed")
    await _open(h)
    assert await _collected(h) == [mm(3)]


@pytest.mark.parametrize("first", [0, 4], ids=["no first post on disk", "before the first post"])
async def test_an_own_copy_the_marks_do_not_cover_comes(returned: Any, first: int) -> None:
    h = await returned(copy(3, MY_BOT, ASK), state="closed", first=first)
    await _open(h)
    assert await _collected(h) == [mm(3)]


async def test_an_own_copy_of_a_post_that_may_be_missing_comes(returned: Any) -> None:
    h = await returned(copy(3, MY_BOT, ASK), state="closed", first=2)
    watermark.gap(h.p.me, "home", [(2, 6)], int(time.time() * 1000))
    await _open(h)
    assert await _collected(h) == [mm(3)]


async def test_the_copy_of_an_open_ask_stays_away_from_the_process_that_sent_it(returned: Any) -> None:
    """Its own post came back to it over NATS: a later read of the history hands it nothing of that."""
    h = await returned()
    port, nonce = h.p.port, "0" * 16
    port._echoes[nonce] = (HOME, asyncio.get_running_loop().create_future())
    await h.remembers(h.p.me, 3, ASK, props={f"{port._s.props_prefix}{nats_port._NONCE}": nonce})
    assert port._echoes[nonce][1].done()
    await h.remembers(SIBLING, 8, "later")
    await _open(h)
    h.history[:] = [copy(3, MY_BOT, ASK), _plain(7)]
    assert sorted(await _again(h)) == [mm(7), "n1:home:8"]


async def test_the_copy_of_an_ask_this_process_sent_does_not_come(home: Home) -> None:  # noqa: F811
    """The agent that asked needs no word of its open ask, also where the history is read after a new connection."""
    one, seq = await _asks(home)
    await one("drop")
    await one("go")
    await _writes(home, seq, NEW)
    got = (await one("poll", sec=15, text=NEW))["events"] + (await one("poll", sec=1.0))["events"]
    assert [e["id"] for e in got] == ["w" * 26]
    assert all(ASK not in p for p in (await one("state"))["since"] if "@\u200b" in p)
    await one("quit")
