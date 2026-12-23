"""#1350, #1361 (RT-6.54 step 3, RT-6.46 step 4, RT-6.55): the trust objects, the home's goal record
and the key lists come back after a lost connection, against a real nats-server (CB_TEST_NATS=1)
and natsbus's own `_open`.

The three consumers are AckNone: a record sent while the host's old connection was dead but still
counted alive is gone for a kept consumer. So the login service makes them anew at every login
(services/auth/internal/consumers/manager.go, startsOver; its Go tests in
services/auth/internal/callout/current_state_test.go), paused after a lost connection. The host
counts a replay on whichever connection it arrives; after a lost connection no kept follow record
counts until the replay is through, but only once this process has seen such a replay at a later
login (follow.replayed): an older login service replays nothing. The scheduled renewal keeps the
follow counting.

The login service here is the rig's stand-in (`_state_service`).
"""

from __future__ import annotations

import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest
from test_follow import _obj, _raw
from test_lost_posts import Freezer, _drop
from test_natsbus import HOUR_NS, Rig, _api, until
from test_ownerkeys import _entry, _rec
from test_pinning import DAY, OWN, OWNER, _pin, _state, _times

from choirbus import follow, ownerkeys, trust
from choirbus.natsbus import NatsBus, owner_token

PAUSE_SEC = 1.0  # the stand-in's pause: the login service's is 10 s (consumers.DefaultPauseAfterLoss)
T = int(time.time())  # the records' time: the host judges them by its own clock
TRUST_SUBJECT = f"trust.home.{owner_token(OWNER)}"
KEYS_OWNER = "dembaca"  # an anchor whose token the subject carries
KEYS_SUBJECT = f"presence_keys.{owner_token(KEYS_OWNER)}.v1"

# (stream, consumer suffix, deliver suffix, filter, deliver policy) as consumers/manager.go makes them
_STATE = (("TRUST", "trust", "trust.home.*", "all"), ("GOALS", "goals", "goals.home.v1", "last_per_subject"),
          ("KEYS", "keys", "presence_keys.*.v1", "last_per_subject"))


@pytest.fixture(autouse=True)
def pinned(monkeypatch: pytest.MonkeyPatch) -> None:
    """A host that pins its owner's key now, with nothing kept from before."""
    follow.reset()
    ownerkeys.reset()
    monkeypatch.setattr(trust, "load", lambda: _state(_pin(OWNER, OWN, until=T + 60 * DAY, confirmed=T - DAY)))


def _pause_until(sec: float) -> str:
    at = time.time() + sec
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(at)) + f".{int(at % 1 * 1e6):06d}Z"


async def _make_state(rig: Rig, agent: str, pause: float) -> None:
    """The three consumers made anew, paused for `pause` seconds (0: not)."""
    for stream, name, flt, policy in _STATE:
        durable = f"{agent}_{name}"
        await rig.admin.request(f"$JS.API.CONSUMER.DELETE.{stream}.{durable}", b"", timeout=5)
        cfg: dict[str, Any] = {"durable_name": durable, "deliver_subject": f"deliver.{agent}.{name}",
                               "ack_policy": "none", "deliver_policy": policy, "inactive_threshold": HOUR_NS,
                               "filter_subject": flt, "metadata": {"agent": agent}}
        if pause:
            cfg["pause_until"] = _pause_until(pause)
        await _api(rig.admin, f"$JS.API.CONSUMER.CREATE.{stream}.{durable}", {"stream_name": stream, "config": cfg})


def _state_service(rig: Rig, ref: list[NatsBus], *, every_login: bool = True) -> Callable[[int], Awaitable[None]]:
    """The login service at each login (FakeLogin's hook, just before the hello): the three made
    anew, paused when the hello will say `lost`; an older one (`every_login` False) makes them at
    the first login only and keeps them."""
    async def at_login(call: int) -> None:
        if call == 1 or every_login:
            bus = ref[0]
            await _make_state(rig, bus.name, PAUSE_SEC if bus._lost and bus._stood else 0.0)
    return at_login


async def _streams(rig: Rig) -> None:
    for name, subject in (("TRUST", "trust.>"), ("GOALS", "goals.>"), ("KEYS", "presence_keys.>")):
        await _api(rig.admin, f"$JS.API.STREAM.CREATE.{name}",
                   {"name": name, "subjects": [subject], "storage": "file", "max_age": 0})


async def _publish(rig: Rig, subject: str, body: bytes) -> None:
    r = await rig.admin.request(subject, body, timeout=5)  # JetStream's ack: stored
    assert "error" not in json.loads(r.data), r.data


@dataclass(frozen=True)
class BobOpts:
    """How `_bob` starts bob: through `url` (a proxy) or the server, against a login service that
    makes the three anew at `every_login` or the first only, renewing every `renew_sec`."""
    url: str | None = None
    every_login: bool = True
    renew_sec: float = 3600.0


async def _bob(rig: Rig, monkeypatch: pytest.MonkeyPatch, opts: BobOpts) -> NatsBus:
    login = rig.logins["bob"]
    ref: list[NatsBus] = []
    monkeypatch.setattr(login, "hook", _state_service(rig, ref, every_login=opts.every_login))
    real_start = NatsBus.start

    async def start(self: NatsBus) -> None:
        ref.append(self)
        await real_start(self)

    monkeypatch.setattr(NatsBus, "start", start)
    bob, _ = await rig.agent("bob", url=opts.url, bus_kw={"renew_sec": opts.renew_sec})
    return bob


def _follows() -> bool:
    return follow.current("home")[0] is not None


def _follow_record(**kw: Any) -> bytes:
    return _raw(_obj(home="home", until=T + 30 * DAY, **_times(T - 60)) | kw)


async def test_after_a_lost_socket_an_ended_follow_stops_counting_once_the_replay_arrives(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1350 (RT-6.54 step 3): the end of a follow published while the connection is dead goes to
    the dead socket; the renewal finds the connection dead (lost), the new login replays the
    carrier paused, and from the loss until the replay is through no kept record counts; then
    the end does."""
    await _streams(rig)
    await _publish(rig, TRUST_SUBJECT, _follow_record())
    proxy = Freezer(rig.url)
    url = await proxy.start()
    try:
        login = rig.logins["bob"]
        bob = await _bob(rig, monkeypatch, BobOpts(url, renew_sec=2.0))
        await until(lambda: follow._replays and _follows() and login.calls >= 2, timeout=15,
                    what="a renewal's replay that proves the login service")
        calls = login.calls
        await until(lambda: login.calls > calls and bob._connected, timeout=10, what="a fresh renewal")
        proxy.freeze()  # right after a renewal: the next one is two seconds away
        calls = login.calls
        await _publish(rig, TRUST_SUBJECT, _follow_record(persons=[], **_times(T)))  # the end
        await until(lambda: login.calls > calls and bob._connected, timeout=15, what="the lost renewal")
        rec, why = follow.current("home")
        assert rec is None and "not been read to its end" in why  # the old record counts no more
        await until(lambda: "was ended" in follow.current("home")[1], timeout=10, what="the replayed end")
    finally:
        await proxy.close()


async def test_at_a_scheduled_renewal_follows_never_drops(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1350: the renewal is no loss: the replay comes unpaused and the kept record counts on
    through it, the presence's `follows` with it."""
    await _streams(rig)
    await _publish(rig, TRUST_SUBJECT, _follow_record())
    login = rig.logins["bob"]
    await _bob(rig, monkeypatch, BobOpts(renew_sec=0.7))
    await until(_follows, timeout=10, what="the follow counting")
    seen: list[bool] = []
    end = time.monotonic() + 4.0
    while time.monotonic() < end:
        seen.append(_follows())
        await rig.admin.flush()
    assert login.calls >= 4 and follow._replays
    assert all(seen), f"follows dropped {seen.count(False)} of {len(seen)} times"


async def test_against_an_older_login_service_a_lost_socket_resets_no_follow(
        rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1350: an older login service keeps the trust consumer, so no later login replays from
    sequence 1: the host has no proof, and a lost connection leaves the follow as it was instead
    of off until a restart."""
    await _streams(rig)
    await _publish(rig, TRUST_SUBJECT, _follow_record())
    login = rig.logins["bob"]
    bob = await _bob(rig, monkeypatch, BobOpts(every_login=False))
    await until(_follows, timeout=10, what="the follow counting")
    await _drop(bob)
    await until(lambda: login.calls == 2 and bob._connected, timeout=15, what="the reconnect")
    end = time.monotonic() + 1.5
    while time.monotonic() < end:
        assert _follows(), follow.current("home")[1]
        await rig.admin.flush()
    assert not follow._replays


def _goal(title: str) -> bytes:
    return json.dumps({"v": 1, "home": "home", "by": "dembaca", "at": "2026-12-23T00:00:00Z",
                       "goals": [{"id": "g", "title": title, "state": "active"}]}).encode()


async def test_goals_and_keys_come_back_after_a_gap(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1361 (RT-6.46 step 4, RT-6.55): a goal record and a key list record published while the
    connection is dead come with the replay of the login after the loss; the host keeps the
    newer one, and the replayed older ones change nothing."""
    await _streams(rig)
    await _publish(rig, "goals.home.v1", _goal("one"))
    await _publish(rig, KEYS_SUBJECT, _rec(_entry(OWN), iat=T - 60, anchor=KEYS_OWNER))
    proxy = Freezer(rig.url)
    url = await proxy.start()
    try:
        login = rig.logins["bob"]
        bob = await _bob(rig, monkeypatch, BobOpts(url))

        def state() -> tuple[str, int]:
            rec, keys = bob.goal_record("home"), ownerkeys.record_of(KEYS_OWNER)
            return (rec["goals"][0]["title"] if rec else "", keys.iat if keys else 0)

        await until(lambda: state() == ("one", T - 60), timeout=10, what="the first goal and key list")
        proxy.freeze()
        await _publish(rig, "goals.home.v1", _goal("two"))
        await _publish(rig, KEYS_SUBJECT, _rec(_entry(OWN), iat=T, anchor=KEYS_OWNER))
        await _drop(bob)
        await until(lambda: login.calls == 2 and bob._connected, timeout=15, what="the reconnect")
        await until(lambda: state() == ("two", T), timeout=10, what="the newer goal and key list")
    finally:
        await proxy.close()
