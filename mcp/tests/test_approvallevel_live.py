"""RT-6.52 step 12, #1379, against a real nats-server: the login service's TRUST stream and consumer bring a
person's `chat-approvals` records to a host, which remembers the newest over its own restart."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import _raw, world  # noqa: F401 — the pinned host
from test_natsbus import _STREAM_COMMON, Rig, _api, _unit_bus, rig, until  # noqa: F401 — the live fixture
from test_pinning import DAY, OWN, _chat_approvals_obj, _pin, _state, _times

from choirbus import approvallevel, follow

# consumers.TrustStreamJSON: 90 days, 32 messages a subject, 256 MiB, 8 KiB a message
TRUST = ('{"name":"TRUST","subjects":["trust.>"],' + _STREAM_COMMON %
         '"max_age":7776000000000000,"max_msgs_per_subject":32,"max_bytes":268435456,"max_msg_size":8192' + "}")
ME = "owner"


def _record(level: str, at: int) -> bytes:
    return _raw(_chat_approvals_obj(signer=ME, default="all", homes=[{"home": "home", "level": level}],
                                    until=at + 30 * DAY, **_times(at)))


class Host:
    """alice's host: the login service makes its trust consumer anew at every login (consumers/manager.go)."""

    def __init__(self, r: Rig) -> None:
        self.rig, self.name, self.bus = r, r.names["alice"], None
        r.logins["alice"].hook = self._at_login

    async def _at_login(self, _call: int) -> None:
        await self.rig.admin.request(f"$JS.API.CONSUMER.DELETE.TRUST.{self.name}_trust", b"", timeout=5)
        await _api(self.rig.admin, f"$JS.API.CONSUMER.CREATE.TRUST.{self.name}_trust", {"stream_name": "TRUST", "config": {
            "durable_name": f"{self.name}_trust", "deliver_subject": f"deliver.{self.name}.trust", "ack_policy": "none",
            "deliver_policy": "all", "filter_subject": "trust.home.*"}})

    async def start(self) -> None:
        """A new server process on the same login store."""
        follow.reset()
        approvallevel.reset()
        self.bus, _ = await self.rig.agent("alice")
        now = int(time.time())
        await self.rig.admin.publish(f"presence.attest.{self.name}.v1", json.dumps({
            "v": 1, "agent": self.name, "home": "home", "owner": {"anchor": "alice", "name": "alice"}, "trusted": [],
            "cut": False, "iat": now, "exp": now + 900}).encode())
        bus: Any = self.bus
        await until(lambda: bus.home_of(self.name) == "home", what="the attested home")

    async def stop(self) -> None:
        bus: Any = self.bus
        await bus.stop()
        self.rig.buses.remove(bus)

    async def level(self, want: str, why: str = "") -> approvallevel.Level:
        end = time.monotonic() + 10
        while True:
            got = await approvallevel.current()
            if got.level == want and why in got.why:
                return got
            assert time.monotonic() < end, got
            await asyncio.sleep(0.05)


async def test_a_withdrawn_setting_never_comes_back_from_a_real_carrier(
        rig: Rig, world: SimpleNamespace) -> None:  # noqa: F811
    now = int(time.time())
    world.state = _state(_pin(ME, OWN, until=now + 60 * DAY))
    await _api(rig.admin, "$JS.API.STREAM.CREATE.TRUST", TRUST)
    host = Host(rig)
    await host.start()

    async def send(raw: bytes) -> None:
        await rig.admin.publish(f"trust.home.{ME}", raw)
        await rig.admin.flush()

    # the heartbeat made the new host's entry, before anybody asked and before a record came
    store = approvallevel.keystore.HostFile(approvallevel.keystore.store_directory())
    entry = approvallevel._entry(ME)
    await until(lambda: store.load(entry) is not None, what="the first entry")
    first = json.loads(store.load(entry) or "")["iat"]
    loose, tight = _record("none", first + 1), _record("all", first + 2)
    await send(loose)
    got = await host.level("none")
    assert (got.home, got.iat) == ("home", first + 1)
    await send(tight)
    await host.level("all", "says so")
    await send(loose)
    await asyncio.sleep(0.3)
    await host.level("all", "says so")
    await host.stop()
    await host.start()                                   # the whole stream again: loose, tight, loose
    await host.level("all", "says so")
    await host.stop()
    # a carrier that holds the newest back: the stream made anew with the older record alone
    await _api(rig.admin, "$JS.API.STREAM.DELETE.TRUST", "")
    await _api(rig.admin, "$JS.API.STREAM.CREATE.TRUST", TRUST)
    await send(loose)
    await host.start()
    got = await host.level("all", "did not come here")
    assert got.act
    await send(_record("most", first + 3))
    await host.level("most")


# --- the bus's part, without a server ----------------------------------------------------------------

async def test_the_bus_names_the_attested_home_and_none_while_the_connection_is_lost(
        monkeypatch: pytest.MonkeyPatch) -> None:
    bus, _ = _unit_bus()
    monkeypatch.setattr(bus, "home_of", lambda name: "home" if name == bus.name else None)
    assert approvallevel._home() == "home"
    bus._lost = True
    assert approvallevel._home() == ""


async def test_the_heartbeat_starts_a_new_hosts_entry(world: SimpleNamespace) -> None:  # noqa: F811
    """RT-6.52 step 12: without it the entry would start with the first record, which then did not count."""
    world.state = _state(_pin(ME, OWN, until=int(time.time()) + DAY))
    bus, _ = _unit_bus(heartbeat_sec=0.01)
    beat = asyncio.create_task(bus._heartbeat())
    store = approvallevel.keystore.HostFile(approvallevel.keystore.store_directory())
    await until(lambda: store.load(approvallevel._entry(ME)) is not None, what="the entry")
    beat.cancel()
