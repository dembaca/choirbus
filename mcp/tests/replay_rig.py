"""The history of a bridge and the person events of plan B pieces 11 and gate 5 (RT-6.42 step 12): what the replay after an outage reads."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from typing import Any

import pytest
from fakes import WORK, FakeBus
from test_nats_port import make
from test_people_over_nats import all_on

from choirbus import nats_port
from choirbus.events import PostEvent
from choirbus.nats_port import NatsPort, NatsEvents
from choirbus.natsbus import PersonEvent, PersonMessage


ALICE = "c" * 26  # dembaca's Mattermost account
MM1 = "q1w2e3r4t5y6u7i8o9p0a1s2d3"
MM2 = "z9x8c7v6b5n4m3l2k1j0h9g8f7"
MM3 = "p" * 26
HOUR_MS = 3_600_000


def _now() -> int:
    return int(time.time() * 1000)


def _record(anchor: str, account: str, approver: bool) -> dict[str, Any]:
    now = time.time()
    return {"v": 1, "account": account, "anchor": anchor, "name": anchor, "approver": approver,
            "iat": now, "exp": now + 600}


def _reaction(at: int, emoji: str = "white_check_mark", approver: bool = True) -> dict[str, Any]:
    return {"user_id": ALICE, "emoji_name": emoji, "create_at": at, "anchor": "dembaca",
            "account": _record("dembaca", ALICE, approver)}


def _raw(pid: str, at: int, *, anchor: str = "dembaca", account: str = ALICE, approver: bool = True,
         message: str = "stop", root: str = "", reactions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    raw: dict[str, Any] = {"id": pid, "channel_id": WORK, "user_id": account, "create_at": at,
                           "message": message, "anchor": anchor, "root_id": root,
                           "account": _record(anchor, account, approver)}
    if reactions:
        raw["metadata"] = {"reactions": reactions}
    return raw


class History:
    """The bridge's side: the oldest `limit` posts from `since` on, `more` and `next` past them."""

    def __init__(self, posts: list[dict[str, Any]], fail: int = 0) -> None:
        self.posts, self.fail = posts, fail
        self.asked: list[dict[str, Any]] = []
        self.hold: asyncio.Event | None = None

    async def __call__(self, channel: str, *, since: int | None = None, thread: str = "",
                       limit: int = nats_port.HISTORY_LIMIT) -> tuple[Mapping[str, Any], list[Any]]:
        self.asked.append({"channel": channel, "since": since, "thread": thread, "limit": limit})
        if self.hold is not None:
            await self.hold.wait()
        if self.fail:
            self.fail -= 1
            raise nats_port._HistoryError("busy")
        after = sorted((p for p in self.posts if p["create_at"] >= (since or 0)), key=lambda p: p["create_at"])
        got = after[:limit]
        out: dict[str, Any] = {"v": 1, "channel": channel, "posts": got}
        if len(after) > limit:
            out |= {"more": True, "next": got[-1]["create_at"] + 1}
        return out, got


def _setup(monkeypatch: pytest.MonkeyPatch, history: History) -> tuple[NatsPort, Any, Any]:
    port, inner, fake = make()
    assert fake is not None
    all_on(fake)
    port._history = history  # type: ignore[method-assign]
    port._born_ms = _now() - 3 * HOUR_MS  # a session started long before the outage
    fake.approvers.add("dembaca")
    return port, inner, fake


def _ids(got: list[Any]) -> list[str]:
    return [e.post.id if isinstance(e, PostEvent) else f"r:{e.reaction.post_id}:{e.reaction.emoji_name}"
            for e in got]


def _person(seq: int, message: PersonMessage, t: float | None = None) -> PersonEvent:
    return PersonEvent("home", "dembaca", seq, time.time() if t is None else t, message)


async def _events(port: NatsPort) -> NatsEvents:
    ev = NatsEvents(port)
    await ev.open()
    return ev


def _queued(ev: NatsEvents) -> list[Any]:
    q = ev._queue
    assert q is not None
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def _reads(inner: FakeBus) -> list[tuple[str, int | None, int | None]]:
    return [c for c in inner.calls if c[0] == "posts"]


async def _settle(port: NatsPort) -> None:
    for task in list(port._catching_up):
        await task
