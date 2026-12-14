"""#815: a console of 0.118.0 serves the old labels CB_MM_CHANNEL and CB_MM_PROJECT_CHANNEL beside the new
ones, so the hosts before it keep their lobby and home. The older hosts' own readers (older_hosts.py) read
the answer: the old labels come through, the new ones are an unknown name and left out (served.parse_answer)."""

from __future__ import annotations

import json
from types import ModuleType

import pytest

from choirbus import release, served

from older_hosts import SRC, check_proven, file_digest, older

# Hosts that read a console's settings: 0.110.0 on; the first and the last before the rename.
SERVING_HOSTS = ("v0.114.0", "v0.117.0")
PROVEN = {
    # 0.121.0: a comment in served.py names the grace's new end (0.122.0, #815); the tags pass, only
    # the digest moves
    "served.py": "06e834dc7d1ff5b91ae331afcbe6ec56c446cdfffdc48df93fb584ebc6481d6a",
}


def _digests() -> dict[str, str]:
    return {name: file_digest(SRC / name) for name in PROVEN}


@pytest.mark.parametrize("tag", SERVING_HOSTS)
def test_a_host_before_0_118_0_reads_the_old_labels_of_a_console_that_serves_both(
        tag: str, monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = older(tag, {"served": served}, PROVEN, _digests, monkeypatch,
                           "tests/test_served_older_hosts.py")
    old: ModuleType = mods["served"]
    values = {"CB_AGENT_LOBBY": "lobby", "CB_AGENT_HOMES": "web-app,core-infra",
              "CB_MM_CHANNEL": "lobby", "CB_MM_PROJECT_CHANNEL": "web-app,core-infra", "CB_NATS_HOMES": "web-app"}
    body = json.dumps({"form": 1, "settings": {n: values[n] for n in served.SERVED if n in values},
                       "pin": {"tag": f"v{release.VERSION}", "commit": "a" * 40}}).encode()
    if from_tag:  # without the tags today's reader stands in, which knows the new labels
        got = old.parse_answer(body).settings
        assert got["CB_MM_CHANNEL"] == "lobby" and got["CB_MM_PROJECT_CHANNEL"] == "web-app,core-infra"
        assert got["CB_NATS_HOMES"] == "web-app"
        assert "CB_AGENT_LOBBY" not in got and "CB_AGENT_HOMES" not in got  # unknown to it: left out, no refusal
    # today's host reads the same answer and fills the new names from either pair
    today = served.parse_answer(body).settings
    assert today["CB_AGENT_LOBBY"] == today["CB_MM_CHANNEL"] == "lobby"
    check_proven(from_tag, _digests, PROVEN)
