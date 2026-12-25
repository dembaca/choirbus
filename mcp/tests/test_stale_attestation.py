"""#1615 (RT-6.35 step 3b): a lost attestation is read again, against a real nats-server
(CB_TEST_NATS=1).

PRESENCE is delivered ack none: an attestation pushed to a connection that was dying never comes
again, and the presence consumer is kept across logins. The agent behind it then has no owner to
this host (foreign, `record expired`) until its next login. A presence of that agent after the
record's `exp` proves a newer one was written, so the host logs in once more and asks for the
presence stream afresh (`@presence`); the records are judged as at any delivery.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from test_attest_nats import body
from test_lost_posts import _spy_hellos
from test_natsbus import Rig, until

from choirbus.natsbus import encode_presence

AGENT = "agent-them"


async def _publish(rig: Rig, exp_in: float) -> None:
    """The login service's attestation of AGENT, expiring `exp_in` s from now, then its presence."""
    await rig.admin.publish(f"presence.attest.{AGENT}.v1", body(exp=int(time.time() + exp_in)))
    await rig.admin.publish(f"presence.u1.{AGENT}", encode_presence("online"))
    await rig.admin.flush()


async def test_a_presence_after_the_records_expiry_asks_for_the_presence_stream_once(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    hellos = _spy_hellos(monkeypatch)
    bob, _ = await rig.agent("bob")
    await _publish(rig, -120)  # the kept record: expired, and the agent is still there
    await until(lambda: len(hellos) == 2 and bob._connected, timeout=15, what="the new login")
    assert "@presence" in hellos[1]["since"] and not hellos[1].get("lost")
    await _publish(rig, -100)  # still stale: not asked again before the next renewal is due
    await asyncio.sleep(1.0)
    assert len(hellos) == 2


async def test_a_fresh_or_just_expired_record_asks_for_nothing(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A record that is fresh, or expired only within the clock leeway, proves no loss."""
    hellos = _spy_hellos(monkeypatch)
    bob, _ = await rig.agent("bob")
    await _publish(rig, 900)
    await until(lambda: bob.attestation_of(AGENT) is not None, what="the record")
    await _publish(rig, -5)
    await asyncio.sleep(1.0)
    assert len(hellos) == 1
