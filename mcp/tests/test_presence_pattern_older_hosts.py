"""The presence key `pattern` across host versions (RT-6.62 step 10): an older host's own reader
takes the presence as before and keeps nothing of the key.

`testdata/presence_pattern.json` is what today's encoder writes for an agent of an `ad-hoc` home whose pattern
record designates reviewers (`reviewers`, RT-6.70 step 8, #1643).
An older host's `_on_presence_msg`, loaded from the release tag (older_hosts.py), reads it. Without
the tags PROVEN (the fixture's digest) stands in: the older hosts' code never changes, so the proof
holds while the fixture does, and CI fails once it changed until the rows run again with the tags.
"""

from __future__ import annotations

import asyncio
import logging
from types import ModuleType

import pytest
from older_hosts import OLDER_HOSTS, RENAMED_HOSTS, TESTDATA, check_proven, file_digest, older
from test_natsbus import FakeLogin, FakeMsg

from choirbus import natsbus

TEST = "mcp/tests/test_presence_pattern_older_hosts.py"
FIXTURE = TESTDATA / "presence_pattern.json"
NOW = 1_800_000_000
# RT-6.70 step 8 (#1643): the fixture gained `reviewers`; every older host's reader passes with the tags
PROVEN = {"presence_pattern.json": "258d29667d55d038117ef51dccbb16e25eda6b698e2ad2effe735bc28498a78f"}


def _digests() -> dict[str, str]:
    return {"presence_pattern.json": file_digest(FIXTURE)}


def test_today_writes_the_fixture() -> None:
    assert natsbus.encode_presence("online", dm_lane=True, adhoc=True, reviewers=True) == FIXTURE.read_bytes()


@pytest.mark.parametrize("host", (*OLDER_HOSTS, *RENAMED_HOSTS, "v0.132.0", "v0.133.0"))
def test_an_older_host_reads_the_presence_as_before(host: str, monkeypatch: pytest.MonkeyPatch,
                                                    caplog: pytest.LogCaptureFixture) -> None:
    mods, from_tag = older(host, {"natsbus": natsbus}, PROVEN, _digests, monkeypatch, TEST)
    if not from_tag:  # proven with the tags while the fixture is as it was
        return
    old: ModuleType = mods["natsbus"]
    bus = old.NatsBus(old.NatsSettings(servers=("nats://127.0.0.1:1",), home="home"), FakeLogin(), "alice",
                      lambda e: None)
    reply = f"$JS.ACK.PRESENCE.{bus.name}_presence.1.5.5.{NOW * 10**9}.0"
    with caplog.at_level(logging.WARNING):
        asyncio.run(bus._on_presence_msg(FakeMsg("presence.alice.peer", reply, FIXTURE.read_bytes())))
    assert not caplog.records, caplog.text
    assert bus._presence["peer"][1] == "online"
    assert bus.card_of("peer") == old.PresenceCard()
    check_proven(from_tag, _digests, PROVEN)
