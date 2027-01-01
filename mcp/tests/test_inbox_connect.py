"""RT-6.17 step 7 (ADR-009 phase 2): the inbox's socket opens one connect at a
time (wait_for_events, the channel push and the wake long poll may all ask),
and a connect that is cancelled or fails half way leaves nothing that reads as
connected."""

import asyncio
import contextlib

import pytest

from choirbus import channel
from choirbus.buserror import BusRuntimeError
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

from fakes import FakeEvents, HookClient


@pytest.fixture
def inbox(monkeypatch):
    """An inbox over an event source that is not connected: each open() is
    one connection (events.opens), close() closes it (events.closed)."""
    client = HookClient(uid="u" * 26)
    client.token = "t"
    events = FakeEvents(connected=False)
    box = WebSocketInbox(client=client, source=events)

    async def identity():
        return None

    monkeypatch.setattr(box, "ensure_identity", identity)
    monkeypatch.setattr("choirbus.websocket_inbox.CONNECT_JOIN_MIN_SEC", 0.0)  # these tests wait tenths of a second
    box.events = events
    return box


async def test_concurrent_callers_open_one_socket(inbox, monkeypatch):
    opened = asyncio.Event()

    async def slow_open():
        await opened.wait()

    monkeypatch.setattr(inbox, "_open", slow_open)
    tasks = [asyncio.create_task(inbox.ensure_connected()) for _ in range(3)]
    await asyncio.sleep(0.05)
    assert inbox.events.opens == 1
    opened.set()
    await asyncio.gather(*tasks)
    assert inbox.events.opens == 1 and inbox.connected


async def test_a_cancelled_call_does_not_cut_the_connect(inbox, monkeypatch):
    """RT-6.2 step 1: the connect runs in a task of its own. A call the harness cuts (a long poll's
    deadline) leaves it running; the next call joins it, one connection in all."""
    release = asyncio.Event()

    async def slow_open():
        await release.wait()

    monkeypatch.setattr(inbox, "_open", slow_open)
    task = asyncio.create_task(inbox.ensure_connected())
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not inbox.events.closed  # nothing was torn down with the call
    joined = asyncio.create_task(inbox.ensure_connected())
    await asyncio.sleep(0.05)
    assert not joined.done()
    release.set()
    assert await joined is True
    assert inbox.connected and inbox.events.opens == 1


async def test_a_quiet_caller_gets_false_when_the_inbox_is_closed_under_its_connect(inbox, monkeypatch):
    """#1700: a wake check hands the agent nothing, so a close is no error to it."""
    never = asyncio.Event()

    async def hang():
        await never.wait()

    monkeypatch.setattr(inbox, "_open", hang)
    quiet = asyncio.ensure_future(inbox.ensure_connected(quiet=True))
    await asyncio.sleep(0.05)
    await inbox.close()
    assert await quiet is False


async def test_a_close_waits_for_a_cancelled_connect_no_longer_than_its_limit(inbox, monkeypatch, caplog):
    release = asyncio.Event()

    async def keeps_on():
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await release.wait()

    monkeypatch.setattr(inbox, "_open", keeps_on)
    monkeypatch.setattr("choirbus.websocket_inbox.CLOSE_CONNECT_SEC", 0.05)
    call = asyncio.ensure_future(inbox.ensure_connected(quiet=True))
    await asyncio.sleep(0.05)
    async with asyncio.timeout(2):
        await inbox.close()
    assert "did not end in" in caplog.text
    release.set()
    await call


async def test_closing_the_inbox_ends_a_connect_under_way(inbox, monkeypatch):
    """The connect's task is cancelled with the inbox, and a cancelled connect leaves nothing that
    reads as connected."""
    never = asyncio.Event()

    async def hang():
        await never.wait()

    monkeypatch.setattr(inbox, "_open", hang)
    asyncio.ensure_future(inbox.ensure_connected())
    await asyncio.sleep(0.05)
    await inbox.close()
    await asyncio.sleep(0.05)
    assert not inbox.connected and inbox.events.closed

    async def fine():
        return None

    monkeypatch.setattr(inbox, "_open", fine)
    await inbox.ensure_connected()  # the next call connects afresh
    assert inbox.connected and inbox.events.opens == 2


def _hanging(inbox, monkeypatch):
    """The connect hangs in its backfill until the event is set."""
    go = asyncio.Event()

    async def hang():
        await go.wait()

    monkeypatch.setattr(inbox, "_open", hang)
    return go


async def test_a_close_during_the_connect_is_an_ordinary_error_to_who_waits(inbox, monkeypatch):
    """RT-6.59 step 2 (#1667): never the connect's CancelledError, which reads as the waiting call's own."""
    _hanging(inbox, monkeypatch)
    waiting = asyncio.create_task(inbox.take(timeout_sec=60))
    await asyncio.sleep(0.01)
    await inbox.close()
    with pytest.raises(BusRuntimeError, match="inbox was closed"):
        await asyncio.wait_for(waiting, 1)


async def test_a_close_during_the_connect_is_no_error_to_a_wake_check(inbox, monkeypatch):
    """RT-6.59 step 2, RT-6.2 step 4 (#1639, #1667): a quiet caller, which hands the agent nothing,
    is told only that the inbox is not open; the close raises to no listener's check."""
    _hanging(inbox, monkeypatch)
    waiting = asyncio.create_task(inbox.ensure_connected(60, quiet=True))
    await asyncio.sleep(0.01)
    await inbox.close()
    assert await asyncio.wait_for(waiting, 1) is False

    async def fine():
        return None

    # a close that was no leave (a reconnect): the next check opens the inbox again
    monkeypatch.setattr(inbox, "_open", fine)
    assert await inbox.ensure_connected(1, quiet=True) is True
    assert inbox.connected and inbox.events.opens == 2


async def test_a_close_right_after_the_connect_leaves_no_call_on_the_closed_inbox(inbox, monkeypatch):
    """RT-6.59 step 2 (#1667): the connect got through, but the close came before the call that waited ran on."""
    closing = []

    async def through():
        asyncio.get_running_loop().call_soon(lambda: closing.append(asyncio.ensure_future(inbox.close())))

    monkeypatch.setattr(inbox, "_open", through)
    with pytest.raises(BusRuntimeError, match="inbox was closed"):
        await asyncio.wait_for(inbox.take(timeout_sec=60), 1)
    assert not inbox._connect_task.cancelled()  # it did get through
    await asyncio.gather(*closing)


async def test_a_cancelled_call_stays_cancelled_during_the_connect(inbox, monkeypatch):
    """RT-6.59 step 2: the waiting call's own cancel is a CancelledError as before, and leaves the connect running."""
    _hanging(inbox, monkeypatch)
    waiting = asyncio.create_task(inbox.take(timeout_sec=60))
    await asyncio.sleep(0.01)
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert not inbox._connect_task.done()
    await inbox.close()


async def test_the_pusher_outlives_a_close_during_the_connect(inbox, monkeypatch):
    """RT-6.12, RT-6.59 step 2 (#1667): the channel's run asks again after its pause; before, the connect's
    CancelledError ended it for good and nothing was pushed any more."""
    _hanging(inbox, monkeypatch)
    asked = []

    async def wait(timeout):
        asked.append(timeout)
        return await inbox.take(timeout_sec=timeout) if len(asked) == 1 else await asyncio.sleep(3600)

    pusher = channel.Pusher()
    pusher.connection = _Connection(pusher)
    run = asyncio.create_task(pusher.run(wait, check_after=(0.0,), retry_sec=0.01))
    while not asked:
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.01)
    await inbox.close()
    await asyncio.sleep(0.05)
    assert len(asked) == 2 and not run.done()
    run.cancel()
    await asyncio.gather(run, return_exceptions=True)


class _Connection:
    """A client that confirms the channel check at once."""

    def __init__(self, pusher):
        self.pusher, self.initialized = pusher, asyncio.Event()
        self.initialized.set()

    async def notify(self, method, params):
        self.pusher.confirm(self.pusher.code)


@pytest.mark.parametrize("taken", [False, True])
async def test_a_close_loses_no_event_the_read_was_about_to_take(inbox, taken):
    """RT-6.59 step 2: an event its read already took is handed over, one it only was woken for stays queued,
    unhandled, so the read mark stays before it."""
    inbox.events.connected = True
    event = ClassifiedEvent(kind="mention", post=Post(id="p" * 26, channel_id="c" * 26, user_id="b" * 26))
    waiting = asyncio.create_task(inbox.take(timeout_sec=60))
    await asyncio.sleep(0.01)
    inbox._queue.put_nowait(event)
    if taken:
        await asyncio.sleep(0)
    await inbox.close()
    assert await asyncio.wait_for(waiting, 1) == ([event] if taken else [])
    assert inbox._waiting() == [event]


async def test_a_call_that_waits_too_short_gets_catching_up_and_the_next_one_joins(inbox, monkeypatch):
    """RT-6.2 step 1: `wait_for_events` that outlasts `timeout_sec` waiting for the backfill returns
    [] with `catching_up` set, never a cut; the backfill goes on, and a second call joins it."""
    release = asyncio.Event()

    async def slow_open():
        await release.wait()

    monkeypatch.setattr(inbox, "_open", slow_open)
    assert await inbox.wait_for_events(timeout_sec=0.1) == [] and inbox.catching_up
    assert inbox.events.opens == 1
    second = asyncio.create_task(inbox.wait_for_events(timeout_sec=0.5))
    await asyncio.sleep(0.05)
    release.set()
    assert await second == [] and not inbox.catching_up  # connected: it waited for events, none came
    assert inbox.events.opens == 1


async def test_a_failed_connect_leaves_it_unconnected(inbox, monkeypatch):
    async def boom():
        raise OSError("down")

    monkeypatch.setattr(inbox, "_open", boom)
    with pytest.raises(OSError):
        await inbox.ensure_connected()
    assert not inbox.connected and inbox.events.closed


async def test_wait_for_events_waits_for_a_connect_under_way(inbox, monkeypatch):
    """A long poll's connect sets the socket early; wait_for_events must not take that for a
    finished connect, or it waits on a queue the backfill has not filled. The connect is one task:
    the first caller's cut leaves it running, the waiter joins it (one connection)."""
    release = asyncio.Event()

    async def slow_open():
        await release.wait()

    monkeypatch.setattr(inbox, "_open", slow_open)
    connecting = asyncio.create_task(inbox.ensure_connected())
    await asyncio.sleep(0.05)
    assert inbox.connected and not connecting.done()
    waiter = asyncio.create_task(inbox.wait_for_events(timeout_sec=0.5))
    await asyncio.sleep(0.05)
    connecting.cancel()  # the long poll's deadline
    await asyncio.gather(connecting, return_exceptions=True)
    release.set()
    await waiter
    assert inbox.events.opens == 1 and inbox.connected


async def test_a_reader_that_closes_slowly_leaves_the_next_readers_handle(inbox, monkeypatch):
    """A stream whose close waits (the socket's close handshake): the next
    read connects meanwhile, and the old reader, ending after it, does not
    clear the new connection's reader, which close() then still stops."""
    release = asyncio.Event()
    streams: list[str] = []

    class Stream:
        def __init__(self, first: bool) -> None:
            self.first = first

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.first:   # the first connection ends at once
                inbox.events.connected = False
                raise StopAsyncIteration
            await asyncio.Event().wait()   # the second stays open

        async def aclose(self) -> None:
            if self.first:
                await release.wait()

    def events():
        streams.append("s")
        return Stream(len(streams) == 1)

    async def no_backfill():
        return None

    monkeypatch.setattr(inbox.events, "events", events)
    monkeypatch.setattr(inbox, "_backfill", no_backfill)
    await inbox.ensure_connected()
    for _ in range(20):
        await asyncio.sleep(0)
    assert not inbox.connected   # the first stream ended; its close still waits
    await inbox.ensure_connected()
    reader = inbox._reader
    for _ in range(20):
        await asyncio.sleep(0)
    assert reader is not None and len(streams) == 2
    release.set()
    for _ in range(20):
        await asyncio.sleep(0)
    assert inbox._reader is reader and not reader.done()
    await inbox.close()
    assert reader.done()


async def test_a_stalled_page_with_a_large_backlog_is_read_once_over_several_calls(inbox, monkeypatch):
    """RT-6.2 step 1 (the cloud agent whose `wait_for_events` timed out at 60 s with 355 → 501
    unread): the backfill's read of the unread posts stalls. Each call ends in time with `[]` and
    `catching_up`, and the backfill is NOT started over by the next call: `unread.after` runs once,
    and when the page comes the one backfill is through."""
    from choirbus import unread

    release = asyncio.Event()
    reads = []

    async def stalled_after(client, failed=None):
        reads.append(1)
        await release.wait()  # the bridge's page
        return []

    monkeypatch.setattr(unread, "after", stalled_after)
    for _ in range(3):  # three calls that each end before the page comes
        assert await inbox.wait_for_events(timeout_sec=0.1) == [] and inbox.catching_up
    assert reads == [1] and inbox.events.opens == 1
    release.set()
    assert await inbox.wait_for_events(timeout_sec=0.2) == [] and not inbox.catching_up
    assert reads == [1] and inbox.catch_up_count == 0


async def test_the_catching_up_count_is_what_the_snapshot_still_has(inbox, monkeypatch):
    """The count of {kind: catching_up}: the snapshot's posts that are not queued yet."""
    from choirbus import unread
    from choirbus.model import Post, UnreadChannel

    release = asyncio.Event()
    posts = [Post(id=f"p{i}", channel_id="c" * 26, user_id="x", message="m", create_at=i + 1) for i in range(600)]

    async def after(client, failed=None):
        return [unread.After(UnreadChannel(channel_id="c" * 26, channel_type="O"), posts)]

    async def slow_one(post, channel_type):
        await release.wait()

    monkeypatch.setattr(unread, "after", after)
    monkeypatch.setattr(inbox, "_backfill_one", slow_one)
    assert await inbox.wait_for_events(timeout_sec=0.2) == [] and inbox.catching_up
    assert inbox.catch_up_count == 600
    release.set()
    await inbox.wait_for_events(timeout_sec=1)
    assert inbox.catch_up_count == 0 and not inbox.catching_up


async def test_wait_for_events_says_catching_up_and_list_recent_says_partial(inbox, monkeypatch):
    """RT-6.2 step 1, the tools' words: a call that ends while the backfill still runs returns `[]`
    and {kind: catching_up, count}; a `list_recent` that ran out of time ends with {kind: partial}."""
    import json

    from choirbus import server

    release = asyncio.Event()

    async def slow_open():
        await release.wait()

    monkeypatch.setattr(inbox, "_open", slow_open)
    monkeypatch.setattr(server, "_get_inbox", lambda: inbox)
    monkeypatch.setattr(server, "_get_client", lambda: inbox.client)
    got = json.loads(await server.wait_for_events(timeout_sec=0.1))
    assert got == [{"kind": "catching_up", "count": 0}]
    release.set()

    async def list_recent(**kw):
        return []

    async def channel_arg(client, channel_id):
        return channel_id, ""

    monkeypatch.setattr(inbox.client, "list_recent", list_recent, raising=False)
    monkeypatch.setattr(inbox.client, "partial_read", True, raising=False)
    monkeypatch.setattr(server, "_channel_arg", channel_arg)
    items = json.loads(await server.list_recent())
    assert items[-1]["kind"] == "partial"


async def test_a_short_check_on_a_reconnect_waits_for_a_short_backfill(inbox, monkeypatch):
    """RT-6.2 step 1: a one-second check joins the connect for at least CONNECT_JOIN_MIN_SEC, so a
    backfill that takes two seconds does not answer `catching_up` to every short check."""
    monkeypatch.setattr("choirbus.websocket_inbox.CONNECT_JOIN_MIN_SEC", 1.0)

    async def short_open():
        await asyncio.sleep(0.3)

    monkeypatch.setattr(inbox, "_open", short_open)
    await inbox.wait_for_events(timeout_sec=0.05)  # the check is shorter than the backfill
    assert not inbox.catching_up and inbox.connected


async def test_a_failed_background_connect_is_raised_once_to_the_next_call(inbox, monkeypatch):
    """RT-6.2 step 1: a connect nobody waited for fails: the failure is kept and the next call is
    told, once; the call after it starts a fresh connect. Nothing stays counted as catching up."""
    fail = asyncio.Event()

    async def boom():
        await fail.wait()
        raise OSError("down")

    monkeypatch.setattr(inbox, "_open", boom)
    caller = asyncio.create_task(inbox.ensure_connected())
    await asyncio.sleep(0.05)
    caller.cancel()  # the harness cut the call: nobody waits for the connect any more
    await asyncio.gather(caller, return_exceptions=True)
    fail.set()
    await asyncio.sleep(0.05)  # it fails now, with nobody waiting
    with pytest.raises(OSError):
        await inbox.ensure_connected(wait=0)
    assert inbox.catch_up_count == 0 and inbox.events.closed

    async def fine():
        return None

    monkeypatch.setattr(inbox, "_open", fine)
    assert await inbox.ensure_connected() is True  # told once: now a clean start
    assert inbox.connected


async def test_what_is_queued_goes_first_while_the_backfill_goes_on(inbox, monkeypatch):
    """RT-6.2 step 1: posts the backfill has queued already are handed over, not held back until it is
    through; `catching_up` is for the call that has nothing."""
    from choirbus.model import Post
    from choirbus.websocket_inbox import ClassifiedEvent

    release = asyncio.Event()

    async def slow_open():
        await release.wait()

    monkeypatch.setattr(inbox, "_open", slow_open)
    assert await inbox.wait_for_events(timeout_sec=0.05) == [] and inbox.catching_up
    post = Post(id="p1", channel_id="c" * 26, user_id="x", message="m", create_at=1)
    inbox._queue.put_nowait(ClassifiedEvent(kind="mention", post=post))
    got = await inbox.wait_for_events(timeout_sec=0.05)
    assert [e.post.id for e in got] == ["p1"] and inbox.catching_up  # still catching up, but not empty
    release.set()
