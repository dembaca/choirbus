"""An idle Codex turn is reserved for an addressed inbox event."""

from unittest.mock import AsyncMock, Mock

import pytest
from fakes import WORK, HookClient

from choirbus import a2a, codexwake, server
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox


AUTHOR = "a" * 26
PERSON = "hu:person"
OWN_ROOT = "r" * 26


@pytest.fixture
def idle_listener(monkeypatch):
    client = HookClient(agents={AUTHOR}, trusted={PERSON: "person"})
    inbox = WebSocketInbox(client=client, typing_sec=0)
    monkeypatch.setattr(inbox, "ensure_connected", AsyncMock(return_value=True))
    listener = codexwake.Listener(available=server._codex_available)
    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(server, "_codex_listener", listener)
    monkeypatch.setattr(server, "_my_threads", {OWN_ROOT})
    monkeypatch.setattr(server, "_my_roots", {OWN_ROOT})
    monkeypatch.setattr(server.lease, "plain_wake", lambda *_: "")
    return client, inbox, listener


def queued(kind, pid, *, author=PERSON, root="", intent="", raw=None):
    return ClassifiedEvent(kind, Post(id=pid, root_id=root, channel_id=WORK,
                                      user_id=author, intent=intent), raw=raw)


def app_for(*statuses):
    app = Mock()
    app.read_thread = AsyncMock(side_effect=[{"status": {"type": status}} for status in statuses])
    app.wake = AsyncMock(return_value="turn-id")
    app.wake_failed = AsyncMock(return_value=False)
    return app


@pytest.mark.asyncio
async def test_busy_other_threads_stay_queued_and_one_mention_starts_one_turn(idle_listener, monkeypatch):
    client, inbox, listener = idle_listener
    # A bridge lookup that cannot read the thread previously made a plain post
    # indistinguishable from an addressed one in the permissive channel path.
    read_thread = AsyncMock(side_effect=OSError("thread unavailable"))
    monkeypatch.setattr(client, "thread", read_thread)
    for number in range(40):
        inbox._announce(queued("watched_channel", f"{number:026}", author=AUTHOR,
                               root=f"{number:025}r", intent=a2a.FYI if number % 2 else ""))

    quiet = app_for("idle", "idle", "notLoaded")
    await listener._listen(quiet, server._codex_waiting)
    quiet.wake.assert_not_awaited()
    assert await server._codex_waiting() == []

    inbox._announce(mention := queued("mention", "m" * 26, root="t" * 26))
    app = app_for("idle", "idle", "notLoaded")
    await listener._listen(app, server._codex_waiting)
    app.wake.assert_awaited_once()
    assert await server._codex_waiting() == []
    assert len(inbox.claimable()) == 41
    assert mention in inbox.claimable()
    read_thread.assert_not_awaited()


@pytest.mark.asyncio
async def test_only_humans_and_ask_answers_wake_from_channel_traffic(idle_listener):
    _, inbox, _ = idle_listener
    traffic = [
        queued("watched_channel", "f" * 26, author=AUTHOR, root=OWN_ROOT, intent=a2a.FYI),
        queued("watched_channel", "a" * 26, author=AUTHOR, root=OWN_ROOT),
        queued("watched_channel", "h" * 26, root=OWN_ROOT),
        queued("reaction", "r" * 26, root=OWN_ROOT, raw={"ask": OWN_ROOT, "emoji": "+1"}),
        queued("reaction", "e" * 26, root=OWN_ROOT, raw={"ask": OWN_ROOT, "emoji": "eyes"}),
        queued("reaction", "u" * 26, author="hu:other", root=OWN_ROOT, raw={"ask": OWN_ROOT, "emoji": "+1"}),
        queued("stall", "s" * 26),
    ]
    for event in traffic:
        inbox._announce(event)
    assert await server._codex_waiting() == [server._codex_event(traffic[3])]
    assert await inbox.claim(timeout_sec=0, max_events=1) == [traffic[3]]
    assert await server._codex_waiting() == [server._codex_event(traffic[2])]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [server.lease.WAKE_CROWN, server.lease.WAKE_CIRCLE])
async def test_shared_channel_rules_still_wake_for_crown_and_circle(idle_listener, monkeypatch, route):
    _, inbox, _ = idle_listener
    monkeypatch.setattr(server.lease, "plain_wake", lambda *_: route)
    monkeypatch.setattr(server.lease, "routes", AsyncMock(return_value={WORK}))
    inbox._announce(human := queued("watched_channel", "h" * 26))
    assert await server._codex_waiting() == [server._codex_event(human)]


@pytest.mark.asyncio
async def test_unreadable_human_thread_is_deferred_without_blocking_a_dm(idle_listener, monkeypatch):
    client, inbox, _ = idle_listener
    read_thread = AsyncMock(side_effect=OSError("thread unavailable"))
    monkeypatch.setattr(client, "thread", read_thread)
    monkeypatch.setattr(server.lease, "plain_wake", lambda *_: server.lease.WAKE_CROWN)
    monkeypatch.setattr(server.lease, "routes", AsyncMock(return_value={WORK}))
    inbox._announce(queued("watched_channel", "h" * 26, root="t" * 26))
    inbox._announce(dm := queued("dm", "d" * 26, root="t" * 26))
    assert await server._codex_waiting() == [server._codex_event(dm)]
    read_thread.assert_not_awaited()
    assert await inbox.claim(timeout_sec=0, max_events=1) == [dm]
    assert await server._codex_waiting() == []
    read_thread.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_verified_owner_can_refuse_before_the_key_list_is_read(idle_listener, monkeypatch):
    client, inbox, _ = idle_listener
    owner = "hu:owner"
    monkeypatch.setattr(client, "refuser", lambda uid, raw: "owner" if uid == owner and raw["emoji"] == "-1" else "",
                        raising=False)
    reaction = queued("reaction", "r" * 26, root=OWN_ROOT, author=owner, raw={"ask": OWN_ROOT, "emoji": "-1"})
    inbox._announce(reaction)
    assert await server._codex_waiting() == [server._codex_event(reaction)]
