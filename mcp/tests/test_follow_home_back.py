"""A follow (RT-6.54 step 3) whose home goes away and comes back (RT-6.10 step 8, #1348): what was kept from
before counts only once the login service's replay of the carrier is through."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest
from test_follow import NOW, _keep, _now, _obj, _raw, _times, world  # noqa: F401 — the pinned host, for every test
from test_natsbus import Rig, _api, rig, until  # noqa: F401 — the live fixture

from choirbus import follow


def test_a_home_that_was_away_sets_the_carrier_back() -> None:
    """While the home is not granted (both of its feeds denied) an end of the follow does not arrive, and
    the login service makes the trust consumer anew when the home is back: nothing kept counts before
    that replay is through, with or without the proof of an earlier one."""
    _keep(_obj())
    follow.carrier(False, home=False)
    follow.carrier(True)
    rec, why = _now()
    assert rec is None and "not been read to its end" in why
    follow.delivered(0)
    assert _now()[0] is not None


def test_a_consumer_that_was_not_made_sets_it_back_only_where_a_replay_is_sure() -> None:
    """The home is granted, its trust consumer alone could not be made: an older login service may keep the
    old one and replay nothing."""
    _keep(_obj())
    follow.carrier(False)
    follow.carrier(True)
    assert _now()[0] is not None
    follow.replayed()
    follow.carrier(False)
    follow.carrier(True)
    assert _now()[0] is None


def test_a_replay_through_before_the_carrier_is_told_readable_counts() -> None:
    """The replay may be handed over while the connection is still being set up (NatsBus._open)."""
    _keep(_obj())
    follow.carrier(False, home=False)
    follow.delivered(0)
    follow.carrier(True)
    assert _now()[0] is not None


class Home:
    """alice's bus and what the login service does with its trust consumer (consumers/manager.go): made
    anew at every login, `pause` seconds held back, and none while the home is not granted."""

    def __init__(self, r: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rig, self.login, self.name = r, r.logins["alice"], r.names["alice"]
        self.patch, self.granted, self.pause = monkeypatch, True, 0.0
        self.bus: Any = None

    async def start(self) -> None:
        await _api(self.rig.admin, "$JS.API.STREAM.CREATE.TRUST", {
            "name": "TRUST", "subjects": ["trust.>"], "storage": "file", "retention": "limits", "num_replicas": 1})
        self.bus, _ = await self.rig.agent("alice")
        self.login.hook = self._at_login
        tell = self.bus._tell_carrier

        def tell_carrier() -> None:  # the rig's credential allows both feeds: denied as the login service does
            if not self.granted:
                self.bus._feeds_denied |= {"goals", "trust"}
            tell()

        self.patch.setattr(self.bus, "_tell_carrier", tell_carrier)

    async def _at_login(self, _call: int) -> None:
        await self.rig.admin.request(f"$JS.API.CONSUMER.DELETE.TRUST.{self.name}_trust", b"", timeout=5)
        if not self.granted:
            return
        config = {"durable_name": f"{self.name}_trust", "deliver_subject": f"deliver.{self.name}.trust",
                  "ack_policy": "none", "deliver_policy": "all", "filter_subject": "trust.home.*",
                  "pause_until": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + self.pause))}
        await _api(self.rig.admin, f"$JS.API.CONSUMER.CREATE.TRUST.{self.name}_trust",
                   {"stream_name": "TRUST", "config": config})

    async def renew(self, granted: bool, pause: float = 0.0) -> None:
        self.granted, self.pause = granted, pause
        calls = self.login.calls
        self.bus._planned = True
        self.bus._wake.set()
        await until(lambda: self.login.calls > calls and self.bus._connected, timeout=10, what="the renewal")

    async def record(self, **kw: Any) -> None:
        await self.rig.admin.publish("trust.home.hu~owner", _raw(_obj(home="home", **kw)))


@pytest.fixture
async def home(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> Home:  # noqa: F811
    """The follow of ~home counts, then the home goes with a planned renewal."""
    monkeypatch.setattr(follow, "time", SimpleNamespace(time=lambda: float(NOW + 60)))
    h = Home(rig, monkeypatch)
    await h.start()
    await h.record()
    await h.renew(True)
    await until(lambda: _now("home")[0] is not None, what="the follow counts")
    await h.renew(False)
    assert "gives this session no trust objects" in _now("home")[1]
    return h


async def test_a_follow_ended_while_the_home_was_away_never_counts_again(home: Home) -> None:
    """Against a real server: the home comes back over the planned renewal, its replay held back a moment."""
    await home.record(persons=[], **_times(NOW + 10))
    await home.renew(True, pause=3.0)
    assert _now("home")[0] is None
    await until(lambda: "was ended" in _now("home")[1], timeout=10, what="the end is read")


async def test_a_follow_still_in_force_counts_again_after_the_replay(home: Home) -> None:
    await home.renew(True, pause=3.0)
    assert _now("home")[0] is None
    await until(lambda: _now("home")[0] is not None, timeout=10, what="the follow counts again")
