"""RT-6.2: the agent's own latest post, kept for the Stop hook; BYE at exit."""

from __future__ import annotations


import pytest

from choirbus import a2a, compose, ownpost, server
from choirbus.mmjson import post_of

from fakes import FakeChat

UID, WORK, DM = "u" * 26, "w" * 26, "d" * 26


class _Chat(FakeChat):
    """A chat whose posts get the ids p1, p2, … and a time that grows with their length."""

    bot_id = UID  # the key the bus keeps its state under (identity.key_now)

    def __init__(self) -> None:
        super().__init__(uid=UID, username="agent-me", channel="proj")
        self._ids = iter(range(1, 99))

    async def work_channel_id(self) -> str:
        return WORK

    async def post(self, message, *, channel_id=None, root_id=None, props=None, file_ids=()):
        return post_of({"id": f"p{next(self._ids)}".ljust(26, "0"), "user_id": UID,
                        "create_at": 1000 + len(message), "message": message,
                        "channel_id": channel_id or WORK, "root_id": root_id or "", "props": props or {}})


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("CB_MM_BOT_USER_ID", UID)
    # The bookkeeping is the bus's, not the chat's (#255): as client_from_env wraps the port,
    # these tests read through the same wrapper.
    return compose.Remembered(_Chat())


@pytest.mark.asyncio
async def test_the_work_channel_post_is_remembered_with_its_hello(client):
    """Step 2: whoever posts as the agent keeps its latest post in the work
    channel; the HELLO thread stays known through later posts, in any thread."""
    await client.post("HELLO @agent-me\nproject: x", props={"a2a": a2a.annotate("HELLO")})
    assert ownpost.read(UID) == {"CHANNEL": WORK, "ID": "p1000000000000000000000000", "AT": "1026",
                                 "MSG": "HELLO @agent-me project: x", "HELLO": "p1000000000000000000000000",
                                 "DIRTY": "1"}
    await client.post("\U0001F451 ACK · on it", root_id="p1000000000000000000000000", channel_id=WORK)
    last = ownpost.read(UID)
    assert (last["ID"], last["MSG"], last["HELLO"]) == ("p2".ljust(26, "0"), "ACK · on it", "p1000000000000000000000000")


@pytest.mark.asyncio
async def test_a_post_elsewhere_leaves_it_as_it_was(client):
    await client.post("HELLO @agent-me")
    await client.post("secret between us", channel_id=DM)
    assert ownpost.read(UID)["MSG"] == "HELLO @agent-me"


@pytest.mark.asyncio
async def test_no_key_no_file(client):
    client.port.nats_name_for_tests = ""  # the session has no NATS name yet: no key to keep its state under
    await client.post("HELLO @agent-me")
    assert not ownpost.path(UID).exists()


def _file(msg, hello="p1000000000000000000000000"):
    ownpost.record(UID, WORK, post_of({"id": "p9", "create_at": 1, "message": msg}))
    if hello:
        ownpost.path(UID).write_text(ownpost.path(UID).read_text().replace("HELLO=", f"HELLO={hello}"))


@pytest.mark.asyncio
async def test_a_reminder_is_not_the_agents_post(client):
    """RT-6.2 step 2, RT-6.19 (0.65.1): a reminder the server sends on its own
    leaves the agent's latest post, its IDLE, as it was."""
    await client.post("IDLE · done: x", props={"a2a": a2a.annotate("IDLE")})
    before = ownpost.read(UID)
    await client.post("\U0001F514 @dembaca — reminder: **Merge?**", root_id="p1".ljust(26, "0"),
                      props=a2a.props(kind=a2a.REMINDER))
    assert ownpost.read(UID) == before and ownpost.signed_off(before["MSG"], before)


@pytest.mark.asyncio
async def test_an_addressed_delivery_ends_the_sign_off(client, monkeypatch):
    """RT-6.2 step 2 (0.65.1): a mention, DM, a trusted human's answer on an ask
    or (with the crown) a human's task handed to the agent means something
    changed on the bus since its IDLE; a gated mention, an agent's fyi post
    or a stall event does not. The next own post clears it."""
    from choirbus import lease
    from choirbus.websocket_inbox import ClassifiedEvent

    async def my_id(_client):
        return UID

    monkeypatch.setattr(server, "_get_client", lambda: client)
    monkeypatch.setattr(server, "_my_id", my_id)
    monkeypatch.setattr(lease, "crown_held", lambda uid: False)
    await client.post("IDLE · done: x")

    def ev(kind, gated=""):
        return ClassifiedEvent(kind=kind, gated=gated, post=post_of({"id": "x" * 26, "user_id": DM}))

    quiet = [(ev("mention", gated="not trusted"), {"kind": "mention"}),
             (ev("watched_channel"), {"kind": "watched_channel", "from_agent": True, "intent": "fyi"}),
             (ev("stall"), {"kind": "stall"})]
    await server._note_delivered([e for e, _ in quiet], [i for _, i in quiet])
    rec = ownpost.read(UID)
    assert ownpost.signed_off(rec["MSG"], rec)
    await server._note_delivered([ev("mention")], [{"kind": "mention"}])
    rec = ownpost.read(UID)
    assert rec["DELIVERED"] == "1" and not ownpost.signed_off(rec["MSG"], rec)
    await client.post("IDLE · answered")
    rec = ownpost.read(UID)
    assert "DELIVERED" not in rec and ownpost.signed_off(rec["MSG"], rec)


@pytest.mark.asyncio
async def test_only_plain_replies_after_an_idle_need_no_new_idle(client, monkeypatch):
    """RT-6.2 step 2 (0.119.0, #869): after an IDLE, plain replies in threads
    leave nothing for an IDLE to say; a status post or a top-level post does."""
    monkeypatch.delenv("CB_IDLE_ASK_SEC", raising=False)
    root = "p9".ljust(26, "0")
    await client.post("IDLE · done: x")
    assert ownpost.read(UID)["DIRTY"] == "0"
    await client.post("fine, merged", root_id=root, channel_id=WORK)
    rec = ownpost.read(UID)
    assert rec["DIRTY"] == "0" and ownpost.signed_off(rec["MSG"], rec)
    ownpost.delivered(UID)  # a mention reached it after the reply: the next IDLE is due
    rec = ownpost.read(UID)
    assert not ownpost.signed_off(rec["MSG"], rec)
    await client.post("answered", root_id=root, channel_id=WORK)  # clears DELIVERED, DIRTY stays 0
    rec = ownpost.read(UID)
    assert "DELIVERED" not in rec and ownpost.signed_off(rec["MSG"], rec)
    await client.post("ACK · on it", root_id=root, channel_id=WORK)  # a status word
    await client.post("fine", root_id=root, channel_id=WORK)  # a reply after it hides nothing
    rec = ownpost.read(UID)
    assert rec["DIRTY"] == "1" and not ownpost.signed_off(rec["MSG"], rec)
    await client.post("IDLE · again")
    await client.post("a top-level post")
    rec = ownpost.read(UID)
    assert rec["DIRTY"] == "1" and not ownpost.signed_off(rec["MSG"], rec)


@pytest.mark.asyncio
async def test_an_idle_is_asked_once_per_interval(client, monkeypatch):
    """RT-6.2 step 2 (0.119.0, #869): after a request, no other for CB_IDLE_ASK_SEC
    (default 1800), whatever happened; 0 turns the interval off; the mark survives own posts."""
    monkeypatch.delenv("CB_IDLE_ASK_SEC", raising=False)
    await client.post("HELLO @agent-me", props={"a2a": a2a.annotate("HELLO")})
    rec = ownpost.read(UID)
    assert not ownpost.signed_off(rec["MSG"], rec)
    ownpost.idle_asked(UID, now=10_000)
    await client.post("ACK · on it")
    rec = ownpost.read(UID)
    assert rec["IDLE_ASKED"] == "10000"
    assert ownpost.signed_off(rec["MSG"], rec, now=10_000 + 1799)
    assert not ownpost.signed_off(rec["MSG"], rec, now=10_000 + 1800)
    monkeypatch.setenv("CB_IDLE_ASK_SEC", "60")
    assert not ownpost.signed_off(rec["MSG"], rec, now=10_000 + 61)
    monkeypatch.setenv("CB_IDLE_ASK_SEC", "0")
    assert not ownpost.signed_off(rec["MSG"], rec, now=10_000)


def test_no_mark_without_an_own_post(client):
    ownpost.idle_asked(UID)
    assert not ownpost.path(UID).exists()
