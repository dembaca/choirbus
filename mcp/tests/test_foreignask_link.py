"""The link to the held post in the ask's copy in Mattermost (ADR-045 point 4, RT-6.63 step 6, #1495): the host names
the held post in the flat prop `ask_request`, none for a direct message; the bridge shows that id, where the card has
it as code, as a link called "the request". `tests/vectors/foreign-ask.json` is what the host sends, read by the
bridge's own test (services/bridge/internal/postlinks/request_test.go)."""

# ruff: noqa: F811 — the fixtures of test_foreigngate, imported, are taken by name
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest
from test_foreignask_text import _asked, _Bus, _carries, _request, chat, forgotten  # noqa: F401
from test_foreigngate import AGENT, HOME, STRANGER, _setting, gatehost  # noqa: F401
from test_foreigngate_release import MM_POST, Port, _gate, quick  # noqa: F401
from test_follow import world  # noqa: F401 — the pinned host
from test_foreignrequests_judge import host  # noqa: F401

from choirbus import a2a, foreignarrival, foreignentry, foreigngate, foreignrecord, foreignsweep, nats_port, server
from choirbus.foreignask import ask_texts
from choirbus.model import Post

VECTORS = Path(__file__).parents[2] / "tests" / "vectors" / "foreign-ask.json"
NATS_POST = f"n1:{HOME}:7"


def _wire(sent: dict[str, Any]) -> dict[str, Any]:
    """The ask's props as the port sends them over NATS (NatsPort.post)."""
    return nats_port.wire_props(sent["props"], "x_") | nats_port.ask_wire(sent["props"], sent["message"], "x_")


def _private(over: dict[str, str]) -> foreignarrival._Arrival:
    e = _request(id=over.get("post", MM_POST), channel_id=over.get("channel", "c"), user_id=STRANGER)
    e.kind = over["kind"]
    client = Port()
    client.memory[e.post.id] = e.post
    return foreignarrival._Arrival(_gate(client), e, True, None)


def test_the_ask_names_the_held_post_for_the_bridge_and_nothing_of_its_text(chat: _Bus) -> None:
    _asked(chat)
    wire = _wire(chat.posted[-1])
    assert wire["x_ask_request"] == MM_POST and not _carries(json.dumps(wire))


@pytest.mark.parametrize("over", [
    {"kind": "dm"}, {"kind": "dm", "post": "n1:@dm:12"}, {"kind": "mention", "post": "n1:@dm:12"},
    {"kind": "mention", "channel": "a-group"}, {"kind": "mention", "channel": ""},
], ids=["dm", "nats dm", "nats dm with a mention", "group", "no channel"])
def test_a_private_posts_ask_names_none(chat: _Bus, over: dict[str, str]) -> None:
    _setting()
    assert asyncio.run(foreigngate.arrive(_private(over))) == foreignarrival.DECIDED
    assert len(chat.posted) == 1 and "x_ask_request" not in _wire(chat.posted[-1])


def test_only_an_id_of_a_post_goes_out_and_only_as_the_hosts_own_word() -> None:
    def sent(value: object) -> bool:
        return "x_ask_request" in nats_port.ask_wire({"ask_request": value}, "🙋 @dembaca", "x_")
    assert sent(MM_POST) and sent(NATS_POST)
    assert not any(sent(v) for v in ("", None, True, 7, "n1:@dm:12", "see", f"{MM_POST}\n", f"{NATS_POST}:1"))
    _, why = a2a.user_props({f"{a2a.user_prefix()}ask_request": MM_POST})
    assert "ask_request" in why                                                  # no caller may claim it


def test_an_agent_that_reads_the_ask_gets_neither_the_prop_nor_the_text(chat: _Bus) -> None:
    _asked(chat)
    read = nats_port.read_props(_wire(chat.posted[-1]), "x_", asks=True)
    assert "attachments" in read and "x_ask_request" not in read and not _carries(json.dumps(read))


def _ask_of(chat: _Bus, post: str, source: str) -> dict[str, Any]:
    """The host's ask about `post`, as it goes over NATS: the vector's entry."""
    held = foreignentry.Held(post=post, root="", channel="c", kind="mention", source=source, who="agent-x",
                             anchor="stranger", home=HOME, agent=AGENT,
                             at=int(time.time()))
    setting = foreignrecord.Setting()
    need, context = ask_texts(held, setting, Post(id=post, channel_id="c", message="the text", user_id=STRANGER))
    asyncio.run(server._post_foreign_ask(chat, foreignsweep.Ask(held, need, context, to="dembaca", link=post)))
    wire = _wire(chat.posted[-1])
    return {"request": wire["x_ask_request"], "card": wire["x_ask_card"]}


def test_the_bridges_test_reads_the_ask_as_the_host_sends_it(chat: _Bus) -> None:
    asks_sent = [_ask_of(chat, NATS_POST, "agent"), _ask_of(chat, MM_POST, "person")]
    got = {"home": HOME, "text": chat.posted[-1]["message"], "asks": asks_sent}
    assert json.loads(VECTORS.read_text(encoding="utf-8")) == got, json.dumps(got, ensure_ascii=False, indent=1)
    for ask in asks_sent:
        assert ask["card"].count(f"`{ask['request']}`") == 2                     # Where and Context, both as code
