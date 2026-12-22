"""#1304: an agent's reply naming a Mattermost post that the bridge did not write to
Mattermost says so in the tool result (`mirror_refused`), instead of only the bridge's log
(RT-6.42 step 13). The host asks the bridge's ``copy`` op once, only where the bridge
says it answers files (piece 8); a written reply, a silent or away bridge change nothing."""
from __future__ import annotations

from types import MappingProxyType

import pytest
from test_planb_piece7 import PERSON_POST, _world
from test_planb_piece8 import FILE_ID, Script

from choirbus import a2a, natsfiles, server
from choirbus.model import Post
from choirbus.nats_port import parse_post_id
from choirbus.requests import RequestError

WHY = "a bot's post, not the sender's own and not a copy of this home's"


async def _reply(monkeypatch: pytest.MonkeyPatch, script: Script) -> tuple[object, Script]:
    port, _inner, _fake = _world(monkeypatch)
    monkeypatch.setattr(natsfiles, "request", script)
    return await port.post("on it", root_id=PERSON_POST, props=a2a.props(kind="ACK")), script


async def test_a_refused_mirror_comes_back_to_the_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    post, script = await _reply(monkeypatch, Script({"post_id": "", "attached": [], "refused": [],
                                                      "pending": False, "why": WHY}))
    got = parse_post_id(post.id)  # type: ignore[attr-defined]
    assert got is not None
    assert script.asked == [("file", {"op": "copy", "channel": "home", "seq": got[1], "brief": True})]
    assert script.timeouts == [natsfiles.MIRROR_SEC] and natsfiles.MIRROR_SEC <= 5
    note = post.raw["file_copy"]  # type: ignore[attr-defined]
    assert note["mirror_refused"] == WHY and "do not post it again" in note["mirror_note"]


@pytest.mark.parametrize("answer", [
    {"post_id": "c" * 26, "attached": [], "refused": [], "pending": False},  # written
    {"post_id": "", "attached": [], "refused": [], "pending": True},          # not known yet
    {"post_id": "", "attached": [], "refused": [], "pending": True, "why": WHY},
    RequestError("the bridge did not answer"),                                # away or older
    RequestError(natsfiles.NOT_KEPT),                                         # outcome unknown
])
async def test_a_written_or_unknown_reply_changes_nothing(monkeypatch: pytest.MonkeyPatch,
                                                          answer: object) -> None:
    post, _ = await _reply(monkeypatch, Script(answer))
    assert "file_copy" not in post.raw  # type: ignore[attr-defined]


async def test_an_older_bridge_is_asked_without_brief_and_an_empty_copy_counts(
        monkeypatch: pytest.MonkeyPatch) -> None:
    old = RequestError('the file request\'s payload: json: unknown field "brief"')
    post, script = await _reply(monkeypatch, Script(
        old, {"post_id": "", "attached": [], "refused": [], "pending": False}))
    assert ["brief" in p for _, p in script.asked] == [True, False]
    assert post.raw["file_copy"]["mirror_refused"] == natsfiles.NO_REASON  # type: ignore[attr-defined]


async def test_a_refused_reply_with_files_carries_both(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _inner, _fake = _world(monkeypatch)
    script = Script({"post_id": "", "attached": [], "pending": False, "why": WHY,
                     "refused": [{"id": FILE_ID, "why": "post not mirrored"}]})
    monkeypatch.setattr(natsfiles, "request", script)
    post = await port.post("on it", root_id=PERSON_POST, props=a2a.props(kind="ACK"),
                           file_ids=[FILE_ID])
    note = post.raw["file_copy"]
    assert note["mirror_refused"] == WHY and "do not post it again" in note["mirror_note"]
    assert note["files_refused"] == [{"id": FILE_ID, "why": "post not mirrored"}]
    assert "brief" not in script.asked[0][1]


def test_an_asks_refused_link_is_said() -> None:
    out: dict[str, object] = {}
    server._with_link_copy(out, Post(message="", raw=MappingProxyType(
        {"file_copy": {"mirror_refused": WHY}})))
    assert out["mirror_refused"] == WHY and "do not ask again" in str(out["mirror_note"])
    plain: dict[str, object] = {}
    server._with_link_copy(plain, Post(message=""))
    assert plain == {}


async def test_without_the_bridges_files_signal_nothing_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _inner, fake = _world(monkeypatch)
    fake.pieces = frozenset({7})  # the bridge says nothing of files
    script = Script({"why": WHY})
    monkeypatch.setattr(natsfiles, "request", script)
    post = await port.post("on it", root_id=PERSON_POST, props=a2a.props(kind="ACK"))
    assert script.asked == [] and "file_copy" not in post.raw
