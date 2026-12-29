"""RT-6.67 step 11 (#1770), against a real nats-server (CB_TEST_NATS=1; the `rig` of test_natsbus.py): a person's
DM the agent had before a restart is read again from JetStream, so a reply can answer it. The next process's first
login rewinds the DM lane (`NatsPort._rewind`); the login service (the rig's stand-in) restarts `<agent>_dm` one
after the hello's `@dm` start, and what the consumer replays up to the read mark is handed to nobody.

Run: CB_TEST_NATS=1 CB_NATS_SERVER=<path to nats-server 2.15.3> uv run --directory mcp pytest -q \
tests/test_dm_reply_after_restart_live.py (the server is started through bus_testrig.natsproc.popen, on 127.0.0.1,
and ends with the test).
"""

from __future__ import annotations

import json

from test_dm_signed_off_live import _posts
from test_natsbus import Rig, _api, _login_service, until
from test_nats_port import _agent
from fakes import WORK
from record_rig import _record

from choirbus import identity, persondm, watermark
from choirbus.nats_port import NatsEvents, NatsPort, _since_from_read_mark, dm_post_id
from choirbus.natsbus import DM_SINCE, NatsSettings

MM = "m" * 26  # the person's Mattermost post the bridge carried


async def test_after_a_restart_a_persons_dm_is_read_again_from_the_stream_and_takes_a_reply(rig: Rig) -> None:
    bob, _ = await _agent(rig, "bob")
    bob_name, me = rig.names["bob"], identity.key_now(bob)
    body = {"v": 1, "kind": "post", "text": "please look at the build", "name": "carol", "mm": MM, "files": 0}
    await rig.admin.publish("bus.dm.nobody.carol", b"{}")  # a message before it: no start is sequence 0
    await rig.admin.publish(f"bus.hu.dm.{bob_name}.carol", json.dumps(body).encode())  # as the bridge carries it
    await until(lambda: bool(bob._dms._posts), timeout=10, what="the person's DM at bob")
    [(seq, carried)] = list(bob._dms._posts.items())
    post = dm_post_id(seq)
    watermark.advance(me, watermark.DM_LANE, post, carried.at)  # the agent had it: the inbox's hand-over
    assert watermark.read(me)[watermark.REPLY_FROM].post_id == post
    await bob.stop()
    await _api(rig.admin, f"$JS.API.CONSUMER.DELETE.BUS.{bob_name}_dm")  # the login service, at the bye

    since, mark = persondm.rewind(_since_from_read_mark(me, {"home"}), me)
    assert since[DM_SINCE][0] == seq - 1 and mark == (seq, carried.at)
    await _login_service(rig.admin, bob_name, ["home"], since)  # the hello's `@dm` start
    bob2 = NatsPort(NatsSettings(servers=(rig.url,), home="home"), ("home",),  # type: ignore[arg-type]
                    bus_options={"heartbeat_sec": 0.2})
    await _record(rig, "bob", {"home": WORK})
    events = NatsEvents(bob2)
    await events.open()
    try:
        await bob2.start(rig.logins["bob"], owner="bob")
        assert bob2._rewound.get(DM_SINCE) == mark  # its own first login rewound alike
        got = await _posts(events, 3.0)
        assert [p.post.id for p in got if p.post.id == post] == []  # handed to nobody
        assert bob2.person_dm(post)  # the consumer replayed it from JetStream
        again = bob2._dms.of(seq)
        assert again is not None and persondm.payload(again, "on it") == {
            "op": "reply", "to": "carol", "text": "on it", "root": MM}
    finally:
        await events.close()
        await bob2.stop()
