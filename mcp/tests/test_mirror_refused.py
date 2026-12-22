"""#1304: an agent's reply naming a Mattermost post that the bridge did not write to
Mattermost says so in the tool result (`mirror_refused`), instead of only the bridge's log
(RT-6.42 step 13). The host asks the bridge's ``copy`` op once, only where the bridge
says it answers files (piece 8); a written reply, a silent or away bridge change nothing."""
from __future__ import annotations

import pytest
from test_planb_piece7 import PERSON_POST, _world
from test_planb_piece8 import Script

from choirbus import a2a, natsfiles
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
    assert script.asked == [("file", {"op": "copy", "channel": "home", "seq": got[1]})]
    note = post.raw["file_copy"]  # type: ignore[attr-defined]
    assert note["mirror_refused"] == WHY and "do not post it again" in note["mirror_note"]


@pytest.mark.parametrize("answer", [
    {"post_id": "c" * 26, "attached": [], "refused": [], "pending": False},  # written
    {"post_id": "", "attached": [], "refused": [], "pending": True},          # not known yet
    {"post_id": "", "attached": [], "refused": [], "pending": True, "why": WHY},
    RequestError("the bridge did not answer"),                                # away or older
])
async def test_a_written_or_unknown_reply_changes_nothing(monkeypatch: pytest.MonkeyPatch,
                                                          answer: object) -> None:
    post, _ = await _reply(monkeypatch, Script(answer))
    assert "file_copy" not in post.raw  # type: ignore[attr-defined]


async def test_without_the_bridges_files_signal_nothing_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _inner, fake = _world(monkeypatch)
    fake.pieces = frozenset({7})  # the bridge says nothing of files
    script = Script({"why": WHY})
    monkeypatch.setattr(natsfiles, "request", script)
    post = await port.post("on it", root_id=PERSON_POST, props=a2a.props(kind="ACK"))
    assert script.asked == [] and "file_copy" not in post.raw
