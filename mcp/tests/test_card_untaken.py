"""#201: the card states `untaken` (RT-6.37) only once a push has waited three minutes untaken; the
console's "no response" goes by it, never by `silent`."""

import json
import time

import pytest

from choirbus import lease, life, natsbus, server
from choirbus.natsbus import PresenceCard


@pytest.fixture(autouse=True)
def fresh():
    life.reset()
    yield
    life.reset()


def waited(monkeypatch: pytest.MonkeyPatch, sec: float) -> int | None:
    life.pushed()
    then = time.time() + sec
    monkeypatch.setattr(lease.time, "time", lambda: then)
    return lease.untaken_sign()


def test_a_push_is_stated_only_after_three_minutes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert waited(monkeypatch, lease.UNTAKEN_SHOWN_SEC - 1) is None


def test_it_states_since_when_the_push_waits_until_it_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    assert waited(monkeypatch, lease.UNTAKEN_SHOWN_SEC + 1) == int(life.untaken_since())
    assert server._presence_card().untaken == int(life.untaken_since())
    life.take_up()
    assert lease.untaken_sign() is None and server._presence_card().untaken is None


def test_no_sign_with_nothing_waiting_states_none() -> None:
    assert life.silent_since(time.time() + 10_000) and lease.untaken_sign() is None


def test_the_time_travels_and_a_bad_one_is_dropped() -> None:
    card = PresenceCard(untaken=1_790_000_000)
    assert natsbus.decode_presence_card(natsbus.encode_presence("online", card=card)) == card
    for bad in (True, 1.5, "1790000000", -1):
        body = json.dumps({"v": 1, "status": "online", "untaken": bad}).encode()
        assert natsbus.decode_presence_card(body).untaken is None
