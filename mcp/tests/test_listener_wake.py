"""RT-6.2 step 4 (#1510): /v1/wake judges what waits in the inbox as the channel push does. What
is for the agent wakes it at once, every other post only with the digest; a post queued before the
listener started is not lost, and a collected one is not reported again."""

import time

import httpx
import pytest

from choirbus import a2a, hookapi, joined, server, stall
from choirbus.model import Post
from choirbus.websocket_inbox import ClassifiedEvent, WebSocketInbox

from fakes import HookClient
from test_agent_joined import NEW, _hello

UID, OTHER, PERSON, CHAN = "m" * 26, "o" * 26, "p" * 26, "c" * 26


def post(pid, message, user=PERSON, age_s=10.0):
    return Post(id=pid, channel_id=CHAN, root_id="", user_id=user,
                create_at=int((time.time() - age_s) * 1000), message=message)


@pytest.fixture
async def bus(monkeypatch):
    """The hook API on a real inbox, whose listener started now: whatever is queued is older."""
    hookapi._own_cache.clear()
    hello = {"id": "h", "user_id": UID, "message": "HELLO · agent-me", "root_id": "", "type": "",
             "create_at": int((time.time() - 3600) * 1000), "props": {}}
    client = HookClient(uid=UID, posts=[hello])
    client.project_channel_name = "proj"
    inbox = WebSocketInbox(client=client, watched_channel_ids={CHAN})

    async def get():
        return client

    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_inbox", inbox)
    monkeypatch.setattr(hookapi, "connect", None)
    monkeypatch.setattr(stall, "waiting", lambda: False)
    api = hookapi.HookAPI(get)
    await api.start(write_file=False)
    async with httpx.AsyncClient(base_url=api.endpoint,
                                 headers={"Authorization": f"Bearer {api.key}"}) as http:
        async def wake():
            since = int(time.time() * 1000)
            return (await http.get(f"/v1/wake?since={since}&until={since // 1000 + 600}")).json()

        def queue(p, kind="watched_channel"):
            inbox._queue.put_nowait(ClassifiedEvent(kind=kind, post=p, queued_at=p.create_at / 1000))  # came live

        wake.queue, wake.inbox = queue, inbox
        yield wake
    await api.close()


async def test_a_plain_post_waits_for_the_digest(bus, monkeypatch):
    """A plain post wakes no member at once; queued before the listener started, it still comes
    with the digest, and once collected it is not reported again."""
    bus.queue(post("p", "general chatter about lunch"))
    assert (await bus())["wake"] is False
    monkeypatch.setenv("CB_LISTEN_DIGEST_SEC", "5")
    got = await bus()
    assert (got["wake"], got["reason"], got["count"]) == (True, "digest", 1)
    await bus.inbox.deliver([bus.inbox._queue.get_nowait()], typing=False)  # collected
    assert (await bus())["wake"] is False


@pytest.mark.parametrize(("kind", "message"), [("mention", "@agent-me look"), ("dm", "hi"),
                                               ("watched_channel", "@all stop")])
async def test_what_is_for_the_agent_wakes_at_once(bus, kind, message):
    bus.queue(post("x", message), kind)
    bus.queue(post("p", "lunch"))
    got = await bus()
    assert got["wake"] is True and got["count"] == 1
    assert got["reason"] == ("addressed" if kind == "watched_channel" else "dm")


async def test_a_persons_plain_post_wakes_the_holder(bus, monkeypatch):
    """for_crown (RT-6.6 step 5): the push's rule, so the listener wakes for it too."""
    monkeypatch.setattr(server.lease, "plain_wake", lambda _uid, _author, _post=None: server.lease.WAKE_CROWN)
    bus.queue(post("p", "who takes this?"))
    got = await bus()
    assert (got["wake"], got["reason"]) == (True, "addressed")


async def test_an_agents_context_line_enters_no_digest(bus, monkeypatch):
    """RT-6.6 step 9: quiet, as the push drops it."""
    monkeypatch.setenv("CB_LISTEN_DIGEST_SEC", "0")
    bus.queue(Post(id="q", channel_id=CHAN, root_id="", user_id=OTHER, message="ctx 85 %",
                   create_at=int(time.time() * 1000), kind=a2a.USAGE))
    client = server._get_client()

    async def agents(ids):
        return set(ids) & {OTHER}

    monkeypatch.setattr(client, "agents", agents)
    assert (await bus())["wake"] is False


async def test_a_look_does_not_use_up_a_new_agents_wake(bus, monkeypatch):
    """RT-6.6 step 15: /v1/wake only looks. An answer that got lost must not leave the new
    agent's HELLO to the digest: until it is collected, every check wakes the holder."""
    joined.forget()
    client = server._get_client()

    async def agents(ids):
        return set(ids) & {NEW}

    async def routes(_client):
        return None

    monkeypatch.setattr(client, "agents", agents)
    monkeypatch.setattr(server.lease, "plain_wake", lambda _uid, _author, _post=None: server.lease.WAKE_CROWN)
    monkeypatch.setattr(server.lease, "routes", routes)
    bus.queue(_hello())
    for _ in range(2):
        got = await bus()
        assert (got["wake"], got["reason"]) == (True, "addressed")
