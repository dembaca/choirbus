"""RT-6.62 step 10: a presence states `pattern` only as the literal `ad-hoc`, while the home's pattern counts."""

from __future__ import annotations

import json

import pytest
import test_foreign_unattested as unattested
from test_natsbus import FakeLogin

from choirbus import natsbus, pattern
from choirbus.natsbus import PresenceCard, decode_presence_card, encode_presence


def test_the_presence_states_ad_hoc_or_nothing() -> None:
    assert json.loads(encode_presence("online", adhoc=True))["pattern"] == "ad-hoc"
    assert "pattern" not in json.loads(encode_presence("online"))
    assert decode_presence_card(encode_presence("online", adhoc=True)).pattern == "ad-hoc"
    assert decode_presence_card(encode_presence("online")).pattern is None


@pytest.mark.parametrize("raw", ["coordinator", "AD-HOC", True, 1, ["ad-hoc"], None])
def test_a_reader_takes_no_other_value(raw: object) -> None:
    data = json.dumps({"v": 1, "status": "online", "state": "idle", "pattern": raw}).encode()
    card = decode_presence_card(data)
    assert card.pattern is None and card.state == "idle"


def test_the_pattern_is_never_shed() -> None:
    long = "\U0001F600" * 200
    card = PresenceCard(model=long, task=long, project="a" * 100, branch="b" * 100, capabilities=long)
    data = encode_presence("online", "a" * 26, "n" * 64, card, adhoc=True,
                           approvals={"level": "x" * 3000})
    assert json.loads(data)["pattern"] == "ad-hoc"


@pytest.mark.parametrize("counts", [True, False])
async def test_the_bus_states_what_its_host_judges(counts: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    bus = natsbus.NatsBus(unattested._settings(), FakeLogin(), "alice", lambda _e: None)
    assert "pattern" not in json.loads(bus._presence_body("online"))  # nothing read yet
    monkeypatch.setattr(pattern, "no_crown", lambda *_a: counts)
    await bus._watch_level()
    for status in ("online", "bye"):
        assert json.loads(bus._presence_body(status)).get("pattern") == ("ad-hoc" if counts else None)


async def test_a_pattern_that_cannot_be_read_states_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object) -> bool:
        raise OSError("pins")

    bus = natsbus.NatsBus(unattested._settings(), FakeLogin(), "alice", lambda _e: None)
    monkeypatch.setattr(pattern, "no_crown", boom)
    await bus._watch_level()
    assert "pattern" not in json.loads(bus._presence_body("online"))
