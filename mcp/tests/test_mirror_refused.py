"""#1304: an agent's reply naming a Mattermost post that the bridge did not write to
Mattermost says so in the tool result (`mirror_refused`), instead of only the bridge's log
(RT-6.42 step 13). The host asks the bridge's ``copy`` op once, only where the bridge
says it answers files (piece 8); a written reply, a silent or away bridge change nothing."""
from __future__ import annotations

import json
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
    (timeout,) = script.timeouts
    assert timeout == pytest.approx(natsfiles.MIRROR_SEC, abs=0.5) and natsfiles.MIRROR_SEC <= 5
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


PENDING = {"post_id": "", "attached": [], "refused": [], "pending": True}
REFUSED = {"post_id": "", "attached": [], "refused": [], "pending": False, "why": WHY}


async def test_a_pending_given_at_once_is_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge's waits are taken by other replies: the reason comes with the next request."""
    monkeypatch.setattr(natsfiles, "MIRROR_RETRY_SEC", 0.01)
    post, script = await _reply(monkeypatch, Script(PENDING, PENDING, REFUSED))
    assert len(script.asked) == 3 and all(p["brief"] for _, p in script.asked)
    assert post.raw["file_copy"]["mirror_refused"] == WHY  # type: ignore[attr-defined]


async def test_a_pending_after_the_wait_is_not_asked_again(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(natsfiles, "AT_ONCE_SEC", 0.0)
    post, script = await _reply(monkeypatch, Script(PENDING, REFUSED))
    assert len(script.asked) == 1 and "file_copy" not in post.raw  # type: ignore[attr-defined]


async def test_reply_in_thread_shows_the_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    _world(monkeypatch)
    monkeypatch.setattr(natsfiles, "request", Script(REFUSED))
    out = json.loads(await server.reply_in_thread(root_id=PERSON_POST, message="done", kind="DONE"))
    assert out["mirror_refused"] == WHY and "do not post it again" in out["mirror_note"]


async def test_ask_human_shows_its_refused_link(monkeypatch: pytest.MonkeyPatch) -> None:
    _world(monkeypatch)
    monkeypatch.setattr(natsfiles, "request", Script(REFUSED))
    out = json.loads(await server.ask_human(need="Merge #42?", decision="merge #42", human="dembaca",
                                            root_id=PERSON_POST))
    assert out["linked_in"] == PERSON_POST
    assert out["mirror_refused"] == WHY and "do not ask again" in out["mirror_note"]


def test_a_queued_asks_event_says_its_link_did_not_get_there() -> None:
    assert WHY in server._link_word({"mirror_refused": WHY})
    assert "no such root" in server._link_word({"link_refused": "no such root"})
    assert server._link_word({"linked_in": PERSON_POST}) == ""


async def test_without_the_bridges_files_signal_nothing_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    port, _inner, fake = _world(monkeypatch)
    fake.pieces = frozenset({7})  # the bridge says nothing of files
    script = Script({"why": WHY})
    monkeypatch.setattr(natsfiles, "request", script)
    post = await port.post("on it", root_id=PERSON_POST, props=a2a.props(kind="ACK"))
    assert script.asked == [] and "file_copy" not in post.raw
