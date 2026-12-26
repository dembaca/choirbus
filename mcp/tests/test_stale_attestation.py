"""#1615 (RT-6.35 step 3b): a lost attestation is named, against a real nats-server
(CB_TEST_NATS=1).

PRESENCE is delivered ack none: an attestation pushed to a connection that was dying never comes
again, and the presence consumer is kept across logins. The agent behind it then has no owner to
this host until its next login. A presence of that agent after the record's `exp` proves a newer
one was written: one log line says so, one says when it is there again, and nothing else happens.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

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


async def test_an_attestation_lost_on_a_living_connection_comes_with_the_replay_its_gap_starts(
        rig: Rig, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """#1615 against #1401 (RT-6.35 step 3b): the loss #1615 inferred heals without a re-read of its
    own. The newer record goes missing on the host; the next presence jumps the delivery number,
    the bus reconnects as lost, the login service makes the presence consumer anew, and its replay
    brings the record. One extra login, no `@presence`, and the outlived line is never written."""
    from test_presence_lost import _paused_presence

    caplog.set_level(logging.WARNING, logger="choirbus.natsbus")
    hellos = _spy_hellos(monkeypatch)
    ref: list[Any] = []
    rig.logins["bob"].hook = _paused_presence(rig, ref)
    bob, _ = await rig.agent("bob")
    ref.append(bob)
    first, newer = int(time.time() + 900), int(time.time() + 1800)
    await rig.admin.publish(f"presence.attest.{AGENT}.v1", body(exp=first))
    await rig.admin.publish(f"presence.u1.{AGENT}", encode_presence("online"))
    await rig.admin.flush()
    await until(lambda: (a := bob.attestation_of(AGENT)) is not None and a.exp == first, what="the record")
    real, dropped = bob._on_presence_msg, []

    async def lossy(msg: Any) -> None:  # the newer record goes missing once, as on a dying socket
        if msg.subject == f"presence.attest.{AGENT}.v1" and not dropped and json.loads(msg.data)["exp"] == newer:
            dropped.append(msg)
            return
        await real(msg)

    monkeypatch.setattr(bob, "_on_presence_msg", lossy)
    await rig.admin.publish(f"presence.attest.{AGENT}.v1", body(exp=newer))
    await rig.admin.publish(f"presence.u1.{AGENT}", encode_presence("online"))
    await rig.admin.flush()
    await until(lambda: (a := bob.attestation_of(AGENT)) is not None and a.exp == newer, timeout=15,
                what="the record from the replay")
    assert len(dropped) == 1 and "gap on presence" in caplog.text
    assert [h.get("lost", False) for h in hellos] == [False, True]
    assert not any("@presence" in h.get("since", {}) for h in hellos[1:])
    assert _lines(caplog, LOST) == 0 and not bob.attestation_outlived(AGENT)


def test_the_channel_tag_carries_the_owner_reason() -> None:
    meta = channel.notification({"kind": "dm", "owner": "unknown", "owner_reason": "record expired",
                                 "post": {"id": "p1", "message": "hi"}})["meta"]
    assert meta["owner_reason"] == "record expired"
