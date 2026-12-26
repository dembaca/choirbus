"""#1615 (RT-6.35 step 3b): a lost attestation is named, against a real nats-server
(CB_TEST_NATS=1).

PRESENCE is delivered ack none: an attestation pushed to a connection that was dying never comes
again, and the presence consumer is kept across logins. The agent behind it then has no owner to
this host until its next login. A presence of that agent after the record's `exp` proves a newer
one was written: one log line says so, one says when it is there again, and nothing else happens.
"""

from __future__ import annotations

import asyncio
import logging
import time

import pytest
from test_lost_posts import _spy_hellos
from test_attest_nats import body
from test_natsbus import Rig, until

from choirbus import channel
from choirbus.natsbus import encode_presence

AGENT = "agent-them"
LOST = f"the attestation of {AGENT} expired at"
BACK = f"a valid attestation of {AGENT} is there again"


async def _publish(rig: Rig, exp_in: float) -> None:
    """The login service's attestation of AGENT, expiring `exp_in` s from now, then its presence."""
    await rig.admin.publish(f"presence.attest.{AGENT}.v1", body(exp=int(time.time() + exp_in)))
    await rig.admin.publish(f"presence.u1.{AGENT}", encode_presence("online"))
    await rig.admin.flush()


def _lines(caplog: pytest.LogCaptureFixture, part: str) -> int:
    return sum(part in r.getMessage() for r in caplog.records)


async def test_an_outlived_record_is_said_once_and_its_return_once(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    hellos = _spy_hellos(monkeypatch)
    bob, _ = await rig.agent("bob")
    await _publish(rig, -120)  # the kept record: expired, and the agent is still there
    await until(lambda: _lines(caplog, LOST) == 1, what="the line")
    assert bob.attestation_outlived(AGENT)
    await asyncio.sleep(0.6)  # further heartbeats of the same record say nothing more
    assert _lines(caplog, LOST) == 1 and _lines(caplog, BACK) == 0
    await _publish(rig, 900)
    await until(lambda: _lines(caplog, BACK) == 1, what="the second line")
    await asyncio.sleep(0.6)
    assert _lines(caplog, BACK) == 1 and not bob.attestation_outlived(AGENT)
    assert len(hellos) == 1  # no login of its own


async def test_a_record_expired_within_the_leeway_is_not_named(
        rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """A record expired only within the clock leeway proves no loss."""
    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    bob, _ = await rig.agent("bob")
    await _publish(rig, -5)
    await until(lambda: bob.attestation_known(AGENT), what="the record")
    await asyncio.sleep(0.6)
    assert _lines(caplog, LOST) == 0 and not bob.attestation_outlived(AGENT)


def test_the_channel_tag_carries_the_owner_reason() -> None:
    meta = channel.notification({"kind": "dm", "owner": "unknown", "owner_reason": "record expired",
                                 "post": {"id": "p1", "message": "hi"}})["meta"]
    assert meta["owner_reason"] == "record expired"
