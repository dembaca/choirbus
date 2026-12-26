"""RT-6.2 step 1, RT-6.36 step 7: a direct message that comes while no inbox listens. A server process has its NATS
connection before its inbox opens (the first wait_for_events, a wake check of /v1/wake or the channel pusher), and an inbox may close
with messages unread. A DM is in no channel, so no backfill reads it back: the port keeps it."""

from __future__ import annotations

import time

import pytest
from fakes import WORK
from test_nats_port import ALICE, BOB, make

from choirbus import compose, identity, nats_port, watermark
from choirbus.nats_port import NatsEvents, NatsPort, _since_from_read_mark, dm_post_id
from choirbus.natsbus import DM_SINCE, Event, Message
from choirbus.websocket_inbox import WebSocketInbox


def process() -> NatsPort:
    """One server process of a session without a bot: its bus is up, no inbox is open."""
    port, inner, _ = make()
    inner.registrar.session = None
    inner.token = None
    return port


def inbox_of(port: NatsPort) -> WebSocketInbox:
    return WebSocketInbox(client=compose.Remembered(port), watched_channel_ids={WORK},  # type: ignore[arg-type]
                          source=NatsEvents(port))


async def dm(port: NatsPort, seq: int, at: float | None = None, sender: str = ALICE) -> str:
    """A direct message as the consumer delivers it; `at` its server time, now by default."""
    at = time.time() + seq / 1000 if at is None else at
    await port._on_event(Event(DM_SINCE, sender, seq, at, Message("post", f"dm {seq}")))
    return dm_post_id(seq)


async def handed(inbox: WebSocketInbox, n: int = 10, sec: float = 0.3) -> list[tuple[str, bool]]:
    """What wait_for_events hands to the agent until nothing comes: (post id, replayed)."""
    out: list[tuple[str, bool]] = []
    while len(out) < n and (got := await inbox.wait_for_events(timeout_sec=sec, max_events=1)):
        out += [(e.post.id, e.replayed) for e in got]
    return out


def cursor(port: NatsPort) -> int:
    """The sequence after which the next server process reads its DMs again, 0: only new ones."""
    return _since_from_read_mark(identity.key_now(port), {"home"}).get(DM_SINCE, (0, 0))[0]


async def test_a_dm_between_the_connect_and_the_first_wait_is_delivered_once() -> None:
    """RT-6.36 step 7: in order, before what comes live, and not again by the next inbox."""
    port = process()
    early = [await dm(port, 21), await dm(port, 22, sender=BOB), await dm(port, 23)]
    inbox = inbox_of(port)
    await inbox.ensure_connected()
    live = await dm(port, 24)
    assert await handed(inbox) == [(p, False) for p in [*early, live]]
    assert cursor(port) == 24
    await inbox.close()
    again = inbox_of(port)
    assert await handed(again) == []
    await again.close()


async def test_a_dm_replayed_at_the_connect_waits_for_the_inbox() -> None:
    """RT-6.36 step 7 (#460): written while the session was off, however long ago: marked `replayed`, as with an open inbox."""
    port = process()
    old = await dm(port, 21, at=port._born_ms / 1000 - 3 * 24 * 3600)
    new = await dm(port, 22)
    inbox = inbox_of(port)
    assert await handed(inbox) == [(old, True), (new, False)]
    await inbox.close()


async def test_a_dm_unread_as_the_last_subscriber_closes_goes_to_the_next() -> None:
    """RT-6.36 step 7: a first wait cancelled before its stream read them leaves them in the queue."""
    port = process()
    events = NatsEvents(port)
    await events.open()
    first = await dm(port, 21)
    await events.close()
    second = await dm(port, 22)
    inbox = inbox_of(port)
    assert await handed(inbox) == [(first, False), (second, False)]
    await inbox.close()


async def test_a_receipt_before_the_inbox_opens_is_no_message() -> None:
    """RT-6.12 step 7: a receipt on a DM sent here is kept for the reads of that DM and handed to nobody."""
    port = process()
    await port._on_event(Event(DM_SINCE, BOB, 51, time.time(), Message("reaction", ref=50, emoji="eyes")))
    inbox = inbox_of(port)
    assert await handed(inbox) == []
    assert [(r.user_id, r.emoji_name) for r in await port.reactions(dm_post_id(50))] == [(BOB, "eyes")]
    await inbox.close()


@pytest.mark.parametrize("before", [0, 20])
async def test_the_read_mark_stays_before_a_dm_not_handed_over(before: int) -> None:
    """RT-6.2 step 1: with an older DM waiting, no later one moves the `@dm` mark past it, also when the process ends;
    a session that never had a DM (no mark yet) asks for its first one again too."""
    port = process()
    me = identity.key_now(port)
    if before:
        watermark.advance(me, watermark.DM_LANE, dm_post_id(before), int(time.time() * 1000) - 60_000)
    older, later = await dm(port, 21), await dm(port, 22)
    assert cursor(port) == 20  # the process ends here: the next one reads both again
    inbox = inbox_of(port)
    assert await handed(inbox, n=1) == [(older, False)]
    assert cursor(port) == 21
    assert await handed(inbox) == [(later, False)]
    assert cursor(port) == 22
    await inbox.close()


async def test_at_the_bound_the_read_mark_stays_before_the_first_dm_not_kept(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    """RT-6.36 step 7: the oldest DMs are kept, the later ones are left to the next server process, never lost: the
    mark goes up to the first of them and no further, whatever is handed over after it, and the log says so once."""
    monkeypatch.setattr(nats_port, "MAX_UNHEARD_DMS", 3, raising=False)
    port = process()
    kept = [await dm(port, s) for s in (21, 22, 23)]
    for seq in (24, 25):
        await dm(port, seq)
    inbox = inbox_of(port)
    assert await handed(inbox, n=3) == [(p, False) for p in kept]
    live = await dm(port, 26)
    assert await handed(inbox) == [(live, False)]
    assert cursor(port) == 23  # the next process reads from 24 on
    assert len([r for r in caplog.records if "direct messages" in r.getMessage()]) == 1
    await inbox.close()


async def test_at_the_bound_before_the_identity_is_known_nothing_is_pinned(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """RT-6.36 step 7 (#1608): a DM kept past the bound while the session has no NATS name yet pins no read mark: a
    pin under the empty key would land beside the real one."""
    monkeypatch.setattr(nats_port, "MAX_UNHEARD_DMS", 1, raising=False)
    pinned: list[tuple[object, ...]] = []
    monkeypatch.setattr(watermark, "pin", lambda *a: pinned.append(a) or True)
    monkeypatch.setattr(identity, "key_now", lambda _c: "")
    port = process()
    await dm(port, 21)
    await dm(port, 22)
    assert pinned == []
