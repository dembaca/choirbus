"""RT-6.62 step 10: a presence states `pattern` only as the literal `ad-hoc`, while the home's pattern counts."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
import test_foreign_unattested as unattested
from test_natsbus import FakeLogin

from choirbus import lease, natsbus, pattern
from choirbus.natsbus import PresenceCard, decode_presence_card, encode_presence


def test_the_presence_states_ad_hoc_or_nothing() -> None:
    assert json.loads(encode_presence("online", adhoc=True))["pattern"] == "ad-hoc"
    assert "pattern" not in json.loads(encode_presence("online"))
    assert decode_presence_card(encode_presence("online", adhoc=True)).pattern == "ad-hoc"
    assert decode_presence_card(encode_presence("online")).pattern is None


def test_the_presence_states_designated_reviewers_or_nothing() -> None:
    """RT-6.70 step 8 (#1643): `reviewers` only as the literal `designated`, beside `pattern` and without it."""
    assert json.loads(encode_presence("online", reviewers=True))["reviewers"] == "designated"
    assert "reviewers" not in json.loads(encode_presence("online", adhoc=True))
    both = encode_presence("online", adhoc=True, reviewers=True)
    card = decode_presence_card(both)
    assert (card.pattern, card.reviewers) == ("ad-hoc", "designated")
    assert decode_presence_card(encode_presence("online")).reviewers is None


@pytest.mark.parametrize("raw", ["none", "Designated", True, False, 1, ["designated"], None])
def test_a_reader_takes_no_other_reviewers_value(raw: object) -> None:
    data = json.dumps({"v": 1, "status": "online", "state": "idle", "reviewers": raw}).encode()
    card = decode_presence_card(data)
    assert card.reviewers is None and card.state == "idle"


@pytest.mark.parametrize("designated", [True, False])
async def test_the_bus_states_the_reviewers_its_host_judges(designated: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    bus = natsbus.NatsBus(unattested._settings(), FakeLogin(), "alice", lambda _e: None)
    assert "reviewers" not in json.loads(bus._presence_body("online"))  # nothing read yet
    monkeypatch.setattr(pattern, "reviewers_designated", lambda *_a: designated)
    await bus._watch_level()
    for status in ("online", "bye"):
        assert json.loads(bus._presence_body(status)).get("reviewers") == ("designated" if designated else None)


@pytest.mark.parametrize("raw", ["coordinator", "AD-HOC", True, 1, ["ad-hoc"], None])
def test_a_reader_takes_no_other_value(raw: object) -> None:
    data = json.dumps({"v": 1, "status": "online", "state": "idle", "pattern": raw}).encode()
    card = decode_presence_card(data)
    assert card.pattern is None and card.state == "idle"


def test_the_pattern_is_never_shed() -> None:
    long = "\U0001F600" * 200
    card = PresenceCard(model=long, task=long, project="a" * 100, branch="b" * 100, capabilities=long)
    data = encode_presence("online", "a" * 26, "n" * 64, card, adhoc=True, reviewers=True,
                           approvals={"level": "x" * 3000})
    assert json.loads(data)["pattern"] == "ad-hoc" and json.loads(data)["reviewers"] == "designated"


@pytest.mark.parametrize("counts", [True, False])
async def test_the_bus_states_what_its_host_judges(counts: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    bus = natsbus.NatsBus(unattested._settings(), FakeLogin(), "alice", lambda _e: None)
    assert "pattern" not in json.loads(bus._presence_body("online"))  # nothing read yet
    monkeypatch.setattr(pattern, "no_crown", lambda *_a: counts)
    await bus._watch_level()
    for status in ("online", "bye"):
        assert json.loads(bus._presence_body(status)).get("pattern") == ("ad-hoc" if counts else None)


async def test_a_pattern_change_publishes_the_presence_with_and_without_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.62 steps 6, 10 and 11: lease.pattern_changed asks for an early presence, and the heartbeat publishes it
    at once, with `pattern` on the turn to `ad-hoc` and without it on the turn back."""
    bus = natsbus.NatsBus(unattested._settings(), FakeLogin(), "alice", lambda _e: None)
    sent: asyncio.Queue[dict[str, object]] = asyncio.Queue()

    async def publish(_subject: str, body: bytes, **_kw: object) -> None:
        sent.put_nowait(json.loads(body))

    monkeypatch.setattr(bus, "_nc", SimpleNamespace(publish=publish))
    monkeypatch.setattr(bus, "_connected", True)
    monkeypatch.setattr(bus, "_loop", asyncio.get_running_loop())
    monkeypatch.setattr(bus, "_heartbeat_sec", 3600.0)  # only the early presence sends
    monkeypatch.setattr(natsbus, "presence_gap", lambda *_a: 0.0)
    monkeypatch.setattr(lease, "_nats_source", bus)
    monkeypatch.setattr(lease, "_pattern_told", None)
    counts = [False]
    monkeypatch.setattr(pattern, "no_crown", lambda *_a: counts[0])
    beat = asyncio.create_task(bus._heartbeat())
    try:
        for now in (False, True, False):
            counts[0] = now
            lease.pattern_changed()
            body = await asyncio.wait_for(sent.get(), 10)
            assert body.get("pattern") == ("ad-hoc" if now else None)
    finally:
        beat.cancel()


async def test_a_pattern_that_cannot_be_read_states_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object) -> bool:
        raise OSError("pins")

    bus = natsbus.NatsBus(unattested._settings(), FakeLogin(), "alice", lambda _e: None)
    monkeypatch.setattr(pattern, "no_crown", boom)
    await bus._watch_level()
    assert "pattern" not in json.loads(bus._presence_body("online"))
