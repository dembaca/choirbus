"""A session's arrival without its own word: the auto-HELLO (RT-6.14 step 12) and the guest
lines `joined as guest` / `left` (RT-6.22 step 9)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fakes import FakeChat

from choirbus import a2a, arrival, compose, lease, server


def _chat(guests: set[str] = frozenset()) -> FakeChat:  # type: ignore[assignment]
    c = FakeChat(uid="b" * 26, username="agent-me", trusted={"h" * 26: "dembaca"},
                 channel="agents", post_id="p1")
    c.guests = set(guests)
    return c


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> Any:
    arrival.reset()
    lease.set_left(False)
    for v in ("CB_RESPONSIBLE_HUMAN", "CB_AGENT_KIND"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setattr(server.lease, "crown_held", lambda uid: False)
    monkeypatch.setattr(server, "_hello", server.hellocard.CARD)
    monkeypatch.setattr(server, "_announce_called", False)
    monkeypatch.setattr(server, "_auto_hello_done", False)
    server.hellocard.CARD.clear()
    yield
    arrival.reset()
    lease.set_left(False)
    server.hellocard.CARD.clear()


def test_a_guest_line_is_the_servers_own_quiet_and_fyi() -> None:
    """RT-6.22 step 9: the line wakes nobody, enters no digest and is not the agent's post (it
    neither undoes a sign-off nor counts as activity)."""
    note = a2a.annotate(kind=a2a.GUEST_LINE)
    assert note is not None and note["kind"] == a2a.GUEST_LINE and note["intent"] == a2a.FYI
    assert a2a.GUEST_LINE in a2a.QUIET and a2a.GUEST_LINE in a2a.SERVER_OWN


async def test_joined_once_in_each_guest_then_left_in_each_and_again_after_a_rejoin() -> None:
    """RT-6.22 step 9: `joined as guest` once per guest channel while the bus is up, `left` in
    each of them at the leave, and `joined as guest` again after a rejoin. Never in the home."""
    c = _chat({"g1", "g2"})
    assert await arrival.guests_joined(c, "agents") == ["g1", "g2"]
    assert await arrival.guests_joined(c, "agents") == []  # told already
    joined = [(p["channel_id"], p["message"]) for p in c.posted]
    assert joined == [("g1", "joined as guest · home ~agents"), ("g2", "joined as guest · home ~agents")]
    assert all(p["props"]["a2a"]["kind"] == a2a.GUEST_LINE and p["props"]["a2a"]["home"] == "agents"
               for p in c.posted)
    c.posted.clear()
    assert await arrival.guests_left(c, "agents", 1.0) == 2
    assert sorted((p["channel_id"], p["message"]) for p in c.posted) == [("g1", "left"), ("g2", "left")]
    c.posted.clear()
    assert await arrival.guests_left(c, "agents", 1.0) == 0 and c.posted == []
    assert await arrival.guests_joined(c, "agents") == ["g1", "g2"]


async def test_a_failed_joined_line_gets_no_left_line() -> None:
    """RT-6.22 step 9: a channel whose `joined as guest` did not go out is not told `left`."""
    c = _chat({"g1", "g2"})
    sent = c.post

    async def post(message: str, **kw: Any) -> Any:
        if kw.get("channel_id") == "g1":
            raise RuntimeError("refused")
        return await sent(message, **kw)

    c.post = post  # type: ignore[method-assign]
    assert await arrival.guests_joined(c, "agents") == ["g2"]
    c.post = sent  # type: ignore[method-assign]
    c.posted.clear()
    await arrival.guests_left(c, "agents", 1.0)
    assert [p["channel_id"] for p in c.posted] == ["g2"]


async def test_the_left_lines_never_hold_the_exit_longer_than_their_time() -> None:
    """RT-6.22 step 9: the `left` lines share the BYE's time at the exit; a hanging post is cut off."""
    c = _chat({"g1"})
    await arrival.guests_joined(c, "agents")

    async def hang(message: str, **kw: Any) -> Any:
        await asyncio.sleep(30)

    c.post = hang  # type: ignore[method-assign]
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    assert await arrival.guests_left(c, "agents", 0.05) == 0
    assert loop.time() - t0 < 1.0


async def test_the_leave_says_left_before_the_bus_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.22 step 9 with RT-6.59 step 2: `/choirbus:leave` posts `left` while the bus still runs."""
    c = _chat({"g1"})
    await arrival.guests_joined(c, "agents")
    c.posted.clear()
    order: list[str] = []

    async def stop(client: object) -> None:
        order.append("stop:" + ",".join(p["message"] for p in c.posted))

    monkeypatch.setattr(server, "_client", c)
    monkeypatch.setattr(server, "_arrival_task", None)
    monkeypatch.setattr(compose, "stop_nats", stop)
    await server._leave_bus()
    assert order == ["stop:left"]


async def test_an_agent_that_did_not_announce_gets_a_pending_hello(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.14 step 12: after the wait, a HELLO in announce's format with the task `pending`, the
    harness and the reported model, and the owner as announce states it; a later announce replies
    in that thread (#688)."""
    c = _chat()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    monkeypatch.setattr(server.stats, "_client_name", "claude-code")
    monkeypatch.setenv("CB_RESPONSIBLE_HUMAN", "dembaca")
    server.hellocard.CARD["model"] = "Opus 5.5"
    record: dict[str, str] = {}
    monkeypatch.setattr(server.ownpost, "read", lambda uid: record)
    assert await server._auto_hello(c, delay=0) == "posted"
    (hello,) = c.posted
    lines = hello["message"].splitlines()
    assert hello["root_id"] is None and lines[0] == "`HELLO` · **pending**"
    assert lines[2].endswith("· claude-code · Opus 5.5 · member")
    assert lines[3].startswith("for dembaca · trusts dembaca")
    assert hello["props"]["agent_card"]["description"].startswith("pending")
    record.update(HELLO="hello-root", CHANNEL=await c.work_channel_id())
    await server.announce(project="bus", task="the real task", model="Claude Code · Opus 5.5",
                          capabilities="python")
    assert c.posted[1]["root_id"] == "hello-root"
    assert "task: pending → the real task" in c.posted[1]["message"]


async def test_no_auto_hello_after_an_announce_or_off_the_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.14 step 12: none where the session's record holds a HELLO in this home (its own
    announce, or a restarted server of the same session), none after a leave."""
    c = _chat()
    record = {"HELLO": "hello-root", "CHANNEL": await c.work_channel_id()}
    monkeypatch.setattr(server.ownpost, "read", lambda uid: record)
    assert await server._auto_hello(c, delay=0) == "announced"
    record["CHANNEL"] = "another-home"
    lease.set_left(True)
    assert await server._auto_hello(c, delay=0) == "off the bus"
    assert c.posted == []


def _recording(c: FakeChat, record: dict[str, str], home: str) -> None:
    """The own post's record as compose.Remembered keeps it: a root HELLO in the home."""
    sent = c.post

    async def post(message: str, **kw: Any) -> Any:
        await asyncio.sleep(0.01)  # the post's round trip, where the other side may come in
        got = await sent(message, **kw)
        if kw.get("root_id") is None and "HELLO" in message.split("\n")[0]:
            record.update(HELLO=f"root-{len(c.posted)}", CHANNEL=home)
        return got

    c.post = post  # type: ignore[method-assign]


@pytest.mark.parametrize("auto_first", [True, False])
async def test_an_announce_and_the_auto_hello_at_once_make_one_root(
        monkeypatch: pytest.MonkeyPatch, auto_first: bool) -> None:
    """RT-6.14 step 12 with #688 (the review of #1241): whichever comes first, one root HELLO; an
    announce that starts while the auto-HELLO posts replies in its thread, and an auto-HELLO that
    wakes after an announce started posts none."""
    c = _chat()
    monkeypatch.setattr(server, "_get_client", lambda: c)
    record: dict[str, str] = {}
    monkeypatch.setattr(server.ownpost, "read", lambda uid: record)
    _recording(c, record, await c.work_channel_id())
    def agent() -> Any:
        return server.announce(project="bus", task="the task", model="Opus 5.5", capabilities="python")

    if auto_first:  # the announce comes while the auto-HELLO's post is on its way
        auto = asyncio.create_task(server._auto_hello(c, delay=0))
        await asyncio.sleep(0.005)
        assert server._hello_lock().locked()
        await agent()
        assert await auto == "posted"
        assert c.posted[1]["root_id"] == "root-1"
    else:  # the auto-HELLO wakes while the announce is on its way
        outcomes = await asyncio.gather(agent(), server._auto_hello(c, delay=0))
        assert outcomes[1] == "announced" and len(c.posted) == 1
    assert len([p for p in c.posted if p["root_id"] is None]) == 1


async def test_a_bus_gap_at_the_moment_leaves_the_auto_hello_to_the_next_start(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.14 step 12 (the review of #1241): off the bus when the wait runs out, the auto-HELLO
    is not given up: the next start of the bus waits again."""
    c = _chat()
    outcomes = iter(["off the bus", "posted"])

    async def auto(client: Any, delay: float = 0) -> str:
        return next(outcomes)

    monkeypatch.setattr(server, "_auto_hello", auto)
    monkeypatch.setattr(server, "_bus_up", lambda client, timeout=0: asyncio.sleep(0, True))
    await server._arrival(c)
    assert server._auto_hello_done is False
    await server._arrival(c)
    assert server._auto_hello_done is True
