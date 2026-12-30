"""RT-6.35 step 3a with RT-6.63 step 7: a direct message that was missing and that the replay for the replies (RT-6.67
step 11) brings reaches the agent once, in this process or the next, also where two paths of the foreign gate come upon it."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from test_copy_after_restart import restarted  # noqa: F401 — the fixture
from test_foreign_unattested import STRANGER, _settled, asked, start  # noqa: F401 — the fixtures
from test_missing_post_handed import BEGAN, HOME, _brings, _ids, _mark, _marked, _next, _opened
from test_natsbus import until

from choirbus import foreignjudge, foreignrequests, foreignsweep, watermark
from choirbus.nats_port import _since_from_read_mark
from choirbus.natsbus import DM_SINCE
from choirbus.websocket_inbox import WebSocketInbox


@pytest.mark.parametrize("ends", ["on its way", "in the queue", "taken", "collected"])
async def test_a_missing_direct_message_the_gate_judges_again_comes_once(
        restarted: Any, monkeypatch: pytest.MonkeyPatch, ends: str) -> None:  # noqa: F811
    me = await _marked(restarted, (5, 5), lane=DM_SINCE)
    watermark.reply_from(me, "n1:@dm:4", int((BEGAN + 8) * 1000))
    h = await restarted(record=(), opens=False)
    marks = _since_from_read_mark(me, {HOME})
    assert h.p.port._rewind(marks, me)[DM_SINCE][0] == 3 and h.p.port._rewound == {DM_SINCE: marks[DM_SINCE]}

    there, goes_on, verdicts = asyncio.Event(), asyncio.Event(), 0
    real_verdict, real_named = foreignjudge.verdict, WebSocketInbox._for_named

    async def verdict(a: Any) -> Any:
        nonlocal verdicts
        verdicts += 1
        if verdicts == 1:
            raise RuntimeError("not judged")  # it waits: its timer and the sweep judge it
        return replace(await real_verdict(a), got=foreignrequests.REQUEST_OK)

    async def for_named(inbox: Any, event: Any) -> bool:
        there.set()
        await goes_on.wait()
        return await real_named(inbox, event)
    monkeypatch.setattr(foreignjudge, "verdict", verdict)
    monkeypatch.setattr(WebSocketInbox, "_for_named", for_named)
    await _brings(h, 4, 5, 6, 7, 8, lane=DM_SINCE, sender=STRANGER)
    assert await _opened(h) == []
    await until(there.is_set, what="the first path, judged and not queued yet")
    second = asyncio.ensure_future(h.p.inbox._foreign.safely("n1:@dm:5"))
    await _settled()
    assert h.events() == [] and watermark.missing(me, DM_SINCE) == ((5, 5),)
    if ends == "on its way":
        await h.p.end()
    goes_on.set()
    await second
    if ends != "on its way":
        await until(lambda: h.events() and not h.p.inbox._foreign._acting, what="both paths at their end")
        await foreignsweep.sweep(h.p.inbox._foreign)
        assert [(e.post.id, e.replayed) for e in h.events()] == [("n1:@dm:5", True)]
        got = await h.p.inbox.take(timeout_sec=0.01) if ends != "in the queue" else []
        await h.p.inbox.ack(got if ends == "collected" else [])
    assert watermark.missing(me, DM_SINCE) == (() if ends == "collected" else ((5, 5),))
    assert watermark.read(me)[watermark.DM_LANE] == _mark(DM_SINCE, 8)
    await h.p.end()
    assert await _next(restarted, DM_SINCE) == ([] if ends == "collected" else _ids(DM_SINCE, 5), 8)
    assert await _next(restarted, DM_SINCE) == ([], 8) and watermark.missing(me, DM_SINCE) == ()
