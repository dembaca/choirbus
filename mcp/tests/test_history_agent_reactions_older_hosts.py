"""#1841 (RT-6.42 step 11): what an older host makes of a history answer with `agent_reactions`. It takes the posts
and their reactions as without the field.

The fixture is what the bridge writes (services/bridge/internal/history compares it). Each host's own `nats_port`,
loaded from the release tag (older_hosts.py), maps it: its `NatsPort` over today's session. Without the tags PROVEN
stands in, the digest of the answer: a tag's code never changes, so the proof holds while that does.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any

import pytest
from older_hosts import OLDER_HOSTS, TESTDATA, check_proven, file_digest, older
from reply_world import _world

from choirbus import nats_port

TEST = "mcp/tests/test_history_agent_reactions_older_hosts.py"
ANSWER = TESTDATA / "bridge_records" / "history_agent_reactions.json"
PROVEN = {"the answer": "a28e52506205ea8efa27ea4a13c16e8722a6a46e7338fd60f1134697e3f1c437"}


def _digests() -> dict[str, str]:
    return {"the answer": file_digest(ANSWER)}


@pytest.mark.parametrize("host", [*OLDER_HOSTS, "v0.117.0", "v0.133.0"])
def test_an_older_host_ignores_the_agents_reactions(host: str, monkeypatch: pytest.MonkeyPatch) -> None:
    mods, from_tag = older(host, {"nats_port": nats_port}, PROVEN, _digests, monkeypatch, TEST)
    port, inner, _fake = _world(monkeypatch)
    answer = json.loads(ANSWER.read_text())
    (with_field,) = answer["posts"]
    assert with_field["agent_reactions"], "the fixture must carry the field"
    port._ids = {"home": answer["channel_id"]}
    if from_tag:
        port.__class__ = mods["nats_port"].NatsPort
        monkeypatch.setattr(port, "inner", inner, raising=False)  # what an older port maps a post through
        monkeypatch.setattr(port, "_approved", OrderedDict(), raising=False)  # kept by a port before 0.134.0

    def read(raw: dict[str, Any]) -> Any:
        post = port._history_post("home", raw, {})
        assert post is not None
        return post, [(r.emoji_name, r.user_id) for r in post.reactions]

    post, reactions = read(with_field)
    without, plain = read({k: v for k, v in with_field.items() if k != "agent_reactions"})
    assert post.message == without.message and dict(post.raw) == dict(without.raw)
    if from_tag:
        assert reactions == plain == [("+1", "hu:alice")]
    else:  # today's code stands in: it reads the field, which the proof says an older one does not
        assert reactions == [*plain, ("eyes", "b" * 25)]
    check_proven(from_tag, _digests, PROVEN)
