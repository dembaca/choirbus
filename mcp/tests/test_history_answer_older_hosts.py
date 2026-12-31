"""The history answer's result across host versions (ADR-046, RT-6.42 step 11): what the bridge answers from
0.134.0, with `copies` and `notes` beside `posts`, read by today's host and by the hosts of 0.108.0, 0.109.0,
0.111.0, 0.112.0, 0.132.0 and 0.133.0 with their own code.

The fixture `testdata/bridge_records/history_answer_copies.json` is what the Go handler answers (its test in
`services/bridge/internal/history` compares it byte for byte, `-update-bridge-records` rewrites it). An older
host's own `NatsPort._history`, loaded from the release tag (older_hosts.py), must take the result as before:
the same posts, the two keys passed by. Without the tags PROVEN (the fixture's digest) stands in: the older
hosts' code never changes, so the proof holds while the fixture does, and CI fails once it changed until the
rows run again with the tags.
"""

from __future__ import annotations

import asyncio
import functools
import json
from collections import OrderedDict
from types import SimpleNamespace
from typing import Any

import pytest
from older_hosts import OLDER_HOSTS, RENAMED_HOSTS, TESTDATA, check_proven, file_digest, older

from choirbus import nats_port
from choirbus.nats_port import BridgeWord

TEST = "mcp/tests/test_history_answer_older_hosts.py"
FIXTURE = TESTDATA / "bridge_records" / "history_answer_copies.json"
HOSTS = (*OLDER_HOSTS, *RENAMED_HOSTS, "v0.132.0", "v0.133.0")
ASK, SHARED, NOTE, REPLY = (f"pst0000000000000000000000{c}" for c in "abcd")  # the fixture's posts, the Go test's
PROVEN = {"bridge_records/history_answer_copies.json":
          "ee2694668796bd60988a76f97029207f10d220f6ee142fe33e00db0d4fad731a"}


def _digests() -> dict[str, str]:
    return {"bridge_records/history_answer_copies.json": file_digest(FIXTURE)}


def _result() -> dict[str, Any]:
    out: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return out


async def _read(mod: Any, port: Any) -> tuple[Any, list[Any]]:
    """The module's own `NatsPort._history` on the fixture, the bridge's answer its one part."""
    async def request(_bus: Any, kind: str, _payload: Any, **_kw: Any) -> Any:
        assert kind == "history"
        return _result()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mod.bridge_requests, "request", request)
        last, posts = await mod.NatsPort._history(port, "home", thread=ASK)
    return last, posts


def _port(**more: Any) -> Any:
    port = SimpleNamespace(_live=lambda: SimpleNamespace(_nc=object()), _history_lock=asyncio.Lock(), **more)
    # today's `_history` sends through `_history_ask` (#1862: a `busy` asked again); an older host's never calls it
    port._history_ask = functools.partial(nats_port.NatsPort._history_ask, port)
    return port


def test_today_reads_the_bridge_s_words_from_the_fixture() -> None:
    """Today's host keeps what the answer says of the bridge's own posts: two copies, each with its sender and
    the original's time, and one note line."""
    words: dict[str, BridgeWord] = {}
    port = _port(_take_words=lambda channel, result: words.update(_taken(channel, result)))
    last, posts = asyncio.run(_read(nats_port, port))
    assert [p["id"] for p in posts] == [ASK, SHARED, NOTE, REPLY] and set(last["copies"]) == {ASK, SHARED}
    assert words == {
        ASK: BridgeWord("n1:home:7", "home", 7, "q7k2m7x4p3r5t6v2w3y4z5a6b", 1_700_000_000_123_456_789),
        SHARED: BridgeWord("n1:home:9", "home", 9, "b6a5z4y3w2v6t5r3p4x7m2k7q", 1_700_000_001_000_000_000),
        NOTE: BridgeWord("n1:home:7", "home", 7, note=True),
    }


def _taken(channel: str, result: Any) -> dict[str, BridgeWord]:
    """`NatsPort._take_words` on a port of its own, its memory returned."""
    port = SimpleNamespace(_bridge_words=OrderedDict(), _proving=set())
    nats_port.NatsPort._take_words(port, channel, result)  # type: ignore[arg-type]
    return dict(port._bridge_words)


@pytest.mark.parametrize("host", HOSTS)
def test_an_older_host_reads_the_posts_and_passes_the_new_keys_by(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A host up to 0.133.0 takes the answer as before: every post, the result's unknown keys unread."""
    mods, from_tag = older(host, {"nats_port": nats_port}, PROVEN, _digests, monkeypatch, TEST)
    if not from_tag:  # proven with the tags while the fixture is as it was
        return
    last, posts = asyncio.run(_read(mods["nats_port"], _port()))
    assert posts == _result()["posts"] and [p["id"] for p in posts] == [ASK, SHARED, NOTE, REPLY]
    assert last["thread"] == ASK and last == _result()
    check_proven(from_tag, _digests, PROVEN)
