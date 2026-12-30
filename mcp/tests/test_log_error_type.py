"""A log line on a path that handles posts names the type of what failed, never its text: that may hold a post's words."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import pytest
from test_backlog_stuck import MESSAGE, SECRET
from test_console_answer import SEQ
from test_withdrawal_tried_again import Heard, heard  # noqa: F401 — the fixture
from test_withdrawn_marks import _back_body, _comes

from choirbus import departed, gate, lease, nats_port, unread
from choirbus import requests as bridge_requests
from choirbus.model import Post, Reaction
from choirbus.websocket_inbox import ClassifiedEvent


def _event(kind: str = "mention") -> ClassifiedEvent:
    return ClassifiedEvent(kind=kind, post=Post(id="p" * 26, channel_id="c", user_id="u", create_at=1, message="@a x"))


def _broken(*_a: Any, **_kw: Any) -> Any:
    raise KeyError(f"{MESSAGE}: {SECRET}")


async def _reader(h: Heard) -> None:
    h.breaks("_on_event", 1)
    await _comes(h.w, h.bus, 61, 2, _back_body(SEQ), 8)


async def _connect(h: Heard) -> None:
    async def fails_now() -> None:
        _broken()
    task = asyncio.ensure_future(fails_now())
    await asyncio.wait({task})
    h.w.inbox._connect_done(task)


async def _handed(h: Heard) -> None:
    h.w.inbox.deliver = _broken  # type: ignore[method-assign]
    await h.w.inbox.ack([_event()])


async def _reaction_channel(h: Heard) -> None:
    h.w.inbox.client.post_channel_id = _broken  # type: ignore[method-assign]
    await h.w.inbox._channel_of("p" * 26)


async def _reactions_back(h: Heard) -> None:
    h.w.inbox.client.reactions = _broken  # type: ignore[method-assign]
    await h.w.inbox._backfill()


async def _other_reactions(h: Heard) -> None:
    h.w.inbox.client.reactions = _broken  # type: ignore[method-assign]
    await h.w.inbox._other_reactions(Reaction(user_id="u", post_id="p" * 26, emoji_name="+1", create_at=1))


INBOX: dict[str, tuple[list[tuple[Any, str]], Callable[[Heard], Any]]] = {
    "websocket reader stopped": ([], _reader),
    "the connect and its backfill failed": ([], _connect),
    "could not look for missed messages": ([(unread, "after")], lambda h: h.w.inbox._backfill()),
    "could not read reactions to ask": ([], _reactions_back),
    "the channel of a reaction's post": ([], _reaction_channel),
    "the reactions on ask": ([], _other_reactions),
    "wake gate open for reaction": ([(lease, "coordinates_in")], lambda h: h.w.inbox._gate_reaction(_event("reaction"))),
    "wake gate open for post": ([(gate, "active"), (gate, "author_classes"), (lease, "coordinates_in")],
                                lambda h: h.w.inbox._gate(_event(), "O")),
    "no answer to the gated post": ([(gate, "reply_text")],
                                    lambda h: h.w.inbox._after_gate(_event(), "x", "r", dm=False, guest="")),
    "named agents of post": ([(gate, "left_to_named")], lambda h: h.w.inbox._for_named(_named(h))),
    "departed agents in post": ([(departed, "check")], lambda h: h.w.inbox._departed(_event())),
    "hand-over of 1 event(s) failed": ([], _handed),
}


def _named(h: Heard) -> ClassifiedEvent:
    async def agents(_ids: Any) -> set[str]:
        return {"u"}
    h.w.inbox.client.agents = agents  # type: ignore[method-assign]
    e = _event("post")
    e.named_awake = {"b"}  # type: ignore[assignment]
    return e


@pytest.mark.parametrize("line", list(INBOX))
async def test_the_inbox_names_the_type_alone(heard: Heard, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                              caplog: pytest.LogCaptureFixture, line: str) -> None:
    caplog.set_level(logging.DEBUG)
    broken, runs = INBOX[line]
    for where, name in broken:
        monkeypatch.setattr(where, name, _broken)
    await runs(heard)
    await asyncio.sleep(0.05)
    (said,) = [r.getMessage() for r in caplog.records if line in r.getMessage()]
    assert "KeyError" in said and MESSAGE not in said and SECRET not in said


@pytest.mark.parametrize("read", ["_history_back", "_history_walk", "_history_thread", "_mm_root_channel"])
async def test_the_history_read_names_the_type_of_what_did_not_map(heard: Heard, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
                                                                   caplog: pytest.LogCaptureFixture, read: str) -> None:
    caplog.set_level(logging.DEBUG)
    port, root = heard.w.port, "r" * 26

    async def history(*_a: Any, **_kw: Any) -> tuple[dict[str, Any], list[Any]]:
        return {"thread": root}, [{"id": root, "message": MESSAGE, "create_at": 1}]

    monkeypatch.setattr(port, "_history", history)
    monkeypatch.setattr(port, "_history_copies", _broken)
    monkeypatch.setattr(port, "_piece5_homes", lambda: ["home", "guest"])
    monkeypatch.setattr(port, "_replying", lambda: ["home", "guest"])
    args: dict[str, tuple[Any, ...]] = {"_history_thread": ("home", root), "_mm_root_channel": (root, "home")}
    named: dict[str, dict[str, Any]] = {"_history_back": {"since_ms": 0, "pages": 1},
                                        "_history_walk": {"since_ms": 0, "per_page": None}}
    await getattr(port, read)(*args.get(read, ("home",)), **named.get(read, {}))
    said = [r.getMessage() for r in caplog.records if "KeyError" in r.getMessage() or MESSAGE in r.getMessage()]
    assert said and not any(MESSAGE in s or SECRET in s for s in said)


def test_a_failed_request_keeps_its_own_words() -> None:
    assert nats_port._why(bridge_requests.RequestError("the bridge is busy")) == "the bridge is busy"
    assert nats_port._why(nats_port._HistoryError("the bus is not connected")) == "the bus is not connected"
    assert nats_port._why(ValueError(MESSAGE)) == "ValueError"
