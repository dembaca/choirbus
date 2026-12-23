"""RT-6.47 step 13, RT-6.42 step 13 (#1354): the bridge's report that a post or reaction of this
agent was not written to Mattermost: read only as a report, one event that wakes nobody, one line
per post, nothing for what a tool result already said."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest
from test_natsbus import _reply, _unit_bus
from test_planb_piece7 import PERSON_POST, _world
from test_planb_piece8 import Script

from choirbus import a2a, channel, natsbus, natsfiles, refusals, server
from choirbus.model import Post
from choirbus.websocket_inbox import WebSocketInbox

RECORD = Path(__file__).parent / "testdata" / "bridge_records" / "mirror_refused.json"
BRIDGE = "b" * 26
WHY = "a bot's post, not the sender's own and not a copy of this home's"


def _report(seq: int = 9, **over: Any) -> bytes:
    return json.dumps({"v": 2, "kind": "mirror_refused", "home": "home", "seq": seq, "what": "post",
                       "why": "refused"} | over).encode()


def _refusal(seq: int = 9, why: str = "refused") -> refusals.Refusal:
    return refusals.Refusal("home", seq, "post", why)


@pytest.fixture
def reports(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> refusals.Reports:
    monkeypatch.setenv("CB_STATE_DIR", str(tmp_path))
    fresh = refusals.Reports()
    monkeypatch.setattr(refusals, "reports", fresh)
    fresh.keyed("a" * 26)
    return fresh


def _wire(reports: refusals.Reports, client: Any = None) -> WebSocketInbox:
    inbox = WebSocketInbox(client=client)
    reports.sink, reports.unsink = inbox.refused, inbox.drop_refused
    return inbox


def _texts(inbox: WebSocketInbox) -> list[str]:
    return [e.post.message for e in inbox._queue._queue]  # type: ignore[attr-defined]


def test_the_text_is_the_hosts_own_from_a_fixed_list() -> None:
    assert refusals.line(_refusal()) == (
        "Mattermost did not take your post n1:home:9: Mattermost refused it. "
        "It is on the bus; do not post it again.")
    assert refusals.GENERAL in refusals.line(_refusal(why="http://10.0.0.1 says no"))
    assert "10.0.0.1" not in refusals.line(_refusal(why="http://10.0.0.1 says no"))
    got = natsbus.decode_relay_or_refusal(RECORD.read_bytes(), BRIDGE, "@dm", 1, 1.0)
    assert isinstance(got, refusals.Refusal)
    assert refusals.line(got) == (
        "Mattermost did not take your reaction change :eyes: on n1:home:3 (n1:home:9): it is too large. "
        "It is on the bus; do not send it again.")


@pytest.mark.parametrize("bad", [
    {"kind": "other"}, {"seq": 0}, {"seq": "9"}, {"seq": True}, {"home": "Home!"}, {"what": "ask"},
    {"why": 3}, {"what": "reaction"}, {"what": "reaction", "emoji": "a b", "target": "n1:home:1"},
    {"what": "reaction", "emoji": "eyes", "target": "http://mm"},
])
def test_a_malformed_report_is_dropped(bad: dict[str, Any]) -> None:
    with pytest.raises(natsbus.MessageError):
        natsbus.decode_relay_or_refusal(_report(**bad), BRIDGE, "@dm", 1, 1.0)


async def test_a_dm_that_spells_out_a_report_stays_a_dm() -> None:
    """A foreign bot's DM with exactly this JSON as its text: the bridge forwards it as the
    `text` of a v 1 body, and the agent reads a DM."""
    bus, _ = _unit_bus()
    dms: list[natsbus.RelayEvent] = []
    refused: list[refusals.Refusal] = []
    bus.on_relay_dm, bus.on_mirror_refused = dms.append, refused.append
    subject = f"bus.relay.dm.{bus.name}.{'c' * 26}"
    body = json.dumps({"v": 1, "mm": "p" * 26, "text": _report().decode()}).encode()
    await bus._on_deliver("@dm", subject, _reply(bus, "@dm", 4, 1), body)
    assert [d.text for d in dms] == [_report().decode()] and refused == []
    await bus._on_deliver("@dm", subject, _reply(bus, "@dm", 5, 2), _report())
    assert len(dms) == 1 and [r.post_id for r in refused] == ["n1:home:9"]
    assert bus.since()["@dm"][0] == 5


async def test_many_merge_into_one_event_that_wakes_nobody(reports: refusals.Reports,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    _world(monkeypatch)
    monkeypatch.setattr(server, "_get_client", lambda: _world(monkeypatch)[1])
    inbox = _wire(reports)
    for seq in [*range(1, 24), 3]:  # one of them twice
        reports.report(_refusal(seq))
    (event,) = inbox._queue._queue  # type: ignore[attr-defined]
    lines = event.post.message.split("\n")
    assert event.kind == "mirror_refused" and len(lines) == 21 and "n1:home:20:" in lines[19]
    assert lines[20] == "And 3 more refused posts or reactions, not listed."
    assert inbox.queued() == []  # not counted as unread
    (item,) = await server._event_items([event])
    assert item["intent"] == a2a.FYI and item["from_agent"] is False and item["from_trusted_human"] is False
    for coordinator in (True, False):
        assert channel.wakes(item, coordinator=coordinator, in_my_thread=False) is False


async def test_what_a_result_said_is_not_reported_again_also_after_a_restart(
        reports: refusals.Reports) -> None:
    inbox = _wire(reports)
    reports.report(_refusal(1))
    reports.report(_refusal(2))
    reports.shown("n1:home:1")  # the result came after the report
    assert _texts(inbox) == [refusals.line(_refusal(2))]
    reports.shown("n1:home:2")
    assert _texts(inbox) == []
    reports.report(_refusal(1))
    assert _texts(inbox) == []
    reports.report(_refusal(3))
    await inbox.deliver(list(inbox._queue._queue))  # type: ignore[attr-defined]
    after = refusals.Reports()
    after.keyed("a" * 26)
    again = _wire(after)
    for seq in (1, 2, 3, 4):
        after.report(_refusal(seq))
    assert _texts(again) == [refusals.line(_refusal(4))]


@pytest.mark.parametrize("answer, said", [
    ({"post_id": "", "attached": [], "refused": [], "pending": False, "why": WHY}, True),
    ({"post_id": "c" * 26, "attached": [], "refused": [], "pending": False}, False),
    ({"post_id": "", "attached": [], "refused": [], "pending": True}, False),  # refused later
])
async def test_a_report_during_the_copy_ask_waits_for_the_result(
        answer: dict[str, Any], said: bool, reports: refusals.Reports,
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(refusals, "SHOW_GRACE_SEC", 0.0)
    monkeypatch.setattr(natsfiles, "MIRROR_SEC", 0.1)
    port, _inner, _fake = _world(monkeypatch)
    inbox = _wire(reports)
    script = Script(*[answer] * 3)

    async def ask(bus: Any, kind: str, payload: dict[str, Any], **kw: Any) -> Any:
        reports.report(refusals.Refusal("home", payload["seq"], "post", "refused"))
        assert _texts(inbox) == []
        return await script(bus, kind, payload, **kw)

    monkeypatch.setattr(natsfiles, "request", ask)
    post = await port.post("on it", root_id=PERSON_POST, props=a2a.props(kind="ACK"))
    shown = server._with_copy({}, post)
    assert ("mirror_refused" in shown) is said
    await asyncio.sleep(0.01)
    assert len(_texts(inbox)) == (0 if said else 1)


def test_the_result_of_a_files_post_and_an_asks_link_counts_as_said(reports: refusals.Reports) -> None:
    inbox = _wire(reports)
    server._with_copy({}, Post(id="n1:home:5", message="", raw=MappingProxyType(
        {"file_copy": {"mm_post_id": "", "files_refused": []}})))
    server._with_link_copy({}, Post(id="n1:home:6", message="", raw=MappingProxyType(
        {"file_copy": {"mirror_refused": WHY}})))
    for seq in (5, 6):
        reports.report(_refusal(seq))
    assert _texts(inbox) == []
