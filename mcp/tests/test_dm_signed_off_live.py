"""RT-6.36 step 7 (#1640), against a real nats-server (CB_TEST_NATS=1; the `rig` of test_natsbus.py): a DM to an
agent that signed off is kept by the server and delivered once, marked `replayed`, when the same session returns.

Run: CB_TEST_NATS=1 CB_NATS_SERVER=<path to nats-server 2.15.3> uv run --directory mcp pytest -q tests/test_dm_signed_off_live.py
(the server is started through bus_testrig.natsproc.popen, on 127.0.0.1, and ends with the test).
"""

from __future__ import annotations

import asyncio

from test_natsbus import Rig, _api, _login_service, until
from test_nats_port import _agent
from fakes import WORK
from test_planb_piece1 import _record

from choirbus import identity
from choirbus.events import PostEvent
from choirbus.nats_port import NatsEvents, NatsPort, _since_from_read_mark
from choirbus.natsbus import NatsSettings


async def _posts(events: NatsEvents, wait: float) -> list[PostEvent]:
    """The posts the inbox gets within `wait` seconds."""
    assert events._queue is not None
    got: list[PostEvent] = []
    end = asyncio.get_running_loop().time() + wait
    while (left := end - asyncio.get_running_loop().time()) > 0:
        try:
            item = await asyncio.wait_for(events._queue.get(), left)
        except asyncio.TimeoutError:
            break
        if isinstance(item, PostEvent):
            got.append(item)
    return got


async def test_a_dm_to_a_signed_off_agent_waits_and_comes_once_when_the_same_session_returns(rig: Rig) -> None:
    (alice, _), (bob, _) = await _agent(rig, "alice"), await _agent(rig, "bob")
    bob_name = rig.names["bob"]
    try:
        # bob's session signs off: the bye is its presence, the DM consumer stays on the server
        await bob.stop()
        await until(lambda: alice.named_signed_off(bob_name) == bob_name, timeout=10, what="bob signed off")
        assert alice.dm_unreachable(bob_name) == ""
        sent = await alice.dm(bob_name, "`PING` · are you there")
        assert sent == bob_name
        assert (await alice.dm_away_note(bob_name)).startswith("signed off since ")
        # the same session comes back: the same credential, the same name, a new process (born after the DM was
        # written: `replayed` compares the DM's time with the process's birth, so a tick apart is not enough)
        await asyncio.sleep(0.05)
        bob2 = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                        bus_options={"heartbeat_sec": 0.2})
        await _login_service(rig.admin, bob_name, ["home"], {})
        await _record(rig, "bob", {"home": WORK})
        events = NatsEvents(bob2)
        await events.open()
        try:
            await bob2.start(rig.logins["bob"], owner="bob")
            got = await _posts(events, 3.0)
        finally:
            await events.close()
            await bob2.stop()
        assert [(p.post.message, p.replayed) for p in got] == [("`PING` · are you there", True)]
    finally:
        await alice.stop()


async def test_a_session_that_never_had_a_dm_still_reads_the_one_that_waited_after_the_login_service_removed_its_consumer(
        rig: Rig) -> None:
    """Models the login service's sign-off (WatchByes -> RemoveBefore): at the bye it DELETES every consumer of the
    agent, `<agent>_dm` too, and the next login makes it anew from the hello's `@dm` start (restart.go startOf/start,
    by BUS stream sequence). The agent got a channel post earlier but never a DM, so only the `@dm` mark set at that
    post (#1640) gives the new consumer a start; without it the DM that waited would never be delivered."""
    (alice, _), (bob, _) = await _agent(rig, "alice"), await _agent(rig, "bob")
    bob_name, me = rig.names["bob"], identity.key_now(bob)
    try:
        await alice.post("`INFO` · hello everyone")  # bob's first event: a channel post, no DM yet
        await until(lambda: "@dm" in _since_from_read_mark(me, {"home"}), timeout=10, what="the @dm mark")
        # a stop right after the hand-over lost the bye in about one run of four (the last presence stayed `online`
        # in the stream; not looked into further): a pause keeps this test on what it checks
        await asyncio.sleep(0.5)
        await bob.stop()
        await until(lambda: alice.named_signed_off(bob_name) == bob_name, timeout=10, what="bob signed off")
        await _api(rig.admin, f"$JS.API.CONSUMER.DELETE.BUS.{bob_name}_dm")  # the login service's sign-off
        assert (await alice.dm(bob_name, "`PING` · are you there")) == bob_name
        # the next login: the hello carries what the read mark holds; the login service makes the consumers from it
        since = _since_from_read_mark(me, {"home"})
        await _login_service(rig.admin, bob_name, ["home"], since)
        bob2 = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                        bus_options={"heartbeat_sec": 0.2})
        await _record(rig, "bob", {"home": WORK})
        events = NatsEvents(bob2)
        await events.open()
        try:
            await bob2.start(rig.logins["bob"], owner="bob")
            got = await _posts(events, 3.0)
        finally:
            await events.close()
            await bob2.stop()
        assert [(p.post.message, p.replayed) for p in got if "PING" in p.post.message] == [
            ("`PING` · are you there", True)]
        assert sum("PING" in p.post.message for p in got) == 1
    finally:
        await alice.stop()
