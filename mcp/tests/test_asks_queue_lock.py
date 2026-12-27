"""RT-6.11 step 2: a change of the queue reads the asks file under the queue's lock, so of two callers at once
only one takes an entry, and none loses the other's."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from choirbus import asks


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asks.session_file, "state_dir", lambda: tmp_path)


def _both_wait_for_the_lock(*calls: Callable[[], object]) -> None:
    threads = [threading.Thread(target=call) for call in calls]
    with asks._queue_lock("bot"):
        for t in threads:
            t.start()
        time.sleep(0.3)
    for t in threads:
        t.join()


def test_only_one_of_two_callers_takes_a_queued_ask() -> None:
    _, qid = asks.enqueue("bot", "t", {"need": "x"})
    got: list[object] = []
    _both_wait_for_the_lock(*[lambda: got.append(asks.claim("bot", qid))] * 2)
    assert sorted(g is None for g in got) == [False, True]
    assert asks.queued("bot") == []


def test_two_asks_queued_at_once_both_wait() -> None:
    _both_wait_for_the_lock(lambda: asks.enqueue("bot", "t", {"need": "a"}), lambda: asks.enqueue("bot", "t", {"need": "b"}))
    assert sorted(e["need"] for e in asks.queued("bot")) == ["a", "b"]
