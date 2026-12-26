"""RT-6.59 step 3 and RT-6.36 step 7 (#1669), against a real nats-server (CB_TEST_NATS=1; the `rig` of
test_natsbus.py): what waits for a session that leaves the bus, or ends, and comes back. The login service removes
the session's consumers at its `bye` (here: CONSUMER.DELETE of `<agent>_dm`) and the next login starts a lane at the
session's read mark of it, else after the stream's newest message.

Run: CB_TEST_NATS=1 CB_NATS_SERVER=<path to nats-server 2.15.3> uv run --directory mcp pytest -q tests/test_dm_leave_rejoin_live.py
"""

from __future__ import annotations

import asyncio

from test_dm_signed_off_live import _posts
from test_natsbus import Rig, _api, _login_service, until
from test_nats_port import _agent
from fakes import WORK
from test_planb_piece1 import _record

from choirbus import identity
from choirbus.events import PostEvent
from choirbus.nats_port import NatsEvents, NatsPort, _since_from_read_mark
from choirbus.natsbus import NatsSettings


async def _sign_off(rig: Rig, alice: NatsPort, bob: NatsPort) -> None:
    """bob ends (the bus stops with its `bye`) and the login service removes its DM consumer."""
    bob_name = rig.names["bob"]
    # a stop right after the start can lose the bye (#1659, fixed on another branch): a pause keeps these tests
    # on what they check
    await asyncio.sleep(0.5)
    await bob.stop()
    await until(lambda: alice.named_signed_off(bob_name) == bob_name, timeout=10, what="bob signed off")
    await _api(rig.admin, f"$JS.API.CONSUMER.DELETE.BUS.{bob_name}_dm")


async def _rejoin(rig: Rig, since: dict) -> list[PostEvent]:
    """A new process of bob's agent: the login service makes its consumers from the hello's start points."""
    await _login_service(rig.admin, rig.names["bob"], ["home"], since)
    bob2 = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                    bus_options={"heartbeat_sec": 0.2})
    await _record(rig, "bob", {"home": WORK})
    events = NatsEvents(bob2)
    await events.open()
    try:
        await bob2.start(rig.logins["bob"], owner="bob")
        return await _posts(events, 3.0)
    finally:
        await events.close()
        await bob2.stop()


async def _leave_dm_rejoin(rig: Rig) -> list[PostEvent]:
    """bob's session posted only its own HELLO (no DM handed to it), signs off, a DM is stored, it comes back."""
    (alice, _), (bob, _) = await _agent(rig, "alice"), await _agent(rig, "bob")
    bob_name, me = rig.names["bob"], identity.key_now(bob)
    try:
        await bob.post("`HELLO` · **bob's task**")  # the announce: the session's own post, echoed back to it
        await until(lambda: "@dm" in _since_from_read_mark(me, {"home"}), timeout=10, what="the @dm mark of the HELLO")
        await _sign_off(rig, alice, bob)
        assert (await alice.dm(bob_name, "`PING` · are you there")) == bob_name
        got = await _rejoin(rig, _since_from_read_mark(me, {"home"}))
    finally:
        await alice.stop()
    return [p for p in got if "PING" in p.post.message]


async def test_a_session_with_only_its_hello_gets_the_dm_stored_when_it_left(rig: Rig) -> None:
    """RT-6.59 step 3: the own HELLO is the session's first post and sets its `@dm` mark."""
    got = await _leave_dm_rejoin(rig)
    assert [(p.post.message, p.replayed) for p in got] == [("`PING` · are you there", True)]


async def test_the_same_across_a_plain_restart(rig: Rig) -> None:
    """RT-6.59 step 3: a stop and a new process of the same agent, no `/choirbus:leave`, take the same way."""
    got = await _leave_dm_rejoin(rig)
    assert len(got) == 1


async def test_a_brand_new_agent_gets_no_dm_from_before_it_existed(rig: Rig) -> None:
    """No mark, no earlier post: the lane starts after the stream's newest message."""
    alice, _ = await _agent(rig, "alice")
    bob_name = rig.names["bob"]
    try:
        await alice.dm(bob_name, "`PING` · before bob existed")
        await alice.post("`INFO` · old news")
        got = await _rejoin(rig, {})
    finally:
        await alice.stop()
    assert [p.post.message for p in got if "before bob" in p.post.message or "old news" in p.post.message] == []
